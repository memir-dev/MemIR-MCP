# MemIR-Bench Tier 1 report — run `2026-12-26-v144-heldout2`

- **System under test:** MemIR-MCP `v1.4.3` (commit `cb50e09abb24`), mode `split (plugin default)`; `server.py` sha256 `683860b5d8c587b5…` (all hashes in `environment.json`).
- **Query set:** `heldout2` · **Corpus:** django `54df3f09f880`, flask `22d924701a6a`, requests `6e83187b8feb`
- **Machine:** Windows-11-10.0.26300-SP0 · 16 logical CPUs · 23.3 GB RAM · Python 3.12.10 · rg found by MemIR: True ripgrep 13.0.0 (rev af6b6c543b)
- **Tokens** are `tiktoken` proxies (`o200k_base`, `cl100k_base`), not Gemini's tokenizer. Bytes are counted on path-normalized text.
- Method: [`docs/benchmarks/methodology.md`](../../../docs/benchmarks/methodology.md) · baseline policies: [`docs/benchmarks/baseline-policies.md`](../../../docs/benchmarks/baseline-policies.md)

## 1. Answer completeness (every query has a checker)

| Query type | n | MemIR pass | Baseline pass |
|---|---:|---:|---:|
| outline | 24 | 23/24 | 24/24 |
| slice | 24 | 24/24 | 24/24 |
| search_files | 15 | 15/15 | 15/15 |
| search_regex | 6 | 6/6 | 6/6 |
| search_glob | 3 | 3/3 | 3/3 |
| callers | 18 | 18/18 | 18/18 |
| impact | 12 | 10/12 | 10/12 |
| map | 9 | 8/9 | 9/9 |
| diff | 9 | 7/9 | 9/9 |
| ALL | 120 | 114/120 | 118/120 |

Failed answers (a cheaper answer that fails its checker is a loss, not a win):

| Query | Arm | Why |
|---|---|---|
| django-impact-03 | baseline | missing 2/3: ['django/db/migrations/state.py', 'tests/invalid_models_tests/test_models.py'] |
| requests-impact-04 | baseline | missing 1/2: ['tests/test_requests.py'] |
| django-impact-04 | memir | missing 4/5: ['tests/conditional_processing/tests.py', 'tests/conditional_processing/urls.py', 'tests/middleware/tests.py', 'tests/utils_tes |
| django-outline-06 | memir | missing 16/40: ['NullBooleanField@2308', 'PositiveIntegerRelDbTypeMixin@2335', 'PositiveBigIntegerField@2363', 'PositiveIntegerField@2378',  |
| flask-diff-02 | memir | missing 2/83: ['examples/javascript/{LICENSE.rst => LICENSE.txt}', 'examples/tutorial/{LICENSE.rst => LICENSE.txt}'] |
| flask-diff-03 | memir | ok; added lines missing 2/56 |
| flask-map-03 | memir | modules missing 0/23; public names 182/372 (49%) |
| requests-impact-02 | memir | missing 1/2: ['src/requests/auth.py'] |

## 2. Context cost (only queries both arms answered correctly)

| Query type | n (both pass) | Baseline bytes | MemIR bytes | Baseline o200k | MemIR o200k | Baseline cl100k | MemIR cl100k | Baseline calls | MemIR calls | o200k ratio (base/MemIR) | Queries where MemIR cost more |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| outline | 23 | 521,082 | 30,607 | 128,135 | 9,490 | 127,660 | 9,487 | 29 | 23 | 13.50× | 0 |
| slice | 24 | 95,408 | 26,743 | 23,717 | 6,670 | 23,592 | 6,645 | 54 | 24 | 3.56× | 0 |
| search_files | 15 | 1,814 | 2,547 | 517 | 771 | 510 | 764 | 15 | 15 | 0.67× | **15 LOSS** |
| search_regex | 6 | 2,181 | 2,456 | 546 | 667 | 543 | 664 | 6 | 6 | 0.82× | **6 LOSS** |
| search_glob | 3 | 1,545 | 1,033 | 412 | 271 | 396 | 269 | 3 | 3 | 1.52× | **2 LOSS** |
| callers | 18 | 256,834 | 19,258 | 65,379 | 4,804 | 64,822 | 4,812 | 80 | 18 | 13.61× | 0 |
| impact | 8 | 597,397 | 6,803 | 146,359 | 1,772 | 144,281 | 1,753 | 119 | 8 | 82.60× | 0 |
| map | 8 | 48,958 | 62,489 | 12,317 | 15,920 | 11,972 | 15,710 | 125 | 8 | 0.77× | **6 LOSS** |
| diff | 7 | 12,615 | 13,239 | 3,712 | 4,020 | 3,694 | 4,017 | 9 | 7 | 0.92× | **4 LOSS** |
| ALL | 112 | 1,537,834 | 165,175 | 381,094 | 44,385 | 377,470 | 44,121 | 440 | 112 | 8.59× | **33 LOSS** |

![context cost](cost.png)

Per-query LOSSES (MemIR ingested more bytes than the baseline on a query both answered):

| Query | MemIR bytes | Baseline bytes |
|---|---:|---:|
| django-diff-01 | 530 | 398 |
| django-diff-02 | 1,690 | 1,185 |
| django-map-02 | 8,657 | 5,692 |
| django-map-03 | 8,639 | 1,552 |
| django-search-01 | 115 | 64 |
| django-search-02 | 159 | 110 |
| django-search-03 | 447 | 400 |
| django-search-04 | 116 | 72 |
| django-search-05 | 326 | 275 |
| django-search-06 | 104 | 80 |
| django-search-07 | 416 | 294 |
| django-search-08 | 241 | 205 |
| flask-diff-01 | 750 | 493 |
| flask-map-01 | 8,657 | 6,127 |
| flask-map-02 | 8,440 | 746 |
| flask-search-01 | 145 | 92 |
| flask-search-02 | 122 | 67 |
| flask-search-03 | 107 | 56 |
| flask-search-04 | 186 | 137 |
| flask-search-05 | 217 | 175 |
| flask-search-06 | 129 | 100 |
| flask-search-07 | 98 | 71 |
| requests-diff-01 | 226 | 132 |
| requests-map-02 | 8,653 | 6,117 |
| requests-map-03 | 2,171 | 237 |
| requests-search-01 | 130 | 86 |
| requests-search-02 | 113 | 65 |
| requests-search-03 | 142 | 97 |
| requests-search-04 | 128 | 76 |
| requests-search-05 | 94 | 42 |
| requests-search-06 | 153 | 143 |
| requests-search-07 | 1,556 | 1,493 |
| requests-search-08 | 239 | 201 |

## 3. Latency (MemIR `cm_read` over stdio)

Cold = new server process + deleted `.memir/` + fresh compact-epoch file (OS file cache not controlled). Warm = same process, repeated call; dedup cleared before each rep. Baseline latency is not compared: the emulated built-ins are local Python, not Antigravity's tools.

| Repo | Op | Cold median | Cold p90 | Cold min | Warm median | Warm p90 | Warm min | Server spawn (median) |
|---|---|---:|---:|---:|---:|---:|---:|---:|

## 4. Accuracy of `callers:` vs. jedi ground truth (macro-averaged per symbol, (file, enclosing function) level)

Ground truth = jedi references followed by `(` (see methodology). The grep oracle = `\bname\s*\(` with a perfect enclosing-function lookup. A symbol with no gold callers scores P=R=F1=1 only if nothing is predicted.

| Repo | Bucket | n | MemIR P | MemIR R | MemIR F1 | grep-oracle P | grep-oracle R | grep-oracle F1 | MemIR output truncated |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| django | low | 7 | 0.571 | 0.571 | 0.571 | 0.571 | 0.571 | 0.571 | 0/7 |
| django | medium | 7 | 0.476 | 0.571 | 0.514 | 0.395 | 0.571 | 0.460 | 0/7 |
| django | high | 6 | 0.168 | 0.333 | 0.190 | 0.168 | 0.333 | 0.190 | 1/6 |
| django | all | 20 | 0.417 | 0.500 | 0.437 | 0.389 | 0.500 | 0.418 | 1/20 |
| flask | low | 7 | 0.571 | 0.571 | 0.571 | 0.571 | 0.571 | 0.571 | 0/7 |
| flask | medium | 7 | 0.679 | 0.714 | 0.694 | 0.631 | 0.714 | 0.665 | 0/7 |
| flask | high | 6 | 0.704 | 0.833 | 0.745 | 0.676 | 0.833 | 0.730 | 0/6 |
| flask | all | 20 | 0.649 | 0.700 | 0.666 | 0.624 | 0.700 | 0.652 | 0/20 |
| requests | low | 7 | 1.000 | 1.000 | 1.000 | 0.714 | 0.714 | 0.714 | 0/7 |
| requests | medium | 7 | 0.857 | 1.000 | 0.900 | 0.810 | 1.000 | 0.871 | 0/7 |
| requests | high | 6 | 0.708 | 1.000 | 0.736 | 0.708 | 1.000 | 0.736 | 0/6 |
| requests | all | 20 | 0.863 | 1.000 | 0.886 | 0.746 | 0.900 | 0.776 | 0/20 |
| ALL | low | 21 | 0.714 | 0.714 | 0.714 | 0.619 | 0.619 | 0.619 | 0/21 |
| ALL | medium | 21 | 0.671 | 0.762 | 0.703 | 0.612 | 0.762 | 0.665 | 0/21 |
| ALL | high | 18 | 0.527 | 0.722 | 0.557 | 0.517 | 0.722 | 0.552 | 1/18 |
| ALL | all | 60 | 0.643 | 0.733 | 0.663 | 0.586 | 0.700 | 0.615 | 1/60 |

File-level (callers' files only): MemIR P 0.651 / R 0.733 / F1 0.673; grep oracle P 0.611 / R 0.700 / F1 0.635.
