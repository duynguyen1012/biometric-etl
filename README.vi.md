<div align="center">

# Ứng Dụng Tổng Hợp & Phân Tích Dữ Liệu Sức Khỏe (`biometric-etl`)

**Ứng Dụng Python & FastAPI Chạy Định Kỳ Đồng Bộ Dữ Liệu Từ Đồng Hồ Thông Minh Vào SQLite, Lọc Nhiễu Cảm Biến, Hiển Thị Biểu Đồ Trực Quan Và Hỗ Trợ Truy Vấn JSON**

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Web_API-FastAPI_%26_Swagger-009688?logo=fastapi&logoColor=white)](https://duynguyen1012.github.io/biometric-etl/api.html)
[![Docker](https://img.shields.io/badge/Container-Docker-2496ED?logo=docker&logoColor=white)](./Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

<p>
  <a href="https://duynguyen1012.github.io/biometric-etl/"><img src="https://img.shields.io/badge/📊_Mở_Dashboard_Demo-70_Ngày_Dữ_Liệu-2563EB?style=for-the-badge" alt="Live Dashboard" /></a>
  <a href="https://duynguyen1012.github.io/biometric-etl/api.html"><img src="https://img.shields.io/badge/⚡_Tài_Liệu_API-Swagger_UI-0284C7?style=for-the-badge" alt="Swagger API Docs" /></a>
  <a href="./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md"><img src="https://img.shields.io/badge/📐_Tài_Liệu_Thiết_Kế-Sơ_Đồ_Bảng_%26_Kiến_Trúc-0F172A?style=for-the-badge" alt="Tài liệu thiết kế" /></a>
  <a href="./tests/"><img src="https://img.shields.io/badge/🧪_Kiểm_Thử_Tự_Động-Bộ_Test_Pytest-059669?style=for-the-badge" alt="Bộ Test Pytest" /></a>
</p>

<p>
  <strong>Ngôn ngữ:</strong> <a href="./README.md"><strong>English</strong></a> · <a href="./README.vi.md"><strong>Tiếng Việt</strong></a>
</p>

</div>

---

## Giới Thiệu Dự Án

`biometric-etl` là dự án Backend cá nhân xây dựng bằng **Python & FastAPI** để giải quyết nhu cầu thực tế: tự động kéo dữ liệu sức khỏe hằng ngày (thời lượng ngủ, nhịp tim lúc nghỉ) và lịch sử tập luyện (cầu lông, gym, chạy bộ, bơi) từ đồng hồ thông minh qua **REST API**, loại bỏ các số liệu đo nhiễu bất thường, lưu trữ vào **SQLite** và hiển thị biểu đồ theo dõi điểm thể trạng cùng xu hướng vận động 60 ngày.

### Các phần chính trong hệ thống

| Thành phần | Cách triển khai thực tế | Mã nguồn |
| :--- | :--- | :--- |
| **Đồng bộ & Lưu trữ SQLite** | Gọi REST API lấy dữ liệu (gồm cả tên thiết bị, tốc độ TB, độ cao leo, cadence, HRR 1 phút) về cơ sở dữ liệu **SQLite gồm 4 bảng liên kết** (`wellness_daily`, `activities_all`, `swim_sessions`, `swim_laps`), tự cập nhật bản ghi trùng ngày/mã buổi tập để không bị lưu lặp khi chạy lại. | [`src/intervals_client.py`](./src/intervals_client.py) · [`src/storage.py`](./src/storage.py) |
| **Lọc nhiễu & Cảnh báo bất thường** | Kiểm tra lỗi dữ liệu trước khi lưu, lọc đoạn ngủ thiếu (`< 2.5h` không có điểm ngủ), cảnh báo ngoại lai RHR đơn lẻ (`> +8 bpm`) và sụt giảm HRV đột ngột (`<= -20%`) theo **mức tham chiếu 30 ngày (`IQR`)**, tích hợp `Stress` vào điểm sẵn sàng (`0–100`), đồng thời gắn cờ buổi tập chọn sai chế độ (`HIIT` nhịp tim thấp), quên tắt đồng hồ hoặc ghi trùng khung giờ. | [`src/models.py`](./src/models.py) · [`src/biometric_analyzer.py`](./src/biometric_analyzer.py) |
| **Web Dashboard & Tài liệu API** | Cung cấp trang biểu đồ **FastAPI + Chart.js** kèm thanh trạng thái chất lượng dữ liệu, biểu đồ **HRV & Stress** tự động hiển thị khi có dữ liệu, các endpoint `/api/dashboard` & `/api/anomalies` (**Swagger** `v3.6.0`) và FastMCP API trả dữ liệu JSON kèm độ phủ lịch sử (`data_coverage`). | [`src/dashboard.py`](./src/dashboard.py) · [`src/mcp_server.py`](./src/mcp_server.py) |
| **Độ ổn định, Google Drive & Kiểm thử** | Tự động thử lại khi mạng chập chờn, đồng bộ toàn bộ lịch sử SQLite lên Google Drive kèm xác minh **`MD5 checksum`**, ẩn mã người dùng khỏi log, cấu hình **GitHub Actions** ngăn đẩy nhầm khóa API và chạy bộ kiểm thử **Pytest** (kèm chế độ 70 ngày dữ liệu mẫu). | [`src/drive_exporter.py`](./src/drive_exporter.py) · [`tests/`](./tests/) |

---

## Hình Ảnh Giao Diện & Sơ Đồ Cơ Sở Dữ Liệu

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/dashboard-preview.jpg" alt="Giao diện Dashboard Biometric & Multi-Sport Analytics" width="100%" />
  </a>
</p>

<p align="center">
  <img src="./docs/screenshots/sqlite-erd-4tables.png" alt="Sơ đồ 4 bảng dữ liệu SQLite" width="100%" />
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">Chạy kiểm thử tự động với Ruff &amp; Pytest</h4>
      <img src="./docs/screenshots/pytest-coverage-gate.png" alt="Kết quả chạy kiểm thử tự động Pytest" width="100%" />
    </td>
    <td width="50%" valign="top">
      <h4 align="center">Phản hồi JSON từ API tích hợp dữ liệu</h4>
      <img src="./docs/screenshots/fastmcp-json-response.png" alt="Kết quả JSON khi truy vấn tóm tắt thể trạng" width="100%" />
    </td>
  </tr>
</table>

---

## Kiến Trúc Tổng Quan & Hướng Dẫn Chạy Thử (Không Cần API Key)

<p align="center">
  <img src="./docs/assets/hero-overview.svg" alt="Sơ đồ luồng dữ liệu tổng quan biometric-etl" width="100%" />
</p>

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS: source .venv/bin/activate
pip install -r requirements.txt

# 1. Kiểm tra mã nguồn & chạy bộ test tự động Pytest
ruff check src tests
pytest -v

# 2. Chạy thử với 70 ngày dữ liệu mẫu (không cần khóa API thiết bị thật)
python -m src.main --mock --dry-run --days 70

# 3. Mở trang biểu đồ FastAPI tại http://localhost:8000 (Swagger UI tại /docs)
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000
```

> **Bổ sung dữ liệu sâu từ Huawei Health v17 (`HRV`, `SpO2`, `Deep/REM/Light sleep`, `Stress`):** Chạy `python -m src.main --import-huawei-zip <file.zip-hoac-thu-muc-da-giai-nen>` hoặc thả gói `.zip` không mã hóa vào `data/huawei_inbox/`. Parser đọc đúng schema thật Huawei v17 (`500044`, `700013`, `type=9` tách ngủ trưa, `400021`, `500026`, `500024`), tự bỏ qua an toàn file ZIP mã hóa AES, và hợp nhất SQL `COALESCE`/`CASE` để giữ vĩnh viễn chỉ số sâu lẫn tổng ngủ đêm sạch khi sync Intervals.icu hằng ngày.

---

## Giấy Phép

Phát hành theo [MIT License](./LICENSE). Thực hiện bởi **Nguyễn Đức Duy** (*Thực tập sinh Phát triển Ứng dụng / Application Development Intern* · [@duynguyen1012](https://github.com/duynguyen1012) · [LinkedIn](https://www.linkedin.com/in/ducduynguyen1012)).
