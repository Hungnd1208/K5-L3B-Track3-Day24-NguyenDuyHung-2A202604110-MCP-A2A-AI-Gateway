# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case` trong [workflow.py](src/student_agent/workflow.py). Hệ thống chỉ dùng luật,
không dùng LLM.

## 1. System overview

```mermaid
flowchart TB
    IN[/"inputs/&lt;case_id&gt;.json"/] --> C["Coordinator<br/>investigate()"]
    C --> O["order-agent: get_order"]
    O -- "không tồn tại" --> INS["insufficient_evidence"]
    O -- "canceled / unavailable,<br/>hoặc khách hỏi về refund" --> R["refund-agent: get_refunds"]
    R -- "có refund" --> RF["refund_failed / refund_pending"]
    R -- "đơn đã dừng, chưa có refund" --> P1["payment-agent<br/>(+ item nếu unavailable)"]
    P1 --> CP["canceled_order_paid /<br/>unavailable_order_paid"]
    O -- "khiếu nại giao hàng" --> S["shipment-agent<br/>(+ item nếu trễ)"]
    S --> LD["late_delivery_* /<br/>unsupported_claim"]
    O -- "khiếu nại thanh toán" --> P2["payment-agent<br/>(+ item nếu không trùng)"]
    P2 --> PM["duplicate_charge / payment_mismatch /<br/>valid_split_payment / unsupported_claim"]
    INS & RF & CP & LD & PM --> V["Verifier"]
    V --> OUT[/"outputs/ và traces/"/]
```

Trước khi chốt một kết luận khác `insufficient_evidence`, coordinator hỏi policy-agent về luật tương ứng.

Hai quyết định chính:

- **Trạng thái đơn được xét trước lời khách.** Lời khách (`classify_claim`, dùng regex) chỉ quyết định
  hỏi agent nào. Kết luận và số tiền lấy từ evidence.
- **Đơn huỷ hoặc hết hàng luôn được kiểm tra refund trước**, để không đề xuất hoàn cùng một khoản hai lần.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | Case, kết quả của các agent | Chọn agent, áp luật nghiệp vụ, ghép output | `task_assigned` cho từng agent; `Finding` rồi output nháp |
| Order/item | `order_id` | Đơn có tồn tại không, trạng thái; item, seller, hạn bàn giao | `ORDER_FOUND`, `ORDER_NOT_FOUND`, `ITEMS_FOUND`, `NO_ITEMS` |
| Payment | `order_id` | Lọc các khoản `captured`, sắp theo thời gian | `PAYMENT_CAPTURED`, `NO_CAPTURE` |
| Shipment | `order_id` | Ngày giao và ngày bàn giao theo hãng vận chuyển | `DELIVERED`, `NO_DELIVERY_RECORD` |
| Refund | `order_id` | Lấy refund mới nhất của đơn | `REFUND_EXISTS`, `NO_REFUND` |
| Policy | `topic`, tên luật | Đọc chính sách, xác nhận luật sắp áp dụng có trong đó | `policy_decided`, rồi `POLICY_APPLIED` hoặc `POLICY_RULE_MISSING` |
| Verifier | Output nháp, evidence của case | Kiểm các invariant ở mục 6 | `verification_completed`: `PASS` hoặc mã lỗi |

Quyền gọi tool nằm trong `ALLOWED_TOOLS`. `Desk.fetch` raise `PermissionError` khi agent gọi tool
ngoài phạm vi:

| Agent | Tool được gọi |
| --- | --- |
| order-agent | `get_order`, `get_order_items` |
| payment-agent | `get_payments` |
| shipment-agent | `get_shipment` |
| refund-agent | `get_refunds` |
| policy-agent | `get_policy` |
| coordinator, verifier | không có |

`get_seller`, `get_customer` và `get_product` không được dùng: `seller_id` đã có trong item, và không
luật nào cần hồ sơ khách hay sản phẩm.

## 3. Giao tiếp giữa các agent

- **Hình thức:** các agent là hàm `async` trong cùng một tiến trình, không phải dịch vụ A2A riêng.
  Coordinator truyền `Desk` (không gian làm việc của case) và `order_id`; agent trả về `data` đã lọc.
- **Correlation:** mỗi case có một `Desk` riêng. `Desk` tự gắn `case_id` vào mọi lời gọi MCP và mọi
  trace event.
- **Handoff:** agent trả việc sau khi đã nhận và ghi nhận evidence. Mỗi handoff có một `decision_code`.
- **Timeout:** 60 giây cho mỗi lần thử, do `ResilientGateway` quản lý. Agent không tự retry.
- **Tránh vòng lặp:** luồng là một cây quyết định, agent không gọi agent khác và không có bước quay lại.
  Một case dùng từ 1 đến 5 lời gọi MCP khi server không lỗi.
- **Trace:** chỉ ghi sự kiện, mã quyết định và ref; không ghi lời khách hay nội dung suy luận.

## 4. Evidence lifecycle

1. `EvidenceGateway.call` kiểm response theo `mcp-evidence-response-v1`. Response sai contract không
   tới được agent.
2. `Desk.fetch` lưu `evidence_ref` và `data` theo tên tool (hoặc topic của policy), rồi ghi
   `tool_result_consumed` với ref đó.
3. Mỗi `Finding` khai báo trong `cite` những evidence hỗ trợ kết luận. `build_output` đổi các tên này
   thành ref, nên code không tự tạo ref.
4. `Desk` chỉ sống trong một case, và CLI gọi `forget_case` khi xong case. Evidence không dùng chéo case.

Evidence được trích là order, cộng các nguồn mà `docs/GUIDE.md` nêu cho loại vấn đề đó, cộng policy đã
áp dụng. Với đơn huỷ hoặc hết hàng chưa có refund, kết quả `get_refunds` rỗng chỉ là bước kiểm tra an
toàn: có trong trace nhưng không được trích trong output.

Đơn không tồn tại vẫn có evidence (`found=false`). Ref này được trích cho `insufficient_evidence`.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần thử, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần thử thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Tool báo lỗi not found | Không: cache âm theo idempotency key | Fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Đơn không tồn tại (`found=false`) | Không: đây là evidence hợp lệ | `insufficient_evidence`, confidence 0,4, trích ref của `get_order` | `handoff`, `ORDER_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Không áp dụng: `solve_case` không gọi LLM | Không áp dụng | Không có |
| Source conflict: ngày giao của order khác shipment | Không | Hỏi `get_policy("data_sources")`, tin shipment, ghi `data_conflicts`, giảm confidence từ 0,95 xuống 0,9 | `policy_decided`, `DELIVERY_DATE` |
| Invalid specialist result: thiếu dữ liệu, trạng thái lạ, thiếu luật | Không | `CannotConclude`, case ra `insufficient_evidence` với các ref đã nhận | `handoff` với mã như `NO_CAPTURE`, `POLICY_RULE_MISSING` |
| Output nháp vi phạm invariant | Không | Verifier hạ cấp xuống `insufficient_evidence`, không sửa số | `verification_completed` với mã lỗi |

Chuỗi lỗi thật của server khi tiêm lỗi là `503 service unavailable, try again`. `TRANSIENT_MARKERS`
mặc định đã nhận ra chuỗi này nên không cần sửa.

**Đánh đổi:** agent dùng `gateway.call`, không dùng `try_call`. Nhờ vậy `fallback_cases` đếm đúng số
case hỏng vì gateway, nhưng output fallback bỏ các ref đã nhận trước đó. Ở `fault=0.2`, việc này xảy ra
với `L3A_MOCK_094`.

Kiểm thử offline: `day24 simulate` và `pytest`.

## 6. Verification invariants

`verify()` không gọi tool, trả mã của invariant đầu tiên bị vi phạm:

| Kiểm tra | Mã khi vi phạm |
| --- | --- |
| Tổng `refund_lines` bằng `recommended_refund_brl` | `REFUND_TOTAL_MISMATCH` |
| Chỉ `action_required` mới có tiền hoàn | `REFUND_WITHOUT_ACTION_STATUS` |
| `action_required` phải có hành động | `ACTION_MISSING` |
| Mọi ref trong output do gateway cấp trong case này | `UNKNOWN_EVIDENCE_REF` |
| Kết luận khác `insufficient_evidence` phải có ref | `CONCLUSION_WITHOUT_EVIDENCE` |
| Mọi ID của entity, dòng hoàn tiền và bên chịu trách nhiệm có trong evidence | `ENTITY_NOT_IN_EVIDENCE` |
| Seller bị quy trách nhiệm phải nằm trong `seller_ids` | `SELLER_NOT_AFFECTED` |
| `insufficient_evidence` không có tiền hoàn, confidence tối đa 0,5 | `OVERCONFIDENT_WITHOUT_EVIDENCE` |

Schema, gồm cả giới hạn confidence trong [0, 1], do CLI kiểm sau khi `solve_case` trả output.

Verifier kiểm tính nhất quán, không biết đáp án: `PASS` không có nghĩa là kết luận đúng nghiệp vụ.
Chính sách không nêu bên chịu trách nhiệm cho đơn huỷ, đơn hết hàng, trừ trùng và thu thừa. Ở đó tôi
chọn `platform` cho đơn huỷ và đơn hết hàng không có seller trong dữ liệu, `seller` cho đơn hết hàng có
seller, và `payment_provider` cho trừ trùng và thu thừa.

## 7. Reproducibility

- **Model:** không dùng LLM. Với cùng evidence, kết luận luôn giống nhau; chỉ `evidence_ref`, `event_id`
  và thời gian thay đổi giữa các lần chạy.
- **Môi trường:** Python 3.12.10, `mcp` 2.3.0, `httpx2` 2.18.1, `jsonschema` 4.26.0,
  `python-dotenv` 1.2.4. `pyproject.toml` giới hạn khoảng phiên bản, không có lock file.
- **Concurrency:** các case và các lời gọi trong một case chạy tuần tự.
- **Random seed:** không cố định seed cho lỗi tiêm và jitter, nên `retries` và `fallback_cases` thay đổi
  giữa các lần chạy có `--fault-rate` lớn hơn 0.
- **Tài nguyên:** chạy trên CPU, server ở `127.0.0.1:8001`. Một lần chạy không lỗi có 352 lời gọi MCP
  cho 100 case.
- **Phiên bản code:** các lần chạy `dev`, `fault=...` và `final` đều có `workflow_sha` `c469c0cb2306`.

```sh
day24 mock-server                 # terminal riêng, không --fault-rate
day24 run --note "final"
day24 validate
day24 package
day24 verify --mssv 2A202604110
```
