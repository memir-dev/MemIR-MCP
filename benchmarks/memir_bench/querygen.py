"""Deterministic Tier 1 query + ground-truth generation (seeded; output committed).

Run: python -m benchmarks.memir_bench gen-queries [--repo R]
Per repo (~40 queries): outline 8, slice 8, search 8 (5 identifier->files, 2 regex, 1 glob),
callers 6 (2 per fan-in tertile), impact 4, map 3 (hand-picked), diff 3 (hand-picked).
Accuracy sample: 20 symbols/repo stratified by grep fan-in tertile (7/7/6) -> 60 total.
"""
from __future__ import annotations

import json
import random
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from . import paths, symbols, groundtruth as gt
from .baseline import Tools

SEED = 20261219
HELDOUT_SEED = 20261226
HELDOUT2_SEED = 20261227

REPOS = {
    "requests": {"src": ["src/requests"], "map": ["src/requests", "tests", "tests/testserver"], "glob": "tests/test_*.py",
                 "diff": [{"rev": "HEAD~5", "stat_only": True}, {"rev": "HEAD~40", "stat_only": True}, {"rev": "HEAD~3", "stat_only": False}]},
    "flask": {"src": ["src/flask"], "map": ["src/flask", "src/flask/sansio", "tests"], "glob": "tests/test_*.py",
              "diff": [{"rev": "HEAD~5", "stat_only": True}, {"rev": "HEAD~60", "stat_only": True}, {"rev": "HEAD~2", "stat_only": False}]},
    "django": {"src": ["django"], "map": ["django/utils", "django/db/migrations", "django/core/cache/backends"], "glob": "django/db/backends/*/base.py",
               "diff": [{"rev": "HEAD~5", "stat_only": True}, {"rev": "HEAD~15", "stat_only": True}, {"rev": "HEAD~2", "stat_only": False}]},
}


def glob_regex(pat: str) -> "re.Pattern":
    """Path glob where `*` never crosses `/` and `**/` matches zero or more directories."""
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out += "(?:[^/]+/)*"
            i += 3
        elif pat[i] == "*":
            out += "[^/]*"
            i += 1
        elif pat[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pat[i])
            i += 1
    return re.compile(out + r"\Z")


def _rng(repo: str, salt: str, seed: int = SEED) -> random.Random:
    return random.Random(f"{seed}:{repo}:{salt}")


def _in(prefixes: List[str], f: str) -> bool:
    return any(f == p or f.startswith(p.rstrip("/") + "/") for p in prefixes)


def _fanin_counts(tools: Tools, names: List[str]) -> Dict[str, int]:
    """Number of `name(` call-looking lines across all git-tracked .py files (cheap stratifier)."""
    py = [f for f in tools.files if f.endswith(".py")]
    counts = {n: 0 for n in names}
    rx = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True)) + r")\s*\(")
    for f in py:
        for line in tools.lines(f):
            s = line.lstrip()
            if s.startswith("def ") or s.startswith("async def ") or s.startswith("class "):
                continue
            for m in rx.finditer(line):
                counts[m.group(1)] += 1
    return counts


def _tertiles(items: List[str], counts: Dict[str, int]):
    srt = sorted(items, key=lambda q: (counts[q], q))
    n = len(srt)
    return {"low": srt[: n // 3], "medium": srt[n // 3: 2 * n // 3], "high": srt[2 * n // 3:]}


def generate(repo: str, seed: int = SEED) -> Dict[str, List[Dict]]:
    cfg = REPOS[repo]
    root = paths.corpus_dir(repo)
    tools = Tools(root)
    idx = symbols.index_repo(root, tools.files)
    src_files = sorted(f for f in idx if _in(cfg["src"], f) and not gt.is_test_path(f))
    test_files = sorted(f for f in tools.files if f.endswith(".py") and gt.is_test_path(f))
    queries: List[Dict] = []

    # outline: files with >=3 top-level symbols
    cand = [f for f in src_files if sum(1 for s in idx[f] if s.toplevel) >= 3]
    for i, f in enumerate(sorted(_rng(repo, "outline", seed).sample(cand, min(8, len(cand))))):
        tops = [(s.name, s.start) for s in idx[f] if s.toplevel]
        queries.append({"qid": f"{repo}-outline-{i+1:02d}", "repo": repo, "type": "outline", "file": f,
                        "gold": {"toplevel": tops}})

    # slice: functions/methods 5..150 lines, unique qualname in file
    pool = []
    for f in src_files:
        qn = [s.qualname for s in idx[f]]
        for s in idx[f]:
            if s.kind != "class" and 5 <= (s.end - s.start + 1) <= 150 and qn.count(s.qualname) == 1:
                pool.append(s)
    for i, s in enumerate(sorted(_rng(repo, "slice", seed).sample(pool, 8), key=lambda s: (s.file, s.start))):
        body = [l.strip() for l in tools.lines(s.file)[s.start - 1: s.end] if l.strip()]
        queries.append({"qid": f"{repo}-slice-{i+1:02d}", "repo": repo, "type": "slice", "file": s.file,
                        "symbol": s.qualname, "gold": {"start": s.start, "end": s.end, "lines": body}})

    # search: identifier -> files (2..40 files contain it), regex, glob
    names = sorted({s.name for f in src_files for s in idx[f] if len(s.name) >= 6 and not s.name.startswith("__")})
    file_hits = {}
    rng = _rng(repo, "search", seed)
    rng.shuffle(names)
    for n in names:
        rx = re.compile(r"\b" + re.escape(n) + r"\b")
        hits = []
        for f in tools.files:
            try:
                if rx.search((root / f).read_text(encoding="utf-8", errors="strict")):
                    hits.append(f)
            except (UnicodeDecodeError, OSError):
                continue
        if 2 <= len(hits) <= 40:
            file_hits[n] = hits
        if len(file_hits) >= 5:
            break
    for i, (n, hits) in enumerate(sorted(file_hits.items())):
        queries.append({"qid": f"{repo}-search-{i+1:02d}", "repo": repo, "type": "search_files", "ident": n,
                        "gold": {"files": sorted(hits)}})
    # regex: "lines that raise <Exception>(" for an exception class defined in src, and "<ident> =" assignments
    exc = sorted({s.name for f in src_files for s in idx[f] if s.kind == "class" and s.name.endswith(("Error", "Exception", "Warning"))})
    regex_pats = []
    if exc:
        regex_pats.append(r"raise " + _rng(repo, "regex1", seed).choice(exc) + r"\(")
    attr = sorted({s.name for f in src_files for s in idx[f] if s.kind == "method" and not s.name.startswith("_") and len(s.name) >= 5})
    py_text = "\n".join("\n".join(tools.lines(f)) for f in tools.files if f.endswith(".py"))
    attr = [a for a in attr if re.search(r"\." + re.escape(a) + r"\(", py_text)]  # require >= 1 hit
    regex_pats.append(r"\." + _rng(repo, "regex2", seed).choice(attr) + r"\(")
    for j, pat in enumerate(regex_pats):
        rx = re.compile(pat)
        gold = []
        for f in tools.files:
            if not f.endswith(".py"):
                continue
            for k, line in enumerate(tools.lines(f), 1):
                if rx.search(line):
                    gold.append(f"{f}:{k}")
        queries.append({"qid": f"{repo}-search-{len(file_hits)+j+1:02d}", "repo": repo, "type": "search_regex",
                        "pattern": pat, "gold": {"hits": gold}})
    gpat = cfg["glob"]
    grx = glob_regex(gpat)
    gold = sorted(f for f in tools.files if grx.match(f))
    queries.append({"qid": f"{repo}-search-{len(file_hits)+len(regex_pats)+1:02d}", "repo": repo, "type": "search_glob",
                    "glob": gpat, "gold": {"files": gold}})

    # accuracy sample (callers/impact): functions & methods in src, stratified by fan-in
    cand_syms = [s for f in src_files for s in idx[f] if s.kind in ("function", "method") and not s.name.startswith("__")
                 and len(s.name) >= 4]
    counts = _fanin_counts(tools, [s.name for s in cand_syms])
    cand_syms = [s for s in cand_syms if counts[s.name] >= 1]
    keyed = {f"{s.file}::{s.qualname}": s for s in cand_syms}
    terts = _tertiles(list(keyed), {k: counts[v.name] for k, v in keyed.items()})
    acc = []
    for bucket, k in (("low", 7), ("medium", 7), ("high", 6)):
        picks = sorted(_rng(repo, "acc-" + bucket, seed).sample(terts[bucket], min(k, len(terts[bucket]))))
        for key in picks:
            acc.append((bucket, keyed[key]))
    gold_rows = []
    for bucket, s in acc:
        callers = gt.direct_callers(root, s, idx)
        gold_rows.append({"repo": repo, "file": s.file, "symbol": s.qualname, "name": s.name, "kind": s.kind,
                          "bucket": bucket, "grep_fanin": counts[s.name],
                          "callers": sorted([list(c) for c in callers])})
    # callers queries: first 2 per bucket; impact: first low/medium items with >=1 caller
    by_b = {b: [r for r in gold_rows if r["bucket"] == b] for b in ("low", "medium", "high")}
    ci = 0
    for b in ("low", "medium", "high"):
        for r in [r for r in by_b[b] if r["callers"]][:2]:
            ci += 1
            queries.append({"qid": f"{repo}-callers-{ci:02d}", "repo": repo, "type": "callers", "file": r["file"],
                            "symbol": r["symbol"], "bucket": b, "gold": {"callers": r["callers"]}})
    ii = 0
    for r in [r for r in by_b["low"] + by_b["medium"] if r["callers"]][:4]:
        s = gt.find_sym(idx, r["file"], r["symbol"])
        hop1 = {tuple(c) for c in r["callers"]}
        files, hop2 = gt.impact_files(root, s, idx, hop1, test_files)
        ii += 1
        queries.append({"qid": f"{repo}-impact-{ii:02d}", "repo": repo, "type": "impact", "file": r["file"],
                        "symbol": r["symbol"], "gold": {"files": sorted(files), "hop2": sorted([list(h) for h in hop2])}})

    # map (hand-picked packages)
    for i, pkg in enumerate(cfg["map"]):
        pref = "" if pkg == "." else pkg.rstrip("/") + "/"
        mods = sorted(f for f in tools.files if f.endswith(".py") and f.startswith(pref) and "/" not in f[len(pref):])
        pub = {m: [s.name for s in idx.get(m, []) if s.toplevel and not s.name.startswith("_")] for m in mods}
        queries.append({"qid": f"{repo}-map-{i+1:02d}", "repo": repo, "type": "map", "package": pkg,
                        "gold": {"modules": mods, "public": pub}})

    # diff (hand-picked ranges inside the pinned clone depth)
    for i, d in enumerate(cfg["diff"]):
        ns = subprocess.run(["git", "diff", "--numstat", d["rev"], "HEAD"], cwd=str(root), capture_output=True, text=True,
                            encoding="utf-8", check=True).stdout
        changed = [ln.split("\t", 2)[2] for ln in ns.splitlines() if ln.count("\t") >= 2]
        gold = {"files": changed}
        if not d["stat_only"]:
            full = subprocess.run(["git", "diff", d["rev"], "HEAD"], cwd=str(root), capture_output=True, text=True,
                                  encoding="utf-8", check=True).stdout
            gold["added"] = sorted({l[1:].strip() for l in full.splitlines()
                                    if l.startswith("+") and not l.startswith("+++") and l[1:].strip()})
        queries.append({"qid": f"{repo}-diff-{i+1:02d}", "repo": repo, "type": "diff", "rev": d["rev"],
                        "stat_only": d["stat_only"], "gold": gold})
    return {"queries": queries, "ground_truth": gold_rows}


def write(repo: str, seed: int = SEED, queries_dir: Optional[Path] = None,
          ground_truth_dir: Optional[Path] = None) -> Dict[str, int]:
    res = generate(repo, seed=seed)
    qdir = Path(queries_dir) if queries_dir is not None else paths.QUERIES
    gtdir = Path(ground_truth_dir) if ground_truth_dir is not None else paths.GROUND_TRUTH
    qdir.mkdir(parents=True, exist_ok=True)
    gtdir.mkdir(parents=True, exist_ok=True)
    with open(qdir / f"{repo}.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for q in res["queries"]:
            fh.write(json.dumps(q, ensure_ascii=False, sort_keys=True) + "\n")
    with open(gtdir / f"{repo}.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for r in res["ground_truth"]:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    return {"queries": len(res["queries"]), "ground_truth": len(res["ground_truth"])}


def load_queries(repo: str, queries_dir: Optional[Path] = None) -> List[Dict]:
    qdir = Path(queries_dir) if queries_dir is not None else paths.QUERIES
    with open(qdir / f"{repo}.jsonl", encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def load_ground_truth(repo: str, ground_truth_dir: Optional[Path] = None) -> List[Dict]:
    gtdir = Path(ground_truth_dir) if ground_truth_dir is not None else paths.GROUND_TRUTH
    with open(gtdir / f"{repo}.jsonl", encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]
