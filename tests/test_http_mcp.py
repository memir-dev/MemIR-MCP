#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency test suite for MemIR-MCP Remote Streamable HTTP MCP transport (`http_server.py`)."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _wait_health(port: int, proc=None, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    last_status = None
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"HTTP server exited early (code {proc.returncode}). stderr:\n{err}")
        conn = None
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
            conn.request("GET", "/health", headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            raw = resp.read()
            last_status = resp.status
            if resp.status == 200:
                return json.loads(raw.decode("utf-8"))
        except OSError:
            time.sleep(0.1)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    diag = ""
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            _, diag = proc.communicate(timeout=5)
        except Exception:
            diag = "<no stderr>"
    raise RuntimeError(
        f"HTTP server on port {port} did not become healthy within {timeout}s "
        f"(last HTTP status: {last_status}). Server stderr:\n{diag}"
    )


def _http_req(port: int, method: str, path: str, headers: dict, body: bytes = b""):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        hdrs = dict(headers)
        if "Host" not in hdrs:
            hdrs["Host"] = f"127.0.0.1:{port}"
        if body and "Content-Length" not in hdrs:
            hdrs["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, dict(resp.getheaders()), data
    finally:
        conn.close()


def _free_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _raw_headers_only_status(port: int, method: str, path: str, headers: dict) -> int:
    """Send ONLY request headers (no body) over a raw socket and return the HTTP status code.

    Deterministic across Windows/Linux/macOS: avoids TCP RST races that occur when a client is
    still streaming a large body while the server rejects early (e.g. 413) and closes.
    """
    import socket
    lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    lines += [f"{k}: {v}" for k, v in headers.items()]
    raw = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(raw)
        buf = b""
        while b"\r\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    status_line = buf.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    parts = status_line.split(" ")
    return int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else -1


class TestStreamableHTTPMCP(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "ws_repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "app.py").write_text("def compute_total(x):\n    return x * 2\n", encoding="utf-8")
        (self.repo / ".env").write_text("HTTP_SECRET_TOKEN=secret_http_999\n", encoding="utf-8")
        (self.repo / ".env.example").write_text("HTTP_TEMPLATE=ok\n", encoding="utf-8")
        self.outside = Path(self.tmp.name) / "outside.txt"
        self.outside.write_text("OUTSIDE_SECRET_444\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_01_non_loopback_requires_strong_token_workspace_root_and_unsafe_split_optin(self):
        # 0.0.0.0 without token -> must fail fast
        p1 = subprocess.run(
            [sys.executable, "-u", str(ROOT / "server.py"), "--http", "--host", "0.0.0.0", "--port", "0", "--workspace-root", str(self.repo)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(p1.returncode, 0)
        self.assertIn("--auth-token", p1.stderr)

        # 0.0.0.0 with short (<24 char) token -> must fail fast
        p_short = subprocess.run(
            [sys.executable, "-u", str(ROOT / "server.py"), "--http", "--host", "0.0.0.0", "--port", "0", "--workspace-root", str(self.repo), "--auth-token", "tok123456"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(p_short.returncode, 0)
        self.assertIn("24", p_short.stderr)

        strong_tok = "remote_strong_token_1234567890"
        # 0.0.0.0 with strong token but without --workspace-root -> must fail fast
        p2 = subprocess.run(
            [sys.executable, "-u", str(ROOT / "server.py"), "--http", "--host", "0.0.0.0", "--port", "0", "--auth-token", strong_tok],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(p2.returncode, 0)
        self.assertIn("--workspace-root", p2.stderr)

        # 0.0.0.0 with unsandboxed --split or --minimal without --allow-unsafe-split -> must fail fast
        for unsafe_flag in ("--split", "--minimal"):
            p3 = subprocess.run(
                [
                    sys.executable, "-u", str(ROOT / "server.py"), "--http", unsafe_flag,
                    "--host", "0.0.0.0", "--port", "0",
                    "--workspace-root", str(self.repo), "--auth-token", strong_tok,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(p3.returncode, 0, unsafe_flag)
            self.assertIn("--allow-unsafe-split", p3.stderr)

    def test_02_default_readonly_lifecycle_auth_dns_rebinding_cors_and_session_enforcement(self):
        port = _free_port()
        token = "test_bearer_tok_88aabbcc1122"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(ROOT / "server.py"),
                "--http",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workspace-root",
                str(self.repo),
                "--auth-token",
                token,
                "--allowed-origins",
                "https://claude.ai",
                "--rpm",
                "60",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            health = _wait_health(port, proc)
            # Minimal /health leaks no mode, sandbox, version, or workspace paths
            self.assertEqual(health, {"status": "ok"})

            auth_hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

            # Missing / wrong bearer token -> 401 + Connection: close
            st_noauth, noauth_hdrs, _ = _http_req(port, "POST", "/mcp", {"Content-Type": "application/json"}, b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
            self.assertEqual(st_noauth, 401)
            self.assertEqual(noauth_hdrs.get("Connection"), "close")
            st_badauth, _, _ = _http_req(port, "POST", "/mcp", {"Authorization": "Bearer wrong", "Content-Type": "application/json"}, b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
            self.assertEqual(st_badauth, 401)

            # DNS rebinding & malformed Host headers -> 403
            for bad_host in ("evil.attacker.com", "[127.0.0.1]evil", "localhost:evil", "0.0.0.0:8080", "127.0.0.1:80:90"):
                st_host, _, _ = _http_req(port, "POST", "/mcp", {**auth_hdr, "Host": bad_host}, b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
                self.assertEqual(st_host, 403, f"Expected 403 for Host={bad_host!r}, got {st_host}")

            # Disallowed / malformed cross-origin headers -> 403
            for bad_orig in ("https://evil.example", "http://user@localhost", "https://claude.ai/path", "https://claude.ai@evil.com", "https://claude.ai?x=1"):
                st_orig, _, _ = _http_req(port, "POST", "/mcp", {**auth_hdr, "Origin": bad_orig}, b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
                self.assertEqual(st_orig, 403, f"Expected 403 for Origin={bad_orig!r}, got {st_orig}")

            # Allowed Origin OPTIONS preflight -> 204 with exact ACAO
            st_opt, opt_hdrs, _ = _http_req(port, "OPTIONS", "/mcp", {"Origin": "https://claude.ai"})
            self.assertEqual(st_opt, 204)
            self.assertEqual(opt_hdrs.get("Access-Control-Allow-Origin"), "https://claude.ai")

            # Wrong Content-Type -> 415
            st_ct, _, _ = _http_req(port, "POST", "/mcp", {"Authorization": f"Bearer {token}", "Content-Type": "text/plain"}, b"hi")
            self.assertEqual(st_ct, 415)

            # Oversized payload > 512 KB -> 413 (headers-only, rejected before any body is read)
            st_big = _raw_headers_only_status(
                port, "POST", "/mcp",
                {**auth_hdr, "Content-Length": str(513 * 1024)},
            )
            self.assertEqual(st_big, 413)

            # GET /mcp -> 405
            st_get, _, _ = _http_req(port, "GET", "/mcp", {"Authorization": f"Bearer {token}"})
            self.assertEqual(st_get, 405)

            # Non-initialize POST /mcp without Mcp-Session-Id -> 400
            tl_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
            st_nosid, _, _ = _http_req(port, "POST", "/mcp", auth_hdr, tl_body)
            self.assertEqual(st_nosid, 400)

            # Initialize -> 200 + Mcp-Session-Id
            init_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}).encode("utf-8")
            st_init, init_hdrs, init_data = _http_req(port, "POST", "/mcp", {**auth_hdr, "Origin": "https://claude.ai"}, init_body)
            self.assertEqual(st_init, 200)
            sid = init_hdrs.get("Mcp-Session-Id")
            self.assertTrue(sid and len(sid) == 32, init_hdrs)
            self.assertEqual(init_hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(json.loads(init_data)["result"]["serverInfo"]["name"], "MemIR-MCP")

            # Notification -> 202 Accepted
            notif_body = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
            st_notif, _, _ = _http_req(port, "POST", "/mcp", {**auth_hdr, "Mcp-Session-Id": sid}, notif_body)
            self.assertEqual(st_notif, 202)

            # tools/list -> ONLY cm_read in default HTTP readonly mode
            st_tl, _, tl_data = _http_req(port, "POST", "/mcp", {**auth_hdr, "Mcp-Session-Id": sid}, tl_body)
            self.assertEqual(st_tl, 200)
            tool_names = [t["name"] for t in json.loads(tl_data)["result"]["tools"]]
            self.assertEqual(tool_names, ["cm_read"])

            # Direct py_exec call rejected in readonly HTTP mode
            pe_body = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "py_exec", "arguments": {"code": "print(1)"}}}).encode("utf-8")
            st_pe, _, pe_data = _http_req(port, "POST", "/mcp", {**auth_hdr, "Mcp-Session-Id": sid}, pe_body)
            self.assertEqual(st_pe, 200)
            self.assertTrue(json.loads(pe_data)["result"]["isError"])

            # cm_read reads src/app.py cleanly while blocking .env
            sl_body = json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "cm_read", "arguments": {"op": "slices", "ranges": ["src/app.py:1-5", ".env:1-5"]}}}).encode("utf-8")
            st_sl, _, sl_data = _http_req(port, "POST", "/mcp", {**auth_hdr, "Mcp-Session-Id": sid}, sl_body)
            self.assertEqual(st_sl, 200)
            sl_txt = json.loads(sl_data)["result"]["content"][0]["text"]
            self.assertIn("compute_total", sl_txt)
            self.assertNotIn("secret_http_999", sl_txt)
            self.assertIn("Blocked read of sensitive secret file", sl_txt)

            # DELETE /mcp terminates session -> 204, then reuse -> 404
            st_del, _, _ = _http_req(port, "DELETE", "/mcp", {"Authorization": f"Bearer {token}", "Mcp-Session-Id": sid})
            self.assertEqual(st_del, 204)
            st_dead, _, _ = _http_req(port, "POST", "/mcp", {**auth_hdr, "Mcp-Session-Id": sid}, tl_body)
            self.assertEqual(st_dead, 404)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            for p in (proc.stdout, proc.stderr):
                if p:
                    p.close()

    def test_03_http_sandbox_mode_blocks_escapes_and_isolates_http_sessions(self):
        port = _free_port()
        token = "sandbox_tok_1234567890abcdef"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(ROOT / "server.py"),
                "--http",
                "--sandbox",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workspace-root",
                str(self.repo),
                "--auth-token",
                token,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            health = _wait_health(port, proc)
            self.assertEqual(health, {"status": "ok"})
            auth_hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

            # Initialize session 1
            init_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}).encode("utf-8")
            st_i1, h_i1, _ = _http_req(port, "POST", "/mcp", auth_hdr, init_body)
            self.assertEqual(st_i1, 200)
            sid1 = h_i1["Mcp-Session-Id"]
            hdr1 = {**auth_hdr, "Mcp-Session-Id": sid1}

            # Verify py_exec annotation reports openWorldHint=False in sandbox mode
            tl_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
            st_tl, _, tl_data = _http_req(port, "POST", "/mcp", hdr1, tl_body)
            self.assertEqual(st_tl, 200)
            tools = {t["name"]: t for t in json.loads(tl_data)["result"]["tools"]}
            self.assertIn("py_exec", tools)
            self.assertIs(tools["py_exec"]["annotations"]["openWorldHint"], False)

            # Sandboxed py_exec blocks raw open('.env'), open(outside), socket, subprocess, ctypes, sqlite3, _winapi/_posixsubprocess, symlink
            native_mod = "_winapi" if os.name == "nt" else "_posixsubprocess"
            code = (
                "import os\n"
                "http_sess_secret = 'ONLY_IN_S1'\n"
                "blocked = []\n"
                "for label, fn in [\n"
                "    ('env', lambda: open('.env').read()),\n"
                f"    ('out', lambda: open({str(self.outside)!r}).read()),\n"
                "    ('sock', lambda: __import__('socket')),\n"
                "    ('subp', lambda: __import__('subprocess')),\n"
                "    ('ctypes', lambda: __import__('ctypes')),\n"
                "    ('sqlite3', lambda: __import__('sqlite3')),\n"
                f"    ('native', lambda: __import__({native_mod!r})),\n"
                "    ('symlink', lambda: os.symlink('src/app.py', 'bad_link.py')),\n"
                "]:\n"
                "    try:\n"
                "        fn()\n"
                "        raise AssertionError('Should have blocked ' + label)\n"
                "    except PermissionError as exc:\n"
                "        assert '[sandbox]' in str(exc), str(exc)\n"
                "        blocked.append(label)\n"
                "assert open('src/app.py').read().startswith('def compute_total')\n"
                "r = apply_edits([{'path': 'src/app.py', 'old': 'return x * 2', 'new': 'return x * 3'}])\n"
                "assert r.ok, str(r)\n"
                "print('HTTP_SANDBOX_OK', ','.join(blocked))\n"
            )
            pe_body = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "py_exec", "arguments": {"code": code}}}).encode("utf-8")
            st, _, pe_data = _http_req(port, "POST", "/mcp", hdr1, pe_body)
            self.assertEqual(st, 200)
            res = json.loads(pe_data)["result"]
            self.assertFalse(res["isError"], res)
            self.assertIn("HTTP_SANDBOX_OK env,out,sock,subp,ctypes,sqlite3,native,symlink", res["content"][0]["text"])
            self.assertIn("return x * 3", (self.repo / "src" / "app.py").read_text(encoding="utf-8"))

            # Initialize distinct session 2 -> MUST have its own isolated worker RAM!
            st_i2, h_i2, _ = _http_req(port, "POST", "/mcp", auth_hdr, init_body)
            self.assertEqual(st_i2, 200)
            sid2 = h_i2["Mcp-Session-Id"]
            self.assertNotEqual(sid1, sid2)
            hdr2 = {**auth_hdr, "Mcp-Session-Id": sid2}

            pe2_body = json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "py_exec", "arguments": {"code": "print('S2_ISOLATED', 'http_sess_secret' not in globals())"}}}).encode("utf-8")
            st2, _, pe2_data = _http_req(port, "POST", "/mcp", hdr2, pe2_body)
            self.assertEqual(st2, 200)
            res2 = json.loads(pe2_data)["result"]
            self.assertFalse(res2["isError"], res2)
            self.assertIn("S2_ISOLATED True", res2["content"][0]["text"])

            # DELETE session 1 cleans up its worker without breaking session 2
            st_d1, _, _ = _http_req(port, "DELETE", "/mcp", {"Authorization": f"Bearer {token}", "Mcp-Session-Id": sid1})
            self.assertEqual(st_d1, 204)
            st_d1_again, _, _ = _http_req(port, "POST", "/mcp", hdr1, tl_body)
            self.assertEqual(st_d1_again, 404)

            pe2_check = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "py_exec", "arguments": {"code": "print('S2_STILL_OK')"}}}).encode("utf-8")
            st2_ok, _, pe2_ok = _http_req(port, "POST", "/mcp", hdr2, pe2_check)
            self.assertEqual(st2_ok, 200)
            self.assertIn("S2_STILL_OK", json.loads(pe2_ok)["result"]["content"][0]["text"])

            # Clean up session 2 worker before temp cleanup on Windows
            st_d2, _, _ = _http_req(port, "DELETE", "/mcp", {"Authorization": f"Bearer {token}", "Mcp-Session-Id": sid2})
            self.assertEqual(st_d2, 204)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            for p in (proc.stdout, proc.stderr):
                if p:
                    p.close()

    def test_04_http_ignores_inherited_codemode_mode_split_and_minimal_env(self):
        for env_val in ("split", "minimal"):
            port = _free_port()
            token = "env_readonly_guard_tok_123456"
            env = dict(os.environ)
            env["CODEMODE_MODE"] = env_val
            env.pop("CODEMODE_HTTP_ALLOW_UNSANDBOXED_SPLIT", None)
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    str(ROOT / "server.py"),
                    "--http",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--workspace-root",
                    str(self.repo),
                    "--auth-token",
                    token,
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            try:
                self.assertEqual(_wait_health(port, proc), {"status": "ok"})
                auth_hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
                init_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}).encode("utf-8")
                st_i, h_i, _ = _http_req(port, "POST", "/mcp", auth_hdr, init_body)
                self.assertEqual(st_i, 200)
                sid = h_i["Mcp-Session-Id"]
                tl_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
                st_tl, _, tl_data = _http_req(port, "POST", "/mcp", {**auth_hdr, "Mcp-Session-Id": sid}, tl_body)
                self.assertEqual(st_tl, 200)
                tool_names = [t["name"] for t in json.loads(tl_data)["result"]["tools"]]
                self.assertEqual(tool_names, ["cm_read"], f"CODEMODE_MODE={env_val} leaked tools: {tool_names}")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                for p in (proc.stdout, proc.stderr):
                    if p:
                        p.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
