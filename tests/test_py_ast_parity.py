#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Differential Oracle: Python stdlib `ast.parse` vs native `memir-rust dump-symbols`.

Proves that `memir-rust` extracts 100% of top-level, class-nested, and control-flow-nested
(`if`/`elif`/`else`/`try`/`except`/`finally`/`with`) `def`/`async def`/`class` symbols
across the torture corpus and core repository Python modules.
"""
import ast
import json
import os
import subprocess
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from memir import host_policy  # noqa: E402

CORPUS_DIR = os.path.join(REPO_ROOT, "tests", "corpus")
RUST_BIN = host_policy.target_rust_binary(REPO_ROOT)
REQUIRE_RUST = (os.environ.get("MEMIR_REQUIRE_RUST") or "").strip() == "1"


def _collect_py_ast_symbols(py_path):
    """Ground-truth symbol set via Python stdlib `ast.parse` (matching MemIR's scope rules)."""
    with open(py_path, "r", encoding="utf-8", errors="replace") as fh:
        tree = ast.parse(fh.read(), filename=py_path)

    found = set()

    def _walk(stmts, scope):
        for node in stmts:
            if isinstance(node, ast.ClassDef):
                key = ".".join(scope + [node.name]) if scope else node.name
                found.add(key)
                _walk(node.body, scope + [node.name])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                key = ".".join(scope + [node.name]) if scope else node.name
                found.add(key)
                _walk(node.body, scope + [node.name])
            elif isinstance(node, ast.If):
                _walk(node.body, scope)
                _walk(node.orelse, scope)
            elif isinstance(node, ast.Try):
                _walk(node.body, scope)
                for h in node.handlers:
                    _walk(h.body, scope)
                _walk(node.orelse, scope)
                _walk(node.finalbody, scope)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                _walk(node.body, scope)

    _walk(tree.body, [])
    return found


def _dump_rust_symbols(root_dir):
    cp = subprocess.run(
        [RUST_BIN, "dump-symbols", root_dir],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    if cp.returncode != 0:
        raise RuntimeError("memir-rust dump-symbols failed (%d): %s" % (cp.returncode, cp.stderr))
    return json.loads(cp.stdout)["files"]


class TestPythonAstDifferentialOracle(unittest.TestCase):
    def _require_rust(self):
        if not os.path.isfile(RUST_BIN):
            if REQUIRE_RUST:
                self.fail("MEMIR_REQUIRE_RUST=1 but missing binary: %s" % RUST_BIN)
            self.skipTest("memir-rust binary not built")

    def test_01_corpus_python_ast_100_percent_parity(self):
        self._require_rust()
        rust_files = _dump_rust_symbols(CORPUS_DIR)
        for rel in ("py_pkg/core.py", "py_pkg/consumer.py"):
            expected = _collect_py_ast_symbols(os.path.join(CORPUS_DIR, rel))
            actual = set(rust_files.get(rel, []))
            missing = expected - actual
            self.assertEqual(
                missing,
                set(),
                "Rust extractor missed Python AST symbols in %s: missing=%s actual=%s" % (rel, sorted(missing), sorted(actual)),
            )

    def test_02_repo_core_modules_ast_parity(self):
        self._require_rust()
        rust_files = _dump_rust_symbols(REPO_ROOT)
        for rel in ("memir/host_policy.py", "session_start.py", "install_antigravity.py"):
            full = os.path.join(REPO_ROOT, rel)
            expected = _collect_py_ast_symbols(full)
            actual = set(rust_files.get(rel, []))
            missing = expected - actual
            self.assertEqual(
                missing,
                set(),
                "Rust extractor missed Python AST symbols in %s: missing=%s" % (rel, sorted(missing)),
            )


if __name__ == "__main__":
    unittest.main()
