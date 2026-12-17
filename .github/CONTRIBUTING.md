# Contributing to MemIR-MCP

Thanks for helping improve `MemIR-MCP`. The project stays fast, auditable, and
cheap in context tokens by holding a small set of strict engineering
invariants. Read these before opening a pull request.

## Non-Negotiable Invariants

1. **Zero third-party runtime dependencies (Python `>= 3.8` stdlib only)**
   - Everything under `server.py`, `worker.py`, `cm_helpers.py`, `http_server.py`,
     `memir/`, hooks, and installers must run on stock CPython `>= 3.8` with
     `0` `pip` packages.
   - Do not add `requirements.txt` runtime dependencies or non-stdlib imports.
     External tools like `rg` or `git` may only be used as optional subprocess
     accelerators with pure-Python fallbacks.

2. **Protect the MCP `tools/list` schema budget**
   - Default `--split` mode registers 3 tools totaling **`2,866 B`** JSON array
     (`2,862 B` sum: `cm_read=1,236 B`, `py_exec=1,138 B`, `py_reset=488 B`) —
     **`749` `o200k_base` tokens** (`348` tokens in `--readonly`).
   - Do not inflate tool descriptions, parameter schemas, or tool count unless
     the capability clearly pays for its per-turn token cost.
   - If a schema change is justified, explain the exact byte/token delta in your
     PR and update the budget assertions in `tests/test_context_guard.py`.
   - Keep `plugin/rules/AGENTS.md` at or below `6.4 KB`.

3. **Preserve security boundaries and guards**
   - **`--readonly` (`CODEMODE_MODE=readonly`):** Must maintain `0` `exec()` /
     `eval()`, `0` disk writes, and physically omit + reject `py_exec`,
     `py_reset`, and `ir_write`.
   - **`--sandbox` / `--guard`:** `worker.py` installs an irreversible
     `sys.addaudithook` closure before importing `cm_helpers` or running user
     code. Path checks inside the hook must call only captured C primitives
     (`nt` / `posix`) and pure string operations — never mutable `os.path` or
     `builtins`.
   - **File & traversal guards:** Keep workspace-root containment, symlink and
     Windows NTFS junction resolution, `.git` blocking (including case-folded
     `.GIT` and Windows trailing-dot `.git.`), NUL/ADS rejection, and default
     secret-file filters (`.env`, `*.pem`, `*.key`, `id_rsa`,
     `credentials.json`, `.ssh/`, `.aws/`, `.gnupg/`, `.kube/`) intact across
     `cm_read`, `ir_read`, `ir_write`, `apply_edits()`, and `git()`.

4. **Keep Core MCP separated from Optional host hooks**
   - **Core MCP (`server.py`, `worker.py`, `cm_helpers.py`, `memir/`):**
     Strictly local workspace operations. Core code must never read host
     transcript files (`transcript.jsonl`), never access files outside
     `--workspace-root`, and never mutate agent configuration files.
   - **Optional host hooks & installers (`context_guard.py`,
     `claude_code_hook.py`, `session_start.py`, `install_agents.py`,
     `install_antigravity.py`):** Opt-in host integration glue kept out of the
     core MCP request path. Installers must default to `--dry-run` and require
     `--write` to touch user configs.
   - **Backward compatibility:** Keep the MCP server key `"code-mode"` and
     existing `CODEMODE_*` environment variables working.

5. **Run all 8 test suites locally before opening a PR**
   Run from the repository root with Python `3.8+`:

   ```bash
   python -u test_client.py
   python -u tests/test_memir.py
   python -u tests/test_memir_v2.py
   python -u tests/test_http_mcp.py
   python -u tests/test_context_guard.py
   python -u tests/test_multi_agent.py
   python -u tests/test_modes.py
   ```

   On Linux and macOS, also run the POSIX symlink traversal suite (CI skips it
   only on Windows):

   ```bash
   python -u tests/test_sandbox_posix.py
   ```

   Optionally verify the installer detection path without modifying local
   configs:

   ```bash
   python -u install_agents.py --detect
   ```

## Pull Request Workflow

1. Fork the repository and create a focused branch from `main`.
2. Add or update unit/regression tests covering your change.
3. Make sure your diff contains no personal paths, tokens, or private repo
   names.
4. Run the test suites above and include the results in the PR checklist.
5. Open a PR against `main` using the pull request template.

## Security & Community

- **Security vulnerabilities:** Do not open a public issue. Report privately via
  [SECURITY.md](../SECURITY.md).
- **Accessibility barriers:** See [ACCESSIBILITY.md](ACCESSIBILITY.md).
- **Community standards:** All participation is governed by
  [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
