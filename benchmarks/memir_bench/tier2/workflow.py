"""Antigravity `run_workflow` script for MemIR-Bench Tier 2 agent A/B trials.

Invoke via Antigravity `run_workflow`:
  ScriptPath: <REPO>/benchmarks/memir_bench/tier2/workflow.py
  Args: {
    "run_id": "2026-12-19-pilot",
    "plan_path": "<REPO>/benchmarks/memir_bench/.cache/trials/2026-12-19-pilot/plan.json",
    "tasks": [...],        # optional when plan_path is provided
    "trials": 1,           # optional when plan_path is provided
    "arms": ["baseline", "memir"],
    "workdir_map": {...},  # optional when plan_path is provided
    "batch_size": 2,
    "model": "inherit"
  }
"""
from __future__ import annotations

import datetime as _dt
import json
import time
from pathlib import Path

# Load defaults from plan_path if supplied, then let explicit `args` override.
_cfg = {}
if args.get("plan_path"):
    _cfg = json.loads(Path(args["plan_path"]).read_text(encoding="utf-8"))

run_id = args.get("run_id") or _cfg.get("run_id") or "tier2-run"
tasks = list(args.get("tasks") or _cfg.get("tasks") or [])
trials = int(args.get("trials") if args.get("trials") is not None else _cfg.get("trials", 1))
arms = list(args.get("arms") or _cfg.get("arms") or ["baseline", "memir"])
workdir_map = dict(_cfg.get("workdir_map") or {})
workdir_map.update(args.get("workdir_map") or {})
batch_size = max(1, int(args.get("batch_size", 2)))
model_tier = str(args.get("model", "inherit"))

manifest_path = Path(
    args.get("manifest_path")
    or _cfg.get("manifest_path")
    or (Path.cwd() / "benchmarks" / "results" / run_id / "trial_manifest.json")
)
manifest_path.parent.mkdir(parents=True, exist_ok=True)


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _schema_for(kind: str) -> dict:
    if kind == "question":
        return {
            "type": "object",
            "properties": {
                "answer": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "string"},
            },
            "required": ["answer"],
        }
    return {
        "type": "object",
        "properties": {"summary": {"type": "string"}},
        "required": ["summary"],
    }


def _build_queue() -> list:
    queue = []
    for t_idx in range(1, trials + 1):
        for task_id in tasks:
            for arm in arms:
                key = f"{task_id}|{arm}|{t_idx}"
                entry = workdir_map.get(key)
                if not entry:
                    raise ValueError(f"Missing workdir_map entry for {key!r}")
                queue.append(entry)
    return queue


async def _run_single_trial(item: dict) -> dict:
    started = _utc_now()
    t0 = time.perf_counter()
    prompt_text = item.get("prompt")
    if not prompt_text:
        prompt_text = Path(item["prompt_path"]).read_text(encoding="utf-8")

    kind = item.get("kind", "bugfix")
    role = f"{item['task']} [{item['arm']} t{item['trial']}]"
    a = agent(
        prompt=prompt_text,
        schema=_schema_for(kind),
        role=role,
        type_name="self",
        workspace="inherit",
        model=model_tier,
    )
    status = "ok"
    result = None
    err_msg = None
    try:
        result = await a
    except Exception as exc:  # keep sibling trials in parallel() alive
        status = "error"
        err_msg = f"{type(exc).__name__}: {exc}"

    wall_s = round(time.perf_counter() - t0, 2)
    finished = _utc_now()
    rec = {
        "task": item["task"],
        "repo": item.get("repo"),
        "kind": kind,
        "arm": item["arm"],
        "trial": item["trial"],
        "workdir": item["workdir"],
        "conversation_id": getattr(a, "conversation_id", None),
        "model_tier": model_tier,
        "status": status,
        "answer": result.get("answer") if isinstance(result, dict) and "answer" in result else None,
        "summary": result.get("summary") if isinstance(result, dict) else (str(result) if result is not None else None),
        "error": err_msg,
        "wall_s": wall_s,
        "started_utc": started,
        "finished_utc": finished,
    }
    log(f"[{status.upper()}] {role} cid={rec['conversation_id']} wall={wall_s}s")
    return rec


def _write_manifest(completed: list) -> None:
    payload = {
        "run_id": run_id,
        "tasks": tasks,
        "trials_per_arm": trials,
        "arms": arms,
        "model_tier": model_tier,
        "batch_size": batch_size,
        "updated_utc": _utc_now(),
        "trials": completed,
    }
    manifest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")


queue = _build_queue()
completed_trials = []
log(f"Starting Tier 2 run `{run_id}`: {len(queue)} trial(s), batch_size={batch_size}, model={model_tier}")

for b_idx in range(0, len(queue), batch_size):
    batch = queue[b_idx : b_idx + batch_size]
    phase(f"Batch {b_idx // batch_size + 1}/{(len(queue) + batch_size - 1) // batch_size}")
    batch_results = await parallel(batch, _run_single_trial)
    completed_trials.extend(batch_results)
    _write_manifest(completed_trials)

phase("Complete")
ok_n = sum(1 for r in completed_trials if r["status"] == "ok")
err_n = len(completed_trials) - ok_n
log(f"Finished `{run_id}`: {ok_n} ok, {err_n} error -> {manifest_path}")
print(json.dumps({"run_id": run_id, "manifest_path": str(manifest_path), "ok": ok_n, "errors": err_n}, indent=2))
