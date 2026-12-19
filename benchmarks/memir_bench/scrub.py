"""Path normalization and committed-artifact privacy scan."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, Iterable, List

# Absolute user-home paths on Windows / Linux / macOS. `<HOME>` style placeholders are fine.
_USER_PATH_RES = [
    re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+(?!<)[^\\/\s\"'<>]+", re.IGNORECASE),
    re.compile(r"/home/(?!<)[A-Za-z0-9_.-]+"),
    re.compile(r"/Users/(?!<|Shared\b)[A-Za-z0-9_.-]+"),
]
_SECRET_RES = [
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
_TEXT_EXT = {".md", ".json", ".jsonl", ".py", ".txt", ".yml", ".yaml", ".patch", ".svg", ".toml", ".cfg", ".ini"}


def _variants(root: str) -> List[str]:
    r = os.path.normpath(root)
    out = {r, r.replace("\\", "/"), r.replace("/", "\\")}
    return sorted(out, key=len, reverse=True)


def normalize(text: str, roots: Dict[str, str]) -> str:
    """Replace each absolute root (any slash style, case-insensitive) with its placeholder.

    Longest roots first so nested roots (corpus inside cache) win. Backslashes that
    directly follow a replaced root are turned into forward slashes for the next segment.
    """
    items = []
    for ph, root in roots.items():
        if root:
            for v in _variants(root):
                items.append((v, ph))
    items.sort(key=lambda t: len(t[0]), reverse=True)
    for v, ph in items:
        pat = re.compile(re.escape(v) + r"([\\/][^\s\"'<>:|*?]*)?", re.IGNORECASE)

        def _sub(m, ph=ph):
            tail = m.group(1) or ""
            return ph + tail.replace("\\", "/")

        text = pat.sub(_sub, text)
    return text


def default_roots(extra: Dict[str, str] | None = None) -> Dict[str, str]:
    from . import paths

    roots = {
        "<CACHE>": str(paths.CACHE),
        "<REPO>": str(paths.REPO_ROOT),
        "<HOME>": os.path.expanduser("~"),
    }
    if extra:
        roots.update(extra)
    return roots


def scan_text(text: str) -> List[str]:
    hits = []
    for rx in _USER_PATH_RES + _SECRET_RES:
        for m in rx.finditer(text):
            hits.append(m.group(0))
    return hits


def scan_tree(targets: Iterable[Path]) -> List[str]:
    """Return 'file: match' violations for absolute user paths or secret-looking tokens."""
    out: List[str] = []
    for t in targets:
        t = Path(t)
        files = [t] if t.is_file() else [p for p in t.rglob("*") if p.is_file()]
        for f in files:
            if any(part in (".cache", ".venv", "__pycache__", ".pytest_cache") for part in f.parts):
                continue
            if f.suffix.lower() not in _TEXT_EXT:
                continue
            try:
                txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for h in scan_text(txt):
                out.append(f"{f.as_posix()}: {h}")
    return out
