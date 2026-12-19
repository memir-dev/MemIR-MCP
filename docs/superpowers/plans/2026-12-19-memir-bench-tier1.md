# MemIR-Bench Tier 1 + Tier 2 Prep/Pilot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A reproducible, one-command benchmark (`python -m benchmarks.memir_bench ...`) that measures MemIR-MCP v1.4.3 against an emulated built-in toolset (Tier 1), plus a committed 20-task agent A/B suite with proven graders and a 2-task pilot (Tier 2).

**Architecture:** `benchmarks/memir_bench/` is a stdlib-first Python package. Tier 1 drives the real `server.py` from a clean clone of tag `v1.4.3` over newline-delimited JSON-RPC stdio, runs a committed query set against three pinned public repos, and compares each MemIR response to a documented baseline policy executed by a pure-Python emulation of Antigravity built-ins (`read_file` caps 800 lines / 46,080 bytes, rg-style grep, list_dir). Results are JSONL + `environment.json`; `report` renders Markdown + SVG/PNG charts. Tier 2 ships tasks (setup patch, prompt, hidden tests, reference patch), a grader verifier, a `run_workflow` script and a transcript parser.

**Tech Stack:** Python 3.12, git, `tiktoken` (o200k_base, cl100k_base), `jedi` (ground truth), `matplotlib` (charts), `pytest` (harness tests), optional `mcp` (one cross-check test).

**Spec:** `docs/superpowers/specs/2026-12-19-memir-bench-design.md` (Rev 2 block overrides).

## Global Constraints

- MemIR under test = `benchmarks/memir_bench/.cache/memir` cloned from `https://github.com/memir-dev/MemIR-MCP` tag `v1.4.3` (commit `253a5f0a34afeb44bc9090d31f25622e9aeb8278`). Never import or launch the live checkout files.
- Never modify `server.py`, `worker.py`, `cm_helpers.py`, `session_start.py`, `context_guard.py`, `memir/**`, `plugin/**`, `tests/**`.
- Corpus pins: `psf/requests` `v2.34.2`, `pallets/flask` `3.1.3`, `django/django` `5.2.20` (latest stable / latest 5.2 LTS on 2026-12-19).
- Baseline `read_file` cap: 800 lines **and** 46,080 bytes per call.
- MemIR inline caps are whatever v1.4.3 enforces (8,800 B default, 24,000 B slices) — not re-implemented.
- Committed artifacts contain no absolute user paths (normalized to `<REPO>`, `<HOME>`, `<CACHE>`); `python -m benchmarks.memir_bench check-paths` enforces it (CI).
- Tokens are tiktoken proxies (disclosed); Tier 2 uses real `input_tokens`/`cache_read_tokens`/`output_tokens` from `transcript_full.jsonl` when present; quota formula `1×in + 0.1×cache + 4×out`.
- Windows PowerShell 5.1 host; harness must also run on ubuntu-latest (CI).

## Review Focus

1. MemIR output containing the absolute corpus path makes byte counts machine-dependent → all cost metrics are computed on path-normalized text (`<REPO>`), raw bytes kept alongside. Test: `test_normalize_paths_counts_bytes_after_scrub`.
2. `rg` present vs absent changes MemIR search output → `environment.json` records rg path/version; report prints it. Test: `test_environment_records_rg`.
3. A cheaper answer that is incomplete must count as a failure, never a win → context-cost tables only over queries both arms passed. Test: `test_cost_table_excludes_failed_pairs`.
4. Files > 800 lines or > 46,080 bytes need multiple baseline `read_file` calls → emulator pages and counts calls. Test: `test_read_file_pages_large_file`.
5. Server crash / timeout mid-run must not silently drop a query → recorded as `error` (counts as fail), run continues. Test: `test_client_timeout_records_error`.

---

### Task 1: Package skeleton, pinned fetch, environment capture

**Files:** Create `benchmarks/memir_bench/{__init__,__main__,cli,paths,fetch,envinfo,scrub}.py`, `benchmarks/memir_bench/corpus/manifest.json`, `benchmarks/memir_bench/tests/test_scrub.py`, `benchmarks/memir_bench/requirements.txt` (pinned); append `.gitignore`.

**Interfaces — Produces:** `paths.CACHE`, `paths.MEMIR_DIR`, `paths.corpus_dir(name) -> Path`; `fetch.fetch_all(memir_src: str|None) -> dict`; `envinfo.collect(server_env: dict) -> dict` (MemIR file SHA-256 of `server.py`, `cm_helpers.py`, `worker.py`, `memir/*.py` + compare to tag, `CODEMODE_*` env, CPU/RAM/OS/Python, rg path/version, corpus SHAs); `scrub.normalize(text: str, roots: dict[str,str]) -> str`; `scrub.scan_tree(paths) -> list[str]` (violations).

- [ ] Tests first: `normalize("C:\\x\\corpus\\flask\\a.py", {"<REPO>": "C:\\x\\corpus\\flask"}) == "<REPO>/a.py"` (both slash styles, case-insensitive on Windows); `scan_tree` flags `C:\Users\<name>` and `/home/<name>` and `/Users/<name>`; passes on `<HOME>`.
- [ ] Implement; `fetch` clones with `--depth 60` (django `--depth 20`) at the pinned tag, resolves commit SHA, verifies against manifest SHA, idempotent when clone exists.
- [ ] Commit `bench: package skeleton, pinned fetch, env capture, path scrub`.

### Task 2: Baseline built-in emulator + MCP stdio client

**Files:** `benchmarks/memir_bench/{baseline,client}.py`, tests `test_baseline.py`, `test_client.py`.

**Interfaces — Produces:** `baseline.Tools(root)` with `read_file(rel, start=None, end=None) -> str` (Antigravity format: `Showing lines a-b of N\n` + `n: text` lines; stops at 800 lines or 46,080 bytes, whichever first, and reports truncation), `read_file_all(rel) -> list[str]` (pages until EOF), `grep(pattern, regex=True, glob=None) -> str` (`path:line:text`, sorted, git-tracked files only), `list_dir(rel) -> str`, `edit_file(rel, old, new) -> str`, `run(cmd) -> str`; every call appended to `Tools.calls` as `{"tool","args","bytes"}`. `client.MemIRServer(memir_dir, workspace, env, timeout=120)` context manager with `call(tool, args) -> CallResult(text, is_error, ms)`; `list_tools() -> list`; `restart()`.

- [ ] Tests first: 900-line file → `read_file` returns lines 1-800 and `read_file_all` makes 2 calls; 300 lines × 200 bytes → byte cap hits first; grep finds word hits sorted; client against a fake echo server script returns parsed text; timeout yields `is_error=True, text startswith "TIMEOUT"`.
- [ ] Ruling: raw JSON-RPC client instead of the `mcp` SDK for timing fidelity (no anyio loop overhead); one test cross-checks `tools/list` bytes identical via `mcp` SDK when installed.
- [ ] Commit `bench: built-in emulator and stdio client`.

### Task 3: Ground truth (jedi), queries, checkers

**Files:** `benchmarks/memir_bench/{symbols,groundtruth,querygen,checkers}.py`, `benchmarks/memir_bench/queries/<repo>.jsonl`, `benchmarks/memir_bench/ground_truth/<repo>.jsonl`, tests `test_checkers.py`, `test_metrics.py`.

**Interfaces — Produces:** `symbols.index(root) -> list[Sym(file, qualname, name, kind, start, end, is_method)]` (stdlib `ast`, independent of MemIR); `groundtruth.callers(root, sym) -> set[(file, enclosing_qualname)]` (jedi `get_references(scope="project")`, keep references followed by `(`, exclude definitions/imports); `groundtruth.impact(root, sym) -> set[file]` (files with callers ≤2 hops, plus test files referencing any closure symbol — written in `docs/benchmarks/methodology.md` before looking at MemIR's impact code); `querygen.generate(repo, seed=20261219) -> list[Query]` (≈40/repo: outline 8, slice 8, search 8 [5 identifier `files`, 2 regex, 1 glob], callers 6 [2 per fan-in tertile], impact 4, map 3, diff 3); `checkers.check(query, text) -> (bool, detail)`; `metrics.prf(pred:set, gold:set) -> (p, r, f1)`.

Checker rules (also in methodology): outline = every top-level def/class name appears on a line containing its start line number; slice = every non-blank stripped source line of the body appears; search = every expected rel path appears; callers = every gold caller file appears; impact = every gold file appears; map = every direct-child module basename appears and ≥50% of its public top-level names; diff = every changed file path appears.

- [ ] Tests first: `prf({1,2},{2,3}) == (0.5,0.5,0.5)`, `prf(set(),set()) == (1,1,1)`; slice checker fails when last body line missing; outline checker fails when line number absent.
- [ ] Generate queries + ground truth, commit with generation seed.
- [ ] Commit `bench: ground truth, seeded query set, answer checkers`.

### Task 4: Tier 1 runner (context cost, latency, accuracy, edit helpers, session replay)

**Files:** `benchmarks/memir_bench/{policies,tier1}.py`, `docs/benchmarks/baseline-policies.md`, test `test_tier1_smoke.py`.

**Interfaces — Consumes:** Tasks 1–3. **Produces:** `tier1.run(repos, quick=False, out_dir) -> Path` writing `results/<run-id>/{queries.jsonl, latency.jsonl, accuracy.jsonl, edits.jsonl, replay.jsonl, environment.json}`; each query row: `{qid, repo, type, arm, calls, bytes_raw, bytes_norm, tok_o200k, tok_cl100k, pass, detail}`.

Policies: MemIR arm = the single `cm_read` (or `py_exec` for edits) call AGENTS.md prescribes; baseline arm = fixed grep/read_file sequence per type (in `baseline-policies.md`). Fresh server process per query? No — **fresh session key** per query (spec R2) is achieved by restarting dedup state: one server per (repo, query) is too slow on Django, so the runner sends each query with a distinct `CODEMODE_COMPACT_EPOCH_FILE`-independent key: Ruling — restart the server between queries whose output ≥1,500 B could dedup (i.e. every query; restart costs ~150 ms), which guarantees no dedup. Latency: cold ×3 (new process + deleted `.memir/` + temp epoch file), warm ×10 in one process; median/p90/min. Accuracy: callers P/R/F1 for MemIR and grep-baseline vs jedi on 60 stratified symbols (20/repo), by fan-in bucket; impact secondary. Edits: 3 files / 5 hunks + verify, and a failing-hunk atomicity probe, on a temp copy of requests.

- [ ] Smoke test first: runs `--quick` on a 3-file fixture repo and asserts every row has `pass` boolean and `bytes_norm > 0`.
- [ ] Commit `bench: tier1 runner and baseline policies`.

### Task 5: Report, charts, reproducibility proof, CI, docs

**Files:** `benchmarks/memir_bench/{report,repro}.py`, `.github/workflows/bench-tier1.yml`, `docs/benchmarks/{methodology,limitations}.md`.

**Interfaces — Produces:** `report.render(run_dir) -> Path(report.md)` with four metric families, wins **and losses** in the same tables, environment + hashes; charts `cost.svg/png`, `latency.svg/png`. `repro.compare(run_a, run_b) -> dict` diffing all non-latency fields (must be empty).

- [ ] Test first: `test_report_lists_losses` (synthetic rows where MemIR costs more must appear with a `LOSS` marker).
- [ ] Run Tier 1 twice, run `repro`, commit both runs + diff output.
- [ ] Commit `bench: report, charts, repro diff, CI`.

### Task 6: Tier 2 suite, grader proof, workflow + transcript parser, pilot

**Files:** `benchmarks/memir_bench/tier2/{__init__,prepare,verify,grade,transcripts,workflow}.py`, `benchmarks/memir_bench/tasks/<id>/{task.json,prompt.md,setup.patch,reference.patch,hidden_tests/}`.

Mix (spec §7.1): 8 bugfix (injected mutation), 5 feature, 4 refactor/rename (+ static "old symbol gone" check), 3 understanding (exact-answer). Repos: requests 8, flask 7, django 5 (django hidden tests import `django.utils.*` without settings). Caps (builder's call): 40 tool calls, 15 min wall per trial, identical both arms, enforced post-hoc.

- [ ] `verify` applies setup → grader must FAIL; applies reference → grader must PASS; all 20 scripted (`python -m benchmarks.memir_bench tier2 verify`).
- [ ] `transcripts.parse(path) -> Trial` (tool calls, tool names, tool-output bytes, real token fields, wall time, contamination flag).
- [ ] Pilot: 2 tasks × 1 trial × 2 arms via `run_workflow`; grade; contamination audit; projected 120-trial cost vs BENCHMARKS.md §2 per-trial cost.
- [ ] Commit `bench: tier2 suite, graders, workflow, pilot results`.

### Task 7: BENCHMARKS.md rewrite (last)

Tier 1 results lead; Tier 2 "pending full run" with pilot numbers; old sections verbatim under "Historical / author-run results".

## Judgment calls (builder's, per spec §11)

- Corpus tags above; clone depth 60/60/20 so `diff` queries can use in-history ranges.
- Cost metrics on path-normalized text; o200k + cl100k proxies.
- Baseline grep output is uncapped (rg semantics); baseline `run_command` output uncapped. Both favor completeness of the baseline; disclosed.
- Fan-in buckets = tertiles of jedi caller-count among candidate symbols with ≥1 caller.
- Ledger lives at `.memir/tasks/bench-builder.out.md` (brief) instead of `.superpowers/sdd/`.
