# MemIR-MCP v1.4.4 (`cm_read` + `py_exec`) — Split-Privilege, MemIR & Context-Budget Routing

> **Golden Rule:** Built-in `read_file` is locally allowlisted (**0 ms cloud review**, `<=800L` / `46 KB`). Use parallel `read_file` for `1–2` known small files in 1 step. For batched reads/searches/maps/slices/diffs, Plan Mode, or read-only workers, use **`cm_read`** (`readOnlyHint: true`, 0 exec). For multi-file edits + `verify`, `.venv` `run_checks`, or RAM logic, use **`py_exec`**.

| Task | Preferred Tool |
|---|---|
| `1–2` known small files (`<=800L`) or known line ranges | Built-in `read_file` (parallel in 1 step) |
| `>=2` searches (`text`/`regex`/`glob`/`fuzzy`/read-only `git`/diff) | `cm_read(op="search"|"diff", ...)` (`files:`/`count:`, dir `paths`, `stat_only`) |
| Unknown/large files (`>800L`) or `>=3` files to map/slice | `cm_read(op="map"|"outline"|"slices", ...)` (`f:1-40` or `mod:Class.fn`) |
| `>=2` hunks/files in one turn, or edit + inline `verify` | `py_exec`: `apply_edits([{"path": "a.py", "old": "...", "new": "..."}], verify="...")` |
| Verbose test/lint/build commands or `.venv` tools | `py_exec`: `run_checks([...])` (`<=8.8 KB` cap, auto `.venv`), `use_venv()`, `venv_exec()` |
| Single trivial edit / long-running daemon / browser | Built-in `edit_file` / `run_command` / `browser` |

## Context & Cache Discipline (Economic 160K Ceiling)

1. **2-Step Trace (No Serial Read Streaks):** On `>=15`-file repos, never chain `>2` sequential single-file reads. Step 1: `cm_read(op="map", pattern="impact:<sym>")` (2-hop callers + tests). Step 2: batch target bodies in `cm_read(op="slices", ranges=["f1:10-90", "f2:fn2"], max_chars=9000)` (fits under ~10-12 KB inline host cap; `<=350L`/call).
2. **File-Pointer Swarm & Warm Subagent Reuse:** Write worker specs to `.memir/tasks/<worker>.md` in 1 batch and send ONLY a 2-line file pointer. Workers write logs to `.memir/tasks/<worker>.out.md` and post `<=8` summary lines. Prefer `/compact` before `/swarm` at `>=170K`. At `>=120K` with `>5` steps left, reuse 1 subagent via `send_message` while `<110K` (never kill `invoke_subagent`; only remove `/swarm` daemons or `py_reset` worker sessions at completion).
3. **Batch Edits & Capped Checks:** Group `>=2` hunks/files + `verify` into 1 `py_exec` `apply_edits(...)` call (when enabled). Run verbose test/build suites via `py_exec` `run_checks()` instead of raw `run_command`.
4. **Stay-In-Chat `/compact` & Resume (`<=5.5 KB`):** `apply_edits`/`undo_edits`/`run_checks` auto-update `.memir/checkpoint.ir` (`<=1.2 KB`, off in `--readonly`). Warm `/compact` at `145K–160K` auto-restores `checkpoint.ir` + `session_handoff.ir` in-place; never re-read unchanged files. Identical `cm_read` calls dedup automatically (re-call once for full output).
5. **Warm `/compact` vs Cold TTL (`@pending_prompt`):** Past hard idle TTL (`30m` Gemini / `1h` Claude on `>=180K`), re-submit `/compact` within 120s to stay in-chat, or open a **New Chat** (`session_handoff.ir` auto-resumes; if `@pending_prompt` is present on `.`, `ok`, or `tiep`/`tiếp`, execute it immediately).
6. **Mega-Turn Stage Boundary:** On multi-stage turns (`>40` tool steps on high context), persist state to `.memir/` and pause at stage boundaries (after unit tests pass, before GUI/browser runs or long benchmarks) so the user can Warm `/compact`.

## Quick Signatures & Rules

1. **Startup snapshot first:** Read `[code-mode startup snapshot]` before calling `tree()`, `ls`, or `git status`. Pass `cwd` on the first `py_exec` call.
2. **Forgiving `apply_edits` syntax:**
   - Flat: `apply_edits([{"path": "a.py", "old": "x = 1", "new": "x = 2"}], verify="pytest -q")`
   - Multi-hunk: `apply_edits([{"path": "a.py", "hunks": [{"old": "...", "new": "..."}, ("old2", "new2")]}], best_effort=True)`
   - Create: `apply_edits([{"path": "b.py", "create": "...", "overwrite": True}])`
   - Aliases: `path`/`file`, `hunks`/`edits`/`changes`, `target`/`old`/`old_str`/`search`, `replacement`/`new`/`new_str`/`replace`. Duplicate `path` entries auto-merge in order. Revert via `undo_edits()`. Never mutate in Plan Mode.
3. **27 preloaded helpers (no imports):** `find_files`, `grep`, `fuzzy_files`, `git` (read-only), `git_diff_summary` (`stat_only=True` for mega-diffs), `batch_search`, `outline`, `read_slices`, `repo_map`, `slice_symbol`, `find_symbol_callers`, `find_symbol_impact`, `update_map_summaries`, `pack_handoff`, `lint_symbol_names`, `apply_memory_delta`, `apply_edits`, `undo_edits`, `run_checks`, `use_venv`, `venv_exec`, `grep_out`, `read_json`, `tree`, `state`, `drop_vars`, `strip_ansi`.
4. **Zero-spill budget (`<=8800B`; `~9000B` inline / `<=24000B` max for `slices`):** Print summaries only; full streams stay in `_last_out`/`_last_err` (`grep_out(...)`). Free heavy RAM vars via `drop_vars('img')` or `drop_vars(keep=['edits'])`. Never `print()` full source files in `py_exec`.
5. **Hot-reload & resets:** Local `.py` modules + `cm_helpers.py` auto-reload live; pass `reset=True` to clear RAM + run in 1 call, or `session="<name>"` for parallel work. Past `>150K` tokens, delegate bulk screenshot/image checks to a subagent returning text-only findings.
6. **Eager / Lazy:** Use `mcp_code-mode_cm_read` / `mcp_code-mode_py_exec` when Eager, or `call_mcp_tool(ServerName="code-mode", ToolName="cm_read"|"py_exec", Arguments=...)` when Lazy. On `tool ... is not enabled`, use the sandbox CLI and suggest `python install_antigravity.py --write --eager`.
7. **Swarm & Sandbox CLI:**
   - **Parallel workers (`share|branch`):** Pass `session="<name>"` (or `Swarm worktree:` name) + own `cwd` on `py_exec` (16-session LRU; colliding `default` calls auto-isolate). Workers never call `py_reset(session="*")`.
   - **Read-only workers, Plan Mode & `flash-lite`:** Use static `cm_read` only.
   - **No-MCP CLI:** `python ~/.gemini/config/plugins/code-mode/cm_helpers.py [--cwd DIR] map|search|outline|slices|edits|checks|diff ...`.
8. **MemIR v2 & `<verb>_<entity>` naming:** On `>=15`-file repos use `cm_read(op="map")` (`F`, `S` on `>=800L` files, `fn`, `< callers`, `> callees`, `T`, `route`), `pattern="callers:<sym>"`, `pattern="impact:<sym>"` (static heuristics — verify dynamic dispatch via tests), `pattern="handoff:<task>"` (`@dirty` + `@ckpt`), and `stale|lint|memory|delta`. Prefer `<verb>_<entity>` over bare `handle`/`process`/`helper`.
