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
    let mut sig: u64 = 14_695_981_039_346_656_037u64;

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

        sig = (sig ^ len).wrapping_mul(1_099_511_628_211u64);
        sig = (sig ^ (mtime_ns as u64)).wrapping_mul(1_099_511_628_211u64);

        out.push(DiscoveredFile {
            full_path: ent.into_path(),
            rel_path: rel,
            lang,
            len,
            mtime_ns,
        });
    }
    out.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));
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
            let txt = node_text(ch, src).trim().to_string();
            irf.imports.push(txt);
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
            "if_statement" | "try_statement" | "with_statement" | "block" => {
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
// Dedicated Luau / Lua Extractor (Roblox services, type annotations, require, end-blocks)
// ---------------------------------------------------------------------------
fn lua_regexes() -> &'static (Regex, Regex, Regex, Regex, Regex, Regex, Regex) {
    static RES: OnceLock<(Regex, Regex, Regex, Regex, Regex, Regex, Regex)> = OnceLock::new();
    RES.get_or_init(|| {
        (
            // 0: function Mod:Method(...) or local function foo(...)
            Regex::new(r"^\s*(?:local\s+)?function\s+([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)?)\s*(?:<[^>]*>)?\s*\(([^)]*)\)").unwrap(),
            // 1: Mod.Method = function(...) or local foo = function(...)
            Regex::new(r"^\s*(?:local\s+)?([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)?)\s*=\s*function\s*(?:<[^>]*>)?\s*\(([^)]*)\)").unwrap(),
            // 2: local Foo = require(...)
            Regex::new(r#"^\s*(?:local\s+)?([A-Za-z_]\w*)\s*=\s*require\(\s*([^\n]+)\)"#).unwrap(),
            // 3: bare require(...) or Roblox pcall(require, ...) / requireShared("...")
            Regex::new(r#"(?:pcall\(\s*require\s*,\s*|require(?:Shared|Service|Module)?\(\s*)([^\n]+)\)"#).unwrap(),
            // 4: WaitForChild("Name") / FindFirstChild("Name")
            Regex::new(r#"(?:WaitForChild|FindFirstChild)\(\s*["']([^"']+)["']\s*\)"#).unwrap(),
            // 5: block keywords & expression delimiters for `end` depth matching
            Regex::new(r"\b(?:function|if|elseif|then|else|for|while|do|repeat|until|end|return|and|or|not)\b|[=(),{}+*/;<>~]|\.\.").unwrap(),
            // 6: call sites (`foo(`, `Mod.Func(`, `obj:Method(`)
            Regex::new(r"\b([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*){0,2})\s*\(").unwrap(),
        )
    })
}

fn parse_lua_require_target(raw_expr: &str) -> String {
    let expr = raw_expr.trim();
    if expr.len() >= 2
        && ((expr.starts_with('"') && expr.ends_with('"'))
            || (expr.starts_with('\'') && expr.ends_with('\'')))
    {
        return expr[1..expr.len() - 1].trim().to_string();
    }
    let child_re = &lua_regexes().4;
    let mut last_child: Option<String> = None;
    for cap in child_re.captures_iter(expr) {
        if let Some(m) = cap.get(1) {
            last_child = Some(m.as_str().to_string());
        }
    }
    if let Some(ch) = last_child {
        return ch;
    }
    let cleaned: String = expr
        .chars()
        .filter(|c| !c.is_whitespace())
        .collect::<String>()
        .trim_end_matches(')')
        .to_string();
    cleaned
        .split(['.', ':', '/'])
        .filter(|p| !p.is_empty() && !matches!(*p, "script" | "Parent" | "game"))
        .last()
        .unwrap_or(expr)
        .to_string()
}

fn strip_lua_line_code(raw: &str, mut in_long_comment: bool, mut in_long_str: bool) -> (String, bool, bool) {
    let bytes = raw.as_bytes();
    let n = bytes.len();
    let mut out = String::with_capacity(n);
    let mut i = 0usize;
    let mut quote: u8 = 0;

    while i < n {
        if in_long_comment {
            if let Some(rel) = raw[i..].find("]]") {
                in_long_comment = false;
                i += rel + 2;
                out.push(' ');
                continue;
            } else {
                return (out, true, false);
            }
        }
        if in_long_str {
            if let Some(rel) = raw[i..].find("]]") {
                in_long_str = false;
                i += rel + 2;
                out.push(' ');
                continue;
            } else {
                return (out, false, true);
            }
        }
        let b = bytes[i];
        if quote != 0 {
            if b == b'\\' && i + 1 < n {
                i += 2;
                continue;
            }
            if b == quote {
                quote = 0;
                out.push(' ');
            }
            i += 1;
            continue;
        }
        if b == b'-' && i + 1 < n && bytes[i + 1] == b'-' {
            if i + 3 < n && bytes[i + 2] == b'[' && bytes[i + 3] == b'[' {
                in_long_comment = true;
                i += 4;
                continue;
            }
            break;
        }
        if b == b'[' && i + 1 < n && bytes[i + 1] == b'[' {
            in_long_str = true;
            i += 2;
            continue;
        }
        if b == b'"' || b == b'\'' || b == b'`' {
            quote = b;
            out.push(' ');
            i += 1;
            continue;
        }
        // Safe UTF-8 char copy
        if let Some(ch) = raw[i..].chars().next() {
            out.push(ch);
            i += ch.len_utf8();
        } else {
            break;
        }
    }
    (out, in_long_comment, in_long_str)
}

fn find_lua_func_end(lines: &[&str], start_idx: usize) -> usize {
    let tok_re = &lua_regexes().5;
    let mut depth: i32 = 0;
    let mut in_lc = false;
    let mut in_ls = false;
    let n = lines.len();
    let decl_indent = lines[start_idx]
        .bytes()
        .take_while(|&b| b == b' ' || b == b'\t')
        .count();

    for j in start_idx..n {
        let (clean, nlc, nls) = strip_lua_line_code(lines[j], in_lc, in_ls);
        in_lc = nlc;
        in_ls = nls;
        let trimmed = clean.trim();
        if trimmed.is_empty() {
            continue;
        }
        let scan_txt = if j == start_idx {
            if let Some(pos) = clean.find("function") {
                &clean[pos..]
            } else {
                clean.as_str()
            }
        } else {
            clean.as_str()
        };
        let mut prev_tok: Option<&str> = None;
        for m in tok_re.find_iter(scan_txt) {
            let tok = m.as_str();
            match tok {
                "function" | "do" | "repeat" => depth += 1,
                "until" => depth = (depth - 1).max(0),
                "if" => {
                    let is_stmt_prev = prev_tok.is_none()
                        || matches!(prev_tok, Some(";" | "do" | "then" | "else"));
                    if is_stmt_prev {
                        let s_l = scan_txt.trim_start();
                        if prev_tok.is_some()
                            || s_l.starts_with("if ")
                            || s_l.starts_with("if(")
                            || s_l == "if"
                        {
                            depth += 1;
                        }
                    }
                }
                "end" => {
                    depth -= 1;
                    if depth <= 0 {
                        return j + 1;
                    }
                }
                _ => {}
            }
            prev_tok = Some(tok);
        }
        if j > start_idx && depth == 1 {
            if trimmed == "end"
                || trimmed.starts_with("end ")
                || trimmed.starts_with("end)")
                || trimmed.starts_with("end,")
                || trimmed.starts_with("end;")
            {
                let ind_j = lines[j]
                    .bytes()
                    .take_while(|&b| b == b' ' || b == b'\t')
                    .count();
                if ind_j <= decl_indent {
                    return j + 1;
                }
            }
        }
    }
    n.min(start_idx + 120)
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

fn extract_lua_calls(lines: &[&str], start_idx: usize, end_line: usize) -> Vec<String> {
    let call_re = &lua_regexes().6;
    let mut out = Vec::new();
    let mut seen = FxHashSet::default();
    let hi = end_line.min(lines.len());
    let mut in_lc = false;
    let mut in_ls = false;

    for i in start_idx..hi {
        let (clean, nlc, nls) = strip_lua_line_code(lines[i], in_lc, in_ls);
        in_lc = nlc;
        in_ls = nls;
        if clean.trim().is_empty() {
            continue;
        }
        for cap in call_re.captures_iter(&clean) {
            let raw = cap.get(1).map(|m| m.as_str()).unwrap_or("");
            if raw.len() < 2 {
                continue;
            }
            let norm = raw.replace(':', ".");
            if is_lua_stdlib_call(&norm) {
                continue;
            }
            let leaf = norm.rsplit('.').next().unwrap_or(&norm);
            if leaf.len() < 2 || is_keyword_call(leaf) {
                continue;
            }
            if seen.insert(norm.clone()) {
                out.push(norm);
                if out.len() >= 64 {
                    return out;
                }
            }
        }
    }
    out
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

    let (fn_re, assign_fn_re, req_assign_re, req_re, _, _, _) = lua_regexes();
    let mut seen_imp: FxHashSet<String> = FxHashSet::default();

    for ln in &lines {
        if let Some(cap) = req_assign_re.captures(ln) {
            let al = cap.get(1).map(|m| m.as_str()).unwrap_or("").to_string();
            let raw_req = cap.get(2).map(|m| m.as_str()).unwrap_or("");
            let mod_tok = parse_lua_require_target(raw_req);
            if !mod_tok.is_empty() {
                if !al.is_empty() {
                    irf.import_aliases.insert(al, mod_tok.clone());
                }
                if seen_imp.insert(mod_tok.clone()) {
                    irf.imports.push(mod_tok);
                }
            }
        }
    }
    for cap in req_re.captures_iter(text) {
        let raw_req = cap.get(1).map(|m| m.as_str()).unwrap_or("");
        let mod_tok = parse_lua_require_target(raw_req);
        if !mod_tok.is_empty() && seen_imp.insert(mod_tok.clone()) {
            irf.imports.push(mod_tok);
        }
    }

    // Collect function declarations (stripping comments/strings first so `"Goku SSJ (Self)"` is never touched)
    let mut decls: Vec<(usize, usize, String, String)> = Vec::new();
    let mut in_lc = false;
    let mut in_ls = false;
    let n = lines.len();
    for idx in 0..n {
        let (clean, nlc, nls) = strip_lua_line_code(lines[idx], in_lc, in_ls);
        in_lc = nlc;
        in_ls = nls;
        if !clean.contains("function") || !clean.contains('(') {
            continue;
        }
        let mut sig_end = idx;
        let matched = fn_re.captures(&clean).or_else(|| assign_fn_re.captures(&clean));
        if let Some(cap) = matched {
            let rname = cap.get(1).map(|m| m.as_str()).unwrap_or("").to_string();
            let rargs = cap.get(2).map(|m| m.as_str()).unwrap_or("").to_string();
            if !rname.is_empty() {
                decls.push((idx, sig_end, rname, clean_args(&rargs)));
            }
        } else {
            // Multi-line Luau signature (e.g. annotated parameters across multiple lines)
            let mut joined = clean.clone();
            let mut j_lc = in_lc;
            let mut j_ls = in_ls;
            for k in (idx + 1)..n.min(idx + 12) {
                let (ck, klc, kls) = strip_lua_line_code(lines[k], j_lc, j_ls);
                j_lc = klc;
                j_ls = kls;
                joined.push(' ');
                joined.push_str(ck.trim());
                sig_end = k;
                if ck.contains(')') {
                    break;
                }
            }
            if let Some(cap) = fn_re.captures(&joined).or_else(|| assign_fn_re.captures(&joined)) {
                let rname = cap.get(1).map(|m| m.as_str()).unwrap_or("").to_string();
                let rargs = cap.get(2).map(|m| m.as_str()).unwrap_or("").to_string();
                if !rname.is_empty() {
                    decls.push((idx, sig_end, rname, clean_args(&rargs)));
                }
            }
        }
    }

    let mut active_fn_end: usize = 0;
    for (idx, sig_end, raw_name, fargs) in decls {
        let is_member = raw_name.contains(':') || raw_name.contains('.');
        if idx < active_fn_end && !is_member {
            continue;
        }
        let fend = find_lua_func_end(&lines, idx);
        if fend > active_fn_end {
            active_fn_end = fend;
        }
        let (cls_n, fn_n, local_k) = if let Some((c, f)) = raw_name.split_once(':') {
            (c.to_string(), f.to_string(), format!("{}.{}", c, f))
        } else if let Some((c, f)) = raw_name.split_once('.') {
            (c.to_string(), f.to_string(), format!("{}.{}", c, f))
        } else {
            (String::new(), raw_name.clone(), raw_name)
        };
        let calls = extract_lua_calls(&lines, (sig_end + 1).min(fend), fend);
        irf.symbols.push(Symbol {
            sym_id: String::new(),
            local_key: local_k,
            kind: "fn",
            name: fn_n,
            cls_name: cls_n,
            rel_path: rel_path.to_string(),
            start_line: idx + 1,
            end_line: fend,
            args: fargs,
            summary: leading_comment(&lines, idx),
            route_key: None,
            sql_ops: Vec::new(),
            raw_calls: calls,
            callers: Vec::new(),
            callees: Vec::new(),
        });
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
