# MemIR-MCP v1.5.0-rust (`cm_read` + `py_exec`)

> **Routing Rule:** Built-in `read_file` is allowlisted (`<=800L` / `46 KB`) — use parallel `read_file` for `1–2` known small files. Use **`cm_read`** (`readOnlyHint: true`, Plan-safe, `<=9000B` inline cap) for multi-pattern `search`, batched `slices`, `diff`, or symbol `map`. Use **`py_exec`** for `>=2` edits + `verify` (`apply_edits`) and verbose test/build commands (`run_checks`, auto `.venv`), which auto-update `.memir/checkpoint.ir`.

| Task | Tool |
|---|---|
| `1–2` known small files (`<=800L`) | Built-in `read_file` (parallel) |
| Batch search (`text:`/`regex:`/`files:`/`count:`/`glob:`/`fuzzy:`/`git:`), single-file or dir `paths` | `cm_read(op="search", patterns=[...], paths=[...])` |
| Targeted reads across large files (`>800L`) or `>=3` ranges | `cm_read(op="slices", ranges=["f:1-80", "mod:fn"], max_chars=9000)` |
| Git status/hunks (`stat_only=true` for overview, `paths=[...]` for hunks) | `cm_read(op="diff", paths=[...], stat_only=false)` |
| Callers/impact/importers/architecture on `>=15`-file repos | `cm_read(op="map", pattern="impact:<sym>\|callers:<sym>\|importers:<mod>\|arch")` |
| `>=2` edits/hunks + test/lint verify, or `.venv` commands | `py_exec`: `apply_edits([...], verify="...")` / `run_checks([...])` |
| Single trivial edit / long daemon / browser | Built-in `edit_file` / `run_command` / `browser` |

## Zero-Spill & Signatures

- **Inline cap (`<=9000B`):** Keep `cm_read` `max_chars=9000` (hard-clamped under host spill threshold). In `py_exec`, print concise summaries (`<=8800B`); full output stays in `_last_out`/`_last_err` (`grep_out(...)`).
- **`py_exec` helpers (preloaded, no imports):** `apply_edits([{"path": "a.py", "old": "...", "new": "..."}], verify="pytest -q")` (aliases: `file`, `hunks`/`edits`, `target`/`new`, `create`, `best_effort=True`; revert via `undo_edits()`), `run_checks([...])`, `use_venv()`, `venv_exec()`, `git_diff_summary()`, `batch_search()`, `read_slices()`, `grep_out()`, `drop_vars()`, `state()`. Always pass `cwd` on first call; local `.py` auto-reloads.
- **Eager / Lazy:** Call `mcp_code-mode_cm_read` / `mcp_code-mode_py_exec` directly when Eager, or `call_mcp_tool(ServerName="code-mode", ...)` when Lazy (default on `>=8` MCP servers to prevent budget eviction). CLI fallback: `python "$env:USERPROFILE\.gemini\config\plugins\code-mode\cm_helpers.py" [--cwd DIR] search|slices|diff|edits|checks ...`.

## Context, Cache & Swarm

- **Economic 160K ceiling:** Warm `/compact` at `145K–160K` auto-restores `checkpoint.ir` + `session_handoff.ir` in-place (slash commands like `/compact` and `/clear` are never blocked). Gemini idle turns (`>=180K`) emit 0-token soft warnings + auto-save handoff; Claude (`1h` TTL) hard-pauses with a `300s` re-submit bypass or **New Chat** auto-resume (`.` / `ok` / `tiep` runs `@pending_prompt`).
- **Swarm & subagents:** Write specs to `.memir/tasks/<worker>.md` and send a 2-line file pointer; workers pass `session="<name>"` + own `cwd` on `py_exec` (never `py_reset(session="*")`). Read-only/Plan workers use `cm_read` only.
