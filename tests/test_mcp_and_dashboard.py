"""Unit & integration tests for FastMCP Server (4 tools + Bearer Auth) and FastAPI Dashboard."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from fastmcp import Client
from fastapi.testclient import TestClient
import pytest

from src.config import Settings
from src.dashboard import (
    DashboardPayload,
    create_dashboard_app,
    export_static_demo_dashboard,
)
from src.intervals_client import SwimActivityPayload
from src.main import generate_mock_dataset, run_pipeline
from src.mcp_server import create_mcp_http_app, create_mcp_server
from src.models import ActivityRecord, WeeklySnapshot, Wellness
from src.storage import BiometricStorage
from src.swim_debugger import SwimDebugger


def _seed_mock_sqlite(tmp_path: Path, db_filename: str = "mock_test.db") -> Path:
    db_path = tmp_path / db_filename
    storage = BiometricStorage(db_path)
    debugger = SwimDebugger()
    wellness, activities, swims = generate_mock_dataset(
        as_of_date=date(2026, 11, 29),
        days=70,
        debugger=debugger,
    )
    storage.upsert_wellness(wellness)
    storage.upsert_activities(activities)
    storage.upsert_swim_sessions(swims)
    return db_path


def _unwrap_mcp_result(call_result: object) -> object:
    """Extract structured dict/list data returned by FastMCP Client.call_tool."""
    if hasattr(call_result, "data") and call_result.data is not None:  # type: ignore[attr-defined]
        return call_result.data  # type: ignore[attr-defined]
    if hasattr(call_result, "structured_content") and call_result.structured_content is not None:  # type: ignore[attr-defined]
        sc = call_result.structured_content  # type: ignore[attr-defined]
        if isinstance(sc, dict) and "result" in sc:
            return sc["result"]
        return sc
    content = getattr(call_result, "content", None)
    if content and len(content) > 0 and hasattr(content[0], "text"):
        return json.loads(content[0].text)
    return call_result


def test_mcp_server_five_tools_on_mock_data(tmp_path: Path) -> None:
    """Verify all 5 MCP tools (including universal get_recent_activities) return valid structured data."""
    db_path = _seed_mock_sqlite(tmp_path, "mock_biometric.db")
    settings = Settings(
        sqlite_db_path=db_path,
        biometric_mock_mode=True,
        intervals_athlete_id="",
        intervals_api_key="",  # type: ignore[arg-type]
    )
    mcp_server = create_mcp_server(settings)

    async def _exercise_tools() -> None:
        async with Client(mcp_server) as client:
            tools = await client.list_tools()
            tool_names = {t.name for t in tools}
            assert {
                "get_recovery_and_wellness_summary",
                "get_multisport_breakdown",
                "get_recent_activities",
                "get_cleaned_swim_audit",
                "trigger_data_sync",
            }.issubset(tool_names)

            # Tool 1: Recovery & Wellness summary (with monthly MoM included)
            r1 = _unwrap_mcp_result(
                await client.call_tool(
                    "get_recovery_and_wellness_summary",
                    {"days": 7, "include_monthly": True},
                )
            )
            assert isinstance(r1, dict)
            assert r1["as_of_date"] == "2026-11-29"
            assert r1["recovery_status"] in {
                "OPTIMAL",
                "NORMAL",
                "STRAINED",
                "RED_FLAG",
            }
            assert 0 <= r1["readiness_score"] <= 100
            assert "synced_at" in r1
            assert "anomaly_flags" in r1 and isinstance(r1["anomaly_flags"], list)
            assert isinstance(r1["anomaly_alerts"], list)
            assert "data_coverage" in r1
            assert r1["data_coverage"]["total_wellness_days"] >= 65
            assert "monthly_comparison" in r1
            assert "rhr_bpm" in r1["biometric_wow_and_30d"]

            # Tool 2: Multi-sport breakdown
            r2 = _unwrap_mcp_result(
                await client.call_tool("get_multisport_breakdown", {"days": 7})
            )
            assert isinstance(r2, dict)
            assert r2["window_days"] == 7
            assert r2["summary"]["sessions_curr"] > 0
            sport_groups = {g["sport_group"] for g in r2["summary"]["by_sport"]}
            assert "Gym / Kháng lực (Workout)" in sport_groups
            assert "Cầu lông / Thể thao vợt" in sport_groups
            assert "Chạy bộ (Run)" in sport_groups

            # Tool 3: Universal get_recent_activities with sport_type filter
            r_badminton = _unwrap_mcp_result(
                await client.call_tool(
                    "get_recent_activities",
                    {"sport_type": "Badminton", "days": 21, "limit": 5},
                )
            )
            assert isinstance(r_badminton, list)
            assert len(r_badminton) >= 1
            assert all(item["type"] == "Badminton" for item in r_badminton)
            assert "icu_training_load" in r_badminton[0]
            assert "duration_min" in r_badminton[0]
            assert "device_name" in r_badminton[0]
            assert "hr_recovery_bpm" in r_badminton[0]

            # Tool 4: Auxiliary cleaned swim audit
            r3 = _unwrap_mcp_result(
                await client.call_tool("get_cleaned_swim_audit", {"limit": 5})
            )
            assert isinstance(r3, list)
            assert len(r3) >= 1
            first_swim = r3[0]
            assert "raw_distance_m" in first_swim
            assert "true_distance_m" in first_swim

            # Tool 5: trigger_data_sync blocks safely in mock mode
            r4 = _unwrap_mcp_result(
                await client.call_tool("trigger_data_sync", {"days": 14})
            )
            assert isinstance(r4, dict)
            assert r4["status"] == "blocked"
            assert r4["reason"] == "mock_mode_active"

    asyncio.run(_exercise_tools())


def test_mcp_trigger_sync_blocks_when_credentials_missing(tmp_path: Path) -> None:
    """Verify trigger_data_sync blocks cleanly when not in mock mode but API keys are absent."""
    db_path = _seed_mock_sqlite(tmp_path, "prod_like.db")
    settings = Settings(
        sqlite_db_path=db_path,
        biometric_mock_mode=False,
        intervals_athlete_id="",
        intervals_api_key="",  # type: ignore[arg-type]
    )
    mcp_server = create_mcp_server(settings)

    async def _call_sync() -> dict:
        async with Client(mcp_server) as client:
            res = _unwrap_mcp_result(
                await client.call_tool("trigger_data_sync", {"days": 7})
            )
            assert isinstance(res, dict)
            return res

    result = asyncio.run(_call_sync())
    assert result["status"] == "blocked"
    assert result["reason"] == "missing_api_credentials"


def test_mcp_http_bearer_auth_middleware(tmp_path: Path) -> None:
    """Verify HTTP MCP server enforces MCP_AUTH_TOKEN while keeping /health public."""
    db_path = _seed_mock_sqlite(tmp_path)
    settings = Settings(
        sqlite_db_path=db_path,
        mcp_auth_token="portfolio-secret-token",  # type: ignore[arg-type]
    )
    http_app = create_mcp_http_app(settings=settings, transport="streamable-http")

    with TestClient(http_app) as client:
        # /health is unauthenticated for container probes
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["auth_enabled"] is True

        # Protected MCP path rejects missing or wrong Bearer token
        unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert unauth.status_code == 401

        wrong = client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token"},
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        assert wrong.status_code == 401


def test_fastapi_dashboard_endpoints_and_static_demo_export(tmp_path: Path) -> None:
    """Verify FastAPI /api/health, /api/dashboard schema, UI HTML, and static GitHub Pages export."""
    db_path = _seed_mock_sqlite(tmp_path)
    settings = Settings(sqlite_db_path=db_path, biometric_mock_mode=True)
    app = create_dashboard_app(settings)

    with TestClient(app) as client:
        h_resp = client.get("/api/health")
        assert h_resp.status_code == 200
        assert h_resp.json()["status"] == "ok"

        d_resp = client.get("/api/dashboard")
        assert d_resp.status_code == 200
        validated = DashboardPayload.model_validate(d_resp.json())
        assert validated.is_demo is True
        assert len(validated.wellness_30d_series) == 30
        assert len(validated.banister_60d_series) == 60
        assert len(validated.swim_audit_series) > 0
        assert validated.snapshot.multisport_wow.sessions_curr > 0

        ui_resp = client.get("/")
        assert ui_resp.status_code == 200
        assert "text/html" in ui_resp.headers["content-type"]
        assert "Multi-Sport Workload & Intensity Breakdown" in ui_resp.text
        assert "Top Highlighted Workouts" in ui_resp.text
        assert "Weekly (WoW)" in ui_resp.text
        assert "Monthly (MoM)" in ui_resp.text

    # Verify standalone static HTML export contains zero real personal identifiers
    demo_html_path = tmp_path / "docs" / "index.html"
    export_static_demo_dashboard(
        demo_html_path,
        days=70,
        as_of_date=date(2026, 11, 29),
    )
    assert demo_html_path.is_file()
    html_text = demo_html_path.read_text(encoding="utf-8")
    assert '"is_demo":true' in html_text
    assert "demo_badminton_" in html_text
    assert "Interactive Demo" in html_text
    assert "your_intervals_api_key_here" not in html_text


def test_dashboard_zero_swims_hides_optional_swim_panel(tmp_path: Path) -> None:
    """Verify dashboard API & static exporter work cleanly with 0 swim sessions (no division by zero)."""
    db_path = tmp_path / "zero_swims.db"
    storage = BiometricStorage(db_path)
    debugger = SwimDebugger()
    wellness, activities, swims = generate_mock_dataset(
        as_of_date=date(2026, 11, 29),
        days=70,
        debugger=debugger,
        include_swims=False,
    )
    assert swims == []
    storage.upsert_wellness(wellness)
    storage.upsert_activities(activities)

    app = create_dashboard_app(Settings(sqlite_db_path=db_path, biometric_mock_mode=True))
    with TestClient(app) as client:
        resp = client.get("/api/dashboard")
        assert resp.status_code == 200
        payload = DashboardPayload.model_validate(resp.json())
        assert payload.swim_audit_series == []
        assert payload.snapshot.swim_summary_7d.sessions_count == 0
        assert payload.snapshot.multisport_wow.sessions_curr > 0

    zero_swim_html = tmp_path / "zero_swim_demo.html"
    export_static_demo_dashboard(
        zero_swim_html,
        days=70,
        as_of_date=date(2026, 11, 29),
        include_swims=False,
    )
    rendered = zero_swim_html.read_text(encoding="utf-8")
    assert '"swim_audit_series":[]' in rendered
    assert 'id="swim-optional-panel" class="card hidden"' in rendered


def test_mcp_resources_and_prompts_three_pillars(tmp_path: Path) -> None:
    """Verify FastMCP exposes Resources (Markdown + JSON) and Multi-Sport Prompts alongside Tools."""
    db_path = _seed_mock_sqlite(tmp_path, "mock_pillars.db")
    settings = Settings(sqlite_db_path=db_path, biometric_mock_mode=True)
    mcp_server = create_mcp_server(settings)

    async def _exercise_resources_and_prompts() -> None:
        async with Client(mcp_server) as client:
            resources = await client.list_resources()
            uris = {str(r.uri) for r in resources}
            assert "biometric://reports/latest-markdown" in uris
            assert "biometric://reports/latest-json" in uris

            md_contents = await client.read_resource("biometric://reports/latest-markdown")
            assert len(md_contents) >= 1
            md_text = getattr(md_contents[0], "text", "")
            assert "Weekly Biometric & Multi-Sport Snapshot" in md_text

            json_contents = await client.read_resource("biometric://reports/latest-json")
            assert len(json_contents) >= 1
            parsed_snap = WeeklySnapshot.model_validate_json(getattr(json_contents[0], "text", "{}"))
            assert parsed_snap.as_of_date == date(2026, 11, 29)

            prompts = await client.list_prompts()
            prompt_names = {p.name for p in prompts}
            assert {
                "weekly_coaching_briefing",
                "multisport_training_and_recovery_audit",
            }.issubset(prompt_names)
            assert "swim_technique_audit" not in prompt_names

            p1 = await client.get_prompt(
                "weekly_coaching_briefing",
                {"focus_goal": "vo2max_development"},
            )
            p1_text = str(p1.messages[0].content)
            assert "vo2max_development" in p1_text
            assert "2026-11-29" in p1_text

            p2 = await client.get_prompt(
                "multisport_training_and_recovery_audit",
                {"training_focus": "racket_and_strength_balance"},
            )
            p2_text = str(p2.messages[0].content)
            assert "racket_and_strength_balance" in p2_text
            assert "ACWR" in p2_text

    asyncio.run(_exercise_resources_and_prompts())


def test_incremental_fit_download_and_force_refresh(tmp_path: Path) -> None:
    """Verify cached swim sessions skip redundant .FIT downloads unless --force-refresh-swim is set."""
    db_path = tmp_path / "incremental_test.db"
    export_dir = tmp_path / "exports"
    settings = Settings(
        intervals_athlete_id="i000000",
        intervals_api_key="dummy_secret_key",  # type: ignore[arg-type]
        sqlite_db_path=db_path,
        local_export_dir=export_dir,
    )

    fetch_payload_calls: list[str] = []

    class FakeIntervalsClient:
        def __init__(self, _cfg: Settings) -> None:
            pass

        def __enter__(self) -> FakeIntervalsClient:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def fetch_wellness(self, oldest: date, newest: date) -> list[Wellness]:
            return [
                Wellness(date=date(2026, 11, 27), rhr_bpm=52.0, sleep_total_min=450.0, ctl=22.0, atl=25.0),
                Wellness(date=date(2026, 11, 28), rhr_bpm=51.0, sleep_total_min=460.0, ctl=23.0, atl=26.0),
                Wellness(date=date(2026, 11, 29), rhr_bpm=51.0, sleep_total_min=455.0, ctl=24.0, atl=26.0),
            ]

        def fetch_all_activities(
            self, oldest: date, newest: date
        ) -> tuple[list[ActivityRecord], list[dict[str, object]]]:
            acts = [
                ActivityRecord(
                    activity_id="swim_inc_1",
                    start_date_local=datetime(2026, 11, 28, 17, 30),
                    activity_date=date(2026, 11, 28),
                    type="Swim",
                    name="Pool Swim 1",
                    moving_time_sec=120.0,
                    distance_m=75.0,  # Raw watch distance (includes 1 phantom lap)
                    calories=80.0,
                    icu_training_load=8.0,
                )
            ]
            raw_swims = [{"id": "swim_inc_1", "name": "Pool Swim 1"}]
            return acts, raw_swims

        def fetch_swim_payload(self, act: dict[str, object]) -> SwimActivityPayload:
            act_id = str(act["id"])
            fetch_payload_calls.append(act_id)
            return SwimActivityPayload(
                activity_id=act_id,
                name="Pool Swim 1",
                start_time=datetime(2026, 11, 28, 17, 30),
                pool_length_m=25.0,
                raw_distance_m=75.0,
                raw_moving_time_sec=66.0,
                fallback_intervals=[
                    {"distance": 25.0, "moving_time": 30.0, "total_strokes": 6, "type": "WORK"},
                    {"distance": 25.0, "moving_time": 6.0, "total_strokes": 1, "type": "WORK"},  # Phantom!
                    {"distance": 25.0, "moving_time": 30.0, "total_strokes": 6, "type": "WORK"},
                ],
                data_source="api_fallback",
            )

    with patch("src.main.IntervalsClient", FakeIntervalsClient):
        # Run 1: Cold cache -> downloads swim_inc_1 once, cleans 75m -> 50m
        run_pipeline(settings, days=7, dry_run=True, as_of_date=date(2026, 11, 29))
        assert fetch_payload_calls == ["swim_inc_1"]

        # Run 2: Warm SQLite cache -> 0 new .FIT downloads, and `activities_all` keeps cleaned 50m!
        run_pipeline(settings, days=7, dry_run=True, as_of_date=date(2026, 11, 29))
        assert fetch_payload_calls == ["swim_inc_1"]

        storage = BiometricStorage(db_path)
        stored_acts = storage.get_activities_range(date(2026, 11, 28), date(2026, 11, 28))
        assert stored_acts[0].distance_m == pytest.approx(50.0)

        # Run 3: Explicit --force-refresh-swim -> re-downloads swim_inc_1
        run_pipeline(
            settings,
            days=7,
            dry_run=True,
            force_refresh_swim=True,
            as_of_date=date(2026, 11, 29),
        )
        assert fetch_payload_calls == ["swim_inc_1", "swim_inc_1"]


def test_sqlite_wal_safe_checkpoint_truncates_journal(tmp_path: Path) -> None:
    """Verify checkpoint_wal() flushes WAL into the single .db file and truncates .db-wal."""
    db_path = _seed_mock_sqlite(tmp_path, "wal_checkpoint.db")
    storage = BiometricStorage(db_path)
    busy, _log_frames, _ckpt_frames = storage.checkpoint_wal()
    assert busy == 0

    wal_file = Path(f"{db_path}-wal")
    if wal_file.exists():
        assert wal_file.stat().st_size == 0

    reopened = BiometricStorage(db_path)
    assert len(reopened.get_recent_activities(limit=5)) == 5
    assert len(reopened.get_latest_swim_sessions(limit=5)) == 3


def test_mcp_stdio_subprocess_jsonrpc_from_external_cwd(tmp_path: Path) -> None:
    """Spawn `src/mcp_server.py --transport stdio` from an external CWD and verify pure JSON-RPC."""
    import os
    import subprocess
    import sys
    from src.config import PROJECT_ROOT

    db_path = _seed_mock_sqlite(tmp_path, "stdio_ext.db")
    external_cwd = tmp_path / "unrelated_workspace"
    external_cwd.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["SQLITE_DB_PATH"] = str(db_path)
    env["BIOMETRIC_MOCK_MODE"] = "true"
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    init_req = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "agy-stdio-test", "version": "1.0.0"},
            },
        }
    )
    initialized_notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    list_tools_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})

    proc = subprocess.Popen(
        [sys.executable, "-m", "src.mcp_server", "--transport", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=str(external_cwd),
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    stdout_lines: list[str] = []
    try:
        # Step 1: Send initialize and await response frame #1 before sending follow-up requests
        proc.stdin.write(init_req + "\n")
        proc.stdin.flush()
        first_line = proc.stdout.readline().strip()
        assert first_line, f"Empty stdout on initialize; stderr={proc.stderr.read() if proc.stderr else ''}"
        stdout_lines.append(first_line)

        # Step 2: Send notifications/initialized + tools/list and await response frame #2 before EOF
        proc.stdin.write(initialized_notif + "\n" + list_tools_req + "\n")
        proc.stdin.flush()
        second_line = proc.stdout.readline().strip()
        assert second_line, f"Empty stdout on tools/list; stderr={proc.stderr.read() if proc.stderr else ''}"
        stdout_lines.append(second_line)

        proc.stdin.close()
        proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert len(stdout_lines) == 2
    # Every single stdout line MUST be valid JSON (zero stray banners or print statements)
    parsed_frames = [json.loads(ln) for ln in stdout_lines]
    by_id = {frame.get("id"): frame for frame in parsed_frames if "id" in frame}

    assert 1 in by_id and "result" in by_id[1]
    assert 2 in by_id and "result" in by_id[2]
    returned_tools = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert {
        "get_recovery_and_wellness_summary",
        "get_multisport_breakdown",
        "get_recent_activities",
        "get_cleaned_swim_audit",
        "trigger_data_sync",
    }.issubset(returned_tools)


def test_mcp_freshness_metadata_and_sync_fault_isolation(tmp_path: Path) -> None:
    """Verify staleness fields and structured error isolation when live sync encounters network errors."""
    from src.intervals_client import IntervalsAPIError

    db_path = _seed_mock_sqlite(tmp_path, "live_like.db")
    settings = Settings(
        sqlite_db_path=db_path,
        biometric_mock_mode=False,
        intervals_athlete_id="i777888",
        intervals_api_key="valid_non_placeholder_key",  # type: ignore[arg-type]
    )
    mcp_server = create_mcp_server(settings)

    async def _exercise_error_and_freshness() -> None:
        async with Client(mcp_server) as client:
            summary = _unwrap_mcp_result(
                await client.call_tool("get_recovery_and_wellness_summary", {"days": 7})
            )
            assert isinstance(summary, dict)
            assert "current_date_vn" in summary
            assert "data_staleness_days" in summary
            assert "sync_recommended" in summary

            with patch(
                "src.mcp_server.run_pipeline",
                side_effect=IntervalsAPIError("HTTP 503 calling /athlete/i777888/wellness"),
            ):
                err_res = _unwrap_mcp_result(
                    await client.call_tool("trigger_data_sync", {"days": 7})
                )
                assert isinstance(err_res, dict)
                assert err_res["status"] == "error"
                assert err_res["reason"] == "IntervalsAPIError"
                assert "i777888" not in err_res["message"]
                assert "<athlete>" in err_res["message"]

    asyncio.run(_exercise_error_and_freshness())


def test_dashboard_html_xss_and_filter_attribute_safety(tmp_path: Path) -> None:
    """Verify Dashboard UI template escapes HTML entities and uses safe `data-filter` chip attributes."""
    db_path = _seed_mock_sqlite(tmp_path, "xss_check.db")
    storage = BiometricStorage(db_path)
    storage.upsert_activities(
        [
            ActivityRecord(
                activity_id="xss_act_1",
                start_date_local=datetime(2026, 11, 29, 19, 0),
                activity_date=date(2026, 11, 29),
                type="Run",
                name='Tempo <5:00/km> & "Fast"',
                moving_time_sec=1800.0,
                distance_m=5500.0,
                icu_training_load=38.0,
            )
        ]
    )
    app = create_dashboard_app(Settings(sqlite_db_path=db_path, biometric_mock_mode=True))
    with TestClient(app) as client:
        ui = client.get("/").text
        assert "function escapeHtml(" in ui
        assert 'data-filter="${escapeHtml(lbl)}"' in ui
        assert "onclick=\"setSportFilter(${JSON.stringify" not in ui
        assert 'id="fetch-error-banner"' in ui

        detailed_health = client.get("/api/health?detailed=true").json()
        assert detailed_health["status"] == "ok"
        assert detailed_health["db_integrity"] == "ok"
        assert detailed_health["latest_recorded_date"] == "2026-11-29"

        openapi = client.get("/openapi.json").json()
        assert openapi["info"]["version"] == "3.5.0"
        assert "/api/dashboard" in openapi["paths"]
        assert "/api/anomalies" in openapi["paths"]
        assert "exportWorkoutsCsv" in ui
        assert 'id="btn-export-csv"' in ui
        assert 'id="anomaly-guard-banner"' in ui

        clean_anom = client.get("/api/anomalies")
        assert clean_anom.status_code == 200
        assert clean_anom.json()["status"] in {"clean", "attention"}

    # Insert an overlapping duplicate workout on 2026-11-29 and verify `/api/anomalies` flags it
    storage.upsert_activities(
        [
            ActivityRecord(
                activity_id="xss_act_dup",
                start_date_local=datetime(2026, 11, 29, 19, 5),
                activity_date=date(2026, 11, 29),
                type="Run",
                name="Duplicate Phone Run",
                moving_time_sec=1600.0,
                distance_m=5100.0,
                icu_training_load=35.0,
            )
        ]
    )
    with TestClient(app) as client:
        flagged = client.get("/api/anomalies").json()
        assert flagged["status"] == "attention"
        assert flagged["alert_count"] >= 1
        assert "OVERLAPPING_DUPLICATE_WORKOUT" in flagged["anomaly_flags"]


def test_cli_main_check_health_mock_pipeline_and_demo_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify CLI `main()` entrypoints: `--check-health`, `--mock --dry-run`, and `--export-demo-dashboard`."""
    from src.main import main as cli_main

    db_path = tmp_path / "cli_e2e.db"
    exp_dir = tmp_path / "cli_exports"
    demo_out = tmp_path / "cli_demo.html"

    rc_pipe = cli_main(
        [
            "--mock",
            "--dry-run",
            "--days",
            "20",
            "--as-of-date",
            "2026-11-29",
            "--db-path",
            str(db_path),
            "--export-dir",
            str(exp_dir),
        ]
    )
    assert rc_pipe == 0
    assert (exp_dir / "latest_weekly_biometric_report.md").is_file()

    capsys.readouterr()
    rc_health = cli_main(["--check-health", "--db-path", str(db_path)])
    assert rc_health == 0
    health_json = json.loads(capsys.readouterr().out)
    assert health_json["sqlite_integrity"] == "ok"
    assert health_json["table_counts"]["wellness_daily"] >= 65
    assert health_json["table_counts"]["activities_all"] > 0

    rc_demo = cli_main(["--export-demo-dashboard", str(demo_out), "--days", "70"])
    assert rc_demo == 0
    assert "exportWorkoutsCsv" in demo_out.read_text(encoding="utf-8")

    with pytest.raises(SystemExit):
        cli_main(["--days", "0"])
