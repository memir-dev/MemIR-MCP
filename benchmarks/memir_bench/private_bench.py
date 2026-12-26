"""Read-only private-repository aggregate benchmark (latency + bytes only).

Privacy & safety contract:
- Target repositories are supplied at runtime via CLI args (never hardcoded in tracked files).
- Runs MemIR in strict `--readonly` mode (`CODEMODE_MODE=readonly`) and verifies 0 filesystem
  writes to every target repository (never creates, modifies, or deletes `.memir/`).
- Emits ONLY anonymous aggregate metrics (`private-repo-01`, counts, extension mix, latency ms,
  byte/token totals, compression ratios) — NEVER repo names, paths, filenames, symbol names,
  or code snippets.
- Runs a pre-write privacy assertion blocking any output that contains user paths, secrets,
  or any input repository's basename/path segments.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from . import envinfo, paths, scrub
from .client import MemIRServer
from .tier1 import _stats, server_env, tokens

SOURCE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".luau", ".lua", ".go", ".rs", ".java", ".kt", ".cs",
    ".cpp", ".cc", ".c", ".h", ".hpp", ".rb", ".php", ".swift",
}
SKIP_DIRS = {".git", ".memir", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", "target"}
GENERIC_SEARCH_PATTERNS = [
    "files:\\breturn\\b",
    "files:\\bimport\\b",
    "files:\\bfunction\\b",
]


def _list_repo_files(root: Path) -> List[str]:
    if (root / ".git").exists():
        r = subprocess.run(["git", "ls-files"], cwd=str(root), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode == 0:
            return [f.replace("\\", "/") for f in r.stdout.splitlines() if f.strip()]
    out: List[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            rel = Path(dirpath, fn).relative_to(root).as_posix()
            out.append(rel)
    return sorted(out)


def _memir_snapshot(root: Path) -> Tuple[bool, List[Tuple[str, int, int]]]:
    d = root / ".memir"
    if not d.exists():
        return False, []
    entries = []
    for p in sorted(d.rglob("*")):
        try:
            st = p.stat()
            entries.append((p.relative_to(d).as_posix(), st.st_size, int(st.st_mtime_ns)))
        except OSError:
            pass
    return True, entries


def _sample_source_files(root: Path, src_files: List[str], limit: int = 5) -> List[Tuple[str, int, int]]:
    """Return up to `limit` (rel_path, size_bytes, line_count) spread across file sizes."""
    sized: List[Tuple[str, int, int]] = []
    for rel in src_files:
        p = root / rel
        try:
            sz = p.stat().st_size
            if sz < 256 or sz > 2 * 1024 * 1024:
                continue
            txt = p.read_text(encoding="utf-8", errors="replace")
            nlines = len(txt.splitlines())
            if nlines >= 20:
                sized.append((rel, sz, nlines))
        except OSError:
            continue
    if not sized:
        return []
    sized.sort(key=lambda x: (-x[1], x[0]))
    if len(sized) <= limit:
        return sized
    idxs = sorted({int(round(i * (len(sized) - 1) / (limit - 1))) for i in range(limit)})
    return [sized[i] for i in idxs]


def _bump_epoch(epoch_file: Path, tag: str) -> None:
    epoch_file.write_text(f"{tag}-{time.perf_counter_ns()}\n", encoding="utf-8")


def assert_private_clean(text: str, repo_paths: Sequence[Path]) -> None:
    hits = scrub.scan_text(text)
    if hits:
        raise ValueError(f"Privacy violation (path/secret scan): {hits[:5]}")
    for rp in repo_paths:
        name = Path(rp).resolve().name
        if len(name) >= 3 and re.search(re.escape(name), text, re.IGNORECASE):
            raise ValueError(f"Privacy violation: input repo name leaked into aggregate output")


def benchmark_single_repo(repo_root: Path, anon_id: str, memir_dir: Path, state_dir: Path,
                          cold_n: int = 2, warm_n: int = 5) -> Dict:
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {anon_id}")
    before_memir = _memir_snapshot(root)

    tracked = _list_repo_files(root)
    ext_counts: Counter = Counter()
    src_files: List[str] = []
    src_bytes = 0
    for rel in tracked:
        ext = Path(rel).suffix.lower()
        if ext in SOURCE_EXTS:
            p = root / rel
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            src_files.append(rel)
            ext_counts[ext] += 1
            src_bytes += sz

    sampled = _sample_source_files(root, src_files, limit=5)

    def _ro_env(tag: str) -> Tuple[Dict[str, str], Path]:
        env = server_env(state_dir / f"{anon_id}-{tag}")
        env["CODEMODE_MODE"] = "readonly"
        ep = Path(env["CODEMODE_COMPACT_EPOCH_FILE"])
        ep.write_text("init-0\n", encoding="utf-8")
        return env, ep

    # 1. map (process-cold + warm)
    map_cold_ms: List[float] = []
    map_warm_ms: List[float] = []
    map_bytes = 0
    map_o200k = 0
    map_errors = 0
    map_ok = False
    for c in range(cold_n):
        env, ep = _ro_env(f"map-c{c}")
        with MemIRServer(memir_dir, env=env, timeout=300) as srv:
            r = srv.call("cm_read", {"op": "map", "cwd": str(root)})
            map_cold_ms.append(round(r.ms, 2))
            if r.is_error:
                map_errors += 1
            if c == cold_n - 1:
                map_ok = not r.is_error
                map_bytes = len(r.text.encode("utf-8"))
                map_o200k = tokens(r.text)[0]
                for w in range(warm_n):
                    _bump_epoch(ep, f"map-w{w}")
                    r2 = srv.call("cm_read", {"op": "map", "cwd": str(root)})
                    map_warm_ms.append(round(r2.ms, 2))
                    if r2.is_error:
                        map_errors += 1
                        map_ok = False

    # 2. outline, slices, generic search (single readonly server + epoch bump for warm reps)
    outline_ms: List[float] = []
    outline_memir_bytes = 0
    outline_memir_o200k = 0
    outline_raw_bytes = 0
    outline_raw_o200k = 0

    slice_ms: List[float] = []
    slice_memir_bytes = 0
    slice_memir_o200k = 0
    slice_raw_bytes = 0
    slice_raw_o200k = 0

    search_ms: List[float] = []
    search_memir_bytes = 0
    search_memir_o200k = 0

    env, ep = _ro_env("ops")
    with MemIRServer(memir_dir, env=env, timeout=300) as srv:
        for idx, (rel, sz, nlines) in enumerate(sampled):
            raw_txt = (root / rel).read_text(encoding="utf-8", errors="replace")
            raw_b = len(raw_txt.encode("utf-8"))
            raw_tok = tokens(raw_txt)[0]

            r_out = srv.call("cm_read", {"op": "outline", "cwd": str(root), "paths": [rel]})
            outline_ms.append(round(r_out.ms, 2))
            outline_memir_bytes += len(r_out.text.encode("utf-8"))
            outline_memir_o200k += tokens(r_out.text)[0]
            outline_raw_bytes += raw_b
            outline_raw_o200k += raw_tok

            hi = min(nlines, 80)
            r_sl = srv.call("cm_read", {"op": "slices", "cwd": str(root), "ranges": [f"{rel}:1-{hi}"]})
            slice_ms.append(round(r_sl.ms, 2))
            slice_memir_bytes += len(r_sl.text.encode("utf-8"))
            slice_memir_o200k += tokens(r_sl.text)[0]
            slice_raw_bytes += raw_b
            slice_raw_o200k += raw_tok

        for pidx, pat in enumerate(GENERIC_SEARCH_PATTERNS):
            _bump_epoch(ep, f"search-{pidx}")
            r_s = srv.call("cm_read", {"op": "search", "cwd": str(root), "pattern": pat})
            search_ms.append(round(r_s.ms, 2))
            search_memir_bytes += len(r_s.text.encode("utf-8"))
            search_memir_o200k += tokens(r_s.text)[0]

    after_memir = _memir_snapshot(root)
    if before_memir != after_memir:
        raise RuntimeError(f"Read-only violation: .memir state changed on {anon_id}")

    return {
        "repo_id": anon_id,
        "tracked_files": len(tracked),
        "source_files": len(src_files),
        "source_bytes": src_bytes,
        "top_extensions": dict(ext_counts.most_common(5)),
        "preexisting_memir_dir": before_memir[0],
        "zero_repo_writes_verified": True,
        "ops": {
            "map": {
                "ok": map_ok,
                "cold": _stats(map_cold_ms),
                "warm": _stats(map_warm_ms),
                "memir_bytes": map_bytes,
                "memir_o200k": map_o200k,
                "compression_vs_source": round(src_bytes / map_bytes, 1) if (map_ok and map_bytes) else None,
                "errors": map_errors,
            },
            "outline": {
                "n_files": len(sampled),
                "ms": _stats(outline_ms),
                "memir_bytes": outline_memir_bytes,
                "memir_o200k": outline_memir_o200k,
                "raw_bytes": outline_raw_bytes,
                "raw_o200k": outline_raw_o200k,
                "o200k_ratio": round(outline_raw_o200k / outline_memir_o200k, 2) if outline_memir_o200k else 0.0,
            },
            "slices": {
                "n_files": len(sampled),
                "ms": _stats(slice_ms),
                "memir_bytes": slice_memir_bytes,
                "memir_o200k": slice_memir_o200k,
                "raw_bytes": slice_raw_bytes,
                "raw_o200k": slice_raw_o200k,
                "o200k_ratio": round(slice_raw_o200k / slice_memir_o200k, 2) if slice_memir_o200k else 0.0,
            },
            "search": {
                "n_queries": len(GENERIC_SEARCH_PATTERNS),
                "ms": _stats(search_ms),
                "memir_bytes": search_memir_bytes,
                "memir_o200k": search_memir_o200k,
            },
        },
    }


def run_private(repo_paths: Sequence[str | Path], run_id: Optional[str] = None,
                memir_dir: Optional[Path] = None, cold_n: int = 2, warm_n: int = 5,
                out_dir: Optional[Path] = None, log=print) -> Path:
    resolved = [Path(p).resolve() for p in repo_paths]
    if not resolved:
        raise ValueError("Provide at least one local repository path via --repo")
    mdir = Path(memir_dir) if memir_dir else paths.MEMIR_DIR
    run_id = run_id or _dt.datetime.now().strftime("%Y-%m-%d-private")
    out = Path(out_dir) if out_dir else (paths.RESULTS / run_id)
    out.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="state-priv-", dir=str(paths.CACHE)))
    t0 = time.time()
    rows = []
    try:
        for i, rp in enumerate(resolved, 1):
            anon_id = f"private-repo-{i:02d}"
            log(f"[private-bench] {anon_id} (read-only)")
            row = benchmark_single_repo(rp, anon_id, mdir, state, cold_n=cold_n, warm_n=warm_n)
            rows.append(row)
            comp = f"{row['ops']['map']['compression_vs_source']}x" if row['ops']['map'].get('ok') else "ERROR"
            log(f"  {anon_id}: src={row['source_files']} files ({row['source_bytes']:,} B) | "
                f"map cold={row['ops']['map']['cold'].get('median')}ms warm={row['ops']['map']['warm'].get('median')}ms "
                f"({comp}) | outline={row['ops']['outline']['o200k_ratio']}x")
    finally:
        shutil.rmtree(state, ignore_errors=True)

    ok_map_rows = [r for r in rows if r["ops"]["map"].get("ok")]
    env_meta = envinfo.collect({"CODEMODE_MODE": "readonly"}, memir_dir=mdir)
    payload = {
        "run_id": run_id,
        "started_utc": _dt.datetime.fromtimestamp(t0, _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_s": round(time.time() - t0, 1),
        "mode": "readonly",
        "privacy_policy": "aggregates_only_no_names_paths_or_snippets",
        "memir": {"tag": env_meta["memir"]["tag"], "commit": env_meta["memir"]["commit"],
                  "plugin_version": env_meta["memir"]["plugin_version"]},
        "machine": env_meta["machine"],
        "repo_count": len(rows),
        "aggregates": {
            "total_source_files": sum(r["source_files"] for r in rows),
            "total_source_bytes": sum(r["source_bytes"] for r in rows),
            "map_ok_repos": len(ok_map_rows),
            "map_error_repos": len(rows) - len(ok_map_rows),
            "map_cold_median_ms": round(statistics.median(r["ops"]["map"]["cold"]["median"] for r in ok_map_rows), 2) if ok_map_rows else None,
            "map_warm_median_ms": round(statistics.median(r["ops"]["map"]["warm"]["median"] for r in ok_map_rows), 2) if ok_map_rows else None,
            "outline_raw_o200k": sum(r["ops"]["outline"]["raw_o200k"] for r in rows),
            "outline_memir_o200k": sum(r["ops"]["outline"]["memir_o200k"] for r in rows),
            "outline_o200k_ratio": round(
                sum(r["ops"]["outline"]["raw_o200k"] for r in rows)
                / max(1, sum(r["ops"]["outline"]["memir_o200k"] for r in rows)),
                2,
            ),
            "slices_raw_o200k": sum(r["ops"]["slices"]["raw_o200k"] for r in rows),
            "slices_memir_o200k": sum(r["ops"]["slices"]["memir_o200k"] for r in rows),
            "slices_o200k_ratio": round(
                sum(r["ops"]["slices"]["raw_o200k"] for r in rows)
                / max(1, sum(r["ops"]["slices"]["memir_o200k"] for r in rows)),
                2,
            ),
            "all_zero_repo_writes": all(r["zero_repo_writes_verified"] for r in rows),
        },
        "repos": rows,
    }
    json_text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    md_text = _render_private_md(payload)
    assert_private_clean(json_text, resolved)
    assert_private_clean(md_text, resolved)
    (out / "private_aggregates.json").write_text(json_text, encoding="utf-8", newline="\n")
    (out / "private_report.md").write_text(md_text, encoding="utf-8", newline="\n")
    return out


def _render_private_md(payload: Dict) -> str:
    m = payload["memir"]
    agg = payload["aggregates"]
    L = [
        f"# Private-Repository Read-Only Aggregates — `{payload['run_id']}`\n",
        f"- **System under test:** MemIR-MCP `{m['tag']}` (`{str(m['commit'])[:12]}`), strict `readonly` mode (0 repo writes verified on all repos).",
        f"- **Privacy disclosure:** Only anonymized repo IDs, file counts, extension mixes, latency (ms), and byte/o200k aggregates are recorded. No repository names, file paths, symbol names, or source snippets appear anywhere in this output.\n",
        "## Per-Repository Aggregates\n",
        "| Anon ID | Source files | Source size | Top extensions | `map` cold → warm | `map` bytes (compression) | `outline` (5 files) o200k ratio | `slices` (5×80L) o200k ratio | `search` (3 generic) med ms | 0 writes |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in payload["repos"]:
        exts = ", ".join(f"`{k}`:{v}" for k, v in list(r["top_extensions"].items())[:3])
        mo = r["ops"]["map"]
        oo = r["ops"]["outline"]
        so = r["ops"]["slices"]
        qo = r["ops"]["search"]
        map_cell = (
            f"{mo['memir_bytes']:,} B ({mo['compression_vs_source']}×)"
            if mo.get("ok")
            else f"**ERROR** ({mo['errors']} err; excluded from compression)"
        )
        map_lat_cell = (
            f"{mo['cold'].get('median')} → {mo['warm'].get('median')} ms"
            if mo.get("ok")
            else f"ERROR ({mo['cold'].get('median')} ms)"
        )
        L.append(
            f"| `{r['repo_id']}` | {r['source_files']:,} | {r['source_bytes'] / 1024:,.1f} KB | {exts} | "
            f"{map_lat_cell} | {map_cell} | "
            f"{oo['o200k_ratio']}× ({oo['ms'].get('median')} ms) | {so['o200k_ratio']}× ({so['ms'].get('median')} ms) | "
            f"{qo['ms'].get('median')} ms ({qo['memir_bytes']:,} B) | {'YES' if r['zero_repo_writes_verified'] else 'NO'} |"
        )
    map_summary = (
        f"`map` OK on `{agg['map_ok_repos']}/{payload['repo_count']}` repos "
        + (f"(median cold `{agg['map_cold_median_ms']} ms` → warm `{agg['map_warm_median_ms']} ms`)" if agg['map_ok_repos'] else "(0 ok)")
    )
    L.append(
        f"\n**Aggregate totals ({payload['repo_count']} repos, {agg['total_source_files']:,} source files, "
        f"{agg['total_source_bytes'] / (1024 * 1024):.2f} MB):** "
        f"{map_summary}; "
        f"`outline` `{agg['outline_o200k_ratio']}×` fewer o200k tokens than full-file reads "
        f"(`{agg['outline_memir_o200k']:,}` vs `{agg['outline_raw_o200k']:,}`); "
        f"`slices` `{agg['slices_o200k_ratio']}×` (`{agg['slices_memir_o200k']:,}` vs `{agg['slices_raw_o200k']:,}`)."
    )
    return "\n".join(L) + "\n"
