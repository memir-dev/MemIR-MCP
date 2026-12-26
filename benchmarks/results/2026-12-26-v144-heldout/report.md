# MemIR-Bench Tier 1 report — run `2026-12-26-v144-heldout`

- **System under test:** MemIR-MCP `v1.4.3` (commit `cb50e09abb24`), mode `split (plugin default)`; `server.py` sha256 `683860b5d8c587b5…` (all hashes in `environment.json`).
- **Query set:** `heldout` · **Corpus:** django `54df3f09f880`, flask `22d924701a6a`, requests `6e83187b8feb`
- **Machine:** Windows-11-10.0.26300-SP0 · 16 logical CPUs · 23.3 GB RAM · Python 3.12.10 · rg found by MemIR: True ripgrep 13.0.0 (rev af6b6c543b)
- **Tokens** are `tiktoken` proxies (`o200k_base`, `cl100k_base`), not Gemini's tokenizer. Bytes are counted on path-normalized text.
- Method: [`docs/benchmarks/methodology.md`](../../../docs/benchmarks/methodology.md) · baseline policies: [`docs/benchmarks/baseline-policies.md`](../../../docs/benchmarks/baseline-policies.md)

## 1. Answer completeness (every query has a checker)

| Query type | n | MemIR pass | Baseline pass |
|---|---:|---:|---:|
| outline | 24 | 24/24 | 24/24 |
| slice | 24 | 24/24 | 24/24 |
| search_files | 15 | 15/15 | 15/15 |
| search_regex | 6 | 5/6 | 6/6 |
| search_glob | 3 | 3/3 | 3/3 |
| callers | 16 | 16/16 | 16/16 |
| impact | 12 | 9/12 | 12/12 |
| map | 9 | 8/9 | 9/9 |
| diff | 9 | 7/9 | 9/9 |
| ALL | 118 | 111/118 | 118/118 |

Failed answers (a cheaper answer that fails its checker is a loss, not a win):

| Query | Arm | Why |
|---|---|---|
| django-impact-03 | memir | missing 1/2: ['tests/backends/base/test_creation.py'] |
| django-search-06 | memir | missing 50/88: ['django/template/base.py:616', 'django/template/base.py:683', 'django/template/base.py:694', 'django/template/base.py:711',  |
| flask-diff-02 | memir | missing 2/83: ['examples/javascript/{LICENSE.rst => LICENSE.txt}', 'examples/tutorial/{LICENSE.rst => LICENSE.txt}'] |
| flask-diff-03 | memir | ok; added lines missing 2/56 |
| flask-map-03 | memir | modules missing 0/23; public names 182/372 (49%) |
| requests-impact-01 | memir | missing 1/2: ['src/requests/auth.py'] |
| requests-impact-03 | memir | missing 1/2: ['tests/testserver/server.py'] |

## 2. Context cost (only queries both arms answered correctly)

| Query type | n (both pass) | Baseline bytes | MemIR bytes | Baseline o200k | MemIR o200k | Baseline cl100k | MemIR cl100k | Baseline calls | MemIR calls | o200k ratio (base/MemIR) | Queries where MemIR cost more |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| outline | 24 | 356,735 | 23,878 | 91,412 | 7,414 | 90,987 | 7,409 | 27 | 24 | 12.33× | 0 |
| slice | 24 | 95,576 | 30,986 | 23,351 | 7,704 | 23,271 | 7,673 | 54 | 24 | 3.03× | 0 |
| search_files | 15 | 2,927 | 3,701 | 790 | 1,055 | 784 | 1,049 | 15 | 15 | 0.75× | **15 LOSS** |
| search_regex | 5 | 1,535 | 1,604 | 351 | 401 | 343 | 393 | 5 | 5 | 0.88× | **3 LOSS** |
| search_glob | 3 | 1,545 | 1,033 | 412 | 271 | 396 | 269 | 3 | 3 | 1.52× | **2 LOSS** |
| callers | 16 | 194,246 | 14,751 | 49,760 | 3,871 | 49,353 | 3,853 | 61 | 16 | 12.85× | **1 LOSS** |
| impact | 9 | 114,585 | 5,211 | 29,827 | 1,397 | 29,499 | 1,383 | 65 | 9 | 21.35× | 0 |
| map | 8 | 48,958 | 62,489 | 12,317 | 15,920 | 11,972 | 15,710 | 125 | 8 | 0.77× | **6 LOSS** |
| diff | 7 | 12,615 | 13,239 | 3,712 | 4,020 | 3,694 | 4,017 | 9 | 7 | 0.92× | **4 LOSS** |
| ALL | 111 | 828,722 | 156,892 | 211,932 | 42,053 | 210,299 | 41,756 | 364 | 111 | 5.04× | **31 LOSS** |

![context cost](cost.png)

Per-query LOSSES (MemIR ingested more bytes than the baseline on a query both answered):

| Query | MemIR bytes | Baseline bytes |
|---|---:|---:|
| django-diff-01 | 530 | 398 |
| django-diff-02 | 1,690 | 1,185 |
| django-map-02 | 8,657 | 5,692 |
| django-map-03 | 8,639 | 1,552 |
| django-search-01 | 152 | 108 |
| django-search-02 | 135 | 83 |
| django-search-03 | 488 | 436 |
| django-search-04 | 802 | 755 |
| django-search-05 | 324 | 269 |
| django-search-08 | 241 | 205 |
| flask-diff-01 | 750 | 493 |
| flask-map-01 | 8,657 | 6,127 |
| flask-map-02 | 8,440 | 746 |
| flask-search-01 | 229 | 146 |
| flask-search-02 | 374 | 326 |
| flask-search-03 | 145 | 85 |
| flask-search-04 | 155 | 102 |
| flask-search-05 | 141 | 92 |
| flask-search-06 | 129 | 100 |
| requests-callers-02 | 258 | 254 |
| requests-diff-01 | 226 | 132 |
| requests-map-02 | 8,653 | 6,117 |
| requests-map-03 | 2,171 | 237 |
| requests-search-01 | 125 | 81 |
| requests-search-02 | 335 | 285 |
| requests-search-03 | 91 | 47 |
| requests-search-04 | 97 | 47 |
| requests-search-05 | 108 | 65 |
| requests-search-06 | 54 | 0 |
| requests-search-07 | 186 | 168 |
| requests-search-08 | 239 | 201 |

## 3. Latency (MemIR `cm_read` over stdio)

Cold = new server process + deleted `.memir/` + fresh compact-epoch file (OS file cache not controlled). Warm = same process, repeated call; dedup cleared before each rep. Baseline latency is not compared: the emulated built-ins are local Python, not Antigravity's tools.

| Repo | Op | Cold median | Cold p90 | Cold min | Warm median | Warm p90 | Warm min | Server spawn (median) |
|---|---|---:|---:|---:|---:|---:|---:|---:|

## 4. Accuracy of `callers:` vs. jedi ground truth (macro-averaged per symbol, (file, enclosing function) level)

Ground truth = jedi references followed by `(` (see methodology). The grep oracle = `\bname\s*\(` with a perfect enclosing-function lookup. A symbol with no gold callers scores P=R=F1=1 only if nothing is predicted.

| Repo | Bucket | n | MemIR P | MemIR R | MemIR F1 | grep-oracle P | grep-oracle R | grep-oracle F1 | MemIR output truncated |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| django | low | 7 | 0.786 | 0.857 | 0.810 | 0.786 | 0.857 | 0.810 | 0/7 |
| django | medium | 7 | 0.194 | 0.429 | 0.229 | 0.140 | 0.429 | 0.190 | 0/7 |
| django | high | 6 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 0.000 | 2/6 |
| django | all | 20 | 0.343 | 0.450 | 0.363 | 0.324 | 0.450 | 0.350 | 2/20 |
| flask | low | 7 | 0.714 | 0.714 | 0.714 | 0.714 | 0.714 | 0.714 | 0/7 |
| flask | medium | 7 | 0.643 | 0.714 | 0.667 | 0.500 | 0.571 | 0.524 | 0/7 |
| flask | high | 6 | 0.449 | 0.927 | 0.498 | 0.418 | 1.000 | 0.483 | 1/6 |
| flask | all | 20 | 0.610 | 0.778 | 0.633 | 0.550 | 0.750 | 0.578 | 1/20 |
| requests | low | 7 | 0.857 | 0.857 | 0.857 | 0.857 | 0.857 | 0.857 | 0/7 |
| requests | medium | 7 | 0.857 | 0.857 | 0.857 | 0.829 | 0.857 | 0.841 | 0/7 |
| requests | high | 6 | 0.487 | 1.000 | 0.567 | 0.474 | 1.000 | 0.554 | 0/6 |
| requests | all | 20 | 0.746 | 0.900 | 0.770 | 0.732 | 0.900 | 0.761 | 0/20 |
| ALL | low | 21 | 0.786 | 0.810 | 0.794 | 0.786 | 0.810 | 0.794 | 0/21 |
| ALL | medium | 21 | 0.565 | 0.667 | 0.584 | 0.489 | 0.619 | 0.519 | 0/21 |
| ALL | high | 18 | 0.312 | 0.642 | 0.355 | 0.298 | 0.667 | 0.346 | 3/18 |
| ALL | all | 60 | 0.566 | 0.709 | 0.589 | 0.536 | 0.700 | 0.563 | 3/60 |

File-level (callers' files only): MemIR P 0.598 / R 0.706 / F1 0.617; grep oracle P 0.551 / R 0.700 / F1 0.585.
