"""FastAPI Multi-Sport Biometric Dashboard & Standalone Static GitHub Pages Exporter (`docs/index.html`)."""

from __future__ import annotations

import logging
import re
import sys
import tempfile
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from typing import Literal

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
import uvicorn

from src.biometric_analyzer import BiometricAnalyzer, current_date_vn
from src.config import Settings, get_settings
from src.drive_exporter import atomic_write_text
from src.models import ActivityRecord, AnomalyAlert, RecoveryStatus, WeeklySnapshot
from src.storage import BiometricStorage
from src.swim_debugger import SwimDebugger

logger = logging.getLogger("biometric_dashboard")


class SwimAuditPoint(BaseModel):
    """Data point for optional secondary .FIT Swim Denoising panel."""

    activity_id: str
    date_label: str
    name: str
    stroke: str
    raw_distance_m: float
    true_distance_m: float
    phantom_laps: int
    merged_pairs: int
    raw_pace_str: str
    true_pace_str: str
    true_strokes_per_25m: float | None = None
    true_swolf: float | None = None
    avg_hr_bpm: float | None = None


class WellnessTrendPoint(BaseModel):
    """Daily point for 30-day RHR, Sleep, deep Huawei metrics, and 60-day Banister CTL/ATL/TSB charts."""

    date: str
    rhr_bpm: float | None = None
    hrv_ms: float | None = None
    sleep_hours: float | None = None
    sleep_n3_min: float | None = None
    sleep_rem_min: float | None = None
    sleep_score: float | None = None
    spo2_pct: float | None = None
    stress_score: float | None = None
    steps: int | None = None
    ctl: float | None = None
    atl: float | None = None
    tsb: float | None = None


class AnomalyReportResponse(BaseModel):
    """Structured 7-day data-quality & physiological outlier report returned by `/api/anomalies`."""

    as_of_date: date
    timezone_name: str = "Asia/Ho_Chi_Minh"
    status: Literal["clean", "attention"] = "clean"
    anomaly_flags: list[str] = Field(default_factory=list)
    alert_count: int = 0
    alerts: list[AnomalyAlert] = Field(default_factory=list)


class DashboardPayload(BaseModel):
    """Validated API response schema powering both live FastAPI UI and static demo HTML."""

    is_demo: bool = False
    status_summary_en: str = ""
    month_curr_label_en: str = "Current 30d"
    month_prev_label_en: str = "Prior 30d"
    snapshot: WeeklySnapshot
    rhr_baseline_30d: float | None = None
    sleep_hours_baseline_30d: float | None = None
    wellness_30d_series: list[WellnessTrendPoint] = Field(default_factory=list)
    banister_60d_series: list[WellnessTrendPoint] = Field(default_factory=list)
    recent_workouts: list[ActivityRecord] = Field(default_factory=list)
    swim_audit_series: list[SwimAuditPoint] = Field(default_factory=list)


def _fmt_mmss(sec: float | None) -> str:
    if sec is None or sec <= 0:
        return "—"
    m, s = divmod(int(round(sec)), 60)
    return f"{m:02d}:{s:02d}"


_MONTH_NAMES_EN = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _translate_month_label(label: str) -> str:
    """Convert internal period labels into clean English portfolio labels."""
    m = re.match(r"^Tháng\s+(\d{1,2})/(\d{4})$", label.strip())
    if m:
        m_idx = int(m.group(1))
        yr = m.group(2)
        if 1 <= m_idx <= 12:
            return f"{_MONTH_NAMES_EN[m_idx]} {yr}"
    if "30 ngày gần nhất" in label:
        return "Last 30 Days"
    if "30 ngày liền trước" in label or "30 ngày trước đó" in label:
        return "Prior 30 Days"
    return label


def _build_english_status_summary(snapshot: WeeklySnapshot) -> str:
    """Build concise, professional English physiological readiness summary."""
    status = snapshot.recovery_status
    if status == RecoveryStatus.INSUFFICIENT_DATA:
        return (
            "Insufficient daily telemetry (<3 days in the trailing 7-day window). "
            "Run the ETL sync or seed mock data to evaluate autonomic recovery."
        )

    rhr = snapshot.biometric_baselines.get("rhr_bpm")
    slp = snapshot.biometric_baselines.get("sleep_total_min")
    tsb = snapshot.training_load.latest_tsb

    parts: list[str] = []
    if status == RecoveryStatus.OPTIMAL:
        parts.append("Autonomic recovery and multi-sport readiness are optimal.")
    elif status == RecoveryStatus.NORMAL:
        parts.append("Physiological recovery is stable within normal 30-day baselines.")
    elif status == RecoveryStatus.STRAINED:
        parts.append("Accumulated training fatigue detected — prioritize aerobic recovery and sleep.")
    else:
        parts.append("High physiological strain alert — reduce acute intensity immediately.")

    metrics_bits: list[str] = []
    if rhr and rhr.avg_7d is not None and rhr.avg_30d is not None:
        delta = rhr.avg_7d - rhr.avg_30d
        metrics_bits.append(f"7d RHR {rhr.avg_7d:.1f} bpm ({delta:+.1f} vs 30d baseline)")
    if slp and slp.avg_7d is not None:
        metrics_bits.append(f"Sleep {slp.avg_7d / 60.0:.1f}h/night")
    if tsb is not None:
        metrics_bits.append(f"Form TSB {tsb:+.1f}")

    if metrics_bits:
        parts.append(" • ".join(metrics_bits) + ".")
    return " ".join(parts)


def build_dashboard_payload(
    storage: BiometricStorage,
    *,
    as_of_date: date | None = None,
    is_demo: bool = False,
) -> DashboardPayload:
    """Assemble full multi-sport dashboard payload from SQLite history."""
    today_vn = current_date_vn()
    anchor = (
        as_of_date
        or storage.get_latest_recorded_date(max_date=today_vn)
        or storage.get_latest_recorded_date()
        or today_vn
    )
    start_60d = anchor - timedelta(days=69)
    start_30d = anchor - timedelta(days=29)

    wellness_all = storage.get_wellness_range(start_60d, anchor)
    acts_all = storage.get_activities_range(start_60d, anchor)
    swims_all = storage.get_swim_sessions_range(start_60d, anchor)

    analyzer = BiometricAnalyzer()
    snapshot = analyzer.build_weekly_snapshot(
        wellness_records=wellness_all,
        swim_sessions=swims_all,
        as_of_date=anchor,
        activities=acts_all,
        force_include_monthly=True,
    )

    rhr_comp = snapshot.biometric_baselines.get("rhr_bpm")
    sleep_comp = snapshot.biometric_baselines.get("sleep_total_min")
    rhr_base = rhr_comp.avg_30d if rhr_comp else None
    sleep_h_base = (
        round(sleep_comp.avg_30d / 60.0, 2)
        if sleep_comp and sleep_comp.avg_30d is not None
        else None
    )

    banister_series = [
        WellnessTrendPoint(
            date=w.date.isoformat(),
            rhr_bpm=w.rhr_bpm,
            hrv_ms=w.hrv_ms,
            sleep_hours=w.sleep_hours,
            sleep_n3_min=w.sleep_n3_min,
            sleep_rem_min=w.sleep_rem_min,
            sleep_score=w.sleep_score,
            spo2_pct=w.spo2_pct,
            stress_score=w.stress_score,
            steps=w.steps,
            ctl=w.ctl,
            atl=w.atl,
            tsb=w.tsb,
        )
        for w in wellness_all
        if w.date >= (anchor - timedelta(days=59))
    ]
    wellness_30d = [pt for pt in banister_series if pt.date >= start_30d.isoformat()]

    # Scope optional swim audit series strictly to swims present in the active window
    recent_swims = sorted(swims_all, key=lambda s: s.start_time)[-12:]
    swim_points: list[SwimAuditPoint] = []
    for s in recent_swims:
        raw_pace_sec = (
            (s.raw_moving_time_sec / s.raw_distance_m) * 100.0
            if s.raw_distance_m > 0
            else None
        )
        merged_cnt = sum(
            1
            for p in s.phantom_laps
            if (p.anomaly_reason or "").startswith("MID_POOL_SPLIT_PAIR")
        )
        swim_points.append(
            SwimAuditPoint(
                activity_id=s.activity_id,
                date_label=f"{s.session_date.strftime('%b %d')} {s.start_time.strftime('%H:%M')}",
                name=s.name,
                stroke=s.primary_stroke,
                raw_distance_m=s.raw_distance_m,
                true_distance_m=s.true_distance_m,
                phantom_laps=s.phantom_laps_count,
                merged_pairs=merged_cnt,
                raw_pace_str=_fmt_mmss(raw_pace_sec),
                true_pace_str=s.true_pace_per_100m_str,
                true_strokes_per_25m=s.true_strokes_per_25m,
                true_swolf=s.true_swolf,
                avg_hr_bpm=s.avg_hr_bpm,
            )
        )

    swim_map = {s.activity_id: s.true_distance_m for s in swims_all}
    recent_acts_30d = [
        (
            a.model_copy(update={"distance_m": swim_map[a.activity_id]})
            if a.activity_id in swim_map
            else a
        )
        for a in sorted(acts_all, key=lambda x: x.start_date_local, reverse=True)
        if a.activity_date >= start_30d
    ][:30]

    return DashboardPayload(
        is_demo=is_demo,
        status_summary_en=_build_english_status_summary(snapshot),
        month_curr_label_en=_translate_month_label(snapshot.month_curr_label),
        month_prev_label_en=_translate_month_label(snapshot.month_prev_label),
        snapshot=snapshot,
        rhr_baseline_30d=rhr_base,
        sleep_hours_baseline_30d=sleep_h_base,
        wellness_30d_series=wellness_30d,
        banister_60d_series=banister_series,
        recent_workouts=recent_acts_30d,
        swim_audit_series=swim_points,
    )


_TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "dashboard.html"


@lru_cache(maxsize=1)
def load_dashboard_template() -> str:
    """Load standalone dashboard HTML template from package resources."""
    return _TEMPLATE_PATH.read_text(encoding="utf-8")


def render_dashboard_html(embedded_payload: DashboardPayload | None = None) -> str:
    """Render single-page dashboard HTML; embeds JSON inline when exporting static demo."""
    if embedded_payload is None:
        embedded_json = "null"
    else:
        embedded_json = (
            embedded_payload.model_dump_json()
            .replace("</", "<\\/")
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
        )
    return load_dashboard_template().replace("__EMBEDDED_JSON_PLACEHOLDER__", embedded_json)


def export_static_demo_dashboard(
    output_path: Path | str,
    *,
    days: int = 70,
    as_of_date: date | None = None,
    include_swims: bool = True,
) -> Path:
    """Generate a 100% synthetic, anonymized standalone HTML dashboard for GitHub Pages."""
    from src.main import generate_mock_dataset

    target_out = Path(output_path)
    target_out.parent.mkdir(parents=True, exist_ok=True)
    anchor = as_of_date or current_date_vn()

    with tempfile.TemporaryDirectory(prefix="biometric_demo_") as tmp_dir:
        demo_db_path = Path(tmp_dir) / "demo_synthetic.db"
        storage = BiometricStorage(demo_db_path)
        debugger = SwimDebugger()

        wellness_list, activities_list, swim_list = generate_mock_dataset(
            as_of_date=anchor,
            days=max(days, 70),
            debugger=debugger,
            include_swims=include_swims,
        )
        storage.upsert_wellness(wellness_list)
        storage.upsert_activities(activities_list)
        storage.upsert_swim_sessions(swim_list)
        storage.checkpoint_wal()

        payload = build_dashboard_payload(
            storage,
            as_of_date=anchor,
            is_demo=True,
        )
        html = render_dashboard_html(embedded_payload=payload)

    atomic_write_text(target_out, html, encoding="utf-8")
    logger.info(
        "Exported standalone anonymized demo dashboard (%d bytes) to %s",
        len(html),
        target_out,
    )
    return target_out


def create_dashboard_app(settings: Settings | None = None) -> FastAPI:
    """Create FastAPI web application serving live analytics API, OpenAPI 3.1 docs, and single-page UI."""
    cfg = settings or get_settings()
    application = FastAPI(
        title="Biometric & Multi-Sport Analytics API",
        description=(
            "REST API powering physiological readiness (`0-100`), 30-day Z-score baselines, "
            "Banister `CTL/ATL/TSB/ACWR` curves, 5-zone HR polarization, and multi-sport `WoW`/`MoM` KPIs."
        ),
        version="3.6.0",
        openapi_tags=[
            {"name": "Observability", "description": "Container health & SQLite warehouse integrity probes."},
            {"name": "Analytics", "description": "Schema-validated multi-sport, wellness & anomaly-guard payloads."},
            {"name": "UI", "description": "Interactive Chart.js single-page dashboard."},
        ],
    )

    @application.get(
        "/api/health",
        tags=["Observability"],
        summary="Liveness & SQLite integrity health check",
    )
    def health_check(detailed: bool = False) -> dict[str, object]:
        base: dict[str, object] = {"status": "ok", "service": "biometric-dashboard"}
        if detailed:
            storage = BiometricStorage(cfg.sqlite_db_path)
            db_ok = storage.verify_or_recover_db()
            latest_dt = storage.get_latest_recorded_date()
            base["db_integrity"] = "ok" if db_ok else "recovered"
            base["latest_recorded_date"] = latest_dt.isoformat() if latest_dt else None
            base["mock_mode"] = cfg.biometric_mock_mode
        return base

    @application.get(
        "/api/dashboard",
        response_model=DashboardPayload,
        tags=["Analytics"],
        summary="Fetch complete multi-sport & biometric KPI snapshot",
    )
    def get_dashboard_data() -> DashboardPayload:
        storage = BiometricStorage(cfg.sqlite_db_path)
        return build_dashboard_payload(storage, is_demo=cfg.biometric_mock_mode)

    @application.get(
        "/api/anomalies",
        response_model=AnomalyReportResponse,
        tags=["Analytics"],
        summary="Inspect 7-day sensor & activity data-quality alerts",
    )
    def get_anomaly_report() -> AnomalyReportResponse:
        storage = BiometricStorage(cfg.sqlite_db_path)
        payload = build_dashboard_payload(storage, is_demo=cfg.biometric_mock_mode)
        snap = payload.snapshot
        return AnomalyReportResponse(
            as_of_date=snap.as_of_date,
            timezone_name=snap.timezone_name,
            status="attention" if snap.anomaly_alerts else "clean",
            anomaly_flags=snap.anomaly_flags,
            alert_count=len(snap.anomaly_alerts),
            alerts=snap.anomaly_alerts,
        )

    @application.get(
        "/",
        response_class=HTMLResponse,
        tags=["UI"],
        summary="Serve interactive single-page analytics dashboard",
    )
    def serve_dashboard_ui() -> HTMLResponse:
        return HTMLResponse(content=render_dashboard_html(embedded_payload=None))

    return application


app = create_dashboard_app()


def main() -> int:
    settings = get_settings()
    uvicorn.run(
        "src.dashboard:app",
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        reload=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
