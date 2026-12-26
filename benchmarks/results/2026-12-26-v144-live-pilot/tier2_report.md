# MemIR-Bench Tier 2 Pilot Report — `2026-12-26-v144-live-pilot`

> **Pilot scope & caveats:** Second pilot run (`2 tasks × 2 arms × 1 trial`, `n = 4` trials) executed via Antigravity `run_workflow` (`benchmarks/memir_bench/tier2/workflow.py`) on model tier `"pro"` (observed model ID on all 4 trials: `gemini-helium-tiered-xhigh`) after syncing the live Antigravity plugin via `install_antigravity.py --write --auto` at commit `3754141` (`v1.4.4`, `AGENTS.md` `v1.4.4` + hooks + `cm_helpers`/`memir` `v1.4.4` verified live via D1/D2 probes; note: the IDE's long-lived `server.py` stdio process was started prior to `--write`, so `server.py:1353` dynamic `sym_max_lines` waits for an IDE restart while D1/D2-notice/D3/D4/D5/Round-2 `cm_helpers`/`memir` and `v1.4.4` rules/hooks were active). Because `n = 1` per arm per task (`n = 2` combined with `2026-12-26-v144-pilot`), **no statistical significance claims** are made. Both arms received the host `SessionStart` hook (disclosed in [`docs/benchmarks/limitations.md`](../../../docs/benchmarks/limitations.md)).

## Contamination & Blind Grading Summary

- **Pass rate (blind hidden pytest + caps `<= 40` calls / `<= 900 s`):** Baseline `2/2` (`100%`) · MemIR `2/2` (`100%`)
- **Baseline contamination audit (`code-mode` MCP tools or `cm_helpers.py`):** **`0 / 2` contaminated** (`code_mode_hits = []` on both baseline trials)
- **MemIR tool usage verified:** `req-bug-proxy-auth-unquote` used `cm_read` (8 calls) + `py_exec` (4 calls); `flask-ref-split-blueprint-path` used `cm_read` (4 calls) + `py_exec` (4 calls).

## Per-Trial Telemetry (Real Antigravity `transcript_full.jsonl` Tokens)

| Task | Repo / Kind | Arm | Pass | Contaminated | Turns | Work Calls | Wall (s) | Tool Out (B) | Fresh In | Cache Read | Output Tok | Total Tok | Billable Eq (`1×in+0.1×cache+4×out`) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `req-bug-proxy-auth-unquote` | `requests` (bugfix) | Baseline | PASS | No | 7 | 14 | 49.0 | 43,254 | 57,447 | 263,599 | 6,904 | 327,950 | 111,423 |
| `req-bug-proxy-auth-unquote` | `requests` (bugfix) | **MemIR** | PASS | No | 7 | **13** | 104.0 | 49,775 | 59,580 | 278,419 | 8,790 | 346,789 | 122,582 (`+10.0%` **LOSS**) |
| `flask-ref-split-blueprint-path` | `flask` (refactor) | Baseline | PASS | No | 8 | 14 | 57.0 | 24,823 | 55,470 | 260,042 | 7,098 | 322,610 | 109,866 |
| `flask-ref-split-blueprint-path` | `flask` (refactor) | **MemIR** | PASS | No | **7** | **8** | 58.0 | **20,349** | **51,849** | **234,187** | 8,563 | **294,599** | **109,520** (`-0.3%`) |

## Combined Pilot Totals (`2026-12-26-v144-live-pilot`, `n = 2` tasks)

| Metric | Baseline | MemIR | Delta | Outcome |
|---|---:|---:|---:|---|
| Hidden tests passed / contaminated | `2/2`, `0` contam | `2/2`, `0` contam | Parity | Clean |
| Work tool calls | `28` (mean `14.0`) | **`21`** (mean `10.5`) | **`-25.0%`** | Win |
| LLM turns | `15` | **`14`** | **`-6.7%`** | Win |
| Total tokens (`in + cache + out`) | `650,560` | **`641,388`** | **`-1.4%`** | Slight win |
| Fresh input tokens | `112,917` | **`111,429`** | **`-1.3%`** | Slight win |
| Cache read tokens | `523,641` | **`512,606`** | **`-2.1%`** | Slight win |
| Output tokens (thinking + tool args) | `14,002` | `17,353` | `+23.9%` | **LOSS** (`py_exec` scripting + xhigh thinking) |
| Billable eq (`1×in + 0.1×cache + 4×out`) | `221,289` | `232,102` | `+4.9%` | **LOSS** (`+10.0%` on `requests`, `-0.3%` on `flask`) |
| Wall-clock time | `106.0 s` (mean `53.0 s`) | `162.0 s` (mean `81.0 s`) | `+52.8%` | **LOSS** (8 `cm_read` + 4 `py_exec` on `requests`) |

## Combined Across Both Pilots (`2026-12-26-v144-pilot` + `2026-12-26-v144-live-pilot`, `n = 8` trials)

- **Pass / contamination:** `8/8` PASS (`100%`), `0/4` baseline contaminated.
- **Work calls:** `57 → 37` (**`-35.1%`**) · **Turns:** `30 → 27` (`-10.0%`) · **Total tokens:** `1,269,583 → 1,206,627` (`-5.0%`) · **Cache read:** `1,018,572 → 954,984` (`-6.2%`).
- **Losses:** Output tokens `27,350 → 33,070` (**`+20.9%` LOSS**), Billable eq `434,918 → 446,352` (**`+2.6%` LOSS**), Wall time `205.0 s → 271.0 s` (**`+32.2%` LOSS**).
- **Takeaway:** On small/medium 1–2 file tasks under an `xhigh` thinking model, MemIR consistently cuts tool calls (`-35.1%`) and total/cache tokens (`-5.0%` / `-6.2%`) with zero contamination, but `4×`-weighted output tokens from `py_exec` scripting and over-exploring small repos (`requests`, 37 files) outweigh the input savings on billable eq (`+2.6%`). A full 20-task multi-trial run (including larger `django` multi-file tasks) is needed for statistical conclusions.
