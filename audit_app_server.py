#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Zero-dependency MCP Apps UI server (`io.modelcontextprotocol/ui` + `com.google.antigravity/ui`)
for MemIR Code Mode (`code-mode` plugin).

Surfaces a live interactive HTML Context & Prompt-Cache Quota Dashboard in:
  - Antigravity App left sidebar -> `Plugins` (`global` entrypoint)
  - Conversation side panel (`aux_pane` entrypoint via `+` menu, `Overview > Plugins`, `... > Plugins`)
  - `Customizations > Installed > MemIR Code Mode > MCP` tab (`code-mode_audit`)

Strict invariants:
  - Completely separate from Core MCP (`server.py` stays bit-identical to `v1.4.3` at `2,866 B`).
  - Configured with `"eager": false` in `plugin/mcp_config.json` (`0` eager prompt tokens).
  - Strictly read-only (`0` repository writes) and 100% secret-scrubbed via `context_audit`.
"""
import json
import os
import sys
import threading

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import context_audit  # noqa: E402

SERVER_NAME = "memir-context-audit"
SERVER_VERSION = "1.4.3"
DEFAULT_PROTOCOL = "2025-06-18"
UI_RESOURCE_URI = "ui://code-mode/context-audit.html"
UI_MIME_TYPE = "text/html;profile=mcp-app"
SEND_LOCK = threading.Lock()

CONTEXT_AUDIT_TOOL = {
    "name": "context_audit",
    "title": "MemIR Context Audit",
    "description": (
        "Audit live session token quota, prompt-cache hit rate, remaining cache TTL, "
        "per-file context-window hogs, tool output spills, and heavyweight workspace files."
    ),
    "annotations": {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    "inputSchema": {
        "type": "object",
        "properties": {
            "workspace": {
                "type": "string",
                "description": "Optional target workspace path (defaults to current working directory or latest active session).",
            },
            "top": {
                "type": "integer",
                "description": "Number of top context-hog files and tools to rank (default 10).",
                "default": 10,
            },
        },
    },
    "_meta": {
        "ui": {
            "resourceUri": UI_RESOURCE_URI,
            "visibility": ["model", "app"],
        },
        "com.google.antigravity/ui": {
            "entrypoints": [
                {"type": "aux_pane", "title": "MemIR Context Audit"},
                {"type": "global", "title": "MemIR Context Audit"},
            ]
        },
    },
}


def _resolve_default_workspace(explicit_ws=""):
    if isinstance(explicit_ws, str) and explicit_ws.strip() and os.path.isdir(explicit_ws.strip()):
        return os.path.abspath(explicit_ws.strip())
    # Try latest active guard_state workspace first so global / side-panel manual launches find the active project
    best_ws = ""
    best_ts = -1.0
    for sdir in context_audit._state_search_dirs():
        try:
            names = os.listdir(sdir)
        except OSError:
            continue
        for fn in names:
            if not (fn.startswith("cm_ctx_guard_") and fn.endswith(".json")):
                continue
            st = context_audit.context_guard._load_state(os.path.join(sdir, fn))
            ws = str(st.get("workspace_dir") or "").strip()
            if not ws or not os.path.isdir(ws):
                continue
            try:
                ts = float(st.get("last_activity_ts") or 0.0)
            except (TypeError, ValueError):
                ts = 0.0
            if ts > best_ts:
                best_ts = ts
                best_ws = ws
    if best_ws:
        return os.path.abspath(best_ws)
    cwd = os.getcwd()
    return os.path.abspath(cwd) if os.path.isdir(cwd) else ""


def build_audit_payload(args=None):
    args = args if isinstance(args, dict) else {}
    try:
        top_n = max(1, min(30, int(args.get("top") or 10)))
    except (TypeError, ValueError):
        top_n = 10
    ws_dir = _resolve_default_workspace(str(args.get("workspace") or ""))
    tp, sess_source = context_audit.find_best_transcript(
        ws_dir=ws_dir if (ws_dir and os.path.isdir(ws_dir)) else None,
        allow_unmatched=True,
    )
    sess = context_audit.audit_transcript(tp, ws_dir=ws_dir or None, top_n=top_n) if tp else None
    ws = context_audit.audit_workspace(ws_dir, top_n=top_n) if (ws_dir and os.path.isdir(ws_dir)) else None
    recs = context_audit._build_recommendations(sess, ws)
    md = context_audit.format_markdown_report(sess, sess_source or "latest", ws, recs)
    structured = {
        "session_source": sess_source if sess else "",
        "session": sess,
        "workspace": ws,
        "recommendations": recs,
    }
    return md, structured


def handle_request(req):
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        requested = params.get("protocolVersion") or DEFAULT_PROTOCOL
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": requested,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"listChanged": False},
                    "extensions": {
                        "io.modelcontextprotocol/ui": {
                            "mimeTypes": [UI_MIME_TYPE],
                        }
                    },
                },
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": [CONTEXT_AUDIT_TOOL]}}
    if method == "tools/call":
        name = params.get("name") or ""
        if name != "context_audit":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": "Unknown tool '%s'." % name}],
                    "isError": True,
                },
            }
        raw_args = params.get("arguments")
        md, structured = build_audit_payload(raw_args if isinstance(raw_args, dict) else {})
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": md}],
                "structuredContent": structured,
                "isError": False,
                "_meta": {"ui": {"resourceUri": UI_RESOURCE_URI}},
            },
        }
    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": UI_RESOURCE_URI,
                        "name": "MemIR Context Audit Dashboard",
                        "description": "Interactive context window quota, prompt-cache TTL, and file-hog dashboard.",
                        "mimeType": UI_MIME_TYPE,
                    }
                ]
            },
        }
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}
    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri != UI_RESOURCE_URI:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Unknown UI resource URI: %s" % uri},
            }
        _, initial_structured = build_audit_payload({})
        html = context_audit.render_dashboard_html(initial_structured)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [
                    {
                        "uri": UI_RESOURCE_URI,
                        "mimeType": UI_MIME_TYPE,
                        "text": html,
                        "_meta": {
                            "ui": {
                                "prefersBorder": True,
                                "csp": {
                                    "connectDomains": [],
                                    "resourceDomains": [],
                                },
                            }
                        },
                    }
                ]
            },
        }
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
    if method in ("logging/setLevel", "completion/complete"):
        res = {"completion": {"values": []}} if method == "completion/complete" else {}
        return {"jsonrpc": "2.0", "id": req_id, "result": res}
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": "Method not found: %s" % method},
    }


def send(message):
    data = json.dumps(message, ensure_ascii=False) + "\n"
    with SEND_LOCK:
        sys.stdout.write(data)
        sys.stdout.flush()


def main():
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict) or "id" not in msg or "method" not in msg:
                continue
            try:
                resp = handle_request(msg)
            except Exception as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {"code": -32603, "message": "Internal error: %s" % exc},
                }
            send(resp)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
