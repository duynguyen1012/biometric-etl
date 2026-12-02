# Hệ Thống Thu Thập & Phân Tích Dữ Liệu Sức Khỏe Đa Môn (`biometric-etl`)

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-0284C7?logo=githubpages&logoColor=white)](https://duynguyen1012.github.io/biometric-etl/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

**Ngôn ngữ:** **[English](./README.md)** | **Tiếng Việt**  
**Tài liệu BA & QA:** **[Đặc tả hệ thống, SQLite ERD, Sequence Diagram & Ma trận kiểm thử (RTM)](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md)**  
**Bản chạy thử trên trình duyệt (70 ngày dữ liệu mẫu):** **[https://duynguyen1012.github.io/biometric-etl/](https://duynguyen1012.github.io/biometric-etl/)**

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/dashboard-preview.jpg" alt="Ảnh giao diện Dashboard Biometric & Multi-Sport Analytics" width="100%" />
  </a>
</p>

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/hero-overview.svg" alt="Sơ đồ tổng quan hệ thống biometric-etl" width="100%" />
  </a>
</p>

---

## Mục tiêu dự án

Khi đeo đồng hồ thông minh hằng ngày để theo dõi giấc ngủ, nhịp tim nghỉ, cầu lông, tập gym, chạy bộ hoặc bơi lội, các ứng dụng mặc định trên điện thoại thường chỉ hiển thị rời rạc từng ngày. Khó nhất là lúc muốn xem tải tập tổng hợp giữa nhiều môn theo tuần/tháng, xử lý lỗi đồng hồ tự cắt đôi vòng bơi 25m khi đổi nhịp giữa bể, hoặc hỏi trợ lý AI lịch sử hồi phục của mình mà AI lại không có dữ liệu thật để đọc.

`biometric-etl` được viết bằng Python 3.11+ để kéo dữ liệu từ **Intervals.icu**, lọc bỏ điểm nhiễu cảm biến, lưu về kho **SQLite** cục bộ và xuất kết quả ra 3 kênh:

1. **Web Dashboard (`FastAPI` + `Chart.js`):** Xem điểm Readiness (`0–100`), tỷ trọng tải theo từng môn thể thao, phân bổ 5 vùng nhịp tim (`Z1–Z5`), đường nền RHR/giấc ngủ 30 ngày và biểu đồ Fitness vs. Fatigue 60 ngày (có nút chuyển tuần `WoW` / tháng `MoM`).
2. **MCP Server (`FastMCP`):** Kết nối với Claude Desktop, Cursor hoặc Google Antigravity qua `stdio` / HTTP để AI truy vấn thẳng số liệu SQLite thay vì trả lời chung chung.
3. **Đồng bộ tự động sáng Thứ Hai (`GitHub Actions` -> `Google Drive`):** Đúng `08:15` sáng Thứ Hai hằng tuần (`UTC+7`), workflow cập nhật báo cáo Markdown/JSON của tuần vừa qua lên thư mục Google Drive riêng.

---

## Luồng xử lý 4 bước

```mermaid
flowchart LR
    subgraph B1["1. Thiết bị & Nguồn API"]
        W["Đồng hồ thông minh<br/>(Ngủ • RHR • Cầu lông • Gym • Chạy • Bơi)"] -->|"Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph B2["2. ETL & Làm sạch"]
        CLIENT["IntervalsClient<br/>(Retry • Lọc nhiễu • Chuẩn giờ VN)"]
        DENOISE["Bộ lọc .FIT (Tùy chọn)<br/>(Gộp vòng bơi tách đôi)"]
        DB[("Kho SQLite WAL<br/>UPSERT + Kiểm tra toàn vẹn")]
    end

    subgraph B3["3. Tính toán chỉ số"]
        ANALYZER["BiometricAnalyzer<br/>Readiness (0–100) • WoW & MoM<br/>Mô hình CTL/ATL/TSB • 5 vùng HR"]
    end

    subgraph B4["4. Đầu ra"]
        DASH["Dashboard FastAPI<br/>& GitHub Pages Demo"]
        MCP["FastMCP Server<br/>(Claude / Cursor / Antigravity)"]
        GDRIVE["Google Drive Sync<br/>(08:15 Thứ Hai)"]
    end

    ICU --> CLIENT
    CLIENT -->|"Wellness & Đa môn"| DB
    CLIENT -.->|"Chỉ chạy khi có file bơi .FIT"| DENOISE
    DENOISE -.->|"Cự ly thực sau lọc"| DB
    DB --> ANALYZER
    ANALYZER --> DASH
    DB <--> MCP
    ANALYZER --> GDRIVE
```

1. **Thu thập & chuẩn hóa (`src/intervals_client.py`):** Tải dữ liệu qua `httpx` có cơ chế retry theo `Retry-After` khi mạng lỗi, chuẩn hóa toàn bộ timestamp về múi giờ `Asia/Ho_Chi_Minh` và đổi các giá trị cảm biến bất thường về `None` để không làm gãy cả đợt đồng bộ.
2. **Khử nhiễu & lưu trữ (`src/swim_debugger.py`, `src/storage.py`):** Lưu bằng `UPSERT` vào SQLite (`wellness_daily`, `activities_all`, `swim_sessions`) nên chạy lại không bị trùng bản ghi. Khi có buổi bơi kèm file `.FIT`, module phụ sẽ gộp lại các vòng 25m bị tách đôi; nếu tuần không bơi thì các mục bơi tự động ẩn.
3. **Phân tích (`src/biometric_analyzer.py`):** Tính điểm Readiness (`0–100`), độ lệch Z-score so với nền 30 ngày, biến động `WoW`/`MoM`, 5 vùng nhịp tim, chỉ số đơn điệu Foster và mức tăng nhịp tim nghỉ vào sáng hôm sau mỗi buổi tập nặng/tập muộn.
4. **Phục vụ & xuất báo cáo (`src/dashboard.py`, `src/mcp_server.py`, `src/drive_exporter.py`):** Cung cấp giao diện biểu đồ FastAPI, 5 tool / 2 resource / 2 prompt qua MCP và xuất file Markdown/JSON nguyên tử.

---

## Giải thích nhanh các chỉ số chính

| Chỉ số | Ý nghĩa đơn giản | Cách hệ thống sử dụng |
| :--- | :--- | :--- |
| **Readiness Score (`0–100`)** | Ước lượng mức sẵn sàng hằng ngày (`OPTIMAL`, `NORMAL`, `STRAINED`, `RED_FLAG`). | Tổng hợp nhịp tim nghỉ ban đêm, thời lượng/chất lượng giấc ngủ và tải tích lũy gần đây. |
| **Nhịp tim nghỉ (`RHR`) vs. Nền 30 ngày** | Nhịp tim khi nghỉ ngơi hoàn toàn so với trung bình 30 ngày gần nhất (`±SD`). | Nếu `RHR` tăng bất thường `+3 đến +5 bpm` so với nền 30 ngày, hệ thống đánh dấu cảnh báo căng thẳng/thiếu hồi phục. |
| **CTL / ATL / TSB** *(Banister)* | `CTL`: nền thể lực 42 ngày · `ATL`: độ mỏi 7 ngày · `TSB`: `CTL - ATL`. | Theo dõi trạng thái sung sức (`TSB` `-10` đến `+8`) hoặc nguy cơ quá tải tích lũy (`TSB <= -20`). |
| **ACWR** *(Tỷ lệ tải cấp/mãn tính)* | Tải ngắn hạn 7 ngày (`ATL`) chia cho nền 42 ngày (`CTL`). | Kiểm soát mức tăng khối lượng (`0.8 – 1.3`) và cảnh báo khi tăng tải đột ngột (`> 1.75`). |
| **Phân bổ 5 vùng nhịp tim (`Z1–Z5`)** | Thời gian tập theo cường độ từ nhẹ (`Z1`) đến tối đa (`Z5`). | Gộp mảng 7 vùng của đồng hồ về 5 vùng chuẩn để xem tỷ lệ tập nền nhẹ vs. cường độ cao. |
| **Độ đơn điệu & Sức ép (`Foster`)** | Đo tần suất lặp lại các buổi tập nặng liên tiếp trong tuần. | Cảnh báo khi tập liên tục `>= 4 ngày` tải cao (`>= 28 ICU Load`) không có ngày thả lỏng. |
| **Recovery Lag cá nhân** | Phản ứng của `RHR` và giấc ngủ sáng hôm sau khi bạn tập nặng hoặc tập muộn (`>= 19:00`). | So sánh nhóm ngày sau tập nặng với ngày nghỉ dựa trên chính lịch sử của bạn. |
| **True Swim Distance & SWOLF** *(Tùy chọn)* | Cự ly bơi thực tế và chỉ số hiệu quả sải tay (`giây + số quạt tay` / 25m). | Đọc khung nhị phân `.FIT` để ghép các vòng bị tách nhầm (`MID_POOL_SPLIT_PAIR`); tự ẩn khi không có buổi bơi nào. |

---

## Ghi chú kỹ thuật & kiểm thử

- **An toàn API & log:** Tự xử lý lỗi HTTP tạm thời (`408/429/5xx`), đồng bộ timezone chống lỗi so sánh `naive/aware datetime`, lọc các giá trị vô lý về `None` và ẩn `athlete_id` khỏi log.
- **SQLite `WAL` & tự kiểm tra file:** Các luồng đọc của MCP dùng kết nối `readonly=True` để không đụng khóa ghi. Khi khởi động, hệ thống chạy `PRAGMA quick_check`; nếu phát hiện file `.db` lỗi sẽ tự sao lưu sang `.corrupt.*.bak`, dựng lại schema sạch và chạy `PRAGMA wal_checkpoint(TRUNCATE)`.
- **Ghi file nguyên tử & ghi đè Google Drive:** File nội bộ luôn ghi ra `.tmp` rồi mới đổi tên qua `os.replace()`. Khi đẩy lên Google Drive cá nhân, hệ thống dùng cơ chế cập nhật file có sẵn (`files.update`) để tránh lỗi quota 0-byte của GCP Service Account (`HTTP 403 storageQuotaExceeded`).
- **CI/CD & Kiểm thử tự động:** GitHub Actions chạy bộ quét phát hiện key/email/đường dẫn máy cá nhân, `ruff check src tests` (`0` cảnh báo), **29 test case Pytest (`91%` độ phủ trên `2.647` câu lệnh, ngưỡng CI `>= 90%`)**, kiểm tra chạy thử E2E `--mock` 70 ngày và build Docker đa tầng chạy quyền non-root.

---

## Tích hợp MCP Server (`FastMCP`)

[`src/mcp_server.py`](./src/mcp_server.py) hỗ trợ chạy qua `stdio` (gắn trực tiếp vào Google Antigravity, Claude Desktop, Cursor) hoặc `streamable-http` / `sse` (có xác thực Bearer Token dùng `hmac.compare_digest`). Mỗi phản hồi đều kèm `current_date_vn`, `data_staleness_days` và `sync_recommended` để AI tự biết khi nào dữ liệu cục bộ bị cũ và chủ động đồng bộ trước khi trả lời.

---

## Chạy thử nhanh (không cần API Key)

Chế độ `--mock` tạo sẵn **70 ngày dữ liệu mẫu nhiều môn thể thao** để chạy thử đầy đủ các tính năng ngay trên máy:

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt

# 1. Chạy Ruff và toàn bộ 29 bài test Pytest kèm đo coverage
ruff check src tests
pytest -v --cov=src

# 2. Chạy pipeline 70 ngày với dữ liệu mẫu (xuất Markdown & JSON ra data/exports/)
python -m src.main --mock --dry-run --days 70

# 3. Xuất file HTML Dashboard tĩnh
python -m src.main --export-demo-dashboard docs/index.html

# 4. Mở Web Dashboard tại http://localhost:8000
uvicorn src.dashboard:app --port 8000

# 5. Chạy MCP Server (stdio mặc định hoặc Streamable HTTP tại cổng 8080)
python -m src.mcp_server
```

*(Chi tiết cấu hình `.env`, Docker Compose và danh sách file nằm trong [README.md bản Tiếng Anh](./README.md)).*

---

## Giấy phép

Phát hành theo [MIT License](./LICENSE). Bản quyền (c) 2026 [Nguyễn Đức Duy](https://github.com/duynguyen1012) · [LinkedIn](https://www.linkedin.com/in/ducduynguyen1012).
