# Báo cáo Day 24 · Track 3 · Nguyễn Duy Hưng · 2A202604110

Fork: https://github.com/Hungnd1208/K5-L3B-Track3-Day24-NguyenDuyHung-2A202604110-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `60639d8` (2026-12-10 16:57:18 +0700, tức 09:57:18Z). Lần chạy thí nghiệm đầu tiên,
`fault=0`, có `at` = 09:58:17Z trong `results/runs.csv`.

Cơ sở: lần chạy `dev` (server không lỗi, `workflow_sha` `c469c0cb2306`) có 352 `requests` cho 100
case. `RetryPolicy` thử mỗi lời gọi tối đa 3 lần. Giả sử mỗi lần thử lỗi độc lập với xác suất F:

- số retry kỳ vọng của một lời gọi là F + F² (retry lần 1 khi lần thử 1 lỗi, retry lần 2 khi cả hai
  lần thử đầu lỗi);
- một lời gọi chỉ hỏng hẳn khi cả 3 lần thử đều lỗi, xác suất F³. `solve_case` dùng `gateway.call`,
  nên một lời gọi hỏng hẳn làm cả case thành fallback.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi nên không có gì để retry |
| `fault=0.05` | khoảng 18 | 0 | 352 × (0,05 + 0,05²) ≈ 18,5 retry; 352 × 0,05³ ≈ 0,04 lời gọi hỏng hẳn |
| `fault=0.2` | khoảng 84 | khoảng 3 | 352 × (0,2 + 0,2²) ≈ 84,5 retry; 352 × 0,2³ ≈ 2,8 lời gọi hỏng hẳn |

Dự đoán thêm: `server_calls` = `requests` + `retries` ở cả 3 điều kiện, vì `solve_case` không gọi
trùng trong một case (`cache_hits` = 0 ở lần chạy `dev`). Ở `fault=0.2`, `requests` có thể thấp hơn
352 một chút, vì case fallback dừng sớm và bỏ các lời gọi còn lại.

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

| Điều kiện | `retries` dự đoán → đo được | `fallback_cases` dự đoán → đo được |
|---|---|---|
| `fault=0` | 0 → 0 | 0 → 0 |
| `fault=0.05` | khoảng 18 → 16 | 0 → 0 |
| `fault=0.2` | khoảng 84 → 85 | khoảng 3 → 2 |

Không dự đoán nào sai về cơ chế; các con số lệch nhẹ vì lỗi được tiêm ngẫu nhiên và mỗi điều kiện chỉ
chạy một lần. Theo cùng mô hình xác suất, độ lệch chuẩn của `retries` là khoảng 4 ở `fault=0.05` và
khoảng 10 ở `fault=0.2`, nên lệch 2 và 1 retry đều nằm trong dao động bình thường. `fallback_cases`
ở `fault=0.2` có độ lệch chuẩn khoảng 1,7, nên 2 thay vì 3 cũng chưa nói lên điều gì.

Hai dự đoán thêm đều đúng: `server_calls` = `requests` + `retries` ở cả 3 điều kiện, và `requests` ở
`fault=0.2` giảm từ 352 xuống 349 vì 2 case fallback dừng sớm.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `c469c0cb2306` | 352 | 352 | 0 | 0 | 0 |
| `fault=0.05` | `c469c0cb2306` | 352 | 368 | 16 | 0 | 0 |
| `fault=0.2` | `c469c0cb2306` | 349 | 434 | 85 | 2 | 2 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? Ở `fault=0.05`, retry che hết: 16 lần thử gặp lỗi 503 đều
  được cứu, `failures` = 0 và `fallback_cases` = 0 trên 352 `requests`. Ở `fault=0.2`, retry che được
  347/349 `requests` (99,4 %), còn 2 lời gọi lỗi cả 3 lần thử nên `failures` = 2. Trong 3 mức đã đo,
  fallback bắt đầu xuất hiện ở `fault=0.2`; tôi không đo mức nào giữa 0,05 và 0,2.
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? `requests` đếm lời gọi
  logic của agent, còn `server_calls` đếm từng lần thử tới server. Vì `cache_hits` = 0, phần chênh đúng
  bằng `retries`: 368 − 352 = 16 (+4,5 %) ở `fault=0.05` và 434 − 349 = 85 (+24,4 %) ở `fault=0.2`.
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? Hai case, đều
  thành `insufficient_evidence` / `needs_investigation`, confidence 0,2, hoàn 0 BRL, không trích ref:
  - `L3A_MOCK_073` hỏng ngay ở `get_order`. Ở lần chạy `final` (server không lỗi), case này là
    `unsupported_claim`, confidence 0,95.
  - `L3A_MOCK_094` hỏng ở `get_order_items`, sau khi đã có order, shipment và policy. Ở lần chạy
    `final`, case này là `late_delivery_seller`, hoàn 92,51 BRL. Fallback làm khách chưa được đề xuất
    hoàn tiền, nhưng không đưa ra một kết luận sai. Vì tôi dùng `gateway.call` thay vì `try_call`,
    output fallback cũng bỏ luôn các ref đã nhận được.

## 2. Naive so với resilient (`day24 simulate`)

| Kịch bản | Naive | Số lần gọi (naive) | Resilient | Số lần gọi (resilient) | Retry | Dedup | LLM |
|---|---|---|---|---|---|---|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | - |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | - |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | - |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | - |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | - |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | - |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | - |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | - |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | `secondary` |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | `rule_fallback` |

Trên 11 kịch bản giả lập, naive crash ở 8 kịch bản; resilient không crash kịch bản nào (7 OK,
4 FALLBACK).

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- `server_503_twice` (naive crash): `get_order` trả 503 hai lần. Naive dừng ngay ở lần gọi đầu.
  `classify()` xếp lỗi 503 vào `TRANSIENT`, rồi `_call_with_retry()` chờ theo `RetryPolicy.delay()` và
  thử lại. Lần thử thứ ba thành công: 4 lần gọi server, 2 retry. Nếu 503 đến lần thứ ba thì hết
  `max_attempts` = 3, như kịch bản `full_outage`.
- `duplicate_calls` (naive gọi trùng): naive gọi server 5 lần, resilient 2 lần. `idempotency_key()`
  cho cùng một khoá với cùng `(case_id, tool, args)`; lời gọi song song dùng chung `_inflight`, lời gọi
  sau lấy từ `_results`.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

Các ref dưới đây thuộc lần chạy `final` (server không lỗi), cũng là lần được đóng gói.

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`.** Khách nói đã trả tiền cho đơn `17730abf...` nhưng không nhận được phản hồi.

| Agent | Tool | Evidence | `evidence_ref` |
|---|---|---|---|
| order-agent | `get_order` | `found=false` | `ev_MOCK_7rKMycsJPWsaGqsuYWq0wnhI8YBMHc_5` |

- **Kết luận:** `insufficient_evidence`, `needs_investigation`, confidence 0,4, hoàn 0 BRL, chuyển người
  xem lại.
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence nói ngược lời khách. Ở
  đây hệ thống nguồn chỉ cho biết không có đơn này. Khách có thể đọc sai mã đơn, nên chưa thể nói khách
  không trả tiền.
- **Vì sao vẫn trích ref:** server đã tra cứu và xác nhận không có đơn. Đó là bằng chứng của sự vắng
  mặt, khác với trường hợp gateway lỗi và không trả lời (như `L3A_MOCK_073` ở `fault=0.2`, không có ref).

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_022`.** Khách nói đơn `e6b23db7...` giao trễ 11 ngày và đòi bồi thường.

| Agent | Tool | Evidence | `evidence_ref` |
|---|---|---|---|
| order-agent | `get_order` | giao 2017-05-17, hẹn 2017-05-12 | `ev_MOCK_xwx9pl164w6wfRHkdWFVL0CuX1ReADr3` |
| shipment-agent | `get_shipment` | giao 2017-05-18, bàn giao 2017-05-04 11:36:47 | `ev_MOCK_FdbaTxxlwSbRByHYPl8invzMOMy3dE3O` |
| policy-agent | `get_policy("data_sources")` | tin shipment hơn order về ngày giao | `ev_MOCK_xO2BZ3rz3nkwDSNJDyzsY9gLxQWzbapy` |
| order-agent | `get_order_items` | 2 item của 2 seller, hạn bàn giao 2017-04-26 21:01:54 | `ev_MOCK_wA81NI4tLlGPbLg7DuORYCiHNvEYfNic` |
| policy-agent | `get_policy("late_delivery")` | hoàn phí ship; seller chịu trách nhiệm nếu bàn giao sau hạn | `ev_MOCK_VTcoWxiQtRzQ2CEPk7JTeXHjhb1BEneJ` |

- **Xung đột:** order và shipment lệch nhau một ngày về ngày giao. Theo chính sách, tôi chọn shipment và
  ghi `selected_source` = `shipment`, `resolution_code` = `CARRIER_TRACKING_AUTHORITATIVE`.
- **Kết luận:** đơn trễ 6 ngày theo shipment, không phải 11 ngày như khách nói. Seller bàn giao sau hạn
  hơn 7 ngày, nên đây là `late_delivery_seller`, hoàn 32,65 BRL phí ship.
- **Confidence 0,9** thay vì 0,95 vì hai nguồn lệch nhau. Ở case này, chọn nguồn nào thì đơn cũng trễ
  (5 hoặc 6 ngày), nên xung đột không làm đổi `primary_issue`.
- **Điểm còn yếu:** đơn có 2 seller nhưng chỉ có một mốc bàn giao chung, nên tôi quy trách nhiệm cho cả
  hai. Evidence không cho biết riêng seller nào bàn giao muộn.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_005`.** Khách nói đơn `68664ce4...` hết hàng nhưng vẫn bị trừ tiền.

| Agent | Tool | Evidence | `evidence_ref` |
|---|---|---|---|
| order-agent | `get_order` | trạng thái `unavailable` | `ev_MOCK_eGCwGRotGzK7ipYYOTP25YD7qHFn3zXY` |
| refund-agent | `get_refunds` | chưa có refund (chỉ ghi trong trace, không trích) | `ev_MOCK_0hnlF7lQe2m1GEj-ej1WkNIO-o0qqqh6` |
| payment-agent | `get_payments` | đã thu 245,66 BRL | `ev_MOCK_lCtOBAPd7OYztACM-BJxggJM-JUFwPyU` |
| order-agent | `get_order_items` | `items: []` | `ev_MOCK_pFUdMWu0VWOd_kyPMmRa9DWuNSJXOuZt` |
| policy-agent | `get_policy("refund")` | hoàn toàn bộ số tiền đã thu | `ev_MOCK_GBdt2zREw4V6yrZ1TJ6HuRoVLw5QHT_5` |

- **Phần chắc chắn:** `unavailable_order_paid`, hoàn 245,66 BRL, confidence 0,95. Confidence này nói về
  `primary_issue`, không nói về bên chịu trách nhiệm.
- **Phần không chắc:** ai chịu trách nhiệm. Hết hàng thường là lỗi của seller, nhưng chính sách không nêu
  bên chịu trách nhiệm và `items: []` nên không có `seller_id`. Tôi chọn `platform`, bên đang giữ tiền
  của khách, thay vì quy lỗi cho một seller không xác định được. Đáp án có thể là `seller`. Lựa chọn này
  áp dụng cho cả 9 case `unavailable_order_paid`, nên nếu sai thì sai cả 9.
- **Sẽ sửa thế nào:** hỏi người phụ trách nghiệp vụ để bổ sung bên chịu trách nhiệm vào chính sách
  `refund`, rồi đọc giá trị đó từ `get_policy` thay vì chọn trong code.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Refund, trừ trùng, thu thừa và xung đột nguồn là dữ liệu sinh, theo mẫu gọn: cả 9 case `duplicate_charge` có hai khoản cùng `authorization_id` và cùng số tiền. Luật khớp tuyệt đối của tôi tách được cả 9, nhưng có thể bỏ sót trường hợp trừ trùng thật có mã hoặc số tiền lệch nhau. |
| Lời khiếu nại sinh từ mẫu câu | Tôi viết 3 nhóm regex sau khi đã xem lời khách của cả 100 case, nên việc phân nhóm đúng 100 case này không cho biết độ chính xác trên câu mới. Câu tiếng Việt, câu mơ hồ hoặc nêu nhiều vấn đề có thể bị chuyển sai agent hoặc thành `insufficient_evidence`. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Mỗi lần thử lỗi độc lập với nhau, nên 3 lần thử che được 347/349 `requests` ở `fault=0.2`. Sự cố thật thường kéo dài và làm nhiều lời gọi lỗi cùng lúc; khi đó retry che được ít hơn và `fallback_cases` có thể cao hơn nhiều so với 2. Mỗi điều kiện cũng chỉ được đo một lần. |
| Chấm bằng scorer so với đáp án có sẵn | Tôi không có đáp án, nên 100/100 case `PASS` ở verifier chỉ cho thấy output nhất quán, không phải đúng 100 %. Ngược lại, điểm scorer cao chỉ cho thấy khớp cách hiểu nghiệp vụ của người ra đề, không cho thấy khách hàng hay nhân viên chăm sóc khách hàng sẽ đồng ý. |

## 5. Ghi nhận hỗ trợ

**AI đã dùng:** Claude Code (Claude Opus 5.5), cho các phần sau:

- đọc và tóm tắt đề, cài môi trường, tải dữ liệu;
- viết script khảo sát evidence của 100 case qua MCP trước khi viết luật;
- viết `src/student_agent/workflow.py` và `ARCHITECTURE.md`;
- tính các con số dự đoán ở mục 0 và soạn nội dung báo cáo này;
- chạy các lần `fault=0.05`, `fault=0.2`, `final` và `day24 simulate`, đóng gói và kiểm tra bài;
- viết code, test và README của hai bài bonus MCP Apps và AG-UI, kiểm thử giao diện tự động và chụp ảnh ở
  mục 6.

**Phần tôi trực tiếp làm:** chạy script khảo sát, lần chạy `dev` và lần chạy `fault=0`; chạy `ruff` và
`day24 validate`; commit và push dự đoán trước khi chạy thí nghiệm; tự chạy demo MCP Apps.

**Tài liệu dùng khi làm bài:** README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
`RUBRIC.md` và `RULES.md` của repo.

**Người đã trao đổi:** Không trao đổi với ai.

## 6. Bonus (nếu làm)

### 6.1 MCP Apps

Thư mục [`advanced/mcp_apps/`](../../advanced/mcp_apps/README.md). MCP server `case-review`
cho người vận hành xem kết luận, tiền hoàn, timeline và agent nào đã dùng từng `evidence_ref`, rồi đánh
dấu case cần xem lại. Server chỉ đọc `outputs/` và `traces/`; cờ được ghi vào `review/flags.jsonl`.

- **Cách chạy:** xem README của thư mục.
- **Test:** `pytest advanced/mcp_apps -q`, 20 test PASS với client in-process. Các test kiểm metadata của
  tool, MIME của giao diện, ref không liên kết, `case_id` như `../secrets` và tính idempotent của
  `flag_case`.
- **Demo:** tôi đã tự chạy server `case-review` cùng `basic-host` của repo ext-apps và mở giao diện duyệt
  case trên trình duyệt.
- **Kiểm thử tự động và ảnh chụp:** Claude Code điều khiển Edge trong cùng host (commit `87bcdc8`), trên bản
  sao output của lần chạy `final`: duyệt 3 case `L3A_MOCK_007`, `L3A_MOCK_022`, `L3A_MOCK_005` và đánh dấu
  `L3A_MOCK_005` với lý do `RESPONSIBILITY_UNCLEAR`, đúng điểm không chắc ở mục 3.3. Bấm đánh dấu 2 lần chỉ
  tạo 1 dòng trong `flags.jsonl`. Hai ảnh dưới đây lấy từ lần này.

`L3A_MOCK_005` sau khi được đánh dấu:

![Giao diện duyệt case 005](../../advanced/mcp_apps/screenshots/review_005.png)

`L3A_MOCK_022`, case có xung đột nguồn:

![Giao diện duyệt case 022](../../advanced/mcp_apps/screenshots/review_022.png)

### 6.2 AG-UI

Thư mục [`advanced/ag_ui_app/`](../../advanced/ag_ui_app/README.md). Web app hai khung: timeline chạy chính
`solve_case` và stream từng bước qua SSE; chat trả lời bằng luật, chỉ từ output vừa có. `solve_case` không
bị sửa mà được bọc bằng các lớp quan sát. Trace của demo ghi vào `traces/agui-trace.jsonl`, không trộn vào
trace nộp bài.

- **Cách chạy:** xem README của thư mục.
- **Test:** `pytest advanced/ag_ui_app -q`, 10 test PASS trên mock server in-process. Các test kiểm thứ tự
  sự kiện, trạng thái dựng lại từ `STATE_SNAPSHOT` và `STATE_DELTA`, câu hỏi tiếp theo trong cùng
  `threadId`, `RUN_ERROR` khi solver lỗi, và retry.
- **Kiểm thử tự động và ảnh chụp:** Claude Code điều khiển Edge với mock server ở `--fault-rate 0.05`, lần
  lượt điều tra `L3A_MOCK_005`, `L3A_MOCK_022`, `L3A_MOCK_003` và dừng ở case đầu tiên có retry. Ở
  `L3A_MOCK_003`, `get_order` lỗi 1 lần, được thử lại và case vẫn hoàn tất. Khi tắt mock server, giao diện
  hiện `ConnectError` thay vì treo.

`L3A_MOCK_003`, có một lần thử lỗi ở `get_order`:

![Timeline và chat AG-UI](../../advanced/ag_ui_app/screenshots/timeline_chat.png)
