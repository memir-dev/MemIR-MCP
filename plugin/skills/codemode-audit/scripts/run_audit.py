#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Skill-scoped entry point for `/codemode-audit` (`scripts/run_audit.py`).

Resolves `context_audit.py` from the installed plugin root (`~/.gemini/config/plugins/code-mode`)
or repository root and forwards all CLI arguments cleanly (`0` external dependencies, `0` repo writes).
"""
import os
import subprocess
import sys


def _find_audit_script():
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.abspath(os.path.join(here, "..", "..", "..", "context_audit.py")),
        os.path.abspath(os.path.join(here, "..", "..", "..", "..", "context_audit.py")),
        os.path.expanduser("~/.gemini/config/plugins/code-mode/context_audit.py"),
        os.path.abspath("context_audit.py"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    script = _find_audit_script()
    if not script:
        sys.stderr.write(
            "Error: context_audit.py not found. Run `python -u install_antigravity.py --write --auto` first.\n"
        )
        return 2
    if "--workspace" not in args and "-w" not in args and not any(a.startswith("--workspace=") for a in args):
        args = ["--workspace", os.getcwd()] + args
    return subprocess.call([sys.executable, "-u", script] + args)


if __name__ == "__main__":
    sys.exit(main())
