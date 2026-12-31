use crate::types::{intern_kind, intern_lang, FileIR, Symbol};
use rustc_hash::FxHashMap;
use serde::{Deserialize, Serialize};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};

const CACHE_SCHEMA_VERSION: u32 = 4;

#[derive(Serialize, Deserialize)]
struct DiskSymbol {
    local_key: String,
    kind: String,
    name: String,
    cls_name: String,
    rel_path: String,
    start_line: usize,
    end_line: usize,
    args: String,
    summary: String,
    route_key: Option<String>,
    sql_ops: Vec<String>,
    raw_calls: Vec<String>,
}

#[derive(Serialize, Deserialize)]
struct DiskFileIR {
    rel_path: String,
    lang: String,
    namespace_name: String,
    line_count: usize,
    raw_bytes: u64,
    mtime_ns: u128,
    file_summary: String,
    imports: Vec<String>,
    import_aliases: Vec<(String, String)>,
    symbols: Vec<DiskSymbol>,
    tables: Vec<String>,
}

#[derive(Serialize, Deserialize)]
struct DiskCacheBlob {
    version: u32,
    files: Vec<DiskFileIR>,
}

fn fnv1a_64(bytes: &[u8]) -> u64 {
    let mut h: u64 = 14_695_981_039_346_656_037;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(1_099_511_628_211);
    }
    h
}

fn cache_dir() -> PathBuf {
    if let Ok(custom) = env::var("MEMIR_CACHE_DIR") {
        let t = custom.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    if let Ok(local) = env::var("LOCALAPPDATA") {
        let t = local.trim();
        if !t.is_empty() {
            return PathBuf::from(t).join("memir-rust-cache");
        }
    }
    if let Ok(xdg) = env::var("XDG_CACHE_HOME") {
        let t = xdg.trim();
        if !t.is_empty() {
            return PathBuf::from(t).join("memir-rust-cache");
        }
    }
    env::temp_dir().join("memir-rust-cache")
}

fn cache_path_for_root(root_str: &str) -> PathBuf {
    let norm = fs::canonicalize(Path::new(root_str))
        .unwrap_or_else(|_| PathBuf::from(root_str))
        .to_string_lossy()
        .replace('\\', "/")
        .to_ascii_lowercase();
    let key = format!("{:016x}", fnv1a_64(norm.as_bytes()));
    cache_dir().join(format!("ir_v{}_{}.bin", CACHE_SCHEMA_VERSION, key))
}

pub fn load_disk_cache(root_str: &str) -> FxHashMap<String, FileIR> {
    if env::var("MEMIR_NO_DISK_CACHE").ok().as_deref() == Some("1") {
        return FxHashMap::default();
    }
    let path = cache_path_for_root(root_str);
    let Ok(bytes) = fs::read(&path) else {
        return FxHashMap::default();
    };
    let Ok(blob) = bincode::deserialize::<DiskCacheBlob>(&bytes) else {
        return FxHashMap::default();
    };
    if blob.version != CACHE_SCHEMA_VERSION {
        return FxHashMap::default();
    }
    let mut map = FxHashMap::with_capacity_and_hasher(blob.files.len(), Default::default());
    for df in blob.files {
        let mut aliases = FxHashMap::with_capacity_and_hasher(df.import_aliases.len(), Default::default());
        for (k, v) in df.import_aliases {
            aliases.insert(k, v);
        }
        let symbols: Vec<Symbol> = df
            .symbols
            .into_iter()
            .map(|ds| Symbol {
                sym_id: String::new(),
                local_key: ds.local_key,
                kind: intern_kind(&ds.kind),
                name: ds.name,
                cls_name: ds.cls_name,
                rel_path: ds.rel_path,
                start_line: ds.start_line,
                end_line: ds.end_line,
                args: ds.args,
                summary: ds.summary,
                route_key: ds.route_key,
                sql_ops: ds.sql_ops,
                raw_calls: ds.raw_calls,
                callers: Vec::new(),
                callees: Vec::new(),
            })
            .collect();
        let rel = df.rel_path.clone();
        map.insert(
            rel,
            FileIR {
                rel_path: df.rel_path,
                mod_key: String::new(),
                lang: intern_lang(&df.lang),
                namespace_name: df.namespace_name,
                line_count: df.line_count,
                raw_bytes: df.raw_bytes,
                mtime_ns: df.mtime_ns,
                file_summary: df.file_summary,
                imports: df.imports,
                import_aliases: aliases,
                symbols,
                tables: df.tables,
            },
        );
    }
    map
}

pub fn save_disk_cache(root_str: &str, files: &[FileIR]) {
    if env::var("MEMIR_NO_DISK_CACHE").ok().as_deref() == Some("1") || files.is_empty() {
        return;
    }
    let dir = cache_dir();
    if fs::create_dir_all(&dir).is_err() {
        return;
    }
    let blob = DiskCacheBlob {
        version: CACHE_SCHEMA_VERSION,
        files: files
            .iter()
            .map(|f| DiskFileIR {
                rel_path: f.rel_path.clone(),
                lang: f.lang.to_string(),
                namespace_name: f.namespace_name.clone(),
                line_count: f.line_count,
                raw_bytes: f.raw_bytes,
                mtime_ns: f.mtime_ns,
                file_summary: f.file_summary.clone(),
                imports: f.imports.clone(),
                import_aliases: f
                    .import_aliases
                    .iter()
                    .map(|(k, v)| (k.clone(), v.clone()))
                    .collect(),
                symbols: f
                    .symbols
                    .iter()
                    .map(|s| DiskSymbol {
                        local_key: s.local_key.clone(),
                        kind: s.kind.to_string(),
                        name: s.name.clone(),
                        cls_name: s.cls_name.clone(),
                        rel_path: s.rel_path.clone(),
                        start_line: s.start_line,
                        end_line: s.end_line,
                        args: s.args.clone(),
                        summary: s.summary.clone(),
                        route_key: s.route_key.clone(),
                        sql_ops: s.sql_ops.clone(),
                        raw_calls: s.raw_calls.clone(),
                    })
                    .collect(),
                tables: f.tables.clone(),
            })
            .collect(),
    };
    let Ok(bytes) = bincode::serialize(&blob) else {
        return;
    };
    let target = cache_path_for_root(root_str);
    let tmp = target.with_extension(format!("tmp.{}", std::process::id()));
    if fs::write(&tmp, bytes).is_ok() {
        if fs::rename(&tmp, &target).is_err() {
            // Windows rename fails if destination already exists concurrently; replace safely
            let _ = fs::remove_file(&target);
            if fs::rename(&tmp, &target).is_err() {
                let _ = fs::remove_file(&tmp);
            }
        }
    }
}
