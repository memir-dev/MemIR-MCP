# Changelog

All notable changes to MemIR-MCP (formerly CodeModeAgy) are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

> Note: pre-`1.0.0` internal prototypes were tagged `v3.x` in early commit messages. Public versioning restarted at `1.0.0`.

## [1.5.1] - 2027-01-02

Reliability, security, and verification architecture hardening across the native Rust engine, shared Python control plane, multi-agent installers, and CI.

### Security & Type-Coupled Invariants (`rust_memir/src/{ops,mcp,main}.rs`)
- **`GitReadOnlyCmd` Hardening:** Replaced naive `split_whitespace()` in `run_git_readonly` with quote-aware tokenization, a strict allowlist for `git branch` (blocking `-D`, `-d`, `-m`, `-M`, `-f`, branch creation), global blocking of `--output`/`-o`/`--ext-diff`/`--no-index`/`-c`/`--git-dir`/`--work-tree`, multi-colon index-stage (`:0:.env`, `:1:id_rsa`) & Git pathspec-magic (`:(top).env`, `:(icase).env`, `:/.env`) secret-dump rejection, and surfaced `git stderr` on failures.
- **`WorkspaceJail` & CLI Dispatch:** Added lexical `..` collapse and Windows `\\?\` verbatim-prefix normalization for `CODEMODE_WORKSPACE_ROOT` (resolving relative `cwd` against the jail root rather than process CWD). Fixed `main.rs` CLI dispatch to match `positional[0]` and consume Python-compatible `--guard`/`--mode` flags cleanly.
- **Type-Coupled Per-Slice Dedup (`IntactSliceReceipt`):** Upgraded `cm_read(op="slices")` from whole-array hashing to per-slice canonical `(path, start, end)` dedup supporting partial subsets and covering supersets (`DEDUP_LRU_CAP = 64`), and coupled `ops::layout_slice_blocks` -> `IntactSliceReceipt` -> `mcp::record_slice_receipt` so truncated or dropped tail blocks can never poison dedup state.

### Polyglot Extractors, Graph Precision & UX (`rust_memir/src/{extract,graph,ops}.rs`)
- **Python & Rust AST Fixes:** Fixed Rust Python-AST traversal to recurse into `elif_clause`, `else_clause`, `except_clause`, `finally_clause`, `match_statement`, and `case_clause`, and extract structured Python `imports`/`import_aliases`. Added `use_declaration` extraction for Rust files and fixed duplicate `stem_to_fi` entries that previously suppressed `IMPORT CYCLES` across all languages.
- **Luau Full-File Token-Stream Scanner:** Replaced the line-regex Luau parser with a continuous full-file token-stream scanner handling arbitrary-level `--[=*=[` long comments/strings, brace-aware backtick interpolation, and multiline `if ... then ... else ...` value expressions without swallowing subsequent `local function` definitions.
- **Next.js App Router Hop-2 Precision & Monolith UX:** Qualified convention stems (`route`, `page`, `layout`, `index`, `mod`, `__init__`) with O(1) exact path resolution to eliminate cross-route `GET` collisions in `impact:`. Auto-promoted single-file `op="map"` (including `>512 KB` monoliths) to full section maps, and surfaced skipped `>512 KB` files in `batch_search` diagnostics. Added `rel_path` to `discover_files` cache signatures (fixing `git mv` staleness) and pruned deleted files from `file_cache`.

### Shared Control Plane, Lock-Safe Deploy & Automated Verification (`VERSION`, `memir/host_policy.py`, `scripts/verify_release.py`, `.github/workflows/ci.yml`)
- **Single Source of Truth (`VERSION` + `memir/host_policy.py`):** Unified version lookup, canonical Antigravity `entry["tools"][tool]["eager"]` + deduplicated plugin server counting (fixing `context_audit.py` false lazy/eviction classification and demoting minified `.html` galleries from source rankings), quote-first Windows/POSIX space-path cross-workspace isolation, and `~/.memir-mcp/handoffs/` TTL pruning (`7d` / `30` files).
- **Windows Lock-Safe Deploy & Zero-Mutation `--doctor`:** `install_antigravity.py --write` auto-builds `memir-rust` when source is newer and hot-swaps it into `PLUGIN_DIR/memir-rust[.exe]` (with rollback on failure) so `cargo build --release` never hits Windows `LNK1104` locks; `install_agents.py` now defaults to lock-safe `~/.memir-mcp/bin/memir-rust[.exe]` and serializes `[mcp_servers.code-mode.env]` for Codex. `--doctor` runs strictly read-only (`CODEMODE_DOCTOR_PROBE=1`, zero `.last_workspace`/`@pending_prompt`/handoff mutation) with 9-file SHA-256 sync and 3-way binary freshness verification.
- **Zero Whack-a-Mole Safety Net:** Added zero-dep `SplitMix64` Rust property tests (`rust_memir/src/props_tests.rs`, 18 Rust tests), checked-in polyglot torture corpus (`tests/corpus/`), black-box Rust-stdio contract tests (`tests/test_mcp_contracts.py` with `MEMIR_REQUIRE_RUST=1` hard-fail and producer-generated fixtures), Python stdlib `ast` vs Rust differential oracle (`tests/test_py_ast_parity.py`), unified `<60s` `scripts/verify_release.py` gate, and full Rust + Python discovery in `.github/workflows/ci.yml`.

## [1.5.0] - 2026-12-31

Native Rust `cm_read` engine (`v1.5.0-rust`) with lazy Python `worker.py` bridge, full security/dedup parity, multi-host plugin/skill manifests (`agentskills.io`), and production reliability hardening from real multi-session telemetry.

### Native Rust Engine (`rust_memir/`)
- **Tree-sitter AST & Cross-Layer Graph:** Native Rust `memir-rust` MCP server (`--mcp`, `--readonly`, `--minimal`, `--workspace-root`, `--sandbox`) supporting Python, JS/TS/TSX, Rust, Go, Java, C/C++, C#, and dedicated Luau/Lua function/require parsing, nested/closure function indexing, `arch` (God Nodes + communities), `explain:<sym>`, `trace:<a->b>`, `importers:<mod>`, `tests:<sym>`, and out-of-tree disk cache.
- **Zero-Spill & Parity (`rust_memir/src/mcp.rs`, `worker.rs`, `extract.rs`):** Enforced `INLINE_HARD_CAP = 9,000 B` across all `cm_read` ops (preventing host `output.txt` spills), ported pure-Rust SHA-1 LRU dedup (`[cm_read unchanged | sha1=...]`) with 2nd-hit auto-heal + `.compact_epoch` + `mutated_files` invalidation, `.last_workspace` / RAM `cwd` fallback, `.git`/`.ssh`/`.aws`/secret path-jail (allowing `.env.example`), and `CODEMODE_WORKSPACE_ROOT`/`CODEMODE_SANDBOX` forwarding to `worker.py`.
- **Fast Cold Search & Bounded Diff (`rust_memir/src/ops.rs`):** Rewrote `batch_search` into a 1-pass tiered walk (`tier 0..3`: source -> tests -> config -> bulk testcases/data) with parallel `rayon` `&[u8]` scanning (explicit file/dir targets stream up to `8 MB` for 0 false negatives, single-file `.css`/all-text supported, glob `files:*.d.ts` supported, multiline CRLF regex fixed). Rewrote `git_diff_summary` into 2-phase bounded `--numstat -z` + streaming piped top-K hunks using `--no-ext-diff --no-textconv --no-color`.

### Production Reliability & Hook Hardening (`install_antigravity.py`, `session_start.py`, `context_guard.py`, `context_audit.py`)
- **P0 Eager-Eviction Gate & Opt-in Audit App:** `install_antigravity.py --write --eager` now hard-fails (`exit 2`) on heavy MCP hosts (`>= 8` servers) unless `--unsafe-force-eager` is passed; sticky `"toolLoading": "eager"` prefs auto-heal to `auto -> lazy` on `--write`; `--doctor` hard-fails (`exit 1`, `ISSUES FOUND`) on eager-eviction risk and probes the exact `(command, args, env)` from `mcp_config.json`. `audit_app_server.py` is now opt-in (`--enable-audit-app`) to save an MCP server slot by default.
- **P1 2-Phase Subagent Isolation & Unified State:** `classify_session_origin` (`SessionStart` gate + `PreInvocation` Turn-0 fallback) prevents injecting `[code-mode startup snapshot]` / `[prior-session handoff]` into subagents (both `brain/*/scratch` and inherited repo workspaces), preventing `@pending_prompt` theft and `.last_workspace` poisoning while guaranteeing zero loss on new Main Chats. Unified `_resolve_state_dir()` removes split `artifactDirectoryPath/scratch` state bugs.
- **P1 Cold-Cache Circuit Breaker UX:** Slash commands (`/compact`, `/clear`, `/plan`, `/codemode-*`, etc., excluding Unix file paths) are 100% exempt from blocking and `/compact` pre-saves `session_handoff.ir`. Gemini/unknown models default to 0-token soft-warn + auto handoff save (opt-in `--hard-cold-breaker`); Claude retains deterministic `3600s` hard-pause with a `300s` bypass window. OS clipboard backup is now opt-in (`CODEMODE_CLIPBOARD_BACKUP=1`).
- **P2 Checkpoint Sync, Rules Trim & Guardrails:** `Stop` hook conditionally updates an existing `.memir/checkpoint.ir` after native `edit_file`/`write_file` turns (0 writes on clean repos); trimmed `plugin/rules/AGENTS.md` by `-54%` (`6.4 KB -> ~3.0 KB`); updated `context_audit.py` to skip `.agents/`/`.fast/` noise and added a Telemetry Ratchet flagging silent MCP eviction (`0` MemIR calls across `>= 20` steps) and high raw `read_file` repeat rates.
- **Cross-Host Plugin Manifests & Replay Canaries:** Added native `agentskills.io` manifests (`.claude-plugin/`, `.codex-plugin/`, `.cursor-plugin/`, `.agents/plugins/`, root `plugin.json`) and 6 code-enforced Replay/Parity/Perf Canary tests in `tests/test_replay_contracts.py` (`99/99` Python tests + `6/6` Rust tests passing).

## [1.4.4] - 2026-12-26

Core extraction, caller ranking/latency, UX audit accuracy, and reproducible multi-repo benchmark release. `tools/list` schema stays exact at `2,866 B` (`749` `o200k_base` tokens) in `--split` and `1,238 B` (`348` tokens) in `--readonly`, with all 27 preloaded helpers unchanged.

### Core & Extraction (`cm_helpers.py`, `memir/`, `server.py`)
- **Control-flow block walking (D1):** `_outline_python` and `_extract_python` now descend into `if`/`try`/`with`/`for`/`while`/`match` blocks (catching `if TYPE_CHECKING:` and conditional defs/classes).
- **Explicit slice truncation (D2):** `slice_symbol` and `memir` symbol slices never truncate silently; line-cap and byte-cap cuts always emit an explicit `[truncated at Lx; N more lines ...]` notice. Default `max_lines` raised to `200`, and `server.py` scales `sym_max_lines = max(120, min(400, cap // 45))` with zero schema changes.
- **Nested Python defs & innermost enclosing symbol (D3):** `memir/extractor.py` indexes nested classes/functions (`depth < 4`) and `find_caller_sites` attributes call sites to the innermost enclosing symbol.
- **Caller ranking & full budget fill (D4):** `find_caller_sites` lifts the fixed 3-sites/file and 40-site caps to use the caller byte budget, collapses duplicate `(file, enclosing_sym)` lines, and ranks bare calls above module-qualified attribute calls and general attribute calls.
- **Per-file AST `call_sites` index (D5):** Eliminates repeated full-corpus re-reads/tokenization during warm `callers:` queries (`django callers` warm median `1,952.2 ms -> 48.2 ms`, `40.5x` faster; persisted cleanly in `.memir/index.json` with automatic fallback for older caches).
- **JS/TS crash guard, TS outline & impact graph (Round 2):** Fixed pre-existing `IndexError` in `_extract_js_ts` on indented class lines starting with `(`, upgraded `_outline_js_ts` for generics, typed/multi-line arrows, JSDoc braces, exported `const`/`enum`/`namespace`, and multi-line/JSDoc-separated top-level overloads, and strengthened `build_callgraph` / `find_impact_radius` for multi-level inheritance, subclass overrides, ancestor template callers, 2-hop barrels, and pytest fixtures.
- **Handle leak fix (D7):** Closed file handles via `with open(...)` in `cm_helpers.py` (`0` `ResourceWarning`s).

### Hooks, Audit & Rules (`context_audit.py`, `context_guard.py`, `plugin/rules/AGENTS.md`, `install_agents.py`)
- **Source vs Data split (D9):** `context_audit.py` separates code monoliths from test/data files in both Markdown and HTML reports.
- **Write/edit payload attribution (D10):** Write/edit tool token attribution in `context_audit.py` and `context_guard.py` uses payload bytes instead of full step deltas.
- **Inline slices cap alignment (D11):** Lowered recommended `cm_read(op="slices")` `max_chars` from `16000` to `9000` in `AGENTS.md` (`6,357 B <= 6,400 B`) and `install_agents.py`.
- **0-token adoption & schema-drift cards (D12, D13):** Added `systemMessage: ""` cards on the 3rd+ raw `read_file` of the same `>800`-line non-secret file (once/file/session) and when a `>64 KB` transcript tail parses to 0 model steps (once/transcript).
- **Test prefs isolation (D8):** Isolated `tests/test_context_guard.py` from live user plugin prefs.

### Benchmarks (`benchmarks/memir_bench/`, `BENCHMARKS.md`)
- Added anti-overfitting held-out Tier 1 sets (`held-out-1` `seed=20261226`, `held-out-2` `seed=20261227` post-fix), symmetric D6 grouped-diff checker expansion, TypeScript Tier 1 (`hono v5.0.6` via TS Compiler API), read-only anonymized 5-repo private aggregates (`0` writes verified), and Tier 2 agent A/B pilots (`2x2x2`, `n=8` trials across pre-sync and synced live plugin runs).
- Tier 1 Original completeness improved `95/120` raw (`97/120` D6) -> **`117/120` (`97.5%`)**, Held-out-1 **`111/118` (`94.1%`)**, Held-out-2 **`114/120` (`95.0%`)**, TS `hono` **`23/24` (`95.8%`)**, with `0` bit-level repro diffs across 327 rows and all losses preserved.

## [1.4.3] - 2026-12-19

Optional hook layer and rules only. Core MCP is unchanged apart from version strings; `tools/list` stays `2,866 B` (split) / `1,238 B` (readonly) and the 27 helpers are unchanged.

### Why
Hooks cannot open a New Chat or spawn a subagent themselves (they get no local server address or CSRF token). The cheapest thing they can do while the cache is still warm is point long work at a subagent, whose fresh 20-40K context costs roughly 4x less per step than re-reading 120K+ on every tool round-trip. A New Chat is still the answer once the cache is cold.

### Added
- **Delegate hint** (`context_guard.py`): a 0-token card (`systemMessage: ""`) when the current turn has `>= 8` tool steps at `>= 120K` context with a warm cache. Shown once per 40K context band, reset after `/compact`, skipped when the turn already uses `invoke_subagent`/`send_message`/`swarm`/`post_message`/`run_workflow`. Never blocks.
- **Routing rule**: `AGENTS.md` and the `install_agents.py` rule templates now say: at `>= 120K` with `> 5` steps left, hand the rest to a subagent via a `.memir/tasks/<task>.md` file pointer and kill it when done. `AGENTS.md` stays under 6,400 B.

### Fixed
- `tests/test_context_guard.py` test_02 pinned the legacy 300s TTL explicitly instead of reading the user's real plugin prefs.

## [1.4.2] - 2026-12-19

Optional hook layer only (`context_guard.py`, `claude_code_hook.py`, installers, docs). Core MCP (`server.py`, `worker.py`, `cm_helpers.py`, `memir/`) is unchanged apart from version strings and still never reads transcripts; `tools/list` stays `2,866 B` (split) / `1,238 B` (readonly) and the 27 helpers are unchanged.

### Why
A live 1,385-step transcript showed turn-start full cache misses on Gemini rising with idle time (10% under 5m, 18% at 5–10m, 38% at 10–30m, 100% past 30m), while Claude stayed at 0% up to 1h (dashboard cache TTL ≈ 59:00). Mid-turn tool loops missed only 0.5%, so misses come from prefix changes at invocation start. The v1.4.1 breaker (`>= 180K` & `>= 300s` idle) therefore blocked most Gemini 5–30m resumes and nearly every Claude resume for nothing. Two other prefix-change triggers stood out: switching models between steps (11/12 transitions missed) and a previous turn that wrote Antigravity config/plugin/MCP files (22.9% vs 5.2% turn-start miss rate).

### Changed
- **Model-aware cache TTL:** `_get_cache_ttl_sec(model)` reads the `model` of the last `PLANNER_RESPONSE` (Antigravity) or `message.model` (Claude Code). Defaults: `claude*` → `3600s`; `gemini*` / unknown → `1800s` hard-block TTL. Precedence is unchanged: `--cache-ttl` > `CODEMODE_CACHE_TTL_SECONDS` > prefs `cacheTtlSeconds` > model-aware default. The Claude Code hook defaults to `3600s`.
- **Two-tier breaker for Gemini:** idle in `[300s, 1800s)` at `>= 180K` → one 0-token warning card per idle gap (`metadata.user_markdown`, `systemMessage: ""`, never terminates); idle `>= 1800s` → the existing `$0.00` block + `session_handoff.ir` + `@pending_prompt`. Claude keeps a single tier at `3600s`. An explicit TTL disables the soft tier.
- **TTL Cliff alert and Warm-Compact toast** now follow the model-aware hard TTL (cliff at 90% of TTL, toast ~90s before it) instead of a fixed 270s / 5 minutes.
- **Installers no longer pin `cacheTtlSeconds = 300`:** `install_antigravity.py --write` stores `cacheTtlSeconds` only when `--cache-ttl` is passed, so re-running `--write` drops a stale v1.4.1 `300` and model-aware defaults apply. `--doctor` reports `TTL=model-aware` or the explicit value.

### Added
- **Model-switch warning:** at `>= 120K`, if the last two model steps differ or the PreInvocation payload model differs from the last step model (display names normalized, e.g. `Claude Opus 5.5 (Medium)` == `claude-opus-5-5-medium`), a 0-token warning card suggests a New Chat. Never blocks.
- **Post-config-write warning:** at the next turn-start PreInvocation (`>= 120K`), if the previous turn ran `install_antigravity.py` / `install_agents.py` with `--write|--uninstall` or wrote/edited/copied into `.gemini/config`, `mcp_config.json`, or `plugins/code-mode`, a 0-token warning card explains the next turn re-reads the prompt uncached. `install_antigravity.py --write` and `install_agents.py --write` also print that note to stdout.
- `tests/test_cold_cache_guard.py::test_09_model_aware_ttl_and_warnings` (Claude 10m allow / 61m block, Gemini 10m warn-only / 35m block, explicit `--cache-ttl 300` override, env & prefs precedence, model switch, previous-turn config write, regex negatives, Claude Code hook, watcher delay).

### Notes
- Gemini implicit prompt caching is best-effort; the soft warning says so instead of promising a hit or a miss.
- Existing tests that relied on the old 300s default now set `CODEMODE_CACHE_TTL_SECONDS=300` explicitly.

## [1.4.1] - 2026-12-18

### Added
- **`$0.00` Cold-Cache Circuit Breaker (`context_guard.py`, `claude_code_hook.py`):**
  - Intercepts cold-cache resumes before sending hundreds of thousands of uncached tokens when `effective_context >= 180,000` (`CODEMODE_COLD_BREAKER_TOKENS`, `0` = off) and idle time `>= 300s` (`CODEMODE_CACHE_TTL_SECONDS`, `--cache-ttl <sec>`): terminates at `$0.00` on Antigravity `PreInvocation` (`invocationNum == 0`, `terminationBehavior: "terminate"`) and blocks at `$0.00` on Claude Code `UserPromptSubmit` (`{"decision": "block"}`), saving active work state + `@pending_prompt` to `session_handoff.ir` first and copying non-command prompts to the OS clipboard (`CODEMODE_NO_CLIPBOARD=1` to disable; `/compact` and `/clear` never overwrite clipboard).
  - **Zero-Friction Bypasses (0 prefix cache pollution):** Passing a leading `!` on the prompt or re-submitting within `120s` bypasses immediately with `systemMessage: ""` (Antigravity) / empty `stdout` (Claude Code) and clears `@pending_prompt` from `session_handoff.ir`.
- **`0-Token` Local Session Handoff (`session_handoff.ir`, `<= 4,200 B`, `< 10 ms`, 100% Python stdlib):**
  - Extracts `@handoff`, 1-shot `@pending_prompt` (`<= 800 B`, so sending `.` / `ok` / `tiep` in **New Chat** executes the paused prompt immediately), up to 10 workspace-bounded `@active_files`, up to 5 `@recent_prompts` (`<= 320 B` each, code/log-stripped), `@prev_outcome` (`<= 600 B`) + `@last_outcome` (`<= 1,600 B`), and `@state` (`.memir/checkpoint.ir` + `.memir/memory.ir`) from the last `256 KB` of `transcript.jsonl`, capped at `<= 4,200 B` and scrubbed through `redact_secrets()` (`Bearer`, `sk-`, `ghp_`, `github_pat_`, `AIza`, `AKIA`, `xox*`, PEM private keys, credentialed DB connection strings, `token=/password=/secret=/api_key=` pairs, and secret-file paths -> `[REDACTED]`).
  - **Clean-Repo & `--readonly` Hygiene:** Writes `<repo>/.memir/session_handoff.ir` only when `<repo>/.memir/` already exists; falls back to `~/.memir-mcp/handoffs/<workspace_hash>.ir` on clean repos, writes `0` bytes inside `<repo>` under `--readonly`, and prefers the newest `mtime` across repo vs. fallback files on load.
  - **Auto-Resume on `New Chat` (`SessionStart`, `<= 5.5 KB`) & `cm_read` (`+0 B` schema delta):** `session_start.py` and `claude_code_hook.py` (`source == "startup"`, skipped on `source == "clear"` or `> 24h` age) inject `[prior-session handoff]` (`<= 5,500 B` total, tracking 1-shot `@pending_prompt` consumption outside the repo via `cm_consumed_pending.json` with `0` repository writes), and `memir/handoff.py` (`pack_handoff`) merges `@active_files`, `@recent_prompts`, `@prev_outcome`, and `@last_outcome` into `cm_read(op="map", pattern="handoff:<task>")` for Cursor, Codex, and Windsurf.
- **Detached Single-Instance Warm-Compact OS Toast Watcher (`--watch-ttl`):**
  - Spawns a fully detached background timer (`DEVNULL` stdio + `close_fds=True` + Windows `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW` / POSIX `start_new_session=True`, safe Windows `OpenProcess` PID check — zero 210s IDE pipe hangs, forwarding `--cache-ttl`) when `effective_context >= 180K`, alerting via native Windows/macOS/Linux notification ~90s before cache TTL expiry and auto-exiting after `/compact` (`< 150K`).
- **GUI / Browser Isolation Gate (`PreToolUse >= 120K`) & Mega-Turn Rules:**
  - Unwraps both Eager (`mcp_cua-driver_*`, `browser_*`, `playwright*`, `puppeteer*`, `computer*`, `chrome_devtools*`) and Lazy (`call_mcp_tool`) calls, prompting `decision: "ask"` at `>= 120,000` context (`CODEMODE_GUI_GATE_TOKENS`) with an atomic `O_CREAT|O_EXCL` `300s` session debounce; expanded Antigravity `hooks.json` `PreToolUse` matcher and added `Stop` hook.
  - Added **Warm `/compact` vs Cold `New Chat`** and **Mega-Turn Stage Boundary** rules to `plugin/rules/AGENTS.md` (`<= 6.4 KB`) and `install_agents.py`, plus `--cache-ttl`, `--cold-breaker` / `--no-cold-breaker`, `--toast` / `--no-toast` installer flags, Windows Directory Junction `realpath` compatibility, updated `--doctor`, and `tests/test_cold_cache_guard.py` in CI.

## [1.4.0] - 2026-12-17

### Added
- **Unified Multi-Agent Installer & Doctor (`install_agents.py`, 0 external deps, Python 3.8+ stdlib):**
  - Supports **10 AI coding hosts** via one CLI (`--detect`, `--write`, `--dry-run`, `--uninstall`, `--doctor`, `--scope user|project`, `--workspace-root`, `--python`, `--readonly` / `--sandbox` / `--split` / `--minimal`): `antigravity` (thin wrapper to `install_antigravity.py`), `claude-code`, `cursor`, `codex`, `gemini-cli`, `windsurf`, `opencode`, `vscode`, `claude-desktop`, and `roo-code`.
  - **Host-tailored compact routing rules (`~1.5–2.6 KB`):** Uses each agent's native tool names (`Read`/`Edit`/`Bash` for Claude Code, `apply_patch`/shell for Codex, `.mdc` frontmatter for Cursor, etc.), automatically omits `py_exec` guidance under `--readonly`, adds explicit `cwd="<project_root>"` guidance on user-scope installs without `--workspace-root`, and uses `<!-- BEGIN MEMIR-MCP -->` / `<!-- END MEMIR-MCP -->` markers (auto-migrating legacy `CODEMODEAGY` markers) (auto-deleting empty orphan files on `--uninstall` while preserving user-authored content).
  - **Cross-platform safety & config hygiene:** Resolves `--workspace-root` to `os.path.realpath`; defaults `claude-desktop` safely to `--readonly` unless `--workspace-root` is explicitly provided (failing closed if `--sandbox`/`--split` is requested without `--workspace-root`); escapes Windows paths in Codex `config.toml` (`\\`) on a fresh top-level `[mcp_servers.code-mode]` table; fails closed on JSONC files containing `//` or `/* */` comments (printing a ready-to-paste snippet) while safely supporting trailing-comma-only files; registers Claude Code project hooks in `.claude/settings.local.json`; isolates `gemini-cli` strictly from Antigravity plugin files; avoids orphan `~/.cursor/rules/*.mdc` files; and only touches existing Roo Code `globalStorage` on `--scope user`.
- **Native Claude Code `SessionStart` Hook (`claude_code_hook.py`, `< 20 ms`, 0 disk writes):**
  - `source: "startup" | "resume"`: injects a compact `<= 1,500 B` workspace snapshot (git status, stack manifests, 2-level layout, mode-aware routing hint).
  - `source: "compact"`: injects a 1-shot `<= 1,500 B` post-compaction restore bundle from `.memir/memory.ir`, `.memir/checkpoint.ir`, and `.memir/tasks/` passed through `context_guard.py`'s secret/`.env`/`.git`/symlink filters (zero prefix cache-bust).
  - `source: "clear"`: emits nothing to honor explicit context resets.
  - Supports `--readonly` (never mentions `py_exec`), uses Windows `cmd.exe /s /c`-safe quoted command formatting (`"<python>" -u "<hook>" --mode ...`), and fails open silently on invalid inputs.
- `tests/test_multi_agent.py` (9-group suite covering all 10 hosts, Windows TOML parsing via `tomllib`, JSONC fail-closed, `claude-desktop` safe defaults, `gemini-cli`/Antigravity isolation, POSIX `shlex.quote` & Windows shell metacharacter guards, live native-shell execution of space-containing hook paths, and all 4 Claude Code `SessionStart` sources; added to CI).

## [1.3.3] - 2026-12-16

### Fixed & Optimized
- **Multi-line function signature extraction across 5 languages (`memir/extractor.py`):** Added `_join_signature_lines()` and `_collapse_nested_parens()` for TypeScript/React (Prettier multi-line props & destructuring), Rust/Tauri (`rustfmt` multi-line `pub async fn`), Go (`gofmt` receiver & callback params), Luau `--!strict` (multi-line typed params & callback types like `(number) -> ()`), and C#/C++ Allman `{` formatting (with linear-time `_CLIKE_FUNC_RE` free of backtracking).
- **Word-boundary test-file classification (`memir/callgraph.py`):** Replaced naive `"test" in rp or "spec" in rp` substring checks in `build_callgraph` and `find_impact_radius` with the word-boundary `_is_test_or_mock_path()` regex so production modules containing `spec` or `test` substrings (`InspectorPanel`, `PerspectiveCamera`, `LatestNewsService`, etc.) are never misclassified as `TESTS related`.
- **In-process MemIR project call-graph RAM cache (`memir/__init__.py`):** Added a thread-safe 4-workspace RAM cache for `(doc, by_id)` validated via exact `os.stat` `(mtime_ns, size)` fingerprints across tracked files, watched directories (including direct child dirs), and `.memir/{cache.json,memory.ir}` + `.gitignore`, cutting warm `impact:` / `slice_symbol:` latency on ~400-file repos by **~55×–69×** (`~850 ms -> ~12–15 ms`) with immediate invalidation on edit or new-file creation.
- Added `test_11_multiline_sigs_5_langs_word_boundary_tests_and_project_ram_cache` to `tests/test_memir_v2.py` (covering all 5 languages, word-boundary test separation, RAM cache hit/invalidation on edit & empty-dir creation, and ReDoS guard).

## [1.3.2] - 2026-12-16

### Added
- **Optional Antigravity Context & Cache Guard Hook (`context_guard.py`):**
  - Strictly optional hook layer (`PreInvocation` + `PreToolUse`, never imported or invoked by Core MCP `server.py`/`worker.py`/`cm_helpers.py`/`memir/`).
  - O(1) tail-read (`220 KB`) of `transcriptPath` (`< 20 ms` even on 10 MB+ transcripts), real `effective_context` calculation (`input_tokens + cache_read_tokens + cache_creation_tokens`), Eager & Lazy `call_mcp_tool` unwrapping, and Python 3.8–3.10 RFC3339 nanosecond timestamp normalization.
  - **Zero Double-Cache-Bust invariant:** Normal `PreInvocation` steps always emit `systemMessage: ""` and surface tiered 0-token UI notices via `metadata.user_markdown` (`155K` Warm Compact Zone, `220K` High Cache-Tax Zone, Cold-Cache / `>= 270s` TTL Cliff, `>= 4` sequential single-read streak exempting parallel `read_file xN` & `< 15`-file repos, and `>= 3` scattered `edit_file` streak disabled in `--readonly`).
  - **1-Shot Post-`/compact` Restore:** Detects compaction (token drop `>= 35%` & `>= 40K` or `<CONTEXT_SUMMARY>` marker, guarded against double-fire), resets debounces, bumps runtime `.compact_epoch` outside the repository, and injects a compact `<= 1,500 B` recovery bundle from `.memir/memory.ir`, `.memir/checkpoint.ir`, and `.memir/tasks/` once on the freshly reset prefix.
  - **`PreToolUse` `swarm` Gate:** Prompts `decision: "ask"` before launching `swarm` when `effective_context >= 170K` (or `>= 120K` + `>= 270s` idle), using an atomic cross-process `O_CREAT|O_EXCL` 90s/batch debounce claim so parallel `swarm x5` dispatches only prompt once (never gates `swarm_wait`, `read_board`, `post_message`, or `status`/`kill`).
- **Core MCP `cm_read` Session Deduplication + 2nd-Hit Auto-Heal (`server.py`, +0 B schema delta):**
  - Per-session 16-entry LRU cache (64-session LRU cap for HTTP daemons) for `>= 1,500 B` outputs across `map`, `slices`, `outline`, `diff`, and `search` within a 12-call window: hit #1 returns FULL, hit #2 returns a `< 180 B` `[cm_read unchanged | sha1=...]` stub, and hit #3 (consecutive re-call) auto-heals by returning FULL immediately.
  - Normalizes volatile `@ckpt ts=<utc>` timestamps when hashing `map` / `handoff:` outputs; invalidates automatically on `apply_edits` / `undo_edits` / `py_reset` / `.compact_epoch` changes (strictly respecting `--workspace-root`).
- **Auto-Checkpoint `.memir/checkpoint.ir` (`cm_helpers.py`, `memir/handoff.py`):**
  - Automatically updates `.memir/checkpoint.ir` (`<= 1,200 B`, pure-ASCII, atomic temp-replace, secret/`.env`/`.git`/symlink guarded, strictly disabled with `0` disk writes under `--readonly`) after `apply_edits`, `undo_edits`, and `run_checks`, and merges it into `pack_handoff()` (`cm_read(op="map", pattern="handoff:<task>")`).
- **Context & Cache Routing Discipline (`plugin/rules/AGENTS.md`, `5,891 B <= 6.4 KB`):**
  - Added **2-Step Trace**, **File-Pointer Swarm** (`.memir/tasks/<worker>.md`), **Batch Edits & Capped Checks**, and **Compact & Resume** rules.
- `tests/test_context_guard.py` (10-group suite added to CI covering all invariants, 10 MB tail-read benchmark, parallel 5-process `swarm` race, E2E `server.py` dedup, `files:*.tsx`, single-walk batch search, binary/`> 512 KB` skip, `--readonly` 0 writes, and installer `--write`/`--doctor`/`--uninstall`).

### Fixed & Optimized
- **`files:*.tsx` glob fallback (`cm_helpers.py`):** `files:<pat>` queries with glob syntax (`*`, `?`, `**/`, `*.`) or invalid regex syntax now route cleanly to case-insensitive `fnmatch.translate` matching on both filename and relative path instead of throwing `re.error: nothing to repeat at position 0`, while preserving content regex behavior for valid regexes (`files:TODO`, `files:\.tsx$`).
- **Fast `cm_read(op="search")` on large multi-thousand-file repos (`cm_helpers.py`):**
  - Cached `_find_rg_bin()` auto-discovers `rg` in `~/.cargo/bin`, Scoop, WinGet, and bundled IDE ripgrep locations (Antigravity IDE, VS Code, Cursor, Windsurf, Kiro) when MCP subprocess `PATH` is stripped; passes `-j 4`, `--max-filesize 512K`, binary/media/minified/map exclusions, `Popen` streaming early-stop, and deterministic Python path/line sorting (preserving 4-thread speed while keeping `cm_read(op="search")` dedup `sha1` 100% stable).
  - Pure-Python fallback now performs a **single directory walk per batch** (`_walk_candidate_files`), skips binary/media/font/archive/DB/`.min.js`/`.min.css`/`.map` extensions and `> 512 KB` files before opening, checks `b"\x00"` in the first 4 KB, reads each text file at most once across all queries in the batch, and prioritizes code extensions ahead of bulk data files.
- **Installer bundle & doctor parity (`install_antigravity.py`):** Bundles `server.py`, `worker.py`, `cm_helpers.py`, `session_start.py`, `context_guard.py`, and `memir/`, registers `SessionStart` + `PreInvocation` + `PreToolUse` (`swarm`) in `hooks.json`, verifies `server.py` sync & live `ContextGuard` hook in `--doctor`, and removes only code-mode hook keys on `--uninstall`.

## [1.3.1] - 2026-12-13

### Fixed
- **Luau nested `function ... end` & `if`-expression span parsing (`memir/extractor.py`):** Replaced naive indent-stop + next-declaration truncation with a real Lua/Luau block-depth tracker (comment/string-aware, handles nested `local function`, anonymous callbacks, `for`/`while`/`repeat`, and Luau ternary `if cond then a else b` expressions without `end`). Functions containing nested helpers now report their full end line and complete callees.
- **Call-graph false-positive elimination on Luau & polyglot monorepos (`memir/callgraph.py`):**
  - Enforced strict **same-language-family** edges (`.luau` calls never resolve to `.py`/`.ts` functions).
  - Filtered stdlib & Roblox Engine receivers (`os`, `math`, `table`, `string`, `task`, `TweenService`, `Debris`, `Instance`, `CFrame`, `Vector3`, etc.) and required explicit import/alias/class/module matches for high-collision methods (`Play`, `Create`, `AddItem`, `FindFirstChild`, `WaitForChild`, `Destroy`, `Connect`, `close`, `clock`, etc.).
  - Prevented production code from falling back to unimported test/mock/parity-check files (`tools/*parity*`, `*test*`, `*mock*`).
- **Cleaner `lint` on Roblox/Luau (`memir/handoff.py`):** Skips test/mock/parity files by default unless explicitly targeted, exempts standard OOP/Luau lifecycle & `Result.ok`/`err` methods, and stops flagging tiny (`<= 10L`, low-degree) local VFX helpers like `P` and `KF`.
- **O(1) single-file `repo_map(paths=[1-3 files])` fast path (`memir/__init__.py`):** Bypasses full-repo discovery and graph build when targeting 1–3 explicit files directly (cutting cold latency on 250+ file repos from seconds to milliseconds).

## [1.3.0] - 2026-12-13

### Added
- **MemIR v2.0 deep multi-language extractors (`memir/extractor.py`):**
  - Luau/Roblox: `M.Foo = function(...)`, `local Foo = function(...)`, `export type ... = { ... }`, dot-path `require(ReplicatedStorage.Shared.X)` and `WaitForChild`/`FindFirstChild` import aliases, section banners (`-- === SECTION ===`), and `init.luau` barrel re-exports.
  - Dedicated Go (`func (r *Receiver) Method`, structs, aliased imports), Rust (`impl` methods, `pub async fn`, structs, `use ... as` aliases), and enhanced TypeScript (`export type`, typed arrows/methods, import clauses, `export * from` barrel re-exports).
- **Alias-aware call-graph & 2-hop blast radius (`impact:<sym>`):** Resolves aliased imports and 1-hop barrel re-exports even when >4 files define identically named methods (`Init`, `Apply`, `Update`), adds same-directory package fallback, and introduces `cm_read(op="map", pattern="impact:<sym>")`, `ir_read(op="impact")`, `find_symbol_impact()`, and `python -m memir impact <sym>` returning Hop-1 direct callers, Hop-2 transitive callers, affected routes, and related test files (`[static heuristic]`).
- **Large-File Section Map (`>= 800`-line files):** Targeting 1–3 files containing a 3,000–5,000-line monolith via `cm_read(op="map", paths=["BigFile.luau"])` renders a compact table of contents (`S L1-450 ... | top: ...`) + hottest symbols + exact `slices` tip within `8.8 KB`.
- **Incremental Tier-1 structural disk index (`.memir/index.json`):** Opt-in via `ir_write(op="index")`, `python -m memir index`, or `cm_helpers.refresh_memir_index()`. Read paths (`cm_read`/`ir_read`) only *read* the index if present (zero disk writes, symlink/secret/size guarded, fail-safe on corrupt entries), speeding up cold-RAM 200+ file scans by ~1.74× in local 7-run median benchmarks.
- **Real-world ergonomics & RAM hygiene (from 266-file Luau field testing):**
  - `cm_read(op="slices")` now accepts `slices` as an alias for `ranges`, allows opt-in `max_chars` up to `24,000 B` (default remains `8,800 B` zero-spill), and uses **water-filling budget allocation** so short slices never starve long slices.
  - `apply_edits()` automatically merges duplicate `path` entries in order into combined `hunks` (still blocking ambiguous `create` + `hunk` mixes).
  - New `drop_vars(*names, keep=[...])` preloaded helper + buffer-aware `_approx_size()` (`ndarray`/`PIL.Image`-aware without external deps) + top-3 heaviest vars reported in `worker.py` `[state note]`.
- **Handoff v2 (`@dirty`):** `pack_handoff()` detects non-sensitive modified/untracked files inside the target workspace via read-only `git status -- .` (skipped in `--sandbox`) and boosts them in the handoff pack.
- `tests/test_memir_v2.py` (9-group suite covering all v1.3.0 / MemIR v2.0 features + ReDoS/hostile-object/subdirectory-isolation audit regressions; added to CI).

## [1.2.1] - 2026-12-12

### Added
- `--guard` CLI flag and `CODEMODE_MODE=guard` as aliases of `--sandbox`, with docs reframed to describe it as an in-process **guardrail** (not an OS sandbox). `--sandbox` keeps working unchanged.
- `tests/test_modes.py` for server mode / `--sandbox` / `--guard` flag parsing (added to CI).

### Changed
- `test_client.py` converted from one sequential assert script into a stdlib `unittest` suite (`test_00`..`test_42`, one test per group): a failing group no longer stops the rest, and failures are reported by name. All 241 assertions preserved; `python -u test_client.py` remains the entry point.
- **Scope clarified into Core / Optional / Experimental tiers** (README + README.vi). Core = `cm_read` + `py_exec` + MemIR map; Optional = `--sandbox`, `--http`, standalone MemIR server/CLI, Antigravity installer; Experimental = MemIR selective translators.
- MemIR translators (`data_api`, `scene_ci`) are now **experimental and lazy-loaded**: `import memir` and all read paths no longer import `memir.translators`; it loads only when `compile_ir` / `ir_write(op="compile")` / `python -m memir compile` is used.
- `compile_ir` is **no longer preloaded into `py_exec` globals** (25 helpers instead of 26) and was removed from the agent routing rules. It remains available as `cm_helpers.compile_ir(...)`, `memir.compile_ir(...)`, `ir_write(op="compile")`, and the CLI.

### Fixed
- `--http` startup could stall for many seconds on macOS because `http.server.HTTPServer.server_bind()` performs a reverse-DNS `socket.getfqdn()` lookup. `CodeModeHTTPServer` now binds without it (the value was never used).
- `tests/test_http_mcp.py` health wait now detects an early server exit and prints the server's stderr on timeout.

## [1.2.0] - 2026-12-10

### Added
- **`--sandbox` mode** (`CODEMODE_SANDBOX=1` / `CODEMODE_MODE=sandbox`) for `py_exec`: an irreversible CPython `sys.addaudithook` installed before helpers or user code load. It blocks subprocess, network, FFI (`ctypes`/`cffi`), `sqlite3`, registry, `_imp`, symlink/hardlink creation, directory/integer-FD path ops, protected env mutation, and reads/writes outside the pinned workspace root or touching `.git`/secret files. Path checks use only captured C primitives (`nt`/`posix`), so monkey-patching `os.path.*` or `builtins` does not weaken them.
- **Remote Streamable HTTP transport** (`server.py --http`, `http_server.py`, MCP `2025-06-18`), zero dependencies: mandatory Bearer auth (`hmac.compare_digest`), `--readonly` by default, mandatory `Mcp-Session-Id` after `initialize`, per-HTTP-session worker isolation and cleanup, `Host`/`Origin` validation (DNS rebinding / CSRF), 64-connection cap, Slowloris body deadline, 512 KB body cap, separate rate limiters, and minimal `/health`.
- **Automatic RAM isolation on repo switch** (`CODEMODE_AUTO_REPO_ISOLATE=1`, default): switching the `default` session to another Git repo or an external non-Git directory spawns an isolated worker instead of leaking stale variables.
- `tests/test_http_mcp.py` and new `test_client.py` groups 41–42; POSIX symlink + `..` traversal regression test.
- `CHANGELOG.md`.

### Changed
- Non-loopback `--http` binds now require a `>= 24`-char token, `--workspace-root`, and explicit `--allow-unsafe-split` for unsandboxed `--split`/`--minimal`.
- `--http` ignores an inherited `CODEMODE_MODE=split|minimal` unless `CODEMODE_HTTP_ALLOW_UNSANDBOXED_SPLIT=1`.
- `cm_helpers.py` and `memir/` avoid `shutil`/`tempfile`/`subprocess`/`signal` imports under `--sandbox`.

### Security
- Passed a 3-round independent read-only audit (11 + 5 findings, all closed).
- Documented limits honestly: CPython audit hooks are in-process defense-in-depth, not an OS container; passive metadata probes (`os.stat`, `os.lstat`, `os.access`, `os.path.exists`) are not audited. Use `--readonly` or Docker/Podman/VM for untrusted repositories.

## [1.1.2] - 2026-12-10

### Added
- `PRIVACY.md`, `SECURITY.md`, default secret-file guards (`.env*`, `*.pem`, `*.key`, `id_rsa`, `credentials.json`, `.ssh/`, `.aws/`, `.gnupg/`, `.kube/`) with git diff/log/show redaction, and `server.py --workspace-root` lock.
- Animated vector `docs/demo.svg` and a streamlined README with a separate `BENCHMARKS.md`.

### Fixed
- `.git` guards in `read_slices`/`outline`/`search`; `grep(paths=...)`; relative `files:`/`count:` output; fast `file:fn` slicing; docstring-free `callers:`; false `truncated=True` in the pure-Python grep fallback.

## [1.1.1] - 2026-12-08

### Security
- Hardened MemIR path/symlink/`.git` guards and translator sanitization; added the reproducible benchmark kit (`benchmarks/repro_agent_bench.py`).

## [1.1.0] - 2026-12-08

### Added
- MemIR v1.1: multi-slice reads, exact `callers:`, inline handoff packs, ~2.2x faster scan, plugin bundling, MemIR CI tests.

## [1.0.1] - 2026-12-07

### Fixed
- CLI multi-arg prefix search; added `cm_read` cwd auto-inference.

## [1.0.0] - 2026-12-07

### Added
- First public release: split-privilege `cm_read` (static, zero-exec) + persistent `py_exec` REPL, `--readonly`/`--minimal` modes, mega-diff top dirs, Python/Luau outline signatures, `files:`/`count:` search, Swarm worktree isolation with a 16-session LRU pool, and the self-contained plugin sandbox CLI.

[1.5.1]: https://github.com/memir-dev/MemIR-MCP/compare/v1.4.4...v1.5.1
[1.5.0]: https://github.com/memir-dev/MemIR-MCP/compare/v1.4.4...4a87b26
[1.4.4]: https://github.com/memir-dev/MemIR-MCP/compare/v1.4.3...v1.4.4
[1.4.3]: https://github.com/memir-dev/MemIR-MCP/compare/v1.4.2...v1.4.3
[1.4.2]: https://github.com/memir-dev/MemIR-MCP/compare/v1.4.1...v1.4.2
[1.4.1]: https://github.com/memir-dev/MemIR-MCP/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/memir-dev/MemIR-MCP/compare/v1.3.3...v1.4.0
[1.3.3]: https://github.com/memir-dev/MemIR-MCP/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/memir-dev/MemIR-MCP/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/memir-dev/MemIR-MCP/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/memir-dev/MemIR-MCP/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/memir-dev/MemIR-MCP/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/memir-dev/MemIR-MCP/compare/4504cba...v1.2.0
[1.1.2]: https://github.com/memir-dev/MemIR-MCP/compare/0a5676b...4504cba
[1.1.1]: https://github.com/memir-dev/MemIR-MCP/compare/fc2e1d8...0a5676b
[1.1.0]: https://github.com/memir-dev/MemIR-MCP/compare/1ec51b9...fc2e1d8
[1.0.1]: https://github.com/memir-dev/MemIR-MCP/compare/9003220...1ec51b9
[1.0.0]: https://github.com/memir-dev/MemIR-MCP/commit/9003220
