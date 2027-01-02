use crate::extract::{extract_lua_luau, extract_python_ts, extract_rust_ts, truncate_str};
use crate::graph::{
    analyze_architecture, build_callgraph, find_importers_text, get_or_extract, map_cached,
};
use crate::mcp::{verify_within_workspace_jail, McpSessionState};
use crate::ops::{batch_search, resolve_slice_blocks, GitReadOnlyCmd};
use crate::types::{EngineCache, ProjectIR};
use rustc_hash::{FxHashMap, FxHashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use tree_sitter::Parser;

/// Zero-dependency deterministic SplitMix64 PRNG for reproducible property tests.
struct SplitMix64(u64);

impl SplitMix64 {
    fn new(seed: u64) -> Self {
        Self(seed)
    }
    fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
    fn range(&mut self, lo: usize, hi_excl: usize) -> usize {
        if hi_excl <= lo {
            return lo;
        }
        lo + (self.next_u64() as usize) % (hi_excl - lo)
    }
}

fn make_temp_dir(tag: &str) -> PathBuf {
    static CTR: AtomicU64 = AtomicU64::new(0);
    let n = CTR.fetch_add(1, Ordering::Relaxed);
    let dir = std::env::temp_dir().join(format!(
        "memir_prop_{}_{}_{}",
        tag,
        std::process::id(),
        n
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// Property 1: Slice Dedup Conservation — `[cm_read unchanged]` may NEVER be emitted for any
/// line range `L{s}-L{e}` unless 100% of those lines appeared verbatim in an earlier turn's output.
#[test]
fn prop_slice_dedup_conservation_never_stubs_undelivered_lines() {
    let dir = make_temp_dir("dedup_cons");
    let mut content = String::new();
    for i in 1..=450 {
        content.push_str(&format!(
            "export const line_{:03} = \"payload_segment_{:03}_0123456789abcdef\";\n",
            i, i
        ));
    }
    fs::write(dir.join("big.ts"), &content).unwrap();
    let root = dir.to_string_lossy().to_string();

    for seed in 0x1000u64..0x1040u64 {
        let mut rng = SplitMix64::new(seed);
        let mut cache = EngineCache::new();
        let mut session = McpSessionState::new();
        let mut delivered_lines: FxHashSet<usize> = FxHashSet::default();

        for turn in 0..10 {
            let n_ranges = rng.range(1, 22);
            let mut specs = Vec::with_capacity(n_ranges);
            for _ in 0..n_ranges {
                let s = rng.range(1, 410);
                let len = rng.range(8, 35);
                let e = (s + len).min(450);
                specs.push(format!("big.ts:{}-{}", s, e));
            }
            let max_chars = rng.range(1200, 8800);
            let blocks = resolve_slice_blocks(&mut cache, &root, &specs);
            let out = session.apply_slice_dedup(&root, blocks, max_chars);

            // Check every dedup stub emitted in `out`: every covered line MUST already be in `delivered_lines`!
            for line in out.lines() {
                if let Some(rest) = line.strip_prefix("[cm_read unchanged | slice ") {
                    if let Some((path_rng, _)) = rest.split_once(" | ") {
                        if let Some((_, rng_part)) = path_rng.rsplit_once(":L") {
                            if let Some((s_str, e_str)) = rng_part.split_once("-L") {
                                let s: usize = s_str.parse().unwrap();
                                let e: usize = e_str.parse().unwrap();
                                for lno in s..=e {
                                    assert!(
                                        delivered_lines.contains(&lno),
                                        "REPRO_SEED=0x{:x} turn={}: stub emitted for L{}-L{} but line {} was NEVER delivered verbatim!\nOutput:\n{}",
                                        seed, turn, s, e, lno, out
                                    );
                                }
                            }
                        }
                    }
                } else if let Some((num_part, body)) = line.split_once(": ") {
                    if let Ok(lno) = num_part.trim().parse::<usize>() {
                        let expected = format!(
                            "export const line_{:03} = \"payload_segment_{:03}_0123456789abcdef\";",
                            lno, lno
                        );
                        if body == expected {
                            delivered_lines.insert(lno);
                        }
                    }
                }
            }
        }
    }
    let _ = fs::remove_dir_all(&dir);
}

/// Exact regression for Wave-6 Landmine #2: 25 x ~400B slices under max_chars=5000 drop trailing blocks;
/// subsequent request for dropped block 20 MUST emit full code, never `[cm_read unchanged]`.
#[test]
fn test_dropped_tail_slice_blocks_never_poison_dedup() {
    let dir = make_temp_dir("tail_drop");
    let mut content = String::new();
    for i in 1..=300 {
        content.push_str(&format!(
            "const row_{:03} = '0123456789abcdefghijklmnopqrstuvwxyz_tail_drop_guard';\n",
            i
        ));
    }
    fs::write(dir.join("mod.ts"), &content).unwrap();
    let root = dir.to_string_lossy().to_string();
    let mut cache = EngineCache::new();
    let mut session = McpSessionState::new();

    let specs: Vec<String> = (0..25)
        .map(|i| format!("mod.ts:{}-{}", i * 10 + 1, i * 10 + 8))
        .collect();
    let blocks1 = resolve_slice_blocks(&mut cache, &root, &specs);
    let out1 = session.apply_slice_dedup(&root, blocks1, 5000);
    assert!(!out1.contains("row_201"), "Block 20 should be dropped by max_chars=5000");

    // Request dropped block 20 next turn -> MUST receive full text, NOT unchanged stub!
    let blocks2 = resolve_slice_blocks(&mut cache, &root, &["mod.ts:201-208".to_string()]);
    let out2 = session.apply_slice_dedup(&root, blocks2, 5000);
    assert!(
        out2.contains("row_201") && !out2.contains("[cm_read unchanged"),
        "Dropped tail block falsely poisoned dedup!\n{}",
        out2
    );
    let _ = fs::remove_dir_all(&dir);
}

/// Property 2: Cache Mutation Equivalence — after arbitrary sequences of create / edit / rename / delete,
/// `get_or_extract(&mut warm_cache)` MUST equal cold extraction and leak 0 stale `file_cache` entries.
#[test]
fn prop_cache_mutation_equivalence_rename_and_delete() {
    let dir = make_temp_dir("cache_eq");
    let root = dir.to_string_lossy().to_string();
    let mut rng = SplitMix64::new(0xCAFE_BABE_1501);
    let mut warm_cache = EngineCache::new();

    // Seed 6 initial files
    for i in 0..6 {
        fs::write(
            dir.join(format!("m_{}.py", i)),
            format!("def fn_init_{}(x):\n    return x + {}\n", i, i),
        )
        .unwrap();
    }
    let _ = get_or_extract(&mut warm_cache, &root);

    let snapshot = |doc: &ProjectIR| -> Vec<(String, Vec<String>)> {
        let mut v: Vec<(String, Vec<String>)> = doc
            .files
            .iter()
            .map(|f| {
                (
                    f.rel_path.clone(),
                    f.symbols.iter().map(|s| s.local_key.clone()).collect(),
                )
            })
            .collect();
        v.sort();
        v
    };

    for step in 0..60 {
        let op = rng.range(0, 4);
        let idx = rng.range(0, 10);
        let p = dir.join(format!("m_{}.py", idx));
        match op {
            0 => {
                // Create or overwrite with new symbol
                fs::write(
                    &p,
                    format!("def fn_s{}_{}(v):\n    return v * 2\n", step, idx),
                )
                .unwrap();
            }
            1 => {
                // Rename (`git mv` simulation — preserves exact len & mtime_ns!)
                let dst = dir.join(format!("m_{}.py", rng.range(0, 10)));
                if p.exists() && p != dst {
                    let _ = fs::rename(&p, &dst);
                }
            }
            2 => {
                // Delete file
                let _ = fs::remove_file(&p);
            }
            _ => {
                // Nested dir file create
                let sub = dir.join("pkg");
                let _ = fs::create_dir_all(&sub);
                fs::write(
                    sub.join(format!("sub_{}.py", idx % 4)),
                    format!("def sub_fn_{}_{}():\n    pass\n", step, idx),
                )
                .unwrap();
            }
        }
        // Bust the 1500ms fast-TTL window so we test signature + incremental cache reconciliation directly
        warm_cache.last_verified_ms = 0;
        let warm_doc = get_or_extract(&mut warm_cache, &root);
        let mut cold_cache = EngineCache::new();
        let cold_doc = get_or_extract(&mut cold_cache, &root);
        assert_eq!(
            snapshot(&warm_doc),
            snapshot(&cold_doc),
            "step={}: warm cache diverged from cold extraction!",
            step
        );
        assert_eq!(
            warm_cache.file_cache.len(),
            cold_doc.files.len(),
            "step={}: file_cache leaked deleted entries ({} vs {})",
            step,
            warm_cache.file_cache.len(),
            cold_doc.files.len()
        );
    }
    let _ = fs::remove_dir_all(&dir);
}

/// Property 3: `GitReadOnlyCmd::parse` — 100% blocking of destructive/write/secret flags & safe quoted queries.
#[test]
fn test_git_readonly_cmd_blocks_jailbreaks_and_allows_quoted_queries() {
    let must_block = [
        "branch -D main",
        "branch -d feature",
        "branch -m old new",
        "branch -M old new",
        "branch -f main HEAD~1",
        "branch new_branch_name",
        "branch --delete main",
        "diff --output=clobber.txt",
        "diff --output clobber.txt",
        "diff -o clobber.txt",
        "diff -oclobber.txt",
        "diff --ext-diff",
        "diff --no-index /etc/passwd /etc/hosts",
        "show HEAD:.env",
        "show :0:.env",
        "show :1:.env",
        "show :0:secrets/id_rsa",
        "show origin/main:config/.env.production",
        "show HEAD:secrets/id_rsa",
        "log -p -- .env",
        "log -p -n 1 -- :(top).env",
        "diff HEAD~1 -- :(icase).env",
        "diff HEAD~1 -- :/.env",
        "log -c core.pager=evil",
        "status --git-dir=/tmp/evil",
        "status --work-tree=/",
        "reset --hard",
        "checkout -- .",
        "push origin main",
        "log --grep=\"unclosed quote",
        "",
    ];
    for q in must_block {
        assert!(
            GitReadOnlyCmd::parse(q).is_err(),
            "SECURITY FAILURE: dangerous git query was NOT blocked: '{}'",
            q
        );
    }

    let must_allow = [
        "status --short",
        "log --oneline -n 10",
        "log --grep=\"race condition\" -n 5",
        "log --grep='fix parser' --stat",
        "diff --stat HEAD~1",
        "show HEAD:src/app.ts",
        "branch --list",
        "branch -a -v",
        "branch --show-current",
        "rev-parse --abbrev-ref HEAD",
    ];
    for q in must_allow {
        let parsed = GitReadOnlyCmd::parse(q);
        assert!(
            parsed.is_ok(),
            "Safe read-only git query was falsely blocked: '{}' -> {:?}",
            q,
            parsed.err()
        );
    }
    let quoted = GitReadOnlyCmd::parse("log --grep=\"race condition\" -n 5").unwrap();
    assert_eq!(quoted.args, vec!["log", "--grep=race condition", "-n", "5"]);
}

/// Property 4: `WorkspaceJail` blocks all `..` escapes and handles Windows verbatim `\\?\` & relative subdirs.
#[test]
fn test_workspace_jail_blocks_traversal_and_resolves_relative() {
    let dir = make_temp_dir("jail");
    let sub = dir.join("packages").join("api");
    fs::create_dir_all(&sub).unwrap();
    let outside = dir.parent().unwrap().join("outside_secret_dir");

    assert!(verify_within_workspace_jail(&dir, std::path::Path::new("packages/api")).is_ok());
    assert!(verify_within_workspace_jail(&dir, std::path::Path::new("packages/nonexistent_sub")).is_ok());
    assert!(verify_within_workspace_jail(&dir, &sub).is_ok());

    assert!(verify_within_workspace_jail(&dir, std::path::Path::new("..")).is_err());
    assert!(verify_within_workspace_jail(&dir, std::path::Path::new("packages/../../outside")).is_err());
    assert!(verify_within_workspace_jail(&dir, &outside).is_err());

    let _ = fs::remove_dir_all(&dir);
}

/// Wave-6 Landmine #4: Python AST extractor walks `elif`/`else`/`except`/`finally`/`match` & parses imports/aliases.
#[test]
fn test_python_control_flow_defs_and_imports_graph() {
    let src = r#"
import pkg.alpha as alp
from pkg.beta import compute as calc, helper

if True:
    def in_if():
        return calc()
elif False:
    def in_elif():
        return alp.run()
else:
    def in_else():
        return helper()

try:
    def in_try():
        pass
except ImportError:
    def in_except():
        pass
finally:
    def in_finally():
        pass
"#;
    let mut parser = Parser::new();
    let irf = extract_python_ts("app.py", src, src.len() as u64, 1, &mut parser);
    let syms: Vec<&str> = irf.symbols.iter().map(|s| s.name.as_str()).collect();
    for expected in ["in_if", "in_elif", "in_else", "in_try", "in_except", "in_finally"] {
        assert!(
            syms.contains(&expected),
            "Missing Python control-flow def '{}' in {:?}",
            expected,
            syms
        );
    }
    assert!(
        irf.imports.contains(&"pkg.alpha".to_string()) && irf.imports.contains(&"pkg.beta".to_string()),
        "Expected clean Python module imports, got {:?}",
        irf.imports
    );
    assert_eq!(irf.import_aliases.get("alp").map(|s| s.as_str()), Some("pkg.alpha"));
    assert_eq!(irf.import_aliases.get("calc").map(|s| s.as_str()), Some("pkg.beta"));
}

/// Wave-6 Landmine #5: Rust `use_declaration` feeds `importers:` & `cycles` accurately.
#[test]
fn test_rust_use_declarations_enable_importers_and_cycles() {
    let src_a = r#"
use crate::b::{beta_fn, BetaStruct as BS};

pub fn alpha_fn() {
    beta_fn();
}
"#;
    let src_b = r#"
use crate::a::alpha_fn;

pub struct BetaStruct;
pub fn beta_fn() {
    alpha_fn();
}
"#;
    let mut parser = Parser::new();
    let fa = extract_rust_ts("src/a.rs", src_a, src_a.len() as u64, 1, &mut parser);
    let fb = extract_rust_ts("src/b.rs", src_b, src_b.len() as u64, 1, &mut parser);
    assert!(fa.imports.iter().any(|i| i.contains("b")), "fa imports: {:?}", fa.imports);
    assert_eq!(fa.import_aliases.get("BS").map(|s| s.as_str()), Some("./b"));

    let mut doc = ProjectIR {
        root: "crate_test".to_string(),
        files: vec![fa, fb],
        by_id: FxHashMap::default(),
        route_index: FxHashMap::default(),
        doc_cfg_count: 0,
        total_raw_bytes: 0,
        total_symbols: 0,
        total_edges: 0,
    };
    build_callgraph(&mut doc);
    let imps = find_importers_text(&doc, "b", 4000);
    assert!(imps.contains("src/a.rs"), "Expected src/a.rs in importers:b, got:\n{}", imps);
    let cyc = analyze_architecture(&doc, "cycles", 4000);
    assert!(
        (cyc.contains("a -> b") || cyc.contains("b -> a")) && !cyc.contains("0 detected"),
        "Expected Rust import cycle a <-> b, got:\n{}",
        cyc
    );
}

/// Wave-6 Landmine #6: Luau full-file token-stream handles `--[=[`, backticks, multiline `if`-expressions, generics.
#[test]
fn test_luau_token_stream_torture_cases() {
    let src = r#"
local BuffRegistryService = require(game.ServerScriptService:WaitForChild("BuffRegistryService"))
local ok, ExtraMod = pcall(require, script.Parent.ExtraMod)

--[=[
    function FakeInsideLongComment(a, b)
        return a + b
    end
]=]

local Service = {}

function Service:ApplyBuff<T>(unit: T, flag: boolean): (boolean, string)
    local label = `Broly ({if flag then "LSSJ" else "Base"})`
    local mult =
        if flag then 1.5
        elseif unit then 1.2
        else 1.0
    local bonus =
        if mult > 1.0 then 10
        else 0
    if mult > 1.0 then
        BuffRegistryService:SetModifier(unit, bonus)
    end
    repeat
        bonus -= 1
    until bonus <= 0
    return true, label
end

local function SurvivedAfterMultilineIf(x: number): number
    return Service:ApplyBuff(x, true)
end

Service.OnTick = function(dt: number)
    SurvivedAfterMultilineIf(dt)
end

return Service
"#;
    let irf = extract_lua_luau("Server/Combat.luau", "luau", src, src.len() as u64, 1);
    let keys: Vec<&str> = irf.symbols.iter().map(|s| s.local_key.as_str()).collect();
    assert!(
        !keys.iter().any(|k| k.contains("FakeInsideLongComment")),
        "Long comment `--[=[` leaked fake symbol: {:?}",
        keys
    );
    assert!(
        keys.contains(&"Service.ApplyBuff")
            && keys.contains(&"SurvivedAfterMultilineIf")
            && keys.contains(&"Service.OnTick"),
        "Luau token-stream missed real functions after multiline if-exprs: {:?}",
        keys
    );
    assert!(
        irf.imports.contains(&"BuffRegistryService".to_string())
            && irf.imports.contains(&"ExtraMod".to_string()),
        "Luau requires missed: {:?}",
        irf.imports
    );
    let apply = irf.symbols.iter().find(|s| s.local_key == "Service.ApplyBuff").unwrap();
    let survived = irf.symbols.iter().find(|s| s.local_key == "SurvivedAfterMultilineIf").unwrap();
    assert!(
        apply.end_line < survived.start_line,
        "ApplyBuff end_line ({}) overran SurvivedAfterMultilineIf start_line ({})!",
        apply.end_line,
        survived.start_line
    );
    assert!(
        apply.raw_calls.iter().any(|c| c.contains("SetModifier")),
        "Expected SetModifier call in ApplyBuff, got {:?}",
        apply.raw_calls
    );
}

/// Wave-6 Landmine #8 (Rust UX): single-file `map` promotes monolith >512KB to full section map,
/// and `batch_search` surfaces skipped oversize files instead of silent `(no matches)`.
#[test]
fn test_single_file_monolith_map_and_search_oversize_diagnostic() {
    let dir = make_temp_dir("monolith");
    let mut big = String::with_capacity(560_000);
    for i in 0..12 {
        big.push_str(&format!("export function handler_{}(x: number) {{\n  return x + {};\n}}\n", i, i));
    }
    // Pad past 512KB MAX_FILE_BYTES
    let pad = "// ".to_string() + &"x".repeat(100) + "\n";
    while big.len() < 540_000 {
        big.push_str(&pad);
    }
    big.push_str("export function hiddenTailSentinel() { return 'MONOLITH_TAIL_NEEDLE'; }\n");
    fs::write(dir.join("monolith.ts"), &big).unwrap();
    let root = dir.to_string_lossy().to_string();

    // 1. Broad search without explicit path must warn about skipped >512KB file instead of silent `(no matches)`
    let search_out = batch_search(&root, &["text:MONOLITH_TAIL_NEEDLE".to_string()], &[], 20, 4000);
    assert!(
        search_out.contains("skipped 1 file(s) >512KB") && search_out.contains("monolith.ts"),
        "Expected oversize diagnostic, got:\n{}",
        search_out
    );

    // 2. Explicit single-file `op="map"` promotes to full section map showing all handlers + tail sentinel!
    let mut cache = EngineCache::new();
    let map_out = map_cached(&mut cache, &root, &["monolith.ts".to_string()], None, false, 8000);
    assert!(
        map_out.contains("handler_0")
            && map_out.contains("handler_11")
            && map_out.contains("hiddenTailSentinel"),
        "Single-file monolith map failed to promote to full section map:\n{}",
        map_out
    );
    let _ = fs::remove_dir_all(&dir);
}

/// Property 5: UTF-8 / CRLF / Vietnamese / Luau fuzzing — 0 panics across 250 random inputs.
#[test]
fn prop_utf8_truncate_and_luau_fuzzer_zero_panics() {
    let alphabet = [
        "function ", "end ", "if ", "then ", "else ", "--[=[", "]=]", "`hello {x}`", "\"lỗi vặt\"",
        "'a\\''", "\r\n", "\n", "🔥", "Tiếng Việt ", "local ", "repeat ", "until ", "(", ")", "=",
    ];
    let mut rng = SplitMix64::new(0xDEAD_BEEF_2027);
    for _ in 0..250 {
        let n_toks = rng.range(1, 35);
        let mut s = String::new();
        for _ in 0..n_toks {
            s.push_str(alphabet[rng.range(0, alphabet.len())]);
        }
        let cap = rng.range(0, s.len() + 16);
        let t = truncate_str(&s, cap);
        assert!(t.len() <= cap, "truncate_str exceeded byte cap ({} > {})", t.len(), cap);
        let _ = extract_lua_luau("fuzz.luau", "luau", &s, s.len() as u64, 1);
    }
}
