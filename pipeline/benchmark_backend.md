# Benchmark Backend (FastAPI)

## 1. Mục tiêu
Đánh giá hiệu năng backend FastAPI (API RAG, contract, upload, history) trong môi trường production thực tế.

## 2. Thông tin môi trường
- Máy chủ: (điền cấu hình thực tế: CPU, RAM, OS, network)
- Backend: FastAPI, Uvicorn, Qdrant, Redis, PostgreSQL, MinIO
- vLLM: (ghi rõ version, endpoint)
- Network: nội bộ/docker compose

## 3. Phương pháp benchmark
- Tool: `locust`, `wrk`, `vegeta`, `hey`, custom script
- Kịch bản:
    - Đo latency/p99/p50 cho từng API (rag, contract, upload, history)
    - Đo throughput (req/s)
    - Đo memory/CPU usage
    - Đo hiệu năng khi concurrent user (1, 5, 10, 20, 50)
    - Đo riêng các API nặng (rag, contract) và nhẹ (history, session)
- Payload mẫu: lấy từ production log thực tế, đủ các loại truy vấn

## 4. Câu lệnh benchmark mẫu
```bash
# 1. Đo throughput với wrk
wrk -t4 -c16 -d60s --latency http://localhost:9000/rag/query -s wrk_rag_script.lua

# 2. Đo với locust
locust -f locustfile.py --host=http://localhost:9000

# 3. Đo với vegeta
cat payloads.txt | vegeta attack -duration=60s -rate=20 | tee results.bin | vegeta report
```

## 5. Kết quả

Chưa có số đo được công bố. Chạy script ở trên trên máy của bạn rồi ghi kết quả cùng cấu hình máy.

## 6. Khuyến nghị
- Tối ưu batch request cho /rag.
- Scale-out backend nếu concurrent lớn.
- Theo dõi RAM/CPU, tránh overload.
- Tách riêng worker xử lý upload nếu cần.
