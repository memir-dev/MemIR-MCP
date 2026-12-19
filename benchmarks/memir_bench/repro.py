"""Compare two Tier 1 runs: every non-latency field must be identical."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

# Fields that legitimately vary between runs.
VOLATILE = {"ms", "spawn_ms"}
FILES = {
    "queries.jsonl": ("qid", "arm"),
    "accuracy.jsonl": ("repo", "symbol", "file"),
    "edits.jsonl": ("scenario", "arm"),
    "replay.jsonl": ("mode", "step"),
    "schema.jsonl": ("mode",),
}


def _rows(p: Path) -> List[Dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def _strip(r: Dict) -> Dict:
    return {k: v for k, v in r.items() if k not in VOLATILE}


def compare(a: Path, b: Path) -> Dict:
    diffs = []
    counts = {}
    for fname, key in FILES.items():
        ra = {tuple(r[k] for k in key): _strip(r) for r in _rows(a / fname)}
        rb = {tuple(r[k] for k in key): _strip(r) for r in _rows(b / fname)}
        counts[fname] = {"a": len(ra), "b": len(rb)}
        for k in sorted(set(ra) | set(rb), key=str):
            if ra.get(k) != rb.get(k):
                fields = sorted({f for f in set(ra.get(k, {})) | set(rb.get(k, {}))
                                 if (ra.get(k) or {}).get(f) != (rb.get(k) or {}).get(f)})
                diffs.append({"file": fname, "key": list(k), "fields": fields})
    return {"run_a": a.name, "run_b": b.name, "rows_compared": counts, "volatile_fields_ignored": sorted(VOLATILE),
            "differences": diffs}
