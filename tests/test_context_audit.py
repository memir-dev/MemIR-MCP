#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Regression suite for context_audit.py and bundled MemIR-MCP plugin skills."""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import context_audit  # noqa: E402
import server  # noqa: E402


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestContextAuditAndPluginSkills(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cm_audit_")
        self.tmp = self._tmp.name
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "src"), exist_ok=True)
        os.makedirs(os.path.join(self.repo, ".memir"), exist_ok=True)

        with open(os.path.join(self.repo, "AGENTS.md"), "w", encoding="utf-8") as fh:
            fh.write("# Team Rules\nKeep edits atomic.\n")
        with open(os.path.join(self.repo, ".memir", "memory.ir"), "w", encoding="utf-8") as fh:
            fh.write("!RULE R1 Zero schema bloat\n")
        with open(os.path.join(self.repo, ".env"), "w", encoding="utf-8") as fh:
            fh.write("API_KEY=sk-topsecret999999999\n")

        # Monolith > 800 lines (> read_file line cap)
        big_body = "".join("def handler_%04d(x):\n    return x + %d\n" % (i, i) for i in range(460))
        with open(os.path.join(self.repo, "src", "monolith_engine.py"), "w", encoding="utf-8") as fh:
            fh.write(big_body)
        with open(os.path.join(self.repo, "src", "small_util.py"), "w", encoding="utf-8") as fh:
            fh.write("def clamp(v):\n    return max(0, v)\n")

    def tearDown(self):
        self._tmp.cleanup()

    def test_01_antigravity_transcript_file_hogs_spills_and_secret_redaction(self):
        tp = os.path.join(self.tmp, "transcript_full.jsonl")
        t0 = 1767000000.0
        big_file = os.path.join(self.repo, "src", "monolith_engine.py")
        small_file = os.path.join(self.repo, "src", "small_util.py")
        env_file = os.path.join(self.repo, ".env")

        entries = [
            {"type": "USER_INPUT", "content": "Audit monolith_engine and run pytest"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-2.5-pro",
                "created_at": _iso(t0),
                "input_tokens": 20000,
                "cache_read_tokens": 0,
                "output_tokens": 300,
                "tool_calls": [{"name": "read_file", "args": {"Path": big_file}}],
            },
            {"type": "GENERIC", "content": "A" * 24000},
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-2.5-pro",
                "created_at": _iso(t0 + 10),
                "input_tokens": 6500,
                "cache_read_tokens": 20000,
                "output_tokens": 250,
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": big_file}},
                    {"name": "read_file", "args": {"Path": env_file}},
                ],
            },
            {"type": "GENERIC", "content": "B" * 20000},
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-2.5-pro",
                "created_at": _iso(t0 + 20),
                "input_tokens": 5500,
                "cache_read_tokens": 160000,
                "output_tokens": 220,
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": big_file}},
                    {"name": "run_command", "args": {"CommandLine": "pytest -vv"}},
                ],
            },
            {"type": "GENERIC", "content": "C" * 30000},
            # Cold-cache miss step after 40m idle at >=100K
            {
                "step_index": 4,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-2.5-pro",
                "created_at": _iso(t0 + 2500),
                "input_tokens": 174000,
                "cache_read_tokens": 0,
                "output_tokens": 180,
                "tool_calls": [
                    {"name": "cm_read", "args": {"op": "slices", "ranges": [small_file + ":1-10"]}},
                ],
            },
            {"type": "GENERIC", "content": "def clamp(v): return max(0, v)"},
        ]
        with open(tp, "w", encoding="utf-8", newline="\n") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

        res = context_audit.audit_transcript(tp, ws_dir=self.repo, top_n=10, now_ts=t0 + 2560)
        self.assertIsNotNone(res)
        self.assertEqual(res["user_turns"], 1)
        self.assertEqual(res["model_steps"], 4)
        self.assertEqual(res["current_context"], 174000)
        self.assertEqual(res["cold_cache_miss_count"], 1)
        self.assertTrue(res["cache_state"].startswith("WARM"))

        hogs = res["top_file_hogs"]
        self.assertGreaterEqual(len(hogs), 2)
        self.assertEqual(hogs[0]["path"], "src/monolith_engine.py")
        self.assertEqual(hogs[0]["raw_reads"], 3)
        self.assertIn("read 3x via raw read_file", hogs[0]["advice"])

        all_paths = [h["path"] for h in hogs]
        self.assertNotIn(".env", all_paths)
        self.assertIn("[REDACTED_SECRET_FILE]", all_paths)

        tools = {t["tool"]: t for t in res["top_tool_hogs"]}
        self.assertIn("run_command", tools)
        self.assertGreaterEqual(tools["run_command"]["spills_over_8k"], 1)

    def test_02_claude_code_transcript_and_cli_json_zero_repo_writes(self):
        tp_cc = os.path.join(self.tmp, "claude_sess.jsonl")
        t0 = 1767001000.0
        entries = [
            {
                "type": "user",
                "timestamp": _iso(t0),
                "message": {"role": "user", "content": [{"type": "text", "text": "check monolith"}]},
            },
            {
                "type": "assistant",
                "timestamp": _iso(t0 + 5),
                "message": {
                    "model": "claude-sonnet-4-5",
                    "role": "assistant",
                    "usage": {
                        "input_tokens": 4000,
                        "cache_read_input_tokens": 130000,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 250,
                    },
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_01",
                            "name": "Read",
                            "input": {"file_path": os.path.join(self.repo, "src", "monolith_engine.py")},
                        }
                    ],
                },
            },
            {
                "type": "user",
                "timestamp": _iso(t0 + 6),
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "toolu_01", "content": "X" * 16000}
                    ],
                },
            },
        ]
        with open(tp_cc, "w", encoding="utf-8", newline="\n") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

        before_files = sorted(os.listdir(self.repo))
        isolated_env = dict(os.environ)
        isolated_env["HOME"] = self.tmp
        isolated_env["USERPROFILE"] = self.tmp
        isolated_env.pop("CODEMODE_CACHE_TTL_SECONDS", None)
        cp = subprocess.run(
            [
                sys.executable,
                "-u",
                os.path.join(BASE, "context_audit.py"),
                "--workspace",
                self.repo,
                "--transcript",
                tp_cc,
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=isolated_env,
            timeout=10,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(before_files, sorted(os.listdir(self.repo)))

        data = json.loads(cp.stdout)
        self.assertEqual(data["session"]["last_model"], "claude-sonnet-4-5")
        self.assertEqual(data["session"]["ttl_seconds"], 3600.0)
        self.assertEqual(data["session"]["top_file_hogs"][0]["path"], "src/monolith_engine.py")

        ws = data["workspace"]
        self.assertGreaterEqual(ws["resident_total_bytes"], 30)
        self.assertEqual(ws["heavy_repo_files"][0]["path"], "src/monolith_engine.py")
        self.assertTrue(ws["heavy_repo_files"][0]["exceeds_read_file_cap"])
        self.assertIn("cm_read(op='map'", ws["heavy_repo_files"][0]["recommended"])

    def test_03_bundled_plugin_skills_structure_and_zero_mcp_schema_delta(self):
        # Verify MCP schema remains strictly 2,866 B (+0 B delta)
        raw_tools = json.dumps(server.TOOLS, separators=(",", ":")).encode("utf-8")
        self.assertEqual(len(raw_tools), 2866)

        skills_root = os.path.join(BASE, "plugin", "skills")
        expected = ("codemode-audit", "codemode-setup", "codemode-handoff", "codemode-prompt")
        for sk in expected:
            sk_file = os.path.join(skills_root, sk, "SKILL.md")
            self.assertTrue(os.path.isfile(sk_file), "Missing SKILL.md for %s" % sk)
            with open(sk_file, "r", encoding="utf-8") as fh:
                txt = fh.read()
            self.assertTrue(txt.startswith("---\n"), "%s missing YAML frontmatter" % sk)
            parts = txt.split("---\n", 2)
            self.assertEqual(len(parts), 3)
            fm = parts[1]
            body = parts[2]
            self.assertIn("name: %s" % sk, fm)
            self.assertIn("description: ", fm)
            self.assertLess(len(body.splitlines()), 500)
            self.assertNotIn("\u2014", txt, "Em-dash found in %s" % sk)
            self.assertNotIn("\u2013", txt, "En-dash found in %s" % sk)
            if sk == "codemode-prompt":
                # Guard technical contracts against MemIR-MCP's real server.py & cm_helpers.py schemas
                self.assertIn("Trigger ONLY when", fm)
                self.assertNotIn("underspecified high-stakes", fm)
                self.assertIn("max_chars=6000", body)
                self.assertIn('cwd="<project_root>"', body)
                self.assertNotIn("max_tokens=", body)
                self.assertIn(".memir/tasks/<task-slug>.md", body)
                self.assertIn("Never write custom tags into `.memir/checkpoint.ir`", body)
                self.assertIn("[REDACTED]", body)
                self.assertIn("pure-ASCII", body)
                self.assertIn('op="outline"', body)

    def test_04_plugin_v1_manifest_ui_assets_and_skill_runner(self):
        plugin_root = os.path.join(BASE, "plugin")
        pjson_path = os.path.join(plugin_root, "plugin.json")
        self.assertTrue(os.path.isfile(pjson_path))
        with open(pjson_path, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)

        allowed_keys = {
            "$schema", "name", "displayName", "description", "version", "disabled",
            "logo", "suggestedPrompts", "skills", "author", "homepage", "repository",
            "license", "keywords", "extensions",
        }
        self.assertTrue(set(manifest.keys()).issubset(allowed_keys))
        self.assertTrue(str(manifest.get("$schema") or "").endswith("/schemas/v1/plugin.json"))
        self.assertRegex(manifest["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
        disp = manifest.get("displayName") or ""
        self.assertTrue(disp)
        self.assertFalse(disp.lower().endswith(("plugin", "-mcp", " mcp")))
        self.assertFalse(disp.lower().startswith(("antigravity", "gemini", "claude", "cursor")))
        desc = manifest.get("description") or ""
        self.assertGreaterEqual(len(desc), 110)
        self.assertLessEqual(len(desc), 170)

        prompts = manifest.get("suggestedPrompts")
        self.assertIsInstance(prompts, list)
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(isinstance(p, str) and p.strip() for p in prompts))

        logo_path = os.path.join(plugin_root, manifest.get("logo") or "")
        self.assertTrue(os.path.isfile(logo_path))
        with open(logo_path, "r", encoding="utf-8") as fh:
            svg_txt = fh.read()
        self.assertIn('width="256"', svg_txt)
        self.assertIn('height="256"', svg_txt)

        readme_path = os.path.join(plugin_root, "README.md")
        self.assertTrue(os.path.isfile(readme_path))
        with open(readme_path, "r", encoding="utf-8") as fh:
            readme_txt = fh.read()
        self.assertIn("/codemode-audit", readme_txt)

        # Skill-bundled scripts/run_audit.py executes cleanly with 0 repo writes
        runner = os.path.join(plugin_root, "skills", "codemode-audit", "scripts", "run_audit.py")
        self.assertTrue(os.path.isfile(runner))
        before = sorted(os.listdir(self.repo))
        cp = subprocess.run(
            [sys.executable, "-u", runner, "--workspace", self.repo, "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertEqual(before, sorted(os.listdir(self.repo)))
        parsed = json.loads(cp.stdout)
        self.assertEqual(parsed["workspace"]["heavy_repo_files"][0]["path"], "src/monolith_engine.py")

    def test_05_zero_token_pre_invocation_context_hog_cards(self):
        context_guard = context_audit.context_guard
        state_dir = os.path.join(self.tmp, "guard_state")
        epoch_file = os.path.join(self.tmp, ".compact_epoch")
        old_state = os.environ.get("CODEMODE_GUARD_STATE_DIR")
        old_epoch = os.environ.get("CODEMODE_COMPACT_EPOCH_FILE")
        os.environ["CODEMODE_GUARD_STATE_DIR"] = state_dir
        os.environ["CODEMODE_COMPACT_EPOCH_FILE"] = epoch_file
        try:
            t0 = 1767200000.0
            big_file = os.path.join(self.repo, "src", "monolith_engine.py")
            small_file = os.path.join(self.repo, "src", "small_util.py")
            env_file = os.path.join(self.repo, ".env")

            def _step(idx, ts, in_tok, cr_tok, tcs=None):
                return {
                    "step_index": idx,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(ts),
                    "input_tokens": in_tok,
                    "cache_read_tokens": cr_tok,
                    "output_tokens": 200,
                    "tool_calls": tcs or [],
                }

            # 1) Sudden single-step +22K file-read spike at >=80K -> 0-token Context Spike card (systemMessage == "")
            tp_spike = os.path.join(self.tmp, "hog_spike.jsonl")
            spike_steps = [
                _step(1, t0, 3000, 72000, [{"name": "read_file", "args": {"Path": big_file}}]),
                _step(2, t0 + 4, 3000, 94000, []),
            ]
            with open(tp_spike, "w", encoding="utf-8", newline="\n") as fh:
                for s in spike_steps:
                    fh.write(json.dumps(s) + "\n")
            payload_spike = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "transcriptPath": tp_spike,
                "workspacePaths": [self.repo],
            }
            r_sp = context_guard.handle_pre_invocation(payload_spike, now_ts=t0 + 6)
            sm_sp = r_sp["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm_sp["systemMessage"], "")
            self.assertIn("Context Spike", sm_sp["metadata"]["user_markdown"])
            self.assertIn("src/monolith_engine.py", sm_sp["metadata"]["user_markdown"])
            # Debounced on same step
            self.assertEqual(context_guard.handle_pre_invocation(payload_spike, now_ts=t0 + 8), {})

            # 2) Crossing >=120K with accumulated file hogs (no single +18K jump) + secret scrubbing
            tp_120 = os.path.join(self.tmp, "hog_120k.jsonl")
            steps_120 = [
                _step(1, t0, 3000, 95000, [{"name": "read_file", "args": {"Path": big_file}}]),
                _step(2, t0 + 3, 3000, 106000, [{"name": "read_file", "args": {"Path": big_file}}, {"name": "read_file", "args": {"Path": env_file}}]),
                _step(3, t0 + 6, 3000, 121000, [{"name": "cm_read", "args": {"op": "slices", "paths": [small_file]}}]),
                _step(4, t0 + 9, 3000, 124000, []),
            ]
            with open(tp_120, "w", encoding="utf-8", newline="\n") as fh:
                for s in steps_120:
                    fh.write(json.dumps(s) + "\n")
            payload_120 = {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "transcriptPath": tp_120,
                "workspacePaths": [self.repo],
            }
            r_120 = context_guard.handle_pre_invocation(payload_120, now_ts=t0 + 11)
            sm_120 = r_120["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm_120["systemMessage"], "")
            md_120 = sm_120["metadata"]["user_markdown"]
            self.assertIn("Context Audit", md_120)
            self.assertIn("src/monolith_engine.py", md_120)
            self.assertIn("2x `read_file`", md_120)
            self.assertNotIn(".env", md_120)
            self.assertIn("[REDACTED_SECRET_FILE]", md_120)
            # Subsequent 130K step is debounced
            steps_120.append(_step(5, t0 + 14, 3000, 127000, []))
            with open(tp_120, "w", encoding="utf-8", newline="\n") as fh:
                for s in steps_120:
                    fh.write(json.dumps(s) + "\n")
            self.assertEqual(context_guard.handle_pre_invocation(payload_120, now_ts=t0 + 16), {})

            # 3) Crossing >=155K Warm Compact Zone automatically attaches Top Context Hogs bullet (systemMessage == "")
            steps_120.append(_step(6, t0 + 18, 3000, 156000, []))
            with open(tp_120, "w", encoding="utf-8", newline="\n") as fh:
                for s in steps_120:
                    fh.write(json.dumps(s) + "\n")
            r_155 = context_guard.handle_pre_invocation(payload_120, now_ts=t0 + 20)
            sm_155 = r_155["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm_155["systemMessage"], "")
            md_155 = sm_155["metadata"]["user_markdown"]
            self.assertIn("Warm Compact Zone", md_155)
            self.assertIn("Top Context Hogs:", md_155)
            self.assertIn("src/monolith_engine.py", md_155)
        finally:
            if old_state is None:
                os.environ.pop("CODEMODE_GUARD_STATE_DIR", None)
            else:
                os.environ["CODEMODE_GUARD_STATE_DIR"] = old_state
            if old_epoch is None:
                os.environ.pop("CODEMODE_COMPACT_EPOCH_FILE", None)
            else:
                os.environ["CODEMODE_COMPACT_EPOCH_FILE"] = old_epoch

    def test_06_mcp_app_dashboard_server_and_html_export(self):
        import audit_app_server

        # 1) initialize advertises io.modelcontextprotocol/ui extension
        init_res = audit_app_server.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
        )["result"]
        ext = init_res["capabilities"]["extensions"]["io.modelcontextprotocol/ui"]
        self.assertIn("text/html;profile=mcp-app", ext["mimeTypes"])

        # 2) tools/list exposes context_audit with aux_pane + global entrypoints and ui:// resourceUri
        tools = audit_app_server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(len(tools), 1)
        t0 = tools[0]
        self.assertEqual(t0["name"], "context_audit")
        self.assertEqual(t0["_meta"]["ui"]["resourceUri"], "ui://code-mode/context-audit.html")
        ep_types = [e["type"] for e in t0["_meta"]["com.google.antigravity/ui"]["entrypoints"]]
        self.assertEqual(ep_types, ["aux_pane", "global"])

        # 3) resources/read returns self-contained HTML5 MCP App view with postMessage ui/initialize handshake
        r_read = audit_app_server.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "ui://code-mode/context-audit.html"}}
        )["result"]["contents"][0]
        self.assertEqual(r_read["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("ui/initialize", r_read["text"])
        self.assertIn("ui/notifications/initialized", r_read["text"])
        self.assertIn("ui/notifications/size-changed", r_read["text"])

        # 4) tools/call returns both plain-text Markdown and structuredContent with 0 repo writes
        before = sorted(os.listdir(self.repo))
        call_res = audit_app_server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "context_audit", "arguments": {"workspace": self.repo, "top": 5}},
            }
        )["result"]
        self.assertFalse(call_res["isError"])
        self.assertIn("MemIR-MCP Context & Quota Audit", call_res["content"][0]["text"])
        self.assertEqual(
            call_res["structuredContent"]["workspace"]["heavy_repo_files"][0]["path"],
            "src/monolith_engine.py",
        )
        self.assertEqual(before, sorted(os.listdir(self.repo)))

        # 5) context_audit.py --html - outputs valid dashboard HTML with 0 repo writes
        cp_html = subprocess.run(
            [sys.executable, "-u", os.path.join(BASE, "context_audit.py"), "--workspace", self.repo, "--html", "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(cp_html.returncode, 0, cp_html.stderr)
        self.assertIn("MemIR Context Audit", cp_html.stdout)
        self.assertIn("Auto 4s: ON", cp_html.stdout)
        self.assertIn("Pin Tab", cp_html.stdout)
        self.assertIn("src/monolith_engine.py", cp_html.stdout)
        self.assertEqual(before, sorted(os.listdir(self.repo)))

    def test_07_always_on_zero_token_hud_mode(self):
        context_guard = context_audit.context_guard
        state_dir = os.path.join(self.tmp, "hud_state")
        old_state = os.environ.get("CODEMODE_GUARD_STATE_DIR")
        old_hud = os.environ.get("CODEMODE_ALWAYS_HUD")
        os.environ["CODEMODE_GUARD_STATE_DIR"] = state_dir
        os.environ["CODEMODE_ALWAYS_HUD"] = "1"
        try:
            t0 = 1767300000.0
            tp = os.path.join(self.tmp, "hud.jsonl")
            big_file = os.path.join(self.repo, "src", "monolith_engine.py")
            steps = [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0),
                    "input_tokens": 2000,
                    "cache_read_tokens": 30000,
                    "output_tokens": 150,
                    "tool_calls": [{"name": "read_file", "args": {"Path": big_file}}],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + 4),
                    "input_tokens": 2000,
                    "cache_read_tokens": 36000,
                    "output_tokens": 150,
                    "tool_calls": [],
                },
            ]
            with open(tp, "w", encoding="utf-8", newline="\n") as fh:
                for s in steps:
                    fh.write(json.dumps(s) + "\n")

            # Turn start (invocationNum == 0) at 38K (< 120K) -> Always-On HUD renders with systemMessage == ""!
            r_turn = context_guard.handle_pre_invocation(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "transcriptPath": tp,
                    "workspacePaths": [self.repo],
                },
                now_ts=t0 + 10,
            )
            sm = r_turn["injectSteps"][0]["systemMessage"]
            self.assertEqual(sm["systemMessage"], "")
            md = sm["metadata"]["user_markdown"]
            self.assertIn("[MemIR HUD]", md)
            self.assertIn("38.0K", md)
            self.assertIn("WARM", md)
            self.assertIn("src/monolith_engine.py", md)

            # Mid-turn small step (invocationNum == 1, < +10K delta) -> stays quiet so tool loops don't spam
            r_mid = context_guard.handle_pre_invocation(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 1,
                    "transcriptPath": tp,
                    "workspacePaths": [self.repo],
                },
                now_ts=t0 + 12,
            )
            self.assertEqual(r_mid, {})
        finally:
            if old_state is None:
                os.environ.pop("CODEMODE_GUARD_STATE_DIR", None)
            else:
                os.environ["CODEMODE_GUARD_STATE_DIR"] = old_state
            if old_hud is None:
                os.environ.pop("CODEMODE_ALWAYS_HUD", None)
            else:
                os.environ["CODEMODE_ALWAYS_HUD"] = old_hud

    def test_08_stale_checkpoint_expiry_clean_handoff_slice_and_backup_sql_filter(self):
        context_guard = context_audit.context_guard
        memir_dir = os.path.join(self.repo, ".memir")
        tasks_dir = os.path.join(memir_dir, "tasks")
        os.makedirs(tasks_dir, exist_ok=True)
        with open(os.path.join(tasks_dir, "active-spec.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# active task spec\n")

        # 1) Stale checkpoint.ir (>6h old mtime + old @ckpt) must NOT leak @ckpt/@edited/@verify
        now_ts = context_guard._parse_iso_ts("2026-12-24T12:00:00Z")
        stale_ts = context_guard._parse_iso_ts("2026-12-16T08:00:00Z")
        ckpt_path = os.path.join(memir_dir, "checkpoint.ir")
        stale_ckpt = (
            "@ckpt 2026-12-16T08:00:00Z branch=main\n"
            "@edited old_stale_file.js\n"
            "@verify node --test tests/cutscene-config.test.cjs [PASS]\n"
            "@tasks .memir/tasks/active-spec.md\n"
        )
        with open(ckpt_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(stale_ckpt)
        os.utime(ckpt_path, (stale_ts, stale_ts))

        restore_stale = context_guard._build_post_compact_restore(self.repo, now_ts=now_ts)
        self.assertNotIn("old_stale_file.js", restore_stale)
        self.assertNotIn("cutscene-config.test.cjs", restore_stale)
        self.assertIn(".memir/tasks/active-spec.md", restore_stale)

        ho_stale = context_guard.build_session_handoff(
            {"user_prompts": ["Fix auth bug"], "last_assistant_text": "Done."},
            ws_dir=self.repo,
            eff=150000,
            now_ts=now_ts,
        )
        self.assertNotIn("old_stale_file.js", ho_stale)
        self.assertNotIn("cutscene-config.test.cjs", ho_stale)
        self.assertIn(".memir/tasks/active-spec.md", ho_stale)

        # 2) Fresh checkpoint.ir (1h old) IS preserved
        fresh_ts = context_guard._parse_iso_ts("2026-12-24T11:00:00Z")
        fresh_ckpt = (
            "@ckpt 2026-12-24T11:00:00Z branch=main\n"
            "@edited fresh_active.py\n"
            "@verify pytest tests/test_fresh.py [PASS]\n"
        )
        with open(ckpt_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(fresh_ckpt)
        os.utime(ckpt_path, (fresh_ts, fresh_ts))

        restore_fresh = context_guard._build_post_compact_restore(self.repo, now_ts=now_ts)
        self.assertIn("fresh_active.py", restore_fresh)
        self.assertIn("test_fresh.py", restore_fresh)

        # 3) Clean UTF-8 boundary slicing avoids mid-word/mid-markdown cuts like `**V8`
        long_outcome = "\n".join(
            [
                "Line %02d: Verified authentication token refresh and cache warm path cleanly." % i
                for i in range(1, 35)
            ]
            + ["**V8EngineFinalMarkerThatMustNotBeHalfCut** extra trailing words here."]
        )
        ho_cut = context_guard.build_session_handoff(
            {"user_prompts": ["Continue audit"], "last_assistant_text": long_outcome},
            ws_dir=self.repo,
            eff=160000,
            now_ts=now_ts,
            max_bytes=900,
        )
        self.assertLessEqual(len(ho_cut.encode("utf-8")), 900)
        self.assertNotIn("**V8", ho_cut)
        last_line = ho_cut.strip().splitlines()[-1]
        self.assertFalse(last_line.endswith("**V"))

        # 4) context_audit.py excludes backups/*.sql and root *.sql dumps from heavy_repo_files
        backups_dir = os.path.join(self.repo, "backups")
        os.makedirs(backups_dir, exist_ok=True)
        with open(os.path.join(backups_dir, "backup_20261224.sql"), "w", encoding="utf-8") as fh:
            fh.write("INSERT INTO logs VALUES (1, 'payload');\n" * 6000)
        with open(os.path.join(self.repo, "dump.sql"), "w", encoding="utf-8") as fh:
            fh.write("INSERT INTO users VALUES (1, 'alice');\n" * 4000)

        ws = context_audit.audit_workspace(self.repo, top_n=10)
        heavy_paths = [f["path"] for f in ws["heavy_repo_files"]]
        self.assertNotIn("backups/backup_20261224.sql", heavy_paths)
        self.assertNotIn("dump.sql", heavy_paths)
        self.assertEqual(heavy_paths[0], "src/monolith_engine.py")

    def test_09_btw_side_thread_handoff_protection_and_guard_state_gc(self):
        context_guard = context_audit.context_guard
        state_dir = os.path.join(self.tmp, "gc_guard_state")
        os.makedirs(state_dir, exist_ok=True)
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        old_state = os.environ.get("CODEMODE_GUARD_STATE_DIR")
        old_toast = os.environ.get("CODEMODE_TTL_TOAST")
        os.environ["CODEMODE_GUARD_STATE_DIR"] = state_dir
        os.environ["CODEMODE_TTL_TOAST"] = "0"
        try:
            t0 = 1767400000.0
            # 1) Main 220K session writes session_handoff.ir on Stop
            tp_main = os.path.join(self.tmp, "main_work.jsonl")
            main_entries = [
                {"type": "USER_INPUT", "content": "Refactor ProblemManager.tsx Contest scoring pipeline"},
                {
                    "step_index": 12,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0),
                    "input_tokens": 5000,
                    "cache_read_tokens": 215000,
                    "output_tokens": 400,
                    "text": "MAIN_SESSION_OUTCOME: Refactored ProblemManager scoring and verified unit tests.",
                    "tool_calls": [],
                },
            ]
            with open(tp_main, "w", encoding="utf-8", newline="\n") as fh:
                for e in main_entries:
                    fh.write(json.dumps(e) + "\n")
            context_guard.handle_stop({"transcriptPath": tp_main, "workspacePaths": [self.repo]}, now_ts=t0 + 5)

            ho_path = os.path.join(memir_dir, "session_handoff.ir")
            with open(ho_path, "r", encoding="utf-8") as fh:
                ho_main = fh.read()
            self.assertIn("MAIN_SESSION_OUTCOME", ho_main)

            # 2a) Explicit `/btw` query MUST NOT overwrite main session_handoff.ir
            tp_btw = os.path.join(self.tmp, "btw_thread.jsonl")
            btw_entries = [
                {"type": "USER_INPUT", "content": "/btw danh gia thang than MemIR-MCP"},
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + 30),
                    "input_tokens": 4000,
                    "cache_read_tokens": 190000,
                    "output_tokens": 300,
                    "text": "BTW_SIDE_REVIEW_SHOULD_NOT_OVERWRITE",
                    "tool_calls": [],
                },
            ]
            with open(tp_btw, "w", encoding="utf-8", newline="\n") as fh:
                for e in btw_entries:
                    fh.write(json.dumps(e) + "\n")
            context_guard.handle_stop({"transcriptPath": tp_btw, "workspacePaths": [self.repo]}, now_ts=t0 + 35)

            # 2b) Stripped 1-turn lightweight side chat (22K, 1 step, different transcript) ALSO must NOT clobber 220K main handoff
            tp_side = os.path.join(self.tmp, "ephemeral_side.jsonl")
            side_entries = [
                {"type": "USER_INPUT", "content": "Quick question about regex syntax"},
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + 60),
                    "input_tokens": 2000,
                    "cache_read_tokens": 20000,
                    "output_tokens": 150,
                    "text": "EPHEMERAL_SIDE_ANSWER_SHOULD_NOT_CLOBBER",
                    "tool_calls": [],
                },
            ]
            with open(tp_side, "w", encoding="utf-8", newline="\n") as fh:
                for e in side_entries:
                    fh.write(json.dumps(e) + "\n")
            context_guard.handle_stop({"transcriptPath": tp_side, "workspacePaths": [self.repo]}, now_ts=t0 + 65)

            with open(ho_path, "r", encoding="utf-8") as fh:
                ho_after_side = fh.read()
            self.assertIn("MAIN_SESSION_OUTCOME", ho_after_side)
            self.assertNotIn("BTW_SIDE_REVIEW_SHOULD_NOT_OVERWRITE", ho_after_side)
            self.assertNotIn("EPHEMERAL_SIDE_ANSWER_SHOULD_NOT_CLOBBER", ho_after_side)

            # 3) Same main session (`tp_main`) continuing post-/compact at 28K DOES update its own handoff
            post_compact_entries = [
                {"type": "USER_INPUT", "content": "Wire JudgeSettings IPC handler next"},
                {
                    "step_index": 13,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + 120),
                    "input_tokens": 3000,
                    "cache_read_tokens": 25000,
                    "output_tokens": 250,
                    "text": "MAIN_POST_COMPACT_UPDATED_OUTCOME",
                    "tool_calls": [],
                },
            ]
            with open(tp_main, "w", encoding="utf-8", newline="\n") as fh:
                for e in post_compact_entries:
                    fh.write(json.dumps(e) + "\n")
            context_guard.handle_stop({"transcriptPath": tp_main, "workspacePaths": [self.repo]}, now_ts=t0 + 125)
            with open(ho_path, "r", encoding="utf-8") as fh:
                ho_same_sid = fh.read()
            self.assertIn("MAIN_POST_COMPACT_UPDATED_OUTCOME", ho_same_sid)

            # 4) `.guard_state/` GC removes >48h stale states, orphan `.tmp.*` files, and caps to <=16 JSON states
            orphan_tmp = os.path.join(state_dir, "cm_ctx_guard_deadbeef.json.tmp.9999.1")
            with open(orphan_tmp, "w", encoding="utf-8") as fh:
                fh.write("{}")
            os.utime(orphan_tmp, (t0 - 300, t0 - 300))

            for i in range(24):
                sp = os.path.join(state_dir, "cm_ctx_guard_%016x.json" % i)
                with open(sp, "w", encoding="utf-8") as fh:
                    fh.write("{}\n")
                mt = (t0 - 60 * 3600) if i < 5 else (t0 - (24 - i) * 60)
                os.utime(sp, (mt, mt))

            context_guard.prune_stale_guard_state(state_dir, now_ts=t0 + 200)
            remaining = [fn for fn in os.listdir(state_dir) if fn.startswith("cm_ctx_guard_") and fn.endswith(".json")]
            self.assertFalse(os.path.exists(orphan_tmp))
            self.assertLessEqual(len(remaining), 16)
            self.assertNotIn("cm_ctx_guard_%016x.json" % 0, remaining)
        finally:
            if old_state is None:
                os.environ.pop("CODEMODE_GUARD_STATE_DIR", None)
            else:
                os.environ["CODEMODE_GUARD_STATE_DIR"] = old_state
            if old_toast is None:
                os.environ.pop("CODEMODE_TTL_TOAST", None)
            else:
                os.environ["CODEMODE_TTL_TOAST"] = old_toast

    def test_10_source_vs_data_split_write_edit_attribution_and_rule_slice_cap(self):
        import install_agents

        # --- D9: Split Source vs Data tables (test-data never crowds out or masquerades as source monoliths) ---
        inp_dir = os.path.join(self.repo, "tests", "input")
        tc_dir = os.path.join(self.repo, "data", "testcases")
        os.makedirs(inp_dir, exist_ok=True)
        os.makedirs(tc_dir, exist_ok=True)

        # Create 26 huge .txt / .json data fixtures (>100 KB each) that exceed src/monolith_engine.py (~23 KB)
        for i in range(26):
            with open(os.path.join(inp_dir, "case_%02d.txt" % i), "w", encoding="utf-8") as fh:
                fh.write(("input_row_%02d " % i + "1234567890 " * 8 + "\n") * 1200)
        with open(os.path.join(tc_dir, "big_fixture.json"), "w", encoding="utf-8") as fh:
            fh.write('{\n' + ',\n'.join('  "item_%04d": "%s"' % (i, "X" * 90) for i in range(1600)) + '\n}\n')
        with open(os.path.join(self.repo, "src", "worker.ts"), "w", encoding="utf-8") as fh:
            fh.write("".join("export function step_%03d(n: number): number { return n + %d; }\n" % (i, i) for i in range(250)))

        ws = context_audit.audit_workspace(self.repo, top_n=10)
        src_paths = [f["path"] for f in ws["heavy_repo_files"]]
        data_paths = [f["path"] for f in ws["heavy_data_files"]]
        self.assertIn("src/monolith_engine.py", src_paths)
        self.assertIn("src/worker.ts", src_paths)
        self.assertTrue(all(f["category"] == "source" for f in ws["heavy_repo_files"]))
        self.assertFalse(any(p.endswith((".txt", ".json")) for p in src_paths), src_paths)
        self.assertIn("data/testcases/big_fixture.json", data_paths)
        self.assertTrue(any(p.startswith("tests/input/case_") and p.endswith(".txt") for p in data_paths))
        self.assertTrue(all(f["category"] == "data" for f in ws["heavy_data_files"]))
        self.assertTrue(all("cm_read(op='map'" not in f["recommended"] for f in ws["heavy_data_files"]))

        recs = context_audit._build_recommendations(None, ws)
        md = context_audit.format_markdown_report(None, "", ws, recs)
        self.assertIn("Largest Source Files (Raw-Read Risk)", md)
        self.assertIn("Largest Data / Fixture Files (Non-Source)", md)
        src_sec, data_sec = md.split("Largest Data / Fixture Files (Non-Source)", 1)
        self.assertIn("src/monolith_engine.py", src_sec)
        self.assertNotIn("big_fixture.json", src_sec)
        self.assertIn("big_fixture.json", data_sec)

        html = context_audit.render_dashboard_html({"session": None, "workspace": ws, "recommendations": recs})
        self.assertIn("Largest Data / Fixture Files (Non-Source)", html)
        self.assertIn("data/testcases/big_fixture.json", html)

        # --- D10: Write/edit tools attribute only tool payload bytes, NEVER full reasoning+input step delta ---
        tp = os.path.join(self.tmp, "write_attrib.jsonl")
        t0 = 1767500000.0
        tiny_cfg = os.path.join(self.repo, "src", "tiny_cfg.py")
        small_util = os.path.join(self.repo, "src", "small_util.py")
        big_file = os.path.join(self.repo, "src", "monolith_engine.py")

        entries = [
            {"type": "USER_INPUT", "content": "Update tiny_cfg and edit small_util"},
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "created_at": _iso(t0),
                "input_tokens": 2000,
                "cache_read_tokens": 50000,
                "output_tokens": 600,
                "tool_calls": [
                    {"name": "write_file", "args": {"Path": tiny_cfg, "Content": "DEBUG = True\n"}},
                ],
            },
            {"type": "GENERIC", "content": "Wrote 13 bytes to tiny_cfg.py"},
            # Huge +14.6K step delta (model reasoning/input) after an 85 B write_file!
            {
                "step_index": 2,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "created_at": _iso(t0 + 10),
                "input_tokens": 14600,
                "cache_read_tokens": 52000,
                "output_tokens": 500,
                "tool_calls": [
                    {"name": "edit_file", "args": {"Path": small_util, "Target": "max(0, v)", "Replacement": "max(1, v)"}},
                ],
            },
            {"type": "GENERIC", "content": "Applied 1 edit"},
            # Huge +12K step delta after tiny edit_file, followed by parallel read_file + write_file
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "created_at": _iso(t0 + 20),
                "input_tokens": 12000,
                "cache_read_tokens": 66600,
                "output_tokens": 400,
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": big_file}},
                    {"name": "write_file", "args": {"Path": tiny_cfg, "Content": "DEBUG = False\n"}},
                ],
            },
            {"type": "GENERIC", "content": "R" * 24000},
            {
                "step_index": 4,
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-medium",
                "created_at": _iso(t0 + 30),
                "input_tokens": 7000,
                "cache_read_tokens": 78600,
                "output_tokens": 200,
                "tool_calls": [],
            },
        ]
        with open(tp, "w", encoding="utf-8", newline="\n") as fh:
            for e in entries:
                fh.write(json.dumps(e) + "\n")

        res = context_audit.audit_transcript(tp, ws_dir=self.repo, top_n=10, now_ts=t0 + 40)
        by_file = {h["path"]: h for h in res["top_file_hogs"]}
        by_tool = {t["tool"]: t for t in res["top_tool_hogs"]}
        self.assertEqual(res["top_file_hogs"][0]["path"], "src/monolith_engine.py")
        self.assertGreater(by_file["src/monolith_engine.py"]["attributed_tokens"], 5000)
        self.assertLess(by_file["src/tiny_cfg.py"]["attributed_tokens"], 200)
        self.assertLess(by_file["src/small_util.py"]["attributed_tokens"], 200)
        self.assertLess(by_tool["write_file"]["attributed_tokens"], 200)
        self.assertLess(by_tool["edit_file"]["attributed_tokens"], 200)

        # Also verify context_guard's in-memory hog attribution matches D10
        parsed_tail = context_audit.context_guard.read_transcript_tail(tp)
        guard_hogs = {
            h["path"]: h
            for h in context_audit.context_guard.summarize_recent_file_hogs(
                parsed_tail["steps"], ws_dir=self.repo, top_n=5
            )["top_files"]
        }
        self.assertLess(guard_hogs["src/tiny_cfg.py"]["attributed_tokens"], 200)
        self.assertLess(guard_hogs["src/small_util.py"]["attributed_tokens"], 200)
        self.assertGreater(guard_hogs["src/monolith_engine.py"]["attributed_tokens"], 5000)

        # --- D11: AGENTS.md (<= 6,400 B) and install_agents rule templates recommend slices max_chars=9000 ---
        agents_path = os.path.join(BASE, "plugin", "rules", "AGENTS.md")
        with open(agents_path, "r", encoding="utf-8") as fh:
            agents_txt = fh.read()
        self.assertLessEqual(len(agents_txt.encode("utf-8")), 6400)
        self.assertIn("max_chars=9000", agents_txt)
        self.assertNotIn("max_chars=16000", agents_txt)

        for mode in ("split", "readonly"):
            tpl = install_agents.build_rules_block("claude-code", mode=mode)
            self.assertIn("max_chars=9000", tpl)
            self.assertNotIn("max_chars=24000", tpl)
            self.assertNotIn("max_chars=16000", tpl)

    def test_11_cross_host_plugin_manifests_agentskills_frontmatter_and_dashboard_craft(self):
        with open(os.path.join(BASE, "plugin", "plugin.json"), "r", encoding="utf-8") as fh:
            canonical_version = json.load(fh)["version"]

        # 1) All 6 root/host plugin & marketplace manifests parse cleanly, share one version, and point to existing paths
        plugin_manifests = [
            "plugin.json",
            os.path.join(".claude-plugin", "plugin.json"),
            os.path.join(".codex-plugin", "plugin.json"),
            os.path.join(".cursor-plugin", "plugin.json"),
        ]
        for rel in plugin_manifests:
            full = os.path.join(BASE, rel)
            self.assertTrue(os.path.isfile(full), "Missing manifest: %s" % rel)
            with open(full, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.assertEqual(data.get("version"), canonical_version, rel)
            self.assertEqual(data.get("license"), "MIT", rel)
            skills_rel = data.get("skills")
            self.assertEqual(skills_rel, "./plugin/skills", rel)
            self.assertTrue(os.path.isdir(os.path.join(BASE, skills_rel.lstrip("./"))), rel)
            if rel == "plugin.json":
                self.assertTrue(os.path.isfile(os.path.join(BASE, data["logo"])))

        with open(os.path.join(BASE, ".claude-plugin", "marketplace.json"), "r", encoding="utf-8") as fh:
            cl_mp = json.load(fh)
        self.assertEqual(cl_mp["metadata"]["version"], canonical_version)
        self.assertEqual(cl_mp["plugins"][0]["version"], canonical_version)
        self.assertEqual(cl_mp["plugins"][0]["source"], "./")

        with open(os.path.join(BASE, ".agents", "plugins", "marketplace.json"), "r", encoding="utf-8") as fh:
            cx_mp = json.load(fh)
        self.assertEqual(cx_mp["plugins"][0]["version"], canonical_version)
        self.assertEqual(cx_mp["plugins"][0]["source"]["path"], "./")

        # 2) All 4 bundled SKILL.md files carry agentskills.io license + metadata and zero typo regressions
        skills_root = os.path.join(BASE, "plugin", "skills")
        for sk in ("codemode-audit", "codemode-setup", "codemode-handoff", "codemode-prompt"):
            with open(os.path.join(skills_root, sk, "SKILL.md"), "r", encoding="utf-8") as fh:
                txt = fh.read()
            fm = txt.split("---\n", 2)[1]
            self.assertIn("license: MIT", fm, sk)
            self.assertIn("author: memir-dev", fm, sk)
            self.assertIn('version: "%s"' % canonical_version, fm, sk)
            if sk == "codemode-setup":
                self.assertNotIn("install_antigravity.py --agent", txt)
                self.assertIn("install_agents.py --agent claude-code --write --sandbox", txt)
            if sk == "codemode-handoff":
                self.assertIn("<= 8-12 tool steps", txt)
                self.assertIn("straggler", txt.lower())

        # 3) Redesigned Context Audit dashboard includes subtractive inline SVG charts, tabular-nums, and reduced-motion
        html = context_audit.render_dashboard_html({"session": None, "workspace": None, "recommendations": []})
        self.assertIn("tabular-nums", html)
        self.assertIn("prefers-reduced-motion: reduce", html)
        self.assertIn("renderCeilingSvg", html)
        self.assertIn("renderMixSvg", html)
        self.assertNotIn("text-transform: uppercase", html)
        self.assertNotIn("\u2014", html)

    def test_12_workspace_audit_skips_agent_noise_and_handoff_preserves_outcome(self):
        # 1) context_audit skips .agents/ and .fast/ and surfaces real monoliths in src/ and server/
        for noisy in (".agents/skills/huge_skill.py", ".fast/cache/huge_cache.js"):
            p = os.path.join(self.repo, noisy)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write("# noisy\n" + ("x = 1234567890\n" * 6000))
        real_mono = os.path.join(self.repo, "server", "real_monolith.cjs")
        os.makedirs(os.path.dirname(real_mono), exist_ok=True)
        with open(real_mono, "w", encoding="utf-8") as fh:
            fh.write("// real monolith\n" + ("const v = 1234567890;\n" * 3000))

        ws = context_audit.audit_workspace(self.repo, top_n=5)
        heavy_paths = [h["path"] for h in ws["heavy_repo_files"]]
        self.assertIn("server/real_monolith.cjs", heavy_paths)
        self.assertFalse(any(p.startswith((".agents/", ".fast/")) for p in heavy_paths), heavy_paths)

        # 2) Multi-step subagent / bare tool-only Stop MUST NOT wipe @last_outcome in session_handoff.ir
        memir_dir = os.path.join(self.repo, ".memir")
        os.makedirs(memir_dir, exist_ok=True)
        state_dir = os.path.join(self.tmp, "guard_state_12")
        os.makedirs(state_dir, exist_ok=True)
        old_state = os.environ.get("CODEMODE_GUARD_STATE_DIR")
        old_toast = os.environ.get("CODEMODE_TTL_TOAST")
        os.environ["CODEMODE_GUARD_STATE_DIR"] = state_dir
        os.environ["CODEMODE_TTL_TOAST"] = "0"
        try:
            t0 = 1767500000.0
            tp_main = os.path.join(self.tmp, "main_rich.jsonl")
            with open(tp_main, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "USER_INPUT", "content": "Fix grading CSS and diff bug"}) + "\n")
                fh.write(json.dumps({
                    "step_index": 15,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0),
                    "input_tokens": 5000,
                    "cache_read_tokens": 200000,
                    "output_tokens": 350,
                    "text": "RICH_MAIN_OUTCOME_MUST_SURVIVE",
                    "tool_calls": [],
                }) + "\n")
            context_audit.context_guard.handle_stop({"transcriptPath": tp_main, "workspacePaths": [self.repo]}, now_ts=t0 + 5)

            # Subagent with 6 tool steps (step_count > 3!) and NO assistant text
            tp_sub = os.path.join(self.tmp, "subagent_6steps.jsonl")
            with open(tp_sub, "w", encoding="utf-8") as fh:
                for idx in range(1, 7):
                    fh.write(json.dumps({
                        "step_index": idx,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": _iso(t0 + 10 + idx),
                        "input_tokens": 2000,
                        "cache_read_tokens": 30000,
                        "output_tokens": 100,
                        "tool_calls": [{"name": "read_file", "args": {"Path": os.path.join(self.repo, "server", "real_monolith.cjs")}}],
                    }) + "\n")
            context_audit.context_guard.handle_stop({"transcriptPath": tp_sub, "workspacePaths": [self.repo]}, now_ts=t0 + 30)

            ho_path = os.path.join(memir_dir, "session_handoff.ir")
            with open(ho_path, "r", encoding="utf-8") as fh:
                ho_after_sub = fh.read()
            self.assertIn("RICH_MAIN_OUTCOME_MUST_SURVIVE", ho_after_sub)

            # Same main session emitting a tool-only burst (empty last_assistant_text) carries forward its own @last_outcome
            with open(tp_main, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "step_index": 20,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + 60),
                    "input_tokens": 4000,
                    "cache_read_tokens": 210000,
                    "output_tokens": 120,
                    "tool_calls": [{"name": "read_file", "args": {"Path": os.path.join(self.repo, "server", "real_monolith.cjs")}}],
                }) + "\n")
            context_audit.context_guard.handle_stop({"transcriptPath": tp_main, "workspacePaths": [self.repo]}, now_ts=t0 + 65)
            with open(ho_path, "r", encoding="utf-8") as fh:
                ho_after_burst = fh.read()
            self.assertIn("@last_outcome", ho_after_burst)
            self.assertIn("RICH_MAIN_OUTCOME_MUST_SURVIVE", ho_after_burst)
        finally:
            if old_state is None:
                os.environ.pop("CODEMODE_GUARD_STATE_DIR", None)
            else:
                os.environ["CODEMODE_GUARD_STATE_DIR"] = old_state
            if old_toast is None:
                os.environ.pop("CODEMODE_TTL_TOAST", None)
            else:
                os.environ["CODEMODE_TTL_TOAST"] = old_toast


if __name__ == "__main__":
    unittest.main(verbosity=2)
