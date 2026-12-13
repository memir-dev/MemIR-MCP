# MemIR v1.3.1 — Tokenizer-Native Project IR & Naming Rules

> **Core Discipline:** Keep reads pure-ASCII, zero-spill (`<= 8,800 B`), and read-only via `ir_read`. Never overwrite hand-written user logic when using `ir_write(op="compile")`. Never dump full small files through an 8.8 KB-capped REPL — use parallel built-in `read_file` for whole small files (`<= 8`-file repos) and `ir_read(op="map"|"callers"|"slice"|"handoff")` on `>= 15`-file repos.

## 1. Tool Routing

| Task | Tool & Call |
|---|---|
| Understand unfamiliar repo (`>=15` files; on tiny `<=8`-file repos parallel `read_file` is faster) | `ir_read(op="map", cwd="<repo>", lod=0)` |
| Find caller files & line numbers (static heuristic; verify dynamic dispatch via tests) | `ir_read(op="callers", cwd="<repo>", target="<sym_or_mod:sym>")` |
| Trace a feature / 1-hop neighborhood (`< callers`, `> callees`) | `ir_read(op="map", cwd="<repo>", target="<keyword_or_mod:sym>", lod=1)` |
| Inspect 1 or multiple function bodies in 1 call | `ir_read(op="slice", cwd="<repo>", target="mod:fn1,mod:fn2")` or `paths=[...]` |
| Prepare subagent brief or post-`/compact` resume | `ir_read(op="handoff", cwd="<repo>", target="<task>", max_chars=6000)` |
| Check what changed since last checkpoint | `ir_read(op="delta", cwd="<repo>")` (after `ir_write(op="snapshot")`) |
| Find undocumented/changed hot functions | `ir_read(op="stale", cwd="<repo>")` -> enrich via `ir_write(op="cache")` |
| Record `!RULE`, `!DECISION`, `!DONE`, `!BUG`, `!NEXT` | `ir_write(op="memory", cwd="<repo>", payload="+ !RULE ...\n~ B1 ...")` |
| *(Experimental)* Generate boilerplate from `T` / `route` lines | `ir_write(op="compile", adapter="data_api", target_dir="...", dry_run=true)` first, then `dry_run=false` |
| Terminal Sandbox / no MCP | `python -m memir --cwd <repo> map|slice|handoff|stale|lint|delta|memory` (`compile` is experimental) |

## 2. Grammar Cheat Sheet (Pure ASCII, Telegraphic <= 12 words)

- `F <rel_path> (<N> sym) | <summary>`
- `fn <mod>:<Class.func>(args) L<start>-<end> < <callers> > <callees> | <summary>`
- `route <METHOD> <PATH> L<start>-<end> > <handler> | <intent>`
- `T <Model>(field type [pk|nn|uniq|fk], ...)` · `UI <Comp>(props; state) > <targets>` · `env <VAR> <req|opt>`
- Memory: `!RULE R1 ...`, `!DECISION D1 ...`, `!DONE X1 ...`, `!BUG B1 <sym> | ...`, `!NEXT N1 ...`
- Delta: `+ <line>`, `~ <id> <update>`, `- <id>`
- Never emit Unicode box-drawing (`├─`, `└─`, `←`, `→`) in MemIR records or summaries.

## 3. Function Naming Standard (`<verb>_<entity>`)

Write queryable symbol names so `ir_read(op="map")` and `ir_read(op="slice")` hit on the first try:
1. Prefer **`<verb>_<entity>[_<qualifier>]`** (e.g., `move_task`, `parse_csv_rows`, `revalue_fx_account`, `verify_jwt_token`).
2. Avoid bare generic names (`handle`, `process`, `helper`, `do_work`, `tmp`, `misc`, `utils`) for standalone functions.
3. Avoid duplicating identical top-level function names across `>= 3` unrelated files; qualify with the domain noun.
4. Keep a concise 1-line docstring (`<= 12` words) on hot functions (`>= 2` callers), or run `ir_read(op="lint")` to spot gaps.
5. Never remove `@memir:begin` / `@memir:end` markers in generated files; place all custom business logic **outside** the markers.
