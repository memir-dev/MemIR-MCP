#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for MemIR-MCP server mode / sandbox flag parsing (incl. the `--guard` alias)."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server  # noqa: E402

_CLEAN_ENV_KEYS = ("CODEMODE_MODE", "CODEMODE_SANDBOX", "CODEMODE_TRANSPORT", "CODEMODE_HTTP_ALLOW_UNSANDBOXED_SPLIT")


def _parse(argv, **env):
    base = {k: v for k, v in os.environ.items() if k not in _CLEAN_ENV_KEYS}
    base.update(env)
    with mock.patch.dict(os.environ, base, clear=True):
        return server._parse_server_mode_and_sandbox(["server.py"] + list(argv))


class TestServerModeParsing(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(_parse([]), ("split", False))
        self.assertEqual(_parse(["--http"]), ("readonly", False))

    def test_sandbox_and_guard_alias_are_equivalent(self):
        for flag in ("--sandbox", "--guard"):
            self.assertEqual(_parse([flag]), ("split", True), flag)
            self.assertEqual(_parse(["--http", flag]), ("split", True), flag)
        for val in ("sandbox", "guard"):
            self.assertEqual(_parse(["--mode", val]), ("split", True), val)
            self.assertEqual(_parse(["--mode=" + val]), ("split", True), val)
            self.assertEqual(_parse([], CODEMODE_MODE=val), ("split", True), val)

    def test_readonly_overrides_guard(self):
        self.assertEqual(_parse(["--guard", "--readonly"]), ("readonly", False))

    def test_http_ignores_inherited_unsandboxed_modes(self):
        for val in ("split", "minimal"):
            self.assertEqual(_parse(["--http"], CODEMODE_MODE=val), ("readonly", False), val)
        self.assertEqual(_parse(["--http"], CODEMODE_MODE="guard"), ("split", True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
