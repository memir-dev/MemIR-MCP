# MemIR-MCP Benchmarks & Independent Reproducibility

[Back to README](README.md) | [Tiếng Việt](README.vi.md)

Numbers in Sections 1 and 2b were measured directly on `MemIR-MCP v1.4.0` (Windows 11, Python 3.12, Node 24) using `q33123302/mcp-token-benchmark` (`probe-standalone.mjs` over JSON-RPC `2025-06-18`) plus `tiktoken` (`o200k_base` and `cl100k_base`). Sections 2–6 come from live MCP stdio JSON-RPC runs and Antigravity `transcript_full.jsonl` logs recorded on earlier `1.0.x`–`1.3.x` builds (when the project was named `CodeModeAgy`).

> Note: Agent A/B runs in Sections 2–4 were executed by the project author on Windows 11 with Gemini models. Exact savings vary by model, prompt style, and repo layout. Use the commands in [Reproduce Independently](#reproduce-independently) to measure on your own hardware, agent, and repositories.

---

## 1. Independent `tools/list` Resident Token Cost (`mcp-token-benchmark`)

Measured by spawning each server over stdio JSON-RPC `2025-06-18` with [`q33123302/mcp-token-benchmark`](https://github.com/q33123302/mcp-token-benchmark) (`probe-standalone.mjs`) and counting exact `o200k_base` tokens on the compact `tools/list` JSON array — the same method used in `mcp-token-benchmark`'s published 33-server table.

| Server / Mode | Real tools | `tools/list` bytes | Resident tokens (`o200k_base`) | Per tool | % of 200K | `cl100k_base` | Cold start (`probe-standalone.mjs`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`MemIR-MCP` (`--readonly`)** | `1` (`cm_read`) | `1,238 B` | **`348`** | `348` | `0.17%` | `339` | `151 ms` |
| **`MemIR-MCP` (`--minimal`)** | `2` (`py_exec`, `py_reset`) | `1,629 B` | **`403`** | `202` | `0.20%` | `393` | `151 ms` |
| **MemIR standalone (`memir/server.py`)** | `2` (`ir_read`, `ir_write`) | `2,035 B` | **`514`** | `257` | `0.26%` | `508` | `126 ms` |
| **`MemIR-MCP` (`--split`, default)** | `3` (`cm_read`, `py_exec`, `py_reset`) | `2,866 B` | **`749`** | `250` | `0.37%` | `729` | `135 ms` |
| *Published reference:* `modelcontextprotocol/server-sqlite` | `5` | `1,646 B` | `365` | `73` | `0.18%` | — | — |
| *Published reference:* `upstash/context7` | `2` | `5,599 B` | `1,227` | `614` | `0.61%` | — | — |
| *Published reference:* `modelcontextprotocol/server-git` | `14` | `9,568 B` | `2,217` | `158` | `1.1%` | — | — |
| *Published reference:* `modelcontextprotocol/server-memory` | `9` | `11,065 B` | `2,448` | `272` | `1.2%` | — | — |
| *Published reference:* `modelcontextprotocol/server-github` | `26` | `15,854 B` | `3,548` | `136` | `1.8%` | — | — |
| *Published reference:* `microsoft/playwright-mcp` | `25` | `21,199 B` | `4,589` | `184` | `2.3%` | — | — |
| *Published reference:* `DeusData/codebase-memory-mcp` | `17` | `21,684 B` | `5,031` | `296` | `2.5%` | — | — |
| *Published reference:* `getsentry/sentry-mcp` | `79` | `288,628 B` | `70,251` | `889` | `35.1%` | — | — |

Per-tool breakdown for `MemIR-MCP v1.4.0` (`--split`):
- `cm_read`: `1,236 B` (`346` `o200k_base` tokens, `337` `cl100k_base`)
- `py_exec`: `1,138 B` (`288` `o200k_base` tokens, `282` `cl100k_base`)
- `py_reset`: `488 B` (`113` `o200k_base` tokens, `110` `cl100k_base`)

Compared to `DeusData/codebase-memory-mcp` (`5,031` tokens), `MemIR-MCP` takes `6.7×` fewer resident tokens in default `--split` mode (`749` tokens) and `14.5×` fewer in `--readonly` mode (`348` tokens).

---

## 2. Two-Project Full-Lifecycle A/B Benchmark (`gemini-4-neon-xhigh`)

Controlled A/B build of two zero-dependency multi-module projects:
- **Project 1 (`TaskFlow`, Python 3.12, 8 modules):** Kanban workflow engine, WIP limit, DFS cycle prevention, rule engine, HTTP API, CLI, plus Stage 2 upgrade (v1-to-v2 migration, weighted subtasks, done guard, epic rollup, rate-limited `WebhookSink`).
- **Project 2 (`LedgerLite`, Node.js 24 ESM, 10 files):** Double-entry ledger, banker's rounding `Money`/FX, budgets, invoices, SHA-256 NDJSON journal, plus Stage 2 upgrade (idempotent CSV importer, recurring schedules, FX revaluation, compaction).

Both arms ran two sequential stages inside isolated subagents (`Baseline`: built-in tools with parallel calls enabled; `MemIR-MCP` (`v1.0.1`): built-in `read_file` + `code-mode` MCP) and passed 100% (26/26 SHA-256-locked test suites, 0 tool errors).

| Combined 2-Project Metric (`P1 + P2`, ~3,500–3,700 LOC) | Baseline (Built-in) | **MemIR-MCP** | Delta |
|---|---:|---:|---:|
| Test Pass Rate / Tool Errors | `100%` (26/26), `0` err | **`100%` (26/26), `0` err** | Parity |
| Active Wall-Clock Time | `1,052.0 s` (17m 32s) | **`886.0 s`** (14m 46s) | **`-166.0 s` (`-15.8%`, `1.19×`)** |
| LLM Turns | `29` | **`20`** | **`-9` (`-31.0%`)** |
| Work Tool Calls *(excl. subagent report)* | `50` (54 total) | **`16`** (20 total) | **`-34` (`-68.0%`)** |
| Fresh Input Tokens (`input_tokens`) | `195,125` | **`177,710`** | **`-17,415` (`-8.9%`)** |
| Cached Prompt Tokens (`cache_read_tokens`) | `1,570,942` | **`988,296`** | **`-582,646` (`-37.1%`)** |
| Output Tokens (`output_tokens`, thinking + code) | `108,192` | **`93,951`** | **`-14,241` (`-13.2%`)** |
| Total Tokens Processed (`in + cache + out`) | `1,874,259` | **`1,259,957`** | **`-614,302` (`-32.8%`)** |
| Effective Input (`fresh + 0.1×cache`) | `352,219` | **`276,540`** | **`-75,679` (`-21.5%`)** |
| Blended Quota Units (`1×in + 0.1×cache + 4×out`) | `784,987` | **`652,344`** | **`-132,643` (`-16.9%`)** |
| Ref. API-Equivalent Cost *($1.25 / $0.125 / $10 per 1M)* | `$1.522` | **`$1.285`** | **`-$0.237` (`-15.6%`)** |

### Per-Project & Per-Stage Breakdown

| Run | Stage | Wall (s) | Turns | Work Calls | Fresh In | Cache Read | Output Tok | Billable Eq |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| P1 Python (`TaskFlow`), Baseline | Stage 1 (Greenfield) | `295.0` | `8` | `14` | `65,475` | `315,228` | `33,951` | `232,802` |
| P1 Python (`TaskFlow`), Baseline | Stage 2 (v2 Upgrade) | `169.0` | `6` | `11` | `31,295` | `432,441` | `20,078` | `154,851` |
| P1 Python (`TaskFlow`), **MemIR-MCP** | Stage 1 (Greenfield) | **`217.0`** | **`5`** | **`4`** | **`58,146`** | **`152,135`** | **`28,335`** | **`186,700`** |
| P1 Python (`TaskFlow`), **MemIR-MCP** | Stage 2 (v2 Upgrade) | **`142.0`** | **`5`** | **`4`** | **`30,120`** | **`330,031`** | **`18,839`** | **`138,479`** |
| P2 Node.js (`LedgerLite`), Baseline | Stage 1 (Greenfield) | `369.0` | `9` | `15` | `69,508` | `371,256` | `39,046` | `262,818` |
| P2 Node.js (`LedgerLite`), Baseline | Stage 2 (v2 Upgrade) | `219.0` | `6` | `10` | `28,847` | `452,017` | `15,117` | `134,517` |
| P2 Node.js (`LedgerLite`), **MemIR-MCP** | Stage 1 (Greenfield) | **`289.0`** | **`5`** | **`4`** | **`62,652`** | **`160,624`** | **`31,762`** | **`205,762`** |
| P2 Node.js (`LedgerLite`), **MemIR-MCP** | Stage 2 (v2 Upgrade) | `238.0`\* | **`5`** | **`4`** | **`26,792`** | **`345,506`** | **`15,015`** | **`121,403`** |

*\*Note on P2 Stage 2 wall time (`238s` vs `219s`): MemIR-MCP used fewer turns (`5` vs `6`), fewer work calls (`4` vs `10`), and `-9.7%` less billable quota (`121k` vs `134k`), but hit `+35s` higher cloud queue latency on identical non-MCP steps (`read_file`: `49s` vs `34s`; `send_message`: `26s` vs `15s`).*

---

## 3. MemIR RepoMap & Compression Benchmarks

### 3a. 306-File (`10.77 MB`) Monorepo 4-Way Live Agent Benchmark (`gemini-4-hydrogen-tiered-high`)

Cold architecture impact and exact call-site audit on a 306-file monorepo across 4 isolated subagent arms (100% verified accuracy on all 4 arms):

| Arm (306-File, `10.77 MB` Monorepo) | Turns | Work Calls | Fresh In | Cache Read | Output Tok | Total Tokens | Billable Eq (`1x+0.1x+4x`) | Tool Payload |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Arm 1: Baseline (`read_file` + `Select-String`) | `7` | `9` | `39,815` | `154,169` | `4,738` | `198,722` | `74,184` | `26,208 B` |
| Arm 2: Unicode Box-Tree (`8.8 KB` flat truncation) | `9` | `14` | `78,876` | `162,854` | `3,999` | `245,729` | `111,157` | `40,587 B` |
| Arm 3: MemIR v1.0 *(early map without inline handoff)* | `9` | `13` | `41,858` | `193,350` | `4,020` | `239,228` | `77,273` | `41,317 B` |
| **Arm 4: MemIR v1.1** (`handoff` inline + `callers:`) | **`4` (`-42.9%`)** | **`2` (`-77.8%`)** | **`27,207` (`-31.7%`)** | **`59,979` (`-61.1%`)** | **`2,436` (`-48.6%`)** | **`89,622` (`-54.9%`)** | **`42,949` (`-42.1%` vs Base / `-61.4%` vs Uni)** | **`14,762 B` (`-43.7%`)** |

### 3b. Multi-Repo Extraction Speed & Zero-Spill Compression (`benchmarks/bench_memir.py`)

Includes `v1.4.0` measurements (with the `v1.3.3` in-RAM `(doc, by_id)` call-graph cache) on two real Python repositories, plus earlier `v1.1` multi-repo baselines:

| Repository | Scale (Files / Syms / Edges / Raw) | Cold Scan | Warm (RAM) | LOD 0 Output | Compression | Bytes vs Unicode |
|---|---|---:|---:|---:|---:|---:|
| **`NoesisVision/nasde-toolkit`** *(Python, OSS, v1.4.0)* | `94` files, `1,000` syms, `1,404` edges, `660.9 KB` | `785.4 ms` | **`3.5 ms`** | **`8,522 B`** (0 spill) | **`79.4×`** | `-6.3%` |
| **`MemIR-MCP`** *(Python, v1.4.0)* | `35` files, `629` syms, `1,156` edges, `1,082.6 KB` | `1,042.5 ms` | **`1.2 ms`** | **`8,648 B`** (0 spill) | **`128.2×`** | `-6.1%` |
| **TaskFlow API** *(Python, v1.1)* | `10` files, `89` syms, `213` edges, `74.5 KB` | `172.3 ms` | `81.8 ms` | **`8,623 B`** (0 spill) | **`8.8×`** | `-5.5%` |
| **LedgerLite** *(Node.js ESM, v1.1)* | `11` files, `70` syms, `64` edges, `69.7 KB` | `96.4 ms` | `77.0 ms` | **`6,980 B`** (0 spill) | **`10.2×`** | `-10.4%` |
| **Production Monorepo** *(Luau, v1.1)* | `306` files, `5,619` syms, `13,072+` edges, `10.77 MB` | `973.8 ms` | `141.5 ms` | **`8,588 B`** (0 spill) | **`1,283.7×`** | `-9.1%` |

### 3c. Real Gemini Tokenizer Probe, Small-Repo Run & Routing Threshold

- **Real Gemini Host Tokenizer (183 identical semantic lines):**
  - Unicode Box-Tree (`├─`, `└─`, `│`, `←`, `→`): `24,055 B` -> `8,564` real Gemini tokens.
  - MemIR Pure ASCII (`F`, `fn`, `<`, `>`): `21,464 B` (`-10.8%` bytes) -> `8,385` real Gemini tokens (`-179` tokens, `-2.1%`).
  - Gemini's 256k SentencePiece already encodes common box chars compactly, so the main quota savings (`-42.1%` to `-61.4%`) come from LOD hot-node ranking, `callers:` / `impact:` lookups, and inline handoff bodies, while pure ASCII prevents Windows CP1252 mojibake and keeps the IR parseable.
- **Small 8-File Repo (`TaskFlow` Python API, 17/17 PASS, 0 errors):**
  - Baseline: `6` turns, `15` work calls, `54,828` in, `177,614` cache, `7,245` out, `101,569` billable eq, `77,061 B` payload.
  - Unified MemIR + `py_exec`: `6` turns, `10` work calls (`-33.3%`), `47,007` in (`-14.3%`), `152,906` cache (`-13.9%`), `6,118` out (`-15.6%`), `86,770` billable eq (`-14.6%`), `52,148 B` payload (`-32.3%`).
- **3-Stage Build + Cold Handoff (`PulseBoard`, 6-module SQLite+HTTP+CLI app, `flash`, 4/4 PASS):**
  - Stage 1 greenfield beat Baseline on every metric (`-27.4%` wall time `135s -> 98s`, `-28.6%` turns, `-63.6%` work calls `11 -> 4`, `-31.0%` cache, `-24.2%` total tokens, `-10.9%` billable eq).
  - Stage 3 cold handoff on a 6-file repo showed why routing rules reserve `cm_read(op="map")` for repos with `>= 15` files and keep whole-file reads of tiny repos on parallel built-in file reads.

---

## 4. Live A/B Agent Transcript Benchmark (`flash-lite` vs `flash`, 12 Runs)

Measured from Antigravity `transcript_full.jsonl` telemetry across 3 end-to-end tasks (multi-search on a 3,247-line file, 147-file mega-diff + signatures, 3-file edit + `.venv` verification):

| Model Tier | Mode | Accuracy | Tool Calls | Tool Errors | Wall Time | Tool Payload | Recommended Mode |
|---|---|---:|---:|---:|---:|---:|---|
| `gemini-3.5-flash-lite` | Baseline vs **MemIR-MCP** | 100% vs 77.1% *(shortcut risk on `py_exec`)* | 24 -> **7 (-71%)** | 9 -> **0** | 86s -> **35s (2.46×)** | 28 KB -> **13.7 KB (-52%)** | **`--readonly` (`cm_read`)** |
| `gemini-4-hydrogen` (`flash`) | Baseline vs **MemIR-MCP** | **100.0%** vs **100.0%** | 21 -> **16 (-24%)** | **0** -> **0** | 83s -> **82s** *(T1 -33%)* | 128 KB -> **70 KB (-45%)** | **`--split` (`cm_read` + `py_exec`)** |

---

## 5. Real Production Monorepo Micro-Benchmark (100% Read-Only)

Measured on a 455-file workspace (top 10 `.luau` files totaling `1,900.6 KB`, `147` modified files / `+50,091 -14,944` lines, project `.venv` with `PIL` + `anyio`):

| Real-World Scenario | Legacy Prototype | Early `0.x` | **MemIR-MCP** | `agy-fast v0.3.4` (Node) |
|---|---:|---:|---:|---:|
| 4-query search (regex + count + fuzzy + `git status`) | `5,523.9 ms` *(47× slower)* | `806.1 ms` (`6,030 B`) | **`117.4 ms` (`4,571 B`)** | `164.9 ms` (`8,423 B`) |
| Outline top 10 `.luau` files (`1.90 MB`) | No | `71.9 ms` (`181` sym) | **`75.7 ms` (`7,477 B`)** | `136.3 ms` (`8,409 B`) |
| Read 4 slices across 4 large `.luau` files | No | — | `19.1 ms` (`6,324 B`) | **`8.6 ms`** (`8,450 B`) |
| 147-file mega `git diff HEAD` (`+50K/-15K` lines) | Spills | `175.9 ms` (`43/144`) | **`473.0 ms` (`144/144` = 100%)**<br>**`355.8 ms` (`stat_only`, 100%)** | `411.1 ms` (`5/144`) |
| Import `PIL, anyio` inside project `.venv` | Fail | Fail | **PASS (`272.4 ms` auto-`.venv`)** | Fail |
| `SessionStart` hook (`195` dirty entries + eager-risk) | No | `163.2 ms` (`1,500 B`) | `165.4 ms` (`1,500 B`) | **`150.1 ms`** (`1,490 B`) |
| Dry-run edit on `417 KB` Luau + duplicate diagnostics | No | No context | **`56.6 ms`** dry-run / **`51.4 ms`** inline `±1` ctx | No context |

---

## 6. Reproducible Synthetic Micro-Benchmark & Fixed Prompt Overhead

Measured on a synthetic repo (`155` source files + `600` `.gitignore`d noise files + `28 KB` `package-lock.json` diff + isolated `.venv`):

| Synthetic Scenario | Legacy Prototype | Early `0.x` | **MemIR-MCP** | `agy-fast v0.3.4` (Node) |
|---|---:|---:|---:|---:|
| Tool schema (`tools/list` JSON bytes) | 2 / `1,241 B` | 2 / `1,438 B` | **3 / `2,866 B`** (`749` `o200k` tok; `--readonly` `1,238 B` / `348` tok) | 5 / `5,222 B` |
| MCP Cold Start (`initialize` + `tools/list`) | `113.5 ms` | `115.6 ms` | **`83.7 ms`** (Python) / `135 ms` (`probe-standalone.mjs`) | `78.4 ms` |
| 4-query search (600 `.gitignore`d noise files) | `133.0 ms` *(leaks)* | `92.0 ms` | **`81.4 ms`** | `73.7 ms` |
| 5-file 10-hunk atomic edit + inline `verify` | Unsafe | `103.9 ms` | **`97.8 ms`** | `149.1 ms` |
| Indent-shifted edit auto-recovery + `undo_edits()` | No | No | **Yes (`8.5 ms`)** | No |
| 4 concurrent checks (3 pass + 1 ANSI fail) | `1,289.1 ms` | `392.3 ms` | **`394.4 ms`** (3.27×) | `412.1 ms` |
| Dual 8 KB `stdout` + 8 KB `stderr` inline bytes | `16,023 B` *(spills)* | `16,023 B` *(spills)* | **`8,637 B`** (0 spill) | N/A |
| Reset RAM + run fresh code | 2 MCP calls | 2 MCP calls | **1 MCP call (`reset=True`)** | N/A |

### Fixed Prompt Overhead

- **MCP schemas (`v1.4.0`):** `2,866 B` (`749` `o200k_base` tokens) in `--split`; `1,238 B` (`348` tokens) in `--readonly`; `0 B` eager budget when configured in Antigravity `lazy` mode. Standalone `memir/server.py` is `2,035 B` (`514` tokens).
- **Routing rules:** `plugin/rules/AGENTS.md` is `~5.9 KB`; host-specific rules generated by `install_agents.py` are `~1.5–2.6 KB`.
- **`SessionStart` snapshot:** `<= 1.5 KB` injected once per session (and `<= 1.5 KB` once after `/compact`).

---

## Reproduce Independently

### 1. Zero-dependency local kit (`benchmarks/repro_agent_bench.py`)

```bash
# Generate a deterministic polyglot fixture (6 direct callers + 1 dynamic-dispatch edge case + unittest)
python -u benchmarks/repro_agent_bench.py generate-fixture ./repro_fixture --modules 48

# Measure MemIR cold/warm latency, LOD 0 compression, callers, and handoff on the fixture or any repo
python -u benchmarks/repro_agent_bench.py run-local ./repro_fixture --target compute_invoice_total

# Score any two Baseline vs Candidate JSONL agent transcripts
python -u benchmarks/repro_agent_bench.py score-transcripts baseline.jsonl candidate.jsonl
```

### 2. Independent `tools/list` protocol probe (`mcp-token-benchmark`)

```bash
git clone https://github.com/q33123302/mcp-token-benchmark.git
node mcp-token-benchmark/probe-standalone.mjs python -u server.py
node mcp-token-benchmark/probe-standalone.mjs --env=CODEMODE_MODE=readonly python -u server.py
node mcp-token-benchmark/probe-standalone.mjs python -u memir/server.py
```

### 3. Containerized A/B evals (`nasde-toolkit` and `deep-swe`)

For multi-trial Docker A/B runs with your own Claude Code or Codex credentials:

- **Commit-history A/B with [`NoesisVision/nasde-toolkit`](https://github.com/NoesisVision/nasde-toolkit):**
  ```bash
  uv tool install git+https://github.com/NoesisVision/nasde-toolkit.git@v0.3.0 --python 3.12
  nasde run --all-variants -C /path/to/your-nasde-project
  ```
  Bake `server.py`, `worker.py`, `cm_helpers.py`, and `memir/` into `/opt/memir-mcp` inside the task Dockerfile, keep a clean `baseline` variant without MCP, and register `[mcp_servers.code-mode]` (or `.mcp.json`) only on the `memir-mcp` variant.
- **Polyglot SWE benchmark with [`datacurve-ai/deep-swe`](https://github.com/datacurve-ai/deep-swe) and `datacurve-pier`:**
  ```bash
  git clone https://github.com/datacurve-ai/deep-swe.git
  uv tool install datacurve-pier
  pier run -p deep-swe/tasks --agent claude-code --n-tasks 10 --sample-seed 0
  ```
  *Platform note:* Run `pier` on Linux or macOS (or inside WSL2 with Docker Desktop WSL Integration enabled). `datacurve-pier 0.3.1` writes `start-squid.sh` with CRLF line endings on native Windows, which causes its Linux `pier-egress-proxy` container to exit on startup.
