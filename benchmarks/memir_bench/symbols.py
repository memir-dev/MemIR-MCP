"""Independent (stdlib `ast`) symbol index — never uses MemIR."""
from __future__ import annotations

import ast
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional


@dataclass(frozen=True)
class Sym:
    file: str          # repo-relative, forward slashes
    qualname: str      # e.g. "Session.send" or "merge_setting"
    name: str
    kind: str          # "function" | "class" | "method"
    start: int         # first line of the def/class statement (decorators excluded)
    end: int
    toplevel: bool

    def to_dict(self) -> Dict:
        return asdict(self)


def index_file(root: Path, rel: str) -> List[Sym]:
    try:
        src = (root / rel).read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src)
    except (SyntaxError, ValueError, OSError):
        return []
    out: List[Sym] = []

    def walk(node, prefix: str, in_class: bool, depth: int):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                q = f"{prefix}{ch.name}"
                kind = "class" if isinstance(ch, ast.ClassDef) else ("method" if in_class else "function")
                out.append(Sym(rel, q, ch.name, kind, ch.lineno, ch.end_lineno or ch.lineno, depth == 0))
                walk(ch, q + ".", isinstance(ch, ast.ClassDef), depth + 1)
            elif not isinstance(ch, (ast.Lambda,)):
                # descend into if/try/with blocks at the same logical depth
                if isinstance(ch, (ast.If, ast.Try, ast.With, ast.For, ast.While)) or type(ch).__name__ == "TryStar":
                    walk(ch, prefix, in_class, depth)
    walk(tree, "", False, 0)
    return out


def enclosing(syms: List[Sym], line: int) -> Optional[Sym]:
    """Innermost function/method (not class) whose span contains `line`."""
    best = None
    for s in syms:
        if s.kind == "class":
            continue
        if s.start <= line <= s.end and (best is None or s.start >= best.start):
            best = s
    return best


def index_repo(root: Path, files: List[str]) -> Dict[str, List[Sym]]:
    return {f: index_file(root, f) for f in files if f.endswith(".py")}
