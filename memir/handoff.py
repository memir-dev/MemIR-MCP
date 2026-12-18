"""Context handoff packer (pack_handoff) and <verb>_<entity> symbol queryability linter."""
from __future__ import annotations

import os
import re
from typing import Dict, List, Optional, Sequence, Tuple

from .syntax import (
    DEFAULT_MAX_CHARS,
    IRDocument,
    IRSymbol,
    ascii_sanitize,
    format_file_header,
    format_memory_line,
    format_route_line,
    format_symbol_line,
    format_table_line,
    slice_utf8_bytes,
)

_STOP_TASK_WORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "then", "have",
    "should", "must", "will", "add", "fix", "update", "implement", "check", "make", "code",
    "file", "files", "function", "feature", "task", "project", "change", "changes",
    "cua", "cho", "voi", "trong", "khi", "cac", "mot", "nhung", "hay", "lam", "sua", "them",
}

_GENERIC_BARE_NAMES = {
    "handle", "process", "do_it", "do_work", "do_stuff", "helper", "func", "fn",
    "tmp", "temp", "misc", "util", "utils", "execute", "manager", "data", "stuff", "thing",
    "run_it", "perform", "action", "go", "foo", "bar", "baz",
}

_EXEMPT_CLASS_METHODS = {
    "__init__", "__repr__", "__str__", "__eq__", "__hash__", "__len__", "__iter__",
    "__enter__", "__exit__", "__call__", "main", "setup", "teardown", "setUp", "tearDown",
    "to_dict", "from_dict", "to_json", "from_json", "run", "start", "stop", "close",
    "save", "load", "render", "parse", "read", "write", "get", "set", "delete", "reset",
    "constructor",
    # Common OOP / Luau / Roblox lifecycle & Result methods
    "new", "init", "destroy", "cleanup", "dispose", "clone", "update", "tick", "step",
    "play", "pause", "resume", "cancel", "bind", "unbind", "enable", "disable",
    "show", "hide", "mount", "unmount", "apply", "build", "ok", "err", "isok", "iserr",
    "unwrap", "kill", "emit", "fire", "connect", "disconnect", "spawn", "despawn",
}

_LINT_SKIP_TEST_RE = re.compile(r"(?:^|[/_.-])(?:tests?|specs?|mocks?|fixtures?|parity|stubs?|fakes?|bench(?:marks?)?)(?:$|[/_.-])", re.I)


def _find_git_root_nearby(root_abs: str) -> Optional[str]:
    cur = root_abs
    for _ in range(6):
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def _detect_dirty_git_files(root: Optional[str]) -> List[str]:
    """Detect modified/untracked non-sensitive files strictly inside `root` via read-only git status (skipped in --sandbox)."""
    if not root or os.environ.get("CODEMODE_SANDBOX") == "1":
        return []
    root_abs = os.path.realpath(os.path.abspath(root))
    git_root = _find_git_root_nearby(root_abs)
    if not git_root:
        return []
    sub_prefix = os.path.relpath(root_abs, git_root).replace("\\", "/")
    if sub_prefix in (".", ""):
        sub_prefix = ""
    elif sub_prefix.startswith(".."):
        return []
    else:
        sub_prefix = sub_prefix.rstrip("/") + "/"

    from .cache import _has_git_component, is_sensitive_path
    import subprocess

    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.quotepath=false", "status", "--porcelain=v1", "--untracked-files=normal", "--", "."],
            cwd=root_abs,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.5,
        )
        if proc.returncode != 0:
            return []
    except Exception:
        return []
    dirty: List[str] = []
    seen = set()
    for ln in proc.stdout.splitlines():
        if len(ln) < 4:
            continue
        raw_p = ln[3:].strip()
        if " -> " in raw_p:
            raw_p = raw_p.split(" -> ", 1)[1].strip()
        raw_p = raw_p.strip('"').replace("\\", "/")
        if sub_prefix:
            if not raw_p.startswith(sub_prefix):
                continue
            raw_p = raw_p[len(sub_prefix):]
        if not raw_p or raw_p in seen or _has_git_component(raw_p) or is_sensitive_path(raw_p):
            continue
        seen.add(raw_p)
        dirty.append(raw_p)
        if len(dirty) >= 12:
            break
    return dirty


_CKPT_SECRET_RE = re.compile(
    r"(?i)(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|bearer\s+[A-Za-z0-9._-]{8,}|"
    r"sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{6,}|github_pat_[A-Za-z0-9_]{8,}|"
    r"AIza[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{12,}|xox[baprs]-[A-Za-z0-9-]{8,}|"
    r"(?:postgres(?:ql)?|mongodb(?:\+srv)?|redis(?:s)?|mysql|amqp(?:s)?)://[^/\s:@]*:[^@\s]+@)"
)


def _load_checkpoint_lines(root: Optional[str]) -> List[str]:
    """Read compact `.memir/checkpoint.ir` lines safely (read-only, within root, secret/git filtered)."""
    if not root:
        return []
    try:
        from .cache import _has_git_component, ensure_within_root, is_sensitive_path

        ckpt_path = ensure_within_root(root, os.path.join(".memir", "checkpoint.ir"))
        if not os.path.isfile(ckpt_path):
            return []
        with open(ckpt_path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read(2048)
        out: List[str] = []
        for ln in raw.splitlines():
            s = ascii_sanitize(ln, allow_utf8_payload=False).strip()
            if not s or not s.startswith("@"):
                continue
            if _CKPT_SECRET_RE.search(s):
                continue
            if any(_has_git_component(tok) or is_sensitive_path(tok) for tok in re.split(r"[\s,;()\[\]=:'\"`]+", s)):
                continue
            out.append(s)
            if len(out) >= 7:
                break
        return out
    except Exception:
        return []


def _load_session_handoff_lines(root: Optional[str]) -> List[str]:
    """Read `@pending_prompt`, `@active_files`, `@recent_prompts`, `@last_outcome` from `<root>/.memir/session_handoff.ir`."""
    if not root:
        return []
    try:
        import time as _time
        from .cache import _has_git_component, ensure_within_root, is_sensitive_path

        sh_path = ensure_within_root(root, os.path.join(".memir", "session_handoff.ir"))
        if not os.path.isfile(sh_path):
            return []
        ttl_raw = (os.environ.get("CODEMODE_HANDOFF_TTL_HOURS") or "").strip()
        ttl_hours = float(ttl_raw) if ttl_raw else 24.0
        age_sec = _time.time() - float(os.path.getmtime(sh_path))
        if ttl_hours <= 0 or age_sec > (ttl_hours * 3600.0):
            return []
        with open(sh_path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read(6144)

        out: List[str] = []
        section = ""
        used_bytes = 0
        for ln in raw.splitlines():
            s = ascii_sanitize(ln, allow_utf8_payload=True).strip()
            if not s:
                continue
            if s.startswith("@"):
                if s.startswith("@active_files "):
                    if not _CKPT_SECRET_RE.search(s) and not any(
                        _has_git_component(tok) or is_sensitive_path(tok)
                        for tok in re.split(r"[\s,;()\[\]=:'\"`]+", s)
                    ):
                        af = slice_utf8_bytes(s, 220)
                        out.append(af)
                        used_bytes += len(af.encode("utf-8")) + 1
                    section = ""
                elif s.startswith("@pending_prompt") and age_sec <= 1800.0:
                    section = "pending"
                    out.append("@pending_prompt")
                    used_bytes += len("@pending_prompt") + 1
                elif s.startswith("@recent_prompts"):
                    section = "prompts"
                    out.append("@recent_prompts")
                    used_bytes += len("@recent_prompts") + 1
                elif s.startswith("@prev_outcome"):
                    section = "prev_outcome"
                    out.append("@prev_outcome")
                    used_bytes += len("@prev_outcome") + 1
                elif s.startswith("@last_outcome"):
                    section = "outcome"
                    out.append("@last_outcome")
                    used_bytes += len("@last_outcome") + 1
                else:
                    section = ""
                continue
            if section not in ("pending", "prompts", "prev_outcome", "outcome"):
                continue
            if _CKPT_SECRET_RE.search(s):
                continue
            if any(_has_git_component(tok) or is_sensitive_path(tok) for tok in re.split(r"[\s,;()\[\]=:'\"`]+", s)):
                continue
            item_cap = 400 if section == "pending" else (240 if section == "prompts" else (360 if section == "prev_outcome" else 750))
            item = slice_utf8_bytes(s, item_cap)
            if used_bytes + len(item.encode("utf-8")) > 1400:
                break
            out.append(item)
            used_bytes += len(item.encode("utf-8")) + 1
        # Drop bare section headers with no body lines beneath them
        cleaned: List[str] = []
        for idx, item in enumerate(out):
            if item in ("@pending_prompt", "@recent_prompts", "@prev_outcome", "@last_outcome"):
                if idx + 1 >= len(out) or out[idx + 1].startswith("@"):
                    continue
            cleaned.append(item)
        return cleaned
    except Exception:
        return []


def pack_handoff(
    doc: IRDocument,
    task: str,
    max_chars: int = 6000,
    root: Optional[str] = None,
    inline_top: int = 2,
    max_body_lines: int = 35,
    include_dirty: bool = True,
) -> str:
    """Pack a minimal self-contained ASCII handoff bundle for a subagent or post-/compact resume.

    Includes:
    - @proj header + @handoff task line
    - ALL !RULE and !BUG items (and relevant !DECISION / !NEXT)
    - Task-ranked LOD 1 files (with exact total line counts), matched symbols + 1-hop callers/callees
    - Optional smart inline bodies for up to `inline_top` directly matched short symbols (<= max_body_lines)
      and exact caller-site line summary when task asks about callers/impact.
    - Strictly bounded to <= max_chars UTF-8 bytes (0 spill).
    """
    cap = max(600, min(int(max_chars or 6000), DEFAULT_MAX_CHARS))
    clean_task = ascii_sanitize(task or "resume task", allow_utf8_payload=True)
    keywords = [
        w.lower()
        for w in re.findall(r"[A-Za-z0-9_/:.-]{2,}", clean_task)
        if w.lower() not in _STOP_TASK_WORDS
    ]

    dirty_files = _detect_dirty_git_files(root) if include_dirty else []
    dirty_set = {p.lower() for p in dirty_files}
    ckpt_lines = _load_checkpoint_lines(root)
    sh_lines = _load_session_handoff_lines(root)

    header = "@proj %s | stack:%s | profile:%s\n@handoff %s" % (
        doc.project_name,
        ",".join(doc.stack) or "generic",
        doc.profile or "core",
        clean_task[:140],
    )
    if dirty_files:
        header += "\n@dirty %s" % ", ".join(dirty_files[:8])
    if ckpt_lines:
        header += "\n" + "\n".join(ckpt_lines)
    if sh_lines:
        header += "\n" + "\n".join(sh_lines)

    # 1. Immutable rules & active bugs always included first
    mem_must = [format_memory_line(m) for m in doc.memory if m.tag in ("RULE", "BUG")]
    mem_nice = [format_memory_line(m) for m in doc.memory if m.tag in ("NEXT", "DECISION")]

    # 2. Score symbols and files against task keywords + hotness
    sym_by_id: Dict[str, IRSymbol] = {}
    for f in doc.files:
        for s in f.symbols:
            sym_by_id[s.sym_id] = s

    sym_scores: Dict[str, int] = {}
    file_scores: Dict[str, int] = {}
    direct_hits = set()
    exact_name_hits: List[IRSymbol] = []

    for f in doc.files:
        f_hay = (f.rel_path + " " + f.mod_key + " " + f.file_summary).lower()
        f_kw = sum(3 for kw in keywords if kw in f_hay)
        best_sym = 0
        for s in f.symbols:
            s_hay = " ".join([s.sym_id, s.local_key, s.name, s.summary, s.docstring, s.auto_hint]).lower()
            kw_hits = sum(5 for kw in keywords if kw in s_hay)
            exact_hit = any(kw == s.name.lower() or kw == s.local_key.lower() or kw == s.sym_id.lower() for kw in keywords)
            if exact_hit:
                kw_hits += 25
                exact_name_hits.append(s)
            if kw_hits > 0:
                direct_hits.add(s.sym_id)
            score = kw_hits * 2 + f_kw + min(s.hotness, 12)
            sym_scores[s.sym_id] = score
            if score > best_sym:
                best_sym = score
        dirty_boost = 10 if f.rel_path.replace("\\", "/").lower() in dirty_set else 0
        file_scores[f.rel_path] = f_kw * 2 + best_sym + min(f.hotness, 10) + dirty_boost

    # Boost 1-hop neighborhood around direct keyword hits
    neighbor_ids = set(direct_hits)
    for sid in direct_hits:
        sym = sym_by_id.get(sid)
        if sym:
            for nb in sym.callers[:4] + sym.callees[:4]:
                if nb in sym_by_id:
                    neighbor_ids.add(nb)
                    sym_scores[nb] = sym_scores.get(nb, 0) + 8
                    file_scores[sym_by_id[nb].rel_path] = file_scores.get(sym_by_id[nb].rel_path, 0) + 6

    ranked_files = sorted(doc.files, key=lambda f: (-file_scores.get(f.rel_path, 0), -f.hotness, f.rel_path))

    lines: List[str] = [header]
    used = len(header.encode("utf-8")) + 1

    # Add mandatory memory lines
    for ml in mem_must:
        need = len(ml.encode("utf-8")) + 1
        if used + need <= int(cap * 0.40):
            lines.append(ml)
            used += need
    for ml in mem_nice[:6]:
        need = len(ml.encode("utf-8")) + 1
        if used + need <= int(cap * 0.48):
            lines.append(ml)
            used += need

    # Pre-build optional inline blocks (short bodies + exact caller lines) reserving up to 35% of cap
    inline_blocks: List[str] = []
    inline_bytes = 0
    inline_budget = int(cap * 0.36) if (root and inline_top > 0) else 0
    if root and inline_budget > 300 and exact_name_hits:
        from .callgraph import find_caller_sites, read_slice_text

        # Sort exact symbol hits: short bodies first for inline code, hot symbols for caller trace
        uniq_exact = list({s.sym_id: s for s in exact_name_hits}.values())
        short_hits = sorted(
            [s for s in uniq_exact if 1 <= (s.end_line - s.start_line + 1) <= max_body_lines],
            key=lambda s: (s.end_line - s.start_line, -sym_scores.get(s.sym_id, 0)),
        )
        for s in short_hits[:inline_top]:
            body = read_slice_text(root, s.sym_id, sym_by_id, max_lines=max_body_lines)
            need = len(body.encode("utf-8")) + 2
            if inline_bytes + need <= inline_budget:
                inline_blocks.append(body)
                inline_bytes += need

        wants_callers = any(w in clean_task.lower() for w in ("caller", "call", "trace", "impact", "who", "uses"))
        if wants_callers:
            hot_exact = sorted(uniq_exact, key=lambda s: (-len(s.callers), -sym_scores.get(s.sym_id, 0)))
            for hs in hot_exact[:2]:
                rem_ib = inline_budget - inline_bytes
                if rem_ib < 250:
                    break
                c_txt = find_caller_sites(root, doc.files, sym_by_id, hs.sym_id, max_chars=min(rem_ib - 4, 1400), max_sites=8)
                need = len(c_txt.encode("utf-8")) + 2
                if inline_bytes + need <= inline_budget:
                    inline_blocks.append(c_txt)
                    inline_bytes += need

    map_limit = cap - inline_bytes - 90

    # Add top relevant files + symbols + routes + tables within remaining budget
    shown_files = 0
    seen_tables = set()
    for f in ranked_files:
        fh = format_file_header(f)
        fneed = len(fh.encode("utf-8")) + 1
        if used + fneed > map_limit:
            break
        lines.append(fh)
        used += fneed
        shown_files += 1

        f_syms = sorted(
            f.symbols,
            key=lambda s: (-(1 if s.sym_id in neighbor_ids else 0), -sym_scores.get(s.sym_id, 0), s.start_line),
        )
        max_per_file = 8 if any(s.sym_id in neighbor_ids for s in f.symbols) else 4
        for s in f_syms[:max_per_file]:
            sl = format_symbol_line(s)
            sneed = len(sl.encode("utf-8")) + 1
            if used + sneed <= map_limit:
                lines.append(sl)
                used += sneed
            else:
                break
        for rt in f.routes[:4]:
            rl = format_route_line(rt)
            rneed = len(rl.encode("utf-8")) + 1
            if used + rneed <= map_limit:
                lines.append(rl)
                used += rneed
        for tb in f.tables[:3]:
            if tb.name not in seen_tables:
                tl = format_table_line(tb)
                tneed = len(tl.encode("utf-8")) + 1
                if used + tneed <= map_limit:
                    seen_tables.add(tb.name)
                    lines.append(tl)
                    used += tneed

    if inline_blocks:
        lines.append("")
        lines.extend(inline_blocks)

    omitted = max(0, len(doc.files) - shown_files)
    if omitted > 0:
        lines.append("# +%d files omitted | use slice <mod>:<sym> or callers <sym> for exact lines" % omitted)

    return slice_utf8_bytes("\n".join(lines), cap)


def lint_symbol_names(
    doc: IRDocument,
    filter_paths: Optional[Sequence[str]] = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Check queryability & <verb>_<entity> naming hygiene across the project."""
    norm_filters = [p.replace("\\", "/").strip("/") for p in (filter_paths or []) if p and str(p).strip()]
    generic_hits: List[str] = []
    hot_undoc: List[str] = []
    top_level_by_name: Dict[str, List[str]] = {}

    for f in doc.files:
        rp = f.rel_path.replace("\\", "/")
        if norm_filters:
            if not any(rp == flt or rp.startswith(flt + "/") or flt in rp for flt in norm_filters):
                continue
        elif _LINT_SKIP_TEST_RE.search(rp):
            # Skip test/mock/parity/fixture files by default unless explicitly targeted in paths
            continue
        for s in f.symbols:
            if s.kind != "fn":
                continue
            bare = s.name.lstrip("_")
            low = bare.lower()
            line_span = max(1, s.end_line - s.start_line + 1)
            is_exempt = (s.cls_name is not None and (s.name in _EXEMPT_CLASS_METHODS or low in _EXEMPT_CLASS_METHODS))
            has_external_caller = any(not cid.startswith(f.mod_key + ":") for cid in s.callers)
            # Avoid spamming tiny file-local VFX/math helpers (e.g. `local function P(x)`, `KF(t, v)`) with 0 cross-file callers
            is_tiny_local = (s.cls_name is None and len(low) <= 2 and line_span <= 10 and not has_external_caller)
            if not is_exempt and not is_tiny_local and (low in _GENERIC_BARE_NAMES or len(low) <= 2):
                generic_hits.append("  generic %s (%s:%d) -> prefer <verb>_<entity>" % (s.sym_id, f.rel_path, s.start_line))
            if s.cls_name is None and not s.name.startswith("_") and low not in ("main",) and not is_tiny_local:
                top_level_by_name.setdefault(s.name, []).append(s.sym_id)
            if len(s.callers) >= 2 and s.summary_source not in ("cache", "doc") and not s.name.startswith("_"):
                hot_undoc.append(
                    "  undoc-hot %s (%s:%d) callers=%d -> add docstring or cache summary"
                    % (s.sym_id, f.rel_path, s.start_line, len(s.callers))
                )

    dup_hits: List[str] = []
    for name, sids in sorted(top_level_by_name.items()):
        if len(sids) >= 3:
            dup_hits.append("  dup-top '%s' in %d files: %s" % (name, len(sids), ", ".join(sids[:5])))

    total_issues = len(generic_hits) + len(dup_hits) + len(hot_undoc)
    out = [
        "# lint: %d findings (generic=%d, dup-top=%d, undoc-hot=%d)"
        % (total_issues, len(generic_hits), len(dup_hits), len(hot_undoc))
    ]
    if total_issues == 0:
        out.append("# OK: all symbols follow clean <verb>_<entity> queryable naming")
    else:
        out.extend(generic_hits[:25])
        out.extend(dup_hits[:15])
        out.extend(hot_undoc[:25])
    return slice_utf8_bytes("\n".join(out), max_chars)
