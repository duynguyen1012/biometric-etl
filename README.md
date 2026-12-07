<div align="center">

# Personal Biometric & Multi-Sport ETL Pipeline (`biometric-etl`)

**Resilient Python 3.11+ Health & Multi-Sport Data Pipeline with 4-Table SQLite WAL Warehouse, Self-Healing Corruption Recovery, FastAPI + Chart.js Analytics Dashboard, and FastMCP AI Server**

[![CI Pipeline](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml/badge.svg)](https://github.com/duynguyen1012/biometric-etl/actions/workflows/ci.yml)
[![Pytest Coverage](https://img.shields.io/badge/Pytest-30%2F30_PASS_%7C_92%25_Coverage-2ea043?logo=pytest&logoColor=white)](./tests/)
[![CI Coverage Gate](https://img.shields.io/badge/CI_Gate-%3E%3D_90%25_Required-0ea5e9?logo=githubactions&logoColor=white)](./.github/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981.svg)](./LICENSE)

<p>
  <a href="https://duynguyen1012.github.io/biometric-etl/"><img src="https://img.shields.io/badge/📊_Live_Dashboard-70--Day_Demo-2563EB?style=for-the-badge" alt="Live Dashboard" /></a>
  <a href="https://duynguyen1012.github.io/biometric-etl/api.html"><img src="https://img.shields.io/badge/⚡_OpenAPI_Docs-Swagger_UI-0284C7?style=for-the-badge" alt="OpenAPI Swagger UI" /></a>
  <a href="./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md"><img src="https://img.shields.io/badge/📐_ERD_%26_QA_Spec-7_FR_•_4_NFR_•_Sequence_•_RTM-0F172A?style=for-the-badge" alt="ERD and QA Spec" /></a>
  <a href="./tests/"><img src="https://img.shields.io/badge/🧪_Test_Suite-30_Pytest_Specs-059669?style=for-the-badge" alt="Pytest Suite" /></a>
  <a href="./.github/workflows/ci.yml"><img src="https://img.shields.io/badge/🛡️_Secret_%26_PII_Guard-0_Violations-7C3AED?style=for-the-badge" alt="CI Secret Guard" /></a>
</p>

<p>
  <strong>Language:</strong> <a href="./README.md"><strong>English</strong></a> · <a href="./README.vi.md"><strong>Tiếng Việt</strong></a>
</p>

</div>

---

## 30-Second Engineering & QA Evidence Summary

| Verification Layer | Measured Result (Live Codebase) | What Is Proven & Enforced in CI | Source / Artifact |
| :--- | :--- | :--- | :--- |
| **Pytest Automated Suite** | **`30 / 30 PASS`** (`92%` Coverage) | `2,770+` statements audited across `11` modules with strict `--cov-fail-under=90` CI failure gate + Activity/Biometric Anomaly Guard tests | [`tests/`](./tests/) · [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) |
| **Static Analysis & Secret Guard** | **`0` Warnings · `0` Leaks** | `ruff check src tests` + regex CI guard blocking `.env`, `.db`, private keys, cloud tokens, PII emails & local user paths | [`.github/workflows/ci.yml`](./.github/workflows/ci.yml) |
| **SQLite `WAL` Data Warehouse** | **`4` Relational Tables (`UPSERT`)** | `wellness_daily`, `activities_all`, `swim_sessions`, `swim_laps` (`ON DELETE CASCADE`), `readonly=True` query isolation & `PRAGMA quick_check` self-healing | [`src/storage.py`](./src/storage.py) · [`SYSTEM_SPEC_AND_QA_STRATEGY.md`](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md) |
| **End-to-End Mock Pipeline** | **`70` Simulated Multi-Sport Days** | Zero-secret `--mock --dry-run --days 70` smoke run verifying Markdown/JSON atomic exports & static HTML parity | [`src/main.py`](./src/main.py) |
| **FastMCP AI Server** | **`5` Tools · `2` Resources · `2` Prompts** | Tested over in-memory client, `stdio` JSON-RPC subprocess, and HTTP Bearer auth (`hmac.compare_digest`) | [`src/mcp_server.py`](./src/mcp_server.py) · [`tests/test_mcp_and_dashboard.py`](./tests/test_mcp_and_dashboard.py) |
| **System Architecture Spec** | **`7` FRs · `4` NFRs · `ERD` · `RTM`** | Full boundary validation rules, Sequence Diagram, sensor outlier bounds & test traceability matrix | [`docs/SYSTEM_SPEC_AND_QA_STRATEGY.md`](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md) |

---

## Security, Privacy & Reliability Proof

### 1. Automated PII / API Key Leak Guard & Endpoint Token Redaction

- **CI Secret & PII Gate (`.github/workflows/ci.yml`):** Runs before Pytest on every push/PR across all `git ls-files`, immediately failing the build if any `.env`, `.db`/`.sqlite`, private key header, GitHub/GCP token (`ghp_*`, `AIza*`), personal email, or absolute workstation home-directory path is committed.
- **Runtime Secret Isolation & Log Redaction (`src/config.py` & `src/intervals_client.py`):** API keys are wrapped in Pydantic `SecretStr`, HTTP MCP endpoints verify Bearer tokens via constant-time `hmac.compare_digest`, Dashboard HTML outputs are XSS-tested (`test_dashboard_html_xss_and_filter_attribute_safety`), and `athlete_id` is scrubbed from every logged or raised URL:

```python
# src/intervals_client.py — Redacts personal athlete_id before logging warnings or raising IntervalsAPIError
def _redact_url(self, url: str) -> str:
    """Redact personal athlete ID from logged or raised endpoint paths."""
    if self.athlete_id and self.athlete_id in url:
        return url.replace(self.athlete_id, "<athlete>")
    return url
```

### 2. HTTP `408 / 429 / 5xx` Retry Backoff with Capped `Retry-After`

- **Fault-Tolerant Ingestion (`src/intervals_client.py` & `src/drive_exporter.py`):** Transient HTTP errors (`408`, `429`, `500`, `502`, `503`, `504`) and `httpx.TimeoutException` / `NetworkError` trigger exponential backoff with jitter while capping upstream `Retry-After` headers at `30.0s` so stalled servers cannot hang cron jobs:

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

- **Verified by:** `test_intervals_client_edge_cases_timezone_glitches_and_bad_archives` (`tests/test_swim_debugger.py`) and `test_drive_exporter_transient_retry_and_markdown_pipe_escaping` (`tests/test_biometric_analyzer.py`).

### 3. SQLite `WAL` Corruption Self-Healing (`PRAGMA quick_check`) & Idempotent `UPSERT`

- **Self-Healing Warehouse (`src/storage.py`):** If power loss or disk corruption damages the SQLite file, `BiometricStorage` detects failure via `PRAGMA quick_check;`, quarantines the damaged database to `.corrupt.<UTC_TIMESTAMP>.bak` (removing stale `-wal`/`-shm` sidecars), and rebuilds a clean `WAL` schema automatically.
- **Idempotent Multi-Run `UPSERT`:** Repeated syncs over overlapping 70-day windows update existing primary keys (`ON CONFLICT(date) DO UPDATE`, `ON CONFLICT(activity_id) DO UPDATE`) with zero duplicate rows:

```python
# tests/test_biometric_analyzer.py — Verifies corruption quarantine + rebuild & idempotent UPSERT
def test_sqlite_corruption_self_healing_and_swim_metadata_sync(tmp_path: Path) -> None:
    corrupt_db = tmp_path / "corrupt_cache.db"
    corrupt_db.write_bytes(b"CORRUPTED_NON_SQLITE_BINARY_GARBAGE_HEADER_12345")

    storage = BiometricStorage(corrupt_db)
    assert storage.verify_or_recover_db() is True
    backups = list(tmp_path.glob("corrupt_cache.db.corrupt.*.bak"))
    assert len(backups) == 1  # Corrupted file safely quarantined; fresh WAL schema operational
```

---

## Visual Evidence: Dashboard, 4-Table ERD, Pytest Gate & FastMCP Output

<p align="center">
  <a href="https://duynguyen1012.github.io/biometric-etl/">
    <img src="./docs/assets/dashboard-preview.jpg" alt="Biometric & Multi-Sport Live Analytics Dashboard Preview" width="100%" />
  </a>
</p>
<p align="center"><sub>Interactive <code>FastAPI + Chart.js</code> Dashboard (<a href="https://duynguyen1012.github.io/biometric-etl/">Live 70-Day Demo</a>): Readiness (<code>0–100</code>), Multi-Sport workload breakdown, 5-Zone HR polarization, and 60-day Fitness vs. Fatigue curves.</sub></p>

<p align="center">
  <img src="./docs/screenshots/sqlite-erd-4tables.png" alt="4-Table SQLite WAL Entity-Relationship Diagram" width="100%" />
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">Ruff + Pytest Coverage Gate (29/29 PASS · 91%)</h4>
      <img src="./docs/screenshots/pytest-coverage-gate.png" alt="Pytest 29 passed and 91% coverage output with --cov-fail-under=90" width="100%" />
      <p align="center"><sub>Real test execution across <code>2,646</code> statements enforcing <code>--cov-fail-under=90</code>.</sub></p>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">Live FastMCP Server JSON Tool Response</h4>
      <img src="./docs/screenshots/fastmcp-json-response.png" alt="FastMCP Server get_recovery_and_wellness_summary JSON Output" width="100%" />
      <p align="center"><sub>Real structured JSON returned by <code>get_recovery_and_wellness_summary</code> over a readonly SQLite connection.</sub></p>
    </td>
  </tr>
</table>

---

## Architecture & 4-Stage Data Flow

<p align="center">
  <img src="./docs/assets/hero-overview.svg" alt="Biometric & Multi-Sport ETL Architecture Overview" width="100%" />
</p>

```mermaid
flowchart LR
    subgraph S1["1. Wearable & API Source"]
        W["Smartwatch<br/>(Sleep • RHR • Gym • Badminton • Run • Swim)"] -->|"Sync"| ICU["Intervals.icu<br/>REST API v1"]
    end

    subgraph S2["2. ETL & Cleaning"]
        CLIENT["IntervalsClient<br/>(Retry Backoff • Outlier Filter • VN TZ)"]
        DENOISE["Optional .FIT Denoiser<br/>(Pool Lap Split-Pair Merger)"]
        DB[("SQLite WAL Warehouse (4 Tables)<br/>Idempotent UPSERT + PRAGMA quick_check")]
    end

    subgraph S3["3. Analytics Engine"]
        ANALYZER["BiometricAnalyzer<br/>Readiness (0–100) • WoW & MoM<br/>Banister CTL/ATL/TSB • 5-Zone HR"]
    end

    subgraph S4["4. Serving & Automation"]
        DASH["FastAPI Dashboard<br/>& GitHub Pages Demo"]
        MCP["FastMCP Server<br/>(5 Tools • 2 Resources • 2 Prompts)"]
        GDRIVE["Google Drive Sync<br/>(Mon 08:15 UTC+7)"]
    end

    ICU --> CLIENT
    CLIENT -->|"Pydantic v2 Validated"| DB
    CLIENT -.->|"If Pool .FIT Exists"| DENOISE -.-> DB
    DB --> ANALYZER --> DASH
    DB <-->|"readonly=True"| MCP
    ANALYZER --> GDRIVE
```

1. **Extract & Normalize (`src/intervals_client.py`, `src/models.py`):** Pulls wellness and multi-sport workouts via `httpx`, normalizes timestamps to `Asia/Ho_Chi_Minh`, and sanitizes out-of-range optical sensor spikes (`RHR < 25`, `HRV > 300`, `SpO2 > 100%`) to `None` via **Pydantic v2** validators without aborting the batch.
2. **Clean & Persist (`src/storage.py`, `src/swim_debugger.py`):** Stores records idempotently in SQLite `WAL` (`wellness_daily`, `activities_all`, `swim_sessions`, `swim_laps`). Optional binary `.FIT` parser merges mid-pool split laps (`MID_POOL_SPLIT_PAIR`) and stays hidden when swim count is `0`.
3. **Analyze (`src/biometric_analyzer.py`):** Computes Readiness (`0–100`), 30-day rolling Z-scores, `WoW`/`MoM` comparisons, Banister `CTL/ATL/TSB/ACWR`, 5-zone HR distribution, Foster monotony/strain, and post-workout morning RHR lag.
4. **Serve & Sync (`src/dashboard.py`, `src/mcp_server.py`, `src/drive_exporter.py`):** Serves FastAPI + Chart.js visuals, exposes live data to Claude/Cursor/Antigravity via **FastMCP** (including `data_staleness_days` & `sync_recommended`), and updates Google Drive snapshots atomically (`files.update`).

---

## FastMCP Server Interface (`src/mcp_server.py`)

| Type | Name | Description |
| :--- | :--- | :--- |
| **Tool** | `get_recovery_and_wellness_summary` | Readiness (`0–100`), status flags, Banister `CTL/ATL/TSB/ACWR`, 5-zone HR, and `WoW`/`MoM` RHR & sleep deltas. |
| **Tool** | `get_multisport_breakdown` | Sessions, duration, calories, load share `%`, and HR stats grouped by sport against the prior window. |
| **Tool** | `get_recent_activities` | Recent workouts with case-insensitive `sport_type` filter (`Badminton`, `Workout`, `Run`, `Ride`, `HIIT`, `Walk`). |
| **Tool** | `trigger_data_sync` | Pulls latest Intervals.icu records into SQLite with lock protection (safely blocked when `BIOMETRIC_MOCK_MODE=true`). |
| **Tool** | `get_cleaned_swim_audit` | Returns `.FIT` pool-swim denoising logs and `MID_POOL_SPLIT_PAIR` audit entries. |
| **Resource** | `biometric://reports/latest-markdown` | Latest weekly biometric & multi-sport Markdown report rendered from SQLite. |
| **Resource** | `biometric://reports/latest-json` | Canonical `WeeklySnapshot` JSON payload for deterministic LLM Q&A. |
| **Prompt** | `weekly_coaching_briefing` | Pre-filled weekly recovery & training review prompt grounded in SQLite metrics. |
| **Prompt** | `multisport_training_and_recovery_audit` | Audits cardio/strength balance, high-intensity polarization, and `ACWR` spike risk. |

---

## Quick Start (Zero API Keys Required via Docker or `--mock`)

```bash
# Option A: Run Live FastAPI Dashboard + Swagger UI (/docs) in 1 Docker command via GHCR (no clone needed)
docker run --rm -p 8000:8000 -e BIOMETRIC_MOCK_MODE=true \
  ghcr.io/duynguyen1012/biometric-etl:latest \
  uvicorn src.dashboard:app --host 0.0.0.0 --port 8000

# Option B: Clone & run full Python + Pytest suite locally
git clone https://github.com/duynguyen1012/biometric-etl.git
cd biometric-etl

python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 1. Lint & run all 29 Pytest specs with >=90% coverage gate
ruff check src tests
pytest -v --cov=src --cov-report=term-missing --cov-fail-under=90

# 2. Run 70-day mock ETL pipeline (writes atomic Markdown & JSON reports)
python -m src.main --mock --dry-run --days 70

# 3. Launch FastAPI Dashboard (http://localhost:8000) or FastMCP Server
BIOMETRIC_MOCK_MODE=true SQLITE_DB_PATH=data/mock_biometric_history.db uvicorn src.dashboard:app --port 8000
python -m src.mcp_server --transport streamable-http --port 8080
```

> **Live Smartwatch Setup & Environment Variables:** Copy `.env.example` to `.env` (gitignored) and set `INTERVALS_ATHLETE_ID` + `INTERVALS_API_KEY`. Full configuration and schema details are documented in [`docs/SYSTEM_SPEC_AND_QA_STRATEGY.md`](./docs/SYSTEM_SPEC_AND_QA_STRATEGY.md).

---

## License

Released under the [MIT License](./LICENSE). Built & tested by **Nguyen Duc Duy** (*Python Backend / System Engineer & QA Automation* · [@duynguyen1012](https://github.com/duynguyen1012) · [LinkedIn](https://www.linkedin.com/in/ducduynguyen1012)).
