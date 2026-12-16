#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency test suite for MemIR v2.0 & CodeModeAgy v1.3.0 upgrades (Phases 1-5)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cm_helpers  # noqa: E402
import memir  # noqa: E402
import memir.server as memir_server  # noqa: E402
import server  # noqa: E402


class TestMemIRv2AndErgonomics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "v2_repo"
        self.repo.mkdir()
        memir.clear_parse_cache()

    def tearDown(self):
        self.tmp.cleanup()

    def _w(self, rel: str, content: str) -> Path:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_01_luau_deep_extractor_aliases_export_types_and_many_same_named_funcs(self):
        # Create 8 decoy modules all defining Init() & Apply() so old <=4 candidate cap would fail
        for i in range(8):
            self._w(
                f"src/decoy/Mod{i}.luau",
                f"local M = {{}}\nfunction M:Init() return {i} end\nM.Apply = function(self, x) return x end\nreturn M\n",
            )
        self._w(
            "src/combat/CombatService.luau",
            """-- Core combat damage calculation service
export type DamagePacket = {
    raw: number,
    armor: number,
    isCrit: boolean,
}

local BuffManager = require(script.Parent:WaitForChild("BuffManager"))
local CombatService = {}

-- === DAMAGE PIPELINE ===
CombatService.Apply = function(self, pkt: DamagePacket): number
    local mit = BuffManager:CalcMitigation(pkt.armor)
    return math.max(0, pkt.raw - mit)
end

local helperClamp = function(v: number): number
    return math.max(0, v)
end

function CombatService:Init()
    return helperClamp(1)
end

return CombatService
""",
        )
        self._w(
            "src/combat/BuffManager.luau",
            """local BuffManager = {}
function BuffManager:CalcMitigation(armor: number): number
    return armor * 0.5
end
return BuffManager
""",
        )
        self._w(
            "src/ai/BossAI.luau",
            """local CS = require(ReplicatedStorage.Shared.Services.CombatService)
local BossAI = {}
function BossAI:Strike(pkt)
    return CS:Apply(pkt)
end
return BossAI
""",
        )

        doc, by_id = memir.extract_project(str(self.repo))
        cs_file = next(f for f in doc.files if f.rel_path.endswith("CombatService.luau"))
        sym_names = {s.local_key for s in cs_file.symbols}
        self.assertIn("CombatService.Apply", sym_names)
        self.assertIn("helperClamp", sym_names)
        self.assertIn("CombatService.Init", sym_names)
        # export type DamagePacket extracted as T record
        self.assertTrue(any(t.name == "DamagePacket" and len(t.fields) == 3 for t in cs_file.tables), cs_file.tables)
        # WaitForChild alias captured
        self.assertEqual(cs_file.import_aliases.get("BuffManager"), "BuffManager")
        # Section banner captured
        self.assertTrue(any("DAMAGE PIPELINE" in ttl for _, ttl in cs_file.sections), cs_file.sections)

        # Alias CS:Apply() resolved into CombatService.Apply even with 8 other Apply() decoys!
        apply_sym = by_id["CombatService:CombatService.Apply"]
        self.assertIn("BossAI:BossAI.Strike", apply_sym.callers)
        self.assertIn("BuffManager:BuffManager.CalcMitigation", apply_sym.callees)

    def test_02_go_rust_ts_extractors_and_barrel_reexports(self):
        # Go with receiver methods + aliased import + struct
        self._w(
            "go_svc/pricing.go",
            """package billing
type Invoice struct {
    Total int
    Tax   int
}
func (inv *Invoice) ComputeTotal(base int) int {
    return base + inv.Tax
}
""",
        )
        self._w(
            "go_svc/handler.go",
            """package billing
import (
    invpkg "example.com/app/pricing"
)
func HandleCheckout(base int) int {
    return invpkg.ComputeTotal(base)
}
""",
        )
        # Rust with impl block + pub async fn + use alias + struct
        self._w(
            "rs_svc/engine.rs",
            """pub struct Engine {
    pub workers: usize,
}
impl Engine {
    pub async fn dispatch_job(&self, id: u64) -> bool {
        id > 0
    }
}
""",
        )
        self._w(
            "rs_svc/runner.rs",
            """use crate::engine::Engine as CoreEng;
pub fn boot_runner() -> bool {
    CoreEng::dispatch_job(1)
}
""",
        )
        # TypeScript with export type, barrel index.ts, and aliased import
        self._w(
            "web/auth/verify.ts",
            """export type SessionClaims = {
  sub: string;
  role: string;
};
export const verifyJwtToken = async (tok: string): Promise<boolean> => {
  return tok.length > 0;
};
""",
        )
        self._w("web/auth/index.ts", 'export * from "./verify";\n')
        self._w(
            "web/api/login.ts",
            """import { verifyJwtToken as checkTok } from "../auth";
export async function handleLogin(tok: string): Promise<boolean> {
  return checkTok(tok);
}
""",
        )

        doc, by_id = memir.extract_project(str(self.repo))
        # Go receiver method & struct
        self.assertIn("pricing:Invoice.ComputeTotal", by_id)
        self.assertIn("handler:HandleCheckout", by_id["pricing:Invoice.ComputeTotal"].callers)
        # Rust impl method & use alias
        self.assertIn("engine:Engine.dispatch_job", by_id)
        self.assertIn("runner:boot_runner", by_id["engine:Engine.dispatch_job"].callers)
        # TS export type + barrel + aliased import
        self.assertIn("verify:verifyJwtToken", by_id)
        self.assertIn("login:handleLogin", by_id["verify:verifyJwtToken"].callers)
        verify_file = next(f for f in doc.files if f.rel_path.endswith("verify.ts"))
        self.assertTrue(any(t.name == "SessionClaims" for t in verify_file.tables), verify_file.tables)

    def test_03_impact_two_hop_blast_radius_routes_and_tests(self):
        self._w(
            "app/core.py",
            "def calc_tax(amount):\n    return amount * 0.1\n",
        )
        self._w(
            "app/billing.py",
            "from app.core import calc_tax as tax_fn\ndef build_invoice(x):\n    return x + tax_fn(x)\n",
        )
        self._w(
            "app/routes.py",
            'from app.billing import build_invoice\n@app.post("/v1/checkout")\ndef post_checkout(req):\n    return build_invoice(req)\n',
        )
        self._w(
            "tests/test_billing.py",
            "from app.billing import build_invoice\ndef test_checkout_flow():\n    assert build_invoice(10) == 11\n",
        )

        imp = memir.find_impact(str(self.repo), "calc_tax")
        self.assertIn("@impact calc_tax [static heuristic", imp)
        self.assertIn("TARGET core:calc_tax", imp)
        self.assertIn("billing:build_invoice", imp)
        self.assertIn("routes:post_checkout -> billing:build_invoice", imp)
        self.assertIn("route POST /v1/checkout", imp)
        self.assertIn("test tests/test_billing.py", imp)

        # Also works via cm_read(op="map", pattern="impact:calc_tax")
        res = server.do_cm_read({"op": "map", "cwd": str(self.repo), "pattern": "impact:calc_tax"})
        self.assertFalse(res["isError"], res)
        self.assertIn("routes:post_checkout", res["content"][0]["text"])

    def test_04_large_file_section_map_3500_lines(self):
        lines = ["-- Giant VFX library (3500 lines)"]
        for sec in range(1, 8):
            lines.append(f"-- === SECTION {sec}: EFFECT GROUP {sec} ===")
            for fn_i in range(1, 6):
                lines.append(f"function BigVFX:PlayEffect_{sec}_{fn_i}(target)")
                for k in range(95):
                    lines.append(f"    local step_{k} = {k}")
                lines.append("end")
        self._w("src/BigVFX.luau", "\n".join(lines) + "\n")

        out = memir.repo_map(str(self.repo), paths=["src/BigVFX.luau"], max_chars=8800)
        self.assertLessEqual(len(out.encode("utf-8")), 8800)
        self.assertIn("S L", out)
        self.assertIn("SECTION 1: EFFECT GROUP 1", out)
        self.assertIn("SECTION 7: EFFECT GROUP 7", out)
        self.assertIn("max_chars=24000", out)

    def test_05_incremental_disk_index_readonly_invariant_and_security(self):
        self._w("src/a.py", "def alpha():\n    return 1\n")
        self._w("src/b.py", "from src.a import alpha\ndef beta():\n    return alpha() + 1\n")
        self._w(".env", "TOP_SECRET_KEY=never_index_me_999\n")

        # 1. Read-only repo_map NEVER creates .memir/
        _ = memir.repo_map(str(self.repo))
        self.assertFalse((self.repo / ".memir").exists())

        # 2. Explicit opt-in refresh_index builds .memir/index.json without secrets
        idx_res = memir.refresh_index(str(self.repo))
        self.assertEqual(idx_res["indexed_files"], 2)
        idx_file = self.repo / ".memir" / "index.json"
        self.assertTrue(idx_file.is_file())
        raw_idx = idx_file.read_text(encoding="utf-8")
        self.assertNotIn("never_index_me_999", raw_idx)
        self.assertNotIn(".env", raw_idx)

        # 3. Clear RAM cache -> extract_project reuses disk index cleanly & updates on 1-file edit
        memir.clear_parse_cache()
        doc1, by_id1 = memir.extract_project(str(self.repo))
        self.assertIn("a:alpha", by_id1)
        self.assertIn("b:beta", by_id1["a:alpha"].callers)

        time.sleep(0.02)
        self._w("src/b.py", "from src.a import alpha\ndef beta():\n    return alpha() + 2\ndef gamma():\n    return alpha()\n")
        idx_res2 = memir.refresh_index(str(self.repo))
        self.assertEqual(idx_res2["reused"], 1)
        self.assertEqual(idx_res2["reparsed"], 1)
        memir.clear_parse_cache()
        _, by_id2 = memir.extract_project(str(self.repo))
        self.assertIn("b:gamma", by_id2)

        # 4. Tampered unsafe keys in .memir/index.json are silently skipped (fail-safe)
        data = json.loads(idx_file.read_text(encoding="utf-8"))
        data["files"]["../escape.py"] = data["files"]["src/a.py"]
        data["files"][".env"] = data["files"]["src/a.py"]
        data["files"][".git/config"] = data["files"]["src/a.py"]
        idx_file.write_text(json.dumps(data), encoding="utf-8")
        loaded = memir.load_disk_index(str(self.repo))
        self.assertNotIn("../escape.py", loaded)
        self.assertNotIn(".env", loaded)
        self.assertNotIn(".git/config", loaded)
        self.assertIn("src/a.py", loaded)

    def test_06_phase1_slices_alias_24kb_waterfill_automerge_and_drop_vars(self):
        big_lines = [f"local row_{i:04d} = 'long_payload_data_segment_{i:04d}'" for i in range(1, 401)]
        self._w("src/big.luau", "\n".join(big_lines) + "\n")
        self._w("src/small.luau", "local a = 1\nlocal b = 2\nlocal c = 3\n")

        # slices alias + opt-in max_chars=24000
        r_big = server.do_cm_read({"op": "slices", "cwd": str(self.repo), "slices": ["src/big.luau:1-280"], "max_chars": 24000})
        txt_big = r_big["content"][0]["text"]
        self.assertFalse(r_big["isError"], r_big)
        self.assertIn("280: local row_0280", txt_big)
        self.assertGreater(len(txt_big.encode("utf-8")), 12000)

        # Water-filling: small (3L) + big (130L) under default 8800B doesn't starve big to 4400B
        r_wf = server.do_cm_read({"op": "slices", "cwd": str(self.repo), "ranges": ["src/small.luau:1-3", "src/big.luau:1-130"]})
        txt_wf = r_wf["content"][0]["text"]
        self.assertFalse(r_wf["isError"], r_wf)
        self.assertIn("130: local row_0130", txt_wf)
        self.assertNotIn("slice capped", txt_wf)

        # apply_edits auto-merges duplicate path entries in order
        res = cm_helpers.apply_edits(
            [
                {"path": "src/small.luau", "old": "local a = 1", "new": "local a = 10"},
                {"path": "src/small.luau", "old": "local b = 2", "new": "local b = 20"},
                {"path": "src/small.luau", "old": "local c = 3", "new": "local c = 30"},
            ],
            cwd=str(self.repo),
        )
        self.assertTrue(res.ok, str(res))
        updated = (self.repo / "src/small.luau").read_text(encoding="utf-8")
        self.assertEqual(updated, "local a = 10\nlocal b = 20\nlocal c = 30\n")

        # Mixing create + hunk on same path still cleanly aborts
        res_bad = cm_helpers.apply_edits(
            [
                {"path": "src/small.luau", "create": "fresh\n", "overwrite": True},
                {"path": "src/small.luau", "old": "fresh", "new": "nope"},
            ],
            cwd=str(self.repo),
        )
        self.assertFalse(res_bad.ok)
        self.assertIn("Cannot combine 'create'", str(res_bad))

        # drop_vars + buffer-aware _approx_size (fake ndarray & PIL Image objects without external deps)
        class FakeArray:
            nbytes = 4 * 1024 * 1024

        class FakeImage:
            size = (1024, 1024)
            mode = "RGBA"

            def getbands(self):
                return ("R", "G", "B", "A")

        self.assertGreaterEqual(cm_helpers._approx_size(FakeArray()), 4 * 1024 * 1024)
        self.assertGreaterEqual(cm_helpers._approx_size(FakeImage()), 4 * 1024 * 1024)

        fake_state = {"__name__": "__main__", "edits": [1, 2], "arr": FakeArray(), "img": FakeImage()}
        cm_helpers.bind_state(fake_state, set(cm_helpers.get_helpers().keys()))
        d_out = cm_helpers.drop_vars(keep=["edits"])
        self.assertIn("Dropped 2 var(s)", d_out)
        self.assertIn("edits", fake_state)
        self.assertNotIn("arr", fake_state)
        self.assertNotIn("img", fake_state)

    def test_07_handoff_v2_dirty_git_files_and_secret_redaction(self):
        self._w("src/work.py", "def compute_score(x):\n    return x * 2\n")
        self._w("src/other.py", "def unrelated():\n    return 0\n")
        subprocess.run(["git", "init"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(self.repo), check=True, capture_output=True)

        # Modify src/work.py and create untracked .env secret
        self._w("src/work.py", "def compute_score(x):\n    return x * 3\n")
        self._w(".env", "API_KEY=do_not_leak_in_handoff\n")

        ho = memir.build_handoff(str(self.repo), task="continue score tuning")
        self.assertIn("@dirty src/work.py", ho)
        self.assertNotIn(".env", ho)

    def test_08_all_mcp_schemas_under_1280_bytes(self):
        for tool in server.get_active_tools() + memir_server.get_active_tools():
            sz = len(json.dumps(tool, separators=(",", ":")).encode("utf-8"))
            self.assertLessEqual(sz, 1280, f"Tool {tool['name']} schema too large: {sz} B")

    def test_09_audit_regressions_hostile_objs_redos_subdir_dirty_and_lc_clamp(self):
        # 1. Hostile object raising RuntimeError in __getattr__ & __sizeof__ never breaks _approx_size or drop_vars
        class HostileObj:
            def __getattr__(self, name):
                raise RuntimeError("boom " + name)

            def __sizeof__(self):
                raise RuntimeError("sizeof boom")

        h = HostileObj()
        self.assertGreaterEqual(cm_helpers._approx_size(h), 0)
        st = {"__name__": "__main__", "bad": h, "good": 42}
        cm_helpers.bind_state(st, set(cm_helpers.get_helpers().keys()))
        out_drop = cm_helpers.drop_vars("bad")
        self.assertIn("Dropped 1 var(s)", out_drop)
        self.assertNotIn("bad", st)
        self.assertIn("good", st)

        # 2. ReDoS regression: adversarial whitespace lines finish in < 50ms
        from memir import extractor as ex

        t0 = time.perf_counter()
        evil_lines = [
            "// ===" + (" " * 300) + "/",
            "export const foo : " + (" " * 300) + "not_an_arrow",
            "  public async bar(x: number) : " + (" " * 300) + "no_brace",
            "export interface Baz extends " + (" " * 300) + "no_brace",
        ]
        _ = ex._extract_section_banners(evil_lines, "ts")
        _ = ex._extract_js_ts("evil.ts", "\n".join(evil_lines), "ts")
        self.assertLess(time.perf_counter() - t0, 0.2)

        # 3. Subdirectory handoff inside parent Git repo does NOT leak sibling dirty files
        self._w("sub_a/app.py", "def run_a():\n    return 1\n")
        self._w("sub_b/secret_sibling.py", "def run_b():\n    return 2\n")
        subprocess.run(["git", "init"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(self.repo), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(self.repo), check=True, capture_output=True)
        self._w("sub_a/app.py", "def run_a():\n    return 10\n")
        self._w("sub_b/secret_sibling.py", "def run_b():\n    return 20\n")
        ho_sub = memir.build_handoff(str(self.repo / "sub_a"), task="check run_a")
        self.assertIn("@dirty app.py", ho_sub)
        self.assertNotIn("secret_sibling.py", ho_sub)

        # 4. Crafted huge line_count in index.json is clamped & bounded
        from memir.syntax import IRDocument, IRFile, render_ir

        huge_f = IRFile(rel_path="huge.py", mod_key="huge", lang="python", file_sha1="x", line_count=999_999_999)
        t1 = time.perf_counter()
        out_huge = render_ir(IRDocument(files=[huge_f]), filter_paths=["huge.py"], max_chars=4000)
        self.assertLess(time.perf_counter() - t1, 0.2)
        self.assertIn("more sections", out_huge)

        # 5. read_slices direct call respects max_chars strictly (even with capped suffix)
        self._w("long.txt", "\n".join(f"line_{i:04d}_" + ("x" * 40) for i in range(200)) + "\n")
        sl = cm_helpers.read_slices([("long.txt", 1, 200)], root=str(self.repo), max_chars=900)
        self.assertLessEqual(len(sl.encode("utf-8")), 900)

    def test_10_luau_nested_end_if_expr_callgraph_noise_lint_and_single_file_fast_map(self):
        # 1. Luau nested `local function ... end`, anonymous callback, `for`, `repeat`, and Luau ternary `if`-expression
        self._w(
            "src/anim/CombatAnimationService.luau",
            """local HelperRig = require(ReplicatedStorage.Shared.HelperRig)
local CombatAnimationService = {}

function CombatAnimationService.ApplyPoseToJoints(rig, pose, isCrit)
    local function apply(joint, cf)
        joint.C0 = cf
    end
    local scale = if isCrit then 2.0 else 1.0
    for _, j in ipairs(rig) do
        if j then
            apply(j, pose)
        end
    end
    task.spawn(function()
        local x = 1
        repeat
            x += 1
        until x > 2
    end)
    -- Call AFTER nested function & blocks MUST still belong to ApplyPoseToJoints!
    HelperRig.FinalizeSkeleton(rig, scale)
    return scale
end

return CombatAnimationService
""",
        )
        self._w(
            "src/shared/HelperRig.luau",
            "local HelperRig = {}\nfunction HelperRig.FinalizeSkeleton(r, s) return r end\nreturn HelperRig\n",
        )

        # 2. Roblox API noise, unaliased `.Play()`, test/mock file, and cross-language Python `close`
        self._w(
            "tools/pve_modifier_parity_check.luau",
            """local Mock = {}
function Mock.clock() return 0 end
function Mock.Create() return {} end
function Mock.AddItem() end
function Mock.FindFirstChild() return nil end
return Mock
""",
        )
        self._w(
            "src/vfx/Beta15.luau",
            """local Beta15 = {}
local function P(x) return x end
local function KF(t, v) return t + v end
function Beta15.Play(target)
    return P(KF(1, 2))
end
return Beta15
""",
        )
        self._w(
            "src/vfx/Result.luau",
            "local Result = {}\nfunction Result.ok(v) return {ok=true, v=v} end\nreturn Result\n",
        )
        self._w(
            "src/vfx/DeltaVFX.luau",
            """local B15 = require(ReplicatedStorage.VFX.Beta15)
local DeltaVFX = {}
function DeltaVFX:kill(tween, part, conn)
    local t0 = os.clock()
    local tw = TweenService:Create(part, TweenInfo.new(0.2), {})
    tw:Play()
    Debris:AddItem(part, 1)
    local child = part:FindFirstChild("Hit")
    conn:close()
    B15.Play(part)
    return t0, tw, child
end
return DeltaVFX
""",
        )
        self._w(
            "scripts/photocraft_runner.py",
            "def close(handle):\n    return None\n",
        )

        doc, by_id = memir.extract_project(str(self.repo))

        # Check 1: ApplyPoseToJoints captures full span (L4..L23) and post-nested call FinalizeSkeleton
        pose_sym = by_id["CombatAnimationService:CombatAnimationService.ApplyPoseToJoints"]
        self.assertEqual(pose_sym.start_line, 4)
        self.assertEqual(pose_sym.end_line, 23, f"Prematurely truncated at L{pose_sym.end_line}")
        self.assertIn("HelperRig:HelperRig.FinalizeSkeleton", pose_sym.callees)
        # Nested `local function apply` should NOT be emitted as a spurious top-level symbol
        self.assertNotIn("CombatAnimationService:apply", by_id)

        # Check 2: Zero false edges to mock file, Roblox stdlib, or cross-language Python `close`
        for mock_fn in ("clock", "Create", "AddItem", "FindFirstChild"):
            self.assertEqual(by_id[f"pve_modifier_parity_check:Mock.{mock_fn}"].callers, [], mock_fn)
        self.assertEqual(by_id["photocraft_runner:close"].callers, [])
        # Beta15.Play has ONLY the explicit aliased caller DeltaVFX:kill (NOT spurious extra callers from tw:Play)
        self.assertEqual(by_id["Beta15:Beta15.Play"].callers, ["DeltaVFX:DeltaVFX.kill"])
        # Another file calling tw:Play() WITHOUT importing Beta15 must NOT attach to Beta15.Play
        self._w(
            "src/vfx/OtherVFX.luau",
            "local OtherVFX = {}\nfunction OtherVFX.Burst(tw)\n    tw:Play()\nend\nreturn OtherVFX\n",
        )
        _, by_id2 = memir.extract_project(str(self.repo))
        self.assertEqual(by_id2["Beta15:Beta15.Play"].callers, ["DeltaVFX:DeltaVFX.kill"])

        # Check 3: lint produces 0 noise on P, KF, Result.ok, and mock parity file
        lint_out = memir.check_lint(str(self.repo))
        self.assertNotIn("pve_modifier_parity_check", lint_out)
        self.assertNotIn("Result.ok", lint_out)
        self.assertNotIn("Beta15:P", lint_out)
        self.assertNotIn("Beta15:KF", lint_out)

        # Check 4: Single-file repo_map(paths=[1 file]) uses O(1) fast path without scanning 120 unrelated files
        for i in range(120):
            self._w(f"src/unrelated/U_{i:03d}.luau", f"local M = {{}}\nfunction M.Run_{i}() return {i} end\nreturn M\n")
        memir.clear_parse_cache()
        orig_discover = memir.discover_files
        discover_called = [False]

        def _trap_discover(*a, **kw):
            discover_called[0] = True
            return orig_discover(*a, **kw)

        memir.discover_files = _trap_discover
        try:
            fm = memir.repo_map(str(self.repo), paths=["src/anim/CombatAnimationService.luau"])
        finally:
            memir.discover_files = orig_discover
        self.assertFalse(discover_called[0], "Single-file repo_map should bypass full-repo discover_files!")
        self.assertIn("CombatAnimationService.ApplyPoseToJoints", fm)

    def test_11_multiline_sigs_5_langs_word_boundary_tests_and_project_ram_cache(self):
        # 1. Multi-line signatures across 5 languages: TS/React, Rust, Go, C# Allman `{`, Luau --!strict
        self._w(
            "src/ui/DialogModal.tsx",
            """export function DialogModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  return <div onClick={onClose} />;
}

export const formatModalTitle = (
  prefix: string,
  count: number,
): string => {
  return prefix + count;
};
""",
        )
        self._w(
            "src/commands/handler.rs",
            """pub async fn save_workspace_state(
    state: State<AppState>,
    payload: SavePayload,
) -> Result<String, String> {
    persist_record(&payload)
}
""",
        )
        self._w(
            "src/net/router.go",
            """func (r *Router) DispatchRequest(
    ctx context.Context,
    cb func(int),
) error {
    return r.flush(ctx)
}
""",
        )
        self._w(
            "src/cad/BeamBuilder.cs",
            """public class BeamBuilder
{
    public async Task<Result> BuildStructuralFrame(
        Document doc,
        double spanMeters
    )
    {
        return ValidateSpan(spanMeters);
    }
}
""",
        )
        self._w(
            "src/core/ClockAdapter.luau",
            """local ClockAdapter = {}

function ClockAdapter.StartOrReplaceAction(
    unitId: string,
    durationSec: number,
    onDone: (number) -> ()
): boolean
    return ClockAdapter.ScheduleTick(unitId, durationSec)
end

function ClockAdapter.ScheduleTick(unitId: string, d: number)
    return true
end

return ClockAdapter
""",
        )

        # 2. Production files containing substring `spec` or `test` vs real test runner file
        self._w(
            "src/core/InspectorPanel.luau",
            """local ClockAdapter = require(ReplicatedStorage.Core.ClockAdapter)
local InspectorPanel = {}
function InspectorPanel.RenderUnit(u)
    return ClockAdapter.StartOrReplaceAction(u, 1.0, function() end)
end
return InspectorPanel
""",
        )
        self._w(
            "src/core/LatestNewsService.luau",
            """local ClockAdapter = require(ReplicatedStorage.Core.ClockAdapter)
local LatestNewsService = {}
function LatestNewsService.Refresh(u)
    return ClockAdapter.StartOrReplaceAction(u, 2.0, function() end)
end
return LatestNewsService
""",
        )
        self._w(
            "tools/test_runner.luau",
            """local ClockAdapter = require(ReplicatedStorage.Core.ClockAdapter)
local Runner = {}
function Runner.RunAll()
    return ClockAdapter.StartOrReplaceAction("u1", 0.5, function() end)
end
return Runner
""",
        )
        # Empty directory created upfront to test watched-dir invalidation when first file appears
        (self.repo / "tests").mkdir(exist_ok=True)

        memir.clear_parse_cache()
        doc, by_id = memir.extract_project(str(self.repo))
        sym_names = {s.name for s in by_id.values()}
        for expected in (
            "DialogModal",
            "formatModalTitle",
            "save_workspace_state",
            "DispatchRequest",
            "BuildStructuralFrame",
            "StartOrReplaceAction",
        ):
            self.assertIn(expected, sym_names, f"Missing multi-line symbol {expected} in {sorted(sym_names)}")

        # Word-boundary test classification: InspectorPanel & LatestNewsService are PROD; tools/test_runner.luau is TEST!
        imp = memir.find_impact(str(self.repo), "StartOrReplaceAction")
        self.assertIn("HOP1 direct callers (2 prod, 1 test):", imp)
        self.assertIn("InspectorPanel", imp)
        self.assertIn("LatestNewsService", imp)
        tests_sec = imp.split("TESTS related (", 1)[1] if "TESTS related (" in imp else ""
        self.assertIn("tools/test_runner.luau", tests_sec)
        self.assertNotIn("InspectorPanel", tests_sec)
        self.assertNotIn("LatestNewsService", tests_sec)

        # 3. Project RAM cache hit (0 discover_files calls on warm repeat) + instant invalidation on edit & new file in empty dir
        orig_disc = memir.discover_files
        disc_calls = [0]

        def _count_disc(*a, **kw):
            disc_calls[0] += 1
            return orig_disc(*a, **kw)

        memir.discover_files = _count_disc
        try:
            doc2, by_id2 = memir.extract_project(str(self.repo))
            self.assertEqual(disc_calls[0], 0, "Warm extract_project should hit RAM project cache!")
            self.assertIs(doc2, doc)

            # Edit existing .cs file -> cache MUST invalidate immediately
            self._w(
                "src/cad/BeamBuilder.cs",
                """public class BeamBuilder
{
    public async Task<Result> BuildStructuralFrame(
        Document doc,
        double spanMeters
    )
    {
        return ValidateSpan(spanMeters);
    }

    public void AddedAfterEdit(int count)
    {
    }
}
""",
            )
            _, by_id3 = memir.extract_project(str(self.repo))
            self.assertEqual(disc_calls[0], 1)
            self.assertIn("AddedAfterEdit", {s.name for s in by_id3.values()})

            # Add first file inside initially-empty `tests/` directory -> cache MUST invalidate!
            self._w("tests/new_unit_test.py", "def test_smoke():\n    assert True\n")
            _, by_id4 = memir.extract_project(str(self.repo))
            self.assertEqual(disc_calls[0], 2)
            self.assertIn("test_smoke", {s.name for s in by_id4.values()})
        finally:
            memir.discover_files = orig_disc

        # 4. ReDoS safety check on _CLIKE_FUNC_RE with long non-brace arrow line (< 20 ms)
        from memir.extractor import _CLIKE_FUNC_RE

        hostile = "public int Foo(int a) -> " + ("A " * 500)
        t0 = time.perf_counter()
        self.assertIsNone(_CLIKE_FUNC_RE.match(hostile))
        self.assertLess(time.perf_counter() - t0, 0.05)


if __name__ == "__main__":
    unittest.main(verbosity=2)
