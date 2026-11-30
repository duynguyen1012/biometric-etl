# Holistic Biometric & Multi-Sport ETL Platform

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![FastAPI](https://img.shields.io/badge/FastAPI-Multi--Sport%20Dashboard-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![FastMCP](https://img.shields.io/badge/MCP-5%20Tools%20%7C%202%20Resources%20%7C%202%20Prompts-6366F1)](https://modelcontextprotocol.io/)
[![Docker](https://img.shields.io/badge/Docker-Multi--Stage-2496ED?logo=docker&logoColor=white)](./Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

> **Live Interactive Multi-Sport Dashboard Demo (70-Day Synthetic Telemetry):**
> **[https://duynguyen1012.github.io/biometric-etl/](https://duynguyen1012.github.io/biometric-etl/)**

An automated, production-grade **Python 3.11+ Multi-Sport Biometric ETL & Analytics Platform** that ingests daily physiological recovery metrics and all workout modalities (Strength/Gym, Badminton, Running, Cycling, HIIT, Walking, and optional cross-training) from consumer wearables via **Intervals.icu**, persists idempotent history in **SQLite**, computes **Week-over-Week (WoW)**, **Month-over-Month (MoM)**, and **30-day rolling baselines**, and serves actionable insights to **Google Drive (for Gemini Spark)**, a **FastMCP Server**, and an interactive **FastAPI / Chart.js Web Dashboard**.

---

## Overview & Real-World Engineering Highlights

Consumer wearables lock multi-sport and overnight wellness telemetry inside proprietary mobile silos. Turning noisy daily smartwatch streams into an AI-ready personal health warehouse required solving four practical engineering challenges:

1. **Resilient Cloud-to-Cloud Wearable Ingestion:**
   Pulls daily recovery and universal workout streams through **Health Sync → Intervals.icu REST API** via `httpx` with exponential backoff, jitter, `Retry-After` compliance, and schema-safe null adaptation—computing physiological **Readiness (`0–100`)** from `Resting HR` vs. 30-day rolling Z-score baselines, `Sleep Duration & Score`, `VO2Max`, `Steps`, and Banister `CTL / ATL / TSB / ACWR` training load even when upstream bridges omit `HRV` or `SpO2`.
2. **Multi-Horizon Workload & Intensity Analytics (`WoW` + Adaptive `MoM`):**
   Tracks every sport modality in `activities_all` with proportional load share (`%`), duration-weighted average/peak heart rate, calorie expenditure, and session highlights. Automatically detects the **First Monday of each month** (`Asia/Ho_Chi_Minh`) to expand full calendar-month comparisons alongside weekly rolling 30-day trends.
3. **Zero-Quota Headless Google Drive Sync & SQLite `WAL` Checkpointing:**
   Bypasses GCP Service Account 0-byte creation quotas (`HTTP 403 storageQuotaExceeded`) on personal Google Drive via deterministic fixed-file `files.update()` media overwrites for Monday `05:30 UTC+7` **Gemini Spark** briefings. Executes `PRAGMA wal_checkpoint(TRUNCATE)` after upserts so GitHub Actions cache archives and multi-container Docker volumes always read a single consistent `.db` file.
4. **Extensible Telemetry & Conditional Signal Denoising:**
   Designed with modular sport processors that activate only when relevant—including an incremental binary `.FIT` pool-lap denoiser (`SwimDebugger`) that parses ANT+ `length` frames via `fitdecode` to merge mid-pool accelerometer split pairs (`MID_POOL_SPLIT_PAIR`) for historical swims, while automatically hiding swim sub-sections across Markdown reports and Dashboard views whenever zero pool sessions occur.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Sources["Wearable & Cloud Relay"]
        W["Smartwatch<br/>(Strength • Racket • Run • Ride • HIIT • Sleep/RHR)"] -->|"Health Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph Core["Python 3.11+ Multi-Sport ETL Core"]
        CLIENT["IntervalsClient<br/>(Retry + Backoff + Incremental Sync)"]
        DB[("SQLite Warehouse<br/>WAL Checkpoint + Idempotent UPSERT")]
        ANALYZER["BiometricAnalyzer<br/>(Readiness • WoW / MoM • Banister CTL/ATL/TSB)"]
        COND["Optional .FIT Signal Denoiser<br/>(Conditional Swim Module)"]
    end

    subgraph Consumers["AI, BI & Observability Consumers"]
        GDRIVE["Google Drive Service Account<br/>(Weekly Snapshot → Gemini Spark)"]
        MCP["FastMCP Server<br/>(5 Tools • 2 Resources • 2 Prompts)"]
        DASH["FastAPI Multi-Sport Dashboard<br/>& GitHub Pages Static Demo"]
        ALERT["GitHub Actions Cron<br/>+ Discord / Telegram Alert Hook"]
    end

    ICU --> CLIENT
    CLIENT -->|"Wellness & Multi-Sport Activities"| DB
    CLIENT -.->|"If Pool .FIT Present"| COND
    COND -.->|"Reconciled Distance"| DB
    DB --> ANALYZER
    ANALYZER --> GDRIVE
    DB <--> MCP
    DB --> DASH
    ALERT -.->|"05:30 Mon UTC+7 / Failure Hook"| CLIENT
```

---

## Key Platform Capabilities

- **Holistic Readiness, Banister & Foster Load Modeling:** Evaluates daily recovery status (`OPTIMAL`, `NORMAL`, `STRAINED`, `RED_FLAG`) combining autonomic RHR drift, sleep debt/quality, 42-day `CTL`, 7-day `ATL`, `TSB`, `ACWR`, **Foster's Training Monotony & Weekly Strain**, and personalized next-day RHR lag correlations.
- **5-Zone Cardiovascular Polarization & Multi-Sport Attribution:** Collapses 7-zone Friel wearable streams (`icu_hr_zone_times`) into canonical `Z1 Recovery → Z5 Anaerobic` distributions (`80/20` aerobic polarization) alongside proportional load share (`%`), calories, and average/peak HR across Strength/Gym, Badminton, Running, Cycling, HIIT, and Walking.
- **Interactive FastAPI Dashboard & Zero-Backend Static Exporter:** Single-page Light Theme UI (Tailwind CSS + Chart.js) featuring sport filter chips, live data refresh, 5-zone HR stacked bars, multi-sport load/intensity charts, 30-day RHR/sleep baselines, and 60-day Banister curves—exportable via `--export-demo-dashboard` to standalone HTML.
- **Zero-Downtime SQLite Auto-Migrations & CI Hardening:** Schema introspection (`PRAGMA table_info`) upgrades cached SQLite databases automatically in place; CI enforces PII/secret leak guards, `ruff` static linting, `pytest --cov` coverage reporting, and multi-stage non-root Docker builds.

---

## Model Context Protocol (MCP) Capabilities

[`src/mcp_server.py`](./src/mcp_server.py) exposes **Tools**, **Resources**, and **Prompts** over both `stdio` (Claude Desktop / Cursor / IDE agents) and `streamable-http` / `sse` (protected by timing-safe `MCP_AUTH_TOKEN` Bearer authentication):

| Primitive | Identifier | Description |
| :--- | :--- | :--- |
| **Tool** | `get_recovery_and_wellness_summary` | Returns Readiness (`0–100`), recovery classification, Banister `CTL/ATL/TSB/ACWR`, and `WoW`/`MoM` RHR & sleep deltas. |
| **Tool** | `get_multisport_breakdown` | Aggregates sessions, duration, calories, load share `%`, and HR across all sport modalities vs. the prior window. |
| **Tool** | `get_recent_activities` | Queries individual workouts with optional `sport_type` filter (`Badminton`, `Workout`, `Run`, `Ride`, `HIIT`, `Walk`). |
| **Tool** | `trigger_data_sync` | Triggers incremental Intervals.icu → SQLite sync (safely blocked in mock mode or when API credentials are absent). |
| **Tool** | `get_cleaned_swim_audit` | Auxiliary tool returning historical `.FIT` pool-swim denoising logs when applicable. |
| **Resource** | `biometric://reports/latest-markdown` | Latest holistic weekly biometric & multi-sport Markdown report rendered from SQLite. |
| **Resource** | `biometric://reports/latest-json` | Structured `WeeklySnapshot` JSON payload for deterministic LLM grounding. |
| **Prompt** | `weekly_coaching_briefing` | Hybrid strength & endurance coaching prompt pre-loaded with live readiness, `TSB`, and weekly workload metrics. |
| **Prompt** | `multisport_training_and_recovery_audit` | Audits cardio vs. resistance polarization, glycolytic strain, and `ACWR` overtraining risk across all sports. |

---

## 30-Second Quick Start (Zero API Keys Required)

### 1. Local Virtual Environment

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt

# 1. Run full unit & integration test suite
pytest -v

# 2. Run end-to-end 70-day pipeline on synthetic multi-sport & wellness data
python -m src.main --mock --dry-run --days 70

# 3. Export standalone interactive HTML dashboard
python -m src.main --export-demo-dashboard docs/index.html

# 4. Launch live FastAPI Web Dashboard at http://localhost:8000
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000

# 5. Launch FastMCP Server (stdio default, or HTTP on port 8080)
python -m src.mcp_server
python -m src.mcp_server --transport streamable-http --port 8080
```

### 2. Docker Compose (Dashboard + HTTP MCP Server + Batch ETL)

```bash
cp .env.example .env
# Seed synthetic multi-sport telemetry into the shared SQLite volume, then start services:
docker compose run --rm etl python -m src.main --mock --dry-run --days 70 --db-path /app/data/biometric_history.db
docker compose up -d dashboard mcp-server
# Dashboard: http://localhost:8000  |  MCP Health: http://localhost:8080/health
```

---

## Project Structure

```text
biometric-etl/
├── .github/workflows/
│   ├── ci.yml                     # Secret/PII leak guard + pytest + E2E mock smoke tests
│   └── weekly_etl.yml             # Scheduled Monday 05:30 UTC+7 ETL + failure webhook alert
├── docs/
│   └── index.html                 # Standalone interactive multi-sport demo (GitHub Pages)
├── src/
│   ├── config.py                  # Validated Pydantic Settings (v2)
│   ├── models.py                  # Schemas for Wellness, ActivityRecord, MultiSport & WeeklySnapshot
│   ├── intervals_client.py        # Resilient Intervals.icu REST client & incremental payload fetcher
│   ├── biometric_analyzer.py      # Readiness scoring, 30d baselines, WoW/MoM & Banister load analytics
│   ├── storage.py                 # Idempotent SQLite warehouse + sport queries + WAL checkpoint
│   ├── drive_exporter.py          # Holistic Markdown/JSON renderer & Google Drive updater
│   ├── mcp_server.py              # FastMCP server (5 Tools, 2 Resources, 2 Prompts + Bearer Auth)
│   ├── dashboard.py               # FastAPI multi-sport analytics UI & static HTML exporter
│   ├── swim_debugger.py           # Optional auxiliary .FIT pool-lap denoiser module
│   └── main.py                    # CLI entrypoint (--mock, --dry-run, --include-monthly, --export-demo-dashboard)
├── tests/
│   ├── test_biometric_analyzer.py # WoW/MoM logic, zero-swim conditional hiding, readiness & SQLite tests
│   ├── test_mcp_and_dashboard.py  # FastMCP tools/resources/prompts, multi-sport dashboard & zero-swim UI tests
│   └── test_swim_debugger.py      # Auxiliary .FIT binary parser & split-pair merge unit tests
├── Dockerfile                     # Multi-stage python:3.11-slim + tzdata + non-root runtime user
├── docker-compose.yml             # Orchestrates etl, dashboard (:8000), and mcp-server (:8080)
├── pyproject.toml                 # PEP 621 project metadata, CLI entrypoints, pytest & ruff config
├── .env.example                   # Placeholder configuration template
├── requirements.txt               # Cross-platform pinned dependencies
└── LICENSE                        # MIT License
```

---

## Environment Variables

Copy `.env.example` to `.env`. All external credentials are optional when running with `--mock --dry-run`.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `INTERVALS_ATHLETE_ID` | `""` | Intervals.icu Athlete ID (e.g., `i000000`) |
| `INTERVALS_API_KEY` | `""` | Intervals.icu personal developer API key |
| `SQLITE_DB_PATH` | `data/biometric_history.db` | Path to local SQLite warehouse |
| `LOCAL_EXPORT_DIR` | `data/exports` | Output folder for Markdown & JSON snapshots |
| `GDRIVE_FOLDER_ID` | `""` | Target Google Drive folder ID (`your_folder_id`) |
| `GDRIVE_SERVICE_ACCOUNT_FILE` | `""` | Path to local GCP Service Account JSON key file |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | `""` | Inline or Base64-encoded Service Account JSON (used in GitHub Actions) |
| `MCP_AUTH_TOKEN` | `""` | Optional Bearer token securing HTTP/SSE MCP endpoints |
| `MCP_PORT` / `DASHBOARD_PORT` | `8080` / `8000` | Listening ports for HTTP MCP server and FastAPI dashboard |
| `BIOMETRIC_MOCK_MODE` | `false` | Blocks live external sync mutations in `trigger_data_sync` when `true` |
| `ALERT_WEBHOOK_URL` | `""` | Optional Discord or Telegram Bot webhook URL for CI/CD failure alerts |

---

## License

Released under the [MIT License](./LICENSE). Copyright (c) 2026 Nguyen Duc Duy.
