<div align="center">

# MemIR-MCP

MCP server chạy cục bộ kết hợp **engine Rust gốc (`Tree-sitter`)** cho bản đồ mã nguồn thuần ASCII chỉ đọc (`cm_read`) với phiên Python REPL sống 0 dependency (`py_exec`).

[![CI](https://github.com/memir-dev/MemIR-MCP/actions/workflows/ci.yml/badge.svg)](https://github.com/memir-dev/MemIR-MCP/actions/workflows/ci.yml)
[![Rust Engine](https://img.shields.io/badge/engine-Rust%20%2B%20Tree--sitter-DEA584?logo=rust&logoColor=white)](#engine-rust-gốc-và-cổng-kiểm-chứng)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-3776AB?logo=python&logoColor=white)](#cài-đặt)
[![Version 1.5.1](https://img.shields.io/badge/version-1.5.1-2ea44f)](CHANGELOG.md)
[![Zero Python Deps](https://img.shields.io/badge/python%20deps-zero-38BDF8)](#bảo-mật-và-giới-hạn)
[![Privacy](https://img.shields.io/badge/privacy-100%25%20local%20%C2%B7%200%20telemetry-2ea44f)](PRIVACY.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[English](README.md) | Tiếng Việt | [Cài đặt](#cài-đặt) | [Benchmark](BENCHMARKS.md) | [Tool](#các-tool-và-helper) | [Quyền riêng tư](PRIVACY.md) | [Bảo mật](SECURITY.md) | [FAQ](#faq)

</div>

<p align="center">
  <img src="docs/demo.svg" width="960" alt="Cách MemIR-MCP nén repo 306 file xuống bản đồ ASCII 8.6 KB, truy vết caller và vá code kèm chạy pytest trong 2 lượt gọi" />
</p>

`MemIR-MCP` (tên cũ là `CodeModeAgy`) là một [MCP](https://modelcontextprotocol.io/) server cục bộ kết hợp **engine đọc thuần Rust (`memir-rust`)** (`rust_memir/`, Tree-sitter AST + tìm kiếm song song `rayon` + cache đĩa `bincode`, tự động fallback về `server.py` Python thư viện chuẩn `>= 3.8`, không cần `pip install`, không gửi telemetry). Toàn bộ bề mặt tool gồm đúng 3 schema phẳng (`2,866 B`, tương đương `749` token `o200k_base` thường trú trong ngữ cảnh):

1. `cm_read` (`readOnlyHint: true`, không `exec`, không ghi đĩa): nén toàn repo thành bản đồ call-graph thuần ASCII (MemIR v2), phân tích Tree-sitter AST (Python, JS/TS/TSX, Rust) cùng bộ quét token-stream toàn file cho Luau/Lua, truy vết caller 1-hop, bán kính ảnh hưởng 2-hop (`impact:`), luồng xuyên tầng (`trace:`), kiến trúc God Nodes/vòng lặp import (`arch`), `explain:`, `importers:`, `tests:`, gộp nhiều truy vấn tìm kiếm/cắt lát kèm **per-slice SHA-1 dedup ràng buộc kiểu (`IntactSliceReceipt`)**, và tóm tắt `git diff` lớn trong trần cứng `9,000 B` (`0` spill ra `output.txt`).
2. `py_exec` + `py_reset`: phiên Python REPL sống khởi chạy lười (`worker.py`) nạp sẵn 27 helper cho sửa nhiều file nguyên tử (`apply_edits`, `undo_edits`), chạy kiểm tra song song tự nhận `.venv` (`run_checks`), và giữ biến tạm trong RAM. Thêm cờ `--readonly` để gỡ hẳn `py_exec` và `py_reset` khỏi `tools/list` (chỉ còn `348` token thường trú).

Chạy qua stdio trên Claude Code, Cursor, Codex, Google Antigravity, Gemini CLI, Windsurf, OpenCode, VS Code, Claude Desktop và Roo Code, kèm chế độ Streamable HTTP tự host (`--http`) nếu cần nối từ xa.

---

## Engine Rust gốc và cổng kiểm chứng

Từ `v1.5.x`, `install_antigravity.py --write` và `install_agents.py --write` tự động biên dịch và cài đặt bản sao `memir-rust` chống khóa file (`PLUGIN_DIR/memir-rust` hoặc `~/.memir-mcp/bin/memir-rust`, hỗ trợ hot-swap rename-on-lock trên Windows), và tự động rơi về `server.py` Python nếu máy chưa cài `cargo`.

| Hạng mục | Python fallback (`server.py`) | **Rust gốc (`memir-rust` v1.5.1)** | Cải thiện |
|---|---|---|---|
| Bộ A/B 11 bước thực tế (tổng / phần engine ngoài git) | `7.86 s` / `1.42 s` | **`2.31 s` / `0.13 s`** | Nhanh gấp **`3.4×`** / **`10.8×`** |
| `op="map"` ấm / `impact:` / `slices` | `59.2 ms` / `14.3 ms` / `8.2 ms` | **`0.2 ms` / `1.1 ms` / `0.8 ms`** | Nhanh gấp **`296×` / `13×` / `10×`** |
| Đỉnh RAM (Peak RSS) trên monorepo bẩn đa ngôn ngữ | `480.3 MB` | **`35.7 MB`** | Giảm **`-92.6%` RAM** |
| Trích xuất ngôn ngữ | Python `ast` + scanner regex | **Tree-sitter AST (Py/JS/TS/TSX/Rust) + Luau token-stream** | Đủ control-flow, nested closures, Rust `use` cycles |
| Cổng phát hành (`python scripts/verify_release.py`) | — | **1 lệnh `<60s`** | Đồng bộ `VERSION` + 18 Rust unit/property tests + 109 test Python (`MEMIR_REQUIRE_RUST=1`) + Python `ast` oracle + `--doctor` chỉ đọc |

---

## Vì sao làm công cụ này

Các phiên code với AI thường chậm và tốn token ở ba chỗ: schema `tools/list` của nhiều MCP server ngốn hàng chục nghìn token ngay trước khi chat bắt đầu, agent chạy vòng lặp grep mù trên repo hàng trăm file, và các lệnh gọi lẻ xả log dài vào lịch sử hội thoại.

`MemIR-MCP` tách riêng đọc và ghi. Agent đọc cấu trúc repo rẻ qua `cm_read` (có cache dedup theo SHA-1 trong phiên để tránh in lại 6 KB khi gọi lặp, kèm engine Rust thuần tùy chọn `rust_memir` cho tốc độ map ấm dưới 1 ms và tìm đa mẫu 1 lượt), rồi gom sửa nhiều file và chạy test vào một lượt `py_exec`. Tầng hook tùy chọn (`v1.5.0+`) bảo vệ trực diện hóa đơn prompt-cache: **Cầu dao Cache Lạnh theo model** mặc định cảnh báo 0-token không chặn + tự lưu `session_handoff.ir` cho Gemini (bật chặn cứng bằng `--hard-cold-breaker`) và dừng cứng chuẩn `1h` cho Claude (vượt bằng `!` hoặc gửi lại trong `300s`; lệnh `/compact`, `/clear`, `/plan` không bao giờ bị chặn), **Cách ly Subagent 2 pha** giữ rác `SessionStart` trên subagent ở `0 B`, thông báo desktop ngầm nhắc trước TTL để kịp bấm Warm `/compact` (tự khôi phục `<= 5.5 KB` ngay tại chỗ), thẻ cảnh báo 0-token báo khi đổi model hoặc ghi config, **Cổng cách ly GUI/Browser (`>= 120K`)** cảnh báo trước khi chạy browser trên nền code nặng, và **`session_handoff.ir`** (`<= 4,200 B`, đã lọc secret, tốn `$0.00` token) giúp bạn mở **New Chat** rồi gõ `.` (`~$0.02`) thay vì tốn phí `/compact` lạnh.

---

## Số đo thực tế

### Chi phí token thường trú của `tools/list` (`mcp-token-benchmark`)

Đo trực tiếp qua JSON-RPC `2025-06-18` bằng [`q33123302/mcp-token-benchmark`](https://github.com/q33123302/mcp-token-benchmark) (`probe-standalone.mjs`) và đếm token chính xác bằng `o200k_base`, đối chiếu với các server công khai trong cùng bộ benchmark:

| Server / Chế độ | Số tool | `tools/list` bytes | Token thường trú (`o200k_base`) | % cửa sổ 200K |
|---|---:|---:|---:|---:|
| **`MemIR-MCP` (`--readonly`)** | `1` (`cm_read`) | `1,238 B` | **`348`** | `0.17%` |
| **`MemIR-MCP` (`--minimal`)** | `2` (`py_exec`, `py_reset`) | `1,629 B` | **`403`** | `0.20%` |
| **MemIR độc lập (`memir/server.py`)** | `2` (`ir_read`, `ir_write`) | `2,035 B` | **`514`** | `0.26%` |
| **`MemIR-MCP` (`--split`, mặc định)** | `3` (`cm_read`, `py_exec`, `py_reset`) | `2,866 B` | **`749`** | `0.37%` |
| `upstash/context7` *(đối chiếu)* | `2` | `5,599 B` | `1,227` | `0.61%` |
| `modelcontextprotocol/server-git` *(đối chiếu)* | `14` | `9,568 B` | `2,217` | `1.1%` |
| `modelcontextprotocol/server-memory` *(đối chiếu)* | `9` | `11,065 B` | `2,448` | `1.2%` |
| `DeusData/codebase-memory-mcp` *(đối chiếu)* | `17` | `21,684 B` | `5,031` | `2.5%` |
| `getsentry/sentry-mcp` *(đối chiếu)* | `79` | `288,628 B` | `70,251` | `35.1%` |

### Benchmark A/B agent và tốc độ nén repo

Bóc trực tiếp từ log `transcript_full.jsonl` của agent thật (cả hai nhánh đều pass 100% test) và `benchmarks/bench_memir.py`. Toàn bộ bảng chi tiết theo từng giai đoạn nằm ở [BENCHMARKS.md](BENCHMARKS.md).

| Kịch bản | Baseline (tool gốc) | **MemIR-MCP** | Chênh lệch |
|---|---:|---:|---:|
| Dựng 2 dự án hoàn chỉnh (~3.6k LOC, Python + Node.js, 26/26 test) | 50 work calls, 29 lượt, 1.87M tok | **16 calls, 20 lượt, 1.26M tok** | `-68.0%` calls, `-31.0%` lượt, `-37.1%` cache, `-15.8%` thời gian |
| Kiểm tra lạnh monorepo 306 file (`10.77 MB`, đúng 100%) | 9 calls, 7 lượt, 74.2k billable eq | **2 calls, 4 lượt, 42.9k billable eq** | `-77.8%` calls, `-42.1%` quota, nén `1,283.7×` |
| Repo Python nguồn mở (`nasde-toolkit`, 94 file, 1.000 symbol) | `660.9 KB` gốc | **`8,522 B` LOD 0 (`3.5 ms` ấm)** | nén `79.4×`, `0` spill |
| Tìm 4 mẫu + `git diff` 147 file trên monorepo 455 file | `5.52 s` tìm kiếm, diff bị cắt | **`117.4 ms` tìm kiếm, `144/144` diff** | tìm nhanh gấp `47×`, trần `<= 8.8 KB` |

### Chỗ không có lợi (cần biết trước khi cài)

- **Repo rất nhỏ (`<= 8` file):** đọc thẳng vài file nhỏ song song bằng tool `read_file` gốc nhanh hơn dựng RepoMap. Bộ luật đi kèm chỉ điều hướng `cm_read(op="map")` cho repo từ 15 file trở lên.
- **Model nhỏ (nhóm `flash-lite`):** model quá nhẹ hay viết script tắt khi dùng `py_exec` (`77%` so với `100%` độ chính xác trong bài test 12 lượt). Với model nhỏ nên chạy `--readonly`.
- **Lời gọi động (dynamic dispatch):** `callers:` và `impact:` là phân tích tĩnh để điều hướng, không chứng minh được `getattr`, reflection, callback truyền qua biến hay import đổi tên. Khi refactor phần lõi vẫn cần chạy type-checker và bộ test.
- **Số liệu A/B do tác giả tự đo:** các lượt chạy agent trên được đo trên Windows 11 với model Gemini. Bạn có thể tự đo lại trên máy, model và repo của mình bằng bộ kiểm chứng 0 dependency đi kèm (kèm hướng dẫn chạy `mcp-token-benchmark`, `nasde-toolkit` và `deep-swe` trong [BENCHMARKS.md](BENCHMARKS.md)):
  ```bash
  python -u benchmarks/repro_agent_bench.py generate-fixture ./repro_fixture --modules 48
  python -u benchmarks/repro_agent_bench.py run-local ./repro_fixture --target compute_invoice_total
  python -u benchmarks/repro_agent_bench.py score-transcripts baseline.jsonl candidate.jsonl
  ```

---

## Cài đặt

Cần Python `>= 3.8` (không cần cài gói ngoài). Có sẵn [ripgrep (`rg`)](https://github.com/BurntSushi/ripgrep) sẽ tìm nhanh hơn trên repo lớn, còn nếu không có thì tự chạy bằng Python thuần có lọc `.gitignore`.

### Bộ cài chung cho 10 agent

Mặc định `install_agents.py` chỉ chạy thử (`--dry-run`). Thêm `--write` để ghi thật. Tool tự sao lưu file cũ vào `~/.memir-mcp/backups/`, chèn quy tắc ngắn gọn theo đúng tên tool của từng host, gắn bộ 3 hook `SessionStart` + `UserPromptSubmit` + `Stop` cho Claude Code (tự nối mạch `session_handoff.ir`, khôi phục sau `/compact`, và Cầu dao Cache Lạnh `$0.00`), đồng thời tự dọn marker cũ `CODEMODEAGY` khi nâng cấp.

```bash
git clone https://github.com/memir-dev/MemIR-MCP.git
cd MemIR-MCP

python install_agents.py --detect                                                # Quét xem máy đang có agent nào
python install_agents.py --agent claude-code --write                             # MCP + CLAUDE.md + hook SessionStart
python install_agents.py --agent cursor --scope project --write --workspace-root .
python install_agents.py --agent codex --write --readonly                        # TOML chuẩn Windows + luật chỉ đọc
python install_agents.py --agent claude-desktop --write --sandbox --workspace-root /path/to/repo
python install_agents.py --agent claude-code,cursor --doctor                     # Kiểm tra cấu hình
python install_agents.py --agent claude-code --uninstall                         # Gỡ sạch (giữ nguyên luật của bạn)
```

Danh sách `--agent` hỗ trợ: `antigravity`, `claude-code`, `cursor`, `codex`, `gemini-cli`, `windsurf`, `opencode`, `vscode`, `claude-desktop`, `roo-code`. Hỗ trợ thêm `--no-hooks`, `--cache-ttl <sec>`, `--no-cold-breaker`, `--no-toast`, hoặc `--python python3` cho cấu hình dự án đa máy.

<details>
<summary>Cấu hình JSON thủ công (cho mọi MCP stdio host)</summary>

```json
{
  "mcpServers": {
    "code-mode": {
      "command": "python",
      "args": ["-u", "/path/to/MemIR-MCP/server.py", "--workspace-root", "/path/to/your/project"]
    }
  }
}
```

Thêm `"--readonly"` để tắt hẳn `py_exec`, hoặc `"--sandbox"` để bật lớp chắn `sys.addaudithook` trong CPython. Xem thêm cấu hình siết quyền tại [PRIVACY.md](PRIVACY.md) và [SECURITY.md](SECURITY.md).

</details>

<details>
<summary>Tùy chọn: Chế độ Remote Streamable HTTP (<code>--http</code>)</summary>

`http_server.py` (`server.py --http`) cài đặt chuẩn MCP Streamable HTTP (`2025-06-18`) bằng `ThreadingHTTPServer` có sẵn trong Python:

```bash
# Chạy cục bộ loopback (mặc định --readonly; tự sinh Bearer token 32-byte nếu bỏ trống)
python -u server.py --http --workspace-root /path/to/your/project

# Mở ra ngoài sau reverse proxy HTTPS (bắt buộc --auth-token VÀ --workspace-root)
python -u server.py --http --sandbox \
  --host 0.0.0.0 --port 8765 \
  --workspace-root /path/to/your/project \
  --auth-token "$CODEMODE_HTTP_TOKEN" \
  --allowed-hosts mcp.example.com \
  --allowed-origins https://claude.ai
```

`--http` mặc định bật `--readonly`, kiểm tra Bearer token, kiểm tra header `Host`/`Origin` chống DNS rebinding/CSRF, giới hạn body `512 KB` và rate-limit `120 req/phút` theo IP. Cần bọc HTTPS qua Caddy, nginx, Cloudflare Tunnel hoặc Tailscale Serve trước khi mở ra ngoài `127.0.0.1`.

</details>

### Google Antigravity

Clone và chạy cài đặt thủ công nếu muốn xem mã nguồn trước:

```bash
git clone https://github.com/memir-dev/MemIR-MCP.git
cd MemIR-MCP
python install_antigravity.py --write --auto
python install_antigravity.py --doctor
```

<details>
<summary>Lệnh cài 1 dòng và các cờ Eager/Lazy</summary>

Windows (PowerShell):
```powershell
irm https://raw.githubusercontent.com/memir-dev/MemIR-MCP/main/install.ps1 | iex
```

macOS / Linux:
```bash
curl -fsSL https://raw.githubusercontent.com/memir-dev/MemIR-MCP/main/install.sh | sh
```

Các cờ được lưu lại qua các lần cập nhật:
```bash
python install_antigravity.py --write --readonly               # Chỉ mở cm_read (0 ghi đĩa vào repo)
python install_antigravity.py --write --lazy                   # 0 B ngân sách eager; tránh bị evict
python install_antigravity.py --write --eager                  # Gọi thẳng mcp_code-mode_py_exec
python install_antigravity.py --write --cache-ttl 3600         # Tuỳ chỉnh TTL (hoặc --no-cold-breaker / --no-toast)
python install_antigravity.py --uninstall                      # Sao lưu config & plugin rồi gỡ sạch
```

`--auto` tự chọn `eager` khi máy cài dưới 8 MCP server và `lazy` (`call_mcp_tool`) khi có từ 8 server trở lên để không vượt `customization_budget`. Mở chat mới hoặc khởi động lại Antigravity sau khi cài.

</details>

### Skills & Plugin Marketplace gốc theo từng công cụ

4 skill đi kèm (`codemode-audit`, `codemode-handoff`, `codemode-prompt`, `codemode-setup`) tuân chuẩn mở [`agentskills.io`](https://agentskills.io/) và có sẵn manifest plugin/marketplace cho Antigravity, Claude Code, Cursor, Codex, Vercel `skills` và Context7:

```bash
# Vercel skills CLI (xem danh sách hoặc cài lẻ từng skill)
npx skills add memir-dev/MemIR-MCP --list
npx skills add memir-dev/MemIR-MCP --skill codemode-audit

# Context7 skills CLI
npx ctx7 skills install /memir-dev/MemIR-MCP codemode-audit

# Antigravity CLI (cài 4 skill; chạy thêm install_antigravity.py --write --auto để nối MCP + hooks)
agy plugin install https://github.com/memir-dev/MemIR-MCP
```

<details>
<summary>Lệnh cài plugin gốc trên Claude Code, Cursor và Codex</summary>

- **Claude Code:** `/plugin marketplace add memir-dev/MemIR-MCP` sau đó `/plugin install memir-mcp@memir-mcp`
- **Cursor:** `/add-plugin memir-dev/MemIR-MCP`
- **OpenAI Codex:** `codex plugin marketplace add memir-dev/MemIR-MCP` sau đó `codex plugin add memir-mcp@memir-mcp`

Các lệnh plugin gốc này cài 4 skill trực tiếp từ nguồn duy nhất `plugin/skills/` (không nhân bản file). Chạy thêm `install_agents.py` (hoặc `install_antigravity.py`) ở trên khi cần nối cả MCP server Python (`server.py`) và lifecycle hooks.

</details>

---

## Phần lõi, phần tùy chọn và phần thử nghiệm

Nếu chỉ cần phần lõi, chạy thẳng `server.py` (hoặc `server.py --readonly`) và bỏ qua các hook tùy chọn cũng như adapter thử nghiệm.

| Nhóm | Thành phần | Mặc định | Trạng thái |
|---|---|---|---|
| Lõi | `memir-rust` gốc + fallback Python `cm_read` (`map`, `arch`, `callers:`, `impact:`, `explain:`, `trace:`, `importers:`, `tests:`, `handoff:`, section-map file lớn, search/outline/slices/diff theo lô, dedup từng slice `IntactSliceReceipt`), `py_exec` + `py_reset` cùng 27 helper, khóa `GitReadOnlyCmd` + `WorkspaceJail`, `--readonly`, `--workspace-root` | Bật (stdio) | Ổn định (CI Rust + Python trên Windows, Ubuntu, macOS) |
| Tùy chọn | `--sandbox` / `--guard` (hàng rào audit hook trong CPython), `--http` Streamable HTTP, `memir/server.py` và `python -m memir` độc lập, `install_agents.py`, `claude_code_hook.py`, hook Antigravity `session_start.py` & `context_guard.py` | Tắt | Ổn định; đọc đánh đổi trong [SECURITY.md](SECURITY.md) |
| Thử nghiệm | Bộ dịch khung code chọn lọc của MemIR (`ir_write(op="compile")`, `python -m memir compile`; adapter `data_api`, `scene_ci`) | Tắt | Có thể đổi API hoặc gỡ bỏ |

---

## Cơ chế điều hướng và cấu trúc repo

```text
  1–2 file nhỏ đã biết đường dẫn (<= 800 dòng) --> read_file gốc (song song, allowlist cục bộ)
  Repo vừa/lớn (>= 15 file) / handoff          --> cm_read(op="map") (bản đồ call-graph ASCII tĩnh)
  >= 2 tìm kiếm / outline / cắt lát / diff     --> cm_read(op="search"|"outline"|"slices"|"diff")
  >= 2 sửa + verify / check .venv / xử lý RAM  --> py_exec (27 helper, RAM sống, tự nhận .venv)
  Nhiều worker /swarm song song                --> py_exec(session="<worker>", cwd="<worktree>")
  Subagent / terminal không có MCP             --> python ~/.gemini/config/plugins/code-mode/cm_helpers.py <cmd>
```

| File / Thư mục | Vai trò |
|---|---|
| [server.py](server.py) | MCP JSON-RPC 2.0 server đa luồng (`cm_read` có dedup + auto-heal lượt gọi lại, `py_exec`, `py_reset`), `--split` / `--readonly` / `--minimal`, pool 16 phiên LRU |
| [memir/](memir/) | RepoMap thuần ASCII (Python AST + scanner nhiều dòng cho Luau/TS/Rust/Go/C#), call-graph hiểu alias, `impact:` 2-hop, mục lục section cho file lớn (`>= 800L`), RAM cache call-graph, `.memir/` cache/memory/checkpoint, server độc lập [memir/server.py](memir/server.py) |
| [worker.py](worker.py) | Phiên Python REPL riêng từng session, ngân sách inline `8,800 B` (`_last_out`/`_last_err`), tự reload module `.py` cục bộ, bắt stack khi timeout |
| [cm_helpers.py](cm_helpers.py) | 27 helper nạp sẵn (`apply_edits`, `undo_edits`, `run_checks`, `use_venv`, `venv_exec`, `drop_vars`, `find_symbol_impact`, tìm lô 1 lần duyệt cây, tự ghi `.memir/checkpoint.ir`) và CLI chạy độc lập |
| [install_agents.py](install_agents.py) & hook | Bộ cài 10 agent, [claude_code_hook.py](claude_code_hook.py) (`startup`/`resume`/`compact`), [session_start.py](session_start.py), [context_guard.py](context_guard.py), và [plugin/rules/AGENTS.md](plugin/rules/AGENTS.md) |

---

## Các tool và helper

| Việc cần làm | Tool | Điểm đáng chú ý |
|---|---|---|
| Bản đồ repo, `callers:<sym>`, `impact:<sym>`, `handoff:<task>`, `stale`/`lint`/`memory` | `cm_read(op="map")` (`1,236 B`) | MemIR v2 thuần ASCII (`<= 8.8 KB`), `impact:` 2-hop, mục lục file 3k–5k dòng, dedup trong phiên, 0 ghi đĩa, 0 exec |
| Tìm kiếm lô, outline, cắt lát `file:fn`, `git diff` chia quota | `cm_read` (`readOnlyHint: true`) | Phân bổ ngân sách water-filling (mở trần `max_chars=24000` khi cần), nhận cả `ranges`/`slices`, cắt trực tiếp `file.ext:fn`, hiện đủ 100% file trên diff > 140 file |
| Sửa nhiều file + chạy test trong 1 lượt | `py_exec`: `apply_edits`, `undo_edits` (`1,138 B`) | Tự gộp nhiều entry trùng path, cú pháp `old`/`new` linh hoạt, kiểm tra atomic trên RAM hoặc `best_effort=True`, giữ CRLF/BOM, tự căn indent |
| Chạy build/lint/test song song hoặc script trong `.venv` | `py_exec`: `run_checks`, `use_venv`, `venv_exec` | Chạy đồng thời, tự kích hoạt `.venv` gần nhất, diệt cả cây tiến trình khi timeout |
| Dọn RAM chọn lọc hoặc reset phiên | `drop_vars(...)`, `py_exec(..., reset=True)`, `py_reset` (`488 B`) | Xóa biến nặng (`drop_vars('img')` hoặc `drop_vars(keep=['edits'])`) mà không mất biến đang làm |

### Định dạng MemIR thuần ASCII

```text
@proj myapp | stack:py,sqlite | profile:web
F src/auth.py (4 sym, 118L) | token verify & session guard
  fn auth:verify_token(tok, secret) L14-48 < api:handle_login > crypto:hmac_check | verify signed jwt
  route POST /v1/login L52-84 > auth:verify_token, db:load_user | issue session token
T users(id int pk, email text unique, role text)
!RULE never log raw bearer tokens
!NEXT add rate limit to POST /v1/login
```

MemIR tự co giãn theo trần `8,800 B` qua 3 mức chi tiết: LOD 0 (toàn repo xếp hạng theo `in_degree*2 + out_degree`), LOD 1 (phạm vi module hoặc lân cận 1-hop/2-hop), và LOD 2 (delta `~ / + / -` so với `.memir/snapshot.json`). Thư mục `.memir/` tùy chọn lưu tóm tắt hàm theo `body_sha1` (`cache.json`, tự gắn `[stale]` khi sửa code), bộ nhớ quy tắc (`memory.ir`), và checkpoint tự động (`checkpoint.ir`) để `pack_handoff(task)` đóng gói gọn khi giao việc cho subagent hoặc sau `/compact`.

<details>
<summary>Ví dụ gọi <code>cm_read</code>, <code>py_exec</code> và <code>memir</code> độc lập</summary>

```python
# Truy vấn MemIR chỉ đọc qua cm_read
cm_read(op="map", cwd="/repo")                                 # Bản đồ LOD 0 toàn dự án
cm_read(op="map", cwd="/repo", pattern="impact:verify_token")  # Caller 2-hop + file test liên quan
cm_read(op="map", cwd="/repo", pattern="handoff:fix jwt bug")  # Gói ngữ cảnh cho subagent / sau /compact
cm_read(op="slices", cwd="/repo", ranges=["src/auth.py:verify_token", "api:handle_login"])

# Sửa nhiều file nguyên tử + verify .venv trong 1 lượt py_exec
print(apply_edits([
    {"path": "src/a.py", "old": "TIMEOUT = 30", "new": "TIMEOUT = 60"},
    {"path": "src/b.py", "hunks": [("old_fn()", "new_fn()")], "start_line": 10, "end_line": 35},
], verify="pytest -q"))
```

```bash
# CLI hoặc MCP server MemIR độc lập (2 tool, 514 token o200k_base)
python -m memir --cwd /repo map
python -u /path/to/MemIR-MCP/memir/server.py --workspace-root /repo
```

</details>

<details>
<summary>Thử nghiệm: Bộ dịch khung code chọn lọc (<code>compile</code>)</summary>

`TranslatorAdapter` dịch các dòng `T` và `route` thành khung code khởi đầu (`data_api`: SQL, Python dataclass, TypeScript interface, router và khung test; `scene_ci`: mẫu CI workflow / 3D manifest). Mặc định `dry_run=True` và chỉ ghi giữa hai mốc `@memir:begin` và `@memir:end` nên không đụng code viết tay. Tính năng này không nạp sẵn vào `py_exec` và chỉ được import khi bạn gọi `compile`.

```bash
python -m memir --cwd /repo compile --adapter data_api --target gen --dry-run
```

</details>

---

## Phiên song song và CLI dự phòng

Server quản lý tối đa 16 worker Python song song (phù hợp cho `/swarm`) theo cơ chế LRU. Khi nhiều git worktree cùng gọi session `default`, server tự tách sang `wt_<tên>` riêng để biến RAM không bị trộn giữa các nhánh.

Ở những nơi tắt MCP (ví dụ subagent chạy trong terminal sandbox), `cm_helpers.py` chạy trực tiếp dưới dạng CLI:

```bash
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo map --callers verify_token
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo search "files:TODO" "glob:*.py"
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo slices src/app.py:1-40,120-150
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo checks "pytest -q" "ruff check ."
python ~/.gemini/config/plugins/code-mode/cm_helpers.py --cwd /repo diff HEAD --stat-only
```

---

## Bảo mật và giới hạn

Xem chi tiết đầy đủ tại [PRIVACY.md](PRIVACY.md) và [SECURITY.md](SECURITY.md).

**Ba chế độ thực thi:**
- `--readonly`: gỡ hẳn `py_exec`, `py_reset` và `ir_write` khỏi `tools/list` và từ chối mọi lời gọi (không `exec()`, không ghi đĩa).
- `--sandbox` / `--guard` (`CODEMODE_SANDBOX=1`): cài closure `sys.addaudithook` bất khả đảo ngược trong `worker.py` trước khi chạy code, chặn socket/DNS, subprocess, FFI (`ctypes`/`cffi`), Windows Registry, sửa biến môi trường nhạy cảm và đọc/ghi ngoài `--workspace-root` hoặc vào `.git`/file bí mật. Đây là lớp phòng vệ trong tiến trình CPython, không phải sandbox cấp nhân OS; nếu chạy với mã nguồn không đáng tin, hãy dùng `--readonly` hoặc container/VM.
- `--split` (mặc định trên stdio): `cm_read` chỉ đọc tĩnh đi kèm `py_exec` ngang quyền user hệ điều hành (tương đương cấp shell cục bộ cho agent).

**Bảo vệ file bí mật và phạm vi thư mục:**
- File nhạy cảm bị chặn hoặc che mặc định trên `cm_read`, `ir_read`, `ir_write`, `apply_edits`, `grep`, `read_slices`, `git_diff_summary` và `git:`: `.env`/`.env.*` (vẫn đọc được file mẫu như `.env.example`), `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.kdbx`, `id_rsa`, `id_ed25519`, `.npmrc`, `.pypirc`, `.netrc`, `.git-credentials`, `credentials.json`, `service-account*.json`, `client_secret*.json`, `secrets.{json,yaml,yml,toml,ini}`, và thư mục `.ssh`/`.aws`/`.gnupg`/`.kube` (kiểm tra xuyên symlink và Windows junction). Với truy vấn `git:` trong `cm_read`, `GitReadOnlyCmd` áp allowlist nghiêm cho `branch`, chặn toàn bộ cờ phá hoại/ghi file/tiêm config (`-D`, `-d`, `--output`, `-o`, `--ext-diff`, `-c`, `--git-dir`) cùng đường lách multi-colon (`:0:.env`) và Git pathspec magic (`:(top).env`, `:(icase).env`). Chỉ bật `CODEMODE_ALLOW_SECRETS=1` nếu chủ động muốn đọc cục bộ (bị bỏ qua trong `--sandbox`).
- `--workspace-root <dir>` khóa toàn bộ thao tác đọc/ghi vào một thư mục gốc thông qua chuẩn hóa `..` và tiền tố `\\?\` trên Windows (`WorkspaceJail`). Khi đổi giữa hai Git repo trên phiên `default`, RAM tự tách sang `repo_<tên>_<hash>`. Bộ kiểm tra đường dẫn chặn `.git`/`.GIT`/`.git.`, byte NUL và Windows ADS (`file:stream`).

**Giới hạn hiện tại:**
- `apply_edits()` gom nhiều thay đổi vào một lượt gọi (có `undo_edits()` trong RAM), nên không hiện thẻ Accept/Reject từng hunk trên giao diện IDE. Dùng `--readonly` nếu quy trình bắt buộc duyệt từng hunk bằng `edit_file` gốc.
- Engine Rust gốc `memir-rust` dùng Tree-sitter AST cho Python, JavaScript, TypeScript/TSX, Rust và bộ quét token-stream toàn file cho Luau/Lua; các ngôn ngữ khác dùng bộ quét nhẹ thay vì compiler/LSP đầy đủ.
- `--http` nghe HTTP thuần và cần đặt sau reverse proxy HTTPS nếu mở ra ngoài `127.0.0.1`.

<details>
<summary>Biến môi trường hỗ trợ</summary>

| Biến môi trường | Giá trị / Mặc định | Công dụng |
|---|---|---|
| `CODEMODE_MODE` | `split` (stdio), `readonly` (mặc định http), `minimal`, `sandbox` / `guard` | Chọn bộ tool và mức bảo vệ |
| `CODEMODE_SANDBOX` | `0` (mặc định) \| `1` | Bật hàng rào `sys.addaudithook` trong worker `py_exec` |
| `CODEMODE_WORKSPACE_ROOT` | trống \| `<dir>` | Khóa `server.py` (`--workspace-root`) trong một thư mục gốc |
| `CODEMODE_AUTO_REPO_ISOLATE` | `1` (mặc định) \| `0` | Tự tách RAM phiên `default` khi đổi Git repo |
| `CODEMODE_ALLOW_SECRETS` | `0` (mặc định) \| `1` | Cho phép đọc/sửa `.env` và file bí mật cục bộ (bị tắt trong `--sandbox`) |
| `CODEMODE_HTTP_TOKEN` | tự sinh trên loopback \| `<secret>` | Bearer token cho `server.py --http` (bắt buộc ngoài loopback) |
| `CODEMODE_ALLOWED_HOSTS` / `_ORIGINS` | mặc định loopback \| CSV | Danh sách `Host` / `Origin` hợp lệ cho `--http` |
| `CODEMODE_HTTP_RPM` | `120` (mặc định) | Giới hạn request/phút theo IP ở chế độ `--http` |
| `CODEMODE_TOOL_LOADING` | `auto` (mặc định) \| `eager` \| `lazy` | Ghi đè chế độ nạp tool Antigravity khi cài đặt |
| `CODEMODE_CACHE_TTL_SECONDS` | theo model (mặc định: Claude `3600`, Gemini/không rõ `1800`) \| `<sec>` | TTL cache cố định cho Cầu dao Cache Lạnh & chuông báo Toast (ghi đè mặc định theo model và tắt cảnh báo mềm 5p của Gemini) |
| `CODEMODE_COLD_BREAKER_TOKENS` | `180000` (mặc định) \| `0` (tắt) | Ngưỡng token kích hoạt Cầu dao Cache Lạnh `$0.00` |
| `CODEMODE_GUI_GATE_TOKENS` | `120000` (mặc định) \| `0` (tắt) | Ngưỡng token kích hoạt cổng cách ly tool GUI/Browser |
| `CODEMODE_TTL_TOAST` | `1` (mặc định) \| `0` (tắt) | Bật/tắt thông báo OS Toast trước vách đá TTL 90 giây |
| `CODEMODE_HANDOFF_TTL_HOURS` | `24` (mặc định) \| `<hours>` | Thời hạn hiệu lực của `session_handoff.ir` khi mở `New Chat` |
| `CODEMODE_NO_CLIPBOARD` | `0` (mặc định) \| `1` (tắt) | Tắt sao chép tự động prompt bị chặn cache lạnh vào clipboard OS |
| `CODE_MODE_ALLOW_OUTSIDE_CWD` | `0` (mặc định) \| `1` | Cho phép `apply_edits` ngoài `cwd` (bị tắt dưới `--workspace-root`/`--sandbox`) |
| `MEMIR_WORKSPACE_ROOT` | trống \| `<dir>` | Khóa `memir/server.py` độc lập trong một thư mục gốc |
| `PYTHONUTF8` | `1` (tự bật trong worker) | Giữ xuất nhập UTF-8 ổn định trên Windows |

</details>

---

## FAQ

<details>
<summary><code>cm_read + py_exec</code> khác gì MCP server nhiều tool tĩnh?</summary>

`cm_read` có schema phẳng, chỉ đọc (`readOnlyHint: true`, không `exec`) nên host có thể auto-allow phần đọc code trong khi hỏi duyệt `py_exec`, còn `--readonly` tắt hẳn thực thi Python ở tầng MCP. `py_exec` đóng gói 27 helper trong tổng `2,866 B` (`749` token `o200k_base`, nhẹ hơn `6.7×` so với server call-graph 17 tool) và gộp tìm kiếm + sửa + chạy test `.venv` trong 1 lượt. Nếu cần duyệt từng hunk trên giao diện hoặc tách riêng quyền sửa file và chạy lệnh shell, dùng `--readonly`.

</details>

<details>
<summary><code>MemIR-MCP</code> có thay thế <code>read_file</code> hay <code>edit_file</code> gốc không?</summary>

Không. `read_file` gốc chạy allowlist cục bộ không tốn chi phí MCP, nên bộ luật đi kèm giữ lại việc đọc 1–2 file nhỏ (`<= 800` dòng) và xem ảnh cho tool gốc, còn RepoMap (`>= 15` file), tìm kiếm lô, sửa nhiều file + chạy test và kiểm tra `.venv` đi qua `cm_read` / `py_exec`.

</details>

<details>
<summary>Vì sao Antigravity báo <code>tool py_exec is not enabled for server code-mode</code>?</summary>

Khi tổng MCP và skill vượt `customization_budget`, Antigravity loại bớt tool ở chế độ `eager` thay vì tự chuyển sang `lazy`. Chạy `python install_antigravity.py --write --auto` (hoặc `--lazy`) rồi mở chat mới.

</details>

---

## Kiểm thử

Chạy 1 lệnh cổng kiểm chứng phát hành `<60s` (đồng bộ `VERSION`, chạy Rust unit & property tests, build `memir-rust`, chạy toàn bộ test Python với `MEMIR_REQUIRE_RUST=1` + Python `ast` oracle + `test_client.py`, và kiểm tra cài đặt sạch vào `HOME` giả lập + `--doctor` chỉ đọc):

```bash
python -u scripts/verify_release.py
```

Hoặc chạy riêng từng bộ:

```bash
cargo test --manifest-path rust_memir/Cargo.toml                    # 18 Rust unit & seeded SplitMix64 property tests
MEMIR_REQUIRE_RUST=1 python -u -m unittest discover -s tests -q     # 109 test Python (gồm Rust stdio contracts & AST oracle)
python -u test_client.py                                            # 43 nhóm test MCP JSON-RPC, Swarm, --sandbox, .venv & CLI
```

GitHub Actions CI chạy Rust + toàn bộ test Python + `verify_release.py` trên ma trận 5 môi trường (`ubuntu-latest` và `windows-latest` với Python `3.10` và `3.12`, cùng `macos-latest` với Python `3.12`).

## Giấy phép

Giấy phép MIT. Xem [LICENSE](LICENSE).
