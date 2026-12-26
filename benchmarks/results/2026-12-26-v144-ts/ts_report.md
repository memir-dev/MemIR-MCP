# MemIR-Bench TypeScript Tier 1 report — run `2026-12-26-v144-ts`

- **System under test:** MemIR-MCP `v1.4.3` (`cb50e09abb24`), mode `split (plugin default)`
- **TS Corpus:** hono `e0073a745421`
- **Ground truth:** TypeScript Compiler API via Node `v24.20.0` (`ts_symbols.mjs`).
- **Scope:** `outline`, `slice`, `search` only (`callers:` / `impact:` for TS are out of scope).

## 1. Completeness & Context Cost (both-pass queries only)

| Query type | MemIR pass | Base pass | Both pass | Base bytes | MemIR bytes | Base o200k | MemIR o200k | Base calls | MemIR calls | o200k ratio | Losses |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| outline | 8/8 | 8/8 | 8 | 59,557 | 2,826 | 17,796 | 921 | 8 | 8 | 19.32× | 0 |
| slice | 7/8 | 8/8 | 7 | 15,642 | 5,454 | 4,493 | 1,641 | 14 | 7 | 2.74× | 0 |
| search_files | 5/5 | 5/5 | 5 | 1,317 | 2,025 | 380 | 605 | 5 | 5 | 0.63× | **5 LOSS** |
| search_regex | 2/2 | 2/2 | 2 | 821 | 1,141 | 224 | 318 | 2 | 2 | 0.70× | **2 LOSS** |
| search_glob | 1/1 | 1/1 | 1 | 921 | 959 | 233 | 246 | 1 | 1 | 0.95× | **1 LOSS** |
| ALL | 23/24 | 24/24 | 23 | 78,258 | 12,405 | 23,126 | 3,731 | 30 | 23 | 6.20× | **8 LOSS** |

Failed answers (kept visible, never counted as wins):

| Query | Arm | Why |
|---|---|---|
| hono-ts-slice-02 | memir | missing 69/69 lines |

Per-query byte losses:

| Query | MemIR bytes | Baseline bytes |
|---|---:|---:|
| hono-ts-search-01 | 73 | 31 |
| hono-ts-search-02 | 95 | 47 |
| hono-ts-search-03 | 570 | 505 |
| hono-ts-search-04 | 1,104 | 600 |
| hono-ts-search-05 | 183 | 134 |
| hono-ts-search-06 | 943 | 639 |
| hono-ts-search-07 | 198 | 182 |
| hono-ts-search-08 | 959 | 921 |

## 2. Latency (MemIR `cm_read` over stdio)

| Repo | Op | Cold median | Cold p90 | Warm median | Warm p90 |
|---|---|---:|---:|---:|---:|
| hono | outline | 8.75 ms | 8.97 ms | 5.94 ms | 6.06 ms |
| hono | search_files | 162.67 ms | 164.17 ms | 142.25 ms | 145.49 ms |
| hono | slice | 37.12 ms | 37.93 ms | 2.25 ms | 2.41 ms |
