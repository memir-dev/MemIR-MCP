"""Answer checkers (one per query type) and accuracy metrics.

A response is the concatenated text of every call an arm made for the query. A cheaper
response that fails its checker is a failure, never a win. Rules are documented in
docs/benchmarks/methodology.md.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List, Set, Tuple


def _path_present(path: str, text: str) -> bool:
    return re.search(r"(?<![\w/.\-])" + re.escape(path) + r"(?![\w/\-]|\.\w)", text) is not None


def _word_present(word: str, text: str) -> bool:
    return re.search(r"(?<![\w])" + re.escape(word) + r"(?![\w])", text) is not None


def check_outline(gold: Dict, text: str) -> Tuple[bool, str]:
    lines = text.splitlines()
    missing = []
    for name, start in gold["toplevel"]:
        num = re.compile(r"(?<!\d)" + str(start) + r"(?!\d)")
        if not any(_word_present(name, l) and num.search(l) for l in lines):
            missing.append(f"{name}@{start}")
    return (not missing, f"missing {len(missing)}/{len(gold['toplevel'])}: {missing[:5]}" if missing else "ok")


def check_slice(gold: Dict, text: str) -> Tuple[bool, str]:
    norm = "\n".join(l.strip() for l in text.splitlines())
    body = gold["lines"]
    missing = [l for l in body if l not in norm]
    if body and body[-1] not in norm:
        missing.append("<last line>")
    return (not missing, f"missing {len(missing)}/{len(body)} lines" if missing else "ok")


def check_files(gold_files: Iterable[str], text: str) -> Tuple[bool, str]:
    gold_files = list(gold_files)
    missing = [f for f in gold_files if not _path_present(f, text)]
    return (not missing, f"missing {len(missing)}/{len(gold_files)}: {missing[:5]}" if missing else "ok")


def check_regex_hits(gold: Dict, text: str) -> Tuple[bool, str]:
    missing = []
    for h in gold["hits"]:
        f, ln = h.rsplit(":", 1)
        if re.search(r"(?<![\w/.\-])" + re.escape(f) + r"[:(]\s*" + ln + r"(?!\d)", text) is None:
            missing.append(h)
    return (not missing, f"missing {len(missing)}/{len(gold['hits'])}: {missing[:5]}" if missing else "ok")


def check_callers(gold: Dict, text: str) -> Tuple[bool, str]:
    missing = []
    for f, q in gold["callers"]:
        if not _path_present(f, text):
            missing.append(f"{f}")
            continue
        if q != "<module>" and not _word_present(q.split(".")[-1], text):
            missing.append(f"{f}::{q}")
    n = len(gold["callers"])
    return (not missing, f"missing {len(missing)}/{n}: {missing[:5]}" if missing else "ok")


def check_map(gold: Dict, text: str) -> Tuple[bool, str]:
    miss_mod = [m for m in gold["modules"] if not _word_present(m.rsplit("/", 1)[-1], text)]
    names = [n for m in gold["modules"] for n in gold["public"].get(m, [])]
    have = sum(1 for n in names if _word_present(n, text))
    ratio = have / len(names) if names else 1.0
    ok = not miss_mod and ratio >= 0.5
    return ok, f"modules missing {len(miss_mod)}/{len(gold['modules'])}; public names {have}/{len(names)} ({ratio:.0%})"


_GROUPED_DIFF_RX = re.compile(r"^\s+((?:\./|\S+/))\s*\(\d+\):\s*(.+)$")
_GROUPED_ITEM_RX = re.compile(r"^(.+?)\((?:\+\d+/-\d+|bin)\)$")


def _expand_grouped_diff_paths(text: str) -> str:
    """Append reconstructed `dir/file` paths for directory-grouped stat lines (applied to both arms).

    Disclosed methodology update (v1.4.4, D6): recognizes `  dir/ (n): file1(+a/-d), file2(bin)`
    lines as encoding `dir/file1`, `dir/file2` (and `file` when dir is `./`).
    """
    extra: List[str] = []
    for line in text.splitlines():
        m = _GROUPED_DIFF_RX.match(line)
        if not m:
            continue
        prefix = "" if m.group(1) == "./" else m.group(1)
        for item in m.group(2).split(", "):
            im = _GROUPED_ITEM_RX.match(item.strip())
            if im:
                extra.append(prefix + im.group(1).strip())
    return text if not extra else (text + "\n" + "\n".join(extra))


def check_diff(gold: Dict, text: str) -> Tuple[bool, str]:
    ok, detail = check_files(gold["files"], _expand_grouped_diff_paths(text))
    if "added" in gold:
        norm = "\n".join(l.strip() for l in text.splitlines())
        miss = [a for a in gold["added"] if a not in norm]
        if miss:
            return False, f"{detail}; added lines missing {len(miss)}/{len(gold['added'])}"
    return ok, detail


def check(query: Dict, text: str) -> Tuple[bool, str]:
    t = query["type"]
    g = query["gold"]
    if t == "outline":
        return check_outline(g, text)
    if t == "slice":
        return check_slice(g, text)
    if t in ("search_files", "search_glob"):
        return check_files(g["files"], text)
    if t == "search_regex":
        return check_regex_hits(g, text)
    if t == "callers":
        return check_callers(g, text)
    if t == "impact":
        return check_files(g["files"], text)
    if t == "map":
        return check_map(g, text)
    if t == "diff":
        return check_diff(g, text)
    raise ValueError(f"unknown query type {t}")


def prf(pred: Set, gold: Set) -> Tuple[float, float, float]:
    """Precision / recall / F1 with the empty-vs-empty convention (1, 1, 1)."""
    if not pred and not gold:
        return 1.0, 1.0, 1.0
    tp = len(pred & gold)
    p = tp / len(pred) if pred else 0.0
    r = tp / len(gold) if gold else 0.0
    f = (2 * p * r / (p + r)) if (p + r) else 0.0
    return p, r, f
