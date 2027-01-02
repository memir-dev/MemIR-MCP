#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""MemIR-MCP server v1.4.4 — zero-dependency split-privilege MCP, MemIR RepoMap & persistent Python REPL.

Provides three tools for AI coding agents (Antigravity, Claude Code, Cursor, etc.):
  - cm_read  : static read-only (zero exec, Plan Mode safe) search/outline/slices/diff/map
               (powered by built-in MemIR v1.1 ASCII call-graph, callers, handoff & symbol slices)
  - py_exec  : execute Python in a named persistent session (thread-safe, multi-session,
               auto-reloads edited local .py modules, partial stdout + stack on timeout,
               ANSI-stripped shared-budget Smart Overflow <= 8800B -> _last_out/_last_err,
               27 preloaded helpers including MemIR v2 RepoMap, atomic apply_edits & auto-.venv)
  - py_reset : reset one session or all sessions ('*')

Protocol: MCP stdio, JSON-RPC 2.0 (one JSON message per line).
"""
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)
import cm_helpers  # noqa: E402
try:
    from memir import host_policy as _host_policy  # noqa: E402

    _RESOLVED_VERSION = _host_policy.get_version(BASE)
except Exception:
    _ver_path = os.path.join(BASE, "VERSION")
    try:
        _RESOLVED_VERSION = open(_ver_path, "r", encoding="utf-8").read().strip() or "1.5.0"
    except OSError:
        _RESOLVED_VERSION = "1.5.0"

WORKER_PATH = os.path.join(BASE, "worker.py")
PYTHON = sys.executable
MAX_CHARS = 50000
DEFAULT_MAX_CHARS = 8800
SLICE_MAX_CHARS = 24000
MAX_SESSIONS = 16
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SERVER_NAME = "MemIR-MCP"
SERVER_VERSION = _RESOLVED_VERSION
DEFAULT_PROTOCOL = "2025-06-18"
VALID_SERVER_MODES = ("split", "readonly", "minimal")


def _is_http_transport(argv):
    return "--http" in argv[1:] or (os.environ.get("CODEMODE_TRANSPORT") or "").strip().lower() == "http"


def _parse_server_mode_and_sandbox(argv):
    is_http = _is_http_transport(argv)
    env_mode = (os.environ.get("CODEMODE_MODE") or "").strip().lower()
    sandbox = (os.environ.get("CODEMODE_SANDBOX") or "").strip() == "1"
    if env_mode in ("sandbox", "guard"):
        sandbox = True
        env_mode = "split"
    # On --http, ignore inherited CODEMODE_MODE=split|minimal unless explicitly allowed, so --http defaults safely to --readonly.
    if is_http and env_mode in ("split", "minimal") and not sandbox and os.environ.get("CODEMODE_HTTP_ALLOW_UNSANDBOXED_SPLIT") != "1":
        env_mode = ""
    explicit_mode = bool(env_mode)
    mode = env_mode or ("readonly" if is_http else "split")
    if sandbox and not explicit_mode:
        mode = "split"
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--readonly":
            mode = "readonly"
            sandbox = False
            explicit_mode = True
        elif a == "--minimal":
            mode = "minimal"
            explicit_mode = True
        elif a == "--split":
            mode = "split"
            explicit_mode = True
        elif a in ("--sandbox", "--guard"):
            sandbox = True
            if not explicit_mode or mode == "readonly":
                mode = "split"
        elif a == "--mode" and i + 1 < len(argv):
            val = argv[i + 1].strip().lower()
            if val in ("sandbox", "guard"):
                sandbox = True
                mode = "split"
            else:
                mode = val
                if val == "readonly":
                    sandbox = False
            explicit_mode = True
            i += 1
        elif a.startswith("--mode="):
            val = a.split("=", 1)[1].strip().lower()
            if val in ("sandbox", "guard"):
                sandbox = True
                mode = "split"
            else:
                mode = val
                if val == "readonly":
                    sandbox = False
            explicit_mode = True
        i += 1
    if mode not in VALID_SERVER_MODES:
        mode = "readonly" if is_http else "split"
    return mode, sandbox


def _parse_workspace_root(argv):
    env_root = (
        os.environ.get("CODEMODE_WORKSPACE_ROOT")
        or os.environ.get("MEMIR_WORKSPACE_ROOT")
        or ""
    ).strip()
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


SERVER_MODE, SANDBOX_MODE = _parse_server_mode_and_sandbox(sys.argv)
WORKSPACE_ROOT = _parse_workspace_root(sys.argv)
if SANDBOX_MODE and not WORKSPACE_ROOT:
    # Freeze an immutable sandbox root at startup — NEVER derive sandbox_root from caller-controlled cwd!
    WORKSPACE_ROOT = os.path.realpath(os.path.abspath(os.getcwd()))


def _validate_workspace_cwd(raw_cwd):
    """Validate cwd against WORKSPACE_ROOT, .git, and sensitive dirs BEFORE checking existence (no path oracle)."""
    if not isinstance(raw_cwd, str) or not raw_cwd.strip():
        return None, "Invalid directory: %s" % raw_cwd
    if "\x00" in raw_cwd:
        return None, "Blocked NUL byte in cwd."
    abs_cwd = os.path.abspath(raw_cwd)
    real_cwd = cm_helpers._resolve_real_path_safe(abs_cwd)
    if WORKSPACE_ROOT:
        if not cm_helpers._is_subpath(real_cwd, WORKSPACE_ROOT):
            return None, "Blocked cwd outside --workspace-root (%s): %s" % (WORKSPACE_ROOT, raw_cwd)
    if cm_helpers._has_git_component(abs_cwd) or cm_helpers._has_git_component(real_cwd):
        return None, "Blocked cwd inside .git directory: %s" % raw_cwd
    if cm_helpers._is_sensitive_path(abs_cwd) or cm_helpers._is_sensitive_path(real_cwd):
        return None, "Blocked cwd inside sensitive credential directory: %s" % raw_cwd
    if not os.path.isdir(real_cwd):
        return None, "Directory does not exist: %s" % raw_cwd
    return real_cwd, None

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8")


def truncate(text, limit=MAX_CHARS):
    if len(text) <= limit:
        return text
    half = limit // 2
    head = text[:half]
    tail = text[-half:]
    head_nl = head.rfind("\n")
    if head_nl > 0:
        head = head[:head_nl]
    tail_nl = tail.find("\n")
    if tail_nl != -1 and tail_nl + 1 < len(tail):
        tail = tail[tail_nl + 1 :]
    omitted = len(text) - len(head) - len(tail)
    return head + "\n... [truncated %d chars] ...\n" % omitted + tail


class Worker:
    """Thread-safe persistent Python subprocess keeping state across py_exec calls."""

    def __init__(self, name="default"):
        self.name = name
        self.proc = None
        self.last_cwd = None
        self.last_used = time.monotonic()
        self.lock = threading.Lock()
        self._stderr_lock = threading.Lock()
        self._stderr_thread = None
        self._stderr_tail = collections.deque(maxlen=30)
        self._worker_mtime = None
        self._notified_worker_mtime = None
        self._has_user_calls = False

    def _alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _drain_stderr(self, pipe):
        try:
            for line in pipe:
                line = line.rstrip("\r\n")
                if line:
                    with self._stderr_lock:
                        self._stderr_tail.append(line)
        except (OSError, ValueError):
            pass

    def _format_stderr_tail(self):
        with self._stderr_lock:
            items = list(self._stderr_tail)
        if not items:
            return ""
        return "\n[worker stderr]\n" + "\n".join(items)

    def _start_locked(self):
        if self._alive():
            return
        if self.proc is not None:
            self._stop_locked()
        with self._stderr_lock:
            self._stderr_tail.clear()
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        worker_cwd = self.last_cwd or WORKSPACE_ROOT or os.getcwd()
        if WORKSPACE_ROOT:
            env["CODEMODE_WORKSPACE_ROOT"] = WORKSPACE_ROOT
            env["CODE_MODE_ALLOW_OUTSIDE_CWD"] = "0"
        if SANDBOX_MODE:
            sandbox_root = WORKSPACE_ROOT
            env["CODEMODE_SANDBOX"] = "1"
            env["CODEMODE_SANDBOX_ROOT"] = sandbox_root
            env["CODEMODE_WORKSPACE_ROOT"] = sandbox_root
            env["CODE_MODE_ALLOW_OUTSIDE_CWD"] = "0"
            env["CODEMODE_ALLOW_SECRETS"] = "0"
        popen_kw = {}
        if os.name != "nt":
            popen_kw["start_new_session"] = True
        self.proc = subprocess.Popen(
            [PYTHON, "-u", WORKER_PATH],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=worker_cwd,
            env=env,
            **popen_kw,
        )
        t = threading.Thread(target=self._drain_stderr, args=(self.proc.stderr,), daemon=True)
        t.start()
        self._stderr_thread = t
        try:
            self._worker_mtime = os.stat(WORKER_PATH).st_mtime_ns
        except OSError:
            self._worker_mtime = None
        self._notified_worker_mtime = self._worker_mtime
        self._has_user_calls = False

    def _stop_locked(self):
        proc = self.proc
        self.proc = None
        err_thread = self._stderr_thread
        self._stderr_thread = None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        capture_output=True,
                        timeout=3,
                    )
                else:
                    import signal
                    os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                proc.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if err_thread is not None and err_thread.is_alive():
            err_thread.join(timeout=0.5)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass

    def stop(self):
        with self.lock:
            self._stop_locked()

    def call(self, code, timeout, cwd=None, max_chars=DEFAULT_MAX_CHARS):
        with self.lock:
            self.last_used = time.monotonic()
            if cwd:
                self.last_cwd = cwd
            worker_stale_note = None
            if self._alive() and self._worker_mtime is not None:
                try:
                    cur_w_mtime = os.stat(WORKER_PATH).st_mtime_ns
                except OSError:
                    cur_w_mtime = self._worker_mtime
                if cur_w_mtime != self._worker_mtime:
                    if not self._has_user_calls:
                        self._stop_locked()
                    elif self._notified_worker_mtime != cur_w_mtime:
                        self._notified_worker_mtime = cur_w_mtime
                        worker_stale_note = (
                            "[note] worker.py updated on disk (cm_helpers auto-reloads live; "
                            "call py_reset when ready to reload worker core)"
                        )
            self._start_locked()
            try:
                payload = {"code": code, "max_chars": max_chars, "timeout": timeout, "session": self.name}
                if cwd:
                    payload["cwd"] = cwd
                self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                self._stop_locked()
                tail = self._format_stderr_tail()
                return {"ok": False, "error": "Failed to send code to Python worker '%s'.%s" % (self.name, tail)}

            box = {}

            def reader():
                try:
                    box["line"] = self.proc.stdout.readline()
                except (OSError, ValueError):
                    box["line"] = ""

            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            # Give worker watchdog a short grace window to emit partial stdout + stack before hard kill.
            thread.join(timeout + 0.75)

            if thread.is_alive():
                self._stop_locked()
                tail = self._format_stderr_tail()
                ts_disp = int(timeout) if float(timeout).is_integer() else timeout
                return {
                    "ok": False,
                    "stdout": "",
                    "stderr": "",
                    "error": "Timed out after %ss. Python worker '%s' was stopped; session state was lost.%s"
                    % (ts_disp, self.name, tail),
                }
            line = box.get("line") or ""
            if not line:
                self._stop_locked()
                tail = self._format_stderr_tail()
                return {"ok": False, "stdout": "", "stderr": "", "error": "Python worker '%s' exited unexpectedly.%s" % (self.name, tail)}
            try:
                parsed = json.loads(line)
            except ValueError:
                self._stop_locked()
                tail = self._format_stderr_tail()
                return {"ok": False, "stdout": "", "stderr": "", "error": "Invalid response from Python worker '%s'.%s" % (self.name, tail)}
            if parsed.get("timed_out"):
                self._stop_locked()
            else:
                self._has_user_calls = True
            if worker_stale_note:
                parsed["worker_note"] = worker_stale_note
            return parsed

    def reset(self):
        self.stop()


WORKERS = {}
WORKERS_LOCK = threading.Lock()
SEND_LOCK = threading.Lock()
LAST_WORKSPACE_CWD = None
LAST_CWD_LOCK = threading.Lock()


def _remember_workspace_cwd(path):
    """RAM-only workspace reminder (never writes to disk; skipped when WORKSPACE_ROOT is locked)."""
    global LAST_WORKSPACE_CWD
    if WORKSPACE_ROOT or not path or not os.path.isdir(path):
        return
    abs_p = os.path.abspath(path)
    if _is_non_project_dir(abs_p):
        return
    with LAST_CWD_LOCK:
        LAST_WORKSPACE_CWD = abs_p


def _is_non_project_dir(path):
    p = os.path.normcase(os.path.abspath(path)).rstrip("\\/")
    home = os.path.normcase(os.path.abspath(os.path.expanduser("~"))).rstrip("\\/")
    base = os.path.normcase(os.path.abspath(BASE)).rstrip("\\/")
    if not p or p in (home, base, "/", "\\"):
        return True
    if len(p) == 2 and p[1] == ":":
        return True
    if os.name == "nt":
        win_dir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows")).rstrip("\\/")
        if p == win_dir or p.startswith(win_dir + "\\"):
            return True
    gemini_root = os.path.normcase(os.path.join(home, ".gemini"))
    if p == gemini_root or p.startswith(gemini_root + os.sep):
        return True
    return False


def _read_last_workspace_file(max_age_sec=7200):
    try:
        fpath = os.path.join(os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode", ".last_workspace")
        st = os.stat(fpath)
        if (time.time() - st.st_mtime) > max_age_sec:
            return None
        val = open(fpath, "r", encoding="utf-8", errors="replace").read().strip()
        if val and os.path.isdir(val) and not _is_non_project_dir(val):
            return os.path.abspath(val)
    except OSError:
        pass
    return None


def _extract_rel_targets(paths, raw_ranges):
    rels = []
    for p in paths or []:
        raw_s = str(p or "").strip()
        parsed = cm_helpers._parse_slice_cli_arg(raw_s)
        ps = parsed["path"] if parsed else raw_s
        if ps and not os.path.isabs(ps) and not any(ch in ps for ch in ("*", "?", "[", "{", "|")):
            rels.append(ps)
    for r in raw_ranges or []:
        if isinstance(r, dict):
            ps = str(r.get("path") or "").strip()
        else:
            parsed = cm_helpers._parse_slice_cli_arg(str(r or "").strip())
            ps = parsed["path"] if parsed else str(r or "").strip()
        if ps and not os.path.isabs(ps):
            rels.append(ps)
    return rels


def _extract_abs_target_dir(paths, raw_ranges):
    cands = []
    for p in paths or []:
        raw_s = str(p or "").strip()
        parsed = cm_helpers._parse_slice_cli_arg(raw_s)
        ps = parsed["path"] if parsed else raw_s
        if ps and os.path.isabs(ps):
            cands.append(ps)
    for r in raw_ranges or []:
        if isinstance(r, dict):
            ps = str(r.get("path") or "").strip()
        else:
            parsed = cm_helpers._parse_slice_cli_arg(str(r or "").strip())
            ps = parsed["path"] if parsed else str(r or "").strip()
        if ps and os.path.isabs(ps):
            cands.append(ps)
    for c in cands:
        d = c if os.path.isdir(c) else os.path.dirname(c)
        if not d or not os.path.isdir(d):
            continue
        cur = os.path.abspath(d)
        for _ in range(6):
            if os.path.exists(os.path.join(cur, ".git")):
                return cur
            parent = os.path.dirname(cur)
            if not parent or parent == cur:
                break
            cur = parent
        return os.path.abspath(d)
    return None


def _infer_cm_read_cwd(paths, raw_ranges):
    """Infer workspace cwd safely when a caller (e.g., flash-lite) omits cwd on cm_read."""
    abs_root = _extract_abs_target_dir(paths, raw_ranges)
    if abs_root:
        return abs_root, None

    cur_cwd = os.path.abspath(os.getcwd())
    rel_targets = _extract_rel_targets(paths, raw_ranges)
    with LAST_CWD_LOCK:
        mem_cwd = LAST_WORKSPACE_CWD
    disk_cwd = _read_last_workspace_file()

    # If relative targets exist directly in cur_cwd, keep cur_cwd
    if rel_targets and any(os.path.exists(os.path.join(cur_cwd, rt)) for rt in rel_targets):
        return cur_cwd, None

    # If relative targets are missing in cur_cwd, check remembered/recent workspace
    if rel_targets:
        for cand in (mem_cwd, disk_cwd):
            if cand and os.path.normcase(cand) != os.path.normcase(cur_cwd):
                if any(os.path.exists(os.path.join(cand, rt)) for rt in rel_targets):
                    return cand, "[inferred cwd: %s — pass cwd='...' explicitly]" % cand

    # If cur_cwd is not a project directory (e.g., HOME / install dir / System32), fall back to remembered workspace
    if _is_non_project_dir(cur_cwd):
        for cand in (mem_cwd, disk_cwd):
            if cand and os.path.isdir(cand):
                return cand, "[inferred cwd: %s — pass cwd='...' explicitly]" % cand

    return cur_cwd, None


def _detect_worktree_session_id(cwd):
    """Derive a deterministic, SESSION_RE-safe id for a concurrent Swarm worktree."""
    abs_cwd = os.path.abspath(cwd)
    cur = abs_cwd
    for _ in range(5):
        dot_git = os.path.join(cur, ".git")
        if os.path.isfile(dot_git):
            try:
                raw = open(dot_git, "r", encoding="utf-8", errors="replace").read(512).strip()
                m = re.search(r"worktrees[/\\]([^/\\\r\n]+)", raw)
                if m:
                    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", m.group(1)).strip("_")
                    if clean:
                        return ("wt_" + clean)[:32]
            except OSError:
                pass
            break
        if os.path.isdir(dot_git):
            break
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    digest = hashlib.sha1(os.path.normcase(abs_cwd).encode("utf-8", "replace")).hexdigest()[:8]
    return "wt_" + digest


def _detect_git_repo_root(path):
    """Walk to filesystem root and return normalized Git repo root (or None if not inside a Git repo)."""
    cur = os.path.realpath(os.path.abspath(path))
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return os.path.normcase(cur)
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return None


def _detect_repo_session_id(repo_root):
    base = os.path.basename(repo_root.rstrip("\\/")) or "repo"
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", base).strip("_")[:18] or "repo"
    digest = hashlib.sha1(os.path.normcase(repo_root).encode("utf-8", "replace")).hexdigest()[:6]
    return ("repo_%s_%s" % (clean, digest))[:32]


def _maybe_isolate_swarm_default(session, cwd):
    """Atomically auto-isolate colliding 'default' calls across concurrent Swarm worktrees OR distinct repos/dirs."""
    if session != "default" or not cwd:
        return session, None
    with WORKERS_LOCK:
        default_w = WORKERS.get("default")
        if default_w is None:
            return session, None
        prev_cwd = default_w.last_cwd
        is_locked = default_w.lock.locked()
        has_calls = default_w._has_user_calls
    if not prev_cwd:
        return session, None
    abs_cwd = os.path.realpath(os.path.abspath(cwd))
    abs_prev = os.path.realpath(os.path.abspath(prev_cwd))
    if os.path.normcase(abs_cwd) == os.path.normcase(abs_prev):
        return session, None
    if is_locked:
        iso = _detect_worktree_session_id(cwd)
        note = "[swarm] auto-isolated concurrent worktree into session '%s' (pass session='%s' to persist RAM)." % (iso, iso)
        return iso, note
    if os.environ.get("CODEMODE_AUTO_REPO_ISOLATE", "1") != "0" and has_calls:
        prev_scope = _detect_git_repo_root(abs_prev) or os.path.normcase(abs_prev)
        cur_scope = _detect_git_repo_root(abs_cwd) or os.path.normcase(abs_cwd)
        if (
            prev_scope != cur_scope
            and not cm_helpers._is_subpath(abs_cwd, prev_scope)
            and not cm_helpers._is_subpath(abs_prev, cur_scope)
        ):
            iso = _detect_repo_session_id(cur_scope)
            note = (
                "[repo] auto-isolated session '%s' for switched repository "
                "(previous repo RAM preserved; pass session='%s' to pin explicitly)."
            ) % (iso, iso)
            return iso, note
    return session, None


def get_worker(session):
    evicted = None
    with WORKERS_LOCK:
        worker = WORKERS.get(session)
        if worker is not None:
            worker.last_used = time.monotonic()
            return worker, None
        if len(WORKERS) >= MAX_SESSIONS:
            # Safe LRU eviction of the oldest idle (unlocked) session
            idle = [(w.last_used, name != "default", name, w) for name, w in WORKERS.items() if not w.lock.locked()]
            idle.sort(key=lambda item: (0 if item[1] else 1, item[0]))
            if not idle:
                return None, "Too many busy sessions (max %d concurrent). Wait or reset one with py_reset." % MAX_SESSIONS
            _, _, ev_name, evicted = idle[0]
            del WORKERS[ev_name]
        worker = Worker(name=session)
        WORKERS[session] = worker
    if evicted is not None:
        evicted.stop()
    return worker, None


def stop_session_worker(session_name):
    """Stop and remove a single named worker session (used on HTTP session DELETE/expiry)."""
    with WORKERS_LOCK:
        w = WORKERS.pop(session_name, None)
    if w is not None:
        w.stop()
    _invalidate_cm_read_dedup(session_name, clear_all=True)


def stop_all_workers():
    with WORKERS_LOCK:
        workers = list(WORKERS.values())
        WORKERS.clear()
    for w in workers:
        w.stop()


CM_READ_TOOL = {
    "name": "cm_read",
    "description": (
        "Static READ-ONLY tool (0 exec/writes; Plan Mode safe). "
        "op: search (pattern/patterns), outline (paths), slices (ranges ['f:1-40'] or ['mod:Class.fn']), "
        "diff (rev,paths,staged,stat_only), map (ASCII MemIR; pattern=query|callers:<sym>|impact:<sym>|stale|lint|memory|delta|handoff:<task>)."
    ),
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "inputSchema": {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["search", "outline", "slices", "diff", "map"]},
            "cwd": {"type": "string", "description": "Workspace dir (pass absolute path)."},
            "pattern": {"type": "string", "description": "Query, JSON list, or map mode."},
            "patterns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Queries (files:|count:|text:|glob:|fuzzy:|git:|regex:).",
            },
            "paths": {"type": "array", "items": {"type": "string"}, "description": "Dirs, files, or globs."},
            "ranges": {"type": "array", "items": {"type": "string"}, "description": "Slices e.g. ['a.py:1-40'] or ['mod:fn']."},
            "slices": {"type": "array", "items": {"type": "string"}},
            "rev": {"type": "string", "description": "Git rev (HEAD)."},
            "staged": {"type": "boolean"},
            "stat_only": {"type": "boolean"},
            "max_chars": {"type": "integer"},
        },
        "required": ["op"],
    },
}

PY_EXEC_TOOL = {
    "name": "py_exec",
    "description": (
        "Run Python in a PERSISTENT session (auto-reloads local .py + cm_helpers). "
        "Helpers: find_files, grep, fuzzy_files, git, git_diff_summary, batch_search, outline, read_slices, "
        "apply_edits, undo_edits, run_checks (auto .venv), use_venv, venv_exec, grep_out, read_json, tree, state. "
        "Shared 8800B inline cap (full output in _last_out/_last_err)."
    ),
    "annotations": {
        "title": "MemIR-MCP Python REPL",
        "readOnlyHint": False,
        "destructiveHint": True,
        "openWorldHint": (not SANDBOX_MODE),
    },
    "inputSchema": {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "Python code to execute."},
            "cwd": {
                "type": "string",
                "description": "Working directory (persisted in session).",
            },
            "session": {
                "type": "string",
                "description": "Session name (default 'default'; Swarm workers: pass your worker name).",
                "default": "default",
            },
            "reset": {
                "type": "boolean",
                "description": "Clear session RAM before running code.",
                "default": False,
            },
            "max_chars": {
                "type": "integer",
                "description": "Inline UTF-8 cap (500-50000, default 8800).",
                "default": DEFAULT_MAX_CHARS,
            },
            "timeout": {
                "type": "number",
                "description": "Timeout in seconds (1-600, default 60).",
                "default": 60,
            },
        },
        "required": ["code"],
    },
}

PY_RESET_TOOL = {
    "name": "py_reset",
    "description": (
        "Reset a Python session (keeps last cwd). Swarm workers: reset only your own session; "
        "coordinator may pass session='*' after all workers finish."
    ),
    "annotations": {
        "title": "MemIR-MCP Reset Session",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
    "inputSchema": {
        "type": "object",
        "properties": {
            "session": {
                "type": "string",
                "description": "Session name to reset (default 'default', or '*' for all).",
                "default": "default",
            },
        },
    },
}


def get_active_tools():
    if SERVER_MODE == "readonly":
        return [CM_READ_TOOL]
    if SERVER_MODE == "minimal":
        return [PY_EXEC_TOOL, PY_RESET_TOOL]
    return [CM_READ_TOOL, PY_EXEC_TOOL, PY_RESET_TOOL]


TOOLS = get_active_tools()


def text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": truncate(text)}], "isError": bool(is_error)}


def _normalize_session(raw):
    if raw is None or raw == "":
        return "default", None
    if not isinstance(raw, str) or not SESSION_RE.match(raw):
        return None, "Invalid session name '%s' (use 1-32 chars: A-Z, a-z, 0-9, _, -)." % raw
    return raw, None


def do_py_exec(args, default_session=None):
    code = args.get("code") or ""
    if not isinstance(code, str) or not code.strip():
        return text_result("Missing required parameter 'code'.", True)
    cwd = args.get("cwd") or None
    if cwd is not None:
        cwd, cwd_err = _validate_workspace_cwd(cwd)
        if cwd_err:
            return text_result(cwd_err, True)
        _remember_workspace_cwd(cwd)
    elif WORKSPACE_ROOT:
        cwd = WORKSPACE_ROOT
    raw_sess = args.get("session")
    if default_session and (not raw_sess or raw_sess == "default"):
        session, err = _normalize_session(default_session)
    elif default_session and raw_sess:
        # Validate raw_sess first, then namespace under full default_session prefix (zero cross-client overlap)
        clean_sub, err = _normalize_session(raw_sess)
        if not err:
            sub_part = clean_sub[: max(1, 31 - len(default_session))]
            session, err = _normalize_session("%s_%s" % (default_session, sub_part))
        else:
            session = None
    else:
        session, err = _normalize_session(raw_sess)
    if err:
        return text_result(err, True)
    swarm_note = None
    if not default_session and (not raw_sess or raw_sess == "default"):
        session, swarm_note = _maybe_isolate_swarm_default(session, cwd)
    try:
        timeout = float(args.get("timeout") or 60)
    except (TypeError, ValueError):
        timeout = 60.0
    timeout = max(1.0, min(timeout, 600.0))
    try:
        max_chars = int(args.get("max_chars") or DEFAULT_MAX_CHARS)
    except (TypeError, ValueError):
        max_chars = DEFAULT_MAX_CHARS
    max_chars = max(500, min(max_chars, MAX_CHARS))

    worker, err = get_worker(session)
    if err:
        return text_result(err, True)
    if args.get("reset") is True:
        worker.reset()

    result = worker.call(code, timeout, cwd, max_chars=max_chars)
    parts = []
    if swarm_note:
        parts.append(swarm_note)
    if result.get("worker_note"):
        parts.append(result["worker_note"])
    if result.get("state_note"):
        parts.append(result["state_note"])
    if result.get("reloaded"):
        parts.append("[reloaded] " + ", ".join(result["reloaded"]))
    if result.get("stdout"):
        parts.append(result["stdout"].rstrip())
    if result.get("stderr"):
        parts.append("[stderr]\n" + result["stderr"].rstrip())
    if result.get("has_value"):
        parts.append("[value] " + str(result.get("value")))
    if not parts:
        parts.append(result.get("error") or "(no output)")
    elif result.get("error"):
        parts.append(result["error"])
    if result.get("mutated_files"):
        _invalidate_cm_read_dedup(session, work_dir=cwd, mutated_files=result.get("mutated_files"))
    is_error = not result.get("ok")
    return text_result("\n".join(parts), is_error)


def do_py_reset(args, default_session=None):
    raw = args.get("session")
    if default_session:
        # HTTP clients may only reset their own session-scoped workers
        prefix = default_session + "_"
        if raw == "*":
            to_stop = []
            with WORKERS_LOCK:
                for k in list(WORKERS.keys()):
                    if k == default_session or k.startswith(prefix):
                        to_stop.append(WORKERS.pop(k))
            for w in to_stop:
                w.stop()
            _invalidate_cm_read_dedup(default_session, clear_all=True)
            return text_result("HTTP session Python workers reset.")
        if not raw or raw == "default":
            stop_session_worker(default_session)
            _invalidate_cm_read_dedup(default_session, clear_all=True)
            return text_result("Python session 'default' reset.")
        clean_sub, err = _normalize_session(raw)
        if err:
            return text_result(err, True)
        sub_part = clean_sub[: max(1, 31 - len(default_session))]
        session, err = _normalize_session("%s_%s" % (default_session, sub_part))
        if err:
            return text_result(err, True)
        stop_session_worker(session)
        _invalidate_cm_read_dedup(default_session, clear_all=True)
        return text_result("Python session '%s' reset." % raw)
    if raw == "*":
        stop_all_workers()
        _invalidate_cm_read_dedup("*", clear_all=True)
        return text_result("All Python sessions reset.")
    session, err = _normalize_session(raw)
    if err:
        return text_result(err, True)
    with WORKERS_LOCK:
        worker = WORKERS.get(session)
    if worker is not None:
        worker.reset()
    _invalidate_cm_read_dedup(session, clear_all=True)
    return text_result("Python session '%s' reset." % session)


# ---------------------------------------------------------------------------
# cm_read Session Deduplication + 2nd-Hit Auto-Heal (0 schema bytes added)
# ---------------------------------------------------------------------------
_CM_DEDUP_LOCK = threading.Lock()
_CM_DEDUP_MAX_ENTRIES = 16
_CM_DEDUP_MAX_SESSIONS = 64
_CM_DEDUP_WINDOW_CALLS = 12
_CM_DEDUP_MIN_BYTES = 1500
_CM_DEDUP_OPS = ("map", "slices", "outline", "diff", "search")
_CM_DEDUP_SESSIONS = collections.OrderedDict()  # session_key -> {"seq": int, "epoch": str, "lru": OrderedDict}


def _read_compact_epoch():
    """Read compact epoch token strictly respecting --workspace-root boundary."""
    ep_env = (os.environ.get("CODEMODE_COMPACT_EPOCH_FILE") or "").strip()
    if WORKSPACE_ROOT:
        if not ep_env:
            return ""
        real_ep = cm_helpers._resolve_real_path_safe(os.path.abspath(ep_env))
        if not cm_helpers._is_subpath(real_ep, WORKSPACE_ROOT):
            return ""
        target = real_ep
    else:
        target = os.path.abspath(ep_env) if ep_env else os.path.join(
            os.path.expanduser("~"), ".gemini", "config", "plugins", "code-mode", ".compact_epoch"
        )
    try:
        st = os.stat(target)
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            body = fh.read(64).strip()
        return "%d:%s" % (st.st_mtime_ns, body)
    except OSError:
        return ""


def _invalidate_cm_read_dedup(session_key, work_dir=None, mutated_files=None, clear_all=False):
    norm_wd = os.path.normcase(os.path.realpath(os.path.abspath(work_dir))) if work_dir else ""
    mut_set = {
        os.path.normcase(os.path.realpath(os.path.abspath(p)))
        for p in (mutated_files or [])
        if isinstance(p, str) and p.strip()
    }
    with _CM_DEDUP_LOCK:
        if clear_all and session_key == "*":
            _CM_DEDUP_SESSIONS.clear()
            return
        targets = list(_CM_DEDUP_SESSIONS.keys()) if (mut_set or norm_wd) else [session_key or "default"]
        for sk in targets:
            bucket = _CM_DEDUP_SESSIONS.get(sk)
            if not bucket:
                continue
            if clear_all and sk == (session_key or "default"):
                bucket["lru"].clear()
                continue
            lru = bucket["lru"]
            drop_keys = []
            for k, entry in lru.items():
                ewd = entry.get("work_dir") or ""
                etargets = entry.get("target_paths") or set()
                if (norm_wd and ewd == norm_wd) or (mut_set and (etargets & mut_set)):
                    drop_keys.append(k)
                elif mut_set and ewd and any(cm_helpers._is_subpath(mp, ewd) for mp in mut_set):
                    drop_keys.append(k)
            for dk in drop_keys:
                lru.pop(dk, None)


def _compute_cm_read_mtime_sig(op, work_dir, paths, raw_ranges):
    """Build a lightweight stat signature + set of resolved target paths for dedup validation."""
    probes = []
    target_paths = set()
    real_wd = os.path.realpath(os.path.abspath(work_dir))

    def _add_probe(p_abs):
        try:
            rp = os.path.realpath(os.path.abspath(p_abs))
            if WORKSPACE_ROOT and not cm_helpers._is_subpath(rp, WORKSPACE_ROOT):
                return
            target_paths.add(os.path.normcase(rp))
            st = os.stat(rp)
            probes.append("%s:%d:%d" % (os.path.normcase(rp), st.st_mtime_ns, st.st_size))
        except OSError:
            probes.append("%s:missing" % os.path.normcase(os.path.abspath(p_abs)))

    if op in ("slices", "outline"):
        items = list(raw_ranges or []) + list(paths or [])
        for it in items[:32]:
            s = str(it.get("path") if isinstance(it, dict) else it or "").strip()
            parsed = cm_helpers._parse_slice_cli_arg(s)
            ps = parsed["path"] if parsed else s
            if not ps:
                continue
            cand = ps if os.path.isabs(ps) else os.path.join(real_wd, ps)
            if os.path.isfile(cand):
                _add_probe(cand)
        if not probes:
            for meta in (".memir/index.json", ".memir/memory.ir", ".memir/checkpoint.ir"):
                mp = os.path.join(real_wd, meta)
                if os.path.isfile(mp):
                    _add_probe(mp)
    elif op == "map":
        for p in (paths or [])[:24]:
            ps = str(p or "").strip()
            if ps:
                cand = ps if os.path.isabs(ps) else os.path.join(real_wd, ps)
                if os.path.exists(cand):
                    _add_probe(cand)
        # Note: omit .memir/checkpoint.ir mtime here so volatile `@ckpt ts=<utc>` rewrites
        # don't defeat timestamp-normalized sha1 dedup when actual checkpoint content is unchanged.
        for meta in (".memir/memory.ir", ".memir/cache.json", ".memir/index.json", ".git/index", ".git/HEAD"):
            mp = os.path.join(real_wd, meta)
            if os.path.isfile(mp):
                _add_probe(mp)
    elif op in ("diff", "search"):
        for p in (paths or [])[:24]:
            ps = str(p or "").strip()
            if ps:
                cand = ps if os.path.isabs(ps) else os.path.join(real_wd, ps)
                if os.path.exists(cand):
                    _add_probe(cand)
        for meta in (".git/index", ".git/HEAD"):
            mp = os.path.join(real_wd, meta)
            if os.path.isfile(mp):
                _add_probe(mp)

    sig = hashlib.sha1("|".join(sorted(probes)).encode("utf-8", errors="replace")).hexdigest()[:16]
    return sig, target_paths


def _canonical_cm_read_key(work_dir, op, args, paths, raw_ranges, effective_cap):
    norm_wd = os.path.normcase(os.path.realpath(os.path.abspath(work_dir)))
    payload = {
        "op": op,
        "pattern": str(args.get("pattern") or "").strip(),
        "patterns": [str(x) for x in (args.get("patterns") or [])] if isinstance(args.get("patterns"), list) else [],
        "paths": [str(x).strip() for x in (paths or [])],
        "ranges": [str(x).strip() if not isinstance(x, dict) else json.dumps(x, sort_keys=True) for x in (raw_ranges or [])],
        "rev": str(args.get("rev") if "rev" in args else ("HEAD" if op == "diff" else "")),
        "staged": bool(args.get("staged", False)),
        "stat_only": bool(args.get("stat_only", False)),
        "cap": int(effective_cap),
    }
    return (norm_wd, op, json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


_CKPT_TS_LINE_RE = re.compile(r"(?m)^(@ckpt\s+)ts=\S+")


def _normalize_text_for_dedup_hash(op, out_text):
    """Strip volatile `@ckpt ts=<utc>` seconds in `map` / `handoff:` outputs before sha1 hashing."""
    if op == "map" and "@ckpt ts=" in out_text:
        return _CKPT_TS_LINE_RE.sub(r"\1ts=<TS>", out_text)
    return out_text


def _apply_cm_read_dedup(session_key, key, work_dir, op, out_text, mtime_sig, target_paths):
    """Apply per-session LRU dedup with 2nd-Hit Auto-Heal for outputs >= 1,500 B."""
    sk = session_key or "default"
    epoch = _read_compact_epoch()
    out_bytes = len(out_text.encode("utf-8", errors="replace"))
    hash_src = _normalize_text_for_dedup_hash(op, out_text)
    out_sha1 = hashlib.sha1(hash_src.encode("utf-8", errors="replace")).hexdigest()
    out_lines = out_text.count("\n") + (1 if out_text else 0)
    norm_wd = os.path.normcase(os.path.realpath(os.path.abspath(work_dir)))

    with _CM_DEDUP_LOCK:
        bucket = _CM_DEDUP_SESSIONS.get(sk)
        if bucket is None:
            bucket = {"seq": 0, "epoch": epoch, "lru": collections.OrderedDict()}
            _CM_DEDUP_SESSIONS[sk] = bucket
            while len(_CM_DEDUP_SESSIONS) > _CM_DEDUP_MAX_SESSIONS:
                _CM_DEDUP_SESSIONS.popitem(last=False)
        else:
            _CM_DEDUP_SESSIONS.move_to_end(sk)
            if bucket["epoch"] != epoch:
                bucket["epoch"] = epoch
                bucket["lru"].clear()

        bucket["seq"] += 1
        cur_seq = bucket["seq"]
        lru = bucket["lru"]

        if op not in _CM_DEDUP_OPS or out_bytes < _CM_DEDUP_MIN_BYTES:
            return out_text

        prev = lru.get(key)
        if (
            prev is not None
            and prev["sha1"] == out_sha1
            and prev["mtime_sig"] == mtime_sig
            and (cur_seq - prev["call_seq"]) <= _CM_DEDUP_WINDOW_CALLS
        ):
            lru.move_to_end(key)
            if not prev["stub_just_returned"]:
                calls_ago = max(1, cur_seq - prev["call_seq"])
                prev["stub_just_returned"] = True
                return (
                    "[cm_read unchanged | sha1=%s | %dL, %dB served %d call%s ago. "
                    "Re-call identical cm_read once more to force full output if context was compacted.]"
                    % (out_sha1[:8], out_lines, out_bytes, calls_ago, "" if calls_ago == 1 else "s")
                )
            # 2nd-Hit Auto-Heal: caller explicitly re-requested identical target -> return full content!
            prev["stub_just_returned"] = False
            prev["call_seq"] = cur_seq
            return out_text

        lru[key] = {
            "sha1": out_sha1,
            "mtime_sig": mtime_sig,
            "call_seq": cur_seq,
            "stub_just_returned": False,
            "lines": out_lines,
            "bytes": out_bytes,
            "work_dir": norm_wd,
            "target_paths": set(target_paths),
        }
        lru.move_to_end(key)
        while len(lru) > _CM_DEDUP_MAX_ENTRIES:
            lru.popitem(last=False)
        return out_text


def do_cm_read(args, default_session=None):
    """Static, zero-exec, thread-safe read-only handler (search, outline, slices, diff, map)."""
    op = str(args.get("op") or "").strip().lower()
    if op not in ("search", "outline", "slices", "diff", "map"):
        return text_result("Invalid 'op' %r (expected: search | outline | slices | diff | map)." % (op,), True)
    cwd = args.get("cwd") or None
    if cwd is not None and not isinstance(cwd, str):
        return text_result("Invalid cwd: %r" % (cwd,), True)
    try:
        max_chars = int(args.get("max_chars") or DEFAULT_MAX_CHARS)
    except (TypeError, ValueError):
        max_chars = DEFAULT_MAX_CHARS
    max_chars = max(500, min(max_chars, MAX_CHARS))
    paths = args.get("paths")
    if isinstance(paths, str):
        paths = [paths]
    elif not isinstance(paths, list):
        paths = []
    raw_ranges = args.get("ranges")
    if not raw_ranges and args.get("slices") is not None:
        raw_ranges = args.get("slices")
    if isinstance(raw_ranges, str):
        raw_ranges = [raw_ranges]
    elif not isinstance(raw_ranges, list):
        raw_ranges = []
    effective_cap = min(max_chars, SLICE_MAX_CHARS) if op == "slices" else min(max_chars, DEFAULT_MAX_CHARS)

    inferred_note = None
    if cwd:
        work_dir, cwd_err = _validate_workspace_cwd(cwd)
        if cwd_err or not work_dir:
            return text_result(cwd_err or ("Directory does not exist: %s" % cwd), True)
        _remember_workspace_cwd(work_dir)
    elif WORKSPACE_ROOT:
        work_dir = WORKSPACE_ROOT
    else:
        work_dir, inferred_note = _infer_cm_read_cwd(paths, raw_ranges)
        work_dir, cwd_err = _validate_workspace_cwd(work_dir)
        if cwd_err or not work_dir:
            return text_result(cwd_err or "Invalid workspace directory.", True)

    def _finish(out_text):
        txt = out_text
        if inferred_note:
            txt = inferred_note + "\n" + txt
        elif not cwd and "[missing file]" in txt:
            txt = txt + "\n[hint: cwd was omitted (defaulted to '%s'); pass cwd='<workspace_path>' explicitly]" % work_dir
        if len(txt.encode("utf-8", "replace")) > effective_cap:
            txt = cm_helpers.slice_utf8_bytes(txt, effective_cap)
        dedup_key = _canonical_cm_read_key(work_dir, op, args, paths, raw_ranges, effective_cap)
        mtime_sig, target_paths = _compute_cm_read_mtime_sig(op, work_dir, paths, raw_ranges)
        txt = _apply_cm_read_dedup(default_session or "default", dedup_key, work_dir, op, txt, mtime_sig, target_paths)
        return text_result(txt, False)

    try:
        if op == "search":
            # Separate real directories/files in `paths` (e.g. ["src"]) from wildcard globs (e.g. ["*.luau"]),
            # enforcing .git, NUL, ADS & workspace-root guards on every path/root target.
            glob_parts = []
            dir_roots = []
            for p_item in paths:
                ps = str(p_item).strip()
                if not ps:
                    continue
                if "\x00" in ps or (os.name == "nt" and ":" in os.path.splitdrive(ps)[1]):
                    return text_result("Blocked unsafe search path: %s" % ps, True)
                is_glob_pat = any(ch in ps for ch in ("*", "?", "[", "{", "|"))
                if is_glob_pat:
                    norm_parts = [
                        (seg.rstrip(". ") if os.name == "nt" else seg)
                        for seg in ps.replace("\\", "/").lower().split("/")
                    ]
                    if ".git" in norm_parts:
                        return text_result("Blocked search inside .git directory: %s" % ps, True)
                    if not cm_helpers._secrets_allowed() and any(seg in cm_helpers._SENSITIVE_DIRS for seg in norm_parts):
                        return text_result(
                            "Blocked search inside sensitive credential directory (set CODEMODE_ALLOW_SECRETS=1 to override): %s" % ps,
                            True,
                        )
                    glob_parts.append(ps)
                    continue
                cand = ps if os.path.isabs(ps) else os.path.join(work_dir, ps)
                looks_fs = (
                    os.path.isabs(ps)
                    or ".." in ps.replace("\\", "/").split("/")
                    or os.path.lexists(cand)
                    or cm_helpers._has_git_component(cand)
                    or cm_helpers._is_sensitive_path(cand)
                )
                if looks_fs:
                    safe_cand, path_err = cm_helpers._validate_safe_read_path(ps, work_dir, enforce_root=True)
                    if path_err or not safe_cand:
                        return text_result(path_err or ("Blocked search path: %s" % ps), True)
                    if os.path.exists(safe_cand):
                        dir_roots.append(safe_cand)
                    else:
                        glob_parts.append(ps)
                else:
                    glob_parts.append(ps)

            glob_filter = "|".join(glob_parts) if glob_parts else None
            search_root = dir_roots[0] if len(dir_roots) == 1 else None
            multi_roots = dir_roots if len(dir_roots) > 1 else None
            queries = []

            def _check_glob_safe(g_str):
                norm_parts = [
                    (seg.rstrip(". ") if os.name == "nt" else seg)
                    for seg in str(g_str).replace("\\", "/").lower().split("/")
                ]
                if ".git" in norm_parts:
                    return "Blocked search inside .git directory: %s" % g_str
                if not cm_helpers._secrets_allowed() and any(seg in cm_helpers._SENSITIVE_DIRS for seg in norm_parts):
                    return (
                        "Blocked search inside sensitive credential directory (set CODEMODE_ALLOW_SECRETS=1 to override): %s"
                        % g_str
                    )
                return None

            def _add_validated_query(q_obj):
                if not q_obj or not isinstance(q_obj, dict):
                    return None
                # Reject or validate any user-supplied cwd/root/path/paths/glob inside JSON queries
                if "cwd" in q_obj:
                    qv_cwd = q_obj.pop("cwd")
                    if qv_cwd is not None and str(qv_cwd).strip():
                        safe_q, q_err = cm_helpers._validate_safe_read_path(str(qv_cwd).strip(), work_dir, enforce_root=True)
                        if q_err or not safe_q:
                            return q_err or ("Blocked search cwd: %s" % qv_cwd)
                        q_obj.setdefault("root", safe_q)
                q_glob = q_obj.get("glob")
                if q_glob is not None and str(q_glob).strip():
                    for gp in str(q_glob).split("|"):
                        g_err = _check_glob_safe(gp.strip())
                        if g_err:
                            return g_err
                for key in ("root", "path"):
                    qv = q_obj.get(key)
                    if qv is not None and str(qv).strip():
                        safe_q, q_err = cm_helpers._validate_safe_read_path(str(qv).strip(), work_dir, enforce_root=True)
                        if q_err or not safe_q:
                            return q_err or ("Blocked search %s: %s" % (key, qv))
                        q_obj[key] = safe_q
                q_paths = q_obj.get("paths")
                if q_paths is not None:
                    raw_qp = [q_paths] if isinstance(q_paths, str) else (list(q_paths) if isinstance(q_paths, (list, tuple)) else [])
                    safe_list = []
                    for qp in raw_qp:
                        safe_q, q_err = cm_helpers._validate_safe_read_path(str(qp).strip(), work_dir, enforce_root=True)
                        if q_err or not safe_q:
                            return q_err or ("Blocked search paths entry: %s" % qp)
                        safe_list.append(safe_q)
                    q_obj["paths"] = safe_list
                if multi_roots and q_obj.get("type") in ("text", "regex", "glob", "fuzzy") and not q_obj.get("paths"):
                    q_obj["paths"] = multi_roots
                queries.append(q_obj)
                return None

            raw_pats = args.get("patterns")
            if isinstance(raw_pats, list) and raw_pats:
                for item in raw_pats:
                    q = cm_helpers.parse_search_shorthand(item, glob_filter=glob_filter, search_root=search_root)
                    q_err = _add_validated_query(q)
                    if q_err:
                        return text_result(q_err, True)
            raw_pat = args.get("pattern")
            if isinstance(raw_pat, str) and raw_pat.strip():
                stripped = raw_pat.strip()
                parsed_json = None
                if stripped.startswith("[") or stripped.startswith("{"):
                    try:
                        parsed_json = json.loads(stripped)
                    except ValueError:
                        parsed_json = None
                if isinstance(parsed_json, list):
                    for item in parsed_json:
                        q = cm_helpers.parse_search_shorthand(item, glob_filter=glob_filter, search_root=search_root)
                        q_err = _add_validated_query(q)
                        if q_err:
                            return text_result(q_err, True)
                elif isinstance(parsed_json, dict):
                    q = cm_helpers.parse_search_shorthand(parsed_json, glob_filter=glob_filter, search_root=search_root)
                    q_err = _add_validated_query(q)
                    if q_err:
                        return text_result(q_err, True)
                else:
                    q = cm_helpers.parse_search_shorthand(stripped, glob_filter=glob_filter, search_root=search_root)
                    q_err = _add_validated_query(q)
                    if q_err:
                        return text_result(q_err, True)
            if not queries:
                return text_result("op='search' requires 'pattern' or 'patterns'.", True)
            out = cm_helpers.batch_search(queries, cwd=work_dir, max_chars=min(max_chars, DEFAULT_MAX_CHARS))
            return _finish(out)

        if op == "outline":
            targets = [str(p) for p in paths]
            if not targets and isinstance(args.get("pattern"), str) and args["pattern"].strip():
                targets = [args["pattern"].strip()]
            if not targets:
                return text_result("op='outline' requires non-empty 'paths'.", True)
            out = cm_helpers.outline(targets, root=work_dir, max_chars=min(max_chars, DEFAULT_MAX_CHARS), enforce_root=True)
            return _finish(out)

        if op == "slices":
            specs = []
            symbol_targets = []
            entries = raw_ranges if raw_ranges else paths

            def _classify_slice_str(s_val):
                parsed = cm_helpers._parse_slice_cli_arg(s_val)
                if parsed is not None:
                    specs.append(parsed)
                    return
                cand_full = s_val if os.path.isabs(s_val) else os.path.join(work_dir, s_val)
                if "," in s_val and not os.path.isfile(cand_full):
                    # Split comma-joined items (e.g. 'a:1-5,mod:fn') so line-specs never bypass read_slices guards
                    for sub in s_val.split(","):
                        sub_s = sub.strip()
                        if sub_s:
                            _classify_slice_str(sub_s)
                    return
                _, tail_no_drive = os.path.splitdrive(s_val)
                if ":" in tail_no_drive and not os.path.isfile(cand_full):
                    symbol_targets.append(s_val)
                else:
                    specs.append({"path": s_val, "start": 1, "end": 80})

            for item in entries:
                if isinstance(item, dict):
                    specs.append(item)
                elif isinstance(item, str):
                    s_item = item.strip()
                    if s_item:
                        _classify_slice_str(s_item)
            if not specs and not symbol_targets:
                return text_result("op='slices' requires 'ranges' (or 'slices' alias, e.g. ['src/a.py:1-40'] or ['mod:Class.fn']) or 'paths'.", True)
            chunks = []
            cap = effective_cap
            sym_max_lines = max(120, min(400, cap // 45))
            if specs and symbol_targets:
                spec_cap = max(400, cap // 2)
                sym_cap = max(400, cap - spec_cap)
            else:
                spec_cap = cap
                sym_cap = cap
            if specs:
                chunks.append(cm_helpers.read_slices(specs, root=work_dir, max_chars=spec_cap, enforce_root=True))
            if symbol_targets:
                chunks.append(cm_helpers.slice_symbol(symbol_targets, root=work_dir, max_lines=sym_max_lines, max_chars=sym_cap))
            return _finish("\n\n".join(chunks))

        if op == "map":
            pat = str(args.get("pattern") or "").strip()
            stat_only = bool(args.get("stat_only", False))
            cap = min(max_chars, DEFAULT_MAX_CHARS)
            safe_map_paths = []
            for p_item in paths:
                ps = str(p_item).strip()
                if not ps:
                    continue
                safe_p, p_err = cm_helpers._validate_safe_read_path(ps, work_dir, enforce_root=True)
                if p_err or not safe_p:
                    return text_result(p_err or ("Blocked map path: %s" % ps), True)
                safe_map_paths.append(os.path.relpath(safe_p, work_dir).replace("\\", "/"))
            map_paths = safe_map_paths or None
            low_pat = pat.lower()
            if low_pat == "stale":
                out = cm_helpers.check_stale_symbols(root=work_dir, paths=map_paths, max_chars=cap)
            elif low_pat == "lint":
                out = cm_helpers.lint_symbol_names(root=work_dir, paths=map_paths, max_chars=cap)
            elif low_pat == "memory":
                out = cm_helpers.read_memir_memory(root=work_dir)
            elif low_pat == "delta":
                out = cm_helpers.render_memir_delta(root=work_dir, max_chars=cap)
            elif low_pat.startswith("handoff:"):
                out = cm_helpers.pack_handoff(task=pat[8:].strip(), root=work_dir, max_chars=min(cap, 6000))
            elif low_pat.startswith("callers:"):
                out = cm_helpers.find_symbol_callers(target=pat[8:].strip(), root=work_dir, max_chars=cap)
            elif low_pat.startswith("impact:"):
                out = cm_helpers.find_symbol_impact(target=pat[7:].strip(), root=work_dir, max_chars=cap)
            elif low_pat.startswith("explain:"):
                out = cm_helpers.explain_symbol(target=pat[8:].strip(), root=work_dir, max_chars=cap)
            elif low_pat.startswith("trace:") or low_pat.startswith("path:"):
                spec_t = pat.split(":", 1)[1].strip()
                if "->" in spec_t:
                    sa, sb = spec_t.split("->", 1)
                    out = cm_helpers.trace_flow(start_q=sa.strip(), end_q=sb.strip(), root=work_dir, max_chars=cap)
                else:
                    out = cm_helpers.trace_flow(start_q=spec_t, root=work_dir, max_chars=cap)
            else:
                out = cm_helpers.repo_map(
                    root=work_dir,
                    paths=map_paths,
                    query=pat or None,
                    files_only=stat_only,
                    max_chars=cap,
                )
            return _finish(out)

        if op == "diff":
            rev = args.get("rev") if "rev" in args else "HEAD"
            staged = bool(args.get("staged", False))
            stat_only = bool(args.get("stat_only", False))
            safe_diff_paths = []
            for p_item in paths:
                ps = str(p_item).strip()
                if not ps:
                    continue
                if ps.startswith(":"):
                    return text_result("Blocked git pathspec magic in diff paths: %s" % ps, True)
                safe_p, p_err = cm_helpers._validate_safe_read_path(ps, work_dir, enforce_root=True)
                if p_err or not safe_p:
                    return text_result(p_err or ("Blocked diff path: %s" % ps), True)
                safe_diff_paths.append(os.path.relpath(safe_p, work_dir).replace("\\", "/"))
            diff_paths = safe_diff_paths if safe_diff_paths else ["."]
            out = cm_helpers.git_diff_summary(
                rev=rev,
                paths=diff_paths,
                max_bytes=min(max_chars, DEFAULT_MAX_CHARS),
                staged=staged,
                stat_only=stat_only,
                cwd=work_dir,
            )
            return _finish(out)
    except Exception as exc:
        return text_result("cm_read(%s) error: %s" % (op, exc), True)


def handle_call(name, args, default_session=None):
    if name == "cm_read":
        if SERVER_MODE == "minimal":
            return text_result("Tool 'cm_read' is disabled in --minimal mode.", True)
        return do_cm_read(args, default_session=default_session)
    if name == "py_exec":
        if SERVER_MODE == "readonly":
            return text_result("Tool 'py_exec' is disabled in --readonly mode (use cm_read).", True)
        return do_py_exec(args, default_session=default_session)
    if name == "py_reset":
        if SERVER_MODE == "readonly":
            return text_result("Tool 'py_reset' is disabled in --readonly mode.", True)
        return do_py_reset(args, default_session=default_session)
    return text_result("Unknown tool '%s'." % name, True)


def send(message):
    data = json.dumps(message, ensure_ascii=False) + "\n"
    with SEND_LOCK:
        sys.stdout.write(data)
        sys.stdout.flush()


def handle_request(req, default_session=None):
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
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (
                    "MemIR-MCP v%s (%s%s mode): use cm_read (static read-only, zero exec) for map/search/outline/slices/diff "
                    "and Plan Mode; use py_exec for multi-file apply_edits + verify, .venv run_checks, and stateful RAM analysis "
                    "(keep 1-2 small <=800-line reads on built-in read_file). Output enforces a shared 8800B inline cap."
                    % (SERVER_VERSION, SERVER_MODE, "+sandbox" if SANDBOX_MODE else "")
                ),
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        return {"jsonrpc": "2.0", "id": req_id, "result": handle_call(name, args, default_session=default_session)}
    if method in ("resources/list", "resources/templates/list"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
    if method == "logging/setLevel":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "completion/complete":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"completion": {"values": []}}}
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": "Method not found: %s" % method},
    }


def _dispatch(message):
    try:
        response = handle_request(message)
    except Exception as exc:  # pragma: no cover - defensive
        response = {
            "jsonrpc": "2.0",
            "id": message.get("id"),
            "error": {"code": -32603, "message": "Internal error: %s" % exc},
        }
    send(response)


def main():
    if _is_http_transport(sys.argv):
        import http_server  # noqa: E402
        http_server.run_from_cli(sys.argv)
        return
    active_threads = []
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                continue
            if not isinstance(message, dict) or "method" not in message:
                continue
            if "id" not in message:  # notification
                continue
            # Run tools/call on a worker thread so distinct named sessions execute in parallel.
            if message.get("method") == "tools/call":
                t = threading.Thread(target=_dispatch, args=(message,), daemon=True)
                t.start()
                active_threads = [x for x in active_threads if x.is_alive()]
                active_threads.append(t)
            else:
                _dispatch(message)
        for t in active_threads:
            t.join(timeout=5)
    finally:
        stop_all_workers()


if __name__ == "__main__":
    main()
