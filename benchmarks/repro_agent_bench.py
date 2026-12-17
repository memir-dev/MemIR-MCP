#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Independent, zero-dependency reproducibility benchmark kit for MemIR-MCP + MemIR.

Allows any third party to independently verify compression ratios, scan latencies,
static call-site recall (including explicit dynamic-dispatch caveats), and live
agent transcript token deltas without relying on author-private repositories.

Subcommands:
  1. generate-fixture <dir> [--modules 48]
       Generate a deterministic polyglot (Python + Node ESM) benchmark repository
       with cross-module call chains, a documented dynamic-dispatch edge case, and
       an automated verification test suite.
  2. run-local <repo_dir> [--target <symbol>] [--task <desc>] [--json]
       Measure raw source size vs Unicode Box-Tree vs MemIR v1.1 (cold/warm latency,
       LOD 0 zero-spill bytes, callers heuristic, and handoff bundle size).
  3. score-transcripts <baseline.jsonl> <candidate.jsonl> [--json]
       Independently score two JSONL agent transcripts (Antigravity transcript_full.jsonl
       or generic token-usage JSONL) for turns, tool calls, input/cache/output tokens,
       and blended billable equivalent (1x fresh + 0.1x cache + 4x output).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import memir  # noqa: E402


def _write(base: Path, rel: str, text: str) -> None:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def cmd_generate_fixture(out_dir: str, modules: int = 48) -> int:
    """Create a deterministic, self-contained polyglot benchmark workspace."""
    base = Path(out_dir).resolve()
    base.mkdir(parents=True, exist_ok=True)
    n_mods = max(12, min(modules, 400))

    _write(base, "core/__init__.py", "")
    _write(base, "src/__init__.py", "")
    _write(base, "tests/__init__.py", "")
    for dname in ("billing", "orders", "reports", "sync"):
        _write(base, f"src/{dname}/__init__.py", "")

    _write(
        base,
        "core/pricing.py",
        '"""Core pricing & tax calculation engine."""\n'
        "def compute_invoice_total(subtotal_cents: int, tax_bps: int = 800, discount_cents: int = 0) -> int:\n"
        '    """Compute net total in integer cents with floor at zero."""\n'
        "    net = max(0, int(subtotal_cents) - int(discount_cents))\n"
        "    tax = (net * int(tax_bps) + 5000) // 10000\n"
        "    return net + tax\n\n"
        "def format_currency(cents: int) -> str:\n"
        '    """Format integer cents into USD decimal string."""\n'
        '    return f"${cents / 100:.2f}"\n',
    )

    _write(
        base,
        "core/dispatch.py",
        '"""Demonstrates dynamic dispatch (intentionally beyond static call-graph reach)."""\n'
        "from core import pricing\n\n"
        'HANDLERS = {"invoice": pricing.compute_invoice_total}\n\n'
        "def invoke_dynamic(kind: str, subtotal_cents: int) -> int:\n"
        '    """Dynamic table lookup (static callers heuristic cannot prove this edge)."""\n'
        "    fn = HANDLERS[kind]\n"
        "    return fn(subtotal_cents)\n",
    )

    # Generate N realistic domain modules (mix of Python & Node ESM), with 6 direct callers
    py_count = int(n_mods * 0.7)
    for idx in range(py_count):
        domain = ["billing", "orders", "reports", "sync"][idx % 4]
        calls_pricing = idx < 6
        if calls_pricing:
            body = (
                f'"""Domain service {domain}_{idx:03d}."""\n'
                "from core.pricing import compute_invoice_total, format_currency\n\n"
                f"def settle_{domain}_{idx:03d}(items_cents, discount_cents=0):\n"
                f'    """Settle {domain} batch #{idx} via compute_invoice_total."""\n'
                "    total = compute_invoice_total(sum(items_cents), tax_bps=825, discount_cents=discount_cents)\n"
                '    return {"total": total, "display": format_currency(total)}\n'
            )
        else:
            body = (
                f'"""Auxiliary {domain} worker #{idx:03d}."""\n'
                f"def transform_{domain}_{idx:03d}(records):\n"
                f'    """Normalize {domain} payload #{idx}."""\n'
                f"    return [{{'id': i, 'tag': '{domain}_{idx:03d}', 'v': r}} for i, r in enumerate(records)]\n\n"
                f"def summarize_{domain}_{idx:03d}(records):\n"
                f"    rows = transform_{domain}_{idx:03d}(records)\n"
                "    return len(rows)\n"
            )
        _write(base, f"src/{domain}/mod_{idx:03d}.py", body)

    for idx in range(n_mods - py_count):
        body = (
            f"// Frontend/API module web_{idx:03d}\n"
            f"export function buildPayload_{idx:03d}(id, amountCents) {{\n"
            f"  return {{ id, amountCents, bucket: 'web_{idx:03d}' }};\n"
            "}\n\n"
            f"export function validatePayload_{idx:03d}(p) {{\n"
            "  return Boolean(p && typeof p.amountCents === 'number' && p.amountCents >= 0);\n"
            "}\n"
        )
        _write(base, f"web/mod_{idx:03d}.mjs", body)

    _write(
        base,
        "tests/test_pricing.py",
        "import unittest\n"
        "from core.pricing import compute_invoice_total\n"
        "from core.dispatch import invoke_dynamic\n"
        "from src.billing.mod_000 import settle_billing_000\n\n"
        "class TestFixture(unittest.TestCase):\n"
        "    def test_direct_and_dynamic(self):\n"
        "        self.assertEqual(compute_invoice_total(10000, tax_bps=800), 10800)\n"
        "        self.assertEqual(invoke_dynamic('invoice', 10000), 10800)\n"
        "        self.assertEqual(settle_billing_000([5000, 5000])['total'], 10825)\n\n"
        'if __name__ == "__main__":\n'
        "    unittest.main()\n",
    )

    _write(
        base,
        "BENCHMARK_TASK.md",
        "# Reproducible Benchmark Task\n\n"
        "1. Find all direct callers of `compute_invoice_total` and note any dynamic dispatch sites.\n"
        "2. Add an optional `shipping_cents: int = 0` parameter to `compute_invoice_total` (added after tax).\n"
        "3. Run `python -m unittest discover -s tests -v` and confirm 100% pass.\n",
    )

    print(json.dumps({"fixture_dir": str(base), "generated_modules": n_mods + 3, "direct_callers": 6, "dynamic_dispatch_file": "core/dispatch.py"}, indent=2))
    return 0


def cmd_run_local(repo_dir: str, target: str = "", task: str = "", as_json: bool = False) -> int:
    repo = os.path.abspath(repo_dir)
    if not os.path.isdir(repo):
        raise SystemExit(f"Repository directory not found: {repo}")

    memir.clear_parse_cache()
    t0 = time.perf_counter()
    doc, by_id = memir.extract_project(repo)
    cold_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    doc2, _ = memir.extract_project(repo)
    warm_ms = (time.perf_counter() - t1) * 1000.0

    raw_bytes = 0
    for f in doc.files:
        try:
            raw_bytes += os.path.getsize(os.path.join(repo, f.rel_path))
        except OSError:
            pass

    lod0 = memir.render_ir(doc, lod=0, max_chars=8800)
    lod0_b = len(lod0.encode("utf-8"))
    full_ascii = memir.render_ir(doc, lod=0, max_chars=500000)
    full_uni = memir.render_unicode_tree(doc, max_chars=500000)
    ascii_b = len(full_ascii.encode("utf-8"))
    uni_b = len(full_uni.encode("utf-8"))

    # Pick hottest symbol if target not supplied
    chosen_target = target
    if not chosen_target and by_id:
        hottest = sorted(by_id.values(), key=lambda s: (-s.hotness, s.sym_id))[0]
        chosen_target = hottest.name

    callers_out = memir.find_callers(repo, chosen_target) if chosen_target else ""
    handoff_out = memir.build_handoff(repo, task=task or f"Audit and modify {chosen_target}", max_chars=6000)

    result = {
        "repo": os.path.basename(repo),
        "files": len(doc2.files),
        "symbols": sum(len(f.symbols) for f in doc2.files),
        "edges": sum(len(s.callees) for f in doc2.files for s in f.symbols),
        "raw_bytes": raw_bytes,
        "cold_ms": round(cold_ms, 2),
        "warm_ms": round(warm_ms, 2),
        "lod0_bytes": lod0_b,
        "zero_spill_ok": lod0_b <= 8800,
        "compression_ratio": round(raw_bytes / max(1, lod0_b), 2),
        "full_ascii_bytes": ascii_b,
        "full_unicode_bytes": uni_b,
        "ascii_vs_unicode_pct": round(((ascii_b - uni_b) / max(1, uni_b)) * 100.0, 2),
        "sample_target": chosen_target,
        "callers_bytes": len(callers_out.encode("utf-8")),
        "handoff_bytes": len(handoff_out.encode("utf-8")),
        "caveat": "Static call-graph & callers: are navigation heuristics; verify dynamic dispatch/aliases via tests.",
    }
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Repo: {result['repo']} ({result['files']} files, {result['symbols']} syms, {result['edges']} edges, {raw_bytes/1024:.1f} KB raw)")
        print(f"Scan latency  : cold={result['cold_ms']} ms | warm(RAM)={result['warm_ms']} ms")
        print(f"LOD 0 output  : {lod0_b} B (<=8800B={result['zero_spill_ok']}) | compression={result['compression_ratio']}x")
        print(f"ASCII vs Uni  : MemIR={ascii_b} B vs Unicode-tree={uni_b} B ({result['ascii_vs_unicode_pct']}%)")
        print(f"Sample target : {chosen_target} | callers={result['callers_bytes']} B | handoff={result['handoff_bytes']} B")
        print(f"Caveat        : {result['caveat']}")
    return 0


def _extract_usage_from_obj(obj: Any, acc: Dict[str, int]) -> None:
    if isinstance(obj, dict):
        # Support Antigravity, Gemini, OpenAI & Anthropic token usage keys
        in_tok = obj.get("input_tokens", obj.get("prompt_tokens", obj.get("promptTokenCount")))
        cache_tok = obj.get(
            "cache_read_tokens",
            obj.get("cache_read_input_tokens", obj.get("cached_content_token_count", obj.get("cachedContentTokenCount", 0))),
        )
        out_tok = obj.get("output_tokens", obj.get("completion_tokens", obj.get("candidatesTokenCount")))
        if isinstance(in_tok, int) and isinstance(out_tok, int):
            acc["turns"] += 1
            acc["input_tokens"] += in_tok
            acc["cache_read_tokens"] += int(cache_tok or 0)
            acc["output_tokens"] += out_tok

        tname = ""
        if "tool_name" in obj or "toolName" in obj:
            tname = str(obj.get("tool_name") or obj.get("toolName") or "")
        elif obj.get("type") == "tool_use" and isinstance(obj.get("name"), str):
            tname = obj["name"]
        elif "functionCall" in obj and isinstance(obj["functionCall"], dict):
            tname = str(obj["functionCall"].get("name") or "")
        if tname and tname not in ("send_message", "update_focus", "update_steps"):
            acc["work_calls"] += 1

        for k, v in obj.items():
            if k == "functionCall":
                continue
            _extract_usage_from_obj(v, acc)
    elif isinstance(obj, list):
        for item in obj:
            _extract_usage_from_obj(item, acc)


def _score_jsonl(path: str) -> Dict[str, Any]:
    acc = {"turns": 0, "work_calls": 0, "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0}
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            _extract_usage_from_obj(obj, acc)
    total = acc["input_tokens"] + acc["cache_read_tokens"] + acc["output_tokens"]
    billable = round(acc["input_tokens"] + 0.1 * acc["cache_read_tokens"] + 4.0 * acc["output_tokens"])
    return {**acc, "total_tokens": total, "billable_eq": billable}


def _pct(base: int, cand: int) -> str:
    if base == 0:
        return "n/a"
    return f"{((cand - base) / base) * 100.0:+.1f}%"


def cmd_score_transcripts(baseline_path: str, candidate_path: str, as_json: bool = False) -> int:
    b = _score_jsonl(baseline_path)
    c = _score_jsonl(candidate_path)
    out = {
        "baseline": b,
        "candidate": c,
        "delta_pct": {k: _pct(b[k], c[k]) for k in ("turns", "work_calls", "input_tokens", "cache_read_tokens", "output_tokens", "total_tokens", "billable_eq")},
    }
    if as_json:
        print(json.dumps(out, indent=2))
    else:
        print("| Metric | Baseline | Candidate | Delta |")
        print("|---|---:|---:|---:|")
        for k in ("turns", "work_calls", "input_tokens", "cache_read_tokens", "output_tokens", "total_tokens", "billable_eq"):
            print(f"| {k} | {b[k]:,} | {c[k]:,} | {out['delta_pct'][k]} |")
    return 0


def main(argv: List[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Independent reproducibility benchmark kit for MemIR-MCP + MemIR")
    sub = p.add_subparsers(dest="cmd", required=True)

    pg = sub.add_parser("generate-fixture", help="Generate deterministic polyglot benchmark repo")
    pg.add_argument("out_dir")
    pg.add_argument("--modules", type=int, default=48)

    pr = sub.add_parser("run-local", help="Benchmark MemIR extraction/compression/callers/handoff on any repo")
    pr.add_argument("repo_dir")
    pr.add_argument("--target", default="")
    pr.add_argument("--task", default="")
    pr.add_argument("--json", action="store_true")

    ps = sub.add_parser("score-transcripts", help="Compare two JSONL agent transcripts independently")
    ps.add_argument("baseline")
    ps.add_argument("candidate")
    ps.add_argument("--json", action="store_true")

    args = p.parse_args(argv)
    if args.cmd == "generate-fixture":
        return cmd_generate_fixture(args.out_dir, modules=args.modules)
    if args.cmd == "run-local":
        return cmd_run_local(args.repo_dir, target=args.target, task=args.task, as_json=args.json)
    if args.cmd == "score-transcripts":
        return cmd_score_transcripts(args.baseline, args.candidate, as_json=args.json)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
