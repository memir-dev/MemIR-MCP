"""Optional high-speed tree-sitter AST extractor for JS/TS/JSX/TSX/CJS/MJS.

Automatically enabled when `tree_sitter` and `tree_sitter_language_pack` are installed
(unless `MEMIR_DISABLE_TREESITTER=1`). Falls back cleanly to `memir.extractor._extract_js_ts`.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Dict, List, Optional, Set, Tuple

from .syntax import IREnv, IRFile, IRRoute, IRSymbol, IRTable, IRTableField, IRUI

_TS_LOCK = threading.Lock()
_TS_CHECKED = False
_TS_AVAILABLE = False
_TS_MOD = None
_TSLP_MOD = None
_TS_LANGS: Dict[str, object] = {}
_TLS = threading.local()

_JS_ENV_RE = re.compile(r"\bprocess\.env\.([A-Z][A-Z0-9_]+)\b")
_API_PATH_RE = re.compile(r"""(/api/[A-Za-z0-9_./:${}-]+)""")
_HTTP_METHOD_RE = re.compile(r"""\bmethod\s*:\s*['"`](GET|POST|PUT|PATCH|DELETE)['"`]""", re.I)

_SQL_CREATE_RE = re.compile(
    r"""\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:["'`\[]?\w+["'`\]]?\.)?["'`\[]?([A-Za-z_][A-Za-z0-9_]*)["'`\]]?""",
    re.I,
)
_SQL_INSERT_RE = re.compile(
    r"""\bINSERT\s+(?:OR\s+(?:REPLACE|IGNORE|ABORT|ROLLBACK|FAIL)\s+)?INTO\s+(?:["'`\[]?\w+["'`\]]?\.)?["'`\[]?([A-Za-z_][A-Za-z0-9_]*)["'`\]]?""",
    re.I,
)
_SQL_UPDATE_RE = re.compile(
    r"""\bUPDATE\s+(?:OR\s+(?:REPLACE|IGNORE|ABORT|ROLLBACK|FAIL)\s+)?(?:["'`\[]?\w+["'`\]]?\.)?["'`\[]?([A-Za-z_][A-Za-z0-9_]*)["'`\]]?\s+SET\b""",
    re.I,
)
_SQL_DELETE_RE = re.compile(
    r"""\bDELETE\s+FROM\s+(?:["'`\[]?\w+["'`\]]?\.)?["'`\[]?([A-Za-z_][A-Za-z0-9_]*)["'`\]]?""",
    re.I,
)
_SQL_FROM_RE = re.compile(
    r"""\b(?:FROM|JOIN)\s+(?:["'`\[]?\w+["'`\]]?\.)?["'`\[]?([A-Za-z_][A-Za-z0-9_]*)["'`\]]?(?:\s|$|,|\)|;)""",
    re.I,
)
_SQL_STOP_TABLES = frozenset({
    "select", "where", "values", "set", "null", "true", "false", "dual", "excluded",
    "this", "that", "the", "a", "an", "and", "or", "not", "in", "is", "as", "on", "by",
    "from", "into", "table", "index", "view", "trigger", "temp", "temporary", "sqlite_master",
})

_ROUTE_METHODS = frozenset({"get", "post", "put", "patch", "delete", "all"})
_HTTP_CLIENT_METHODS = frozenset({"get", "post", "put", "patch", "delete", "request"})
_REACT_FN_WRAPPERS = frozenset({"useCallback", "useMemo", "memo", "forwardRef"})
_SKIP_CALL_NAMES = frozenset({
    "if", "for", "while", "switch", "catch", "return", "new", "typeof", "require",
    "super", "import", "console", "log", "warn", "error", "debug", "info",
    "map", "filter", "forEach", "reduce", "push", "pop", "slice", "splice", "join", "split",
    "trim", "toLowerCase", "toUpperCase", "includes", "indexOf", "startsWith", "endsWith",
    "keys", "values", "entries", "assign", "stringify", "parse", "from", "isArray",
    "setTimeout", "clearTimeout", "setInterval", "clearInterval", "Promise", "resolve", "reject",
    "Number", "String", "Boolean", "Object", "Array", "Set", "Map", "Date", "Math", "Error",
})


def is_treesitter_available() -> bool:
    """Return True if tree-sitter + language pack can be used (and not disabled via env)."""
    global _TS_CHECKED, _TS_AVAILABLE, _TS_MOD, _TSLP_MOD
    if os.environ.get("MEMIR_DISABLE_TREESITTER") == "1":
        return False
    if _TS_CHECKED:
        return _TS_AVAILABLE
    with _TS_LOCK:
        if _TS_CHECKED:
            return _TS_AVAILABLE
        try:
            import tree_sitter as ts
            import tree_sitter_language_pack as tslp
            _TS_MOD = ts
            _TSLP_MOD = tslp
            _TS_AVAILABLE = True
        except Exception:
            _TS_AVAILABLE = False
        _TS_CHECKED = True
    return _TS_AVAILABLE


def _get_parser(grammar: str):
    parsers = getattr(_TLS, "parsers", None)
    if parsers is None:
        parsers = {}
        _TLS.parsers = parsers
    p = parsers.get(grammar)
    if p is not None:
        return p
    with _TS_LOCK:
        lang_obj = _TS_LANGS.get(grammar)
        if lang_obj is None:
            lang_obj = _TSLP_MOD.get_language(grammar)
            _TS_LANGS[grammar] = lang_obj
    p = _TS_MOD.Parser(lang_obj)
    parsers[grammar] = p
    return p


def _node_text(node, src_bytes: bytes) -> str:
    return src_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _strip_quotes(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        return s[1:-1]
    return s


def _normalize_api_path(raw: str) -> str:
    """Normalize '/api/submissions/${id}?foo=1' -> '/api/submissions/:param'."""
    p = raw.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    p = re.sub(r"\$\{[^}]+\}", ":param", p)
    p = re.sub(r"/:([A-Za-z_]\w*)", "/:param", p)
    return p or "/"


def _slugify_test_label(label: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_").lower()
    return slug[:36] if slug else "case"


def _is_test_rel(rel_path: str) -> bool:
    low = rel_path.replace("\\", "/").lower()
    base = os.path.basename(low)
    return (
        low.startswith(("tests/", "test/", "__tests__/", "spec/"))
        or "/tests/" in low
        or "/__tests__/" in low
        or ".test." in base
        or ".spec." in base
    )


def _extract_sql_ops_from_text(txt: str) -> Tuple[List[str], List[str], List[str]]:
    """Return (created_tables, written_tables, read_tables) from a SQL-ish string literal."""
    if len(txt) < 10:
        return [], [], []
    up = txt.upper()
    if not any(k in up for k in ("CREATE TABLE", "INSERT ", "UPDATE ", "DELETE FROM", "SELECT ")):
        return [], [], []
    created, written, read_t = [], [], []
    if "CREATE TABLE" in up:
        for m in _SQL_CREATE_RE.finditer(txt):
            t = m.group(1).lower()
            if t not in _SQL_STOP_TABLES and len(t) >= 2 and t not in created:
                created.append(t)
    if "INSERT " in up:
        for m in _SQL_INSERT_RE.finditer(txt):
            t = m.group(1).lower()
            if t not in _SQL_STOP_TABLES and len(t) >= 2 and t not in written:
                written.append(t)
    if "UPDATE " in up:
        for m in _SQL_UPDATE_RE.finditer(txt):
            t = m.group(1).lower()
            if t not in _SQL_STOP_TABLES and len(t) >= 2 and t not in written:
                written.append(t)
    if "DELETE FROM" in up:
        for m in _SQL_DELETE_RE.finditer(txt):
            t = m.group(1).lower()
            if t not in _SQL_STOP_TABLES and len(t) >= 2 and t not in written:
                written.append(t)
    if "SELECT " in up and ("FROM " in up or "JOIN " in up):
        for m in _SQL_FROM_RE.finditer(txt):
            t = m.group(1).lower()
            if t not in _SQL_STOP_TABLES and len(t) >= 2 and t not in read_t and t not in written:
                read_t.append(t)
    return created, written, read_t


def _extract_callee_parts(fn_node, src_bytes: bytes) -> Tuple[str, str]:
    """Return (receiver, bare_name) for a call_expression's function node."""
    t = fn_node.type
    if t == "identifier":
        return "", _node_text(fn_node, src_bytes)
    if t == "member_expression":
        prop = fn_node.child_by_field_name("property")
        obj = fn_node.child_by_field_name("object")
        if prop is not None:
            bare = _node_text(prop, src_bytes)
            recv = ""
            if obj is not None:
                ot = obj.type
                if ot in ("identifier", "this", "super"):
                    recv = _node_text(obj, src_bytes)
                elif ot == "member_expression":
                    # Capture short 2-part chain like `this.repo` or `db.submissions`
                    o_txt = _node_text(obj, src_bytes)
                    if len(o_txt) <= 48 and "\n" not in o_txt and "(" not in o_txt:
                        recv = o_txt
                    else:
                        sub_p = obj.child_by_field_name("property")
                        if sub_p is not None:
                            recv = _node_text(sub_p, src_bytes)
            return recv, bare
    return "", ""


def _unwrap_fn_value(val_node, src_bytes: bytes):
    """Unwrap arrow_function / function_expression or React useCallback/memo/forwardRef wrappers."""
    if val_node is None:
        return None
    vt = val_node.type
    if vt in ("arrow_function", "function_expression", "function", "generator_function"):
        return val_node
    if vt == "parenthesized_expression":
        for ch in val_node.named_children:
            return _unwrap_fn_value(ch, src_bytes)
    if vt == "call_expression":
        fn_node = val_node.child_by_field_name("function")
        _, bare = _extract_callee_parts(fn_node, src_bytes) if fn_node is not None else ("", "")
        if bare in _REACT_FN_WRAPPERS:
            args_node = val_node.child_by_field_name("arguments")
            if args_node is not None:
                for ch in args_node.named_children:
                    inner = _unwrap_fn_value(ch, src_bytes)
                    if inner is not None:
                        return inner
    return None


def _extract_params_str(fn_node, src_bytes: bytes) -> str:
    params = fn_node.child_by_field_name("parameters") or fn_node.child_by_field_name("parameter")
    if params is None:
        return ""
    txt = _node_text(params, src_bytes).strip()
    if txt.startswith("(") and txt.endswith(")"):
        txt = txt[1:-1].strip()
    txt = re.sub(r"\s+", " ", txt)
    return txt[:48]


def _extract_require_source(node, src_bytes: bytes) -> Optional[str]:
    """If node is `require('...')` (or `require('...').prop`), return the module specifier."""
    if node is None:
        return None
    if node.type == "call_expression":
        fn = node.child_by_field_name("function")
        if fn is not None and fn.type == "identifier" and _node_text(fn, src_bytes) == "require":
            args = node.child_by_field_name("arguments")
            if args is not None and args.named_child_count >= 1:
                first = args.named_children[0]
                if first.type in ("string", "template_string"):
                    return _strip_quotes(_node_text(first, src_bytes))
    elif node.type == "member_expression":
        obj = node.child_by_field_name("object")
        return _extract_require_source(obj, src_bytes)
    return None


def _collect_body_signals(
    body_node,
    src_bytes: bytes,
    call_sites_out: Dict[str, List[Tuple[int, str]]],
    tables_seen: Set[str],
    irf_tables: List[IRTable],
    rel_path: str,
    record_call_sites: bool = False,
) -> List[str]:
    """Collect deduplicated raw_calls, @route:..., and @sql:... tokens inside a subtree."""
    raw_calls: List[str] = []
    seen_calls: Set[str] = set()

    def _add_call(tok: str):
        if tok and tok not in seen_calls and len(raw_calls) < 80:
            seen_calls.add(tok)
            raw_calls.append(tok)

    stack = [body_node]
    while stack:
        cur = stack.pop()
        ct = cur.type

        if ct == "call_expression":
            fn = cur.child_by_field_name("function")
            if fn is not None:
                recv, bare = _extract_callee_parts(fn, src_bytes)
                if bare:
                    if record_call_sites:
                        ln = cur.start_point[0] + 1
                        lst = call_sites_out.setdefault(bare, [])
                        if len(lst) < 64:
                            lst.append((ln, recv))
                    if bare not in _SKIP_CALL_NAMES:
                        if recv and recv not in ("window", "document", "console", "JSON", "Math", "Object", "Array"):
                            _add_call(f"{recv}.{bare}")
                        else:
                            _add_call(bare)

                # Detect FE API calls like apiFetch(`${serverUrl}/api/submissions`, { method: 'POST' })
                args = cur.child_by_field_name("arguments")
                if args is not None and args.named_child_count >= 1:
                    first_arg = args.named_children[0]
                    if first_arg.type in ("string", "template_string", "binary_expression"):
                        arg_txt = _node_text(first_arg, src_bytes)
                        if "/api/" in arg_txt:
                            am = _API_PATH_RE.search(arg_txt)
                            if am:
                                norm_p = _normalize_api_path(am.group(1))
                                meth = ""
                                if bare.lower() in _HTTP_CLIENT_METHODS and bare.lower() != "request":
                                    meth = bare.upper()
                                elif args.named_child_count >= 2:
                                    opt_txt = _node_text(args.named_children[1], src_bytes)
                                    mm = _HTTP_METHOD_RE.search(opt_txt)
                                    if mm:
                                        meth = mm.group(1).upper()
                                if meth:
                                    _add_call(f"@route:{meth}:{norm_p}")
                                _add_call(f"@route:ANY:{norm_p}")

        elif ct in ("string", "template_string"):
            txt = _node_text(cur, src_bytes)
            if len(txt) >= 12:
                created, written, read_t = _extract_sql_ops_from_text(txt)
                for tb in created:
                    _add_call(f"@sql:create:{tb}")
                    if tb not in tables_seen:
                        tables_seen.add(tb)
                        irf_tables.append(IRTable(name=tb, fields=[], rel_path=rel_path))
                for tb in written:
                    _add_call(f"@sql:write:{tb}")
                    if tb not in tables_seen:
                        tables_seen.add(tb)
                        irf_tables.append(IRTable(name=tb, fields=[], rel_path=rel_path))
                for tb in read_t:
                    _add_call(f"@sql:read:{tb}")
                    if tb not in tables_seen:
                        tables_seen.add(tb)
                        irf_tables.append(IRTable(name=tb, fields=[], rel_path=rel_path))

        # Push children in reverse order for source-order traversal
        for ch in reversed(cur.children):
            stack.append(ch)

    return raw_calls


def extract_js_ts_treesitter(rel_path: str, text: str, lang: str) -> Optional[IRFile]:
    """Parse JS/TS/JSX/TSX/CJS/MJS with tree-sitter and return a rich IRFile (or None to fallback)."""
    if not is_treesitter_available():
        return None
    from .extractor import _extract_section_banners, _leading_doc_comment, _sha1_lines, _sha1_text

    grammar = "tsx" if lang == "tsx" else ("typescript" if lang == "ts" else "javascript")
    try:
        parser = _get_parser(grammar)
        src_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(src_bytes)
    except Exception:
        return None

    lines = text.splitlines()
    irf = IRFile(
        rel_path=rel_path,
        mod_key="",
        lang=lang,
        file_sha1=_sha1_text(text),
        line_count=len(lines),
        call_sites={},
    )
    if lines and lines[0].lstrip().startswith(("//", "/*")):
        irf.file_summary = _leading_doc_comment(lines, min(3, len(lines)), lang=lang)
    irf.sections = _extract_section_banners(lines, lang)

    seen_env: Set[str] = set()
    for m in _JS_ENV_RE.finditer(text):
        v = m.group(1)
        if v not in seen_env:
            seen_env.add(v)
            irf.envs.append(IREnv(name=v, required=False, rel_path=rel_path))

    tables_seen: Set[str] = set()
    seen_local_keys: Set[str] = set()
    is_test_file = _is_test_rel(rel_path)

    def _unique_local_key(base_key: str, start_line: int) -> str:
        if base_key not in seen_local_keys:
            seen_local_keys.add(base_key)
            return base_key
        cand = f"{base_key}@L{start_line}"
        seen_local_keys.add(cand)
        return cand

    # 1. Global fast pass for ALL call_sites + imports + re-exports + SQL tables
    all_call_sites: Dict[str, List[Tuple[int, str]]] = {}

    def _record_import_source(src: str):
        if src and src not in irf.imports:
            irf.imports.append(src)

    def _handle_import_stmt(node):
        src_node = node.child_by_field_name("source")
        if src_node is None:
            return
        src = _strip_quotes(_node_text(src_node, src_bytes))
        _record_import_source(src)
        for ch in node.named_children:
            if ch.type == "import_clause":
                for c2 in ch.named_children:
                    if c2.type == "identifier":
                        irf.import_aliases[_node_text(c2, src_bytes)] = src
                    elif c2.type == "namespace_import":
                        for nc in c2.named_children:
                            if nc.type == "identifier":
                                irf.import_aliases[_node_text(nc, src_bytes)] = src
                    elif c2.type == "named_imports":
                        for spec in c2.named_children:
                            if spec.type == "import_specifier":
                                nm = spec.child_by_field_name("name")
                                al = spec.child_by_field_name("alias")
                                if nm is not None:
                                    orig = _node_text(nm, src_bytes)
                                    local = _node_text(al, src_bytes) if al is not None else orig
                                    irf.import_aliases[local] = f"{src}::{orig}"

    def _handle_require_declarator(decl_node):
        name_node = decl_node.child_by_field_name("name")
        val_node = decl_node.child_by_field_name("value")
        if name_node is None or val_node is None:
            return False
        req_src = _extract_require_source(val_node, src_bytes)
        if not req_src:
            return False
        _record_import_source(req_src)
        if name_node.type == "identifier":
            al = _node_text(name_node, src_bytes)
            # Check if `const fn = require('./x').fn`
            if val_node.type == "member_expression":
                prop = val_node.child_by_field_name("property")
                if prop is not None:
                    irf.import_aliases[al] = f"{req_src}::{_node_text(prop, src_bytes)}"
                    return True
            irf.import_aliases[al] = req_src
            return True
        if name_node.type == "object_pattern":
            for ch in name_node.named_children:
                if ch.type == "shorthand_property_identifier_pattern":
                    sym = _node_text(ch, src_bytes)
                    irf.import_aliases[sym] = f"{req_src}::{sym}"
                elif ch.type == "pair_pattern":
                    k = ch.child_by_field_name("key")
                    v = ch.child_by_field_name("value")
                    if k is not None and v is not None:
                        orig = _node_text(k, src_bytes)
                        local = _node_text(v, src_bytes)
                        if local.isidentifier():
                            irf.import_aliases[local] = f"{req_src}::{orig}"
            return True
        return False

    def _add_fn_symbol(
        name: str,
        node,
        body_node,
        cls_name: Optional[str] = None,
        local_override: Optional[str] = None,
        args_override: Optional[str] = None,
        extra_calls: Optional[List[str]] = None,
    ):
        s_ln = node.start_point[0] + 1
        e_ln = max(s_ln, node.end_point[0] + 1)
        body_lines = lines[s_ln - 1:e_ln]
        doc = _leading_doc_comment(lines, s_ln - 1, lang=lang)
        calls = _collect_body_signals(
            body_node if body_node is not None else node,
            src_bytes,
            all_call_sites,
            tables_seen,
            irf.tables,
            rel_path,
            record_call_sites=False,
        )
        if extra_calls:
            for ec in extra_calls:
                if ec not in calls:
                    calls.append(ec)
        lkey = local_override or (f"{cls_name}.{name}" if cls_name else name)
        lkey = _unique_local_key(lkey, s_ln)
        fargs = args_override if args_override is not None else _extract_params_str(node, src_bytes)
        if lang in ("jsx", "tsx") and not cls_name and name and name[0].isupper():
            body_txt = "\n".join(body_lines)
            if "<" in body_txt and "/>" in body_txt:
                irf.uis.append(IRUI(name=name, props=fargs[:40], intent=doc, rel_path=rel_path))
        irf.symbols.append(IRSymbol(
            sym_id="",
            local_key=lkey,
            kind="fn",
            name=name,
            cls_name=cls_name,
            rel_path=rel_path,
            start_line=s_ln,
            end_line=e_ln,
            args=fargs[:48],
            docstring=doc,
            body_sha1=_sha1_lines(body_lines),
            raw_calls=calls,
        ))

    def _walk_class(cls_node):
        name_node = cls_node.child_by_field_name("name")
        if name_node is None:
            return
        cls_name = _node_text(name_node, src_bytes)
        s_ln = cls_node.start_point[0] + 1
        e_ln = max(s_ln, cls_node.end_point[0] + 1)
        irf.class_spans[cls_name] = (s_ln, e_ln)
        # Heritage / extends
        for ch in cls_node.named_children:
            if ch.type == "class_heritage":
                for h in ch.named_children:
                    if h.type == "extends_clause":
                        for ec in h.named_children:
                            if ec.type in ("identifier", "type_identifier", "member_expression"):
                                b = _node_text(ec, src_bytes).rsplit(".", 1)[-1]
                                if b:
                                    irf.class_bases.setdefault(cls_name, []).append(b)
                    elif h.type in ("identifier", "member_expression"):
                        b = _node_text(h, src_bytes).rsplit(".", 1)[-1]
                        if b:
                            irf.class_bases.setdefault(cls_name, []).append(b)
        body = cls_node.child_by_field_name("body")
        if body is None:
            return
        for mem in body.named_children:
            mt = mem.type
            if mt == "method_definition":
                mn = mem.child_by_field_name("name")
                mb = mem.child_by_field_name("body")
                if mn is not None and mb is not None:
                    mname = _node_text(mn, src_bytes)
                    _add_fn_symbol(mname, mem, mb, cls_name=cls_name)
            elif mt in ("public_field_definition", "field_definition"):
                mn = mem.child_by_field_name("name")
                mv = mem.child_by_field_name("value")
                fn_v = _unwrap_fn_value(mv, src_bytes)
                if mn is not None and fn_v is not None:
                    mname = _node_text(mn, src_bytes)
                    mb = fn_v.child_by_field_name("body") or fn_v
                    _add_fn_symbol(mname, mem, mb, cls_name=cls_name, args_override=_extract_params_str(fn_v, src_bytes))

    def _walk_nested_fns(body_node, parent_name: str, depth: int = 0):
        """Extract nested functions / React handlers (e.g. handleSubmitCode inside ProblemDetail) up to depth 2."""
        if body_node is None or depth >= 2:
            return
        for ch in body_node.named_children:
            ct = ch.type
            if ct in ("function_declaration", "generator_function_declaration"):
                nm = ch.child_by_field_name("name")
                fb = ch.child_by_field_name("body")
                if nm is not None and fb is not None:
                    fname = _node_text(nm, src_bytes)
                    _add_fn_symbol(fname, ch, fb, local_override=fname)
                    _walk_nested_fns(fb, fname, depth + 1)
            elif ct in ("lexical_declaration", "variable_declaration"):
                for decl in ch.named_children:
                    if decl.type != "variable_declarator":
                        continue
                    nm = decl.child_by_field_name("name")
                    val = decl.child_by_field_name("value")
                    if nm is not None and nm.type == "identifier" and val is not None:
                        fn_v = _unwrap_fn_value(val, src_bytes)
                        if fn_v is not None:
                            fname = _node_text(nm, src_bytes)
                            fb = fn_v.child_by_field_name("body") or fn_v
                            # Only extract meaningful nested handlers (>= 2 lines or calls something)
                            if (fn_v.end_point[0] - fn_v.start_point[0]) >= 1 or fname.startswith(("handle", "submit", "build", "render", "fetch", "load", "save", "login", "verify", "check")):
                                _add_fn_symbol(fname, decl, fb, local_override=fname, args_override=_extract_params_str(fn_v, src_bytes))
            elif ct == "expression_statement":
                expr = ch.named_children[0] if ch.named_child_count > 0 else None
                if expr is not None and expr.type == "call_expression":
                    _maybe_extract_route_or_test(expr)

    def _maybe_extract_route_or_test(call_node) -> bool:
        fn = call_node.child_by_field_name("function")
        args = call_node.child_by_field_name("arguments")
        if fn is None or args is None or args.named_child_count < 2:
            return False
        recv, bare = _extract_callee_parts(fn, src_bytes)
        bare_low = bare.lower()

        # 1. Express / Fastify / Hono route: app.post('/api/submissions', mw?, async (req, res) => { ... })
        if recv and bare_low in _ROUTE_METHODS:
            first_arg = args.named_children[0]
            if first_arg.type in ("string", "template_string"):
                rpath = _strip_quotes(_node_text(first_arg, src_bytes))
                if rpath.startswith("/"):
                    meth = bare_low.upper()
                    s_ln = call_node.start_point[0] + 1
                    e_ln = max(s_ln, call_node.end_point[0] + 1)
                    handler_label = f"{meth} {rpath}"
                    irf.routes.append(IRRoute(
                        method=meth,
                        path=rpath,
                        rel_path=rel_path,
                        start_line=s_ln,
                        end_line=e_ln,
                        handler=handler_label,
                    ))
                    # Collect middleware identifiers + callback body calls
                    extra_calls: List[str] = []
                    cb_node = None
                    for arg_c in args.named_children[1:]:
                        fn_v = _unwrap_fn_value(arg_c, src_bytes)
                        if fn_v is not None:
                            cb_node = fn_v
                        elif arg_c.type == "identifier":
                            extra_calls.append(_node_text(arg_c, src_bytes))
                        elif arg_c.type == "member_expression":
                            r2, b2 = _extract_callee_parts(arg_c, src_bytes)
                            if b2:
                                extra_calls.append(f"{r2}.{b2}" if r2 else b2)
                    if cb_node is not None or extra_calls:
                        # Use safe route local_key without extra colons breaking rsplit(":")
                        safe_path = rpath.replace(":", "$")
                        lkey = f"route_{meth}_{safe_path}"
                        _add_fn_symbol(
                            name=handler_label,
                            node=call_node,
                            body_node=(cb_node.child_by_field_name("body") if cb_node is not None else call_node),
                            local_override=lkey,
                            args_override=rpath[:48],
                            extra_calls=extra_calls,
                        )
                    return True

        # 2. Test blocks: test('name', () => { ... }) / it('name', async () => { ... })
        if is_test_file and bare_low in ("test", "it") and (not recv or recv in ("test", "it", "node_test")):
            first_arg = args.named_children[0]
            if first_arg.type in ("string", "template_string"):
                label = _strip_quotes(_node_text(first_arg, src_bytes))
                cb_node = None
                for arg_c in args.named_children[1:]:
                    fn_v = _unwrap_fn_value(arg_c, src_bytes)
                    if fn_v is not None:
                        cb_node = fn_v
                        break
                if cb_node is not None:
                    slug = _slugify_test_label(label)
                    s_ln = call_node.start_point[0] + 1
                    tname = f"test_{slug}"
                    _add_fn_symbol(
                        name=tname,
                        node=call_node,
                        body_node=cb_node.child_by_field_name("body") or cb_node,
                        local_override=f"{tname}_L{s_ln}",
                        args_override=label[:48],
                    )
                    return True
        return False

    def _walk_statements(node):
        for ch in node.named_children:
            ct = ch.type
            if ct == "import_statement":
                _handle_import_stmt(ch)
                continue
            if ct == "export_statement":
                src_node = ch.child_by_field_name("source")
                if src_node is not None:
                    src = _strip_quotes(_node_text(src_node, src_bytes))
                    if src and src not in irf.reexports:
                        irf.reexports.append(src)
                    _record_import_source(src)
                    continue
                # Exported declaration (export function / export class / export const / export interface)
                decl = ch.child_by_field_name("declaration")
                if decl is not None:
                    _walk_statement_node(decl)
                    continue
                # Local export alias: export { Hono as HonoBase }
                for ec in ch.named_children:
                    if ec.type == "export_clause":
                        for sp in ec.named_children:
                            if sp.type == "export_specifier":
                                nm = sp.child_by_field_name("name")
                                al = sp.child_by_field_name("alias")
                                if nm is not None and al is not None:
                                    orig = _node_text(nm, src_bytes)
                                    alias = _node_text(al, src_bytes)
                                    if orig in irf.class_spans and alias not in irf.class_spans:
                                        irf.class_spans[alias] = irf.class_spans[orig]
                continue
            _walk_statement_node(ch)

    def _walk_statement_node(ch):
        ct = ch.type
        if ct in ("class_declaration", "abstract_class_declaration"):
            _walk_class(ch)
        elif ct in ("function_declaration", "generator_function_declaration"):
            nm = ch.child_by_field_name("name")
            fb = ch.child_by_field_name("body")
            if nm is not None and fb is not None:
                fname = _node_text(nm, src_bytes)
                _add_fn_symbol(fname, ch, fb)
                _walk_nested_fns(fb, fname, depth=0)
        elif ct in ("lexical_declaration", "variable_declaration"):
            for decl in ch.named_children:
                if decl.type != "variable_declarator":
                    continue
                if _handle_require_declarator(decl):
                    continue
                nm = decl.child_by_field_name("name")
                val = decl.child_by_field_name("value")
                if nm is not None and nm.type == "identifier" and val is not None:
                    fname = _node_text(nm, src_bytes)
                    if val.type == "class":
                        _walk_class(val)
                        continue
                    fn_v = _unwrap_fn_value(val, src_bytes)
                    if fn_v is not None:
                        fb = fn_v.child_by_field_name("body") or fn_v
                        _add_fn_symbol(fname, decl, fb, args_override=_extract_params_str(fn_v, src_bytes))
                        _walk_nested_fns(fb, fname, depth=0)
        elif ct == "interface_declaration":
            nm = ch.child_by_field_name("name")
            body = ch.child_by_field_name("body")
            if nm is not None and body is not None:
                iname = _node_text(nm, src_bytes)
                flds: List[IRTableField] = []
                for prop in body.named_children:
                    if prop.type == "property_signature":
                        pn = prop.child_by_field_name("name")
                        pt = prop.child_by_field_name("type")
                        if pn is not None:
                            t_txt = _node_text(pt, src_bytes).lstrip(":").strip()[:24] if pt is not None else "any"
                            flds.append(IRTableField(name=_node_text(pn, src_bytes), type_name=t_txt))
                if flds and iname not in tables_seen:
                    tables_seen.add(iname)
                    irf.tables.append(IRTable(name=iname, fields=flds, rel_path=rel_path))
        elif ct == "type_alias_declaration":
            nm = ch.child_by_field_name("name")
            val = ch.child_by_field_name("value")
            if nm is not None and val is not None and val.type == "object_type":
                iname = _node_text(nm, src_bytes)
                flds: List[IRTableField] = []
                for prop in val.named_children:
                    if prop.type == "property_signature":
                        pn = prop.child_by_field_name("name")
                        pt = prop.child_by_field_name("type")
                        if pn is not None:
                            t_txt = _node_text(pt, src_bytes).lstrip(":").strip()[:24] if pt is not None else "any"
                            flds.append(IRTableField(name=_node_text(pn, src_bytes), type_name=t_txt))
                if flds and iname not in tables_seen:
                    tables_seen.add(iname)
                    irf.tables.append(IRTable(name=iname, fields=flds, rel_path=rel_path))
        elif ct == "expression_statement":
            expr = ch.named_children[0] if ch.named_child_count > 0 else None
            if expr is not None:
                if expr.type == "call_expression":
                    if not _maybe_extract_route_or_test(expr):
                        # e.g. describe('...', () => { test(...) })
                        fn = expr.child_by_field_name("function")
                        args = expr.child_by_field_name("arguments")
                        _, bare = _extract_callee_parts(fn, src_bytes) if fn is not None else ("", "")
                        if is_test_file and bare.lower() == "describe" and args is not None:
                            for ac in args.named_children:
                                fn_v = _unwrap_fn_value(ac, src_bytes)
                                if fn_v is not None:
                                    fb = fn_v.child_by_field_name("body")
                                    if fb is not None:
                                        _walk_statements(fb)
                elif expr.type == "assignment_expression":
                    _handle_assignment(expr)
        elif ct in ("if_statement", "statement_block", "try_statement", "else_clause"):
            # Capture conditional `if (mode === 'json') { module.exports = require('../db.cjs'); } else { ... }`
            for sub in ch.named_children:
                if sub.type in ("statement_block", "else_clause", "if_statement", "expression_statement"):
                    _walk_statement_node(sub) if sub.type != "statement_block" else _walk_statements(sub)

    def _handle_assignment(assign_node):
        left = assign_node.child_by_field_name("left")
        right = assign_node.child_by_field_name("right")
        if left is None or right is None:
            return
        ltxt = _node_text(left, src_bytes).strip()
        if ltxt == "module.exports" or ltxt.startswith("exports."):
            req_src = _extract_require_source(right, src_bytes)
            if req_src:
                _record_import_source(req_src)
                if req_src not in irf.reexports:
                    irf.reexports.append(req_src)
            else:
                # e.g. exports.foo = function(...) {} or module.exports = class ...
                fn_v = _unwrap_fn_value(right, src_bytes)
                if fn_v is not None and ltxt.startswith("exports."):
                    fname = ltxt.split(".", 1)[1]
                    if fname.isidentifier():
                        fb = fn_v.child_by_field_name("body") or fn_v
                        _add_fn_symbol(fname, assign_node, fb, args_override=_extract_params_str(fn_v, src_bytes))

    # Walk top-level statements
    _walk_statements(tree.root_node)

    # Full AST pass to populate exact call_sites & any top-level require()/SQL strings
    stack = [tree.root_node]
    while stack:
        cur = stack.pop()
        ct = cur.type
        if ct == "call_expression":
            fn = cur.child_by_field_name("function")
            if fn is not None:
                recv, bare = _extract_callee_parts(fn, src_bytes)
                if bare == "require" and not recv:
                    req_src = _extract_require_source(cur, src_bytes)
                    if req_src:
                        _record_import_source(req_src)
                elif bare:
                    ln = cur.start_point[0] + 1
                    lst = all_call_sites.setdefault(bare, [])
                    if len(lst) < 64:
                        lst.append((ln, recv))
        elif ct in ("string", "template_string"):
            txt = _node_text(cur, src_bytes)
            if len(txt) >= 12 and ("CREATE TABLE" in txt.upper() or "INSERT " in txt.upper() or "UPDATE " in txt.upper()):
                created, written, _ = _extract_sql_ops_from_text(txt)
                for tb in created + written:
                    if tb not in tables_seen:
                        tables_seen.add(tb)
                        irf.tables.append(IRTable(name=tb, fields=[], rel_path=rel_path))
        for ch in reversed(cur.children):
            stack.append(ch)

    irf.call_sites = all_call_sites
    return irf
