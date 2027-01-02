# MemIR Code Mode (`code-mode`)

Native Rust (`Tree-sitter`) code intelligence, lazy persistent Python execution, prompt-cache circuit breaker, and context window quota auditor for Google Antigravity (`v1.5.1`).

## Quick Actions (Slash Commands & Starter Prompts)

Open a **New Chat** after installing or updating so Antigravity indexes the bundled skills:

- **`/codemode-prompt`** — Act as a Zero-Guess Prompt Architect: inspect repo/context facts first, ask 2–5 high-leverage clarifying questions without guessing, compile a dense `[Compiled Self-Prompt Contract]` (`<= 900 B`), and execute accurately in one smooth pass.
- **`/codemode-audit`** — Profile live session token usage, prompt-cache hit rate, remaining cache TTL, tool spills (`> 8.8 KB`), and the **per-file context-hog leaderboard** via `context_audit.py` (`0` repo writes, secret-scrubbed).
- **`/codemode-setup`** — Run `install_antigravity.py --doctor`, switch `auto` / `eager` / `lazy` / `readonly` modes, or tune Cache Guard TTL, `--hud`, and toast preferences.
- **`/codemode-handoff`** — Package zero-loss `session_handoff.ir` recovery bundles (`5.5 KB` in-place post-`/compact` restore), curate `.memir/memory.ir`, or write `.memir/tasks/<worker>.md` specs for warm subagent reuse.

## Automatic 0-Token In-Chat Guard Cards

The `PreInvocation`, `PreToolUse`, and `Stop` hooks in `hooks.json` render inline **`[CodeMode Context Guard]`** gray cards using `metadata.user_markdown` (`systemMessage: ""` on normal turns — **0 prompt tokens** and **0 prefix-cache invalidations**):

- **Automatic Top Context-Hog Surfacing**: Calls out the top 2–3 files consuming your context window when crossing `>= 120K`, on sudden single-step file-read spikes (`+18K` tokens), and alongside `155K` / `220K` / `Delegate Long Work` cards.
- **Stay-In-One-Chat `/compact` Restore (`<= 5.5 KB`)**: Automatically restores `.memir/memory.ir`, `.memir/checkpoint.ir`, `@active_files`, `@recent_prompts`, and `@last_outcome` 1-shot right after `/compact`.
- **Model-Aware Cache Guard & Subagent Isolation**: Uses 2-phase `SessionStart` + Turn-0 `PreInvocation` isolation so subagents receive `0 B` startup clutter, exempts `/compact` & `/clear` from blocking, defaults Gemini to 0-token soft warnings + auto-saved `session_handoff.ir` (opt-in `--hard-cold-breaker`), and keeps Claude `1h` hard-pause with a `300s` re-submit or `!` bypass.
- **GUI & Swarm Isolation Gates**: Prompts once with atomic debounce before launching heavy browser automation (`>= 120K`) or `/swarm` (`>= 170K`) on a bloated coordinator prefix.

## Core MCP Tools (`2,866 B` Total Schema)

Registered globally in `~/.gemini/config/mcp_config.json` by `install_antigravity.py --write --auto` so tool names (`cm_read`, `py_exec`, `py_reset`) remain stable across Eager (`< 8` MCP servers) and Lazy (`>= 8` MCP servers via `call_mcp_tool`) modes:

| Tool | Schema | Purpose |
| :--- | :---: | :--- |
| `cm_read` | `1,236 B` | Static read-only PageRank RepoMap (`impact:<sym>`, `callers:<sym>`, `calls:<sym>`), outlines, multi-pattern search, git diff, and session-deduped line slices |
| `py_exec` | `1,138 B` | Persistent Python worker with `27` helpers, atomic `apply_edits(..., verify=...)`, `.venv` auto-detection, and `drop_vars()` RAM hygiene |
| `py_reset` | `488 B` | Reset isolated worker state (`default` or named `/swarm` sessions) |

## Diagnostics

```powershell
python -u install_antigravity.py --doctor
```
