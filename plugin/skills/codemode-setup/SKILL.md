---
name: codemode-setup
description: Install, configure, update, diagnose (--doctor), switch modes (eager, lazy, auto, split, readonly, sandbox), tune Cache Guard TTL/toast/breaker settings, or uninstall MemIR-MCP (code-mode) across Google Antigravity and 10 AI coding hosts (Claude Code, Cursor, Codex, Gemini CLI, Windsurf, OpenCode, VS Code, Claude Desktop, Roo Code). Use whenever the user mentions codemode setup, plugin health check, fixing "tool py_exec is not enabled", switching readonly or sandbox mode, or configuring MemIR-MCP on another IDE/CLI.
---

# codemode-setup

Configure, diagnose, and tune `MemIR-MCP` (`code-mode`) across Google Antigravity (`install_antigravity.py`) and 10 coding agents (`install_agents.py`) while preserving existing user configs and prompt-cache stability.

## When to Use

- The user wants to install, update, sync, or uninstall the `code-mode` plugin or MCP server.
- The user wants to run a health check (`--doctor`) or fix `"tool py_exec is not enabled"` (eager tool-budget eviction).
- The user wants to switch between `--split` (default), `--readonly` (`0` exec, `348` tokens), `--sandbox` (CPython audit-hook guardrail), or `--eager` / `--lazy` / `--auto` tool loading.
- The user wants to tune Cache Guard thresholds (`--cache-ttl`, `--no-cold-breaker`, `--no-toast`, `CODEMODE_NO_CLIPBOARD`, `CODEMODE_GUI_GATE_TOKENS`).
- The user wants to install `MemIR-MCP` into Claude Code, Cursor, Codex, Gemini CLI, Windsurf, OpenCode, VS Code, Claude Desktop, or Roo Code.

## Steps

### 1. Locate the `MemIR-MCP` Checkout and Run Diagnostics First

Check where `install_antigravity.py` and `install_agents.py` live before mutating any config. You can resolve the repo path directly from `mcp_config.json` or the current workspace:

```bash
python -u -c "import json, os; p = os.path.expanduser('~/.gemini/config/mcp_config.json'); d = json.load(open(p, encoding='utf-8')) if os.path.isfile(p) else {}; args = ((d.get('mcpServers') or {}).get('code-mode') or {}).get('args') or []; srv = next((a for a in args if str(a).endswith('server.py')), ''); print(os.path.dirname(os.path.abspath(srv)) if srv else os.getcwd())"
```

Run a non-destructive diagnostic first:

- **Antigravity**: `python -u install_antigravity.py --doctor`
- **Other 10 hosts**: `python -u install_agents.py --detect` (or `python -u install_agents.py --agent claude-code,cursor --doctor`)

### 2. Choose the Right Mode Profile

Select one clear profile matching the user's goal:

- **Standard Antigravity setup (recommended default)**:
  `python -u install_antigravity.py --write --auto`
  (`--auto` chooses `eager` under 8 MCP servers and `lazy` via `call_mcp_tool` at 8+ servers so `py_exec` is never evicted by `customization_budget`).
- **Fix `"tool py_exec is not enabled"` on heavy MCP setups**:
  `python -u install_antigravity.py --write --lazy`
- **Strict read-only exploration (`348` tokens, `0` exec, `0` repo writes, best for small `flash-lite` models or sensitive audits)**:
  `python -u install_antigravity.py --write --readonly`
- **In-process CPython audit-hook guardrail (pins file I/O to workspace and blocks subprocess/network/FFI inside `py_exec`)**:
  `python -u install_antigravity.py --agent claude-code --write --sandbox --workspace-root "<repo_path>"` (via `install_agents.py`)
- **Custom Cache Guard tuning**:
  - Override hard cache TTL: `--cache-ttl <seconds>` (omit to keep model-aware defaults: Claude `3600s`, Gemini `1800s` hard + `300s` soft warning).
  - Disable Cold-Cache Circuit Breaker or desktop TTL Toast: `--no-cold-breaker` / `--no-toast` (re-enable anytime with `--cold-breaker` / `--toast`).
  - Disable OS clipboard backup on cold-blocked prompts: set `CODEMODE_NO_CLIPBOARD=1`.
- **Multi-agent install (`claude-code`, `cursor`, `codex`, `gemini-cli`, `windsurf`, `opencode`, `vscode`, `claude-desktop`, `roo-code`)**:
  Preview first without `--write` (default dry-run), then apply:
  `python -u install_agents.py --agent claude-code --write`
  `python -u install_agents.py --agent cursor --scope project --write --workspace-root "<repo_path>"`

### 3. Verify with `--doctor` and Warn About Prefix-Cache Reset

After any `--write` change, run `--doctor` and confirm every check prints `[OK]` and `Doctor status: HEALTHY`:

```bash
python -u install_antigravity.py --doctor
```

Remind the user of two practical facts after changing MCP or plugin files:

1. **Prefix-cache reset**: Writing `.gemini/config`, `mcp_config.json`, or `plugins/code-mode` invalidates the active prompt prefix on the next turn. If the current chat is `>= 120K` tokens, open a **New Chat** right away (`session_handoff.ir` resumes automatically).
2. **Backup safety**: All touched configs and previous plugin versions are backed up automatically under `~/.gemini/config/backups/` and `~/.memir-mcp/backups/`.

## Gotchas

- `install_agents.py` fails closed on JSONC files containing `//` or `/* */` comments so it never strips user comments; when it prints a ready-to-paste JSON snippet, show that snippet cleanly instead of force-overwriting the commented file.
- `claude-desktop` defaults to `--readonly` unless `--workspace-root <dir>` is explicitly supplied; never configure `--split` or `--sandbox` on `claude-desktop` without `--workspace-root`.
- Never hand-edit `~/.gemini/config/plugins/code-mode/` directly without syncing the source repo, because the next `install_antigravity.py --write` will overwrite the plugin copy from the repo checkout.
