"""Fresh, history-free working copies of a pinned corpus repo + per-repo grading venvs."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Dict, List

from .. import paths

PYPATH = {"requests": ["src"], "flask": ["src"], "django": ["."]}
DEPS = {
    "requests": ["urllib3>=1.26,<3", "idna>=2.5,<4", "charset_normalizer>=2,<4", "certifi>=2017.4.17", "pytest"],
    "flask": ["werkzeug>=3.1", "jinja2>=3.1.2", "itsdangerous>=2.2", "click>=8.1.3", "blinker>=1.9", "markupsafe>=2.1.1", "pytest"],
    "django": ["asgiref>=3.8.1", "sqlparse>=0.3.1", "pytest"],
}
GIT_ENV = {"GIT_AUTHOR_NAME": "bench", "GIT_AUTHOR_EMAIL": "bench@example.invalid",
           "GIT_COMMITTER_NAME": "bench", "GIT_COMMITTER_EMAIL": "bench@example.invalid",
           "GIT_AUTHOR_DATE": "2026-12-19T00:00:00Z", "GIT_COMMITTER_DATE": "2026-12-19T00:00:00Z"}


def git(args: List[str], cwd: Path, check: bool = True, inp: bytes | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, **GIT_ENV)
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=str(cwd), capture_output=True, check=check,
                          env=env, input=inp)


def export_repo(repo: str, dest: Path) -> Path:
    """Extract the pinned tree (no .git history) into dest, then `git init` + one commit."""
    if dest.exists():
        shutil.rmtree(dest, onerror=_force_rm)
    dest.mkdir(parents=True)
    data = git(["archive", "--format=tar", "HEAD"], paths.corpus_dir(repo)).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")
    _commit_all(dest, "pinned upstream snapshot", init=True)
    return dest


def _commit_all(dest: Path, msg: str, init: bool = False) -> None:
    if init:
        git(["init", "-q"], dest)
        git(["config", "core.autocrlf", "false"], dest)
    git(["add", "-A"], dest)
    git(["commit", "-q", "--allow-empty", "-m", msg], dest)


def apply_patch(dest: Path, patch: Path) -> None:
    if patch.exists() and patch.read_bytes().strip():
        git(["apply", "--whitespace=nowarn", str(patch)], dest)


def make_start_state(task_dir: Path, repo: str, dest: Path) -> Path:
    """Pinned snapshot + setup.patch, committed as a single history-free 'initial' commit."""
    if dest.exists():
        shutil.rmtree(dest, onerror=_force_rm)
    dest.mkdir(parents=True)
    data = git(["archive", "--format=tar", "HEAD"], paths.corpus_dir(repo)).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")
    git(["init", "-q"], dest)
    git(["config", "core.autocrlf", "false"], dest)
    apply_patch(dest, task_dir / "setup.patch")
    git(["add", "-A"], dest)
    git(["commit", "-q", "-m", "initial"], dest)
    return dest


def venv_python(repo: str) -> Path:
    d = paths.VENVS / repo
    return d / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_venv(repo: str) -> Path:
    py = venv_python(repo)
    lock = paths.TASKS / "locks" / f"{repo}.txt"
    if not py.exists():
        subprocess.run([sys.executable, "-m", "venv", str(paths.VENVS / repo)], check=True)
        if lock.exists():
            subprocess.run([str(py), "-m", "pip", "install", "-q", "-r", str(lock)], check=True)
        else:
            subprocess.run([str(py), "-m", "pip", "install", "-q", *DEPS[repo]], check=True)
            frozen = subprocess.run([str(py), "-m", "pip", "freeze"], capture_output=True, text=True, check=True).stdout
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_text(frozen, encoding="utf-8", newline="\n")
    return py


def _force_rm(func, path, exc):
    os.chmod(path, 0o700)
    func(path)
