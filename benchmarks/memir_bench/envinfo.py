"""environment.json: MemIR hashes, CODEMODE_* env, machine specs, tool versions."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

from . import paths

HASHED = ["server.py", "cm_helpers.py", "worker.py"]


def _sha(p: Path) -> str:
    # Hash with LF normalization so CRLF checkouts hash the same as the tag's blobs.
    data = p.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def memir_hashes(memir_dir: Path) -> Dict[str, str]:
    files = [memir_dir / f for f in HASHED] + sorted((memir_dir / "memir").glob("*.py"))
    return {p.relative_to(memir_dir).as_posix(): _sha(p) for p in files if p.exists()}


def _cmd(argv) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=20).stdout.strip().splitlines()[0]
    except Exception:
        return ""


def _rg_info(memir_dir: Optional[Path] = None) -> Dict[str, str]:
    """Locate rg the way MemIR does (PATH first, then IDE bundles) by asking it."""
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import cm_helpers as c; print(c._find_rg_bin() or '')")
    try:
        found = subprocess.run([sys.executable, "-c", code, str(mdir)], capture_output=True, text=True,
                               timeout=30).stdout.strip()
    except Exception:
        found = ""
    return {"rg_found_by_memir": bool(found), "rg_version": _cmd([found, "--version"]) if found else "",
            "rg_on_path": bool(shutil.which("rg"))}


def _mem_gb() -> float:
    try:
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong * 6)]
            ms = MS()
            ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            return round(ms.ullTotalPhys / 2**30, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except Exception:
        return 0.0


def _memir_meta(mdir: Path) -> Dict[str, object]:
    commit = ""
    tag = ""
    dirty = None
    plugin_version = ""
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(mdir), capture_output=True, text=True, timeout=15).stdout.strip()
        t = subprocess.run(["git", "describe", "--tags", "--exact-match"], cwd=str(mdir), capture_output=True, text=True, timeout=15)
        if t.returncode == 0:
            tag = t.stdout.strip()
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(mdir), capture_output=True, text=True, timeout=15)
        if st.returncode == 0:
            dirty = bool(st.stdout.strip())
    except Exception:
        pass
    pj = mdir / "plugin" / "plugin.json"
    if pj.exists():
        try:
            plugin_version = str(json.loads(pj.read_text(encoding="utf-8")).get("version") or "")
        except Exception:
            pass
    if not tag:
        tag = f"v{plugin_version}" if plugin_version else paths.MEMIR_TAG
    return {
        "tag": tag,
        "commit": commit or paths.MEMIR_COMMIT,
        "plugin_version": plugin_version or "1.4.3",
        "dirty": dirty,
    }


def collect(server_env: Dict[str, str], memir_dir: Optional[Path] = None) -> Dict:
    from .fetch import load_manifest

    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    tag_hashes = memir_hashes(mdir)
    meta = _memir_meta(mdir)
    live = {}
    if (paths.REPO_ROOT / "server.py").exists():
        live = memir_hashes(paths.REPO_ROOT)
    m = load_manifest()
    corpus = {}
    for name in m["repos"]:
        d = paths.corpus_dir(name)
        try:
            corpus[name] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(d), capture_output=True, text=True).stdout.strip()
        except Exception:
            corpus[name] = ""
    try:
        import tiktoken
        tk = tiktoken.__version__
    except Exception:
        tk = ""
    try:
        import jedi
        jv = jedi.__version__
    except Exception:
        jv = ""
    return {
        "memir": {**meta, "sha256": tag_hashes,
                  "host_checkout_matches_tag": (live == tag_hashes) if live else None},
        "server_env": {k: v for k, v in sorted(server_env.items()) if k.startswith("CODEMODE_")},
        "server_mode": server_env.get("CODEMODE_MODE", "split (plugin default)"),
        "corpus": corpus,
        "machine": {"os": platform.platform(), "machine": platform.machine(), "processor": platform.processor(),
                    "cpu_count": os.cpu_count(), "ram_gb": _mem_gb(), "python": sys.version.split()[0],
                    "git": _cmd(["git", "--version"])},
        "tools": {"tiktoken": tk, "jedi": jv, **_rg_info(mdir)},
        "os_file_cache": "not controlled (disclosed)",
    }
