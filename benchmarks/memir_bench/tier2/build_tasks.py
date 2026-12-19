"""Materialize tasks/<id>/ from taskdefs.py (maintainer tool; outputs are committed)."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Dict, List

from .. import paths, symbols
from . import taskdefs, workdir


def _apply_ops(root: Path, ops: List[Dict]) -> None:
    for op in ops:
        if "rename" in op:
            rx = re.compile(r"\b" + re.escape(op["rename"]) + r"\b")
            n = 0
            for p in op["paths"]:
                for f in sorted((root / p).rglob("*")):
                    if not f.is_file() or f.suffix not in (".py", ".pyi", ".rst", ".md", ".txt"):
                        continue
                    try:
                        txt = f.read_text(encoding="utf-8")
                    except UnicodeDecodeError:
                        continue
                    new, k = rx.subn(op["to"], txt)
                    if k:
                        f.write_text(new, encoding="utf-8", newline="")
                        n += k
            assert n, f"rename {op['rename']} matched nothing"
        else:
            f = root / op["file"]
            txt = f.read_text(encoding="utf-8")
            assert txt.count(op["old"]) == 1, f"{op['file']}: old text found {txt.count(op['old'])}x: {op['old'][:60]!r}"
            f.write_text(txt.replace(op["old"], op["new"], 1), encoding="utf-8", newline="")


def compute_answer(repo_root: Path, name: str, scopes: List[str]) -> List[str]:
    """Functions whose body contains a call `name(` / `.name(` (ast index for enclosing qualname)."""
    rx = re.compile(r"(?<![\w])" + re.escape(name) + r"\s*\(")
    out = set()
    for scope in scopes:
        for f in sorted((repo_root / scope).rglob("*.py")):
            rel = f.relative_to(repo_root).as_posix()
            try:
                lines = f.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            syms = symbols.index_file(repo_root, rel)
            for i, line in enumerate(lines, 1):
                s = line.lstrip()
                if not rx.search(line) or s.startswith(("def ", "async def ", "#")):
                    continue
                enc = symbols.enclosing(syms, i)
                out.add(f"{rel}::{enc.qualname if enc else '<module>'}")
    return sorted(out)


def build(only: List[str] | None = None) -> List[str]:
    built = []
    for t in taskdefs.TASKS:
        if only and t["id"] not in only:
            continue
        d = paths.TASKS / t["id"]
        d.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="t2build-", dir=str(paths.CACHE), ignore_cleanup_errors=True) as tmp:
            w = workdir.export_repo(t["repo"], Path(tmp) / "w")
            _apply_ops(w, t["setup"])
            setup = workdir.git(["diff"], w).stdout
            workdir._commit_all(w, "setup")
            _apply_ops(w, t["reference"])
            ref = workdir.git(["diff"], w).stdout
            answer = t.get("answer")
            if answer == "COMPUTED":
                answer = compute_answer(w, t["answer_symbol"]["name"], t["answer_symbol"]["paths"])
        (d / "setup.patch").write_bytes(setup)
        (d / "reference.patch").write_bytes(ref)
        (d / "prompt.md").write_text(t["prompt"] + "\n", encoding="utf-8", newline="\n")
        hd = d / "hidden_tests"
        hd.mkdir(exist_ok=True)
        for old in hd.glob("*"):
            old.unlink()
        for name, body in t.get("hidden_tests", {}).items():
            (hd / name).write_text(body, encoding="utf-8", newline="\n")
        meta = {k: t[k] for k in ("id", "repo", "kind", "difficulty")}
        meta["static"] = t.get("static", [])
        if answer is not None:
            meta["answer"] = answer
        meta["caps"] = taskdefs.CAPS
        meta["grade"] = ("ANSWER.json exact set match" if t["kind"] == "question"
                         else "hidden pytest suite" + (" + static absence check" if t.get("static") else ""))
        (d / "task.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
        built.append(t["id"])
    return built
