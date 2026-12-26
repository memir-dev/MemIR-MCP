#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Zero-dependency Context Window & Quota Auditor for MemIR-MCP (`code-mode` plugin).

Identifies which files, repeated reads, noisy commands, cache misses, and always-on rule files
are consuming the agent's context window and prompt-cache quota.

Strictly Optional Layer (0 MCP schema bytes, 0 external deps, 0 repo disk writes, 100% secret-scrubbed):
  - Live Session Audit : Parses Antigravity (`transcript_full.jsonl` / `transcript.jsonl`) or Claude Code
                         session JSONL -> real token totals, cache-hit %, TTL countdown, billable quota eq,
                         cold-cache misses, per-file context-hog leaderboard, and heavy tool spills.
  - Workspace Audit    : Measures resident rule/handoff files (`AGENTS.md`, `CLAUDE.md`, `.cursor/rules`,
                         `.memir/*`) and ranks heavyweight repo files (`>800L` / `>46 KB`) that would bloat
                         context if opened with raw `read_file` instead of `cm_read`.

Usage:
  python -u context_audit.py --workspace .
  python -u context_audit.py --workspace . --top 12
  python -u context_audit.py --transcript /path/to/transcript_full.jsonl --workspace .
  python -u context_audit.py --workspace . --json
"""
import argparse
import glob
import json
import os
import re
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import context_guard  # noqa: E402

READ_FILE_BYTE_LIMIT = 46_080
READ_FILE_LINE_LIMIT = 800
ECONOMIC_CTX_CEILING = 160_000
SPILL_WARN_BYTES = 8_800

_BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".svg", ".pdf",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".whl", ".jar",
    ".exe", ".dll", ".so", ".dylib", ".pyd", ".obj", ".o", ".a", ".lib",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".mp3", ".mp4", ".wav", ".ogg",
    ".webm", ".mov", ".avi", ".pyc", ".pyo", ".class", ".wasm", ".db", ".sqlite",
    ".sqlite3", ".parquet", ".feather", ".npy", ".npz", ".pt", ".pth", ".onnx",
    ".rbxl", ".rbxm", ".blend", ".fbx", ".glb", ".gltf",
}

_LOCKFILE_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock",
    "cargo.lock", "poetry.lock", "uv.lock", "pipfile.lock", "composer.lock",
    "gemfile.lock", "go.sum",
}

_SOURCE_CODE_EXTS = {
    ".py", ".pyi", ".pyw", ".pyx",
    ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx",
    ".cs", ".fs", ".fsx", ".vb",
    ".java", ".kt", ".kts", ".scala", ".groovy", ".gradle",
    ".go", ".rs", ".zig", ".nim", ".d", ".v", ".odin",
    ".rb", ".rake", ".php", ".pl", ".pm", ".lua", ".luau",
    ".swift", ".m", ".mm", ".dart", ".ex", ".exs", ".erl", ".hrl",
    ".hs", ".ml", ".mli", ".clj", ".cljs", ".cljc", ".el", ".lisp", ".scm", ".rkt",
    ".r", ".jl", ".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".psd1", ".bat", ".cmd",
    ".vue", ".svelte", ".astro", ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".proto", ".graphql", ".gql", ".tf", ".hcl", ".nix", ".sol", ".wgsl", ".glsl", ".hlsl",
    ".cmake", ".mk",
}

_SOURCE_CODE_NAMES = {
    "makefile", "gnumakefile", "dockerfile",
}

_RAW_READ_TOOLS = {
    "read_file", "view_file", "read", "cat",
}

_SEARCH_TOOLS = {
    "grep_search", "find_by_name", "list_dir", "find_files", "grep", "glob",
}

_WRITE_EDIT_TOOLS = {
    "edit_file", "multi_edit", "replace_file_content", "multi_replace_file_content",
    "write_file", "write_to_file", "create_file", "edit", "multiedit", "write", "notebookedit",
}

_SHELL_TOOLS = {
    "run_command", "run_shell_command", "execute_bash", "bash", "shell",
}


def _fmt_bytes(num_bytes):
    n = float(max(0, int(num_bytes or 0)))
    if n >= 1_048_576:
        return "%.2f MB" % (n / 1_048_576.0)
    if n >= 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%d B" % int(n)


def _fmt_tok(num_tok):
    n = int(max(0, round(float(num_tok or 0))))
    if n >= 1_000_000:
        return "%.2fM" % (n / 1_000_000.0)
    if n >= 1000:
        return "%.1fK" % (n / 1000.0)
    return str(n)


def _fmt_dur(seconds):
    s = int(max(0, round(float(seconds or 0))))
    if s >= 3600:
        return "%dh%02dm" % (s // 3600, (s % 3600) // 60)
    if s >= 60:
        return "%dm%02ds" % (s // 60, s % 60)
    return "%ds" % s


def _est_tokens_from_bytes(num_bytes):
    if num_bytes <= 0:
        return 0
    return max(1, int(round(float(num_bytes) / 3.8)))


def _upgrade_to_full_transcript(tp):
    """Prefer sibling `transcript_full.jsonl` when `transcript.jsonl` was recorded by a hook."""
    if not tp:
        return tp
    p = os.path.abspath(tp)
    if os.path.isdir(p):
        for fn in ("transcript_full.jsonl", "transcript.jsonl"):
            cand = os.path.join(p, fn)
            if os.path.isfile(cand):
                return cand
        return p
    if os.path.basename(p) == "transcript.jsonl":
        sibling = os.path.join(os.path.dirname(p), "transcript_full.jsonl")
        if os.path.isfile(sibling):
            return sibling
    return p


def _norm_real(path):
    if not path:
        return ""
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except OSError:
        return os.path.normcase(os.path.abspath(path))


def _state_search_dirs():
    dirs = []
    env_dir = (os.environ.get("CODEMODE_GUARD_STATE_DIR") or "").strip()
    if env_dir and os.path.isdir(env_dir):
        dirs.append(os.path.abspath(env_dir))
    pdir_state = os.path.join(context_guard._plugin_dir(), ".guard_state")
    if os.path.isdir(pdir_state) and pdir_state not in dirs:
        dirs.append(pdir_state)
    home_state = os.path.join(os.path.expanduser("~"), ".memir-mcp", "guard_state")
    if os.path.isdir(home_state) and home_state not in dirs:
        dirs.append(home_state)
    return dirs


def find_best_transcript(ws_dir=None, allow_unmatched=False):
    """Locate the freshest session transcript matching `ws_dir` (via guard_state, Antigravity brain, or Claude Code)."""
    ws_norm = _norm_real(ws_dir) if ws_dir and os.path.isdir(ws_dir) else ""
    best_match = None  # (ts, path, source_kind)
    best_any = None

    # 1. Fast O(1) lookup via CodeMode guard_state JSON files
    for sdir in _state_search_dirs():
        try:
            names = os.listdir(sdir)
        except OSError:
            continue
        for fn in names:
            if not (fn.startswith("cm_ctx_guard_") and fn.endswith(".json")):
                continue
            sp = os.path.join(sdir, fn)
            st = context_guard._load_state(sp)
            tp = _upgrade_to_full_transcript(st.get("transcript_path") or "")
            if not tp or not os.path.isfile(tp):
                continue
            try:
                ts = float(st.get("last_activity_ts") or os.path.getmtime(tp))
            except (OSError, TypeError, ValueError):
                continue
            rec = (ts, tp, "guard_state")
            if best_any is None or ts > best_any[0]:
                best_any = rec
            st_ws = _norm_real(st.get("workspace_dir") or "")
            if ws_norm and st_ws and st_ws == ws_norm:
                if best_match is None or ts > best_match[0]:
                    best_match = rec

    if best_match is not None:
        return best_match[1], best_match[2]

    # 2. Scan recent Antigravity & Claude Code transcript logs (bounded to newest 24 files)
    home = os.path.expanduser("~")
    patterns = [
        os.path.join(home, ".gemini", "antigravity", "brain", "*", ".system_generated", "logs", "transcript_full.jsonl"),
        os.path.join(home, ".gemini", "antigravity", "brain", "*", ".system_generated", "logs", "transcript.jsonl"),
        os.path.join(home, ".claude", "projects", "*", "*.jsonl"),
    ]
    candidates = []
    seen_real = set()
    for pat in patterns:
        for fp in glob.glob(pat):
            up = _upgrade_to_full_transcript(fp)
            nr = _norm_real(up)
            if nr in seen_real or not os.path.isfile(up):
                continue
            seen_real.add(nr)
            try:
                candidates.append((os.path.getmtime(up), up))
            except OSError:
                continue

    candidates.sort(key=lambda x: -x[0])
    ws_basename = os.path.basename(os.path.normpath(ws_dir)).lower() if ws_dir else ""
    ws_raw_variants = set()
    if ws_dir:
        for variant in (os.path.abspath(ws_dir), os.path.realpath(ws_dir)):
            ws_raw_variants.add(variant.lower())
            ws_raw_variants.add(variant.replace("\\", "/").lower())
            ws_raw_variants.add(variant.replace("\\", "\\\\").lower())

    for mtime, fp in candidates[:24]:
        kind = "claude_code" if (os.sep + ".claude" + os.sep) in fp else "antigravity_brain"
        if best_any is None or mtime > best_any[0]:
            best_any = (mtime, fp, kind)
        if not ws_norm:
            return fp, kind
        # Check head + tail 64 KB for workspace path mention without reading multi-MB middle
        try:
            with open(fp, "rb") as fh:
                head = fh.read(65536)
                fh.seek(0, os.SEEK_END)
                sz = fh.tell()
                tail = b""
                if sz > 65536:
                    fh.seek(max(65536, sz - 65536))
                    tail = fh.read(65536)
            sample = (head + b"\n" + tail).decode("utf-8", errors="ignore").lower()
            if any(v in sample for v in ws_raw_variants):
                return fp, kind
        except OSError:
            continue

    if allow_unmatched and best_any is not None:
        return best_any[1], best_any[2] + " (latest global)"
    if not ws_norm and best_any is not None:
        return best_any[1], best_any[2]
    return None, ""


def _sanitize_display_path(raw_path, ws_dir=None):
    """Normalize a file path relative to `ws_dir` and scrub `.env` / `.git` / secret filenames."""
    if not raw_path:
        return ""
    p = str(raw_path).strip().strip("\"'`")
    p = re.sub(r":\d+(?:[-:,]\d+)*$", "", p).strip()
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
                # External file outside workspace: collapse user home prefix for privacy
                home = os.path.realpath(os.path.expanduser("~"))
                if os.path.commonpath([home, real_p]) == home:
                    rel = "~/" + os.path.relpath(real_p, home).replace("\\", "/")
        except (OSError, ValueError):
            pass

    if context_guard._is_sensitive_rel(rel):
        return "[REDACTED_SECRET_FILE]"
    return context_guard.redact_secrets(rel)


def _extract_files_from_tool_call(tname, args, ws_dir=None):
    """Extract normalized file targets from a tool call dict."""
    if not isinstance(args, dict):
        return []
    low = str(tname or "").lower()
    if low in _SHELL_TOOLS:
        return []

    raw_cands = []
    for sk in ("Path", "TargetFile", "AbsolutePath", "file", "path", "file_path", "filePath", "notebook_path"):
        v = args.get(sk)
        if isinstance(v, str) and v.strip():
            raw_cands.append(v.strip())
    for lk in ("paths", "ranges", "slices", "files"):
        lv = args.get(lk)
        if isinstance(lv, list):
            for item in lv[:24]:
                if isinstance(item, str) and item.strip():
                    raw_cands.append(item.strip())
                elif isinstance(item, dict) and isinstance(item.get("path"), str):
                    raw_cands.append(item["path"].strip())
    edits = args.get("edits")
    if isinstance(edits, list):
        for ed in edits[:24]:
            if isinstance(ed, dict) and isinstance(ed.get("path"), str):
                raw_cands.append(ed["path"].strip())

    # Detect apply_edits / read_slices paths inside py_exec inline Python code
    if low == "py_exec" and isinstance(args.get("code"), str):
        code_txt = args["code"][:8192]
        for m in re.finditer(r'"path"\s*:\s*"([^"\n]{1,200})"', code_txt):
            raw_cands.append(m.group(1))
        for m in re.finditer(r"'path'\s*:\s*'([^'\n]{1,200})'", code_txt):
            raw_cands.append(m.group(1))

    out = []
    seen = set()
    for rc in raw_cands:
        disp = _sanitize_display_path(rc, ws_dir=ws_dir)
        if disp and disp not in seen:
            seen.add(disp)
            out.append(disp)
    return out


def _content_byte_len(val):
    if val is None:
        return 0
    if isinstance(val, str):
        return len(val.encode("utf-8", errors="replace"))
    try:
        return len(json.dumps(val, ensure_ascii=False).encode("utf-8", errors="replace"))
    except Exception:
        return len(str(val).encode("utf-8", errors="replace"))


def _extract_claude_tool_uses_and_results(obj):
    """Extract Claude Code `tool_use` (with id) and `tool_result` (with tool_use_id & byte len)."""
    uses = []
    results = []
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return uses, results
    for blk in content:
        if not isinstance(blk, dict):
            continue
        btype = str(blk.get("type") or "")
        if btype == "tool_use":
            rname = blk.get("name") or ""
            rargs = blk.get("input") if "input" in blk else blk.get("args")
            cname, cargs = context_guard.unwrap_tool_call(rname, rargs)
            uses.append({
                "id": str(blk.get("id") or ""),
                "name": cname or str(rname),
                "raw_name": str(rname),
                "args": cargs,
                "arg_bytes": _content_byte_len(rargs),
            })
        elif btype == "tool_result":
            results.append({
                "tool_use_id": str(blk.get("tool_use_id") or ""),
                "bytes": _content_byte_len(blk.get("content")),
            })
    return uses, results


def audit_transcript(transcript_path, ws_dir=None, top_n=10, now_ts=None):
    """Full O(N) streaming audit of a session transcript JSONL (0 writes, bounded RAM)."""
    tp = _upgrade_to_full_transcript(transcript_path)
    if not tp or not os.path.isfile(tp):
        return None
    now = float(now_ts) if now_ts is not None else time.time()

    user_turns = 0
    model_steps = []
    pending_step = None
    claude_use_by_id = {}
    models_seen = []
    last_model = ""
    sum_in = 0
    sum_cache_read = 0
    sum_cache_create = 0
    sum_out = 0
    total_tool_output_bytes = 0
    cold_misses = []

    try:
        with open(tp, "r", encoding="utf-8-sig", errors="replace") as fh:
            for line_idx, raw_line in enumerate(fh):
                s = raw_line.strip()
                if not s or not s.startswith("{"):
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                stype = str(obj.get("type") or "").upper()
                ts = context_guard._parse_iso_ts(obj.get("created_at") or obj.get("timestamp"))
                m = context_guard._extract_model(obj) if hasattr(context_guard, "_extract_model") else str(obj.get("model") or "")
                if m:
                    last_model = m
                    if m not in models_seen:
                        models_seen.append(m)

                if stype != "GENERIC":
                    role, _rtxt = context_guard._extract_role_and_text(obj, stype)
                    if role == "user":
                        user_turns += 1

                c_uses, c_results = _extract_claude_tool_uses_and_results(obj)
                if c_results:
                    for cr in c_results:
                        b = int(cr["bytes"])
                        total_tool_output_bytes += b
                        uid = cr["tool_use_id"]
                        if uid and uid in claude_use_by_id:
                            claude_use_by_id[uid]["out_bytes"] += b
                        elif pending_step is not None:
                            pending_step["generic_out_bytes"] += b

                if stype == "GENERIC":
                    b = _content_byte_len(obj.get("content"))
                    total_tool_output_bytes += b
                    if pending_step is not None:
                        pending_step["generic_out_bytes"] += b
                    continue
                elif stype == "TOOL_RESULT" and not c_results:
                    b = _content_byte_len(obj.get("content"))
                    total_tool_output_bytes += b
                    if pending_step is not None:
                        pending_step["generic_out_bytes"] += b
                    continue

                toks = context_guard._extract_tokens(obj)
                if toks is not None:
                    in_i, cr_i, cc_i, out_i, eff = toks
                    sum_in += in_i
                    sum_cache_read += cr_i
                    sum_cache_create += cc_i
                    sum_out += out_i

                    raw_tcs = []
                    if c_uses:
                        for cu in c_uses:
                            tc_entry = {
                                "name": cu["name"],
                                "raw_name": cu["raw_name"],
                                "args": cu["args"],
                                "arg_bytes": cu["arg_bytes"],
                                "out_bytes": 0,
                                "files": _extract_files_from_tool_call(cu["name"], cu["args"], ws_dir=ws_dir),
                            }
                            raw_tcs.append(tc_entry)
                            if cu["id"]:
                                claude_use_by_id[cu["id"]] = tc_entry
                    else:
                        for tc in context_guard._extract_tool_calls(obj):
                            arg_b = _content_byte_len(tc.get("args"))
                            raw_tcs.append({
                                "name": tc["name"],
                                "raw_name": tc.get("raw_name") or tc["name"],
                                "args": tc.get("args") or {},
                                "arg_bytes": arg_b,
                                "out_bytes": 0,
                                "files": _extract_files_from_tool_call(tc["name"], tc.get("args") or {}, ws_dir=ws_dir),
                            })

                    si = obj.get("step_index")
                    try:
                        si_int = int(si) if si is not None else len(model_steps)
                    except (TypeError, ValueError):
                        si_int = len(model_steps)

                    prev_ts = model_steps[-1]["ts"] if model_steps else None
                    idle_gap = (ts - prev_ts) if (ts is not None and prev_ts is not None and ts >= prev_ts) else 0.0
                    if eff >= 100_000 and cr_i == 0:
                        cold_misses.append({
                            "step_index": si_int,
                            "effective_context": eff,
                            "uncached_input_tokens": in_i + cc_i,
                            "idle_sec": round(idle_gap, 1),
                        })

                    step_rec = {
                        "step_index": si_int,
                        "ts": ts,
                        "eff": eff,
                        "in_tok": in_i,
                        "cache_read": cr_i,
                        "cache_create": cc_i,
                        "out_tok": out_i,
                        "model": m or last_model,
                        "tool_calls": raw_tcs,
                        "generic_out_bytes": 0,
                    }
                    model_steps.append(step_rec)
                    pending_step = step_rec
    except OSError:
        return None

    # Attribute bytes & real context delta (+Delta_ctx) to tools and files
    file_stats = {}
    tool_stats = {}

    for idx, st in enumerate(model_steps):
        tcs = st["tool_calls"]
        if not tcs:
            continue
        next_eff = model_steps[idx + 1]["eff"] if (idx + 1 < len(model_steps)) else None
        pos_delta_tok = 0
        if next_eff is not None and next_eff > st["eff"]:
            # Ignore post-compaction jumps handled naturally since next_eff > st["eff"]
            pos_delta_tok = next_eff - st["eff"]

        # Distribute generic_out_bytes across tool calls without explicit Claude tool_use_id bytes
        unassigned_tcs = [tc for tc in tcs if tc["out_bytes"] == 0]
        if st["generic_out_bytes"] > 0 and unassigned_tcs:
            unassigned_writes = [tc for tc in unassigned_tcs if tc["name"].lower() in _WRITE_EDIT_TOOLS]
            unassigned_non_writes = [tc for tc in unassigned_tcs if tc["name"].lower() not in _WRITE_EDIT_TOOLS]
            if unassigned_writes and unassigned_non_writes:
                # Write/edit acknowledgements are small; keep large read/shell output on non-write calls
                write_share = min(128, st["generic_out_bytes"] // len(unassigned_tcs))
                for tc in unassigned_writes:
                    tc["out_bytes"] = write_share
                rem_bytes = max(0, st["generic_out_bytes"] - write_share * len(unassigned_writes))
                share = rem_bytes // len(unassigned_non_writes)
                rem = rem_bytes - share * len(unassigned_non_writes)
                for j, tc in enumerate(unassigned_non_writes):
                    tc["out_bytes"] = share + (rem if j == 0 else 0)
            else:
                share = st["generic_out_bytes"] // len(unassigned_tcs)
                rem = st["generic_out_bytes"] - share * len(unassigned_tcs)
                for j, tc in enumerate(unassigned_tcs):
                    tc["out_bytes"] = share + (rem if j == 0 else 0)

        # Attribute write/edit tools strictly by their tool payload bytes (never reasoning+input step delta)
        write_attrib_sum = 0
        non_write_weights = []
        for tc in tcs:
            low_t = tc["name"].lower()
            if low_t in _WRITE_EDIT_TOOLS:
                w_payload = int(tc["out_bytes"]) + int(tc["arg_bytes"])
                write_attrib_sum += _est_tokens_from_bytes(w_payload)
                non_write_weights.append(0)
            else:
                non_write_weights.append(max(64, int(tc["out_bytes"]) + int(tc["arg_bytes"])))
        total_non_write_w = max(1, sum(non_write_weights))
        rem_delta_tok = max(0, pos_delta_tok - write_attrib_sum)

        for tc, nw in zip(tcs, non_write_weights):
            tname = tc["name"]
            low_t = tname.lower()
            is_write_edit = low_t in _WRITE_EDIT_TOOLS
            payload_b = int(tc["out_bytes"]) + (int(tc["arg_bytes"]) if is_write_edit else 0)
            if is_write_edit:
                attrib_tok = _est_tokens_from_bytes(payload_b)
            elif rem_delta_tok > 0:
                attrib_tok = int(round(rem_delta_tok * (float(nw) / float(total_non_write_w))))
            else:
                attrib_tok = _est_tokens_from_bytes(payload_b)

            if tname not in context_guard._META_TOOLS:
                ts_rec = tool_stats.setdefault(tname, {
                    "tool": tname,
                    "calls": 0,
                    "output_bytes": 0,
                    "attributed_tokens": 0,
                    "max_single_bytes": 0,
                    "spills_over_8k": 0,
                })
                ts_rec["calls"] += 1
                ts_rec["output_bytes"] += int(tc["out_bytes"])
                ts_rec["attributed_tokens"] += attrib_tok
                if int(tc["out_bytes"]) > ts_rec["max_single_bytes"]:
                    ts_rec["max_single_bytes"] = int(tc["out_bytes"])
                if int(tc["out_bytes"]) > SPILL_WARN_BYTES:
                    ts_rec["spills_over_8k"] += 1

            files = tc["files"]
            if not files:
                continue
            per_file_b = max(0, payload_b // len(files))
            per_file_tok = max(1, attrib_tok // len(files)) if attrib_tok > 0 else _est_tokens_from_bytes(per_file_b)
            low_t = tname.lower()
            is_raw_read = low_t in _RAW_READ_TOOLS
            is_cm_read = low_t == "cm_read"
            is_edit = low_t in _WRITE_EDIT_TOOLS or low_t == "py_exec"

            for fpath in files:
                fs = file_stats.setdefault(fpath, {
                    "path": fpath,
                    "touches": 0,
                    "raw_reads": 0,
                    "cm_reads": 0,
                    "edits": 0,
                    "attributed_bytes": 0,
                    "attributed_tokens": 0,
                    "tools": set(),
                })
                fs["touches"] += 1
                if is_raw_read:
                    fs["raw_reads"] += 1
                elif is_cm_read:
                    fs["cm_reads"] += 1
                elif is_edit:
                    fs["edits"] += 1
                fs["attributed_bytes"] += per_file_b
                fs["attributed_tokens"] += per_file_tok
                fs["tools"].add(tname)

    # Sort file & tool leaderboards
    ranked_files = sorted(
        file_stats.values(),
        key=lambda r: (-r["attributed_tokens"], -r["attributed_bytes"], -r["touches"], r["path"]),
    )
    for rf in ranked_files:
        rf["tools"] = sorted(rf["tools"])
        advice = ""
        if rf["raw_reads"] >= 2:
            advice = "read %dx via raw read_file -> batch once via cm_read(op='slices')" % rf["raw_reads"]
        elif rf["raw_reads"] == 1 and rf["attributed_tokens"] >= 3500:
            advice = "heavy raw read -> prefer cm_read(op='outline'|'slices')"
        elif rf["touches"] >= 4 and rf["edits"] >= 3:
            advice = "scattered edits (%dx) -> batch via py_exec apply_edits(..., verify=...)" % rf["edits"]
        rf["advice"] = advice

    ranked_tools = sorted(
        tool_stats.values(),
        key=lambda r: (-r["attributed_tokens"], -r["output_bytes"], -r["calls"]),
    )

    cur_eff = model_steps[-1]["eff"] if model_steps else 0
    peak_eff = max((s["eff"] for s in model_steps), default=0)
    last_ts = next((s["ts"] for s in reversed(model_steps) if s["ts"] is not None), None)
    if last_ts is None:
        try:
            last_ts = os.path.getmtime(tp)
        except OSError:
            last_ts = now
    idle_sec = max(0.0, now - float(last_ts))

    ttl_sec = (
        context_guard._get_cache_ttl_sec(last_model)
        if hasattr(context_guard, "_get_cache_ttl_sec")
        else 300.0
    )
    is_gemini = ("gemini" in (last_model or "").lower()) or not last_model
    if idle_sec >= ttl_sec:
        cache_state = "COLD (expired %s ago; hard TTL %s)" % (_fmt_dur(idle_sec - ttl_sec), _fmt_dur(ttl_sec))
    elif is_gemini and idle_sec >= 300.0 and ttl_sec > 300.0:
        cache_state = "SOFT-COLD (idle %s; Gemini best-effort window, hard block in %s)" % (
            _fmt_dur(idle_sec),
            _fmt_dur(ttl_sec - idle_sec),
        )
    else:
        cache_state = "WARM (%s remaining before %s TTL)" % (_fmt_dur(ttl_sec - idle_sec), _fmt_dur(ttl_sec))

    denom_prompt = sum_in + sum_cache_read + sum_cache_create
    cache_hit_pct = (100.0 * float(sum_cache_read) / float(denom_prompt)) if denom_prompt > 0 else 0.0
    billable_eq = int(round(sum_in + 0.1 * sum_cache_read + 1.25 * sum_cache_create + 4.0 * sum_out))
    # Standard frontier blended reference pricing ($3/M uncached in, $0.30/M cache read, $3.75/M cache write, $15/M out)
    est_usd = (
        (sum_in * 3.00 + sum_cache_read * 0.30 + sum_cache_create * 3.75 + sum_out * 15.00)
        / 1_000_000.0
    )
    cold_next_turn_usd = context_guard._estimate_cold_cost_usd(cur_eff) if cur_eff > 0 else 0.0
    warm_next_turn_usd = max(0.01, (float(cur_eff) / 1_000_000.0) * 0.35) if cur_eff > 0 else 0.0

    return {
        "transcript_path": os.path.basename(tp),
        "models": models_seen,
        "last_model": last_model or "unknown",
        "user_turns": user_turns,
        "model_steps": len(model_steps),
        "current_context": cur_eff,
        "peak_context": peak_eff,
        "pct_of_200k": round(100.0 * float(cur_eff) / 200_000.0, 1),
        "pct_of_160k_ceiling": round(100.0 * float(cur_eff) / float(ECONOMIC_CTX_CEILING), 1),
        "idle_seconds": round(idle_sec, 1),
        "ttl_seconds": round(ttl_sec, 1),
        "cache_state": cache_state,
        "input_tokens": sum_in,
        "cache_read_tokens": sum_cache_read,
        "cache_creation_tokens": sum_cache_create,
        "output_tokens": sum_out,
        "cache_hit_pct": round(cache_hit_pct, 1),
        "billable_quota_eq": billable_eq,
        "estimated_session_usd": round(est_usd, 2),
        "next_turn_warm_usd": round(warm_next_turn_usd, 3),
        "next_turn_cold_usd": round(cold_next_turn_usd, 2),
        "total_tool_output_bytes": total_tool_output_bytes,
        "cold_cache_misses": cold_misses[-8:],
        "cold_cache_miss_count": len(cold_misses),
        "top_file_hogs": ranked_files[:top_n],
        "top_tool_hogs": ranked_tools[: min(top_n, 8)],
    }


def _count_lines_fast(path, max_probe_bytes=2_097_152):
    """Fast newline count; returns `(lines, is_binary)`."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
            if b"\x00" in head:
                return 0, True
            lines = head.count(b"\n")
            rem = max_probe_bytes - len(head)
            while rem > 0:
                chunk = fh.read(min(65536, rem))
                if not chunk:
                    break
                lines += chunk.count(b"\n")
                rem -= len(chunk)
        return lines + 1, False
    except OSError:
        return 0, True


def audit_workspace(ws_dir, top_n=10):
    """Scan resident always-on rule/handoff files and top heavyweight context-bomb files in `ws_dir`."""
    if not ws_dir or not os.path.isdir(ws_dir):
        return None
    real_ws = os.path.realpath(ws_dir)

    # 1. Resident Always-On Rules & Handoff Files
    resident_candidates = [
        ("AGENTS.md", os.path.join(real_ws, "AGENTS.md")),
        ("CLAUDE.md", os.path.join(real_ws, "CLAUDE.md")),
        ("GEMINI.md", os.path.join(real_ws, "GEMINI.md")),
        (".windsurfrules", os.path.join(real_ws, ".windsurfrules")),
        (".clinerules", os.path.join(real_ws, ".clinerules")),
        (".github/copilot-instructions.md", os.path.join(real_ws, ".github", "copilot-instructions.md")),
        (".memir/memory.ir", os.path.join(real_ws, ".memir", "memory.ir")),
        (".memir/checkpoint.ir", os.path.join(real_ws, ".memir", "checkpoint.ir")),
        (".memir/session_handoff.ir", os.path.join(real_ws, ".memir", "session_handoff.ir")),
    ]
    cursor_rules_dir = os.path.join(real_ws, ".cursor", "rules")
    if os.path.isdir(cursor_rules_dir):
        try:
            for fn in sorted(os.listdir(cursor_rules_dir))[:12]:
                if fn.endswith((".mdc", ".md")):
                    resident_candidates.append((".cursor/rules/" + fn, os.path.join(cursor_rules_dir, fn)))
        except OSError:
            pass

    plugin_agents = os.path.join(context_guard._plugin_dir(), "rules", "AGENTS.md")
    if os.path.isfile(plugin_agents):
        resident_candidates.append(("~/.gemini/.../plugins/code-mode/rules/AGENTS.md", plugin_agents))

    resident_items = []
    resident_total_bytes = 0
    for label, fp in resident_candidates:
        if os.path.isfile(fp) and not os.path.islink(fp):
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            tok = _est_tokens_from_bytes(sz)
            resident_total_bytes += sz
            resident_items.append({"label": label, "bytes": sz, "est_tokens": tok})

    # 2. Walk workspace source files to rank potential context bombs (>800L or >46KB)
    candidates = []
    scanned_files = 0
    try:
        _non_source_dirs = {
            "artifacts", "coverage", ".tox", ".mypy_cache", ".ruff_cache",
            "backups", "backup", "dumps", "dump", "snapshots", "db_backups", "sql_backups",
        }
        _non_source_exts = {
            ".sql", ".bak", ".dump", ".log", ".sqlite", ".sqlite3", ".db",
            ".csv", ".tsv", ".jsonl", ".ndjson",
        }
        for dirpath, dirnames, filenames in os.walk(real_ws):
            dirnames[:] = [
                d for d in dirnames
                if d not in context_guard._SKIP_SCAN_DIRS
                and not d.startswith(".pytest")
                and d.lower() not in _non_source_dirs
            ]
            for fn in filenames:
                if scanned_files >= 8000:
                    break
                low_fn = fn.lower()
                _, ext = os.path.splitext(low_fn)
                if ext in _BINARY_EXTS or ext in _non_source_exts or low_fn.endswith((".min.js", ".min.css", ".map")):
                    continue
                fp = os.path.join(dirpath, fn)
                if os.path.islink(fp):
                    continue
                rel = os.path.relpath(fp, real_ws).replace("\\", "/")
                if context_guard._is_sensitive_rel(rel):
                    continue
                try:
                    sz = os.path.getsize(fp)
                except OSError:
                    continue
                scanned_files += 1
                if sz < 2048:
                    continue
                is_lock = low_fn in _LOCKFILE_NAMES
                is_source = (not is_lock) and (ext in _SOURCE_CODE_EXTS or low_fn in _SOURCE_CODE_NAMES)
                candidates.append((sz, rel, fp, is_lock, is_source))
    except OSError:
        pass

    # Split source code vs non-source data/fixture/doc files BEFORE shortlisting so test-data never crowds out code
    source_cands = sorted([c for c in candidates if c[4]], key=lambda x: -x[0])
    data_cands = sorted([c for c in candidates if not c[4] and not c[3]], key=lambda x: -x[0])
    lock_cands = sorted([c for c in candidates if c[3]], key=lambda x: -x[0])
    source_shortlist = source_cands[: max(top_n * 2, 24)]
    data_shortlist = data_cands[: max(top_n * 2, 24)] + lock_cands[:2]

    def _inspect_shortlist(shortlist, is_source_group):
        out = []
        for sz, rel, fp, is_lock, _is_src in shortlist:
            lines, is_bin = _count_lines_fast(fp)
            if is_bin:
                continue
            est_tok = _est_tokens_from_bytes(sz)
            truncates = lines > READ_FILE_LINE_LIMIT or sz > READ_FILE_BYTE_LIMIT
            if is_lock:
                rec_cmd = "skip raw read (lockfile); use cm_read(op='diff', stat_only=True)"
            elif not is_source_group:
                rec_cmd = (
                    "cm_read(op='slices', ranges=['%s:1-80'])  # sample data" % rel
                    if truncates
                    else "cm_read(op='slices', ranges=['%s:1-80'])" % rel
                )
            elif lines >= 800:
                rec_cmd = "cm_read(op='map', paths=['%s'])  # section map" % rel
            else:
                rec_cmd = "cm_read(op='outline', paths=['%s'])" % rel
            out.append({
                "path": rel,
                "bytes": sz,
                "lines": lines,
                "est_full_read_tokens": est_tok,
                "exceeds_read_file_cap": truncates,
                "is_lockfile": is_lock,
                "category": "source" if is_source_group else "data",
                "recommended": rec_cmd,
            })
        return out

    heavy_source_files = _inspect_shortlist(source_shortlist, True)
    heavy_source_files.sort(key=lambda r: -r["bytes"])
    heavy_data_files = _inspect_shortlist(data_shortlist, False)
    heavy_data_files.sort(key=lambda r: (1 if r["is_lockfile"] else 0, -r["bytes"]))

    handoff_preview = context_guard.load_recent_handoff(real_ws)
    has_pending = "@pending_prompt" in (handoff_preview or "")

    return {
        "workspace": os.path.basename(real_ws) or real_ws,
        "scanned_files": scanned_files,
        "resident_total_bytes": resident_total_bytes,
        "resident_total_est_tokens": _est_tokens_from_bytes(resident_total_bytes),
        "resident_files": resident_items,
        "handoff_ready": bool(handoff_preview),
        "handoff_bytes": len((handoff_preview or "").encode("utf-8")),
        "handoff_has_pending_prompt": has_pending,
        "heavy_repo_files": heavy_source_files[:top_n],
        "heavy_data_files": heavy_data_files[:top_n],
    }


def _build_recommendations(sess, ws):
    recs = []
    if sess:
        cur = sess["current_context"]
        state = sess["cache_state"]
        if state.startswith("COLD") and cur >= 120_000:
            recs.append(
                "Cache is COLD at %s context: DO NOT run `/compact` (~$%.2f uncached). Open a **New Chat** (~$0.02, `session_handoff.ir` auto-resumes)."
                % (_fmt_tok(cur), sess["next_turn_cold_usd"])
            )
        elif state.startswith("WARM") and cur >= ECONOMIC_CTX_CEILING:
            recs.append(
                "Context is %s (>= 160K economic ceiling) while cache is WARM: run Warm `/compact` now (~$%.2f) or delegate remaining steps to a subagent."
                % (_fmt_tok(cur), sess["next_turn_warm_usd"])
            )
        dup_reads = [f for f in sess["top_file_hogs"] if f["raw_reads"] >= 2]
        if dup_reads:
            top_d = dup_reads[0]
            recs.append(
                "`%s` was read %dx via raw `read_file` (~%s tok). Use `cm_read(op=\"slices\", ranges=[...])` (session SHA-1 dedup cuts repeats to ~150 B)."
                % (top_d["path"], top_d["raw_reads"], _fmt_tok(top_d["attributed_tokens"]))
            )
        spills = [t for t in sess["top_tool_hogs"] if t["spills_over_8k"] > 0 and t["tool"].lower() in _SHELL_TOOLS]
        if spills:
            st0 = spills[0]
            recs.append(
                "`%s` spilled >8.8 KB %dx (max %s). Route test/lint runs through `py_exec` `run_checks([...])` to keep full logs in `_last_out`."
                % (st0["tool"], st0["spills_over_8k"], _fmt_bytes(st0["max_single_bytes"]))
            )
    if ws and ws["heavy_repo_files"]:
        big0 = ws["heavy_repo_files"][0]
        if big0["exceeds_read_file_cap"] and not big0["is_lockfile"]:
            recs.append(
                "Largest repo source `%s` (%dL, %s, ~%s tok) exceeds built-in `read_file` cap: inspect via `%s`."
                % (big0["path"], big0["lines"], _fmt_bytes(big0["bytes"]), _fmt_tok(big0["est_full_read_tokens"]), big0["recommended"])
            )
    return recs


def format_markdown_report(sess, sess_source, ws, recs):
    lines = ["## MemIR-MCP Context & Quota Audit"]

    if sess:
        lines.append("")
        lines.append("### 1. Active Session Quota & Prompt-Cache Status (`%s`, via `%s`)" % (sess["transcript_path"], sess_source))
        lines.append(
            "- **Context Window:** `%s` current (`%.1f%%` of 200K · `%.1f%%` of 160K ceiling) · Peak `%s` · `%d` turns / `%d` steps · Model `%s`"
            % (
                _fmt_tok(sess["current_context"]),
                sess["pct_of_200k"],
                sess["pct_of_160k_ceiling"],
                _fmt_tok(sess["peak_context"]),
                sess["user_turns"],
                sess["model_steps"],
                sess["last_model"],
            )
        )
        lines.append(
            "- **Cache & TTL:** **%s** · Cache Hit `%.1f%%` · Cold Misses (`>=100K`): `%d`"
            % (sess["cache_state"], sess["cache_hit_pct"], sess["cold_cache_miss_count"])
        )
        lines.append(
            "- **Cumulative Quota:** `%s` billable eq (`in=%s`, `cache_read=%s`, `out=%s`) · Est. session `~$%.2f` · Next turn: Warm `~$%.3f` vs Cold `~$%.2f`"
            % (
                _fmt_tok(sess["billable_quota_eq"]),
                _fmt_tok(sess["input_tokens"]),
                _fmt_tok(sess["cache_read_tokens"]),
                _fmt_tok(sess["output_tokens"]),
                sess["estimated_session_usd"],
                sess["next_turn_warm_usd"],
                sess["next_turn_cold_usd"],
            )
        )

        if sess["top_file_hogs"]:
            lines.append("")
            lines.append("### 2. Top Files Eating Context Window (This Session)")
            lines.append("| File | Est. Context | Payload | Touches | Action / Note |")
            lines.append("|---|---:|---:|---:|---|")
            for rf in sess["top_file_hogs"]:
                t_detail = "%dx (%s)" % (rf["touches"], ",".join(rf["tools"][:2]))
                lines.append(
                    "| `%s` | `~%s` | %s | %s | %s |"
                    % (
                        rf["path"],
                        _fmt_tok(rf["attributed_tokens"]),
                        _fmt_bytes(rf["attributed_bytes"]),
                        t_detail,
                        rf["advice"] or "ok",
                    )
                )

        if sess["top_tool_hogs"]:
            lines.append("")
            lines.append("### 3. Tool Output Spills & Context Growth by Tool")
            lines.append("| Tool | Calls | Est. Context | Output Bytes | Max Single Call |")
            lines.append("|---|---:|---:|---:|---:|")
            for rt in sess["top_tool_hogs"]:
                spill_tag = " (!%dx >8.8KB)" % rt["spills_over_8k"] if rt["spills_over_8k"] else ""
                lines.append(
                    "| `%s` | %d | `~%s` | %s | %s%s |"
                    % (
                        rt["tool"],
                        rt["calls"],
                        _fmt_tok(rt["attributed_tokens"]),
                        _fmt_bytes(rt["output_bytes"]),
                        _fmt_bytes(rt["max_single_bytes"]),
                        spill_tag,
                    )
                )
    else:
        lines.append("")
        lines.append("- *No active transcript matched this workspace yet (showing static workspace context-risk audit below).*")

    if ws:
        lines.append("")
        lines.append("### 4. Workspace Resident Tax & Heavyweight Source Files (`%s`, `%d` files scanned)" % (ws["workspace"], ws["scanned_files"]))
        ho_note = (
            "ready (`%d B`%s)" % (ws["handoff_bytes"], ", `@pending_prompt` queued" if ws["handoff_has_pending_prompt"] else "")
            if ws["handoff_ready"]
            else "none (<24h)"
        )
        lines.append(
            "- **Always-On Resident Files:** `%s` (`~%s` tokens across `%d` rule/state files) · **Session Handoff:** %s"
            % (_fmt_bytes(ws["resident_total_bytes"]), _fmt_tok(ws["resident_total_est_tokens"]), len(ws["resident_files"]), ho_note)
        )
        if ws["resident_files"]:
            res_parts = ["`%s` (%s)" % (it["label"], _fmt_bytes(it["bytes"])) for it in ws["resident_files"][:6]]
            lines.append("  - Breakdown: " + ", ".join(res_parts))

        if ws["heavy_repo_files"]:
            lines.append("")
            lines.append("| Largest Source Files (Raw-Read Risk) | Lines | Size | Raw Read Cost | Cheap `cm_read` Alternative |")
            lines.append("|---|---:|---:|---:|---|")
            for hf in ws["heavy_repo_files"]:
                cap_flag = " *(exceeds read_file)*" if hf["exceeds_read_file_cap"] else ""
                lines.append(
                    "| `%s`%s | %d | %s | `~%s` tok | `%s` |"
                    % (
                        hf["path"],
                        cap_flag,
                        hf["lines"],
                        _fmt_bytes(hf["bytes"]),
                        _fmt_tok(hf["est_full_read_tokens"]),
                        hf["recommended"],
                    )
                )

        if ws.get("heavy_data_files"):
            lines.append("")
            lines.append("| Largest Data / Fixture Files (Non-Source) | Lines | Size | Raw Read Cost | Cheap `cm_read` Alternative |")
            lines.append("|---|---:|---:|---:|---|")
            for df in ws["heavy_data_files"]:
                cap_flag = " *(exceeds read_file)*" if df["exceeds_read_file_cap"] else ""
                lines.append(
                    "| `%s`%s | %d | %s | `~%s` tok | `%s` |"
                    % (
                        df["path"],
                        cap_flag,
                        df["lines"],
                        _fmt_bytes(df["bytes"]),
                        _fmt_tok(df["est_full_read_tokens"]),
                        df["recommended"],
                    )
                )

    if recs:
        lines.append("")
        lines.append("### Recommended Next Actions")
        for idx, rec in enumerate(recs, 1):
            lines.append("%d. %s" % (idx, rec))

    return "\n".join(lines) + "\n"


_DASHBOARD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MemIR Context &amp; Cache Quota Audit</title>
<style>
  :root {
    color-scheme: dark light;
    --bg: #0b1120;
    --card: #111827;
    --card-alt: #1e293b;
    --border: rgba(148, 163, 184, 0.18);
    --fg: #f1f5f9;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --good: #34d399;
    --warn: #fbbf24;
    --bad: #f87171;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif;
  }
  @media (prefers-color-scheme: light) {
    :root {
      --bg: #f8fafc;
      --card: #ffffff;
      --card-alt: #f1f5f9;
      --border: rgba(15, 23, 42, 0.12);
      --fg: #0f172a;
      --muted: #475569;
      --accent: #0284c7;
      --good: #059669;
      --warn: #d97706;
      --bad: #dc2626;
    }
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--fg);
    font-family: var(--sans);
    font-size: 13px;
    line-height: 1.45;
  }
  #app {
    max-width: 980px;
    margin: 0 auto;
    padding: 14px 16px 20px;
    min-height: 420px;
  }
  .topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 9px;
    font-weight: 700;
    font-size: 15px;
  }
  .badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    border: 1px solid var(--border);
    background: var(--card-alt);
  }
  .badge.warm { color: var(--good); border-color: rgba(52, 211, 153, 0.4); }
  .badge.soft { color: var(--warn); border-color: rgba(251, 191, 36, 0.4); }
  .badge.cold { color: var(--bad); border-color: rgba(248, 113, 113, 0.4); }
  .actions { display: flex; gap: 6px; align-items: center; }
  button {
    cursor: pointer;
    border: 1px solid var(--border);
    background: var(--card-alt);
    color: var(--fg);
    border-radius: 7px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
  }
  button:hover { border-color: var(--accent); }
  button.primary {
    background: rgba(56, 189, 248, 0.16);
    border-color: rgba(56, 189, 248, 0.45);
    color: var(--accent);
  }
  .kpis {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 10px;
    margin-bottom: 12px;
  }
  .card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 11px 13px;
  }
  .kpi-label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; }
  .kpi-val { font-size: 20px; font-weight: 700; margin-top: 3px; font-family: var(--mono); }
  .kpi-sub { color: var(--muted); font-size: 11.5px; margin-top: 3px; }
  .meter {
    height: 7px;
    border-radius: 999px;
    background: var(--card-alt);
    overflow: hidden;
    margin-top: 7px;
  }
  .meter > div {
    height: 100%;
    border-radius: 999px;
    transition: width 0.25s ease;
  }
  .section { margin-top: 12px; }
  .section h3 {
    margin: 0 0 8px;
    font-size: 13px;
    font-weight: 700;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
  }
  th, td {
    text-align: left;
    padding: 6px 8px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  th { color: var(--muted); font-weight: 600; font-size: 11px; text-transform: uppercase; }
  td.num, th.num { text-align: right; font-family: var(--mono); white-space: nowrap; }
  code {
    font-family: var(--mono);
    font-size: 11.5px;
    background: var(--card-alt);
    padding: 1px 5px;
    border-radius: 4px;
    word-break: break-all;
  }
  .recs { margin: 0; padding-left: 18px; }
  .recs li { margin-bottom: 5px; }
  .empty { color: var(--muted); font-style: italic; padding: 6px 0; }
</style>
</head>
<body>
<div id="app">
  <div class="topbar">
    <div class="brand">
      <span>&gt;_ MemIR Context Audit</span>
      <span id="stateBadge" class="badge">Scanning...</span>
    </div>
    <div class="actions">
      <button id="btnAuto" title="Toggle live 4s auto-refresh while docked">Auto 4s: ON</button>
      <button id="btnCompact" title="Send /compact to active chat" style="display:none">Run /compact</button>
      <button id="btnRefresh" class="primary">Refresh Live</button>
    </div>
  </div>
  <div id="content"><div class="empty">Loading session &amp; workspace telemetry...</div></div>
  <div class="kpi-sub" style="margin-top:10px;text-align:right">Tip: Right-click tab &rarr; <b>Pin Tab</b> to keep this dashboard always visible beside chat.</div>
</div>
<script>
(function() {
  var INITIAL = __MEMIR_AUDIT_JSON__;
  var rpcId = 1;
  var pending = {};
  var mcpConnected = false;
  var autoLive = true;
  var refreshInFlight = false;
  var lastSnapshot = null;
  var lastRenderTs = Date.now();

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function fmtTok(n) {
    n = Math.max(0, Math.round(Number(n || 0)));
    if (n >= 1000000) return (n / 1000000).toFixed(2) + "M";
    if (n >= 1000) return (n / 1000).toFixed(1) + "K";
    return String(n);
  }
  function fmtBytes(b) {
    b = Math.max(0, Number(b || 0));
    if (b >= 1048576) return (b / 1048576).toFixed(2) + " MB";
    if (b >= 1024) return (b / 1024).toFixed(1) + " KB";
    return Math.round(b) + " B";
  }
  function notifySize() {
    var appEl = document.getElementById("app");
    if (!appEl) return;
    var h = Math.max(420, Math.ceil(appEl.scrollHeight + 12));
    var w = Math.max(320, Math.ceil(appEl.scrollWidth));
    if (window.parent && window.parent !== window) {
      try {
        window.parent.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/size-changed",
          params: { height: h, width: w }
        }, "*");
      } catch (e) {}
    }
  }

  function render(data) {
    var el = document.getElementById("content");
    var badge = document.getElementById("stateBadge");
    var btnCompact = document.getElementById("btnCompact");
    if (!data || (!data.session && !data.workspace)) {
      badge.className = "badge";
      badge.textContent = "No Data";
      el.innerHTML = '<div class="card"><div class="empty">No active session transcript or workspace detected yet. Start a turn or click Refresh Live.</div></div>';
      notifySize();
      return;
    }
    var s = data.session;
    var w = data.workspace;
    var recs = data.recommendations || [];
    var html = "";

    if (s) {
      var st = String(s.cache_state || "");
      var cls = st.indexOf("COLD") === 0 ? "cold" : (st.indexOf("SOFT") === 0 ? "soft" : "warm");
      badge.className = "badge " + cls;
      badge.textContent = st.split("(")[0].trim() + " · " + (s.last_model || "model");
      if (mcpConnected && cls === "warm" && Number(s.current_context || 0) >= 120000) {
        btnCompact.style.display = "inline-block";
      } else {
        btnCompact.style.display = "none";
      }
      var pct = Math.min(100, Math.max(2, Number(s.pct_of_160k_ceiling || 0)));
      var barColor = Number(s.current_context || 0) >= 160000 ? "var(--bad)" : (Number(s.current_context || 0) >= 120000 ? "var(--warn)" : "var(--good)");

      html += '<div class="kpis">' +
        '<div class="card"><div class="kpi-label">Active Context Window</div>' +
          '<div class="kpi-val">' + esc(fmtTok(s.current_context)) + '</div>' +
          '<div class="meter"><div style="width:' + pct + '%;background:' + barColor + '"></div></div>' +
          '<div class="kpi-sub">' + esc(s.pct_of_160k_ceiling) + '% of 160K ceiling · Peak ' + esc(fmtTok(s.peak_context)) + '</div></div>' +
        '<div class="card"><div class="kpi-label">Prompt-Cache Hit Rate</div>' +
          '<div class="kpi-val">' + esc(s.cache_hit_pct) + '%</div>' +
          '<div id="ttlSub" class="kpi-sub">' + esc(s.cache_state) + '</div></div>' +
        '<div class="card"><div class="kpi-label">Billable Quota Eq</div>' +
          '<div class="kpi-val">' + esc(fmtTok(s.billable_quota_eq)) + '</div>' +
          '<div class="kpi-sub">Session ~$' + Number(s.estimated_session_usd || 0).toFixed(2) + ' · Cold miss ~$' + Number(s.next_turn_cold_usd || 0).toFixed(2) + '</div></div>' +
      '</div>';

      var hogs = s.top_file_hogs || [];
      html += '<div class="card section"><h3><span>Top Files Eating Context Window</span><span class="kpi-sub">' + s.user_turns + ' turns · ' + s.model_steps + ' steps</span></h3>';
      if (hogs.length) {
        html += '<table><thead><tr><th>File</th><th class="num">Est. Context</th><th class="num">Payload</th><th class="num">Touches</th><th>Optimization</th></tr></thead><tbody>';
        for (var i = 0; i < hogs.length; i++) {
          var f = hogs[i];
          html += '<tr><td><code>' + esc(f.path) + '</code></td>' +
            '<td class="num">~' + esc(fmtTok(f.attributed_tokens)) + '</td>' +
            '<td class="num">' + esc(fmtBytes(f.attributed_bytes)) + '</td>' +
            '<td class="num">' + esc(f.touches) + 'x</td>' +
            '<td>' + esc(f.advice || "ok") + '</td></tr>';
        }
        html += '</tbody></table>';
      } else {
        html += '<div class="empty">No file reads recorded in this session yet.</div>';
      }
      html += '</div>';

      var tools = s.top_tool_hogs || [];
      if (tools.length) {
        html += '<div class="card section"><h3><span>Tool Output Spills &amp; Growth</span><span class="kpi-sub">Cold misses: ' + esc(s.cold_cache_miss_count) + '</span></h3>' +
          '<table><thead><tr><th>Tool</th><th class="num">Calls</th><th class="num">Est. Context</th><th class="num">Output</th><th class="num">Max Call</th></tr></thead><tbody>';
        for (var j = 0; j < tools.length; j++) {
          var t = tools[j];
          var sp = t.spills_over_8k ? ' (!' + t.spills_over_8k + 'x >8.8KB)' : '';
          html += '<tr><td><code>' + esc(t.tool) + '</code></td><td class="num">' + esc(t.calls) + '</td>' +
            '<td class="num">~' + esc(fmtTok(t.attributed_tokens)) + '</td>' +
            '<td class="num">' + esc(fmtBytes(t.output_bytes)) + '</td>' +
            '<td class="num">' + esc(fmtBytes(t.max_single_bytes) + sp) + '</td></tr>';
        }
        html += '</tbody></table></div>';
      }
    } else {
      badge.className = "badge";
      badge.textContent = "Workspace Static Audit";
    }

    if (w) {
      var heavy = w.heavy_repo_files || [];
      var heavyData = w.heavy_data_files || [];
      html += '<div class="card section"><h3><span>Workspace Resident Tax &amp; Largest Source Files (' + esc(w.workspace) + ')</span>' +
        '<span class="kpi-sub">Resident: ' + esc(fmtBytes(w.resident_total_bytes)) + ' (~' + esc(fmtTok(w.resident_total_est_tokens)) + ' tok)</span></h3>';
      if (heavy.length) {
        html += '<table><thead><tr><th>Source File</th><th class="num">Lines</th><th class="num">Size</th><th class="num">Raw Read Cost</th><th>cm_read Alternative</th></tr></thead><tbody>';
        for (var k = 0; k < Math.min(heavy.length, 8); k++) {
          var hf = heavy[k];
          html += '<tr><td><code>' + esc(hf.path) + '</code>' + (hf.exceeds_read_file_cap ? ' <span class="badge soft">&gt;800L/46KB</span>' : '') + '</td>' +
            '<td class="num">' + esc(hf.lines) + '</td>' +
            '<td class="num">' + esc(fmtBytes(hf.bytes)) + '</td>' +
            '<td class="num">~' + esc(fmtTok(hf.est_full_read_tokens)) + '</td>' +
            '<td><code>' + esc(hf.recommended) + '</code></td></tr>';
        }
        html += '</tbody></table>';
      }
      if (heavyData.length) {
        html += '<h3 style="margin-top:12px"><span>Largest Data / Fixture Files (Non-Source)</span></h3>' +
          '<table><thead><tr><th>Data / Fixture File</th><th class="num">Lines</th><th class="num">Size</th><th class="num">Raw Read Cost</th><th>cm_read Alternative</th></tr></thead><tbody>';
        for (var d = 0; d < Math.min(heavyData.length, 8); d++) {
          var df = heavyData[d];
          html += '<tr><td><code>' + esc(df.path) + '</code>' + (df.exceeds_read_file_cap ? ' <span class="badge soft">&gt;800L/46KB</span>' : '') + '</td>' +
            '<td class="num">' + esc(df.lines) + '</td>' +
            '<td class="num">' + esc(fmtBytes(df.bytes)) + '</td>' +
            '<td class="num">~' + esc(fmtTok(df.est_full_read_tokens)) + '</td>' +
            '<td><code>' + esc(df.recommended) + '</code></td></tr>';
        }
        html += '</tbody></table>';
      }
      html += '</div>';
    }

    if (recs.length) {
      html += '<div class="card section"><h3><span>Recommended Actions</span></h3><ol class="recs">';
      for (var r = 0; r < recs.length; r++) {
        html += '<li>' + esc(recs[r]) + '</li>';
      }
      html += '</ol></div>';
    }

    lastSnapshot = data;
    lastRenderTs = Date.now();
    el.innerHTML = html;
    setTimeout(notifySize, 20);
  }

  function fmtDurSec(sec) {
    sec = Math.max(0, Math.round(Number(sec || 0)));
    if (sec >= 3600) return Math.floor(sec / 3600) + "h" + String(Math.floor((sec % 3600) / 60)).padStart(2, "0") + "m";
    if (sec >= 60) return Math.floor(sec / 60) + "m" + String(sec % 60).padStart(2, "0") + "s";
    return sec + "s";
  }

  function tickLiveTtl() {
    if (!lastSnapshot || !lastSnapshot.session) return;
    var s = lastSnapshot.session;
    var ttl = Number(s.ttl_seconds || 0);
    if (ttl <= 0) return;
    var elapsed = (Date.now() - lastRenderTs) / 1000.0;
    var idle = Math.max(0, Number(s.idle_seconds || 0) + elapsed);
    var model = String(s.last_model || "").toLowerCase();
    var isGem = model.indexOf("gemini") >= 0 || !model || model === "unknown";
    var badge = document.getElementById("stateBadge");
    var sub = document.getElementById("ttlSub");
    if (idle >= ttl) {
      if (badge) { badge.className = "badge cold"; badge.textContent = "COLD · " + (s.last_model || "model"); }
      if (sub) sub.textContent = "COLD (expired " + fmtDurSec(idle - ttl) + " ago; hard TTL " + fmtDurSec(ttl) + ")";
    } else if (isGem && idle >= 300 && ttl > 300) {
      if (badge) { badge.className = "badge soft"; badge.textContent = "SOFT-COLD · " + (s.last_model || "model"); }
      if (sub) sub.textContent = "SOFT-COLD (idle " + fmtDurSec(idle) + "; hard block in " + fmtDurSec(ttl - idle) + ")";
    } else {
      if (badge) { badge.className = "badge warm"; badge.textContent = "WARM · " + (s.last_model || "model"); }
      if (sub) sub.textContent = "WARM (" + fmtDurSec(ttl - idle) + " remaining before " + fmtDurSec(ttl) + " TTL)";
    }
  }

  function rpcSend(method, params, cb) {
    if (!window.parent || window.parent === window) return;
    var id = rpcId++;
    if (cb) pending[id] = cb;
    window.parent.postMessage({ jsonrpc: "2.0", id: id, method: method, params: params || {} }, "*");
  }
  function rpcNotify(method, params) {
    if (!window.parent || window.parent === window) return;
    window.parent.postMessage({ jsonrpc: "2.0", method: method, params: params || {} }, "*");
  }

  window.addEventListener("message", function(ev) {
    var msg = ev.data;
    if (typeof msg === "string") {
      try { msg = JSON.parse(msg); } catch (e) { return; }
    }
    if (!msg || typeof msg !== "object" || msg.jsonrpc !== "2.0") return;
    if (msg.id != null && pending[msg.id]) {
      var fn = pending[msg.id];
      delete pending[msg.id];
      fn(msg.result, msg.error);
      return;
    }
    if (msg.method === "ui/notifications/tool-result" && msg.params) {
      if (msg.params.structuredContent) render(msg.params.structuredContent);
      return;
    }
    if (msg.method && msg.id != null) {
      window.parent.postMessage({ jsonrpc: "2.0", id: msg.id, result: {} }, "*");
    }
  });

  function refreshLive(silent) {
    if (mcpConnected) {
      if (refreshInFlight) return;
      refreshInFlight = true;
      var btn = document.getElementById("btnRefresh");
      if (!silent) btn.textContent = "Refreshing...";
      rpcSend("tools/call", { name: "context_audit", arguments: {} }, function(res) {
        refreshInFlight = false;
        btn.textContent = "Refresh Live";
        if (res && res.structuredContent) render(res.structuredContent);
      });
    } else if (INITIAL) {
      render(INITIAL);
    }
  }

  document.getElementById("btnRefresh").addEventListener("click", function() { refreshLive(false); });
  document.getElementById("btnAuto").addEventListener("click", function() {
    autoLive = !autoLive;
    this.textContent = "Auto 4s: " + (autoLive ? "ON" : "OFF");
    if (autoLive) refreshLive(true);
  });
  document.getElementById("btnCompact").addEventListener("click", function() {
    if (mcpConnected) {
      rpcSend("ui/message", { role: "user", content: [{ type: "text", text: "/compact" }] });
    }
  });

  setInterval(function() {
    if (document.hidden) return;
    tickLiveTtl();
  }, 1000);
  setInterval(function() {
    if (!mcpConnected || !autoLive || document.hidden) return;
    refreshLive(true);
  }, 4000);

  if (INITIAL) render(INITIAL);
  notifySize();

  if (window.parent && window.parent !== window) {
    rpcSend("ui/initialize", {
      protocolVersion: "2026-01-26",
      appInfo: { name: "MemIR Context Audit", version: "1.4.3" },
      appCapabilities: {}
    }, function(res, err) {
      if (!err && res) {
        mcpConnected = true;
        rpcNotify("ui/notifications/initialized", {});
        notifySize();
        refreshLive();
      }
    });
  }
})();
</script>
</body>
</html>
"""


def render_dashboard_html(payload=None):
    """Render self-contained interactive MCP App / browser HTML dashboard (`0` external assets)."""
    safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return _DASHBOARD_HTML_TEMPLATE.replace("__MEMIR_AUDIT_JSON__", safe_json)


def main(argv=None):
    parser = argparse.ArgumentParser(description="MemIR-MCP zero-dependency Context Window & Quota Auditor.")
    parser.add_argument("--workspace", "-w", default=os.getcwd(), help="Target repository / workspace directory (default: cwd).")
    parser.add_argument("--transcript", "-t", default="", help="Explicit path to transcript_full.jsonl / transcript.jsonl.")
    parser.add_argument("--top", "-n", type=int, default=10, help="Number of top files/tools to display (default: 10).")
    parser.add_argument("--all-sessions", action="store_true", help="Fallback to latest global session if no workspace transcript matches.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON instead of Markdown.")
    parser.add_argument("--html", default="", help="Write interactive HTML dashboard to the given path (use '-' for stdout).")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open interactive HTML dashboard in default browser (writes to system TEMP, 0 repo writes).")
    args = parser.parse_args(argv)

    top_n = max(1, min(50, int(args.top or 10)))
    ws_dir = os.path.abspath(args.workspace) if args.workspace else ""
    tp = args.transcript.strip()
    sess_source = "explicit --transcript"
    if not tp:
        tp, sess_source = find_best_transcript(
            ws_dir=ws_dir if os.path.isdir(ws_dir) else None,
            allow_unmatched=(args.all_sessions or args.open_browser),
        )

    sess = audit_transcript(tp, ws_dir=ws_dir if os.path.isdir(ws_dir) else None, top_n=top_n) if tp else None
    ws = audit_workspace(ws_dir, top_n=top_n) if (ws_dir and os.path.isdir(ws_dir)) else None
    recs = _build_recommendations(sess, ws)
    payload = {
        "session_source": sess_source if sess else "",
        "session": sess,
        "workspace": ws,
        "recommendations": recs,
    }

    if args.html or args.open_browser:
        import tempfile
        import webbrowser

        html_doc = render_dashboard_html(payload)
        if args.html == "-":
            sys.stdout.write(html_doc)
            return 0
        out_path = os.path.abspath(args.html) if args.html else os.path.join(tempfile.gettempdir(), "memir_context_audit.html")
        with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(html_doc)
        if args.open_browser:
            webbrowser.open("file:///" + out_path.replace("\\", "/").lstrip("/"))
        sys.stdout.write("Dashboard written to: %s\n" % out_path)
        return 0

    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return 0

    sys.stdout.write(format_markdown_report(sess, sess_source, ws, recs))
    return 0


if __name__ == "__main__":
    sys.exit(main())
