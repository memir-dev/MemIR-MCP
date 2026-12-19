import os
import subprocess
from pathlib import Path

import pytest

from benchmarks.memir_bench import scrub, checkers
from benchmarks.memir_bench.baseline import Tools, READ_MAX_BYTES, READ_MAX_LINES


def _user_path(*parts):
    # built at runtime so this file never contains a literal user path
    return "C:" + "\\" + "Users" + "\\" + "\\".join(parts)


# ---------------------------------------------------------------- scrub
def test_normalize_both_slash_styles_case_insensitive():
    root = _user_path("alice", "corpus", "flask")
    roots = {"<REPO>": root}
    assert scrub.normalize(root + "\\src\\a.py", roots) == "<REPO>/src/a.py"
    assert scrub.normalize(root.replace("\\", "/").upper() + "/b.py", roots) == "<REPO>/b.py"


def test_normalize_paths_counts_bytes_after_scrub():
    root = _user_path("bob", "x")
    txt = f"hint: cwd defaulted to '{root}'"
    assert len(scrub.normalize(txt, {"<REPO>": root}).encode()) < len(txt.encode())


def test_scan_text_flags_user_paths_and_secrets():
    assert scrub.scan_text(_user_path("carol", "proj"))
    assert scrub.scan_text("/home/" + "dave/x")
    assert scrub.scan_text("/Users/" + "erin/x")
    assert scrub.scan_text("token ghp_" + "a" * 36)
    assert not scrub.scan_text("C:/Users/<HOME>/x and <REPO>/a.py")


# ---------------------------------------------------------------- baseline emulator
@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "big.py").write_text("\n".join(f"x{i} = {i}" for i in range(1, 901)) + "\n", encoding="utf-8")
    (tmp_path / "wide.py").write_text("\n".join("y = '" + "z" * 200 + "'" for _ in range(300)) + "\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("def foo():\n    return bar(1)\n\ndef bar(x):\n    return x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_read_file_pages_large_file(repo):
    t = Tools(repo)
    out = t.read_file("big.py")
    assert out.startswith("Showing lines 1-800 of 900")
    pages = t.read_range_all("big.py")
    assert len(pages) == 2 and pages[1].startswith("Showing lines 801-900 of 900")
    assert len(t.calls) == 3


def test_read_file_byte_cap_hits_first(repo):
    t = Tools(repo)
    out = t.read_file("wide.py")
    assert len(out.encode()) <= READ_MAX_BYTES + 64
    last = int(out.split("\n", 1)[0].split("-")[1].split()[0])
    assert last < 300 and last < READ_MAX_LINES


def test_grep_word_hits_sorted(repo):
    t = Tools(repo)
    out = t.grep(r"\bbar\b")
    assert out.splitlines() == ["a.py:2:    return bar(1)", "a.py:4:def bar(x):"]
    assert t.grep(r"\bbar\b", files_only=True) == "a.py\n"


# ---------------------------------------------------------------- checkers / metrics
def test_prf():
    assert checkers.prf({1, 2}, {2, 3}) == (0.5, 0.5, 0.5)
    assert checkers.prf(set(), set()) == (1.0, 1.0, 1.0)
    assert checkers.prf(set(), {1}) == (0.0, 0.0, 0.0)


def test_slice_checker_fails_when_last_line_missing():
    gold = {"lines": ["def f():", "a = 1", "return a"]}
    assert checkers.check_slice(gold, "1: def f():\n2:     a = 1\n3:     return a\n")[0]
    assert not checkers.check_slice(gold, "1: def f():\n2:     a = 1\n")[0]


def test_outline_checker_needs_line_number_on_same_line():
    gold = {"toplevel": [["foo", 10], ["Bar", 20]]}
    assert checkers.check_outline(gold, "L10-12 def foo()\nL20-30 class Bar")[0]
    assert not checkers.check_outline(gold, "def foo()\nclass Bar 20")[0]


def test_path_present_is_token_exact():
    assert checkers.check_files(["a/b.py"], "x a/b.py:3")[0]
    assert not checkers.check_files(["a/b.py"], "xa/b.py")[0]
    assert not checkers.check_files(["a/b.py"], "z/a/b.py")[0]


def test_callers_checker_requires_enclosing_name():
    gold = {"callers": [["m.py", "C.run"], ["n.py", "<module>"]]}
    assert checkers.check_callers(gold, "m.py:3 [m:C.run] x()\nn.py:1 x()")[0]
    assert not checkers.check_callers(gold, "m.py:3 x()\nn.py:1 x()")[0]
