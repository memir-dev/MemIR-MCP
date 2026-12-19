"""Prepare isolated Tier 2 trial workdirs and arm-specific prompts."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from .. import paths
from . import taskdefs, workdir

ARMS = ["baseline", "memir"]

# The ONLY difference between baseline and memir prompts is this single paragraph.
POLICY_PARAGRAPH = {
    "baseline": (
        "**Tool policy (baseline arm):** Use ONLY standard built-in tools "
        "(`read_file`, `edit_file`, `write_file`, `run_command`, grep/search). "
        "Do **NOT** call any `code-mode` MCP tools (`cm_read`, `py_exec`, `py_reset`, "
        "or `call_mcp_tool` with `ServerName=\"code-mode\"`) and do **NOT** run "
        "`cm_helpers.py`. Any `code-mode` or `cm_helpers.py` call invalidates this trial."
    ),
    "memir": (
        "**Tool policy (MemIR arm):** Use the `code-mode` MCP tools (`cm_read` for "
        "batched map/outline/slices/search/diff and `py_exec` for `apply_edits` / "
        "`run_checks`) alongside standard built-ins following MemIR's `AGENTS.md` routing "
        "rules (prefer `cm_read` over serial file reads/searches and `py_exec` for "
        "multi-hunk edits + verification; always pass `cwd` explicitly)."
    ),
}


def load_task_meta(task_id: str) -> Dict:
    p = paths.TASKS / task_id / "task.json"
    if not p.exists():
        raise FileNotFoundError(f"Task not materialized: {p} (run `tier2 build` first)")
    return json.loads(p.read_text(encoding="utf-8"))


def all_task_ids() -> List[str]:
    if paths.TASKS.exists():
        found = sorted(p.parent.name for p in paths.TASKS.glob("*/task.json"))
        if found:
            return found
    return [t["id"] for t in taskdefs.TASKS]


def render_prompt(task_id: str, arm: str, trial_dir: Path, python_bin: Path) -> str:
    if arm not in POLICY_PARAGRAPH:
        raise ValueError(f"Unknown arm: {arm!r}")
    meta = load_task_meta(task_id)
    body = (paths.TASKS / task_id / "prompt.md").read_text(encoding="utf-8").strip()
    caps = meta.get("caps", taskdefs.CAPS)
    if meta["kind"] == "question":
        deliverable = (
            "Write your exact answer as a JSON array of `\"<rel/path.py>::<qualname>\"` "
            f"strings to `{trial_dir / 'ANSWER.json'}` (UTF-8 JSON), do **not** modify any "
            "repository source files, and return the same list in `finish`."
        )
    else:
        deliverable = (
            f"Make all edits directly inside `{trial_dir}` (leave them in the working tree; "
            "do not push or touch files outside this directory). You may run targeted pytest "
            f"checks using `{python_bin}` with `PYTHONPATH` pointing at the repo source tree. "
            "When done, call `finish` with a brief summary of your changes."
        )
    return "\n\n".join([
        f"Task `{task_id}` ({meta['repo']}, {meta['kind']}, difficulty: {meta['difficulty']})",
        f"**Working directory:** `{trial_dir}`\n"
        f"**Python interpreter:** `{python_bin}`\n"
        f"**Hard caps (enforced post-hoc):** <= {caps['max_tool_calls']} work tool calls, "
        f"<= {caps['max_wall_s']} seconds wall time.",
        POLICY_PARAGRAPH[arm],
        "## Task\n\n" + body,
        "## Deliverable\n\n" + deliverable,
    ]) + "\n"


def prepare(
    run_id: str,
    tasks: Optional[List[str]] = None,
    trials: int = 3,
    arms: Optional[List[str]] = None,
) -> Dict:
    task_ids = tasks or all_task_ids()
    arm_list = arms or list(ARMS)
    run_root = paths.TRIALS / run_id
    prompt_dir = run_root / "prompts"
    prompt_dir.mkdir(parents=True, exist_ok=True)

    workdir_map: Dict[str, Dict] = {}
    entries: List[Dict] = []

    for task_id in task_ids:
        meta = load_task_meta(task_id)
        repo = meta["repo"]
        py = workdir.ensure_venv(repo)
        task_dir = paths.TASKS / task_id
        for arm in arm_list:
            for trial in range(1, trials + 1):
                dest = run_root / task_id / arm / str(trial)
                workdir.make_start_state(task_dir, repo, dest)
                prompt_text = render_prompt(task_id, arm, dest, py)
                prompt_path = prompt_dir / f"{task_id}__{arm}__t{trial}.md"
                prompt_path.write_text(prompt_text, encoding="utf-8", newline="\n")
                key = f"{task_id}|{arm}|{trial}"
                rec = {
                    "key": key,
                    "task": task_id,
                    "repo": repo,
                    "kind": meta["kind"],
                    "arm": arm,
                    "trial": trial,
                    "workdir": str(dest),
                    "prompt_path": str(prompt_path),
                    "python": str(py),
                }
                workdir_map[key] = rec
                entries.append(rec)

    manifest_path = paths.RESULTS / run_id / "trial_manifest.json"
    plan = {
        "run_id": run_id,
        "tasks": task_ids,
        "trials": trials,
        "arms": arm_list,
        "trials_dir": str(run_root),
        "manifest_path": str(manifest_path),
        "workdir_map": workdir_map,
        "entries": entries,
    }
    plan_path = run_root / "plan.json"
    plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8", newline="\n")
    plan["plan_path"] = str(plan_path)
    return plan
