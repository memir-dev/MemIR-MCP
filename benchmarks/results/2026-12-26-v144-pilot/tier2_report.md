# MemIR-Bench Tier 2 Pilot Report — `2026-12-26-v144-pilot`

> **Pilot scope & caveats:** `2 tasks × 2 arms × 1 trial` (`n = 4` trials total) executed via Antigravity `run_workflow` (`benchmarks/memir_bench/tier2/workflow.py`) on model tier `"pro"` (observed model ID on all 4 trials: `gemini-helium-tiered-xhigh`). Because `n = 1` per arm per task, **no statistical significance claims** are made. Per the v1.4.4 swarm spec, `install_antigravity.py` was not run during this swarm, so the MemIR arm used the live installed Antigravity `code-mode` MCP server (`v1.4.3`), and both arms received the host `SessionStart` hook (disclosed in [`docs/benchmarks/limitations.md`](../../../docs/benchmarks/limitations.md)).

## Contamination & Blind Grading Summary

- **Pass rate (blind hidden pytest + caps `<= 40` calls / `<= 900 s`):** Baseline `2/2` (`100%`) · MemIR `2/2` (`100%`)
- **Baseline contamination audit (`code-mode` MCP tools or `cm_helpers.py`):** **`0 / 2` contaminated** (`code_mode_hits = []` on both baseline trials)
- **MemIR tool usage verified:** Both MemIR trials actively used `cm_read` (4 calls each) and `py_exec` (3 calls each).

## Per-Trial Telemetry (Real Antigravity `transcript_full.jsonl` Tokens)

| Task | Repo / Kind | Arm | Pass | Contaminated | Turns | Work Calls | Wall (s) | Tool Out (B) | Fresh In | Cache Read | Output Tok | Total Tok | Billable Eq (`1×in+0.1×cache+4×out`) |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `req-bug-proxy-auth-unquote` | `requests` (bugfix) | Baseline | PASS | No | 8 | 16 | 52.0 | 34,036 | 58,836 | 275,431 | 7,192 | 341,459 | 115,147 |
| `req-bug-proxy-auth-unquote` | `requests` (bugfix) | **MemIR** | PASS | No | **6** | **8** | 56.0 | 40,682 | **55,345** | **214,291** | 8,099 | **277,735** | **109,170** (`-5.2%`) |
| `flask-ref-split-blueprint-path` | `flask` (refactor) | Baseline | PASS | No | 7 | 13 | 47.0 | 20,694 | 51,908 | 219,500 | 6,156 | 277,564 | 98,482 |
| `flask-ref-split-blueprint-path` | `flask` (refactor) | **MemIR** | PASS | No | 7 | **8** | 53.0 | **17,888** | **51,799** | 228,087 | 7,618 | 287,504 | 105,080 (`+6.7%` **LOSS**) |

## Combined Pilot Totals (`n = 2` tasks, `1` trial/arm)

| Metric | Baseline | MemIR | Delta | Outcome |
|---|---:|---:|---:|---|
| Hidden tests passed / contaminated | `2/2`, `0` contam | `2/2`, `0` contam | Parity | Clean |
| Work tool calls | `29` (mean `14.5`) | **`16`** (mean `8.0`) | **`-44.8%`** | Win |
| LLM turns | `15` | **`13`** | **`-13.3%`** | Win |
| Total tokens (`in + cache + out`) | `619,023` | **`565,239`** | **`-8.7%`** | Win |
| Fresh input tokens | `110,744` | **`107,144`** | **`-3.3%`** | Win |
| Cache read tokens | `494,931` | **`442,378`** | **`-10.6%`** | Win |
| Output tokens (thinking + tool args) | `13,348` | `15,717` | `+17.7%` | **LOSS** (`py_exec` scripting + xhigh thinking) |
| Billable eq (`1×in + 0.1×cache + 4×out`) | `213,629` | `214,250` | `+0.3%` | **Slight LOSS / parity** (`-5.2%` on `requests`, `+6.7%` on `flask`) |
| Wall-clock time | `99.0 s` (mean `49.5 s`) | `109.0 s` (mean `54.5 s`) | `+10.1%` | **LOSS** |

**Takeaway:** On this 2-task pilot (`xhigh` thinking model), MemIR cut work tool calls by `-44.8%` and total tokens by `-8.7%` with zero contamination and 100% pass rate, but higher output tokens (`+17.7%`, weighted `4×` in billable eq) from generating `py_exec` scripts and reasoning turned billable eq slightly negative on the medium `flask` task (`+6.7%`) and near parity overall (`+0.3%`). A multi-trial full 20-task run is needed for statistical conclusions.
