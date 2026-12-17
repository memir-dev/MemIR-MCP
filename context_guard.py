#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Optional Antigravity Context & Cache Guard Hook for MemIR-MCP (0 external deps, Python 3.8+ stdlib).

Handles two Antigravity lifecycle events:
  - PreInvocation : O(1) tail-read of `transcriptPath` -> computes real `effective_context`
                    (`input_tokens + cache_read_tokens + cache_creation_tokens`), unwraps Eager & Lazy
                    `call_mcp_tool` calls, emits 0-token `metadata.user_markdown` alerts (`systemMessage: ""`
                    on 100% of normal steps -> zero double-cache-bust!), and performs a 1-shot post-`/compact`
                    checkpoint restore (`<= 1,500 B` from `.memir/memory.ir`, `.memir/checkpoint.ir`, `.memir/tasks/`).
  - PreToolUse    : High-context `ask` gate before launching `swarm` (`effective_context >= 170K` or
                    `>= 120K` with `>= 270s` idle TTL cliff) with 90s/batch debounce so `swarm x5` only prompts once.

Strict architectural boundaries:
  - Lives ONLY in the optional Antigravity hook layer; Core MCP (`server.py`, `worker.py`, `cm_helpers.py`, `memir/`)
    never reads `transcript.jsonl`.
  - Never writes inside the target repository (0 repo disk writes, safe under `--readonly`).
  - Fails open to `{}` on missing transcript or any unexpected error (<20ms target latency).
"""
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.parse

TAIL_READ_BYTES = 220 * 1024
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
    r"(?i)(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|bearer\s+[A-Za-z0-9._-]{12,}|"
    r"sk-[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_-]{20,})"
)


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


def _ascii_clean(text):
    return "".join(ch if (32 <= ord(ch) <= 126 or ch in "\n\t") else " " for ch in str(text or ""))


def _is_sensitive_rel(rel_path):
    p = str(rel_path or "").replace("\\", "/")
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


def _sanitize_checkpoint_line(line):
    s = _ascii_clean(line).strip()
    if not s:
        return ""
    if _SECRET_LINE_RE.search(s):
        return "[redacted sensitive line]"
    # Filter any sensitive filename token on the line (including key=path or path:line)
    for tok in re.split(r"[\s,;()\[\]=:'\"`]+", s):
        if tok and _is_sensitive_rel(tok):
            return ""
    return s


def _parse_iso_ts(val):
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
        srv = str(_unquote_json_str(args.get("ServerName") or args.get("server_name") or "")).strip().lower()
        tname = str(_unquote_json_str(args.get("ToolName") or args.get("tool_name") or "")).strip()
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
        # Check nested `usage` dict if present
        usage = obj.get("usage")
        if isinstance(usage, dict):
            return _extract_tokens(usage)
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
    if not isinstance(raw_tcs, list):
        return []
    out = []
    for item in raw_tcs:
        if not isinstance(item, dict):
            continue
        rname = item.get("name") or item.get("tool_name") or item.get("toolName") or ""
        rargs = item.get("args") if "args" in item else item.get("arguments")
        cname, cargs = unwrap_tool_call(rname, rargs)
        if cname:
            out.append({"name": cname, "raw_name": str(rname), "args": cargs})
    return out


def read_transcript_tail(transcript_path, max_bytes=TAIL_READ_BYTES):
    """O(1) tail-read of `transcript.jsonl` (safe UTF-8 & CRLF, <20ms even on 10MB+ files)."""
    if not transcript_path or not isinstance(transcript_path, str) or not os.path.isfile(transcript_path):
        return {"steps": [], "compact_marker_after_last": False}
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
        return {"steps": [], "compact_marker_after_last": False}

    if truncated_head:
        nl = raw.find(b"\n")
        if nl != -1:
            raw = raw[nl + 1 :]
        else:
            return {"steps": [], "compact_marker_after_last": False}

    text = raw.decode("utf-8", errors="replace")
    steps = []
    compact_marker_after_last = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            # Salvage token counts & tool_calls if a long line was truncated at the end
            if '"input_tokens"' in line or '"cache_read_tokens"' in line:
                m_in = re.search(r'"input_tokens"\s*:\s*(\d+)', line)
                m_cr = re.search(r'"cache_read_tokens"\s*:\s*(\d+)', line)
                m_cc = re.search(r'"cache_creation_(?:input_)?tokens"\s*:\s*(\d+)', line)
                m_out = re.search(r'"output_tokens"\s*:\s*(\d+)', line)
                m_si = re.search(r'"step_index"\s*:\s*(\d+)', line)
                m_ts = re.search(r'"created_at"\s*:\s*"([^"]+)"', line)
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
                        }
                    )
                    compact_marker_after_last = False
            continue
        if not isinstance(obj, dict):
            continue
        stype = str(obj.get("type") or "").upper()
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

    return {"steps": steps, "compact_marker_after_last": compact_marker_after_last}


def _plugin_dir():
    return os.path.join(os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode")


def _is_readonly_mode():
    env_mode = (os.environ.get("CODEMODE_MODE") or "").strip().lower()
    if env_mode == "readonly" or (os.environ.get("CODEMODE_READONLY") or "").strip() == "1":
        return True
    prefs_path = os.path.join(_plugin_dir(), ".codemode_prefs.json")
    try:
        with open(prefs_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and str(data.get("serverMode") or "").strip().lower() == "readonly":
            return True
    except (OSError, ValueError):
        pass
    return False


def _resolve_state_dir(payload):
    override = (os.environ.get("CODEMODE_GUARD_STATE_DIR") or "").strip()
    if override:
        return os.path.abspath(override)
    art_dir = payload.get("artifactDirectoryPath") if isinstance(payload, dict) else None
    if isinstance(art_dir, str) and art_dir.strip():
        cand = os.path.join(os.path.abspath(os.path.expanduser(art_dir.strip())), "scratch")
        return cand
    return os.path.join(_plugin_dir(), ".guard_state")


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


def _resolve_workspace_from_payload(payload):
    if not isinstance(payload, dict):
        return None
    cands = []
    for k in ("workspaceDir", "workspaceRoot", "workspacePath", "projectDir"):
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


def _build_post_compact_restore(ws_dir, max_bytes=RESTORE_MAX_BYTES):
    """Build compact <=1,500B pure-ASCII recovery bundle from `.memir/memory.ir`, `.memir/checkpoint.ir`, `.memir/tasks/`."""
    lines = ["[code-mode post-/compact restore]"]
    if ws_dir and os.path.isdir(ws_dir):
        memir_dir = os.path.join(ws_dir, ".memir")
        real_ws = os.path.realpath(ws_dir)

        def _safe_read_file(fp, cap=8192):
            try:
                rp = os.path.realpath(fp)
                if os.path.commonpath([real_ws, rp]) != real_ws:
                    return ""
                if not os.path.isfile(rp):
                    return ""
                with open(rp, "r", encoding="utf-8", errors="replace") as fh:
                    return fh.read(cap)
            except (OSError, ValueError):
                return ""

        mem_txt = _safe_read_file(os.path.join(memir_dir, "memory.ir"))
        if mem_txt:
            wanted = []
            for raw_ln in mem_txt.splitlines():
                s = _sanitize_checkpoint_line(raw_ln)
                if s.startswith(("!RULE", "!BUG", "!NEXT", "!DECISION")):
                    wanted.append(s)
            if wanted:
                lines.extend(wanted[:10])

        ckpt_txt = _safe_read_file(os.path.join(memir_dir, "checkpoint.ir"))
        if ckpt_txt:
            for raw_ln in ckpt_txt.splitlines():
                s = _sanitize_checkpoint_line(raw_ln)
                if s and not s.startswith("#"):
                    lines.append(s)

        tasks_dir = os.path.join(memir_dir, "tasks")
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

    lines.append("Continue directly from checkpoint; do not re-read unchanged files unless editing new line ranges.")
    text = "\n".join(lines)
    if len(text.encode("utf-8", errors="replace")) > max_bytes:
        tail = "\nContinue directly from checkpoint; do not re-read unchanged files unless editing new line ranges."
        budget = max(120, max_bytes - len(tail.encode("utf-8")))
        text = _slice_utf8(text, budget).rstrip() + tail
    return text


def _fmt_k(tokens):
    return "%.1fK" % (float(tokens) / 1000.0)


def handle_pre_invocation(payload, now_ts=None):
    """Process Antigravity `PreInvocation` hook strictly obeying the Zero Double-Cache-Bust invariant."""
    if not isinstance(payload, dict):
        return {}
    tp = payload.get("transcriptPath")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return {}

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = read_transcript_tail(tp)
    steps = parsed["steps"]
    if not steps:
        return {}

    last = steps[-1]
    eff = int(last["effective_context"])
    last_step_idx = int(last["step_index"])
    last_ts = last.get("created_at_ts")
    last_cache_read = int(last.get("cache_read_tokens") or 0)
    idle_sec = (now - last_ts) if (last_ts is not None and now >= last_ts) else 0.0

    state_path = _state_file_path(payload, tp)
    st = _load_state(state_path)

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

    ws_dir = _resolve_workspace_from_payload(payload)
    readonly = _is_readonly_mode()

    if drop_detected or marker_detected:
        # Reset all debounces & bump runtime compact epoch (outside repo)
        st["warned_155k"] = False
        st["warned_220k"] = False
        st["last_ttl_warn_key"] = ""
        st["last_serial_warn_step"] = -1
        st["last_edit_warn_step"] = -1
        st["swarm_ask_ts"] = 0.0
        st["swarm_ask_step"] = -1
        _clear_swarm_claim(state_path)
        if marker_detected:
            st["compact_restored_from_high_step"] = last_step_idx
            st["last_seen_eff"] = 0
        else:
            st["compact_restored_step"] = last_step_idx
            st["compact_restored_from_high_step"] = None
            st["last_seen_eff"] = eff
        st["last_seen_step"] = last_step_idx
        _save_state(state_path, st)
        _bump_compact_epoch(now)

        restore_msg = _build_post_compact_restore(ws_dir, max_bytes=RESTORE_MAX_BYTES)
        ui_note = (
            "**[CodeMode Context Guard]** Detected `/compact` — restored compact MemIR checkpoint "
            "(`%d B`, 1-shot on fresh prefix) and reset budget alerts." % len(restore_msg.encode("utf-8"))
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

    # --- Normal step path: systemMessage MUST ALWAYS be "" (Zero Double-Cache-Bust) ---
    alerts = []

    # 1. Cold-Cache / TTL Cliff alert (priority)
    cold_miss = eff >= COLD_CACHE_MIN_CTX and last_cache_read == 0
    ttl_cliff = eff >= COLD_CACHE_MIN_CTX and idle_sec >= COLD_CACHE_IDLE_SEC
    if cold_miss or ttl_cliff:
        ttl_bucket = "miss:%d" % last_step_idx if cold_miss else "idle:%d:%d" % (last_step_idx, int(idle_sec // 300))
        if st.get("last_ttl_warn_key") != ttl_bucket:
            st["last_ttl_warn_key"] = ttl_bucket
            if cold_miss:
                alerts.append(
                    "**Cold-Cache Miss** at `%s` context (`cache_read=0`). Run `/compact` now before the next tool burst to cut miss cost from `~$0.80-$1.30` to `~$0.18`."
                    % _fmt_k(eff)
                )
            else:
                alerts.append(
                    "**Cache TTL Cliff** (`%s` context, idle `%ds >= 270s`). Prefix cache likely expired — run `/compact` before starting a new tool sequence."
                    % (_fmt_k(eff), int(idle_sec))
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

    st["last_seen_eff"] = eff
    st["last_seen_step"] = last_step_idx
    _save_state(state_path, st)

    if not alerts:
        return {}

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


def _swarm_claim_path(state_path):
    return state_path + ".swarm_claim"


def _clear_swarm_claim(state_path):
    try:
        cp = _swarm_claim_path(state_path)
        if os.path.exists(cp):
            os.unlink(cp)
    except OSError:
        pass


def _try_acquire_swarm_ask_claim(state_path, last_step_idx, now):
    """Atomic cross-process O_CREAT|O_EXCL debounce claim so parallel `swarm x5` hooks only prompt once."""
    cp = _swarm_claim_path(state_path)
    parent = os.path.dirname(cp)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError:
            pass
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    payload_bytes = ("%d:%.6f\n" % (int(last_step_idx), float(now))).encode("utf-8")

    for _attempt in range(2):
        try:
            fd = os.open(cp, flags, 0o600)
            try:
                os.write(fd, payload_bytes)
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            try:
                with open(cp, "r", encoding="utf-8", errors="replace") as fh:
                    raw = fh.read(128).strip()
                parts = raw.split(":", 1)
                c_step = int(parts[0]) if len(parts) == 2 else -1
                c_ts = float(parts[1]) if len(parts) == 2 else os.path.getmtime(cp)
            except (OSError, ValueError):
                # Another process is mid-write right now -> treat as already claimed
                return False
            # Active claim for same step or within 90s debounce window -> suppress duplicate prompt
            if c_step == int(last_step_idx) or (now - c_ts) < SWARM_DEBOUNCE_SEC:
                return False
            # Stale claim -> unlink and race once more
            try:
                os.unlink(cp)
            except OSError:
                return False
        except OSError:
            return False
    return False


def handle_pre_tool_use(payload, now_ts=None):
    """Gate `swarm` launch on bloated/cold context with `decision: 'ask'` and atomic 90s/batch debounce."""
    if not isinstance(payload, dict):
        return {}
    tc = payload.get("toolCall") or {}
    if not isinstance(tc, dict):
        return {}
    raw_name = str(tc.get("name") or tc.get("toolName") or tc.get("tool_name") or "").strip()
    raw_args = tc.get("args") if "args" in tc else tc.get("arguments")
    args = _parse_maybe_json_dict(raw_args)

    # Only gate `swarm` launch/dispatch — NEVER block swarm_wait, read_board, post_message, or status/kill
    if raw_name != "swarm":
        return {}
    action = str(_unquote_json_str(args.get("action") or "")).strip().lower()
    if action not in _SWARM_LAUNCH_ACTIONS:
        return {}

    tp = payload.get("transcriptPath")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return {}

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = read_transcript_tail(tp)
    steps = parsed["steps"]
    if not steps:
        return {}

    last = steps[-1]
    eff = int(last["effective_context"])
    last_step_idx = int(last["step_index"])
    last_ts = last.get("created_at_ts")
    idle_sec = (now - last_ts) if (last_ts is not None and now >= last_ts) else 0.0

    high_ctx = eff >= SWARM_ASK_THRESHOLD
    cold_high = eff >= COLD_CACHE_MIN_CTX and idle_sec >= COLD_CACHE_IDLE_SEC
    if not (high_ctx or cold_high):
        return {}

    state_path = _state_file_path(payload, tp)
    st = _load_state(state_path)
    prev_ask_ts = float(st.get("swarm_ask_ts") or 0.0)
    prev_ask_step = int(st.get("swarm_ask_step", -1))

    # Fast check + atomic cross-process O_CREAT|O_EXCL claim so parallel `swarm x5` only prompts once
    if (prev_ask_step == last_step_idx and prev_ask_ts > 0.0) or (prev_ask_ts > 0.0 and (now - prev_ask_ts) < SWARM_DEBOUNCE_SEC):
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


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        raw = _read_stdin_nonblocking()
        if not raw:
            sys.stdout.write("{}\n")
            return 0
        payload = json.loads(raw)
        ev = str(payload.get("hookEventName") or "").strip()
        if "--event" in sys.argv:
            idx = sys.argv.index("--event")
            if idx + 1 < len(sys.argv):
                ev = sys.argv[idx + 1].strip()
        if ev == "PreToolUse":
            resp = handle_pre_tool_use(payload)
        elif ev == "PreInvocation":
            resp = handle_pre_invocation(payload)
        else:
            resp = {}
        sys.stdout.write(json.dumps(resp or {}, ensure_ascii=False) + "\n")
        return 0
    except Exception:
        sys.stdout.write("{}\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
