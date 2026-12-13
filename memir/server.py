#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MemIR zero-dependency MCP stdio server (2 flat tools, each <= 1,280 B).

Tools:
- ir_read  (readOnlyHint: true, zero disk writes, zero exec): map, slice, memory, handoff, stale, lint, delta
- ir_write (atomic temp+os.replace, workspace guard, default dry_run=true on compile): cache, memory, compile, snapshot
"""
from __future__ import annotations

import json
import os
import sys
import threading

_PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)

import memir

try:
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdin.reconfigure(encoding="utf-8")
except Exception:
    pass

DEFAULT_MAX_CHARS = 8800
MAX_WRITE_PAYLOAD_BYTES = 262144  # 256 KB guard against oversized write payloads
DEFAULT_PROTOCOL = "2025-06-18"
SERVER_MODE = "readonly" if "--readonly" in sys.argv[1:] else "split"
SEND_LOCK = threading.Lock()
WRITE_LOCK = threading.Lock()


def _parse_workspace_root(argv) -> str:
    env_root = (os.environ.get("MEMIR_WORKSPACE_ROOT") or "").strip()
    cli_root = ""
    cli_specified = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--workspace-root":
            cli_specified = True
            if i + 1 >= len(argv) or not argv[i + 1].strip() or argv[i + 1].startswith("--"):
                raise SystemExit("--workspace-root requires a non-empty directory path.")
            cli_root = argv[i + 1].strip()
            i += 2
            continue
        if a.startswith("--workspace-root="):
            cli_specified = True
            cli_root = a.split("=", 1)[1].strip()
            if not cli_root:
                raise SystemExit("--workspace-root= requires a non-empty directory path.")
        i += 1
    chosen = cli_root if cli_specified else env_root
    if not chosen:
        return ""
    resolved = os.path.realpath(os.path.abspath(chosen))
    if not os.path.isdir(resolved):
        raise SystemExit("--workspace-root directory does not exist: %s" % chosen)
    return resolved


WORKSPACE_ROOT = _parse_workspace_root(sys.argv)

IR_READ_TOOL = {
    "name": "ir_read",
    "description": (
        "Static READ-ONLY MemIR tool (0 disk writes, 0 exec; Plan Mode safe). "
        "op: map (LOD 0/1 ASCII tree), slice (1 or comma/paths targets 'mod:Class.fn'), "
        "callers (exact file:line sites), impact (2-hop blast radius), memory, handoff (target=task), stale, lint, delta (LOD 2)."
    ),
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["map", "slice", "callers", "impact", "memory", "handoff", "stale", "lint", "delta"]},
            "cwd": {"type": "string", "description": "Workspace root dir."},
            "paths": {"type": "array", "items": {"type": "string"}, "description": "Subpaths or multi-slice targets."},
            "target": {"type": "string", "description": "Symbol ID(s), file:L1-L2, query, or handoff task."},
            "lod": {"type": "integer", "description": "0=overview, 1=scoped/1-hop, 2=delta."},
            "files_only": {"type": "boolean", "description": "File/dir summary mode."},
            "max_chars": {"type": "integer", "description": "UTF-8 cap (<=8800)."},
        },
        "required": ["op"],
    },
}

IR_WRITE_TOOL = {
    "name": "ir_write",
    "description": (
        "Atomic MemIR write tool (workspace-guarded, preserves hand-written code outside @memir:begin..end). "
        "op: cache (JSON summaries), memory (delta +/~/-), snapshot, index (.memir/index.json), compile (experimental scaffold, dry_run=true default)."
    ),
    "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["cache", "memory", "snapshot", "index", "compile"]},
            "cwd": {"type": "string", "description": "Workspace root dir."},
            "payload": {"type": "string", "description": "JSON dict (cache/options), memory delta text, or MemIR text (compile)."},
            "adapter": {"type": "string", "description": "Experimental translator (data_api | scene_ci)."},
            "target_dir": {"type": "string", "description": "Output dir inside cwd for compile."},
            "dry_run": {"type": "boolean", "description": "Preview only (default true for compile, false for cache/memory)."},
        },
        "required": ["op"],
    },
}


def get_active_tools():
    if SERVER_MODE == "readonly":
        return [IR_READ_TOOL]
    return [IR_READ_TOOL, IR_WRITE_TOOL]


def _text_result(text: str, is_error: bool = False) -> dict:
    capped = memir.slice_utf8_bytes(str(text), DEFAULT_MAX_CHARS)
    return {"content": [{"type": "text", "text": capped}], "isError": bool(is_error)}


def _resolve_cwd(raw_cwd) -> tuple:
    from memir.cache import _has_git_component, is_sensitive_path

    cwd = raw_cwd or WORKSPACE_ROOT or os.getcwd()
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return None, "Directory does not exist: %s" % cwd
    abs_cwd = os.path.abspath(cwd)
    real_cwd = os.path.realpath(abs_cwd)
    if _has_git_component(abs_cwd) or _has_git_component(real_cwd):
        return None, "Blocked cwd inside .git directory: %s" % cwd
    if is_sensitive_path(abs_cwd) or is_sensitive_path(real_cwd):
        return None, "Blocked cwd inside sensitive credential directory: %s" % cwd
    if WORKSPACE_ROOT:
        try:
            memir.ensure_within_root(WORKSPACE_ROOT, real_cwd, block_git=True)
        except ValueError as exc:
            return None, "Blocked cwd outside --workspace-root (%s): %s" % (WORKSPACE_ROOT, exc)
    return real_cwd, None


def do_ir_read(args: dict) -> dict:
    op = str(args.get("op") or "").strip().lower()
    work_dir, err = _resolve_cwd(args.get("cwd"))
    if err or not work_dir:
        return _text_result(err or "Invalid cwd", True)

    try:
        max_chars = int(args.get("max_chars") or DEFAULT_MAX_CHARS)
    except (TypeError, ValueError):
        max_chars = DEFAULT_MAX_CHARS
    max_chars = max(400, min(max_chars, DEFAULT_MAX_CHARS))

    paths = args.get("paths")
    if isinstance(paths, str):
        paths = [paths]
    elif not isinstance(paths, list):
        paths = None

    target = str(args.get("target") or "").strip()
    lod = int(args.get("lod") or 0) if str(args.get("lod") or "").isdigit() else 0
    files_only = bool(args.get("files_only", False))

    try:
        if op == "map":
            if lod == 2:
                return _text_result(memir.render_delta(work_dir, max_chars=max_chars))
            out = memir.repo_map(
                root=work_dir,
                paths=paths,
                query=target or None,
                lod=lod,
                files_only=files_only,
                max_chars=max_chars,
            )
            return _text_result(out)
        if op == "slice":
            targets = list(paths or [])
            if target:
                targets.insert(0, target)
            if not targets:
                return _text_result("op='slice' requires 'target' or 'paths' (e.g. 'mod:Class.func' or 'src/a.py:1-40').", True)
            return _text_result(memir.slice_targets(work_dir, targets, max_chars=max_chars))
        if op == "callers":
            if not target:
                return _text_result("op='callers' requires 'target' (symbol name or canonical ID).", True)
            return _text_result(memir.find_callers(work_dir, target, max_chars=max_chars))
        if op == "impact":
            if not target:
                return _text_result("op='impact' requires 'target' (symbol name or canonical ID).", True)
            return _text_result(memir.find_impact(work_dir, target, max_chars=max_chars))
        if op == "memory":
            items = memir.load_memory(work_dir)
            return _text_result(memir.render_memory(items).rstrip("\n"))
        if op == "handoff":
            cap = min(max_chars, 6000) if args.get("max_chars") is None else max_chars
            return _text_result(memir.build_handoff(work_dir, task=target or "resume task", max_chars=cap))
        if op == "stale":
            return _text_result(memir.check_stale(work_dir, paths=paths, max_chars=max_chars))
        if op == "lint":
            return _text_result(memir.check_lint(work_dir, paths=paths, max_chars=max_chars))
        if op == "delta":
            return _text_result(memir.render_delta(work_dir, max_chars=max_chars))
        return _text_result("Invalid ir_read op: %r" % (op,), True)
    except Exception as exc:
        return _text_result("ir_read(%s) error: %s" % (op, exc), True)


def do_ir_write(args: dict) -> dict:
    if SERVER_MODE == "readonly":
        return _text_result("Tool 'ir_write' is disabled in --readonly mode.", True)
    op = str(args.get("op") or "").strip().lower()
    work_dir, err = _resolve_cwd(args.get("cwd"))
    if err or not work_dir:
        return _text_result(err or "Invalid cwd", True)

    payload = str(args.get("payload") or "")
    if len(payload.encode("utf-8", "replace")) > MAX_WRITE_PAYLOAD_BYTES:
        return _text_result("Payload exceeds %d-byte safety limit." % MAX_WRITE_PAYLOAD_BYTES, True)

    with WRITE_LOCK:
        try:
            if op == "cache":
                dry_run = bool(args.get("dry_run", False))
                data = json.loads(payload) if payload.strip() else {}
                if not isinstance(data, dict):
                    return _text_result("op='cache' expects JSON object payload.", True)
                if "summaries" in data or "file_summaries" in data:
                    sums = data.get("summaries") if isinstance(data.get("summaries"), dict) else {}
                    fsums = data.get("file_summaries") if isinstance(data.get("file_summaries"), dict) else {}
                    prune = bool(data.get("prune", True))
                else:
                    sums = data
                    fsums = {}
                    prune = True
                res = memir.update_map_summaries(sums, file_summaries=fsums, root=work_dir, prune=prune, dry_run=dry_run)
                return _text_result(json.dumps(res, ensure_ascii=False))

            if op == "memory":
                dry_run = bool(args.get("dry_run", False))
                if not payload.strip():
                    return _text_result("op='memory' requires delta lines in 'payload' (+ / ~ / -).", True)
                res = memir.apply_memory_delta(work_dir, payload, dry_run=dry_run)
                return _text_result(json.dumps(res, ensure_ascii=False), is_error=bool(res.get("errors")))

            if op == "snapshot":
                dry_run = bool(args.get("dry_run", False))
                ir_text = memir.repo_map(work_dir, lod=0, max_chars=DEFAULT_MAX_CHARS)
                res = memir.save_snapshot(work_dir, ir_text, label=payload.strip() or None, dry_run=dry_run)
                return _text_result(json.dumps(res, ensure_ascii=False))

            if op == "index":
                dry_run = bool(args.get("dry_run", False))
                res = memir.refresh_index(work_dir, dry_run=dry_run)
                return _text_result(json.dumps(res, ensure_ascii=False))

            if op == "compile":
                from memir.cache import _is_subpath

                dry_run = True if args.get("dry_run") is None else bool(args.get("dry_run"))
                ir_input = payload.strip() or memir.repo_map(work_dir, lod=0, max_chars=DEFAULT_MAX_CHARS)
                raw_td = args.get("target_dir") or work_dir
                if isinstance(raw_td, str) and os.path.isabs(raw_td) and "\x00" not in raw_td and not (os.name == "nt" and ":" in os.path.splitdrive(raw_td)[1]):
                    raw_cwd_abs = os.path.abspath(str(args.get("cwd") or WORKSPACE_ROOT or os.getcwd()))
                    if _is_subpath(raw_td, raw_cwd_abs):
                        raw_td = os.path.relpath(os.path.abspath(raw_td), raw_cwd_abs)
                target_dir = raw_td
                adapter = str(args.get("adapter") or "").strip() or None
                res = memir.compile_ir(
                    ir_input,
                    target_dir=target_dir,
                    workspace_root=work_dir,
                    adapter_name=adapter,
                    dry_run=dry_run,
                )
                out = res.to_dict()
                return _text_result(json.dumps(out, ensure_ascii=False), is_error=not out["ok"])

            return _text_result("Invalid ir_write op: %r" % (op,), True)
        except Exception as exc:
            return _text_result("ir_write(%s) error: %s" % (op, exc), True)


def _send(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with SEND_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _handle_request(req: dict) -> None:
    req_id = req.get("id")
    method = req.get("method")
    if method == "initialize":
        params = req.get("params") or {}
        requested = params.get("protocolVersion") or DEFAULT_PROTOCOL
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": requested,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "memir", "version": memir.__version__},
                "instructions": (
                    "MemIR v%s (%s mode): use ir_read (0 disk writes, 0 exec) for ASCII project maps, "
                    "symbol slices, static callers heuristic, memory, handoffs, stale/lint/delta; "
                    "use ir_write for workspace-bounded atomic cache/memory/compile."
                    % (memir.__version__, SERVER_MODE)
                ),
            },
        })
        return
    if method == "notifications/initialized":
        return
    if method == "tools/list":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": get_active_tools()}})
        return
    if method == "tools/call":
        raw_params = req.get("params")
        params = raw_params if isinstance(raw_params, dict) else {}
        name = params.get("name")
        raw_args = params.get("arguments")
        args = raw_args if isinstance(raw_args, dict) else {}
        if name == "ir_read":
            res = do_ir_read(args)
        elif name == "ir_write":
            res = do_ir_write(args)
        else:
            res = _text_result("Unknown tool: %r" % (name,), True)
        _send({"jsonrpc": "2.0", "id": req_id, "result": res})
        return
    if req_id is not None:
        _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found: %s" % method}})


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if not isinstance(req, dict):
            continue
        if req.get("method") == "tools/call":
            threading.Thread(target=_handle_request, args=(req,), daemon=True).start()
        else:
            _handle_request(req)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
