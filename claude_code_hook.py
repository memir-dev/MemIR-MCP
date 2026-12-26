#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Zero-dependency Claude Code lifecycle hook for MemIR-MCP v1.4.3 (Python 3.8+ stdlib).

Handles Claude Code stdin JSON payloads across lifecycle events:
  - `SessionStart` (`{"session_id", "cwd", "source", ...}`):
      * `source` in ("startup", ""): prints a compact <= 1,500 B startup workspace snapshot
        (or <= 2,200 B when attaching a fresh `< 24h` `[prior-session handoff]` from
        `session_handoff.ir`) so `New Chat` resumes seamlessly at ~$0.02 without cold `/compact`.
      * `source == "resume"`: prints the <= 1,500 B startup snapshot without duplicating handoff.
      * `source == "compact"`: prints a 1-shot <= 1,500 B post-compaction restore bundle from
        `.memir/memory.ir`, `.memir/checkpoint.ir`, and `.memir/tasks/`.
      * `source == "clear"`: emits nothing (exit 0) to respect the user's explicit context reset.
  - `UserPromptSubmit` (`{"session_id", "transcript_path", "cwd", "prompt", ...}`):
      * Enforces the $0.00 Cold-Cache Circuit Breaker when `effective_context >= 180K` and
        idle time `>= TTL` (model-aware: Claude `3600s` default; explicit `--cache-ttl` overrides):
        saves `session_handoff.ir` and returns
        `{"decision": "block", "reason": "..."}`.
      * Zero-friction bypasses (`!` prefix on `prompt` or 2nd submit within 120s) pass silently
        with empty stdout (`""`) so prefix cache is never polluted.
  - `Stop` (`{"session_id", "transcript_path", "cwd", ...}`):
      * Atomically updates `session_handoff.ir` (`<= 1,800 B`, secret-scrubbed) and arms the
        detached Warm-Compact OS Toast watcher when `effective_context >= 180K`.
  - `PreToolUse` (optional): delegates GUI/browser (`>= 120K`) & `swarm` (`>= 170K`) isolation
    gates to `context_guard.handle_pre_tool_use`.

Strict boundaries:
  - `SessionStart` performs 0 repository writes and never reads `transcript_path` (1-shot `@pending_prompt` consumption is tracked strictly outside the repository).
  - Honors `--readonly` (or `CODEMODE_MODE=readonly`): `0` bytes are ever written inside the
    repository, and injected text never suggests `py_exec`.
  - Fails open silently (empty stdout, exit 0) on invalid input, home/system root cwd, or any error.
"""
import json
import os
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import context_guard  # noqa: E402
import session_start  # noqa: E402

MAX_OUTPUT_BYTES = 1500
MAX_STARTUP_WITH_HANDOFF_BYTES = 5500


def _read_stdin_nonblocking(max_bytes=262144, timeout_sec=0.15):
    """Read JSON from stdin without hanging if the host keeps the pipe open."""
    chunks = []
    total = [0]
    done = threading.Event()

    def _reader():
        try:
            while total[0] < max_bytes:
                buf = os.read(0, min(8192, max_bytes - total[0]))
                if not buf:
                    break
                chunks.append(buf)
                total[0] += len(buf)
                joined = b"".join(chunks).strip()
                if joined.endswith(b"}"):
                    try:
                        json.loads(joined.decode("utf-8", errors="replace"))
                        break
                    except ValueError:
                        pass
        except OSError:
            pass
        finally:
            done.set()

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    done.wait(timeout_sec)
    return b"".join(chunks).decode("utf-8", errors="replace").strip()


def _resolve_cwd(payload):
    if not isinstance(payload, dict):
        return None
    for key in ("cwd", "project_dir", "projectDir", "workspace_root", "workspaceRoot"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            p = os.path.abspath(os.path.expanduser(val.strip()))
            if os.path.isdir(p) and not session_start._is_home_or_system_root(p):
                return p
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    if env_dir and env_dir.strip():
        p = os.path.abspath(os.path.expanduser(env_dir.strip()))
        if os.path.isdir(p) and not session_start._is_home_or_system_root(p):
            return p
    return None


def _strip_py_exec_for_readonly(text):
    if not text:
        return ""
    kept = [ln for ln in text.splitlines() if "py_exec" not in ln]
    return "\n".join(kept).strip()


def build_startup_snapshot(ws_dir, readonly=False, max_bytes=None, include_handoff=True, now_ts=None):
    """Build compact <=1,500B startup snapshot (<=2,200B with prior-session handoff) with 0 disk writes."""
    if not ws_dir or not os.path.isdir(ws_dir) or session_start._is_home_or_system_root(ws_dir):
        return ""
    try:
        with os.scandir(ws_dir) as it:
            top_entries = sorted(
                [e for e in it if e.name not in session_start.SKIP_DIRS],
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
    except OSError:
        return ""

    top_names = [e.name for e in top_entries]
    if readonly:
        hint = (
            "Mode: readonly (static cm_read only). "
            "Use cm_read(op='map'|'search'|'outline'|'slices'|'diff') for >=15-file repos or multi-target reads."
        )
    else:
        hint = (
            "Tip: Use cm_read(op='map'|'search'|'slices') for >=15-file repos/batched reads, "
            "and py_exec apply_edits/run_checks for multi-file edits or verbose test suites."
        )

    sections = [
        "[code-mode startup snapshot] Workspace: %s" % ws_dir,
        session_start._git_summary(ws_dir),
        session_start._manifest_summary(ws_dir, top_names),
        session_start._shallow_tree(ws_dir, top_entries),
        hint,
    ]
    sections = [s for s in sections if s]

    handoff_txt = (
        context_guard.load_recent_handoff(ws_dir, now_ts=now_ts, consume_pending=True)
        if include_handoff
        else ""
    )
    if readonly and handoff_txt:
        handoff_txt = _strip_py_exec_for_readonly(handoff_txt)

    if len(sections) <= 1 and not handoff_txt:
        return ""

    eff_cap = max_bytes if max_bytes is not None else (
        MAX_STARTUP_WITH_HANDOFF_BYTES if handoff_txt else MAX_OUTPUT_BYTES
    )
    base_text = "\n".join(sections)
    if handoff_txt:
        base_budget = min(1300, max(500, eff_cap - 4200))
        if len(base_text.encode("utf-8", errors="replace")) > base_budget:
            base_text = session_start._slice_utf8(base_text, base_budget).rstrip()
        text = base_text + "\n[prior-session handoff]\n" + handoff_txt
    else:
        text = base_text

    if len(text.encode("utf-8", errors="replace")) > eff_cap:
        suffix = "\n... [snapshot capped]"
        text = session_start._slice_utf8(text, eff_cap - len(suffix.encode("utf-8"))) + suffix
    return text


def build_compact_restore(ws_dir, readonly=False, max_bytes=None):
    """Build in-place post-/compact restore bundle (<=5,500B with session handoff, <=1,500B minimal)."""
    if not ws_dir or not os.path.isdir(ws_dir) or session_start._is_home_or_system_root(ws_dir):
        return ""
    text = context_guard._build_post_compact_restore(ws_dir, max_bytes=max_bytes)
    eff_cap = int(max_bytes) if max_bytes is not None else (
        MAX_STARTUP_WITH_HANDOFF_BYTES
        if any(k in text for k in ("@active_files", "@recent_prompts", "@prev_outcome", "@last_outcome"))
        else MAX_OUTPUT_BYTES
    )
    if readonly:
        # Strip any accidental py_exec mention from user checkpoint lines and state readonly mode
        filtered = []
        for ln in text.splitlines():
            if "py_exec" in ln:
                continue
            filtered.append(ln)
        note = "Mode: readonly (static cm_read only)."
        if note not in filtered:
            filtered.append(note)
        text = "\n".join(filtered)
        if len(text.encode("utf-8", errors="replace")) > eff_cap:
            tail = "\n" + note
            budget = max(120, eff_cap - len(tail.encode("utf-8")))
            text = session_start._slice_utf8(text, budget).rstrip() + tail
    return text


def handle_session_start(payload, readonly=False, now_ts=None):
    """Return plain-text context to inject for Claude Code `SessionStart`, or '' for no-op."""
    if not isinstance(payload, dict):
        return ""
    source = str(payload.get("source") or "startup").strip().lower()
    if source == "clear":
        return ""
    ws_dir = _resolve_cwd(payload)
    if not ws_dir:
        return ""
    if source == "compact":
        return build_compact_restore(ws_dir, readonly=readonly)
    if source == "resume":
        return build_startup_snapshot(ws_dir, readonly=readonly, include_handoff=False, now_ts=now_ts)
    if source in ("startup", ""):
        return build_startup_snapshot(ws_dir, readonly=readonly, include_handoff=True, now_ts=now_ts)
    return ""


def handle_user_prompt_submit(payload, readonly=False, now_ts=None):
    """Evaluate Cold-Cache Circuit Breaker on Claude Code `UserPromptSubmit`.

    Returns JSON string `{"decision": "block", "reason": "..."}` when blocking cold cache at $0.00,
    or `""` (0 bytes injected into prompt/prefix) when allowed or bypassed.
    """
    if not isinstance(payload, dict):
        return ""
    tp = payload.get("transcript_path") or payload.get("transcriptPath")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return ""

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = context_guard.read_transcript_tail(tp)
    steps = parsed["steps"]
    if not steps:
        return ""

    last = steps[-1]
    eff = int(last["effective_context"])
    last_ts = last.get("created_at_ts")
    state_path = context_guard._state_file_path(payload, tp)
    st = context_guard._load_state(state_path)
    if last_ts is None:
        last_ts = st.get("last_activity_ts")
    idle_sec = (now - float(last_ts)) if (last_ts is not None and now >= float(last_ts)) else 0.0

    ws_dir = _resolve_cwd(payload)
    prompt_text = str(payload.get("prompt") or payload.get("user_prompt") or "")
    last_model = context_guard._last_model(steps)

    should_block, block_msg, _bypassed = context_guard.evaluate_cold_breaker(
        st,
        eff=eff,
        idle_sec=idle_sec,
        now=now,
        prompt_text=prompt_text,
        is_turn_start=True,
        model=last_model,
        default_family="claude",
    )
    if should_block:
        if ws_dir:
            context_guard.write_session_handoff(
                parsed,
                ws_dir,
                eff=eff,
                now_ts=now,
                readonly=readonly,
                pending_prompt=prompt_text,
            )
            st["last_handoff_ts"] = now
        if context_guard._clean_pending_prompt(prompt_text):
            context_guard._copy_to_clipboard_best_effort(prompt_text)
        st["last_effective_context"] = eff
        st["workspace_dir"] = ws_dir or ""
        st["transcript_path"] = tp
        st["readonly"] = bool(readonly)
        context_guard._save_state(state_path, st)
        return json.dumps({"decision": "block", "reason": block_msg}, ensure_ascii=False)

    # Allowed (warm cache, <180K, `!` bypass, or 2nd-submit within 120s) -> 0 bytes stdout!
    if _bypassed and ws_dir:
        context_guard.write_session_handoff(
            parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly, pending_prompt=""
        )
        st["last_handoff_ts"] = now
    elif ws_dir and eff >= context_guard.HANDOFF_MIN_CTX_TOKENS:
        last_ho = float(st.get("last_handoff_ts") or 0.0)
        if (now - last_ho) >= context_guard.HANDOFF_THROTTLE_SEC:
            context_guard.write_session_handoff(parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly)
            st["last_handoff_ts"] = now
    st["last_activity_ts"] = now
    st["last_effective_context"] = eff
    st["workspace_dir"] = ws_dir or ""
    st["transcript_path"] = tp
    st["readonly"] = bool(readonly)
    context_guard._save_state(state_path, st)
    return ""


def handle_stop(payload, readonly=False, now_ts=None):
    """Finalize `session_handoff.ir` and arm Warm-Compact TTL watcher on Claude Code `Stop`."""
    if not isinstance(payload, dict):
        return ""
    if payload.get("stop_hook_active") is True:
        return ""
    tp = payload.get("transcript_path") or payload.get("transcriptPath")
    if not tp or not isinstance(tp, str) or not os.path.isfile(tp):
        return ""

    now = float(now_ts) if now_ts is not None else time.time()
    parsed = context_guard.read_transcript_tail(tp)
    steps = parsed["steps"]
    eff = int(steps[-1]["effective_context"]) if steps else 0
    ws_dir = _resolve_cwd(payload)

    state_path = context_guard._state_file_path(payload, tp)
    st = context_guard._load_state(state_path)
    if not ws_dir and st.get("workspace_dir"):
        ws_dir = st.get("workspace_dir")

    if ws_dir and (steps or parsed.get("user_prompts") or parsed.get("last_assistant_text")):
        context_guard.write_session_handoff(parsed, ws_dir, eff=eff, now_ts=now, readonly=readonly)
        st["last_handoff_ts"] = now

    if steps:
        st["last_activity_ts"] = now
        st["last_effective_context"] = eff
        st["workspace_dir"] = ws_dir or ""
        st["transcript_path"] = tp
        st["readonly"] = bool(readonly)
        context_guard._save_state(state_path, st)
        if eff >= context_guard.WATCHER_MIN_CTX_TOKENS:
            context_guard._ensure_ttl_watcher(
                state_path, st, now, model=context_guard._last_model(steps), default_family="claude"
            )
    return ""


def handle_pre_tool_use(payload, readonly=False, now_ts=None):
    """Bridge Claude Code `PreToolUse` (`tool_name`/`tool_input`) to `context_guard.handle_pre_tool_use`."""
    if not isinstance(payload, dict):
        return ""
    mapped = dict(payload)
    if "transcriptPath" not in mapped and "transcript_path" in mapped:
        mapped["transcriptPath"] = mapped["transcript_path"]
    if "toolCall" not in mapped:
        tname = mapped.get("tool_name") or mapped.get("toolName") or ""
        tinput = mapped.get("tool_input") if "tool_input" in mapped else mapped.get("toolInput", {})
        mapped["toolCall"] = {"name": tname, "args": tinput}
    res = context_guard.handle_pre_tool_use(mapped, now_ts=now_ts)
    if not res:
        return ""
    if res.get("decision") == "ask":
        reason = res.get("reason") or ""
        return json.dumps(
            {
                "decision": "ask",
                "reason": reason,
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "ask",
                    "permissionDecisionReason": reason,
                },
            },
            ensure_ascii=False,
        )
    return json.dumps(res, ensure_ascii=False)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    context_guard._apply_cli_overrides(args)
    mode_arg = ""
    event_arg = ""
    for i, a in enumerate(args):
        if a == "--mode" and i + 1 < len(args):
            mode_arg = args[i + 1].strip().lower()
        elif a.startswith("--mode="):
            mode_arg = a.split("=", 1)[1].strip().lower()
        elif a == "--event" and i + 1 < len(args):
            event_arg = args[i + 1].strip()
        elif a.startswith("--event="):
            event_arg = a.split("=", 1)[1].strip()
    readonly = (
        "--readonly" in args
        or mode_arg == "readonly"
        or (not mode_arg and (os.environ.get("CODEMODE_MODE") or "").strip().lower() == "readonly")
    )
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        raw = _read_stdin_nonblocking()
        if not raw:
            return 0
        payload = json.loads(raw)
        ev = event_arg or str(
            (payload.get("hook_event_name") or payload.get("hookEventName") or "SessionStart")
            if isinstance(payload, dict)
            else "SessionStart"
        ).strip()

        if ev == "UserPromptSubmit":
            out = handle_user_prompt_submit(payload, readonly=readonly)
        elif ev == "Stop":
            out = handle_stop(payload, readonly=readonly)
        elif ev == "PreToolUse":
            out = handle_pre_tool_use(payload, readonly=readonly)
        else:
            out = handle_session_start(payload, readonly=readonly)
        if out:
            sys.stdout.write(out.rstrip("\n") + "\n")
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
