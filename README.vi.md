# Hệ Thống ETL Phân Tích Sinh Trắc Học & Tập Luyện Đa Môn (Biometric & Multi-Sport ETL Platform)

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-0284C7?logo=githubpages&logoColor=white)](https://duynguyen1012.github.io/biometric-etl/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Interactive%20Dashboard-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![FastMCP](https://img.shields.io/badge/MCP%20Server-5%20Tools%20%7C%202%20Resources%20%7C%202%20Prompts-6366F1)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

🌐 **Ngôn ngữ:** **[English](./README.md)** | **Tiếng Việt**  
📐 **Tài liệu BA & QA Chuyên sâu:** **[Đặc tả Hệ thống, Sơ đồ CSDL (ERD), Sequence Diagram & Ma trận Truy xuất Test (RTM)](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md)**

> 🚀 **Trải nghiệm trực tiếp Web Dashboard ngay trên trình duyệt (không cần cài đặt, chạy trên dữ liệu mẫu ẩn danh 70 ngày):**
> 👉 **[https://duynguyen1012.github.io/biometric-etl/](https://duynguyen1012.github.io/biometric-etl/)**

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/hero-overview.svg" alt="Tổng quan Hệ thống Phân tích Sinh trắc học & Đa môn" width="100%" />
  </a>
</p>

---

## 📖 Giới Thiệu Dự Án — Bài Toán Thực Tế & Giải Pháp

Hàng ngày, các dòng đồng hồ thông minh (Huawei Watch, Garmin, Apple Watch, Coros...) thu thập rất nhiều dữ liệu sức khỏe quý giá của người đeo: **Nhịp tim lúc nghỉ (Resting HR), Giấc ngủ ban đêm, Số bước chân, cùng lịch sử chơi Cầu lông, tập Gym/Kháng lực, Chạy bộ, Đạp xe, HIIT hay Bơi lội**. Tuy nhiên, người dùng thực tế luôn vấp phải **3 rào cản lớn**:

1. **Dữ liệu bị "nhốt" rời rạc trên điện thoại:** Rất khó nhìn ra bức tranh tổng thể giữa các môn thể thao khác nhau theo **Tuần này vs. Tuần trước (`WoW`)** hay **Tháng này vs. Tháng trước (`MoM`)**.
2. **Sai số từ cảm biến vật lý:** Đồng hồ đôi khi vọt nhịp tim ảo hoặc đếm nhầm vòng bơi trong hồ 25m (khi đổi nhịp giữa bể, gia tốc kế tưởng đã chạm tường nên tách 1 vòng thật thành 2 vòng ngắn, làm sai lệch hoàn toàn tốc độ và quãng đường).
3. **Trợ lý AI "mù" dữ liệu thực tế:** Khi bạn hỏi ChatGPT/Claude/Gemini *"Tối qua đánh cầu muộn, sáng nay cơ thể tôi đã hồi phục đủ để tập nặng tiếp chưa?"*, AI chỉ có thể trả lời chung chung vì không truy cập được lịch sử sinh trắc học thật của bạn.

**`biometric-etl` giải quyết trọn vẹn bài toán đó từ đầu đến cuối.** Đây là một nền tảng **Data Engineering & AI Analytics viết bằng Python 3.11+** tự động thu thập, làm sạch sai số, lưu trữ vào kho dữ liệu **SQLite**, tính toán điểm sẵn sàng sinh lý và phục vụ bạn qua **3 kênh trực tiếp**:

| Kênh sử dụng | Giá trị mang lại cho người dùng hàng ngày |
| :--- | :--- |
| **1. Web Dashboard tương tác** (`FastAPI` + `Chart.js`) | Theo dõi trực quan **Đồng hồ Điểm Sẵn Sàng (`0–100`)**, **Tỷ trọng tải tập đa môn**, **Thanh phân vùng 5 vùng nhịp tim (`Z1–Z5`)**, **Đường nền RHR & Giấc ngủ 30 ngày**, cùng **Đường cong Thể lực vs. Mệt mỏi 60 ngày**. |
| **2. Hỏi đáp trực tiếp với AI qua MCP** (`FastMCP` Server) | Cắm thẳng vào **Claude Desktop, Cursor hoặc Google Antigravity** để hỏi chuyện bằng tiếng Việt tự nhiên; AI sẽ tự động gọi công cụ đọc số liệu thật từ SQLite để tư vấn lịch tập & giấc ngủ chính xác. |
| **3. Báo cáo tự động sáng Thứ Hai** (`GitHub Actions` → `Google Drive`) | Đúng **`08:15` sáng Thứ Hai hàng tuần (giờ Việt Nam `UTC+7`)**, hệ thống tự động gom trọn giấc ngủ và khối lượng tập cả tuần, xuất báo cáo chuẩn hóa lên Google Drive riêng tư để **Gemini Spark** lập bản tin sức khỏe đầu tuần. |

---

## 🔄 Hệ Thống Hoạt Động Như Thế Nào? (Quy Trình 4 Bước)

```mermaid
flowchart LR
    subgraph B1["1. Thiết bị đeo & Đồng bộ"]
        W["Đồng hồ thông minh<br/>(Ngủ • RHR • Cầu lông • Gym • Chạy • Bơi)"] -->|"Health Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph B2["2. Thu thập, Khử nhiễu & Lưu trữ"]
        CLIENT["IntervalsClient<br/>(Tự động Retry • Lọc nhiễu • Chuẩn múi giờ VN)"]
        DENOISE["Bộ khử nhiễu .FIT (Tùy chọn)<br/>(Gộp vòng bơi bị tách đôi)"]
        DB[("Kho dữ liệu SQLite (WAL)<br/>Chống trùng lặp + Tự phục hồi")]
    end

    subgraph B3["3. Bộ máy Phân tích Sinh lý"]
        ANALYZER["BiometricAnalyzer<br/>Điểm sẵn sàng (0–100) • WoW & MoM<br/>Mô hình CTL/ATL/TSB • 5 vùng nhịp tim"]
    end

    subgraph B4["4. Giao diện & Trợ lý AI"]
        DASH["Web Dashboard FastAPI<br/>& Bản Demo GitHub Pages"]
        MCP["FastMCP Server<br/>(Claude / Cursor / Antigravity)"]
        GDRIVE["Đồng bộ Google Drive<br/>(08:15 Thứ Hai → Gemini Spark)"]
    end

    ICU --> CLIENT
    CLIENT -->|"Wellness & Đa môn"| DB
    CLIENT -.->|"Chỉ kích hoạt khi có bơi hồ"| DENOISE
    DENOISE -.->|"Cự ly thực đã làm sạch"| DB
    DB --> ANALYZER
    ANALYZER --> DASH
    DB <--> MCP
    ANALYZER --> GDRIVE
```

1. **Bước 1 — Thu thập bền bỉ (`src/intervals_client.py`):** Tải chỉ số sức khỏe hàng ngày và toàn bộ hoạt động thể thao từ Intervals.icu. Tự động thử lại khi mạng chập chờn (`Exponential Backoff + Jitter`), chuẩn hóa toàn bộ thời gian về múi giờ Việt Nam (`Asia/Ho_Chi_Minh`) và loại bỏ các điểm nhiễu vượt ngưỡng sinh lý mà không làm gián đoạn tiến trình.
2. **Bước 2 — Khử nhiễu & Lưu trữ chống trùng lặp (`src/swim_debugger.py`, `src/storage.py`):** Ghi nhận dữ liệu vào SQLite theo cơ chế `UPSERT` (chạy lại nhiều lần không bao giờ bị nhân đôi dữ liệu). Nếu có buổi bơi hồ, hệ thống đọc thẳng file nhị phân `.FIT` để lọc vòng ảo; nếu không đi bơi, toàn bộ mục bơi lội tự động ẩn gọn gàng.
3. **Bước 3 — Phân tích Khoa học Thể thao (`src/biometric_analyzer.py`):** Chấm **Điểm sẵn sàng phục hồi (`0–100`)**, đối chiếu xu hướng tuần (`WoW`), tháng (`MoM` — tự động bung báo cáo toàn tháng vào Thứ Hai đầu tiên mỗi tháng), độ lệch chuẩn 30 ngày và phản ứng nhịp tim sáng hôm sau của riêng cơ thể bạn.
4. **Bước 4 — Hiển thị & Tự động hóa (`src/dashboard.py`, `src/mcp_server.py`, `src/drive_exporter.py`):** Cung cấp API cho Web Dashboard, mở cổng giao tiếp chuẩn **Model Context Protocol (MCP)** cho AI Agent, và ghi đè báo cáo định kỳ lên Google Drive.

---

## 📊 Giải Thích Dễ Hiểu Các Chỉ Số Trong Hệ Thống

Ngay cả khi bạn chưa từng đọc tài liệu khoa học thể thao, bảng dưới đây giúp bạn hiểu ngay ý nghĩa thực tế của từng con số:

| Tên chỉ số | Hiểu đơn giản là gì? | Hệ thống dùng chỉ số này để làm gì? |
| :--- | :--- | :--- |
| **Điểm Sẵn Sàng (`Readiness 0–100`)** | "Vạch pin cơ thể" mỗi sáng (`OPTIMAL`, `NORMAL`, `STRAINED`, `RED_FLAG`). | Tổng hợp nhịp tim nghỉ, giấc ngủ và độ mỏi cơ để khuyên hôm nay nên bung sức tập nặng hay tập nhẹ hồi phục. |
| **Nhịp tim nghỉ (`RHR`) vs. Nền 30 ngày** | Số nhịp đập/phút khi nằm nghỉ hoàn toàn — tấm gương phản ánh sự mệt mỏi thần kinh, thiếu ngủ hoặc sắp ốm. | So sánh trung bình 7 ngày với nền chuẩn 30 ngày của chính bạn. Nếu `RHR` tăng vọt `+3 đến +5 bpm`, hệ thống lập tức bật cờ cảnh báo quá tải. |
| **CTL / ATL / TSB** *(Mô hình Banister)* | • **CTL (Fitness):** Nền thể lực tích lũy 42 ngày.<br>• **ATL (Fatigue):** Độ mệt mỏi cấp tính 7 ngày qua.<br>• **TSB (Form = CTL − ATL):** Độ sung sức hiện tại. | Cho biết bạn đang tiến bộ bền vững (`TSB` từ `-10` đến `+8`) hay đang vắt kiệt sức quá mức (`TSB ≤ -20`). |
| **ACWR** *(Tỷ lệ tải cấp tính / mãn tính)* | Lấy độ mệt 7 ngày (`ATL`) chia cho nền thể lực 42 ngày (`CTL`). | Giữ tốc độ tăng khối lượng tập trong vùng an toàn (`0.8 – 1.3`) và cảnh báo nguy cơ chấn thương khi tăng tải đột ngột (`> 1.75`). |
| **Phân vùng Nhịp tim 5-Zones (`Z1–Z5`)** | Thời gian tim đập ở vùng Hồi phục (`Z1`), Đốt mỡ/Bền nền (`Z2`), Tempo (`Z3`), Ngưỡng (`Z4`) và Tối đa (`Z5`). | Kiểm tra xem lịch tập của bạn có đủ nền tảng tim mạch nhẹ nhàng (`Z1–Z2`) hay đang bị dồn quá nhiều vào vùng cường độ cực hạn (`Z4–Z5`). |
| **Độ đơn điệu & Sức ép tuần (`Foster`)** | Đo mức độ lặp đi lặp lại các ngày tập nặng liên tiếp không có ngày nghỉ xen kẽ. | Cảnh báo khi bạn cày liên tục `≥ 4 ngày` tải cao sát nhau dễ gây kiệt sức tích lũy. |
| **Độ trễ Phục hồi Cá nhân (`Recovery Lag`)** | Mức tăng nhịp tim nghỉ sáng hôm sau của *riêng bạn* sau một ngày tập nặng hoặc tập tối muộn (`≥ 19:00`). | Bắt cặp lịch sử ngày tập nặng vs. ngày nghỉ để đo chính xác cơ thể bạn nhạy cảm thế nào với việc đánh cầu/tập muộn. |
| **True Swim Distance & SWOLF** *(Tùy chọn)* | Cự ly bơi thật sau lọc nhiễu và điểm hiệu suất sải tay (`giây + số quạt tay` cho mỗi 25m, càng thấp càng lướt). | Đọc file gốc `.FIT` để gộp các cặp vòng bị đồng hồ cắt đôi giữa bể (`MID_POOL_SPLIT_PAIR`); tự động ẩn hoàn toàn nếu tuần đó không bơi. |

---

## ⚙️ Điểm Nhấn Kỹ Thuật Thực Chiến (Dành Cho Kỹ Sư & Nhà Tuyển Dụng)

Dự án được thiết kế và vận hành hàng ngày theo tiêu chuẩn hệ thống Production:

- **Chống sập tiến trình & Bảo vệ quyền riêng tư tuyệt đối:** Bắt trọn các mã lỗi mạng tạm thời (`408/429/5xx`), chuẩn hóa thời gian chống xung đột `naive/aware datetime`, tự động lọc bỏ giá trị cảm biến lỗi đơn lẻ thay vì làm gãy cả chu kỳ đồng bộ 70 ngày, đồng thời ẩn `athlete_id` và tắt log URL nhạy cảm trên CI công khai.
- **SQLite `WAL` Đọc Song Song Không Khóa & Tự Phục Hồi (`Self-Healing`):** Tách luồng kết nối `readonly=True` cho các truy vấn đọc để AI gọi nhiều công cụ MCP cùng lúc không bao giờ nghẽn `SQLITE_BUSY`. Tự chạy `PRAGMA quick_check` để cách ly file `.db` hỏng (nếu có sự cố mất điện/lỗi cache) sang `.corrupt.*.bak` và tự dựng lại DB sạch kèm `PRAGMA wal_checkpoint(TRUNCATE)`.
- **Vượt giới hạn Quota 0-Byte của Google Drive Service Account & Ghi File Nguyên Tử:** Sử dụng cơ chế ghi đè file cố định (`files.update`) kết hợp retry lũy thừa & socket timeout `30s`. Mọi file xuất cục bộ (`.md`, `.json`, `.html`) đều ghi qua file tạm `.tmp` rồi hoán đổi nguyên tử bằng `os.replace()`.
- **Cache `.FIT` Tăng Trưởng Thông Minh:** Chỉ tải file nhị phân `.FIT` cho buổi bơi mới (`O(1)` tra cứu SQLite), đồng thời tự động lan truyền điểm tải `ICU Load` mới hoặc tên buổi tập mới sang các bản ghi bơi đã cache khi người dùng hiệu chuẩn lại vùng nhịp tim.
- **Kiểm thử & CI/CD Khép Kín:** Tích hợp chốt chặn quét rò rỉ khóa bí mật/email/đường dẫn cá nhân (`Secret & PII Guard`), kiểm tra tĩnh `ruff` (`0` lỗi), **26 bài kiểm thử tự động `pytest` (độ phủ `87%`)**, và đóng gói Docker đa tầng chạy dưới quyền non-root (`appuser`).

---

## 🤖 Trò Chuyện Trực Tiếp Với Dữ Liệu Qua AI (FastMCP Server)

Sau khi kết nối [`src/mcp_server.py`](./src/mcp_server.py) vào **Google Antigravity, Claude Desktop hoặc Cursor**, bạn có thể gõ câu hỏi tự nhiên hàng ngày như:

- *"Kiểm tra giúp mình điểm sẵn sàng hôm nay, tối qua đánh cầu về muộn nhịp tim nghỉ sáng nay có bị vọt lên không?"*
- *"So sánh khối lượng tập, lượng calo và cường độ nhịp tim giữa Cầu lông, Gym và Chạy bộ trong 30 ngày qua."*
- *"Đồng bộ dữ liệu 14 ngày mới nhất từ Intervals.icu rồi gợi ý lịch tập tuần tới giúp mình."*

*(Cơ chế tự nhận biết độ trễ: Mỗi phản hồi MCP đều đính kèm `current_date_vn`, `data_staleness_days` và cờ `sync_recommended`, giúp AI tự phát hiện khi DB máy trạm chưa cập nhật ngày hôm nay để chủ động gọi `trigger_data_sync` trước khi trả lời!)*

---

## 🚀 Chạy Thử Trong 30 Giây (Không Cần Tài Khoản Hay API Key)

Dự án tích hợp sẵn bộ sinh dữ liệu mẫu đa môn 70 ngày (`--mock`) để bất kỳ ai cũng có thể kiểm nghiệm toàn bộ tính năng ngay lập tức:

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Trên Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Trên Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt

# 1. Chạy kiểm tra chất lượng code (Ruff) & 26 bài test tự động (Pytest)
ruff check src tests
pytest -v --cov=src

# 2. Chạy toàn bộ pipeline 70 ngày với dữ liệu mẫu (xuất báo cáo ra data/exports/)
python -m src.main --mock --dry-run --days 70

# 3. Xuất file HTML Dashboard độc lập
python -m src.main --export-demo-dashboard docs/index.html

# 4. Mở Web Dashboard trực tiếp tại http://localhost:8000
uvicorn src.dashboard:app --port 8000

# 5. Khởi chạy MCP Server (chế độ stdio mặc định hoặc HTTP tại cổng 8080)
python -m src.mcp_server
```

*(Xem hướng dẫn chi tiết biến môi trường `.env`, cấu hình Docker Compose và sơ đồ thư mục tại [README.md bản Tiếng Anh](./README.md)).*

---

## 📄 Giấy Phép (License)

Phát hành theo giấy phép [MIT License](./LICENSE). Bản quyền (c) 2026 Nguyễn Đức Duy.
