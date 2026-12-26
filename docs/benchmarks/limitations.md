# MemIR-Bench — Limitations & Caveats

This document discloses known methodological limitations and confounds in MemIR-Bench (Tier 1 and Tier 2). Every loss and caveat is kept visible alongside headline metrics rather than filtered out.

## 1. Tokenizer proxy in Tier 1 (`tiktoken` vs. real model tokenizers)

Tier 1 reports token counts using OpenAI's `tiktoken` (`o200k_base` and `cl100k_base`) as proxies, not Gemini's or Claude's native tokenizer. Byte counts on path-normalized UTF-8 text are reported alongside both token proxies so readers can apply any tokenizer they prefer. Tier 2 reads **actual** model token counts (`input_tokens`, `cache_read_tokens`, `output_tokens`) directly from Antigravity's `transcript_full.jsonl` logs.

## 2. OS file cache is not flushed on cold latency runs

Tier 1 "cold" latency runs spawn a fresh `server.py` stdio process, delete the target repo's `.memir/` cache directory, and point `CODEMODE_COMPACT_EPOCH_FILE` at an empty temp directory. However, the operating system page cache is **not** purged (doing so requires elevated privileges and is non-portable across Windows/macOS/Linux CI runners). Consequently, cold runs measure cold MemIR index build + server startup + warm OS page cache, not cold spinning-disk I/O. Machine specs and ripgrep (`rg`) availability are recorded in `environment.json`.

## 3. Static resolution limits (`jedi` ground truth & dynamic dispatch)

Tier 1 accuracy (G3) uses `jedi` (`Script.get_references(..., scope="project")`) as an independent static ground truth for direct callers, plus a 2-hop transitive closure for `impact:`. Like all static Python analyzers, `jedi` has blind spots:
- Dynamic dispatch (`getattr`, `globals()`, metaclass/descriptor hooks, Django signal/URL/middleware string wiring, Flask view/decorator registration) may be missed by `jedi` or misattributed.
- High-fan-in generic names (`get`, `send`, `request`, `delete`, etc.) trigger both MemIR's inline output cap (causing truncation) and name collisions across unrelated classes.
- To mitigate `jedi` errors, disagreements on the 60-symbol accuracy sample are hand-adjudicated in `benchmarks/memir_bench/ground_truth/adjudicated.jsonl` with a one-line justification per label; because the labels were authored by an AI agent during benchmark construction, they are committed publicly so readers can inspect or dispute any entry.

## 4. Emulated built-ins vs. real IDE tools (Tier 1)

Tier 1's baseline arm emulates Antigravity's built-in tools (`read_file`, `grep`, `glob`, `list_dir`, `edit_file`, `run_command`) in local Python with documented fixed policies (`docs/benchmarks/baseline-policies.md`).
- Baseline `read_file` text is counted unescaped without JSON envelope framing, and baseline `grep` has no output cap — both choices favor the baseline (especially on completeness, whereas MemIR enforces its real 8,800 B / 24,000 B inline caps via stdio).
- Because baseline tools are emulated in-process rather than routed through a real IDE agent loop, Tier 1 does **not** compare baseline latency against MemIR stdio latency; latency is reported for MemIR cold vs. warm only.

## 5. Startup-snapshot hook confound in Tier 2

In Antigravity, the installed `code-mode` plugin's `SessionStart` startup-snapshot hook cannot be selectively disabled for individual baseline subagent runs without mutating the user's global plugin configuration mid-benchmark. Both the MemIR arm and the baseline arm therefore receive the same startup context, while baseline agents are explicitly instructed not to invoke any `code-mode` tool or `cm_helpers.py`. Every baseline transcript is audited automatically; any run calling a `code-mode` tool or `cm_helpers.py` is flagged `CONTAMINATED` and excluded (with the contamination count reported).

## 6. Corpus selection & training-data contamination

The corpus consists of three popular public Python repositories (`psf/requests`, `pallets/flask`, `django/django`), all of which are certainly present in modern LLM pretraining corpora.
- **Mitigation:** Tier 2 bugfix, feature, and refactor tasks apply deterministic `setup.patch` mutations (injected bugs, newly specified behaviors, and newly introduced or renamed symbols) with hidden tests that did not exist upstream. Even so, model familiarity with the surrounding frameworks' architecture remains a background advantage in both arms equally.
- **Language coverage:** The core Tier 1 + Tier 2 corpus consists of three public Python repositories. `v1.4.4` adds a TypeScript Tier 1 suite on `honojs/hono` `v5.0.6` (`outline`, `slice`, `search` only; TS `callers:`/`impact:` remain out of scope) plus read-only aggregate latency/byte measurements on local polyglot repositories (no names/paths/snippets published). Other language parsers (Rust, Go, C++, etc.) do not yet have full public completeness ground truth.

## 7. Antigravity-only full reproduction for Tier 2

Tier 1 is fully reproducible on any Windows, macOS, or Linux machine (and verified in GitHub Actions `ubuntu-latest`) with a single command (`fetch` + `tier1`). Tier 2 end-to-end agent A/B trials depend on Antigravity's `run_workflow` orchestrator, native toolset, and `transcript_full.jsonl` format; readers outside Antigravity can inspect the full 20-task suite, setup/reference patches, hidden graders, and raw committed trial transcripts/summaries, and can adapt the tasks to other agent harnesses, but exact Tier 2 re-runs require Antigravity.
