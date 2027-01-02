#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Installer & diagnostics for MemIR-MCP server and plugin rules.

Usage:
  python install_antigravity.py                       # Dry run: print JSON snippet & detected paths
  python install_antigravity.py --write               # Install MCP entry + plugin rules (default: auto mode)
  python install_antigravity.py --write --auto        # Auto-pick eager (<8 MCPs) vs lazy (>=8 MCPs or agy-fast)
  python install_antigravity.py --write --lazy        # Force Lazy mode (call_mcp_tool; immune to eager-budget eviction)
  python install_antigravity.py --write --eager       # Force Eager mode (direct mcp_code-mode_py_exec)
  python install_antigravity.py --tool-loading auto   # Alias for --auto / --eager / --lazy
  python install_antigravity.py --write --cache-ttl 300 --no-cold-breaker --no-toast
  python install_antigravity.py --doctor              # Verify installation, schema size, conflicts & live JSON-RPC check
  python install_antigravity.py --uninstall           # Remove MCP entry + plugin rules (with backups)
"""
import json
import os
import shutil
import subprocess
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)
from memir import host_policy as _host_policy  # noqa: E402

PYTHON = sys.executable
SERVER = os.path.join(BASE, "server.py")
RUST_BIN = _host_policy.target_rust_binary(BASE)
WORKER = os.path.join(BASE, "worker.py")
HELPERS = os.path.join(BASE, "cm_helpers.py")
SESSION_START = os.path.join(BASE, "session_start.py")
CONTEXT_GUARD = os.path.join(BASE, "context_guard.py")
CONTEXT_AUDIT = os.path.join(BASE, "context_audit.py")
AUDIT_APP_SERVER = os.path.join(BASE, "audit_app_server.py")
PLUGIN_SRC = os.path.join(BASE, "plugin")
HOME = os.path.expanduser("~")

MCP_CANDIDATES = [
    os.path.join(HOME, ".gemini", "config", "mcp_config.json"),
    os.path.join(HOME, ".gemini", "antigravity", "mcp_config.json"),
    os.path.join(HOME, ".antigravity", "mcp.json"),
    os.path.join(HOME, "AppData", "Roaming", "Antigravity", "User", "mcp.json"),
    os.path.join(HOME, "AppData", "Roaming", "Antigravity IDE", "User", "mcp.json"),
    os.path.join(HOME, "Library", "Application Support", "Antigravity", "User", "mcp.json"),
    os.path.join(HOME, ".config", "Antigravity", "User", "mcp.json"),
]

PLUGIN_DIR = os.path.join(HOME, ".gemini", "config", "plugins", "code-mode")
GLOBAL_SKILLS_DIR = os.path.join(HOME, ".gemini", "config", "skills")
LEGACY_AGY_SKILLS_DIR = os.path.join(HOME, ".gemini", "antigravity", "skills")
BUNDLED_SKILL_NAMES = ("codemode-audit", "codemode-setup", "codemode-handoff", "codemode-prompt")
PREFS_PATH = os.path.join(PLUGIN_DIR, ".codemode_prefs.json")
BACKUP_DIR = os.path.join(HOME, ".gemini", "config", "backups")
VALID_TOOL_LOADING = ("auto", "eager", "lazy")
VALID_SERVER_MODES = ("split", "readonly", "minimal")
EAGER_SCHEMA_LIMIT_BYTES = 1280
AUTO_SERVER_THRESHOLD = 8
AUTO_OTHER_EAGER_THRESHOLD = 4
PRE_TOOL_MATCHER = "swarm|call_mcp_tool|browser.*|.*cua.*|.*playwright.*|.*puppeteer.*|.*computer.*|.*chrome.devtools.*"


def _read_json_safe(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _count_servers_and_eager(servers, exclude_code_mode=False):
    srv_count = 0
    eager_count = 0
    if not isinstance(servers, dict):
        return 0, 0
    for name, srv in servers.items():
        if not isinstance(srv, dict) or srv.get("disabled") is True:
            continue
        srv_count += 1
        if exclude_code_mode and name == "code-mode":
            continue
        tools = srv.get("tools")
        if isinstance(tools, dict):
            for meta in tools.values():
                if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                    eager_count += 1
    return srv_count, eager_count


def assess_host_mcp_pressure():
    """Inspect Antigravity global & plugin MCP configs (read-only) to recommend eager vs lazy."""
    global_servers = 0
    other_eager = 0
    has_code_mode = False
    for path in MCP_CANDIDATES:
        if not os.path.exists(path):
            continue
        data = _read_json_safe(path)
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers") or {}
        if isinstance(servers, dict):
            sc, ec = _count_servers_and_eager(servers, exclude_code_mode=True)
            global_servers = max(global_servers, sc)
            other_eager += ec
            if "code-mode" in servers:
                has_code_mode = True

    host_cfg = _read_json_safe(os.path.join(HOME, ".gemini", "config", "config.json")) or {}
    plugins_meta = host_cfg.get("plugins") if isinstance(host_cfg.get("plugins"), dict) else {}
    plugins_root = os.path.join(HOME, ".gemini", "config", "plugins")
    plugin_servers = 0
    agy_fast_enabled = False
    if os.path.isdir(plugins_root):
        for pname in sorted(os.listdir(plugins_root)):
            pdir = os.path.join(plugins_root, pname)
            if not os.path.isdir(pdir):
                continue
            pmeta = plugins_meta.get(pname)
            if isinstance(pmeta, dict) and pmeta.get("enabled") is False:
                continue
            pjson = _read_json_safe(os.path.join(pdir, "plugin.json"))
            if isinstance(pjson, dict) and pjson.get("disabled") is True and not (isinstance(pmeta, dict) and pmeta.get("enabled") is True):
                continue
            if pname.lower() == "agy-fast":
                agy_fast_enabled = True
            pmcp = _read_json_safe(os.path.join(pdir, "mcp_config.json"))
            if isinstance(pmcp, dict):
                sc, ec = _count_servers_and_eager(pmcp.get("mcpServers") or {}, exclude_code_mode=True)
                plugin_servers += sc
                other_eager += ec

    total_servers = global_servers + plugin_servers + (0 if has_code_mode else 1)
    reasons = []
    if agy_fast_enabled:
        reasons.append("overlapping plugin 'agy-fast' is enabled")
    if total_servers >= AUTO_SERVER_THRESHOLD:
        reasons.append("%d MCP servers >= %d threshold" % (total_servers, AUTO_SERVER_THRESHOLD))
    if other_eager >= AUTO_OTHER_EAGER_THRESHOLD:
        reasons.append("%d other eager tools >= %d threshold" % (other_eager, AUTO_OTHER_EAGER_THRESHOLD))
    recommended = "lazy" if reasons else "eager"
    return {
        "server_count": total_servers,
        "other_eager_tools": other_eager,
        "agy_fast_enabled": agy_fast_enabled,
        "recommended": recommended,
        "reasons": reasons,
    }


def build_guard_env(guard_opts=None):
    if not isinstance(guard_opts, dict):
        return {}
    env = {}
    if guard_opts.get("cache_ttl") is not None:
        env["CODEMODE_CACHE_TTL_SECONDS"] = str(int(guard_opts["cache_ttl"]))
    if guard_opts.get("no_cold_breaker"):
        env["CODEMODE_COLD_BREAKER_TOKENS"] = "0"
    if guard_opts.get("hard_cold_breaker"):
        env["CODEMODE_HARD_COLD_BREAKER"] = "1"
    if guard_opts.get("no_toast"):
        env["CODEMODE_TTL_TOAST"] = "0"
    return env


def _installed_rust_bin():
    return _host_policy.installed_rust_binary(PLUGIN_DIR)


def ensure_rust_binary_built():
    """Auto-build release memir-rust binary on --write when cargo is installed and source is newer."""
    if (os.environ.get("CODEMODE_SKIP_CARGO_BUILD") or "").strip() == "1":
        return os.path.isfile(RUST_BIN)
    manifest = os.path.join(BASE, "rust_memir", "Cargo.toml")
    if not os.path.isfile(manifest) or not shutil.which("cargo"):
        return os.path.isfile(RUST_BIN)
    fresh = _host_policy.rust_binary_freshness(BASE)
    if fresh["target_exists"] and fresh["target_fresh"]:
        return True
    print("Building native Rust engine (cargo build --release)...")
    try:
        cp = subprocess.run(
            ["cargo", "build", "--release", "--manifest-path", manifest],
            cwd=BASE,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        if cp.returncode == 0 and os.path.isfile(RUST_BIN):
            print("Built Rust engine:", RUST_BIN)
            return True
        print("Warning: cargo build --release failed (falling back to existing binary/Python):", (cp.stderr or cp.stdout)[-300:])
    except Exception as exc:
        print("Warning: cargo build skipped:", exc)
    return os.path.isfile(RUST_BIN)


def build_entry(effective_mode="eager", server_mode="split", guard_opts=None, force_python=False):
    inst_rust = _installed_rust_bin()
    inst_worker = os.path.join(PLUGIN_DIR, "worker.py")
    if (not force_python) and os.path.isfile(inst_rust):
        chosen_rust = inst_rust
        chosen_worker = inst_worker if os.path.isfile(inst_worker) else WORKER
        use_rust = True
    elif (not force_python) and os.path.isfile(RUST_BIN):
        chosen_rust = RUST_BIN
        chosen_worker = WORKER
        use_rust = True
    else:
        chosen_rust = ""
        chosen_worker = WORKER
        use_rust = False
    guard_env = build_guard_env(guard_opts)
    if use_rust:
        args = ["--mcp"]
        if server_mode == "readonly":
            args.append("--readonly")
        elif server_mode == "minimal":
            args.append("--minimal")
        env = {
            "MEMIR_PYTHON": PYTHON,
            "MEMIR_WORKER_PATH": chosen_worker,
            "MEMIR_THREADS": "2",
        }
        env.update(guard_env)
        entry = {
            "command": chosen_rust,
            "args": args,
            "env": env,
        }
    else:
        args = ["-u", SERVER]
        if server_mode == "readonly":
            args.append("--readonly")
        elif server_mode == "minimal":
            args.append("--minimal")
        entry = {
            "command": PYTHON,
            "args": args,
        }
        if guard_env:
            entry["env"] = guard_env
    if effective_mode == "eager":
        tools_cfg = {}
        if server_mode in ("split", "readonly"):
            tools_cfg["cm_read"] = {"eager": True}
        if server_mode in ("split", "minimal"):
            tools_cfg["py_exec"] = {"eager": True}
        entry["tools"] = tools_cfg
    return entry


def parse_server_mode_cli(argv):
    """Parse --split / --readonly / --minimal / --mode split|readonly|minimal."""
    chosen = None
    i = 1
    while i < len(argv):
        arg = argv[i]
        val = None
        if arg == "--split":
            val = "split"
        elif arg == "--readonly":
            val = "readonly"
        elif arg == "--minimal":
            val = "minimal"
        elif arg == "--mode":
            if i + 1 >= len(argv):
                return None, "Missing value after --mode (expected: split | readonly | minimal)"
            i += 1
            val = argv[i].strip().lower()
        elif arg.startswith("--mode="):
            val = arg.split("=", 1)[1].strip().lower()
        if val is not None:
            if val not in VALID_SERVER_MODES:
                return None, "Invalid server mode %r (expected: split | readonly | minimal)" % (val,)
            if chosen is not None and chosen != val:
                return None, "Conflicting server mode flags: %r vs %r" % (chosen, val)
            chosen = val
        i += 1
    return chosen, None


def parse_tool_loading_cli(argv):
    """Parse --auto / --lazy / --eager / --tool-loading auto|eager|lazy from argv.

    Returns (mode_or_None, error_or_None).
    """
    chosen = None
    i = 1
    while i < len(argv):
        arg = argv[i]
        val = None
        if arg == "--auto":
            val = "auto"
        elif arg == "--lazy":
            val = "lazy"
        elif arg == "--eager":
            val = "eager"
        elif arg == "--tool-loading":
            if i + 1 >= len(argv):
                return None, "Missing value after --tool-loading (expected: auto | eager | lazy)"
            i += 1
            val = argv[i].strip().lower()
        elif arg.startswith("--tool-loading="):
            val = arg.split("=", 1)[1].strip().lower()
        if val is not None:
            if val not in VALID_TOOL_LOADING:
                return None, "Invalid tool-loading value %r (expected: auto | eager | lazy)" % (val,)
            if chosen is not None and chosen != val:
                return None, "Conflicting tool-loading flags: %r vs %r" % (chosen, val)
            chosen = val
        i += 1
    return chosen, None


def parse_guard_cli(argv):
    """Parse --cache-ttl <sec>, --no-cold-breaker, --hard-cold-breaker, --no-toast, --hud/--no-hud, --enable-audit-app."""
    opts = {
        "cache_ttl": None,
        "no_cold_breaker": False,
        "no_toast": False,
    }
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--no-cold-breaker":
            opts["no_cold_breaker"] = True
        elif arg == "--cold-breaker":
            opts["no_cold_breaker"] = False
        elif arg == "--hard-cold-breaker":
            opts["hard_cold_breaker"] = True
        elif arg == "--soft-cold-breaker":
            opts["hard_cold_breaker"] = False
        elif arg == "--no-toast":
            opts["no_toast"] = True
        elif arg == "--toast":
            opts["no_toast"] = False
        elif arg == "--hud":
            opts["always_hud"] = True
        elif arg == "--no-hud":
            opts["always_hud"] = False
        elif arg == "--enable-audit-app":
            opts["audit_app"] = True
        elif arg in ("--no-audit-app", "--disable-audit-app"):
            opts["audit_app"] = False
        elif arg == "--cache-ttl":
            if i + 1 >= len(argv):
                return None, "Missing integer seconds after --cache-ttl"
            i += 1
            try:
                v = int(argv[i])
                if v < 1:
                    raise ValueError()
                opts["cache_ttl"] = v
            except ValueError:
                return None, "Invalid --cache-ttl %r (expected positive integer seconds)" % (argv[i],)
        elif arg.startswith("--cache-ttl="):
            raw_v = arg.split("=", 1)[1]
            try:
                v = int(raw_v)
                if v < 1:
                    raise ValueError()
                opts["cache_ttl"] = v
            except ValueError:
                return None, "Invalid --cache-ttl %r (expected positive integer seconds)" % (raw_v,)
        i += 1
    return opts, None


def load_saved_prefs():
    prefs_path = os.path.join(PLUGIN_DIR, ".codemode_prefs.json")
    data = _read_json_safe(prefs_path)
    return data if isinstance(data, dict) else {}


def load_saved_tool_loading():
    val = str(load_saved_prefs().get("toolLoading") or "").strip().lower()
    return val if val in VALID_TOOL_LOADING else None


def load_saved_server_mode():
    val = str(load_saved_prefs().get("serverMode") or "").strip().lower()
    return val if val in VALID_SERVER_MODES else None


CONFIG_WRITE_NOTE = (
    "Note: Next turn in open chats will re-read the full prompt uncached; "
    "open a New Chat if context is large."
)


def _resolve_effective_always_hud(guard_opts):
    g = guard_opts if isinstance(guard_opts, dict) else {}
    if g.get("always_hud") is not None:
        return bool(g["always_hud"])
    return bool(load_saved_prefs().get("alwaysHud") is True)


def _resolve_effective_audit_app(guard_opts):
    g = guard_opts if isinstance(guard_opts, dict) else {}
    if g.get("audit_app") is not None:
        return bool(g["audit_app"])
    return bool(load_saved_prefs().get("auditApp") is True)


def save_tool_loading(pref_mode, resolved_mode, server_mode="split", guard_opts=None):
    g = guard_opts if isinstance(guard_opts, dict) else {}
    # v1.5: only persist an explicit TTL; omitted -> model-aware default (Claude 3600s hard, Gemini soft-warn)
    ttl_val = int(g["cache_ttl"]) if g.get("cache_ttl") is not None else None
    cold_breaker = not bool(g.get("no_cold_breaker"))
    hard_cold_breaker = bool(g.get("hard_cold_breaker"))
    ttl_toast = not bool(g.get("no_toast"))
    always_hud = _resolve_effective_always_hud(g)
    audit_app = _resolve_effective_audit_app(g)
    payload = {
        "toolLoading": pref_mode,
        "resolvedMode": resolved_mode,
        "serverMode": server_mode,
        "coldBreaker": cold_breaker,
        "hardColdBreaker": hard_cold_breaker,
        "ttlToast": ttl_toast,
        "alwaysHud": always_hud,
        "auditApp": audit_app,
    }
    if ttl_val is not None:
        payload["cacheTtlSeconds"] = ttl_val
    try:
        os.makedirs(PLUGIN_DIR, exist_ok=True)
        prefs_path = os.path.join(PLUGIN_DIR, ".codemode_prefs.json")
        with open(prefs_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except OSError:
        pass


def infer_entry_server_mode(entry):
    if not isinstance(entry, dict):
        return None
    args = entry.get("args") or []
    if "--readonly" in args or "--mode=readonly" in args:
        return "readonly"
    if "--minimal" in args or "--mode=minimal" in args:
        return "minimal"
    return "split"


def resolve_server_mode(cli_srv_mode, existing_entry=None):
    if cli_srv_mode in VALID_SERVER_MODES:
        return cli_srv_mode
    env_m = (os.environ.get("CODEMODE_MODE") or "").strip().lower()
    if env_m in VALID_SERVER_MODES:
        return env_m
    saved = load_saved_server_mode()
    if saved in VALID_SERVER_MODES:
        return saved
    inferred = infer_entry_server_mode(existing_entry)
    return inferred if inferred in VALID_SERVER_MODES else "split"


def infer_entry_tool_loading(entry):
    if not isinstance(entry, dict):
        return None
    tools = entry.get("tools")
    if isinstance(tools, dict):
        for tname in ("py_exec", "cm_read"):
            cfg = tools.get(tname)
            if isinstance(cfg, dict) and cfg.get("eager") is True:
                return "eager"
    return "lazy"


def resolve_tool_loading(cli_mode, existing_entry=None, assessment=None, force_eager=False):
    """Return (pref_mode, effective_mode, detail_str)."""
    if assessment is None:
        assessment = assess_host_mcp_pressure()

    auto_healed_sticky_eager = False
    if cli_mode in VALID_TOOL_LOADING:
        pref = cli_mode
    else:
        env_mode = (os.environ.get("CODEMODE_TOOL_LOADING") or "").strip().lower()
        if env_mode in VALID_TOOL_LOADING:
            pref = env_mode
        else:
            saved = load_saved_tool_loading()
            if saved in VALID_TOOL_LOADING:
                if saved == "eager" and assessment["recommended"] == "lazy" and not force_eager:
                    pref = "auto"
                    auto_healed_sticky_eager = True
                else:
                    pref = saved
            else:
                inferred = infer_entry_tool_loading(existing_entry)
                if inferred == "lazy":
                    # Preserve manually configured lazy entries across upgrades
                    pref = "lazy"
                else:
                    pref = "auto"

    if pref == "auto":
        effective = assessment["recommended"]
        if assessment["reasons"]:
            prefix = "auto -> %s (auto-healed sticky eager: " if auto_healed_sticky_eager else "auto -> %s ("
            detail = prefix % effective + "; ".join(assessment["reasons"]) + ")"
        else:
            detail = "auto -> %s (%d MCP server(s); light setup)" % (effective, assessment["server_count"])
    else:
        effective = pref
        detail = "%s (explicit%s)" % (pref, "; --unsafe-force-eager" if (pref == "eager" and force_eager) else "")
    return pref, effective, detail


def _unique_backup_path(base_path):
    cand = base_path
    n = 1
    while os.path.exists(cand):
        cand = "%s-%d" % (base_path, n)
        n += 1
    return cand


def snippet(effective_mode="eager", server_mode="split", guard_opts=None, force_python=False):
    return json.dumps(
        {
            "mcpServers": {
                "code-mode": build_entry(
                    effective_mode,
                    server_mode=server_mode,
                    guard_opts=guard_opts,
                    force_python=force_python,
                )
            }
        },
        ensure_ascii=False,
        indent=2,
    )


def _format_guard_cli_flags(guard_opts):
    if not isinstance(guard_opts, dict):
        return ""
    parts = []
    if guard_opts.get("cache_ttl") is not None:
        parts.append("--cache-ttl %d" % int(guard_opts["cache_ttl"]))
    if guard_opts.get("no_cold_breaker"):
        parts.append("--no-cold-breaker")
    if guard_opts.get("hard_cold_breaker"):
        parts.append("--hard-cold-breaker")
    if guard_opts.get("no_toast"):
        parts.append("--no-toast")
    if _resolve_effective_always_hud(guard_opts):
        parts.append("--hud")
    return (" " + " ".join(parts)) if parts else ""


def install_plugin(pref_mode="auto", effective_mode="eager", server_mode="split", guard_opts=None):
    if not os.path.isdir(PLUGIN_SRC):
        print("Plugin folder not found, skipping:", PLUGIN_SRC)
        return
    plugins_root = os.path.dirname(PLUGIN_DIR)
    os.makedirs(plugins_root, exist_ok=True)
    for name in sorted(os.listdir(plugins_root)):
        src = os.path.join(plugins_root, name)
        if name.startswith("code-mode.bak-") and os.path.isdir(src):
            os.makedirs(BACKUP_DIR, exist_ok=True)
            dst = _unique_backup_path(os.path.join(BACKUP_DIR, name))
            shutil.move(src, dst)
            print("Moved legacy plugin backup:", dst)
    if os.path.isdir(PLUGIN_DIR):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        backup = _unique_backup_path(os.path.join(BACKUP_DIR, "code-mode.bak-" + time.strftime("%Y%m%d-%H%M%S")))
        shutil.copytree(PLUGIN_DIR, backup)
        print("Backed up plugin:", backup)
    shutil.copytree(PLUGIN_SRC, PLUGIN_DIR, dirs_exist_ok=True)
    # Bundle server.py + worker.py + cm_helpers.py + session_start.py + context_guard.py + memir/
    # inside the plugin directory so Terminal Sandbox, Swarm subagents, and bundled hooks stay 100% synced.
    plugin_server = os.path.join(PLUGIN_DIR, "server.py")
    plugin_worker = os.path.join(PLUGIN_DIR, "worker.py")
    plugin_helpers = os.path.join(PLUGIN_DIR, "cm_helpers.py")
    plugin_hook_script = os.path.join(PLUGIN_DIR, "session_start.py")
    plugin_guard_script = os.path.join(PLUGIN_DIR, "context_guard.py")
    plugin_audit_script = os.path.join(PLUGIN_DIR, "context_audit.py")
    plugin_audit_app = os.path.join(PLUGIN_DIR, "audit_app_server.py")
    memir_src = os.path.join(BASE, "memir")
    plugin_memir = os.path.join(PLUGIN_DIR, "memir")
    if os.path.isfile(SERVER):
        shutil.copy2(SERVER, plugin_server)
    if os.path.isfile(WORKER):
        shutil.copy2(WORKER, plugin_worker)
    if os.path.isfile(HELPERS):
        shutil.copy2(HELPERS, plugin_helpers)
    if os.path.isfile(SESSION_START):
        shutil.copy2(SESSION_START, plugin_hook_script)
    if os.path.isfile(CONTEXT_GUARD):
        shutil.copy2(CONTEXT_GUARD, plugin_guard_script)
    if os.path.isfile(CONTEXT_AUDIT):
        shutil.copy2(CONTEXT_AUDIT, plugin_audit_script)
    if os.path.isfile(AUDIT_APP_SERVER):
        shutil.copy2(AUDIT_APP_SERVER, plugin_audit_app)
    if os.path.isdir(memir_src):
        shutil.copytree(memir_src, plugin_memir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # Install native Rust binary right next to PLUGIN_DIR/worker.py so Windows cargo builds never hit LNK1104 locks
    if os.path.isfile(RUST_BIN):
        inst_rust = _installed_rust_bin()
        ok_bin, swapped, bin_err = _host_policy.copy_binary_lock_safe(RUST_BIN, inst_rust)
        if ok_bin:
            if swapped:
                print("[ACTION] Hot-swapped live memir-rust binary -> reload MCP in Antigravity:", inst_rust)
            else:
                print("Installed Rust binary:", inst_rust)
        else:
            print("Warning: could not copy memir-rust to plugin dir:", bin_err)
    # Also sync the 3 skills directly to ~/.gemini/config/skills/ (and ~/.gemini/antigravity/skills/ when present)
    # so top-level `/codemode-audit` (without `code-mode:` prefix) and `... -> Customizations -> Skills` show up on all IDE/App/CLI surfaces.
    src_skills_root = os.path.join(PLUGIN_SRC, "skills")
    if os.path.isdir(src_skills_root):
        target_skill_roots = [GLOBAL_SKILLS_DIR]
        if os.path.isdir(os.path.dirname(LEGACY_AGY_SKILLS_DIR)):
            target_skill_roots.append(LEGACY_AGY_SKILLS_DIR)
        for sroot in target_skill_roots:
            os.makedirs(sroot, exist_ok=True)
            for sk in BUNDLED_SKILL_NAMES:
                sk_src = os.path.join(src_skills_root, sk)
                if os.path.isdir(sk_src):
                    shutil.copytree(
                        sk_src,
                        os.path.join(sroot, sk),
                        dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                    )
    # Use bare `python` when available on PATH so hooks.json works identically in CMD, PowerShell, and Git Bash.
    if shutil.which("python"):
        py_cmd = "python"
    elif " " not in PYTHON:
        py_cmd = PYTHON
    else:
        py_cmd = "python"
    # MCP App dashboard (`audit_app_server.py`) is opt-in (--enable-audit-app) to save an MCP server slot
    # and prevent Antigravity customization_budget eviction on heavy hosts.
    plugin_mcp_path = os.path.join(PLUGIN_DIR, "mcp_config.json")
    enable_audit_app = _resolve_effective_audit_app(guard_opts)
    if enable_audit_app:
        plugin_mcp_payload = {
            "mcpServers": {
                "audit": {
                    "command": PYTHON if os.path.isfile(PYTHON) else py_cmd,
                    "args": ["-u", "${PLUGIN_ROOT}/audit_app_server.py"],
                    "tools": {"context_audit": {"eager": False}},
                }
            }
        }
        with open(plugin_mcp_path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(plugin_mcp_payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    elif os.path.isfile(plugin_mcp_path):
        try:
            os.unlink(plugin_mcp_path)
            print("Removed opt-in audit MCP server config (pass --enable-audit-app to re-enable):", plugin_mcp_path)
        except OSError:
            pass
    hook_target = plugin_hook_script if os.path.isfile(plugin_hook_script) else SESSION_START
    hook_cmd = '%s -u "%s"' % (py_cmd, hook_target.replace("\\", "/"))
    guard_target = plugin_guard_script if os.path.isfile(plugin_guard_script) else CONTEXT_GUARD
    extra_flags = _format_guard_cli_flags(guard_opts)
    guard_base = '%s -u "%s"' % (py_cmd, guard_target.replace("\\", "/"))
    guard_pre_inv_cmd = "%s --event PreInvocation%s" % (guard_base, extra_flags)
    guard_pre_tool_cmd = "%s --event PreToolUse%s" % (guard_base, extra_flags)
    guard_stop_cmd = "%s --event Stop%s" % (guard_base, extra_flags)
    hooks_payload = {
        "code-mode-snapshot": {
            "SessionStart": [
                {
                    "type": "command",
                    "command": hook_cmd,
                    "timeout": 5,
                }
            ]
        },
        "code-mode-context-guard": {
            "PreInvocation": [
                {
                    "type": "command",
                    "command": guard_pre_inv_cmd,
                    "timeout": 5,
                }
            ],
            "PreToolUse": [
                {
                    "matcher": PRE_TOOL_MATCHER,
                    "hooks": [
                        {
                            "type": "command",
                            "command": guard_pre_tool_cmd,
                            "timeout": 5,
                        }
                    ],
                }
            ],
            "Stop": [
                {
                    "type": "command",
                    "command": guard_stop_cmd,
                    "timeout": 5,
                }
            ],
        },
    }
    with open(os.path.join(PLUGIN_DIR, "hooks.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(hooks_payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    save_tool_loading(pref_mode, effective_mode, server_mode=server_mode, guard_opts=guard_opts)
    print("Installed plugin:", PLUGIN_DIR)


def do_uninstall(no_plugin=False):
    removed_any = False
    found = [p for p in MCP_CANDIDATES if os.path.exists(p)]
    for path in found:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = fh.read().strip()
            data = json.loads(raw) if raw else {}
        except (OSError, ValueError) as exc:
            print("Skipped", path, "-", exc)
            continue
        servers = data.get("mcpServers")
        if isinstance(servers, dict) and "code-mode" in servers:
            backup = _unique_backup_path(path + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(path, backup)
            print("Backed up MCP config:", backup)
            del servers["code-mode"]
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            print("Removed 'code-mode' from:", path)
            removed_any = True

    # Remove only code-mode keys from global hooks.json if present (preserve all other plugins' hooks)
    global_hooks = os.path.join(HOME, ".gemini", "config", "hooks.json")
    if os.path.isfile(global_hooks):
        hdata = _read_json_safe(global_hooks)
        if isinstance(hdata, dict):
            removed_keys = [k for k in ("code-mode-snapshot", "code-mode-context-guard") if k in hdata]
            if removed_keys:
                backup = _unique_backup_path(global_hooks + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
                shutil.copy2(global_hooks, backup)
                for k in removed_keys:
                    del hdata[k]
                with open(global_hooks, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(hdata, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
                print("Removed %s from: %s" % (", ".join(removed_keys), global_hooks))
                removed_any = True

    if not no_plugin and os.path.isdir(PLUGIN_DIR):
        os.makedirs(BACKUP_DIR, exist_ok=True)
        backup = _unique_backup_path(os.path.join(BACKUP_DIR, "code-mode.uninstalled-" + time.strftime("%Y%m%d-%H%M%S")))
        shutil.copytree(PLUGIN_DIR, backup)
        shutil.rmtree(PLUGIN_DIR)
        print("Backed up and removed plugin:", PLUGIN_DIR)
        print("Backup saved at:", backup)
        removed_any = True
    if not no_plugin:
        for sroot in (GLOBAL_SKILLS_DIR, LEGACY_AGY_SKILLS_DIR):
            for sk in BUNDLED_SKILL_NAMES:
                sk_dir = os.path.join(sroot, sk)
                if os.path.isdir(sk_dir):
                    shutil.rmtree(sk_dir, ignore_errors=True)
                    removed_any = True

    if not removed_any:
        print("Nothing to uninstall (no 'code-mode' MCP entry or plugin found).")
    else:
        print("\nUninstall complete. Restart Antigravity to apply changes.")
    return 0


def do_doctor():
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        tag = "[OK]" if cond else "[!!]"
        if not cond:
            ok = False
        print("%s %s%s" % (tag, label, (" — " + detail) if detail else ""))

    def warn(label, detail=""):
        print("[WARN] %s%s" % (label, (" — " + detail) if detail else ""))

    check(os.path.exists(PYTHON), "Python interpreter", PYTHON)
    check(os.path.exists(SERVER), "server.py", SERVER)
    check(os.path.exists(WORKER), "worker.py", WORKER)
    check(os.path.exists(HELPERS), "cm_helpers.py", HELPERS)
    check(os.path.exists(SESSION_START), "session_start.py", SESSION_START)
    check(os.path.exists(CONTEXT_GUARD), "context_guard.py", CONTEXT_GUARD)

    mcp_installed = []
    for path in MCP_CANDIDATES:
        if not os.path.exists(path):
            continue
        data = _read_json_safe(path)
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers") or {}
        if isinstance(servers, dict):
            entry = servers.get("code-mode")
            if isinstance(entry, dict):
                mcp_installed.append((path, entry))

    check(
        bool(mcp_installed),
        "MCP config registered",
        mcp_installed[0][0] if mcp_installed else "run --write to register",
    )
    active_mode = "eager"
    active_server_mode = "split"
    saved_pref = load_saved_tool_loading() or "auto"
    active_uses_rust = False
    if mcp_installed:
        entry = mcp_installed[0][1]
        cmd_str = str(entry.get("command") or "")
        args = entry.get("args") or []
        real_server = os.path.normcase(os.path.realpath(SERVER))
        real_rust = os.path.normcase(os.path.realpath(RUST_BIN))
        inst_rust_path = _installed_rust_bin()
        real_inst_rust = os.path.normcase(os.path.realpath(inst_rust_path))
        real_cmd = os.path.normcase(os.path.realpath(cmd_str)) if cmd_str else ""
        points_py = any(os.path.normcase(os.path.realpath(str(a))) == real_server for a in args)
        points_rust = (
            (os.path.isfile(RUST_BIN) and real_cmd == real_rust)
            or (os.path.isfile(inst_rust_path) and real_cmd == real_inst_rust)
        )
        points_here = points_py or points_rust
        active_uses_rust = points_rust
        check(
            points_here,
            "MCP config points to this engine",
            ("memir-rust (native Rust + lazy worker.py)" if points_rust else str(args)),
        )

        active_mode = infer_entry_tool_loading(entry) or "lazy"
        active_server_mode = infer_entry_server_mode(entry) or "split"
        disabled_tools = entry.get("disabledTools") or []
        expected_primary = "cm_read" if active_server_mode == "readonly" else "py_exec"
        t_cfg = ((entry.get("tools") or {}).get(expected_primary) or {}) if isinstance(entry.get("tools"), dict) else {}
        primary_enabled = (
            entry.get("disabled") is not True
            and expected_primary not in disabled_tools
            and (not isinstance(t_cfg, dict) or t_cfg.get("enabled") is not False)
        )
        check(
            primary_enabled,
            "%s enabled in mcp_config.json" % expected_primary,
            "server_mode=%s, loading=%s (pref=%s%s)"
            % (
                active_server_mode,
                active_mode,
                saved_pref,
                "; call_mcp_tool — immune to eager-budget eviction" if active_mode == "lazy" else "; direct eager tool",
            ),
        )

    plugin_rules = os.path.join(PLUGIN_DIR, "rules", "AGENTS.md")
    plugin_hooks = os.path.join(PLUGIN_DIR, "hooks.json")
    plugin_cli = os.path.join(PLUGIN_DIR, "cm_helpers.py")
    plugin_guard = os.path.join(PLUGIN_DIR, "context_guard.py")
    plugin_srv = os.path.join(PLUGIN_DIR, "server.py")
    check(os.path.isfile(plugin_rules), "Antigravity plugin rules", plugin_rules)
    hooks_data = _read_json_safe(plugin_hooks) if os.path.isfile(plugin_hooks) else None
    guard_section = (hooks_data.get("code-mode-context-guard") or {}) if isinstance(hooks_data, dict) else {}
    pre_tool_list = guard_section.get("PreToolUse") if isinstance(guard_section.get("PreToolUse"), list) else []
    pre_tool_matcher = str((pre_tool_list[0] or {}).get("matcher") or "") if pre_tool_list and isinstance(pre_tool_list[0], dict) else ""
    hooks_registered = (
        isinstance(hooks_data, dict)
        and isinstance((hooks_data.get("code-mode-snapshot") or {}).get("SessionStart"), list)
        and isinstance(guard_section.get("PreInvocation"), list)
        and bool(pre_tool_list)
        and "call_mcp_tool" in pre_tool_matcher
        and isinstance(guard_section.get("Stop"), list)
    )
    check(
        hooks_registered,
        "Antigravity hooks.json (SessionStart + ContextGuard + Stop)",
        plugin_hooks if hooks_registered else "run --write to register SessionStart/PreInvocation/PreToolUse/Stop hooks",
    )
    check(os.path.isfile(plugin_guard), "Bundled context_guard.py hook", plugin_guard)
    plugin_audit = os.path.join(PLUGIN_DIR, "context_audit.py")
    plugin_skills_dir = os.path.join(PLUGIN_DIR, "skills")
    installed_skills = [
        sk for sk in BUNDLED_SKILL_NAMES if os.path.isfile(os.path.join(plugin_skills_dir, sk, "SKILL.md"))
    ]
    global_skills = [
        sk for sk in BUNDLED_SKILL_NAMES if os.path.isfile(os.path.join(GLOBAL_SKILLS_DIR, sk, "SKILL.md"))
    ]
    check(
        os.path.isfile(plugin_audit) and len(installed_skills) == len(BUNDLED_SKILL_NAMES) and len(global_skills) == len(BUNDLED_SKILL_NAMES),
        "Bundled & global skills (/codemode-audit) + context_audit.py",
        "%s (plugin + %s: /%s)" % (plugin_audit, GLOBAL_SKILLS_DIR, ", /".join(global_skills))
        if (os.path.isfile(plugin_audit) and len(installed_skills) == len(BUNDLED_SKILL_NAMES) and len(global_skills) == len(BUNDLED_SKILL_NAMES))
        else "missing — run --write to sync plugin & global ~/.gemini/config/skills/",
    )
    pjson_path = os.path.join(PLUGIN_DIR, "plugin.json")
    pjson_data = _read_json_safe(pjson_path) if os.path.isfile(pjson_path) else None
    p_prompts = pjson_data.get("suggestedPrompts") if isinstance(pjson_data, dict) else None
    p_logo_rel = str(pjson_data.get("logo") or "") if isinstance(pjson_data, dict) else ""
    p_logo_ok = bool(p_logo_rel) and os.path.isfile(os.path.join(PLUGIN_DIR, p_logo_rel))
    p_readme_ok = os.path.isfile(os.path.join(PLUGIN_DIR, "README.md"))
    p_audit_app_script_ok = os.path.isfile(os.path.join(PLUGIN_DIR, "audit_app_server.py"))
    p_audit_app_enabled = os.path.isfile(os.path.join(PLUGIN_DIR, "mcp_config.json"))
    p_ui_ok = (
        isinstance(pjson_data, dict)
        and bool(pjson_data.get("$schema"))
        and isinstance(p_prompts, list)
        and 1 <= len(p_prompts) <= 3
        and p_logo_ok
        and p_readme_ok
        and p_audit_app_script_ok
    )
    check(
        p_ui_ok,
        "Antigravity Plugin v1 UI & Audit App bundle (Plugins sidebar + Overview)",
        "%s (%d starter chips, %s, audit-app MCP=%s)"
        % (
            pjson_data.get("displayName", "code-mode"),
            len(p_prompts or []),
            p_logo_rel,
            "enabled" if p_audit_app_enabled else "opt-in off (pass --enable-audit-app)",
        )
        if p_ui_ok
        else "incomplete — run --write to sync plugin UI & audit app bundle",
    )
    prefs_now = load_saved_prefs()
    raw_ttl = prefs_now.get("cacheTtlSeconds")
    env_ttl = (os.environ.get("CODEMODE_CACHE_TTL_SECONDS") or "").strip()
    hard_gemini_on = bool(prefs_now.get("hardColdBreaker") is True) or (os.environ.get("CODEMODE_HARD_COLD_BREAKER") or "").strip().lower() in ("1", "true", "yes", "on")
    if env_ttl:
        ttl_desc = "TTL=%ss (env override)" % env_ttl
    elif isinstance(raw_ttl, (int, float)) and not isinstance(raw_ttl, bool) and raw_ttl > 0:
        ttl_desc = "TTL=%ds (explicit)" % int(raw_ttl)
    else:
        ttl_desc = "TTL=model-aware (Claude 3600s hard, Gemini %s)" % ("1800s hard opt-in" if hard_gemini_on else "0-token soft-warn")
    cb_on = prefs_now.get("coldBreaker", True) is not False and (os.environ.get("CODEMODE_COLD_BREAKER_TOKENS") or "").strip() != "0"
    toast_on = prefs_now.get("ttlToast", True) is not False and (os.environ.get("CODEMODE_TTL_TOAST") or "").strip() != "0"
    hud_on = bool(prefs_now.get("alwaysHud") is True) or (os.environ.get("CODEMODE_ALWAYS_HUD") or "").strip().lower() in ("1", "true", "yes", "on")
    check(
        hooks_registered and os.path.isfile(plugin_guard),
        "Cache & GUI Guard status",
        "ColdCacheBreaker=%s (>=180K, %s), SessionHandoff=enabled (<=4200B / <=5500B startup, 24h), GUIGate=enabled (>=120K, 300s debounce), TTLToast=%s, AlwaysHUD=%s"
        % ("enabled" if cb_on else "disabled", ttl_desc, "enabled" if toast_on else "disabled", "enabled" if hud_on else "disabled (pass --hud to show on every turn)"),
    )
    # Full SHA-256 sync check across ALL bundled plugin scripts, rules, and shared host_policy
    sync_pairs = [
        ("server.py", SERVER, plugin_srv),
        ("worker.py", WORKER, os.path.join(PLUGIN_DIR, "worker.py")),
        ("cm_helpers.py", HELPERS, plugin_cli),
        ("session_start.py", SESSION_START, os.path.join(PLUGIN_DIR, "session_start.py")),
        ("context_guard.py", CONTEXT_GUARD, os.path.join(PLUGIN_DIR, "context_guard.py")),
        ("context_audit.py", CONTEXT_AUDIT, os.path.join(PLUGIN_DIR, "context_audit.py")),
        ("audit_app_server.py", AUDIT_APP_SERVER, os.path.join(PLUGIN_DIR, "audit_app_server.py")),
        ("rules/AGENTS.md", os.path.join(PLUGIN_SRC, "rules", "AGENTS.md"), os.path.join(PLUGIN_DIR, "rules", "AGENTS.md")),
        ("memir/host_policy.py", os.path.join(BASE, "memir", "host_policy.py"), os.path.join(PLUGIN_DIR, "memir", "host_policy.py")),
    ]
    drifted_files = []
    for label, src_p, dst_p in sync_pairs:
        if os.path.isfile(src_p):
            s_sha = _host_policy.sha256_file(src_p)
            d_sha = _host_policy.sha256_file(dst_p)
            if not s_sha or s_sha != d_sha:
                drifted_files.append(label)
    check(
        len(drifted_files) == 0,
        "Bundled plugin files SHA-256 synced with repo (%d/%d)" % (len(sync_pairs) - len(drifted_files), len(sync_pairs)),
        "all synced" if not drifted_files else "drifted/missing: %s — run --write to sync" % ", ".join(drifted_files),
    )

    # 3-way Rust binary freshness check (source mtime <= target release == installed plugin binary)
    inst_rust = _installed_rust_bin()
    if active_uses_rust or os.path.isfile(RUST_BIN) or os.path.isfile(inst_rust):
        fresh = _host_policy.rust_binary_freshness(BASE, installed_bin=inst_rust)
        check(
            fresh["target_exists"] and fresh["target_fresh"],
            "Rust release binary up to date with rust_memir/src/*.rs",
            fresh["target_bin"] if (fresh["target_exists"] and fresh["target_fresh"]) else (
                "stale vs %s — run: cargo build --release --manifest-path rust_memir/Cargo.toml && python install_antigravity.py --write"
                % (os.path.basename(fresh["newest_src_file"] or "src/*.rs"),)
            ),
        )
        if active_uses_rust:
            active_cmd = str((mcp_installed[0][1].get("command") if mcp_installed else "") or "")
            if os.path.normcase(os.path.abspath(active_cmd)) == os.path.normcase(os.path.abspath(inst_rust)):
                check(
                    fresh["installed_synced"],
                    "Installed PLUGIN_DIR memir-rust SHA-256 matches target/release",
                    inst_rust if fresh["installed_synced"] else "stale — run: python install_antigravity.py --write",
                )
    cli_ok = False
    cli_detail = "missing — run --write to bundle sandbox CLI"
    if os.path.isfile(plugin_cli):
        try:
            cp = subprocess.run([PYTHON, "-u", plugin_cli, "--help"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
            cli_ok = cp.returncode == 0 and "MemIR-MCP CLI" in cp.stdout
            cli_detail = plugin_cli if cli_ok else (cp.stderr.strip() or "exit %d" % cp.returncode)
        except Exception as exc:
            cli_detail = str(exc)
    check(cli_ok, "Bundled plugin sandbox CLI (cm_helpers.py)", cli_detail)

    assessment = assess_host_mcp_pressure()
    if assessment["agy_fast_enabled"]:
        warn(
            "Overlapping plugin 'agy-fast' is also enabled",
            "running both increases Antigravity eager-tool budget pressure and runs duplicate SessionStart hooks/AGENTS.md. "
            "Disable one plugin or run: python install_antigravity.py --write --auto",
        )
    if active_mode == "eager" and assessment["recommended"] == "lazy":
        check(
            False,
            "Eager tool-loading eviction risk (HARD FAIL)",
            "%s — Antigravity evicts eager cm_read/py_exec on coding agents under heavy MCP load. "
            "Fix now: python install_antigravity.py --write --auto" % "; ".join(assessment["reasons"]),
        )
    elif saved_pref == "eager" and assessment["recommended"] == "lazy":
        check(
            False,
            "Sticky eager preference in .codemode_prefs.json",
            "saved toolLoading='eager' conflicts with heavy host (%s) — run: python install_antigravity.py --write --auto"
            % "; ".join(assessment["reasons"]),
        )
    if assessment["server_count"] >= 8 and mcp_installed:
        cfg_data = _read_json_safe(mcp_installed[0][0]) or {}
        srv_names = sorted((cfg_data.get("mcpServers") or {}).keys())
        if srv_names:
            print(
                "[INFO] Host MCP slots (%d >= 8 -> Lazy mode): %s — disable unused servers below 8 to unlock safe Eager mode"
                % (assessment["server_count"], ", ".join(srv_names))
            )

    # Read-only handoff state hygiene check (ZERO mutation inside --doctor!)
    try:
        import context_guard as _cg

        hdir = _cg._handoff_fallback_dir()
        rem = sum(1 for fn in os.listdir(hdir) if fn.endswith(".ir")) if os.path.isdir(hdir) else 0
        check(
            rem <= _cg.HANDOFF_MAX_FILES,
            "Local handoff state hygiene (~/.memir-mcp/handoffs, read-only)",
            "%d active .ir file(s)" % rem if rem <= _cg.HANDOFF_MAX_FILES else "%d .ir files (>%d limit — will auto-prune on next Stop hook)" % (rem, _cg.HANDOFF_MAX_FILES),
        )
    except Exception:
        pass

    # Live SessionStart hook smoke test (zero-mutation CODEMODE_DOCTOR_PROBE=1, prefers installed script)
    probe_env = os.environ.copy()
    probe_env["CODEMODE_DOCTOR_PROBE"] = "1"
    probe_ss = os.path.join(PLUGIN_DIR, "session_start.py") if os.path.isfile(os.path.join(PLUGIN_DIR, "session_start.py")) else SESSION_START
    probe_cg = os.path.join(PLUGIN_DIR, "context_guard.py") if os.path.isfile(os.path.join(PLUGIN_DIR, "context_guard.py")) else CONTEXT_GUARD
    hook_ok = False
    hook_detail = ""
    try:
        t0 = time.perf_counter()
        hp = subprocess.run(
            [PYTHON, "-u", probe_ss],
            input=json.dumps({"workspaceDir": BASE}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=probe_env,
            timeout=5,
        )
        ms = (time.perf_counter() - t0) * 1000.0
        hdata = json.loads(hp.stdout.strip() or "{}")
        msg = ((hdata.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("systemMessage", "")
        hook_ok = hp.returncode == 0 and "[code-mode startup snapshot]" in msg and len(msg.encode("utf-8")) <= 5500
        hook_detail = "%.0fms | %dB | %s" % (ms, len(msg.encode("utf-8")), "installed" if probe_ss != SESSION_START else "repo")
    except Exception as exc:
        hook_detail = str(exc)
    check(hook_ok, "Live SessionStart snapshot hook (read-only probe)", hook_detail)

    # Live ContextGuard hook smoke test (zero-mutation CODEMODE_DOCTOR_PROBE=1, fail-open + latency check)
    guard_ok = False
    guard_detail = ""
    try:
        t0 = time.perf_counter()
        gp = subprocess.run(
            [PYTHON, "-u", probe_cg, "--event", "PreInvocation"],
            input=json.dumps({"hookEventName": "PreInvocation", "workspacePaths": [BASE]}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=probe_env,
            timeout=5,
        )
        ms = (time.perf_counter() - t0) * 1000.0
        gdata = json.loads(gp.stdout.strip() or "{}")
        guard_ok = gp.returncode == 0 and isinstance(gdata, dict)
        guard_detail = "%.0fms | mode=%s | %s" % (ms, active_server_mode, "installed" if probe_cg != CONTEXT_GUARD else "repo")
    except Exception as exc:
        guard_detail = str(exc)
    check(guard_ok, "Live ContextGuard PreInvocation hook (read-only probe)", guard_detail)

    # Live JSON-RPC smoke test against active server (Rust native or Python server.py)
    live_ok = False
    live_detail = ""
    schema_ok = False
    schema_detail = ""
    try:
        live_env = os.environ.copy()
        if mcp_installed:
            active_entry = mcp_installed[0][1]
            entry_cmd = str(active_entry.get("command") or "").strip()
            entry_args = [str(a) for a in (active_entry.get("args") or [])]
            entry_env = active_entry.get("env") or {}
            if isinstance(entry_env, dict):
                for ek, ev in entry_env.items():
                    if isinstance(ek, str) and ev is not None:
                        live_env[ek] = str(ev)
            srv_cmd = [entry_cmd] + entry_args if entry_cmd else ([RUST_BIN, "--mcp"] if (active_uses_rust and os.path.isfile(RUST_BIN)) else [PYTHON, "-u", SERVER])
        else:
            if active_uses_rust and os.path.isfile(RUST_BIN):
                srv_cmd = [RUST_BIN, "--mcp"]
                live_env["MEMIR_PYTHON"] = PYTHON
                live_env["MEMIR_WORKER_PATH"] = WORKER
                live_env["MEMIR_THREADS"] = "2"
            else:
                srv_cmd = [PYTHON, "-u", SERVER]
            if active_server_mode == "readonly":
                srv_cmd.append("--readonly")
            elif active_server_mode == "minimal":
                srv_cmd.append("--minimal")
        proc = subprocess.Popen(
            srv_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=live_env,
        )
        try:
            def rpc(req_id, method, params=None):
                msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
                if params is not None:
                    msg["params"] = params
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError("no response: " + proc.stderr.read())
                return json.loads(line)

            init = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "doctor"}})
            ver = init["result"]["serverInfo"]["version"]
            tlist = rpc(2, "tools/list")
            tools = tlist["result"]["tools"]
            sizes = [(t["name"], len(json.dumps(t, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))) for t in tools]
            schema_ok = bool(sizes) and all(sz <= EAGER_SCHEMA_LIMIT_BYTES for _, sz in sizes)
            schema_detail = ", ".join("%s=%dB" % (n, sz) for n, sz in sizes) + (" (limit <=%dB)" % EAGER_SCHEMA_LIMIT_BYTES)
            live_parts = ["v%s (%s)" % (ver, active_server_mode)]
            live_ok = True
            if active_server_mode in ("split", "readonly"):
                r_ro = rpc(3, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "paths": ["server.py"], "cwd": BASE}})
                ro_txt = r_ro["result"]["content"][0]["text"]
                if r_ro["result"].get("isError") or "server.py" not in ro_txt:
                    live_ok = False
                live_parts.append("cm_read=OK")
            if active_server_mode in ("split", "minimal"):
                res = rpc(
                    4,
                    "tools/call",
                    {
                        "name": "py_exec",
                        "arguments": {
                            "code": (
                                "assert all(callable(globals().get(k)) for k in "
                                "('find_files','grep','fuzzy_files','git','git_diff_summary','batch_search',"
                                "'outline','read_slices','apply_edits','undo_edits','run_checks','use_venv','venv_exec','state'))\n"
                                "print(len(find_files('*.py')), state().splitlines()[0])"
                            ),
                            "cwd": BASE,
                        },
                    },
                )
                txt = res["result"]["content"][0]["text"]
                rpc(5, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
                if res["result"].get("isError") or "Session RAM" not in txt:
                    live_ok = False
                live_parts.append(txt.replace("\n", " "))
            live_detail = " | ".join(live_parts)
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.wait(timeout=5)
    except Exception as exc:
        live_detail = str(exc)

    check(schema_ok, "Compact MCP tool schemas", schema_detail)
    check(live_ok, "Live MCP JSON-RPC + helpers check", live_detail)
    print("\nDoctor result:", "HEALTHY" if ok else "ISSUES FOUND")
    return 0 if ok else 1


def main():
    write_mode = "--write" in sys.argv
    no_plugin = "--no-plugin" in sys.argv
    uninstall_mode = "--uninstall" in sys.argv
    doctor_mode = "--doctor" in sys.argv
    force_python = "--python" in sys.argv
    unsafe_force_eager = "--unsafe-force-eager" in sys.argv

    cli_mode, err = parse_tool_loading_cli(sys.argv)
    if err:
        print("Error:", err, file=sys.stderr)
        return 2
    cli_srv_mode, err2 = parse_server_mode_cli(sys.argv)
    if err2:
        print("Error:", err2, file=sys.stderr)
        return 2
    guard_opts, err3 = parse_guard_cli(sys.argv)
    if err3:
        print("Error:", err3, file=sys.stderr)
        return 2

    if doctor_mode:
        return do_doctor()
    if uninstall_mode:
        return do_uninstall(no_plugin=no_plugin)

    found = [p for p in MCP_CANDIDATES if os.path.exists(p)]
    default_gemini_cfg = MCP_CANDIDATES[0]
    existing_entry = None
    for p in found:
        data = _read_json_safe(p)
        if isinstance(data, dict):
            ent = (data.get("mcpServers") or {}).get("code-mode")
            if isinstance(ent, dict):
                existing_entry = ent
                break
    assessment = assess_host_mcp_pressure()
    if cli_mode == "eager" and assessment["recommended"] == "lazy" and not unsafe_force_eager:
        print(
            "Error: Refusing --eager on heavy MCP host (%s). Antigravity silently evicts eager "
            "cm_read/py_exec on coding agents under customization_budget.\n"
            "Use --auto or --lazy instead (or pass --unsafe-force-eager to override)."
            % "; ".join(assessment["reasons"]),
            file=sys.stderr,
        )
        return 2
    pref_mode, effective_mode, loading_detail = resolve_tool_loading(
        cli_mode,
        existing_entry=existing_entry,
        assessment=assessment,
        force_eager=unsafe_force_eager,
    )
    server_mode = resolve_server_mode(cli_srv_mode, existing_entry=existing_entry)

    print("Python :", PYTHON)
    print("Server :", RUST_BIN if (not force_python and os.path.isfile(RUST_BIN)) else SERVER)
    print("Plugin :", PLUGIN_SRC)
    print("Mode   :", server_mode)
    print("Loading:", loading_detail)
    print("Exists :", os.path.exists(PYTHON), "/", os.path.exists(SERVER), "/", os.path.isfile(RUST_BIN), "/", os.path.isdir(PLUGIN_SRC))
    print()
    print(snippet(effective_mode, server_mode=server_mode, guard_opts=guard_opts, force_python=force_python))
    print()

    if not write_mode:
        if found:
            print("Detected MCP config file(s) (pass --write to update):")
            for p in found:
                print(" -", p)
        else:
            print("No existing Antigravity MCP config file found.")
            print("Pass --write to create/update ~/.gemini/config/mcp_config.json,")
            print("or paste the JSON snippet above into Settings > MCP.")
        if not no_plugin:
            print("Plugin target (installed with --write unless --no-plugin is passed):")
            print(" -", PLUGIN_DIR)
        return 0

    if not force_python:
        ensure_rust_binary_built()

    if not no_plugin:
        install_plugin(pref_mode=pref_mode, effective_mode=effective_mode, server_mode=server_mode, guard_opts=guard_opts)
    else:
        save_tool_loading(pref_mode, effective_mode, server_mode=server_mode, guard_opts=guard_opts)

    targets = found if found else [default_gemini_cfg]
    entry = build_entry(effective_mode, server_mode=server_mode, guard_opts=guard_opts, force_python=force_python)
    for path in targets:
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as fh:
                    raw = fh.read().strip()
                data = json.loads(raw) if raw else {}
                if not isinstance(data, dict):
                    raise ValueError("JSON root is not an object")
                backup = _unique_backup_path(path + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
                shutil.copy2(path, backup)
                print("Backed up MCP config:", backup)
            else:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                data = {}
        except (OSError, ValueError) as exc:
            print("Skipped", path, "-", exc)
            continue

        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            print("Skipped", path, "- mcpServers is not an object")
            continue
        servers["code-mode"] = entry
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        print("Updated MCP config (%s):" % loading_detail, path)

    print("\nDone. Restart Antigravity (or open a New Chat) to load the updated MCP tools and rules.")
    print(CONFIG_WRITE_NOTE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
