import json
from pathlib import Path

from benchmarks.memir_bench import report, repro
from benchmarks.memir_bench.tier1 import parse_memir_callers, _stats


def _row(qid, arm, b, ok, t="outline"):
    return {"qid": qid, "repo": "r", "type": t, "arm": arm, "calls": 1, "tools": [], "bytes_raw": b, "bytes_norm": b,
            "tok_o200k": b // 4, "tok_cl100k": b // 4, "pass": ok, "detail": "ok" if ok else "missing", "text_sha1": "x"}


def test_cost_table_excludes_failed_pairs():
    rows = [_row("q1", "memir", 100, True), _row("q1", "baseline", 1000, True),
            _row("q2", "memir", 10, False), _row("q2", "baseline", 5000, True)]
    s = {x["type"]: x for x in report.cost_summary(rows)}["outline"]
    assert s["both_pass"] == 1 and s["memir_bytes_norm"] == 100 and s["baseline_bytes_norm"] == 1000
    assert s["memir_pass"] == 1 and s["baseline_pass"] == 2


def test_report_lists_losses(tmp_path: Path):
    rows = [_row("q1", "memir", 900, True), _row("q1", "baseline", 100, True)]
    (tmp_path / "queries.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    txt = report.render(tmp_path).read_text(encoding="utf-8")
    assert "1 LOSS" in txt and "| q1 | 900 | 100 |" in txt


def test_parse_memir_callers_module_level_and_truncation():
    text = ("def m:f (a.py L1-2)\ncallers f (2 files):\n"
            "  a.py:10 [m:C.run] f()\n"
            "  b.py:3 f(x)\n"
            "  c.py (+4 more sites in file)\n# +2 more call sites omitted\n")
    pairs, files, trunc = parse_memir_callers(text)
    assert pairs == {("a.py", "C.run"), ("b.py", "<module>")}
    assert files == {"a.py", "b.py", "c.py"} and trunc


def test_stats_median_p90_min():
    s = _stats([5, 1, 3, 2, 4, 6, 7, 8, 9, 10])
    assert s["min"] == 1 and s["median"] == 5.5 and s["p90"] == 9


def test_repro_ignores_latency_only(tmp_path: Path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    r1 = {"scenario": "s", "arm": "memir", "ms": 1.0, "bytes_norm": 5}
    (a / "edits.jsonl").write_text(json.dumps(r1), encoding="utf-8")
    (b / "edits.jsonl").write_text(json.dumps(dict(r1, ms=9.0)), encoding="utf-8")
    assert repro.compare(a, b)["differences"] == []
    (b / "edits.jsonl").write_text(json.dumps(dict(r1, bytes_norm=6)), encoding="utf-8")
    assert repro.compare(a, b)["differences"][0]["fields"] == ["bytes_norm"]
