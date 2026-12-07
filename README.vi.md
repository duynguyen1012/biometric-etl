<div align="center">

# Hệ Thống Đường Ống Dữ Liệu Sinh Trắc Học & Đa Môn (`biometric-etl`)

**Đường Ống ETL Python 3.11+ Đồng Bộ Dữ Liệu Sức Khỏe & Tập Luyện Vào Kho SQLite WAL (4 Bảng), Tự Khôi Phục DB Hỏng, Trực Quan Hóa Qua FastAPI + Chart.js Và Cổng FastMCP Server Cho Trợ Lý AI**

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Pytest Coverage](https://img.shields.io/badge/Pytest-30%2F30_PASS_%7C_92%25_Coverage-2ea043?logo=pytest&logoColor=white)](./tests/)
[![CI Coverage Gate](https://img.shields.io/badge/CI_Gate-%3E%3D_90%25_Required-0ea5e9?logo=githubactions&logoColor=white)](./.github/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

<p>
  <a href="https://duynguyen1012.github.io/biometric-etl/"><img src="https://img.shields.io/badge/📊_Mở_Dashboard_Demo-70_Ngày_Dữ_Liệu-2563EB?style=for-the-badge" alt="Live Dashboard" /></a>
  <a href="https://duynguyen1012.github.io/biometric-etl/api.html"><img src="https://img.shields.io/badge/⚡_OpenAPI_Docs-Swagger_UI-0284C7?style=for-the-badge" alt="OpenAPI Swagger UI" /></a>
  <a href="./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md"><img src="https://img.shields.io/badge/📐_ERD_%26_QA_Spec-7_FR_•_4_NFR_•_Sequence_•_RTM-0F172A?style=for-the-badge" alt="ERD & QA Spec" /></a>
  <a href="./tests/"><img src="https://img.shields.io/badge/🧪_Bộ_Test_Pytest-30_Test_Cases-059669?style=for-the-badge" alt="Bộ Test Pytest" /></a>
  <a href="./.github/workflows/ci.yml"><img src="https://img.shields.io/badge/🛡️_Secret_%26_PII_Guard-0_Vi_Phạm-7C3AED?style=for-the-badge" alt="CI Secret Guard" /></a>
</p>

<p>
  <strong>Ngôn ngữ:</strong> <a href="./README.md"><strong>English</strong></a> · <a href="./README.vi.md"><strong>Tiếng Việt</strong></a>
</p>

</div>

---

## Tóm Tắt Nhanh Bằng Chứng Kỹ Thuật & Kiểm Thử (30 Giây)

| Lớp kiểm chứng | Kết quả đo thực tế | Phạm vi kiểm soát trên CI | File mã nguồn / Tài liệu |
| :--- | :--- | :--- | :--- |
| **Bộ test tự động Pytest** | **`29 / 29 PASS`** (`91%` Coverage) | Kiểm tra `2.646` câu lệnh trên `11` module kèm cổng chặn CI `--cov-fail-under=90` | [`tests/`](./tests/) · [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) |
| **Phân tích tĩnh & Quét rò rỉ PII** | **`0` Cảnh báo · `0` Rò rỉ** | `ruff check src tests` + job `secret-guard` chặn commit `.env`, `.db`, private key, API token, email cá nhân & đường dẫn máy trạm | [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) |
| **Kho dữ liệu SQLite `WAL`** | **`4` Bảng quan hệ (`UPSERT`)** | `wellness_daily`, `activities_all`, `swim_sessions`, `swim_laps` (`ON DELETE CASCADE`), tách luồng đọc `readonly=True` & tự khôi phục qua `PRAGMA quick_check` | [`src/storage.py`](./src/storage.py) · [`SYSTEM_SPEC_AND_QA_STRATEGY.md`](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md) |
| **Luồng E2E dữ liệu giả lập** | **`70` Ngày đa môn thể thao** | Chạy kiểm tra khói `--mock --dry-run --days 70` không cần API key, xác nhận xuất nguyên tử Markdown/JSON & HTML tĩnh | [`src/main.py`](./src/main.py) |
| **Cổng AI `FastMCP Server`** | **`5` Tools · `2` Resources · `2` Prompts** | Kiểm thử qua client nội bộ, tiến trình con JSON-RPC `stdio` và xác thực Bearer Token (`hmac.compare_digest`) | [`src/mcp_server.py`](./src/mcp_server.py) · [`tests/test_mcp_and_dashboard.py`](./tests/test_mcp_and_dashboard.py) |
| **Đặc tả Kiến trúc & Dữ liệu** | **`7` FR · `4` NFR · `ERD` · `RTM`** | Quy định ngưỡng lọc nhiễu cảm biến bằng **Pydantic v2**, Sequence Diagram và ma trận truy vết test `RTM` | [`docs/SYSTEM_SPEC_AND_QA_STRATEGY.md`](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md) |

---

## Security, Privacy & Reliability Proof (Bảo Mật, Quyền Riêng Tư & Độ Tin Cậy)

### 1. Quét rò rỉ PII / API Key tự động & Ẩn định danh trên Log

- **Cổng chặn trên CI (`.github/workflows/ci.yml`):** Quét toàn bộ `git ls-files` trước khi chạy test; đánh trượt build ngay lập tức nếu phát hiện file `.env`, `.db`/`.sqlite`, khóa bí mật, token (`ghp_*`, `AIza*`), email cá nhân hoặc đường dẫn thư mục người dùng trên máy cục bộ.
- **Bảo vệ lúc chạy (`src/config.py` & `src/intervals_client.py`):** Bọc khóa API trong `SecretStr` của Pydantic, so khớp Bearer Token chống timing-attack bằng `hmac.compare_digest`, kiểm thử chống XSS trên báo cáo xuất HTML (`test_dashboard_html_xss_and_filter_attribute_safety`) và tự động xóa `athlete_id` khỏi mọi thông báo lỗi/log:

```python
def _redact_url(self, url: str) -> str:
    """Redact personal athlete ID from logged or raised endpoint paths."""
    if self.athlete_id and self.athlete_id in url:
        return url.replace(self.athlete_id, "<athlete>")
    return url
```

### 2. Xử lý lỗi mạng HTTP `408 / 429 / 5xx` với Exponential Backoff & Trần `Retry-After`

- **Cơ chế chịu lỗi (`src/intervals_client.py` & `src/drive_exporter.py`):** Tự động thử lại có giãn cách mũ kèm nhiễu ngẫu nhiên (jitter) khi gặp mã lỗi tạm thời, đồng thời giới hạn trần `MAX_RETRY_AFTER_SEC = 30.0` giây để tránh treo tiến trình đồng bộ:

```python
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SEC = 30.0

@staticmethod
def _compute_retry_delay(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            parsed = float(retry_after.strip())
            if parsed >= 0:
                return min(parsed, MAX_RETRY_AFTER_SEC)
        except ValueError:
            pass
    return (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
```

### 3. Tự phát hiện & phục hồi DB hỏng (`PRAGMA quick_check`) + `UPSERT` chống trùng lặp

- **Tự chữa lành kho dữ liệu (`src/storage.py`):** Khi file SQLite bị hỏng header hoặc lỗi ghi đĩa, `verify_or_recover_db()` phát hiện qua `PRAGMA quick_check;`, cô lập file lỗi sang `.corrupt.<UTC_TIMESTAMP>.bak`, dọn sạch `-wal`/`-shm` cũ và khởi tạo lại lược đồ WAL mới.
- **Đồng bộ bất biến (`UPSERT`):** Chạy đồng bộ lặp lại nhiều lần trên cùng cửa sổ 70 ngày luôn cập nhật đúng bản ghi gốc (`ON CONFLICT DO UPDATE`), không sinh dữ liệu trùng (`test_sqlite_activities_all_upsert_idempotency_and_drive_overwrite`):

```python
def test_sqlite_corruption_self_healing_and_swim_metadata_sync(tmp_path: Path) -> None:
    corrupt_db = tmp_path / "corrupt_cache.db"
    corrupt_db.write_bytes(b"CORRUPTED_NON_SQLITE_BINARY_GARBAGE_HEADER_12345")

    storage = BiometricStorage(corrupt_db)
    assert storage.verify_or_recover_db() is True
    backups = list(tmp_path.glob("corrupt_cache.db.corrupt.*.bak"))
    assert len(backups) == 1
```

---

## Hình Ảnh Thực Tế: Dashboard, Sơ Đồ ERD 4 Bảng, Log Pytest & JSON FastMCP

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/dashboard-preview.jpg" alt="Giao diện Dashboard Biometric & Multi-Sport Analytics" width="100%" />
  </a>
</p>

<p align="center">
  <img src="./docs/screenshots/sqlite-erd-4tables.png" alt="Lược đồ quan hệ 4 bảng SQLite WAL" width="100%" />
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">Ruff + Pytest Coverage Gate (29/29 PASS · 91%)</h4>
      <img src="./docs/screenshots/pytest-coverage-gate.png" alt="Kết quả chạy thật Pytest đạt 91% coverage trên 2646 câu lệnh" width="100%" />
    </td>
    <td width="50%" valign="top">
      <h4 align="center">Phản hồi JSON thực tế từ FastMCP Server</h4>
      <img src="./docs/screenshots/fastmcp-json-response.png" alt="Kết quả JSON khi gọi tool get_recovery_and_wellness_summary" width="100%" />
    </td>
  </tr>
</table>

---

## Kiến Trúc Luồng Xử Lý & Chạy Thử Nhanh (Không Cần API Key)

<p align="center">
  <img src="./docs/assets/hero-overview.svg" alt="Sơ đồ tổng quan hệ thống biometric-etl" width="100%" />
</p>

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS: source .venv/bin/activate
pip install -r requirements.txt

# 1. Kiểm tra lint & chạy 29 bài test Pytest kèm cổng coverage >= 90%
ruff check src tests
pytest -v --cov=src --cov-report=term-missing --cov-fail-under=90

# 2. Chạy luồng ETL giả lập 70 ngày dữ liệu đa môn
python -m src.main --mock --dry-run --days 70

# 3. Khởi động FastAPI Dashboard (http://localhost:8000) hoặc FastMCP Server
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000
python -m src.mcp_server --transport streamable-http --port 8080
```

---

## Giấy Phép

Phát hành theo [MIT License](./LICENSE). Bản quyền (c) 2026 **Nguyễn Đức Duy** ([@duynguyen1012](https://github.com/duynguyen1012) · [LinkedIn](https://www.linkedin.com/in/ducduynguyen1012)).
