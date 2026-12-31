mod cache;
mod extract;
mod graph;
mod mcp;
mod ops;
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
    // Parse global server flags (`--workspace-root`, `--sandbox`) before deciding MCP vs CLI subcommand
    let mut i = 0usize;
    let mut positional: Vec<String> = Vec::new();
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
        let mode = if args.iter().any(|a| a == "--readonly") {
            ServerMode::ReadOnly
        } else if args.iter().any(|a| a == "--minimal") {
            ServerMode::Minimal
        } else {
            ServerMode::Split
        };
        std::process::exit(mcp::run_mcp_stdio(mode));
    }

    let mut cache = EngineCache::new();
    match args[0].as_str() {
        "map" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let (query, cap) = match args.get(2) {
                Some(a2) if a2.parse::<usize>().is_ok() => (None, a2.parse().unwrap_or(DEFAULT_MAX_CHARS)),
                Some(a2) => (
                    if a2.is_empty() { None } else { Some(a2.as_str()) },
                    args.get(3).and_then(|s| s.parse().ok()).unwrap_or(DEFAULT_MAX_CHARS),
                ),
                None => (None, DEFAULT_MAX_CHARS),
            };
            print!("{}", map_cached(&mut cache, root, &[], query, false, cap));
        }
        "callers" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = args.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_callers_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "impact" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = args.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_impact_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "explain" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = args.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", explain_symbol(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "trace" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let start = args.get(2).map(|s| s.as_str()).unwrap_or("");
            let end = args.get(3).map(|s| s.as_str());
            let doc = get_or_extract(&mut cache, root);
            print!("{}", trace_flow(&doc, start, end, 6));
        }
        "importers" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = args.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_importers_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "tests" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let tgt = args.get(2).map(|s| s.as_str()).unwrap_or("");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", find_tests_text(&doc, tgt, DEFAULT_MAX_CHARS));
        }
        "arch" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let focus = args.get(2).map(|s| s.as_str()).unwrap_or("all");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", analyze_architecture(&doc, focus, DEFAULT_MAX_CHARS));
        }
        "search" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let pat = args.get(2).map(|s| s.as_str()).unwrap_or("def ");
            print!("{}", batch_search(root, &[pat.to_string()], &[], 40, DEFAULT_MAX_CHARS));
        }
        "outline" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let paths = if args.len() > 2 { args[2..].to_vec() } else { Vec::new() };
            print!("{}", outline_files(root, &paths, DEFAULT_MAX_CHARS));
        }
        "slices" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let specs = if args.len() > 2 { args[2..].to_vec() } else { Vec::new() };
            print!("{}", slice_targets(&mut cache, root, &specs, DEFAULT_MAX_CHARS));
        }
        "diff" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            print!("{}", git_diff_summary(root, "HEAD", &[], false, false, DEFAULT_MAX_CHARS));
        }
        "dump-symbols" => {
            let root = args.get(1).map(|s| s.as_str()).unwrap_or(".");
            let doc = get_or_extract(&mut cache, root);
            print!("{}", dump_symbols_json(&doc));
        }
        "hook-tail" => {
            let path = args.get(1).map(|s| s.as_str()).unwrap_or("");
            let cap = args.get(2).and_then(|s| s.parse().ok()).unwrap_or(262_144);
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
}
