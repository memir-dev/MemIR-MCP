"""MemIR v1.0 formal ASCII tokenizer-native syntax, AST, parser, LOD renderer & delta codec.

Zero external dependencies (Python 3.8+ stdlib).
Strictly pure ASCII syntax tokens (zero Unicode box-drawing chars).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

DEFAULT_MAX_CHARS = 8800
HARD_MAX_CHARS = 8800

_STOP_FILLER = {
    "a", "an", "the", "that", "which", "this", "these", "those",
    "function", "method", "helper", "used", "just", "simply", "basically",
}

_UNICODE_CLEAN_MAP = str.maketrans({
    "\u2190": "<",
    "\u2192": ">",
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
    "\u00a0": " ",
})


def ascii_sanitize(text: str, allow_utf8_payload: bool = False) -> str:
    """Normalize typography to compact ASCII (strip Unicode box/arrow noise)."""
    if not text:
        return ""
    s = str(text).translate(_UNICODE_CLEAN_MAP)
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    if not allow_utf8_payload:
        s = s.encode("ascii", "ignore").decode("ascii")
    return s


def telegraphic(text: str, max_words: int = 12, allow_utf8_payload: bool = True) -> str:
    """Compress a description into telegraphic style (<= max_words, single line)."""
    s = ascii_sanitize(text, allow_utf8_payload=allow_utf8_payload)
    if not s:
        return ""
    # Take first sentence if multiple
    s = re.split(r"(?<=[.!?])\s+", s, maxsplit=1)[0].rstrip(" .;:!")
    words = s.split()
    if len(words) > max_words:
        # Drop leading English filler articles/boilerplate words first
        filtered = []
        for idx, w in enumerate(words):
            if idx < len(words) - 1 and w.lower() in _STOP_FILLER and len(words) - len(filtered) > max_words:
                continue
            filtered.append(w)
        words = filtered[:max_words]
    return " ".join(words)


def slice_utf8_bytes(text: str, max_bytes: int, suffix: str = "\n... [truncated]") -> str:
    """Truncate text cleanly at UTF-8 byte boundary without splitting characters."""
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8", "replace")
    if len(raw) <= max_bytes:
        return text
    suf_raw = suffix.encode("utf-8")
    budget = max(0, max_bytes - len(suf_raw))
    cut = raw[:budget].decode("utf-8", "ignore")
    # Prefer cutting on newline if we keep at least 75% of budget
    nl = cut.rfind("\n")
    if nl >= int(len(cut) * 0.75):
        cut = cut[:nl]
    return cut.rstrip() + suffix


@dataclass
class IRSymbol:
    sym_id: str          # Canonical <mod>:<Class.func> or <mod>:<func>
    local_key: str       # File-local <Class.func> or <func> (stable cache key)
    kind: str            # "fn" or "cls"
    name: str            # Bare symbol name
    cls_name: Optional[str]
    rel_path: str
    start_line: int
    end_line: int
    args: str = ""
    bases: str = ""
    docstring: str = ""
    auto_hint: str = ""
    body_sha1: str = ""
    raw_calls: List[str] = field(default_factory=list)
    callers: List[str] = field(default_factory=list)
    callees: List[str] = field(default_factory=list)
    summary: str = ""
    summary_source: str = ""  # "cache" | "doc" | "stale" | "auto" | ""

    @property
    def hotness(self) -> int:
        return len(self.callers) * 2 + len(self.callees)


@dataclass
class IRRoute:
    method: str
    path: str
    rel_path: str
    start_line: int
    end_line: int
    handler: str = ""
    intent: str = ""


@dataclass
class IRTableField:
    name: str
    type_name: str
    constraints: List[str] = field(default_factory=list)


@dataclass
class IRTable:
    name: str
    fields: List[IRTableField] = field(default_factory=list)
    rel_path: str = ""


@dataclass
class IRUI:
    name: str
    props: str = ""
    state: str = ""
    targets: List[str] = field(default_factory=list)
    intent: str = ""
    rel_path: str = ""


@dataclass
class IREnv:
    name: str
    required: bool = False
    purpose: str = ""
    rel_path: str = ""


@dataclass
class IRFile:
    rel_path: str
    mod_key: str
    lang: str
    file_sha1: str
    line_count: int
    file_summary: str = ""
    imports: List[str] = field(default_factory=list)
    import_aliases: Dict[str, str] = field(default_factory=dict)
    reexports: List[str] = field(default_factory=list)
    sections: List[Tuple[int, str]] = field(default_factory=list)
    symbols: List[IRSymbol] = field(default_factory=list)
    routes: List[IRRoute] = field(default_factory=list)
    tables: List[IRTable] = field(default_factory=list)
    uis: List[IRUI] = field(default_factory=list)
    envs: List[IREnv] = field(default_factory=list)
    class_bases: Dict[str, List[str]] = field(default_factory=dict)
    class_spans: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    call_sites: Optional[Dict[str, List[Tuple[int, str]]]] = None

    @property
    def hotness(self) -> int:
        return sum(s.hotness for s in self.symbols) + len(self.routes) * 2 + len(self.tables)


@dataclass
class IRMemoryItem:
    tag: str       # RULE | DECISION | DONE | BUG | NEXT
    item_id: str   # R1, D1, X1, B1, N1
    body: str      # payload (for BUG: "<target> | <issue>")


@dataclass
class IRDeltaItem:
    op: str        # "~" | "+" | "-"
    target: str
    text: str


@dataclass
class IRDocument:
    project_name: str = "project"
    stack: List[str] = field(default_factory=list)
    profile: str = "core"
    files: List[IRFile] = field(default_factory=list)
    tables: List[IRTable] = field(default_factory=list)
    routes: List[IRRoute] = field(default_factory=list)
    uis: List[IRUI] = field(default_factory=list)
    envs: List[IREnv] = field(default_factory=list)
    memory: List[IRMemoryItem] = field(default_factory=list)
    deltas: List[IRDeltaItem] = field(default_factory=list)
    extra_docs_count: int = 0
    cache_stats: Dict[str, int] = field(default_factory=dict)


def _fmt_edge_list(items: Sequence[str], cap: int = 3) -> str:
    if not items:
        return ""
    uniq = list(dict.fromkeys(items))
    shown = uniq[:cap]
    more = len(uniq) - len(shown)
    out = ",".join(shown)
    if more > 0:
        out += "+%d" % more
    return out


def format_symbol_line(sym: IRSymbol) -> str:
    """Format a single pure-ASCII MemIR symbol line."""
    if sym.kind == "cls":
        bases = "(%s)" % sym.bases if sym.bases else ""
        head = "  cls %s%s L%d-%d" % (sym.sym_id, bases, sym.start_line, sym.end_line)
    else:
        args = ascii_sanitize(sym.args, allow_utf8_payload=False)
        if len(args) > 48:
            args = args[:45] + "..."
        head = "  fn %s(%s) L%d-%d" % (sym.sym_id, args, sym.start_line, sym.end_line)

    parts = [head]
    c_in = _fmt_edge_list(sym.callers, cap=3)
    c_out = _fmt_edge_list(sym.callees, cap=3)
    if c_in:
        parts.append("< " + c_in)
    if c_out:
        parts.append("> " + c_out)

    desc = ""
    if sym.summary:
        if sym.summary_source == "stale":
            desc = "[stale] " + telegraphic(sym.summary, max_words=10)
        elif sym.summary_source == "auto":
            desc = "~" + telegraphic(sym.summary, max_words=10)
        else:
            desc = telegraphic(sym.summary, max_words=12)
    elif sym.docstring:
        desc = telegraphic(sym.docstring, max_words=12)
    elif sym.auto_hint:
        desc = "~" + telegraphic(sym.auto_hint, max_words=10)

    line = " ".join(parts)
    if desc:
        line += " | " + desc
    return line


def format_route_line(rt: IRRoute) -> str:
    line = "  route %s %s L%d-%d" % (rt.method.upper(), rt.path, rt.start_line, rt.end_line)
    if rt.handler:
        line += " > " + ascii_sanitize(rt.handler, allow_utf8_payload=False)
    if rt.intent:
        line += " | " + telegraphic(rt.intent, max_words=10)
    return line


def format_table_line(tbl: IRTable) -> str:
    cols = []
    for f in tbl.fields[:14]:
        item = "%s %s" % (f.name, f.type_name)
        if f.constraints:
            item += " " + " ".join(f.constraints[:3])
        cols.append(item.strip())
    if len(tbl.fields) > 14:
        cols.append("+%d" % (len(tbl.fields) - 14))
    return "T %s(%s)" % (tbl.name, ", ".join(cols))


def format_ui_line(ui: IRUI) -> str:
    sig = ui.props
    if ui.state:
        sig = ("%s; %s" % (sig, ui.state)).strip("; ")
    line = "UI %s(%s)" % (ui.name, sig)
    if ui.targets:
        line += " > " + ",".join(ui.targets[:4])
    if ui.intent:
        line += " | " + telegraphic(ui.intent, max_words=10)
    return line


def format_env_line(ev: IREnv) -> str:
    req = "req" if ev.required else "opt"
    line = "env %s %s" % (ev.name, req)
    if ev.purpose:
        line += " | " + telegraphic(ev.purpose, max_words=10)
    return line


def format_file_header(f: IRFile, include_hot_preview: bool = False) -> str:
    if f.line_count > 0:
        base = "F %s (%d sym, %dL)" % (f.rel_path, len(f.symbols), f.line_count)
    else:
        base = "F %s (%d sym)" % (f.rel_path, len(f.symbols))
    if include_hot_preview and f.symbols:
        top = sorted(f.symbols, key=lambda s: (-s.hotness, s.start_line))[:3]
        base += " [" + ",".join(s.name for s in top) + "]"
    if f.file_summary:
        base += " | " + telegraphic(f.file_summary, max_words=12)
    return base


def format_memory_line(item: IRMemoryItem) -> str:
    return "!%s %s %s" % (item.tag.upper(), item.item_id, ascii_sanitize(item.body, allow_utf8_payload=True))


def render_ir(
    doc: IRDocument,
    lod: int = 0,
    max_chars: int = DEFAULT_MAX_CHARS,
    files_only: bool = False,
    filter_paths: Optional[Sequence[str]] = None,
    query: Optional[str] = None,
    _uncapped_for_bench: bool = False,
) -> str:
    """Render an IRDocument into tokenizer-native ASCII MemIR within max_chars UTF-8 bytes.

    LOD 0: Full project overview with 3-tier progressive compression (full -> skeleton+hot -> dir rollup).
    LOD 1: Scoped query/path neighborhood (+1-hop callers/callees).
    """
    cap = max(400, int(max_chars or DEFAULT_MAX_CHARS)) if _uncapped_for_bench else max(400, min(int(max_chars or DEFAULT_MAX_CHARS), HARD_MAX_CHARS))
    stack_str = ",".join(doc.stack) if doc.stack else "generic"
    header = "@proj %s | stack:%s | profile:%s" % (
        ascii_sanitize(doc.project_name, allow_utf8_payload=False) or "project",
        ascii_sanitize(stack_str, allow_utf8_payload=False),
        doc.profile or "core",
    )

    # Filter files if paths or query given
    all_files = list(doc.files)
    sym_by_id: Dict[str, IRSymbol] = {}
    for f in all_files:
        for s in f.symbols:
            sym_by_id[s.sym_id] = s

    selected_files = all_files
    selected_sym_ids: Optional[set] = None

    if filter_paths:
        norm_filters = [p.replace("\\", "/").strip("/") for p in filter_paths if p and str(p).strip()]
        if norm_filters:
            matched = []
            for f in all_files:
                rp = f.rel_path.replace("\\", "/")
                for flt in norm_filters:
                    if rp == flt or rp.startswith(flt + "/"):
                        matched.append(f)
                        break
            if not matched:
                for f in all_files:
                    rp = f.rel_path.replace("\\", "/")
                    for flt in norm_filters:
                        if flt in rp:
                            matched.append(f)
                            break
            selected_files = matched

    query_unmatched: List[str] = []
    if query and str(query).strip():
        q_raw = str(query).strip()
        q = q_raw.lower()
        _q_stops = {
            "the", "and", "for", "with", "from", "into", "that", "this", "what", "where", "when", "how",
            "are", "was", "were", "does", "file", "files", "code", "function", "class",
            "cua", "trong", "cho", "voi", "nao", "cac", "duoc", "khi", "toi", "qua",
        }
        raw_tokens = []
        for tok in re.split(r"[\s,;|]+", q):
            tok_c = tok.strip("`'\"()[]{}?!.:")
            if len(tok_c) >= 2 and tok_c not in _q_stops and tok_c not in raw_tokens:
                raw_tokens.append(tok_c)
        if not raw_tokens:
            raw_tokens = [q]

        def _split_ident_words(text_s: str) -> List[str]:
            # Split camelCase/PascalCase + non-alnum into searchable lowercase terms
            s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text_s)
            return [w.lower() for w in re.split(r"[^A-Za-z0-9_]+", s1) if len(w) >= 2]

        # Build per-file and per-symbol token sets + haystacks
        file_hays: Dict[str, str] = {}
        file_words: Dict[str, set] = {}
        sym_hays: Dict[str, str] = {}
        sym_words: Dict[str, set] = {}

        for f in selected_files:
            rt_txt = " ".join("%s %s %s %s" % (rt.method, rt.path, rt.handler, rt.intent) for rt in f.routes)
            tb_txt = " ".join("%s %s" % (tb.name, " ".join(fl.name for fl in tb.fields)) for tb in f.tables)
            fh = " ".join([f.rel_path, f.file_summary, rt_txt, tb_txt]).lower()
            file_hays[f.rel_path] = fh
            fw = set(_split_ident_words(f.rel_path + " " + f.file_summary + " " + rt_txt + " " + tb_txt))
            file_words[f.rel_path] = fw
            for s in f.symbols:
                extra_sql = " ".join(rc[5:] for rc in s.raw_calls if rc.startswith("@sql:"))
                extra_rt = " ".join(rc[7:] for rc in s.raw_calls if rc.startswith("@route:") and not rc.startswith("@route:ANY:"))
                sh_orig = " ".join([s.sym_id, s.local_key, s.name, s.summary, s.docstring, s.auto_hint, f.rel_path, extra_sql, extra_rt])
                sym_hays[s.sym_id] = sh_orig.lower()
                sw = set(_split_ident_words(sh_orig))
                sym_words[s.sym_id] = sw
                fw.update(sw)

        # Document frequency per raw query token across files
        n_docs = max(1, len(selected_files))
        df_tok: Dict[str, int] = {}
        for t in raw_tokens:
            t_parts = _split_ident_words(t)
            cnt = 0
            for f in selected_files:
                fw = file_words[f.rel_path]
                fh = file_hays[f.rel_path]
                if t in fw or (len(t) >= 4 and t in fh) or (len(t_parts) > 1 and all(p in fw for p in t_parts)):
                    cnt += 1
            df_tok[t] = cnt

        matched_tokens = [t for t in raw_tokens if df_tok[t] > 0]
        query_unmatched = [t for t in raw_tokens if df_tok[t] == 0]

        if not matched_tokens:
            um = ", ".join(query_unmatched[:10])
            return "%s\n# no matches for query: %s (unmatched: %s)" % (header, ascii_sanitize(query), um)

        idf_tok: Dict[str, float] = {
            t: math.log(1.0 + (n_docs - df_tok[t] + 0.5) / (df_tok[t] + 0.5))
            for t in matched_tokens
        }

        def _score_item(hay: str, words: set, path_low: str = "", name_low: str = "") -> Tuple[float, int]:
            score = 0.0
            hits_n = 0
            if q in hay:
                score += 6.0
            for t in matched_tokens:
                w_idf = idf_tok[t]
                t_parts = _split_ident_words(t)
                if t in words or (name_low and t == name_low):
                    boost = 2.8 if (t in path_low or (name_low and t in name_low)) else 1.5
                    score += w_idf * boost
                    hits_n += 1
                elif len(t_parts) > 1 and all(p in words for p in t_parts):
                    score += w_idf * 2.2
                    hits_n += 1
                elif len(t) >= 4 and t in hay:
                    # Substring match (e.g. 'submission' inside 'submissions')
                    boost = 1.6 if (t in path_low or (name_low and t in name_low)) else 0.45
                    score += w_idf * boost
                    hits_n += 1
            if hits_n >= 2:
                score *= 1.0 + 0.55 * (hits_n - 1)
            return score, hits_n

        sym_scores: List[Tuple[float, int, IRSymbol]] = []
        file_scores: Dict[str, float] = {}
        for f in selected_files:
            rp_low = f.rel_path.lower()
            fs, fh_n = _score_item(file_hays[f.rel_path], file_words[f.rel_path], path_low=rp_low)
            if fh_n > 0:
                file_scores[f.rel_path] = fs
            for s in f.symbols:
                ss, sh_n = _score_item(sym_hays[s.sym_id], sym_words[s.sym_id], path_low=rp_low, name_low=s.name.lower())
                if sh_n > 0:
                    # Slight tie-break bonus for hotter symbols, penalty for test files when prod exists
                    is_t = 1 if ("test" in rp_low or "spec" in rp_low) else 0
                    ss_adj = ss + min(0.8, s.hotness * 0.05) - (0.35 if is_t else 0.0)
                    sym_scores.append((ss_adj, sh_n, s))
                    if ss_adj > file_scores.get(f.rel_path, 0.0):
                        file_scores[f.rel_path] = ss_adj

        sym_scores.sort(key=lambda x: (-x[0], -x[1], x[2].sym_id))
        top_syms = [s for _, _, s in sym_scores[:26]]
        direct_ids = {s.sym_id for s in top_syms}

        # Expand 1-hop callers & callees around top 12 matched symbols (LOD 1 neighborhood)
        expanded_ids = set(direct_ids)
        for s in top_syms[:12]:
            for c in s.callers[:4]:
                if c in sym_by_id:
                    expanded_ids.add(c)
            for c in s.callees[:4]:
                if c in sym_by_id:
                    expanded_ids.add(c)

        # Rank selected files by relevance score (highest first)
        top_file_paths = {
            rp for rp, _sc in sorted(file_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:18]
        }
        for sid in expanded_ids:
            if sid in sym_by_id:
                top_file_paths.add(sym_by_id[sid].rel_path)

        if expanded_ids or top_file_paths:
            selected_sym_ids = expanded_ids
            next_files = [f for f in selected_files if f.rel_path in top_file_paths]
            next_files.sort(key=lambda f: (-file_scores.get(f.rel_path, 0.0), f.rel_path))
            selected_files = next_files
        else:
            return "%s\n# no matches for query: %s" % (header, ascii_sanitize(query))

    # Build active memory suffix (always keep !RULE and !BUG compactly)
    mem_lines = [format_memory_line(m) for m in doc.memory if m.tag in ("RULE", "BUG", "NEXT")]
    mem_block = "\n".join(mem_lines)
    mem_bytes = len((("\n" + mem_block) if mem_block else "").encode("utf-8"))
    if mem_bytes > int(cap * 0.28):
        # Prioritize RULE and BUG if memory is large
        mem_lines = [format_memory_line(m) for m in doc.memory if m.tag in ("RULE", "BUG")]
        mem_block = slice_utf8_bytes("\n".join(mem_lines), int(cap * 0.25), suffix="\n# +more memory")
        mem_bytes = len((("\n" + mem_block) if mem_block else "").encode("utf-8"))

    # Compact schema/table & env summary lines
    top_tables = []
    seen_tbl = set()
    for f in selected_files:
        for t in f.tables:
            if t.name not in seen_tbl:
                seen_tbl.add(t.name)
                top_tables.append(format_table_line(t))
    for t in doc.tables:
        if t.name not in seen_tbl and not filter_paths and not query:
            seen_tbl.add(t.name)
            top_tables.append(format_table_line(t))

    top_uis = []
    seen_ui = set()
    for f in selected_files:
        for u in f.uis:
            if u.name not in seen_ui:
                seen_ui.add(u.name)
                top_uis.append(format_ui_line(u))

    top_envs = []
    seen_env = set()
    for f in selected_files:
        for ev in f.envs:
            if ev.name not in seen_env:
                seen_env.add(ev.name)
                top_envs.append(format_env_line(ev))

    footer_bits = []
    total_syms = sum(len(f.symbols) for f in selected_files)
    cs = doc.cache_stats or {}
    if cs:
        footer_bits.append(
            "cache:%dfresh,%dstale,%ddoc" % (cs.get("fresh", 0), cs.get("stale", 0), cs.get("doc", 0))
        )
    if doc.extra_docs_count and not filter_paths and not query:
        footer_bits.append("+%d docs/cfg" % doc.extra_docs_count)
    if query_unmatched:
        footer_bits.append("unmatched: %s" % ", ".join(query_unmatched[:8]))
    meta_comment = "# %d files %d sym" % (len(selected_files), total_syms)
    if footer_bits:
        meta_comment += " | " + " | ".join(footer_bits)

    reserve_footer = len(meta_comment.encode("utf-8")) + mem_bytes + 120
    body_budget = max(250, cap - len(header.encode("utf-8")) - reserve_footer)

    # Helper to render full expanded files
    def _build_full_lines() -> List[str]:
        out: List[str] = []
        for f in selected_files:
            out.append(format_file_header(f, include_hot_preview=files_only))
            if not files_only:
                syms = f.symbols
                if selected_sym_ids is not None:
                    scoped = [s for s in syms if s.sym_id in selected_sym_ids]
                    if scoped:
                        syms = scoped
                for s in syms:
                    out.append(format_symbol_line(s))
                for rt in f.routes:
                    out.append(format_route_line(rt))
        for tl in top_tables[:12]:
            out.append(tl)
        for ul in top_uis[:8]:
            out.append(ul)
        for el in top_envs[:8]:
            out.append(el)
        return out

    # Large-File Section Map: when targeting 1-3 files containing >= 800-line file(s)
    # without a narrow query, emit structured section buckets + top hot symbols + slice hints
    # so 3,000-5,000-line files become an instant navigable table of contents.
    def _build_large_file_section_lines(f: IRFile) -> List[str]:
        sec_lines: List[str] = [format_file_header(f)]
        buckets: List[Tuple[int, int, str]] = []
        extra_buckets = 0
        if len(f.sections) >= 2:
            if f.sections[0][0] > 1:
                buckets.append((1, f.sections[0][0] - 1, "preamble"))
            for i_s, (sln, stitle) in enumerate(f.sections):
                if len(buckets) >= 24:
                    extra_buckets = len(f.sections) - i_s
                    break
                send = (f.sections[i_s + 1][0] - 1) if (i_s + 1 < len(f.sections)) else f.line_count
                if send >= sln:
                    buckets.append((sln, send, stitle))
        else:
            step = 450 if f.line_count >= 1600 else 300
            total_buckets = (max(0, f.line_count) + step - 1) // step if f.line_count > 0 else 0
            cur = 1
            while cur <= f.line_count and len(buckets) < 24:
                end = min(f.line_count, cur + step - 1)
                buckets.append((cur, end, ""))
                cur = end + 1
            extra_buckets = max(0, total_buckets - len(buckets))
        for bs, be, title in buckets:
            bsym = [s for s in f.symbols if bs <= s.start_line <= be]
            if not bsym and not title:
                continue
            top_s = sorted(bsym, key=lambda s: (-s.hotness, s.start_line))[:4]
            top_txt = ", ".join("%s(L%d)" % (s.local_key, s.start_line) for s in top_s)
            t_tag = (" %s" % title) if title else ""
            if top_txt:
                sec_lines.append("  S L%d-%d (%d sym)%s | top: %s" % (bs, be, len(bsym), t_tag, top_txt))
            else:
                sec_lines.append("  S L%d-%d (0 sym)%s" % (bs, be, t_tag))
        if extra_buckets > 0:
            sec_lines.append("  # +%d more sections" % extra_buckets)
        sec_lines.append(
            "  # tip: cm_read(op='slices', ranges=['%s:1-%d'], max_chars=24000)"
            % (f.rel_path, min(f.line_count, buckets[0][1] if buckets else 400))
        )
        return sec_lines

    has_large_target = (
        bool(filter_paths)
        and not files_only
        and not query
        and 1 <= len(selected_files) <= 3
        and any(f.line_count >= 800 for f in selected_files)
    )
    if has_large_target:
        lf_lines: List[str] = []
        used_lf = 0
        for f in selected_files:
            if f.line_count >= 800:
                chunk_l = _build_large_file_section_lines(f)
            else:
                chunk_l = [format_file_header(f)] + [format_symbol_line(s) for s in f.symbols[:12]]
            for ln in chunk_l:
                need = len(ln.encode("utf-8")) + 1
                if used_lf + need <= body_budget - 80:
                    lf_lines.append(ln)
                    used_lf += need
        # Spend remaining budget on the hottest symbols across the targeted large file(s)
        hot_pool = sorted(
            [s for f in selected_files for s in f.symbols],
            key=lambda s: (-s.hotness, s.start_line),
        )
        if hot_pool and used_lf + 120 <= body_budget:
            hdr_hot = "# hot symbols:"
            lf_lines.append(hdr_hot)
            used_lf += len(hdr_hot) + 1
            for s in hot_pool:
                sl = format_symbol_line(s)
                need = len(sl.encode("utf-8")) + 1
                if used_lf + need <= body_budget - 40:
                    lf_lines.append(sl)
                    used_lf += need
                else:
                    break
        parts = [header, meta_comment, "\n".join(lf_lines)]
        if mem_block:
            parts.append(mem_block)
        return slice_utf8_bytes("\n".join(p for p in parts if p), cap)

    # Tier 1 of progressive compression: full output fits budget
    full_lines = _build_full_lines()
    full_body = "\n".join(full_lines)
    if len(full_body.encode("utf-8")) <= body_budget:
        parts = [header, meta_comment, full_body]
        if mem_block:
            parts.append(mem_block)
        return slice_utf8_bytes("\n".join(p for p in parts if p), cap)

    # Tier 2 of progressive compression: keep all files + compact public top-level index + hottest full symbols
    def _public_toplevel_names(f: IRFile) -> List[str]:
        items: List[Tuple[int, str]] = []
        seen_n = set()
        for cname, (cs, _ce) in (f.class_spans or {}).items():
            if "." not in cname and not cname.startswith("_") and cname not in seen_n:
                seen_n.add(cname)
                items.append((cs, cname))
        for s in f.symbols:
            if s.cls_name and "." not in s.cls_name and not s.cls_name.startswith("_") and s.cls_name not in seen_n:
                seen_n.add(s.cls_name)
                items.append((s.start_line, s.cls_name))
            elif s.cls_name is None and "." not in s.local_key and not s.name.startswith("_") and s.name not in seen_n:
                seen_n.add(s.name)
                items.append((s.start_line, s.name))
        items.sort(key=lambda x: (x[0], x[1]))
        return [nm for _, nm in items]

    def _base_file_hdr(f: IRFile) -> str:
        if f.line_count > 0:
            return "F %s (%d sym, %dL)" % (f.rel_path, len(f.symbols), f.line_count)
        return "F %s (%d sym)" % (f.rel_path, len(f.symbols))

    base_skel_lines = [_base_file_hdr(f) for f in selected_files]
    base_skel_bytes = len("\n".join(base_skel_lines).encode("utf-8"))
    if not files_only and base_skel_bytes <= int(body_budget * 0.58):
        # Allocate up to 62% of body_budget to file headers + public top-level symbol previews (water-filled)
        pub_lists = [_public_toplevel_names(f) for f in selected_files]
        preview_needs = [
            (len((",".join(pl)).encode("utf-8")) + 3) if pl else 0
            for pl in pub_lists
        ]
        # Give up to 78% of body_budget to headers+public index when a package has many public symbols (keeps >=22% for hot full lines)
        preview_share = 0.78 if (base_skel_bytes + sum(preview_needs)) > int(body_budget * 0.62) else 0.62
        preview_pool = max(0, int(body_budget * preview_share) - base_skel_bytes)
        # Water-fill preview_pool across files that have public top-level symbols
        alloc_prev = [0] * len(selected_files)
        rem_idx = [i for i, need in enumerate(preview_needs) if need > 0]
        rem_p = preview_pool
        while rem_idx and rem_p > 0:
            fair = max(16, rem_p // len(rem_idx))
            settled = [i for i in rem_idx if preview_needs[i] <= fair]
            if not settled:
                per = rem_p // len(rem_idx)
                for i in rem_idx:
                    alloc_prev[i] = per
                break
            for i in settled:
                alloc_prev[i] = preview_needs[i]
                rem_p = max(0, rem_p - preview_needs[i])
            rem_idx = [i for i in rem_idx if i not in settled]

        tier2_headers: Dict[str, str] = {}
        skel_bytes = 0
        for idx_f, f in enumerate(selected_files):
            hdr = base_skel_lines[idx_f]
            pl = pub_lists[idx_f]
            p_cap = alloc_prev[idx_f]
            if pl and p_cap >= 8:
                picked_n: List[str] = []
                used_n = 3  # " []"
                for nm in pl:
                    add_b = len(nm.encode("utf-8")) + (1 if picked_n else 0)
                    reserve_more = 6 if len(picked_n) + 1 < len(pl) else 0
                    if used_n + add_b + reserve_more <= p_cap or not picked_n:
                        picked_n.append(nm)
                        used_n += add_b
                    else:
                        break
                extra_n = len(pl) - len(picked_n)
                suffix_n = (",+%d" % extra_n) if extra_n > 0 else ""
                hdr += " [" + ",".join(picked_n) + suffix_n + "]"
            elif not pl and f.file_summary:
                hdr += " | " + telegraphic(f.file_summary, max_words=10)
            tier2_headers[f.rel_path] = hdr
            skel_bytes += len(hdr.encode("utf-8")) + 1

        rem = max(0, body_budget - skel_bytes - 90)
        # Rank symbols globally by query relevance + hotness (prefer non-nested over deep closures)
        ranked_syms: List[Tuple[int, int, int, str, IRSymbol]] = []
        for f in selected_files:
            for s in f.symbols:
                qboost = 100 if (selected_sym_ids and s.sym_id in selected_sym_ids) else 0
                nested_pen = 1 if (s.cls_name is None and "." in s.local_key) else 0
                ranked_syms.append((nested_pen, -(qboost + s.hotness), s.start_line, f.rel_path, s))
        ranked_syms.sort(key=lambda x: (x[0], x[1], x[3], x[2]))

        picked_by_file: Dict[str, List[IRSymbol]] = {}
        used = 0
        omitted = 0
        for _, _, _, rp, sym in ranked_syms:
            ln = format_symbol_line(sym)
            need = len(ln.encode("utf-8")) + 1
            if used + need <= rem:
                picked_by_file.setdefault(rp, []).append(sym)
                used += need
            else:
                omitted += 1

        out_lines: List[str] = []
        for f in selected_files:
            out_lines.append(tier2_headers[f.rel_path])
            for s in sorted(picked_by_file.get(f.rel_path, []), key=lambda x: x.start_line):
                out_lines.append(format_symbol_line(s))
            if used + 80 <= rem:
                for rt in f.routes[:3]:
                    rln = format_route_line(rt)
                    if used + len(rln.encode("utf-8")) + 1 <= rem:
                        out_lines.append(rln)
                        used += len(rln.encode("utf-8")) + 1
        # Append compact tables if space left
        for tl in top_tables[:6]:
            if used + len(tl.encode("utf-8")) + 1 <= rem:
                out_lines.append(tl)
                used += len(tl.encode("utf-8")) + 1
        if omitted > 0:
            out_lines.append("# +%d symbols omitted; narrow with paths=[...] or target='<query>'" % omitted)
        parts = [header, meta_comment, "\n".join(out_lines)]
        if mem_block:
            parts.append(mem_block)
        return slice_utf8_bytes("\n".join(p for p in parts if p), cap)

    # Tier 3 of progressive compression (200-500+ files): directory rollup + expand hottest files/symbols
    dir_groups: Dict[str, List[IRFile]] = {}
    for f in selected_files:
        parts_p = f.rel_path.replace("\\", "/").split("/")
        dkey = "/".join(parts_p[:2]) if len(parts_p) > 2 else (parts_p[0] if len(parts_p) > 1 else ".")
        dir_groups.setdefault(dkey, []).append(f)

    dir_ranked = sorted(
        dir_groups.items(),
        key=lambda kv: (-sum(x.hotness for x in kv[1]) - len(kv[1]), kv[0]),
    )
    dir_lines = [
        "D %s/ (%d files, %d sym)" % (dk, len(flist), sum(len(x.symbols) for x in flist))
        for dk, flist in dir_ranked
    ]
    out_lines = []
    used = 0
    # Reserve up to 35% of body_budget for directory rollup overview
    dir_cap = int(body_budget * 0.35)
    dirs_omitted = 0
    for dl in dir_lines:
        need = len(dl.encode("utf-8")) + 1
        if used + need <= dir_cap:
            out_lines.append(dl)
            used += need
        else:
            dirs_omitted += 1
    if dirs_omitted > 0:
        ln = "# +%d dirs omitted" % dirs_omitted
        out_lines.append(ln)
        used += len(ln.encode("utf-8")) + 1

    # Spend remaining budget expanding the hottest files + top symbols
    hot_files = sorted(selected_files, key=lambda f: (-f.hotness, -len(f.symbols), f.rel_path))
    files_shown = 0
    for f in hot_files:
        fh = format_file_header(f, include_hot_preview=files_only)
        need = len(fh.encode("utf-8")) + 1
        if used + need > body_budget - 90:
            break
        out_lines.append(fh)
        used += need
        files_shown += 1
        if not files_only:
            hot_syms = sorted(f.symbols, key=lambda s: (-s.hotness, s.start_line))[:4]
            for s in hot_syms:
                sl = format_symbol_line(s)
                sneed = len(sl.encode("utf-8")) + 1
                if used + sneed <= body_budget - 90:
                    out_lines.append(sl)
                    used += sneed
                else:
                    break

    omitted_files = max(0, len(selected_files) - files_shown)
    if omitted_files > 0:
        out_lines.append("# +%d files omitted; narrow with paths=[...] or target='<query>'" % omitted_files)

    parts = [header, meta_comment, "\n".join(out_lines)]
    if mem_block:
        parts.append(mem_block)
    return slice_utf8_bytes("\n".join(p for p in parts if p), cap)


def render_unicode_tree(doc: IRDocument, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Benchmark reference renderer with IDENTICAL semantic facts using Unicode box-drawing chars (├─ └─ ← →)."""
    lines = ["📦 Project: %s | stack: %s | profile: %s" % (doc.project_name, ", ".join(doc.stack) or "generic", doc.profile or "core")]
    for fi, f in enumerate(doc.files):
        fconn = "└── " if fi == len(doc.files) - 1 else "├── "
        fpre = "    " if fi == len(doc.files) - 1 else "│   "
        fdesc = (" — " + f.file_summary) if f.file_summary else ""
        lines.append("%s%s (%d sym)%s" % (fconn, f.rel_path, len(f.symbols), fdesc))
        for si, s in enumerate(f.symbols):
            sconn = "└── " if si == len(f.symbols) - 1 else "├── "
            args = ascii_sanitize(s.args, allow_utf8_payload=False)
            if len(args) > 48:
                args = args[:45] + "..."
            sig = "(%s)" % args if s.kind == "fn" else (("(%s)" % s.bases) if s.bases else "")
            cin = (" ← " + ", ".join(s.callers[:3])) if s.callers else ""
            cout = (" → " + ", ".join(s.callees[:3])) if s.callees else ""
            desc = s.summary or s.docstring or s.auto_hint
            sdesc = (" | " + desc) if desc else ""
            lines.append("%s%s[%s]%s L%d-%d%s%s%s" % (fpre, sconn, s.sym_id, sig, s.start_line, s.end_line, cin, cout, sdesc))
    return slice_utf8_bytes("\n".join(lines), max_chars, suffix="\n… [truncated]")


def compute_delta(old_ir: str, new_ir: str, base_id: str = "prev", max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Compute LOD 2 pure MemIR delta (~ / + / -) between two snapshots."""
    def _index_lines(txt: str) -> Dict[str, str]:
        indexed: Dict[str, str] = {}
        for raw in (txt or "").splitlines():
            ln = raw.rstrip()
            if not ln or ln.startswith("#") or ln.startswith("@"):
                continue
            s = ln.strip()
            parts = s.split()
            if len(parts) >= 2 and parts[0] in ("F", "fn", "cls", "route", "T", "UI", "env", "D"):
                if parts[0] == "route" and len(parts) >= 3:
                    key = "route %s %s" % (parts[1], parts[2])
                elif parts[0] in ("fn", "cls", "T", "UI"):
                    key = parts[0] + " " + parts[1].split("(")[0]
                else:
                    key = parts[0] + " " + parts[1]
            elif parts and parts[0].startswith("!") and len(parts) >= 2:
                key = parts[0] + " " + parts[1]
            else:
                key = s
            indexed[key] = ln
        return indexed

    old_map = _index_lines(old_ir)
    new_map = _index_lines(new_ir)

    out = ["@delta base:%s" % ascii_sanitize(base_id, allow_utf8_payload=False)]
    changes = 0
    for k, new_ln in new_map.items():
        if k not in old_map:
            out.append("+ " + new_ln.strip())
            changes += 1
        elif old_map[k] != new_ln:
            out.append("~ %s | %s" % (k, new_ln.strip()))
            changes += 1
    for k, old_ln in old_map.items():
        if k not in new_map:
            out.append("- " + old_ln.strip())
            changes += 1
    if changes == 0:
        out.append("# no changes")
    return slice_utf8_bytes("\n".join(out), max_chars)


# ---------------------------------------------------------------------------
# Parser (MemIR ASCII text -> IRDocument for TranslatorAdapter compilation)
# ---------------------------------------------------------------------------
_RE_PROJ = re.compile(r"^@proj\s+(\S+)(?:\s*\|\s*stack:([^\s|]+))?(?:\s*\|\s*profile:(\S+))?")
_RE_FILE = re.compile(r"^F\s+(\S+)(?:\s+\((\d+)\s+sym\))?(?:\s*\|\s*(.*))?$")
_RE_ROUTE = re.compile(
    r"^\s*route\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\S+)"
    r"(?:\s+L(\d+)-(\d+))?(?:\s*>\s*([^|]+?))?(?:\s*\|\s*(.*))?$",
    re.I,
)
_RE_TABLE = re.compile(r"^T\s+([A-Za-z_]\w*)\((.*)\)\s*$")
_RE_UI = re.compile(r"^UI\s+([A-Za-z_]\w*)\(([^)]*)\)(?:\s*>\s*([^|]+?))?(?:\s*\|\s*(.*))?$")
_RE_ENV = re.compile(r"^env\s+([A-Za-z_]\w*)\s+(req|opt)(?:\s*\|\s*(.*))?$")
_RE_MEM = re.compile(r"^!(RULE|DECISION|DONE|BUG|NEXT)\s+(\S+)\s+(.*)$")
_RE_DELTA = re.compile(r"^([~+-])\s+(.*)$")
_RE_FN = re.compile(
    r"^\s*fn\s+([^\s(]+)\(([^)]*)\)\s+L(\d+)-(\d+)(?:\s*<\s*([^>|]+?))?(?:\s*>\s*([^|]+?))?(?:\s*\|\s*(.*))?$"
)


def parse_ir(text: str) -> IRDocument:
    """Parse ASCII MemIR text into a structured IRDocument (used by TranslatorAdapters & tests)."""
    doc = IRDocument()
    cur_file: Optional[IRFile] = None

    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _RE_PROJ.match(line)
        if m:
            doc.project_name = m.group(1)
            if m.group(2):
                doc.stack = [x.strip() for x in m.group(2).split(",") if x.strip()]
            if m.group(3):
                doc.profile = m.group(3)
            continue

        m = _RE_FILE.match(line)
        if m:
            rp = m.group(1)
            cur_file = IRFile(
                rel_path=rp,
                mod_key=rp.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                lang="",
                file_sha1="",
                line_count=0,
                file_summary=(m.group(3) or "").strip(),
            )
            doc.files.append(cur_file)
            continue

        m = _RE_FN.match(line)
        if m:
            sym_id = m.group(1)
            local = sym_id.split(":", 1)[1] if ":" in sym_id else sym_id
            cls_n, fn_n = (local.split(".", 1) if "." in local else (None, local))
            sym = IRSymbol(
                sym_id=sym_id,
                local_key=local,
                kind="fn",
                name=fn_n,
                cls_name=cls_n,
                rel_path=cur_file.rel_path if cur_file else "",
                start_line=int(m.group(3)),
                end_line=int(m.group(4)),
                args=(m.group(2) or "").strip(),
                callers=[x.strip() for x in (m.group(5) or "").split(",") if x.strip()],
                callees=[x.strip() for x in (m.group(6) or "").split(",") if x.strip()],
                summary=(m.group(7) or "").strip(),
            )
            if cur_file is not None:
                cur_file.symbols.append(sym)
            continue

        m = _RE_ROUTE.match(line)
        if m:
            rt = IRRoute(
                method=m.group(1).upper(),
                path=m.group(2),
                rel_path=cur_file.rel_path if cur_file else "",
                start_line=int(m.group(3) or 0),
                end_line=int(m.group(4) or 0),
                handler=(m.group(5) or "").strip(),
                intent=(m.group(6) or "").strip(),
            )
            doc.routes.append(rt)
            if cur_file is not None:
                cur_file.routes.append(rt)
            continue

        m = _RE_TABLE.match(line)
        if m:
            tname = m.group(1)
            fields_raw = [c.strip() for c in m.group(2).split(",") if c.strip()]
            fields: List[IRTableField] = []
            for fr in fields_raw:
                if fr.startswith("+"):
                    continue
                toks = fr.split()
                if len(toks) >= 2:
                    fields.append(IRTableField(name=toks[0], type_name=toks[1], constraints=toks[2:]))
                elif len(toks) == 1:
                    fields.append(IRTableField(name=toks[0], type_name="str"))
            tbl = IRTable(name=tname, fields=fields, rel_path=cur_file.rel_path if cur_file else "")
            doc.tables.append(tbl)
            if cur_file is not None:
                cur_file.tables.append(tbl)
            continue

        m = _RE_UI.match(line)
        if m:
            sig = m.group(2)
            props, state = (sig.split(";", 1) if ";" in sig else (sig, ""))
            ui = IRUI(
                name=m.group(1),
                props=props.strip(),
                state=state.strip(),
                targets=[x.strip() for x in (m.group(3) or "").split(",") if x.strip()],
                intent=(m.group(4) or "").strip(),
                rel_path=cur_file.rel_path if cur_file else "",
            )
            doc.uis.append(ui)
            continue

        m = _RE_ENV.match(line)
        if m:
            doc.envs.append(IREnv(name=m.group(1), required=(m.group(2) == "req"), purpose=(m.group(3) or "").strip()))
            continue

        m = _RE_MEM.match(line)
        if m:
            doc.memory.append(IRMemoryItem(tag=m.group(1), item_id=m.group(2), body=m.group(3).strip()))
            continue

        m = _RE_DELTA.match(line)
        if m:
            op = m.group(1)
            rest = m.group(2).strip()
            target = rest.split()[0] if rest else ""
            doc.deltas.append(IRDeltaItem(op=op, target=target, text=rest))
            continue

    return doc
