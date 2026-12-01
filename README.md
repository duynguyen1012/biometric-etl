# Holistic Biometric & Multi-Sport ETL Platform

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-GitHub%20Pages-0284C7?logo=githubpages&logoColor=white)](https://duynguyen1012.github.io/biometric-etl/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Interactive%20Dashboard-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![FastMCP](https://img.shields.io/badge/MCP%20Server-5%20Tools%20%7C%202%20Resources%20%7C%202%20Prompts-6366F1)](https://modelcontextprotocol.io/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Docker](https://img.shields.io/badge/Docker-Multi--Stage-2496ED?logo=docker&logoColor=white)](./Dockerfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

🌐 **Language:** **English** | **[Tiếng Việt (Bản giới thiệu chi tiết & dễ hiểu)](./README.vi.md)**  
📐 **BA & QA Engineering Spec:** **[System Specification, SQLite ERD, Sequence Diagram & QA Traceability Matrix](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md)**

> 🚀 **Try the Live Interactive Dashboard right in your browser (zero install, 70 days of anonymized synthetic data):**
> 👉 **[https://duynguyen1012.github.io/biometric-etl/](https://duynguyen1012.github.io/biometric-etl/)**

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/hero-overview.svg" alt="Holistic Biometric & Multi-Sport ETL Platform Overview" width="100%" />
  </a>
</p>

---

## 📖 What Is This Project? (Plain-English Introduction)

Modern smartwatches (Huawei Watch, Garmin, Apple Watch, Coros) record rich physiological signals every single day—**Resting Heart Rate, Nightly Sleep, Daily Steps, Strength/Gym workouts, Badminton matches, Running, Cycling, HIIT, and Pool Swimming**. Yet in practice, everyday athletes and engineers run into three frustrating walls:

1. **Data Silos:** Raw health numbers stay trapped inside closed mobile apps, making it hard to see long-term **Week-over-Week (WoW)** or **Month-over-Month (MoM)** trends across *different* sports combined.
2. **Noisy Wearable Sensors:** Consumer watches occasionally log implausible optical glitches or miscount indoor pool turns (splitting one 25m lap into two phantom halves and inflating pace/distance).
3. **Zero AI Context:** When you ask an AI assistant *"Am I recovered enough for a hard Badminton session tonight, or am I building up sleep debt and fatigue?"*, generic chatbots have to guess because they cannot query your real biometric history.

**`biometric-etl` solves this end-to-end.** It is an automated, production-hardened **Python 3.11+ Data Engineering & AI Analytics Platform** that turns raw daily smartwatch streams into a clean, self-healing **SQLite Data Warehouse**, computes sports-science readiness and workload metrics, and delivers answers through **three live experiences**:

| Experience | What You Can Do With It |
| :--- | :--- |
| **1. Interactive Web Dashboard** (`FastAPI` + `Chart.js`) | Explore your **Readiness Gauge (`0–100`)**, **Multi-Sport Workload Share**, **5-Zone Heart Rate Polarization**, **30-Day RHR & Sleep Baselines**, and **60-Day Fitness vs. Fatigue Curves**—with Weekly (`WoW`) / Monthly (`MoM`) toggles and sport filter chips. |
| **2. Conversational AI Coach** (`FastMCP` Server) | Connect directly to **Claude Desktop, Cursor, or Google Antigravity** over `stdio` or `HTTP` so your AI assistant can query your live database and answer daily training & recovery questions grounded in real numbers. |
| **3. Automated Monday Briefing** (`GitHub Actions` → `Google Drive`) | Every Monday at **`08:15` Vietnam Time (`UTC+7`)**, a scheduled cloud workflow syncs your full week of sleep & workouts and updates clean Markdown/JSON snapshots in your private Google Drive folder for **Gemini Spark** executive briefings. |

---

## 🔄 How Data Flows End-to-End (4-Stage Pipeline)

```mermaid
flowchart LR
    subgraph S1["1. Wearable & Cloud Relay"]
        W["Smartwatch<br/>(Sleep • RHR • Gym • Badminton • Run • Swim)"] -->|"Health Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph S2["2. Resilient ETL & Cleaning"]
        CLIENT["IntervalsClient<br/>(Backoff • Outlier Guard • TZ Sync)"]
        DENOISE["Conditional .FIT Denoiser<br/>(Pool Lap Split-Pair Merger)"]
        DB[("SQLite WAL Warehouse<br/>Idempotent UPSERT + Self-Healing")]
    end

    subgraph S3["3. Sports-Science Engine"]
        ANALYZER["BiometricAnalyzer<br/>Readiness (0–100) • WoW & MoM<br/>Banister CTL/ATL/TSB • 5-Zone HR"]
    end

    subgraph S4["4. Live Consumers"]
        DASH["FastAPI Web Dashboard<br/>& GitHub Pages Demo"]
        MCP["FastMCP Server<br/>(Claude / Cursor / Antigravity)"]
        GDRIVE["Google Drive Sync<br/>(Mon 08:15 UTC+7 → Gemini)"]
    end

    ICU --> CLIENT
    CLIENT -->|"Daily Wellness & All Sports"| DB
    CLIENT -.->|"Only if Pool .FIT Exists"| DENOISE
    DENOISE -.->|"Cleaned True Distance"| DB
    DB --> ANALYZER
    ANALYZER --> DASH
    DB <--> MCP
    ANALYZER --> GDRIVE
```

1. **Extract & Normalize (`src/intervals_client.py`):** Pulls daily wellness and universal multi-sport workouts from Intervals.icu using `httpx` with exponential backoff, jitter, `Retry-After` compliance, `Asia/Ho_Chi_Minh` timezone normalization, and physiological range guards that filter out single-day sensor spikes without failing the batch.
2. **Clean & Persist (`src/swim_debugger.py`, `src/storage.py`):** Upserts records idempotently into SQLite (`wellness_daily`, `activities_all`, `swim_sessions`). Whenever pool swim `.FIT` files exist, an incremental binary parser merges mid-pool accelerometer glitches; if zero swims occur, swim modules stay completely hidden.
3. **Analyze (`src/biometric_analyzer.py`):** Computes a holistic **Readiness Score (`0–100`)**, Z-score deviations against **30-day rolling baselines**, **Week-over-Week (`WoW`)** and adaptive **Month-over-Month (`MoM`)** deltas, **5-Zone HR polarization**, and personal next-day recovery lag correlations.
4. **Serve & Automate (`src/dashboard.py`, `src/mcp_server.py`, `src/drive_exporter.py`):** Powers the FastAPI dashboard, exposes structured tools/resources/prompts via Model Context Protocol (`FastMCP`), and atomically syncs weekly snapshots to Google Drive.

---

## 📊 Plain-Language Guide to Tracked Metrics

You don't need a sports-physiology degree to read the dashboard or reports—here is what each metric means in everyday terms:

| Metric | Plain-English Meaning | How the Platform Uses It |
| :--- | :--- | :--- |
| **Readiness Score (`0–100`)** | Your daily "battery level" (`OPTIMAL`, `NORMAL`, `STRAINED`, `RED_FLAG`). | Combines overnight Resting HR drift, sleep duration/quality, and accumulated workout fatigue to tell you whether to push hard or recover today. |
| **Resting HR (`RHR`) vs. 30d Baseline** | Heartbeats per minute while completely at rest—a sensitive mirror of nervous-system stress, illness, or incomplete recovery. | Compares your 7-day average against your personal 30-day rolling baseline (`±SD` Z-score). A sudden jump of `+3 to +5 bpm` triggers a strain warning. |
| **CTL / ATL / TSB** *(Banister Model)* | • **CTL (Fitness):** 42-day long-term training base.<br>• **ATL (Fatigue):** 7-day short-term tiredness.<br>• **TSB (Form = CTL − ATL):** Net freshness. | Shows whether you are building fitness sustainably (`TSB` between `-10` and `+8`) or digging into an overtraining hole (`TSB ≤ -20`). |
| **ACWR** *(Workload Ratio)* | Ratio of your 7-day acute load (`ATL`) to your 42-day chronic base (`CTL`). | Keeps weekly volume ramps in the safe sweet spot (`0.8 – 1.3`) and flags sudden injury-risk spikes (`> 1.75`). |
| **5-Zone HR Polarization** | Time spent across `Z1 Recovery` → `Z2 Aerobic Base` → `Z3 Tempo` → `Z4 Threshold` → `Z5 Anaerobic Peak`. | Collapses 7-zone Friel wearable arrays into 5 canonical zones to audit whether you have enough easy aerobic base (`Z1–Z2`) vs. high-intensity stress (`Z4–Z5`). |
| **Foster's Monotony & Strain** | Measures how repetitive your daily hard workouts are across the week. | Flags schedules with 4+ consecutive hard days (`≥ 28 ICU Load`) where lack of easy recovery days elevates burnout risk. |
| **Personal Recovery Lag** | How *your* body specifically reacts the morning after hard or late-evening (`≥ 19:00`) workouts. | Pairs historical hard days vs. rest days to quantify your exact next-morning RHR rise (`+Δ bpm`) and late-workout sleep score impact. |
| **True Swim Distance & SWOLF** *(Optional)* | Cleaned pool distance and stroke efficiency (`seconds + strokes` per 25m length, lower is better). | Parses binary ANT+ `.FIT` frames to merge mid-pool turn glitches (`MID_POOL_SPLIT_PAIR`)—automatically hidden when you have `0` swim sessions. |

---

## ⚙️ Production Engineering & Reliability Highlights

Built and operated as a real daily-driver system rather than a prototype script:

- **Fault-Tolerant Ingestion & Privacy Scrubbing:** `IntervalsClient` handles transient HTTP `408/429/5xx` errors with capped `Retry-After` backoff, normalizes mixed `UTC` / local timestamps to prevent `offset-naive vs. offset-aware` crashes, sanitizes out-of-bounds wearable glitches to `None`, and redacts personal `athlete_id` tokens from logs and exceptions.
- **Lock-Free Read Concurrency & Self-Healing SQLite (`WAL`):** Separates `readonly=True` query connections from write transactions so parallel AI MCP tool calls never contend on write locks. Automatically runs `PRAGMA quick_check` to quarantine corrupted cache files (`.corrupt.*.bak`) and rebuild schema cleanly, followed by `PRAGMA wal_checkpoint(TRUNCATE)` for single-file cache safety.
- **Zero-Quota Google Drive Overwrites & Atomic File I/O:** Bypasses GCP Service Account 0-byte creation quotas (`HTTP 403 storageQuotaExceeded`) on personal Google Drive via deterministic fixed-file `files.update()` calls with exponential backoff and socket timeouts. All local `.md`, `.json`, and `.html` exports use temporary sibling files + `os.replace()` for atomic writes.
- **Incremental `.FIT` Caching & Metadata Propagation:** Skips re-downloading binary `.FIT` files for previously analyzed swims (`O(1)` SQLite lookup) while still propagating recalculated `ICU Load` or renamed workout titles onto cached swim records.
- **Defense-in-Depth CI/CD & Container Security:** GitHub Actions CI enforces an automated **Secret, PII & Local-Path Leak Guard**, `ruff` static linting (`0` warnings), **26 unit & integration tests (`87%` coverage)**, end-to-end zero-secret mock smoke runs, and multi-stage non-root Docker builds (`uid 10001`).

---

## 🤖 Conversational AI Integration (FastMCP Server)

[`src/mcp_server.py`](./src/mcp_server.py) implements the **Model Context Protocol (MCP)** over both `stdio` (for local IDE/desktop agents) and `streamable-http` / `sse` (protected by timing-safe `hmac.compare_digest` Bearer authentication).

### Example Natural-Language Questions You Can Ask Your AI
- *"Check my recovery readiness today—did last night's Badminton session elevate my Resting HR?"*
- *"Compare my training volume, calories, and heart-rate load across Strength, Running, and Badminton over the last 30 days."*
- *"Sync my latest 14 days from Intervals.icu and give me a concrete workout plan for the next 7 days."*

*(Smart Freshness Detection: MCP responses include `current_date_vn`, `data_staleness_days`, and `sync_recommended` so the AI agent automatically knows when local SQLite lags behind today and triggers a live sync first!)*

### Exposed MCP Primitives (5 Tools • 2 Resources • 2 Prompts)

| Type | Name | Purpose |
| :--- | :--- | :--- |
| **Tool** | `get_recovery_and_wellness_summary` | Readiness score (`0–100`), recovery status, Banister `CTL/ATL/TSB/ACWR`, 5-zone HR, and `WoW`/`MoM` RHR & sleep trends. |
| **Tool** | `get_multisport_breakdown` | Aggregates sessions, duration, calories, load share `%`, and average/max HR by sport modality vs. the prior window. |
| **Tool** | `get_recent_activities` | Lists individual workouts with optional case-insensitive `sport_type` filter (`Badminton`, `Workout`, `Run`, `Ride`, `HIIT`, `Walk`). |
| **Tool** | `trigger_data_sync` | Pulls latest Intervals.icu data into SQLite with single-flight locking & error isolation (safely blocked in mock mode). |
| **Tool** | `get_cleaned_swim_audit` | Auxiliary tool returning historical `.FIT` pool-swim denoising logs and `MID_POOL_SPLIT_PAIR` audit notes. |
| **Resource** | `biometric://reports/latest-markdown` | Full weekly biometric & multi-sport Markdown report rendered directly from SQLite. |
| **Resource** | `biometric://reports/latest-json` | Structured `WeeklySnapshot` JSON payload for deterministic LLM grounding. |
| **Prompt** | `weekly_coaching_briefing` | Sports-science coaching prompt pre-loaded with live readiness, `TSB`, and 7-day multi-sport workload context. |
| **Prompt** | `multisport_training_and_recovery_audit` | Audits cardio vs. strength balance, glycolytic strain, and `ACWR` overtraining risk. |

<details>
<summary><strong>🔌 Click to view Claude Desktop / Cursor / Antigravity <code>mcp_config.json</code> snippet</strong></summary>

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
*(On Windows, point `"command"` to `...\\.venv\\Scripts\\python.exe`.)*
</details>

---

## 🚀 30-Second Quick Start (Zero API Keys Required)

You can run the entire ETL pipeline, test suite, interactive web dashboard, and MCP server immediately using built-in **70-day synthetic multi-sport data (`--mock`)**:

### Option A: Local Python Virtual Environment

```bash
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt

# 1. Run linter & full 26-test suite with coverage
ruff check src tests
pytest -v --cov=src

# 2. Run 70-day end-to-end mock ETL pipeline (generates local Markdown & JSON reports)
python -m src.main --mock --dry-run --days 70

# 3. Export standalone interactive HTML dashboard
python -m src.main --export-demo-dashboard docs/index.html

# 4. Launch live FastAPI Web Dashboard at http://localhost:8000
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000

# 5. Launch FastMCP Server (stdio default, or Streamable HTTP on port 8080)
python -m src.mcp_server
python -m src.mcp_server --transport streamable-http --port 8080
```

### Option B: Docker Compose (Dashboard + HTTP MCP Server + Batch Worker)

```bash
cp .env.example .env

# Seed 70 days of synthetic multi-sport data into the shared Docker volume, then launch services:
docker compose run --rm etl python -m src.main --mock --dry-run --days 70 --db-path /app/data/biometric_history.db
docker compose up -d dashboard mcp-server

# Web Dashboard: http://localhost:8000  |  MCP Health Probe: http://localhost:8080/health
```

---

## 🔐 Connecting Your Own Smartwatch Data (Production Setup)

1. Copy `.env.example` to `.env` (gitignored by default and protected by CI secret scanning).
2. In **Intervals.icu** (*Settings → Developer Settings*), copy your **Athlete ID** and **Personal API Key** into `.env`:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `INTERVALS_ATHLETE_ID` | `""` | Your Intervals.icu Athlete ID (e.g., `i000000`) |
| `INTERVALS_API_KEY` | `""` | Your Intervals.icu personal developer API key |
| `SQLITE_DB_PATH` | `data/biometric_history.db` | Path to local SQLite warehouse |
| `LOCAL_EXPORT_DIR` | `data/exports` | Output folder for weekly Markdown & JSON snapshots |
| `GDRIVE_FOLDER_ID` | `""` | *(Optional)* Shared Google Drive folder ID for weekly cloud sync |
| `GDRIVE_SERVICE_ACCOUNT_FILE` | `""` | *(Optional)* Local path to GCP Service Account JSON key |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | `""` | *(Optional)* Raw or Base64 Service Account JSON (for GitHub Actions Secrets) |
| `MCP_AUTH_TOKEN` | `""` | *(Optional)* Bearer token securing HTTP/SSE MCP endpoints |
| `BIOMETRIC_MOCK_MODE` | `false` | Set `true` to block live external sync mutations in demo environments |
| `ALERT_WEBHOOK_URL` | `""` | *(Optional)* Discord or Telegram webhook URL for CI cron failure alerts |

3. Run a live sync locally (`python -m src.main --days 70 --dry-run`) or configure the repository secrets in GitHub (*Settings → Secrets and variables → Actions*) for automated Monday `08:15 UTC+7` cloud execution.

---

## 🗂️ Project Architecture & File Layout

```text
biometric-etl/
├── .github/workflows/
│   ├── ci.yml                     # PII/Secret/Path guard + Ruff + Pytest (--cov) + E2E smoke check
│   └── weekly_etl.yml             # Scheduled Monday 08:15 UTC+7 ETL + Discord/Telegram failure alert
├── docs/
│   ├── assets/hero-overview.svg   # Crisp vector overview diagram for documentation
│   └── index.html                 # Zero-backend interactive demo dashboard (GitHub Pages)
├── src/
│   ├── config.py                  # Validated Pydantic Settings v2 & credential guards
│   ├── models.py                  # Domain schemas (Wellness, ActivityRecord, WeeklySnapshot)
│   ├── intervals_client.py        # Resilient Intervals.icu REST client, TZ sync & outlier sanitization
│   ├── biometric_analyzer.py      # Readiness engine, 30d Z-scores, WoW/MoM, 5-Zone HR & recovery lag
│   ├── storage.py                 # Concurrent SQLite WAL repository, self-healing check & auto-migrations
│   ├── drive_exporter.py          # Markdown/JSON renderer, atomic file writer & Google Drive retry sync
│   ├── mcp_server.py              # FastMCP server (5 Tools, 2 Resources, 2 Prompts + Bearer Auth)
│   ├── dashboard.py               # FastAPI + Chart.js multi-sport UI & static HTML exporter
│   ├── swim_debugger.py           # Conditional binary ANT+ .FIT pool-lap denoiser module
│   └── main.py                    # CLI orchestrator (--mock, --dry-run, --include-monthly, --force-refresh-swim)
├── tests/
│   ├── test_biometric_analyzer.py # Readiness, WoW/MoM, DB corruption self-healing & Drive retry tests
│   ├── test_mcp_and_dashboard.py  # FastMCP pillars, stdio JSON-RPC, staleness & XSS/UI safety tests
│   └── test_swim_debugger.py      # Binary .FIT parser, split-pair merge & edge-case ingestion tests
├── Dockerfile                     # Multi-stage python:3.11-slim + tzdata + non-root appuser
├── docker-compose.yml             # Orchestrates batch etl, dashboard (:8000), and mcp-server (:8080)
├── pyproject.toml                 # PEP 621 package metadata, CLI scripts, pytest & ruff configuration
├── README.md                      # English documentation
├── README.vi.md                   # Detailed Vietnamese documentation
└── LICENSE                        # MIT License
```

---

## 📄 License

Released under the [MIT License](./LICENSE). Copyright (c) 2026 Nguyen Duc Duy.
