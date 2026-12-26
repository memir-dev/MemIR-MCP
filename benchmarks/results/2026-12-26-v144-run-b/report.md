# MemIR-Bench Tier 1 report — run `2026-12-26-v144-run-b`

- **System under test:** MemIR-MCP `v1.4.3` (commit `cb50e09abb24`), mode `split (plugin default)`; `server.py` sha256 `683860b5d8c587b5…` (all hashes in `environment.json`).
- **Query set:** `original` · **Corpus:** django `54df3f09f880`, flask `22d924701a6a`, requests `6e83187b8feb`
- **Machine:** Windows-11-10.0.26300-SP0 · 16 logical CPUs · 23.3 GB RAM · Python 3.12.10 · rg found by MemIR: True ripgrep 13.0.0 (rev af6b6c543b)
- **Tokens** are `tiktoken` proxies (`o200k_base`, `cl100k_base`), not Gemini's tokenizer. Bytes are counted on path-normalized text.
- Method: [`docs/benchmarks/methodology.md`](../../../docs/benchmarks/methodology.md) · baseline policies: [`docs/benchmarks/baseline-policies.md`](../../../docs/benchmarks/baseline-policies.md)

## 1. Answer completeness (every query has a checker)

| Query type | n | MemIR pass | Baseline pass |
|---|---:|---:|---:|
| outline | 24 | 24/24 | 24/24 |
| slice | 24 | 24/24 | 24/24 |
| search_files | 15 | 15/15 | 15/15 |
| search_regex | 6 | 6/6 | 6/6 |
| search_glob | 3 | 3/3 | 3/3 |
| callers | 18 | 18/18 | 18/18 |
| impact | 12 | 12/12 | 12/12 |
| map | 9 | 8/9 | 9/9 |
| diff | 9 | 7/9 | 9/9 |
| ALL | 120 | 117/120 | 120/120 |

Failed answers (a cheaper answer that fails its checker is a loss, not a win):

| Query | Arm | Why |
|---|---|---|
| flask-diff-02 | memir | missing 2/83: ['examples/javascript/{LICENSE.rst => LICENSE.txt}', 'examples/tutorial/{LICENSE.rst => LICENSE.txt}'] |
| flask-diff-03 | memir | ok; added lines missing 2/56 |
| flask-map-03 | memir | modules missing 0/23; public names 182/372 (49%) |

## 2. Context cost (only queries both arms answered correctly)

| Query type | n (both pass) | Baseline bytes | MemIR bytes | Baseline o200k | MemIR o200k | Baseline cl100k | MemIR cl100k | Baseline calls | MemIR calls | o200k ratio (base/MemIR) | Queries where MemIR cost more |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| outline | 24 | 437,056 | 28,965 | 110,755 | 8,882 | 110,285 | 8,884 | 28 | 24 | 12.47× | 0 |
| slice | 24 | 99,604 | 34,584 | 24,577 | 8,544 | 24,511 | 8,512 | 54 | 24 | 2.88× | 0 |
| search_files | 15 | 3,187 | 4,082 | 876 | 1,166 | 869 | 1,156 | 15 | 15 | 0.75× | **15 LOSS** |
| search_regex | 6 | 1,728 | 1,946 | 447 | 550 | 432 | 535 | 6 | 6 | 0.81× | **5 LOSS** |
| search_glob | 3 | 1,545 | 1,033 | 412 | 271 | 396 | 269 | 3 | 3 | 1.52× | **2 LOSS** |
| callers | 18 | 424,309 | 29,235 | 107,945 | 7,183 | 106,818 | 7,093 | 106 | 18 | 15.03× | 0 |
| impact | 12 | 238,422 | 10,548 | 63,117 | 2,770 | 62,387 | 2,751 | 101 | 12 | 22.79× | **1 LOSS** |
| map | 8 | 48,958 | 62,489 | 12,317 | 15,920 | 11,972 | 15,710 | 125 | 8 | 0.77× | **6 LOSS** |
| diff | 7 | 12,615 | 13,239 | 3,712 | 4,020 | 3,694 | 4,017 | 9 | 7 | 0.92× | **4 LOSS** |
| ALL | 117 | 1,267,424 | 186,121 | 324,158 | 49,306 | 321,364 | 48,927 | 447 | 117 | 6.57× | **33 LOSS** |

![context cost](cost.png)

Per-query LOSSES (MemIR ingested more bytes than the baseline on a query both answered):

| Query | MemIR bytes | Baseline bytes |
|---|---:|---:|
| django-diff-01 | 530 | 398 |
| django-diff-02 | 1,690 | 1,185 |
| django-map-02 | 8,657 | 5,692 |
| django-map-03 | 8,639 | 1,552 |
| django-search-01 | 325 | 273 |
| django-search-02 | 129 | 84 |
| django-search-03 | 1,324 | 1,149 |
| django-search-04 | 173 | 126 |
| django-search-05 | 108 | 59 |
| django-search-06 | 194 | 191 |
| django-search-07 | 100 | 71 |
| django-search-08 | 241 | 205 |
| flask-diff-01 | 750 | 493 |
| flask-map-01 | 8,657 | 6,127 |
| flask-map-02 | 8,440 | 746 |
| flask-search-01 | 117 | 50 |
| flask-search-02 | 102 | 57 |
| flask-search-03 | 90 | 43 |
| flask-search-04 | 792 | 720 |
| flask-search-05 | 267 | 218 |
| flask-search-07 | 690 | 466 |
| requests-diff-01 | 226 | 132 |
| requests-impact-03 | 345 | 220 |
| requests-map-02 | 8,653 | 6,117 |
| requests-map-03 | 2,171 | 237 |
| requests-search-01 | 113 | 60 |
| requests-search-02 | 158 | 113 |
| requests-search-03 | 152 | 97 |
| requests-search-04 | 93 | 48 |
| requests-search-05 | 139 | 90 |
| requests-search-06 | 104 | 77 |
| requests-search-07 | 202 | 192 |
| requests-search-08 | 239 | 201 |

## 3. Latency (MemIR `cm_read` over stdio)

Cold = new server process + deleted `.memir/` + fresh compact-epoch file (OS file cache not controlled). Warm = same process, repeated call; dedup cleared before each rep. Baseline latency is not compared: the emulated built-ins are local Python, not Antigravity's tools.

| Repo | Op | Cold median | Cold p90 | Cold min | Warm median | Warm p90 | Warm min | Server spawn (median) |
|---|---|---:|---:|---:|---:|---:|---:|---:|

## 4. Accuracy of `callers:` vs. jedi ground truth (macro-averaged per symbol, (file, enclosing function) level)

Ground truth = jedi references followed by `(` (see methodology). The grep oracle = `\bname\s*\(` with a perfect enclosing-function lookup. A symbol with no gold callers scores P=R=F1=1 only if nothing is predicted.

| Repo | Bucket | n | MemIR P | MemIR R | MemIR F1 | grep-oracle P | grep-oracle R | grep-oracle F1 | MemIR output truncated |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| django | low | 7 | 0.643 | 0.714 | 0.667 | 0.643 | 0.714 | 0.667 | 0/7 |
| django | medium | 7 | 0.229 | 0.286 | 0.254 | 0.202 | 0.286 | 0.236 | 0/7 |
| django | high | 6 | 0.017 | 0.500 | 0.032 | 0.011 | 0.500 | 0.022 | 2/6 |
| django | all | 20 | 0.310 | 0.500 | 0.332 | 0.299 | 0.500 | 0.322 | 2/20 |
| flask | low | 7 | 0.714 | 0.714 | 0.714 | 0.714 | 0.714 | 0.714 | 0/7 |
| flask | medium | 7 | 0.500 | 0.571 | 0.524 | 0.429 | 0.571 | 0.476 | 0/7 |
| flask | high | 6 | 0.431 | 1.000 | 0.523 | 0.425 | 1.000 | 0.515 | 0/6 |
| flask | all | 20 | 0.554 | 0.750 | 0.590 | 0.527 | 0.750 | 0.571 | 0/20 |
| requests | low | 7 | 0.857 | 0.857 | 0.857 | 0.857 | 0.857 | 0.857 | 0/7 |
| requests | medium | 7 | 0.857 | 1.000 | 0.900 | 0.821 | 1.000 | 0.880 | 0/7 |
| requests | high | 6 | 0.467 | 1.000 | 0.541 | 0.440 | 1.000 | 0.506 | 0/6 |
| requests | all | 20 | 0.740 | 0.950 | 0.777 | 0.720 | 0.950 | 0.760 | 0/20 |
| ALL | low | 21 | 0.738 | 0.762 | 0.746 | 0.738 | 0.762 | 0.746 | 0/21 |
| ALL | medium | 21 | 0.529 | 0.619 | 0.559 | 0.484 | 0.619 | 0.531 | 0/21 |
| ALL | high | 18 | 0.305 | 0.833 | 0.365 | 0.292 | 0.833 | 0.348 | 2/18 |
| ALL | all | 60 | 0.535 | 0.733 | 0.566 | 0.515 | 0.733 | 0.551 | 2/60 |

File-level (callers' files only): MemIR P 0.563 / R 0.733 / F1 0.594; grep oracle P 0.534 / R 0.733 / F1 0.571.

## 5. Edit helpers: `apply_edits` (1 call) vs. one `edit_file` per hunk + verify

| Scenario | Arm | Tool calls | Bytes back | o200k | Wall ms | Outcome |
|---|---|---:|---:|---:|---:|---|
| success | memir | 1 | 1,389 | 502 | 213 | all hunks applied |
| success | baseline | 6 | 621 | 195 | 117 | all hunks applied |
| atomicity | memir | 1 | 234 | 67 | 90 | rolled back (no file changed) |
| atomicity | baseline | 6 | 543 | 167 | 113 | PARTIAL: 3 file(s) modified |

Baseline wall time is local emulation (no model turn per call); in a real agent each extra call is also an extra model turn.

## 6. Session replay (10 `cm_read` calls, 4 repeats, one session)

Dedup on: 15,135 B / 4,261 o200k · dedup off: 20,972 B / 6,039 o200k. A deduped repeat returns a short stub; re-calling once more returns the full text (MemIR's documented 2nd-hit behavior).

## 7. Resident `tools/list` cost (re-measured on v1.4.3)

| Mode | Tools | Bytes | o200k | cl100k |
|---|---|---:|---:|---:|
| split | cm_read, py_exec, py_reset | 2,866 | 749 | 729 |
| readonly | cm_read | 1,238 | 348 | 339 |
| minimal | py_exec, py_reset | 1,629 | 403 | 393 |
