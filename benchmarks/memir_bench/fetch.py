"""`bench fetch`: clone MemIR-MCP v1.4.3 and the pinned corpus (idempotent)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Dict, Optional

from . import paths


def _git(args, cwd: Optional[Path] = None) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, capture_output=True, text=True,
                          check=True).stdout.strip()


def _has_cfg(dest: Path) -> bool:
    r = subprocess.run(["git", "config", "--get", "core.autocrlf"], cwd=str(dest), capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "false"


def _normalize_eol(dest: Path) -> None:
    """Re-checkout an existing clone with LF line endings (clones made before core.autocrlf=false)."""
    subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=str(dest), check=True)
    subprocess.run(["git", "rm", "-q", "-r", "--cached", "."], cwd=str(dest), check=True)
    subprocess.run(["git", "reset", "-q", "--hard"], cwd=str(dest), check=True)


def load_manifest() -> Dict:
    return json.loads(paths.MANIFEST.read_text(encoding="utf-8"))


def _clone(url: str, tag: str, dest: Path, depth: int, commit: str) -> str:
    if not (dest / ".git").exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        # core.autocrlf=false: identical LF bytes on Windows and Linux, so byte counts reproduce across OSes.
        subprocess.run(["git", "-c", "advice.detachedHead=false", "-c", "core.autocrlf=false", "clone", "--quiet",
                        "--depth", str(depth), "--branch", tag, "--config", "core.autocrlf=false", url, str(dest)],
                       check=True)
    elif not _has_cfg(dest):
        _normalize_eol(dest)
    head = _git(["rev-parse", "HEAD"], dest)
    if head != commit:
        raise SystemExit(f"{dest.name}: HEAD {head} != pinned {commit} (tag {tag}); delete {dest} and re-run fetch")
    dirty = _git(["status", "--porcelain"], dest)
    if dirty:
        raise SystemExit(f"{dest.name}: working tree is dirty; `git -C {dest} checkout -- . && git clean -fd`")
    return head


def fetch_all(memir_src: Optional[str] = None) -> Dict[str, str]:
    m = load_manifest()
    out = {"memir": _clone(memir_src or paths.MEMIR_REMOTE, paths.MEMIR_TAG, paths.MEMIR_DIR, 1, paths.MEMIR_COMMIT)}
    for name, c in m["repos"].items():
        out[name] = _clone(c["url"], c["tag"], paths.corpus_dir(name), c["depth"], c["commit"])
    return out
