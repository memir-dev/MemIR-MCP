#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Zero-dependency helper library for MemIR-MCP v1.4.4.

Preloaded into persistent `py_exec` sessions by `worker.py` (and runnable via CLI):
  - Search & navigation : find_files, grep, fuzzy_files, git, batch_search, tree (.gitignore-aware)
  - Reading & structure : outline, read_slices, read_json, grep_out
  - Atomic editing      : apply_edits (cwd-bounded, CRLF/BOM-safe, drift + indent recovery, diff, verify), undo_edits
  - Verification        : run_checks (concurrent, tree-kill on timeout, ANSI-stripped, head-tail folded)
  - Session diagnostics : state, strip_ansi
"""
import ast
import collections
import concurrent.futures
import difflib
import fnmatch
import gc
import json
import os
import re
import shlex
import stat
import sys
import time

if os.environ.get("CODEMODE_SANDBOX") == "1":
    shutil = None
    signal = None
    subprocess = None
else:
    import shutil
    import signal
    import subprocess


def _mkstemp_local(prefix, dir_path):
    """Create a unique temp file via O_CREAT|O_EXCL without importing tempfile/shutil/_winapi."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    base_dir = dir_path or "."
    for _ in range(32):
        cand = os.path.join(base_dir, prefix + os.urandom(8).hex() + ".tmp")
        try:
            fd = os.open(cand, flags, 0o600)
            return fd, cand
        except FileExistsError:
            continue
    raise OSError("Failed to allocate unique temp file in %s" % base_dir)

SKIP_DIRS = {
    ".git",
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".tox",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
    ".cache",
    "coverage",
    "out",
    ".turbo",
    ".svelte-kit",
    ".parcel-cache",
    ".gradle",
    ".idea",
    "bin",
    "obj",
    "Library",
    "Temp",
    "Obj",
    "Logs",
    "Intermediate",
    "Saved",
    "DerivedDataCache",
    "DerivedData",
    "Pods",
}

_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)

_FILE_TYPE_GLOBS = {
    "py": ["*.py", "*.pyi", "*.pyw"],
    "python": ["*.py", "*.pyi", "*.pyw"],
    "ts": ["*.ts", "*.tsx", "*.mts", "*.cts"],
    "typescript": ["*.ts", "*.tsx", "*.mts", "*.cts"],
    "js": ["*.js", "*.jsx", "*.mjs", "*.cjs"],
    "javascript": ["*.js", "*.jsx", "*.mjs", "*.cjs"],
    "web": ["*.html", "*.htm", "*.vue", "*.svelte", "*.css", "*.scss", "*.less"],
    "html": ["*.html", "*.htm", "*.vue", "*.svelte"],
    "css": ["*.css", "*.scss", "*.sass", "*.less"],
    "go": ["*.go"],
    "rust": ["*.rs"],
    "rs": ["*.rs"],
    "java": ["*.java"],
    "kotlin": ["*.kt", "*.kts"],
    "kt": ["*.kt", "*.kts"],
    "cs": ["*.cs"],
    "csharp": ["*.cs"],
    "cpp": ["*.c", "*.h", "*.cc", "*.cpp", "*.cxx", "*.hpp", "*.hh"],
    "c": ["*.c", "*.h"],
    "swift": ["*.swift"],
    "lua": ["*.lua", "*.luau"],
    "luau": ["*.luau", "*.lua"],
    "gdscript": ["*.gd"],
    "gd": ["*.gd"],
    "sh": ["*.sh", "*.bash", "*.zsh"],
    "ps1": ["*.ps1", "*.psm1", "*.psd1"],
    "powershell": ["*.ps1", "*.psm1", "*.psd1"],
    "md": ["*.md", "*.markdown"],
    "markdown": ["*.md", "*.markdown"],
    "json": ["*.json", "*.jsonc"],
    "yaml": ["*.yaml", "*.yml"],
    "yml": ["*.yaml", "*.yml"],
    "toml": ["*.toml"],
}

_READONLY_GIT_SUBCOMMANDS = {
    "status",
    "diff",
    "log",
    "show",
    "rev-parse",
    "ls-files",
    "blame",
    "shortlog",
    "describe",
    "rev-list",
    "cat-file",
    "ls-tree",
    "merge-base",
    "name-rev",
    "branch",
    "tag",
    "remote",
}

_DANGEROUS_GIT_GLOBAL_PREFIXES = (
    "-c",
    "--config-env",
    "--git-dir",
    "--work-tree",
    "--exec-path",
    "--namespace",
    "--super-prefix",
    "--upload-pack",
    "--ext-diff",
    "--textconv",
    "--output",
    "-o",
)

_BRANCH_READONLY_FLAGS = {
    "-a",
    "--all",
    "-r",
    "--remotes",
    "-v",
    "-vv",
    "--verbose",
    "-l",
    "--list",
    "-q",
    "--quiet",
    "-i",
    "--ignore-case",
    "--show-current",
    "--merged",
    "--no-merged",
    "--contains",
    "--no-contains",
    "--points-at",
    "--sort",
    "--format",
    "--abbrev",
    "--no-abbrev",
    "--color",
    "--no-color",
    "--column",
    "--no-column",
}

_BRANCH_VALUE_FLAGS = {"--sort", "--format", "--contains", "--no-contains", "--points-at", "--merged", "--no-merged", "--abbrev", "--color"}

_TAG_READONLY_FLAGS = {
    "-l",
    "--list",
    "-n",
    "-i",
    "--ignore-case",
    "--sort",
    "--format",
    "--merged",
    "--no-merged",
    "--contains",
    "--no-contains",
    "--points-at",
    "--color",
    "--no-color",
}

_TAG_VALUE_FLAGS = {"--sort", "--format", "--contains", "--no-contains", "--points-at", "--merged", "--no-merged", "--color", "-n"}

_HARDENED_GIT_PREFIX = [
    "--no-optional-locks",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.quotePath=false",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "gpg.program=false",
    "-c",
    "core.pager=cat",
]

_DIRECT_SAFE_BINARIES = {
    "git",
    "python",
    "python3",
    "py",
    "pytest",
    "node",
    "npm",
    "npx",
    "pnpm",
    "yarn",
    "cargo",
    "rustc",
    "go",
    "dotnet",
    "rg",
    "ruff",
    "mypy",
    "flake8",
    "black",
    "tsc",
    "eslint",
    "vitest",
    "jest",
    "mvn",
    "gradle",
}

_SHELL_META_RE = re.compile(r"[|&;<>`$%^\r\n]")
_PS_WRAPPER_RE = re.compile(
    r'^(?:pwsh|powershell)(?:\.exe)?\s+(?:-(?:NoProfile|NonInteractive|NoLogo|ExecutionPolicy\s+\S+)\s+)*-(?:Command|c)\s+(.+)$',
    re.IGNORECASE,
)

# Bound to worker.STATE at runtime via bind_state()
_STATE_REF = {}
_BUILTIN_NAMES_REF = set()
_UNDO_STACK = collections.deque(maxlen=5)
_MAX_UNDO_BATCH_BYTES = 8 * 1024 * 1024


def bind_state(state_dict, builtin_names):
    """Attach worker STATE dictionary and builtin helper name set."""
    global _STATE_REF, _BUILTIN_NAMES_REF
    _STATE_REF = state_dict
    _BUILTIN_NAMES_REF = builtin_names


class SearchList(list):
    """List subclass carrying a `.truncated` flag when a search hits its limit."""

    def __init__(self, iterable=(), truncated=False):
        super().__init__(iterable)
        self.truncated = bool(truncated)


class EditResult(str):
    """String summary carrying structured `.ok`, `.applied`, `.failed`, `.verify_ok` metadata."""

    def __new__(cls, text, ok=True, applied=None, failed=None, verify_ok=None, dry_run=False):
        obj = super().__new__(cls, text)
        obj.ok = bool(ok)
        obj.applied = list(applied or [])
        obj.failed = list(failed or [])
        obj.verify_ok = verify_ok
        obj.dry_run = bool(dry_run)
        return obj


class CheckResult(str):
    """String summary carrying structured `.ok`, `.passed`, `.failed`, `.results` metadata."""

    def __new__(cls, text, ok=True, passed=0, failed=0, results=None):
        obj = super().__new__(cls, text)
        obj.ok = bool(ok)
        obj.passed = int(passed)
        obj.failed = int(failed)
        obj.results = list(results or [])
        return obj


def strip_ansi(text):
    """Remove ANSI terminal escape sequences and normalize bare CR progress spam."""
    if not text:
        return ""
    cleaned = _ANSI_RE.sub("", text)
    if "\r" in cleaned:
        cleaned = cleaned.replace("\r\n", "\n")
        if "\r" in cleaned:
            cleaned = "\n".join(part.rsplit("\r", 1)[-1] for part in cleaned.split("\n"))
    return cleaned


def slice_utf8_bytes(text, max_bytes):
    """Safely truncate text to <= max_bytes UTF-8 without splitting multibyte codepoints."""
    if not text or max_bytes <= 0:
        return ""
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    cut = raw[:max_bytes]
    # Only back up if the cut split a multi-byte sequence (next byte is a UTF-8 continuation 10xxxxxx)
    if (raw[max_bytes] & 0xC0) == 0x80:
        while cut and (cut[-1] & 0xC0) == 0x80:
            cut = cut[:-1]
        if cut:
            cut = cut[:-1]
    return cut.decode("utf-8", errors="ignore")


def head_tail_fold(text, max_chars=2400, label="folded"):
    """Compact long text keeping both head (root cause) and tail (summary)."""
    text = strip_ansi(text or "")
    if len(text) <= max_chars:
        return text
    half = max(160, int(max_chars * 0.44))
    head = text[:half]
    tail = text[-half:]
    h_nl = head.rfind("\n")
    if h_nl > int(half * 0.4):
        head = head[:h_nl]
    t_nl = tail.find("\n")
    if t_nl != -1 and t_nl + 1 < len(tail):
        tail = tail[t_nl + 1 :]
    omitted = len(text) - len(head) - len(tail)
    return "%s\n... [%s %d chars] ...\n%s" % (head, label, omitted, tail)


def _format_output_path(full_path, cwd_abs):
    try:
        rel = os.path.relpath(full_path, cwd_abs)
        if not rel.startswith(".."):
            return rel.replace("\\", "/")
    except ValueError:
        pass
    return full_path.replace("\\", "/")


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
_RG_SECRET_EXCLUDES = (
    "!.env",
    "!*.pem",
    "!*.key",
    "!*.p12",
    "!*.pfx",
    "!*.jks",
    "!*.keystore",
    "!*.kdbx",
    "!*.ovpn",
    "!*.ppk",
    "!id_rsa",
    "!id_ed25519",
    "!id_ecdsa",
    "!id_dsa",
    "!master.key",
    "!.npmrc",
    "!.pypirc",
    "!.netrc",
    "!_netrc",
    "!.git-credentials",
    "!.htpasswd",
    "!.pgpass",
    "!.my.cnf",
    "!.dockerconfigjson",
    "!credentials.json",
    "!credentials.yml.enc",
    "!client_secret*.json",
    "!client-secret*.json",
    "!service-account*.json",
    "!service_account*.json",
    "!secrets.json",
    "!secrets.yaml",
    "!secrets.yml",
    "!secrets.toml",
    "!secrets.ini",
)


def _secrets_allowed():
    return os.environ.get("CODEMODE_ALLOW_SECRETS") == "1"


def _is_sensitive_path(path_str):
    """Return True if path points to a credential directory or sensitive secret file (unless CODEMODE_ALLOW_SECRETS=1)."""
    if _secrets_allowed() or not path_str:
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


def _should_skip_sensitive(full_path):
    if _secrets_allowed():
        return False
    if _is_sensitive_path(full_path):
        return True
    try:
        real_p = _resolve_real_path_safe(os.path.abspath(full_path))
        if _is_sensitive_path(real_p):
            return True
    except OSError:
        return True
    return False


def _has_git_component(path_str):
    """Return True if any path segment equals '.git' (case-folded for macOS/Windows + Windows trailing dots/spaces)."""
    norm = os.path.abspath(path_str).replace("\\", "/").lower()
    for seg in norm.split("/"):
        cleaned = seg.rstrip(". ") if os.name == "nt" else seg
        if cleaned == ".git":
            return True
    return False


def _resolve_real_path_safe(abs_path):
    """Resolve symlinks & Windows junctions (including dangling ones via lexists) up to nearest existing ancestor."""
    if os.path.lexists(abs_path):
        return os.path.realpath(abs_path)
    probe = abs_path
    tail_parts = []
    while not os.path.lexists(probe):
        parent, base = os.path.split(probe)
        if parent == probe:
            break
        tail_parts.append(base)
        probe = parent
    return os.path.join(os.path.realpath(probe), *reversed(tail_parts))


def _pick_display_base(root_abs, display_root=None):
    if display_root:
        return os.path.abspath(display_root)
    cwd_abs = os.getcwd()
    if _is_subpath(root_abs, cwd_abs):
        return cwd_abs
    return root_abs if os.path.isdir(root_abs) else os.path.dirname(root_abs)


def _validate_safe_read_path(raw_path, root_abs, enforce_root=False):
    """Block .git internals (incl. Windows '.git.'), NUL/ADS, and traversal/symlink/junction escapes."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None, "[error] Empty path."
    if "\x00" in raw_path:
        return None, "[error] Blocked NUL byte in path."
    _, tail = os.path.splitdrive(raw_path)
    if os.name == "nt" and ":" in tail:
        return None, "[error] Blocked alternate data stream syntax in path: %s" % raw_path
    is_abs = os.path.isabs(raw_path)
    joined = raw_path if is_abs else os.path.join(root_abs, raw_path)
    full = os.path.abspath(joined)
    real_full = _resolve_real_path_safe(full)
    if _has_git_component(full) or _has_git_component(real_full):
        return None, "[error] Blocked read inside .git directory: %s" % raw_path
    if _is_sensitive_path(full) or _is_sensitive_path(real_full):
        return None, "[error] Blocked read of sensitive secret file (set CODEMODE_ALLOW_SECRETS=1 to override): %s" % raw_path
    root_real = os.path.realpath(root_abs)
    if not is_abs:
        if not _is_subpath(full, root_abs) or not _is_subpath(real_full, root_real):
            return None, "[error] Blocked read outside workspace root: %s" % raw_path
    elif enforce_root:
        if not _is_subpath(real_full, root_real):
            return None, "[error] Blocked read outside workspace root: %s" % raw_path
    return full, None


def _expand_glob_patterns(pattern):
    """Support pipe alternation (`*.py|*.md`), brace sets (`*.{ts,tsx}`), and bare keywords."""
    if not pattern or pattern == "*":
        return ["*"]
    parts = [p.strip() for p in str(pattern).split("|") if p.strip()]
    expanded = []
    for part in parts:
        m = re.search(r"\{([^{}]+)\}", part)
        if m:
            pre, post = part[: m.start()], part[m.end() :]
            for alt in m.group(1).split(","):
                expanded.append(pre + alt.strip() + post)
        else:
            expanded.append(part)
    out = []
    for p in expanded:
        if not any(ch in p for ch in "*?["):
            out.append("*" + p + "*")
        else:
            out.append(p)
    return out or ["*"]


def _compile_glob_regexes(patterns, ignore_case=False):
    flags = re.IGNORECASE if ignore_case else 0
    compiled = []
    for pat in patterns:
        if pat == "*":
            compiled.append(None)
            continue
        p_norm = str(pat).replace("\\", "/")
        cands = [p_norm]
        if p_norm.startswith("**/"):
            cands.append(p_norm[3:])
        for c in cands:
            try:
                compiled.append(re.compile(fnmatch.translate(c), flags))
            except re.error:
                pass
    return compiled


def _matches_any_glob(name, rel_root, out_path, patterns, ignore_case=False, _compiled=None):
    if _compiled is None:
        _compiled = _compile_glob_regexes(patterns, ignore_case=ignore_case)
    rel_norm = rel_root.replace("\\", "/")
    out_norm = out_path.replace("\\", "/")
    for rx in _compiled:
        if rx is None:
            return True
        if rx.match(name) or rx.match(rel_norm) or rx.match(out_norm):
            return True
    return False


def _is_file_glob_pattern(pat):
    """Detect common file-glob syntax (or invalid regex) in `files:<pat>` queries."""
    s = str(pat or "").strip()
    if not s:
        return False
    if s.startswith(("*", "?")) or "**/" in s or "*." in s:
        return True
    try:
        re.compile(s)
    except re.error:
        return True
    return False


DEFAULT_GREP_MAX_FILE_BYTES = 512 * 1024

_SEARCH_SKIP_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".mp4",
    ".webm",
    ".mov",
    ".mp3",
    ".wav",
    ".ogg",
    ".ttf",
    ".woff",
    ".woff2",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".pdf",
    ".sqlite",
    ".db",
    ".pyc",
    ".wasm",
    ".map",
    ".pak",
    ".bin",
    ".bcmap",
}

_SEARCH_SKIP_SUFFIXES = (".min.js", ".min.css")

_RG_BINARY_EXCLUDES = tuple(
    ["!*" + ext for ext in sorted(_SEARCH_SKIP_EXTS)]
    + ["!*" + sfx for sfx in _SEARCH_SKIP_SUFFIXES]
)

_RG_BIN_CACHE = {"resolved": False, "path": None}


def _is_search_skipped_file(name, user_globs=None):
    """Skip binary/media/font/archive/DB/minified/source-map files before stat/open unless explicitly requested."""
    low = str(name or "").lower()
    if not low:
        return False
    _, ext = os.path.splitext(low)
    is_skip = (ext in _SEARCH_SKIP_EXTS) or low.endswith(_SEARCH_SKIP_SUFFIXES)
    if not is_skip:
        return False
    if user_globs:
        for g in user_globs:
            gl = str(g or "").lower()
            if ext and ext in gl:
                return False
            for sfx in _SEARCH_SKIP_SUFFIXES:
                if sfx in gl:
                    return False
    return True


def _find_rg_bin():
    """Find `rg` on PATH or common Windows/POSIX IDE/package-manager locations (cached once per process)."""
    if subprocess is None or os.environ.get("CODEMODE_DISABLE_RG") == "1":
        return None
    if _RG_BIN_CACHE["resolved"]:
        return _RG_BIN_CACHE["path"]

    found = shutil.which("rg") if shutil is not None else None
    if not found:
        home = os.path.expanduser("~")
        cands = []
        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
            prog_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
            cands.extend(
                [
                    os.path.join(home, ".cargo", "bin", "rg.exe"),
                    os.path.join(home, "scoop", "shims", "rg.exe"),
                    os.path.join(local_app, "Microsoft", "WinGet", "Links", "rg.exe"),
                ]
            )
            rel_rg_tails = (
                os.path.join("resources", "app", "node_modules", "@vscode", "ripgrep", "bin", "rg.exe"),
                os.path.join("resources", "app", "node_modules.asar.unpacked", "@vscode", "ripgrep-universal", "bin", "win32-x64", "rg.exe"),
                os.path.join("resources", "app", "extensions", "copilot", "node_modules", "@github", "copilot", "sdk", "ripgrep", "bin", "win32-x64", "rg.exe"),
            )
            ide_roots = []
            for base in (os.path.join(local_app, "Programs"), prog_files):
                for ide in ("Antigravity IDE", "Antigravity", "Microsoft VS Code", "cursor", "Windsurf", "Kiro"):
                    ide_roots.append(os.path.join(base, ide))
            for ide_dir in ide_roots:
                if not os.path.isdir(ide_dir):
                    continue
                for tail in rel_rg_tails:
                    cands.append(os.path.join(ide_dir, tail))
                # VS Code newer installs place resources under a commit-hash subdirectory (1 level only)
                try:
                    checked = 0
                    with os.scandir(ide_dir) as it:
                        for ent in it:
                            if ent.is_dir(follow_symlinks=False) and 7 <= len(ent.name) <= 16:
                                if all(ch in "0123456789abcdefABCDEF" for ch in ent.name):
                                    for tail in rel_rg_tails:
                                        cands.append(os.path.join(ent.path, tail))
                                    checked += 1
                                    if checked >= 4:
                                        break
                except OSError:
                    pass
        else:
            cands.extend(
                [
                    os.path.join(home, ".cargo", "bin", "rg"),
                    "/opt/homebrew/bin/rg",
                    "/usr/local/bin/rg",
                    "/usr/bin/rg",
                    "/Applications/Antigravity.app/Contents/Resources/app/node_modules/@vscode/ripgrep/bin/rg",
                    "/Applications/Visual Studio Code.app/Contents/Resources/app/node_modules/@vscode/ripgrep/bin/rg",
                    "/Applications/Cursor.app/Contents/Resources/app/node_modules/@vscode/ripgrep/bin/rg",
                    "/usr/share/code/resources/app/node_modules/@vscode/ripgrep/bin/rg",
                ]
            )
        for cand in cands:
            try:
                if os.path.isfile(cand):
                    found = cand
                    break
            except OSError:
                continue

    _RG_BIN_CACHE["resolved"] = True
    _RG_BIN_CACHE["path"] = found
    return found


def _walk_candidate_files(root_abs, cwd_abs, respect_gitignore=True):
    """Single-walk candidate file collector respecting .gitignore and SKIP_DIRS (0 extra stat storms)."""
    out = []
    if os.path.isfile(root_abs):
        name = os.path.basename(root_abs)
        return [(name, name, _format_output_path(root_abs, cwd_abs), root_abs)]
    git_rels = _git_list_files(root_abs) if respect_gitignore else None
    if git_rels is not None:
        for rel_root in git_rels:
            name = rel_root.rsplit("/", 1)[-1]
            full = os.path.join(root_abs, rel_root.replace("/", os.sep))
            out_path = _format_output_path(full, cwd_abs)
            out.append((name, rel_root, out_path, full))
        return out
    for dirpath, dirnames, filenames in os.walk(root_abs):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel_root = os.path.relpath(full, root_abs).replace("\\", "/")
            out_path = _format_output_path(full, cwd_abs)
            out.append((name, rel_root, out_path, full))
    return out


def _has_git_repo(root_abs):
    cur = root_abs
    for _ in range(5):
        if os.path.exists(os.path.join(cur, ".git")):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return False


def _git_list_files(root_abs):
    """Return list of relative POSIX paths under `root_abs` respecting `.gitignore`, or None."""
    if subprocess is None or not os.path.isdir(root_abs) or not _has_git_repo(root_abs):
        return None
    git_bin = shutil.which("git")
    if not git_bin:
        return None
    try:
        proc = subprocess.run(
            [
                git_bin,
                "--no-optional-locks",
                "-c",
                "core.quotePath=false",
                "ls-files",
                "-co",
                "--exclude-standard",
                "-z",
            ],
            cwd=root_abs,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=4.0,
        )
        if proc.returncode != 0:
            return None
        raw_items = proc.stdout.split(b"\x00")
        rels = []
        for item in raw_items:
            if not item:
                continue
            rel = item.decode("utf-8", errors="replace").replace("\\", "/")
            # Still skip heavy vendor/cache dirs even if accidentally tracked
            parts = rel.split("/")
            if any(p in SKIP_DIRS for p in parts[:-1]):
                continue
            rels.append(rel)
        rels.sort()
        return rels
    except (OSError, subprocess.SubprocessError):
        return None


_CODE_PRIORITY_EXTS = {
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".luau", ".lua", ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".cc", ".c", ".h", ".hpp",
    ".rb", ".php", ".swift", ".scala", ".dart", ".vue", ".svelte", ".astro",
    ".html", ".css", ".scss", ".less", ".sql", ".prisma", ".graphql",
    ".json", ".yaml", ".yml", ".toml", ".md", ".sh", ".ps1", ".bat",
}


def _find_files_with_rg(patterns, root_abs, cwd_abs, limit, sort_by, respect_gitignore, ignore_case):
    """Fast `rg --files` backend for `find_files` (respects .gitignore, skips SKIP_DIRS & secrets)."""
    if sort_by == "mtime" or _should_skip_sensitive(root_abs):
        return None
    rg_bin = _find_rg_bin()
    if not rg_bin:
        return None
    cmd = [rg_bin, "-j", "4", "--files", "--hidden", "--color=never"]
    if not respect_gitignore:
        cmd.append("--no-ignore")
    glob_flag = "--iglob" if ignore_case else "-g"
    for pat in patterns:
        if pat and pat != "*":
            cmd.extend([glob_flag, pat])
            if pat.startswith("**/"):
                cmd.extend([glob_flag, pat[3:]])
    for sd in sorted(SKIP_DIRS):
        cmd.extend(["-g", "!" + sd + "/**"])
    if not _secrets_allowed():
        for sg in _RG_SECRET_EXCLUDES:
            cmd.extend(["--iglob", sg])
    cmd.append(root_abs)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    hits = SearchList()
    timed_out = [False]

    def _killer():
        timed_out[0] = True
        try:
            proc.kill()
        except OSError:
            pass

    import threading as _th
    timer = _th.Timer(10.0, _killer)
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for raw_ln in proc.stdout:
            line = raw_ln.rstrip("\r\n")
            if not line:
                continue
            abs_p = os.path.abspath(line)
            if _should_skip_sensitive(abs_p):
                continue
            if limit and len(hits) >= limit:
                hits.truncated = True
                sys.stderr.write(
                    "[code-mode] find_files truncated at limit=%d (pass limit=0 or higher for all)\n"
                    % limit
                )
                try:
                    proc.terminate()
                except OSError:
                    pass
                break
            hits.append(_format_output_path(abs_p, cwd_abs))
    finally:
        timer.cancel()
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
    if timed_out[0]:
        return None
    # If rg terminated early due to limit, returncode is non-zero; otherwise verify rc in (0, 1)
    if not hits.truncated and proc.returncode not in (0, 1):
        return None
    hits.sort()
    return hits


def find_files(pattern="*", root=".", limit=200, sort_by=None, respect_gitignore=True, display_root=None, ignore_case=False):
    """Find files matching glob pattern under root, returning compact workspace-relative paths.

    Automatically respects `.gitignore` inside Git repositories (pass `respect_gitignore=False`
    to include ignored files). Supports pipe alternation (`*.py|*.md`), brace expansion (`*.{ts,tsx}`),
    and `sort_by="mtime"` (newest-first).
    """
    patterns = _expand_glob_patterns(pattern)
    root_abs = os.path.abspath(root)
    cwd_abs = _pick_display_base(root_abs, display_root=display_root)
    if os.path.isdir(root_abs):
        rg_files = _find_files_with_rg(patterns, root_abs, cwd_abs, limit, sort_by, respect_gitignore, bool(ignore_case))
        if rg_files is not None:
            return rg_files
    compiled = _compile_glob_regexes(patterns, ignore_case=bool(ignore_case))
    collected = []
    truncated = False
    collect_cap = 0 if sort_by == "mtime" else limit

    git_rels = _git_list_files(root_abs) if respect_gitignore else None
    if git_rels is not None:
        for rel_root in git_rels:
            name = rel_root.rsplit("/", 1)[-1]
            full = os.path.join(root_abs, rel_root.replace("/", os.sep))
            out_path = _format_output_path(full, cwd_abs)
            if _matches_any_glob(name, rel_root, out_path, patterns, ignore_case=bool(ignore_case), _compiled=compiled):
                if _should_skip_sensitive(full):
                    continue
                if not os.path.isfile(full):
                    continue
                if collect_cap and len(collected) >= collect_cap:
                    sys.stderr.write(
                        "[code-mode] find_files truncated at limit=%d (pass limit=0 or higher for all)\n"
                        % limit
                    )
                    return SearchList([p for p, _ in collected], truncated=True)
                collected.append((out_path, full))
    else:
        for dirpath, dirnames, filenames in os.walk(root_abs):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                full = os.path.join(dirpath, name)
                rel_root = os.path.relpath(full, root_abs).replace("\\", "/")
                out_path = _format_output_path(full, cwd_abs)
                if _matches_any_glob(name, rel_root, out_path, patterns, ignore_case=bool(ignore_case), _compiled=compiled):
                    if _should_skip_sensitive(full):
                        continue
                    if collect_cap and len(collected) >= collect_cap:
                        sys.stderr.write(
                            "[code-mode] find_files truncated at limit=%d (pass limit=0 or higher for all)\n"
                            % limit
                        )
                        return SearchList([p for p, _ in collected], truncated=True)
                    collected.append((out_path, full))

    if sort_by == "mtime":
        def _mtime(item):
            try:
                return os.path.getmtime(item[1])
            except OSError:
                return 0.0

        collected.sort(key=_mtime, reverse=True)
        if limit and len(collected) > limit:
            truncated = True
            collected = collected[:limit]
            sys.stderr.write(
                "[code-mode] find_files truncated at limit=%d (pass limit=0 or higher for all)\n"
                % limit
            )

    return SearchList([p for p, _ in collected], truncated=truncated)


def fuzzy_files(query, root=".", limit=30, respect_gitignore=True, display_root=None):
    """Case-insensitive fuzzy path finder scored like Ctrl+P (respects `.gitignore` by default)."""
    q = (query or "").strip().lower()
    if not q:
        return find_files("*", root=root, limit=limit, respect_gitignore=respect_gitignore, display_root=display_root)
    tokens = [t for t in re.split(r"[\s/\\_-]+", q) if t]
    root_abs = os.path.abspath(root)
    cwd_abs = _pick_display_base(root_abs, display_root=display_root)
    scored = []

    def _score_candidate(name, full):
        if _should_skip_sensitive(full):
            return
        out_path = _format_output_path(full, cwd_abs)
        low_path = out_path.lower()
        low_name = name.lower()
        score = 0
        if q == low_name:
            score += 1000
        elif q in low_name:
            score += 500 - low_name.find(q) * 2
        elif q in low_path:
            score += 250 - low_path.find(q)
        if tokens and all(t in low_path for t in tokens):
            score += 180 + sum(40 for t in tokens if t in low_name)
        if score == 0:
            idx = 0
            consec = 0
            bonus = 0
            for ci, ch in enumerate(low_path):
                if idx < len(q) and ch == q[idx]:
                    idx += 1
                    consec += 1
                    if ci == 0 or low_path[ci - 1] in "/_- .":
                        bonus += 12
                    bonus += consec * 2
                else:
                    consec = 0
            if idx == len(q):
                score = 50 + bonus
        if score > 0:
            scored.append((-score, len(out_path), out_path, full))

    git_rels = _git_list_files(root_abs) if respect_gitignore else None
    if git_rels is not None:
        for rel_root in git_rels:
            name = rel_root.rsplit("/", 1)[-1]
            full = os.path.join(root_abs, rel_root.replace("/", os.sep))
            _score_candidate(name, full)
    else:
        for dirpath, dirnames, filenames in os.walk(root_abs):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                _score_candidate(name, os.path.join(dirpath, name))

    scored.sort()
    top = []
    truncated = False
    for _, _, out_path, full in scored:
        if not os.path.isfile(full):
            continue
        if limit and len(top) >= limit:
            truncated = True
            break
        top.append(out_path)
    return SearchList(top, truncated=truncated)


def _resolve_file_globs(glob_pattern, file_type):
    ft_globs = None
    if file_type:
        ft = str(file_type).strip().lower().lstrip(".")
        ft_globs = _FILE_TYPE_GLOBS.get(ft) or ["*." + ft]
    user_globs = _expand_glob_patterns(glob_pattern) if glob_pattern and glob_pattern != "*" else None
    return user_globs, ft_globs


def _grep_with_rg(
    pattern,
    root_abs,
    cwd_abs,
    globs,
    ignore_case,
    limit,
    output_mode,
    multiline,
    context,
    fixed_strings,
    respect_gitignore=True,
    max_file_bytes=DEFAULT_GREP_MAX_FILE_BYTES,
):
    if _should_skip_sensitive(root_abs):
        return SearchList()
    rg_bin = _find_rg_bin()
    if not rg_bin:
        return None
    max_kb = max(1, int(max_file_bytes or DEFAULT_GREP_MAX_FILE_BYTES) // 1024)
    cmd = [rg_bin, "-j", "4", "--no-heading", "--color=never", "--hidden", "--max-filesize", "%dK" % max_kb]
    if not respect_gitignore:
        cmd.append("--no-ignore")
    if ignore_case:
        cmd.append("-i")
    if fixed_strings:
        cmd.append("-F")
    if multiline:
        cmd.extend(["-U", "--multiline-dotall"])
    if output_mode == "files_with_matches":
        cmd.append("-l")
    elif output_mode == "count":
        cmd.append("-c")
    else:
        cmd.append("-n")
        if context and context > 0:
            cmd.extend(["-C", str(min(int(context), 10))])
    user_globs_low = [str(g or "").lower() for g in globs if g and g != "*"]
    for g in globs:
        if g and g != "*":
            cmd.extend(["-g", g])
    for sd in sorted(SKIP_DIRS):
        cmd.extend(["-g", "!" + sd + "/**"])
    for bg in _RG_BINARY_EXCLUDES:
        ext_part = bg[2:].lower()  # e.g. ".png" or ".min.js"
        if any(ext_part in ug for ug in user_globs_low):
            continue
        cmd.extend(["--iglob", bg])
    if not _secrets_allowed():
        for sg in _RG_SECRET_EXCLUDES:
            cmd.extend(["--iglob", sg])
    cmd.extend(["--", pattern, root_abs])
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None

    hits = SearchList()
    timed_out = [False]
    scan_cap = max(limit * 6, 240) if limit else 0

    def _killer():
        timed_out[0] = True
        try:
            proc.kill()
        except OSError:
            pass

    import threading as _th
    timer = _th.Timer(20.0, _killer)
    timer.daemon = True
    timer.start()
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            if output_mode == "files_with_matches":
                abs_p = os.path.abspath(line)
                if _should_skip_sensitive(abs_p):
                    continue
                item = _format_output_path(abs_p, cwd_abs)
            elif output_mode == "count":
                idx = line.rfind(":")
                if idx == -1:
                    continue
                fpath, cnt_s = line[:idx], line[idx + 1 :]
                try:
                    cnt = int(cnt_s)
                except ValueError:
                    continue
                abs_p = os.path.abspath(fpath)
                if _should_skip_sensitive(abs_p):
                    continue
                item = (_format_output_path(abs_p, cwd_abs), cnt)
            else:
                # Windows drive letter safe split: C:\foo\bar.py:12:text or C:\foo\bar.py-12-text
                m = re.match(r"^((?:[A-Za-z]:)?[^:\r\n]+?)([:\-])(\d+)\2(.*)$", line)
                if not m:
                    continue
                fpath, _sep, lno, body = m.groups()
                abs_p = os.path.abspath(fpath)
                if _should_skip_sensitive(abs_p):
                    continue
                item = (_format_output_path(abs_p, cwd_abs), int(lno), body.strip()[:220])
            if scan_cap and len(hits) >= scan_cap:
                hits.truncated = True
                try:
                    proc.terminate()
                except OSError:
                    pass
                break
            hits.append(item)
    finally:
        timer.cancel()
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
    if timed_out[0]:
        return None
    if not hits.truncated and proc.returncode not in (0, 1):
        return None
    # Deterministic code-first ordering (prod -> tests -> config -> docs) keeps full `-j 4` speed
    # while preventing docs/archive/*.md from crowding out real source code at limit=40.
    if output_mode == "files_with_matches":
        hits.sort(key=lambda p: _search_file_priority(p))
    elif output_mode == "count":
        hits.sort(key=lambda it: _search_file_priority(it[0]))
    else:
        hits.sort(key=lambda it: (_search_file_priority(it[0]), it[1]))
    if limit and len(hits) > limit:
        hits = SearchList(hits[:limit], truncated=True)
    if hits.truncated and limit:
        sys.stderr.write(
            "[code-mode] grep truncated at limit=%d (pass limit=0 or higher for all)\n" % limit
        )
    return hits


def grep(
    pattern,
    root=".",
    glob="*",
    ignore_case=True,
    limit=100,
    max_file_bytes=DEFAULT_GREP_MAX_FILE_BYTES,
    output_mode="content",
    file_type=None,
    multiline=False,
    context=0,
    fixed_strings=False,
    respect_gitignore=True,
    path=None,
    paths=None,
    display_root=None,
):
    """Search regex/text across files. Uses `rg` when available, else pure Python.

    Accepts `root=`, `path=`, or `paths=` (single path or list of paths/dirs).
    output_mode:
      - "content" (default)   -> SearchList of (path, line_no, text)
      - "files_with_matches"  -> SearchList of matching paths
      - "count"               -> SearchList of (path, count)
    """
    if path is not None and root == ".":
        root = path
    if paths is not None:
        clean_paths = (
            [paths.strip()] if isinstance(paths, str) and paths.strip()
            else ([str(p).strip() for p in paths if p and str(p).strip()] if isinstance(paths, (list, tuple)) else [])
        )
        if len(clean_paths) == 1:
            base_root = os.path.abspath(root)
            if display_root is None:
                display_root = _pick_display_base(base_root)
            sub_p = clean_paths[0]
            root = sub_p if os.path.isabs(sub_p) else os.path.join(base_root, sub_p)
        elif len(clean_paths) > 1:
            base_root = os.path.abspath(root)
            disp_base = _pick_display_base(base_root, display_root=display_root)
            merged = SearchList()
            seen_keys = set()
            for idx_p, sub_p in enumerate(clean_paths):
                target_p = sub_p if os.path.isabs(sub_p) else os.path.join(base_root, sub_p)
                rem = max(1, limit - len(merged)) if limit else 0
                part = grep(
                    pattern,
                    root=target_p,
                    glob=glob,
                    ignore_case=ignore_case,
                    limit=rem,
                    max_file_bytes=max_file_bytes,
                    output_mode=output_mode,
                    file_type=file_type,
                    multiline=multiline,
                    context=context,
                    fixed_strings=fixed_strings,
                    respect_gitignore=respect_gitignore,
                    display_root=disp_base,
                )
                for item in part:
                    key = item[0] if isinstance(item, tuple) and output_mode == "count" else item
                    if key not in seen_keys:
                        seen_keys.add(key)
                        merged.append(item)
                has_more_paths = idx_p + 1 < len(clean_paths)
                if getattr(part, "truncated", False) or (limit and len(merged) > limit):
                    merged.truncated = True
                    if limit and len(merged) > limit:
                        del merged[limit:]
                    break
                if limit and len(merged) >= limit:
                    if has_more_paths:
                        merged.truncated = True
                    break
            return merged

    user_globs, ft_globs = _resolve_file_globs(glob, file_type)
    rg_globs = (ft_globs or []) + (user_globs or [])
    root_abs = os.path.abspath(root)
    cwd_abs = _pick_display_base(root_abs, display_root=display_root)

    # Fast path via ripgrep when installed and searching a directory (only when at most one glob filter group)
    if os.path.isdir(root_abs) and not (output_mode == "content" and context) and not (user_globs and ft_globs):
        rg_res = _grep_with_rg(
            pattern,
            root_abs,
            cwd_abs,
            rg_globs or ["*"],
            ignore_case,
            limit,
            output_mode,
            multiline,
            context,
            fixed_strings,
            respect_gitignore=respect_gitignore,
            max_file_bytes=max_file_bytes,
        )
        if rg_res is not None:
            return rg_res

    pat_str = re.escape(pattern) if fixed_strings else pattern
    flags = re.IGNORECASE if ignore_case else 0
    if multiline:
        flags |= re.MULTILINE | re.DOTALL
    rx = re.compile(pat_str, flags)
    hits = SearchList()

    if os.path.isfile(root_abs):
        if _should_skip_sensitive(root_abs):
            return hits
        cand_tuples = [(os.path.basename(root_abs), os.path.basename(root_abs), _format_output_path(root_abs, cwd_abs), root_abs)]
    else:
        user_rx = _compile_glob_regexes(user_globs, ignore_case=False) if user_globs else None
        ft_rx = _compile_glob_regexes(ft_globs, ignore_case=False) if ft_globs else None
        cand_tuples = []
        for name, rel_root, out_path, full in _walk_candidate_files(root_abs, cwd_abs, respect_gitignore=respect_gitignore):
            if _is_search_skipped_file(name, user_globs=user_globs):
                continue
            if user_rx is not None and not _matches_any_glob(name, rel_root, out_path, user_globs, _compiled=user_rx):
                continue
            if ft_rx is not None and not _matches_any_glob(name, rel_root, out_path, ft_globs, _compiled=ft_rx):
                continue
            if _should_skip_sensitive(full):
                continue
            cand_tuples.append((name, rel_root, out_path, full))

    def _try_append(item, warn=False):
        if limit and len(hits) >= limit:
            hits.truncated = True
            if warn:
                sys.stderr.write(
                    "[code-mode] grep truncated at limit=%d (pass limit=0 or higher for all)\n"
                    % limit
                )
            return False
        hits.append(item)
        return True

    ctx = max(0, min(int(context or 0), 10))
    for _name, _rel_root, out_path, full in cand_tuples:
        try:
            st = os.stat(full)
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_file_bytes:
                continue
            with open(full, "rb") as fh:
                head = fh.read(4096)
                if b"\x00" in head:
                    continue
                raw = head + fh.read() if len(head) == 4096 else head
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            continue

        if multiline:
            matches = list(rx.finditer(text))
            if not matches:
                continue
            if output_mode == "files_with_matches":
                if not _try_append(out_path):
                    return hits
            elif output_mode == "count":
                if not _try_append((out_path, len(matches))):
                    return hits
            else:
                for m in matches:
                    lno = text.count("\n", 0, m.start()) + 1
                    snippet = m.group(0).replace("\r\n", "\n").splitlines()[0].strip()[:220]
                    if not _try_append((out_path, lno, snippet), warn=True):
                        return hits
            continue

        lines = text.splitlines()
        file_count = 0
        matched_indices = []
        for idx, line in enumerate(lines, 1):
            if rx.search(line):
                file_count += 1
                if output_mode == "files_with_matches":
                    if not _try_append(out_path):
                        return hits
                    break
                elif output_mode == "content":
                    matched_indices.append(idx)
                    if not ctx:
                        if not _try_append((out_path, idx, line.strip()[:220]), warn=True):
                            return hits

        if output_mode == "count" and file_count > 0:
            if not _try_append((out_path, file_count)):
                return hits
        elif output_mode == "content" and ctx and matched_indices:
            emitted = set()
            for idx in matched_indices:
                lo = max(1, idx - ctx)
                hi = min(len(lines), idx + ctx)
                for n in range(lo, hi + 1):
                    if n in emitted:
                        continue
                    emitted.add(n)
                    if not _try_append((out_path, n, lines[n - 1].strip()[:220]), warn=True):
                        return hits
    return hits


def grep_out(pattern, ignore_case=True, limit=100, source=None, context=0):
    """Search regex pattern in `_last_out` (or a given string). Returns list of (line_no, text)."""
    text = _STATE_REF.get("_last_out", "") if source is None else str(source)
    if not text:
        return []
    rx = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    lines = text.splitlines()
    ctx = max(0, min(int(context or 0), 10))
    hits = []
    if not ctx:
        for idx, line in enumerate(lines, 1):
            if rx.search(line):
                hits.append((idx, line[:300]))
                if limit and len(hits) >= limit:
                    break
        return hits
    emitted = set()
    for idx, line in enumerate(lines, 1):
        if rx.search(line):
            lo = max(1, idx - ctx)
            hi = min(len(lines), idx + ctx)
            for n in range(lo, hi + 1):
                if n in emitted:
                    continue
                emitted.add(n)
                hits.append((n, lines[n - 1][:300]))
                if limit and len(hits) >= limit:
                    return hits
    return hits


def read_json(path):
    """Read and parse a UTF-8 (or UTF-8 BOM) JSON file (blocks sensitive secret files by default)."""
    abs_p = os.path.abspath(str(path))
    if _should_skip_sensitive(abs_p):
        raise ValueError(
            "Blocked read of sensitive secret file (set CODEMODE_ALLOW_SECRETS=1 to override): %s" % path
        )
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def tree(root=".", max_depth=3, limit=200):
    """Return a compact directory tree string, skipping common noise dirs and sensitive secret files."""
    root_abs = os.path.abspath(root)
    if _should_skip_sensitive(root_abs):
        raise ValueError(
            "Blocked tree inside sensitive credential directory (set CODEMODE_ALLOW_SECRETS=1 to override): %s" % root
        )
    lines = [os.path.basename(root_abs) or root_abs]
    truncated = False

    def walk(cur, prefix, depth):
        nonlocal truncated
        if depth > max_depth or truncated:
            return
        try:
            entries = sorted(
                os.listdir(cur),
                key=lambda n: (not os.path.isdir(os.path.join(cur, n)), n.lower()),
            )
        except OSError:
            return
        entries = [e for e in entries if e not in SKIP_DIRS and not _should_skip_sensitive(os.path.join(cur, e))]
        for idx, name in enumerate(entries):
            if len(lines) >= limit:
                truncated = True
                return
            full = os.path.join(cur, name)
            is_dir = os.path.isdir(full)
            connector = "+-- " if idx == len(entries) - 1 else "|-- "
            lines.append(prefix + connector + name + ("/" if is_dir else ""))
            if is_dir and depth < max_depth:
                ext = "    " if idx == len(entries) - 1 else "|   "
                walk(full, prefix + ext, depth + 1)

    walk(root_abs, "", 1)
    if truncated:
        lines.append("... (limit=%d reached)" % limit)
    return "\n".join(lines)


def _approx_size(obj, depth=0):
    """Shallow-bounded memory estimate in bytes (fail-safe on hostile objects; aware of numpy/PIL buffers)."""
    try:
        base_sz = sys.getsizeof(obj)
    except Exception:
        base_sz = 64
    # Fast buffer-aware checks (avoid importing numpy/PIL; fail-safe on custom __getattr__/properties)
    try:
        nbytes = getattr(obj, "nbytes", None)
        if isinstance(nbytes, int) and not isinstance(nbytes, bool) and nbytes >= 0:
            return base_sz + nbytes
    except Exception:
        pass
    try:
        if hasattr(obj, "size") and hasattr(obj, "mode") and hasattr(obj, "getbands"):
            sz_pair = obj.size
            if isinstance(sz_pair, (tuple, list)) and len(sz_pair) == 2:
                w, h = sz_pair
                bands = len(obj.getbands())
                if isinstance(w, int) and isinstance(h, int) and w >= 0 and h >= 0 and bands > 0:
                    return base_sz + (w * h * bands)
    except Exception:
        pass
    if isinstance(obj, memoryview):
        try:
            return base_sz + len(obj)
        except Exception:
            return base_sz
    if isinstance(obj, (bytes, bytearray)):
        return base_sz
    size = base_sz
    if depth >= 2:
        return size
    if isinstance(obj, dict):
        try:
            items = list(obj.items())[:200]
        except Exception:
            return size
        for k, v in items:
            size += _approx_size(k, depth + 1) + _approx_size(v, depth + 1)
    elif isinstance(obj, (list, tuple, set)):
        try:
            total_len = len(obj)
            sample = list(obj)[:200]
        except Exception:
            return size
        if sample:
            avg = sum(_approx_size(x, depth + 1) for x in sample) / len(sample)
            size += int(avg * total_len)
    return size


def _fmt_bytes(n):
    if n < 1024:
        return "%d B" % n
    if n < 1024 * 1024:
        return "%.1f KB" % (n / 1024.0)
    return "%.2f MB" % (n / (1024.0 * 1024.0))


def _user_ram_entries():
    """Return list of (size_bytes, name, type_name) sorted descending by size."""
    entries = []
    for k, v in _STATE_REF.items():
        if k.startswith("__") or k.startswith("_cm_") or k in _BUILTIN_NAMES_REF:
            continue
        entries.append((_approx_size(v), k, type(v).__name__))
    entries.sort(key=lambda item: (-item[0], item[1]))
    return entries


def drop_vars(*names, keep=None):
    """Drop selected user variables from session RAM (or drop all except `keep=[...]`) and run gc.collect()."""
    keep_set = set()
    if keep is not None:
        if isinstance(keep, str):
            keep_set.add(keep)
        else:
            keep_set.update(str(k) for k in keep)

    targets = []
    if names:
        for n in names:
            if isinstance(n, (list, tuple, set)):
                targets.extend(str(x) for x in n)
            else:
                targets.append(str(n))
        to_drop = [
            k for k in targets
            if k in _STATE_REF and not k.startswith("__") and not k.startswith("_cm_") and k not in _BUILTIN_NAMES_REF and k not in keep_set
        ]
    else:
        to_drop = [
            k for k in list(_STATE_REF.keys())
            if not k.startswith("__") and not k.startswith("_cm_") and k not in _BUILTIN_NAMES_REF and k not in keep_set
        ]

    freed = 0
    dropped = []
    for k in to_drop:
        if k in _STATE_REF:
            val = _STATE_REF.pop(k)
            try:
                freed += _approx_size(val)
            except Exception:
                pass
            dropped.append(k)
    if dropped:
        try:
            gc.collect()
        except Exception:
            pass
    rem = _user_ram_entries()
    rem_total = sum(sz for sz, _, _ in rem)
    if not dropped:
        return "No matching user variables dropped (%d remaining, ~%s)." % (len(rem), _fmt_bytes(rem_total))
    return "Dropped %d var(s) (~%s freed): %s. Remaining: %d var(s) (~%s)." % (
        len(dropped),
        _fmt_bytes(freed),
        ", ".join(dropped[:10]) + ("..." if len(dropped) > 10 else ""),
        len(rem),
        _fmt_bytes(rem_total),
    )


def state():
    """Return a summary of user variables kept in RAM and estimated size."""
    entries = _user_ram_entries()
    if not entries:
        return "Session RAM: empty (0 user variables)."
    total = sum(sz for sz, _, _ in entries)
    lines = ["Session RAM: %d var(s), ~%s total" % (len(entries), _fmt_bytes(total))]
    for sz, name, tname in entries:
        lines.append("  - %s (%s): ~%s" % (name, tname, _fmt_bytes(sz)))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Strict Read-Only Git Runner
# ---------------------------------------------------------------------------

def _validate_readonly_git_args(tokens):
    if not tokens:
        raise ValueError("git() requires a read-only subcommand (e.g. 'status --short').")
    # Reject leading global flags like -c, --git-dir, -C
    first = tokens[0]
    if first.startswith("-"):
        raise ValueError("Disallowed leading git flag '%s'; start directly with a read-only subcommand." % first)
    sub = first.lower()
    if sub not in _READONLY_GIT_SUBCOMMANDS:
        raise ValueError(
            "Disallowed git subcommand '%s'. Only read-only subcommands are permitted: %s"
            % (sub, ", ".join(sorted(_READONLY_GIT_SUBCOMMANDS)))
        )

    rest = tokens[1:]
    _SECRET_DIFF_PREFIX_FLAGS = ("--no-prefix", "--mnemonic-prefix", "--src-prefix", "--dst-prefix")
    _SECRET_GREP_HIDE_FLAGS = ("-h", "--no-filename", "--heading", "--break", "--open-files-in-pager")
    for tok in rest:
        low = tok.lower()
        for bad in _DANGEROUS_GIT_GLOBAL_PREFIXES:
            if low == bad or low.startswith(bad + "="):
                raise ValueError("Disallowed git option '%s' in read-only git()." % tok)
        if not _secrets_allowed():
            if sub in ("diff", "show", "log"):
                for pf in _SECRET_DIFF_PREFIX_FLAGS:
                    if low == pf or low.startswith(pf + "="):
                        raise ValueError(
                            "Disallowed git diff prefix flag '%s' while secret redaction is active (set CODEMODE_ALLOW_SECRETS=1 to override)."
                            % tok
                        )
            elif sub == "grep":
                for gf in _SECRET_GREP_HIDE_FLAGS:
                    if low == gf or low.startswith(gf + "="):
                        raise ValueError(
                            "Disallowed git grep flag '%s' while secret redaction is active (set CODEMODE_ALLOW_SECRETS=1 to override)."
                            % tok
                        )
            elif sub == "cat-file":
                if low in ("-p", "blob", "--batch", "--batch-all-objects", "--textconv", "--filters") or low.startswith("--batch="):
                    raise ValueError(
                        "Blocked git cat-file blob dump '%s' while secret protection is active (set CODEMODE_ALLOW_SECRETS=1 to override)."
                        % tok
                    )
        if not _secrets_allowed() and not tok.startswith("-"):
            cand_parts = [tok]
            stripped_magic = re.sub(r"^:\([^)]*\)", "", tok).lstrip(":!^/")
            if stripped_magic:
                cand_parts.append(stripped_magic)
            if ":" in tok:
                # Handle git rev:path specs such as HEAD:.env, HEAD:./.env, or :0:secrets.json
                tail_p = tok.rsplit(":", 1)[-1]
                if tail_p:
                    cand_parts.append(tail_p)
                    cand_parts.append(re.sub(r"^:\([^)]*\)", "", tail_p).lstrip(":!^/"))
            for cp in cand_parts:
                if cp and _is_sensitive_path(cp):
                    raise ValueError(
                        "Blocked git access to sensitive secret file (set CODEMODE_ALLOW_SECRETS=1 to override): '%s'."
                        % tok
                    )

    if sub == "branch":
        expect_val = False
        for tok in rest:
            if expect_val:
                expect_val = False
                continue
            if tok == "--":
                break
            if tok.startswith("-"):
                base_flag = tok.split("=", 1)[0]
                if base_flag not in _BRANCH_READONLY_FLAGS:
                    raise ValueError("Disallowed mutating/unknown git branch flag '%s'." % tok)
                if "=" not in tok and base_flag in _BRANCH_VALUE_FLAGS:
                    expect_val = True
            else:
                # Positional args without --list would CREATE a branch!
                if not any(f in ("-l", "--list") for f in rest):
                    raise ValueError("git branch with positional arg requires --list (read-only).")

    elif sub == "tag":
        if not any(t in ("-l", "--list") or t.startswith("--list=") for t in rest) and rest:
            # Allow only pure listing/query flags
            expect_val = False
            for tok in rest:
                if expect_val:
                    expect_val = False
                    continue
                base_flag = tok.split("=", 1)[0]
                if not tok.startswith("-") or base_flag not in _TAG_READONLY_FLAGS:
                    raise ValueError("git tag only allows read-only listing flags (e.g. 'tag --list').")
                if "=" not in tok and base_flag in _TAG_VALUE_FLAGS:
                    expect_val = True

    elif sub == "remote":
        if rest:
            r0 = rest[0]
            if r0 not in ("-v", "--verbose", "show", "get-url"):
                raise ValueError("git remote only allows -v, show, or get-url (got '%s')." % r0)

    return [sub] + rest


def _strip_diff_path_prefix(raw_p):
    p = (raw_p or "").strip().strip('"').strip()
    if p == "/dev/null":
        return ""
    if len(p) >= 2 and p[0] in "abciow" and p[1] == "/":
        p = p[2:]
    return p


def _redact_git_diff_blocks(text, repo_top):
    """Redact unified and combined (`diff --cc`) diff sections touching sensitive secret files."""
    if not text or ("diff --git " not in text and "diff --cc " not in text and "diff --combined " not in text):
        return text
    diff_hdr_re = re.compile(r"^diff --(?:git|cc|combined) ")
    commit_hdr_re = re.compile(r"^commit [0-9a-f]{7,}\b")
    lines = text.splitlines()
    out = []
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if diff_hdr_re.match(ln):
            j = i + 1
            while j < n and not diff_hdr_re.match(lines[j]) and not commit_hdr_re.match(lines[j]):
                j += 1
            block = lines[i:j]
            paths_to_check = []
            if ln.startswith("diff --cc "):
                paths_to_check.append(_strip_diff_path_prefix(ln[10:]))
            elif ln.startswith("diff --combined "):
                paths_to_check.append(_strip_diff_path_prefix(ln[16:]))
            else:
                m = re.match(r'^diff --git ("[^"]+"|\S+)\s+("[^"]+"|\S+)$', ln)
                if m:
                    paths_to_check.append(_strip_diff_path_prefix(m.group(1)))
                    paths_to_check.append(_strip_diff_path_prefix(m.group(2)))
            for bl in block[1:12]:
                if bl.startswith("--- "):
                    paths_to_check.append(_strip_diff_path_prefix(bl[4:]))
                elif bl.startswith("+++ "):
                    paths_to_check.append(_strip_diff_path_prefix(bl[4:]))
                elif bl.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
                    paths_to_check.append(_strip_diff_path_prefix(bl.split(" ", 2)[2]))
            is_sec = False
            for p in paths_to_check:
                if not p:
                    continue
                if _is_sensitive_path(p) or (repo_top and _should_skip_sensitive(os.path.join(repo_top, p))):
                    is_sec = True
                    break
            if is_sec:
                out.append(ln)
                out.append("[redacted sensitive secret file diff; set CODEMODE_ALLOW_SECRETS=1 to inspect]")
            else:
                out.extend(block)
            i = j
        else:
            out.append(ln)
            i += 1
    return "\n".join(out)


def _filter_git_grep_output(text, repo_top):
    """Drop git grep output lines originating from sensitive secret files (all output modes & context lines)."""
    if not text:
        return text
    out = []
    for ln in text.splitlines():
        if ln == "--":
            out.append(ln)
            continue
        cands = [ln]
        if ":" in ln:
            parts = ln.split(":", 2)
            cands.append(parts[0])
            if len(parts) >= 2:
                cands.append(parts[1])
        m_ctx = re.match(r"^([^:\r\n]+?)-\d+-", ln)
        if m_ctx:
            cands.append(m_ctx.group(1))
        m_rev_ctx = re.match(r"^[^:\r\n]+:([^:\r\n]+?)-\d+-", ln)
        if m_rev_ctx:
            cands.append(m_rev_ctx.group(1))
        blocked = False
        for c in cands:
            c = c.strip()
            if not c:
                continue
            if _is_sensitive_path(c) or (repo_top and _should_skip_sensitive(os.path.join(repo_top, c))):
                blocked = True
                break
        if not blocked:
            out.append(ln)
    return "\n".join(out)


def _git_repo_toplevel(work_dir, timeout=5):
    try:
        p = _run_git_raw(["rev-parse", "--show-toplevel"], cwd=work_dir, timeout=timeout)
        if p.returncode == 0 and p.stdout.strip():
            return os.path.abspath(p.stdout.strip())
    except Exception:
        pass
    return os.path.abspath(work_dir)


def git(*args, cwd=None, timeout=15):
    """Run a strict read-only git query safely (hardened, no index lock, secret-file redacted)."""
    if subprocess is None:
        raise PermissionError("[sandbox] Subprocess execution (git) is disabled in --sandbox mode.")
    tokens = []
    if len(args) == 1 and isinstance(args[0], str):
        tokens = shlex.split(args[0], posix=(os.name != "nt"))
        # Strip surrounding quotes left by non-posix shlex on Windows
        if os.name == "nt":
            tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"') else t for t in tokens]
    else:
        for a in args:
            tokens.append(str(a))
    validated = _validate_readonly_git_args(tokens)
    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError("git executable not found on PATH.")
    work_dir = os.path.abspath(cwd) if cwd else os.getcwd()
    sub = validated[0].lower()
    if not _secrets_allowed() and sub == "show":
        # Block raw blob SHA dumps (e.g., `git show <blob_sha>`) that bypass filename checks
        for tok in validated[1:]:
            if tok == "--":
                break
            if tok.startswith("-") or ":" in tok:
                continue
            try:
                p_type = subprocess.run(
                    [git_bin] + _HARDENED_GIT_PREFIX + ["cat-file", "-t", tok],
                    cwd=work_dir,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                )
                if p_type.returncode == 0 and p_type.stdout.strip() == "blob":
                    raise ValueError(
                        "Blocked git show on raw blob object (set CODEMODE_ALLOW_SECRETS=1 to override): '%s'."
                        % tok
                    )
            except ValueError:
                raise
            except Exception:
                pass
    extra_safe_flags = ["--no-ext-diff", "--no-textconv"] if sub in ("diff", "show", "log") else []
    cmd = [git_bin] + _HARDENED_GIT_PREFIX + [validated[0]] + extra_safe_flags + validated[1:]
    proc = subprocess.run(
        cmd,
        cwd=work_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(1.0, min(float(timeout), 60.0)),
    )
    out = strip_ansi(proc.stdout)
    err = strip_ansi(proc.stderr)
    if proc.returncode != 0 and not out:
        raise RuntimeError("git %s failed (exit %d): %s" % (validated[0], proc.returncode, err.strip()))
    if not _secrets_allowed() and out:
        if sub in ("diff", "show", "log"):
            out = _redact_git_diff_blocks(out, _git_repo_toplevel(work_dir))
        elif sub == "grep":
            out = _filter_git_grep_output(out, _git_repo_toplevel(work_dir))
    return (out + ("\n" + err if err.strip() and proc.returncode != 0 else "")).rstrip()

_LOW_SIGNAL_DIFF_NAMES = frozenset({
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "cargo.lock",
    "poetry.lock",
    "uv.lock",
    "composer.lock",
    "gemfile.lock",
    "podfile.lock",
})
_LOW_SIGNAL_DIFF_EXTS = frozenset({".min.js", ".min.css", ".map", ".svg", ".snap"})


def _is_low_signal_diff_path(rel_path):
    p = rel_path.replace("\\", "/").strip()
    low = p.lower()
    base = os.path.basename(low)
    if base in _LOW_SIGNAL_DIFF_NAMES:
        return True
    if any(low.endswith(ext) for ext in _LOW_SIGNAL_DIFF_EXTS):
        return True
    if "_audit_snapshot/" in low or low.startswith("_audit_snapshot/"):
        return True
    return False


def _extract_diff_file_path(block):
    first = block.splitlines()[0] if block else ""
    m = re.match(r"^diff --git a/(.+?) b/(.+)$", first)
    if m:
        return m.group(2)
    for line in block.splitlines()[:6]:
        if line.startswith("+++ b/"):
            return line[6:].strip()
        if line.startswith("--- a/"):
            return line[6:].strip()
    return "unknown"


def _run_git_raw(args, cwd=None, timeout=15):
    if subprocess is None:
        raise PermissionError("[sandbox] Subprocess execution (git) is disabled in --sandbox mode.")
    work_dir = os.path.abspath(cwd) if cwd else os.getcwd()
    cmd = ["git"] + _HARDENED_GIT_PREFIX + list(args)
    return subprocess.run(
        cmd,
        cwd=work_dir,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(1.0, min(float(timeout), 60.0)),
    )


def _parse_numstat_z(raw):
    """Parse `git diff --numstat -z` output into list of (rel_path, adds, dels, is_binary)."""
    entries = []
    if not raw:
        return entries
    parts = raw.split("\0")
    i = 0
    n = len(parts)
    while i < n:
        rec = parts[i]
        i += 1
        if not rec:
            continue
        fields = rec.split("\t", 2)
        if len(fields) < 3:
            continue
        a_s, d_s, p = fields
        if p == "":
            # Rename record in -z format: "<a\td\t>\0<old>\0<new>\0"
            old_p = parts[i] if i < n else ""
            new_p = parts[i + 1] if i + 1 < n else old_p
            i += 2
            p = new_p or old_p
        is_bin = (a_s == "-" or d_s == "-")
        adds = 0 if is_bin else int(a_s or 0)
        dels = 0 if is_bin else int(d_s or 0)
        entries.append((p, adds, dels, is_bin))
    return entries


def _format_compact_numstat(code_entries, bulky_entries, max_bytes):
    """Format compact file stat map: per-line for <=25 files, directory-grouped for large diffs."""
    total_files = len(code_entries) + len(bulky_entries)
    total_adds = sum(x[1] for x in code_entries) + sum(x[1] for x in bulky_entries)
    total_dels = sum(x[2] for x in code_entries) + sum(x[2] for x in bulky_entries)
    lines = [
        "[git_diff_summary] %d file(s) (%d code, %d deprioritized) | +%d/-%d"
        % (total_files, len(code_entries), len(bulky_entries), total_adds, total_dels)
    ]

    if len(code_entries) <= 25:
        for rel, adds, dels, is_bin in code_entries:
            stat_s = "bin" if is_bin else ("+%d/-%d" % (adds, dels))
            lines.append("  %s (%s)" % (rel, stat_s))
    else:
        groups = {}
        order = []
        for rel, adds, dels, is_bin in code_entries:
            norm_p = rel.replace("\\", "/")
            dname, bname = os.path.split(norm_p)
            key = (dname + "/") if dname else "./"
            if key not in groups:
                groups[key] = []
                order.append(key)
            tag = "bin" if is_bin else ("+%d/-%d" % (adds, dels))
            groups[key].append("%s(%s)" % (bname, tag))
        top_ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:5]
        lines.append("Top dirs: " + ", ".join("%s (%d)" % (k, len(v)) for k, v in top_ranked))
        for key in order:
            items = groups[key]
            lines.append("  %s (%d): %s" % (key, len(items), ", ".join(items)))

    text = "\n".join(lines)
    if len(text.encode("utf-8", "replace")) > max_bytes:
        note = "\n... [file list capped; pass paths=[...] to narrow]"
        text = slice_utf8_bytes(text, max(200, max_bytes - len(note.encode("utf-8")))) + note
    return text


def git_diff_summary(rev="HEAD", paths=None, max_bytes=7800, context=2, staged=False, stat_only=False, cwd=None, timeout=15):
    """Return a fast, fair-quota git diff summary that never silently drops code files.

    Uses a single `--numstat -z` scan to list every modified file compactly (directory-grouped
    on large diffs), skips diffing bulky lockfiles/snapshots entirely, and fetches unified diff
    hunks only for code files that fit the remaining byte budget.
    """
    max_b = max(1200, min(int(max_bytes or 7800), 45000))
    ctx = max(0, min(int(context if context is not None else 2), 10))
    path_list = [paths] if isinstance(paths, str) else list(paths or [])
    for p in path_list:
        if str(p).startswith("-"):
            raise ValueError("Invalid path in git_diff_summary: %r" % (p,))
    if rev is not None and str(rev).startswith("-"):
        raise ValueError("Invalid rev in git_diff_summary: %r" % (rev,))

    base_args = ["diff", "--no-color", "--no-ext-diff"]
    if staged:
        base_args.append("--cached")
    elif rev:
        base_args.append(str(rev))

    numstat_args = base_args + ["--numstat", "-z"]
    if path_list:
        numstat_args += ["--"] + [str(p) for p in path_list]

    p_stat = _run_git_raw(numstat_args, cwd=cwd, timeout=timeout)
    if p_stat.returncode != 0 and rev == "HEAD" and not staged:
        # Unborn branch / no HEAD commit yet: fallback to working tree diff
        base_args = ["diff", "--no-color", "--no-ext-diff"]
        numstat_args = base_args + ["--numstat", "-z"] + (["--"] + [str(p) for p in path_list] if path_list else [])
        p_stat = _run_git_raw(numstat_args, cwd=cwd, timeout=timeout)

    if p_stat.returncode != 0 and not p_stat.stdout:
        raise RuntimeError("git diff failed: %s" % strip_ansi(p_stat.stderr).strip())

    entries = _parse_numstat_z(p_stat.stdout)
    if not entries:
        return "[git_diff_summary] No changes."

    code_entries = []
    bulky_entries = []
    secret_entries = []
    diff_base = _git_repo_toplevel(os.path.abspath(cwd) if cwd else os.getcwd())
    for item in entries:
        if _is_sensitive_path(item[0]) or _should_skip_sensitive(os.path.join(diff_base, item[0])):
            secret_entries.append(item)
        elif _is_low_signal_diff_path(item[0]):
            bulky_entries.append(item)
        else:
            code_entries.append(item)

    footer_lines = []
    if secret_entries:
        footer_lines.append(
            "[redacted %d sensitive secret file(s) from diff hunks; set CODEMODE_ALLOW_SECRETS=1 to inspect]"
            % len(secret_entries)
        )
        for rel, _adds, _dels, _is_bin in secret_entries[:12]:
            footer_lines.append("  - %s (secret file redacted)" % rel)
        if len(secret_entries) > 12:
            footer_lines.append("  ... (+%d more)" % (len(secret_entries) - 12))
    if bulky_entries:
        footer_lines.append("[deprioritized %d bulky/lockfile(s)]" % len(bulky_entries))
        for rel, adds, dels, is_bin in bulky_entries[:12]:
            tag = "bin" if is_bin else ("+%d/-%d" % (adds, dels))
            footer_lines.append("  - %s (%s; inspect via git('diff -- %s'))" % (rel, tag, rel))
        if len(bulky_entries) > 12:
            footer_lines.append("  ... (+%d more)" % (len(bulky_entries) - 12))
    footer = "\n".join(footer_lines)
    footer_b = (len(footer.encode("utf-8", "replace")) + 2) if footer else 0

    header_budget = max_b - footer_b - 32 if stat_only else max(800, int((max_b - footer_b) * 0.80))
    header = _format_compact_numstat(code_entries, bulky_entries, header_budget)
    used_b = len(header.encode("utf-8", "replace")) + footer_b + 32
    rem_b = max_b - used_b

    rendered_blocks = []
    hunk_note = ""
    if not stat_only and code_entries and rem_b >= 420:
        # Select only non-binary code files that can meaningfully fit in rem_b, avoiding megabyte git dumps
        non_bin_code = [e for e in code_entries if not e[3]]
        max_hunk_files = max(1, rem_b // 360)
        if len(non_bin_code) <= max_hunk_files:
            selected = [e[0] for e in non_bin_code]
        else:
            # Pick top changed code files (preserving deterministic tie-breaking)
            ranked = sorted(non_bin_code, key=lambda e: (-(e[1] + e[2]), e[0]))
            selected = [e[0] for e in ranked[:max_hunk_files]]
            hunk_note = "[showing hunks for top %d/%d code file(s) by churn; pass paths=[...] for others]" % (
                len(selected),
                len(non_bin_code),
            )
            rem_b = max(300, rem_b - len(hunk_note.encode("utf-8")) - 4)

        if selected:
            patch_args = base_args + ["-U%d" % ctx, "--"] + selected
            p_patch = _run_git_raw(patch_args, cwd=diff_base, timeout=timeout)
            raw_patch = strip_ansi(p_patch.stdout)

            blocks = []
            cur = []
            for line in raw_patch.splitlines():
                if line.startswith("diff --git ") and cur:
                    blocks.append("\n".join(cur))
                    cur = [line]
                else:
                    cur.append(line)
            if cur:
                blocks.append("\n".join(cur))

            code_items = [(i, _extract_diff_file_path(blk), blk) for i, blk in enumerate(blocks)]
            sized = [(i, len(blk.encode("utf-8", "replace"))) for i, (_, _, blk) in enumerate(code_items)]
            alloc = {}
            left = sorted(sized, key=lambda x: x[1])
            budget_left = rem_b
            while left:
                share = max(180, budget_left // len(left))
                progressed = False
                next_left = []
                for idx_c, sz in left:
                    if sz <= share:
                        alloc[idx_c] = sz
                        budget_left = max(0, budget_left - sz)
                        progressed = True
                    else:
                        next_left.append((idx_c, sz))
                if not progressed:
                    even = max(180, budget_left // len(next_left))
                    for idx_c, _ in next_left:
                        alloc[idx_c] = even
                    break
                left = next_left

            for i, (_, rel, blk) in enumerate(code_items):
                cap = alloc.get(i, 300)
                b_len = len(blk.encode("utf-8", "replace"))
                if b_len <= cap:
                    rendered_blocks.append(blk)
                else:
                    note = "\n... [file diff capped: inspect full hunks via git('diff -- %s')]" % rel
                    note_b = len(note.encode("utf-8", "replace"))
                    body_cap = max(120, cap - note_b)
                    cut = slice_utf8_bytes(blk, body_cap)
                    nl = cut.rfind("\n")
                    if nl > len(cut) // 2:
                        cut = cut[:nl]
                    rendered_blocks.append(cut + note)

    parts = [header]
    if hunk_note:
        parts.append(hunk_note)
    if rendered_blocks:
        parts.append("\n".join(rendered_blocks))
    if footer:
        parts.append(footer)
    out = "\n\n".join(parts)
    if len(out.encode("utf-8", "replace")) > max_b:
        out = slice_utf8_bytes(out, max_b)
    return out


# ---------------------------------------------------------------------------
# Concurrent Batch Search
# ---------------------------------------------------------------------------

def _run_single_search_query(spec, default_cwd):
    if not isinstance(spec, dict):
        return ("invalid", "Query spec must be a dict.")
    qtype = str(spec.get("type") or "regex").strip().lower()
    pattern = spec.get("pattern") if "pattern" in spec else spec.get("query", "")
    root = spec.get("path") or spec.get("root") or default_cwd
    if not os.path.isabs(root):
        root = os.path.join(default_cwd, root)
    default_lim = 200 if spec.get("output_mode") in ("files_with_matches", "count") else 40
    limit = int(spec.get("limit", default_lim))

    label = "%s:%s" % (qtype, str(pattern)[:60])
    try:
        if qtype == "regex" and spec.get("output_mode") == "files_with_matches" and _is_file_glob_pattern(pattern):
            qtype = "glob"
            spec = dict(spec)
            spec["ignore_case"] = True
            label = "glob:%s" % str(pattern)[:60]

        if qtype in ("text", "regex"):
            res = grep(
                str(pattern),
                root=root,
                paths=spec.get("paths"),
                glob=spec.get("glob", "*"),
                ignore_case=bool(spec.get("ignore_case", True)),
                limit=limit,
                max_file_bytes=int(spec.get("max_file_bytes") or DEFAULT_GREP_MAX_FILE_BYTES),
                output_mode=spec.get("output_mode", "content"),
                file_type=spec.get("file_type"),
                multiline=bool(spec.get("multiline", False)),
                context=int(spec.get("context", 0)),
                fixed_strings=(qtype == "text"),
                display_root=default_cwd,
            )
            mode = spec.get("output_mode", "content")
            if not res:
                return (label, "(no matches)")
            if mode == "files_with_matches":
                body = "# [%d files]\n%s" % (len(res), "\n".join(res))
            elif mode == "count":
                total_hits = sum(c for _, c in res)
                body = "# [%d files, %d matches]\n%s" % (len(res), total_hits, "\n".join("%s: %d" % (p, c) for p, c in res))
            else:
                body = "\n".join("%s:%d: %s" % (p, lno, txt) for p, lno, txt in res)
            if getattr(res, "truncated", False):
                body += "\n... (limit=%d reached)" % limit
            return (label, body)

        if qtype == "glob":
            q_paths = spec.get("paths")
            glob_ic = bool(spec.get("ignore_case", False))
            if isinstance(q_paths, (list, tuple)) and len(q_paths) > 1:
                res = SearchList()
                seen_g = set()
                for sp in q_paths:
                    rem = max(1, limit - len(res)) if limit else 0
                    part = find_files(str(pattern or "*"), root=sp, limit=rem, sort_by=spec.get("sort_by"), display_root=default_cwd, ignore_case=glob_ic)
                    for item in part:
                        if item not in seen_g:
                            seen_g.add(item)
                            res.append(item)
                    if getattr(part, "truncated", False) or (limit and len(res) >= limit):
                        if getattr(part, "truncated", False) or len(res) > limit:
                            res.truncated = True
                        if limit and len(res) > limit:
                            del res[limit:]
                        break
            else:
                res = find_files(str(pattern or "*"), root=root, limit=limit, sort_by=spec.get("sort_by"), display_root=default_cwd, ignore_case=glob_ic)
            if not res:
                return (label, "(no matches)")
            body = "# [%d files]\n%s" % (len(res), "\n".join(res))
            if getattr(res, "truncated", False):
                body += "\n... (limit=%d reached)" % limit
            return (label, body)

        if qtype == "fuzzy":
            q_paths = spec.get("paths")
            if isinstance(q_paths, (list, tuple)) and len(q_paths) > 1:
                merged_f = []
                seen_f = set()
                for sp in q_paths:
                    for item in fuzzy_files(str(pattern or ""), root=sp, limit=limit, display_root=default_cwd):
                        if item not in seen_f:
                            seen_f.add(item)
                            merged_f.append(item)
                            if limit and len(merged_f) >= limit:
                                break
                    if limit and len(merged_f) >= limit:
                        break
                res = merged_f
            else:
                res = fuzzy_files(str(pattern or ""), root=root, limit=limit, display_root=default_cwd)
            return (label, "\n".join(res) if res else "(no matches)")

        if qtype == "git":
            out = git(str(pattern or "status --short"), cwd=root)
            return (label, out or "(clean / no output)")

        return (label, "[error] Unknown query type '%s' (use text|regex|glob|fuzzy|git)." % qtype)
    except Exception as exc:
        return (label, "[error] %s" % exc)


def _format_grep_batch_result(label, res, mode, limit):
    if not res:
        return (label, "(no matches)")
    if mode == "files_with_matches":
        body = "# [%d files]\n%s" % (len(res), "\n".join(res))
    elif mode == "count":
        total_hits = sum(c for _, c in res)
        body = "# [%d files, %d matches]\n%s" % (len(res), total_hits, "\n".join("%s: %d" % (p, c) for p, c in res))
    else:
        body = "\n".join("%s:%d: %s" % (p, lno, txt) for p, lno, txt in res)
    if getattr(res, "truncated", False):
        body += "\n... (limit=%d reached)" % limit
    return (label, body)


def _search_file_priority(rel_path):
    """Rank production source code before tests, configs, and docs/markdown so docs never flood grep limit=40."""
    low = rel_path.replace("\\", "/").lower()
    ext = os.path.splitext(low)[1]
    if low.startswith(("docs/", "doc/", "archive/", ".agents/", "changelogs/")) or "/docs/" in low or "/archive/" in low:
        return (3, low)
    if ext in (".md", ".txt", ".rst", ".adoc", ".log"):
        return (3, low)
    if ext in (".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml", ".lock"):
        return (2, low)
    if low.startswith(("tests/", "test/", "__tests__/", "spec/")) or "/tests/" in low or ".test." in low or ".spec." in low:
        return (1, low)
    return (0, low)


def _run_python_single_walk_group(group_entries, root_abs, default_cwd, respect_gitignore):
    """Execute a group of glob/text/regex queries over `root_abs` with 1 directory walk & <=1 read per file."""
    out_map = {}
    candidates = _walk_candidate_files(root_abs, default_cwd, respect_gitignore=respect_gitignore)
    candidates.sort(key=lambda item: _search_file_priority(item[1]))

    # 1. Resolve all glob queries in-memory from the single walked file list
    grep_tasks = []
    for idx, spec in group_entries:
        qtype = str(spec.get("type") or "regex").strip().lower()
        pattern = spec.get("pattern") if "pattern" in spec else spec.get("query", "")
        default_lim = 200 if spec.get("output_mode") in ("files_with_matches", "count") or qtype == "glob" else 40
        limit = int(spec.get("limit", default_lim))
        if qtype == "regex" and spec.get("output_mode") == "files_with_matches" and _is_file_glob_pattern(pattern):
            qtype = "glob"
            spec = dict(spec)
            spec["ignore_case"] = True

        if qtype == "glob":
            label = "glob:%s" % str(pattern)[:60]
            pats = _expand_glob_patterns(str(pattern or "*"))
            ic = bool(spec.get("ignore_case", False))
            comp = _compile_glob_regexes(pats, ignore_case=ic)
            sort_by = spec.get("sort_by")
            collect_cap = 0 if sort_by == "mtime" else limit
            matched = []
            truncated = False
            for name, rel_root, out_path, full in candidates:
                if _matches_any_glob(name, rel_root, out_path, pats, ignore_case=ic, _compiled=comp):
                    if _should_skip_sensitive(full) or not os.path.isfile(full):
                        continue
                    if collect_cap and len(matched) >= collect_cap:
                        truncated = True
                        break
                    matched.append((out_path, full))
            if sort_by == "mtime":
                matched.sort(key=lambda it: os.path.getmtime(it[1]) if os.path.exists(it[1]) else 0.0, reverse=True)
                if limit and len(matched) > limit:
                    truncated = True
                    matched = matched[:limit]
            res_list = SearchList([p for p, _ in matched], truncated=truncated)
            if not res_list:
                out_map[idx] = (label, "(no matches)")
            else:
                body = "# [%d files]\n%s" % (len(res_list), "\n".join(res_list))
                if truncated:
                    body += "\n... (limit=%d reached)" % limit
                out_map[idx] = (label, body)
            continue

        label = "%s:%s" % (qtype, str(pattern)[:60])
        try:
            fixed = qtype == "text"
            ic = bool(spec.get("ignore_case", True))
            ml = bool(spec.get("multiline", False))
            flags = re.IGNORECASE if ic else 0
            if ml:
                flags |= re.MULTILINE | re.DOTALL
            rx = re.compile(re.escape(str(pattern)) if fixed else str(pattern), flags)
        except re.error as exc:
            out_map[idx] = (label, "[error] %s" % exc)
            continue
        user_globs, ft_globs = _resolve_file_globs(spec.get("glob", "*"), spec.get("file_type"))
        grep_tasks.append(
            {
                "idx": idx,
                "label": label,
                "rx": rx,
                "mode": spec.get("output_mode", "content"),
                "limit": limit,
                "multiline": ml,
                "max_bytes": int(spec.get("max_file_bytes") or DEFAULT_GREP_MAX_FILE_BYTES),
                "user_globs": user_globs,
                "user_rx": _compile_glob_regexes(user_globs, ignore_case=False) if user_globs else None,
                "ft_globs": ft_globs,
                "ft_rx": _compile_glob_regexes(ft_globs, ignore_case=False) if ft_globs else None,
                "hits": SearchList(),
                "done": False,
            }
        )

    # 2. Single-pass file read across all text/regex queries in this batch
    # Prioritize code/config extensions ahead of bulk data extensions (.inp/.out/.csv) so limit-capped
    # searches finish fast without dropping any file when limit is not yet reached.
    if grep_tasks:
        ordered_cands = sorted(
            candidates,
            key=lambda item: 0 if os.path.splitext(item[0].lower())[1] in _CODE_PRIORITY_EXTS else 1,
        )
        for name, rel_root, out_path, full in ordered_cands:
            active = []
            for t in grep_tasks:
                if t["done"]:
                    continue
                if _is_search_skipped_file(name, user_globs=t["user_globs"]):
                    continue
                if t["user_rx"] is not None and not _matches_any_glob(name, rel_root, out_path, t["user_globs"], _compiled=t["user_rx"]):
                    continue
                if t["ft_rx"] is not None and not _matches_any_glob(name, rel_root, out_path, t["ft_globs"], _compiled=t["ft_rx"]):
                    continue
                active.append(t)
            if not active:
                if all(t["done"] for t in grep_tasks):
                    break
                continue
            if _should_skip_sensitive(full):
                continue
            try:
                st = os.stat(full)
                if not stat.S_ISREG(st.st_mode):
                    continue
                max_needed = max(t["max_bytes"] for t in active)
                if st.st_size > max_needed:
                    continue
                with open(full, "rb") as fh:
                    head = fh.read(4096)
                    if b"\x00" in head:
                        continue
                    raw = head + fh.read() if len(head) == 4096 else head
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue

            lines = None
            for t in active:
                if st.st_size > t["max_bytes"]:
                    continue
                hits = t["hits"]
                lim = t["limit"]
                mode = t["mode"]
                rx = t["rx"]
                if t["multiline"]:
                    matches = list(rx.finditer(text))
                    if not matches:
                        continue
                    if mode == "files_with_matches":
                        if lim and len(hits) >= lim:
                            hits.truncated = True
                            t["done"] = True
                        else:
                            hits.append(out_path)
                    elif mode == "count":
                        if lim and len(hits) >= lim:
                            hits.truncated = True
                            t["done"] = True
                        else:
                            hits.append((out_path, len(matches)))
                    else:
                        for m in matches:
                            if lim and len(hits) >= lim:
                                hits.truncated = True
                                t["done"] = True
                                break
                            lno = text.count("\n", 0, m.start()) + 1
                            snippet = m.group(0).replace("\r\n", "\n").splitlines()[0].strip()[:220]
                            hits.append((out_path, lno, snippet))
                    continue

                if lines is None:
                    lines = text.splitlines()
                file_count = 0
                for lno, line in enumerate(lines, 1):
                    if rx.search(line):
                        file_count += 1
                        if mode == "files_with_matches":
                            if lim and len(hits) >= lim:
                                hits.truncated = True
                                t["done"] = True
                            else:
                                hits.append(out_path)
                            break
                        elif mode == "content":
                            if lim and len(hits) >= lim:
                                hits.truncated = True
                                t["done"] = True
                                break
                            hits.append((out_path, lno, line.strip()[:220]))
                if mode == "count" and file_count > 0:
                    if lim and len(hits) >= lim:
                        hits.truncated = True
                        t["done"] = True
                    else:
                        hits.append((out_path, file_count))

        for t in grep_tasks:
            out_map[t["idx"]] = _format_grep_batch_result(t["label"], t["hits"], t["mode"], t["limit"])

    return out_map


def batch_search(queries, cwd=None, concurrency=6, max_chars=8000):
    """Run up to 20 mixed search queries (text/regex/glob/fuzzy/git) concurrently in 1 call.

    Uses `rg` when available; in pure-Python fallback, batches compatible queries into a single
    directory walk and at most 1 read per text file.
    """
    if not isinstance(queries, (list, tuple)) or not queries:
        raise ValueError("batch_search() expects a non-empty list of query dicts.")
    items = list(queries)[:20]
    default_cwd = os.path.abspath(cwd) if cwd else os.getcwd()
    results = [None] * len(items)

    has_rg = _find_rg_bin() is not None
    single_walk_groups = {}  # (root_abs, respect_gitignore) -> [(idx, spec), ...]
    parallel_items = []

    for idx, raw_spec in enumerate(items):
        spec = parse_search_shorthand(raw_spec) if isinstance(raw_spec, str) else raw_spec
        if not isinstance(spec, dict):
            parallel_items.append((idx, spec))
            continue
        qtype = str(spec.get("type") or "regex").strip().lower()
        pat = spec.get("pattern") if "pattern" in spec else spec.get("query", "")
        root = spec.get("path") or spec.get("root") or default_cwd
        if not os.path.isabs(root):
            root = os.path.join(default_cwd, root)
        root_abs = os.path.abspath(root)
        respect_gi = bool(spec.get("respect_gitignore", True))
        is_files_glob = qtype == "regex" and spec.get("output_mode") == "files_with_matches" and _is_file_glob_pattern(pat)
        is_plain_glob = (not has_rg) and (qtype == "glob" or is_files_glob) and not spec.get("paths") and os.path.isdir(root_abs)
        is_py_grep = (
            (not has_rg)
            and qtype in ("text", "regex")
            and not is_files_glob
            and not spec.get("paths")
            and int(spec.get("context", 0)) == 0
            and os.path.isdir(root_abs)
        )
        if is_plain_glob or is_py_grep:
            single_walk_groups.setdefault((root_abs, respect_gi), []).append((idx, spec))
        else:
            parallel_items.append((idx, spec))

    # Execute single-walk groups (1 walk per root; <=1 read per file in pure-Python fallback)
    for (root_abs, respect_gi), grp in single_walk_groups.items():
        grp_out = _run_python_single_walk_group(grp, root_abs, default_cwd, respect_gi)
        for idx, val in grp_out.items():
            results[idx] = val

    if parallel_items:
        workers = max(1, min(int(concurrency or 6), len(parallel_items), 8))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_run_single_search_query, spec, default_cwd): idx for idx, spec in parallel_items}
            for fut in concurrent.futures.as_completed(futs):
                results[futs[fut]] = fut.result()

    _STATE_REF["_search_last"] = results
    per_budget = max(300, (int(max_chars) - 200) // max(1, len(results)))
    sections = []
    for i, (label, body) in enumerate(results, 1):
        if len(body) > per_budget:
            body = head_tail_fold(body, per_budget, label="capped")
        sections.append("=== [%d] %s ===\n%s" % (i, label, body))
    full = "\n\n".join(sections)
    if len(full) > max_chars:
        full = head_tail_fold(full, max_chars, label="batch_search capped")
    return full


# ---------------------------------------------------------------------------
# Multi-Language Outline & Targeted Slice Reader
# ---------------------------------------------------------------------------

def _find_brace_end(lines, start_idx):
    depth = 0
    seen_open = False
    for i in range(start_idx, len(lines)):
        line = lines[i]
        # Strip simple string/line-comment noise heuristically
        stripped = re.sub(r"//.*$", "", line)
        for ch in stripped:
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
                if seen_open and depth <= 0:
                    return i + 1
        if not seen_open and i > start_idx + 3:
            return start_idx + 1
    return len(lines) if seen_open else start_idx + 1


def _format_py_args(fn_args):
    parts = [a.arg for a in getattr(fn_args, "posonlyargs", [])] + [a.arg for a in fn_args.args]
    if fn_args.vararg:
        parts.append("*" + fn_args.vararg.arg)
    for a in fn_args.kwonlyargs:
        parts.append(a.arg)
    if fn_args.kwarg:
        parts.append("**" + fn_args.kwarg.arg)
    sig = ", ".join(parts)
    if len(sig) > 64:
        sig = sig[:61] + "..."
    return sig


def _outline_python(text):
    symbols = []
    try:
        tree_ast = ast.parse(text)
    except SyntaxError:
        return None
    try_star_cls = getattr(ast, "TryStar", None)
    match_cls = getattr(ast, "Match", None)
    ctrl_types = (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)
    if try_star_cls is not None:
        ctrl_types = ctrl_types + (try_star_cls,)

    def _walk_stmts(stmts, in_class=False):
        for node in stmts:
            if isinstance(node, ast.ClassDef):
                end = getattr(node, "end_lineno", node.lineno)
                indent = "  " if in_class else ""
                symbols.append((node.lineno, end, "%sclass %s" % (indent, node.name)))
                _walk_stmts(node.body, in_class=True)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                end = getattr(node, "end_lineno", node.lineno)
                indent = "  " if in_class else ""
                symbols.append((node.lineno, end, "%s%s %s(%s)" % (indent, prefix, node.name, _format_py_args(node.args))))
            elif not in_class and isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and (t.id.isupper() or t.id == "__all__"):
                        end = getattr(node, "end_lineno", node.lineno)
                        symbols.append((node.lineno, end, "const %s" % t.id))
            elif isinstance(node, ctrl_types):
                _walk_stmts(getattr(node, "body", ()), in_class=in_class)
                for handler in getattr(node, "handlers", ()):
                    _walk_stmts(getattr(handler, "body", ()), in_class=in_class)
                _walk_stmts(getattr(node, "orelse", ()), in_class=in_class)
                _walk_stmts(getattr(node, "finalbody", ()), in_class=in_class)
            elif match_cls is not None and isinstance(node, match_cls):
                for case in getattr(node, "cases", ()):
                    _walk_stmts(getattr(case, "body", ()), in_class=in_class)

    _walk_stmts(tree_ast.body, in_class=False)
    return symbols


def _js_find_assign_rhs(text, start_pos):
    """Find top-level '=' assignment after optional TS type annotation, returning stripped RHS or None (O(N))."""
    paren = 0
    bracket = 0
    brace = 0
    angle = 0
    quote = None
    i = start_pos
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            i += 1
            continue
        if ch == "=" and i + 1 < n and text[i + 1] == ">":
            i += 2
            continue
        if ch == "(":
            paren += 1
        elif ch == ")":
            if paren > 0:
                paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            if bracket > 0:
                bracket -= 1
        elif ch == "{":
            brace += 1
        elif ch == "}":
            if brace > 0:
                brace -= 1
        elif ch == "<":
            if i + 1 < n and text[i + 1] == "=":
                i += 2
                continue
            angle += 1
        elif ch == ">":
            if angle > 0:
                angle -= 1
        elif ch == "=" and paren == 0 and bracket == 0 and brace == 0 and angle == 0:
            nxt = text[i + 1] if i + 1 < n else ""
            prev = text[i - 1] if i > 0 else ""
            if nxt != "=" and prev not in ("!", "<", ">"):
                return text[i + 1 :].lstrip()
        elif ch == ";" and paren == 0 and bracket == 0 and brace == 0:
            return None
        i += 1
    return None


def _js_rhs_is_function(rhs):
    """Return True if a JS/TS variable initializer RHS is an arrow function or function expression (O(N))."""
    if not rhs:
        return False
    s = rhs.lstrip()
    if s.startswith("async") and len(s) > 5 and (s[5].isspace() or s[5] in ("<", "(")):
        s = s[5:].lstrip()
    if s.startswith("function") and (len(s) == 8 or not (s[8].isalnum() or s[8] in ("_", "$"))):
        return True
    if re.match(r"^[A-Za-z_$][\w$]*\s*=>", s):
        return True
    i = 0
    n = len(s)
    if i < n and s[i] == "<":
        depth = 0
        while i < n:
            if s[i] == "=" and i + 1 < n and s[i + 1] == ">":
                i += 2
                continue
            if s[i] == "<":
                depth += 1
            elif s[i] == ">":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        if depth != 0:
            return "=>" in s or "(" in s
        while i < n and s[i].isspace():
            i += 1
    if i < n and s[i] == "(":
        depth = 0
        quote = None
        while i < n:
            ch = s[i]
            if quote is not None:
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ('"', "'", "`"):
                quote = ch
                i += 1
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    i += 1
                    break
            i += 1
        if depth != 0:
            return True
        rest = s[i:].lstrip()
        if rest.startswith("=>"):
            return True
        if rest.startswith(":"):
            return "=>" in rest
    return False


_JS_OUTLINE_SKIP_NAMES = frozenset({
    "if", "for", "while", "switch", "catch", "else", "return", "throw", "new",
    "typeof", "delete", "void", "await", "yield", "do", "try", "case", "default",
    "super", "this", "function", "class", "const", "let", "var", "import", "export",
    "interface", "type", "enum", "namespace", "declare", "abstract", "extends",
    "implements", "from", "of", "in", "instanceof", "as",
})
_JS_TOP_DECL_START_RE = re.compile(
    r"^(?:export\s+|import\s+|declare\s+|abstract\s+|async\s+|"
    r"class\s+|interface\s+|type\s+|enum\s+|namespace\s+|"
    r"function\b|const\s+|let\s+|var\s+)"
)
_JS_CONT_END_RE = re.compile(r"(?:=>|&&|\|\||\?\?|[=,|&?:(\[<+\-*/])$")
_JS_CONT_START_RE = re.compile(r"^(?:[|&?:.)}\]]|&&|\|\||\?\?|as\b|extends\b)")
_JS_REGEX_PREV_CHARS = frozenset("=(,:!?&|[{;~+-*%^<>")


def _js_strip_line_code(line, in_block_comment, tpl_stack=None):
    """Strip comments, strings, multi-line template literals, and regex literals from one JS/TS line (O(N))."""
    if tpl_stack is None:
        tpl_stack = []
    out = []
    i = 0
    n = len(line)
    quote = None
    last_sig = ""
    while i < n:
        ch = line[i]
        if in_block_comment:
            end_c = line.find("*/", i)
            if end_c == -1:
                return "".join(out), True, tpl_stack
            in_block_comment = False
            i = end_c + 2
            continue
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        # Inside a template literal body (`...`): watch for \escape, ${, or closing `
        if tpl_stack and tpl_stack[-1] == -1:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$" and i + 1 < n and line[i + 1] == "{":
                tpl_stack[-1] = 0
                i += 2
                continue
            if ch == "`":
                tpl_stack.pop()
                last_sig = "`"
            i += 1
            continue
        # Inside a template `${...}` expression: track nested strings, templates, and braces without emitting to outer code
        if tpl_stack and tpl_stack[-1] >= 0:
            if ch == "/" and i + 1 < n:
                if line[i + 1] == "/":
                    break
                if line[i + 1] == "*":
                    in_block_comment = True
                    i += 2
                    continue
            if ch in ('"', "'"):
                quote = ch
                i += 1
                continue
            if ch == "`":
                tpl_stack.append(-1)
                i += 1
                continue
            if ch == "{":
                tpl_stack[-1] += 1
            elif ch == "}":
                if tpl_stack[-1] == 0:
                    tpl_stack[-1] = -1
                else:
                    tpl_stack[-1] -= 1
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = line[i + 1]
            if nxt == "/":
                break
            if nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if (not last_sig or last_sig in _JS_REGEX_PREV_CHARS) and nxt != " ":
                j = i + 1
                in_cc = False
                found_end = -1
                while j < n:
                    rc = line[j]
                    if rc == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if rc == "[":
                        in_cc = True
                    elif rc == "]":
                        in_cc = False
                    elif rc == "/" and not in_cc:
                        found_end = j
                        break
                    j += 1
                if found_end != -1:
                    i = found_end + 1
                    last_sig = ")"
                    continue
        if ch == "`":
            tpl_stack.append(-1)
            last_sig = "`"
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            last_sig = ch
            i += 1
            continue
        out.append(ch)
        if not ch.isspace():
            last_sig = ch
        i += 1
    return "".join(out), in_block_comment, tpl_stack


def _find_js_decl_end(lines, start_idx, decl_kind="block", max_header_lines=20):
    """Find 1-based end line for JS/TS declarations (handles JSDoc comments, generic `{}` defaults, and expression arrows).

    Returns (end_line_1based, has_brace_body).
    """
    n_lines = len(lines)
    start_line = lines[start_idx]
    start_indent = len(start_line) - len(start_line.lstrip(" \t"))
    in_block_comment = False
    tpl_stack = []
    brace = 0
    paren = 0
    bracket = 0
    angle = 0
    seen_open = False
    seen_assign = decl_kind not in ("type", "arrow", "var")
    seen_arrow = decl_kind != "arrow"
    arrow_expr_mode = False
    last_code_line = start_idx + 1
    prev_ended_cont = False
    limit_open = min(n_lines, start_idx + max_header_lines)

    for i in range(start_idx, n_lines):
        raw = lines[i]
        raw_strip = raw.strip()
        indent = len(raw) - len(raw.lstrip(" \t"))

        if i > start_idx and not tpl_stack:
            # Stop before a new top-level/sibling declaration when we haven't opened a body block
            if not seen_open and brace == 0 and paren == 0 and bracket == 0 and angle == 0:
                if not raw_strip:
                    if not prev_ended_cont:
                        return last_code_line, False
                elif raw_strip.startswith(("/*", "//")) and indent <= start_indent:
                    if not prev_ended_cont:
                        return last_code_line, False
                elif indent <= start_indent and _JS_TOP_DECL_START_RE.match(raw_strip):
                    return last_code_line, False
                elif (
                    decl_kind == "block"
                    and indent <= start_indent
                    and not prev_ended_cont
                    and not raw_strip.startswith(("{", "extends ", "implements ", "where ", ")", "]", ">"))
                ):
                    return last_code_line, False
                elif decl_kind in ("type", "var") and not prev_ended_cont and not _JS_CONT_START_RE.match(raw_strip):
                    return last_code_line, False
                elif arrow_expr_mode and not prev_ended_cont and not _JS_CONT_START_RE.match(raw_strip):
                    return last_code_line, False
            elif arrow_expr_mode and brace == 0 and paren == 0 and bracket == 0:
                if not raw_strip or (indent <= start_indent and _JS_TOP_DECL_START_RE.match(raw_strip)):
                    if not prev_ended_cont:
                        return last_code_line, False

        code, in_block_comment, tpl_stack = _js_strip_line_code(raw, in_block_comment, tpl_stack)
        cs = code.strip()
        if not cs:
            if not seen_open and i >= limit_open - 1 and paren == 0 and bracket == 0 and angle == 0 and not prev_ended_cont:
                return last_code_line, False
            continue

        last_code_line = i + 1
        k = 0
        nc = len(code)
        while k < nc:
            ch = code[k]
            nxt = code[k + 1] if k + 1 < nc else ""
            prev = code[k - 1] if k > 0 else ""

            if ch == "=" and nxt == ">":
                if not seen_arrow and seen_assign and paren == 0 and bracket == 0 and brace == 0 and angle == 0:
                    seen_arrow = True
                    rest_after = code[k + 2 :].lstrip()
                    if rest_after and not rest_after.startswith("{"):
                        arrow_expr_mode = True
                k += 2
                continue
            if ch in ("<", ">") and nxt == "=":
                k += 2
                continue
            if ch == "=" and not seen_assign and paren == 0 and bracket == 0 and brace == 0 and angle == 0:
                if nxt != "=" and prev not in ("!", "<", ">"):
                    seen_assign = True
                k += 1
                continue

            if ch == "(":
                paren += 1
            elif ch == ")":
                if paren > 0:
                    paren -= 1
            elif ch == "[":
                bracket += 1
            elif ch == "]":
                if bracket > 0:
                    bracket -= 1
            elif ch == "<":
                if not seen_open and not arrow_expr_mode:
                    angle += 1
            elif ch == ">":
                if angle > 0:
                    angle -= 1
            elif ch == "{":
                if seen_open:
                    brace += 1
                elif decl_kind == "block":
                    if paren == 0 and bracket == 0 and angle == 0:
                        brace += 1
                        seen_open = True
                elif decl_kind == "arrow":
                    if seen_arrow and not arrow_expr_mode and paren == 0 and bracket == 0 and angle == 0:
                        brace += 1
                        seen_open = True
                    elif arrow_expr_mode:
                        brace += 1
                else:
                    # type / var
                    if seen_assign and angle == 0:
                        brace += 1
                        if decl_kind == "type" and paren == 0 and bracket == 0:
                            seen_open = True
            elif ch == "}":
                if brace > 0:
                    brace -= 1
                    if seen_open and brace == 0 and decl_kind in ("block", "arrow"):
                        # If a return-type object literal `{ a: number } {` closed right before the real body `{`, keep going
                        rem = code[k + 1 :].lstrip()
                        if rem.startswith("{"):
                            seen_open = False
                        else:
                            return i + 1, True
                    elif seen_open and brace == 0 and decl_kind == "type":
                        rem = code[k + 1 :].strip()
                        if not rem or rem == ";":
                            return i + 1, True
                        # Continue if `& (` or `|` union/intersection follows on the same line
                        seen_open = False
            elif ch == ";" and not seen_open and brace == 0 and paren == 0 and bracket == 0 and angle == 0:
                if decl_kind != "arrow" or seen_arrow:
                    return i + 1, False
            k += 1

        if decl_kind == "arrow" and seen_arrow and not seen_open and not arrow_expr_mode:
            # Arrow had `=>` at end of line; inspect next non-empty line to see if it starts with `{`
            if not cs.endswith("=>"):
                arrow_expr_mode = True

        prev_ended_cont = bool(_JS_CONT_END_RE.search(cs))
        if not seen_open and not arrow_expr_mode and i >= limit_open - 1 and paren == 0 and bracket == 0 and angle == 0 and not prev_ended_cont:
            return last_code_line, False

    return (n_lines if seen_open else last_code_line), seen_open


def _outline_js_ts(lines):
    symbols = []
    rx_class = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
    rx_iface = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?interface\s+([A-Za-z_$][\w$]*)")
    rx_type = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?type\s+([A-Za-z_$][\w$]*)\s*(?:<|=)")
    rx_enum = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)")
    rx_ns = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?namespace\s+([A-Za-z_$][\w$]*)")
    rx_fn = re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(?:<|\()"
    )
    rx_var = re.compile(r"^\s*(export\s+)?(?:declare\s+)?(const|let|var)\s+([A-Za-z_$][\w$]*)\b")
    rx_cls_method = re.compile(
        r"^\s+(?:(?:public|private|protected|readonly|override|static|declare|abstract)\s+)*"
        r"(?:async\s+)?(?:(get|set)\s+)?\*?\s*(#?[A-Za-z_$][\w$]*)\s*(?:<|\()"
    )
    rx_cls_field = re.compile(
        r"^\s+(?:(?:public|private|protected|readonly|override|static)\s+)*(#?[A-Za-z_$][\w$]*)\s*(?:\??\s*:|=)"
    )
    rx_local_export_alias = re.compile(r"^\s*export\s*\{([^}]+)\}\s*;?\s*$")
    rx_route = re.compile(
        r"^\s*(?:app|router|fastify|server)\.(get|post|put|patch|delete|use|all)\s*\(\s*(['\"`][^'\"`]+['\"`])"
    )
    rx_test = re.compile(r"^\s*(describe|it|test)\s*\(\s*(['\"`][^'\"`]+['\"`])")

    in_block_comment = False
    n_lines = len(lines)
    cur_class_end = -1
    cur_class_body_start = -1
    cur_class_indent = -1
    cur_member_end = -1

    for i, line in enumerate(lines):
        lineno = i + 1
        if cur_class_end != -1 and lineno > cur_class_end:
            cur_class_end = -1
            cur_class_body_start = -1
            cur_class_indent = -1
            cur_member_end = -1

        s = line.strip()
        if in_block_comment:
            end_c = s.find("*/")
            if end_c == -1:
                continue
            in_block_comment = False
            s = s[end_c + 2 :].strip()
            if not s:
                continue
        if s.startswith("//") or not s:
            continue
        if s.startswith("/*"):
            end_c = s.find("*/", 2)
            if end_c == -1:
                in_block_comment = True
                continue
            s = s[end_c + 2 :].strip()
            if not s:
                continue

        # Inside a class body: emit direct methods, getters/setters, and arrow-function fields
        if cur_class_end != -1:
            if lineno <= cur_class_body_start or lineno <= cur_member_end:
                continue
            indent = len(line) - len(line.lstrip(" \t"))
            if indent <= cur_class_indent:
                continue
            mm = rx_cls_method.match(line)
            if mm:
                accessor = mm.group(1)
                mname = mm.group(2)
                if mname not in _JS_OUTLINE_SKIP_NAMES:
                    mend, has_body = _find_js_decl_end(lines, i, decl_kind="block")
                    cur_member_end = mend
                    if has_body:
                        lbl = "%s %s" % (accessor, mname) if accessor else "fn %s" % mname
                        symbols.append((lineno, mend, "  " + lbl))
                    continue
            mf = rx_cls_field.match(line)
            if mf:
                fname = mf.group(1)
                if fname not in _JS_OUTLINE_SKIP_NAMES:
                    chunk = [line]
                    for j in range(i + 1, min(n_lines, min(cur_class_end, i + 12))):
                        raw_j = lines[j]
                        ln_j = raw_j.strip()
                        if not ln_j:
                            break
                        if ln_j.startswith(("//", "/*", "*")):
                            continue
                        ind_j = len(raw_j) - len(raw_j.lstrip(" \t"))
                        if ind_j <= indent and not ln_j.startswith((")", "}", "]", ">", "=>", "=")):
                            break
                        chunk.append(ln_j)
                        if "=>" in ln_j or ln_j.endswith(";") or ln_j.endswith("{"):
                            if _js_find_assign_rhs(" ".join(chunk), mf.end(1)) is not None:
                                break
                    rhs = _js_find_assign_rhs(" ".join(chunk), mf.end(1))
                    if rhs is not None and _js_rhs_is_function(rhs):
                        mend, _ = _find_js_decl_end(lines, i, decl_kind="arrow")
                        symbols.append((lineno, mend, "  fn %s" % fname))
                        cur_member_end = mend
            continue

        matched_kind = None
        matched_name = None
        for rx, kind in (
            (rx_class, "class"),
            (rx_iface, "interface"),
            (rx_type, "type"),
            (rx_enum, "enum"),
            (rx_ns, "namespace"),
            (rx_fn, "fn"),
        ):
            m = rx.match(line)
            if m:
                matched_kind = kind
                matched_name = m.group(1)
                break

        if matched_kind is not None:
            dk = "type" if matched_kind == "type" else "block"
            end, has_body = _find_js_decl_end(lines, i, decl_kind=dk)
            # Skip overload declarations for top-level `function` when followed by implementation
            if matched_kind == "fn" and not has_body and not s.startswith("declare "):
                nxt_j = end
                in_bc = False
                is_overload = False
                while nxt_j < n_lines and nxt_j < end + 24:
                    ns = lines[nxt_j].strip()
                    if in_bc:
                        if "*/" in ns:
                            in_bc = False
                        nxt_j += 1
                        continue
                    if not ns or ns.startswith("//"):
                        nxt_j += 1
                        continue
                    if ns.startswith("/*"):
                        if "*/" not in ns[2:]:
                            in_bc = True
                        nxt_j += 1
                        continue
                    nxt_m = rx_fn.match(lines[nxt_j])
                    if nxt_m and nxt_m.group(1) == matched_name:
                        is_overload = True
                    break
                if is_overload:
                    continue
            symbols.append((lineno, end, "%s %s" % (matched_kind, matched_name)))
            if matched_kind == "class" and has_body:
                cur_class_end = end
                cur_class_indent = len(line) - len(line.lstrip(" \t"))
                cur_member_end = -1
                # Locate the line where the class body `{` opens (past multi-line `<...>` generics)
                ang = 0
                bc = False
                ts_cls = []
                body_ln = lineno
                for j in range(i, min(n_lines, end)):
                    cd, bc, ts_cls = _js_strip_line_code(lines[j], bc, ts_cls)
                    found_open = False
                    for k_ch, ch in enumerate(cd):
                        if ch == "=" and k_ch + 1 < len(cd) and cd[k_ch + 1] == ">":
                            continue
                        if ch == "<":
                            ang += 1
                        elif ch == ">" and ang > 0:
                            ang -= 1
                        elif ch == "{" and ang == 0:
                            body_ln = j + 1
                            found_open = True
                            break
                    if found_open:
                        break
                cur_class_body_start = body_ln
            continue

        mv = rx_var.match(line)
        if mv:
            is_export = bool(mv.group(1))
            kw = mv.group(2)
            vname = mv.group(3)
            indent = len(line) - len(line.lstrip(" \t"))
            if indent == 0 or is_export:
                chunk = [line]
                for j in range(i + 1, min(n_lines, i + 14)):
                    ln_j = lines[j].strip()
                    if not ln_j or ln_j.startswith(("//", "/*", "*")):
                        continue
                    chunk.append(ln_j)
                    if "=>" in ln_j or ln_j.endswith(";") or ln_j.endswith("{"):
                        if _js_find_assign_rhs(" ".join(chunk), mv.end()) is not None:
                            break
                joined = " ".join(chunk)
                rhs = _js_find_assign_rhs(joined, mv.end())
                is_fn = _js_rhs_is_function(rhs) if rhs is not None else False
                if is_fn:
                    end, _ = _find_js_decl_end(lines, i, decl_kind="arrow")
                    symbols.append((lineno, end, "fn %s" % vname))
                else:
                    end, _ = _find_js_decl_end(lines, i, decl_kind="var", max_header_lines=8)
                    symbols.append((lineno, end, "%s %s" % (kw, vname)))
                continue

        # Local `export { Hono as HonoBase }` alias (no `from`)
        ma = rx_local_export_alias.match(line)
        if ma and " from " not in line:
            for part in ma.group(1).split(","):
                p = part.strip()
                if " as " in p:
                    alias = p.split(" as ", 1)[1].strip()
                    if alias and re.match(r"^[A-Za-z_$][\w$]*$", alias):
                        symbols.append((lineno, lineno, "export %s" % alias))
            continue

        for rx, kind in ((rx_route, "route"), (rx_test, "test")):
            m = rx.match(line)
            if m:
                name = " ".join(g for g in m.groups() if g)
                end, _ = _find_js_decl_end(lines, i, decl_kind="block", max_header_lines=4)
                symbols.append((lineno, end, "%s %s" % (kind, name)))
                break
    return symbols


def _outline_c_like(lines):
    symbols = []
    rx_type = re.compile(
        r"^\s*(?:pub(?:\([^)]*\))?\s+|public\s+|private\s+|protected\s+|internal\s+|export\s+|static\s+|abstract\s+|final\s+)*"
        r"(struct|class|interface|trait|enum|impl|record|namespace|mod)\s+([A-Za-z_][\w:<>,\s]{0,60})"
    )
    rx_fn = re.compile(
        r"^\s*(?:pub(?:\([^)]*\))?\s+|public\s+|private\s+|protected\s+|internal\s+|static\s+|async\s+|unsafe\s+|extern\s+|virtual\s+|override\s+|inline\s+)*"
        r"(?:fn|func|fun|def|void|int|bool|string|auto|Task|Result|[A-Za-z_][\w<>?\[\]*&]+)\s+([A-Za-z_][\w~]*)\s*\([^;]*$"
    )
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith(("//", "/*", "*", "#", "if ", "for ", "while ", "switch ", "return ", "else")):
            continue
        m = rx_type.match(line)
        if m:
            end = _find_brace_end(lines, i)
            symbols.append((i + 1, end, "%s %s" % (m.group(1), m.group(2).strip().rstrip("{"))))
            continue
        m2 = rx_fn.match(line)
        if m2 and ("{" in line or (i + 1 < len(lines) and lines[i + 1].lstrip().startswith("{"))):
            end = _find_brace_end(lines, i)
            symbols.append((i + 1, end, "fn %s()" % m2.group(1)))
    return symbols


def _outline_lua(lines):
    symbols = []
    rx = re.compile(
        r"^\s*(?:local\s+)?function\s+([A-Za-z_][\w.:]*)\s*(\([^)]*\)?(?:\s*:\s*[^-\r\n]+)?)"
        r"|^\s*([A-Za-z_][\w.]*)\s*=\s*function\s*(\([^)]*\)?(?:\s*:\s*[^-\r\n]+)?)"
    )
    for i, line in enumerate(lines):
        m = rx.match(line)
        if m:
            name = m.group(1) or m.group(3)
            raw_sig = (m.group(2) if m.group(1) else m.group(4)) or "()"
            raw_sig = re.sub(r"\s+", " ", raw_sig.strip())
            if not raw_sig.startswith("("):
                raw_sig = "()"
            if len(raw_sig) > 72:
                raw_sig = raw_sig[:69] + "..."
            # Track end conservatively by indentation or `end`
            indent = len(line) - len(line.lstrip())
            end = i + 1
            for j in range(i + 1, len(lines)):
                if lines[j].strip() == "end" and (len(lines[j]) - len(lines[j].lstrip())) <= indent:
                    end = j + 1
                    break
            symbols.append((i + 1, end, "fn %s%s" % (name, raw_sig)))
    return symbols


def _outline_gdscript(lines):
    symbols = []
    rx = re.compile(r"^\s*(class_name|class|signal|enum|(?:static\s+)?func)\s+([A-Za-z_][\w]*)")
    for i, line in enumerate(lines):
        m = rx.match(line)
        if m:
            symbols.append((i + 1, i + 1, "%s %s" % (m.group(1), m.group(2))))
    return symbols


def _outline_markdown(lines):
    headings = []
    in_fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", line)
        if m:
            headings.append((i + 1, len(m.group(1)), m.group(1) + " " + m.group(2)[:80]))
    symbols = []
    for idx, (lno, _lvl, label) in enumerate(headings):
        end = headings[idx + 1][0] - 1 if idx + 1 < len(headings) else len(lines)
        symbols.append((lno, end, label))
    return symbols


def _outline_markup(lines):
    symbols = []
    rx_open = re.compile(r"^\s*<(template|script|style|section|main|header|footer|nav)\b", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = rx_open.match(line)
        if m:
            tag = m.group(1).lower()
            close_pat = "</" + tag
            end = i + 1
            for j in range(i, len(lines)):
                if close_pat in lines[j].lower():
                    end = j + 1
                    break
            symbols.append((i + 1, end, "<%s>" % tag))
    # Also surface JS/TS functions inside script tags
    symbols.extend(_outline_js_ts(lines))
    symbols.sort(key=lambda x: (x[0], -x[1]))
    return symbols


def _outline_css(lines):
    symbols = []
    rx = re.compile(r"^\s*(@media\b[^\{]+|@keyframes\b[^\{]+|[.#A-Za-z][\w\s,>~+:\-\[\]=\"'.#]*)\{")
    for i, line in enumerate(lines):
        m = rx.match(line)
        if m:
            end = _find_brace_end(lines, i)
            symbols.append((i + 1, end, m.group(1).strip()[:80]))
    return symbols


def _outline_shell_ps(lines):
    symbols = []
    rx = re.compile(r"^\s*(?:function\s+([A-Za-z_][\w\-:]*)|([A-Za-z_][\w\-]*)\s*\(\)\s*\{)", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = rx.match(line)
        if m:
            name = m.group(1) or m.group(2)
            end = _find_brace_end(lines, i)
            symbols.append((i + 1, end, "fn %s" % name))
    return symbols


def _outline_json_yaml_toml(lines, ext):
    symbols = []
    if ext in (".json", ".jsonc"):
        rx = re.compile(r'^  "([^"]+)"\s*:')
        for i, line in enumerate(lines):
            m = rx.match(line)
            if m:
                symbols.append((i + 1, i + 1, '"%s"' % m.group(1)))
    elif ext == ".toml":
        rx = re.compile(r"^\s*(\[{1,2}[^\]]+\]{1,2})")
        for i, line in enumerate(lines):
            m = rx.match(line)
            if m:
                symbols.append((i + 1, i + 1, m.group(1)))
    else:
        rx = re.compile(r"^([A-Za-z0-9_.\-]+)\s*:")
        for i, line in enumerate(lines):
            m = rx.match(line)
            if m:
                symbols.append((i + 1, i + 1, m.group(1)))
    return symbols


def _extract_file_outline(full_path):
    with open(full_path, "rb") as fh:
        raw = fh.read(2 * 1024 * 1024)
    if b"\x00" in raw[:4096]:
        return None, 0
    text = raw.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    ext = os.path.splitext(full_path)[1].lower()

    if ext in (".py", ".pyi", ".pyw"):
        syms = _outline_python(text)
        if syms is not None:
            return syms, len(lines)
    if ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        return _outline_js_ts(lines), len(lines)
    if ext in (".vue", ".svelte", ".html", ".htm"):
        return _outline_markup(lines), len(lines)
    if ext in (".css", ".scss", ".less"):
        return _outline_css(lines), len(lines)
    if ext in (".lua", ".luau"):
        return _outline_lua(lines), len(lines)
    if ext == ".gd":
        return _outline_gdscript(lines), len(lines)
    if ext in (".md", ".markdown"):
        return _outline_markdown(lines), len(lines)
    if ext in (".sh", ".bash", ".zsh", ".ps1", ".psm1"):
        return _outline_shell_ps(lines), len(lines)
    if ext in (".json", ".jsonc", ".yaml", ".yml", ".toml"):
        return _outline_json_yaml_toml(lines, ext), len(lines)
    return _outline_c_like(lines), len(lines)


def outline(paths, root=".", max_chars=7500, enforce_root=False):
    """Extract compact [startLine-endLine] symbol outlines for up to 40 files in 1 call (.git & symlink guarded)."""
    if isinstance(paths, str):
        paths = [paths]
    items = list(paths)[:40]
    root_abs = os.path.abspath(root)
    disp_base = _pick_display_base(root_abs)

    file_rows = []
    for p in items:
        full, err = _validate_safe_read_path(str(p), root_abs, enforce_root=enforce_root)
        if err or not full:
            file_rows.append((str(p).replace("\\", "/"), 0, ["  %s" % (err or "[error]")]))
            continue
        disp = _format_output_path(full, disp_base)
        if not os.path.isfile(full):
            file_rows.append((disp, 0, ["  [missing file]"]))
            continue
        try:
            syms, total_lines = _extract_file_outline(full)
        except OSError as exc:
            file_rows.append((disp, 0, ["  [error: %s]" % exc]))
            continue
        if syms is None:
            file_rows.append((disp, 0, ["  [binary file]"]))
            continue
        if not syms:
            file_rows.append((disp, total_lines, ["  (no top-level symbols detected)"]))
        else:
            formatted = [
                "  L%d-%d %s" % (s, e, name) if e > s else "  L%d %s" % (s, name)
                for s, e, name in syms
            ]
            file_rows.append((disp, total_lines, formatted))

    # Breadth-first water-filling across files so no single file starves the rest
    per_file_cap = max(250, (int(max_chars) - 200) // max(1, len(file_rows)))
    blocks = []
    for disp, total_lines, rows in file_rows:
        hdr = "%s (%d lines):" % (disp, total_lines)
        picked = [hdr]
        used = len(hdr) + 1
        omitted = 0
        for row in rows:
            if used + len(row) + 1 > per_file_cap and len(picked) > 3:
                omitted += 1
            else:
                picked.append(row)
                used += len(row) + 1
        if omitted:
            picked.append("  ... (+%d more symbols)" % omitted)
        blocks.append("\n".join(picked))
    out = "\n\n".join(blocks)
    if len(out) > max_chars:
        out = slice_utf8_bytes(out, max_chars) + "\n... [outline capped]"
    return out


def _waterfill_budgets(lengths, total_budget, min_share=300):
    """Allocate `total_budget` across items via water-filling: short items get exact length, remainder flows to long items."""
    n = len(lengths)
    if n == 0:
        return []
    alloc = [0] * n
    remaining_idx = list(range(n))
    remaining_budget = max(min_share * n, int(total_budget))
    while remaining_idx:
        fair = max(min_share, remaining_budget // len(remaining_idx))
        settled = [i for i in remaining_idx if lengths[i] <= fair]
        if not settled:
            per = max(min_share, remaining_budget // len(remaining_idx))
            for i in remaining_idx:
                alloc[i] = per
            break
        for i in settled:
            alloc[i] = lengths[i]
            remaining_budget = max(0, remaining_budget - lengths[i])
        remaining_idx = [i for i in remaining_idx if i not in settled]
    return alloc


def read_slices(specs, root=".", include_outline=False, max_chars=7500, enforce_root=False):
    """Read targeted [start, end] line slices (optionally with outlines) across files in 1 call (.git & symlink guarded).

    Uses water-filling budget allocation so short slices never starve long slices in multi-thousand-line files.
    Each spec can be:
      - dict: {"path": "a.py", "ranges": [(1, 30), (80, 110)], "outline": True}
      - tuple: ("a.py", 1, 30)
    """
    if not isinstance(specs, (list, tuple)) or not specs:
        raise ValueError("read_slices() expects a non-empty list of slice specs.")
    root_abs = os.path.abspath(root)
    disp_base = _pick_display_base(root_abs)
    items = list(specs)[:25]
    raw_entries = []  # list of (disp, ranges, block_text)

    for spec in items:
        if isinstance(spec, (list, tuple)) and len(spec) >= 3:
            p, ranges, want_out = str(spec[0]), [(int(spec[1]), int(spec[2]))], include_outline
        elif isinstance(spec, dict):
            p = str(spec.get("path") or "")
            ranges = spec.get("ranges") or []
            if not ranges and ("start" in spec or "start_line" in spec):
                s = int(spec.get("start") or spec.get("start_line") or 1)
                e = int(spec.get("end") or spec.get("end_line") or s + 40)
                ranges = [(s, e)]
            want_out = bool(spec.get("outline", include_outline))
        else:
            continue

        full, err = _validate_safe_read_path(p, root_abs, enforce_root=enforce_root)
        if err or not full:
            raw_entries.append((str(p).replace("\\", "/"), [], "=== %s ===\n%s" % (str(p).replace("\\", "/"), err or "[error]")))
            continue
        disp = _format_output_path(full, disp_base)
        if not os.path.isfile(full):
            raw_entries.append((disp, [], "=== %s ===\n[missing file]" % disp))
            continue
        try:
            with open(full, "rb") as fh:
                raw = fh.read(4 * 1024 * 1024)
            if b"\x00" in raw[:4096]:
                raw_entries.append((disp, [], "=== %s ===\n[binary file]" % disp))
                continue
            lines = raw.decode("utf-8-sig", errors="replace").splitlines()
        except OSError as exc:
            raw_entries.append((disp, [], "=== %s ===\n[error: %s]" % (disp, exc)))
            continue

        parts = ["=== %s (%d lines) ===" % (disp, len(lines))]
        if want_out:
            parts.append(outline([full], root=root_abs, max_chars=min(1200, max(300, int(max_chars) // 4))))
        valid_ranges = []
        for rng in ranges:
            s = max(1, int(rng[0]))
            e = min(len(lines), int(rng[1]))
            if s > len(lines) or e < s:
                parts.append("[range L%d-L%d out of bounds (total %d)]" % (s, e, len(lines)))
                continue
            valid_ranges.append((s, e))
            parts.append("--- L%d-L%d ---" % (s, e))
            for idx in range(s, e + 1):
                parts.append("%d: %s" % (idx, lines[idx - 1]))
        raw_entries.append((disp, valid_ranges, "\n".join(parts)))

    usable = max(350, int(max_chars) - 40 * len(raw_entries))
    lengths = [len(b.encode("utf-8", "replace")) for _, _, b in raw_entries]
    budgets = _waterfill_budgets(lengths, usable, min_share=300)

    blocks = []
    for (disp, valid_ranges, block), alloc in zip(raw_entries, budgets):
        if len(block.encode("utf-8", "replace")) > alloc:
            folded = head_tail_fold(block, max(280, alloc - 70), label="slice capped")
            if valid_ranges:
                lo_s = valid_ranges[0][0]
                hi_e = valid_ranges[-1][1]
                mid_s = lo_s + max(1, (hi_e - lo_s) // 3)
                mid_e = hi_e - max(1, (hi_e - lo_s) // 3)
                if mid_e >= mid_s:
                    folded += "\n[tip: pass max_chars=24000 or narrow slice e.g. %s:%d-%d]" % (disp, mid_s, mid_e)
            blocks.append(folded)
        else:
            blocks.append(block)

    out = "\n\n".join(blocks)
    if len(out.encode("utf-8", "replace")) > max_chars:
        out = slice_utf8_bytes(out, max_chars, suffix="\n... [read_slices capped]")
    return out


# ---------------------------------------------------------------------------
# Atomic Multi-File Edits (Workspace-Bounded, CRLF/BOM-Safe, Drift Recovery)
# ---------------------------------------------------------------------------

def _is_subpath(candidate, root_real):
    c_norm = os.path.normcase(os.path.abspath(candidate))
    r_norm = os.path.normcase(os.path.abspath(root_real))
    try:
        return os.path.commonpath([c_norm, r_norm]) == r_norm
    except ValueError:
        return False


def _resolve_safe_write_path(raw_path, cwd_abs, allow_outside_cwd):
    if not raw_path or not isinstance(raw_path, str):
        raise ValueError("Edit entry missing valid 'path'.")
    if "\x00" in raw_path:
        raise ValueError("Blocked NUL byte in edit path.")
    _, tail = os.path.splitdrive(raw_path)
    if os.name == "nt" and ":" in tail:
        raise ValueError("Blocked alternate data stream syntax in edit path: '%s'." % raw_path)
    cwd_real = os.path.realpath(cwd_abs)
    joined = raw_path if os.path.isabs(raw_path) else os.path.join(cwd_abs, raw_path)
    abs_path = os.path.abspath(joined)
    real_target = _resolve_real_path_safe(abs_path)

    ws_lock = (os.environ.get("CODEMODE_WORKSPACE_ROOT") or "").strip()
    if ws_lock:
        ws_real = os.path.realpath(os.path.abspath(ws_lock))
        if not _is_subpath(real_target, ws_real):
            raise ValueError(
                "Blocked write outside CODEMODE_WORKSPACE_ROOT ('%s' -> '%s')."
                % (raw_path, real_target)
            )

    if not allow_outside_cwd:
        if not _is_subpath(abs_path, cwd_abs) or not _is_subpath(real_target, cwd_real):
            raise ValueError(
                "Blocked write outside workspace cwd ('%s' -> '%s'). "
                "Pass allow_outside_cwd=True or set CODE_MODE_ALLOW_OUTSIDE_CWD=1 to override."
                % (raw_path, real_target)
            )

    # Always block writes inside .git internals unless explicitly opted out
    if not allow_outside_cwd and (_has_git_component(abs_path) or _has_git_component(real_target)):
        raise ValueError("Blocked write inside .git directory: '%s'." % raw_path)

    if _is_sensitive_path(abs_path) or _is_sensitive_path(real_target):
        raise ValueError(
            "Blocked write to sensitive secret file (set CODEMODE_ALLOW_SECRETS=1 to override): '%s'."
            % raw_path
        )

    return abs_path, real_target, _format_output_path(abs_path, cwd_abs)


def _find_all_occurrences(haystack, needle, start=0, end=None):
    if not needle:
        return []
    hits = []
    pos = start
    limit = len(haystack) if end is None else end
    while True:
        idx = haystack.find(needle, pos, limit)
        if idx == -1:
            break
        hits.append(idx)
        pos = idx + len(needle)
    return hits


def _line_starts(text):
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)
    return starts


def _offset_to_line(starts, offset):
    lo, hi = 0, len(starts) - 1
    while lo <= hi:
        mid = (lo + hi) >> 1
        if starts[mid] <= offset:
            lo = mid + 1
        else:
            hi = mid - 1
    return max(1, hi + 1)


def _closest_line_hint(text, target):
    t_first = (target.splitlines() or [""])[0].strip()
    if not t_first:
        return ""
    lines = text.splitlines()
    best_ratio = 0.0
    best_idx = -1
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        r = difflib.SequenceMatcher(None, t_first[:120], s[:120]).ratio()
        if r > best_ratio:
            best_ratio = r
            best_idx = i
    if best_idx != -1 and best_ratio >= 0.45:
        lo = max(0, best_idx - 1)
        hi = min(len(lines), best_idx + 2)
        snippet = " | ".join("L%d: %s" % (k + 1, lines[k][:90]) for k in range(lo, hi))
        return " Closest match near L%d (%s)" % (best_idx + 1, snippet)
    return ""


_EDIT_USAGE_HINT = (
    "Expected e.g. apply_edits([{'path': 'a.py', 'old': '...', 'new': '...'}]) "
    "or {'path': 'a.py', 'hunks': [{'target': '...', 'replacement': '...'}]}."
)
_PATH_ALIASES = ("path", "file", "file_path", "filePath", "filepath", "filename")
_HUNKS_ALIASES = ("hunks", "edits", "changes", "patches", "replacements")
_TARGET_ALIASES = ("target", "old", "old_str", "oldText", "old_text", "search", "find")
_REPLACE_ALIASES = ("replacement", "new", "new_str", "newText", "new_text", "replace", "content")


def _pick_alias(d, keys, kind_label, context_label):
    found_key = None
    found_val = None
    for k in keys:
        if k in d and d[k] is not None:
            if found_key is not None and d[k] != found_val:
                raise ValueError(
                    "Conflicting '%s' and '%s' in %s. %s" % (found_key, k, context_label, _EDIT_USAGE_HINT)
                )
            found_key = k
            found_val = d[k]
    return found_key, found_val


def _normalize_hunk_spec(h, hi, rel_path):
    ctx = "hunk #%d of %s" % (hi + 1, rel_path)
    if isinstance(h, (list, tuple)) and len(h) == 2:
        return {"target": h[0], "replacement": h[1]}
    if not isinstance(h, dict):
        raise ValueError("Hunk #%d in %s must be a dict or (old, new) tuple. %s" % (hi + 1, rel_path, _EDIT_USAGE_HINT))
    _, target = _pick_alias(h, _TARGET_ALIASES, "target", ctx)
    r_key, replacement = _pick_alias(h, _REPLACE_ALIASES, "replacement", ctx)
    if r_key is None:
        # Allow explicit empty replacement if key was present as "", otherwise require a replacement key
        for k in _REPLACE_ALIASES:
            if k in h and h[k] == "":
                r_key, replacement = k, ""
                break
    if r_key is None:
        raise ValueError("Hunk #%d in %s is missing replacement ('new' / 'replacement'). %s" % (hi + 1, rel_path, _EDIT_USAGE_HINT))
    return {
        "target": target,
        "replacement": replacement,
        "start_line": h.get("start_line", h.get("startLine", h.get("from_line"))),
        "end_line": h.get("end_line", h.get("endLine", h.get("to_line"))),
        "replace_all": h.get("replace_all", h.get("replaceAll", h.get("all", False))),
    }


def _normalize_edits_batch(edits):
    if isinstance(edits, str):
        try:
            edits = json.loads(edits)
        except ValueError:
            raise ValueError("apply_edits() received a string that is not valid JSON. " + _EDIT_USAGE_HINT)
    if isinstance(edits, dict):
        # Single file edit dict if it has a path alias, else {path: hunks_or_create} map
        if any(k in edits for k in _PATH_ALIASES):
            edits = [edits]
        elif edits:
            mapped = []
            for p_key, val in edits.items():
                if isinstance(val, str):
                    mapped.append({"path": p_key, "create": val})
                elif isinstance(val, dict):
                    item = dict(val)
                    item.setdefault("path", p_key)
                    mapped.append(item)
                elif isinstance(val, (list, tuple)):
                    mapped.append({"path": p_key, "hunks": list(val)})
                else:
                    raise ValueError("Invalid edit entry for '%s'. %s" % (p_key, _EDIT_USAGE_HINT))
            edits = mapped
    if not isinstance(edits, (list, tuple)) or not edits:
        raise ValueError("apply_edits() requires a non-empty list of edits. " + _EDIT_USAGE_HINT)
    out = []
    for item in edits:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            out.append({"path": item[0], "hunks": [{"target": item[1], "replacement": item[2]}]})
        else:
            out.append(item)
    return out


def _plan_single_file_edit(spec, cwd_abs, allow_outside_cwd, want_diff):
    if not isinstance(spec, dict):
        raise ValueError("Each edit entry must be a dict or (path, old, new) tuple. " + _EDIT_USAGE_HINT)
    _, raw_path = _pick_alias(spec, _PATH_ALIASES, "path", "file edit")
    abs_path, real_target, rel_path = _resolve_safe_write_path(
        raw_path, cwd_abs, allow_outside_cwd
    )

    _, hunks_val = _pick_alias(spec, _HUNKS_ALIASES, "hunks", rel_path)
    has_inline_target = any(k in spec and spec[k] is not None for k in _TARGET_ALIASES)

    # Create / overwrite mode (accept `create`, or `content` ONLY when not an inline search/replace hunk)
    create_val = spec.get("create")
    if create_val is None and not hunks_val and not has_inline_target and "content" in spec:
        create_val = spec.get("content")

    if create_val is not None:
        content = str(create_val)
        existed = os.path.exists(abs_path)
        if existed and not bool(spec.get("overwrite", False)):
            raise ValueError("File already exists (pass overwrite=True to replace): %s" % rel_path)
        old_text = ""
        has_bom = False
        eol = "\n"
        orig_mode = None
        orig_bytes = None
        if existed:
            with open(abs_path, "rb") as _fh:
                raw = _fh.read()
            orig_bytes = raw
            has_bom = raw.startswith(b"\xef\xbb\xbf")
            old_text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
            eol = "\r\n" if raw.count(b"\r\n") > 0 and raw.count(b"\r\n") >= raw.count(b"\n") // 2 else "\n"
            try:
                orig_mode = os.stat(abs_path).st_mode
            except OSError:
                pass
        norm_new = content.replace("\r\n", "\n")
        diff_txt = ""
        if want_diff:
            diff_lines = list(
                difflib.unified_diff(
                    old_text.splitlines(),
                    norm_new.splitlines(),
                    fromfile="a/" + rel_path,
                    tofile="b/" + rel_path,
                    n=2,
                    lineterm="",
                )
            )
            diff_txt = "\n".join(diff_lines[:60])
        return {
            "abs_path": abs_path,
            "real_target": real_target,
            "rel_path": rel_path,
            "existed": existed,
            "orig_bytes": orig_bytes,
            "created": not existed,
            "has_bom": has_bom,
            "eol": eol,
            "orig_mode": orig_mode,
            "new_norm": norm_new,
            "hunk_count": 1,
            "shifts": [],
            "diff": diff_txt,
        }

    hunks = hunks_val
    if hunks is None and has_inline_target:
        # Flat single-hunk shorthand directly on the file dict: {'path': 'a.py', 'old': '...', 'new': '...'}
        hunks = [spec]
    elif isinstance(hunks, dict):
        hunks = [hunks]
    if not isinstance(hunks, (list, tuple)) or not hunks:
        raise ValueError(
            "Edit for '%s' requires 'hunks' (or inline 'old'/'new' or 'create'). %s"
            % (rel_path, _EDIT_USAGE_HINT)
        )
    if not os.path.isfile(abs_path):
        raise ValueError("Target file does not exist: %s" % rel_path)

    with open(abs_path, "rb") as _fh:
        raw = _fh.read()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise ValueError("Refusing to edit UTF-16 file: %s" % rel_path)
    if b"\x00" in raw[:8192]:
        raise ValueError("Refusing to edit binary file: %s" % rel_path)

    has_bom = raw.startswith(b"\xef\xbb\xbf")
    text_raw = raw[3:].decode("utf-8") if has_bom else raw.decode("utf-8")
    crlf_count = text_raw.count("\r\n")
    lf_count = text_raw.count("\n") - crlf_count
    eol = "\r\n" if crlf_count > lf_count else "\n"
    norm = text_raw.replace("\r\n", "\n")
    starts = _line_starts(norm)
    total_lines = len(starts)

    try:
        orig_mode = os.stat(abs_path).st_mode
    except OSError:
        orig_mode = None

    spans = []
    shifts = []

    for hi, raw_h in enumerate(hunks):
        h = _normalize_hunk_spec(raw_h, hi, rel_path)
        target = h.get("target")
        replacement = h.get("replacement", "")
        if not isinstance(target, str) or not target:
            raise ValueError("Hunk #%d in %s has empty/missing 'target'/'old'. %s" % (hi + 1, rel_path, _EDIT_USAGE_HINT))
        if not isinstance(replacement, str):
            raise ValueError("Hunk #%d in %s has non-string 'replacement'/'new'. %s" % (hi + 1, rel_path, _EDIT_USAGE_HINT))

        t_norm = target.replace("\r\n", "\n")
        r_norm = replacement.replace("\r\n", "\n")
        start_line = h.get("start_line")
        end_line = h.get("end_line")
        replace_all = bool(h.get("replace_all", False))

        win_start, win_end = 0, len(norm)
        bounded = start_line is not None or end_line is not None
        if bounded:
            s_l = int(start_line) if start_line is not None else 1
            e_l = int(end_line) if end_line is not None else total_lines
            if s_l < 1 or e_l < s_l:
                raise ValueError("Invalid line range L%d-L%d in %s." % (s_l, e_l, rel_path))
            win_start = starts[s_l - 1] if s_l <= total_lines else len(norm)
            win_end = starts[e_l] if e_l < total_lines else len(norm)

        occ = _find_all_occurrences(norm, t_norm, win_start, win_end)

        # Drift auto-recovery: if bounded lookup missed, check unique match within <=50 lines drift
        if not occ and bounded and not replace_all:
            global_occ = _find_all_occurrences(norm, t_norm)
            if len(global_occ) == 1:
                actual_line = _offset_to_line(starts, global_occ[0])
                ref_line = int(start_line) if start_line is not None else int(end_line)
                if abs(actual_line - ref_line) <= 50:
                    occ = global_occ
                    shifts.append("hunk#%d drifted L%d->L%d" % (hi + 1, ref_line, actual_line))

        # Indent & trailing-whitespace tolerant fallback (strictly requires a globally/window-unique match)
        custom_span = None
        if not occ and not replace_all and len(t_norm.strip()) >= 6:
            had_nl = t_norm.endswith("\n")
            t_lines = t_norm[:-1].split("\n") if had_nl else t_norm.split("\n")
            f_lines = norm.split("\n")
            n_t = len(t_lines)
            if 1 <= n_t <= len(f_lines):
                lo_idx = max(0, (int(start_line) - 51) if bounded and start_line is not None else 0)
                hi_idx = min(
                    len(f_lines) - n_t,
                    (int(end_line) + 50 - n_t) if bounded and end_line is not None else (len(f_lines) - n_t),
                )
                cand_hits = []
                for idx_l in range(lo_idx, hi_idx + 1):
                    delta = None
                    ok_match = True
                    for k in range(n_t):
                        fl = f_lines[idx_l + k].rstrip(" \t")
                        tl = t_lines[k].rstrip(" \t")
                        if not fl and not tl:
                            continue
                        if (not fl) != (not tl) or fl.lstrip(" \t") != tl.lstrip(" \t"):
                            ok_match = False
                            break
                        f_ws = len(fl[: len(fl) - len(fl.lstrip(" \t"))].expandtabs(4))
                        t_ws = len(tl[: len(tl) - len(tl.lstrip(" \t"))].expandtabs(4))
                        if delta is None:
                            delta = f_ws - t_ws
                        elif (f_ws - t_ws) != delta:
                            ok_match = False
                            break
                    if ok_match and delta is not None:
                        cand_hits.append((idx_l, delta))
                if len(cand_hits) == 1:
                    match_idx, delta = cand_hits[0]
                    # Compute exact character span [c_start, c_end) in `norm`
                    c_start = starts[match_idx]
                    end_line_idx = match_idx + n_t - 1
                    if had_nl and end_line_idx + 1 < len(starts):
                        c_end = starts[end_line_idx + 1]
                    else:
                        c_end = starts[end_line_idx] + len(f_lines[end_line_idx])
                    # Re-indent replacement lines by `delta` spaces while preserving tabs if file uses tabs
                    first_fl = next(
                        (f_lines[match_idx + k] for k in range(n_t) if f_lines[match_idx + k].strip()),
                        "",
                    )
                    use_tabs = first_fl.startswith("\t")
                    rep_had_nl = r_norm.endswith("\n")
                    r_lines = r_norm[:-1].split("\n") if rep_had_nl else r_norm.split("\n")
                    adj_lines = []
                    for rl in r_lines:
                        if not rl.strip():
                            adj_lines.append("")
                            continue
                        cur_ws = len(rl[: len(rl) - len(rl.lstrip(" \t"))].expandtabs(4))
                        new_ws = max(0, cur_ws + delta)
                        prefix = ("\t" * (new_ws // 4) + " " * (new_ws % 4)) if use_tabs else (" " * new_ws)
                        adj_lines.append(prefix + rl.lstrip(" \t"))
                    adj_rep = "\n".join(adj_lines) + ("\n" if (had_nl and rep_had_nl) or (rep_had_nl and not had_nl and c_end <= len(norm)) else "")
                    if not had_nl and rep_had_nl:
                        adj_rep = "\n".join(adj_lines) + "\n"
                    elif had_nl and not rep_had_nl:
                        adj_rep = "\n".join(adj_lines)
                    else:
                        adj_rep = "\n".join(adj_lines) + ("\n" if rep_had_nl else "")
                    custom_span = (c_start, c_end, adj_rep, hi + 1)
                    shifts.append("hunk#%d auto-indented@L%d" % (hi + 1, match_idx + 1))

        if not occ and custom_span is None:
            hint = _closest_line_hint(norm, t_norm)
            raise ValueError("Hunk #%d target not found in %s.%s" % (hi + 1, rel_path, hint))

        if custom_span is not None:
            spans.append(custom_span)
        else:
            if len(occ) > 1 and not replace_all:
                norm_lines = norm.splitlines()
                previews = []
                for o in occ[:4]:
                    ln = _offset_to_line(starts, o)
                    ctx_lo = max(1, ln - 1)
                    ctx_hi = min(len(norm_lines), ln + 1)
                    snippet = " / ".join("L%d: %s" % (k, norm_lines[k - 1].strip()[:70]) for k in range(ctx_lo, ctx_hi + 1))
                    previews.append("L%d [%s]" % (ln, snippet))
                more = " (+%d more)" % (len(occ) - 4) if len(occ) > 4 else ""
                raise ValueError(
                    "Hunk #%d target matched %d times in %s: %s%s. Pass start_line/end_line, add 1-2 surrounding lines, or set replace_all=True."
                    % (hi + 1, len(occ), rel_path, "; ".join(previews), more)
                )
            for o in occ:
                spans.append((o, o + len(t_norm), r_norm, hi + 1))

    # Reject overlapping spans
    spans.sort(key=lambda x: (x[0], x[1]))
    for i in range(1, len(spans)):
        if spans[i][0] < spans[i - 1][1]:
            raise ValueError(
                "Overlapping hunks (#%d and #%d) in %s." % (spans[i - 1][3], spans[i][3], rel_path)
            )

    # Build edited content from right to left
    chunks = []
    cursor = 0
    for s, e, rep, _ in spans:
        chunks.append(norm[cursor:s])
        chunks.append(rep)
        cursor = e
    chunks.append(norm[cursor:])
    new_norm = "".join(chunks)

    diff_txt = ""
    if want_diff:
        diff_lines = list(
            difflib.unified_diff(
                norm.splitlines(),
                new_norm.splitlines(),
                fromfile="a/" + rel_path,
                tofile="b/" + rel_path,
                n=2,
                lineterm="",
            )
        )
        diff_txt = "\n".join(diff_lines[:60])

    return {
        "abs_path": abs_path,
        "real_target": real_target,
        "rel_path": rel_path,
        "existed": True,
        "orig_bytes": raw,
        "created": False,
        "has_bom": has_bom,
        "eol": eol,
        "orig_mode": orig_mode,
        "new_norm": new_norm,
        "hunk_count": len(spans),
        "shifts": shifts,
        "diff": diff_txt,
    }


def _commit_planned_write(plan):
    target_path = plan["real_target"] if os.path.islink(plan["abs_path"]) else plan["abs_path"]
    parent = os.path.dirname(target_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    out_text = plan["new_norm"].replace("\n", plan["eol"])
    out_bytes = (b"\xef\xbb\xbf" if plan["has_bom"] else b"") + out_text.encode("utf-8")

    # Preserve in-workspace symlink target by writing atomically in target's directory
    fd, tmp_path = _mkstemp_local(".cm_edit_", parent or ".")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(out_bytes)
        if plan["orig_mode"] is not None:
            try:
                os.chmod(tmp_path, plan["orig_mode"])
            except OSError:
                pass
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _get_undo_stack():
    stack = _STATE_REF.get("_cm_undo_stack")
    if stack is None:
        stack = _UNDO_STACK
        _STATE_REF["_cm_undo_stack"] = stack
    return stack


def _extract_raw_hunks_for_merge(spec, rel_path):
    """Extract normalized hunks list from a non-create edit spec for duplicate-path auto-merging."""
    _, hunks_val = _pick_alias(spec, _HUNKS_ALIASES, "hunks", rel_path)
    has_inline_target = any(k in spec and spec[k] is not None for k in _TARGET_ALIASES)
    create_val = spec.get("create")
    if create_val is None and not hunks_val and not has_inline_target and "content" in spec:
        create_val = spec.get("content")
    if create_val is not None:
        return None  # indicates create/overwrite spec
    if hunks_val is not None:
        if not isinstance(hunks_val, (list, tuple)) or not hunks_val:
            raise ValueError("%s: 'hunks' must be a non-empty list." % rel_path)
        return list(hunks_val)
    if has_inline_target:
        return [spec]
    raise ValueError("%s: edit entry requires 'hunks' or 'old'/'new'. %s" % (rel_path, _EDIT_USAGE_HINT))


def _merge_duplicate_path_edits(edits, cwd_abs, allow_out):
    """Auto-merge multiple hunk entries targeting the same file in order (rejects mixing create with hunks)."""
    merged = []  # list of (orig_idx, spec_dict)
    by_key = {}  # normcase(real_target) -> index in merged
    errors = []
    for idx, spec in enumerate(edits):
        if not isinstance(spec, dict):
            errors.append((idx, "Each edit entry must be a dict or (path, old, new) tuple. " + _EDIT_USAGE_HINT))
            continue
        try:
            _, raw_path = _pick_alias(spec, _PATH_ALIASES, "path", "file edit")
            _, real_target, rel_path = _resolve_safe_write_path(raw_path, cwd_abs, allow_out)
        except Exception as exc:
            errors.append((idx, str(exc)))
            continue
        key = os.path.normcase(real_target)
        if key not in by_key:
            by_key[key] = len(merged)
            merged.append((idx, spec, rel_path))
        else:
            prev_pos = by_key[key]
            prev_idx, prev_spec, prev_rel = merged[prev_pos]
            try:
                prev_hunks = _extract_raw_hunks_for_merge(prev_spec, prev_rel)
                cur_hunks = _extract_raw_hunks_for_merge(spec, rel_path)
                if prev_hunks is None or cur_hunks is None:
                    raise ValueError("Cannot combine 'create' with another edit on the same file: %s" % rel_path)
                merged[prev_pos] = (prev_idx, {"path": raw_path, "hunks": prev_hunks + cur_hunks}, prev_rel)
            except Exception as exc:
                errors.append((idx, str(exc)))
    return [(i, sp) for i, sp, _ in merged], errors


def apply_edits(
    edits,
    cwd=None,
    dry_run=False,
    best_effort=False,
    diff=True,
    verify=None,
    verify_timeout=45,
    allow_outside_cwd=False,
):
    """Atomic multi-hunk & multi-file edit helper with forgiving schema aliases (`old`/`new`,
    `target`/`replacement`, flat or `hunks`), duplicate-path auto-merge, workspace boundary,
    CRLF/BOM preservation, drift + indent auto-recovery, compact diff, and optional inline verify command.
    """
    edits = _normalize_edits_batch(edits)
    cwd_abs = os.path.abspath(cwd) if cwd else os.getcwd()
    allow_out = bool(allow_outside_cwd) or (os.environ.get("CODE_MODE_ALLOW_OUTSIDE_CWD") == "1")

    merged_edits, errors = _merge_duplicate_path_edits(edits, cwd_abs, allow_out)
    if len(merged_edits) > 50:
        raise ValueError("apply_edits() supports at most 50 files per call (got %d)." % len(merged_edits))

    plans = []
    seen_targets = set()

    for idx, spec in merged_edits:
        try:
            plan = _plan_single_file_edit(spec, cwd_abs, allow_out, want_diff=bool(diff))
            key = os.path.normcase(plan["real_target"])
            if key in seen_targets:
                raise ValueError("Duplicate target file in same apply_edits batch: %s" % plan["rel_path"])
            seen_targets.add(key)
            plans.append(plan)
        except Exception as exc:
            errors.append((idx, str(exc)))

    if errors and not best_effort:
        lines = ["[apply_edits ABORTED — 0 files modified]"]
        for idx, msg in errors:
            lines.append("  - edit[%d]: %s" % (idx, msg))
        if plans:
            lines.append("  Tip: %d other file(s) validated cleanly — pass best_effort=True to apply them and retry only the failed hunk(s)." % len(plans))
        res = EditResult("\n".join(lines), ok=False, applied=[], failed=[m for _, m in errors], dry_run=dry_run)
        _STATE_REF["_edits_last"] = {"ok": False, "applied": [], "failed": res.failed, "dry_run": dry_run}
        return res

    applied = []
    commit_errors = list(errors)
    undo_records = []
    undo_bytes = 0
    if not dry_run:
        for plan in plans:
            try:
                _commit_planned_write(plan)
                applied.append(plan)
                ob = plan.get("orig_bytes")
                undo_bytes += len(ob) if ob else 0
                undo_records.append(
                    {
                        "abs_path": plan["abs_path"],
                        "real_target": plan["real_target"],
                        "rel_path": plan["rel_path"],
                        "cwd_abs": cwd_abs,
                        "existed": bool(plan.get("existed", True)),
                        "orig_bytes": ob,
                        "orig_mode": plan.get("orig_mode"),
                    }
                )
            except Exception as exc:
                commit_errors.append((-1, "%s: %s" % (plan["rel_path"], exc)))
        if undo_records and undo_bytes <= _MAX_UNDO_BATCH_BYTES:
            _get_undo_stack().append(undo_records)
    else:
        applied = list(plans)

    tag = "DRY-RUN" if dry_run else ("PARTIAL" if commit_errors else "OK")
    out_lines = ["[apply_edits %s] %d file(s), %d hunk(s)" % (tag, len(applied), sum(p["hunk_count"] for p in applied))]
    for p in applied:
        extra = (" (%s)" % "; ".join(p["shifts"])) if p["shifts"] else ""
        verb = "create" if p["created"] else "edit"
        out_lines.append("  - %s %s (%d hunk%s)%s" % (verb, p["rel_path"], p["hunk_count"], "" if p["hunk_count"] == 1 else "s", extra))
    if commit_errors:
        out_lines.append("[failed]")
        for _, msg in commit_errors:
            out_lines.append("  - %s" % msg)
    if diff and applied:
        diff_parts = [p["diff"] for p in applied if p["diff"]]
        if diff_parts:
            combined_diff = "\n".join(diff_parts)
            if len(combined_diff) > 3500:
                combined_diff = head_tail_fold(combined_diff, 3500, label="diff folded")
            out_lines.append(combined_diff)

    verify_ok = None
    if verify and not dry_run and applied:
        v_cmd = verify["command"] if isinstance(verify, dict) else str(verify)
        v_cwd = (verify.get("cwd") if isinstance(verify, dict) else None) or cwd_abs
        v_to = (verify.get("timeout", verify.get("timeoutSec")) if isinstance(verify, dict) else None) or verify_timeout
        if not allow_out and not _is_subpath(os.path.realpath(os.path.abspath(v_cwd)), os.path.realpath(cwd_abs)):
            verify_ok = False
            out_lines.append("[verify BLOCKED] verify cwd escapes workspace cwd.")
        else:
            v_res = run_checks(
                [{"name": "verify", "cmd": v_cmd, "cwd": v_cwd, "timeout": v_to}],
                cwd=v_cwd,
                concurrency=1,
                timeout=v_to,
                compact=True,
            )
            verify_ok = v_res.ok
            out_lines.append(str(v_res))

    all_ok = (not commit_errors) and (verify_ok is not False)
    res = EditResult(
        "\n".join(out_lines),
        ok=all_ok,
        applied=[p["rel_path"] for p in applied],
        failed=[m for _, m in commit_errors],
        verify_ok=verify_ok,
        dry_run=dry_run,
    )
    _STATE_REF["_edits_last"] = {
        "ok": res.ok,
        "applied": res.applied,
        "failed": res.failed,
        "verify_ok": verify_ok,
        "dry_run": dry_run,
    }
    if not dry_run and applied:
        mut = list(_STATE_REF.get("_last_mutated_files") or [])
        for p in applied:
            mut.append(p["real_target"])
        _STATE_REF["_last_mutated_files"] = mut
        _update_memir_checkpoint(
            cwd_abs,
            edited_items=[(p["rel_path"], p["hunk_count"], p["created"]) for p in applied],
        )
    return res


def undo_edits(steps=1):
    """Revert the last `steps` committed `apply_edits()` batches from in-memory snapshot history."""
    n = max(1, int(steps or 1))
    stack = _get_undo_stack()
    if not stack:
        return EditResult("[undo_edits] Nothing to undo (history stack is empty).", ok=False)
    restored = []
    batches = 0
    errors = []
    while batches < n and stack:
        records = stack.pop()
        batches += 1
        for rec in reversed(records):
            target_path = rec["real_target"] if os.path.islink(rec["abs_path"]) else rec["abs_path"]
            try:
                if not rec["existed"]:
                    if os.path.exists(target_path):
                        os.unlink(target_path)
                    restored.append("deleted %s" % rec["rel_path"])
                else:
                    parent = os.path.dirname(target_path)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    fd, tmp_path = _mkstemp_local(".cm_undo_", parent or ".")
                    try:
                        with os.fdopen(fd, "wb") as fh:
                            fh.write(rec["orig_bytes"] or b"")
                        if rec["orig_mode"] is not None:
                            try:
                                os.chmod(tmp_path, rec["orig_mode"])
                            except OSError:
                                pass
                        os.replace(tmp_path, target_path)
                    except BaseException:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
                        raise
                    restored.append("restored %s" % rec["rel_path"])
            except Exception as exc:
                errors.append("%s: %s" % (rec["rel_path"], exc))
    lines = ["[undo_edits %s] %d batch(es), %d file action(s)" % ("PARTIAL" if errors else "OK", batches, len(restored))]
    for item in restored:
        lines.append("  - %s" % item)
    for err in errors:
        lines.append("  - [error] %s" % err)
    if restored:
        mut = list(_STATE_REF.get("_last_mutated_files") or [])
        undone_rels = []
        undo_cwd = None
        for rec in records:
            if rec.get("cwd_abs"):
                undo_cwd = rec["cwd_abs"]
                break
        for item in restored:
            rel_part = item.split(" ", 1)[1] if " " in item else item
            undone_rels.append((rel_part, 0, False))
            base_for_rel = undo_cwd or os.getcwd()
            mut.append(os.path.realpath(os.path.abspath(os.path.join(base_for_rel, rel_part))))
        _STATE_REF["_last_mutated_files"] = mut
        _update_memir_checkpoint(undo_cwd or os.getcwd(), edited_items=undone_rels)
    return EditResult("\n".join(lines), ok=(not errors), applied=restored, failed=errors)



# ---------------------------------------------------------------------------
# Project Virtual Environment Helpers (`use_venv`, `venv_exec`)
# ---------------------------------------------------------------------------

def _venv_bin_and_python(venv_dir):
    if os.name == "nt":
        bdir = os.path.join(venv_dir, "Scripts")
        py = os.path.join(bdir, "python.exe")
    else:
        bdir = os.path.join(venv_dir, "bin")
        py = os.path.join(bdir, "python")
        if not os.path.isfile(py):
            py3 = os.path.join(bdir, "python3")
            if os.path.isfile(py3):
                py = py3
    return bdir, py


def _is_venv_dir(path):
    if not path or not os.path.isdir(path):
        return False
    bdir, py = _venv_bin_and_python(path)
    return os.path.isfile(py) or os.path.isfile(os.path.join(path, "pyvenv.cfg"))


def _find_venv_dir(start_dir=None):
    base = os.path.abspath(start_dir) if start_dir else os.getcwd()
    if _is_venv_dir(base):
        return base
    cur = base
    for _ in range(6):
        for name in (".venv", "venv"):
            cand = os.path.join(cur, name)
            if _is_venv_dir(cand):
                return cand
        if os.path.exists(os.path.join(cur, ".git")):
            break
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return None


def _venv_site_packages_and_minor(venv_dir):
    minor = None
    cfg = os.path.join(venv_dir, "pyvenv.cfg")
    if os.path.isfile(cfg):
        try:
            with open(cfg, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.lower().startswith("version"):
                        m = re.search(r"(\d+)\.(\d+)", line)
                        if m:
                            minor = (int(m.group(1)), int(m.group(2)))
                            break
        except OSError:
            pass
    sites = []
    if os.name == "nt":
        sp = os.path.join(venv_dir, "Lib", "site-packages")
        if os.path.isdir(sp):
            sites.append(sp)
    else:
        lib_dir = os.path.join(venv_dir, "lib")
        if os.path.isdir(lib_dir):
            for name in sorted(os.listdir(lib_dir)):
                sp = os.path.join(lib_dir, name, "site-packages")
                if os.path.isdir(sp):
                    sites.append(sp)
                    if minor is None:
                        m = re.match(r"python(\d+)\.(\d+)", name)
                        if m:
                            minor = (int(m.group(1)), int(m.group(2)))
    return sites, minor


def use_venv(path=None, force_sys_path=False):
    """Activate a project's .venv for subprocesses (PATH/VIRTUAL_ENV) and compatible in-process imports.

    Returns a dict with venv path, python executable, site_packages, in_process flag, and any version warning.
    """
    vdir = _find_venv_dir(path)
    if not vdir:
        raise FileNotFoundError(
            "No virtual environment (.venv/venv) found from %s." % (os.path.abspath(path) if path else os.getcwd())
        )
    bdir, py = _venv_bin_and_python(vdir)
    if os.path.isdir(bdir):
        cur_path = os.environ.get("PATH", "")
        parts = cur_path.split(os.pathsep) if cur_path else []
        norm_b = os.path.normcase(os.path.abspath(bdir))
        if not any(os.path.normcase(os.path.abspath(p)) == norm_b for p in parts if p):
            os.environ["PATH"] = bdir + (os.pathsep + cur_path if cur_path else "")
    os.environ["VIRTUAL_ENV"] = vdir

    sites, minor = _venv_site_packages_and_minor(vdir)
    worker_minor = (sys.version_info.major, sys.version_info.minor)
    in_process = False
    warning = None
    if sites:
        if minor is None or minor == worker_minor or force_sys_path:
            for sp in reversed(sites):
                if sp not in sys.path:
                    sys.path.insert(0, sp)
            in_process = True
        else:
            warning = (
                "Python minor mismatch (worker %d.%d vs venv %d.%d): PATH/VIRTUAL_ENV activated, "
                "but site-packages was skipped to avoid C-extension ABI errors. "
                "Use venv_exec(...) or run_checks(...) to run code inside this .venv."
                % (worker_minor[0], worker_minor[1], minor[0], minor[1])
            )
    return {
        "venv": vdir,
        "python": py if os.path.isfile(py) else None,
        "bin": bdir,
        "site_packages": sites,
        "in_process": in_process,
        "warning": warning,
    }


def venv_exec(code, venv=None, cwd=None, timeout=60, max_chars=7500):
    """Execute Python code directly inside a project's .venv interpreter (safe for C-extensions & any Python version)."""
    if subprocess is None:
        raise PermissionError("[sandbox] Subprocess execution (venv_exec) is disabled in --sandbox mode.")
    vdir = _find_venv_dir(venv or cwd)
    if not vdir:
        raise FileNotFoundError(
            "No virtual environment (.venv/venv) found from %s." % (os.path.abspath(venv or cwd or os.getcwd()))
        )
    bdir, py = _venv_bin_and_python(vdir)
    if not os.path.isfile(py):
        raise FileNotFoundError("Python binary not found in venv: %s" % py)
    work_dir = os.path.abspath(cwd) if cwd else os.getcwd()
    eff_to = max(1.0, min(float(timeout or 60), 150.0))
    env = os.environ.copy()
    env["VIRTUAL_ENV"] = vdir
    env["PATH"] = bdir + os.pathsep + env.get("PATH", "")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("NO_COLOR", "1")
    popen_kw = {}
    if os.name != "nt":
        popen_kw["start_new_session"] = True
    t0 = time.perf_counter()
    proc = None
    try:
        proc = subprocess.Popen(
            [py, "-u", "-c", str(code)],
            cwd=work_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            **popen_kw,
        )
        out, err = proc.communicate(timeout=eff_to)
        elapsed = time.perf_counter() - t0
        combined = strip_ansi((out or "") + ("\n" + err if err else "")).strip()
        if len(combined) > max_chars:
            combined = head_tail_fold(combined, max_chars, label="venv_exec folded")
        ok = proc.returncode == 0
        body = combined or ("(exit %d)" % proc.returncode)
        return CheckResult(body, ok=ok, passed=(1 if ok else 0), failed=(0 if ok else 1), results=[{
            "name": "venv_exec",
            "venv": vdir,
            "ok": ok,
            "exit_code": proc.returncode,
            "elapsed": elapsed,
            "output": combined,
        }])
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        elapsed = time.perf_counter() - t0
        msg = "[TIMEOUT after %.1fs — venv process tree killed]" % eff_to
        return CheckResult(msg, ok=False, passed=0, failed=1, results=[{
            "name": "venv_exec",
            "venv": vdir,
            "ok": False,
            "exit_code": 124,
            "elapsed": elapsed,
            "output": msg,
        }])


# ---------------------------------------------------------------------------
# Concurrent Build / Lint / Test Runner (`run_checks`)
# ---------------------------------------------------------------------------

def _maybe_unwrap_direct_cmd(cmd_str, env_path=None):
    """On Windows, unwrap trivial `powershell -Command "..."` or direct allowlisted binaries
    to avoid PowerShell/cmd cold-start latency when no shell operators are present.
    """
    s = cmd_str.strip()
    if not s:
        return None
    m = _PS_WRAPPER_RE.match(s)
    if m:
        inner = m.group(1).strip()
        if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ("'", '"'):
            inner = inner[1:-1].strip()
        s = inner
    if _SHELL_META_RE.search(s):
        return None
    try:
        argv = shlex.split(s, posix=(os.name != "nt"))
    except ValueError:
        return None
    if os.name == "nt":
        argv = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"') else t for t in argv]
    if not argv:
        return None
    base = os.path.splitext(os.path.basename(argv[0]))[0].lower()
    if base not in _DIRECT_SAFE_BINARIES:
        return None
    resolved = shutil.which(argv[0], path=env_path)
    if not resolved:
        return None
    return [resolved] + argv[1:]


def _kill_proc_tree(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=3,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass


def _run_one_check(spec, default_cwd, default_timeout, deadline, use_venv=True):
    if isinstance(spec, str):
        cmd_str = spec
        name = spec[:60]
        work_dir = default_cwd
        per_to = default_timeout
    elif isinstance(spec, dict):
        cmd_str = str(spec.get("cmd") or spec.get("command") or "")
        name = str(spec.get("name") or cmd_str[:60])
        work_dir = spec.get("cwd") or default_cwd
        per_to = float(spec.get("timeout", default_timeout))
    else:
        return {"name": "invalid", "ok": False, "exit_code": -1, "elapsed": 0.0, "output": "Invalid command spec."}

    if not os.path.isabs(work_dir):
        work_dir = os.path.join(default_cwd, work_dir)
    work_dir = os.path.abspath(work_dir)

    remaining = max(0.5, deadline - time.monotonic())
    eff_timeout = max(1.0, min(per_to, remaining, 150.0))

    t0 = time.perf_counter()
    env = os.environ.copy()
    env.setdefault("NO_COLOR", "1")
    env.setdefault("PYTHONUTF8", "1")
    if subprocess is None:
        raise PermissionError("[sandbox] Subprocess execution (run_checks) is disabled in --sandbox mode.")
    if use_venv:
        v_hint = use_venv if isinstance(use_venv, str) else work_dir
        vdir = _find_venv_dir(v_hint)
        if vdir:
            bdir, _ = _venv_bin_and_python(vdir)
            if os.path.isdir(bdir):
                env["VIRTUAL_ENV"] = vdir
                env["PATH"] = bdir + os.pathsep + env.get("PATH", "")
    direct_argv = _maybe_unwrap_direct_cmd(cmd_str, env_path=env.get("PATH"))
    popen_kw = {}
    if os.name != "nt":
        popen_kw["start_new_session"] = True
    proc = None
    try:
        proc = subprocess.Popen(
            direct_argv if direct_argv is not None else cmd_str,
            cwd=work_dir,
            shell=(direct_argv is None),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            **popen_kw,
        )
        out, err = proc.communicate(timeout=eff_timeout)
        elapsed = time.perf_counter() - t0
        combined = strip_ansi((out or "") + ("\n" + err if err else "")).strip()
        return {
            "name": name,
            "cmd": cmd_str,
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "elapsed": elapsed,
            "output": combined,
        }
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        out, err = "", ""
        if proc is not None:
            try:
                out, err = proc.communicate(timeout=2)
            except Exception:
                pass
        elapsed = time.perf_counter() - t0
        combined = strip_ansi((out or "") + ("\n" + err if err else "")).strip()
        return {
            "name": name,
            "cmd": cmd_str,
            "ok": False,
            "exit_code": 124,
            "elapsed": elapsed,
            "output": ("[TIMEOUT after %.1fs — process tree killed]\n" % eff_timeout) + combined,
        }
    except Exception as exc:
        _kill_proc_tree(proc)
        elapsed = time.perf_counter() - t0
        return {
            "name": name,
            "cmd": cmd_str,
            "ok": False,
            "exit_code": -1,
            "elapsed": elapsed,
            "output": str(exc),
        }


def run_checks(commands, cwd=None, concurrency=4, timeout=60, total_timeout=150, compact=True, max_chars=7500, use_venv=True):
    """Run up to 12 independent build/lint/test commands concurrently with ANSI stripping,
    automatic nearest-.venv PATH activation, and head-tail folded error-focused output.
    """
    if isinstance(commands, str):
        commands = [commands]
    if not isinstance(commands, (list, tuple)) or not commands:
        raise ValueError("run_checks() requires a non-empty list of commands.")
    items = list(commands)[:12]
    default_cwd = os.path.abspath(cwd) if cwd else os.getcwd()
    workers = max(1, min(int(concurrency or 4), len(items), 8))
    per_to = max(1.0, min(float(timeout or 60), 150.0))
    deadline = time.monotonic() + max(5.0, min(float(total_timeout or 150), 150.0))

    outcomes = [None] * len(items)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_run_one_check, spec, default_cwd, per_to, deadline, use_venv): i for i, spec in enumerate(items)}
        for fut in concurrent.futures.as_completed(futs):
            outcomes[futs[fut]] = fut.result()

    _STATE_REF["_checks_last"] = outcomes
    passed = sum(1 for r in outcomes if r["ok"])
    failed = len(outcomes) - passed
    fail_budget = max(500, (int(max_chars) - 400) // max(1, failed or len(outcomes)))

    lines = ["[run_checks] %d/%d passed" % (passed, len(outcomes))]
    for r in outcomes:
        if r["ok"]:
            if compact:
                lines.append("  [PASS %.2fs] %s" % (r["elapsed"], r["name"]))
            else:
                body = head_tail_fold(r["output"], fail_budget, label="output folded")
                lines.append("  [PASS %.2fs] %s\n%s" % (r["elapsed"], r["name"], body))
        else:
            body = head_tail_fold(r["output"], fail_budget, label="error folded")
            lines.append("  [FAIL exit=%d %.2fs] %s\n%s" % (r["exit_code"], r["elapsed"], r["name"], body))

    summary = "\n".join(lines)
    if len(summary) > max_chars:
        summary = head_tail_fold(summary, max_chars, label="checks capped")
    _update_memir_checkpoint(default_cwd, check_outcomes=outcomes)
    return CheckResult(summary, ok=(failed == 0), passed=passed, failed=failed, results=outcomes)


_CHECKPOINT_MAX_BYTES = 1200
_CHECKPOINT_SECRET_RE = re.compile(
    r"(?i)(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|bearer\s+[A-Za-z0-9._-]{12,}|"
    r"sk-[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|AIza[A-Za-z0-9_-]{20,})"
)


def _ckpt_ascii(text):
    return "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in str(text or "")).strip()


def _ckpt_sanitize_line(text, max_len=120):
    s = _ckpt_ascii(text)
    if not s:
        return ""
    if _CHECKPOINT_SECRET_RE.search(s):
        return "[redacted]"
    for tok in re.split(r"[\s,;()\[\]=:'\"`]+", s):
        if tok and (_has_git_component(tok) or _is_sensitive_path(tok)):
            return "[redacted-path]"
    return s[:max_len]


def _read_git_branch_fast(cwd_abs, ws_root=None):
    if os.environ.get("CODEMODE_SANDBOX") == "1":
        return ""
    real_ws = os.path.realpath(os.path.abspath(ws_root)) if ws_root else ""
    cur = os.path.realpath(os.path.abspath(cwd_abs))
    for _ in range(5):
        if real_ws and not _is_subpath(cur, real_ws):
            break
        dot_git = os.path.join(cur, ".git")
        head_path = os.path.join(dot_git, "HEAD") if os.path.isdir(dot_git) else None
        if os.path.isfile(dot_git):
            try:
                real_dg = os.path.realpath(dot_git)
                if real_ws and not _is_subpath(real_dg, real_ws):
                    return ""
                with open(real_dg, "r", encoding="utf-8", errors="replace") as fh:
                    raw = fh.read(512).strip()
                if raw.startswith("gitdir:"):
                    gdir = raw.split(":", 1)[1].strip()
                    if not os.path.isabs(gdir):
                        gdir = os.path.join(cur, gdir)
                    head_path = os.path.join(gdir, "HEAD")
            except OSError:
                head_path = None
        if head_path and os.path.isfile(head_path):
            try:
                real_head = os.path.realpath(head_path)
                if real_ws and not _is_subpath(real_head, real_ws):
                    return ""
                with open(real_head, "r", encoding="utf-8", errors="replace") as fh:
                    h = fh.read(256).strip()
                if h.startswith("ref: refs/heads/"):
                    return _ckpt_ascii(h[len("ref: refs/heads/"):])[:40]
                return _ckpt_ascii(h[:10])
            except OSError:
                return ""
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    return ""


def _update_memir_checkpoint(cwd_abs, edited_items=None, check_outcomes=None):
    """Best-effort atomic updater for `.memir/checkpoint.ir` (<=1,200B, pure-ASCII, secret/git guarded, 0 writes in --readonly)."""
    try:
        if (os.environ.get("CODEMODE_MODE") or "").strip().lower() == "readonly" or os.environ.get("CODEMODE_READONLY") == "1":
            return
        if not cwd_abs or not os.path.isdir(cwd_abs):
            return
        real_cwd = os.path.realpath(os.path.abspath(cwd_abs))
        home = os.path.realpath(os.path.expanduser("~"))
        if os.path.normcase(real_cwd) == os.path.normcase(home):
            return
        if _has_git_component(real_cwd) or _is_sensitive_path(real_cwd):
            return
        ws_root = (os.environ.get("CODEMODE_WORKSPACE_ROOT") or os.environ.get("CODEMODE_SANDBOX_ROOT") or "").strip()
        real_ws = os.path.realpath(os.path.abspath(ws_root)) if ws_root else ""
        if real_ws:
            if not _is_subpath(real_cwd, real_ws):
                return
        memir_dir = os.path.join(real_cwd, ".memir")
        if os.path.islink(memir_dir):
            return
        ckpt_path = os.path.join(memir_dir, "checkpoint.ir")
        if os.path.islink(ckpt_path):
            return

        # Load existing @edited / @verify / @err lines to merge cleanly
        prev_edited = []
        prev_verify = ""
        prev_errs = []
        if os.path.isfile(ckpt_path):
            try:
                real_ckpt = os.path.realpath(ckpt_path)
                if not _is_subpath(real_ckpt, real_cwd):
                    return
                with open(real_ckpt, "r", encoding="utf-8", errors="replace") as fh:
                    for ln in fh.read(4096).splitlines():
                        s = ln.strip()
                        if s.startswith("@edited "):
                            prev_edited = [x.strip() for x in s[8:].split(",") if x.strip()]
                        elif s.startswith("@verify "):
                            san_v = _ckpt_sanitize_line(s[8:], max_len=140)
                            if san_v and san_v not in ("[redacted]", "[redacted-path]"):
                                prev_verify = "@verify " + san_v
                        elif s.startswith("@err "):
                            san_e = _ckpt_sanitize_line(s[5:], max_len=115)
                            if san_e:
                                prev_errs.append("@err " + san_e)
            except OSError:
                pass

        # Update edited files list (rolling top-8, filtered through secret/.git guards)
        edited_list = list(prev_edited)
        if edited_items:
            new_tags = []
            seen_base = set()
            for rel_p, hcount, created in edited_items:
                clean_rel = str(rel_p or "").replace("\\", "/").lstrip("./")
                if not clean_rel or clean_rel.startswith(".memir/") or clean_rel == ".memir":
                    continue
                if _has_git_component(clean_rel) or _is_sensitive_path(clean_rel):
                    continue
                safe_rel = _ckpt_ascii(clean_rel)
                if not safe_rel:
                    continue
                tag = "%s(new)" % safe_rel if created else ("%s(%dh)" % (safe_rel, int(hcount)) if int(hcount or 0) > 0 else safe_rel)
                if safe_rel.lower() not in seen_base:
                    seen_base.add(safe_rel.lower())
                    new_tags.append(tag)
            if new_tags:
                merged = list(new_tags)
                for old_tag in edited_list:
                    base_p = old_tag.split("(", 1)[0].strip()
                    if base_p and base_p.lower() not in seen_base and not _has_git_component(base_p) and not _is_sensitive_path(base_p):
                        seen_base.add(base_p.lower())
                        merged.append(old_tag)
                edited_list = merged[:8]

        # Update verify status + up to 3 sanitized error lines
        verify_line = prev_verify
        err_lines = list(prev_errs[:3])
        if check_outcomes:
            last_r = check_outcomes[-1]
            failed_rs = [r for r in check_outcomes if not r.get("ok")]
            focus = failed_rs[0] if failed_rs else last_r
            cmd_txt = _ckpt_sanitize_line(focus.get("name") or focus.get("cmd") or "check", max_len=70)
            ec = int(focus.get("exit_code") if focus.get("exit_code") is not None else (0 if focus.get("ok") else 1))
            status_s = "ok" if not failed_rs else "fail"
            verify_line = "@verify %s exit=%d passed=%d/%d cmd=%s" % (
                status_s,
                ec,
                len(check_outcomes) - len(failed_rs),
                len(check_outcomes),
                cmd_txt,
            )
            err_lines = []
            if failed_rs:
                raw_out = str(failed_rs[0].get("output") or "")
                picked = []
                for ln in raw_out.splitlines():
                    sl = _ckpt_sanitize_line(ln, max_len=115)
                    if not sl or sl.startswith("---"):
                        continue
                    if any(k in sl.lower() for k in ("error", "fail", "assert", "traceback", "exception")):
                        picked.append("@err " + sl)
                    if len(picked) >= 3:
                        break
                if not picked:
                    for ln in raw_out.splitlines():
                        sl = _ckpt_sanitize_line(ln, max_len=115)
                        if sl:
                            picked.append("@err " + sl)
                        if len(picked) >= 3:
                            break
                err_lines = picked[:3]

        # Active tasks in .memir/tasks/
        tasks_line = ""
        tasks_dir = os.path.join(memir_dir, "tasks")
        if os.path.isdir(tasks_dir) and not os.path.islink(tasks_dir):
            real_tasks = os.path.realpath(tasks_dir)
            if _is_subpath(real_tasks, real_cwd):
                tfiles = sorted(
                    fn for fn in os.listdir(real_tasks)
                    if fn.endswith(".md") and not _is_sensitive_path(fn)
                )[:6]
                if tfiles:
                    tasks_line = "@tasks " + ", ".join(".memir/tasks/" + _ckpt_ascii(fn) for fn in tfiles)

        if not edited_list and not verify_line and not tasks_line:
            return

        ts_utc = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        branch = _read_git_branch_fast(real_cwd, ws_root=real_ws or None)
        hdr = "@ckpt ts=%s%s" % (ts_utc, (" branch=" + branch) if branch else "")
        out_lines = [hdr]
        if edited_list:
            out_lines.append("@edited " + ", ".join(edited_list[:8]))
        if verify_line:
            out_lines.append(verify_line)
        out_lines.extend(err_lines[:3])
        if tasks_line:
            out_lines.append(tasks_line)
        payload = slice_utf8_bytes("\n".join(out_lines), _CHECKPOINT_MAX_BYTES - 1).rstrip("\n") + "\n"

        os.makedirs(memir_dir, exist_ok=True)
        real_memir = os.path.realpath(memir_dir)
        if not _is_subpath(real_memir, real_cwd):
            return
        fd, tmp_path = _mkstemp_local(".cm_ckpt_", real_memir)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload.encode("utf-8", errors="replace"))
            os.replace(tmp_path, os.path.join(real_memir, "checkpoint.ir"))
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception:
        pass


def _load_memir_module():
    """Import sibling `memir` package lazily (0 external deps)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import memir as _memir
    return _memir


def repo_map(root=".", paths=None, query=None, lod=0, files_only=False, max_chars=7800, export_md=None):
    """Render Tokenizer-Native ASCII MemIR project map (LOD 0/1, callgraph + cached summaries)."""
    return _load_memir_module().repo_map(
        root=root, paths=paths, query=query, lod=lod, files_only=files_only, max_chars=max_chars, export_md=export_md
    )


def slice_symbol(target, root=".", max_lines=200, max_chars=7800):
    """Read exact body for one or multiple canonical MemIR symbol IDs ('mod:Class.func') or 'file:start-end'."""
    m = _load_memir_module()
    if isinstance(target, (list, tuple)):
        return m.slice_targets(root=root, targets=list(target), max_lines=max_lines, max_chars=max_chars)
    return m.slice_target(root=root, target=str(target), max_lines=max_lines, max_chars=max_chars)


def find_symbol_callers(target, root=".", max_chars=7800):
    """Find exact caller files, line numbers, enclosing symbols, and snippets for target."""
    return _load_memir_module().find_callers(root=root, target=str(target), max_chars=max_chars)


def find_symbol_impact(target, root=".", max_chars=7800):
    """Compute 2-hop blast radius (Hop 1/2 callers, affected routes & test files) for target."""
    return _load_memir_module().find_impact(root=root, target=str(target), max_chars=max_chars)


def explain_symbol(target, root=".", max_chars=7800):
    """Explain a symbol or route node: file/line, signature, callers, callees, routes, and SQL tables."""
    return _load_memir_module().explain_symbol(root=root, target=str(target), max_chars=max_chars)


def trace_flow(start_q, end_q=None, root=".", max_depth=6, max_chars=7800):
    """Trace cross-layer call flow (FE -> API -> Adapter -> Repo -> SQL) or shortest path between two targets."""
    return _load_memir_module().trace_flow(
        root=root, start_q=str(start_q), end_q=(str(end_q) if end_q else None), max_depth=max_depth, max_chars=max_chars
    )


def update_map_summaries(summaries=None, file_summaries=None, root=".", prune=True, dry_run=False):
    """Update Tier-2 .memir/cache.json summaries atomically keyed by live body_sha1."""
    return _load_memir_module().update_map_summaries(
        summaries=summaries, file_summaries=file_summaries, root=root, prune=prune, dry_run=dry_run
    )


def pack_handoff(task="", root=".", max_chars=6000):
    """Pack a compact ASCII handoff bundle (LOD 1 + !RULE/!BUG) for subagents or post-/compact."""
    return _load_memir_module().build_handoff(root=root, task=task, max_chars=max_chars)


def check_stale_symbols(root=".", paths=None, max_chars=7800):
    """List symbols with stale cached summaries or missing docs, ranked by hotness."""
    return _load_memir_module().check_stale(root=root, paths=paths, max_chars=max_chars)


def lint_symbol_names(root=".", paths=None, max_chars=7800):
    """Check <verb>_<entity> symbol naming hygiene & hot undocumented symbols."""
    return _load_memir_module().check_lint(root=root, paths=paths, max_chars=max_chars)


def read_memir_memory(root="."):
    """Read-only view of .memir/memory.ir (!RULE, !DECISION, !DONE, !BUG, !NEXT)."""
    m = _load_memir_module()
    return m.render_memory(m.load_memory(root)).rstrip("\n")


def apply_memory_delta(delta_text, root=".", dry_run=False):
    """Atomically patch .memir/memory.ir with + / ~ / - MemIR delta lines."""
    return _load_memir_module().apply_memory_delta(root=root, delta_text=delta_text, dry_run=dry_run)


def render_memir_delta(root=".", max_chars=7800):
    """Render LOD 2 MemIR delta (~ + -) since .memir/snapshot.json."""
    return _load_memir_module().render_delta(root=root, max_chars=max_chars)


def refresh_memir_index(root=".", dry_run=False):
    """Explicitly build/refresh incremental Tier-1 structural disk index (.memir/index.json)."""
    return _load_memir_module().refresh_index(root=root, dry_run=dry_run)


def compile_ir(ir_input, target_dir, root=".", adapter=None, dry_run=True, options=None):
    """[Experimental, not preloaded] Compile MemIR via TranslatorAdapter (dry_run=True default; preserves user code).

    Call as `cm_helpers.compile_ir(...)` or use `python -m memir compile`. Not exposed in py_exec globals.
    """
    return _load_memir_module().compile_ir(
        ir_input, target_dir=target_dir, workspace_root=root, adapter_name=adapter, dry_run=dry_run, options=options
    ).to_dict()


def get_helpers():
    """Return dictionary of all preloaded helper functions for worker.py."""
    return {
        "find_files": find_files,
        "grep": grep,
        "grep_out": grep_out,
        "fuzzy_files": fuzzy_files,
        "git": git,
        "git_diff_summary": git_diff_summary,
        "batch_search": batch_search,
        "outline": outline,
        "read_slices": read_slices,
        "apply_edits": apply_edits,
        "undo_edits": undo_edits,
        "run_checks": run_checks,
        "use_venv": use_venv,
        "venv_exec": venv_exec,
        "read_json": read_json,
        "tree": tree,
        "state": state,
        "drop_vars": drop_vars,
        "strip_ansi": strip_ansi,
        "repo_map": repo_map,
        "slice_symbol": slice_symbol,
        "find_symbol_callers": find_symbol_callers,
        "find_symbol_impact": find_symbol_impact,
        "update_map_summaries": update_map_summaries,
        "pack_handoff": pack_handoff,
        "lint_symbol_names": lint_symbol_names,
        "apply_memory_delta": apply_memory_delta,
    }


def parse_search_shorthand(raw_item, glob_filter=None, search_root=None):
    """Parse either a query dict or shorthand string with optional prefix:
    files_text: | files: | count_text: | count: | text: | regex: | glob: | fuzzy: | git:
    """
    if isinstance(raw_item, dict):
        q = dict(raw_item)
        if glob_filter and "glob" not in q and q.get("type", "regex") in ("text", "regex"):
            q["glob"] = glob_filter
        if search_root and "path" not in q and "root" not in q:
            q["path"] = search_root
        return q
    s = str(raw_item or "").strip()
    if not s:
        return None
    qtype = "regex"
    output_mode = None
    pat = s
    low = s.lower()
    if low.startswith("files_text:"):
        qtype, output_mode, pat = "text", "files_with_matches", s[11:].strip()
    elif low.startswith("files:"):
        pat = s[6:].strip()
        if _is_file_glob_pattern(pat):
            qtype, output_mode = "glob", None
        else:
            qtype, output_mode = "regex", "files_with_matches"
    elif low.startswith("count_text:"):
        qtype, output_mode, pat = "text", "count", s[11:].strip()
    elif low.startswith("count:"):
        qtype, output_mode, pat = "regex", "count", s[6:].strip()
    else:
        for prefix in ("text:", "regex:", "glob:", "fuzzy:", "git:"):
            if low.startswith(prefix):
                qtype = prefix[:-1]
                pat = s[len(prefix) :].strip()
                break
    q = {"type": qtype, "pattern": pat}
    if output_mode:
        q["output_mode"] = output_mode
        q["limit"] = 200
    elif low.startswith("files:"):
        q["ignore_case"] = True
        q["limit"] = 200
    if glob_filter and qtype in ("text", "regex"):
        q["glob"] = glob_filter
    if search_root and qtype in ("text", "regex", "glob", "fuzzy"):
        q["path"] = search_root
    return q


def _parse_slice_cli_arg(item):
    """Parse either a JSON slice spec or shorthand 'path:start-end[,start2-end2]'."""
    m = re.match(r"^(.+):(\d+-\d+(?:,\d+-\d+)*)$", item)
    if not m:
        return None
    path_s, ranges_s = m.group(1), m.group(2)
    ranges = []
    for part in ranges_s.split(","):
        a, b = part.split("-", 1)
        ranges.append((int(a), int(b)))
    return {"path": path_s, "ranges": ranges}


def _main_cli(argv):
    """Self-contained CLI entrypoint for Swarm workers, subagents, and sandboxed terminals."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", newline="\n")

    # Extract global --cwd <dir> and --stdin anywhere outside explicit '--'
    args = []
    cli_cwd = None
    use_stdin = False
    i = 0
    passthrough = False
    while i < len(argv):
        a = argv[i]
        if a == "--" and not passthrough:
            passthrough = True
            args.append(a)
            i += 1
            continue
        if not passthrough and a == "--cwd" and i + 1 < len(argv):
            cli_cwd = argv[i + 1]
            i += 2
            continue
        if not passthrough and a.startswith("--cwd="):
            cli_cwd = a.split("=", 1)[1]
            i += 1
            continue
        if not passthrough and a == "--stdin":
            use_stdin = True
            i += 1
            continue
        args.append(a)
        i += 1

    if not args or args[0] in ("-h", "--help", "help"):
        print(
            "MemIR-MCP CLI v1.5.0 (Swarm / subagent / Terminal Sandbox fallback):\n"
            "  python cm_helpers.py [--cwd DIR] outline <file1> [file2 ...] [--max-chars N]\n"
            "  python cm_helpers.py [--cwd DIR] search  '<q1>' ['<q2>' ...] [--limit N] [--max-chars N] | --stdin\n"
            "  python cm_helpers.py [--cwd DIR] slices  [--max-chars N] '<json_specs>' | path:1-40 ... | --stdin\n"
            "  python cm_helpers.py [--cwd DIR] edits   '<json_edits>' | --stdin [--dry-run] [--best-effort] [--verify '<cmd>']\n"
            "  python cm_helpers.py [--cwd DIR] checks  '<cmd1>' ['<cmd2>' ...] [--no-venv] [--full]\n"
            "  python cm_helpers.py [--cwd DIR] diff    [rev] [--staged] [--stat-only] [--max-bytes N] [-- <paths...>]\n"
            "  python cm_helpers.py [--cwd DIR] map     [--files-only] [--query Q] [--callers SYM] [--impact SYM] [--explain SYM] [--trace START] [--path A B] [--max-chars N] [paths...]"
        )
        return 0

    if cli_cwd:
        os.chdir(os.path.abspath(cli_cwd))

    cmd = args[0].lower()
    rest = args[1:]

    def _extract_int_flag(argv_list, flag_name, default_val):
        cleaned = []
        val = default_val
        k = 0
        while k < len(argv_list):
            tok = argv_list[k]
            if tok == flag_name and k + 1 < len(argv_list):
                val = int(argv_list[k + 1])
                k += 2
            elif tok.startswith(flag_name + "="):
                val = int(tok.split("=", 1)[1])
                k += 1
            else:
                cleaned.append(tok)
                k += 1
        return cleaned, val

    def _read_payload(pos_args, usage):
        if use_stdin or (pos_args and pos_args[0] == "-"):
            return sys.stdin.read()
        if not pos_args:
            raise SystemExit(usage)
        return pos_args[0]

    if cmd == "outline":
        rest, cli_max_c = _extract_int_flag(rest, "--max-chars", 8800)
        if not rest:
            raise SystemExit("Usage: python cm_helpers.py outline <file1> [file2 ...]")
        print(outline(rest, max_chars=cli_max_c))
        return 0

    if cmd == "search":
        rest, cli_max_c = _extract_int_flag(rest, "--max-chars", 8800)
        rest, cli_lim = _extract_int_flag(rest, "--limit", 0)
        queries = []
        if use_stdin or (rest and rest[0] == "-"):
            raw = sys.stdin.read().strip()
            if not raw:
                raise SystemExit("Usage: python cm_helpers.py search '<q1>' ['<q2>' ...] | --stdin")
            parsed = None
            if raw.startswith("[") or raw.startswith("{"):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
            if isinstance(parsed, list):
                for item in parsed:
                    q = parse_search_shorthand(item)
                    if q:
                        queries.append(q)
            elif isinstance(parsed, dict):
                q = parse_search_shorthand(parsed)
                if q:
                    queries.append(q)
            else:
                for line in raw.splitlines():
                    q = parse_search_shorthand(line)
                    if q:
                        queries.append(q)
        else:
            if not rest:
                raise SystemExit("Usage: python cm_helpers.py search '<q1>' ['<q2>' ...] | --stdin")
            for tok in rest:
                s = tok.strip()
                if not s:
                    continue
                parsed = None
                if s.startswith("[") or s.startswith("{"):
                    try:
                        parsed = json.loads(s)
                    except ValueError:
                        parsed = None
                if isinstance(parsed, list):
                    for item in parsed:
                        q = parse_search_shorthand(item)
                        if q:
                            queries.append(q)
                elif isinstance(parsed, dict):
                    q = parse_search_shorthand(parsed)
                    if q:
                        queries.append(q)
                else:
                    q = parse_search_shorthand(s)
                    if q:
                        queries.append(q)
        if not queries:
            raise SystemExit("Usage: python cm_helpers.py search '<q1>' ['<q2>' ...] | --stdin")
        if cli_lim > 0:
            for q in queries:
                if isinstance(q, dict) and "limit" not in q:
                    q["limit"] = cli_lim
        print(batch_search(queries, max_chars=cli_max_c))
        return 0

    if cmd in ("slices", "slice"):
        rest, cli_max_c = _extract_int_flag(rest, "--max-chars", 16000)
        cli_max_c = max(500, min(cli_max_c, 24000))
        if not use_stdin and rest and _parse_slice_cli_arg(rest[0]) is not None:
            specs = [s for s in (_parse_slice_cli_arg(r) for r in rest) if s is not None]
        else:
            raw = _read_payload(rest, "Usage: python cm_helpers.py slices [--max-chars N] '<json_specs>' | path:1-40 ... | --stdin")
            parsed = json.loads(raw)
            specs = parsed if isinstance(parsed, list) else [parsed]
        print(read_slices(specs, max_chars=cli_max_c))
        return 0

    if cmd in ("edits", "edit"):
        flags = rest[1:] if (rest and not use_stdin and rest[0] != "-" and not rest[0].startswith("--")) else rest
        raw = _read_payload(
            [a for a in rest if not a.startswith("--")],
            "Usage: python cm_helpers.py edits '<json_edits>' | --stdin [--dry-run] [--best-effort] [--verify CMD]",
        )
        edits_obj = json.loads(raw)
        dry = "--dry-run" in flags
        best = "--best-effort" in flags
        v_cmd = None
        if "--verify" in flags:
            vi = flags.index("--verify")
            if vi + 1 < len(flags):
                v_cmd = flags[vi + 1]
        res = apply_edits(edits_obj, dry_run=dry, best_effort=best, verify=v_cmd)
        print(res)
        return 0 if res.ok else 1

    if cmd in ("checks", "check"):
        use_v = "--no-venv" not in rest
        compact = "--full" not in rest
        cmds = [a for a in rest if a not in ("--no-venv", "--full")]
        if use_stdin:
            parsed = json.loads(sys.stdin.read())
            cmds = parsed if isinstance(parsed, list) else [parsed]
        if not cmds:
            raise SystemExit("Usage: python cm_helpers.py checks '<cmd1>' ['<cmd2>' ...] [--no-venv] [--full]")
        res = run_checks(cmds, compact=compact, use_venv=use_v)
        print(res)
        return 0 if res.ok else 1

    if cmd == "diff":
        staged = False
        stat_only = False
        max_b = 7800
        rev = "HEAD"
        paths = []
        j = 0
        saw_rev = False
        while j < len(rest):
            tok = rest[j]
            if tok == "--":
                paths.extend(rest[j + 1 :])
                break
            elif tok == "--staged":
                staged = True
            elif tok == "--stat-only":
                stat_only = True
            elif tok == "--max-bytes" and j + 1 < len(rest):
                max_b = int(rest[j + 1])
                j += 1
            elif tok.startswith("--max-bytes="):
                max_b = int(tok.split("=", 1)[1])
            elif not saw_rev and not tok.startswith("-"):
                rev = tok
                saw_rev = True
            else:
                paths.append(tok)
            j += 1
        print(git_diff_summary(rev=rev, paths=paths or None, max_bytes=max_b, staged=staged, stat_only=stat_only))
        return 0

    if cmd == "map":
        rest, cli_max_c = _extract_int_flag(rest, "--max-chars", 8800)
        files_only = "--files-only" in rest or "--stat-only" in rest
        want_stale = "--stale" in rest
        want_lint = "--lint" in rest
        want_refresh = "--refresh-index" in rest
        query = None
        handoff_task = None
        callers_sym = None
        impact_sym = None
        explain_sym = None
        trace_spec = None
        path_pair = None
        paths = []
        j = 0
        while j < len(rest):
            tok = rest[j]
            if tok in ("--files-only", "--stat-only", "--stale", "--lint", "--refresh-index"):
                j += 1
            elif tok == "--query" and j + 1 < len(rest):
                query = rest[j + 1]
                j += 2
            elif tok == "--callers" and j + 1 < len(rest):
                callers_sym = rest[j + 1]
                j += 2
            elif tok == "--impact" and j + 1 < len(rest):
                impact_sym = rest[j + 1]
                j += 2
            elif tok == "--explain" and j + 1 < len(rest):
                explain_sym = rest[j + 1]
                j += 2
            elif tok == "--trace" and j + 1 < len(rest):
                trace_spec = rest[j + 1]
                j += 2
            elif tok == "--path" and j + 2 < len(rest):
                path_pair = (rest[j + 1], rest[j + 2])
                j += 3
            elif tok == "--handoff" and j + 1 < len(rest):
                handoff_task = rest[j + 1]
                j += 2
            else:
                paths.append(tok)
                j += 1
        if want_refresh:
            print(json.dumps(_load_memir_module().refresh_index("."), ensure_ascii=False))
        elif want_stale:
            print(check_stale_symbols(paths=paths or None, max_chars=cli_max_c))
        elif want_lint:
            print(lint_symbol_names(paths=paths or None, max_chars=cli_max_c))
        elif callers_sym is not None:
            print(find_symbol_callers(target=callers_sym, max_chars=cli_max_c))
        elif impact_sym is not None:
            print(find_symbol_impact(target=impact_sym, max_chars=cli_max_c))
        elif explain_sym is not None:
            print(explain_symbol(target=explain_sym, max_chars=cli_max_c))
        elif path_pair is not None:
            print(trace_flow(start_q=path_pair[0], end_q=path_pair[1], max_chars=cli_max_c))
        elif trace_spec is not None:
            if "->" in trace_spec:
                sp_a, sp_b = trace_spec.split("->", 1)
                print(trace_flow(start_q=sp_a.strip(), end_q=sp_b.strip(), max_chars=cli_max_c))
            else:
                print(trace_flow(start_q=trace_spec, max_chars=cli_max_c))
        elif handoff_task is not None:
            print(pack_handoff(task=handoff_task, max_chars=min(cli_max_c, 6000)))
        else:
            print(repo_map(paths=paths or None, query=query, files_only=files_only, max_chars=cli_max_c))
        return 0

    raise SystemExit("Unknown CLI command '%s'. Run with --help." % cmd)


if __name__ == "__main__":
    raise SystemExit(_main_cli(sys.argv[1:]))
