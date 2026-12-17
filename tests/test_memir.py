#!/usr/bin/env python3
"""Comprehensive automated test suite for MemIR v1.0 & unified MemIR-MCP map integration.

Covers Phases 1-3:
1. Pure ASCII tokenizer-native output (zero Unicode box-drawing chars) & round-trip parser
2. Multi-language Tier-1 extraction (Python AST, JS/TS/MJS, SQL, Prisma, OpenAPI, Luau, Go/Rust)
3. Canonical <mod>:<Class.func> collision disambiguation & cross-file call-graph accuracy
4. Symbol-ID slicing via ir_read(op='slice') and cm_read(op='slices')
5. Tier-2 .memir/cache.json local-key stability, body_sha1 [stale], and read-only guarantees
6. .memir/memory.ir delta (+/~/-), LOD 2 snapshots/delta, pack_handoff, and <verb>_<entity> lint
7. Selective TranslatorAdapters (data_api Python+Node, scene_ci CI+3D), @memir:begin..end preservation, conflict guard
8. Path traversal security, 240-file scale <= 8,800 B cap, live MCP stdio JSON-RPC (MemIR + MemIR-MCP)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import memir
from memir import server as memir_server
import server as cm_server

FORBIDDEN_UNICODE_BOX = ("\u251c", "\u2514", "\u2502", "\u2500", "\u2190", "\u2192")


def _write(base: Path, rel: str, content: str) -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    return p


class _McpProc:
    def __init__(self, script_path: Path, extra_args=None):
        cmd = [sys.executable, "-u", str(script_path)] + list(extra_args or [])
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            cwd=str(ROOT),
        )
        self._id = 0

    def rpc(self, method: str, params=None) -> dict:
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError("MCP server exited prematurely: %s" % err)
        return json.loads(line)

    def close(self):
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


class TestMemIRFullSuite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        memir.clear_parse_cache()

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_polyglot_repo(self):
        _write(self.repo, "src/core/storage.py", '''"""Atomic JSON file persistence."""
import os

class FileStore:
    def save_record(self, data: dict) -> bool:
        """Persist payload atomically to disk."""
        key = os.getenv("STORE_KEY", "dev")
        return bool(data and key)
''')
        _write(self.repo, "src/core/engine.py", '''"""Core order engine."""
from dataclasses import dataclass
from .storage import FileStore

@dataclass
class OrderItem:
    id: str
    total_cents: int

class OrderEngine:
    def __init__(self, store: FileStore):
        self.store = store

    def create_order(self, item: OrderItem) -> bool:
        return self.store.save_record({"id": item.id, "total": item.total_cents})

    def cancel_order(self, order_id: str) -> bool:
        return self.store.save_record({"id": order_id, "cancelled": True})
''')
        _write(self.repo, "src/api/routes.py", '''from src.core.engine import OrderEngine, OrderItem

def post_create_order(engine: OrderEngine, payload: dict):
    item = OrderItem(id=payload["id"], total_cents=payload["total"])
    return engine.create_order(item)
''')
        # Same-stem collision test: two utils.py files
        _write(self.repo, "src/api/utils.py", '''def parse_request_id(raw: str) -> str:
    return raw.strip()

def handle(x):
    return x
''')
        _write(self.repo, "src/core/utils.py", '''def parse_currency_code(raw: str) -> str:
    return raw.upper()
''')
        # JS/ESM + destructured params + JS private field + UI + route + SQL + Prisma + OpenAPI + Luau
        _write(self.repo, "web/server.mjs", '''// HTTP gateway
export class Gateway {
  #secret = "abc";
  #handlePing() {
    return registerRoutes("127.0.0.1", 8080);
  }
  startServer({ host, port }) {
    return registerRoutes(host, port);
  }
}

export function registerRoutes(host, port) {
  app.get("/health", () => "ok");
  return `${host}:${port}`;
}
''')
        _write(self.repo, "web/OrderCard.tsx", '''export interface OrderView {
  id: string;
  total: number;
}
export function OrderCard(props: OrderView) {
  return <div className="card" />;
}
''')
        _write(self.repo, "db/schema.sql", '''CREATE TABLE users (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  created_at TEXT
);
''')
        _write(self.repo, "db/schema.prisma", '''model Invoice {
  id String @id
  amount Int
}
''')
        _write(self.repo, "api/openapi.yaml", '''openapi: 3.0.0
paths:
  /orders:
    post:
      summary: Create order
''')
        _write(self.repo, "game/combat.luau", '''-- Trigger melee hit
function Combat:applyDamage(target, amount)
    return Combat:notifyClient(target, amount)
end

function Combat:notifyClient(target, amount)
    return amount
end
''')

    def test_01_pure_ascii_extractor_callgraph_and_disambiguation(self):
        self._seed_polyglot_repo()
        ir = memir.repo_map(str(self.repo), lod=0)
        for ch in FORBIDDEN_UNICODE_BOX:
            self.assertNotIn(ch, ir, f"Forbidden Unicode char {ch!r} leaked into MemIR output")
        # Read-only guarantee: repo_map must NEVER create .memir/
        self.assertFalse((self.repo / ".memir").exists())

        # Canonical disambiguation for two utils.py files
        self.assertIn("api/utils:parse_request_id", ir)
        self.assertIn("core/utils:parse_currency_code", ir)
        # Cross-file callgraph edges
        self.assertIn("storage:FileStore.save_record", ir)
        self.assertIn("< engine:OrderEngine.create_order,engine:OrderEngine.cancel_order", ir)
        self.assertIn("engine:OrderEngine.create_order", ir)
        self.assertIn("> storage:FileStore.save_record", ir)
        # Polyglot records: T (dataclass + SQL + Prisma + TS interface), route, UI, env, Luau call
        self.assertIn("T OrderItem(", ir)
        self.assertIn("T users(id text pk, email text nn uniq", ir)
        self.assertIn("T Invoice(id String pk, amount Int)", ir)
        self.assertIn("T OrderView(id string, total number)", ir)
        self.assertIn("UI OrderCard(", ir)
        self.assertIn("route POST /orders", ir)
        self.assertIn("env STORE_KEY opt", ir)
        self.assertIn("combat:Combat.applyDamage", ir)
        self.assertIn("> combat:Combat.notifyClient", ir)
        # JS destructured params span > 1 line, #privateMethod extracted, and #secret NOT leaked as docstring
        self.assertNotIn("#secret", ir)
        self.assertIn("server:Gateway.#handlePing() L4-6", ir)
        self.assertIn("server:Gateway.startServer({ host, port }) L7-9", ir)

    def test_02_symbol_slice_and_traversal_guard(self):
        self._seed_polyglot_repo()
        sl = memir.slice_target(str(self.repo), "engine:OrderEngine.create_order")
        self.assertIn("def create_order", sl)
        self.assertIn("save_record", sl)

        sl2 = memir.slice_target(str(self.repo), "api/utils:parse_request_id")
        self.assertIn("raw.strip()", sl2)

        blocked = memir.slice_target(str(self.repo), "../outside.py:1-10")
        self.assertIn("Blocked read outside workspace root", blocked)

    def test_03_tier2_cache_local_key_stability_and_stale_detection(self):
        self._seed_polyglot_repo()
        # Before cache: save_record has docstring -> NOT listed in stale; create_order lacks docstring -> listed!
        stale0 = memir.check_stale(str(self.repo))
        self.assertNotIn("storage:FileStore.save_record", stale0)
        self.assertIn("engine:OrderEngine.create_order", stale0)

        # Write Tier-2 summary cache
        res = memir.update_map_summaries(
            {
                "engine:OrderEngine.create_order": "Persist new order item to FileStore",
                "api/utils:parse_request_id": "Trim incoming request ID string",
            },
            file_summaries={"src/core/engine.py": "Order creation and cancellation workflow"},
            root=str(self.repo),
        )
        self.assertEqual(res["updated_symbols"], 2)
        self.assertEqual(res["updated_files"], 1)
        self.assertTrue((self.repo / ".memir" / "cache.json").is_file())

        ir1 = memir.repo_map(str(self.repo))
        self.assertIn("Persist new order item to FileStore", ir1)
        self.assertIn("Trim incoming request ID string", ir1)
        self.assertNotIn("[stale]", ir1)

        # Add a THIRD colliding utils.py -> existing api/utils cache MUST remain fresh (local key stability!)
        _write(self.repo, "src/web/utils.py", "def parse_web_slug(s): return s.lower()\n")
        ir_collide = memir.repo_map(str(self.repo))
        self.assertIn("Trim incoming request ID string", ir_collide)
        self.assertNotIn("[stale] Trim incoming request ID string", ir_collide)

        # Mutate create_order body -> automatically becomes [stale]!
        eng_file = self.repo / "src/core/engine.py"
        eng_file.write_text(
            eng_file.read_text(encoding="utf-8").replace('"total": item.total_cents', '"total_v2": item.total_cents'),
            encoding="utf-8",
        )
        ir2 = memir.repo_map(str(self.repo))
        self.assertIn("[stale] Persist new order item to FileStore", ir2)
        stale2 = memir.check_stale(str(self.repo))
        self.assertIn("[stale] engine:OrderEngine.create_order", stale2)

    def test_04_memory_delta_snapshot_lod2_handoff_and_lint(self):
        self._seed_polyglot_repo()
        # Memory delta (+ / ~ / -)
        r1 = memir.apply_memory_delta(
            str(self.repo),
            "+ !RULE R1 Never mutate hand-written logic\n"
            "+ !BUG engine:OrderEngine.cancel_order | missing audit log\n"
            "+ !NEXT Add refund endpoint\n",
        )
        self.assertEqual(r1["added"], 3)
        r2 = memir.apply_memory_delta(
            str(self.repo),
            "~ B1 engine:OrderEngine.cancel_order | fixed with audit event\n- N1\n",
        )
        self.assertEqual(r2["updated"], 1)
        self.assertEqual(r2["removed"], 1)
        mem_txt = memir.render_memory(memir.load_memory(str(self.repo)))
        self.assertIn("!RULE R1 Never mutate hand-written logic", mem_txt)
        self.assertIn("fixed with audit event", mem_txt)
        self.assertNotIn("!NEXT N1", mem_txt)

        # Snapshot + LOD 2 Delta
        snap = memir.save_snapshot(str(self.repo), memir.repo_map(str(self.repo)), label="v1")
        self.assertGreater(snap["bytes"], 100)
        _write(self.repo, "src/core/refund.py", "def issue_refund(order_id: str) -> bool:\n    return bool(order_id)\n")
        delta = memir.render_delta(str(self.repo))
        self.assertIn("@delta base:v1", delta)
        self.assertIn("+ F src/core/refund.py", delta)
        self.assertIn("+ fn refund:issue_refund", delta)

        # Handoff bundle
        ho = memir.build_handoff(str(self.repo), task="Fix create_order persistence", max_chars=2500)
        self.assertLessEqual(len(ho.encode("utf-8")), 2500)
        self.assertIn("!RULE R1", ho)
        self.assertIn("!BUG B1", ho)
        self.assertIn("engine:OrderEngine.create_order", ho)
        self.assertIn("storage:FileStore.save_record", ho)

        # Lint catches generic 'handle' function
        lint_out = memir.check_lint(str(self.repo))
        self.assertIn("generic api/utils:handle", lint_out)

    def test_05_translators_marker_preservation_and_conflict_guard(self):
        ir_v1 = "\n".join([
            "@proj shop | stack:python | profile:web",
            "T Product(id str pk, title str nn, price_cents int nn)",
            "route GET /products > list_products | List all products",
            "route POST /products > create_product | Create product",
            "env DATABASE_URL req | Primary DB DSN",
            "!RULE R1 Keep custom pricing logic",
        ])
        out_dir = self.repo / "gen_py"

        # 1. Dry-run creates 0 files
        dry = memir.compile_ir(ir_v1, target_dir=str(out_dir), workspace_root=str(self.repo), adapter_name="data_api", dry_run=True)
        self.assertTrue(dry.to_dict()["ok"])
        self.assertFalse(out_dir.exists())

        # 2. Apply creates models, router, SQL, unittest scaffold
        applied = memir.compile_ir(ir_v1, target_dir=str(out_dir), workspace_root=str(self.repo), adapter_name="data_api", dry_run=False)
        self.assertTrue(applied.to_dict()["ok"])
        router_file = out_dir / "router_generated.py"
        self.assertTrue(router_file.is_file())

        # 3. User writes custom business logic OUTSIDE @memir:begin..end markers
        custom_code = "\ndef calculate_vip_discount(price_cents: int) -> int:\n    return int(price_cents * 0.85)\n"
        router_file.write_text(router_file.read_text(encoding="utf-8") + custom_code, encoding="utf-8")

        # 4. Recompile v2 with an extra route + extra table -> MUST update markers & preserve custom_code byte-for-byte!
        ir_v2 = ir_v1 + "\nT Coupon(code str pk, off_pct int nn)\nroute DELETE /products/{id} > delete_product | Delete product\n"
        recomp = memir.compile_ir(ir_v2, target_dir=str(out_dir), workspace_root=str(self.repo), adapter_name="data_api", dry_run=False)
        self.assertTrue(recomp.to_dict()["ok"])
        new_router = router_file.read_text(encoding="utf-8")
        self.assertIn("delete_product", new_router)
        self.assertIn("calculate_vip_discount", new_router)
        self.assertTrue(new_router.endswith(custom_code))

        # 5. Generated Python unittest actually runs and passes!
        p = subprocess.run([sys.executable, "-m", "unittest", "test_scaffold.py"], cwd=str(out_dir), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

        # 6. Existing hand-written file WITHOUT markers -> MUST refuse overwrite with conflict!
        conflict_dir = self.repo / "handwritten"
        conflict_dir.mkdir()
        hand_file = conflict_dir / "router_generated.py"
        hand_file.write_text("# 100% hand-written user router\nCUSTOM = True\n", encoding="utf-8")
        res_conf = memir.compile_ir(ir_v2, target_dir=str(conflict_dir), workspace_root=str(self.repo), adapter_name="data_api", dry_run=False)
        self.assertFalse(res_conf.to_dict()["ok"])
        self.assertTrue(any(f.action == "conflict" for f in res_conf.files))
        self.assertEqual(hand_file.read_text(encoding="utf-8"), "# 100% hand-written user router\nCUSTOM = True\n")

        # 7. Node ESM data_api + Adapter 2 (scene_ci: CI YAML & 3D manifest)
        node_dir = self.repo / "gen_node"
        res_node = memir.compile_ir(ir_v2, target_dir=str(node_dir), workspace_root=str(self.repo), adapter_name="data_api", dry_run=False, options={"lang": "node"})
        self.assertTrue(res_node.to_dict()["ok"])
        self.assertTrue((node_dir / "types_generated.d.ts").is_file())
        p_node = subprocess.run(["node", "--test", "scaffold.test.mjs"], cwd=str(node_dir), capture_output=True, text=True)
        self.assertEqual(p_node.returncode, 0, p_node.stderr)

        ci_dir = self.repo / "gen_ci"
        res_ci = memir.compile_ir(ir_v1, target_dir=str(ci_dir), workspace_root=str(self.repo), adapter_name="scene_ci", dry_run=False, options={"mode": "ci"})
        self.assertTrue(res_ci.to_dict()["ok"])
        self.assertIn("DATABASE_URL", (ci_dir / "ci_generated.yml").read_text(encoding="utf-8"))

        ir_3d = "@proj arena | stack:luau | profile:3d\nT TowerEntity(pos vec3, range float, dps int)\nUI HudBar(hp; wave) > TowerEntity | Combat HUD\n"
        d3_dir = self.repo / "gen_3d"
        res_3d = memir.compile_ir(ir_3d, target_dir=str(d3_dir), workspace_root=str(self.repo), adapter_name="scene_ci", dry_run=False)
        self.assertTrue(res_3d.to_dict()["ok"])
        self.assertIn("TowerEntity", (d3_dir / "scene_manifest_generated.py").read_text(encoding="utf-8"))

        # 8. Path traversal on compile target_dir rejected
        with self.assertRaises(ValueError):
            memir.compile_ir(ir_v1, target_dir=str(self.repo.parent / "escape_dir"), workspace_root=str(self.repo), dry_run=False)

    def test_06_scale_240_files_zero_spill_cap(self):
        for d in range(12):
            for f in range(20):
                _write(
                    self.repo,
                    f"pkg_{d:02d}/mod_{f:02d}.py",
                    f"def compute_{d}_{f}(x):\n    return x + {f}\n"
                    f"def helper_{d}_{f}(x):\n    return compute_{d}_{f}(x)\n",
                )
        out = memir.repo_map(str(self.repo), lod=0, max_chars=8800)
        self.assertLessEqual(len(out.encode("utf-8")), 8800)
        self.assertIn("D pkg_", out)  # directory rollup engaged
        out_tiny = memir.repo_map(str(self.repo), lod=0, max_chars=1200)
        self.assertLessEqual(len(out_tiny.encode("utf-8")), 1200)

    def test_07_live_mcp_servers_and_schemas(self):
        self._seed_polyglot_repo()
        # 1. MemIR standalone MCP server
        mp = _McpProc(ROOT / "memir" / "server.py")
        try:
            init = mp.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "memir")
            tlist = mp.rpc("tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in tlist], ["ir_read", "ir_write"])
            for t in tlist:
                sz = len(json.dumps(t, separators=(",", ":")).encode("utf-8"))
                self.assertLessEqual(sz, 1280, f"{t['name']} schema exceeded 1280 B: {sz}")

            # ir_read map & slice -> 0 disk writes!
            rmap = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "map", "cwd": str(self.repo)}})["result"]
            self.assertFalse(rmap["isError"])
            self.assertIn("engine:OrderEngine.create_order", rmap["content"][0]["text"])
            self.assertFalse((self.repo / ".memir").exists())

            rslice = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "slice", "cwd": str(self.repo), "target": "engine:OrderEngine.create_order"}})["result"]
            self.assertFalse(rslice["isError"])
            self.assertIn("def create_order", rslice["content"][0]["text"])

            # ir_write memory & handoff
            wmem = mp.rpc("tools/call", {"name": "ir_write", "arguments": {"op": "memory", "cwd": str(self.repo), "payload": "+ !RULE R1 Strict MCP test"}})["result"]
            self.assertFalse(wmem["isError"])
            rho = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "handoff", "cwd": str(self.repo), "target": "create_order"}})["result"]
            self.assertIn("!RULE R1 Strict MCP test", rho["content"][0]["text"])
        finally:
            mp.close()

        # 2. MemIR --readonly mode hides ir_write
        mro = _McpProc(ROOT / "memir" / "server.py", extra_args=["--readonly"])
        try:
            tlist = mro.rpc("tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in tlist], ["ir_read"])
            denied = mro.rpc("tools/call", {"name": "ir_write", "arguments": {"op": "memory", "cwd": str(self.repo), "payload": "+ !RULE R9 No"}})["result"]
            self.assertTrue(denied["isError"])
        finally:
            mro.close()

        # 3. Unified MemIR-MCP server.py cm_read(op='map') & symbol-ID cm_read(op='slices')
        cp = _McpProc(ROOT / "server.py")
        try:
            tlist = cp.rpc("tools/list")["result"]["tools"]
            for t in tlist:
                sz = len(json.dumps(t, separators=(",", ":")).encode("utf-8"))
                self.assertLessEqual(sz, 1280, f"MemIR-MCP {t['name']} schema exceeded 1280 B: {sz}")
            cmap = cp.rpc("tools/call", {"name": "cm_read", "arguments": {"op": "map", "cwd": str(self.repo)}})["result"]
            self.assertFalse(cmap["isError"])
            self.assertIn("engine:OrderEngine.create_order", cmap["content"][0]["text"])
            csl = cp.rpc("tools/call", {"name": "cm_read", "arguments": {"op": "slices", "cwd": str(self.repo), "ranges": ["engine:OrderEngine.create_order"]}})["result"]
            self.assertFalse(csl["isError"])
            self.assertIn("def create_order", csl["content"][0]["text"])
            ccal = cp.rpc("tools/call", {"name": "cm_read", "arguments": {"op": "map", "cwd": str(self.repo), "pattern": "callers:save_record"}})["result"]
            self.assertFalse(ccal["isError"])
            self.assertIn("callers save_record", ccal["content"][0]["text"])
            self.assertIn("src/core/engine.py:", ccal["content"][0]["text"])
        finally:
            cp.close()

    def test_08_v11_multi_slice_callers_line_counts_and_inline_handoff(self):
        self._seed_polyglot_repo()
        ir = memir.repo_map(str(self.repo), lod=0)
        # File headers include exact total line count (e.g. "L)")
        self.assertRegex(ir, r"F src/core/engine\.py \(\d+ sym, \d+L\)")

        # Exact caller sites with file:line, enclosing symbol, and static-heuristic disclosure
        cal = memir.find_callers(str(self.repo), "save_record")
        self.assertIn("callers save_record (1 files [1 prod], 2 sites)", cal)
        self.assertIn("[static heuristic;", cal)
        self.assertIn("src/core/engine.py:", cal)
        self.assertIn("[engine:OrderEngine.create_order]", cal)

        # Multi-target batch slicing in 1 call (comma-separated and list)
        batch = memir.slice_target(str(self.repo), "engine:OrderEngine.create_order,api/utils:parse_request_id")
        self.assertIn("def create_order", batch)
        self.assertIn("def parse_request_id", batch)

        # Smart inline short body + caller sites in pack_handoff
        ho = memir.build_handoff(str(self.repo), task="Inspect create_order and save_record callers", max_chars=4500)
        self.assertLessEqual(len(ho.encode("utf-8")), 4500)
        self.assertIn("def create_order", ho)
        self.assertIn("callers save_record", ho)

        # Live MCP ir_read op='callers' and multi-target op='slice'
        mp = _McpProc(ROOT / "memir" / "server.py")
        try:
            rc = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "callers", "cwd": str(self.repo), "target": "save_record"}})["result"]
            self.assertFalse(rc["isError"])
            self.assertIn("src/core/engine.py:", rc["content"][0]["text"])
            rs = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "slice", "cwd": str(self.repo), "paths": ["engine:OrderEngine.create_order", "api/utils:parse_request_id"]}})["result"]
            self.assertFalse(rs["isError"])
            self.assertIn("def create_order", rs["content"][0]["text"])
            self.assertIn("def parse_request_id", rs["content"][0]["text"])
        finally:
            mp.close()


    def test_09_security_hardening_symlink_git_and_translator_injection(self):
        import ast
        from unittest import mock

        self._seed_polyglot_repo()
        outside_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(outside_tmp.cleanup)
        outside_dir = Path(outside_tmp.name) / "outside_secret"
        outside_dir.mkdir()
        outside_file = outside_dir / "secret.txt"
        outside_file.write_text("TOP_SECRET_DATA\n", encoding="utf-8")

        # 1. Block .git writes/reads & NUL bytes in ensure_within_root / atomic_write_text / compile_ir
        with self.assertRaises(ValueError):
            memir.ensure_within_root(str(self.repo), ".git/hooks/pre-commit")
        with self.assertRaises(ValueError):
            memir.atomic_write_text(str(self.repo), ".git/config", "[core]\n")
        with self.assertRaises(ValueError):
            memir.compile_ir("T Foo(id str pk)", target_dir=".git/hooks", workspace_root=str(self.repo), dry_run=False)
        with self.assertRaises(ValueError):
            memir.ensure_within_root(str(self.repo), "src/bad\x00name.py")
        if os.name == "nt":
            with self.assertRaises(ValueError):
                memir.ensure_within_root(str(self.repo), "src/file.txt:hidden_ads")

        # 2. Block symlink escapes (deterministic realpath simulation + real symlink/junction when OS allows)
        linked_out_dir = self.repo / "linked_out"
        linked_out_dir.mkdir()
        real_realpath = os.path.realpath

        def fake_escaped_realpath(p):
            if "linked_out" in str(p):
                return str(outside_dir / "escaped.py")
            return real_realpath(p)

        with mock.patch("os.path.realpath", side_effect=fake_escaped_realpath):
            with self.assertRaises(ValueError):
                memir.ensure_within_root(str(self.repo), "linked_out/sub/file.py")
            with self.assertRaises(ValueError):
                memir.atomic_write_text(str(self.repo), "linked_out/pwn.py", "x = 1\n")
            sl_err = memir.slice_target(str(self.repo), "linked_out/secret.txt:1-5")
            self.assertIn("Blocked read outside workspace root", sl_err)

        # Also test a real OS symlink or Windows directory junction when supported
        outside_py = outside_dir / "leaked.py"
        outside_py.write_text("def secret_fn():\n    return 'SECRET'\n", encoding="utf-8")
        link_dir = self.repo / "real_escape_link"
        created_link = False
        try:
            os.symlink(str(outside_dir), str(link_dir), target_is_directory=True)
            created_link = True
        except OSError:
            if os.name == "nt":
                jr = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link_dir), str(outside_dir)],
                    capture_output=True, text=True,
                )
                created_link = jr.returncode == 0
        if created_link:
            try:
                with self.assertRaises(ValueError):
                    memir.ensure_within_root(str(self.repo), "real_escape_link/new_file.py")
                with self.assertRaises(ValueError):
                    memir.atomic_write_text(str(self.repo), "real_escape_link/pwn.txt", "nope")
                sl_real = memir.slice_target(str(self.repo), "real_escape_link/secret.txt:1-2")
                self.assertIn("Blocked read outside workspace root", sl_real)
                self.assertNotIn("TOP_SECRET_DATA", sl_real)
                # Extractor discover_files must ALSO skip symlink/junction-escaped directories!
                discovered, _ = memir.discover_files(str(self.repo))
                self.assertFalse(any("real_escape_link" in rel for rel in discovered), discovered)
            finally:
                # Remove junction/symlink cleanly before TemporaryDirectory cleanup on Windows
                if os.name == "nt" and not os.path.islink(link_dir):
                    subprocess.run(["cmd", "/c", "rmdir", str(link_dir)], capture_output=True)
                else:
                    link_dir.unlink(missing_ok=True)

        # 3. Translator injection defenses (Python AST validity, JS JSON escaping, SQL sanitization, YAML injection)
        evil_ir = "\n".join([
            '@proj bad_proj: evil',
            'T User(id str pk, class str, bad;DROP_TABLE str)',
            'route GET /items";console.log("pwn");// > list_items | evil quote route',
            'route EVIL_METHOD /admin > admin_panel | bogus method',
            'env GOOD_TOKEN req | valid env',
            'env BAD_ENV:1\tfoo req | invalid env',
        ])
        out_py = self.repo / "sec_py"
        res_py = memir.compile_ir(evil_ir, target_dir=str(out_py), workspace_root=str(self.repo), adapter_name="data_api", dry_run=False, options={"lang": "python"})
        self.assertTrue(res_py.to_dict()["ok"])
        models_src = (out_py / "models_generated.py").read_text(encoding="utf-8")
        routes_src = (out_py / "router_generated.py").read_text(encoding="utf-8")
        sql_src = (out_py / "schema_generated.sql").read_text(encoding="utf-8")
        ast.parse(models_src)  # must be valid Python AST despite 'class' keyword & ';' payload
        ast.parse(routes_src)
        self.assertIn("class_: str", models_src)
        self.assertNotIn("DROP TABLE", sql_src)
        self.assertNotIn("EVIL_METHOD", routes_src)

        out_js = self.repo / "sec_js"
        res_js = memir.compile_ir(evil_ir, target_dir=str(out_js), workspace_root=str(self.repo), adapter_name="data_api", dry_run=False, options={"lang": "node"})
        self.assertTrue(res_js.to_dict()["ok"])
        js_src = (out_js / "router_generated.mjs").read_text(encoding="utf-8")
        self.assertIn(r'\"', js_src)  # properly JSON-escaped quotes

        # Scene/CI YAML injection defense (direct IRDocument with newline in project_name & malicious env)
        from memir.syntax import IRDocument, IREnv

        evil_doc = IRDocument(
            project_name="app\n  pwn:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo PWN",
            stack=["python"],
            profile="devops",
            envs=[IREnv(name="GOOD_KEY", required=True), IREnv(name="EVIL: ${{ secrets.X }}\n  run: pwn", required=True)],
        )
        out_ci = self.repo / "sec_ci"
        res_ci = memir.compile_ir(evil_doc, target_dir=str(out_ci), workspace_root=str(self.repo), adapter_name="scene_ci", dry_run=False, options={"mode": "ci"})
        self.assertTrue(res_ci.to_dict()["ok"])
        ci_yml = (out_ci / "ci_generated.yml").read_text(encoding="utf-8")
        self.assertIn("GOOD_KEY: ${{ secrets.GOOD_KEY }}", ci_yml)
        self.assertNotIn("EVIL:", ci_yml)
        self.assertNotIn("runs-on: ubuntu-latest\n    steps:\n      - run: echo PWN", ci_yml)
        self.assertTrue(ci_yml.splitlines()[0].startswith('name: "MemIR CI ('))

        # 4. Standalone memir/server.py --workspace-root pinning, payload cap, dry_run=null & protocolVersion echo
        mp = _McpProc(ROOT / "memir" / "server.py", extra_args=["--workspace-root", str(self.repo)])
        try:
            init = mp.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "sec"}})
            self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
            # Valid cwd inside --workspace-root works (even if parent has symlinks)
            ok_map = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "map", "cwd": str(self.repo)}})["result"]
            self.assertFalse(ok_map["isError"])
            blocked_cwd = mp.rpc("tools/call", {"name": "ir_read", "arguments": {"op": "map", "cwd": str(outside_dir)}})["result"]
            self.assertTrue(blocked_cwd["isError"])
            self.assertIn("Blocked cwd outside --workspace-root", blocked_cwd["content"][0]["text"])
            big_payload = mp.rpc("tools/call", {"name": "ir_write", "arguments": {"op": "memory", "cwd": str(self.repo), "payload": "+ !RULE " + ("A" * 300000)}})["result"]
            self.assertTrue(big_payload["isError"])
            self.assertIn("safety limit", big_payload["content"][0]["text"])
            # dry_run: null MUST keep dry_run=True (zero files written!)
            null_dir = self.repo / "null_dry_run_dir"
            r_null = mp.rpc("tools/call", {"name": "ir_write", "arguments": {
                "op": "compile", "cwd": str(self.repo), "adapter": "data_api",
                "target_dir": str(null_dir), "payload": "T Item(id str pk)", "dry_run": None,
            }})["result"]
            self.assertFalse(r_null["isError"])
            self.assertTrue(json.loads(r_null["content"][0]["text"])["dry_run"])
            self.assertFalse(null_dir.exists())
        finally:
            mp.close()

        # 5. Audit pass-2 regressions: .git cwd block, Windows trailing-dot .git., v1.1.0 scene upgrade,
        # marker injection guard, drive-prefixed rel_path, non-UTF8 conflict, fail-fast --workspace-root, JS proto guard
        git_hooks = self.repo / ".git" / "hooks"
        git_hooks.mkdir(parents=True)
        (git_hooks / "pre.py").write_text("def hook_fn():\n    return 1\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            memir.atomic_write_text(str(git_hooks), "evil.py", "x = 1\n")
        mp_free = _McpProc(ROOT / "memir" / "server.py")
        try:
            r_git_cwd = mp_free.rpc("tools/call", {"name": "ir_write", "arguments": {"op": "memory", "cwd": str(git_hooks), "payload": "+ !RULE R1 nope"}})["result"]
            self.assertTrue(r_git_cwd["isError"])
            self.assertIn(".git", r_git_cwd["content"][0]["text"])
        finally:
            mp_free.close()

        if os.name == "nt":
            with self.assertRaises(ValueError):
                memir.ensure_within_root(str(self.repo), ".git./hooks/pre-commit")
            with self.assertRaises(ValueError):
                memir.ensure_within_root(str(self.repo), ".git /config")

        # Symlink/junction inside src/ pointing to .git/ must be skipped by discover_files
        git_link = self.repo / "src" / "git_leak_link"
        git_linked = False
        try:
            os.symlink(str(git_hooks), str(git_link), target_is_directory=True)
            git_linked = True
        except OSError:
            if os.name == "nt":
                jr = subprocess.run(["cmd", "/c", "mklink", "/J", str(git_link), str(git_hooks)], capture_output=True, text=True)
                git_linked = jr.returncode == 0
        if git_linked:
            try:
                disc_git, _ = memir.discover_files(str(self.repo))
                self.assertFalse(any("git_leak_link" in rel for rel in disc_git), disc_git)
            finally:
                if os.name == "nt" and not os.path.islink(git_link):
                    subprocess.run(["cmd", "/c", "rmdir", str(git_link)], capture_output=True)
                else:
                    git_link.unlink(missing_ok=True)

        # Dangling junction (target deleted after mklink /J) must still be caught by lexists/realpath
        if os.name == "nt":
            dangling_tgt = Path(outside_tmp.name) / "ephemeral_outside"
            dangling_tgt.mkdir()
            dangling_link = self.repo / "dangling_junc"
            jr_d = subprocess.run(["cmd", "/c", "mklink", "/J", str(dangling_link), str(dangling_tgt)], capture_output=True, text=True)
            if jr_d.returncode == 0:
                dangling_tgt.rmdir()
                try:
                    with self.assertRaises(ValueError):
                        memir.ensure_within_root(str(self.repo), "dangling_junc/sub/file.py")
                finally:
                    subprocess.run(["cmd", "/c", "rmdir", str(dangling_link)], capture_output=True)

        # v1.1.0 scene_manifest_generated.py upgrade (without top-level import json) executes cleanly!
        v110_3d_dir = self.repo / "upgrade_3d"
        v110_3d_dir.mkdir()
        (v110_3d_dir / "scene_manifest_generated.py").write_text(
            '"""Old v1.1.0 scene."""\n# @memir:begin scene\nSCENE_MANIFEST = {}\n# @memir:end scene\n# user hook\n',
            encoding="utf-8",
        )
        res_up = memir.compile_ir("@proj arena | profile:3d\nT Unit(hp int)\n", target_dir=str(v110_3d_dir), workspace_root=str(self.repo), adapter_name="scene_ci", dry_run=False)
        self.assertTrue(res_up.to_dict()["ok"])
        ns = {}
        exec((v110_3d_dir / "scene_manifest_generated.py").read_text(encoding="utf-8"), ns)
        self.assertEqual(ns["SCENE_MANIFEST"]["profile"], "3d")

        # Marker injection & rel_path escape & binary file conflict guards in translators SDK
        from memir.translators import merge_marked_regions, plan_and_apply_file, wrap_region

        with self.assertRaises(ValueError):
            wrap_region("bad id!", "x = 1", comment_prefix="#")
        with self.assertRaises(ValueError):
            wrap_region("models", "x = 1\n# @memir:end models\nevil()", comment_prefix="#")
        with self.assertRaises(ValueError):
            merge_marked_regions("# @memir:begin m\nold\n# @memir:end m\n", {"m": "# @memir:end m\nevil()"}, comment_prefix="#")
        with self.assertRaises(ValueError):
            plan_and_apply_file(str(self.repo), str(v110_3d_dir), str(self.repo / "escape.py"), "x", {"a": "x"}, dry_run=True)

        bin_dir = self.repo / "bin_conflict"
        bin_dir.mkdir()
        (bin_dir / "models_generated.py").write_bytes(b"\xff\xfe\x00\x01binary")
        pf_bin = plan_and_apply_file(str(self.repo), str(bin_dir), "models_generated.py", "x", {"models": "x"}, dry_run=True)
        self.assertEqual(pf_bin.action, "conflict")

        # Generated JS router guards Object.prototype lookup
        self.assertIn("hasOwnProperty.call(handlers", js_src)

        # Fail-fast on empty --workspace-root flag
        bad_flag = subprocess.run([sys.executable, "-u", str(ROOT / "memir" / "server.py"), "--workspace-root"], capture_output=True, text=True)
        self.assertNotEqual(bad_flag.returncode, 0)

    def test_10_v112_fast_file_symbol_slice_and_docstring_free_callers(self):
        from unittest import mock

        self._seed_polyglot_repo()
        # Add Python docstring + comment + string false-positive traps & Luau block-comment traps
        _write(
            self.repo,
            "src/core/unit_auditor.py",
            '"""Unit readiness auditor.\n\n'
            'Example:\n'
            '    audit_unit_readiness("warrior")\n'
            '"""\n'
            "def audit_unit_readiness(unit_id: str) -> bool:\n"
            '    """Run checks; usage: audit_unit_readiness(uid)."""\n'
            "    # Note: audit_unit_readiness('commented_out')\n"
            '    hint = "call audit_unit_readiness(x) here"\n'
            "    return bool(unit_id and hint)\n\n"
            "def run_full_audit(unit_id: str) -> bool:\n"
            "    return audit_unit_readiness(unit_id)\n",
        )
        _write(
            self.repo,
            "src/server/CombatAnimationService.luau",
            "--[[\n"
            "  Example: CombatAnimationService:SetCombatStyle(rig, 'Blade')\n"
            "]]\n"
            "local CombatAnimationService = {}\n"
            "function CombatAnimationService:SetCombatStyle(rig, style)\n"
            "    -- CombatAnimationService:SetCombatStyle(rig, 'InlineComment')\n"
            "    return rig and style\n"
            "end\n"
            "function CombatAnimationService:TriggerAttack(rig)\n"
            "    return self:SetCombatStyle(rig, 'Slash')\n"
            "end\n"
            "return CombatAnimationService\n",
        )

        # 1. Fast single-file slicing: path/to/file.luau:fn MUST succeed WITHOUT calling extract_project!
        with mock.patch("memir.extract_project", side_effect=AssertionError("Should NOT scan whole repo for file:fn!")):
            sl_luau = memir.slice_target(str(self.repo), "src/server/CombatAnimationService.luau:SetCombatStyle")
            self.assertIn("function CombatAnimationService:SetCombatStyle", sl_luau)
            sl_py = memir.slice_target(str(self.repo), "src/core/unit_auditor.py:audit_unit_readiness")
            self.assertIn("def audit_unit_readiness", sl_py)
            sl_miss = memir.slice_target(str(self.repo), "src/server/CombatAnimationService.luau:NoSuchFn")
            self.assertIn("not found in src/server/CombatAnimationService.luau", sl_miss)
            sl_nofile = memir.slice_target(str(self.repo), "src/server/MissingFile.luau:SetCombatStyle")
            self.assertIn("[missing file]", sl_nofile)

        # 2. callers: skips Python triple-quoted docstrings, strings & comments (ONLY reports real call line!)
        cal_py = memir.find_callers(str(self.repo), "audit_unit_readiness")
        self.assertIn("callers audit_unit_readiness (1 files [1 prod], 1 sites)", cal_py)
        self.assertIn("[unit_auditor:run_full_audit]", cal_py)
        self.assertNotIn("Example:", cal_py)
        self.assertNotIn("commented_out", cal_py)
        self.assertNotIn("unit_auditor.py:4", cal_py)
        self.assertNotIn("unit_auditor.py:7", cal_py)

        # 3. callers: skips Luau --[[ ... ]] block comments and -- inline comments (ONLY reports TriggerAttack!)
        cal_lua = memir.find_callers(str(self.repo), "SetCombatStyle")
        self.assertIn("callers SetCombatStyle (1 files [1 prod], 1 sites)", cal_lua)
        self.assertIn("[CombatAnimationService:CombatAnimationService.TriggerAttack]", cal_lua)
        self.assertNotIn("Blade", cal_lua)
        self.assertNotIn("InlineComment", cal_lua)

        # 4. Audit pass-2 regressions: case-insensitive .GIT, top-level vs method disambiguation,
        # Python newline-separated import + tuple, Rust lifetimes, and extensionless file fallback
        with self.assertRaises(ValueError):
            memir.ensure_within_root(str(self.repo), ".GIT/HEAD")

        _write(
            self.repo,
            "src/core/shadow.py",
            "from src.core.unit_auditor import audit_unit_readiness\n"
            "(a, b) = (1, 2)\n\n"
            "def run():\n"
            "    return 'top'\n\n"
            "class Runner:\n"
            "    def run(self):\n"
            "        return 'method'\n",
        )
        sl_top = memir.slice_target(str(self.repo), "src/core/shadow.py:run")
        self.assertIn("return 'top'", sl_top)
        self.assertNotIn("return 'method'", sl_top)
        # Ensure `from ... import audit_unit_readiness\n(a, b) = (1, 2)` is NOT treated as a call!
        cal_py2 = memir.find_callers(str(self.repo), "audit_unit_readiness")
        self.assertNotIn("shadow.py", cal_py2)

        _write(
            self.repo,
            "src/core/lifetimes.rs",
            "pub fn target_rs(s: &str) -> usize { s.len() }\n"
            "pub fn use_life<'a>(x: &'a str) -> usize { target_rs(x) }\n",
        )
        cal_rs = memir.find_callers(str(self.repo), "target_rs")
        self.assertIn("lifetimes.rs:2", cal_rs)

        # Extensionless file in repo root must NOT shadow canonical module `build:compile_step`
        _write(self.repo, "build", "not-a-code-file\n")
        _write(self.repo, "src/core/build.py", "def compile_step():\n    return 42\n")
        sl_build = memir.slice_target(str(self.repo), "build:compile_step")
        self.assertIn("return 42", sl_build)

    def test_11_privacy_secret_file_guards(self):
        self._seed_polyglot_repo()
        _write(self.repo, ".env", "API_SECRET=super_secret_env_1\n")
        _write(self.repo, ".env.local", "LOCAL_SECRET=super_secret_env_2\n")
        _write(self.repo, ".env.example", "API_SECRET=example_placeholder\n")
        _write(self.repo, "certs/prod.pem", "-----BEGIN PRIVATE KEY-----\nSECRET\n")
        _write(self.repo, "service-account-prod.json", '{"private_key": "abc"}\n')
        _write(self.repo, "client_secret-prod.json", '{"secret": "xyz"}\n')
        _write(self.repo, ".ssh/id_rsa", "PRIVATE_SSH_KEY\n")
        _write(self.repo, ".aws/config", "[default]\nregion = us-east-1\n")

        # Symlink / Windows NTFS junction to .aws directory must still block child files (`aws_link/config`)
        aws_link = self.repo / "aws_link"
        aws_linked = False
        try:
            os.symlink(str(self.repo / ".aws"), str(aws_link), target_is_directory=True)
            aws_linked = True
        except OSError:
            if os.name == "nt":
                jr = subprocess.run(["cmd", "/c", "mklink", "/J", str(aws_link), str(self.repo / ".aws")], capture_output=True, text=True)
                aws_linked = jr.returncode == 0
        if aws_linked:
            try:
                import cm_helpers
                self.assertTrue(cm_helpers._should_skip_sensitive(str(aws_link / "config")))
                self.assertIsNone(memir.extract_file(str(self.repo), "aws_link/config"))
                with self.assertRaises(ValueError):
                    memir.ensure_within_root(str(self.repo), "aws_link/config")
            finally:
                if os.name == "nt" and not os.path.islink(aws_link):
                    subprocess.run(["cmd", "/c", "rmdir", str(aws_link)], capture_output=True)
                else:
                    aws_link.unlink(missing_ok=True)

        # discover_files & extract_file must skip secret files
        rels, _ = memir.discover_files(str(self.repo))
        for secret_rel in (".env", ".env.local", "certs/prod.pem", "service-account-prod.json", "client_secret-prod.json", ".ssh/id_rsa"):
            self.assertNotIn(secret_rel, rels)
            self.assertIsNone(memir.extract_file(str(self.repo), secret_rel))

        # ensure_within_root & slice_target block secrets while allowing .env.example
        for secret_rel in (".env", ".env.local", "certs/prod.pem", "service-account-prod.json", ".ssh/id_rsa"):
            with self.assertRaises(ValueError):
                memir.ensure_within_root(str(self.repo), secret_rel)
            sl = memir.slice_target(str(self.repo), f"{secret_rel}:1-5")
            self.assertIn("Blocked", sl)
            self.assertNotIn("super_secret", sl)
            self.assertNotIn("PRIVATE", sl)

        sl_ok = memir.slice_target(str(self.repo), ".env.example:1-5")
        self.assertIn("example_placeholder", sl_ok)

        # Opt-in CODEMODE_ALLOW_SECRETS=1 override works cleanly
        old_env = os.environ.get("CODEMODE_ALLOW_SECRETS")
        try:
            os.environ["CODEMODE_ALLOW_SECRETS"] = "1"
            sl_override = memir.slice_target(str(self.repo), ".env:1-5")
            self.assertIn("super_secret_env_1", sl_override)
        finally:
            if old_env is None:
                os.environ.pop("CODEMODE_ALLOW_SECRETS", None)
            else:
                os.environ["CODEMODE_ALLOW_SECRETS"] = old_env

        # Standalone memir/server.py blocks .ssh cwd and .env slice
        proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "memir" / "server.py"), "--workspace-root", str(self.repo)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        try:
            def rpc(rid, method, params=None):
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            r_ssh = rpc(2, "tools/call", {"name": "ir_read", "arguments": {"op": "map", "cwd": str(self.repo / ".ssh")}})
            self.assertTrue(r_ssh["result"]["isError"])
            self.assertIn("sensitive", r_ssh["result"]["content"][0]["text"].lower())

            r_env = rpc(3, "tools/call", {"name": "ir_read", "arguments": {"op": "slice", "cwd": str(self.repo), "target": ".env:1-5"}})
            self.assertIn("Blocked", r_env["result"]["content"][0]["text"])
            self.assertNotIn("super_secret_env_1", r_env["result"]["content"][0]["text"])
        finally:
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
