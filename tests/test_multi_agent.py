#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Comprehensive test suite for MemIR-MCP v1.4.2 Multi-Agent Support (`install_agents.py` & `claude_code_hook.py`)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import claude_code_hook  # noqa: E402
import install_agents  # noqa: E402

HOOK_PY = os.path.join(BASE, "claude_code_hook.py")
INSTALLER_PY = os.path.join(BASE, "install_agents.py")


def _read_text(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


class TestMultiAgentSupport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm_multi_agent_")
        self.home = os.path.join(self.tmp, "home")
        self.proj = os.path.join(self.tmp, "my project")
        os.makedirs(self.home, exist_ok=True)
        os.makedirs(self.proj, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_hook(self, payload, extra_args=None, script_path=HOOK_PY):
        cmd = [sys.executable, "-u", script_path] + (extra_args or [])
        stdin_str = json.dumps(payload) if isinstance(payload, dict) else str(payload)
        return subprocess.run(
            cmd,
            input=stdin_str,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )

    def test_01_claude_code_hook_all_4_sources_readonly_and_secret_filter(self):
        with open(os.path.join(self.proj, "package.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": "demo-app", "scripts": {"test": "vitest"}}, fh)
        os.makedirs(os.path.join(self.proj, "src"), exist_ok=True)
        with open(os.path.join(self.proj, "src", "app.ts"), "w", encoding="utf-8") as fh:
            fh.write("export const x = 1;\n")

        memir_dir = os.path.join(self.proj, ".memir")
        tasks_dir = os.path.join(memir_dir, "tasks")
        os.makedirs(tasks_dir, exist_ok=True)
        with open(os.path.join(memir_dir, "memory.ir"), "w", encoding="utf-8") as fh:
            fh.write(
                "!RULE keep public API backwards compatible\n"
                "!RULE api_key=sk-1234567890abcdefghij\n"
                "!NEXT wire auth middleware\n"
            )
        with open(os.path.join(memir_dir, "checkpoint.ir"), "w", encoding="utf-8") as fh:
            fh.write(
                "@ckpt ts=2026-12-17T00:00:00Z branch=main\n"
                "@dirty src/app.ts\n"
                "@verify PASS pytest (0.4s)\n"
                "@note token=ghp_supersecret1234567890\n"
            )
        with open(os.path.join(tasks_dir, "worker_a.md"), "w", encoding="utf-8") as fh:
            fh.write("task a\n")
        with open(os.path.join(tasks_dir, "secret_token_dump.md"), "w", encoding="utf-8") as fh:
            fh.write("should be skipped\n")
        with open(os.path.join(tasks_dir, ".env"), "w", encoding="utf-8") as fh:
            fh.write("SECRET=1\n")

        before_files = sorted(
            os.path.relpath(os.path.join(dp, fn), self.proj)
            for dp, _, fns in os.walk(self.proj)
            for fn in fns
        )

        # In-process handler latency check (<20ms on compact/clear/startup)
        t0 = time.perf_counter()
        _ = claude_code_hook.handle_session_start({"cwd": self.proj, "source": "compact"})
        _ = claude_code_hook.handle_session_start({"cwd": self.proj, "source": "clear"})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 50.0, "compact+clear handler took %.2f ms" % elapsed_ms)

        # 1. startup
        r_start = self._run_hook({"session_id": "s1", "cwd": self.proj, "source": "startup"})
        self.assertEqual(r_start.returncode, 0, r_start.stderr)
        self.assertIn("[code-mode startup snapshot]", r_start.stdout)
        self.assertIn("Node(demo-app", r_start.stdout)
        self.assertIn("py_exec", r_start.stdout)
        self.assertLessEqual(len(r_start.stdout.encode("utf-8")), 1520)

        # 2. resume
        r_resume = self._run_hook({"session_id": "s1", "cwd": self.proj, "source": "resume"})
        self.assertEqual(r_resume.returncode, 0)
        self.assertIn("[code-mode startup snapshot]", r_resume.stdout)

        # 3. compact
        r_cmp = self._run_hook({"session_id": "s1", "cwd": self.proj, "source": "compact"})
        self.assertEqual(r_cmp.returncode, 0, r_cmp.stderr)
        self.assertIn("[code-mode post-/compact restore]", r_cmp.stdout)
        self.assertIn("!RULE keep public API backwards compatible", r_cmp.stdout)
        self.assertIn("@dirty src/app.ts", r_cmp.stdout)
        self.assertIn(".memir/tasks/worker_a.md", r_cmp.stdout)
        self.assertNotIn("sk-1234567890", r_cmp.stdout)
        self.assertNotIn("ghp_supersecret", r_cmp.stdout)
        self.assertNotIn("secret_token_dump.md", r_cmp.stdout)
        self.assertNotIn(".env", r_cmp.stdout)
        self.assertLessEqual(len(r_cmp.stdout.encode("utf-8")), 1520)

        # 4. clear -> empty output (respects context reset!)
        r_clr = self._run_hook({"session_id": "s1", "cwd": self.proj, "source": "clear"})
        self.assertEqual(r_clr.returncode, 0)
        self.assertEqual(r_clr.stdout.strip(), "")

        # 5. --readonly on startup & compact -> never mentions py_exec
        r_ro_s = self._run_hook({"session_id": "s1", "cwd": self.proj, "source": "startup"}, ["--readonly"])
        self.assertEqual(r_ro_s.returncode, 0)
        self.assertIn("Mode: readonly", r_ro_s.stdout)
        self.assertNotIn("py_exec", r_ro_s.stdout)

        r_ro_c = self._run_hook({"session_id": "s1", "cwd": self.proj, "source": "compact"}, ["--readonly"])
        self.assertEqual(r_ro_c.returncode, 0)
        self.assertIn("[code-mode post-/compact restore]", r_ro_c.stdout)
        self.assertNotIn("py_exec", r_ro_c.stdout)

        # 6. Invalid JSON / home root -> fail-open exit 0, empty stdout
        r_bad = self._run_hook("not-json{")
        self.assertEqual(r_bad.returncode, 0)
        self.assertEqual(r_bad.stdout.strip(), "")

        r_home = self._run_hook({"cwd": os.path.expanduser("~"), "source": "startup"})
        self.assertEqual(r_home.returncode, 0)
        self.assertEqual(r_home.stdout.strip(), "")

        # 7. Zero repo disk writes
        after_files = sorted(
            os.path.relpath(os.path.join(dp, fn), self.proj)
            for dp, _, fns in os.walk(self.proj)
            for fn in fns
        )
        self.assertEqual(before_files, after_files)

    def test_02_claude_code_user_and_project_scope_idempotent_and_uninstall(self):
        claude_json = os.path.join(self.home, ".claude.json")
        with open(claude_json, "w", encoding="utf-8") as fh:
            json.dump({"theme": "dark", "mcpServers": {"other": {"command": "echo"}}}, fh)
        os.makedirs(os.path.join(self.home, ".claude"), exist_ok=True)
        claude_md = os.path.join(self.home, ".claude", "CLAUDE.md")
        with open(claude_md, "w", encoding="utf-8") as fh:
            fh.write("# My Custom Rules\nAlways write unit tests.\n")
        settings_json = os.path.join(self.home, ".claude", "settings.json")
        with open(settings_json, "w", encoding="utf-8") as fh:
            json.dump(
                {"hooks": {"SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "echo hi"}]}]}},
                fh,
            )

        # Dry-run writes nothing
        ok_dr, _ = install_agents.install_agent(
            "claude-code", scope="user", write_mode=False, home_dir=self.home, project_dir=self.proj
        )
        self.assertTrue(ok_dr)
        self.assertNotIn("code-mode", _read_json(claude_json)["mcpServers"])

        # User-scope install with space-containing python path
        spaced_py = r"C:\Users\Demo User\Python312\python.exe"
        ok, _ = install_agents.install_agent(
            "claude-code",
            scope="user",
            python_cmd=spaced_py,
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertTrue(ok)
        data = _read_json(claude_json)
        self.assertEqual(data["theme"], "dark")
        self.assertIn("other", data["mcpServers"])
        self.assertEqual(data["mcpServers"]["code-mode"]["command"], spaced_py)

        md_txt = _read_text(claude_md)
        self.assertIn("# My Custom Rules", md_txt)
        self.assertIn(install_agents.MD_BEGIN, md_txt)
        self.assertIn('cwd="<project_root>"', md_txt)

        sdata = _read_json(settings_json)
        ss = sdata["hooks"]["SessionStart"]
        self.assertEqual(len(ss), 2)
        hook_cmd = ss[1]["hooks"][0]["command"]
        self.assertIn(spaced_py, hook_cmd)
        self.assertTrue(hook_cmd.endswith("--mode split"))
        self.assertIn("UserPromptSubmit", sdata["hooks"])
        self.assertIn("Stop", sdata["hooks"])
        self.assertIn("--event UserPromptSubmit", sdata["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"])
        self.assertIn("--event Stop", sdata["hooks"]["Stop"][0]["hooks"][0]["command"])

        # Idempotent re-run -> still 1 marker block, 2 SessionStart hooks, 1 UserPromptSubmit, 1 Stop
        ok2, _ = install_agents.install_agent(
            "claude-code", scope="user", python_cmd=spaced_py, write_mode=True, home_dir=self.home, project_dir=self.proj
        )
        self.assertTrue(ok2)
        self.assertEqual(_read_text(claude_md).count(install_agents.MD_BEGIN), 1)
        sdata2 = _read_json(settings_json)
        self.assertEqual(len(sdata2["hooks"]["SessionStart"]), 2)
        self.assertEqual(len(sdata2["hooks"]["UserPromptSubmit"]), 1)
        self.assertEqual(len(sdata2["hooks"]["Stop"]), 1)

        # Project-scope install -> uses .claude/settings.local.json (NOT settings.json)
        ok_p, _ = install_agents.install_agent(
            "claude-code",
            scope="project",
            workspace_root=".",
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertTrue(ok_p)
        self.assertTrue(os.path.isfile(os.path.join(self.proj, ".mcp.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.proj, ".claude", "settings.local.json")))
        self.assertFalse(os.path.exists(os.path.join(self.proj, ".claude", "settings.json")))
        proj_mcp = _read_json(os.path.join(self.proj, ".mcp.json"))
        ws_idx = proj_mcp["mcpServers"]["code-mode"]["args"].index("--workspace-root")
        self.assertEqual(proj_mcp["mcpServers"]["code-mode"]["args"][ws_idx + 1], os.path.realpath(self.proj))

        # Uninstall user scope preserves user text & other hook; project uninstall deletes orphan CLAUDE.md + settings.local.json
        u_ok, _ = install_agents.uninstall_agent("claude-code", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(u_ok)
        self.assertNotIn("code-mode", _read_json(claude_json)["mcpServers"])
        self.assertIn("other", _read_json(claude_json)["mcpServers"])
        self.assertEqual(_read_text(claude_md).strip(), "# My Custom Rules\nAlways write unit tests.")
        sdata_after = _read_json(settings_json)
        self.assertEqual(len(sdata_after["hooks"]["SessionStart"]), 1)
        self.assertNotIn("UserPromptSubmit", sdata_after["hooks"])
        self.assertNotIn("Stop", sdata_after["hooks"])

        u_proj, _ = install_agents.uninstall_agent("claude-code", scope="project", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(u_proj)
        self.assertFalse(os.path.exists(os.path.join(self.proj, "CLAUDE.md")))
        self.assertFalse(os.path.exists(os.path.join(self.proj, ".claude", "settings.local.json")))

    def test_03_codex_windows_toml_escaping_table_isolation_and_orphan_cleanup(self):
        codex_dir = os.path.join(self.home, ".codex")
        os.makedirs(codex_dir, exist_ok=True)
        toml_path = os.path.join(codex_dir, "config.toml")
        original = (
            '# Top user comment\n'
            'model = "o3"\n\n'
            '[projects."C:\\\\Users\\\\Demo User\\\\repo"]\n'
            'trust_level = "trusted"\n'
        )
        with open(toml_path, "w", encoding="utf-8") as fh:
            fh.write(original)

        win_py = r"C:\Users\Demo User\Python312\python.exe"
        ok, _ = install_agents.install_agent(
            "codex",
            scope="user",
            python_cmd=win_py,
            workspace_root=".",
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertTrue(ok)
        raw = _read_text(toml_path)
        self.assertIn("# Top user comment", raw)
        self.assertIn(install_agents.TOML_BEGIN + "\n[mcp_servers.code-mode]\n", raw)
        self.assertIn(r'command = "C:\\Users\\Demo User\\Python312\\python.exe"', raw)

        # Parse with stdlib tomllib on Python 3.11+ to prove 100% valid TOML
        try:
            import tomllib  # type: ignore

            parsed = tomllib.loads(raw)
            self.assertEqual(parsed["model"], "o3")
            self.assertEqual(parsed["projects"][r"C:\Users\Demo User\repo"]["trust_level"], "trusted")
            self.assertEqual(parsed["mcp_servers"]["code-mode"]["command"], win_py)
            args = parsed["mcp_servers"]["code-mode"]["args"]
            self.assertIn("--workspace-root", args)
            self.assertEqual(args[args.index("--workspace-root") + 1], os.path.realpath(self.proj))
        except ImportError:
            pass

        # Uninstall restores original TOML and deletes installer-only AGENTS.md orphan
        agents_md = os.path.join(codex_dir, "AGENTS.md")
        self.assertTrue(os.path.isfile(agents_md))
        u_ok, _ = install_agents.uninstall_agent("codex", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(u_ok)
        self.assertFalse(os.path.exists(agents_md))
        restored = _read_text(toml_path)
        self.assertIn("# Top user comment", restored)
        self.assertNotIn("code-mode", restored)

        # Manual unmanaged [mcp_servers.code-mode] must fail-closed (no duplicate TOML table)
        with open(toml_path, "a", encoding="utf-8") as fh:
            fh.write('\n[mcp_servers.code-mode]\ncommand = "python"\n')
        ok_dup, logs_dup = install_agents.install_agent(
            "codex", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj
        )
        self.assertFalse(ok_dup)
        self.assertTrue(any("manual [mcp_servers.code-mode]" in ln for ln in logs_dup))

    def test_04_cursor_user_no_orphan_mdc_and_project_readonly_rules(self):
        ok_u, logs_u = install_agents.install_agent(
            "cursor", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj
        )
        self.assertTrue(ok_u)
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".cursor", "mcp.json")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cursor", "rules")))
        self.assertTrue(any("No orphan .mdc file" in ln for ln in logs_u))

        ok_p, _ = install_agents.install_agent(
            "cursor",
            scope="project",
            mode="readonly",
            explicit_mode=True,
            workspace_root=".",
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertTrue(ok_p)
        mdc_path = os.path.join(self.proj, ".cursor", "rules", "memir-mcp.mdc")
        self.assertTrue(os.path.isfile(mdc_path))
        mdc_txt = _read_text(mdc_path)
        self.assertIn("alwaysApply: true", mdc_txt)
        self.assertNotIn("py_exec", mdc_txt)

        u_ok, _ = install_agents.uninstall_agent("cursor", scope="project", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(u_ok)
        self.assertFalse(os.path.exists(mdc_path))

    def test_05_jsonc_fail_closed_on_comments_and_ok_on_trailing_comma(self):
        vsc_dir = os.path.join(self.proj, ".vscode")
        os.makedirs(vsc_dir, exist_ok=True)
        vsc_mcp = os.path.join(vsc_dir, "mcp.json")
        commented = '{\n  // Keep this team comment\n  "servers": {\n    "docs": {"url": "https://example.com/mcp"}\n  }\n}\n'
        with open(vsc_mcp, "w", encoding="utf-8") as fh:
            fh.write(commented)

        ok_c, logs_c = install_agents.install_agent(
            "vscode", scope="project", write_mode=True, home_dir=self.home, project_dir=self.proj
        )
        self.assertFalse(ok_c)
        self.assertEqual(_read_text(vsc_mcp), commented)
        self.assertTrue(any("JSONC comments detected" in ln for ln in logs_c))
        self.assertTrue(any('"servers"' in ln for ln in logs_c))

        trailing_only = '{\n  "servers": {\n    "docs": {"url": "https://example.com/mcp",},\n  },\n}\n'
        with open(vsc_mcp, "w", encoding="utf-8") as fh:
            fh.write(trailing_only)
        ok_t, _ = install_agents.install_agent(
            "vscode", scope="project", write_mode=True, home_dir=self.home, project_dir=self.proj
        )
        self.assertTrue(ok_t)
        parsed = _read_json(vsc_mcp)
        self.assertEqual(parsed["servers"]["docs"]["url"], "https://example.com/mcp")
        self.assertEqual(parsed["servers"]["code-mode"]["type"], "stdio")
        self.assertTrue(os.path.isfile(os.path.join(self.proj, ".github", "copilot-instructions.md")))

    def test_06_claude_desktop_safe_default_and_workspace_root_enforcement(self):
        cd_cfg = install_agents._claude_desktop_config_path(self.home)

        ok_bad, logs_bad = install_agents.install_agent(
            "claude-desktop",
            scope="user",
            mode="sandbox",
            explicit_mode=True,
            workspace_root=None,
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertFalse(ok_bad)
        self.assertFalse(os.path.exists(cd_cfg))
        self.assertTrue(any("requires explicit --workspace-root" in ln for ln in logs_bad))

        ok_def, logs_def = install_agents.install_agent(
            "claude-desktop",
            scope="user",
            mode="split",
            explicit_mode=False,
            workspace_root=None,
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertTrue(ok_def)
        self.assertTrue(any("defaults to --readonly" in ln for ln in logs_def))
        cfg_data = _read_json(cd_cfg)
        self.assertIn("--readonly", cfg_data["mcpServers"]["code-mode"]["args"])

        ok_sb, _ = install_agents.install_agent(
            "claude-desktop",
            scope="user",
            mode="sandbox",
            explicit_mode=True,
            workspace_root=".",
            write_mode=True,
            home_dir=self.home,
            project_dir=self.proj,
        )
        self.assertTrue(ok_sb)
        cfg_sb = _read_json(cd_cfg)
        args_sb = cfg_sb["mcpServers"]["code-mode"]["args"]
        self.assertIn("--sandbox", args_sb)
        self.assertEqual(args_sb[args_sb.index("--workspace-root") + 1], os.path.realpath(self.proj))

    def test_07_gemini_cli_isolation_windsurf_opencode_and_roo_code(self):
        agy_dir = os.path.join(self.home, ".gemini", "config", "plugins", "code-mode")
        os.makedirs(agy_dir, exist_ok=True)
        agy_pjson = os.path.join(agy_dir, "plugin.json")
        agy_mcp = os.path.join(self.home, ".gemini", "config", "mcp_config.json")
        with open(agy_pjson, "w", encoding="utf-8") as fh:
            fh.write('{"name": "antigravity-keep"}\n')
        with open(agy_mcp, "w", encoding="utf-8") as fh:
            fh.write('{"mcpServers": {"keep": {}}}\n')

        ok_g, _ = install_agents.install_agent("gemini-cli", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(ok_g)
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".gemini", "settings.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".gemini", "GEMINI.md")))
        u_g, _ = install_agents.uninstall_agent("gemini-cli", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(u_g)
        self.assertEqual(_read_text(agy_pjson), '{"name": "antigravity-keep"}\n')
        self.assertEqual(_read_text(agy_mcp), '{"mcpServers": {"keep": {}}}\n')

        ok_ws, _ = install_agents.install_agent("windsurf", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(ok_ws)
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".codeium", "windsurf", "mcp_config.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".codeium", "windsurf", "memories", "global_rules.md")))

        ok_oc, _ = install_agents.install_agent("opencode", scope="project", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(ok_oc)
        oc_data = _read_json(os.path.join(self.proj, "opencode.json"))
        self.assertEqual(oc_data["mcp"]["code-mode"]["type"], "local")
        self.assertTrue(oc_data["mcp"]["code-mode"]["enabled"])
        self.assertIsInstance(oc_data["mcp"]["code-mode"]["command"], list)
        doc_ok, _ = install_agents.doctor_agent("opencode", scope="project", home_dir=self.home, project_dir=self.proj)
        self.assertTrue(doc_ok)

        ok_roo_u, _ = install_agents.install_agent("roo-code", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertFalse(ok_roo_u)
        ok_roo_p, _ = install_agents.install_agent("roo-code", scope="project", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(ok_roo_p)
        self.assertTrue(os.path.isfile(os.path.join(self.proj, ".roo", "mcp.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.proj, ".roo", "rules", "memir-mcp.md")))
        roo_gs = os.path.join(
            install_agents._get_appdata(self.home),
            "Code",
            "User",
            "globalStorage",
            "rooveterinaryinc.roo-cline",
            "settings",
            "mcp_settings.json",
        )
        os.makedirs(os.path.dirname(roo_gs), exist_ok=True)
        with open(roo_gs, "w", encoding="utf-8") as fh:
            fh.write('{"mcpServers": {}}\n')
        ok_roo_u2, _ = install_agents.install_agent("roo-code", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(ok_roo_u2)
        self.assertIn("code-mode", _read_json(roo_gs)["mcpServers"])

    def test_08_cli_detect_doctor_and_windows_cmd_quoted_hook_execution(self):
        r_det = subprocess.run(
            [sys.executable, "-u", INSTALLER_PY, "--detect", "--home", self.home, "--project-dir", self.proj],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(r_det.returncode, 0, r_det.stderr)
        for name in install_agents.ALL_AGENTS:
            self.assertIn(name, r_det.stdout)

        r_ins = subprocess.run(
            [
                sys.executable,
                "-u",
                INSTALLER_PY,
                "--agent",
                "claude-code,codex,opencode",
                "--scope",
                "project",
                "--write",
                "--home",
                self.home,
                "--project-dir",
                self.proj,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(r_ins.returncode, 0, r_ins.stdout + r_ins.stderr)

        r_doc = subprocess.run(
            [
                sys.executable,
                "-u",
                INSTALLER_PY,
                "--agent",
                "claude-code,codex,opencode",
                "--scope",
                "project",
                "--doctor",
                "--home",
                self.home,
                "--project-dir",
                self.proj,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(r_doc.returncode, 0, r_doc.stdout + r_doc.stderr)

        # Execute generated Claude Code hook command via native shell with spaces in script path
        spaced_dir = os.path.join(self.tmp, "dir with spaces")
        os.makedirs(spaced_dir, exist_ok=True)
        for fname in ("claude_code_hook.py", "session_start.py", "context_guard.py"):
            shutil.copy2(os.path.join(BASE, fname), os.path.join(spaced_dir, fname))
        hook_cmd = install_agents.build_claude_hook_command(
            sys.executable, mode="readonly", hook_py=os.path.join(spaced_dir, "claude_code_hook.py")
        )
        with open(os.path.join(self.proj, "pyproject.toml"), "w", encoding="utf-8") as fh:
            fh.write("[project]\nname = 'x'\n")
        payload = json.dumps({"session_id": "sh1", "cwd": self.proj, "source": "startup"})
        r_sh = subprocess.run(
            hook_cmd,
            shell=True,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(r_sh.returncode, 0, r_sh.stderr)
        self.assertIn("[code-mode startup snapshot]", r_sh.stdout)
        self.assertIn("Mode: readonly", r_sh.stdout)
        self.assertNotIn("py_exec", r_sh.stdout)

        r_un = subprocess.run(
            [
                sys.executable,
                "-u",
                INSTALLER_PY,
                "--agent",
                "claude-code,codex,opencode",
                "--scope",
                "project",
                "--uninstall",
                "--home",
                self.home,
                "--project-dir",
                self.proj,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(r_un.returncode, 0, r_un.stdout + r_un.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.proj, "CLAUDE.md")))
        self.assertFalse(os.path.exists(os.path.join(self.proj, "AGENTS.md")))

    def test_09_audit_hardening_regressions(self):
        # 1. POSIX shlex.quote safety + Windows metacharacter fail-closed + mode allowlist
        posix_cmd = install_agents.build_claude_hook_command(
            "/opt/my $py/`id`/python3",
            mode="split",
            hook_py="/tmp/a b/$HOME/claude_code_hook.py",
            platform_name="linux",
        )
        self.assertTrue(posix_cmd.startswith("'/opt/my $py/`id`/python3' -u '/tmp/a b/$HOME/claude_code_hook.py' --mode split"))

        for bad_py in ('C:\\py" & calc', "C:\\py$HOME\\python.exe", "C:\\py`id`\\python.exe", "C:\\py\nwhoami"):
            with self.assertRaises(ValueError):
                install_agents.build_claude_hook_command(bad_py, mode="split", platform_name="win32")

        with self.assertRaises(ValueError):
            install_agents.build_claude_hook_command("python3", mode="split;rm -rf /", platform_name="linux")

        if sys.platform == "win32":
            ok_inj, logs_inj = install_agents.install_agent(
                "claude-code",
                scope="user",
                python_cmd='C:\\bad"quote\\python.exe',
                write_mode=True,
                home_dir=self.home,
                project_dir=self.proj,
            )
            self.assertFalse(ok_inj)
            self.assertTrue(any("Refused unsafe Claude Code hook command" in ln for ln in logs_inj))

        # 2. --agent antigravity fails closed on unsupported --sandbox / --workspace-root and isolates --home
        r_agy_sb = subprocess.run(
            [
                sys.executable,
                "-u",
                INSTALLER_PY,
                "--agent",
                "antigravity",
                "--sandbox",
                "--write",
                "--home",
                self.home,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertNotEqual(r_agy_sb.returncode, 0)
        self.assertIn("Refusing to silently drop flags", r_agy_sb.stderr)

        # 3. Claude Code settings.json JSONC comments fail-closed AND emit manual SessionStart snippet
        cc_dir = os.path.join(self.home, ".claude")
        os.makedirs(cc_dir, exist_ok=True)
        cc_settings = os.path.join(cc_dir, "settings.json")
        commented_settings = '{\n  // keep comment\n  "hooks": {}\n}\n'
        with open(cc_settings, "w", encoding="utf-8") as fh:
            fh.write(commented_settings)
        ok_cc_jsonc, logs_cc_jsonc = install_agents.install_agent(
            "claude-code", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj
        )
        self.assertFalse(ok_cc_jsonc)
        self.assertEqual(_read_text(cc_settings), commented_settings)
        self.assertTrue(any('"SessionStart"' in ln for ln in logs_cc_jsonc))

        # 4. Codex spaced/quoted TOML table header detection
        self.assertTrue(install_agents._has_unmanaged_codex_section('[ mcp_servers . code-mode ]\ncommand = "py"\n'))
        self.assertTrue(install_agents._has_unmanaged_codex_section('["mcp_servers".code-mode]\ncommand = "py"\n'))
        self.assertFalse(install_agents._has_unmanaged_codex_section('# [mcp_servers.code-mode]\n'))

        # 5. _strip_marked_block preserves leading indentation on following line without doubling newlines
        sample = "Header\n\n<!-- BEGIN MEMIR-MCP -->\nmanaged\n<!-- END MEMIR-MCP -->\n\n    indented_line\n"
        cleaned, found = install_agents._strip_marked_block(sample, install_agents.MD_BEGIN, install_agents.MD_END)
        self.assertTrue(found)
        self.assertEqual(cleaned, "Header\n\n    indented_line\n")

        # 6. --uninstall --dry-run prints accurate message
        r_udr = subprocess.run(
            [
                sys.executable,
                "-u",
                INSTALLER_PY,
                "--agent",
                "codex",
                "--uninstall",
                "--dry-run",
                "--home",
                self.home,
                "--project-dir",
                self.proj,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(r_udr.returncode, 0)
        self.assertIn("Re-run without --dry-run to apply.", r_udr.stdout)

        # 7. Legacy CODEMODEAGY blocks & standalone rule files migrate cleanly on --write
        codex_dir = os.path.join(self.home, ".codex")
        os.makedirs(codex_dir, exist_ok=True)
        toml_p = os.path.join(codex_dir, "config.toml")
        md_p = os.path.join(codex_dir, "AGENTS.md")
        with open(toml_p, "w", encoding="utf-8") as fh:
            fh.write("# user\n# BEGIN CODEMODEAGY\n[mcp_servers.code-mode]\ncommand = \"py\"\n# END CODEMODEAGY\n")
        with open(md_p, "w", encoding="utf-8") as fh:
            fh.write("# Mine\n\n<!-- BEGIN CODEMODEAGY -->\nold\n<!-- END CODEMODEAGY -->\n")
        ok_mig, _ = install_agents.install_agent("codex", scope="user", write_mode=True, home_dir=self.home, project_dir=self.proj)
        self.assertTrue(ok_mig)
        with open(toml_p, "r", encoding="utf-8") as fh:
            t_after = fh.read()
        with open(md_p, "r", encoding="utf-8") as fh:
            m_after = fh.read()
        self.assertNotIn("CODEMODEAGY", t_after)
        self.assertIn("# BEGIN MEMIR-MCP", t_after)
        self.assertNotIn("CODEMODEAGY", m_after)
        self.assertIn("<!-- BEGIN MEMIR-MCP -->", m_after)
        self.assertIn("# Mine", m_after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
