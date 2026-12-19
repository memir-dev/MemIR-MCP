# Baseline policies (Tier 1)

The baseline arm emulates the built-in tools an Antigravity agent has without MemIR, with their
real limits, and applies one fixed, documented policy per query type. The goal is a *reasonable*
agent, not a strawman: where a careful agent would avoid reading whole files, so does the baseline.
Code: [`baseline.py`](../../benchmarks/memir_bench/baseline.py), [`policies.py`](../../benchmarks/memir_bench/policies.py).

## Emulated tools

| Tool | Behavior |
|---|---|
| `read_file(path, start, end)` | ≤ 800 lines **and** ≤ 46,080 bytes per call; output `Showing lines a-b of N` + `n: text`. Longer ranges need more calls. Counted unescaped (favors baseline). |
| `grep(pattern, glob, paths, files_only)` | ripgrep semantics over git-tracked files; `path:line:text`, or one path per line with `files_only` (`rg -l`). **No output cap** (favors baseline completeness). |
| `glob(pattern)` | list of matching git-tracked paths. |
| `list_dir(path)` | entries with sizes. |
| `run_command(argv)` | real subprocess, stdout+stderr, no cap. |
| `edit_file(path, old, new)` | single exact replacement; replies with a short -/+ diff. |

## Policies

| Query | Baseline policy | MemIR arm (per MemIR `AGENTS.md`) |
|---|---|---|
| outline F | `read_file` F, paging until EOF (an agent without an outline tool reads the file) | `cm_read(op="outline", paths=[F])` |
| slice F:S | `grep` for `def/class S` in F → `read_file` from the def line in 100-line chunks until the body has ended | `cm_read(op="slices", ranges=["F:Qual.name"])` |
| files referencing X | `grep -l \bX\b` | `cm_read(op="search", pattern="files:\bX\b")` |
| regex R | `grep R --glob *.py` | `cm_read(op="search", pattern="regex:R")` |
| glob G | `glob G` | `cm_read(op="search", pattern="glob:<basename>", paths=[<dir>])` (MemIR globs match basenames; the directory goes in `paths`) |
| callers of S | `grep \bS\s*\(` (minus def lines) → one `grep` of def/class lines per hit file to find enclosing functions | `cm_read(op="map", pattern="callers:<Qual.name>")` |
| impact of S | callers policy for S → callers policy for each hop-1 function → `grep -l` of all names in test dirs | `cm_read(op="map", pattern="impact:<Qual.name>")` |
| map P | `list_dir P` → one `grep` of top-level `def/class` lines per direct-child module | `cm_read(op="map", paths=[P])` |
| diff A..HEAD | `git diff --numstat A HEAD` (+ `git diff A HEAD` for the full variant). `--numstat` because plain `--stat` elides long paths at 80 columns. | `cm_read(op="diff", rev=A, stat_only=…)` |
| 5-hunk edit + verify | 5× `edit_file` + 1× `run_command(verify)` | 1× `py_exec("apply_edits([...], verify=...)")` |

## Accuracy baseline ("grep oracle")

For `callers` P/R/F1 the comparison arm is grep for `\bname\s*\(` with each hit's enclosing
function resolved by a perfect `ast` index — i.e. what an agent gets from grep if it then reads
every hit correctly. It uses the bare name, so it shares MemIR's name-collision weakness; it is a
reference point, not a strawman.

## Known ways these policies could be unfair

- The baseline never pays JSON-escaping bytes or tool-call framing; MemIR output is counted as the
  exact text returned. Both favor the baseline.
- The baseline's grep is uncapped, so it never fails a completeness check because of truncation,
  while MemIR enforces an 8,800 B (24,000 B for slices) inline cap. This favors baseline completeness
  and is the main reason MemIR can lose `search`/`map` checks.
- Real agents do not follow one fixed policy; Tier 2 measures real agent behavior.
