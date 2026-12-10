# Bonus 1 · MCP Apps: màn hình duyệt case

MCP server `case-review` cho người vận hành xem kết luận của agent và đánh dấu case cần xem lại. Server
chỉ đọc `outputs/` và `traces/`, không gọi Evidence Gateway. File duy nhất nó ghi là `review/flags.jsonl`.

| Tool | Ai gọi | Việc |
|---|---|---|
| `review_case(case_id)` | model, UI | Kết luận, tiền hoàn, timeline, agent đã dùng từng `evidence_ref`; kèm giao diện |
| `flag_case(case_id, reason_code)` | chỉ UI (`visibility: ["app"]`) | Đánh dấu case; gọi lại cùng lý do không ghi thêm dòng |
| `list_cases()`, `list_flagged()` | model | Danh sách case, danh sách đã đánh dấu |

| File | Nội dung |
|---|---|
| `case_review.py` | Server: đọc dữ liệu, kiểm tham số, khai báo tool |
| `review.html` | Giao diện tự chứa, nói chuyện với host bằng JSON-RPC qua `postMessage` |
| `test_case_review.py` | Test bằng client in-process |

## Chạy test

Từ thư mục gốc, sau khi cài `pip install -e ".[dev]"`:

```powershell
.\.venv\Scripts\python.exe -m pytest advanced/mcp_apps -q
```

## Chạy demo

Cần có `outputs/` và `traces/` (chạy `day24 run` trước) và Node.js.

**Terminal 1**, từ thư mục gốc: server `case-review` ở `http://localhost:3001/mcp`.

```powershell
.\.venv\Scripts\python.exe advanced/mcp_apps/case_review.py
```

**Terminal 2**, ở một thư mục ngoài repo này: host mẫu `basic-host` của ext-apps. Đã thử với commit `87bcdc8`.

Lệnh cho Command Prompt (cmd):

```bat
git clone --depth 1 https://github.com/modelcontextprotocol/ext-apps.git
xcopy /E /I /Q ext-apps\examples\basic-host basic-host
cd basic-host
npm install --ignore-scripts
npm install --ignore-scripts --no-save tsx
set "INPUT=index.html"
npx vite build
set "INPUT=sandbox.html"
npx vite build
node --import tsx serve.ts
```

Trong PowerShell, thay `xcopy ...` bằng `Copy-Item -Recurse ext-apps\examples\basic-host basic-host`,
thay `set "INPUT=..."` bằng `$env:INPUT = "..."`, và dùng `npm.cmd`, `npx.cmd`.

Mở <http://localhost:8080>, chọn tool `review_case`, nhập `{"case_id": "L3A_MOCK_005"}` rồi bấm
**Call Tool**. Host không liệt kê `flag_case`, vì tool này chỉ dành cho giao diện.

![Case 005 sau khi được đánh dấu](screenshots/review_005.png)

## An toàn

- `case_id` được kiểm bằng `CASE_ID_PATTERN` trước khi ghép đường dẫn, nên `../secrets` bị từ chối.
- Giao diện chỉ nhận message từ `window.parent` và không dùng `innerHTML`.
- Server chỉ nghe ở `127.0.0.1` và chỉ cho phép CORS từ `http://localhost:8080`.
- `visibility: ["app"]` là quy ước mà host thực thi, không phải cơ chế xác thực. Server demo này không có
  đăng nhập; triển khai thật cần xác thực người duyệt.

## Câu hỏi thảo luận

1. **Vì sao tách khỏi Evidence Gateway?** Để việc duyệt không thể tạo evidence mới hay làm thay đổi audit
   của lần chạy đang được xem, và để người duyệt không cần key của agent.
2. **Khi nào cần người duyệt trước khi hoàn tiền?** Khi confidence thấp, số tiền lớn, có `data_conflicts`,
   hoặc có ref không liên kết với trace. Ngưỡng cụ thể là quyết định nghiệp vụ.
3. **Dữ liệu nào không được đi qua `postMessage`?** Key, token, prompt và dữ liệu cá nhân của khách.
   `review_case` không đọc `inputs/`, nên lời khách không tới giao diện.
