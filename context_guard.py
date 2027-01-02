#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Optional Antigravity Context & Cache Guard Hook for MemIR-MCP v1.4.4 (0 external deps, Python 3.8+ stdlib).

Handles three Antigravity lifecycle events (and shared helpers for `claude_code_hook.py`):
  - PreInvocation : O(1) tail-read (256 KB) of `transcriptPath` -> computes real `effective_context`
                    (`input_tokens + cache_read_tokens + cache_creation_tokens`), enforces the $0.00
                    Cold-Cache Circuit Breaker (`>= 180K` & `>= TTL` idle at turn start, with `!` prefix
                    and 120s 2nd-submit zero-friction bypasses; model-aware TTL: Claude 3600s, Gemini /
                    unknown 1800s hard + 0-token soft warning from 300s), model-switch & post-config-write
                    warnings, maintains 0-token `session_handoff.ir`,
                    spawns a detached single-instance Warm-Compact TTL Toast watcher, emits 0-token
                    `metadata.user_markdown` alerts (`systemMessage: ""` on 100% of normal steps -> zero
                    double-cache-bust!), and performs a 1-shot post-`/compact` checkpoint restore.
  - PreToolUse    : High-context `ask` gates for `swarm` (`>= 170K` or `>= 120K` + `>= 270s` idle, 90s
                    batch debounce) and multi-step GUI/browser automation (`cua-driver`, `browser_*`,
                    `playwright`, `puppeteer`, `computer`, `chrome_devtools` at `>= 120K`, 300s session
                    debounce across both Eager and Lazy `call_mcp_tool`).
  - Stop          : Atomically refreshes `session_handoff.ir` (`<= 1,800 B`, secret-scrubbed) and arms
                    the detached TTL Toast watcher when `effective_context >= 180K`.

Strict architectural boundaries:
  - Lives ONLY in the optional hook layer; Core MCP (`server.py`, `worker.py`, `cm_helpers.py`, `memir/`)
    never imports this module or reads `transcript.jsonl`.
  - Respects `--readonly` (`0` bytes ever written inside the target repository) and clean-repo hygiene
    (never creates `.memir/` in a repository that does not already have `.memir/`).
  - Fails open to `{}` on missing transcript or any unexpected error (<20ms target latency).
"""
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

TAIL_READ_BYTES = 256 * 1024
WARM_COMPACT_THRESHOLD = 155_000
HIGH_TAX_THRESHOLD = 220_000
SWARM_ASK_THRESHOLD = 170_000
COLD_CACHE_MIN_CTX = 120_000
COLD_CACHE_IDLE_SEC = 270.0
COMPACT_PREV_MIN_CTX = 100_000
COMPACT_DROP_RATIO = 0.65
COMPACT_DROP_MIN_DELTA = 40_000
SWARM_DEBOUNCE_SEC = 90.0
SERIAL_READ_STREAK = 4
SCATTERED_EDIT_STREAK = 3
NUDGE_COOLDOWN_STEPS = 12
SMALL_REPO_FILE_THRESHOLD = 15
RESTORE_MAX_BYTES = 1500
RESTORE_WITH_HANDOFF_MAX_BYTES = 5500
CHECKPOINT_MAX_AGE_SEC = 6 * 3600
GUARD_STATE_MAX_AGE_SEC = 48 * 3600
GUARD_STATE_MAX_FILES = 16
MAIN_HANDOFF_PROTECT_WINDOW_SEC = 2 * 3600
HOG_AUDIT_MIN_CTX = 120_000
HOG_AUDIT_MIN_FILE_TOKENS = 8_000
HOG_SPIKE_MIN_CTX = 80_000
HOG_SPIKE_DELTA_TOKENS = 18_000
HOG_ATTACH_MIN_FILE_TOKENS = 1_500
REREAD_LARGE_FILE_MIN_LINES = 800
REREAD_LARGE_FILE_MIN_COUNT = 3
REREAD_PROBE_MAX_BYTES = 512 * 1024
SCHEMA_DRIFT_MIN_BYTES = 64 * 1024

# v1.4.1 Cold-Cache Circuit Breaker, Local Handoff, Detached Watcher & GUI Gate defaults
COLD_BREAKER_DEFAULT_TOKENS = 180_000
# v1.4.2 model-aware cache TTL (explicit --cache-ttl / env / prefs always override)
CACHE_TTL_GEMINI_SEC = 1800.0  # Gemini / unknown: hard-block TTL (implicit cache is best-effort)
CACHE_TTL_CLAUDE_SEC = 3600.0  # Claude: 1h prompt-cache TTL
CACHE_TTL_DEFAULT_SEC = CACHE_TTL_GEMINI_SEC
COLD_SOFT_WARN_SEC = 300.0  # Gemini soft tier: 0-token warning in [300s, hard TTL)
MODEL_SWITCH_WARN_MIN_CTX = 120_000
DELEGATE_HINT_MIN_CTX = 120_000
DELEGATE_HINT_MIN_TURN_STEPS = 8
DELEGATE_HINT_BAND = 40_000
_DELEGATE_TOOL_NAMES = {
    "invoke_subagent",
    "send_message",
    "swarm",
    "post_message",
    "run_workflow",
    "browser_subagent",
    "task",
    "agent",
}
CONFIG_WRITE_WARN_MIN_CTX = 120_000
COLD_BYPASS_WINDOW_SEC = 300.0
HANDOFF_MIN_CTX_TOKENS = 100_000
HANDOFF_MAX_BYTES = 4200
HANDOFF_PROMPT_MAX_BYTES = 320
HANDOFF_PREV_OUTCOME_MAX_BYTES = 600
HANDOFF_OUTCOME_MAX_BYTES = 1600
HANDOFF_THROTTLE_SEC = 25.0
HANDOFF_TTL_DEFAULT_HOURS = 24.0
GUI_GATE_DEFAULT_TOKENS = 120_000
GUI_DEBOUNCE_SEC = 300.0
WATCHER_MIN_CTX_TOKENS = 180_000
WATCHER_COMPACT_EXIT_TOKENS = 150_000
WATCHER_LEAD_DEFAULT_SEC = 90.0

HUD_MID_TURN_DELTA_TOKENS = 10_000

_CLI_OVERRIDES = {
    "cache_ttl": None,
    "no_cold_breaker": False,
    "hard_cold_breaker": False,
    "no_toast": False,
    "always_hud": None,
}

_META_TOOLS = {
    "update_focus",
    "update_steps",
    "send_message",
    "ask_question",
    "notify_user",
}

_SINGLE_READ_TOOLS = {
    "read_file",
    "view_file",
    "grep_search",
    "find_by_name",
    "list_dir",
    "find_files",
}

_EDIT_TOOLS = {
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
}

_SWARM_LAUNCH_ACTIONS = {"", "add", "title"}

# v1.4.2 post-config-write detection (Antigravity re-reads the full prompt uncached on the next turn)
_CONFIG_TARGET_RE = re.compile(r"\.gemini[\\/]+(?:antigravity[\\/]+)?config|mcp_config\.json|plugins[\\/]+code-mode", re.I)
_INSTALLER_WRITE_RE = re.compile(
    r"(?:python[0-9.]*|py)(?:\.exe)?['\"]?\s+[^\n|;&]*?install_(?:antigravity|agents)\.py\b[^\n|;&]*?--(?:write|uninstall)\b",
    re.I,
)
_SHELL_WRITE_RE = re.compile(
    r"\b(?:Copy-Item|Move-Item|Set-Content|Add-Content|Out-File|New-Item|Remove-Item|xcopy|robocopy|"
    r"apply_edits|write_text|write_bytes|shutil\.copy\w*)\b|(?:^|[\s;&|(])(?:copy|cp|mv|move|tee)\s",
    re.I,
)
_WRITE_TOOL_NAMES = {
    "write_file",
    "write_to_file",
    "create_file",
    "edit_file",
    "multi_edit",
    "replace_file_content",
    "multi_replace_file_content",
}
_READ_ONLY_TOOL_NAMES = {"read_file", "view_file", "cm_read", "grep_search", "find_by_name", "list_dir", "find_files"}

_GUI_SERVER_KEYWORDS = (
    "cua-driver",
    "cua_driver",
    "playwright",
    "puppeteer",
    "chrome_devtools",
    "chrome-devtools",
    "browsermcp",
    "browser-use",
    "browser_use",
)

_GUI_TOOL_PREFIXES = (
    "cua-driver",
    "cua_driver",
    "cua_",
    "browser_",
    "playwright_",
    "puppeteer_",
    "computer_",
    "chrome_devtools",
    "chrome-devtools",
    "mcp_cua-driver_",
    "mcp_cua_driver_",
    "mcp_cua_",
    "mcp_browser",
    "mcp_playwright",
    "mcp_puppeteer",
    "mcp_computer",
    "mcp_chrome_devtools",
    "mcp_chrome-devtools",
)

_STATIC_DOC_TOOL_KEYWORDS = (
    "read_url",
    "fetch_url",
    "web_search",
    "search_web",
    "context7",
    "resolve-library-id",
    "get-library-docs",
)

_SKIP_SCAN_DIRS = {
    ".git",
    ".memir",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".next",
    "target",
    ".cache",
}

_SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".kube"}
_SENSITIVE_EXACT = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "_netrc",
    ".htpasswd",
    ".pgpass",
    ".my.cnf",
    ".git-credentials",
    ".dockerconfigjson",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "master.key",
    "credentials.json",
    "client_secret.json",
    "service_account.json",
    "service-account.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.toml",
}
_SENSITIVE_EXTS = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk")
_SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist", ".defaults", ".schema", ".spec", ".md", ".txt")
_SECRET_LINE_RE = re.compile(
    r"(?i)(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|bearer\s+[A-Za-z0-9._-]{8,}|"
    r"sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{8,}|"
    r"AIza[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{12,}|xox[baprs]-[A-Za-z0-9-]{8,})"
)

# Multi-pattern secret scrubber for transcript-derived handoff text (Invariant #5)
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 _-]+KEY-----[\s\S]*?(?:-----END [A-Z0-9 _-]+KEY-----|$)"
)
_DB_CONN_URI_RE = re.compile(
    r"(?i)\b(?:postgres(?:ql)?|mongodb(?:\+srv)?|redis(?:s)?|mysql|mariadb|amqp(?:s)?|mssql)://"
    r"[^/\s:@\"'`]*:[^@\s\"'`]+@[^\s\"'`,;)\]}]+"
)
_BEARER_TOKEN_RE = re.compile(
    r"(?i)\bBearer\s+(?:sk-[A-Za-z0-9_-]{6,}|[A-Za-z0-9._~+/=-]{8,})"
)
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{8,}|"
    r"AIza[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{12,}|xox[baprs]-[A-Za-z0-9-]{8,})"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|private[_-]?key|"
    r"secret|token|password|passwd)\s*[:=]\s*(?:'[^']*'|\"[^\"]*\"|[^\s,;)\]}]+)"
)
_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_UNCLOSED_FENCE_RE = re.compile(r"```[\s\S]*$")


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


def _slice_utf8_clean(text, max_bytes):
    """Slice text to <= max_bytes UTF-8 without splitting mid-word or mid-line when possible."""
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    sliced = _slice_utf8(text, max_bytes)
    if not sliced:
        return sliced
    nl_idx = sliced.rfind("\n")
    if nl_idx >= int(len(sliced) * 0.65):
        return sliced[:nl_idx].rstrip()
    ws_idx = max(sliced.rfind(" "), sliced.rfind("\t"))
    if ws_idx >= int(len(sliced) * 0.75):
        return sliced[:ws_idx].rstrip()
    return sliced.rstrip()


_CKPT_ISO_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\b")


def _checkpoint_max_age_sec():
    raw = (os.environ.get("CODEMODE_CKPT_MAX_AGE_SEC") or "").strip()
    if raw:
        try:
            return max(60.0, float(raw))
        except ValueError:
            pass
    return float(CHECKPOINT_MAX_AGE_SEC)


def _is_checkpoint_stale(ws_dir, ckpt_txt, now_ts=None):
    """Return True when `.memir/checkpoint.ir` has not been updated within `CHECKPOINT_MAX_AGE_SEC` (default 6h)."""
    if not ckpt_txt:
        return True
    now = float(now_ts) if now_ts is not None else time.time()
    max_age = _checkpoint_max_age_sec()
    if ws_dir:
        ckpt_path = os.path.join(ws_dir, ".memir", "checkpoint.ir")
        try:
            if os.path.isfile(ckpt_path):
                mtime = os.path.getmtime(ckpt_path)
                return bool(now > mtime and (now - mtime) > max_age)
        except OSError:
            pass
    for raw_ln in ckpt_txt.splitlines():
        s = raw_ln.strip()
        if s.startswith("@ckpt"):
            m = _CKPT_ISO_RE.search(s)
            if m:
                ts = _parse_iso_ts(m.group(1).replace(" ", "T"))
                if ts > 0:
                    return (now - ts) > max_age
            break
    return False


def _ascii_clean(text):
    return "".join(ch if (32 <= ord(ch) <= 126 or ch in "\n\t") else " " for ch in str(text or ""))


def _is_sensitive_rel(rel_path):
    p = str(rel_path or "").replace("\\", "/").strip()
    if not p:
        return False
    # Strip trailing :line or :line:col suffix if attached
    p = re.sub(r":\d+(?::\d+)?$", "", p)
    parts = [seg.strip().lower() for seg in p.split("/") if seg.strip()]
    if not parts:
        return False
    if ".git" in parts or any(seg in _SENSITIVE_DIRS for seg in parts):
        return True
    name = parts[-1]
    if name in _SENSITIVE_EXACT:
        return True
    if name.startswith(".env.") and not any(name.endswith(s) for s in _SAFE_ENV_SUFFIXES):
        return True
    if any(name.endswith(ext) for ext in _SENSITIVE_EXTS):
        return True
    return False


def redact_secrets(text):
    """Scrub credentials, tokens, PEM keys, DB URIs, and sensitive file paths -> `[REDACTED]`."""
    if not text:
        return ""
    s = str(text)
    s = _PEM_BLOCK_RE.sub("[REDACTED]", s)
    s = _DB_CONN_URI_RE.sub("[REDACTED]", s)
    s = _BEARER_TOKEN_RE.sub("[REDACTED]", s)
    s = _KNOWN_TOKEN_RE.sub("[REDACTED]", s)
    s = _KV_SECRET_RE.sub("[REDACTED]", s)

    def _replace_path_tok(match):
        tok = match.group(0)
        core = tok.strip("\"'`()[]{},;")
        if "=" in core:
            k, v = core.split("=", 1)
            if _is_sensitive_rel(v):
                return k + "=[REDACTED]"
        if _is_sensitive_rel(core):
            return "[REDACTED]"
        return tok

    s = re.sub(r"[^\s,;()\[\]\"'`]+", _replace_path_tok, s)
    return s


def _strip_code_and_logs(text):
    """Strip fenced code blocks and long stack/log dumps before compacting handoff lines."""
    if not text:
        return ""
    s = redact_secrets(str(text))
    s = _CODE_FENCE_RE.sub(" ", s)
    if "```" in s:
        s = _UNCLOSED_FENCE_RE.sub(" ", s)
    cleaned_lines = []
    for raw_ln in s.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        # Skip raw traceback / hex dump / huge single-token log lines
        if len(ln) > 320 and " " not in ln[:120]:
            continue
        cleaned_lines.append(ln)
    merged = " ".join(cleaned_lines)
    merged = re.sub(r"\s+", " ", merged).strip()
    return redact_secrets(merged)


def _sanitize_checkpoint_line(line):
    s = _ascii_clean(line).strip()
    if not s:
        return ""
    if _SECRET_LINE_RE.search(s) or _DB_CONN_URI_RE.search(s):
        return "[redacted sensitive line]"
    # Filter any sensitive filename token on the line (including key=path or path:line)
    for tok in re.split(r"[\s,;()\[\]=:'\"`]+", s):
        if tok and _is_sensitive_rel(tok):
            return ""
    return s


def _parse_iso_ts(val):
    if isinstance(val, (int, float)):
        fv = float(val)
        return (fv / 1000.0) if fv > 1e12 else fv
    if not val or not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Normalize RFC3339 fractional seconds (1..9 digits) to 6 digits for Python 3.8-3.10 compatibility
    s = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], s, count=1)
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _unquote_json_str(val):
    if not isinstance(val, str):
        return val
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            return s[1:-1]
    return s


def _parse_maybe_json_dict(val):
    if isinstance(val, dict):
        return val
    if not isinstance(val, str):
        return {}
    s = val.strip()
    if not s:
        return {}
    try:
        parsed = json.loads(s)
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    # Truncated JSON fallback: recover op / pattern / ranges / paths if visible
    out = {}
    m_op = re.search(r'"op"\s*:\s*"([^"]+)"', s)
    if m_op:
        out["op"] = m_op.group(1)
    m_act = re.search(r'"action"\s*:\s*"([^"]+)"', s)
    if m_act:
        out["action"] = m_act.group(1)
    for list_key in ("patterns", "ranges", "slices", "paths"):
        m_list = re.search(r'"%s"\s*:\s*\[([^\]]*)' % list_key, s)
        if m_list:
            items = re.findall(r'"([^"]+)"', m_list.group(1))
            if items:
                out[list_key] = items
    return out


def unwrap_tool_call(raw_name, raw_args):
    """Normalize Eager (`mcp_code-mode_*`) and Lazy (`call_mcp_tool`) calls to canonical `(name, args_dict)`."""
    name = str(raw_name or "").strip()
    args = _parse_maybe_json_dict(raw_args)

    if name == "call_mcp_tool":
        srv = str(
            _unquote_json_str(args.get("ServerName") or args.get("server_name") or args.get("server") or "")
        ).strip().lower()
        tname = str(
            _unquote_json_str(args.get("ToolName") or args.get("tool_name") or args.get("tool") or "")
        ).strip()
        inner_raw = args.get("Arguments") if "Arguments" in args else args.get("arguments")
        inner_args = _parse_maybe_json_dict(inner_raw)
        if srv in ("code-mode", "codemode", "codemodeagy", "memir-mcp", "memir"):
            if tname in ("cm_read", "py_exec", "py_reset"):
                return tname, inner_args
        if tname:
            return tname, inner_args
        return name, args

    low = name.lower()
    if low.startswith("mcp_code-mode_"):
        return name[len("mcp_code-mode_") :], args
    if low.startswith("mcp_codemode_"):
        return name[len("mcp_codemode_") :], args
    return name, args


def _is_gui_browser_tool(raw_name, raw_args):
    """Identify multi-step GUI/browser automation tools across both Eager and Lazy (`call_mcp_tool`) calls."""
    name = str(raw_name or "").strip()
    if not name:
        return False
    low = name.lower()
    if any(k in low for k in _STATIC_DOC_TOOL_KEYWORDS):
        return False

    if low == "call_mcp_tool":
        args = _parse_maybe_json_dict(raw_args)
        srv = str(
            _unquote_json_str(args.get("ServerName") or args.get("server_name") or args.get("server") or "")
        ).strip().lower()
        tname = str(
            _unquote_json_str(args.get("ToolName") or args.get("tool_name") or args.get("tool") or "")
        ).strip().lower()
        if any(k in tname for k in _STATIC_DOC_TOOL_KEYWORDS) or any(k in srv for k in ("context7", "code-mode", "memir")):
            return False
        if srv == "cua" or srv == "computer" or any(k in srv for k in _GUI_SERVER_KEYWORDS):
            return True
        if tname == "computer" or tname.startswith(_GUI_TOOL_PREFIXES):
            return True
        return False

    if low == "computer" or low.startswith(_GUI_TOOL_PREFIXES):
        return True
    if low.startswith("mcp_"):
        rest = low[4:]
        if any(rest.startswith(k + "_") or rest == k for k in _GUI_SERVER_KEYWORDS):
            return True
    return False


def _extract_tokens(obj):
    """Compute (input_tokens, cache_read_tokens, cache_creation_tokens, output_tokens, effective_context) or None."""
    if not isinstance(obj, dict):
        return None
    in_tok = obj.get("input_tokens")
    if in_tok is None:
        in_tok = obj.get("prompt_tokens", obj.get("promptTokenCount"))
    cache_read = obj.get("cache_read_tokens")
    if cache_read is None:
        cache_read = obj.get(
            "cache_read_input_tokens",
            obj.get("cached_content_token_count", obj.get("cachedContentTokenCount")),
        )
    cache_create = obj.get("cache_creation_tokens")
    if cache_create is None:
        cache_create = obj.get("cache_creation_input_tokens", 0)
    out_tok = obj.get("output_tokens")
    if out_tok is None:
        out_tok = obj.get("completion_tokens", obj.get("candidatesTokenCount", 0))

    if in_tok is None and cache_read is None:
        # Check nested `usage` dict or Claude Code `message.usage` if present
        usage = obj.get("usage")
        if isinstance(usage, dict):
            return _extract_tokens(usage)
        msg = obj.get("message")
        if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
            return _extract_tokens(msg["usage"])
        return None
    try:
        in_i = max(0, int(in_tok or 0))
        cr_i = max(0, int(cache_read or 0))
        cc_i = max(0, int(cache_create or 0))
        out_i = max(0, int(out_tok or 0))
    except (TypeError, ValueError):
        return None
    eff = in_i + cr_i + cc_i
    return in_i, cr_i, cc_i, out_i, eff


def _extract_tool_calls(obj):
    raw_tcs = obj.get("tool_calls") or obj.get("toolCalls")
    out = []
    if isinstance(raw_tcs, list):
        for item in raw_tcs:
            if not isinstance(item, dict):
                continue
            rname = item.get("name") or item.get("tool_name") or item.get("toolName") or ""
            rargs = item.get("args") if "args" in item else item.get("arguments")
            cname, cargs = unwrap_tool_call(rname, rargs)
            if cname:
                out.append({"name": cname, "raw_name": str(rname), "args": cargs})
        return out

    # Support Claude Code content blocks `[{"type": "tool_use", "name": ..., "input": ...}]`
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "tool_use":
                rname = blk.get("name") or ""
                rargs = blk.get("input") if "input" in blk else blk.get("args")
                cname, cargs = unwrap_tool_call(rname, rargs)
                if cname:
                    out.append({"name": cname, "raw_name": str(rname), "args": cargs})
    return out


def _extract_text_blocks(val):
    """Extract plain text from string or Claude/Antigravity content block list (ignoring tool_use/tool_result)."""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        parts = []
        for item in val:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item.strip())
            elif isinstance(item, dict):
                btype = str(item.get("type") or "").lower()
                if btype in ("tool_use", "tool_result", "thinking", "redacted_thinking", "image"):
                    continue
                if btype in ("text", "input_text", "output_text", ""):
                    txt = item.get("text") if isinstance(item.get("text"), str) else item.get("content")
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt.strip())
        return "\n".join(parts).strip()
    return ""


def _extract_role_and_text(obj, stype):
    """Fast extraction of `(role, text)` -> role in ('user', 'assistant', '') without parsing heavy tool outputs."""
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else None
    role = str((msg.get("role") if msg else None) or obj.get("role") or "").strip().lower()
    source = str(obj.get("source") or "").strip().upper()

    if not role:
        if stype in ("USER", "USER_INPUT", "USER_MESSAGE", "HUMAN") or source == "USER":
            role = "user"
        elif stype in ("ASSISTANT", "PLANNER_RESPONSE", "MODEL_RESPONSE", "ASSISTANT_RESPONSE") or source == "MODEL":
            role = "assistant"

    if role not in ("user", "assistant"):
        return "", ""
    if any(k in stype for k in ("TOOL_RESULT", "TOOL_OUTPUT", "TOOL_CALL", "SYSTEM", "COMPACT", "CONTEXT_SUMMARY")):
        return "", ""

    raw_val = None
    if msg is not None and "content" in msg:
        raw_val = msg.get("content")
    else:
        for k in ("content", "text", "response", "prompt", "userInput"):
            if k in obj and obj.get(k):
                raw_val = obj.get(k)
                break
    txt = _extract_text_blocks(raw_val)
    if not txt:
        return "", ""
    if role == "user":
        if "<CONTEXT_SUMMARY>" in txt[:400]:
            return "", ""
        m_req = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", txt, re.DOTALL)
        if m_req:
            txt = m_req.group(1).strip()
        else:
            txt = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", txt, flags=re.DOTALL).strip()
        if not txt or txt.lower() in ("/compact", "/clear"):
            return "", ""
    return role, txt


def _extract_raw_files_from_steps(steps):
    """Collect up to 14 recently accessed file path candidates from tool calls in `steps`."""
    seen = []
    scalar_keys = ("Path", "TargetFile", "AbsolutePath", "file", "path", "file_path", "filePath")
    list_keys = ("paths", "ranges", "slices", "files")
    for st in reversed(steps[-25:]):
        for tc in reversed(st.get("tool_calls") or []):
            args = tc.get("args")
            if not isinstance(args, dict):
                continue
            cands = []
            for sk in scalar_keys:
                v = args.get(sk)
                if isinstance(v, str) and v.strip():
                    cands.append(v.strip())
            for lk in list_keys:
                lv = args.get(lk)
                if isinstance(lv, list):
                    for item in lv[:8]:
                        if isinstance(item, str) and item.strip():
                            cands.append(item.strip())
                        elif isinstance(item, dict) and isinstance(item.get("path"), str):
                            cands.append(item["path"].strip())
            for raw_p in cands:
                p = raw_p.strip()
                if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'"):
                    p = p[1:-1].strip()
                clean_p = re.sub(r":(?:\d+(?:[-:,]\d+)*|[A-Za-z_][A-Za-z0-9_.]*)$", "", p).strip()
                if len(clean_p) == 1 and len(p) >= 3 and p[1] == ":":
                    clean_p = p
                if clean_p and clean_p not in seen:
                    seen.append(clean_p)
                    if len(seen) >= 14:
                        return seen
    return seen


_HOG_RAW_READ_TOOLS = {"read_file", "view_file", "read", "cat"}
_HOG_SHELL_TOOLS = {"run_command", "run_shell_command", "execute_bash", "bash", "shell"}


def _sanitize_hog_display_path(raw_path, ws_dir=None):
    """Normalize a file path for 0-token UI cards (workspace-relative or `~/...`, secret-scrubbed)."""
    if not raw_path:
        return ""
    p = str(raw_path).strip().strip("\"'`")
    clean_p = re.sub(r":(?:\d+(?:[-:,]\d+)*|[A-Za-z_][A-Za-z0-9_.]*)$", "", p).strip()
    if len(clean_p) == 1 and len(p) >= 3 and p[1] == ":":
        clean_p = p
    p = clean_p
    if not p or "*" in p or "?" in p:
        return ""

    rel = p.replace("\\", "/")
    if ws_dir and os.path.isdir(ws_dir):
        try:
            real_ws = os.path.realpath(ws_dir)
            cand_abs = p if os.path.isabs(p) else os.path.join(real_ws, p)
            real_p = os.path.realpath(cand_abs)
            if os.path.commonpath([real_ws, real_p]) == real_ws:
                if real_p == real_ws or os.path.isdir(real_p):
                    return ""
                rel = os.path.relpath(real_p, real_ws).replace("\\", "/")
            elif os.path.isabs(p):
                home = os.path.realpath(os.path.expanduser("~"))
                if os.path.commonpath([home, real_p]) == home:
                    rel = "~/" + os.path.relpath(real_p, home).replace("\\", "/")
                else:
                    rel = os.path.basename(real_p)
        except (OSError, ValueError):
            if os.path.isabs(p):
                rel = os.path.basename(p)
    elif os.path.isabs(p):
        try:
            home = os.path.realpath(os.path.expanduser("~"))
            real_p = os.path.realpath(p)
            if os.path.commonpath([home, real_p]) == home:
                rel = "~/" + os.path.relpath(real_p, home).replace("\\", "/")
            else:
                rel = os.path.basename(real_p)
        except (OSError, ValueError):
            rel = os.path.basename(p)

    if _is_sensitive_rel(rel) or _SECRET_LINE_RE.search(rel):
        return "[REDACTED_SECRET_FILE]"
    return redact_secrets(rel)


def _extract_hog_files_from_tc(tname, args, ws_dir=None):
    """Extract deduplicated, sanitized file targets from a parsed tool call."""
    if not isinstance(args, dict):
        return []
    low = str(tname or "").strip().lower()
    if not low or low in _HOG_SHELL_TOOLS or low in _META_TOOLS:
        return []

    raw_cands = []
    for sk in ("Path", "TargetFile", "AbsolutePath", "file", "path", "file_path", "filePath", "notebook_path"):
        v = args.get(sk)
        if isinstance(v, str) and v.strip():
            raw_cands.append(v.strip())
    for lk in ("paths", "ranges", "slices", "files"):
        lv = args.get(lk)
        if isinstance(lv, list):
            for item in lv[:16]:
                if isinstance(item, str) and item.strip():
                    raw_cands.append(item.strip())
                elif isinstance(item, dict) and isinstance(item.get("path"), str):
                    raw_cands.append(item["path"].strip())
    edits = args.get("edits")
    if isinstance(edits, list):
        for ed in edits[:16]:
            if isinstance(ed, dict) and isinstance(ed.get("path"), str):
                raw_cands.append(ed["path"].strip())
    if low == "py_exec" and isinstance(args.get("code"), str):
        code_txt = args["code"][:4096]
        for m in re.finditer(r'["\']path["\']\s*:\s*["\']([^"\'\n]{1,180})["\']', code_txt):
            raw_cands.append(m.group(1))

    out = []
    seen = set()
    for rc in raw_cands:
        disp = _sanitize_hog_display_path(rc, ws_dir=ws_dir)
        if disp and disp not in seen:
            seen.add(disp)
            out.append(disp)
    return out


def summarize_recent_file_hogs(steps, ws_dir=None, top_n=3):
    """O(1) in-memory context-hog attribution across parsed tail `steps` (0 disk reads, 0 writes)."""
    if not steps:
        return {"top_files": [], "latest_spike": None}

    file_stats = {}
    for idx, st_rec in enumerate(steps):
        tcs = st_rec.get("tool_calls") or []
        if not tcs:
            continue
        pos_delta = 0
        if idx + 1 < len(steps):
            nxt_eff = int(steps[idx + 1].get("effective_context") or 0)
            cur_eff = int(st_rec.get("effective_context") or 0)
            if nxt_eff > cur_eff:
                pos_delta = nxt_eff - cur_eff

        tc_records = []
        write_tok_sum = 0
        for tc in tcs:
            tname = str(tc.get("name") or "").strip()
            low = tname.lower()
            if not tname or low in _META_TOOLS:
                continue
            args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
            files = _extract_hog_files_from_tc(tname, args, ws_dir=ws_dir)
            try:
                arg_b = len(json.dumps(args, ensure_ascii=False).encode("utf-8", errors="replace"))
            except (TypeError, ValueError):
                arg_b = 64
            is_write_edit = low in _WRITE_TOOL_NAMES or low in ("edit", "multiedit", "write", "notebookedit")
            if is_write_edit:
                wtok = max(1, int(round(float(arg_b) / 3.8))) if arg_b > 0 else 0
                write_tok_sum += wtok
                tc_records.append((tname, low, files, 0, True, wtok))
                continue
            if low in _HOG_RAW_READ_TOOLS:
                base_w = 2400
            elif low == "cm_read":
                base_w = 800
            elif low in _SINGLE_READ_TOOLS:
                base_w = 1200
            else:
                base_w = 400
            tc_records.append((tname, low, files, max(64, base_w + arg_b), False, 0))

        if not tc_records:
            continue
        total_w = max(1, sum(r[3] for r in tc_records))
        rem_delta = max(0, pos_delta - write_tok_sum)
        for tname, low, files, w, is_write_edit, wtok in tc_records:
            if not files:
                continue
            if is_write_edit:
                tc_tok = wtok
            else:
                tc_tok = int(round(rem_delta * (float(w) / float(total_w)))) if rem_delta > 0 else 0
            per_file_tok = max(1, tc_tok // len(files)) if tc_tok > 0 else 0
            is_raw = low in _HOG_RAW_READ_TOOLS
            is_cm = low == "cm_read"
            is_ed = is_write_edit or low == "py_exec"
            for fp in files:
                fs = file_stats.setdefault(
                    fp,
                    {
                        "path": fp,
                        "touches": 0,
                        "raw_reads": 0,
                        "cm_reads": 0,
                        "edits": 0,
                        "attributed_tokens": 0,
                    },
                )
                fs["touches"] += 1
                if is_raw:
                    fs["raw_reads"] += 1
                elif is_cm:
                    fs["cm_reads"] += 1
                elif is_ed:
                    fs["edits"] += 1
                fs["attributed_tokens"] += per_file_tok

    latest_spike = None
    if len(steps) >= 2:
        prev_st = steps[-2]
        last_st = steps[-1]
        last_eff = int(last_st.get("effective_context") or 0)
        spike_delta = last_eff - int(prev_st.get("effective_context") or 0)
        if last_eff >= HOG_SPIKE_MIN_CTX and spike_delta >= HOG_SPIKE_DELTA_TOKENS:
            spike_files = []
            for tc in prev_st.get("tool_calls") or []:
                for fp in _extract_hog_files_from_tc(tc.get("name"), tc.get("args"), ws_dir=ws_dir):
                    if fp not in spike_files:
                        spike_files.append(fp)
            if spike_files:
                latest_spike = {"delta_tokens": spike_delta, "files": spike_files[: max(1, int(top_n))]}

    ranked = sorted(
        file_stats.values(),
        key=lambda r: (-r["attributed_tokens"], -r["raw_reads"], -r["touches"], r["path"]),
    )
    return {"top_files": ranked[: max(1, int(top_n))], "latest_spike": latest_spike}


def _format_hog_badge(h):
    tok = int(h.get("attributed_tokens") or 0)
    raw_r = int(h.get("raw_reads") or 0)
    path = h.get("path") or "?"
    if tok >= 500 and raw_r >= 2:
        return "`%s` (~%s tok, %dx `read_file`)" % (path, _fmt_k(tok), raw_r)
    if tok >= 500 and raw_r == 1:
        return "`%s` (~%s tok, `read_file`)" % (path, _fmt_k(tok))
    if tok >= 500:
        return "`%s` (~%s tok)" % (path, _fmt_k(tok))
    if raw_r >= 2:
        return "`%s` (%dx `read_file`)" % (path, raw_r)
    return "`%s` (%dx)" % (path, max(1, int(h.get("touches") or 1)))


def _extract_model(obj):
    """Model id of a PLANNER_RESPONSE (Antigravity top-level `model`) or Claude Code `message.model`."""
    val = obj.get("model")
    if not isinstance(val, str) or not val.strip():
        msg = obj.get("message")
        val = msg.get("model") if isinstance(msg, dict) else None
    if isinstance(val, str) and val.strip():
        return val.strip()[:120]
    return ""


def _resolve_raw_read_targets(tc, ws_dir=None):
    """Extract `(display_path, disk_path)` pairs for raw single-file read calls (`read_file`/`view_file`/`read`/`cat`)."""
    if not isinstance(tc, dict):
        return []
    low = str(tc.get("name") or "").strip().lower()
    if low not in _HOG_RAW_READ_TOOLS:
        return []
    args = tc.get("args")
    if not isinstance(args, dict):
        return []

    real_ws = None
    if ws_dir and os.path.isdir(ws_dir):
        try:
            real_ws = os.path.realpath(ws_dir)
        except OSError:
            real_ws = None

    out = []
    seen = set()
    for sk in ("Path", "TargetFile", "AbsolutePath", "file", "path", "file_path", "filePath"):
        v = args.get(sk)
        if not isinstance(v, str) or not v.strip():
            continue
        p = v.strip().strip("\"'`")
        clean_p = re.sub(r":(?:\d+(?:[-:,]\d+)*|[A-Za-z_][A-Za-z0-9_.]*)$", "", p).strip()
        if len(clean_p) == 1 and len(p) >= 3 and p[1] == ":":
            clean_p = p
        if not clean_p or "*" in clean_p or "?" in clean_p:
            continue
        disp = _sanitize_hog_display_path(clean_p, ws_dir=ws_dir)
        if not disp or disp == "[REDACTED_SECRET_FILE]" or disp in seen:
            continue
        disk_path = ""
        try:
            if os.path.isabs(clean_p):
                if not _is_sensitive_rel(clean_p):
                    disk_path = os.path.realpath(clean_p)
            elif real_ws:
                cand = os.path.realpath(os.path.join(real_ws, clean_p))
                if os.path.commonpath([real_ws, cand]) == real_ws and not _is_sensitive_rel(clean_p):
                    disk_path = cand
        except (OSError, ValueError):
            disk_path = ""
        seen.add(disp)
        out.append((disp, disk_path))
    return out


def _file_exceeds_lines(path, line_limit=REREAD_LARGE_FILE_MIN_LINES, max_probe_bytes=REREAD_PROBE_MAX_BYTES):
    """Bounded check whether `path` exceeds `line_limit` lines; stops immediately once exceeded."""
    try:
        if not path or not os.path.isfile(path):
            return False
        if os.path.getsize(path) <= line_limit:
            return False
        nl_count = 0
        rem = int(max_probe_bytes)
        last_byte = b""
        eof_reached = False
        with open(path, "rb") as fh:
            chunk = fh.read(min(4096, rem))
            if not chunk or b"\x00" in chunk:
                return False
            nl_count += chunk.count(b"\n")
            if nl_count > line_limit:
                return True
            last_byte = chunk[-1:]
            rem -= len(chunk)
            if len(chunk) < 4096:
                eof_reached = True
            while not eof_reached and rem > 0:
                want = min(32768, rem)
                chunk = fh.read(want)
                if not chunk:
                    eof_reached = True
                    break
                nl_count += chunk.count(b"\n")
                if nl_count > line_limit:
                    return True
                last_byte = chunk[-1:]
                rem -= len(chunk)
                if len(chunk) < want:
                    eof_reached = True
        if eof_reached:
            total_lines = nl_count + (0 if last_byte == b"\n" else 1)
            return total_lines > line_limit
        return False
    except OSError:
        return False


def _evaluate_large_file_reread_alerts(st, steps, ws_dir=None):
    """Emit a 0-token card once per >800-line file per session when raw `read_file` hits 3+ times."""
    counts = st.get("raw_read_counts")
    counts = dict(counts) if isinstance(counts, dict) else {}
    counted_step = int(st.get("raw_read_counted_step", -1))
    warned = [str(x) for x in (st.get("reread_warned_files") or []) if isinstance(x, str)]
    warned_set = set(warned)
    small_cache = st.get("reread_small_sizes")
    small_cache = dict(small_cache) if isinstance(small_cache, dict) else {}

    max_si = counted_step
    newly_hit = {}
    for s in steps:
        try:
            si = int(s.get("step_index", -1))
        except (TypeError, ValueError):
            si = -1
        if si <= counted_step:
            continue
        if si > max_si:
            max_si = si
        for tc in s.get("tool_calls") or []:
            for disp, disk_path in _resolve_raw_read_targets(tc, ws_dir=ws_dir):
                cnt = int(counts.get(disp) or 0) + 1
                counts[disp] = cnt
                if cnt >= REREAD_LARGE_FILE_MIN_COUNT and disp not in warned_set:
                    newly_hit[disp] = disk_path

    reread_alerts = []
    for disp, disk_path in newly_hit.items():
        if disp in warned_set or not disk_path:
            continue
        try:
            cur_sz = os.path.getsize(disk_path)
        except OSError:
            continue
        if small_cache.get(disp) == cur_sz:
            continue
        if _file_exceeds_lines(disk_path, line_limit=REREAD_LARGE_FILE_MIN_LINES):
            warned.append(disp)
            warned_set.add(disp)
            small_cache.pop(disp, None)
            reread_alerts.append(
                "**Repeated Large-File Read (`%s`, `%dx` raw `read_file`, `>800L`):** "
                "Use `cm_read(op=\"slices\", ranges=[\"%s:start-end\"], max_chars=9000)` or `cm_read(op=\"outline\", paths=[\"%s\"])` "
                "instead of re-reading the file (identical `cm_read` calls also dedup automatically)."
                % (disp, int(counts.get(disp) or REREAD_LARGE_FILE_MIN_COUNT), disp, disp)
            )
        else:
            small_cache[disp] = cur_sz

    if len(counts) > 64:
        top_keys = sorted(counts.keys(), key=lambda k: (-int(counts.get(k) or 0), k))[:64]
        counts = {k: counts[k] for k in top_keys}
    if len(warned) > 64:
        warned = warned[-64:]
    if len(small_cache) > 64:
        for old_k in list(small_cache.keys())[:-64]:
            small_cache.pop(old_k, None)

    st["raw_read_counts"] = counts
    st["raw_read_counted_step"] = max_si
    st["reread_warned_files"] = warned
    st["reread_small_sizes"] = small_cache
    return reread_alerts


def _fmt_bytes_short(num_bytes):
    n = float(max(0, int(num_bytes or 0)))
    if n >= 1_048_576:
        return "%.1f MB" % (n / 1_048_576.0)
    if n >= 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%d B" % int(n)


def read_transcript_tail(transcript_path, max_bytes=TAIL_READ_BYTES):
    """O(1) tail-read of `transcript.jsonl` (safe UTF-8 & CRLF, <20ms even on 10MB+ files)."""
    empty = {
        "steps": [],
        "current_turn": 0,
        "compact_marker_after_last": False,
        "user_prompts": [],
        "prev_assistant_text": "",
        "last_assistant_text": "",
        "recent_files": [],
        "file_size": 0,
    }
    if not transcript_path or not isinstance(transcript_path, str) or not os.path.isfile(transcript_path):
        return empty
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            truncated_head = size > max_bytes
            if truncated_head:
                fh.seek(size - max_bytes)
            else:
                fh.seek(0)
            raw = fh.read()
    except OSError:
        return empty

    if truncated_head:
        nl = raw.find(b"\n")
        if nl != -1:
            raw = raw[nl + 1 :]
        else:
            res_empty = dict(empty)
            res_empty["file_size"] = size
            return res_empty

    text = raw.decode("utf-8", errors="replace")
    steps = []
    user_prompts = []
    assistant_texts = []
    last_assistant_text = ""
    compact_marker_after_last = False
    user_turns = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            # Salvage token counts & tool_calls if a long line was truncated at the end
            if '"input_tokens"' in line or '"cache_read_tokens"' in line or '"cache_read_input_tokens"' in line:
                m_in = re.search(r'"input_tokens"\s*:\s*(\d+)', line)
                m_cr = re.search(r'"cache_read_(?:input_)?tokens"\s*:\s*(\d+)', line)
                m_cc = re.search(r'"cache_creation_(?:input_)?tokens"\s*:\s*(\d+)', line)
                m_out = re.search(r'"output_tokens"\s*:\s*(\d+)', line)
                m_si = re.search(r'"step_index"\s*:\s*(\d+)', line)
                m_model = re.search(r'"model"\s*:\s*"([^"]{1,120})"', line)
                m_ts = re.search(r'"(?:created_at|timestamp)"\s*:\s*"([^"]+)"', line)
                if m_in or m_cr:
                    in_i = int(m_in.group(1)) if m_in else 0
                    cr_i = int(m_cr.group(1)) if m_cr else 0
                    cc_i = int(m_cc.group(1)) if m_cc else 0
                    out_i = int(m_out.group(1)) if m_out else 0
                    tcs = []
                    for m_tc in re.finditer(r'"tool_calls"\s*:\s*\[\s*\{\s*"name"\s*:\s*"([^"]+)"', line):
                        rname = m_tc.group(1)
                        cname, cargs = unwrap_tool_call(rname, line[m_tc.start() :])
                        tcs.append({"name": cname, "raw_name": rname, "args": cargs})
                    steps.append(
                        {
                            "step_index": int(m_si.group(1)) if m_si else len(steps),
                            "created_at_ts": _parse_iso_ts(m_ts.group(1)) if m_ts else None,
                            "input_tokens": in_i,
                            "cache_read_tokens": cr_i,
                            "cache_creation_tokens": cc_i,
                            "output_tokens": out_i,
                            "effective_context": in_i + cr_i + cc_i,
                            "tool_calls": tcs,
                            "model": m_model.group(1) if m_model else "",
                            "turn": user_turns,
                        }
                    )
                    compact_marker_after_last = False
            continue
        if not isinstance(obj, dict):
            continue
        stype = str(obj.get("type") or "").upper()
        if stype != "GENERIC":
            role, rtxt = _extract_role_and_text(obj, stype)
            if role == "user":
                user_turns += 1
                if not user_prompts or user_prompts[-1] != rtxt:
                    user_prompts.append(rtxt)
                    if len(user_prompts) > 8:
                        user_prompts = user_prompts[-5:]
            elif role == "assistant":
                last_assistant_text = rtxt
                if not assistant_texts or assistant_texts[-1] != rtxt:
                    assistant_texts.append(rtxt)
                    if len(assistant_texts) > 4:
                        assistant_texts = assistant_texts[-2:]

        toks = _extract_tokens(obj)
        if toks is not None:
            in_i, cr_i, cc_i, out_i, eff = toks
            si = obj.get("step_index")
            try:
                si_int = int(si) if si is not None else len(steps)
            except (TypeError, ValueError):
                si_int = len(steps)
            steps.append(
                {
                    "step_index": si_int,
                    "created_at_ts": _parse_iso_ts(obj.get("created_at") or obj.get("timestamp")),
                    "input_tokens": in_i,
                    "cache_read_tokens": cr_i,
                    "cache_creation_tokens": cc_i,
                    "output_tokens": out_i,
                    "effective_context": eff,
                    "tool_calls": _extract_tool_calls(obj),
                    "model": _extract_model(obj),
                    "turn": user_turns,
                }
            )
            compact_marker_after_last = False
        else:
            content = obj.get("content")
            if (
                any(k in stype for k in ("COMPACT", "CONTEXT_SUMMARY"))
                or (isinstance(content, str) and "<CONTEXT_SUMMARY>" in content[:400])
            ):
                compact_marker_after_last = True

    return {
        "steps": steps,
        "current_turn": user_turns,
        "compact_marker_after_last": compact_marker_after_last,
        "user_prompts": user_prompts[-5:],
        "prev_assistant_text": assistant_texts[-2] if len(assistant_texts) >= 2 else "",
        "last_assistant_text": last_assistant_text,
        "recent_files": _extract_raw_files_from_steps(steps),
        "file_size": size,
    }


def _plugin_dir():
    return os.path.join(os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode")


def _load_plugin_prefs():
    prefs_path = os.path.join(_plugin_dir(), ".codemode_prefs.json")
    try:
        with open(prefs_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _is_readonly_mode(explicit_readonly=False):
    if explicit_readonly:
        return True
    env_mode = (os.environ.get("CODEMODE_MODE") or "").strip().lower()
    if env_mode == "readonly" or (os.environ.get("CODEMODE_READONLY") or "").strip() == "1":
        return True
    data = _load_plugin_prefs()
    if str(data.get("serverMode") or "").strip().lower() == "readonly":
        return True
    return False


def _get_cold_breaker_tokens():
    if _CLI_OVERRIDES.get("no_cold_breaker"):
        return 0
    raw = (os.environ.get("CODEMODE_COLD_BREAKER_TOKENS") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    prefs = _load_plugin_prefs()
    if prefs.get("coldBreaker") is False:
        return 0
    return COLD_BREAKER_DEFAULT_TOKENS


def _model_family(model):
    """Return 'claude', 'gemini', or '' (unknown) for a transcript/payload model id or display name."""
    m = str(model or "").strip().lower()
    if not m:
        return ""
    if "claude" in m or m.startswith(("opus", "sonnet", "haiku")):
        return "claude"
    if "gemini" in m:
        return "gemini"
    return ""


def _norm_model(model):
    return re.sub(r"[^a-z0-9]", "", str(model or "").lower())


def _last_model(steps):
    for s in reversed(steps or []):
        m = s.get("model") if isinstance(s, dict) else None
        if m:
            return str(m)
    return ""


def _explicit_cache_ttl_sec():
    """Explicit TTL override (`--cache-ttl` > `CODEMODE_CACHE_TTL_SECONDS` > prefs `cacheTtlSeconds`) or None."""
    if _CLI_OVERRIDES.get("cache_ttl") is not None:
        return max(1.0, float(_CLI_OVERRIDES["cache_ttl"]))
    raw = (os.environ.get("CODEMODE_CACHE_TTL_SECONDS") or "").strip()
    if raw:
        try:
            return max(1.0, float(raw))
        except ValueError:
            pass
    prefs = _load_plugin_prefs()
    saved_ttl = prefs.get("cacheTtlSeconds")
    if isinstance(saved_ttl, (int, float)) and not isinstance(saved_ttl, bool) and saved_ttl > 0:
        return float(saved_ttl)
    return None


def _get_cache_ttl_sec(model=None, default_family=""):
    """Model-aware cache TTL: explicit override, else Claude 3600s, else Gemini/unknown 1800s."""
    explicit = _explicit_cache_ttl_sec()
    if explicit is not None:
        return explicit
    fam = _model_family(model) or default_family
    return CACHE_TTL_CLAUDE_SEC if fam == "claude" else CACHE_TTL_GEMINI_SEC


def _is_hard_cold_breaker_enabled(model=None, default_family=""):
    """Hard-terminate only when TTL is deterministic (Claude 1h or explicit --cache-ttl) or user opted in."""
    if _explicit_cache_ttl_sec() is not None:
        return True
    fam = _model_family(model) or default_family
    if fam == "claude":
        return True
    if _CLI_OVERRIDES.get("hard_cold_breaker"):
        return True
    raw = (os.environ.get("CODEMODE_HARD_COLD_BREAKER") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return bool(_load_plugin_prefs().get("hardColdBreaker") is True)


_EXEMPT_SLASH_RE = re.compile(r"^\s*/([a-zA-Z][a-zA-Z0-9_:-]*)(?:\s|$)")
_EXEMPT_SLASH_CMDS = {
    "compact",
    "clear",
    "reset",
    "new",
    "plan",
    "btw",
    "help",
    "doctor",
    "status",
    "cost",
    "context",
    "model",
    "config",
    "mcp",
    "swarm",
    "audit-task",
    "audit-epic",
}


def _is_exempt_slash_command(prompt_text):
    """True for explicit interactive slash commands (/compact, /clear, /plan, ...) without matching Unix file paths."""
    s = str(prompt_text or "").strip()
    if not s.startswith("/"):
        return False
    first_tok = s.split(None, 1)[0]
    if "/" in first_tok[1:]:
        return False
    m = _EXEMPT_SLASH_RE.match(s)
    if not m:
        return False
    cmd = m.group(1).lower()
    return cmd in _EXEMPT_SLASH_CMDS or cmd.startswith("codemode-")


def _extract_payload_model(payload):
    if not isinstance(payload, dict):
        return ""
    for mk in ("model", "modelName", "modelId"):
        val = payload.get(mk)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _fmt_dur(sec):
    sec = max(0, int(sec))
    if sec >= 3600 and sec % 3600 == 0:
        return "%dh" % (sec // 3600)
    m, s = divmod(sec, 60)
    if m and s:
        return "%dm%02ds" % (m, s)
    return ("%dm" % m) if m else ("%ds" % s)


def _is_config_write_call(tc):
    """True if a tool call writes Antigravity config/plugin/MCP files (next turn re-reads prompt uncached)."""
    if not isinstance(tc, dict):
        return False
    name = str(tc.get("name") or "").strip().lower()
    if name in _READ_ONLY_TOOL_NAMES:
        return False
    args = tc.get("args")
    if isinstance(args, str):
        blob = args
    else:
        try:
            blob = json.dumps(args, ensure_ascii=False)
        except (TypeError, ValueError):
            blob = str(args)
    if _INSTALLER_WRITE_RE.search(blob):
        return True
    if not _CONFIG_TARGET_RE.search(blob):
        return False
    if name in _WRITE_TOOL_NAMES:
        return True
    return bool(_SHELL_WRITE_RE.search(blob))


def _prev_turn_wrote_config(steps):
    """Scan tool calls of the most recent turn (steps sharing the last step's `turn` index)."""
    if not steps:
        return False
    turn = steps[-1].get("turn")
    for s in reversed(steps):
        if s.get("turn") != turn:
            break
        for tc in s.get("tool_calls") or []:
            if _is_config_write_call(tc):
                return True
    return False


def _turn_tool_steps(steps):
    """(tool_step_count, already_delegating) for the most recent turn (steps sharing the last `turn`)."""
    if not steps:
        return 0, False
    turn = steps[-1].get("turn")
    count = 0
    delegating = False
    for s in reversed(steps):
        if s.get("turn") != turn:
            break
        tcs = s.get("tool_calls") or []
        if tcs:
            count += 1
        for tc in tcs:
            if isinstance(tc, dict) and str(tc.get("name") or "").strip().lower() in _DELEGATE_TOOL_NAMES:
                delegating = True
    return count, delegating


def evaluate_delegate_hint(
    st,
    eff,
    last_step_idx,
    steps,
    last_cache_read,
    is_turn_start=False,
    current_turn=None,
    cache_cold_or_cliff=False,
    readonly=False,
):
    """0-token hint: active mid-turn warm tool loop (>=120K, >=8 steps) -> Warm /compact or warm subagent reuse."""
    if is_turn_start or cache_cold_or_cliff or eff < DELEGATE_HINT_MIN_CTX or last_cache_read <= 0:
        return ""
    if not steps:
        return ""
    if current_turn is not None and steps[-1].get("turn") != current_turn:
        return ""
    n_steps, delegating = _turn_tool_steps(steps)
    if delegating or n_steps < DELEGATE_HINT_MIN_TURN_STEPS:
        return ""
    band = "b%d" % (eff // DELEGATE_HINT_BAND)
    if st.get("delegate_hint_band") == band:
        return ""
    st["delegate_hint_band"] = band
    st["delegate_hint_step"] = last_step_idx
    warm_cmp_usd = max(0.02, (float(eff) / 1_000_000.0) * 0.35)
    if readonly:
        return (
            "**Delegate Long Work** (`%s` context, `%d` tool steps this turn): every step here re-reads `%s` of cache. "
            "To stay in this chat cheaply, run Warm `/compact` at the next stage boundary (~$%.2f) or reuse 1 "
            "persistent read-only subagent via `send_message` while `<110K` (do not kill `invoke_subagent` threads)."
            % (_fmt_k(eff), n_steps, _fmt_k(eff), warm_cmp_usd)
        )
    return (
        "**Delegate Long Work** (`%s` context, `%d` tool steps this turn): every step here re-reads `%s` of cache. "
        "To stay in this chat cheaply, run Warm `/compact` at the next stage boundary (~$%.2f, 5.5KB state auto-restores) "
        "or write `.memir/tasks/<task>.md` and reuse 1 persistent subagent via `send_message` while `<110K` "
        "(do not kill `invoke_subagent`; only `py_reset` worker sessions / remove `/swarm` daemons at final completion)."
        % (_fmt_k(eff), n_steps, _fmt_k(eff), warm_cmp_usd)
    )


def _get_handoff_ttl_hours():
    raw = (os.environ.get("CODEMODE_HANDOFF_TTL_HOURS") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return HANDOFF_TTL_DEFAULT_HOURS


def _get_gui_gate_tokens():
    raw = (os.environ.get("CODEMODE_GUI_GATE_TOKENS") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return GUI_GATE_DEFAULT_TOKENS


def _is_ttl_toast_enabled():
    if _CLI_OVERRIDES.get("no_toast"):
        return False
    raw = (os.environ.get("CODEMODE_TTL_TOAST") or "").strip().lower()
    if raw == "0" or raw == "false":
        return False
    if raw == "force":
        return True
    if (
        (os.environ.get("CODEMODE_TEST_MODE") or "").strip() == "1"
        or os.environ.get("PYTEST_CURRENT_TEST")
        or (os.environ.get("CI") or "").strip().lower() in ("1", "true", "yes")
    ):
        return False
    # Prevent spawning background watcher timers when imported inside in-process unittest suites
    if not raw and "unittest" in sys.modules:
        return False
    if not raw:
        prefs = _load_plugin_prefs()
        if prefs.get("ttlToast") is False:
            return False
    return True


def _is_always_hud_enabled():
    """True when persistent 0-token per-turn `[MemIR HUD]` bar is enabled (`--hud` / `CODEMODE_ALWAYS_HUD=1` / prefs)."""
    if _CLI_OVERRIDES.get("always_hud") is not None:
        return bool(_CLI_OVERRIDES["always_hud"])
    raw = (os.environ.get("CODEMODE_ALWAYS_HUD") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    prefs = _load_plugin_prefs()
    return bool(prefs.get("alwaysHud") is True)


def _build_always_on_hud_line(steps, eff, idle_sec, ttl_sec, last_model, top_hogs):
    """Build compact 1-line 0-token telemetry bar (`systemMessage: ''`) for Antigravity chat UI."""
    sum_in = 0
    sum_cr = 0
    sum_cc = 0
    for s in steps:
        sum_in += int(s.get("input_tokens") or 0)
        sum_cr += int(s.get("cache_read_tokens") or 0)
        sum_cc += int(s.get("cache_creation_tokens") or 0)
    denom = sum_in + sum_cr + sum_cc
    hit_pct = int(round(100.0 * float(sum_cr) / float(denom))) if denom > 0 else 0
    pct_160 = int(round(100.0 * float(eff) / 160_000.0))
    fam = _model_family(last_model)
    if idle_sec >= ttl_sec:
        ttl_tag = "`COLD` (expired %s ago)" % _fmt_dur(idle_sec - ttl_sec)
    elif fam != "claude" and idle_sec >= COLD_SOFT_WARN_SEC and ttl_sec > COLD_SOFT_WARN_SEC:
        ttl_tag = "`SOFT-COLD` (%s left)" % _fmt_dur(ttl_sec - idle_sec)
    else:
        ttl_tag = "`WARM` (%d%% hit, %s TTL)" % (hit_pct, _fmt_dur(max(0.0, ttl_sec - idle_sec)))
    hog_part = ""
    if top_hogs:
        hog_part = " · Top: " + ", ".join(_format_hog_badge(h) for h in top_hogs[:2])
    return "**[MemIR HUD]** `%s` / 160K (`%d%%`) · Cache %s%s" % (_fmt_k(eff), pct_160, ttl_tag, hog_part)


def _resolve_state_dir(payload):
    override = (os.environ.get("CODEMODE_GUARD_STATE_DIR") or "").strip()
    if override:
        return os.path.abspath(override)
    pdir = _plugin_dir()
    if os.path.isdir(pdir):
        return os.path.join(pdir, ".guard_state")
    return os.path.join(os.path.expanduser("~"), ".memir-mcp", "guard_state")


def _state_file_path(payload, transcript_path):
    sdir = _resolve_state_dir(payload)
    norm_tp = os.path.normcase(os.path.abspath(transcript_path or "unknown"))
    digest = hashlib.sha1(norm_tp.encode("utf-8", errors="replace")).hexdigest()[:16]
    return os.path.join(sdir, "cm_ctx_guard_%s.json" % digest)


def _atomic_write_text(path, content):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except OSError:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _save_state(path, state):
    try:
        _atomic_write_text(path, json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        pass


def _transcript_sid(tp):
    if not tp:
        return ""
    norm_tp = os.path.normcase(os.path.abspath(str(tp)))
    return hashlib.sha1(norm_tp.encode("utf-8", errors="replace")).hexdigest()[:8]


def prune_stale_guard_state(state_dir, now_ts=None, max_age_sec=GUARD_STATE_MAX_AGE_SEC, max_files=GUARD_STATE_MAX_FILES):
    """Best-effort <1ms GC for `.guard_state/` and orphan Windows `.tmp.*` lock files."""
    now = float(now_ts) if now_ts is not None else time.time()
    # 1. Sweep orphan `.last_workspace.tmp.*` inside plugin_dir (>120s old)
    pdir = _plugin_dir()
    if pdir and os.path.isdir(pdir):
        try:
            for ent in os.scandir(pdir):
                if ent.name.startswith(".last_workspace.tmp.") and ent.is_file(follow_symlinks=False):
                    if (now - ent.stat().st_mtime) > 120.0:
                        try:
                            os.unlink(ent.path)
                        except OSError:
                            pass
        except OSError:
            pass
    if not state_dir or not os.path.isdir(state_dir):
        return 0
    removed = 0
    json_states = []
    try:
        entries = list(os.scandir(state_dir))
    except OSError:
        return 0
    for ent in entries:
        try:
            if not ent.is_file(follow_symlinks=False):
                continue
            nm = ent.name
            mt = ent.stat().st_mtime
            if ".tmp." in nm and (now - mt) > 120.0:
                os.unlink(ent.path)
                removed += 1
                continue
            if nm.startswith("cm_ctx_guard_"):
                if (now - mt) > float(max_age_sec):
                    os.unlink(ent.path)
                    removed += 1
                elif nm.endswith(".json"):
                    json_states.append((mt, ent.path))
        except OSError:
            pass
    if len(json_states) > int(max_files):
        json_states.sort(key=lambda x: x[0])
        for _mt, old_json in json_states[: len(json_states) - int(max_files)]:
            for cand in (old_json, old_json + ".swarm_claim", old_json + ".gui_claim"):
                try:
                    if os.path.exists(cand):
                        os.unlink(cand)
                        removed += 1
                except OSError:
                    pass
    return removed


def _bump_compact_epoch(now_ts):
    """Update runtime `.compact_epoch` OUTSIDE any repository (never writes inside workspace)."""
    ep_override = (os.environ.get("CODEMODE_COMPACT_EPOCH_FILE") or "").strip()
    if ep_override:
        ep_path = os.path.abspath(ep_override)
    else:
        pdir = _plugin_dir()
        if not os.path.isdir(pdir):
            return
        ep_path = os.path.join(pdir, ".compact_epoch")
    _atomic_write_text(ep_path, "%.6f\n" % float(now_ts))


_PROJECT_MARKERS = (
    ".git",
    "package.json",
    "Cargo.toml",
    "pyproject.toml",
    "go.mod",
    "default.project.json",
    "CMakeLists.txt",
    "pom.xml",
)
_ABS_PATH_RE = re.compile(
    r"""(?:[A-Za-z]:[\\/][^\s"'`<>|*?]+|(?<![A-Za-z0-9_])/(?:Users|home|workspace|workspaces|projects|repos|srv|opt|var|mnt)/[^\s"'`<>|*?]+)"""
)


def _is_non_project_workspace_dir(path):
    if not path:
        return True
    try:
        from memir import host_policy as _hp

        return _hp.is_non_project_dir(path)
    except Exception:
        pass
    try:
        abs_p = os.path.abspath(path)
        if os.path.dirname(abs_p) == abs_p:
            return True
        norm = os.path.normcase(abs_p).rstrip("\\/")
        home = os.path.normcase(os.path.abspath(os.path.expanduser("~"))).rstrip("\\/")
        if not norm or norm == home:
            return True
    except OSError:
        return True
    return False


def _find_project_root_for_path(raw_path, require_marker=True):
    """Walk up from an existing absolute file/dir path to its nearest marked project/git root."""
    if not raw_path or not isinstance(raw_path, str):
        return None
    clean = raw_path.strip().strip("\"'`()[]{}<>,;")
    if not clean:
        return None
    if clean.startswith("file:///"):
        clean = urllib.parse.unquote(clean[8:] if os.name == "nt" else clean[7:])
    if len(clean) >= 3 and clean[1] == ":" and clean[2] in ("\\", "/"):
        tail = clean[2:]
        if ":" in tail:
            clean = clean[:2] + tail.rsplit(":", 1)[0]
    elif ":" in clean and not os.path.exists(clean):
        clean = clean.rsplit(":", 1)[0]
    clean = os.path.expanduser(clean)
    if not os.path.isabs(clean):
        return None
    # Never step up from a non-existent truncated token (e.g. `C:\Program` from `C:\Program Files\...`)
    if os.path.isfile(clean):
        cur = os.path.dirname(clean)
    elif os.path.isdir(clean):
        cur = clean
    else:
        return None
    cur = os.path.abspath(cur)
    if _is_non_project_workspace_dir(cur):
        return None
    probe = cur
    for _ in range(7):
        if _is_non_project_workspace_dir(probe):
            break
        if os.path.exists(os.path.join(probe, ".git")):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    probe = cur
    for _ in range(5):
        if _is_non_project_workspace_dir(probe):
            break
        if any(os.path.exists(os.path.join(probe, m)) for m in _PROJECT_MARKERS[1:]):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if not require_marker and os.path.isdir(cur) and not _is_non_project_workspace_dir(cur):
        return cur
    return None


def _detect_target_workspace_from_text(text):
    """Extract an explicitly targeted project root from a user prompt (cross-workspace isolation, space-path safe)."""
    if not text or not isinstance(text, str):
        return None
    sample = text[:8192]
    try:
        from memir import host_policy as _hp

        candidates = _hp.extract_candidate_paths(sample)
    except Exception:
        candidates = [m.group(0) for m in _ABS_PATH_RE.finditer(sample)]
    counts = {}
    first_seen = {}
    for idx, cand in enumerate(candidates):
        root = _find_project_root_for_path(cand)
        if not root:
            continue
        key = os.path.normcase(os.path.realpath(root))
        counts[key] = counts.get(key, 0) + 1
        first_seen.setdefault(key, (idx, root))
    if not counts:
        return None
    best_key = max(counts.keys(), key=lambda k: (counts[k], -first_seen[k][0]))
    return first_seen[best_key][1]


def _extract_prompt_text(payload):
    """Extract raw user prompt string from a hook payload dict (best-effort across host schemas)."""
    if not isinstance(payload, dict):
        return ""
    for k in ("prompt", "userPrompt", "user_prompt", "message", "text", "input"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _resolve_effective_workspace(payload, parsed=None, fallback_ws=None):
    """Resolve the ACTUAL working repository, preventing IDE-window cross-workspace contamination."""
    ide_ws = _resolve_workspace_from_payload(payload) or fallback_ws
    ide_real = os.path.normcase(os.path.realpath(ide_ws)).rstrip("\\/") if (ide_ws and os.path.isdir(ide_ws)) else ""

    def _is_inside_ide(path_str):
        if not ide_real or not path_str:
            return False
        try:
            p_real = os.path.normcase(os.path.realpath(path_str)).rstrip("\\/")
            return p_real == ide_real or p_real.startswith(ide_real + os.sep)
        except OSError:
            return False

    if isinstance(parsed, dict):
        recent = parsed.get("recent_files") or []
        votes = {}
        root_by_key = {}
        for rf in recent:
            if not isinstance(rf, str) or not os.path.isabs(rf):
                continue
            if _is_inside_ide(rf):
                votes[ide_real] = votes.get(ide_real, 0) + 1
                root_by_key.setdefault(ide_real, ide_ws)
                continue
            r = _find_project_root_for_path(rf)
            if not r:
                continue
            k = os.path.normcase(os.path.realpath(r)).rstrip("\\/")
            votes[k] = votes.get(k, 0) + 1
            root_by_key.setdefault(k, r)
        total_votes = sum(votes.values())
        if total_votes >= 1:
            best_k, best_n = max(votes.items(), key=lambda kv: kv[1])
            ide_n = votes.get(ide_real, 0)
            if best_k != ide_real and best_n >= 1 and (best_n / float(total_votes)) >= 0.60 and best_n > ide_n:
                return root_by_key[best_k]

    prompt_texts = []
    p_txt = _extract_prompt_text(payload) if isinstance(payload, dict) else ""
    if p_txt:
        prompt_texts.append(p_txt)
    if isinstance(parsed, dict):
        ups = parsed.get("user_prompts") or []
        if ups:
            prompt_texts.append("\n".join(str(u) for u in ups[-3:]))
    for txt in prompt_texts:
        target = _detect_target_workspace_from_text(txt)
        if target and not _is_inside_ide(target):
            return target
        if target:
            break
    return ide_ws


def _resolve_workspace_from_payload(payload):
    if not isinstance(payload, dict):
        return None
    cands = []
    for k in ("workspaceDir", "workspaceRoot", "workspacePath", "projectDir", "workspace_root", "project_dir"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip():
            cands.append(v.strip())
    for k in ("workspacePaths", "workspaceFolders"):
        vs = payload.get(k)
        if isinstance(vs, list):
            for it in vs:
                if isinstance(it, str) and it.strip():
                    cands.append(it.strip())
                elif isinstance(it, dict) and isinstance(it.get("path"), str):
                    cands.append(it["path"].strip())
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        cands.append(cwd.strip())
    home = os.path.normcase(os.path.abspath(os.path.expanduser("~")))
    for raw in cands:
        p = raw
        if p.startswith("file:///"):
            p = urllib.parse.unquote(p[8:] if os.name == "nt" else p[7:])
        p = os.path.expanduser(p)
        if not os.path.isabs(p) or not os.path.isdir(p):
            continue
        norm_p = os.path.normcase(os.path.abspath(p))
        if norm_p == home:
            continue
        return os.path.abspath(p)
    return None


def _read_git_branch_head(ws_dir):
    """Zero-subprocess (<0.3ms) `.git/HEAD` reader strictly bounded within `ws_dir`."""
    if not ws_dir or not os.path.isdir(ws_dir):
        return ""
    try:
        real_ws = os.path.realpath(ws_dir)
        dot_git = os.path.join(real_ws, ".git")
        head_file = None
        if os.path.isdir(dot_git) and not os.path.islink(dot_git):
            head_file = os.path.join(dot_git, "HEAD")
        elif os.path.isfile(dot_git) and not os.path.islink(dot_git):
            with open(dot_git, "r", encoding="utf-8", errors="replace") as fh:
                raw_ptr = fh.read(512).strip()
            if raw_ptr.lower().startswith("gitdir:"):
                gdir = raw_ptr.split(":", 1)[1].strip()
                if not os.path.isabs(gdir):
                    gdir = os.path.abspath(os.path.join(real_ws, gdir))
                head_file = os.path.join(gdir, "HEAD")
        if head_file and os.path.isfile(head_file):
            with open(head_file, "r", encoding="utf-8", errors="replace") as fh:
                raw_h = fh.read(256).strip()
            if raw_h.startswith("ref: refs/heads/"):
                br = raw_h[len("ref: refs/heads/") :].strip()
                return re.sub(r"[^A-Za-z0-9._/-]+", "", br)[:48]
            if re.match(r"^[0-9a-fA-F]{7,40}$", raw_h):
                return raw_h[:7]
    except OSError:
        pass
    return ""


def _is_small_repo(ws_dir, threshold=SMALL_REPO_FILE_THRESHOLD):
    """Fast O(threshold) check: returns True if workspace has fewer than `threshold` files."""
    if not ws_dir or not os.path.isdir(ws_dir):
        return False
    count = 0
    try:
        for dirpath, dirnames, filenames in os.walk(ws_dir):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_SCAN_DIRS and not d.startswith(".")]
            for fn in filenames:
                if not fn.startswith("."):
                    count += 1
                    if count >= threshold:
                        return False
    except OSError:
        return False
    return count < threshold


def _is_single_narrow_read_step(step):
    """True iff step has exactly 1 work tool call and it is a narrow single-target read/search."""
    tcs = [tc for tc in (step.get("tool_calls") or []) if tc.get("name") not in _META_TOOLS]
    if len(tcs) != 1:
        return False
    tc = tcs[0]
    name = tc.get("name") or ""
    if name in _SINGLE_READ_TOOLS:
        return True
    if name == "cm_read":
        args = tc.get("args") or {}
        op = str(args.get("op") or "").strip().lower()
        if op == "map":
            return False
        if op == "search":
            pats = args.get("patterns")
            if isinstance(pats, list) and len(pats) >= 2:
                return False
            pat = str(args.get("pattern") or "").strip()
            if pat.startswith("["):
                return False
            return True
        if op == "slices":
            rngs = args.get("ranges") or args.get("slices") or args.get("paths")
            if isinstance(rngs, list) and len(rngs) >= 2:
                return False
            return True
        if op == "outline":
            paths = args.get("paths")
            if isinstance(paths, list) and len(paths) >= 2:
                return False
            return True
    return False


def _is_single_edit_step(step):
    tcs = [tc for tc in (step.get("tool_calls") or []) if tc.get("name") not in _META_TOOLS]
    if len(tcs) != 1:
        return False
    return (tcs[0].get("name") or "") in _EDIT_TOOLS


def _count_trailing_streak(steps, predicate):
    n = 0
    for st in reversed(steps):
        if predicate(st):
            n += 1
        else:
            break
    return n


def _safe_read_ws_file(ws_dir, rel_path, cap=8192):
    if not ws_dir or not os.path.isdir(ws_dir):
        return ""
    try:
        real_ws = os.path.realpath(ws_dir)
        cand = os.path.join(ws_dir, rel_path)
        rp = os.path.realpath(cand)
        if os.path.commonpath([real_ws, rp]) != real_ws:
            return ""
        if not os.path.isfile(rp):
            return ""
        with open(rp, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(cap)
    except (OSError, ValueError):
        return ""


def _extract_handoff_conversation_lines(ho_txt):
    """Extract `@active_files`, `@recent_prompts`, `@prev_outcome`, `@last_outcome` from `session_handoff.ir` (excluding `@state`)."""
    if not ho_txt:
        return []
    cleaned = _strip_pending_section(redact_secrets(ho_txt))
    out = []
    in_state = False
    for raw_ln in cleaned.splitlines():
        s = raw_ln.strip()
        if not s or s.startswith("@handoff"):
            continue
        if s == "@state":
            in_state = True
            continue
        if in_state:
            if s.startswith("@") and not s.startswith(("@ckpt", "@edited", "@verify", "@tasks")):
                in_state = False
            else:
                continue
        out.append(raw_ln)
    return out


def _build_post_compact_restore(ws_dir, max_bytes=None, parsed=None, now_ts=None):
    """Build in-place post-`/compact` recovery bundle (up to 5.5 KB when session handoff history is available)."""
    lines = ["[code-mode post-/compact restore]"]
    ho_conv_lines = []
    if ws_dir and os.path.isdir(ws_dir):
        real_ws = os.path.realpath(ws_dir)
        mem_txt = _safe_read_ws_file(ws_dir, os.path.join(".memir", "memory.ir"))
        if mem_txt:
            wanted = []
            for raw_ln in mem_txt.splitlines():
                s = _sanitize_checkpoint_line(redact_secrets(raw_ln))
                if s.startswith(("!RULE", "!BUG", "!NEXT", "!DECISION")):
                    wanted.append(s)
            if wanted:
                lines.extend(wanted[:10])

        ckpt_txt = _safe_read_ws_file(ws_dir, os.path.join(".memir", "checkpoint.ir"))
        if ckpt_txt and not _is_checkpoint_stale(ws_dir, ckpt_txt, now_ts=now_ts):
            for raw_ln in ckpt_txt.splitlines():
                s = _sanitize_checkpoint_line(redact_secrets(raw_ln))
                if s and not s.startswith("#"):
                    lines.append(s)

        tasks_dir = os.path.join(ws_dir, ".memir", "tasks")
        try:
            if os.path.isdir(tasks_dir) and os.path.commonpath([real_ws, os.path.realpath(tasks_dir)]) == real_ws:
                task_files = []
                for fn in sorted(os.listdir(tasks_dir)):
                    if not fn.endswith(".md") or _is_sensitive_rel(fn):
                        continue
                    clean_fn = _ascii_clean(fn).strip()
                    if not clean_fn or "\n" in clean_fn or _SECRET_LINE_RE.search(clean_fn):
                        continue
                    task_files.append(clean_fn)
                    if len(task_files) >= 6:
                        break
                if task_files and not any(ln.startswith("@tasks") for ln in lines):
                    lines.append("@tasks " + ", ".join(".memir/tasks/" + fn for fn in task_files))
        except (OSError, ValueError):
            pass

        ho_disk = load_recent_handoff(ws_dir, consume_pending=False)
        ho_conv_lines = _extract_handoff_conversation_lines(ho_disk)
        if not ho_conv_lines and isinstance(parsed, dict) and (
            parsed.get("user_prompts") or parsed.get("last_assistant_text") or parsed.get("recent_files")
        ):
            ho_live = build_session_handoff(parsed, ws_dir=ws_dir, eff=0, now_ts=now_ts)
            ho_conv_lines = _extract_handoff_conversation_lines(ho_live)
        if ho_conv_lines:
            lines.extend(ho_conv_lines)

    if max_bytes is None:
        eff_max = RESTORE_WITH_HANDOFF_MAX_BYTES if ho_conv_lines else RESTORE_MAX_BYTES
    else:
        eff_max = int(max_bytes)

    tail = "Continue directly from checkpoint; do not re-read unchanged files unless editing new line ranges."
    lines.append(tail)
    text = redact_secrets("\n".join(lines))
    if len(text.encode("utf-8", errors="replace")) > eff_max:
        tail_nl = "\n" + tail
        budget = max(120, eff_max - len(tail_nl.encode("utf-8")))
        text = _slice_utf8_clean(text, budget).rstrip() + tail_nl
    return text


def _fmt_k(tokens):
    return "%.1fK" % (float(tokens) / 1000.0)


# ---------------------------------------------------------------------------
# Item A: 0-Token Local Session Handoff (`session_handoff.ir`)
# ---------------------------------------------------------------------------

HANDOFF_TTL_SEC = 7 * 86400
HANDOFF_MAX_FILES = 30


def _handoff_fallback_dir():
    override = (os.environ.get("CODEMODE_HANDOFF_DIR") or "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".memir-mcp", "handoffs")


def prune_stale_handoffs(handoff_dir=None, max_age_sec=HANDOFF_TTL_SEC, max_files=HANDOFF_MAX_FILES, now_ts=None):
    """Prune old `*.ir` files in `~/.memir-mcp/handoffs` (TTL + count cap) to stop state bloat."""
    hdir = handoff_dir or _handoff_fallback_dir()
    if not hdir or not os.path.isdir(hdir):
        return 0
    now = float(now_ts) if now_ts is not None else time.time()
    entries = []
    try:
        with os.scandir(hdir) as it:
            for ent in it:
                if not ent.is_file(follow_symlinks=False) or not ent.name.endswith(".ir"):
                    continue
                try:
                    mt = ent.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                entries.append((mt, ent.path))
    except OSError:
        return 0

    removed = 0
    kept = []
    for mt, fp in entries:
        if max_age_sec > 0 and (now - mt) > float(max_age_sec):
            try:
                os.unlink(fp)
                removed += 1
            except OSError:
                kept.append((mt, fp))
        else:
            kept.append((mt, fp))

    if max_files > 0 and len(kept) > int(max_files):
        kept.sort(key=lambda x: x[0], reverse=True)
        for _mt, fp in kept[int(max_files):]:
            try:
                os.unlink(fp)
                removed += 1
            except OSError:
                pass
    return removed


def _handoff_fallback_path(ws_dir):
    if not ws_dir:
        return None
    try:
        real_ws = os.path.normcase(os.path.realpath(os.path.abspath(ws_dir)))
    except OSError:
        real_ws = os.path.normcase(os.path.abspath(ws_dir))
    digest = hashlib.sha1(real_ws.encode("utf-8", errors="replace")).hexdigest()[:16]
    return os.path.join(_handoff_fallback_dir(), "%s.ir" % digest)


def _repo_memir_handoff_path(ws_dir):
    """Return `<ws_dir>/.memir/session_handoff.ir` ONLY if `<ws_dir>/.memir/` exists strictly inside `ws_dir`."""
    if not ws_dir or not os.path.isdir(ws_dir):
        return None
    try:
        real_ws = os.path.realpath(ws_dir)
        memir_dir = os.path.join(ws_dir, ".memir")
        if not os.path.isdir(memir_dir) or os.path.islink(memir_dir):
            return None
        real_memir = os.path.realpath(memir_dir)
        if os.path.commonpath([real_ws, real_memir]) != real_ws:
            return None
        cand = os.path.join(real_memir, "session_handoff.ir")
        if os.path.exists(cand):
            if os.path.islink(cand) or os.path.commonpath([real_ws, os.path.realpath(cand)]) != real_ws:
                return None
        return cand
    except (OSError, ValueError):
        return None


def resolve_handoff_write_path(ws_dir, readonly=False):
    """Choose safe handoff write target obeying Invariant #4 (`0` repo writes in `--readonly` or clean repos)."""
    if not ws_dir or not os.path.isdir(ws_dir):
        return None
    if _is_readonly_mode(explicit_readonly=readonly):
        # Strictly 0 bytes written inside the repository under --readonly!
        # Use external runtime fallback only if CODEMODE_HANDOFF_DIR or ~/.memir-mcp is used outside ws_dir.
        fb = _handoff_fallback_path(ws_dir)
        if fb:
            try:
                real_ws = os.path.realpath(ws_dir)
                real_fb_parent = os.path.realpath(os.path.dirname(fb))
                if os.path.commonpath([real_ws, real_fb_parent]) == real_ws:
                    return None
            except (OSError, ValueError):
                pass
        return fb

    repo_target = _repo_memir_handoff_path(ws_dir)
    if repo_target is not None:
        return repo_target
    return _handoff_fallback_path(ws_dir)


PENDING_PROMPT_MAX_BYTES = 800
PENDING_TTL_DEFAULT_SEC = 1800.0


def _normalize_active_files(raw_files, ws_dir):
    """Normalize tool-accessed file paths strictly within `ws_dir` (excluding `.env`/`.git`/secrets)."""
    if not raw_files:
        return []
    real_ws = None
    if ws_dir and os.path.isdir(ws_dir):
        try:
            real_ws = os.path.realpath(ws_dir)
        except OSError:
            real_ws = None
    out = []
    seen_low = set()
    for raw_p in raw_files:
        p = str(raw_p or "").strip().strip("\"'`")
        if not p or "*" in p or "?" in p:
            continue
        rel = ""
        if os.path.isabs(p):
            if not real_ws:
                continue
            try:
                rp = os.path.realpath(p)
                if os.path.commonpath([real_ws, rp]) != real_ws or rp == real_ws:
                    continue
                if os.path.isdir(rp):
                    continue
                rel = os.path.relpath(rp, real_ws).replace("\\", "/")
            except (OSError, ValueError):
                continue
        else:
            cand_rel = p.replace("\\", "/").lstrip("./")
            if not cand_rel or cand_rel.startswith("..") or "/../" in cand_rel:
                continue
            if real_ws:
                full_cand = os.path.join(real_ws, cand_rel)
                try:
                    rp = os.path.realpath(full_cand)
                    if os.path.commonpath([real_ws, rp]) != real_ws or os.path.isdir(rp):
                        continue
                except (OSError, ValueError):
                    continue
            rel = cand_rel
        if not rel or _is_sensitive_rel(rel) or _SECRET_LINE_RE.search(rel):
            continue
        low = rel.lower()
        if low not in seen_low:
            seen_low.add(low)
            out.append(rel)
            if len(out) >= 10:
                break
    return out


def _clean_pending_prompt(prompt_text):
    if not prompt_text:
        return ""
    s = redact_secrets(str(prompt_text)).strip()
    if not s or s.lower() in ("/compact", "/clear"):
        return ""
    s = _CODE_FENCE_RE.sub(" [code] ", s)
    if "```" in s:
        s = _UNCLOSED_FENCE_RE.sub(" [code]", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = redact_secrets(s)
    return _slice_utf8(s, PENDING_PROMPT_MAX_BYTES).strip()


def _copy_to_clipboard_best_effort(text):
    """Opt-in OS clipboard backup (`CODEMODE_CLIPBOARD_BACKUP=1` or `CODEMODE_FORCE_CLIPBOARD=1`), disabled by default."""
    if not text or not str(text).strip():
        return False
    if (os.environ.get("CODEMODE_NO_CLIPBOARD") or "").strip() == "1":
        return False
    opt_in = (os.environ.get("CODEMODE_CLIPBOARD_BACKUP") or "").strip().lower() in ("1", "true", "yes", "on")
    force = (os.environ.get("CODEMODE_FORCE_CLIPBOARD") or "").strip() == "1"
    if not opt_in and not force:
        return False
    if not force:
        if (
            "unittest" in sys.modules
            or os.environ.get("PYTEST_CURRENT_TEST")
            or (os.environ.get("CODEMODE_TEST_MODE") or "").strip() == "1"
            or (os.environ.get("CI") or "").strip().lower() in ("1", "true", "yes")
        ):
            return False
    raw = str(text)
    try:
        if os.name == "nt":
            clip_bin = shutil.which("clip.exe") or shutil.which("clip")
            if not clip_bin:
                return False
            subprocess.run(
                [clip_bin],
                input=raw.encode("utf-16le", errors="replace"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                timeout=0.8,
            )
            return True
        if sys.platform == "darwin":
            pb = shutil.which("pbcopy")
            if pb:
                subprocess.run(
                    [pb],
                    input=raw.encode("utf-8", errors="replace"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    timeout=0.8,
                )
                return True
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
            if shutil.which(cmd[0]):
                subprocess.run(
                    cmd,
                    input=raw.encode("utf-8", errors="replace"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    timeout=0.8,
                )
                return True
    except Exception:
        return False
    return False


def build_session_handoff(
    parsed,
    ws_dir=None,
    eff=0,
    now_ts=None,
    max_bytes=HANDOFF_MAX_BYTES,
    pending_prompt="",
    session_id="",
):
    """Build pure-stdlib, secret-scrubbed `session_handoff.ir` capped at `<= 4,200 B` UTF-8."""
    now = float(now_ts) if now_ts is not None else time.time()
    ts_iso = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not eff:
        _steps = (parsed or {}).get("steps") or []
        if _steps and isinstance(_steps[-1], dict):
            try:
                eff = int(_steps[-1].get("effective_context") or 0)
            except (TypeError, ValueError):
                eff = 0
    branch = _read_git_branch_head(ws_dir) if ws_dir else ""
    hdr = "@handoff ts=%s ctx=%s" % (ts_iso, _fmt_k(eff))
    if branch:
        hdr += " branch=%s" % branch
    clean_sid = re.sub(r"[^0-9a-fA-F]", "", str(session_id or ""))[:12]
    if clean_sid:
        hdr += " sid=%s" % clean_sid

    lines = [hdr]

    # Put @pending_prompt right under @handoff so it is NEVER truncated by SessionStart's 5.5KB cap!
    clean_pending = _clean_pending_prompt(pending_prompt)
    if clean_pending:
        lines.append("@pending_prompt")
        lines.append(clean_pending)
        lines.append(
            "@resume_hint Prompt above was paused on cold cache; if user sends '.', 'ok', or 'tiep', "
            "execute @pending_prompt immediately using the restored context & @active_files below."
        )

    active_files = _normalize_active_files((parsed or {}).get("recent_files") or [], ws_dir)
    if active_files:
        lines.append("@active_files " + ", ".join(active_files))

    prompt_cap = 260 if clean_pending else HANDOFF_PROMPT_MAX_BYTES
    prev_outcome_cap = 450 if clean_pending else HANDOFF_PREV_OUTCOME_MAX_BYTES
    outcome_cap = 1450 if clean_pending else HANDOFF_OUTCOME_MAX_BYTES

    raw_prompts = (parsed or {}).get("user_prompts") or []
    clean_prompts = []
    for rp in raw_prompts[-5:]:
        cp = _strip_code_and_logs(rp)
        if not cp:
            continue
        cp = _slice_utf8_clean(cp, prompt_cap).strip()
        if cp:
            clean_prompts.append("- " + cp)
    if clean_prompts:
        lines.append("@recent_prompts")
        lines.extend(clean_prompts[:5])

    raw_prev_outcome = (parsed or {}).get("prev_assistant_text") or ""
    raw_outcome = (parsed or {}).get("last_assistant_text") or ""
    clean_prev_outcome = _strip_code_and_logs(raw_prev_outcome)
    clean_outcome = _strip_code_and_logs(raw_outcome)
    if clean_prev_outcome and clean_prev_outcome != clean_outcome:
        clean_prev_outcome = _slice_utf8_clean(clean_prev_outcome, prev_outcome_cap).strip()
        if clean_prev_outcome:
            lines.append("@prev_outcome")
            lines.append(clean_prev_outcome)
    if clean_outcome:
        clean_outcome = _slice_utf8_clean(clean_outcome, outcome_cap).strip()
        if clean_outcome:
            lines.append("@last_outcome")
            lines.append(clean_outcome)

    state_lines = []
    allow_ws_state = bool(ws_dir and os.path.isdir(ws_dir))
    if allow_ws_state:
        abs_recent = [p for p in ((parsed or {}).get("recent_files") or []) if isinstance(p, str) and os.path.isabs(p)]
        if abs_recent:
            real_ws_norm = os.path.normcase(os.path.realpath(ws_dir)).rstrip("\\/")
            inside_cnt = 0
            outside_proj_cnt = 0
            for ap in abs_recent:
                try:
                    ap_norm = os.path.normcase(os.path.realpath(ap))
                    if ap_norm == real_ws_norm or ap_norm.startswith(real_ws_norm + os.sep):
                        inside_cnt += 1
                    elif not _is_non_project_workspace_dir(os.path.dirname(ap)):
                        outside_proj_cnt += 1
                except OSError:
                    pass
            if inside_cnt == 0 and outside_proj_cnt > 0:
                allow_ws_state = False
    if allow_ws_state:
        ckpt_txt = _safe_read_ws_file(ws_dir, os.path.join(".memir", "checkpoint.ir"), cap=6144)
        if ckpt_txt:
            ckpt_stale = _is_checkpoint_stale(ws_dir, ckpt_txt, now_ts=now)
            allowed_prefixes = ("@tasks",) if ckpt_stale else ("@ckpt", "@edited", "@verify", "@tasks")
            for raw_ln in ckpt_txt.splitlines():
                rs = redact_secrets(raw_ln)
                s = _sanitize_checkpoint_line(rs)
                if s and s.startswith(allowed_prefixes):
                    state_lines.append(s)
                    if len(state_lines) >= 6:
                        break
        mem_txt = _safe_read_ws_file(ws_dir, os.path.join(".memir", "memory.ir"), cap=6144)
        if mem_txt:
            mem_picked = 0
            for raw_ln in mem_txt.splitlines():
                rs = redact_secrets(raw_ln)
                s = _sanitize_checkpoint_line(rs)
                if s and s.startswith(("!BUG", "!NEXT", "!RULE", "!DECISION")):
                    state_lines.append(_slice_utf8(s, 180))
                    mem_picked += 1
                    if mem_picked >= 6:
                        break
    if state_lines:
        lines.append("@state")
        lines.extend(state_lines)

    body = redact_secrets("\n".join(lines)).strip() + "\n"
    if len(body.encode("utf-8", errors="replace")) > max_bytes:
        body = _slice_utf8_clean(body, max_bytes - 1).rstrip() + "\n"
    return body


_BTW_PROMPT_RE = re.compile(r"^\s*(?:/btw\b|\[btw\])", re.IGNORECASE)
_HANDOFF_CTX_RE = re.compile(r"\bctx=([0-9]+(?:\.[0-9]+)?)K\b")
_HANDOFF_SID_RE = re.compile(r"\bsid=([0-9a-fA-F]{6,12})\b")


def _is_side_or_btw_turn(payload, tp, parsed, st=None):
    """Return True for `/btw` side queries or subagent transcripts that must not clobber main `session_handoff.ir`."""
    if isinstance(st, dict) and st.get("is_subagent") is True:
        return True
    if isinstance(payload, dict):
        if payload.get("isSubagent") or payload.get("is_subagent"):
            return True
        if payload.get("parentConversationId") or payload.get("parent_conversation_id") or payload.get("parentTranscriptPath"):
            return True
        for k in ("channel", "threadType", "thread_type", "mode", "conversationType", "agentRole"):
            val = str(payload.get(k) or "").strip().lower()
            if val and ("btw" in val or "subagent" in val or "side" in val):
                return True
        last_in = str(payload.get("lastUserInput") or payload.get("prompt") or "").strip()
        if last_in and _BTW_PROMPT_RE.match(last_in):
            return True
    if tp:
        norm_parts = [seg.lower() for seg in str(tp).replace("\\", "/").split("/") if seg]
        if any(seg in ("subagent", "subagents", "btw") for seg in norm_parts):
            return True
        try:
            import session_start as _ss

            if _ss._inspect_transcript_origin(tp) == "subagent":
                return True
        except Exception:
            pass
    u_prompts = (parsed or {}).get("user_prompts") or []
    if u_prompts and _BTW_PROMPT_RE.match(str(u_prompts[-1] or "").strip()):
        return True
    return False


def _should_preserve_main_handoff(ws_dir, tp, eff, steps, readonly=False, now_ts=None, parsed=None):
    """Prevent side/subagent/outcome-less chats from clobbering a recent main session or `@pending_prompt`."""
    target = resolve_handoff_write_path(ws_dir, readonly=readonly)
    if not target or not os.path.isfile(target):
        return False
    now = float(now_ts) if now_ts is not None else time.time()
    try:
        st_stat = os.stat(target)
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            existing_txt = fh.read(6144)
    except OSError:
        return False
    if not existing_txt:
        return False

    first_ln = existing_txt.splitlines()[0] if existing_txt else ""
    m_ts = _CKPT_ISO_RE.search(first_ln)
    ho_ts = _parse_iso_ts(m_ts.group(1).replace(" ", "T")) if m_ts else 0.0
    ref_ts = ho_ts if ho_ts > 0 else st_stat.st_mtime
    age = now - ref_ts
    if age < -60.0 or age > float(MAIN_HANDOFF_PROTECT_WINDOW_SEC):
        return False
    cur_sid = _transcript_sid(tp)
    m_sid = _HANDOFF_SID_RE.search(first_ln)
    existing_sid = m_sid.group(1).lower() if m_sid else ""
    # Same conversation continuing (e.g. post-/compact in the same chat) -> always allow updating its own handoff!
    if cur_sid and existing_sid and cur_sid.lower() == existing_sid:
        return False

    step_count = len(steps or [])
    if "\n@pending_prompt\n" in existing_txt and (int(eff or 0) < 80_000 or step_count <= 3):
        return True

    existing_has_outcome = "\n@last_outcome\n" in existing_txt
    if parsed is not None and existing_has_outcome:
        new_has_outcome = bool(_strip_code_and_logs(parsed.get("last_assistant_text") or ""))
        if not new_has_outcome:
            return True

    m_ctx = _HANDOFF_CTX_RE.search(first_ln)
    existing_ctx = int(float(m_ctx.group(1)) * 1000.0) if m_ctx else 0
    if existing_ctx >= 80_000 and int(eff or 0) < max(60_000, int(existing_ctx * 0.45)):
        new_prompt_count = len((parsed or {}).get("user_prompts") or [])
        if step_count <= 3 or (existing_has_outcome and new_prompt_count <= 1):
            return True
    return False


def _extract_named_handoff_section(ho_txt, header):
    """Extract lines of a named `@section` (e.g. `@last_outcome`) from an existing handoff."""
    if not ho_txt or ("\n" + header + "\n") not in ("\n" + ho_txt):
        return []
    out = []
    capturing = False
    for raw_ln in ho_txt.splitlines():
        s = raw_ln.strip()
        if s == header:
            capturing = True
            out.append(raw_ln)
            continue
        if capturing:
            if s.startswith("@"):
                break
            out.append(raw_ln)
    return out if len(out) >= 2 else []


def write_session_handoff(
    parsed,
    ws_dir,
    eff=0,
    now_ts=None,
    readonly=False,
    max_bytes=HANDOFF_MAX_BYTES,
    pending_prompt="",
    session_id="",
):
    """Atomically write `session_handoff.ir` (returns path written or `None`)."""
    target = resolve_handoff_write_path(ws_dir, readonly=readonly)
    if not target:
        return None
    content = build_session_handoff(
        parsed,
        ws_dir=ws_dir,
        eff=eff,
        now_ts=now_ts,
        max_bytes=max_bytes,
        pending_prompt=pending_prompt,
        session_id=session_id,
    )
    # Never downgrade an existing fresh handoff by stripping @last_outcome / @recent_prompts during tool-only bursts
    if "\n@last_outcome\n" not in content and os.path.isfile(target):
        try:
            now = float(now_ts) if now_ts is not None else time.time()
            st_stat = os.stat(target)
            with open(target, "r", encoding="utf-8", errors="replace") as fh:
                existing_txt = fh.read(6144)
            first_ln = existing_txt.splitlines()[0] if existing_txt else ""
            m_ts = _CKPT_ISO_RE.search(first_ln)
            ho_ts = _parse_iso_ts(m_ts.group(1).replace(" ", "T")) if m_ts else 0.0
            ref_ts = ho_ts if ho_ts > 0 else st_stat.st_mtime
            if -60.0 <= (now - ref_ts) <= float(MAIN_HANDOFF_PROTECT_WINDOW_SEC):
                carry = []
                if "\n@recent_prompts\n" not in content:
                    carry.extend(_extract_named_handoff_section(existing_txt, "@recent_prompts"))
                if "\n@prev_outcome\n" not in content:
                    carry.extend(_extract_named_handoff_section(existing_txt, "@prev_outcome"))
                carry.extend(_extract_named_handoff_section(existing_txt, "@last_outcome"))
                if carry:
                    merged_lines = content.rstrip().splitlines()
                    state_idx = next((i for i, ln in enumerate(merged_lines) if ln.strip() == "@state"), len(merged_lines))
                    merged_lines = merged_lines[:state_idx] + carry + merged_lines[state_idx:]
                    content = redact_secrets("\n".join(merged_lines)).strip() + "\n"
                    if len(content.encode("utf-8", errors="replace")) > max_bytes:
                        content = _slice_utf8_clean(content, max_bytes - 1).rstrip() + "\n"
        except OSError:
            pass
    _atomic_write_text(target, content)
    return target


def _strip_pending_section(handoff_text):
    """Remove `@pending_prompt` + its body + `@resume_hint` while keeping full project context."""
    if "@pending_prompt" not in handoff_text:
        return handoff_text
    kept = []
    skipping_pending = False
    for ln in handoff_text.splitlines():
        s = ln.strip()
        if s == "@pending_prompt":
            skipping_pending = True
            continue
        if s.startswith("@resume_hint"):
            skipping_pending = False
            continue
        if skipping_pending:
            if s.startswith("@"):  # Next section began
                skipping_pending = False
                kept.append(ln)
            continue
        kept.append(ln)
    return "\n".join(kept).strip()


def _consume_pending_once_check(ws_dir, handoff_path, mtime_ns, pending_body):
    """Track 1-shot consumption of `@pending_prompt` OUTSIDE the repo (`0` repo writes on SessionStart)."""
    try:
        sdir = _resolve_state_dir({})
        reg_path = os.path.join(sdir, "cm_consumed_pending.json")
        reg = _load_state(reg_path)
        ws_key = hashlib.sha1(
            os.path.normcase(os.path.realpath(os.path.abspath(ws_dir))).encode("utf-8", errors="replace")
        ).hexdigest()[:16]
        sig = hashlib.sha1(("%s:%d:%s" % (handoff_path, int(mtime_ns), pending_body)).encode("utf-8", errors="replace")).hexdigest()[:20]
        if reg.get(ws_key) == sig:
            return False  # Already consumed in an earlier New Chat!
        reg[ws_key] = sig
        # Bound registry size to 32 workspaces
        if len(reg) > 32:
            for old_k in list(reg.keys())[:-32]:
                reg.pop(old_k, None)
        _save_state(reg_path, reg)
        return True
    except Exception:
        return True


def load_recent_handoff(ws_dir, max_age_hours=None, now_ts=None, consume_pending=False):
    """Load freshest (`<= TTL`, default 24h) `session_handoff.ir` for `ws_dir` (newest mtime wins; repo `.memir/` breaks ties)."""
    if not ws_dir or not os.path.isdir(ws_dir):
        return ""
    ttl_hours = _get_handoff_ttl_hours() if max_age_hours is None else float(max_age_hours)
    if ttl_hours <= 0:
        return ""
    now = float(now_ts) if now_ts is not None else time.time()
    max_age_sec = ttl_hours * 3600.0

    candidates = []
    repo_p = _repo_memir_handoff_path(ws_dir)
    if repo_p and os.path.isfile(repo_p):
        candidates.append((0, repo_p))
    fb_p = _handoff_fallback_path(ws_dir)
    if fb_p and os.path.isfile(fb_p) and not os.path.islink(fb_p):
        candidates.append((1, fb_p))

    valid = []
    for prio, path in candidates:
        try:
            st = os.stat(path)
            age = max(0.0, now - float(st.st_mtime))
            if age <= max_age_sec:
                valid.append((prio, float(st.st_mtime), path, age, int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))))
        except OSError:
            continue
    if not valid:
        return ""
    # Prefer newest mtime first (so a fresh `--readonly` fallback beats a stale `.memir/` handoff); repo `.memir/` breaks ties.
    valid.sort(key=lambda x: (-round(x[1], 1), x[0]))
    _, _, chosen, chosen_age, chosen_mtime_ns = valid[0]
    try:
        with open(chosen, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read(HANDOFF_MAX_BYTES + 512)
        scrubbed = redact_secrets(raw).strip()
        if "@pending_prompt" in scrubbed:
            raw_pttl = (os.environ.get("CODEMODE_PENDING_TTL_SECONDS") or "").strip()
            pending_ttl = float(raw_pttl) if raw_pttl else PENDING_TTL_DEFAULT_SEC
            if chosen_age > pending_ttl:
                scrubbed = _strip_pending_section(scrubbed)
            elif consume_pending:
                # Extract pending body and verify 1-shot consumption outside repo
                m_pb = re.search(r"(?m)^@pending_prompt\n([^\n@]+)", scrubbed)
                p_body = m_pb.group(1).strip() if m_pb else ""
                if not p_body or not _consume_pending_once_check(ws_dir, chosen, chosen_mtime_ns, p_body):
                    scrubbed = _strip_pending_section(scrubbed)
        return _slice_utf8(scrubbed, HANDOFF_MAX_BYTES)
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Item B: Cold-Cache Circuit Breaker (Shared across Antigravity & Claude Code)
# ---------------------------------------------------------------------------

def _estimate_cold_cost_usd(eff_tokens):
    # Conservative cold uncached input + compaction/turn estimate (~$3.50/MTok blended)
    return max(0.45, (float(eff_tokens) / 1_000_000.0) * 3.50)


def evaluate_cold_breaker(st, eff, idle_sec, now, prompt_text="", is_turn_start=True, model=None, default_family=""):
    """Evaluate Cold-Cache Circuit Breaker (hard tier, model-aware TTL).

    Returns `(should_block, block_message, bypassed)`:
      - `should_block == True` : caller MUST block/terminate at $0.00 before sending cold tokens to LLM.
      - `should_block == False`: caller MUST proceed cleanly with `systemMessage: ""` (zero prefix pollution).
    """
    breaker_tok = _get_cold_breaker_tokens()
    ttl_sec = _get_cache_ttl_sec(model, default_family)
    if breaker_tok <= 0 or not is_turn_start:
        return False, "", False
    if _is_exempt_slash_command(prompt_text):
        return False, "", False
    if not _is_hard_cold_breaker_enabled(model, default_family):
        return False, "", False
    if eff < breaker_tok or idle_sec < ttl_sec:
        return False, "", False

    # Grace window right after an explicit bypass within the current turn before transcript flushes
    grace_until = float(st.get("cold_warm_grace_until") or 0.0)
    if grace_until > 0.0 and now <= grace_until:
        return False, "", True

    # Bypass #1: `!` prefix on user's prompt
    p_clean = str(prompt_text or "").lstrip()
    if p_clean.startswith("!"):
        st["cold_bypass_until"] = 0.0
        st["cold_warm_grace_until"] = now + min(ttl_sec, 45.0)
        return False, "", True

    # Bypass #2: 2nd submit within 120s window
    bypass_until = float(st.get("cold_bypass_until") or 0.0)
    armed_at = float(st.get("cold_bypass_armed_at") or 0.0)
    if bypass_until > 0.0 and armed_at <= now <= bypass_until:
        st["cold_bypass_until"] = 0.0
        st["cold_warm_grace_until"] = now + min(ttl_sec, 45.0)
        return False, "", True

    # Trip circuit breaker: open 120s 2nd-submit bypass window
    st["cold_bypass_armed_at"] = now
    st["cold_bypass_until"] = now + COLD_BYPASS_WINDOW_SEC
    idle_min = int(idle_sec // 60)
    idle_rem = int(idle_sec % 60)
    idle_fmt = ("%dm%02ds" % (idle_min, idle_rem)) if idle_min > 0 else ("%ds" % idle_rem)
    est_usd = _estimate_cold_cost_usd(eff)
    has_prompt = bool(_clean_pending_prompt(prompt_text))
    resume_cta = (
        "open a **New Chat** and send `.` (or `tiep`) to auto-run your saved prompt + full context (~$0.02)"
        if has_prompt
        else "open a **New Chat** (~$0.02, auto-resumes `session_handoff.ir`)"
    )
    msg = (
        "[MemIR-MCP Cold-Cache Circuit Breaker] Paused before sending %s cold tokens (idle %s >= %ds cache TTL). "
        "Sending a turn here costs ~$%.2f+ in cache-miss input tokens. "
        "Your prompt & active context were saved locally to `session_handoff.ir` ($0.00): %s, "
        "or **re-submit within %ds** (or prefix `!`) to stay in this chat."
        % (_fmt_k(eff), idle_fmt, int(ttl_sec), est_usd, resume_cta, int(COLD_BYPASS_WINDOW_SEC))
    )
    return True, msg, False


def evaluate_cold_soft_warning(st, eff, idle_sec, last_step_idx, is_turn_start=True, model=None, default_family=""):
    """Gemini/unknown soft tier: 0-token UI warning (never blocks unless hard-breaker is explicitly enabled).

    Never blocks. Disabled for Claude (single 1h tier) and when the user set an explicit TTL.
    """
    if not is_turn_start:
        return ""
    breaker_tok = _get_cold_breaker_tokens()
    if breaker_tok <= 0 or eff < breaker_tok:
        return ""
    if _explicit_cache_ttl_sec() is not None or _model_family(model) == "claude":
        return ""
    hard_ttl = _get_cache_ttl_sec(model, default_family)
    hard_enabled = _is_hard_cold_breaker_enabled(model, default_family)
    if idle_sec < COLD_SOFT_WARN_SEC:
        return ""
    if hard_enabled and idle_sec >= hard_ttl:
        return ""
    tier = "high" if idle_sec >= hard_ttl else "soft"
    key = "%s:%d" % (tier, int(last_step_idx))
    if st.get("cold_soft_warn_key") == key:
        return ""
    st["cold_soft_warn_key"] = key
    if tier == "high":
        return (
            "**Idle Cache Risk** (`%s` context, idle `%s` >= `%s`): Gemini implicit cache may be cold "
            "(~$%.2f if cache misses; handoff auto-saved to `session_handoff.ir`). Open a **New Chat** anytime "
            "or continue cleanly here."
            % (_fmt_k(eff), _fmt_dur(idle_sec), _fmt_dur(hard_ttl), _estimate_cold_cost_usd(eff))
        )
    tail_note = (
        "Hard pause at `%s` idle." % _fmt_dur(hard_ttl)
        if hard_enabled
        else "Handoff auto-saved at `%s` idle (non-blocking; pass `--hard-cold-breaker` to hard-pause)." % _fmt_dur(hard_ttl)
    )
    return (
        "**Idle Cache Risk** (`%s` context, idle `%s`): Gemini implicit prompt cache is best-effort, so this turn "
        "may re-send the prompt uncached (~$%.2f). If the reply shows `cache_read=0`, open a **New Chat** "
        "(auto-resumes `session_handoff.ir`). %s"
        % (_fmt_k(eff), _fmt_dur(idle_sec), _estimate_cold_cost_usd(eff), tail_note)
    )


# ---------------------------------------------------------------------------
# Item C: Detached Single-Instance Warm-Compact TTL Watcher (Invariant #6)
# ---------------------------------------------------------------------------

def _is_pid_alive(pid):
    """Cross-platform alive check that NEVER calls `os.kill(pid, 0)` on Windows."""
    try:
        pid_i = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid_i <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_i)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == 259  # STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    else:
        try:
            os.kill(pid_i, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


def _ensure_ttl_watcher(state_path, st, now, model=None, default_family=""):
    """Spawn a detached single-instance `--watch-ttl` process with zero inherited stdio handles."""
    if not _is_ttl_toast_enabled():
        return False
    ttl_sec = _get_cache_ttl_sec(model, default_family)
    cur_pid = int(st.get("watcher_pid") or 0)
    spawn_ts = float(st.get("watcher_spawn_ts") or 0.0)
    if cur_pid > 0 and (now - spawn_ts) < (ttl_sec + 30.0) and _is_pid_alive(cur_pid):
        return False

    cmd = [sys.executable, "-u", os.path.abspath(__file__)]
    if _CLI_OVERRIDES.get("cache_ttl") is not None:
        cmd.extend(["--cache-ttl", str(int(round(float(_CLI_OVERRIDES["cache_ttl"]))))])
    cmd.extend(["--watch-ttl", os.path.abspath(state_path)])
    popen_kw = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        popen_kw["creationflags"] = flags
    else:
        popen_kw["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kw)
        st["watcher_pid"] = int(proc.pid)
        st["watcher_spawn_ts"] = float(now)
        st["cache_ttl_sec"] = float(ttl_sec)
        _save_state(state_path, st)
        return True
    except OSError:
        return False


def _send_os_toast(title, message):
    """Best-effort non-blocking native desktop notification (`timeout <= 3s`, no console flash)."""
    if (os.environ.get("CODEMODE_TOAST_DRY_RUN") or "").strip() == "1":
        return True
    clean_title = re.sub(r"[\"'`\r\n]+", " ", str(title or "MemIR-MCP Cache Guard")).strip()[:64]
    clean_msg = re.sub(r"[\"'`\r\n]+", " ", str(message or "")).strip()[:200]
    try:
        if os.name == "nt":
            ps_bin = shutil.which("powershell.exe") or shutil.which("powershell")
            if not ps_bin:
                return False
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "Add-Type -AssemblyName System.Drawing; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Warning; "
                "$n.BalloonTipTitle = '%s'; "
                "$n.BalloonTipText = '%s'; "
                "$n.Visible = $true; "
                "$n.ShowBalloonTip(3000); "
                "Start-Sleep -Milliseconds 1200; "
                "$n.Dispose()"
            ) % (clean_title, clean_msg)
            subprocess.run(
                [ps_bin, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                timeout=3.0,
            )
            return True
        if sys.platform == "darwin":
            osa = shutil.which("osascript")
            if not osa:
                return False
            script = 'display notification "%s" with title "%s"' % (clean_msg, clean_title)
            subprocess.run(
                [osa, "-e", script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            return True
        ns = shutil.which("notify-send")
        if ns:
            subprocess.run(
                [ns, clean_title, clean_msg],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            return True
    except Exception:
        return False
    return False


def _compute_watcher_delay(ttl_sec):
    raw_lead = (os.environ.get("CODEMODE_WATCHER_LEAD_SECONDS") or "").strip()
    lead_sec = WATCHER_LEAD_DEFAULT_SEC
    if raw_lead:
        try:
            lead_sec = max(0.0, float(raw_lead))
        except ValueError:
            pass
    if ttl_sec < 40.0:
        # Short mock TTL support for fast regression tests (< 2s)
        if raw_lead and 0.0 < lead_sec < ttl_sec:
            return max(0.05, ttl_sec - lead_sec)
        return max(0.10, ttl_sec * 0.4)
    return max(30.0, ttl_sec - lead_sec)


def run_ttl_watcher(state_path):
    """Detached single-instance loop: wakes ~90s before TTL expiry to pre-save handoff & fire OS toast."""
    if not state_path or not os.path.isfile(state_path):
        return 0
    my_pid = os.getpid()
    st_init = _load_state(state_path)
    if (
        _CLI_OVERRIDES.get("cache_ttl") is None
        and not (os.environ.get("CODEMODE_CACHE_TTL_SECONDS") or "").strip()
        and isinstance(st_init.get("cache_ttl_sec"), (int, float))
        and st_init["cache_ttl_sec"] > 0
    ):
        ttl_sec = max(1.0, float(st_init["cache_ttl_sec"]))
    else:
        ttl_sec = _get_cache_ttl_sec()
    delay_sec = _compute_watcher_delay(ttl_sec)
    poll_slice = 0.12 if ttl_sec < 10.0 else 4.0

    for _ in range(400):
        st = _load_state(state_path)
        if not st:
            return 0
        owner_pid = int(st.get("watcher_pid") or 0)
        if owner_pid not in (0, my_pid) and _is_pid_alive(owner_pid):
            return 0

        eff = int(st.get("last_effective_context") or 0)
        if eff < WATCHER_COMPACT_EXIT_TOKENS:
            return 0

        act_ts = float(st.get("last_activity_ts") or 0.0)
        if act_ts <= 0.0:
            return 0
        if float(st.get("last_toast_activity_ts") or 0.0) == act_ts:
            return 0

        now = time.time()
        if now >= act_ts + ttl_sec:
            return 0

        target_ts = act_ts + delay_sec
        rem = target_ts - now
        if rem > 0.03:
            time.sleep(min(rem, poll_slice))
            continue

        # Re-read state right before firing in case a new step or /compact just landed
        st = _load_state(state_path)
        if not st:
            return 0
        eff = int(st.get("last_effective_context") or 0)
        act_ts2 = float(st.get("last_activity_ts") or 0.0)
        now2 = time.time()
        if eff < WATCHER_COMPACT_EXIT_TOKENS or now2 >= act_ts2 + ttl_sec:
            return 0
        if act_ts2 > act_ts + 0.05:
            continue
        if float(st.get("last_toast_activity_ts") or 0.0) == act_ts2:
            return 0
        if eff < WATCHER_MIN_CTX_TOKENS:
            return 0

        tp = st.get("transcript_path")
        ws_dir = st.get("workspace_dir")
        ro = bool(st.get("readonly", False))
        if tp and ws_dir and os.path.isfile(tp) and os.path.isdir(ws_dir):
            parsed = read_transcript_tail(tp)
            write_session_handoff(parsed, ws_dir, eff=eff, now_ts=now2, readonly=ro)

        st["last_toast_activity_ts"] = act_ts2
        st["watcher_pid"] = 0
        _save_state(state_path, st)

        rem_ttl = max(1, int(round((act_ts2 + ttl_sec) - now2)))
        _send_os_toast(
            "MemIR-MCP Cache Guard",
            "%s context expires in ~%ds! Run Warm /compact now (~$0.12) or open New Chat later (handoff saved)."
            % (_fmt_k(eff), rem_ttl),
        )
        return 0
    return 0


# ---------------------------------------------------------------------------
# Antigravity Lifecycle Handlers (`PreInvocation`, `Stop`, `PreToolUse`)
# ---------------------------------------------------------------------------

def handle_pre_invocation(payload, now_ts=None):
    """Process Antigravity `PreInvocation` hook strictly obeying the Zero Double-Cache-Bust invariant."""
    if not isinstance(payload, dict):
        return {}
    if (os.environ.get("CODEMODE_DOCTOR_PROBE") or "").strip() == "1":
        return {}
    tp = payload.get("transcriptPath")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return {}

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = read_transcript_tail(tp)
    steps = parsed["steps"]
    if not steps:
        file_size = int(parsed.get("file_size") or 0)
        state_path = _state_file_path(payload, tp)
        st = _load_state(state_path)
        if file_size > SCHEMA_DRIFT_MIN_BYTES:
            if not st.get("warned_schema_drift") and st.get("last_seen_step") is None:
                st["warned_schema_drift"] = True
                st["transcript_path"] = tp
                st["last_activity_ts"] = now
                _save_state(state_path, st)
                md = (
                    "**[CodeMode Context Guard]**\n"
                    "- **Transcript Schema Drift** (`%s`, `0` model steps parsed from tail): "
                    "host transcript format may have changed, so token/cache thresholds are inactive "
                    "(non-blocking fail-open). Run `/codemode-setup` or check for a MemIR-MCP update."
                    % _fmt_bytes_short(file_size)
                )
                return {
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": "",
                                "metadata": {"user_markdown": md},
                            }
                        }
                    ]
                }
            return {}
        # Turn-0 2-phase Subagent Gate / Main Chat Startup Fallback (zero cache-bust because len(steps) == 0)
        ws_dir = _resolve_effective_workspace(payload, parsed=parsed)
        try:
            import session_start as _ss

            origin = _ss.classify_session_origin(payload, ws_dir)
            if origin == "subagent":
                if st.get("is_subagent") is not True:
                    st["is_subagent"] = True
                    st["transcript_path"] = tp
                    _save_state(state_path, st)
                return {}
            if origin == "main" and ws_dir and not st.get("startup_injected"):
                snap = _ss.build_snapshot(ws_dir, include_handoff=True, now_ts=now)
                st["startup_injected"] = True
                st["is_subagent"] = False
                st["transcript_path"] = tp
                st["workspace_dir"] = ws_dir
                _save_state(state_path, st)
                if snap:
                    return {"injectSteps": [{"systemMessage": {"systemMessage": snap}}]}
        except Exception:
            pass
        return {}

    last = steps[-1]
    eff = int(last["effective_context"])
    last_step_idx = int(last["step_index"])
    last_ts = last.get("created_at_ts")
    last_cache_read = int(last.get("cache_read_tokens") or 0)
    state_path = _state_file_path(payload, tp)
    st = _load_state(state_path)
    last_model = _last_model(steps) or str(st.get("last_model") or "") or _extract_payload_model(payload)
    ttl_sec = _get_cache_ttl_sec(last_model)
    if last_ts is None:
        last_ts = st.get("last_activity_ts")
    idle_sec = (now - float(last_ts)) if (last_ts is not None and now >= float(last_ts)) else 0.0

    prev_eff = int(st.get("last_seen_eff") or 0)
    prev_step_idx = int(steps[-2]["step_index"]) if len(steps) >= 2 else None
    already_restored_from_prev_high = (
        prev_step_idx is not None
        and st.get("compact_restored_from_high_step") is not None
        and int(st.get("compact_restored_from_high_step")) == prev_step_idx
    )
    if prev_eff == 0 and len(steps) >= 2 and not already_restored_from_prev_high:
        prev_eff = int(steps[-2]["effective_context"])

    # Detect /compact either via token drop or explicit post-high-context compaction marker
    drop_detected = (
        not already_restored_from_prev_high
        and prev_eff >= COMPACT_PREV_MIN_CTX
        and eff <= int(prev_eff * COMPACT_DROP_RATIO)
        and (prev_eff - eff) >= COMPACT_DROP_MIN_DELTA
        and st.get("compact_restored_step") != last_step_idx
    )
    marker_detected = (
        parsed["compact_marker_after_last"]
        and eff >= COMPACT_PREV_MIN_CTX
        and st.get("compact_restored_from_high_step") != last_step_idx
    )

    ws_dir = _resolve_effective_workspace(payload, parsed=parsed, fallback_ws=st.get("workspace_dir"))
    readonly = _is_readonly_mode()

    if drop_detected or marker_detected:
        # Reset all debounces & bump runtime compact epoch (outside repo)
        st["warned_120k_hogs"] = False
        st["warned_155k"] = False
        st["warned_220k"] = False
        st["last_hog_spike_step"] = -1
        st["last_ttl_warn_key"] = ""
        st["last_serial_warn_step"] = -1
        st["last_edit_warn_step"] = -1
        st["swarm_ask_ts"] = 0.0
        st["swarm_ask_step"] = -1
        st["gui_ask_ts"] = 0.0
        st["gui_ask_step"] = -1
        st["cold_bypass_until"] = 0.0
        st["cold_warm_grace_until"] = 0.0
        st["delegate_hint_band"] = ""
        _clear_swarm_claim(state_path)
        _clear_gui_claim(state_path)
        if marker_detected:
            st["compact_restored_from_high_step"] = last_step_idx
            st["last_seen_eff"] = 0
            st["last_effective_context"] = 0
        else:
            st["compact_restored_step"] = last_step_idx
            st["compact_restored_from_high_step"] = None
            st["last_seen_eff"] = eff
            st["last_effective_context"] = eff
        st["last_seen_step"] = last_step_idx
        st["last_activity_ts"] = now
        _save_state(state_path, st)
        _bump_compact_epoch(now)

        restore_msg = _build_post_compact_restore(ws_dir, max_bytes=None, parsed=parsed, now_ts=now)
        ui_note = (
            "**[CodeMode Context Guard]** Detected `/compact` — restored in-place MemIR state & session handoff "
            "(`%d B`, 1-shot on fresh prefix) so you can continue directly in this chat." % len(restore_msg.encode("utf-8"))
        )
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": restore_msg,
                        "metadata": {"user_markdown": ui_note},
                    }
                }
            ]
        }

    # --- Item B: Cold-Cache Circuit Breaker (Turn start only: invocationNum == 0 or omitted) ---
    raw_inv = payload.get("invocationNum")
    try:
        is_turn_start = True if raw_inv is None else (int(raw_inv) == 0)
    except (TypeError, ValueError):
        is_turn_start = True
    prompt_text = str(payload.get("lastUserInput") or payload.get("prompt") or "")

    # Pre-save fresh session_handoff.ir on explicit `/compact` before compaction starts (never blocks!)
    if (
        is_turn_start
        and ws_dir
        and prompt_text.strip().lower().startswith("/compact")
        and not _is_side_or_btw_turn(payload, tp, parsed, st=st)
    ):
        write_session_handoff(
            parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly, pending_prompt="", session_id=_transcript_sid(tp)
        )
        st["last_handoff_ts"] = now

    should_block, block_msg, _bypassed = evaluate_cold_breaker(
        st,
        eff=eff,
        idle_sec=idle_sec,
        now=now,
        prompt_text=prompt_text,
        is_turn_start=is_turn_start,
        model=last_model,
    )
    if should_block:
        if ws_dir:
            write_session_handoff(
                parsed,
                ws_dir,
                eff=eff,
                now_ts=now,
                readonly=readonly,
                pending_prompt=prompt_text,
                session_id=_transcript_sid(tp),
            )
            st["last_handoff_ts"] = now
        if _clean_pending_prompt(prompt_text):
            _copy_to_clipboard_best_effort(prompt_text)
        st["last_seen_eff"] = eff
        st["last_seen_step"] = last_step_idx
        st["last_effective_context"] = eff
        st["workspace_dir"] = ws_dir or ""
        st["transcript_path"] = tp
        st["readonly"] = readonly
        st["cache_ttl_sec"] = float(ttl_sec)
        st["last_model"] = last_model
        _save_state(state_path, st)
        return {
            "injectSteps": [{"errorMessage": {"userMessage": block_msg}}],
            "terminationBehavior": "terminate",
        }

    # If user bypassed in the old tab (`!` or 2nd-submit), clear any @pending_prompt from session_handoff.ir
    if _bypassed and ws_dir:
        write_session_handoff(
            parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly, pending_prompt="", session_id=_transcript_sid(tp)
        )
        st["last_handoff_ts"] = now

    # --- Normal step path (including after `!` or 2nd-submit bypass): systemMessage MUST ALWAYS be "" ---
    alerts = []

    # 0a. Gemini/unknown soft tier: 0-token warning + auto pre-save handoff at >= hard TTL (never terminates)
    soft_msg = evaluate_cold_soft_warning(
        st, eff=eff, idle_sec=idle_sec, last_step_idx=last_step_idx, is_turn_start=is_turn_start, model=last_model
    )
    if soft_msg:
        alerts.append(soft_msg)
        if (
            ws_dir
            and idle_sec >= ttl_sec
            and not _is_side_or_btw_turn(payload, tp, parsed, st=st)
            and not _should_preserve_main_handoff(ws_dir, tp, eff, steps, readonly=readonly, now_ts=now, parsed=parsed)
        ):
            write_session_handoff(
                parsed,
                ws_dir,
                eff=eff,
                now_ts=now,
                readonly=readonly,
                pending_prompt="",
                session_id=_transcript_sid(tp),
            )
            st["last_handoff_ts"] = now

    # 0b. Model switch (last two model steps differ, or payload model differs from last step model)
    if eff >= MODEL_SWITCH_WARN_MIN_CTX:
        payload_model = ""
        for mk in ("model", "modelName", "modelId"):
            if isinstance(payload.get(mk), str) and payload.get(mk).strip():
                payload_model = payload.get(mk).strip()
                break
        step_models = [s.get("model") for s in steps if s.get("model")]
        sw_key = ""
        if payload_model and last_model and _norm_model(payload_model) != _norm_model(last_model):
            sw_key = "p:%d:%s" % (last_step_idx, _norm_model(payload_model))
        elif len(step_models) >= 2 and _norm_model(step_models[-1]) != _norm_model(step_models[-2]):
            sw_key = "s:%d" % last_step_idx
        if sw_key and st.get("model_switch_warn_key") != sw_key:
            st["model_switch_warn_key"] = sw_key
            alerts.append(
                "**Model Switch** at `%s` context: the new model has no warm prefix cache and will re-send the "
                "full prompt uncached (~$%.2f). Consider a **New Chat** (auto-resumes `session_handoff.ir`)."
                % (_fmt_k(eff), _estimate_cold_cost_usd(eff))
            )

    # 0c. Previous turn wrote Antigravity config/plugin/MCP files -> next turn re-reads prompt uncached
    if is_turn_start and eff >= CONFIG_WRITE_WARN_MIN_CTX and st.get("config_write_warn_step") != last_step_idx:
        if _prev_turn_wrote_config(steps):
            st["config_write_warn_step"] = last_step_idx
            alerts.append(
                "**Config Changed** (`%s` context): the previous turn wrote Antigravity config/plugin/MCP files, "
                "so this turn re-reads the full prompt uncached. Open a **New Chat** if context is large "
                "(auto-resumes `session_handoff.ir`)." % _fmt_k(eff)
            )

    # 1. Cold-Cache / TTL Cliff detection (evaluated first so delegate hint stays quiet when cold)
    cliff_sec = max(COLD_CACHE_IDLE_SEC, ttl_sec * 0.9)
    cold_miss = eff >= COLD_CACHE_MIN_CTX and last_cache_read == 0
    ttl_cliff = eff >= COLD_CACHE_MIN_CTX and idle_sec >= cliff_sec and not soft_msg

    # 0d. Long mid-turn tool loop at warm high context -> Warm /compact in-place or warm subagent reuse (never blocks)
    delegate_msg = evaluate_delegate_hint(
        st,
        eff,
        last_step_idx,
        steps,
        last_cache_read,
        is_turn_start=is_turn_start,
        current_turn=parsed.get("current_turn"),
        cache_cold_or_cliff=bool(soft_msg or _bypassed or cold_miss or ttl_cliff),
        readonly=readonly,
    )
    if delegate_msg:
        alerts.append(delegate_msg)
    if cold_miss or ttl_cliff:
        ttl_bucket = "miss:%d" % last_step_idx if cold_miss else "idle:%d:%d" % (last_step_idx, int(idle_sec // 300))
        if st.get("last_ttl_warn_key") != ttl_bucket:
            st["last_ttl_warn_key"] = ttl_bucket
            if cold_miss:
                alerts.append(
                    "**Cold-Cache Miss** at `%s` context (`cache_read=0`). Open a **New Chat** (auto-resumes `session_handoff.ir`) or run `/compact` now while cache is newly warmed."
                    % _fmt_k(eff)
                )
            else:
                alerts.append(
                    "**Cache TTL Cliff** (`%s` context, idle `%ds >= %ds` of `%ds` TTL). Prefix cache is about to expire — run `/compact` immediately while still warm (or open **New Chat** if already cold)."
                    % (_fmt_k(eff), int(idle_sec), int(cliff_sec), int(ttl_sec))
                )

    # 2. Tiered effective_context thresholds (155K warm compact, 220K high cache tax)
    if eff >= HIGH_TAX_THRESHOLD:
        if not st.get("warned_220k"):
            st["warned_220k"] = True
            st["warned_155k"] = True
            alerts.append(
                "**High Cache-Tax Zone (`%s >= 220K`):** Each tool round-trip now carries heavy cache-read tax and a >5m pause or `/swarm` risks `$0.70-$1.30` per miss. Recommend `/compact` immediately."
                % _fmt_k(eff)
            )
    elif eff >= WARM_COMPACT_THRESHOLD:
        if not st.get("warned_155k"):
            st["warned_155k"] = True
            alerts.append(
                "**Warm Compact Zone (`%s >= 155K`):** Good point to run `/compact` after closing the current sub-task (warm compact `~$0.024`; `.memir/checkpoint.ir` preserves active state)."
                % _fmt_k(eff)
            )

    # 3. Sequential single-read streak (>= 4 single-read steps; parallel read_file xN is valid!)
    last_serial_warn = int(st.get("last_serial_warn_step", -1))
    if last_serial_warn < 0 or last_step_idx < last_serial_warn or (last_step_idx - last_serial_warn) >= NUDGE_COOLDOWN_STEPS:
        read_streak = _count_trailing_streak(steps, _is_single_narrow_read_step)
        if read_streak >= SERIAL_READ_STREAK and not _is_small_repo(ws_dir):
            st["last_serial_warn_step"] = last_step_idx
            alerts.append(
                "**Serial Read Streak (`%d` single-read steps in a row):** Batch next reads with `cm_read(op=\"map\", pattern=\"impact:<sym>\")` + `cm_read(op=\"slices\", ranges=[...])` (static read-only, Plan-safe)."
                % read_streak
            )

    # 4. Scattered edit_file streak (>= 3 single edit_file steps, non-readonly only)
    if not readonly:
        last_edit_warn = int(st.get("last_edit_warn_step", -1))
        if last_edit_warn < 0 or last_step_idx < last_edit_warn or (last_step_idx - last_edit_warn) >= NUDGE_COOLDOWN_STEPS:
            edit_streak = _count_trailing_streak(steps, _is_single_edit_step)
            if edit_streak >= SCATTERED_EDIT_STREAK:
                st["last_edit_warn_step"] = last_step_idx
                alerts.append(
                    "**Scattered `edit_file` Streak (`%d` steps):** Batch multi-hunk/multi-file edits + `verify` into 1 `py_exec` `apply_edits([...], verify=...)` call to cut output tokens."
                    % edit_streak
                )

    # 4b. Repeated raw `read_file` on the same >800-line file (3rd+ time, once per file per session)
    reread_alerts = _evaluate_large_file_reread_alerts(st, steps, ws_dir=ws_dir)
    if reread_alerts:
        alerts.extend(reread_alerts)

    # 5. 0-token Top Context-Hog surfacing (spike card, >=120K milestone card, or attached to active cards)
    hog_info = summarize_recent_file_hogs(steps, ws_dir=ws_dir, top_n=3)
    top_hogs = hog_info["top_files"]
    spike = hog_info["latest_spike"]
    added_hog_alert = False
    if spike and int(st.get("last_hog_spike_step", -1)) != last_step_idx:
        st["last_hog_spike_step"] = last_step_idx
        spike_list = ", ".join("`%s`" % fp for fp in spike["files"])
        alerts.append(
            "**Context Spike (`+%s` -> `%s`):** %s expanded context sharply in 1 step — prefer `cm_read(op=\"slices\", ranges=[...])` over full `read_file` (run `/codemode-audit` for full breakdown)."
            % (_fmt_k(spike["delta_tokens"]), _fmt_k(eff), spike_list)
        )
        added_hog_alert = True

    if (
        not added_hog_alert
        and eff >= HOG_AUDIT_MIN_CTX
        and not st.get("warned_120k_hogs")
        and top_hogs
        and (
            top_hogs[0]["attributed_tokens"] >= HOG_AUDIT_MIN_FILE_TOKENS
            or any(h["raw_reads"] >= 2 and h["attributed_tokens"] >= HOG_ATTACH_MIN_FILE_TOKENS for h in top_hogs)
        )
    ):
        st["warned_120k_hogs"] = True
        if not alerts:
            badges = ", ".join(_format_hog_badge(h) for h in top_hogs)
            alerts.append(
                "**Context Audit (`%s >= 120K`)** — top files in window: %s. Batch reads via `cm_read` or run `/codemode-audit` for quota & cache TTL details."
                % (_fmt_k(eff), badges)
            )
            added_hog_alert = True

    if alerts and not added_hog_alert and top_hogs:
        qualifying = [
            h for h in top_hogs if h["attributed_tokens"] >= HOG_ATTACH_MIN_FILE_TOKENS or h["raw_reads"] >= 2
        ]
        if qualifying:
            badges = ", ".join(_format_hog_badge(h) for h in qualifying[:3])
            alerts.append("**Top Context Hogs:** %s (run `/codemode-audit` for full breakdown)." % badges)

    # Throttled local handoff snapshot (>= 100K, max once per 25s; skipped on `/btw` or subagents)
    is_side_turn = _is_side_or_btw_turn(payload, tp, parsed, st=st)
    if (
        ws_dir
        and eff >= HANDOFF_MIN_CTX_TOKENS
        and not is_side_turn
        and not _should_preserve_main_handoff(ws_dir, tp, eff, steps, readonly=readonly, now_ts=now, parsed=parsed)
    ):
        last_ho = float(st.get("last_handoff_ts") or 0.0)
        if (now - last_ho) >= HANDOFF_THROTTLE_SEC:
            write_session_handoff(
                parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly, session_id=_transcript_sid(tp)
            )
            st["last_handoff_ts"] = now

    always_hud = _is_always_hud_enabled()
    hud_line = ""
    if always_hud:
        prev_step_eff = int(steps[-2].get("effective_context") or 0) if len(steps) >= 2 else 0
        mid_jump = len(steps) >= 2 and (eff - prev_step_eff) >= HUD_MID_TURN_DELTA_TOKENS
        if alerts or is_turn_start or (mid_jump and int(st.get("last_hud_step", -1)) != last_step_idx):
            st["last_hud_step"] = last_step_idx
            hud_line = _build_always_on_hud_line(steps, eff, idle_sec, ttl_sec, last_model, top_hogs)

    st["last_seen_eff"] = eff
    st["last_seen_step"] = last_step_idx
    st["last_activity_ts"] = now
    st["last_effective_context"] = eff
    st["workspace_dir"] = ws_dir or ""
    st["transcript_path"] = tp
    st["readonly"] = readonly
    st["cache_ttl_sec"] = float(ttl_sec)
    st["last_model"] = last_model
    _save_state(state_path, st)

    if eff >= WATCHER_MIN_CTX_TOKENS and not is_side_turn:
        _ensure_ttl_watcher(state_path, st, now, model=last_model)

    if not alerts and not hud_line:
        return {}

    if alerts and hud_line:
        md = hud_line + "\n" + "\n".join("- " + a for a in alerts)
    elif hud_line:
        md = hud_line
    else:
        md = "**[CodeMode Context Guard]**\n" + "\n".join("- " + a for a in alerts)
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "",
                    "metadata": {"user_markdown": md},
                }
            }
        ]
    }


def _sync_existing_checkpoint_from_stop(ws_dir, steps, now_ts):
    """Keep existing `.memir/checkpoint.ir` fresh after native edit_file/write_file turns (0 new files on clean repos)."""
    if not ws_dir or not steps:
        return False
    ckpt_path = os.path.join(ws_dir, ".memir", "checkpoint.ir")
    if not os.path.isfile(ckpt_path) or os.path.islink(ckpt_path):
        return False
    last_turn = steps[-1].get("turn")
    edited = []
    seen = set()
    ws_real = os.path.normcase(os.path.realpath(os.path.abspath(ws_dir))).rstrip("\\/")
    for s in reversed(steps):
        if s.get("turn") != last_turn:
            break
        for tc in s.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or "").strip().lower()
            if name not in _WRITE_TOOL_NAMES and name not in ("edit", "multiedit", "write"):
                continue
            args = tc.get("args")
            if not isinstance(args, dict):
                continue
            raw_p = (
                args.get("Path")
                or args.get("TargetFile")
                or args.get("file_path")
                or args.get("path")
                or ""
            )
            if not isinstance(raw_p, str) or not raw_p.strip():
                continue
            p_str = raw_p.strip().strip('"').strip("'")
            if os.path.isabs(p_str):
                p_real = os.path.normcase(os.path.realpath(p_str))
                if not (p_real == ws_real or p_real.startswith(ws_real + os.sep)):
                    continue
                rel = os.path.relpath(p_str, ws_dir).replace("\\", "/")
            else:
                rel = p_str.replace("\\", "/").lstrip("./")
            if not rel or rel.startswith("..") or rel.startswith(".memir/"):
                continue
            if rel not in seen:
                seen.add(rel)
                edited.append(rel)
    if not edited:
        return False
    try:
        with open(ckpt_path, "r", encoding="utf-8", errors="replace") as fh:
            old_txt = fh.read(4096)
    except OSError:
        return False
    old_lines = old_txt.splitlines()
    old_edited = []
    verify_line = ""
    old_ts = None
    if old_lines:
        m_ts = _CKPT_ISO_RE.search(old_lines[0])
        if m_ts:
            old_ts = _parse_iso_ts(m_ts.group(1))
    in_edited = False
    for ln in old_lines:
        s = ln.strip()
        if s == "@edited":
            in_edited = True
            continue
        if s.startswith("@verify "):
            in_edited = False
            if old_ts is None or max(0.0, float(now_ts) - old_ts) <= CHECKPOINT_MAX_AGE_SEC:
                verify_line = s
            continue
        if s.startswith("@"):
            in_edited = False
            continue
        if in_edited and s:
            old_edited.append(s)
    merged = list(edited)
    for item in old_edited:
        if item not in seen:
            seen.add(item)
            merged.append(item)
        if len(merged) >= 12:
            break
    ts_str = datetime.fromtimestamp(float(now_ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out_lines = ["@ckpt ts=%s" % ts_str, "@edited"] + merged[:12]
    if verify_line:
        out_lines.append(verify_line)
    body = redact_secrets("\n".join(out_lines)).encode("ascii", errors="replace").decode("ascii") + "\n"
    if len(body.encode("utf-8")) > 1200:
        body = _slice_utf8_clean(body, 1199).rstrip() + "\n"
    _atomic_write_text(ckpt_path, body)
    return True


def handle_stop(payload, now_ts=None):
    """Process Antigravity `Stop` hook: finalize `session_handoff.ir` and arm Warm-Compact TTL watcher."""
    if not isinstance(payload, dict):
        return {"decision": "allow"}
    if (os.environ.get("CODEMODE_DOCTOR_PROBE") or "").strip() == "1":
        return {"decision": "allow"}
    if str(payload.get("terminationReason") or "").strip().upper() == "TERMINAL_CUSTOM_HOOK":
        return {"decision": "allow"}
    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return {"decision": "allow"}

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = read_transcript_tail(tp)
    steps = parsed["steps"]
    eff = int(steps[-1]["effective_context"]) if steps else 0
    state_path = _state_file_path(payload, tp)
    st = _load_state(state_path)
    ws_dir = _resolve_effective_workspace(payload, parsed=parsed, fallback_ws=st.get("workspace_dir"))
    readonly = _is_readonly_mode()

    is_side_turn = _is_side_or_btw_turn(payload, tp, parsed, st=st)
    if (
        ws_dir
        and (steps or parsed.get("user_prompts") or parsed.get("last_assistant_text"))
        and not is_side_turn
        and not _should_preserve_main_handoff(ws_dir, tp, eff, steps, readonly=readonly, now_ts=now, parsed=parsed)
    ):
        write_session_handoff(
            parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly, session_id=_transcript_sid(tp)
        )
        st["last_handoff_ts"] = now

    if ws_dir and steps and not readonly and not is_side_turn:
        _sync_existing_checkpoint_from_stop(ws_dir, steps, now)

    if steps:
        last_model = _extract_payload_model(payload) or _last_model(steps) or str(st.get("last_model") or "")
        st["last_activity_ts"] = now
        st["last_effective_context"] = eff
        st["workspace_dir"] = ws_dir or ""
        st["transcript_path"] = tp
        st["readonly"] = readonly
        st["last_model"] = last_model
        st["cache_ttl_sec"] = float(_get_cache_ttl_sec(last_model))
        _save_state(state_path, st)
        if eff >= WATCHER_MIN_CTX_TOKENS and not is_side_turn:
            _ensure_ttl_watcher(state_path, st, now, model=last_model)

    prune_stale_guard_state(os.path.dirname(state_path), now_ts=now)
    prune_stale_handoffs(now_ts=now)
    return {"decision": "allow"}


def _swarm_claim_path(state_path):
    return state_path + ".swarm_claim"


def _gui_claim_path(state_path):
    return state_path + ".gui_claim"


def _clear_claim_file(claim_path):
    try:
        if os.path.exists(claim_path):
            os.unlink(claim_path)
    except OSError:
        pass


def _clear_swarm_claim(state_path):
    _clear_claim_file(_swarm_claim_path(state_path))


def _clear_gui_claim(state_path):
    _clear_claim_file(_gui_claim_path(state_path))


def _try_acquire_atomic_claim(claim_path, last_step_idx, now, debounce_sec, same_step_suppress=True):
    """Atomic cross-process `O_CREAT|O_EXCL` debounce claim."""
    parent = os.path.dirname(claim_path)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError:
            pass
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    payload_bytes = ("%d:%.6f\n" % (int(last_step_idx), float(now))).encode("utf-8")

    for _attempt in range(2):
        try:
            fd = os.open(claim_path, flags, 0o600)
            try:
                os.write(fd, payload_bytes)
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                with open(claim_path, "r", encoding="utf-8", errors="replace") as fh:
                    raw = fh.read(128).strip()
                parts = raw.split(":", 1)
                c_step = int(parts[0]) if len(parts) == 2 else -1
                c_ts = float(parts[1]) if len(parts) == 2 else os.path.getmtime(claim_path)
            except (OSError, ValueError):
                return False
            if (same_step_suppress and c_step == int(last_step_idx)) or (now - c_ts) < debounce_sec:
                return False
            try:
                os.unlink(claim_path)
            except OSError:
                return False
        except OSError:
            return False
    return False


def _try_acquire_swarm_ask_claim(state_path, last_step_idx, now):
    """Atomic cross-process O_CREAT|O_EXCL debounce claim so parallel `swarm x5` hooks only prompt once."""
    return _try_acquire_atomic_claim(_swarm_claim_path(state_path), last_step_idx, now, SWARM_DEBOUNCE_SEC)


def _try_acquire_gui_ask_claim(state_path, last_step_idx, now):
    """Atomic cross-process O_CREAT|O_EXCL 300s debounce claim so multi-step GUI bursts only prompt once."""
    return _try_acquire_atomic_claim(_gui_claim_path(state_path), last_step_idx, now, GUI_DEBOUNCE_SEC)


def handle_pre_tool_use(payload, now_ts=None):
    """Gate `swarm` launch (>=170K) and GUI/browser tools (>=120K) with `decision: 'ask'` and atomic debounce."""
    if not isinstance(payload, dict):
        return {}
    tc = payload.get("toolCall") or {}
    if not isinstance(tc, dict):
        return {}
    raw_name = str(tc.get("name") or tc.get("toolName") or tc.get("tool_name") or "").strip()
    raw_args = tc.get("args") if "args" in tc else tc.get("arguments")

    # Ultra-fast exit (<0.2ms, 0 disk reads) for all non-swarm / non-GUI tools
    is_swarm = raw_name == "swarm"
    is_gui = False if is_swarm else _is_gui_browser_tool(raw_name, raw_args)
    if not is_swarm and not is_gui:
        return {}

    args = _parse_maybe_json_dict(raw_args)
    if is_swarm:
        # Only gate `swarm` launch/dispatch — NEVER block swarm_wait, read_board, post_message, or status/kill
        action = str(_unquote_json_str(args.get("action") or "")).strip().lower()
        if action not in _SWARM_LAUNCH_ACTIONS:
            return {}

    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return {}

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = read_transcript_tail(tp)
    steps = parsed["steps"]
    if not steps:
        file_size = int(parsed.get("file_size") or 0)
        if file_size > SCHEMA_DRIFT_MIN_BYTES:
            state_path = _state_file_path(payload, tp)
            st = _load_state(state_path)
            if not st.get("warned_schema_drift") and st.get("last_seen_step") is None:
                st["warned_schema_drift"] = True
                st["transcript_path"] = tp
                st["last_activity_ts"] = now
                _save_state(state_path, st)
                md = (
                    "**[CodeMode Context Guard]**\n"
                    "- **Transcript Schema Drift** (`%s`, `0` model steps parsed from tail): "
                    "host transcript format may have changed, so token/cache thresholds are inactive "
                    "(non-blocking fail-open). Run `/codemode-setup` or check for a MemIR-MCP update."
                    % _fmt_bytes_short(file_size)
                )
                return {
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": "",
                                "metadata": {"user_markdown": md},
                            }
                        }
                    ]
                }
        return {}

    last = steps[-1]
    eff = int(last["effective_context"])
    last_step_idx = int(last["step_index"])
    last_ts = last.get("created_at_ts")
    idle_sec = (now - last_ts) if (last_ts is not None and now >= last_ts) else 0.0

    state_path = _state_file_path(payload, tp)
    st = _load_state(state_path)

    # Branch 1: GUI / Browser Isolation Gate (>= 120K, 300s atomic debounce)
    if is_gui:
        gui_gate_tok = _get_gui_gate_tokens()
        if gui_gate_tok <= 0 or eff < gui_gate_tok:
            return {}
        prev_gui_ts = float(st.get("gui_ask_ts") or 0.0)
        prev_gui_step = int(st.get("gui_ask_step", -1))
        if (prev_gui_step == last_step_idx and prev_gui_ts > 0.0) or (
            prev_gui_ts > 0.0 and (now - prev_gui_ts) < GUI_DEBOUNCE_SEC
        ):
            return {}
        if not _try_acquire_gui_ask_claim(state_path, last_step_idx, now):
            return {}

        st["gui_ask_ts"] = now
        st["gui_ask_step"] = last_step_idx
        _save_state(state_path, st)

        disp_name = raw_name
        if raw_name == "call_mcp_tool":
            srv = str(_unquote_json_str(args.get("ServerName") or args.get("server_name") or args.get("server") or "")).strip()
            tn = str(_unquote_json_str(args.get("ToolName") or args.get("tool_name") or args.get("tool") or "")).strip()
            disp_name = "%s:%s" % (srv, tn) if (srv and tn) else (srv or tn or raw_name)
        reason = (
            "Context is %s (>= %s GUI isolation gate). Multi-step GUI/browser automation (`%s`) re-bills "
            "heavy code context on every click/screenshot. Recommend opening a separate **New Chat** tab for "
            "browser testing or running `/compact` first, or Allow to proceed uninterrupted for the next 5m."
            % (_fmt_k(eff), _fmt_k(gui_gate_tok), disp_name)
        )
        return {"decision": "ask", "reason": reason}

    # Branch 2: `swarm` Launch Gate (>= 170K or >= 120K + >= 270s idle, 90s atomic debounce)
    high_ctx = eff >= SWARM_ASK_THRESHOLD
    cold_high = eff >= COLD_CACHE_MIN_CTX and idle_sec >= COLD_CACHE_IDLE_SEC
    if not (high_ctx or cold_high):
        return {}

    prev_ask_ts = float(st.get("swarm_ask_ts") or 0.0)
    prev_ask_step = int(st.get("swarm_ask_step", -1))

    if (prev_ask_step == last_step_idx and prev_ask_ts > 0.0) or (
        prev_ask_ts > 0.0 and (now - prev_ask_ts) < SWARM_DEBOUNCE_SEC
    ):
        return {}
    if not _try_acquire_swarm_ask_claim(state_path, last_step_idx, now):
        return {}

    st["swarm_ask_ts"] = now
    st["swarm_ask_step"] = last_step_idx
    _save_state(state_path, st)

    if high_ctx:
        reason = (
            "Coordinator context is %s (>= 170K). Running /swarm on heavy context charges cache-read tax on every "
            "swarm_wait/read_board poll. Recommend running /compact first (checkpoint auto-restores), or Allow to proceed."
            % _fmt_k(eff)
        )
    else:
        reason = (
            "Coordinator context is %s with %ds idle (>= 270s TTL cliff). Cache is likely cold — recommend /compact "
            "before launching /swarm, or Allow to proceed."
            % (_fmt_k(eff), int(idle_sec))
        )
    return {"decision": "ask", "reason": reason}


def _read_stdin_nonblocking(max_bytes=524288, timeout_sec=0.15):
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


def _apply_cli_overrides(argv):
    _CLI_OVERRIDES["cache_ttl"] = None
    _CLI_OVERRIDES["no_cold_breaker"] = "--no-cold-breaker" in argv
    _CLI_OVERRIDES["hard_cold_breaker"] = "--hard-cold-breaker" in argv
    _CLI_OVERRIDES["no_toast"] = "--no-toast" in argv
    if "--hud" in argv:
        _CLI_OVERRIDES["always_hud"] = True
    elif "--no-hud" in argv:
        _CLI_OVERRIDES["always_hud"] = False
    else:
        _CLI_OVERRIDES["always_hud"] = None
    for i, a in enumerate(argv):
        if a == "--cache-ttl" and i + 1 < len(argv):
            try:
                _CLI_OVERRIDES["cache_ttl"] = max(1, int(argv[i + 1]))
            except ValueError:
                pass
        elif a.startswith("--cache-ttl="):
            try:
                _CLI_OVERRIDES["cache_ttl"] = max(1, int(a.split("=", 1)[1]))
            except ValueError:
                pass


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    _apply_cli_overrides(args)

    if "--watch-ttl" in args:
        idx = args.index("--watch-ttl")
        if idx + 1 < len(args):
            return run_ttl_watcher(args[idx + 1])
        return 0

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        raw = _read_stdin_nonblocking()
        if not raw:
            sys.stdout.write("{}\n")
            return 0
        payload = json.loads(raw)
        ev = str(payload.get("hookEventName") or "").strip()
        if "--event" in args:
            idx = args.index("--event")
            if idx + 1 < len(args):
                ev = args[idx + 1].strip()
        if ev == "PreToolUse":
            resp = handle_pre_tool_use(payload)
        elif ev == "PreInvocation":
            resp = handle_pre_invocation(payload)
        elif ev == "Stop":
            resp = handle_stop(payload)
        else:
            resp = {}
        sys.stdout.write(json.dumps(resp or {}, ensure_ascii=False) + "\n")
        return 0
    except Exception:
        sys.stdout.write("{}\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
