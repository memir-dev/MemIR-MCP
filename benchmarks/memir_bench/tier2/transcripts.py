"""Parse Antigravity transcript.jsonl / transcript_full.jsonl for Tier 2 metrics & contamination."""
from __future__ import annotations

import datetime as _dt
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BOOKKEEPING_TOOLS = {"send_message", "update_focus", "update_steps", "finish"}
_CODEMODE_TOOLS = {"cm_read", "py_exec", "py_reset"}
_CM_CMD_RX = re.compile(r"\bcm_helpers\.py\b|\bcode-mode[\\/]+server\.py\b", re.IGNORECASE)


def _unquote(val: Any) -> str:
    if not isinstance(val, str):
        return str(val or "")
    s = val.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        try:
            return json.loads(s)
        except Exception:
            return s[1:-1]
    return s


def _parse_iso(ts: Optional[str]) -> Optional[float]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return _dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def find_transcript(conversation_id: str, app_data_dir: Optional[Path] = None) -> Optional[Path]:
    """Locate transcript_full.jsonl (preferred) or transcript.jsonl for a conversation ID."""
    base = Path(app_data_dir) if app_data_dir else (Path.home() / ".gemini" / "antigravity")
    logs = base / "brain" / conversation_id / ".system_generated" / "logs"
    for name in ("transcript_full.jsonl", "transcript.jsonl"):
        p = logs / name
        if p.exists():
            return p
    return None


def _normalize_tool_call(tc: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """Return (normalized_tool_name, contamination_reason_or_None)."""
    raw_name = str(tc.get("name") or tc.get("tool_name") or tc.get("toolName") or "").strip()
    args = tc.get("args") or tc.get("arguments") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {"_raw": args}
    if not isinstance(args, dict):
        args = {}

    if raw_name == "call_mcp_tool":
        srv = _unquote(args.get("ServerName") or args.get("server_name") or "")
        tool = _unquote(args.get("ToolName") or args.get("tool_name") or "")
        norm = f"mcp:{srv}:{tool}" if srv else f"mcp:{tool}"
        if srv.lower() == "code-mode" or tool in _CODEMODE_TOOLS:
            return norm, f"call_mcp_tool({srv}/{tool})"
        return norm, None

    if raw_name in _CODEMODE_TOOLS or raw_name.startswith("mcp_code-mode_"):
        return raw_name, f"tool:{raw_name}"

    if raw_name in ("run_command", "run_shell_command", "bash", "shell"):
        cmd = _unquote(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
        if _CM_CMD_RX.search(cmd):
            return raw_name, f"cmd:{cmd[:120]}"

    return raw_name, None


def _extract_tool_calls(obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract tool call dicts from an Antigravity or generic transcript step."""
    found: List[Dict[str, Any]] = []
    if isinstance(obj.get("tool_calls"), list):
        for tc in obj["tool_calls"]:
            if isinstance(tc, dict):
                found.append(tc)
        return found
    if "tool_name" in obj or "toolName" in obj:
        found.append({"name": obj.get("tool_name") or obj.get("toolName"), "args": obj.get("args", {})})
    elif obj.get("type") == "tool_use" and isinstance(obj.get("name"), str):
        found.append({"name": obj["name"], "args": obj.get("input") or obj.get("args") or {}})
    elif isinstance(obj.get("functionCall"), dict):
        fc = obj["functionCall"]
        found.append({"name": fc.get("name", ""), "args": fc.get("args", {})})
    return found


def parse_transcript(path: Path, arm: Optional[str] = None) -> Dict[str, Any]:
    """Parse an Antigravity transcript JSONL file.

    Returns turns, work tool_calls, all_tool_calls, tool_counts, tool_output_bytes,
    wall_s, models, real token counts (input/cache_read/output/total/billable_eq),
    and contamination status (if arm == 'baseline', or always recorded in code_mode_hits).
    """
    p = Path(path)
    if p.is_dir():
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            cand = p / name
            if cand.exists():
                p = cand
                break

    turns = 0
    in_tok = 0
    cache_tok = 0
    out_tok = 0
    work_calls = 0
    all_calls = 0
    tool_counts: Counter = Counter()
    tool_output_bytes = 0
    models = set()
    code_mode_hits: List[str] = []
    timestamps: List[float] = []
    truncated_steps = 0

    with open(p, "r", encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue

            ts = _parse_iso(obj.get("created_at") or obj.get("timestamp"))
            if ts is not None:
                timestamps.append(ts)

            m = obj.get("model")
            if isinstance(m, str) and m.strip():
                models.add(m.strip())

            # Real token counts (Antigravity / Gemini / OpenAI / Anthropic keys)
            it = obj.get("input_tokens", obj.get("prompt_tokens", obj.get("promptTokenCount")))
            ct = obj.get(
                "cache_read_tokens",
                obj.get("cache_read_input_tokens", obj.get("cached_content_token_count", obj.get("cachedContentTokenCount", 0))),
            )
            ot = obj.get("output_tokens", obj.get("completion_tokens", obj.get("candidatesTokenCount")))
            if isinstance(it, int) and isinstance(ot, int):
                turns += 1
                in_tok += it
                cache_tok += int(ct or 0)
                out_tok += ot

            # Tool calls
            for tc in _extract_tool_calls(obj):
                tname, cm_reason = _normalize_tool_call(tc)
                if not tname:
                    continue
                all_calls += 1
                tool_counts[tname] += 1
                if tname not in BOOKKEEPING_TOOLS:
                    work_calls += 1
                if cm_reason:
                    code_mode_hits.append(cm_reason)

            # Tool outputs (Antigravity GENERIC steps hold tool return payloads)
            if obj.get("type") == "GENERIC" and isinstance(obj.get("content"), str):
                tool_output_bytes += len(obj["content"].encode("utf-8"))
                if obj.get("truncated_fields"):
                    truncated_steps += 1
            elif obj.get("type") == "tool_result" and isinstance(obj.get("content"), str):
                tool_output_bytes += len(obj["content"].encode("utf-8"))

    wall_s = round(max(timestamps) - min(timestamps), 2) if len(timestamps) >= 2 else 0.0
    total_tokens = in_tok + cache_tok + out_tok
    billable_eq = round(in_tok + 0.1 * cache_tok + 4.0 * out_tok)
    contaminated = bool(code_mode_hits) if (arm is None or arm == "baseline") else False

    return {
        "transcript_file": p.name,
        "models": sorted(models),
        "turns": turns,
        "tool_calls": work_calls,
        "all_tool_calls": all_calls,
        "tool_counts": dict(sorted(tool_counts.items())),
        "tool_output_bytes": tool_output_bytes,
        "truncated_steps": truncated_steps,
        "wall_s": wall_s,
        "input_tokens": in_tok,
        "cache_read_tokens": cache_tok,
        "output_tokens": out_tok,
        "total_tokens": total_tokens,
        "billable_eq": billable_eq,
        "code_mode_hits": code_mode_hits,
        "contaminated": contaminated,
    }
