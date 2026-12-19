# Privacy Policy — MemIR-MCP

**Effective Date:** December 18, 2026  
**Project:** MemIR-MCP & MemIR (`memir-dev/MemIR-MCP`)  
**License:** MIT License  
**Repository:** https://github.com/memir-dev/MemIR-MCP

---

## Summary (Plain English)

**MemIR-MCP is a 100% local, zero-dependency Model Context Protocol (MCP) stdio server.**

- **We collect zero personal data.** MemIR-MCP has no cloud backend, no remote servers, no user accounts, no cookies, no analytics, no telemetry, and no crash reporting.
- **No data is shared with `memir-dev` or any third party.** All indexing, searching, and execution happen exclusively on your local machine.
- **Secret files are blocked by default.** `.env`, private keys (`*.pem`, `*.key`, `id_rsa`, `id_ed25519`), credential JSONs, and `.ssh`/`.aws`/`.gnupg`/`.kube`/`.git` paths are blocked from read/search/diff/map output unless you explicitly set `CODEMODE_ALLOW_SECRETS=1`.
- **Hard lockdown controls built in.** Run with `--readonly` to physically disable Python execution (`py_exec`) and writes (`ir_write`), and `--workspace-root <dir>` to pin all operations to a single project directory.

---

## 1. Data Collection Practices

MemIR-MCP **does not collect, log, store, or transmit** any personal information, usage telemetry, IP addresses, device identifiers, source code, or prompts to `memir-dev` or any external server.

- **Implicit collection:** None. MemIR-MCP makes **zero** outbound HTTP/network requests during installation verification or runtime operation.
- **Explicit collection:** None. Tool arguments (such as `cwd`, search queries, or file slices) are supplied locally by your MCP client over local `stdin`/`stdout` JSON-RPC 2.0 solely to fulfill the requested tool call on your machine.

---

## 2. Local Data Accessed & Tool Annotation Alignment

MemIR-MCP operates strictly on local workspace files authorized by your MCP host configuration. Every tool's actual behavior aligns with its declared MCP tool annotations:

| MCP Tool | Server | MCP Annotations | Local Data Accessed & Behavior |
|---|---|---|---|
| `cm_read` | `server.py` | `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false` | **Strictly read-only (0 `exec`, 0 disk writes).** Reads workspace source files, `.gitignore`, and read-only `git` metadata within `cwd` / `--workspace-root` to return ASCII RepoMaps, search results, outlines, line slices, or diffs capped at `<= 8,800 B` UTF-8. |
| `py_exec` | `server.py` *(disabled in `--readonly`)* | `readOnlyHint: false`, `destructiveHint: true`, `openWorldHint: true` *(or `false` in `--sandbox`)* | Executes agent-provided Python code in a local persistent worker subprocess. In `--split` mode it runs at host OS user privilege; in `--sandbox` mode an irreversible CPython `sys.addaudithook` blocks sockets/DNS, subprocesses, native FFI, registry access, and file access outside `--workspace-root` or targeting `.git`/secret files. |
| `py_reset` | `server.py` *(disabled in `--readonly`)* | `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false` | Clears in-memory variables and restarts local worker subprocess(es); does not read or modify workspace files. |
| `ir_read` | `memir/server.py` | `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false` | **Strictly read-only (0 `exec`, 0 disk writes).** Static multi-language AST/lexical extraction, call-graph queries, symbol slicing, and read-only loading of local `.memir/` files. |
| `ir_write` | `memir/server.py` *(disabled in `--readonly`)* | `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: false`, `openWorldHint: false` | Atomically updates local `.memir/cache.json`, `.memir/memory.ir`, `.memir/snapshot.json`, or runs marker-guarded scaffold translators (`dry_run=true` default) strictly inside `--workspace-root` / `cwd`. |

---

## 3. Default Secret & Sensitive-File Protections

To reduce accidental leakage of local credentials into an AI context window, `cm_read`, `ir_read`, `ir_write`, `apply_edits`, `find_files`, `fuzzy_files`, `grep`, `outline`, `read_slices`, `read_json`, `tree`, `git_diff_summary`, and `git()` block or redact access by default to:

- **Dotenv files:** `.env` and `.env.*` (while preserving non-secret templates such as `.env.example`, `.env.sample`, `.env.template`, `.env.dist`, `.env.defaults`, `.env.schema`, `.env.spec`, `.env.md`, `.env.txt`).
- **Private keys & keystores:** `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `*.kdbx`, `*.ovpn`, `*.ppk`, `id_rsa`, `id_ed25519`, `id_ecdsa`, `id_dsa`, `master.key`.
- **Credential & token files:** `.npmrc`, `.pypirc`, `.netrc`, `_netrc`, `.htpasswd`, `.pgpass`, `.my.cnf`, `.git-credentials`, `.dockerconfigjson`, `credentials.json`, `client_secret*.json`, `client-secret*.json`, `service-account*.json`, `service_account*.json`, `secrets.{json,yaml,yml,toml,ini}`, `credentials.yml.enc`.
- **Credential & repository internal directories:** `.ssh/`, `.gnupg/`, `.aws/`, `.kube/`, and `.git/` (case-folded across macOS/Windows, resolving symlinks and Windows NTFS directory junctions including parent-directory links, and rejecting NUL bytes and Windows ADS paths). Read-only `git()` also strips git pathspec magic, blocks raw blob dumps (`git show <blob_sha>`), filters `git grep`, and redacts secret-file diff blocks in `git diff`/`show`/`log`.

Developers who explicitly need to inspect local `.env` or secret files in a trusted environment may opt in locally via `CODEMODE_ALLOW_SECRETS=1`.

> **Important honesty note for `py_exec`:** In `--sandbox` mode (`CODEMODE_SANDBOX=1` / `CODEMODE_MODE=sandbox`), an irreversible CPython `sys.addaudithook` closure installed before importing helpers (backed by captured C `nt`/`posix` primitives, evicting preloaded `_winapi`/`winreg`, and blocking imports of `subprocess`, `socket`, `ctypes`, `sqlite3`, `fcntl`, `mmap`, etc.) blocks Python-level `open()` outside `--workspace-root` or on secret/`.git` files, plus network sockets, subprocesses, SQLite, symlinks, native FFI, and registry access. However, `sys.addaudithook` is in-process defense-in-depth rather than an OS kernel VM, and CPython does not emit audit events for passive metadata probes (`os.stat`, `os.lstat`, `os.access`, `os.path.exists`, `os.readlink`). For strict read-only privacy isolation with Claude Desktop, Claude Code, or remote `--http`, start the server with **`--readonly --workspace-root /path/to/project`**.

---

## 4. Third-Party Sharing, Remote HTTP & MCP Host Boundary

- **Zero third-party sharing by MemIR-MCP:** MemIR-MCP does not send data to `memir-dev`, analytics vendors, ad networks, or third-party APIs.
- **Local stdio & self-hosted Streamable HTTP (`--http`) boundary:** Tool responses are returned either over local standard I/O (`stdin`/`stdout`) or — when you explicitly launch the optional self-hosted Streamable HTTP transport (`server.py --http`) — over authenticated HTTP (`Authorization: Bearer <token>`, default `--readonly`, DNS-rebinding `Host`/`Origin` validation, rate-limited) directly to your configured MCP client (e.g., Anthropic Claude / Claude Desktop / Claude Code / Claude Web via your own HTTPS reverse proxy, Google Antigravity, Cursor, or Codex). Once returned to your AI client, prompt/response handling is governed exclusively by your agreement and privacy policy with that AI provider.
- **Zero-spill output cap:** Tool responses are bounded to `<= 8,800 B` UTF-8 by default to prevent accidental dumping of entire repositories or large files into model prompts.

---

## 5. Data Storage, Retention & Deletion

MemIR-MCP practices **zero remote data retention** (no remote storage exists). All state remains strictly local on your machine:

| Local Artifact | Location | Purpose | Retention & How to Delete |
|---|---|---|---|
| Parse cache & session RAM | Process memory only | Fast incremental RepoMap & persistent `py_exec` variables | Ephemeral — cleared on `py_reset(session="*")` or when the MCP server exits. |
| Optional MemIR workspace cache/memory/checkpoint & local session handoff | `<project>/.memir/` (`cache.json`, `memory.ir`, `snapshot.json`, `index.json`, `checkpoint.ir`, `session_handoff.ir`) | Optional function summaries, `!RULE`/`!BUG` memory, LOD 2 snapshots, disk index, compact (`<= 1,200 B`) edit/verify checkpoint, and compact (`<= 4,200 B`) secret-scrubbed prior-session handoff (`@pending_prompt`, `@active_files`, `@recent_prompts`, `@prev_outcome`, `@last_outcome`, `@state`) | `checkpoint.ir` is written only by mutating `py_exec` helpers; `session_handoff.ir` is written inside `<project>/.memir/` **only** when `.memir/` already exists (never created in clean repos) and is strictly disabled (`0` repo writes) in `--readonly`. Before writing, all extracted transcript text passes through `redact_secrets()` (scrubbing `Bearer`, `sk-`, `ghp_`, `github_pat_`, `AIza`, `AKIA`, `xox*`, PEM private keys, credentialed DB connection strings, `token=/password=/secret=/api_key=` pairs, and secret-file paths to `[REDACTED]`). Delete anytime with `rm -rf .memir`. |
| Clean-repo & `--readonly` external handoff fallback | `~/.memir-mcp/handoffs/<workspace_hash>.ir` | Holds the `<= 4,200 B` secret-scrubbed `session_handoff.ir` outside your repository whenever `<project>/.memir/` does not exist or `--readonly` is active (never read by Core MCP `server.py` or `memir/`). Auto-expires after `24h` (`CODEMODE_HANDOFF_TTL_HOURS`; `@pending_prompt` expires after `30m`). | Local files only; never transmitted. Delete `~/.memir-mcp/handoffs/` anytime. |
| Optional Antigravity `SessionStart`, Context Guard & TTL Watcher state | `~/.gemini/config/plugins/code-mode/.last_workspace`, `.compact_epoch`, `<artifactDir>/scratch/cm_ctx_guard_*.json`, `cm_consumed_pending.json` | Written **only** by the optional Antigravity hooks (`session_start.py` / `context_guard.py`, never by Core MCP `server.py` or `cm_read`). `SessionStart` performs `0` repository writes (recording only a 1-shot SHA-1 marker in `cm_consumed_pending.json` outside the repo when consuming `@pending_prompt`, emitting `<= 5.5 KB`). When the Cold-Cache Circuit Breaker pauses a non-command prompt, it also copies the prompt to the local OS clipboard as a convenience backup (set `CODEMODE_NO_CLIPBOARD=1` to disable). The state file also keeps the last model id (e.g. `gemini-*` / `claude-*`) read from the transcript tail, used only to pick the model-aware cache TTL and show local model-switch / config-write warning cards. | Local files only; never transmitted; ignored by `server.py` when `--workspace-root` is set. Delete anytime or run `python install_antigravity.py --uninstall`. |
| Optional Claude Code hooks & multi-agent installer backups | `claude_code_hook.py` · `~/.memir-mcp/guard_state/` (`cm_ctx_guard_*.json`, `cm_consumed_pending.json`) · `~/.memir-mcp/backups/` | On `SessionStart`, `claude_code_hook.py` performs `0` repository writes and never reads `transcript_path` (emitting `<= 5.5 KB` startup/handoff or `<= 1.5 KB` post-compact context; `0` bytes on `source="clear"`; tracking 1-shot `@pending_prompt` consumption strictly outside the repo). On `UserPromptSubmit` and `Stop`, it reads the local `256 KB` tail of `transcript_path` solely to enforce the `$0.00` Cold-Cache Circuit Breaker (token counts plus the model id for the model-aware TTL) (with optional local clipboard backup, opt out via `CODEMODE_NO_CLIPBOARD=1`) and refresh secret-scrubbed `session_handoff.ir` (`0` repo writes in `--readonly`). `install_agents.py` stores pre-edit config backups in `~/.memir-mcp/backups/`. | Local only; never transmitted. Delete `~/.memir-mcp/` anytime or run `python install_agents.py --agent <name> --uninstall`. |

---

## 6. Authentication, Permissions & User Control

- **No accounts or OAuth tokens:** MemIR-MCP requires no login, no API keys, and no OAuth credentials.
- **Full user control & instant revocation:**
  - Restrict the server to read-only static exploration at any time by adding `--readonly` (removes `py_exec` / `py_reset` / `ir_write` from `tools/list` and rejects calls to them).
  - Restrict the server to a single directory by adding `--workspace-root /path/to/project` (or setting `CODEMODE_WORKSPACE_ROOT`).
  - Disable or uninstall permanently at any time by removing the `code-mode` / `memir` entry from your MCP host configuration (e.g., `claude_desktop_config.json`, `.mcp.json`, or `mcp_config.json`).

---

## 7. Contact & Privacy Inquiries

For privacy questions, data-handling feedback, or security concerns:

- **GitHub Issues (public support & privacy inquiries):** https://github.com/memir-dev/MemIR-MCP/issues
- **Private Security & Privacy Advisories:** https://github.com/memir-dev/MemIR-MCP/security/advisories/new
- **Security Policy:** See [SECURITY.md](SECURITY.md)

---

## 8. Policy Updates

Any updates to this Privacy Policy will be committed publicly in this repository (`PRIVACY.md`) with an updated effective date and full Git version history.
