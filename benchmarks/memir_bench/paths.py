"""Filesystem layout for MemIR-Bench (all paths relative to this package)."""
from __future__ import annotations

import os
from pathlib import Path

PKG = Path(__file__).resolve().parent
REPO_ROOT = PKG.parents[1]  # <REPO> = MemIR-MCP checkout hosting the benchmark
CACHE = Path(os.environ.get("MEMIR_BENCH_CACHE") or (PKG / ".cache"))
MEMIR_DIR = Path(os.environ.get("MEMIR_BENCH_MEMIR_DIR") or (CACHE / "memir"))
CORPUS_CACHE = CACHE / "corpus"
VENVS = CACHE / "venvs"
TRIALS = CACHE / "trials"
STATE = CACHE / "state"  # temp plugin-state dirs (compact epoch etc.)
MANIFEST = PKG / "corpus" / "manifest.json"
TS_MANIFEST = PKG / "corpus" / "ts_manifest.json"
QUERIES = PKG / "queries"
GROUND_TRUTH = PKG / "ground_truth"
QUERIES_HELDOUT = PKG / "queries_heldout"
GROUND_TRUTH_HELDOUT = PKG / "ground_truth_heldout"
QUERIES_HELDOUT2 = PKG / "queries_heldout2"
GROUND_TRUTH_HELDOUT2 = PKG / "ground_truth_heldout2"
QUERIES_TS = PKG / "queries_ts"
TASKS = PKG / "tasks"
RESULTS = REPO_ROOT / "benchmarks" / "results"

MEMIR_REMOTE = "https://github.com/memir-dev/MemIR-MCP.git"
MEMIR_TAG = "v1.4.3"
MEMIR_COMMIT = "253a5f0a34afeb44bc9090d31f25622e9aeb8278"


def corpus_dir(name: str) -> Path:
    return CORPUS_CACHE / name
