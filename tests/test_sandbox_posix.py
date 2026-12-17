#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""POSIX-only regression tests for the MemIR-MCP `--sandbox` path resolver.

Covers audit finding NEW-1: on POSIX the kernel expands symlinks left-to-right
*before* evaluating `..`, so a pre-existing in-workspace symlink such as
`sub/link -> /outside/dir` makes `sub/link/../secret` resolve OUTSIDE the
workspace. A resolver that collapses `..` lexically first would wrongly see
`sub/secret` (inside) and allow the escape.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = str(ROOT / "server.py")


@unittest.skipIf(os.name == "nt", "POSIX symlink-before-'..' semantics only")
class TestPosixSandboxSymlinkTraversal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # realpath: macOS /var -> /private/var, so compare against canonical paths
        base = Path(os.path.realpath(self.tmp.name))
        self.ws = base / "ws"
        (self.ws / "sub").mkdir(parents=True)
        (self.ws / "src").mkdir()
        (self.ws / "src" / "app.py").write_text("IN_WS_OK = 1\n", encoding="utf-8")
        outside_dir = base / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "inner.txt").write_text("OUTSIDE_INNER_555\n", encoding="utf-8")
        (base / "outside_secret.txt").write_text("LEAK_777\n", encoding="utf-8")
        # Pre-planted symlinks (created by the test harness, NOT by sandboxed code)
        os.symlink(str(outside_dir), str(self.ws / "sub" / "link"))
        os.symlink(str(self.ws / "src"), str(self.ws / "in_link"))
        self.base = base
        self.proc = subprocess.Popen(
            [sys.executable, "-u", SERVER, "--sandbox", "--workspace-root", str(self.ws)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._rid = 0
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "posix-sb", "version": "1.0"}})

    def tearDown(self):
        try:
            self._rpc("tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        except Exception:
            pass
        for p in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                p.close()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.tmp.cleanup()

    def _rpc(self, method, params=None):
        self._rid += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self._rid, "method": method, "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("server exited: " + self.proc.stderr.read())
        return json.loads(line)

    def _py(self, code):
        r = self._rpc("tools/call", {"name": "py_exec", "arguments": {"code": code}})
        return r["result"]["isError"], r["result"]["content"][0]["text"]

    def test_01_symlink_then_dotdot_escape_is_blocked(self):
        # Sanity: the kernel really does resolve this path outside the workspace
        escape_rel = "sub/link/../outside_secret.txt"
        self.assertEqual(
            os.path.realpath(str(self.ws / escape_rel)),
            str(self.base / "outside_secret.txt"),
        )
        code = (
            "caught = []\n"
            "for tag, fn in [\n"
            "    ('read_dotdot', lambda: open('sub/link/../outside_secret.txt').read()),\n"
            "    ('write_dotdot', lambda: open('sub/link/../planted.txt', 'w').write('x')),\n"
            "    ('read_through_link', lambda: open('sub/link/inner.txt').read()),\n"
            "    ('listdir_dotdot', lambda: __import__('os').listdir('sub/link/..')),\n"
            "]:\n"
            "    try:\n"
            "        out = fn()\n"
            "        raise AssertionError('ESCAPED via ' + tag + ': ' + repr(out)[:80])\n"
            "    except PermissionError as exc:\n"
            "        assert '[sandbox]' in str(exc), str(exc)\n"
            "        caught.append(tag)\n"
            "print('POSIX_DOTDOT_BLOCKED', len(caught))\n"
        )
        is_err, txt = self._py(code)
        self.assertFalse(is_err, txt)
        self.assertIn("POSIX_DOTDOT_BLOCKED 4", txt)
        self.assertNotIn("LEAK_777", txt)
        self.assertFalse((self.base / "planted.txt").exists(), "sandbox wrote outside the workspace")

    def test_02_in_workspace_symlink_and_plain_dotdot_still_work(self):
        code = (
            "a = open('in_link/app.py').read()\n"
            "b = open('sub/../src/app.py').read()\n"
            "assert 'IN_WS_OK' in a and 'IN_WS_OK' in b, (a, b)\n"
            "print('POSIX_LEGIT_OK')\n"
        )
        is_err, txt = self._py(code)
        self.assertFalse(is_err, txt)
        self.assertIn("POSIX_LEGIT_OK", txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
