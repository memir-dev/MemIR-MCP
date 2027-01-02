use crate::types::{DiscoveredFile, FileIR, Symbol, MAX_FILE_BYTES};
use ignore::{Walk, WalkBuilder};
use rayon::prelude::*;
use regex::Regex;
use rustc_hash::{FxHashMap, FxHashSet};
use std::fs;
use std::path::Path;
use std::sync::OnceLock;
use std::time::UNIX_EPOCH;
use tree_sitter::{Node, Parser};

pub fn is_skip_dir(name: &str) -> bool {
    matches!(
        name,
        ".git"
            | ".hg"
            | ".svn"
            | ".ssh"
            | ".gnupg"
            | ".aws"
            | ".kube"
            | ".memir"
            | ".codemode"
            | "__pycache__"
            | ".pytest_cache"
            | ".mypy_cache"
            | ".ruff_cache"
            | "node_modules"
            | ".venv"
            | "venv"
            | "env"
            | "dist"
            | "build"
            | "target"
            | ".next"
            | ".nuxt"
            | ".turbo"
            | ".cache"
            | "coverage"
            | "_audit_snapshot"
            | "graphify-out"
            | "release"
            | "backups"
            | "logs"
            | "uploads"
            | "storage"
            | "demo-videos"
            | "video"
            | "output"
    )
}

pub fn is_sensitive_name(name: &str) -> bool {
    let low = name.to_ascii_lowercase();
    if matches!(
        low.as_str(),
        ".env.example" | ".env.sample" | ".env.template" | ".env.dist"
    ) {
        return false;
    }
    low == ".env"
        || low.starts_with(".env.")
        || low.ends_with(".pem")
        || low.ends_with(".key")
        || low.ends_with(".p12")
        || low.ends_with(".pfx")
        || low.ends_with(".jks")
        || low.ends_with(".keystore")
        || matches!(
            low.as_str(),
            "id_rsa"
                | "id_ed25519"
                | "id_ecdsa"
                | "id_dsa"
                | ".npmrc"
                | ".netrc"
                | "_netrc"
                | ".pypirc"
                | "credentials.json"
                | "secrets.json"
                | "secrets.yaml"
                | "secrets.yml"
                | "secrets.toml"
                | "secrets.env"
        )
        || low.starts_with("id_rsa.")
        || low.starts_with("id_ed25519.")
        || (low.starts_with("client_secret") && low.ends_with(".json"))
        || (low.starts_with("service_account") && low.ends_with(".json"))
}

pub fn is_blocked_path_segment(path: &Path) -> bool {
    for comp in path.components() {
        if let std::path::Component::Normal(seg) = comp {
            let low = seg.to_string_lossy().to_ascii_lowercase();
            if matches!(low.as_str(), ".git" | ".ssh" | ".gnupg" | ".aws" | ".kube") {
                return true;
            }
        }
    }
    false
}

pub fn is_doc_cfg_ext(ext: &str) -> bool {
    matches!(
        ext,
        ".md" | ".txt" | ".json" | ".yaml" | ".yml" | ".toml" | ".ini" | ".cfg"
    )
}

pub fn ext_of(name: &str) -> String {
    match Path::new(name).extension().and_then(|s| s.to_str()) {
        Some(e) => format!(".{}", e.to_ascii_lowercase()),
        None => String::new(),
    }
}

pub fn lang_for_ext(ext: &str) -> &'static str {
    match ext {
        ".py" => "python",
        ".js" | ".mjs" | ".cjs" => "js",
        ".jsx" => "jsx",
        ".ts" => "ts",
        ".tsx" => "tsx",
        ".luau" => "luau",
        ".lua" => "lua",
        ".go" => "go",
        ".rs" => "rust",
        ".blood" => "blood",
        ".c" | ".h" => "c",
        ".cpp" | ".hpp" => "cpp",
        ".cs" => "csharp",
        ".java" => "java",
        ".sql" => "sql",
        ".prisma" => "prisma",
        ".gd" => "gdscript",
        ".sh" => "shell",
        ".ps1" => "powershell",
        _ => "",
    }
}

pub fn is_keyword_call(name: &str) -> bool {
    matches!(
        name,
        "if" | "elif"
            | "else"
            | "for"
            | "while"
            | "return"
            | "yield"
            | "match"
            | "switch"
            | "case"
            | "catch"
            | "try"
            | "except"
            | "with"
            | "assert"
            | "print"
            | "len"
            | "str"
            | "int"
            | "float"
            | "bool"
            | "list"
            | "dict"
            | "set"
            | "tuple"
            | "range"
            | "isinstance"
            | "getattr"
            | "setattr"
            | "hasattr"
            | "super"
            | "type"
            | "id"
            | "open"
            | "min"
            | "max"
            | "sum"
            | "any"
            | "all"
            | "sorted"
            | "enumerate"
            | "zip"
            | "map"
            | "filter"
            | "sizeof"
            | "typeof"
            | "new"
            | "delete"
            | "await"
            | "async"
            | "fn"
            | "def"
            | "class"
            | "struct"
            | "enum"
            | "impl"
            | "trait"
            | "service"
            | "layer"
            | "provide"
            | "needs"
            | "fails"
            | "import"
            | "from"
            | "require"
            | "push"
            | "pop"
            | "append"
            | "extend"
            | "get"
            | "items"
            | "keys"
            | "values"
            | "strip"
            | "split"
            | "join"
            | "replace"
            | "format"
            | "startswith"
            | "endswith"
            | "lower"
            | "upper"
            | "encode"
            | "decode"
            | "clone"
            | "to_string"
            | "unwrap"
            | "expect"
            | "ok"
            | "err"
            | "some"
            | "none"
            | "Some"
            | "None"
            | "Ok"
            | "Err"
            | "Vec"
            | "Map"
            | "Set"
            | "Option"
            | "Result"
            | "Box"
            | "String"
            | "console"
            | "Math"
            | "Object"
            | "Array"
            | "Promise"
            | "JSON"
            | "Date"
            | "Number"
            | "Boolean"
            | "Error"
            | "RegExp"
            | "parseInt"
            | "parseFloat"
            | "setTimeout"
            | "clearTimeout"
            | "setInterval"
            | "clearInterval"
            | "forEach"
            | "reduce"
            | "find"
            | "includes"
            | "indexOf"
            | "slice"
            | "trim"
            | "toString"
            | "toLowerCase"
            | "toUpperCase"
            | "startsWith"
            | "endsWith"
            | "hasOwnProperty"
            | "useState"
            | "useEffect"
            | "useMemo"
            | "useCallback"
            | "useRef"
            | "useContext"
    )
}

pub fn build_ignore_walker(root: &Path) -> Walk {
    let mut wb = WalkBuilder::new(root);
    wb.hidden(false)
        .git_ignore(true)
        .git_global(false)
        .git_exclude(true)
        .ignore(true)
        .parents(true)
        .require_git(false)
        .follow_links(false)
        .filter_entry(|e| {
            if e.depth() == 0 {
                return true;
            }
            let name = e.file_name().to_string_lossy();
            if is_sensitive_name(&name) {
                return false;
            }
            if e.file_type().map(|ft| ft.is_dir()).unwrap_or(false) && is_skip_dir(&name) {
                return false;
            }
            true
        });
    wb.build()
}

pub fn discover_files(root: &Path) -> (Vec<DiscoveredFile>, usize, u64) {
    let mut out = Vec::with_capacity(256);
    let mut doc_cfg_count = 0usize;

    for entry in build_ignore_walker(root) {
        let Ok(ent) = entry else { continue };
        if !ent.file_type().map(|ft| ft.is_file()).unwrap_or(false) {
            continue;
        }
        let name = ent.file_name().to_string_lossy();
        let ext = ext_of(&name);
        let lang = lang_for_ext(&ext);
        if lang.is_empty() {
            if is_doc_cfg_ext(&ext) {
                doc_cfg_count += 1;
            }
            continue;
        }
        let Ok(meta) = ent.metadata() else { continue };
        let len = meta.len();
        if len > MAX_FILE_BYTES {
            continue;
        }
        let mtime_ns = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let rel = ent
            .path()
            .strip_prefix(root)
            .unwrap_or(ent.path())
            .to_string_lossy()
            .replace('\\', "/");

        out.push(DiscoveredFile {
            full_path: ent.into_path(),
            rel_path: rel,
            lang,
            len,
            mtime_ns,
        });
    }
    out.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));
    // Compute deterministic signature AFTER sorting, including rel_path so renames (`git mv`) always bust cache.
    let mut sig: u64 = 14_695_981_039_346_656_037u64;
    for d in &out {
        for &b in d.rel_path.as_bytes() {
            sig = (sig ^ (b as u64)).wrapping_mul(1_099_511_628_211u64);
        }
        sig = (sig ^ 0xffu64).wrapping_mul(1_099_511_628_211u64);
        sig = (sig ^ d.len).wrapping_mul(1_099_511_628_211u64);
        sig = (sig ^ (d.mtime_ns as u64)).wrapping_mul(1_099_511_628_211u64);
    }
    (out, doc_cfg_count, sig)
}

fn node_text<'a>(node: Node, src: &'a [u8]) -> &'a str {
    node.utf8_text(src).unwrap_or("")
}

pub fn truncate_str(s: &str, max_len: usize) -> String {
    if s.len() <= max_len {
        return s.to_string();
    }
    let mut end = max_len;
    while end > 0 && !s.is_char_boundary(end) {
        end -= 1;
    }
    s[..end].to_string()
}

fn clean_args(raw: &str) -> String {
    let trimmed = raw
        .trim()
        .trim_start_matches('(')
        .trim_end_matches(')')
        .replace(['\r', '\n'], " ");
    let collapsed: String = trimmed.split_whitespace().collect::<Vec<_>>().join(" ");
    truncate_str(&collapsed, 48)
}

fn leading_comment(lines: &[&str], start_row: usize) -> String {
    if start_row == 0 || start_row > lines.len() {
        return String::new();
    }
    let mut i = start_row;
    while i > 0 {
        i -= 1;
        let t = lines[i].trim();
        if t.is_empty() {
            if start_row - i > 1 {
                break;
            }
            continue;
        }
        if let Some(rest) = t.strip_prefix("///") {
            let c = rest.trim();
            if !c.is_empty() {
                return truncate_str(c, 84);
            }
        } else if let Some(rest) = t.strip_prefix("//") {
            let c = rest.trim();
            if !c.is_empty() {
                return truncate_str(c, 84);
            }
        } else if let Some(rest) = t.strip_prefix('*') {
            let c = rest.trim().trim_end_matches("*/").trim();
            if !c.is_empty() && !c.starts_with('@') {
                return truncate_str(c, 84);
            }
        } else if let Some(rest) = t.strip_prefix("/**") {
            let c = rest.trim().trim_end_matches("*/").trim();
            if !c.is_empty() {
                return truncate_str(c, 84);
            }
        } else if let Some(rest) = t.strip_prefix("--") {
            let c = rest.trim().trim_start_matches('-').trim();
            if !c.is_empty() && !c.starts_with("===") && !c.starts_with("---") {
                return truncate_str(c, 84);
            }
        } else if let Some(rest) = t.strip_prefix('#') {
            let c = rest.trim();
            if !c.is_empty() {
                return truncate_str(c, 84);
            }
        } else {
            break;
        }
    }
    String::new()
}

/// Normalize Express/REST API paths: `/api/contests/:id/exam-logs?x=1` or `/api/contests/${id}` -> `/api/contests/$id/exam-logs`
pub fn normalize_api_path(raw: &str) -> Option<String> {
    let s = raw
        .trim()
        .trim_matches(|c| c == '"' || c == '\'' || c == '`');
    let start = s.find("/api/")?;
    let mut p = &s[start..];
    if let Some(q) = p.find('?') {
        p = &p[..q];
    }
    let mut segs = Vec::new();
    for seg in p.split('/') {
        if seg.is_empty() {
            continue;
        }
        if seg.starts_with(':') || (seg.starts_with("${") && seg.ends_with('}')) || (seg.starts_with('{') && seg.ends_with('}')) {
            segs.push("$id".to_string());
        } else if seg.contains("${") {
            segs.push("$id".to_string());
        } else {
            segs.push(seg.to_string());
        }
    }
    if segs.len() < 2 {
        return None;
    }
    Some(format!("/{}", segs.join("/")))
}

fn sql_regexes() -> &'static (Regex, Regex, Regex, Regex, Regex) {
    static RES: OnceLock<(Regex, Regex, Regex, Regex, Regex)> = OnceLock::new();
    RES.get_or_init(|| {
        (
            Regex::new(r"(?i)\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`'\x22]?([A-Za-z_]\w*)[`'\x22]?").unwrap(),
            Regex::new(r"(?i)\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+[`'\x22]?([A-Za-z_]\w*)[`'\x22]?").unwrap(),
            Regex::new(r"(?i)\bUPDATE\s+[`'\x22]?([A-Za-z_]\w*)[`'\x22]?").unwrap(),
            Regex::new(r"(?i)\bDELETE\s+FROM\s+[`'\x22]?([A-Za-z_]\w*)[`'\x22]?").unwrap(),
            Regex::new(r"(?i)\b(?:FROM|JOIN)\s+[`'\x22]?([A-Za-z_]\w*)[`'\x22]?").unwrap(),
        )
    })
}

fn is_sql_stop_table(t: &str) -> bool {
    matches!(
        t.to_ascii_lowercase().as_str(),
        "select" | "where" | "set" | "values" | "into" | "table" | "index" | "from" | "and" | "or" | "null" | "the" | "this" | "that"
    )
}

fn extract_sql_ops(text: &str, out_ops: &mut Vec<String>, out_tables: &mut FxHashSet<String>) {
    if !text.contains("SELECT")
        && !text.contains("select")
        && !text.contains("INSERT")
        && !text.contains("insert")
        && !text.contains("UPDATE")
        && !text.contains("update")
        && !text.contains("DELETE")
        && !text.contains("delete")
        && !text.contains("CREATE TABLE")
        && !text.contains("create table")
    {
        return;
    }
    let (re_create, re_ins, re_upd, re_del, re_from) = sql_regexes();
    let mut seen: FxHashSet<String> = out_ops.iter().cloned().collect();
    for (re, verb) in [
        (re_create, "CREATE"),
        (re_ins, "WRITE"),
        (re_upd, "WRITE"),
        (re_del, "DELETE"),
        (re_from, "READ"),
    ] {
        for cap in re.captures_iter(text) {
            if let Some(m) = cap.get(1) {
                let tbl = m.as_str();
                if tbl.len() >= 2 && !is_sql_stop_table(tbl) {
                    out_tables.insert(tbl.to_string());
                    let tag = format!("{}:{}", verb, tbl);
                    if seen.insert(tag.clone()) && out_ops.len() < 16 {
                        out_ops.push(tag);
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Tree-sitter JS / CJS / TS / TSX Extractor (Express routes + apiFetch + SQL + require/import)
// ---------------------------------------------------------------------------
fn collect_js_body_signals(
    node: Node,
    src: &[u8],
    seen: &mut FxHashSet<String>,
    calls: &mut Vec<String>,
    sql_ops: &mut Vec<String>,
    tables: &mut FxHashSet<String>,
) {
    if calls.len() >= 64 {
        return;
    }
    match node.kind() {
        "call_expression" | "new_expression" => {
            let target = node
                .child_by_field_name("function")
                .or_else(|| node.child_by_field_name("constructor"));
            if let Some(func) = target {
                let txt = node_text(func, src).trim();
                if !txt.is_empty() && txt.len() <= 64 {
                    let leaf = txt.rsplit('.').next().unwrap_or(txt);
                    if leaf.len() >= 2 && !is_keyword_call(leaf) && seen.insert(txt.to_string()) {
                        calls.push(txt.to_string());
                    }
                    // Detect HTTP client calls (apiFetch, fetch, axios.get/post/put/patch/delete) -> emit cross-layer route token!
                    let is_http_call = matches!(
                        leaf,
                        "apiFetch" | "fetch" | "fetchWithTimeout" | "request" | "get" | "post" | "put" | "patch" | "delete"
                    );
                    if is_http_call {
                        if let Some(args) = node.child_by_field_name("arguments") {
                            if let Some(first) = args.named_child(0) {
                                let raw_url = node_text(first, src);
                                if let Some(norm) = normalize_api_path(raw_url) {
                                    let tok = format!("@route:{}", norm);
                                    if seen.insert(tok.clone()) {
                                        calls.push(tok);
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        "string" | "template_string" => {
            let txt = node_text(node, src);
            if txt.len() >= 10 {
                extract_sql_ops(txt, sql_ops, tables);
            }
            if txt.contains("/api/") {
                if let Some(norm) = normalize_api_path(txt) {
                    let tok = format!("@route:{}", norm);
                    if seen.insert(tok.clone()) {
                        calls.push(tok);
                    }
                }
            }
        }
        _ => {}
    }

    let mut cur = node.walk();
    for ch in node.children(&mut cur) {
        if matches!(
            ch.kind(),
            "function_declaration" | "class_declaration" | "method_definition"
        ) {
            continue;
        }
        collect_js_body_signals(ch, src, seen, calls, sql_ops, tables);
    }
}

fn unwrap_js_fn_value<'a>(node: Node<'a>) -> Option<Node<'a>> {
    match node.kind() {
        "arrow_function" | "function_expression" | "function" | "generator_function" => Some(node),
        "parenthesized_expression" | "as_expression" | "satisfies_expression" => {
            node.named_child(0).and_then(unwrap_js_fn_value)
        }
        "call_expression" => {
            if let Some(args) = node.child_by_field_name("arguments") {
                let mut cur = args.walk();
                for ch in args.named_children(&mut cur) {
                    if let Some(f) = unwrap_js_fn_value(ch) {
                        return Some(f);
                    }
                }
            }
            None
        }
        _ => None,
    }
}

fn slugify_test_label(raw: &str) -> String {
    let s = raw.trim().trim_matches(|c| c == '"' || c == '\'' || c == '`');
    let mut out = String::with_capacity(s.len().min(36));
    let mut prev_us = false;
    for ch in s.chars() {
        if ch.is_ascii_alphanumeric() {
            out.push(ch.to_ascii_lowercase());
            prev_us = false;
        } else if !prev_us && !out.is_empty() {
            out.push('_');
            prev_us = true;
        }
        if out.len() >= 36 {
            break;
        }
    }
    out.trim_matches('_').to_string()
}

fn extract_require_source(node: Node, src: &[u8]) -> Option<String> {
    if node.kind() == "call_expression" {
        if let Some(f) = node.child_by_field_name("function") {
            if node_text(f, src).trim() == "require" {
                if let Some(args) = node.child_by_field_name("arguments") {
                    if let Some(a0) = args.named_child(0) {
                        let raw = node_text(a0, src)
                            .trim()
                            .trim_matches(|c| c == '"' || c == '\'' || c == '`');
                        if !raw.is_empty() {
                            return Some(raw.to_string());
                        }
                    }
                }
            }
        }
    }
    None
}

fn try_extract_express_route(
    call: Node,
    outer_stmt: Node,
    src: &[u8],
    lines: &[&str],
    rel_path: &str,
    symbols: &mut Vec<Symbol>,
    tables: &mut FxHashSet<String>,
) -> bool {
    let Some(fn_n) = call.child_by_field_name("function") else {
        return false;
    };
    let fn_txt = node_text(fn_n, src).trim();
    let Some((_, method)) = fn_txt.rsplit_once('.') else {
        return false;
    };
    let m_low = method.to_ascii_lowercase();
    if !matches!(m_low.as_str(), "get" | "post" | "put" | "patch" | "delete") {
        return false;
    }
    let Some(args) = call.child_by_field_name("arguments") else {
        return false;
    };
    let Some(a0) = args.named_child(0) else {
        return false;
    };
    let raw_path = node_text(a0, src);
    let Some(norm_path) = normalize_api_path(raw_path) else {
        return false;
    };

    // Must have at least one handler callback/identifier argument
    if args.named_child_count() < 2 {
        return false;
    }
    let method_up = m_low.to_ascii_uppercase();
    let rname = format!("route_{}_{}", method_up, norm_path);
    let rkey = format!("{}:{}", method_up, norm_path);

    let mut calls = Vec::new();
    let mut seen = FxHashSet::default();
    let mut sql_ops = Vec::new();
    let mut cur = args.walk();
    for (idx, arg) in args.named_children(&mut cur).enumerate() {
        if idx == 0 {
            continue;
        }
        if let Some(cb) = unwrap_js_fn_value(arg) {
            if let Some(body) = cb.child_by_field_name("body") {
                collect_js_body_signals(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
            }
        } else if arg.kind() == "identifier" || arg.kind() == "member_expression" {
            let h = node_text(arg, src).trim();
            if h.len() >= 2 && seen.insert(h.to_string()) {
                calls.push(h.to_string());
            }
        }
    }

    let start_row = outer_stmt.start_position().row;
    symbols.push(Symbol {
        sym_id: String::new(),
        local_key: rname.clone(),
        kind: "fn",
        name: rname,
        cls_name: String::new(),
        rel_path: rel_path.to_string(),
        start_line: start_row + 1,
        end_line: outer_stmt.end_position().row + 1,
        args: norm_path,
        summary: leading_comment(lines, start_row),
        route_key: Some(rkey),
        sql_ops,
        raw_calls: calls,
        callers: Vec::new(),
        callees: Vec::new(),
    });
    true
}

fn walk_js_node(
    node: Node,
    src: &[u8],
    lines: &[&str],
    rel_path: &str,
    cur_cls: Option<&str>,
    irf: &mut FileIR,
    tables: &mut FxHashSet<String>,
) {
    let mut cur = node.walk();
    for ch in node.named_children(&mut cur) {
        if ch.kind() == "import_statement" {
            if let Some(src_n) = ch.child_by_field_name("source") {
                let imp = node_text(src_n, src)
                    .trim()
                    .trim_matches(|c| c == '"' || c == '\'')
                    .to_string();
                if !imp.is_empty() {
                    irf.imports.push(imp.clone());
                    // Capture default / named import identifiers
                    let mut ic = ch.walk();
                    for sub in ch.named_children(&mut ic) {
                        if sub.kind() == "import_clause" {
                            let txt = node_text(sub, src);
                            for tok in txt.split(|c: char| !c.is_ascii_alphanumeric() && c != '_') {
                                if tok.len() >= 2 && tok != "as" && tok != "type" {
                                    irf.import_aliases.insert(tok.to_string(), imp.clone());
                                }
                            }
                        }
                    }
                }
            }
            continue;
        }

        let target = if ch.kind() == "export_statement" {
            ch.child_by_field_name("declaration")
                .or_else(|| ch.named_child(0))
                .unwrap_or(ch)
        } else {
            ch
        };

        match target.kind() {
            "class_declaration" | "abstract_class_declaration" | "class" => {
                let cname = target
                    .child_by_field_name("name")
                    .map(|n| node_text(n, src).to_string())
                    .unwrap_or_default();
                if !cname.is_empty() {
                    if let Some(body) = target.child_by_field_name("body") {
                        walk_js_node(body, src, lines, rel_path, Some(&cname), irf, tables);
                    }
                }
            }
            "function_declaration" | "generator_function_declaration" => {
                if let Some(n) = target.child_by_field_name("name") {
                    let fname = node_text(n, src).to_string();
                    let args = target
                        .child_by_field_name("parameters")
                        .map(|p| clean_args(node_text(p, src)))
                        .unwrap_or_default();
                    let mut calls = Vec::new();
                    let mut seen = FxHashSet::default();
                    let mut sql_ops = Vec::new();
                    let mut nested_syms = Vec::new();
                    if let Some(body) = target.child_by_field_name("body") {
                        collect_js_body_signals(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
                        // Extract nested functions, factory closures, and Express routes inside function body!
                        walk_js_nested_body(body, src, lines, rel_path, &fname, 1, &mut nested_syms, tables);
                    }
                    let start_row = ch.start_position().row;
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: fname.clone(),
                        kind: "fn",
                        name: fname,
                        cls_name: String::new(),
                        rel_path: rel_path.to_string(),
                        start_line: start_row + 1,
                        end_line: ch.end_position().row + 1,
                        args,
                        summary: leading_comment(lines, start_row),
                        route_key: None,
                        sql_ops,
                        raw_calls: calls,
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                    irf.symbols.extend(nested_syms);
                }
            }
            "method_definition" => {
                if let Some(n) = target.child_by_field_name("name") {
                    let mname = node_text(n, src).to_string();
                    let cls_s = cur_cls.unwrap_or("").to_string();
                    let lkey = if cls_s.is_empty() {
                        mname.clone()
                    } else {
                        format!("{}.{}", cls_s, mname)
                    };
                    let args = target
                        .child_by_field_name("parameters")
                        .map(|p| clean_args(node_text(p, src)))
                        .unwrap_or_default();
                    let mut calls = Vec::new();
                    let mut seen = FxHashSet::default();
                    let mut sql_ops = Vec::new();
                    if let Some(body) = target.child_by_field_name("body") {
                        collect_js_body_signals(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
                    }
                    let start_row = target.start_position().row;
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: lkey,
                        kind: "fn",
                        name: mname,
                        cls_name: cls_s,
                        rel_path: rel_path.to_string(),
                        start_line: start_row + 1,
                        end_line: target.end_position().row + 1,
                        args,
                        summary: leading_comment(lines, start_row),
                        route_key: None,
                        sql_ops,
                        raw_calls: calls,
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                }
            }
            "public_field_definition" | "field_definition" => {
                if let (Some(n), Some(val)) = (
                    target.child_by_field_name("name"),
                    target.child_by_field_name("value"),
                ) {
                    if let Some(fn_n) = unwrap_js_fn_value(val) {
                        let mname = node_text(n, src).to_string();
                        let cls_s = cur_cls.unwrap_or("").to_string();
                        let lkey = if cls_s.is_empty() {
                            mname.clone()
                        } else {
                            format!("{}.{}", cls_s, mname)
                        };
                        let args = fn_n
                            .child_by_field_name("parameters")
                            .map(|p| clean_args(node_text(p, src)))
                            .unwrap_or_default();
                        let mut calls = Vec::new();
                        let mut seen = FxHashSet::default();
                        let mut sql_ops = Vec::new();
                        if let Some(body) = fn_n.child_by_field_name("body") {
                            collect_js_body_signals(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
                        }
                        let start_row = target.start_position().row;
                        irf.symbols.push(Symbol {
                            sym_id: String::new(),
                            local_key: lkey,
                            kind: "fn",
                            name: mname,
                            cls_name: cls_s,
                            rel_path: rel_path.to_string(),
                            start_line: start_row + 1,
                            end_line: target.end_position().row + 1,
                            args,
                            summary: leading_comment(lines, start_row),
                            route_key: None,
                            sql_ops,
                            raw_calls: calls,
                            callers: Vec::new(),
                            callees: Vec::new(),
                        });
                    }
                }
            }
            "lexical_declaration" | "variable_declaration" => {
                let mut dcur = target.walk();
                for decl in target.named_children(&mut dcur) {
                    if decl.kind() != "variable_declarator" {
                        continue;
                    }
                    let Some(name_n) = decl.child_by_field_name("name") else {
                        continue;
                    };
                    let Some(val_n) = decl.child_by_field_name("value") else {
                        continue;
                    };
                    // CommonJS require(...) alias tracking!
                    if let Some(req_mod) = extract_require_source(val_n, src) {
                        irf.imports.push(req_mod.clone());
                        let lhs = node_text(name_n, src);
                        for tok in lhs.split(|c: char| !c.is_ascii_alphanumeric() && c != '_') {
                            if tok.len() >= 2 {
                                irf.import_aliases.insert(tok.to_string(), req_mod.clone());
                            }
                        }
                        continue;
                    }
                    if name_n.kind() != "identifier" {
                        continue;
                    }
                    let vname = node_text(name_n, src).to_string();
                    if let Some(fn_n) = unwrap_js_fn_value(val_n) {
                        let args = fn_n
                            .child_by_field_name("parameters")
                            .map(|p| clean_args(node_text(p, src)))
                            .unwrap_or_default();
                        let mut calls = Vec::new();
                        let mut seen = FxHashSet::default();
                        let mut sql_ops = Vec::new();
                        let mut nested_syms = Vec::new();
                        if let Some(body) = fn_n.child_by_field_name("body") {
                            collect_js_body_signals(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
                            // Extract nested handlers, factory closures, and routes inside arrow/function vars!
                            walk_js_nested_body(body, src, lines, rel_path, &vname, 1, &mut nested_syms, tables);
                        }
                        let start_row = ch.start_position().row;
                        irf.symbols.push(Symbol {
                            sym_id: String::new(),
                            local_key: vname.clone(),
                            kind: "fn",
                            name: vname,
                            cls_name: String::new(),
                            rel_path: rel_path.to_string(),
                            start_line: start_row + 1,
                            end_line: ch.end_position().row + 1,
                            args,
                            summary: leading_comment(lines, start_row),
                            route_key: None,
                            sql_ops,
                            raw_calls: calls,
                            callers: Vec::new(),
                            callees: Vec::new(),
                        });
                        irf.symbols.extend(nested_syms);
                    }
                }
            }
            "expression_statement" => {
                if let Some(expr) = target.named_child(0) {
                    if expr.kind() == "call_expression" {
                        if try_extract_express_route(expr, ch, src, lines, rel_path, &mut irf.symbols, tables) {
                            continue;
                        }
                        if let Some(fn_n) = expr.child_by_field_name("function") {
                            let fname = node_text(fn_n, src);
                            let base = fname.split('.').next().unwrap_or(fname);
                            if matches!(base, "describe" | "it" | "test") {
                                if let Some(args) = expr.child_by_field_name("arguments") {
                                    let label_txt = args
                                        .named_child(0)
                                        .map(|a| slugify_test_label(node_text(a, src)))
                                        .unwrap_or_default();
                                    if let Some(cb) = args.named_child(1).and_then(unwrap_js_fn_value) {
                                        if base == "describe" {
                                            if let Some(body) = cb.child_by_field_name("body") {
                                                walk_js_node(body, src, lines, rel_path, cur_cls, irf, tables);
                                            }
                                        } else if !label_txt.is_empty() {
                                            let start_row = ch.start_position().row;
                                            let tname = format!("test_{}_L{}", label_txt, start_row + 1);
                                            let mut calls = Vec::new();
                                            let mut seen = FxHashSet::default();
                                            let mut sql_ops = Vec::new();
                                            if let Some(body) = cb.child_by_field_name("body") {
                                                collect_js_body_signals(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
                                            }
                                            irf.symbols.push(Symbol {
                                                sym_id: String::new(),
                                                local_key: tname.clone(),
                                                kind: "fn",
                                                name: tname,
                                                cls_name: String::new(),
                                                rel_path: rel_path.to_string(),
                                                start_line: start_row + 1,
                                                end_line: ch.end_position().row + 1,
                                                args: String::new(),
                                                summary: String::new(),
                                                route_key: None,
                                                sql_ops,
                                                raw_calls: calls,
                                                callers: Vec::new(),
                                                callees: Vec::new(),
                                            });
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            _ => {}
        }
    }
}

fn walk_js_nested_body(
    node: Node,
    src: &[u8],
    lines: &[&str],
    rel_path: &str,
    parent_name: &str,
    depth: usize,
    symbols: &mut Vec<Symbol>,
    tables: &mut FxHashSet<String>,
) {
    if depth > 2 {
        return;
    }
    let parent_is_component = parent_name
        .chars()
        .next()
        .map(|c| c.is_ascii_uppercase())
        .unwrap_or(false);

    let mut cur = node.walk();
    for ch in node.named_children(&mut cur) {
        match ch.kind() {
            "function_declaration" | "generator_function_declaration" => {
                if let Some(n) = ch.child_by_field_name("name") {
                    let fname = node_text(n, src).to_string();
                    if fname.is_empty() {
                        continue;
                    }
                    let args = ch
                        .child_by_field_name("parameters")
                        .map(|p| clean_args(node_text(p, src)))
                        .unwrap_or_default();
                    let mut calls = Vec::new();
                    let mut seen = FxHashSet::default();
                    let mut sql_ops = Vec::new();
                    let mut sub_syms = Vec::new();
                    if let Some(fb) = ch.child_by_field_name("body") {
                        collect_js_body_signals(fb, src, &mut seen, &mut calls, &mut sql_ops, tables);
                        walk_js_nested_body(fb, src, lines, rel_path, &fname, depth + 1, &mut sub_syms, tables);
                    }
                    let start_row = ch.start_position().row;
                    symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: fname.clone(),
                        kind: "fn",
                        name: fname,
                        cls_name: String::new(),
                        rel_path: rel_path.to_string(),
                        start_line: start_row + 1,
                        end_line: ch.end_position().row + 1,
                        args,
                        summary: leading_comment(lines, start_row),
                        route_key: None,
                        sql_ops,
                        raw_calls: calls,
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                    symbols.extend(sub_syms);
                }
            }
            "lexical_declaration" | "variable_declaration" => {
                let mut dcur = ch.walk();
                for decl in ch.named_children(&mut dcur) {
                    if decl.kind() != "variable_declarator" {
                        continue;
                    }
                    let (Some(n), Some(v)) = (
                        decl.child_by_field_name("name"),
                        decl.child_by_field_name("value"),
                    ) else {
                        continue;
                    };
                    if n.kind() != "identifier" {
                        continue;
                    }
                    if let Some(fn_n) = unwrap_js_fn_value(v) {
                        let start_row = ch.start_position().row;
                        let end_row = ch.end_position().row;
                        // Keep all named handlers in React components, plus multi-line closures in factory functions
                        if !parent_is_component && end_row.saturating_sub(start_row) < 2 {
                            continue;
                        }
                        let hname = node_text(n, src).to_string();
                        let mut calls = Vec::new();
                        let mut seen = FxHashSet::default();
                        let mut sql_ops = Vec::new();
                        let mut sub_syms = Vec::new();
                        if let Some(fb) = fn_n.child_by_field_name("body") {
                            collect_js_body_signals(fb, src, &mut seen, &mut calls, &mut sql_ops, tables);
                            walk_js_nested_body(fb, src, lines, rel_path, &hname, depth + 1, &mut sub_syms, tables);
                        }
                        symbols.push(Symbol {
                            sym_id: String::new(),
                            local_key: hname.clone(),
                            kind: "fn",
                            name: hname,
                            cls_name: if parent_is_component {
                                parent_name.to_string()
                            } else {
                                String::new()
                            },
                            rel_path: rel_path.to_string(),
                            start_line: start_row + 1,
                            end_line: end_row + 1,
                            args: fn_n
                                .child_by_field_name("parameters")
                                .map(|p| clean_args(node_text(p, src)))
                                .unwrap_or_default(),
                            summary: leading_comment(lines, start_row),
                            route_key: None,
                            sql_ops,
                            raw_calls: calls,
                            callers: Vec::new(),
                            callees: Vec::new(),
                        });
                        symbols.extend(sub_syms);
                    }
                }
            }
            "expression_statement" => {
                if let Some(call) = ch.named_child(0) {
                    if call.kind() == "call_expression" {
                        let _ = try_extract_express_route(call, ch, src, lines, rel_path, symbols, tables);
                    }
                }
            }
            "if_statement" | "try_statement" | "statement_block" | "else_clause" | "catch_clause" => {
                walk_js_nested_body(ch, src, lines, rel_path, parent_name, depth, symbols, tables);
            }
            _ => {}
        }
    }
}

pub fn extract_js_ts_ast(
    rel_path: &str,
    lang: &'static str,
    text: &str,
    raw_bytes: u64,
    mtime_ns: u128,
    parser: &mut Parser,
) -> FileIR {
    let lines: Vec<&str> = text.lines().collect();
    let mut irf = FileIR {
        rel_path: rel_path.to_string(),
        mod_key: String::new(),
        lang,
        namespace_name: String::new(),
        line_count: lines.len(),
        raw_bytes,
        mtime_ns,
        file_summary: String::new(),
        imports: Vec::new(),
        import_aliases: FxHashMap::default(),
        symbols: Vec::new(),
        tables: Vec::new(),
    };
    let ts_lang = match lang {
        "ts" => tree_sitter_typescript::LANGUAGE_TYPESCRIPT.into(),
        "tsx" => tree_sitter_typescript::LANGUAGE_TSX.into(),
        _ => tree_sitter_javascript::LANGUAGE.into(),
    };
    let _ = parser.set_language(&ts_lang);
    let mut tables = FxHashSet::default();
    if let Some(tree) = parser.parse(text, None) {
        walk_js_node(
            tree.root_node(),
            text.as_bytes(),
            &lines,
            rel_path,
            None,
            &mut irf,
            &mut tables,
        );
    }
    let mut tv: Vec<String> = tables.into_iter().collect();
    tv.sort();
    irf.tables = tv;
    irf
}

// ---------------------------------------------------------------------------
// Tree-sitter Python AST Extractor
// ---------------------------------------------------------------------------
fn collect_py_calls(
    node: Node,
    src: &[u8],
    seen: &mut FxHashSet<String>,
    out: &mut Vec<String>,
    sql_ops: &mut Vec<String>,
    tables: &mut FxHashSet<String>,
) {
    if out.len() >= 64 {
        return;
    }
    if node.kind() == "call" {
        if let Some(func) = node.child_by_field_name("function") {
            let txt = node_text(func, src).trim();
            if !txt.is_empty() && txt.len() <= 64 {
                let leaf = txt.rsplit('.').next().unwrap_or(txt);
                if leaf.len() >= 2 && !is_keyword_call(leaf) && seen.insert(txt.to_string()) {
                    out.push(txt.to_string());
                }
            }
        }
    } else if node.kind() == "string" {
        let txt = node_text(node, src);
        if txt.len() >= 10 {
            extract_sql_ops(txt, sql_ops, tables);
        }
    }
    let mut cur = node.walk();
    for ch in node.children(&mut cur) {
        if matches!(ch.kind(), "function_definition" | "class_definition") {
            continue;
        }
        collect_py_calls(ch, src, seen, out, sql_ops, tables);
    }
}

fn extract_py_docstring(body: Node, src: &[u8]) -> String {
    let mut cur = body.walk();
    for ch in body.named_children(&mut cur) {
        if ch.kind() == "expression_statement" {
            if let Some(inner) = ch.named_child(0) {
                if inner.kind() == "string" {
                    let raw = node_text(inner, src)
                        .trim()
                        .trim_start_matches("\"\"\"")
                        .trim_start_matches("'''")
                        .trim_start_matches('"')
                        .trim_start_matches('\'')
                        .trim_end_matches("\"\"\"")
                        .trim_end_matches("'''")
                        .trim_end_matches('"')
                        .trim_end_matches('\'');
                    let first = raw.lines().next().unwrap_or("").trim();
                    return truncate_str(first, 84);
                }
            }
        }
        break;
    }
    String::new()
}

fn extract_py_imports(ch: Node, src: &[u8], irf: &mut FileIR) {
    let mut seen: FxHashSet<String> = irf.imports.iter().cloned().collect();
    let mut push_imp = |m: String, imps: &mut Vec<String>| {
        if !m.is_empty() && seen.insert(m.clone()) {
            imps.push(m);
        }
    };
    if ch.kind() == "import_statement" {
        let mut cur = ch.walk();
        for item in ch.named_children(&mut cur) {
            match item.kind() {
                "dotted_name" => {
                    let mod_name = node_text(item, src).trim().to_string();
                    if !mod_name.is_empty() {
                        let leaf = mod_name.rsplit('.').next().unwrap_or(&mod_name).to_string();
                        irf.import_aliases.insert(leaf, mod_name.clone());
                        push_imp(mod_name, &mut irf.imports);
                    }
                }
                "aliased_import" => {
                    let name_s = item
                        .child_by_field_name("name")
                        .map(|n| node_text(n, src).trim().to_string())
                        .unwrap_or_default();
                    let alias_s = item
                        .child_by_field_name("alias")
                        .map(|n| node_text(n, src).trim().to_string())
                        .unwrap_or_default();
                    if !name_s.is_empty() {
                        if !alias_s.is_empty() {
                            irf.import_aliases.insert(alias_s, name_s.clone());
                        }
                        push_imp(name_s, &mut irf.imports);
                    }
                }
                _ => {}
            }
        }
    } else if ch.kind() == "import_from_statement" {
        let raw_mod = ch
            .child_by_field_name("module_name")
            .map(|n| node_text(n, src).trim().to_string())
            .unwrap_or_default();
        let mod_norm = if raw_mod.starts_with('.') {
            let dots = raw_mod.bytes().take_while(|&b| b == b'.').count();
            let rest = raw_mod[dots..].replace('.', "/");
            let prefix = if dots <= 1 {
                "./".to_string()
            } else {
                "../".repeat(dots - 1)
            };
            format!("{}{}", prefix, rest)
        } else {
            raw_mod.clone()
        };
        if !mod_norm.is_empty() {
            push_imp(mod_norm.clone(), &mut irf.imports);
        }
        let mut cur = ch.walk();
        let mut past_mod = false;
        for item in ch.named_children(&mut cur) {
            if !past_mod && ch.child_by_field_name("module_name").map(|m| m.id()) == Some(item.id()) {
                past_mod = true;
                continue;
            }
            match item.kind() {
                "dotted_name" => {
                    let sym = node_text(item, src).trim().to_string();
                    if !sym.is_empty() && !mod_norm.is_empty() {
                        irf.import_aliases.insert(sym, mod_norm.clone());
                    }
                }
                "aliased_import" => {
                    let orig = item
                        .child_by_field_name("name")
                        .map(|n| node_text(n, src).trim().to_string())
                        .unwrap_or_default();
                    let alias = item
                        .child_by_field_name("alias")
                        .map(|n| node_text(n, src).trim().to_string())
                        .unwrap_or_default();
                    let key = if !alias.is_empty() { alias } else { orig };
                    if !key.is_empty() && !mod_norm.is_empty() {
                        irf.import_aliases.insert(key, mod_norm.clone());
                    }
                }
                _ => {}
            }
        }
    }
}

fn walk_py_node(
    node: Node,
    src: &[u8],
    rel_path: &str,
    scope: &mut Vec<String>,
    irf: &mut FileIR,
    tables: &mut FxHashSet<String>,
) {
    let mut cur = node.walk();
    for ch in node.named_children(&mut cur) {
        if ch.kind() == "import_statement" || ch.kind() == "import_from_statement" {
            extract_py_imports(ch, src, irf);
            continue;
        }
        let target = if ch.kind() == "decorated_definition" {
            ch.child_by_field_name("definition").unwrap_or(ch)
        } else {
            ch
        };
        match target.kind() {
            "class_definition" => {
                let Some(name_n) = target.child_by_field_name("name") else {
                    continue;
                };
                let cname = node_text(name_n, src).to_string();
                let local_key = if scope.is_empty() {
                    cname.clone()
                } else {
                    format!("{}.{}", scope.join("."), cname)
                };
                let cls_name = if scope.is_empty() {
                    String::new()
                } else {
                    scope.join(".")
                };
                let doc = target
                    .child_by_field_name("body")
                    .map(|b| extract_py_docstring(b, src))
                    .unwrap_or_default();
                let args = target
                    .child_by_field_name("superclasses")
                    .map(|a| clean_args(node_text(a, src)))
                    .unwrap_or_default();
                irf.symbols.push(Symbol {
                    sym_id: String::new(),
                    local_key,
                    kind: "cls",
                    name: cname.clone(),
                    cls_name,
                    rel_path: rel_path.to_string(),
                    start_line: ch.start_position().row + 1,
                    end_line: ch.end_position().row + 1,
                    args,
                    summary: doc,
                    route_key: None,
                    sql_ops: Vec::new(),
                    raw_calls: Vec::new(),
                    callers: Vec::new(),
                    callees: Vec::new(),
                });
                if let Some(body) = target.child_by_field_name("body") {
                    scope.push(cname);
                    walk_py_node(body, src, rel_path, scope, irf, tables);
                    scope.pop();
                }
            }
            "function_definition" => {
                let Some(name_n) = target.child_by_field_name("name") else {
                    continue;
                };
                let fname = node_text(name_n, src).to_string();
                let local_key = if scope.is_empty() {
                    fname.clone()
                } else {
                    format!("{}.{}", scope.join("."), fname)
                };
                let cls_name = if scope.is_empty() {
                    String::new()
                } else {
                    scope.join(".")
                };
                let args = target
                    .child_by_field_name("parameters")
                    .map(|p| clean_args(node_text(p, src)))
                    .unwrap_or_default();
                let mut calls = Vec::new();
                let mut seen = FxHashSet::default();
                let mut sql_ops = Vec::new();
                let doc = if let Some(body) = target.child_by_field_name("body") {
                    collect_py_calls(body, src, &mut seen, &mut calls, &mut sql_ops, tables);
                    extract_py_docstring(body, src)
                } else {
                    String::new()
                };
                irf.symbols.push(Symbol {
                    sym_id: String::new(),
                    local_key,
                    kind: "fn",
                    name: fname.clone(),
                    cls_name,
                    rel_path: rel_path.to_string(),
                    start_line: ch.start_position().row + 1,
                    end_line: ch.end_position().row + 1,
                    args,
                    summary: doc,
                    route_key: None,
                    sql_ops,
                    raw_calls: calls,
                    callers: Vec::new(),
                    callees: Vec::new(),
                });
                if let Some(body) = target.child_by_field_name("body") {
                    scope.push(fname);
                    walk_py_node(body, src, rel_path, scope, irf, tables);
                    scope.pop();
                }
            }
            "if_statement"
            | "elif_clause"
            | "else_clause"
            | "try_statement"
            | "except_clause"
            | "finally_clause"
            | "with_statement"
            | "match_statement"
            | "case_clause"
            | "block" => {
                walk_py_node(target, src, rel_path, scope, irf, tables);
            }
            _ => {}
        }
    }
}

pub fn extract_python_ts(
    rel_path: &str,
    text: &str,
    raw_bytes: u64,
    mtime_ns: u128,
    parser: &mut Parser,
) -> FileIR {
    let mut irf = FileIR {
        rel_path: rel_path.to_string(),
        mod_key: String::new(),
        lang: "python",
        namespace_name: String::new(),
        line_count: text.lines().count(),
        raw_bytes,
        mtime_ns,
        file_summary: String::new(),
        imports: Vec::new(),
        import_aliases: FxHashMap::default(),
        symbols: Vec::new(),
        tables: Vec::new(),
    };
    let _ = parser.set_language(&tree_sitter_python::LANGUAGE.into());
    let mut tables = FxHashSet::default();
    if let Some(tree) = parser.parse(text, None) {
        irf.file_summary = extract_py_docstring(tree.root_node(), text.as_bytes());
        let mut scope = Vec::new();
        walk_py_node(tree.root_node(), text.as_bytes(), rel_path, &mut scope, &mut irf, &mut tables);
    }
    let mut tv: Vec<String> = tables.into_iter().collect();
    tv.sort();
    irf.tables = tv;
    irf
}

// ---------------------------------------------------------------------------
// Tree-sitter Rust AST Extractor (covers native Rust modules and workspace crates)
// ---------------------------------------------------------------------------
fn collect_rust_calls(node: Node, src: &[u8], seen: &mut FxHashSet<String>, out: &mut Vec<String>) {
    if out.len() >= 48 {
        return;
    }
    if node.kind() == "call_expression" {
        if let Some(f) = node.child_by_field_name("function") {
            let txt = node_text(f, src).trim().replace("::", ".");
            if !txt.is_empty() && txt.len() <= 64 {
                let leaf = txt.rsplit('.').next().unwrap_or(&txt);
                if leaf.len() >= 2 && !is_keyword_call(leaf) && seen.insert(txt.clone()) {
                    out.push(txt);
                }
            }
        }
    }
    let mut cur = node.walk();
    for ch in node.children(&mut cur) {
        if ch.kind() == "function_item" {
            continue;
        }
        collect_rust_calls(ch, src, seen, out);
    }
}

fn collect_rust_use_leaves(
    node: Node,
    src: &[u8],
    prefix: &[String],
    out: &mut Vec<(Vec<String>, Option<String>)>,
) {
    match node.kind() {
        "identifier" | "crate" | "self" | "super" => {
            let mut segs = prefix.to_vec();
            let t = node_text(node, src).trim().to_string();
            if !t.is_empty() {
                segs.push(t);
            }
            out.push((segs, None));
        }
        "scoped_identifier" => {
            let raw = node_text(node, src);
            let mut segs = prefix.to_vec();
            for p in raw.split("::") {
                let t = p.trim();
                if !t.is_empty() {
                    segs.push(t.to_string());
                }
            }
            out.push((segs, None));
        }
        "use_as_clause" => {
            let alias = node
                .child_by_field_name("alias")
                .map(|n| node_text(n, src).trim().to_string());
            if let Some(path_n) = node.child_by_field_name("path") {
                let mut tmp = Vec::new();
                collect_rust_use_leaves(path_n, src, prefix, &mut tmp);
                for (segs, _) in tmp {
                    out.push((segs, alias.clone()));
                }
            }
        }
        "scoped_use_list" => {
            let mut segs = prefix.to_vec();
            if let Some(path_n) = node.child_by_field_name("path") {
                for p in node_text(path_n, src).split("::") {
                    let t = p.trim();
                    if !t.is_empty() {
                        segs.push(t.to_string());
                    }
                }
            }
            if let Some(list_n) = node.child_by_field_name("list") {
                collect_rust_use_leaves(list_n, src, &segs, out);
            }
        }
        "use_list" => {
            let mut cur = node.walk();
            for ch in node.named_children(&mut cur) {
                collect_rust_use_leaves(ch, src, prefix, out);
            }
        }
        "use_wildcard" => {
            let mut segs = prefix.to_vec();
            let mut cur = node.walk();
            for ch in node.named_children(&mut cur) {
                for p in node_text(ch, src).split("::") {
                    let t = p.trim();
                    if !t.is_empty() {
                        segs.push(t.to_string());
                    }
                }
            }
            segs.push("*".to_string());
            out.push((segs, None));
        }
        _ => {}
    }
}

fn extract_rust_use(ch: Node, src: &[u8], irf: &mut FileIR) {
    let Some(arg) = ch.child_by_field_name("argument") else {
        return;
    };
    let mut leaves = Vec::new();
    collect_rust_use_leaves(arg, src, &[], &mut leaves);
    let mut seen: FxHashSet<String> = irf.imports.iter().cloned().collect();
    for (segs, alias) in leaves {
        if segs.is_empty() {
            continue;
        }
        let is_local = matches!(segs[0].as_str(), "crate" | "super" | "self");
        let clean: Vec<&str> = segs
            .iter()
            .map(|s| s.as_str())
            .filter(|s| !matches!(*s, "crate" | "super" | "self"))
            .collect();
        if clean.is_empty() {
            continue;
        }
        let (mod_path, sym_name) = if clean.len() == 1 {
            (clean[0].to_string(), clean[0].to_string())
        } else {
            let last = *clean.last().unwrap();
            let mod_segs = &clean[..clean.len() - 1];
            if last == "*" {
                (mod_segs.join("/"), String::new())
            } else {
                (mod_segs.join("/"), last.to_string())
            }
        };
        if is_local || !matches!(clean[0], "std" | "core" | "alloc") {
            let imp_key = if is_local {
                format!("./{}", mod_path)
            } else {
                mod_path.clone()
            };
            if seen.insert(imp_key.clone()) {
                irf.imports.push(imp_key.clone());
            }
            let bind = alias.unwrap_or(sym_name);
            if !bind.is_empty() && bind != "*" {
                irf.import_aliases.insert(bind, imp_key);
            }
        }
    }
}

fn walk_rust_node(
    node: Node,
    src: &[u8],
    lines: &[&str],
    rel_path: &str,
    cur_impl: Option<&str>,
    irf: &mut FileIR,
) {
    let mut cur = node.walk();
    for ch in node.named_children(&mut cur) {
        match ch.kind() {
            "use_declaration" => {
                extract_rust_use(ch, src, irf);
            }
            "struct_item" | "enum_item" | "trait_item" => {
                if let Some(n) = ch.child_by_field_name("name") {
                    let tname = node_text(n, src).to_string();
                    let row = ch.start_position().row;
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: tname.clone(),
                        kind: "cls",
                        name: tname,
                        cls_name: String::new(),
                        rel_path: rel_path.to_string(),
                        start_line: row + 1,
                        end_line: ch.end_position().row + 1,
                        args: String::new(),
                        summary: leading_comment(lines, row),
                        route_key: None,
                        sql_ops: Vec::new(),
                        raw_calls: Vec::new(),
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                }
            }
            "impl_item" => {
                let ty = ch
                    .child_by_field_name("type")
                    .map(|n| node_text(n, src).split('<').next().unwrap_or("").trim().to_string())
                    .unwrap_or_default();
                if let Some(body) = ch.child_by_field_name("body") {
                    let scope = if ty.is_empty() { None } else { Some(ty.as_str()) };
                    walk_rust_node(body, src, lines, rel_path, scope, irf);
                }
            }
            "function_item" => {
                if let Some(n) = ch.child_by_field_name("name") {
                    let fname = node_text(n, src).to_string();
                    let cls_s = cur_impl.unwrap_or("").to_string();
                    let lkey = if cls_s.is_empty() {
                        fname.clone()
                    } else {
                        format!("{}.{}", cls_s, fname)
                    };
                    let args = ch
                        .child_by_field_name("parameters")
                        .map(|p| clean_args(node_text(p, src)))
                        .unwrap_or_default();
                    let mut calls = Vec::new();
                    let mut seen = FxHashSet::default();
                    if let Some(body) = ch.child_by_field_name("body") {
                        collect_rust_calls(body, src, &mut seen, &mut calls);
                    }
                    let row = ch.start_position().row;
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: lkey,
                        kind: "fn",
                        name: fname,
                        cls_name: cls_s,
                        rel_path: rel_path.to_string(),
                        start_line: row + 1,
                        end_line: ch.end_position().row + 1,
                        args,
                        summary: leading_comment(lines, row),
                        route_key: None,
                        sql_ops: Vec::new(),
                        raw_calls: calls,
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                }
            }
            "mod_item" => {
                if let Some(body) = ch.child_by_field_name("body") {
                    walk_rust_node(body, src, lines, rel_path, cur_impl, irf);
                }
            }
            _ => {}
        }
    }
}

pub fn extract_rust_ts(
    rel_path: &str,
    text: &str,
    raw_bytes: u64,
    mtime_ns: u128,
    parser: &mut Parser,
) -> FileIR {
    let lines: Vec<&str> = text.lines().collect();
    let mut irf = FileIR {
        rel_path: rel_path.to_string(),
        mod_key: String::new(),
        lang: "rust",
        namespace_name: String::new(),
        line_count: lines.len(),
        raw_bytes,
        mtime_ns,
        file_summary: String::new(),
        imports: Vec::new(),
        import_aliases: FxHashMap::default(),
        symbols: Vec::new(),
        tables: Vec::new(),
    };
    let _ = parser.set_language(&tree_sitter_rust::LANGUAGE.into());
    if let Some(tree) = parser.parse(text, None) {
        walk_rust_node(tree.root_node(), text.as_bytes(), &lines, rel_path, None, &mut irf);
    }
    irf
}

// ---------------------------------------------------------------------------
// Blood + SQL/Prisma + Generic Lexical Fallback
// ---------------------------------------------------------------------------
fn extract_calls_lexical(lines: &[&str], start_idx: usize, end_idx: usize) -> Vec<String> {
    let mut seen = FxHashSet::default();
    let mut out = Vec::new();
    let hi = end_idx.min(lines.len());
    for ln in &lines[start_idx.min(hi)..hi] {
        let bytes = ln.as_bytes();
        let n = bytes.len();
        let mut i = 0;
        let mut quote: u8 = 0;
        while i < n {
            let b = bytes[i];
            if quote != 0 {
                if b == b'\\' && i + 1 < n {
                    i += 2;
                    continue;
                }
                if b == quote {
                    quote = 0;
                }
                i += 1;
                continue;
            }
            if b == b'"' || b == b'\'' {
                quote = b;
                i += 1;
                continue;
            }
            if b == b'/' && i + 1 < n && bytes[i + 1] == b'/' {
                break;
            }
            if b.is_ascii_alphabetic() || b == b'_' {
                let s0 = i;
                i += 1;
                while i < n && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_' || bytes[i] == b'.') {
                    i += 1;
                }
                let mut j = i;
                while j < n && (bytes[j] == b' ' || bytes[j] == b'\t') {
                    j += 1;
                }
                if j < n && bytes[j] == b'(' {
                    let tok = &ln[s0..i];
                    if tok.len() >= 2 && tok.len() <= 64 && !tok.ends_with('.') {
                        let leaf = tok.rsplit('.').next().unwrap_or(tok);
                        if leaf.len() >= 2 && !is_keyword_call(leaf) && seen.insert(tok.to_string()) {
                            out.push(tok.to_string());
                            if out.len() >= 48 {
                                return out;
                            }
                        }
                    }
                }
                continue;
            }
            i += 1;
        }
    }
    out
}

fn find_brace_end(lines: &[&str], start_idx: usize) -> usize {
    let mut depth: i32 = 0;
    let mut opened = false;
    for (i, ln) in lines.iter().enumerate().skip(start_idx) {
        let bytes = ln.as_bytes();
        let mut j = 0;
        let mut quote: u8 = 0;
        while j < bytes.len() {
            let b = bytes[j];
            if quote != 0 {
                if b == b'\\' && j + 1 < bytes.len() {
                    j += 2;
                    continue;
                }
                if b == quote {
                    quote = 0;
                }
                j += 1;
                continue;
            }
            if b == b'/' && j + 1 < bytes.len() && bytes[j + 1] == b'/' {
                break;
            }
            if b == b'"' {
                quote = b;
                j += 1;
                continue;
            }
            if b == b'{' {
                depth += 1;
                opened = true;
            } else if b == b'}' {
                depth -= 1;
            }
            j += 1;
        }
        if opened && depth <= 0 {
            return i + 1;
        }
    }
    (start_idx + 1).min(lines.len())
}

fn find_blood_body_start(lines: &[&str], start_idx: usize) -> (usize, bool) {
    let limit = (start_idx + 12).min(lines.len());
    let mut pdepth: i32 = 0;
    let mut saw_paren = false;
    let mut in_clause = false;
    let mut prev_word = String::new();
    for (i, ln) in lines.iter().enumerate().take(limit).skip(start_idx) {
        let bytes = ln.as_bytes();
        let mut j = 0;
        while j < bytes.len() {
            let b = bytes[j];
            if b == b'/' && j + 1 < bytes.len() && bytes[j + 1] == b'/' {
                break;
            }
            if b == b'(' {
                pdepth += 1;
                saw_paren = true;
            } else if b == b')' {
                pdepth -= 1;
            } else if saw_paren && pdepth == 0 {
                if b.is_ascii_alphabetic() || b == b'_' {
                    let s0 = j;
                    j += 1;
                    while j < bytes.len() && (bytes[j].is_ascii_alphanumeric() || bytes[j] == b'_') {
                        j += 1;
                    }
                    prev_word = ln[s0..j].to_string();
                    continue;
                }
                if b == b'{' {
                    if matches!(prev_word.as_str(), "needs" | "fails" | "from" | "ensures" | "requires") {
                        in_clause = true;
                        prev_word.clear();
                    } else if !in_clause {
                        return (i, true);
                    }
                } else if b == b'}' && in_clause {
                    in_clause = false;
                } else if b == b'=' && !in_clause && bytes.get(j + 1) != Some(&b'>') {
                    return (i, false);
                }
            }
            j += 1;
        }
    }
    (start_idx, false)
}

fn read_ident(s: &str, allow_dots: bool) -> &str {
    let s = s.trim_start();
    let end = s
        .bytes()
        .take_while(|&b| b.is_ascii_alphanumeric() || b == b'_' || (allow_dots && b == b'.'))
        .count();
    &s[..end]
}

fn extract_blood_lexical(rel_path: &str, text: &str, raw_bytes: u64, mtime_ns: u128) -> FileIR {
    let lines: Vec<&str> = text.lines().collect();
    let mut irf = FileIR {
        rel_path: rel_path.to_string(),
        mod_key: String::new(),
        lang: "blood",
        namespace_name: String::new(),
        line_count: lines.len(),
        raw_bytes,
        mtime_ns,
        file_summary: String::new(),
        imports: Vec::new(),
        import_aliases: FxHashMap::default(),
        symbols: Vec::new(),
        tables: Vec::new(),
    };
    let mut cur_scope = String::new();
    let mut cur_scope_end = 0usize;

    for (i, raw) in lines.iter().enumerate() {
        let lineno = i + 1;
        if !cur_scope.is_empty() && lineno > cur_scope_end {
            cur_scope.clear();
        }
        let t = raw.trim();
        if t.is_empty() || t.starts_with("//") || t.starts_with('@') {
            continue;
        }
        if let Some(rest) = t.strip_prefix("namespace ") {
            let ns = read_ident(rest, true);
            if !ns.is_empty() && irf.namespace_name.is_empty() {
                irf.namespace_name = ns.to_string();
            }
            continue;
        }
        let mut s = t;
        for kw in ["pub ", "priv ", "linear ", "shareable ", "extern "] {
            if let Some(r) = s.strip_prefix(kw) {
                s = r.trim_start();
            }
        }
        for (kw, is_cont) in [
            ("struct ", false),
            ("enum ", false),
            ("service ", true),
            ("layer ", true),
            ("trait ", true),
            ("bundle ", false),
        ] {
            if let Some(rest) = s.strip_prefix(kw) {
                let tname = read_ident(rest, true);
                if !tname.is_empty() {
                    let end_ln = find_brace_end(&lines, i);
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: tname.to_string(),
                        kind: "cls",
                        name: tname.to_string(),
                        cls_name: String::new(),
                        rel_path: rel_path.to_string(),
                        start_line: lineno,
                        end_line: end_ln,
                        args: String::new(),
                        summary: leading_comment(&lines, i),
                        route_key: None,
                        sql_ops: Vec::new(),
                        raw_calls: Vec::new(),
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                    if is_cont {
                        cur_scope = tname.to_string();
                        cur_scope_end = end_ln;
                    }
                }
                break;
            }
        }
        if let Some(rest) = s.strip_prefix("fn ") {
            let raw_name = read_ident(rest, true);
            if !raw_name.is_empty() {
                let (bstart, has_brace) = find_blood_body_start(&lines, i);
                let end_ln = if has_brace {
                    find_brace_end(&lines, bstart)
                } else {
                    bstart + 1
                };
                let (cls_n, bare) = if let Some((c, b)) = raw_name.rsplit_once('.') {
                    (c.to_string(), b.to_string())
                } else {
                    (cur_scope.clone(), raw_name.to_string())
                };
                let lkey = if cls_n.is_empty() {
                    bare.clone()
                } else {
                    format!("{}.{}", cls_n, bare)
                };
                let calls = extract_calls_lexical(&lines, bstart, end_ln);
                irf.symbols.push(Symbol {
                    sym_id: String::new(),
                    local_key: lkey,
                    kind: "fn",
                    name: bare,
                    cls_name: cls_n,
                    rel_path: rel_path.to_string(),
                    start_line: lineno,
                    end_line: end_ln,
                    args: String::new(),
                    summary: leading_comment(&lines, i),
                    route_key: None,
                    sql_ops: Vec::new(),
                    raw_calls: calls,
                    callers: Vec::new(),
                    callees: Vec::new(),
                });
            }
        } else if let Some(rest) = s.strip_prefix("test \"") {
            let label = rest.split('"').next().unwrap_or("test");
            let end_ln = find_brace_end(&lines, i);
            let calls = extract_calls_lexical(&lines, i + 1, end_ln);
            irf.symbols.push(Symbol {
                sym_id: String::new(),
                local_key: format!("test:{}", truncate_str(label, 40)),
                kind: "fn",
                name: truncate_str(label, 40),
                cls_name: String::new(),
                rel_path: rel_path.to_string(),
                start_line: lineno,
                end_line: end_ln,
                args: String::new(),
                summary: String::new(),
                route_key: None,
                sql_ops: Vec::new(),
                raw_calls: calls,
                callers: Vec::new(),
                callees: Vec::new(),
            });
        }
    }
    irf
}

fn extract_other_lexical(
    rel_path: &str,
    lang: &'static str,
    text: &str,
    raw_bytes: u64,
    mtime_ns: u128,
) -> FileIR {
    let lines: Vec<&str> = text.lines().collect();
    let mut irf = FileIR {
        rel_path: rel_path.to_string(),
        mod_key: String::new(),
        lang,
        namespace_name: String::new(),
        line_count: lines.len(),
        raw_bytes,
        mtime_ns,
        file_summary: String::new(),
        imports: Vec::new(),
        import_aliases: FxHashMap::default(),
        symbols: Vec::new(),
        tables: Vec::new(),
    };
    if lang == "sql" || lang == "prisma" {
        let mut ops = Vec::new();
        let mut tables = FxHashSet::default();
        extract_sql_ops(text, &mut ops, &mut tables);
        let mut tv: Vec<String> = tables.into_iter().collect();
        tv.sort();
        irf.tables = tv;
        return irf;
    }
    for (i, raw) in lines.iter().enumerate() {
        let t = raw.trim();
        if t.is_empty() || t.starts_with("//") || t.starts_with('#') || t.starts_with("--") {
            continue;
        }
        let lineno = i + 1;
        if lang == "powershell" || lang == "shell" {
            if let Some(rest) = t.strip_prefix("function ") {
                let fname = read_ident(rest, false);
                if !fname.is_empty() {
                    let end_ln = find_brace_end(&lines, i);
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: fname.to_string(),
                        kind: "fn",
                        name: fname.to_string(),
                        cls_name: String::new(),
                        rel_path: rel_path.to_string(),
                        start_line: lineno,
                        end_line: end_ln,
                        args: String::new(),
                        summary: leading_comment(&lines, i),
                        route_key: None,
                        sql_ops: Vec::new(),
                        raw_calls: Vec::new(),
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                }
            }
        } else if t.contains('(') && t.contains('{') {
            if let Some(lp) = t.find('(') {
                let before = t[..lp].trim_end();
                let fname = before
                    .rsplit(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                    .next()
                    .unwrap_or("");
                if !fname.is_empty() && !is_keyword_call(fname) {
                    let end_ln = find_brace_end(&lines, i);
                    irf.symbols.push(Symbol {
                        sym_id: String::new(),
                        local_key: fname.to_string(),
                        kind: "fn",
                        name: fname.to_string(),
                        cls_name: String::new(),
                        rel_path: rel_path.to_string(),
                        start_line: lineno,
                        end_line: end_ln,
                        args: String::new(),
                        summary: leading_comment(&lines, i),
                        route_key: None,
                        sql_ops: Vec::new(),
                        raw_calls: extract_calls_lexical(&lines, i + 1, end_ln),
                        callers: Vec::new(),
                        callees: Vec::new(),
                    });
                }
            }
        }
    }
    irf
}

// ---------------------------------------------------------------------------
// Dedicated Luau / Lua Full-File Token-Stream Scanner (Roblox services, `[=*=[`, backticks, multiline `if`)
// ---------------------------------------------------------------------------
#[derive(Clone, Copy, PartialEq, Eq)]
enum LuaTokKind {
    Ident,
    Str,
    Sym,
}

struct LuaTok {
    kind: LuaTokKind,
    text: String,
    line: usize,
}

/// Check for Lua long-bracket opener `[=*=[` at `bytes[pos..]`, returning `Some((eq_count, total_open_len))`.
fn match_lua_long_open(bytes: &[u8], pos: usize) -> Option<(usize, usize)> {
    if pos >= bytes.len() || bytes[pos] != b'[' {
        return None;
    }
    let mut j = pos + 1;
    while j < bytes.len() && bytes[j] == b'=' {
        j += 1;
    }
    if j < bytes.len() && bytes[j] == b'[' {
        Some((j - pos - 1, j - pos + 1))
    } else {
        None
    }
}

/// Advance past matching Lua long-bracket closer `]=*]` with `eq_count` equals signs, updating `line`.
fn skip_lua_long_body(bytes: &[u8], mut i: usize, eq_count: usize, line: &mut usize) -> usize {
    let n = bytes.len();
    while i < n {
        if bytes[i] == b'\n' {
            *line += 1;
            i += 1;
            continue;
        }
        if bytes[i] == b']' {
            let mut j = i + 1;
            let mut eq = 0usize;
            while j < n && bytes[j] == b'=' && eq < eq_count {
                j += 1;
                eq += 1;
            }
            if eq == eq_count && j < n && bytes[j] == b']' {
                return j + 1;
            }
        }
        i += 1;
    }
    n
}

/// Continuous full-file Luau/Lua tokenizer: preserves `prev_tok` across newlines, strips `--[=*=[` comments,
/// quoted strings, and Luau interpolated backtick strings `` `...{expr}...` `` accurately.
fn tokenize_lua_full(text: &str) -> Vec<LuaTok> {
    let bytes = text.as_bytes();
    let n = bytes.len();
    let mut toks: Vec<LuaTok> = Vec::with_capacity((n / 8).min(8192));
    let mut i = 0usize;
    let mut line = 1usize;

    while i < n {
        let b = bytes[i];
        if b == b'\n' {
            line += 1;
            i += 1;
            continue;
        }
        if b == b' ' || b == b'\t' || b == b'\r' || b == 0x0c {
            i += 1;
            continue;
        }
        if b == b'-' && i + 1 < n && bytes[i + 1] == b'-' {
            i += 2;
            if let Some((eqs, open_len)) = match_lua_long_open(bytes, i) {
                i = skip_lua_long_body(bytes, i + open_len, eqs, &mut line);
            } else {
                while i < n && bytes[i] != b'\n' {
                    i += 1;
                }
            }
            continue;
        }
        if b == b'[' {
            if let Some((eqs, open_len)) = match_lua_long_open(bytes, i) {
                let start_line = line;
                i = skip_lua_long_body(bytes, i + open_len, eqs, &mut line);
                toks.push(LuaTok {
                    kind: LuaTokKind::Str,
                    text: String::new(),
                    line: start_line,
                });
                continue;
            }
        }
        if b == b'"' || b == b'\'' {
            let q = b;
            let start_line = line;
            i += 1;
            let body_start = i;
            let mut has_escape = false;
            while i < n {
                let c = bytes[i];
                if c == b'\\' && i + 1 < n {
                    has_escape = true;
                    if bytes[i + 1] == b'\n' {
                        line += 1;
                    }
                    i += 2;
                    continue;
                }
                if c == b'\n' {
                    line += 1;
                    i += 1;
                    break;
                }
                if c == q {
                    let body = if !has_escape && i.saturating_sub(body_start) <= 128 {
                        String::from_utf8_lossy(&bytes[body_start..i]).into_owned()
                    } else {
                        String::new()
                    };
                    toks.push(LuaTok {
                        kind: LuaTokKind::Str,
                        text: body,
                        line: start_line,
                    });
                    i += 1;
                    break;
                }
                i += 1;
            }
            continue;
        }
        if b == b'`' {
            let start_line = line;
            i += 1;
            let mut interp_depth = 0usize;
            while i < n {
                let c = bytes[i];
                if c == b'\\' && i + 1 < n {
                    if bytes[i + 1] == b'\n' {
                        line += 1;
                    }
                    i += 2;
                    continue;
                }
                if c == b'\n' {
                    line += 1;
                    i += 1;
                    continue;
                }
                if c == b'{' {
                    interp_depth += 1;
                    i += 1;
                    continue;
                }
                if c == b'}' && interp_depth > 0 {
                    interp_depth -= 1;
                    i += 1;
                    continue;
                }
                if c == b'`' && interp_depth == 0 {
                    i += 1;
                    break;
                }
                i += 1;
            }
            toks.push(LuaTok {
                kind: LuaTokKind::Str,
                text: String::new(),
                line: start_line,
            });
            continue;
        }
        if b.is_ascii_alphabetic() || b == b'_' {
            let start = i;
            i += 1;
            while i < n && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                i += 1;
            }
            toks.push(LuaTok {
                kind: LuaTokKind::Ident,
                text: String::from_utf8_lossy(&bytes[start..i]).into_owned(),
                line,
            });
            continue;
        }
        if b.is_ascii_digit() {
            while i < n
                && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_' || bytes[i] == b'.')
            {
                i += 1;
            }
            toks.push(LuaTok {
                kind: LuaTokKind::Sym,
                text: "0".to_string(),
                line,
            });
            continue;
        }
        if i + 1 < n {
            let pair = [b, bytes[i + 1]];
            if matches!(
                &pair,
                b".." | b"->" | b"==" | b"~=" | b"<=" | b">=" | b"//" | b"::" | b"+=" | b"-=" | b"*=" | b"/="
            ) {
                toks.push(LuaTok {
                    kind: LuaTokKind::Sym,
                    text: String::from_utf8_lossy(&pair).into_owned(),
                    line,
                });
                i += 2;
                continue;
            }
        }
        if b.is_ascii() {
            toks.push(LuaTok {
                kind: LuaTokKind::Sym,
                text: (b as char).to_string(),
                line,
            });
            i += 1;
        } else if let Some(ch) = text[i..].chars().next() {
            i += ch.len_utf8();
        } else {
            break;
        }
    }
    toks
}

fn is_lua_value_expecting_prev(tok: Option<&LuaTok>) -> bool {
    let Some(t) = tok else { return false };
    matches!(
        t.text.as_str(),
        "=" | "+=" | "-=" | "*=" | "/=" | "return" | "(" | "[" | "{" | "," | "elseif" | "then"
            | "else" | ":" | "->" | ".." | "+" | "-" | "*" | "/" | "//" | "%" | "^"
            | "==" | "~=" | "<" | "<=" | ">" | ">=" | "and" | "or" | "not"
    )
}

fn is_lua_stdlib_call(raw_call: &str) -> bool {
    if let Some((prefix, leaf)) = raw_call.split_once('.') {
        if matches!(
            prefix,
            "math" | "table" | "string" | "task" | "os" | "coroutine" | "bit32"
                | "buffer" | "utf8" | "debug" | "UDim2" | "UDim" | "Vector3" | "Vector2"
                | "CFrame" | "Color3" | "BrickColor" | "Instance" | "Random"
                | "TweenInfo" | "NumberSequence" | "ColorSequence" | "NumberRange"
                | "Rect" | "Region3" | "RaycastParams" | "OverlapParams" | "Enum" | "game"
                | "workspace" | "DateTime" | "PhysicalProperties" | "Font" | "Content"
        ) {
            return true;
        }
        let last = raw_call.rsplit('.').next().unwrap_or(leaf);
        if matches!(
            last,
            "WaitForChild" | "FindFirstChild" | "FindFirstChildOfClass" | "FindFirstChildWhichIsA"
                | "GetService" | "GetChildren" | "GetDescendants" | "GetAttribute" | "SetAttribute"
                | "GetAttributes" | "IsA" | "IsDescendantOf" | "Destroy" | "Clone"
                | "Connect" | "Once" | "Disconnect" | "Wait" | "fromScale" | "fromOffset"
                | "fromRGB" | "fromHSV" | "fromHex" | "NextNumber" | "NextInteger"
                | "PivotTo" | "GetPivot" | "MoveTo" | "Play" | "Cancel" | "Pause"
        ) {
            return true;
        }
    }
    matches!(
        raw_call,
        "tonumber" | "tostring" | "pairs" | "ipairs" | "next" | "pcall" | "xpcall"
            | "typeof" | "type" | "select" | "unpack" | "rawget" | "rawset" | "rawequal"
            | "setmetatable" | "getmetatable" | "require" | "print" | "warn" | "error"
            | "assert" | "tick" | "time" | "wait" | "delay" | "spawn" | "newproxy"
            | "if" | "elseif" | "for" | "while" | "repeat" | "until" | "function" | "return" | "local"
    )
}

fn parse_lua_require_tokens(toks: &[LuaTok], open_paren: usize) -> (String, usize) {
    let mut depth = 0i32;
    let mut end_idx = open_paren;
    let mut last_child_str = String::new();
    let mut first_str = String::new();
    let mut last_ident = String::new();
    let mut j = open_paren;
    while j < toks.len() {
        let t = &toks[j];
        if t.text == "(" {
            depth += 1;
        } else if t.text == ")" {
            depth -= 1;
            end_idx = j;
            if depth <= 0 {
                break;
            }
        } else if t.kind == LuaTokKind::Str && !t.text.is_empty() {
            if first_str.is_empty() {
                first_str = t.text.clone();
            }
            if j >= 2
                && toks[j - 1].text == "("
                && matches!(toks[j - 2].text.as_str(), "WaitForChild" | "FindFirstChild")
            {
                last_child_str = t.text.clone();
            }
        } else if t.kind == LuaTokKind::Ident
            && !matches!(
                t.text.as_str(),
                "script" | "Parent" | "game" | "require" | "WaitForChild" | "FindFirstChild" | "GetService"
            )
        {
            last_ident = t.text.clone();
        }
        j += 1;
    }
    let target = if !last_child_str.is_empty() {
        last_child_str
    } else if !first_str.is_empty() {
        first_str
    } else {
        last_ident
    };
    (target, end_idx)
}

fn skip_lua_parens(toks: &[LuaTok], open_paren: usize) -> (String, usize) {
    let mut depth = 0i32;
    let mut parts: Vec<&str> = Vec::new();
    let mut j = open_paren;
    while j < toks.len() {
        let t = &toks[j];
        if t.text == "(" {
            depth += 1;
            if depth > 1 {
                parts.push("(");
            }
        } else if t.text == ")" {
            depth -= 1;
            if depth <= 0 {
                return (clean_args(&parts.join(" ")), j);
            }
            parts.push(")");
        } else if depth >= 1 && parts.len() < 48 {
            parts.push(&t.text);
        }
        j += 1;
    }
    (clean_args(&parts.join(" ")), toks.len().saturating_sub(1))
}

fn skip_lua_generics(toks: &[LuaTok], mut j: usize) -> usize {
    if j < toks.len() && toks[j].text == "<" {
        let mut depth = 0i32;
        while j < toks.len() {
            if toks[j].text == "<" {
                depth += 1;
            } else if toks[j].text == ">" {
                depth -= 1;
                j += 1;
                if depth <= 0 {
                    break;
                }
                continue;
            }
            j += 1;
        }
    }
    j
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum LuaBlock {
    Func(Option<usize>),
    Control,
    LoopPendingDo,
    Repeat,
}

pub fn extract_lua_luau(
    rel_path: &str,
    lang: &'static str,
    text: &str,
    raw_bytes: u64,
    mtime_ns: u128,
) -> FileIR {
    let lines: Vec<&str> = text.lines().collect();
    let mut irf = FileIR {
        rel_path: rel_path.to_string(),
        mod_key: String::new(),
        lang,
        namespace_name: String::new(),
        line_count: lines.len(),
        raw_bytes,
        mtime_ns,
        file_summary: String::new(),
        imports: Vec::new(),
        import_aliases: FxHashMap::default(),
        symbols: Vec::new(),
        tables: Vec::new(),
    };

    let toks = tokenize_lua_full(text);
    let n = toks.len();
    let mut seen_imp: FxHashSet<String> = FxHashSet::default();
    let mut block_stack: Vec<LuaBlock> = Vec::new();
    let mut call_seen: Vec<FxHashSet<String>> = Vec::new();
    let mut i = 0usize;

    while i < n {
        let tok = &toks[i];
        let prev = if i > 0 { Some(&toks[i - 1]) } else { None };

        if tok.kind == LuaTokKind::Ident
            && matches!(tok.text.as_str(), "require" | "requireShared" | "requireService" | "requireModule")
            && i + 1 < n
            && toks[i + 1].text == "("
        {
            let alias = if i >= 2 && toks[i - 1].text == "=" && toks[i - 2].kind == LuaTokKind::Ident {
                Some(toks[i - 2].text.clone())
            } else {
                None
            };
            let (target, end_j) = parse_lua_require_tokens(&toks, i + 1);
            if !target.is_empty() {
                if let Some(al) = alias {
                    irf.import_aliases.insert(al, target.clone());
                }
                if seen_imp.insert(target.clone()) {
                    irf.imports.push(target);
                }
            }
            i = end_j + 1;
            continue;
        }
        if tok.kind == LuaTokKind::Ident
            && tok.text == "pcall"
            && i + 3 < n
            && toks[i + 1].text == "("
            && toks[i + 2].text == "require"
            && toks[i + 3].text == ","
        {
            let (target, end_j) = parse_lua_require_tokens(&toks, i + 1);
            if !target.is_empty() && seen_imp.insert(target.clone()) {
                irf.imports.push(target);
            }
            i = end_j + 1;
            continue;
        }

        if tok.kind == LuaTokKind::Ident {
            match tok.text.as_str() {
                "function" => {
                    let mut raw_name: Option<String> = None;
                    let mut j = i + 1;
                    if j < n && toks[j].kind == LuaTokKind::Ident {
                        let mut nm = toks[j].text.clone();
                        j += 1;
                        while j + 1 < n
                            && (toks[j].text == "." || toks[j].text == ":")
                            && toks[j + 1].kind == LuaTokKind::Ident
                        {
                            nm.push_str(&toks[j].text);
                            nm.push_str(&toks[j + 1].text);
                            j += 2;
                        }
                        raw_name = Some(nm);
                    } else if i >= 2 && toks[i - 1].text == "=" && toks[i - 2].kind == LuaTokKind::Ident {
                        let mut k = i - 2;
                        let mut parts = vec![toks[k].text.as_str()];
                        while k >= 2
                            && (toks[k - 1].text == "." || toks[k - 1].text == ":")
                            && toks[k - 2].kind == LuaTokKind::Ident
                        {
                            parts.push(toks[k - 1].text.as_str());
                            parts.push(toks[k - 2].text.as_str());
                            k -= 2;
                        }
                        parts.reverse();
                        raw_name = Some(parts.concat());
                    }
                    j = skip_lua_generics(&toks, j);
                    let (fargs, sig_end_idx) = if j < n && toks[j].text == "(" {
                        skip_lua_parens(&toks, j)
                    } else {
                        (String::new(), j.saturating_sub(1))
                    };
                    if let Some(rn) = raw_name {
                        let (cls_n, fn_n, local_k) = if let Some((c, f)) = rn.rsplit_once(':') {
                            (c.to_string(), f.to_string(), format!("{}.{}", c, f))
                        } else if let Some((c, f)) = rn.rsplit_once('.') {
                            (c.to_string(), f.to_string(), format!("{}.{}", c, f))
                        } else {
                            (String::new(), rn.clone(), rn)
                        };
                        let sym_idx = irf.symbols.len();
                        let start_line = tok.line;
                        let lead_idx = start_line.saturating_sub(1);
                        irf.symbols.push(Symbol {
                            sym_id: String::new(),
                            local_key: local_k,
                            kind: "fn",
                            name: fn_n,
                            cls_name: cls_n,
                            rel_path: rel_path.to_string(),
                            start_line,
                            end_line: start_line,
                            args: fargs,
                            summary: leading_comment(&lines, lead_idx),
                            route_key: None,
                            sql_ops: Vec::new(),
                            raw_calls: Vec::new(),
                            callers: Vec::new(),
                            callees: Vec::new(),
                        });
                        call_seen.push(FxHashSet::default());
                        block_stack.push(LuaBlock::Func(Some(sym_idx)));
                    } else {
                        block_stack.push(LuaBlock::Func(None));
                    }
                    i = sig_end_idx + 1;
                    continue;
                }
                "if" => {
                    if !is_lua_value_expecting_prev(prev) {
                        block_stack.push(LuaBlock::Control);
                    }
                    i += 1;
                    continue;
                }
                "for" | "while" => {
                    block_stack.push(LuaBlock::LoopPendingDo);
                    i += 1;
                    continue;
                }
                "do" => {
                    if block_stack.last() == Some(&LuaBlock::LoopPendingDo) {
                        *block_stack.last_mut().unwrap() = LuaBlock::Control;
                    } else {
                        block_stack.push(LuaBlock::Control);
                    }
                    i += 1;
                    continue;
                }
                "repeat" => {
                    block_stack.push(LuaBlock::Repeat);
                    i += 1;
                    continue;
                }
                "until" => {
                    if let Some(pos) = block_stack.iter().rposition(|b| *b == LuaBlock::Repeat) {
                        block_stack.remove(pos);
                    }
                    i += 1;
                    continue;
                }
                "end" => {
                    if let Some(blk) = block_stack.pop() {
                        if let LuaBlock::Func(Some(sym_idx)) = blk {
                            irf.symbols[sym_idx].end_line = tok.line.max(irf.symbols[sym_idx].start_line);
                        }
                    }
                    i += 1;
                    continue;
                }
                _ => {}
            }

            if let Some(LuaBlock::Func(Some(active_sym))) =
                block_stack.iter().rev().find(|b| matches!(b, LuaBlock::Func(Some(_)))).copied()
            {
                if irf.symbols[active_sym].raw_calls.len() < 64 {
                    let mut j = i;
                    let mut chain = tok.text.clone();
                    let mut hops = 0usize;
                    while j + 2 < n
                        && hops < 2
                        && (toks[j + 1].text == "." || toks[j + 1].text == ":")
                        && toks[j + 2].kind == LuaTokKind::Ident
                    {
                        chain.push('.');
                        chain.push_str(&toks[j + 2].text);
                        j += 2;
                        hops += 1;
                    }
                    if j + 1 < n && toks[j + 1].text == "(" && chain.len() >= 2 && !is_lua_stdlib_call(&chain) {
                        let leaf = chain.rsplit('.').next().unwrap_or(&chain);
                        if leaf.len() >= 2 && !is_keyword_call(leaf) && call_seen[active_sym].insert(chain.clone()) {
                            irf.symbols[active_sym].raw_calls.push(chain);
                        }
                        i = j + 1;
                        continue;
                    }
                }
            }
        }
        i += 1;
    }

    let eof_line = lines.len().max(1);
    for blk in block_stack {
        if let LuaBlock::Func(Some(sym_idx)) = blk {
            if irf.symbols[sym_idx].end_line <= irf.symbols[sym_idx].start_line {
                irf.symbols[sym_idx].end_line = eof_line;
            }
        }
    }

    irf
}

pub fn parse_file_with_parser(d: &DiscoveredFile, parser: &mut Parser) -> Option<FileIR> {
    let bytes = fs::read(&d.full_path).ok()?;
    let check_n = bytes.len().min(512);
    if bytes[..check_n].contains(&0u8) {
        return None;
    }
    let text = String::from_utf8_lossy(&bytes);
    let irf = match d.lang {
        "python" => extract_python_ts(&d.rel_path, &text, d.len, d.mtime_ns, parser),
        "js" | "jsx" | "ts" | "tsx" => {
            extract_js_ts_ast(&d.rel_path, d.lang, &text, d.len, d.mtime_ns, parser)
        }
        "rust" => extract_rust_ts(&d.rel_path, &text, d.len, d.mtime_ns, parser),
        "lua" | "luau" => extract_lua_luau(&d.rel_path, d.lang, &text, d.len, d.mtime_ns),
        "blood" => extract_blood_lexical(&d.rel_path, &text, d.len, d.mtime_ns),
        _ => extract_other_lexical(&d.rel_path, d.lang, &text, d.len, d.mtime_ns),
    };
    Some(irf)
}

/// Adaptive Swarm-safe extraction:
/// - `<= 150` files to parse: single-threaded (0 rayon pool allocation, ~10-15 MB RSS!)
/// - `> 150` files to parse: bounded `rayon` pool (capped via global init to <= 4 threads!).
pub fn extract_files_adaptive(
    discovered: &[DiscoveredFile],
    file_cache: &mut FxHashMap<String, FileIR>,
) -> (Vec<FileIR>, bool) {
    let mut to_parse = Vec::new();
    let mut cached_hits = Vec::with_capacity(discovered.len());

    for d in discovered {
        if let Some(hit) = file_cache.get(&d.rel_path) {
            if hit.mtime_ns == d.mtime_ns && hit.raw_bytes == d.len {
                cached_hits.push(hit.clone());
                continue;
            }
        }
        to_parse.push(d);
    }

    let dirty = !to_parse.is_empty();
    let freshly_parsed: Vec<FileIR> = if to_parse.len() <= 150 {
        let mut parser = Parser::new();
        to_parse
            .iter()
            .filter_map(|d| parse_file_with_parser(d, &mut parser))
            .collect()
    } else {
        to_parse
            .par_iter()
            .map_init(Parser::new, |parser, d| parse_file_with_parser(d, parser))
            .flatten()
            .collect()
    };

    for f in &freshly_parsed {
        file_cache.insert(f.rel_path.clone(), f.clone());
    }

    cached_hits.extend(freshly_parsed);
    cached_hits.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));
    (cached_hits, dirty)
}
