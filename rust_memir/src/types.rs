use rustc_hash::FxHashMap;
use std::path::PathBuf;
use std::sync::Arc;

pub const MAX_FILE_BYTES: u64 = 524_288;
pub const DEFAULT_MAX_CHARS: usize = 8_800;
pub const INLINE_HARD_CAP: usize = 9_000;

pub fn intern_kind(s: &str) -> &'static str {
    match s {
        "cls" => "cls",
        _ => "fn",
    }
}

pub fn intern_lang(s: &str) -> &'static str {
    match s {
        "python" => "python",
        "js" => "js",
        "jsx" => "jsx",
        "ts" => "ts",
        "tsx" => "tsx",
        "luau" => "luau",
        "lua" => "lua",
        "go" => "go",
        "rust" => "rust",
        "blood" => "blood",
        "c" => "c",
        "cpp" => "cpp",
        "csharp" => "csharp",
        "java" => "java",
        "sql" => "sql",
        "prisma" => "prisma",
        "gdscript" => "gdscript",
        "shell" => "shell",
        "powershell" => "powershell",
        _ => "c",
    }
}

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct Symbol {
    pub sym_id: String,
    pub local_key: String,
    pub kind: &'static str, // "fn" | "cls"
    pub name: String,
    pub cls_name: String,
    pub rel_path: String,
    pub start_line: usize,
    pub end_line: usize,
    pub args: String,
    pub summary: String,
    pub route_key: Option<String>, // e.g. "POST:/api/problems"
    pub sql_ops: Vec<String>,      // e.g. "READ:problems", "WRITE:submissions"
    pub raw_calls: Vec<String>,
    pub callers: Vec<String>,
    pub callees: Vec<String>,
}

impl Symbol {
    pub fn hotness(&self) -> usize {
        self.callers.len() * 2 + self.callees.len() + if self.route_key.is_some() { 3 } else { 0 }
    }
}

#[derive(Clone, Debug)]
pub struct FileIR {
    pub rel_path: String,
    pub mod_key: String,
    pub lang: &'static str,
    pub namespace_name: String,
    pub line_count: usize,
    pub raw_bytes: u64,
    pub mtime_ns: u128,
    pub file_summary: String,
    pub imports: Vec<String>,
    pub import_aliases: FxHashMap<String, String>,
    pub symbols: Vec<Symbol>,
    pub tables: Vec<String>,
}

impl FileIR {
    pub fn hotness(&self) -> usize {
        self.symbols.iter().map(|s| s.hotness()).sum::<usize>() + self.tables.len()
    }
}

#[allow(dead_code)]
#[derive(Clone, Debug)]
pub struct ProjectIR {
    pub root: String,
    pub files: Vec<FileIR>,
    pub by_id: FxHashMap<String, (usize, usize)>,
    pub route_index: FxHashMap<String, Vec<(usize, usize)>>, // normalized route path -> route symbols
    pub doc_cfg_count: usize,
    pub total_raw_bytes: u64,
    pub total_symbols: usize,
    pub total_edges: usize,
}

#[derive(Clone, Debug)]
pub struct DiscoveredFile {
    pub full_path: PathBuf,
    pub rel_path: String,
    pub lang: &'static str,
    pub len: u64,
    pub mtime_ns: u128,
}

pub struct EngineCache {
    pub file_cache: FxHashMap<String, FileIR>,
    pub cached_root: String,
    pub cached_sig: u64,
    pub cached_doc: Option<Arc<ProjectIR>>,
    pub cached_map_cap: usize,
    pub cached_map_text: String,
    pub watched_files: Vec<(PathBuf, u64, u128)>,
    pub last_verified_ms: u128,
}

impl Default for EngineCache {
    fn default() -> Self {
        Self::new()
    }
}

impl EngineCache {
    pub fn new() -> Self {
        Self {
            file_cache: FxHashMap::default(),
            cached_root: String::new(),
            cached_sig: 0,
            cached_doc: None,
            cached_map_cap: 0,
            cached_map_text: String::new(),
            watched_files: Vec::new(),
            last_verified_ms: 0,
        }
    }

    #[allow(dead_code)]
    pub fn clear(&mut self) {
        self.file_cache.clear();
        self.cached_root.clear();
        self.cached_sig = 0;
        self.cached_doc = None;
        self.cached_map_cap = 0;
        self.cached_map_text.clear();
        self.watched_files.clear();
        self.last_verified_ms = 0;
    }
}
