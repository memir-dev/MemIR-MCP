# MemIR-Bench — Design

Date: 2026-12-19 · Target: MemIR-MCP v1.4.3 (`code-mode` plugin) · Status: **approved (rev 2)**

> **Rev 2 (supersedes conflicting text below).** The user maintains MemIR-MCP (`C:\Users\phattt\dev\code-mode-antigravity`, remote `memir-dev/MemIR-MCP`, HEAD = `v1.4.3`). The benchmark lives **inside that repo** at `benchmarks/memir_bench/` (package) with data under `benchmarks/memir_bench/{corpus,queries,ground_truth,tasks}` and results under `benchmarks/results/<run-id>/`. `BENCHMARKS.md` is rewritten so the new reproducible results lead; existing Sections 1–6 move under a "Historical / author-run results" heading, unchanged except for a note on how they were run. Reuse existing code where sound: `benchmarks/repro_agent_bench.py` (fixture with dynamic-dispatch case, transcript scoring), `benchmarks/bench_memir.py`, and the `mcp-token-benchmark` `tools/list` method (re-measure on v1.4.3). MemIR under test = the repo checkout at tag `v1.4.3` (Tier 1 launches its `server.py`), not the plugin copy. Tier 2 reports **real token counts** (`input_tokens`, `cache_read_tokens`, `output_tokens`) read from Antigravity `transcript_full.jsonl`, plus the BENCHMARKS.md quota formula (`1×in + 0.1×cache + 4×out`); tiktoken proxies remain for Tier 1. All work on local branch `bench/v2-reproducible`; nothing pushed without user sign-off. Budget (R6): user delegated the call — run the full 120 trials unless the pilot projects >2× the per-trial cost implied by BENCHMARKS.md §2; then cut trials 3→2 uniformly, decided before any full-run result is seen.

## 1. Intent

Publish a public, reproducible benchmark of MemIR-MCP to GitHub, in the style of a new-AI-model evaluation:
fixed task suite, pinned inputs, a baseline arm vs. a treatment arm, multiple trials, raw data committed, and a
report with headline numbers plus variance. Readers must be able to check every number in Tier 1 themselves and
understand exactly how Tier 2 was run.

## 2. Goals / Non-goals / Anti-goals

**Goals**
- G1 Context efficiency: bytes and tokens an agent must ingest to obtain the same information, MemIR vs. built-ins.
- G2 Latency: cold vs. warm cache, per op (`map`, `outline`, `slices`, `search`, `diff`, `map --callers`, impact) and per `py_exec` helper (`apply_edits`, `run_checks`).
- G3 Accuracy: precision / recall / F1 of `callers:` and `impact:` against an independent ground truth.
- G4 End-to-end agent A/B: pass@1, pass@3, tool calls, output tokens/bytes ingested, wall time — MemIR arm vs. baseline arm on identical tasks.
- One-command reproduction for Tier 1; documented procedure for Tier 2.

**Non-goals**
- Benchmarking other MCP servers or competing tools (may be added later; harness should not preclude it).
- Benchmarking Roblox/Blender or private repos.
- Measuring LLM model quality.

**Anti-goals (failure even if it "works")**
- Cherry-picked tasks or repos that flatter MemIR. Task suite and repo list are fixed *before* any Tier 2 run and committed with a timestamp; no task is dropped after seeing results (only for documented harness bugs, listed in the report).
- Hiding losses. Any metric where MemIR is worse is reported in the same table, same prominence.
- Unpinned inputs (floating repo HEADs, unpinned deps) that make numbers unreproducible.
- Leaking secrets, user paths, or private project data into committed artifacts (paths normalized to `<REPO>`).

## 3. Constraints

- Host: Windows, PowerShell 5.1, Python 3.12.10, git 2.56. Harness must also run on Linux/macOS (CI: GitHub Actions ubuntu-latest for Tier 1).
- MemIR is driven through its **real MCP stdio server** (`server.py`) via the official `mcp` Python client, so measured outputs include the real caps/truncation agents see. The CLI (`cm_helpers.py`) is used only as a cross-check.
- MemIR version is pinned by recording plugin `version` + SHA-256 of `server.py`, `cm_helpers.py`, `memir/*.py` in every result file. Readers install MemIR-MCP v1.4.3 from https://github.com/memir-dev/MemIR-MCP.
- Tier 2 runs on Antigravity via `run_workflow`; both arms use the **same model and effort**. The baseline arm cannot have MemIR physically removed, so it is instructed not to use `code-mode` tools and every transcript is audited; a run that calls any `code-mode` tool is marked `CONTAMINATED` and excluded (count reported).
- Quota: Tier 2 ≈ 20 tasks × 3 trials × 2 arms = 120 agent runs. Tier 2 does not start until the user approves after a 2-task pilot with a measured cost estimate.
- Publishing: nothing is pushed to GitHub without explicit user authorization; repo name/account/visibility are the user's call.

## 4. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| A | Two tiers in one repo: deterministic harness (G1–G3) + Antigravity agent A/B (G4) | Tier 2 only fully reproducible by Antigravity users (disclosed) | **Chosen by user** |
| B | Deterministic tier only | Cheap and fully reproducible, but no "agents succeed more" claim | Rejected: weak headline |
| C | SWE-bench Lite subset via external agent harness | Familiar to readers, but needs Docker + external API budget; measures the harness more than MemIR | Rejected: cost/scope |

Delivery order: build & publish Tier 1 first; run Tier 2 after pilot cost approval.

## 5. Corpus (pinned)

Three public Python repos, cloned at fixed commit SHAs recorded in `corpus/manifest.json`:
- Small: `psf/requests` (~40 py files)
- Medium: `pallets/flask` (~80 py files)
- Large: `django/django` (~2.7k py files) — stresses map/impact scaling.

Builder picks the exact tagged release commits (latest stable tag at build time) and records SHA + tag. Clones live in `corpus/.cache/` (gitignored); `bench fetch` recreates them.

## 6. Tier 1 — deterministic harness

### 6.1 Query set
A fixed, committed `queries/<repo>.jsonl` per repo. Each query is an *information need* with a programmatic
answer check, e.g.:
- `outline`: "list all top-level functions/classes and their line ranges in file F"
- `slice`: "get the full body of symbol S"
- `search`: "find all files referencing identifier X" / regex / glob
- `callers`: "who calls S" ; `impact`: "what (incl. tests) is affected by changing S"
- `map`: "give a structural overview of package P"
- `diff`: "summarize changes between commit A and B"

~40 queries per repo (≈120 total), generated by a deterministic script (seeded selection of symbols stratified by
fan-in: low/medium/high) plus a hand-written set for `map`/`diff`. Generation script and seed are committed.

### 6.2 Arms
- **MemIR arm:** the single `cm_read` call (or minimal sequence) an agent following MemIR's own AGENTS.md rules would make.
- **Baseline arm:** an emulation of Antigravity built-ins with their real limits: `read_file` (≤800 lines / 46,080 bytes per call, line ranges allowed), `grep`-style search (ripgrep semantics, path+line+match output), directory listing. The baseline strategy for each query type is a fixed, documented, *reasonable* policy (e.g. slice = grep for `def S` then `read_file` the line range; callers = grep identifier then read each hit's enclosing lines). Policies are written down in `docs/baseline-policies.md` and reviewed for fairness — the baseline must not be a strawman.

### 6.3 Metrics
- **Context cost:** total bytes returned to the agent, and tokens via `tiktoken` `o200k_base` and `cl100k_base` (proxy; disclosed as such), plus call count.
- **Answer completeness:** each query has a checker; a response that is cheaper but fails the checker counts as a failure, not a win. Report context cost only over queries both arms answered correctly, plus separate success rates.
- **Latency:** wall-clock per call, N=10 warm repetitions + cold runs (cold = MemIR cache dir deleted and fresh server process). Report median, p90, and min. Machine specs recorded.
- **Accuracy (G3):** ground truth for `callers`/`impact` = `jedi` `get_references` over the pinned repo, adjudicated: for a stratified sample of 60 symbols, disagreements between MemIR and jedi are hand-labeled and the labels committed (`ground_truth/adjudicated.jsonl`). Report P/R/F1 vs. raw jedi and vs. adjudicated truth, broken down by fan-in bucket and by dynamic-dispatch cases.
- **Edit helpers:** `apply_edits` (multi-hunk, multi-file, with `verify`) vs. baseline sequence of single edits + separate test run: calls, bytes, latency, atomicity on failure (inject a failing hunk; check rollback).

## 7. Tier 2 — agent A/B

### 7.1 Tasks
20 tasks over the three repos, fixed and committed before any run:
- 8 bug fixes: deterministic injected bug (mutation) + hidden failing test.
- 5 small features: spec + hidden tests.
- 4 cross-file refactors/renames: hidden tests + a static check (no old symbol remains).
- 3 code-understanding questions: exact-answer scoring (e.g. "list every caller of X").

Injected bugs and new features reduce training-data contamination (popular repos are in training sets — disclosed).
Each task has: `prompt.md`, `setup` (patch applied to pinned repo), `hidden_tests/`, `grade` command, difficulty tag.

### 7.2 Runs
- Each trial runs in a fresh copy of the repo at the task's setup state.
- Arm prompts are identical except for one tool-policy paragraph (MemIR arm: MemIR AGENTS.md rules; baseline: "do not use code-mode tools").
- 3 trials per task per arm, same model + effort, recorded with exact runtime model ID.
- Hard caps per trial: wall time and tool-call budget (builder sets, identical for both arms).
- Grading is automatic and blind to arm.

### 7.3 Metrics
pass@1 (mean over trials), pass@3, tool calls, tool-output bytes ingested (from transcripts; real token counts if the runtime exposes them), wall time. Report means with 95% bootstrap CIs and a paired per-task comparison (wins/ties/losses). Contaminated and errored runs counted and listed.

## 8. Repo layout & outputs

```
memir-bench/
  README.md              # headline table, method summary, how to reproduce, limitations
  bench/                 # Python package: fetch, tier1, tier2-prep, grade, report
  corpus/manifest.json
  queries/  ground_truth/  tasks/
  results/<run-id>/      # raw JSONL per call/trial + environment.json (committed)
  reports/<run-id>.md    # generated report + charts (PNG/SVG)
  docs/                  # methodology, baseline-policies, limitations, this spec
  .github/workflows/tier1.yml
```

Commands: `python -m bench fetch`, `python -m bench tier1 [--repo R] [--quick]`, `python -m bench report <run-id>`. Tier 2: `python -m bench tier2 prepare` emits per-trial workdirs + prompts; the Antigravity workflow script (committed in `bench/tier2/workflow.py`) runs them; `python -m bench tier2 grade`.

## 9. Acceptance criteria

1. `python -m bench fetch && python -m bench tier1` runs end-to-end on a clean machine with MemIR v1.4.3 installed, Windows and Ubuntu, producing a results dir and report.
2. Re-running Tier 1 reproduces context-cost and accuracy numbers exactly; latency within stated variance.
3. Every query has an answer checker; every Tier 2 task has a grader proven to fail on the setup state and pass on a reference solution.
4. Report shows all metrics for both arms, losses included, with environment + version hashes.
5. No absolute user paths, secrets, or private data in committed files (scripted check in CI).
6. Tier 2 pilot (2 tasks × 1 trial × 2 arms) completes with measured cost before the full run is approved.

## 10. Decided by user
- Purpose: public GitHub publication.
- Approach A (two tiers), Tier 1 first.
- All four metric families.
- Public reference repos for reproducibility.

## 11. Builder's calls (marked as such)
- Exact repo commits, query generation details, timeouts/caps, chart style, report wording.
- Choice of tokenizer proxies (o200k + cl100k) and bootstrap CI method.
- License for the bench repo (default MIT, matching MemIR) — confirm with user before publishing.

## 12. Resolutions from builder check

**R1 MemIR source (verified).** `github.com/memir-dev/MemIR-MCP` is public with tag `v1.4.3` (commit `253a5f0a…`). `bench fetch` clones that tag into `.cache/memir`; CI uses it. The harness records SHA-256 of the files it runs and compares to the tagged files; on mismatch with a local install it warns and records both. Published numbers come from the tagged copy.

**R2 Server settings (builder's call).** Pin the plugin's default production settings (whatever `hooks.json`/plugin defaults set; record every `CODEMODE_*` env var in `environment.json`). Tier 1 per-query numbers use a **fresh `cm_read` session per query** so dedup never fires; a separate "session replay" scenario runs a realistic query sequence in one session with dedup/guard on and reports it separately. **Cold** = new server process + deleted `.memir/` in the corpus repo + empty guard-state/compact-epoch dir (server pointed at a temp plugin-state dir) + OS file cache not controlled (disclosed). **Warm** = same process, cache populated, repeated query.

**R3 `run_workflow` facts (verified from docs; token note superseded by Rev 2).** Agents are defined with `agent(prompt, schema, model=tier, workspace=...)`; model is a tier (`inherit`/`flash`/`pro`) — use `inherit` for both arms and record the actual runtime model. No built-in wall-time or tool-call caps: caps are stated in the prompt and **enforced post-hoc** (a trial exceeding the cap is graded FAIL). Each agent exposes `conversation_id`; full transcripts are read from `<appDataDir>/brain/<id>/.system_generated/logs/transcript.jsonl` (+ `_full` for truncated fields) → tool-call counts, tool names (contamination audit), tool-output bytes, timestamps. Real token counts are not exposed; use bytes + tokenizer proxies (disclosed). Fresh workdir: harness pre-creates one directory per trial (`trials/<task>/<arm>/<n>/`, a git copy of the setup state) and passes its absolute path in the prompt; grading runs on that directory after the agent finishes, blind to arm. Run trials in small `parallel` batches with try/except so one failure doesn't cancel the batch.

**R4 Arm scope (builder's call).** MemIR arm = full MemIR toolset (`cm_read` + `py_exec`) **plus** the built-ins, following MemIR's AGENTS.md routing — that is how it is used in practice. Baseline = built-ins only (`read_file`, `edit_file`, `run_command`, grep/search). The startup-snapshot hook stays on in both arms (can't be removed) and is disclosed as a confound. Contamination = any `code-mode` tool call or `cm_helpers.py` invocation in a baseline transcript.

**R5 Ground truth (builder's call).** Primary accuracy metric is **direct callers** vs. jedi references (independent). `impact` ground truth = transitive closure (2 hops) over the jedi-derived call graph + tests = files under `tests/` that reference any symbol in the closure; this definition is written down independently in `docs/methodology.md` before looking at MemIR's implementation, and reported as secondary. The 60 adjudication labels are produced by the builder (agent), each with a one-line justification, committed publicly so readers can dispute them; the report says who labeled.

**R6 Budget / cut-off rule.** _Pending user answer._ Rule regardless of answer: any reduction is decided **after the pilot but before the full run**, applied uniformly (e.g. trials 3→2, or drop a whole repo), never per-task, and documented in the report.

**R7 Django (builder's call).** Use the latest Django LTS tag (5.2.x) — Python 3.12 compatible. Each corpus repo gets its own pinned venv (`.cache/venvs/<repo>`, lockfile committed) created by `bench fetch`; hidden tests run only the relevant test modules (not the full Django suite) on host Python 3.12.
