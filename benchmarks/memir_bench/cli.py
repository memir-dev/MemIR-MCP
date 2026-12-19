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
    t = sub.add_parser("tier1", help="run Tier 1 and write benchmarks/results/<run-id>/")
    t.add_argument("--repo", action="append", choices=REPOS)
    t.add_argument("--quick", action="store_true", help="1 cold + 3 warm reps, skip accuracy on django")
    t.add_argument("--run-id", default=None)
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
        from .querygen import write
        for repo in a.repo or REPOS:
            print(repo, write(repo), flush=True)
        return 0
    if a.cmd == "tier1":
        from .tier1 import run
        out = run(a.repo or REPOS, quick=a.quick, run_id=a.run_id)
        from .report import render
        print("report:", render(out))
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
