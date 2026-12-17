#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Zero-dependency Claude Code `SessionStart` hook for MemIR-MCP (Python 3.8+ stdlib).

Handles Claude Code `SessionStart` stdin payloads (`{"session_id", "cwd", "source", ...}`):
  - `source` in ("startup", "resume", ""): prints a compact <= 1,500 B startup workspace snapshot
    to stdout (exit 0) so Claude immediately sees git branch/dirty state, detected stack, and
    2-level layout without burning initial discovery turns.
  - `source == "compact"`: prints a 1-shot <= 1,500 B post-compaction restore bundle from
    `.memir/memory.ir`, `.memir/checkpoint.ir`, and `.memir/tasks/` (all lines passed through
    the secret/`.env`/`.git`/symlink guards in `context_guard.py`). Zero prefix cache-bust
    because compaction already reset the context window.
  - `source == "clear"`: emits nothing (exit 0) to respect the user's explicit context reset.

Strict boundaries:
  - 0 disk writes (never writes inside the repository or Antigravity plugin dirs).
  - Never reads `transcript_path` (zero extra I/O on startup/compact).
  - Fails open silently (empty stdout, exit 0) on invalid input, home/system root cwd, or any error.
  - Honors `--readonly` (or `CODEMODE_MODE=readonly`) so output never suggests `py_exec`.
"""
import json
import os
import sys
import threading

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import context_guard  # noqa: E402
import session_start  # noqa: E402

MAX_OUTPUT_BYTES = 1500


def _read_stdin_nonblocking(max_bytes=131072, timeout_sec=0.15):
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


def build_startup_snapshot(ws_dir, readonly=False, max_bytes=MAX_OUTPUT_BYTES):
    """Build compact <=1,500B startup snapshot for Claude Code with 0 disk writes."""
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
    if len(sections) <= 1:
        return ""
    text = "\n".join(sections)
    if len(text.encode("utf-8", errors="replace")) > max_bytes:
        suffix = "\n... [snapshot capped]"
        text = session_start._slice_utf8(text, max_bytes - len(suffix.encode("utf-8"))) + suffix
    return text


def build_compact_restore(ws_dir, readonly=False, max_bytes=MAX_OUTPUT_BYTES):
    """Build compact <=1,500B post-/compact restore bundle reusing context_guard secret filters."""
    if not ws_dir or not os.path.isdir(ws_dir) or session_start._is_home_or_system_root(ws_dir):
        return ""
    text = context_guard._build_post_compact_restore(ws_dir, max_bytes=max_bytes)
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
        if len(text.encode("utf-8", errors="replace")) > max_bytes:
            tail = "\n" + note
            budget = max(120, max_bytes - len(tail.encode("utf-8")))
            text = session_start._slice_utf8(text, budget).rstrip() + tail
    return text


def handle_session_start(payload, readonly=False):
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
    if source in ("startup", "resume", ""):
        return build_startup_snapshot(ws_dir, readonly=readonly)
    return ""


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    mode_arg = ""
    for i, a in enumerate(args):
        if a == "--mode" and i + 1 < len(args):
            mode_arg = args[i + 1].strip().lower()
        elif a.startswith("--mode="):
            mode_arg = a.split("=", 1)[1].strip().lower()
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
        out = handle_session_start(payload, readonly=readonly)
        if out:
            sys.stdout.write(out.rstrip("\n") + "\n")
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
