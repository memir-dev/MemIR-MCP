"""Tier-2 hash-keyed summary cache (.memir/cache.json) and LOD 2 snapshot store (.memir/snapshot.json).

Strict Read/Write separation:
- load_cache() / apply_cache() / load_snapshot() are 100% READ-ONLY (0 disk writes, never create .memir/).
- update_cache() / save_snapshot() validate workspace boundaries and write atomically via temp + os.replace.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple

from .syntax import (
    DEFAULT_MAX_CHARS,
    IRDocument,
    IREnv,
    IRFile,
    IRRoute,
    IRSymbol,
    IRTable,
    IRTableField,
    IRUI,
    slice_utf8_bytes,
    telegraphic,
)

MEMIR_DIR_NAME = ".memir"
CACHE_FILE_NAME = "cache.json"
SNAPSHOT_FILE_NAME = "snapshot.json"
INDEX_FILE_NAME = "index.json"
INDEX_VERSION = 2
MAX_DISK_INDEX_BYTES = 25 * 1024 * 1024

_SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".kube"}
_SENSITIVE_EXACT_NAMES = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "_netrc",
    ".htpasswd",
    ".pgpass",
    ".my.cnf",
    ".git-credentials",
    ".dockerconfigjson",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "master.key",
    "credentials.json",
    "client_secret.json",
    "service_account.json",
    "service-account.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.toml",
    "secrets.ini",
    "credentials.yml.enc",
}
_SAFE_ENV_SUFFIXES = (
    ".example",
    ".sample",
    ".template",
    ".dist",
    ".defaults",
    ".schema",
    ".spec",
    ".md",
    ".txt",
)
_SENSITIVE_EXTS = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".ovpn",
    ".ppk",
}


def is_sensitive_path(path_str: str) -> bool:
    """Return True if path targets a credential directory or sensitive secret file (unless CODEMODE_ALLOW_SECRETS=1)."""
    if os.environ.get("CODEMODE_ALLOW_SECRETS") == "1" or not path_str:
        return False
    norm = os.path.abspath(path_str).replace("\\", "/").lower()
    raw_segs = [s for s in norm.split("/") if s]
    segs = [s.rstrip(". ") if os.name == "nt" else s for s in raw_segs]
    for seg in segs:
        if seg in _SENSITIVE_DIRS:
            return True
    if not segs:
        return False
    base = segs[-1]
    if base in _SENSITIVE_EXACT_NAMES:
        return True
    if base.startswith(".env.") and not any(base.endswith(sfx) for sfx in _SAFE_ENV_SUFFIXES):
        return True
    _, ext = os.path.splitext(base)
    if ext in _SENSITIVE_EXTS:
        return True
    if base.endswith(".json") and (
        base.startswith("client_secret")
        or base.startswith("client-secret")
        or base.startswith("service-account")
        or base.startswith("service_account")
    ):
        return True
    return False


def _has_git_component(path_str: str) -> bool:
    """Return True if any path component equals '.git' (case-folded for macOS/Windows + Windows trailing dots/spaces)."""
    norm = os.path.abspath(path_str).replace("\\", "/").lower()
    for seg in norm.split("/"):
        cleaned = seg.rstrip(". ") if os.name == "nt" else seg
        if cleaned == ".git":
            return True
    return False


def _is_subpath(candidate: str, root_path: str) -> bool:
    c_norm = os.path.normcase(os.path.abspath(candidate))
    r_norm = os.path.normcase(os.path.abspath(root_path))
    try:
        return os.path.commonpath([c_norm, r_norm]) == r_norm
    except ValueError:
        return False


def _resolve_real_with_ancestors(abs_path: str) -> str:
    """Resolve symlinks and Windows junctions (including dangling ones via lexists) up to nearest existing ancestor."""
    if os.path.lexists(abs_path):
        return os.path.realpath(abs_path)
    probe = abs_path
    tail_parts: List[str] = []
    while not os.path.lexists(probe):
        parent, base = os.path.split(probe)
        if parent == probe:
            break
        tail_parts.append(base)
        probe = parent
    return os.path.join(os.path.realpath(probe), *reversed(tail_parts))


def ensure_within_root(root: str, target_path: str, block_git: bool = True, block_secrets: bool = True) -> str:
    """Resolve target_path (including symlinks & junctions) and raise ValueError if it escapes root, touches .git, or targets secrets."""
    if not isinstance(target_path, str) or not target_path.strip():
        raise ValueError("Blocked empty target path.")
    if "\x00" in target_path:
        raise ValueError("Blocked NUL byte in path.")
    _, tail = os.path.splitdrive(target_path)
    if os.name == "nt" and ":" in tail:
        raise ValueError("Blocked alternate data stream syntax in path: %s" % target_path)

    root_abs = os.path.abspath(root)
    root_real = os.path.realpath(root_abs)
    joined = target_path if os.path.isabs(target_path) else os.path.join(root_abs, target_path)
    full = os.path.abspath(joined)
    real_target = _resolve_real_with_ancestors(full)

    if not _is_subpath(full, root_abs) or not _is_subpath(real_target, root_real):
        raise ValueError("Blocked path outside workspace root: %s" % target_path)

    if block_git and (_has_git_component(full) or _has_git_component(real_target)):
        raise ValueError("Blocked path inside .git directory: %s" % target_path)

    if block_secrets and (is_sensitive_path(full) or is_sensitive_path(real_target)):
        raise ValueError(
            "Blocked sensitive secret file (set CODEMODE_ALLOW_SECRETS=1 to override): %s" % target_path
        )

    return full


def atomic_write_text(root: str, rel_or_abs_path: str, content: str) -> str:
    """Atomically write UTF-8 LF text inside root using temp file + os.replace (symlink, junction & .git safe)."""
    full = ensure_within_root(root, rel_or_abs_path, block_git=True)
    if os.path.islink(full):
        raise ValueError("Refusing to overwrite symlink target: %s" % rel_or_abs_path)
    parent = os.path.dirname(full)
    os.makedirs(parent, exist_ok=True)
    ensure_within_root(root, parent, block_git=True)
    ensure_within_root(root, full, block_git=True)
    real_parent = os.path.realpath(parent)
    real_full = os.path.join(real_parent, os.path.basename(full))
    if os.path.islink(real_full):
        raise ValueError("Refusing to overwrite symlink target: %s" % rel_or_abs_path)
    ensure_within_root(os.path.realpath(os.path.abspath(root)), real_full, block_git=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = None
    tmp_path = None
    for _ in range(32):
        cand = os.path.join(real_parent, ".memir_tmp_" + os.urandom(8).hex() + ".tmp")
        try:
            fd = os.open(cand, flags, 0o600)
            tmp_path = cand
            break
        except FileExistsError:
            continue
    if fd is None or tmp_path is None:
        raise OSError("Failed to allocate temp file in %s" % real_parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_path, real_full)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return full


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cache_path(root: str) -> str:
    return os.path.join(os.path.abspath(root), MEMIR_DIR_NAME, CACHE_FILE_NAME)


def snapshot_path(root: str) -> str:
    return os.path.join(os.path.abspath(root), MEMIR_DIR_NAME, SNAPSHOT_FILE_NAME)


def load_cache(root: str) -> Dict:
    """Strictly read-only load of .memir/cache.json (returns empty structure if absent or symlink-escaped)."""
    p = cache_path(root)
    try:
        ensure_within_root(root, p, block_git=True)
    except ValueError:
        return {"version": 1, "files": {}}
    if not os.path.isfile(p):
        return {"version": 1, "files": {}}
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("files"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "files": {}}


def apply_cache(doc: IRDocument, root: str) -> Dict[str, int]:
    """Merge cached Tier-2 summaries into doc in RAM (0 disk writes). Returns stats dict."""
    raw = load_cache(root)
    files_map = raw.get("files") or {}
    stats = {"fresh": 0, "stale": 0, "doc": 0, "auto": 0, "undoc": 0}

    for f in doc.files:
        fentry = files_map.get(f.rel_path) or {}
        if isinstance(fentry, dict) and fentry.get("file_summary"):
            f.file_summary = telegraphic(str(fentry["file_summary"]), max_words=12)
        sym_map = fentry.get("symbols") if isinstance(fentry, dict) else {}
        if not isinstance(sym_map, dict):
            sym_map = {}

        for s in f.symbols:
            cent = sym_map.get(s.local_key)
            if isinstance(cent, dict) and cent.get("summary"):
                if cent.get("body_sha1") == s.body_sha1:
                    s.summary = telegraphic(str(cent["summary"]), max_words=12)
                    s.summary_source = "cache"
                    stats["fresh"] += 1
                else:
                    s.summary = telegraphic(str(cent["summary"]), max_words=10)
                    s.summary_source = "stale"
                    stats["stale"] += 1
            elif s.docstring:
                s.summary = s.docstring
                s.summary_source = "doc"
                stats["doc"] += 1
            elif s.auto_hint:
                s.summary = s.auto_hint
                s.summary_source = "auto"
                stats["auto"] += 1
            else:
                s.summary = ""
                s.summary_source = ""
                stats["undoc"] += 1

    doc.cache_stats = stats
    return stats


def get_stale_symbols(
    doc: IRDocument,
    filter_paths: Optional[Sequence[str]] = None,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """List symbols needing Tier-2 summary enrichment (stale hash OR undocumented, excluding docstring-covered)."""
    norm_filters = [p.replace("\\", "/").strip("/") for p in (filter_paths or []) if p and str(p).strip()]
    rows: List[Tuple[int, str, IRSymbol, str]] = []
    for f in doc.files:
        if norm_filters:
            rp = f.rel_path.replace("\\", "/")
            if not any(rp == flt or rp.startswith(flt + "/") or flt in rp for flt in norm_filters):
                continue
        for s in f.symbols:
            if s.summary_source in ("cache", "doc"):
                continue
            reason = "stale" if s.summary_source == "stale" else "missing"
            rows.append((-s.hotness, f.rel_path, s, reason))

    rows.sort(key=lambda x: (x[0], x[1], x[2].start_line))
    if not rows:
        return "# stale: 0 symbols (all symbols have fresh cache or live docstring)"

    out = ["# stale: %d symbols (ranked by hotness; excludes docstring-covered)" % len(rows)]
    for _, rp, s, reason in rows:
        out.append(
            "  [%s] %s (%s:%d-%d) hot=%d"
            % (reason, s.sym_id, rp, s.start_line, s.end_line, s.hotness)
        )
    return slice_utf8_bytes("\n".join(out), max_chars)


def update_cache(
    root: str,
    doc: IRDocument,
    summaries: Optional[Dict[str, str]] = None,
    file_summaries: Optional[Dict[str, str]] = None,
    prune: bool = True,
    dry_run: bool = False,
) -> Dict:
    """Update .memir/cache.json using stable file-local symbol keys and current body_sha1.

    Accepts symbol keys as canonical '<mod>:<Class.func>' OR '<rel_path>::<Class.func>'.
    """
    existing = load_cache(root)
    files_data: Dict[str, Dict] = dict(existing.get("files") or {})

    # Build lookup tables from live doc
    by_sym_id: Dict[str, Tuple[IRFile, IRSymbol]] = {}
    by_rel_local: Dict[str, Tuple[IRFile, IRSymbol]] = {}
    live_files: Dict[str, IRFile] = {}

    for f in doc.files:
        live_files[f.rel_path] = f
        for s in f.symbols:
            by_sym_id[s.sym_id] = (f, s)
            by_rel_local["%s::%s" % (f.rel_path, s.local_key)] = (f, s)

    updated_syms = 0
    updated_files = 0
    unresolved: List[str] = []

    for key, raw_sum in (summaries or {}).items():
        clean_sum = telegraphic(str(raw_sum), max_words=12)
        if not clean_sum:
            continue
        hit = by_sym_id.get(key) or by_rel_local.get(key)
        if hit is None:
            unresolved.append(key)
            continue
        f, s = hit
        fentry = files_data.setdefault(f.rel_path, {"file_sha1": f.file_sha1, "symbols": {}})
        fentry["file_sha1"] = f.file_sha1
        fentry.setdefault("symbols", {})
        fentry["symbols"][s.local_key] = {
            "body_sha1": s.body_sha1,
            "summary": clean_sum,
            "source": "ai",
        }
        updated_syms += 1

    for rp, raw_fsum in (file_summaries or {}).items():
        norm_rp = rp.replace("\\", "/").lstrip("./")
        clean_fs = telegraphic(str(raw_fsum), max_words=12)
        if not clean_fs:
            continue
        f = live_files.get(norm_rp)
        if f is None:
            unresolved.append(rp)
            continue
        fentry = files_data.setdefault(f.rel_path, {"file_sha1": f.file_sha1, "symbols": {}})
        fentry["file_sha1"] = f.file_sha1
        fentry["file_summary"] = clean_fs
        fentry.setdefault("symbols", {})
        updated_files += 1

    pruned_files = 0
    pruned_syms = 0
    if prune:
        for rp in list(files_data.keys()):
            if rp not in live_files:
                del files_data[rp]
                pruned_files += 1
                continue
            live_locals = {s.local_key for s in live_files[rp].symbols}
            smap = files_data[rp].get("symbols") or {}
            for lk in list(smap.keys()):
                if lk not in live_locals:
                    del smap[lk]
                    pruned_syms += 1

    payload = {
        "version": 1,
        "updated_at": _utc_now(),
        "files": files_data,
    }
    if not dry_run:
        atomic_write_text(root, cache_path(root), json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    return {
        "dry_run": dry_run,
        "updated_symbols": updated_syms,
        "updated_files": updated_files,
        "pruned_files": pruned_files,
        "pruned_symbols": pruned_syms,
        "unresolved": unresolved,
        "path": os.path.join(MEMIR_DIR_NAME, CACHE_FILE_NAME),
    }


def load_snapshot(root: str) -> Optional[Dict]:
    p = snapshot_path(root)
    try:
        ensure_within_root(root, p, block_git=True)
    except ValueError:
        return None
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("ir"), str):
            return data
    except (OSError, ValueError):
        pass
    return None


def save_snapshot(root: str, ir_text: str, label: Optional[str] = None, dry_run: bool = False) -> Dict:
    snap_id = label or _utc_now()
    payload = {"version": 1, "id": snap_id, "ir": ir_text}
    if not dry_run:
        atomic_write_text(root, snapshot_path(root), json.dumps(payload, ensure_ascii=False))
    return {"dry_run": dry_run, "id": snap_id, "bytes": len(ir_text.encode("utf-8")), "path": os.path.join(MEMIR_DIR_NAME, SNAPSHOT_FILE_NAME)}


# ---------------------------------------------------------------------------
# Incremental Tier-1 Structural Disk Index (.memir/index.json)
# Strictly READ-ONLY on load_disk_index(); explicit atomic opt-in write on save_disk_index().
# ---------------------------------------------------------------------------

def index_path(root: str) -> str:
    return os.path.join(os.path.abspath(root), MEMIR_DIR_NAME, INDEX_FILE_NAME)


def _serialize_ir_file(f: IRFile, mtime_ns: int, size: int) -> Dict:
    out = {
        "m": int(mtime_ns),
        "z": int(size),
        "l": f.lang,
        "h": f.file_sha1,
        "lc": int(f.line_count),
        "fs": f.file_summary,
        "im": list(f.imports),
        "ia": dict(f.import_aliases),
        "rx": list(f.reexports),
        "sc": [[int(ln), ttl] for ln, ttl in (f.sections or [])],
        "sy": [
            [
                s.local_key, s.kind, s.name, s.cls_name,
                int(s.start_line), int(s.end_line), s.args, s.bases,
                s.docstring, s.auto_hint, s.body_sha1, list(s.raw_calls),
            ]
            for s in f.symbols
        ],
        "rt": [[r.method, r.path, int(r.start_line), int(r.end_line), r.handler, r.intent] for r in f.routes],
        "tb": [[t.name, [[fld.name, fld.type_name, list(fld.constraints)] for fld in t.fields]] for t in f.tables],
        "ui": [[u.name, u.props, u.state, list(u.targets), u.intent] for u in f.uis],
        "ev": [[e.name, bool(e.required), e.purpose] for e in f.envs],
        "cb": {k: list(v) for k, v in (f.class_bases or {}).items()},
        "cs": {k: [int(v[0]), int(v[1])] for k, v in (f.class_spans or {}).items()},
    }
    if f.call_sites is not None:
        out["cl"] = {k: [[int(ln), rv] for ln, rv in v] for k, v in f.call_sites.items()}
    return out


def _deserialize_ir_file(rel_path: str, d: Dict) -> Optional[Tuple[int, int, IRFile]]:
    try:
        mtime_ns = int(d["m"])
        size = int(d["z"])
        syms = [
            IRSymbol(
                sym_id="",
                local_key=str(row[0]),
                kind=str(row[1]),
                name=str(row[2]),
                cls_name=(str(row[3]) if row[3] is not None else None),
                rel_path=rel_path,
                start_line=int(row[4]),
                end_line=int(row[5]),
                args=str(row[6]),
                bases=str(row[7]),
                docstring=str(row[8]),
                auto_hint=str(row[9]),
                body_sha1=str(row[10]),
                raw_calls=[str(x) for x in (row[11] or [])],
            )
            for row in (d.get("sy") or [])
        ]
        routes = [
            IRRoute(
                method=str(r[0]), path=str(r[1]), rel_path=rel_path,
                start_line=int(r[2]), end_line=int(r[3]), handler=str(r[4]), intent=str(r[5]),
            )
            for r in (d.get("rt") or [])
        ]
        tables = [
            IRTable(
                name=str(t[0]),
                fields=[IRTableField(name=str(fl[0]), type_name=str(fl[1]), constraints=[str(c) for c in (fl[2] or [])]) for fl in (t[1] or [])],
                rel_path=rel_path,
            )
            for t in (d.get("tb") or [])
        ]
        uis = [
            IRUI(name=str(u[0]), props=str(u[1]), state=str(u[2]), targets=[str(x) for x in (u[3] or [])], intent=str(u[4]), rel_path=rel_path)
            for u in (d.get("ui") or [])
        ]
        envs = [
            IREnv(name=str(e[0]), required=bool(e[1]), purpose=str(e[2]), rel_path=rel_path)
            for e in (d.get("ev") or [])
        ]
        sections = [(int(sc[0]), str(sc[1])) for sc in (d.get("sc") or []) if isinstance(sc, list) and len(sc) == 2]
        irf = IRFile(
            rel_path=rel_path,
            mod_key="",
            lang=str(d.get("l") or "generic"),
            file_sha1=str(d.get("h") or ""),
            line_count=max(0, min(5_000_000, int(d.get("lc") or 0))),
            file_summary=str(d.get("fs") or ""),
            imports=[str(x) for x in (d.get("im") or [])],
            import_aliases={str(k): str(v) for k, v in (d.get("ia") or {}).items()},
            reexports=[str(x) for x in (d.get("rx") or [])],
            sections=sections,
            symbols=syms,
            routes=routes,
            tables=tables,
            uis=uis,
            envs=envs,
            class_bases={str(k): [str(x) for x in (v or [])] for k, v in (d.get("cb") or {}).items()},
            class_spans={
                str(k): (int(v[0]), int(v[1]))
                for k, v in (d.get("cs") or {}).items()
                if isinstance(v, list) and len(v) == 2
            },
            call_sites=(
                {
                    str(k): [
                        (int(item[0]), str(item[1]))
                        for item in (v or [])
                        if isinstance(item, list) and len(item) == 2
                    ]
                    for k, v in d["cl"].items()
                }
                if isinstance(d.get("cl"), dict)
                else None
            ),
        )
        return mtime_ns, size, irf
    except Exception:
        return None


def _user_index_path(root: str) -> str:
    """Out-of-tree user cache path (~/.cache/memir-index/<sha1>.json) — 0 writes inside repo."""
    import hashlib
    real = os.path.normcase(os.path.realpath(os.path.abspath(root)))
    h = hashlib.sha1(real.encode("utf-8", errors="replace")).hexdigest()[:16]
    base = os.environ.get("MEMIR_CACHE_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "memir-index")
    return os.path.join(base, "idx_%s.json" % h)


def _load_index_file(p: str) -> Dict[str, Tuple[int, int, IRFile]]:
    if not os.path.isfile(p):
        return {}
    try:
        st = os.stat(p)
        if st.st_size <= 0 or st.st_size > MAX_DISK_INDEX_BYTES:
            return {}
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != INDEX_VERSION:
        return {}
    raw_files = data.get("files")
    if not isinstance(raw_files, dict):
        return {}
    out: Dict[str, Tuple[int, int, IRFile]] = {}
    for rel, entry in raw_files.items():
        if not isinstance(rel, str) or not rel or "\x00" in rel or os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/"):
            continue
        if _has_git_component(rel) or is_sensitive_path(rel):
            continue
        if not isinstance(entry, dict):
            continue
        parsed = _deserialize_ir_file(rel, entry)
        if parsed is not None:
            out[rel] = parsed
    return out


def load_disk_index(root: str) -> Dict[str, Tuple[int, int, IRFile]]:
    """Strictly READ-ONLY load of .memir/index.json (fails closed to {} on missing/corrupt/unsafe entries)."""
    p = index_path(root)
    try:
        ensure_within_root(root, p, block_git=True)
    except ValueError:
        return {}
    return _load_index_file(p)


def load_user_disk_index(root: str) -> Dict[str, Tuple[int, int, IRFile]]:
    """Load out-of-tree read-only user cache (~/.cache/memir-index) without touching the repo."""
    if os.environ.get("MEMIR_NO_USER_CACHE") == "1":
        return {}
    return _load_index_file(_user_index_path(root))


def save_user_disk_index(root: str, entries: Dict[str, Tuple[int, int, IRFile]]) -> bool:
    """Persist Tier-1 structural metadata strictly outside the repo in ~/.cache/memir-index."""
    if os.environ.get("MEMIR_NO_USER_CACHE") == "1" or not entries:
        return False
    target = _user_index_path(root)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        serialized: Dict[str, Dict] = {}
        for rel, (mtime_ns, size, irf) in sorted(entries.items()):
            if not rel or "\x00" in rel or _has_git_component(rel) or is_sensitive_path(rel):
                continue
            serialized[rel] = _serialize_ir_file(irf, mtime_ns, size)
        payload = {
            "version": INDEX_VERSION,
            "updated_at": _utc_now(),
            "file_count": len(serialized),
            "files": serialized,
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(raw.encode("utf-8")) > MAX_DISK_INDEX_BYTES:
            return False
        tmp = target + "." + os.urandom(6).hex() + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(raw)
        os.replace(tmp, target)
        return True
    except OSError:
        return False


def save_disk_index(
    root: str,
    entries: Dict[str, Tuple[int, int, IRFile]],
    dry_run: bool = False,
) -> Dict:
    """Atomically persist non-sensitive Tier-1 structural metadata to .memir/index.json."""
    serialized: Dict[str, Dict] = {}
    for rel, (mtime_ns, size, irf) in sorted(entries.items()):
        if not rel or "\x00" in rel or _has_git_component(rel) or is_sensitive_path(rel):
            continue
        serialized[rel] = _serialize_ir_file(irf, mtime_ns, size)
    payload = {
        "version": INDEX_VERSION,
        "updated_at": _utc_now(),
        "file_count": len(serialized),
        "files": serialized,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if not dry_run:
        atomic_write_text(root, index_path(root), raw)
    return {
        "dry_run": dry_run,
        "version": INDEX_VERSION,
        "indexed_files": len(serialized),
        "bytes": len(raw.encode("utf-8")),
        "path": os.path.join(MEMIR_DIR_NAME, INDEX_FILE_NAME),
    }
