# Accessibility Statement — MemIR-MCP

`MemIR-MCP` is designed to stay legible and predictable across terminals,
screen readers, braille displays, and high-contrast themes.

## Design Choices for Accessibility

- **Linear pure-ASCII output:** `cm_read`, `MemIR` RepoMap (`LOD 0`–`2`), and
  CLI diagnostics emit deterministic 7-bit ASCII text. Output avoids Unicode
  box-drawing art (`├─`, `│`, `└─`), decorative emoji, and spinner animations
  that produce noisy speech in screen readers or clutter refreshable braille
  displays.
- **No color-only signaling:** Status lines, doctor checks, and test outputs use
  explicit text labels (`PASS`, `FAIL`, `HEALTHY`, `SKIP`, `ERR`) rather than
  relying on ANSI color escape sequences, keeping output readable in monochrome
  and high-contrast terminals.
- **Safe, transparent CLI defaults:** Host installers (`install_agents.py`,
  `install_antigravity.py`) default to `--dry-run`, printing a plain-text
  summary of planned actions before making any change. Modifying local
  configuration always requires an explicit `--write` flag.
- **Text alternatives for visual docs:** Animated or graphical architecture
  assets (such as `docs/demo.svg`) are paired with plain-text workflow
  explanations in [README.md](../README.md) and [README.vi.md](../README.vi.md).

## Reporting an Accessibility Barrier

If you run into unreadable output, unlabeled status messages, confusing CLI
prompts, or documentation barriers while using `MemIR-MCP`:

1. Open an issue at
   [https://github.com/memir-dev/MemIR-MCP/issues/new](https://github.com/memir-dev/MemIR-MCP/issues/new)
   (use the **Bug Report** form or a blank issue and mention `accessibility` in
   the title).
2. Share the command or MCP operation you ran, your OS / terminal / MCP host,
   the assistive technology involved (if applicable), and a sanitized snippet of
   the problematic output.

We treat accessibility regressions as real bugs and aim to fix them cleanly
within the project's zero-dependency ASCII design.
