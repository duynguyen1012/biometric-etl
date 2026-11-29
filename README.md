# Personal Biometric, Multi-Sport & Swim Debug ETL Pipeline

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Dashboard-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![FastMCP](https://img.shields.io/badge/MCP-Tools%20%7C%20Resources%20%7C%20Prompts-6366F1)](https://modelcontextprotocol.io/)
[![Docker](https://img.shields.io/badge/Docker-Multi--Stage-2496ED?logo=docker&logoColor=white)](./Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

> **Live Interactive Dashboard Demo (70-Day Synthetic Telemetry):**
> **[https://duynguyen1012.github.io/biometric-etl/](https://duynguyen1012.github.io/biometric-etl/)**

An automated, production-grade **Python 3.11+ Data Engineering & Biometric Analytics Pipeline** that ingests daily physiological recovery metrics and multi-sport workouts from consumer wearables via **Intervals.icu**, repairs corrupted pool-swim `.FIT` binary lap telemetry, persists idempotent history in **SQLite**, and serves cleaned insights simultaneously to **Google Drive (for Gemini Spark)**, a **FastMCP Server**, and an interactive **FastAPI / Chart.js Web Dashboard**.

---

## Problem Statement & Real-World Engineering Challenges

Consumer wearables generate noisy telemetry locked behind restrictive ecosystems. Building a reliable personal data warehouse for AI-assisted coaching required solving four concrete engineering problems:

1. **Bridging Closed Wearable APIs via Resilient Cloud Relay:**
   Consumer ecosystems (e.g., Huawei Watch Fit 5 / Huawei Health) restrict direct developer REST access and omit certain raw overnight streams (`HRV`, `SpO2`) on third-party bridges. The pipeline ingests multi-sport & wellness streams through **Health Sync → Intervals.icu REST API** using `httpx` with exponential backoff, jitter, `Retry-After` rate-limit compliance, and schema-safe null handling—computing physiological **Readiness (`0–100`)** from `Resting HR` vs. 30-day rolling baselines, `Sleep Duration & Score`, and Banister `CTL / ATL / TSB` training load.
2. **Two-Stage Binary `.FIT` Swim-Lap Denoising & Split-Pair Merging (`MID_POOL_SPLIT_PAIR`):**
   Wrist accelerometers frequently misinterpret mid-pool breaststroke glides or lane traffic slowdowns as wall push-offs, inflating a true `1,000m` (`40 × 25m`) session into `1,100m` (`44` lengths). Naive outlier deletion corrupts total moving time and stroke counts. `SwimDebugger` parses raw ANT+ `.FIT` `length` frames (`mesg 101`) via `fitdecode`:
   - **Stage 1 (Mid-Pool Split-Pair Merge):** Detects adjacent sub-threshold half-laps whose combined duration matches the session's median 25m pace and **merges** their elapsed seconds and strokes into a single valid 25m length—conserving 100% of real swimming time and stroke volume while decrementing false lap counts.
   - **Stage 2 (Isolated Glitch Filter):** Strips isolated turn-trigger glitches (`DURATION_TOO_SHORT`, `LOW_STROKE_GLITCH`, `PACE_SPLIT_OUTLIER`, `WALL_IDLE_DRIFT`) and recalculates `True Distance`, `True Pace/100m`, `True Strokes/25m`, and `True SWOLF`.
3. **Zero-Quota Headless Google Drive Publishing:**
   Personal Google Drive accounts reject `files.create()` calls from GCP Service Accounts (`HTTP 403 storageQuotaExceeded` due to 0-byte Service Account storage limits). Pre-seeding fixed target filenames under user ownership allows `GoogleDriveExporter` to execute idempotent `files.update()` media overwrites indefinitely at `05:30 ICT (UTC+7)` every Monday for downstream **Gemini Spark** ingestion.
4. **Incremental `.FIT` Fetching & Single-File SQLite `WAL` Checkpointing:**
   During 70-day rolling Month-over-Month (`MoM`) runs, `BiometricStorage` skips re-downloading immutable `.FIT` binaries for already-cleaned `swim_sessions` (cutting weekly HTTP calls by ~85–90% while preserving reconciled distances in `activities_all`) and runs `PRAGMA wal_checkpoint(TRUNCATE)` at teardown so GitHub Actions cache archives and shared Docker volumes always observe a self-contained `.db` file.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Sources["Wearable & Cloud Relay"]
        W["Smartwatch<br/>(Pool .FIT + Multi-Sport + Sleep/RHR)"] -->|"Health Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph Core["Python 3.11+ ETL & Denoising Core"]
        CLIENT["IntervalsClient<br/>(Retry + Backoff + GZIP/ZIP .FIT)"]
        SWIM["SwimDebugger<br/>(2-Stage .FIT Lap Filter & Split Merge)"]
        DB[("SQLite Warehouse<br/>WAL + UPSERT Idempotency")]
        ANALYZER["BiometricAnalyzer<br/>(Readiness + WoW / MoM + Banister TSB)"]
    end

    subgraph Outputs["AI, BI & Observability Consumers"]
        GDRIVE["Google Drive Service Account<br/>(Fixed-File Overwrite → Gemini Spark)"]
        MCP["FastMCP Server<br/>(4 Tools • 2 Resources • 2 Prompts)"]
        DASH["FastAPI Web Dashboard<br/>& GitHub Pages Static Demo"]
        ALERT["GitHub Actions Cron<br/>+ Discord / Telegram Webhook"]
    end

    ICU --> CLIENT
    CLIENT -->|"Binary .FIT (Incremental)"| SWIM
    CLIENT -->|"Wellness & Multi-Sport"| DB
    SWIM -->|"Cleaned Laps & True SWOLF"| DB
    DB --> ANALYZER
    ANALYZER --> GDRIVE
    DB <--> MCP
    DB --> DASH
    ALERT -.->|"05:30 Mon UTC+7 / Failure Hook"| CLIENT
```

---

## Swim Denoising Showcase (Before vs. After)

Real-world sensor-glitch pattern replicated in [`tests/test_swim_debugger.py`](./tests/test_swim_debugger.py) (`25m` pool, breaststroke):

| Metric | Raw Watch Telemetry | Cleaned Output (`SwimDebugger`) | Delta / Correction |
| :--- | :---: | :---: | :---: |
| **Recorded Distance** | `1,100 m` | **`1,000 m`** | `-100 m` sensor inflation removed |
| **25m Lengths** | `44` | **`40`** | `-4` phantom lengths (`2` outliers + `2` split merges) |
| **Moving Time** | `1,275 s` | **`1,247 s`** | Split-pair seconds preserved; isolated noise removed |
| **Pace (`/100m`)** | `01:56` *(artificially fast)* | **`02:05`** | True physiological pacing restored |
| **True Strokes / 25m** | *skewed by 4-stroke half-laps* | **`6.0`** | Merged `#24+#25` (`36s, 8 strk`) & `#42+#43` (`33s, 9 strk`) |
| **True SWOLF (25m)** | *unreliable* | **`37.2`** | Accurate stroke-efficiency index (`duration + strokes`) |

---

## Model Context Protocol (MCP) Capabilities

[`src/mcp_server.py`](./src/mcp_server.py) implements all three MCP primitives (`Tools`, `Resources`, `Prompts`) over both `stdio` (local IDE / Claude Desktop) and `streamable-http` / `sse` (with timing-safe `MCP_AUTH_TOKEN` Bearer authentication):

| Primitive | Identifier | Description |
| :--- | :--- | :--- |
| **Tool** | `get_recovery_and_wellness_summary` | Returns Readiness (`0–100`), status (`OPTIMAL`/`NORMAL`/`STRAINED`/`RED_FLAG`), Banister `CTL/ATL/TSB`, and `WoW`/`MoM` RHR & sleep deltas. |
| **Tool** | `get_multisport_breakdown` | Aggregates session counts, duration, calories, distance, and ICU load across all sports vs. the prior window. |
| **Tool** | `get_cleaned_swim_audit` | Lists recent denoised pool swims with `raw` vs. `true` distance, `true_pace`, `true_swolf`, and `MID_POOL_SPLIT_PAIR` logs. |
| **Tool** | `trigger_data_sync` | Triggers incremental Intervals.icu → SQLite sync (safely blocked in mock mode or when API credentials are absent). |
| **Resource** | `biometric://reports/latest-markdown` | Full weekly Markdown briefing rendered directly from SQLite. |
| **Resource** | `biometric://reports/latest-json` | Structured `WeeklySnapshot` JSON document for zero-hallucination LLM grounding. |
| **Prompt** | `weekly_coaching_briefing` | Sports-physiology prompt template pre-populated with live `TSB`, `RHR`, and multi-sport workload context. |
| **Prompt** | `swim_technique_audit` | Swim biomechanics prompt template targeting stroke economy and `SWOLF` optimization. |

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

# 1. Run full test suite (17 unit & integration tests)
pytest -v

# 2. Run end-to-end 70-day pipeline on synthetic multi-sport & .FIT swim data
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
# Seed synthetic telemetry into the shared Docker SQLite volume, then start services:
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
│   └── index.html                 # Standalone interactive demo dashboard (GitHub Pages)
├── src/
│   ├── config.py                  # Validated Pydantic Settings (v2)
│   ├── models.py                  # Domain schemas (Wellness, ActivityRecord, CleanedSwimSession, WeeklySnapshot)
│   ├── intervals_client.py        # Resilient Intervals.icu API client & GZIP/ZIP .FIT downloader
│   ├── swim_debugger.py           # 2-stage .FIT lap denoiser & MID_POOL_SPLIT_PAIR merger
│   ├── storage.py                 # Idempotent SQLite warehouse + incremental cache + WAL checkpoint
│   ├── biometric_analyzer.py      # Readiness scoring, 30d baselines, WoW/MoM & Banister load analytics
│   ├── drive_exporter.py          # Markdown/JSON renderer & Google Drive Service Account updater
│   ├── mcp_server.py              # FastMCP server (4 Tools, 2 Resources, 2 Prompts + Bearer Auth)
│   ├── dashboard.py               # FastAPI single-page analytics UI & static HTML exporter
│   └── main.py                    # CLI entrypoint (--mock, --dry-run, --force-refresh-swim, --export-demo-dashboard)
├── tests/
│   ├── test_biometric_analyzer.py # WoW/MoM calendar logic, readiness rules, SQLite idempotency
│   ├── test_mcp_and_dashboard.py  # FastMCP tools/resources/prompts, Bearer auth, incremental .FIT, WAL, FastAPI
│   └── test_swim_debugger.py      # Binary .FIT CRC builder, phantom filtering & split-pair conservation
├── Dockerfile                     # Multi-stage python:3.11-slim + tzdata + non-root runtime user
├── docker-compose.yml             # Orchestrates etl, dashboard (:8000), and mcp-server (:8080)
├── .env.example                   # Placeholder configuration template
├── requirements.txt               # Cross-platform pinned dependencies
└── LICENSE                        # MIT License
```

---

## Environment Variables

Copy `.env.example` to `.env`. All credentials are optional when running with `--mock --dry-run`.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `INTERVALS_ATHLETE_ID` | `""` | Intervals.icu Athlete ID (e.g., `i000000`) |
| `INTERVALS_API_KEY` | `""` | Intervals.icu personal developer API key |
| `SQLITE_DB_PATH` | `data/biometric_history.db` | Path to local SQLite warehouse |
| `LOCAL_EXPORT_DIR` | `data/exports` | Output folder for Markdown & JSON reports |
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
