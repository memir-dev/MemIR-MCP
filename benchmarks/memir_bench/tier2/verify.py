"""Prove every Tier 2 task grader FAILS on setup state and PASSES on reference solution."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

from .. import paths
from . import grade, prepare, workdir


def verify_task(task_id: str) -> Dict:
    t0 = time.perf_counter()
    task_dir = paths.TASKS / task_id
    meta = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
    repo = meta["repo"]
    kind = meta["kind"]

    with tempfile.TemporaryDirectory(
        prefix=f"t2ver-{task_id[:12]}-", dir=str(paths.CACHE), ignore_cleanup_errors=True
    ) as tmp:
        w = workdir.make_start_state(task_dir, repo, Path(tmp) / "w")
        # 1. Setup state MUST FAIL
        setup_res = grade.grade_workdir(task_id, w)

        # 2. Apply reference solution
        if kind == "question":
            ans = meta.get("answer") or []
            if not ans:
                raise RuntimeError(f"{task_id}: empty reference answer in task.json")
            (w / "ANSWER.json").write_text(json.dumps(ans, indent=2) + "\n", encoding="utf-8", newline="\n")
        else:
            workdir.apply_patch(w, task_dir / "reference.patch")

        # 3. Reference state MUST PASS
        ref_res = grade.grade_workdir(task_id, w)

    setup_failed = not setup_res["passed"]
    ref_passed = bool(ref_res["passed"])
    ok = setup_failed and ref_passed
    return {
        "task": task_id,
        "repo": repo,
        "kind": kind,
        "ok": ok,
        "setup_failed": setup_failed,
        "setup_detail": setup_res["detail"][:160],
        "ref_passed": ref_passed,
        "ref_detail": ref_res["detail"][:160],
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _default_log(msg: str) -> None:
    print(msg, flush=True)


def verify_all(only: Optional[List[str]] = None, log=_default_log) -> Dict:
    task_ids = only or prepare.all_task_ids()
    results = []
    for tid in task_ids:
        r = verify_task(tid)
        results.append(r)
        status = "OK" if r["ok"] else "FAIL"
        log(f"  [{status}] {tid:<32} setup_fail={str(r['setup_failed']):<5} ref_pass={str(r['ref_passed']):<5} ({r['ms']:.0f} ms)")
        if not r["ok"]:
            log(f"         setup: {r['setup_detail']}")
            log(f"         ref  : {r['ref_detail']}")
    passed = sum(1 for r in results if r["ok"])
    return {"total": len(results), "verified": passed, "all_ok": passed == len(results), "results": results}
