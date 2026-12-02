"""FastAPI Multi-Sport Biometric Dashboard & Standalone Static GitHub Pages Exporter (`docs/index.html`)."""

from __future__ import annotations

import logging
import re
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
import uvicorn

from src.biometric_analyzer import BiometricAnalyzer, current_date_vn
from src.config import Settings, get_settings
from src.drive_exporter import atomic_write_text
from src.models import ActivityRecord, RecoveryStatus, WeeklySnapshot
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
    """Daily point for 30-day RHR, Sleep, and 60-day Banister CTL/ATL/TSB charts."""

    date: str
    rhr_bpm: float | None = None
    sleep_hours: float | None = None
    sleep_score: float | None = None
    steps: int | None = None
    ctl: float | None = None
    atl: float | None = None
    tsb: float | None = None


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
            sleep_hours=w.sleep_hours,
            sleep_score=w.sleep_score,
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


DASHBOARD_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Biometric & Multi-Sport Analytics Dashboard | biometric-etl</title>
  <meta name="description" content="Interactive smartwatch readiness, 5-zone heart rate, 30-day RHR/sleep baselines, Banister CTL/ATL/TSB curves, and multi-sport WoW/MoM analytics dashboard." />
  <meta property="og:title" content="Biometric & Multi-Sport Analytics Dashboard" />
  <meta property="og:description" content="Interactive 70-day sample dashboard powered by Python ETL, SQLite WAL, FastAPI, and Chart.js." />
  <meta property="og:type" content="website" />
  <meta property="og:image" content="https://duynguyen1012.github.io/biometric-etl/assets/dashboard-preview.jpg" />
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%230284c7'/%3E%3Ctext x='50%25' y='54%25' dominant-baseline='middle' text-anchor='middle' font-family='Inter,Arial,sans-serif' font-size='34' font-weight='700' fill='white'%3EB%3C/text%3E%3C/svg%3E" />
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
  <style>
    body { font-family: 'Inter', system-ui, -apple-system, sans-serif; }
    .card { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 1rem; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04); }
    details > summary { list-style: none; }
    details > summary::-webkit-details-marker { display: none; }
  </style>
</head>
<body class="bg-slate-50 text-slate-800 antialiased min-h-screen">
  <!-- Top Navigation Header -->
  <header class="bg-white border-b border-slate-200 sticky top-0 z-20">
    <div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-4 flex flex-wrap items-center justify-between gap-4">
      <div class="flex items-center gap-3">
        <div class="w-10 h-10 rounded-xl bg-sky-600 text-white flex items-center justify-center font-bold text-lg shadow-sm">B</div>
        <div>
          <div class="flex flex-wrap items-center gap-2.5">
            <h1 class="text-lg sm:text-xl font-bold text-slate-900 tracking-tight">Biometric & Multi-Sport Analytics</h1>
            <span id="demo-badge" class="hidden px-2.5 py-0.5 text-xs font-semibold rounded-full bg-amber-100 text-amber-800 border border-amber-200">
              Interactive Demo • 70d Synthetic Data
            </span>
          </div>
          <p class="text-xs sm:text-sm text-slate-500" id="subtitle-meta">Loading biometric & multi-sport telemetry...</p>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <button id="btn-export-csv" type="button" onclick="exportWorkoutsCsv()" class="px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 shadow-sm transition" title="Download filtered workouts &amp; modality KPIs as Excel-ready UTF-8 CSV">
          ⬇ Export CSV
        </button>
        <button id="btn-refresh" type="button" onclick="refreshLiveData()" class="hidden px-3 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 shadow-sm transition">
          ↻ Refresh
        </button>
        <div class="inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs font-medium" role="group" aria-label="Comparison horizon">
          <button id="btn-wow" type="button" aria-pressed="true" onclick="setPeriodMode('wow')" class="px-3 py-1.5 rounded-md bg-white text-slate-900 shadow-sm transition">Weekly (WoW)</button>
          <button id="btn-mom" type="button" aria-pressed="false" onclick="setPeriodMode('mom')" class="px-3 py-1.5 rounded-md text-slate-600 hover:text-slate-900 transition">Monthly (MoM)</button>
        </div>
      </div>
    </div>
  </header>

  <main class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-6">
    <!-- Empty-State & Error Guidance Banners -->
    <div id="fetch-error-banner" class="hidden rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800"></div>
    <div id="empty-banner" class="hidden rounded-xl border border-sky-200 bg-sky-50 px-4 py-3 text-xs text-sky-900">
      <strong>Local SQLite database is currently empty.</strong> Run
      <code class="px-1.5 py-0.5 rounded bg-white border border-sky-200 font-mono">python -m src.main --mock --dry-run --days 70</code>
      to populate synthetic multi-sport & wellness telemetry, or run without <code class="font-mono">--mock</code> using your Intervals.icu credentials.
    </div>

    <!-- 1. KPI Cards & Recovery Gauge -->
    <section class="grid grid-cols-1 md:grid-cols-12 gap-4">
      <!-- Readiness Semi-Gauge Card -->
      <div class="card p-5 md:col-span-4 flex flex-col justify-between">
        <div class="flex items-center justify-between">
          <span class="text-xs font-semibold uppercase tracking-wider text-slate-400">Readiness & Recovery</span>
          <span id="status-pill" class="px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">—</span>
        </div>
        <div class="relative h-36 flex items-center justify-center my-1">
          <canvas id="gaugeChart"></canvas>
          <div class="absolute inset-0 flex flex-col items-center justify-end pb-3 pointer-events-none">
            <span id="readiness-score" class="text-3xl font-bold text-slate-900">—</span>
            <span class="text-xs text-slate-400 font-medium">/ 100 readiness score</span>
          </div>
        </div>
        <p id="summary-text" class="text-xs text-slate-600 leading-relaxed bg-slate-50 rounded-lg p-3 border border-slate-100"></p>
      </div>

      <!-- 4 Core Biometric & Multi-Sport KPIs -->
      <div class="md:col-span-8 grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div class="card p-5 flex flex-col justify-between">
          <div class="flex justify-between items-start">
            <div>
              <p class="text-xs font-semibold uppercase tracking-wider text-slate-400">Resting Heart Rate (RHR)</p>
              <h3 id="kpi-rhr" class="text-2xl font-bold text-slate-900 mt-1">—</h3>
            </div>
            <span id="kpi-rhr-delta" class="text-xs font-medium px-2 py-1 rounded-md bg-slate-100 text-slate-600">—</span>
          </div>
          <p id="kpi-rhr-sub" class="text-xs text-slate-500 mt-3">30d Rolling Baseline: —</p>
        </div>

        <div class="card p-5 flex flex-col justify-between">
          <div class="flex justify-between items-start">
            <div>
              <p class="text-xs font-semibold uppercase tracking-wider text-slate-400">Sleep Duration & Score</p>
              <h3 id="kpi-sleep" class="text-2xl font-bold text-slate-900 mt-1">—</h3>
            </div>
            <span id="kpi-sleep-delta" class="text-xs font-medium px-2 py-1 rounded-md bg-slate-100 text-slate-600">—</span>
          </div>
          <p id="kpi-sleep-sub" class="text-xs text-slate-500 mt-3">Avg Sleep Score: —</p>
        </div>

        <div class="card p-5 flex flex-col justify-between">
          <div class="flex justify-between items-start">
            <div>
              <p class="text-xs font-semibold uppercase tracking-wider text-slate-400">Banister Load (CTL / ATL / TSB)</p>
              <h3 id="kpi-banister" class="text-2xl font-bold text-slate-900 mt-1">—</h3>
            </div>
            <span id="kpi-acwr" class="text-xs font-medium px-2 py-1 rounded-md bg-sky-50 text-sky-700 border border-sky-100">ACWR —</span>
          </div>
          <p id="kpi-banister-sub" class="text-xs text-slate-500 mt-3">VO2Max: — | Weight: —</p>
        </div>

        <div class="card p-5 flex flex-col justify-between">
          <div class="flex justify-between items-start">
            <div>
              <p id="kpi-ms-label" class="text-xs font-semibold uppercase tracking-wider text-slate-400">Multi-Sport Volume (7 Days)</p>
              <h3 id="kpi-ms-main" class="text-2xl font-bold text-slate-900 mt-1">—</h3>
            </div>
            <span id="kpi-ms-delta" class="text-xs font-medium px-2 py-1 rounded-md bg-slate-100 text-slate-600">—</span>
          </div>
          <p id="kpi-ms-sub" class="text-xs text-slate-500 mt-3">Active Calories: — | ICU Load: —</p>
        </div>
      </div>
    </section>

    <!-- 2. PRIMARY HERO: Multi-Sport Workload, Volume & Intensity Breakdown -->
    <section class="grid grid-cols-1 lg:grid-cols-12 gap-6">
      <div class="card p-6 lg:col-span-8">
        <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
          <div>
            <h2 id="ms-hero-title" class="text-base font-bold text-slate-900">Multi-Sport Workload & Intensity Breakdown</h2>
            <p class="text-xs text-slate-500">Compares ICU training load (Current vs Prior period) alongside average cardiovascular intensity (HR bpm) across sports</p>
          </div>
          <div class="flex flex-wrap gap-2 text-xs">
            <span id="ms-pill-days" class="px-3 py-1 rounded-full bg-sky-50 text-sky-700 font-semibold border border-sky-200">Active Days: —</span>
            <span id="ms-pill-kcal" class="px-3 py-1 rounded-full bg-emerald-50 text-emerald-700 font-semibold border border-emerald-200">Calories: —</span>
          </div>
        </div>
        <div class="h-72">
          <canvas id="msHeroChart"></canvas>
        </div>
      </div>

      <div class="card p-6 lg:col-span-4 flex flex-col justify-between">
        <div class="mb-2">
          <h2 id="ms-share-title" class="text-base font-bold text-slate-900">Training Load Distribution (%)</h2>
          <p class="text-xs text-slate-500">Proportional physiological load across endurance, racket, HIIT & strength modalities</p>
        </div>
        <div class="h-64 flex items-center justify-center">
          <canvas id="msShareChart"></canvas>
        </div>
      </div>
    </section>

    <!-- 2B. 5-Zone Cardiovascular Polarization & Physiological Insights -->
    <section class="card p-6 space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id="hrz-title" class="text-base font-bold text-slate-900">5-Zone Cardiovascular Polarization & Recovery Lag Insights</h2>
          <p id="hrz-subtitle" class="text-xs text-slate-500">Time-in-zone distribution across Z1 Recovery → Z5 Anaerobic alongside Foster's Monotony & Strain</p>
        </div>
        <div class="flex flex-wrap gap-2 text-xs">
          <span id="pill-monotony" class="px-3 py-1 rounded-full bg-slate-100 text-slate-700 font-semibold border border-slate-200">Monotony: —</span>
          <span id="pill-strain" class="px-3 py-1 rounded-full bg-indigo-50 text-indigo-700 font-semibold border border-indigo-200">Weekly Strain: —</span>
          <span id="pill-polarization" class="px-3 py-1 rounded-full bg-emerald-50 text-emerald-700 font-semibold border border-emerald-200">—</span>
        </div>
      </div>

      <!-- Proportional 5-Zone Stacked Progress Bar -->
      <div>
        <div id="hrz-bar" class="w-full h-4 rounded-full overflow-hidden flex bg-slate-100"></div>
        <div id="hrz-legend" class="grid grid-cols-2 sm:grid-cols-5 gap-2 mt-3 text-xs"></div>
      </div>

      <div id="corr-banner" class="rounded-xl bg-slate-50 border border-slate-200/80 px-4 py-2.5 text-xs text-slate-600"></div>
    </section>

    <!-- 3. Wellness 30d Trend & Banister 60d Impulse-Response Curve -->
    <section class="grid grid-cols-1 lg:grid-cols-12 gap-6">
      <div class="card p-6 lg:col-span-6">
        <div class="mb-4">
          <h2 class="text-base font-bold text-slate-900">30-Day RHR & Sleep Trend (vs 30d Rolling Baseline)</h2>
          <p class="text-xs text-slate-500">Tracks daily autonomic nervous system response (Resting HR) alongside nightly sleep duration</p>
        </div>
        <div class="h-72">
          <canvas id="wellnessTrendChart"></canvas>
        </div>
      </div>

      <div class="card p-6 lg:col-span-6">
        <div class="mb-4">
          <h2 class="text-base font-bold text-slate-900">60-Day Banister Curve — Fitness (CTL), Fatigue (ATL) & Form (TSB)</h2>
          <p class="text-xs text-slate-500">42-day Chronic Training Load (CTL), 7-day Acute Training Load (ATL), and Training Stress Balance (TSB)</p>
        </div>
        <div class="h-72">
          <canvas id="banisterChart"></canvas>
        </div>
      </div>
    </section>

    <!-- 4. Multi-Sport Modality Table & Top Highlighted Workouts -->
    <section class="grid grid-cols-1 lg:grid-cols-12 gap-6">
      <div class="card p-6 lg:col-span-7 overflow-x-auto">
        <h3 id="ms-table-title" class="text-sm font-bold text-slate-900 mb-3">Multi-Sport Modality Breakdown</h3>
        <table class="w-full text-xs text-left border-collapse">
          <thead>
            <tr class="border-b border-slate-200 text-slate-400 uppercase">
              <th class="py-2 pr-3">Sport Modality</th>
              <th class="py-2 px-2 text-center">Sessions</th>
              <th class="py-2 px-2 text-right">Duration</th>
              <th class="py-2 px-2 text-right">Share</th>
              <th class="py-2 px-2 text-right">Calories</th>
              <th class="py-2 px-2 text-right">ICU Load</th>
              <th class="py-2 pl-2 text-right">Avg / Max HR</th>
            </tr>
          </thead>
          <tbody id="ms-table-body" class="divide-y divide-slate-100"></tbody>
        </table>
      </div>

      <div class="card p-6 lg:col-span-5 overflow-x-auto">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h3 class="text-sm font-bold text-slate-900">Top Highlighted Workouts</h3>
          <div id="sport-filter-bar" class="flex flex-wrap gap-1"></div>
        </div>
        <table class="w-full text-xs text-left border-collapse">
          <thead>
            <tr class="border-b border-slate-200 text-slate-400 uppercase">
              <th class="py-2 pr-2">Date</th>
              <th class="py-2 px-2">Session</th>
              <th class="py-2 px-2 text-right">Duration</th>
              <th class="py-2 px-2 text-right">HR</th>
              <th class="py-2 pl-2 text-right">Load</th>
            </tr>
          </thead>
          <tbody id="highlight-table-body" class="divide-y divide-slate-100"></tbody>
        </table>
      </div>
    </section>

    <!-- 5. CONDITIONAL SECONDARY PANEL: Pool Swim .FIT Denoising Audit (Auto-hidden when 0 swims) -->
    <details id="swim-optional-panel" class="card hidden">
      <summary class="px-6 py-4 cursor-pointer select-none flex flex-wrap items-center justify-between gap-3 hover:bg-slate-50/80 rounded-2xl transition">
        <div class="flex items-center gap-2.5">
          <span class="px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide rounded bg-slate-100 text-slate-600 border border-slate-200">Optional Telemetry Module</span>
          <span class="text-sm font-semibold text-slate-800">Pool Swim Binary .FIT Sensor Denoising Audit</span>
          <span id="swim-optional-count" class="text-xs text-slate-500"></span>
        </div>
        <span class="text-xs font-medium text-sky-600">Click to expand / collapse ▾</span>
      </summary>
      <div class="px-6 pb-6 pt-2 border-t border-slate-100 space-y-5">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <p class="text-xs text-slate-500">Auxiliary 25m pool accelerometer audit — filters turn glitches & merges mid-pool split-lap pairs (<code class="font-mono">MID_POOL_SPLIT_PAIR</code>)</p>
          <div class="flex flex-wrap gap-2 text-xs">
            <span id="swim-pill-true" class="px-3 py-1 rounded-full bg-sky-50 text-sky-700 font-semibold border border-sky-200">True Swim: —</span>
            <span id="swim-pill-removed" class="px-3 py-1 rounded-full bg-rose-50 text-rose-700 font-semibold border border-rose-200">Filtered: —</span>
            <span id="swim-pill-swolf" class="px-3 py-1 rounded-full bg-indigo-50 text-indigo-700 font-semibold border border-indigo-200">True SWOLF: —</span>
          </div>
        </div>
        <div class="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          <div class="lg:col-span-7 h-60">
            <canvas id="swimAuditChart"></canvas>
          </div>
          <div class="lg:col-span-5 overflow-x-auto">
            <table class="w-full text-xs text-left border-collapse">
              <thead>
                <tr class="border-b border-slate-200 text-slate-400 uppercase">
                  <th class="py-2 pr-2">Session</th>
                  <th class="py-2 px-2 text-right">Raw → True</th>
                  <th class="py-2 px-2 text-center">Phantoms</th>
                  <th class="py-2 px-2 text-right">Pace</th>
                  <th class="py-2 pl-2 text-right">SWOLF</th>
                </tr>
              </thead>
              <tbody id="swim-table-body" class="divide-y divide-slate-100"></tbody>
            </table>
          </div>
        </div>
      </div>
    </details>
  </main>

  <footer class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 text-center text-xs text-slate-400">
    Biometric &amp; Multi-Sport ETL Pipeline • Python 3.11 + FastAPI + FastMCP + SQLite ·
    <a href="https://github.com/duynguyen1012/biometric-etl" target="_blank" rel="noopener noreferrer" class="underline hover:text-slate-600">GitHub Repo</a> ·
    <a href="https://www.linkedin.com/in/ducduynguyen1012" target="_blank" rel="noopener noreferrer" class="underline hover:text-slate-600">LinkedIn</a>
  </footer>

  <script>
    window.__EMBEDDED_DASHBOARD_DATA__ = __EMBEDDED_JSON_PLACEHOLDER__;
    let dashboardData = null;
    let periodMode = 'wow';
    let selectedSportFilter = 'ALL';
    let charts = {};

    const STATUS_STYLES = {
      OPTIMAL: { pill: 'bg-emerald-50 text-emerald-700 border-emerald-200', color: '#10b981' },
      NORMAL: { pill: 'bg-sky-50 text-sky-700 border-sky-200', color: '#0284c7' },
      STRAINED: { pill: 'bg-amber-50 text-amber-700 border-amber-200', color: '#f59e0b' },
      RED_FLAG: { pill: 'bg-rose-50 text-rose-700 border-rose-200', color: '#e11d48' },
      INSUFFICIENT_DATA: { pill: 'bg-slate-100 text-slate-600 border-slate-200', color: '#64748b' }
    };

    const SPORT_PALETTE = ['#0284c7', '#6366f1', '#10b981', '#f59e0b', '#ec4899', '#14b8a6', '#8b5cf6', '#64748b'];

    function escapeHtml(val) {
      return String(val ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function showFetchError(msg) {
      const el = document.getElementById('fetch-error-banner');
      if (!msg) {
        el.classList.add('hidden');
        el.textContent = '';
        return;
      }
      el.textContent = msg;
      el.classList.remove('hidden');
    }

    function formatSportNameEn(rawLabel) {
      if (!rawLabel) return 'Other';
      const s = String(rawLabel);
      if (s.includes('Gym') || s.includes('Kháng lực') || s.includes('Workout')) return '🏋️ Strength & Gym';
      if (s.includes('Badminton') || s.includes('vợt')) return '🏸 Badminton';
      if (s.includes('Run') || s.includes('Chạy bộ')) return '🏃 Running';
      if (s.includes('Ride') || s.includes('Đạp xe')) return '🚴 Cycling';
      if (s.includes('HIIT')) return '🔥 HIIT';
      if (s.includes('Walk') || s.includes('Đi bộ')) return '🚶 Walking';
      if (s.includes('Stepper') || s.includes('Cardio')) return '⚡ Indoor Cardio';
      if (s.includes('Swim') || s.includes('Bơi')) return '🏊 Pool Swim';
      if (s.includes('Khác') || s.includes('Other')) return '🏅 Other Sports';
      return s;
    }

    function fmtSigned(val, decimals = 1, suffix = '') {
      if (val === null || val === undefined) return '—';
      const sign = val > 0 ? '+' : '';
      return `${sign}${Number(val).toFixed(decimals)}${suffix}`;
    }

    function fmtHoursMins(mins) {
      const m = Math.round(mins || 0);
      const h = Math.floor(m / 60);
      const rem = m % 60;
      return h > 0 ? `${h}h ${String(rem).padStart(2, '0')}m` : `${rem}m`;
    }

    function setPeriodMode(mode) {
      periodMode = mode;
      const btnWow = document.getElementById('btn-wow');
      const btnMom = document.getElementById('btn-mom');
      if (mode === 'wow') {
        btnWow.className = 'px-3 py-1.5 rounded-md bg-white text-slate-900 shadow-sm transition';
        btnMom.className = 'px-3 py-1.5 rounded-md text-slate-600 hover:text-slate-900 transition';
        btnWow.setAttribute('aria-pressed', 'true');
        btnMom.setAttribute('aria-pressed', 'false');
      } else {
        btnMom.className = 'px-3 py-1.5 rounded-md bg-white text-slate-900 shadow-sm transition';
        btnWow.className = 'px-3 py-1.5 rounded-md text-slate-600 hover:text-slate-900 transition';
        btnMom.setAttribute('aria-pressed', 'true');
        btnWow.setAttribute('aria-pressed', 'false');
      }
      if (dashboardData) renderAll(dashboardData);
    }

    function destroyChart(key) {
      if (charts[key]) {
        charts[key].destroy();
        delete charts[key];
      }
    }

    function renderAll(data) {
      const snap = data.snapshot;
      const currMonthLbl = data.month_curr_label_en || 'Current 30d';
      const prevMonthLbl = data.month_prev_label_en || 'Prior 30d';

      if (data.is_demo) {
        document.getElementById('demo-badge').classList.remove('hidden');
      }

      const isEmpty = (!data.banister_60d_series || data.banister_60d_series.length === 0) &&
                      (!snap.multisport_wow || snap.multisport_wow.sessions_curr === 0);
      document.getElementById('empty-banner').classList.toggle('hidden', !isEmpty);

      document.getElementById('subtitle-meta').textContent =
        `As of (${snap.timezone_name}): ${snap.as_of_date} • 7d Window: ${snap.window_7d_start} → ${snap.as_of_date} • Monthly Window: ${currMonthLbl}`;

      const st = STATUS_STYLES[snap.recovery_status] || STATUS_STYLES.NORMAL;
      const pill = document.getElementById('status-pill');
      pill.textContent = snap.recovery_status;
      pill.className = `px-2.5 py-0.5 rounded-full text-xs font-semibold border ${st.pill}`;
      document.getElementById('readiness-score').textContent = snap.recovery_score;
      document.getElementById('summary-text').textContent = data.status_summary_en || snap.recovery_status;

      // 1. Gauge Chart
      destroyChart('gauge');
      charts.gauge = new Chart(document.getElementById('gaugeChart'), {
        type: 'doughnut',
        data: {
          datasets: [{
            data: [snap.recovery_score, Math.max(0, 100 - snap.recovery_score)],
            backgroundColor: [st.color, '#f1f5f9'],
            borderWidth: 0,
            circumference: 180,
            rotation: 270,
            cutout: '78%'
          }]
        },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { enabled: false } } }
      });

      // KPI Cards (WoW vs MoM)
      const isWow = periodMode === 'wow';
      const rhrBase = snap.biometric_baselines.rhr_bpm;
      const rhrMom = snap.monthly_biometrics.rhr_bpm;
      if (isWow && rhrBase) {
        document.getElementById('kpi-rhr').textContent = `${rhrBase.avg_7d ?? '—'} bpm`;
        document.getElementById('kpi-rhr-delta').textContent = `${fmtSigned(rhrBase.wow_delta_abs, 1, ' bpm')} WoW`;
        document.getElementById('kpi-rhr-sub').textContent = `30d Baseline: ${rhrBase.avg_30d ?? '—'} bpm (±${rhrBase.std_30d ?? 0})`;
      } else if (rhrMom) {
        document.getElementById('kpi-rhr').textContent = `${rhrMom.avg_curr_month ?? '—'} bpm`;
        document.getElementById('kpi-rhr-delta').textContent = `${fmtSigned(rhrMom.mom_delta_abs, 1, ' bpm')} MoM`;
        document.getElementById('kpi-rhr-sub').textContent = `${prevMonthLbl}: ${rhrMom.avg_prev_month ?? '—'} bpm`;
      }

      const slpBase = snap.biometric_baselines.sleep_total_min;
      const slpSc = snap.biometric_baselines.sleep_score;
      const slpMom = snap.monthly_biometrics.sleep_total_min;
      if (isWow && slpBase) {
        const hrs = slpBase.avg_7d ? (slpBase.avg_7d / 60).toFixed(2) : '—';
        document.getElementById('kpi-sleep').textContent = `${hrs} hrs/night`;
        document.getElementById('kpi-sleep-delta').textContent = `${fmtSigned(slpBase.wow_delta_pct, 1, '%')} WoW`;
        document.getElementById('kpi-sleep-sub').textContent = `7d Avg Sleep Score: ${slpSc?.avg_7d ?? '—'} / 100`;
      } else if (slpMom) {
        const hrs = slpMom.avg_curr_month ? (slpMom.avg_curr_month / 60).toFixed(2) : '—';
        document.getElementById('kpi-sleep').textContent = `${hrs} hrs/night`;
        document.getElementById('kpi-sleep-delta').textContent = `${fmtSigned(slpMom.mom_delta_pct, 1, '%')} MoM`;
        document.getElementById('kpi-sleep-sub').textContent = `Sleep Score (${currMonthLbl}): ${snap.monthly_biometrics.sleep_score?.avg_curr_month ?? '—'} / 100`;
      }

      const tl = snap.training_load;
      document.getElementById('kpi-banister').textContent =
        `${tl.latest_ctl?.toFixed(1) ?? '—'} / ${tl.latest_atl?.toFixed(1) ?? '—'} / ${fmtSigned(tl.latest_tsb, 1)}`;
      document.getElementById('kpi-acwr').textContent = `ACWR ${tl.latest_acwr?.toFixed(2) ?? '—'}`;
      document.getElementById('kpi-banister-sub').textContent =
        `VO2Max: ${tl.latest_vo2max ?? '—'} ml/kg/min • Weight: ${tl.latest_weight_kg ?? '—'} kg`;

      const ms = isWow ? snap.multisport_wow : snap.multisport_mom;
      document.getElementById('kpi-ms-label').textContent = isWow
        ? 'Multi-Sport Volume (Current 7d)'
        : `Multi-Sport Volume (${currMonthLbl})`;
      document.getElementById('kpi-ms-main').textContent =
        `${ms.sessions_curr} sessions • ${fmtHoursMins(ms.duration_min_curr)}`;
      document.getElementById('kpi-ms-delta').textContent =
        `${fmtSigned(ms.duration_delta_pct, 1, '%')} ${isWow ? 'WoW' : 'MoM'}`;
      document.getElementById('kpi-ms-sub').textContent =
        `Active Calories: ${Math.round(ms.calories_curr).toLocaleString()} kcal • Total ICU Load: ${Math.round(ms.load_curr)}`;

      // 2. PRIMARY HERO: Multi-Sport Workload & Intensity Breakdown
      document.getElementById('ms-hero-title').textContent = isWow
        ? 'Multi-Sport Workload & Intensity Breakdown (Weekly WoW)'
        : `Multi-Sport Workload & Intensity Breakdown (${currMonthLbl} vs ${prevMonthLbl})`;
      document.getElementById('ms-share-title').textContent = isWow
        ? '7-Day Load Share (%)'
        : `${currMonthLbl} Load Share (%)`;
      document.getElementById('ms-pill-days').textContent = isWow
        ? `Active Days: ${ms.active_days_curr}/7d`
        : `Active Days: ${ms.active_days_curr}d`;
      document.getElementById('ms-pill-kcal').textContent =
        `Calories: ${Math.round(ms.calories_curr).toLocaleString()} kcal (${fmtSigned(ms.calories_delta_pct, 1, '%')})`;

      const spRows = ms.by_sport || [];
      destroyChart('msHero');
      charts.msHero = new Chart(document.getElementById('msHeroChart'), {
        type: 'bar',
        data: {
          labels: spRows.map(r => formatSportNameEn(r.sport_group)),
          datasets: [
            {
              label: isWow ? 'Current 7d Load' : `${currMonthLbl} Load`,
              data: spRows.map(r => r.load_curr),
              backgroundColor: '#0284c7',
              borderRadius: 6,
              yAxisID: 'y'
            },
            {
              label: isWow ? 'Prior 7d Load' : `${prevMonthLbl} Load`,
              data: spRows.map(r => r.load_prev),
              backgroundColor: '#cbd5e1',
              borderRadius: 6,
              yAxisID: 'y'
            },
            {
              type: 'line',
              label: 'Avg Heart Rate (bpm)',
              data: spRows.map(r => r.avg_hr_curr),
              borderColor: '#e11d48',
              backgroundColor: '#e11d48',
              tension: 0.3,
              pointRadius: 4,
              yAxisID: 'y1'
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: {
            y: { position: 'left', title: { display: true, text: 'ICU Training Load' }, grid: { color: '#f1f5f9' } },
            y1: { position: 'right', min: 80, max: 190, title: { display: true, text: 'Avg HR (bpm)' }, grid: { drawOnChartArea: false } }
          }
        }
      });

      destroyChart('msShare');
      const activeSpRows = spRows.filter(r => r.load_curr > 0 || r.duration_min_curr > 0);
      charts.msShare = new Chart(document.getElementById('msShareChart'), {
        type: 'doughnut',
        data: {
          labels: activeSpRows.map(r => formatSportNameEn(r.sport_group)),
          datasets: [{
            data: activeSpRows.map(r => r.load_share_pct || r.duration_share_pct || 0),
            backgroundColor: activeSpRows.map((_, i) => SPORT_PALETTE[i % SPORT_PALETTE.length]),
            borderWidth: 2,
            borderColor: '#ffffff',
            cutout: '62%'
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: { position: 'bottom', labels: { boxWidth: 10, font: { size: 11 } } }
          }
        }
      });

      // 2B. 5-Zone Cardiovascular Polarization & Foster Monotony / Recovery Lag
      const hz = isWow ? snap.hr_zones_7d : snap.hr_zones_curr_month;
      document.getElementById('hrz-title').textContent = isWow
        ? '5-Zone Cardiovascular Polarization & Recovery Lag Insights (7d)'
        : `5-Zone Cardiovascular Polarization & Recovery Lag Insights (${currMonthLbl})`;
      document.getElementById('pill-monotony').textContent =
        `Monotony: ${tl.weekly_monotony !== null && tl.weekly_monotony !== undefined ? tl.weekly_monotony.toFixed(2) : '—'}`;
      document.getElementById('pill-strain').textContent =
        `Weekly Strain: ${tl.weekly_strain !== null && tl.weekly_strain !== undefined ? Math.round(tl.weekly_strain) : '—'}`;
      document.getElementById('pill-polarization').textContent =
        hz && hz.total_tracked_min > 0
          ? `Z1–Z2 Base: ${hz.low_aerobic_pct.toFixed(0)}% • Z5: ${hz.high_anaerobic_pct.toFixed(0)}%`
          : 'HR Zones: —';

      const zoneDefs = [
        { key: 'Z1 Recovery', mins: hz?.z1_min || 0, color: '#94a3b8' },
        { key: 'Z2 Aerobic', mins: hz?.z2_min || 0, color: '#0ea5e9' },
        { key: 'Z3 Tempo', mins: hz?.z3_min || 0, color: '#10b981' },
        { key: 'Z4 Threshold', mins: hz?.z4_min || 0, color: '#f59e0b' },
        { key: 'Z5 Anaerobic', mins: hz?.z5_min || 0, color: '#e11d48' }
      ];
      const totZ = Math.max(hz?.total_tracked_min || 0, 0.1);
      document.getElementById('hrz-bar').innerHTML = (hz && hz.total_tracked_min > 0)
        ? zoneDefs.map(z => {
            const pct = Math.max(0, (z.mins / totZ) * 100);
            return pct > 0 ? `<div style="width:${pct.toFixed(2)}%;background:${z.color}" title="${z.key}: ${z.mins.toFixed(0)}m (${pct.toFixed(1)}%)"></div>` : '';
          }).join('')
        : `<div class="w-full bg-slate-200"></div>`;

      document.getElementById('hrz-legend').innerHTML = zoneDefs.map(z => {
        const pct = (hz && hz.total_tracked_min > 0) ? ((z.mins / totZ) * 100).toFixed(0) : '0';
        return `
          <div class="flex items-center gap-2 rounded-lg border border-slate-100 bg-slate-50/70 px-2.5 py-1.5">
            <span class="w-2.5 h-2.5 rounded-full shrink-0" style="background:${z.color}"></span>
            <div class="truncate">
              <div class="font-semibold text-slate-700 truncate">${z.key}</div>
              <div class="text-[11px] text-slate-500">${Math.round(z.mins)}m (${pct}%)</div>
            </div>
          </div>`;
      }).join('');

      const corr = snap.recovery_correlation;
      document.getElementById('corr-banner').innerHTML =
        `<span class="font-semibold text-slate-800">Physiology &amp; Recovery Lag:</span> ${escapeHtml(hz?.polarization_note_en || '')} ${corr?.insight_en ? '• ' + escapeHtml(corr.insight_en) : ''}`;

      // 3. Wellness 30d Trend Chart
      destroyChart('wellness');
      const w30 = data.wellness_30d_series || [];
      charts.wellness = new Chart(document.getElementById('wellnessTrendChart'), {
        type: 'line',
        data: {
          labels: w30.map(p => p.date.slice(5)),
          datasets: [
            {
              label: 'RHR (bpm)',
              data: w30.map(p => p.rhr_bpm),
              borderColor: '#e11d48',
              backgroundColor: 'rgba(225, 29, 72, 0.08)',
              tension: 0.3,
              pointRadius: 2.5,
              yAxisID: 'y'
            },
            {
              label: '30d RHR Baseline',
              data: w30.map(() => data.rhr_baseline_30d),
              borderColor: '#fda4af',
              borderDash: [5, 5],
              pointRadius: 0,
              yAxisID: 'y'
            },
            {
              type: 'bar',
              label: 'Sleep (hrs)',
              data: w30.map(p => p.sleep_hours),
              backgroundColor: 'rgba(14, 165, 233, 0.22)',
              borderColor: 'rgba(14, 165, 233, 0.6)',
              borderWidth: 1,
              borderRadius: 4,
              yAxisID: 'y1'
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: {
            y: { position: 'left', title: { display: true, text: 'RHR (bpm)' }, grid: { color: '#f1f5f9' } },
            y1: { position: 'right', min: 0, max: 11, title: { display: true, text: 'Sleep (hrs)' }, grid: { drawOnChartArea: false } }
          }
        }
      });

      // 4. Banister 60d Chart
      destroyChart('banister');
      const b60 = data.banister_60d_series || [];
      charts.banister = new Chart(document.getElementById('banisterChart'), {
        type: 'line',
        data: {
          labels: b60.map(p => p.date.slice(5)),
          datasets: [
            {
              label: 'Fitness (CTL 42d)',
              data: b60.map(p => p.ctl),
              borderColor: '#0284c7',
              backgroundColor: 'rgba(2, 132, 199, 0.10)',
              fill: true,
              tension: 0.3,
              pointRadius: 0
            },
            {
              label: 'Fatigue (ATL 7d)',
              data: b60.map(p => p.atl),
              borderColor: '#f59e0b',
              tension: 0.3,
              pointRadius: 0
            },
            {
              type: 'bar',
              label: 'Form (TSB = CTL - ATL)',
              data: b60.map(p => p.tsb),
              backgroundColor: b60.map(p => (p.tsb ?? 0) >= 0 ? 'rgba(16, 185, 129, 0.35)' : 'rgba(244, 63, 94, 0.25)'),
              borderRadius: 2
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'index', intersect: false },
          scales: { y: { grid: { color: '#f1f5f9' } } }
        }
      });

      // 5. Multi-sport Table & Top Highlighted Workouts
      document.getElementById('ms-table-title').textContent = isWow
        ? 'Multi-Sport Modality Breakdown (Current vs Prior 7d)'
        : `Multi-Sport Modality Breakdown (${currMonthLbl} vs ${prevMonthLbl})`;
      const msBody = document.getElementById('ms-table-body');
      msBody.innerHTML = spRows.map(r => {
        const hrText = r.avg_hr_curr
          ? `${Math.round(r.avg_hr_curr)}${r.max_hr_curr ? ' / ' + Math.round(r.max_hr_curr) : ''} bpm`
          : '—';
        return `
        <tr>
          <td class="py-2 pr-3 font-medium text-slate-800">${escapeHtml(formatSportNameEn(r.sport_group))}</td>
          <td class="py-2 px-2 text-center text-slate-600">${r.sessions_curr} <span class="text-slate-400">/ ${r.sessions_prev}</span></td>
          <td class="py-2 px-2 text-right font-medium">${fmtHoursMins(r.duration_min_curr)}</td>
          <td class="py-2 px-2 text-right text-slate-600">${(r.load_share_pct ?? 0).toFixed(1)}%</td>
          <td class="py-2 px-2 text-right text-slate-600">${Math.round(r.calories_curr).toLocaleString()} kcal</td>
          <td class="py-2 px-2 text-right font-semibold text-sky-700">${Math.round(r.load_curr)}</td>
          <td class="py-2 pl-2 text-right text-slate-600">${hrText}</td>
        </tr>
      `}).join('');

      const sourceWorkouts = (data.recent_workouts && data.recent_workouts.length > 0)
        ? data.recent_workouts
        : (snap.highlighted_activities_7d || []);
      const sportLabels = ['ALL', ...Array.from(new Set(sourceWorkouts.map(a => formatSportNameEn(a.type))))];
      if (!sportLabels.includes(selectedSportFilter)) selectedSportFilter = 'ALL';

      document.getElementById('sport-filter-bar').innerHTML = sportLabels.map(lbl => {
        const active = lbl === selectedSportFilter;
        const shortLbl = lbl === 'ALL' ? 'All' : lbl.replace(/^[^\w]+/, '').trim().split(' ')[0];
        const cls = active
          ? 'px-2 py-0.5 rounded-md text-[11px] font-semibold bg-sky-600 text-white shadow-sm'
          : 'px-2 py-0.5 rounded-md text-[11px] font-medium bg-slate-100 text-slate-600 hover:bg-slate-200';
        return `<button type="button" data-filter="${escapeHtml(lbl)}" onclick="setSportFilter(this.dataset.filter)" class="${cls}">${escapeHtml(shortLbl)}</button>`;
      }).join('');

      const filteredWorkouts = (selectedSportFilter === 'ALL'
        ? (snap.highlighted_activities_7d && snap.highlighted_activities_7d.length > 0 ? snap.highlighted_activities_7d : sourceWorkouts)
        : sourceWorkouts.filter(a => formatSportNameEn(a.type) === selectedSportFilter)
      ).slice(0, 8);

      const hlBody = document.getElementById('highlight-table-body');
      if (filteredWorkouts.length === 0) {
        hlBody.innerHTML = `<tr><td colspan="5" class="py-4 text-center text-slate-400">No workouts recorded for this filter.</td></tr>`;
      } else {
        hlBody.innerHTML = filteredWorkouts.map(a => {
          const dtShort = escapeHtml(String(a.start_date_local || a.activity_date).slice(5, 16).replace('T', ' '));
          const durStr = fmtHoursMins((a.moving_time_sec || 0) / 60);
          const hrStr = a.avg_hr ? `${Math.round(a.avg_hr)}${a.max_hr ? '/' + Math.round(a.max_hr) : ''}` : '—';
          return `
          <tr>
            <td class="py-2 pr-2 text-slate-500 whitespace-nowrap">${dtShort}</td>
            <td class="py-2 px-2"><div class="font-medium text-slate-800">${escapeHtml(a.name)}</div><div class="text-[11px] text-slate-400">${escapeHtml(formatSportNameEn(a.type))}</div></td>
            <td class="py-2 px-2 text-right font-medium">${durStr}</td>
            <td class="py-2 px-2 text-right text-slate-600">${hrStr}</td>
            <td class="py-2 pl-2 text-right font-semibold text-sky-700">${a.icu_training_load ? Math.round(a.icu_training_load) : '—'}</td>
          </tr>
        `}).join('');
      }

      // 6. CONDITIONAL SECONDARY SWIM AUDIT PANEL (Hidden completely when 0 swims)
      const sPts = data.swim_audit_series || [];
      const swimPanel = document.getElementById('swim-optional-panel');
      destroyChart('swim');

      if (sPts.length === 0) {
        swimPanel.classList.add('hidden');
        document.getElementById('swim-table-body').innerHTML = '';
      } else {
        swimPanel.classList.remove('hidden');
        document.getElementById('swim-optional-count').textContent = `(${sPts.length} session${sPts.length > 1 ? 's' : ''} in history)`;
        const sw = isWow ? snap.swim_summary_7d : snap.swim_summary_curr_month;
        document.getElementById('swim-pill-true').textContent =
          `True Swim: ${Math.round(sw.true_total_distance_m)}m (${sw.sessions_count} sessions)`;
        document.getElementById('swim-pill-removed').textContent =
          `Filtered: -${Math.round(sw.phantom_distance_removed_m)}m (${sw.phantom_laps_removed} phantom laps)`;
        document.getElementById('swim-pill-swolf').textContent =
          `True SWOLF: ${sw.avg_true_swolf ?? '—'} • Pace: ${sw.avg_true_pace_per_100m_str}/100m`;

        charts.swim = new Chart(document.getElementById('swimAuditChart'), {
          type: 'bar',
          data: {
            labels: sPts.map(p => p.date_label),
            datasets: [
              {
                label: 'Raw Watch Distance (m)',
                data: sPts.map(p => p.raw_distance_m),
                backgroundColor: '#cbd5e1',
                borderRadius: 6,
                yAxisID: 'y'
              },
              {
                label: 'Cleaned True Distance (m)',
                data: sPts.map(p => p.true_distance_m),
                backgroundColor: '#0284c7',
                borderRadius: 6,
                yAxisID: 'y'
              },
              {
                type: 'line',
                label: 'True SWOLF (25m)',
                data: sPts.map(p => p.true_swolf),
                borderColor: '#6366f1',
                backgroundColor: '#6366f1',
                tension: 0.3,
                pointRadius: 4,
                yAxisID: 'y1'
              }
            ]
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            scales: {
              y: { position: 'left', title: { display: true, text: 'Distance (m)' }, grid: { color: '#f1f5f9' } },
              y1: { position: 'right', title: { display: true, text: 'SWOLF' }, grid: { drawOnChartArea: false } }
            }
          }
        });

        const swimBody = document.getElementById('swim-table-body');
        swimBody.innerHTML = [...sPts].reverse().slice(0, 6).map(s => `
          <tr>
            <td class="py-2 pr-2 font-medium text-slate-700">${escapeHtml(s.date_label)}</td>
            <td class="py-2 px-2 text-right"><span class="text-slate-400 line-through mr-1">${Math.round(s.raw_distance_m)}</span><span class="font-semibold text-slate-900">${Math.round(s.true_distance_m)}m</span></td>
            <td class="py-2 px-2 text-center">${s.phantom_laps > 0 ? `<span class="px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 font-medium">-${s.phantom_laps}${s.merged_pairs > 0 ? ` (${s.merged_pairs} merged)` : ''}</span>` : '<span class="text-emerald-600">0</span>'}</td>
            <td class="py-2 px-2 text-right font-semibold text-slate-800">${escapeHtml(s.true_pace_str)}</td>
            <td class="py-2 pl-2 text-right font-semibold text-indigo-600">${s.true_swolf ?? '—'}</td>
          </tr>
        `).join('');
      }
    }

    function setSportFilter(filterName) {
      selectedSportFilter = filterName;
      if (dashboardData) renderAll(dashboardData);
    }

    function csvCell(val, isNumeric = false) {
      if (val === null || val === undefined) return '';
      if (isNumeric) return String(val);
      let s = String(val);
      if (/^[=+\-@\t\r]/.test(s)) {
        s = "'" + s;
      }
      return '"' + s.replace(/"/g, '""') + '"';
    }

    function exportWorkoutsCsv() {
      if (!dashboardData || !dashboardData.snapshot) return;
      const snap = dashboardData.snapshot;
      const source = (dashboardData.recent_workouts && dashboardData.recent_workouts.length > 0)
        ? dashboardData.recent_workouts
        : (snap.highlighted_activities_7d || []);
      const rows = selectedSportFilter === 'ALL'
        ? source
        : source.filter(a => formatSportNameEn(a.type) === selectedSportFilter);

      const header = ['Date', 'Start_Time_Local', 'Sport_Modality', 'Session_Name', 'Duration_Min', 'Distance_Km', 'Calories_Kcal', 'Avg_HR_Bpm', 'Max_HR_Bpm', 'ICU_Training_Load'];
      const lines = [header.join(',')];
      for (const a of rows) {
        const durMin = ((a.moving_time_sec || 0) / 60).toFixed(1);
        const distKm = a.distance_m ? (a.distance_m / 1000).toFixed(2) : '';
        lines.push([
          csvCell(a.activity_date),
          csvCell(String(a.start_date_local || '').replace('T', ' ').slice(0, 19)),
          csvCell(formatSportNameEn(a.type)),
          csvCell(a.name),
          csvCell(durMin, true),
          csvCell(distKm, true),
          csvCell(a.calories ?? '', true),
          csvCell(a.avg_hr ?? '', true),
          csvCell(a.max_hr ?? '', true),
          csvCell(a.icu_training_load ?? '', true)
        ].join(','));
      }
      const blob = new Blob(['\uFEFF' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `biometric_workouts_${snap.as_of_date}.csv`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
    }

    async function refreshLiveData() {
      const btn = document.getElementById('btn-refresh');
      btn.textContent = '↻ Refreshing...';
      btn.disabled = true;
      try {
        const resp = await fetch('/api/dashboard?ts=' + Date.now());
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status} ${resp.statusText}`);
        }
        dashboardData = await resp.json();
        showFetchError('');
        renderAll(dashboardData);
      } catch (err) {
        showFetchError(`Unable to refresh telemetry from /api/dashboard (${err?.message || err}). Showing last cached view.`);
      } finally {
        btn.textContent = '↻ Refresh';
        btn.disabled = false;
      }
    }

    async function boot() {
      if (window.__EMBEDDED_DASHBOARD_DATA__) {
        dashboardData = window.__EMBEDDED_DASHBOARD_DATA__;
        renderAll(dashboardData);
        return;
      }
      document.getElementById('btn-refresh').classList.remove('hidden');
      try {
        const resp = await fetch('/api/dashboard');
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status} ${resp.statusText}`);
        }
        dashboardData = await resp.json();
        showFetchError('');
        renderAll(dashboardData);
      } catch (err) {
        showFetchError(`Failed to load telemetry from /api/dashboard (${err?.message || err}). Check that the FastAPI server and SQLite database are accessible.`);
      }
    }

    boot();
  </script>
</body>
</html>
"""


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
    return DASHBOARD_HTML_TEMPLATE.replace("__EMBEDDED_JSON_PLACEHOLDER__", embedded_json)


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
        version="3.2.0",
        openapi_tags=[
            {"name": "Observability", "description": "Container health & SQLite warehouse integrity probes."},
            {"name": "Analytics", "description": "Schema-validated multi-sport & wellness KPI payloads."},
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
