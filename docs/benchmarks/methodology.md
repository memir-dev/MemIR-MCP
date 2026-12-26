# MemIR-Bench methodology

Status: Tier 1 implemented and run; Tier 2 suite committed, pilot run only. Spec:
[`docs/superpowers/specs/2026-12-19-memir-bench-design.md`](../superpowers/specs/2026-12-19-memir-bench-design.md).

## What is measured

| Family | Question | How |
|---|---|---|
| Context cost (G1) | How many bytes / tokens must an agent ingest to get the same information? | Each query is answered twice: by the MemIR call an agent following MemIR's own `AGENTS.md` would make, and by a fixed baseline policy over emulated built-ins. Bytes are counted on path-normalized text; tokens are `tiktoken` `o200k_base` and `cl100k_base` **proxies** (not Gemini's tokenizer). |
| Completeness | Is the cheaper answer actually complete? | Every query has a programmatic checker (below). A response that fails its checker is a failure, never a win. Cost comparisons are reported **only over queries both arms answered correctly**; success rates are reported separately. |
| Latency (G2) | How fast is each MemIR op, cold vs warm? | Real `server.py` over stdio. Cold = new server process + deleted `.memir/` in the corpus repo + empty, isolated compact-epoch file; OS file cache **not** controlled. Warm = same process, repeated call (dedup cleared with `py_reset` before each rep so the full op runs). 3 cold + 10 warm per op per repo. Median, p90, min. |
| Accuracy (G3) | Are `callers:` results right? | Direct callers vs. an independent ground truth from `jedi` (below), P/R/F1 at file level and (file, enclosing function) level, per fan-in bucket. The same metric is computed for a "grep oracle" baseline so losses are visible. `impact:` is secondary. |
| Edit helpers | `apply_edits` vs. one-edit-at-a-time | 5 hunks / 3 files + a verify command, and an atomicity probe (5th hunk does not match). Calls, bytes, wall time, and whether files were left partially modified. |

Also recorded: resident `tools/list` schema cost per server mode (re-measured on v1.4.3), and a
"session replay" (10 calls in one session, 4 repeats) with dedup on vs. off.

## System under test

MemIR-MCP **v1.4.3**, cloned from `https://github.com/memir-dev/MemIR-MCP` at tag `v1.4.3`
(commit `253a5f0a34afeb44bc9090d31f25622e9aeb8278`) into `benchmarks/memir_bench/.cache/memir`.
The harness launches that clone's `server.py` with the plugin's default settings (split mode, no
sandbox). The only override is `CODEMODE_COMPACT_EPOCH_FILE`, pointed at a per-run temp file so
runs never read or write the user's live plugin state. SHA-256 (LF-normalized) of `server.py`,
`cm_helpers.py`, `worker.py`, `memir/*.py` and every `CODEMODE_*` variable are written to each
run's `environment.json`. Whether `rg` (ripgrep) was found by MemIR is recorded too, since MemIR's
`search` uses it when present.

## Corpus

Pinned in [`corpus/manifest.json`](../../benchmarks/memir_bench/corpus/manifest.json): `psf/requests`
v2.34.2 (37 `.py`), `pallets/flask` 3.1.3 (83 `.py`), `django/django` 5.2.20 (2,826 `.py`) — the latest
stable tags on 2026-12-19 (Django: latest 5.2 LTS). `fetch` verifies each clone's commit SHA.

## Query sets (original + anti-overfitting held-out)

- **Original set (`queries/`, `ground_truth/`):** `python -m benchmarks.memir_bench gen-queries` (seed `20261219`, 120 queries / 60 accuracy symbols).
- **Held-out-1 (`queries_heldout/`, `ground_truth_heldout/`):** `python -m benchmarks.memir_bench gen-queries --heldout` (seed `20261226`, 118 queries / 60 accuracy symbols), generated and committed with SHA-256 digests (`56832c8`) **before** any `v1.4.4` core fixes were authored or merged. Core authors never opened held-out files; category-level aggregate pass rates from Held-out-1 (never individual queries) informed a single Round 2 decision round.
- **Held-out-2 (`queries_heldout2/`, `ground_truth_heldout2/`):** `python -m benchmarks.memir_bench gen-queries --heldout2` (seed `20261227`, 120 queries / 60 accuracy symbols), generated **after** the final code freeze (`cb50e09`) so no author or decision round saw it before evaluation. `v1.4.4` reports all three sets side by side to measure generalization honestly.

### Methodology change (v1.4.4, D6 — `diff` grouped-stat expansion)

`git_diff_summary(stat_only=True)` emits directory-grouped lines (`  dir/ (n): file1(+a/-d), file2(bin)`) when >25 files change. In `v1.4.3`, `check_diff` looked only for contiguous `dir/file` substrings and marked complete grouped outputs as failures. Starting in `v1.4.4`, `check_diff` expands `dir/ (n): file(+a/-d|bin)` lines into `dir/file` tokens identically for **both** arms. On `2026-12-19-run-a` (`v1.4.3`), `requests-diff-02` and `django-diff-02` now pass while `flask-diff-02` still fails on 2 git rename records (`{LICENSE.rst => LICENSE.txt}`), moving the `v1.4.3` baseline from `95/120` (original checker) to `97/120` (updated checker). Both numbers are reported alongside `v1.4.4` so the methodology change never inflates the before/after delta.

### TypeScript Tier 1 extension (`ts_bench.py`)

Evaluates `outline`, `slice`, `search_files`, `search_regex`, and `search_glob` on one pinned public TypeScript repository (`honojs/hono` `v5.0.6`, commit `e0073a745421`, 24 deterministic queries in `queries_ts/hono.jsonl`). Ground truth uses the official TypeScript Compiler API via Node (`ts_symbols.mjs`), completely independent of MemIR. `callers:` / `impact:` for TypeScript are explicitly out of scope.

### Private-repository read-only aggregates (`private_bench.py`)

Measures `map`, `outline`, `slices`, and generic-keyword `search` latency and byte/token compression across local repositories passed at runtime via `--repo` (never hardcoded). Runs in strict `CODEMODE_MODE=readonly` with pre/post `.memir/` snapshots verifying 0 repo writes, and emits **only** anonymous aggregate IDs (`private-repo-01`, ...), counts, extension mixes, latency ms, and byte/token ratios — never repository names, file paths, symbol names, or code snippets.

Per Python repo (~40 queries):

| Type | n | Selection | Checker (pass iff…) |
|---|---:|---|---|
| `outline` | 8 | random source files with ≥3 top-level defs | every top-level def/class name appears on a line that also contains its start line number |
| `slice` | 8 | random functions/methods 5–150 lines | every non-blank (stripped) source line of the body appears |
| `search_files` | 5 | identifiers (len ≥6) present in 2–40 git-tracked files | every such file path appears |
| `search_regex` | 2 | `raise <SrcException>\(` and `\.<public_method>\(` | every matching `path:line` appears |
| `search_glob` | 1 | hand-picked glob | every matching path appears |
| `callers` | 6 | 2 per fan-in tertile from the accuracy sample (with ≥1 gold caller) | every gold caller file appears, and each non-module caller's function name appears |
| `impact` | 4 | first low/medium accuracy symbols with ≥1 caller | every gold impact file appears |
| `map` | 3 | hand-picked packages | every direct-child module basename appears and ≥50% of their public top-level names |
| `diff` | 3 | hand-picked revision ranges within the pinned clone depth (2 stat, 1 full) | every changed path appears (full diff: every added non-blank line too) |

Fan-in tertiles use a cheap, MemIR-independent count: lines matching `\bname\s*\(` (excluding
def/class lines) across all `.py` files.

## Ground truth (written before reading MemIR's `impact` implementation)

- **Direct callers of S** = every non-definition `jedi` reference to S (`Script.get_references`,
  `scope="project"`) whose next non-space character is `(`; each reference is mapped to
  `(file, enclosing function qualname)` with a stdlib-`ast` index, or `<module>` for module-level code.
- **Impact of S** = files containing a direct caller of S, plus files containing a direct caller of any
  hop-1 caller function (2 hops), plus test files (a `tests`/`test` path segment, or `test_*.py`) that
  mention S's own name as a word. (An earlier draft also name-matched hop-1 function names in test
  files; generic names such as `handle` matched dozens of unrelated tests, so that clause was dropped
  before any MemIR result was examined.)
- jedi is itself a static analyzer and misses some dynamic dispatch. Disagreements between MemIR and
  jedi on the 60-symbol accuracy sample are hand-labeled in `ground_truth/adjudicated.jsonl`
  (labeled by the benchmark builder — an AI agent — with a one-line justification each; readers may
  dispute any label). Results are reported against raw jedi and against the adjudicated truth.

## Context-cost accounting

- Baseline `read_file` text is counted **unescaped** (the real tool wraps it in JSON, which only adds
  bytes) — this favors the baseline.
- Absolute paths in tool output are normalized (`<REPO>`, `<CACHE>`, `<HOME>`) before counting so
  numbers do not depend on where the corpus was cloned. Raw bytes are kept as `bytes_raw`.
- Every query uses a distinct MemIR call, so cm_read's per-session dedup never fires in the per-query
  numbers (asserted by the runner). Dedup is measured separately in the session replay.

## Reproducibility

`fetch` + `tier1` rebuild everything from pinned inputs. A second run must reproduce every
context-cost, completeness and accuracy field exactly (`python -m benchmarks.memir_bench repro A B`);
latency is expected to vary.
