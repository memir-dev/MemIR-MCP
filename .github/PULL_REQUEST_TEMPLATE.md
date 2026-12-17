## Summary

<!-- Briefly describe what changed and why. Link any related issue, e.g. Closes #123. -->

## Scope

- [ ] Core MCP (`server.py`, `worker.py`, `cm_helpers.py`, `memir/`)
- [ ] Optional host hooks & installers (`context_guard.py`, `claude_code_hook.py`, `session_start.py`, `install_agents.py`, `install_antigravity.py`)
- [ ] Experimental (`http_server.py`, benchmarks)
- [ ] Docs / CI / Tests

## Checklist

- [ ] **Python `>= 3.8` stdlib only:** `0` third-party / `pip` runtime dependencies added.
- [ ] **`tools/list` schema delta verified:** Byte/token count unchanged (`2,866 B` / `749` `o200k_base` tokens in `--split`), or delta (`+X B` / `+Y tok`) is justified below and `tests/test_context_guard.py` is updated.
- [ ] **Security & read-only guards intact:** `--readonly` (`0` `exec()`, `0` disk writes), `--sandbox` (C-primitive `sys.addaudithook`), and `.env` / `.git` / secret-file / symlink containment remain enforced.
- [ ] **Layer separation preserved:** Core MCP never reads host transcripts (`transcript.jsonl`) or mutates agent config files.
- [ ] **Local tests passed:**
  - [ ] `python -u test_client.py`
  - [ ] `python -u tests/test_memir.py`
  - [ ] `python -u tests/test_memir_v2.py`
  - [ ] `python -u tests/test_http_mcp.py`
  - [ ] `python -u tests/test_context_guard.py`
  - [ ] `python -u tests/test_multi_agent.py`
  - [ ] `python -u tests/test_modes.py`
  - [ ] `python -u tests/test_sandbox_posix.py` *(Linux / macOS)*

## `tools/list` Schema Delta (if any)

<!-- State "No change (2,866 B / 749 o200k_base tokens)" or paste exact before/after bytes and tokens. -->
