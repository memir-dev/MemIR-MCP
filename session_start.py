#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Ultra-fast Antigravity SessionStart workspace snapshot hook for MemIR-MCP v1.4.4.

Reads hook JSON payload from stdin, resolves the active workspace (ignoring home/system roots
and plugin install dirs), and emits a compact <=1.5KB startup snapshot (<=2.2KB when attaching
a fresh `<24h` 0-token `[prior-session handoff]` from `session_handoff.ir`):
  - Workspace path & detected project manifest (package.json, pyproject.toml, Cargo.toml, etc.)
  - Hardened git branch + dirty count (<=800ms timeout, --no-optional-locks)
  - Shallow 2-level directory summary
  - Warning if any workspace rule file exceeds Antigravity's ~12KB truncation limit
  - Optional `[prior-session handoff]` auto-resume (`<=24h` TTL) so `New Chat` replaces cold `/compact`

Always fails closed to `{}` on missing workspace or any error so startup is never slowed/broken.
"""
import json
import os
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

MAX_SNAPSHOT_BYTES = 1500
MAX_SNAPSHOT_WITH_HANDOFF_BYTES = 5500
RULE_FILE_MAX_BYTES = 12000
SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    ".cache",
}
WORKSPACE_RULE_FILES = ("AGENTS.md", "GEMINI.md", "CLAUDE.md")
WORKSPACE_RULE_DIRS = (".agents/rules", ".gemini/rules")
HARDENED_GIT_ARGS = [
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.quotePath=false",
    "-c",
    "diff.external=",
    "-c",
    "gpg.program=false",
    "-c",
    "core.pager=cat",
]


def _slice_utf8(text, max_bytes):
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    cut = raw[:max_bytes]
    if (raw[max_bytes] & 0xC0) == 0x80:
        while cut and (cut[-1] & 0xC0) == 0x80:
            cut = cut[:-1]
        if cut:
            cut = cut[:-1]
    return cut.decode("utf-8", errors="ignore")


def _norm(path):
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except OSError:
        return os.path.normcase(os.path.abspath(path))


def _is_home_or_system_root(path):
    n = _norm(path)
    home = _norm(os.path.expanduser("~"))
    if n == home:
        return True
    drive, tail = os.path.splitdrive(n)
    if tail in ("", "\\", "/"):
        return True
    if os.name == "nt":
        win_dir = _norm(os.environ.get("SystemRoot", r"C:\Windows"))
        if n == win_dir:
            return True
    return False


def _is_plugin_dir(path):
    n = _norm(path)
    installed_plugin = _norm(os.path.join(os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode"))
    return n == installed_plugin


def _is_non_project_dir(path):
    if not path:
        return True
    if _is_home_or_system_root(path) or _is_plugin_dir(path):
        return True
    try:
        from memir import host_policy as _hp

        if _hp.is_non_project_dir(path):
            return True
    except Exception:
        pass
    n = _norm(path).rstrip("\\/")
    home = _norm(os.path.expanduser("~")).rstrip("\\/")
    gemini_dir = os.path.join(home, ".gemini")
    if n == gemini_dir or n.startswith(gemini_dir + os.sep):
        return True
    return False


def _resolve_transcript_path_from_payload(payload):
    if not isinstance(payload, dict):
        return None
    for k in ("transcriptPath", "transcript_path"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return os.path.abspath(os.path.expanduser(v.strip()))
    art = payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path")
    if isinstance(art, str) and art.strip():
        cand = os.path.join(os.path.abspath(os.path.expanduser(art.strip())), ".system_generated", "logs", "transcript.jsonl")
        if os.path.isfile(cand):
            return cand
    cid = payload.get("conversationId") or payload.get("conversation_id")
    if isinstance(cid, str) and cid.strip():
        cand = os.path.join(
            os.path.expanduser("~"),
            ".gemini",
            "antigravity",
            "brain",
            cid.strip(),
            ".system_generated",
            "logs",
            "transcript.jsonl",
        )
        if os.path.isfile(cand):
            return cand
    return None


def _inspect_transcript_origin(tp):
    """Read first <=32KB of transcript.jsonl to distinguish Antigravity Main Chat (`USER_EXPLICIT`) vs Subagent (`SYSTEM [Message] sender=`)."""
    if not tp or not os.path.isfile(tp):
        return None
    try:
        with open(tp, "rb") as fh:
            raw = fh.read(32768)
    except OSError:
        return None
    if not raw:
        return None
    saw_user_explicit = False
    saw_subagent_msg = False
    for line in raw.decode("utf-8", errors="replace").splitlines()[:60]:
        s = line.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        src = str(obj.get("source") or "").strip().upper()
        typ = str(obj.get("type") or "").strip().upper()
        role = str(obj.get("role") or "").strip().lower()
        content = obj.get("content")
        c_txt = content if isinstance(content, str) else ""
        if src == "USER_EXPLICIT":
            saw_user_explicit = True
            break
        if typ in ("USER_INPUT", "USER") and src != "SYSTEM":
            if "[Message]" not in c_txt[:160]:
                saw_user_explicit = True
                break
        if role == "user" and src != "SYSTEM":
            if not c_txt.lstrip().startswith("[Message]"):
                saw_user_explicit = True
                break
        if src == "SYSTEM" and ("[Message]" in c_txt[:240] and "sender=" in c_txt[:360]):
            saw_subagent_msg = True
    if saw_user_explicit:
        return "main"
    if saw_subagent_msg:
        return "subagent"
    return None


def classify_session_origin(payload, ws_dir=None):
    """Classify session as 'main', 'subagent', or 'deferred' (zero-guesswork 2-phase Antigravity gate)."""
    if isinstance(payload, dict):
        if payload.get("isSubagent") or payload.get("is_subagent"):
            return "subagent"
        if payload.get("parentConversationId") or payload.get("parent_conversation_id") or payload.get("parentTranscriptPath"):
            return "subagent"
        for k in ("channel", "threadType", "thread_type", "mode", "conversationType", "agentRole"):
            val = str(payload.get(k) or "").strip().lower()
            if val and ("btw" in val or "subagent" in val or "side" in val):
                return "subagent"
    if ws_dir:
        if _is_non_project_dir(ws_dir):
            return "subagent"
    tp = _resolve_transcript_path_from_payload(payload)
    if tp:
        norm_parts = [seg.lower() for seg in str(tp).replace("\\", "/").split("/") if seg]
        if any(seg in ("subagent", "subagents", "btw") for seg in norm_parts):
            return "subagent"
        inspected = _inspect_transcript_origin(tp)
        if inspected in ("main", "subagent"):
            return inspected
        return "deferred"
    if isinstance(payload, dict) and payload.get("hookEventName"):
        return "deferred"
    return "main"


def _collect_workspace_candidates(payload):
    cands = []
    if not isinstance(payload, dict):
        return cands
    for key in (
        "workspaceDir",
        "workspace_dir",
        "workspaceRoot",
        "workspace_root",
        "workspacePath",
        "workspace_path",
        "projectDir",
        "project_dir",
    ):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            cands.append(val.strip())
    for key in ("workspacePaths", "workspace_paths", "workspaceFolders", "workspace_folders"):
        vals = payload.get(key)
        if isinstance(vals, list):
            for item in vals:
                if isinstance(item, str) and item.strip():
                    cands.append(item.strip())
                elif isinstance(item, dict):
                    p = item.get("path") or item.get("uri")
                    if isinstance(p, str) and p.strip():
                        cands.append(p.strip())
    return cands


def resolve_workspace(payload):
    explicit = []
    for raw in _collect_workspace_candidates(payload):
        p = os.path.expanduser(raw)
        if p.startswith("file:///"):
            p = p[8:] if os.name == "nt" else p[7:]
        if os.path.isabs(p) and os.path.isdir(p):
            explicit.append(os.path.abspath(p))

    non_home = [p for p in explicit if not _is_non_project_dir(p)]
    ide_ws = non_home[0] if non_home else None
    if not ide_ws:
        cwd = payload.get("cwd") if isinstance(payload, dict) else None
        if isinstance(cwd, str) and cwd.strip():
            p = os.path.abspath(os.path.expanduser(cwd.strip()))
            if os.path.isdir(p) and not _is_non_project_dir(p):
                ide_ws = p

    # Cross-workspace isolation: if the user's Turn-0 prompt explicitly targets another git/project repo,
    # prefer that target repo over the IDE's open workspace window.
    try:
        import context_guard as _cg

        prompt_txt = _cg._extract_prompt_text(payload) if isinstance(payload, dict) else ""
        if not prompt_txt:
            tp = _resolve_transcript_path_from_payload(payload)
            if tp and os.path.isfile(tp):
                with open(tp, "r", encoding="utf-8-sig", errors="replace") as fh:
                    head_lines = []
                    for _ in range(8):
                        ln = fh.readline()
                        if not ln:
                            break
                        head_lines.append(ln)
                for raw_ln in head_lines:
                    try:
                        obj = json.loads(raw_ln)
                    except ValueError:
                        continue
                    if isinstance(obj, dict) and str(obj.get("source") or "").upper() == "USER_EXPLICIT":
                        prompt_txt = str(obj.get("content") or "")
                        break
        if prompt_txt:
            target_ws = _cg._detect_target_workspace_from_text(prompt_txt)
            if target_ws and not _is_non_project_dir(target_ws):
                if ide_ws:
                    ide_r = os.path.normcase(os.path.realpath(ide_ws)).rstrip("\\/")
                    tgt_r = os.path.normcase(os.path.realpath(target_ws)).rstrip("\\/")
                    if tgt_r == ide_r or tgt_r.startswith(ide_r + os.sep):
                        return ide_ws
                return target_ws
    except Exception:
        pass
    return ide_ws


def _git_summary(ws_dir):
    if not os.path.exists(os.path.join(ws_dir, ".git")):
        # Walk up at most 3 parents for monorepo subfolders
        cur = ws_dir
        found = False
        for _ in range(3):
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
            if os.path.exists(os.path.join(cur, ".git")):
                found = True
                break
        if not found:
            return None
    git_bin = shutil.which("git")
    if not git_bin:
        return None
    try:
        proc = subprocess.run(
            [git_bin] + HARDENED_GIT_ARGS + ["status", "--porcelain=v1", "-b"],
            cwd=ws_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=0.8,
        )
        if proc.returncode != 0:
            return None
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        if not lines:
            return None
        branch = lines[0].lstrip("#").strip() if lines[0].startswith("##") else "detached"
        entries = lines[1:] if lines[0].startswith("##") else lines
        untracked = sum(1 for e in entries if e.startswith("??"))
        modified = len(entries) - untracked
        if not entries:
            return "Git: %s (clean)" % branch
        sample = ", ".join(e[3:].strip() for e in entries[:5])
        more = " (+%d)" % (len(entries) - 5) if len(entries) > 5 else ""
        return "Git: %s | %d modified, %d untracked [%s%s]" % (branch, modified, untracked, sample, more)
    except (OSError, subprocess.SubprocessError):
        return None


def _manifest_summary(ws_dir, top_names):
    parts = []
    top_set = set(top_names)
    if "package.json" in top_set:
        try:
            with open(os.path.join(ws_dir, "package.json"), "r", encoding="utf-8-sig") as fh:
                pkg = json.load(fh)
            name = pkg.get("name") or "node-pkg"
            scripts = list((pkg.get("scripts") or {}).keys())[:6]
            s_txt = (" scripts=[" + ",".join(scripts) + "]") if scripts else ""
            parts.append("Node(%s%s)" % (name, s_txt))
        except Exception:
            parts.append("package.json")
    if "pyproject.toml" in top_set:
        parts.append("Python(pyproject.toml)")
    elif "requirements.txt" in top_set:
        parts.append("Python(requirements.txt)")
    if "Cargo.toml" in top_set:
        parts.append("Rust(Cargo.toml)")
    if "go.mod" in top_set:
        parts.append("Go(go.mod)")
    if "default.project.json" in top_set:
        parts.append("Rojo/Roblox(default.project.json)")
    if any(n.endswith((".sln", ".csproj")) for n in top_names):
        parts.append(".NET")
    if "CMakeLists.txt" in top_set:
        parts.append("CMake")
    return ("Stack: " + ", ".join(parts)) if parts else None


def _shallow_tree(ws_dir, top_entries):
    items = []
    for entry in top_entries[:24]:
        if entry.name in SKIP_DIRS:
            continue
        if entry.is_dir(follow_symlinks=False):
            sub_names = []
            try:
                with os.scandir(entry.path) as sub_it:
                    for se in sorted(sub_it, key=lambda x: x.name.lower()):
                        if se.name in SKIP_DIRS:
                            continue
                        sub_names.append(se.name + ("/" if se.is_dir(follow_symlinks=False) else ""))
                        if len(sub_names) >= 5:
                            break
            except OSError:
                pass
            suffix = ("(" + ", ".join(sub_names) + ")") if sub_names else ""
            items.append(entry.name + "/" + suffix)
        else:
            items.append(entry.name)
    if not items:
        return None
    more = " (+%d more)" % (len(top_entries) - 24) if len(top_entries) > 24 else ""
    return "Tree: " + ", ".join(items) + more


def _detect_oversized_rules(ws_dir):
    oversized = []
    candidates = list(WORKSPACE_RULE_FILES)
    for rdir in WORKSPACE_RULE_DIRS:
        full_dir = os.path.join(ws_dir, rdir)
        if os.path.isdir(full_dir):
            try:
                for name in sorted(os.listdir(full_dir))[:16]:
                    if name.lower().endswith(".md"):
                        candidates.append(rdir + "/" + name)
            except OSError:
                pass
    for rel in candidates:
        fp = os.path.join(ws_dir, rel)
        try:
            st = os.stat(fp)
            if os.path.isfile(fp) and st.st_size > RULE_FILE_MAX_BYTES:
                oversized.append((rel, st.st_size))
        except OSError:
            pass
    if not oversized:
        return None
    oversized.sort(key=lambda x: -x[1])
    top_rel, top_sz = oversized[0]
    extra = " (+%d more)" % (len(oversized) - 1) if len(oversized) > 1 else ""
    return "[code-mode rule-limit] %s is %.1fKB (>12KB cap; tail may be truncated%s — use read_file for tail)" % (
        top_rel,
        top_sz / 1024.0,
        extra,
    )


def _read_json_quiet(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _detect_eager_eviction_risk():
    """Read-only check (<3ms): warn only when code-mode is Eager on a heavy MCP host."""
    home = os.path.expanduser("~")
    cfg_dir = os.path.join(home, ".gemini", "config")
    candidates = [
        os.path.join(cfg_dir, "mcp_config.json"),
        os.path.join(home, ".gemini", "antigravity", "mcp_config.json"),
    ]
    is_eager = False
    server_count = 0
    other_eager = 0
    for cpath in candidates:
        mcp_data = _read_json_quiet(cpath)
        if not isinstance(mcp_data, dict):
            continue
        servers = mcp_data.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        cm = servers.get("code-mode")
        if isinstance(cm, dict):
            cm_tools = cm.get("tools")
            if isinstance(cm_tools, dict) and any(
                isinstance(cm_tools.get(tn), dict) and cm_tools[tn].get("eager") is True
                for tn in ("py_exec", "cm_read")
            ):
                is_eager = True
        local_sc = 0
        for name, srv in servers.items():
            if not isinstance(srv, dict) or srv.get("disabled") is True:
                continue
            local_sc += 1
            if name == "code-mode":
                continue
            tools = srv.get("tools")
            if isinstance(tools, dict):
                for meta in tools.values():
                    if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                        other_eager += 1
        server_count = max(server_count, local_sc)
    if not is_eager:
        return None

    host_cfg = _read_json_quiet(os.path.join(cfg_dir, "config.json")) or {}
    pmeta_map = host_cfg.get("plugins") if isinstance(host_cfg.get("plugins"), dict) else {}
    plugins_root = os.path.join(cfg_dir, "plugins")
    agy_fast = False
    if os.path.isdir(plugins_root):
        try:
            for pname in os.listdir(plugins_root):
                pdir = os.path.join(plugins_root, pname)
                if not os.path.isdir(pdir):
                    continue
                pm = pmeta_map.get(pname)
                if isinstance(pm, dict) and pm.get("enabled") is False:
                    continue
                pjson = _read_json_quiet(os.path.join(pdir, "plugin.json"))
                if isinstance(pjson, dict) and pjson.get("disabled") is True and not (isinstance(pm, dict) and pm.get("enabled") is True):
                    continue
                if pname.lower() == "agy-fast":
                    agy_fast = True
                pmcp = _read_json_quiet(os.path.join(pdir, "mcp_config.json"))
                if isinstance(pmcp, dict) and isinstance(pmcp.get("mcpServers"), dict):
                    for sname, srv in pmcp["mcpServers"].items():
                        if not isinstance(srv, dict) or srv.get("disabled") is True or sname == "code-mode":
                            continue
                        server_count += 1
                        tools = srv.get("tools")
                        if isinstance(tools, dict):
                            for meta in tools.values():
                                if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                                    other_eager += 1
        except OSError:
            pass

    reasons = []
    if agy_fast:
        reasons.append("agy-fast overlap")
    if server_count >= 8:
        reasons.append("%d MCP servers" % server_count)
    if other_eager >= 4:
        reasons.append("%d other eager tools" % other_eager)
    if not reasons:
        return None
    return "[code-mode eager-risk] %s while code-mode is Eager — run: python install_antigravity.py --write --auto" % ", ".join(reasons)


def _detect_swarm_worktree(ws_dir):
    """Detect if ws_dir is a Swarm git worktree (.git file -> worktrees/<name>) and emit a session hint."""
    import re as _re

    cur = os.path.abspath(ws_dir)
    for _ in range(4):
        dot_git = os.path.join(cur, ".git")
        if os.path.isfile(dot_git):
            try:
                raw = open(dot_git, "r", encoding="utf-8", errors="replace").read(512).strip()
                m = _re.search(r"worktrees[/\\]([^/\\\r\n]+)", raw)
                if m:
                    name = _re.sub(r"[^A-Za-z0-9_-]+", "_", m.group(1)).strip("_")[:24]
                    if name:
                        return "Swarm worktree: %s (pass session='%s' + cwd on py_exec for parallel isolation)" % (name, name)
            except OSError:
                pass
            break
        if os.path.isdir(dot_git):
            break
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return None


def _record_last_workspace(ws_dir):
    """Best-effort, fail-open record of active workspace for cm_read cwd auto-fallback (cleans Windows lock temp files)."""
    plugin_dir = os.path.join(os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode")
    if not os.path.isdir(plugin_dir):
        return
    dst = os.path.join(plugin_dir, ".last_workspace")
    tmp = "%s.tmp.%d" % (dst, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(os.path.abspath(ws_dir) + "\n")
        os.replace(tmp, dst)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    # Sweep any stale `.last_workspace.tmp.*` left by earlier Windows sharing violations (>60s old)
    try:
        import time as _time

        now = _time.time()
        for entry in os.scandir(plugin_dir):
            if entry.name.startswith(".last_workspace.tmp.") and entry.is_file(follow_symlinks=False):
                if (now - entry.stat().st_mtime) > 60.0:
                    os.unlink(entry.path)
    except OSError:
        pass


def _load_handoff_section(ws_dir, now_ts=None, consume_pending=True):
    try:
        import context_guard

        ho = context_guard.load_recent_handoff(ws_dir, now_ts=now_ts, consume_pending=consume_pending)
        if ho:
            return "[prior-session handoff]\n" + ho
    except Exception:
        pass
    return None


def _detect_dev_repo_staleness(ws_dir):
    """When opening the MemIR-MCP source repo itself, warn if local rust_memir is newer than installed plugin."""
    try:
        if not (os.path.isfile(os.path.join(ws_dir, "install_antigravity.py")) and os.path.isfile(os.path.join(ws_dir, "rust_memir", "Cargo.toml"))):
            return None
        from memir import host_policy as _hp

        plugin_dir = os.path.join(os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode")
        inst_bin = _hp.installed_rust_binary(plugin_dir)
        fresh = _hp.rust_binary_freshness(ws_dir, installed_bin=inst_bin if os.path.isfile(inst_bin) else None)
        if not fresh["target_fresh"]:
            return "[WARN] local rust_memir/src newer than compiled binary — run: python install_antigravity.py --write"
        if fresh["installed_exists"] and not fresh["installed_synced"]:
            return "[WARN] compiled memir-rust differs from installed plugin — run: python install_antigravity.py --write"
    except Exception:
        pass
    return None


def build_snapshot(ws_dir, max_bytes=None, include_handoff=True, now_ts=None, record_workspace=True):
    if not ws_dir or not os.path.isdir(ws_dir) or _is_non_project_dir(ws_dir):
        return None
    is_doctor_probe = (os.environ.get("CODEMODE_DOCTOR_PROBE") or "").strip() == "1"
    try:
        with os.scandir(ws_dir) as it:
            top_entries = sorted(
                [e for e in it if e.name not in SKIP_DIRS],
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
    except OSError:
        return None

    top_names = [e.name for e in top_entries]
    project_sections = [
        _git_summary(ws_dir),
        _detect_swarm_worktree(ws_dir),
        _manifest_summary(ws_dir, top_names),
        _shallow_tree(ws_dir, top_entries),
        _detect_oversized_rules(ws_dir),
    ]
    project_sections = [s for s in project_sections if s]
    handoff_sec = (
        _load_handoff_section(ws_dir, now_ts=now_ts, consume_pending=(not is_doctor_probe))
        if include_handoff
        else None
    )
    if not project_sections and not handoff_sec:
        return None

    if record_workspace and not is_doctor_probe:
        _record_last_workspace(ws_dir)

    header_and_alerts = ["[code-mode startup snapshot] Workspace: %s" % ws_dir]
    eager_warn = _detect_eager_eviction_risk()
    if eager_warn:
        header_and_alerts.append(eager_warn)
    stale_warn = _detect_dev_repo_staleness(ws_dir)
    if stale_warn:
        header_and_alerts.append(stale_warn)
    sections = header_and_alerts + project_sections

    eff_cap = max_bytes if max_bytes is not None else (
        MAX_SNAPSHOT_WITH_HANDOFF_BYTES if handoff_sec else MAX_SNAPSHOT_BYTES
    )
    base_text = "\n".join(sections)
    if handoff_sec:
        base_budget = min(1300, max(500, eff_cap - 4200))
        if len(base_text.encode("utf-8", errors="replace")) > base_budget:
            base_text = _slice_utf8(base_text, base_budget).rstrip()
        text = base_text + "\n" + handoff_sec
    else:
        text = base_text

    if len(text.encode("utf-8", errors="replace")) > eff_cap:
        suffix = "\n... [snapshot capped]"
        text = _slice_utf8(text, eff_cap - len(suffix.encode("utf-8"))) + suffix
    return text


def _read_stdin_nonblocking(max_bytes=65536, timeout_sec=0.20):
    """Read JSON from stdin fd without hanging if the host leaves the pipe open."""
    import threading

    chunks = []
    total = [0]
    done = threading.Event()

    def _reader():
        try:
            while total[0] < max_bytes:
                buf = os.read(0, min(8192, max_bytes - total[0]))
                if not buf:
                    break
                chunks.append(buf)
                total[0] += len(buf)
                joined = b"".join(chunks).strip()
                if joined.endswith(b"}"):
                    try:
                        json.loads(joined.decode("utf-8", errors="replace"))
                        break
                    except ValueError:
                        pass
        except OSError:
            pass
        finally:
            done.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    done.wait(timeout_sec)
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        raw = _read_stdin_nonblocking()
        if not raw:
            sys.stdout.write("{}\n")
            return 0
        payload = json.loads(raw)
        ws_dir = resolve_workspace(payload)
        origin = classify_session_origin(payload, ws_dir)
        if origin != "main":
            sys.stdout.write("{}\n")
            return 0
        snap = build_snapshot(ws_dir) if ws_dir else None
        if not snap:
            sys.stdout.write("{}\n")
            return 0
        tp = _resolve_transcript_path_from_payload(payload)
        is_doctor_probe = (os.environ.get("CODEMODE_DOCTOR_PROBE") or "").strip() == "1"
        if tp and not is_doctor_probe:
            try:
                import context_guard

                spath = context_guard._state_file_path(payload, tp)
                st = context_guard._load_state(spath)
                st["startup_injected"] = True
                st["is_subagent"] = False
                st["transcript_path"] = tp
                st["workspace_dir"] = ws_dir or ""
                context_guard._save_state(spath, st)
            except Exception:
                pass
        resp = {"injectSteps": [{"systemMessage": {"systemMessage": snap}}]}
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        return 0
    except Exception:
        sys.stdout.write("{}\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
