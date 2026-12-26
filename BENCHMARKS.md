# MemIR-MCP Benchmarks & Independent Reproducibility

[Back to README](README.md) | [Tiếng Việt](README.vi.md)

MemIR-Bench (`benchmarks/memir_bench/`) evaluates **MemIR-MCP `v1.4.4` (`cb50e09abb24` core freeze)** against **`v1.4.3` (`253a5f0a34af`)** across three pinned public Python repositories (`psf/requests` `v2.34.2`, `pallets/flask` `3.1.3`, `django/django` `5.2.20`), one pinned public TypeScript repository (`honojs/hono` `v5.0.6`), and five anonymized local private repositories (read-only aggregates only) over the real stdio MCP server (`server.py`, default `split` mode; `readonly` mode for private repos). All losses, completeness failures, regressions, and caveats are reported alongside wins.

- **v1.4.4 (`cb50e09`) Reports & Raw JSONL:**
  - Python Tier 1 Original & Repro: [`2026-12-26-v144-run-a`](benchmarks/results/2026-12-26-v144-run-a/report.md) · [`2026-12-26-v144-run-b`](benchmarks/results/2026-12-26-v144-run-b/report.md) · [`2026-12-26-v144-repro-diff.json`](benchmarks/results/2026-12-26-v144-repro-diff.json) (**0 non-latency differences** across 327 compared rows)
  - Anti-Overfitting Held-Out Sets: [`2026-12-26-v144-heldout`](benchmarks/results/2026-12-26-v144-heldout/report.md) (`seed=20261226`, `n=118`) · [`2026-12-26-v144-heldout2`](benchmarks/results/2026-12-26-v144-heldout2/report.md) (`seed=20261227`, `n=120`, generated post-fix)
  - TypeScript Tier 1 (`hono v5.0.6`): [`2026-12-26-v144-ts`](benchmarks/results/2026-12-26-v144-ts/ts_report.md)
  - Private-Repo Read-Only Aggregates: [`2026-12-26-v144-private`](benchmarks/results/2026-12-26-v144-private/private_report.md)
  - Tier 2 Pilots (`2 tasks × 2 arms × 2 pilot runs`, `n=8` trials): [`2026-12-26-v144-pilot`](benchmarks/results/2026-12-26-v144-pilot/tier2_report.md) (pre-sync) · [`2026-12-26-v144-live-pilot`](benchmarks/results/2026-12-26-v144-live-pilot/tier2_report.md) (synced `v1.4.4` live plugin)
- **v1.4.3 (`253a5f0`) Baseline Reports:** [`2026-12-19-run-a`](benchmarks/results/2026-12-19-run-a/report.md) · [`2026-12-19-run-b`](benchmarks/results/2026-12-19-run-b/report.md) · [`2026-12-19-repro-diff.json`](benchmarks/results/2026-12-19-repro-diff.json)
- **Docs:** [Methodology](docs/benchmarks/methodology.md) · [Baseline Policies](docs/benchmarks/baseline-policies.md) · [Limitations](docs/benchmarks/limitations.md) · [CI workflow](.github/workflows/bench-tier1.yml)

> **Disclosed Methodology Changes (`v1.4.4`):**
> 1. **D6 (`check_diff` grouped-stat expansion):** Applied symmetrically to both arms (`dir/ (n): file(+a/-d|bin)` expands to `dir/file`). On `v1.4.3` (`2026-12-19-run-a`), this moves completeness from `95/120` (original checker) to `97/120` (`requests-diff-02` and `django-diff-02` pass; `flask-diff-02` still fails 2 rename entries). Both `v1.4.3` figures are shown below.
> 2. **Held-out-1 vs Held-out-2:** Held-out-1 (`seed=20261226`, committed at `56832c8` before core fixes) was used for one Round 2 decision round using category-level pass counts only (core authors never opened held-out files). Held-out-2 (`seed=20261227`) was generated strictly **after** `cb50e09` code freeze so nobody saw it before evaluation.
> 3. **Version string & release cut:** Tier 1 runs were measured on the frozen core commit `cb50e09abb24` (when `plugin/plugin.json` was `1.4.3`); the release cut bumped version strings to `1.4.4` and applied two minor post-audit cleanups (multi-line/JSDoc TS overload dedup and disk-cache `call_sites` persistence). `environment.json` pins exact commit `cb50e09abb24` and LF-normalized SHA-256 hashes.

---

## Tier 1 — `v1.4.4` (`cb50e09`) vs `v1.4.3` (`2026-12-19-run-a`)

### Headline Before vs After (Wins, Losses & Regressions)

| Metric Family | Before: `v1.4.3` (`2026-12-19-run-a`) | After: `v1.4.4` (`cb50e09`) | Delta / Outcome |
|---|---:|---:|---|
| **Original completeness (`n=120`)** | `95/120` (`79.2%`) raw · `97/120` (`80.8%`) D6 | **`117/120` (`97.5%`)** (Base `120/120`) | **`+20` queries** (`+16.7 pp` vs D6-rescored); 3 remaining losses (`flask-map-03` 49%, `flask-diff-02` 2 renames, `flask-diff-03` 7.8 KB cap) |
| **Held-out-1 completeness (`seed=20261226`, `n=118`)** | `94/118` (`79.7%`, D6 checker) | **`111/118` (`94.1%`)** (Base `118/118`) | **`+17` queries** (`+14.4 pp`); `-3.4 pp` vs original (within 5 pp target; `impact` & `search_regex` >5 pp gaps noted below) |
| **Held-out-2 completeness (`seed=20261227`, `n=120`, post-fix)** | `99/120` (`82.5%`, D6 checker) | **`114/120` (`95.0%`)** (Base `118/120`) | **`+15` queries** (`+12.5 pp`); `-2.5 pp` vs original (within 5 pp target; 6 remaining losses) |
| **Matched both-pass o200k cost** | Orig `n=95`: `24,812` (D6 `n=97`: `25,979`) · HO1 `n=94`: `24,955` · HO2 `n=99`: `26,773` | Orig `n=95`: `25,816` (`+4.05%`) · HO1 `n=94`: `25,523` (`+2.28%`) · HO2 `n=99`: `27,747` (`+3.64%`) | All `<10%` regression ceiling; **0** previously-passing queries regressed across all 3 sets (`95/95`, `94/94`, `99/99`) |
| **All both-pass context cost (Original)** | `n=95`: `24,812` vs `225,690` o200k (`9.10×`, `27` losses) | `n=117`: `49,306` vs `324,158` o200k (**`6.57×`**, `447 → 117` calls, **`33` LOSS**) | Ratio shifts because 7 newly-passing `map` queries add ~8.6 KB each; **33/117** per-query byte losses on small search/diff/map |
| **`django callers` warm latency (D5)** | `1,952.2 ms` (cold `18,159.2 ms`) | **`48.2 ms`** (cold `11,810.0 ms`) | **`40.5×` faster warm** (`flask` `82.2 → 3.4 ms` `24.1×`, `requests` `22.8 → 2.8 ms` `8.2×`) |
| **`django impact` warm latency** | `65.0 ms` (cold `16,412.5 ms`) | `107.9 ms` (cold `11,579.3 ms`) | **LOSS (`+42.9 ms` warm)** from deeper override/barrel/test impact scanning (cold `-29.4%` faster) |
| **`callers:` accuracy vs. `jedi` (fn-level F1)** | Orig `0.546` vs grep `0.551` (`18/60` trunc) | Orig **`0.566`** (vs `0.551`) · HO1 **`0.589`** (vs `0.563`) · HO2 **`0.663`** (vs `0.615`) | Beats grep oracle on **all 3 sets**; truncation cut `18/60 → 2/60` (Orig), `3/60` (HO1), `1/60` (HO2) |
| **TypeScript Tier 1 (`hono v5.0.6`, 24 q)** | Not measured (`cm_read(map)` crashed at `extractor.py:797`) | **`23/24` (`95.8%`)**, **`6.20×`** fewer o200k (`3,731` vs `23,126`), **`8` LOSS** | `outline 8/8` (`19.32×`), `slice 7/8` (`hono-ts-slice-02` FAIL), `search 8/8` (`8` small-query byte losses) |
| **Private-repo read-only aggregates (5 repos)** | `map` crashed on 3/5 TS/TSX repos | **`5/5` OK**, `0` writes verified, `map` `759.6 → 15.6 ms` med, `outline 81.7×`, `slices 25.9×` | Anonymous aggregates only (855 src files, 83.07 MB); zero names/paths/snippets |
| **Resident `tools/list` schema** | `split` `2,866 B` (`749` tok) · `readonly` `1,238 B` (`348`) | **`2,866 B` (`749` tok) · `1,238 B` (`348`)** | Exact parity (Invariant 2) |
| **Reproducibility (`run-a` vs `run-b`)** | `0` diffs / `327` rows | **`0` diffs / `327` rows** | Bit-for-bit identical on all non-latency fields |

---

### Anti-Overfitting Verification: Original vs Held-Out-1 vs Held-Out-2 (`cb50e09`)

Per query type side-by-side completeness (highlighting every type where a held-out set is **> 5 percentage points** below Original):

| Query type | `v1.4.3` Orig (raw / D6) | `v1.4.4` Orig (`n=120`) | `v1.4.4` Held-out-1 (`n=118`) | `v1.4.4` Held-out-2 (`n=120`, post-fix) | Held-out vs Orig Gap |
|---|---:|---:|---:|---:|---|
| `outline` | 21/24 (87.5%) | **24/24 (100.0%)** | **24/24 (100.0%)** | 23/24 (95.8%) | `0.0` / `-4.2 pp` (HO2 `django-outline-06` 40-class file cap) |
| `slice` | 21/24 (87.5%) | **24/24 (100.0%)** | **24/24 (100.0%)** | **24/24 (100.0%)** | `0.0` / `0.0 pp` |
| `search_files` | 15/15 (100.0%) | **15/15 (100.0%)** | **15/15 (100.0%)** | **15/15 (100.0%)** | `0.0` / `0.0 pp` |
| `search_regex` | 6/6 (100.0%) | **6/6 (100.0%)** | 5/6 (83.3%) | **6/6 (100.0%)** | **`-16.7 pp` on HO1 (>5 pp)** (`django-search-06` 88 hits > 8.8 KB cap; same in v1.4.3) / `0.0 pp` on HO2 |
| `search_glob` | 3/3 (100.0%) | **3/3 (100.0%)** | **3/3 (100.0%)** | **3/3 (100.0%)** | `0.0` / `0.0 pp` |
| `callers` | 14/18 (77.8%) | **18/18 (100.0%)** | **16/16 (100.0%)** | **18/18 (100.0%)** | `0.0` / `0.0 pp` |
| `impact` | 9/12 (75.0%) | **12/12 (100.0%)** | 9/12 (75.0%) | 10/12 (83.3%) | **`-25.0 pp` on HO1 & `-16.7 pp` on HO2 (>5 pp)** (note: baseline also scored 10/12 on HO2) |
| `map` | 1/9 (11.1%) | 8/9 (88.9%) | 8/9 (88.9%) | 8/9 (88.9%) | `0.0` / `0.0 pp` (hand-picked pkgs; `flask-map-03` 182/372 = 49% < 50%) |
| `diff` | 5/9 / 7/9 (D6) | 7/9 (77.8%) | 7/9 (77.8%) | 7/9 (77.8%) | `0.0` / `0.0 pp` (hand-picked revs; `flask-diff-02` 2 renames, `flask-diff-03` cap) |
| **ALL** | **95/120 / 97/120** | **117/120 (97.5%)** | **111/118 (94.1%)** | **114/120 (95.0%)** | **`-3.4 pp` (HO1) / `-2.5 pp` (HO2)** (both within 5 pp target) |

- **Held-out both-pass context cost:**
  - Held-out-1 (`n=111` both-pass): `42,053` vs `211,932` o200k (**`5.04×`** fewer tokens, `364 → 111` calls, **`31` LOSS**); matched `n=94` vs v1.4.3: `+2.28%` o200k.
  - Held-out-2 (`n=112` both-pass): `44,385` vs `381,094` o200k (**`8.59×`** fewer tokens, `440 → 112` calls, **`33` LOSS**); matched `n=99` vs v1.4.3: `+3.64%` o200k.

---

### Context Cost & Completeness by Query Type (`v1.4.4`, `2026-12-26-v144-run-a`)

Cost is summed **only over queries both arms passed**; failed answers are never counted as wins.

| Query type | MemIR pass | Base pass | Both pass | Base o200k | MemIR o200k | Base calls | MemIR calls | o200k ratio (base/MemIR) | MemIR cost losses |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `impact` | 12/12 | 12/12 | 12 | 63,117 | 2,770 | 101 | 12 | **22.79×** | **1 LOSS** |
| `callers` | 18/18 | 18/18 | 18 | 107,945 | 7,183 | 106 | 18 | **15.03×** | 0 |
| `outline` | 24/24 | 24/24 | 24 | 110,755 | 8,882 | 28 | 24 | **12.47×** | 0 |
| `slice` | 24/24 | 24/24 | 24 | 24,577 | 8,544 | 54 | 24 | **2.88×** | 0 |
| `search_glob` | 3/3 | 3/3 | 3 | 412 | 271 | 3 | 3 | **1.52×** | **2 LOSS** |
| `diff` | 7/9 | 9/9 | 7 | 3,712 | 4,020 | 9 | 7 | **0.92×** | **4 LOSS** |
| `search_regex` | 6/6 | 6/6 | 6 | 447 | 550 | 6 | 6 | **0.81×** | **5 LOSS** |
| `map` | 8/9 | 9/9 | 8 | 12,317 | 15,920 | 125 | 8 | **0.77×** | **6 LOSS** |
| `search_files` | 15/15 | 15/15 | 15 | 876 | 1,166 | 15 | 15 | **0.75×** | **15 LOSS** |
| **ALL** | **117/120** | **120/120** | **117** | **324,158** | **49,306** | **447** | **117** | **6.57×** | **33 LOSS** |

![v1.4.4 Tier 1 context cost](benchmarks/results/2026-12-26-v144-run-a/cost.png)

### Latency Highlights (`v1.4.4` `cb50e09` vs `v1.4.3` `2026-12-19-run-a`, medians)

Cold = fresh `server.py` process + deleted `.memir/` + isolated compact-epoch file (OS page cache not purged).

| Repo | `map` cold → warm | `callers` cold → warm (`v1.4.3` warm) | `impact` cold → warm (`v1.4.3` warm) | `outline` cold → warm | `slice` cold → warm | `search_files` cold → warm | `diff` cold → warm |
|---|---:|---:|---:|---:|---:|---:|---:|
| `requests` (37 `.py`) | 252.0 → 11.9 ms | 248.5 → **2.8 ms** *(22.8)* | 248.3 → 2.4 ms *(3.1)* | 3.4 → 3.1 ms | 30.6 → 4.1 ms | 109.4 → 101.5 ms | 115.7 → 110.1 ms |
| `flask` (83 `.py`) | 369.7 → 14.7 ms | 354.2 → **3.4 ms** *(82.2)* | 332.7 → 4.4 ms *(5.6)* | 12.0 → 10.0 ms | 42.3 → 2.9 ms | 111.9 → 98.6 ms | 130.0 → 126.1 ms |
| `django` (2,826 `.py`) | 10,878.5 → 59.7 ms | 11,810.0 → **48.2 ms** *(1,952.2)* | 11,579.3 → `107.9 ms` *(65.0, **LOSS**)* | 4.4 → 2.7 ms | 25.7 → 3.0 ms | 767.9 → 740.1 ms | 131.3 → 128.5 ms |

![v1.4.4 Tier 1 latency](benchmarks/results/2026-12-26-v144-run-a/latency.png)

---

### TypeScript Tier 1 (`honojs/hono` `v5.0.6`, `2026-12-26-v144-ts`)

Ground truth extracted independently via TypeScript `5.8.3` Compiler API on Node `v24.20.0` (`ts_symbols.mjs`). Scope: `outline`, `slice`, `search` only (`callers:`/`impact:` for TS are out of scope).

| Query type | MemIR pass | Base pass | Both pass | Base o200k | MemIR o200k | o200k ratio | Cold → warm med | Losses / Note |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `outline` | **8/8** | 8/8 | 8 | 17,796 | 921 | **19.32×** | 8.8 → 5.9 ms | 0 |
| `slice` | 7/8 | 8/8 | 7 | 4,493 | 1,641 | **2.74×** | 37.1 → 2.3 ms | **1 completeness FAIL** (`hono-ts-slice-02`, missing 69/69 lines) |
| `search_files` | 5/5 | 5/5 | 5 | 380 | 605 | **0.63×** | 162.7 → 142.3 ms | **5 LOSS** |
| `search_regex` | 2/2 | 2/2 | 2 | 224 | 318 | **0.70×** | — | **2 LOSS** |
| `search_glob` | 1/1 | 1/1 | 1 | 233 | 246 | **0.95×** | — | **1 LOSS** |
| **ALL (TS)** | **23/24 (95.8%)** | **24/24** | **23** | **23,126** | **3,731** | **6.20×** | — | **1 FAIL + 8 byte LOSS** |

---

### Private-Repository Read-Only Aggregates (`2026-12-26-v144-private`)

Measured in strict `CODEMODE_MODE=readonly` across 5 local repositories (`855` source files, `83.07 MB` total) with pre/post `.memir/` snapshots confirming **0 repo writes** on every repository. Aggregates only — no repository names, paths, symbols, or snippets are stored.

| Anon ID | Source files | Source size | Top extensions | `map` cold → warm | `map` bytes (compression) | `outline` (5 files) o200k ratio | `slices` (5×80L) o200k ratio | `search` (3 generic) med | 0 writes |
|---|---:|---:|---|---:|---:|---:|---:|---:|---|
| `private-repo-01` | 453 | 72,083.8 KB | `.cjs`:196, `.tsx`:106, `.py`:64 | 7,055.4 → 50.2 ms | 8,643 B (8,540.3×) | 560.79× (10.6 ms) | 72.00× (4.9 ms) | 133.3 ms | YES |
| `private-repo-02` | 245 | 11,134.5 KB | `.luau`:241, `.py`:4 | 5,545.0 → 97.0 ms | 8,619 B (1,322.9×) | 46.41× (4.2 ms) | 39.71× (5.5 ms) | 118.6 ms | YES |
| `private-repo-03` | 103 | 1,011.1 KB | `.ts`:62, `.tsx`:34, `.py`:4 | 759.6 → 13.3 ms | 8,632 B (119.9×) | 63.12× (6.5 ms) | 7.06× (5.1 ms) | 122.4 ms | YES |
| `private-repo-04` | 33 | 413.7 KB | `.ts`:17, `.tsx`:15, `.hpp`:1 | 547.1 → 9.5 ms | 8,646 B (49.0×) | 67.49× (6.6 ms) | 4.75× (4.6 ms) | 115.5 ms | YES |
| `private-repo-05` | 21 | 424.7 KB | `.py`:21 | 269.6 → 15.6 ms | 8,648 B (50.3×) | 14.86× (5.6 ms) | 6.42× (4.8 ms) | 115.4 ms | YES |
| **Aggregate (5 repos)** | **855** | **83.07 MB** | Polyglot (`.cjs`/`.tsx`/`.ts`/`.luau`/`.py`) | **759.6 → 15.6 ms** med (`5/5` OK) | `~8.6 KB` capped | **`81.67×`** (`7,104` vs `580,201`) | **`25.92×`** (`22,388` vs `580,201`) | `118.6 ms` med | **5/5 YES** |

---

## Tier 2 — End-to-End Agent A/B Pilots (`2026-12-26-v144-pilot` & `2026-12-26-v144-live-pilot`)

**Status:** **Two pilot runs complete (`2 tasks × 2 arms × 2 pilot runs`, `n = 8` trials total; full 20-task multi-trial run pending).** Because sample size is small (`n = 2` trials/arm/task across 2 tasks), **no statistical significance claims** are made. Full reports: [`2026-12-26-v144-pilot`](benchmarks/results/2026-12-26-v144-pilot/tier2_report.md) · [`2026-12-26-v144-live-pilot`](benchmarks/results/2026-12-26-v144-live-pilot/tier2_report.md).

- **Model & runtime disclosure:** Executed via Antigravity `run_workflow` (`tier2/workflow.py`, model tier `"pro"`, observed model ID `gemini-helium-tiered-xhigh` on all 8 trials). Pilot 1 (`v144-pilot`) ran before `install_antigravity.py --write`; Pilot 2 (`v144-live-pilot`) ran after syncing `install_antigravity.py --write --auto` at `3754141` (`v1.4.4` rules/hooks and live `cm_helpers`/`memir` D1/D2 verified; the pre-restart IDE `server.py` process still kept `sym_max_lines=120` until IDE restart).
- **Blind grading & contamination audit:** **`8/8` PASS** (hidden pytest + post-hoc caps), **`0/4` baseline contaminated** (`code_mode_hits = []`).

| Pilot / Task (`repo` / kind) | Arm | Pass | Contam | Turns | Work Calls | Wall (s) | Fresh In | Cache Read | Output Tok | Total Tok | Billable Eq (`1×in+0.1×cache+4×out`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| *Pilot 1* `req-bug-proxy-auth-unquote` (`requests`) | Baseline | PASS | No | 8 | 16 | 52.0 | 58,836 | 275,431 | 7,192 | 341,459 | 115,147 |
| *Pilot 1* `req-bug-proxy-auth-unquote` (`requests`) | **MemIR** | PASS | No | **6** | **8** | 56.0 | **55,345** | **214,291** | 8,099 | **277,735** | **109,170** (`-5.2%`) |
| *Pilot 1* `flask-ref-split-blueprint-path` (`flask`) | Baseline | PASS | No | 7 | 13 | 47.0 | 51,908 | 219,500 | 6,156 | 277,564 | 98,482 |
| *Pilot 1* `flask-ref-split-blueprint-path` (`flask`) | **MemIR** | PASS | No | 7 | **8** | 53.0 | **51,799** | 228,087 | 7,618 | 287,504 | 105,080 (`+6.7%` **LOSS**) |
| *Pilot 2 (v1.4.4 synced)* `req-bug-proxy-auth-unquote` | Baseline | PASS | No | 7 | 14 | 49.0 | 57,447 | 263,599 | 6,904 | 327,950 | 111,423 |
| *Pilot 2 (v1.4.4 synced)* `req-bug-proxy-auth-unquote` | **MemIR** | PASS | No | 7 | **13** | 104.0 | 59,580 | 278,419 | 8,790 | 346,789 | 122,582 (`+10.0%` **LOSS**) |
| *Pilot 2 (v1.4.4 synced)* `flask-ref-split-blueprint-path` | Baseline | PASS | No | 8 | 14 | 57.0 | 55,470 | 260,042 | 7,098 | 322,610 | 109,866 |
| *Pilot 2 (v1.4.4 synced)* `flask-ref-split-blueprint-path` | **MemIR** | PASS | No | **7** | **8** | 58.0 | **51,849** | **234,187** | 8,563 | **294,599** | **109,520** (`-0.3%`) |
| **Combined Pilots (`n=8` trials)** | **Base → MemIR** | **4/4 → 4/4** | **0** | **30 → 27 (`-10.0%`)** | **57 → 37 (`-35.1%`)** | **205 → 271 s (`+32.2%` LOSS)** | **223,661 → 218,573 (`-2.3%`)** | **1,018,572 → 954,984 (`-6.2%`)** | **27,350 → 33,070 (`+20.9%` LOSS)** | **1,269,583 → 1,206,627 (`-5.0%`)** | **434,918 → 446,352 (`+2.6%` LOSS)** |

---

## Tier 1 Baseline Archive — `v1.4.3` (`2026-12-19-run-a`, verified by `run-b`)

### Headline Summary (Wins & Losses)

| Metric Family | MemIR-MCP `v1.4.3` | Baseline (Emulated Built-ins) | Outcome / Note |
|---|---:|---:|---|
| **Context cost (`ALL`, n=95 both-pass)** | `90,028 B` · `24,812` o200k · `95` calls | `886,484 B` · `225,690` o200k · `247` calls | **`9.10×` fewer o200k tokens**, `2.60×` fewer calls (`27/95` per-query losses on tiny search/diff/map queries) |
| **Answer completeness (120 queries)** | `95 / 120` (`79.2%`) | `120 / 120` (`100%`) | **LOSS on completeness:** 25 MemIR failures mainly from 8.8 KB / 24 KB inline caps (`map` 1/9, `diff` 5/9, `callers` 14/18, `impact` 9/12); baseline grep is uncapped |
| **`callers:` accuracy vs. `jedi` (60 syms, fn-level)** | P `0.531` · R `0.643` · F1 `0.546` | grep oracle P `0.515` · R `0.733` · F1 `0.551` | Higher precision, **lower recall/F1** on high-fan-in (`18/60` truncated); file-level F1 **MemIR `0.593` vs. `0.571`** |
| **Multi-hunk edit (`5` hunks / `3` files + verify)** | `1` call · `1,389 B` · rollback **100% atomic** | `6` calls · `621 B` · failure leaves **3 files modified** | Saves 5 tool calls/turns and guarantees atomic rollback; **more bytes** on success |
| **Session replay (10 calls, 4 repeats)** | `14,236 B` (`4,014` o200k) with dedup on | `19,859 B` (`5,731` o200k) with dedup off | **`-28.3%` bytes / `-30.0%` o200k** |
| **Resident `tools/list` schema (`v1.4.3`)** | `split` `2,866 B` (`749` o200k) · `readonly` `1,238 B` (`348`) | — | Confirmed identical to `v1.4.0` probe |
| **Reproducibility (`run-a` vs. `run-b`)** | `0` differences across `240` query + `60` accuracy + `4` edit + `20` replay + `3` schema rows | — | Verified bit-for-bit on all non-latency fields |

### Context Cost & Completeness by Query Type (`2026-12-19-run-a`)

Cost is summed **only over queries both arms passed**; failed answers are never counted as wins. Tokens are `tiktoken` proxies (`o200k_base` / `cl100k_base`).

| Query type | MemIR pass | Base pass | Both pass | Base o200k | MemIR o200k | Base calls | MemIR calls | o200k ratio (base/MemIR) | MemIR cost losses |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `impact` | 9/12 | 12/12 | 9 | 45,085 | 1,466 | 69 | 9 | **30.75×** | **1 LOSS** |
| `callers` | 14/18 | 18/18 | 14 | 61,026 | 3,605 | 73 | 14 | **16.93×** | 0 |
| `outline` | 21/24 | 24/24 | 21 | 95,873 | 7,590 | 24 | 21 | **12.63×** | 0 |
| `slice` | 21/24 | 24/24 | 21 | 18,981 | 5,189 | 46 | 21 | **3.66×** | 0 |
| `search_glob` | 3/3 | 3/3 | 3 | 412 | 271 | 3 | 3 | **1.52×** | **2 LOSS** |
| `diff` | 5/9 | 9/9 | 5 | 2,765 | 2,853 | 7 | 5 | **0.97×** | **3 LOSS** |
| `search_regex` | 6/6 | 6/6 | 6 | 447 | 550 | 6 | 6 | **0.81×** | **5 LOSS** |
| `search_files` | 15/15 | 15/15 | 15 | 876 | 1,166 | 15 | 15 | **0.75×** | **15 LOSS** |
| `map` | 1/9 | 9/9 | 1 | 225 | 2,122 | 4 | 1 | **0.11×** | **1 LOSS** |
| **ALL** | **95/120** | **120/120** | **95** | **225,690** | **24,812** | **247** | **95** | **9.10×** | **27 LOSS** |

![Tier 1 context cost](benchmarks/results/2026-12-19-run-a/cost.png)

### Latency Highlights (`cm_read` over stdio, `2026-12-19-run-a` medians)

Cold = fresh `server.py` process + deleted `.memir/` + isolated compact-epoch file (OS page cache not purged; see [Limitations](docs/benchmarks/limitations.md)).

| Repo | `map` cold → warm | `callers` cold → warm | `impact` cold → warm | `outline` cold → warm | `slice` cold → warm | `search_files` cold → warm | `diff` cold → warm |
|---|---:|---:|---:|---:|---:|---:|---:|
| `requests` (37 `.py`) | 472.7 → 22.0 ms | 298.8 → 22.8 ms | 285.2 → 3.1 ms | 6.2 → 5.3 ms | 121.4 → 8.3 ms | 207.0 → 181.0 ms | 194.4 → 190.6 ms |
| `flask` (83 `.py`) | 386.4 → 16.7 ms | 704.3 → 82.2 ms | 619.5 → 5.6 ms | 11.5 → 11.6 ms | 82.3 → 4.1 ms | 129.1 → 117.1 ms | 209.9 → 217.5 ms |
| `django` (2,826 `.py`) | 15,617.5 → 90.9 ms | 18,159.2 → 1,952.2 ms | 16,412.5 → 65.0 ms | 7.8 → 5.5 ms | 116.7 → 5.4 ms | 1,361.3 → 1,343.2 ms | 245.8 → 236.6 ms |

![Tier 1 latency](benchmarks/results/2026-12-19-run-a/latency.png)

### One-Command Tier 1 Reproduction

```bash
pip install -r benchmarks/memir_bench/requirements.txt
python -m benchmarks.memir_bench fetch
python -m benchmarks.memir_bench tier1 --run-id my-run
python -m benchmarks.memir_bench tier1 --heldout --run-id my-heldout
python -m benchmarks.memir_bench tier1 --heldout2 --run-id my-heldout2
python -m benchmarks.memir_bench repro 2026-12-26-v144-run-a my-run
python -m benchmarks.memir_bench ts-fetch && python -m benchmarks.memir_bench ts-tier1 --run-id my-ts
python -m benchmarks.memir_bench check-paths
```

---

## Historical / Author-Run Results

> The sections below are preserved verbatim from the earlier `BENCHMARKS.md` (measured on `1.0.x`–`1.4.0` builds on the author's machine prior to the reproducible `MemIR-Bench` harness above).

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
