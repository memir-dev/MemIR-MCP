#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Shared control-plane policy for MemIR-MCP installers, hooks, and auditor.

Single source of truth for:
  - Package version (`VERSION` file)
  - Antigravity MCP config eager/lazy & server-pressure inspection
  - Unified non-project directory blocklist & quote-aware Windows/POSIX path extraction
  - Rust binary discovery, SHA-256 / source-mtime freshness, and Windows lock-safe swap
"""
import hashlib
import json
import os
import re
import shutil
import time
from urllib.parse import unquote

DEFAULT_VERSION = "1.5.1"

PROJECT_MARKERS = (
    ".git",
    "package.json",
    "Cargo.toml",
    "pyproject.toml",
    "go.mod",
    "default.project.json",
    "CMakeLists.txt",
    "pom.xml",
)

# Quote-first extractors capture Windows/POSIX paths containing spaces before unquoted fallback.
_QUOTED_WIN_PATH_RE = re.compile(r"""["']([A-Za-z]:[\\/][^"'\r\n<>|*?]+)["']""")
_QUOTED_POSIX_PATH_RE = re.compile(
    r"""["'](/(?:Users|home|workspace|workspaces|projects|repos|srv|opt|mnt|tmp|private|var)/[^"'\r\n<>|*?]+)["']"""
)
_FILE_URI_RE = re.compile(r"""file:///([A-Za-z]:/[^\s"'`<>|*?]+|/[^\s"'`<>|*?]+)""")
_UNQUOTED_ABS_PATH_RE = re.compile(
    r"""(?:[A-Za-z]:[\\/][^\s"'`<>|*?]+|(?<![A-Za-z0-9_])/(?:Users|home|workspace|workspaces|projects|repos|srv|opt|var|tmp|private|mnt)/[^\s"'`<>|*?]+)"""
)


def repo_root_from_module():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_version(repo_root=None):
    roots = []
    if repo_root:
        roots.append(repo_root)
    roots.append(repo_root_from_module())
    for root in roots:
        vpath = os.path.join(root, "VERSION")
        if os.path.isfile(vpath):
            try:
                with open(vpath, "r", encoding="utf-8") as fh:
                    val = fh.read().strip()
                if val:
                    return val
            except OSError:
                pass
    return DEFAULT_VERSION


def sha256_file(path):
    if not path or not os.path.isfile(path):
        return None
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _norm(path):
    try:
        return os.path.normcase(os.path.abspath(path)).rstrip("\\/")
    except OSError:
        return os.path.normcase(str(path or "")).rstrip("\\/")


def is_non_project_dir(path, home=None):
    """Return True if path is a drive root, user home, OS/system dir, or IDE meta dir."""
    if not path:
        return True
    try:
        abs_p = os.path.abspath(path)
    except OSError:
        return True
    # Reject filesystem / drive roots (`C:\`, `/`)
    if os.path.dirname(abs_p) == abs_p:
        return True
    norm = _norm(abs_p)
    home_abs = os.path.abspath(home if home else os.path.expanduser("~"))
    home_n = _norm(home_abs)
    if not norm or norm == home_n:
        return True
    home_parent = _norm(os.path.dirname(home_abs))
    if home_parent and norm == home_parent:
        return True
    # Exact-dir blocks (still allow real project repos created inside Temp for tests)
    exact_blocks = [
        os.path.join(home_abs, "Desktop"),
        os.path.join(home_abs, "Downloads"),
        os.path.join(home_abs, "Documents"),
        os.path.join(home_abs, "Pictures"),
        os.path.join(home_abs, "Videos"),
        os.path.join(home_abs, "AppData"),
        os.path.join(home_abs, "AppData", "Local"),
        os.path.join(home_abs, "AppData", "Local", "Temp"),
        os.environ.get("TEMP", ""),
        os.environ.get("TMP", ""),
    ]
    # Prefix blocks for OS/runtime/IDE internals
    prefix_blocks = [
        os.path.join(home_abs, ".gemini"),
        os.path.join(home_abs, ".memir-mcp"),
        os.path.join(home_abs, "AppData", "Roaming"),
        os.path.join(home_abs, "AppData", "LocalLow"),
    ]
    if os.name == "nt":
        prefix_blocks.extend(
            [
                os.environ.get("SystemRoot", r"C:\Windows"),
                os.environ.get("ProgramFiles", r"C:\Program Files"),
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                os.environ.get("ProgramData", r"C:\ProgramData"),
            ]
        )
    else:
        exact_blocks.extend(
            [
                "/tmp",
                "/private/tmp",
                "/var/tmp",
                "/private/var/tmp",
                "/var",
                "/private/var",
                os.environ.get("TMPDIR", ""),
            ]
        )
        prefix_blocks.extend(
            [
                "/etc",
                "/usr",
                "/proc",
                "/sys",
                "/System",
                "/Library",
                "/bin",
                "/sbin",
                "/var/log",
                "/var/run",
                "/var/lib",
                "/var/cache",
            ]
        )
    for blk in exact_blocks:
        if blk and norm == _norm(blk):
            return True
    for pref in prefix_blocks:
        if not pref:
            continue
        pn = _norm(pref)
        if pn and (norm == pn or norm.startswith(pn + os.sep)):
            return True
    return False


def extract_candidate_paths(text):
    """Extract filesystem path candidates from user text (quoted space-paths & file:// first)."""
    if not text:
        return []
    out = []
    seen = set()

    def _add(raw):
        cleaned = (raw or "").strip().rstrip(".,;:!?)]}>")
        if not cleaned:
            return
        if cleaned.startswith("file:///"):
            cleaned = unquote(cleaned[8:])
            if os.name != "nt" and not cleaned.startswith("/"):
                cleaned = "/" + cleaned
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)

    for rx in (_QUOTED_WIN_PATH_RE, _QUOTED_POSIX_PATH_RE):
        for m in rx.finditer(text):
            _add(m.group(1))
    for m in _FILE_URI_RE.finditer(text):
        _add("file:///" + m.group(1))
    # Mask quoted spans before running unquoted regex so `"D:\My Projects\app"` doesn't also emit `D:\My`
    masked = _QUOTED_WIN_PATH_RE.sub(" ", text)
    masked = _QUOTED_POSIX_PATH_RE.sub(" ", masked)
    for m in _UNQUOTED_ABS_PATH_RE.finditer(masked):
        _add(m.group(0))
    return out


def find_project_root(raw_path, require_marker=True, home=None):
    """Walk up from an existing file/dir to its nearest project root (rejecting non-project dirs)."""
    if not raw_path:
        return None
    cleaned = str(raw_path).strip().strip("\"'`")
    if cleaned.startswith("file:///"):
        cleaned = unquote(cleaned[8:])
        if os.name != "nt" and not cleaned.startswith("/"):
            cleaned = "/" + cleaned
    cleaned = cleaned.rstrip(".,;:!?)]}>")
    if not cleaned:
        return None
    try:
        p = os.path.abspath(cleaned)
    except OSError:
        return None
    if os.path.isfile(p):
        p = os.path.dirname(p)
    elif not os.path.isdir(p):
        return None
    if is_non_project_dir(p, home=home):
        return None
    cur = p
    for _ in range(10):
        if is_non_project_dir(cur, home=home):
            return None
        for marker in PROJECT_MARKERS:
            if os.path.exists(os.path.join(cur, marker)):
                return cur
        parent = os.path.dirname(cur)
        if not parent or parent == cur:
            break
        cur = parent
    if require_marker:
        return None
    return p


def _read_json_safe(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def entry_is_eager(entry):
    """Canonical check for whether an Antigravity `code-mode` MCP entry runs in Eager mode."""
    if not isinstance(entry, dict):
        return False
    tools = entry.get("tools")
    if isinstance(tools, dict):
        for meta in tools.values():
            if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                return True
    if entry.get("eager") is True or entry.get("eagerTools"):
        return True
    return False


def count_servers_and_eager(servers, exclude_code_mode=False):
    srv_count = 0
    eager_count = 0
    if not isinstance(servers, dict):
        return 0, 0
    for name, srv in servers.items():
        if not isinstance(srv, dict) or srv.get("disabled") is True:
            continue
        srv_count += 1
        if exclude_code_mode and name == "code-mode":
            continue
        tools = srv.get("tools")
        if isinstance(tools, dict):
            for meta in tools.values():
                if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                    eager_count += 1
    return srv_count, eager_count


def mcp_config_candidates(home=None):
    h = os.path.abspath(home if home else os.path.expanduser("~"))
    return [
        os.path.join(h, ".gemini", "antigravity", "mcp_config.json"),
        os.path.join(h, ".gemini", "config", "mcp_config.json"),
        os.path.join(h, ".antigravity", "mcp_config.json"),
        os.path.join(h, "AppData", "Roaming", "Antigravity", "User", "mcp.json"),
        os.path.join(h, "AppData", "Roaming", "Antigravity IDE", "User", "mcp.json"),
        os.path.join(h, "Library", "Application Support", "Antigravity", "User", "mcp.json"),
        os.path.join(h, ".config", "Antigravity", "User", "mcp.json"),
    ]


def read_codemode_mcp_state(home=None, config_override=None):
    """Inspect Antigravity global & plugin MCP configs using the canonical schema."""
    h = os.path.abspath(home if home else os.path.expanduser("~"))
    candidates = []
    override = (config_override or os.environ.get("CODEMODE_MCP_CONFIG") or "").strip()
    if override:
        candidates.append(override)
    else:
        candidates.extend(mcp_config_candidates(home=h))

    mode = "unknown"
    global_names = set()
    plugin_names = set()
    other_eager = 0
    found_path = None
    found_entry = None
    for p in candidates:
        if not os.path.isfile(p):
            continue
        data = _read_json_safe(p)
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        for sname, srv in servers.items():
            if not isinstance(srv, dict) or srv.get("disabled") is True:
                continue
            global_names.add(sname)
            if sname != "code-mode":
                tools = srv.get("tools")
                if isinstance(tools, dict):
                    for meta in tools.values():
                        if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                            other_eager += 1
        if "code-mode" in servers and isinstance(servers.get("code-mode"), dict) and found_entry is None:
            found_path = p
            found_entry = servers["code-mode"]
            mode = "eager" if entry_is_eager(found_entry) else "lazy"

    if not override:
        plugins_root = os.path.join(h, ".gemini", "config", "plugins")
        if os.path.isdir(plugins_root):
            try:
                for pname in sorted(os.listdir(plugins_root)):
                    pmcp = os.path.join(plugins_root, pname, "mcp_config.json")
                    if not os.path.isfile(pmcp):
                        continue
                    pdata = _read_json_safe(pmcp)
                    if not isinstance(pdata, dict):
                        continue
                    pservers = pdata.get("mcpServers")
                    if isinstance(pservers, dict):
                        for sname, srv in pservers.items():
                            if not isinstance(srv, dict) or srv.get("disabled") is True:
                                continue
                            plugin_names.add(sname)
                            if not (pname == "code-mode" and sname == "code-mode"):
                                tools = srv.get("tools")
                                if isinstance(tools, dict):
                                    for meta in tools.values():
                                        if isinstance(meta, dict) and meta.get("eager") is True and meta.get("enabled") is not False:
                                            other_eager += 1
            except OSError:
                pass

    all_unique = global_names | plugin_names
    return {
        "mode": mode,
        "server_count": len(all_unique),
        "global_servers": len(global_names),
        "plugin_servers": len(plugin_names - global_names),
        "other_eager": other_eager,
        "config_path": found_path,
        "entry": found_entry,
    }


def rust_binary_name():
    return "memir-rust.exe" if os.name == "nt" else "memir-rust"


def target_rust_binary(repo_root=None):
    root = repo_root or repo_root_from_module()
    return os.path.join(root, "rust_memir", "target", "release", rust_binary_name())


def installed_rust_binary(plugin_dir):
    return os.path.join(plugin_dir, rust_binary_name())


def rust_binary_freshness(repo_root=None, installed_bin=None):
    """Return freshness report comparing rust_memir/src/*.rs, Cargo.toml, target binary, and installed binary."""
    root = repo_root or repo_root_from_module()
    target_bin = target_rust_binary(root)
    rust_dir = os.path.join(root, "rust_memir")
    src_dir = os.path.join(rust_dir, "src")

    newest_src_mtime = 0.0
    newest_src_file = None
    for cand in [os.path.join(rust_dir, "Cargo.toml")]:
        if os.path.isfile(cand):
            mt = os.path.getmtime(cand)
            if mt > newest_src_mtime:
                newest_src_mtime = mt
                newest_src_file = cand
    if os.path.isdir(src_dir):
        for r, _, fns in os.walk(src_dir):
            for fn in fns:
                if fn.endswith(".rs"):
                    fp = os.path.join(r, fn)
                    mt = os.path.getmtime(fp)
                    if mt > newest_src_mtime:
                        newest_src_mtime = mt
                        newest_src_file = fp

    target_exists = os.path.isfile(target_bin)
    target_mtime = os.path.getmtime(target_bin) if target_exists else 0.0
    target_fresh = target_exists and (target_mtime + 1.0 >= newest_src_mtime)
    target_sha = sha256_file(target_bin) if target_exists else None

    inst_exists = bool(installed_bin and os.path.isfile(installed_bin))
    inst_sha = sha256_file(installed_bin) if inst_exists else None
    installed_synced = bool(target_sha and inst_sha and target_sha == inst_sha)

    return {
        "target_bin": target_bin,
        "target_exists": target_exists,
        "target_fresh": target_fresh,
        "newest_src_file": newest_src_file,
        "target_sha256": target_sha,
        "installed_bin": installed_bin,
        "installed_exists": inst_exists,
        "installed_sha256": inst_sha,
        "installed_synced": installed_synced,
    }


def copy_binary_lock_safe(src_bin, dst_bin):
    """Copy Rust binary to plugin dir; on Windows live-process lock, rename existing .exe aside first."""
    if not os.path.isfile(src_bin):
        return False, False, "source binary not found: %s" % src_bin
    dst_dir = os.path.dirname(dst_bin)
    os.makedirs(dst_dir, exist_ok=True)
    # Sweep any old unlocked .old.*.exe files left from prior hot-swaps
    base = os.path.basename(dst_bin)
    stem, ext = os.path.splitext(base)
    old_prefix = stem + ".old."
    try:
        for fn in os.listdir(dst_dir):
            if fn.startswith(old_prefix) and fn.endswith(ext):
                try:
                    os.remove(os.path.join(dst_dir, fn))
                except OSError:
                    pass
    except OSError:
        pass

    # Fast no-op when SHA-256 already matches
    src_sha = sha256_file(src_bin)
    if src_sha and sha256_file(dst_bin) == src_sha:
        return True, False, None

    tmp_dst = dst_bin + ".new.%d" % os.getpid()
    try:
        shutil.copy2(src_bin, tmp_dst)
        try:
            os.replace(tmp_dst, dst_bin)
            return True, False, None
        except OSError:
            # Windows denies overwriting a running .exe, but NTFS allows renaming it aside!
            backup = os.path.join(dst_dir, "%s.old.%d.%d%s" % (stem, os.getpid(), int(time.time()), ext))
            moved_existing = False
            if os.path.exists(dst_bin):
                os.replace(dst_bin, backup)
                moved_existing = True
            try:
                os.replace(tmp_dst, dst_bin)
            except OSError:
                if moved_existing and os.path.exists(backup) and not os.path.exists(dst_bin):
                    try:
                        os.replace(backup, dst_bin)
                    except OSError:
                        pass
                raise
            return True, True, None
    except OSError as exc:
        try:
            if os.path.exists(tmp_dst):
                os.remove(tmp_dst)
        except OSError:
            pass
        return False, False, str(exc)
