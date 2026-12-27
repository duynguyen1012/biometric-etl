<div align="center">

# Personal Biometric & Multi-Sport Data Pipeline (`biometric-etl`)

**Scheduled Python & FastAPI Application for Syncing Wearable Health Data into SQLite, Filtering Sensor Noise, Visualizing Trends, and Serving JSON Queries**

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Web_API-FastAPI_%26_Swagger-009688?logo=fastapi&logoColor=white)](https://duynguyen1012.github.io/biometric-etl/api.html)
[![Docker](https://img.shields.io/badge/Container-Docker-2496ED?logo=docker&logoColor=white)](./Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

<p>
  <a href="https://duynguyen1012.github.io/biometric-etl/"><img src="https://img.shields.io/badge/📊_Live_Dashboard-70--Day_Demo-2563EB?style=for-the-badge" alt="Live Dashboard" /></a>
  <a href="https://duynguyen1012.github.io/biometric-etl/api.html"><img src="https://img.shields.io/badge/⚡_API_Docs-Swagger_UI-0284C7?style=for-the-badge" alt="Swagger API Docs" /></a>
  <a href="./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md"><img src="https://img.shields.io/badge/📐_Design_Docs-Schema_%26_Architecture-0F172A?style=for-the-badge" alt="Design Docs" /></a>
  <a href="./tests/"><img src="https://img.shields.io/badge/🧪_Automated_Tests-Pytest_Suite-059669?style=for-the-badge" alt="Pytest Suite" /></a>
</p>

<p>
  <strong>Language:</strong> <a href="./README.md"><strong>English</strong></a> · <a href="./README.vi.md"><strong>Tiếng Việt</strong></a>
</p>

</div>

---

## Project Overview

`biometric-etl` is a personal **Python & FastAPI** backend project built to solve a practical everyday problem: automatically pulling health metrics (sleep duration, resting heart rate) and multi-sport workout logs (badminton, gym, running, swimming) from a smartwatch via **REST API**, cleaning out noisy sensor readings, storing records safely in **SQLite**, and presenting clear daily recovery & 60-day workload charts.

### Key Capabilities

| Area | How It Is Built | Main Modules |
| :--- | :--- | :--- |
| **Data Sync & SQLite Storage** | Pulls wearable records over REST API (including device name, speed, elevation, cadence, and 1-min heart rate recovery) into a **4-table relational SQLite** database (`wellness_daily`, `activities_all`, `swim_sessions`, `swim_laps`), updating existing records by date/activity ID to avoid duplicate rows on re-runs. | [`src/intervals_client.py`](./src/intervals_client.py) · [`src/storage.py`](./src/storage.py) |
| **Input Validation & Anomaly Guard** | Validates incoming JSON schemas, filters incomplete sleep fragments (`< 2.5h` without score), flags single-day RHR spikes (`> +8 bpm`) and acute HRV drops (`<= -20%`) against **IQR-stabilized 30-day baselines**, integrates TruRelax stress into readiness (`0–100`), and flags wrong watch modes (low-HR `HIIT`), forgotten timers, or dual-recorded overlapping workouts. | [`src/models.py`](./src/models.py) · [`src/biometric_analyzer.py`](./src/biometric_analyzer.py) |
| **Web Dashboard & Swagger API** | Serves an interactive **FastAPI + Chart.js** dashboard with a live Data-Quality banner, conditional **HRV & Stress** chart, `/api/dashboard` & `/api/anomalies` REST endpoints (**Swagger** docs `v3.6.0`), and a token-authenticated FastMCP JSON API exposing `data_coverage` and enriched activity telemetry. | [`src/dashboard.py`](./src/dashboard.py) · [`src/mcp_server.py`](./src/mcp_server.py) |
| **Reliability, Drive Sync & Tests** | Retries temporary network timeouts/server errors automatically, syncs full SQLite history to Google Drive (`files.update`) with post-upload **MD5 checksum verification**, masks user IDs in logs, blocks secret commits in **GitHub Actions**, and runs automated **Pytest** checks (70-day sample mode included). | [`src/drive_exporter.py`](./src/drive_exporter.py) · [`tests/`](./tests/) |

---

## Safe Data Handling & Reliability Highlights

1. **API Key Protection & Log Masking (`src/config.py`, `src/intervals_client.py`):** Credentials are loaded from environment variables (`.env` is gitignored), a GitHub Actions check prevents accidental secret/database commits, HTML report strings are escaped safely, and personal user IDs are masked before logging warnings:

```python
def _redact_url(self, url: str) -> str:
    """Mask personal athlete ID from logged or raised endpoint paths."""
    if self.athlete_id and self.athlete_id in url:
        return url.replace(self.athlete_id, "<athlete>")
    return url
```

2. **Automatic Retry on Temporary Network Errors (`src/intervals_client.py`):** Temporary network timeouts or busy upstream responses trigger capped wait-and-retry delays (`<= 30s`) so scheduled sync jobs do not crash or hang indefinitely.
3. **Duplicate-Safe Updates & Database Health Check (`src/storage.py`):** Re-running the sync over overlapping days updates existing primary keys cleanly without creating duplicate records, and startup checks back up and recreate the local SQLite cache if a corrupted file is ever encountered.

---

## Screenshots & Database Schema

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/dashboard-preview.jpg" alt="Biometric & Multi-Sport Live Analytics Dashboard Preview" width="100%" />
  </a>
</p>
<p align="center"><sub>Interactive <code>FastAPI + Chart.js</code> Dashboard (<a href="https://duynguyen1012.github.io/biometric-etl/">Live 70-Day Demo</a>): Daily readiness score (<code>0–100</code>), multi-sport workload breakdown, heart-rate zones, and 60-day training load trends.</sub></p>

<p align="center">
  <img src="./docs/screenshots/sqlite-erd-4tables.png" alt="4-Table SQLite Relational Database Schema" width="100%" />
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">Automated Linting &amp; Pytest Suite</h4>
      <img src="./docs/screenshots/pytest-coverage-gate.png" alt="Automated Pytest execution log" width="100%" />
      <p align="center"><sub>Automated unit and integration tests running via <code>pytest</code> and <code>ruff</code> on GitHub Actions.</sub></p>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">JSON Query Response for AI Tools</h4>
      <img src="./docs/screenshots/fastmcp-json-response.png" alt="Structured JSON response from get_recovery_and_wellness_summary" width="100%" />
      <p align="center"><sub>Structured JSON returned by <code>get_recovery_and_wellness_summary</code> from the local SQLite database.</sub></p>
    </td>
  </tr>
</table>

---

## Data Flow Overview

<p align="center">
  <img src="./docs/assets/hero-overview.svg" alt="Biometric & Multi-Sport Data Flow Overview" width="100%" />
</p>

```mermaid
flowchart LR
    subgraph S1["1. Data Source"]
        W["Smartwatch<br/>(Sleep • Heart Rate • Workouts)"] -->|"Sync"| ICU["Wearable REST API"]
    end

    subgraph S2["2. Sync & SQLite"]
        CLIENT["API Client<br/>(Network Retry • Noise Filter)"]
        DB[("SQLite Database (4 Tables)<br/>Duplicate-Safe Updates")]
    end

    subgraph S3["3. Analysis"]
        ANALYZER["BiometricAnalyzer<br/>Daily Readiness • 60-Day Load • HR Zones"]
    end

    subgraph S4["4. Web & Query"]
        DASH["FastAPI + Chart.js Dashboard<br/>& Swagger API Docs"]
        AI["JSON Query Service<br/>for AI Tools"]
    end

    ICU --> CLIENT --> DB --> ANALYZER --> DASH
    DB --> AI
```

---

## Quick Start (Runs with Sample Data — No API Key Required)

```bash
# Option A: Run FastAPI Dashboard + Swagger UI (/docs) in Docker
docker run --rm -p 8000:8000 -e BIOMETRIC_MOCK_MODE=true \
  ghcr.io/duynguyen1012/biometric-etl:latest \
  uvicorn src.dashboard:app --host 0.0.0.0 --port 8000

# Option B: Clone & run locally with Python 3.11+
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 1. Run linter & automated Pytest suite
ruff check src tests
pytest -v

# 2. Generate 70 days of sample health & workout reports
python -m src.main --mock --dry-run --days 70

# 3. Start local FastAPI Dashboard (http://localhost:8000)
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000
```

> **Connecting a Real Smartwatch Account:** Copy `.env.example` to `.env` (gitignored) and fill in `INTERVALS_ATHLETE_ID` and `INTERVALS_API_KEY`. To also backfill deep Huawei metrics not exposed via Intervals.icu (`HRV` via `500044`/`700013`, `SpO2` via `400021`, `Deep/REM/Light` sleep via `type=9` excluding naps, `Stress` via `500026`, daily-min `RHR` via `500024`), pass `--import-huawei-zip <export.zip-or-extracted-folder>` or drop an unencrypted ZIP into `data/huawei_inbox/`. Password-encrypted WinZip-AES archives are skipped safely without crashing scheduled syncs, and SQL `COALESCE`/`CASE` merging preserves both deep metrics and clean nocturnal sleep totals across subsequent daily API syncs. Additional schema notes are available in [`docs/SYSTEM_SPEC_AND_QA_STRATEGY.md`](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md).

---

## License

Released under the [MIT License](./LICENSE). Developed by **Nguyen Duc Duy** (*Application / Software Development Intern* · [@duynguyen1012](https://github.com/duynguyen1012) · [LinkedIn](https://www.linkedin.com/in/ducduynguyen1012)).
