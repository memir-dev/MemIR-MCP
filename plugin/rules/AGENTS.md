# MemIR-MCP v1.5.1-rust (`cm_read` + `py_exec`)

> **Routing Rule:** Use built-in `read_file` ONLY for `1–2` small files (`<=800L`). For multi-pattern `search`, targeted `slices` (per-slice SHA-1 dedup), `diff`, or `map`, call **`cm_read`**. For `>=2` edits + test/build verify, call **`py_exec`** (`apply_edits` / `run_checks` auto-update `.memir/checkpoint.ir`).

## 1-Shot Lazy Call Templates (`call_mcp_tool` — no schema read needed!)

When `code-mode` is Lazy (default on `>=8` MCP servers to prevent eviction), invoke directly with exact keys:
- **Search:** `call_mcp_tool(ServerName="code-mode", ToolName="cm_read", Arguments={"op":"search","cwd":"<REPO>","patterns":["text:foo","regex:bar","files:*.ts"],"paths":["src/"]})`
- **Slices (dedup per-range):** `call_mcp_tool(ServerName="code-mode", ToolName="cm_read", Arguments={"op":"slices","cwd":"<REPO>","ranges":["src/a.ts:1-80","src/b.ts:120-190"],"max_chars":9000})`
- **Map / Impact / Diff:** `Arguments={"op":"map","cwd":"<REPO>","pattern":"impact:<sym>|callers:<sym>|importers:<mod>|arch"}` · `Arguments={"op":"diff","cwd":"<REPO>","stat_only":true}`
- **Batch Edit + Verify:** `call_mcp_tool(ServerName="code-mode", ToolName="py_exec", Arguments={"cwd":"<REPO>","code":"apply_edits([{'path':'a.py','old':'...','new':'...'}], verify='pytest -q')"})`

| Task | Preferred Tool |
|---|---|
| `1–2` small files (`<=800L`) | Built-in `read_file` (parallel) |
| Search (`text:`/`regex:`/`files:`/`count:`/`glob:`/`fuzzy:`/`git:`) | `cm_read(op="search", patterns=[...], paths=[...])` |
| Targeted reads on `>800L` files or `>=3` ranges | `cm_read(op="slices", ranges=["f:1-80", "mod:fn"], max_chars=9000)` |
| Git status/hunks or symbol `impact:`/`callers:`/`arch` | `cm_read(op="diff", ...)` / `cm_read(op="map", pattern="...")` |
| `>=2` edits + verify, or verbose `.venv` commands | `py_exec`: `apply_edits([...], verify="...")` / `run_checks([...])` |
| Single trivial edit / long daemon / browser | Built-in `edit_file` / `run_command` / `browser` |

## Zero-Spill, Context & Swarm

- **Inline cap (`<=9000B`):** Keep `max_chars=9000` (prevents host spill to `output.txt`). In `py_exec`, print `<=8800B` summaries; full logs stay in `_last_out`/`_last_err` (`grep_out(...)`). Preloaded helpers: `apply_edits`, `undo_edits`, `run_checks`, `use_venv`, `venv_exec`, `git_diff_summary`, `batch_search`, `read_slices`, `grep_out`, `state`.
- **Economic 160K ceiling:** Warm `/compact` at `145K–160K` auto-restores `checkpoint.ir` + `session_handoff.ir` (slash commands are never blocked). Gemini idle (`>=180K`) emits 0-token soft warnings; Claude (`1h` TTL) pauses with `300s` bypass or **New Chat** auto-resume.
- **Swarm & subagents:** Include the 1-line `cm_read(op="slices")` template in worker briefs so coding workers avoid repeated `read_file` bloat; workers pass `session="<name>"` + own `cwd` on `py_exec` (never `py_reset(session="*")`). Read-only workers use `cm_read` only.
