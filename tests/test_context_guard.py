#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Comprehensive regression suite for MemIR-MCP Context & Cache Guard, cm_read dedup & auto-checkpoint."""
from datetime import datetime, timedelta, timezone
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

import cm_helpers  # noqa: E402
import context_guard  # noqa: E402


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path, entries):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for ent in entries:
            fh.write(json.dumps(ent, ensure_ascii=False) + "\n")


def _make_step(step_index, ts, in_tok, cache_read, out_tok=200, tool_calls=None, cache_create=0):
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
    if cache_create:
        rec["cache_creation_tokens"] = cache_create
    return rec


def _make_repo(root, num_files=20):
    os.makedirs(os.path.join(root, "src"), exist_ok=True)
    for i in range(num_files):
        p = os.path.join(root, "src", "mod_%02d.py" % i)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(
                "def compute_item_%02d(x):\n"
                "    return x + %d\n\n" % (i, i)
            )
    big = os.path.join(root, "src", "big_module.py")
    with open(big, "w", encoding="utf-8", newline="\n") as fh:
        lines = ["# Big module for dedup testing\n"]
        for i in range(1, 120):
            lines.append("def helper_func_%03d(val):\n    return val * %d + %d\n" % (i, i, i + 1))
        fh.writelines(lines)
    return big


class TestContextGuardAndCache(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.state_dir = os.path.join(self.tmp, "guard_state")
        self.epoch_file = os.path.join(self.tmp, ".compact_epoch")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo, exist_ok=True)
        self.big_file = _make_repo(self.repo, num_files=20)
        self._saved_env = {
            k: os.environ.get(k)
            for k in (
                "CODEMODE_GUARD_STATE_DIR",
                "CODEMODE_HANDOFF_DIR",
                "CODEMODE_COMPACT_EPOCH_FILE",
                "CODEMODE_MODE",
                "CODEMODE_READONLY",
                "CODEMODE_ALWAYS_HUD",
                "CODEMODE_TTL_TOAST",
                "CODEMODE_CACHE_TTL_SECONDS",
                "CODEMODE_COLD_BREAKER_TOKENS",
                "CODEMODE_GUI_GATE_TOKENS",
            )
        }
        for k in self._saved_env:
            os.environ.pop(k, None)
        os.environ["CODEMODE_GUARD_STATE_DIR"] = self.state_dir
        os.environ["CODEMODE_HANDOFF_DIR"] = os.path.join(self.tmp, "handoffs")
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

    def test_01_effective_context_lazy_unwrap_and_10mb_tail_speed(self):
        tp = os.path.join(self.tmp, "big_transcript.jsonl")
        t0 = 1760000000.0
        # Write >10 MB of filler history followed by realistic Eager + Lazy steps
        filler = json.dumps({"step_index": 0, "type": "GENERIC", "content": "X" * 4000}) + "\n"
        with open(tp, "w", encoding="utf-8", newline="\n") as fh:
            for _ in range(2700):  # ~11 MB
                fh.write(filler)
            fh.write(
                json.dumps(
                    _make_step(
                        500,
                        t0,
                        in_tok=7800,
                        cache_read=369900,
                        cache_create=100,
                        tool_calls=[
                            {
                                "name": "call_mcp_tool",
                                "args": {
                                    "ServerName": '"code-mode"',
                                    "ToolName": '"cm_read"',
                                    "Arguments": '{"op":"slices","ranges":["src/a.py:1-10"]}',
                                },
                            },
                            {"name": "mcp_code-mode_py_exec", "args": {"code": "print(1)"}},
                        ],
                    )
                )
                + "\n"
            )
        size_mb = os.path.getsize(tp) / (1024 * 1024)
        self.assertGreaterEqual(size_mb, 10.0)

        # Warm OS page cache once, then measure median of 5 tail-reads (< 20 ms)
        parsed = context_guard.read_transcript_tail(tp)
        times_ms = []
        for _ in range(5):
            st_t = time.perf_counter()
            parsed = context_guard.read_transcript_tail(tp)
            times_ms.append((time.perf_counter() - st_t) * 1000.0)
        med_ms = sorted(times_ms)[len(times_ms) // 2]
        self.assertLess(med_ms, 20.0, "10MB tail-read exceeded 20ms: %.2fms" % med_ms)
        self.assertEqual(len(parsed["steps"]), 1)
        s = parsed["steps"][0]
        self.assertEqual(s["effective_context"], 7800 + 369900 + 100)
        self.assertEqual([tc["name"] for tc in s["tool_calls"]], ["cm_read", "py_exec"])
        self.assertEqual(s["tool_calls"][0]["args"].get("op"), "slices")

    def test_02_zero_double_cache_bust_and_post_compact_one_shot_restore(self):
        # v1.4.2: TTL is model-aware (Gemini/unknown 1800s). This scenario exercises the
        # legacy 300s cliff, so pin it explicitly instead of depending on user prefs.
        _old_ttl = os.environ.get("CODEMODE_CACHE_TTL_SECONDS")
        os.environ["CODEMODE_CACHE_TTL_SECONDS"] = "300"
        self.addCleanup(
            lambda: os.environ.pop("CODEMODE_CACHE_TTL_SECONDS", None)
            if _old_ttl is None
            else os.environ.__setitem__("CODEMODE_CACHE_TTL_SECONDS", _old_ttl)
        )
        tp = os.path.join(self.tmp, "cache_invariant.jsonl")
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(os.path.join(memir_dir, "tasks"), exist_ok=True)
        with open(os.path.join(memir_dir, "memory.ir"), "w", encoding="utf-8") as fh:
            fh.write("!RULE R1 Never break prefix cache\n!NEXT N1 Finish dedup tests\n")
        with open(os.path.join(memir_dir, "checkpoint.ir"), "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=2026-12-16T14:00:00Z branch=main\n@edited src/mod_00.py(2h)\n@verify ok exit=0 cmd=pytest\n")
        with open(os.path.join(memir_dir, "tasks", "worker_a.md"), "w", encoding="utf-8") as fh:
            fh.write("# Worker A spec\n")

        t0 = 1760000000.0
        payload = {"hookEventName": "PreInvocation", "transcriptPath": tp, "workspacePaths": [self.repo]}

        # 1) Normal low context -> {}
        _write_jsonl(tp, [_make_step(1, t0, 5000, 40000)])
        r0 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 5)
        self.assertEqual(r0, {})

        # 2) Cross 155K Warm Compact Zone -> user_markdown only, systemMessage MUST be ""
        _write_jsonl(tp, [_make_step(1, t0, 5000, 40000), _make_step(2, t0 + 10, 4000, 158000)])
        r1 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 15)
        sm1 = r1["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm1["systemMessage"], "")
        self.assertIn("Warm Compact Zone", sm1["metadata"]["user_markdown"])

        # Same tier repeat -> debounced ({})
        r1b = context_guard.handle_pre_invocation(payload, now_ts=t0 + 20)
        self.assertEqual(r1b, {})

        # 3) Cross 220K High Cache-Tax Zone + Cold-Cache Miss (cache_read == 0) -> systemMessage STILL ""
        _write_jsonl(tp, [_make_step(2, t0 + 10, 4000, 158000), _make_step(3, t0 + 30, 235000, 0)])
        r2 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 35)
        sm2 = r2["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm2["systemMessage"], "")
        self.assertIn("High Cache-Tax Zone", sm2["metadata"]["user_markdown"])
        self.assertIn("Cold-Cache Miss", sm2["metadata"]["user_markdown"])

        # 4) Idle >= 270s (< 300s cold breaker) TTL cliff at 235K -> systemMessage STILL ""
        _write_jsonl(tp, [_make_step(3, t0 + 30, 5000, 230000)])
        r3 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 315)
        sm3 = r3["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm3["systemMessage"], "")
        self.assertIn("Cache TTL Cliff", sm3["metadata"]["user_markdown"])

        # 5) Post-/compact drop (235K -> 55K): 1-shot systemMessage restore <= 1500B!
        _write_jsonl(tp, [_make_step(3, t0 + 30, 5000, 230000), _make_step(4, t0 + 340, 55000, 0)])
        r4 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 342)
        sm4 = r4["injectSteps"][0]["systemMessage"]
        self.assertNotEqual(sm4["systemMessage"], "")
        self.assertLessEqual(len(sm4["systemMessage"].encode("utf-8")), 1500)
        self.assertIn("!RULE R1", sm4["systemMessage"])
        self.assertIn("@edited src/mod_00.py(2h)", sm4["systemMessage"])
        self.assertIn(".memir/tasks/worker_a.md", sm4["systemMessage"])
        self.assertTrue(os.path.isfile(self.epoch_file))

        # 6) Very next invocation immediately returns to {} (systemMessage == "")
        r5 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 345)
        self.assertEqual(r5, {})

        # 7) Next step climbs past 155K again -> debounces were reset, fires Warm Compact Zone again with systemMessage == ""
        _write_jsonl(tp, [_make_step(4, t0 + 340, 55000, 0), _make_step(5, t0 + 360, 4000, 160000)])
        r6 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 362)
        sm6 = r6["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm6["systemMessage"], "")
        self.assertIn("Warm Compact Zone", sm6["metadata"]["user_markdown"])

    def test_03_pre_tool_use_swarm_ask_and_5x_batch_debounce(self):
        tp = os.path.join(self.tmp, "swarm.jsonl")
        t0 = 1760000000.0
        _write_jsonl(tp, [_make_step(10, t0, 5000, 180000)])  # 185K >= 170K

        # swarm_wait / read_board / status must NEVER be blocked
        for tool_name, args in (
            ("swarm_wait", {}),
            ("read_board", {}),
            ("post_message", {"message": "hi"}),
            ("swarm", {"action": "status"}),
            ("swarm", {"action": "kill", "name": "w1"}),
        ):
            r = context_guard.handle_pre_tool_use(
                {"hookEventName": "PreToolUse", "transcriptPath": tp, "toolCall": {"name": tool_name, "args": args}},
                now_ts=t0 + 5,
            )
            self.assertEqual(r, {}, "Should not gate %s %s" % (tool_name, args))

        # Parallel `swarm x5` batch: call #1 asks, calls #2..#5 auto-allow cleanly!
        swarm_payload = {
            "hookEventName": "PreToolUse",
            "transcriptPath": tp,
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "w1", "brief": "do task"}},
        }
        r_first = context_guard.handle_pre_tool_use(swarm_payload, now_ts=t0 + 10)
        self.assertEqual(r_first.get("decision"), "ask")
        self.assertIn("185.0K", r_first.get("reason", ""))
        for k in range(4):
            r_batch = context_guard.handle_pre_tool_use(swarm_payload, now_ts=t0 + 10 + k)
            self.assertEqual(r_batch, {}, "Batch swarm call #%d must debounce" % (k + 2))

        # After 95s on a new step, asks again
        _write_jsonl(tp, [_make_step(11, t0 + 105, 5000, 180000)])
        r_later = context_guard.handle_pre_tool_use(swarm_payload, now_ts=t0 + 110)
        self.assertEqual(r_later.get("decision"), "ask")

        # Cold-cache cliff: 130K + 300s idle also asks
        tp_cold = os.path.join(self.tmp, "swarm_cold.jsonl")
        _write_jsonl(tp_cold, [_make_step(1, t0, 5000, 125000)])
        r_cold = context_guard.handle_pre_tool_use(
            {
                "hookEventName": "PreToolUse",
                "transcriptPath": tp_cold,
                "toolCall": {"name": "swarm", "args": {"action": "add", "name": "w1"}},
            },
            now_ts=t0 + 300,
        )
        self.assertEqual(r_cold.get("decision"), "ask")
        self.assertIn("TTL", r_cold.get("reason", ""))

    def test_04_serial_reads_vs_parallel_reads_and_scattered_edits(self):
        tp = os.path.join(self.tmp, "streaks.jsonl")
        t0 = 1760000000.0
        payload = {"hookEventName": "PreInvocation", "transcriptPath": tp, "workspacePaths": [self.repo]}

        # Parallel read_file x5 across 4 steps -> MUST NOT trigger!
        par_steps = [
            _make_step(i, t0 + i, 2000, 50000, tool_calls=[{"name": "read_file", "args": {"Path": "f%d.py" % j}} for j in range(5)])
            for i in range(1, 5)
        ]
        _write_jsonl(tp, par_steps)
        self.assertEqual(context_guard.handle_pre_invocation(payload, now_ts=t0 + 10), {})

        # 4 consecutive single-read steps (mixing read_file + Lazy cm_read single slice) -> triggers ONCE (systemMessage == "")
        ser_steps = [
            _make_step(10, t0 + 10, 2000, 60000, tool_calls=[{"name": "read_file", "args": {"Path": "a.py"}}]),
            _make_step(11, t0 + 11, 2000, 62000, tool_calls=[{"name": "grep_search", "args": {"Query": "foo"}}]),
            _make_step(
                12,
                t0 + 12,
                2000,
                64000,
                tool_calls=[
                    {
                        "name": "call_mcp_tool",
                        "args": {"ServerName": '"code-mode"', "ToolName": '"cm_read"', "Arguments": '{"op":"slices","ranges":["a.py:1-10"]}'},
                    }
                ],
            ),
            _make_step(13, t0 + 13, 2000, 66000, tool_calls=[{"name": "read_file", "args": {"Path": "b.py"}}]),
        ]
        _write_jsonl(tp, ser_steps)
        r_ser = context_guard.handle_pre_invocation(payload, now_ts=t0 + 15)
        sm = r_ser["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm["systemMessage"], "")
        self.assertIn("Serial Read Streak", sm["metadata"]["user_markdown"])
        self.assertIn("cm_read", sm["metadata"]["user_markdown"])

        # Step 14 (within 12-step cooldown) -> debounced!
        ser_steps.append(_make_step(14, t0 + 16, 2000, 68000, tool_calls=[{"name": "read_file", "args": {"Path": "c.py"}}]))
        _write_jsonl(tp, ser_steps)
        self.assertEqual(context_guard.handle_pre_invocation(payload, now_ts=t0 + 17), {})

        # Tiny repo (<15 files) -> must NOT trigger serial-read warning
        tiny_repo = os.path.join(self.tmp, "tiny_repo")
        _make_repo(tiny_repo, num_files=4)
        tp_tiny = os.path.join(self.tmp, "tiny.jsonl")
        _write_jsonl(tp_tiny, ser_steps[:4])
        self.assertEqual(
            context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "transcriptPath": tp_tiny, "workspacePaths": [tiny_repo]},
                now_ts=t0 + 20,
            ),
            {},
        )

        # 3 consecutive single edit_file steps -> triggers in normal mode, silent in --readonly
        edit_steps = [
            _make_step(20 + i, t0 + 30 + i, 2000, 70000, tool_calls=[{"name": "edit_file", "args": {"Path": "a.py"}}])
            for i in range(3)
        ]
        tp_ed = os.path.join(self.tmp, "edits.jsonl")
        _write_jsonl(tp_ed, edit_steps)
        r_ed = context_guard.handle_pre_invocation(
            {"hookEventName": "PreInvocation", "transcriptPath": tp_ed, "workspacePaths": [self.repo]},
            now_ts=t0 + 35,
        )
        sm_ed = r_ed["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm_ed["systemMessage"], "")
        self.assertIn("Scattered `edit_file` Streak", sm_ed["metadata"]["user_markdown"])

        os.environ["CODEMODE_MODE"] = "readonly"
        tp_ed_ro = os.path.join(self.tmp, "edits_ro.jsonl")
        _write_jsonl(tp_ed_ro, edit_steps)
        self.assertEqual(
            context_guard.handle_pre_invocation(
                {"hookEventName": "PreInvocation", "transcriptPath": tp_ed_ro, "workspacePaths": [self.repo]},
                now_ts=t0 + 36,
            ),
            {},
        )

    def test_05_cm_read_dedup_auto_heal_invalidation_and_schema_bytes(self):
        # Verify exact helper count (27) and exact tool schema bytes (0-byte delta, each <= 1280B)
        self.assertEqual(len(cm_helpers.get_helpers()), 27)
        agents_path = os.path.join(BASE, "plugin", "rules", "AGENTS.md")
        agents_bytes = os.path.getsize(agents_path)
        self.assertLessEqual(agents_bytes, 6400, "AGENTS.md exceeds 6.4 KB: %d B" % agents_bytes)

        env = os.environ.copy()
        env["CODEMODE_COMPACT_EPOCH_FILE"] = self.epoch_file
        proc = subprocess.Popen(
            [sys.executable, "-u", os.path.join(BASE, "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            def rpc(rid, method, params=None):
                msg = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    msg["params"] = params
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    self.fail("server closed stdout: " + proc.stderr.read())
                return json.loads(line)

            rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
            tools = rpc(2, "tools/list")["result"]["tools"]
            sizes = {t["name"]: len(json.dumps(t, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) for t in tools}
            for nm, sz in sizes.items():
                self.assertLessEqual(sz, 1280, (nm, sz))
            # Ensure zero schema bloat (MemIR-MCP: cm_read=1236, py_exec=1138, py_reset=488 -> 2862B sum / 2866B JSON array)
            self.assertEqual(sizes, {"cm_read": 1236, "py_exec": 1138, "py_reset": 488})
            self.assertEqual(sum(sizes.values()), 2862)

            slice_args = {"op": "slices", "cwd": self.repo, "ranges": ["src/big_module.py:1-120"]}
            # Hit 1 -> FULL output (>= 1500B)
            t1 = rpc(3, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertGreaterEqual(len(t1.encode("utf-8")), 1500)
            self.assertIn("def helper_func_001", t1)

            # Hit 2 -> Compact unchanged stub (< 180B)
            t2 = rpc(4, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertLess(len(t2.encode("utf-8")), 180)
            self.assertTrue(t2.startswith("[cm_read unchanged | sha1="), t2)

            # Hit 3 (2nd consecutive hit) -> Auto-Heal returns FULL output immediately!
            t3 = rpc(5, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertEqual(t3, t1)

            # Hit 4 -> Stub again
            t4 = rpc(6, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertTrue(t4.startswith("[cm_read unchanged | sha1="), t4)

            # Edit file via py_exec apply_edits -> invalidates dedup immediately!
            ed_res = rpc(
                7,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {
                        "cwd": self.repo,
                        "code": 'apply_edits([{"path":"src/big_module.py","old":"return val * 1 + 2","new":"return val * 1 + 999"}])',
                    },
                },
            )
            self.assertFalse(ed_res["result"]["isError"], ed_res)
            t5 = rpc(8, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertIn("return val * 1 + 999", t5)
            self.assertFalse(t5.startswith("[cm_read unchanged"))

            # Bump .compact_epoch -> invalidates dedup so next identical call returns FULL!
            with open(self.epoch_file, "w", encoding="utf-8") as fh:
                fh.write("9999999.123\n")
            t6 = rpc(9, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertEqual(t6, t5)

            rpc(10, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            proc.wait(timeout=5)

        # Verify --workspace-root boundary: server NEVER reads .compact_epoch outside --workspace-root
        env_ws = os.environ.copy()
        env_ws["CODEMODE_COMPACT_EPOCH_FILE"] = self.epoch_file  # outside self.repo!
        proc_ws = subprocess.Popen(
            [sys.executable, "-u", os.path.join(BASE, "server.py"), "--workspace-root", self.repo],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env_ws,
        )
        try:
            def rpc_ws(rid, method, params=None):
                msg = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    msg["params"] = params
                proc_ws.stdin.write(json.dumps(msg) + "\n")
                proc_ws.stdin.flush()
                line = proc_ws.stdout.readline()
                if not line:
                    self.fail("ws server closed stdout: " + proc_ws.stderr.read())
                return json.loads(line)

            rpc_ws(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ws"}})
            r_ws1 = rpc_ws(2, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertGreaterEqual(len(r_ws1.encode("utf-8")), 1500)
            # Mutate external epoch file outside --workspace-root -> server MUST ignore it and still return dedup stub
            with open(self.epoch_file, "w", encoding="utf-8") as fh:
                fh.write("outside-workspace-ignored\n")
            r_ws2 = rpc_ws(3, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertTrue(r_ws2.startswith("[cm_read unchanged | sha1="), r_ws2)
            # 2nd-Hit Auto-Heal still works cleanly inside --workspace-root without external epoch file
            r_ws3 = rpc_ws(4, "tools/call", {"name": "cm_read", "arguments": slice_args})["result"]["content"][0]["text"]
            self.assertEqual(r_ws3, r_ws1)
        finally:
            for pipe in (proc_ws.stdin, proc_ws.stdout, proc_ws.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            proc_ws.wait(timeout=5)

    def test_06_readonly_zero_writes_checkpoint_secret_guard_and_handoff(self):
        # 1) --readonly mode: 0 files created on disk
        ro_repo = os.path.join(self.tmp, "ro_repo")
        _make_repo(ro_repo, num_files=3)
        os.environ["CODEMODE_MODE"] = "readonly"
        cm_helpers.run_checks([sys.executable + " -c \"print('ro-ok')\""], cwd=ro_repo)
        self.assertFalse(os.path.exists(os.path.join(ro_repo, ".memir", "checkpoint.ir")))
        os.environ.pop("CODEMODE_MODE", None)

        # 2) Normal mode: apply_edits + failing run_checks with secrets + .memir/tasks/ -> clean <=1200B ASCII checkpoint
        os.makedirs(os.path.join(self.repo, ".memir", "tasks"), exist_ok=True)
        with open(os.path.join(self.repo, ".memir", "tasks", "w1.md"), "w", encoding="utf-8") as fh:
            fh.write("# Task 1\n")
        res_ed = cm_helpers.apply_edits(
            [{"path": "src/mod_00.py", "old": "return x + 0", "new": "return x + 42"}],
            cwd=self.repo,
        )
        self.assertTrue(res_ed.ok, res_ed)
        # Failing check emitting a secret key & .env path -> must be redacted!
        cm_helpers.run_checks(
            [
                sys.executable
                + ' -c "import sys; print(\'ERROR api_key=sk-supersecretkey9999999999\'); print(\'FAIL in .env\'); sys.exit(1)"'
            ],
            cwd=self.repo,
        )
        ckpt_path = os.path.join(self.repo, ".memir", "checkpoint.ir")
        self.assertTrue(os.path.isfile(ckpt_path))
        with open(ckpt_path, "r", encoding="utf-8") as fh:
            ckpt_text = fh.read()
        self.assertLessEqual(len(ckpt_text.encode("utf-8")), 1200)
        self.assertIn("@ckpt ts=", ckpt_text)
        self.assertIn("@edited src/mod_00.py(1h)", ckpt_text)
        self.assertIn("@verify fail exit=1", ckpt_text)
        self.assertIn("@tasks .memir/tasks/w1.md", ckpt_text)
        self.assertNotIn("sk-supersecretkey9999999999", ckpt_text)
        self.assertNotIn(".env", ckpt_text)

        # 3) pack_handoff integrates checkpoint.ir cleanly
        ho = cm_helpers.pack_handoff("fix compute_item_00", root=self.repo, max_chars=6000)
        self.assertIn("@ckpt ts=", ho)
        self.assertIn("@edited src/mod_00.py(1h)", ho)
        self.assertIn("@verify fail exit=1", ho)

    def test_07_installer_hooks_doctor_and_clean_uninstall(self):
        fake_home = os.path.join(self.tmp, "fake_home")
        cfg_dir = os.path.join(fake_home, ".gemini", "config")
        os.makedirs(cfg_dir, exist_ok=True)
        # Pre-seed global hooks.json with another plugin's hook + stale code-mode hook
        global_hooks = os.path.join(cfg_dir, "hooks.json")
        with open(global_hooks, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "other-plugin": {"SessionStart": [{"type": "command", "command": "echo hi"}]},
                    "code-mode-context-guard": {"PreInvocation": []},
                },
                fh,
            )
        inst_env = os.environ.copy()
        inst_env["HOME"] = fake_home
        inst_env["USERPROFILE"] = fake_home
        inst_script = os.path.join(BASE, "install_antigravity.py")

        p_w = subprocess.run([sys.executable, "-u", inst_script, "--write", "--auto"], env=inst_env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_w.returncode, 0, p_w.stdout + p_w.stderr)

        p_dir = os.path.join(cfg_dir, "plugins", "code-mode")
        self.assertTrue(os.path.isfile(os.path.join(p_dir, "context_guard.py")))
        with open(os.path.join(p_dir, "hooks.json"), "r", encoding="utf-8") as fh:
            hdata = json.load(fh)
        self.assertIn("code-mode-snapshot", hdata)
        self.assertIn("code-mode-context-guard", hdata)
        self.assertIn("PreInvocation", hdata["code-mode-context-guard"])
        self.assertIn("PreToolUse", hdata["code-mode-context-guard"])
        self.assertIn("Stop", hdata["code-mode-context-guard"])
        self.assertIn("call_mcp_tool", hdata["code-mode-context-guard"]["PreToolUse"][0]["matcher"])

        p_doc = subprocess.run([sys.executable, "-u", inst_script, "--doctor"], env=inst_env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_doc.returncode, 0, p_doc.stdout + p_doc.stderr)
        self.assertIn("Doctor result: HEALTHY", p_doc.stdout)
        self.assertIn("Live ContextGuard PreInvocation hook", p_doc.stdout)

        p_un = subprocess.run([sys.executable, "-u", inst_script, "--uninstall"], env=inst_env, capture_output=True, text=True, timeout=25)
        self.assertEqual(p_un.returncode, 0, p_un.stdout + p_un.stderr)
        self.assertFalse(os.path.exists(p_dir))
        with open(global_hooks, "r", encoding="utf-8") as fh:
            gh_after = json.load(fh)
        self.assertIn("other-plugin", gh_after)
        self.assertNotIn("code-mode-context-guard", gh_after)

    def test_08_audit_regressions_double_fire_ws_branch_race_and_iso_ts(self):
        # 1) HIGH fix: <CONTEXT_SUMMARY> marker at step 10 (160K) -> restore ONCE; next step 11 (25K) MUST NOT double-fire!
        tp = os.path.join(self.tmp, "double_fire.jsonl")
        t0 = 1760000000.0
        payload = {"hookEventName": "PreInvocation", "transcriptPath": tp, "workspacePaths": [self.repo]}
        _write_jsonl(
            tp,
            [
                _make_step(10, t0, 5000, 155000),
                {"step_index": 11, "type": "USER_INPUT", "content": "<CONTEXT_SUMMARY>\ncompacted\n</CONTEXT_SUMMARY>"},
            ],
        )
        r_m1 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 5)
        self.assertNotEqual(r_m1["injectSteps"][0]["systemMessage"]["systemMessage"], "")

        # Now step 12 completes at 25K -> MUST NOT fire a second restore!
        _write_jsonl(
            tp,
            [
                _make_step(10, t0, 5000, 155000),
                {"step_index": 11, "type": "USER_INPUT", "content": "<CONTEXT_SUMMARY>\ncompacted\n</CONTEXT_SUMMARY>"},
                _make_step(12, t0 + 10, 25000, 0),
            ],
        )
        r_m2 = context_guard.handle_pre_invocation(payload, now_ts=t0 + 12)
        self.assertEqual(r_m2, {}, "Post-compact restore double-fired on next step: %r" % (r_m2,))

        # 2) MEDIUM fix: _read_git_branch_fast MUST NOT walk above ws_root
        outer = os.path.join(self.tmp, "outer_git")
        inner_ws = os.path.join(outer, "sub_ws")
        os.makedirs(os.path.join(outer, ".git"), exist_ok=True)
        os.makedirs(inner_ws, exist_ok=True)
        with open(os.path.join(outer, ".git", "HEAD"), "w", encoding="utf-8") as fh:
            fh.write("ref: refs/heads/secret-parent-branch\n")
        self.assertEqual(cm_helpers._read_git_branch_fast(inner_ws, ws_root=inner_ws), "")
        self.assertEqual(cm_helpers._read_git_branch_fast(inner_ws, ws_root=outer), "secret-parent-branch")

        # 3) MEDIUM fix: 5 concurrent PreToolUse OS subprocesses for parallel `swarm x5` -> EXACTLY 1 `ask`!
        tp_race = os.path.join(self.tmp, "swarm_race.jsonl")
        _write_jsonl(tp_race, [_make_step(20, t0, 5000, 185000)])
        hook_in = json.dumps(
            {
                "hookEventName": "PreToolUse",
                "transcriptPath": tp_race,
                "toolCall": {"name": "swarm", "args": {"action": "add", "name": "w"}},
            }
        )
        env_race = os.environ.copy()
        iso_home = os.path.join(self.tmp, "isolated_home")
        os.makedirs(iso_home, exist_ok=True)
        env_race["HOME"] = iso_home
        env_race["USERPROFILE"] = iso_home
        env_race["CODEMODE_GUARD_STATE_DIR"] = self.state_dir
        procs = [
            subprocess.Popen(
                [sys.executable, "-u", os.path.join(BASE, "context_guard.py"), "--event", "PreToolUse"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=env_race,
            )
            for _ in range(5)
        ]
        outs = []
        for p in procs:
            p.stdin.write(hook_in)
            p.stdin.close()
        for p in procs:
            out_s = p.stdout.read().strip()
            p.stdout.close()
            p.stderr.close()
            p.wait(timeout=10)
            outs.append(json.loads(out_s or "{}"))
        asks = [o for o in outs if o.get("decision") == "ask"]
        self.assertEqual(len(asks), 1, "Expected exactly 1 ask across 5 parallel hooks, got: %r" % (outs,))

        # 4) MEDIUM fix: RFC3339 nanosecond & 1-digit fractional timestamps parse cleanly on Python 3.8+
        ts_ns = context_guard._parse_iso_ts("2026-12-16T15:08:20.123456789Z")
        ts_1d = context_guard._parse_iso_ts("2026-12-16T15:08:20.5Z")
        self.assertIsNotNone(ts_ns)
        self.assertIsNotNone(ts_1d)
        self.assertAlmostEqual(ts_1d - ts_ns, 0.376544, places=3)

        # 5) LOW fix: `FILE=.env` & secret token lines filtered from checkpoint & handoff
        self.assertEqual(cm_helpers._ckpt_sanitize_line("FAILED FILE=.env:12"), "[redacted-path]")
        self.assertEqual(context_guard._sanitize_checkpoint_line("path:.env:8 failed"), "")
        ckpt_p = os.path.join(self.repo, ".memir", "checkpoint.ir")
        os.makedirs(os.path.dirname(ckpt_p), exist_ok=True)
        with open(ckpt_p, "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=2026-12-16T15:00:00Z\n@err token=sk-leakedmanualsecret12345678\n@err FILE=.env:5\n@edited src/mod_00.py(1h)\n")
        ho = cm_helpers.pack_handoff("check mod_00", root=self.repo, max_chars=6000)
        self.assertIn("@edited src/mod_00.py(1h)", ho)
        self.assertNotIn("sk-leakedmanualsecret12345678", ho)
        self.assertNotIn("FILE=.env", ho)

    def test_09_e2e_server_dedup_slices_and_handoff_ts_normalization(self):
        # Populate checkpoint.ir so handoff output is >= 1,500 B and contains @ckpt ts=...
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        with open(os.path.join(memir_dir, "memory.ir"), "w", encoding="utf-8") as fh:
            for i in range(12):
                fh.write("!RULE R%d Always keep stable deterministic output for module compute_item_%02d\n" % (i, i))
        ckpt_path = os.path.join(memir_dir, "checkpoint.ir")
        with open(ckpt_path, "w", encoding="utf-8") as fh:
            fh.write("@ckpt ts=2026-12-16T10:00:00Z branch=main\n@edited src/mod_00.py(1h)\n@verify ok exit=0 cmd=pytest\n")

        env = os.environ.copy()
        env["CODEMODE_COMPACT_EPOCH_FILE"] = self.epoch_file
        proc = subprocess.Popen(
            [sys.executable, "-u", os.path.join(BASE, "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            def rpc(rid, method, params=None):
                msg = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    msg["params"] = params
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    self.fail("server closed stdout: " + proc.stderr.read())
                return json.loads(line)

            from memir import host_policy as _hp

            init = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e"}})
            self.assertEqual(init["result"]["serverInfo"]["version"], _hp.get_version())

            # E2E 3 consecutive cm_read(op="slices") >= 1500B: 1=FULL, 2=STUB, 3=FULL (2nd-hit auto-heal)
            s_args = {"op": "slices", "cwd": self.repo, "ranges": ["src/big_module.py:1-120"]}
            s1 = rpc(2, "tools/call", {"name": "cm_read", "arguments": s_args})["result"]["content"][0]["text"]
            self.assertGreaterEqual(len(s1.encode("utf-8")), 1500)
            s2 = rpc(3, "tools/call", {"name": "cm_read", "arguments": s_args})["result"]["content"][0]["text"]
            self.assertLess(len(s2.encode("utf-8")), 180)
            self.assertTrue(s2.startswith("[cm_read unchanged | sha1="), s2)
            s3 = rpc(4, "tools/call", {"name": "cm_read", "arguments": s_args})["result"]["content"][0]["text"]
            self.assertEqual(s3, s1)

            # E2E handoff: dedup ignores volatile `@ckpt ts=<utc>` when content is unchanged
            h_args = {"op": "map", "cwd": self.repo, "pattern": "handoff:compute_item"}
            h1 = rpc(5, "tools/call", {"name": "cm_read", "arguments": h_args})["result"]["content"][0]["text"]
            self.assertGreaterEqual(len(h1.encode("utf-8")), 1500)
            self.assertIn("@ckpt ts=2026-12-16T10:00:00Z", h1)

            # Rewrite checkpoint with ONLY a newer timestamp -> dedup MUST still hit!
            with open(ckpt_path, "w", encoding="utf-8") as fh:
                fh.write("@ckpt ts=2026-12-16T10:00:09Z branch=main\n@edited src/mod_00.py(1h)\n@verify ok exit=0 cmd=pytest\n")
            h2 = rpc(6, "tools/call", {"name": "cm_read", "arguments": h_args})["result"]["content"][0]["text"]
            self.assertTrue(h2.startswith("[cm_read unchanged | sha1="), h2)

            # Rewrite checkpoint with a REAL change (@verify fail) -> MUST return fresh FULL output!
            with open(ckpt_path, "w", encoding="utf-8") as fh:
                fh.write("@ckpt ts=2026-12-16T10:00:15Z branch=main\n@edited src/mod_00.py(1h)\n@verify fail exit=1 cmd=pytest\n")
            h3 = rpc(7, "tools/call", {"name": "cm_read", "arguments": h_args})["result"]["content"][0]["text"]
            self.assertFalse(h3.startswith("[cm_read unchanged"), h3)
            self.assertIn("@verify fail exit=1", h3)

            # E2E cm_read(op="search") dedup (>= 1,500 B, deterministic multi-threaded rg sort): 1=FULL, 2=STUB, 3=FULL
            sr_args = {"op": "search", "cwd": self.repo, "patterns": ["def helper_func_", "count:compute_item_"]}
            sr1 = rpc(8, "tools/call", {"name": "cm_read", "arguments": sr_args})["result"]["content"][0]["text"]
            self.assertGreaterEqual(len(sr1.encode("utf-8")), 1500)
            sr2 = rpc(9, "tools/call", {"name": "cm_read", "arguments": sr_args})["result"]["content"][0]["text"]
            self.assertLess(len(sr2.encode("utf-8")), 180)
            self.assertTrue(sr2.startswith("[cm_read unchanged | sha1="), sr2)
            sr3 = rpc(10, "tools/call", {"name": "cm_read", "arguments": sr_args})["result"]["content"][0]["text"]
            self.assertEqual(sr3, sr1)
        finally:
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            proc.wait(timeout=5)

    def test_10_search_files_glob_single_walk_and_binary_512kb_skip(self):
        srepo = os.path.join(self.tmp, "search_repo")
        os.makedirs(os.path.join(srepo, "src", "components"), exist_ok=True)
        os.makedirs(os.path.join(srepo, "assets"), exist_ok=True)
        with open(os.path.join(srepo, "src", "App.tsx"), "w", encoding="utf-8") as fh:
            fh.write("// TODO_MARKER\nexport default function App() { return 'NEEDLE_SKIP_CHECK'; }\n// ref: file.tsx\n")
        with open(os.path.join(srepo, "src", "components", "Card.TSX"), "w", encoding="utf-8") as fh:
            fh.write("export const Card = () => 'EXPORT_TOKEN';\n")
        # Heavy / binary / minified / NUL files that MUST be skipped by search (but readable via slices)
        with open(os.path.join(srepo, "assets", "pic.png"), "wb") as fh:
            fh.write(b"NEEDLE_SKIP_CHECK\n")
        with open(os.path.join(srepo, "assets", "bundle.min.js"), "w", encoding="utf-8") as fh:
            fh.write("var x = 'NEEDLE_SKIP_CHECK';\n")
        with open(os.path.join(srepo, "assets", "blob.dat"), "wb") as fh:
            fh.write(b"\x00\x01NEEDLE_SKIP_CHECK\n")
        huge_path = os.path.join(srepo, "assets", "huge.txt")
        with open(huge_path, "w", encoding="utf-8") as fh:
            fh.write("NEEDLE_SKIP_CHECK\n" + ("A" * (600 * 1024)))

        # 1) files:*.tsx, files:**/*.tsx, files:?pp.tsx, invalid regex files:[broken -> glob without error!
        for sh in ("files:*.tsx", "files:**/*.tsx", "files:?pp.tsx", "files:[broken"):
            q = cm_helpers.parse_search_shorthand(sh)
            self.assertEqual(q["type"], "glob", (sh, q))
        # Valid regexes stay content regex (`files_with_matches`)
        for sh in ("files:TODO_MARKER", r"files:\.tsx$"):
            q = cm_helpers.parse_search_shorthand(sh)
            self.assertEqual(q["type"], "regex", (sh, q))
            self.assertEqual(q["output_mode"], "files_with_matches", (sh, q))

        # 2) Pure-Python fallback: verify single-walk per batch & skip >512KB / binary / .min.js / NUL
        old_dis = os.environ.get("CODEMODE_DISABLE_RG")
        os.environ["CODEMODE_DISABLE_RG"] = "1"
        walk_calls = [0]
        orig_walk = cm_helpers._walk_candidate_files

        def counting_walk(*a, **kw):
            walk_calls[0] += 1
            return orig_walk(*a, **kw)

        cm_helpers._walk_candidate_files = counting_walk
        try:
            qs = [
                cm_helpers.parse_search_shorthand("files:*.tsx"),
                cm_helpers.parse_search_shorthand("files:TODO_MARKER"),
                cm_helpers.parse_search_shorthand(r"files:\.tsx$"),
                cm_helpers.parse_search_shorthand("NEEDLE_SKIP_CHECK"),
                cm_helpers.parse_search_shorthand("EXPORT_TOKEN"),
            ]
            out = cm_helpers.batch_search(qs, cwd=srepo, max_chars=8800)
            self.assertEqual(walk_calls[0], 1, "Expected exactly 1 walk for entire pure-Python batch, got %d" % walk_calls[0])
            self.assertNotIn("[error]", out)
            self.assertIn("src/App.tsx", out)
            self.assertIn("src/components/Card.TSX", out)
            # Skipped files must never appear in NEEDLE_SKIP_CHECK matches
            self.assertNotIn("pic.png", out)
            self.assertNotIn("bundle.min.js", out)
            self.assertNotIn("blob.dat", out)
            self.assertNotIn("huge.txt", out)
        finally:
            cm_helpers._walk_candidate_files = orig_walk
            if old_dis is None:
                os.environ.pop("CODEMODE_DISABLE_RG", None)
            else:
                os.environ["CODEMODE_DISABLE_RG"] = old_dis

        # Direct slice read of huge.txt (>512KB) still works!
        sl = cm_helpers.read_slices([{"path": "assets/huge.txt", "start": 1, "end": 1}], root=srepo, enforce_root=True)
        self.assertIn("NEEDLE_SKIP_CHECK", sl)

        # 3) If rg is present on host, verify rg path also skips binary/.min.js/>512KB and handles files:*.tsx
        if cm_helpers._find_rg_bin():
            qs_rg = [
                cm_helpers.parse_search_shorthand("files:*.tsx"),
                cm_helpers.parse_search_shorthand("NEEDLE_SKIP_CHECK"),
            ]
            out_rg = cm_helpers.batch_search(qs_rg, cwd=srepo, max_chars=8800)
            self.assertNotIn("[error]", out_rg)
            self.assertIn("src/App.tsx", out_rg)
            self.assertIn("src/components/Card.TSX", out_rg)
            self.assertNotIn("pic.png", out_rg)
            self.assertNotIn("bundle.min.js", out_rg)
            self.assertNotIn("blob.dat", out_rg)
            self.assertNotIn("huge.txt", out_rg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
