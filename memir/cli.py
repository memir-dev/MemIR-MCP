#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone & Terminal Sandbox CLI for MemIR (`python -m memir ...`)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import List, Optional

import memir


def main(argv: Optional[List[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    p = argparse.ArgumentParser(prog="memir", description="MemIR Dual-Use Tokenizer-Native Project IR CLI")
    p.add_argument("--cwd", default=".", help="Workspace root directory")
    sub = p.add_subparsers(dest="cmd", required=True)

    pm = sub.add_parser("map", help="Render ASCII MemIR project map")
    pm.add_argument("--lod", type=int, default=0, choices=[0, 1, 2])
    pm.add_argument("--files-only", action="store_true")
    pm.add_argument("--query", default=None)
    pm.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)
    pm.add_argument("--export-md", default=None)
    pm.add_argument("paths", nargs="*")

    ps = sub.add_parser("slice", help="Read one or more symbol bodies by canonical ID or file:L1-L2")
    ps.add_argument("targets", nargs="+")
    ps.add_argument("--max-lines", type=int, default=120)
    ps.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)

    pcal = sub.add_parser("callers", help="Find exact caller files, line numbers, and snippets")
    pcal.add_argument("target")
    pcal.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)

    pimp = sub.add_parser("impact", help="Compute 2-hop blast radius (Hop 1/2 callers, routes & tests)")
    pimp.add_argument("target")
    pimp.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)

    pst = sub.add_parser("stale", help="List stale or undocumented symbols ranked by hotness")
    pst.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)
    pst.add_argument("paths", nargs="*")

    pl = sub.add_parser("lint", help="Lint symbol naming (<verb>_<entity>) and hot undocumented functions")
    pl.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)
    pl.add_argument("paths", nargs="*")

    ph = sub.add_parser("handoff", help="Pack compact subagent/post-compact handoff bundle")
    ph.add_argument("task")
    ph.add_argument("--max-chars", type=int, default=6000)

    pmem = sub.add_parser("memory", help="Read or apply delta (+/~/-) to .memir/memory.ir")
    pmem.add_argument("--delta", default=None)
    pmem.add_argument("--stdin", action="store_true")
    pmem.add_argument("--dry-run", action="store_true")

    psnap = sub.add_parser("snapshot", help="Save LOD 0 baseline snapshot to .memir/snapshot.json")
    psnap.add_argument("--label", default=None)
    psnap.add_argument("--dry-run", action="store_true")

    pidx = sub.add_parser("index", help="Build/refresh incremental Tier-1 structural disk index (.memir/index.json)")
    pidx.add_argument("--dry-run", action="store_true")

    pd = sub.add_parser("delta", help="Show LOD 2 delta (~ + -) since last snapshot")
    pd.add_argument("--max-chars", type=int, default=memir.DEFAULT_MAX_CHARS)

    pcache = sub.add_parser("cache", help="Update .memir/cache.json summaries from JSON")
    pcache.add_argument("--json", dest="json_file", default=None)
    pcache.add_argument("--stdin", action="store_true")
    pcache.add_argument("--dry-run", action="store_true")

    pcomp = sub.add_parser("compile", help="[Experimental] Compile MemIR document via selective TranslatorAdapter")
    pcomp.add_argument("--ir", default=None, help="Path to MemIR file or '-' for stdin (default: live repo map)")
    pcomp.add_argument("--target", "--target-dir", dest="target", required=True, help="Output directory inside workspace")
    pcomp.add_argument("--adapter", default=None, help="Adapter name (data_api | scene_ci)")
    pcomp.add_argument("--lang", default=None, help="Target language override (python | node)")
    pcomp.add_argument("--mode", default=None, help="Adapter mode override (ci | 3d)")
    pcomp.add_argument("--apply", action="store_true", help="Write files (default is --dry-run preview)")

    args = p.parse_args(argv)
    cwd = os.path.abspath(args.cwd)

    if args.cmd == "map":
        if args.lod == 2:
            print(memir.render_delta(cwd, max_chars=args.max_chars))
        else:
            print(
                memir.repo_map(
                    cwd,
                    paths=args.paths or None,
                    query=args.query,
                    lod=args.lod,
                    files_only=args.files_only,
                    max_chars=args.max_chars,
                    export_md=args.export_md,
                )
            )
        return 0

    if args.cmd == "slice":
        print(memir.slice_targets(cwd, args.targets, max_lines=args.max_lines, max_chars=args.max_chars))
        return 0

    if args.cmd == "callers":
        print(memir.find_callers(cwd, args.target, max_chars=args.max_chars))
        return 0

    if args.cmd == "impact":
        print(memir.find_impact(cwd, args.target, max_chars=args.max_chars))
        return 0

    if args.cmd == "stale":
        print(memir.check_stale(cwd, paths=args.paths or None, max_chars=args.max_chars))
        return 0

    if args.cmd == "lint":
        print(memir.check_lint(cwd, paths=args.paths or None, max_chars=args.max_chars))
        return 0

    if args.cmd == "handoff":
        print(memir.build_handoff(cwd, task=args.task, max_chars=args.max_chars))
        return 0

    if args.cmd == "memory":
        delta = sys.stdin.read() if args.stdin else args.delta
        if delta:
            res = memir.apply_memory_delta(cwd, delta, dry_run=args.dry_run)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 1 if res.get("errors") else 0
        print(memir.render_memory(memir.load_memory(cwd)).rstrip("\n"))
        return 0

    if args.cmd == "snapshot":
        ir_text = memir.repo_map(cwd, lod=0)
        res = memir.save_snapshot(cwd, ir_text, label=args.label, dry_run=args.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "index":
        res = memir.refresh_index(cwd, dry_run=args.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "delta":
        print(memir.render_delta(cwd, max_chars=args.max_chars))
        return 0

    if args.cmd == "cache":
        raw = sys.stdin.read() if args.stdin else (open(args.json_file, "r", encoding="utf-8").read() if args.json_file else "{}")
        data = json.loads(raw)
        sums = data.get("summaries", data) if isinstance(data, dict) else {}
        fsums = data.get("file_summaries", {}) if isinstance(data, dict) else {}
        res = memir.update_map_summaries(sums, file_summaries=fsums, root=cwd, dry_run=args.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "compile":
        if args.ir == "-":
            ir_text = sys.stdin.read()
        elif args.ir:
            with open(args.ir, "r", encoding="utf-8") as fh:
                ir_text = fh.read()
        else:
            ir_text = memir.repo_map(cwd, lod=0)
        opts = {}
        if args.lang:
            opts["lang"] = args.lang
        if args.mode:
            opts["mode"] = args.mode
        res = memir.compile_ir(
            ir_text,
            target_dir=args.target,
            workspace_root=cwd,
            adapter_name=args.adapter,
            dry_run=not args.apply,
            options=opts,
        )
        out = res.to_dict()
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0 if out["ok"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
