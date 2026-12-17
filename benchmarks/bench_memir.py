#!/usr/bin/env python3
"""Reproducible micro-benchmark for MemIR v1.1 across real repositories.

Measures:
- Cold Tier-1 scan ms vs Warm RAM cache ms
- Raw source bytes vs MemIR ASCII LOD 0 bytes (compression ratio & <= 8,800 B zero-spill cap)
- Unicode Box-Tree bytes/UTF-8 overhead vs MemIR Pure ASCII bytes (exact same project symbols)
- Estimated BPE token overhead (Unicode box chars = 2-3 tokens each vs ASCII 1-token)
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import memir


def _raw_code_bytes(repo_dir: Path) -> tuple[int, int]:
    files, _ = memir.discover_files(str(repo_dir))
    total = 0
    for rel in files:
        try:
            total += (repo_dir / rel).stat().st_size
        except OSError:
            pass
    return len(files), total


def _approx_bpe_tokens(text: str) -> int:
    """Conservative heuristic estimator (real exact Gemini tokens measured separately via transcript_full.jsonl)."""
    # ASCII runs ~4 chars/token; non-ASCII box-drawing/arrow glyphs typically cost 2-3 tokens per char
    ascii_chars = 0
    non_ascii_tokens = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_chars += 1
        else:
            non_ascii_tokens += 2
    return (ascii_chars + 3) // 4 + non_ascii_tokens


def bench_repo(name: str, repo_dir: Path) -> dict:
    memir.clear_parse_cache()
    nfiles, raw_bytes = _raw_code_bytes(repo_dir)

    t0 = time.perf_counter()
    doc, _ = memir.extract_project(str(repo_dir))
    cold_ms = (time.perf_counter() - t0) * 1000.0

    # Warm RAM cache median of 3
    warm_runs = []
    for _ in range(3):
        ts = time.perf_counter()
        doc, _ = memir.extract_project(str(repo_dir))
        warm_runs.append((time.perf_counter() - ts) * 1000.0)
    warm_ms = sorted(warm_runs)[1]

    # Apples-to-apples uncapped comparison (EXACT same symbols & args!) between Unicode box-tree and MemIR ASCII
    full_ascii = memir.render_ir(doc, lod=0, max_chars=2_000_000, _uncapped_for_bench=True)
    full_unicode = memir.render_unicode_tree(doc, max_chars=2_000_000)
    # Cap-enforced LOD 0 (<= 8,800 B)
    lod0 = memir.render_ir(doc, lod=0, max_chars=8800)
    lod0_bytes = len(lod0.encode("utf-8"))
    handoff = memir.pack_handoff(doc, task="refactor core workflow and routes", max_chars=6000)

    ascii_b = len(full_ascii.encode("utf-8"))
    uni_b = len(full_unicode.encode("utf-8"))
    total_syms = sum(len(f.symbols) for f in doc.files)
    total_edges = sum(len(s.callees) for f in doc.files for s in f.symbols)

    return {
        "name": name,
        "files": nfiles,
        "symbols": total_syms,
        "call_edges": total_edges,
        "raw_bytes": raw_bytes,
        "cold_ms": round(cold_ms, 1),
        "warm_ms": round(warm_ms, 1),
        "lod0_bytes": lod0_bytes,
        "lod0_compression_x": round(raw_bytes / max(1, lod0_bytes), 1),
        "handoff_bytes": len(handoff.encode("utf-8")),
        "uncapped_ascii_bytes": ascii_b,
        "uncapped_unicode_bytes": uni_b,
        "byte_delta_vs_unicode_pct": round((ascii_b - uni_b) / max(1, uni_b) * 100, 1),
        "est_tok_ascii": _approx_bpe_tokens(full_ascii),
        "est_tok_unicode": _approx_bpe_tokens(full_unicode),
        "zero_spill_ok": lod0_bytes <= 8800,
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    candidates = []
    if args:
        for p in args:
            path = Path(p).resolve()
            if path.is_dir():
                candidates.append((path.name, path))
    else:
        candidates.append(("MemIR-MCP (this repo)", ROOT))

    results = []
    for label, path in candidates:
        if path.is_dir():
            results.append(bench_repo(label, path))

    print(f"{'Repository':38s} {'Files':>5s} {'Syms':>5s} {'Edges':>5s} {'Cold':>7s} {'Warm':>6s} {'RawKB':>7s} {'LOD0B':>6s} {'Comp':>6s} {'vsUni':>7s}")
    print("-" * 108)
    for r in results:
        print(
            f"{r['name'][:38]:38s} {r['files']:5d} {r['symbols']:5d} {r['call_edges']:5d} "
            f"{r['cold_ms']:6.1f}m {r['warm_ms']:5.1f}m {r['raw_bytes']/1024:6.1f}K {r['lod0_bytes']:6d} "
            f"{r['lod0_compression_x']:5.1f}x {r['byte_delta_vs_unicode_pct']:>+6.1f}%"
        )
    print("\nJSON summary:", json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
