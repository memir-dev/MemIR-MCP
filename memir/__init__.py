"""MemIR — Dual-Use Tokenizer-Native Project IR & Unified RepoMap Engine.

Zero external dependencies (Python 3.8+ stdlib).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import threading
from typing import Dict, List, Optional, Sequence, Tuple

from .cache import (
    apply_cache,
    atomic_write_text,
    ensure_within_root,
    get_stale_symbols,
    load_cache,
    load_disk_index,
    load_snapshot,
    load_user_disk_index,
    save_disk_index,
    save_snapshot,
    save_user_disk_index,
    update_cache,
)
from .callgraph import (
    allocate_waterfill_budgets,
    build_callgraph,
    cap_slice_to_bytes,
    explain_symbol as _explain_symbol_core,
    find_caller_sites,
    find_impact_radius,
    read_slice_text,
    read_slices_batch,
    resolve_slice_target,
    trace_flow as _trace_flow_core,
    try_fast_single_file_slice,
)
from .extractor import (
    clear_parse_cache as _clear_file_parse_cache,
    detect_stack_and_profile,
    discover_files,
    extract_file,
)
from .handoff import lint_symbol_names, pack_handoff
from .memory import apply_memory_delta, load_memory, render_memory
from .syntax import (
    DEFAULT_MAX_CHARS,
    IRDocument,
    IRSymbol,
    compute_delta,
    parse_ir,
    render_ir,
    render_unicode_tree,
    slice_utf8_bytes,
)

__version__ = "1.3.1"

# Experimental selective translators (data_api, scene_ci) are NOT part of the core RepoMap engine.
# They are imported lazily on first access so `import memir` stays lean and core reads never load them.
_EXPERIMENTAL_TRANSLATOR_NAMES = frozenset(
    {"CompileResult", "TranslatorAdapter", "compile_ir", "get_adapter", "list_adapters", "register_adapter"}
)


def __getattr__(name):
    if name in _EXPERIMENTAL_TRANSLATOR_NAMES:
        from . import translators as _translators

        return getattr(_translators, name)
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


_PROJECT_CACHE_LOCK = threading.Lock()
# root_abs -> (rel_files, watched_dirs, file_fp, dir_fp, meta_fp, doc, by_id)
_PROJECT_CACHE: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...], Tuple, Tuple, Tuple, IRDocument, Dict[str, IRSymbol]]] = {}
_PROJECT_CACHE_MAX = 4


def clear_parse_cache() -> None:
    """Clear both per-file parse cache and in-process MemIR project callgraph cache."""
    _clear_file_parse_cache()
    with _PROJECT_CACHE_LOCK:
        _PROJECT_CACHE.clear()


def _compute_project_fingerprints(
    root_abs: str,
    rel_files: Sequence[str],
    watched_dirs: Sequence[str],
) -> Optional[Tuple[Tuple, Tuple, Tuple]]:
    """Compute exact (file_fp, dir_fp, meta_fp) via O(N) os.stat (~15ms for 400 files). Returns None if any path vanished."""
    file_fp = []
    for rel in rel_files:
        try:
            st = os.stat(os.path.join(root_abs, rel))
        except OSError:
            return None
        file_fp.append((st.st_mtime_ns, st.st_size))
    dir_fp = []
    for d in watched_dirs:
        try:
            st = os.stat(d)
        except OSError:
            return None
        dir_fp.append(st.st_mtime_ns)
    meta_fp = []
    for mrel in (".memir/cache.json", ".memir/memory.ir", ".gitignore"):
        mp = os.path.join(root_abs, mrel)
        try:
            st = os.stat(mp)
            meta_fp.append((st.st_mtime_ns, st.st_size))
        except OSError:
            meta_fp.append(None)
    return tuple(file_fp), tuple(dir_fp), tuple(meta_fp)


def _collect_watched_dirs(root_abs: str, rel_files: Sequence[str]) -> Tuple[str, ...]:
    dirs = {root_abs}
    for rel in rel_files:
        cur = os.path.dirname(os.path.join(root_abs, rel))
        while cur and len(cur) >= len(root_abs) and cur not in dirs:
            dirs.add(cur)
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    # Also watch direct child dirs (e.g. an initially empty `tests/` dir) so adding the first file invalidates cache
    try:
        added = 0
        with os.scandir(root_abs) as it:
            for ent in it:
                if ent.name.startswith(".") or ent.name in ("node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target"):
                    continue
                if ent.is_dir(follow_symlinks=False):
                    dirs.add(ent.path)
                    added += 1
                    if added >= 64:
                        break
    except OSError:
        pass
    return tuple(sorted(dirs))


def extract_project(root: str = ".") -> Tuple[IRDocument, Dict[str, IRSymbol]]:
    """Run Tier-1 static extraction (RAM + optional read-only disk index) + callgraph + Tier-2 cache & memory merge."""
    root_abs = os.path.abspath(root)
    cache_key = os.path.normcase(os.path.realpath(root_abs))
    with _PROJECT_CACHE_LOCK:
        cached = _PROJECT_CACHE.get(cache_key)
    if cached is not None:
        c_rels, c_dirs, c_ffp, c_dfp, c_mfp, c_doc, c_by_id = cached
        live_fp = _compute_project_fingerprints(root_abs, c_rels, c_dirs)
        if live_fp is not None and live_fp == (c_ffp, c_dfp, c_mfp):
            return c_doc, c_by_id

    repo_disk_idx = load_disk_index(root_abs)
    disk_idx = repo_disk_idx or load_user_disk_index(root_abs)
    rel_files, extra_docs = discover_files(root_abs)
    ir_files = []
    if len(rel_files) >= 16:
        max_w = min(8, max(2, (os.cpu_count() or 4)))
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            for parsed in pool.map(lambda r: extract_file(root_abs, r, disk_index=disk_idx or None), rel_files):
                if parsed is not None:
                    ir_files.append(parsed)
    else:
        for rel in rel_files:
            parsed = extract_file(root_abs, rel, disk_index=disk_idx or None)
            if parsed is not None:
                ir_files.append(parsed)

    # Persist out-of-tree user cache for medium/large repos without writing anything inside the repo
    if not repo_disk_idx and len(ir_files) >= 32 and os.environ.get("MEMIR_NO_USER_CACHE") != "1":
        need_save = len(disk_idx) != len(ir_files)
        cache_entries = {}
        for f in ir_files:
            try:
                st = os.stat(os.path.join(root_abs, f.rel_path))
            except OSError:
                continue
            dh = disk_idx.get(f.rel_path)
            if dh is None or dh[0] != st.st_mtime_ns or dh[1] != st.st_size:
                need_save = True
            cache_entries[f.rel_path] = (st.st_mtime_ns, st.st_size, f)
        if need_save and cache_entries:
            save_user_disk_index(root_abs, cache_entries)

    by_id = build_callgraph(ir_files)
    stack, profile = detect_stack_and_profile(ir_files)
    doc = IRDocument(
        project_name=os.path.basename(root_abs) or "project",
        stack=stack,
        profile=profile,
        files=ir_files,
        memory=load_memory(root_abs),
        extra_docs_count=extra_docs,
    )
    apply_cache(doc, root_abs)

    rels_t = tuple(rel_files)
    dirs_t = _collect_watched_dirs(root_abs, rels_t)
    fp = _compute_project_fingerprints(root_abs, rels_t, dirs_t)
    if fp is not None:
        with _PROJECT_CACHE_LOCK:
            if len(_PROJECT_CACHE) >= _PROJECT_CACHE_MAX and cache_key not in _PROJECT_CACHE:
                _PROJECT_CACHE.pop(next(iter(_PROJECT_CACHE)))
            _PROJECT_CACHE[cache_key] = (rels_t, dirs_t, fp[0], fp[1], fp[2], doc, by_id)

    return doc, by_id


def refresh_index(root: str = ".", dry_run: bool = False) -> Dict:
    """Explicitly build/refresh incremental Tier-1 structural disk index (.memir/index.json)."""
    root_abs = os.path.abspath(root)
    disk_idx = load_disk_index(root_abs)
    rel_files, _ = discover_files(root_abs)
    entries: Dict[str, Tuple[int, int, object]] = {}
    reused = 0
    reparsed = 0
    for rel in rel_files:
        full = os.path.abspath(os.path.join(root_abs, rel))
        try:
            ensure_within_root(root_abs, full, block_git=True)
            st = os.stat(full)
        except (OSError, ValueError):
            continue
        dhit = disk_idx.get(rel)
        if dhit is not None and dhit[0] == st.st_mtime_ns and dhit[1] == st.st_size:
            entries[rel] = dhit
            reused += 1
            continue
        parsed = extract_file(root_abs, rel, disk_index=None)
        if parsed is not None:
            entries[rel] = (st.st_mtime_ns, st.st_size, parsed)
            reparsed += 1
    res = save_disk_index(root_abs, entries, dry_run=dry_run)
    res["reused"] = reused
    res["reparsed"] = reparsed
    return res


def _try_scoped_files_fast_doc(root_abs: str, paths: Sequence[str]) -> Optional[IRDocument]:
    """O(1) fast path when repo_map targets 1-3 explicit files directly (skips scanning 200+ unrelated repo files)."""
    if not paths or len(paths) > 3:
        return None
    resolved_rels: List[str] = []
    for raw_p in paths:
        ps = str(raw_p or "").strip()
        if not ps:
            continue
        try:
            full = ensure_within_root(root_abs, ps, block_git=True)
        except ValueError:
            return None
        if not os.path.isfile(full):
            return None
        rel = os.path.relpath(full, root_abs).replace("\\", "/")
        if rel not in resolved_rels:
            resolved_rels.append(rel)
    if not resolved_rels:
        return None
    ir_files = []
    for rel in resolved_rels:
        parsed = extract_file(root_abs, rel, disk_index=None)
        if parsed is not None:
            ir_files.append(parsed)
    if not ir_files:
        return None
    build_callgraph(ir_files)
    stack, profile = detect_stack_and_profile(ir_files)
    doc = IRDocument(
        project_name=os.path.basename(root_abs) or "project",
        stack=stack,
        profile=profile,
        files=ir_files,
        memory=load_memory(root_abs),
        extra_docs_count=0,
    )
    apply_cache(doc, root_abs)
    return doc


def repo_map(
    root: str = ".",
    paths: Optional[Sequence[str]] = None,
    query: Optional[str] = None,
    lod: int = 0,
    files_only: bool = False,
    max_chars: int = DEFAULT_MAX_CHARS,
    export_md: Optional[str] = None,
) -> str:
    """Build and render Tokenizer-Native ASCII MemIR project map (read-only unless export_md is given)."""
    root_abs = os.path.abspath(root)
    doc = _try_scoped_files_fast_doc(root_abs, paths) if (paths and not query) else None
    if doc is None:
        doc, _ = extract_project(root_abs)
    effective_lod = 1 if (query or paths) and lod == 0 else lod
    text = render_ir(
        doc,
        lod=effective_lod,
        max_chars=max_chars,
        files_only=files_only,
        filter_paths=paths,
        query=query,
    )
    if export_md:
        md = "# MemIR Map: %s\n\n```text\n%s\n```\n" % (doc.project_name, text)
        atomic_write_text(root, export_md, md)
    return text


def slice_target(root: str, target: str, max_lines: int = 200, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Read exact body for one or comma-separated symbol IDs ('mod:Class.func'), 'path/file.ext:fn', or 'file:start-end'."""
    return slice_targets(root, [target], max_lines=max_lines, max_chars=max_chars)


def slice_targets(root: str, targets: Sequence[str], max_lines: int = 200, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Read multiple symbol IDs, 'path/file.ext:fn', or 'file:L1-L2' ranges in 1 zero-spill call (single-file fast path)."""
    cleaned = []
    for raw in targets or []:
        for part in str(raw).split(","):
            p = part.strip()
            if p and p not in cleaned:
                cleaned.append(p)
    if not cleaned:
        return "[error] No slice targets provided."

    # Try O(1) single-file fast path before scanning the entire repository
    fast_hits = {}
    need_project = False
    for tgt in cleaned[:12]:
        res = try_fast_single_file_slice(root, tgt, max_lines=max_lines)
        if res is not None:
            fast_hits[tgt] = res
        else:
            need_project = True

    if not need_project:
        if len(cleaned) == 1:
            return cap_slice_to_bytes(fast_hits[cleaned[0]], max_chars)
        raw_texts = [fast_hits[t] for t in cleaned[:12]]
        budgets = allocate_waterfill_budgets(raw_texts, max_chars=max_chars, min_share=350)
        blocks = [cap_slice_to_bytes(txt, cap) for txt, cap in zip(raw_texts, budgets)]
        return slice_utf8_bytes("\n\n".join(blocks), max_chars)

    _, by_id = extract_project(root)
    return read_slices_batch(root, cleaned, by_id, max_lines=max_lines, max_chars=max_chars, precomputed=fast_hits)


def find_callers(root: str, target: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Find exact caller files, line numbers, enclosing symbols, and snippets for target."""
    doc, by_id = extract_project(root)
    return find_caller_sites(root, doc.files, by_id, target=target, max_chars=max_chars)


def find_impact(root: str, target: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Compute 2-hop blast radius (Hop 1, Hop 2, affected routes & test files) for target."""
    doc, by_id = extract_project(root)
    return find_impact_radius(doc, by_id, target=target, max_chars=max_chars)


def explain_symbol(root: str, target: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Explain a symbol or route node: location, signature, callers, callees, API calls, and SQL tables."""
    doc, by_id = extract_project(root)
    return _explain_symbol_core(doc, by_id, target=target, max_chars=max_chars)


def trace_flow(
    root: str,
    start_q: str,
    end_q: Optional[str] = None,
    max_depth: int = 6,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Trace cross-layer call flow (FE -> Express Route -> Adapter -> Repo -> SQL) or shortest path between two targets."""
    doc, by_id = extract_project(root)
    return _trace_flow_core(doc, by_id, start_q=start_q, end_q=end_q, max_depth=max_depth, max_chars=max_chars)


def render_delta(root: str = ".", max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Render LOD 2 delta (~ + -) against .memir/snapshot.json (strictly read-only)."""
    snap = load_snapshot(root)
    cur = repo_map(root, lod=0, max_chars=DEFAULT_MAX_CHARS)
    if snap is None:
        return "# no baseline snapshot (.memir/snapshot.json); run ir_write(op='snapshot') first\n" + slice_utf8_bytes(
            cur, max(400, max_chars - 100)
        )
    return compute_delta(snap["ir"], cur, base_id=str(snap.get("id") or "prev"), max_chars=max_chars)


def update_map_summaries(
    summaries: Optional[Dict[str, str]] = None,
    file_summaries: Optional[Dict[str, str]] = None,
    root: str = ".",
    prune: bool = True,
    dry_run: bool = False,
) -> Dict:
    """Persist Tier-2 symbol/file summaries into .memir/cache.json keyed by live body_sha1."""
    doc, _ = extract_project(root)
    return update_cache(root, doc, summaries=summaries, file_summaries=file_summaries, prune=prune, dry_run=dry_run)


def build_handoff(
    root: str = ".",
    task: str = "",
    max_chars: int = 6000,
    inline_top: int = 2,
    include_dirty: bool = True,
) -> str:
    doc, _ = extract_project(root)
    return pack_handoff(
        doc,
        task=task,
        max_chars=max_chars,
        root=os.path.abspath(root),
        inline_top=inline_top,
        include_dirty=include_dirty,
    )


def check_stale(root: str = ".", paths: Optional[Sequence[str]] = None, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    doc, _ = extract_project(root)
    return get_stale_symbols(doc, filter_paths=paths, max_chars=max_chars)


def check_lint(root: str = ".", paths: Optional[Sequence[str]] = None, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    doc, _ = extract_project(root)
    return lint_symbol_names(doc, filter_paths=paths, max_chars=max_chars)
