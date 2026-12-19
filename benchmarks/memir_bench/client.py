"""Minimal MCP stdio JSON-RPC client for MemIR-MCP's `server.py`.

Ruling (plan Task 2): the server speaks newline-delimited JSON-RPC 2.0, so we talk to it
directly instead of through the async `mcp` SDK; this keeps wall-clock timings free of
event-loop overhead. `tests/test_client.py` cross-checks `tools/list` against the SDK.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class CallResult:
    text: str
    is_error: bool
    ms: float


class MemIRServer:
    """Spawn `python -u <memir_dir>/server.py` and issue tool calls."""

    def __init__(self, memir_dir: Path | str, env: Optional[Dict[str, str]] = None,
                 timeout: float = 120.0, python: str = sys.executable, script: str = "server.py",
                 args: Optional[List[str]] = None):
        self.memir_dir = Path(memir_dir)
        self.env = dict(env or {})
        self.timeout = timeout
        self.python = python
        self.script = script
        self.args = list(args or [])
        self.proc: Optional[subprocess.Popen] = None
        self._q: "queue.Queue[str]" = queue.Queue()
        self._id = 0
        self.spawn_ms = 0.0

    # -- lifecycle -------------------------------------------------------
    def start(self) -> "MemIRServer":
        env = os.environ.copy()
        for k in list(env):
            if k.startswith("CODEMODE_") or k.startswith("MEMIR_WORKSPACE"):
                del env[k]
        env.update(self.env)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        t0 = time.perf_counter()
        self.proc = subprocess.Popen(
            [self.python, "-u", str(self.memir_dir / self.script), *self.args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=str(self.memir_dir), env=env, bufsize=0,
        )
        self._q = queue.Queue()
        threading.Thread(target=self._reader, args=(self.proc, self._q), daemon=True).start()
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "memir-bench", "version": "2"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.spawn_ms = (time.perf_counter() - t0) * 1000.0
        return self

    def stop(self) -> None:
        p = self.proc
        self.proc = None
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)

    def restart(self) -> None:
        self.stop()
        self.start()

    def __enter__(self) -> "MemIRServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- protocol --------------------------------------------------------
    @staticmethod
    def _reader(proc: subprocess.Popen, q: "queue.Queue[str]") -> None:
        for raw in iter(proc.stdout.readline, b""):
            q.put(raw.decode("utf-8", "replace"))
        q.put("")  # EOF sentinel

    def _send(self, msg: Dict[str, Any]) -> None:
        assert self.proc is not None
        self.proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _rpc(self, method: str, params: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        self._id += 1
        rid = self._id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + (timeout or self.timeout)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"{method} timed out after {timeout or self.timeout}s")
            try:
                line = self._q.get(timeout=left)
            except queue.Empty:
                continue
            if line == "":
                raise ConnectionError("server exited")
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == rid:
                return msg

    def list_tools(self) -> List[Dict[str, Any]]:
        return self._rpc("tools/list", {})["result"]["tools"]

    def list_tools_raw(self) -> str:
        """Compact JSON of the tools array (the bytes resident in an agent's context)."""
        return json.dumps(self.list_tools(), separators=(",", ":"), ensure_ascii=False)

    def call(self, tool: str, args: Dict[str, Any], timeout: Optional[float] = None) -> CallResult:
        t0 = time.perf_counter()
        try:
            msg = self._rpc("tools/call", {"name": tool, "arguments": args}, timeout=timeout)
        except (TimeoutError, ConnectionError, OSError) as exc:
            ms = (time.perf_counter() - t0) * 1000.0
            # Leave the server in a known state for the next call.
            try:
                self.restart()
            except Exception:
                pass
            return CallResult(f"TIMEOUT/ERROR: {exc}", True, ms)
        ms = (time.perf_counter() - t0) * 1000.0
        if "error" in msg:
            return CallResult(f"RPC ERROR: {msg['error']}", True, ms)
        res = msg.get("result") or {}
        text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        return CallResult(text, bool(res.get("isError")), ms)
