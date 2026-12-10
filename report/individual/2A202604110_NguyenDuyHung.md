# Báo cáo Day 24 · Track 3 · Nguyễn Duy Hưng · 2A202604110

Fork: https://github.com/Hungnd1208/K5-L3B-Track3-Day24-NguyenDuyHung-2A202604110-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit>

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

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
