"""Ground truth for callers/impact from `jedi` (independent of MemIR).

Definitions (fixed in docs/benchmarks/methodology.md before reading MemIR's impact code):
- direct callers of S = every non-definition jedi reference to S (scope=project) whose next
  non-space character is "(" ; each is mapped to (file, enclosing function qualname or
  "<module>") with the stdlib-ast index.
- impact(S) = files containing a direct caller of S, plus files containing a direct caller of any
  hop-1 caller function (2 hops), plus test files (path has a `tests`/`test` segment or basename
  `test_*.py`) that mention S's own name as a word. (Rev: an earlier draft also name-matched hop-1
  function names in tests; generic names such as `handle` matched dozens of unrelated test files, so
  it was dropped before any MemIR result was looked at.)
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from .symbols import Sym, enclosing

_jedi_projects: Dict[str, object] = {}


def _project(root: Path):
    import jedi

    key = str(root)
    if key not in _jedi_projects:
        _jedi_projects[key] = jedi.Project(path=str(root), added_sys_path=[str(root / "src"), str(root)], smart_sys_path=False)
    return _jedi_projects[key]


def name_column(root: Path, sym: Sym) -> Tuple[int, int]:
    line = (root / sym.file).read_text(encoding="utf-8", errors="replace").splitlines()[sym.start - 1]
    m = re.search(r"\b(?:def|class)\s+(" + re.escape(sym.name) + r")\b", line)
    return sym.start, (m.start(1) if m else line.find(sym.name))


def is_test_path(rel: str) -> bool:
    parts = rel.split("/")
    return any(p in ("tests", "test", "testing") for p in parts[:-1]) or parts[-1].startswith("test_") or parts[-1].endswith("_test.py")


def references(root: Path, sym: Sym) -> List[Tuple[str, int, int]]:
    import jedi

    line, col = name_column(root, sym)
    path = root / sym.file
    script = jedi.Script(path.read_text(encoding="utf-8", errors="replace"), path=str(path), project=_project(root))
    out = []
    for r in script.get_references(line, col, scope="project", include_builtins=False):
        if r.module_path is None or r.is_definition():
            continue
        try:
            rel = Path(r.module_path).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
        out.append((rel, r.line, r.column))
    return sorted(set(out))


def _is_call(root: Path, rel: str, line: int, col: int, name: str, cache: Dict[str, List[str]]) -> bool:
    if rel not in cache:
        cache[rel] = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
    lines = cache[rel]
    if line - 1 >= len(lines):
        return False
    rest = lines[line - 1][col + len(name):]
    return rest.lstrip().startswith("(")


def direct_callers(root: Path, sym: Sym, index: Dict[str, List[Sym]]) -> Set[Tuple[str, str]]:
    cache: Dict[str, List[str]] = {}
    out: Set[Tuple[str, str]] = set()
    for rel, line, col in references(root, sym):
        if not _is_call(root, rel, line, col, sym.name, cache):
            continue
        enc = enclosing(index.get(rel, []), line)
        out.add((rel, enc.qualname if enc else "<module>"))
    return out


def find_sym(index: Dict[str, List[Sym]], rel: str, qualname: str) -> Optional[Sym]:
    for s in index.get(rel, []):
        if s.qualname == qualname:
            return s
    return None


def impact_files(root: Path, sym: Sym, index: Dict[str, List[Sym]], hop1: Set[Tuple[str, str]],
                 test_files: List[str]) -> Tuple[Set[str], Set[Tuple[str, str]]]:
    files = {f for f, _ in hop1}
    hop2: Set[Tuple[str, str]] = set()
    names = {sym.name}
    for f, q in sorted(hop1):
        if q == "<module>":
            continue
        s1 = find_sym(index, f, q)
        if s1 is None:
            continue
        names.add(s1.name)
        hop2 |= direct_callers(root, s1, index)
    files |= {f for f, _ in hop2}
    rx = re.compile(r"\b" + re.escape(sym.name) + r"\b")
    for tf in test_files:
        try:
            if rx.search((root / tf).read_text(encoding="utf-8", errors="replace")):
                files.add(tf)
        except OSError:
            pass
    return files, hop2
