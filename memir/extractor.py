"""Tier-1 zero-dependency multi-language static extractor with thread-safe RAM mtime cache.

Supports:
- Python (.py): real ast.parse (classes, methods, functions, spans, calls, docstrings, routes, models, envs)
- JS / TS / MJS / CJS / JSX / TSX: lexical + brace-span extractor (classes, functions, routes, interfaces, UI, envs)
- SQL (.sql) & Prisma (.prisma): table/model schema extraction -> T lines
- OpenAPI (.yaml/.yml/.json): path/method extraction -> route lines
- Luau / Lua (.luau, .lua): module/function/method + call + require extraction
- Go / Rust / C / C++ / C# / Java (.go, .rs, .c, .h, .cpp, .hpp, .cs, .java)
"""
from __future__ import annotations

import ast
import collections
import hashlib
import json
import os
import re
import threading

if os.environ.get("CODEMODE_SANDBOX") == "1":
    subprocess = None
else:
    import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .syntax import (
    IREnv,
    IRFile,
    IRRoute,
    IRSymbol,
    IRTable,
    IRTableField,
    IRUI,
    telegraphic,
)

SKIP_DIRS = {
    ".git", ".hg", ".svn", ".ssh", ".gnupg", ".aws", ".kube",
    ".memir", ".codemode", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "node_modules", ".venv", "venv", "env",
    "dist", "build", "target", ".next", ".nuxt", ".turbo", ".cache", "coverage",
    "_audit_snapshot", "graphify-out",
}

CODE_EXT_LANG = {
    ".py": "python",
    ".js": "js", ".mjs": "js", ".cjs": "js", ".jsx": "jsx",
    ".ts": "ts", ".tsx": "tsx",
    ".luau": "luau", ".lua": "lua",
    ".go": "go",
    ".rs": "rust",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp",
    ".cs": "csharp", ".java": "java",
    ".sql": "sql", ".prisma": "prisma",
    ".gd": "gdscript",
    ".sh": "shell", ".ps1": "powershell",
}

DOC_CFG_EXTS = {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg"}
LOCKFILE_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "cargo.lock", "uv.lock", "composer.lock", "gemfile.lock",
}
MAX_FILE_BYTES = 512 * 1024

_PARSE_CACHE: Dict[str, Tuple[int, int, IRFile]] = {}
_CACHE_LOCK = threading.Lock()


def clear_parse_cache() -> None:
    with _CACHE_LOCK:
        _PARSE_CACHE.clear()


def _sha1_lines(lines: List[str]) -> str:
    norm = "\n".join(ln.rstrip() for ln in lines).strip()
    return hashlib.sha1(norm.encode("utf-8", "replace")).hexdigest()[:12]


def _sha1_text(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:12]


def discover_files(root: str) -> Tuple[List[str], int]:
    """Return (sorted list of relative code/schema paths, extra_docs_configs_count) respecting .gitignore."""
    root_abs = os.path.abspath(root)
    rel_candidates: List[str] = []
    used_git = False

    if subprocess is not None and os.path.exists(os.path.join(root_abs, ".git")):
        try:
            git_env = os.environ.copy()
            git_env["GIT_OPTIONAL_LOCKS"] = "0"
            proc = subprocess.run(
                ["git", "-c", "core.fsmonitor=false", "ls-files", "-co", "--exclude-standard", "-z"],
                cwd=root_abs,
                env=git_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=8,
            )
            if proc.returncode == 0:
                used_git = True
                for chunk in proc.stdout.split(b"\x00"):
                    if not chunk:
                        continue
                    rel = chunk.decode("utf-8", "replace").replace("\\", "/")
                    parts = rel.split("/")
                    if any(p in SKIP_DIRS for p in parts[:-1]):
                        continue
                    rel_candidates.append(rel)
        except Exception:
            used_git = False

    if not used_git:
        for dirpath, dirnames, filenames in os.walk(root_abs):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, root_abs).replace("\\", "/")
                rel_candidates.append(rel)

    from .cache import _has_git_component, is_sensitive_path

    root_real_norm = os.path.normcase(os.path.realpath(root_abs))
    dir_ok_cache: Dict[str, bool] = {}
    code_files: List[str] = []
    extra_docs = 0

    for rel in sorted(set(rel_candidates)):
        base = os.path.basename(rel).lower()
        if base in LOCKFILE_NAMES or base.endswith(".min.js") or base.endswith(".min.css") or base.endswith(".meta.json"):
            continue
        full = os.path.join(root_abs, rel)
        if is_sensitive_path(full):
            continue
        parent = os.path.dirname(full)
        p_ok = dir_ok_cache.get(parent)
        if p_ok is None:
            try:
                p_real = os.path.realpath(parent)
                p_real_norm = os.path.normcase(p_real)
                p_ok = (
                    os.path.commonpath([root_real_norm, p_real_norm]) == root_real_norm
                    and not _has_git_component(p_real)
                    and not is_sensitive_path(p_real)
                )
            except ValueError:
                p_ok = False
            dir_ok_cache[parent] = p_ok
        if not p_ok:
            continue
        if os.path.islink(full):
            try:
                real_f = os.path.realpath(full)
                real_f_norm = os.path.normcase(real_f)
                if (
                    os.path.commonpath([root_real_norm, real_f_norm]) != root_real_norm
                    or _has_git_component(real_f)
                    or is_sensitive_path(real_f)
                ):
                    continue
            except ValueError:
                continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        if st.st_size > MAX_FILE_BYTES or (st.st_size == 0 and base != "__init__.py"):
            continue
        _, ext = os.path.splitext(base)
        if ext in CODE_EXT_LANG:
            code_files.append(rel)
        elif ext in (".yaml", ".yml", ".json") and ("openapi" in base or "swagger" in base):
            code_files.append(rel)
        elif ext in DOC_CFG_EXTS:
            extra_docs += 1

    return code_files, extra_docs


# ---------------------------------------------------------------------------
# Python AST Extractor
# ---------------------------------------------------------------------------
_PY_ENV_RE = re.compile(r"""os\.(?:environ\.get|getenv)\(\s*["']([A-Z][A-Z0-9_]{1,})["']|os\.environ\[\s*["']([A-Z][A-Z0-9_]{1,})["']\s*\]""")
_PY_HTTP_DECORATOR_RE = re.compile(r"^(get|post|put|patch|delete|head|options|route)$", re.I)
_PY_PATH_LIT_RE = re.compile(r"""["'](/[A-Za-z0-9_/{}:.-]+)["']""")


def _py_dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _py_dotted_name(node.value)
        return (base + "." + node.attr) if base else node.attr
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "super":
        return "super"
    return ""


def _py_format_args(args: ast.arguments) -> str:
    out: List[str] = []
    for a in getattr(args, "posonlyargs", []):
        out.append(a.arg)
    for a in args.args:
        if a.arg not in ("self", "cls"):
            out.append(a.arg)
    if args.vararg:
        out.append("*" + args.vararg.arg)
    for a in args.kwonlyargs:
        out.append(a.arg)
    if args.kwarg:
        out.append("**" + args.kwarg.arg)
    return ",".join(out[:6]) + (",..." if len(out) > 6 else "")


def _py_scan_fn(node: ast.AST, name: str, need_hint: bool) -> Tuple[List[str], str]:
    """Single-pass scope-aware AST scan collecting unique outgoing calls + optional zero-token auto-hint."""
    calls: List[str] = []
    seen_calls = set()
    has_raise = False
    cues: List[str] = []
    queue = collections.deque(getattr(node, "body", ()))
    while queue:
        sub = queue.popleft()
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
            queue.extend(sub.decorator_list)
            queue.extend(sub.args.defaults)
            queue.extend(d for d in sub.args.kw_defaults if d is not None)
            continue
        if isinstance(sub, ast.ClassDef):
            queue.extend(sub.decorator_list)
            queue.extend(sub.bases)
            queue.extend(kw.value for kw in sub.keywords)
            continue
        if isinstance(sub, ast.Call):
            dn = _py_dotted_name(sub.func)
            if dn:
                if dn not in seen_calls:
                    seen_calls.add(dn)
                    calls.append(dn)
                if need_hint and len(cues) < 2:
                    low = dn.lower()
                    if any(k in low for k in ("open", "write_text", "replace", "json.dump")):
                        if "writes file" not in cues:
                            cues.append("writes file")
                    elif any(k in low for k in ("read_text", "json.load")):
                        if "reads file" not in cues:
                            cues.append("reads file")
                    elif any(k in low for k in ("urlopen", "request", "http")):
                        if "http call" not in cues:
                            cues.append("http call")
                    elif any(k in low for k in ("subprocess", "popen")):
                        if "runs subprocess" not in cues:
                            cues.append("runs subprocess")
        elif need_hint and not has_raise and isinstance(sub, ast.Raise):
            has_raise = True
        queue.extend(ast.iter_child_nodes(sub))

    if not need_hint:
        return calls, ""
    if has_raise and "validates/raises" not in cues:
        cues.insert(0, "validates/raises")
    if cues:
        return calls, ", ".join(cues[:2])
    parts = [p for p in name.lstrip("_").split("_") if p]
    return calls, (" ".join(parts[:4]) if len(parts) >= 2 else "")


_PY_TRY_STAR_CLS = getattr(ast, "TryStar", None)
_PY_MATCH_CLS = getattr(ast, "Match", None)
_PY_CTRL_TYPES = (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While) + (
    (_PY_TRY_STAR_CLS,) if _PY_TRY_STAR_CLS is not None else ()
)


def _py_iter_ctrl_blocks(node: ast.AST):
    if isinstance(node, _PY_CTRL_TYPES):
        body = getattr(node, "body", None)
        if body:
            yield body
        for handler in getattr(node, "handlers", ()):
            if handler.body:
                yield handler.body
        orelse = getattr(node, "orelse", None)
        if orelse:
            yield orelse
        finalbody = getattr(node, "finalbody", None)
        if finalbody:
            yield finalbody
    elif _PY_MATCH_CLS is not None and isinstance(node, _PY_MATCH_CLS):
        for case in getattr(node, "cases", ()):
            if case.body:
                yield case.body


def _py_has_methods_in_stmts(stmts) -> bool:
    for item in stmts:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return True
        for sub_block in _py_iter_ctrl_blocks(item):
            if _py_has_methods_in_stmts(sub_block):
                return True
    return False


def _extract_python(rel_path: str, text: str) -> IRFile:
    lines = text.splitlines()
    irf = IRFile(
        rel_path=rel_path,
        mod_key="",
        lang="python",
        file_sha1=_sha1_text(text),
        line_count=len(lines),
    )
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return _extract_generic_lexical(rel_path, text, "python")

    mod_doc = ast.get_docstring(tree) or ""
    if mod_doc:
        irf.file_summary = telegraphic(mod_doc, max_words=12)

    # Imports + alias map + __init__.py barrel re-exports (including conditional if/try blocks)
    is_pkg_init = os.path.basename(rel_path) == "__init__.py"

    def _walk_imports(stmts) -> None:
        for node in stmts:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    irf.imports.append(alias.name)
                    local_name = alias.asname or alias.name.split(".", 1)[0]
                    if local_name:
                        irf.import_aliases[local_name] = alias.name
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for alias in node.names:
                    full_imp = (mod + "." + alias.name).strip(".")
                    irf.imports.append(full_imp)
                    if alias.name != "*":
                        local_name = alias.asname or alias.name
                        if local_name:
                            irf.import_aliases[local_name] = full_imp
                if is_pkg_init:
                    if mod:
                        irf.reexports.append(mod)
                    else:
                        for alias in node.names:
                            if alias.name and alias.name != "*":
                                irf.reexports.append(alias.name)
            else:
                for sub_block in _py_iter_ctrl_blocks(node):
                    _walk_imports(sub_block)

    _walk_imports(tree.body)
    irf.sections = _extract_section_banners(lines, "python")

    # Env vars
    seen_env = set()
    for m in _PY_ENV_RE.finditer(text):
        v = m.group(1) or m.group(2)
        if v and v not in seen_env:
            seen_env.add(v)
            irf.envs.append(IREnv(name=v, required=bool(m.group(2)), rel_path=rel_path))

    # Top-level, conditional (if/try/with/for/while/match), and nested classes & functions
    def _walk_defs(stmts, prefix: str = "", cls_qual: Optional[str] = None, depth: int = 0) -> None:
        for node in stmts:
            if isinstance(node, ast.ClassDef):
                start = node.lineno
                end = getattr(node, "end_lineno", start)
                cdoc = ast.get_docstring(node) or ""
                base_list = [_py_dotted_name(b) for b in node.bases if _py_dotted_name(b)]
                bases = ",".join(base_list)
                qual = "%s.%s" % (prefix, node.name) if prefix else node.name
                irf.class_spans[qual] = (start, end)
                if base_list:
                    irf.class_bases[qual] = base_list
                body_lines = lines[start - 1:end]

                # Extract typed dataclass / model fields as T record
                if depth <= 1:
                    ann_fields: List[IRTableField] = []
                    is_model = any(
                        "dataclass" in _py_dotted_name(d).lower() for d in node.decorator_list
                    ) or any(
                        k in bases.lower() for k in ("basemodel", "model", "typeddict", "namedtuple")
                    )
                    for item in node.body:
                        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                            tstr = ast.unparse(item.annotation) if hasattr(ast, "unparse") else "any"
                            tstr = re.sub(r"\s+", "", tstr)[:24]
                            ann_fields.append(IRTableField(name=item.target.id, type_name=tstr))
                    if is_model and ann_fields:
                        irf.tables.append(IRTable(name=node.name, fields=ann_fields, rel_path=rel_path))

                if not _py_has_methods_in_stmts(node.body):
                    irf.symbols.append(IRSymbol(
                        sym_id="",
                        local_key=qual,
                        kind="cls",
                        name=node.name,
                        cls_name=cls_qual,
                        rel_path=rel_path,
                        start_line=start,
                        end_line=end,
                        bases=bases,
                        docstring=telegraphic(cdoc, max_words=12),
                        body_sha1=_sha1_lines(body_lines),
                    ))
                if depth < 4:
                    _walk_defs(node.body, prefix=qual, cls_qual=qual, depth=depth + 1)

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fstart = node.lineno
                fend = getattr(node, "end_lineno", fstart)
                fdoc = ast.get_docstring(node) or ""
                fcalls, fhint = _py_scan_fn(node, node.name, need_hint=not fdoc)
                qual = "%s.%s" % (prefix, node.name) if prefix else node.name
                sym = IRSymbol(
                    sym_id="",
                    local_key=qual,
                    kind="fn",
                    name=node.name,
                    cls_name=cls_qual,
                    rel_path=rel_path,
                    start_line=fstart,
                    end_line=fend,
                    args=_py_format_args(node.args),
                    docstring=telegraphic(fdoc, max_words=12),
                    auto_hint=fhint,
                    body_sha1=_sha1_lines(lines[fstart - 1:fend]),
                    raw_calls=fcalls,
                )
                irf.symbols.append(sym)
                _py_extract_routes_from_fn(node, qual, rel_path, lines, irf)
                if depth < 4:
                    _walk_defs(node.body, prefix=qual, cls_qual=None, depth=depth + 1)

            else:
                for sub_block in _py_iter_ctrl_blocks(node):
                    _walk_defs(sub_block, prefix=prefix, cls_qual=cls_qual, depth=depth)

    _walk_defs(tree.body)

    # AST call-site index (bare_name -> [(lineno, receiver_str)]) for O(1) warm callers & bare vs attr ranking
    call_sites: Dict[str, List[Tuple[int, str]]] = {}
    for sub in ast.walk(tree):
        if isinstance(sub, ast.Call):
            fn_node = sub.func
            if isinstance(fn_node, ast.Name):
                bname = fn_node.id
                recv = ""
                ln = getattr(fn_node, "lineno", sub.lineno)
            elif isinstance(fn_node, ast.Attribute):
                bname = fn_node.attr
                recv = _py_dotted_name(fn_node.value) or "."
                ln = getattr(fn_node, "end_lineno", None) or getattr(fn_node, "lineno", sub.lineno)
            else:
                continue
            call_sites.setdefault(bname, []).append((ln, recv))
    irf.call_sites = call_sites

    return irf


def _py_extract_routes_from_fn(fn: ast.AST, handler_key: str, rel_path: str, lines: List[str], irf: IRFile) -> None:
    fstart = fn.lineno
    fend = getattr(fn, "end_lineno", fstart)
    # 1. Decorator routes (@app.get("/tasks"))
    for dec in getattr(fn, "decorator_list", []):
        if isinstance(dec, ast.Call):
            dn = _py_dotted_name(dec.func)
            tail = dn.rsplit(".", 1)[-1]
            if _PY_HTTP_DECORATOR_RE.match(tail) and dec.args:
                if isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                    meth = "GET" if tail.lower() == "route" else tail.upper()
                    irf.routes.append(IRRoute(
                        method=meth,
                        path=dec.args[0].value,
                        rel_path=rel_path,
                        start_line=fstart,
                        end_line=fend,
                        handler=handler_key,
                    ))
    # 2. BaseHTTPRequestHandler do_GET / do_POST / do_PATCH / do_DELETE
    fname = getattr(fn, "name", "")
    if fname.startswith("do_") and fname[3:] in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        meth = fname[3:]
        body_txt = "\n".join(lines[fstart - 1:fend])
        seen_paths = set()
        for pm in _PY_PATH_LIT_RE.finditer(body_txt):
            p = pm.group(1)
            if p not in seen_paths and not p.startswith("/127.") and len(p) > 1:
                seen_paths.add(p)
                irf.routes.append(IRRoute(
                    method=meth,
                    path=p,
                    rel_path=rel_path,
                    start_line=fstart,
                    end_line=fend,
                    handler=handler_key,
                ))


# ---------------------------------------------------------------------------
# Lexical Multi-Language Extractors (JS/TS, Luau/Lua, SQL/Prisma, OpenAPI, C-like)
# ---------------------------------------------------------------------------
_CALL_TOKEN_RE = re.compile(r"\b([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)?)\s*\(")
_JS_IMPORT_RE = re.compile(r"""(?:import\s+.*?from\s+["']([^"']+)["']|require\(\s*["']([^"']+)["']\s*\))""")
_JS_IMPORT_CLAUSE_RE = re.compile(r"""^\s*import\s+(.+?)\s+from\s+["']([^"']+)["']""")
_JS_REQUIRE_ALIAS_RE = re.compile(r"""^\s*(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*require\(\s*["']([^"']+)["']\s*\)""")
_JS_REQUIRE_DESTRUCT_RE = re.compile(r"""^\s*(?:const|let|var)\s*\{([^}]+)\}\s*=\s*require\(\s*["']([^"']+)["']\s*\)""")
_JS_CJS_REEXPORT_RE = re.compile(r"""^\s*module\.exports\s*=\s*require\(\s*["']([^"']+)["']\s*\)""")
_JS_TEST_BLOCK_RE = re.compile(r"""^\s*(?:test|it)\s*\(\s*["'`]([^"'`]+)["'`]\s*,""")
_JS_REEXPORT_RE = re.compile(r"""^\s*export\s+(?:\*|\{[^}]*\})\s+from\s+["']([^"']+)["']""")
_JS_ENV_RE = re.compile(r"\bprocess\.env\.([A-Z][A-Z0-9_]+)\b")
_JS_CLASS_RE = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)(?:<[^>]*>)?(?:\s+extends\s+([A-Za-z_$][\w$]*))?")
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)(?:<[^>]*>)?\s*\(([^)]*)\)"
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)(?:\s*:\s*[^=]+|\s*)=\s*(?:async\s+)?(?:<[^>]*>\s*)?\(([^)]*)\)(?:\s*:\s*[^=]+|\s*)=>"
)
_JS_METHOD_RE = re.compile(
    r"^\s{2,}(?:(?:public|private|protected|readonly|override|static|async|get|set)\s+)*(#?[A-Za-z_$][\w$]*)(?:<[^>]*>)?\s*\(([^)]*)\)(?:\s*:\s*[^{]+|\s*)\{"
)
_JS_IFACE_RE = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?(?:interface\s+([A-Za-z_$][\w$]*)(?:<[^>]*>)?(?:\s+extends\s+[^{]+|\s*)|type\s+([A-Za-z_$][\w$]*)(?:<[^>]*>)?\s*=\s*)\{")
_JS_ROUTE_RE = re.compile(
    r"""(?:\.(get|post|put|patch|delete)\(\s*["'](/[^"']+)["']|method\s*===\s*["'](GET|POST|PUT|PATCH|DELETE)["'].*?["'](/[^"']+)["'])""",
    re.I,
)
_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "new", "typeof", "class", "else", "do", "elseif"}

_LUA_FUNC_RE = re.compile(
    r"^\s*(?:local\s+)?function\s+([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)?)\s*(?:<[^>]*>)?\s*\(([^)]*)\)"
)
_LUA_ASSIGN_FUNC_RE = re.compile(
    r"^\s*(?:local\s+)?([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)?)\s*=\s*function\s*(?:<[^>]*>)?\s*\(([^)]*)\)"
)
_LUA_TYPE_RE = re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_]\w*)(?:<[^>]*>)?\s*=\s*\{")
_LUA_REQ_ASSIGN_RE = re.compile(r"""^\s*(?:local\s+)?([A-Za-z_]\w*)\s*=\s*require\(\s*([^\n]+)\)""")
_LUA_REQ_RE = re.compile(r"""require\(\s*([^\n]+)\)""")
_LUA_CHILD_STR_RE = re.compile(r"""(?:WaitForChild|FindFirstChild)\(\s*["']([^"']+)["']\s*\)""")

_GO_IMPORT_LINE_RE = re.compile(r"""^\s*(?:([A-Za-z_]\w*|\.)\s+)?["']([^"']+)["']""")
_GO_FUNC_RE = re.compile(
    r"^\s*func\s+(?:\(\s*[A-Za-z_]\w*\s+\*?([A-Za-z_]\w*)(?:\[[^\]]+\])?\s*\)\s+)?([A-Za-z_]\w*)(?:\[[^\]]+\])?\s*\(([^)]*)\)"
)
_GO_STRUCT_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+struct\s*\{")

_RUST_USE_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([^;]+);")
_RUST_IMPL_RE = re.compile(
    r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+(?:[A-Za-z_][\w:<>]*\s+for\s+)?([A-Za-z_]\w*)(?:<[^>]*>)?[^{]*\{"
)
_RUST_FN_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?(?:extern\s+\"[^\"]+\"\s+)?fn\s+([A-Za-z_]\w*)(?:<[^>]*>)?\s*\(([^)]*)\)"
)
_RUST_STRUCT_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)(?:<[^>]*>)?\s*\{")

_SECTION_BANNER_RE = re.compile(
    r"^(?:--|#|//|/\*)\s*(?:[=\-*#~]{3,}\s+([^\n]+)|#?region\s+([^\n]+)|/\s+([^\n]+))$",
    re.I,
)

_CLIKE_FUNC_RE = re.compile(
    r"^\s*(?:(?:pub|public|private|protected|internal|sealed|partial|readonly|override|virtual|static|async|extern|unsafe|inline|constexpr|export)\s+)*"
    r"(?:func\s+(?:\([^)]+\)\s*)?|fn\s+|(?:[A-Za-z_][\w<>:*&\[\]?.,]*\s+))"
    r"([A-Za-z_]\w*)(?:<[^>]{1,80}>)?\s*\(([^)]*)\)"
    r"(?:\s*(?:->\s*[^{\n]{1,80}?|where\s+[^{\n]{1,120}?|:\s*(?:base|this)\s*\([^)]*\)))?\s*\{"
)

_CONTROL_FLOW_PREFIXES = (
    "if", "for", "foreach", "while", "switch", "catch", "lock", "using",
    "return", "throw", "else", "do", "elseif", "fixed", "checked", "unchecked",
)


def _collapse_nested_parens(sig: str) -> str:
    """Replace inner paren pairs (depth >= 2) with brackets so single-level `([^)]*)` regexes capture full param lists."""
    if sig.count("(") <= 1:
        return sig
    out: List[str] = []
    depth = 0
    for ch in sig:
        if ch == "(":
            depth += 1
            out.append("(" if depth == 1 else "[")
        elif ch == ")":
            out.append(")" if depth <= 1 else "]")
            if depth > 0:
                depth -= 1
        else:
            out.append(ch)
    return "".join(out)


def _join_signature_lines(
    lines: List[str],
    idx: int,
    max_lookahead: int = 12,
    need_brace: bool = False,
    need_arrow: bool = False,
) -> Tuple[str, int]:
    """Join multi-line function signatures (Prettier TS/React, rustfmt, gofmt, Luau --!strict, C# Allman) into one line."""
    first = lines[idx]
    if "(" not in first:
        return first, idx
    depth = first.count("(") - first.count(")")
    if depth <= 0 and (not need_brace or "{" in first) and (not need_arrow or "=>" in first):
        return _collapse_nested_parens(first), idx
    indent_len = len(first) - len(first.lstrip(" \t"))
    indent = first[:indent_len]
    parts = [first.strip()]
    end_idx = idx
    limit = min(len(lines), idx + max_lookahead)
    for j in range(idx + 1, limit):
        raw = lines[j].strip()
        if not raw or raw.startswith(("//", "--", "/*", "*", "#")):
            continue
        for ctok in (" //", " --"):
            cpos = raw.find(ctok)
            if cpos != -1:
                raw = raw[:cpos].rstrip()
        if not raw:
            continue
        parts.append(raw)
        end_idx = j
        depth += raw.count("(") - raw.count(")")
        if depth <= 0:
            if ";" in raw and not ("{" in raw):
                break
            if need_brace and "{" not in raw:
                # Allow 1-2 trailing lines for Allman `{` or `where` / return-type clauses
                continue
            if need_arrow and "=>" not in raw:
                continue
            break
    joined = indent + " ".join(parts)
    return _collapse_nested_parens(joined), end_idx


def _extract_section_banners(lines: List[str], lang: str = "") -> List[Tuple[int, str]]:
    """Detect explicit section banners (`-- === SECTION ===`, `# --- Title ---`, `// #region Foo`) in linear O(N) time."""
    out: List[Tuple[int, str]] = []
    for idx, ln in enumerate(lines):
        if len(out) >= 64:
            break
        s = ln.strip()
        if len(s) < 5 or s[0] not in ("-", "#", "/"):
            continue
        if s.endswith("*/"):
            s = s[:-2].rstrip()
        m = _SECTION_BANNER_RE.match(s)
        if not m:
            continue
        raw_title = (m.group(1) or m.group(2) or m.group(3) or "").strip(" =-*#~:/\t")
        if not raw_title or len(raw_title) < 2 or not any(ch.isalpha() for ch in raw_title):
            continue
        title = telegraphic(raw_title, max_words=8)[:48]
        if title and (not out or idx + 1 - out[-1][0] >= 3):
            out.append((idx + 1, title))
    return out


def _leading_doc_comment(lines: List[str], idx: int, lang: str = "") -> str:
    """Scan up to 4 lines immediately above idx for doc comments (language-aware)."""
    collected: List[str] = []
    j = idx - 1
    if lang in ("python", "shell", "powershell", "gdscript"):
        prefixes = ("#",)
    elif lang in ("luau", "lua"):
        prefixes = ("--", "---")
    else:
        prefixes = ("//", "///", "/**", "/*", "*")
    while j >= max(0, idx - 5):
        s = lines[j].strip()
        if not s:
            if collected:
                break
            j -= 1
            continue
        if s.startswith(prefixes):
            cleaned = re.sub(r"^[/#*\-\s]+", "", s).rstrip("*/ ").strip()
            if cleaned and not cleaned.startswith("@"):
                collected.append(cleaned)
            j -= 1
        else:
            break
    collected.reverse()
    return telegraphic(" ".join(collected), max_words=12)


def _find_brace_end(lines: List[str], start_idx: int) -> int:
    depth = 0
    opened = False
    for j in range(start_idx, len(lines)):
        ln = lines[j]
        scan_from = 0
        if j == start_idx:
            # Skip destructured parameter braces like `fn({ a, b }) {` by starting after `)` or `=>`
            rp = ln.rfind(")")
            if rp != -1:
                scan_from = rp + 1
        for ch in ln[scan_from:]:
            if ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return j + 1
    return min(len(lines), start_idx + 40)


def _extract_calls_from_lines(body_lines: List[str]) -> List[str]:
    """Fast single-pass C-level regex call extractor (supports dot and Luau colon calls)."""
    if not body_lines:
        return []
    code_only = [
        ln for ln in body_lines
        if ln and ln.lstrip()[:2] not in ("//", "--", "/*") and not ln.lstrip().startswith(("#", "*"))
    ]
    if not code_only:
        return []
    seen = set()
    calls: List[str] = []
    for tok in _CALL_TOKEN_RE.findall("\n".join(code_only)):
        norm = tok.replace(":", ".")
        if norm in seen:
            continue
        head = norm.split(".", 1)[0]
        if head not in _JS_KEYWORDS:
            seen.add(norm)
            calls.append(norm)
    return calls


_HTTP_CLIENT_CALL_RE = re.compile(r"\.(get|post|put|patch|delete)\s*\(\s*$", re.I)


def _augment_js_semantic_calls(
    body_lines: List[str],
    calls: List[str],
    irf_tables: List[IRTable],
    rel_path: str,
) -> List[str]:
    """Attach FE `/api/...` route edges and SQL table ops for zero-dep JS/TS fallback parity."""
    if not body_lines:
        return calls
    code_only = [
        ln for ln in body_lines
        if ln and ln.lstrip()[:2] not in ("//", "/*") and not ln.lstrip().startswith("*")
    ]
    if not code_only:
        return calls
    body_txt = "\n".join(code_only)
    has_api = "/api/" in body_txt
    up = body_txt.upper()
    has_sql = any(k in up for k in ("CREATE TABLE", "INSERT ", "UPDATE ", "DELETE FROM", "SELECT "))
    if not has_api and not has_sql:
        return calls

    from .ts_extractor import (
        _API_PATH_RE,
        _HTTP_METHOD_RE,
        _extract_sql_ops_from_text,
        _normalize_api_path,
    )

    seen = set(calls)

    def _add(tok: str) -> None:
        if tok and tok not in seen:
            seen.add(tok)
            calls.append(tok)

    if has_api:
        for m in _API_PATH_RE.finditer(body_txt):
            norm_p = _normalize_api_path(m.group(1))
            prefix = body_txt[max(0, m.start() - 40):m.start()]
            suffix = body_txt[m.end():min(len(body_txt), m.end() + 160)]
            meth = ""
            cm = _HTTP_CLIENT_CALL_RE.search(prefix)
            if cm:
                meth = cm.group(1).upper()
            else:
                mm = _HTTP_METHOD_RE.search(suffix)
                if mm:
                    meth = mm.group(1).upper()
            if meth:
                _add("@route:%s:%s" % (meth, norm_p))
            _add("@route:ANY:%s" % norm_p)

    if has_sql:
        tables_seen = {t.name for t in irf_tables}
        created, written, read_t = _extract_sql_ops_from_text(body_txt)
        for kind, names in (("create", created), ("write", written), ("read", read_t)):
            for tb in names:
                _add("@sql:%s:%s" % (kind, tb))
                if tb not in tables_seen:
                    tables_seen.add(tb)
                    irf_tables.append(IRTable(name=tb, fields=[], rel_path=rel_path))

    return calls


def _strip_balanced_angles(sig: str) -> str:
    """Collapse balanced TS generic `<...>` segments (skipping `=>`, `<=`) in O(N) so regexes match nested generics."""
    if "<" not in sig:
        return sig
    out: List[str] = []
    i = 0
    n = len(sig)
    depth = 0
    while i < n:
        ch = sig[i]
        if ch == "=" and i + 1 < n and sig[i + 1] == ">":
            if depth == 0:
                out.append("=>")
            i += 2
            continue
        if ch == "<":
            if depth == 0 and i + 1 < n and sig[i + 1] == "=":
                out.append("<=")
                i += 2
                continue
            depth += 1
            i += 1
            continue
        if ch == ">":
            if depth > 0:
                depth -= 1
                i += 1
                continue
        if depth == 0:
            out.append(ch)
        i += 1
    return "".join(out) if depth == 0 else sig


_JS_REGEX_PREV_CHARS = frozenset("=(,:!?&|[{;~+-*%^<>")
_JS_TOP_DECL_START_RE = re.compile(
    r"^(?:export\s+|import\s+|declare\s+|abstract\s+|async\s+|"
    r"class\s+|interface\s+|type\s+|enum\s+|namespace\s+|"
    r"function\b|const\s+|let\s+|var\s+)"
)
_JS_CONT_END_RE = re.compile(r"(?:=>|&&|\|\||\?\?|[=,|&?:(\[<+\-*/])$")
_JS_CONT_START_RE = re.compile(r"^(?:[|&?:.)}\]]|&&|\|\||\?\?|as\b|extends\b)")
_JS_LOCAL_EXPORT_ALIAS_RE = re.compile(r"^\s*export\s*\{([^}]+)\}\s*;?\s*$")


def _js_strip_line_code(line: str, in_block_comment: bool, tpl_stack: Optional[List[int]] = None) -> Tuple[str, bool, List[int]]:
    """Strip comments, strings, multi-line template literals, and simple regex literals from one JS/TS line (O(N))."""
    if tpl_stack is None:
        tpl_stack = []
    out: List[str] = []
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


def _find_js_end(lines: List[str], start_idx: int, is_arrow: bool = False, max_header_lines: int = 20) -> Tuple[int, bool]:
    """Comment/string/generic-aware JS/TS end-line finder returning (end_line_1based, has_brace_body)."""
    n_lines = len(lines)
    start_line = lines[start_idx]
    start_indent = len(start_line) - len(start_line.lstrip(" \t"))
    in_block_comment = False
    tpl_stack: List[int] = []
    brace = 0
    paren = 0
    bracket = 0
    angle = 0
    seen_open = False
    seen_assign = not is_arrow
    seen_arrow = not is_arrow
    arrow_expr_mode = False
    last_code_line = start_idx + 1
    prev_ended_cont = False
    limit_open = min(n_lines, start_idx + max_header_lines)

    for i in range(start_idx, n_lines):
        raw = lines[i]
        raw_strip = raw.strip()
        indent = len(raw) - len(raw.lstrip(" \t"))

        if i > start_idx and not tpl_stack:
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
                    not is_arrow
                    and indent <= start_indent
                    and not prev_ended_cont
                    and not raw_strip.startswith(("{", "extends ", "implements ", "where ", ")", "]", ">"))
                ):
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
                elif not is_arrow:
                    if paren == 0 and bracket == 0 and angle == 0:
                        brace += 1
                        seen_open = True
                else:
                    if seen_arrow and not arrow_expr_mode and paren == 0 and bracket == 0 and angle == 0:
                        brace += 1
                        seen_open = True
                    elif arrow_expr_mode:
                        brace += 1
            elif ch == "}":
                if brace > 0:
                    brace -= 1
                    if seen_open and brace == 0:
                        rem = code[k + 1 :].lstrip()
                        if rem.startswith("{"):
                            seen_open = False
                        else:
                            return i + 1, True
            elif ch == ";" and not seen_open and brace == 0 and paren == 0 and bracket == 0 and angle == 0:
                if not is_arrow or seen_arrow:
                    return i + 1, False
            k += 1

        if is_arrow and seen_arrow and not seen_open and not arrow_expr_mode:
            if not cs.endswith("=>"):
                arrow_expr_mode = True

        prev_ended_cont = bool(_JS_CONT_END_RE.search(cs))
        if not seen_open and not arrow_expr_mode and i >= limit_open - 1 and paren == 0 and bracket == 0 and angle == 0 and not prev_ended_cont:
            return last_code_line, False

    return (n_lines if seen_open else last_code_line), seen_open


def _match_js_typed_arrow(sig: str, class_field: bool = False) -> Optional[Tuple[str, str]]:
    """Linear-time matcher for TS typed/generic arrow decls like `export const f: (a) => B = <T>(x) =>`."""
    if class_field:
        m = re.match(
            r"^\s+(?:(?:public|private|protected|readonly|override|static)\s+)*(#?[A-Za-z_$][\w$]*)\s*(?:\??\s*:|=)",
            sig,
        )
        if not m:
            return None
        name = m.group(1)
        if name in _JS_KEYWORDS:
            return None
        scan_start = m.end(1)
    else:
        m = re.match(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b", sig)
        if not m:
            return None
        name = m.group(1)
        scan_start = m.end()
    # Find assignment '=' at bracket/paren/brace/angle depth 0 (skipping '=>')
    paren = bracket = brace = angle = 0
    rhs = None
    i = scan_start
    n = len(sig)
    while i < n:
        ch = sig[i]
        if ch == "=" and i + 1 < n and sig[i + 1] == ">":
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
            if i + 1 < n and sig[i + 1] == "=":
                i += 2
                continue
            angle += 1
        elif ch == ">":
            if angle > 0:
                angle -= 1
        elif ch == "=" and paren == 0 and bracket == 0 and brace == 0 and angle == 0:
            nxt = sig[i + 1] if i + 1 < n else ""
            prev = sig[i - 1] if i > 0 else ""
            if nxt != "=" and prev not in ("!", "<", ">"):
                rhs = sig[i + 1 :].lstrip()
                break
        i += 1
    if not rhs or "=>" not in rhs:
        return None
    s = rhs
    if s.startswith("async") and len(s) > 5 and (s[5].isspace() or s[5] in ("<", "(")):
        s = s[5:].lstrip()
    s = _strip_balanced_angles(s).lstrip()
    if s.startswith("("):
        d = 0
        end_p = -1
        for k, ch in enumerate(s):
            if ch == "(":
                d += 1
            elif ch == ")":
                d -= 1
                if d == 0:
                    end_p = k
                    break
        if end_p != -1 and "=>" in s[end_p + 1 :]:
            return name, s[1:end_p].strip()
    m1 = re.match(r"^([A-Za-z_$][\w$]*)\s*=>", s)
    if m1:
        return name, m1.group(1)
    return None


def _extract_js_ts(rel_path: str, text: str, lang: str) -> IRFile:
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang=lang, file_sha1=_sha1_text(text), line_count=len(lines))

    # Top comment as file summary
    if lines and lines[0].lstrip().startswith(("//", "/*")):
        irf.file_summary = _leading_doc_comment(lines, min(3, len(lines)), lang=lang)

    for m in _JS_IMPORT_RE.finditer(text):
        imp = m.group(1) or m.group(2)
        if imp:
            irf.imports.append(imp)
    for ln in lines:
        im_c = _JS_IMPORT_CLAUSE_RE.match(ln)
        if im_c:
            clause, src = im_c.group(1).strip(), im_c.group(2).strip()
            if clause.startswith("* as "):
                al_parts = clause[5:].strip().split()
                al = al_parts[0] if al_parts else ""
                if al:
                    irf.import_aliases[al] = src
            else:
                if "{" in clause:
                    before, rest = clause.split("{", 1)
                    default_al = before.strip().rstrip(",").strip()
                    if default_al and default_al.isidentifier():
                        irf.import_aliases[default_al] = src
                    named = rest.split("}", 1)[0]
                    for part in named.split(","):
                        p = part.strip()
                        if not p:
                            continue
                        if " as " in p:
                            orig, al = [x.strip() for x in p.split(" as ", 1)]
                            if al.isidentifier():
                                irf.import_aliases[al] = "%s::%s" % (src, orig)
                        elif p.isidentifier():
                            irf.import_aliases[p] = "%s::%s" % (src, p)
                elif clause.isidentifier():
                    irf.import_aliases[clause] = src
        else:
            req_m = _JS_REQUIRE_ALIAS_RE.match(ln)
            if req_m:
                irf.import_aliases[req_m.group(1)] = req_m.group(2).strip()
            else:
                req_d = _JS_REQUIRE_DESTRUCT_RE.match(ln)
                if req_d:
                    src = req_d.group(2).strip()
                    for part in req_d.group(1).split(","):
                        p = part.strip()
                        if not p:
                            continue
                        if ":" in p:
                            orig, al = [x.strip() for x in p.split(":", 1)]
                            if al.isidentifier():
                                irf.import_aliases[al] = "%s::%s" % (src, orig)
                        elif p.isidentifier():
                            irf.import_aliases[p] = "%s::%s" % (src, p)
        rx = _JS_REEXPORT_RE.match(ln)
        if rx:
            irf.reexports.append(rx.group(1).strip())
        else:
            crx = _JS_CJS_REEXPORT_RE.match(ln)
            if crx:
                irf.reexports.append(crx.group(1).strip())
    irf.sections = _extract_section_banners(lines, lang)
    seen_env = set()
    for m in _JS_ENV_RE.finditer(text):
        v = m.group(1)
        if v not in seen_env:
            seen_env.add(v)
            irf.envs.append(IREnv(name=v, required=False, rel_path=rel_path))

    cur_class: Optional[str] = None
    cur_class_end = -1
    cur_class_body_start = -1
    cur_class_indent = -1
    cur_member_end = -1
    in_block_comment = False

    for idx, ln in enumerate(lines):
        lineno = idx + 1
        if cur_class and lineno > cur_class_end:
            cur_class = None
            cur_class_end = -1
            cur_class_body_start = -1
            cur_class_indent = -1
            cur_member_end = -1

        s_trim = ln.strip()
        if in_block_comment:
            end_c = s_trim.find("*/")
            if end_c == -1:
                continue
            in_block_comment = False
            s_trim = s_trim[end_c + 2 :].strip()
            if not s_trim:
                continue
        if not s_trim or s_trim.startswith("//"):
            continue
        if s_trim.startswith("/*"):
            end_c = s_trim.find("*/", 2)
            if end_c == -1:
                in_block_comment = True
                continue
            s_trim = s_trim[end_c + 2 :].strip()
            if not s_trim:
                continue

        # Route detection (Express or node:http)
        rm = _JS_ROUTE_RE.search(ln)
        if rm:
            meth = (rm.group(1) or rm.group(3) or "GET").upper()
            rpath = rm.group(2) or rm.group(4) or "/"
            rend, _ = _find_js_end(lines, idx, is_arrow=False)
            handler_label = "%s %s" % (meth, rpath)
            irf.routes.append(IRRoute(method=meth, path=rpath, rel_path=rel_path, start_line=lineno, end_line=rend, handler=handler_label))
            rcalls = _extract_calls_from_lines(lines[idx:rend])
            _augment_js_semantic_calls(lines[idx:rend], rcalls, irf.tables, rel_path)
            safe_path = rpath.replace(":", "$")
            irf.symbols.append(IRSymbol(
                sym_id="",
                local_key="route_%s_%s" % (meth, safe_path),
                kind="fn",
                name=handler_label,
                cls_name=None,
                rel_path=rel_path,
                start_line=lineno,
                end_line=rend,
                args=rpath[:48],
                body_sha1=_sha1_lines(lines[idx:rend]),
                raw_calls=rcalls,
            ))

        # Test blocks in JS/TS test files (`test('...', () => { ... })`)
        if not cur_class:
            tm = _JS_TEST_BLOCK_RE.match(ln)
            if tm:
                label = tm.group(1).strip()
                tend, _ = _find_js_end(lines, idx, is_arrow=False)
                slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_").lower()[:36] or "case"
                tname = "test_%s" % slug
                irf.symbols.append(IRSymbol(
                    sym_id="",
                    local_key="%s_L%d" % (tname, lineno),
                    kind="fn",
                    name=tname,
                    cls_name=None,
                    rel_path=rel_path,
                    start_line=lineno,
                    end_line=tend,
                    args=label[:48],
                    body_sha1=_sha1_lines(lines[idx:tend]),
                    raw_calls=_extract_calls_from_lines(lines[idx:tend]),
                ))
                continue

        # TypeScript interface / object type -> T
        if not cur_class:
            im = _JS_IFACE_RE.match(ln)
            if im:
                iname = im.group(1) or im.group(2)
                iend, _ = _find_js_end(lines, idx, is_arrow=False)
                flds: List[IRTableField] = []
                for fln in lines[idx + 1:iend - 1]:
                    fm = re.match(r"^\s*(?:readonly\s+)?([A-Za-z_]\w*)\??\s*:\s*([^;,]+)", fln)
                    if fm:
                        flds.append(IRTableField(name=fm.group(1), type_name=fm.group(2).strip()[:24]))
                if flds:
                    irf.tables.append(IRTable(name=iname, fields=flds, rel_path=rel_path))
                continue

            cm = _JS_CLASS_RE.match(_strip_balanced_angles(ln))
            if cm:
                cur_class = cm.group(1)
                cur_class_end, has_body = _find_js_end(lines, idx, is_arrow=False)
                cur_class_indent = len(ln) - len(ln.lstrip(" \t"))
                cur_member_end = -1
                irf.class_spans[cur_class] = (lineno, cur_class_end)
                base_name = cm.group(2)
                if not base_name:
                    # Multi-line generic class header: look ahead for `extends Base` before body `{`
                    for j in range(idx + 1, min(len(lines), idx + 12)):
                        ext_m = re.search(r"\bextends\s+([A-Za-z_$][\w$]*)", _strip_balanced_angles(lines[j]))
                        if ext_m:
                            base_name = ext_m.group(1)
                            break
                        if "{" in lines[j] and ">" in lines[j]:
                            break
                if base_name:
                    irf.class_bases[cur_class] = [base_name]
                # Locate body opening `{` past multi-line `<...>` generics
                ang = 0
                bc = False
                ts_cls: List[int] = []
                body_ln = lineno
                for j in range(idx, min(len(lines), cur_class_end)):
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
                cur_class_body_start = body_ln if has_body else cur_class_end
                if not has_body:
                    cur_class = None
                continue

            # Local `export { Hono as HonoBase }` alias
            ma = _JS_LOCAL_EXPORT_ALIAS_RE.match(ln)
            if ma and " from " not in ln:
                for part in ma.group(1).split(","):
                    p = part.strip()
                    if " as " in p:
                        orig, al = [x.strip() for x in p.split(" as ", 1)]
                        if orig in irf.class_spans and al and al not in irf.class_spans:
                            irf.class_spans[al] = irf.class_spans[orig]
                continue

            clean_ln = _strip_balanced_angles(ln)
            fm_fn = _JS_FUNC_RE.match(clean_ln)
            fm_arr = None if fm_fn else _JS_ARROW_RE.match(clean_ln)
            fm = fm_fn or fm_arr
            typed_arrow = None if fm else (_match_js_typed_arrow(ln) if ("=>" in ln and "=" in ln) else None)
            is_arrow_decl = bool(fm_arr or typed_arrow)
            sig_end = idx
            if not fm and not typed_arrow and ("(" in ln or "<" in ln or "=" in ln):
                ls = ln.lstrip()
                if "function " in ln or ls.startswith(("export ", "const ", "let ", "var ", "async ")):
                    want_arrow = "function " not in ln
                    # Join multi-line header tracking paren depth so destructured param objects `{ a }: { a: T }` don't break early
                    cand_parts = [ls]
                    p_depth = ls.count("(") - ls.count(")")
                    sig_end = idx
                    for j in range(idx + 1, min(len(lines), idx + 16)):
                        rj = lines[j].strip()
                        if not rj or rj.startswith(("//", "/*", "*")):
                            continue
                        cand_parts.append(rj)
                        p_depth += rj.count("(") - rj.count(")")
                        sig_end = j
                        if p_depth <= 0:
                            if want_arrow and "=>" in rj:
                                break
                            if not want_arrow and ("{" in rj or rj.endswith(";")):
                                break
                    cand_ln = _collapse_nested_parens(" ".join(cand_parts))
                    clean_cand = _strip_balanced_angles(cand_ln)
                    fm_fn = _JS_FUNC_RE.match(clean_cand)
                    fm_arr = None if fm_fn else _JS_ARROW_RE.match(clean_cand)
                    fm = fm_fn or fm_arr
                    if not fm and "=>" in cand_ln and "=" in cand_ln:
                        typed_arrow = _match_js_typed_arrow(cand_ln)
                    is_arrow_decl = bool(fm_arr or typed_arrow)
            if fm or typed_arrow:
                if fm:
                    fname = fm.group(1)
                    fargs = fm.group(2).strip()
                else:
                    fname, fargs = typed_arrow
                fend, _ = _find_js_end(lines, idx, is_arrow=is_arrow_decl)
                body = lines[idx:fend]
                doc = _leading_doc_comment(lines, idx, lang=lang)
                call_lines = list(lines[sig_end + 1:fend])
                sig_ln = lines[sig_end] if sig_end < len(lines) else ""
                if "=>" in sig_ln:
                    tail = sig_ln.split("=>", 1)[1].strip()
                    if tail and tail != "{":
                        call_lines.insert(0, tail)
                elif "{" in sig_ln:
                    tail = sig_ln.split("{", 1)[1].strip()
                    if tail:
                        call_lines.insert(0, tail)
                calls = _extract_calls_from_lines(call_lines)
                _augment_js_semantic_calls(call_lines, calls, irf.tables, rel_path)
                if lang in ("jsx", "tsx") and fname[0].isupper() and ("<" in "\n".join(body) and "/>" in "\n".join(body)):
                    irf.uis.append(IRUI(name=fname, props=fargs[:40], intent=doc, rel_path=rel_path))
                irf.symbols.append(IRSymbol(
                    sym_id="",
                    local_key=fname,
                    kind="fn",
                    name=fname,
                    cls_name=None,
                    rel_path=rel_path,
                    start_line=lineno,
                    end_line=fend,
                    args=fargs[:48],
                    docstring=doc,
                    body_sha1=_sha1_lines(body),
                    raw_calls=calls,
                ))
                continue

        if cur_class:
            if lineno <= cur_class_body_start or lineno <= cur_member_end:
                continue
            indent_len = len(ln) - len(ln.lstrip(" \t"))
            if indent_len <= cur_class_indent:
                continue
            mm = _JS_METHOD_RE.match(_strip_balanced_angles(ln))
            msig_end = idx
            arrow_member = None
            if not mm and ("(" in ln or "<" in ln or "=" in ln or ":" in ln):
                ls = ln.lstrip()
                head_toks = re.split(r"[<(:\s=]", ls, maxsplit=1)
                first_tok = head_toks[0] if head_toks else ""
                if first_tok and first_tok not in _CONTROL_FLOW_PREFIXES and not ls.endswith(";"):
                    # Try multi-line method signature (handles generic `route<\n ... \n>(...) {`)
                    if "(" in ln or "<" in ln:
                        cand_parts = [ln.rstrip()]
                        p_depth = ln.count("(") - ln.count(")")
                        msig_end = idx
                        for j in range(idx + 1, min(len(lines), min(cur_class_end, idx + 16))):
                            rj = lines[j].strip()
                            if not rj or rj.startswith(("//", "/*", "*")):
                                continue
                            cand_parts.append(rj)
                            p_depth += rj.count("(") - rj.count(")")
                            msig_end = j
                            if p_depth <= 0 and ("{" in rj or rj.endswith(";")):
                                break
                        cand_ln = _collapse_nested_parens(" ".join(cand_parts))
                        mm = _JS_METHOD_RE.match(_strip_balanced_angles(cand_ln))
                    if not mm and ("=" in ln or ":" in ln):
                        arrow_member = _match_js_typed_arrow(ln, class_field=True)
                        if not arrow_member:
                            cand_parts = [ln.rstrip()]
                            msig_end = idx
                            for j in range(idx + 1, min(len(lines), min(cur_class_end, idx + 12))):
                                raw_j = lines[j]
                                rj = raw_j.strip()
                                if not rj:
                                    break
                                if rj.startswith(("//", "/*", "*")):
                                    continue
                                ind_j = len(raw_j) - len(raw_j.lstrip(" \t"))
                                if ind_j <= indent_len and not rj.startswith((")", "}", "]", ">", "=>", "=")):
                                    break
                                cand_parts.append(rj)
                                msig_end = j
                                if "=>" in rj and ("{" in rj or rj.endswith("=>")):
                                    break
                                if rj.endswith(";"):
                                    break
                            cand_ln = " ".join(cand_parts)
                            if "=>" in cand_ln and "=" in cand_ln:
                                arrow_member = _match_js_typed_arrow(cand_ln, class_field=True)
            if mm or arrow_member:
                if mm:
                    mname = mm.group(1)
                    if mname in _JS_KEYWORDS:
                        continue
                    margs = mm.group(2).strip()
                    mend, has_body = _find_js_end(lines, idx, is_arrow=False)
                    if not has_body:
                        continue
                else:
                    mname, margs = arrow_member
                    mend, _ = _find_js_end(lines, idx, is_arrow=True)
                cur_member_end = mend
                body = lines[idx:mend]
                doc = _leading_doc_comment(lines, idx, lang=lang)
                call_lines = list(lines[msig_end + 1:mend])
                sig_ln = lines[msig_end] if msig_end < len(lines) else ""
                if "{" in sig_ln:
                    tail = sig_ln.split("{", 1)[1].strip()
                    if tail:
                        call_lines.insert(0, tail)
                elif "=>" in sig_ln:
                    tail = sig_ln.split("=>", 1)[1].strip()
                    if tail:
                        call_lines.insert(0, tail)
                calls = _extract_calls_from_lines(call_lines)
                _augment_js_semantic_calls(call_lines, calls, irf.tables, rel_path)
                irf.symbols.append(IRSymbol(
                    sym_id="",
                    local_key="%s.%s" % (cur_class, mname),
                    kind="fn",
                    name=mname,
                    cls_name=cur_class,
                    rel_path=rel_path,
                    start_line=lineno,
                    end_line=mend,
                    args=margs[:48],
                    docstring=doc,
                    body_sha1=_sha1_lines(body),
                    raw_calls=calls,
                ))

    return irf


def _parse_lua_require_target(raw_expr: str) -> str:
    """Normalize Roblox dot-path / WaitForChild / string require expressions to a clean module token."""
    expr = raw_expr.strip()
    if len(expr) >= 2 and expr[0] in ("'", '"') and expr[-1] == expr[0]:
        return expr[1:-1].strip()
    child_hits = _LUA_CHILD_STR_RE.findall(expr)
    if child_hits:
        return child_hits[-1]
    # Dot-path e.g. ReplicatedStorage.Shared.Services.CombatService -> tail CombatService
    cleaned = re.sub(r"\s+", "", expr).rstrip(")")
    parts = [p for p in re.split(r"[.:/]", cleaned) if p and p not in ("script", "Parent", "game")]
    return parts[-1] if parts else expr


_LUA_BLOCK_TOK_RE = re.compile(
    r"\b(?:function|if|elseif|then|else|for|while|do|repeat|until|end)\b|[=(),{}+*/;<>~]|\.\."
)
_LUA_EXPR_PREV_TOKS = frozenset({"=", "(", ",", "{", "+", "*", "/", "<", ">", "~", "..", "return", "and", "or", "not"})


def _strip_lua_line_code(raw: str, in_long_comment: bool, in_long_str: bool) -> Tuple[str, bool, bool]:
    """Strip Lua/Luau comments (`--`, `--[[...]]`) and strings (`'...'`, `\"...\"`, `` `...` ``, `[[...]]`) in O(N)."""
    out: List[str] = []
    i = 0
    n = len(raw)
    quote = ""
    while i < n:
        if in_long_comment:
            end_pos = raw.find("]]", i)
            if end_pos == -1:
                return "".join(out), True, False
            in_long_comment = False
            i = end_pos + 2
            out.append(" ")
            continue
        if in_long_str:
            end_pos = raw.find("]]", i)
            if end_pos == -1:
                return "".join(out), False, True
            in_long_str = False
            i = end_pos + 2
            out.append(" ")
            continue
        ch = raw[i]
        if quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = ""
                out.append(" ")
            i += 1
            continue
        if ch == "-" and i + 1 < n and raw[i + 1] == "-":
            if i + 3 < n and raw[i + 2] == "[" and raw[i + 3] == "[":
                in_long_comment = True
                i += 4
                continue
            break
        if ch == "[" and i + 1 < n and raw[i + 1] == "[":
            in_long_str = True
            i += 2
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), in_long_comment, in_long_str


def _find_lua_func_end(lines: List[str], start_idx: int) -> int:
    """Find matching `end` line (1-based inclusive) for a Lua/Luau function handling nested `function`/`if`/`for`/`while`/`repeat` and Luau `if`-expressions."""
    depth = 0
    in_lc = False
    in_ls = False
    n_lines = len(lines)
    decl_ln = lines[start_idx]
    decl_indent = len(decl_ln) - len(decl_ln.lstrip(" \t"))
    expect_loop_do = False

    for j in range(start_idx, n_lines):
        clean, in_lc, in_ls = _strip_lua_line_code(lines[j], in_lc, in_ls)
        if not clean.strip():
            continue
        # On the opening line, skip everything before the first `function` keyword (handles `M.Foo = function(...)`)
        scan_txt = clean
        if j == start_idx:
            m_fn = re.search(r"\bfunction\b", clean)
            if m_fn:
                scan_txt = clean[m_fn.start():]
        # Tokenize keywords & punctuation to distinguish statement `if` from Luau expression `x = if c then a else b`
        prev_tok: Optional[str] = None
        for tok in _LUA_BLOCK_TOK_RE.findall(scan_txt):
            if tok == "function":
                depth += 1
            elif tok in ("for", "while"):
                expect_loop_do = True
            elif tok == "do":
                depth += 1
                expect_loop_do = False
            elif tok == "repeat":
                depth += 1
            elif tok == "until":
                depth = max(0, depth - 1)
            elif tok == "if":
                # Statement `if` begins a line or follows `;`, `do`, `then`, `else` (NOT `=`, `(`, `,`, `{`, operators)
                if prev_tok is None or prev_tok in (";", "do", "then", "else"):
                    # Also check raw code before this `if` on the line for `return if ...` or `local x = if ...`
                    stripped_s = scan_txt.lstrip()
                    if prev_tok is not None or stripped_s.startswith("if ") or stripped_s.startswith("if(") or stripped_s == "if":
                        depth += 1
            elif tok == "end":
                depth -= 1
                if depth <= 0:
                    return j + 1
            prev_tok = tok
        # Safety fallback: if a malformed snippet drifted depth slightly and we see a column-matched `end` while depth == 1
        if j > start_idx and depth == 1:
            s_j = clean.strip()
            if s_j == "end" or s_j.startswith("end ") or s_j.startswith("end)") or s_j.startswith("end,"):
                ind_j = len(lines[j]) - len(lines[j].lstrip(" \t"))
                if ind_j <= decl_indent:
                    return j + 1
    return min(n_lines, start_idx + 120)


def _extract_lua(rel_path: str, text: str, lang: str) -> IRFile:
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang=lang, file_sha1=_sha1_text(text), line_count=len(lines))
    if lines and lines[0].lstrip().startswith("--"):
        irf.file_summary = _leading_doc_comment(lines, min(3, len(lines)), lang=lang)
    irf.sections = _extract_section_banners(lines, lang)

    seen_imp = set()
    is_barrel = os.path.basename(rel_path).lower() in ("init.luau", "init.lua")
    for ln in lines:
        ma = _LUA_REQ_ASSIGN_RE.match(ln)
        if ma:
            al, raw_req = ma.group(1), ma.group(2).strip()
            mod_tok = _parse_lua_require_target(raw_req)
            if mod_tok:
                irf.import_aliases[al] = mod_tok
                if mod_tok not in seen_imp:
                    seen_imp.add(mod_tok)
                    irf.imports.append(mod_tok)
                if is_barrel:
                    irf.reexports.append(mod_tok)
    for m in _LUA_REQ_RE.finditer(text):
        raw_req = m.group(1).strip()
        mod_tok = _parse_lua_require_target(raw_req)
        if mod_tok and mod_tok not in seen_imp:
            seen_imp.add(mod_tok)
            irf.imports.append(mod_tok)
            if is_barrel:
                irf.reexports.append(mod_tok)

    # Extract Luau `export type Foo = { field: Type, ... }` records
    for idx, ln in enumerate(lines):
        tm = _LUA_TYPE_RE.match(ln)
        if tm:
            tname = tm.group(1)
            tend = _find_brace_end(lines, idx)
            flds: List[IRTableField] = []
            block_txt = "\n".join(lines[idx:tend])
            inner_s = block_txt.find("{")
            inner_e = block_txt.rfind("}")
            if inner_s != -1 and inner_e > inner_s:
                for raw_part in re.split(r"[,;\n]", block_txt[inner_s + 1:inner_e]):
                    fm = re.match(r"^\s*([A-Za-z_]\w*)\??\s*:\s*([^,;\n}]+)", raw_part)
                    if fm:
                        flds.append(IRTableField(name=fm.group(1), type_name=fm.group(2).strip()[:24]))
            if flds:
                irf.tables.append(IRTable(name=tname, fields=flds[:12], rel_path=rel_path))

    decls: List[Tuple[int, int, str, str]] = []
    for idx, ln in enumerate(lines):
        cand_ln, sig_end = ln, idx
        if "function" in ln and "(" in ln:
            m = _LUA_FUNC_RE.match(ln) or _LUA_ASSIGN_FUNC_RE.match(ln)
            if not m:
                cand_ln, sig_end = _join_signature_lines(lines, idx, max_lookahead=12, need_brace=False)
                m = _LUA_FUNC_RE.match(cand_ln) or _LUA_ASSIGN_FUNC_RE.match(cand_ln)
            if m:
                decls.append((idx, sig_end, m.group(1), m.group(2).strip()))

    active_fn_end = -1  # 0-based exclusive end of current enclosing top-level/module function
    for idx, sig_end, raw_name, fargs in decls:
        # Skip nested local helper closures inside an already-recorded parent function span
        is_member = (":" in raw_name) or ("." in raw_name)
        if idx < active_fn_end and not is_member:
            continue
        fend = _find_lua_func_end(lines, idx)
        if fend > active_fn_end:
            active_fn_end = fend
        body = lines[idx:fend]
        doc = _leading_doc_comment(lines, idx, lang=lang)
        if ":" in raw_name:
            cls_n, fn_n = raw_name.split(":", 1)
            local_k = "%s.%s" % (cls_n, fn_n)
        elif "." in raw_name:
            cls_n, fn_n = raw_name.split(".", 1)
            local_k = "%s.%s" % (cls_n, fn_n)
        else:
            cls_n, fn_n, local_k = None, raw_name, raw_name
        irf.symbols.append(IRSymbol(
            sym_id="",
            local_key=local_k,
            kind="fn",
            name=fn_n,
            cls_name=cls_n,
            rel_path=rel_path,
            start_line=idx + 1,
            end_line=fend,
            args=fargs[:48],
            docstring=doc,
            body_sha1=_sha1_lines(body),
            raw_calls=_extract_calls_from_lines(lines[sig_end + 1:fend]),
        ))
    return irf


def _extract_go(rel_path: str, text: str) -> IRFile:
    """Dedicated Go extractor: receiver methods, top-level funcs, struct types & import aliases."""
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang="go", file_sha1=_sha1_text(text), line_count=len(lines))
    if lines and lines[0].lstrip().startswith("//"):
        irf.file_summary = _leading_doc_comment(lines, min(3, len(lines)), lang="go")
    irf.sections = _extract_section_banners(lines, "go")

    in_imp_block = False
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("import ("):
            in_imp_block = True
            continue
        if in_imp_block:
            if s.startswith(")"):
                in_imp_block = False
                continue
            im = _GO_IMPORT_LINE_RE.match(ln)
            if im:
                pkg = im.group(2)
                tail = pkg.rstrip("/").rsplit("/", 1)[-1]
                al = im.group(1) or tail
                irf.imports.append(pkg)
                if al and al != "." and al != "_":
                    irf.import_aliases[al] = tail
            continue
        if s.startswith("import "):
            im = _GO_IMPORT_LINE_RE.match(s[7:])
            if im:
                pkg = im.group(2)
                tail = pkg.rstrip("/").rsplit("/", 1)[-1]
                al = im.group(1) or tail
                irf.imports.append(pkg)
                if al and al != "." and al != "_":
                    irf.import_aliases[al] = tail
            continue

        sm = _GO_STRUCT_RE.match(ln)
        if sm:
            sname = sm.group(1)
            send = _find_brace_end(lines, idx)
            flds: List[IRTableField] = []
            for fln in lines[idx + 1:send - 1]:
                fs = fln.strip()
                if not fs or fs.startswith("//"):
                    continue
                toks = fs.split()
                if len(toks) >= 2 and toks[0][0].isalpha():
                    flds.append(IRTableField(name=toks[0], type_name=toks[1][:24]))
            if flds:
                irf.tables.append(IRTable(name=sname, fields=flds[:12], rel_path=rel_path))
            continue

        fm = _GO_FUNC_RE.match(ln)
        gsig_end = idx
        if not fm and ln.lstrip().startswith("func ") and "(" in ln:
            cand_ln, gsig_end = _join_signature_lines(lines, idx, max_lookahead=12, need_brace=False)
            fm = _GO_FUNC_RE.match(cand_ln)
        if fm:
            recv, fname, fargs = fm.group(1), fm.group(2), fm.group(3).strip()
            fend = _find_brace_end(lines, gsig_end)
            body = lines[idx:fend]
            local_k = "%s.%s" % (recv, fname) if recv else fname
            irf.symbols.append(IRSymbol(
                sym_id="",
                local_key=local_k,
                kind="fn",
                name=fname,
                cls_name=recv,
                rel_path=rel_path,
                start_line=idx + 1,
                end_line=fend,
                args=fargs[:48],
                docstring=_leading_doc_comment(lines, idx, lang="go"),
                body_sha1=_sha1_lines(body),
                raw_calls=_extract_calls_from_lines(lines[gsig_end + 1:fend]),
            ))
    return irf


def _extract_rust(rel_path: str, text: str) -> IRFile:
    """Dedicated Rust extractor: impl-scoped methods, pub/async fns, structs & use aliases."""
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang="rust", file_sha1=_sha1_text(text), line_count=len(lines))
    if lines and lines[0].lstrip().startswith("//"):
        irf.file_summary = _leading_doc_comment(lines, min(3, len(lines)), lang="rust")
    irf.sections = _extract_section_banners(lines, "rust")

    cur_impl: Optional[str] = None
    cur_impl_end = -1
    for idx, ln in enumerate(lines):
        lineno = idx + 1
        if cur_impl and lineno > cur_impl_end:
            cur_impl = None

        um = _RUST_USE_RE.match(ln)
        if um:
            spec = um.group(1).strip()
            irf.imports.append(spec.replace("::", "."))
            if "{" in spec:
                prefix, rest = spec.split("{", 1)
                p_clean = prefix.strip(":").replace("::", ".")
                for part in rest.split("}", 1)[0].split(","):
                    p = part.strip()
                    if not p:
                        continue
                    if " as " in p:
                        orig, al = [x.strip() for x in p.split(" as ", 1)]
                        if al.isidentifier():
                            irf.import_aliases[al] = "%s.%s" % (p_clean, orig)
                    elif p.isidentifier():
                        irf.import_aliases[p] = "%s.%s" % (p_clean, p)
            elif " as " in spec:
                orig, al = [x.strip() for x in spec.split(" as ", 1)]
                if al.isidentifier():
                    irf.import_aliases[al] = orig.replace("::", ".")
            else:
                tail = spec.rsplit("::", 1)[-1]
                if tail.isidentifier():
                    irf.import_aliases[tail] = spec.replace("::", ".")
            continue

        sm = _RUST_STRUCT_RE.match(ln)
        if sm:
            sname = sm.group(1)
            send = _find_brace_end(lines, idx)
            flds: List[IRTableField] = []
            for fln in lines[idx + 1:send - 1]:
                fm = re.match(r"^\s*(?:pub(?:\([^)]*\))?\s+)?([A-Za-z_]\w*)\s*:\s*([^,]+)", fln)
                if fm:
                    flds.append(IRTableField(name=fm.group(1), type_name=fm.group(2).strip()[:24]))
            if flds:
                irf.tables.append(IRTable(name=sname, fields=flds[:12], rel_path=rel_path))
            continue

        im = _RUST_IMPL_RE.match(ln)
        if im:
            cur_impl = im.group(1)
            cur_impl_end = _find_brace_end(lines, idx)
            continue

        fnm = _RUST_FN_RE.match(ln)
        rsig_end = idx
        if not fnm and "fn " in ln and "(" in ln and not ln.lstrip().startswith("//"):
            cand_ln, rsig_end = _join_signature_lines(lines, idx, max_lookahead=12, need_brace=False)
            fnm = _RUST_FN_RE.match(cand_ln)
        if fnm:
            fname, fargs = fnm.group(1), fnm.group(2).strip()
            fend = _find_brace_end(lines, rsig_end)
            body = lines[idx:fend]
            local_k = "%s.%s" % (cur_impl, fname) if cur_impl else fname
            irf.symbols.append(IRSymbol(
                sym_id="",
                local_key=local_k,
                kind="fn",
                name=fname,
                cls_name=cur_impl,
                rel_path=rel_path,
                start_line=lineno,
                end_line=fend,
                args=fargs[:48],
                docstring=_leading_doc_comment(lines, idx, lang="rust"),
                body_sha1=_sha1_lines(body),
                raw_calls=_extract_calls_from_lines(lines[rsig_end + 1:fend]),
            ))
    return irf


def _extract_sql_prisma(rel_path: str, text: str, lang: str) -> IRFile:
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang=lang, file_sha1=_sha1_text(text), line_count=len(lines))
    if lang == "sql":
        pat = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?([A-Za-z_]\w*)[`\"']?\s*\((.*?)\);", re.I | re.S)
        for m in pat.finditer(text):
            tname = m.group(1)
            flds: List[IRTableField] = []
            for raw_col in m.group(2).split(","):
                c = raw_col.strip()
                if not c or re.match(r"^(PRIMARY|FOREIGN|UNIQUE|CONSTRAINT|CHECK|INDEX)\b", c, re.I):
                    continue
                toks = c.split()
                if len(toks) >= 2:
                    cname = toks[0].strip('`"')
                    ctype = toks[1].lower()
                    cons = []
                    up = c.upper()
                    if "PRIMARY KEY" in up:
                        cons.append("pk")
                    if "NOT NULL" in up:
                        cons.append("nn")
                    if "UNIQUE" in up:
                        cons.append("uniq")
                    if "REFERENCES" in up:
                        cons.append("fk")
                    flds.append(IRTableField(name=cname, type_name=ctype, constraints=cons))
            irf.tables.append(IRTable(name=tname, fields=flds, rel_path=rel_path))
    else:
        pat = re.compile(r"model\s+([A-Za-z_]\w*)\s*\{([^}]*)\}")
        for m in pat.finditer(text):
            tname = m.group(1)
            flds = []
            for ln in m.group(2).splitlines():
                s = ln.strip()
                if not s or s.startswith("//") or s.startswith("@@"):
                    continue
                toks = s.split()
                if len(toks) >= 2:
                    cons = ["pk"] if "@id" in s else ([] + (["uniq"] if "@unique" in s else []))
                    flds.append(IRTableField(name=toks[0], type_name=toks[1], constraints=cons))
            irf.tables.append(IRTable(name=tname, fields=flds, rel_path=rel_path))
    return irf


def _extract_openapi(rel_path: str, text: str) -> IRFile:
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang="openapi", file_sha1=_sha1_text(text), line_count=len(lines))
    if rel_path.endswith(".json"):
        try:
            obj = json.loads(text)
            for p, methods in (obj.get("paths") or {}).items():
                if isinstance(methods, dict):
                    for m, meta in methods.items():
                        if m.lower() in ("get", "post", "put", "patch", "delete"):
                            op_id = meta.get("operationId", "") if isinstance(meta, dict) else ""
                            summ = meta.get("summary", "") if isinstance(meta, dict) else ""
                            irf.routes.append(IRRoute(method=m.upper(), path=p, rel_path=rel_path, start_line=1, end_line=1, handler=op_id, intent=summ))
        except Exception:
            pass
    else:
        cur_path = None
        for idx, ln in enumerate(lines):
            pm = re.match(r"^\s{2}(/[^\s:]+):\s*$", ln)
            if pm:
                cur_path = pm.group(1)
                continue
            mm = re.match(r"^\s{4}(get|post|put|patch|delete):\s*$", ln, re.I)
            if mm and cur_path:
                irf.routes.append(IRRoute(method=mm.group(1).upper(), path=cur_path, rel_path=rel_path, start_line=idx + 1, end_line=idx + 1))
    return irf


def _extract_generic_lexical(rel_path: str, text: str, lang: str) -> IRFile:
    lines = text.splitlines()
    irf = IRFile(rel_path=rel_path, mod_key="", lang=lang, file_sha1=_sha1_text(text), line_count=len(lines))
    for idx, ln in enumerate(lines):
        m = _CLIKE_FUNC_RE.match(ln)
        csig_end = idx
        if not m and "(" in ln:
            ls = ln.lstrip()
            if (
                ls
                and not ls.startswith(("//", "/*", "*", "#", "[", "@"))
                and not ls.endswith(";")
            ):
                first_tok = ls.split("(", 1)[0].split()[0] if ls.split("(", 1)[0].split() else ""
                if first_tok not in _CONTROL_FLOW_PREFIXES:
                    cand_ln, csig_end = _join_signature_lines(lines, idx, max_lookahead=12, need_brace=True)
                    m = _CLIKE_FUNC_RE.match(cand_ln)
        if m:
            fname = m.group(1)
            if fname in _JS_KEYWORDS:
                continue
            fend = _find_brace_end(lines, csig_end)
            body = lines[idx:fend]
            irf.symbols.append(IRSymbol(
                sym_id="",
                local_key=fname,
                kind="fn",
                name=fname,
                cls_name=None,
                rel_path=rel_path,
                start_line=idx + 1,
                end_line=fend,
                args=m.group(2).strip()[:48],
                docstring=_leading_doc_comment(lines, idx, lang=lang),
                body_sha1=_sha1_lines(body),
                raw_calls=_extract_calls_from_lines(lines[csig_end + 1:fend]),
            ))
    return irf


def extract_file(
    root_abs: str,
    rel_path: str,
    disk_index: Optional[Dict[str, Tuple[int, int, IRFile]]] = None,
) -> Optional[IRFile]:
    """Extract a single file using thread-safe RAM + optional read-only disk index (symlink/junction & secret safe)."""
    from .cache import _has_git_component, _is_subpath, _resolve_real_with_ancestors, is_sensitive_path

    root_real = os.path.realpath(os.path.abspath(root_abs))
    full = os.path.abspath(os.path.join(root_abs, rel_path))
    if is_sensitive_path(full) or _has_git_component(full):
        return None
    try:
        real_full = _resolve_real_with_ancestors(full)
    except OSError:
        return None
    if (
        not _is_subpath(real_full, root_real)
        or _has_git_component(real_full)
        or is_sensitive_path(real_full)
    ):
        return None
    try:
        st = os.stat(full)
    except OSError:
        return None
    key = os.path.normcase(full)
    with _CACHE_LOCK:
        hit = _PARSE_CACHE.get(key)
        if hit is not None and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return _clone_ir_file(hit[2])

    if disk_index is not None:
        dhit = disk_index.get(rel_path)
        if dhit is not None and dhit[0] == st.st_mtime_ns and dhit[1] == st.st_size:
            with _CACHE_LOCK:
                _PARSE_CACHE[key] = (st.st_mtime_ns, st.st_size, dhit[2])
            return _clone_ir_file(dhit[2])

    try:
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None

    base = os.path.basename(rel_path).lower()
    _, ext = os.path.splitext(base)
    if ext in (".yaml", ".yml", ".json") and ("openapi" in base or "swagger" in base):
        parsed = _extract_openapi(rel_path, text)
    else:
        lang = CODE_EXT_LANG.get(ext, "generic")
        if lang == "python":
            parsed = _extract_python(rel_path, text)
        elif lang in ("js", "jsx", "ts", "tsx"):
            from .ts_extractor import extract_js_ts_treesitter

            parsed = extract_js_ts_treesitter(rel_path, text, lang)
            if parsed is None:
                parsed = _extract_js_ts(rel_path, text, lang)
        elif lang in ("luau", "lua"):
            parsed = _extract_lua(rel_path, text, lang)
        elif lang == "go":
            parsed = _extract_go(rel_path, text)
        elif lang == "rust":
            parsed = _extract_rust(rel_path, text)
        elif lang in ("sql", "prisma"):
            parsed = _extract_sql_prisma(rel_path, text, lang)
        else:
            parsed = _extract_generic_lexical(rel_path, text, lang)
            parsed.sections = _extract_section_banners(text.splitlines(), lang)

    with _CACHE_LOCK:
        _PARSE_CACHE[key] = (st.st_mtime_ns, st.st_size, parsed)
    return _clone_ir_file(parsed)


def _clone_ir_file(f: IRFile) -> IRFile:
    """Shallow-safe clone so callgraph/cache mutation never corrupts cached Tier-1 parses."""
    return IRFile(
        rel_path=f.rel_path,
        mod_key=f.mod_key,
        lang=f.lang,
        file_sha1=f.file_sha1,
        line_count=f.line_count,
        file_summary=f.file_summary,
        imports=list(f.imports),
        import_aliases=dict(f.import_aliases),
        reexports=list(f.reexports),
        sections=list(f.sections),
        symbols=[
            IRSymbol(
                sym_id=s.sym_id,
                local_key=s.local_key,
                kind=s.kind,
                name=s.name,
                cls_name=s.cls_name,
                rel_path=s.rel_path,
                start_line=s.start_line,
                end_line=s.end_line,
                args=s.args,
                bases=s.bases,
                docstring=s.docstring,
                auto_hint=s.auto_hint,
                body_sha1=s.body_sha1,
                raw_calls=list(s.raw_calls),
            )
            for s in f.symbols
        ],
        routes=list(f.routes),
        tables=list(f.tables),
        uis=list(f.uis),
        envs=list(f.envs),
        class_bases={k: list(v) for k, v in (f.class_bases or {}).items()},
        class_spans=dict(f.class_spans or {}),
        call_sites=f.call_sites,
    )


def detect_stack_and_profile(files: List[IRFile]) -> Tuple[List[str], str]:
    langs = {}
    has_routes = False
    has_ui = False
    has_tables = False
    has_3d = False
    for f in files:
        langs[f.lang] = langs.get(f.lang, 0) + 1
        if f.routes:
            has_routes = True
        if f.uis:
            has_ui = True
        if f.tables:
            has_tables = True
        if f.lang in ("luau", "lua", "gdscript"):
            has_3d = True
    top_langs = [k for k, _ in sorted(langs.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    if has_3d:
        profile = "3d"
    elif has_ui or has_routes:
        profile = "web"
    elif has_tables:
        profile = "data"
    else:
        profile = "core"
    return top_langs, profile
