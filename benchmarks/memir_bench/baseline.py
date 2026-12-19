"""Emulation of Antigravity built-in tools with their real limits (the baseline arm).

- read_file: at most 800 lines **or** 46,080 bytes per call (whichever is hit first),
  Antigravity text layout ``Showing lines a-b of N`` + ``<n>: <text>`` lines. We count the
  unescaped text (the real tool wraps it in JSON, which only adds bytes) — this favors the baseline.
- grep: ripgrep semantics over git-tracked files, ``path:line:text`` (or ``-l`` file list).
- list_dir / glob / run (git) / edit_file.
Every call is recorded in ``Tools.calls`` as ``{"tool", "args", "bytes"}``.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

READ_MAX_LINES = 800
READ_MAX_BYTES = 46_080


def _git_files(root: Path) -> List[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=str(root), capture_output=True, check=True).stdout
    files = [f for f in out.decode("utf-8", "replace").split("\0") if f]
    return sorted(files)


class Tools:
    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.calls: List[Dict] = []
        self._files: Optional[List[str]] = None
        self._lines: Dict[str, List[str]] = {}

    # ---- helpers ------------------------------------------------------
    @property
    def files(self) -> List[str]:
        if self._files is None:
            self._files = [f for f in _git_files(self.root) if (self.root / f).is_file()]
        return self._files

    def lines(self, rel: str) -> List[str]:
        if rel not in self._lines:
            txt = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            self._lines[rel] = txt.splitlines()
        return self._lines[rel]

    def _record(self, tool: str, args: Dict, out: str) -> str:
        self.calls.append({"tool": tool, "args": args, "bytes": len(out.encode("utf-8")), "out": out})
        return out

    def reset(self) -> None:
        self.calls = []

    # ---- read_file ----------------------------------------------------
    def read_file(self, rel: str, start: Optional[int] = None, end: Optional[int] = None) -> str:
        lines = self.lines(rel)
        n = len(lines)
        s = max(1, start or 1)
        e = min(n, end or n)
        body: List[str] = []
        used = 0
        last = s - 1
        for i in range(s, e + 1):
            if len(body) >= READ_MAX_LINES:
                break
            row = f"{i}: {lines[i - 1]}\n"
            b = len(row.encode("utf-8"))
            if used + b > READ_MAX_BYTES and body:
                break
            body.append(row)
            used += b
            last = i
        head = f"Showing lines {s}-{last} of {n}\n" if n else "Showing lines 0-0 of 0\n"
        return self._record("read_file", {"path": rel, "start": s, "end": e}, head + "".join(body))

    def read_range_all(self, rel: str, start: int = 1, end: Optional[int] = None) -> List[str]:
        """Page read_file until the requested range (default: whole file) is covered."""
        n = len(self.lines(rel))
        end = min(n, end or n)
        outs = []
        cur = max(1, start)
        while True:
            out = self.read_file(rel, cur, end)
            outs.append(out)
            m = re.match(r"Showing lines \d+-(\d+) of", out)
            last = int(m.group(1)) if m else end
            if last >= end or last < cur:
                break
            cur = last + 1
        return outs

    # ---- grep ---------------------------------------------------------
    def _scope(self, glob: Optional[str], paths: Optional[List[str]]) -> List[str]:
        files = self.files
        if paths:
            pref = [p.rstrip("/") for p in paths]
            files = [f for f in files if any(f == p or f.startswith(p + "/") for p in pref)]
        if glob:
            pats = glob.split("|")
            files = [f for f in files if any(fnmatch.fnmatch(f, g) or fnmatch.fnmatch(f.rsplit("/", 1)[-1], g) for g in pats)]
        return files

    def grep(self, pattern: str, glob: Optional[str] = None, paths: Optional[List[str]] = None,
             files_only: bool = False, fixed: bool = False) -> str:
        rx = re.compile(re.escape(pattern) if fixed else pattern)
        rows: List[str] = []
        for f in self._scope(glob, paths):
            try:
                lines = self.lines(f)
            except (OSError, UnicodeDecodeError):
                continue
            hit = False
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    hit = True
                    if files_only:
                        break
                    rows.append(f"{f}:{i}:{line}")
            if hit and files_only:
                rows.append(f)
        out = "\n".join(rows) + ("\n" if rows else "")
        return self._record("grep", {"pattern": pattern, "glob": glob, "paths": paths, "files_only": files_only}, out)

    def grep_hits(self, pattern: str, glob: Optional[str] = None, paths: Optional[List[str]] = None):
        """Run grep (recorded like any call) and parse its output into (file, line, text) tuples."""
        txt = self.grep(pattern, glob=glob, paths=paths)
        hits = []
        for row in txt.splitlines():
            f, ln, rest = row.split(":", 2)
            hits.append((f, int(ln), rest))
        return hits

    # ---- listing / glob / commands / edits ------------------------------
    def list_dir(self, rel: str) -> str:
        rel = rel.strip("/")
        pref = (rel + "/") if rel else ""
        entries = set()
        for f in self.files:
            if f.startswith(pref):
                rest = f[len(pref):]
                head = rest.split("/", 1)
                entries.add(head[0] + ("/" if len(head) > 1 else ""))
        rows = []
        for e in sorted(entries):
            if e.endswith("/"):
                rows.append(f"{e}\t(dir)")
            else:
                rows.append(f"{e}\t{(self.root / pref / e).stat().st_size} bytes")
        return self._record("list_dir", {"path": rel}, "\n".join(rows) + "\n")

    def glob(self, pattern: str) -> str:
        rows = [f for f in self.files if fnmatch.fnmatch(f, pattern)]
        return self._record("glob", {"pattern": pattern}, "\n".join(rows) + ("\n" if rows else ""))

    def run(self, argv: List[str]) -> str:
        p = subprocess.run(argv, cwd=str(self.root), capture_output=True)
        out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
        out = out.replace("\r\n", "\n")
        return self._record("run_command", {"argv": argv, "exit": p.returncode}, out)

    def edit_file(self, rel: str, old: str, new: str) -> str:
        p = self.root / rel
        txt = p.read_text(encoding="utf-8")
        if txt.count(old) != 1:
            return self._record("edit_file", {"path": rel}, f"Error: target found {txt.count(old)} times in {rel}\n")
        p.write_text(txt.replace(old, new, 1), encoding="utf-8", newline="")
        self._lines.pop(rel, None)
        # Antigravity's edit tool replies with a short diff of the change.
        diff = "".join(f"-{l}\n" for l in old.splitlines()) + "".join(f"+{l}\n" for l in new.splitlines())
        return self._record("edit_file", {"path": rel}, f"Edited {rel}\n{diff}")
