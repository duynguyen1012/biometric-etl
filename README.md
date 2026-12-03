# Biometric & Multi-Sport ETL Pipeline (`biometric-etl`)

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-0284C7?logo=githubpages&logoColor=white)](https://duynguyen1012.github.io/biometric-etl/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

**Language:** **English** | **[Tiếng Việt](./README.vi.md)**  
**BA & QA Spec:** **[System Spec, SQLite ERD, Sequence Diagram & QA Traceability Matrix](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md)**  
**Live Dashboard Demo (70-day sample data):** **[https://duynguyen1012.github.io/biometric-etl/](https://duynguyen1012.github.io/biometric-etl/)**

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/dashboard-preview.jpg" alt="Biometric & Multi-Sport Live Analytics Dashboard Preview" width="100%" />
  </a>
</p>

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/hero-overview.svg" alt="Biometric & Multi-Sport ETL Architecture Overview" width="100%" />
  </a>
</p>

---

## Why I Built This

I wear a smartwatch daily across badminton, gym workouts, running, cycling, and occasional pool swims. Phone health apps are fine for checking yesterday's summary, but they get frustrating once you want to compare training load week over week across different sports, spot indoor lap-splitting errors, or let an AI assistant check your actual sleep and resting heart rate history before recommending a workout.

`biometric-etl` pulls daily health and activity streams from **Intervals.icu**, filters out noisy readings, stores a clean local warehouse in **SQLite**, computes recovery and training-load trends, and exposes those numbers through three interfaces:

1. **Web Dashboard (`FastAPI` + `Chart.js`):** View Readiness score (`0–100`), sport workload breakdown, 5-zone heart rate distribution, 30-day RHR/sleep baselines, and 60-day Fitness vs. Fatigue curves with Weekly (`WoW`) / Monthly (`MoM`) toggles.
2. **MCP Server (`FastMCP`):** Connect to Claude Desktop, Cursor, or Google Antigravity over `stdio` or HTTP so an assistant can read live SQLite metrics instead of guessing.
3. **Scheduled Weekly Sync (`GitHub Actions` -> `Google Drive`):** Every Monday at `08:15` (`UTC+7`), a workflow refreshes the last 7 days of data and updates Markdown/JSON reports in Google Drive.

---

## How Data Flows (4 Stages)

```mermaid
flowchart LR
    subgraph S1["1. Wearable & API Source"]
        W["Smartwatch<br/>(Sleep • RHR • Gym • Badminton • Run • Swim)"] -->|"Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph S2["2. ETL & Cleaning"]
        CLIENT["IntervalsClient<br/>(Retry Backoff • Range Filter • TZ Sync)"]
        DENOISE["Optional .FIT Denoiser<br/>(Pool Lap Split-Pair Merger)"]
        DB[("SQLite WAL Database<br/>Idempotent UPSERT + Integrity Check")]
    end

    subgraph S3["3. Analytics Engine"]
        ANALYZER["BiometricAnalyzer<br/>Readiness (0–100) • WoW & MoM<br/>Banister CTL/ATL/TSB • 5-Zone HR"]
    end

    subgraph S4["4. Outputs"]
        DASH["FastAPI Dashboard<br/>& GitHub Pages Demo"]
        MCP["FastMCP Server<br/>(Claude / Cursor / Antigravity)"]
        GDRIVE["Google Drive Sync<br/>(Mon 08:15 UTC+7)"]
    end

    ICU --> CLIENT
    CLIENT -->|"Daily Wellness & Activities"| DB
    CLIENT -.->|"Only if Pool .FIT Exists"| DENOISE
    DENOISE -.->|"Cleaned Distance"| DB
    DB --> ANALYZER
    ANALYZER --> DASH
    DB <--> MCP
    ANALYZER --> GDRIVE
```

1. **Extract & Normalize (`src/intervals_client.py`):** Fetches daily wellness and workout records via `httpx` with exponential backoff and `Retry-After` handling, normalizes timestamps to `Asia/Ho_Chi_Minh`, and drops out-of-range sensor glitches to `None` without breaking the run.
2. **Clean & Store (`src/swim_debugger.py`, `src/storage.py`):** Saves records into SQLite (`wellness_daily`, `activities_all`, `swim_sessions`) using idempotent `UPSERT`. If pool swim `.FIT` files are present, an incremental parser merges split 25m turns; if there are no swims, swim sections stay hidden.
3. **Analyze (`src/biometric_analyzer.py`):** Calculates Readiness (`0–100`), 30-day Z-score deviations, `WoW` and `MoM` deltas, 5-zone HR time, Foster's monotony/strain, and next-morning RHR response after late or hard sessions.
4. **Serve & Export (`src/dashboard.py`, `src/mcp_server.py`, `src/drive_exporter.py`):** Serves charts and JSON via FastAPI, exposes 5 MCP tools / 2 resources / 2 prompts, and updates local/Google Drive reports atomically.

---

## Metrics Explained Simply

| Metric | What It Measures | How It Is Used Here |
| :--- | :--- | :--- |
| **Readiness Score (`0–100`)** | Daily recovery estimate (`OPTIMAL`, `NORMAL`, `STRAINED`, `RED_FLAG`). | Combines overnight resting heart rate drift, sleep duration/quality, and accumulated training fatigue. |
| **Resting HR (`RHR`) vs. 30d Baseline** | Heartbeats per minute at rest compared against your 30-day rolling average (`±SD`). | A sudden jump of `+3 to +5 bpm` above your 30-day baseline flags accumulated strain or poor sleep. |
| **CTL / ATL / TSB** *(Banister Model)* | `CTL`: 42-day fitness base · `ATL`: 7-day acute fatigue · `TSB`: `CTL - ATL` freshness. | Helps check whether load is progressing sustainably (`TSB` `-10` to `+8`) or dipping into overreaching (`TSB <= -20`). |
| **ACWR** *(Workload Ratio)* | Ratio of 7-day fatigue (`ATL`) to 42-day base (`CTL`). | Flags sudden jumps in weekly workload (`> 1.75`) vs. steady training (`0.8 – 1.3`). |
| **5-Zone HR Distribution** | Minutes spent from `Z1 Recovery` to `Z5 Peak`. | Maps 7-zone Friel wearable arrays into 5 zones to check easy vs. high-intensity balance. |
| **Monotony & Strain** *(Foster)* | How repetitive daily training loads are across the week. | Highlights stretches of `4+` hard days in a row (`>= 28 ICU Load`) without easier recovery days. |
| **Recovery Lag** | Morning RHR and sleep changes following hard or late-evening (`>= 19:00`) workouts. | Compares days after hard workouts against rest days in your personal history. |
| **True Swim Distance & SWOLF** *(Optional)* | Cleaned pool distance and efficiency (`time + strokes` per 25m lap). | Parses binary `.FIT` frames to merge split laps (`MID_POOL_SPLIT_PAIR`); hidden automatically when swim count is `0`. |

---

## Reliability & Testing Notes

- **Resilient HTTP & Log Safety:** Handles `408/429/5xx` API responses cleanly, avoids `naive` vs. `aware` datetime comparison errors, and masks `athlete_id` tokens before logging or raising exceptions.
- **SQLite `WAL` Read/Write Separation:** Queries run on `readonly=True` connections so parallel MCP tool calls do not block on write locks. Startup runs `PRAGMA quick_check`, backs up corrupted files to `.corrupt.*.bak` if needed, rebuilds cleanly, and checkpoints WAL logs.
- **Atomic Exports & Drive Quota Workaround:** Uses `.tmp` staging + `os.replace()` for local files, and updates existing fixed files (`files.update`) on Google Drive to work around GCP Service Account 0-byte quota limits (`HTTP 403 storageQuotaExceeded`).
- **Automated Quality Checks:** GitHub Actions runs a secret/PII/local-path scanner on tracked files, `ruff check src tests` (`0` warnings), **29 Pytest unit & integration tests (`91%` total coverage across `2,647` statements, `>= 90%` CI gate)**, an end-to-end 70-day `--mock` run, and a non-root multi-stage Docker build.

---

## MCP Server (`FastMCP`)

[`src/mcp_server.py`](./src/mcp_server.py) runs over `stdio` (for desktop/IDE agents) or `streamable-http` / `sse` (with optional `hmac.compare_digest` Bearer token auth). Responses include `current_date_vn`, `data_staleness_days`, and `sync_recommended` so agents can sync recent workouts first if local data is behind today's date.

| Type | Name | Description |
| :--- | :--- | :--- |
| **Tool** | `get_recovery_and_wellness_summary` | Readiness (`0–100`), status, Banister `CTL/ATL/TSB/ACWR`, 5-zone HR, and `WoW`/`MoM` RHR & sleep deltas. |
| **Tool** | `get_multisport_breakdown` | Sessions, duration, calories, load share `%`, and HR stats grouped by sport against the prior period. |
| **Tool** | `get_recent_activities` | Recent workouts with optional case-insensitive `sport_type` filter (`Badminton`, `Workout`, `Run`, `Ride`, `HIIT`, `Walk`). |
| **Tool** | `trigger_data_sync` | Pulls latest Intervals.icu data into SQLite with lock protection (blocked when mock mode is enabled). |
| **Tool** | `get_cleaned_swim_audit` | Returns `.FIT` pool-swim denoising logs and `MID_POOL_SPLIT_PAIR` audit entries. |
| **Resource** | `biometric://reports/latest-markdown` | Latest weekly biometric & multi-sport Markdown report from SQLite. |
| **Resource** | `biometric://reports/latest-json` | Structured `WeeklySnapshot` JSON payload for grounded Q&A. |
| **Prompt** | `weekly_coaching_briefing` | Weekly training/recovery review prompt pre-filled with live SQLite numbers. |
| **Prompt** | `multisport_training_and_recovery_audit` | Checks cardio/strength split, high-intensity load, and `ACWR` trends. |

<details>
<summary>Sample <code>mcp_config.json</code> for Claude Desktop / Cursor / Antigravity</summary>

```json
{
  "mcpServers": {
    "biometric-etl": {
      "command": "/absolute/path/to/biometric-etl/.venv/bin/python",
      "args": ["-m", "src.mcp_server", "--transport", "stdio"],
      "cwd": "/absolute/path/to/biometric-etl"
    }
  }
}
```
*(On Windows, use `...\\.venv\\Scripts\\python.exe`.)*
</details>

---

## Quick Start (No API Key Required)

Built-in `--mock` mode generates **70 days of synthetic multi-sport data** so you can test the whole pipeline, dashboard, and MCP server offline:

### Local Python Setup

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt

# 1. Lint & run 29 Pytest tests with coverage
ruff check src tests
pytest -v --cov=src

# 2. Run 70-day mock pipeline (writes Markdown & JSON reports)
python -m src.main --mock --dry-run --days 70

# 3. Export standalone interactive HTML dashboard
python -m src.main --export-demo-dashboard docs/index.html

# 4. Run FastAPI dashboard at http://localhost:8000
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000

# 5. Run MCP server (stdio default, or Streamable HTTP on port 8080)
python -m src.mcp_server
python -m src.mcp_server --transport streamable-http --port 8080
```

### Docker Compose

```bash
cp .env.example .env

docker compose run --rm etl python -m src.main --mock --dry-run --days 70 --db-path /app/data/biometric_history.db
docker compose up -d dashboard mcp-server

# Dashboard: http://localhost:8000  |  MCP health: http://localhost:8080/health
```

---

## Connecting Live Smartwatch Data (`.env`)

1. Copy `.env.example` to `.env` (gitignored by default).
2. Add your **Intervals.icu** Athlete ID and Personal API Key (*Settings -> Developer Settings*):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `INTERVALS_ATHLETE_ID` | `""` | Intervals.icu Athlete ID (e.g. `i000000`) |
| `INTERVALS_API_KEY` | `""` | Intervals.icu personal developer API key |
| `SQLITE_DB_PATH` | `data/biometric_history.db` | Local SQLite database path |
| `LOCAL_EXPORT_DIR` | `data/exports` | Output folder for Markdown & JSON exports |
| `GDRIVE_FOLDER_ID` | `""` | Optional Google Drive folder ID for weekly sync |
| `GDRIVE_SERVICE_ACCOUNT_FILE` | `""` | Optional path to GCP Service Account JSON key |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | `""` | Optional raw or Base64 Service Account JSON (for CI secrets) |
| `MCP_AUTH_TOKEN` | `""` | Optional Bearer token for HTTP/SSE MCP endpoints |
| `BIOMETRIC_MOCK_MODE` | `false` | Set `true` to block external sync writes in demo mode |
| `ALERT_WEBHOOK_URL` | `""` | Optional Discord/Telegram webhook URL for cron failures |

3. Run `python -m src.main --days 70 --dry-run` locally, or configure GitHub Actions secrets for the weekly Monday `08:15 UTC+7` run.

---

## Project Layout

```text
biometric-etl/
├── .github/workflows/
│   ├── ci.yml                     # Secret/PII guard + Ruff + Pytest (>=90% cov) + E2E smoke test
│   └── weekly_etl.yml             # Monday 08:15 UTC+7 cron ETL + failure webhook alert
├── docs/
│   ├── SYSTEM_SPEC_AND_QA_STRATEGY.md
│   ├── assets/hero-overview.svg
│   └── index.html                 # Static GitHub Pages interactive demo
├── src/
│   ├── config.py                  # Pydantic Settings v2 & credential checks
│   ├── models.py                  # Wellness, ActivityRecord & WeeklySnapshot schemas
│   ├── intervals_client.py        # Intervals.icu REST client, TZ normalization & outlier filter
│   ├── biometric_analyzer.py      # Readiness, 30d baselines, WoW/MoM, 5-Zone HR & recovery lag
│   ├── storage.py                 # SQLite WAL store, quick_check recovery & migrations
│   ├── drive_exporter.py          # Atomic Markdown/JSON exports & Google Drive update sync
│   ├── report_renderer.py         # Pure Markdown report renderer (weekly & monthly tables)
│   ├── mcp_server.py              # FastMCP server (5 Tools, 2 Resources, 2 Prompts)
│   ├── dashboard.py               # FastAPI API & standalone HTML exporter
│   ├── templates/
│   │   └── dashboard.html         # Chart.js + Tailwind dashboard UI template
│   ├── swim_debugger.py           # Optional binary .FIT pool-lap split-pair cleaner
│   └── main.py                    # CLI entry point (--mock, --dry-run, --include-monthly)
├── tests/
│   ├── test_biometric_analyzer.py # Readiness, WoW/MoM, DB recovery & Drive retry tests
│   ├── test_mcp_and_dashboard.py  # FastMCP tools, stdio JSON-RPC, staleness & XSS tests
│   └── test_swim_debugger.py      # Binary .FIT parsing, split-pair merge & edge cases
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── README.md
├── README.vi.md
└── LICENSE
```

---

## License

Released under the [MIT License](./LICENSE). Copyright (c) 2026 [Nguyen Duc Duy](https://github.com/duynguyen1012) · [LinkedIn](https://www.linkedin.com/in/ducduynguyen1012).
