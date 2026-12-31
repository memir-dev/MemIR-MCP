use crate::graph::{
    analyze_architecture, check_stale_symbols, explain_symbol, find_callers_text, find_impact_text,
    find_importers_text, find_tests_text, get_or_extract, lint_symbol_names, map_cached,
    pack_handoff, read_memir_memory, render_memir_delta, trace_flow,
};
use crate::ops::{batch_search, git_diff_summary, outline_files, slice_targets};
use crate::types::{EngineCache, DEFAULT_MAX_CHARS, INLINE_HARD_CAP};
use crate::worker::WorkerPool;
use serde::{Deserialize, Deserializer};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::env;
use std::fs;
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

/// Pure-Rust RFC 3174 SHA-1 returning the first 8 lowercase hex chars (0 external crate deps).
fn sha1_hex8(data: &[u8]) -> String {
    let mut h0: u32 = 0x67452301;
    let mut h1: u32 = 0xEFCDAB89;
    let mut h2: u32 = 0x98BADCFE;
    let mut h3: u32 = 0x10325476;
    let mut h4: u32 = 0xC3D2E1F0;

    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut msg = Vec::with_capacity(((data.len() + 9 + 63) / 64) * 64);
    msg.extend_from_slice(data);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    let mut w = [0u32; 80];
    for chunk in msg.chunks_exact(64) {
        for i in 0..16 {
            let off = i * 4;
            w[i] = u32::from_be_bytes([chunk[off], chunk[off + 1], chunk[off + 2], chunk[off + 3]]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let (mut a, mut b, mut c, mut d, mut e) = (h0, h1, h2, h3, h4);
        for (i, &wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A827999u32),
                20..=39 => (b ^ c ^ d, 0x6ED9EBA1u32),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1BBCDCu32),
                _ => (b ^ c ^ d, 0xCA62C1D6u32),
            };
            let temp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = temp;
        }
        h0 = h0.wrapping_add(a);
        h1 = h1.wrapping_add(b);
        h2 = h2.wrapping_add(c);
        h3 = h3.wrapping_add(d);
        h4 = h4.wrapping_add(e);
    }
    format!("{:08x}", h0)
}

fn user_home_dir() -> Option<PathBuf> {
    env::var_os("USERPROFILE")
        .or_else(|| env::var_os("HOME"))
        .map(PathBuf::from)
}

fn is_non_project_dir(p: &Path) -> bool {
    let norm = fs::canonicalize(p)
        .unwrap_or_else(|_| p.to_path_buf())
        .to_string_lossy()
        .to_ascii_lowercase()
        .trim_end_matches(['\\', '/'])
        .to_string();
    if norm.is_empty() || norm == "/" || norm == "\\" || (norm.len() == 2 && norm.ends_with(':')) {
        return true;
    }
    if let Some(home) = user_home_dir() {
        let h_norm = fs::canonicalize(&home)
            .unwrap_or(home)
            .to_string_lossy()
            .to_ascii_lowercase()
            .trim_end_matches(['\\', '/'])
            .to_string();
        if norm == h_norm {
            return true;
        }
        let gemini = format!("{}\\.gemini", h_norm);
        let gemini_posix = format!("{}/.gemini", h_norm);
        if norm == gemini
            || norm.starts_with(&format!("{}\\", gemini))
            || norm == gemini_posix
            || norm.starts_with(&format!("{}/", gemini_posix))
        {
            return true;
        }
    }
    if let Ok(sys) = env::var("SystemRoot") {
        let s_norm = sys.to_ascii_lowercase().trim_end_matches(['\\', '/']).to_string();
        if !s_norm.is_empty() && (norm == s_norm || norm.starts_with(&format!("{}\\", s_norm))) {
            return true;
        }
    }
    false
}

fn read_last_workspace_file() -> Option<String> {
    let home = user_home_dir()?;
    let fpath = home
        .join(".gemini")
        .join("config")
        .join("plugins")
        .join("code-mode")
        .join(".last_workspace");
    let meta = fs::metadata(&fpath).ok()?;
    let mtime = meta.modified().ok()?;
    let age = SystemTime::now().duration_since(mtime).ok()?.as_secs();
    if age > 7200 {
        return None;
    }
    let val = fs::read_to_string(&fpath).ok()?.trim().to_string();
    if val.is_empty() {
        return None;
    }
    let p = Path::new(&val);
    if p.is_dir() && !is_non_project_dir(p) {
        Some(val)
    } else {
        None
    }
}

fn read_compact_epoch_mtime() -> u128 {
    let p = if let Ok(custom) = env::var("CODEMODE_COMPACT_EPOCH_FILE") {
        if !custom.trim().is_empty() {
            PathBuf::from(custom.trim())
        } else {
            return 0;
        }
    } else if let Some(home) = user_home_dir() {
        home.join(".gemini")
            .join("config")
            .join("plugins")
            .join("code-mode")
            .join(".compact_epoch")
    } else {
        return 0;
    };
    fs::metadata(p)
        .ok()
        .and_then(|m| m.modified().ok())
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn infer_project_root_from_abs_arg(raw: &str) -> Option<String> {
    let candidate = if raw.len() >= 3
        && raw.as_bytes()[1] == b':'
        && (raw.as_bytes()[2] == b'\\' || raw.as_bytes()[2] == b'/')
    {
        if let Some(pos) = raw[2..].rfind(':') {
            &raw[..2 + pos]
        } else {
            raw
        }
    } else {
        raw.split(':').next().unwrap_or(raw).trim()
    };
    let p = Path::new(candidate);
    if !p.is_absolute() {
        return None;
    }
    let mut cur = if p.is_file() {
        p.parent()?
    } else if p.is_dir() {
        p
    } else {
        return None;
    };
    let fallback = cur.to_path_buf();
    for _ in 0..8 {
        if cur.join(".git").exists() {
            if !is_non_project_dir(cur) {
                return Some(cur.to_string_lossy().to_string());
            }
            return None;
        }
        let Some(parent) = cur.parent() else { break };
        if parent == cur {
            break;
        }
        cur = parent;
    }
    if !is_non_project_dir(&fallback) {
        Some(fallback.to_string_lossy().to_string())
    } else {
        None
    }
}

struct DedupEntry {
    key: String,
    sha1: String,
    seq: u64,
    epoch: u128,
    fingerprint: String,
    last_was_stub: bool,
}

pub struct McpSessionState {
    pub last_workspace_cwd: Option<String>,
    dedup: VecDeque<DedupEntry>,
    seq: u64,
}

impl McpSessionState {
    pub fn new() -> Self {
        Self {
            last_workspace_cwd: None,
            dedup: VecDeque::with_capacity(16),
            seq: 0,
        }
    }

    pub fn invalidate_dedup(&mut self) {
        self.dedup.clear();
    }

    fn resolve_cwd(&mut self, args: &CmReadArgs) -> Result<(String, Option<String>), String> {
        if let Ok(ws_root) = env::var("CODEMODE_WORKSPACE_ROOT") {
            let ws_t = ws_root.trim();
            if !ws_t.is_empty() {
                let ws_canon = fs::canonicalize(ws_t).unwrap_or_else(|_| PathBuf::from(ws_t));
                if let Some(req_cwd) = args.cwd.as_deref().map(|s| s.trim()).filter(|s| !s.is_empty()) {
                    let req_p = Path::new(req_cwd);
                    let req_canon = fs::canonicalize(req_p).unwrap_or_else(|_| req_p.to_path_buf());
                    if !req_canon.starts_with(&ws_canon) {
                        return Err(format!("[blocked] cwd '{}' escapes CODEMODE_WORKSPACE_ROOT", req_cwd));
                    }
                    return Ok((req_canon.to_string_lossy().to_string(), None));
                }
                return Ok((ws_canon.to_string_lossy().to_string(), None));
            }
        }
        if let Some(req_cwd) = args.cwd.as_deref().map(|s| s.trim()).filter(|s| !s.is_empty()) {
            let p = Path::new(req_cwd);
            if p.is_dir() && !is_non_project_dir(p) {
                self.last_workspace_cwd = Some(req_cwd.to_string());
            }
            return Ok((req_cwd.to_string(), None));
        }
        for list in [&args.paths, &args.ranges, &args.slices] {
            if let Some(items) = list {
                for item in items {
                    if let Some(root) = infer_project_root_from_abs_arg(item) {
                        self.last_workspace_cwd = Some(root.clone());
                        return Ok((root.clone(), Some(format!("[inferred cwd: {}]\n", root))));
                    }
                }
            }
        }
        if let Some(last) = self.last_workspace_cwd.clone() {
            if Path::new(&last).is_dir() && !is_non_project_dir(Path::new(&last)) {
                return Ok((last.clone(), Some(format!("[inferred cwd: {}]\n", last))));
            }
        }
        if let Some(disk_last) = read_last_workspace_file() {
            self.last_workspace_cwd = Some(disk_last.clone());
            return Ok((disk_last.clone(), Some(format!("[inferred cwd: {}]\n", disk_last))));
        }
        Ok((".".to_string(), None))
    }

    fn target_fingerprint(work_dir: &str, args: &CmReadArgs) -> String {
        let root = Path::new(work_dir);
        let mut parts = Vec::new();
        let mut check_path = |raw: &str| {
            let clean = if raw.len() >= 3
                && raw.as_bytes()[1] == b':'
                && (raw.as_bytes()[2] == b'\\' || raw.as_bytes()[2] == b'/')
            {
                if let Some(pos) = raw[2..].rfind(':') {
                    &raw[..2 + pos]
                } else {
                    raw
                }
            } else {
                raw.split(':').next().unwrap_or(raw).trim()
            };
            if clean.is_empty() || clean.contains('*') || clean.contains('?') {
                return;
            }
            let p = if Path::new(clean).is_absolute() {
                PathBuf::from(clean)
            } else {
                root.join(clean)
            };
            if let Ok(m) = fs::metadata(&p) {
                let mt = m
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                    .map(|d| d.as_nanos())
                    .unwrap_or(0);
                parts.push(format!("{}:{}:{}", clean, m.len(), mt));
            }
        };
        for list in [&args.paths, &args.ranges, &args.slices] {
            if let Some(items) = list {
                for item in items.iter().take(12) {
                    check_path(item);
                }
            }
        }
        if let Ok(m) = fs::metadata(root.join(".git").join("index")) {
            let mt = m
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            parts.push(format!("git:{}:{}", m.len(), mt));
        }
        parts.join("|")
    }

    fn apply_dedup(&mut self, key: String, fp: String, body: String) -> String {
        if env::var("CODEMODE_DISABLE_DEDUP").ok().as_deref() == Some("1") {
            return body;
        }
        self.seq += 1;
        let now_seq = self.seq;
        let epoch = read_compact_epoch_mtime();
        let raw_bytes = body.len();
        if raw_bytes < 1500 {
            return body;
        }
        let sha1 = sha1_hex8(body.as_bytes());
        if let Some(pos) = self.dedup.iter().position(|e| e.key == key) {
            let ent = &mut self.dedup[pos];
            let fresh = now_seq.saturating_sub(ent.seq) <= 12
                && ent.epoch == epoch
                && ent.fingerprint == fp
                && ent.sha1 == sha1;
            if fresh && !ent.last_was_stub {
                ent.seq = now_seq;
                ent.last_was_stub = true;
                return format!(
                    "[cm_read unchanged | sha1={} | {}B | same result already in context; call once more to force full output]\n",
                    sha1, raw_bytes
                );
            }
            ent.sha1 = sha1;
            ent.seq = now_seq;
            ent.epoch = epoch;
            ent.fingerprint = fp;
            ent.last_was_stub = false;
            return body;
        }
        if self.dedup.len() >= 16 {
            self.dedup.pop_front();
        }
        self.dedup.push_back(DedupEntry {
            key,
            sha1,
            seq: now_seq,
            epoch,
            fingerprint: fp,
            last_was_stub: false,
        });
        body
    }
}

fn de_opt_string_or_vec<'de, D>(deserializer: D) -> Result<Option<Vec<String>>, D::Error>
where
    D: Deserializer<'de>,
{
    let opt = Option::<Value>::deserialize(deserializer)?;
    match opt {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => {
            let t = s.trim().to_string();
            if t.is_empty() {
                Ok(None)
            } else {
                Ok(Some(vec![t]))
            }
        }
        Some(Value::Array(arr)) => {
            let mut out = Vec::with_capacity(arr.len());
            for v in arr {
                if let Some(s) = v.as_str() {
                    out.push(s.to_string());
                } else {
                    out.push(v.to_string());
                }
            }
            Ok(Some(out))
        }
        Some(other) => Ok(Some(vec![other.to_string()])),
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum ServerMode {
    Split,    // cm_read + py_exec + py_reset (default)
    ReadOnly, // cm_read only (--readonly)
    Minimal,  // py_exec + py_reset only (--minimal)
}

impl ServerMode {
    pub fn label(self) -> &'static str {
        match self {
            ServerMode::Split => "split",
            ServerMode::ReadOnly => "readonly",
            ServerMode::Minimal => "minimal",
        }
    }
}

#[derive(Deserialize, Default)]
pub struct CmReadArgs {
    pub op: String,
    #[serde(default)]
    pub cwd: Option<String>,
    #[serde(default)]
    pub pattern: Option<String>,
    #[serde(default, deserialize_with = "de_opt_string_or_vec")]
    pub patterns: Option<Vec<String>>,
    #[serde(default, deserialize_with = "de_opt_string_or_vec")]
    pub paths: Option<Vec<String>>,
    #[serde(default, deserialize_with = "de_opt_string_or_vec")]
    pub ranges: Option<Vec<String>>,
    #[serde(default, deserialize_with = "de_opt_string_or_vec")]
    pub slices: Option<Vec<String>>,
    #[serde(default)]
    pub rev: Option<String>,
    #[serde(default)]
    pub staged: Option<bool>,
    #[serde(default)]
    pub stat_only: Option<bool>,
    #[serde(default)]
    pub max_chars: Option<usize>,
}

#[derive(Deserialize, Default)]
pub struct PyExecArgs {
    #[serde(default)]
    pub code: String,
    #[serde(default)]
    pub cwd: Option<String>,
    #[serde(default)]
    pub session: Option<String>,
    #[serde(default)]
    pub reset: Option<bool>,
    #[serde(default)]
    pub max_chars: Option<usize>,
    #[serde(default)]
    pub timeout: Option<f64>,
}

#[derive(Deserialize, Default)]
pub struct PyResetArgs {
    #[serde(default)]
    pub session: Option<String>,
}

pub fn dispatch_cm_read(args: CmReadArgs, cache: &mut EngineCache) -> (String, bool) {
    let mut sess = McpSessionState::new();
    dispatch_cm_read_with_session(args, cache, &mut sess)
}

pub fn dispatch_cm_read_with_session(
    args: CmReadArgs,
    cache: &mut EngineCache,
    sess: &mut McpSessionState,
) -> (String, bool) {
    let (work_dir, inferred_note) = match sess.resolve_cwd(&args) {
        Ok(v) => v,
        Err(e) => return (e, true),
    };
    let hard_cap = if std::env::var("MEMIR_ALLOW_LARGE_OUTPUT").as_deref() == Ok("1") {
        24_000
    } else {
        INLINE_HARD_CAP
    };
    let cap = args
        .max_chars
        .unwrap_or(DEFAULT_MAX_CHARS)
        .clamp(500, hard_cap);
    let paths = args.paths.clone().unwrap_or_default();
    let dedup_key = format!(
        "{}|{}|{:?}|{:?}|{:?}|{:?}|{:?}|{:?}|{:?}|{}",
        args.op,
        work_dir,
        args.pattern,
        args.patterns,
        args.paths,
        args.ranges,
        args.slices,
        args.rev,
        args.staged,
        args.stat_only.unwrap_or(false)
    );
    let fp = McpSessionState::target_fingerprint(&work_dir, &args);

    let (raw_text, is_err) = match args.op.as_str() {
        "map" => {
            let pat = args.pattern.as_deref().unwrap_or("").trim();
            let low = pat.to_ascii_lowercase();
            let out = if low == "memory" {
                read_memir_memory(&work_dir, cap)
            } else if low == "delta" {
                render_memir_delta(&work_dir, cap)
            } else if low == "stale" {
                let doc = get_or_extract(cache, &work_dir);
                check_stale_symbols(&doc, &paths, cap)
            } else if low == "lint" {
                let doc = get_or_extract(cache, &work_dir);
                lint_symbol_names(&doc, &paths, cap)
            } else if low.starts_with("handoff:") {
                let doc = get_or_extract(cache, &work_dir);
                pack_handoff(&doc, pat[8..].trim(), cap.min(6000))
            } else if low.starts_with("callers:") {
                let doc = get_or_extract(cache, &work_dir);
                find_callers_text(&doc, pat[8..].trim(), cap)
            } else if low.starts_with("impact:") {
                let doc = get_or_extract(cache, &work_dir);
                find_impact_text(&doc, pat[7..].trim(), cap)
            } else if low.starts_with("explain:") {
                let doc = get_or_extract(cache, &work_dir);
                explain_symbol(&doc, pat[8..].trim(), cap)
            } else if low.starts_with("trace:") || low.starts_with("path:") {
                let spec = pat.split_once(':').map(|(_, r)| r.trim()).unwrap_or("");
                let doc = get_or_extract(cache, &work_dir);
                if let Some((a, b)) = spec.split_once("->") {
                    trace_flow(&doc, a.trim(), Some(b.trim()), 6)
                } else {
                    trace_flow(&doc, spec, None, 4)
                }
            } else if low.starts_with("importers:") {
                let doc = get_or_extract(cache, &work_dir);
                find_importers_text(&doc, pat[10..].trim(), cap)
            } else if low.starts_with("tests:") {
                let doc = get_or_extract(cache, &work_dir);
                find_tests_text(&doc, pat[6..].trim(), cap)
            } else if low == "arch"
                || low == "gods"
                || low == "cycles"
                || low == "communities"
                || low.starts_with("arch:")
            {
                let focus = if low.starts_with("arch:") {
                    pat[5..].trim()
                } else if low == "arch" {
                    "all"
                } else {
                    low.as_str()
                };
                let doc = get_or_extract(cache, &work_dir);
                analyze_architecture(&doc, focus, cap)
            } else {
                let q = if pat.is_empty() { None } else { Some(pat) };
                map_cached(cache, &work_dir, &paths, q, args.stat_only.unwrap_or(false), cap)
            };
            (out, false)
        }
        "search" => {
            let mut pats = args.patterns.unwrap_or_default();
            if let Some(p) = args
                .pattern
                .as_deref()
                .map(|s| s.trim())
                .filter(|s| !s.is_empty())
            {
                if p.starts_with('[') {
                    if let Ok(arr) = serde_json::from_str::<Vec<String>>(p) {
                        pats.extend(arr);
                    } else {
                        pats.push(p.to_string());
                    }
                } else {
                    pats.push(p.to_string());
                }
            }
            if pats.is_empty() {
                return (
                    "op='search' requires 'pattern' or 'patterns'.".to_string(),
                    true,
                );
            }
            let out = batch_search(&work_dir, &pats, &paths, 40, cap.min(DEFAULT_MAX_CHARS));
            (out, false)
        }
        "outline" => {
            let mut targets = paths;
            if targets.is_empty() {
                if let Some(p) = args
                    .pattern
                    .as_deref()
                    .map(|s| s.trim())
                    .filter(|s| !s.is_empty())
                {
                    targets.push(p.to_string());
                }
            }
            if targets.is_empty() {
                return (
                    "op='outline' requires non-empty 'paths'.".to_string(),
                    true,
                );
            }
            (
                outline_files(&work_dir, &targets, cap.min(DEFAULT_MAX_CHARS)),
                false,
            )
        }
        "slices" => {
            let mut specs = args.ranges.unwrap_or_default();
            if specs.is_empty() {
                specs = args.slices.unwrap_or_default();
            }
            if specs.is_empty() {
                specs = paths;
            }
            if specs.is_empty() {
                return (
                    "op='slices' requires 'ranges' or 'paths'.".to_string(),
                    true,
                );
            }
            (slice_targets(cache, &work_dir, &specs, cap), false)
        }
        "diff" => {
            let rev = args.rev.as_deref().unwrap_or("HEAD");
            let staged = args.staged.unwrap_or(false);
            let stat_only = args.stat_only.unwrap_or(false);
            (
                git_diff_summary(
                    &work_dir,
                    rev,
                    &paths,
                    staged,
                    stat_only,
                    cap.min(DEFAULT_MAX_CHARS),
                ),
                false,
            )
        }
        other => (
            format!("Unsupported op '{}'. Use map|search|outline|slices|diff.", other),
            true,
        ),
    };
    if is_err {
        return (raw_text, true);
    }
    let with_note = match inferred_note {
        Some(note) => format!("{}{}", note, raw_text),
        None => raw_text,
    };
    let final_text = sess.apply_dedup(dedup_key, fp, with_note);
    (final_text, false)
}

fn cm_read_schema() -> Value {
    json!({
        "name": "cm_read",
        "description": "Static READ-ONLY Rust MemIR v1.5 tool (0 exec/writes; Plan Mode safe; <=9000B inline cap). op: search (pattern/patterns; files:|files_text:|count:|count_text:|text:|regex:|glob:|fuzzy:|git:; supports single-file & dir paths), outline (paths), slices (ranges ['f:1-40'] or ['mod:Class.fn']), diff (rev,paths,staged,stat_only), map (ASCII MemIR; pattern=query|callers:<sym>|impact:<sym>|explain:<sym>|trace:<a->b>|importers:<mod>|tests:<sym>|arch|stale|lint|memory|delta|handoff:<task>).",
        "annotations": { "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false },
        "inputSchema": {
            "type": "object",
            "properties": {
                "op": { "type": "string", "enum": ["search", "outline", "slices", "diff", "map"] },
                "cwd": { "type": "string", "description": "Workspace dir (pass absolute path)." },
                "pattern": { "type": "string" },
                "patterns": { "type": "array", "items": { "type": "string" } },
                "paths": { "type": "array", "items": { "type": "string" } },
                "ranges": { "type": "array", "items": { "type": "string" } },
                "slices": { "type": "array", "items": { "type": "string" } },
                "rev": { "type": "string" },
                "staged": { "type": "boolean" },
                "stat_only": { "type": "boolean" },
                "max_chars": { "type": "integer" }
            },
            "required": ["op"]
        }
    })
}

fn py_exec_schema() -> Value {
    json!({
        "name": "py_exec",
        "description": "Run Python in a lazy-spawned PERSISTENT session (auto-reloads local .py + cm_helpers). Helpers: find_files, grep, fuzzy_files, git, git_diff_summary, batch_search, outline, read_slices, apply_edits, undo_edits, run_checks (auto .venv), use_venv, venv_exec, grep_out, read_json, tree, state. Shared 8800B inline cap.",
        "annotations": {
            "title": "MemIR-MCP Python REPL",
            "readOnlyHint": false,
            "destructiveHint": true,
            "openWorldHint": true
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": { "type": "string", "description": "Python code to execute." },
                "cwd": { "type": "string", "description": "Working directory (persisted in session)." },
                "session": { "type": "string", "description": "Session name (default 'default').", "default": "default" },
                "reset": { "type": "boolean", "description": "Clear session RAM before running.", "default": false },
                "max_chars": { "type": "integer", "default": 8800 },
                "timeout": { "type": "number", "default": 60 }
            },
            "required": ["code"]
        }
    })
}

fn py_reset_schema() -> Value {
    json!({
        "name": "py_reset",
        "description": "Reset a Python session (default 'default', or '*' for all).",
        "annotations": {
            "title": "MemIR-MCP Reset Session",
            "readOnlyHint": false,
            "destructiveHint": false,
            "idempotentHint": true,
            "openWorldHint": false
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "session": { "type": "string", "default": "default" }
            }
        }
    })
}

pub fn tools_for_mode(mode: ServerMode) -> Vec<Value> {
    match mode {
        ServerMode::ReadOnly => vec![cm_read_schema()],
        ServerMode::Minimal => vec![py_exec_schema(), py_reset_schema()],
        ServerMode::Split => vec![cm_read_schema(), py_exec_schema(), py_reset_schema()],
    }
}

pub fn run_mcp_stdio(mode: ServerMode) -> i32 {
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = io::BufWriter::new(stdout.lock());
    let mut cache = EngineCache::new();
    let mut workers = WorkerPool::new();
    let mut session_state = McpSessionState::new();
    let tools = tools_for_mode(mode);

    for line_res in stdin.lock().lines() {
        let Ok(line) = line_res else { break };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let Ok(msg) = serde_json::from_str::<Value>(trimmed) else {
            let _ = writeln!(
                out,
                "{}",
                json!({"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": "Parse error"}})
            );
            let _ = out.flush();
            continue;
        };
        let method = msg.get("method").and_then(|m| m.as_str()).unwrap_or("");
        let Some(id) = msg.get("id").cloned() else {
            continue;
        };
        let params = msg.get("params").cloned().unwrap_or_else(|| json!({}));

        let resp = match method {
            "initialize" => {
                let req_proto = params
                    .get("protocolVersion")
                    .and_then(|v| v.as_str())
                    .unwrap_or("2025-11-25");
                json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "protocolVersion": req_proto,
                        "capabilities": { "tools": { "listChanged": false } },
                        "serverInfo": { "name": "code-mode", "version": "1.5.0-rust" },
                        "instructions": format!(
                            "MemIR-MCP v1.5.0-rust ({} mode): cm_read runs 100% native Rust (Tree-sitter AST, cross-layer flow, BM25, arch, disk cache); py_exec/py_reset lazily bridge Python worker.py for apply_edits + run_checks.",
                            mode.label()
                        )
                    }
                })
            }
            "ping" | "logging/setLevel" => json!({ "jsonrpc": "2.0", "id": id, "result": {} }),
            "resources/list" | "resources/templates/list" => {
                json!({ "jsonrpc": "2.0", "id": id, "result": { "resources": [] } })
            }
            "prompts/list" => json!({ "jsonrpc": "2.0", "id": id, "result": { "prompts": [] } }),
            "completion/complete" => {
                json!({ "jsonrpc": "2.0", "id": id, "result": { "completion": { "values": [] } } })
            }
            "tools/list" => json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": { "tools": tools }
            }),
            "tools/call" => {
                let tool_name = params.get("name").and_then(|v| v.as_str()).unwrap_or("");
                let args_val = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
                let (text, is_err) = match tool_name {
                    "cm_read" => {
                        if mode == ServerMode::Minimal {
                            (
                                "Tool 'cm_read' is disabled in --minimal mode.".to_string(),
                                true,
                            )
                        } else {
                            match serde_json::from_value::<CmReadArgs>(args_val) {
                                Ok(req) => dispatch_cm_read_with_session(req, &mut cache, &mut session_state),
                                Err(e) => (format!("Invalid arguments: {}", e), true),
                            }
                        }
                    }
                    "py_exec" => {
                        if mode == ServerMode::ReadOnly {
                            (
                                "Tool 'py_exec' is disabled in --readonly mode (use cm_read)."
                                    .to_string(),
                                true,
                            )
                        } else {
                            match serde_json::from_value::<PyExecArgs>(args_val) {
                                Ok(req) => {
                                    let (txt, err, mutated) = workers.exec(
                                        &req.code,
                                        req.cwd.as_deref(),
                                        req.session.as_deref(),
                                        req.reset.unwrap_or(false),
                                        req.timeout.unwrap_or(60.0),
                                        req.max_chars.unwrap_or(DEFAULT_MAX_CHARS),
                                    );
                                    if !mutated.is_empty() {
                                        cache.last_verified_ms = 0;
                                        cache.cached_map_text.clear();
                                        session_state.invalidate_dedup();
                                    }
                                    (txt, err)
                                }
                                Err(e) => (format!("Invalid arguments: {}", e), true),
                            }
                        }
                    }
                    "py_reset" => {
                        if mode == ServerMode::ReadOnly {
                            (
                                "Tool 'py_reset' is disabled in --readonly mode.".to_string(),
                                true,
                            )
                        } else {
                            match serde_json::from_value::<PyResetArgs>(args_val) {
                                Ok(req) => {
                                    let res = workers.reset(req.session.as_deref());
                                    cache.last_verified_ms = 0;
                                    session_state.invalidate_dedup();
                                    res
                                }
                                Err(e) => (format!("Invalid arguments: {}", e), true),
                            }
                        }
                    }
                    other => (format!("Unknown tool '{}'.", other), true),
                };
                json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "content": [{ "type": "text", "text": text }],
                        "isError": is_err
                    }
                })
            }
            _ => json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": { "code": -32601, "message": format!("Method not found: {}", method) }
            }),
        };
        let _ = writeln!(out, "{}", resp);
        let _ = out.flush();
    }
    workers.stop_all();
    0
}
