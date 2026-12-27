"""Model Context Protocol (MCP) Server exposing holistic biometric & multi-sport analytics via FastMCP."""

from __future__ import annotations

import argparse
import hmac
import logging
import sys
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send
import uvicorn

from src.biometric_analyzer import BiometricAnalyzer, current_date_vn
from src.config import DEFAULT_ENV_FILE, Settings, get_settings
from src.drive_exporter import render_markdown_report
from src.intervals_client import IntervalsAPIError
from src.main import _build_data_coverage, run_pipeline
from src.models import WeeklySnapshot
from src.storage import BiometricStorage

logger = logging.getLogger("biometric_mcp")
_SYNC_LOCK = threading.Lock()


class BearerTokenMiddleware:
    """ASGI middleware enforcing optional `Authorization: Bearer <MCP_AUTH_TOKEN>` on HTTP MCP routes."""

    def __init__(self, app: ASGIApp, expected_token: str) -> None:
        self.app = app
        self.expected_token = expected_token.strip()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.expected_token:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in {"/health", "/api/health"}:
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        auth_header = request.headers.get("authorization", "")
        scheme, _, credentials = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            credentials.strip(), self.expected_token
        ):
            response = JSONResponse(
                {"error": "Unauthorized: missing or invalid MCP_AUTH_TOKEN"},
                status_code=401,
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def create_mcp_server(settings: Settings | None = None) -> FastMCP:
    """Instantiate FastMCP server bound to configured SQLite storage and BiometricAnalyzer."""
    cfg = settings or get_settings()

    mcp = FastMCP(
        name="Personal Biometric & Multi-Sport Analytics MCP",
        instructions=(
            "Provides holistic physiological readiness (RHR, HRV, Sleep stages N3/REM, SpO2, Stress, "
            "Banister CTL/ATL/TSB/ACWR), multi-sport workout telemetry (Strength, Badminton, Running, "
            "Cycling, HIIT, Walking), rolling WoW/MoM comparisons, anomaly alerts, and optional .FIT "
            "pool-swim sensor audit from SQLite. When answering questions about 'today' or latest status "
            "and `sync_recommended` is True (local SQLite lags behind `current_date_vn`), call "
            "`trigger_data_sync` first if live sync is enabled."
        ),
    )

    def _get_storage() -> BiometricStorage:
        return BiometricStorage(cfg.sqlite_db_path)

    def _resolve_anchor_and_freshness(
        storage: BiometricStorage,
    ) -> tuple[date, date, int | None, bool, bool]:
        today_vn = current_date_vn()
        latest_recorded = (
            storage.get_latest_recorded_date(max_date=today_vn)
            or storage.get_latest_recorded_date()
        )
        is_empty = latest_recorded is None
        anchor = latest_recorded or today_vn
        staleness_days = max(0, (today_vn - latest_recorded).days) if latest_recorded else None
        is_mock = cfg.biometric_mock_mode or cfg.sqlite_db_path.name.lower().startswith("mock_")
        sync_recommended = (
            not is_mock
            and cfg.has_intervals_credentials()
            and (is_empty or (staleness_days is not None and staleness_days >= 1))
        )
        return anchor, today_vn, staleness_days, is_empty, sync_recommended

    @mcp.tool()
    def get_recovery_and_wellness_summary(
        days: int = 7,
        include_monthly: bool = False,
    ) -> dict[str, Any]:
        """Return physiological recovery status, readiness score (0-100), and WoW/MoM wellness trends.

        Args:
            days: Number of recent days to include in daily wellness history (default 7, clamped 1..60).
            include_monthly: When True, includes full Month-over-Month (MoM) wellness comparisons.
        """
        safe_days = max(1, min(int(days), 60))
        storage = _get_storage()
        anchor_date, today_vn, staleness_days, is_empty, sync_rec = (
            _resolve_anchor_and_freshness(storage)
        )
        query_start = anchor_date - timedelta(days=69)

        wellness_hist = storage.get_wellness_range(query_start, anchor_date)
        acts_hist = storage.get_activities_range(query_start, anchor_date)
        swims_hist = storage.get_swim_sessions_range(query_start, anchor_date)

        analyzer = BiometricAnalyzer()
        snapshot = analyzer.build_weekly_snapshot(
            wellness_records=wellness_hist,
            swim_sessions=swims_hist,
            as_of_date=anchor_date,
            activities=acts_hist,
            force_include_monthly=include_monthly,
        )

        recent_cutoff = anchor_date - timedelta(days=safe_days - 1)
        recent_wellness = [
            w.model_dump(mode="json")
            for w in wellness_hist
            if w.date >= recent_cutoff
        ]

        all_wellness = storage.get_all_wellness(max_date=anchor_date)
        all_activities = storage.get_all_activities(max_date=anchor_date)
        all_swims = storage.get_swim_sessions_range(date(2000, 1, 1), anchor_date)
        data_coverage = _build_data_coverage(
            all_wellness=all_wellness,
            all_activities=all_activities,
            all_swims=all_swims,
            unavailable_metrics=snapshot.unavailable_metrics,
        )

        result: dict[str, Any] = {
            "synced_at": snapshot.generated_at.strftime("%Y-%m-%d %H:%M %z"),
            "as_of_date": snapshot.as_of_date.isoformat(),
            "current_date_vn": today_vn.isoformat(),
            "data_staleness_days": staleness_days,
            "is_database_empty": is_empty,
            "sync_recommended": sync_rec,
            "timezone": snapshot.timezone_name,
            "requested_days": safe_days,
            "is_first_monday_of_month": snapshot.is_first_monday_of_month,
            "recovery_status": snapshot.recovery_status.value,
            "readiness_score": snapshot.recovery_score,
            "status_flags": snapshot.status_flags,
            "anomaly_flags": snapshot.anomaly_flags,
            "anomaly_alerts": [a.model_dump(mode="json") for a in snapshot.anomaly_alerts],
            "data_coverage": data_coverage.model_dump(mode="json"),
            "summary_vi": snapshot.status_summary_vi,
            "training_load": snapshot.training_load.model_dump(mode="json"),
            "hr_zones_7d": snapshot.hr_zones_7d.model_dump(mode="json"),
            "recovery_correlation": snapshot.recovery_correlation.model_dump(mode="json"),
            "biometric_wow_and_30d": {
                k: v.model_dump(mode="json")
                for k, v in snapshot.biometric_baselines.items()
            },
            "unavailable_metrics": snapshot.unavailable_metrics,
            "recent_daily_wellness": recent_wellness,
        }
        if include_monthly or snapshot.is_first_monday_of_month:
            result["monthly_comparison"] = {
                "mode": snapshot.month_comparison_mode,
                "current_label": snapshot.month_curr_label,
                "previous_label": snapshot.month_prev_label,
                "metrics": {
                    k: v.model_dump(mode="json")
                    for k, v in snapshot.monthly_biometrics.items()
                },
            }
        return result

    @mcp.tool()
    def get_multisport_breakdown(days: int = 7) -> dict[str, Any]:
        """Aggregate multi-sport sessions, duration, distance, calories, load share %, and HR vs prior period.

        Args:
            days: Size of comparison window in days (default 7 for Week-over-Week, 30 for Month-over-Month).
        """
        safe_days = max(1, min(int(days), 90))
        storage = _get_storage()
        anchor_date, today_vn, staleness_days, _is_empty, sync_rec = (
            _resolve_anchor_and_freshness(storage)
        )

        curr_start = anchor_date - timedelta(days=safe_days - 1)
        prev_end = curr_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=safe_days - 1)

        all_acts = storage.get_activities_range(prev_start, anchor_date)
        swims = storage.get_swim_sessions_range(prev_start, anchor_date)
        swim_map = {s.activity_id: s for s in swims}

        curr_acts = [a for a in all_acts if curr_start <= a.activity_date <= anchor_date]
        prev_acts = [a for a in all_acts if prev_start <= a.activity_date <= prev_end]

        comp = BiometricAnalyzer.summarize_multisport_comparison(
            curr_acts=curr_acts,
            prev_acts=prev_acts,
            cleaned_swim_map=swim_map,
        )

        return {
            "as_of_date": anchor_date.isoformat(),
            "current_date_vn": today_vn.isoformat(),
            "data_staleness_days": staleness_days,
            "sync_recommended": sync_rec,
            "window_days": safe_days,
            "current_window": {
                "start": curr_start.isoformat(),
                "end": anchor_date.isoformat(),
            },
            "previous_window": {
                "start": prev_start.isoformat(),
                "end": prev_end.isoformat(),
            },
            "summary": comp.model_dump(mode="json"),
        }

    @mcp.tool()
    def get_recent_activities(
        sport_type: str | None = None,
        days: int = 14,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        """Query individual workout sessions across any sport (Workout/Gym, Badminton, HIIT, Run, Ride, Walk).

        Args:
            sport_type: Optional case-insensitive filter (e.g., 'Badminton', 'Workout', 'Run', 'Ride', 'HIIT', 'Walk').
            days: Trailing window in days from the latest recorded date (default 14, clamped 1..180).
            limit: Maximum number of workouts to return, newest first (default 15, clamped 1..100).
        """
        safe_days = max(1, min(int(days), 180))
        safe_limit = max(1, min(int(limit), 100))
        storage = _get_storage()
        anchor_date, _, _, _, _ = _resolve_anchor_and_freshness(storage)
        start_date = anchor_date - timedelta(days=safe_days - 1)

        records = storage.get_recent_activities(
            sport_type=sport_type,
            start_date=start_date,
            end_date=anchor_date,
            limit=safe_limit,
        )
        cleaned_swim_distances = storage.get_existing_swim_distances()

        items: list[dict[str, Any]] = []
        for rec in records:
            dist_m = cleaned_swim_distances.get(rec.activity_id, rec.distance_m)
            items.append(
                {
                    "activity_id": rec.activity_id,
                    "activity_date": rec.activity_date.isoformat(),
                    "start_date_local": rec.start_date_local.isoformat(),
                    "type": rec.type,
                    "sport_group": rec.sport_group,
                    "name": rec.name,
                    "duration_min": round(rec.moving_time_sec / 60.0, 1),
                    "elapsed_min": (
                        round(rec.elapsed_time_sec / 60.0, 1)
                        if rec.elapsed_time_sec is not None
                        else None
                    ),
                    "distance_km": round(dist_m / 1000.0, 2) if dist_m and dist_m > 0 else None,
                    "calories": rec.calories,
                    "avg_hr": rec.avg_hr,
                    "max_hr": rec.max_hr,
                    "icu_training_load": rec.icu_training_load,
                    "source": rec.source,
                    "device_name": rec.device_name,
                    "average_speed_mps": rec.average_speed_mps,
                    "elevation_gain_m": rec.elevation_gain_m,
                    "avg_cadence": rec.avg_cadence,
                    "hr_recovery_bpm": rec.hr_recovery_bpm,
                }
            )
        return items

    @mcp.tool()
    def get_cleaned_swim_audit(limit: int = 10) -> list[dict[str, Any]]:
        """Auxiliary tool: return historical pool swim sessions after .FIT phantom-lap denoising.

        Args:
            limit: Maximum number of historical swim sessions to return (newest first, default 10).
        """
        safe_limit = max(1, min(int(limit), 100))
        storage = _get_storage()
        sessions = storage.get_latest_swim_sessions(limit=safe_limit)

        audit_items: list[dict[str, Any]] = []
        for sess in sessions:
            merged_pairs = sum(
                1
                for p in sess.phantom_laps
                if (p.anomaly_reason or "").startswith("MID_POOL_SPLIT_PAIR")
            )
            audit_items.append(
                {
                    "activity_id": sess.activity_id,
                    "session_date": sess.session_date.isoformat(),
                    "start_time": sess.start_time.isoformat(),
                    "name": sess.name,
                    "primary_stroke": sess.primary_stroke,
                    "pool_length_m": sess.pool_length_m,
                    "raw_distance_m": sess.raw_distance_m,
                    "true_distance_m": sess.true_distance_m,
                    "distance_error_m": sess.distance_error_m,
                    "raw_laps_count": sess.raw_laps_count,
                    "valid_laps_count": sess.valid_laps_count,
                    "phantom_laps_count": sess.phantom_laps_count,
                    "merged_split_pairs_count": merged_pairs,
                    "true_pace": sess.true_pace_per_100m_str,
                    "true_pace_per_100m_sec": sess.true_pace_per_100m_sec,
                    "true_strokes_per_25m": sess.true_strokes_per_25m,
                    "true_swolf": sess.true_swolf,
                    "avg_hr_bpm": sess.avg_hr_bpm,
                    "max_hr_bpm": sess.max_hr_bpm,
                    "training_load": sess.training_load,
                    "phantom_laps": [
                        {
                            "lap_index": p.lap_index,
                            "duration_sec": p.duration_sec,
                            "strokes": p.strokes,
                            "anomaly_reason": p.anomaly_reason,
                        }
                        for p in sess.phantom_laps
                    ],
                    "debug_notes": sess.debug_notes,
                }
            )
        return audit_items

    @mcp.tool()
    def trigger_data_sync(
        days: int = 14,
        force_refresh_swim: bool = False,
        sync_gdrive: bool = False,
    ) -> dict[str, Any]:
        """Pull latest Wellness and Multi-Sport workouts from Intervals.icu into SQLite.

        Automatically blocks execution with a descriptive message if running in mock mode or
        if Intervals.icu API credentials are missing.

        Args:
            days: Number of trailing days to synchronize from Intervals.icu (default 14, max 90).
            force_refresh_swim: When True, re-downloads binary .FIT files even for cached swims.
            sync_gdrive: When True, also overwrites the latest Markdown & JSON reports on Google Drive.
        """
        safe_days = max(1, min(int(days), 90))
        db_name = cfg.sqlite_db_path.name.lower()
        if cfg.biometric_mock_mode or db_name.startswith("mock_"):
            return {
                "status": "blocked",
                "reason": "mock_mode_active",
                "message": (
                    "Server is running in Mock/Demo mode (BIOMETRIC_MOCK_MODE=true or mock DB). "
                    "Live external API sync is blocked to preserve synthetic data."
                ),
            }

        if not cfg.has_intervals_credentials():
            return {
                "status": "blocked",
                "reason": "missing_api_credentials",
                "message": (
                    "Missing valid INTERVALS_ATHLETE_ID or INTERVALS_API_KEY in environment (.env). "
                    "Configure credentials before invoking trigger_data_sync."
                ),
            }

        try:
            with _SYNC_LOCK:
                snapshot = run_pipeline(
                    settings=cfg,
                    days=safe_days,
                    dry_run=not sync_gdrive,
                    mock=False,
                    force_refresh_swim=force_refresh_swim,
                )
        except (IntervalsAPIError, ValueError, RuntimeError, OSError) as exc:
            raw_msg = str(exc)
            athlete_id = cfg.intervals_athlete_id.strip()
            if athlete_id:
                raw_msg = raw_msg.replace(athlete_id, "<athlete>")
            logger.error("MCP trigger_data_sync failed: %s", raw_msg)
            return {
                "status": "error",
                "reason": type(exc).__name__,
                "message": raw_msg,
            }

        return {
            "status": "synced",
            "days_synced": safe_days,
            "synced_to_gdrive": sync_gdrive,
            "force_refresh_swim": force_refresh_swim,
            "as_of_date": snapshot.as_of_date.isoformat(),
            "recovery_status": snapshot.recovery_status.value,
            "readiness_score": snapshot.recovery_score,
            "multisport_sessions_7d": snapshot.multisport_wow.sessions_curr,
            "multisport_calories_7d": snapshot.multisport_wow.calories_curr,
            "hr_polarization_7d": snapshot.hr_zones_7d.polarization_status,
        }

    def _compute_snapshot(include_monthly: bool = False) -> WeeklySnapshot:
        storage = _get_storage()
        anchor_date, _, _, _, _ = _resolve_anchor_and_freshness(storage)
        query_start = anchor_date - timedelta(days=69)
        wellness_hist = storage.get_wellness_range(query_start, anchor_date)
        acts_hist = storage.get_activities_range(query_start, anchor_date)
        swims_hist = storage.get_swim_sessions_range(query_start, anchor_date)
        return BiometricAnalyzer().build_weekly_snapshot(
            wellness_records=wellness_hist,
            swim_sessions=swims_hist,
            as_of_date=anchor_date,
            activities=acts_hist,
            force_include_monthly=include_monthly,
        )

    @mcp.resource(
        "biometric://reports/latest-markdown",
        name="latest_biometric_markdown_report",
        description="Latest holistic weekly biometric & multi-sport WoW/MoM report in Markdown.",
        mime_type="text/markdown",
    )
    def resource_latest_markdown() -> str:
        """Render the latest weekly biometric & multi-sport Markdown report from SQLite."""
        snapshot = _compute_snapshot(include_monthly=False)
        return render_markdown_report(snapshot)

    @mcp.resource(
        "biometric://reports/latest-json",
        name="latest_biometric_json_snapshot",
        description="Latest structured WeeklySnapshot JSON containing readiness, WoW/MoM baselines, and multi-sport load.",
        mime_type="application/json",
    )
    def resource_latest_json() -> str:
        """Serialize the latest WeeklySnapshot model from SQLite as formatted JSON."""
        snapshot = _compute_snapshot(include_monthly=True)
        return snapshot.model_dump_json(indent=2)

    @mcp.prompt(
        name="weekly_coaching_briefing",
        description="Evidence-based weekly sports-science coaching briefing grounded in readiness, TSB, and multi-sport WoW/MoM load.",
    )
    def weekly_coaching_briefing(focus_goal: str = "holistic_fitness_and_recovery") -> str:
        """Build a structured coaching prompt pre-loaded with key readiness & workload context."""
        snapshot = _compute_snapshot(include_monthly=False)
        tl = snapshot.training_load
        ms = snapshot.multisport_wow
        return (
            f"You are an elite hybrid endurance & strength performance physiologist reviewing cleaned athlete telemetry "
            f"as of {snapshot.as_of_date.isoformat()} (goal focus: {focus_goal}).\n\n"
            f"Current Snapshot Summary:\n"
            f"- Recovery Status: {snapshot.recovery_status.value} (Readiness {snapshot.recovery_score}/100)\n"
            f"- Banister Load: CTL={tl.latest_ctl}, ATL={tl.latest_atl}, TSB={tl.latest_tsb}, ACWR={tl.latest_acwr}\n"
            f"- 7-Day Multi-Sport Volume: {ms.sessions_curr} sessions across {ms.active_days_curr}/7 active days, "
            f"{ms.duration_min_curr:.0f} min, {ms.calories_curr:.0f} kcal, ICU Load {ms.load_curr:.0f} "
            f"(vs {ms.load_prev:.0f} prior week)\n\n"
            f"Tasks:\n"
            f"1. Call `get_recovery_and_wellness_summary` and `get_multisport_breakdown` for detailed daily & modality metrics.\n"
            f"2. Diagnose autonomic recovery (RHR, HRV, SpO2, Stress when present vs 30-day rolling baselines, nocturnal sleep duration/stages N3 & REM, sleep score, TSB form).\n"
            f"3. Recommend concrete intensity & volume adjustments across strength, cardio, and racket/HIIT sessions for the next 7 days."
        )

    @mcp.prompt(
        name="multisport_training_and_recovery_audit",
        description="Audit multi-sport training balance (cardio vs resistance vs high-intensity) and overtraining risk (ACWR/TSB).",
    )
    def multisport_training_and_recovery_audit(
        training_focus: str = "cardio_vs_strength_balance",
    ) -> str:
        """Build a multi-sport workload distribution and injury/overtraining prevention prompt."""
        snapshot = _compute_snapshot(include_monthly=True)
        tl = snapshot.training_load
        ms_w = snapshot.multisport_wow
        modality_lines = ", ".join(
            f"{r.sport_group}: {r.sessions_curr}x ({r.load_share_pct:.0f}% load)"
            for r in ms_w.by_sport
            if r.sessions_curr > 0
        ) or "No active modalities in current 7d window"
        return (
            f"You are a multi-sport workload & recovery analyst auditing training polarization and overload risk "
            f"(audit focus: {training_focus}).\n\n"
            f"Current Workload & Recovery Context ({snapshot.as_of_date.isoformat()}):\n"
            f"- Readiness: {snapshot.recovery_score}/100 ({snapshot.recovery_status.value}) | Flags: {snapshot.status_flags}\n"
            f"- Acute:Chronic Workload Ratio (ACWR): {tl.latest_acwr} | CTL: {tl.latest_ctl} | ATL: {tl.latest_atl} | TSB: {tl.latest_tsb}\n"
            f"- 7d Modality Breakdown: {modality_lines}\n\n"
            f"Tasks:\n"
            f"1. Call `get_recent_activities(days=14, limit=20)` and `get_multisport_breakdown(days=30)` to inspect session-level HR intensity and monthly load progression.\n"
            f"2. Evaluate the balance between resistance training (Gym/Workout), aerobic base (Run/Ride/Walk), and high-intensity glycolytic stress (Badminton/HIIT).\n"
            f"3. Flag any ACWR spike (>1.5) or consecutive high-HR days, and prescribe an optimal weekly microcycle."
        )

    return mcp


def create_mcp_http_app(
    settings: Settings | None = None,
    transport: Literal["http", "streamable-http", "sse"] = "streamable-http",
) -> ASGIApp:
    """Create Starlette/ASGI HTTP app for the MCP server with optional Bearer token auth."""
    cfg = settings or get_settings()
    mcp = create_mcp_server(cfg)
    token = cfg.mcp_auth_token.get_secret_value().strip()

    middlewares: list[Middleware] = []
    if token:
        middlewares.append(Middleware(BearerTokenMiddleware, expected_token=token))

    app = mcp.http_app(transport=transport, middleware=middlewares)

    async def _health(_request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "biometric-mcp-server",
                "auth_enabled": bool(token),
            }
        )

    app.routes.insert(0, Route("/health", endpoint=_health, methods=["GET"]))
    return app


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="biometric-mcp-server",
        description="Personal Biometric & Multi-Sport Analytics MCP Server (stdio / streamable-http / sse)",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse", "http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Bind host for HTTP/SSE mode (defaults to MCP_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port for HTTP/SSE mode (defaults to MCP_PORT=8080).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    load_dotenv(DEFAULT_ENV_FILE)
    args = parse_args(argv)
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        stream=sys.stderr,
        force=True,
    )
    for noisy_logger in ("httpx", "httpcore", "googleapiclient.discovery"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    if args.transport == "stdio":
        mcp = create_mcp_server(settings)
        mcp.run(transport="stdio", show_banner=False)
        return 0

    host = args.host or settings.mcp_host
    port = args.port or settings.mcp_port
    http_app = create_mcp_http_app(settings=settings, transport=args.transport)
    logger.info(
        "Starting Biometric & Multi-Sport MCP HTTP server (%s) on %s:%d (Bearer auth=%s)",
        args.transport,
        host,
        port,
        bool(settings.mcp_auth_token.get_secret_value().strip()),
    )
    uvicorn.run(http_app, host=host, port=port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
