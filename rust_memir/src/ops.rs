use crate::extract::{
    build_ignore_walker, ext_of, is_blocked_path_segment, is_sensitive_name, lang_for_ext,
    parse_file_with_parser, truncate_str,
};
use crate::graph::get_or_extract;
use crate::types::{DiscoveredFile, EngineCache, MAX_FILE_BYTES};
use memchr::memmem;
use rayon::prelude::*;
use regex::bytes::RegexBuilder;
use std::collections::BTreeMap;
use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use tree_sitter::Parser;

/// Simple glob wildcard matching (`*` and `?`, case-insensitive on Windows).
fn glob_match(pat: &str, text: &str) -> bool {
    let p: Vec<char> = pat.to_ascii_lowercase().chars().collect();
    let t: Vec<char> = text.to_ascii_lowercase().chars().collect();
    let (mut pi, mut ti) = (0, 0);
    let (mut star_p, mut star_t) = (None, 0);
    while ti < t.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == t[ti]) {
            pi += 1;
            ti += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star_p = Some(pi);
            pi += 1;
            star_t = ti;
        } else if let Some(sp) = star_p {
            pi = sp + 1;
            star_t += 1;
            ti = star_t;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

/// Detect common file-glob syntax (or invalid regex) in `files:<pat>` queries (matching Python cm_helpers.py).
fn is_file_glob_pattern(pat: &str) -> bool {
    let s = pat.trim();
    if s.is_empty() {
        return false;
    }
    if s.starts_with('*') || s.starts_with('?') || s.contains("**/") || s.contains("*.") {
        return true;
    }
    RegexBuilder::new(s).unicode(false).multi_line(true).build().is_err()
}

fn is_binary_ext(ext: &str) -> bool {
    matches!(
        ext,
        ".png" | ".jpg" | ".jpeg" | ".gif" | ".webp" | ".ico" | ".bmp" | ".tiff" | ".svg"
            | ".mp4" | ".webm" | ".mov" | ".avi" | ".mp3" | ".wav" | ".ogg" | ".flac"
            | ".ttf" | ".woff" | ".woff2" | ".otf" | ".eot"
            | ".zip" | ".tar" | ".gz" | ".bz2" | ".xz" | ".7z" | ".rar" | ".whl" | ".jar"
            | ".pdf" | ".doc" | ".docx" | ".xls" | ".xlsx" | ".ppt" | ".pptx"
            | ".sqlite" | ".sqlite3" | ".db" | ".pyc" | ".pyo" | ".class"
            | ".exe" | ".dll" | ".so" | ".dylib" | ".lib" | ".a" | ".o" | ".obj"
            | ".bin" | ".wasm" | ".pak" | ".bcmap"
            | ".rbxl" | ".rbxm" | ".blend" | ".fbx" | ".glb" | ".gltf"
            | ".parquet" | ".feather" | ".npy" | ".npz" | ".pt" | ".pth" | ".onnx"
    )
}

fn is_noisy_search_file(name: &str) -> bool {
    let low = name.to_ascii_lowercase();
    low.ends_with(".min.js")
        || low.ends_with(".min.css")
        || low.ends_with(".map")
        || matches!(
            low.as_str(),
            "package-lock.json"
                | "yarn.lock"
                | "pnpm-lock.yaml"
                | "bun.lockb"
                | "bun.lock"
                | "cargo.lock"
                | "poetry.lock"
                | "uv.lock"
                | "composer.lock"
                | "gemfile.lock"
                | "go.sum"
        )
}

fn looks_binary_bytes(bytes: &[u8]) -> bool {
    let probe = &bytes[..bytes.len().min(4096)];
    memchr::memchr(0, probe).is_some()
}

struct SearchTargets {
    explicit_files: Vec<(PathBuf, String)>,
    walk_dirs: Vec<PathBuf>,
    filter_walk: bool,
}

/// Resolve `path_filters` into explicit concrete files, concrete subdirectories, or filtered full-root walk.
fn resolve_search_targets(root: &Path, path_filters: &[String]) -> SearchTargets {
    if path_filters.is_empty() {
        return SearchTargets {
            explicit_files: Vec::new(),
            walk_dirs: vec![root.to_path_buf()],
            filter_walk: false,
        };
    }
    let mut explicit_files = Vec::new();
    let mut walk_dirs = Vec::new();
    let mut needs_root_filter = false;

    for pf in path_filters {
        let trimmed = pf.trim();
        let clean = trimmed.replace('\\', "/").trim_matches('/').to_string();
        if clean.is_empty() || clean == "." {
            walk_dirs.push(root.to_path_buf());
            continue;
        }
        if clean.contains('*') || clean.contains('?') {
            needs_root_filter = true;
            continue;
        }
        if let Ok(resolved) = safe_resolve_under_root(root, trimmed) {
            if resolved.is_file() {
                let rel = root
                    .canonicalize()
                    .ok()
                    .and_then(|rc| resolved.strip_prefix(&rc).ok().map(|p| p.to_path_buf()))
                    .unwrap_or_else(|| PathBuf::from(&clean))
                    .to_string_lossy()
                    .replace('\\', "/");
                explicit_files.push((resolved, rel));
                continue;
            }
            if resolved.is_dir() {
                walk_dirs.push(resolved);
                continue;
            }
        }
        // Fallback: might be a missing path or partial segment filter
        let cand = root.join(&clean);
        if !cand.exists() {
            needs_root_filter = true;
        }
    }

    if needs_root_filter {
        SearchTargets {
            explicit_files,
            walk_dirs: vec![root.to_path_buf()],
            filter_walk: true,
        }
    } else {
        SearchTargets {
            explicit_files,
            walk_dirs,
            filter_walk: false,
        }
    }
}

fn matches_path_filter_list(rel: &str, name: &str, path_filters: &[String]) -> bool {
    if path_filters.is_empty() {
        return true;
    }
    let rel_low = rel.to_ascii_lowercase();
    let name_low = name.to_ascii_lowercase();
    path_filters.iter().any(|pf| {
        let pfl = pf.replace('\\', "/").trim_matches('/').to_ascii_lowercase();
        if pfl.is_empty() || pfl == "." {
            return true;
        }
        if pfl.contains('*') || pfl.contains('?') {
            glob_match(&pfl, &rel_low) || glob_match(&pfl, &name_low)
        } else {
            rel_low == pfl || rel_low.starts_with(&format!("{}/", pfl))
        }
    })
}

fn file_search_tier(rel: &str, name: &str, ext: &str) -> u8 {
    let rel_low = rel.to_ascii_lowercase();
    let name_low = name.to_ascii_lowercase();
    let has_data_seg = rel_low.split('/').any(|seg| {
        matches!(
            seg,
            "testcases"
                | "testcase"
                | "testdata"
                | "fixtures"
                | "datasets"
                | "dataset"
                | "samples"
                | "corpus"
                | "benchmarks"
                | "benchmark_data"
        )
    });
    if has_data_seg
        || matches!(
            ext,
            ".inp" | ".in" | ".out" | ".ans" | ".csv" | ".tsv" | ".sql" | ".log"
        )
    {
        return 3;
    }
    if matches!(
        ext,
        ".md" | ".json" | ".yaml" | ".yml" | ".toml" | ".ini" | ".cfg" | ".xml" | ".txt"
    ) {
        return 2;
    }
    if rel_low
        .split('/')
        .any(|seg| matches!(seg, "test" | "tests" | "__tests__" | "spec" | "specs"))
        || name_low.contains(".test.")
        || name_low.contains(".spec.")
        || name_low.starts_with("test_")
    {
        return 1;
    }
    0
}

#[derive(Clone)]
struct TieredCandidate {
    path: PathBuf,
    rel: String,
    tier: u8,
    is_explicit: bool,
    size: u64,
}

fn collect_tiered_candidates(root: &Path, path_filters: &[String]) -> Vec<TieredCandidate> {
    let mut out = Vec::with_capacity(256);
    let mut seen = rustc_hash::FxHashSet::default();
    let targets = resolve_search_targets(root, path_filters);
    let root_canon = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());

    for (fpath, rel) in targets.explicit_files {
        let name = fpath
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        if is_sensitive_name(&name) || is_binary_ext(&ext_of(&name)) {
            continue;
        }
        let size = fs::metadata(&fpath).map(|m| m.len()).unwrap_or(0);
        if seen.insert(rel.clone()) {
            out.push(TieredCandidate {
                path: fpath,
                rel,
                tier: 0,
                is_explicit: true,
                size,
            });
        }
    }

    for wroot in targets.walk_dirs {
        for entry in build_ignore_walker(&wroot) {
            let Ok(ent) = entry else { continue };
            if !ent.file_type().map(|ft| ft.is_file()).unwrap_or(false) {
                continue;
            }
            let name = ent.file_name().to_string_lossy();
            if is_sensitive_name(&name) || is_noisy_search_file(&name) {
                continue;
            }
            let ext = ext_of(&name);
            if is_binary_ext(&ext) {
                continue;
            }
            let size = ent.metadata().map(|m| m.len()).unwrap_or(0);
            let rel = ent
                .path()
                .strip_prefix(&root_canon)
                .or_else(|_| ent.path().strip_prefix(root))
                .unwrap_or(ent.path())
                .to_string_lossy()
                .replace('\\', "/");
            if targets.filter_walk && !matches_path_filter_list(&rel, &name, path_filters) {
                continue;
            }
            let tier = file_search_tier(&rel, &name, &ext);
            if seen.insert(rel.clone()) {
                out.push(TieredCandidate {
                    path: ent.into_path(),
                    rel,
                    tier,
                    is_explicit: false,
                    size,
                });
            }
        }
    }
    out.sort_by(|a, b| (a.tier, &a.rel).cmp(&(b.tier, &b.rel)));
    out
}

enum Matcher {
    Literal(Vec<u8>),
    Regex(regex::bytes::Regex),
}

impl Matcher {
    fn is_match(&self, bytes: &[u8]) -> bool {
        match self {
            Matcher::Literal(pat) => memmem::find(bytes, pat).is_some(),
            Matcher::Regex(re) => re.is_match(bytes),
        }
    }

    fn count_matches(&self, bytes: &[u8]) -> usize {
        match self {
            Matcher::Literal(pat) => memmem::find_iter(bytes, pat).count(),
            Matcher::Regex(re) => re.find_iter(bytes).count(),
        }
    }
}

enum ParsedPattern {
    Git(String),
    Glob(String),
    Fuzzy(String),
    Empty,
    Error(String),
    Content {
        mode: &'static str,
        matcher: Matcher,
    },
}

fn parse_search_pattern(pat: &str) -> ParsedPattern {
    let trimmed = pat.trim();
    if trimmed.is_empty() {
        return ParsedPattern::Empty;
    }
    let low = trimmed.to_ascii_lowercase();
    if low.starts_with("git:") {
        return ParsedPattern::Git(trimmed[4..].trim().to_string());
    }
    if low.starts_with("glob:") {
        return ParsedPattern::Glob(trimmed[5..].trim().to_string());
    }
    if low.starts_with("fuzzy:") {
        return ParsedPattern::Fuzzy(trimmed[6..].trim().to_string());
    }
    if low.starts_with("files:") && is_file_glob_pattern(trimmed[6..].trim()) {
        return ParsedPattern::Glob(trimmed[6..].trim().to_string());
    }

    let (mode, is_literal, pat_body) = if low.starts_with("files_text:") {
        ("files", true, trimmed[11..].trim())
    } else if low.starts_with("files:") {
        ("files", false, trimmed[6..].trim())
    } else if low.starts_with("count_text:") {
        ("count", true, trimmed[11..].trim())
    } else if low.starts_with("count:") {
        ("count", false, trimmed[6..].trim())
    } else if low.starts_with("text:") {
        ("lines", true, trimmed[5..].trim())
    } else if low.starts_with("regex:") {
        ("lines", false, trimmed[6..].trim())
    } else {
        ("lines", false, trimmed)
    };

    if is_literal {
        if pat_body.is_empty() {
            return ParsedPattern::Empty;
        }
        ParsedPattern::Content {
            mode,
            matcher: Matcher::Literal(pat_body.as_bytes().to_vec()),
        }
    } else {
        match RegexBuilder::new(pat_body)
            .unicode(false)
            .multi_line(true)
            .crlf(true)
            .build()
        {
            Ok(r) => ParsedPattern::Content {
                mode,
                matcher: Matcher::Regex(r),
            },
            Err(e) => ParsedPattern::Error(format!("[error] invalid regex: {}\n", e)),
        }
    }
}

fn read_candidate_bytes(cand: &TieredCandidate) -> Option<Vec<u8>> {
    const EXPLICIT_MAX_BYTES: u64 = 8 * 1024 * 1024;
    if !cand.is_explicit && cand.size > MAX_FILE_BYTES {
        return None;
    }
    if cand.is_explicit && cand.size > EXPLICIT_MAX_BYTES {
        let f = fs::File::open(&cand.path).ok()?;
        let mut buf = Vec::with_capacity(EXPLICIT_MAX_BYTES as usize);
        f.take(EXPLICIT_MAX_BYTES).read_to_end(&mut buf).ok()?;
        if looks_binary_bytes(&buf) {
            return None;
        }
        return Some(buf);
    }
    let bytes = fs::read(&cand.path).ok()?;
    if looks_binary_bytes(&bytes) {
        return None;
    }
    Some(bytes)
}

fn scan_bytes_for_lines(bytes: &[u8], rel: &str, matcher: &Matcher, max_lines: usize) -> (usize, Vec<String>) {
    let mut hits = 0usize;
    let mut lines_out = Vec::new();
    let mut line_no = 0usize;
    for raw_ln in bytes.split(|&b| b == b'\n') {
        line_no += 1;
        let ln_bytes = raw_ln.strip_suffix(b"\r").unwrap_or(raw_ln);
        if matcher.is_match(ln_bytes) {
            hits += 1;
            if lines_out.len() < max_lines {
                let s = String::from_utf8_lossy(ln_bytes);
                lines_out.push(format!("{}:{}: {}\n", rel, line_no, truncate_str(s.trim(), 140)));
            }
        }
    }
    (hits, lines_out)
}

#[allow(dead_code)]
pub fn run_single_search(
    root_str: &str,
    raw_pat: &str,
    path_filters: &[String],
    limit: usize,
) -> (String, usize) {
    let out = batch_search(root_str, &[raw_pat.to_string()], path_filters, limit, 16_000);
    let cnt = if out.starts_with("(no ") || out.starts_with("[error]") || out.starts_with("(empty") {
        0
    } else {
        out.lines().filter(|l| !l.trim().is_empty() && !l.starts_with('#')).count()
    };
    (out, cnt)
}

pub fn batch_search(
    root_str: &str,
    patterns: &[String],
    path_filters: &[String],
    limit: usize,
    max_chars: usize,
) -> String {
    if patterns.is_empty() {
        return "(no patterns)\n".to_string();
    }
    let root = Path::new(root_str);
    let parsed: Vec<ParsedPattern> = patterns.iter().map(|p| parse_search_pattern(p)).collect();
    let per_pat_limit = if patterns.len() == 1 {
        limit
    } else if limit == 0 {
        20
    } else {
        limit.min(20)
    };

    let needs_walk = parsed.iter().any(|p| {
        matches!(
            p,
            ParsedPattern::Glob(_) | ParsedPattern::Fuzzy(_) | ParsedPattern::Content { .. }
        )
    });
    let candidates = if needs_walk {
        collect_tiered_candidates(root, path_filters)
    } else {
        Vec::new()
    };

    let mut results: Vec<String> = vec![String::new(); patterns.len()];
    let mut content_indices: Vec<usize> = Vec::new();

    for (idx, p) in parsed.iter().enumerate() {
        match p {
            ParsedPattern::Empty => results[idx] = "(empty pattern)\n".to_string(),
            ParsedPattern::Error(e) => results[idx] = e.clone(),
            ParsedPattern::Git(sub) => {
                results[idx] = run_git_readonly(root, sub, if patterns.len() == 1 { 7800 } else { 4000 });
            }
            ParsedPattern::Glob(sub) => {
                let pat = sub.trim();
                let max_show = if per_pat_limit == 0 { 80 } else { per_pat_limit.max(60) };
                let hits: Vec<&str> = candidates
                    .iter()
                    .filter(|c| {
                        glob_match(pat, &c.rel)
                            || glob_match(pat, c.rel.rsplit('/').next().unwrap_or(&c.rel))
                    })
                    .map(|c| c.rel.as_str())
                    .collect();
                let shown: Vec<&str> = hits.iter().take(max_show).copied().collect();
                results[idx] = if shown.is_empty() {
                    "(no matching files)\n".to_string()
                } else if hits.len() > max_show {
                    format!("{}\n# ... +{} more files\n", shown.join("\n"), hits.len() - max_show)
                } else {
                    shown.join("\n") + "\n"
                };
            }
            ParsedPattern::Fuzzy(sub) => {
                let q = sub.trim().to_ascii_lowercase();
                let max_show = if per_pat_limit == 0 { 40 } else { per_pat_limit.max(20) };
                let mut scored: Vec<(i32, &str)> = candidates
                    .iter()
                    .filter_map(|c| {
                        let low = c.rel.to_ascii_lowercase();
                        let name = low.rsplit('/').next().unwrap_or(&low);
                        if name == q {
                            Some((100, c.rel.as_str()))
                        } else if name.contains(&q) {
                            Some((70, c.rel.as_str()))
                        } else if low.contains(&q) {
                            Some((40, c.rel.as_str()))
                        } else {
                            let mut qi = q.chars().peekable();
                            for ch in low.chars() {
                                if qi.peek() == Some(&ch) {
                                    qi.next();
                                }
                            }
                            if qi.peek().is_none() {
                                Some((20, c.rel.as_str()))
                            } else {
                                None
                            }
                        }
                    })
                    .collect();
                scored.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.len().cmp(&b.1.len())).then_with(|| a.1.cmp(b.1)));
                let body = scored
                    .into_iter()
                    .take(max_show)
                    .map(|(_, rel)| rel)
                    .collect::<Vec<_>>()
                    .join("\n");
                results[idx] = if body.is_empty() {
                    "(no fuzzy matches)\n".to_string()
                } else {
                    body + "\n"
                };
            }
            ParsedPattern::Content { .. } => content_indices.push(idx),
        }
    }

    if !content_indices.is_empty() {
        let k = content_indices.len();
        let mut acc_hits: Vec<usize> = vec![0; k];
        let mut acc_lines: Vec<Vec<String>> = vec![Vec::new(); k];
        let mut acc_files: Vec<Vec<(String, usize)>> = vec![Vec::new(); k];

        let skipped_oversize: Vec<String> = candidates
            .iter()
            .filter(|c| !c.is_explicit && c.size > MAX_FILE_BYTES)
            .map(|c| c.rel.clone())
            .collect();

        let wave1: Vec<&TieredCandidate> = candidates
            .iter()
            .filter(|c| c.is_explicit || c.tier <= 2)
            .collect();
        let wave2: Vec<&TieredCandidate> = candidates
            .iter()
            .filter(|c| !c.is_explicit && c.tier == 3)
            .collect();

        let scan_wave = |wave: &[&TieredCandidate], active_local: &[usize]| -> Vec<(usize, usize, Vec<String>, Option<(String, usize)>)> {
            let scan_one = |cand: &&TieredCandidate| -> Vec<(usize, usize, Vec<String>, Option<(String, usize)>)> {
                let Some(bytes) = read_candidate_bytes(cand) else {
                    return Vec::new();
                };
                let mut local_hits = Vec::new();
                for &loc_i in active_local {
                    let pat_idx = content_indices[loc_i];
                    if let ParsedPattern::Content { mode, matcher } = &parsed[pat_idx] {
                        if !matcher.is_match(&bytes) {
                            continue;
                        }
                        if *mode == "lines" {
                            let max_ln = if per_pat_limit > 0 { per_pat_limit } else { 40 };
                            let (cnt, lns) = scan_bytes_for_lines(&bytes, &cand.rel, matcher, max_ln);
                            if cnt > 0 {
                                local_hits.push((loc_i, cnt, lns, None));
                            }
                        } else if *mode == "count" {
                            let c = matcher.count_matches(&bytes);
                            if c > 0 {
                                local_hits.push((loc_i, c, Vec::new(), Some((cand.rel.clone(), c))));
                            }
                        } else {
                            local_hits.push((loc_i, 1, Vec::new(), Some((cand.rel.clone(), 1))));
                        }
                    }
                }
                local_hits
            };
            if wave.len() <= 64 {
                wave.iter().flat_map(scan_one).collect()
            } else {
                wave.par_iter().flat_map(scan_one).collect()
            }
        };

        let all_local: Vec<usize> = (0..k).collect();
        for (loc_i, cnt, lns, fhit) in scan_wave(&wave1, &all_local) {
            acc_hits[loc_i] += cnt;
            if !lns.is_empty() {
                acc_lines[loc_i].extend(lns);
            }
            if let Some(fh) = fhit {
                acc_files[loc_i].push(fh);
            }
        }

        if !wave2.is_empty() {
            let explicit_filter = !path_filters.is_empty();
            let need_wave2: Vec<usize> = (0..k)
                .filter(|&loc_i| {
                    if explicit_filter {
                        return true;
                    }
                    let pat_idx = content_indices[loc_i];
                    match &parsed[pat_idx] {
                        ParsedPattern::Content { mode, .. } => {
                            if *mode == "lines" {
                                per_pat_limit == 0 || acc_hits[loc_i] < per_pat_limit
                            } else {
                                acc_files[loc_i].len() < 60
                            }
                        }
                        _ => false,
                    }
                })
                .collect();
            if !need_wave2.is_empty() {
                for (loc_i, cnt, lns, fhit) in scan_wave(&wave2, &need_wave2) {
                    acc_hits[loc_i] += cnt;
                    if !lns.is_empty() {
                        acc_lines[loc_i].extend(lns);
                    }
                    if let Some(fh) = fhit {
                        acc_files[loc_i].push(fh);
                    }
                }
            }
        }

        let oversize_note = |base: &str| -> String {
            if skipped_oversize.is_empty() {
                format!("{}\n", base)
            } else {
                let sample: Vec<&str> = skipped_oversize.iter().take(2).map(|s| s.as_str()).collect();
                format!(
                    "{} (skipped {} file(s) >512KB [e.g. {}] — pass paths=[\"{}\"] to scan up to 8MB)\n",
                    base,
                    skipped_oversize.len(),
                    sample.join(", "),
                    sample[0]
                )
            }
        };

        for (loc_i, &pat_idx) in content_indices.iter().enumerate() {
            let ParsedPattern::Content { mode, .. } = &parsed[pat_idx] else {
                continue;
            };
            if *mode == "files" || *mode == "count" {
                let matched = &acc_files[loc_i];
                if matched.is_empty() {
                    results[pat_idx] = oversize_note("(no matches)");
                } else {
                    let mut s = String::new();
                    for (rel, c) in matched.iter().take(60) {
                        if *mode == "count" {
                            s.push_str(&format!("{}: {}\n", rel, c));
                        } else {
                            s.push_str(&format!("{}\n", rel));
                        }
                    }
                    results[pat_idx] = s;
                }
            } else {
                let total = acc_hits[loc_i];
                if total == 0 {
                    results[pat_idx] = oversize_note("(no matches)");
                } else {
                    let show_lim = if per_pat_limit > 0 { per_pat_limit } else { 40 };
                    let mut s = String::with_capacity(2048);
                    let mut shown = 0usize;
                    for ln in &acc_lines[loc_i] {
                        if shown >= show_lim || s.len() + ln.len() > 7800 {
                            break;
                        }
                        s.push_str(ln);
                        shown += 1;
                    }
                    if total > shown {
                        if per_pat_limit > 0 {
                            s.push_str(&format!("# [truncated at limit={}]\n", per_pat_limit));
                        } else {
                            s.push_str(&format!("# ... +{} more matches\n", total - shown));
                        }
                    }
                    // Compact next-step slices hint to cut Lazy-mode schema friction on large files
                    let mut hint_ranges: Vec<String> = Vec::new();
                    let mut seen_hint_files: std::collections::HashSet<String> = std::collections::HashSet::new();
                    for ln in &acc_lines[loc_i] {
                        let Some((rp, rest)) = ln.split_once(':') else { continue };
                        let Some((ln_str, _)) = rest.split_once(':') else { continue };
                        let Ok(line_no) = ln_str.trim().parse::<usize>() else { continue };
                        if seen_hint_files.insert(rp.to_string()) {
                            let lo = line_no.saturating_sub(15).max(1);
                            let hi = line_no + 35;
                            hint_ranges.push(format!("\"{}:{}-{}\"", rp, lo, hi));
                            if hint_ranges.len() >= 2 {
                                break;
                            }
                        }
                    }
                    if !hint_ranges.is_empty() && s.len() + 120 < max_chars {
                        s.push_str(&format!(
                            "# next: cm_read(op=\"slices\", ranges=[{}])\n",
                            hint_ranges.join(", ")
                        ));
                    }
                    results[pat_idx] = s;
                }
            }
        }
    }

    if patterns.len() == 1 {
        return truncate_str(&results[0], max_chars);
    }
    let mut out = String::with_capacity(4096);
    for (idx, pat) in patterns.iter().enumerate() {
        out.push_str(&format!("=== [{}] {} ===\n", idx + 1, pat));
        out.push_str(&results[idx]);
        if out.len() >= max_chars {
            break;
        }
    }
    truncate_str(&out, max_chars)
}

/// Path-jail check: ensures a requested relative/absolute file stays inside `root` and is not sensitive or under `.git`/`.ssh`.
pub fn safe_resolve_under_root(root: &Path, rel: &str) -> Result<PathBuf, String> {
    let rel_path = Path::new(rel);
    if is_blocked_path_segment(rel_path) {
        return Err(format!("[blocked] sensitive directory '{}'", rel));
    }
    let name = rel_path
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default();
    if is_sensitive_name(&name) {
        return Err(format!("[blocked] sensitive file '{}'", rel));
    }
    let root_canon = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let cand = if rel_path.is_absolute() {
        PathBuf::from(rel)
    } else {
        root.join(rel)
    };
    let Ok(cand_canon) = fs::canonicalize(&cand) else {
        if rel.split(['/', '\\']).any(|seg| seg == "..") {
            return Err(format!("[blocked] path escapes workspace root: '{}'", rel));
        }
        return Err(format!("[missing file] '{}'", rel));
    };
    if !cand_canon.starts_with(&root_canon) {
        return Err(format!("[blocked] path escapes workspace root: '{}'", rel));
    }
    if let Ok(rel_canon) = cand_canon.strip_prefix(&root_canon) {
        if is_blocked_path_segment(rel_canon) {
            return Err(format!("[blocked] sensitive directory '{}'", rel));
        }
    }
    let canon_name = cand_canon
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default();
    if is_sensitive_name(&canon_name) {
        return Err(format!("[blocked] sensitive file '{}'", rel));
    }
    Ok(cand_canon)
}

pub fn outline_files(root_str: &str, rel_paths: &[String], max_chars: usize) -> String {
    let root = Path::new(root_str);
    let mut parser = Parser::new();
    let mut out = String::with_capacity(4096);
    for rp in rel_paths.iter().take(40) {
        let full = match safe_resolve_under_root(root, rp) {
            Ok(p) => p,
            Err(msg) => {
                out.push_str(&format!("{} (0 lines):\n  {}\n", rp, msg));
                continue;
            }
        };
        let Ok(meta) = fs::metadata(&full) else {
            out.push_str(&format!("{} (0 lines):\n  [missing file]\n", rp));
            continue;
        };
        let ext = ext_of(rp);
        let lang = lang_for_ext(&ext);
        let d = DiscoveredFile {
            full_path: full,
            rel_path: rp.clone(),
            lang: if lang.is_empty() { "c" } else { lang },
            len: meta.len(),
            mtime_ns: 0,
        };
        let Some(irf) = parse_file_with_parser(&d, &mut parser) else {
            out.push_str(&format!("{} (0 lines):\n  [binary/unreadable]\n", rp));
            continue;
        };
        out.push_str(&format!("{} ({} lines):\n", rp, irf.line_count));
        if irf.symbols.is_empty() {
            out.push_str("  (no top-level symbols detected)\n");
        } else {
            for s in &irf.symbols {
                let line = format!("  L{}-{} {} {}({})\n", s.start_line, s.end_line, s.kind, s.local_key, s.args);
                if out.len() + line.len() + 64 > max_chars {
                    out.push_str("  ... [outline capped]\n");
                    return out;
                }
                out.push_str(&line);
            }
        }
    }
    out
}

/// Resolved slice block with canonical file/range metadata for per-slice SHA-1 dedup.
pub struct SliceBlock {
    pub canonical_path: String,
    pub display_path: String,
    pub start_line: usize,
    pub end_line: usize,
    pub file_len: u64,
    pub mtime_ns: u128,
    pub text: String,
    pub dedupable: bool,
}

/// Resolve either `file:start-end` line ranges OR `mod:Class.fn` symbol targets into per-slice blocks.
pub fn resolve_slice_blocks(
    cache: &mut EngineCache,
    root_str: &str,
    specs: &[String],
) -> Vec<SliceBlock> {
    let root = Path::new(root_str);
    let mut blocks: Vec<SliceBlock> = Vec::new();
    let mut need_doc = false;

    for sp in specs {
        if parse_line_range_spec(sp).is_none() {
            need_doc = true;
            break;
        }
    }
    let doc_opt = if need_doc {
        Some(get_or_extract(cache, root_str))
    } else {
        None
    };

    for sp in specs.iter().take(25) {
        if let Some((rp, s_ln, e_ln)) = parse_line_range_spec(sp) {
            blocks.push(read_line_slice_block(root, &rp, s_ln, e_ln));
            continue;
        }
        // Symbol-addressed slice (`mod:Class.fn` or `file.py:fn`)
        if let Some(doc) = &doc_opt {
            let mut found = None;
            if let Some(&hit) = doc.by_id.get(sp.as_str()) {
                found = Some(hit);
            } else if let Some((left, right)) = sp.rsplit_once(':') {
                let left_low = left.replace('\\', "/").to_ascii_lowercase();
                for (fi, f) in doc.files.iter().enumerate() {
                    let rp_low = f.rel_path.to_ascii_lowercase();
                    if f.mod_key.eq_ignore_ascii_case(left)
                        || rp_low == left_low
                        || rp_low.ends_with(&format!("/{}", left_low))
                    {
                        for (si, s) in f.symbols.iter().enumerate() {
                            if s.local_key == right || s.name == right {
                                found = Some((fi, si));
                                break;
                            }
                        }
                    }
                    if found.is_some() {
                        break;
                    }
                }
            }
            if let Some((fi, si)) = found {
                let f = &doc.files[fi];
                let s = &f.symbols[si];
                blocks.push(read_line_slice_block(root, &f.rel_path, s.start_line, s.end_line));
            } else {
                blocks.push(SliceBlock {
                    canonical_path: String::new(),
                    display_path: sp.clone(),
                    start_line: 0,
                    end_line: 0,
                    file_len: 0,
                    mtime_ns: 0,
                    text: format!("=== {} ===\n[symbol not found]\n", sp),
                    dedupable: false,
                });
            }
        }
    }
    blocks
}

/// Metadata attached to a rendered slice so `layout_slice_blocks` can mint a receipt ONLY if emitted verbatim.
pub struct SliceReceiptMeta {
    pub canonical_path: String,
    pub start_line: usize,
    pub end_line: usize,
    pub file_len: u64,
    pub mtime_ns: u128,
    pub sha1: String,
    pub last_was_stub: bool,
}

/// Input item for `layout_slice_blocks`.
pub struct RenderedSliceItem {
    pub text: String,
    pub receipt_meta: Option<SliceReceiptMeta>,
}

/// Post-condition receipt unconstructible outside `ops::layout_slice_blocks`.
/// Guarantees the corresponding slice text was emitted verbatim with zero truncation or dropping.
pub struct IntactSliceReceipt {
    meta: SliceReceiptMeta,
}

impl IntactSliceReceipt {
    pub fn into_meta(self) -> SliceReceiptMeta {
        self.meta
    }
}

pub struct SliceLayoutResult {
    pub text: String,
    pub intact_receipts: Vec<IntactSliceReceipt>,
}

/// Apply fair waterfill `max_chars` budget across pre-rendered slice items,
/// minting an `IntactSliceReceipt` ONLY for blocks emitted completely without truncation or dropping.
pub fn layout_slice_blocks(items: Vec<RenderedSliceItem>, max_chars: usize) -> SliceLayoutResult {
    if items.is_empty() {
        return SliceLayoutResult {
            text: "(no slices requested)\n".to_string(),
            intact_receipts: Vec::new(),
        };
    }
    let per_block = (max_chars / items.len()).max(400);
    let mut out = String::with_capacity(max_chars.min(16_384));
    let mut receipts = Vec::with_capacity(items.len());
    for item in items {
        if out.len() >= max_chars {
            break;
        }
        let rem = max_chars.saturating_sub(out.len());
        let cap = per_block.min(rem);
        if item.text.len() <= cap {
            out.push_str(&item.text);
            if let Some(meta) = item.receipt_meta {
                receipts.push(IntactSliceReceipt { meta });
            }
        } else {
            out.push_str(&truncate_str(&item.text, cap.saturating_sub(32)));
            out.push_str("\n... [slice truncated]\n");
        }
    }
    SliceLayoutResult {
        text: out,
        intact_receipts: receipts,
    }
}

/// Apply fair waterfill `max_chars` budget across pre-rendered slice blocks.
pub fn format_slice_blocks(blocks: Vec<String>, max_chars: usize) -> String {
    let items = blocks
        .into_iter()
        .map(|text| RenderedSliceItem {
            text,
            receipt_meta: None,
        })
        .collect();
    layout_slice_blocks(items, max_chars).text
}

/// Slice either `file:start-end` line ranges OR `mod:Class.fn` symbol targets with waterfill `max_chars` cap!
pub fn slice_targets(
    cache: &mut EngineCache,
    root_str: &str,
    specs: &[String],
    max_chars: usize,
) -> String {
    let blocks = resolve_slice_blocks(cache, root_str, specs)
        .into_iter()
        .map(|b| b.text)
        .collect();
    format_slice_blocks(blocks, max_chars)
}

fn parse_line_range_spec(spec: &str) -> Option<(String, usize, usize)> {
    let (rp, rng) = spec.rsplit_once(':')?;
    if let Some((a, b)) = rng.split_once('-') {
        let s = a.trim().parse::<usize>().ok()?;
        let e = b.trim().parse::<usize>().ok()?;
        Some((rp.to_string(), s, e))
    } else {
        let s = rng.trim().parse::<usize>().ok()?;
        Some((rp.to_string(), s, s + 40))
    }
}

fn read_line_slice_block(root: &Path, rp: &str, s_ln: usize, e_ln: usize) -> SliceBlock {
    let err_blk = |msg: String| SliceBlock {
        canonical_path: String::new(),
        display_path: rp.to_string(),
        start_line: 0,
        end_line: 0,
        file_len: 0,
        mtime_ns: 0,
        text: msg,
        dedupable: false,
    };
    let full = match safe_resolve_under_root(root, rp) {
        Ok(p) => p,
        Err(msg) => return err_blk(format!("=== {} ===\n{}\n", rp, msg)),
    };
    let (file_len, mtime_ns) = match fs::metadata(&full) {
        Ok(m) => {
            let mt = m
                .modified()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            (m.len(), mt)
        }
        Err(_) => (0, 0),
    };
    let Ok(text) = fs::read_to_string(&full) else {
        return err_blk(format!("=== {} ===\n[missing file]\n", rp));
    };
    let lines: Vec<&str> = text.lines().collect();
    if lines.is_empty() {
        return err_blk(format!("=== {} (0L) ===\n", rp));
    }
    let lo = s_ln.max(1).min(lines.len());
    let hi = e_ln.max(lo).min(lines.len()).min(lo + 350);
    let mut out = format!("=== {} (L{}-L{} / {}L) ===\n", rp, lo, hi, lines.len());
    for ln in lo..=hi {
        out.push_str(&format!("{}: {}\n", ln, lines[ln - 1]));
    }
    let root_canon = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let disp = full
        .strip_prefix(&root_canon)
        .ok()
        .map(|p| p.to_string_lossy().replace('\\', "/"))
        .unwrap_or_else(|| rp.replace('\\', "/"));
    let canon = if cfg!(windows) {
        disp.to_ascii_lowercase()
    } else {
        disp.clone()
    };
    SliceBlock {
        canonical_path: canon,
        display_path: disp,
        start_line: lo,
        end_line: hi,
        file_len,
        mtime_ns,
        text: out,
        dedupable: true,
    }
}

/// Hardened read-only `git diff` (zero repo mutations, `--no-optional-locks`, `--no-ext-diff`).
struct NumstatEntry {
    added: Option<usize>,
    deleted: Option<usize>,
    path: String,
    sensitive: bool,
    bulky: bool,
}

fn parse_numstat_z(raw: &[u8], explicit_paths: bool) -> Vec<NumstatEntry> {
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < raw.len() {
        let Some(nul) = raw[i..].iter().position(|&b| b == 0) else {
            break;
        };
        let chunk = &raw[i..i + nul];
        i += nul + 1;
        if chunk.is_empty() {
            continue;
        }
        let s = String::from_utf8_lossy(chunk);
        let mut parts = s.splitn(3, '\t');
        let a_s = parts.next().unwrap_or("");
        let d_s = parts.next().unwrap_or("");
        let p_s = parts.next().unwrap_or("");
        let path = if p_s.is_empty() {
            let mut new_p = String::new();
            if let Some(n1) = raw[i..].iter().position(|&b| b == 0) {
                i += n1 + 1;
                if let Some(n2) = raw[i..].iter().position(|&b| b == 0) {
                    new_p = String::from_utf8_lossy(&raw[i..i + n2]).to_string();
                    i += n2 + 1;
                }
            }
            new_p
        } else {
            p_s.to_string()
        };
        if path.is_empty() {
            continue;
        }
        let added = a_s.parse::<usize>().ok();
        let deleted = d_s.parse::<usize>().ok();
        let fname = Path::new(&path)
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_default();
        let sensitive = is_sensitive_name(&fname) || is_blocked_path_segment(Path::new(&path));
        let ext = ext_of(&fname);
        let tier = file_search_tier(&path, &fname, &ext);
        let churn = added.unwrap_or(0) + deleted.unwrap_or(0);
        let bulky = !explicit_paths
            && (is_noisy_search_file(&fname)
                || tier == 3
                || path.starts_with("_audit_snapshot/")
                || churn > 3000
                || added.is_none());
        out.push(NumstatEntry {
            added,
            deleted,
            path,
            sensitive,
            bulky,
        });
    }
    out
}

pub fn git_diff_summary(
    root_str: &str,
    rev: &str,
    paths: &[String],
    staged: bool,
    stat_only: bool,
    max_chars: usize,
) -> String {
    let clean_paths: Vec<String> = paths
        .iter()
        .filter_map(|p| {
            let s = p.trim().replace('\\', "/");
            let s = s.strip_prefix("./").unwrap_or(&s).to_string();
            if s.is_empty() || s.starts_with(':') {
                None
            } else {
                Some(s)
            }
        })
        .collect();

    let run_numstat = |use_rev: Option<&str>| -> std::io::Result<std::process::Output> {
        let mut cmd = Command::new("git");
        cmd.current_dir(root_str).args([
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotePath=false",
            "-c",
            "gpg.program=false",
            "-c",
            "core.pager=cat",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--numstat",
            "-z",
        ]);
        if staged {
            cmd.arg("--cached");
        } else if let Some(r) = use_rev {
            if !r.is_empty() && r != "WORKTREE" {
                cmd.arg(r);
            }
        }
        if !clean_paths.is_empty() {
            cmd.arg("--");
            for p in &clean_paths {
                cmd.arg(p);
            }
        }
        cmd.output()
    };

    let mut effective_rev: Option<&str> = Some(rev);
    let mut res = run_numstat(effective_rev);
    if let Ok(ref o) = res {
        if !o.status.success() && !staged && rev == "HEAD" && o.stdout.is_empty() {
            effective_rev = None;
            res = run_numstat(None);
        }
    }

    let entries = match res {
        Ok(o) => {
            if !o.status.success() && o.stdout.is_empty() {
                let err_txt = String::from_utf8_lossy(&o.stderr);
                let msg = err_txt.trim();
                return format!(
                    "[git diff error (exit {:?}): {}]\n",
                    o.status.code(),
                    truncate_str(if msg.is_empty() { "unknown git failure" } else { msg }, 400)
                );
            }
            parse_numstat_z(&o.stdout, !clean_paths.is_empty())
        }
        Err(e) => return format!("[git diff error: {}]\n", e),
    };

    if entries.is_empty() {
        return "(no diff)\n".to_string();
    }

    let total_add: usize = entries.iter().filter_map(|e| e.added).sum();
    let total_del: usize = entries.iter().filter_map(|e| e.deleted).sum();
    let mut out = String::with_capacity(max_chars.min(8192));
    out.push_str(&format!(
        "Diff summary: {} file(s) changed (+{}/-{})\n",
        entries.len(),
        total_add,
        total_del
    ));

    if entries.len() <= 25 {
        for e in &entries {
            if e.sensitive {
                out.push_str(&format!("  {} | [sensitive redacted]\n", e.path));
            } else if let (Some(a), Some(d)) = (e.added, e.deleted) {
                let tag = if e.bulky { " [bulky]" } else { "" };
                out.push_str(&format!("  {} | +{} -{}{}\n", e.path, a, d, tag));
            } else {
                out.push_str(&format!("  {} | [binary]\n", e.path));
            }
        }
    } else {
        let mut by_dir: BTreeMap<String, (usize, usize, usize)> = BTreeMap::new();
        for e in &entries {
            let dir = match e.path.split_once('/') {
                Some((d, _)) => format!("{}/", d),
                None => "(root)".to_string(),
            };
            let acc = by_dir.entry(dir).or_insert((0, 0, 0));
            acc.0 += 1;
            acc.1 += e.added.unwrap_or(0);
            acc.2 += e.deleted.unwrap_or(0);
        }
        out.push_str("By directory:\n");
        for (dir, (cnt, a, d)) in &by_dir {
            out.push_str(&format!("  {}: {} file(s) (+{}/-{})\n", dir, cnt, a, d));
        }
        out.push_str("Top files:\n");
        let mut ranked: Vec<&NumstatEntry> = entries.iter().collect();
        ranked.sort_by(|a, b| {
            let ca = a.added.unwrap_or(0) + a.deleted.unwrap_or(0);
            let cb = b.added.unwrap_or(0) + b.deleted.unwrap_or(0);
            (a.bulky, std::cmp::Reverse(cb)).cmp(&(b.bulky, std::cmp::Reverse(ca)))
        });
        for e in ranked.into_iter().take(18) {
            if e.sensitive {
                out.push_str(&format!("  {} | [sensitive redacted]\n", e.path));
            } else if let (Some(a), Some(d)) = (e.added, e.deleted) {
                let tag = if e.bulky { " [bulky]" } else { "" };
                out.push_str(&format!("  {} | +{} -{}{}\n", e.path, a, d, tag));
            } else {
                out.push_str(&format!("  {} | [binary]\n", e.path));
            }
        }
    }

    if stat_only {
        return truncate_str(&out, max_chars);
    }

    let mut selected: Vec<&str> = entries
        .iter()
        .filter(|e| !e.sensitive && !e.bulky)
        .take(16)
        .map(|e| e.path.as_str())
        .collect();
    if selected.is_empty() {
        selected = entries
            .iter()
            .filter(|e| !e.sensitive)
            .take(8)
            .map(|e| e.path.as_str())
            .collect();
    }
    if selected.is_empty() {
        out.push_str("[all modified files are sensitive and redacted]\n");
        return truncate_str(&out, max_chars);
    }

    let mut cmd = Command::new("git");
    cmd.current_dir(root_str)
        .args([
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotePath=false",
            "-c",
            "gpg.program=false",
            "-c",
            "core.pager=cat",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "-U2",
        ])
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    if staged {
        cmd.arg("--cached");
    } else if let Some(r) = effective_rev {
        if !r.is_empty() && r != "WORKTREE" {
            cmd.arg(r);
        }
    }
    cmd.arg("--");
    for p in &selected {
        cmd.arg(p);
    }

    let pipe_cap = (max_chars.saturating_mul(4)).max(32_768) as u64;
    if let Ok(mut child) = cmd.spawn() {
        let mut buf = Vec::with_capacity(pipe_cap.min(65_536) as usize);
        if let Some(stdout) = child.stdout.take() {
            let _ = stdout.take(pipe_cap).read_to_end(&mut buf);
        }
        let _ = child.kill();
        let _ = child.wait();
        let hunks_txt = String::from_utf8_lossy(&buf);
        if !hunks_txt.trim().is_empty() {
            out.push('\n');
            let mut skipping = false;
            for ln in hunks_txt.lines() {
                if let Some(rest) = ln.strip_prefix("diff --git ") {
                    let b_path = rest.split(" b/").nth(1).unwrap_or(rest).trim();
                    let b_name = Path::new(b_path)
                        .file_name()
                        .map(|s| s.to_string_lossy().to_string())
                        .unwrap_or_default();
                    skipping = is_sensitive_name(&b_name) || is_blocked_path_segment(Path::new(b_path));
                    if skipping {
                        out.push_str(&format!("[redacted sensitive file diff: {}]\n", b_path));
                        continue;
                    }
                }
                if !skipping {
                    out.push_str(ln);
                    out.push('\n');
                    if out.len() >= max_chars + 256 {
                        break;
                    }
                }
            }
        }
    }
    truncate_str(&out, max_chars)
}

/// Quote-aware shell-like tokenizer for read-only `git:` queries (rejects unclosed quotes).
fn split_git_args(subcmd: &str) -> Result<Vec<String>, String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut in_token = false;
    let mut quote: Option<char> = None;
    let mut chars = subcmd.chars().peekable();
    while let Some(ch) = chars.next() {
        match quote {
            Some(q) => {
                if ch == '\\' && q == '"' {
                    if let Some(&next) = chars.peek() {
                        if next == '"' || next == '\\' {
                            cur.push(chars.next().unwrap());
                            continue;
                        }
                    }
                    cur.push(ch);
                } else if ch == q {
                    quote = None;
                } else {
                    cur.push(ch);
                }
            }
            None => {
                if ch == '"' || ch == '\'' {
                    quote = Some(ch);
                    in_token = true;
                } else if ch.is_whitespace() {
                    if in_token {
                        out.push(std::mem::take(&mut cur));
                        in_token = false;
                    }
                } else {
                    cur.push(ch);
                    in_token = true;
                }
            }
        }
    }
    if quote.is_some() {
        return Err("[blocked] unclosed quote in git query".to_string());
    }
    if in_token {
        out.push(cur);
    }
    Ok(out)
}

fn git_arg_touches_sensitive_file(arg: &str) -> bool {
    let check_part = |part: &str| -> bool {
        let trimmed = part.trim();
        let stripped = if let Some((_, after_paren)) = trimmed.rsplit_once(')') {
            after_paren
        } else {
            trimmed
        };
        for cand in [trimmed, stripped] {
            let p = cand.replace('\\', "/");
            for seg in p.split('/') {
                if !seg.is_empty() && (is_sensitive_name(seg) || is_blocked_path_segment(Path::new(seg))) {
                    return true;
                }
            }
        }
        false
    };
    if check_part(arg) {
        return true;
    }
    // Check EVERY colon-delimited segment so Git index stages (`:0:.env`, `:1:id_rsa`) and
    // ref-path specs (`HEAD:config/.env`) can never bypass sensitivity checks via a second `:`.
    for part in arg.split(':') {
        if !part.is_empty() && check_part(part) {
            return true;
        }
    }
    false
}

/// Validated read-only git subcommand arguments (blocks mutating flags, file writes, and secret dumps).
pub struct GitReadOnlyCmd {
    pub args: Vec<String>,
}

impl GitReadOnlyCmd {
    pub fn parse(subcmd: &str) -> Result<Self, String> {
        let parts = split_git_args(subcmd)?;
        if parts.is_empty() {
            return Err("[error] empty git query".to_string());
        }
        let sub = parts[0].as_str();
        let allowed = matches!(sub, "status" | "log" | "diff" | "show" | "branch" | "rev-parse");
        if !allowed {
            return Err(format!("[blocked] read-only git subcommand required, got '{}'", sub));
        }
        let rest = &parts[1..];
        for tok in rest {
            let low = tok.to_ascii_lowercase();
            // Globally block config injection, repo redirection, file-writing outputs, and external diff helpers
            if low == "-c"
                || low.starts_with("-c=")
                || low == "--config-env"
                || low.starts_with("--config-env=")
                || low == "--git-dir"
                || low.starts_with("--git-dir=")
                || low == "--work-tree"
                || low.starts_with("--work-tree=")
                || low == "--exec-path"
                || low.starts_with("--exec-path=")
                || low == "--namespace"
                || low.starts_with("--namespace=")
                || low == "--output"
                || low.starts_with("--output=")
                || low == "-o"
                || (low.starts_with("-o") && !low.starts_with("--"))
                || low == "--ext-diff"
                || low == "--textconv"
                || low == "--no-index"
            {
                return Err(format!("[blocked] unsafe git flag '{}' in read-only mode", tok));
            }
            if tok.starts_with(":(") || tok.starts_with(":/") || tok.starts_with(":!") || tok.starts_with(":^") {
                return Err(format!("[blocked] git pathspec magic '{}' denied in read-only mode", tok));
            }
            if matches!(sub, "show" | "log" | "diff") && !tok.starts_with('-') && git_arg_touches_sensitive_file(tok) {
                return Err(format!("[blocked] sensitive path '{}' denied in read-only git query", tok));
            }
        }
        if sub == "branch" {
            // Strict allowlist for `git branch` — blocks -d/-D/-m/-M/-f/--delete/--move/--copy and branch creation!
            let mut expect_value = false;
            for tok in rest {
                if expect_value {
                    expect_value = false;
                    continue;
                }
                let ok_flag = matches!(
                    tok.as_str(),
                    "--list"
                        | "-l"
                        | "-a"
                        | "--all"
                        | "-r"
                        | "--remotes"
                        | "-v"
                        | "-vv"
                        | "--verbose"
                        | "--show-current"
                        | "--no-color"
                        | "--color"
                        | "--merged"
                        | "--no-merged"
                        | "--contains"
                        | "--no-contains"
                        | "--points-at"
                        | "--abbrev"
                        | "--no-abbrev"
                ) || tok.starts_with("--sort=")
                    || tok.starts_with("--format=")
                    || tok.starts_with("--abbrev=")
                    || tok.starts_with("--color=")
                    || tok.starts_with("--contains=")
                    || tok.starts_with("--no-contains=")
                    || tok.starts_with("--merged=")
                    || tok.starts_with("--no-merged=")
                    || tok.starts_with("--points-at=");
                if !ok_flag {
                    return Err(format!(
                        "[blocked] git branch only permits read-only listing flags, got '{}'",
                        tok
                    ));
                }
                if matches!(tok.as_str(), "--contains" | "--no-contains" | "--merged" | "--no-merged" | "--points-at") {
                    expect_value = true;
                }
            }
        }
        Ok(Self { args: parts })
    }
}

fn run_git_readonly(root: &Path, subcmd: &str, max_chars: usize) -> String {
    let parsed = match GitReadOnlyCmd::parse(subcmd) {
        Ok(c) => c,
        Err(msg) => return format!("{}\n", msg),
    };
    let mut cmd = Command::new("git");
    cmd.current_dir(root)
        .args([
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotePath=false",
            "-c",
            "gpg.program=false",
            "-c",
            "core.pager=cat",
            "-c",
            "diff.external=",
        ])
        .args(&parsed.args);
    match cmd.output() {
        Ok(o) => {
            let stdout = String::from_utf8_lossy(&o.stdout);
            if !o.status.success() && stdout.trim().is_empty() {
                let stderr = String::from_utf8_lossy(&o.stderr);
                let err_line = stderr.trim();
                let code = o.status.code().unwrap_or(-1);
                if !err_line.is_empty() {
                    return truncate_str(&format!("[git exit {}]: {}\n", code, err_line), max_chars);
                }
                return format!("[git exit {}]\n", code);
            }
            truncate_str(&stdout, max_chars)
        }
        Err(e) => format!("[git error: {}]\n", e),
    }
}

fn find_json_u64(line: &str, key: &str) -> u64 {
    let needle = format!("\"{}\"", key);
    let Some(pos) = line.find(&needle) else {
        return 0;
    };
    let rest = &line[pos + needle.len()..];
    let rest = rest.trim_start_matches(|c: char| c == ' ' || c == '\t' || c == ':');
    let digits: String = rest.chars().take_while(|c| c.is_ascii_digit()).collect();
    digits.parse::<u64>().unwrap_or(0)
}

/// O(1) JSONL transcript tail-read (`context_guard` accelerator).
pub fn run_hook_tail(path_str: &str, max_bytes: u64) -> String {
    let cap = if max_bytes == 0 { 262_144 } else { max_bytes };
    let Ok(mut f) = fs::File::open(path_str) else {
        return "{\"decision\":\"allow\",\"steps\":0,\"effective_context\":0,\"file_size\":0}\n".to_string();
    };
    let Ok(size) = f.seek(SeekFrom::End(0)) else {
        return "{\"decision\":\"allow\",\"steps\":0,\"effective_context\":0,\"file_size\":0}\n".to_string();
    };
    let truncated = size > cap;
    let start = if truncated { size - cap } else { 0 };
    let _ = f.seek(SeekFrom::Start(start));
    let mut buf = Vec::with_capacity((size - start) as usize);
    let _ = f.read_to_end(&mut buf);
    let text = String::from_utf8_lossy(&buf);
    let slice = if truncated {
        match text.find('\n') {
            Some(nl) if nl + 1 < text.len() => &text[nl + 1..],
            _ => {
                return format!(
                    "{{\"decision\":\"allow\",\"steps\":0,\"effective_context\":0,\"file_size\":{}}}\n",
                    size
                );
            }
        }
    } else {
        &text
    };
    let mut steps = 0u64;
    let mut last_eff = 0u64;
    let mut tool_calls = 0u64;
    for ln in slice.lines() {
        let in_t = find_json_u64(ln, "input_tokens");
        let cr_t = find_json_u64(ln, "cache_read_tokens");
        let cc_t = find_json_u64(ln, "cache_creation_tokens");
        if in_t > 0 || cr_t > 0 {
            steps += 1;
            last_eff = in_t + cr_t + cc_t;
        }
        if ln.contains("\"tool_calls\"") {
            tool_calls += 1;
        }
    }
    format!(
        "{{\"decision\":\"allow\",\"steps\":{},\"effective_context\":{},\"tool_calls\":{},\"file_size\":{}}}\n",
        steps, last_eff, tool_calls, size
    )
}
