"""Model Context Protocol (MCP) Server exposing cleaned biometric & multi-sport analytics via FastMCP."""

from __future__ import annotations

import argparse
import hmac
import logging
import sys
from datetime import timedelta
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
from src.config import Settings, get_settings
from src.drive_exporter import render_markdown_report
from src.main import run_pipeline
from src.models import WeeklySnapshot
from src.storage import BiometricStorage

logger = logging.getLogger("biometric_mcp")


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
        name="Personal Biometric & Swim Debug MCP",
        instructions=(
            "Provides cleaned biometric readiness (RHR, Sleep, CTL/ATL/TSB), "
            "multi-sport workload comparisons (WoW/MoM), and phantom-free pool swim "
            "telemetry from the athlete's SQLite warehouse."
        ),
    )

    def _get_storage() -> BiometricStorage:
        return BiometricStorage(cfg.sqlite_db_path)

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
        anchor_date = storage.get_latest_recorded_date() or current_date_vn()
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

        result: dict[str, Any] = {
            "as_of_date": snapshot.as_of_date.isoformat(),
            "timezone": snapshot.timezone_name,
            "requested_days": safe_days,
            "is_first_monday_of_month": snapshot.is_first_monday_of_month,
            "recovery_status": snapshot.recovery_status.value,
            "readiness_score": snapshot.recovery_score,
            "status_flags": snapshot.status_flags,
            "summary_vi": snapshot.status_summary_vi,
            "training_load": snapshot.training_load.model_dump(mode="json"),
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
        """Aggregate multi-sport sessions, duration, distance, calories, and training load vs prior period.

        Args:
            days: Size of comparison window in days (default 7 for Week-over-Week, 30 for Month-over-Month).
        """
        safe_days = max(1, min(int(days), 90))
        storage = _get_storage()
        anchor_date = storage.get_latest_recorded_date() or current_date_vn()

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
    def get_cleaned_swim_audit(limit: int = 10) -> list[dict[str, Any]]:
        """Return recent pool swim sessions after phantom-lap removal and mid-pool split merging.

        Args:
            limit: Maximum number of recent swim sessions to return (newest first, default 10).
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
    ) -> dict[str, Any]:
        """Pull latest Wellness, Multi-Sport, and Swim .fit data from Intervals.icu into SQLite.

        Automatically blocks execution with a descriptive message if running in mock mode or
        if Intervals.icu API credentials are missing.

        Args:
            days: Number of trailing days to synchronize from Intervals.icu (default 14, max 90).
            force_refresh_swim: When True, re-downloads binary .FIT files even for cached swims.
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

        snapshot = run_pipeline(
            settings=cfg,
            days=safe_days,
            dry_run=True,
            mock=False,
            force_refresh_swim=force_refresh_swim,
        )
        return {
            "status": "synced",
            "days_synced": safe_days,
            "force_refresh_swim": force_refresh_swim,
            "as_of_date": snapshot.as_of_date.isoformat(),
            "recovery_status": snapshot.recovery_status.value,
            "readiness_score": snapshot.recovery_score,
            "multisport_sessions_7d": snapshot.multisport_wow.sessions_curr,
            "true_swim_distance_7d_m": snapshot.swim_summary_7d.true_total_distance_m,
        }

    def _compute_snapshot(include_monthly: bool = False) -> WeeklySnapshot:
        storage = _get_storage()
        anchor_date = storage.get_latest_recorded_date() or current_date_vn()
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
        description="Latest cleaned weekly biometric, multi-sport WoW/MoM, and swim audit report in Markdown.",
        mime_type="text/markdown",
    )
    def resource_latest_markdown() -> str:
        """Render the latest weekly biometric & multi-sport Markdown report from SQLite."""
        snapshot = _compute_snapshot(include_monthly=False)
        return render_markdown_report(snapshot)

    @mcp.resource(
        "biometric://reports/latest-json",
        name="latest_biometric_json_snapshot",
        description="Latest structured WeeklySnapshot JSON containing readiness, WoW/MoM baselines, and denoised swims.",
        mime_type="application/json",
    )
    def resource_latest_json() -> str:
        """Serialize the latest WeeklySnapshot model from SQLite as formatted JSON."""
        snapshot = _compute_snapshot(include_monthly=True)
        return snapshot.model_dump_json(indent=2)

    @mcp.prompt(
        name="weekly_coaching_briefing",
        description="Evidence-based weekly sports-science coaching briefing grounded in readiness, TSB, and WoW/MoM load.",
    )
    def weekly_coaching_briefing(focus_goal: str = "endurance_and_recovery") -> str:
        """Build a structured coaching prompt pre-loaded with key readiness & workload context."""
        snapshot = _compute_snapshot(include_monthly=False)
        tl = snapshot.training_load
        ms = snapshot.multisport_wow
        return (
            f"You are an elite endurance & strength performance physiologist reviewing cleaned athlete telemetry "
            f"as of {snapshot.as_of_date.isoformat()} (goal focus: {focus_goal}).\n\n"
            f"Current Snapshot Summary:\n"
            f"- Recovery Status: {snapshot.recovery_status.value} (Readiness {snapshot.recovery_score}/100)\n"
            f"- Banister Load: CTL={tl.latest_ctl}, ATL={tl.latest_atl}, TSB={tl.latest_tsb}, ACWR={tl.latest_acwr}\n"
            f"- 7-Day Multi-Sport Volume: {ms.sessions_curr} sessions, {ms.duration_min_curr:.0f} min, "
            f"{ms.calories_curr:.0f} kcal, ICU Load {ms.load_curr:.0f} (vs {ms.load_prev:.0f} prior week)\n\n"
            f"Tasks:\n"
            f"1. Call `get_recovery_and_wellness_summary` and `get_multisport_breakdown` if deeper daily breakdowns are needed.\n"
            f"2. Diagnose autonomic recovery (RHR vs 30-day rolling baseline, sleep duration & score, TSB form).\n"
            f"3. Recommend concrete intensity adjustments across pool swimming, strength/HIIT, and aerobic rides for the next 7 days."
        )

    @mcp.prompt(
        name="swim_technique_audit",
        description="Biomechanical audit of 25m pool swim sessions after .FIT phantom-lap filtering and split-pair merging.",
    )
    def swim_technique_audit(target_pace_per_100m: str = "02:00") -> str:
        """Build a swim technique & sensor-audit prompt targeting a specific /100m pace."""
        sw7 = _compute_snapshot(include_monthly=False).swim_summary_7d
        return (
            f"You are a competitive swimming biomechanics analyst auditing 25m pool telemetry "
            f"(target pace: {target_pace_per_100m}/100m).\n\n"
            f"7-Day Cleaned Swim Summary:\n"
            f"- Sessions: {sw7.sessions_count} | True Distance: {sw7.true_total_distance_m:.0f}m "
            f"(filtered -{sw7.phantom_distance_removed_m:.0f}m across {sw7.phantom_laps_removed} phantom laps)\n"
            f"- Avg True Pace: {sw7.avg_true_pace_per_100m_str}/100m | Avg True SWOLF: {sw7.avg_true_swolf}\n\n"
            f"Tasks:\n"
            f"1. Call `get_cleaned_swim_audit(limit=10)` to inspect per-session stroke count/25m, SWOLF, and anomaly logs.\n"
            f"2. Distinguish watch accelerometer artifacts (`MID_POOL_SPLIT_PAIR`, `DURATION_TOO_SHORT`) from real pacing fatigue.\n"
            f"3. Provide 3 actionable drills to improve stroke distance-per-cycle and lower 25m SWOLF toward {target_pace_per_100m}/100m."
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
        description="Personal Biometric & Swim Debug MCP Server (stdio / streamable-http / sse)",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http", "sse", "http"),
        default="stdio",
        help="Giao thức truyền tải MCP (mặc định: stdio).",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Địa chỉ bind khi chạy HTTP/SSE (mặc định từ MCP_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Cổng lắng nghe khi chạy HTTP/SSE (mặc định từ MCP_PORT=8080).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )

    if args.transport == "stdio":
        mcp = create_mcp_server(settings)
        mcp.run(transport="stdio", show_banner=False)
        return 0

    host = args.host or settings.mcp_host
    port = args.port or settings.mcp_port
    http_app = create_mcp_http_app(settings=settings, transport=args.transport)
    logger.info(
        "Starting Biometric MCP HTTP server (%s) on %s:%d (Bearer auth=%s)",
        args.transport,
        host,
        port,
        bool(settings.mcp_auth_token.get_secret_value().strip()),
    )
    uvicorn.run(http_app, host=host, port=port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
