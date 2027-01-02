mod cache;
mod extract;
mod graph;
mod mcp;
mod ops;
#[cfg(test)]
mod props_tests;
mod types;
mod worker;

use graph::{
    analyze_architecture, dump_symbols_json, explain_symbol, find_callers_text, find_impact_text,
    find_importers_text, find_tests_text, get_or_extract, map_cached, trace_flow,
};
use mcp::ServerMode;
use ops::{batch_search, git_diff_summary, outline_files, run_hook_tail, slice_targets};
use std::env;
use types::{EngineCache, DEFAULT_MAX_CHARS};

fn init_bounded_rayon() {
    let default_threads = std::thread::available_parallelism()
        .map(|n| n.get().min(4))
        .unwrap_or(2);
    let threads = env::var("MEMIR_THREADS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .filter(|&n| n >= 1 && n <= 16)
        .unwrap_or(default_threads);
    let _ = rayon::ThreadPoolBuilder::new()
        .num_threads(threads)
        .build_global();
}

fn main() {
    init_bounded_rayon();
    let args: Vec<String> = env::args().skip(1).collect();
    // Parse global server flags (`--workspace-root`, `--sandbox`, `--guard`, `--mode`) before deciding MCP vs CLI subcommand
    let mut i = 0usize;
    let mut positional: Vec<String> = Vec::new();
    let mut explicit_mode: Option<ServerMode> = None;
    while i < args.len() {
        let a = &args[i];
        if a == "--workspace-root" && i + 1 < args.len() {
            let v = args[i + 1].trim();
            if !v.is_empty() {
                env::set_var("CODEMODE_WORKSPACE_ROOT", v);
            }
            i += 2;
            continue;
        }
        if let Some(rest) = a.strip_prefix("--workspace-root=") {
            let v = rest.trim();
            if !v.is_empty() {
                env::set_var("CODEMODE_WORKSPACE_ROOT", v);
            }
            i += 1;
            continue;
        }
        if a == "--mode" && i + 1 < args.len() {
            match args[i + 1].trim().to_ascii_lowercase().as_str() {
                "readonly" => explicit_mode = Some(ServerMode::ReadOnly),
                "minimal" => explicit_mode = Some(ServerMode::Minimal),
                "split" => explicit_mode = Some(ServerMode::Split),
                _ => {}
            }
            i += 2;
            continue;
        }
        if let Some(rest) = a.strip_prefix("--mode=") {
            match rest.trim().to_ascii_lowercase().as_str() {
                "readonly" => explicit_mode = Some(ServerMode::ReadOnly),
                "minimal" => explicit_mode = Some(ServerMode::Minimal),
                "split" => explicit_mode = Some(ServerMode::Split),
                _ => {}
            }
            i += 1;
            continue;
        }
        if a == "--guard" && i + 1 < args.len() {
            i += 2;
            continue;
        }
        if a.starts_with("--guard=") {
            i += 1;
            continue;
        }
        if a == "--sandbox" {
            env::set_var("CODEMODE_SANDBOX", "1");
            i += 1;
            continue;
        }
        if !a.starts_with('-') {
            positional.push(a.clone());
        }
        i += 1;
    }
    if env::var("CODEMODE_SANDBOX").ok().as_deref() == Some("1")
        && env::var("CODEMODE_SANDBOX_ROOT").unwrap_or_default().trim().is_empty()
    {
        if let Ok(ws) = env::var("CODEMODE_WORKSPACE_ROOT") {
            if !ws.trim().is_empty() {
                env::set_var("CODEMODE_SANDBOX_ROOT", ws.trim());
            }
        }
    }

    if positional.is_empty() {
        let mode = explicit_mode.unwrap_or_else(|| {
            if args.iter().any(|a| a == "--readonly") {
                ServerMode::ReadOnly
            } else if args.iter().any(|a| a == "--minimal") {
                ServerMode::Minimal
            } else {
                ServerMode::Split
            }
        });
        std::process::exit(mcp::run_mcp_stdio(mode));
    }

    let mut cache = EngineCache::new();
    match positional[0].as_str() {
        "map" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let (query, cap) = match positional.get(2) {
                Some(a2) if a2.parse::<usize>().is_ok() => (None, a2.parse().unwrap_or(DEFAULT_MAX_CHARS)),
                Some(a2) => (
                    if a2.is_empty() { None } else { Some(a2.as_str()) },
                    positional.get(3).and_then(|s| s.parse().ok()).unwrap_or(DEFAULT_MAX_CHARS),
                ),
                None => (None, DEFAULT_MAX_CHARS),
            };
            print!("{}", map_cached(&mut cache, root, &[], query, false, cap));
        }
        "callers" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = positional.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_callers_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "impact" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = positional.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_impact_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "explain" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = positional.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", explain_symbol(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "trace" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let start = positional.get(2).map(|s| s.as_str()).unwrap_or("");
            let end = positional.get(3).map(|s| s.as_str());
            let doc = get_or_extract(&mut cache, root);
            print!("{}", trace_flow(&doc, start, end, 6));
        }
        "importers" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = positional.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_importers_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "tests" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = positional.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_tests_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "arch" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let focus = positional.get(2).map(|s| s.as_str()).unwrap_or("all");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", analyze_architecture(&doc, focus, DEFAULT_MAX_CHARS));
        }
        "search" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let pat = positional.get(2).map(|s| s.as_str()).unwrap_or("def ");
            print!("{}", batch_search(root, &[pat.to_string()], &[], 40, DEFAULT_MAX_CHARS));
        }
        "outline" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let paths = if positional.len() > 2 { positional[2..].to_vec() } else { Vec::new() };
            print!("{}", outline_files(root, &paths, DEFAULT_MAX_CHARS));
        }
        "slices" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let specs = if positional.len() > 2 { positional[2..].to_vec() } else { Vec::new() };
            print!("{}", slice_targets(&mut cache, root, &specs, DEFAULT_MAX_CHARS));
        }
        "diff" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            print!("{}", git_diff_summary(root, "HEAD", &[], false, false, DEFAULT_MAX_CHARS));
        }
        "dump-symbols" => {
            let root = positional.get(1).map(|s| s.as_str()).unwrap_or(".");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", dump_symbols_json(&doc));
        }
        "hook-tail" => {
            let path = positional.get(1).map(|s| s.as_str()).unwrap_or("");
            let cap = positional.get(2).and_then(|s| s.parse().ok()).unwrap_or(262_144);
            print!("{}", run_hook_tail(path, cap));
        }
        _ => {
            eprintln!("usage: memir-rust [--mcp | map | callers | impact | explain | trace | search | outline | slices | diff | hook-tail]");
            std::process::exit(2);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use extract::extract_js_ts_ast;
    use graph::build_callgraph;
    use tree_sitter::Parser;
    use types::ProjectIR;

    #[test]
    fn test_cross_layer_express_and_react_trace() {
        let mut parser = Parser::new();
        let backend = r#"
const db = require('./db.cjs');
app.post('/api/problems', async (req, res) => {
    const out = db.createProblem(req.body);
    res.json(out);
});
"#;
        let db_src = r#"
class Database {
    createProblem(data) {
        // INSERT INTO problems VALUES (?)
        return pool.query("INSERT INTO problems (title) VALUES (?)", [data.title]);
    }
}
"#;
        let frontend = r#"
export const ProblemManager = () => {
    const fetchProblems = async () => {
        return apiFetch('/api/problems', { method: 'POST' });
    };
    return null;
};
"#;
        let f_srv = extract_js_ts_ast("server/index.cjs", "js", backend, backend.len() as u64, 1, &mut parser);
        let f_db = extract_js_ts_ast("server/db.cjs", "js", db_src, db_src.len() as u64, 1, &mut parser);
        let f_fe = extract_js_ts_ast("src/components/ProblemManager.tsx", "tsx", frontend, frontend.len() as u64, 1, &mut parser);

        let mut doc = ProjectIR {
            root: "demo".to_string(),
            files: vec![f_srv, f_db, f_fe],
            by_id: Default::default(),
            route_index: Default::default(),
            doc_cfg_count: 0,
            total_raw_bytes: 0,
            total_symbols: 0,
            total_edges: 0,
        };
        build_callgraph(&mut doc);

        let traced = trace_flow(&doc, "fetchProblems", Some("createProblem"), 6);
        assert!(traced.contains("route_POST_/api/problems"), "Expected Express route hop in trace:\n{}", traced);
        assert!(traced.contains("Database.createProblem"), "Expected DB target in trace:\n{}", traced);

        let explained = explain_symbol(&doc, "Database.createProblem", 4000);
        assert!(explained.contains("WRITE:problems"), "Expected SQL WRITE op:\n{}", explained);

        let arch = analyze_architecture(&doc, "all", 4000);
        assert!(arch.contains("ARCH "), "Expected arch header:\n{}", arch);
        assert!(arch.contains("CROSS-LAYER BRIDGES"), "Expected bridge section:\n{}", arch);

        let imps = find_importers_text(&doc, "db", 4000);
        assert!(imps.contains("server/index.cjs"), "Expected server/index.cjs importer:\n{}", imps);
    }

    #[test]
    fn test_nested_factory_functions_and_callers() {
        let mut parser = Parser::new();
        let cache_mod = r#"
function createResponseCache() {
    function buildEntry(payload) {
        return JSON.stringify(payload);
    }
    function sendCachedJson(req, res, payload) {
        return buildEntry(payload);
    }
    return { sendCachedJson };
}
module.exports = { createResponseCache };
"#;
        let caller_mod = r#"
const rc = require('./responseCache.cjs');
function handleList(req, res) {
    return rc.sendCachedJson(req, res, []);
}
"#;
        let f1 = extract_js_ts_ast("server/responseCache.cjs", "js", cache_mod, cache_mod.len() as u64, 1, &mut parser);
        let f2 = extract_js_ts_ast("server/routes.cjs", "js", caller_mod, caller_mod.len() as u64, 1, &mut parser);
        let mut doc = ProjectIR {
            root: "demo".to_string(),
            files: vec![f1, f2],
            by_id: Default::default(),
            route_index: Default::default(),
            doc_cfg_count: 0,
            total_raw_bytes: 0,
            total_symbols: 0,
            total_edges: 0,
        };
        build_callgraph(&mut doc);

        let callers = find_callers_text(&doc, "sendCachedJson", 4000);
        assert!(callers.contains("CALLERS responseCache:sendCachedJson"), "Expected nested symbol indexed:\n{}", callers);
        assert!(callers.contains("routes:handleList"), "Expected caller linked:\n{}", callers);
    }

    #[test]
    fn test_files_glob_shorthand_no_regex_error() {
        let tmp = std::env::temp_dir().join(format!("memir_glob_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(tmp.join("src"));
        let _ = std::fs::write(tmp.join("src/types.d.ts"), "export type Foo = string;\n");
        let _ = std::fs::write(tmp.join("src/app.ts"), "const x: Foo = 'ok';\n");

        let (out, cnt) = ops::run_single_search(&tmp.to_string_lossy(), "files:*.d.ts", &[], 40);
        let _ = std::fs::remove_dir_all(&tmp);
        assert!(!out.contains("[error]"), "files:*.d.ts must not trigger regex error:\n{}", out);
        assert_eq!(cnt, 1, "Expected 1 .d.ts file match, got:\n{}", out);
        assert!(out.contains("src/types.d.ts"), "Expected src/types.d.ts:\n{}", out);
    }

    #[test]
    fn test_path_jail_and_v15_tools_schema() {
        let tmp = std::env::temp_dir().join(format!("memir_jail_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&tmp);
        let _ = std::fs::write(tmp.join(".env"), "SECRET=123\n");
        assert!(ops::safe_resolve_under_root(&tmp, ".env").is_err());
        assert!(ops::safe_resolve_under_root(&tmp, "../../Windows/win.ini").is_err());
        let _ = std::fs::remove_dir_all(&tmp);

        let split_tools = mcp::tools_for_mode(ServerMode::Split);
        assert_eq!(split_tools.len(), 3);
        for t in &split_tools {
            let sz = serde_json::to_string(t).unwrap().len();
            assert!(sz <= 1400, "Tool schema too large ({}B): {}", sz, t["name"]);
        }
        assert_eq!(mcp::tools_for_mode(ServerMode::ReadOnly).len(), 1);
        assert_eq!(mcp::tools_for_mode(ServerMode::Minimal).len(), 2);
    }

    #[test]
    fn test_luau_extractor_and_multiline_regex() {
        let buff_src = r#"
local BuffRegistryService = {}

local LABELS = {
    Goku = "Goku SSJ (Self)",
    Vegeta = "Super Vegeta (Self)",
}

-- Applies a timed modifier to a unit
function BuffRegistryService:SetModifier(unit: any, spec: any): boolean
    local haste = tonumber(spec.SPAHaste) or 0
    local clamped = math.floor(haste)
    return clamped >= 0
end

local function helperScale(x: number): number
    return if x > 0 then x else 0
end

return BuffRegistryService
"#;
        let skill_src = r#"
local BuffRegistryService = require(script.Parent:WaitForChild("BuffRegistryService"))
local RosterSkillService = {}

function RosterSkillService:CastBuff(unit: any)
    BuffRegistryService:SetModifier(unit, {
        SPAHaste = 15,
    })
end

return RosterSkillService
"#;
        let f_buff = extract::extract_lua_luau("Services/Match/BuffRegistryService.luau", "luau", buff_src, buff_src.len() as u64, 1);
        let f_skill = extract::extract_lua_luau("Services/Match/RosterSkillService.luau", "luau", skill_src, skill_src.len() as u64, 1);

        let names: Vec<&str> = f_buff.symbols.iter().map(|s| s.local_key.as_str()).collect();
        assert!(names.contains(&"BuffRegistryService.SetModifier"), "Missing Luau method:\n{:?}", names);
        assert!(names.contains(&"helperScale"), "Missing Luau local fn:\n{:?}", names);
        assert!(!names.iter().any(|n| n.contains("SSJ") || n.contains("tonumber") || n.contains("floor")),
            "False positive Luau symbols:\n{:?}", names);

        let skill_names: Vec<&str> = f_skill.symbols.iter().map(|s| s.local_key.as_str()).collect();
        assert_eq!(skill_names, vec!["RosterSkillService.CastBuff"], "Call with table literal must not be a fn def:\n{:?}", skill_names);

        let mut doc = ProjectIR {
            root: "luau_demo".to_string(),
            files: vec![f_buff, f_skill],
            by_id: Default::default(),
            route_index: Default::default(),
            doc_cfg_count: 0,
            total_raw_bytes: 0,
            total_symbols: 0,
            total_edges: 0,
        };
        build_callgraph(&mut doc);

        let imp = find_impact_text(&doc, "SetModifier", 4000);
        assert!(imp.contains("RosterSkillService.CastBuff"), "Expected Luau caller in impact:\n{}", imp);

        let importers = find_importers_text(&doc, "BuffRegistryService", 4000);
        assert!(importers.contains("RosterSkillService.luau"), "Expected Luau require importer:\n{}", importers);

        // Verify multiline ^ regex anchor on CRLF file
        let tmp = std::env::temp_dir().join(format!("memir_luau_re_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&tmp);
        let _ = std::fs::write(tmp.join("test.luau"), "-- header\r\nlocal function foo()\r\nend\r\nfunction M:Bar()\r\nend\r\n");
        let (out, cnt) = ops::run_single_search(&tmp.to_string_lossy(), r"regex:^\s*(local\s+)?function\s+", &[], 40);
        let _ = std::fs::remove_dir_all(&tmp);
        assert_eq!(cnt, 2, "Expected 2 multiline regex hits:\n{}", out);
    }

    #[test]
    fn test_diff_paths_single_css_search_and_inline_cap() {
        let tmp = std::env::temp_dir().join(format!("memir_diff_css_test_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        let _ = std::fs::create_dir_all(tmp.join("src/styles"));
        let css_path = tmp.join("src/styles/vnoj-grading.css");
        let css_body = ".vnoj-header { color: red; }\n.vnoj-sub-result { display: grid; }\n.vnoj-status-table { width: 100%; }\n";
        std::fs::write(&css_path, css_body).unwrap();

        // 1. Single-file CSS search must find matches (never false-negative `(no matches)`)
        let res = ops::batch_search(
            &tmp.to_string_lossy(),
            &[
                "text:.vnoj-sub-result".to_string(),
                "text:.vnoj-status-table".to_string(),
            ],
            &["src/styles/vnoj-grading.css".to_string()],
            40,
            8800,
        );
        assert!(res.contains(".vnoj-sub-result"), "Expected CSS hit:\n{}", res);
        assert!(res.contains(".vnoj-status-table"), "Expected CSS hit:\n{}", res);
        assert!(!res.contains("(no matches)"), "Unexpected false negative:\n{}", res);

        // 2. Git diff with concrete paths must return hunks (no `-c diff.external=` exit-128 failure)
        let _ = std::process::Command::new("git").current_dir(&tmp).args(["init"]).output();
        let _ = std::process::Command::new("git").current_dir(&tmp).args(["config", "user.email", "t@t.local"]).output();
        let _ = std::process::Command::new("git").current_dir(&tmp).args(["config", "user.name", "Test"]).output();
        let _ = std::process::Command::new("git").current_dir(&tmp).args(["add", "."]).output();
        let _ = std::process::Command::new("git").current_dir(&tmp).args(["commit", "-m", "init"]).output();
        std::fs::write(&css_path, format!("{}\n.vnoj-case-badge {{ padding: 4px; }}\n", css_body)).unwrap();

        let diff_out = ops::git_diff_summary(
            &tmp.to_string_lossy(),
            "HEAD",
            &["src/styles/vnoj-grading.css".to_string()],
            false,
            false,
            8800,
        );
        assert!(diff_out.contains("+.vnoj-case-badge"), "Expected diff hunk, got:\n{}", diff_out);

        // 3. Inline cap clamps slices <= 9000B to avoid Antigravity output.txt spill
        let big_file = tmp.join("src/big.ts");
        let big_body: String = (1..=350).map(|i| format!("export const line_{i:03} = '{}';\n", "x".repeat(60))).collect();
        std::fs::write(&big_file, &big_body).unwrap();
        let mut cache = EngineCache::new();
        let (sliced, is_err) = mcp::dispatch_cm_read(
            mcp::CmReadArgs {
                op: "slices".to_string(),
                cwd: Some(tmp.to_string_lossy().to_string()),
                ranges: Some(vec!["src/big.ts:1-350".to_string()]),
                max_chars: Some(24_000),
                ..Default::default()
            },
            &mut cache,
        );
        let _ = std::fs::remove_dir_all(&tmp);
        assert!(!is_err);
        assert!(sliced.len() <= 9000, "Expected slices clamped <= 9000B, got {}B", sliced.len());
    }

    #[test]
    fn test_per_slice_dedup_partial_and_subset_overlap() {
        let tmp = std::env::temp_dir().join(format!("memir_slice_dedup_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        let _ = std::fs::create_dir_all(tmp.join("src"));
        let auth_body: String = (1..=80)
            .map(|i| format!("export function authCheck_{i:02}(token: string) {{ return token.length > {i}; }}\n"))
            .collect();
        let mw_body: String = (1..=50)
            .map(|i| format!("export const middlewareRule_{i:02} = 'rule_value_for_request_validation_{i:02}';\n"))
            .collect();
        let extra_body: String = (1..=45)
            .map(|i| format!("export const extraConfig_{i:02} = 'extra_payload_line_content_{i:02}';\n"))
            .collect();
        std::fs::write(tmp.join("src/auth.ts"), &auth_body).unwrap();
        std::fs::write(tmp.join("src/middleware.ts"), &mw_body).unwrap();
        std::fs::write(tmp.join("src/extra.ts"), &extra_body).unwrap();

        let mut cache = EngineCache::new();
        let mut sess = mcp::McpSessionState::new();
        let cwd = Some(tmp.to_string_lossy().to_string());

        // 1. Read two slices together
        let (r1, err1) = mcp::dispatch_cm_read_with_session(
            mcp::CmReadArgs {
                op: "slices".to_string(),
                cwd: cwd.clone(),
                ranges: Some(vec!["src/auth.ts:10-40".to_string(), "src/middleware.ts:1-35".to_string()]),
                ..Default::default()
            },
            &mut cache,
            &mut sess,
        );
        assert!(!err1);
        assert!(r1.contains("authCheck_10") && r1.contains("middlewareRule_01"), "r1:\n{}", r1);

        // 2. Re-request ONLY ONE slice from the earlier batch -> MUST dedup to compact stub!
        let (r2, err2) = mcp::dispatch_cm_read_with_session(
            mcp::CmReadArgs {
                op: "slices".to_string(),
                cwd: cwd.clone(),
                ranges: Some(vec!["src/auth.ts:10-40".to_string()]),
                ..Default::default()
            },
            &mut cache,
            &mut sess,
        );
        assert!(!err2);
        assert!(r2.contains("[cm_read unchanged | slice src/auth.ts:L10-L40"), "Expected per-slice dedup stub, got:\n{}", r2);
        assert!(r2.len() < 220, "Expected tiny stub, got {}B", r2.len());

        // 3. Immediate re-request of same slice -> auto-heals to full output
        let (r3, err3) = mcp::dispatch_cm_read_with_session(
            mcp::CmReadArgs {
                op: "slices".to_string(),
                cwd: cwd.clone(),
                ranges: Some(vec!["src/auth.ts:10-40".to_string()]),
                ..Default::default()
            },
            &mut cache,
            &mut sess,
        );
        assert!(!err3);
        assert!(r3.contains("authCheck_10") && !r3.contains("[cm_read unchanged"), "Expected auto-heal full output:\n{}", r3);

        // 4. Subset range strictly inside already-read L10-L40 -> dedups to stub!
        let (r4, err4) = mcp::dispatch_cm_read_with_session(
            mcp::CmReadArgs {
                op: "slices".to_string(),
                cwd: cwd.clone(),
                ranges: Some(vec!["src/auth.ts:15-35".to_string()]),
                ..Default::default()
            },
            &mut cache,
            &mut sess,
        );
        assert!(!err4);
        assert!(r4.contains("[cm_read unchanged | slice src/auth.ts:L15-L35"), "Expected subset overlap dedup, got:\n{}", r4);

        // 5. Mixed batch: unchanged slice stubbed + brand-new slice returned full
        let (r5, err5) = mcp::dispatch_cm_read_with_session(
            mcp::CmReadArgs {
                op: "slices".to_string(),
                cwd,
                ranges: Some(vec!["src/auth.ts:10-40".to_string(), "src/extra.ts:1-30".to_string()]),
                ..Default::default()
            },
            &mut cache,
            &mut sess,
        );
        let _ = std::fs::remove_dir_all(&tmp);
        assert!(!err5);
        assert!(r5.contains("[cm_read unchanged | slice src/auth.ts:L10-L40"), "Expected auth stub in mixed batch:\n{}", r5);
        assert!(r5.contains("extraConfig_01"), "Expected new slice full in mixed batch:\n{}", r5);
    }

    #[test]
    fn test_nextjs_app_router_hop2_no_cross_route_collision_and_search_hint() {
        let tmp = std::env::temp_dir().join(format!("memir_next_hop2_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(tmp.join("src/lib")).unwrap();
        std::fs::create_dir_all(tmp.join("src/app/api/events")).unwrap();
        std::fs::create_dir_all(tmp.join("src/app/api/health")).unwrap();
        std::fs::create_dir_all(tmp.join("tests")).unwrap();

        std::fs::write(
            tmp.join("src/lib/sse.ts"),
            "export function createSseResponse(stream: unknown) {\n  return new Response(String(stream));\n}\n",
        ).unwrap();
        std::fs::write(
            tmp.join("src/app/api/events/route.ts"),
            "import { createSseResponse } from '@/lib/sse';\nexport async function GET() {\n  return createSseResponse('events');\n}\n",
        ).unwrap();
        std::fs::write(
            tmp.join("src/app/api/health/route.ts"),
            "export async function GET() {\n  return { ok: true };\n}\n",
        ).unwrap();
        std::fs::write(
            tmp.join("tests/events.test.ts"),
            "import { GET } from '@/app/api/events/route';\nexport async function testEvents() {\n  return await GET();\n}\n",
        ).unwrap();
        std::fs::write(
            tmp.join("tests/health-and-schema.test.ts"),
            "import { GET } from '@/app/api/health/route';\nexport async function testHealth() {\n  return await GET();\n}\n",
        ).unwrap();

        let mut cache = EngineCache::new();
        let doc = graph::get_or_extract(&mut cache, &tmp.to_string_lossy());
        let impact = find_impact_text(&doc, "createSseResponse", 8000);
        assert!(impact.contains("src/app/api/events/route.ts"), "Expected events route in hop1:\n{}", impact);
        assert!(impact.contains("tests/events.test.ts"), "Expected events test in hop2:\n{}", impact);
        assert!(!impact.contains("health-and-schema.test.ts"), "Unrelated health test leaked into SSE hop2:\n{}", impact);
        assert!(!impact.contains("api/health/route.ts"), "Unrelated health route leaked into SSE impact:\n{}", impact);

        // Also verify batch_search appends compact slices next-step hint
        let srch = ops::batch_search(
            &tmp.to_string_lossy(),
            &["text:createSseResponse".to_string()],
            &[],
            20,
            8800,
        );
        let _ = std::fs::remove_dir_all(&tmp);
        assert!(srch.contains("# next: cm_read(op=\"slices\""), "Expected slices hint in search output:\n{}", srch);
    }
}
