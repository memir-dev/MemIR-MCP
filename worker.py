#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Persistent Python worker for CodeModeAgy v1.3.1.

Features:
  - Preserves variables, imports, and functions across calls
  - Auto-reloads modified local .py modules between calls
  - Hides redundant [value] None outputs
  - Shared-budget Smart Overflow: strips ANSI, guarantees combined stdout+stderr+value stays
    within 8800B UTF-8 (anti-spill), saves full stdout/stderr into `_last_out`/`_last_err`
  - Watchdog timeout: captures partial stdout/stderr and hung call stack before exit
  - Built-in zero-dependency helpers (via cm_helpers.py): find_files, grep, fuzzy_files, git,
    batch_search, outline, read_slices, apply_edits, undo_edits, run_checks, grep_out, read_json, tree, state
  - Bounded linecache so long sessions do not leak memory
"""
import ast
import importlib
import io
import json
import linecache
import os
import site
import sys
import threading
import traceback
import types

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if _BASE_DIR not in sys.path:
    sys.path.insert(0, _BASE_DIR)

_SANDBOX_ENABLED = os.environ.get("CODEMODE_SANDBOX") == "1"
_SANDBOX_ROOT = (
    os.path.realpath(
        os.path.abspath(
            os.environ.get("CODEMODE_SANDBOX_ROOT")
            or os.environ.get("CODEMODE_WORKSPACE_ROOT")
            or os.getcwd()
        )
    )
    if _SANDBOX_ENABLED
    else ""
)


def _build_stdlib_prefixes():
    roots = {os.path.normcase(os.path.dirname(os.path.abspath(os.__file__)))}
    for fn in (getattr(site, "getsitepackages", None), getattr(site, "getusersitepackages", None)):
        if fn is None:
            continue
        try:
            res = fn()
            items = [res] if isinstance(res, str) else list(res)
            for p in items:
                if p:
                    roots.add(os.path.normcase(os.path.abspath(p)))
        except Exception:
            pass
    return tuple(sorted(roots))


_STDLIB_PREFIXES = _build_stdlib_prefixes()


def _install_sandbox_audit_hook(sandbox_root):
    """Install irreversible CPython sys.addaudithook BEFORE importing helpers or user code.

    Uses ONLY captured C primitives (`nt`/`posix` builtins) and pure str/tuple ops inside an
    immutable closure — zero calls to `ntpath`, `posixpath`, `os.path`, or mutable `builtins`
    so monkey-patching `os.path.*`, `builtins.len`, `builtins.any`, or `cm_helpers` cannot
    bypass or weaken path/import/network/subprocess enforcement.
    """
    _is_nt = os.name == "nt"
    _os_sep = "\\" if _is_nt else "/"
    _isinstance = isinstance
    _str = str
    _bytes = bytes
    _int = int
    _len = len
    _any = any
    _reversed = reversed
    _range = range
    _getattr = getattr
    _PermErr = PermissionError
    _OSErr = OSError
    _FNFErr = FileNotFoundError
    _Exc = Exception
    _S_IFMT = 0o170000
    _S_IFLNK = 0o120000
    _S_IFDIR = 0o040000
    _O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
    _O_WRITE_MASK = (
        getattr(os, "O_WRONLY", 1)
        | getattr(os, "O_RDWR", 2)
        | getattr(os, "O_CREAT", 0)
        | getattr(os, "O_TRUNC", 0)
        | getattr(os, "O_APPEND", 0)
    )
    _fs_enc = sys.getfilesystemencoding() or "utf-8"

    if _is_nt:
        import nt as _c_os
        _c_getfull = _c_os._getfullpathname
        _c_getfinal = _c_os._getfinalpathname
        _c_lstat = _c_os.lstat
        _c_stat = _c_os.stat
        _c_getcwd = _c_os.getcwd
    else:
        import posix as _c_os
        _c_lstat = _c_os.lstat
        _c_stat = _c_os.stat
        _c_readlink = _c_os.readlink
        _c_getcwd = _c_os.getcwd

    def _strip_win_extended(p):
        if p.startswith("\\\\?\\UNC\\"):
            return "\\\\" + p[8:]
        if p.startswith("\\\\?\\"):
            return p[4:]
        return p

    def _c_raw_abs(path_s):
        """Return absolute path WITHOUT lexically collapsing '..' on POSIX (so symlinks expand before '..')."""
        if _is_nt:
            return _strip_win_extended(_c_getfull(path_s))
        if path_s.startswith("/"):
            return path_s
        cwd_s = _c_getcwd()
        return (cwd_s.rstrip("/") + "/" + path_s) if cwd_s != "/" else ("/" + path_s)

    def _c_abs(path_s):
        if _is_nt:
            return _strip_win_extended(_c_getfull(path_s))
        raw_s = _c_raw_abs(path_s)
        parts = []
        for seg in raw_s.split("/"):
            if not seg or seg == ".":
                continue
            if seg == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(seg)
        return "/" + "/".join(parts)

    def _c_real(raw_abs_p):
        if _is_nt:
            try:
                return _strip_win_extended(_c_getfinal(raw_abs_p))
            except _OSErr:
                pass
            # Walk up only through genuinely non-existent trailing segments; fail closed on dangling junctions
            cur = raw_abs_p.rstrip("\\/")
            tail = []
            while True:
                if not cur or (_len(cur) == 2 and cur[1] == ":"):
                    break
                try:
                    _c_lstat(cur)
                    break
                except _FNFErr:
                    idx = cur.rfind("\\")
                    idx2 = cur.rfind("/")
                    cut = idx if idx > idx2 else idx2
                    if cut <= 0:
                        break
                    tail.append(cur[cut + 1 :])
                    cur = cur[:cut]
                    if _len(cur) == 2 and cur[1] == ":":
                        cur = cur + "\\"
                        break
                except _OSErr:
                    raise _PermErr("[sandbox] Blocked unresolvable path: %s" % raw_abs_p)
            try:
                base_real = _strip_win_extended(_c_getfinal(cur))
            except _OSErr:
                raise _PermErr("[sandbox] Blocked dangling symlink or junction: %s" % raw_abs_p)
            res = base_real.rstrip("\\")
            for seg in _reversed(tail):
                res = res + "\\" + seg
            return res

        # POSIX pure-C iterative symlink resolver (max 40 hops) — expands symlinks BEFORE evaluating '..'
        cur_p = raw_abs_p
        for _ in _range(40):
            segs = [s for s in cur_p.split("/") if s and s != "."]
            resolved = ""
            expanded = False
            i = 0
            n = _len(segs)
            while i < n:
                seg = segs[i]
                if seg == "..":
                    cut = resolved.rfind("/")
                    resolved = resolved[:cut] if cut > 0 else ""
                    i += 1
                    continue
                cand = resolved + "/" + seg
                try:
                    st = _c_lstat(cand)
                except _FNFErr:
                    # Non-existent tail: append remaining lexical segments
                    resolved = cand
                    i += 1
                    while i < n:
                        s2 = segs[i]
                        if s2 == "..":
                            cut = resolved.rfind("/")
                            resolved = resolved[:cut] if cut > 0 else ""
                        elif s2 and s2 != ".":
                            resolved = resolved + "/" + s2
                        i += 1
                    break
                except _OSErr:
                    raise _PermErr("[sandbox] Blocked unresolvable path: %s" % raw_abs_p)
                if (st.st_mode & _S_IFMT) == _S_IFLNK:
                    try:
                        link_tgt = _c_readlink(cand)
                    except _OSErr:
                        raise _PermErr("[sandbox] Blocked unreadable symlink: %s" % raw_abs_p)
                    rest = "/".join(segs[i + 1 :])
                    if link_tgt.startswith("/"):
                        cur_p = link_tgt + (("/" + rest) if rest else "")
                    else:
                        base_dir = resolved if resolved else "/"
                        cur_p = base_dir.rstrip("/") + "/" + link_tgt + (("/" + rest) if rest else "")
                    expanded = True
                    break
                resolved = cand
                i += 1
            if not expanded:
                return resolved or "/"
        raise _PermErr("[sandbox] Blocked symlink loop: %s" % raw_abs_p)

    def _norm_cmp(p):
        if _is_nt:
            return p.replace("/", "\\").lower().rstrip("\\")
        return p.rstrip("/") or "/"

    def _is_under_c(cand_p, base_norm):
        cn = _norm_cmp(cand_p)
        if cn == base_norm:
            return True
        if base_norm == "/":
            return cn.startswith("/")
        return cn.startswith(base_norm + _os_sep)

    root_real = _c_real(_c_raw_abs(sandbox_root))
    root_norm = _norm_cmp(root_real)

    ro_dirs_set = set()
    for p in (
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        sys.base_exec_prefix,
        os.path.dirname(os.path.abspath(os.__file__)),
        _BASE_DIR,
    ) + _STDLIB_PREFIXES:
        if p:
            try:
                ro_dirs_set.add(_norm_cmp(_c_real(_c_raw_abs(p))))
            except _Exc:
                pass
    ro_runtime_norms = tuple(sorted(ro_dirs_set))

    sens_dirs = frozenset({".ssh", ".gnupg", ".aws", ".kube"})
    sens_exact = frozenset({
        ".env", ".npmrc", ".pypirc", ".netrc", "_netrc", ".htpasswd", ".pgpass",
        ".my.cnf", ".git-credentials", ".dockerconfigjson",
        "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "master.key",
        "credentials.json", "client_secret.json", "service_account.json",
        "service-account.json", "secrets.json", "secrets.yaml", "secrets.yml",
        "secrets.toml", "secrets.ini", "credentials.yml.enc",
    })
    safe_env_sfx = (".example", ".sample", ".template", ".dist", ".defaults", ".schema", ".spec", ".md", ".txt")
    sens_exts = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ovpn", ".ppk"})
    blocked_env_prefixes = ("CODEMODE_", "MEMIR_", "CODE_MODE_", "PYTHON", "LD_", "DYLD_", "PATH")

    blocked_modules = frozenset({
        "_imp", "_winapi", "_posixsubprocess", "subprocess", "ctypes", "_ctypes",
        "cffi", "_cffi_backend", "_socket", "socket", "winreg", "msvcrt",
        "pty", "fcntl", "_multiprocessing", "multiprocessing",
        "_sqlite3", "sqlite3", "webbrowser", "http", "urllib",
        "ftplib", "smtplib", "poplib", "imaplib", "nntplib", "telnetlib",
        "ssl", "_ssl", "asyncio", "_overlapped", "select", "selectors",
        "mmap", "resource", "signal",
    })
    blocked_exact_events = frozenset({
        "subprocess.Popen",
        "os.system",
        "os.popen",
        "os.spawn",
        "os.exec",
        "os.posix_spawn",
        "os.fork",
        "os.forkpty",
        "pty.spawn",
        "os.startfile",
        "os.kill",
        "os.killpg",
        "os.add_dll_directory",
        "os.symlink",
        "os.link",
        "mmap.__new__",
    })
    blocked_prefixes = (
        "socket.",
        "urllib.",
        "http.client.",
        "ftplib.",
        "smtplib.",
        "poplib.",
        "imaplib.",
        "nntplib.",
        "telnetlib.",
        "webbrowser.",
        "winreg.",
        "ctypes.",
        "cffi.",
        "fcntl.",
        "sqlite3.",
    )
    read_dir_events = frozenset({"os.listdir", "os.scandir", "glob.glob", "pathlib.Path.glob", "pathlib.Path.rglob"})
    single_write_events = frozenset({
        "os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.chmod",
        "os.chown", "os.truncate", "os.utime", "os.chflags", "os.lchflags",
        "os.setxattr", "os.removexattr", "shutil.rmtree",
    })
    read_meta_events = frozenset({"os.getxattr", "os.listxattr"})
    dual_write_events = frozenset({"os.rename", "os.replace", "shutil.copyfile", "shutil.move"})

    def _is_git_or_secret(path_s):
        norm = path_s.replace("\\", "/").lower()
        segs = [s.rstrip(". ") if _is_nt else s for s in norm.split("/") if s]
        for s in segs:
            if s == ".git" or s in sens_dirs:
                return True
        if not segs:
            return False
        base = segs[-1]
        if base in sens_exact:
            return True
        if base.startswith(".env."):
            for sfx in safe_env_sfx:
                if base.endswith(sfx):
                    return False
            return True
        dot = base.rfind(".")
        if dot > 0 and base[dot:] in sens_exts:
            return True
        if base.endswith(".json") and (
            base.startswith("client_secret")
            or base.startswith("client-secret")
            or base.startswith("service-account")
            or base.startswith("service_account")
        ):
            return True
        return False

    def _decode_path_strict(raw_p):
        if raw_p is None:
            return _c_getcwd()
        if _isinstance(raw_p, _str):
            return raw_p
        if _isinstance(raw_p, _bytes):
            try:
                return raw_p.decode(_fs_enc, "surrogateescape")
            except _Exc:
                raise _PermErr("[sandbox] Blocked non-decodable bytes path.")
        if _isinstance(raw_p, _int):
            raise _PermErr("[sandbox] Blocked file-descriptor path operation in --sandbox mode.")
        fsp = _getattr(raw_p, "__fspath__", None)
        if fsp is not None:
            try:
                val = fsp()
                if _isinstance(val, _str):
                    return val
                if _isinstance(val, _bytes):
                    return val.decode(_fs_enc, "surrogateescape")
            except _Exc:
                pass
        raise _PermErr("[sandbox] Blocked unsupported path object in --sandbox mode.")

    def _check_path(raw_p, allow_runtime_read=False, label="access", reject_dir=False):
        path_s = _decode_path_strict(raw_p)
        if "\x00" in path_s:
            raise _PermErr("[sandbox] Blocked NUL byte in path.")
        if _is_nt:
            # Reject Windows ADS (colon anywhere after optional drive prefix like C:)
            check_ads = path_s[2:] if (_len(path_s) >= 2 and path_s[1] == ":") else path_s
            if ":" in check_ads:
                raise _PermErr("[sandbox] Blocked alternate data stream syntax in path: %s" % path_s)
        raw_abs = _c_raw_abs(path_s)
        abs_p = _c_abs(path_s)
        real_p = _c_real(raw_abs)
        if reject_dir:
            try:
                st = _c_stat(real_p)
                if (st.st_mode & _S_IFMT) == _S_IFDIR:
                    raise _PermErr("[sandbox] Blocked opening directory file descriptor in --sandbox mode: %s" % path_s)
            except _PermErr:
                raise
            except _OSErr:
                pass
        if _is_git_or_secret(raw_abs) or _is_git_or_secret(abs_p) or _is_git_or_secret(real_p):
            raise _PermErr("[sandbox] Blocked %s to .git or sensitive secret path: %s" % (label, path_s))
        if _is_under_c(abs_p, root_norm) and _is_under_c(real_p, root_norm):
            return
        if allow_runtime_read:
            for rt in ro_runtime_norms:
                if _is_under_c(real_p, rt):
                    return
        raise _PermErr("[sandbox] Blocked %s outside workspace root (%s): %s" % (label, root_real, path_s))

    def _hook(event, args):
        if event == "import":
            if _len(args) > 0:
                mod = args[0]
                if _isinstance(mod, _str):
                    top = mod.split(".", 1)[0]
                    if mod in blocked_modules or top in blocked_modules:
                        raise _PermErr("[sandbox] Blocked import of '%s' in --sandbox mode." % mod)
            return
        if event in blocked_exact_events or event.startswith(blocked_prefixes):
            raise _PermErr("[sandbox] Blocked %s in --sandbox mode (network, subprocess, sqlite, symlinks & FFI disabled)." % event)
        if event in ("os.putenv", "os.unsetenv"):
            if _len(args) > 0:
                k = args[0].decode("utf-8", "replace") if _isinstance(args[0], _bytes) else _str(args[0])
                ku = k.upper()
                for pref in blocked_env_prefixes:
                    if ku == pref or ku.startswith(pref):
                        raise _PermErr("[sandbox] Blocked modifying protected environment variable: %s" % k)
            return
        if event == "open":
            n_args = _len(args)
            path_arg = args[0] if n_args > 0 else None
            mode_arg = args[1] if n_args > 1 else None
            flags_arg = args[2] if n_args > 2 else None
            if _isinstance(path_arg, _int):
                # Allow io.open(fd, mode) only when mode_arg is a string (e.g. os.fdopen after mkstemp);
                # reject raw os.open int paths (mode_arg is None).
                if not _isinstance(mode_arg, _str):
                    raise _PermErr("[sandbox] Blocked raw fd open in --sandbox mode.")
                return
            is_raw_os_open = mode_arg is None
            if is_raw_os_open and _O_DIRECTORY and _isinstance(flags_arg, _int) and (flags_arg & _O_DIRECTORY):
                raise _PermErr("[sandbox] Blocked O_DIRECTORY open in --sandbox mode.")
            is_write = False
            if _isinstance(mode_arg, _str):
                for ch in ("w", "a", "x", "+"):
                    if ch in mode_arg:
                        is_write = True
                        break
            if _isinstance(flags_arg, _int) and (flags_arg & _O_WRITE_MASK):
                is_write = True
            _check_path(
                path_arg,
                allow_runtime_read=(not is_write),
                label=("write" if is_write else "read"),
                reject_dir=is_raw_os_open,
            )
            return
        if event == "os.chdir":
            _check_path(args[0] if _len(args) > 0 else None, allow_runtime_read=False, label="chdir")
            return
        if event in read_dir_events:
            _check_path(args[0] if _len(args) > 0 else None, allow_runtime_read=True, label=event)
            return
        if event in read_meta_events:
            _check_path(args[0] if _len(args) > 0 else None, allow_runtime_read=True, label=event)
            return
        if event in single_write_events:
            _check_path(args[0] if _len(args) > 0 else None, allow_runtime_read=False, label=event)
            return
        if event in dual_write_events:
            n_args = _len(args)
            if n_args > 0:
                _check_path(args[0], allow_runtime_read=False, label=event)
            if n_args > 1:
                _check_path(args[1], allow_runtime_read=False, label=event)
            return

    # Evict any dangerous C modules preloaded by site/importlib and scrub dangling refs before locking imports.
    # Pop '_imp' from sys.modules so user code cannot import it, while keeping _frozen_importlib._imp intact for stdlib imports.
    no_scrub_modules = frozenset({"_imp"})
    evicted_ids = set()
    for _m in tuple(sys.modules.keys()):
        _top = _m.split(".", 1)[0]
        if _m in blocked_modules or _top in blocked_modules:
            _obj = sys.modules.pop(_m, None)
            if _obj is not None and _m not in no_scrub_modules:
                evicted_ids.add(id(_obj))
    if evicted_ids:
        for _mod in tuple(sys.modules.values()):
            _md = getattr(_mod, "__dict__", None)
            if not _isinstance(_md, dict):
                continue
            for _k, _v in tuple(_md.items()):
                if id(_v) in evicted_ids:
                    try:
                        _md[_k] = None
                    except _Exc:
                        pass

    sys.addaudithook(_hook)


if _SANDBOX_ENABLED:
    _install_sandbox_audit_hook(_SANDBOX_ROOT)

import cm_helpers

sys.stdout.reconfigure(encoding="utf-8", newline="\n")
sys.stdin.reconfigure(encoding="utf-8")
REAL_STDOUT = sys.stdout

DEFAULT_MAX_CHARS = 8800
HARD_MAX_CHARS = 50000
MAX_LINECACHE_ENTRIES = 50

_HELPERS = cm_helpers.get_helpers()
_BUILTIN_NAMES = set(_HELPERS.keys())

STATE = {"__name__": "__main__"}
STATE.update(_HELPERS)
cm_helpers.bind_state(STATE, _BUILTIN_NAMES)

_EXEC_SEQ = 0
_CACHE_KEYS = []
_LAST_REPO_ROOT = None
_DRIFT_LAST_NOTIFIED = 0
_WORKER_FILE = os.path.normcase(os.path.abspath(__file__))
_HELPERS_PATH = os.path.abspath(cm_helpers.__file__)
_HELPERS_FILE = os.path.normcase(_HELPERS_PATH)
_INTERNAL_FILES = {_WORKER_FILE, _HELPERS_FILE}
_SKIP_MOD_DIRS = {"site-packages", "dist-packages", ".venv", "venv"}
try:
    _HELPERS_MTIME = os.stat(_HELPERS_PATH).st_mtime_ns
except OSError:
    _HELPERS_MTIME = None


def _hot_reload_helpers_if_updated(reloaded):
    """Hot-reload `cm_helpers.py` in-place when updated on disk without losing user RAM state."""
    global cm_helpers, _HELPERS_MTIME
    if _SANDBOX_ENABLED:
        return
    if not os.path.isfile(_HELPERS_PATH):
        return
    try:
        cur_mtime = os.stat(_HELPERS_PATH).st_mtime_ns
    except OSError:
        return
    if _HELPERS_MTIME is not None and cur_mtime == _HELPERS_MTIME:
        return
    cm_helpers = importlib.reload(cm_helpers)
    _HELPERS_MTIME = cur_mtime
    new_helpers = cm_helpers.get_helpers()
    old_builtins = set(_BUILTIN_NAMES)
    _HELPERS.clear()
    _HELPERS.update(new_helpers)
    _BUILTIN_NAMES.clear()
    _BUILTIN_NAMES.update(new_helpers.keys())
    for obsolete in old_builtins - _BUILTIN_NAMES:
        STATE.pop(obsolete, None)
    for k, fn in new_helpers.items():
        STATE[k] = fn
    cm_helpers.bind_state(STATE, _BUILTIN_NAMES)
    reloaded.append("cm_helpers")


_MOD_MTIMES = {}


def _local_py_file(mod):
    f = getattr(mod, "__file__", None)
    if not f or not isinstance(f, str):
        return None
    full = os.path.abspath(f)
    norm = os.path.normcase(full)
    if not norm.endswith(".py") or norm in _INTERNAL_FILES:
        return None
    for pref in _STDLIB_PREFIXES:
        if norm == pref or norm.startswith(pref + os.sep):
            return None
    if set(norm.split(os.sep)) & _SKIP_MOD_DIRS:
        return None
    return full


def _reload_changed_modules(reloaded):
    for name, info in list(_MOD_MTIMES.items()):
        mod = sys.modules.get(name)
        if mod is None:
            _MOD_MTIMES.pop(name, None)
            continue
        full, old_mtime = info
        if not os.path.isfile(full):
            _MOD_MTIMES.pop(name, None)
            continue
        try:
            cur_mtime = os.stat(full).st_mtime_ns
        except OSError:
            continue
        if cur_mtime == old_mtime:
            continue
        try:
            mod = importlib.reload(mod)
        except BaseException:
            _MOD_MTIMES[name] = (full, None)
            raise
        _MOD_MTIMES[name] = (full, cur_mtime)
        reloaded.append(name)
        for k, v in list(STATE.items()):
            if k.startswith("__") or k in _BUILTIN_NAMES:
                continue
            if isinstance(v, (types.FunctionType, type)) and getattr(v, "__module__", None) == name:
                orig = getattr(v, "__name__", k)
                if hasattr(mod, orig):
                    STATE[k] = getattr(mod, orig)


def _snapshot_local_modules():
    for name, mod in list(sys.modules.items()):
        if name == "__main__" or name in _MOD_MTIMES:
            continue
        if getattr(mod, "__name__", None) != name:
            continue
        full = _local_py_file(mod)
        if not full:
            continue
        try:
            _MOD_MTIMES[name] = (full, os.stat(full).st_mtime_ns)
        except OSError:
            pass


def _format_hung_stack(main_ident):
    frame = sys._current_frames().get(main_ident)
    if frame is None:
        return ""
    entries = traceback.extract_stack(frame)
    user_entries = [
        e
        for e in entries
        if e.filename.startswith("<py_exec_") or os.path.normcase(os.path.abspath(e.filename)) not in _INTERNAL_FILES
    ]
    chosen = (user_entries or entries)[-8:]
    return "".join(traceback.format_list(chosen)).rstrip()


def _head_tail_preview(text, limit, make_note):
    total_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    note = make_note(len(text), total_lines)
    note_bytes = len(note.encode("utf-8", errors="replace"))
    avail_bytes = max(200, limit - note_bytes)
    half_bytes = max(100, avail_bytes // 2)

    head = cm_helpers.slice_utf8_bytes(text, half_bytes)
    head_nl = head.rfind("\n")
    if head_nl > int(len(head) * 0.35):
        head = head[:head_nl]

    rev_tail = cm_helpers.slice_utf8_bytes(text[::-1], half_bytes)[::-1]
    tail_nl = rev_tail.find("\n")
    if tail_nl != -1 and tail_nl + 1 < len(rev_tail):
        rev_tail = rev_tail[tail_nl + 1 :]

    return head + note + rev_tail


def _exceeds_limit(text, limit):
    return len(text) > limit or len(text.encode("utf-8", errors="replace")) > limit


def _smart_overflow(text, limit, var_name="_last_out", label="overflow"):
    """Strip ANSI, save overflowing output into `STATE[var_name]`, and return UTF-8-safe head+tail."""
    cleaned = cm_helpers.strip_ansi(text)
    if not _exceeds_limit(cleaned, limit):
        return cleaned
    STATE[var_name] = cleaned
    return _head_tail_preview(
        cleaned,
        limit,
        lambda n_chars, n_lines: (
            "\n... [%s: %d chars / %d lines saved in %s; "
            "showing head+tail — filter %s in next py_exec] ...\n"
        )
        % (label, n_chars, n_lines, var_name, var_name),
    )


def _timeout_preview(text, limit, label="output"):
    """Pure head+tail preview for timeout exit without mutating `STATE` or claiming `_last_out`."""
    cleaned = cm_helpers.strip_ansi(text)
    if not _exceeds_limit(cleaned, limit):
        return cleaned
    return _head_tail_preview(
        cleaned,
        limit,
        lambda n_chars, n_lines: "\n... [%s truncated on timeout: %d chars / %d lines; showing head+tail] ...\n"
        % (label, n_chars, n_lines),
    )


def _detect_repo_root(path):
    cur = os.path.abspath(path)
    for _ in range(8):
        if os.path.exists(os.path.join(cur, ".git")):
            return os.path.normcase(cur)
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return None


def execute_and_send(code, cwd=None, max_chars=DEFAULT_MAX_CHARS, timeout=60, session_name="default"):
    global _EXEC_SEQ, _LAST_REPO_ROOT, _DRIFT_LAST_NOTIFIED
    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = DEFAULT_MAX_CHARS
    limit = max(500, min(limit, HARD_MAX_CHARS))
    try:
        timeout_val = float(timeout)
    except (TypeError, ValueError):
        timeout_val = 60.0
    timeout_val = max(1.0, min(timeout_val, 600.0))

    out_buf = io.BytesIO()
    err_buf = io.BytesIO()
    out = io.TextIOWrapper(out_buf, encoding="utf-8", errors="replace", newline="\n", write_through=True)
    err = io.TextIOWrapper(err_buf, encoding="utf-8", errors="replace", newline="\n", write_through=True)
    old_out, old_err = sys.stdout, sys.stderr
    main_ident = threading.get_ident()
    resp_lock = threading.Lock()
    sent = [False]

    def _on_timeout():
        with resp_lock:
            if sent[0]:
                return
            sent[0] = True
            try:
                raw_out = out_buf.getvalue().decode("utf-8", "replace") if not out_buf.closed else ""
                raw_err = err_buf.getvalue().decode("utf-8", "replace") if not err_buf.closed else ""
                stack_txt = _format_hung_stack(main_ident)
                ts_disp = int(timeout_val) if timeout_val.is_integer() else timeout_val
                err_msg = "Timed out after %ss. Python worker '%s' was stopped; session state was lost." % (
                    ts_disp,
                    session_name,
                )
                if stack_txt:
                    err_msg += "\n[hung at]\n" + stack_txt
                payload = {
                    "ok": False,
                    "timed_out": True,
                    "stdout": _timeout_preview(raw_out, limit, "stdout"),
                    "stderr": _timeout_preview(raw_err, limit, "stderr"),
                    "value": None,
                    "has_value": False,
                    "error": err_msg,
                }
                REAL_STDOUT.write(json.dumps(payload, ensure_ascii=False) + "\n")
                REAL_STDOUT.flush()
            except BaseException:
                pass
            finally:
                os._exit(124)

    watchdog = threading.Timer(timeout_val, _on_timeout)
    watchdog.daemon = True
    watchdog.start()

    sys.stdout, sys.stderr = out, err
    val_repr = None
    has_value = False
    ok = True
    reloaded = []
    state_note = None
    try:
        if cwd:
            os.chdir(cwd)
        cur_repo = _detect_repo_root(os.getcwd())
        user_var_count = sum(1 for k in STATE if not k.startswith("_") and k not in _BUILTIN_NAMES)
        if cur_repo and _LAST_REPO_ROOT and cur_repo != _LAST_REPO_ROOT and user_var_count > 0:
            state_note = "[state note] cwd switched repo while %d user var(s) remain in RAM — pass reset=True for a clean task." % user_var_count
        if cur_repo:
            _LAST_REPO_ROOT = cur_repo
        _hot_reload_helpers_if_updated(reloaded)
        _reload_changed_modules(reloaded)
        _EXEC_SEQ += 1
        filename = "<py_exec_%d>" % _EXEC_SEQ
        linecache.cache[filename] = (len(code), None, code.splitlines(keepends=True), filename)
        _CACHE_KEYS.append(filename)
        while len(_CACHE_KEYS) > MAX_LINECACHE_ENTRIES:
            old_key = _CACHE_KEYS.pop(0)
            linecache.cache.pop(old_key, None)

        tree_ast = ast.parse(code, filename, "exec")
        last_expr = None
        if tree_ast.body and isinstance(tree_ast.body[-1], ast.Expr):
            last_expr = tree_ast.body.pop()
        if tree_ast.body:
            exec(compile(tree_ast, filename, "exec"), STATE)
        if last_expr is not None:
            value = eval(compile(ast.Expression(last_expr.value), filename, "eval"), STATE)
            if value is not None:
                val_repr = cm_helpers.strip_ansi(repr(value))
                has_value = True
    except BaseException:
        ok = False
        traceback.print_exc()
    finally:
        watchdog.cancel()
        try:
            _snapshot_local_modules()
        except Exception:
            pass
        for stream in (out, err):
            if not stream.closed:
                try:
                    stream.flush()
                except Exception:
                    pass
        sys.stdout, sys.stderr = old_out, old_err

    with resp_lock:
        if sent[0]:
            return
        sent[0] = True
        raw_out = cm_helpers.strip_ansi(out_buf.getvalue().decode("utf-8", "replace"))
        raw_err = cm_helpers.strip_ansi(err_buf.getvalue().decode("utf-8", "replace"))
        out_b = len(raw_out.encode("utf-8", "replace"))
        err_b = len(raw_err.encode("utf-8", "replace"))
        val_b = len((val_repr or "").encode("utf-8", "replace")) if has_value else 0

        # Allocate shared UTF-8 byte budget across active streams so combined response never spills
        total_b = out_b + err_b + val_b
        if total_b <= limit:
            stdout_text = raw_out
            stderr_text = raw_err
        else:
            # Reserve budget proportionally with sensible minimums per active stream
            active = (1 if out_b else 0) + (1 if err_b else 0) + (1 if val_b else 0)
            usable = max(400, limit - 60 * active)
            if has_value and val_b:
                val_cap = min(val_b, max(200, usable // 4 if (out_b or err_b) else usable))
                val_repr = cm_helpers.slice_utf8_bytes(val_repr, val_cap)
                usable = max(300, usable - len(val_repr.encode("utf-8", "replace")))
            if out_b and err_b:
                out_share = max(250, min(usable - 250, int(usable * (out_b / float(out_b + err_b)))))
                err_share = max(250, usable - out_share)
            elif out_b:
                out_share, err_share = usable, usable
            else:
                out_share, err_share = usable, usable
            stdout_text = _smart_overflow(raw_out, out_share, "_last_out", "overflow") if out_b else ""
            stderr_text = _smart_overflow(raw_err, err_share, "_last_err", "stderr overflow") if err_b else ""
            if has_value and val_repr and val_b > len(val_repr.encode("utf-8", "replace")):
                pass
        result = {
            "ok": ok,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "value": val_repr,
            "has_value": has_value,
        }
        if not state_note:
            try:
                entries = cm_helpers._user_ram_entries()
                uv = len(entries)
                total_ram = sum(sz for sz, _, _ in entries)
                high_ram = total_ram >= 32 * 1024 * 1024 and (_EXEC_SEQ - _DRIFT_LAST_NOTIFIED) >= 5
                high_count = _EXEC_SEQ >= 25 and uv >= 12 and (_EXEC_SEQ - _DRIFT_LAST_NOTIFIED) >= 25
                if high_ram or high_count:
                    _DRIFT_LAST_NOTIFIED = _EXEC_SEQ
                    top3 = entries[:3]
                    heavy_str = ", ".join("%s(%s %s)" % (nm, tn, cm_helpers._fmt_bytes(sz)) for sz, nm, tn in top3)
                    drop_args = ", ".join(repr(nm) for _, nm, _ in top3)
                    state_note = (
                        "[state note] session has %d user vars (~%s) across %d calls — heaviest: %s. "
                        "Use drop_vars(%s), drop_vars(keep=[...]), or reset=True."
                        % (uv, cm_helpers._fmt_bytes(total_ram), _EXEC_SEQ, heavy_str, drop_args)
                    )
            except Exception:
                pass
        if state_note:
            result["state_note"] = state_note
        if reloaded:
            result["reloaded"] = reloaded
        try:
            mutated = STATE.pop("_last_mutated_files", None)
            if isinstance(mutated, list) and mutated:
                result["mutated_files"] = [str(p) for p in mutated[:64]]
        except Exception:
            pass
        REAL_STDOUT.write(json.dumps(result, ensure_ascii=False) + "\n")
        REAL_STDOUT.flush()


def main():
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            REAL_STDOUT.write(json.dumps({"ok": False, "error": "Invalid JSON"}, ensure_ascii=False) + "\n")
            REAL_STDOUT.flush()
            continue
        execute_and_send(
            request.get("code") or "",
            request.get("cwd") or None,
            request.get("max_chars", DEFAULT_MAX_CHARS),
            request.get("timeout", 60),
            request.get("session") or "default",
        )


if __name__ == "__main__":
    main()
