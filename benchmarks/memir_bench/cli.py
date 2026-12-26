"""Command-line entry point: python -m benchmarks.memir_bench <command>."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import paths

REPOS = ["requests", "flask", "django"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m benchmarks.memir_bench")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="clone MemIR v1.4.3 + pinned corpus (idempotent)")
    f.add_argument("--memir-src", default=None, help="alternate clone source for MemIR-MCP (default: GitHub)")
    g = sub.add_parser("gen-queries", help="regenerate queries/ and ground_truth/ (maintainers only)")
    g.add_argument("--repo", action="append", choices=REPOS)
    g.add_argument("--seed", type=int, default=None, help="RNG seed (default: querygen.SEED, or HELDOUT_SEED/HELDOUT2_SEED)")
    g.add_argument("--heldout", action="store_true", help="write held-out-1 set into queries_heldout/ and ground_truth_heldout/")
    g.add_argument("--heldout2", action="store_true", help="write held-out-2 set into queries_heldout2/ and ground_truth_heldout2/")
    g.add_argument("--queries-dir", default=None, help="override output directory for query JSONL files")
    g.add_argument("--gt-dir", default=None, help="override output directory for ground-truth JSONL files")
    t = sub.add_parser("tier1", help="run Tier 1 and write benchmarks/results/<run-id>/")
    t.add_argument("--repo", action="append", choices=REPOS)
    t.add_argument("--quick", action="store_true", help="1 cold + 3 warm reps, skip accuracy on django")
    t.add_argument("--heldout", action="store_true", help="evaluate held-out-1 query & ground-truth set")
    t.add_argument("--heldout2", action="store_true", help="evaluate held-out-2 query & ground-truth set")
    t.add_argument("--queries-dir", default=None, help="override query directory")
    t.add_argument("--gt-dir", default=None, help="override ground-truth directory")
    t.add_argument("--memir-dir", default=None, help="override MemIR-MCP directory under test")
    t.add_argument("--skip-latency", action="store_true", help="skip latency sub-suite")
    t.add_argument("--skip-extras", action="store_true", help="skip edits/replay/schema sub-suites")
    t.add_argument("--run-id", default=None)
    tsf = sub.add_parser("ts-fetch", help="clone pinned public TypeScript corpus repo")
    tsf.add_argument("--repo", action="append")
    tsg = sub.add_parser("ts-gen-queries", help="generate TypeScript Tier 1 queries via TS compiler API")
    tsg.add_argument("--repo", default="hono")
    tsg.add_argument("--seed", type=int, default=20261226)
    tst = sub.add_parser("ts-tier1", help="run TypeScript Tier 1 (outline/slice/search)")
    tst.add_argument("--repo", action="append")
    tst.add_argument("--quick", action="store_true")
    tst.add_argument("--memir-dir", default=None)
    tst.add_argument("--run-id", default=None)
    pb = sub.add_parser("private-bench", help="read-only latency+bytes aggregate runner on local repos")
    pb.add_argument("--repo", action="append", required=True, help="local repo path (never written to output)")
    pb.add_argument("--memir-dir", default=None)
    pb.add_argument("--run-id", default=None)
    pb.add_argument("--cold", type=int, default=2)
    pb.add_argument("--warm", type=int, default=5)
    pb.add_argument("--out", default=None)
    r = sub.add_parser("report", help="render report.md + charts for a run")
    r.add_argument("run_id")
    rp = sub.add_parser("repro", help="diff non-latency fields of two runs (must be empty)")
    rp.add_argument("run_a")
    rp.add_argument("run_b")
    sub.add_parser("check-paths", help="fail if committed bench files contain user paths/secrets")
    sub.add_parser("test", help="run the harness unit tests")
    t2 = sub.add_parser("tier2", help="Tier 2 agent A/B utilities")
    t2.add_argument("action", choices=["build", "verify", "prepare", "grade", "parse"])
    t2.add_argument("--task", action="append")
    t2.add_argument("--arm", action="append", choices=["baseline", "memir"])
    t2.add_argument("--trials", type=int, default=3)
    t2.add_argument("--run-id", default=None)
    t2.add_argument("--manifest", default=None)
    t2.add_argument("--transcript", default=None)
    t2.add_argument("--app-data", default=None)
    t2.add_argument("--out", default=None)
    a = p.parse_args(argv)

    if a.cmd == "fetch":
        from .fetch import fetch_all
        print(json.dumps(fetch_all(a.memir_src), indent=2))
        return 0
    if a.cmd == "gen-queries":
        from .querygen import HELDOUT2_SEED, HELDOUT_SEED, SEED, write
        if a.heldout2:
            seed = a.seed if a.seed is not None else HELDOUT2_SEED
            qdir = Path(a.queries_dir) if a.queries_dir else paths.QUERIES_HELDOUT2
            gtdir = Path(a.gt_dir) if a.gt_dir else paths.GROUND_TRUTH_HELDOUT2
        elif a.heldout:
            seed = a.seed if a.seed is not None else HELDOUT_SEED
            qdir = Path(a.queries_dir) if a.queries_dir else paths.QUERIES_HELDOUT
            gtdir = Path(a.gt_dir) if a.gt_dir else paths.GROUND_TRUTH_HELDOUT
        else:
            seed = a.seed if a.seed is not None else SEED
            qdir = Path(a.queries_dir) if a.queries_dir else paths.QUERIES
            gtdir = Path(a.gt_dir) if a.gt_dir else paths.GROUND_TRUTH
        for repo in a.repo or REPOS:
            print(repo, write(repo, seed=seed, queries_dir=qdir, ground_truth_dir=gtdir), flush=True)
        return 0
    if a.cmd == "tier1":
        from .tier1 import run
        if a.heldout2:
            qdir = Path(a.queries_dir) if a.queries_dir else paths.QUERIES_HELDOUT2
            gtdir = Path(a.gt_dir) if a.gt_dir else paths.GROUND_TRUTH_HELDOUT2
            qset = "heldout2"
        elif a.heldout:
            qdir = Path(a.queries_dir) if a.queries_dir else paths.QUERIES_HELDOUT
            gtdir = Path(a.gt_dir) if a.gt_dir else paths.GROUND_TRUTH_HELDOUT
            qset = "heldout"
        else:
            qdir = Path(a.queries_dir) if a.queries_dir else paths.QUERIES
            gtdir = Path(a.gt_dir) if a.gt_dir else paths.GROUND_TRUTH
            qset = "original"
        mdir = Path(a.memir_dir) if a.memir_dir else None
        out = run(a.repo or REPOS, quick=a.quick, run_id=a.run_id, queries_dir=qdir, ground_truth_dir=gtdir,
                  query_set=qset, memir_dir=mdir, skip_latency=a.skip_latency, skip_extras=a.skip_extras)
        from .report import render
        print("report:", render(out))
        return 0
    if a.cmd == "ts-fetch":
        from .ts_bench import fetch_ts
        print(json.dumps(fetch_ts(a.repo), indent=2))
        return 0
    if a.cmd == "ts-gen-queries":
        from .ts_bench import write_ts_queries
        print(json.dumps(write_ts_queries(repo=a.repo, seed=a.seed), indent=2))
        return 0
    if a.cmd == "ts-tier1":
        from .ts_bench import run_ts
        mdir = Path(a.memir_dir) if a.memir_dir else None
        out = run_ts(repos=a.repo, quick=a.quick, run_id=a.run_id, memir_dir=mdir)
        print("ts_report:", out / "ts_report.md")
        return 0
    if a.cmd == "private-bench":
        from .private_bench import run_private
        mdir = Path(a.memir_dir) if a.memir_dir else None
        out_d = Path(a.out) if a.out else None
        out = run_private(a.repo, run_id=a.run_id, memir_dir=mdir, cold_n=a.cold, warm_n=a.warm, out_dir=out_d)
        print("private_report:", out / "private_report.md")
        return 0
    if a.cmd == "report":
        from .report import render
        print(render(paths.RESULTS / a.run_id))
        return 0
    if a.cmd == "repro":
        from .repro import compare
        diff = compare(paths.RESULTS / a.run_a, paths.RESULTS / a.run_b)
        print(json.dumps(diff, indent=2))
        return 0 if not diff["differences"] else 1
    if a.cmd == "check-paths":
        from .scrub import scan_tree
        targets = [paths.PKG, paths.RESULTS, paths.REPO_ROOT / "docs" / "benchmarks", paths.REPO_ROOT / "BENCHMARKS.md",
                   paths.REPO_ROOT / "docs" / "superpowers" / "plans"]
        bad = scan_tree([t for t in targets if t.exists()])
        for b in bad:
            print("VIOLATION", b)
        print(f"check-paths: {len(bad)} violation(s)")
        return 1 if bad else 0
    if a.cmd == "test":
        import shutil
        import tempfile
        paths.CACHE.mkdir(parents=True, exist_ok=True)
        basetemp = Path(tempfile.mkdtemp(prefix="pytest-", dir=str(paths.CACHE)))
        try:
            return subprocess.call([sys.executable, "-m", "pytest", str(paths.PKG / "tests"), "-q", "-p", "no:cacheprovider",
                                    "--basetemp", str(basetemp / "run")], cwd=str(paths.REPO_ROOT))
        finally:
            shutil.rmtree(basetemp, ignore_errors=True)
    if a.cmd == "tier2":
        from .tier2 import cli as t2cli
        return t2cli.main(a)
    return 1
