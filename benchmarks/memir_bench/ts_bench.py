"""TypeScript Tier 1 benchmark: outline, slice, search (callers/impact out of scope).

Ground truth uses the official TypeScript Compiler API via Node (`ts_symbols.mjs`),
completely independent of MemIR.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import random
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import checkers, envinfo, paths, policies, scrub
from .baseline import Tools
from .client import MemIRServer
from .querygen import glob_regex
from .tier1 import _clean_memir_cache, _stats, _write_jsonl, server_env, tokens

TS_SEED = 20261226
TS_LAT_TYPES = ["outline", "slice", "search_files"]


def load_ts_manifest() -> Dict:
    return json.loads(paths.TS_MANIFEST.read_text(encoding="utf-8"))


def fetch_ts(repos: Optional[List[str]] = None) -> Dict[str, str]:
    from .fetch import _clone

    m = load_ts_manifest()
    wanted = repos or list(m["repos"].keys())
    out = {}
    for name in wanted:
        c = m["repos"][name]
        out[name] = _clone(c["url"], c["tag"], paths.corpus_dir(name), c["depth"], c["commit"])
    return out


def index_ts_repo(root: Path, files: List[str], ts_module: Optional[str] = None) -> Tuple[str, Dict[str, List[Dict]]]:
    ts_files = [f for f in files if f.endswith(".ts") or f.endswith(".tsx")]
    cmd = ["node", str(paths.PKG / "ts_symbols.mjs"), "--root", str(root)]
    if ts_module:
        cmd += ["--ts", ts_module]
    p = subprocess.run(cmd, input=json.dumps(ts_files), capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        raise RuntimeError(
            f"ts_symbols.mjs failed (exit={p.returncode}): {(p.stderr or p.stdout or '').strip()}"
        )
    data = json.loads(p.stdout)
    return str(data.get("ts_version", "")), data.get("symbols", {})


def _is_ts_test(rel: str) -> bool:
    low = rel.lower()
    parts = low.split("/")
    base = parts[-1]
    return (
        any(p in ("test", "tests", "__tests__", "benchmarks", "build") for p in parts[:-1])
        or base.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx", ".d.ts"))
    )


def _rng(repo: str, salt: str, seed: int = TS_SEED) -> random.Random:
    return random.Random(f"ts:{seed}:{repo}:{salt}")


def generate_ts_queries(repo: str = "hono", seed: int = TS_SEED) -> Dict[str, object]:
    m = load_ts_manifest()
    cfg = m["repos"][repo]
    root = paths.corpus_dir(repo)
    tools = Tools(root)
    prefixes = cfg["src"]
    src_ts = sorted(
        f for f in tools.files
        if (f.endswith(".ts") or f.endswith(".tsx"))
        and any(f == p or f.startswith(p.rstrip("/") + "/") for p in prefixes)
        and not _is_ts_test(f)
    )
    ts_ver, idx = index_ts_repo(root, src_ts)
    queries: List[Dict] = []

    # outline: 8 source files with >=3 top-level symbols
    cand_out = [f for f in src_ts if sum(1 for s in idx.get(f, []) if s["toplevel"]) >= 3]
    for i, f in enumerate(sorted(_rng(repo, "outline", seed).sample(cand_out, min(8, len(cand_out))))):
        tops = [[s["name"], s["start"]] for s in idx[f] if s["toplevel"]]
        queries.append({"qid": f"{repo}-ts-outline-{i+1:02d}", "repo": repo, "lang": "ts", "type": "outline",
                        "file": f, "gold": {"toplevel": tops}})

    # slice: 8 functions/methods 5..150 lines, unique qualname in file
    pool = []
    for f in src_ts:
        qns = [s["qualname"] for s in idx.get(f, [])]
        for s in idx.get(f, []):
            span = s["end"] - s["start"] + 1
            if s["kind"] in ("function", "method") and 5 <= span <= 150 and qns.count(s["qualname"]) == 1:
                pool.append(s)
    for i, s in enumerate(sorted(_rng(repo, "slice", seed).sample(pool, min(8, len(pool))),
                                 key=lambda x: (x["file"], x["start"]))):
        body = [ln.strip() for ln in tools.lines(s["file"])[s["start"] - 1: s["end"]] if ln.strip()]
        queries.append({"qid": f"{repo}-ts-slice-{i+1:02d}", "repo": repo, "lang": "ts", "type": "slice",
                        "file": s["file"], "symbol": s["qualname"],
                        "gold": {"start": s["start"], "end": s["end"], "lines": body}})

    # search_files: 5 identifiers (len >= 6) in 2..40 git-tracked files
    names = sorted({s["name"] for f in src_ts for s in idx.get(f, []) if len(s["name"]) >= 6 and not s["name"].startswith("_")})
    rng = _rng(repo, "search", seed)
    rng.shuffle(names)
    file_hits: Dict[str, List[str]] = {}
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
        queries.append({"qid": f"{repo}-ts-search-{i+1:02d}", "repo": repo, "lang": "ts", "type": "search_files",
                        "ident": n, "gold": {"files": sorted(hits)}})

    # search_regex: 2 patterns across .ts files (class instantiation + method call)
    all_ts = [f for f in tools.files if f.endswith(".ts") or f.endswith(".tsx")]
    ts_text = "\n".join("\n".join(tools.lines(f)) for f in all_ts)
    classes = sorted({s["name"] for f in src_ts for s in idx.get(f, []) if s["kind"] == "class" and len(s["name"]) >= 5})
    classes = [c for c in classes if 1 <= len(re.findall(r"\bnew\s+" + re.escape(c) + r"\(", ts_text)) <= 80]
    methods = sorted({s["name"] for f in src_ts for s in idx.get(f, []) if s["kind"] == "method" and not s["name"].startswith("_") and len(s["name"]) >= 5})
    methods = [m for m in methods if 1 <= len(re.findall(r"\." + re.escape(m) + r"\(", ts_text)) <= 80]
    regex_pats = []
    if classes:
        regex_pats.append(r"new " + _rng(repo, "regex1", seed).choice(classes) + r"\(")
    if methods:
        regex_pats.append(r"\." + _rng(repo, "regex2", seed).choice(methods) + r"\(")
    for j, pat in enumerate(regex_pats):
        rx = re.compile(pat)
        gold_hits = []
        for f in all_ts:
            for k, line in enumerate(tools.lines(f), 1):
                if rx.search(line):
                    gold_hits.append(f"{f}:{k}")
        queries.append({"qid": f"{repo}-ts-search-{len(file_hits)+j+1:02d}", "repo": repo, "lang": "ts",
                        "type": "search_regex", "pattern": pat, "gold": {"hits": gold_hits}})

    # search_glob: hand-picked glob
    gpat = cfg["glob"]
    grx = glob_regex(gpat)
    gfiles = sorted(f for f in tools.files if grx.match(f))
    queries.append({"qid": f"{repo}-ts-search-{len(file_hits)+len(regex_pats)+1:02d}", "repo": repo, "lang": "ts",
                    "type": "search_glob", "glob": gpat, "gold": {"files": gfiles}})
    return {"ts_version": ts_ver, "queries": queries}


def write_ts_queries(repo: str = "hono", seed: int = TS_SEED) -> Dict[str, object]:
    res = generate_ts_queries(repo=repo, seed=seed)
    paths.QUERIES_TS.mkdir(parents=True, exist_ok=True)
    out = paths.QUERIES_TS / f"{repo}.jsonl"
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        for q in res["queries"]:
            fh.write(json.dumps(q, ensure_ascii=False, sort_keys=True) + "\n")
    return {"repo": repo, "ts_version": res["ts_version"], "queries": len(res["queries"]), "path": out.as_posix()}


def load_ts_queries(repo: str = "hono") -> List[Dict]:
    with open(paths.QUERIES_TS / f"{repo}.jsonl", encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


# ------------------------------------------------------------------ TS baseline policy
def _ts_brace_end(lines: List[str], start: int) -> int:
    """Brace-balanced end line for a TS function/method/arrow starting at 1-based `start`."""
    depth = 0
    seen_brace = False
    for idx in range(start, len(lines) + 1):
        ln = lines[idx - 1]
        in_str = None
        i = 0
        while i < len(ln):
            ch = ln[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch == "/" and i + 1 < len(ln) and ln[i + 1] == "/":
                    break
                if ch in ("'", '"', "`"):
                    in_str = ch
                elif ch == "{":
                    depth += 1
                    seen_brace = True
                elif ch == "}":
                    depth -= 1
                    if seen_brace and depth <= 0:
                        return idx
            i += 1
        if not seen_brace and idx > start and ln.rstrip().endswith(";"):
            return idx
    return len(lines)


def run_ts_baseline(q: Dict, tools: Tools) -> List[Tuple[str, str]]:
    tools.reset()
    t = q["type"]
    if t == "outline":
        tools.read_range_all(q["file"])
    elif t == "slice":
        sym = q["symbol"]
        name = sym.split(".")[-1]
        pat = (
            r"^\s*(?:export\s+(?:default\s+)?)?(?:(?:public|private|protected|static|async|readonly|override)\s+)*"
            r"(?:(?:function\s*\*?\s+|(?:const|let|var)\s+)" + re.escape(name) + r"\b|" + re.escape(name) + r"\s*(?:<[^>]*>)?\s*\()"
        )
        hits = tools.grep_hits(pat, paths=[q["file"]])
        lines = tools.lines(q["file"])
        start = hits[0][1] if hits else 1
        if len(hits) > 1 and "." in sym:
            cls = sym.split(".")[-2]
            cls_lines = [ln for _, ln, _ in tools.grep_hits(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+" + re.escape(cls) + r"\b", paths=[q["file"]])]
            if cls_lines:
                after = [h[1] for h in hits if h[1] > cls_lines[0]]
                if after:
                    start = after[0]
        end_needed = _ts_brace_end(lines, start)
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
        tools.grep(q["pattern"], glob="*.ts")
    elif t == "search_glob":
        tools.glob(q["glob"])
    else:
        raise ValueError(t)
    return [(c["tool"], c["out"]) for c in tools.calls]


def _row(q: Dict, arm: str, calls: List[Tuple[str, str]], roots: Dict[str, str], err: bool) -> Dict:
    raw = "\n".join(t for _, t in calls)
    norm = scrub.normalize(raw, roots)
    ok, detail = (False, "tool error: " + norm[:200]) if err else checkers.check(q, norm)
    o200, cl100 = tokens(norm)
    return {"qid": q["qid"], "repo": q["repo"], "lang": "ts", "type": q["type"], "arm": arm, "calls": len(calls),
            "tools": [c for c, _ in calls], "bytes_raw": len(raw.encode("utf-8")), "bytes_norm": len(norm.encode("utf-8")),
            "tok_o200k": o200, "tok_cl100k": cl100, "pass": bool(ok), "detail": detail,
            "text_sha1": hashlib.sha1(norm.encode("utf-8")).hexdigest()}


def run_ts(repos: Optional[List[str]] = None, quick: bool = False, run_id: Optional[str] = None,
           memir_dir: Optional[Path] = None, log=print) -> Path:
    m = load_ts_manifest()
    repos = repos or list(m["repos"].keys())
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    run_id = run_id or _dt.datetime.now().strftime("%Y-%m-%d-ts")
    out = paths.RESULTS / run_id
    out.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="state-ts-", dir=str(paths.CACHE)))
    roots = scrub.default_roots({f"<CORPUS:{r}>": str(paths.corpus_dir(r)) for r in repos})
    env = server_env(state / "main")
    t_start = time.time()
    cost, lat = [], []

    for repo in repos:
        root = paths.corpus_dir(repo)
        r_roots = dict(roots, **{"<REPO>": str(root)})
        qs = load_ts_queries(repo)
        tools = Tools(root)
        _clean_memir_cache(root)
        log(f"[ts-cost] {repo} ({len(qs)} queries)")
        with MemIRServer(mdir, env=env, timeout=300) as srv:
            seen: Set[str] = set()
            for q in qs:
                tool, args = policies.memir_args(q, str(root))
                key = json.dumps([tool, args], sort_keys=True)
                assert key not in seen, f"duplicate TS MemIR call {key}"
                seen.add(key)
                calls, _ms, err = policies.run_memir(q, srv, str(root))
                cost.append(_row(q, "memir", calls, r_roots, err))
                b_calls = run_ts_baseline(q, tools)
                cost.append(_row(q, "baseline", b_calls, r_roots, False))
                log(f"  {q['qid']:<22} memir={cost[-2]['bytes_norm']:>7}B {'PASS' if cost[-2]['pass'] else 'FAIL'} | "
                    f"baseline={cost[-1]['bytes_norm']:>7}B {'PASS' if cost[-1]['pass'] else 'FAIL'}")

        log(f"[ts-latency] {repo}")
        cold_n, warm_n = (1, 3) if quick else (3, 10)
        for t in TS_LAT_TYPES:
            q = next(x for x in qs if x["type"] == t)
            tool, args = policies.memir_args(q, str(root))
            for c in range(cold_n):
                _clean_memir_cache(root)
                cenv = server_env(state / f"cold-{repo}-{t}-{c}")
                srv = MemIRServer(mdir, env=cenv, timeout=300).start()
                try:
                    r = srv.call(tool, args)
                    lat.append({"repo": repo, "op": t, "phase": "cold", "rep": c, "ms": round(r.ms, 2),
                                "spawn_ms": round(srv.spawn_ms, 2), "error": r.is_error})
                    if c == cold_n - 1:
                        for w in range(warm_n):
                            srv.call("py_reset", {"session": "default"})
                            r2 = srv.call(tool, args)
                            lat.append({"repo": repo, "op": t, "phase": "warm", "rep": w, "ms": round(r2.ms, 2),
                                        "error": r2.is_error, "dedup_hit": "dedup" in r2.text.lower()[:200]})
                finally:
                    srv.stop()
            cold = [r["ms"] for r in lat if r["repo"] == repo and r["op"] == t and r["phase"] == "cold"]
            warm = [r["ms"] for r in lat if r["repo"] == repo and r["op"] == t and r["phase"] == "warm"]
            log(f"  latency {repo}/{t}: cold med {_stats(cold).get('median')} ms, warm med {_stats(warm).get('median')} ms")
        _clean_memir_cache(root)

    _write_jsonl(out / "ts_queries.jsonl", cost)
    _write_jsonl(out / "ts_latency.jsonl", lat)
    envj = envinfo.collect(env, memir_dir=mdir)
    envj["server_env"] = {k: scrub.normalize(v, roots) for k, v in envj["server_env"].items()}
    ts_corpus = {}
    for repo in repos:
        ts_corpus[repo] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(paths.corpus_dir(repo)),
                                         capture_output=True, text=True).stdout.strip()
    node_ver = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout.strip()
    envj["ts_corpus"] = ts_corpus
    envj["tools"]["node"] = node_ver
    envj["run"] = {"run_id": run_id, "repos": repos, "lang": "ts", "scope": ["outline", "slice", "search"],
                   "callers_out_of_scope": True,
                   "started_utc": _dt.datetime.fromtimestamp(t_start, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "duration_s": round(time.time() - t_start, 1)}
    (out / "ts_environment.json").write_text(json.dumps(envj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    shutil.rmtree(state, ignore_errors=True)
    render_ts_report(out)
    return out


def render_ts_report(run_dir: Path) -> Path:
    from .report import cost_summary, _fmt, _ratio, _pairs

    run_dir = Path(run_dir)
    q = [json.loads(l) for l in (run_dir / "ts_queries.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    lat = [json.loads(l) for l in (run_dir / "ts_latency.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    env = json.loads((run_dir / "ts_environment.json").read_text(encoding="utf-8"))
    summ = cost_summary(q)
    m = env.get("memir", {})
    L = [
        f"# MemIR-Bench TypeScript Tier 1 report — run `{run_dir.name}`\n",
        f"- **System under test:** MemIR-MCP `{m.get('tag')}` (`{str(m.get('commit',''))[:12]}`), mode `{env.get('server_mode')}`",
        f"- **TS Corpus:** " + ", ".join(f"{k} `{v[:12]}`" for k, v in env.get("ts_corpus", {}).items()),
        f"- **Ground truth:** TypeScript Compiler API via Node `{env.get('tools', {}).get('node', '')}` (`ts_symbols.mjs`).",
        f"- **Scope:** `outline`, `slice`, `search` only (`callers:` / `impact:` for TS are out of scope).\n",
        "## 1. Completeness & Context Cost (both-pass queries only)\n",
        "| Query type | MemIR pass | Base pass | Both pass | Base bytes | MemIR bytes | Base o200k | MemIR o200k | Base calls | MemIR calls | o200k ratio | Losses |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summ:
        L.append(
            f"| {s['type']} | {s['memir_pass']}/{s['n']} | {s['baseline_pass']}/{s['n']} | {s['both_pass']} | "
            f"{_fmt(s['baseline_bytes_norm'])} | {_fmt(s['memir_bytes_norm'])} | {_fmt(s['baseline_tok_o200k'])} | "
            f"{_fmt(s['memir_tok_o200k'])} | {s['baseline_calls']} | {s['memir_calls']} | "
            f"{_ratio(s['baseline_tok_o200k'], s['memir_tok_o200k'])} | "
            f"{'**' + str(s['losses']) + ' LOSS**' if s['losses'] else '0'} |"
        )
    fails = [r for r in q if not r["pass"]]
    if fails:
        L += ["\nFailed answers (kept visible, never counted as wins):\n", "| Query | Arm | Why |", "|---|---|---|"]
        for r in sorted(fails, key=lambda x: (x["arm"], x["qid"])):
            L.append(f"| {r['qid']} | {r['arm']} | {r['detail'][:140].replace('|', '/')} |")
    losses = [(qid, p) for qid, p in _pairs(q).items() if p["memir"]["pass"] and p["baseline"]["pass"]
              and p["memir"]["bytes_norm"] > p["baseline"]["bytes_norm"]]
    if losses:
        L += ["\nPer-query byte losses:\n", "| Query | MemIR bytes | Baseline bytes |", "|---|---:|---:|"]
        for qid, p in sorted(losses):
            L.append(f"| {qid} | {p['memir']['bytes_norm']:,} | {p['baseline']['bytes_norm']:,} |")
    if lat:
        L += ["\n## 2. Latency (MemIR `cm_read` over stdio)\n",
              "| Repo | Op | Cold median | Cold p90 | Warm median | Warm p90 |",
              "|---|---|---:|---:|---:|---:|"]
        keys = sorted({(r["repo"], r["op"]) for r in lat})
        for repo, op in keys:
            c = _stats([r["ms"] for r in lat if r["repo"] == repo and r["op"] == op and r["phase"] == "cold"])
            w = _stats([r["ms"] for r in lat if r["repo"] == repo and r["op"] == op and r["phase"] == "warm"])
            L.append(f"| {repo} | {op} | {c.get('median')} ms | {c.get('p90')} ms | {w.get('median')} ms | {w.get('p90')} ms |")
    out = run_dir / "ts_report.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out
