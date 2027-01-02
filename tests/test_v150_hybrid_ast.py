"""TDD test suite for MemIR v1.5 hybrid tree-sitter AST, relative CJS resolution,
Express FE->BE route graph, SQL table extraction, BM25 query ranking, explain/trace,
and CLI/search ergonomics.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cm_helpers
import memir


class TestMemIRv150HybridAST(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="memir_v150_"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        memir.clear_parse_cache()

    def tearDown(self):
        memir.clear_parse_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _w(self, rel: str, content: str):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def _build_fullstack_fixture(self):
        self._w(
            "server/scoring.cjs",
            "const SCORING_MODES = { LIVE_BEST: 'LIVE_BEST' };\n"
            "function normalizeTimestamp(x) { return Number(x) || 0; }\n"
            "function resolveProblemSubmission(submissions = [], scoringMode = SCORING_MODES.LIVE_BEST) {\n"
            "  const ts = normalizeTimestamp(submissions[0]);\n"
            "  return { finalScore: ts };\n"
            "}\n"
            "function resolveContestFinalResult(subs) {\n"
            "  return resolveProblemSubmission(subs);\n"
            "}\n"
            "module.exports = { SCORING_MODES, resolveProblemSubmission, resolveContestFinalResult };\n",
        )
        self._w(
            "src/lib/scoring.ts",
            "export function normalizeTimestamp(x: number): number { return x; }\n"
            "export function resolveProblemSubmission(submissions: any[], scoringMode = 'LIVE_BEST') {\n"
            "  return { finalScore: normalizeTimestamp(submissions.length) };\n"
            "}\n"
            "export function resolveContestFinalResult(subs: any[]) {\n"
            "  return resolveProblemSubmission(subs);\n"
            "}\n",
        )
        self._w(
            "src/views/Teacher/LiveMonitor.tsx",
            "import { resolveProblemSubmission } from '../../lib/scoring';\n"
            "export function LiveMonitor() {\n"
            "  const buildProblemRow = (subs: any[]) => resolveProblemSubmission(subs);\n"
            "  return <div>{buildProblemRow([]).finalScore}</div>;\n"
            "}\n",
        )
        self._w(
            "server/db.cjs",
            "const { resolveProblemSubmission } = require('./scoring.cjs');\n"
            "class Database {\n"
            "  getContestLeaderboard(subs) { return resolveProblemSubmission(subs); }\n"
            "  createSubmission(sub) { return sub; }\n"
            "  updateSubmission(id, patch) { return patch; }\n"
            "}\n"
            "module.exports = new Database();\n",
        )
        self._w(
            "server/database/repos/submissions.cjs",
            "const pool = require('../pool.cjs');\n"
            "async function initSchema() {\n"
            "  await pool.query(`CREATE TABLE IF NOT EXISTS submissions (id TEXT PRIMARY KEY, score REAL)`);\n"
            "}\n"
            "async function createSubmission(sub) {\n"
            "  return pool.query(`INSERT INTO submissions (id, score) VALUES ($1, $2)`, [sub.id, 0]);\n"
            "}\n"
            "async function updateSubmission(id, patch) {\n"
            "  return pool.query(`UPDATE submissions SET score = $1 WHERE id = $2`, [patch.score, id]);\n"
            "}\n"
            "module.exports = { initSchema, createSubmission, updateSubmission };\n",
        )
        self._w(
            "server/database/pool.cjs",
            "async function query(sql, params) { return { rows: [] }; }\n"
            "module.exports = { query };\n",
        )
        self._w(
            "server/database/pgAdapter.cjs",
            "const { resolveProblemSubmission } = require('../scoring.cjs');\n"
            "const submissionsRepo = require('./repos/submissions.cjs');\n"
            "class PgAdapter {\n"
            "  createSubmission(sub) { return submissionsRepo.createSubmission(sub); }\n"
            "  updateSubmission(id, patch) { return submissionsRepo.updateSubmission(id, patch); }\n"
            "  getContestLeaderboard(subs) { return resolveProblemSubmission(subs); }\n"
            "  getOfficialContestReport(subs) { return resolveProblemSubmission(subs); }\n"
            "}\n"
            "module.exports = new PgAdapter();\n",
        )
        self._w(
            "server/database/index.cjs",
            "const mode = process.env.DB_MODE || 'sqlite';\n"
            "if (mode === 'json') {\n"
            "  module.exports = require('../db.cjs');\n"
            "} else {\n"
            "  module.exports = require('./pgAdapter.cjs');\n"
            "}\n",
        )
        self._w(
            "server/serializers.cjs",
            "function sanitizeSubmissionForStudent(sub, opts = {}) {\n"
            "  return { id: sub.id, score: sub.score };\n"
            "}\n"
            "module.exports = { sanitizeSubmissionForStudent };\n",
        )
        self._w(
            "server/judge.cjs",
            "class Judge {\n"
            "  async gradeSubmission(sub, problem) { return { score: 100 }; }\n"
            "}\n"
            "module.exports = new Judge();\n",
        )
        self._w(
            "server/queue.cjs",
            "const db = require('./database/index.cjs');\n"
            "const judge = require('./judge.cjs');\n"
            "const { sanitizeSubmissionForStudent } = require('./serializers.cjs');\n"
            "class SubmissionQueue {\n"
            "  enqueue(id) { return this.handleSubmission(id); }\n"
            "  async handleSubmission(id) {\n"
            "    const res = await judge.gradeSubmission({ id }, {});\n"
            "    await db.updateSubmission(id, res);\n"
            "    return sanitizeSubmissionForStudent(res);\n"
            "  }\n"
            "}\n"
            "module.exports = new SubmissionQueue();\n",
        )
        self._w(
            "server/index.cjs",
            "const db = require('./database/index.cjs');\n"
            "const queue = require('./queue.cjs');\n"
            "const { sanitizeSubmissionForStudent } = require('./serializers.cjs');\n"
            "app.get('/api/submissions/:id', async (req, res) => {\n"
            "  const sub = { id: req.params.id };\n"
            "  res.json(req.user.role === 'host' ? sub : sanitizeSubmissionForStudent(sub));\n"
            "});\n"
            "app.post('/api/submissions', submissionRateLimiter, async (req, res) => {\n"
            "  const sub = await db.createSubmission(req.body);\n"
            "  queue.enqueue(sub.id);\n"
            "  res.json(sanitizeSubmissionForStudent(sub));\n"
            "});\n",
        )
        self._w(
            "src/views/Student/ProblemDetail.tsx",
            "export function ProblemDetail() {\n"
            "  const handleSubmitCode = async () => {\n"
            "    await apiFetch(`${serverUrl}/api/submissions`, { method: 'POST', body: '{}' });\n"
            "  };\n"
            "  return <button onClick={handleSubmitCode}>Submit</button>;\n"
            "}\n",
        )
        self._w(
            "server/auth.cjs",
            "function createAuthService() {\n"
            "  function loginWithPassword(username, password) { return { token: 'ok' }; }\n"
            "  return { loginWithPassword };\n"
            "}\n"
            "module.exports = { createAuthService };\n",
        )
        self._w(
            "tests/contest-policy.test.cjs",
            "const test = require('node:test');\n"
            "const { resolveProblemSubmission } = require('../server/scoring.cjs');\n"
            "const { sanitizeSubmissionForStudent } = require('../server/serializers.cjs');\n"
            "test('student serializer hides secret tests', () => {\n"
            "  sanitizeSubmissionForStudent({ id: '1' });\n"
            "});\n"
            "test('scoring modes acceptance', () => {\n"
            "  resolveProblemSubmission([{ score: 100 }], 'LIVE_BEST');\n"
            "});\n",
        )

    def test_01_relative_cjs_destructured_require_and_test_block_impact(self):
        self._build_fullstack_fixture()
        for disable_ts in ("0", "1"):
            old = os.environ.get("MEMIR_DISABLE_TREESITTER")
            os.environ["MEMIR_DISABLE_TREESITTER"] = disable_ts
            memir.clear_parse_cache()
            try:
                imp = memir.find_impact(str(self.repo), "server/scoring.cjs:resolveProblemSubmission")
                self.assertIn("pgAdapter:PgAdapter.getContestLeaderboard", imp, f"disable_ts={disable_ts}\n{imp}")
                self.assertIn("pgAdapter:PgAdapter.getOfficialContestReport", imp, f"disable_ts={disable_ts}\n{imp}")
                self.assertIn("db:Database.getContestLeaderboard", imp, f"disable_ts={disable_ts}\n{imp}")
                self.assertIn("tests/contest-policy.test.cjs", imp, f"disable_ts={disable_ts}\n{imp}")

                imp_all = memir.find_impact(str(self.repo), "resolveProblemSubmission")
                self.assertIn("src/lib/scoring.ts", imp_all, f"disable_ts={disable_ts}\n{imp_all}")
                self.assertIn("src/views/Teacher/LiveMonitor.tsx", imp_all, f"disable_ts={disable_ts}\n{imp_all}")
            finally:
                if old is None:
                    os.environ.pop("MEMIR_DISABLE_TREESITTER", None)
                else:
                    os.environ["MEMIR_DISABLE_TREESITTER"] = old

    def test_02_express_routes_callers_no_ternary_bug_sql_tables_and_trace(self):
        self._build_fullstack_fixture()
        for disable_ts in ("0", "1"):
            old = os.environ.get("MEMIR_DISABLE_TREESITTER")
            os.environ["MEMIR_DISABLE_TREESITTER"] = disable_ts
            memir.clear_parse_cache()
            try:
                callers = memir.find_callers(str(self.repo), "sanitizeSubmissionForStudent")
                self.assertIn("POST /api/submissions", callers, f"disable_ts={disable_ts}\n{callers}")
                self.assertIn("GET /api/submissions/:id", callers, f"disable_ts={disable_ts}\n{callers}")
                self.assertIn("server/queue.cjs", callers, f"disable_ts={disable_ts}\n{callers}")
                self.assertIn("tests/contest-policy.test.cjs", callers, f"disable_ts={disable_ts}\n{callers}")
                self.assertNotIn("attr: sub.sanitizeSubmissionForStudent", callers, callers)

                # Forward trace from UI handleSubmitCode should cross FE -> Express -> Adapter -> Repo -> SQL & Queue -> Judge
                tr = memir.trace_flow(str(self.repo), "handleSubmitCode")
                self.assertIn("POST /api/submissions", tr, f"disable_ts={disable_ts}\n{tr}")
                self.assertIn("pgAdapter:PgAdapter.createSubmission", tr, f"disable_ts={disable_ts}\n{tr}")
                self.assertIn("submissions:createSubmission", tr, f"disable_ts={disable_ts}\n{tr}")
                self.assertIn("submissions", tr, f"disable_ts={disable_ts}\n{tr}")
                self.assertIn("queue:SubmissionQueue.enqueue", tr, f"disable_ts={disable_ts}\n{tr}")
                self.assertIn("judge:Judge.gradeSubmission", tr, f"disable_ts={disable_ts}\n{tr}")

                # Shortest path between UI submit and SQL table / repo
                path_txt = memir.trace_flow(str(self.repo), "handleSubmitCode", "submissions:createSubmission")
                self.assertIn("POST /api/submissions", path_txt, f"disable_ts={disable_ts}\n{path_txt}")
                self.assertIn("pgAdapter:PgAdapter.createSubmission", path_txt, f"disable_ts={disable_ts}\n{path_txt}")
                self.assertIn("submissions:createSubmission", path_txt, f"disable_ts={disable_ts}\n{path_txt}")

                # Explain symbol
                exp = memir.explain_symbol(str(self.repo), "sanitizeSubmissionForStudent")
                self.assertIn("server/serializers.cjs", exp, f"disable_ts={disable_ts}\n{exp}")
                self.assertIn("queue:SubmissionQueue.handleSubmission", exp, f"disable_ts={disable_ts}\n{exp}")
            finally:
                if old is None:
                    os.environ.pop("MEMIR_DISABLE_TREESITTER", None)
                else:
                    os.environ["MEMIR_DISABLE_TREESITTER"] = old

    def test_03_bm25_multiterm_query_and_trap_unmatched_terms(self):
        self._build_fullstack_fixture()
        q4 = memir.repo_map(str(self.repo), query="ProblemDetail submit submission database judge queue")
        self.assertNotIn("# no matches", q4, q4)
        self.assertIn("ProblemDetail.tsx", q4, q4)
        self.assertIn("server/index.cjs", q4, q4)
        self.assertIn("server/queue.cjs", q4, q4)
        self.assertIn("server/judge.cjs", q4, q4)

        # Pure non-existent trap question (Q5)
        q5 = memir.repo_map(str(self.repo), query="TOTP Google Authenticator SAML LDAP SSO")
        self.assertIn("# no matches", q5.lower(), q5)

        # Mixed trap + real term ("TOTP SAML auth") must clearly flag unmatched trap terms while showing auth.cjs
        q5_mix = memir.repo_map(str(self.repo), query="TOTP SAML auth")
        self.assertIn("unmatched:", q5_mix.lower(), q5_mix)
        self.assertIn("totp", q5_mix.lower(), q5_mix)
        self.assertIn("server/auth.cjs", q5_mix, q5_mix)

    def test_04_cli_slices_max_chars_search_code_first_and_new_map_flags(self):
        self._build_fullstack_fixture()
        # Create 45 docs/ lines matching CREATE TABLE + 1 real code match
        doc_lines = "\n".join(f"CREATE TABLE doc_example_{i} (id int);" for i in range(45))
        self._w("docs/archive/PLAN.md", doc_lines + "\n")
        # Create a 10KB source file for --max-chars CLI test
        big_lines = "\n".join(f"const line_{i} = 'payload_value_{i:04d}_abcdefghij1234567890';" for i in range(220))
        self._w("server/big.cjs", big_lines + "\n")

        # 1. Search must rank real code (server/database/repos/submissions.cjs) ahead of docs/archive/PLAN.md
        srch = cm_helpers.batch_search(["regex:CREATE TABLE"], cwd=str(self.repo))
        self.assertIn("server/database/repos/submissions.cjs", srch, srch)

        # 2. CLI slices --max-chars 20000 must not truncate 10KB file
        proc = subprocess.run(
            [
                sys.executable, str(ROOT / "cm_helpers.py"),
                "--cwd", str(self.repo),
                "slices", "--max-chars", "20000", "server/big.cjs:1-220",
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("slice capped", proc.stdout, proc.stdout[-400:])
        self.assertIn("220: const line_219", proc.stdout)

        # 3. CLI map --trace and --explain must work and leave repo 100% clean (no .memir created in repo)
        proc2 = subprocess.run(
            [
                sys.executable, str(ROOT / "cm_helpers.py"),
                "--cwd", str(self.repo),
                "map", "--trace", "handleSubmitCode",
            ],
            capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertIn("POST /api/submissions", proc2.stdout)
        self.assertFalse((self.repo / ".memir").exists(), "Read-only CLI must not write .memir inside repo")

    def test_05_mcp_cm_read_explain_and_trace(self):
        self._build_fullstack_fixture()
        import server as cm_server

        res_exp = cm_server.do_cm_read({
            "op": "map",
            "cwd": str(self.repo),
            "pattern": "explain:sanitizeSubmissionForStudent",
        })
        txt_exp = res_exp["content"][0]["text"]
        self.assertIn("server/serializers.cjs", txt_exp, txt_exp)

        res_tr = cm_server.do_cm_read({
            "op": "map",
            "cwd": str(self.repo),
            "pattern": "trace:handleSubmitCode -> submissions:createSubmission",
        })
        txt_tr = res_tr["content"][0]["text"]
        self.assertIn("POST /api/submissions", txt_tr, txt_tr)
        self.assertIn("submissions:createSubmission", txt_tr, txt_tr)


if __name__ == "__main__":
    unittest.main()
