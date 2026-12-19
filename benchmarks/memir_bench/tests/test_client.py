import json
import sys
from pathlib import Path

import pytest

from benchmarks.memir_bench import paths
from benchmarks.memir_bench.client import MemIRServer

FAKE = r'''
import json, sys, time
for raw in sys.stdin:
    m = json.loads(raw)
    if "id" not in m:
        continue
    if m["method"] == "tools/call" and m["params"]["arguments"].get("sleep"):
        time.sleep(m["params"]["arguments"]["sleep"])
    if m["method"] == "tools/call":
        res = {"content": [{"type": "text", "text": "echo:" + json.dumps(m["params"]["arguments"], sort_keys=True)}]}
    elif m["method"] == "tools/list":
        res = {"tools": [{"name": "t", "inputSchema": {"type": "object"}}]}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}) + "\n"); sys.stdout.flush()
'''


@pytest.fixture()
def fake_dir(tmp_path: Path) -> Path:
    (tmp_path / "server.py").write_text(FAKE, encoding="utf-8")
    return tmp_path


def test_client_roundtrip(fake_dir):
    with MemIRServer(fake_dir) as s:
        r = s.call("x", {"a": 1})
        assert r.text == 'echo:{"a": 1}' and not r.is_error and r.ms >= 0
        assert s.list_tools()[0]["name"] == "t"


def test_client_timeout_records_error(fake_dir):
    with MemIRServer(fake_dir, timeout=0.5) as s:
        r = s.call("x", {"sleep": 3})
        assert r.is_error and r.text.startswith("TIMEOUT")
        assert s.call("x", {"b": 2}).text == 'echo:{"b": 2}'  # restarted & usable


@pytest.mark.skipif(not (paths.MEMIR_DIR / "server.py").exists(), reason="run `fetch` first")
def test_tools_list_matches_official_mcp_sdk():
    mcp = pytest.importorskip("mcp")
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with MemIRServer(paths.MEMIR_DIR) as s:
        ours = sorted(t["name"] for t in s.list_tools())

    async def sdk():
        params = StdioServerParameters(command=sys.executable, args=["-u", str(paths.MEMIR_DIR / "server.py")])
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                return sorted(t.name for t in (await sess.list_tools()).tools)

    assert anyio.run(sdk) == ours == ["cm_read", "py_exec", "py_reset"]
