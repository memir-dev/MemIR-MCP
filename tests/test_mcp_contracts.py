#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Black-box JSON-RPC stdio contract suite for the native `memir-rust` binary & producer-generated configs.

Enforces:
  - Hard fail when `MEMIR_REQUIRE_RUST=1` and `memir-rust` binary is missing (never silent skipTest).
  - Full polyglot corpus contracts (Next.js App Router, Express CJS closures, Luau token-stream,
    Python control-flow/imports, Rust use/cycles, UTF-8 Vietnamese).
  - Security contracts (`--readonly` git jailbreak block, `CODEMODE_WORKSPACE_ROOT` traversal jail).
  - CLI positional dispatch (`--workspace-root <dir> map <dir>`).
  - Producer-generated Antigravity MCP config schema parity (`build_entry` -> `host_policy` -> `context_audit`).
  - Quoted Windows/POSIX space-path cross-workspace detection & zero-mutation `--doctor` probe.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from memir import host_policy  # noqa: E402
import context_audit  # noqa: E402
import context_guard  # noqa: E402
import install_antigravity  # noqa: E402
import session_start  # noqa: E402

CORPUS_DIR = os.path.join(REPO_ROOT, "tests", "corpus")
RUST_BIN = host_policy.target_rust_binary(REPO_ROOT)
REQUIRE_RUST = (os.environ.get("MEMIR_REQUIRE_RUST") or "").strip() == "1"


class _RustStdioClient:
    """Minimal synchronous JSON-RPC 2.0 stdio client for black-box `memir-rust` testing."""

    def __init__(self, extra_args=None, extra_env=None):
        cmd = [RUST_BIN, "--mcp"] + list(extra_args or [])
        env = os.environ.copy()
        env.setdefault("MEMIR_PYTHON", sys.executable)
        env.setdefault("MEMIR_WORKER_PATH", os.path.join(REPO_ROOT, "worker.py"))
        env.setdefault("MEMIR_THREADS", "2")
        if extra_env:
            env.update(extra_env)
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self._id = 0

    def rpc(self, method, params=None):
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read()
            raise RuntimeError("EOF from memir-rust (stderr=%s)" % err[:500])
        return json.loads(line)

    def cm_read(self, **kwargs):
        resp = self.rpc("tools/call", {"name": "cm_read", "arguments": kwargs})
        content = ((resp.get("result") or {}).get("content") or [{}])[0]
        return content.get("text", ""), bool((resp.get("result") or {}).get("isError"))

    def close(self):
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()


class TestRustMcpBlackBoxContracts(unittest.TestCase):
    def _require_rust_binary(self):
        if not os.path.isfile(RUST_BIN):
            if REQUIRE_RUST:
                self.fail(
                    "MEMIR_REQUIRE_RUST=1 but native binary missing: %s "
                    "(run `cargo build --release --manifest-path rust_memir/Cargo.toml`)" % RUST_BIN
                )
            self.skipTest("memir-rust binary not built")

    def test_01_polyglot_corpus_stdio_contracts(self):
        self._require_rust_binary()
        cli = _RustStdioClient()
        try:
            init = cli.rpc(
                "initialize",
                {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "contract", "version": "1.0"}},
            )
            self.assertIn("serverInfo", init.get("result", {}))
            tools = cli.rpc("tools/list")["result"]["tools"]
            tool_names = [t["name"] for t in tools]
            self.assertEqual(tool_names, ["cm_read", "py_exec", "py_reset"])

            # 1. Next.js App Router hop-2 precision (no route.ts GET collision)
            imp_txt, is_err = cli.cm_read(op="map", cwd=CORPUS_DIR, pattern="impact:createSseResponse")
            self.assertFalse(is_err)
            self.assertIn("stream/route.ts", imp_txt)
            self.assertIn("stream.test.ts", imp_txt)
            self.assertNotIn("health.test.ts", imp_txt)

            # 2. Express CJS nested closure callers
            cal_txt, _ = cli.cm_read(op="map", cwd=CORPUS_DIR, pattern="callers:sendCachedJson")
            self.assertIn("handleRequest", cal_txt)

            # 3. Roblox Luau token-stream (immune to --[=[, backticks, multiline if-expr)
            luau_out, _ = cli.cm_read(op="outline", cwd=CORPUS_DIR, paths=["luau/BuffService.luau"])
            self.assertIn("SetModifier", luau_out)
            self.assertIn("helperAfterMultilineIf", luau_out)
            self.assertNotIn("FakeCommentFunction", luau_out)

            luau_imp, _ = cli.cm_read(op="map", cwd=CORPUS_DIR, pattern="importers:BuffService")
            self.assertIn("SkillRunner.luau", luau_imp)

            # 4. Python control-flow defs + imports
            py_out, _ = cli.cm_read(op="outline", cwd=CORPUS_DIR, paths=["py_pkg/core.py"])
            for sym in ("branch_if", "branch_elif", "branch_else", "try_body", "except_body", "finally_body", "compute"):
                self.assertIn(sym, py_out)
            py_imp, _ = cli.cm_read(op="map", cwd=CORPUS_DIR, pattern="importers:core")
            self.assertIn("consumer.py", py_imp)

            # 5. Rust use_declaration importers + cycle detection
            rs_imp, _ = cli.cm_read(op="map", cwd=CORPUS_DIR, pattern="importers:beta")
            self.assertIn("alpha.rs", rs_imp)
            rs_cyc, _ = cli.cm_read(op="map", cwd=CORPUS_DIR, pattern="arch:cycles")
            self.assertIn("IMPORT CYCLES", rs_cyc)
            self.assertNotIn("0 detected", rs_cyc)

            # 6. UTF-8 Vietnamese search + inline cap
            vi_txt, _ = cli.cm_read(op="search", cwd=CORPUS_DIR, pattern="text:lỗi vặt")
            self.assertIn("unicode_notes.ts", vi_txt)
            self.assertLessEqual(len(vi_txt.encode("utf-8")), 9000)
        finally:
            cli.close()

    def test_02_readonly_git_jailbreak_and_workspace_jail_blocked(self):
        self._require_rust_binary()
        cli = _RustStdioClient(
            extra_args=["--readonly", "--workspace-root", CORPUS_DIR, "--guard", "off"]
        )
        try:
            tools = cli.rpc("tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], ["cm_read"])
            self.assertTrue(tools[0].get("annotations", {}).get("readOnlyHint"))

            for dangerous in (
                "git:branch -D main",
                "git:diff --output=clobber.txt",
                "git:show HEAD:.env",
                "git:show :0:.env",
                "git:log -p -n 1 -- :(top).env",
                "git:diff HEAD~1 -- :(icase).env",
                "git:log -c core.pager=evil",
            ):
                txt, _ = cli.cm_read(op="search", cwd=CORPUS_DIR, pattern=dangerous)
                self.assertIn("[blocked]", txt, "Dangerous git query escaped --readonly: %s -> %s" % (dangerous, txt))

            # Workspace root traversal escape must be blocked
            esc_txt, is_err = cli.cm_read(op="search", cwd="..", pattern="files:*.py")
            self.assertTrue(is_err or "[blocked]" in esc_txt, "Relative '..' escaped workspace jail: %s" % esc_txt)

            # Relative subdir inside workspace root must succeed
            ok_txt, ok_err = cli.cm_read(op="search", cwd="lib", pattern="files:*.ts")
            self.assertFalse(ok_err)
            self.assertIn("sse.ts", ok_txt)
        finally:
            cli.close()

    def test_03_cli_flag_positional_dispatch_works(self):
        self._require_rust_binary()
        cp = subprocess.run(
            [RUST_BIN, "--workspace-root", CORPUS_DIR, "map", CORPUS_DIR],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        self.assertEqual(cp.returncode, 0, "CLI dispatch failed with --workspace-root: %s" % cp.stderr)
        self.assertIn("@proj", cp.stdout)


class TestProducerGeneratedConfigAndHostPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="memir_contract_cfg_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_04_producer_generated_eager_vs_lazy_audit_classification(self):
        """Generate REAL Antigravity configs via `install_antigravity.build_entry` (never hand-mocked dicts)."""
        cfg_path = os.path.join(self.tmp, "mcp_config.json")
        # 1. Real Eager entry + 9 servers -> host_policy + context_audit MUST classify as `eager` + CRITICAL!
        eager_entry = install_antigravity.build_entry(effective_mode="eager", server_mode="split")
        servers = {"code-mode": eager_entry}
        for i in range(9):
            servers["srv_%d" % i] = {"command": "echo", "args": [str(i)]}
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump({"mcpServers": servers}, fh)

        st_eager = host_policy.read_codemode_mcp_state(config_override=cfg_path)
        self.assertEqual(st_eager["mode"], "eager")
        self.assertGreaterEqual(st_eager["server_count"], 9)

        old_env = os.environ.get("CODEMODE_MCP_CONFIG")
        try:
            os.environ["CODEMODE_MCP_CONFIG"] = cfg_path
            mode_a, count_a = context_audit._detect_live_codemode_loading()
            self.assertEqual(mode_a, "eager")
            self.assertGreaterEqual(count_a, 9)

            # Generate a real Antigravity compact transcript (producer-generated, zero hand-mocked session dicts)
            tp = os.path.join(self.tmp, "transcript.jsonl")
            events = [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": "2027-01-02T10:00:00Z",
                    "content": "inspect codebase",
                }
            ]
            for step_i in range(1, 25):
                tcs = [{"name": "read_file", "args": {"Path": "src/a_%d.ts" % step_i}}] if step_i <= 12 else []
                events.append(
                    {
                        "step_index": step_i,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2027-01-02T10:%02d:00Z" % step_i,
                        "model": "gemini-4-neon-high",
                        "input_tokens": 5000,
                        "cache_read_tokens": 100000,
                        "output_tokens": 150,
                        "tool_calls": tcs,
                    }
                )
            with open(tp, "w", encoding="utf-8") as fh:
                for ev in events:
                    fh.write(json.dumps(ev) + "\n")
            real_sess = context_audit.audit_transcript(tp, now_ts=1798886000.0)
            recs_eager = context_audit._build_recommendations(real_sess, None)
            self.assertTrue(
                any("[CRITICAL]" in r and "eager" in r.lower() for r in recs_eager),
                "Expected [CRITICAL] eager-eviction warning for real build_entry('eager'), got: %r" % (recs_eager,),
            )

            # 2. Real Lazy entry + 9 servers + 0 eviction errors -> MUST emit [WARN], NEVER [CRITICAL]!
            lazy_entry = install_antigravity.build_entry(effective_mode="lazy", server_mode="split")
            servers["code-mode"] = lazy_entry
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump({"mcpServers": servers}, fh)

            mode_b, _ = context_audit._detect_live_codemode_loading()
            self.assertEqual(mode_b, "lazy")
            recs_lazy = context_audit._build_recommendations(real_sess, None)
            self.assertFalse(
                any("[CRITICAL]" in r for r in recs_lazy),
                "False [CRITICAL] on real build_entry('lazy') with 0 eviction errors: %r" % (recs_lazy,),
            )
            self.assertTrue(
                any("[WARN]" in r and "lazy" in r.lower() for r in recs_lazy),
                "Expected [WARN] lazy bypass guidance, got: %r" % (recs_lazy,),
            )
        finally:
            if old_env is None:
                os.environ.pop("CODEMODE_MCP_CONFIG", None)
            else:
                os.environ["CODEMODE_MCP_CONFIG"] = old_env

    def test_05_quoted_space_path_cross_workspace_and_zero_mutation_doctor_probe(self):
        # 1. Quoted path containing spaces must resolve cleanly to project root
        spaced_repo = os.path.join(self.tmp, "My Projects", "Demo App")
        src_dir = os.path.join(spaced_repo, "src")
        os.makedirs(src_dir, exist_ok=True)
        os.makedirs(os.path.join(spaced_repo, ".git"), exist_ok=True)
        target_file = os.path.join(src_dir, "main.ts")
        with open(target_file, "w", encoding="utf-8") as fh:
            fh.write("export const ok = 1;\n")

        prompt = 'Please inspect "%s" and fix the bug.' % target_file
        detected = context_guard._detect_target_workspace_from_text(prompt)
        self.assertIsNotNone(detected, "Failed to extract quoted space-containing project path from: %s" % prompt)
        self.assertEqual(os.path.normcase(os.path.realpath(detected)), os.path.normcase(os.path.realpath(spaced_repo)))

        # 2. CODEMODE_DOCTOR_PROBE=1 must NEVER mutate .last_workspace or consume @pending_prompt
        fake_home = os.path.join(self.tmp, "fake_home")
        pdir = os.path.join(fake_home, ".gemini", "config", "plugins", "code-mode")
        os.makedirs(pdir, exist_ok=True)
        lw_file = os.path.join(pdir, ".last_workspace")
        with open(lw_file, "w", encoding="utf-8") as fh:
            fh.write("D:\\original_active_project\n")

        env = os.environ.copy()
        env["CODEMODE_DOCTOR_PROBE"] = "1"
        env["USERPROFILE"] = fake_home
        env["HOME"] = fake_home
        cp = subprocess.run(
            [sys.executable, "-u", os.path.join(REPO_ROOT, "session_start.py")],
            input=json.dumps({"workspaceDir": spaced_repo}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=10,
        )
        self.assertEqual(cp.returncode, 0)
        self.assertIn("[code-mode startup snapshot]", cp.stdout)
        with open(lw_file, "r", encoding="utf-8") as fh:
            after_lw = fh.read().strip()
        self.assertEqual(
            after_lw,
            "D:\\original_active_project",
            "Doctor probe mutated .last_workspace to: %s" % after_lw,
        )

    def test_06_codex_rust_install_preserves_env_and_lock_safe_bin(self):
        import install_agents

        codex_home = os.path.join(self.tmp, "codex_home")
        os.makedirs(codex_home, exist_ok=True)
        ok, logs = install_agents.install_agent(
            "codex",
            scope="user",
            write_mode=True,
            home_dir=codex_home,
            project_dir=self.tmp,
        )
        self.assertTrue(ok, logs)
        toml_path = os.path.join(codex_home, ".codex", "config.toml")
        with open(toml_path, "r", encoding="utf-8") as fh:
            txt = fh.read()
        if os.path.isfile(RUST_BIN):
            self.assertIn("[mcp_servers.code-mode.env]", txt)
            self.assertIn("MEMIR_WORKER_PATH", txt)
            self.assertIn(".memir-mcp", txt)
            self.assertTrue(os.path.isfile(os.path.join(codex_home, ".memir-mcp", "bin", host_policy.rust_binary_name())))

    def test_07_posix_temp_subdirs_allowed_and_quoted_posix_paths(self):
        from unittest import mock

        # Quoted POSIX paths under /tmp and /var/folders (Linux/macOS temp runners) must extract cleanly
        for sample in (
            'inspect "/tmp/memir_ci/My Projects/Demo App/src/main.ts"',
            'inspect "/var/folders/ab/cd/T/My Projects/Demo App/src/main.ts"',
            'inspect "/private/tmp/work dir/app.py"',
        ):
            cands = host_policy.extract_candidate_paths(sample)
            self.assertTrue(cands, "Expected candidate path extracted from: %s" % sample)
            self.assertIn(" ", cands[0])

        # Under POSIX rules, /tmp and /var roots are blocked exactly, while project subdirs under /tmp & /var/folders are allowed
        import posixpath

        with mock.patch.object(host_policy.os, "name", "posix"), \
             mock.patch.object(host_policy.os, "path", posixpath), \
             mock.patch.object(host_policy.os, "sep", "/"):
            self.assertTrue(host_policy.is_non_project_dir("/tmp", home="/home/runner"))
            self.assertTrue(host_policy.is_non_project_dir("/private/tmp", home="/Users/runner"))
            self.assertTrue(host_policy.is_non_project_dir("/etc/nginx", home="/home/runner"))
            self.assertTrue(host_policy.is_non_project_dir("/var/log/syslog", home="/home/runner"))
            self.assertFalse(host_policy.is_non_project_dir("/tmp/tmp_demo_repo", home="/home/runner"))
            self.assertFalse(host_policy.is_non_project_dir("/private/tmp/tmp_demo_repo", home="/Users/runner"))
            self.assertFalse(host_policy.is_non_project_dir("/var/folders/xx/yy/T/tmp_demo_repo", home="/Users/runner"))


if __name__ == "__main__":
    unittest.main()
