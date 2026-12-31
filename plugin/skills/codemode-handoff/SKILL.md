---
name: codemode-handoff
description: Package zero-loss session handoffs before Warm /compact or New Chat, curate persistent architectural facts in .memir/memory.ir, or write compact .memir/tasks/<worker>.md file-pointer specs to delegate long multi-step work to warm-reused subagents at >= 120K context. Use whenever the user asks to save project memory, stay in one chat via Warm /compact, inspect session_handoff.ir, or delegate long tasks to a persistent subagent without bloating the coordinator context.
license: MIT
metadata:
  author: memir-dev
  version: "1.5.0"
---

# codemode-handoff

Preserve active task state across in-place **Warm `/compact`** (`<= 5.5 KB` auto-restore), **New Chat** transitions, and warm-reused subagent delegations using `MemIR-MCP`'s compact IR files (`session_handoff.ir`, `.memir/memory.ir`, `.memir/checkpoint.ir`, and `.memir/tasks/<worker>.md`) at minimal token cost.

## When to Use

- You want to stay in the **same chat thread** across a long session by running Warm `/compact` at `145K-160K` (`checkpoint.ir` + `session_handoff.ir` restore automatically in-place up to `5.5 KB`).
- Context reaches `>= 120K` with `> 5` steps remaining (or the **Delegate Long Work** card appears) and you want to offload multi-step work to 1 persistent subagent (`send_message` warm reuse while `< 110K`).
- The user wants to persist architectural rules, decisions, open bugs, or next milestones into `.memir/memory.ir`.
- The user wants to inspect or verify what `session_handoff.ir` or `cm_read(op="map", pattern="handoff:<task>")` carries.

## Steps

### 1. Respect `--readonly` and Clean-Repo Hygiene First

Before writing any file inside `<repo>/.memir/`:

- **Under `--readonly` mode**: Write `0` bytes inside the repository. Keep handoff notes inline or read existing state via `cm_read(op="map", pattern="handoff:<task>")`.
- **Clean repositories without `<repo>/.memir/`**: Do not create an untracked `.memir/` directory silently unless the user explicitly asked to save persistent project memory or task briefs in the repo. Automatic `session_handoff.ir` already falls back cleanly to `~/.memir-mcp/handoffs/<workspace_hash>.ir` and is restored automatically on both Warm `/compact` and **New Chat**.

### 2. Stay in One Chat via Warm `/compact` or Reuse 1 Persistent Subagent

Choose the cheaper path to keep working inside the current chat thread:

- **<= 5 steps left or `CRITICAL` work**: Finish the current milestone and run **Warm `/compact`** at `145K-160K` (`~$0.03`). `context_guard.py` automatically restores `<= 5.5 KB` (`memory.ir` + `checkpoint.ir` + `@active_files` + `@recent_prompts` + `@last_outcome`) on the very next turn inside the same chat, while `py_exec` keeps all live RAM variables and `.venv` state.
- **> 5 non-critical steps left (crunching tests, multi-file batch edits, or broad recon)**:
  1. Write a self-contained spec (`<= 1.5 KB`, scrubbed of secrets) to `.memir/tasks/<task-slug>.md` (`@goal`, `@files`, `@constraints`, `@budget: <= 8-12 tool steps`, `@output`). When fanning out parallel tracks, keep scopes non-overlapping (`2-4` tracks max; cap at `2-3` on high-thinking models).
  2. Pass **only a 2-line file pointer** when invoking the subagent (`"Read .memir/tasks/<task-slug>.md, execute within the step budget, write primary evidence (path:Lstart-Lend + raw check output + Unresolved gaps) to .memir/tasks/<task-slug>.out.md, and reply with a 2-sentence summary plus <=6 bullet lines."`).
  3. **Primary evidence and straggler guard**: Tell workers to verify claims directly against source files or command outputs (never assumptions) and return partial verified findings plus remaining gaps if they hit the step budget instead of looping. When parallel peers finish and one worker stalls, cancel the straggler and proceed with verified findings rather than stalling the coordinator.
  4. **Reuse warm, do not kill `invoke_subagent`**: Keep the subagent's `conversation_id` and reuse it via `send_message` across subsequent batches while its context is `< 110K` (`invoke_subagent` threads consume `0` tokens and `0` RAM when idle, whereas spawning a new one pays `~35K` uncached cold-spawn tax). At final completion, only remove persistent `/swarm` daemons or background bash servers and call `py_reset(session="*")` if parallel `py_exec` worker sessions were opened.

### 3. Curate Durable Project Memory (`.memir/memory.ir`)

Keep `.memir/memory.ir` pure-ASCII, dense, and under `2 KB` using tagged single-line records (picked up automatically by Warm `/compact`, `SessionStart`, and `session_handoff.ir`):

```text
!DECISION D1 Keep MCP tools/list strictly at 2,866 B (749 o200k_base tokens)
!RULE R1 PreInvocation normal steps emit systemMessage: "" to preserve prefix cache
!BUG B1 Fixed turn-start invocationNum=0 false fire on Delegate Long Work card
!NEXT N1 Run Tier 2 pilot (4 trials) and grade real transcripts
```

Never store API keys, tokens, `.env` values, connection strings, or trial-and-error logs in `.memir/memory.ir`.

### 4. Verify Handoff Readiness

Call `cm_read(op="map", pattern="handoff:<current task>")` (or run `context_audit.py --workspace .`) to confirm `@ckpt`, `@dirty`, `@recent_prompts`, and `!NEXT` entries resolve cleanly under `<= 5.5 KB`.

## Gotchas

- Never paste `50+` lines of code or test logs into a subagent prompt or `/swarm` message board; always use `.memir/tasks/<task>.md` file pointers.
- If the prompt cache is already **COLD** (idle past hard TTL: `30m` Gemini / `1h` Claude at `>= 180K`), either open a **New Chat** (`~$0.02`, auto-resumes `session_handoff.ir`) or re-submit `/compact` within `120s` if you explicitly choose to pay the 1-shot compaction cost to stay in the current chat window (`5.5 KB` state auto-restores in-place).
