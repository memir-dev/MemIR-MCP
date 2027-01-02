# Security Policy — MemIR-MCP

## Supported Versions

| Version | Supported |
|---|---|
| `1.5.x` | Yes (current — native Rust `GitReadOnlyCmd`, `WorkspaceJail`, and `IntactSliceReceipt` hardening) |
| `< 1.5.0` | No (upgrade to `1.5.1` for `--readonly` Git flag/pathspec-magic, Windows `\\?\`/`..` jail, and symlink/junction hardening) |

---

## Security Architecture & Trust Boundaries

MemIR-MCP uses an explicit **split-privilege architecture** so MCP hosts (Claude Desktop, Claude Code, Google Antigravity, Cursor, Codex) can separate safe read-only code navigation from local execution:

1. **Static Read-Only Surface (`cm_read`, `ir_read`):**
   - Annotated with `readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false`.
   - Zero `exec()` / `eval()`, zero disk writes, zero network calls.
   - Enforces workspace root containment, symlink and Windows NTFS directory junction resolution (including dangling junctions via `os.path.lexists()` + `os.path.realpath()`), `.git` blocking (case-folded for macOS `.GIT` and Windows trailing-dot `.git.`), NUL byte & Windows Alternate Data Stream (`file:stream`) rejection, and default blocking of sensitive secret files (`.env`, `*.pem`, `*.key`, `id_rsa`, `credentials.json`, `.ssh/`, `.aws/`, `.gnupg/`, `.kube/`).
   - Read-only `git:` (`GitReadOnlyCmd` in Rust and `git()` in Python) uses quote-aware parsing, a strict `branch` listing allowlist (blocking `-D`, `-d`, `-m`, `-M`, `-f`, and branch creation), blocks file-writing/config/external-diff flags (`--output`, `-o`, `--ext-diff`, `--no-index`, `-c`, `--git-dir`, `--work-tree`), blocks secret-file git specs across all `:` segments and Git pathspec magic (`HEAD:.env`, `:0:.env`, `:(top).env`, `:(icase).env`, `:/.env`), and disables git hooks/locks (`--no-optional-locks`, `-c core.fsmonitor=false`, `-c diff.external=`).
   - `WorkspaceJail` in Rust normalizes `..` lexically and strips Windows `\\?\` verbatim prefixes before enforcing `CODEMODE_WORKSPACE_ROOT`, resolving relative `cwd` arguments strictly inside the jail root.

2. **Execution Surface (`py_exec`, `py_reset`):**
   - Annotated with `readOnlyHint: false, destructiveHint: true, openWorldHint: true` (or `openWorldHint: false` when `--sandbox` is active).
   - **Honest trust boundary (`--split` vs `--sandbox`):**
     - In default `--split` mode, `py_exec` runs Python in a local subprocess with your host OS user privileges — equivalent to giving the AI agent a local terminal/shell.
     - In **`--sandbox` mode (alias `--guard`; `CODEMODE_SANDBOX=1` / `CODEMODE_MODE=sandbox|guard`)** — best understood as a *guardrail* against accidental or careless agent actions, not a security sandbox — `worker.py` evicts preloaded `_winapi`/`winreg`/`_imp` entries and installs an irreversible CPython `sys.addaudithook` closure **before** importing `cm_helpers` or running any user code. Path resolution inside the hook calls only captured C builtins (`nt`/`posix`) and pure string ops (never `ntpath`/`posixpath`/`os.path` or mutable `builtins`), so monkey-patching `os.path.*`, `builtins.len`, `builtins.any`, `builtins.range`, `builtins.getattr`, or `cm_helpers` cannot bypass it. It blocks imports & calls for `subprocess`/`_winapi`/`_posixsubprocess`/`_imp`, `socket`/`urllib`/`http`, `ctypes`/`cffi`, `sqlite3`/`_sqlite3`, `winreg`, `fcntl`, `mmap`, `os.symlink`/`os.link`, directory-FD `os.open` (`dir_fd` defense), integer-FD path ops, protected env mutations (`CODEMODE_*`, `PATH`, `PYTHON*`), and reads/writes/`chdir` outside the immutable `--workspace-root` or touching `.git`/sensitive secret files (allowing read-only stdlib imports). *Important honesty note:* CPython audit hooks are in-process defense-in-depth, **not** an OS kernel container/VM — CPython does not audit passive metadata probes (`os.stat`, `os.lstat`, `os.access`, `os.path.exists`, `os.readlink`), and PEP 578 hooks cannot guarantee isolation against determined in-process manipulation of CPython/`importlib` internals. For adversarial/untrusted repositories, use `--readonly` or run inside Docker/Podman/VM.
   - Built-in helper `apply_edits()` enforces workspace-root containment, symlink/junction checks, `.git` blocking, secret-file blocking, and in-RAM `undo_edits()` snapshots.

3. **Hard Lockdown & Remote HTTP Modes (Recommended for Untrusted Repos or Claude Desktop / Claude Web):**
   - **`--readonly` (`CODEMODE_MODE=readonly`):** Physically removes `py_exec`, `py_reset`, and `ir_write` from `tools/list` and rejects any direct call to them at the server layer.
   - **`--sandbox` / `--guard` (`CODEMODE_SANDBOX=1` / `CODEMODE_MODE=sandbox|guard`):** Always pins an immutable `WORKSPACE_ROOT` at startup (explicit `--workspace-root` recommended; never derived from caller `cwd`) and enforces the pure-C-primitive `sys.addaudithook`.
   - **`--workspace-root <dir>` (`CODEMODE_WORKSPACE_ROOT` / `MEMIR_WORKSPACE_ROOT`):** Hard-pins every `cm_read`, `ir_read`, and `ir_write` operation (including `cm_read(op="diff")` and `op="map"`) to subdirectories of `<dir>`, disables global cwd inference, and pins `py_exec`'s `cwd` parameter, `--sandbox` root, and `apply_edits()` helper to `<dir>`.
   - **`--http` (`http_server.py` — Remote Streamable HTTP `2025-06-18`):** Defaults to `--readonly` (ignoring inherited `CODEMODE_MODE=split`), enforces constant-time Bearer token auth (`Authorization: Bearer <token>` — prefer `CODEMODE_HTTP_TOKEN` env var over CLI `--auth-token` to avoid process-list exposure), refuses non-loopback binding without BOTH a `>= 24`-char token and `--workspace-root` (and requires explicit `--allow-unsafe-split` for unsandboxed remote `--split`), requires `Mcp-Session-Id` on all post-initialize calls (scoping & cleaning up `py_exec` workers per HTTP session), validates strict `Host`/`Origin` syntax against DNS rebinding & CSRF, caps concurrency (64) and Slowloris body reads (15s / 512 KB), and uses separate per-IP rate limiters (`client_address[0]`; note that behind a reverse proxy, configure proxy-level per-client IP rate limiting too). Always terminate TLS via an HTTPS reverse proxy (Caddy, nginx, Cloudflare Tunnel, Tailscale Serve) before exposing beyond `127.0.0.1`.

### Recommended Hardened Configuration (Claude Desktop / Claude Code / Any MCP Host)

**Strict Read-Only + Workspace-Pinned (highest privacy/safety):**

```json
{
  "mcpServers": {
    "code-mode": {
      "command": "python",
      "args": [
        "-u",
        "/path/to/MemIR-MCP/server.py",
        "--readonly",
        "--workspace-root",
        "/path/to/your/project"
      ]
    }
  }
}
```

**Split-Privilege + Workspace-Pinned (read-only `cm_read` + workspace-pinned `py_exec`):**

```json
{
  "mcpServers": {
    "code-mode": {
      "command": "python",
      "args": [
        "-u",
        "/path/to/MemIR-MCP/server.py",
        "--workspace-root",
        "/path/to/your/project"
      ]
    }
  }
}
```

For untrusted third-party repositories where you still want `py_exec`, run the MCP server inside an OS container (Docker/Podman) or VM.

---

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities in public GitHub issues.

- Report privately via **GitHub Security Advisories**: https://github.com/memir-dev/MemIR-MCP/security/advisories/new
- Include: affected version/commit, OS & Python version, reproduction steps or PoC, and potential impact.
- We aim to acknowledge reports within **72 hours** and release a verified fix promptly.

For privacy and data-handling details, see [PRIVACY.md](PRIVACY.md).
