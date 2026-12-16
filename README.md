<div align="center">

# ⚡ CodeModeAgy

**Cut AI coding agent tool calls by 68% and token quota by up to 42% — with zero dependencies.**

[![CI](https://github.com/memir-dev/CodeModeAgy/actions/workflows/ci.yml/badge.svg)](https://github.com/memir-dev/CodeModeAgy/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)](#quick-start)
[![Version 1.3.2](https://img.shields.io/badge/version-1.3.2-2ea44f)](#the-3-mcp-tools--27-preloaded-helpers)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-38BDF8)](#security--safety-boundaries)
[![Privacy Policy](https://img.shields.io/badge/privacy-100%25%20local%20%C2%B7%200%20telemetry-2ea44f)](PRIVACY.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

English · [Tiếng Việt](README.vi.md) · [Quick Start](#quick-start) · [What's Inside](#whats-inside-core-vs-optional-vs-experimental) · [Benchmarks](BENCHMARKS.md) · [Tools & MemIR](#the-3-mcp-tools--27-preloaded-helpers) · [Swarm & CLI](#swarm--terminal-sandbox-cli) · [Privacy](PRIVACY.md) · [Security](SECURITY.md) · [FAQ](#faq)

</div>

<p align="center">
  <img src="docs/demo.svg" width="960" alt="How CodeModeAgy & MemIR prune a 306-file repo into a 1-hop call-tree and patch in 1 round-trip" />
</p>

A local [MCP](https://modelcontextprotocol.io/) server that pairs a **static read-only ASCII RepoMap (`cm_read`)** with a **persistent Python REPL (`py_exec`)** in just **3 flat-schema tools (`2.8 KB` total)**. Built for **Google Antigravity**, and works out-of-the-box with **Claude Code, Cursor, Codex, and any stdio MCP host**.

- **Stop burning turns on serial tool calls:** Batch searches, multi-file atomic edits, and parallel `.venv` checks into **1 round-trip** (`-68%` work calls, `-31%` LLM turns in full-lifecycle A/B builds).
- **Map 300+ file repos without blowing context:** Built-in **MemIR** compresses a `10.77 MB` monorepo into an `8.6 KB` pure-ASCII call-graph (`141 ms` warm, `-42.1%` token quota).
- **Safe split-privilege by default:** `cm_read` is strictly static & zero-exec (`readOnlyHint: true`, safe for Plan Mode & auto-allow). Need hard read-only lockdown? Pass `--readonly` to physically disable `py_exec`.
- **Zero `pip install`, zero telemetry:** 100% Python `>= 3.8` standard library.

---

## What's Inside (Core vs Optional vs Experimental)

**CodeModeAgy is one thing:** a local MCP server that lets an AI agent *read a repo cheaply* (`cm_read` + MemIR map) and *edit/verify in batches* (`py_exec`). Everything else is opt-in.

| Tier | What | Enabled by default? | Stability |
|---|---|---|---|
| **Core** | `cm_read` (session dedup + 2nd-hit auto-heal across search / outline / slices up to `24 KB` opt-in / diff / MemIR v2 `map`, `callers:`, `impact:`, `handoff:`) · `py_exec` + `py_reset` with 27 preloaded helpers (`apply_edits` auto-merge, `.memir/checkpoint.ir`, `drop_vars`, ...) · secret-file guards · `--readonly` · `--workspace-root` | Yes (stdio) | Stable — covered by CI on Windows, Ubuntu, macOS |
| **Optional** | `--sandbox` / `--guard` (in-process CPython **guardrail** for `py_exec` — not an OS sandbox) · `--http` remote Streamable HTTP transport · standalone MemIR server/CLI (`memir/server.py`, `python -m memir`) · Antigravity plugin installer, `SessionStart` hook & Context/Cache Guard (`context_guard.py`) | No — pass a flag or run separately | Stable, but read the trade-offs in [SECURITY.md](SECURITY.md) |
| **Experimental** | MemIR selective translators (`ir_write(op="compile")`, `python -m memir compile`; adapters `data_api`, `scene_ci`) | No — never loaded unless you call `compile` | May change or be removed; not part of the agent routing rules |

> If you only want the core: run `server.py` (or `server.py --readonly`) and ignore everything else.

---

## Benchmark Summary

Every number below was parsed directly from live agent `transcript_full.jsonl` telemetry (100% test pass on both arms). See **[BENCHMARKS.md](BENCHMARKS.md)** for all 5 full tables, per-stage breakdowns, and real Gemini tokenizer probes.

| Benchmark Scenario | Baseline (Built-in Tools) | **CodeModeAgy** | Delta |
|---|---:|---:|---:|
| **2 Full-Lifecycle Projects** *(~3.6k LOC, Python + Node.js, 26/26 tests)* | `50` work calls · `29` turns · `1.87M` tok | **`16` work calls · `20` turns · `1.26M` tok** | **`-68.0%` calls · `-31.0%` turns · `-37.1%` cache · `-15.8%` time** |
| **306-File (`10.77 MB`) Monorepo Cold Audit** *(100% accuracy)* | `9` calls · `7` turns · `74.2k` billable eq | **`2` calls · `4` turns · `42.9k` billable eq** | **`-77.8%` calls · `-42.1%` quota · `1,283.7×` compression** |
| **Real Monorepo Search & 147-File `git diff`** | `5.52 s` search · truncated diff | **`117.4 ms` search · `144/144` (100%) diff** | **`47×` faster search · `0` disk spills (`<= 8.8 KB` cap)** |

> **Honest caveats (where it's NOT better):**
> - **Tiny repos (`<= 8` files):** Parallel native `read_file` beats running a RepoMap first (`AGENTS.md` routes `cm_read(op="map")` to `>= 15`-file repos).
> - **Small models (`flash-lite` tier):** Tend to take shortcuts with `py_exec` (`77%` vs `100%` accuracy); use `--readonly` mode (`cm_read` only) for small models.
> - **Static `callers:` is a navigation heuristic:** Cannot prove dynamic dispatch (`getattr`, dispatch tables), callbacks passed by reference, or aliased imports — always verify critical refactors with your type-checker and test suite.
> - **Author-run benchmarks:** Verify independently on your own OS, model, or any public repo with the zero-dependency reproducibility kit:
>   ```bash
>   python -u benchmarks/repro_agent_bench.py generate-fixture ./repro_fixture --modules 48
>   python -u benchmarks/repro_agent_bench.py run-local ./repro_fixture --target compute_invoice_total
>   python -u benchmarks/repro_agent_bench.py score-transcripts baseline.jsonl candidate.jsonl
>   ```

---

## Quick Start

**Requirements:** Python `>= 3.8` (no `pip install` needed). Optional: [ripgrep (`rg`)](https://github.com/BurntSushi/ripgrep) for faster search (falls back cleanly to `.gitignore`-aware pure Python).

### Claude Code, Cursor, Codex & Any Stdio MCP Host

Clone the repo and add `server.py` (full 3-tool split-privilege) or `memir/server.py` (standalone 2-tool `ir_read` + `ir_write`, `1,951 B`) to your MCP config:

```bash
git clone https://github.com/memir-dev/CodeModeAgy.git
```

```json
{
  "mcpServers": {
    "code-mode": {
      "command": "python",
      "args": ["-u", "/path/to/CodeModeAgy/server.py", "--workspace-root", "/path/to/your/project"]
    }
  }
}
```

*(Add `"--readonly"` in `args` to physically disable `py_exec`, or `"--sandbox"` to lock `py_exec` with an irreversible CPython `sys.addaudithook` blocking network, subprocesses, `.git`, `.env`/secrets, and paths outside `--workspace-root`. See [PRIVACY.md](PRIVACY.md) & [SECURITY.md](SECURITY.md) for Claude Desktop / Claude Code privacy-hardened profiles.)*

<details>
<summary><b>Optional — Remote MCP Mode (Streamable HTTP + Bearer Auth — for Claude Web / Remote Hosts)</b></summary>

CodeModeAgy includes a zero-dependency **MCP Streamable HTTP (`2025-06-18`)** server (`http_server.py` / `server.py --http`) using Python's stdlib `ThreadingHTTPServer`:

```bash
# Local loopback (defaults to --readonly; auto-generates a 32-byte Bearer token if omitted)
python -u server.py --http --workspace-root /path/to/your/project

# Remote / behind HTTPS reverse proxy (non-loopback REQUIRES --auth-token AND --workspace-root)
python -u server.py --http --sandbox \
  --host 0.0.0.0 --port 8765 \
  --workspace-root /path/to/your/project \
  --auth-token "$CODEMODE_HTTP_TOKEN" \
  --allowed-hosts mcp.example.com \
  --allowed-origins https://claude.ai
```

- **Safe by default:** `--http` defaults to `--readonly` (exposing ONLY `cm_read`), enforces constant-time Bearer token auth (`Authorization: Bearer <token>`), validates `Host` and `Origin` headers against DNS rebinding/CSRF, caps payloads at `512 KB`, and enforces per-IP rate limiting (`120 req/min` default).
- **HTTPS required for remote use:** `http_server.py` listens on plain HTTP; terminate TLS via Caddy, nginx, Cloudflare Tunnel, or Tailscale Serve before connecting from Claude Web or any remote host.

</details>

### Google Antigravity (Full Plugin + `SessionStart` Hook + Sandbox CLI)

**Manual clone & install (recommended for reviewing before running):**
```bash
git clone https://github.com/memir-dev/CodeModeAgy.git
cd CodeModeAgy
python install_antigravity.py --write --auto
python install_antigravity.py --doctor
```

<details>
<summary><b>One-command install scripts (PowerShell / Bash) & Eager/Lazy pinning</b></summary>

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/memir-dev/CodeModeAgy/main/install.ps1 | iex
```

**macOS / Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/memir-dev/CodeModeAgy/main/install.sh | sh
```

**Mode & loading flags (persisted across updates):**
```bash
python install_antigravity.py --write --readonly  # Hard read-only: expose ONLY static cm_read
python install_antigravity.py --write --lazy      # Force Lazy mode (0 B eager budget; immune to eviction)
python install_antigravity.py --write --eager     # Force Eager mode (direct mcp_code-mode_py_exec)
python install_antigravity.py --uninstall         # Clean uninstall (backs up config & plugin first)
```

> **Safe `--auto` mode:** Chooses `eager` on light setups (`< 8` MCP servers) and `lazy` (`call_mcp_tool`) on heavy setups (`>= 8` servers) so Antigravity never evicts tools under `customization_budget` pressure. Restart Antigravity or open a **New Chat** after installing.

</details>

---

## How It Works

```text
  1–2 known small files (<= 800 lines)          ──► Built-in read_file (parallel, 0 ms local allowlist)
  Medium/large repos (>= 15 files) / handoffs   ──► cm_read(op="map") (static read-only MemIR ASCII call-tree)
  >= 2 searches / outlines / slices / diffs     ──► cm_read(op="search"|"outline"|"slices"|"diff") (zero exec)
  >= 2 edits + verify / .venv checks / RAM work ──► py_exec (27 helpers, persistent RAM, auto .venv)
  Swarm parallel workers (share / branch)       ──► py_exec(session="<worker>", cwd="<worktree>") or auto wt_*
  Subagents / Terminal Sandbox (no MCP)         ──► python ~/.gemini/config/plugins/code-mode/cm_helpers.py <cmd>
```

| Component | Path | Role |
|---|---|---|
| **MCP Stdio Server** | [server.py](server.py) | Thread-safe JSON-RPC 2.0 (`cm_read` with session dedup + 2nd-hit auto-heal & `py_exec`/`py_reset`; `--split` / `--readonly` / `--minimal`), 16-session LRU pool |
| **MemIR v2.0 Engine** | [memir/](memir/) · [memir/server.py](memir/server.py) | Pure-ASCII RepoMap (deep Luau/Go/Rust/TS/Python), alias-aware call-graph & 2-hop `impact:`, 3k–5kL large-file section map, optional `.memir/index.json` & `.memir/` cache/memory/checkpoint, `pack_handoff` v2 (`@dirty` + `@ckpt`), standalone MCP & CLI *(experimental translators live in [memir/translators/](memir/translators/) and load only on demand)* |
| **Persistent Worker** | [worker.py](worker.py) | Per-session Python REPL, shared `8,800 B` inline budget (`_last_out`/`_last_err`), live hot-reload for local `.py` + `cm_helpers.py`, timeout stack capture |
| **27 Helpers + CLI** | [cm_helpers.py](cm_helpers.py) | All 27 preloaded helpers (incl. `drop_vars`, `find_symbol_impact`, duplicate-path auto-merge `apply_edits`, auto-discovered `rg` & single-walk batch search, auto `.memir/checkpoint.ir`) + self-contained CLI (`map`, `outline`, `search`, `slices`, `edits`, `checks`, `diff`) |
| **Hooks & Rules** | [session_start.py](session_start.py) · [context_guard.py](context_guard.py) · [plugin/rules/AGENTS.md](plugin/rules/AGENTS.md) | Non-blocking `<= 1.5 KB` `SessionStart` snapshot + 0-token Context/Cache Guard (`PreInvocation`/`PreToolUse`, 1-shot post-`/compact` restore, `swarm` batch gate) + compact (`~5.8 KB`) hybrid routing rules |

---

## The 3 MCP Tools & 27 Preloaded Helpers

| Task | Preferred Tool | Highlights |
|---|---|---|
| **Project call-tree, `callers:<sym>`, `impact:<sym>`, `handoff:<task>`, `stale`/`lint`/`memory`** | **`cm_read(op="map")`** (`1,236 B`, read-only) | Pure-ASCII MemIR v2 map (`<= 8.8 KB`), 2-hop blast radius (`impact:`), large-file section map (`>= 800L`), session dedup + 2nd-hit auto-heal, `0` disk writes, `0` exec |
| **`>= 2` searches, outlines, `file:fn` / line slices, or fair-quota `git diff`** | **`cm_read`** (`readOnlyHint: true`) | Water-filling slice budgets + opt-in `max_chars=24000` for 3k–5kL files, `ranges`/`slices` alias, O(1) `file.ext:fn` slicing, 100% file visibility on 140+ file diffs |
| **`>= 2` hunks/files in 1 turn, or edit + inline `verify`** | **`py_exec`**: `apply_edits`, `undo_edits` (`1,140 B`) | Auto-merges duplicate `path` entries, forgiving `old`/`new` aliases, atomic RAM pre-check or `best_effort=True`, CRLF/BOM-safe, indent auto-recovery |
| **`>= 2` parallel build/lint/test commands or `.venv` scripts** | **`py_exec`**: `run_checks`, `use_venv`, `venv_exec` | Concurrent pool, auto-activates nearest `.venv`, kills full process trees on timeout |
| **Selective RAM cleanup or clean reset in 1 turn** | **`drop_vars(...)`** / **`py_exec(..., reset=True)`** / `py_reset` (`490 B`) | Drop heavy buffers (`ndarray`/`PIL`) with `drop_vars('img')` or `drop_vars(keep=['edits'])` without losing active work |

### Built-in MemIR v2.0 (Tokenizer-Native Project IR)

```text
@proj myapp | stack:py,sqlite | profile:web
F src/auth.py (4 sym, 118L) | token verify & session guard
  fn auth:verify_token(tok, secret) L14-48 < api:handle_login > crypto:hmac_check | verify signed jwt
  route POST /v1/login L52-84 > auth:verify_token, db:load_user | issue session token
T users(id int pk, email text unique, role text)
!RULE never log raw bearer tokens
!NEXT add rate limit to POST /v1/login
```

- **3 Dynamic Zero-Spill LOD Levels (`<= 8,800 B`):** LOD 0 (overview + hot nodes ranked by `in_degree*2 + out_degree`), LOD 1 (scoped/1-hop neighborhood), LOD 2 (`~ / + / -` delta since `.memir/snapshot.json`).
- **Tier-2 `.memir/` Cache & Session Memory:** `.memir/cache.json` keys telegraphic summaries by `body_sha1` (auto-tagging `[stale]` on edits); `.memir/memory.ir` persists `!RULE`/`!DECISION`/`!DONE`/`!BUG`/`!NEXT`; `pack_handoff(task)` bundles relevant symbols + rules + inline short bodies for subagents or post-`/compact` recovery.

<details>
<summary><b>Experimental — MemIR selective translators (<code>compile</code>)</b></summary>

`TranslatorAdapter` compiles `T` / `route` specs into scaffolds (`data_api`: SQL, Python dataclasses, TypeScript interfaces, router & test stubs; `scene_ci`: CI workflow / 3D manifest demo). It defaults to `dry_run=True` and writes only inside `@memir:begin .. @memir:end` markers, so hand-written code is never overwritten.

This is **experimental**: it is not preloaded into `py_exec`, not mentioned in the agent routing rules, and only imported when you call `compile`. The API may change or be removed.

```bash
python -m memir --cwd /repo compile --adapter data_api --target gen --dry-run
```

</details>

<details>
<summary><b>Example <code>cm_read</code>, <code>py_exec</code> & standalone <code>memir</code> calls</b></summary>

```python
# Static read-only MemIR via cm_read
cm_read(op="map", cwd="/repo")                                 # LOD 0 project map
cm_read(op="map", cwd="/repo", pattern="callers:verify_token") # static call-site lookup
cm_read(op="map", cwd="/repo", pattern="handoff:fix jwt bug")  # subagent handoff bundle
cm_read(op="slices", cwd="/repo", ranges=["src/auth.py:verify_token", "api:handle_login"])

# Batched atomic edit + inline .venv verification via py_exec
print(apply_edits([
    {"path": "src/a.py", "old": "TIMEOUT = 30", "new": "TIMEOUT = 60"},
    {"path": "src/b.py", "hunks": [("old_fn()", "new_fn()")], "start_line": 10, "end_line": 35},
], verify="pytest -q"))
```

```bash
# Standalone MemIR CLI or MCP server (ir_read 1,010B + ir_write 949B)
python -m memir --cwd /repo map
python -u /path/to/CodeModeAgy/memir/server.py --workspace-root /repo
```

</details>

---

## Swarm & Terminal Sandbox CLI

1. **16-Session Concurrent Pool + Auto-Isolation (`server.py`):** Up to 16 parallel `/swarm` workers run on isolated Python processes with LRU eviction; colliding `default` calls from different git worktrees automatically route to `wt_<name>`.
2. **Self-Contained Plugin Sandbox CLI (`~/.gemini/config/plugins/code-mode/cm_helpers.py`):** `--write` bundles `cm_helpers.py`, `session_start.py`, and `memir/` so sandboxed terminals and subagents run all tools even when MCP is off:

```bash
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo map --callers verify_token
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo search "files:TODO" "glob:*.py"
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo slices src/app.py:1-40,120-150
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo checks "pytest -q" "ruff check ."
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo diff HEAD --stat-only
```

---

## Security & Safety Boundaries

> **Privacy & Security Docs:** Read the full **[Privacy Policy (PRIVACY.md)](PRIVACY.md)** (data handling, tool-annotation alignment, zero telemetry, local retention & deletion) and **[Security Policy (SECURITY.md)](SECURITY.md)** (trust boundaries, `--sandbox` & hardened Claude configs, vulnerability reporting).

- **3 execution tiers (`--readonly` / `--sandbox` / `--split`):**
  - **`--readonly`:** Physically removes `py_exec`, `py_reset`, and `ir_write` from `tools/list` and rejects calls to them (zero `exec()`, zero disk writes).
  - **`--sandbox` / `--guard` (`CODEMODE_SANDBOX=1`, `CODEMODE_MODE=guard`) — a guardrail, not a sandbox:** Installs an irreversible CPython `sys.addaudithook` closure in `worker.py` before any user code runs — blocking outbound/inbound sockets & DNS, subprocess/shell spawning, native FFI (`ctypes`/`cffi`), Windows Registry, env tampering (`CODEMODE_*`/`PATH`), and file reads/writes/chdir outside `--workspace-root` or touching `.git`/secret files (`openWorldHint: false`). *Honesty note:* this is in-process CPython defense-in-depth, **not** an OS kernel sandbox; for hostile untrusted code, use `--readonly` or a Docker container/VM.
  - **`--split` (default on stdio):** Static zero-exec `cm_read` + host-privilege `py_exec` (same trust tier as a local shell).
- **Default secret & credential-file privacy guard:** `cm_read`, `ir_read`, `ir_write`, `apply_edits`, `find_files`, `fuzzy_files`, `grep`, `outline`, `read_slices`, `read_json`, `tree`, `git_diff_summary`, and `git()` automatically block or redact sensitive secret files by default — `.env` / `.env.*` *(preserving non-secret templates like `.env.example`, `.env.sample`, `.env.template`)*, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.kdbx`, `id_rsa`, `id_ed25519`, `.npmrc`, `.pypirc`, `.netrc`, `.git-credentials`, `credentials.json`, `service-account*.json`, `client_secret*.json`, `secrets.{json,yaml,yml,toml,ini}`, and `.ssh`/`.aws`/`.gnupg`/`.kube` directories (resolved across symlinks & Windows junctions, including parent-directory junctions). Set `CODEMODE_ALLOW_SECRETS=1` only if you intentionally opt in locally (blocked inside `--sandbox`).
- **Workspace boundary, repo-aware RAM isolation & `.git` guards:** Both `server.py` and `memir/server.py` support `--workspace-root <dir>` (`CODEMODE_WORKSPACE_ROOT` / `MEMIR_WORKSPACE_ROOT`). Switching between distinct Git repositories on the `default` session automatically isolates RAM into `repo_<name>_<hash>` so stale variables never leak across repos (`CODEMODE_AUTO_REPO_ISOLATE=1` default). All path guards resolve symlinks and Windows directory junctions (incl. dangling junctions), block `.git`/`.GIT`/`.git.`, NUL bytes, and Windows ADS (`file:stream`).
- **Injection-hardened experimental translators, read-only `git` & Streamable HTTP defenses:** Translators default to `dry_run=True` and block `@memir:begin/end` marker injection. `git()` enforces a strict read-only allowlist, blocks raw blob dumps (`git show <blob_sha>`, `git cat-file -p`), `--ext-diff`/`--no-prefix`, and redacts secret diff blocks. Remote `--http` defaults to `--readonly`, requires Bearer auth + `--workspace-root` on non-loopback hosts, and enforces `Host`/`Origin` DNS-rebinding checks and per-IP rate limiting.
- **100% local & zero dependencies:** Zero `pip` packages, zero telemetry, zero remote cloud backend, zero client binary patching.

### Known Limitations & Tradeoffs

- **No OS kernel sandbox in default `--split` mode:** `--sandbox` blocks Python-level network, subprocess, and outside/secret file access via `sys.addaudithook`, but true kernel isolation against adversarial code still requires `--readonly` or an OS container/VM.
- **No native per-hunk IDE accept/reject cards for `py_exec`:** `apply_edits()` batches multi-file edits into 1 round-trip (with in-RAM `undo_edits()`), trading individual IDE hunk-approval buttons for lower turn count; use `--readonly` if your policy requires native per-hunk UI approval.
- **Tiny repos (`<= 8` files) & small models (`flash-lite`):** Native parallel `read_file` beats running RepoMap on tiny repos; small models (`flash-lite` tier) lose accuracy when writing `py_exec` scripts (`77%` vs `100%`) and should use `--readonly`.
- **Static heuristic call-graph (`callers:`):** Cannot prove dynamic dispatch (`getattr`, callbacks, runtime reflection) or replace a full LSP/type-checker; outside Python (`ast`), other languages use lightweight lexical scanners.
- **Local runtime constraints:** Requires Python `>= 3.8` (optional `rg` accelerates search on multi-thousand-file repos); `16`-worker pool evicts idle sessions via LRU; `--http` terminates plain HTTP and requires an HTTPS reverse proxy before exposing beyond `127.0.0.1`.

<details>
<summary><b>Environment variables</b></summary>

| Environment Variable | Values / Default | Purpose |
|---|---|---|
| `CODEMODE_MODE` | `split` (stdio) \| `readonly` (http default) \| `minimal` \| `sandbox` / `guard` | Selects server toolset: 3-tool split-privilege, hard read-only (`cm_read` only), 2-tool minimal, or split + `--sandbox` guardrail |
| `CODEMODE_SANDBOX` | `0` (default) \| `1` | Enables `--sandbox` irreversible `sys.addaudithook` lockdown inside `py_exec` workers |
| `CODEMODE_WORKSPACE_ROOT` | *(unset)* \| `<dir>` | Hard workspace-root lock for `server.py` (`--workspace-root`); disables global cwd inference & outside writes |
| `CODEMODE_AUTO_REPO_ISOLATE` | `1` (default) \| `0` | Automatically isolates default-session RAM when switching between distinct Git repositories |
| `CODEMODE_ALLOW_SECRETS` | `0` (default) \| `1` | Opt-in override to inspect/edit `.env` & secret files (blocked by default; ignored in `--sandbox`) |
| `CODEMODE_HTTP_TOKEN` | *(auto on loopback)* \| `<secret>` | Bearer token for `server.py --http` (`--auth-token`; mandatory on non-loopback hosts) |
| `CODEMODE_ALLOWED_HOSTS` / `_ORIGINS` | *(loopback default)* \| CSV | Allowed `Host` / `Origin` values for DNS-rebinding & CORS validation in `--http` mode |
| `CODEMODE_HTTP_RPM` | `120` (default) | Per-IP requests-per-minute rate limit in `--http` mode |
| `CODEMODE_TOOL_LOADING` | `auto` (default) \| `eager` \| `lazy` | Overrides Antigravity tool loading mode during `install_antigravity.py --write` |
| `CODE_MODE_ALLOW_OUTSIDE_CWD` | `0` (default) \| `1` | Allows `apply_edits` outside `cwd` (blocked by default; disabled under `CODEMODE_WORKSPACE_ROOT` / `--sandbox`) |
| `MEMIR_WORKSPACE_ROOT` | *(unset)* \| `<dir>` | Hard workspace-root lock for standalone `memir/server.py` (`--workspace-root`) |
| `PYTHONUTF8` | `1` (auto-set in workers) | Ensures consistent UTF-8 I/O on Windows consoles & pipes |

</details>

---

## FAQ

<details>
<summary><b>How does <code>cm_read + py_exec</code> compare to pure static multi-tool MCP servers?</b></summary>

- **Read-only (`cm_read`)** uses a static, zero-exec flat JSON schema (`readOnlyHint: true`) so hosts can auto-allow exploration while prompting on `py_exec`, and `--readonly` removes code execution completely at the MCP layer.
- **Write/compute (`py_exec`)** packs 27 composable helpers in `2,779 B` total (~1.9× smaller than 5-tool servers), avoids nested-JSON argument corruption in Lazy mode, and combines search + edits + `.venv` verification in 1 round-trip. If your policy requires native per-hunk UI accept/reject cards or separate host approval between file edits and shell commands, run with `--readonly`.

</details>

<details>
<summary><b>Does <code>CodeModeAgy</code> replace built-in <code>read_file</code> or <code>edit_file</code>?</b></summary>

No — it complements them. Built-in `read_file` hits local 0 ms allowlists, so `AGENTS.md` keeps `1–2` small file reads (`<= 800` lines) and image inspections on native `read_file`, while routing RepoMap exploration (`>= 15` files), batched searches, multi-file edits + `verify`, and concurrent `.venv` checks to `cm_read` / `py_exec`.

</details>

<details>
<summary><b>Why did Antigravity report <code>tool py_exec is not enabled for server code-mode</code>?</b></summary>

When many MCP servers/skills exceed Antigravity's `customization_budget`, it evicts eager tools instead of demoting them to lazy. Fix permanently with `python install_antigravity.py --write --auto` (or `--lazy`) and open a **New Chat**.

</details>

---

## Development & CI

```bash
python -u test_client.py            # 42-group MCP JSON-RPC, Swarm, --sandbox, repo-isolation, .venv & CLI suite
python -u tests/test_memir.py       # 11-group MemIR call-graph, cache, handoff, experimental translator & privacy suite
python -u tests/test_memir_v2.py    # 9-group MemIR v2.0 (Luau/Go/Rust/TS, impact, 4kL map, disk index) & ergonomics suite
python -u tests/test_http_mcp.py    # Remote Streamable HTTP, Bearer auth, DNS-rebinding & HTTP sandbox suite
python -u tests/test_sandbox_posix.py  # POSIX-only: --sandbox symlink + '..' traversal regression (skipped on Windows)
python -u tests/test_modes.py       # Server mode / --sandbox / --guard flag parsing
python -u install_antigravity.py --doctor
```

GitHub Actions CI validates every push across a **5-job matrix** (`ubuntu-latest` & `windows-latest` × Python `3.10` & `3.12`, plus `macos-latest` × Python `3.12`).

## License

MIT License — see [LICENSE](LICENSE).
