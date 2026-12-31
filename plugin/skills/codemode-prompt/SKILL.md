---
name: codemode-prompt
description: Clarify missing requirements with targeted questions without guessing, then compile a compact self-execution prompt contract before acting. Trigger ONLY when the user invokes /codemode-prompt or explicitly asks you to ask clarifying questions first, avoid guessing context, or design a self-prompt before executing.
license: MIT
metadata:
  author: memir-dev
  version: "1.5.0"
---

# codemode-prompt

Run **Ground -> Clarify -> Compile Contract -> Execute**: verify workspace facts first, ask concise high-leverage questions without guessing, lock a compact self-execution contract, and verify against it.

## When to Use

- The user invokes `/codemode-prompt` (or `/codemode-prompt --review`).
- The user explicitly asks to be asked clarifying questions first, not guess context, or design a self-prompt before executing.

Do not hijack normal direct requests meant for immediate execution.

## Steps

### 1. Silent Context Grounding

Inspect available facts first so you never ask lazy questions:

- **Code repo**: Run 1 bounded read-only lookup: `cm_read(op="map", cwd="<project_root>", max_chars=6000)` or `cm_read(op="search", cwd="<project_root>", patterns=[...], max_chars=6000)` (always pass explicit `cwd`).
- **Named large files**: Never pull full raw reads on files likely `> 800` lines or `> 46 KB`. Run `cm_read(op="outline", cwd="<project_root>", paths=["<file>"])` first, then `cm_read(op="slices", cwd="<project_root>", ranges=["<file>:start-end"])`.
- **Non-code tasks**: Review attached files, snippets, and thread constraints.

Find the **2 to 5 genuine decision gaps** only the user can decide (goal, scope, UX/style trade-offs, edge cases). If already unambiguous, skip Step 2.

### 2. Bounded Clarification (Zero Guessing)

Do not guess or modify files while critical ambiguity remains.

1. Open with 1 short sentence stating what you verified from the repo/context.
2. Ask **2 to 5 concise questions** in the user's language:
   - Prefer `ask_question` / `<Questionnaire>` with 2 to 4 concrete options per question (plus a delegate-to-agent option).
   - Otherwise number `1..N` with `A / B / C` options anchored to real project context for shorthand replies (`1A, 2C`).

### 3. Compile & Persist Contract (`<= 900 B`)

Synthesize user answers and grounded facts into a dense contract (zero roleplay fluff):

```markdown
**[Compiled Self-Prompt Contract]**
- **Objective & Deliverable**: <outcome, format, language>
- **Locked Decisions**: <user choices + delegated defaults>
- **Grounded Targets**: <exact paths/symbols or assets>
- **Hard Constraints & Non-Goals**: <invariants, untouched files>
- **Blast Radius & Gate**: <N files / non-destructive -> Smooth | >=5 core files / destructive / --review -> Review-First>
- **Acceptance Check**: <exact test command or checklist>
```

**Persistence & Hygiene** (only when `<repo>/.memir/` already exists and `--readonly` is NOT active):

- Never write custom tags into `.memir/checkpoint.ir` (overwritten on `apply_edits` / `run_checks`).
- Save the active contract (`<= 900 B`) to `.memir/tasks/<task-slug>.md` (indexed in `@tasks` across Warm `/compact` and subagent delegation; note `@tasks` keeps only `sorted(...)[:6]`, so prune stale specs or prefix active slugs if `>= 6` `.md` files exist).
- Persist enduring cross-session decisions to `.memir/memory.ir` via `apply_memory_delta(delta_text, root=".")` as pure-ASCII `!DECISION` / `!NEXT` lines (`<= 2 KB` total) rather than raw appends.
- Never create `.memir/` in a clean repo, and write `0` bytes under `--readonly`.
- Scrub all secrets (`Bearer`, `sk-`, `ghp_`, `AIza`, `AKIA`, PEM, DB URIs, `password=`/`secret=`/`token=`, `.env` values) to `[REDACTED]` before writing to disk.

### 4. Adaptive Execution Gate

Re-check blast radius **after** grounding and user answers:

- **Review-First Gate (Pause)**: Show `[Compiled Self-Prompt Contract]` and wait for approval if `--review` / "prompt only" was requested, blast radius hits **`>= 5` core files** or a breaking API/schema change, or actions are destructive/irreversible.
- **Smooth Flow (Default)**: Persist `.memir/tasks/<task-slug>.md` when eligible, execute edits and `Acceptance Check` in the same turn, and open your final reply with `[Compiled Self-Prompt Contract]` followed by verified results.

## Gotchas

- Skip Step 2 on already-specified requests.
- Keep contracts `<= 900 B`; every extra byte pays cache-read tax on later turns.
- Run `Acceptance Check` before claiming completion in Smooth Flow.
