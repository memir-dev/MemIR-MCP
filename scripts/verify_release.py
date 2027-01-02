#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Unified <60s pre-release verification gate for MemIR-MCP.

Checks:
  1. Single-source VERSION sync across VERSION, Cargo.toml, mcp.rs, all plugin/marketplace manifests,
     server.py, and install_agents.py.
  2. Rust unit & seeded property tests (`cargo test`) + release build (`cargo build --release`).
  3. Complete Python test discovery (`MEMIR_REQUIRE_RUST=1 unittest discover -s tests`) + `test_client.py`.
  4. Isolated temp-HOME end-to-end `install_antigravity.py --write --auto` + read-only `--doctor` (`HEALTHY`),
     verifying zero mutation of `.last_workspace` during `--doctor`.

Usage:
  python scripts/verify_release.py
  python scripts/verify_release.py --skip-rust-build
  python scripts/verify_release.py --skip-rust-build --skip-tests
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from memir import host_policy  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _run(cmd, cwd=REPO_ROOT, env=None, label="", timeout=240):
    t0 = time.perf_counter()
    cp = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    dt = time.perf_counter() - t0
    if cp.returncode != 0:
        print("[FAIL] %s (%.1fs, exit=%d)" % (label or " ".join(cmd), dt, cp.returncode))
        out_tail = (cp.stdout or "")[-2000:]
        err_tail = (cp.stderr or "")[-2000:]
        if out_tail.strip():
            print("--- stdout ---\n%s" % out_tail)
        if err_tail.strip():
            print("--- stderr ---\n%s" % err_tail)
        return False
    print("[PASS] %s (%.1fs)" % (label or " ".join(cmd), dt))
    return True


def check_version_sync():
    ver = host_policy.get_version(REPO_ROOT)
    mismatches = []

    # 1. JSON manifests
    json_manifests = [
        "plugin.json",
        "plugin/plugin.json",
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        ".cursor-plugin/plugin.json",
        "memir/plugin/plugin.json",
    ]
    for rel in json_manifests:
        p = os.path.join(REPO_ROOT, rel)
        if not os.path.isfile(p):
            mismatches.append("%s: missing" % rel)
            continue
        try:
            with open(p, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            got = str(data.get("version") or "")
            if got != ver:
                mismatches.append("%s: got %r != %r" % (rel, got, ver))
        except Exception as exc:
            mismatches.append("%s: invalid JSON (%s)" % (rel, exc))

    for rel in (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json"):
        p = os.path.join(REPO_ROOT, rel)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            meta_v = (data.get("metadata") or {}).get("version")
            if meta_v and str(meta_v) != ver:
                mismatches.append("%s metadata.version: %r != %r" % (rel, meta_v, ver))
            for pl in data.get("plugins") or []:
                pv = pl.get("version")
                if pv and str(pv) != ver:
                    mismatches.append("%s plugin %s: %r != %r" % (rel, pl.get("name"), pv, ver))
        except Exception as exc:
            mismatches.append("%s: invalid JSON (%s)" % (rel, exc))

    # 2. rust_memir/Cargo.toml
    cargo_p = os.path.join(REPO_ROOT, "rust_memir", "Cargo.toml")
    with open(cargo_p, "r", encoding="utf-8") as fh:
        cargo_txt = fh.read()
    m_c = re.search(r'^version\s*=\s*"([^"]+)"', cargo_txt, re.M)
    if not m_c or m_c.group(1) != ver:
        mismatches.append("rust_memir/Cargo.toml: %r != %r" % (m_c.group(1) if m_c else None, ver))

    # 3. rust_memir/src/mcp.rs serverInfo version (`<ver>-rust`)
    mcp_p = os.path.join(REPO_ROOT, "rust_memir", "src", "mcp.rs")
    with open(mcp_p, "r", encoding="utf-8") as fh:
        mcp_txt = fh.read()
    expected_rust_ver = '"version": "%s-rust"' % ver
    if expected_rust_ver not in mcp_txt:
        mismatches.append("rust_memir/src/mcp.rs missing %s" % expected_rust_ver)

    # 4. Python runtime constants
    import install_agents
    import server

    if server.SERVER_VERSION != ver:
        mismatches.append("server.SERVER_VERSION=%r != %r" % (server.SERVER_VERSION, ver))
    if install_agents.VERSION != ver:
        mismatches.append("install_agents.VERSION=%r != %r" % (install_agents.VERSION, ver))

    if mismatches:
        print("[FAIL] VERSION sync check (canonical=%s):" % ver)
        for m in mismatches:
            print("  - %s" % m)
        return False
    print("[PASS] VERSION sync check (canonical=%s across manifests, Cargo.toml, mcp.rs, Python)" % ver)
    return True


def check_isolated_install_and_doctor():
    tmp_home = tempfile.mkdtemp(prefix="memir_release_home_")
    try:
        env = os.environ.copy()
        env["HOME"] = tmp_home
        env["USERPROFILE"] = tmp_home
        env["CODEMODE_SKIP_CARGO_BUILD"] = "1"
        if not _run(
            [sys.executable, "-u", os.path.join(REPO_ROOT, "install_antigravity.py"), "--write", "--auto"],
            env=env,
            label="Isolated temp-HOME install_antigravity.py --write --auto",
            timeout=30,
        ):
            return False

        # Plant sentinel .last_workspace to prove --doctor performs ZERO state mutation
        pdir = os.path.join(tmp_home, ".gemini", "config", "plugins", "code-mode")
        lw_path = os.path.join(pdir, ".last_workspace")
        with open(lw_path, "w", encoding="utf-8") as fh:
            fh.write("SENTINEL_ACTIVE_WORKSPACE\n")

        t0 = time.perf_counter()
        cp = subprocess.run(
            [sys.executable, "-u", os.path.join(REPO_ROOT, "install_antigravity.py"), "--doctor"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        dt = time.perf_counter() - t0
        with open(lw_path, "r", encoding="utf-8") as fh:
            after_lw = fh.read().strip()
        if cp.returncode != 0 or "Doctor result: HEALTHY" not in cp.stdout:
            print("[FAIL] Isolated --doctor (%.1fs, exit=%d)\n%s\n%s" % (dt, cp.returncode, cp.stdout[-2000:], cp.stderr[-1000:]))
            return False
        if after_lw != "SENTINEL_ACTIVE_WORKSPACE":
            print("[FAIL] Isolated --doctor mutated .last_workspace to %r!" % after_lw)
            return False
        print("[PASS] Isolated temp-HOME --doctor HEALTHY + zero-mutation verified (%.1fs)" % dt)
        return True
    finally:
        shutil.rmtree(tmp_home, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="MemIR-MCP unified pre-release verification gate")
    ap.add_argument("--skip-rust-build", action="store_true", help="Skip cargo test & cargo build --release")
    ap.add_argument("--skip-tests", action="store_true", help="Skip unittest discover & test_client.py")
    args = ap.parse_args()

    t_start = time.perf_counter()
    ok = True

    ok = check_version_sync() and ok

    if not args.skip_rust_build:
        manifest = os.path.join(REPO_ROOT, "rust_memir", "Cargo.toml")
        cargo_cmd = ["cargo"]
        if os.name == "nt":
            # Prefer explicit MSVC stable toolchain when rustup is installed on Windows
            try:
                chk = subprocess.run(
                    ["cargo", "+stable-x86_64-pc-windows-msvc", "--version"],
                    capture_output=True,
                    timeout=5,
                )
                if chk.returncode == 0:
                    cargo_cmd = ["cargo", "+stable-x86_64-pc-windows-msvc"]
            except Exception:
                pass
        ok = _run(cargo_cmd + ["test", "--manifest-path", manifest], label="Rust cargo test (unit + property)") and ok
        ok = _run(cargo_cmd + ["build", "--release", "--manifest-path", manifest], label="Rust cargo build --release") and ok

    if not args.skip_tests:
        test_env = os.environ.copy()
        test_env["MEMIR_REQUIRE_RUST"] = "1"
        ok = _run(
            [sys.executable, "-u", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py", "-q"],
            env=test_env,
            label="Python full unittest discover (MEMIR_REQUIRE_RUST=1)",
            timeout=180,
        ) and ok
        ok = _run(
            [sys.executable, "-u", os.path.join(REPO_ROOT, "test_client.py")],
            env=test_env,
            label="Python MCP stdio & helper suite (test_client.py)",
            timeout=120,
        ) and ok

    ok = check_isolated_install_and_doctor() and ok

    total = time.perf_counter() - t_start
    print("\n=== RELEASE GATE: %s (%.1fs) ===" % ("PASS" if ok else "FAIL", total))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
