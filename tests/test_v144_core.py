#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression and unit tests for MemIR-MCP v1.4.4 core defects (D1-D5, D7) and invariants."""
from __future__ import annotations

import builtins
import gc
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cm_helpers  # noqa: E402
import memir  # noqa: E402
from memir import callgraph as memir_callgraph  # noqa: E402
import server  # noqa: E402


def _write(base: Path, rel: str, content: str) -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    return p


class TestV144CoreFixes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        memir.clear_parse_cache()
        server._CM_DEDUP_SESSIONS.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def test_d1_outline_and_extractor_walk_control_flow_blocks(self):
        _write(
            self.repo,
            "pkg/cond_defs.py",
            "import sys\n"
            "from typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n"
            "    class TypedOnlyPayload:\n"
            "        x: int\n\n"
            "    class RequestKwargs:\n"
            "        timeout: float\n\n"
            "if sys.platform == 'win32':\n"
            "    def win_only_helper(host):\n"
            "        return host\n"
            "else:\n"
            "    def posix_only_helper(host):\n"
            "        return host\n\n"
            "try:\n"
            "    class FastDriver:\n"
            "        def connect(self):\n"
            "            return True\n"
            "except ImportError:\n"
            "    class FallbackDriver:\n"
            "        def connect(self):\n"
            "            return False\n",
        )
        ol = cm_helpers.outline(["pkg/cond_defs.py"], root=str(self.repo))
        for expected in (
            "L5-6 class TypedOnlyPayload",
            "L8-9 class RequestKwargs",
            "L12-13 def win_only_helper(host)",
            "L15-16 def posix_only_helper(host)",
            "L19-21 class FastDriver",
            "L20-21   def connect(self)",
            "L23-25 class FallbackDriver",
        ):
            self.assertIn(expected, ol, ol)

        # MemIR extractor must also index symbols inside control-flow blocks
        doc, by_id = memir.extract_project(str(self.repo))
        locals_found = {s.local_key for s in by_id.values()}
        for expected_sym in (
            "TypedOnlyPayload",
            "RequestKwargs",
            "win_only_helper",
            "posix_only_helper",
            "FastDriver.connect",
            "FallbackDriver.connect",
        ):
            self.assertIn(expected_sym, locals_found, locals_found)

    def test_d2_slice_explicit_truncation_notice_and_byte_budget_cap(self):
        med_body = "\n".join(["    x_%03d = %d" % (i, i) for i in range(1, 138)])
        huge_body = "\n".join(["    y_%03d = %d" % (i, i) for i in range(1, 250)])
        wide_body = "\n".join(["    z_%03d = '%s'" % (i, "a" * 90) for i in range(1, 110)])
        _write(
            self.repo,
            "mod.py",
            "def medium_fn():\n"
            + med_body
            + "\n    return 'MEDIUM_END'\n\n"
            + "def huge_fn():\n"
            + huge_body
            + "\n    return 'HUGE_END'\n\n"
            + "def wide_fn():\n"
            + wide_body
            + "\n    return 'WIDE_END'\n",
        )

        # 1. Medium 139-line function (~3KB) fits in raised default without truncation
        sl_med = cm_helpers.slice_symbol("mod.py:medium_fn", root=str(self.repo))
        self.assertIn("MEDIUM_END", sl_med)
        self.assertNotIn("[truncated at L", sl_med)

        # Also via server.do_cm_read(op='slices') with default max_chars=8800
        res_med = server.do_cm_read({"op": "slices", "cwd": str(self.repo), "ranges": ["mod.py:medium_fn"]})
        self.assertFalse(res_med["isError"])
        self.assertIn("MEDIUM_END", res_med["content"][0]["text"])

        # 2. Explicit smaller max_lines truncates with explicit line + remaining count + range hint
        sl_cap = cm_helpers.slice_symbol("mod.py:medium_fn", root=str(self.repo), max_lines=50)
        self.assertNotIn("MEDIUM_END", sl_cap)
        self.assertRegex(
            sl_cap,
            r"\[truncated at L50; \d+ more lines — call with mod\.py:51-\d+ or max_lines=\d+\]",
        )

        # 3. Default cap on 251-line function truncates at 200 lines with explicit notice
        sl_huge = cm_helpers.slice_symbol("mod.py:huge_fn", root=str(self.repo))
        self.assertNotIn("HUGE_END", sl_huge)
        self.assertRegex(
            sl_huge,
            r"\[truncated at L\d+; \d+ more lines — call with mod\.py:\d+-\d+ or max_lines=\d+\]",
        )

        # 4. Byte-budget truncation emits explicit line-aware truncation note and stays <= max_chars
        sl_wide = cm_helpers.slice_symbol("mod.py:wide_fn", root=str(self.repo), max_chars=1800)
        self.assertLessEqual(len(sl_wide.encode("utf-8")), 1800)
        self.assertNotIn("WIDE_END", sl_wide)
        self.assertRegex(
            sl_wide,
            r"\[truncated at L\d+; \d+ more lines — call with mod\.py:\d+-\d+ or max_chars=24000\]",
        )

    def test_d3_nested_class_and_function_slicing_and_innermost_enclosing_caller(self):
        _write(
            self.repo,
            "pkg/descriptors.py",
            "def load_target(key):\n"
            "    return key\n\n"
            "def create_many_manager(superclass):\n"
            "    class ManyRelatedManager(superclass):\n"
            "        def _get_target_ids(self, objs):\n"
            "            return [load_target(o) for o in objs]\n"
            "    return ManyRelatedManager\n\n"
            "def with_appcontext(fn):\n"
            "    def decorator(*args):\n"
            "        return load_target(args)\n"
            "    return decorator\n",
        )
        # Direct nested class method slice
        sl = memir.slice_target(
            str(self.repo),
            "pkg/descriptors.py:create_many_manager.ManyRelatedManager._get_target_ids",
        )
        self.assertIn("def _get_target_ids(self, objs):", sl)
        self.assertIn("return [load_target(o) for o in objs]", sl)

        # Nested function slice
        sl_dec = memir.slice_target(str(self.repo), "pkg/descriptors.py:with_appcontext.decorator")
        self.assertIn("def decorator(*args):", sl_dec)

        # Callers must attribute sites to the INNERMOST enclosing symbols, not outer factories
        cal = memir.find_callers(str(self.repo), "load_target")
        self.assertIn("[descriptors:create_many_manager.ManyRelatedManager._get_target_ids]", cal)
        self.assertIn("[descriptors:with_appcontext.decorator]", cal)

    def test_d4_find_caller_sites_fills_budget_and_ranks_bare_above_attr(self):
        _write(
            self.repo,
            "src/mylib/api.py",
            "def request(method, url):\n"
            "    return session.request(method, url)\n\n"
            "def get(url): return request('get', url)\n"
            "def post(url): return request('post', url)\n"
            "def put(url): return request('put', url)\n"
            "def patch(url): return request('patch', url)\n"
            "def delete(url): return request('delete', url)\n"
            "def head(url): return request('head', url)\n"
            "def options(url): return request('options', url)\n",
        )
        _write(
            self.repo,
            "src/mylib/sessions.py",
            "class Session:\n"
            "    def request(self, method, url): return (method, url)\n"
            "    def get(self, url): return self.request('GET', url)\n"
            "    def post(self, url): return self.request('POST', url)\n"
            "    def put(self, url): return self.request('PUT', url)\n"
            "    def delete(self, url): return self.request('DELETE', url)\n",
        )
        _write(
            self.repo,
            "tests/test_api.py",
            "import mylib\n"
            "def test_mod_call():\n"
            "    mylib.request('GET', '/a')\n"
            "    mylib.request('GET', '/b')\n"
            "def test_sess_call(s):\n"
            "    s.request('GET', '/c')\n",
        )

        cal = memir.find_callers(str(self.repo), "request", max_chars=7800)
        # All 7 bare callers in api.py must appear (no 3/file cutoff!)
        for fn in ("get", "post", "put", "patch", "delete", "head", "options"):
            self.assertIn("[api:%s]" % fn, cal, cal)
        self.assertNotIn("more sites in file", cal)

        # Bare calls must rank strictly ahead of attribute calls; attribute calls must be labeled
        lines = [ln for ln in cal.splitlines() if ln.startswith("  ")]
        bare_indices = [i for i, ln in enumerate(lines) if "(attr:" not in ln]
        attr_indices = [i for i, ln in enumerate(lines) if "(attr:" in ln]
        self.assertEqual(len(bare_indices), 7, lines)
        self.assertTrue(attr_indices, lines)
        self.assertLess(max(bare_indices), min(attr_indices), lines)

        # Module-qualified mylib.request must rank ahead of self.request / s.request and collapse repeat in sym
        mylib_idx = next(i for i, ln in enumerate(lines) if "(attr: mylib.request)" in ln)
        self_idx = next(i for i, ln in enumerate(lines) if "(attr: self.request)" in ln)
        self.assertLess(mylib_idx, self_idx, lines)
        self.assertIn("(+1)", lines[mylib_idx])

    def test_d5_warm_callers_reads_only_matching_files_no_tokenize(self):
        _write(self.repo, "pkg/target.py", "def unique_target_op(x):\n    return x + 1\n")
        _write(
            self.repo,
            "pkg/caller.py",
            "from pkg.target import unique_target_op\n"
            "def invoke_it(v):\n"
            "    return unique_target_op(v)\n",
        )
        for i in range(28):
            _write(self.repo, "pkg/unrelated_%02d.py" % i, "def fn_%02d(x):\n    return x * %d\n" % (i, i + 1))

        # Cold extract populates RAM project cache + AST call_sites
        memir.extract_project(str(self.repo))

        real_open = builtins.open
        opened = []

        def counting_open(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=counting_open), mock.patch.object(
            memir_callgraph,
            "_find_python_call_lines",
            side_effect=AssertionError("Warm callers should use AST call_sites, not tokenize!"),
        ):
            cal = memir.find_callers(str(self.repo), "unique_target_op")

        self.assertIn("pkg/caller.py:3 [caller:invoke_it]", cal)
        # Only pkg/caller.py should be opened (0 reads of the 28 unrelated files!)
        self.assertEqual(len(opened), 1, opened)
        self.assertTrue(opened[0].replace("\\", "/").endswith("pkg/caller.py"), opened)

    def test_d7_apply_edits_no_resource_warning(self):
        _write(self.repo, "sample.py", "VALUE = 1\n")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            r1 = cm_helpers.apply_edits(
                [{"path": "sample.py", "old": "VALUE = 1", "new": "VALUE = 2"}],
                cwd=str(self.repo),
            )
            r2 = cm_helpers.apply_edits(
                [{"path": "sample.py", "create": "VALUE = 3\n", "overwrite": True}],
                cwd=str(self.repo),
            )
            gc.collect()
        self.assertTrue(r1.ok, str(r1))
        self.assertTrue(r2.ok, str(r2))
        res_warns = [w for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(res_warns, [], [str(w.message) for w in res_warns])

    def test_super_impact_and_empty_init_and_tier2_map_prefix(self):
        _write(self.repo, "pkg/__init__.py", "")  # 0-byte package marker
        _write(
            self.repo,
            "pkg/base.py",
            "class BaseEngine:\n"
            "    def _helper(self): return 1\n"
            "    def run(self): return self._helper()\n",
        )
        _write(
            self.repo,
            "pkg/sub.py",
            "from pkg.base import BaseEngine\n"
            "class SubEngine(BaseEngine):\n"
            "    def run(self): return super().run()\n",
        )
        _write(
            self.repo,
            "tests/test_base.py",
            "from pkg.base import BaseEngine\n"
            "def test_helper_call(e):\n"
            "    return e._helper()\n",
        )
        _write(self.repo, "examples/tests/noise.py", "def noise_fn(): return 0\n")

        # super().run() bridges 2-hop impact from BaseEngine._helper -> BaseEngine.run -> SubEngine.run
        imp = memir.find_impact(str(self.repo), "BaseEngine._helper")
        self.assertIn("pkg/sub.py", imp, imp)
        self.assertIn("tests/test_base.py", imp, imp)

        # 0-byte __init__.py included in map
        mp_pkg = memir.repo_map(str(self.repo), paths=["pkg"])
        self.assertIn("pkg/__init__.py", mp_pkg, mp_pkg)

        # paths=['tests'] matches tests/ directory prefix, NOT examples/tests/
        mp_tests = memir.repo_map(str(self.repo), paths=["tests"])
        self.assertIn("tests/test_base.py", mp_tests, mp_tests)
        self.assertNotIn("examples/tests/noise.py", mp_tests, mp_tests)

    def test_r2a_extract_js_ts_indented_paren_in_class_no_crash(self):
        _write(
            self.repo,
            "src/engine.ts",
            "export class Engine<\n"
            "  E extends Record<string, unknown> = {},\n"
            "  S extends string = '/',\n"
            "> {\n"
            "  /**\n"
            "   * Example with unbalanced brace and fake route in JSDoc:\n"
            "   * app.get('/fake-doc-route', () => {\n"
            "   */\n"
            "  run(x: unknown) {\n"
            "    (x as { ping(): void }).ping()\n"
            "    (\n"
            "      1 + 2\n"
            "    )\n"
            "    return true\n"
            "  }\n\n"
            "  route<\n"
            "    SubPath extends string,\n"
            "  >(\n"
            "    path: SubPath\n"
            "  ): void {\n"
            "    return\n"
            "  }\n\n"
            "  fetch: (\n"
            "    req: string,\n"
            "    env?: Record<string, string> | {}\n"
            "  ) => string = (req) => {\n"
            "    return req\n"
            "  }\n"
            "}\n",
        )
        doc, by_id = memir.extract_project(str(self.repo))
        self.assertEqual(len(doc.files), 1)
        irf = doc.files[0]
        # Must not crash on indented `(x as ...)` or `(\n 1 + 2 \n)` and must capture full class + methods
        self.assertEqual(irf.class_spans.get("Engine"), (1, 31))
        locals_found = {s.local_key for s in irf.symbols}
        for expected in ("Engine.run", "Engine.route", "Engine.fetch"):
            self.assertIn(expected, locals_found, locals_found)
        # JSDoc example must not produce a phantom route
        self.assertEqual(irf.routes, [])

    def test_r2b_outline_js_ts_generics_multiline_arrows_typed_exports(self):
        _write(
            self.repo,
            "src/modern.ts",
            "export type Decoder = (str: string) => string\n"
            "export type CoreOptions<E extends Record<string, unknown> = {}> = {\n"
            "  /**\n"
            "   * JSDoc with unbalanced brace: new Core({\n"
            "   */\n"
            "  strict?: boolean\n"
            "} & (\n"
            "  | { mode: 'a' }\n"
            "  | { mode: 'b' }\n"
            ")\n\n"
            "export const TEXT_PLAIN: string = 'text/plain'\n\n"
            "export function compose<E extends Record<string, unknown>>(x: E): E {\n"
            "  return x\n"
            "}\n\n"
            "export const tryDecodeURI = (s: string): string => decodeURI(s)\n\n"
            "export const mergePath: (...parts: string[]) => string = (\n"
            "  a: string,\n"
            "  b: string\n"
            "): string => {\n"
            "  return `${a}${\n"
            "    b === '/' ? '' : `${b}`\n"
            "  }`\n"
            "}\n\n"
            "export const hc = <T extends CoreOptions<Record<string, string>>>(\n"
            "  baseUrl: string\n"
            ") =>\n"
            "  makeProxy(() => {\n"
            "    return baseUrl\n"
            "  })\n\n"
            "class Core<\n"
            "  S extends Record<string, unknown> = {},\n"
            "> {\n"
            "  get req(): string {\n"
            "    return 'ok'\n"
            "  }\n\n"
            "  param<K extends string>(\n"
            "    key: K\n"
            "  ): string\n"
            "  param(key?: string): string {\n"
            "    return key || ''\n"
            "  }\n\n"
            "  #clone(): Core<S> {\n"
            "    return this\n"
            "  }\n\n"
            "  fetch: (\n"
            "    req: string\n"
            "  ) => string = (req) => {\n"
            "    return req\n"
            "  }\n"
            "}\n\n"
            "export { Core as CoreBase }\n",
        )
        ol = cm_helpers.outline(["src/modern.ts"], root=str(self.repo))
        for expected in (
            "L1 type Decoder",
            "L2-10 type CoreOptions",
            "L12 const TEXT_PLAIN",
            "L14-16 fn compose",
            "L18 fn tryDecodeURI",
            "L20-27 fn mergePath",
            "L29-34 fn hc",
            "L36-59 class Core",
            "L39-41   get req",
            "L46-48   fn param",
            "L50-52   fn #clone",
            "L54-58   fn fetch",
            "L61 export CoreBase",
        ):
            self.assertIn(expected, ol, ol)
        # Overload parameter `key: K` on L44 must NOT appear as a phantom symbol
        self.assertNotIn("fn key", ol, ol)

        # Slice accuracy on class, exported alias, template-literal arrow, and 1-line expression arrow
        sl_core = cm_helpers.slice_symbol("src/modern.ts:Core", root=str(self.repo))
        self.assertIn("# src/modern.ts L36-59", sl_core)
        sl_alias = cm_helpers.slice_symbol("src/modern.ts:CoreBase", root=str(self.repo))
        self.assertIn("# src/modern.ts L36-59", sl_alias)
        sl_merge = cm_helpers.slice_symbol("src/modern.ts:mergePath", root=str(self.repo))
        self.assertIn("# src/modern.ts L20-27", sl_merge)
        sl_uri = cm_helpers.slice_symbol("src/modern.ts:tryDecodeURI", root=str(self.repo))
        self.assertIn("# src/modern.ts L18-18", sl_uri)
        sl_hc = cm_helpers.slice_symbol("src/modern.ts:hc", root=str(self.repo))
        self.assertIn("# src/modern.ts L29-34", sl_hc)

    def test_r2c_impact_overrides_reexports_module_calls_and_fixture_tests(self):
        # 1. Inheritance hierarchy + template method + unrelated same-name class in another module
        _write(self.repo, "pkg/__init__.py", "from .sub import compute_widget\n")
        _write(self.repo, "pkg/sub/__init__.py", "from .worker import compute_widget\n")
        _write(
            self.repo,
            "pkg/sub/worker.py",
            "def compute_widget(x):\n"
            "    return x * 2\n",
        )
        _write(
            self.repo,
            "pkg/api.py",
            "def get(url):\n"
            "    return url\n",
        )
        _write(
            self.repo,
            "pkg/client.py",
            "from pkg.api import get\n"
            "import pkg\n"
            "def fetch_widget(url):\n"
            "    u = get(url)\n"
            "    return pkg.compute_widget(len(u))\n",
        )
        _write(
            self.repo,
            "pkg/bootstrap.py",
            "from pkg import compute_widget\n"
            "BOOT_VAL = compute_widget(7)\n",
        )
        _write(
            self.repo,
            "pkg/base_handler.py",
            "class BaseHandler:\n"
            "    def process_step(self, v):\n"
            "        return v\n"
            "    def dispatch(self, v):\n"
            "        return self.process_step(v)\n",
        )
        _write(
            self.repo,
            "pkg/sub_handler.py",
            "from pkg.base_handler import BaseHandler\n"
            "class SubHandler(BaseHandler):\n"
            "    def process_step(self, v):\n"
            "        return super().process_step(v) + 1\n",
        )
        _write(
            self.repo,
            "other/unrelated_handler.py",
            "class SubHandler:\n"
            "    def process_step(self, v):\n"
            "        return v\n"
            "    def unrelated_caller(self, v):\n"
            "        return self.process_step(v)\n",
        )
        _write(
            self.repo,
            "tests/test_fixture_widget.py",
            "def test_via_fixture(app_client):\n"
            "    assert app_client.compute_widget(3) == 6\n",
        )

        # (a) 2-hop barrel re-export + module-level caller + pytest-fixture test
        imp_w = memir.find_impact(str(self.repo), "compute_widget")
        self.assertIn("pkg/client.py", imp_w, imp_w)
        self.assertIn("pkg/bootstrap.py (<module>)", imp_w, imp_w)
        self.assertIn("tests/test_fixture_widget.py", imp_w, imp_w)

        # (b) Builtin-name project symbol imported explicitly (`from pkg.api import get`)
        imp_get = memir.find_impact(str(self.repo), "pkg/api.py:get")
        self.assertIn("pkg/client.py", imp_get, imp_get)

        # (c) Subclass override + ancestor template-method caller + no cross-file same-name class collision
        imp_base = memir.find_impact(str(self.repo), "pkg/base_handler.py:BaseHandler.process_step")
        self.assertIn("SUBCLASS OVERRIDES", imp_base, imp_base)
        self.assertIn("sub_handler:SubHandler.process_step", imp_base, imp_base)
        self.assertNotIn("unrelated_handler", imp_base, imp_base)

        imp_sub = memir.find_impact(str(self.repo), "pkg/sub_handler.py:SubHandler.process_step")
        self.assertIn("base_handler:BaseHandler.dispatch", imp_sub, imp_sub)
        self.assertNotIn("unrelated_handler", imp_sub, imp_sub)

    def test_hard_invariants_helpers_and_tools_list_bytes(self):
        self.assertEqual(len(cm_helpers.get_helpers()), 27)
        expected_sizes = {"split": 2866, "readonly": 1238}
        for mode, want_bytes in expected_sizes.items():
            with subprocess.Popen(
                [sys.executable, "-u", str(ROOT / "server.py"), "--" + mode],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            ) as proc:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n")
                proc.stdin.flush()
                resp = json.loads(proc.stdout.readline())
                raw_tools = json.dumps(resp["result"]["tools"], separators=(",", ":"), ensure_ascii=False)
                self.assertEqual(len(raw_tools.encode("utf-8")), want_bytes, mode)
                proc.stdin.close()
                proc.wait(timeout=5)


    def test_11_ts_multiline_jsdoc_overload_dedup(self):
        """Auditor #1: multi-line and JSDoc-separated top-level TS overloads deduplicate."""
        ts_src = (
            "export function parse(\n"
            "  input: string,\n"
            "  strict: boolean,\n"
            "): number;\n"
            "\n"
            "/**\n"
            " * Implementation docblock\n"
            " */\n"
            "export function parse(input: string | number, strict = false): number {\n"
            "  return Number(input);\n"
            "}\n"
        )
        p = self.repo / "overloads.ts"
        p.write_text(ts_src, encoding="utf-8")
        out = cm_helpers.outline([str(p)])
        self.assertEqual(out.count("fn parse"), 1, out)
        self.assertIn("L9-11", out, out)

    def test_12_disk_cache_call_sites_roundtrip_and_legacy_fallback(self):
        """Auditor #2: disk cache persists call_sites and falls back when 'cl' is absent."""
        import json as _json
        from memir import cache as _mcache

        pkg = self.repo / "cachepkg"
        pkg.mkdir()
        (pkg / "mod_a.py").write_text("def target_fn(x):\n    return x + 1\n", encoding="utf-8")
        (pkg / "mod_b.py").write_text(
            "from cachepkg.mod_a import target_fn\n\ndef caller_fn():\n    return target_fn(42)\n",
            encoding="utf-8",
        )
        memir.clear_parse_cache()
        doc, _ = memir.extract_project(str(self.repo))
        st_entries = {}
        for f in doc.files:
            ap = os.path.join(str(self.repo), f.rel_path)
            st = os.stat(ap)
            st_entries[f.rel_path] = (st.st_mtime_ns, st.st_size, f)
        self.assertTrue(_mcache.save_disk_index(str(self.repo), st_entries))
        self.assertTrue(os.path.isfile(_mcache.index_path(str(self.repo))))

        loaded = _mcache.load_disk_index(str(self.repo))
        f_b = loaded["cachepkg/mod_b.py"][2]
        self.assertIsNotNone(f_b.call_sites)
        self.assertIn("target_fn", f_b.call_sites)

        # Simulate legacy v2 index without 'cl' key -> call_sites=None fallback must still work
        idx_path = _mcache.index_path(str(self.repo))
        with open(idx_path, "r", encoding="utf-8") as fh:
            raw = _json.load(fh)
        for entry in raw.get("files", {}).values():
            entry.pop("cl", None)
        with open(idx_path, "w", encoding="utf-8") as fh:
            _json.dump(raw, fh)
        legacy_loaded = _mcache.load_disk_index(str(self.repo))
        f_b_leg = legacy_loaded["cachepkg/mod_b.py"][2]
        self.assertIsNone(f_b_leg.call_sites)

        memir.clear_parse_cache()
        sites = memir.find_callers(str(self.repo), "target_fn")
        self.assertIn("cachepkg/mod_b.py", sites, sites)

if __name__ == "__main__":
    unittest.main(verbosity=2)
