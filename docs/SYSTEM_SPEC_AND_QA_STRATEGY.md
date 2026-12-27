# System Specification, Data Architecture & QA Strategy

> **Document Role:** System Architecture, Data Engineering & QA Specification  
> **System:** Biometric & Multi-Sport ETL Pipeline (`biometric-etl`)  
> **Author:** Nguyen Duc Duy

---

## 1. Business Problem & Stakeholder Context

| Dimension | Specification |
| :--- | :--- |
| **Problem Statement** | Consumer wearables isolate daily recovery metrics (`Resting HR`, `Sleep`, `Steps`) and multi-sport workouts (`Strength`, `Badminton`, `Run`, `Ride`, `HIIT`, `Swim`) inside mobile silos, suffer from raw sensor noise, and cannot be queried deterministically by AI assistants. |
| **Target Personas** | **1. Everyday Multi-Sport Athlete:** Needs an objective daily readiness score (`0–100`) and workload balance (`WoW` / `MoM`) across diverse sports.<br/>**2. AI Coaching Agent (`Claude` / `Cursor` / `Antigravity`):** Requires structured, schema-validated tools and staleness metadata via `FastMCP`.<br/>**3. Automated Weekly Briefing Consumer (`Gemini Spark`):** Reads canonical Markdown/JSON snapshots from Google Drive (`02:23 UTC+7` Monday GitHub backup cron + `07:30`/`21:30` daily local sync). |
| **Success Metrics (KPIs)** | • `100%` idempotent multi-run ingestion (zero duplicate workouts or laps).<br/>• `≥ 90%` automated test coverage enforced on every CI push (`91.2%` across `37` Pytest cases).<br/>• `0` unhandled crashes on single-day wearable sensor spikes, AES-encrypted archives, or corrupted `.FIT` streams.<br/>• `0` personal PII/secret leaks across public repository history and CI artifacts. |

---

## 2. Functional & Non-Functional Requirements

### 2.1. Functional Requirements (`FR`)

| ID | Requirement Summary | Acceptance Criteria |
| :--- | :--- | :--- |
| `FR-01` | **Multi-Sport & Wellness Ingestion** | Fetch daily wellness and universal activity records over configurable date windows from `Intervals.icu REST API v1`, normalizing all timestamps to `Asia/Ho_Chi_Minh`. |
| `FR-02` | **Conditional `.FIT` Swim Denoising** | Parse ANT+ `length` / `lap` frames when pool swims exist; merge mid-pool accelerometer split pairs (`MID_POOL_SPLIT_PAIR`) and hide all swim UI/report modules when `0` swims occur. |
| `FR-03` | **Idempotent Warehouse Persistence** | Upsert daily wellness, multi-sport workouts, and cleaned swim laps into SQLite without duplicating records across repeated syncs; propagate updated metadata to cached swims. |
| `FR-04` | **Multi-Horizon KPI, Noise Filter & Readiness Engine** | Compute `Readiness Score (0–100)`, IQR-winsorized `30d Rolling Z-Scores`, `WoW` deltas, adaptive `MoM` windows (Calendar Month on First Monday vs. Rolling 30d), `5-Zone HR Polarization`, `Foster Monotony/Strain`, personal next-day `RHR` lag, `stress_score` readiness weighting, plus Anomaly Guard (`SLEEP_DATA_INCOMPLETE_GLITCH`, single-day `RHR_DAILY_OUTLIER_SPIKE` isolation, acute `HRV_DAILY_OUTLIER_DROP`, `HIIT_LOW_INTENSITY_MISMATCH`, `WORKOUT_EXCESSIVE_IDLE_TIME`, `OVERLAPPING_DUPLICATE_WORKOUT`). |
| `FR-04b` | **Huawei Health v17 Deep-Metric Import & Merge** | Parse Huawei Privacy Export v17 JSON schemas (`type=500044` RMSSD, `700013` nocturnal `SLEEP_DETAILS`, `type=9` minute-level stages excluding `NOON` naps, `400021` SpO2, `500026` TruRelax Stress, `500024` daily-min RHR, `400028` VO2Max, `8` weight); skip WinZip-AES archives safely; preserve deep fields & clean nocturnal sleep totals via SQL `COALESCE`/`CASE` during daily API syncs. |
| `FR-05` | **Headless Google Drive Full-History Export** | Atomically generate Markdown/JSON snapshots embedding full SQLite history (`data_coverage`, `wellness_history_full`, `activities_history_full`), overwrite fixed files in Google Drive (`files.update`) to bypass GCP Service Account 0-byte creation quotas, and verify post-upload `md5Checksum` equality. |
| `FR-06` | **Conversational MCP Server** | Expose 5 Tools, 2 Resources, and 2 Prompts over `stdio` and `streamable-http` / `sse` with staleness flags (`sync_recommended`) and optional timing-safe Bearer authentication. |
| `FR-07` | **Interactive KPI Dashboard & Static Demo** | Serve live analytics via `FastAPI + Chart.js` (`WoW`/`MoM` toggle, sport filter chips, live refresh) and export a zero-backend anonymized HTML demo (`--export-demo-dashboard`). |

### 2.2. Non-Functional Requirements (`NFR`)

| ID | Category | Specification |
| :--- | :--- | :--- |
| `NFR-01` | **Resilience & Fault Tolerance** | Exponential backoff + jitter + capped `Retry-After` (`≤ 30s`) on HTTP `408/429/5xx` and socket timeouts across both Intervals.icu and Google Drive APIs. |
| `NFR-02` | **Concurrency & Self-Healing** | SQLite `WAL` mode with lock-free `readonly=True` connections for parallel MCP queries, plus automatic `PRAGMA quick_check` corruption quarantine (`.corrupt.*.bak`) and schema rebuild. |
| `NFR-03` | **Security & Privacy-by-Design** | Redact `athlete_id` from exceptions/logs, suppress personal figures in public CI logs, escape HTML/Markdown injection vectors, and block secret/path leaks in CI. |
| `NFR-04` | **Zero-Downtime Schema Evolution** | Inspect `PRAGMA table_info` at startup to auto-migrate legacy SQLite files in place without manual DDL scripts. |

---

## 3. Relational Data Model (SQLite ERD)

```mermaid
erDiagram
    WELLNESS_DAILY {
        TEXT date PK "ISO-8601 YYYY-MM-DD"
        REAL rhr_bpm "25.0 .. 220.0 bpm"
        REAL sleep_total_min "0.0 .. 1440.0 min"
        REAL sleep_score "0.0 .. 100.0"
        INTEGER sleep_quality "1 (Great) .. 4 (Poor)"
        INTEGER steps ">= 0"
        REAL vo2max "10.0 .. 100.0 ml/kg/min"
        REAL weight_kg "20.0 .. 250.0 kg"
        REAL ctl "42d Chronic Load"
        REAL atl "7d Acute Load"
        REAL ramp_rate "Fitness ramp"
        REAL hrv_ms "Optional rMSSD (0..300)"
        REAL sleep_n3_min "Optional deep sleep (min)"
        REAL sleep_rem_min "Optional REM sleep (min)"
        REAL sleep_light_min "Optional light sleep (min)"
        REAL spo2_pct "Optional SpO2 (50..100)"
        REAL stress_score "Optional TruRelax stress (0..100)"
        TEXT updated_at "UTC ISO timestamp"
    }

    ACTIVITIES_ALL {
        TEXT activity_id PK "Upstream Intervals ID"
        TEXT start_date_local "Local VN timestamp"
        TEXT activity_date "Indexed YYYY-MM-DD"
        TEXT type "Workout, Badminton, Run, Ride, Swim..."
        TEXT name "Session title"
        REAL moving_time_sec ">= 0.0 sec"
        REAL elapsed_time_sec "Optional total elapsed sec"
        REAL distance_m "Reconciled true distance"
        REAL calories "Active kcal"
        REAL avg_hr "25.0 .. 240.0 bpm"
        REAL max_hr "25.0 .. 250.0 bpm"
        REAL icu_training_load "HRSS / Training Load"
        REAL trimp "Impulse score"
        TEXT source "Upstream source (e.g. HUAWEI)"
        TEXT device_name "Watch model (e.g. HUAWEI NIKI)"
        REAL average_speed_mps "Optional speed (m/s)"
        REAL elevation_gain_m "Optional gain (m)"
        REAL avg_cadence "Optional cadence"
        INTEGER hr_recovery_bpm "Optional 1-min HRR (bpm)"
        TEXT hr_zones_json "Canonical 5-zone array [Z1..Z5]"
        TEXT updated_at "UTC ISO timestamp"
    }

    SWIM_SESSIONS ||--o{ SWIM_LAPS : "contains (ON DELETE CASCADE)"

    SWIM_SESSIONS {
        TEXT activity_id PK "Matches ACTIVITIES_ALL.activity_id"
        TEXT session_date "Indexed YYYY-MM-DD"
        REAL pool_length_m "Default 25.0m"
        TEXT primary_stroke "breaststroke, freestyle..."
        TEXT data_source "fit_file | api_fallback | mock"
        REAL raw_distance_m "Watch reported distance"
        REAL true_distance_m "Post-denoising distance"
        INTEGER valid_laps_count "Verified lengths"
        INTEGER phantom_laps_count "Filtered sensor glitches"
        REAL true_swolf "Pure swimming efficiency"
        TEXT session_json "Full serialized CleanedSwimSession"
        TEXT updated_at "UTC ISO timestamp"
    }

    SWIM_LAPS {
        TEXT activity_id PK, FK "References SWIM_SESSIONS"
        INTEGER lap_index PK "1-based sequence"
        INTEGER is_active "1=Swim, 0=Rest"
        INTEGER is_phantom "1=Anomaly filtered"
        TEXT anomaly_reason "DURATION_TOO_SHORT | MID_POOL_SPLIT_PAIR..."
        REAL distance_m "Length distance"
        REAL duration_sec "Length timer"
        INTEGER strokes "Cycle count"
        TEXT stroke_type "Detected style"
    }
```

---

## 4. End-to-End Sync & AI Query Sequence

```mermaid
sequenceDiagram
    autonumber
    actor User as Athlete / AI User
    participant MCP as FastMCP / Dashboard API
    participant DB as SQLite WAL Warehouse
    participant ICU as Intervals.icu API
    participant GD as Google Drive API

    User->>MCP: Ask daily readiness & multi-sport status
    MCP->>DB: Readonly SELECT (latest_recorded_date & 70d window)
    DB-->>MCP: Historical records + staleness delta
    alt sync_recommended == True (DB lags current_date_vn)
        MCP->>ICU: GET /wellness & /activities (with Retry/Backoff)
        ICU-->>MCP: JSON payloads (+ binary .FIT for uncached swims)
        MCP->>MCP: Sanitize sensor bounds, normalize VN TZ & denoise .FIT
        MCP->>DB: Atomic UPSERT + sync swim metadata + WAL checkpoint(TRUNCATE)
        opt Scheduled Monday 02:23 UTC+7 / Daily 07:30 & 21:30 or sync_gdrive=True
            MCP->>GD: files.list() -> files.update() (with 429/5xx retry + MD5 verify)
            GD-->>MCP: Updated Markdown & full-history JSON (md5Checksum verified)
        end
    end
    MCP-->>User: Grounded Readiness (0–100), WoW/MoM KPIs & Coaching Plan
```

---

## 5. Data Quality & Boundary Validation Rules

To prevent a single corrupted smartwatch sync from aborting a 70-day batch, `IntervalsClient` and `Pydantic v2` enforce two-stage validation (out-of-range wearable fields are logged and sanitized to `None` before domain model construction):

| Field / Signal | Valid Domain Bound | Anomaly Handling Behavior |
| :--- | :---: | :--- |
| `restingHR` (`rhr_bpm`) | `25.0 – 220.0 bpm` | Values `≤ 0` or `< 25` (wrist-off optical drop) sanitized to `None`; other fields on same day preserved. |
| `sleep_total_min` / stages | `0.0 – 1440.0 min` | Caps at physical 24h ceiling; fragments `< 150 min` with no `sleepScore` flagged `SLEEP_DATA_INCOMPLETE_GLITCH` and excluded from night-sleep averages. |
| Single-day `rhr_bpm` spike | `> +8.0 bpm` vs 30d IQR baseline | Flagged `RHR_DAILY_OUTLIER_SPIKE`; isolated from `avg_7d` **only** when exactly 1 day spikes (2+ elevated days preserved to detect real illness/fever). |
| `hrv_ms` (`rMSSD`) | `0.1 – 300.0 ms` | Optical spikes `> 300 ms` nulled; acute daily drops `≤ -20%` (or `z ≤ -1.8` & `≤ -15%`) flagged `HRV_DAILY_OUTLIER_DROP`. |
| `stress_score` | `1.0 – 100.0` | Huawei `type=500026` prioritized over `type=11` (`calibFlag=1` filtered); 7d `≥ 45` flags `STRESS_ELEVATED`, `≤ 25` grants `STRESS_LOW_RECOVERED`. |
| `spo2_pct` | `50.0 – 100.0 %` | Readings `< 50%` or `> 100%` discarded as sensor noise; `type=400021` prioritized over `type=16` to avoid double-counting. |
| `vo2max` / `weight_kg` | `10–100` / `20–250 kg` | Out-of-bounds manual typos nulled safely. |
| Empty Shell Workouts | `duration=0 & dist=0 & load=0` | Planned/deleted zero-metric placeholders skipped automatically. |
| `.FIT` Archive Stream | `≤ 50 MB`, valid `.FIT` / `GZIP` / `ZIP` | Corrupted `.gz`, empty `.zip` (`PK\x05\x06`), or oversized streams fall back cleanly to JSON intervals. |
| 25m Pool Swim Length | `≥ 12.5s`, style-aware min strokes | Consecutive fast halves (`< 58%` median) merged via `MID_POOL_SPLIT_PAIR` preserving total time & strokes. |

---

## 6. Requirements Traceability Matrix (RTM) & Automated QA Suite

Every core requirement and production failure mode is verified automatically on every commit in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml):

| Requirement / Failure Scenario | Test Type | Automated Pytest Verification (`tests/`) |
| :--- | :---: | :--- |
| `FR-01`, `NFR-01` — HTTP `429 Retry-After`, Huawei null-HRV schema & JSON fallback | Integration | `test_swim_debugger.py::test_intervals_client_huawei_wellness_and_json_fallback` |
| `FR-01`, `NFR-03` — Mixed UTC/local timestamps, sensor spike sanitization, corrupt `.gz`/empty `.zip` & ID redaction | Edge-Case / Security | `test_swim_debugger.py::test_intervals_client_edge_cases_timezone_glitches_and_bad_archives` |
| `FR-02` — Binary ANT+ `.FIT` parsing, breaststroke glide rules & `MID_POOL_SPLIT_PAIR` exact time/stroke conservation | Unit / Domain | `test_swim_debugger.py::test_parse_gzipped_fit_binary_and_filter_phantom_laps`<br/>`test_swim_debugger.py::test_huawei_breaststroke_1100m_to_1000m_exact_filtering`<br/>`test_swim_debugger.py::test_split_pair_merge_preserves_exact_total_time_and_strokes` |
| `FR-02`, `FR-07` — Zero-swim conditional hiding across Markdown reports & Web Dashboard | Functional / UI | `test_biometric_analyzer.py::test_zero_swim_sessions_completely_hides_swim_sections_and_prompts`<br/>`test_mcp_and_dashboard.py::test_dashboard_zero_swims_hides_optional_swim_panel` |
| `FR-03`, `NFR-02`, `NFR-04` — Idempotent `UPSERT`, legacy DB auto-migration, `WAL` truncation & corrupt DB self-healing | Persistence / Chaos | `test_biometric_analyzer.py::test_sqlite_activities_all_upsert_idempotency_and_drive_overwrite`<br/>`test_biometric_analyzer.py::test_hr_zones_foster_monotony_recovery_lag_and_auto_migration`<br/>`test_biometric_analyzer.py::test_sqlite_corruption_self_healing_and_swim_metadata_sync`<br/>`test_mcp_and_dashboard.py::test_sqlite_wal_safe_checkpoint_truncates_journal` |
| `FR-04` — Readiness (`OPTIMAL` / `STRAINED` / `RED_FLAG` / `INSUFFICIENT_DATA`), First-Monday `MoM` & `WoW` deltas | Domain Logic | `test_biometric_analyzer.py::test_first_monday_detection_and_calendar_vs_rolling_mom`<br/>`test_biometric_analyzer.py::test_multisport_wow_mom_and_markdown_modes`<br/>`test_biometric_analyzer.py::test_recovery_status_red_flag_and_strained` |
| `FR-04` — Anomaly Guard, IQR 30d baseline, sleep-glitch & single-day RHR isolation, acute HRV drop, stress readiness, duplicate workout overlap, enriched telemetry | Data Quality / Accuracy | `test_biometric_analyzer.py::test_sport_classification_and_anomaly_guard_rules`<br/>`test_biometric_analyzer.py::test_iqr_outlier_resistant_30d_baseline_and_overlapping_workouts`<br/>`test_biometric_analyzer.py::test_incomplete_sleep_glitch_single_rhr_guard_enriched_telemetry_and_drive_md5`<br/>`test_biometric_analyzer.py::test_hrv_outlier_drop_stress_readiness_and_dashboard_deep_series` |
| `FR-04b` — Huawei Health v17 schema import (`500044`, `700013`, `type=9`, `400021`, `500026`, `500024`), AES ZIP guard, SQL `COALESCE`/`CASE` merge | Integration / Security | `test_huawei_importer.py::test_import_huawei_zip_and_coalesce_preserves_deep_metrics`<br/>`test_huawei_importer.py::test_import_huawei_folder_flat_schema_and_corrupt_zip`<br/>`test_huawei_importer.py::test_process_huawei_inbox_and_pipeline_markdown_columns`<br/>`test_huawei_importer.py::test_import_huawei_v17_real_schema_folder_and_encrypted_guard` |
| `FR-05`, `NFR-01` — Google Drive `503`/`TimeoutError` backoff retry, full-history JSON export, MD5 checksum verification & Markdown pipe escaping | Integration | `test_biometric_analyzer.py::test_drive_exporter_transient_retry_and_markdown_pipe_escaping`<br/>`test_biometric_analyzer.py::test_incomplete_sleep_glitch_single_rhr_guard_enriched_telemetry_and_drive_md5` |
| `FR-06`, `NFR-03` — FastMCP 5 Tools, 2 Resources, 2 Prompts, Bearer `401` Auth, `stdio` JSON-RPC purity & error isolation | API / Protocol | `test_mcp_and_dashboard.py::test_mcp_server_five_tools_on_mock_data`<br/>`test_mcp_and_dashboard.py::test_mcp_resources_and_prompts_three_pillars`<br/>`test_mcp_and_dashboard.py::test_mcp_http_bearer_auth_middleware`<br/>`test_mcp_and_dashboard.py::test_mcp_stdio_subprocess_jsonrpc_from_external_cwd`<br/>`test_mcp_and_dashboard.py::test_mcp_freshness_metadata_and_sync_fault_isolation` |
| `FR-07`, `NFR-03` — FastAPI OpenAPI endpoints, XSS `escapeHtml` & `data-filter` chip safety | API / Security | `test_mcp_and_dashboard.py::test_fastapi_dashboard_endpoints_and_static_demo_export`<br/>`test_mcp_and_dashboard.py::test_dashboard_html_xss_and_filter_attribute_safety` |
