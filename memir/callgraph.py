"""Canonical <mod>:<Class.func> addressing, cross-file callgraph resolution & symbol slicing."""
from __future__ import annotations

import io
import os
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

    # Map barrel files (index.ts, __init__.py, init.luau) -> re-exported IRFiles (1-hop, same lang family)
    barrel_children: Dict[str, List[IRFile]] = {}
    for f in files:
        if not f.reexports:
            continue
        ffam = rel_to_lang_fam[f.rel_path]
        kids: List[IRFile] = []
        seen_rp = set()
        for rx in f.reexports:
            tok = rx.strip("./\\").replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
            for cand_f in mod_to_files_low.get(tok, []):
                if cand_f.rel_path != f.rel_path and cand_f.rel_path not in seen_rp and rel_to_lang_fam[cand_f.rel_path] == ffam:
                    seen_rp.add(cand_f.rel_path)
                    kids.append(cand_f)
        if kids:
            barrel_children[f.rel_path] = kids

    def _lookup_in_module_file(mf: IRFile, fn_name: str) -> Optional[IRSymbol]:
        mc = by_file_name.get((mf.rel_path, fn_name), [])
        if len(mc) == 1:
            return mc[0]
        kids = barrel_children.get(mf.rel_path)
        if kids:
            khits = []
            for kf in kids:
                khits.extend(by_file_name.get((kf.rel_path, fn_name), []))
            if len(khits) == 1:
                return khits[0]
        return None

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

    for f in files:
        fdir = os.path.dirname(f.rel_path.replace("\\", "/")).lower()
        ffam = rel_to_lang_fam[f.rel_path]
        f_is_test = rel_is_test_mock[f.rel_path]
        imp_tokens = set()
        for imp in f.imports:
            for tok in re.split(r"[./\\:]", imp):
                if tok and tok not in ("src", "lib", "app", "mjs", "js", "ts", "py", "luau", "lua"):
                    imp_tokens.add(tok)
                    imp_tokens.add(tok.lower())
        aliases = f.import_aliases or {}

        def _filter_cands(cands: List[IRSymbol], allow_test_from_prod: bool = False) -> List[IRSymbol]:
            out_c = [c for c in cands if rel_to_lang_fam.get(c.rel_path) == ffam]
            if not f_is_test and not allow_test_from_prod:
                out_c = [c for c in out_c if not rel_is_test_mock.get(c.rel_path, False)]
            return out_c

        def _resolve_base_method(cls_key: str, method_name: str) -> Optional[IRSymbol]:
            bases = (f.class_bases or {}).get(cls_key) or (f.class_bases or {}).get(cls_key.rsplit(".", 1)[-1]) or []
            for base_ref in bases:
                b_short = base_ref.rsplit(".", 1)[-1]
                hit = by_file_cls_method.get((f.rel_path, b_short, method_name))
                if hit is not None:
                    return hit
                al = aliases.get(base_ref) or aliases.get(b_short)
                if al:
                    al_mod = al
                    if "." in al and al.rsplit(".", 1)[-1] == b_short:
                        al_mod = al.rsplit(".", 1)[0]
                    amf = _find_module_by_token(al_mod, ffam)
                    if amf is not None:
                        hit = by_file_cls_method.get((amf.rel_path, b_short, method_name))
                        if hit is not None:
                            return hit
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
            return None

        for s in f.symbols:
            resolved_out: List[str] = []
            seen_out = set()
            for raw in s.raw_calls:
                if raw in _BUILTIN_CALLS:
                    continue
                target: Optional[IRSymbol] = None

                if "." in raw:
                    left, right = raw.rsplit(".", 1)
                    if right in _BUILTIN_CALLS:
                        continue
                    left_head = left.rsplit(".", 1)[-1]
                    # 0. Explicit import alias (e.g. `local CS = require(...CombatService)` -> `CS:ApplyDamage()`)
                    aliased_mod = aliases.get(left) or aliases.get(left_head)
                    if aliased_mod:
                        amf = _find_module_by_token(aliased_mod, ffam)
                        if amf is not None:
                            target = _lookup_in_module_file(amf, right)
                    # Skip stdlib/engine API receivers (os.clock, TweenService:Create, Debris:AddItem, table.insert, etc.)
                    if target is None and not aliased_mod and left_head in _STDLIB_RECEIVERS:
                        continue
                    # 1. super.m -> base class method; self.m / this.m / cls.m -> same-class or inherited method
                    if target is None and left == "super" and s.cls_name:
                        target = _resolve_base_method(s.cls_name, right)
                    if target is None and left in ("self", "this", "cls") and s.cls_name:
                        target = by_file_cls_method.get((f.rel_path, s.cls_name, right))
                        if target is None:
                            target = _resolve_base_method(s.cls_name, right)
                    # 2. Class.method exact local match (same lang family; prod ignores unimported test mocks)
                    if target is None:
                        cands = _filter_cands(by_local.get("%s.%s" % (left_head, right), []))
                        if len(cands) == 1:
                            target = cands[0]
                    # 3. mod.fn match (with 1-hop barrel re-export support, same lang family)
                    if target is None:
                        mf = _find_module_by_token(left_head, ffam)
                        if mf is not None and (f_is_test or not rel_is_test_mock.get(mf.rel_path, False) or left_head.lower() in imp_tokens):
                            target = _lookup_in_module_file(mf, right)
                    # 4. Fallback on method name only (strict: same lang family, prod skips test/mock, generic engine methods require explicit import)
                    if target is None:
                        cands = _filter_cands(by_name.get(right, []))
                        is_generic_meth = right.lower() in _GENERIC_ENGINE_METHODS
                        if imp_tokens and cands:
                            imp_hits = [
                                c for c in cands
                                if c.rel_path != f.rel_path and (
                                    c.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower() in imp_tokens
                                    or (c.cls_name and c.cls_name.lower() in imp_tokens)
                                )
                            ]
                            if len(imp_hits) == 1:
                                target = imp_hits[0]
                        if target is None and not is_generic_meth and len(cands) == 1:
                            target = cands[0]
                else:
                    # Bare call fn()
                    # 0. Explicit symbol import alias (e.g. `from pricing import compute_total as calc` -> `calc()`)
                    al_spec = aliases.get(raw)
                    if al_spec and "." in al_spec:
                        al_mod, al_sym = al_spec.rsplit(".", 1)
                        amf = _find_module_by_token(al_mod, ffam)
                        if amf is not None:
                            target = _lookup_in_module_file(amf, al_sym)
                        if target is None:
                            cands_al = _filter_cands(by_name.get(al_sym, []), allow_test_from_prod=True)
                            if len(cands_al) == 1:
                                target = cands_al[0]
                    # 1. Same file first (prefer top-level over nested closure if multiple share bare name)
                    if target is None:
                        same = by_file_name.get((f.rel_path, raw), [])
                        if len(same) == 1:
                            target = same[0]
                        elif len(same) > 1:
                            top_same = [c for c in same if "." not in c.local_key]
                            if len(top_same) == 1:
                                target = top_same[0]
                    # 2. Imported module / symbol disambiguation (same lang family, prod excludes test/mock unless imported)
                    if target is None:
                        cands = _filter_cands(by_name.get(raw, []))
                        is_generic_bare = raw.lower() in _GENERIC_ENGINE_METHODS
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
                        # 3. Same-directory / same-package unique match (Go packages, sibling modules)
                        if target is None and not is_generic_bare and len(cands) > 1:
                            dir_hits = [c for c in _filter_cands(by_dir_name.get((fdir, raw), [])) if c.rel_path != f.rel_path]
                            if len(dir_hits) == 1:
                                target = dir_hits[0]

                if target is not None and target.sym_id != s.sym_id and target.sym_id not in seen_out:
                    seen_out.add(target.sym_id)
                    resolved_out.append(target.sym_id)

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
    attr_call_re = re.compile(r"([A-Za-z_][\w.]*)\s*[.:]\s*" + re.escape(bare_name) + r"\s*\(")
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
            am = attr_call_re.search(code_ln)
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
        enc_tag = (" [%s]" % enc) if enc else ""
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

    out: List[str] = [
        "@impact %s [static heuristic; verify dynamic dispatch/callbacks via tests]" % t,
    ]
    if len(hits) > 3:
        out.append("# matched %d symbols; showing top 3 hottest (pass mod:Class.fn to narrow)" % len(hits))

    all_hop1_ids: List[str] = []
    all_hop2_pairs: List[Tuple[str, str]] = []
    target_ids = {s.sym_id for s in primary}
    seen_hop1 = set()
    seen_hop2 = set()

    for sym in primary:
        out.append(
            "TARGET %s (%s L%d-%d) < %d callers > %d callees"
            % (sym.sym_id, sym.rel_path, sym.start_line, sym.end_line, len(sym.callers), len(sym.callees))
        )
        if sym.callees:
            out.append("  > callees: %s" % ", ".join(sym.callees[:8]))
        for c1 in sym.callers:
            if c1 not in target_ids and c1 not in seen_hop1:
                seen_hop1.add(c1)
                all_hop1_ids.append(c1)

    for c1 in all_hop1_ids:
        s1 = by_id.get(c1)
        if not s1:
            continue
        for c2 in s1.callers:
            if c2 not in target_ids and c2 not in seen_hop1 and c2 not in seen_hop2:
                seen_hop2.add(c2)
                all_hop2_pairs.append((c2, c1))

    prod_h1 = [cid for cid in all_hop1_ids if not _is_test_path(by_id[cid].rel_path if cid in by_id else cid)]
    test_h1 = [cid for cid in all_hop1_ids if cid not in prod_h1]
    prod_h2 = [(c2, c1) for c2, c1 in all_hop2_pairs if not _is_test_path(by_id[c2].rel_path if c2 in by_id else c2)]
    test_h2 = [(c2, c1) for c2, c1 in all_hop2_pairs if (c2, c1) not in prod_h2]

    out.append("HOP1 direct callers (%d prod, %d test):" % (len(prod_h1), len(test_h1)))
    if not prod_h1 and not test_h1:
        out.append("  (none detected statically)")
    for cid in prod_h1[:20]:
        cs = by_id.get(cid)
        loc = "%s L%d-%d" % (cs.rel_path, cs.start_line, cs.end_line) if cs else ""
        out.append("  < %s (%s)" % (cid, loc))
    if len(prod_h1) > 20:
        out.append("  # +%d more Hop-1 prod callers" % (len(prod_h1) - 20))

    out.append("HOP2 transitive callers (%d prod, %d test):" % (len(prod_h2), len(test_h2)))
    if not prod_h2 and not test_h2:
        out.append("  (none detected statically)")
    for c2, c1 in prod_h2[:20]:
        cs = by_id.get(c2)
        loc = "%s L%d" % (cs.rel_path, cs.start_line) if cs else ""
        out.append("  << %s -> %s (%s)" % (c2, c1, loc))
    if len(prod_h2) > 20:
        out.append("  # +%d more Hop-2 prod callers" % (len(prod_h2) - 20))

    # Affected routes (handlers matching target / hop1 / hop2)
    affected_syms = target_ids | seen_hop1 | seen_hop2
    affected_locals = {by_id[sid].local_key for sid in affected_syms if sid in by_id}
    affected_names = {by_id[sid].name for sid in affected_syms if sid in by_id}
    affected_files = {by_id[sid].rel_path for sid in affected_syms if sid in by_id}
    routes_hit = []
    for f in doc.files:
        for r in f.routes:
            if (
                (r.handler and (r.handler in affected_syms or r.handler in affected_locals or r.handler in affected_names))
                or (not r.handler and r.rel_path in affected_files)
            ):
                routes_hit.append(r)
    if routes_hit:
        out.append("ROUTES affected (%d):" % len(routes_hit))
        for r in routes_hit[:12]:
            out.append("  route %s %s (%s L%d) > %s" % (r.method, r.path, r.rel_path, r.start_line, r.handler or "-"))

    # Related test files to run for verification (direct/transitive callers + test files importing target & calling it)
    test_files: List[str] = []
    seen_tf = set()
    for cid in test_h1 + [c2 for c2, _ in test_h2]:
        cs = by_id.get(cid)
        rp = cs.rel_path if cs else cid
        if rp not in seen_tf:
            seen_tf.add(rp)
            test_files.append(rp)
    target_mod_toks: Set[str] = set()
    target_bare_names: Set[str] = set()
    for sym in primary:
        target_bare_names.add(sym.name)
        m_short = sym.sym_id.split(":", 1)[0].rsplit("/", 1)[-1].lower()
        if m_short:
            target_mod_toks.add(m_short)
        if sym.cls_name:
            target_mod_toks.add(sym.cls_name.rsplit(".", 1)[-1].lower())
    for f in doc.files:
        if f.rel_path in seen_tf or not _is_test_path(f.rel_path):
            continue
        f_imps = {tok.lower() for imp in f.imports for tok in re.split(r"[./\\:]", imp) if tok}
        if not (f_imps & target_mod_toks):
            continue
        has_call = False
        if f.call_sites is not None:
            has_call = any(bn in f.call_sites for bn in target_bare_names)
        else:
            has_call = any(
                any(rc == bn or rc.endswith("." + bn) for bn in target_bare_names)
                for s in f.symbols for rc in s.raw_calls
            )
        if not has_call:
            has_call = any(s.name in target_bare_names for s in f.symbols)
        if has_call:
            seen_tf.add(f.rel_path)
            test_files.append(f.rel_path)
    if test_files:
        out.append("TESTS related (%d files):" % len(test_files))
        for tf in test_files[:12]:
            out.append("  test %s" % tf)

    return slice_utf8_bytes("\n".join(out), max_chars)
