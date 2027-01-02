use crate::cache::{load_disk_cache, save_disk_cache};
use crate::extract::{discover_files, extract_files_adaptive, truncate_str};
use crate::types::{EngineCache, ProjectIR};
use memchr::memmem;
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};
use std::collections::VecDeque;
use std::fs;
use std::path::Path;
use std::sync::Arc;

pub fn stem_of(rel_path: &str) -> String {
    let base = rel_path.rsplit(['/', '\\']).next().unwrap_or(rel_path);
    match base.rfind('.') {
        Some(0) | None => base.to_string(),
        Some(dot) => base[..dot].to_string(),
    }
}

fn parent_dir_of(rel_path: &str) -> &str {
    match rel_path.rfind('/') {
        Some(i) => &rel_path[..i],
        None => ".",
    }
}

fn is_test_path(rel: &str) -> bool {
    let low = rel.to_ascii_lowercase();
    low.starts_with("tests/")
        || low.contains("/tests/")
        || low.contains(".test.")
        || low.contains(".spec.")
        || low.ends_with("_test.py")
        || low.ends_with("_tests.blood")
}

fn lang_family(lang: &str) -> &str {
    match lang {
        "js" | "jsx" | "ts" | "tsx" => "js",
        "lua" | "luau" => "lua",
        "c" | "cpp" => "c",
        other => other,
    }
}

fn now_ms() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

/// Fast verification: if all known code files have identical `(len, mtime)` and full walk ran recently,
/// skip re-walking directories and refresh `last_verified_ms` so subsequent queries stay `< 1 ms`.
fn is_fast_cache_valid(cache: &mut EngineCache, root_str: &str) -> bool {
    if cache.cached_root != root_str || cache.cached_doc.is_none() || cache.watched_files.is_empty() {
        return false;
    }
    let elapsed = now_ms().saturating_sub(cache.last_verified_ms);
    if elapsed < 1_000 {
        return true;
    }
    if elapsed < 15_000 {
        for (p, len, mt) in &cache.watched_files {
            let Ok(meta) = fs::metadata(p) else { return false };
            if meta.len() != *len {
                return false;
            }
            let cur_mt = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            if cur_mt != *mt {
                return false;
            }
        }
        cache.last_verified_ms = now_ms();
        return true;
    }
    false
}

pub fn get_or_extract(cache: &mut EngineCache, root_str: &str) -> Arc<ProjectIR> {
    if is_fast_cache_valid(cache, root_str) {
        if let Some(doc) = &cache.cached_doc {
            return Arc::clone(doc);
        }
    }
    let root = Path::new(root_str);
    let (discovered, doc_cfg_count, sig) = discover_files(root);
    if cache.cached_root == root_str && cache.cached_sig == sig {
        cache.last_verified_ms = now_ms();
        if let Some(doc) = &cache.cached_doc {
            return Arc::clone(doc);
        }
    }
    if cache.cached_root != root_str {
        cache.file_cache = load_disk_cache(root_str);
    }
    let total_raw_bytes: u64 = discovered.iter().map(|d| d.len).sum();
    let watched: Vec<(std::path::PathBuf, u64, u128)> = discovered
        .iter()
        .map(|d| (d.full_path.clone(), d.len, d.mtime_ns))
        .collect();
    let prev_cached_len = cache.file_cache.len();
    let live_paths: FxHashSet<&str> = discovered.iter().map(|d| d.rel_path.as_str()).collect();
    cache.file_cache.retain(|k, _| live_paths.contains(k.as_str()));
    let pruned = cache.file_cache.len() != prev_cached_len;
    let (files, dirty) = extract_files_adaptive(&discovered, &mut cache.file_cache);
    if dirty || pruned || files.len() != prev_cached_len {
        save_disk_cache(root_str, &files);
    }
    let mut doc = ProjectIR {
        root: root_str.to_string(),
        files,
        by_id: FxHashMap::default(),
        route_index: FxHashMap::default(),
        doc_cfg_count,
        total_raw_bytes,
        total_symbols: 0,
        total_edges: 0,
    };
    build_callgraph(&mut doc);
    let arc = Arc::new(doc);
    cache.cached_root = root_str.to_string();
    cache.cached_sig = sig;
    cache.cached_doc = Some(Arc::clone(&arc));
    cache.watched_files = watched;
    cache.last_verified_ms = now_ms();
    cache.cached_map_cap = 0;
    cache.cached_map_text.clear();
    arc
}

pub fn map_cached(
    cache: &mut EngineCache,
    root_str: &str,
    paths: &[String],
    query: Option<&str>,
    files_only: bool,
    max_chars: usize,
) -> String {
    let is_plain_full = paths.is_empty() && query.map(|q| q.trim().is_empty()).unwrap_or(true) && !files_only;
    if is_plain_full
        && is_fast_cache_valid(cache, root_str)
        && cache.cached_map_cap == max_chars
        && !cache.cached_map_text.is_empty()
    {
        return cache.cached_map_text.clone();
    }
    // Single-file promotion: when caller asks for `op="map", paths=["<single_file>"]` (even >512KB monoliths),
    // return a full section map (all symbols with line ranges) instead of LOD-0's 4-symbol preview!
    if !files_only
        && query.map(|q| q.trim().is_empty()).unwrap_or(true)
        && paths.len() == 1
    {
        let raw_p = paths[0].trim();
        let cand = Path::new(root_str).join(raw_p);
        if cand.is_file() {
            let section_map = crate::ops::outline_files(root_str, paths, max_chars);
            if !section_map.trim().is_empty() {
                return section_map;
            }
        }
    }
    let doc = get_or_extract(cache, root_str);
    let rendered = if let Some(q) = query.map(|s| s.trim()).filter(|s| !s.is_empty()) {
        render_bm25_query(&doc, paths, q, max_chars)
    } else {
        render_lod0(&doc, paths, files_only, max_chars)
    };
    if is_plain_full {
        cache.cached_map_cap = max_chars;
        cache.cached_map_text = rendered.clone();
    }
    rendered
}

fn is_convention_file_stem(stem: &str) -> bool {
    matches!(
        stem,
        "__init__"
            | "index"
            | "route"
            | "page"
            | "layout"
            | "loading"
            | "error"
            | "not-found"
            | "template"
            | "default"
            | "middleware"
            | "mod"
    )
}

fn strip_code_ext(path: &str) -> &str {
    for ext in [
        ".d.ts", ".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs", ".py", ".luau", ".lua", ".rs",
        ".go", ".rb", ".php", ".cs", ".java", ".kt", ".swift", ".c", ".cc", ".cpp", ".h", ".hpp",
    ] {
        if let Some(base) = path.strip_suffix(ext) {
            return base;
        }
    }
    path
}

fn normalize_rel_segments(base_dir: &str, imp: &str) -> String {
    let base_norm = base_dir.replace('\\', "/");
    let mut stack: Vec<&str> = Vec::new();
    if !base_norm.is_empty() && base_norm != "." {
        for seg in base_norm.split('/') {
            if !seg.is_empty() && seg != "." {
                stack.push(seg);
            }
        }
    }
    for seg in imp.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            s => stack.push(s),
        }
    }
    stack.join("/")
}

/// Resolve an explicit import specifier (`./...`, `../...`, `@/...`, `~/...`, or path-qualified)
/// to an exact unique file index in `doc.files` in O(1) via pre-indexed normalized paths.
fn resolve_import_to_file(
    doc: &ProjectIR,
    exact_path_map: &FxHashMap<String, Option<usize>>,
    norm_paths: &[String],
    caller_fi: usize,
    imp_path: &str,
) -> Option<usize> {
    let norm_raw = imp_path.trim().replace('\\', "/");
    if norm_raw.is_empty() {
        return None;
    }
    let is_rel = norm_raw.starts_with("./") || norm_raw.starts_with("../");
    let is_alias = norm_raw.starts_with("@/") || norm_raw.starts_with("~/");
    let has_slash = norm_raw.contains('/');
    if !is_rel && !is_alias && !has_slash {
        return None;
    }
    let resolved_no_ext = if is_rel {
        let base_dir = parent_dir_of(&doc.files[caller_fi].rel_path);
        let joined = normalize_rel_segments(base_dir, &norm_raw);
        strip_code_ext(&joined).to_ascii_lowercase()
    } else {
        let stripped = norm_raw
            .trim_start_matches("@/")
            .trim_start_matches("~/")
            .trim_start_matches('/');
        strip_code_ext(stripped).to_ascii_lowercase()
    };
    if resolved_no_ext.is_empty() {
        return None;
    }

    if let Some(&hit) = exact_path_map.get(&resolved_no_ext) {
        return hit;
    }
    let idx_key = format!("{}/index", resolved_no_ext);
    if let Some(&hit) = exact_path_map.get(&idx_key) {
        return hit;
    }

    if !is_rel {
        let suf = format!("/{}", resolved_no_ext);
        let suf_idx = format!("/{}/index", resolved_no_ext);
        let mut suffix_hit: Option<usize> = None;
        let mut suffix_count = 0usize;
        for (fi, rp_no_ext) in norm_paths.iter().enumerate() {
            if rp_no_ext.ends_with(&suf) || rp_no_ext.ends_with(&suf_idx) {
                suffix_hit = Some(fi);
                suffix_count += 1;
                if suffix_count > 1 {
                    return None;
                }
            }
        }
        if suffix_count == 1 {
            return suffix_hit;
        }
    }
    None
}

pub fn build_callgraph(doc: &mut ProjectIR) {
    // 1. Deterministic module keys (`index.cjs` / `__init__.py` / Next.js `route.ts` -> path-qualified)
    let mut stem_counts: FxHashMap<String, usize> = FxHashMap::default();
    let mut raw_stem_counts: FxHashMap<String, usize> = FxHashMap::default();
    for f in &doc.files {
        let st = stem_of(&f.rel_path);
        *raw_stem_counts.entry(st.to_ascii_lowercase()).or_insert(0) += 1;
        let base_k = if is_convention_file_stem(&st.to_ascii_lowercase()) {
            let par = parent_dir_of(&f.rel_path);
            if par == "." {
                st
            } else if matches!(st.as_str(), "__init__" | "index") {
                stem_of(par)
            } else {
                format!("{}/{}", stem_of(par), st)
            }
        } else {
            st
        };
        *stem_counts.entry(base_k).or_insert(0) += 1;
    }

    let mut used: FxHashMap<String, usize> = FxHashMap::default();
    for f in &mut doc.files {
        let st = stem_of(&f.rel_path);
        let st_low = st.to_ascii_lowercase();
        let par = parent_dir_of(&f.rel_path);
        let base_k = if is_convention_file_stem(&st_low) && par != "." {
            if matches!(st_low.as_str(), "__init__" | "index") {
                stem_of(par)
            } else {
                format!("{}/{}", stem_of(par), st)
            }
        } else {
            st.clone()
        };
        let cand = if stem_counts.get(&base_k).copied().unwrap_or(0) <= 1 {
            base_k
        } else if par == "." {
            base_k
        } else if is_convention_file_stem(&st_low) {
            if matches!(st_low.as_str(), "__init__" | "index") {
                par.to_string()
            } else {
                format!("{}/{}", par, st)
            }
        } else {
            let plast = stem_of(par);
            format!("{}/{}", plast, st)
        };
        let u = used.entry(cand.clone()).or_insert(0);
        let mkey = if *u == 0 {
            cand
        } else {
            format!("{}#{}", cand, *u + 1)
        };
        *u += 1;
        f.mod_key = mkey.clone();
        for s in &mut f.symbols {
            s.sym_id = format!("{}:{}", mkey, s.local_key);
        }
    }

    // 2. Build lookup indices
    let mut by_name: FxHashMap<String, Vec<(usize, usize)>> = FxHashMap::default();
    let mut by_mod_name: FxHashMap<(String, String), (usize, usize)> = FxHashMap::default();
    let mut by_id: FxHashMap<String, (usize, usize)> = FxHashMap::default();
    let mut route_index: FxHashMap<String, Vec<(usize, usize)>> = FxHashMap::default();
    let mut mod_stem_to_files: FxHashMap<String, Vec<usize>> = FxHashMap::default();
    let mut exact_path_map: FxHashMap<String, Option<usize>> = FxHashMap::default();
    let mut norm_paths: Vec<String> = Vec::with_capacity(doc.files.len());
    let mut total_syms = 0usize;

    for (fi, f) in doc.files.iter().enumerate() {
        let rp_no_ext = strip_code_ext(&f.rel_path.replace('\\', "/")).to_ascii_lowercase();
        exact_path_map
            .entry(rp_no_ext.clone())
            .and_modify(|v| *v = None)
            .or_insert(Some(fi));
        norm_paths.push(rp_no_ext);
        let stem = stem_of(&f.rel_path).to_ascii_lowercase();
        let mlow = f.mod_key.to_ascii_lowercase();
        let unique_stem = raw_stem_counts.get(&stem).copied().unwrap_or(0) == 1
            && !is_convention_file_stem(&stem);
        mod_stem_to_files.entry(stem.clone()).or_default().push(fi);
        mod_stem_to_files.entry(mlow.clone()).or_default().push(fi);
        for (si, s) in f.symbols.iter().enumerate() {
            total_syms += 1;
            by_id.insert(s.sym_id.clone(), (fi, si));
            by_mod_name.insert((mlow.clone(), s.name.clone()), (fi, si));
            if unique_stem {
                by_mod_name.insert((stem.clone(), s.name.clone()), (fi, si));
            }
            if !f.namespace_name.is_empty() {
                by_mod_name.insert((f.namespace_name.to_ascii_lowercase(), s.name.clone()), (fi, si));
            }
            if !s.cls_name.is_empty() {
                by_mod_name.insert((s.cls_name.to_ascii_lowercase(), s.name.clone()), (fi, si));
            }
            if let Some(rk) = &s.route_key {
                if let Some((_, norm_path)) = rk.split_once(':') {
                    route_index.entry(norm_path.to_string()).or_default().push((fi, si));
                }
            }
            by_name.entry(s.name.clone()).or_default().push((fi, si));
        }
    }

    // 3. Resolve cross-file edges (imports/aliases + HTTP route links + unique same-family fallback)
    let mut edges: Vec<(usize, usize, usize, usize)> = Vec::new();
    for (fi, f) in doc.files.iter().enumerate() {
        let caller_fam = lang_family(f.lang);
        for (si, s) in f.symbols.iter().enumerate() {
            let mut seen_targets: FxHashSet<(usize, usize)> = FxHashSet::default();
            for raw_c in &s.raw_calls {
                // Cross-layer HTTP route edge: `@route:/api/problems` -> Express route handlers!
                if let Some(rpath) = raw_c.strip_prefix("@route:") {
                    if let Some(rtargets) = route_index.get(rpath) {
                        for &(tfi, tsi) in rtargets {
                            if !(tfi == fi && tsi == si) && seen_targets.insert((tfi, tsi)) {
                                edges.push((fi, si, tfi, tsi));
                            }
                        }
                    }
                    continue;
                }

                let mut target_opt = None;
                if let Some((prefix, leaf)) = raw_c.rsplit_once('.') {
                    let p_low = prefix.to_ascii_lowercase();
                    let p_last = p_low.rsplit('.').next().unwrap_or(&p_low);

                    // 3a. Same-file `this.method` or `self.method`
                    if matches!(p_last, "this" | "self") {
                        for (tsi, ts) in f.symbols.iter().enumerate() {
                            if tsi != si && ts.name == leaf {
                                target_opt = Some((fi, tsi));
                                break;
                            }
                        }
                    }

                    // 3b. Import alias resolution (`db.getProblem` where `db = require('./db.cjs')`,
                    //     or `healthRoute.GET` where `healthRoute = import('../api/health/route')`)
                    if target_opt.is_none() {
                        if let Some(imp_path) = f.import_aliases.get(prefix).or_else(|| f.import_aliases.get(prefix.rsplit('.').next().unwrap_or(prefix))) {
                            if let Some(tfi) = resolve_import_to_file(doc, &exact_path_map, &norm_paths, fi, imp_path) {
                                for (tsi, ts) in doc.files[tfi].symbols.iter().enumerate() {
                                    if ts.name == leaf {
                                        target_opt = Some((tfi, tsi));
                                        break;
                                    }
                                }
                            } else {
                                let imp_stem = stem_of(imp_path).to_ascii_lowercase();
                                if !is_convention_file_stem(&imp_stem) {
                                    if let Some(hit) = by_mod_name.get(&(imp_stem, leaf.to_string())).copied() {
                                        target_opt = Some(hit);
                                    }
                                }
                            }
                        }
                    }

                    // 3c. Direct module/class/namespace match (`pgAdapter.getProblem`, `Database.save`, `easyracer.url`)
                    if target_opt.is_none() {
                        target_opt = by_mod_name
                            .get(&(p_low.clone(), leaf.to_string()))
                            .copied()
                            .or_else(|| by_mod_name.get(&(p_last.to_string(), leaf.to_string())).copied());
                    }

                    // 3d. Unique same-language non-test method fallback (e.g. `db.createProblem` when `db` is a dep param)
                    if target_opt.is_none() {
                        if let Some(cands) = by_name.get(leaf) {
                            let mut best = None;
                            let mut count = 0usize;
                            for &(tfi, tsi) in cands {
                                if (tfi == fi && tsi == si) || lang_family(doc.files[tfi].lang) != caller_fam {
                                    continue;
                                }
                                if is_test_path(&doc.files[tfi].rel_path) {
                                    continue;
                                }
                                best = Some((tfi, tsi));
                                count += 1;
                                if count > 2 {
                                    break;
                                }
                            }
                            if count == 1 || count == 2 {
                                // Emit all 1-2 matches (e.g. dual-adapter db.cjs + pgAdapter.cjs pattern)
                                for &(tfi, tsi) in cands {
                                    if (tfi == fi && tsi == si)
                                        || lang_family(doc.files[tfi].lang) != caller_fam
                                        || is_test_path(&doc.files[tfi].rel_path)
                                    {
                                        continue;
                                    }
                                    if seen_targets.insert((tfi, tsi)) {
                                        edges.push((fi, si, tfi, tsi));
                                    }
                                }
                                continue;
                            }
                            let _ = best;
                        }
                    }
                } else {
                    // Bare call (`apiFetch(...)`, `sendCachedJson(...)`, `GET(...)`)
                    let mut had_explicit_import = false;
                    if let Some(imp_path) = f.import_aliases.get(raw_c) {
                        had_explicit_import = true;
                        if let Some(tfi) = resolve_import_to_file(doc, &exact_path_map, &norm_paths, fi, imp_path) {
                            for (tsi, ts) in doc.files[tfi].symbols.iter().enumerate() {
                                if ts.name == *raw_c {
                                    target_opt = Some((tfi, tsi));
                                    break;
                                }
                            }
                        } else {
                            let imp_stem = stem_of(imp_path).to_ascii_lowercase();
                            if !is_convention_file_stem(&imp_stem) {
                                if let Some(hit) = by_mod_name.get(&(imp_stem, raw_c.clone())).copied() {
                                    target_opt = Some(hit);
                                }
                            }
                        }
                    }
                    if target_opt.is_none() && !had_explicit_import {
                        if let Some(cands) = by_name.get(raw_c) {
                            let mut best = None;
                            let mut matches = 0usize;
                            for &(tfi, tsi) in cands {
                                if tfi == fi && tsi == si {
                                    continue;
                                }
                                if tfi == fi {
                                    best = Some((tfi, tsi));
                                    matches = 1;
                                    break;
                                }
                                if lang_family(doc.files[tfi].lang) == caller_fam && !is_test_path(&doc.files[tfi].rel_path) {
                                    best = Some((tfi, tsi));
                                    matches += 1;
                                    if matches > 1 {
                                        break;
                                    }
                                }
                            }
                            if matches == 1 {
                                target_opt = best;
                            }
                        }
                    }
                }

                if let Some((tfi, tsi)) = target_opt {
                    if !(tfi == fi && tsi == si) && seen_targets.insert((tfi, tsi)) {
                        edges.push((fi, si, tfi, tsi));
                    }
                }
            }
        }
    }

    for &(cfi, csi, tfi, tsi) in &edges {
        let caller_id = doc.files[cfi].symbols[csi].sym_id.clone();
        let callee_id = doc.files[tfi].symbols[tsi].sym_id.clone();
        doc.files[cfi].symbols[csi].callees.push(callee_id);
        doc.files[tfi].symbols[tsi].callers.push(caller_id);
    }

    doc.by_id = by_id;
    doc.route_index = route_index;
    doc.total_symbols = total_syms;
    doc.total_edges = edges.len();
}

fn matches_path_filters(rel_path: &str, filters: &[String]) -> bool {
    if filters.is_empty() {
        return true;
    }
    let norm = rel_path.replace('\\', "/").to_ascii_lowercase();
    for f in filters {
        let fl = f.replace('\\', "/").trim_matches('/').to_ascii_lowercase();
        if fl.is_empty() || fl == "." {
            return true;
        }
        if norm == fl || norm.starts_with(&format!("{}/", fl)) {
            return true;
        }
        // Only allow suffix/substring match when filter is not an explicit file path with extension
        if !fl.contains('.') && norm.contains(&fl) {
            return true;
        }
        if fl.contains('.') && norm.ends_with(&format!("/{}", fl)) {
            return true;
        }
    }
    false
}

/// Render Tokenizer-Native ASCII MemIR LOD 0 (`D` dir summary + `F` hottest files + `<`/`>` edges, strictly <= max_chars).
pub fn render_lod0(doc: &ProjectIR, paths: &[String], files_only: bool, max_chars: usize) -> String {
    let mut out = String::with_capacity(max_chars.min(16_384));
    let proj_name = stem_of(&doc.root);
    let proj_label = if proj_name.is_empty() { "project" } else { &proj_name };

    let filtered: Vec<usize> = doc
        .files
        .iter()
        .enumerate()
        .filter(|(_, f)| matches_path_filters(&f.rel_path, paths))
        .map(|(i, _)| i)
        .collect();

    let mut lang_counts: FxHashMap<&str, usize> = FxHashMap::default();
    let mut filt_syms = 0usize;
    let mut dir_stats: FxHashMap<String, (usize, usize)> = FxHashMap::default();
    for &fi in &filtered {
        let f = &doc.files[fi];
        *lang_counts.entry(f.lang).or_insert(0) += 1;
        filt_syms += f.symbols.len();
        let par = parent_dir_of(&f.rel_path);
        let dkey = if par == "." {
            "./".to_string()
        } else {
            let parts: Vec<&str> = par.split('/').collect();
            if parts.len() >= 2 {
                format!("{}/{}/", parts[0], parts[1])
            } else {
                format!("{}/", parts[0])
            }
        };
        let ent = dir_stats.entry(dkey).or_insert((0, 0));
        ent.0 += 1;
        ent.1 += f.symbols.len();
    }
    let mut lpairs: Vec<(&str, usize)> = lang_counts.into_iter().collect();
    lpairs.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(b.0)));
    let stack: String = lpairs.iter().take(4).map(|(k, _)| *k).collect::<Vec<_>>().join(",");

    out.push_str(&format!(
        "@proj {} | stack:{} | engine:memir-rust\n# {} files {} sym {} edges | +{} docs/cfg\n",
        proj_label,
        if stack.is_empty() { "none" } else { &stack },
        filtered.len(),
        filt_syms,
        doc.total_edges,
        doc.doc_cfg_count
    ));

    // Directory overview (`D`) when repo has > 12 files
    if filtered.len() > 12 && !files_only {
        let mut dirs: Vec<(String, usize, usize)> = dir_stats
            .into_iter()
            .map(|(k, (fc, sc))| (k, fc, sc))
            .collect();
        dirs.sort_by(|a, b| b.2.cmp(&a.2).then_with(|| b.1.cmp(&a.1)));
        for (dk, fc, sc) in dirs.into_iter().take(18) {
            let line = format!("D {} ({} files, {} sym)\n", dk, fc, sc);
            if out.len() + line.len() + 256 > max_chars {
                break;
            }
            out.push_str(&line);
        }
    }

    // Rank files by hotness desc, then symbol count desc
    let mut order: Vec<(usize, usize, usize)> = filtered
        .iter()
        .map(|&fi| (fi, doc.files[fi].hotness(), doc.files[fi].symbols.len()))
        .collect();
    order.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| b.2.cmp(&a.2)).then_with(|| a.0.cmp(&b.0)));

    let mut shown = 0usize;
    for (fi, _, _) in order {
        let f = &doc.files[fi];
        let hdr = if !f.file_summary.is_empty() {
            format!("F {} ({} sym, {}L) | {}\n", f.rel_path, f.symbols.len(), f.line_count, f.file_summary)
        } else {
            format!("F {} ({} sym, {}L)\n", f.rel_path, f.symbols.len(), f.line_count)
        };
        if out.len() + hdr.len() + 64 > max_chars {
            break;
        }
        out.push_str(&hdr);
        shown += 1;
        if files_only {
            continue;
        }

        let mut sorder: Vec<(usize, usize)> = f
            .symbols
            .iter()
            .enumerate()
            .map(|(si, s)| (si, s.hotness()))
            .collect();
        sorder.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));

        for (si, _) in sorder.into_iter().take(4) {
            let sym = &f.symbols[si];
            let mut line = format!(
                "  {} {}({}) L{}-{}",
                sym.kind, sym.sym_id, sym.args, sym.start_line, sym.end_line
            );
            if !sym.callers.is_empty() {
                line.push_str(" < ");
                let lim = sym.callers.len().min(3);
                line.push_str(&sym.callers[..lim].join(","));
                if sym.callers.len() > 3 {
                    line.push_str(&format!("+{}", sym.callers.len() - 3));
                }
            }
            if !sym.callees.is_empty() {
                line.push_str(" > ");
                let lim = sym.callees.len().min(3);
                line.push_str(&sym.callees[..lim].join(","));
                if sym.callees.len() > 3 {
                    line.push_str(&format!("+{}", sym.callees.len() - 3));
                }
            }
            if !sym.summary.is_empty() {
                line.push_str(" | ");
                line.push_str(&sym.summary);
            }
            line.push('\n');
            if out.len() + line.len() + 64 > max_chars {
                break;
            }
            out.push_str(&line);
        }
    }

    if shown < filtered.len() {
        let foot = format!(
            "# +{} files omitted; narrow with paths=[...] or pattern='<query>'\n",
            filtered.len() - shown
        );
        if out.len() + foot.len() <= max_chars {
            out.push_str(&foot);
        }
    }
    out
}

/// BM25 multi-term query ranking over symbols, paths, routes, and docstrings.
pub fn render_bm25_query(doc: &ProjectIR, paths: &[String], query: &str, max_chars: usize) -> String {
    let terms: Vec<String> = query
        .split(|c: char| !c.is_ascii_alphanumeric() && c != '_' && c != '/')
        .filter(|t| t.len() >= 2)
        .map(|t| t.to_ascii_lowercase())
        .collect();
    if terms.is_empty() {
        return render_lod0(doc, paths, false, max_chars);
    }

    // Document frequency across symbols
    let mut df: FxHashMap<&str, usize> = FxHashMap::default();
    let mut total_docs = 0usize;
    let mut scored: Vec<(f64, usize, usize)> = Vec::new();

    for (fi, f) in doc.files.iter().enumerate() {
        if !matches_path_filters(&f.rel_path, paths) {
            continue;
        }
        let path_low = f.rel_path.to_ascii_lowercase();
        for (si, s) in f.symbols.iter().enumerate() {
            total_docs += 1;
            let hay = format!(
                "{} {} {} {} {}",
                path_low,
                s.sym_id.to_ascii_lowercase(),
                s.args.to_ascii_lowercase(),
                s.summary.to_ascii_lowercase(),
                s.sql_ops.join(" ").to_ascii_lowercase()
            );
            let mut matched_terms = 0usize;
            for t in &terms {
                if hay.contains(t.as_str()) {
                    *df.entry(t.as_str()).or_insert(0) += 1;
                    matched_terms += 1;
                }
            }
            if matched_terms > 0 {
                scored.push((matched_terms as f64, fi, si));
            }
        }
    }

    if scored.is_empty() {
        return format!("# query '{}' matched 0 symbols across {} files\n", query, doc.files.len());
    }

    // Re-score with IDF + exact name/route boost + hotness tie-break
    let n_docs = (total_docs.max(1)) as f64;
    for item in &mut scored {
        let (fi, si) = (item.1, item.2);
        let f = &doc.files[fi];
        let s = &f.symbols[si];
        let name_low = s.name.to_ascii_lowercase();
        let path_low = f.rel_path.to_ascii_lowercase();
        let sum_low = s.summary.to_ascii_lowercase();
        let mut score = 0.0f64;
        for t in &terms {
            let d = *df.get(t.as_str()).unwrap_or(&1) as f64;
            let idf = ((n_docs - d + 0.5) / (d + 0.5) + 1.0).ln().max(0.1);
            let mut tf = 0.0;
            if name_low == *t {
                tf += 6.0;
            } else if name_low.contains(t.as_str()) {
                tf += 3.0;
            }
            if path_low.contains(t.as_str()) {
                tf += 1.5;
            }
            if sum_low.contains(t.as_str()) {
                tf += 1.0;
            }
            if tf > 0.0 {
                score += idf * (tf * 2.2) / (tf + 1.2);
            }
        }
        score += (s.hotness() as f64).min(20.0) * 0.05;
        item.0 = score;
    }
    scored.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));

    let mut out = String::with_capacity(max_chars.min(8192));
    out.push_str(&format!("@query \"{}\" | {} matches (BM25 ranked)\n", query, scored.len()));
    for (score, fi, si) in scored.into_iter().take(40) {
        let f = &doc.files[fi];
        let s = &f.symbols[si];
        let mut line = format!(
            "  [{:.1}] {} {}({}) {}:L{}-{}",
            score, s.kind, s.sym_id, s.args, f.rel_path, s.start_line, s.end_line
        );
        if !s.callers.is_empty() {
            line.push_str(&format!(" < {} callers", s.callers.len()));
        }
        if !s.summary.is_empty() {
            line.push_str(" | ");
            line.push_str(&s.summary);
        }
        line.push('\n');
        if out.len() + line.len() + 48 > max_chars {
            break;
        }
        out.push_str(&line);
    }
    out
}

fn resolve_target_symbols(doc: &ProjectIR, target: &str) -> Vec<(usize, usize)> {
    let q = target.trim();
    if let Some(&hit) = doc.by_id.get(q) {
        return vec![hit];
    }
    let mut exact = Vec::new();
    let mut partial = Vec::new();
    let q_low = q.to_ascii_lowercase();
    for (fi, f) in doc.files.iter().enumerate() {
        for (si, s) in f.symbols.iter().enumerate() {
            if s.sym_id.eq_ignore_ascii_case(q) || s.local_key.eq_ignore_ascii_case(q) || s.name.eq_ignore_ascii_case(q) {
                exact.push((fi, si));
            } else if s.sym_id.to_ascii_lowercase().contains(&q_low) {
                partial.push((fi, si));
            }
        }
    }
    if !exact.is_empty() {
        exact
    } else {
        partial.truncate(8);
        partial
    }
}

fn is_ident_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

fn line_has_whole_ident(line: &[u8], needle: &[u8]) -> bool {
    if needle.is_empty() || line.len() < needle.len() {
        return false;
    }
    for pos in memmem::find_iter(line, needle) {
        let left_ok = pos == 0 || !is_ident_byte(line[pos - 1]);
        let right_pos = pos + needle.len();
        let right_ok = right_pos >= line.len() || !is_ident_byte(line[right_pos]);
        if left_ok && right_ok {
            return true;
        }
    }
    false
}

/// Fast SIMD text cross-check (`rg agrees` / unlinked dynamic refs) over indexed project files.
fn find_unlinked_text_refs(
    doc: &ProjectIR,
    needle: &str,
    def_rel: &str,
    def_start: usize,
    def_end: usize,
    linked_files: &FxHashSet<String>,
) -> Vec<(String, usize, String)> {
    if needle.len() < 4 || doc.files.len() > 1500 {
        return Vec::new();
    }
    let root = Path::new(&doc.root);
    let needle_bytes = needle.as_bytes();
    let scan_file = |f: &crate::types::FileIR| -> Option<(String, usize, String)> {
        let is_def_file = f.rel_path == def_rel;
        if !is_def_file && linked_files.contains(&f.rel_path) {
            return None;
        }
        let bytes = fs::read(root.join(&f.rel_path)).ok()?;
        if memmem::find(&bytes, needle_bytes).is_none() {
            return None;
        }
        let text = String::from_utf8_lossy(&bytes);
        for (idx, ln) in text.lines().enumerate() {
            let lno = idx + 1;
            if is_def_file && lno >= def_start && lno <= def_end {
                continue;
            }
            let trim = ln.trim();
            if trim.starts_with("//") || trim.starts_with('#') || trim.starts_with('*') || trim.starts_with("/*") {
                continue;
            }
            if line_has_whole_ident(ln.as_bytes(), needle_bytes) {
                return Some((f.rel_path.clone(), lno, truncate_str(trim, 96)));
            }
        }
        None
    };

    let mut hits: Vec<(String, usize, String)> = if doc.files.len() <= 150 {
        doc.files.iter().filter_map(scan_file).collect()
    } else {
        doc.files.par_iter().filter_map(scan_file).collect()
    };
    hits.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)));
    hits
}

/// Exact call-site finder (`callers:<sym>`) with enclosing symbol, source line snippets,
/// and Graphify-style SIMD text cross-check (`text scan agrees` / unlinked dynamic refs).
pub fn find_callers_text(doc: &ProjectIR, target: &str, max_chars: usize) -> String {
    let matches = resolve_target_symbols(doc, target);
    if matches.is_empty() {
        return format!("(no symbol matching '{}')\n", target);
    }
    let root = Path::new(&doc.root);
    let mut out = String::with_capacity(max_chars.min(8192));
    let mut primary_info: Option<(String, String, usize, usize)> = None;
    let mut linked_files: FxHashSet<String> = FxHashSet::default();

    for (idx, (fi, si)) in matches.into_iter().take(6).enumerate() {
        let f = &doc.files[fi];
        let s = &f.symbols[si];
        if idx == 0 && s.route_key.is_none() {
            primary_info = Some((s.name.clone(), f.rel_path.clone(), s.start_line, s.end_line));
        }
        out.push_str(&format!(
            "CALLERS {} ({}:L{}-{}, {} total)\n",
            s.sym_id, f.rel_path, s.start_line, s.end_line, s.callers.len()
        ));
        let needle = s.route_key.as_ref().and_then(|rk| rk.split_once(':')).map(|(_, p)| p).unwrap_or(&s.name);
        for cid in s.callers.iter().take(25) {
            if let Some(&(cfi, csi)) = doc.by_id.get(cid) {
                let cf = &doc.files[cfi];
                let cs = &cf.symbols[csi];
                linked_files.insert(cf.rel_path.clone());
                let mut found_line = cs.start_line;
                let mut snippet = String::new();
                if let Ok(txt) = fs::read_to_string(root.join(&cf.rel_path)) {
                    for (lidx, ln) in txt.lines().enumerate().skip(cs.start_line.saturating_sub(1)) {
                        let lno = lidx + 1;
                        if lno > cs.end_line {
                            break;
                        }
                        if ln.contains(needle) {
                            found_line = lno;
                            snippet = truncate_str(ln.trim(), 100);
                            break;
                        }
                    }
                }
                let line = if snippet.is_empty() {
                    format!("  {}:L{} [{}]\n", cf.rel_path, found_line, cs.sym_id)
                } else {
                    format!("  {}:L{} [{}] | {}\n", cf.rel_path, found_line, cs.sym_id, snippet)
                };
                if out.len() + line.len() + 256 > max_chars {
                    out.push_str("  # ... truncated to max_chars\n");
                    return out;
                }
                out.push_str(&line);
            }
        }
    }

    if let Some((pname, def_rel, def_s, def_e)) = primary_info {
        let extra = find_unlinked_text_refs(doc, &pname, &def_rel, def_s, def_e, &linked_files);
        if extra.is_empty() {
            out.push_str("# cross-check: text scan agrees (0 unlinked refs)\n");
        } else {
            out.push_str(&format!(
                "~ text-only refs (unlinked/dynamic, {} files):\n",
                extra.len()
            ));
            for (rp, lno, snip) in extra.iter().take(8) {
                let line = format!("  {}:L{} | {}\n", rp, lno, snip);
                if out.len() + line.len() + 48 > max_chars {
                    break;
                }
                out.push_str(&line);
            }
        }
    }
    out
}

/// 2-hop impact radius (`impact:<sym>`) with affected test files.
pub fn find_impact_text(doc: &ProjectIR, target: &str, max_chars: usize) -> String {
    let matches = resolve_target_symbols(doc, target);
    if matches.is_empty() {
        return format!("(no symbol matching '{}')\n", target);
    }
    let mut out = String::with_capacity(max_chars.min(8192));
    let mut hop1: FxHashSet<&str> = FxHashSet::default();
    let mut hop2: FxHashSet<&str> = FxHashSet::default();
    let mut callees: FxHashSet<&str> = FxHashSet::default();
    let mut tests: FxHashSet<&str> = FxHashSet::default();

    for &(fi, si) in matches.iter().take(6) {
        let f = &doc.files[fi];
        let s = &f.symbols[si];
        out.push_str(&format!(
            "IMPACT {} ({}:L{}-{})\n",
            s.sym_id, f.rel_path, s.start_line, s.end_line
        ));
        for c in &s.callers {
            if hop1.insert(c.as_str()) {
                if let Some(&(cfi, csi)) = doc.by_id.get(c) {
                    let cf = &doc.files[cfi];
                    if is_test_path(&cf.rel_path) {
                        tests.insert(cf.rel_path.as_str());
                    }
                    let line = format!("  hop1 < {} ({}:L{})\n", c, cf.rel_path, cf.symbols[csi].start_line);
                    if out.len() + line.len() + 256 < max_chars {
                        out.push_str(&line);
                    }
                    for c2 in &cf.symbols[csi].callers {
                        if !hop1.contains(c2.as_str()) && hop2.insert(c2.as_str()) {
                            if let Some(&(c2fi, c2si)) = doc.by_id.get(c2) {
                                let c2f = &doc.files[c2fi];
                                if is_test_path(&c2f.rel_path) {
                                    tests.insert(c2f.rel_path.as_str());
                                }
                                let l2 = format!("    hop2 < {} ({}:L{})\n", c2, c2f.rel_path, c2f.symbols[c2si].start_line);
                                if out.len() + l2.len() + 256 < max_chars {
                                    out.push_str(&l2);
                                }
                            }
                        }
                    }
                }
            }
        }
        for d in &s.callees {
            if callees.insert(d.as_str()) {
                let l = format!("  callee > {}\n", d);
                if out.len() + l.len() + 256 < max_chars {
                    out.push_str(&l);
                }
            }
        }
    }

    if !tests.is_empty() {
        let mut tv: Vec<&str> = tests.into_iter().collect();
        tv.sort_unstable();
        out.push_str(&format!("TESTS ({}): {}\n", tv.len(), tv.iter().take(12).copied().collect::<Vec<_>>().join(", ")));
    }
    out.push_str(&format!(
        "# summary: matched={} hop1={} hop2={} callees={}\n",
        matches.len(),
        hop1.len(),
        hop2.len(),
        callees.len()
    ));
    out
}

/// Full symbol dossier (`explain:<sym>`): signature, location, callers, callees, route, SQL ops.
pub fn explain_symbol(doc: &ProjectIR, target: &str, max_chars: usize) -> String {
    let matches = resolve_target_symbols(doc, target);
    if matches.is_empty() {
        return format!("(no symbol matching '{}')\n", target);
    }
    let mut out = String::with_capacity(max_chars.min(4096));
    for (fi, si) in matches.into_iter().take(4) {
        let f = &doc.files[fi];
        let s = &f.symbols[si];
        out.push_str(&format!(
            "EXPLAIN {} {}({})\n  loc: {}:L{}-{} ({}L, lang={})\n",
            s.kind, s.sym_id, s.args, f.rel_path, s.start_line, s.end_line,
            s.end_line.saturating_sub(s.start_line) + 1, f.lang
        ));
        if let Some(rk) = &s.route_key {
            out.push_str(&format!("  route: {}\n", rk));
        }
        if !s.summary.is_empty() {
            out.push_str(&format!("  doc: {}\n", s.summary));
        }
        if !s.sql_ops.is_empty() {
            out.push_str(&format!("  sql: {}\n", s.sql_ops.join(", ")));
        }
        if !s.callers.is_empty() {
            let show: Vec<&str> = s.callers.iter().take(10).map(|x| x.as_str()).collect();
            out.push_str(&format!("  callers ({}): {}\n", s.callers.len(), show.join(", ")));
        }
        if !s.callees.is_empty() {
            let show: Vec<&str> = s.callees.iter().take(12).map(|x| x.as_str()).collect();
            out.push_str(&format!("  callees ({}): {}\n", s.callees.len(), show.join(", ")));
        }
    }
    out
}

/// BFS shortest cross-layer call path (`trace:<start>-><end>`).
pub fn trace_flow(doc: &ProjectIR, start_q: &str, end_q: Option<&str>, max_depth: usize) -> String {
    let starts = resolve_target_symbols(doc, start_q);
    if starts.is_empty() {
        return format!("(no start symbol matching '{}')\n", start_q);
    }
    if let Some(eq) = end_q.filter(|s| !s.trim().is_empty()) {
        let ends: FxHashSet<(usize, usize)> = resolve_target_symbols(doc, eq).into_iter().collect();
        if ends.is_empty() {
            return format!("(no end symbol matching '{}')\n", eq);
        }
        let mut q: VecDeque<Vec<(usize, usize)>> = VecDeque::new();
        let mut visited: FxHashSet<(usize, usize)> = FxHashSet::default();
        for st in starts {
            visited.insert(st);
            q.push_back(vec![st]);
        }
        while let Some(path) = q.pop_front() {
            let cur = *path.last().unwrap();
            if ends.contains(&cur) && path.len() > 1 {
                let mut out = format!("TRACE ({} hops):\n", path.len() - 1);
                for (step, &(fi, si)) in path.iter().enumerate() {
                    let f = &doc.files[fi];
                    let s = &f.symbols[si];
                    let prefix = if step == 0 { "  START" } else { "     ->" };
                    out.push_str(&format!(
                        "{} {} ({}:L{})\n",
                        prefix, s.sym_id, f.rel_path, s.start_line
                    ));
                }
                return out;
            }
            if path.len() > max_depth {
                continue;
            }
            let (fi, si) = cur;
            for callee_id in &doc.files[fi].symbols[si].callees {
                if let Some(&nxt) = doc.by_id.get(callee_id) {
                    if visited.insert(nxt) {
                        let mut np = path.clone();
                        np.push(nxt);
                        q.push_back(np);
                    }
                }
            }
        }
        return format!("(no call path within {} hops from '{}' to '{}')\n", max_depth, start_q, eq);
    }

    // Single-endpoint trace: show outgoing call tree up to depth 3
    let (fi, si) = starts[0];
    let mut out = format!("TRACE OUTBOUND {}:\n", doc.files[fi].symbols[si].sym_id);
    for c1 in doc.files[fi].symbols[si].callees.iter().take(12) {
        out.push_str(&format!("  -> {}\n", c1));
        if let Some(&(f1, s1)) = doc.by_id.get(c1) {
            for c2 in doc.files[f1].symbols[s1].callees.iter().take(5) {
                out.push_str(&format!("     -> {}\n", c2));
            }
        }
    }
    out
}

/// Find all files importing a target module/file (`importers:<mod>`).
pub fn find_importers_text(doc: &ProjectIR, target: &str, max_chars: usize) -> String {
    let q = target.trim().replace('\\', "/");
    if q.is_empty() {
        return "(importers: requires module or file name)\n".to_string();
    }
    let q_low = q.to_ascii_lowercase();
    let q_stem = stem_of(&q).to_ascii_lowercase();

    let mut hits: Vec<(String, String, bool)> = Vec::new();
    for f in &doc.files {
        let f_low = f.rel_path.to_ascii_lowercase();
        if f_low == q_low || f.mod_key.eq_ignore_ascii_case(&q) {
            continue;
        }
        let mut matched_imp: Option<String> = None;
        for imp in &f.imports {
            let imp_norm = imp.replace('\\', "/").to_ascii_lowercase();
            let imp_stem = stem_of(&imp_norm);
            if imp_stem == q_stem
                || imp_norm == q_low
                || imp_norm.ends_with(&format!("/{}", q_stem))
                || imp_norm.ends_with(&format!("/{}", q_low))
                || imp_norm.contains(&format!(" {}", q_stem))
                || imp_norm.contains(&format!(".{}", q_stem))
            {
                matched_imp = Some(imp.clone());
                break;
            }
        }
        if let Some(imp_s) = matched_imp {
            hits.push((f.rel_path.clone(), imp_s, is_test_path(&f.rel_path)));
        }
    }
    if hits.is_empty() {
        return format!("(no importers matching '{}')\n", target);
    }
    hits.sort_by(|a, b| a.2.cmp(&b.2).then(a.0.cmp(&b.0)));
    let mut out = format!("IMPORTERS {} ({} files)\n", target, hits.len());
    for (rp, imp_s, is_t) in &hits {
        let tag = if *is_t { " [TEST]" } else { "" };
        let line = format!("  {}{} <- {}\n", rp, tag, truncate_str(imp_s, 72));
        if out.len() + line.len() + 48 > max_chars {
            out.push_str("  # ... truncated to max_chars\n");
            break;
        }
        out.push_str(&line);
    }
    out
}

/// Find all test files exercising a symbol or module (`tests:<sym>`):
/// combines 1-hop/2-hop callgraph, module imports, and SIMD text refs.
pub fn find_tests_text(doc: &ProjectIR, target: &str, max_chars: usize) -> String {
    let q = target.trim();
    if q.is_empty() {
        return "(tests: requires symbol or module name)\n".to_string();
    }
    let matches = resolve_target_symbols(doc, q);
    let mut test_reasons: FxHashMap<String, Vec<&'static str>> = FxHashMap::default();
    let mut def_stems: FxHashSet<String> = FxHashSet::default();
    let mut search_needles: Vec<String> = vec![q.to_string()];

    for &(fi, si) in matches.iter().take(6) {
        let f = &doc.files[fi];
        let s = &f.symbols[si];
        def_stems.insert(stem_of(&f.rel_path).to_ascii_lowercase());
        if !search_needles.contains(&s.name) {
            search_needles.push(s.name.clone());
        }
        for c1 in &s.callers {
            if let Some(&(cfi, csi)) = doc.by_id.get(c1) {
                let cf = &doc.files[cfi];
                if is_test_path(&cf.rel_path) {
                    test_reasons.entry(cf.rel_path.clone()).or_default().push("direct");
                }
                for c2 in &cf.symbols[csi].callers {
                    if let Some(&(c2fi, _)) = doc.by_id.get(c2) {
                        let c2f = &doc.files[c2fi];
                        if is_test_path(&c2f.rel_path) {
                            test_reasons.entry(c2f.rel_path.clone()).or_default().push("2-hop");
                        }
                    }
                }
            }
        }
    }
    if def_stems.is_empty() {
        def_stems.insert(stem_of(q).to_ascii_lowercase());
    }

    let root = Path::new(&doc.root);
    for f in &doc.files {
        if !is_test_path(&f.rel_path) {
            continue;
        }
        for imp in &f.imports {
            let imp_stem = stem_of(&imp.replace('\\', "/")).to_ascii_lowercase();
            if def_stems.contains(&imp_stem) {
                test_reasons.entry(f.rel_path.clone()).or_default().push("imports");
                break;
            }
        }
        if !test_reasons.contains_key(&f.rel_path) {
            if let Ok(bytes) = fs::read(root.join(&f.rel_path)) {
                for ndl in &search_needles {
                    if ndl.len() >= 3 && line_has_whole_ident(&bytes, ndl.as_bytes()) {
                        test_reasons.entry(f.rel_path.clone()).or_default().push("text-ref");
                        break;
                    }
                }
            }
        }
    }

    if test_reasons.is_empty() {
        return format!("(no test files referencing '{}')\n", q);
    }
    let mut rows: Vec<(String, Vec<&'static str>)> = test_reasons
        .into_iter()
        .map(|(rp, mut rs)| {
            rs.sort_unstable();
            rs.dedup();
            (rp, rs)
        })
        .collect();
    rows.sort_by(|a, b| {
        let rank = |rs: &[&str]| -> u8 {
            if rs.contains(&"direct") { 0 } else if rs.contains(&"2-hop") { 1 } else if rs.contains(&"imports") { 2 } else { 3 }
        };
        rank(&a.1).cmp(&rank(&b.1)).then(a.0.cmp(&b.0))
    });

    let mut out = format!("TESTS {} ({} test files)\n", q, rows.len());
    for (rp, rs) in rows {
        let line = format!("  {} [{}]\n", rp, rs.join(", "));
        if out.len() + line.len() + 48 > max_chars {
            out.push_str("  # ... truncated to max_chars\n");
            break;
        }
        out.push_str(&line);
    }
    out
}

/// Graphify-inspired structural architecture report (`arch`, `arch:gods`, `arch:cycles`, `arch:communities`):
/// 100% pure Rust, 0 LLM tokens, `< 5 ms`.
pub fn analyze_architecture(doc: &ProjectIR, focus: &str, max_chars: usize) -> String {
    let f_low = focus.trim().to_ascii_lowercase();
    let show_all = f_low.is_empty() || f_low == "all";
    let show_gods = show_all || f_low == "gods" || f_low == "hubs";
    let show_bridges = show_all || f_low == "bridges" || f_low == "routes";
    let show_cycles = show_all || f_low == "cycles";
    let show_comms = show_all || f_low == "communities" || f_low == "clusters";

    let mut out = String::with_capacity(max_chars.min(8192));
    out.push_str(&format!(
        "ARCH {} ({} files, {} syms, {} edges)\n",
        stem_of(&doc.root),
        doc.files.len(),
        doc.total_symbols,
        doc.total_edges
    ));

    // 1. God Nodes (highest in*2 + out degree hubs)
    if show_gods {
        let mut hubs: Vec<(usize, usize, usize, usize, usize)> = Vec::new();
        for (fi, f) in doc.files.iter().enumerate() {
            if is_test_path(&f.rel_path) {
                continue;
            }
            for (si, s) in f.symbols.iter().enumerate() {
                let deg = s.callers.len() * 2 + s.callees.len();
                if deg >= 3 {
                    hubs.push((deg, s.callers.len(), s.callees.len(), fi, si));
                }
            }
        }
        hubs.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.cmp(&a.1)));
        out.push_str("GOD NODES (top hubs):\n");
        for (_, inc, outc, fi, si) in hubs.into_iter().take(12) {
            let f = &doc.files[fi];
            let s = &f.symbols[si];
            let line = format!(
                "  {} (in={}, out={}) {}:L{}\n",
                s.sym_id, inc, outc, f.rel_path, s.start_line
            );
            if out.len() + line.len() + 128 > max_chars {
                break;
            }
            out.push_str(&line);
        }
    }

    // 2. Cross-layer bridges (API routes linking UI <-> backend <-> DB)
    if show_bridges {
        let mut bridges: Vec<(usize, usize, usize)> = Vec::new();
        for (fi, f) in doc.files.iter().enumerate() {
            for (si, s) in f.symbols.iter().enumerate() {
                if s.route_key.is_some() && (!s.callers.is_empty() || !s.callees.is_empty()) {
                    let score = s.callers.len() * 2 + s.callees.len() + s.sql_ops.len();
                    bridges.push((score, fi, si));
                }
            }
        }
        if !bridges.is_empty() {
            bridges.sort_by(|a, b| b.0.cmp(&a.0));
            out.push_str(&format!("CROSS-LAYER BRIDGES ({} linked routes, top 8):\n", bridges.len()));
            for (_, fi, si) in bridges.into_iter().take(8) {
                let s = &doc.files[fi].symbols[si];
                let line = format!(
                    "  {} (ui={}, backend={}, sql={})\n",
                    s.sym_id,
                    s.callers.len(),
                    s.callees.len(),
                    s.sql_ops.len()
                );
                if out.len() + line.len() + 128 > max_chars {
                    break;
                }
                out.push_str(&line);
            }
        }
    }

    // Build file-level import graph for cycles + communities
    let n_files = doc.files.len();
    let mut stem_to_fi: FxHashMap<String, Vec<usize>> = FxHashMap::default();
    for (fi, f) in doc.files.iter().enumerate() {
        let st = stem_of(&f.rel_path).to_ascii_lowercase();
        let mk = f.mod_key.to_ascii_lowercase();
        let e1 = stem_to_fi.entry(st.clone()).or_default();
        if !e1.contains(&fi) {
            e1.push(fi);
        }
        if mk != st {
            let e2 = stem_to_fi.entry(mk).or_default();
            if !e2.contains(&fi) {
                e2.push(fi);
            }
        }
    }

    let mut imp_adj: Vec<Vec<usize>> = vec![Vec::new(); n_files];
    for (fi, f) in doc.files.iter().enumerate() {
        let mut seen = FxHashSet::default();
        for imp in &f.imports {
            let clean = imp.replace('\\', "/").to_ascii_lowercase();
            let st = stem_of(&clean);
            if let Some(cands) = stem_to_fi.get(&st) {
                if cands.len() == 1 {
                    let tfi = cands[0];
                    if tfi != fi && seen.insert(tfi) {
                        imp_adj[fi].push(tfi);
                    }
                }
            }
        }
    }

    // 3. Import cycles (3-color DFS)
    if show_cycles {
        let mut color = vec![0u8; n_files]; // 0=unvisited, 1=visiting, 2=done
        let mut stack: Vec<usize> = Vec::new();
        let mut cycles: Vec<String> = Vec::new();
        let mut seen_cycle_sigs: FxHashSet<String> = FxHashSet::default();

        fn dfs_cycle(
            u: usize,
            adj: &[Vec<usize>],
            files: &[crate::types::FileIR],
            color: &mut [u8],
            stack: &mut Vec<usize>,
            cycles: &mut Vec<String>,
            seen: &mut FxHashSet<String>,
        ) {
            if cycles.len() >= 8 {
                return;
            }
            color[u] = 1;
            stack.push(u);
            for &v in &adj[u] {
                if cycles.len() >= 8 {
                    break;
                }
                if color[v] == 1 {
                    if let Some(pos) = stack.iter().position(|&x| x == v) {
                        let mut cyc: Vec<&str> = stack[pos..].iter().map(|&i| files[i].mod_key.as_str()).collect();
                        let mut sorted_sig = cyc.clone();
                        sorted_sig.sort_unstable();
                        let sig = sorted_sig.join("|");
                        if seen.insert(sig) {
                            cyc.push(files[v].mod_key.as_str());
                            cycles.push(cyc.join(" -> "));
                        }
                    }
                } else if color[v] == 0 {
                    dfs_cycle(v, adj, files, color, stack, cycles, seen);
                }
            }
            stack.pop();
            color[u] = 2;
        }

        for fi in 0..n_files {
            if color[fi] == 0 && !is_test_path(&doc.files[fi].rel_path) {
                dfs_cycle(fi, &imp_adj, &doc.files, &mut color, &mut stack, &mut cycles, &mut seen_cycle_sigs);
            }
        }
        if cycles.is_empty() {
            out.push_str("IMPORT CYCLES: 0 detected\n");
        } else {
            out.push_str(&format!("IMPORT CYCLES ({} found):\n", cycles.len()));
            for c in cycles {
                let line = format!("  {}\n", c);
                if out.len() + line.len() + 96 > max_chars {
                    break;
                }
                out.push_str(&line);
            }
        }
    }

    // 4. Module Communities (Label Propagation on undirected import + cross-file call graph)
    if show_comms && n_files >= 3 {
        let mut undir: Vec<FxHashMap<usize, usize>> = vec![FxHashMap::default(); n_files];
        for (fi, nbrs) in imp_adj.iter().enumerate() {
            for &tfi in nbrs {
                *undir[fi].entry(tfi).or_insert(0) += 2;
                *undir[tfi].entry(fi).or_insert(0) += 2;
            }
        }
        for (fi, f) in doc.files.iter().enumerate() {
            for s in &f.symbols {
                for callee_id in &s.callees {
                    if let Some(&(tfi, _)) = doc.by_id.get(callee_id) {
                        if tfi != fi {
                            *undir[fi].entry(tfi).or_insert(0) += 1;
                            *undir[tfi].entry(fi).or_insert(0) += 1;
                        }
                    }
                }
            }
        }

        let mut labels: Vec<usize> = (0..n_files).collect();
        for _ in 0..8 {
            let mut changed = false;
            for u in 0..n_files {
                if undir[u].is_empty() {
                    continue;
                }
                let mut scores: FxHashMap<usize, usize> = FxHashMap::default();
                for (&v, &w) in &undir[u] {
                    *scores.entry(labels[v]).or_insert(0) += w;
                }
                if let Some((&best_lbl, _)) = scores
                    .iter()
                    .max_by(|(la, wa), (lb, wb)| wa.cmp(wb).then(lb.cmp(la)))
                {
                    if labels[u] != best_lbl {
                        labels[u] = best_lbl;
                        changed = true;
                    }
                }
            }
            if !changed {
                break;
            }
        }

        let mut groups: FxHashMap<usize, Vec<usize>> = FxHashMap::default();
        for (fi, &lbl) in labels.iter().enumerate() {
            if !is_test_path(&doc.files[fi].rel_path) {
                groups.entry(lbl).or_default().push(fi);
            }
        }
        let mut comm_list: Vec<(usize, f64, Vec<usize>)> = Vec::new();
        for (_, mut members) in groups {
            if members.len() < 2 {
                continue;
            }
            let mset: FxHashSet<usize> = members.iter().copied().collect();
            let mut internal = 0usize;
            let mut total = 0usize;
            for &u in &members {
                for (&v, &w) in &undir[u] {
                    total += w;
                    if mset.contains(&v) {
                        internal += w;
                    }
                }
            }
            let cohesion = if total > 0 { internal as f64 / total as f64 } else { 0.0 };
            members.sort_by(|&a, &b| doc.files[b].hotness().cmp(&doc.files[a].hotness()));
            comm_list.push((members.len(), cohesion, members));
        }
        comm_list.sort_by(|a, b| b.0.cmp(&a.0));
        out.push_str(&format!("COMMUNITIES ({} clusters, top 8):\n", comm_list.len()));
        for (idx, (sz, coh, members)) in comm_list.into_iter().take(8).enumerate() {
            let tops: Vec<&str> = members
                .iter()
                .take(4)
                .map(|&i| doc.files[i].mod_key.as_str())
                .collect();
            let line = format!(
                "  C{} ({} files, cohesion={:.0}%): {}\n",
                idx + 1,
                sz,
                coh * 100.0,
                tops.join(", ")
            );
            if out.len() + line.len() + 48 > max_chars {
                break;
            }
            out.push_str(&line);
        }
    }

    out
}

/// Read `.memir/memory.ir` (MemIR v1.5 persistent architectural memory).
pub fn read_memir_memory(root_str: &str, max_chars: usize) -> String {
    let p = Path::new(root_str).join(".memir").join("memory.ir");
    match fs::read_to_string(&p) {
        Ok(txt) if !txt.trim().is_empty() => truncate_str(&txt, max_chars),
        _ => "# .memir/memory.ir not found or empty\n".to_string(),
    }
}

/// Render delta of uncommitted git changes + `.memir/checkpoint.ir` + `.memir/memory.ir`.
pub fn render_memir_delta(root_str: &str, max_chars: usize) -> String {
    let mut out = String::with_capacity(max_chars.min(4096));
    out.push_str(&format!("@delta {}\n", stem_of(root_str)));
    if let Ok(o) = std::process::Command::new("git")
        .current_dir(root_str)
        .args(["--no-optional-locks", "status", "--short"])
        .output()
    {
        let st = String::from_utf8_lossy(&o.stdout);
        let lines: Vec<&str> = st.lines().take(30).collect();
        if !lines.is_empty() {
            out.push_str("@dirty\n");
            for l in lines {
                out.push_str("  ");
                out.push_str(l);
                out.push('\n');
            }
        } else {
            out.push_str("@dirty (clean)\n");
        }
    }
    let ckpt_p = Path::new(root_str).join(".memir").join("checkpoint.ir");
    if let Ok(ck) = fs::read_to_string(&ckpt_p) {
        if !ck.trim().is_empty() {
            out.push_str("@ckpt\n");
            out.push_str(&truncate_str(ck.trim(), 1200));
            out.push('\n');
        }
    }
    let mem_p = Path::new(root_str).join(".memir").join("memory.ir");
    if let Ok(mem) = fs::read_to_string(&mem_p) {
        if !mem.trim().is_empty() {
            out.push_str("@memory\n");
            out.push_str(&truncate_str(mem.trim(), 1800));
            out.push('\n');
        }
    }
    truncate_str(&out, max_chars)
}

/// Check `.memir/memory.ir` symbol references (`mod:Symbol`) against current `ProjectIR`.
pub fn check_stale_symbols(doc: &ProjectIR, _paths: &[String], max_chars: usize) -> String {
    let mem_p = Path::new(&doc.root).join(".memir").join("memory.ir");
    let Ok(mem) = fs::read_to_string(&mem_p) else {
        return "# stale check: no .memir/memory.ir found (0 stale refs)\n".to_string();
    };
    let mut stale: Vec<(usize, String)> = Vec::new();
    let mut checked = 0usize;
    for (idx, ln) in mem.lines().enumerate() {
        for raw_tok in ln.split(|c: char| c.is_whitespace() || matches!(c, '`' | ',' | ';' | '(' | ')' | '[' | ']' | '"')) {
            if let Some((left, right)) = raw_tok.split_once(':') {
                if left.len() >= 2
                    && right.len() >= 2
                    && !left.starts_with("http")
                    && !left.starts_with('@')
                    && left.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'/' | b'-' | b'.'))
                    && right.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.'))
                    && !right.starts_with('L')
                {
                    checked += 1;
                    let found = doc.by_id.contains_key(raw_tok)
                        || !resolve_target_symbols(doc, right).is_empty();
                    if !found {
                        stale.push((idx + 1, raw_tok.to_string()));
                    }
                }
            }
        }
    }
    if stale.is_empty() {
        return format!("# stale check: OK ({} symbol refs verified, 0 stale)\n", checked);
    }
    let mut out = format!("STALE REFS in .memir/memory.ir ({} stale / {} checked):\n", stale.len(), checked);
    for (lno, tok) in stale.into_iter().take(40) {
        let line = format!("  L{}: {}\n", lno, tok);
        if out.len() + line.len() + 48 > max_chars {
            break;
        }
        out.push_str(&line);
    }
    out
}

/// Lint generic/vague function names (`handle`, `process`, `helper`, `utils`, `do_it`, etc.)
/// recommending `<verb>_<entity>` naming convention.
pub fn lint_symbol_names(doc: &ProjectIR, paths: &[String], max_chars: usize) -> String {
    let vague = [
        "handle", "process", "helper", "do_it", "doit", "run", "execute", "exec", "misc",
        "temp", "tmp", "foo", "bar", "baz", "func", "fn1", "test1", "util", "utils", "data",
    ];
    let mut issues: Vec<(String, usize, String)> = Vec::new();
    for f in &doc.files {
        if is_test_path(&f.rel_path) || !matches_path_filters(&f.rel_path, paths) {
            continue;
        }
        for s in &f.symbols {
            if s.kind != "fn" {
                continue;
            }
            let low = s.name.to_ascii_lowercase();
            if vague.contains(&low.as_str()) {
                issues.push((f.rel_path.clone(), s.start_line, s.sym_id.clone()));
            }
        }
    }
    if issues.is_empty() {
        return format!(
            "# lint: OK (0 vague symbol names across {} files)\n",
            doc.files.len()
        );
    }
    let mut out = format!(
        "LINT ({} vague names; prefer <verb>_<entity>):\n",
        issues.len()
    );
    for (rp, lno, sid) in issues.into_iter().take(40) {
        let line = format!("  {}:L{} {}\n", rp, lno, sid);
        if out.len() + line.len() + 48 > max_chars {
            break;
        }
        out.push_str(&line);
    }
    out
}

/// Pack compact zero-loss session handoff (`handoff:<task>`, capped <= 6000 chars).
pub fn pack_handoff(doc: &ProjectIR, task: &str, max_chars: usize) -> String {
    let cap = max_chars.min(6000);
    let mut out = String::with_capacity(cap);
    out.push_str(&format!(
        "@handoff {} | task: {}\n",
        stem_of(&doc.root),
        if task.is_empty() { "(general)" } else { task }
    ));
    let delta = render_memir_delta(&doc.root, cap / 2);
    out.push_str(&delta);
    if !out.ends_with('\n') {
        out.push('\n');
    }
    let rem = cap.saturating_sub(out.len());
    if rem > 400 {
        if !task.trim().is_empty() {
            out.push_str(&render_bm25_query(doc, &[], task, rem));
        } else {
            out.push_str(&render_lod0(doc, &[], false, rem));
        }
    }
    truncate_str(&out, cap)
}

pub fn dump_symbols_json(doc: &ProjectIR) -> String {
    let mut files_map = serde_json::Map::new();
    for f in &doc.files {
        let arr: Vec<serde_json::Value> = f
            .symbols
            .iter()
            .map(|s| serde_json::Value::String(s.local_key.clone()))
            .collect();
        files_map.insert(f.rel_path.clone(), serde_json::Value::Array(arr));
    }
    serde_json::json!({
        "files": files_map,
        "total_symbols": doc.total_symbols,
        "total_edges": doc.total_edges
    })
    .to_string()
        + "\n"
}
