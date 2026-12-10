# Bonus 2 · AG-UI: timeline điều tra và chat

Web app hai khung. Khung trái chạy chính `solve_case` và stream từng bước qua SSE theo giao thức AG-UI.
Khung phải trả lời câu hỏi về kết quả, chỉ từ output vừa có. `solve_case` không bị sửa.

```text
solve_case ─ ObservingGateway ─ ResilientGateway ─ AttemptObserver ─ MCP server
     └────── ObservingTrace ── TraceWriter (traces/agui-trace.jsonl)
                  └─ queue sự kiện ─ Backend.run() ─ SSE ─ index.html
```

| Lớp | Sự kiện AG-UI |
|---|---|
| `ObservingGateway` | Mỗi lời gọi MCP: `TOOL_CALL_START`, `ARGS`, `END`, `RESULT` |
| `AttemptObserver` (nằm dưới lớp retry) | Mỗi lần thử lỗi: `STATE_DELTA` vào `/failed_attempts` |
| `ObservingTrace` | `task_assigned` mở `STEP_STARTED`, `handoff` đóng `STEP_FINISHED`; mọi trace event thành `STATE_DELTA` vào `/timeline` |
| `Backend` | `RUN_STARTED`, `STATE_SNAPSHOT`, output, tin nhắn, rồi `RUN_FINISHED` hoặc `RUN_ERROR` |

| File | Nội dung |
|---|---|
| `backend.py` | Các lớp quan sát, chat bằng luật, vòng đời của một lần chạy |
| `app.py` | HTTP: trang web, danh sách case, endpoint `/agent` |
| `index.html` | Giao diện: tự đọc SSE từ `fetch` và tự áp JSON Patch |
| `test_ag_ui.py` | Test thứ tự sự kiện, trạng thái, chat, lỗi, retry |

## Chạy

Cài một lần từ thư mục gốc. Trên Windows, tắt `day24 mock-server` trước khi cài, vì server đang chạy sẽ
khoá file `day24.exe`:

```bat
.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"
```

Test:

```bat
.venv\Scripts\python.exe -m pytest advanced/ag_ui_app -q
```

Demo, mỗi lệnh một terminal, rồi mở <http://localhost:8090>:

```bat
.venv\Scripts\day24.exe mock-server --fault-rate 0.05
```

```bat
.venv\Scripts\python.exe advanced/ag_ui_app/app.py
```

Nhập mã case (ví dụ `L3A_MOCK_003`) và bấm **Điều tra**, rồi hỏi "hoàn bao nhiêu?", "ai chịu trách nhiệm?"
hoặc "bằng chứng nào?". Lỗi được tiêm ngẫu nhiên, nên có thể phải chạy vài case mới thấy một lần thử lỗi.

![Timeline có một lần retry, và chat](screenshots/timeline_chat.png)

## Quyết định thiết kế

- **Gateway lỗi hẳn và code lỗi được xử lý khác nhau.** Hết 3 lần thử thì ra output `insufficient_evidence`
  như `day24 run`, kết thúc bằng `RUN_FINISHED`. Mọi lỗi khác, kể cả không kết nối được server, kết thúc
  bằng `RUN_ERROR`.
- **Chat dùng luật, không dùng LLM.** Câu hỏi ngoài các chủ đề có trong output được trả lời là không hỗ trợ.
- **Trace của demo nằm ở file riêng.** `Backend` từ chối ghi vào `trace.jsonl`.
- **Giới hạn:** output của từng `threadId` chỉ nằm trong bộ nhớ, tối đa 100 thread, mất khi khởi động lại.
  App chỉ nghe ở `127.0.0.1` và không có đăng nhập.

## Câu hỏi thảo luận

1. **Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?** Giao diện chỉ cần biết lời gọi có thành công không và
   ref nào được cấp. Gửi toàn bộ dữ liệu sẽ đưa thông tin khách và thanh toán ra trình duyệt không cần thiết.
2. **Khi nào gửi lại `STATE_SNAPSHOT`?** Khi bắt đầu một lần điều tra, hoặc khi client có thể đã mất sự
   kiện (kết nối lại). Trong lúc chạy, `STATE_DELTA` nhỏ hơn nhiều.
3. **Người dùng đóng tab giữa chừng thì sao?** Backend huỷ task đang chạy để không gọi MCP thừa. Điều này
   an toàn vì điều tra chỉ đọc dữ liệu. Nếu agent thực sự hoàn tiền thì phải chạy nốt hoặc ghi lại trạng thái.
