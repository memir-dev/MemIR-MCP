# MemIR-Bench Tier 1 report — run `2026-12-19-run-b`

- **System under test:** MemIR-MCP `v1.4.3` (commit `253a5f0a34af`), mode `split (plugin default)`; `server.py` sha256 `1db00fc5ffe77f60…` (all hashes in `environment.json`).
- **Corpus:** django `54df3f09f880`, flask `22d924701a6a`, requests `6e83187b8feb`
- **Machine:** Windows-11-10.0.26300-SP0 · 16 logical CPUs · 23.3 GB RAM · Python 3.12.10 · rg found by MemIR: True ripgrep 13.0.0 (rev af6b6c543b)
- **Tokens** are `tiktoken` proxies (`o200k_base`, `cl100k_base`), not Gemini's tokenizer. Bytes are counted on path-normalized text.
- Method: [`docs/benchmarks/methodology.md`](../../../docs/benchmarks/methodology.md) · baseline policies: [`docs/benchmarks/baseline-policies.md`](../../../docs/benchmarks/baseline-policies.md)

## 1. Answer completeness (every query has a checker)

| Query type | n | MemIR pass | Baseline pass |
|---|---:|---:|---:|
| outline | 24 | 21/24 | 24/24 |
| slice | 24 | 21/24 | 24/24 |
| search_files | 15 | 15/15 | 15/15 |
| search_regex | 6 | 6/6 | 6/6 |
| search_glob | 3 | 3/3 | 3/3 |
| callers | 18 | 14/18 | 18/18 |
| impact | 12 | 9/12 | 12/12 |
| map | 9 | 1/9 | 9/9 |
| diff | 9 | 5/9 | 9/9 |
| ALL | 120 | 95/120 | 120/120 |

Failed answers (a cheaper answer that fails its checker is a loss, not a win):

| Query | Arm | Why |
|---|---|---|
| django-callers-05 | memir | missing 1/2: ['tests/auth_tests/test_validators.py::MinimumLengthValidatorTest.test_custom_error'] |
| django-diff-02 | memir | missing 33/35: ['django/__init__.py', 'django/contrib/admin/options.py', 'django/contrib/gis/db/models/fields.py', 'django/contrib/gis/gdal/ |
| django-impact-02 | memir | missing 3/4: ['django/db/backends/mysql/schema.py', 'django/db/backends/oracle/schema.py', 'django/db/backends/postgresql/schema.py'] |
| django-map-01 | memir | modules missing 0/40; public names 44/256 (17%) |
| django-map-02 | memir | modules missing 0/14; public names 15/68 (22%) |
| django-map-03 | memir | modules missing 1/8; public names 9/19 (47%) |
| django-outline-03 | memir | missing 6/7: ['GeometryType@28', 'GeographyType@31', 'RasterType@34', 'BaseTextDumper@37', 'BaseBinaryDumper@42'] |
| django-slice-05 | memir | missing 28/30 lines |
| flask-callers-05 | memir | missing 7/12: ['src/flask/app.py::Flask.do_teardown_appcontext', 'src/flask/app.py::Flask.do_teardown_request', 'src/flask/app.py::Flask.han |
| flask-callers-06 | memir | missing 2/5: ['src/flask/cli.py::run_command', 'src/flask/cli.py::with_appcontext.decorator'] |
| flask-diff-02 | memir | missing 70/83: ['.github/ISSUE_TEMPLATE/config.yml', '.github/workflows/lock.yaml', '.github/workflows/pre-commit.yaml', '.github/workflows/ |
| flask-diff-03 | memir | ok; added lines missing 2/56 |
| flask-impact-03 | memir | missing 1/2: ['tests/test_json_tag.py'] |
| flask-impact-04 | memir | missing 1/2: ['src/flask/app.py'] |
| flask-map-01 | memir | modules missing 0/18; public names 28/71 (39%) |
| flask-map-03 | memir | modules missing 0/23; public names 48/372 (13%) |
| flask-slice-05 | memir | missing 6/129 lines |
| requests-callers-06 | memir | missing 5/9: ['src/requests/api.py::delete', 'src/requests/api.py::patch', 'src/requests/api.py::post', 'src/requests/api.py::put', 'tests/t |
| requests-diff-02 | memir | missing 49/54: ['.github/dependabot.yml', '.github/workflows/close-issues.yml', '.github/workflows/codeql-analysis.yml', '.github/workflows/ |
| requests-map-01 | memir | modules missing 0/19; public names 40/123 (33%) |
| requests-map-02 | memir | modules missing 0/13; public names 15/88 (17%) |
| requests-map-03 | memir | modules missing 1/2; public names 3/3 (100%) |
| requests-outline-01 | memir | missing 6/9: ['_ValidatedRequest@64', 'BaseRequestKwargs@152', 'RequestKwargs@165', 'GetKwargs@172', 'PostKwargs@176'] |
| requests-outline-08 | memir | missing 2/46: ['proxy_bypass_registry@99', 'proxy_bypass@137'] |
| requests-slice-05 | memir | missing 2/101 lines |

## 2. Context cost (only queries both arms answered correctly)

| Query type | n (both pass) | Baseline bytes | MemIR bytes | Baseline o200k | MemIR o200k | Baseline cl100k | MemIR cl100k | Baseline calls | MemIR calls | o200k ratio (base/MemIR) | Queries where MemIR cost more |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| outline | 21 | 381,662 | 24,698 | 95,873 | 7,590 | 95,493 | 7,571 | 24 | 21 | 12.63× | 0 |
| slice | 21 | 75,715 | 20,143 | 18,981 | 5,189 | 18,928 | 5,169 | 46 | 21 | 3.66× | 0 |
| search_files | 15 | 3,187 | 4,082 | 876 | 1,166 | 869 | 1,156 | 15 | 15 | 0.75× | **15 LOSS** |
| search_regex | 6 | 1,728 | 1,946 | 447 | 550 | 432 | 535 | 6 | 6 | 0.81× | **5 LOSS** |
| search_glob | 3 | 1,545 | 1,033 | 412 | 271 | 396 | 269 | 3 | 3 | 1.52× | **2 LOSS** |
| callers | 14 | 238,694 | 14,194 | 61,026 | 3,605 | 60,470 | 3,557 | 73 | 14 | 16.93× | 0 |
| impact | 9 | 173,319 | 5,518 | 45,085 | 1,466 | 44,521 | 1,450 | 69 | 9 | 30.75× | **1 LOSS** |
| map | 1 | 746 | 8,405 | 225 | 2,122 | 217 | 2,026 | 4 | 1 | 0.11× | **1 LOSS** |
| diff | 5 | 9,888 | 10,009 | 2,765 | 2,853 | 2,754 | 2,847 | 7 | 5 | 0.97× | **3 LOSS** |
| ALL | 95 | 886,484 | 90,028 | 225,690 | 24,812 | 224,080 | 24,580 | 247 | 95 | 9.10× | **27 LOSS** |

![context cost](cost.png)

Per-query LOSSES (MemIR ingested more bytes than the baseline on a query both answered):

| Query | MemIR bytes | Baseline bytes |
|---|---:|---:|
| django-diff-01 | 530 | 398 |
| django-search-01 | 325 | 273 |
| django-search-02 | 129 | 84 |
| django-search-03 | 1,324 | 1,149 |
| django-search-04 | 173 | 126 |
| django-search-05 | 108 | 59 |
| django-search-06 | 194 | 191 |
| django-search-07 | 100 | 71 |
| django-search-08 | 241 | 205 |
| flask-diff-01 | 750 | 493 |
| flask-map-02 | 8,405 | 746 |
| flask-search-01 | 117 | 50 |
| flask-search-02 | 102 | 57 |
| flask-search-03 | 90 | 43 |
| flask-search-04 | 792 | 720 |
| flask-search-05 | 267 | 218 |
| flask-search-07 | 690 | 466 |
| requests-diff-01 | 226 | 132 |
| requests-impact-03 | 336 | 220 |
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
| requests | map | 524.84 ms | 537.51 ms | 487.22 ms | 25.81 ms | 27.24 ms | 21.88 ms | 140 ms |
| requests | outline | 8.48 ms | 10.11 ms | 7.57 ms | 6.2 ms | 7.42 ms | 4.27 ms | 150 ms |
| requests | slice | 145.14 ms | 154.28 ms | 139.76 ms | 6.9 ms | 8.57 ms | 5.7 ms | 147 ms |
| requests | search_files | 219.32 ms | 222.56 ms | 211.89 ms | 188.7 ms | 192.07 ms | 183.49 ms | 149 ms |
| requests | diff | 223.85 ms | 228.43 ms | 204.03 ms | 208.94 ms | 216.54 ms | 199.54 ms | 146 ms |
| requests | callers | 527.22 ms | 536.16 ms | 505.06 ms | 35.17 ms | 41.04 ms | 24.72 ms | 161 ms |
| requests | impact | 284.15 ms | 322.15 ms | 272.28 ms | 2.98 ms | 3.57 ms | 2.44 ms | 89 ms |
| flask | map | 395.58 ms | 401.29 ms | 381.56 ms | 16.5 ms | 17.18 ms | 15.48 ms | 89 ms |
| flask | outline | 13.35 ms | 14.6 ms | 11.3 ms | 11.52 ms | 12.36 ms | 10.71 ms | 88 ms |
| flask | slice | 87.53 ms | 90.42 ms | 86.67 ms | 4.04 ms | 4.54 ms | 3.31 ms | 87 ms |
| flask | search_files | 125.32 ms | 138.01 ms | 112.65 ms | 106.22 ms | 114.46 ms | 102.33 ms | 90 ms |
| flask | diff | 138.02 ms | 163.49 ms | 137.92 ms | 136.39 ms | 141.74 ms | 129.37 ms | 84 ms |
| flask | callers | 444.05 ms | 446.27 ms | 406.76 ms | 44.13 ms | 46.04 ms | 40.69 ms | 85 ms |
| flask | impact | 401.73 ms | 434.87 ms | 387.18 ms | 4.27 ms | 4.93 ms | 3.8 ms | 103 ms |
| django | map | 16580.52 ms | 16631.53 ms | 13568.21 ms | 52.64 ms | 54.19 ms | 51.31 ms | 127 ms |
| django | outline | 4.4 ms | 5.11 ms | 4.39 ms | 3.28 ms | 3.78 ms | 2.93 ms | 87 ms |
| django | slice | 70.05 ms | 70.06 ms | 69.48 ms | 3.7 ms | 4.35 ms | 3.1 ms | 88 ms |
| django | search_files | 1316.91 ms | 1339.65 ms | 1170.82 ms | 1330.99 ms | 1347.33 ms | 1297.35 ms | 130 ms |
| django | diff | 245.89 ms | 253.39 ms | 236.45 ms | 237.43 ms | 239.92 ms | 230.32 ms | 139 ms |
| django | callers | 19413.77 ms | 20374.73 ms | 18678.16 ms | 2224.45 ms | 2318.16 ms | 2097.82 ms | 157 ms |
| django | impact | 17984.58 ms | 18604.59 ms | 17963.21 ms | 67.44 ms | 70.62 ms | 64.55 ms | 158 ms |

![latency](latency.png)


## 4. Accuracy of `callers:` vs. jedi ground truth (macro-averaged per symbol, (file, enclosing function) level)

Ground truth = jedi references followed by `(` (see methodology). The grep oracle = `\bname\s*\(` with a perfect enclosing-function lookup. A symbol with no gold callers scores P=R=F1=1 only if nothing is predicted.

| Repo | Bucket | n | MemIR P | MemIR R | MemIR F1 | grep-oracle P | grep-oracle R | grep-oracle F1 | MemIR output truncated |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| django | low | 7 | 0.643 | 0.714 | 0.667 | 0.643 | 0.714 | 0.667 | 0/7 |
| django | medium | 7 | 0.229 | 0.286 | 0.254 | 0.202 | 0.286 | 0.236 | 1/7 |
| django | high | 6 | 0.013 | 0.167 | 0.023 | 0.011 | 0.500 | 0.022 | 6/6 |
| django | all | 20 | 0.309 | 0.400 | 0.329 | 0.299 | 0.500 | 0.322 | 7/20 |
| flask | low | 7 | 0.714 | 0.714 | 0.714 | 0.714 | 0.714 | 0.714 | 0/7 |
| flask | medium | 7 | 0.500 | 0.571 | 0.524 | 0.429 | 0.571 | 0.476 | 0/7 |
| flask | high | 6 | 0.353 | 0.656 | 0.374 | 0.425 | 1.000 | 0.515 | 5/6 |
| flask | all | 20 | 0.531 | 0.647 | 0.545 | 0.527 | 0.750 | 0.571 | 5/20 |
| requests | low | 7 | 0.857 | 0.857 | 0.857 | 0.857 | 0.857 | 0.857 | 0/7 |
| requests | medium | 7 | 0.857 | 1.000 | 0.900 | 0.821 | 1.000 | 0.880 | 0/7 |
| requests | high | 6 | 0.508 | 0.778 | 0.498 | 0.440 | 1.000 | 0.506 | 6/6 |
| requests | all | 20 | 0.752 | 0.883 | 0.764 | 0.720 | 0.950 | 0.760 | 6/20 |
| ALL | low | 21 | 0.738 | 0.762 | 0.746 | 0.738 | 0.762 | 0.746 | 0/21 |
| ALL | medium | 21 | 0.529 | 0.619 | 0.559 | 0.484 | 0.619 | 0.531 | 1/21 |
| ALL | high | 18 | 0.291 | 0.533 | 0.298 | 0.292 | 0.833 | 0.348 | 17/18 |
| ALL | all | 60 | 0.531 | 0.643 | 0.546 | 0.515 | 0.733 | 0.551 | 18/60 |

File-level (callers' files only): MemIR P 0.562 / R 0.733 / F1 0.593; grep oracle P 0.534 / R 0.733 / F1 0.571.

## 5. Edit helpers: `apply_edits` (1 call) vs. one `edit_file` per hunk + verify

| Scenario | Arm | Tool calls | Bytes back | o200k | Wall ms | Outcome |
|---|---|---:|---:|---:|---:|---|
| success | memir | 1 | 1,389 | 502 | 413 | all hunks applied |
| success | baseline | 6 | 621 | 195 | 217 | all hunks applied |
| atomicity | memir | 1 | 234 | 67 | 164 | rolled back (no file changed) |
| atomicity | baseline | 6 | 543 | 167 | 208 | PARTIAL: 3 file(s) modified |

Baseline wall time is local emulation (no model turn per call); in a real agent each extra call is also an extra model turn.

## 6. Session replay (10 `cm_read` calls, 4 repeats, one session)

Dedup on: 14,236 B / 4,014 o200k · dedup off: 19,859 B / 5,731 o200k. A deduped repeat returns a short stub; re-calling once more returns the full text (MemIR's documented 2nd-hit behavior).

## 7. Resident `tools/list` cost (re-measured on v1.4.3)

| Mode | Tools | Bytes | o200k | cl100k |
|---|---|---:|---:|---:|
| split | cm_read, py_exec, py_reset | 2,866 | 749 | 729 |
| readonly | cm_read | 1,238 | 348 | 339 |
| minimal | py_exec, py_reset | 1,629 | 403 | 393 |
