#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Unified zero-dependency multi-agent installer & doctor for MemIR-MCP v1.4.4 (Python 3.8+ stdlib).

Supports 10 AI coding agents with dry-run default, atomic backups, clean uninstall, and host-tailored rules:
  - antigravity    : Delegates to install_antigravity.py (full plugin + SessionStart + ContextGuard + Stop hooks)
  - claude-code    : ~/.claude.json or .mcp.json + CLAUDE.md block + native SessionStart + UserPromptSubmit + Stop hooks
  - cursor         : ~/.cursor/mcp.json or .cursor/mcp.json + .cursor/rules/memir-mcp.mdc (project scope)
  - codex          : ~/.codex/config.toml or .codex/config.toml (Windows-safe TOML block) + AGENTS.md block
  - gemini-cli     : ~/.gemini/settings.json or .gemini/settings.json + GEMINI.md block (never touches Antigravity plugin)
  - windsurf       : ~/.codeium/windsurf/mcp_config.json + global_rules.md / .windsurf/rules/memir-mcp.md
  - opencode       : ~/.config/opencode/opencode.json or opencode.json (native `mcp` schema) + AGENTS.md block
  - vscode         : .vscode/mcp.json (native `servers` schema) + .github/copilot-instructions.md block
  - claude-desktop : OS-native claude_desktop_config.json (defaults safely to --readonly without --workspace-root)
  - roo-code       : .roo/mcp.json + .roo/rules/memir-mcp.md (project), or existing globalStorage mcp_settings.json (user)

Usage:
  python install_agents.py --detect
  python install_agents.py --agent claude-code                         # Dry-run preview (0 writes)
  python install_agents.py --agent claude-code --write                 # Install MCP + CLAUDE.md + SessionStart hook
  python install_agents.py --agent cursor --scope project --write --workspace-root .
  python install_agents.py --agent codex --write --readonly
  python install_agents.py --agent claude-desktop --write --sandbox --workspace-root /path/to/repo
  python install_agents.py --agent claude-code,cursor --doctor
  python install_agents.py --agent claude-code --uninstall
"""
import argparse
import json
import os
import re
import shlex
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

SERVER_PY = os.path.join(BASE, "server.py")
WORKER_PY = os.path.join(BASE, "worker.py")
RUST_BIN = _host_policy.target_rust_binary(BASE)
CLAUDE_HOOK_PY = os.path.join(BASE, "claude_code_hook.py")
ANTIGRAVITY_INSTALLER = os.path.join(BASE, "install_antigravity.py")
VERSION = _host_policy.get_version(BASE)

ALL_AGENTS = (
    "antigravity",
    "claude-code",
    "cursor",
    "codex",
    "gemini-cli",
    "windsurf",
    "opencode",
    "vscode",
    "claude-desktop",
    "roo-code",
)

MD_BEGIN = "<!-- BEGIN MEMIR-MCP -->"
MD_END = "<!-- END MEMIR-MCP -->"
LEGACY_MD_BEGIN = "<!-- BEGIN CODEMODEAGY -->"
LEGACY_MD_END = "<!-- END CODEMODEAGY -->"
TOML_BEGIN = "# BEGIN MEMIR-MCP"
TOML_END = "# END MEMIR-MCP"
LEGACY_TOML_BEGIN = "# BEGIN CODEMODEAGY"
LEGACY_TOML_END = "# END CODEMODEAGY"


# ---------------------------------------------------------------------------
# Path & Platform Helpers
# ---------------------------------------------------------------------------

def _get_home(home_override=None):
    if home_override:
        return os.path.abspath(os.path.expanduser(home_override))
    return os.path.expanduser("~")


def _get_appdata(home_dir):
    if sys.platform == "win32":
        if home_dir == os.path.expanduser("~") and os.environ.get("APPDATA"):
            return os.environ["APPDATA"]
        return os.path.join(home_dir, "AppData", "Roaming")
    if sys.platform == "darwin":
        return os.path.join(home_dir, "Library", "Application Support")
    return os.path.join(home_dir, ".config")


def _claude_desktop_config_path(home_dir):
    return os.path.join(_get_appdata(home_dir), "Claude", "claude_desktop_config.json")


def _vscode_user_mcp_path(home_dir):
    return os.path.join(_get_appdata(home_dir), "Code", "User", "mcp.json")


def _find_existing_roo_user_mcp_path(home_dir):
    """Return existing Roo Code globalStorage mcp_settings.json ONLY if already present on disk."""
    appdata = _get_appdata(home_dir)
    candidates = [
        os.path.join(appdata, "Code", "User", "globalStorage", "rooveterinaryinc.roo-cline", "settings", "mcp_settings.json"),
        os.path.join(appdata, "Cursor", "User", "globalStorage", "rooveterinaryinc.roo-cline", "settings", "mcp_settings.json"),
        os.path.join(appdata, "Windsurf", "User", "globalStorage", "rooveterinaryinc.roo-cline", "settings", "mcp_settings.json"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def _backup_dir(home_dir):
    return os.path.join(home_dir, ".memir-mcp", "backups")


def _backup_file(path, home_dir):
    if not os.path.isfile(path):
        return None
    bdir = _backup_dir(home_dir)
    os.makedirs(bdir, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(path))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    cand = os.path.join(bdir, "%s.bak-%s" % (safe_name, stamp))
    idx = 1
    while os.path.exists(cand):
        cand = os.path.join(bdir, "%s.bak-%s-%d" % (safe_name, stamp, idx))
        idx += 1
    shutil.copy2(path, cand)
    return cand


def _atomic_write_text(path, content):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.replace(tmp, path)


def _resolve_workspace_root(raw_root, project_dir):
    if not raw_root:
        return None
    expanded = os.path.expanduser(raw_root)
    if not os.path.isabs(expanded):
        expanded = os.path.join(project_dir, expanded)
    return os.path.realpath(os.path.abspath(expanded))


# ---------------------------------------------------------------------------
# JSON / JSONC Safe Parsing (Fail-Closed on Comments)
# ---------------------------------------------------------------------------

def _scan_jsonc(text):
    """String-aware scan for JSONC comments (// or /* */) and trailing commas."""
    has_comments = False
    has_trailing_comma = False
    in_str = False
    escaped = False
    i = 0
    n = len(text)
    cleaned = []
    while i < n:
        ch = text[i]
        if in_str:
            cleaned.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue

        if ch == '"':
            in_str = True
            cleaned.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            has_comments = True
            i += 2
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            has_comments = True
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue

        if ch == ",":
            # Look ahead skipping whitespace for } or ]
            j = i + 1
            while j < n and text[j] in (" ", "\t", "\r", "\n"):
                j += 1
            if j < n and text[j] in ("}", "]"):
                has_trailing_comma = True
                i += 1
                continue

        cleaned.append(ch)
        i += 1
    return has_comments, has_trailing_comma, "".join(cleaned)


def load_json_safe(path):
    """Load JSON file safely.

    Returns (data, err_kind, err_msg):
      - err_kind is None on success (or missing/empty file -> {}).
      - err_kind == 'jsonc_comments' when file contains // or /* */ comments (fail-closed!).
      - err_kind == 'invalid_json' on malformed JSON or non-object root.
    """
    if not os.path.exists(path):
        return {}, None, None
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = fh.read()
    except OSError as exc:
        return None, "io_error", str(exc)

    stripped = raw.strip()
    if not stripped:
        return {}, None, None

    try:
        data = json.loads(stripped)
        if not isinstance(data, dict):
            return None, "invalid_json", "JSON root is not an object"
        return data, None, None
    except ValueError as orig_exc:
        has_comments, has_trailing_comma, no_tc = _scan_jsonc(stripped)
        if has_comments:
            return (
                None,
                "jsonc_comments",
                "JSONC comments detected in %s; refusing to overwrite to preserve your comments." % path,
            )
        if has_trailing_comma:
            try:
                data = json.loads(no_tc)
                if not isinstance(data, dict):
                    return None, "invalid_json", "JSON root is not an object"
                return data, None, None
            except ValueError:
                pass
        return None, "invalid_json", "Invalid JSON in %s: %s" % (path, orig_exc)


# ---------------------------------------------------------------------------
# TOML Safe Block Helpers (Windows-Safe Escaping, 0 External Deps)
# ---------------------------------------------------------------------------

def _toml_basic_str(s):
    out = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 0x20 or code == 0x7F:
            out.append("\\u%04x" % code)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def build_codex_toml_block(python_cmd, server_args, env=None):
    args_toml = ", ".join(_toml_basic_str(a) for a in server_args)
    lines = [
        TOML_BEGIN,
        "[mcp_servers.code-mode]",
        "command = %s" % _toml_basic_str(python_cmd),
        "args = [%s]" % args_toml,
    ]
    if isinstance(env, dict) and env:
        lines.append("[mcp_servers.code-mode.env]")
        for k in sorted(env.keys()):
            lines.append("%s = %s" % (k, _toml_basic_str(str(env[k]))))
    lines.append(TOML_END)
    return "\n".join(lines)


def _strip_marked_block(text, begin_marker, end_marker):
    """Remove marker block from text. Returns (new_text, found)."""
    pattern = re.compile(
        r"(?:\r?\n)*" + re.escape(begin_marker) + r".*?" + re.escape(end_marker) + r"(?:\r?\n)*",
        flags=re.DOTALL,
    )
    m = pattern.search(text)
    if not m:
        return text, False
    before = text[: m.start()].rstrip("\r\n")
    after = text[m.end() :].lstrip("\r\n")
    after_clean = after.rstrip("\r\n")
    if before and after_clean:
        merged = before + "\n\n" + after_clean + "\n"
    elif before:
        merged = before + "\n"
    elif after_clean:
        merged = after_clean + "\n"
    else:
        merged = ""
    while pattern.search(merged):
        merged = pattern.sub("\n", merged, count=1)
        merged_clean = merged.strip("\r\n")
        merged = (merged_clean + "\n") if merged_clean else ""
    return merged, True


def upsert_marked_block(text, begin_marker, end_marker, block):
    """Insert or replace a marker-delimited block cleanly at top level."""
    cleaned, _ = _strip_marked_block(text, begin_marker, end_marker)
    cleaned_stripped = cleaned.rstrip()
    if not cleaned_stripped:
        return block.rstrip() + "\n"
    return cleaned_stripped + "\n\n" + block.rstrip() + "\n"


def _has_unmanaged_codex_section(text):
    cleaned, _ = _strip_marked_block(text, TOML_BEGIN, TOML_END)
    cleaned, _ = _strip_marked_block(cleaned, LEGACY_TOML_BEGIN, LEGACY_TOML_END)
    return bool(
        re.search(
            r"(?m)^\s*\[\s*(?:mcp_servers|\"mcp_servers\"|'mcp_servers')\s*\.\s*(?:code-mode|\"code-mode\"|'code-mode')\s*\]",
            cleaned,
        )
    )


# ---------------------------------------------------------------------------
# Host-Tailored Compact Rules Generator
# ---------------------------------------------------------------------------

_HOST_NATIVE_TOOLS = {
    "claude-code": ("Read", "Edit", "Bash"),
    "cursor": ("read_file", "edit", "terminal"),
    "codex": ("file read", "apply_patch", "shell"),
    "gemini-cli": ("read_file", "replace", "run_shell_command"),
    "windsurf": ("view_file", "edit", "run_command"),
    "opencode": ("read", "edit", "bash"),
    "vscode": ("read_file", "edit_file", "terminal"),
    "roo-code": ("read_file", "apply_diff", "execute_command"),
}


def build_rules_block(agent, mode="split", scope="user", workspace_root=None):
    """Generate a compact (~1.5-2.6 KB), host-native routing rule block."""
    readonly = (mode == "readonly")
    read_tool, edit_tool, shell_tool = _HOST_NATIVE_TOOLS.get(agent, ("Read", "Edit", "Shell"))

    lines = [
        MD_BEGIN,
        "# MemIR-MCP v%s (`cm_read`%s) — Split-Privilege & MemIR Routing"
        % (VERSION, "" if readonly else " + `py_exec`"),
        "",
    ]

    if readonly:
        lines.extend([
            "> **Mode (`--readonly`):** Static read-only `cm_read` (`readOnlyHint: true`, 0 exec, 0 disk writes). Use native `%s` for 1-2 known small files (`<=800L`), and **`cm_read`** for repo maps, call-graph impact, multi-target searches, slices, or diffs."
            % read_tool,
            "",
            "| Task | Preferred Tool |",
            "|---|---|",
            "| 1-2 known small files (`<=800L`) | Native `%s` (parallel) |" % read_tool,
            "| `>=2` searches (`text`/`regex`/`glob`/`fuzzy`) or `git diff` | `cm_read(op=\"search\"|\"diff\", ...)` (`files:`/`count:`, `stat_only`) |",
            "| Repos `>=15` files, unknown/large files (`>800L`), or `>=3` slices | `cm_read(op=\"map\"|\"outline\"|\"slices\", ...)` (`f:1-40` or `mod:Class.fn`) |",
            "",
            "## Workflow & Context Discipline",
            "1. **2-Step Trace (No Serial Read Streaks):** On `>=15`-file repos, call `cm_read(op=\"map\", pattern=\"impact:<sym>\")` (2-hop callers + tests), then batch all target bodies in 1 `cm_read(op=\"slices\", ranges=[\"f1:fn1\", \"f2:fn2\"], max_chars=9000)` (stays under inline host truncation caps).",
            "2. **MemIR v2 Queries:** `cm_read(op=\"map\")` (LOD 0 hot nodes + section map `S` on `>=800L` files), `pattern=\"callers:<sym>\"`, `pattern=\"impact:<sym>\"` (static heuristic — confirm dynamic dispatch via tests), `pattern=\"handoff:<task>\"` (`@dirty` + `@ckpt`), and `stale|lint|memory|delta`.",
            "3. **Session Dedup & Stay-In-Chat `/compact`:** Identical `cm_read` calls return a short `[cm_read unchanged]` stub (re-call once for full output). Run Warm `/compact` at `145K-160K` to stay in-chat (`<=5.5 KB` auto-restore); past hard idle TTL (`30m` Gemini / `1h` Claude on `>=180K`), re-submit `/compact` within 120s to stay or open a **New Chat**.",
        ])
    else:
        lines.extend([
            "> **Golden Rule:** Use native `%s` for 1-2 known small files (`<=800L`). Use **`cm_read`** (`readOnlyHint: true`, 0 exec) for batched searches, MemIR repo maps, 2-hop impact, slices, and diffs. Use **`py_exec`** for multi-file atomic edits + `verify`, verbose `.venv` test suites, or stateful RAM work."
            % read_tool,
            "",
            "| Task | Preferred Tool |",
            "|---|---|",
            "| 1-2 known small files (`<=800L`) | Native `%s` (parallel) |" % read_tool,
            "| `>=2` searches (`text`/`regex`/`glob`/`fuzzy`) or `git diff` | `cm_read(op=\"search\"|\"diff\", ...)` (`files:`/`count:`, `stat_only`) |",
            "| Repos `>=15` files, large files (`>800L`), or `>=3` slices | `cm_read(op=\"map\"|\"outline\"|\"slices\", ...)` (`f:1-40` or `mod:Class.fn`) |",
            "| `>=2` hunks/files in 1 turn, or edit + inline `verify` | `py_exec`: `apply_edits([{\"path\": \"a.py\", \"old\": \"...\", \"new\": \"...\"}], verify=\"...\")` |",
            "| Verbose build/lint/test commands or `.venv` tools | `py_exec`: `run_checks([...])` (`<=8.8 KB` cap, auto `.venv`), `use_venv()`, `venv_exec()` |",
            "| Single trivial edit or interactive/long-running daemon | Native `%s` / `%s` |" % (edit_tool, shell_tool),
            "",
            "## Context, Cache & Batching Discipline",
            "1. **2-Step Trace (No Serial Read Streaks):** On `>=15`-file repos, call `cm_read(op=\"map\", pattern=\"impact:<sym>\")` (2-hop callers + tests), then batch all target bodies in 1 `cm_read(op=\"slices\", ranges=[\"f1:fn1\", \"f2:fn2\"], max_chars=9000)` (stays under inline host truncation caps).",
            "2. **Batch Edits & Zero-Spill Checks:** Group `>=2` hunks/files + `verify` into 1 `py_exec` `apply_edits(...)` call (duplicate `path` entries auto-merge; aliases `old`/`new`/`hunks`; revert with `undo_edits()`). Run noisy tests through `run_checks(...)` (`<=8.8 KB`, full logs stay in `_last_out`/`_last_err` via `grep_out()`).",
            "3. **Stay-In-Chat `/compact` & Resume (`<=5.5 KB`):** `apply_edits`/`run_checks` auto-update `.memir/checkpoint.ir` (`<=1.2 KB`). Warm `/compact` at `145K-160K` auto-restores `checkpoint.ir` + `session_handoff.ir` in-place (or call `cm_read(op=\"map\", pattern=\"handoff:<task>\")`); never re-read unchanged files. Identical `cm_read` calls dedup automatically (re-call once for full output).",
            "4. **Warm Subagent Reuse & Cold TTL (`@pending_prompt`):** Past hard idle TTL (`30m` Gemini / `1h` Claude on `>=180K`), re-submit `/compact` within 120s to stay in-chat, or open a **New Chat** (`session_handoff.ir` auto-resumes, and if `@pending_prompt` is present on `.`/`ok`/`tiep`, execute it immediately). On multi-stage turns (`>40` steps), pause at stage boundaries for Warm `/compact`. At `>=120K` with `>5` steps left, delegate via `.memir/tasks/<task>.md` and reuse 1 subagent via `send_message` while `<110K` (never kill `invoke_subagent`; only remove `/swarm` daemons or `py_reset` worker sessions at completion).",
            "5. **RAM & Naming:** Free heavy variables via `drop_vars('var')` or `py_exec(..., reset=True)`. Prefer `<verb>_<entity>` function names; static `callers:`/`impact:` are heuristics — verify dynamic dispatch via tests.",
        ])

    if scope == "user" and not workspace_root:
        lines.append(
            "- **Explicit `cwd` required (user-scope MCP):** Always pass `cwd=\"<project_root>\"` on your first `cm_read`%s call so the server never scans your home or app directory."
            % ("" if readonly else " or `py_exec`")
        )

    if agent == "claude-code":
        lines.append(
            "- **Startup & Compact Hook:** Read `[code-mode startup snapshot]` / `[code-mode post-/compact restore]` injected at session start before running extra `ls`/`git status` calls."
        )

    lines.append(MD_END)
    return "\n".join(lines)


def build_cursor_mdc(mode="split", scope="project", workspace_root=None):
    body = build_rules_block("cursor", mode=mode, scope=scope, workspace_root=workspace_root)
    if mode == "readonly":
        desc = "MemIR-MCP read-only MCP routing (static cm_read MemIR RepoMap, batched search & slices)"
    else:
        desc = "MemIR-MCP split-privilege MCP routing (cm_read MemIR RepoMap + py_exec batched edits)"
    header = "\n".join([
        "---",
        'description: "%s"' % desc,
        "alwaysApply: true",
        "---",
        "",
    ])
    return header + body + "\n"


# ---------------------------------------------------------------------------
# MCP Args & Claude Code Hook Helpers
# ---------------------------------------------------------------------------

def build_server_args(mode="split", workspace_root=None, server_py=SERVER_PY):
    args = ["-u", server_py]
    if mode == "readonly":
        args.append("--readonly")
    elif mode == "sandbox":
        args.append("--sandbox")
    elif mode == "minimal":
        args.append("--minimal")
    if workspace_root:
        args.extend(["--workspace-root", workspace_root])
    return args


VALID_MODES = ("split", "readonly", "sandbox", "minimal")
_WIN_UNSAFE_SHELL_CHARS = ('"', "\r", "\n", "\x00", "`", "$")
_POSIX_UNSAFE_SHELL_CHARS = ("\r", "\n", "\x00")


VALID_CLAUDE_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "PreToolUse")


def build_claude_hook_command(
    python_cmd,
    mode="split",
    hook_py=CLAUDE_HOOK_PY,
    platform_name=None,
    event="SessionStart",
    cache_ttl=None,
    no_cold_breaker=False,
    no_toast=False,
):
    """Build cross-platform (Windows cmd.exe /s /c + POSIX sh) quoted hook command safely.

    - Validates `mode` against VALID_MODES and `event` against VALID_CLAUDE_HOOK_EVENTS.
    - On POSIX: uses `shlex.quote` on both paths so `$`, backticks, spaces, and quotes never expand.
    - On Windows: rejects `"`, CR/LF, NUL, backticks, and `$` (fail-closed against cmd.exe & Git Bash
      quote breakout/expansion), wraps both paths in double quotes, and places an unquoted trailing
      flag (`--readonly` or `--mode <mode>`) so `cmd.exe /d /s /c` never strips outer quotes.
    """
    if mode not in VALID_MODES:
        raise ValueError("Unsupported hook mode: %r" % (mode,))
    if event not in VALID_CLAUDE_HOOK_EVENTS:
        raise ValueError("Unsupported Claude hook event: %r" % (event,))
    plat = platform_name or sys.platform
    mid_parts = []
    if event != "SessionStart":
        mid_parts.append("--event %s" % event)
    if cache_ttl is not None:
        ttl_i = int(cache_ttl)
        if ttl_i < 1:
            raise ValueError("Invalid cache_ttl: %r" % (cache_ttl,))
        mid_parts.append("--cache-ttl %d" % ttl_i)
    if no_cold_breaker:
        mid_parts.append("--no-cold-breaker")
    if no_toast:
        mid_parts.append("--no-toast")
    mode_flag = "--readonly" if mode == "readonly" else "--mode %s" % mode
    tail_flags = " ".join(mid_parts + [mode_flag])
    if plat == "win32":
        for label, val in (("python_cmd", python_cmd), ("hook_py", hook_py)):
            if not isinstance(val, str) or not val.strip():
                raise ValueError("Empty %s" % label)
            for bad in _WIN_UNSAFE_SHELL_CHARS:
                if bad in val:
                    raise ValueError("Unsafe shell character %r in %s for Windows hook command" % (bad, label))
        return '"%s" -u "%s" %s' % (python_cmd, hook_py, tail_flags)
    for label, val in (("python_cmd", python_cmd), ("hook_py", hook_py)):
        if not isinstance(val, str) or not val.strip():
            raise ValueError("Empty %s" % label)
        for bad in _POSIX_UNSAFE_SHELL_CHARS:
            if bad in val:
                raise ValueError("Unsafe control character %r in %s for POSIX hook command" % (bad, label))
    return "%s -u %s %s" % (shlex.quote(python_cmd), shlex.quote(hook_py), tail_flags)


def _is_codemode_claude_hook_entry(entry):
    if not isinstance(entry, dict):
        return False
    hooks = entry.get("hooks")
    if not isinstance(hooks, list):
        return False
    for h in hooks:
        if isinstance(h, dict):
            cmd = str(h.get("command") or "")
            if "claude_code_hook.py" in cmd:
                return True
    return False


def _upsert_claude_hooks(settings_data, hook_cmds_by_event):
    hooks_root = settings_data.setdefault("hooks", {})
    if not isinstance(hooks_root, dict):
        return False, "settings.json 'hooks' field is not an object"
    for ev_name, hook_cmd in hook_cmds_by_event.items():
        ev_list = hooks_root.get(ev_name)
        if ev_list is None:
            ev_list = []
            hooks_root[ev_name] = ev_list
        if not isinstance(ev_list, list):
            return False, "settings.json 'hooks.%s' field is not a list" % ev_name
        new_entry = {
            "matcher": "",
            "hooks": [
                {
                    "type": "command",
                    "command": hook_cmd,
                    "timeout": 10,
                }
            ],
        }
        kept = [e for e in ev_list if not _is_codemode_claude_hook_entry(e)]
        kept.append(new_entry)
        hooks_root[ev_name] = kept
    return True, None


def _upsert_claude_session_start_hook(settings_data, hook_cmd):
    return _upsert_claude_hooks(settings_data, {"SessionStart": hook_cmd})


def _remove_claude_hooks(settings_data):
    hooks_root = settings_data.get("hooks")
    if not isinstance(hooks_root, dict):
        return False
    removed_any = False
    for ev_name in VALID_CLAUDE_HOOK_EVENTS:
        ev_list = hooks_root.get(ev_name)
        if not isinstance(ev_list, list):
            continue
        kept = [e for e in ev_list if not _is_codemode_claude_hook_entry(e)]
        if len(kept) != len(ev_list):
            removed_any = True
            if kept:
                hooks_root[ev_name] = kept
            else:
                hooks_root.pop(ev_name, None)
    if not hooks_root:
        settings_data.pop("hooks", None)
    return removed_any


def _remove_claude_session_start_hook(settings_data):
    return _remove_claude_hooks(settings_data)


# ---------------------------------------------------------------------------
# Generic JSON / Markdown File Upsert & Remove Operations
# ---------------------------------------------------------------------------

def _upsert_json_server(path, root_key, server_name, entry_dict, write_mode, home_dir, logs):
    data, err_kind, err_msg = load_json_safe(path)
    if err_kind is not None:
        logs.append("[SKIP] %s — %s" % (path, err_msg))
        if err_kind == "jsonc_comments":
            snippet = json.dumps({root_key: {server_name: entry_dict}}, ensure_ascii=False, indent=2)
            logs.append("Paste manually into %s:\n%s" % (path, snippet))
        return False, err_kind

    section = data.setdefault(root_key, {})
    if not isinstance(section, dict):
        logs.append("[SKIP] %s — '%s' is not a JSON object" % (path, root_key))
        return False, "invalid_schema"

    section[server_name] = entry_dict
    new_raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if not write_mode:
        logs.append("[DRY-RUN] Would update MCP config: %s (%s.%s)" % (path, root_key, server_name))
        return True, None

    bak = _backup_file(path, home_dir)
    if bak:
        logs.append("[BACKUP] %s" % bak)
    _atomic_write_text(path, new_raw)
    logs.append("[OK] Updated MCP config: %s" % path)
    return True, None


def _remove_json_server(path, root_key, server_name, write_mode, home_dir, logs):
    if not os.path.exists(path):
        return True, False
    data, err_kind, err_msg = load_json_safe(path)
    if err_kind is not None:
        logs.append("[SKIP] %s — %s" % (path, err_msg))
        return False, False
    section = data.get(root_key)
    if not isinstance(section, dict) or server_name not in section:
        return True, False
    if not write_mode:
        logs.append("[DRY-RUN] Would remove '%s' from %s" % (server_name, path))
        return True, True
    bak = _backup_file(path, home_dir)
    if bak:
        logs.append("[BACKUP] %s" % bak)
    section.pop(server_name, None)
    new_raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(path, new_raw)
    logs.append("[OK] Removed '%s' from %s" % (server_name, path))
    return True, True


def _upsert_markdown_block(path, block, write_mode, home_dir, logs):
    existing = ""
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                existing = fh.read()
        except OSError as exc:
            logs.append("[SKIP] %s — %s" % (path, exc))
            return False
    base_text, _ = _strip_marked_block(existing, LEGACY_MD_BEGIN, LEGACY_MD_END)
    updated = upsert_marked_block(base_text, MD_BEGIN, MD_END, block)
    if not write_mode:
        logs.append("[DRY-RUN] Would upsert MemIR-MCP rules block (%d B) in %s" % (len(block.encode("utf-8")), path))
        return True
    if os.path.isfile(path) and existing == updated:
        logs.append("[OK] Rules already up to date: %s" % path)
        return True
    bak = _backup_file(path, home_dir)
    if bak:
        logs.append("[BACKUP] %s" % bak)
    _atomic_write_text(path, updated)
    logs.append("[OK] Updated rules block (%d B): %s" % (len(block.encode("utf-8")), path))
    return True


def _remove_markdown_block(path, write_mode, home_dir, logs):
    if not os.path.isfile(path):
        return True, False
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            existing = fh.read()
    except OSError as exc:
        logs.append("[SKIP] %s — %s" % (path, exc))
        return False, False
    cleaned, found_cur = _strip_marked_block(existing, MD_BEGIN, MD_END)
    cleaned, found_leg = _strip_marked_block(cleaned, LEGACY_MD_BEGIN, LEGACY_MD_END)
    found = found_cur or found_leg
    if not found:
        return True, False
    if not write_mode:
        action = "delete empty orphan file" if not cleaned.strip() else "remove MemIR-MCP block from"
        logs.append("[DRY-RUN] Would %s %s" % (action, path))
        return True, True
    bak = _backup_file(path, home_dir)
    if bak:
        logs.append("[BACKUP] %s" % bak)
    if not cleaned.strip():
        os.unlink(path)
        logs.append("[OK] Removed MemIR-MCP block and deleted empty file: %s" % path)
    else:
        _atomic_write_text(path, cleaned)
        logs.append("[OK] Removed MemIR-MCP block (preserved user content): %s" % path)
    return True, True


def _write_standalone_rule(path, content, write_mode, home_dir, logs):
    if not write_mode:
        logs.append("[DRY-RUN] Would write standalone rule (%d B): %s" % (len(content.encode("utf-8")), path))
        return True
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                if fh.read() == content:
                    logs.append("[OK] Standalone rule already up to date: %s" % path)
                    return True
        except OSError:
            pass
        bak = _backup_file(path, home_dir)
        if bak:
            logs.append("[BACKUP] %s" % bak)
    _atomic_write_text(path, content)
    logs.append("[OK] Wrote standalone rule (%d B): %s" % (len(content.encode("utf-8")), path))
    return True


def _remove_standalone_rule(path, write_mode, home_dir, logs):
    if not os.path.isfile(path):
        return True, False
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = fh.read()
    except OSError as exc:
        logs.append("[SKIP] %s — %s" % (path, exc))
        return False, False
    if MD_BEGIN not in raw and LEGACY_MD_BEGIN not in raw and "MemIR-MCP" not in raw and "CodeModeAgy" not in raw:
        logs.append("[SKIP] %s does not appear to be managed by MemIR-MCP" % path)
        return True, False
    if not write_mode:
        logs.append("[DRY-RUN] Would delete standalone rule: %s" % path)
        return True, True
    bak = _backup_file(path, home_dir)
    if bak:
        logs.append("[BACKUP] %s" % bak)
    os.unlink(path)
    logs.append("[OK] Deleted standalone rule: %s" % path)
    return True, True


# ---------------------------------------------------------------------------
# Per-Agent Install / Uninstall / Detect / Doctor
# ---------------------------------------------------------------------------

def _run_antigravity_wrapper(args, action):
    if action == "install":
        unsupported = []
        if getattr(args, "mode", None) == "sandbox":
            unsupported.append("--sandbox (install_antigravity.py supports --split, --readonly, or --minimal)")
        if getattr(args, "workspace_root", None):
            unsupported.append("--workspace-root (Antigravity scopes workspaces dynamically; edit mcp_config.json for a static root)")
        if getattr(args, "python_cmd", None):
            unsupported.append("--python (run install_antigravity.py directly with the desired Python executable)")
        if unsupported:
            print(
                "  [ERROR] Refusing to silently drop flags for --agent antigravity: " + "; ".join(unsupported),
                file=sys.stderr,
            )
            return 2

    cmd = [sys.executable, "-u", ANTIGRAVITY_INSTALLER]
    if action == "doctor":
        cmd.append("--doctor")
    elif action == "uninstall":
        cmd.append("--uninstall")
    else:
        if args.write:
            cmd.append("--write")
        if args.mode == "readonly":
            cmd.append("--readonly")
        elif args.mode == "minimal":
            cmd.append("--minimal")
        elif args.mode == "split":
            cmd.append("--split")
        if getattr(args, "cache_ttl", None) is not None:
            cmd.extend(["--cache-ttl", str(int(args.cache_ttl))])
        if getattr(args, "no_cold_breaker", False):
            cmd.append("--no-cold-breaker")
        if getattr(args, "no_toast", False):
            cmd.append("--no-toast")
    env = None
    if getattr(args, "home_dir", None):
        iso_home = os.path.abspath(os.path.expanduser(args.home_dir))
        env = dict(os.environ)
        env["HOME"] = iso_home
        env["USERPROFILE"] = iso_home
    proc = subprocess.run(cmd, capture_output=False, env=env)
    return proc.returncode


def detect_agents(home_dir, project_dir):
    """Read-only detection of installed agents on the current machine/project."""
    results = []
    # 1. Antigravity
    agy_paths = [
        os.path.join(home_dir, ".gemini", "config", "mcp_config.json"),
        os.path.join(home_dir, ".gemini", "config", "plugins", "code-mode"),
    ]
    results.append(("antigravity", any(os.path.exists(p) for p in agy_paths), agy_paths[0]))
    # 2. Claude Code
    cc_paths = [
        os.path.join(home_dir, ".claude.json"),
        os.path.join(home_dir, ".claude"),
        os.path.join(project_dir, ".mcp.json"),
        os.path.join(project_dir, "CLAUDE.md"),
    ]
    results.append(("claude-code", bool(shutil.which("claude")) or any(os.path.exists(p) for p in cc_paths), os.path.join(home_dir, ".claude.json")))
    # 3. Cursor
    cur_paths = [os.path.join(home_dir, ".cursor"), os.path.join(project_dir, ".cursor")]
    results.append(("cursor", bool(shutil.which("cursor")) or any(os.path.exists(p) for p in cur_paths), os.path.join(home_dir, ".cursor", "mcp.json")))
    # 4. Codex CLI
    codex_paths = [os.path.join(home_dir, ".codex"), os.path.join(project_dir, ".codex")]
    results.append(("codex", bool(shutil.which("codex")) or any(os.path.exists(p) for p in codex_paths), os.path.join(home_dir, ".codex", "config.toml")))
    # 5. Gemini CLI
    gcli_paths = [os.path.join(home_dir, ".gemini", "settings.json"), os.path.join(project_dir, ".gemini", "settings.json")]
    results.append(("gemini-cli", bool(shutil.which("gemini")) or any(os.path.exists(p) for p in gcli_paths), os.path.join(home_dir, ".gemini", "settings.json")))
    # 6. Windsurf
    ws_path = os.path.join(home_dir, ".codeium", "windsurf")
    results.append(("windsurf", os.path.exists(ws_path), os.path.join(ws_path, "mcp_config.json")))
    # 7. OpenCode
    oc_paths = [
        os.path.join(home_dir, ".config", "opencode"),
        os.path.join(project_dir, "opencode.json"),
        os.path.join(project_dir, "opencode.jsonc"),
    ]
    results.append(("opencode", bool(shutil.which("opencode")) or any(os.path.exists(p) for p in oc_paths), os.path.join(home_dir, ".config", "opencode", "opencode.json")))
    # 8. VS Code
    vsc_paths = [os.path.join(project_dir, ".vscode"), os.path.dirname(_vscode_user_mcp_path(home_dir))]
    results.append(("vscode", bool(shutil.which("code")) or any(os.path.exists(p) for p in vsc_paths), os.path.join(project_dir, ".vscode", "mcp.json")))
    # 9. Claude Desktop
    cd_cfg = _claude_desktop_config_path(home_dir)
    results.append(("claude-desktop", os.path.exists(os.path.dirname(cd_cfg)), cd_cfg))
    # 10. Roo Code
    roo_user = _find_existing_roo_user_mcp_path(home_dir)
    roo_proj = os.path.join(project_dir, ".roo")
    results.append(("roo-code", bool(roo_user) or os.path.exists(roo_proj), roo_user or os.path.join(roo_proj, "mcp.json")))
    return results


def install_agent(
    agent,
    scope="user",
    mode=None,
    explicit_mode=False,
    workspace_root=None,
    python_cmd=None,
    write_mode=False,
    no_hooks=False,
    shared_hooks=False,
    home_dir=None,
    project_dir=None,
    cache_ttl=None,
    no_cold_breaker=False,
    no_toast=False,
):
    """Install MemIR-MCP for one agent. Returns (ok, logs)."""
    home = _get_home(home_dir)
    proj = os.path.abspath(project_dir or os.getcwd())
    ws_root = _resolve_workspace_root(workspace_root, proj)
    py_cmd = python_cmd or sys.executable
    eff_mode = mode or "split"
    logs = []
    if cache_ttl is not None and int(cache_ttl) < 1:
        logs.append("[ERROR] --cache-ttl must be a positive integer (got %r)" % (cache_ttl,))
        return False, logs

    if ws_root and write_mode and not os.path.isdir(ws_root):
        logs.append("[ERROR] --workspace-root directory does not exist: %s" % ws_root)
        return False, logs

    # Special safety policy for Claude Desktop (Constraint #1)
    if agent == "claude-desktop":
        if scope == "project":
            logs.append("[INFO] Claude Desktop only supports user-level config; using user scope.")
            scope = "user"
        if not ws_root:
            if explicit_mode and eff_mode != "readonly":
                logs.append(
                    "[ERROR] claude-desktop with --%s requires explicit --workspace-root <dir> "
                    "(prevents binding py_exec/sandbox to home or system directories). "
                    "Omit --%s to install safely in --readonly mode, or pass --workspace-root <dir>."
                    % (eff_mode, eff_mode)
                )
                return False, logs
            if not explicit_mode:
                eff_mode = "readonly"
                logs.append("[SAFE DEFAULT] claude-desktop without --workspace-root defaults to --readonly (cm_read only).")

    if scope == "project" and (os.path.isabs(py_cmd) or os.path.isabs(SERVER_PY)):
        logs.append(
            "[NOTE] Project-scope config embeds local machine paths (%s). "
            "Add to .gitignore if sharing this repo, or pass --python python3 for portable Python."
            % py_cmd
        )

    use_rust = (python_cmd is None) and os.path.isfile(RUST_BIN) and (os.environ.get("CODEMODE_FORCE_PYTHON") != "1")
    if use_rust:
        rust_args = ["--mcp"]
        if eff_mode == "readonly":
            rust_args.append("--readonly")
        elif eff_mode == "sandbox":
            rust_args.append("--sandbox")
        elif eff_mode == "minimal":
            rust_args.append("--minimal")
        if ws_root:
            rust_args.extend(["--workspace-root", ws_root])
        # Install a lock-safe copy under ~/.memir-mcp/bin/ so live non-Antigravity agents never lock target/release
        installed_bin = os.path.join(home, ".memir-mcp", "bin", _host_policy.rust_binary_name())
        if write_mode:
            ok_cp, swapped, cp_err = _host_policy.copy_binary_lock_safe(RUST_BIN, installed_bin)
            if ok_cp:
                server_cmd = installed_bin
                if swapped:
                    logs.append("[ACTION] Hot-swapped live memir-rust binary -> reload MCP client: %s" % installed_bin)
            else:
                logs.append("[WARN] Could not copy memir-rust to %s (%s); using repo binary" % (installed_bin, cp_err))
                server_cmd = RUST_BIN
        else:
            server_cmd = installed_bin if os.path.isfile(installed_bin) else RUST_BIN
        server_args = rust_args
    else:
        server_cmd = py_cmd
        server_args = build_server_args(mode=eff_mode, workspace_root=ws_root)
    guard_env = {}
    if use_rust:
        guard_env["MEMIR_PYTHON"] = py_cmd
        guard_env["MEMIR_WORKER_PATH"] = WORKER_PY
        guard_env["MEMIR_THREADS"] = "2"
    if cache_ttl is not None:
        guard_env["CODEMODE_CACHE_TTL_SECONDS"] = str(int(cache_ttl))
    if no_cold_breaker:
        guard_env["CODEMODE_COLD_BREAKER_TOKENS"] = "0"
    if no_toast:
        guard_env["CODEMODE_TTL_TOAST"] = "0"
    std_entry = {"command": server_cmd, "args": server_args}
    if guard_env:
        std_entry["env"] = dict(guard_env)
    rules_block = build_rules_block(agent, mode=eff_mode, scope=scope, workspace_root=ws_root)
    ok = True

    if agent == "claude-code":
        mcp_path = os.path.join(home, ".claude.json") if scope == "user" else os.path.join(proj, ".mcp.json")
        rules_path = os.path.join(home, ".claude", "CLAUDE.md") if scope == "user" else os.path.join(proj, "CLAUDE.md")
        if scope == "user":
            settings_path = os.path.join(home, ".claude", "settings.json")
        else:
            settings_path = os.path.join(proj, ".claude", "settings.json" if shared_hooks else "settings.local.json")

        s_ok, _ = _upsert_json_server(mcp_path, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
        ok = ok and s_ok
        ok = _upsert_markdown_block(rules_path, rules_block, write_mode, home, logs) and ok

        if not no_hooks:
            try:
                hook_cmds = {
                    ev_name: build_claude_hook_command(
                        py_cmd,
                        mode=eff_mode,
                        event=ev_name,
                        cache_ttl=cache_ttl,
                        no_cold_breaker=no_cold_breaker,
                        no_toast=no_toast,
                    )
                    for ev_name in ("SessionStart", "UserPromptSubmit", "Stop")
                }
            except ValueError as exc:
                logs.append("[ERROR] Refused unsafe Claude Code hook command: %s" % exc)
                return False, logs
            sdata, err_kind, err_msg = load_json_safe(settings_path)
            if err_kind is not None:
                logs.append("[SKIP] %s — %s" % (settings_path, err_msg))
                if err_kind == "jsonc_comments":
                    hook_snippet = json.dumps(
                        {
                            "hooks": {
                                ev_name: [
                                    {
                                        "matcher": "",
                                        "hooks": [{"type": "command", "command": cmd_s, "timeout": 10}],
                                    }
                                ]
                                for ev_name, cmd_s in hook_cmds.items()
                            }
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    logs.append("Paste manually into %s:\n%s" % (settings_path, hook_snippet))
                ok = False
            else:
                h_ok, h_err = _upsert_claude_hooks(sdata, hook_cmds)
                if not h_ok:
                    logs.append("[SKIP] %s — %s" % (settings_path, h_err))
                    ok = False
                elif not write_mode:
                    logs.append(
                        "[DRY-RUN] Would register Claude Code hooks (SessionStart, UserPromptSubmit, Stop) in %s"
                        % settings_path
                    )
                else:
                    bak = _backup_file(settings_path, home)
                    if bak:
                        logs.append("[BACKUP] %s" % bak)
                    _atomic_write_text(settings_path, json.dumps(sdata, ensure_ascii=False, indent=2) + "\n")
                    logs.append(
                        "[OK] Registered Claude Code hooks (SessionStart + UserPromptSubmit + Stop): %s" % settings_path
                    )
        return ok, logs

    if agent == "cursor":
        mcp_path = os.path.join(home, ".cursor", "mcp.json") if scope == "user" else os.path.join(proj, ".cursor", "mcp.json")
        s_ok, _ = _upsert_json_server(mcp_path, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
        ok = ok and s_ok
        if scope == "project":
            mdc_path = os.path.join(proj, ".cursor", "rules", "memir-mcp.mdc")
            ok = _write_standalone_rule(mdc_path, build_cursor_mdc(mode=eff_mode, scope=scope, workspace_root=ws_root), write_mode, home, logs) and ok
            _remove_standalone_rule(os.path.join(proj, ".cursor", "rules", "codemodeagy.mdc"), write_mode, home, logs)
        else:
            logs.append(
                "[INFO] Cursor does not auto-load ~/.cursor/rules/*.mdc (user rules live in Cursor Settings UI). "
                "No orphan .mdc file was created. Run `--agent cursor --scope project --write` inside a repo for .cursor/rules/memir-mcp.mdc, "
                "or paste the rule below into Cursor Settings > Rules for AI:"
            )
            logs.append(rules_block)
        return ok, logs

    if agent == "codex":
        toml_path = os.path.join(home, ".codex", "config.toml") if scope == "user" else os.path.join(proj, ".codex", "config.toml")
        rules_path = os.path.join(home, ".codex", "AGENTS.md") if scope == "user" else os.path.join(proj, "AGENTS.md")
        existing = ""
        if os.path.isfile(toml_path):
            try:
                with open(toml_path, "r", encoding="utf-8-sig") as fh:
                    existing = fh.read()
            except OSError as exc:
                logs.append("[ERROR] Cannot read %s: %s" % (toml_path, exc))
                return False, logs
        if _has_unmanaged_codex_section(existing):
            logs.append(
                "[SKIP] %s already has a manual [mcp_servers.code-mode] table outside %s/%s markers. "
                "Remove it first to avoid duplicate TOML table keys."
                % (toml_path, TOML_BEGIN, TOML_END)
            )
            ok = False
        else:
            toml_block = build_codex_toml_block(server_cmd, server_args, env=guard_env)
            base_toml, _ = _strip_marked_block(existing, LEGACY_TOML_BEGIN, LEGACY_TOML_END)
            updated_toml = upsert_marked_block(base_toml, TOML_BEGIN, TOML_END, toml_block)
            if not write_mode:
                logs.append("[DRY-RUN] Would upsert [mcp_servers.code-mode] in %s:\n%s" % (toml_path, toml_block))
            else:
                if os.path.isfile(toml_path) and existing == updated_toml:
                    logs.append("[OK] Codex config.toml already up to date: %s" % toml_path)
                else:
                    bak = _backup_file(toml_path, home)
                    if bak:
                        logs.append("[BACKUP] %s" % bak)
                    _atomic_write_text(toml_path, updated_toml)
                    logs.append("[OK] Updated Codex config.toml: %s" % toml_path)
        ok = _upsert_markdown_block(rules_path, rules_block, write_mode, home, logs) and ok
        return ok, logs

    if agent == "gemini-cli":
        # Strictly touches settings.json + GEMINI.md only — NEVER Antigravity plugin/mcp_config.json
        mcp_path = os.path.join(home, ".gemini", "settings.json") if scope == "user" else os.path.join(proj, ".gemini", "settings.json")
        rules_path = os.path.join(home, ".gemini", "GEMINI.md") if scope == "user" else os.path.join(proj, "GEMINI.md")
        s_ok, _ = _upsert_json_server(mcp_path, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
        ok = ok and s_ok
        ok = _upsert_markdown_block(rules_path, rules_block, write_mode, home, logs) and ok
        return ok, logs

    if agent == "windsurf":
        mcp_path = os.path.join(home, ".codeium", "windsurf", "mcp_config.json")
        s_ok, _ = _upsert_json_server(mcp_path, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
        ok = ok and s_ok
        if scope == "project":
            rule_path = os.path.join(proj, ".windsurf", "rules", "memir-mcp.md")
            ok = _write_standalone_rule(rule_path, rules_block + "\n", write_mode, home, logs) and ok
            _remove_standalone_rule(os.path.join(proj, ".windsurf", "rules", "codemodeagy.md"), write_mode, home, logs)
            logs.append("[INFO] Windsurf reads MCP config globally from %s." % mcp_path)
        else:
            global_rules = os.path.join(home, ".codeium", "windsurf", "memories", "global_rules.md")
            ok = _upsert_markdown_block(global_rules, rules_block, write_mode, home, logs) and ok
        return ok, logs

    if agent == "opencode":
        if scope == "user":
            jsonc_p = os.path.join(home, ".config", "opencode", "opencode.jsonc")
            json_p = os.path.join(home, ".config", "opencode", "opencode.json")
            mcp_path = jsonc_p if (os.path.isfile(jsonc_p) and not os.path.isfile(json_p)) else json_p
            rules_path = os.path.join(home, ".config", "opencode", "AGENTS.md")
        else:
            jsonc_p = os.path.join(proj, "opencode.jsonc")
            json_p = os.path.join(proj, "opencode.json")
            mcp_path = jsonc_p if (os.path.isfile(jsonc_p) and not os.path.isfile(json_p)) else json_p
            rules_path = os.path.join(proj, "AGENTS.md")
        oc_entry = {
            "type": "local",
            "command": [py_cmd] + server_args,
            "enabled": True,
        }
        s_ok, _ = _upsert_json_server(mcp_path, "mcp", "code-mode", oc_entry, write_mode, home, logs)
        ok = ok and s_ok
        ok = _upsert_markdown_block(rules_path, rules_block, write_mode, home, logs) and ok
        return ok, logs

    if agent == "vscode":
        mcp_path = _vscode_user_mcp_path(home) if scope == "user" else os.path.join(proj, ".vscode", "mcp.json")
        vsc_entry = {"type": "stdio", "command": py_cmd, "args": server_args}
        s_ok, _ = _upsert_json_server(mcp_path, "servers", "code-mode", vsc_entry, write_mode, home, logs)
        ok = ok and s_ok
        if scope == "project":
            rules_path = os.path.join(proj, ".github", "copilot-instructions.md")
            ok = _upsert_markdown_block(rules_path, rules_block, write_mode, home, logs) and ok
        else:
            logs.append("[INFO] For VS Code Copilot instructions, run `--agent vscode --scope project --write` inside a repo.")
        return ok, logs

    if agent == "claude-desktop":
        mcp_path = _claude_desktop_config_path(home)
        s_ok, _ = _upsert_json_server(mcp_path, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
        ok = ok and s_ok
        return ok, logs

    if agent == "roo-code":
        if scope == "user":
            roo_user_mcp = _find_existing_roo_user_mcp_path(home)
            if not roo_user_mcp:
                logs.append(
                    "[SKIP] No existing Roo Code globalStorage mcp_settings.json found (never guessing VS Code storage paths). "
                    "Use `--agent roo-code --scope project --write` to configure .roo/mcp.json and .roo/rules/memir-mcp.md."
                )
                return False, logs
            s_ok, _ = _upsert_json_server(roo_user_mcp, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
            return s_ok, logs
        mcp_path = os.path.join(proj, ".roo", "mcp.json")
        rule_path = os.path.join(proj, ".roo", "rules", "memir-mcp.md")
        s_ok, _ = _upsert_json_server(mcp_path, "mcpServers", "code-mode", std_entry, write_mode, home, logs)
        ok = ok and s_ok
        ok = _write_standalone_rule(rule_path, rules_block + "\n", write_mode, home, logs) and ok
        _remove_standalone_rule(os.path.join(proj, ".roo", "rules", "codemodeagy.md"), write_mode, home, logs)
        return ok, logs

    logs.append("[ERROR] Unknown agent: %s" % agent)
    return False, logs


def uninstall_agent(agent, scope="user", write_mode=False, home_dir=None, project_dir=None):
    """Uninstall MemIR-MCP entries for one agent cleanly (deleting empty orphan rule files)."""
    home = _get_home(home_dir)
    proj = os.path.abspath(project_dir or os.getcwd())
    logs = []
    ok = True

    if agent == "claude-code":
        mcp_path = os.path.join(home, ".claude.json") if scope == "user" else os.path.join(proj, ".mcp.json")
        rules_path = os.path.join(home, ".claude", "CLAUDE.md") if scope == "user" else os.path.join(proj, "CLAUDE.md")
        settings_paths = (
            [os.path.join(home, ".claude", "settings.json")]
            if scope == "user"
            else [os.path.join(proj, ".claude", "settings.local.json"), os.path.join(proj, ".claude", "settings.json")]
        )
        r_ok, _ = _remove_json_server(mcp_path, "mcpServers", "code-mode", write_mode, home, logs)
        ok = ok and r_ok
        m_ok, _ = _remove_markdown_block(rules_path, write_mode, home, logs)
        ok = ok and m_ok
        for sp in settings_paths:
            if not os.path.isfile(sp):
                continue
            sdata, err_kind, err_msg = load_json_safe(sp)
            if err_kind is not None:
                logs.append("[SKIP] %s — %s" % (sp, err_msg))
                ok = False
                continue
            if _remove_claude_hooks(sdata):
                if not write_mode:
                    logs.append("[DRY-RUN] Would remove MemIR-MCP hooks from %s" % sp)
                else:
                    bak = _backup_file(sp, home)
                    if bak:
                        logs.append("[BACKUP] %s" % bak)
                    if not sdata:
                        os.unlink(sp)
                        logs.append("[OK] Removed hooks and deleted empty settings file: %s" % sp)
                    else:
                        _atomic_write_text(sp, json.dumps(sdata, ensure_ascii=False, indent=2) + "\n")
                        logs.append("[OK] Removed MemIR-MCP hooks (SessionStart/UserPromptSubmit/Stop) from %s" % sp)
        return ok, logs

    if agent == "cursor":
        mcp_path = os.path.join(home, ".cursor", "mcp.json") if scope == "user" else os.path.join(proj, ".cursor", "mcp.json")
        r_ok, _ = _remove_json_server(mcp_path, "mcpServers", "code-mode", write_mode, home, logs)
        ok = ok and r_ok
        if scope == "project":
            s1_ok, _ = _remove_standalone_rule(os.path.join(proj, ".cursor", "rules", "memir-mcp.mdc"), write_mode, home, logs)
            s2_ok, _ = _remove_standalone_rule(os.path.join(proj, ".cursor", "rules", "codemodeagy.mdc"), write_mode, home, logs)
            ok = ok and s1_ok and s2_ok
        return ok, logs

    if agent == "codex":
        toml_path = os.path.join(home, ".codex", "config.toml") if scope == "user" else os.path.join(proj, ".codex", "config.toml")
        rules_path = os.path.join(home, ".codex", "AGENTS.md") if scope == "user" else os.path.join(proj, "AGENTS.md")
        if os.path.isfile(toml_path):
            try:
                with open(toml_path, "r", encoding="utf-8-sig") as fh:
                    raw = fh.read()
                cleaned, f_cur = _strip_marked_block(raw, TOML_BEGIN, TOML_END)
                cleaned, f_leg = _strip_marked_block(cleaned, LEGACY_TOML_BEGIN, LEGACY_TOML_END)
                if f_cur or f_leg:
                    if not write_mode:
                        logs.append("[DRY-RUN] Would remove MemIR-MCP TOML block from %s" % toml_path)
                    else:
                        bak = _backup_file(toml_path, home)
                        if bak:
                            logs.append("[BACKUP] %s" % bak)
                        if not cleaned.strip():
                            os.unlink(toml_path)
                            logs.append("[OK] Removed TOML block and deleted empty file: %s" % toml_path)
                        else:
                            _atomic_write_text(toml_path, cleaned)
                            logs.append("[OK] Removed MemIR-MCP TOML block from %s" % toml_path)
            except OSError as exc:
                logs.append("[SKIP] %s — %s" % (toml_path, exc))
                ok = False
        m_ok, _ = _remove_markdown_block(rules_path, write_mode, home, logs)
        ok = ok and m_ok
        return ok, logs

    if agent == "gemini-cli":
        mcp_path = os.path.join(home, ".gemini", "settings.json") if scope == "user" else os.path.join(proj, ".gemini", "settings.json")
        rules_path = os.path.join(home, ".gemini", "GEMINI.md") if scope == "user" else os.path.join(proj, "GEMINI.md")
        r_ok, _ = _remove_json_server(mcp_path, "mcpServers", "code-mode", write_mode, home, logs)
        m_ok, _ = _remove_markdown_block(rules_path, write_mode, home, logs)
        return (r_ok and m_ok), logs

    if agent == "windsurf":
        mcp_path = os.path.join(home, ".codeium", "windsurf", "mcp_config.json")
        r_ok, _ = _remove_json_server(mcp_path, "mcpServers", "code-mode", write_mode, home, logs)
        ok = ok and r_ok
        if scope == "project":
            s1_ok, _ = _remove_standalone_rule(os.path.join(proj, ".windsurf", "rules", "memir-mcp.md"), write_mode, home, logs)
            s2_ok, _ = _remove_standalone_rule(os.path.join(proj, ".windsurf", "rules", "codemodeagy.md"), write_mode, home, logs)
            ok = ok and s1_ok and s2_ok
        else:
            m_ok, _ = _remove_markdown_block(os.path.join(home, ".codeium", "windsurf", "memories", "global_rules.md"), write_mode, home, logs)
            ok = ok and m_ok
        return ok, logs

    if agent == "opencode":
        if scope == "user":
            mcp_paths = [os.path.join(home, ".config", "opencode", "opencode.json"), os.path.join(home, ".config", "opencode", "opencode.jsonc")]
            rules_path = os.path.join(home, ".config", "opencode", "AGENTS.md")
        else:
            mcp_paths = [os.path.join(proj, "opencode.json"), os.path.join(proj, "opencode.jsonc")]
            rules_path = os.path.join(proj, "AGENTS.md")
        for mp in mcp_paths:
            r_ok, _ = _remove_json_server(mp, "mcp", "code-mode", write_mode, home, logs)
            ok = ok and r_ok
        m_ok, _ = _remove_markdown_block(rules_path, write_mode, home, logs)
        return (ok and m_ok), logs

    if agent == "vscode":
        mcp_path = _vscode_user_mcp_path(home) if scope == "user" else os.path.join(proj, ".vscode", "mcp.json")
        r_ok, _ = _remove_json_server(mcp_path, "servers", "code-mode", write_mode, home, logs)
        ok = ok and r_ok
        if scope == "project":
            m_ok, _ = _remove_markdown_block(os.path.join(proj, ".github", "copilot-instructions.md"), write_mode, home, logs)
            ok = ok and m_ok
        return ok, logs

    if agent == "claude-desktop":
        mcp_path = _claude_desktop_config_path(home)
        r_ok, _ = _remove_json_server(mcp_path, "mcpServers", "code-mode", write_mode, home, logs)
        return r_ok, logs

    if agent == "roo-code":
        if scope == "user":
            roo_user_mcp = _find_existing_roo_user_mcp_path(home)
            if not roo_user_mcp:
                logs.append("[INFO] No existing Roo Code globalStorage mcp_settings.json found.")
                return True, logs
            r_ok, _ = _remove_json_server(roo_user_mcp, "mcpServers", "code-mode", write_mode, home, logs)
            return r_ok, logs
        r_ok, _ = _remove_json_server(os.path.join(proj, ".roo", "mcp.json"), "mcpServers", "code-mode", write_mode, home, logs)
        s1_ok, _ = _remove_standalone_rule(os.path.join(proj, ".roo", "rules", "memir-mcp.md"), write_mode, home, logs)
        s2_ok, _ = _remove_standalone_rule(os.path.join(proj, ".roo", "rules", "codemodeagy.md"), write_mode, home, logs)
        return (r_ok and s1_ok and s2_ok), logs

    logs.append("[ERROR] Unknown agent: %s" % agent)
    return False, logs


def doctor_agent(agent, scope="user", home_dir=None, project_dir=None):
    """Verify installation health for one agent (read-only). Returns (ok, lines)."""
    home = _get_home(home_dir)
    proj = os.path.abspath(project_dir or os.getcwd())
    lines = []

    def _check_json(path, root_key):
        if not os.path.isfile(path):
            return False, "missing (%s)" % path
        data, err_kind, err_msg = load_json_safe(path)
        if err_kind is not None:
            return False, err_msg
        entry = (data.get(root_key) or {}).get("code-mode") if isinstance(data.get(root_key), dict) else None
        if not isinstance(entry, dict):
            return False, "code-mode not configured in %s" % path
        return True, "configured in %s" % path

    def _check_md(path):
        if not os.path.isfile(path):
            return False, "missing (%s)" % path
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                raw = fh.read()
            if MD_BEGIN in raw and MD_END in raw:
                return True, "managed block present (%s)" % path
            return False, "MemIR-MCP block not found (%s)" % path
        except OSError as exc:
            return False, str(exc)

    ok = True
    if agent == "claude-code":
        mcp_p = os.path.join(home, ".claude.json") if scope == "user" else os.path.join(proj, ".mcp.json")
        md_p = os.path.join(home, ".claude", "CLAUDE.md") if scope == "user" else os.path.join(proj, "CLAUDE.md")
        sp_list = [os.path.join(home, ".claude", "settings.json")] if scope == "user" else [
            os.path.join(proj, ".claude", "settings.local.json"),
            os.path.join(proj, ".claude", "settings.json"),
        ]
        c1, d1 = _check_json(mcp_p, "mcpServers")
        c2, d2 = _check_md(md_p)
        hook_ok = False
        hook_detail = "not registered"
        guard_detail = "ColdCacheBreaker=off, SessionHandoff=off, GUIGate=available (PreToolUse bridge)"
        for sp in sp_list:
            if os.path.isfile(sp):
                sdata, ek, _ = load_json_safe(sp)
                if ek is None and isinstance(sdata.get("hooks"), dict):
                    hmap = sdata.get("hooks") or {}
                    has_ss = any(_is_codemode_claude_hook_entry(e) for e in (hmap.get("SessionStart") or []))
                    has_up = any(_is_codemode_claude_hook_entry(e) for e in (hmap.get("UserPromptSubmit") or []))
                    has_st = any(_is_codemode_claude_hook_entry(e) for e in (hmap.get("Stop") or []))
                    if has_ss or has_up or has_st:
                        hook_ok = has_ss and has_up and has_st
                        ev_tags = [ev for ev, present in (("SessionStart", has_ss), ("UserPromptSubmit", has_up), ("Stop", has_st)) if present]
                        hook_detail = "%s in %s" % ("+".join(ev_tags), sp)
                        up_cmds = [
                            str(h.get("command") or "")
                            for e in (hmap.get("UserPromptSubmit") or [])
                            if _is_codemode_claude_hook_entry(e)
                            for h in (e.get("hooks") or [])
                            if isinstance(h, dict)
                        ]
                        cb_disabled = any("--no-cold-breaker" in c for c in up_cmds)
                        guard_detail = (
                            "ColdCacheBreaker=%s, SessionHandoff=%s, GUIGate=ready (>=120K)"
                            % (
                                "enabled" if (has_up and not cb_disabled) else "disabled",
                                "enabled" if (has_ss and has_st) else "partial",
                            )
                        )
                        break
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
        lines.append("  [%s] Hooks : %s" % ("PASS" if hook_ok else "WARN", hook_detail))
        lines.append("  [%s] Guard : %s" % ("PASS" if hook_ok else "INFO", guard_detail))
        ok = c1 and c2
    elif agent == "cursor":
        mcp_p = os.path.join(home, ".cursor", "mcp.json") if scope == "user" else os.path.join(proj, ".cursor", "mcp.json")
        c1, d1 = _check_json(mcp_p, "mcpServers")
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        ok = c1
        if scope == "project":
            mdc_p = os.path.join(proj, ".cursor", "rules", "memir-mcp.mdc")
            c2, d2 = _check_md(mdc_p)
            lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
            ok = ok and c2
    elif agent == "codex":
        toml_p = os.path.join(home, ".codex", "config.toml") if scope == "user" else os.path.join(proj, ".codex", "config.toml")
        md_p = os.path.join(home, ".codex", "AGENTS.md") if scope == "user" else os.path.join(proj, "AGENTS.md")
        c1 = False
        d1 = "missing (%s)" % toml_p
        if os.path.isfile(toml_p):
            try:
                with open(toml_p, "r", encoding="utf-8-sig") as fh:
                    raw = fh.read()
                c1 = TOML_BEGIN in raw and "[mcp_servers.code-mode]" in raw
                d1 = "configured in %s" % toml_p if c1 else "code-mode block not found (%s)" % toml_p
            except OSError as exc:
                c1 = False
                d1 = "cannot read %s: %s" % (toml_p, exc)
        c2, d2 = _check_md(md_p)
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
        ok = c1 and c2
    elif agent == "gemini-cli":
        mcp_p = os.path.join(home, ".gemini", "settings.json") if scope == "user" else os.path.join(proj, ".gemini", "settings.json")
        md_p = os.path.join(home, ".gemini", "GEMINI.md") if scope == "user" else os.path.join(proj, "GEMINI.md")
        c1, d1 = _check_json(mcp_p, "mcpServers")
        c2, d2 = _check_md(md_p)
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
        ok = c1 and c2
    elif agent == "windsurf":
        mcp_p = os.path.join(home, ".codeium", "windsurf", "mcp_config.json")
        md_p = os.path.join(proj, ".windsurf", "rules", "memir-mcp.md") if scope == "project" else os.path.join(home, ".codeium", "windsurf", "memories", "global_rules.md")
        c1, d1 = _check_json(mcp_p, "mcpServers")
        c2, d2 = _check_md(md_p)
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
        ok = c1 and c2
    elif agent == "opencode":
        if scope == "user":
            jp = os.path.join(home, ".config", "opencode", "opencode.json")
            jcp = os.path.join(home, ".config", "opencode", "opencode.jsonc")
            mcp_p = jcp if (os.path.isfile(jcp) and not os.path.isfile(jp)) else jp
            md_p = os.path.join(home, ".config", "opencode", "AGENTS.md")
        else:
            jp = os.path.join(proj, "opencode.json")
            jcp = os.path.join(proj, "opencode.jsonc")
            mcp_p = jcp if (os.path.isfile(jcp) and not os.path.isfile(jp)) else jp
            md_p = os.path.join(proj, "AGENTS.md")
        c1, d1 = _check_json(mcp_p, "mcp")
        c2, d2 = _check_md(md_p)
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
        ok = c1 and c2
    elif agent == "vscode":
        mcp_p = _vscode_user_mcp_path(home) if scope == "user" else os.path.join(proj, ".vscode", "mcp.json")
        c1, d1 = _check_json(mcp_p, "servers")
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        ok = c1
        if scope == "project":
            c2, d2 = _check_md(os.path.join(proj, ".github", "copilot-instructions.md"))
            lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
            ok = ok and c2
    elif agent == "claude-desktop":
        c1, d1 = _check_json(_claude_desktop_config_path(home), "mcpServers")
        lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
        ok = c1
    elif agent == "roo-code":
        if scope == "user":
            mp = _find_existing_roo_user_mcp_path(home)
            if not mp:
                lines.append("  [FAIL] MCP   : no existing Roo Code globalStorage mcp_settings.json")
                ok = False
            else:
                c1, d1 = _check_json(mp, "mcpServers")
                lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
                ok = c1
        else:
            c1, d1 = _check_json(os.path.join(proj, ".roo", "mcp.json"), "mcpServers")
            c2, d2 = _check_md(os.path.join(proj, ".roo", "rules", "memir-mcp.md"))
            lines.append("  [%s] MCP   : %s" % ("PASS" if c1 else "FAIL", d1))
            lines.append("  [%s] Rules : %s" % ("PASS" if c2 else "FAIL", d2))
            ok = c1 and c2
    return ok, lines


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def _parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="Unified zero-dependency multi-agent installer & doctor for MemIR-MCP v%s" % VERSION,
    )
    p.add_argument(
        "--agent",
        default="",
        help="Target agent(s), comma-separated or 'all'. Choices: %s" % ", ".join(ALL_AGENTS),
    )
    p.add_argument("--detect", action="store_true", help="Read-only scan of detected agents on this machine/project")
    p.add_argument("--scope", choices=("user", "project"), default="user", help="Install scope (default: user)")
    p.add_argument("--project-dir", default=None, help="Project root for --scope project (default: current directory)")
    p.add_argument("--workspace-root", default=None, help="Bind server.py to this workspace root (resolved to realpath)")
    p.add_argument("--python", dest="python_cmd", default=None, help="Python executable/command (default: sys.executable)")
    p.add_argument("--home", dest="home_dir", default=None, help="Override home directory (primarily for testing)")

    mode_g = p.add_mutually_exclusive_group()
    mode_g.add_argument("--split", action="store_true", help="Full 3-tool split-privilege mode (cm_read + py_exec + py_reset)")
    mode_g.add_argument("--readonly", action="store_true", help="Hard read-only mode (cm_read only; py_exec disabled)")
    mode_g.add_argument("--sandbox", action="store_true", help="Split mode with CPython audit-hook guardrail on py_exec")
    mode_g.add_argument("--minimal", action="store_true", help="Minimal mode (py_exec + py_reset only)")

    p.add_argument("--no-hooks", action="store_true", help="Skip installing native hooks (Claude Code SessionStart/UserPromptSubmit/Stop)")
    p.add_argument("--shared-hooks", action="store_true", help="For Claude Code --scope project, write hooks to .claude/settings.json instead of settings.local.json")
    p.add_argument("--cache-ttl", dest="cache_ttl", type=int, default=None, help="Prompt-cache idle TTL in seconds for Cold-Cache Circuit Breaker (default: model-aware, Claude 3600 / Gemini 1800)")
    p.add_argument("--no-cold-breaker", action="store_true", help="Disable Cold-Cache Circuit Breaker hook enforcement")
    p.add_argument("--no-toast", action="store_true", help="Disable detached OS desktop toast before cache-TTL cliff")
    p.add_argument("--write", action="store_true", help="Apply install changes to disk (default for install is dry-run)")
    p.add_argument("--dry-run", action="store_true", help="Preview changes without modifying disk (also works with --uninstall)")
    p.add_argument("--uninstall", action="store_true", help="Remove MemIR-MCP config, rules, and hooks cleanly (applies immediately unless --dry-run)")
    p.add_argument("--doctor", action="store_true", help="Verify MemIR-MCP configuration for selected agent(s)")
    return p.parse_args(argv)


def _resolve_agents_arg(raw_agent, home_dir, project_dir):
    if not raw_agent:
        return [], "Specify --agent <name[,name2]|all> or --detect. Available: %s" % ", ".join(ALL_AGENTS)
    if raw_agent.strip().lower() == "all":
        detected = [name for name, present, _ in detect_agents(home_dir, project_dir) if present]
        return (detected if detected else list(ALL_AGENTS)), None
    chosen = []
    for part in raw_agent.split(","):
        a = part.strip().lower()
        if not a:
            continue
        if a not in ALL_AGENTS:
            return [], "Unknown agent '%s'. Available: %s" % (a, ", ".join(ALL_AGENTS))
        if a not in chosen:
            chosen.append(a)
    return chosen, None


def main(argv=None):
    args = _parse_args(argv)
    home_dir = _get_home(args.home_dir)
    project_dir = os.path.abspath(args.project_dir or os.getcwd())

    if args.detect:
        print("MemIR-MCP v%s — Agent Detection (read-only)" % VERSION)
        print("Server :", SERVER_PY)
        print("Python :", args.python_cmd or sys.executable)
        print()
        for name, present, hint_path in detect_agents(home_dir, project_dir):
            status = "DETECTED" if present else "not found"
            print("  %-15s : %-9s  (%s)" % (name, status, hint_path))
        print("\nRun: python install_agents.py --agent <name> [--scope user|project] [--readonly|--sandbox] --write")
        return 0

    agents, err = _resolve_agents_arg(args.agent, home_dir, project_dir)
    if err:
        print("Error:", err, file=sys.stderr)
        return 2

    if args.cache_ttl is not None and args.cache_ttl < 1:
        print("Error: --cache-ttl must be a positive integer seconds (got %r)" % (args.cache_ttl,), file=sys.stderr)
        return 2

    explicit_mode = args.split or args.readonly or args.sandbox or args.minimal
    mode = "readonly" if args.readonly else ("sandbox" if args.sandbox else ("minimal" if args.minimal else "split"))
    args.mode = mode
    apply_install = bool(args.write and not args.dry_run)
    apply_uninstall = bool(not args.dry_run)

    overall_ok = True
    for agent in agents:
        print("=== %s (scope=%s) ===" % (agent, args.scope))
        if agent == "antigravity":
            if args.uninstall and args.dry_run:
                print("  [DRY-RUN] Would invoke: install_antigravity.py --uninstall")
                continue
            action = "doctor" if args.doctor else ("uninstall" if args.uninstall else "install")
            args.write = apply_install
            rc = _run_antigravity_wrapper(args, action)
            if rc != 0:
                overall_ok = False
            continue

        if args.doctor:
            ok, lines = doctor_agent(agent, scope=args.scope, home_dir=home_dir, project_dir=project_dir)
            for ln in lines:
                print(ln)
            overall_ok = overall_ok and ok
            continue

        if args.uninstall:
            ok, logs = uninstall_agent(
                agent,
                scope=args.scope,
                write_mode=apply_uninstall,
                home_dir=home_dir,
                project_dir=project_dir,
            )
            for ln in logs:
                print(" ", ln)
            overall_ok = overall_ok and ok
            continue

        ok, logs = install_agent(
            agent,
            scope=args.scope,
            mode=mode,
            explicit_mode=explicit_mode,
            workspace_root=args.workspace_root,
            python_cmd=args.python_cmd,
            write_mode=apply_install,
            no_hooks=args.no_hooks,
            shared_hooks=args.shared_hooks,
            home_dir=home_dir,
            project_dir=project_dir,
            cache_ttl=args.cache_ttl,
            no_cold_breaker=args.no_cold_breaker,
            no_toast=args.no_toast,
        )
        for ln in logs:
            print(" ", ln)
        overall_ok = overall_ok and ok

    if not args.uninstall and not apply_install and not args.doctor:
        print("\n[Dry-run complete — 0 files modified. Re-run with --write to apply.]")
    elif args.uninstall and args.dry_run:
        print("\n[Dry-run complete — 0 files modified. Re-run without --dry-run to apply.]")
    elif apply_install and not args.uninstall and not args.doctor:
        print("\nNote: Next turn in open chats will re-read the full prompt uncached; open a New Chat if context is large.")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
