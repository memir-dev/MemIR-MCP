"""Unit tests for v1.4.4 benchmark additions (D6 checker, seeded querygen, TS indexer, private runner)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from benchmarks.memir_bench import checkers, paths, private_bench, querygen, ts_bench


def test_check_diff_grouped_format_passes_and_catches_omissions():
    gold = {"files": ["HISTORY.md", "src/pkg/api.py", "src/pkg/auth.py", ".github/workflows/ci.yml"]}
    grouped = (
        "[git_diff_summary] 4 file(s) (4 code, 0 deprioritized) | +20/-5\n"
        "  ./ (1): HISTORY.md(+5/-0)\n"
        "  src/pkg/ (2): api.py(+10/-3), auth.py(+4/-2)\n"
        "  .github/workflows/ (1): ci.yml(+1/-0)\n"
    )
    ok, detail = checkers.check_diff(gold, grouped)
    assert ok, detail

    missing_one = grouped.replace(", auth.py(+4/-2)", "")
    ok2, detail2 = checkers.check_diff(gold, missing_one)
    assert not ok2 and "src/pkg/auth.py" in detail2

    # Full diff still requires added lines
    gold_full = {"files": gold["files"], "added": ["return True"]}
    assert not checkers.check_diff(gold_full, grouped)[0]
    assert checkers.check_diff(gold_full, grouped + "\n+    return True\n")[0]


def test_querygen_seed_deterministic_and_distinct():
    r1 = querygen._rng("requests", "outline", seed=querygen.SEED).sample(range(100), 8)
    r2 = querygen._rng("requests", "outline", seed=querygen.SEED).sample(range(100), 8)
    r3 = querygen._rng("requests", "outline", seed=querygen.HELDOUT_SEED).sample(range(100), 8)
    assert r1 == r2
    assert r1 != r3


def test_ts_symbols_and_baseline_slice(tmp_path: Path):
    src = (
        "export interface Config {\n"
        "  retries: number;\n"
        "}\n\n"
        "export type Mode = 'fast' | 'safe';\n\n"
        "export function compute(x: number): number {\n"
        "  const a = x + 1;\n"
        "  const b = a * 2;\n"
        "  const c = b - 3;\n"
        "  return c;\n"
        "}\n\n"
        "export class Runner {\n"
        "  run(v: number): number {\n"
        "    const out = compute(v);\n"
        "    if (out > 0) {\n"
        "      return out;\n"
        "    }\n"
        "    return 0;\n"
        "  }\n"
        "}\n"
    )
    (tmp_path / "app.ts").write_text(src, encoding="utf-8", newline="\n")
    ts_ver, idx = ts_bench.index_ts_repo(tmp_path, ["app.ts"])
    assert ts_ver
    by_q = {s["qualname"]: s for s in idx["app.ts"]}
    assert {"Config", "Mode", "compute", "Runner", "Runner.run"} <= set(by_q)
    assert by_q["compute"]["start"] == 7 and by_q["compute"]["end"] == 12
    assert by_q["Runner.run"]["kind"] == "method" and not by_q["Runner.run"]["toplevel"]
    lines = src.splitlines()
    assert ts_bench._ts_brace_end(lines, 7) == 12
    assert ts_bench._ts_brace_end(lines, 15) == by_q["Runner.run"]["end"] == 21


def test_private_bench_anonymizes_and_zero_writes(tmp_path: Path):
    repo = tmp_path / "SecretProjectAlpha"
    repo.mkdir()
    body = "\n".join([f"def fn_{i}(x):" for i in range(1)] + [f"    v_{i} = x + {i}" for i in range(30)] + ["    return v_0"])
    (repo / "mod.py").write_text(body + "\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True)

    out_dir = tmp_path / "out"
    private_bench.run_private([repo], run_id="test-priv", memir_dir=paths.REPO_ROOT, cold_n=1, warm_n=2,
                              out_dir=out_dir, log=lambda *a: None)
    assert not (repo / ".memir").exists()
    agg_txt = (out_dir / "private_aggregates.json").read_text(encoding="utf-8")
    md_txt = (out_dir / "private_report.md").read_text(encoding="utf-8")
    assert "SecretProjectAlpha" not in agg_txt
    assert "SecretProjectAlpha" not in md_txt
    assert "mod.py" not in agg_txt
    assert "mod.py" not in md_txt
    data = json.loads(agg_txt)
    assert data["repo_count"] == 1
    assert data["aggregates"]["all_zero_repo_writes"] is True
    assert data["repos"][0]["repo_id"] == "private-repo-01"

    with pytest.raises(ValueError, match="Privacy violation"):
        private_bench.assert_private_clean("leaked SecretProjectAlpha here", [repo])
