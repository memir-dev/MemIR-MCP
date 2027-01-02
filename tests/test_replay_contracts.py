#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Code-enforced Replay, Parity & Perf Canary Guardrails for MemIR-MCP v1.5.0-rust.

Locks in all 5 production incident post-mortem invariants (P0-P2):
  Canary 1: Heavy-host eager-eviction hard gate, sticky prefs auto-heal, opt-in audit-app, hard-fail --doctor
  Canary 2: Real-transcript subagent isolation (brain/*/scratch & inherited repo), @pending_prompt preservation,
            Turn-0 PreInvocation main-chat fallback, and conditional checkpoint.ir Stop sync
  Canary 3: Slash-command exemption (/compact, /clear, /plan vs Unix /Users/...), unified state dir,
            Gemini default 0-token soft-warn + auto handoff, Claude 1h hard-block + 300s bypass
  Canary 4: Rust memir-rust.exe JSON-RPC parity (.last_workspace fallback, SHA-1 dedup + 2nd-hit auto-heal,
            .git/config + id_rsa blocklist, .env.example allowlist, CODEMODE_WORKSPACE_ROOT jail)
  Canary 5: Dirty repo (130 files + 20x2MB testcases) cold diff/search perf gate + 0 false negatives
"""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import context_audit  # noqa: E402
import context_guard  # noqa: E402
import install_antigravity  # noqa: E402
import session_start  # noqa: E402

RUST_BIN = os.path.join(
    BASE,
    "rust_memir",
    "target",
    "release",
    "memir-rust.exe" if os.name == "nt" else "memir-rust",
)


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path, entries):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for ent in entries:
            fh.write(json.dumps(ent, ensure_ascii=False) + "\n")


def _rpc_session(cmd, env=None):
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    seq = [0]

    def call(method, params=None):
        seq[0] += 1
        msg = {"jsonrpc": "2.0", "id": seq[0], "method": method}
        if params is not None:
            msg["params"] = params
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("MCP process exited: " + proc.stderr.read())
        return json.loads(line)

    return proc, call


class TestReplayContractsV15(unittest.TestCase):
    ENV_KEYS = (
        "CODEMODE_GUARD_STATE_DIR",
        "CODEMODE_HANDOFF_DIR",
        "CODEMODE_COMPACT_EPOCH_FILE",
        "CODEMODE_MODE",
        "CODEMODE_READONLY",
        "CODEMODE_COLD_BREAKER_TOKENS",
        "CODEMODE_CACHE_TTL_SECONDS",
        "CODEMODE_HARD_COLD_BREAKER",
        "CODEMODE_TTL_TOAST",
        "CODEMODE_DISABLE_DEDUP",
        "CODEMODE_WORKSPACE_ROOT",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cm_canary_v15_")
        self.tmp = self._tmp.name
        self.state_dir = os.path.join(self.tmp, "guard_state")
        self.handoff_dir = os.path.join(self.tmp, "handoffs")
        self.epoch_file = os.path.join(self.tmp, ".compact_epoch")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "src"), exist_ok=True)
        with open(os.path.join(self.repo, "pyproject.toml"), "w", encoding="utf-8") as fh:
            fh.write("[project]\nname = 'canary-v15'\n")
        with open(os.path.join(self.repo, "src", "app.py"), "w", encoding="utf-8") as fh:
            fh.write("def main():\n    return 'ok'\n")

        self._saved_env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        for k in self.ENV_KEYS:
            os.environ.pop(k, None)
        os.environ["CODEMODE_GUARD_STATE_DIR"] = self.state_dir
        os.environ["CODEMODE_HANDOFF_DIR"] = self.handoff_dir
        os.environ["CODEMODE_COMPACT_EPOCH_FILE"] = self.epoch_file
        os.environ["CODEMODE_TTL_TOAST"] = "0"
        self._plugin_dir_patch = mock.patch.object(
            context_guard, "_plugin_dir", return_value=os.path.join(self.tmp, "iso_plugin")
        )
        self._plugin_dir_patch.start()

    def tearDown(self):
        self._plugin_dir_patch.stop()
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_01_heavy_host_eager_eviction_hard_gate_and_optin_audit_app(self):
        fake_home = os.path.join(self.tmp, "heavy_home")
        cfg_dir = os.path.join(fake_home, ".gemini", "config")
        pdir = os.path.join(cfg_dir, "plugins", "code-mode")
        os.makedirs(pdir, exist_ok=True)
        # Pre-seed 12 MCP servers + sticky eager prefs + stale plugin mcp_config.json
        mcp_path = os.path.join(cfg_dir, "mcp_config.json")
        servers = {"srv_%02d" % i: {"command": "echo", "args": ["hi"]} for i in range(12)}
        servers["code-mode"] = {
            "command": sys.executable,
            "args": ["-u", os.path.join(BASE, "server.py")],
            "tools": {"cm_read": {"eager": True}, "py_exec": {"eager": True}},
        }
        with open(mcp_path, "w", encoding="utf-8") as fh:
            json.dump({"mcpServers": servers}, fh)
        with open(os.path.join(pdir, ".codemode_prefs.json"), "w", encoding="utf-8") as fh:
            json.dump({"toolLoading": "eager", "resolvedMode": "eager", "serverMode": "split"}, fh)
        with open(os.path.join(pdir, "mcp_config.json"), "w", encoding="utf-8") as fh:
            json.dump({"mcpServers": {"audit": {"command": "python"}}}, fh)

        env = os.environ.copy()
        env["HOME"] = fake_home
        env["USERPROFILE"] = fake_home
        inst = os.path.join(BASE, "install_antigravity.py")

        # 1) --write --eager on 12+ MCP host MUST hard-fail (exit 2)
        p_eager = subprocess.run([sys.executable, "-u", inst, "--write", "--eager"], env=env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_eager.returncode, 2, p_eager.stdout + p_eager.stderr)
        self.assertIn("Refusing --eager", p_eager.stderr)

        # 2) --doctor on existing eager config MUST fail (exit 1, ISSUES FOUND)
        p_doc_bad = subprocess.run([sys.executable, "-u", inst, "--doctor"], env=env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_doc_bad.returncode, 1, p_doc_bad.stdout + p_doc_bad.stderr)
        self.assertIn("ISSUES FOUND", p_doc_bad.stdout)
        self.assertIn("Eager tool-loading eviction risk", p_doc_bad.stdout)

        # 3) Plain --write MUST auto-heal sticky eager -> lazy and unlink opt-in audit mcp_config.json
        p_heal = subprocess.run([sys.executable, "-u", inst, "--write"], env=env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_heal.returncode, 0, p_heal.stdout + p_heal.stderr)
        self.assertIn("auto-healed sticky eager", p_heal.stdout)
        self.assertFalse(os.path.isfile(os.path.join(pdir, "mcp_config.json")))
        with open(mcp_path, "r", encoding="utf-8") as fh:
            new_cfg = json.load(fh)
        self.assertNotIn("tools", new_cfg["mcpServers"]["code-mode"])

        # 4) --doctor now passes HEALTHY with opt-in off
        p_doc_ok = subprocess.run([sys.executable, "-u", inst, "--doctor"], env=env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_doc_ok.returncode, 0, p_doc_ok.stdout + p_doc_ok.stderr)
        self.assertIn("Doctor result: HEALTHY", p_doc_ok.stdout)
        self.assertIn("audit-app MCP=opt-in off", p_doc_ok.stdout)

    def test_02_real_transcript_subagent_isolation_and_turn0_fallback(self):
        now = 1767200000.0
        # Seed main session handoff with @pending_prompt
        main_tp_old = os.path.join(self.tmp, "old_main.jsonl")
        _write_jsonl(
            main_tp_old,
            [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(now - 600), "content": "Refactor billing"},
                {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": _iso(now - 500), "input_tokens": 5000, "cache_read_tokens": 195000, "output_tokens": 300, "content": "Finished billing migration."},
            ],
        )
        parsed_old = context_guard.read_transcript_tail(main_tp_old)
        context_guard.write_session_handoff(
            parsed_old, self.repo, eff=200000, now_ts=now - 300, pending_prompt="Run final smoke tests", session_id="oldmain1"
        )

        # Replay real Antigravity subagent on inherited real workspace (step 0: SessionStart, step 2: SYSTEM [Message] sender=...)
        sub_tp = os.path.join(self.tmp, "subagent_real.jsonl")
        _write_jsonl(
            sub_tp,
            [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "created_at": _iso(now - 20), "content": "SessionStart"},
                {"step_index": 2, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "created_at": _iso(now - 19), "content": "[Message] timestamp=2026-12-31T04:21:55Z sender=00000000-0000-0000-0000-000000000001 content=Review repo"},
            ],
        )
        # 1) SessionStart for subagent on REAL repo MUST return {} and NOT steal @pending_prompt
        p_ss_sub = subprocess.run(
            [sys.executable, "-u", os.path.join(BASE, "session_start.py")],
            input=json.dumps({"hookEventName": "SessionStart", "workspaceDir": self.repo, "transcriptPath": sub_tp}),
            capture_output=True,
            text=True,
            env=os.environ.copy(),
            timeout=10,
        )
        self.assertEqual(p_ss_sub.returncode, 0)
        self.assertEqual(p_ss_sub.stdout.strip(), "{}")

        # 2) PreInvocation Turn-0 for subagent MUST return {} and lock is_subagent=True
        r_pre_sub = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "workspacePaths": [self.repo], "transcriptPath": sub_tp},
            now_ts=now - 18,
        )
        self.assertEqual(r_pre_sub, {})

        # 3) Even after subagent finishes with model steps + Stop, it MUST NOT clobber main handoff or steal @pending_prompt
        _write_jsonl(
            sub_tp,
            [
                {"step_index": 0, "source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "created_at": _iso(now - 20), "content": "SessionStart"},
                {"step_index": 2, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "created_at": _iso(now - 19), "content": "[Message] timestamp=2026-12-31T04:21:55Z sender=00000000-0000-0000-0000-000000000001 content=Review repo"},
                {"step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": _iso(now - 10), "input_tokens": 2000, "cache_read_tokens": 110000, "output_tokens": 400, "content": "Subagent review done."},
            ],
        )
        context_guard.handle_stop({"workspacePaths": [self.repo], "transcriptPath": sub_tp}, now_ts=now - 5)
        ho_after_sub = context_guard.load_recent_handoff(self.repo, now_ts=now, consume_pending=False)
        self.assertIn("Run final smoke tests", ho_after_sub)
        self.assertIn("Finished billing migration", ho_after_sub)
        self.assertNotIn("Subagent review done", ho_after_sub)

        # 4) Main Chat opens WITHOUT transcriptPath at SessionStart (DEFERRED -> {}), then PreInvocation Turn-0 injects 1-shot snapshot + @pending_prompt!
        p_ss_def = subprocess.run(
            [sys.executable, "-u", os.path.join(BASE, "session_start.py")],
            input=json.dumps({"hookEventName": "SessionStart", "workspaceDir": self.repo}),
            capture_output=True,
            text=True,
            env=os.environ.copy(),
            timeout=10,
        )
        self.assertEqual(p_ss_def.stdout.strip(), "{}")

        main_tp_new = os.path.join(self.tmp, "new_main.jsonl")
        _write_jsonl(
            main_tp_new,
            [{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(now), "content": "."}],
        )
        r_pre_main = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "workspacePaths": [self.repo], "transcriptPath": main_tp_new},
            now_ts=now + 1,
        )
        inj = ((r_pre_main.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("systemMessage", "")
        self.assertIn("[code-mode startup snapshot]", inj)
        self.assertIn("Run final smoke tests", inj)

        # 5) Conditional checkpoint.ir Stop sync: clean repo stays clean, existing .memir/checkpoint.ir gets refreshed on native edit_file
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".memir")))
        os.makedirs(os.path.join(self.repo, ".memir"), exist_ok=True)
        ckpt_p = os.path.join(self.repo, ".memir", "checkpoint.ir")
        with open(ckpt_p, "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=%s\n@edited\nsrc/old.py\n@verify ok exit=0 cmd=pytest\n" % _iso(now - 600))
        _write_jsonl(
            main_tp_new,
            [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(now), "content": "Edit app"},
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(now + 2),
                    "input_tokens": 3000,
                    "cache_read_tokens": 50000,
                    "output_tokens": 100,
                    "tool_calls": [{"name": "edit_file", "args": {"Path": os.path.join(self.repo, "src", "app.py")}}],
                    "content": "Updated app.py",
                },
            ],
        )
        context_guard.handle_stop({"workspacePaths": [self.repo], "transcriptPath": main_tp_new}, now_ts=now + 5)
        with open(ckpt_p, "r", encoding="utf-8") as fh:
            ckpt_after = fh.read()
        self.assertIn("src/app.py", ckpt_after)
        self.assertIn("@verify ok exit=0 cmd=pytest", ckpt_after)

    def test_03_breaker_slash_exempt_unified_state_and_gemini_soft_warn(self):
        t0 = 1767210000.0
        # Verify slash command vs Unix file path distinction
        self.assertTrue(context_guard._is_exempt_slash_command("/compact"))
        self.assertTrue(context_guard._is_exempt_slash_command("  /clear  "))
        self.assertTrue(context_guard._is_exempt_slash_command("/plan build v2"))
        self.assertTrue(context_guard._is_exempt_slash_command("/codemode-audit"))
        self.assertFalse(context_guard._is_exempt_slash_command("/Users/dev/app.py is broken"))
        self.assertFalse(context_guard._is_exempt_slash_command("/etc/hosts check"))

        # Gemini 48m idle at 240K -> NEVER terminates; returns 0-token soft-warn + auto handoff
        tp_gem = os.path.join(self.tmp, "gemini_48m.jsonl")
        _write_jsonl(
            tp_gem,
            [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(t0 - 10), "content": "Work"},
                {"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": _iso(t0), "model": "gemini-4-neon-high", "input_tokens": 4000, "cache_read_tokens": 236000, "output_tokens": 200, "content": "Done step 5."},
            ],
        )
        r_gem = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "lastUserInput": "continue", "transcriptPath": tp_gem, "workspacePaths": [self.repo]},
            now_ts=t0 + 48 * 60,
        )
        self.assertNotEqual(r_gem.get("terminationBehavior"), "terminate")
        self.assertEqual(r_gem["injectSteps"][0]["systemMessage"]["systemMessage"], "")
        self.assertIn("Idle Cache Risk", r_gem["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

        # Claude 65m idle: /compact and /clear NEVER block; real prompt blocks once then bypasses within 300s EVEN WHEN artifactDirectoryPath toggles!
        tp_cl = os.path.join(self.tmp, "claude_65m.jsonl")
        _write_jsonl(
            tp_cl,
            [
                {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(t0 - 10), "content": "Work"},
                {"step_index": 5, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": _iso(t0), "model": "claude-sonnet-5-5", "input_tokens": 4000, "cache_read_tokens": 236000, "output_tokens": 200, "content": "Ready."},
            ],
        )
        for cmd in ("/compact", "/clear", "/plan next"):
            r_cmd = context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "invocationNum": 0, "lastUserInput": cmd, "transcriptPath": tp_cl, "workspacePaths": [self.repo], "artifactDirectoryPath": os.path.join(self.tmp, "art_a")},
                now_ts=t0 + 3900,
            )
            self.assertNotEqual(r_cmd.get("terminationBehavior"), "terminate", cmd)

        # Unified state dir check: _resolve_state_dir ignores artifactDirectoryPath
        os.environ.pop("CODEMODE_GUARD_STATE_DIR", None)
        d1 = context_guard._resolve_state_dir({"artifactDirectoryPath": os.path.join(self.tmp, "art_1")})
        d2 = context_guard._resolve_state_dir({})
        self.assertEqual(d1, d2)
        os.environ["CODEMODE_GUARD_STATE_DIR"] = self.state_dir

        # First real prompt blocks, 2nd submit 200s later (within 300s window) with different artifactDirectoryPath bypasses cleanly
        r_blk = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "lastUserInput": "fix bug now", "transcriptPath": tp_cl, "workspacePaths": [self.repo], "artifactDirectoryPath": os.path.join(self.tmp, "art_1")},
            now_ts=t0 + 3900,
        )
        self.assertEqual(r_blk.get("terminationBehavior"), "terminate")
        r_pass = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "lastUserInput": "fix bug now", "transcriptPath": tp_cl, "workspacePaths": [self.repo]},
            now_ts=t0 + 4100,
        )
        self.assertNotEqual(r_pass.get("terminationBehavior"), "terminate")

    def test_04_rust_memir_security_dedup_and_cwd_parity_e2e(self):
        if not os.path.isfile(RUST_BIN):
            self.skipTest("memir-rust binary not built")
        fake_home = os.path.join(self.tmp, "rust_home")
        pdir = os.path.join(fake_home, ".gemini", "config", "plugins", "code-mode")
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, ".last_workspace"), "w", encoding="utf-8") as fh:
            fh.write(self.repo + "\n")
        # Create large source file (>2KB), .git/config, id_rsa, .env.example
        big_src = os.path.join(self.repo, "src", "big_module.py")
        with open(big_src, "w", encoding="utf-8") as fh:
            for i in range(120):
                fh.write("def helper_%03d(x):\n    return x + %d\n" % (i, i))
        os.makedirs(os.path.join(self.repo, ".git"), exist_ok=True)
        with open(os.path.join(self.repo, ".git", "config"), "w", encoding="utf-8") as fh:
            fh.write("[remote \"origin\"]\n\turl = https://ghp_secret@example.com/repo.git\n")
        with open(os.path.join(self.repo, "id_rsa"), "w", encoding="utf-8") as fh:
            fh.write("-----BEGIN OPENSSH PRIVATE KEY-----\n")
        with open(os.path.join(self.repo, ".env.example"), "w", encoding="utf-8") as fh:
            fh.write("PORT=3000\nDEBUG=true\n")

        env = os.environ.copy()
        env["HOME"] = fake_home
        env["USERPROFILE"] = fake_home
        proc, rpc = _rpc_session([RUST_BIN, "--mcp", "--readonly"], env=env)
        try:
            rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "canary"}})
            # 1) Omitted cwd infers from .last_workspace + returns FULL content
            r1 = rpc("tools/call", {"name": "cm_read", "arguments": {"op": "slices", "ranges": ["src/big_module.py:1-120"]}})
            t1 = r1["result"]["content"][0]["text"]
            self.assertIn("[inferred cwd:", t1)
            self.assertIn("def helper_050", t1)
            # 2) Immediate repeat returns compact SHA-1 dedup stub
            r2 = rpc("tools/call", {"name": "cm_read", "arguments": {"op": "slices", "ranges": ["src/big_module.py:1-120"]}})
            t2 = r2["result"]["content"][0]["text"]
            self.assertIn("[cm_read unchanged |", t2)
            self.assertIn("| sha1=", t2)
            # 3) 2nd consecutive hit auto-heals and returns FULL content again!
            r3 = rpc("tools/call", {"name": "cm_read", "arguments": {"op": "slices", "ranges": ["src/big_module.py:1-120"]}})
            t3 = r3["result"]["content"][0]["text"]
            self.assertIn("def helper_050", t3)
            self.assertNotIn("[cm_read unchanged", t3)
            # 4) Security jail: .git/config and id_rsa blocked, .env.example allowed
            r_sec = rpc(
                "tools/call",
                {
                    "name": "cm_read",
                    "arguments": {
                        "op": "slices",
                        "cwd": self.repo,
                        "ranges": [".git/config:1-10", "id_rsa:1-10", ".env.example:1-10"],
                    },
                },
            )
            t_sec = r_sec["result"]["content"][0]["text"]
            self.assertIn("[blocked]", t_sec)
            self.assertNotIn("ghp_secret", t_sec)
            self.assertNotIn("OPENSSH PRIVATE KEY", t_sec)
            self.assertIn("PORT=3000", t_sec)
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            for fh in (proc.stdin, proc.stdout, proc.stderr):
                if fh:
                    fh.close()

    def test_05_dirty_repo_cold_perf_and_zero_false_negative_gate(self):
        if not os.path.isfile(RUST_BIN):
            self.skipTest("memir-rust binary not built")
        repo = os.path.join(self.tmp, "dirty_perf_repo")
        os.makedirs(os.path.join(repo, "src"), exist_ok=True)
        os.makedirs(os.path.join(repo, "testcases"), exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "ci@test.local"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)

        for i in range(130):
            with open(os.path.join(repo, "src", "mod_%03d.py" % i), "w", encoding="utf-8") as fh:
                fh.write("def fn_%03d():\n    return %d\n" % (i, i))
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

        # Dirty all 130 code files + add 20x 2MB testcase files (40MB bulk data)
        for i in range(130):
            with open(os.path.join(repo, "src", "mod_%03d.py" % i), "a", encoding="utf-8") as fh:
                fh.write("MARKER_BETA_%03d = True\n" % i)
        bulk_line = ("0123456789 " * 9 + "\n") * 20000  # ~2MB
        for i in range(20):
            with open(os.path.join(repo, "testcases", "tc_%02d.out" % i), "w", encoding="utf-8") as fh:
                fh.write(bulk_line)
                if i == 7:
                    fh.write("UNIQUE_TC_NEEDLE_777\n")

        proc, rpc = _rpc_session([RUST_BIN, "--mcp", "--readonly"])
        try:
            rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "perf"}})

            t0 = time.perf_counter()
            r_diff = rpc("tools/call", {"name": "cm_read", "arguments": {"op": "diff", "cwd": repo, "stat_only": False}})
            diff_ms = (time.perf_counter() - t0) * 1000.0
            diff_txt = r_diff["result"]["content"][0]["text"]
            self.assertIn("130 file(s) changed", diff_txt)
            self.assertLessEqual(len(diff_txt.encode("utf-8")), 9000)
            self.assertLess(diff_ms, 1500.0, "dirty diff took %.1fms" % diff_ms)

            t1 = time.perf_counter()
            r_srch = rpc(
                "tools/call",
                {
                    "name": "cm_read",
                    "arguments": {
                        "op": "search",
                        "cwd": repo,
                        "patterns": [
                            "text:MARKER_BETA_001",
                            "text:MARKER_BETA_050",
                            "text:MARKER_BETA_129",
                            "glob:*.py",
                            "fuzzy:mod_099",
                        ],
                    },
                },
            )
            srch_ms = (time.perf_counter() - t1) * 1000.0
            srch_txt = r_srch["result"]["content"][0]["text"]
            self.assertIn("src/mod_001.py", srch_txt)
            self.assertIn("src/mod_129.py", srch_txt)
            self.assertLess(srch_ms, 1500.0, "5-pattern batch_search took %.1fms" % srch_ms)

            # Explicit single-file testcase search MUST find needle (0 false negative!)
            r_tc = rpc(
                "tools/call",
                {
                    "name": "cm_read",
                    "arguments": {
                        "op": "search",
                        "cwd": repo,
                        "paths": ["testcases/tc_07.out"],
                        "patterns": ["text:UNIQUE_TC_NEEDLE_777"],
                    },
                },
            )
            self.assertIn("UNIQUE_TC_NEEDLE_777", r_tc["result"]["content"][0]["text"])
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            for fh in (proc.stdin, proc.stdout, proc.stderr):
                if fh:
                    fh.close()

    def test_06_telemetry_ratchet_flags_eviction(self):
        # Synthetic 25-step transcript with 0 MemIR calls and 12 raw read_file calls -> CRITICAL ratchet alert!
        tp = os.path.join(self.tmp, "evicted_sess.jsonl")
        now = 1767220000.0
        rows = [{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(now - 300), "content": "Fix UI"}]
        for idx in range(1, 26):
            tcs = [{"name": "read_file", "args": {"Path": os.path.join(self.repo, "src", "app.py")}}] if idx <= 12 else []
            rows.append(
                {
                    "step_index": idx,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(now - 300 + idx * 5),
                    "model": "gemini-4-neon-high",
                    "input_tokens": 5000,
                    "cache_read_tokens": 120000,
                    "output_tokens": 150,
                    "tool_calls": tcs,
                }
            )
        # 6a. Real eviction error in transcript -> MUST raise [CRITICAL]
        rows_evict = list(rows) + [
            {
                "step_index": 26,
                "source": "SYSTEM",
                "type": "GENERIC",
                "created_at": _iso(now - 10),
                "content": "Error: tool cm_read is not enabled for server code-mode",
            }
        ]
        _write_jsonl(tp, rows_evict)
        sess = context_audit.audit_transcript(tp, ws_dir=self.repo, now_ts=now)
        self.assertEqual(sess["eviction_errors"], 1)
        recs = context_audit._build_recommendations(sess, None)
        self.assertTrue(any("[CRITICAL] MCP eager-budget eviction confirmed" in r for r in recs), recs)

        # 6b. Lazy mode with 0 eviction errors -> MUST NOT false-alarm [CRITICAL] eviction!
        tp_lazy = os.path.join(self.tmp, "lazy_bypass_no_evict.jsonl")
        _write_jsonl(tp_lazy, rows)
        lazy_cfg = os.path.join(self.tmp, "lazy_mcp_config.json")
        with open(lazy_cfg, "w", encoding="utf-8") as fh:
            json.dump({"mcpServers": {"code-mode": {"command": "memir-rust.exe", "args": ["--mcp"]}}}, fh)
        old_cfg = os.environ.get("CODEMODE_MCP_CONFIG")
        os.environ["CODEMODE_MCP_CONFIG"] = lazy_cfg
        try:
            sess_lazy = context_audit.audit_transcript(tp_lazy, ws_dir=self.repo, now_ts=now)
            self.assertEqual(sess_lazy["eviction_errors"], 0)
            recs_lazy = context_audit._build_recommendations(sess_lazy, None)
            self.assertFalse(any("[CRITICAL]" in r and "eviction" in r for r in recs_lazy), recs_lazy)
            self.assertTrue(any("[WARN] 0 MemIR calls" in r and "lazy" in r for r in recs_lazy), recs_lazy)
        finally:
            if old_cfg is None:
                os.environ.pop("CODEMODE_MCP_CONFIG", None)
            else:
                os.environ["CODEMODE_MCP_CONFIG"] = old_cfg

        # Regression: when cm_read is called but falls outside truncated --top N, never false-alarm 0 MemIR calls
        tp_ok = os.path.join(self.tmp, "active_memir_low_topn.jsonl")
        rows_ok = [{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": _iso(now - 300), "content": "Fix UI"}]
        for idx in range(1, 26):
            if idx <= 8:
                tcs = [{"name": "read_file", "args": {"Path": os.path.join(self.repo, "src", "app.py")}}]
            elif idx <= 14:
                tcs = [{"name": "run_command", "args": {"CommandLine": "echo ok"}}]
            elif idx <= 18:
                tcs = [{"name": "edit_file", "args": {"Path": os.path.join(self.repo, "src", "app.py")}}]
            elif idx == 19:
                tcs = [{"name": "call_mcp_tool", "args": {"ServerName": "code-mode", "ToolName": "cm_read", "Arguments": {"op": "diff", "stat_only": True}}}]
            else:
                tcs = []
            rows_ok.append(
                {
                    "step_index": idx,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(now - 300 + idx * 5),
                    "model": "gemini-4-neon-high",
                    "input_tokens": 5000,
                    "cache_read_tokens": 120000,
                    "output_tokens": 150,
                    "tool_calls": tcs,
                }
            )
        _write_jsonl(tp_ok, rows_ok)
        sess_ok = context_audit.audit_transcript(tp_ok, ws_dir=self.repo, top_n=2, now_ts=now)
        self.assertEqual(sess_ok["memir_calls"], 1)
        recs_ok = context_audit._build_recommendations(sess_ok, None)
        self.assertFalse(any("0 MemIR calls" in r for r in recs_ok), recs_ok)

    # 7. Cross-workspace isolation: IDE open on Repo A while user works on Repo B
    def test_07_cross_workspace_isolation_turn0_and_stop(self):
        repo_ide = os.path.join(self.tmp, "ide_game_repo")
        repo_target = os.path.join(self.tmp, "target_web_repo")
        os.makedirs(os.path.join(repo_ide, ".git"), exist_ok=True)
        os.makedirs(os.path.join(repo_ide, ".memir"), exist_ok=True)
        os.makedirs(os.path.join(repo_target, ".git"), exist_ok=True)
        os.makedirs(os.path.join(repo_target, "src"), exist_ok=True)
        os.makedirs(os.path.join(repo_target, ".memir"), exist_ok=True)

        with open(os.path.join(repo_ide, ".git", "HEAD"), "w", encoding="utf-8") as fh:
            fh.write("ref: refs/heads/game-branch\n")
        with open(os.path.join(repo_target, ".git", "HEAD"), "w", encoding="utf-8") as fh:
            fh.write("ref: refs/heads/web-branch\n")
        with open(os.path.join(repo_ide, ".memir", "checkpoint.ir"), "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=2027-01-01T00:00:00Z branch=game-branch\n@tasks .memir/tasks/game_vfx_spec.md\n")
        orig_ide_ho = "@handoff ts=2027-01-01T00:00:00Z ctx=50.0K branch=game-branch sid=aaaaaaaa\n@last_outcome\nOriginal game session\n"
        ide_ho_path = os.path.join(repo_ide, ".memir", "session_handoff.ir")
        with open(ide_ho_path, "w", encoding="utf-8") as fh:
            fh.write(orig_ide_ho)
        target_file = os.path.join(repo_target, "src", "auth.ts")
        with open(target_file, "w", encoding="utf-8") as fh:
            fh.write("export const ok = true;\n")

        # Turn-0 resolve_workspace must pick repo_target from prompt, never repo_ide
        now = time.time()
        tp = os.path.join(self.tmp, "cross_ws_main.jsonl")
        _write_jsonl(
            tp,
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": _iso(now - 30),
                    "content": "Review authentication flow in %s please" % repo_target,
                }
            ],
        )
        ws_t0 = session_start.resolve_workspace(
            {"workspaceDir": repo_ide, "transcriptPath": tp}
        )
        self.assertEqual(os.path.normcase(os.path.realpath(ws_t0)), os.path.normcase(os.path.realpath(repo_target)))

        # Regression: Windows path with spaces (`C:\Program Files\nodejs\node.exe`) and markerless external dirs
        # MUST NOT hijack workspaceDir to `C:\` or markerless folders!
        markerless_dir = os.path.join(self.tmp, "plain_downloads")
        os.makedirs(markerless_dir, exist_ok=True)
        markerless_file = os.path.join(markerless_dir, "screenshot.png")
        with open(markerless_file, "wb") as fh:
            fh.write(b"PNG")
        for tricky_prompt in (
            r"Error: spawn C:\Program Files\nodejs\node.exe ENOENT",
            "Look at %s for the UI bug" % markerless_file,
            "file:///C:/Program%20Files/nodejs/node.exe failed",
        ):
            ws_safe = context_guard._resolve_effective_workspace(
                {"workspaceDir": repo_ide, "prompt": tricky_prompt},
                parsed={"recent_files": [], "user_prompts": [tricky_prompt]},
            )
            self.assertEqual(
                os.path.normcase(os.path.realpath(ws_safe)),
                os.path.normcase(os.path.realpath(repo_ide)),
                "Prompt hijacked workspace: %r -> %r" % (tricky_prompt, ws_safe),
            )

        # Stop hook with tool touches inside repo_target must write to repo_target and NEVER overwrite repo_ide handoff
        _write_jsonl(
            tp,
            [
                {
                    "step_index": 0,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "created_at": _iso(now - 30),
                    "content": "Review authentication flow in %s please" % repo_target,
                },
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(now - 10),
                    "model": "gemini-4-neon-high",
                    "input_tokens": 4000,
                    "cache_read_tokens": 40000,
                    "output_tokens": 120,
                    "content": "Reviewed auth.ts in target_web_repo successfully.",
                    "tool_calls": [{"name": "read_file", "args": {"Path": target_file}}],
                },
            ],
        )
        context_guard.handle_stop(
            {"hookEventName": "Stop", "workspaceDir": repo_ide, "transcriptPath": tp},
            now_ts=now,
        )
        # IDE repo handoff MUST remain untouched!
        with open(ide_ho_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), orig_ide_ho)
        # Target repo handoff MUST exist and contain ZERO game_vfx_spec.md leakage!
        target_ho_path = os.path.join(repo_target, ".memir", "session_handoff.ir")
        self.assertTrue(os.path.isfile(target_ho_path))
        with open(target_ho_path, "r", encoding="utf-8") as fh:
            t_ho = fh.read()
        self.assertIn("branch=web-branch", t_ho)
        self.assertNotIn("game_vfx_spec.md", t_ho)

    # 8. Minified HTML demotion in context_audit + handoff TTL pruning
    def test_08_audit_minified_html_and_handoff_ttl_prune(self):
        repo_m = os.path.join(self.tmp, "minified_repo")
        os.makedirs(os.path.join(repo_m, "src"), exist_ok=True)
        # Normal source file
        with open(os.path.join(repo_m, "src", "app.ts"), "w", encoding="utf-8") as fh:
            fh.write("\n".join("export const line_%d = %d;" % (i, i) for i in range(120)) + "\n")
        # 250KB minified 10-line HTML gallery (must NOT land in heavy_repo_files or recommend outline!)
        with open(os.path.join(repo_m, "gallery.html"), "w", encoding="utf-8") as fh:
            fh.write("<html><body>\n" + ("<div>" + ("A" * 30000) + "</div>\n") * 8 + "</body></html>\n")

        ws = context_audit.audit_workspace(repo_m, top_n=10)
        src_paths = [x["path"] for x in ws["heavy_repo_files"]]
        data_items = {x["path"]: x for x in ws["heavy_data_files"]}
        self.assertIn("src/app.ts", src_paths)
        self.assertNotIn("gallery.html", src_paths)
        self.assertIn("gallery.html", data_items)
        self.assertNotIn("op='outline'", data_items["gallery.html"]["recommended"])

        # Handoff TTL pruning: 10 expired (>7d) + 30 fresh -> cap 25 => 15 removed, 25 kept
        hdir = os.path.join(self.tmp, "handoffs_ttl")
        os.makedirs(hdir, exist_ok=True)
        now = time.time()
        for i in range(10):
            fp = os.path.join(hdir, "old_%02d.ir" % i)
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write("@handoff\n")
            os.utime(fp, (now - 14 * 86400, now - 14 * 86400))
        for i in range(30):
            fp = os.path.join(hdir, "new_%02d.ir" % i)
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write("@handoff\n")
            os.utime(fp, (now - (30 - i) * 60, now - (30 - i) * 60))

        removed = context_guard.prune_stale_handoffs(hdir, max_age_sec=7 * 86400, max_files=25, now_ts=now)
        remaining = sorted(os.listdir(hdir))
        self.assertEqual(removed, 15)
        self.assertEqual(len(remaining), 25)
        self.assertNotIn("old_00.ir", remaining)
        self.assertIn("new_29.ir", remaining)


if __name__ == "__main__":
    unittest.main()
