"""Fixed per-query-type policies for both arms (documented in docs/benchmarks/baseline-policies.md).

Each policy returns a list of (tool_label, output_text) — one entry per tool call an agent makes.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Tuple

from .baseline import Tools
from .client import MemIRServer

Calls = List[Tuple[str, str]]
DEF_RX = r"^\s*(async\s+def|def|class)\s+\w+"


# ------------------------------------------------------------------ MemIR arm
def memir_args(q: Dict, cwd: str) -> Tuple[str, Dict]:
    t = q["type"]
    if t == "outline":
        return "cm_read", {"op": "outline", "cwd": cwd, "paths": [q["file"]]}
    if t == "slice":
        return "cm_read", {"op": "slices", "cwd": cwd, "ranges": [f"{q['file']}:{q['symbol']}"]}
    if t == "search_files":
        return "cm_read", {"op": "search", "cwd": cwd, "pattern": "files:\\b" + q["ident"] + "\\b"}
    if t == "search_regex":
        return "cm_read", {"op": "search", "cwd": cwd, "pattern": "regex:" + q["pattern"]}
    if t == "search_glob":
        # MemIR's glob matches basenames; directory goes in `paths` (documented form).
        d, base = q["glob"].rsplit("/", 1)
        d = d.replace("/*", "")  # e.g. django/db/backends/* -> django/db/backends
        return "cm_read", {"op": "search", "cwd": cwd, "pattern": "glob:" + base, "paths": [d]}
    if t == "callers":
        return "cm_read", {"op": "map", "cwd": cwd, "pattern": "callers:" + q["symbol"]}
    if t == "impact":
        return "cm_read", {"op": "map", "cwd": cwd, "pattern": "impact:" + q["symbol"]}
    if t == "map":
        a = {"op": "map", "cwd": cwd}
        if q["package"] != ".":
            a["paths"] = [q["package"]]
        return "cm_read", a
    if t == "diff":
        return "cm_read", {"op": "diff", "cwd": cwd, "rev": q["rev"], "stat_only": bool(q["stat_only"])}
    raise ValueError(t)


def run_memir(q: Dict, server: MemIRServer, cwd: str) -> Tuple[Calls, List[float], bool]:
    tool, args = memir_args(q, cwd)
    r = server.call(tool, args)
    return [(f"{tool}:{args['op']}", r.text)], [r.ms], r.is_error


# ------------------------------------------------------------------ baseline arm
def _enclosing_def_lines(tools: Tools, rel: str) -> List[Tuple[int, str]]:
    out = tools.grep(DEF_RX, paths=[rel])
    rows = []
    for row in out.splitlines():
        _, ln, text = row.split(":", 2)
        rows.append((int(ln), text))
    return rows


def _callers_baseline(tools: Tools, name: str) -> Tuple[Dict[str, List[int]], Dict[str, List[Tuple[int, str]]]]:
    """grep `\\bname\\s*\\(` (non-def lines) then one def-line grep per hit file."""
    out = tools.grep(r"\b" + re.escape(name) + r"\s*\(", glob="*.py")
    hits: Dict[str, List[int]] = {}
    for row in out.splitlines():
        f, ln, text = row.split(":", 2)
        if re.match(r"\s*(async\s+def|def|class)\s", text):
            continue
        hits.setdefault(f, []).append(int(ln))
    defs = {f: _enclosing_def_lines(tools, f) for f in sorted(hits)}
    return hits, defs


def _enclosing_name(defs: List[Tuple[int, str]], line: int) -> str:
    best = None
    for ln, text in defs:
        if ln <= line:
            best = text
    if not best:
        return ""
    m = re.match(r"\s*(?:async\s+def|def|class)\s+(\w+)", best)
    return m.group(1) if m else ""


def _slice_end(lines: List[str], start: int) -> int:
    """Last line of the def starting at `start` (first later non-blank line at <= indent)."""
    head = lines[start - 1]
    ind = len(head) - len(head.lstrip())
    i = start
    # skip a multi-line signature: continue until a line ending with ':' at the def's paren depth
    depth = 0
    while i <= len(lines):
        depth += lines[i - 1].count("(") + lines[i - 1].count("[") - lines[i - 1].count(")") - lines[i - 1].count("]")
        if depth <= 0 and lines[i - 1].rstrip().endswith(":"):
            break
        i += 1
    end = i
    for j in range(i + 1, len(lines) + 1):
        s = lines[j - 1]
        if not s.strip():
            continue
        if len(s) - len(s.lstrip()) <= ind and not s.lstrip().startswith(("#", ")", "]")):
            break
        end = j
    return end


def run_baseline(q: Dict, tools: Tools) -> Calls:
    tools.reset()
    t = q["type"]
    if t == "outline":
        tools.read_range_all(q["file"])
    elif t == "slice":
        name = q["symbol"].split(".")[-1]
        hits = tools.grep_hits(r"^\s*(async\s+def|def|class)\s+" + re.escape(name) + r"\b", paths=[q["file"]])
        # pick the hit whose enclosing class chain matches the qualname (agent reads the grep output)
        lines = tools.lines(q["file"])
        start = hits[0][1] if hits else 1
        if len(hits) > 1 and "." in q["symbol"]:
            cls = q["symbol"].split(".")[-2]
            cls_lines = [ln for f, ln, txt in tools.grep_hits(r"^\s*class\s+" + re.escape(cls) + r"\b", paths=[q["file"]])]
            cand = [h[1] for h in hits if any(c < h[1] for c in cls_lines)]
            if cand and cls_lines:
                c0 = max(c for c in cls_lines if c < cand[0]) if any(c < cand[0] for c in cls_lines) else cls_lines[0]
                cand = [h for h in cand if h > c0]
                start = cand[0] if cand else start
        # read in 100-line chunks until the body has visibly ended (or EOF)
        end_needed = _slice_end(lines, start)
        cur = start
        while True:
            hi = min(len(lines), cur + 99)
            tools.read_file(q["file"], cur, hi)
            if hi >= min(len(lines), end_needed + 1) or hi >= len(lines):
                break
            cur = hi + 1
    elif t == "search_files":
        tools.grep(r"\b" + re.escape(q["ident"]) + r"\b", files_only=True)
    elif t == "search_regex":
        tools.grep(q["pattern"], glob="*.py")
    elif t == "search_glob":
        tools.glob(q["glob"])
    elif t == "callers":
        _callers_baseline(tools, q["symbol"].split(".")[-1])
    elif t == "impact":
        name = q["symbol"].split(".")[-1]
        hits, defs = _callers_baseline(tools, name)
        hop1 = sorted({_enclosing_name(defs[f], ln) for f in hits for ln in hits[f]} - {""})
        for n in hop1:
            if n != name:
                _callers_baseline(tools, n)
        names = sorted(set(hop1) | {name})
        test_dirs = sorted({f.split("/", 1)[0] for f in tools.files if f.startswith(("tests/", "test/"))}) or None
        tools.grep(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b", paths=test_dirs, files_only=True)
    elif t == "map":
        pkg = "" if q["package"] == "." else q["package"]
        tools.list_dir(pkg)
        pref = (pkg.rstrip("/") + "/") if pkg else ""
        for f in [f for f in tools.files if f.endswith(".py") and f.startswith(pref) and "/" not in f[len(pref):]]:
            tools.grep(r"^(async\s+def|def|class)\s+\w+", paths=[f])
    elif t == "diff":
        # --numstat: full paths + per-file +/- (plain --stat elides long paths at 80 columns)
        tools.run(["git", "diff", "--numstat", q["rev"], "HEAD"])
        if not q["stat_only"]:
            tools.run(["git", "diff", q["rev"], "HEAD"])
    else:
        raise ValueError(t)
    return [(c["tool"], c["out"]) for c in tools.calls]
