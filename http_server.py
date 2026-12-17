#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency Remote Streamable HTTP MCP transport for MemIR-MCP (Python 3.8+ stdlib).

Implements MCP Streamable HTTP (2025-06-18):
  - POST   /mcp    : JSON-RPC 2.0 request -> JSON response (202 Accepted for notifications)
  - DELETE /mcp    : Terminate an active Mcp-Session-Id and stop its workers (204 No Content)
  - GET    /mcp    : 405 Method Not Allowed (JSON-response server; no unsolicited SSE stream)
  - GET    /health : Minimal unauthenticated liveness check (`{"status": "ok"}` only)

Security defaults:
  - Defaults to `--readonly` on `--http` (ignores inherited `CODEMODE_MODE=split` env var).
  - Mandatory `Authorization: Bearer <token>` on `/mcp` (constant-time hmac.compare_digest).
    Auto-generates a 32-byte random token on loopback if unset; refuses non-loopback binding
    unless `--auth-token` / `CODEMODE_HTTP_TOKEN` (>= 24 chars) AND `--workspace-root` are set
    (and refuses unsandboxed non-loopback `--split` unless `--allow-unsafe-split` is explicit).
  - DNS-rebinding & CSRF defenses: strict regex `Host` allowlist + normalized `Origin` validation.
  - Hardened DoS limits: 64-connection concurrency cap, 15s total body-read Slowloris deadline,
    512 KB body cap, separate rate-limiters for `/health`/`OPTIONS` vs `/mcp`, 256-session TTL store.
  - Enforces `Mcp-Session-Id` on all post-initialize requests and isolates HTTP `py_exec` workers
    per `Mcp-Session-Id` (cleaning them up on `DELETE /mcp` or TTL expiry).
  - Plain HTTP listener: place behind an HTTPS reverse proxy (Caddy, nginx, Cloudflare Tunnel,
    Tailscale Serve) before exposing beyond loopback (e.g., for Claude Web Connectors).
"""
from __future__ import annotations

import collections
import hmac
import http.server
import json
import os
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
import urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

MAX_BODY_BYTES = 512 * 1024  # 512 KB JSON-RPC body cap
BODY_READ_DEADLINE_SEC = 15.0
MAX_ACTIVE_CONNS = 64
MAX_HTTP_SESSIONS = 256
SESSION_TTL_SEC = 7200.0
DEFAULT_HTTP_RPM = 120
MIN_REMOTE_TOKEN_LEN = 24
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
WILDCARD_BIND_HOSTS = frozenset({"0.0.0.0", "::", ""})

_HOST_IPV6_RE = re.compile(r"^\[([0-9a-fA-F:]+)\](?::(\d{1,5}))?$")
_HOST_NAME_RE = re.compile(r"^([a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,253}[a-zA-Z0-9])?)(?::(\d{1,5}))?$")


def _extract_host_without_port(host_header: str) -> str:
    """Strictly parse Host header (rejecting spaces, userinfo, trailing junk, or invalid ports)."""
    h = (host_header or "").strip()
    if not h or any(c.isspace() for c in h):
        return ""
    m6 = _HOST_IPV6_RE.match(h)
    if m6:
        addr, port_s = m6.group(1).lower(), m6.group(2)
        if port_s is not None and not (1 <= int(port_s) <= 65535):
            return ""
        return addr
    m4 = _HOST_NAME_RE.match(h)
    if m4:
        addr, port_s = m4.group(1).lower(), m4.group(2)
        if port_s is not None and not (1 <= int(port_s) <= 65535):
            return ""
        return addr
    return ""


def _parse_csv(raw: str) -> list:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


def parse_http_args(argv):
    host = (os.environ.get("CODEMODE_HTTP_HOST") or "127.0.0.1").strip()
    port_raw = (os.environ.get("CODEMODE_HTTP_PORT") or "8765").strip()
    token = (os.environ.get("CODEMODE_HTTP_TOKEN") or "").strip()
    allowed_hosts = _parse_csv(os.environ.get("CODEMODE_ALLOWED_HOSTS") or "")
    allowed_origins = _parse_csv(os.environ.get("CODEMODE_ALLOWED_ORIGINS") or "")
    rpm_raw = (os.environ.get("CODEMODE_HTTP_RPM") or str(DEFAULT_HTTP_RPM)).strip()
    allow_unsafe_split = "--allow-unsafe-split" in argv[1:]

    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--host" and i + 1 < len(argv):
            host = argv[i + 1].strip()
            i += 2
            continue
        if a.startswith("--host="):
            host = a.split("=", 1)[1].strip()
        elif a == "--port" and i + 1 < len(argv):
            port_raw = argv[i + 1].strip()
            i += 2
            continue
        elif a.startswith("--port="):
            port_raw = a.split("=", 1)[1].strip()
        elif a == "--auth-token" and i + 1 < len(argv):
            token = argv[i + 1].strip()
            i += 2
            continue
        elif a.startswith("--auth-token="):
            token = a.split("=", 1)[1].strip()
        elif a == "--allowed-hosts" and i + 1 < len(argv):
            allowed_hosts.extend(_parse_csv(argv[i + 1]))
            i += 2
            continue
        elif a.startswith("--allowed-hosts="):
            allowed_hosts.extend(_parse_csv(a.split("=", 1)[1]))
        elif a == "--allowed-origins" and i + 1 < len(argv):
            allowed_origins.extend(_parse_csv(argv[i + 1]))
            i += 2
            continue
        elif a.startswith("--allowed-origins="):
            allowed_origins.extend(_parse_csv(a.split("=", 1)[1]))
        elif a == "--rpm" and i + 1 < len(argv):
            rpm_raw = argv[i + 1].strip()
            i += 2
            continue
        elif a.startswith("--rpm="):
            rpm_raw = a.split("=", 1)[1].strip()
        i += 1

    try:
        port = int(port_raw)
        if not (0 <= port <= 65535):
            raise ValueError("port out of range")
    except ValueError:
        raise SystemExit("Invalid --port value: %r (expected 0-65535)." % (port_raw,))

    try:
        rpm = max(10, min(int(rpm_raw), 6000))
    except ValueError:
        rpm = DEFAULT_HTTP_RPM

    return {
        "host": host or "127.0.0.1",
        "port": port,
        "token": token,
        "allowed_hosts": allowed_hosts,
        "allowed_origins": allowed_origins,
        "rpm": rpm,
        "allow_unsafe_split": allow_unsafe_split,
    }


class _RateLimiter:
    """Thread-safe per-IP 60-second sliding-window rate limiter."""

    def __init__(self, max_per_min=DEFAULT_HTTP_RPM):
        self.max_per_min = max(10, int(max_per_min))
        self._lock = threading.Lock()
        self._buckets = {}

    def allow(self, ip: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            q = self._buckets.get(ip)
            if q is None:
                if len(self._buckets) >= 1024:
                    stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] < cutoff]
                    for k in stale[:256]:
                        self._buckets.pop(k, None)
                    if len(self._buckets) >= 1024:
                        self._buckets.pop(next(iter(self._buckets)), None)
                q = collections.deque()
                self._buckets[ip] = q
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_per_min:
                return False
            q.append(now)
            return True


class _SessionRegistry:
    """Thread-safe bounded MCP HTTP session store with TTL eviction & worker cleanup hook."""

    def __init__(self, max_sessions=MAX_HTTP_SESSIONS, ttl_sec=SESSION_TTL_SEC, on_evict=None):
        self.max_sessions = max_sessions
        self.ttl_sec = ttl_sec
        self._on_evict = on_evict
        self._lock = threading.Lock()
        self._sessions = {}

    def _prune_locked(self, now):
        expired = [sid for sid, ts in self._sessions.items() if (now - ts) > self.ttl_sec]
        for sid in expired:
            self._sessions.pop(sid, None)
        return expired

    def _notify_evicted(self, sids):
        if self._on_evict and sids:
            for sid in sids:
                try:
                    self._on_evict(sid)
                except Exception:
                    pass

    def create(self) -> str:
        now = time.monotonic()
        sid = secrets.token_hex(16)
        evicted = []
        with self._lock:
            evicted.extend(self._prune_locked(now))
            while len(self._sessions) >= self.max_sessions:
                oldest = min(self._sessions.items(), key=lambda kv: kv[1])[0]
                self._sessions.pop(oldest, None)
                evicted.append(oldest)
            self._sessions[sid] = now
        self._notify_evicted(evicted)
        return sid

    def touch(self, sid: str) -> bool:
        now = time.monotonic()
        evicted = []
        ok = False
        with self._lock:
            evicted.extend(self._prune_locked(now))
            if sid in self._sessions:
                self._sessions[sid] = now
                ok = True
        self._notify_evicted(evicted)
        return ok

    def delete(self, sid: str) -> bool:
        with self._lock:
            existed = self._sessions.pop(sid, None) is not None
        if existed:
            self._notify_evicted([sid])
        return existed


def _http_worker_session_name(sid: str) -> str:
    return "http_" + sid[:12]


class CodeModeHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address,
        handler_cls,
        *,
        mcp_server_mod,
        auth_token: str,
        allowed_hosts: set,
        allowed_origins: set,
        rpm: int = DEFAULT_HTTP_RPM,
        max_conns: int = MAX_ACTIVE_CONNS,
    ):
        if ":" in str(server_address[0]):
            self.address_family = socket.AF_INET6
        self.mcp_server = mcp_server_mod
        self.auth_token = auth_token
        self.allowed_hosts = frozenset(h.lower() for h in allowed_hosts if h)
        self.allowed_origins = frozenset(o.rstrip("/").lower() for o in allowed_origins if o)
        # Separate limiters so unauthenticated /health or OPTIONS floods cannot lock out authenticated /mcp
        self.mcp_limiter = _RateLimiter(max_per_min=rpm)
        self.public_limiter = _RateLimiter(max_per_min=max(rpm, 240))
        self._conn_sem = threading.Semaphore(max(4, int(max_conns)))
        self.sessions = _SessionRegistry(on_evict=self._cleanup_session_workers)
        super().__init__(server_address, handler_cls)

    def server_bind(self):
        """Bind without `socket.getfqdn()`: reverse-DNS lookups can stall startup for many seconds
        (notably on macOS runners) and `server_name` is never used by this transport."""
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port

    def _cleanup_session_workers(self, sid: str):
        srv = self.mcp_server
        sess = _http_worker_session_name(sid)
        if hasattr(srv, "do_py_reset"):
            try:
                srv.do_py_reset({"session": "*"}, default_session=sess)
                return
            except Exception:
                pass
        if hasattr(srv, "stop_session_worker"):
            try:
                srv.stop_session_worker(sess)
            except Exception:
                pass

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(blocking=False):
            try:
                request.settimeout(1.0)
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Connection: close\r\n"
                    b"Content-Length: 31\r\n\r\n"
                    b'{"error":"Server busy (limit)"}'
                )
            except OSError:
                pass
            self.shutdown_request(request)
            return
        t = threading.Thread(target=self._bounded_process_thread, args=(request, client_address), daemon=True)
        try:
            t.start()
        except Exception:
            self._conn_sem.release()
            self.shutdown_request(request)
            raise

    def _bounded_process_thread(self, request, client_address):
        try:
            self.process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


class CodeModeMCPHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, fmt, *args):
        sys.stderr.write("[codemode-http] %s - %s\n" % (self.address_string(), fmt % args))
        sys.stderr.flush()

    def _normalize_allowed_origin(self, raw_origin: str):
        """Return normalized `scheme://netloc` if Origin is strictly valid & allowed, else None."""
        s = (raw_origin or "").strip()
        if not s:
            return ""
        try:
            parsed = urllib.parse.urlparse(s)
        except Exception:
            return None
        if parsed.scheme not in ("http", "https"):
            return None
        if parsed.path or parsed.params or parsed.query or parsed.fragment:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        try:
            _ = parsed.port  # validates numeric port 0..65535
        except ValueError:
            return None
        host = (parsed.hostname or "").lower()
        if not host:
            return None
        norm = ("%s://%s" % (parsed.scheme, parsed.netloc)).lower()
        if self.server.allowed_origins:
            return norm if norm in self.server.allowed_origins else None
        return norm if host in LOOPBACK_HOSTS else None

    def _base_security_headers(self, extra=None, norm_origin=None):
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
        }
        if norm_origin:
            headers["Access-Control-Allow-Origin"] = norm_origin
            headers["Vary"] = "Origin"
        if extra:
            headers.update(extra)
        return headers

    def _graceful_half_close(self):
        """RFC 7230 §6.6 half-close so clients receive early 4xx responses (e.g. 413) without TCP RST."""
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            return
        deadline = time.monotonic() + 0.15
        drained = 0
        orig_to = None
        try:
            orig_to = self.connection.gettimeout()
            while drained < 1024 * 1024:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.connection.settimeout(min(left, 0.05))
                chunk = self.connection.recv(16384)
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass
        finally:
            if orig_to is not None:
                try:
                    self.connection.settimeout(orig_to)
                except OSError:
                    pass

    def _send_json(self, status: int, obj: dict, extra_headers=None, close_conn: bool = False):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        norm_orig = getattr(self, "_validated_origin", "")
        hdrs = self._base_security_headers(extra_headers, norm_origin=norm_orig)
        hdrs["Content-Type"] = "application/json; charset=utf-8"
        hdrs["Content-Length"] = str(len(raw))
        closing = bool(close_conn or status >= 400)
        if closing:
            self.close_connection = True
            hdrs["Connection"] = "close"
        self.send_response(status)
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)
        if closing:
            self._graceful_half_close()

    def _send_empty(self, status: int, extra_headers=None, close_conn: bool = False):
        norm_orig = getattr(self, "_validated_origin", "")
        hdrs = self._base_security_headers(extra_headers, norm_origin=norm_orig)
        hdrs["Content-Length"] = "0"
        closing = bool(close_conn or status >= 400)
        if closing:
            self.close_connection = True
            hdrs["Connection"] = "close"
        self.send_response(status)
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        if closing:
            self._graceful_half_close()

    def _check_host_and_origin(self) -> bool:
        self._validated_origin = ""
        host_hdr = self.headers.get("Host") or ""
        host_only = _extract_host_without_port(host_hdr)
        if not host_only or host_only not in self.server.allowed_hosts:
            self._send_json(403, {"error": "Forbidden Host header (DNS rebinding protection)."}, close_conn=True)
            return False
        raw_origin = (self.headers.get("Origin") or "").strip()
        if raw_origin:
            norm = self._normalize_allowed_origin(raw_origin)
            if not norm:
                self._send_json(403, {"error": "Forbidden Origin header."}, close_conn=True)
                return False
            self._validated_origin = norm
        return True

    def _check_rate_limit(self, limiter) -> bool:
        ip = self.client_address[0] if self.client_address else "unknown"
        if not limiter.allow(ip):
            self._send_json(429, {"error": "Rate limit exceeded."}, extra_headers={"Retry-After": "60"}, close_conn=True)
            return False
        return True

    def _check_bearer_auth(self) -> bool:
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            self._send_json(
                401,
                {"error": "Missing or invalid Authorization: Bearer token."},
                extra_headers={"WWW-Authenticate": 'Bearer realm="MemIR-MCP"'},
                close_conn=True,
            )
            return False
        provided = auth[7:].strip()
        if not provided or not hmac.compare_digest(provided.encode("utf-8"), self.server.auth_token.encode("utf-8")):
            self._send_json(
                401,
                {"error": "Invalid bearer token."},
                extra_headers={"WWW-Authenticate": 'Bearer realm="MemIR-MCP"'},
                close_conn=True,
            )
            return False
        return True

    def _read_body_with_deadline(self, length: int, deadline_sec: float = BODY_READ_DEADLINE_SEC):
        """Read exact `length` bytes with a hard total deadline to defeat Slowloris stalls."""
        if length == 0:
            return b"", None
        end_at = time.monotonic() + deadline_sec
        chunks = []
        remaining = length
        orig_to = self.connection.gettimeout()
        read_once = getattr(self.rfile, "read1", self.rfile.read)
        try:
            while remaining > 0:
                left = end_at - time.monotonic()
                if left <= 0:
                    return None, "timeout"
                self.connection.settimeout(min(left, 5.0))
                chunk = read_once(min(remaining, 16384))
                if not chunk:
                    return None, "eof"
                chunks.append(chunk)
                remaining -= len(chunk)
        except socket.timeout:
            return None, "timeout"
        except OSError:
            return None, "eof"
        finally:
            try:
                self.connection.settimeout(orig_to)
            except OSError:
                pass
        return b"".join(chunks), None

    def _clean_path(self) -> str:
        return urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"

    def do_OPTIONS(self):
        if not self._check_host_and_origin() or not self._check_rate_limit(self.server.public_limiter):
            return
        if self._clean_path() != "/mcp":
            self._send_empty(404)
            return
        self._send_empty(
            204,
            extra_headers={
                "Access-Control-Allow-Methods": "POST, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version",
                "Access-Control-Expose-Headers": "Mcp-Session-Id, MCP-Protocol-Version",
                "Access-Control-Max-Age": "600",
            },
        )

    def do_GET(self):
        if not self._check_host_and_origin():
            return
        path = self._clean_path()
        if path == "/health":
            if not self._check_rate_limit(self.server.public_limiter):
                return
            self._send_json(200, {"status": "ok"})
            return
        if path == "/mcp":
            if not self._check_rate_limit(self.server.mcp_limiter) or not self._check_bearer_auth():
                return
            self._send_json(
                405,
                {"error": "GET /mcp SSE stream is not offered; send JSON-RPC requests via POST /mcp."},
                extra_headers={"Allow": "POST, DELETE, OPTIONS"},
            )
            return
        self._send_json(404, {"error": "Not found."})

    def do_DELETE(self):
        if not self._check_host_and_origin() or not self._check_rate_limit(self.server.mcp_limiter) or not self._check_bearer_auth():
            return
        if self._clean_path() != "/mcp":
            self._send_json(404, {"error": "Not found."})
            return
        sid = (self.headers.get("Mcp-Session-Id") or "").strip()
        if not sid or not self.server.sessions.delete(sid):
            self._send_json(404, {"error": "Unknown or missing Mcp-Session-Id."})
            return
        self._send_empty(204)

    def do_POST(self):
        if not self._check_host_and_origin() or not self._check_rate_limit(self.server.mcp_limiter) or not self._check_bearer_auth():
            return
        if self._clean_path() != "/mcp":
            self._send_json(404, {"error": "Not found."})
            return

        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send_json(415, {"error": "Content-Type must be application/json."}, close_conn=True)
            return

        cl_raw = self.headers.get("Content-Length")
        if cl_raw is None:
            self._send_json(411, {"error": "Content-Length header is required."}, close_conn=True)
            return
        try:
            length = int(cl_raw)
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length."}, close_conn=True)
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(413, {"error": "Payload exceeds %d-byte limit." % MAX_BODY_BYTES}, close_conn=True)
            return

        body, read_err = self._read_body_with_deadline(length)
        if read_err == "timeout":
            self._send_json(408, {"error": "Request body read timed out."}, close_conn=True)
            return
        if read_err or body is None:
            self._send_json(400, {"error": "Incomplete request body."}, close_conn=True)
            return

        try:
            message = json.loads(body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return

        if not isinstance(message, dict) or "method" not in message:
            self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC request"}})
            return

        method = message.get("method")
        sid_in = (self.headers.get("Mcp-Session-Id") or "").strip()
        if method != "initialize":
            if not sid_in:
                self._send_json(400, {"error": "Missing Mcp-Session-Id header; call initialize first."})
                return
            if not self.server.sessions.touch(sid_in):
                self._send_json(404, {"error": "Session expired or unknown Mcp-Session-Id; re-initialize."})
                return

        if "id" not in message:
            self._send_empty(202)
            return

        srv = self.server.mcp_server
        worker_sess = _http_worker_session_name(sid_in) if sid_in else None
        try:
            response = srv.handle_request(message, default_session=worker_sess)
        except Exception:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32603, "message": "Internal server error"},
            }

        extra = {"MCP-Protocol-Version": srv.DEFAULT_PROTOCOL}
        if method == "initialize":
            extra["Mcp-Session-Id"] = self.server.sessions.create()
        elif sid_in:
            extra["Mcp-Session-Id"] = sid_in
        self._send_json(200, response, extra_headers=extra)


def create_http_server(argv=None, mcp_server_mod=None):
    """Build and validate a CodeModeHTTPServer instance (also usable directly in tests)."""
    if mcp_server_mod is None:
        import server as mcp_server_mod  # noqa: E402

    cfg = parse_http_args(argv or sys.argv)
    host = cfg["host"]
    host_low = host.lower().strip("[]")
    is_loopback = host_low in LOOPBACK_HOSTS

    if not is_loopback:
        if not cfg["token"]:
            raise SystemExit(
                "Refusing to bind non-loopback host '%s' without CODEMODE_HTTP_TOKEN (or --auth-token)." % host
            )
        if len(cfg["token"]) < MIN_REMOTE_TOKEN_LEN:
            raise SystemExit(
                "Refusing non-loopback bind with short auth token (< %d chars). Use >= 24 high-entropy chars."
                % MIN_REMOTE_TOKEN_LEN
            )
        if not getattr(mcp_server_mod, "WORKSPACE_ROOT", ""):
            raise SystemExit(
                "Refusing to bind non-loopback host '%s' without --workspace-root (or CODEMODE_WORKSPACE_ROOT)." % host
            )
        if (
            mcp_server_mod.SERVER_MODE in ("split", "minimal")
            and not getattr(mcp_server_mod, "SANDBOX_MODE", False)
            and not cfg["allow_unsafe_split"]
        ):
            raise SystemExit(
                "Refusing unsandboxed --%s mode on non-loopback host '%s'. "
                "Use --readonly or --sandbox (or pass --allow-unsafe-split explicitly)."
                % (mcp_server_mod.SERVER_MODE, host)
            )

    token = cfg["token"]
    generated = False
    if not token:
        token = secrets.token_urlsafe(32)
        generated = True

    allowed_hosts = set(LOOPBACK_HOSTS)
    if host_low not in WILDCARD_BIND_HOSTS:
        allowed_hosts.add(host_low)
    for ah in cfg["allowed_hosts"]:
        parsed_ah = _extract_host_without_port(ah)
        if parsed_ah and parsed_ah not in WILDCARD_BIND_HOSTS:
            allowed_hosts.add(parsed_ah)

    httpd = CodeModeHTTPServer(
        (host, cfg["port"]),
        CodeModeMCPHandler,
        mcp_server_mod=mcp_server_mod,
        auth_token=token,
        allowed_hosts=allowed_hosts,
        allowed_origins=set(cfg["allowed_origins"]),
        rpm=cfg["rpm"],
    )
    httpd._generated_token = generated
    httpd._cfg = cfg
    return httpd


def run_from_cli(argv=None):
    import server as mcp_server_mod  # noqa: E402

    httpd = create_http_server(argv or sys.argv, mcp_server_mod=mcp_server_mod)
    actual_host, actual_port = httpd.server_address[:2]
    mode_label = mcp_server_mod.SERVER_MODE + ("+sandbox" if getattr(mcp_server_mod, "SANDBOX_MODE", False) else "")
    sys.stderr.write(
        "[codemode-http] Listening on http://%s:%d/mcp (mode=%s, workspace_root=%s, rpm=%d)\n"
        % (actual_host, actual_port, mode_label, mcp_server_mod.WORKSPACE_ROOT or "<unlocked>", httpd.mcp_limiter.max_per_min)
    )
    if httpd._generated_token:
        sys.stderr.write("[codemode-http] Generated Bearer token: %s\n" % httpd.auth_token)
    if mcp_server_mod.SERVER_MODE in ("split", "minimal") and not getattr(mcp_server_mod, "SANDBOX_MODE", False):
        sys.stderr.write(
            "[codemode-http] WARNING: --%s mode exposes host-privilege py_exec over HTTP. "
            "Prefer --readonly or --sandbox for remote access.\n" % mcp_server_mod.SERVER_MODE
        )
    sys.stderr.write(
        "[codemode-http] NOTE: Plain HTTP listener. Terminate TLS via reverse proxy (Caddy/nginx/Cloudflare Tunnel) "
        "before exposing to Claude Web or remote hosts.\n"
    )
    sys.stderr.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        mcp_server_mod.stop_all_workers()


if __name__ == "__main__":
    if "--http" not in sys.argv[1:]:
        sys.argv.insert(1, "--http")
    run_from_cli(sys.argv)
