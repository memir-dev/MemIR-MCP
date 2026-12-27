"""Canonical <mod>:<Class.func> addressing, cross-file callgraph resolution & symbol slicing."""
from __future__ import annotations

from collections import deque
import io
import os
import posixpath
import re
import tokenize
from typing import Dict, List, Optional, Set, Tuple

from .syntax import IRFile, IRSymbol

_BUILTIN_CALLS = {
    # Python builtins / common stdlib methods
    "print", "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "range",
    "enumerate", "zip", "sorted", "reversed", "min", "max", "sum", "any", "all", "abs", "round",
    "isinstance", "issubclass", "hasattr", "getattr", "setattr", "super", "type", "open",
    "format", "join", "split", "strip", "lstrip", "rstrip", "replace", "lower", "upper",
    "startswith", "endswith", "append", "extend", "insert", "pop", "get", "items", "keys", "values",
    "update", "setdefault", "copy", "clear", "add", "remove", "encode", "decode", "splitlines",
    "read", "write", "close", "flush", "Path", "ValueError", "TypeError", "KeyError", "RuntimeError",
    "OSError", "Exception",
    # JS/TS builtins
    "console.log", "console.error", "console.warn", "JSON.stringify", "JSON.parse",
    "Object.keys", "Object.values", "Object.entries", "Object.freeze", "Object.assign",
    "Array.isArray", "Math.round", "Math.floor", "Math.ceil", "Math.max", "Math.min", "Math.abs",
    "Number", "String", "Boolean", "Error", "Date", "Map", "Set", "Promise", "RegExp",
    "push", "map", "filter", "reduce", "forEach", "find", "some", "every", "includes", "slice",
    "splice", "trim", "toLowerCase", "toUpperCase", "toFixed", "toString", "parseInt", "parseFloat",
    # Lua/Luau builtins
    "pairs", "ipairs", "next", "pcall", "xpcall", "tostring", "tonumber", "typeof", "require",
    "assert", "error", "warn", "select", "rawget", "rawset", "rawequal", "setmetatable", "getmetatable",
    "table.insert", "table.remove", "string.format", "math.floor", "math.clamp", "task.wait",
}

_LANG_FAMILY_MAP = {
    "python": "python",
    "js": "js", "jsx": "js", "ts": "js", "tsx": "js",
    "luau": "lua", "lua": "lua",
    "go": "go",
    "rust": "rust",
    "c": "c", "cpp": "c",
    "csharp": "csharp",
    "java": "java",
    "gdscript": "gdscript",
    "shell": "shell",
    "powershell": "powershell",
}

# Stdlib / Engine API receivers whose methods must NEVER resolve to random local project symbols unless explicitly aliased
_STDLIB_RECEIVERS = frozenset({
    # Lua / Luau / Roblox API
    "os", "math", "table", "string", "task", "coroutine", "bit32", "buffer", "debug", "utf8",
    "Instance", "Vector3", "Vector2", "CFrame", "Color3", "UDim2", "UDim", "NumberSequence",
    "ColorSequence", "NumberRange", "Rect", "Ray", "TweenInfo", "BrickColor", "Enum",
    "TweenService", "RunService", "Debris", "Players", "ReplicatedStorage", "ServerStorage",
    "Workspace", "CollectionService", "HttpService", "DataStoreService", "UserInputService",
    "Lighting", "SoundService", "StarterGui", "MarketplaceService", "PhysicsService",
    "PathfindingService", "TextService", "GuiService", "ContextActionService", "ContentProvider",
    "LocalizationService", "game", "workspace", "script",
    # JS/TS/Browser/Node
    "console", "Math", "JSON", "Object", "Array", "Promise", "Number", "String", "Date",
    "Reflect", "window", "document", "process",
    # Python / Go / Rust stdlib
    "sys", "re", "json", "time", "typing", "pathlib", "itertools", "functools", "collections",
    "subprocess", "threading", "logging", "asyncio", "fmt", "strings", "strconv", "bytes",
    "errors", "context", "sync", "http", "io", "filepath", "std", "vec",
})

# High-collision Engine/OOP method names: only resolve when receiver matches an explicit alias/class/module/import
_GENERIC_ENGINE_METHODS = frozenset({
    "play", "stop", "pause", "resume", "cancel", "create", "new", "destroy", "clone",
    "additem", "findfirstchild", "findfirstchildofclass", "findfirstchildwhichisa", "waitforchild",
    "getchildren", "getdescendants", "getattribute", "setattribute", "getattributes",
    "isa", "isdescendantof", "getfullname", "getservice", "connect", "once", "wait", "disconnect",
    "fire", "fireserver", "fireclient", "fireallclients", "invokeserver", "invokeclient",
    "pivotto", "getpivot", "moveto", "emit", "clear", "reset", "close", "kill", "init", "start",
    "update", "render", "tick", "step", "apply", "run", "build", "bind", "unbind", "show", "hide",
    "enable", "disable", "open", "read", "write", "get", "set", "add", "remove", "delete",
    "push", "pop", "find", "sort", "format", "parse", "load", "save", "clock", "lerp", "ok", "err",
    "to_dict", "from_dict", "tostring", "loadanimation", "clearallchildren",
})

_TEST_MOCK_PATH_RE = re.compile(r"(?:^|[/_.-])(?:tests?|specs?|mocks?|fixtures?|parity|stubs?|fakes?|bench(?:marks?)?)(?:$|[/_.-])", re.I)


def _lang_family(lang: str) -> str:
    return _LANG_FAMILY_MAP.get((lang or "").lower(), (lang or "generic").lower())


def _is_test_or_mock_path(rel_path: str) -> bool:
    return bool(_TEST_MOCK_PATH_RE.search(rel_path.replace("\\", "/")))


def assign_module_keys(files: List[IRFile]) -> None:
    """Assign deterministic, collision-free <mod> keys across the entire repository."""
    stems: Dict[str, List[IRFile]] = {}
    for f in files:
        norm = f.rel_path.replace("\\", "/")
        parts = norm.split("/")
        base = parts[-1]
        stem = base.rsplit(".", 1)[0]
        if stem in ("__init__", "index") and len(parts) >= 2:
            key = parts[-2]
        else:
            key = stem
        stems.setdefault(key, []).append(f)

    for base_key, group in stems.items():
        if len(group) == 1:
            group[0].mod_key = base_key
            continue
        # Disambiguate colliding stems by prepending parent directory segments until unique
        depth = 1
        while True:
            cand: Dict[str, List[IRFile]] = {}
            for f in group:
                parts = f.rel_path.replace("\\", "/").split("/")
                stem = parts[-1].rsplit(".", 1)[0]
                if stem in ("__init__", "index") and len(parts) >= 2:
                    segs = parts[max(0, len(parts) - 1 - depth):-1]
                else:
                    segs = parts[max(0, len(parts) - 1 - depth):-1] + [stem]
                k = "/".join(segs) if segs else stem
                cand.setdefault(k, []).append(f)
            if all(len(v) == 1 for v in cand.values()) or depth >= 6:
                for k, flist in cand.items():
                    for idx, f in enumerate(flist):
                        f.mod_key = k if idx == 0 else "%s#%d" % (k, idx + 1)
                break
            depth += 1

    # Populate canonical sym_id on every symbol
    for f in files:
        for s in f.symbols:
            s.sym_id = "%s:%s" % (f.mod_key, s.local_key)


def build_callgraph(files: List[IRFile]) -> Dict[str, IRSymbol]:
    """Resolve cross-file callers (<) and callees (>) deterministically."""
    assign_module_keys(files)

    by_id: Dict[str, IRSymbol] = {}
    by_local: Dict[str, List[IRSymbol]] = {}
    by_name: Dict[str, List[IRSymbol]] = {}
    by_file_name: Dict[Tuple[str, str], List[IRSymbol]] = {}
    by_file_cls_method: Dict[Tuple[str, str, str], IRSymbol] = {}
    mod_to_file: Dict[str, IRFile] = {}
    mod_to_files_low: Dict[str, List[IRFile]] = {}
    by_dir_name: Dict[Tuple[str, str], List[IRSymbol]] = {}
    rel_to_lang_fam: Dict[str, str] = {}
    rel_is_test_mock: Dict[str, bool] = {}

    for f in files:
        fam = _lang_family(f.lang)
        rel_to_lang_fam[f.rel_path] = fam
        rel_is_test_mock[f.rel_path] = _is_test_or_mock_path(f.rel_path)
        mod_to_file[f.mod_key] = f
        short_mod = f.mod_key.rsplit("/", 1)[-1]
        mod_to_file.setdefault(short_mod, f)
        mod_to_files_low.setdefault(f.mod_key.lower(), []).append(f)
        mod_to_files_low.setdefault(short_mod.lower(), []).append(f)
        stem = os.path.splitext(os.path.basename(f.rel_path))[0].lower()
        if stem not in ("__init__", "index", "init"):
            mod_to_files_low.setdefault(stem, []).append(f)
        fdir = os.path.dirname(f.rel_path.replace("\\", "/")).lower()
        for s in f.symbols:
            by_id[s.sym_id] = s
            by_local.setdefault(s.local_key, []).append(s)
            by_name.setdefault(s.name, []).append(s)
            by_file_name.setdefault((f.rel_path, s.name), []).append(s)
            by_dir_name.setdefault((fdir, s.name), []).append(s)
            if s.cls_name:
                by_file_cls_method[(f.rel_path, s.cls_name, s.name)] = s

    # Map barrel/facade files (index.ts, index.cjs, __init__.py, init.luau) -> re-exported IRFiles
    rel_low_to_file: Dict[str, IRFile] = {f.rel_path.replace("\\", "/").lower(): f for f in files}
    _REL_EXTS = (
        "", ".ts", ".tsx", ".js", ".jsx", ".cjs", ".mjs", ".py", ".luau", ".lua",
        "/index.ts", "/index.tsx", "/index.js", "/index.cjs", "/index.mjs", "/__init__.py", "/init.luau",
    )

    def _resolve_relative_file(from_rel: str, spec: str, caller_fam: str) -> Optional[IRFile]:
        s = (spec or "").strip().replace("\\", "/")
        if not s or not s.startswith("."):
            return None
        fdir = posixpath.dirname(from_rel.replace("\\", "/"))
        joined = posixpath.normpath(posixpath.join(fdir, s)) if fdir else posixpath.normpath(s)
        joined_low = joined.lstrip("./").lower()
        hit = rel_low_to_file.get(joined_low)
        if hit is not None and rel_to_lang_fam.get(hit.rel_path) == caller_fam:
            return hit
        no_ext = re.sub(r"\.(?:py|ts|tsx|js|jsx|mjs|cjs|luau|lua)$", "", joined_low, flags=re.I)
        for ext in _REL_EXTS:
            hit = rel_low_to_file.get(no_ext + ext)
            if hit is not None and rel_to_lang_fam.get(hit.rel_path) == caller_fam:
                return hit
        return None

    barrel_children: Dict[str, List[IRFile]] = {}
    for f in files:
        if not f.reexports:
            continue
        ffam = rel_to_lang_fam[f.rel_path]
        f_dir = os.path.dirname(f.rel_path.replace("\\", "/")).lower()
        kids: List[IRFile] = []
        seen_rp = set()
        for rx in f.reexports:
            rx_raw = rx.strip().replace("\\", "/")
            if not rx_raw:
                continue
            if rx_raw.startswith("."):
                rhit = _resolve_relative_file(f.rel_path, rx_raw, ffam)
                if rhit is not None and rhit.rel_path != f.rel_path and rhit.rel_path not in seen_rp:
                    seen_rp.add(rhit.rel_path)
                    kids.append(rhit)
                    continue
            rx_clean = rx_raw.lstrip("./")
            rx_slash = rx_clean.replace(".", "/") if "/" not in rx_clean else rx_clean
            rx_no_ext = re.sub(r"\.(?:py|ts|tsx|js|jsx|mjs|cjs|luau|lua)$", "", rx_slash, flags=re.I)
            local_hits: List[IRFile] = []
            for base_prefix in ([f_dir + "/"] if f_dir else [""]):
                for cand_rel in (
                    base_prefix + rx_no_ext + ".py",
                    base_prefix + rx_no_ext + "/__init__.py",
                    base_prefix + rx_no_ext + ".ts",
                    base_prefix + rx_no_ext + ".tsx",
                    base_prefix + rx_no_ext + "/index.ts",
                    base_prefix + rx_no_ext + ".js",
                    base_prefix + rx_no_ext + ".cjs",
                    base_prefix + rx_no_ext + ".mjs",
                    base_prefix + rx_no_ext + "/index.js",
                    base_prefix + rx_no_ext + "/index.cjs",
                    base_prefix + rx_no_ext + ".luau",
                    base_prefix + rx_no_ext + "/init.luau",
                ):
                    hit_f = rel_low_to_file.get(cand_rel.lower())
                    if hit_f is not None and hit_f.rel_path != f.rel_path and rel_to_lang_fam[hit_f.rel_path] == ffam:
                        local_hits.append(hit_f)
            if local_hits:
                for cand_f in local_hits:
                    if cand_f.rel_path not in seen_rp:
                        seen_rp.add(cand_f.rel_path)
                        kids.append(cand_f)
                continue
            tok = rx_clean.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
            for cand_f in mod_to_files_low.get(tok, []):
                if cand_f.rel_path != f.rel_path and cand_f.rel_path not in seen_rp and rel_to_lang_fam[cand_f.rel_path] == ffam:
                    seen_rp.add(cand_f.rel_path)
                    kids.append(cand_f)
        if kids:
            barrel_children[f.rel_path] = kids

    def _lookup_all_in_module_file(mf: IRFile, fn_name: str, _depth: int = 0) -> List[IRSymbol]:
        mc = by_file_name.get((mf.rel_path, fn_name), [])
        if len(mc) == 1:
            return [mc[0]]
        if len(mc) > 1:
            top_mc = [c for c in mc if "." not in c.local_key]
            if len(top_mc) == 1:
                return [top_mc[0]]
            return mc[:2]
        if _depth >= 2:
            return []
        kids = barrel_children.get(mf.rel_path)
        if kids:
            khits: List[IRSymbol] = []
            seen_k: Set[str] = set()
            for kf in kids:
                for sub in _lookup_all_in_module_file(kf, fn_name, _depth=_depth + 1):
                    if sub.sym_id not in seen_k:
                        seen_k.add(sub.sym_id)
                        khits.append(sub)
            return khits[:4]
        return []

    def _lookup_in_module_file(mf: IRFile, fn_name: str, _depth: int = 0) -> Optional[IRSymbol]:
        hits_m = _lookup_all_in_module_file(mf, fn_name, _depth=_depth)
        return hits_m[0] if len(hits_m) == 1 else None

    def _resolve_module_spec(from_rel: str, mod_tok: str, caller_fam: str) -> Optional[IRFile]:
        if not mod_tok:
            return None
        if mod_tok.startswith("."):
            rhit = _resolve_relative_file(from_rel, mod_tok, caller_fam)
            if rhit is not None:
                return rhit
        return _find_module_by_token(mod_tok, caller_fam)

    def _norm_route_path(p: str) -> str:
        p2 = (p or "").split("?", 1)[0].split("#", 1)[0].rstrip("/")
        p2 = re.sub(r"\$\{[^}]+\}", ":param", p2)
        p2 = re.sub(r"/:([A-Za-z_]\w*)", "/:param", p2)
        p2 = re.sub(r"/\$([A-Za-z_]\w*)", "/:param", p2)
        return (p2 or "/").lower()

    route_syms_exact: Dict[Tuple[str, str], List[IRSymbol]] = {}
    route_syms_any: Dict[str, List[IRSymbol]] = {}
    for f in files:
        if not f.routes:
            continue
        for s in f.symbols:
            if s.local_key.startswith("route_"):
                parts = s.name.split(" ", 1)
                if len(parts) == 2:
                    rmeth, rpath = parts[0].upper(), _norm_route_path(parts[1])
                    route_syms_exact.setdefault((rmeth, rpath), []).append(s)
                    route_syms_any.setdefault(rpath, []).append(s)

    def _find_module_by_token(mod_tok: str, caller_fam: str) -> Optional[IRFile]:
        if not mod_tok:
            return None
        direct = mod_to_file.get(mod_tok)
        if direct is not None and rel_to_lang_fam.get(direct.rel_path) == caller_fam:
            return direct
        slash_tok = mod_tok.replace("\\", "/").replace(".", "/").strip("/").lower()
        if slash_tok:
            direct_slash = mod_to_file.get(slash_tok)
            if direct_slash is not None and rel_to_lang_fam.get(direct_slash.rel_path) == caller_fam:
                return direct_slash
            exact_low = [cf for cf in mod_to_files_low.get(slash_tok, []) if rel_to_lang_fam.get(cf.rel_path) == caller_fam]
            if len(exact_low) == 1:
                return exact_low[0]
        tail = mod_tok.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower()
        cands = [cf for cf in mod_to_files_low.get(tail, []) if rel_to_lang_fam.get(cf.rel_path) == caller_fam]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1 and slash_tok:
            sfx = "/" + slash_tok + "."
            sfx_init = "/" + slash_tok + "/__init__."
            narrow = [
                cf for cf in cands
                if cf.mod_key.lower() == slash_tok
                or cf.mod_key.lower().endswith("/" + slash_tok)
                or cf.rel_path.replace("\\", "/").lower().startswith(slash_tok + ".")
                or sfx in ("/" + cf.rel_path.replace("\\", "/").lower())
                or sfx_init in ("/" + cf.rel_path.replace("\\", "/").lower())
            ]
            if len(narrow) == 1:
                return narrow[0]
        return None

    # Clear existing edges before resolving
    for s in by_id.values():
        s.callers = []
        s.callees = []

    # Pre-index class declarations (rel_path, cls_short) -> (IRFile, cls_qual, bases) for multi-level inheritance
    cls_defs_by_short: Dict[str, List[Tuple[IRFile, str, List[str]]]] = {}
    file_cls_bases_map: Dict[Tuple[str, str], List[str]] = {}
    for f in files:
        for ck, blist in (f.class_bases or {}).items():
            short_c = ck.rsplit(".", 1)[-1]
            cls_defs_by_short.setdefault(short_c, []).append((f, ck, blist))
            file_cls_bases_map[(f.rel_path, ck)] = blist
            file_cls_bases_map.setdefault((f.rel_path, short_c), blist)

    for f in files:
        fdir = os.path.dirname(f.rel_path.replace("\\", "/")).lower()
        ffam = rel_to_lang_fam[f.rel_path]
        f_is_test = rel_is_test_mock[f.rel_path]
        imp_tokens = set()
        resolved_imp_files: Set[str] = set()
        for imp in f.imports:
            if imp.startswith("."):
                rf = _resolve_relative_file(f.rel_path, imp, ffam)
                if rf is not None:
                    resolved_imp_files.add(rf.rel_path)
                    for kf in barrel_children.get(rf.rel_path, []):
                        resolved_imp_files.add(kf.rel_path)
            for tok in re.split(r"[./\\:]", imp):
                if tok and tok not in ("src", "lib", "app", "mjs", "js", "ts", "cjs", "py", "luau", "lua"):
                    imp_tokens.add(tok)
                    imp_tokens.add(tok.lower())
        aliases = f.import_aliases or {}

        def _filter_cands(cands: List[IRSymbol], allow_test_from_prod: bool = False) -> List[IRSymbol]:
            out_c = [c for c in cands if rel_to_lang_fam.get(c.rel_path) == ffam]
            if not f_is_test and not allow_test_from_prod:
                out_c = [c for c in out_c if not rel_is_test_mock.get(c.rel_path, False)]
            return out_c

        def _resolve_base_method(
            cur_file: IRFile,
            cls_key: str,
            method_name: str,
            _depth: int = 0,
            _visited: Optional[Set[Tuple[str, str]]] = None,
        ) -> Optional[IRSymbol]:
            if _depth >= 4:
                return None
            if _visited is None:
                _visited = set()
            state_k = (cur_file.rel_path, cls_key)
            if state_k in _visited:
                return None
            _visited.add(state_k)
            cur_aliases = cur_file.import_aliases or {}
            bases = (
                file_cls_bases_map.get((cur_file.rel_path, cls_key))
                or file_cls_bases_map.get((cur_file.rel_path, cls_key.rsplit(".", 1)[-1]))
                or []
            )
            for base_ref in bases:
                b_short = base_ref.rsplit(".", 1)[-1]
                # 1. Same file base class
                hit = by_file_cls_method.get((cur_file.rel_path, b_short, method_name))
                if hit is not None:
                    return hit
                if (cur_file.rel_path, b_short) in file_cls_bases_map:
                    rec = _resolve_base_method(cur_file, b_short, method_name, _depth + 1, _visited)
                    if rec is not None:
                        return rec
                # 2. Imported base class module
                al = cur_aliases.get(base_ref) or cur_aliases.get(b_short)
                if al:
                    al_mod = al
                    if "." in al and al.rsplit(".", 1)[-1] == b_short:
                        al_mod = al.rsplit(".", 1)[0]
                    amf = _find_module_by_token(al_mod, ffam)
                    if amf is not None:
                        hit = by_file_cls_method.get((amf.rel_path, b_short, method_name))
                        if hit is not None:
                            return hit
                        # Follow 1-hop barrel if amf is a package __init__.py re-exporting base class
                        for bkid in barrel_children.get(amf.rel_path, []):
                            hit = by_file_cls_method.get((bkid.rel_path, b_short, method_name))
                            if hit is not None:
                                return hit
                            if (bkid.rel_path, b_short) in file_cls_bases_map:
                                rec = _resolve_base_method(bkid, b_short, method_name, _depth + 1, _visited)
                                if rec is not None:
                                    return rec
                        if (amf.rel_path, b_short) in file_cls_bases_map:
                            rec = _resolve_base_method(amf, b_short, method_name, _depth + 1, _visited)
                            if rec is not None:
                                return rec
                # 3. Unique project base class match
                cands_b = _filter_cands(by_local.get("%s.%s" % (b_short, method_name), []))
                if len(cands_b) == 1:
                    return cands_b[0]
                if len(cands_b) > 1 and imp_tokens:
                    imp_b = [
                        c for c in cands_b
                        if c.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower() in imp_tokens
                        or (c.cls_name and c.cls_name.lower() in imp_tokens)
                    ]
                    if len(imp_b) == 1:
                        return imp_b[0]
                # Recurse through unique class definition with same short name
                b_defs = [
                    (bf, bq) for bf, bq, _ in cls_defs_by_short.get(b_short, [])
                    if rel_to_lang_fam.get(bf.rel_path) == ffam and (f_is_test or not rel_is_test_mock.get(bf.rel_path, False))
                ]
                if len(b_defs) == 1:
                    rec = _resolve_base_method(b_defs[0][0], b_defs[0][1], method_name, _depth + 1, _visited)
                    if rec is not None:
                        return rec
            return None

        for s in f.symbols:
            resolved_out: List[str] = []
            seen_out = set()
            matched_route_paths: Set[str] = set()

            def _emit_target(t_sym: Optional[IRSymbol]) -> None:
                if t_sym is not None and t_sym.sym_id != s.sym_id and t_sym.sym_id not in seen_out:
                    seen_out.add(t_sym.sym_id)
                    resolved_out.append(t_sym.sym_id)

            for raw in s.raw_calls:
                if raw.startswith("@sql:"):
                    continue
                if raw.startswith("@route:"):
                    rparts = raw.split(":", 2)
                    if len(rparts) == 3:
                        rmeth, rpath_raw = rparts[1].upper(), _norm_route_path(rparts[2])
                        if rmeth != "ANY":
                            rhits = route_syms_exact.get((rmeth, rpath_raw), [])
                            if rhits:
                                matched_route_paths.add(rpath_raw)
                                for rh in rhits[:3]:
                                    _emit_target(rh)
                        elif rpath_raw not in matched_route_paths:
                            for rh in route_syms_any.get(rpath_raw, [])[:3]:
                                _emit_target(rh)
                    continue

                target: Optional[IRSymbol] = None

                if "." in raw:
                    left, right = raw.rsplit(".", 1)
                    left_head = left.rsplit(".", 1)[-1]
                    # 0. Explicit import alias (e.g. `const db = require('./database/index.cjs')` -> `db.createSubmission()`)
                    aliased_mod = aliases.get(left) or aliases.get(left_head)
                    if aliased_mod:
                        am_spec = aliased_mod.split("::", 1)[0]
                        amf = _resolve_module_spec(f.rel_path, am_spec, ffam)
                        if amf is not None:
                            multi_t = _lookup_all_in_module_file(amf, right)
                            if multi_t:
                                for mt in multi_t:
                                    _emit_target(mt)
                                continue
                    # Skip stdlib/engine API receivers (os.clock, TweenService:Create, Debris:AddItem, table.insert, etc.)
                    if target is None and not aliased_mod and left_head in _STDLIB_RECEIVERS:
                        continue
                    # 1. super.m -> base class method; self.m / this.m / cls.m -> same-class or inherited method
                    if target is None and left == "super" and s.cls_name:
                        target = _resolve_base_method(f, s.cls_name, right)
                    if target is None and left in ("self", "this", "cls") and s.cls_name:
                        target = by_file_cls_method.get((f.rel_path, s.cls_name, right))
                        if target is None:
                            target = _resolve_base_method(f, s.cls_name, right)
                    # 2. Class.method exact local match (same lang family; prod ignores unimported test mocks)
                    if target is None:
                        cands = _filter_cands(by_local.get("%s.%s" % (left_head, right), []))
                        if len(cands) == 1:
                            target = cands[0]
                    # Skip generic builtin method names for fuzzy module/name-only fallback
                    if target is None and right in _BUILTIN_CALLS:
                        continue
                    # 3. mod.fn match (with 2-hop barrel re-export support, same lang family)
                    if target is None:
                        mf = _find_module_by_token(left_head, ffam)
                        if mf is not None and (f_is_test or not rel_is_test_mock.get(mf.rel_path, False) or left_head.lower() in imp_tokens):
                            multi_t = _lookup_all_in_module_file(mf, right)
                            if multi_t:
                                for mt in multi_t:
                                    _emit_target(mt)
                                continue
                    # 4. Fallback on method name only
                    if target is None:
                        cands = _filter_cands(by_name.get(right, []))
                        is_generic_meth = right.lower() in _GENERIC_ENGINE_METHODS
                        if resolved_imp_files and cands:
                            exact_imp = [c for c in cands if c.rel_path in resolved_imp_files]
                            if exact_imp:
                                for mt in exact_imp[:3]:
                                    _emit_target(mt)
                                continue
                        if imp_tokens and cands:
                            imp_hits = [
                                c for c in cands
                                if c.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower() in imp_tokens
                                or (c.cls_name and c.cls_name.lower() in imp_tokens)
                            ]
                            if len(imp_hits) == 1:
                                target = imp_hits[0]
                        if target is None and not is_generic_meth and len(cands) == 1:
                            target = cands[0]
                        if target is None and not is_generic_meth and 2 <= len(cands) <= 8:
                            cand_cls_set = {c.cls_name.rsplit(".", 1)[-1] for c in cands if c.cls_name}
                            if len(cand_cls_set) == len(cands):
                                roots = [
                                    c for c in cands
                                    if not any(
                                        b.rsplit(".", 1)[-1] in cand_cls_set
                                        for b in (file_cls_bases_map.get((c.rel_path, c.cls_name or "")) or [])
                                    )
                                ]
                                if len(roots) == 1:
                                    target = roots[0]
                else:
                    # Bare call fn()
                    if raw in _BUILTIN_CALLS and raw not in aliases and not by_file_name.get((f.rel_path, raw)):
                        continue
                    # 0. Explicit symbol import alias (`../scoring.cjs::resolveProblemSubmission` or `pricing.compute_total`)
                    al_spec = aliases.get(raw)
                    if al_spec:
                        if "::" in al_spec:
                            al_mod, al_sym = al_spec.split("::", 1)
                        elif "." in al_spec and not al_spec.startswith("."):
                            al_mod, al_sym = al_spec.rsplit(".", 1)
                        else:
                            al_mod, al_sym = al_spec, raw
                        if al_mod and al_sym:
                            amf = _resolve_module_spec(f.rel_path, al_mod, ffam)
                            if amf is not None:
                                multi_t = _lookup_all_in_module_file(amf, al_sym)
                                if multi_t:
                                    for mt in multi_t:
                                        _emit_target(mt)
                                    continue
                            cands_al = _filter_cands(by_name.get(al_sym, []), allow_test_from_prod=True)
                            if len(cands_al) == 1:
                                target = cands_al[0]
                    # 1. Same file first
                    if target is None:
                        same = by_file_name.get((f.rel_path, raw), [])
                        if len(same) == 1:
                            target = same[0]
                        elif len(same) > 1:
                            top_same = [c for c in same if "." not in c.local_key]
                            if len(top_same) == 1:
                                target = top_same[0]
                    if target is None and raw in _BUILTIN_CALLS:
                        continue
                    # 2. Exact relative imported module disambiguation FIRST
                    if target is None:
                        cands = _filter_cands(by_name.get(raw, []))
                        is_generic_bare = raw.lower() in _GENERIC_ENGINE_METHODS
                        if resolved_imp_files and cands:
                            exact_imp = [c for c in cands if c.rel_path in resolved_imp_files]
                            if exact_imp:
                                for mt in exact_imp[:3]:
                                    _emit_target(mt)
                                continue
                        if imp_tokens and cands:
                            imp_hits = [
                                c for c in cands
                                if c.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower() in imp_tokens
                                or c.name.lower() in imp_tokens
                            ]
                            if len(imp_hits) == 1:
                                target = imp_hits[0]
                        if target is None and not is_generic_bare and len(cands) == 1:
                            target = cands[0]
                        # 3. Same-directory / same-package unique match
                        if target is None and not is_generic_bare and len(cands) > 1:
                            dir_hits = [c for c in _filter_cands(by_dir_name.get((fdir, raw), [])) if c.rel_path != f.rel_path]
                            if len(dir_hits) == 1:
                                target = dir_hits[0]

                _emit_target(target)

            s.callees = resolved_out
            for tid in resolved_out:
                tgt = by_id.get(tid)
                if tgt is not None and s.sym_id not in tgt.callers:
                    tgt.callers.append(s.sym_id)

    # Sort caller/callee lists deterministically (production code before test files, then hotter symbols)
    def _is_test_id(cid: str) -> int:
        sym = by_id.get(cid)
        rp = sym.rel_path if sym else cid
        return 1 if _is_test_or_mock_path(rp) else 0

    for s in by_id.values():
        s.callers.sort(key=lambda cid: (_is_test_id(cid), -len(by_id[cid].callers) if cid in by_id else 0, cid))
        s.callees.sort(key=lambda cid: (_is_test_id(cid), -len(by_id[cid].callers) if cid in by_id else 0, cid))

    return by_id


_LINE_SPEC_RE = re.compile(r"^(.+):(\d+)(?:-(\d+))?$")
_SLICE_HDR_RE = re.compile(r"^#\s+(.+?)\s+L(\d+)-(\d+)\s+\(of\s+(\d+)\)")
_SLICE_TRUNC_RE = re.compile(r"^\[truncated at L(\d+); (\d+) more lines — call with (.+?):(\d+)-(\d+) or ")
_SLICE_LN_RE = re.compile(r"^(\d+):")


def _format_slice_lines(
    root_abs: str,
    full: str,
    start: int,
    end: int,
    sym_end: Optional[int] = None,
) -> str:
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError as exc:
        return "[error] %s" % exc
    total = len(lines)
    s_idx = max(1, min(start, total)) if total else 1
    e_idx = max(s_idx, min(end, total)) if total else 0
    rel_disp = os.path.relpath(full, root_abs).replace("\\", "/")
    out = ["# %s L%d-%d (of %d)" % (rel_disp, s_idx, e_idx, total)]
    for i in range(s_idx, e_idx + 1):
        out.append("%d: %s" % (i, lines[i - 1].rstrip("\r\n")))
    if sym_end is not None and total:
        full_sym_end = min(sym_end, total)
        if e_idx < full_sym_end:
            rem = full_sym_end - e_idx
            needed = full_sym_end - s_idx + 1
            out.append(
                "[truncated at L%d; %d more lines — call with %s:%d-%d or max_lines=%d]"
                % (e_idx, rem, rel_disp, e_idx + 1, full_sym_end, needed)
            )
    return "\n".join(out)


def cap_slice_to_bytes(text: str, max_bytes: int) -> str:
    """Cap a formatted slice to <= max_bytes UTF-8 with an explicit line-aware truncation note."""
    from .syntax import slice_utf8_bytes

    if max_bytes <= 0:
        return ""
    if len(text.encode("utf-8", "replace")) <= max_bytes:
        return text
    lines = text.splitlines()
    if not lines:
        return slice_utf8_bytes(text, max_bytes)
    hm = _SLICE_HDR_RE.match(lines[0])
    if not hm:
        return slice_utf8_bytes(text, max_bytes)
    rel_disp = hm.group(1)
    s_idx = int(hm.group(2))
    full_end = int(hm.group(3))
    tm = _SLICE_TRUNC_RE.match(lines[-1])
    if tm:
        full_end = max(full_end, int(tm.group(5)))
        lines = lines[:-1]

    sample_note = "\n[truncated at L%d; %d more lines — call with %s:%d-%d or max_chars=24000]" % (
        full_end, full_end, rel_disp, full_end, full_end
    )
    budget = max(80, max_bytes - len(sample_note.encode("utf-8")))
    kept = [lines[0]]
    used = len(lines[0].encode("utf-8", "replace"))
    last_ln = s_idx
    for ln in lines[1:]:
        need = len(ln.encode("utf-8", "replace")) + 1
        if used + need > budget:
            break
        kept.append(ln)
        used += need
        lm = _SLICE_LN_RE.match(ln)
        if lm:
            last_ln = int(lm.group(1))
    rem = max(1, full_end - last_ln)
    next_s = min(full_end, last_ln + 1)
    kept.append(
        "[truncated at L%d; %d more lines — call with %s:%d-%d or max_chars=24000]"
        % (last_ln, rem, rel_disp, next_s, full_end)
    )
    out = "\n".join(kept)
    if len(out.encode("utf-8", "replace")) > max_bytes:
        return slice_utf8_bytes(out, max_bytes)
    return out


def split_file_and_symbol_spec(target: str) -> Optional[Tuple[str, str]]:
    """Split 'path/to/file.luau:Class.fn' or 'C:/repo/file.py:fn' -> (file_part, sym_part), ignoring line ranges."""
    t = (target or "").strip()
    if not t or _LINE_SPEC_RE.match(t):
        return None
    drive, rest = os.path.splitdrive(t)
    if ":" not in rest:
        return None
    left_rest, sym_part = rest.rsplit(":", 1)
    file_part = (drive + left_rest).strip()
    sym_part = sym_part.strip()
    if not file_part or not sym_part:
        return None
    return file_part, sym_part


def _match_symbol_in_file(symbols: List[IRSymbol], sym_part: str) -> Tuple[Optional[IRSymbol], Optional[str]]:
    """Match sym_part ('Class.fn' or 'fn') against one file's extracted symbols without suffix hijack."""
    exact_local = [s for s in symbols if s.local_key == sym_part]
    if len(exact_local) == 1:
        return exact_local[0], None
    if len(exact_local) > 1:
        # Conditional if/else redefinitions share identical local_key; return first rather than spurious ambiguity
        if len({s.local_key for s in exact_local}) == 1:
            return exact_local[0], None
        return None, "Ambiguous symbol %r; specify one of: %s" % (sym_part, ", ".join(s.local_key for s in exact_local[:6]))

    exact_name = [s for s in symbols if s.name == sym_part]
    if len(exact_name) == 1:
        return exact_name[0], None
    if len(exact_name) > 1:
        top_exact = [s for s in exact_name if "." not in s.local_key]
        if len(top_exact) == 1:
            return top_exact[0], None
        return None, "Ambiguous symbol %r; specify one of: %s" % (sym_part, ", ".join(s.local_key for s in exact_name[:6]))

    s_low = sym_part.lower()
    ci_local = [s for s in symbols if s.local_key.lower() == s_low]
    if len(ci_local) == 1:
        return ci_local[0], None
    if len(ci_local) > 1:
        if len({s.local_key.lower() for s in ci_local}) == 1:
            return ci_local[0], None
        return None, "Ambiguous symbol %r; specify one of: %s" % (sym_part, ", ".join(s.local_key for s in ci_local[:6]))

    ci_name = [s for s in symbols if s.name.lower() == s_low]
    if len(ci_name) == 1:
        return ci_name[0], None
    if len(ci_name) > 1:
        return None, "Ambiguous symbol %r; specify one of: %s" % (sym_part, ", ".join(s.local_key for s in ci_name[:6]))

    suffix = [s for s in symbols if s.local_key.lower().endswith("." + s_low)]
    if len(suffix) == 1:
        return suffix[0], None
    if len(suffix) > 1:
        return None, "Ambiguous symbol %r; specify one of: %s" % (sym_part, ", ".join(s.local_key for s in suffix[:6]))
    return None, None


def try_fast_single_file_slice(root: str, target: str, max_lines: int = 200) -> Optional[str]:
    """O(1) single-file fast path for 'file:L1-L2' and 'path/to/file.ext:fn' (avoids full-repo scan)."""
    from .cache import ensure_within_root
    from .extractor import CODE_EXT_LANG, extract_file

    t = (target or "").strip()
    if not t:
        return "[error] Empty slice target."
    root_abs = os.path.abspath(root)

    # 1. Explicit file:L1[-L2]
    m = _LINE_SPEC_RE.match(t)
    if m:
        rel = m.group(1)
        s = max(1, int(m.group(2)))
        e = max(s, int(m.group(3))) if m.group(3) else min(s + 59, s + max_lines - 1)
        try:
            full = ensure_within_root(root_abs, rel, block_git=True)
        except ValueError as exc:
            return "[error] %s" % str(exc).replace("Blocked path", "Blocked read")
        if not os.path.isfile(full):
            return "[missing file] %s" % rel
        return _format_slice_lines(root_abs, full, s, e)

    # 2. Explicit path/to/file.ext:symbol (only when left side looks like a file path or exists directly)
    pair = split_file_and_symbol_spec(t)
    if not pair:
        return None
    file_part, sym_part = pair
    looks_like_path = ("." in os.path.basename(file_part)) or ("/" in file_part) or ("\\" in file_part)
    if not looks_like_path:
        return None
    try:
        full = ensure_within_root(root_abs, file_part, block_git=True)
    except ValueError as exc:
        return "[error] %s" % str(exc).replace("Blocked path", "Blocked read")

    if not os.path.isfile(full):
        _, ext = os.path.splitext(file_part)
        if ext.lower() in CODE_EXT_LANG and ("/" in file_part or "\\" in file_part):
            return "[missing file] %s" % file_part
        return None

    rel = os.path.relpath(full, root_abs).replace("\\", "/")
    ir_file = extract_file(root_abs, rel)
    if ir_file is None:
        if not looks_like_path:
            return None
        return "[error] Unsupported or unreadable file for symbol slicing: %s" % rel
    hit, ambig_err = _match_symbol_in_file(ir_file.symbols, sym_part)
    if hit is not None:
        end = min(hit.end_line, hit.start_line + max_lines - 1)
        return _format_slice_lines(root_abs, full, hit.start_line, end, sym_end=hit.end_line)
    if ambig_err:
        return "[error] %s in %s" % (ambig_err, rel)
    # Fallback: class with methods recorded in ir_file.class_spans
    c_span = (ir_file.class_spans or {}).get(sym_part)
    if c_span is None and ir_file.class_spans:
        s_low = sym_part.lower()
        ci_cls = [sp for ck, sp in ir_file.class_spans.items() if ck.lower() == s_low]
        if len(ci_cls) == 1:
            c_span = ci_cls[0]
    if c_span is not None:
        c_start, c_end = c_span
        end = min(c_end, c_start + max_lines - 1)
        return _format_slice_lines(root_abs, full, c_start, end, sym_end=c_end)
    avail = ", ".join(s.local_key for s in ir_file.symbols[:8])
    return "[error] Symbol %r not found in %s%s" % (sym_part, rel, (" (available: %s)" % avail) if avail else "")


def _resolve_slice_target_full(
    root: str,
    target: str,
    by_id: Dict[str, IRSymbol],
    max_lines: int = 200,
) -> Tuple[Optional[str], int, int, Optional[int], Optional[str]]:
    """Resolve slice target returning (rel_path, start, end, sym_end_or_None, err)."""
    t = (target or "").strip()
    if not t:
        return None, 0, 0, None, "Empty slice target."

    # 1. Explicit file:line[-end] format
    m = _LINE_SPEC_RE.match(t)
    if m:
        p = m.group(1)
        s = max(1, int(m.group(2)))
        e = max(s, int(m.group(3))) if m.group(3) else min(s + 59, s + max_lines - 1)
        return p, s, e, None, None

    # 2. Exact canonical symbol ID (e.g. engine:WorkflowEngine.move_task)
    if t in by_id:
        sym = by_id[t]
        end = min(sym.end_line, sym.start_line + max_lines - 1)
        return sym.rel_path, sym.start_line, end, sym.end_line, None

    # 2b. Relative file path + symbol name (e.g. src/core/engine.py:create_order or .github/ci.py:run)
    pair = split_file_and_symbol_spec(t)
    if pair:
        file_part, sym_part = pair
        norm_fp = re.sub(r"^(?:\./)+", "", file_part.replace("\\", "/")).lstrip("/").lower()
        file_syms = [
            s for s in by_id.values()
            if s.rel_path.replace("\\", "/").lower() == norm_fp
            or s.rel_path.replace("\\", "/").lower().endswith("/" + norm_fp)
        ]
        if file_syms:
            hit, ambig_err = _match_symbol_in_file(file_syms, sym_part)
            if hit is not None:
                return hit.rel_path, hit.start_line, min(hit.end_line, hit.start_line + max_lines - 1), hit.end_line, None
            if ambig_err:
                return None, 0, 0, None, ambig_err

    # 3. Suffix / case-insensitive unique match (e.g. WorkflowEngine.move_task or move_task)
    t_low = t.lower()
    exact_local = [s for s in by_id.values() if s.local_key.lower() == t_low or s.sym_id.lower() == t_low]
    if len(exact_local) == 1:
        sym = exact_local[0]
        return sym.rel_path, sym.start_line, min(sym.end_line, sym.start_line + max_lines - 1), sym.end_line, None

    bare_hits = [s for s in by_id.values() if s.name.lower() == t_low]
    if len(bare_hits) == 1:
        sym = bare_hits[0]
        return sym.rel_path, sym.start_line, min(sym.end_line, sym.start_line + max_lines - 1), sym.end_line, None
    if len(bare_hits) > 1 or len(exact_local) > 1:
        cands = (exact_local or bare_hits)[:6]
        return None, 0, 0, None, "Ambiguous symbol %r; specify one of: %s" % (t, ", ".join(c.sym_id for c in cands))

    return None, 0, 0, None, "Symbol or range not found: %r" % (t,)


def resolve_slice_target(
    root: str,
    target: str,
    by_id: Dict[str, IRSymbol],
    max_lines: int = 200,
) -> Tuple[Optional[str], int, int, Optional[str]]:
    """Resolve 'path/to/file.py:10-40', 'path/to/file.py:fn', OR canonical symbol ID 'mod:Class.func'."""
    rel, start, end, _sym_end, err = _resolve_slice_target_full(root, target, by_id, max_lines=max_lines)
    return rel, start, end, err


def read_slice_text(root: str, target: str, by_id: Dict[str, IRSymbol], max_lines: int = 200) -> str:
    """Read exact line range or canonical symbol body safely within workspace root (symlink & .git safe)."""
    from .cache import ensure_within_root

    rel, start, end, sym_end, err = _resolve_slice_target_full(root, target, by_id, max_lines=max_lines)
    if err or not rel:
        return "[error] %s" % (err or "unresolved target")
    root_abs = os.path.abspath(root)
    try:
        full = ensure_within_root(root_abs, rel, block_git=True)
    except ValueError as exc:
        msg = str(exc).replace("Blocked path", "Blocked read")
        return "[error] %s" % msg
    if not os.path.isfile(full):
        return "[missing file] %s" % rel
    return _format_slice_lines(root_abs, full, start, end, sym_end=sym_end)


def allocate_waterfill_budgets(texts: List[str], max_chars: int, min_share: int = 350) -> List[int]:
    """Water-filling UTF-8 byte budget: short blocks keep exact length, remainder flows to longer blocks."""
    n = len(texts)
    if n == 0:
        return []
    lengths = [len(t.encode("utf-8", "replace")) for t in texts]
    alloc = [0] * n
    rem_idx = list(range(n))
    rem_budget = max(min_share * n, int(max_chars) - 24 * n)
    while rem_idx:
        fair = max(min_share, rem_budget // len(rem_idx))
        settled = [i for i in rem_idx if lengths[i] <= fair]
        if not settled:
            per = max(min_share, rem_budget // len(rem_idx))
            for i in rem_idx:
                alloc[i] = per
            break
        for i in settled:
            alloc[i] = lengths[i]
            rem_budget = max(0, rem_budget - lengths[i])
        rem_idx = [i for i in rem_idx if i not in settled]
    return alloc


def read_slices_batch(
    root: str,
    targets: List[str],
    by_id: Dict[str, IRSymbol],
    max_lines: int = 200,
    max_chars: int = 8800,
    precomputed: Optional[Dict[str, str]] = None,
) -> str:
    """Read multiple canonical symbol IDs, 'path/file.ext:fn', or 'file:L1-L2' ranges in 1 call within max_chars."""
    from .syntax import slice_utf8_bytes

    cleaned: List[str] = []
    for raw in targets or []:
        for part in str(raw).split(","):
            p = part.strip()
            if p and p not in cleaned:
                cleaned.append(p)
    if not cleaned:
        return "[error] No slice targets provided."
    pre = precomputed or {}
    if len(cleaned) == 1:
        txt = pre.get(cleaned[0])
        if txt is None:
            txt = read_slice_text(root, cleaned[0], by_id, max_lines=max_lines)
        return cap_slice_to_bytes(txt, max_chars)

    raw_texts: List[str] = []
    for tgt in cleaned[:12]:
        txt = pre.get(tgt)
        if txt is None:
            txt = read_slice_text(root, tgt, by_id, max_lines=max_lines)
        raw_texts.append(txt)
    budgets = allocate_waterfill_budgets(raw_texts, max_chars=max_chars, min_share=350)
    blocks = [cap_slice_to_bytes(txt, cap) for txt, cap in zip(raw_texts, budgets)]
    return slice_utf8_bytes("\n\n".join(blocks), max_chars)


def _find_python_call_lines(content: str, bare_name: str) -> Optional[Set[int]]:
    """Use Python stdlib tokenize to locate real `bare_name(` call lines, skipping all docstrings, strings & comments."""
    try:
        tokens = [
            tok for tok in tokenize.generate_tokens(io.StringIO(content).readline)
            if tok.type not in (tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.COMMENT, tokenize.ENCODING, tokenize.ENDMARKER)
        ]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    hit_lines: Set[int] = set()
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok.type == tokenize.NAME and tok.string == bare_name:
            if i > 0 and tokens[i - 1].type == tokenize.NAME and tokens[i - 1].string in ("def", "class"):
                continue
            if i + 1 < n and tokens[i + 1].type == tokenize.OP and tokens[i + 1].string == "(":
                hit_lines.add(tok.start[0])
    return hit_lines


_RUST_CHAR_LIT_RE = re.compile(r"'(?:\\(?:u\{[0-9A-Fa-f_]+\}|x[0-9A-Fa-f]{2}|.)|[^'\\])'")


def _strip_comments_and_strings_lines(lines: List[str], lang: str) -> List[str]:
    """Strip block/line comments & string literals per line (preserving line indices) for non-Python call-site scanning."""
    is_lua = lang in ("lua", "luau")
    is_hash = lang in ("python", "shell", "powershell", "gdscript")
    has_triple = lang in ("python", "gdscript")
    is_rust = lang == "rust"
    out: List[str] = []
    in_c_block = False
    lua_eq: Optional[int] = None  # None when not inside --[=[ ... ]=] or [=[ ... ]=]
    py_triple: Optional[str] = None

    for raw in lines:
        buf: List[str] = []
        i = 0
        n = len(raw)
        quote: Optional[str] = None
        while i < n:
            if in_c_block:
                end_idx = raw.find("*/", i)
                if end_idx == -1:
                    break
                in_c_block = False
                i = end_idx + 2
                buf.append(" ")
                continue
            if lua_eq is not None:
                close_seq = "]" + ("=" * lua_eq) + "]"
                end_idx = raw.find(close_seq, i)
                if end_idx == -1:
                    break
                lua_eq = None
                i = end_idx + len(close_seq)
                buf.append(" ")
                continue
            if py_triple is not None:
                end_idx = raw.find(py_triple, i)
                if end_idx == -1:
                    break
                py_triple = None
                i = end_idx + 3
                buf.append(" ")
                continue
            if quote is not None:
                ch = raw[i]
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue

            ch = raw[i]
            if is_lua:
                if raw.startswith("--", i):
                    m_long = re.match(r"--\[(=*)\[", raw[i:])
                    if m_long:
                        lua_eq = len(m_long.group(1))
                        i += len(m_long.group(0))
                        continue
                    break  # single-line Lua comment
                m_lstr = re.match(r"\[(=*)\[", raw[i:]) if ch == "[" else None
                if m_lstr:
                    lua_eq = len(m_lstr.group(1))
                    i += len(m_lstr.group(0))
                    buf.append(" ")
                    continue
            elif is_hash:
                if ch == "#":
                    break
                if has_triple and (raw.startswith('"""', i) or raw.startswith("'''", i)):
                    py_triple = raw[i : i + 3]
                    i += 3
                    buf.append(" ")
                    continue
            else:
                if raw.startswith("//", i):
                    break
                if raw.startswith("/*", i):
                    in_c_block = True
                    i += 2
                    buf.append(" ")
                    continue

            if ch == '"':
                quote = ch
                i += 1
                buf.append(" ")
                continue
            if ch == "'":
                if is_rust:
                    m_rc = _RUST_CHAR_LIT_RE.match(raw, i)
                    if m_rc:
                        i = m_rc.end()
                        buf.append(" ")
                        continue
                    # Rust lifetime token (e.g. 'a, 'static): keep scanning normally!
                    buf.append(ch)
                    i += 1
                    continue
                quote = ch
                i += 1
                buf.append(" ")
                continue

            buf.append(ch)
            i += 1
        out.append("".join(buf))
    return out


def _enclosing_symbol_id(symbols: List[IRSymbol], lineno: int) -> str:
    """Pick the innermost enclosing symbol (preferring fn over cls, smallest span)."""
    best: Optional[IRSymbol] = None
    best_key: Optional[Tuple[int, int, int]] = None
    for s in symbols:
        if s.start_line <= lineno <= s.end_line:
            cand_key = (0 if s.kind == "fn" else 1, s.end_line - s.start_line, -s.start_line)
            if best_key is None or cand_key < best_key:
                best = s
                best_key = cand_key
    return best.sym_id if best is not None else ""


def find_caller_sites(
    root: str,
    files: List[IRFile],
    by_id: Dict[str, IRSymbol],
    target: str,
    max_chars: int = 7800,
    max_sites: Optional[int] = None,
) -> str:
    """Find exact call-site file paths, line numbers, enclosing symbols, and snippets for target (comment/docstring-free)."""
    from .cache import ensure_within_root
    from .syntax import ascii_sanitize, slice_utf8_bytes

    t = (target or "").strip()
    if not t:
        return "[error] Empty callers target."

    # Resolve definition symbol(s)
    defs: List[IRSymbol] = []
    if t in by_id:
        defs = [by_id[t]]
    else:
        pair = split_file_and_symbol_spec(t)
        if pair:
            fp, sp = pair
            norm_fp = re.sub(r"^(?:\./)+", "", fp.replace("\\", "/")).lstrip("/").lower()
            fsyms = [
                s for s in by_id.values()
                if s.rel_path.replace("\\", "/").lower() == norm_fp
                or s.rel_path.replace("\\", "/").lower().endswith("/" + norm_fp)
            ]
            hit, _ = _match_symbol_in_file(fsyms, sp)
            if hit is not None:
                defs = [hit]
    if not defs:
        t_low = t.lower()
        exact = [s for s in by_id.values() if s.sym_id.lower() == t_low or s.local_key.lower() == t_low]
        if exact:
            defs = exact
        else:
            bare = t.rsplit(":", 1)[-1].rsplit(".", 1)[-1].lower()
            defs = [s for s in by_id.values() if s.name.lower() == bare]

    bare_name = defs[0].name if defs else t.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
    def_spans = {(d.rel_path, d.start_line) for d in defs}
    def_files = {d.rel_path for d in defs}
    rel_to_fam = {f.rel_path: _lang_family(f.lang) for f in files}
    def_fams = {rel_to_fam[d.rel_path] for d in defs if d.rel_path in rel_to_fam}
    is_module_fn = bool(defs) and all(d.cls_name is None and d.kind == "fn" for d in defs)

    _generic_path_segs = {"src", "lib", "app", "pkg", "packages", "tests", "test", "__init__"}
    def_leaf_mod_tokens: Set[str] = set()
    def_pkg_mod_tokens: Set[str] = set()
    def_cls_tokens: Set[str] = set()
    for d in defs:
        mod_short = d.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower()
        if mod_short and mod_short not in _generic_path_segs:
            def_leaf_mod_tokens.add(mod_short)
            def_pkg_mod_tokens.add(mod_short)
        parts = d.rel_path.replace("\\", "/").split("/")
        stem = os.path.splitext(parts[-1])[0].lower()
        if stem and stem not in _generic_path_segs:
            def_leaf_mod_tokens.add(stem)
            def_pkg_mod_tokens.add(stem)
        # Immediate parent package only (e.g. 'requests' for src/requests/api.py -> requests.request)
        if len(parts) >= 2:
            parent_seg = parts[-2].lower()
            if parent_seg and parent_seg not in _generic_path_segs:
                def_pkg_mod_tokens.add(parent_seg)
        if d.cls_name:
            def_cls_tokens.add(d.cls_name.rsplit(".", 1)[-1].lower())

    call_re = re.compile(r"(?:\b|[.:])" + re.escape(bare_name) + r"\s*\(")
    attr_call_dot_re = re.compile(r"([A-Za-z_][\w.]*)\s*\.\s*" + re.escape(bare_name) + r"\s*\(")
    attr_call_lua_re = re.compile(r"([A-Za-z_][\w.]*)\s*[.:]\s*" + re.escape(bare_name) + r"\s*\(")
    def_kw_re = re.compile(r"^\s*(?:async\s+)?(?:def|function|local\s+function|func|fn|class)\b")

    root_abs = os.path.abspath(root)
    # Per-file collected raw sites: list of (lineno, enclosing, snip, recv, call_tier)
    sites_by_file: Dict[str, List[Tuple[int, str, str, str, int]]] = {}
    total_sites = 0

    for f in files:
        if def_fams and _lang_family(f.lang) not in def_fams:
            continue

        # Fast path: Python AST call-site index collected once during extract_file (0 disk reads on non-matching files)
        if f.call_sites is not None:
            raw_hits = f.call_sites.get(bare_name)
            if not raw_hits:
                continue
            try:
                full = ensure_within_root(root_abs, f.rel_path, block_git=True)
            except ValueError:
                continue
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.read().splitlines()
            except OSError:
                continue

            f_imp_tokens: Set[str] = set()
            for imp in f.imports:
                for tok in re.split(r"[./\\:]", imp):
                    if tok:
                        f_imp_tokens.add(tok.lower())
            f_aliases = f.import_aliases or {}
            in_def_file = f.rel_path in def_files
            imports_target_cls = bool(def_cls_tokens and (f_imp_tokens & def_cls_tokens))
            imports_target_mod = bool(def_leaf_mod_tokens and (f_imp_tokens & def_leaf_mod_tokens))
            file_relevant = in_def_file or imports_target_cls or imports_target_mod

            seen_ln_recv: Set[Tuple[int, str]] = set()
            for lineno, recv in sorted(raw_hits):
                if (f.rel_path, lineno) in def_spans:
                    continue
                if (lineno, recv) in seen_ln_recv:
                    continue
                seen_ln_recv.add((lineno, recv))
                raw_ln = lines[lineno - 1] if 1 <= lineno <= len(lines) else ""
                stripped = raw_ln.strip()
                enclosing = _enclosing_symbol_id(f.symbols, lineno)
                snip = ascii_sanitize(stripped, allow_utf8_payload=True)
                if len(snip) > 76:
                    snip = snip[:73] + "..."

                if is_module_fn:
                    if not recv:
                        call_tier = 0
                    else:
                        r_head = recv.split(".", 1)[0].lower()
                        al_target = (f_aliases.get(recv) or f_aliases.get(recv.split(".", 1)[0]) or "").lower()
                        al_toks = {tok for tok in re.split(r"[./\\:]", al_target) if tok}
                        if r_head in def_pkg_mod_tokens or bool(al_toks & def_leaf_mod_tokens):
                            call_tier = 1
                        else:
                            call_tier = 2
                else:
                    if file_relevant and not (not in_def_file and not imports_target_cls and recv in ("self", "cls", "super")):
                        call_tier = 0
                    else:
                        call_tier = 1

                sites_by_file.setdefault(f.rel_path, []).append((lineno, enclosing, snip, recv, call_tier))
                total_sites += 1
            continue

        # Fallback path (non-Python files or IRFile loaded without AST call_sites)
        try:
            full = ensure_within_root(root_abs, f.rel_path, block_git=True)
        except ValueError:
            continue
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError:
            continue
        if bare_name not in content:
            continue
        lines = content.splitlines()
        py_hit_lines: Optional[Set[int]] = None
        clean_lines: Optional[List[str]] = None
        if f.lang == "python":
            py_hit_lines = _find_python_call_lines(content, bare_name)
        if py_hit_lines is None:
            clean_lines = _strip_comments_and_strings_lines(lines, f.lang)

        f_imp_tokens = set()
        for imp in f.imports:
            for tok in re.split(r"[./\\:]", imp):
                if tok:
                    f_imp_tokens.add(tok.lower())
        file_relevant = (
            f.rel_path in def_files
            or bool(def_cls_tokens and (f_imp_tokens & def_cls_tokens))
            or bool(def_leaf_mod_tokens and (f_imp_tokens & def_leaf_mod_tokens))
        )

        for idx, raw_ln in enumerate(lines):
            lineno = idx + 1
            if (f.rel_path, lineno) in def_spans:
                continue
            code_ln = clean_lines[idx] if clean_lines is not None else raw_ln
            if py_hit_lines is not None:
                if lineno not in py_hit_lines:
                    continue
            else:
                if not code_ln.strip():
                    continue
                if def_kw_re.match(code_ln) and bare_name in code_ln:
                    continue
                if not call_re.search(code_ln):
                    continue
            stripped = raw_ln.strip()
            enclosing = _enclosing_symbol_id(f.symbols, lineno)
            snip = ascii_sanitize(stripped, allow_utf8_payload=True)
            if len(snip) > 76:
                snip = snip[:73] + "..."
            a_re = attr_call_lua_re if f.lang in ("lua", "luau") else attr_call_dot_re
            am = a_re.search(code_ln)
            recv = am.group(1) if am else ""
            if is_module_fn:
                if not recv:
                    call_tier = 0
                elif recv.split(".", 1)[0].lower() in def_pkg_mod_tokens:
                    call_tier = 1
                else:
                    call_tier = 2
            else:
                call_tier = 0 if file_relevant else 1
            sites_by_file.setdefault(f.rel_path, []).append((lineno, enclosing, snip, recv, call_tier))
            total_sites += 1

    # Collapse repeated call sites inside the same (file, enclosing_symbol, call_tier) so one line covers each caller symbol
    # Entry tuple: (call_tier, is_test, -file_tier_count, rp, lineno, enclosing, snip, recv, extra_in_sym)
    collapsed_entries: List[Tuple[int, int, int, str, int, str, str, str, int]] = []
    for rp, slist in sites_by_file.items():
        is_test = 1 if _is_test_or_mock_path(rp) else 0
        # Count distinct sites per tier in this file for stable ordering
        tier_counts: Dict[int, int] = {}
        for _, _, _, _, ct in slist:
            tier_counts[ct] = tier_counts.get(ct, 0) + 1

        grouped: Dict[Tuple[str, int], List[Tuple[int, str, str, str, int]]] = {}
        order_keys: List[Tuple[str, int]] = []
        mod_seq = 0
        for item in slist:
            lineno, enc, snip, recv, ct = item
            if enc:
                gk = (enc, ct)
            else:
                mod_seq += 1
                gk = ("<mod:%d>" % mod_seq, ct)
            if gk not in grouped:
                grouped[gk] = []
                order_keys.append(gk)
            grouped[gk].append(item)

        for gk in order_keys:
            items = grouped[gk]
            first_ln, enc, snip, recv, ct = items[0]
            extra = len(items) - 1
            collapsed_entries.append((ct, is_test, -tier_counts.get(ct, 1), rp, first_ln, enc, snip, recv, extra))

    collapsed_entries.sort(key=lambda x: (x[0], x[1], x[2], x[3], x[4]))
    prod_files = sum(1 for rp in sites_by_file if not _is_test_or_mock_path(rp))

    out: List[str] = []
    for d in defs[:4]:
        f_obj = next((x for x in files if x.rel_path == d.rel_path), None)
        lc = f_obj.line_count if f_obj else 0
        out.append("def %s (%s L%d-%d of %dL) (%s)" % (d.sym_id, d.rel_path, d.start_line, d.end_line, lc, d.args))
    out.append(
        "callers %s (%d files [%d prod], %d sites) [static heuristic; verify dynamic dispatch/aliases via tests]:"
        % (bare_name, len(sites_by_file), prod_files, total_sites)
    )

    used_bytes = sum(len(ln.encode("utf-8", "replace")) + 1 for ln in out)
    footer_reserve = 56
    budget = max(200, int(max_chars or 7800) - footer_reserve)
    shown_lines = 0
    covered_sites = 0

    for ct, _is_t, _neg_c, rp, lineno, enc, snip, recv, extra in collapsed_entries:
        if max_sites is not None and shown_lines >= max_sites:
            break
        enc_disp = enc
        if enc and enc in by_id and by_id[enc].local_key.startswith("route_"):
            enc_disp = by_id[enc].name
        enc_tag = (" [%s]" % enc_disp) if enc_disp else ""
        attr_tag = ""
        if is_module_fn and recv:
            recv_disp = recv if recv != "." else "<expr>"
            attr_tag = " (attr: %s.%s)" % (recv_disp, bare_name)
        more_tag = (" (+%d)" % extra) if extra > 0 else ""
        line = "  %s:%d%s%s %s%s" % (rp, lineno, enc_tag, attr_tag, snip, more_tag)
        need = len(line.encode("utf-8", "replace")) + 1
        if used_bytes + need > budget and shown_lines > 0:
            break
        out.append(line)
        used_bytes += need
        shown_lines += 1
        covered_sites += 1 + extra

    if total_sites > covered_sites:
        out.append("# +%d more call sites omitted" % (total_sites - covered_sites))
    return slice_utf8_bytes("\n".join(out), max_chars)


def find_impact_radius(
    doc: "IRDocument",
    by_id: Dict[str, IRSymbol],
    target: str,
    max_chars: int = 8800,
) -> str:
    """Compute 2-hop blast radius (Hop 1 direct callers, Hop 2 transitive callers, affected routes & test files)."""
    from .syntax import slice_utf8_bytes

    t = (target or "").strip()
    if not t:
        return "[error] impact requires a symbol name or canonical ID."

    # Resolve candidate target symbol(s)
    hits: List[IRSymbol] = []
    if t in by_id:
        hits = [by_id[t]]
    else:
        pair = split_file_and_symbol_spec(t)
        if pair:
            fp, sp = pair
            norm_fp = re.sub(r"^(?:\./)+", "", fp.replace("\\", "/")).lstrip("/").lower()
            fsyms = [
                s for s in by_id.values()
                if s.rel_path.replace("\\", "/").lower() == norm_fp
                or s.rel_path.replace("\\", "/").lower().endswith("/" + norm_fp)
            ]
            hit, _ = _match_symbol_in_file(fsyms, sp)
            if hit is not None:
                hits = [hit]
    if not hits:
        t_low = t.lower()
        hits = [s for s in by_id.values() if s.local_key.lower() == t_low or s.sym_id.lower() == t_low]
    if not hits:
        bare = t.rsplit(":", 1)[-1].rsplit(".", 1)[-1].lower()
        hits = [s for s in by_id.values() if s.name.lower() == bare]
    if not hits:
        return "impact %s: symbol not found [static heuristic]" % t

    hits.sort(key=lambda s: (-s.hotness, s.sym_id))
    primary = hits[:3]

    def _is_test_path(rp: str) -> bool:
        return _is_test_or_mock_path(rp)

    # Lightweight lazy in-RAM structural indices (0 disk reads, no eager regex over all files)
    rel_to_file: Dict[str, IRFile] = {f.rel_path: f for f in doc.files}
    rel_low_to_file: Dict[str, IRFile] = {f.rel_path.replace("\\", "/").lower(): f for f in doc.files}
    rel_to_fam: Dict[str, str] = {f.rel_path: _lang_family(f.lang) for f in doc.files}
    file_imp_toks_cache: Dict[str, Set[str]] = {}
    _imp_trans = str.maketrans({"/": ".", "\\": ".", ":": "."})

    def _get_file_imp_toks(f: IRFile) -> Set[str]:
        toks = file_imp_toks_cache.get(f.rel_path)
        if toks is None:
            toks = set()
            for imp in f.imports:
                for tok in imp.translate(_imp_trans).split("."):
                    if tok:
                        toks.add(tok.lower())
            file_imp_toks_cache[f.rel_path] = toks
        return toks

    # Build reverse barrel re-export map: child rel_path -> set of package/barrel tokens that re-export it (up to 2 hops)
    _generic_pkg_segs = {"src", "lib", "app", "pkg", "packages", "tests", "test", "__init__", "index", "init"}
    barrel_kids_map: Dict[str, List[IRFile]] = {}
    file_reexp_pkgs: Dict[str, Set[str]] = {}
    subclasses_by_base_low: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    bases_by_file_cls: Dict[Tuple[str, str], List[str]] = {}
    cls_defs_by_short_low: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}

    for f in doc.files:
        ffam = rel_to_fam[f.rel_path]
        if f.class_bases:
            for ck, blist in f.class_bases.items():
                c_short_low = ck.rsplit(".", 1)[-1].lower()
                bases_by_file_cls[(f.rel_path, ck)] = blist
                bases_by_file_cls.setdefault((f.rel_path, ck.rsplit(".", 1)[-1]), blist)
                cls_defs_by_short_low.setdefault((ffam, c_short_low), []).append((f.rel_path, ck))
                for b_ref in blist:
                    b_short_low = b_ref.rsplit(".", 1)[-1].lower()
                    if b_short_low:
                        subclasses_by_base_low.setdefault((ffam, b_short_low), []).append((f.rel_path, ck))
        if f.class_spans:
            for ck in f.class_spans:
                if (f.rel_path, ck) not in bases_by_file_cls:
                    c_short_low = ck.rsplit(".", 1)[-1].lower()
                    cls_defs_by_short_low.setdefault((ffam, c_short_low), []).append((f.rel_path, ck))
        if f.reexports:
            f_dir = os.path.dirname(f.rel_path.replace("\\", "/")).lower()
            kids: List[IRFile] = []
            for rx in f.reexports:
                rx_clean = rx.strip().lstrip("./\\").replace("\\", "/")
                if not rx_clean:
                    continue
                rx_slash = rx_clean.replace(".", "/") if "/" not in rx_clean else rx_clean
                rx_no_ext = re.sub(r"\.(?:py|ts|tsx|js|jsx|mjs|cjs|luau|lua)$", "", rx_slash, flags=re.I)
                pref = (f_dir + "/") if f_dir else ""
                for cand_rel in (
                    pref + rx_no_ext + ".py",
                    pref + rx_no_ext + "/__init__.py",
                    pref + rx_no_ext + ".ts",
                    pref + rx_no_ext + "/index.ts",
                    pref + rx_no_ext + ".js",
                    pref + rx_no_ext + "/index.js",
                ):
                    hf = rel_low_to_file.get(cand_rel.lower())
                    if hf is not None and hf.rel_path != f.rel_path and rel_to_fam[hf.rel_path] == ffam:
                        kids.append(hf)
            if kids:
                barrel_kids_map[f.rel_path] = kids
                b_tok = f.mod_key.rsplit("/", 1)[-1].lower()
                for kf in kids:
                    if b_tok and b_tok not in _generic_pkg_segs:
                        file_reexp_pkgs.setdefault(kf.rel_path, set()).add(b_tok)
    # Propagate 1 extra hop (e.g. pkg/__init__.py -> pkg/sub/__init__.py -> pkg/sub/mod.py)
    for b_rp, kids in barrel_kids_map.items():
        bf = rel_to_file.get(b_rp)
        b_tok = bf.mod_key.rsplit("/", 1)[-1].lower() if bf else ""
        if not b_tok or b_tok in _generic_pkg_segs:
            continue
        for kf in kids:
            for gkf in barrel_kids_map.get(kf.rel_path, []):
                file_reexp_pkgs.setdefault(gkf.rel_path, set()).add(b_tok)

    def _file_imports_target_cls(sub_file: IRFile, target_rel: str, target_cls_short_low: str) -> bool:
        """Return True if sub_file plausibly imports target_cls from target_rel (prevents unrelated same-name class collisions)."""
        if sub_file.rel_path == target_rel:
            return True
        target_stem = os.path.splitext(os.path.basename(target_rel))[0].lower()
        target_reexps = file_reexp_pkgs.get(target_rel, set())
        f_imps = _get_file_imp_toks(sub_file)
        if target_cls_short_low not in f_imps:
            # Might be imported as `mod.Base`
            if target_stem and target_stem not in _generic_pkg_segs and target_stem in f_imps:
                return True
            return False
        # Check explicit alias target if present
        for k_al, v_al in (sub_file.import_aliases or {}).items():
            if k_al.lower() == target_cls_short_low or v_al.rsplit(".", 1)[-1].lower() == target_cls_short_low:
                v_toks = {t.lower() for t in v_al.translate(_imp_trans).split(".") if t}
                if target_stem and target_stem not in _generic_pkg_segs and target_stem in v_toks:
                    return True
                if target_reexps and (target_reexps & v_toks):
                    return True
                # Imported from a completely different explicit module -> mismatch
                return False
        if target_stem and target_stem not in _generic_pkg_segs and target_stem in f_imps:
            return True
        if target_reexps and (target_reexps & f_imps):
            return True
        return False

    def _collect_subclass_pairs(target_rel: str, cls_name: str) -> Set[Tuple[str, str]]:
        """Return (rel_path, cls_qual) pairs of cls_name and verified transitive subclasses (depth <= 4)."""
        t_fam = rel_to_fam.get(target_rel, "python")
        found: Set[Tuple[str, str]] = {(target_rel, cls_name)}
        frontier: List[Tuple[str, str]] = [(target_rel, cls_name)]
        for _ in range(4):
            nxt: List[Tuple[str, str]] = []
            for cur_rp, cur_ck in frontier:
                cur_short_low = cur_ck.rsplit(".", 1)[-1].lower()
                is_unique_cls = len(cls_defs_by_short_low.get((t_fam, cur_short_low), [])) <= 1
                for sub_rp, sub_q in subclasses_by_base_low.get((t_fam, cur_short_low), []):
                    pair = (sub_rp, sub_q)
                    if pair in found:
                        continue
                    sub_f = rel_to_file.get(sub_rp)
                    if sub_f is None:
                        continue
                    if is_unique_cls or _file_imports_target_cls(sub_f, cur_rp, cur_short_low):
                        found.add(pair)
                        nxt.append(pair)
            if not nxt:
                break
            frontier = nxt
        return found

    def _collect_ancestor_pairs(target_rel: str, cls_name: str) -> Set[Tuple[str, str]]:
        """Return (rel_path, cls_qual) pairs of verified transitive base classes of (target_rel, cls_name) (depth <= 4)."""
        t_fam = rel_to_fam.get(target_rel, "python")
        anc: Set[Tuple[str, str]] = set()
        frontier: List[Tuple[str, str]] = [(target_rel, cls_name)]
        for _ in range(4):
            nxt: List[Tuple[str, str]] = []
            for cur_rp, cur_ck in frontier:
                cur_f = rel_to_file.get(cur_rp)
                if cur_f is None:
                    continue
                for b_ref in bases_by_file_cls.get((cur_rp, cur_ck)) or bases_by_file_cls.get((cur_rp, cur_ck.rsplit(".", 1)[-1])) or []:
                    bl = b_ref.rsplit(".", 1)[-1].lower()
                    if not bl:
                        continue
                    cands = cls_defs_by_short_low.get((t_fam, bl), [])
                    for cand_rp, cand_ck in cands:
                        pair = (cand_rp, cand_ck)
                        if pair in anc or pair == (cur_rp, cur_ck):
                            continue
                        if len(cands) == 1 or _file_imports_target_cls(cur_f, cand_rp, bl):
                            anc.add(pair)
                            nxt.append(pair)
            if not nxt:
                break
            frontier = nxt
        return anc

    by_name_cache: Dict[Tuple[str, str], List[IRSymbol]] = {}

    def _syms_by_name(fam: str, bname: str) -> List[IRSymbol]:
        key = (fam, bname)
        res = by_name_cache.get(key)
        if res is None:
            res = [s for s in by_id.values() if s.name == bname and rel_to_fam.get(s.rel_path) == fam]
            by_name_cache[key] = res
        return res

    def _batch_callsite_files(names: Set[str]) -> Dict[str, List[IRFile]]:
        """Single-pass scan over doc.files returning only files whose AST call_sites contain a name in `names`."""
        hits_map: Dict[str, List[IRFile]] = {nm: [] for nm in names}
        if not names:
            return hits_map
        for f in doc.files:
            cs = f.call_sites
            if not cs:
                continue
            for nm in names:
                if nm in cs:
                    hits_map[nm].append(f)
        return hits_map

    def _find_callsite_callers(
        sym: IRSymbol,
        cand_files: List[IRFile],
    ) -> Tuple[List[str], List[str]]:
        """In-RAM high-confidence call-site lookup over pre-filtered files (0 disk reads)."""
        if not cand_files:
            return [], []
        t_fam = rel_to_fam.get(sym.rel_path, "python")
        bname = sym.name
        leaf_stem = os.path.splitext(os.path.basename(sym.rel_path))[0].lower()
        reexp_pkgs = file_reexp_pkgs.get(sym.rel_path, set())
        cls_short_low = sym.cls_name.rsplit(".", 1)[-1].lower() if sym.cls_name else ""
        sub_pairs = _collect_subclass_pairs(sym.rel_path, sym.cls_name) if sym.cls_name else set()
        anc_pairs = _collect_ancestor_pairs(sym.rel_path, sym.cls_name) if sym.cls_name else set()
        hier_pairs = sub_pairs | anc_pairs
        hier_short_lows = {ck.rsplit(".", 1)[-1].lower() for _, ck in hier_pairs}

        same_name_syms = _syms_by_name(t_fam, bname)
        is_non_generic = (
            len(bname) >= 5
            and bname.lower() not in _GENERIC_ENGINE_METHODS
            and bname not in _BUILTIN_CALLS
        )
        all_in_family = is_non_generic and bool(same_name_syms) and all(
            (s2.rel_path == sym.rel_path)
            or (sym.cls_name is not None and s2.cls_name is not None and (s2.rel_path, s2.cls_name) in hier_pairs)
            for s2 in same_name_syms
        )

        sym_ids_out: List[str] = []
        seen_sids: Set[str] = set()
        mod_files_out: List[str] = []
        seen_mf: Set[str] = set()

        for f in cand_files:
            if rel_to_fam.get(f.rel_path) != t_fam or f.call_sites is None:
                continue
            cs_hits = f.call_sites.get(bname)
            if not cs_hits:
                continue
            f_imps = _get_file_imp_toks(f)
            f_aliases = f.import_aliases or {}
            in_same = f.rel_path == sym.rel_path
            imp_sym = (bname in f_aliases) or any(imp.endswith("." + bname) for imp in f.imports)
            imp_cls = bool(cls_short_low and (cls_short_low in f_imps) and _file_imports_target_cls(f, sym.rel_path, cls_short_low))
            imp_mod = bool(leaf_stem and leaf_stem not in _generic_pkg_segs and (leaf_stem in f_imps))
            imp_pkg = bool(reexp_pkgs and (reexp_pkgs & f_imps))

            for lineno, recv in cs_hits:
                if in_same and lineno == sym.start_line:
                    continue
                matched = False
                if sym.cls_name is None:
                    if not recv:
                        matched = in_same or imp_sym or imp_mod or all_in_family
                    else:
                        r_head = recv.split(".", 1)[0].lower()
                        al_t = (f_aliases.get(recv) or f_aliases.get(recv.split(".", 1)[0]) or "").lower()
                        al_toks = {tk for tk in al_t.translate(_imp_trans).split(".") if tk}
                        matched = (
                            (bool(leaf_stem) and leaf_stem not in _generic_pkg_segs and (r_head == leaf_stem or leaf_stem in al_toks))
                            or (r_head in reexp_pkgs)
                            or bool(reexp_pkgs & al_toks)
                        )
                else:
                    if recv in ("self", "cls", "super"):
                        enc_s = _enclosing_symbol_id(f.symbols, lineno)
                        enc_obj = by_id.get(enc_s) if enc_s else None
                        if enc_obj is not None and enc_obj.cls_name:
                            matched = (f.rel_path, enc_obj.cls_name) in hier_pairs
                    elif in_same:
                        file_name_cnt = sum(1 for s2 in f.symbols if s2.name == bname)
                        matched = (file_name_cnt == 1) or all_in_family or (recv.split(".", 1)[0].lower() in hier_short_lows)
                    else:
                        matched = imp_cls or (imp_mod and (is_non_generic or len(same_name_syms) <= 4)) or all_in_family or (imp_pkg and is_non_generic)
                if not matched:
                    continue
                enc_id = _enclosing_symbol_id(f.symbols, lineno)
                if enc_id:
                    if enc_id != sym.sym_id and enc_id not in seen_sids:
                        seen_sids.add(enc_id)
                        sym_ids_out.append(enc_id)
                else:
                    if f.rel_path not in seen_mf:
                        seen_mf.add(f.rel_path)
                        mod_files_out.append(f.rel_path)
        return sym_ids_out, mod_files_out

    out: List[str] = [
        "@impact %s [static heuristic; verify dynamic dispatch/callbacks via tests]" % t,
    ]
    if len(hits) > 3:
        out.append("# matched %d symbols; showing top 3 hottest (pass mod:Class.fn to narrow)" % len(hits))

    all_hop1_ids: List[str] = []
    all_hop2_pairs: List[Tuple[str, str]] = []
    mod_level_files: List[str] = []
    override_syms: List[IRSymbol] = []
    target_ids = {s.sym_id for s in primary}
    seen_hop1: Set[str] = set()
    seen_hop2: Set[str] = set()
    seen_mod_files: Set[str] = set()
    seen_overrides: Set[str] = set()

    def _add_hop1(cid: str) -> None:
        if cid not in target_ids and cid not in seen_hop1:
            seen_hop1.add(cid)
            all_hop1_ids.append(cid)

    primary_cs_files = _batch_callsite_files({s.name for s in primary})

    for sym in primary:
        out.append(
            "TARGET %s (%s L%d-%d) < %d callers > %d callees"
            % (sym.sym_id, sym.rel_path, sym.start_line, sym.end_line, len(sym.callers), len(sym.callees))
        )
        if sym.callees:
            out.append("  > callees: %s" % ", ".join(sym.callees[:8]))
        for c1 in sym.callers:
            _add_hop1(c1)
        cs_h1, cs_mod = _find_callsite_callers(sym, primary_cs_files.get(sym.name, []))
        for c1 in cs_h1:
            _add_hop1(c1)
        for mf in cs_mod:
            if mf not in seen_mod_files:
                seen_mod_files.add(mf)
                mod_level_files.append(mf)

        # Verified subclass overrides + ancestor template-method callers
        if sym.cls_name:
            t_fam = rel_to_fam.get(sym.rel_path, "python")
            sub_pairs = _collect_subclass_pairs(sym.rel_path, sym.cls_name)
            sub_pairs.discard((sym.rel_path, sym.cls_name))
            if sub_pairs:
                for cand in _syms_by_name(t_fam, sym.name):
                    if cand.sym_id in target_ids or cand.sym_id in seen_overrides or not cand.cls_name:
                        continue
                    if (cand.rel_path, cand.cls_name) in sub_pairs:
                        seen_overrides.add(cand.sym_id)
                        override_syms.append(cand)
                        for ov_caller in cand.callers:
                            _add_hop1(ov_caller)
            anc_pairs = _collect_ancestor_pairs(sym.rel_path, sym.cls_name)
            if anc_pairs:
                for cand in _syms_by_name(t_fam, sym.name):
                    if cand.sym_id in target_ids or not cand.cls_name:
                        continue
                    if (cand.rel_path, cand.cls_name) in anc_pairs:
                        for base_caller in cand.callers:
                            bc_obj = by_id.get(base_caller)
                            if bc_obj is not None and bc_obj.rel_path == cand.rel_path:
                                _add_hop1(base_caller)

    # Single-pass batch lookup for Hop-2 call_sites across top 20 Hop-1 symbols
    hop1_batch_syms = [by_id[c1] for c1 in all_hop1_ids[:20] if c1 in by_id]
    hop1_cs_files = _batch_callsite_files({s1.name for s1 in hop1_batch_syms})

    for idx_h1, c1 in enumerate(all_hop1_ids):
        s1 = by_id.get(c1)
        if not s1:
            continue
        for c2 in s1.callers:
            if c2 not in target_ids and c2 not in seen_hop1 and c2 not in seen_hop2:
                seen_hop2.add(c2)
                all_hop2_pairs.append((c2, c1))
        if idx_h1 < 20:
            cs_h2, cs_h2_mod = _find_callsite_callers(s1, hop1_cs_files.get(s1.name, []))
            for c2 in cs_h2:
                if c2 not in target_ids and c2 not in seen_hop1 and c2 not in seen_hop2:
                    seen_hop2.add(c2)
                    all_hop2_pairs.append((c2, c1))
            for mf in cs_h2_mod:
                if mf not in seen_mod_files:
                    seen_mod_files.add(mf)
                    mod_level_files.append(mf)

    prod_h1 = [cid for cid in all_hop1_ids if not _is_test_path(by_id[cid].rel_path if cid in by_id else cid)]
    test_h1 = [cid for cid in all_hop1_ids if cid not in prod_h1]
    prod_h2 = [(c2, c1) for c2, c1 in all_hop2_pairs if not _is_test_path(by_id[c2].rel_path if c2 in by_id else c2)]
    test_h2 = [(c2, c1) for c2, c1 in all_hop2_pairs if (c2, c1) not in prod_h2]
    prod_mod_files = [mf for mf in mod_level_files if not _is_test_path(mf)]
    test_mod_files = [mf for mf in mod_level_files if _is_test_path(mf)]

    out.append("HOP1 direct callers (%d prod, %d test):" % (len(prod_h1) + len(prod_mod_files), len(test_h1) + len(test_mod_files)))
    if not prod_h1 and not test_h1 and not prod_mod_files and not test_mod_files:
        out.append("  (none detected statically)")
    for cid in prod_h1[:25]:
        cs = by_id.get(cid)
        loc = "%s L%d-%d" % (cs.rel_path, cs.start_line, cs.end_line) if cs else ""
        out.append("  < %s (%s)" % (cid, loc))
    for mf in prod_mod_files[:8]:
        out.append("  < %s (<module>)" % mf)
    if len(prod_h1) > 25:
        out.append("  # +%d more Hop-1 prod callers" % (len(prod_h1) - 25))

    out.append("HOP2 transitive callers (%d prod, %d test):" % (len(prod_h2), len(test_h2)))
    if not prod_h2 and not test_h2:
        out.append("  (none detected statically)")
    for c2, c1 in prod_h2[:25]:
        cs = by_id.get(c2)
        loc = "%s L%d" % (cs.rel_path, cs.start_line) if cs else ""
        out.append("  << %s -> %s (%s)" % (c2, c1, loc))
    if len(prod_h2) > 25:
        out.append("  # +%d more Hop-2 prod callers" % (len(prod_h2) - 25))

    if override_syms:
        out.append("SUBCLASS OVERRIDES (%d):" % len(override_syms))
        for ov in override_syms[:12]:
            out.append("  override %s (%s L%d-%d)" % (ov.sym_id, ov.rel_path, ov.start_line, ov.end_line))

    # Affected routes (handlers matching target / hop1 / hop2)
    affected_syms = target_ids | seen_hop1 | seen_hop2
    affected_locals = {by_id[sid].local_key for sid in affected_syms if sid in by_id}
    affected_names = {by_id[sid].name for sid in affected_syms if sid in by_id}
    affected_files = {by_id[sid].rel_path for sid in affected_syms if sid in by_id}
    routes_hit = []
    for f in doc.files:
        if not f.routes:
            continue
        for r in f.routes:
            if (
                (r.handler and (r.handler in affected_syms or r.handler in affected_locals or r.handler in affected_names))
                or (not r.handler and r.rel_path in affected_files)
            ):
                routes_hit.append(r)
    if routes_hit:
        prod_routes = [r for r in routes_hit if not _is_test_path(r.rel_path)]
        if prod_routes:
            routes_hit = prod_routes
        out.append("ROUTES affected (%d):" % len(routes_hit))
        for r in routes_hit[:12]:
            out.append("  route %s %s (%s L%d) > %s" % (r.method, r.path, r.rel_path, r.start_line, r.handler or "-"))

    # Related test files to run for verification (direct/transitive callers + test files importing/calling target)
    test_files: List[str] = []
    seen_tf: Set[str] = set()
    for cid in test_h1 + [c2 for c2, _ in test_h2]:
        cs = by_id.get(cid)
        rp = cs.rel_path if cs else cid
        if rp not in seen_tf:
            seen_tf.add(rp)
            test_files.append(rp)
    for mf in test_mod_files:
        if mf not in seen_tf:
            seen_tf.add(mf)
            test_files.append(mf)

    primary_fams = {rel_to_fam.get(s.rel_path, "python") for s in primary}
    target_mod_toks: Set[str] = set()
    target_reexp_toks: Set[str] = set()
    target_bare_names: Set[str] = set()
    target_non_generic_names: Set[str] = set()
    for sym in primary:
        target_bare_names.add(sym.name)
        if len(sym.name) >= 5 and sym.name.lower() not in _GENERIC_ENGINE_METHODS and sym.name not in _BUILTIN_CALLS:
            target_non_generic_names.add(sym.name)
        m_short = sym.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower()
        if m_short and m_short not in _generic_pkg_segs:
            target_mod_toks.add(m_short)
        leaf_s = os.path.splitext(os.path.basename(sym.rel_path))[0].lower()
        if leaf_s and leaf_s not in _generic_pkg_segs:
            target_mod_toks.add(leaf_s)
        if sym.cls_name:
            target_mod_toks.add(sym.cls_name.rsplit(".", 1)[-1].lower())
        target_reexp_toks |= file_reexp_pkgs.get(sym.rel_path, set())

    for f in doc.files:
        if f.rel_path in seen_tf or not _is_test_path(f.rel_path):
            continue
        if rel_to_fam.get(f.rel_path) not in primary_fams:
            continue
        if f.call_sites is not None:
            calls_target = any(bn in f.call_sites for bn in target_bare_names)
            calls_non_generic = any(bn in f.call_sites for bn in target_non_generic_names)
        else:
            calls_target = any(
                any(rc == bn or rc.endswith("." + bn) for bn in target_bare_names)
                for s in f.symbols for rc in s.raw_calls
            )
            calls_non_generic = any(
                any(rc == bn or rc.endswith("." + bn) for bn in target_non_generic_names)
                for s in f.symbols for rc in s.raw_calls
            )
        if calls_non_generic:
            seen_tf.add(f.rel_path)
            test_files.append(f.rel_path)
            continue
        f_aliases = f.import_aliases or {}
        imports_sym_directly = any(
            (bn in f_aliases) or any(imp.endswith("." + bn) for imp in f.imports)
            for bn in target_bare_names
        )
        if imports_sym_directly:
            seen_tf.add(f.rel_path)
            test_files.append(f.rel_path)
            continue
        defines_target = any(s.name in target_bare_names for s in f.symbols)
        if not calls_target and not defines_target:
            continue
        f_imps = _get_file_imp_toks(f)
        if (f_imps & target_mod_toks) or (defines_target and (f_imps & target_reexp_toks)):
            seen_tf.add(f.rel_path)
            test_files.append(f.rel_path)
    if test_files:
        out.append("TESTS related (%d files):" % len(test_files))
        for tf in test_files[:18]:
            out.append("  test %s" % tf)

    return slice_utf8_bytes("\n".join(out), max_chars)


def _resolve_graph_nodes(doc: "IRDocument", by_id: Dict[str, IRSymbol], query: str) -> List[IRSymbol]:
    """Resolve a symbol name, canonical ID, file:sym, route path, or file path into matching IRSymbols."""
    q = (query or "").strip()
    if not q:
        return []
    if q in by_id:
        return [by_id[q]]
    pair = split_file_and_symbol_spec(q)
    if pair:
        fp, sp = pair
        norm_fp = re.sub(r"^(?:\./)+", "", fp.replace("\\", "/")).lstrip("/").lower()
        fsyms = [
            s for s in by_id.values()
            if s.rel_path.replace("\\", "/").lower() == norm_fp
            or s.rel_path.replace("\\", "/").lower().endswith("/" + norm_fp)
        ]
        hit, _ = _match_symbol_in_file(fsyms, sp)
        if hit is not None:
            return [hit]
    q_low = q.lower()
    # Exact sym_id, local_key, or route name (e.g. 'POST /api/submissions' or '/api/submissions')
    exact = [
        s for s in by_id.values()
        if s.sym_id.lower() == q_low or s.local_key.lower() == q_low or s.name.lower() == q_low
    ]
    if exact:
        exact.sort(key=lambda s: (_is_test_or_mock_path(s.rel_path), -s.hotness, s.sym_id))
        return exact
    if q_low.startswith("/"):
        rt_hits = [s for s in by_id.values() if s.local_key.startswith("route_") and q_low in s.name.lower()]
        if rt_hits:
            return rt_hits
    bare = q.rsplit(":", 1)[-1].rsplit(".", 1)[-1].lower()
    by_bare = [s for s in by_id.values() if s.name.lower() == bare]
    if by_bare:
        by_bare.sort(key=lambda s: (_is_test_or_mock_path(s.rel_path), -s.hotness, s.sym_id))
        return by_bare
    # Partial match on sym_id / file path
    part = [s for s in by_id.values() if q_low in s.sym_id.lower() or q_low in s.rel_path.lower()]
    part.sort(key=lambda s: (_is_test_or_mock_path(s.rel_path), -s.hotness, s.sym_id))
    return part[:6]


def _symbol_sql_ops(sym: IRSymbol) -> List[Tuple[str, str]]:
    """Return list of (op, table_name) extracted from sym.raw_calls."""
    ops: List[Tuple[str, str]] = []
    seen = set()
    for rc in sym.raw_calls:
        if rc.startswith("@sql:"):
            parts = rc.split(":", 2)
            if len(parts) == 3:
                key = (parts[1], parts[2])
                if key not in seen:
                    seen.add(key)
                    ops.append(key)
    return ops


def _fmt_node_ref(sym: IRSymbol) -> str:
    label = sym.name if sym.local_key.startswith("route_") else sym.sym_id
    return "%s (%s L%d-%d)" % (label, sym.rel_path, sym.start_line, sym.end_line)


def explain_symbol(
    doc: "IRDocument",
    by_id: Dict[str, IRSymbol],
    target: str,
    max_chars: int = 8800,
) -> str:
    """Rich single-node explanation: location, signature, callers, callees, routes, and SQL tables touched."""
    from .syntax import slice_utf8_bytes

    hits = _resolve_graph_nodes(doc, by_id, target)
    if not hits:
        return "@explain %s: symbol not found" % (target or "").strip()

    out: List[str] = []
    for sym in hits[:3]:
        out.append("NODE %s (%s L%d-%d) (%s)" % (
            sym.name if sym.local_key.startswith("route_") else sym.sym_id,
            sym.rel_path, sym.start_line, sym.end_line, sym.args,
        ))
        if sym.docstring:
            out.append("  doc: %s" % sym.docstring)
        if sym.callers:
            out.append("  CALLERS (%d):" % len(sym.callers))
            for cid in sym.callers[:16]:
                cs = by_id.get(cid)
                out.append("    < %s" % (_fmt_node_ref(cs) if cs else cid))
        if sym.callees:
            out.append("  CALLEES (%d):" % len(sym.callees))
            for cid in sym.callees[:16]:
                cs = by_id.get(cid)
                out.append("    > %s" % (_fmt_node_ref(cs) if cs else cid))
        sql_ops = _symbol_sql_ops(sym)
        if sql_ops:
            out.append("  SQL: %s" % ", ".join("%s:%s" % (op.upper(), tb) for op, tb in sql_ops[:12]))
        rt_calls = [rc for rc in sym.raw_calls if rc.startswith("@route:") and not rc.startswith("@route:ANY:")]
        if rt_calls:
            out.append("  API_CALLS: %s" % ", ".join(rc[7:] for rc in rt_calls[:8]))
    return slice_utf8_bytes("\n".join(out), max_chars)


def trace_flow(
    doc: "IRDocument",
    by_id: Dict[str, IRSymbol],
    start_q: str,
    end_q: Optional[str] = None,
    max_depth: int = 6,
    max_chars: int = 8800,
) -> str:
    """Cross-layer execution trace (FE -> Express Route -> Adapter -> Repo -> SQL / Queue -> Judge).

    - With `end_q`: shortest path(s) from `start_q` to `end_q` (symbol or SQL table name).
    - Without `end_q`: forward downstream call tree up to `max_depth` hops + SQL tables touched.
    """
    from .syntax import slice_utf8_bytes

    starts = _resolve_graph_nodes(doc, by_id, start_q)
    if not starts:
        return "@trace %s: start symbol not found" % (start_q or "").strip()

    # Mode A: Shortest path from start_q -> end_q (supports both symbol targets AND SQL table targets)
    if end_q and end_q.strip():
        eq = end_q.strip()
        # Prefer exact symbol match or SQL table terminal over broad partial matches
        exact_end_syms = [
            s for s in by_id.values()
            if s.sym_id.lower() == eq.lower() or s.local_key.lower() == eq.lower() or s.name.lower() == eq.lower()
        ]
        end_tbl_low = eq.lower()
        sql_end_ids: Set[str] = set()
        for sid, sym in by_id.items():
            for _op, tb in _symbol_sql_ops(sym):
                if tb.lower() == end_tbl_low:
                    sql_end_ids.add(sid)
                    break

        if exact_end_syms or sql_end_ids:
            end_ids = {s.sym_id for s in exact_end_syms}
        else:
            end_ids = {s.sym_id for s in _resolve_graph_nodes(doc, by_id, eq)}
        target_ids = end_ids | sql_end_ids
        if not target_ids:
            return "@path %s -> %s: target symbol/table not found" % (start_q, eq)

        found_paths: List[List[str]] = []
        # Directed forward BFS (up to max_depth + 2 hops)
        q_bfs: deque = deque()
        visited_depth: Dict[str, int] = {}
        for st in starts[:3]:
            q_bfs.append([st.sym_id])
            visited_depth[st.sym_id] = 0
        limit_d = max(4, max_depth + 2)
        while q_bfs and len(found_paths) < 3:
            path = q_bfs.popleft()
            cur_id = path[-1]
            if cur_id in target_ids and len(path) > 1:
                found_paths.append(path)
                continue
            if len(path) > limit_d:
                continue
            cur_sym = by_id.get(cur_id)
            if cur_sym is None:
                continue
            for nxt in cur_sym.callees:
                if nxt in path:
                    continue
                d_nxt = len(path)
                if nxt in target_ids or visited_depth.get(nxt, 999) > d_nxt:
                    visited_depth[nxt] = d_nxt
                    q_bfs.append(path + [nxt])

        out: List[str] = ["@path %s -> %s" % (start_q.strip(), eq)]
        if not found_paths:
            out.append("# no directed call path within %d hops" % limit_d)
            return slice_utf8_bytes("\n".join(out), max_chars)

        for idx_p, path in enumerate(found_paths, 1):
            out.append("PATH #%d (%d hops):" % (idx_p, len(path) - 1))
            for step_i, sid in enumerate(path):
                sym = by_id.get(sid)
                prefix = "  " if step_i == 0 else "  -> "
                if sym:
                    sql_ops = _symbol_sql_ops(sym)
                    sql_tag = (" [SQL: %s]" % ", ".join("%s %s" % (o.upper(), t) for o, t in sql_ops[:4])) if sql_ops else ""
                    out.append("%s%s%s" % (prefix, _fmt_node_ref(sym), sql_tag))
                else:
                    out.append("%s%s" % (prefix, sid))
            if path[-1] in sql_end_ids and path[-1] not in end_ids:
                out.append("  => SQL TABLE %s" % end_tbl_low)
        return slice_utf8_bytes("\n".join(out), max_chars)

    # Mode B: Forward downstream flow tree (prioritize routes, SQL repos, and cross-file hops; cap per-branch expansion)
    out = ["@trace %s (forward flow, max_depth=%d)" % (start_q.strip(), max_depth)]
    visited: Set[str] = set()
    sql_summary: Dict[str, Set[str]] = {}
    max_nodes = 60
    emitted = 0

    def _callee_priority(cur_sym: IRSymbol, cid: str) -> Tuple[int, int, int, str]:
        cs = by_id.get(cid)
        if cs is None:
            return (9, 9, 9, cid)
        is_t = 1 if _is_test_or_mock_path(cs.rel_path) else 0
        # 0: Express/API routes, 1: SQL-touching symbols, 2: cross-file backend/core, 3: same-file, 4: cache/ui util
        if cs.local_key.startswith("route_"):
            tier = 0
        elif _symbol_sql_ops(cs):
            tier = 1
        elif cs.rel_path != cur_sym.rel_path and "apicache" not in cs.rel_path.lower() and "cosmetics" not in cs.rel_path.lower():
            tier = 2
        elif cs.rel_path == cur_sym.rel_path:
            tier = 3
        else:
            tier = 4
        return (is_t, tier, -len(_symbol_sql_ops(cs)), cid)

    def _dfs_render(sid: str, depth: int, branch_budget: int = 24):
        nonlocal emitted
        if emitted >= max_nodes or depth > max_depth or branch_budget <= 0:
            return
        sym = by_id.get(sid)
        if sym is None:
            return
        already = sid in visited
        visited.add(sid)
        emitted += 1
        indent = "  " * depth
        arrow = "" if depth == 0 else "-> "
        sql_ops = _symbol_sql_ops(sym)
        for op, tb in sql_ops:
            sql_summary.setdefault(tb, set()).add(op.upper())
        sql_tag = (" [SQL: %s]" % ", ".join("%s %s" % (o.upper(), t) for o, t in sql_ops[:4])) if sql_ops else ""
        cyc_tag = " [seen]" if already else ""
        out.append("%s%s%s%s%s" % (indent, arrow, _fmt_node_ref(sym), sql_tag, cyc_tag))
        if already or depth >= max_depth:
            return
        # Limit noisy client cache/utility subtrees to depth + 1 so they never starve main backend flow
        if "apicache" in sym.rel_path.lower() or "cosmetics" in sym.rel_path.lower():
            return
        callees_sorted = sorted(sym.callees, key=lambda c: _callee_priority(sym, c))
        per_child = max(4, min(18, branch_budget))
        for nxt in callees_sorted[:10]:
            before = emitted
            _dfs_render(nxt, depth + 1, per_child)
            branch_budget -= max(1, emitted - before)
            if branch_budget <= 0 or emitted >= max_nodes:
                break

    for st in starts[:2]:
        _dfs_render(st.sym_id, 0, max_nodes)

    if sql_summary:
        out.append("SQL TABLES TOUCHED (%d):" % len(sql_summary))
        for tb, ops in sorted(sql_summary.items()):
            out.append("  table %s [%s]" % (tb, "/".join(sorted(ops))))

    return slice_utf8_bytes("\n".join(out), max_chars)
