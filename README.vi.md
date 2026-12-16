<div align="center">

# ⚡ CodeModeAgy

**Giảm 68% số lượt gọi tool và tới 42% token quota cho AI coding agent — hoàn toàn 0 dependency.**

[![CI](https://github.com/memir-dev/CodeModeAgy/actions/workflows/ci.yml/badge.svg)](https://github.com/memir-dev/CodeModeAgy/actions/workflows/ci.yml)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)](#cài-đặt-nhanh)
[![Version 1.3.2](https://img.shields.io/badge/version-1.3.2-2ea44f)](#3-mcp-tool--27-helper-nạp-sẵn)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-38BDF8)](#bảo-mật--biên-thực-thi)
[![Privacy Policy](https://img.shields.io/badge/privacy-100%25%20local%20%C2%B7%200%20telemetry-2ea44f)](PRIVACY.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[English](README.md) · Tiếng Việt · [Cài đặt nhanh](#cài-đặt-nhanh) · [Bên trong có gì](#bên-trong-có-gì-lõi-tùy-chọn-và-thử-nghiệm) · [Benchmark](BENCHMARKS.md) · [Tool & MemIR](#3-mcp-tool--27-helper-nạp-sẵn) · [Swarm & CLI](#hỗ-trợ-swarm--terminal-sandbox-cli) · [Quyền riêng tư](PRIVACY.md) · [Bảo mật](SECURITY.md) · [FAQ](#câu-hỏi-thường-gặp-faq)

</div>

<p align="center">
  <img src="docs/demo.svg" width="960" alt="Cách CodeModeAgy & MemIR tỉa repo 306 file thành call-tree 1-hop và vá + test trong 1 lượt gọi" />
</p>

Một [MCP](https://modelcontextprotocol.io/) server cục bộ kết hợp **bản đồ RepoMap thuần ASCII chỉ đọc (`cm_read`)** với **phiên Python REPL sống (`py_exec`)** chỉ trong **3 tool schema phẳng (`2.8 KB` tổng)**. Thiết kế tối ưu cho **Google Antigravity**, và chạy mượt ngay lập tức với **Claude Code, Cursor, Codex cùng mọi MCP stdio host chuẩn**.

- **Chấm dứt đốt lượt gọi tuần tự:** Gom tìm kiếm lô, sửa nhiều file atomic và chạy bộ test `.venv` song song vào **1 lượt gọi duy nhất** (`-68%` work calls, `-31%` lượt LLM trong benchmark dựng dự án thực tế).
- **Nắm trọn monorepo 300+ file không tràn context:** Lõi **MemIR** tích hợp sẵn nén monorepo `10.77 MB` xuống `8.6 KB` call-graph thuần ASCII (`141 ms` warm, giảm `-42.1%` token quota).
- **Tách quyền an toàn mặc định:** `cm_read` chỉ đọc tĩnh và không `exec()` (`readOnlyHint: true`, an toàn cho Plan Mode & auto-allow). Cần khóa chỉ đọc tuyệt đối? Truyền `--readonly` để gỡ hẳn `py_exec`.
- **Không cần `pip install`, 0 telemetry:** 100% thư viện chuẩn Python `>= 3.8`.

---

## Bên trong có gì: Lõi, Tùy chọn và Thử nghiệm

**CodeModeAgy chỉ làm một việc:** một MCP server cục bộ giúp AI agent *đọc repo rẻ* (`cm_read` + bản đồ MemIR) và *sửa/kiểm chứng theo lô* (`py_exec`). Mọi thứ khác đều phải tự bật.

| Tầng | Thành phần | Bật mặc định? | Độ ổn định |
|---|---|---|---|
| **Lõi** | `cm_read` (dedup theo phiên + 2nd-hit auto-heal cho search / outline / slices tới `24 KB` opt-in / diff / MemIR v2 `map`, `callers:`, `impact:`, `handoff:`) · `py_exec` + `py_reset` với 27 helper nạp sẵn (`apply_edits` tự gộp trùng path, `.memir/checkpoint.ir`, `drop_vars`, ...) · chặn file bí mật · `--readonly` · `--workspace-root` | Có (stdio) | Ổn định — CI chạy trên Windows, Ubuntu, macOS |
| **Tùy chọn** | `--sandbox` / `--guard` (**hàng rào** CPython trong tiến trình cho `py_exec`, không phải sandbox cấp OS) · `--http` (kết nối từ xa Streamable HTTP) · MemIR server/CLI độc lập (`memir/server.py`, `python -m memir`) · bộ cài plugin Antigravity, hook `SessionStart` & Context/Cache Guard (`context_guard.py`) | Không — phải truyền cờ hoặc chạy riêng | Ổn định, nhưng hãy đọc đánh đổi trong [SECURITY.md](SECURITY.md) |
| **Thử nghiệm** | Bộ dịch chọn lọc của MemIR (`ir_write(op="compile")`, `python -m memir compile`; adapter `data_api`, `scene_ci`) | Không — chỉ được nạp khi bạn gọi `compile` | Có thể thay đổi hoặc bị gỡ; không nằm trong luật điều hướng agent |

> Chỉ cần phần lõi? Chạy `server.py` (hoặc `server.py --readonly`) và bỏ qua phần còn lại.

---

## Tóm tắt Benchmark

Toàn bộ số liệu bên dưới được bóc trực tiếp từ log `transcript_full.jsonl` của agent thật (độ chính xác 100% ở cả 2 nhánh). Xem đầy đủ cả 5 bảng chi tiết, tách từng giai đoạn và kết quả đo tokenizer Gemini thật tại **[BENCHMARKS.md](BENCHMARKS.md)**.

| Kịch bản Benchmark | Baseline (Tool gốc) | **CodeModeAgy** | Chênh lệch |
|---|---:|---:|---:|
| **Dựng trọn 2 dự án thật** *(~3.6k LOC, Python + Node.js, 26/26 tests)* | `50` work calls · `29` lượt · `1.87M` tok | **`16` work calls · `20` lượt · `1.26M` tok** | **`-68.0%` calls · `-31.0%` lượt · `-37.1%` cache · `-15.8%` time** |
| **Kiểm toán lạnh Monorepo 306 file (`10.77 MB`)** *(100% chính xác)* | `9` calls · `7` lượt · `74.2k` billable eq | **`2` calls · `4` lượt · `42.9k` billable eq** | **`-77.8%` calls · `-42.1%` quota · nén `1,283.7×`** |
| **Tìm kiếm & Mega-diff 147 file trên Monorepo thật** | `5.52 s` tìm kiếm · diff bị cắt cụt | **`117.4 ms` tìm kiếm · `144/144` (100%) diff** | **nhanh gấp `47×` · `0` spill ra đĩa (trần `<= 8.8 KB`)** |

> **Giới hạn trung thực (chỗ nó KHÔNG tốt hơn):**
> - **Repo siêu nhỏ (`<= 8` file):** Đọc thẳng bằng `read_file` song song nhanh hơn dựng RepoMap (`AGENTS.md` chỉ ưu tiên `cm_read(op="map")` từ `>= 15` file trở lên).
> - **Model nhỏ (`flash-lite`):** Dễ đi tắt trên `py_exec` (`77%` vs `100%` độ chính xác); nên chạy chế độ `--readonly` (chỉ mở `cm_read`).
> - **`callers:` tĩnh là công cụ điều hướng, không phải type-checker:** Không thể chứng minh dynamic dispatch (`getattr`, bảng dispatch), callback truyền tham chiếu hay import đổi tên — luôn kiểm chứng refactor quan trọng bằng type-checker và bộ test.
> - **Benchmark do tác giả đo:** Bạn có thể tự kiểm chứng độc lập trên OS, model và repo công khai bất kỳ bằng bộ harness 0 dependency đi kèm:
>   ```bash
>   python -u benchmarks/repro_agent_bench.py generate-fixture ./repro_fixture --modules 48
>   python -u benchmarks/repro_agent_bench.py run-local ./repro_fixture --target compute_invoice_total
>   python -u benchmarks/repro_agent_bench.py score-transcripts baseline.jsonl candidate.jsonl
>   ```

---

## Cài đặt nhanh

**Yêu cầu:** Python `>= 3.8` (không cần `pip install`). Tùy chọn: [ripgrep (`rg`)](https://github.com/BurntSushi/ripgrep) để tìm nhanh hơn nữa (tự fallback Python thuần tôn trọng `.gitignore`).

### Claude Code, Cursor, Codex & Mọi MCP Stdio Host

Clone repo và gắn `server.py` (đầy đủ 3 tool tách quyền) hoặc `memir/server.py` (chỉ MemIR độc lập 2 tool `ir_read` + `ir_write`, `1,951 B`) vào cấu hình MCP:

```bash
git clone https://github.com/memir-dev/CodeModeAgy.git
```

```json
{
  "mcpServers": {
    "code-mode": {
      "command": "python",
      "args": ["-u", "/path/to/CodeModeAgy/server.py", "--workspace-root", "/path/to/your/project"]
    }
  }
}
```

*(Thêm `"--readonly"` để gỡ hẳn `py_exec`, hoặc `"--sandbox"` để khóa `py_exec` bằng `sys.addaudithook` bất khả đảo ngược chặn mạng, subprocess, `.git`, `.env`/file bí mật và đường dẫn ngoài `--workspace-root`. Xem [PRIVACY.md](PRIVACY.md) và [SECURITY.md](SECURITY.md) cho cấu hình siết chặt với Claude Desktop / Claude Code.)*

<details>
<summary><b>Tùy chọn — Chế độ Remote MCP (Streamable HTTP + Bearer Auth — cho Claude Web / Host từ xa)</b></summary>

CodeModeAgy tích hợp sẵn server **MCP Streamable HTTP (`2025-06-18`)** 0 dependency (`http_server.py` / `server.py --http`) viết bằng `ThreadingHTTPServer` chuẩn Python:

```bash
# Chạy cục bộ loopback (mặc định --readonly; tự sinh Bearer token 32-byte nếu bỏ trống)
python -u server.py --http --workspace-root /path/to/your/project

# Chạy từ xa sau reverse proxy HTTPS (bind ngoài loopback BẮT BUỘC có --auth-token VÀ --workspace-root)
python -u server.py --http --sandbox \
  --host 0.0.0.0 --port 8765 \
  --workspace-root /path/to/your/project \
  --auth-token "$CODEMODE_HTTP_TOKEN" \
  --allowed-hosts mcp.example.com \
  --allowed-origins https://claude.ai
```

- **An toàn mặc định:** `--http` mặc định bật `--readonly` (chỉ mở `cm_read`), bắt buộc `Authorization: Bearer <token>` so khớp hằng thời gian, chặn DNS rebinding/CSRF qua kiểm tra `Host` & `Origin`, giới hạn body `512 KB` và rate-limit theo IP (`120 req/phút`).
- **Cần HTTPS khi mở ra ngoài:** `http_server.py` lắng nghe HTTP thuần; hãy đặt sau reverse proxy HTTPS (Caddy, nginx, Cloudflare Tunnel, Tailscale Serve) trước khi nối từ Claude Web hoặc máy từ xa.

</details>

### Google Antigravity (Đầy đủ Plugin + Hook `SessionStart` + Sandbox CLI)

**Clone & cài thủ công (khuyên dùng nếu muốn đọc code trước khi chạy):**
```bash
git clone https://github.com/memir-dev/CodeModeAgy.git
cd CodeModeAgy
python install_antigravity.py --write --auto
python install_antigravity.py --doctor
```

<details>
<summary><b>Lệnh cài nhanh 1 dòng (PowerShell / Bash) & Khóa chế độ Eager/Lazy</b></summary>

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/memir-dev/CodeModeAgy/main/install.ps1 | iex
```

**macOS / Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/memir-dev/CodeModeAgy/main/install.sh | sh
```

**Các cờ cấu hình (tự lưu qua các lần cập nhật):**
```bash
python install_antigravity.py --write --readonly  # Khóa chỉ đọc cứng: chỉ mở cm_read tĩnh
python install_antigravity.py --write --lazy      # Khóa Lazy (0 B ngân sách Eager; miễn nhiễm eviction)
python install_antigravity.py --write --eager     # Khóa Eager (gọi thẳng mcp_code-mode_py_exec)
python install_antigravity.py --uninstall         # Gỡ sạch (tự sao lưu config & plugin)
```

> **Chế độ `--auto` an toàn:** Tự chọn `eager` trên máy gọn (`< 8` MCP server) và `lazy` (`call_mcp_tool`) trên máy nhiều MCP (`>= 8` server) để không bao giờ bị evict khi chạm trần `customization_budget`. Khởi động lại Antigravity hoặc mở **New Chat** sau khi cài.

</details>

---

## Cơ chế hoạt động

```text
  1–2 file nhỏ đã biết đường dẫn (<= 800 dòng) ──► Built-in read_file (song song, 0 ms local allowlist)
  Repo vừa/lớn (>= 15 file) / callers / handoff──► cm_read(op="map") (chỉ đọc tĩnh, MemIR ASCII call-tree)
  >= 2 tìm kiếm / outline / cắt lát / diff     ──► cm_read(op="search"|"outline"|"slices"|"diff") (0 exec)
  >= 2 sửa + verify / check .venv / xử lý RAM  ──► py_exec (27 helper, RAM sống, auto .venv)
  Swarm worker song song (share / branch)      ──► py_exec(session="<worker>", cwd="<worktree>") hoặc tự wt_*
  Subagent / Terminal Sandbox (không có MCP)   ──► python ~/.gemini/config/plugins/code-mode/cm_helpers.py <cmd>
```

| Thành phần | Đường dẫn | Vai trò |
|---|---|---|
| **MCP Stdio Server** | [server.py](server.py) | JSON-RPC 2.0 đa luồng (`cm_read` có dedup theo phiên + 2nd-hit auto-heal & `py_exec`/`py_reset`; `--split` / `--readonly` / `--minimal`), pool 16 phiên LRU |
| **Lõi MemIR v2.0** | [memir/](memir/) · [memir/server.py](memir/server.py) | RepoMap thuần ASCII (Luau/Go/Rust/TS/Python sâu), call-graph hiểu alias & `impact:` 2-hop, bản đồ section file lớn 3k–5k dòng, `.memir/index.json` tăng tốc cold-start, `.memir/checkpoint.ir`, `pack_handoff` v2 (`@dirty` + `@ckpt`), MCP & CLI độc lập *(bộ dịch thử nghiệm nằm ở [memir/translators/](memir/translators/) và chỉ nạp khi cần)* |
| **Worker REPL Sống** | [worker.py](worker.py) | Python REPL riêng từng phiên, ngân sách chung `8,800 B` (`_last_out`/`_last_err`), tự hot-reload `.py` cục bộ + `cm_helpers.py`, bắt stack khi timeout |
| **27 Helper + CLI** | [cm_helpers.py](cm_helpers.py) | Toàn bộ 27 helper nạp sẵn (gồm `drop_vars`, `find_symbol_impact`, `apply_edits` tự gộp trùng path, tự dò `rg` & single-walk batch search, tự ghi `.memir/checkpoint.ir`) + CLI khép kín (`map`, `outline`, `search`, `slices`, `edits`, `checks`, `diff`) |
| **Hook & Luật định tuyến** | [session_start.py](session_start.py) · [context_guard.py](context_guard.py) · [plugin/rules/AGENTS.md](plugin/rules/AGENTS.md) | Snapshot `SessionStart` `<= 1.5 KB` + Context/Cache Guard 0-token (`PreInvocation`/`PreToolUse`, khôi phục 1-shot hậu-`/compact`, cổng `swarm` chống spam) + bộ luật điều hướng gọn (`~5.8 KB`) |

---

## 3 MCP Tool & 27 Helper nạp sẵn

| Tác vụ | Tool nên dùng | Điểm nổi bật |
|---|---|---|
| **Bản đồ call-tree, `callers:<sym>`, `impact:<sym>`, `handoff:<task>`, `stale`/`lint`/`memory`** | **`cm_read(op="map")`** (`1,236 B`, chỉ đọc) | Bản đồ MemIR v2 thuần ASCII (`<= 8.8 KB`), truy vết tác động 2-hop (`impact:`), mục lục section file lớn (`>= 800L`), dedup theo phiên + 2nd-hit auto-heal, `0` ghi đĩa, `0` exec |
| **`>= 2` tìm kiếm, outline, cắt lát `file:fn`/dòng, hoặc `git diff` chia quota** | **`cm_read`** (`readOnlyHint: true`) | Phân bổ ngân sách water-filling + mở trần `max_chars=24000` cho file 3k–5k dòng, hỗ trợ cả `ranges`/`slices`, cắt nhanh `file.ext:fn`, hiện đủ 100% file trên mega-diff |
| **`>= 2` hunk/file trong 1 lượt, hoặc sửa + `verify`** | **`py_exec`**: `apply_edits`, `undo_edits` (`1,140 B`) | Tự gộp nhiều entry trùng `path`, cú pháp `old`/`new` linh hoạt, atomic trên RAM hoặc `best_effort=True`, giữ CRLF/BOM, tự căn indent |
| **`>= 2` lệnh build/lint/test hoặc chạy gói trong `.venv`** | **`py_exec`**: `run_checks`, `use_venv`, `venv_exec` | Chạy song song, tự kích hoạt `.venv` gần nhất, diệt sạch cây tiến trình khi timeout |
| **Dọn RAM chọn lọc hoặc reset sạch trong 1 lượt** | **`drop_vars(...)`** / **`py_exec(..., reset=True)`** / `py_reset` (`490 B`) | Dọn biến nặng (`ndarray`/`PIL`) bằng `drop_vars('img')` hoặc `drop_vars(keep=['edits'])` không mất biến đang dùng |

### Lõi MemIR v2.0 tích hợp sẵn (Chuẩn IR Dự Án thân thiện tokenizer)

```text
@proj myapp | stack:py,sqlite | profile:web
F src/auth.py (4 sym, 118L) | token verify & session guard
  fn auth:verify_token(tok, secret) L14-48 < api:handle_login > crypto:hmac_check | verify signed jwt
  route POST /v1/login L52-84 > auth:verify_token, db:load_user | issue session token
T users(id int pk, email text unique, role text)
!RULE never log raw bearer tokens
!NEXT add rate limit to POST /v1/login
```

- **Nén động 3 mức Zero-Spill (`<= 8,800 B`):** LOD 0 (toàn cảnh + nút nóng `in_degree*2 + out_degree`), LOD 1 (lân cận 1-hop theo truy vấn), LOD 2 (delta `~ / + / -` so với `.memir/snapshot.json`).
- **Hash Cache & Bộ nhớ phiên `.memir/`:** `.memir/cache.json` gắn mô tả theo `body_sha1` (tự báo `[stale]` khi code đổi); `.memir/memory.ir` lưu `!RULE`/`!DECISION`/`!DONE`/`!BUG`/`!NEXT`; `pack_handoff(task)` đóng gói ngữ cảnh + thân hàm ngắn cho subagent hoặc khôi phục sau `/compact`.

<details>
<summary><b>Thử nghiệm — Bộ dịch chọn lọc của MemIR (<code>compile</code>)</b></summary>

`TranslatorAdapter` dịch `T` / `route` thành khung code (`data_api`: SQL, Python dataclass, TypeScript interface, router & test khung; `scene_ci`: mẫu CI workflow / 3D manifest). Mặc định `dry_run=True` và chỉ ghi bên trong khối `@memir:begin .. @memir:end`, nên không bao giờ ghi đè code viết tay.

Đây là tính năng **thử nghiệm**: không nạp sẵn vào `py_exec`, không có trong luật điều hướng agent, và chỉ được import khi bạn gọi `compile`. API có thể thay đổi hoặc bị gỡ.

```bash
python -m memir --cwd /repo compile --adapter data_api --target gen --dry-run
```

</details>

<details>
<summary><b>Ví dụ gọi <code>cm_read</code>, <code>py_exec</code> & <code>memir</code> độc lập</b></summary>

```python
# MemIR chỉ đọc tĩnh qua cm_read
cm_read(op="map", cwd="/repo")                                 # Bản đồ LOD 0 toàn dự án
cm_read(op="map", cwd="/repo", pattern="callers:verify_token") # Truy vết điểm gọi tĩnh
cm_read(op="map", cwd="/repo", pattern="handoff:fix jwt bug")  # Gói bàn giao subagent
cm_read(op="slices", cwd="/repo", ranges=["src/auth.py:verify_token", "api:handle_login"])

# Sửa nhiều file atomic + verify .venv trong 1 lượt py_exec
print(apply_edits([
    {"path": "src/a.py", "old": "TIMEOUT = 30", "new": "TIMEOUT = 60"},
    {"path": "src/b.py", "hunks": [("old_fn()", "new_fn()")], "start_line": 10, "end_line": 35},
], verify="pytest -q"))
```

```bash
# CLI hoặc MCP server MemIR độc lập (ir_read 1,010B + ir_write 949B)
python -m memir --cwd /repo map
python -u /path/to/CodeModeAgy/memir/server.py --workspace-root /repo
```

</details>

---

## Hỗ trợ `/swarm` & Terminal Sandbox CLI

1. **Pool 16 phiên song song + tự cô lập (`server.py`):** Tối đa 16 worker `/swarm` chạy trên tiến trình Python độc lập có LRU tự dọn; các lượt đụng độ trên `default` từ 2 git worktree khác nhau tự tách sang `wt_<tên>`.
2. **CLI khép kín trong thư mục Plugin (`~/.gemini/config/plugins/code-mode/cm_helpers.py`):** `--write` đóng gói sẵn `cm_helpers.py`, `session_start.py` và `memir/` để subagent và Terminal Sandbox dùng trọn bộ công cụ ngay cả khi MCP tắt:

```bash
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo map --callers verify_token
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo search "files:TODO" "glob:*.py"
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo slices src/app.py:1-40,120-150
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo checks "pytest -q" "ruff check ."
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo diff HEAD --stat-only
```

---

## Bảo mật & Biên thực thi

> **Tài liệu Quyền riêng tư & Bảo mật:** Xem đầy đủ **[Chính sách Quyền riêng tư (PRIVACY.md)](PRIVACY.md)** (0 thu thập dữ liệu, 0 telemetry, đối chiếu chính xác MCP tool annotations, lưu trữ/xóa cục bộ) và **[Chính sách Bảo mật (SECURITY.md)](SECURITY.md)** (cấu hình `--sandbox`, Claude Desktop/Claude Code, báo cáo lỗ hổng).

- **3 tầng thực thi rõ ràng (`--readonly` / `--sandbox` / `--split`):**
  - **`--readonly`:** Gỡ hẳn `py_exec`, `py_reset` và `ir_write` khỏi `tools/list` và từ chối mọi lời gọi (0 `exec()`, 0 ghi đĩa).
  - **`--sandbox` / `--guard` (`CODEMODE_SANDBOX=1`, `CODEMODE_MODE=guard`), là hàng rào chứ không phải sandbox:** Cài `sys.addaudithook` đóng gói dạng closure bất khả đảo ngược trong `worker.py` trước khi chạy code người dùng — chặn toàn bộ socket/DNS, `subprocess`/`os.system`, native FFI (`ctypes`/`cffi`), Windows Registry, sửa biến môi trường bảo vệ (`CODEMODE_*`/`PATH`), và đọc/ghi/`chdir` ngoài `--workspace-root` hoặc đụng `.git`/file bí mật (`openWorldHint: false`). *Lưu ý minh bạch:* đây là lớp phòng thủ chiều sâu trong tiến trình CPython, **không phải sandbox cấp nhân OS**; với code thù địch không tin cậy, hãy dùng `--readonly` hoặc chạy trong Docker/VM.
  - **`--split` (mặc định trên stdio):** Kết hợp `cm_read` chỉ đọc tĩnh và `py_exec` ngang quyền user hệ điều hành.
- **Chặn mặc định file bí mật & credential:** `cm_read`, `ir_read`, `ir_write`, `apply_edits`, `find_files`, `fuzzy_files`, `grep`, `outline`, `read_slices`, `read_json`, `tree`, `git_diff_summary` và `git()` tự động chặn/che các file nhạy cảm theo mặc định — `.env` / `.env.*` *(vẫn giữ file mẫu như `.env.example`, `.env.sample`, `.env.template`)*, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.kdbx`, `id_rsa`, `id_ed25519`, `.npmrc`, `.pypirc`, `.netrc`, `.git-credentials`, `credentials.json`, `service-account*.json`, `client_secret*.json`, `secrets.{json,yaml,yml,toml,ini}`, và thư mục `.ssh`/`.aws`/`.gnupg`/`.kube` (giải quyết xuyên symlink & Windows junction, kể cả junction thư mục cha). Chỉ bật `CODEMODE_ALLOW_SECRETS=1` nếu chủ động muốn đọc cục bộ (bị khóa cứng trong `--sandbox`).
- **Khóa phạm vi workspace, tự cô lập RAM theo repo & chặn `.git`:** Cả `server.py` và `memir/server.py` đều hỗ trợ `--workspace-root <dir>` (`CODEMODE_WORKSPACE_ROOT` / `MEMIR_WORKSPACE_ROOT`). Khi đổi giữa hai Git repo khác nhau trên phiên `default`, server tự tách sang session `repo_<name>_<hash>` để biến cũ không bao giờ lẫn sang repo mới (`CODEMODE_AUTO_REPO_ISOLATE=1` mặc định). Mọi kiểm tra đường dẫn đều xử lý symlink/dangling junction, `.git`/`.GIT`/`.git.`, byte NUL và Windows ADS.
- **Bộ dịch thử nghiệm chống injection, `git` cứng hóa & Remote HTTP an toàn:** Bộ dịch mặc định `dry_run=True`, chặn chèn marker `@memir:begin/end`. `git()` chỉ cho phép lệnh đọc, chặn `show <blob_sha>`, `cat-file -p`, `--ext-diff`/`--no-prefix`, và che diff bí mật. Chế độ `--http` mặc định `--readonly`, bắt buộc Bearer token + `--workspace-root` khi bind ngoài loopback, có bảo vệ `Host`/`Origin` và rate-limit theo IP.
- **100% cục bộ & 0 dependency:** Không cài gói `pip`, không telemetry, không cloud backend, không patch binary client.

### Hạn chế & Đánh đổi hiện tại (Minh bạch)

- **Chế độ `--split` mặc định không phải OS kernel sandbox:** Cờ `--sandbox` khóa mạng, subprocess và đọc/ghi file ngoài workspace/file bí mật ở tầng CPython `sys.addaudithook`, nhưng nếu cần cô lập tuyệt đối ở tầng hệ điều hành trước mã thù địch vẫn cần `--readonly` hoặc container/VM.
- **Không có thẻ duyệt từng đoạn code (per-hunk UI) cho `py_exec`:** `apply_edits()` gộp nhiều file vào 1 lượt gọi (kèm `undo_edits()` trong RAM) để giảm số turn, đánh đổi nút Accept/Reject từng hunk riêng của IDE; dùng `--readonly` nếu quy trình bắt buộc duyệt từng hunk trên `edit_file` gốc.
- **Repo tí hon (`<= 8` file) & model rất nhỏ (`flash-lite`):** Trên repo vài file nhỏ, gọi `read_file` song song gốc nhanh hơn; model quá nhẹ (`flash-lite`) dễ viết script ẩu trong `py_exec` (`77%` vs `100%`) nên chỉ nên chạy `--readonly`.
- **Call-graph tĩnh (`callers:`) chỉ là gợi ý (`[static heuristic]`):** Không thay thế được LSP/type-checker cho lời gọi động (`getattr`, callback, reflection); ngoài Python (`ast`), các ngôn ngữ khác dùng bộ quét lexical nhẹ.
- **Ràng buộc vận hành:** Cần Python `>= 3.8` (cài thêm `rg` để tìm tối ưu trên repo hàng nghìn file); tối đa `16` worker song song (đẩy session nhàn rỗi theo LRU); `--http` lắng nghe HTTP thuần nên cần reverse proxy HTTPS nếu mở ra ngoài `127.0.0.1`.

<details>
<summary><b>Biến môi trường hỗ trợ</b></summary>

| Biến môi trường | Giá trị / Mặc định | Công dụng |
|---|---|---|
| `CODEMODE_MODE` | `split` (stdio) \| `readonly` (mặc định http) \| `minimal` \| `sandbox` / `guard` | Chọn bộ tool: tách quyền 3 tool, chỉ đọc cứng (`cm_read`), tối giản 2 tool, hoặc tách quyền + hàng rào `--sandbox` |
| `CODEMODE_SANDBOX` | `0` (mặc định) \| `1` | Bật `--sandbox` khóa `py_exec` bằng `sys.addaudithook` bất khả đảo ngược |
| `CODEMODE_WORKSPACE_ROOT` | *(trống)* \| `<dir>` | Khóa cứng thư mục gốc cho `server.py` (`--workspace-root`); tắt suy đoán `cwd` toàn cục & chặn ghi ngoài gốc |
| `CODEMODE_AUTO_REPO_ISOLATE` | `1` (mặc định) \| `0` | Tự cô lập RAM sang session riêng khi đổi Git repo trên phiên `default` |
| `CODEMODE_ALLOW_SECRETS` | `0` (mặc định) \| `1` | Ghi đè cho phép đọc/tìm/sửa file `.env` & khóa bí mật (mặc định chặn; bị vô hiệu trong `--sandbox`) |
| `CODEMODE_HTTP_TOKEN` | *(tự sinh trên loopback)* \| `<secret>` | Bearer token cho `server.py --http` (`--auth-token`; bắt buộc khi bind ngoài loopback) |
| `CODEMODE_ALLOWED_HOSTS` / `_ORIGINS` | *(mặc định loopback)* \| CSV | Danh sách `Host` / `Origin` hợp lệ chống DNS rebinding & CORS trong `--http` |
| `CODEMODE_HTTP_RPM` | `120` (mặc định) | Giới hạn số request/phút theo IP trong chế độ `--http` |
| `CODEMODE_TOOL_LOADING` | `auto` (mặc định) \| `eager` \| `lazy` | Ghi đè chế độ nạp tool Antigravity khi chạy `install_antigravity.py --write` |
| `CODE_MODE_ALLOW_OUTSIDE_CWD` | `0` (mặc định) \| `1` | Cho phép `apply_edits` ngoài `cwd` (mặc định chặn; vô hiệu dưới `CODEMODE_WORKSPACE_ROOT` / `--sandbox`) |
| `MEMIR_WORKSPACE_ROOT` | *(trống)* \| `<dir>` | Khóa cứng thư mục gốc cho `memir/server.py` độc lập (`--workspace-root`) |
| `PYTHONUTF8` | `1` (tự bật trong worker) | Đảm bảo xuất nhập UTF-8 sạch trên console/pipe Windows |

</details>

---

## Câu hỏi thường gặp (FAQ)

<details>
<summary><b><code>cm_read + py_exec</code> khác gì so với MCP server thuần multi-tool tĩnh?</b></summary>

- **Chỉ đọc (`cm_read`)** dùng JSON Schema tĩnh phẳng không `exec()` (`readOnlyHint: true`) giúp host auto-allow khám phá code trong khi hỏi duyệt `py_exec`, còn `--readonly` gỡ hẳn thực thi Python ở tầng MCP.
- **Ghi & tính toán (`py_exec`)** gom 27 helper trong tổng `2,779 B` (~1.9× nhỏ hơn server 5 tool), tránh lỗi hỏng JSON lồng nhau ở chế độ Lazy và gộp tìm kiếm + sửa + verify `.venv` vào 1 lượt gọi. Nếu chính sách yêu cầu duyệt từng hunk trên `edit_file` gốc, hãy bật `--readonly`.

</details>

<details>
<summary><b><code>CodeModeAgy</code> có thay thế <code>read_file</code> hay <code>edit_file</code> gốc không?</b></summary>

Không — nó bổ trợ theo mô hình hybrid. `AGENTS.md` giữ nguyên đọc `1–2` file nhỏ (`<= 800` dòng) và xem ảnh trên `read_file` gốc (allowlist 0 ms), còn RepoMap (`>= 15` file), tìm kiếm lô, sửa nhiều file + `verify` và check `.venv` song song đi qua `cm_read` / `py_exec`.

</details>

<details>
<summary><b>Vì sao Antigravity báo <code>tool py_exec is not enabled for server code-mode</code>?</b></summary>

Khi tổng MCP/skills vượt `customization_budget`, Antigravity evict tool `eager` thay vì hạ xuống `lazy`. Chỉ cần chạy `python install_antigravity.py --write --auto` (hoặc `--lazy`) rồi mở **New Chat**.

</details>

---

## Phát triển & CI

```bash
python -u test_client.py            # 42 nhóm test MCP JSON-RPC, Swarm, --sandbox, tự cô lập repo, .venv & CLI
python -u tests/test_memir.py       # 11 nhóm test MemIR call-graph, cache, handoff, bộ dịch thử nghiệm & quyền riêng tư
python -u tests/test_memir_v2.py    # 9 nhóm test MemIR v2.0 (Luau/Go/Rust/TS, impact, bản đồ file 4kL, disk index) & ergonomics
python -u tests/test_http_mcp.py    # Bộ test Remote Streamable HTTP, Bearer auth, DNS-rebinding & HTTP sandbox
python -u tests/test_sandbox_posix.py  # Chỉ POSIX: test hồi quy symlink + '..' của --sandbox (bỏ qua trên Windows)
python -u tests/test_modes.py       # Test parse chế độ server / --sandbox / --guard
python -u install_antigravity.py --doctor
```

GitHub Actions CI kiểm thử mọi lần push trên **ma trận 5 môi trường** (`ubuntu-latest` & `windows-latest` × Python `3.10` & `3.12`, cùng `macos-latest` × Python `3.12`).

## Giấy phép

Giấy phép MIT — xem [LICENSE](LICENSE).
