---
name: codemode-audit
description: Audit context window usage, token quota, prompt-cache hit rate, remaining cache TTL, cold-cache misses, and identify which files or tool outputs are bloating context. Use whenever the user asks which files eat context window, checks token or cache quota, asks why a chat session is expensive or slow, checks whether to run Warm /compact vs open New Chat, or profiles a repository for large monolith files before reading code.
license: MIT
metadata:
  author: memir-dev
  version: "1.5.0"
---

# codemode-audit

Profile live session transcripts and workspace files with `context_audit.py` (`0` external dependencies, `0` repository writes, secret-scrubbed) to pinpoint what is consuming the context window and prompt-cache quota.

## When to Use

- The user asks which files, repeated reads, or commands are eating the context window or burning quota.
- The user asks for current session token usage, cache-hit percentage, billable quota equivalent, or remaining time before cache TTL expiry.
- The user asks whether they should run `/compact` right now, open a **New Chat**, or delegate work to a subagent.
- The user wants to audit a repository's always-on resident token tax (`AGENTS.md`, `CLAUDE.md`, `.cursor/rules`, `.memir/*`) and largest context-bomb source files.

## Steps

### 1. Run `context_audit.py` on the Target Workspace

Run the skill-bundled `scripts/run_audit.py` helper (or `~/.gemini/config/plugins/code-mode/context_audit.py` directly, falling back to `./context_audit.py` inside the `MemIR-MCP` repository). Do not read raw multi-megabyte `transcript.jsonl` files directly into chat context.

Run this command in the target workspace directory:

```bash
python -u -c "import os, subprocess, sys; cands = [os.path.expanduser('~/.gemini/config/plugins/code-mode/skills/codemode-audit/scripts/run_audit.py'), os.path.expanduser('~/.gemini/config/plugins/code-mode/context_audit.py'), 'context_audit.py']; s = next((p for p in cands if os.path.isfile(p)), cands[-1]); sys.exit(subprocess.call([sys.executable, '-u', s, '--workspace', os.getcwd(), '--top', '10', '--all-sessions']))"
```

Optional flags you can pass to `context_audit.py`:

- `--transcript <path>`: Audit a specific `transcript_full.jsonl` or `transcript.jsonl` file.
- `--top <N>`: Show the top `N` heaviest files and tools (default `10`, max `50`).
- `--json`: Return structured JSON when you need to filter or compare multiple transcripts programmatically.
- `--all-sessions`: Fall back to the most recent global Antigravity or Claude Code session if the current workspace has no matched session yet.

### 2. Interpret the Four Audit Sections

Present a concise, actionable breakdown from the script output without dumping raw JSON:

1. **Session Quota & Cache TTL State**:
   - **WARM** (`< 160K` context): Keep working normally; batch multi-file reads with `cm_read` and multi-hunk edits with `py_exec`.
   - **WARM** (`>= 160K` economic ceiling): Recommend Warm `/compact` at the current stage boundary (or hand off remaining `> 5` steps to a subagent via `.memir/tasks/<task>.md`).
   - **SOFT-COLD** (Gemini `5m-30m` idle at `>= 180K`): Warn that Gemini implicit cache is best-effort in this window; prefer **New Chat** if starting a new topic.
   - **COLD** (past hard TTL `30m` Gemini / `1h` Claude at `>= 120K`): Warn **against** running cold `/compact` (which re-sends the entire uncached history); recommend opening a **New Chat** (`session_handoff.ir` auto-resumes at `~$0.02`).
2. **Top Files Eating Context Window**:
   - Highlight files with `2x+` raw `read_file` calls (`Touches`) or `>= 3.5K` attributed tokens, and give the exact `cm_read(op="slices", ranges=[...])` or `cm_read(op="map", paths=[...])` replacement.
3. **Tool Output Spills (`> 8.8 KB`)**:
   - Flag noisy `run_command` / `Bash` / `grep_search` calls and show how `py_exec` `run_checks([...])` or `cm_read(op="diff", stat_only=True)` keeps full logs out of chat history.
4. **Workspace Resident Tax & Heavyweight Repo Files**:
   - Call out oversized always-on rule files (`AGENTS.md`, `CLAUDE.md`, `.cursor/rules`) and source files exceeding built-in `read_file` limits (`> 800` lines or `> 46 KB`).

### 3. Verify Zero Repository Pollution

`context_audit.py` is strictly read-only. Confirm `git status -sb` shows no untracked audit artifacts inside the user's repository.

## Gotchas

- Never open `transcript_full.jsonl` with `read_file` or `cat` in chat; doing so dumps tens of thousands of tokens into the very context window you are auditing. Always run `context_audit.py` so only the `< 3 KB` summary enters context.
- Token figures attributed per file combine observed inter-step context deltas (`+Delta_ctx`) with UTF-8 payload byte weights (`~3.8 B/token` fallback on the final step); report them as grounded estimates (`~X.XK tok`) while quoting session `input_tokens`, `cache_read_tokens`, and `output_tokens` as exact runtime counters.
- Respect secret redaction: if `context_audit.py` reports `[REDACTED_SECRET_FILE]`, never attempt to uncover or print `.env` or key filenames.
