"""Unit tests for Tier 2 transcript parser, blind grader, caps, prompts, and workflow syntax."""
from __future__ import annotations

import ast
import json
from pathlib import Path

from benchmarks.memir_bench import paths
from benchmarks.memir_bench.tier2 import grade, prepare, transcripts


def _write_jsonl(p: Path, rows):
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_transcripts_real_tokens_wall_time_and_bytes(tmp_path: Path):
    rows = [
        {"step_index": 0, "type": "SYSTEM_MESSAGE", "created_at": "2026-12-19T12:00:00Z", "content": "sys"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T12:00:02Z",
         "model": "gemini-4-neon-high", "input_tokens": 10000, "cache_read_tokens": 0, "output_tokens": 200,
         "tool_calls": [
             {"name": "update_focus", "args": {"focus": "\"Working\""}},
             {"name": "read_file", "args": {"Path": "\"a.py\""}},
         ]},
        {"step_index": 2, "type": "GENERIC", "created_at": "2026-12-19T12:00:03Z", "content": "OK"},
        {"step_index": 3, "type": "GENERIC", "created_at": "2026-12-19T12:00:04Z", "content": "0123456789"},
        {"step_index": 4, "type": "PLANNER_RESPONSE", "created_at": "2026-12-19T12:00:10Z",
         "model": "gemini-4-neon-high", "input_tokens": 1500, "cache_read_tokens": 10000, "output_tokens": 100,
         "tool_calls": [
             {"name": "edit_file", "args": {"Path": "\"a.py\""}},
             {"name": "finish", "args": {"summary": "\"done\""}},
         ]},
        {"step_index": 5, "type": "GENERIC", "created_at": "2026-12-19T12:00:12Z", "content": "edited"},
    ]
    tf = tmp_path / "transcript_full.jsonl"
    _write_jsonl(tf, rows)
    res = transcripts.parse_transcript(tf, arm="baseline")
    assert res["models"] == ["gemini-4-neon-high"]
    assert res["turns"] == 2
    assert res["tool_calls"] == 2  # read_file + edit_file (excludes update_focus, finish)
    assert res["all_tool_calls"] == 4
    assert res["tool_output_bytes"] == len("OK") + len("0123456789") + len("edited")
    assert res["wall_s"] == 12.0
    assert res["input_tokens"] == 11500
    assert res["cache_read_tokens"] == 10000
    assert res["output_tokens"] == 300
    assert res["total_tokens"] == 21800
    # 1*11500 + 0.1*10000 + 4*300 = 11500 + 1000 + 1200 = 13700
    assert res["billable_eq"] == 13700
    assert res["contaminated"] is False
    assert res["code_mode_hits"] == []


def test_transcripts_contamination_detection(tmp_path: Path):
    # Case 1: lazy call_mcp_tool to code-mode in baseline -> CONTAMINATED
    tf1 = tmp_path / "t1.jsonl"
    _write_jsonl(tf1, [
        {"type": "PLANNER_RESPONSE", "created_at": "2026-12-19T12:00:00Z",
         "input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 10,
         "tool_calls": [{"name": "call_mcp_tool", "args": {"ServerName": "\"code-mode\"", "ToolName": "\"cm_read\""}}]},
    ])
    r_base = transcripts.parse_transcript(tf1, arm="baseline")
    r_mem = transcripts.parse_transcript(tf1, arm="memir")
    assert r_base["contaminated"] is True and len(r_base["code_mode_hits"]) == 1
    assert r_mem["contaminated"] is False and len(r_mem["code_mode_hits"]) == 1
    assert r_mem["tool_counts"]["mcp:code-mode:cm_read"] == 1

    # Case 2: eager mcp_code-mode_py_exec in baseline -> CONTAMINATED
    tf2 = tmp_path / "t2.jsonl"
    _write_jsonl(tf2, [
        {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "mcp_code-mode_py_exec", "args": {}}]},
    ])
    assert transcripts.parse_transcript(tf2, arm="baseline")["contaminated"] is True

    # Case 3: cm_helpers.py shell fallback in baseline -> CONTAMINATED
    tf3 = tmp_path / "t3.jsonl"
    _write_jsonl(tf3, [
        {"type": "PLANNER_RESPONSE", "tool_calls": [
            {"name": "run_command", "args": {"CommandLine": "\"python cm_helpers.py map\""}},
        ]},
    ])
    assert transcripts.parse_transcript(tf3, arm="baseline")["contaminated"] is True


def test_grade_question_and_posthoc_cap_enforcement(tmp_path: Path, monkeypatch):
    # Create a minimal synthetic question task under tmp_path/tasks
    tdir = tmp_path / "tasks" / "q-demo"
    tdir.mkdir(parents=True)
    meta = {
        "id": "q-demo", "repo": "requests", "kind": "question", "difficulty": "easy",
        "static": [], "answer": ["src/a.py::foo", "src/b.py::Bar.baz"],
        "caps": {"max_tool_calls": 40, "max_wall_s": 900},
    }
    (tdir / "task.json").write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(paths, "TASKS", tmp_path / "tasks")

    wdir = tmp_path / "work"
    wdir.mkdir()
    # Missing ANSWER.json -> FAIL
    r0 = grade.grade_workdir("q-demo", wdir)
    assert r0["passed"] is False and r0["raw_pass"] is False

    # Correct ANSWER.json within caps -> PASS
    (wdir / "ANSWER.json").write_text(json.dumps(["src\\b.py::Bar.baz", "src/a.py::foo"]), encoding="utf-8")
    r1 = grade.grade_workdir("q-demo", wdir, transcript_stats={"tool_calls": 12, "wall_s": 120.0})
    assert r1["passed"] is True and r1["raw_pass"] is True and r1["cap_pass"] is True

    # Exceeds tool_calls cap (41 > 40) -> raw_pass True, cap_pass False, passed False
    r2 = grade.grade_workdir("q-demo", wdir, transcript_stats={"tool_calls": 41, "wall_s": 120.0})
    assert r2["raw_pass"] is True and r2["cap_pass"] is False and r2["passed"] is False
    assert any("tool_calls" in v for v in r2["cap_violations"])

    # Exceeds wall_s cap (901 > 900) -> raw_pass True, cap_pass False, passed False
    r3 = grade.grade_workdir("q-demo", wdir, transcript_stats={"tool_calls": 10, "wall_s": 901.0})
    assert r3["raw_pass"] is True and r3["cap_pass"] is False and r3["passed"] is False
    assert any("wall_s" in v for v in r3["cap_violations"])


def test_prompts_differ_only_in_tool_policy(tmp_path: Path, monkeypatch):
    tdir = tmp_path / "tasks" / "t-demo"
    tdir.mkdir(parents=True)
    (tdir / "task.json").write_text(json.dumps({
        "id": "t-demo", "repo": "requests", "kind": "bugfix", "difficulty": "easy",
        "caps": {"max_tool_calls": 40, "max_wall_s": 900},
    }), encoding="utf-8")
    (tdir / "prompt.md").write_text("Fix the bug.\n", encoding="utf-8")
    monkeypatch.setattr(paths, "TASKS", tmp_path / "tasks")

    p_base = prepare.render_prompt("t-demo", "baseline", tmp_path / "w", tmp_path / "py")
    p_mem = prepare.render_prompt("t-demo", "memir", tmp_path / "w", tmp_path / "py")
    assert p_base != p_mem
    assert p_base.replace(prepare.POLICY_PARAGRAPH["baseline"], "<POLICY>") == (
        p_mem.replace(prepare.POLICY_PARAGRAPH["memir"], "<POLICY>")
    )


def test_workflow_script_compiles_with_top_level_await():
    wf = paths.PKG / "tier2" / "workflow.py"
    src = wf.read_text(encoding="utf-8")
    compile(src, str(wf), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
