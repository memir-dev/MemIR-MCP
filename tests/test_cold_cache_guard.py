#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Regression suite for MemIR-MCP v1.4.1/v1.4.2:
  1. 0-Token Local Session Handoff (`session_handoff.ir`) & 100% secret scrubbing
  2. Clean-Repo & `--readonly` zero-repo-write hygiene
  3. `New Chat` (`SessionStart`) auto-resume (<24h) vs expired (>24h) vs `/clear`
  4. `$0.00` Cold-Cache Circuit Breaker & zero-friction `!` / 120s 2nd-submit bypasses
  5. `PreToolUse` GUI / `cua-driver` isolation gate (>=120K), Lazy unwrap & 300s batch debounce
  6. Detached Warm-Compact TTL Watcher pipe safety (<150ms return), single-instance & post-compact exit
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

import claude_code_hook  # noqa: E402
import cm_helpers  # noqa: E402
import context_guard  # noqa: E402
import install_agents  # noqa: E402
import install_antigravity  # noqa: E402
import session_start  # noqa: E402


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path, entries):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for ent in entries:
            fh.write(json.dumps(ent, ensure_ascii=False) + "\n")


def _make_step(step_index, ts, in_tok, cache_read, out_tok=200, text="", tool_calls=None):
    rec = {
        "step_index": step_index,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "created_at": _iso(ts),
        "input_tokens": in_tok,
        "cache_read_tokens": cache_read,
        "output_tokens": out_tok,
        "tool_calls": tool_calls or [],
    }
    if text:
        rec["content"] = text
    return rec


def _snapshot_repo_tree(root):
    out = {}
    for dp, dns, fns in os.walk(root):
        rel_d = os.path.relpath(dp, root).replace("\\", "/")
        out["D:" + rel_d] = True
        for fn in fns:
            fp = os.path.join(dp, fn)
            rel_f = os.path.relpath(fp, root).replace("\\", "/")
            st = os.stat(fp)
            out["F:" + rel_f] = (st.st_size, int(st.st_mtime_ns))
    return out


class TestColdCacheGuardV141(unittest.TestCase):
    ENV_KEYS = (
        "CODEMODE_GUARD_STATE_DIR",
        "CODEMODE_HANDOFF_DIR",
        "CODEMODE_COMPACT_EPOCH_FILE",
        "CODEMODE_MODE",
        "CODEMODE_READONLY",
        "CODEMODE_COLD_BREAKER_TOKENS",
        "CODEMODE_CACHE_TTL_SECONDS",
        "CODEMODE_HANDOFF_TTL_HOURS",
        "CODEMODE_GUI_GATE_TOKENS",
        "CODEMODE_TTL_TOAST",
        "CODEMODE_TOAST_DRY_RUN",
        "CODEMODE_WATCHER_LEAD_SECONDS",
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cm_v141_")
        self.tmp = self._tmp.name
        self.state_dir = os.path.join(self.tmp, "guard_state")
        self.handoff_dir = os.path.join(self.tmp, "handoffs")
        self.epoch_file = os.path.join(self.tmp, ".compact_epoch")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "src"), exist_ok=True)
        with open(os.path.join(self.repo, "pyproject.toml"), "w", encoding="utf-8") as fh:
            fh.write("[project]\nname = 'demo-v141'\n")
        for idx in range(6):
            with open(os.path.join(self.repo, "src", "service_%02d.py" % idx), "w", encoding="utf-8") as fh:
                fh.write("def process_order_%02d(order_id):\n    return order_id + %d\n" % (idx, idx))

        self._saved_env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        for k in self.ENV_KEYS:
            os.environ.pop(k, None)
        os.environ["CODEMODE_GUARD_STATE_DIR"] = self.state_dir
        os.environ["CODEMODE_HANDOFF_DIR"] = self.handoff_dir
        os.environ["CODEMODE_COMPACT_EPOCH_FILE"] = self.epoch_file
        os.environ["CODEMODE_TTL_TOAST"] = "0"
        self._plugin_dir_patch = mock.patch.object(
            context_guard, "_plugin_dir", return_value=os.path.join(self.tmp, "isolated_plugin_dir")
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

    def test_01_local_handoff_and_secret_scrubbing(self):
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        with open(os.path.join(memir_dir, "checkpoint.ir"), "w", encoding="utf-8") as fh:
            fh.write(
                "@ckpt ts=2026-12-18T01:00:00Z branch=feat/cache-guard\n"
                "@edited src/service_00.py(2h)\n"
                "@verify ok exit=0 cmd=pytest\n"
            )

        tp = os.path.join(self.tmp, "secrets_transcript.jsonl")
        t0 = 1766000000.0
        long_code = "```python\n" + ("x = 'A' * 500\n" * 40) + "```"
        pem_secret = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            "MIIEpAIBAAKCAQEA0123456789SECRETKEY MATERIAL\n"
            "-----END RSA PRIVATE KEY-----"
        )
        entries = [
            {"type": "USER_INPUT", "content": "Old prompt #0 that should rotate out of top-5"},
            {
                "type": "USER_INPUT",
                "content": "Prompt #1 auth header Authorization: Bearer sk-secret123456 and ghp_abcdef123456",
            },
            {
                "type": "USER_INPUT",
                "content": "Prompt #2 check DB postgres://dbuser:SuperPass99@db.internal:5432/prod and .env",
            },
            {
                "type": "USER_INPUT",
                "content": (
                    "Prompt #3 keys github_pat_11ABCDEF0123456789 AIzaSyDummyKey1234567890 "
                    "AKIAIOSFODNN7EXAMPLE xoxb-1234567890-abcdef api_key=raw_top_secret "
                    + long_code
                ),
            },
            {"type": "USER_INPUT", "content": "Prompt #4 verify batch apply_edits rollback safety"},
            _make_step(
                9,
                t0 - 15,
                in_tok=5000,
                cache_read=202000,
                text="Prior turn outcome: verified rollback safety across 4 service modules.",
            ),
            {"type": "USER_INPUT", "content": "Prompt #5 finalize cold-cache audit and verify tests"},
            _make_step(
                10,
                t0,
                in_tok=6000,
                cache_read=210000,
                text=(
                    "Completed cache audit on src/service_00.py; all unit tests pass. "
                    "Scrubbed redis://:redispass@127.0.0.1:6379/0 and mongodb+srv://adm:mpass@c0.local/db "
                    "and key:\n"
                    + pem_secret
                    + "\n"
                    + long_code
                ),
            ),
        ]
        _write_jsonl(tp, entries)

        parsed = context_guard.read_transcript_tail(tp)
        self.assertEqual(len(parsed["user_prompts"]), 5)
        out_path = context_guard.write_session_handoff(parsed, self.repo, eff=216000, now_ts=t0 + 5)
        self.assertEqual(os.path.realpath(out_path), os.path.realpath(os.path.join(memir_dir, "session_handoff.ir")))

        with open(out_path, "r", encoding="utf-8") as fh:
            ho_txt = fh.read()

        ho_bytes = len(ho_txt.encode("utf-8"))
        self.assertLessEqual(ho_bytes, 4200, "Handoff exceeded 4200B: %d" % ho_bytes)
        self.assertIn("@handoff ts=", ho_txt)
        self.assertIn("@recent_prompts", ho_txt)
        for idx in range(1, 6):
            self.assertIn("Prompt #%d" % idx, ho_txt)
        self.assertNotIn("Old prompt #0", ho_txt)
        self.assertIn("@prev_outcome", ho_txt)
        self.assertIn("Prior turn outcome: verified rollback safety", ho_txt)
        self.assertIn("@last_outcome", ho_txt)
        self.assertIn("Completed cache audit", ho_txt)
        self.assertIn("@state", ho_txt)
        self.assertIn("@ckpt ts=2026-12-18T01:00:00Z", ho_txt)
        self.assertIn("@edited src/service_00.py(2h)", ho_txt)
        self.assertIn("[REDACTED]", ho_txt)

        # 100% of secrets and code fences MUST be scrubbed
        forbidden = (
            "sk-secret123456",
            "ghp_abcdef123456",
            "SuperPass99",
            "postgres://dbuser",
            "github_pat_11ABCDEF",
            "AIzaSyDummyKey",
            "AKIAIOSFODNN7EXAMPLE",
            "xoxb-1234567890",
            "raw_top_secret",
            "redispass",
            "mpass",
            "BEGIN RSA PRIVATE KEY",
            "SECRETKEY MATERIAL",
            "```",
            ".env",
        )
        for secret_sub in forbidden:
            self.assertNotIn(secret_sub, ho_txt, "Leaked secret %r in:\n%s" % (secret_sub, ho_txt))

        # Verify MemIR pack_handoff (`cm_read(op="map", pattern="handoff:...")`) integrates session_handoff.ir
        packed = cm_helpers.pack_handoff("resume service_00 cache guard", root=self.repo, max_chars=6000)
        self.assertIn("@recent_prompts", packed)
        self.assertIn("@last_outcome", packed)
        self.assertIn("Completed cache audit", packed)
        for secret_sub in forbidden:
            self.assertNotIn(secret_sub, packed)

    def test_02_clean_repo_and_readonly_hygiene(self):
        tp = os.path.join(self.tmp, "hygiene.jsonl")
        t0 = 1766000000.0
        _write_jsonl(
            tp,
            [
                {"type": "USER_INPUT", "content": "Inspect architecture without dirtying repo"},
                _make_step(1, t0, 5000, 195000, text="Architecture review finished cleanly."),
            ],
        )

        # 1) Clean repo WITHOUT .memir/ -> writes to external fallback, NEVER creates .memir/ in repo!
        clean_repo = os.path.join(self.tmp, "clean_repo")
        os.makedirs(os.path.join(clean_repo, "src"), exist_ok=True)
        with open(os.path.join(clean_repo, "src", "main.py"), "w", encoding="utf-8") as fh:
            fh.write("print('clean')\n")
        before_clean = _snapshot_repo_tree(clean_repo)

        r_stop = context_guard.handle_stop(
            {"hookEventName": "Stop", "transcriptPath": tp, "workspacePaths": [clean_repo]},
            now_ts=t0 + 2,
        )
        self.assertEqual(r_stop, {"decision": "allow"})
        self.assertFalse(os.path.exists(os.path.join(clean_repo, ".memir")))
        self.assertEqual(before_clean, _snapshot_repo_tree(clean_repo))

        fb_files = [fn for fn in os.listdir(self.handoff_dir) if fn.endswith(".ir")]
        self.assertEqual(len(fb_files), 1)
        loaded_clean = context_guard.load_recent_handoff(clean_repo, now_ts=t0 + 5)
        self.assertIn("Architecture review finished cleanly.", loaded_clean)

        # 2) Repo WITH .memir/ under `--readonly` -> 0 bytes written or touched inside repo!
        ro_repo = os.path.join(self.tmp, "ro_repo_with_memir")
        os.makedirs(os.path.join(ro_repo, ".memir"), exist_ok=True)
        with open(os.path.join(ro_repo, ".memir", "memory.ir"), "w", encoding="utf-8") as fh:
            fh.write("!RULE R1 Strict readonly audit\n")
        before_ro = _snapshot_repo_tree(ro_repo)

        os.environ["CODEMODE_MODE"] = "readonly"
        context_guard.handle_stop(
            {"hookEventName": "Stop", "transcriptPath": tp, "workspacePaths": [ro_repo]},
            now_ts=t0 + 4,
        )
        claude_code_hook.handle_stop(
            {"transcript_path": tp, "cwd": ro_repo},
            readonly=True,
            now_ts=t0 + 4,
        )
        self.assertFalse(os.path.exists(os.path.join(ro_repo, ".memir", "session_handoff.ir")))
        self.assertEqual(before_ro, _snapshot_repo_tree(ro_repo))

    def test_03_new_chat_auto_resume_vs_clear(self):
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        tp = os.path.join(self.tmp, "resume.jsonl")
        now = time.time()
        _write_jsonl(
            tp,
            [
                {"type": "USER_INPUT", "content": "Wire session handoff into New Chat startup"},
                _make_step(3, now - 60, 4000, 210000, text="Implemented session_handoff.ir via py_exec tests."),
            ],
        )
        parsed = context_guard.read_transcript_tail(tp)
        ho_path = context_guard.write_session_handoff(parsed, self.repo, eff=214000, now_ts=now - 30)
        self.assertTrue(os.path.isfile(ho_path))

        # 1) Fresh handoff (<24h): both Antigravity session_start & Claude Code startup inject [prior-session handoff] <= 5500B
        agy_snap = session_start.build_snapshot(self.repo, now_ts=now)
        self.assertIsNotNone(agy_snap)
        self.assertIn("[prior-session handoff]", agy_snap)
        self.assertIn("Wire session handoff into New Chat startup", agy_snap)
        self.assertLessEqual(len(agy_snap.encode("utf-8")), 5500)

        cc_start = claude_code_hook.handle_session_start({"cwd": self.repo, "source": "startup"}, now_ts=now)
        self.assertIn("[prior-session handoff]", cc_start)
        self.assertIn("Wire session handoff into New Chat startup", cc_start)
        self.assertLessEqual(len(cc_start.encode("utf-8")), 5500)

        # Readonly startup strips accidental py_exec mentions from prior handoff
        cc_ro = claude_code_hook.handle_session_start(
            {"cwd": self.repo, "source": "startup"}, readonly=True, now_ts=now
        )
        self.assertIn("[prior-session handoff]", cc_ro)
        self.assertNotIn("py_exec", cc_ro)

        # 2) Claude Code `/clear` (`source == "clear"`) MUST NOT inject prior handoff!
        cc_clear = claude_code_hook.handle_session_start({"cwd": self.repo, "source": "clear"}, now_ts=now)
        self.assertEqual(cc_clear, "")

        # 3) Expired handoff (>24h) is automatically ignored
        old_mtime = now - (25.0 * 3600.0)
        os.utime(ho_path, (old_mtime, old_mtime))
        agy_expired = session_start.build_snapshot(self.repo, now_ts=now)
        self.assertNotIn("[prior-session handoff]", agy_expired)
        cc_expired = claude_code_hook.handle_session_start({"cwd": self.repo, "source": "startup"}, now_ts=now)
        self.assertNotIn("[prior-session handoff]", cc_expired)

    def test_04_cold_cache_circuit_breaker_and_bypasses(self):
        os.environ["CODEMODE_CACHE_TTL_SECONDS"] = "300"  # v1.4.2: explicit TTL (defaults are model-aware)
        t0 = 1766000000.0
        # --- A) Antigravity PreInvocation ---
        tp_agy = os.path.join(self.tmp, "breaker_agy.jsonl")
        _write_jsonl(
            tp_agy,
            [
                {"type": "USER_INPUT", "content": "Refactor heavy module"},
                _make_step(8, t0, 5000, 235000, text="Finished refactor pass."),
            ],
        )

        # Warm cache (240K, idle 60s < 300s) -> 0 friction, systemMessage == "" (or {})
        r_warm = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "lastUserInput": "quick follow-up",
                "transcriptPath": tp_agy,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 60,
        )
        if r_warm:
            self.assertNotEqual(r_warm.get("terminationBehavior"), "terminate")
            self.assertEqual(r_warm["injectSteps"][0]["systemMessage"]["systemMessage"], "")

        # Mid-turn after a long tool step (invocationNum == 1, idle 400s) -> NEVER terminates mid-turn!
        r_mid = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "lastUserInput": "quick follow-up",
                "transcriptPath": tp_agy,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 400,
        )
        self.assertNotEqual(r_mid.get("terminationBehavior"), "terminate")

        # Turn start on cold cache (invocationNum == 0, 240K, idle 400s) -> TERMINATES at $0.00!
        r_block = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "lastUserInput": "1-line question after lunch",
                "transcriptPath": tp_agy,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 400,
        )
        self.assertEqual(r_block.get("terminationBehavior"), "terminate")
        err_msg = r_block["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertIn("240.0K", err_msg)
        self.assertIn("New Chat", err_msg)
        self.assertIn("300s", err_msg)

        # 2nd-submit bypass within 120s -> passes cleanly with systemMessage == ""!
        r_retry = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "lastUserInput": "1-line question after lunch",
                "transcriptPath": tp_agy,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 420,
        )
        self.assertNotEqual(r_retry.get("terminationBehavior"), "terminate")
        if r_retry:
            self.assertEqual(r_retry["injectSteps"][0]["systemMessage"]["systemMessage"], "")

        # `!` prefix bypass on a fresh cold transcript -> passes immediately on 1st try with systemMessage == ""!
        tp_bang = os.path.join(self.tmp, "breaker_bang.jsonl")
        _write_jsonl(tp_bang, [_make_step(5, t0, 5000, 235000, text="Ready.")])
        r_bang = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "lastUserInput": "!run anyway",
                "transcriptPath": tp_bang,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 500,
        )
        self.assertNotEqual(r_bang.get("terminationBehavior"), "terminate")
        if r_bang:
            self.assertEqual(r_bang["injectSteps"][0]["systemMessage"]["systemMessage"], "")

        # --- B) Claude Code UserPromptSubmit (Claude nested message.usage schema) ---
        tp_cc = os.path.join(self.tmp, "breaker_cc.jsonl")
        _write_jsonl(
            tp_cc,
            [
                {
                    "type": "user",
                    "timestamp": _iso(t0 - 10),
                    "message": {"role": "user", "content": [{"type": "text", "text": "Audit codebase"}]},
                },
                {
                    "type": "assistant",
                    "timestamp": _iso(t0),
                    "message": {
                        "role": "assistant",
                        "usage": {
                            "input_tokens": 4000,
                            "cache_read_input_tokens": 236000,
                            "cache_creation_input_tokens": 0,
                            "output_tokens": 350,
                        },
                        "content": [{"type": "text", "text": "Audit done."}],
                    },
                },
            ],
        )
        # Warm (60s) -> ""
        self.assertEqual(
            claude_code_hook.handle_user_prompt_submit(
                {"transcript_path": tp_cc, "cwd": self.repo, "prompt": "status?"},
                now_ts=t0 + 60,
            ),
            "",
        )
        # Cold (400s) -> decision: "block"
        cc_blk_raw = claude_code_hook.handle_user_prompt_submit(
            {"transcript_path": tp_cc, "cwd": self.repo, "prompt": "status?"},
            now_ts=t0 + 400,
        )
        cc_blk = json.loads(cc_blk_raw)
        self.assertEqual(cc_blk.get("decision"), "block")
        self.assertIn("240.0K", cc_blk.get("reason", ""))
        # 2nd submit within 120s -> "" (zero stdout tokens!)
        self.assertEqual(
            claude_code_hook.handle_user_prompt_submit(
                {"transcript_path": tp_cc, "cwd": self.repo, "prompt": "status?"},
                now_ts=t0 + 415,
            ),
            "",
        )
        # Fresh cold transcript with `!` prefix -> "" on 1st submit!
        tp_cc2 = os.path.join(self.tmp, "breaker_cc2.jsonl")
        _write_jsonl(tp_cc2, [_make_step(2, t0, 4000, 236000, text="Done.")])
        self.assertEqual(
            claude_code_hook.handle_user_prompt_submit(
                {"transcript_path": tp_cc2, "cwd": self.repo, "prompt": "  !force send"},
                now_ts=t0 + 450,
            ),
            "",
        )

        # CLI flag parsing checks on both installers
        g_opts, g_err = install_antigravity.parse_guard_cli(
            ["install_antigravity.py", "--cache-ttl", "3600", "--no-cold-breaker", "--no-toast"]
        )
        self.assertIsNone(g_err)
        self.assertEqual(g_opts, {"cache_ttl": 3600, "no_cold_breaker": True, "no_toast": True})
        cc_cmd = install_agents.build_claude_hook_command(
            "python3",
            mode="split",
            event="UserPromptSubmit",
            cache_ttl=3600,
            no_cold_breaker=True,
            no_toast=True,
            platform_name="linux",
        )
        self.assertIn("--event UserPromptSubmit", cc_cmd)
        self.assertIn("--cache-ttl 3600", cc_cmd)
        self.assertTrue(cc_cmd.endswith("--mode split"))

    def test_05_gui_isolation_gate_lazy_unwrap_and_debounce(self):
        t0 = 1766000000.0

        # 1) Low context (80K < 120K) -> never blocks Eager or Lazy GUI tools
        tp_low = os.path.join(self.tmp, "gui_low.jsonl")
        _write_jsonl(tp_low, [_make_step(3, t0, 3000, 77000)])
        for tc in (
            {"name": "mcp_cua-driver_click", "args": {"x": 100, "y": 200}},
            {"name": "call_mcp_tool", "args": {"server": "cua-driver", "tool": "click", "arguments": {"x": 1}}},
        ):
            self.assertEqual(
                context_guard.handle_pre_tool_use(
                    {"hookEventName": "PreToolUse", "transcriptPath": tp_low, "toolCall": tc},
                    now_ts=t0 + 5,
                ),
                {},
            )

        # 2) High context (150K >= 120K) with Eager `mcp_cua-driver_click` -> 1st asks, next 5 debounce to `{}`!
        tp_high1 = os.path.join(self.tmp, "gui_high_eager.jsonl")
        _write_jsonl(tp_high1, [_make_step(10, t0, 5000, 145000)])
        r1 = context_guard.handle_pre_tool_use(
            {
                "hookEventName": "PreToolUse",
                "transcriptPath": tp_high1,
                "toolCall": {"name": "mcp_cua-driver_click", "args": {"x": 50, "y": 80}},
            },
            now_ts=t0 + 10,
        )
        self.assertEqual(r1.get("decision"), "ask")
        self.assertIn("150.0K", r1.get("reason", ""))

        for i in range(5):
            _write_jsonl(tp_high1, [_make_step(11 + i, t0 + 12 + i, 5000, 146000 + i * 100)])
            r_next = context_guard.handle_pre_tool_use(
                {
                    "hookEventName": "PreToolUse",
                    "transcriptPath": tp_high1,
                    "toolCall": {"name": "mcp_cua-driver_type", "args": {"text": "hello"}},
                },
                now_ts=t0 + 15 + i * 10,
            )
            self.assertEqual(r_next, {}, "GUI step #%d within 300s debounce must not re-prompt" % (i + 2))

        # 3) High context (150K >= 120K) with Lazy `call_mcp_tool(server="cua-driver", ...)` -> 1st asks, next 5 `{}`!
        tp_high2 = os.path.join(self.tmp, "gui_high_lazy.jsonl")
        _write_jsonl(tp_high2, [_make_step(20, t0, 5000, 145000)])
        lazy_tc = {
            "name": "call_mcp_tool",
            "args": {"server": "cua-driver", "tool": "screenshot", "arguments": "{}"},
        }
        r_lazy1 = context_guard.handle_pre_tool_use(
            {"hookEventName": "PreToolUse", "transcriptPath": tp_high2, "toolCall": lazy_tc},
            now_ts=t0 + 10,
        )
        self.assertEqual(r_lazy1.get("decision"), "ask")
        self.assertIn("cua-driver", r_lazy1.get("reason", ""))

        for i in range(5):
            r_lazy_next = context_guard.handle_pre_tool_use(
                {"hookEventName": "PreToolUse", "transcriptPath": tp_high2, "toolCall": lazy_tc},
                now_ts=t0 + 12 + i,
            )
            self.assertEqual(r_lazy_next, {})

        # Non-GUI `call_mcp_tool` for `code-mode` (`cm_read`) at 250K -> fast-exits `{}`!
        self.assertEqual(
            context_guard.handle_pre_tool_use(
                {
                    "hookEventName": "PreToolUse",
                    "transcriptPath": tp_high2,
                    "toolCall": {
                        "name": "call_mcp_tool",
                        "args": {"ServerName": "code-mode", "ToolName": "cm_read", "Arguments": '{"op":"map"}'},
                    },
                },
                now_ts=t0 + 20,
            ),
            {},
        )

    def test_06_ttl_watcher_process_safety(self):
        tp = os.path.join(self.tmp, "watcher.jsonl")
        now = time.time()
        _write_jsonl(
            tp,
            [
                {"type": "USER_INPUT", "content": "Long autonomous run"},
                _make_step(15, now, 6000, 204000, text="Running stage 1 checks."),
            ],
        )
        hook_script = os.path.join(BASE, "context_guard.py")
        payload_str = json.dumps(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "transcriptPath": tp,
                "workspacePaths": [self.repo],
            }
        )

        env = os.environ.copy()
        env.pop("CI", None)
        env.pop("PYTEST_CURRENT_TEST", None)
        env.pop("CODEMODE_TEST_MODE", None)
        env["CODEMODE_GUARD_STATE_DIR"] = self.state_dir
        env["CODEMODE_HANDOFF_DIR"] = self.handoff_dir
        env["CODEMODE_TTL_TOAST"] = "force"
        env["CODEMODE_TOAST_DRY_RUN"] = "1"
        env["CODEMODE_CACHE_TTL_SECONDS"] = "1.4"
        env["CODEMODE_WATCHER_LEAD_SECONDS"] = "0.9"

        # Warm Python startup once, then time the real hook call returning while child watcher sleeps!
        # Note: Windows Defender / CI cold process creation takes ~50-140ms; pipe inheritance would block >= 500ms!
        t_start = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-u", hook_script, "--event", "PreInvocation"],
            input=payload_str,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=5.0,
        )
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # Watcher sleeps ~500ms before firing; returning well before 500ms (<150ms typical, <350ms slow CI ceiling)
        # proves child stdio handles were detached cleanly and did NOT hold hook pipes open!
        self.assertLess(
            elapsed_ms,
            350.0,
            "Hook blocked waiting on watcher child pipes (took %.1f ms)" % elapsed_ms,
        )

        state_path = context_guard._state_file_path({}, tp)
        st1 = context_guard._load_state(state_path)
        pid1 = int(st1.get("watcher_pid") or 0)
        self.assertGreater(pid1, 0)

        # Immediate 2nd hook call MUST NOT spawn a duplicate watcher process
        proc2 = subprocess.run(
            [sys.executable, "-u", hook_script, "--event", "PreInvocation"],
            input=payload_str,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=5.0,
        )
        self.assertEqual(proc2.returncode, 0)
        st2 = context_guard._load_state(state_path)
        self.assertEqual(int(st2.get("watcher_pid") or 0), pid1)

        # Wait for the 1.4s mock TTL watcher to fire pre-cliff (~0.5s) and exit cleanly
        deadline = time.time() + 3.0
        fired = False
        while time.time() < deadline:
            st_cur = context_guard._load_state(state_path)
            if float(st_cur.get("last_toast_activity_ts") or 0.0) > 0.0 and not context_guard._is_pid_alive(pid1):
                fired = True
                break
            time.sleep(0.08)
        self.assertTrue(fired, "Detached watcher did not record toast + exit cleanly: %r" % context_guard._load_state(state_path))

        # Spawn a watcher with a 4s TTL, then simulate `/compact` (<150K) and verify immediate self-exit!
        tp_cmp = os.path.join(self.tmp, "watcher_compact.jsonl")
        now2 = time.time()
        _write_jsonl(tp_cmp, [_make_step(1, now2, 5000, 200000)])
        env_long = dict(env)
        env_long["CODEMODE_CACHE_TTL_SECONDS"] = "4.0"
        env_long["CODEMODE_WATCHER_LEAD_SECONDS"] = "1.0"
        subprocess.run(
            [sys.executable, "-u", hook_script, "--event", "PreInvocation"],
            input=json.dumps(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "transcriptPath": tp_cmp,
                    "workspacePaths": [self.repo],
                }
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env_long,
            timeout=5.0,
        )
        sp_cmp = context_guard._state_file_path({}, tp_cmp)
        st_cmp = context_guard._load_state(sp_cmp)
        pid_cmp = int(st_cmp.get("watcher_pid") or 0)
        self.assertGreater(pid_cmp, 0)
        self.assertTrue(context_guard._is_pid_alive(pid_cmp))

        # Drop context below 150K (post-/compact) -> watcher must self-exit well before the 3.0s wake target!
        st_cmp["last_effective_context"] = 45000
        context_guard._save_state(sp_cmp, st_cmp)
        exited = False
        t_drop = time.perf_counter()
        while (time.perf_counter() - t_drop) < 1.5:
            if not context_guard._is_pid_alive(pid_cmp):
                exited = True
                break
            time.sleep(0.08)
        self.assertTrue(exited, "Watcher PID %d did not self-exit after /compact drop" % pid_cmp)

    def test_07_pending_prompt_auto_carry_one_shot_and_active_files_context(self):
        os.environ["CODEMODE_CACHE_TTL_SECONDS"] = "300"  # v1.4.2: explicit TTL (defaults are model-aware)
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        with open(os.path.join(memir_dir, "memory.ir"), "w", encoding="utf-8") as fh:
            fh.write("!RULE R1 Keep 60fps UI layout budget\n!NEXT N1 Fix button offset on line 45\n")
        with open(os.path.join(memir_dir, "checkpoint.ir"), "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=2026-12-18T02:00:00Z branch=main\n@edited src/service_01.py(1h)\n")

        tp = os.path.join(self.tmp, "pending_carry.jsonl")
        now = time.time()
        _write_jsonl(
            tp,
            [
                {"type": "USER_INPUT", "content": "Inspect service_01 and service_02 layout math"},
                _make_step(
                    7,
                    now - 450,
                    in_tok=5000,
                    cache_read=235000,
                    text="Traced offset math in src/service_01.py and src/service_02.py; ready to patch line 45.",
                    tool_calls=[
                        {"name": "read_file", "args": {"Path": os.path.join(self.repo, "src", "service_01.py")}},
                        {"name": "cm_read", "args": {"op": "slices", "ranges": ["src/service_02.py:1-20", ".env:1-5"]}},
                    ],
                ),
            ],
        )

        # 1) Cold-Cache Circuit Breaker fires when user types a detailed prompt (with a secret inside!)
        blocked_prompt = "Sua loi lech nut bam o dong 45 trong service_02.py voi token=sk-secret987654321"
        r_blk = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "lastUserInput": blocked_prompt,
                "transcriptPath": tp,
                "workspacePaths": [self.repo],
            },
            now_ts=now,
        )
        self.assertEqual(r_blk.get("terminationBehavior"), "terminate")
        self.assertIn("send `.`", r_blk["injectSteps"][0]["errorMessage"]["userMessage"])

        # 2) User opens 1st New Chat (`SessionStart`): gets @pending_prompt (secret-scrubbed!) + @active_files + @state
        ho_file = os.path.join(memir_dir, "session_handoff.ir")
        mtime_before = os.stat(ho_file).st_mtime_ns
        snap1 = session_start.build_snapshot(self.repo, now_ts=now + 3)
        self.assertIn("[prior-session handoff]", snap1)
        self.assertIn("@pending_prompt", snap1)
        self.assertIn("Sua loi lech nut bam o dong 45 trong service_02.py", snap1)
        self.assertNotIn("sk-secret987654321", snap1)
        self.assertIn("@resume_hint", snap1)
        self.assertIn("@active_files", snap1)
        self.assertIn("src/service_02.py", snap1)
        self.assertIn("src/service_01.py", snap1)
        self.assertNotIn(".env", snap1)
        self.assertIn("!NEXT N1 Fix button offset on line 45", snap1)
        self.assertIn("@edited src/service_01.py(1h)", snap1)
        self.assertLessEqual(len(snap1.encode("utf-8")), 5500)
        # Verify 0 repo writes occurred during SessionStart consumption
        self.assertEqual(os.stat(ho_file).st_mtime_ns, mtime_before)

        # 3) Opening a 2nd New Chat right after does NOT repeat @pending_prompt, while KEEPING full context!
        snap2 = session_start.build_snapshot(self.repo, now_ts=now + 10)
        self.assertNotIn("@pending_prompt", snap2)
        self.assertNotIn("@resume_hint", snap2)
        self.assertIn("@active_files", snap2)
        self.assertIn("Traced offset math", snap2)
        self.assertIn("@edited src/service_01.py(1h)", snap2)

        # 4) Claude Code UserPromptSubmit block -> 2nd-submit bypass in old tab clears @pending_prompt on disk!
        tp_cc = os.path.join(self.tmp, "pending_cc.jsonl")
        _write_jsonl(tp_cc, [_make_step(4, now - 500, 4000, 220000, text="Claude ready.")])
        blk_cc = json.loads(
            claude_code_hook.handle_user_prompt_submit(
                {"transcript_path": tp_cc, "cwd": self.repo, "prompt": "Deploy patch now"},
                now_ts=now + 20,
            )
        )
        self.assertEqual(blk_cc.get("decision"), "block")
        with open(ho_file, "r", encoding="utf-8") as fh:
            self.assertIn("Deploy patch now", fh.read())

        # User decides to re-submit within 120s in old tab instead -> @pending_prompt is cleared immediately!
        allow_cc = claude_code_hook.handle_user_prompt_submit(
            {"transcript_path": tp_cc, "cwd": self.repo, "prompt": "Deploy patch now"},
            now_ts=now + 35,
        )
        self.assertEqual(allow_cc, "")
        with open(ho_file, "r", encoding="utf-8") as fh:
            self.assertNotIn("@pending_prompt", fh.read())

    def test_08_audit_7_fixes_and_5_5kb_deep_context(self):
        os.environ["CODEMODE_CACHE_TTL_SECONDS"] = "300"  # v1.4.2: explicit TTL (defaults are model-aware)
        # Prepare 10 files + rich checkpoint/memory to test deep 5.5 KB SessionStart & 4.2 KB handoff
        for idx in range(6, 12):
            with open(os.path.join(self.repo, "src", "service_%02d.py" % idx), "w", encoding="utf-8") as fh:
                fh.write("def process_order_%02d(x):\n    return x * %d\n" % (idx, idx))
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        with open(os.path.join(memir_dir, "memory.ir"), "w", encoding="utf-8") as fh:
            fh.write(
                "!DECISION D1 Adopt 5.5KB startup handoff capacity\n"
                "!RULE R1 Never pollute PreInvocation systemMessage\n"
                "!BUG B1 Fixed cold /compact clipboard overwrite\n"
                "!NEXT N1 Complete end-to-end verification across all 10 hosts\n"
            )
        with open(os.path.join(memir_dir, "checkpoint.ir"), "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=2026-12-18T03:00:00Z branch=main\n@edited context_guard.py(14h), session_start.py(2h)\n")

        now = time.time()
        deep_outcome = (
            "Deep architectural summary: " + ("verified multi-module callgraph invariants and cache TTL handoff budget; " * 18)
        ) + "TAIL_MARKER_PRESERVED_AT_1400B"
        tcs = [{"name": "read_file", "args": {"Path": os.path.join(self.repo, "src", "service_%02d.py" % i)}} for i in range(11)]
        tp_deep = os.path.join(self.tmp, "deep_55kb.jsonl")
        _write_jsonl(
            tp_deep,
            [
                {"type": "USER_INPUT", "content": "Step 1 inspect callgraph across 10 modules " + ("detail " * 20)},
                {"type": "USER_INPUT", "content": "Step 2 check clipboard guard on /compact " + ("detail " * 20)},
                {"type": "USER_INPUT", "content": "Step 3 forward --cache-ttl to --watch-ttl " + ("detail " * 20)},
                {"type": "USER_INPUT", "content": "Step 4 fix save_tool_loading re-enable " + ("detail " * 20)},
                _make_step(11, now - 420, 5000, 220000, text="Intermediate check: 4 audit items traced cleanly."),
                {"type": "USER_INPUT", "content": "Step 5 raise SessionStart handoff budget to 5.5 KB " + ("detail " * 20)},
                _make_step(12, now - 400, 6000, 234000, text=deep_outcome, tool_calls=tcs),
            ],
        )

        # --- Audit #1 (v1.5): `/compact` and `/clear` are ALWAYS exempt (never terminated); `/compact` pre-saves handoff ---
        with mock.patch.object(context_guard, "_copy_to_clipboard_best_effort") as m_clip:
            r_cmp = context_guard.handle_pre_invocation(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "lastUserInput": "/compact",
                    "transcriptPath": tp_deep,
                    "workspacePaths": [self.repo],
                },
                now_ts=now,
            )
            self.assertNotEqual(r_cmp.get("terminationBehavior"), "terminate")
            m_clip.assert_not_called()

            tp_cc_cmp = os.path.join(self.tmp, "cc_compact.jsonl")
            _write_jsonl(tp_cc_cmp, [_make_step(2, now - 400, 5000, 235000, text="Ready.")])
            blk_cc_cmp_raw = claude_code_hook.handle_user_prompt_submit(
                {"transcript_path": tp_cc_cmp, "cwd": self.repo, "prompt": "  /clear  "},
                now_ts=now,
            )
            self.assertEqual(blk_cc_cmp_raw, "")
            m_clip.assert_not_called()

            # Fresh cold transcript with a real user prompt -> calls clipboard backup exactly once
            tp_real_p = os.path.join(self.tmp, "real_prompt.jsonl")
            _write_jsonl(tp_real_p, json.loads(json.dumps([_make_step(12, now - 400, 6000, 234000, text=deep_outcome, tool_calls=tcs)])))
            # Use tp_deep on a fresh state timestamp after resetting bypass window
            tp_deep2 = os.path.join(self.tmp, "deep_55kb_real.jsonl")
            with open(tp_deep, "r", encoding="utf-8") as src_f, open(tp_deep2, "w", encoding="utf-8") as dst_f:
                dst_f.write(src_f.read())
            long_pending = "Continue implementing 5.5KB startup handoff and run full 8-suite verification " + ("extra_context " * 28) + "END_PENDING_650B"
            r_real = context_guard.handle_pre_invocation(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "lastUserInput": long_pending,
                    "transcriptPath": tp_deep2,
                    "workspacePaths": [self.repo],
                },
                now_ts=now + 2,
            )
            self.assertEqual(r_real.get("terminationBehavior"), "terminate")
            m_clip.assert_called_once_with(long_pending)

        # Verify 5.5 KB SessionStart preserves >2.5 KB handoff, 10 active files, 650B pending prompt & 1400B outcome tail!
        snap_55 = session_start.build_snapshot(self.repo, now_ts=now + 5)
        snap_bytes = len(snap_55.encode("utf-8"))
        self.assertGreater(snap_bytes, 2400, "Expected rich >2.4KB snapshot, got %d B" % snap_bytes)
        self.assertLessEqual(snap_bytes, 5500)
        self.assertIn("END_PENDING_650B", snap_55)
        self.assertIn("TAIL_MARKER_PRESERVED_AT_1400B", snap_55)
        self.assertIn("Intermediate check: 4 audit items traced cleanly.", snap_55)
        self.assertIn("!DECISION D1 Adopt 5.5KB startup handoff capacity", snap_55)
        # 10 active files capped cleanly (11 were accessed -> 10 kept)
        m_af = [ln for ln in snap_55.splitlines() if ln.startswith("@active_files ")]
        self.assertEqual(len(m_af), 1)
        self.assertEqual(len(m_af[0][len("@active_files "):].split(", ")), 10)

        # --- Audit #3: `--cache-ttl` forwarded into `--watch-ttl` child argv & persisted in state ---
        saved_overrides = dict(context_guard._CLI_OVERRIDES)
        try:
            context_guard._apply_cli_overrides(["--cache-ttl", "420"])
            fake_sp = os.path.join(self.state_dir, "fake_watch_state.json")
            fake_st = {"last_effective_context": 210000, "last_activity_ts": now}
            with mock.patch.object(context_guard, "_is_ttl_toast_enabled", return_value=True), mock.patch(
                "subprocess.Popen"
            ) as m_popen:
                m_proc = mock.MagicMock()
                m_proc.pid = 99991
                m_popen.return_value = m_proc
                ok_spawn = context_guard._ensure_ttl_watcher(fake_sp, fake_st, now)
                self.assertTrue(ok_spawn)
                spawned_cmd = m_popen.call_args[0][0]
                self.assertIn("--cache-ttl", spawned_cmd)
                ttl_arg_idx = spawned_cmd.index("--cache-ttl")
                self.assertEqual(spawned_cmd[ttl_arg_idx + 1], "420")
                self.assertEqual(float(fake_st.get("cache_ttl_sec")), 420.0)
        finally:
            context_guard._CLI_OVERRIDES.update(saved_overrides)

        # --- Audit #4: `save_tool_loading()` re-enables `coldBreaker` & `ttlToast` on clean `--write` ---
        fake_pdir = os.path.join(self.tmp, "fake_plugin_prefs")
        fake_prefs = os.path.join(fake_pdir, ".codemode_prefs.json")
        with mock.patch.object(install_antigravity, "PLUGIN_DIR", fake_pdir), mock.patch.object(
            install_antigravity, "PREFS_PATH", fake_prefs
        ):
            install_antigravity.save_tool_loading(
                "auto",
                "split",
                guard_opts={"cache_ttl": 600, "no_cold_breaker": True, "no_toast": True},
            )
            with open(fake_prefs, "r", encoding="utf-8") as fh:
                prefs1 = json.loads(fh.read())
            self.assertIs(prefs1.get("coldBreaker"), False)
            self.assertIs(prefs1.get("ttlToast"), False)
            self.assertEqual(prefs1.get("cacheTtlSeconds"), 600)

            # Re-run `--write` with default guard_opts -> MUST re-enable coldBreaker=True, ttlToast=True and
            # drop the explicit TTL so v1.4.2 model-aware defaults apply (no stale 300s pin).
            install_antigravity.save_tool_loading(
                "auto",
                "split",
                guard_opts={"cache_ttl": None, "no_cold_breaker": False, "no_toast": False},
            )
            with open(fake_prefs, "r", encoding="utf-8") as fh:
                prefs2 = json.loads(fh.read())
            self.assertIs(prefs2.get("coldBreaker"), True)
            self.assertIs(prefs2.get("ttlToast"), True)
            self.assertNotIn("cacheTtlSeconds", prefs2)

        # --- Audit #5: Newer `--readonly` fallback handoff beats stale `.memir/session_handoff.ir` ---
        stale_repo = os.path.join(self.tmp, "stale_vs_ro_repo")
        os.makedirs(os.path.join(stale_repo, ".memir"), exist_ok=True)
        stale_ho = os.path.join(stale_repo, ".memir", "session_handoff.ir")
        with open(stale_ho, "w", encoding="utf-8") as fh:
            fh.write("@handoff ts=2026-12-18T00:00:00Z ctx=190.0K\n@last_outcome\nSTALE_REPO_MEMIR_HANDOFF\n")
        os.utime(stale_ho, (now - 600, now - 600))

        # Now write a newer handoff in `--readonly` mode (goes to external fallback without touching repo)
        tp_ro_new = os.path.join(self.tmp, "ro_newer.jsonl")
        _write_jsonl(tp_ro_new, [_make_step(3, now - 10, 4000, 196000, text="FRESH_READONLY_FALLBACK_HANDOFF")])
        parsed_ro_new = context_guard.read_transcript_tail(tp_ro_new)
        fb_written = context_guard.write_session_handoff(parsed_ro_new, stale_repo, eff=200000, now_ts=now, readonly=True)
        self.assertIsNotNone(fb_written)
        self.assertNotEqual(os.path.realpath(fb_written), os.path.realpath(stale_ho))
        os.utime(fb_written, (now, now))

        loaded_newest = context_guard.load_recent_handoff(stale_repo, now_ts=now + 1)
        self.assertIn("FRESH_READONLY_FALLBACK_HANDOFF", loaded_newest)
        self.assertNotIn("STALE_REPO_MEMIR_HANDOFF", loaded_newest)

        # --- Audit #2 & #6: Docs & Badge sync verification ---
        from memir import host_policy as _hp

        expected_badge = "version-%s-2ea44f" % _hp.get_version(BASE)
        for rfn in ("README.md", "README.vi.md"):
            with open(os.path.join(BASE, rfn), "r", encoding="utf-8") as fh:
                rtxt = fh.read()
            self.assertIn(expected_badge, rtxt)
            self.assertIn("CODEMODE_NO_CLIPBOARD", rtxt)
            self.assertIn("5.5 KB", rtxt)
        with open(os.path.join(BASE, "PRIVACY.md"), "r", encoding="utf-8") as fh:
            ptxt = fh.read()
        self.assertIn("cm_consumed_pending.json", ptxt)
        self.assertIn("CODEMODE_NO_CLIPBOARD", ptxt)
        with open(os.path.join(BASE, "CHANGELOG.md"), "r", encoding="utf-8") as fh:
            ctxt = fh.read()
        self.assertIn("@pending_prompt", ctxt)
        self.assertIn("@active_files", ctxt)

    def test_09_model_aware_ttl_and_warnings(self):
        t0 = 1766000000.0

        def _model_step(idx, ts, model, cache_read=235000, tool_calls=None):
            rec = _make_step(idx, ts, 5000, cache_read, text="Step %d done." % idx, tool_calls=tool_calls)
            rec["model"] = model
            return rec

        def _pre(tp, now_ts, prompt="follow-up", inv=0, extra=None):
            payload = {
                "hookEventName": "PreInvocation",
                "invocationNum": inv,
                "lastUserInput": prompt,
                "transcriptPath": tp,
                "workspacePaths": [self.repo],
            }
            payload.update(extra or {})
            return context_guard.handle_pre_invocation(payload, now_ts=now_ts)

        def _md(res):
            self.assertNotEqual(res.get("terminationBehavior"), "terminate")
            if not res:
                return ""
            sm = res["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm["systemMessage"], "")
            return sm["metadata"]["user_markdown"]

        # Precedence + model-family defaults (plugin dir isolated in setUp -> no real prefs leak)
        self.assertEqual(context_guard._get_cache_ttl_sec("claude-opus-5-5-medium"), 3600.0)
        self.assertEqual(context_guard._get_cache_ttl_sec("gemini-4-neon-medium"), 1800.0)
        self.assertEqual(context_guard._get_cache_ttl_sec(""), 1800.0)
        self.assertEqual(context_guard._get_cache_ttl_sec("", default_family="claude"), 3600.0)
        self.assertIsNone(context_guard._explicit_cache_ttl_sec())

        # 1) Claude, 10m idle at 240K -> no block, no soft warning
        tp_cl = os.path.join(self.tmp, "m_claude.jsonl")
        _write_jsonl(tp_cl, [{"type": "USER_INPUT", "content": "go"}, _model_step(4, t0, "claude-opus-5-5-medium")])
        md_cl = _md(_pre(tp_cl, t0 + 600))
        self.assertNotIn("Idle Cache Risk", md_cl)
        # Claude 61m idle -> hard block (single tier at 3600s)
        r_cl_blk = _pre(tp_cl, t0 + 3660, prompt="after lunch")
        self.assertEqual(r_cl_blk.get("terminationBehavior"), "terminate")
        self.assertIn("3600s", r_cl_blk["injectSteps"][0]["errorMessage"]["userMessage"])

        # 2) Gemini, 10m idle -> 0-token warning only (no terminate, systemMessage ""), once per idle gap
        tp_gm = os.path.join(self.tmp, "m_gemini.jsonl")
        _write_jsonl(tp_gm, [{"type": "USER_INPUT", "content": "go"}, _model_step(6, t0, "gemini-4-neon-medium")])
        md_gm = _md(_pre(tp_gm, t0 + 600))
        self.assertIn("Idle Cache Risk", md_gm)
        self.assertIn("30m", md_gm)
        self.assertNotIn("Cache TTL Cliff", md_gm)
        self.assertNotIn("Idle Cache Risk", _md(_pre(tp_gm, t0 + 660)))
        st_files = os.listdir(self.state_dir)
        self.assertTrue(st_files)
        # Mid-turn invocation never soft-warns or blocks
        self.assertNotIn("Idle Cache Risk", _md(_pre(tp_gm, t0 + 900, inv=1)))

        # 3) Gemini, 35m idle -> 0-token soft-warn + auto pre-save handoff by default (no false-positive terminate!)
        tp_gm2 = os.path.join(self.tmp, "m_gemini2.jsonl")
        _write_jsonl(tp_gm2, [{"type": "USER_INPUT", "content": "go"}, _model_step(7, t0, "gemini-4-neon-high")])
        r_gm_soft = _pre(tp_gm2, t0 + 2100, prompt="resume the refactor please")
        self.assertNotEqual(r_gm_soft.get("terminationBehavior"), "terminate")
        self.assertIn("Idle Cache Risk", _md(r_gm_soft))
        self.assertEqual(r_gm_soft["injectSteps"][0]["systemMessage"]["systemMessage"], "")
        loaded_soft = context_guard.load_recent_handoff(self.repo, now_ts=t0 + 2101)
        self.assertIn("@handoff", loaded_soft)

        # 3b) Opt-in `--hard-cold-breaker` hard-pauses Gemini at 35m + saves @pending_prompt
        saved_hard = dict(context_guard._CLI_OVERRIDES)
        try:
            context_guard._apply_cli_overrides(["--hard-cold-breaker"])
            tp_gm3 = os.path.join(self.tmp, "m_gemini3.jsonl")
            _write_jsonl(tp_gm3, [{"type": "USER_INPUT", "content": "go"}, _model_step(7, t0, "gemini-4-neon-high")])
            with mock.patch.object(context_guard, "_copy_to_clipboard_best_effort"):
                r_gm_blk = _pre(tp_gm3, t0 + 2100, prompt="resume the refactor please")
            self.assertEqual(r_gm_blk.get("terminationBehavior"), "terminate")
            loaded = context_guard.load_recent_handoff(self.repo, now_ts=t0 + 2101)
            self.assertIn("resume the refactor please", loaded)
        finally:
            context_guard._CLI_OVERRIDES.update(saved_hard)

        # 4) Explicit `--cache-ttl 300` override still blocks Gemini AND Claude at 5m (and disables soft tier)
        saved_overrides = dict(context_guard._CLI_OVERRIDES)
        try:
            context_guard._apply_cli_overrides(["--cache-ttl", "300"])
            self.assertEqual(context_guard._get_cache_ttl_sec("claude-opus-5-5"), 300.0)
            for name, model in (("o_gm", "gemini-4-neon-medium"), ("o_cl", "claude-sonnet-5-5")):
                tp_o = os.path.join(self.tmp, name + ".jsonl")
                _write_jsonl(tp_o, [_model_step(3, t0, model)])
                with mock.patch.object(context_guard, "_copy_to_clipboard_best_effort"):
                    r_o = _pre(tp_o, t0 + 320, prompt="x")
                self.assertEqual(r_o.get("terminationBehavior"), "terminate", model)
        finally:
            context_guard._CLI_OVERRIDES.update(saved_overrides)
        # Env override has the same effect; prefs cacheTtlSeconds too
        os.environ["CODEMODE_CACHE_TTL_SECONDS"] = "420"
        self.assertEqual(context_guard._get_cache_ttl_sec("claude-opus"), 420.0)
        os.environ.pop("CODEMODE_CACHE_TTL_SECONDS")
        pdir = context_guard._plugin_dir()
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, ".codemode_prefs.json"), "w", encoding="utf-8") as fh:
            json.dump({"cacheTtlSeconds": 900}, fh)
        self.assertEqual(context_guard._get_cache_ttl_sec("gemini-4"), 900.0)
        os.remove(os.path.join(pdir, ".codemode_prefs.json"))

        # 5) Model switch at 150K -> warning card, never block (step-based and payload-based)
        tp_sw = os.path.join(self.tmp, "m_switch.jsonl")
        _write_jsonl(
            tp_sw,
            [
                {"type": "USER_INPUT", "content": "go"},
                _model_step(10, t0, "gemini-4-neon-medium", cache_read=140000),
                _model_step(11, t0 + 5, "claude-opus-5-5-medium", cache_read=145000),
            ],
        )
        md_sw = _md(_pre(tp_sw, t0 + 10, inv=1))
        self.assertIn("Model Switch", md_sw)
        self.assertNotIn("Model Switch", _md(_pre(tp_sw, t0 + 12, inv=2)))  # debounced per step
        tp_sw2 = os.path.join(self.tmp, "m_switch2.jsonl")
        _write_jsonl(tp_sw2, [{"type": "USER_INPUT", "content": "go"}, _model_step(20, t0, "claude-opus-5-5-medium", cache_read=145000)])
        # Same model via display name -> no warning; different model -> warning
        self.assertNotIn("Model Switch", _md(_pre(tp_sw2, t0 + 30, extra={"model": "Claude Opus 5.5 (Medium)"})))
        self.assertIn("Model Switch", _md(_pre(tp_sw2, t0 + 40, extra={"model": "gemini-4-neon-high"})))
        # Below 120K -> no switch warning
        tp_sw3 = os.path.join(self.tmp, "m_switch3.jsonl")
        _write_jsonl(
            tp_sw3,
            [_model_step(1, t0, "gemini-4-neon-medium", cache_read=60000), _model_step(2, t0 + 5, "claude-opus", cache_read=61000)],
        )
        self.assertNotIn("Model Switch", _md(_pre(tp_sw3, t0 + 10)))

        # 6) Previous turn wrote Antigravity config -> warning at next turn-start PreInvocation (>=120K)
        tp_cfg = os.path.join(self.tmp, "m_cfg.jsonl")
        cfg_tc = [{"name": "run_command", "args": {"CommandLine": "python install_antigravity.py --write --auto"}}]
        _write_jsonl(
            tp_cfg,
            [
                {"type": "USER_INPUT", "content": "reinstall"},
                _model_step(30, t0, "gemini-4-neon-medium", cache_read=150000, tool_calls=cfg_tc),
                _model_step(31, t0 + 5, "gemini-4-neon-medium", cache_read=151000),
            ],
        )
        md_cfg = _md(_pre(tp_cfg, t0 + 30))
        self.assertIn("Config Changed", md_cfg)
        self.assertNotIn("Config Changed", _md(_pre(tp_cfg, t0 + 40)))  # once per step
        # A config write in an OLDER turn does not warn
        tp_cfg_old = os.path.join(self.tmp, "m_cfg_old.jsonl")
        _write_jsonl(
            tp_cfg_old,
            [
                {"type": "USER_INPUT", "content": "reinstall"},
                _model_step(30, t0, "gemini-4-neon-medium", cache_read=150000, tool_calls=cfg_tc),
                {"type": "USER_INPUT", "content": "next task"},
                _model_step(31, t0 + 5, "gemini-4-neon-medium", cache_read=151000),
            ],
        )
        self.assertNotIn("Config Changed", _md(_pre(tp_cfg_old, t0 + 30)))
        # Regex coverage: writes into config/plugin/mcp_config warn; reads & unrelated writes do not
        is_w = context_guard._is_config_write_call
        self.assertTrue(is_w({"name": "edit_file", "args": {"Path": "C:\\Users\\u\\.gemini\\config\\plugins\\code-mode\\rules\\AGENTS.md"}}))
        self.assertTrue(is_w({"name": "write_file", "args": {"Path": "/home/u/.gemini/antigravity/mcp_config.json"}}))
        self.assertTrue(is_w({"name": "run_command", "args": {"CommandLine": "Copy-Item a.py -Destination $env:USERPROFILE\\.gemini\\config\\plugins\\code-mode\\"}}))
        self.assertTrue(is_w({"name": "run_command", "args": {"CommandLine": "py -3 install_agents.py --agent claude-code --uninstall"}}))
        self.assertFalse(is_w({"name": "read_file", "args": {"Path": "C:\\Users\\u\\.gemini\\config\\mcp_config.json"}}))
        self.assertFalse(is_w({"name": "run_command", "args": {"CommandLine": "Get-Content $env:USERPROFILE\\.gemini\\config\\mcp_config.json"}}))
        self.assertFalse(is_w({"name": "run_command", "args": {"CommandLine": "Select-String -Path install_agents.py -Pattern '--write'"}}))
        self.assertFalse(is_w({"name": "edit_file", "args": {"Path": "C:\\dev\\repo\\src\\main.py"}}))

        # 7) Claude Code hook: Claude transcript (message.model) 10m idle -> allowed; 61m -> block
        tp_cc = os.path.join(self.tmp, "m_cc.jsonl")
        _write_jsonl(
            tp_cc,
            [
                {
                    "type": "assistant",
                    "timestamp": _iso(t0),
                    "message": {
                        "role": "assistant",
                        "model": "claude-sonnet-5-5",
                        "usage": {"input_tokens": 4000, "cache_read_input_tokens": 236000, "output_tokens": 300},
                        "content": [{"type": "text", "text": "ok"}],
                    },
                }
            ],
        )
        self.assertEqual(
            claude_code_hook.handle_user_prompt_submit({"transcript_path": tp_cc, "cwd": self.repo, "prompt": "q"}, now_ts=t0 + 600),
            "",
        )
        with mock.patch.object(context_guard, "_copy_to_clipboard_best_effort"):
            cc_blk = json.loads(
                claude_code_hook.handle_user_prompt_submit({"transcript_path": tp_cc, "cwd": self.repo, "prompt": "q2"}, now_ts=t0 + 3700)
            )
        self.assertEqual(cc_blk.get("decision"), "block")

        # 8) Watcher delay follows the model-aware hard TTL
        self.assertEqual(context_guard._compute_watcher_delay(context_guard._get_cache_ttl_sec("gemini-4")), 1800.0 - 90.0)
        self.assertEqual(context_guard._compute_watcher_delay(context_guard._get_cache_ttl_sec("claude-opus")), 3600.0 - 90.0)
        fake_sp = os.path.join(self.state_dir, "watch_model.json")
        fake_st = {"last_effective_context": 210000, "last_activity_ts": t0}
        with mock.patch.object(context_guard, "_is_ttl_toast_enabled", return_value=True), mock.patch("subprocess.Popen") as m_popen:
            m_popen.return_value = mock.MagicMock(pid=99992)
            self.assertTrue(context_guard._ensure_ttl_watcher(fake_sp, fake_st, t0, model="claude-opus-5-5"))
            self.assertEqual(float(fake_st["cache_ttl_sec"]), 3600.0)
            self.assertNotIn("--cache-ttl", m_popen.call_args[0][0])

    def test_10_delegate_hint_for_long_tool_loops(self):
        t0 = 1767000000.0
        rc = [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}]

        def _turn(n_steps, cache_read, tool_calls=None, first_idx=1):
            recs = [{"type": "USER_INPUT", "content": "long refactor"}]
            for i in range(n_steps):
                recs.append(_make_step(first_idx + i, t0 + i, 3000, cache_read + i * 500, tool_calls=tool_calls or rc))
            return recs

        def _pre(tp, now_ts, inv=1):
            payload = {
                "hookEventName": "PreInvocation",
                "invocationNum": inv,
                "lastUserInput": "long refactor",
                "transcriptPath": tp,
                "workspacePaths": [self.repo],
            }
            res = context_guard.handle_pre_invocation(payload, now_ts=now_ts)
            self.assertNotEqual(res.get("terminationBehavior"), "terminate")
            if not res:
                return ""
            sm = res["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm["systemMessage"], "")  # 0-token card, prefix cache intact
            return sm["metadata"]["user_markdown"]

        # 1) 10 tool steps in one turn at ~140K, warm cache -> hint once
        tp = os.path.join(self.tmp, "deleg.jsonl")
        _write_jsonl(tp, _turn(10, 140000))
        md = _pre(tp, t0 + 12)
        self.assertIn("Delegate Long Work", md)
        self.assertIn(".memir/tasks/", md)
        # Same 40K band -> debounced
        _write_jsonl(tp, _turn(11, 141000))
        self.assertNotIn("Delegate Long Work", _pre(tp, t0 + 14))
        # Next band (>=160K) -> hint again
        _write_jsonl(tp, _turn(12, 165000))
        self.assertIn("Delegate Long Work", _pre(tp, t0 + 16))

        # 2) Short turn (5 steps) -> no hint
        tp2 = os.path.join(self.tmp, "deleg_short.jsonl")
        _write_jsonl(tp2, _turn(5, 140000))
        self.assertNotIn("Delegate Long Work", _pre(tp2, t0 + 8))

        # 3) Below 120K -> no hint
        tp3 = os.path.join(self.tmp, "deleg_low.jsonl")
        _write_jsonl(tp3, _turn(12, 60000))
        self.assertNotIn("Delegate Long Work", _pre(tp3, t0 + 14))

        # 4) Already delegating in this turn -> no hint
        tp4 = os.path.join(self.tmp, "deleg_busy.jsonl")
        recs = _turn(10, 140000)
        recs.append(_make_step(11, t0 + 11, 3000, 146000, tool_calls=[{"name": "invoke_subagent", "args": {"Role": "x"}}]))
        _write_jsonl(tp4, recs)
        self.assertNotIn("Delegate Long Work", _pre(tp4, t0 + 13))

        # 5) Cold step (cache_read=0) -> no delegate hint (cold-miss card handles it)
        tp5 = os.path.join(self.tmp, "deleg_cold.jsonl")
        recs5 = _turn(9, 140000)
        recs5.append(_make_step(10, t0 + 10, 150000, 0, tool_calls=rc))
        _write_jsonl(tp5, recs5)
        self.assertNotIn("Delegate Long Work", _pre(tp5, t0 + 12))

        # 6) Previous turn long but a new user turn has started -> counts only the current turn
        tp6 = os.path.join(self.tmp, "deleg_newturn.jsonl")
        recs6 = _turn(10, 140000) + [{"type": "USER_INPUT", "content": "next"}, _make_step(20, t0 + 30, 3000, 150000, tool_calls=rc)]
        _write_jsonl(tp6, recs6)
        self.assertNotIn("Delegate Long Work", _pre(tp6, t0 + 32))

    def test_11_stay_in_one_chat_5_5kb_compact_restore_and_warm_reuse_fixes(self):
        t0 = 1767100000.0
        rc = [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}]

        # 1) Turn-boundary bug fix: invocationNum=0 on a brand-new turn (before any model step runs in Turn 2)
        # MUST NOT misfire Delegate Long Work from Turn 1's 9 steps and MUST NOT burn the 40K band!
        tp_turn0 = os.path.join(self.tmp, "deleg_inv0.jsonl")
        turn1_steps = [{"type": "USER_INPUT", "content": "turn 1 heavy refactor"}]
        for i in range(9):
            turn1_steps.append(_make_step(1 + i, t0 + i, 3000, 140000 + i * 500, tool_calls=rc))
        turn1_steps.append({"type": "USER_INPUT", "content": "thanks, commit"})
        _write_jsonl(tp_turn0, turn1_steps)

        r_inv0 = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "lastUserInput": "thanks, commit",
                "transcriptPath": tp_turn0,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 15,
        )
        md_inv0 = (
            ((r_inv0.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("metadata", {}).get("user_markdown", "")
            if r_inv0
            else ""
        )
        self.assertNotIn("Delegate Long Work", md_inv0)
        st_inv0 = context_guard._load_state(context_guard._state_file_path({}, tp_turn0))
        self.assertFalse(st_inv0.get("delegate_hint_band"), "Band was burned prematurely on invocationNum=0!")

        # 2) Warm reuse message (NO "kill it when done"!) & `--readonly` zero-repo-write message hygiene
        tp_warm = os.path.join(self.tmp, "deleg_warm_reuse.jsonl")
        _write_jsonl(
            tp_warm,
            [{"type": "USER_INPUT", "content": "long loop"}]
            + [_make_step(1 + i, t0 + i, 3000, 138000 + i * 400, tool_calls=rc) for i in range(9)],
        )
        r_warm = context_guard.handle_pre_invocation(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "transcriptPath": tp_warm,
                "workspacePaths": [self.repo],
            },
            now_ts=t0 + 12,
        )
        md_warm = r_warm["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
        self.assertIn("Delegate Long Work", md_warm)
        self.assertIn("send_message", md_warm)
        self.assertIn("Warm `/compact`", md_warm)
        self.assertNotIn("kill it when done", md_warm)

        # In --readonly mode, card must NEVER advise writing `.memir/tasks/<task>.md` inside the repo
        tp_ro = os.path.join(self.tmp, "deleg_ro.jsonl")
        _write_jsonl(
            tp_ro,
            [{"type": "USER_INPUT", "content": "ro loop"}]
            + [_make_step(1 + i, t0 + i, 3000, 138000 + i * 400, tool_calls=rc) for i in range(9)],
        )
        os.environ["CODEMODE_MODE"] = "readonly"
        try:
            r_ro = context_guard.handle_pre_invocation(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "transcriptPath": tp_ro,
                    "workspacePaths": [self.repo],
                },
                now_ts=t0 + 12,
            )
        finally:
            os.environ.pop("CODEMODE_MODE", None)
        md_ro = r_ro["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"]
        self.assertIn("Delegate Long Work", md_ro)
        self.assertNotIn(".memir/tasks/", md_ro)

        # 3) browser_subagent / task / agent tool names suppress Delegate Long Work
        tp_bsub = os.path.join(self.tmp, "deleg_bsub.jsonl")
        _write_jsonl(
            tp_bsub,
            [{"type": "USER_INPUT", "content": "ui check"}]
            + [_make_step(1 + i, t0 + i, 3000, 138000 + i * 400, tool_calls=rc) for i in range(8)]
            + [_make_step(9, t0 + 9, 3000, 142000, tool_calls=[{"name": "browser_subagent", "args": {}}])],
        )
        r_bsub = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 1, "transcriptPath": tp_bsub, "workspacePaths": [self.repo]},
            now_ts=t0 + 12,
        )
        md_bsub = (
            ((r_bsub.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("metadata", {}).get("user_markdown", "")
            if r_bsub
            else ""
        )
        self.assertNotIn("Delegate Long Work", md_bsub)

        # 4) Stay-In-One-Chat 5.5 KB post-/compact restore (works even on a CLEAN repo without `.memir/`!)
        clean_repo = os.path.join(self.tmp, "stay_in_chat_clean_repo")
        os.makedirs(os.path.join(clean_repo, "src"), exist_ok=True)
        svc_file = os.path.join(clean_repo, "src", "billing_engine.py")
        with open(svc_file, "w", encoding="utf-8") as fh:
            fh.write("def compute_fee(amount):\n    return amount * 0.02\n")

        tp_stay = os.path.join(self.tmp, "stay_in_chat.jsonl")
        deep_conclusion = (
            "Verified Stay-In-One-Chat compaction flow across modules; " * 22
        ) + "STAY_IN_CHAT_DEEP_MARKER_1300B"
        pre_compact_entries = [
            {"type": "USER_INPUT", "content": "Audit fee rounding in billing_engine.py without opening New Chat"},
            _make_step(
                5,
                t0,
                in_tok=5000,
                cache_read=165000,
                text=deep_conclusion,
                tool_calls=[{"name": "read_file", "args": {"Path": svc_file}}],
            ),
        ]
        _write_jsonl(tp_stay, pre_compact_entries)
        # Step before /compact writes fallback session_handoff.ir (0 files inside clean_repo!)
        context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 1, "transcriptPath": tp_stay, "workspacePaths": [clean_repo]},
            now_ts=t0 + 5,
        )
        self.assertFalse(os.path.exists(os.path.join(clean_repo, ".memir")))

        # User runs Warm `/compact` right inside the SAME chat (170K -> 24K drop)
        _write_jsonl(tp_stay, pre_compact_entries + [_make_step(6, t0 + 20, in_tok=24000, cache_read=0, text="Compacted.")])
        r_cmp = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "transcriptPath": tp_stay, "workspacePaths": [clean_repo]},
            now_ts=t0 + 22,
        )
        restore_txt = r_cmp["injectSteps"][0]["systemMessage"]["systemMessage"]
        restore_bytes = len(restore_txt.encode("utf-8"))
        self.assertGreater(restore_bytes, 1400)
        self.assertLessEqual(restore_bytes, 5500)
        self.assertIn("[code-mode post-/compact restore]", restore_txt)
        self.assertIn("@active_files src/billing_engine.py", restore_txt)
        self.assertIn("Audit fee rounding in billing_engine.py", restore_txt)
        self.assertIn("STAY_IN_CHAT_DEEP_MARKER_1300B", restore_txt)

        # Claude Code `source == "compact"` also restores the rich 5.5 KB bundle in-place!
        cc_cmp = claude_code_hook.handle_session_start({"cwd": clean_repo, "source": "compact"}, now_ts=t0 + 25)
        self.assertIn("STAY_IN_CHAT_DEEP_MARKER_1300B", cc_cmp)
        self.assertLessEqual(len(cc_cmp.encode("utf-8")), 5500)

    def test_12_large_file_reread_card_and_schema_drift_card(self):
        t0 = 1767600000.0

        # --- D12: 0-token card on 3rd raw read_file of same >800L file, once per file per session ---
        giant_a = os.path.join(self.repo, "src", "giant_a.py")
        giant_b = os.path.join(self.repo, "src", "giant_b.py")
        exact_800 = os.path.join(self.repo, "src", "exact_800.py")
        exact_801 = os.path.join(self.repo, "src", "exact_801.py")
        small_f = os.path.join(self.repo, "src", "small_f.py")
        secret_env = os.path.join(self.repo, ".env")
        with open(giant_a, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join("def ga_%04d(x):\n    return x + %d\n" % (i, i) for i in range(450)))  # 900 lines
        with open(giant_b, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join("def gb_%04d(x):\n    return x + %d\n" % (i, i) for i in range(425)))  # 850 lines
        with open(exact_800, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x = 1\n" * 800)
        with open(exact_801, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("x = 1\n" * 801)
        with open(small_f, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("y = 2\n" * 200)
        with open(secret_env, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("KEY=val\n" * 850)

        self.assertFalse(context_guard._file_exceeds_lines(exact_800, 800))
        self.assertTrue(context_guard._file_exceeds_lines(exact_801, 800))
        self.assertFalse(context_guard._file_exceeds_lines(small_f, 800))

        tp_rr = os.path.join(self.tmp, "reread_large.jsonl")

        def _call_pre(steps_list, ts):
            _write_jsonl(tp_rr, steps_list)
            return context_guard.handle_pre_invocation(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "transcriptPath": tp_rr,
                    "workspacePaths": [self.repo],
                },
                now_ts=ts,
            )

        def _md_only(res):
            if not res:
                return ""
            sm = res["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm["systemMessage"], "")  # strictly 0-token user_markdown only
            return sm["metadata"]["user_markdown"]

        # Read #1 and #2 of giant_a.py -> NO reread card yet
        steps = [_make_step(1, t0, 2000, 30000, tool_calls=[{"name": "read_file", "args": {"Path": giant_a}}])]
        self.assertNotIn("Repeated Large-File Read", _md_only(_call_pre(steps, t0 + 2)))
        steps.append(_make_step(2, t0 + 4, 2000, 34000, tool_calls=[{"name": "read_file", "args": {"Path": giant_a}}]))
        self.assertNotIn("Repeated Large-File Read", _md_only(_call_pre(steps, t0 + 6)))

        # Read #3 of giant_a.py -> fires 0-token card suggesting cm_read(op="slices")!
        steps.append(_make_step(3, t0 + 8, 2000, 38000, tool_calls=[{"name": "read_file", "args": {"Path": giant_a}}]))
        md3 = _md_only(_call_pre(steps, t0 + 10))
        self.assertIn("Repeated Large-File Read", md3)
        self.assertIn("src/giant_a.py", md3)
        self.assertIn('cm_read(op="slices"', md3)
        self.assertIn("max_chars=9000", md3)

        # Same step re-invoked -> silent
        self.assertEqual(_call_pre(steps, t0 + 11), {})

        # Read #4 of giant_a.py -> once per file per session, must NOT re-fire!
        steps.append(_make_step(4, t0 + 14, 2000, 40000, tool_calls=[{"name": "read_file", "args": {"Path": giant_a}}]))
        self.assertNotIn("Repeated Large-File Read", _md_only(_call_pre(steps, t0 + 16)))

        # 3x raw read_file on <=800L files (exact_800 & small_f) -> NEVER triggers
        for idx, target in enumerate([exact_800, exact_800, exact_800, small_f, small_f, small_f], start=5):
            steps.append(_make_step(idx, t0 + idx * 2, 2000, 42000 + idx * 200, tool_calls=[{"name": "read_file", "args": {"Path": target}}]))
            self.assertNotIn("Repeated Large-File Read", _md_only(_call_pre(steps, t0 + idx * 2 + 1)))

        # 3x cm_read(op="slices") on giant_b.py -> does NOT count as raw read_file
        for idx in range(11, 14):
            steps.append(
                _make_step(
                    idx,
                    t0 + idx * 2,
                    2000,
                    46000 + idx * 100,
                    tool_calls=[{"name": "cm_read", "args": {"op": "slices", "ranges": ["src/giant_b.py:1-50"]}}],
                )
            )
            self.assertNotIn("Repeated Large-File Read", _md_only(_call_pre(steps, t0 + idx * 2 + 1)))

        # 3x raw read_file on .env (>800L) -> NEVER leaks or suggests cm_read on secret files
        for idx in range(14, 17):
            steps.append(_make_step(idx, t0 + idx * 2, 2000, 48000, tool_calls=[{"name": "read_file", "args": {"Path": secret_env}}]))
            md_env = _md_only(_call_pre(steps, t0 + idx * 2 + 1))
            self.assertNotIn("Repeated Large-File Read", md_env)
            self.assertNotIn(".env", md_env)

        # 3x raw read_file on giant_b.py (different >800L file) -> fires ONCE for giant_b.py
        for idx in range(17, 19):
            steps.append(_make_step(idx, t0 + idx * 2, 2000, 49000, tool_calls=[{"name": "read_file", "args": {"Path": giant_b}}]))
            self.assertNotIn("Repeated Large-File Read", _md_only(_call_pre(steps, t0 + idx * 2 + 1)))
        steps.append(_make_step(19, t0 + 38, 2000, 50000, tool_calls=[{"name": "read_file", "args": {"Path": giant_b}}]))
        md_gb = _md_only(_call_pre(steps, t0 + 39))
        self.assertIn("Repeated Large-File Read", md_gb)
        self.assertIn("src/giant_b.py", md_gb)

        # --- D13: Schema-drift card when tail parses to 0 model steps while file > 64 KB (once per transcript) ---
        # 1) Small <= 64 KB drifted file -> stays silent ({})
        tp_small_drift = os.path.join(self.tmp, "small_drift.jsonl")
        with open(tp_small_drift, "w", encoding="utf-8", newline="\n") as fh:
            for i in range(40):
                fh.write(json.dumps({"event": "v9_turn", "seq": i, "payload": "x" * 200}) + "\n")
        self.assertLessEqual(os.path.getsize(tp_small_drift), 64 * 1024)
        self.assertEqual(
            context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "transcriptPath": tp_small_drift, "workspacePaths": [self.repo]},
                now_ts=t0 + 100,
            ),
            {},
        )

        # 2) > 64 KB drifted file with 0 parsed model steps -> emits 0-token card ONCE, then {}
        tp_drift1 = os.path.join(self.tmp, "schema_drift_1.jsonl")
        with open(tp_drift1, "w", encoding="utf-8", newline="\n") as fh:
            for i in range(120):
                fh.write(json.dumps({"event": "v9_turn", "seq": i, "meta_tokens": 50000, "blob": "Z" * 600}) + "\n")
        self.assertGreater(os.path.getsize(tp_drift1), 64 * 1024)

        r_d1 = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "transcriptPath": tp_drift1, "workspacePaths": [self.repo]},
            now_ts=t0 + 110,
        )
        sm_d1 = r_d1["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm_d1["systemMessage"], "")
        self.assertIn("Transcript Schema Drift", sm_d1["metadata"]["user_markdown"])
        self.assertIn("0` model steps", sm_d1["metadata"]["user_markdown"])

        # Second invocation on same transcript -> debounced to {}
        self.assertEqual(
            context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "transcriptPath": tp_drift1, "workspacePaths": [self.repo]},
                now_ts=t0 + 115,
            ),
            {},
        )

        # Separate drifted transcript (> 64 KB) gets its own 1-shot card
        tp_drift2 = os.path.join(self.tmp, "schema_drift_2.jsonl")
        with open(tp_drift2, "w", encoding="utf-8", newline="\n") as fh:
            for i in range(120):
                fh.write(json.dumps({"event": "v9_turn", "seq": i, "blob": "W" * 600}) + "\n")
        r_d2 = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "transcriptPath": tp_drift2, "workspacePaths": [self.repo]},
            now_ts=t0 + 120,
        )
        self.assertEqual(r_d2["injectSteps"][0]["systemMessage"]["systemMessage"], "")
        self.assertIn("Transcript Schema Drift", r_d2["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

        # 3) Normal transcript that ALREADY parsed steps and later gets a >256 KB GENERIC tail -> NO false drift alarm
        tp_big_gen = os.path.join(self.tmp, "normal_then_big_generic.jsonl")
        _write_jsonl(tp_big_gen, [_make_step(1, t0 + 130, 3000, 40000)])
        self.assertEqual(
            context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "transcriptPath": tp_big_gen, "workspacePaths": [self.repo]},
                now_ts=t0 + 131,
            ),
            {},
        )
        with open(tp_big_gen, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"type": "GENERIC", "content": "G" * (300 * 1024)}) + "\n")
        self.assertEqual(
            context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "transcriptPath": tp_big_gen, "workspacePaths": [self.repo]},
                now_ts=t0 + 135,
            ),
            {},
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
