<div align="center">

# MemIR-MCP

Local MCP server combining a **native Rust (`Tree-sitter`)** read-only ASCII RepoMap (`cm_read`) with a persistent zero-dep Python REPL (`py_exec`).

[![CI](https://github.com/memir-dev/MemIR-MCP/actions/workflows/ci.yml/badge.svg)](https://github.com/memir-dev/MemIR-MCP/actions/workflows/ci.yml)
[![Rust Engine](https://img.shields.io/badge/engine-Rust%20%2B%20Tree--sitter-DEA584?logo=rust&logoColor=white)](#native-rust-engine-and-verification)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)](#install)
[![Version 1.5.1](https://img.shields.io/badge/version-1.5.1-2ea44f)](CHANGELOG.md)
[![Zero Python Deps](https://img.shields.io/badge/python%20deps-zero-38BDF8)](#security-and-limits)
[![Privacy](https://img.shields.io/badge/privacy-100%25%20local%20%C2%B7%200%20telemetry-2ea44f)](PRIVACY.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

English | [Tiếng Việt](README.vi.md) | [Install](#install) | [Benchmarks](BENCHMARKS.md) | [Tools](#tools-and-helpers) | [Privacy](PRIVACY.md) | [Security](SECURITY.md) | [FAQ](#faq)

</div>

<p align="center">
  <img src="docs/demo.svg" width="960" alt="How MemIR-MCP compresses a 306-file repo into an 8.6 KB ASCII call graph, traces callers, and runs an atomic edit plus pytest in two tool calls" />
</p>

`MemIR-MCP` (formerly `CodeModeAgy`) is a local [MCP](https://modelcontextprotocol.io/) server combining a **native Rust `cm_read` engine** (`rust_memir/`, Tree-sitter AST + parallel `rayon` search + bincode disk cache, with automatic fallback to zero-dependency Python `server.py` `>= 3.8`, zero `pip` packages, zero telemetry). It gives coding agents two things in 3 flat-schema tools (`2,866 B` / `749` `o200k_base` resident tokens):

1. `cm_read` (`readOnlyHint: true`, zero `exec`, zero disk writes): compresses a repo into a pure-ASCII call graph (MemIR v2), runs Tree-sitter AST extraction (Python, JS/TS/TSX, Rust) plus a full-file Luau/Lua token-stream scanner, traces 1-hop callers, 2-hop blast radius (`impact:`), cross-layer flows (`trace:`), architecture God Nodes/cycles (`arch`), `explain:`, `importers:`, and `tests:`, batches multi-pattern searches and slices with **type-coupled per-slice canonical SHA-1 dedup (`IntactSliceReceipt`)**, and summarizes large `git diff` trees under a hard `9,000 B` inline cap (`0` host `output.txt` spills).
2. `py_exec` + `py_reset`: a lazy persistent local Python REPL (`worker.py`) preloaded with 27 helpers for atomic multi-file edits (`apply_edits`, `undo_edits`), parallel `.venv`-aware checks (`run_checks`), and RAM-cached inspection. Pass `--readonly` to remove `py_exec` and `py_reset` from `tools/list` completely (`348` resident tokens).

Works over stdio with Claude Code, Cursor, Codex, Google Antigravity, Gemini CLI, Windsurf, OpenCode, VS Code, Claude Desktop, and Roo Code, plus an optional self-hosted Streamable HTTP mode (`--http`).

---

## Native Rust Engine and Verification

Since `v1.5.x`, `install_antigravity.py --write` and `install_agents.py --write` automatically build and install a lock-safe copy of `memir-rust` (`PLUGIN_DIR/memir-rust` or `~/.memir-mcp/bin/memir-rust`) with hot-swap rename-on-lock support on Windows, falling back seamlessly to stdlib Python `server.py` when `cargo` is unavailable.

| Dimension | Python fallback (`server.py`) | **Native Rust (`memir-rust` v1.5.1)** | Improvement |
|---|---|---|---|
| 11-step real-repo A/B suite (end-to-end / non-git engine) | `7.86 s` / `1.42 s` | **`2.31 s` / `0.13 s`** | **`3.4×`** / **`10.8×` faster** |
| Warm `op="map"` / `impact:` / `slices` | `59.2 ms` / `14.3 ms` / `8.2 ms` | **`0.2 ms` / `1.1 ms` / `0.8 ms`** | **`296×` / `13×` / `10×` faster** |
| Peak RSS on dirty multi-language monorepo | `480.3 MB` | **`35.7 MB`** | **`-92.6%` RAM** |
| Language extraction | Python `ast` + regex scanners | **Tree-sitter AST (Py/JS/TS/TSX/Rust) + Luau token-stream** | Full control-flow, nested closures, Rust `use` cycles |
| Release gate (`python scripts/verify_release.py`) | — | **Single `<60s` gate** | `VERSION` sync + 18 Rust unit/property tests + 109 Python tests (`MEMIR_REQUIRE_RUST=1`) + Python `ast` differential oracle + isolated read-only `--doctor` |

---

## Why I built this

Agent sessions usually slow down on three mechanical problems: heavy MCP `tools/list` schemas eating thousands of context tokens before the first prompt, blind grep loops across noisy repositories, and serial tool calls that dump huge logs into chat history.

`MemIR-MCP` splits exploration from execution. The agent reads structure cheaply through `cm_read` (with session-level SHA-1 dedup so repeated reads return a ~150 B stub instead of re-printing 6 KB, and an optional native Rust `rust_memir` binary for sub-millisecond warm maps and 1-pass multi-pattern search) and batches multi-file patches plus tests in a single `py_exec` call. Optional lifecycle hooks (`v1.5.0+`) also protect your prompt-cache budget: a model-aware **Cold-Cache Guard** defaults to non-blocking 0-token soft warnings + auto-saved `session_handoff.ir` on Gemini (opt-in `--hard-cold-breaker`) and deterministic `1h` hard-pause on Claude (with `300s` re-submit or `!` bypass; slash commands like `/compact` and `/clear` are never blocked), 2-phase **Subagent Isolation** keeps `SessionStart` snapshots at `0 B` on subagents, a detached desktop toast warns before TTL so you can Warm `/compact` (`<= 5.5 KB` in-place auto-restore), 0-token warning cards flag model switches and config writes, a `>= 120K` **GUI/Browser Isolation Gate** warns before multi-step browser bursts on heavy history, and a secret-scrubbed **`session_handoff.ir`** (`<= 4,200 B`, `$0.00` LLM tokens) lets you open a **New Chat** and type `.` (`~$0.02`) instead of paying for a cold `/compact`.

---

## Benchmarks

### Resident `tools/list` token cost (`mcp-token-benchmark`)

Measured over live JSON-RPC `2025-06-18` with [`q33123302/mcp-token-benchmark`](https://github.com/q33123302/mcp-token-benchmark) (`probe-standalone.mjs`) and exact `o200k_base` token counts, compared against published entries from the same benchmark:

| Server / Mode | Tools | `tools/list` bytes | Resident tokens (`o200k_base`) | % of 200K |
|---|---:|---:|---:|---:|
| **`MemIR-MCP` (`--readonly`)** | `1` (`cm_read`) | `1,238 B` | **`348`** | `0.17%` |
| **`MemIR-MCP` (`--minimal`)** | `2` (`py_exec`, `py_reset`) | `1,629 B` | **`403`** | `0.20%` |
| **MemIR standalone (`memir/server.py`)** | `2` (`ir_read`, `ir_write`) | `2,035 B` | **`514`** | `0.26%` |
| **`MemIR-MCP` (`--split`, default)** | `3` (`cm_read`, `py_exec`, `py_reset`) | `2,866 B` | **`749`** | `0.37%` |
| `upstash/context7` *(reference)* | `2` | `5,599 B` | `1,227` | `0.61%` |
| `modelcontextprotocol/server-git` *(reference)* | `14` | `9,568 B` | `2,217` | `1.1%` |
| `modelcontextprotocol/server-memory` *(reference)* | `9` | `11,065 B` | `2,448` | `1.2%` |
| `DeusData/codebase-memory-mcp` *(reference)* | `17` | `21,684 B` | `5,031` | `2.5%` |
| `getsentry/sentry-mcp` *(reference)* | `79` | `288,628 B` | `70,251` | `35.1%` |

### Agent A/B runs and repo compression

Parsed directly from agent `transcript_full.jsonl` logs (100% test pass on both arms) and `benchmarks/bench_memir.py`. Full tables, per-stage splits, and tokenizer probes are in [BENCHMARKS.md](BENCHMARKS.md).

| Scenario | Baseline (built-in tools) | **MemIR-MCP** | Difference |
|---|---:|---:|---:|
| 2 full-lifecycle projects (~3.6k LOC, Python + Node.js, 26/26 tests) | 50 work calls, 29 turns, 1.87M tok | **16 calls, 20 turns, 1.26M tok** | `-68.0%` calls, `-31.0%` turns, `-37.1%` cache, `-15.8%` time |
| 306-file (`10.77 MB`) monorepo cold audit (100% accuracy) | 9 calls, 7 turns, 74.2k billable eq | **2 calls, 4 turns, 42.9k billable eq** | `-77.8%` calls, `-42.1%` quota, `1,283.7×` compression |
| Third-party OSS Python repo (`nasde-toolkit`, 94 files, 1,000 syms) | `660.9 KB` raw | **`8,522 B` LOD 0 (`3.5 ms` warm)** | `79.4×` compression, `0` spills |
| 4-query search + 147-file `git diff` on 455-file monorepo | `5.52 s` search, truncated diff | **`117.4 ms` search, `144/144` diff** | `47×` faster search, `<= 8.8 KB` cap |

### Where it does not help

- **Tiny repos (`<= 8` files):** reading a few small files directly with parallel built-in `read_file` is faster than building a RepoMap first. The bundled rules route `cm_read(op="map")` to repos with 15 or more files.
- **Small models (`flash-lite` tier):** lightweight models cut corners when asked to write Python inside `py_exec` (`77%` vs `100%` accuracy in our 12-run test). Use `--readonly` for small models.
- **Dynamic dispatch:** static `callers:` and `impact:` are navigation heuristics. They cannot prove `getattr`, runtime reflection, callbacks passed by reference, or aliased imports. Run your type-checker and tests before shipping refactors.
- **Author-run agent benchmarks:** the A/B numbers above were run on Windows 11 with Gemini models. Verify latency, compression, and transcript deltas on your own setup with the included zero-dependency kit (plus `mcp-token-benchmark`, `nasde-toolkit`, and `deep-swe` recipes in [BENCHMARKS.md](BENCHMARKS.md)):
  ```bash
  python -u benchmarks/repro_agent_bench.py generate-fixture ./repro_fixture --modules 48
  python -u benchmarks/repro_agent_bench.py run-local ./repro_fixture --target compute_invoice_total
  python -u benchmarks/repro_agent_bench.py score-transcripts baseline.jsonl candidate.jsonl
  ```

---

## Install

Requires Python `>= 3.8` (no packages to install). Installing [ripgrep (`rg`)](https://github.com/BurntSushi/ripgrep) speeds up search on large repos, though pure Python with `.gitignore` filtering is built in.

### Multi-agent installer (10 hosts)

`install_agents.py` previews changes by default (`--dry-run`). Pass `--write` to apply. It backs up touched files to `~/.memir-mcp/backups/`, writes host-native routing rules, wires Claude Code's `SessionStart` + `UserPromptSubmit` + `Stop` hooks (auto-resume `session_handoff.ir`, post-`/compact` restore, and `$0.00` Cold-Cache Circuit Breaker), and migrates old `CODEMODEAGY` rule markers automatically.

```bash
git clone https://github.com/memir-dev/MemIR-MCP.git
cd MemIR-MCP

python install_agents.py --detect                                                # Scan installed hosts (read-only)
python install_agents.py --agent claude-code --write                             # MCP + CLAUDE.md + SessionStart hook
python install_agents.py --agent cursor --scope project --write --workspace-root .
python install_agents.py --agent codex --write --readonly                        # Windows-safe TOML + read-only rules
python install_agents.py --agent claude-desktop --write --sandbox --workspace-root /path/to/repo
python install_agents.py --agent claude-code,cursor --doctor                     # Check config health
python install_agents.py --agent claude-code --uninstall                         # Remove cleanly (keeps your own rules)
```

Supported `--agent` targets: `antigravity`, `claude-code`, `cursor`, `codex`, `gemini-cli`, `windsurf`, `opencode`, `vscode`, `claude-desktop`, `roo-code`. Pass `--no-hooks` to skip Claude Code hooks, `--cache-ttl <sec>` / `--no-cold-breaker` / `--no-toast` to tune cache guards, or `--python python3` for portable project configs.

<details>
<summary>Manual JSON config (any stdio MCP host)</summary>

```json
{
  "mcpServers": {
    "code-mode": {
      "command": "python",
      "args": ["-u", "/path/to/MemIR-MCP/server.py", "--workspace-root", "/path/to/your/project"]
    }
  }
}
```

Add `"--readonly"` to disable `py_exec` completely, or `"--sandbox"` to add the in-process CPython audit-hook guardrail. See [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md) for locked-down profiles.

</details>

<details>
<summary>Optional: Remote Streamable HTTP mode (<code>--http</code>)</summary>

`http_server.py` (`server.py --http`) implements MCP Streamable HTTP (`2025-06-18`) on Python's `ThreadingHTTPServer`:

```bash
# Local loopback (defaults to --readonly; generates a 32-byte Bearer token if omitted)
python -u server.py --http --workspace-root /path/to/your/project

# Remote behind an HTTPS reverse proxy (non-loopback requires --auth-token AND --workspace-root)
python -u server.py --http --sandbox \
  --host 0.0.0.0 --port 8765 \
  --workspace-root /path/to/your/project \
  --auth-token "$CODEMODE_HTTP_TOKEN" \
  --allowed-hosts mcp.example.com \
  --allowed-origins https://claude.ai
```

`--http` defaults to `--readonly`, requires Bearer auth, checks `Host`/`Origin` headers against DNS rebinding and CSRF, caps request bodies at `512 KB`, and rate-limits by IP (`120 req/min`). Terminate TLS with Caddy, nginx, Cloudflare Tunnel, or Tailscale Serve before exposing it past `127.0.0.1`.

</details>

### Google Antigravity

Clone and install manually if you want to inspect the files first:

```bash
git clone https://github.com/memir-dev/MemIR-MCP.git
cd MemIR-MCP
python install_antigravity.py --write --auto
python install_antigravity.py --doctor
```

<details>
<summary>One-line install scripts and Eager/Lazy flags</summary>

Windows (PowerShell):
```powershell
irm https://raw.githubusercontent.com/memir-dev/MemIR-MCP/main/install.ps1 | iex
```

macOS / Linux:
```bash
curl -fsSL https://raw.githubusercontent.com/memir-dev/MemIR-MCP/main/install.sh | sh
```

Persisted mode flags:
```bash
python install_antigravity.py --write --readonly               # cm_read only (0 repo writes)
python install_antigravity.py --write --lazy                   # 0 B eager budget; immune to eviction
python install_antigravity.py --write --eager                  # Direct mcp_code-mode_py_exec calls
python install_antigravity.py --write --cache-ttl 3600         # Tune cache TTL (or --no-cold-breaker / --no-toast)
python install_antigravity.py --uninstall                      # Backs up config & plugin before removal
```

`--auto` picks `eager` when you have fewer than 8 MCP servers configured and `lazy` (`call_mcp_tool`) at 8 or more, avoiding `customization_budget` eviction. Open a new chat or restart Antigravity after installing.

</details>

### Skills & Native Plugin Marketplaces

The 4 bundled skills (`codemode-audit`, `codemode-handoff`, `codemode-prompt`, `codemode-setup`) follow the open [`agentskills.io`](https://agentskills.io/) layout and ship with native plugin/marketplace manifests for Antigravity, Claude Code, Cursor, Codex, Vercel `skills`, and Context7:

```bash
# Vercel skills CLI (install one skill or list all 4)
npx skills add memir-dev/MemIR-MCP --list
npx skills add memir-dev/MemIR-MCP --skill codemode-audit

# Context7 skills CLI
npx ctx7 skills install /memir-dev/MemIR-MCP codemode-audit

# Antigravity CLI (installs the 4 skills; run install_antigravity.py --write --auto for MCP + hooks)
agy plugin install https://github.com/memir-dev/MemIR-MCP
```

<details>
<summary>Claude Code, Cursor, and Codex native plugin commands</summary>

- **Claude Code:** `/plugin marketplace add memir-dev/MemIR-MCP` then `/plugin install memir-mcp@memir-mcp`
- **Cursor:** `/add-plugin memir-dev/MemIR-MCP`
- **OpenAI Codex:** `codex plugin marketplace add memir-dev/MemIR-MCP` then `codex plugin add memir-mcp@memir-mcp`

These native plugin commands install the 4 bundled skills without duplicating files (`plugin/skills/` is the single source of truth). Run `install_agents.py` (or `install_antigravity.py`) above when you also want to wire the local Python MCP server (`server.py`) and lifecycle hooks.

</details>

---

## Core, optional, and experimental

If you only need the core server, run `server.py` (or `server.py --readonly`) and ignore the optional hooks and experimental adapters.

| Tier | Components | Default | Status |
|---|---|---|---|
| Core | Native Rust `memir-rust` + Python fallback `cm_read` (`map`, `arch`, `callers:`, `impact:`, `explain:`, `trace:`, `importers:`, `tests:`, `handoff:`, single-file monolith promotion, batched search/outline/slices/diff, per-slice `IntactSliceReceipt` dedup), lazy `py_exec` + `py_reset` with 27 helpers, `GitReadOnlyCmd` + `WorkspaceJail` secret guards, `--readonly`, `--workspace-root` | On (stdio) | Stable (Rust + Python CI on Windows, Ubuntu, macOS) |
| Optional | `--sandbox` / `--guard` (CPython audit-hook guardrail), `--http` Streamable HTTP transport, standalone `memir/server.py` and `python -m memir`, `install_agents.py`, `claude_code_hook.py`, Antigravity `session_start.py` & `context_guard.py` | Opt-in | Stable; see [SECURITY.md](SECURITY.md) |
| Experimental | MemIR selective scaffold translators (`ir_write(op="compile")`, `python -m memir compile`; `data_api`, `scene_ci`) | Off until called | May change or be removed |

---

## How it works

```text
  1–2 known small files (<= 800 lines)          --> Built-in read_file (parallel, local allowlist)
  Medium/large repos (>= 15 files) / handoffs   --> cm_read(op="map") (static MemIR ASCII call graph)
  >= 2 searches / outlines / slices / diffs     --> cm_read(op="search"|"outline"|"slices"|"diff")
  >= 2 edits + verify / .venv checks / RAM work --> py_exec (27 helpers, persistent RAM, auto .venv)
  Parallel swarm workers (share / branch)       --> py_exec(session="<worker>", cwd="<worktree>")
  Subagents / terminal sandbox without MCP      --> python ~/.gemini/config/plugins/code-mode/cm_helpers.py <cmd>
```

| File / Dir | Responsibility |
|---|---|
| [server.py](server.py) | Thread-safe JSON-RPC 2.0 server (`cm_read` dedup + 2nd-hit auto-heal, `py_exec`, `py_reset`), `--split` / `--readonly` / `--minimal`, 16-session LRU pool |
| [memir/](memir/) | Pure-ASCII RepoMap (Python AST + Luau/TS/Rust/Go/C# multi-line scanners), alias-aware call graph, 2-hop `impact:`, large-file section maps (`>= 800L`), RAM call-graph cache, `.memir/` cache/memory/checkpoint, standalone [memir/server.py](memir/server.py) |
| [worker.py](worker.py) | Per-session Python REPL, shared `8,800 B` inline cap (`_last_out`/`_last_err`), live hot-reload for local `.py` modules, timeout stack capture |
| [cm_helpers.py](cm_helpers.py) | 27 preloaded helpers (`apply_edits`, `undo_edits`, `run_checks`, `use_venv`, `venv_exec`, `drop_vars`, `find_symbol_impact`, single-walk batch search, auto `.memir/checkpoint.ir`) and standalone CLI |
| [install_agents.py](install_agents.py) & hooks | 10-host installer, [claude_code_hook.py](claude_code_hook.py) (`startup`/`resume`/`compact`), [session_start.py](session_start.py), [context_guard.py](context_guard.py), and [plugin/rules/AGENTS.md](plugin/rules/AGENTS.md) |

---

## Tools and helpers

| Job | Tool | Key behavior |
|---|---|---|
| Repo map, `callers:<sym>`, `impact:<sym>`, `handoff:<task>`, `stale`/`lint`/`memory` | `cm_read(op="map")` (`1,236 B`) | Pure-ASCII MemIR v2 (`<= 8.8 KB`), 2-hop impact, section maps for 3k–5kL files, session dedup, 0 disk writes, 0 exec |
| Multi-search, outlines, `file:fn` slices, fair-quota `git diff` | `cm_read` (`readOnlyHint: true`) | Water-filling slice budgets (`max_chars=24000` opt-in), `ranges`/`slices` alias, `file.ext:fn` lookup, 100% file visibility on 140+ file diffs |
| Multi-file edits + verification in 1 call | `py_exec`: `apply_edits`, `undo_edits` (`1,138 B`) | Auto-merges duplicate paths, forgiving `old`/`new` aliases, atomic RAM pre-check or `best_effort=True`, CRLF/BOM-safe, indent recovery |
| Parallel build/lint/test commands or `.venv` scripts | `py_exec`: `run_checks`, `use_venv`, `venv_exec` | Concurrent execution, nearest `.venv` auto-activation, full process-tree kill on timeout |
| Selective RAM cleanup or session reset | `drop_vars(...)`, `py_exec(..., reset=True)`, `py_reset` (`488 B`) | Free heavy buffers (`drop_vars('img')` or `drop_vars(keep=['edits'])`) without dropping active state |

### MemIR ASCII format

```text
@proj myapp | stack:py,sqlite | profile:web
F src/auth.py (4 sym, 118L) | token verify & session guard
  fn auth:verify_token(tok, secret) L14-48 < api:handle_login > crypto:hmac_check | verify signed jwt
  route POST /v1/login L52-84 > auth:verify_token, db:load_user | issue session token
T users(id int pk, email text unique, role text)
!RULE never log raw bearer tokens
!NEXT add rate limit to POST /v1/login
```

MemIR adapts to the `8,800 B` cap across three levels of detail: LOD 0 (repo overview ranked by `in_degree*2 + out_degree`), LOD 1 (scoped module or 1-hop/2-hop neighborhood), and LOD 2 (`~ / + / -` delta against `.memir/snapshot.json`). Optional `.memir/cache.json` keys 1-line summaries by `body_sha1` (auto-marking `[stale]` on edits), `.memir/memory.ir` holds `!RULE`/`!DECISION`/`!DONE`/`!BUG`/`!NEXT`, and `pack_handoff(task)` packs relevant symbols, rules, dirty files, and `.memir/checkpoint.ir` for subagents or post-`/compact` resume.

<details>
<summary>Example <code>cm_read</code>, <code>py_exec</code>, and standalone <code>memir</code> calls</summary>

```python
# Read-only MemIR queries via cm_read
cm_read(op="map", cwd="/repo")                                 # LOD 0 project map
cm_read(op="map", cwd="/repo", pattern="impact:verify_token")  # 2-hop callers + related tests
cm_read(op="map", cwd="/repo", pattern="handoff:fix jwt bug")  # Subagent / post-/compact bundle
cm_read(op="slices", cwd="/repo", ranges=["src/auth.py:verify_token", "api:handle_login"])

# Atomic multi-file edit + .venv verification via py_exec
print(apply_edits([
    {"path": "src/a.py", "old": "TIMEOUT = 30", "new": "TIMEOUT = 60"},
    {"path": "src/b.py", "hunks": [("old_fn()", "new_fn()")], "start_line": 10, "end_line": 35},
], verify="pytest -q"))
```

```bash
# Standalone MemIR CLI or MCP server (2 tools, 514 o200k_base tokens)
python -m memir --cwd /repo map
python -u /path/to/MemIR-MCP/memir/server.py --workspace-root /repo
```

</details>

<details>
<summary>Experimental: selective scaffold translators (<code>compile</code>)</summary>

`TranslatorAdapter` compiles `T` and `route` specs into starter scaffolds (`data_api`: SQL, Python dataclasses, TypeScript interfaces, router and test stubs; `scene_ci`: CI workflow / 3D manifest demo). It defaults to `dry_run=True` and writes only between `@memir:begin` and `@memir:end` markers so hand-written code stays intact. It is not preloaded into `py_exec` and is only imported when you call `compile`.

```bash
python -m memir --cwd /repo compile --adapter data_api --target gen --dry-run
```

</details>

---

## Parallel sessions and CLI fallback

Up to 16 parallel workers (e.g. `/swarm` agents) run in isolated Python worker processes with LRU eviction. Calls on the `default` session from different git worktrees automatically route to separate `wt_<name>` sessions so variables never collide across branches.

When MCP is disabled (such as in sandboxed subagent terminals), the bundled `cm_helpers.py` runs the same commands directly:

```bash
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo map --callers verify_token
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo search "files:TODO" "glob:*.py"
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo slices src/app.py:1-40,120-150
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo checks "pytest -q" "ruff check ."
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo diff HEAD --stat-only
```

---

## Security and limits

Full details are in [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md).

**Three execution modes:**
- `--readonly`: removes `py_exec`, `py_reset`, and `ir_write` from `tools/list` and rejects calls to them (zero `exec()`, zero disk writes).
- `--sandbox` / `--guard` (`CODEMODE_SANDBOX=1`): installs an irreversible CPython `sys.addaudithook` closure in `worker.py` before user code runs, blocking sockets/DNS, subprocesses, native FFI (`ctypes`/`cffi`), Windows Registry, protected env changes, and file access outside `--workspace-root` or on `.git`/secret files. This is an in-process CPython guardrail, not an OS kernel sandbox; for untrusted code, use `--readonly` or a container/VM.
- `--split` (default on stdio): static read-only `cm_read` plus host-privilege `py_exec` (same trust boundary as a local shell).

**Built-in file and repo guards:**
- Secret files are blocked or redacted by default across `cm_read`, `ir_read`, `ir_write`, `apply_edits`, `grep`, `read_slices`, `git_diff_summary`, and `git:`: `.env`/`.env.*` (templates like `.env.example` stay readable), `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.kdbx`, `id_rsa`, `id_ed25519`, `.npmrc`, `.pypirc`, `.netrc`, `.git-credentials`, `credentials.json`, `service-account*.json`, `client_secret*.json`, `secrets.{json,yaml,yml,toml,ini}`, and `.ssh`/`.aws`/`.gnupg`/`.kube` (resolved across symlinks and Windows junctions). In `cm_read` (`git:` queries), `GitReadOnlyCmd` enforces a strict `branch` allowlist and blocks destructive/write/config flags (`-D`, `-d`, `--output`, `-o`, `--ext-diff`, `-c`, `--git-dir`) as well as multi-colon index-stage (`:0:.env`) and Git pathspec-magic (`:(top).env`, `:(icase).env`) secret dumps. Set `CODEMODE_ALLOW_SECRETS=1` only if you want local opt-in (ignored in `--sandbox`).
- `--workspace-root <dir>` pins all read/write operations to one directory via lexical `..` and Windows `\\?\` verbatim-prefix normalization (`WorkspaceJail`). Switching git repos on the `default` session isolates RAM into `repo_<name>_<hash>` automatically. Path checks block `.git`/`.GIT`/`.git.`, NUL bytes, and Windows ADS (`file:stream`).

**Known limits:**
- `apply_edits()` batches multi-file changes into one call (with in-RAM `undo_edits()`), so you do not get native per-hunk IDE accept/reject buttons. Use `--readonly` if your workflow requires per-hunk UI approval.
- Native Rust `memir-rust` parses Python, JavaScript, TypeScript/TSX, and Rust via Tree-sitter AST and Luau/Lua via a full-file token-stream scanner; other languages use fast heuristic scanners rather than a full compiler/LSP.
- `--http` speaks plain HTTP and requires an HTTPS reverse proxy outside `127.0.0.1`.

<details>
<summary>Environment variables</summary>

| Variable | Values / Default | Purpose |
|---|---|---|
| `CODEMODE_MODE` | `split` (stdio), `readonly` (http default), `minimal`, `sandbox` / `guard` | Select exposed toolset and guardrail mode |
| `CODEMODE_SANDBOX` | `0` (default) \| `1` | Enable `--sandbox` CPython `sys.addaudithook` in `py_exec` workers |
| `CODEMODE_WORKSPACE_ROOT` | unset \| `<dir>` | Pin `server.py` (`--workspace-root`) and block outside reads/writes |
| `CODEMODE_AUTO_REPO_ISOLATE` | `1` (default) \| `0` | Isolate `default`-session RAM automatically when switching git repos |
| `CODEMODE_ALLOW_SECRETS` | `0` (default) \| `1` | Local opt-in to read/edit `.env` and secret files (disabled in `--sandbox`) |
| `CODEMODE_HTTP_TOKEN` | auto on loopback \| `<secret>` | Bearer token for `server.py --http` (required on non-loopback) |
| `CODEMODE_ALLOWED_HOSTS` / `_ORIGINS` | loopback default \| CSV | Allowed `Host` / `Origin` values in `--http` mode |
| `CODEMODE_HTTP_RPM` | `120` (default) | Per-IP rate limit (requests/min) in `--http` mode |
| `CODEMODE_TOOL_LOADING` | `auto` (default) \| `eager` \| `lazy` | Override Antigravity tool loading mode during install |
| `CODEMODE_CACHE_TTL_SECONDS` | model-aware (default: Claude `3600`, Gemini/unknown `1800`) \| `<sec>` | Explicit idle prompt-cache TTL for Cold-Cache Circuit Breaker & Warm-Compact Toast (overrides model-aware default and disables the Gemini 5m soft warning) |
| `CODEMODE_COLD_BREAKER_TOKENS` | `180000` (default) \| `0` (off) | Context threshold for `$0.00` Cold-Cache Circuit Breaker |
| `CODEMODE_GUI_GATE_TOKENS` | `120000` (default) \| `0` (off) | Context threshold for `PreToolUse` GUI/browser isolation gate |
| `CODEMODE_TTL_TOAST` | `1` (default) \| `0` (off) | Enable/disable detached OS desktop toast ~90s before TTL expiry |
| `CODEMODE_HANDOFF_TTL_HOURS` | `24` (default) \| `<hours>` | Max age for auto-resuming `session_handoff.ir` on `New Chat` |
| `CODEMODE_NO_CLIPBOARD` | `0` (default) \| `1` (off) | Disable copying cold-blocked user prompts to OS clipboard |
| `CODE_MODE_ALLOW_OUTSIDE_CWD` | `0` (default) \| `1` | Allow `apply_edits` outside `cwd` (disabled under `--workspace-root`/`--sandbox`) |
| `MEMIR_WORKSPACE_ROOT` | unset \| `<dir>` | Pin standalone `memir/server.py` to one workspace root |
| `PYTHONUTF8` | `1` (auto-set in workers) | Keep UTF-8 I/O consistent on Windows |

</details>

---

## FAQ

<details>
<summary>How does <code>cm_read + py_exec</code> compare to static multi-tool MCP servers?</summary>

`cm_read` uses a flat, read-only schema (`readOnlyHint: true`, zero `exec`) so hosts can auto-allow exploration while prompting on `py_exec`, and `--readonly` drops execution at the MCP boundary. `py_exec` exposes 27 composable helpers inside `2,866 B` total (`749` `o200k_base` tokens, `6.7×` smaller than 17-tool code-graph servers) and runs search + edit + `.venv` verification in one call. If you require per-hunk IDE accept/reject UI or separate approvals for edits vs shell commands, run `--readonly`.

</details>

<details>
<summary>Does <code>MemIR-MCP</code> replace built-in <code>read_file</code> or <code>edit_file</code>?</summary>

No. Built-in `read_file` runs on a local allowlist with zero MCP overhead, so the bundled routing rules keep 1–2 small file reads (`<= 800` lines) and image reads on built-in tools while routing RepoMaps (`>= 15` files), batched searches, multi-file edits + tests, and `.venv` checks to `cm_read` / `py_exec`.

</details>

<details>
<summary>Why did Antigravity report <code>tool py_exec is not enabled for server code-mode</code>?</summary>

When many installed MCP servers and skills exceed Antigravity's `customization_budget`, it evicts eager tools instead of switching them to lazy loading. Run `python install_antigravity.py --write --auto` (or `--lazy`) and open a new chat.

</details>

---

## Testing

Run the single `<60s` release verification gate (syncs `VERSION`, runs Rust unit & seeded property tests, builds `memir-rust`, runs all discovered Python tests with `MEMIR_REQUIRE_RUST=1` + Python `ast` differential oracle + `test_client.py`, and verifies an isolated temp-`HOME` install + read-only `--doctor`):

```bash
python -u scripts/verify_release.py
```

Or run suites individually:

```bash
cargo test --manifest-path rust_memir/Cargo.toml                    # 18 Rust unit & seeded SplitMix64 property tests
MEMIR_REQUIRE_RUST=1 python -u -m unittest discover -s tests -q     # 109 Python tests (incl. Rust stdio contracts & AST oracle)
python -u test_client.py                                            # 43-group MCP JSON-RPC, Swarm, --sandbox, .venv & CLI suite
```

GitHub Actions CI runs Rust + full Python discovery + `verify_release.py` on a 5-job matrix (`ubuntu-latest` and `windows-latest` with Python `3.10` and `3.12`, plus `macos-latest` with Python `3.12`).

## License

MIT License. See [LICENSE](LICENSE).
