"""Render results/<run-id>/report.md (+ cost/latency/accuracy charts)."""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from . import paths

TYPES = ["outline", "slice", "search_files", "search_regex", "search_glob", "callers", "impact", "map", "diff"]


def _load(p: Path) -> List[Dict]:
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _pairs(rows: List[Dict]) -> Dict[str, Dict[str, Dict]]:
    out: Dict[str, Dict[str, Dict]] = defaultdict(dict)
    for r in rows:
        out[r["qid"]][r["arm"]] = r
    return out


def _fmt(n: float) -> str:
    return f"{n:,.0f}"


def _ratio(base: float, mem: float) -> str:
    if mem == 0:
        return "n/a"
    return f"{base / mem:.2f}×"


def cost_summary(rows: List[Dict]) -> List[Dict]:
    """Per query type: totals over queries BOTH arms passed (failed pairs excluded)."""
    pairs = _pairs(rows)
    out = []
    for t in TYPES + ["ALL"]:
        sel = [p for p in pairs.values() if "memir" in p and "baseline" in p and (t == "ALL" or p["memir"]["type"] == t)]
        both = [p for p in sel if p["memir"]["pass"] and p["baseline"]["pass"]]
        if not sel:
            continue
        agg = {"type": t, "n": len(sel), "both_pass": len(both),
               "memir_pass": sum(p["memir"]["pass"] for p in sel), "baseline_pass": sum(p["baseline"]["pass"] for p in sel)}
        for arm in ("memir", "baseline"):
            for k in ("bytes_norm", "tok_o200k", "tok_cl100k", "calls"):
                agg[f"{arm}_{k}"] = sum(p[arm][k] for p in both)
        agg["losses"] = sum(1 for p in both if p["memir"]["bytes_norm"] > p["baseline"]["bytes_norm"])
        out.append(agg)
    return out


def _lat_table(lat: List[Dict]) -> List[str]:
    from .tier1 import _stats

    groups = defaultdict(lambda: {"cold": [], "warm": [], "spawn": []})
    for r in lat:
        g = groups[(r["repo"], r["op"])]
        g[r["phase"]].append(r["ms"])
        if r["phase"] == "cold":
            g["spawn"].append(r.get("spawn_ms", 0))
    lines = ["| Repo | Op | Cold median | Cold p90 | Cold min | Warm median | Warm p90 | Warm min | Server spawn (median) |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for (repo, op), g in groups.items():
        c, w = _stats(g["cold"]), _stats(g["warm"])
        sp = statistics.median(g["spawn"]) if g["spawn"] else 0
        lines.append(f"| {repo} | {op} | {c.get('median')} ms | {c.get('p90')} ms | {c.get('min')} ms | "
                     f"{w.get('median')} ms | {w.get('p90')} ms | {w.get('min')} ms | {sp:.0f} ms |")
    return lines


def _acc_rows(acc: List[Dict], adjud: Dict) -> List[str]:
    lines = ["| Repo | Bucket | n | MemIR P | MemIR R | MemIR F1 | grep-oracle P | grep-oracle R | grep-oracle F1 | MemIR output truncated |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    groups = defaultdict(list)
    for r in acc:
        groups[(r["repo"], r["bucket"])].append(r)
        groups[(r["repo"], "all")].append(r)
        groups[("ALL", r["bucket"])].append(r)
        groups[("ALL", "all")].append(r)

    def m(rs, arm, k):
        return statistics.mean(r[arm][k] for r in rs) if rs else 0.0
    order = sorted(groups, key=lambda k: (k[0] == "ALL", k[0], ["low", "medium", "high", "all"].index(k[1])))
    for key in order:
        rs = groups[key]
        lines.append(f"| {key[0]} | {key[1]} | {len(rs)} | {m(rs,'memir','pairs_p'):.3f} | {m(rs,'memir','pairs_r'):.3f} | "
                     f"{m(rs,'memir','pairs_f1'):.3f} | {m(rs,'grep','pairs_p'):.3f} | {m(rs,'grep','pairs_r'):.3f} | "
                     f"{m(rs,'grep','pairs_f1'):.3f} | {sum(r['memir_truncated'] for r in rs)}/{len(rs)} |")
    return lines


def _charts(run_dir: Path, summ: List[Dict], lat: List[Dict], sut_label: str = "MemIR-MCP") -> List[str]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return []
    made = []
    rows = [s for s in summ if s["type"] != "ALL" and s["both_pass"]]
    if rows:
        fig, ax = plt.subplots(figsize=(9, 4.5), dpi=120)
        xs = range(len(rows))
        ax.bar([x - 0.2 for x in xs], [s["baseline_tok_o200k"] for s in rows], 0.4, label="Baseline (built-ins)", color="#9aa5b1")
        ax.bar([x + 0.2 for x in xs], [s["memir_tok_o200k"] for s in rows], 0.4, label=sut_label, color="#2f6fde")
        ax.set_xticks(list(xs))
        ax.set_xticklabels([f"{s['type']}\n(n={s['both_pass']})" for s in rows], fontsize=8)
        ax.set_yscale("log")
        ax.set_ylabel("o200k tokens ingested (sum, log scale)")
        ax.set_title("Context cost over queries both arms answered correctly (lower is better)")
        ax.legend()
        fig.tight_layout()
        for ext in ("svg", "png"):
            fig.savefig(run_dir / f"cost.{ext}")
        plt.close(fig)
        made += ["cost.png", "cost.svg"]
    if lat:
        from .tier1 import _stats
        keys = sorted({(r["repo"], r["op"]) for r in lat})
        fig, ax = plt.subplots(figsize=(13, 5.4), dpi=120)
        xs = range(len(keys))
        cold = [_stats([r["ms"] for r in lat if (r["repo"], r["op"]) == k and r["phase"] == "cold"]).get("median", 0) for k in keys]
        warm = [_stats([r["ms"] for r in lat if (r["repo"], r["op"]) == k and r["phase"] == "warm"]).get("median", 0) for k in keys]
        ax.bar([x - 0.2 for x in xs], cold, 0.4, label="cold (median)", color="#e0884f")
        ax.bar([x + 0.2 for x in xs], warm, 0.4, label="warm (median)", color="#3a9d5d")
        ax.set_xticks(list(xs))
        labels = [f"{k[0]} · {'search' if k[1] == 'search_files' else k[1]}" for k in keys]
        ax.set_xticklabels(labels, fontsize=8, rotation=35, ha="right", rotation_mode="anchor")
        ax.set_yscale("log")
        ax.set_ylabel("ms (log scale)")
        ax.set_title("MemIR cm_read latency per op, cold vs warm")
        ax.legend()
        fig.tight_layout()
        for ext in ("svg", "png"):
            fig.savefig(run_dir / f"latency.{ext}")
        plt.close(fig)
        made += ["latency.png", "latency.svg"]
    return made


def render(run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    q = _load(run_dir / "queries.jsonl")
    lat = _load(run_dir / "latency.jsonl")
    acc = _load(run_dir / "accuracy.jsonl")
    edits = _load(run_dir / "edits.jsonl")
    replay = _load(run_dir / "replay.jsonl")
    schema = _load(run_dir / "schema.jsonl")
    env = json.loads((run_dir / "environment.json").read_text(encoding="utf-8")) if (run_dir / "environment.json").exists() else {}
    adj_path = paths.GROUND_TRUTH / "adjudicated_scores.json"
    adjud = json.loads(adj_path.read_text(encoding="utf-8")) if adj_path.exists() else {}
    summ = cost_summary(q)
    m = env.get("memir", {})
    sut_ver = m.get("tag") or (f"v{m.get('plugin_version')}" if m.get("plugin_version") else "SUT")
    charts = _charts(run_dir, summ, lat, sut_label=f"MemIR-MCP {sut_ver}")
    L: List[str] = []
    L.append(f"# MemIR-Bench Tier 1 report — run `{run_dir.name}`\n")
    mach = env.get("machine", {})
    qset = env.get("run", {}).get("query_set", "original")
    L.append(f"- **System under test:** MemIR-MCP `{m.get('tag')}` (commit `{str(m.get('commit',''))[:12]}`), mode `{env.get('server_mode')}`; "
             f"`server.py` sha256 `{m.get('sha256', {}).get('server.py', '')[:16]}…` (all hashes in `environment.json`).")
    L.append(f"- **Query set:** `{qset}` · **Corpus:** " + ", ".join(f"{k} `{v[:12]}`" for k, v in env.get("corpus", {}).items()))
    L.append(f"- **Machine:** {mach.get('os')} · {mach.get('cpu_count')} logical CPUs · {mach.get('ram_gb')} GB RAM · Python {mach.get('python')} · "
             f"rg found by MemIR: {env.get('tools', {}).get('rg_found_by_memir')} {env.get('tools', {}).get('rg_version','')}")
    L.append(f"- **Tokens** are `tiktoken` proxies (`o200k_base`, `cl100k_base`), not Gemini's tokenizer. Bytes are counted on path-normalized text.")
    L.append(f"- Method: [`docs/benchmarks/methodology.md`](../../../docs/benchmarks/methodology.md) · baseline policies: "
             f"[`docs/benchmarks/baseline-policies.md`](../../../docs/benchmarks/baseline-policies.md)\n")

    # ---- completeness
    L.append("## 1. Answer completeness (every query has a checker)\n")
    L.append("| Query type | n | MemIR pass | Baseline pass |")
    L.append("|---|---:|---:|---:|")
    for s in summ:
        L.append(f"| {s['type']} | {s['n']} | {s['memir_pass']}/{s['n']} | {s['baseline_pass']}/{s['n']} |")
    fails = [r for r in q if not r["pass"]]
    if fails:
        L.append("\nFailed answers (a cheaper answer that fails its checker is a loss, not a win):\n")
        L.append("| Query | Arm | Why |")
        L.append("|---|---|---|")
        for r in sorted(fails, key=lambda r: (r["arm"], r["qid"])):
            L.append(f"| {r['qid']} | {r['arm']} | {r['detail'][:140].replace('|', '/')} |")

    # ---- cost
    L.append("\n## 2. Context cost (only queries both arms answered correctly)\n")
    L.append("| Query type | n (both pass) | Baseline bytes | MemIR bytes | Baseline o200k | MemIR o200k | Baseline cl100k | MemIR cl100k | Baseline calls | MemIR calls | o200k ratio (base/MemIR) | Queries where MemIR cost more |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for s in summ:
        L.append(f"| {s['type']} | {s['both_pass']} | {_fmt(s['baseline_bytes_norm'])} | {_fmt(s['memir_bytes_norm'])} | "
                 f"{_fmt(s['baseline_tok_o200k'])} | {_fmt(s['memir_tok_o200k'])} | {_fmt(s['baseline_tok_cl100k'])} | {_fmt(s['memir_tok_cl100k'])} | "
                 f"{s['baseline_calls']} | {s['memir_calls']} | {_ratio(s['baseline_tok_o200k'], s['memir_tok_o200k'])} | "
                 f"{'**' + str(s['losses']) + ' LOSS**' if s['losses'] else '0'} |")
    if "cost.png" in charts:
        L.append("\n![context cost](cost.png)\n")
    losses = [(qid, p) for qid, p in _pairs(q).items() if p["memir"]["pass"] and p["baseline"]["pass"]
              and p["memir"]["bytes_norm"] > p["baseline"]["bytes_norm"]]
    if losses:
        L.append("Per-query LOSSES (MemIR ingested more bytes than the baseline on a query both answered):\n")
        L.append("| Query | MemIR bytes | Baseline bytes |")
        L.append("|---|---:|---:|")
        for qid, p in sorted(losses):
            L.append(f"| {qid} | {p['memir']['bytes_norm']:,} | {p['baseline']['bytes_norm']:,} |")

    # ---- latency
    L.append("\n## 3. Latency (MemIR `cm_read` over stdio)\n")
    L.append("Cold = new server process + deleted `.memir/` + fresh compact-epoch file (OS file cache not controlled). "
             "Warm = same process, repeated call; dedup cleared before each rep. Baseline latency is not compared: the "
             "emulated built-ins are local Python, not Antigravity's tools.\n")
    L += _lat_table(lat)
    if "latency.png" in charts:
        L.append("\n![latency](latency.png)\n")

    # ---- accuracy
    L.append("\n## 4. Accuracy of `callers:` vs. jedi ground truth (macro-averaged per symbol, (file, enclosing function) level)\n")
    L.append("Ground truth = jedi references followed by `(` (see methodology). The grep oracle = `\\bname\\s*\\(` with a perfect enclosing-function lookup. "
             "A symbol with no gold callers scores P=R=F1=1 only if nothing is predicted.\n")
    L += _acc_rows(acc, adjud)
    if acc:
        def fm(arm, k):
            return statistics.mean(r[arm][k] for r in acc)
        L.append(f"\nFile-level (callers' files only): MemIR P {fm('memir','files_p'):.3f} / R {fm('memir','files_r'):.3f} / F1 {fm('memir','files_f1'):.3f}; "
                 f"grep oracle P {fm('grep','files_p'):.3f} / R {fm('grep','files_r'):.3f} / F1 {fm('grep','files_f1'):.3f}.")
    if adjud:
        L.append("\n### 4b. Against adjudicated truth (builder-labeled disagreements, `ground_truth/adjudicated.jsonl`)\n")
        L.append("| Arm | P | R | F1 | labels |")
        L.append("|---|---:|---:|---:|---:|")
        for arm in ("memir", "grep", "jedi"):
            a = adjud.get(arm)
            if a:
                L.append(f"| {arm} | {a['p']:.3f} | {a['r']:.3f} | {a['f1']:.3f} | {adjud.get('labels', 0)} |")
        if adjud.get("note"):
            L.append("\n" + adjud["note"])

    # ---- edits
    if edits:
        L.append("\n## 5. Edit helpers: `apply_edits` (1 call) vs. one `edit_file` per hunk + verify\n")
        L.append("| Scenario | Arm | Tool calls | Bytes back | o200k | Wall ms | Outcome |")
        L.append("|---|---|---:|---:|---:|---:|---|")
        for r in edits:
            L.append(f"| {r['scenario']} | {r['arm']} | {r['calls']} | {r['bytes_norm']:,} | {r['tok_o200k']:,} | {r['ms']:.0f} | {r['outcome']} |")
        L.append("\nBaseline wall time is local emulation (no model turn per call); in a real agent each extra call is also an extra model turn.")

    # ---- replay
    if replay:
        on = [r for r in replay if r["mode"] == "dedup_on"]
        off = [r for r in replay if r["mode"] == "dedup_off"]
        L.append("\n## 6. Session replay (10 `cm_read` calls, 4 repeats, one session)\n")
        L.append(f"Dedup on: {sum(r['bytes_norm'] for r in on):,} B / {sum(r['tok_o200k'] for r in on):,} o200k · "
                 f"dedup off: {sum(r['bytes_norm'] for r in off):,} B / {sum(r['tok_o200k'] for r in off):,} o200k. "
                 "A deduped repeat returns a short stub; re-calling once more returns the full text (MemIR's documented 2nd-hit behavior).")

    # ---- schema
    if schema:
        L.append(f"\n## 7. Resident `tools/list` cost (re-measured on {sut_ver})\n")
        L.append("| Mode | Tools | Bytes | o200k | cl100k |")
        L.append("|---|---|---:|---:|---:|")
        for r in schema:
            L.append(f"| {r['mode']} | {', '.join(r['tools'])} | {r['bytes']:,} | {r['tok_o200k']} | {r['tok_cl100k']} |")
    out = run_dir / "report.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    return out
