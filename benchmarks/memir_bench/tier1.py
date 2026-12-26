"""Tier 1 runner: context cost, latency, accuracy, edit helpers, session replay, resident schema cost."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import paths, checkers, envinfo, policies, scrub
from .baseline import Tools
from .client import MemIRServer
from .querygen import load_queries, load_ground_truth
from . import symbols, groundtruth as gt

_ENC: Dict[str, object] = {}


def tokens(text: str) -> Tuple[int, int]:
    os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(paths.CACHE / "tiktoken"))
    import tiktoken

    for name in ("o200k_base", "cl100k_base"):
        if name not in _ENC:
            _ENC[name] = tiktoken.get_encoding(name)
    return (len(_ENC["o200k_base"].encode(text, disallowed_special=())),
            len(_ENC["cl100k_base"].encode(text, disallowed_special=())))


def server_env(state_dir: Path) -> Dict[str, str]:
    """Plugin defaults (split mode, no sandbox) + an isolated compact-epoch file (spec R2)."""
    state_dir.mkdir(parents=True, exist_ok=True)
    return {"CODEMODE_COMPACT_EPOCH_FILE": str(state_dir / ".compact_epoch")}


def _write_jsonl(path: Path, rows: List[Dict]) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def _clean_memir_cache(root: Path) -> None:
    d = root / ".memir"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def _stats(xs: List[float]) -> Dict[str, float]:
    s = sorted(xs)
    if not s:
        return {}
    p90 = s[min(len(s) - 1, int(round(0.9 * (len(s) - 1))))]
    return {"n": len(s), "median": round(statistics.median(s), 2), "p90": round(p90, 2), "min": round(s[0], 2)}


# ---------------------------------------------------------------- context cost + completeness
def run_cost(repo: str, roots: Dict[str, str], env: Dict[str, str], log,
             queries_dir: Optional[Path] = None, memir_dir: Optional[Path] = None) -> List[Dict]:
    root = paths.corpus_dir(repo)
    qs = load_queries(repo, queries_dir=queries_dir)
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    rows: List[Dict] = []
    tools = Tools(root)
    _clean_memir_cache(root)
    with MemIRServer(mdir, env=env, timeout=300) as srv:
        seen_keys: Set[str] = set()
        for q in qs:
            tool, args = policies.memir_args(q, str(root))
            key = json.dumps([tool, args], sort_keys=True)
            assert key not in seen_keys, f"duplicate MemIR call {key} would trigger dedup"
            seen_keys.add(key)
            calls, ms, err = policies.run_memir(q, srv, str(root))
            rows.append(_row(q, "memir", calls, roots, err))
            b_calls = policies.run_baseline(q, tools)
            rows.append(_row(q, "baseline", b_calls, roots, False))
            log(f"  {q['qid']:<22} memir={rows[-2]['bytes_norm']:>7}B {'PASS' if rows[-2]['pass'] else 'FAIL'} | "
                f"baseline={rows[-1]['bytes_norm']:>7}B {'PASS' if rows[-1]['pass'] else 'FAIL'}")
    _clean_memir_cache(root)
    return rows


def _row(q: Dict, arm: str, calls: List[Tuple[str, str]], roots: Dict[str, str], err: bool) -> Dict:
    raw = "\n".join(t for _, t in calls)
    norm = scrub.normalize(raw, roots)
    ok, detail = (False, "tool error: " + norm[:200]) if err else checkers.check(q, norm)
    o200, cl100 = tokens(norm)
    return {"qid": q["qid"], "repo": q["repo"], "type": q["type"], "arm": arm, "calls": len(calls),
            "tools": [c for c, _ in calls], "bytes_raw": len(raw.encode("utf-8")), "bytes_norm": len(norm.encode("utf-8")),
            "tok_o200k": o200, "tok_cl100k": cl100, "pass": bool(ok), "detail": detail,
            "text_sha1": hashlib.sha1(norm.encode("utf-8")).hexdigest()}


# ---------------------------------------------------------------- latency
LAT_TYPES = ["map", "outline", "slice", "search_files", "diff", "callers", "impact"]


def run_latency(repo: str, env_factory, cold_n: int, warm_n: int, log,
                queries_dir: Optional[Path] = None, memir_dir: Optional[Path] = None) -> List[Dict]:
    root = paths.corpus_dir(repo)
    qs = load_queries(repo, queries_dir=queries_dir)
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    rows = []
    for t in LAT_TYPES:
        q = next(x for x in qs if x["type"] == t)
        tool, args = policies.memir_args(q, str(root))
        for c in range(cold_n):
            _clean_memir_cache(root)
            env = env_factory(f"cold-{repo}-{t}-{c}")
            srv = MemIRServer(mdir, env=env, timeout=600).start()
            try:
                r = srv.call(tool, args)
                rows.append({"repo": repo, "op": t, "phase": "cold", "rep": c, "ms": round(r.ms, 2),
                             "spawn_ms": round(srv.spawn_ms, 2), "error": r.is_error})
                if c == cold_n - 1:
                    for w in range(warm_n):
                        srv.call("py_reset", {"session": "default"})  # clears cm_read dedup (not timed)
                        r2 = srv.call(tool, args)
                        rows.append({"repo": repo, "op": t, "phase": "warm", "rep": w, "ms": round(r2.ms, 2),
                                     "error": r2.is_error, "dedup_hit": "dedup" in r2.text.lower()[:200]})
            finally:
                srv.stop()
        cold = [r["ms"] for r in rows if r["op"] == t and r["phase"] == "cold"]
        warm = [r["ms"] for r in rows if r["op"] == t and r["phase"] == "warm"]
        log(f"  latency {repo}/{t}: cold med {_stats(cold).get('median')} ms, warm med {_stats(warm).get('median')} ms")
    _clean_memir_cache(root)
    return rows


# ---------------------------------------------------------------- accuracy (callers P/R/F1)
_SITE_RX = re.compile(r"^\s+([^\s:\[]+\.py):(\d+)(?: \[([^\]]*)\])?")  # no [..] => module-level site
_FILE_MORE_RX = re.compile(r"^\s+([^\s:\[]+\.py) \(\+\d+ more sites in file\)")


def parse_memir_callers(text: str) -> Tuple[Set[Tuple[str, str]], Set[str], bool]:
    pairs, files = set(), set()
    truncated = False
    for line in text.splitlines():
        m = _SITE_RX.match(line)
        if m:
            enc = m.group(3).split(":", 1)[-1] if m.group(3) else "<module>"
            pairs.add((m.group(1), enc or "<module>"))
            files.add(m.group(1))
            continue
        m = _FILE_MORE_RX.match(line)
        if m:
            files.add(m.group(1))
            truncated = True
        if "more call sites omitted" in line or "more files omitted" in line:
            truncated = True
    return pairs, files, truncated


def _mod_pairs(pairs: Set[Tuple[str, str]]) -> Set[Tuple[str, str]]:
    # MemIR labels module-level code differently; compare module-level sites by file only.
    return {(f, "<module>" if q in ("<module>", "", "<top>") else q) for f, q in pairs}


def run_accuracy(repo: str, env: Dict[str, str], log,
                 ground_truth_dir: Optional[Path] = None, memir_dir: Optional[Path] = None) -> List[Dict]:
    root = paths.corpus_dir(repo)
    gold_rows = load_ground_truth(repo, ground_truth_dir=ground_truth_dir)
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    tools = Tools(root)
    idx = symbols.index_repo(root, tools.files)
    rows = []
    _clean_memir_cache(root)
    with MemIRServer(mdir, env=env, timeout=300) as srv:
        for g in gold_rows:
            gold = _mod_pairs({tuple(c) for c in g["callers"]})
            gold_files = {f for f, _ in gold}
            r = srv.call("cm_read", {"op": "map", "cwd": str(root), "pattern": "callers:" + g["symbol"]})
            pairs, files, trunc = parse_memir_callers(r.text)
            pairs = _mod_pairs(pairs)
            # grep oracle: every `name(` call-looking line, enclosing function from the ast index
            hits = tools.grep_hits(r"\b" + re.escape(g["name"]) + r"\s*\(", glob="*.py")
            gp = set()
            for f, ln, txt in hits:
                if re.match(r"\s*(async\s+def|def|class)\s", txt):
                    continue
                enc = symbols.enclosing(idx.get(f, []), ln)
                gp.add((f, enc.qualname if enc else "<module>"))
            row = {"repo": repo, "symbol": g["symbol"], "file": g["file"], "bucket": g["bucket"],
                   "gold_n": len(gold), "memir_truncated": trunc, "memir_error": r.is_error}
            for arm, pp, pf in (("memir", pairs, files), ("grep", gp, {f for f, _ in gp})):
                p, rc, f1 = checkers.prf(pp, gold)
                fp, fr, ff = checkers.prf(pf, gold_files)
                row[arm] = {"pairs_p": round(p, 4), "pairs_r": round(rc, 4), "pairs_f1": round(f1, 4),
                            "files_p": round(fp, 4), "files_r": round(fr, 4), "files_f1": round(ff, 4),
                            "pred_n": len(pp),
                            "fp": sorted([list(x) for x in pp - gold])[:50], "fn": sorted([list(x) for x in gold - pp])[:50]}
            rows.append(row)
        log(f"  accuracy {repo}: {len(rows)} symbols")
    _clean_memir_cache(root)
    return rows


# ---------------------------------------------------------------- edit helpers
EDIT_HUNKS = [
    ("src/requests/status_codes.py", "codes: LookupDict[int] = LookupDict(name=\"status_codes\")", "codes: LookupDict[int] = LookupDict(name=\"status_codes\")  # bench-edit-1"),
    ("src/requests/__version__.py", "__title__ = \"requests\"", "__title__ = \"requests\"  # bench-edit-2"),
    ("src/requests/__version__.py", "__license__ = \"Apache-2.0\"", "__license__ = \"Apache-2.0\"  # bench-edit-3"),
    ("src/requests/hooks.py", "HOOKS: list[str] = [\"response\"]", "HOOKS: list[str] = [\"response\"]  # bench-edit-4"),
    ("src/requests/hooks.py", "    return {event: [] for event in HOOKS}", "    return {event: [] for event in HOOKS}  # bench-edit-5"),
]
VERIFY = "python -m compileall -q src/requests"


def _hash_tree(root: Path, files: List[str]) -> Dict[str, str]:
    return {f: hashlib.sha1((root / f).read_bytes()).hexdigest() for f in sorted(set(files))}


def run_edits(env: Dict[str, str], roots: Dict[str, str], log, memir_dir: Optional[Path] = None) -> List[Dict]:
    src = paths.corpus_dir("requests")
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    rows = []
    for scenario in ("success", "atomicity"):
        hunks = list(EDIT_HUNKS)
        if scenario == "atomicity":
            hunks = hunks[:4] + [("src/requests/hooks.py", "THIS TEXT DOES NOT EXIST", "x")]
        files = [h[0] for h in hunks]
        for arm in ("memir", "baseline"):
            tmp = Path(tempfile.mkdtemp(prefix="memir-bench-edit-", dir=str(paths.CACHE)))
            work = tmp / "requests"
            shutil.copytree(src, work, ignore=shutil.ignore_patterns(".git", ".memir"))
            subprocess.run(["git", "init", "-q"], cwd=str(work), check=True)
            subprocess.run(["git", "add", "-A"], cwd=str(work), check=True)
            before = _hash_tree(work, files)
            r_roots = dict(roots, **{"<REPO>": str(work)})
            t0 = time.perf_counter()
            if arm == "memir":
                edits = [{"path": f, "old": o, "new": n} for f, o, n in hunks]
                code = f"apply_edits({json.dumps(edits)}, verify={VERIFY!r})"
                with MemIRServer(mdir, env=env, timeout=300) as srv:
                    t0 = time.perf_counter()
                    r = srv.call("py_exec", {"code": code, "cwd": str(work)})
                    ms = (time.perf_counter() - t0) * 1000.0
                outs = [r.text]
                tool_calls = 1
            else:
                tools = Tools(work)
                for f, o, n in hunks:
                    tools.edit_file(f, o, n)
                tools.run(VERIFY.split())
                ms = (time.perf_counter() - t0) * 1000.0
                outs = [c["out"] for c in tools.calls]
                tool_calls = len(tools.calls)
            after = _hash_tree(work, files)
            changed = sorted(f for f in before if before[f] != after[f])
            norm = scrub.normalize("\n".join(outs), r_roots)
            o200, cl100 = tokens(norm)
            if scenario == "success":
                applied = all(n in (work / f).read_text(encoding="utf-8") for f, o, n in hunks)
                ok = applied
                outcome = "all hunks applied" if applied else "incomplete"
            else:
                ok = not changed
                outcome = "rolled back (no file changed)" if not changed else f"PARTIAL: {len(changed)} file(s) modified"
            rows.append({"scenario": scenario, "arm": arm, "calls": tool_calls, "bytes_norm": len(norm.encode("utf-8")),
                         "tok_o200k": o200, "tok_cl100k": cl100, "ms": round(ms, 2), "ok": ok, "outcome": outcome,
                         "excerpt": norm[:300]})
            log(f"  edits {scenario}/{arm}: calls={tool_calls} bytes={rows[-1]['bytes_norm']} ok={ok} ({outcome})")
            shutil.rmtree(tmp, ignore_errors=True)
    return rows


# ---------------------------------------------------------------- session replay (dedup on)
def run_replay(env: Dict[str, str], roots: Dict[str, str], log, memir_dir: Optional[Path] = None) -> List[Dict]:
    repo = "requests"
    root = paths.corpus_dir(repo)
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    qs = {q["qid"]: q for q in load_queries(repo, queries_dir=paths.QUERIES)}
    # Six reads whose output is >= 1,500 B (dedup's floor), then the agent re-reads four of them.
    pick = ["requests-outline-02", "requests-outline-06", "requests-outline-07", "requests-outline-08",
            "requests-slice-01", "requests-callers-05"]
    order = [qs[p] for p in pick]
    seq = order + order[:4]
    rows = []
    for mode in ("dedup_on", "dedup_off"):
        _clean_memir_cache(root)
        with MemIRServer(mdir, env=env, timeout=300) as srv:
            for i, q in enumerate(seq):
                if mode == "dedup_off":
                    srv.call("py_reset", {"session": "default"})
                tool, args = policies.memir_args(q, str(root))
                r = srv.call(tool, args)
                norm = scrub.normalize(r.text, roots)
                rows.append({"mode": mode, "step": i, "qid": q["qid"], "bytes_norm": len(norm.encode("utf-8")),
                             "tok_o200k": tokens(norm)[0]})
    _clean_memir_cache(root)
    on = sum(r["bytes_norm"] for r in rows if r["mode"] == "dedup_on")
    off = sum(r["bytes_norm"] for r in rows if r["mode"] == "dedup_off")
    log(f"  replay: dedup_on={on}B dedup_off={off}B")
    return rows


# ---------------------------------------------------------------- resident tools/list cost
def run_schema(state: Path, memir_dir: Optional[Path] = None) -> List[Dict]:
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    rows = []
    for mode in ("split", "readonly", "minimal"):
        env = server_env(state / f"schema-{mode}")
        env["CODEMODE_MODE"] = mode
        with MemIRServer(mdir, env=env, timeout=60) as srv:
            raw = srv.list_tools_raw()
            names = [t["name"] for t in srv.list_tools()]
        o200, cl100 = tokens(raw)
        rows.append({"mode": mode, "tools": names, "bytes": len(raw.encode("utf-8")), "tok_o200k": o200, "tok_cl100k": cl100,
                     "spawn_ms": round(srv.spawn_ms, 2)})
    return rows


# ---------------------------------------------------------------- orchestration
def _file_hashes(directory: Path, repos: List[str]) -> Dict[str, str]:
    out = {}
    for r in repos:
        p = directory / f"{r}.jsonl"
        if p.exists():
            out[f"{r}.jsonl"] = hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return out


def run(repos: List[str], quick: bool = False, run_id: Optional[str] = None, log=print,
        queries_dir: Optional[Path] = None, ground_truth_dir: Optional[Path] = None,
        query_set: str = "original", memir_dir: Optional[Path] = None,
        skip_latency: bool = False, skip_extras: bool = False) -> Path:
    run_id = run_id or _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ("-quick" if quick else "")
    qdir = Path(queries_dir) if queries_dir is not None else paths.QUERIES
    gtdir = Path(ground_truth_dir) if ground_truth_dir is not None else paths.GROUND_TRUTH
    mdir = Path(memir_dir) if memir_dir is not None else paths.MEMIR_DIR
    out = paths.RESULTS / run_id
    out.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="state-", dir=str(paths.CACHE)))
    roots = scrub.default_roots({f"<CORPUS:{r}>": str(paths.corpus_dir(r)) for r in repos})
    # Corpus paths normalize to <REPO> in per-query text (one repo per query).
    env = server_env(state / "main")
    t_start = time.time()
    cost, lat, acc = [], [], []
    for repo in repos:
        r_roots = dict(roots, **{"<REPO>": str(paths.corpus_dir(repo))})
        log(f"[cost] {repo} ({query_set})")
        cost += run_cost(repo, r_roots, env, log, queries_dir=qdir, memir_dir=mdir)
        if not skip_latency:
            log(f"[latency] {repo}")
            lat += run_latency(repo, lambda tag: server_env(state / tag), 1 if quick else 3, 3 if quick else 10,
                               log, queries_dir=qdir, memir_dir=mdir)
        if not (quick and repo == "django"):
            log(f"[accuracy] {repo} ({query_set})")
            acc += run_accuracy(repo, env, log, ground_truth_dir=gtdir, memir_dir=mdir)
    _write_jsonl(out / "queries.jsonl", cost)
    _write_jsonl(out / "latency.jsonl", lat)
    _write_jsonl(out / "accuracy.jsonl", acc)
    if not skip_extras:
        log("[edits]")
        _write_jsonl(out / "edits.jsonl", run_edits(env, roots, log, memir_dir=mdir) if "requests" in repos else [])
        log("[replay]")
        _write_jsonl(out / "replay.jsonl", run_replay(env, roots, log, memir_dir=mdir) if "requests" in repos else [])
        log("[schema]")
        _write_jsonl(out / "schema.jsonl", run_schema(state, memir_dir=mdir))
    envj = envinfo.collect(env, memir_dir=mdir)
    envj["server_env"] = {k: scrub.normalize(v, roots) for k, v in envj["server_env"].items()}
    envj["run"] = {"run_id": run_id, "repos": repos, "quick": quick, "query_set": query_set,
                   "queries_sha256": _file_hashes(qdir, repos),
                   "ground_truth_sha256": _file_hashes(gtdir, repos),
                   "started_utc": _dt.datetime.utcfromtimestamp(t_start).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "duration_s": round(time.time() - t_start, 1)}
    (out / "environment.json").write_text(json.dumps(envj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    shutil.rmtree(state, ignore_errors=True)
    return out
