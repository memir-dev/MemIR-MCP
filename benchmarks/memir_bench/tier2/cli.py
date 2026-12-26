"""CLI handler for `python -m benchmarks.memir_bench tier2 <action>`."""
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path

from .. import paths
from . import build_tasks, grade, prepare, transcripts, verify


def main(a) -> int:
    if a.action == "build":
        built = build_tasks.build(only=a.task)
        print(json.dumps({"built": len(built), "tasks": built}, indent=2))
        return 0

    if a.action == "verify":
        res = verify.verify_all(only=a.task)
        print(f"tier2 verify: {res['verified']}/{res['total']} verified")
        return 0 if res["all_ok"] else 1

    if a.action == "prepare":
        run_id = a.run_id or _dt.datetime.now().strftime("%Y-%m-%d-tier2")
        arms = a.arm or None
        plan = prepare.prepare(run_id=run_id, tasks=a.task, trials=a.trials, arms=arms)
        print(json.dumps({
            "run_id": plan["run_id"],
            "plan_path": plan["plan_path"],
            "manifest_path": plan["manifest_path"],
            "n_entries": len(plan["entries"]),
            "tasks": plan["tasks"],
            "arms": plan["arms"],
            "trials": plan["trials"],
        }, indent=2))
        return 0

    if a.action == "grade":
        if a.manifest:
            mpath = Path(a.manifest)
        elif a.run_id:
            mpath = paths.RESULTS / a.run_id / "trial_manifest.json"
        else:
            raise SystemExit("tier2 grade requires --manifest or --run-id")
        if not mpath.exists():
            plan_cand = paths.TRIALS / (a.run_id or "") / "plan.json"
            msg = [f"[tier2 grade] Manifest not found: {mpath}"]
            if a.run_id and plan_cand.exists():
                msg.append(
                    f"Plan IS prepared at `{plan_cand}`, but the AI agent trials have not executed yet "
                    "(Step 1 `workflow.py` creates `trial_manifest.json` after running the agents)."
                )
                msg.append(
                    "Once Antigravity IDE quota resets, run Step 1 inside Antigravity IDE chat first:\n"
                    '  Run run_workflow with ScriptPath="<REPO>/benchmarks/memir_bench/tier2/workflow.py" '
                    f'and Args={{"plan_path": "{plan_cand.as_posix()}"}}'
                )
            else:
                msg.append("Run `tier2 prepare --run-id <id>` and execute `tier2/workflow.py` in Antigravity IDE first.")
            raise SystemExit("\n".join(msg))
        app_data = Path(a.app_data) if getattr(a, "app_data", None) else None
        out_dir = Path(a.out) if getattr(a, "out", None) else None
        summary = grade.grade_manifest(mpath, app_data_dir=app_data, output_dir=out_dir)
        print(json.dumps(summary, indent=2))
        return 0

    if a.action == "parse":
        if not getattr(a, "transcript", None):
            raise SystemExit("tier2 parse requires --transcript <path>")
        arm = a.arm[0] if getattr(a, "arm", None) else None
        parsed = transcripts.parse_transcript(Path(a.transcript), arm=arm)
        print(json.dumps(parsed, indent=2))
        return 0

    return 1
