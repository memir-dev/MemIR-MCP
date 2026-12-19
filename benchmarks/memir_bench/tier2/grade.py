"""Blind Tier 2 grader with post-hoc cap enforcement (40 tool calls, 15 min wall time)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import paths
from . import taskdefs, transcripts, workdir

_STATIC_EXTS = {".py", ".pyi", ".rst", ".md", ".txt"}


def _check_static(root: Path, rules: List[Dict]) -> Tuple[bool, List[str]]:
    violations: List[str] = []
    for rule in rules:
        rx = re.compile(rule["absent"])
        for rel in rule["paths"]:
            base = root / rel
            if not base.exists():
                continue
            files = [base] if base.is_file() else sorted(base.rglob("*"))
            for f in files:
                if not f.is_file() or f.suffix.lower() not in _STATIC_EXTS:
                    continue
                if any(part in (".git", ".memir", "__pycache__", ".pytest_cache") for part in f.parts):
                    continue
                txt = f.read_text(encoding="utf-8", errors="replace")
                if rx.search(txt):
                    violations.append(f"{f.relative_to(root).as_posix()} matches {rule['absent']}")
    return (len(violations) == 0), violations


def _check_caps(caps: Dict[str, Any], stats: Optional[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    if not stats:
        return True, []
    reasons: List[str] = []
    max_calls = int(caps.get("max_tool_calls", taskdefs.CAPS["max_tool_calls"]))
    max_wall = float(caps.get("max_wall_s", taskdefs.CAPS["max_wall_s"]))
    calls = int(stats.get("tool_calls", 0))
    wall = float(stats.get("wall_s", 0.0))
    if calls > max_calls:
        reasons.append(f"tool_calls {calls} > cap {max_calls}")
    if wall > max_wall:
        reasons.append(f"wall_s {wall:.1f} > cap {max_wall:.0f}")
    return (len(reasons) == 0), reasons


def _parse_answer(trial_dir: Path, final_answer: Any = None) -> Tuple[Optional[List[str]], str]:
    ans_file = trial_dir / "ANSWER.json"
    raw: Any = None
    source = ""
    if ans_file.exists():
        try:
            raw = json.loads(ans_file.read_text(encoding="utf-8"))
            source = "ANSWER.json"
        except Exception as exc:
            return None, f"invalid ANSWER.json: {exc}"
    elif final_answer is not None:
        raw = final_answer
        source = "finish"
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                return None, "missing ANSWER.json and final_answer is not JSON"
    else:
        return None, "missing ANSWER.json"

    if isinstance(raw, dict) and "answer" in raw:
        raw = raw["answer"]
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        return None, f"{source} must be a JSON array of strings"
    norm = sorted({x.strip().replace("\\", "/") for x in raw if x.strip()})
    return norm, source


def _git_modified_source(trial_dir: Path) -> List[str]:
    if not (trial_dir / ".git").exists():
        return []
    r = workdir.git(["status", "--porcelain"], trial_dir, check=False)
    dirty = []
    for line in r.stdout.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        rel = line[3:].strip().replace("\\", "/")
        if rel == "ANSWER.json" or rel.startswith(".memir/"):
            continue
        dirty.append(rel)
    return dirty


def _run_hidden_pytest(task_id: str, repo: str, trial_dir: Path, timeout_s: int = 120) -> Tuple[bool, str]:
    hidden_src = paths.TASKS / task_id / "hidden_tests"
    py = workdir.ensure_venv(repo)
    py_entries = [str((trial_dir / p).resolve()) for p in workdir.PYPATH[repo]]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(py_entries + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory(prefix="t2grade-", dir=str(paths.CACHE), ignore_cleanup_errors=True) as tmp:
        tdir = Path(tmp) / "hidden_tests"
        basetemp = Path(tmp) / "basetemp"
        shutil.copytree(hidden_src, tdir)
        cmd = [str(py), "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
               f"--basetemp={basetemp}", str(tdir)]
        try:
            proc = subprocess.run(cmd, cwd=str(trial_dir), env=env, capture_output=True, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return False, f"pytest timed out after {timeout_s}s"
        out = (proc.stdout + "\n" + proc.stderr).strip()
        return (proc.returncode == 0), out[-1200:]


def grade_workdir(
    task_id: str,
    trial_dir: Path,
    final_answer: Any = None,
    transcript_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Grade a single trial workdir blindly (no arm knowledge).

    Enforces post-hoc caps when transcript_stats is provided.
    """
    trial_dir = Path(trial_dir)
    meta = json.loads((paths.TASKS / task_id / "task.json").read_text(encoding="utf-8"))
    caps = meta.get("caps", taskdefs.CAPS)
    cap_ok, cap_reasons = _check_caps(caps, transcript_stats)

    kind = meta["kind"]
    detail = ""
    raw_ok = False

    if kind == "question":
        dirty = _git_modified_source(trial_dir)
        got, src = _parse_answer(trial_dir, final_answer)
        expected = sorted({x.strip().replace("\\", "/") for x in meta["answer"]})
        if dirty:
            raw_ok = False
            detail = f"modified source files: {dirty[:5]}"
        elif got is None:
            raw_ok = False
            detail = src
        else:
            missing = sorted(set(expected) - set(got))
            extra = sorted(set(got) - set(expected))
            raw_ok = (not missing and not extra)
            detail = f"exact match ({len(expected)} items via {src})" if raw_ok else f"missing={missing[:5]} extra={extra[:5]}"
    else:
        static_ok, violations = _check_static(trial_dir, meta.get("static", []))
        if not static_ok:
            raw_ok = False
            detail = "static check failed: " + "; ".join(violations[:5])
        else:
            raw_ok, out = _run_hidden_pytest(task_id, meta["repo"], trial_dir)
            detail = out if not raw_ok else (out.splitlines()[-1] if out else "pytest passed")

    passed = bool(raw_ok and cap_ok)
    if raw_ok and not cap_ok:
        detail = "CAP EXCEEDED (" + "; ".join(cap_reasons) + ") | " + detail

    return {
        "task": task_id,
        "repo": meta["repo"],
        "kind": kind,
        "difficulty": meta["difficulty"],
        "raw_pass": raw_ok,
        "cap_pass": cap_ok,
        "cap_violations": cap_reasons,
        "passed": passed,
        "detail": detail,
    }


def grade_manifest(
    manifest_path: Path,
    app_data_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Grade all trials listed in trial_manifest.json, attaching transcript stats + contamination audit."""
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out_dir = Path(output_dir) if output_dir else manifest_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: List[Dict[str, Any]] = []
    for rec in manifest.get("trials", []):
        task_id = rec["task"]
        arm = rec["arm"]
        trial = rec["trial"]
        wdir = Path(rec["workdir"])
        cid = rec.get("conversation_id")

        t_stats: Optional[Dict[str, Any]] = None
        if cid:
            tpath = transcripts.find_transcript(cid, app_data_dir=app_data_dir)
            if tpath:
                t_stats = transcripts.parse_transcript(tpath, arm=arm)

        # Merge wall_s fallback from workflow timing if transcript missing timestamps
        if t_stats is not None and not t_stats.get("wall_s") and rec.get("wall_s"):
            t_stats["wall_s"] = float(rec["wall_s"])
        elif t_stats is None and rec.get("wall_s") is not None:
            t_stats = {"tool_calls": 0, "wall_s": float(rec["wall_s"]), "contaminated": False}

        g = grade_workdir(task_id, wdir, final_answer=rec.get("answer"), transcript_stats=t_stats)
        contaminated = bool(t_stats.get("contaminated", False)) if t_stats else False
        final_pass = bool(g["passed"] and not contaminated and rec.get("status") != "error")

        row = {
            "run_id": manifest.get("run_id"),
            "task": task_id,
            "repo": g["repo"],
            "kind": g["kind"],
            "difficulty": g["difficulty"],
            "arm": arm,
            "trial": trial,
            "status": "CONTAMINATED" if contaminated else rec.get("status", "ok"),
            "raw_pass": g["raw_pass"],
            "cap_pass": g["cap_pass"],
            "cap_violations": g["cap_violations"],
            "contaminated": contaminated,
            "passed": final_pass,
            "detail": g["detail"],
            "conversation_id": cid,
            "models": t_stats.get("models", []) if t_stats else [],
            "turns": t_stats.get("turns", 0) if t_stats else 0,
            "tool_calls": t_stats.get("tool_calls", 0) if t_stats else 0,
            "tool_output_bytes": t_stats.get("tool_output_bytes", 0) if t_stats else 0,
            "wall_s": t_stats.get("wall_s", rec.get("wall_s", 0.0)) if t_stats else rec.get("wall_s", 0.0),
            "input_tokens": t_stats.get("input_tokens", 0) if t_stats else 0,
            "cache_read_tokens": t_stats.get("cache_read_tokens", 0) if t_stats else 0,
            "output_tokens": t_stats.get("output_tokens", 0) if t_stats else 0,
            "total_tokens": t_stats.get("total_tokens", 0) if t_stats else 0,
            "billable_eq": t_stats.get("billable_eq", 0) if t_stats else 0,
            "code_mode_hits": t_stats.get("code_mode_hits", []) if t_stats else [],
        }
        rows.append(row)

    with open(out_dir / "tier2_trials.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")

    summary: Dict[str, Any] = {"run_id": manifest.get("run_id"), "n_trials": len(rows), "arms": {}}
    for arm in sorted({r["arm"] for r in rows}):
        ar = [r for r in rows if r["arm"] == arm]
        clean = [r for r in ar if not r["contaminated"]]
        summary["arms"][arm] = {
            "total": len(ar),
            "contaminated": sum(1 for r in ar if r["contaminated"]),
            "passed": sum(1 for r in clean if r["passed"]),
            "pass_rate": round(sum(1 for r in clean if r["passed"]) / max(1, len(clean)), 4),
            "mean_tool_calls": round(sum(r["tool_calls"] for r in clean) / max(1, len(clean)), 2),
            "mean_wall_s": round(sum(r["wall_s"] for r in clean) / max(1, len(clean)), 2),
            "mean_billable_eq": round(sum(r["billable_eq"] for r in clean) / max(1, len(clean)), 1),
            "total_billable_eq": sum(r["billable_eq"] for r in clean),
        }
    (out_dir / "tier2_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n")
    return summary
