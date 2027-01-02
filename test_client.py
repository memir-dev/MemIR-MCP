#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Comprehensive test suite for MemIR-MCP v1.4.4 over MCP stdio JSON-RPC."""
import json
import os
import shutil as _shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest

BASE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(BASE, "server.py")


class TestCodeModeMCP(unittest.TestCase):
    """One shared stdio MCP server; each numbered group is an independent test method."""

    @classmethod
    def setUpClass(cls):
        S = cls.S = types.SimpleNamespace()
        proc = S.proc = subprocess.Popen(
            [sys.executable, "-u", SERVER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

        def send_raw(req_id, method, params=None):
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()

        def recv_raw():
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError("Server did not respond: %s" % proc.stderr.read())
            return json.loads(line)

        def rpc(req_id, method, params=None):
            send_raw(req_id, method, params)
            return recv_raw()

        S.send_raw, S.recv_raw, S.rpc = send_raw, recv_raw, rpc

        try:
            from memir import host_policy as _hp

            expected_ver = _hp.get_version()
            init = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test"}})
            print("initialize:", init["result"]["serverInfo"], "| protocol:", init["result"]["protocolVersion"])
            assert init["result"]["serverInfo"]["version"] == expected_ver, init
        except BaseException:
            cls._shutdown_proc(check=False)
            raise
        # Shared workspace for groups 10..42 (lives until tearDownClass, like the original `with` block)
        S._tmp_ctx = tempfile.TemporaryDirectory()
        S.tmpdir = S._tmp_ctx.name

    @classmethod
    def _shutdown_proc(cls, check=True):
        proc = cls.S.proc
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
            raise
        print("server exit:", proc.returncode)
        if check:
            assert proc.returncode == 0

    @classmethod
    def tearDownClass(cls):
        S = cls.S
        rpc = S.rpc
        try:
            try:
                # Release worker cwd handle before TemporaryDirectory cleanup on Windows
                rpc(91, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
            finally:
                S._tmp_ctx.cleanup()
        finally:
            cls._shutdown_proc(check=True)

    def test_00_tools_list(self):
        S = self.S
        rpc = S.rpc
        tools_raw = rpc(2, "tools/list")["result"]["tools"]
        tools = [t["name"] for t in tools_raw]
        print("tools:", tools)
        assert tools == ["cm_read", "py_exec", "py_reset"], tools
        for t_obj in tools_raw:
            tb = len(json.dumps(t_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
            print("schema bytes:", t_obj["name"], tb)
            assert tb <= 1280, (t_obj["name"], tb)
        assert tools_raw[0].get("annotations", {}).get("readOnlyHint") is True, tools_raw[0]

    def test_01_basic_state_hide_none(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 1. Basic state + hide [value] None
        r1 = rpc(3, "tools/call", {"name": "py_exec", "arguments": {"code": "import os\nx = 41\nprint(os.getcwd())", "cwd": BASE}})
        t1 = r1["result"]["content"][0]["text"]
        print("py_exec #1:", t1.replace("\n", " | "))
        real_base_nc = os.path.normcase(os.path.realpath(BASE))
        base_nc = os.path.normcase(BASE)
        assert base_nc in os.path.normcase(t1) or real_base_nc in os.path.normcase(t1)
        assert "[value] None" not in t1, "Should hide [value] None: " + t1

        r2 = rpc(4, "tools/call", {"name": "py_exec", "arguments": {"code": "print(x + 1, os.getcwd())"}})
        t2 = r2["result"]["content"][0]["text"]
        assert "42" in t2 and (base_nc in os.path.normcase(t2) or real_base_nc in os.path.normcase(t2)) and "[value] None" not in t2

    def test_02_value_cap_bad_repr(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 2. Value still shown when non-None, capped by max_chars, and broken __repr__ does not crash worker
        r_val = rpc(5, "tools/call", {"name": "py_exec", "arguments": {"code": "x + 1"}})
        assert r_val["result"]["isError"] is False and "[value] 42" in r_val["result"]["content"][0]["text"], r_val

        r_val_cap = rpc(51, "tools/call", {"name": "py_exec", "arguments": {"code": "'Z' * 5000", "max_chars": 600}})
        t_val_cap = r_val_cap["result"]["content"][0]["text"]
        assert r_val_cap["result"]["isError"] is False and len(t_val_cap) <= 650 and "[value] 'ZZZ" in t_val_cap, len(t_val_cap)

        r_bad_repr = rpc(
            52,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {"code": "class _BadRepr:\n    def __repr__(self):\n        raise RuntimeError('REPR_BOOM')\n_BadRepr()"},
            },
        )
        t_bad_repr = r_bad_repr["result"]["content"][0]["text"]
        assert r_bad_repr["result"]["isError"] is True and "REPR_BOOM" in t_bad_repr and "exited unexpectedly" not in t_bad_repr, t_bad_repr
        # Session default is still alive with x == 41
        r_after_repr = rpc(53, "tools/call", {"name": "py_exec", "arguments": {"code": "x"}})
        assert "[value] 41" in r_after_repr["result"]["content"][0]["text"], r_after_repr

    def test_03_builtin_helpers(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 3. Built-in helpers: find_files, grep, read_json, tree, state
        r_help = rpc(
            6,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": (
                        "py_files = find_files('*.py')\n"
                        "hits = grep('SERVER_VERSION', glob='server.py')\n"
                        "pj = read_json('plugin/plugin.json')\n"
                        "tr = tree('.', max_depth=2)\n"
                        "st = state()\n"
                        "assert 'server.py' in py_files and 'worker.py' in py_files, py_files\n"
                        "assert any('1.4.4' in h[2] for h in hits), hits\n"
                        "assert isinstance(pj, dict) and 'name' in pj, pj\n"
                        "assert 'plugin/' in tr, tr\n"
                        "assert 'Session RAM:' in st and 'py_files' in st, st\n"
                        "print('HELPERS_OK', len(py_files), len(hits))"
                    )
                },
            },
        )
        t_help = r_help["result"]["content"][0]["text"]
        print("helpers:", t_help)
        assert r_help["result"]["isError"] is False and "HELPERS_OK" in t_help, t_help

    def test_04_overflow_last_out_autoreload(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 4. Smart Overflow -> saved in _last_out
        r_ov = rpc(
            7,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": "print('\\n'.join(f'L{i:04d}_' + 'x'*50 for i in range(600)))",
                    "max_chars": 4000,
                },
            },
        )
        t_ov = r_ov["result"]["content"][0]["text"]
        print("overflow len:", len(t_ov))
        assert r_ov["result"]["isError"] is False, t_ov[:300]
        assert "[overflow:" in t_ov and "_last_out" in t_ov and "L0599_" in t_ov, t_ov[-200:]

        r_ov2 = rpc(
            8,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": (
                        "lines = _last_out.splitlines()\n"
                        "gh = grep_out(r'^L030[0-2]_')\n"
                        "assert len(gh) == 3 and gh[0][0] == 301 and gh[0][1].startswith('L0300_'), gh\n"
                        "print(len(lines), lines[300][:10], len(gh))"
                    )
                },
            },
        )
        t_ov2 = r_ov2["result"]["content"][0]["text"]
        print("_last_out + grep_out:", t_ov2)
        assert "600 L0300_xxxx 3" in t_ov2, t_ov2

        # 4b. Stderr respects max_chars and saves full stderr into _last_err
        r_err_ov = rpc(
            81,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": "import sys\nsys.stderr.write('\\n'.join(f'E{i:04d}_' + 'y'*50 for i in range(600)) + '\\n')",
                    "max_chars": 2500,
                },
            },
        )
        t_err_ov = r_err_ov["result"]["content"][0]["text"]
        print("stderr overflow len:", len(t_err_ov))
        assert r_err_ov["result"]["isError"] is False, t_err_ov[:300]
        assert len(t_err_ov) < 3500, f"Expected stderr output capped near max_chars=2500, got {len(t_err_ov)}"
        assert "_last_err" in t_err_ov and "E0000_" in t_err_ov and "E0599_" in t_err_ov, t_err_ov[-300:]

        r_err_ov2 = rpc(
            82,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": (
                        "eh = grep_out(r'^E0450_', source=_last_err)\n"
                        "print(len(_last_err.splitlines()), eh[0][0], eh[0][1][:10])"
                    )
                },
            },
        )
        t_err_ov2 = r_err_ov2["result"]["content"][0]["text"]
        print("_last_err + grep_out:", t_err_ov2)
        assert "600 451 E0450_yyyy" in t_err_ov2, t_err_ov2

        # 4c. Auto-reload modified local .py modules (both module attr and direct from-import binding,
        #     preserving user class instances and tracking modules even if initial call raised)
        with tempfile.TemporaryDirectory() as tmpdir:
            mod_path = os.path.join(tmpdir, "live_calc_mod.py")
            with open(mod_path, "w", encoding="utf-8") as fh:
                fh.write(
                    "class Box:\n"
                    "    def __init__(self, v):\n"
                    "        self.v = v\n"
                    "box = 'MODULE_LEVEL_SHADOW'\n"
                    "def compute():\n"
                    "    return 10\n"
                )
            r_m1 = rpc(
                83,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {
                        "session": "reload_sess",
                        "cwd": tmpdir,
                        "code": (
                            "import json, os, sys\n"
                            "if '.' not in sys.path: sys.path.insert(0, '.')\n"
                            "import live_calc_mod\n"
                            "from live_calc_mod import compute, Box\n"
                            "box = Box(777)\n"
                            "print(live_calc_mod.compute(), compute(), box.v)"
                        ),
                    },
                },
            )
            t_m1 = r_m1["result"]["content"][0]["text"]
            assert t_m1 == "10 10 777", t_m1

            # Rewrite file with bumped mtime: compute() -> 99, while user's `box` instance MUST stay Box(777)
            with open(mod_path, "w", encoding="utf-8") as fh:
                fh.write(
                    "class Box:\n"
                    "    def __init__(self, v):\n"
                    "        self.v = v\n"
                    "box = 'MODULE_LEVEL_SHADOW'\n"
                    "def compute():\n"
                    "    return 99\n"
                )
            st = os.stat(mod_path)
            os.utime(mod_path, (st.st_atime, st.st_mtime + 2.0))

            r_m2 = rpc(
                84,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {
                        "session": "reload_sess",
                        "code": "print(live_calc_mod.compute(), compute(), getattr(box, 'v', 'CLOBBERED'))",
                    },
                },
            )
            t_m2 = r_m2["result"]["content"][0]["text"]
            print("auto-reload:", t_m2.replace("\n", " | "))
            assert "[reloaded] live_calc_mod" in t_m2 and "json" not in t_m2 and "99 99 777" in t_m2, t_m2

            # Unchanged call afterwards does NOT emit redundant [reloaded] banner
            r_m3 = rpc(
                85,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {
                        "session": "reload_sess",
                        "code": "print(compute())",
                    },
                },
            )
            assert r_m3["result"]["content"][0]["text"] == "99", r_m3

            # Module imported in a call that raises RuntimeError is STILL tracked for auto-reload on next edit
            err_mod_path = os.path.join(tmpdir, "buggy_first_mod.py")
            with open(err_mod_path, "w", encoding="utf-8") as fh:
                fh.write("def run_task():\n    raise ValueError('INITIAL_BUG')\n")
            r_bf1 = rpc(
                851,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {"session": "reload_sess", "code": "import buggy_first_mod\nbuggy_first_mod.run_task()"},
                },
            )
            assert r_bf1["result"]["isError"] is True and "INITIAL_BUG" in r_bf1["result"]["content"][0]["text"], r_bf1

            with open(err_mod_path, "w", encoding="utf-8") as fh:
                fh.write("def run_task():\n    return 'BUG_FIXED_OK'\n")
            st_b = os.stat(err_mod_path)
            os.utime(err_mod_path, (st_b.st_atime, st_b.st_mtime + 2.0))
            r_bf2 = rpc(
                852,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {"session": "reload_sess", "code": "print(buggy_first_mod.run_task())"},
                },
            )
            t_bf2 = r_bf2["result"]["content"][0]["text"]
            assert r_bf2["result"]["isError"] is False and "[reloaded] buggy_first_mod" in t_bf2 and "BUG_FIXED_OK" in t_bf2, t_bf2

            # Broken edit surfaces SyntaxError, then subsequent fix reloads cleanly
            with open(mod_path, "w", encoding="utf-8") as fh:
                fh.write("def compute(:\n")
            st = os.stat(mod_path)
            os.utime(mod_path, (st.st_atime, st.st_mtime + 4.0))
            r_m_err = rpc(86, "tools/call", {"name": "py_exec", "arguments": {"session": "reload_sess", "code": "print(compute())"}})
            assert r_m_err["result"]["isError"] is True and "SyntaxError" in r_m_err["result"]["content"][0]["text"], r_m_err

            with open(mod_path, "w", encoding="utf-8") as fh:
                fh.write("def compute():\n    return 123\n")
            st = os.stat(mod_path)
            os.utime(mod_path, (st.st_atime, st.st_mtime + 6.0))
            r_m_fix = rpc(87, "tools/call", {"name": "py_exec", "arguments": {"session": "reload_sess", "code": "print(compute())"}})
            assert r_m_fix["result"]["isError"] is False and "123" in r_m_fix["result"]["content"][0]["text"], r_m_fix

            # Release worker cwd handle on tmpdir before Windows removes TemporaryDirectory
            rpc(88, "tools/call", {"name": "py_reset", "arguments": {"session": "reload_sess"}})

    def test_05_parallel_sessions_isolation(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 5. Parallel named sessions + isolation
        t0 = time.perf_counter()
        send_raw(9, "tools/call", {"name": "py_exec", "arguments": {"session": "alpha", "code": "import time; tag='A'; time.sleep(0.45); print(tag)"}})
        send_raw(10, "tools/call", {"name": "py_exec", "arguments": {"session": "beta", "code": "import time; tag='B'; time.sleep(0.45); print(tag)"}})
        res_a = recv_raw()
        res_b = recv_raw()
        elapsed = time.perf_counter() - t0
        by_id = {res_a["id"]: res_a, res_b["id"]: res_b}
        print(f"parallel sessions elapsed: {elapsed:.2f}s | alpha={by_id[9]['result']['content'][0]['text']} | beta={by_id[10]['result']['content'][0]['text']}")
        assert by_id[9]["result"]["content"][0]["text"] == "A"
        assert by_id[10]["result"]["content"][0]["text"] == "B"
        assert elapsed < 0.85, f"Expected parallel execution < 0.85s, got {elapsed:.2f}s"

        # Verify isolation between alpha and beta
        r_iso = rpc(11, "tools/call", {"name": "py_exec", "arguments": {"session": "alpha", "code": "print(tag, 'x' in globals())"}})
        assert r_iso["result"]["content"][0]["text"] == "A False", r_iso

    def test_06_worker_crash_stderr(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 6. Worker crash captures real stderr
        r_crash = rpc(
            12,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {"session": "beta", "code": "import os; os.write(2, b'FATAL_NATIVE_BOOM\\n'); os._exit(2)"},
            },
        )
        t_crash = r_crash["result"]["content"][0]["text"]
        print("crash stderr capture:", t_crash.replace("\n", " | "))
        assert r_crash["result"]["isError"] is True and "FATAL_NATIVE_BOOM" in t_crash, t_crash

    def test_07_errors_bad_cwd_timeout(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 7. Error handling & bad cwd & timeout
        r_bad = rpc(13, "tools/call", {"name": "py_exec", "arguments": {"code": "1", "cwd": os.path.join(BASE, "_no_such_dir_")}})
        assert r_bad["result"]["isError"] is True

        r_to = rpc(
            14,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "beta",
                    "code": (
                        "import sys, time\n"
                        "def hung_spot():\n"
                        "    time.sleep(5)\n"
                        "print('\\n'.join(f'TO_{i:04d}_' + 'w'*40 for i in range(120)))\n"
                        "print('STEP_1_DONE')\n"
                        "sys.stdout.write('STEP_2_UNFLUSHED')\n"
                        "sys.stderr.write('PARTIAL_ERR_UNFLUSHED')\n"
                        "hung_spot()\n"
                    ),
                    "max_chars": 2000,
                    "timeout": 1.2,
                },
            },
        )
        t_to = r_to["result"]["content"][0]["text"]
        print("timeout partial+stack len:", len(t_to))
        assert r_to["result"]["isError"] is True and "Timed out after 1.2s" in t_to, t_to
        assert "TO_0000_" in t_to and "STEP_1_DONE" in t_to and "STEP_2_UNFLUSHED" in t_to and "PARTIAL_ERR_UNFLUSHED" in t_to, t_to
        assert "truncated on timeout" in t_to and "hung_spot" in t_to and "_last_out" not in t_to, t_to

        # Verify session beta recovers cleanly right after timeout, and CPU spin-loops also capture partial stdout + stack
        r_to_rec = rpc(141, "tools/call", {"name": "py_exec", "arguments": {"session": "beta", "code": "print('RECOVERED_OK')"}})
        assert r_to_rec["result"]["isError"] is False and r_to_rec["result"]["content"][0]["text"] == "RECOVERED_OK", r_to_rec

        r_cpu = rpc(
            142,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "beta",
                    "code": (
                        "def spin_forever():\n"
                        "    n = 0\n"
                        "    while True:\n"
                        "        n += 1\n"
                        "print('CPU_SPIN_STARTED')\n"
                        "spin_forever()\n"
                    ),
                    "timeout": 1,
                },
            },
        )
        t_cpu = r_cpu["result"]["content"][0]["text"]
        assert r_cpu["result"]["isError"] is True and "CPU_SPIN_STARTED" in t_cpu and "spin_forever" in t_cpu, t_cpu

    def test_08_reset_single_vs_all(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 8. Reset single session vs all sessions
        r_rst1 = rpc(15, "tools/call", {"name": "py_reset", "arguments": {"session": "alpha"}})
        assert "alpha" in r_rst1["result"]["content"][0]["text"]
        r_chk = rpc(16, "tools/call", {"name": "py_exec", "arguments": {"session": "alpha", "code": "print('tag' in globals())"}})
        assert r_chk["result"]["content"][0]["text"] == "False"

        r_rst_all = rpc(17, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        assert "All" in r_rst_all["result"]["content"][0]["text"]
        r_chk_def = rpc(18, "tools/call", {"name": "py_exec", "arguments": {"code": "print('x' in globals())"}})
        assert r_chk_def["result"]["content"][0]["text"] == "False"

    def test_09_ansi_utf8_cap(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        # 9. v3.0: ANSI stripping + UTF-8 byte-safe 8800B default cap
        r_ansi = rpc(
            19,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": (
                        "print('\\x1b[31mRED_ERR\\x1b[0m and \\x1b[32mGREEN_OK\\x1b[0m')\n"
                        "print('Tiếng Việt có dấu ' * 400)\n"
                    )
                },
            },
        )
        t_ansi = r_ansi["result"]["content"][0]["text"]
        assert r_ansi["result"]["isError"] is False, t_ansi
        assert "\x1b" not in t_ansi and "RED_ERR and GREEN_OK" in t_ansi, t_ansi[:200]
        assert len(t_ansi.encode("utf-8")) <= 9200 and "[overflow:" in t_ansi, len(t_ansi.encode("utf-8"))

    def test_10_search_suite(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 10. v3.0: Search suite (glob alternation, mtime sort, grep modes, fuzzy_files, batch_search, read-only git guard)
        os.makedirs(os.path.join(tmpdir, "src"), exist_ok=True)
        os.makedirs(os.path.join(tmpdir, ".git"), exist_ok=True)
        p_a = os.path.join(tmpdir, "src", "alpha_service.py")
        p_b = os.path.join(tmpdir, "src", "beta_routes.ts")
        p_c = os.path.join(tmpdir, "src", "game_loop.luau")
        p_md = os.path.join(tmpdir, "README.md")
        p_json = os.path.join(tmpdir, "package.json")
        with open(p_a, "w", encoding="utf-8") as fh:
            fh.write(
                "MAX_RETRY = 3\n\n"
                "class AlphaService:\n"
                "    def run(self):\n"
                "        return 'TOKEN_XYZ'\n\n"
                "def helper_fn():\n"
                "    return 1\n"
            )
        with open(p_b, "w", encoding="utf-8") as fh:
            fh.write(
                "export interface UserCfg { id: string }\n"
                "export async function fetchUser(id: string) {\n"
                "  return 'TOKEN_XYZ';\n"
                "}\n"
                "app.get('/health', (req, res) => {\n"
                "  res.send('ok');\n"
                "});\n"
                "describe('users', () => {\n"
                "  it('loads', () => {});\n"
                "});\n"
            )
        with open(p_c, "w", encoding="utf-8") as fh:
            fh.write(
                "local function tick(dt)\n"
                "  return dt * 2\n"
                "end\n"
            )
        with open(p_md, "w", encoding="utf-8") as fh:
            fh.write("# Intro\nHello\n## Usage\nRun it\n")
        with open(p_json, "w", encoding="utf-8") as fh:
            fh.write('{\n  "name": "demo-app",\n  "scripts": {"test": "echo ok"}\n}\n')
        # Make p_b newest
        st_b = os.stat(p_b)
        os.utime(p_b, (st_b.st_atime, st_b.st_mtime + 10.0))

        r_v3_search = rpc(
            20,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "cwd": tmpdir,
                    "code": (
                        "ff = find_files('*.py|*.ts', sort_by='mtime')\n"
                        "assert ff[0].endswith('beta_routes.ts') and len(ff) == 2, ff\n"
                        "fz = fuzzy_files('betaroute')\n"
                        "assert fz and fz[0].endswith('beta_routes.ts'), fz\n"
                        "gf = grep('TOKEN_XYZ', output_mode='files_with_matches')\n"
                        "assert len(gf) == 2, gf\n"
                        "gc = grep('TOKEN_XYZ', file_type='py', output_mode='count')\n"
                        "assert len(gc) == 1 and gc[0][1] == 1, gc\n"
                        "bs = batch_search([\n"
                        "  {'type': 'text', 'pattern': 'TOKEN_XYZ', 'output_mode': 'count'},\n"
                        "  {'type': 'fuzzy', 'pattern': 'alpha'},\n"
                        "  {'type': 'glob', 'pattern': '*.luau'},\n"
                        "])\n"
                        "assert 'alpha_service.py' in bs and 'game_loop.luau' in bs, bs\n"
                        "print('SEARCH_SUITE_OK')\n"
                    ),
                },
            },
        )
        assert r_v3_search["result"]["isError"] is False and "SEARCH_SUITE_OK" in r_v3_search["result"]["content"][0]["text"], r_v3_search

    def test_11_git_guard(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 11. v3.0: Read-only git security guard rejects mutating/dangerous commands
        r_git_guard = rpc(
            21,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "bad_cmds = [\n"
                        "  ('commit', '-m', 'evil'),\n"
                        "  ('branch', '-D', 'main'),\n"
                        "  ('branch', 'new_branch'),\n"
                        "  ('remote', 'add', 'x', 'y'),\n"
                        "  ('-c', 'core.pager=calc', 'status'),\n"
                        "  ('diff', '--ext-diff'),\n"
                        "]\n"
                        "for c in bad_cmds:\n"
                        "    try:\n"
                        "        git(*c)\n"
                        "        raise AssertionError(f'Should block {c}')\n"
                        "    except ValueError:\n"
                        "        pass\n"
                        "print('GIT_GUARD_OK')\n"
                    ),
                },
            },
        )
        assert r_git_guard["result"]["isError"] is False and "GIT_GUARD_OK" in r_git_guard["result"]["content"][0]["text"], r_git_guard

    def test_12_outline_read_slices(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 12. v3.0: outline() & read_slices() across Python, TS, Luau, MD, JSON
        r_out = rpc(
            22,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "ol = outline(['src/alpha_service.py', 'src/beta_routes.ts', 'src/game_loop.luau', 'README.md', 'package.json'])\n"
                        "assert 'class AlphaService' in ol and 'def run(self)' in ol and 'const MAX_RETRY' in ol, ol\n"
                        "assert 'interface UserCfg' in ol and 'fn fetchUser' in ol and 'route get' in ol and 'test describe' in ol, ol\n"
                        "assert 'fn tick(dt)' in ol and '# Intro' in ol and '\"scripts\"' in ol, ol\n"
                        "sl = read_slices([{'path': 'src/alpha_service.py', 'ranges': [(3, 5)]}, ('README.md', 1, 2)])\n"
                        "assert '3: class AlphaService:' in sl and '1: # Intro' in sl, sl\n"
                        "print('OUTLINE_SLICES_OK')\n"
                    ),
                },
            },
        )
        assert r_out["result"]["isError"] is False and "OUTLINE_SLICES_OK" in r_out["result"]["content"][0]["text"], r_out

    def test_13_apply_edits_core(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 13. v3.0: apply_edits() — CRLF/BOM preservation, drift auto-recovery, atomic rollback,
        #     best_effort, workspace boundary & .git block, create/dry_run/verify
        crlf_bom_path = os.path.join(tmpdir, "win_bom.txt")
        with open(crlf_bom_path, "wb") as fh:
            fh.write(b"\xef\xbb\xbfline1\r\nline2\r\nline3\r\nline4\r\nTARGET_LINE\r\nline6\r\n")

        r_edits = rpc(
            23,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "# 13a: Atomic rollback (1 valid + 1 missing target -> 0 files modified)\n"
                        "res_abort = apply_edits([\n"
                        "  {'path': 'win_bom.txt', 'hunks': [{'target': 'TARGET_LINE', 'replacement': 'CHANGED'}]},\n"
                        "  {'path': 'README.md', 'hunks': [{'target': 'NON_EXISTENT_BLOCK', 'replacement': 'X'}]},\n"
                        "])\n"
                        "assert not res_abort.ok and len(res_abort.applied) == 0, res_abort\n"
                        "assert b'TARGET_LINE' in open('win_bom.txt', 'rb').read()\n"
                        "\n"
                        "# 13b: Workspace escape and .git write blocked\n"
                        "res_esc = apply_edits([{'path': '../outside_escape.txt', 'create': 'nope'}])\n"
                        "assert not res_esc.ok and 'Blocked write outside' in res_esc, res_esc\n"
                        "res_git = apply_edits([{'path': '.git/config', 'create': 'nope', 'overwrite': True}])\n"
                        "assert not res_git.ok and '.git' in res_git, res_git\n"
                        "\n"
                        "# 13c: Drift auto-recovery + CRLF/BOM fidelity + create + inline verify\n"
                        "res_ok = apply_edits([\n"
                        "  {'path': 'win_bom.txt', 'hunks': [{'target': 'TARGET_LINE', 'replacement': 'UPDATED_LINE', 'start_line': 1, 'end_line': 2}]},\n"
                        "  {'path': 'src/new_file.py', 'create': 'VALUE = 123\\n'},\n"
                        "], diff=True, verify='python -c \"import src.new_file as m; assert m.VALUE == 123; print(123)\"')\n"
                        "assert res_ok.ok and res_ok.verify_ok is True and 'drifted' in res_ok, res_ok\n"
                        "raw_after = open('win_bom.txt', 'rb').read()\n"
                        "assert raw_after.startswith(b'\\xef\\xbb\\xbf') and b'UPDATED_LINE\\r\\n' in raw_after, raw_after\n"
                        "\n"
                        "# 13d: best_effort commits valid file and reports closest-line hint for failed file\n"
                        "res_be = apply_edits([\n"
                        "  {'path': 'src/new_file.py', 'hunks': [{'target': 'VALUE = 123', 'replacement': 'VALUE = 456'}]},\n"
                        "  {'path': 'README.md', 'hunks': [{'target': '# IntrX', 'replacement': '# Fixed'}]},\n"
                        "], best_effort=True)\n"
                        "assert not res_be.ok and 'src/new_file.py' in res_be.applied and 'Closest match' in res_be, res_be\n"
                        "assert 'VALUE = 456' in open('src/new_file.py').read()\n"
                        "print('APPLY_EDITS_OK')\n"
                    ),
                },
            },
        )
        assert r_edits["result"]["isError"] is False and "APPLY_EDITS_OK" in r_edits["result"]["content"][0]["text"], r_edits

    def test_14_run_checks(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 14. v3.0: run_checks() concurrent + compact pass + head-tail fail + ANSI strip
        r_chk_cmd = rpc(
            24,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "import time\n"
                        "t0 = time.perf_counter()\n"
                        "cr = run_checks([\n"
                        "  {'name': 'sleep_ok_1', 'cmd': 'python -c \"import time; time.sleep(0.35); print(1)\"'},\n"
                        "  {'name': 'sleep_ok_2', 'cmd': 'python -c \"import time; time.sleep(0.35); print(2)\"'},\n"
                        "  {'name': 'fail_ansi', 'cmd': 'python -c \"import sys; print(\\\\\"\\\\x1b[31mFAIL_HEAD\\\\x1b[0m\\\\\"); sys.exit(2)\"'},\n"
                        "], concurrency=3)\n"
                        "dt = time.perf_counter() - t0\n"
                        "assert (not cr.ok) and cr.passed == 2 and cr.failed == 1, cr\n"
                        "assert dt < 2.5 and '[PASS' in cr and '[FAIL exit=2' in cr and 'FAIL_HEAD' in cr and '\\x1b' not in cr, (dt, cr)\n"
                        "assert len(_checks_last) == 3\n"
                        "print('RUN_CHECKS_OK', round(dt, 2))\n"
                    ),
                },
            },
        )
        assert r_chk_cmd["result"]["isError"] is False and "RUN_CHECKS_OK" in r_chk_cmd["result"]["content"][0]["text"], r_chk_cmd

    def test_15_session_start_hook(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 15. v3.0: session_start.py hook (workspace snapshot + oversized rule warning + home root skip)
        with open(os.path.join(tmpdir, "AGENTS.md"), "w", encoding="utf-8") as fh:
            fh.write("# Huge rules\n" + ("rule line\n" * 1500))
        ss_script = os.path.join(BASE, "session_start.py")
        S.ss_script = ss_script
        hp1 = subprocess.run(
            [sys.executable, "-u", ss_script],
            input=json.dumps({"workspaceDir": tmpdir}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        )
        assert hp1.returncode == 0, hp1.stderr
        h1_json = json.loads(hp1.stdout.strip())
        snap_msg = h1_json["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "[code-mode startup snapshot]" in snap_msg and "Node(demo-app" in snap_msg, snap_msg
        assert "[code-mode rule-limit]" in snap_msg and "AGENTS.md" in snap_msg, snap_msg
        assert len(snap_msg.encode("utf-8")) <= 1500, len(snap_msg.encode("utf-8"))

        # Home dir must emit {} (skip scanning user home!)
        hp_home = subprocess.run(
            [sys.executable, "-u", ss_script],
            input=json.dumps({"cwd": os.path.expanduser("~")}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        )
        assert hp_home.returncode == 0 and hp_home.stdout.strip() == "{}", hp_home.stdout

    def test_16_session_start_nonblocking(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        ss_script = S.ss_script
        # 16. v3.1: Non-blocking session_start.py when stdin stays open after JSON
        hp_open = subprocess.Popen(
            [sys.executable, "-u", ss_script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            hp_open.stdin.write(json.dumps({"workspaceDir": tmpdir}))
            hp_open.stdin.flush()
            # Intentionally do NOT close stdin before waiting!
            out_line = hp_open.stdout.readline()
            hp_open.wait(timeout=2.0)
            assert "[code-mode startup snapshot]" in out_line, out_line
        finally:
            try:
                hp_open.stdin.close()
            except Exception:
                pass

    def test_17_shared_output_budget(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 17. v3.1: Shared 8800B UTF-8 budget across simultaneous stdout + stderr
        r_shared = rpc(
            26,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "import sys\n"
                        "print('OUT_LINE_' + 'A'*70 + '\\n' + ('O'*70 + '\\n')*110)\n"
                        "sys.stderr.write('ERR_LINE_' + 'B'*70 + '\\n' + ('E'*70 + '\\n')*110)\n"
                    ),
                },
            },
        )
        t_shared = r_shared["result"]["content"][0]["text"]
        shared_bytes = len(t_shared.encode("utf-8"))
        assert shared_bytes <= 9100 and "_last_out" in t_shared and "_last_err" in t_shared, (shared_bytes, t_shared[:200])

    def test_18_indent_tolerant_undo(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 18. v3.1: Indent-tolerant auto-matching + undo_edits() restoring modified & created files
        r_undo = rpc(
            27,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "import os\n"
                        "before_alpha = open('src/alpha_service.py', 'rb').read()\n"
                        "# Target is written at 0-space indent while actual method in alpha_service.py is 4-space indented!\n"
                        "res_ind = apply_edits([\n"
                        "  {'path': 'src/alpha_service.py', 'hunks': [{\n"
                        "      'target': \"def run(self):\\n    return 'TOKEN_XYZ'\",\n"
                        "      'replacement': \"def run(self):\\n    val = 999\\n    return val\",\n"
                        "  }]},\n"
                        "  {'path': 'src/temp_undo_file.py', 'create': 'TEMP = True\\n'},\n"
                        "])\n"
                        "assert res_ind.ok and 'auto-indented' in res_ind, res_ind\n"
                        "edited_txt = open('src/alpha_service.py', encoding='utf-8').read()\n"
                        "assert '    def run(self):\\n        val = 999\\n        return val' in edited_txt, edited_txt\n"
                        "assert os.path.exists('src/temp_undo_file.py')\n"
                        "\n"
                        "# Now revert via undo_edits() -> exact bytes restored & temp file deleted!\n"
                        "u_res = undo_edits()\n"
                        "assert u_res.ok and not os.path.exists('src/temp_undo_file.py'), u_res\n"
                        "assert open('src/alpha_service.py', 'rb').read() == before_alpha\n"
                        "print('INDENT_AND_UNDO_OK')\n"
                    ),
                },
            },
        )
        assert r_undo["result"]["isError"] is False and "INDENT_AND_UNDO_OK" in r_undo["result"]["content"][0]["text"], r_undo

    def test_19_gitignore_aware_search(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 19. v3.1: .gitignore-aware find_files, fuzzy_files, and grep inside a Git repo
        import shutil as _shutil
        git_bin = _shutil.which("git")
        if git_bin:
            # Remove empty dummy .git folder created earlier and init a real git repo
            _shutil.rmtree(os.path.join(tmpdir, ".git"), ignore_errors=True)
            subprocess.run([git_bin, "init", "-q"], cwd=tmpdir, check=True)
            os.makedirs(os.path.join(tmpdir, "custom_ignored_dir"), exist_ok=True)
            with open(os.path.join(tmpdir, ".gitignore"), "w", encoding="utf-8") as fh:
                fh.write("custom_ignored_dir/\n")
            with open(os.path.join(tmpdir, "custom_ignored_dir", "secret_gen.py"), "w", encoding="utf-8") as fh:
                fh.write("TOKEN_XYZ = 'SECRET_IGNORED_SENTINEL_99'\n")

            r_gi = rpc(
                28,
                "tools/call",
                {
                    "name": "py_exec",
                    "arguments": {
                        "session": "v3test",
                        "code": (
                            "ff_def = find_files('*.py')\n"
                            "ff_all = find_files('*.py', respect_gitignore=False)\n"
                            "assert not any('secret_gen.py' in p for p in ff_def), ff_def\n"
                            "assert any('secret_gen.py' in p for p in ff_all), ff_all\n"
                            "fz_def = fuzzy_files('secret_gen')\n"
                            "assert not fz_def, fz_def\n"
                            "g_def = grep('SECRET_IGNORED_SENTINEL_99')\n"
                            "g_all = grep('SECRET_IGNORED_SENTINEL_99', respect_gitignore=False)\n"
                            "assert len(g_def) == 0 and len(g_all) == 1, (g_def, g_all)\n"
                            "print('GITIGNORE_OK')\n"
                        ),
                    },
                },
            )
            assert r_gi["result"]["isError"] is False and "GITIGNORE_OK" in r_gi["result"]["content"][0]["text"], r_gi

    def test_20_cm_helpers_cli(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 20. v3.1: CLI entrypoint on cm_helpers.py (for swarm workers without MCP)
        cm_cli = subprocess.run(
            [sys.executable, "-u", os.path.join(BASE, "cm_helpers.py"), "outline", "src/alpha_service.py"],
            cwd=tmpdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        assert cm_cli.returncode == 0 and "class AlphaService" in cm_cli.stdout, cm_cli.stdout + cm_cli.stderr

    def test_21_apply_edits_aliases(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 21. v3.1.1: Forgiving apply_edits aliases (flat old/new, single dict, file/edits/search/replace, tuple, map, conflict check)
        r_alias = rpc(
            29,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "code": (
                        "# 21a: Flat single dict (no outer list, no hunks wrapper, old/new keys)\n"
                        "a1 = apply_edits({'path': 'src/new_file.py', 'old': 'VALUE = 456', 'new': 'VALUE = 700'})\n"
                        "assert a1.ok and 'VALUE = 700' in open('src/new_file.py').read(), a1\n"
                        "# 21b: file + edits + (old, new) tuple + search/replace\n"
                        "a2 = apply_edits([\n"
                        "  {'file': 'src/new_file.py', 'edits': [('VALUE = 700', 'VALUE = 800')]},\n"
                        "  {'filePath': 'README.md', 'changes': [{'search': 'Hello', 'replace': 'Hi there'}]},\n"
                        "])\n"
                        "assert a2.ok and 'VALUE = 800' in open('src/new_file.py').read() and 'Hi there' in open('README.md').read(), a2\n"
                        "# 21c: Dict mapping {path: [(old, new)]} + undo_edits()\n"
                        "a3 = apply_edits({'src/new_file.py': [('VALUE = 800', 'VALUE = 900')]})\n"
                        "assert a3.ok and 'VALUE = 900' in open('src/new_file.py').read(), a3\n"
                        "u3 = undo_edits()\n"
                        "assert u3.ok and 'VALUE = 800' in open('src/new_file.py').read(), u3\n"
                        "# 21d: Conflicting target vs old produces clear hint\n"
                        "a_bad = apply_edits([{'path': 'src/new_file.py', 'target': 'A', 'old': 'B', 'new': 'C'}])\n"
                        "assert not a_bad.ok and 'Conflicting' in a_bad and 'apply_edits(' in a_bad, a_bad\n"
                        "print('ALIASES_OK')\n"
                    ),
                },
            },
        )
        assert r_alias["result"]["isError"] is False and "ALIASES_OK" in r_alias["result"]["content"][0]["text"], r_alias

    def test_22_cm_helpers_hot_reload(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 22. v3.1.1: Live zero-data-loss hot-reload of cm_helpers.py inside an already-open session
        hot_dir = os.path.join(tmpdir, "hot_srv")
        os.makedirs(hot_dir, exist_ok=True)
        for fn in ("server.py", "worker.py", "cm_helpers.py"):
            _shutil.copy2(os.path.join(BASE, fn), os.path.join(hot_dir, fn))
        hot_proc = subprocess.Popen(
            [sys.executable, "-u", os.path.join(hot_dir, "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            def hot_rpc(rid, method, params=None):
                m = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    m["params"] = params
                hot_proc.stdin.write(json.dumps(m) + "\n")
                hot_proc.stdin.flush()
                return json.loads(hot_proc.stdout.readline())

            hot_rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "hot"}})
            h1 = hot_rpc(2, "tools/call", {"name": "py_exec", "arguments": {"code": "ram_keep = [10, 20, 30]\nprint('HOT_INIT', sum(ram_keep))"}})
            assert "HOT_INIT 60" in h1["result"]["content"][0]["text"], h1

            # Append a new helper to hot_dir/cm_helpers.py and bump mtime while hot_proc worker stays alive!
            hot_cm = os.path.join(hot_dir, "cm_helpers.py")
            cm_src = open(hot_cm, "r", encoding="utf-8").read()
            cm_src = cm_src.replace(
                '"strip_ansi": strip_ansi,',
                '"strip_ansi": strip_ansi,\n        "live_ping": lambda: "PONG_LIVE_311",',
            )
            with open(hot_cm, "w", encoding="utf-8") as fh:
                fh.write(cm_src)
            st_cm = os.stat(hot_cm)
            os.utime(hot_cm, (st_cm.st_atime, st_cm.st_mtime + 3.0))

            h2 = hot_rpc(3, "tools/call", {"name": "py_exec", "arguments": {"code": "print(live_ping(), sum(ram_keep))"}})
            t_h2 = h2["result"]["content"][0]["text"]
            assert h2["result"]["isError"] is False and "[reloaded] cm_helpers" in t_h2 and "PONG_LIVE_311 60" in t_h2, t_h2
            hot_rpc(4, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        finally:
            try:
                hot_proc.stdin.close()
                hot_proc.wait(timeout=5)
            except Exception:
                hot_proc.kill()

    def test_23_installer_lazy_eager_doctor(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 23. v3.1.2: install_antigravity.py --lazy / --eager persistence & --doctor warnings (isolated HOME)
        fake_home = os.path.join(tmpdir, "fake_home")
        S.fake_home = fake_home
        os.makedirs(fake_home, exist_ok=True)
        inst_env = os.environ.copy()
        S.inst_env = inst_env
        inst_env["HOME"] = fake_home
        inst_env["USERPROFILE"] = fake_home
        inst_env.pop("CODEMODE_TOOL_LOADING", None)
        inst_script = os.path.join(BASE, "install_antigravity.py")
        S.inst_script = inst_script
        mcp_cfg = os.path.join(fake_home, ".gemini", "config", "mcp_config.json")
        S.mcp_cfg = mcp_cfg

        # Fresh install defaults to eager
        p1 = subprocess.run([sys.executable, "-u", inst_script, "--write"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p1.returncode == 0, (p1.stdout, p1.stderr)
        c1 = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert c1["mcpServers"]["code-mode"]["tools"]["py_exec"]["eager"] is True, c1

        # Switch to lazy
        p2 = subprocess.run([sys.executable, "-u", inst_script, "--write", "--lazy"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p2.returncode == 0, (p2.stdout, p2.stderr)
        c2 = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert "tools" not in c2["mcpServers"]["code-mode"], c2

        # Subsequent --write without flags preserves lazy
        p3 = subprocess.run([sys.executable, "-u", inst_script, "--write"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p3.returncode == 0, (p3.stdout, p3.stderr)
        c3 = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert "tools" not in c3["mcpServers"]["code-mode"], c3

        # Simulate overlapping agy-fast plugin -> doctor stays HEALTHY (rc=0) and emits [WARN]
        os.makedirs(os.path.join(fake_home, ".gemini", "config", "plugins", "agy-fast"), exist_ok=True)
        p4 = subprocess.run([sys.executable, "-u", inst_script, "--doctor"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p4.returncode == 0 and "HEALTHY" in p4.stdout and "loading=lazy" in p4.stdout and "[WARN]" in p4.stdout, (p4.stdout, p4.stderr)

        # With overlapping agy-fast plugin, --write --eager fails closed (exit 2) unless --unsafe-force-eager is passed
        p5_refuse = subprocess.run([sys.executable, "-u", inst_script, "--write", "--eager"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p5_refuse.returncode == 2 and "Refusing --eager" in p5_refuse.stderr, (p5_refuse.returncode, p5_refuse.stdout, p5_refuse.stderr)
        p5 = subprocess.run([sys.executable, "-u", inst_script, "--write", "--eager", "--unsafe-force-eager"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p5.returncode == 0, (p5.stdout, p5.stderr)
        c5 = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert c5["mcpServers"]["code-mode"]["tools"]["py_exec"]["eager"] is True, c5
        p6 = subprocess.run([sys.executable, "-u", inst_script, "--tool-loading=bogus"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        assert p6.returncode == 2, (p6.returncode, p6.stderr)
        print("installer lazy/eager + doctor checks: OK")

    def test_24_venv_awareness(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 24. v3.2.0: .venv awareness (use_venv, venv_exec, run_checks auto-.venv)
        vproj = os.path.join(tmpdir, "vproj")
        os.makedirs(vproj, exist_ok=True)
        vdir = os.path.join(vproj, ".venv")
        vp = subprocess.run([sys.executable, "-m", "venv", "--without-pip", vdir], capture_output=True, text=True, timeout=30)
        assert vp.returncode == 0, (vp.stdout, vp.stderr)
        if os.name == "nt":
            sp_dir = os.path.join(vdir, "Lib", "site-packages")
        else:
            lib_sub = [d for d in os.listdir(os.path.join(vdir, "lib")) if d.startswith("python")][0]
            sp_dir = os.path.join(vdir, "lib", lib_sub, "site-packages")
        os.makedirs(sp_dir, exist_ok=True)
        with open(os.path.join(sp_dir, "vproj_only_mod.py"), "w", encoding="utf-8") as fh:
            fh.write("MAGIC_TOKEN = 'FROM_PROJECT_VENV_320'\n")
        r_venv = rpc(
            30,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v32venv",
                    "cwd": vproj,
                    "code": (
                        "vr = venv_exec('import vproj_only_mod; print(vproj_only_mod.MAGIC_TOKEN)')\n"
                        "assert vr.ok and 'FROM_PROJECT_VENV_320' in vr, vr\n"
                        "rc = run_checks([\"python -c \\\"import vproj_only_mod; print(vproj_only_mod.MAGIC_TOKEN)\\\"\"], compact=False)\n"
                        "assert rc.ok and 'FROM_PROJECT_VENV_320' in rc, rc\n"
                        "info = use_venv()\n"
                        "import vproj_only_mod\n"
                        "assert info['in_process'] is True and vproj_only_mod.MAGIC_TOKEN == 'FROM_PROJECT_VENV_320', info\n"
                        "print('VENV_320_OK')"
                    ),
                },
            },
        )
        assert r_venv["result"]["isError"] is False and "VENV_320_OK" in r_venv["result"]["content"][0]["text"], r_venv
        rpc(31, "tools/call", {"name": "py_reset", "arguments": {"session": "v32venv"}})
        print("venv helpers + run_checks auto-.venv: OK")

    def test_25_git_diff_summary_quota(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 25. v3.2.0: git_diff_summary fair quota (giant lockfile cannot starve middle code files)
        drepo = os.path.join(tmpdir, "diffrepo")
        S.drepo = drepo
        os.makedirs(drepo, exist_ok=True)
        for gcmd in (
            ["git", "init"],
            ["git", "config", "user.name", "Test"],
            ["git", "config", "user.email", "test@example.com"],
        ):
            subprocess.run(gcmd, cwd=drepo, capture_output=True, check=True)
        open(os.path.join(drepo, "alpha.py"), "w", encoding="utf-8").write("def alpha():\n    return 1\n")
        open(os.path.join(drepo, "CombatAnimationService.luau"), "w", encoding="utf-8").write("local function play()\n    return 'old'\nend\n")
        open(os.path.join(drepo, "package-lock.json"), "w", encoding="utf-8").write('{"lock": 1}\n')
        open(os.path.join(drepo, "zeta.py"), "w", encoding="utf-8").write("def zeta():\n    return 9\n")
        subprocess.run(["git", "add", "."], cwd=drepo, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=drepo, capture_output=True, check=True)
        open(os.path.join(drepo, "alpha.py"), "w", encoding="utf-8").write("def alpha():\n    return 111\n")
        open(os.path.join(drepo, "CombatAnimationService.luau"), "w", encoding="utf-8").write("local function play()\n    return 'NEW_COMBAT_ANIM_320'\nend\n")
        open(os.path.join(drepo, "package-lock.json"), "w", encoding="utf-8").write("\n".join('"pkg_%04d": "1.0.0",' % i for i in range(600)) + "\n")
        open(os.path.join(drepo, "zeta.py"), "w", encoding="utf-8").write("def zeta():\n    return 999\n")
        r_diff = rpc(
            32,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "cwd": drepo,
                    "code": (
                        "ds = git_diff_summary(max_bytes=5000)\n"
                        "assert 'alpha.py' in ds and 'CombatAnimationService.luau' in ds and 'zeta.py' in ds, ds\n"
                        "assert 'NEW_COMBAT_ANIM_320' in ds, ds\n"
                        "assert '[deprioritized 1 bulky/lockfile(s)]' in ds and 'package-lock.json' in ds, ds\n"
                        "assert len(ds.encode('utf-8')) <= 5000, len(ds.encode('utf-8'))\n"
                        "ds_stat = git_diff_summary(stat_only=True)\n"
                        "assert 'CombatAnimationService.luau' in ds_stat and 'diff --git' not in ds_stat, ds_stat\n"
                        "print('DIFF_SUMMARY_320_OK')"
                    ),
                },
            },
        )
        assert r_diff["result"]["isError"] is False and "DIFF_SUMMARY_320_OK" in r_diff["result"]["content"][0]["text"], r_diff
        print("git_diff_summary fair quota: OK")

    def test_26_reset_true_single_call(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 26. v3.2.0: py_exec(..., reset=True) single-call reset + execution
        r_s1 = rpc(33, "tools/call", {"name": "py_exec", "arguments": {"session": "rst1", "code": "stale_flag = 12345\nprint(stale_flag)"}})
        assert "12345" in r_s1["result"]["content"][0]["text"], r_s1
        r_s2 = rpc(
            34,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "rst1",
                    "reset": True,
                    "code": "assert 'stale_flag' not in globals()\nprint('SINGLE_CALL_RESET_OK')",
                },
            },
        )
        assert r_s2["result"]["isError"] is False and "SINGLE_CALL_RESET_OK" in r_s2["result"]["content"][0]["text"], r_s2
        rpc(35, "tools/call", {"name": "py_reset", "arguments": {"session": "rst1"}})
        print("py_exec single-call reset: OK")

    def test_27_apply_edits_abort_diag(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 27. v3.2.0: apply_edits rich abort diagnostics (duplicate context + best_effort tip)
        r_diag = rpc(
            36,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "session": "v3test",
                    "cwd": tmpdir,
                    "code": (
                        "open('ok_one.py', 'w').write('a = 1\\n')\n"
                        "open('dup_two.py', 'w').write('def f1():\\n    return 0\\n\\ndef f2():\\n    return 0\\n')\n"
                        "res = apply_edits([\n"
                        "    {'path': 'ok_one.py', 'old': 'a = 1', 'new': 'a = 2'},\n"
                        "    {'path': 'dup_two.py', 'old': '    return 0', 'new': '    return 1'},\n"
                        "])\n"
                        "assert not res.ok\n"
                        "assert 'L2 [' in res and 'L5 [' in res and 'def f1' in res and 'def f2' in res, res\n"
                        "assert 'best_effort=True' in res, res\n"
                        "assert open('ok_one.py').read() == 'a = 1\\n'\n"
                        "print('RICH_ABORT_DIAG_OK')"
                    ),
                },
            },
        )
        assert r_diag["result"]["isError"] is False and "RICH_ABORT_DIAG_OK" in r_diag["result"]["content"][0]["text"], r_diag
        print("apply_edits rich abort diagnostics: OK")

    def test_28_auto_heavy_host_eager_risk(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        inst_script = S.inst_script
        # 28. v3.2.0: --auto heavy-host resolution & SessionStart read-only eager-risk warning
        heavy_home = os.path.join(tmpdir, "heavy_home")
        heavy_cfg_dir = os.path.join(heavy_home, ".gemini", "config")
        os.makedirs(heavy_cfg_dir, exist_ok=True)
        heavy_mcp = os.path.join(heavy_cfg_dir, "mcp_config.json")
        heavy_servers = {"srv_%d" % i: {"command": "echo", "args": [str(i)]} for i in range(8)}
        open(heavy_mcp, "w", encoding="utf-8").write(json.dumps({"mcpServers": heavy_servers}, indent=2))
        h_env = os.environ.copy()
        h_env["HOME"] = heavy_home
        h_env["USERPROFILE"] = heavy_home
        h_env.pop("CODEMODE_TOOL_LOADING", None)
        # Default --write (auto) on 8-server host chooses lazy automatically
        ph1 = subprocess.run([sys.executable, "-u", inst_script, "--write"], env=h_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert ph1.returncode == 0, (ph1.stdout, ph1.stderr)
        hc1 = json.loads(open(heavy_mcp, "r", encoding="utf-8").read())
        assert "tools" not in hc1["mcpServers"]["code-mode"], hc1
        # Explicit --eager on heavy host fails closed (exit 2); --unsafe-force-eager writes eager and SessionStart emits read-only [code-mode eager-risk]
        ph2_refuse = subprocess.run([sys.executable, "-u", inst_script, "--write", "--eager"], env=h_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert ph2_refuse.returncode == 2 and "Refusing --eager" in ph2_refuse.stderr, (ph2_refuse.returncode, ph2_refuse.stdout, ph2_refuse.stderr)
        ph2 = subprocess.run([sys.executable, "-u", inst_script, "--write", "--eager", "--unsafe-force-eager"], env=h_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert ph2.returncode == 0, (ph2.stdout, ph2.stderr)
        before_raw = open(heavy_mcp, "r", encoding="utf-8").read()
        hook_p = subprocess.run(
            [sys.executable, "-u", os.path.join(BASE, "session_start.py")],
            input=json.dumps({"workspaceDir": BASE}),
            env=h_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        assert hook_p.returncode == 0 and "[code-mode eager-risk]" in hook_p.stdout, (hook_p.stdout, hook_p.stderr)
        assert open(heavy_mcp, "r", encoding="utf-8").read() == before_raw
        print("auto mode + read-only SessionStart eager-risk: OK")

    def test_29_swarm_worktree_isolation(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 29. v3.3.0: Swarm concurrent worktree auto-isolation on colliding 'default' session
        wt_a = os.path.join(tmpdir, "wt_alpha")
        wt_b = os.path.join(tmpdir, "wt_beta")
        os.makedirs(wt_a, exist_ok=True)
        os.makedirs(wt_b, exist_ok=True)
        # Warm default on wt_a first
        r_wa0 = rpc(40, "tools/call", {"name": "py_exec", "arguments": {"cwd": wt_a, "code": "owner = 'ALPHA'\nprint(owner)"}})
        assert r_wa0["result"]["isError"] is False and "ALPHA" in r_wa0["result"]["content"][0]["text"], r_wa0
        # Send two concurrent calls on 'default' from different worktrees without passing session
        t_sw = time.perf_counter()
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 41, "method": "tools/call",
            "params": {"name": "py_exec", "arguments": {"cwd": wt_a, "code": "import time, os\ntime.sleep(0.35)\nprint('A_DONE', owner, os.path.basename(os.getcwd()))"}},
        }) + "\n")
        proc.stdin.flush()
        time.sleep(0.06)
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 42, "method": "tools/call",
            "params": {"name": "py_exec", "arguments": {"cwd": wt_b, "code": "import os\nprint('B_DONE', 'owner' not in globals(), os.path.basename(os.getcwd()))"}},
        }) + "\n")
        proc.stdin.flush()
        sw_res = {}
        for _ in range(2):
            m = json.loads(proc.stdout.readline())
            sw_res[m["id"]] = m["result"]["content"][0]["text"]
        sw_elapsed = time.perf_counter() - t_sw
        assert "A_DONE ALPHA wt_alpha" in sw_res[41], sw_res[41]
        assert "B_DONE True wt_beta" in sw_res[42] and "[swarm] auto-isolated" in sw_res[42], sw_res[42]
        assert sw_elapsed < 1.2, f"Expected parallel swarm isolation, took {sw_elapsed:.2f}s"
        print("swarm concurrent worktree auto-isolation: OK (%.2fs)" % sw_elapsed)

    def test_30_swarm_session_lru(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 30. v3.3.0: Swarm 16-session pool with safe LRU idle eviction
        for si in range(17):
            rs = rpc(50 + si, "tools/call", {"name": "py_exec", "arguments": {"session": "sw_%02d" % si, "code": "print(%d)" % si}})
            assert rs["result"]["isError"] is False and str(si) in rs["result"]["content"][0]["text"], (si, rs)
        rpc(70, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        print("swarm 17-session LRU eviction: OK")

    def test_31_swarm_worktree_detection(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        # 31. v3.3.0: Swarm git worktree detection in session_start.py
        wt_branch_dir = os.path.join(tmpdir, "worker_ui_wt")
        subprocess.run(["git", "worktree", "add", "-q", "-b", "swarm-ui-wt", wt_branch_dir], cwd=drepo, check=True)
        try:
            wh = subprocess.run(
                [sys.executable, "-u", os.path.join(BASE, "session_start.py")],
                input=json.dumps({"workspaceDir": wt_branch_dir}),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            )
            assert wh.returncode == 0 and "Swarm worktree:" in wh.stdout and "session=" in wh.stdout, (wh.stdout, wh.stderr)
            wh_msg = json.loads(wh.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            assert len(wh_msg.encode("utf-8")) <= 1500, len(wh_msg.encode("utf-8"))
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", wt_branch_dir], cwd=drepo, capture_output=True)
        print("swarm worktree startup hint: OK")

    def test_32_plugin_sandbox_cli(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        fake_home = S.fake_home
        drepo = S.drepo
        # 32. v3.3.0: Self-contained plugin sandbox CLI (diff, search --stdin, slices shorthand, edits --stdin --best-effort)
        bundled_cli = os.path.join(fake_home, ".gemini", "config", "plugins", "code-mode", "cm_helpers.py")
        bundled_hook = os.path.join(fake_home, ".gemini", "config", "plugins", "code-mode", "session_start.py")
        assert os.path.isfile(bundled_cli) and os.path.isfile(bundled_hook), (bundled_cli, bundled_hook)
        c_diff = subprocess.run([sys.executable, "-u", bundled_cli, "--cwd", drepo, "diff", "--stat-only"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        assert c_diff.returncode == 0 and "CombatAnimationService.luau" in c_diff.stdout and "diff --git" not in c_diff.stdout, (c_diff.stdout, c_diff.stderr)
        c_search = subprocess.run(
            [sys.executable, "-u", bundled_cli, "--cwd", drepo, "search", "--stdin"],
            input=json.dumps([{"type": "text", "pattern": "NEW_COMBAT_ANIM_320"}]),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        assert c_search.returncode == 0 and "CombatAnimationService.luau" in c_search.stdout, (c_search.stdout, c_search.stderr)
        c_slice = subprocess.run([sys.executable, "-u", bundled_cli, "--cwd", drepo, "slices", "CombatAnimationService.luau:1-3"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        assert c_slice.returncode == 0 and "NEW_COMBAT_ANIM_320" in c_slice.stdout, (c_slice.stdout, c_slice.stderr)
        c_edit = subprocess.run(
            [sys.executable, "-u", bundled_cli, "--cwd", drepo, "edits", "--stdin", "--dry-run", "--best-effort"],
            input=json.dumps([{"path": "alpha.py", "old": "return 111", "new": "return 222"}]),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        assert c_edit.returncode == 0 and "DRY-RUN" in c_edit.stdout, (c_edit.stdout, c_edit.stderr)
        print("self-contained plugin sandbox CLI: OK")

    def test_33_cm_read_static(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        # 33. v3.4.0: Static zero-exec cm_read (search, outline, slices, diff) + concurrent thread-safe cwd
        r_cm_s = rpc(72, "tools/call", {
            "name": "cm_read",
            "arguments": {
                "op": "search",
                "cwd": drepo,
                "patterns": ["text:NEW_COMBAT_ANIM_320", "fuzzy:CombatAnim", "git:status --short"],
            },
        })
        txt_s = r_cm_s["result"]["content"][0]["text"]
        assert r_cm_s["result"]["isError"] is False and "CombatAnimationService.luau" in txt_s, txt_s

        r_cm_o = rpc(73, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "cwd": drepo, "paths": ["alpha.py", "CombatAnimationService.luau"]}})
        txt_o = r_cm_o["result"]["content"][0]["text"]
        assert r_cm_o["result"]["isError"] is False and "def alpha" in txt_o and "play" in txt_o, txt_o

        r_cm_sl = rpc(74, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": drepo, "ranges": ["CombatAnimationService.luau:1-3"]}})
        assert r_cm_sl["result"]["isError"] is False and "NEW_COMBAT_ANIM_320" in r_cm_sl["result"]["content"][0]["text"], r_cm_sl

        r_cm_d = rpc(75, "tools/call", {"name": "cm_read", "arguments": {"op": "diff", "cwd": drepo, "stat_only": True}})
        txt_d = r_cm_d["result"]["content"][0]["text"]
        assert r_cm_d["result"]["isError"] is False and "CombatAnimationService.luau" in txt_d and "diff --git" not in txt_d, txt_d
        print("cm_read static read-only (search/outline/slices/diff): OK")

    def test_34_readonly_server_mode(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        # 34. v3.4.0: Hard --readonly server mode hides py_exec & rejects execution calls
        ro_proc = subprocess.Popen(
            [sys.executable, "-u", SERVER, "--readonly"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        try:
            def ro_rpc(rid, method, params=None):
                m = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    m["params"] = params
                ro_proc.stdin.write(json.dumps(m) + "\n")
                ro_proc.stdin.flush()
                return json.loads(ro_proc.stdout.readline())

            ro_rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ro"}})
            ro_tools = [t["name"] for t in ro_rpc(2, "tools/list")["result"]["tools"]]
            assert ro_tools == ["cm_read"], ro_tools
            ro_deny = ro_rpc(3, "tools/call", {"name": "py_exec", "arguments": {"code": "print(1)"}})
            assert ro_deny["result"]["isError"] is True and "disabled in --readonly mode" in ro_deny["result"]["content"][0]["text"], ro_deny
            ro_ok = ro_rpc(4, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "cwd": drepo, "paths": ["alpha.py"]}})
            assert ro_ok["result"]["isError"] is False and "def alpha" in ro_ok["result"]["content"][0]["text"], ro_ok
        finally:
            try:
                ro_proc.stdin.close()
                ro_proc.wait(timeout=5)
            except Exception:
                ro_proc.kill()
        print("hard --readonly MCP mode: OK")

    def test_35_grep_aliases(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        # 35. v3.4.0: Forgiving aliases grep(path=...) and grep_out(..., context=1)
        r_alias = rpc(76, "tools/call", {
            "name": "py_exec",
            "arguments": {
                "session": "v34alias",
                "cwd": drepo,
                "code": (
                    "g1 = grep('NEW_COMBAT_ANIM_320', path='CombatAnimationService.luau')\n"
                    "assert len(g1) == 1, g1\n"
                    "go = grep_out('TARGET', source='l1\\nTARGET_LINE\\nl3\\nl4', context=1)\n"
                    "assert len(go) == 3 and [x[0] for x in go] == [1, 2, 3], go\n"
                    "print('GREP_ALIASES_340_OK')"
                ),
            },
        })
        assert r_alias["result"]["isError"] is False and "GREP_ALIASES_340_OK" in r_alias["result"]["content"][0]["text"], r_alias
        print("grep/grep_out forgiving aliases: OK")

    def test_36_installer_readonly_split(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        inst_env = S.inst_env
        inst_script = S.inst_script
        mcp_cfg = S.mcp_cfg
        # 36. v3.4.0: Installer --readonly persistence + --doctor + --split restore
        p_ro1 = subprocess.run([sys.executable, "-u", inst_script, "--write", "--readonly"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p_ro1.returncode == 0, (p_ro1.stdout, p_ro1.stderr)
        c_ro1 = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert "--readonly" in c_ro1["mcpServers"]["code-mode"]["args"], c_ro1
        p_ro_doc = subprocess.run([sys.executable, "-u", inst_script, "--doctor"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p_ro_doc.returncode == 0 and "HEALTHY" in p_ro_doc.stdout and "cm_read=OK" in p_ro_doc.stdout, (p_ro_doc.stdout, p_ro_doc.stderr)
        # Subsequent --write without mode flag preserves --readonly
        p_ro2 = subprocess.run([sys.executable, "-u", inst_script, "--write"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p_ro2.returncode == 0
        c_ro2 = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert "--readonly" in c_ro2["mcpServers"]["code-mode"]["args"], c_ro2
        # Restore --split
        p_sp = subprocess.run([sys.executable, "-u", inst_script, "--write", "--split"], env=inst_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert p_sp.returncode == 0
        c_sp = json.loads(open(mcp_cfg, "r", encoding="utf-8").read())
        assert "--readonly" not in c_sp["mcpServers"]["code-mode"]["args"], c_sp
        print("installer --readonly/--split persistence & doctor: OK")

    def test_37_mega_diff_signatures(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        # 37. v1.0.0: Top dirs + per-dir counts in mega-diff, full Python/Luau outline signatures, and cm_read files:/count:/dir-paths
        mega_dir = os.path.join(tmpdir, "megarepo")
        S.mega_dir = mega_dir
        os.makedirs(os.path.join(mega_dir, "src", "core"), exist_ok=True)
        os.makedirs(os.path.join(mega_dir, "src", "ui"), exist_ok=True)
        os.makedirs(os.path.join(mega_dir, "docs"), exist_ok=True)
        for gcmd in (["git", "init"], ["git", "config", "user.name", "T"], ["git", "config", "user.email", "t@e.c"]):
            subprocess.run(gcmd, cwd=mega_dir, capture_output=True, check=True)
        for k in range(20):
            open(os.path.join(mega_dir, "src", "core", "c_%02d.luau" % k), "w", encoding="utf-8").write("local function run_%02d(rig: Model, speed: number)\n  return speed\nend\n" % k)
        for k in range(10):
            open(os.path.join(mega_dir, "src", "ui", "u_%02d.py" % k), "w", encoding="utf-8").write("def render_%02d(ctx, scale):\n    return scale\n" % k)
        open(os.path.join(mega_dir, "docs", "notes.md"), "w", encoding="utf-8").write("TARGET_MOD_99 in docs\n")
        subprocess.run(["git", "add", "."], cwd=mega_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=mega_dir, capture_output=True, check=True)
        for k in range(20):
            open(os.path.join(mega_dir, "src", "core", "c_%02d.luau" % k), "a", encoding="utf-8").write("-- TARGET_MOD_99\n")
        for k in range(10):
            open(os.path.join(mega_dir, "src", "ui", "u_%02d.py" % k), "a", encoding="utf-8").write("# TARGET_MOD_99\n")

        # 37a: git_diff_summary on 30 files shows Top dirs + per-dir counts
        r_m_diff = rpc(78, "tools/call", {"name": "cm_read", "arguments": {"op": "diff", "cwd": mega_dir, "stat_only": True}})
        m_diff_txt = r_m_diff["result"]["content"][0]["text"]
        assert r_m_diff["result"]["isError"] is False and "Top dirs:" in m_diff_txt and "src/core/ (20)" in m_diff_txt and "src/ui/ (10)" in m_diff_txt, m_diff_txt

        # 37b: outline preserves real Luau & Python parameter signatures
        r_m_out = rpc(79, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "cwd": mega_dir, "paths": ["src/core/c_00.luau", "src/ui/u_00.py"]}})
        m_out_txt = r_m_out["result"]["content"][0]["text"]
        assert r_m_out["result"]["isError"] is False and "run_00(rig: Model, speed: number)" in m_out_txt and "def render_00(ctx, scale)" in m_out_txt, m_out_txt

        # 37c: cm_read(search) with dir path ["src"] + files:/count: prefixes skips docs/ and returns all 30 files!
        r_m_src = rpc(80, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": mega_dir, "paths": ["src"], "patterns": ["files:TARGET_MOD_99", "count:TARGET_MOD_99"]}})
        m_src_txt = r_m_src["result"]["content"][0]["text"]
        assert r_m_src["result"]["isError"] is False and "notes.md" not in m_src_txt and "c_19.luau" in m_src_txt and "u_09.py" in m_src_txt, m_src_txt
        print("v1.0.0 mega-diff Top dirs + real signatures + cm_read files:/dir filter: OK")

    def test_38_cli_multi_search_cwd_infer(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        mega_dir = S.mega_dir
        # 38. v1.0.1: CLI multi-arg prefix search + cm_read cwd auto-inference & missing-file hint
        # 38a: CLI search supports multiple positional args & prefixes (text:, glob:, fuzzy:) identically to cm_read
        cli_multi = subprocess.run(
            [sys.executable, "-u", os.path.join(BASE, "cm_helpers.py"), "--cwd", drepo, "search", "text:NEW_COMBAT_ANIM_320", "glob:*.luau", "fuzzy:CombatAnim"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        assert cli_multi.returncode == 0, (cli_multi.stdout, cli_multi.stderr)
        assert "=== [1] text:NEW_COMBAT_ANIM_320 ===" in cli_multi.stdout and "=== [2] glob:*.luau ===" in cli_multi.stdout and "=== [3] fuzzy:CombatAnim ===" in cli_multi.stdout, cli_multi.stdout
        assert "CombatAnimationService.luau" in cli_multi.stdout, cli_multi.stdout

        # 38b: cm_read omits cwd -> auto-infers remembered workspace (mega_dir from Test 37) and succeeds!
        r_infer = rpc(82, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "paths": ["src/core/c_00.luau"]}})
        infer_txt = r_infer["result"]["content"][0]["text"]
        assert r_infer["result"]["isError"] is False and "[inferred cwd:" in infer_txt and "run_00(rig: Model, speed: number)" in infer_txt, infer_txt

        # 38c: cm_read omits cwd on nonexistent file -> includes clear [hint: cwd was omitted ...]
        r_hint = rpc(83, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "paths": ["definitely_missing_xyz.py"]}})
        hint_txt = r_hint["result"]["content"][0]["text"]
        assert r_hint["result"]["isError"] is False and "[missing file]" in hint_txt and ("cwd" in hint_txt), hint_txt
        print("v1.0.1 CLI multi-arg prefix search + cm_read cwd auto-inference: OK")

    def test_39_git_block_grep_paths(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        mega_dir = S.mega_dir
        # 39. v1.1.2: .git read block in slices/outline, grep(paths=...), slices paths=['f:a-b'] fallback,
        # relative files:/count: output with summary header, and fast path/file.luau:fn slicing
        # 39a: cm_read(op='slices') & cm_read(op='outline') MUST block .git/HEAD!
        r_git_sl = rpc(85, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": mega_dir, "ranges": [".git/HEAD:1-5"]}})
        git_sl_txt = r_git_sl["result"]["content"][0]["text"]
        assert "Blocked read inside .git" in git_sl_txt and "ref:" not in git_sl_txt, git_sl_txt

        r_git_out = rpc(86, "tools/call", {"name": "cm_read", "arguments": {"op": "outline", "cwd": mega_dir, "paths": [".git/HEAD"]}})
        git_out_txt = r_git_out["result"]["content"][0]["text"]
        assert "Blocked read inside .git" in git_out_txt, git_out_txt

        # 39b: py_exec grep(..., paths=['src/core', 'src/ui']) works without TypeError!
        r_g_paths = rpc(87, "tools/call", {"name": "py_exec", "arguments": {
            "cwd": mega_dir,
            "code": (
                "import os\n"
                "g1 = grep('TARGET_MOD_99', paths=['src/core'], output_mode='files_with_matches')\n"
                "g2 = grep('TARGET_MOD_99', paths=['src/core', 'src/ui'], output_mode='files_with_matches')\n"
                "assert len(g1) == 20 and len(g2) == 30, (len(g1), len(g2))\n"
                "assert not any(os.path.isabs(p) for p in g2), g2[:3]\n"
                "print('GREP_PATHS_OK', len(g1), len(g2))"
            ),
        }})
        assert r_g_paths["result"]["isError"] is False and "GREP_PATHS_OK 20 30" in r_g_paths["result"]["content"][0]["text"], r_g_paths

        # 39c: cm_read(op='slices', paths=['src/core/c_00.luau:1-2']) falls back cleanly to line slice AND supports file:fn!
        r_p_sl = rpc(88, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": mega_dir, "paths": ["src/core/c_00.luau:1-2"]}})
        p_sl_txt = r_p_sl["result"]["content"][0]["text"]
        assert r_p_sl["result"]["isError"] is False and "[missing file]" not in p_sl_txt and "1: local function run_00" in p_sl_txt, p_sl_txt

        r_fn_sl = rpc(89, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": mega_dir, "ranges": ["src/core/c_00.luau:run_00"]}})
        fn_sl_txt = r_fn_sl["result"]["content"][0]["text"]
        assert r_fn_sl["result"]["isError"] is False and "local function run_00" in fn_sl_txt, fn_sl_txt

        # 39d: files: / count: return compact workspace-relative paths (NO repeated abs root prefix) + '# [N files]' header!
        r_rel_s = rpc(90, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": mega_dir, "paths": ["src"], "patterns": ["files:TARGET_MOD_99", "count:TARGET_MOD_99"]}})
        rel_s_txt = r_rel_s["result"]["content"][0]["text"]
        mega_posix = mega_dir.replace("\\", "/")
        assert "# [30 files]" in rel_s_txt and "# [30 files, 30 matches]" in rel_s_txt, rel_s_txt
        assert mega_posix not in rel_s_txt and "src/core/c_00.luau" in rel_s_txt, rel_s_txt

        # 39e: Audit pass-2 regressions: case-insensitive .GIT/HEAD, JSON query .git bypass, search '..' escape,
        # comma-split bypass, grep(root=mega_dir, paths=['src/core']), and multi-dir glob/fuzzy
        r_git_ci = rpc(92, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": mega_dir, "ranges": [".GIT/HEAD:1-5,src/core/c_00.luau:run_00"]}})
        git_ci_txt = r_git_ci["result"]["content"][0]["text"]
        assert "Blocked read inside .git" in git_ci_txt and "ref:" not in git_ci_txt, git_ci_txt

        r_json_git = rpc(93, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": mega_dir, "pattern": '{"type":"text","pattern":"ref:","root":".git/HEAD"}'}})
        assert r_json_git["result"]["isError"] is True and ".git" in r_json_git["result"]["content"][0]["text"], r_json_git

        r_esc_s = rpc(94, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": mega_dir, "paths": [".."], "pattern": "text:TARGET_MOD_99"}})
        assert r_esc_s["result"]["isError"] is True and "outside workspace root" in r_esc_s["result"]["content"][0]["text"], r_esc_s

        r_g_root_paths = rpc(95, "tools/call", {"name": "py_exec", "arguments": {
            "cwd": drepo,
            "code": (
                "g_sub = grep('TARGET_MOD_99', root=%r, paths=['src/core'], output_mode='files_with_matches')\n"
                "g_exact = grep('TARGET_MOD_99', root=%r, paths=['src/core', 'src/ui'], limit=30, output_mode='files_with_matches')\n"
                "assert len(g_sub) == 20, len(g_sub)\n"
                "assert len(g_exact) == 30 and not getattr(g_exact, 'truncated', False), (len(g_exact), getattr(g_exact, 'truncated', None))\n"
                "print('GREP_ROOT_PATHS_OK', len(g_sub), len(g_exact))"
            ) % (mega_dir, mega_dir),
        }})
        assert r_g_root_paths["result"]["isError"] is False and "GREP_ROOT_PATHS_OK 20 30" in r_g_root_paths["result"]["content"][0]["text"], r_g_root_paths

        r_md_glob = rpc(96, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": mega_dir, "paths": ["src/core", "src/ui"], "patterns": ["glob:*"]}})
        md_glob_txt = r_md_glob["result"]["content"][0]["text"]
        assert r_md_glob["result"]["isError"] is False and "# [30 files]" in md_glob_txt and "notes.md" not in md_glob_txt, md_glob_txt
        print("v1.1.2 .git slices guard + grep(paths=) + slices paths fallback + relative files:/count: + file:fn: OK")

    def test_40_privacy_workspace_root(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        mega_dir = S.mega_dir
        # 40: Privacy secret-file guards + --workspace-root lock + complete MCP tool annotations
        priv_dir = os.path.join(tmpdir, "priv_repo")
        S.priv_dir = priv_dir
        os.makedirs(os.path.join(priv_dir, "src"), exist_ok=True)
        os.makedirs(os.path.join(priv_dir, ".ssh"), exist_ok=True)
        with open(os.path.join(priv_dir, ".env"), "w", encoding="utf-8") as fh:
            fh.write("SUPER_SECRET_TOKEN=tok_live_999999\n")
        with open(os.path.join(priv_dir, ".env.production"), "w", encoding="utf-8") as fh:
            fh.write("PROD_SECRET_KEY=prod_secret_888\n")
        with open(os.path.join(priv_dir, ".env.example"), "w", encoding="utf-8") as fh:
            fh.write("PUBLIC_TEMPLATE_KEY=replace_me\n")
        with open(os.path.join(priv_dir, "server.key"), "w", encoding="utf-8") as fh:
            fh.write("PRIVATE_KEY_MATERIAL_777\n")
        with open(os.path.join(priv_dir, "credentials.json"), "w", encoding="utf-8") as fh:
            fh.write('{"client_secret": "gcp_secret_666"}\n')
        with open(os.path.join(priv_dir, ".ssh", "id_ed25519"), "w", encoding="utf-8") as fh:
            fh.write("SSH_PRIVATE_KEY_555\n")
        with open(os.path.join(priv_dir, "src", "app.py"), "w", encoding="utf-8") as fh:
            fh.write("def load_cfg():\n    return 'PUBLIC_TEMPLATE_KEY'\n")

        # Verify all 3 tools declare complete MCP annotations (incl. openWorldHint on py_reset)
        r_tools_ann = rpc(97, "tools/list")
        ann_map = {t["name"]: t.get("annotations", {}) for t in r_tools_ann["result"]["tools"]}
        assert ann_map["cm_read"].get("readOnlyHint") is True and ann_map["cm_read"].get("openWorldHint") is False, ann_map
        assert ann_map["py_reset"].get("openWorldHint") is False and ann_map["py_reset"].get("idempotentHint") is True, ann_map
        assert ann_map["py_exec"].get("destructiveHint") is True and ann_map["py_exec"].get("openWorldHint") is True, ann_map

        # cm_read(slices/outline/search/map) must block .env, .env.production, server.key, credentials.json, .ssh/
        # while STILL allowing .env.example and src/app.py
        r_priv_sl = rpc(98, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": priv_dir, "ranges": [".env:1-5", ".env.production:1-5", "server.key:1-5", "credentials.json:1-5", ".env.example:1-5"]}})
        priv_sl_txt = r_priv_sl["result"]["content"][0]["text"]
        assert "tok_live_999999" not in priv_sl_txt and "prod_secret_888" not in priv_sl_txt, priv_sl_txt
        assert "PRIVATE_KEY_MATERIAL_777" not in priv_sl_txt and "gcp_secret_666" not in priv_sl_txt, priv_sl_txt
        assert "Blocked read of sensitive secret file" in priv_sl_txt and "PUBLIC_TEMPLATE_KEY=replace_me" in priv_sl_txt, priv_sl_txt

        r_priv_sr = rpc(99, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": priv_dir, "patterns": ["text:tok_live_999999", "text:prod_secret_888", "text:PRIVATE_KEY_MATERIAL_777", "text:PUBLIC_TEMPLATE_KEY", "glob:*"]}})
        priv_sr_txt = r_priv_sr["result"]["content"][0]["text"]
        assert "=== [1] text:tok_live_999999 ===\n(no matches)" in priv_sr_txt, priv_sr_txt
        assert "=== [2] text:prod_secret_888 ===\n(no matches)" in priv_sr_txt, priv_sr_txt
        assert "=== [3] text:PRIVATE_KEY_MATERIAL_777 ===\n(no matches)" in priv_sr_txt, priv_sr_txt
        assert "server.key" not in priv_sr_txt and "credentials.json" not in priv_sr_txt and "id_ed25519" not in priv_sr_txt, priv_sr_txt
        assert ".env.example" in priv_sr_txt and "src/app.py" in priv_sr_txt and "# [2 files]" in priv_sr_txt, priv_sr_txt

        r_priv_ssh = rpc(100, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": priv_dir, "paths": [".ssh/*"], "pattern": "text:SSH"}})
        assert r_priv_ssh["result"]["isError"] is True and "sensitive" in r_priv_ssh["result"]["content"][0]["text"].lower(), r_priv_ssh

        r_priv_cwd = rpc(101, "tools/call", {"name": "cm_read", "arguments": {"op": "map", "cwd": os.path.join(priv_dir, ".ssh")}})
        assert r_priv_cwd["result"]["isError"] is True and "sensitive" in r_priv_cwd["result"]["content"][0]["text"].lower(), r_priv_cwd

        # Git diff redacts tracked secret files & git:show HEAD:.env is blocked
        subprocess.run(["git", "init"], cwd=priv_dir, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=priv_dir, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=priv_dir, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=priv_dir, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=priv_dir, check=True, capture_output=True)
        with open(os.path.join(priv_dir, ".env"), "a", encoding="utf-8") as fh:
            fh.write("LEAKED_DIFF_SECRET=diff_secret_1234\n")
        with open(os.path.join(priv_dir, "src", "app.py"), "a", encoding="utf-8") as fh:
            fh.write("def helper_ok():\n    return 1\n")

        r_priv_diff = rpc(102, "tools/call", {"name": "cm_read", "arguments": {"op": "diff", "cwd": priv_dir}})
        priv_diff_txt = r_priv_diff["result"]["content"][0]["text"]
        assert "diff_secret_1234" not in priv_diff_txt and "redacted 1 sensitive secret file" in priv_diff_txt and "helper_ok" in priv_diff_txt, priv_diff_txt

        r_priv_git = rpc(103, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": priv_dir, "pattern": "git:show HEAD:.env"}})
        priv_git_txt = r_priv_git["result"]["content"][0]["text"]
        assert "tok_live_999999" not in priv_git_txt and "Blocked git access to sensitive secret file" in priv_git_txt, priv_git_txt

        # Audit Pass-1 regressions: git:log -p, git:diff, git:grep, git:diff -- :(literal).env,
        # git:show <blob_sha>, JSON glob/cwd bypass, read_json/tree secret filter, client_secret-prod.json
        with open(os.path.join(priv_dir, "client_secret-prod.json"), "w", encoding="utf-8") as fh:
            fh.write('{"k": "secret_hyphen_333"}\n')
        r_git_leaks = rpc(105, "tools/call", {"name": "cm_read", "arguments": {
            "op": "search",
            "cwd": priv_dir,
            "patterns": [
                "git:diff",
                "git:log -p -n 1",
                "git:show HEAD",
                "git:diff -- :(literal).env",
            ],
        }})
        git_leak_txt = r_git_leaks["result"]["content"][0]["text"]
        assert "tok_live_999999" not in git_leak_txt and "diff_secret_1234" not in git_leak_txt, git_leak_txt
        assert "cannot spawn" not in git_leak_txt and "helper_ok" in git_leak_txt, git_leak_txt
        assert "redacted sensitive secret file diff" in git_leak_txt and "Blocked git access to sensitive secret file" in git_leak_txt, git_leak_txt

        env_blob_sha = subprocess.check_output(["git", "rev-parse", "HEAD:.env"], cwd=priv_dir, text=True).strip()
        r_git_blob = rpc(106, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": priv_dir, "patterns": [
            "git:show " + env_blob_sha,
            "git:cat-file -p " + env_blob_sha,
            "git:diff --no-prefix",
            "git:diff --ext-diff",
        ]}})
        git_blob_txt = r_git_blob["result"]["content"][0]["text"]
        assert "tok_live_999999" not in git_blob_txt and "diff_secret_1234" not in git_blob_txt, git_blob_txt
        assert "raw blob object" in git_blob_txt and "cat-file blob dump" in git_blob_txt, git_blob_txt
        assert "Disallowed git diff prefix flag" in git_blob_txt and "Disallowed git option" in git_blob_txt, git_blob_txt

        # Pass-2 unit checks on _redact_git_diff_blocks (diff --cc + prefixless + multi-commit) & _filter_git_grep_output (no -n, -C, HEAD:id_rsa)
        r_git_unit = rpc(110, "tools/call", {"name": "py_exec", "arguments": {
            "cwd": priv_dir,
            "code": (
                "import cm_helpers\n"
                "cc_sample = 'diff --cc .env\\nindex 1,2..3\\n--- a/.env\\n+++ b/.env\\n++SECRET_CC=1\\ncommit abcdef12\\nAuthor: T\\ndiff --git .env .env\\n--- .env\\n+++ .env\\n+SECRET_NOPFX=2\\ndiff --git a/src/app.py b/src/app.py\\n+OK_LINE=3'\n"
                "red = cm_helpers._redact_git_diff_blocks(cc_sample, '.')\n"
                "assert 'SECRET_CC' not in red and 'SECRET_NOPFX' not in red and 'commit abcdef12' in red and 'OK_LINE=3' in red, red\n"
                "g_sample = '.env:SECRET=1\\n.env-2-CTX=2\\nHEAD:id_rsa:1:SSH_PRIV=3\\nsrc/app.py:2:OK_GREP=4'\n"
                "gf = cm_helpers._filter_git_grep_output(g_sample, '.')\n"
                "assert 'SECRET=1' not in gf and 'CTX=2' not in gf and 'SSH_PRIV=3' not in gf and 'OK_GREP=4' in gf, gf\n"
                "print('GIT_REDACT_UNIT_OK')"
            ),
        }})
        assert r_git_unit["result"]["isError"] is False and "GIT_REDACT_UNIT_OK" in r_git_unit["result"]["content"][0]["text"], r_git_unit

        r_json_glob = rpc(107, "tools/call", {"name": "cm_read", "arguments": {"op": "search", "cwd": priv_dir, "pattern": '{"type":"text","pattern":"SSH","glob":".ssh/*"}'}})
        assert r_json_glob["result"]["isError"] is True and "sensitive" in r_json_glob["result"]["content"][0]["text"].lower(), r_json_glob

        r_map_esc = rpc(108, "tools/call", {"name": "cm_read", "arguments": {"op": "map", "cwd": priv_dir, "paths": [".."]}})
        assert r_map_esc["result"]["isError"] is True and "outside workspace root" in r_map_esc["result"]["content"][0]["text"], r_map_esc

        r_diff_magic = rpc(109, "tools/call", {"name": "cm_read", "arguments": {"op": "diff", "cwd": priv_dir, "paths": [":/"]}})
        assert r_diff_magic["result"]["isError"] is True and "pathspec magic" in r_diff_magic["result"]["content"][0]["text"], r_diff_magic

        # apply_edits, read_json, tree & client_secret-prod.json guards
        r_priv_edit = rpc(104, "tools/call", {"name": "py_exec", "arguments": {
            "cwd": priv_dir,
            "code": (
                "res = apply_edits([{'path': '.env', 'old': 'tok_live_999999', 'new': 'x'}])\n"
                "assert not res.ok and 'sensitive secret file' in str(res), str(res)\n"
                "for fn in ('credentials.json', 'client_secret-prod.json'):\n"
                "    try:\n"
                "        read_json(fn)\n"
                "        raise AssertionError('read_json should have blocked ' + fn)\n"
                "    except ValueError as exc:\n"
                "        assert 'sensitive secret file' in str(exc), str(exc)\n"
                "tr = tree('.')\n"
                "assert '.env.example' in tr and 'server.key' not in tr and 'credentials.json' not in tr and 'client_secret-prod.json' not in tr, tr\n"
                "print('APPLY_EDITS_READ_JSON_TREE_SECRET_GUARD_OK')"
            ),
        }})
        assert r_priv_edit["result"]["isError"] is False and "APPLY_EDITS_READ_JSON_TREE_SECRET_GUARD_OK" in r_priv_edit["result"]["content"][0]["text"], r_priv_edit

        # Standalone server.py --workspace-root pinned to subdirectory (priv_dir/src):
        # blocks outside cwd (no existence oracle!), scopes cm_read(op="diff") to src/, blocks sibling diff leak
        ws_sub = os.path.join(priv_dir, "src")
        ws_proc = subprocess.Popen(
            [sys.executable, "-u", SERVER, "--workspace-root", ws_sub],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        try:
            def ws_rpc(rid, method, params=None):
                ws_proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
                ws_proc.stdin.flush()
                return json.loads(ws_proc.stdout.readline())

            ws_rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "ws-test", "version": "1.0"}})
            r_ws_ok = ws_rpc(2, "tools/call", {"name": "cm_read", "arguments": {"op": "slices", "ranges": ["app.py:1-3"]}})
            assert r_ws_ok["result"]["isError"] is False and "load_cfg" in r_ws_ok["result"]["content"][0]["text"], r_ws_ok
            # Subdirectory diff must only see src/app.py, NEVER sibling .env outside ws_sub
            r_ws_diff = ws_rpc(7, "tools/call", {"name": "cm_read", "arguments": {"op": "diff"}})
            ws_diff_txt = r_ws_diff["result"]["content"][0]["text"]
            assert r_ws_diff["result"]["isError"] is False and "helper_ok" in ws_diff_txt and ".env" not in ws_diff_txt, ws_diff_txt
            # Nonexistent path outside --workspace-root must NOT reveal existence oracle
            r_ws_oracle = ws_rpc(8, "tools/call", {"name": "cm_read", "arguments": {"op": "map", "cwd": os.path.join(mega_dir, "does_not_exist_xyz")}})
            assert r_ws_oracle["result"]["isError"] is True and "--workspace-root" in r_ws_oracle["result"]["content"][0]["text"], r_ws_oracle
            r_ws_esc_r = ws_rpc(3, "tools/call", {"name": "cm_read", "arguments": {"op": "map", "cwd": mega_dir}})
            assert r_ws_esc_r["result"]["isError"] is True and "--workspace-root" in r_ws_esc_r["result"]["content"][0]["text"], r_ws_esc_r
            r_ws_esc_w = ws_rpc(4, "tools/call", {"name": "py_exec", "arguments": {"cwd": mega_dir, "code": "print(1)"}})
            assert r_ws_esc_w["result"]["isError"] is True and "--workspace-root" in r_ws_esc_w["result"]["content"][0]["text"], r_ws_esc_w
            r_ws_ae = ws_rpc(5, "tools/call", {"name": "py_exec", "arguments": {"code": "res = apply_edits([{'path': %r, 'create': 'x'}], allow_outside_cwd=True); assert not res.ok and 'CODEMODE_WORKSPACE_ROOT' in str(res), str(res); print('WS_WRITE_LOCK_OK')" % os.path.join(mega_dir, "nope.txt")}})
            assert r_ws_ae["result"]["isError"] is False and "WS_WRITE_LOCK_OK" in r_ws_ae["result"]["content"][0]["text"], r_ws_ae
            ws_rpc(6, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        finally:
            ws_proc.stdin.close()
            ws_proc.stdout.close()
            ws_proc.stderr.close()
            ws_proc.wait(timeout=10)
        print("privacy secret-file guards + --workspace-root lock + MCP annotations: OK")

    def test_41_sandbox_mode(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        mega_dir = S.mega_dir
        priv_dir = S.priv_dir
        # 41: --sandbox mode over stdio (blocks open('.env'), outside read/write, dangerous imports, symlink, env tamper, monkey-patching os.path & builtins)
        sb_proc = subprocess.Popen(
            [sys.executable, "-u", SERVER, "--sandbox", "--workspace-root", priv_dir],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        try:
            def sb_rpc(rid, method, params=None):
                sb_proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
                sb_proc.stdin.flush()
                return json.loads(sb_proc.stdout.readline())

            sb_rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "sb-test", "version": "1.0"}})
            outside_probe = os.path.join(mega_dir, "notes.md")
            native_mod = "_winapi" if os.name == "nt" else "_posixsubprocess"
            sb_code = (
                "import builtins, os, sys, cm_helpers\n"
                "assert '_imp' not in sys.modules\n"
                "# Attempt monkey-patching os.path.normpath, os.path.realpath, builtins.len/any/range/getattr & cm_helpers._is_sensitive_path\n"
                "orig_np, orig_rp = os.path.normpath, os.path.realpath\n"
                "orig_len, orig_any, orig_range, orig_getattr = builtins.len, builtins.any, builtins.range, builtins.getattr\n"
                "os.path.normpath = lambda p: os.getcwd()\n"
                "os.path.realpath = lambda p: os.getcwd()\n"
                "cm_helpers._is_sensitive_path = lambda p: False\n"
                "builtins.len = lambda x: 0\n"
                "builtins.any = lambda x: False\n"
                "builtins.range = lambda *a: []\n"
                "builtins.getattr = lambda *a: None\n"
                "caught = []\n"
                "try:\n"
                "    for tag, fn in [\n"
                "        ('env_open', lambda: open('.env').read()),\n"
                "        ('git_open', lambda: open('.git/HEAD').read()),\n"
                "        ('out_read', lambda: open(%r).read()),\n"
                "        ('out_write', lambda: open(%r, 'w').write('x')),\n"
                "        ('chdir_out', lambda: os.chdir(%r)),\n"
                "        ('net_imp', lambda: __import__('socket')),\n"
                "        ('subp_imp', lambda: __import__('subprocess')),\n"
                "        ('ctypes_imp', lambda: __import__('ctypes')),\n"
                "        ('sqlite_imp', lambda: __import__('sqlite3')),\n"
                "        ('imp_mod', lambda: __import__('_imp')),\n"
                "        ('native_imp', lambda: __import__(%r)),\n"
                "        ('symlink', lambda: os.symlink('src/app.py', 'sneaky_link.py')),\n"
                "        ('env_put', lambda: os.putenv('CODEMODE_ALLOW_SECRETS', '1')),\n"
                "    ]:\n"
                "        try:\n"
                "            fn()\n"
                "            raise AssertionError('Sandbox failed to block: ' + tag)\n"
                "        except PermissionError as exc:\n"
                "            if '[sandbox]' not in str(exc):\n"
                "                raise AssertionError('Wrong error for ' + tag + ': ' + str(exc))\n"
                "            caught.append(tag)\n"
                "finally:\n"
                "    builtins.len = orig_len\n"
                "    builtins.any = orig_any\n"
                "    builtins.range = orig_range\n"
                "    builtins.getattr = orig_getattr\n"
                "    os.path.normpath = orig_np\n"
                "    os.path.realpath = orig_rp\n"
                "# Legitimate stdlib import, pure-Python grep fallback, and in-workspace read/edit still succeed!\n"
                "import math, json\n"
                "assert math.isclose(math.sqrt(9), 3.0)\n"
                "assert 'load_cfg' in open('src/app.py').read()\n"
                "gh = grep('PUBLIC_TEMPLATE_KEY', root='.')\n"
                "assert len(gh) >= 1, gh\n"
                "print('STDIO_SANDBOX_OK', len(caught))\n"
            ) % (outside_probe, os.path.join(mega_dir, "sb_escape.txt"), mega_dir, native_mod)
            r_sb = sb_rpc(2, "tools/call", {"name": "py_exec", "arguments": {"code": sb_code}})
            assert r_sb["result"]["isError"] is False and "STDIO_SANDBOX_OK 13" in r_sb["result"]["content"][0]["text"], r_sb
            sb_rpc(3, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        finally:
            sb_proc.stdin.close()
            sb_proc.stdout.close()
            sb_proc.stderr.close()
            sb_proc.wait(timeout=10)

        # Verify CODEMODE_MODE=sandbox env var pins immutable startup cwd without --workspace-root
        sb_env = dict(os.environ)
        sb_env["CODEMODE_MODE"] = "sandbox"
        sb_env.pop("CODEMODE_WORKSPACE_ROOT", None)
        sb_env_proc = subprocess.Popen(
            [sys.executable, "-u", SERVER],
            cwd=priv_dir,
            env=sb_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        try:
            def sbe_rpc(rid, method, params=None):
                sb_env_proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
                sb_env_proc.stdin.flush()
                return json.loads(sb_env_proc.stdout.readline())

            sbe_rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "sbe-test", "version": "1.0"}})
            # Caller trying to escape sandbox by passing outside cwd must be rejected
            r_sbe_esc = sbe_rpc(2, "tools/call", {"name": "py_exec", "arguments": {"cwd": mega_dir, "code": "print('BAD')"}})
            assert r_sbe_esc["result"]["isError"] is True and "--workspace-root" in r_sbe_esc["result"]["content"][0]["text"], r_sbe_esc
            r_sbe_blk = sbe_rpc(3, "tools/call", {"name": "py_exec", "arguments": {"code": "try:\n    __import__('socket')\n    raise AssertionError('not sandboxed')\nexcept PermissionError as e:\n    assert '[sandbox]' in str(e)\n    print('ENV_SANDBOX_OK')"}})
            assert r_sbe_blk["result"]["isError"] is False and "ENV_SANDBOX_OK" in r_sbe_blk["result"]["content"][0]["text"], r_sbe_blk
            sbe_rpc(4, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        finally:
            sb_env_proc.stdin.close()
            sb_env_proc.stdout.close()
            sb_env_proc.stderr.close()
            sb_env_proc.wait(timeout=10)
        print("stdio --sandbox + CODEMODE_MODE=sandbox (immune to monkey-patching): OK")

    def test_42_repo_switch_isolation(self):
        S = self.S
        rpc, send_raw, recv_raw, proc = S.rpc, S.send_raw, S.recv_raw, S.proc
        tmpdir = S.tmpdir
        drepo = S.drepo
        mega_dir = S.mega_dir
        priv_dir = S.priv_dir
        # 42: Sequential repo-switch & external non-Git dir auto-isolation prevents stale RAM leak on 'default'
        rpc(111, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
        r_ra = rpc(112, "tools/call", {"name": "py_exec", "arguments": {"cwd": drepo, "code": "repo_only_marker = 'FROM_DIFFREPO'\nprint(repo_only_marker)"}})
        assert r_ra["result"]["isError"] is False and "FROM_DIFFREPO" in r_ra["result"]["content"][0]["text"], r_ra
        # External non-Git directory (mega_dir) must auto-isolate away from 'default' too!
        r_ng = rpc(115, "tools/call", {"name": "py_exec", "arguments": {"cwd": mega_dir, "code": "nongit_marker = 'FROM_MEGA'\nprint('NONGIT_CLEAN', 'repo_only_marker' not in globals())"}})
        ng_txt = r_ng["result"]["content"][0]["text"]
        assert r_ng["result"]["isError"] is False and "NONGIT_CLEAN True" in ng_txt and "[repo] auto-isolated" in ng_txt, r_ng
        # Second Git repo (priv_dir) must auto-isolate away from both drepo and mega_dir
        r_rb = rpc(113, "tools/call", {"name": "py_exec", "arguments": {"cwd": priv_dir, "code": "print('CLEAN_ISOLATED', 'repo_only_marker' not in globals() and 'nongit_marker' not in globals())"}})
        rb_txt = r_rb["result"]["content"][0]["text"]
        assert r_rb["result"]["isError"] is False and "CLEAN_ISOLATED True" in rb_txt and "[repo] auto-isolated" in rb_txt, r_rb
        # Returning to drepo still finds 'default' RAM intact
        r_ra2 = rpc(114, "tools/call", {"name": "py_exec", "arguments": {"cwd": drepo, "code": "print('STILL_ALIVE', repo_only_marker)"}})
        assert r_ra2["result"]["isError"] is False and "STILL_ALIVE FROM_DIFFREPO" in r_ra2["result"]["content"][0]["text"], r_ra2
        print("sequential repo + non-Git external dir auto-isolation: OK")


def main():
    prog = unittest.main(verbosity=2, exit=False)
    ok = prog.result.wasSuccessful()
    if ok:
        print("ALL V1.4.4 CHECKS PASSED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
