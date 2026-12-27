"""Unit tests for Multi-Sport WoW/MoM Biometric Analyzer, SQLite `activities_all`, and Drive export."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.biometric_analyzer import BiometricAnalyzer, check_is_first_monday_of_month
from src.config import Settings
from src.drive_exporter import (
    GoogleDriveExporter,
    export_snapshot_locally,
    render_markdown_report,
)
from src.models import (
    ActivityRecord,
    CleanedSwimSession,
    RawSwimLap,
    RecoveryStatus,
    Wellness,
)
from src.storage import BiometricStorage


def _make_huawei_wellness_series(
    end_date: date,
    days: int = 65,
    *,
    baseline_rhr: float = 52.0,
    recent_rhr: float = 52.0,
    recent_sleep_min: float = 450.0,
    recent_sleep_score: float = 82.0,
    recent_sleep_quality: int = 2,
    ctl: float = 24.0,
    atl: float = 28.0,
) -> list[Wellness]:
    """Generate synthetic wearable -> Intervals.icu records (HRV/SpO2/N3/REM = None)."""
    records: list[Wellness] = []
    start_date = end_date - timedelta(days=days - 1)
    for i in range(days):
        cur = start_date + timedelta(days=i)
        is_recent = cur >= (end_date - timedelta(days=6))
        jitter = (i % 3 - 1) * 0.5
        records.append(
            Wellness(
                date=cur,
                rhr_bpm=(recent_rhr if is_recent else baseline_rhr) + jitter,
                sleep_total_min=recent_sleep_min if is_recent else 450.0,
                sleep_score=recent_sleep_score if is_recent else 81.0,
                sleep_quality=recent_sleep_quality if is_recent else 2,
                steps=6500 if is_recent else 5500,
                vo2max=48.0,
                weight_kg=68.0,
                ctl=ctl,
                atl=atl,
                ramp_rate=0.2,
                hrv_ms=None,
                spo2_pct=None,
                sleep_n3_min=None,
                sleep_rem_min=None,
            )
        )
    return records


def test_first_monday_detection_and_calendar_vs_rolling_mom() -> None:
    """Verify First Monday of Month flag and Calendar Month vs Rolling 30d MoM window resolution."""
    # 2026-11-02 is Monday (day=2) -> True
    assert check_is_first_monday_of_month(date(2026, 11, 2)) is True
    # 2026-12-07 is Monday (day=7) -> True
    assert check_is_first_monday_of_month(date(2026, 12, 7)) is True
    # 2026-11-09 is 2nd Monday (day=9) -> False
    assert check_is_first_monday_of_month(date(2026, 11, 9)) is False
    # 2026-11-01 is Sunday (day=1) -> False
    assert check_is_first_monday_of_month(date(2026, 11, 1)) is False

    analyzer = BiometricAnalyzer()
    mode_cal, curr_lbl, cs, ce, prev_lbl, ps, pe = analyzer.resolve_monthly_windows(
        date(2026, 12, 7)
    )
    assert mode_cal == "CALENDAR_MONTH"
    assert curr_lbl == "Tháng 11/2026"
    assert (cs, ce) == (date(2026, 11, 1), date(2026, 11, 30))
    assert prev_lbl == "Tháng 10/2026"
    assert (ps, pe) == (date(2026, 10, 1), date(2026, 10, 31))

    mode_roll, _, r_cs, r_ce, _, r_ps, r_pe = analyzer.resolve_monthly_windows(
        date(2026, 11, 29)
    )
    assert mode_roll == "ROLLING_30D"
    assert (r_cs, r_ce) == (date(2026, 10, 31), date(2026, 11, 29))
    assert (r_ps, r_pe) == (date(2026, 10, 1), date(2026, 10, 30))


def test_multisport_wow_mom_and_markdown_modes() -> None:
    """Verify Multi-Sport WoW/MoM aggregation and both compact vs full monthly Markdown rendering."""
    analyzer = BiometricAnalyzer()
    as_of = date(2026, 11, 29)  # Sunday -> is_first_monday_of_month = False by default
    wellness = _make_huawei_wellness_series(
        as_of,
        days=65,
        baseline_rhr=45.0,
        recent_rhr=42.5,
        recent_sleep_min=460.0,
        recent_sleep_score=84.0,
        ctl=14.0,
        atl=19.0,
    )

    activities = [
        # Current 7d (2026-11-23 .. 2026-11-29)
        ActivityRecord(
            activity_id="a_gym_1",
            start_date_local=datetime(2026, 11, 28, 11, 30),
            activity_date=date(2026, 11, 28),
            type="Workout",
            name="Lunch Workout",
            moving_time_sec=3600.0,
            calories=180.0,
            avg_hr=105.0,
            icu_training_load=15.0,
        ),
        ActivityRecord(
            activity_id="a_hiit_1",
            start_date_local=datetime(2026, 11, 29, 9, 0),
            activity_date=date(2026, 11, 29),
            type="HighIntensityIntervalTraining",
            name="Morning HIIT",
            moving_time_sec=1200.0,
            calories=120.0,
            avg_hr=135.0,
            icu_training_load=12.0,
        ),
        ActivityRecord(
            activity_id="a_swim_1",
            start_date_local=datetime(2026, 11, 24, 17, 11),
            activity_date=date(2026, 11, 24),
            type="Swim",
            name="Afternoon Swim",
            moving_time_sec=1247.0,
            distance_m=1100.0,  # Raw distance before swim reconciliation
            calories=101.0,
            avg_hr=128.0,
            icu_training_load=10.0,
        ),
        # Previous 7d (2026-11-16 .. 2026-11-22)
        ActivityRecord(
            activity_id="a_bad_prev",
            start_date_local=datetime(2026, 11, 18, 17, 0),
            activity_date=date(2026, 11, 18),
            type="Badminton",
            name="Afternoon Badminton",
            moving_time_sec=2400.0,
            calories=280.0,
            avg_hr=142.0,
            icu_training_load=30.0,
        ),
        # Previous 30d window (2026-10-01 .. 2026-10-30)
        ActivityRecord(
            activity_id="a_ride_oct",
            start_date_local=datetime(2026, 10, 15, 18, 0),
            activity_date=date(2026, 10, 15),
            type="Ride",
            name="Evening Ride",
            moving_time_sec=1800.0,
            distance_m=8500.0,
            calories=190.0,
            avg_hr=125.0,
            icu_training_load=18.0,
        ),
    ]

    cleaned_swim = CleanedSwimSession(
        activity_id="a_swim_1",
        name="Afternoon Swim",
        start_time=datetime(2026, 11, 24, 17, 11),
        session_date=date(2026, 11, 24),
        pool_length_m=25.0,
        primary_stroke="breaststroke",
        raw_distance_m=1100.0,
        raw_moving_time_sec=1275.0,
        raw_laps_count=44,
        valid_laps_count=40,
        phantom_laps_count=4,
        true_distance_m=1000.0,
        distance_error_m=100.0,
        true_moving_time_sec=1247.0,
        true_pace_per_100m_sec=124.7,
        true_pace_per_100m_str="02:05",
        true_strokes_per_25m=6.0,
        true_swolf=37.2,
        avg_hr_bpm=128.0,
        training_load=10.0,
    )

    # 1. Normal week (IS_FIRST_MONDAY_OF_MONTH = False -> compact monthly summary)
    snap_normal = analyzer.build_weekly_snapshot(
        wellness,
        [cleaned_swim],
        as_of_date=as_of,
        activities=activities,
        force_include_monthly=False,
    )
    assert snap_normal.is_first_monday_of_month is False
    assert snap_normal.recovery_status == RecoveryStatus.OPTIMAL
    assert snap_normal.multisport_wow.sessions_curr == 3
    assert snap_normal.multisport_wow.sessions_prev == 1
    assert snap_normal.multisport_wow.calories_curr == pytest.approx(401.0)
    # Verify swim distance in multi-sport reconciled to True Distance (1.00 km, not 1.10 km)
    swim_grp = next(
        g for g in snap_normal.multisport_wow.by_sport if "Bơi" in g.sport_group
    )
    assert swim_grp.distance_km_curr == pytest.approx(1.00)

    # Verify WoW wellness delta (6500 steps this week vs 5500 prev week = +1000)
    assert snap_normal.biometric_baselines["steps"].wow_delta_abs == pytest.approx(1000.0)

    md_normal = render_markdown_report(snap_normal)
    assert "Weekly Biometric & Multi-Sport Snapshot" in md_normal
    assert "`IS_FIRST_MONDAY_OF_MONTH`:** `False`" in md_normal
    assert "Tóm Tắt Xu Hướng Toàn Tháng" in md_normal
    assert "### 3.1. Nhật Ký Các Buổi Tập Nổi Bật Trong Tuần" in md_normal
    assert "### 3.2. Phụ Lục Kiểm Toán Dữ Liệu Cảm Biến Bơi Lội" in md_normal
    assert "| **HRV (rMSSD)** |" not in md_normal

    # 2. Forced Monthly mode (--include-monthly -> full Section 4.1, 4.2, 4.3)
    snap_monthly = analyzer.build_weekly_snapshot(
        wellness,
        [cleaned_swim],
        as_of_date=as_of,
        activities=activities,
        force_include_monthly=True,
    )
    assert snap_monthly.is_first_monday_of_month is True
    md_monthly = render_markdown_report(snap_monthly)
    assert "`IS_FIRST_MONDAY_OF_MONTH`:** `True`" in md_monthly
    assert "### 4.1. Sinh Trắc Học & Giấc Ngủ Toàn Tháng (MoM)" in md_monthly
    assert "### 4.2. Vận Động Đa Môn Toàn Tháng (MoM)" in md_monthly


def test_zero_swim_sessions_completely_hides_swim_sections_and_prompts() -> None:
    """When 0 swim sessions occur in the period, report hides all swim sub-sections & prompt references."""
    analyzer = BiometricAnalyzer()
    as_of = date(2026, 11, 29)
    wellness = _make_huawei_wellness_series(as_of, days=65)
    non_swim_activities = [
        ActivityRecord(
            activity_id="ns_gym_1",
            start_date_local=datetime(2026, 11, 28, 17, 30),
            activity_date=date(2026, 11, 28),
            type="Workout",
            name="Strength & Conditioning",
            moving_time_sec=3600.0,
            calories=280.0,
            avg_hr=118.0,
            max_hr=152.0,
            icu_training_load=24.0,
        ),
        ActivityRecord(
            activity_id="ns_bad_1",
            start_date_local=datetime(2026, 11, 26, 19, 0),
            activity_date=date(2026, 11, 26),
            type="Badminton",
            name="Evening Badminton",
            moving_time_sec=3300.0,
            calories=410.0,
            avg_hr=146.0,
            max_hr=179.0,
            icu_training_load=42.0,
        ),
        ActivityRecord(
            activity_id="ns_run_1",
            start_date_local=datetime(2026, 11, 24, 6, 15),
            activity_date=date(2026, 11, 24),
            type="Run",
            name="Morning Run",
            moving_time_sec=2100.0,
            distance_m=6200.0,
            calories=390.0,
            avg_hr=151.0,
            max_hr=173.0,
            icu_training_load=36.0,
        ),
    ]

    for include_monthly in (False, True):
        snap = analyzer.build_weekly_snapshot(
            wellness,
            [],  # Zero swim sessions!
            as_of_date=as_of,
            activities=non_swim_activities,
            force_include_monthly=include_monthly,
        )
        assert snap.swim_summary_7d.sessions_count == 0
        assert len(snap.highlighted_activities_7d) == 3
        total_share = sum(r.load_share_pct for r in snap.multisport_wow.by_sport)
        assert total_share == pytest.approx(100.0, abs=0.3)

        md = render_markdown_report(snap)
        assert "### 3.1. Nhật Ký Các Buổi Tập Nổi Bật Trong Tuần" in md
        assert "Evening Badminton" in md
        assert "Strength & Conditioning" in md
        # Verify complete absence of any swim audit tables, SWOLF, or swim mentions in prompts
        lowered = md.lower()
        assert "bơi" not in lowered
        assert "swolf" not in lowered
        assert "vòng ảo" not in lowered
        assert "3.2." not in md
        assert "4.3." not in md


def test_recovery_status_red_flag_and_strained() -> None:
    """Verify RED_FLAG and STRAINED recovery status classifications."""
    analyzer = BiometricAnalyzer()
    as_of = date(2026, 11, 29)

    red_records = _make_huawei_wellness_series(
        as_of,
        days=35,
        baseline_rhr=43.0,
        recent_rhr=49.5,
        ctl=12.0,
        atl=40.0,
    )
    snap_red = analyzer.build_weekly_snapshot(red_records, [], as_of_date=as_of)
    assert snap_red.recovery_status == RecoveryStatus.RED_FLAG

    strained_records = _make_huawei_wellness_series(
        as_of,
        days=35,
        recent_sleep_min=380.0,
    )
    snap_strained = analyzer.build_weekly_snapshot(strained_records, [], as_of_date=as_of)
    assert snap_strained.recovery_status == RecoveryStatus.STRAINED


def test_recovery_status_insufficient_data() -> None:
    """Fewer than 3 days in 7-day window returns INSUFFICIENT_DATA."""
    analyzer = BiometricAnalyzer()
    as_of = date(2026, 11, 29)
    records = [
        Wellness(date=as_of, rhr_bpm=44.0),
        Wellness(date=as_of - timedelta(days=1), rhr_bpm=43.0),
    ]
    snapshot = analyzer.build_weekly_snapshot(records, [], as_of_date=as_of)
    assert snapshot.recovery_status == RecoveryStatus.INSUFFICIENT_DATA


def test_sqlite_activities_all_upsert_idempotency_and_drive_overwrite(tmp_path: Path) -> None:
    """Ensure repeated SQLite upserts on wellness, activities_all, and swim_sessions are idempotent."""
    db_file = tmp_path / "test_biometric.db"
    storage = BiometricStorage(db_file)

    d1 = date(2026, 11, 28)
    storage.upsert_wellness(
        [Wellness(date=d1, rhr_bpm=45.0, sleep_score=78.0, sleep_quality=3, ctl=12.0, atl=20.0)]
    )
    storage.upsert_wellness(
        [Wellness(date=d1, rhr_bpm=43.0, sleep_score=84.0, sleep_quality=2, ctl=12.9, atl=22.8)]
    )
    stored_w = storage.get_wellness_range(d1, d1)
    assert len(stored_w) == 1
    assert stored_w[0].rhr_bpm == pytest.approx(43.0)

    # Multi-sport activities_all idempotency
    act_v1 = ActivityRecord(
        activity_id="act_hiit_99",
        start_date_local=datetime(2026, 11, 28, 9, 0),
        activity_date=d1,
        type="HighIntensityIntervalTraining",
        name="Morning HIIT",
        moving_time_sec=1100.0,
        calories=95.0,
        avg_hr=120.0,
        max_hr=145.0,
        icu_training_load=10.0,
    )
    act_v2 = act_v1.model_copy(update={"calories": 110.0, "icu_training_load": 12.0})
    storage.upsert_activities([act_v1])
    storage.upsert_activities([act_v2])
    stored_acts = storage.get_activities_range(d1, d1)
    assert len(stored_acts) == 1
    assert stored_acts[0].calories == pytest.approx(110.0)
    assert stored_acts[0].icu_training_load == pytest.approx(12.0)

    sess = CleanedSwimSession(
        activity_id="swim_001",
        name="Idempotent Breaststroke Swim",
        start_time=datetime(2026, 11, 28, 17, 30),
        session_date=d1,
        pool_length_m=25.0,
        primary_stroke="breaststroke",
        raw_distance_m=50.0,
        raw_moving_time_sec=60.0,
        raw_laps_count=2,
        valid_laps_count=2,
        phantom_laps_count=0,
        true_distance_m=50.0,
        true_moving_time_sec=60.0,
        true_pace_per_100m_sec=120.0,
        true_pace_per_100m_str="02:00",
        true_strokes_per_25m=6.0,
        true_swolf=36.0,
        laps=[
            RawSwimLap(lap_index=1, distance_m=25.0, duration_sec=30.0, strokes=6, stroke_type="breaststroke"),
            RawSwimLap(lap_index=2, distance_m=25.0, duration_sec=30.0, strokes=6, stroke_type="breaststroke"),
        ],
    )
    storage.upsert_swim_sessions([sess])
    storage.upsert_swim_sessions([sess])
    stored_s = storage.get_swim_sessions_range(d1, d1)
    assert len(stored_s) == 1

    analyzer = BiometricAnalyzer()
    snapshot = analyzer.build_weekly_snapshot(
        _make_huawei_wellness_series(d1, days=35),
        stored_s,
        as_of_date=d1,
        activities=stored_acts,
    )
    export_dir = tmp_path / "exports"
    md_path, json_path = export_snapshot_locally(
        snapshot, export_dir, "report.md", "snapshot.json"
    )
    assert md_path.is_file()
    assert json_path.is_file()

    mock_drive = MagicMock()
    files_resource = mock_drive.files.return_value
    files_resource.list.return_value.execute.side_effect = [
        {"files": [{"id": "existing_md_id", "name": "report.md"}]},
        {"files": []},
    ]
    files_resource.update.return_value.execute.return_value = {
        "id": "existing_md_id",
        "name": "report.md",
    }
    files_resource.create.return_value.execute.return_value = {
        "id": "new_json_id",
        "name": "snapshot.json",
    }

    settings = Settings(
        gdrive_folder_id="folder_abc",
        gdrive_report_md_filename="report.md",
        gdrive_report_json_filename="snapshot.json",
    )
    exporter = GoogleDriveExporter(settings, drive_service=mock_drive)
    result = exporter.publish_snapshot_files(md_path, json_path)

    assert result == {
        "markdown_file_id": "existing_md_id",
        "json_file_id": "new_json_id",
    }
    assert files_resource.update.call_count == 1
    assert files_resource.create.call_count == 1


def test_hr_zones_foster_monotony_recovery_lag_and_auto_migration(tmp_path: Path) -> None:
    """Verify 7->5 zone HR normalization, Foster monotony/strain, recovery lag, and SQLite auto-migration."""
    import sqlite3
    from src.intervals_client import IntervalsClient

    # 1. 7-zone Friel array collapses Z5a/Z5b/Z5c into Z5
    zones = IntervalsClient.normalize_hr_zone_times([300, 900, 300, 180, 60, 40, 20])
    assert zones == [300, 900, 300, 180, 120]

    # 2. Legacy SQLite schema without `trimp` & `hr_zones_json` auto-migrates in place
    legacy_db = tmp_path / "legacy_schema.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.execute(
        """
        CREATE TABLE activities_all (
            activity_id TEXT PRIMARY KEY,
            start_date_local TEXT NOT NULL,
            activity_date TEXT NOT NULL,
            type TEXT NOT NULL,
            name TEXT NOT NULL,
            moving_time_sec REAL NOT NULL,
            distance_m REAL,
            calories REAL,
            avg_hr REAL,
            max_hr REAL,
            icu_training_load REAL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    storage = BiometricStorage(legacy_db)
    as_of = date(2026, 11, 29)
    wellness: list[Wellness] = []
    acts: list[ActivityRecord] = []

    for i in range(20):
        d = as_of - timedelta(days=19 - i)
        is_hard = i % 2 == 0
        # Next-morning RHR rises after hard days
        prev_was_hard = (i - 1) >= 0 and (i - 1) % 2 == 0
        wellness.append(
            Wellness(
                date=d,
                rhr_bpm=54.0 if prev_was_hard else 50.0,
                sleep_total_min=450.0,
                sleep_score=77.0 if is_hard else 85.0,
                sleep_quality=2,
                ctl=25.0,
                atl=28.0,
            )
        )
        if is_hard:
            acts.append(
                ActivityRecord(
                    activity_id=f"hard_{i}",
                    start_date_local=datetime(d.year, d.month, d.day, 19, 30),
                    activity_date=d,
                    type="Badminton",
                    name="Evening Badminton",
                    moving_time_sec=3600.0,
                    calories=420.0,
                    avg_hr=148.0,
                    max_hr=180.0,
                    icu_training_load=40.0,
                    trimp=52.0,
                    hr_zone_sec=[600, 1800, 600, 420, 180],
                )
            )

    storage.upsert_wellness(wellness)
    storage.upsert_activities(acts)
    roundtrip_acts = storage.get_activities_range(as_of - timedelta(days=19), as_of)
    assert roundtrip_acts[-1].hr_zone_sec == [600, 1800, 600, 420, 180]
    assert roundtrip_acts[-1].trimp == pytest.approx(52.0)

    analyzer = BiometricAnalyzer()
    snap = analyzer.build_weekly_snapshot(
        storage.get_wellness_range(as_of - timedelta(days=19), as_of),
        [],
        as_of_date=as_of,
        activities=roundtrip_acts,
    )
    assert snap.hr_zones_7d.total_tracked_min > 0
    assert snap.hr_zones_7d.low_aerobic_pct == pytest.approx(66.7, abs=0.2)
    assert snap.hr_zones_7d.polarization_status == "POLARIZED_AEROBIC_BASE"
    assert snap.training_load.weekly_monotony is not None
    assert snap.training_load.weekly_strain is not None
    assert snap.recovery_correlation.hard_day_rhr_delta_bpm == pytest.approx(4.0, abs=0.1)


def test_sqlite_corruption_self_healing_and_swim_metadata_sync(tmp_path: Path) -> None:
    """Verify corrupted SQLite files are quarantined & rebuilt, and cached swims receive updated load metadata."""
    corrupt_db = tmp_path / "corrupt_cache.db"
    corrupt_db.write_bytes(b"CORRUPTED_NON_SQLITE_BINARY_GARBAGE_HEADER_12345")

    storage = BiometricStorage(corrupt_db)
    assert storage.verify_or_recover_db() is True
    backups = list(tmp_path.glob("corrupt_cache.db.corrupt.*.bak"))
    assert len(backups) == 1

    d1 = date(2026, 11, 28)
    sess = CleanedSwimSession(
        activity_id="swim_meta_1",
        name="Old Swim Name",
        start_time=datetime(2026, 11, 28, 17, 30),
        session_date=d1,
        pool_length_m=25.0,
        primary_stroke="breaststroke",
        raw_distance_m=500.0,
        raw_moving_time_sec=600.0,
        raw_laps_count=20,
        valid_laps_count=20,
        phantom_laps_count=0,
        true_distance_m=500.0,
        true_moving_time_sec=600.0,
        true_pace_per_100m_sec=120.0,
        true_pace_per_100m_str="02:00",
        avg_hr_bpm=125.0,
        max_hr_bpm=140.0,
        training_load=10.0,
    )
    storage.upsert_swim_sessions([sess])

    recalibrated_act = ActivityRecord(
        activity_id="swim_meta_1",
        start_date_local=datetime(2026, 11, 28, 17, 30),
        activity_date=d1,
        type="Swim",
        name="Recalibrated Evening Swim",
        moving_time_sec=600.0,
        distance_m=500.0,
        avg_hr=126.0,
        max_hr=142.0,
        icu_training_load=19.0,
    )
    updated_cnt = storage.sync_cached_swim_metadata([recalibrated_act])
    assert updated_cnt == 1

    reloaded = storage.get_latest_swim_sessions(limit=1)[0]
    assert reloaded.name == "Recalibrated Evening Swim"
    assert reloaded.training_load == pytest.approx(19.0)
    assert reloaded.true_distance_m == pytest.approx(500.0)


def test_drive_exporter_transient_retry_and_markdown_pipe_escaping(tmp_path: Path) -> None:
    """Verify Google Drive transient 503/Timeout retry and Markdown table pipe sanitization."""
    import httplib2
    from googleapiclient.errors import HttpError

    analyzer = BiometricAnalyzer()
    as_of = date(2026, 11, 29)
    wellness = _make_huawei_wellness_series(as_of, days=35)
    tricky_act = ActivityRecord(
        activity_id="pipe_act_1",
        start_date_local=datetime(2026, 11, 29, 18, 0),
        activity_date=as_of,
        type="Workout",
        name="Push | Pull | Legs\nHypertrophy",
        moving_time_sec=3000.0,
        calories=260.0,
        icu_training_load=25.0,
    )
    snap = analyzer.build_weekly_snapshot(wellness, [], as_of_date=as_of, activities=[tricky_act])
    md_path, json_path = export_snapshot_locally(snap, tmp_path / "exports", "r.md", "s.json")
    md_text = md_path.read_text(encoding="utf-8")
    assert r"Push \| Pull \| Legs Hypertrophy" in md_text

    err_503 = HttpError(httplib2.Response({"status": "503"}), b"Backend Error")
    mock_drive = MagicMock()
    files_res = mock_drive.files.return_value
    files_res.list.return_value.execute.side_effect = [
        err_503,
        {"files": [{"id": "md_file_1", "name": "r.md"}]},
        TimeoutError("socket timed out"),
        {"files": [{"id": "json_file_1", "name": "s.json"}]},
    ]
    files_res.update.return_value.execute.side_effect = [
        {"id": "md_file_1", "name": "r.md"},
        {"id": "json_file_1", "name": "s.json"},
    ]

    settings = Settings(
        gdrive_folder_id="folder_retry_test",
        gdrive_report_md_filename="r.md",
        gdrive_report_json_filename="s.json",
        intervals_max_retries=2,
    )
    exporter = GoogleDriveExporter(settings, drive_service=mock_drive, sleep_fn=lambda _: None)
    uploaded = exporter.publish_snapshot_files(md_path, json_path)
    assert uploaded == {"markdown_file_id": "md_file_1", "json_file_id": "json_file_1"}


def test_monotony_streak_consistency_hrv_spo2_and_gdrive_quota_guard(tmp_path: Path) -> None:
    """Verify hard-day streak prevents OPTIMAL status, optional HRV/SpO2 flags, and Drive 403 quota message."""
    import base64
    import json
    import httplib2
    from googleapiclient.errors import HttpError
    from src.drive_exporter import _load_service_account_info

    analyzer = BiometricAnalyzer()
    as_of = date(2026, 11, 29)
    wellness = _make_huawei_wellness_series(
        as_of,
        days=35,
        baseline_rhr=50.0,
        recent_rhr=48.0,
        recent_sleep_min=460.0,
        recent_sleep_score=86.0,
        ctl=20.0,
        atl=20.0,
    )
    # 6 consecutive hard days (load=35 each) -> must trigger CONSECUTIVE_HARD_DAYS_STREAK & STRAINED (never OPTIMAL!)
    streak_acts = [
        ActivityRecord(
            activity_id=f"streak_{i}",
            start_date_local=datetime(2026, 11, 24 + i, 18, 0),
            activity_date=date(2026, 11, 24 + i),
            type="Badminton",
            name="Hard Session",
            moving_time_sec=3600.0,
            icu_training_load=35.0,
            hr_zone_sec=[120, 300, 900, 1200, 1080],  # High intensity heavy
        )
        for i in range(6)
    ]
    snap_streak = analyzer.build_weekly_snapshot(
        wellness, [], as_of_date=as_of, activities=streak_acts
    )
    assert "CONSECUTIVE_HARD_DAYS_STREAK" in snap_streak.status_flags
    assert snap_streak.recovery_status == RecoveryStatus.STRAINED
    assert snap_streak.hr_zones_7d.polarization_status == "HIGH_INTENSITY_HEAVY"

    # Optional HRV drop + SpO2 low warning -> RED_FLAG
    hrv_spo2_records = [
        w.model_copy(
            update={
                "hrv_ms": 38.0 if w.date >= as_of - timedelta(days=6) else 55.0,
                "spo2_pct": 92.5 if w.date >= as_of - timedelta(days=6) else 97.5,
                "sleep_n3_min": 35.0 if w.date >= as_of - timedelta(days=6) else 65.0,
                "sleep_rem_min": 42.0 if w.date >= as_of - timedelta(days=6) else 80.0,
            }
        )
        for w in wellness
    ]
    snap_opt = analyzer.build_weekly_snapshot(hrv_spo2_records, [], as_of_date=as_of)
    assert snap_opt.recovery_status == RecoveryStatus.RED_FLAG
    assert "SPO2_LOW_WARNING" in snap_opt.status_flags
    assert "HRV_SEVERELY_SUPPRESSED" in snap_opt.status_flags

    # Base64 service account decoding & friendly 403 storageQuotaExceeded error
    b64_sa = base64.b64encode(json.dumps({"client_email": "bot@example.org"}).encode()).decode()
    cfg_sa = Settings(gdrive_folder_id="f1", gdrive_service_account_json=b64_sa)  # type: ignore[arg-type]
    cfg_sa.validate_for_gdrive()
    assert _load_service_account_info(cfg_sa)["client_email"] == "bot@example.org"

    dummy_file = tmp_path / "dummy.md"
    dummy_file.write_text("# test", encoding="utf-8")
    quota_err = HttpError(
        httplib2.Response({"status": "403"}),
        b'{"error": {"errors": [{"reason": "storageQuotaExceeded"}]}}',
    )
    mock_drive = MagicMock()
    mock_drive.files.return_value.list.return_value.execute.return_value = {"files": []}
    mock_drive.files.return_value.create.return_value.execute.side_effect = quota_err
    exporter = GoogleDriveExporter(cfg_sa, drive_service=mock_drive, sleep_fn=lambda _: None)
    with pytest.raises(RuntimeError, match="files.update"):
        exporter.upload_or_overwrite(dummy_file, "dummy.md", "text/markdown")


def test_sport_classification_and_anomaly_guard_rules(tmp_path: Path) -> None:
    """Verify Free Training/Workout/HIIT separation, elapsed_time storage, RHR > +8 outlier, and Synced at header."""
    import re
    from src.intervals_client import IntervalsClient
    from src.models import classify_sport_group

    # 1. Classification separates Gym/Workout, Free Training, Other, real HIIT vs low-HR HIIT
    assert classify_sport_group("Workout") == "Gym / Kháng lực (Workout)"
    assert classify_sport_group("FreeTraining") == "Tập tự do / Bổ trợ (Free Training)"
    assert classify_sport_group("Other") == "Khác (Other)"
    assert (
        classify_sport_group(
            "HighIntensityIntervalTraining",
            avg_hr=148.0,
            hr_zone_sec=[180, 300, 420, 450, 150],
        )
        == "HIIT / Cường độ cao"
    )
    assert (
        classify_sport_group(
            "HighIntensityIntervalTraining",
            name="Lunch HIIT",
            avg_hr=89.0,
            hr_zone_sec=[2400, 0, 0, 0, 0],
        )
        == "Tập tự do / Vận động nhẹ (Free Training)"
    )
    # High Z1 (>90%) even with avg_hr=106 still flags low-intensity HIIT mismatch
    assert (
        classify_sport_group(
            "HIIT",
            avg_hr=106.0,
            hr_zone_sec=[950, 50, 0, 0, 0],
        )
        == "Tập tự do / Vận động nhẹ (Free Training)"
    )

    # 2. Parse & persist elapsed_time_sec through IntervalsClient + BiometricStorage SQLite
    cfg = Settings(intervals_athlete_id="i000000", intervals_api_key="test_key")  # type: ignore[arg-type]
    client = IntervalsClient(cfg)
    parsed_idle = client.parse_activity_record(
        {
            "id": "act_idle_1",
            "start_date_local": "2026-12-06T16:00:00",
            "type": "Ride",
            "name": "Paused City Ride",
            "moving_time": 1200,
            "elapsed_time": 3300,
            "average_heartrate": 122,
            "max_heartrate": 146,
            "calories": 140,
            "icu_training_load": 14,
            "icu_hr_zone_times": [600, 500, 100, 0, 0],
        }
    )
    client.close()
    assert parsed_idle is not None
    assert parsed_idle.moving_time_sec == pytest.approx(1200.0)
    assert parsed_idle.elapsed_time_sec == pytest.approx(3300.0)

    db_file = tmp_path / "anomaly_guard.db"
    store = BiometricStorage(db_file)

    as_of = date(2026, 12, 7)
    base_wellness = _make_huawei_wellness_series(
        as_of, days=30, baseline_rhr=43.5, recent_rhr=43.5, recent_sleep_min=470.0
    )
    # Inject single-day +10.5 bpm RHR outlier on 2026-12-05 (54 bpm vs ~43.9 bpm 30d avg)
    wellness_with_spike = [
        w.model_copy(update={"rhr_bpm": 54.0}) if w.date == date(2026, 12, 5) else w
        for w in base_wellness
    ]
    store.upsert_wellness(wellness_with_spike)

    # 7 low-HR HIIT sessions (tests >6 truncation note too) + 1 valid high-HR HIIT + 1 idle workout
    activities: list[ActivityRecord] = [parsed_idle]
    for idx in range(7):
        activities.append(
            ActivityRecord(
                activity_id=f"low_hiit_{idx}",
                start_date_local=datetime(2026, 12, 1 + (idx % 6), 11, 0),
                activity_date=date(2026, 12, 1 + (idx % 6)),
                type="HighIntensityIntervalTraining",
                name=f"Watch HIIT {idx}",
                moving_time_sec=1800.0,
                elapsed_time_sec=1800.0,
                calories=45.0,
                avg_hr=86.0,
                max_hr=112.0,
                icu_training_load=6.0,
                hr_zone_sec=[1800, 0, 0, 0, 0],
            )
        )
    activities.append(
        ActivityRecord(
            activity_id="real_hiit_1",
            start_date_local=datetime(2026, 12, 7, 8, 30),
            activity_date=date(2026, 12, 7),
            type="HighIntensityIntervalTraining",
            name="True Tabata Session",
            moving_time_sec=1500.0,
            elapsed_time_sec=1550.0,
            calories=230.0,
            avg_hr=152.0,
            max_hr=178.0,
            icu_training_load=34.0,
            hr_zone_sec=[150, 300, 450, 400, 200],
        )
    )
    store.upsert_activities(activities)

    loaded_acts = store.get_activities_range(date(2026, 12, 1), as_of)
    loaded_wellness = store.get_wellness_range(date(2026, 11, 8), as_of)
    assert any(a.elapsed_time_sec == pytest.approx(3300.0) for a in loaded_acts)

    analyzer = BiometricAnalyzer()
    snap = analyzer.build_weekly_snapshot(
        loaded_wellness, [], as_of_date=as_of, activities=loaded_acts
    )

    assert "RHR_DAILY_OUTLIER_SPIKE" in snap.anomaly_flags
    assert "HIIT_LOW_INTENSITY_MISMATCH" in snap.anomaly_flags
    assert "WORKOUT_EXCESSIVE_IDLE_TIME" in snap.anomaly_flags

    # Verify Multi-Sport summary only counts the 1 real HIIT session under HIIT, separating the 7 low-HR ones
    by_group = {row.sport_group: row for row in snap.multisport_wow.by_sport}
    assert by_group["HIIT / Cường độ cao"].sessions_curr == 1
    assert by_group["Tập tự do / Vận động nhẹ (Free Training)"].sessions_curr == 7

    md = render_markdown_report(snap)
    # Check top `Synced at: YYYY-MM-DD HH:MM +07:00` metadata line
    assert re.search(r"Synced at: \d{4}-\d{2}-\d{2} \d{2}:\d{2} \+07:00", md) is not None
    assert "## Kiểm Soát Chất Lượng Dữ Liệu (Activity & Biometric Anomaly Guard)" in md
    assert "RHR_DAILY_OUTLIER_SPIKE" in md
    assert "`2026-12-05` | 54 ⚠️ |" in md
    assert "HIIT_LOW_INTENSITY_MISMATCH" in md
    assert "WORKOUT_EXCESSIVE_IDLE_TIME" in md
    assert "buổi tương tự khác trong cùng tuần" in md


def test_iqr_outlier_resistant_30d_baseline_and_overlapping_workouts() -> None:
    """Verify Tukey IQR winsorization protects 30d RHR baseline from 1-day spikes and detects dual-recorded workouts."""
    analyzer = BiometricAnalyzer()
    as_of = date(2026, 12, 14)
    base_records = _make_huawei_wellness_series(
        as_of,
        days=30,
        baseline_rhr=43.5,
        recent_rhr=43.5,
    )
    # Inject a single extreme optical sensor glitch (68 bpm) 12 days ago
    spiked_records = [
        w.model_copy(update={"rhr_bpm": 68.0}) if w.date == (as_of - timedelta(days=12)) else w
        for w in base_records
    ]

    dual_recorded_acts = [
        ActivityRecord(
            activity_id="watch_run_1",
            start_date_local=datetime(2026, 12, 13, 6, 30),
            activity_date=date(2026, 12, 13),
            type="Run",
            name="Morning Watch Run",
            moving_time_sec=2700.0,
            distance_m=7500.0,
            avg_hr=151.0,
            icu_training_load=44.0,
        ),
        ActivityRecord(
            activity_id="phone_run_dup",
            start_date_local=datetime(2026, 12, 13, 6, 35),
            activity_date=date(2026, 12, 13),
            type="Run",
            name="Phone Strava Backup Run",
            moving_time_sec=2400.0,
            distance_m=7400.0,
            avg_hr=150.0,
            icu_training_load=41.0,
        ),
        ActivityRecord(
            activity_id="cooldown_walk",
            start_date_local=datetime(2026, 12, 13, 7, 25),
            activity_date=date(2026, 12, 13),
            type="Walk",
            name="Post-Run Cooldown Walk",
            moving_time_sec=900.0,
            distance_m=1100.0,
            avg_hr=102.0,
            icu_training_load=4.0,
        ),
    ]

    snap = analyzer.build_weekly_snapshot(
        spiked_records, [], as_of_date=as_of, activities=dual_recorded_acts
    )
    rhr_comp = snap.biometric_baselines["rhr_bpm"]
    assert rhr_comp.avg_30d is not None and rhr_comp.std_30d is not None
    # Raw un-winsorized mean would jump to ~44.32 with std ~4.48; IQR winsorized baseline stays tight!
    assert rhr_comp.avg_30d < 43.8
    assert rhr_comp.std_30d < 0.9

    assert "OVERLAPPING_DUPLICATE_WORKOUT" in snap.anomaly_flags
    overlap_alerts = [a for a in snap.anomaly_alerts if a.code == "OVERLAPPING_DUPLICATE_WORKOUT"]
    assert len(overlap_alerts) == 1
    assert overlap_alerts[0].reference_id == "phone_run_dup"

    md = render_markdown_report(snap)
    assert "OVERLAPPING_DUPLICATE_WORKOUT" in md
    assert "nghi ghi kép" in md


def test_incomplete_sleep_glitch_single_rhr_guard_enriched_telemetry_and_drive_md5(
    tmp_path: Path,
) -> None:
    """Verify sleep-glitch filtering, single-day RHR outlier exclusion, 6 telemetry fields, MD5 guard, and full Drive history."""
    import hashlib
    import json
    from src.intervals_client import IntervalsClient
    from src.main import run_pipeline

    analyzer = BiometricAnalyzer()
    as_of = date(2026, 12, 26)
    base_wellness = _make_huawei_wellness_series(
        as_of,
        days=30,
        baseline_rhr=44.5,
        recent_rhr=44.5,
        recent_sleep_min=460.0,
        recent_sleep_score=82.0,
    )
    # Inject 1 short watch-off/nap glitch (57 min, no sleep_score) and 1 single-day RHR spike (57 bpm)
    noisy_wellness = []
    for w in base_wellness:
        if w.date == date(2026, 12, 23):
            noisy_wellness.append(
                w.model_copy(
                    update={"sleep_total_min": 57.0, "sleep_score": None, "sleep_quality": None}
                )
            )
        elif w.date == date(2026, 12, 24):
            noisy_wellness.append(w.model_copy(update={"rhr_bpm": 57.0}))
        else:
            noisy_wellness.append(w)

    snap = analyzer.build_weekly_snapshot(noisy_wellness, [], as_of_date=as_of)
    assert "SLEEP_DATA_INCOMPLETE_GLITCH" in snap.anomaly_flags
    assert "RHR_DAILY_OUTLIER_SPIKE" in snap.anomaly_flags

    # Single-day sleep fragment excluded so avg_7d stays ~460 min (6 valid nights)
    sleep_comp = snap.biometric_baselines["sleep_total_min"]
    assert sleep_comp.days_7d == 6
    assert sleep_comp.avg_7d is not None and sleep_comp.avg_7d >= 455.0

    # Single-day +12.5 bpm RHR outlier excluded from avg_7d (6 valid days around 44.5 bpm)
    rhr_comp = snap.biometric_baselines["rhr_bpm"]
    assert rhr_comp.days_7d == 6
    assert rhr_comp.avg_7d is not None and rhr_comp.avg_7d < 45.2

    md = render_markdown_report(snap)
    assert "SLEEP_DATA_INCOMPLETE_GLITCH" in md
    assert "`2026-12-23` |" in md and "0.95 ⚠️" in md
    assert "`2026-12-24` | 57 ⚠️ |" in md

    # Verify 2+ high RHR days in 7d are NOT excluded (preserves real illness/fever detection!)
    multi_spike_wellness = [
        w.model_copy(update={"rhr_bpm": 57.0})
        if w.date in {date(2026, 12, 24), date(2026, 12, 25)}
        else w
        for w in base_wellness
    ]
    snap_multi = analyzer.build_weekly_snapshot(multi_spike_wellness, [], as_of_date=as_of)
    assert snap_multi.biometric_baselines["rhr_bpm"].days_7d == 7
    assert snap_multi.biometric_baselines["rhr_bpm"].avg_7d is not None
    assert snap_multi.biometric_baselines["rhr_bpm"].avg_7d > 47.0

    # Verify 6 enriched wearable telemetry fields parse & persist through SQLite auto-migration
    cfg = Settings(intervals_athlete_id="i000000", intervals_api_key="test_key")  # type: ignore[arg-type]
    client = IntervalsClient(cfg)
    enriched = client.parse_activity_record(
        {
            "id": "act_enriched_1",
            "start_date_local": "2026-12-25T06:24:48",
            "type": "Walk",
            "name": "Morning Brisk Walk",
            "moving_time": 374,
            "elapsed_time": 583,
            "distance": 526.0,
            "calories": 66.0,
            "average_heartrate": 140.0,
            "max_heartrate": 172.0,
            "icu_training_load": 5.0,
            "source": "HUAWEI",
            "device_name": "HUAWEI NIKI",
            "average_speed": 1.407,
            "total_elevation_gain": 3.0,
            "average_cadence": 67.05,
            "icu_hrr": {"hrr": 19},
        }
    )
    client.close()
    assert enriched is not None
    assert enriched.source == "HUAWEI"
    assert enriched.device_name == "HUAWEI NIKI"
    assert enriched.average_speed_mps == pytest.approx(1.41, abs=0.01)
    assert enriched.elevation_gain_m == pytest.approx(3.0)
    assert enriched.avg_cadence == pytest.approx(67.05)
    assert enriched.hr_recovery_bpm == 19

    db_path = tmp_path / "enriched.db"
    store = BiometricStorage(db_path)
    store.upsert_activities([enriched])
    loaded_all = store.get_all_activities()
    assert len(loaded_all) == 1
    assert loaded_all[0].device_name == "HUAWEI NIKI"
    assert loaded_all[0].hr_recovery_bpm == 19
    assert loaded_all[0].average_speed_mps == pytest.approx(1.41, abs=0.01)

    # Verify GoogleDriveExporter MD5 checksum validation (match passes, mismatch raises)
    payload_file = tmp_path / "verify_md5.json"
    payload_file.write_text('{"ok": true}', encoding="utf-8")
    good_md5 = hashlib.md5(payload_file.read_bytes()).hexdigest()
    drive_cfg = Settings(gdrive_folder_id="f_md5")
    mock_drive_ok = MagicMock()
    mock_drive_ok.files.return_value.list.return_value.execute.return_value = {
        "files": [{"id": "id_1", "name": "verify_md5.json"}]
    }
    mock_drive_ok.files.return_value.update.return_value.execute.return_value = {
        "id": "id_1",
        "name": "verify_md5.json",
        "md5Checksum": good_md5,
    }
    exp_ok = GoogleDriveExporter(drive_cfg, drive_service=mock_drive_ok, sleep_fn=lambda _: None)
    assert exp_ok.upload_or_overwrite(payload_file, "verify_md5.json", "application/json") == "id_1"

    mock_drive_bad = MagicMock()
    mock_drive_bad.files.return_value.list.return_value.execute.return_value = {
        "files": [{"id": "id_1", "name": "verify_md5.json"}]
    }
    mock_drive_bad.files.return_value.update.return_value.execute.return_value = {
        "id": "id_1",
        "name": "verify_md5.json",
        "md5Checksum": "0" * 32,
    }
    exp_bad = GoogleDriveExporter(drive_cfg, drive_service=mock_drive_bad, sleep_fn=lambda _: None)
    with pytest.raises(RuntimeError, match="MD5 mismatch"):
        exp_bad.upload_or_overwrite(payload_file, "verify_md5.json", "application/json")

    # Verify run_pipeline attaches full history & data_coverage to exported Drive JSON
    pipe_db = tmp_path / "pipe_full.db"
    pipe_exp = tmp_path / "pipe_exports"
    pipe_cfg = Settings(sqlite_db_path=pipe_db, local_export_dir=pipe_exp)
    run_pipeline(
        pipe_cfg,
        days=70,
        dry_run=True,
        mock=True,
        as_of_date=as_of,
        db_path_override=pipe_db,
        export_dir_override=pipe_exp,
    )
    exported_json = json.loads((pipe_exp / "latest_weekly_snapshot.json").read_text(encoding="utf-8"))
    assert exported_json["data_coverage"]["total_wellness_days"] >= 70
    assert exported_json["data_coverage"]["total_activities"] > 100
    assert len(exported_json["wellness_history_full"]) == exported_json["data_coverage"]["total_wellness_days"]
    assert len(exported_json["activities_history_full"]) == exported_json["data_coverage"]["total_activities"]
    exported_md = (pipe_exp / "latest_weekly_biometric_report.md").read_text(encoding="utf-8")
    assert "Phạm vi kho dữ liệu đã đồng bộ" in exported_md


def test_hrv_outlier_drop_stress_readiness_and_dashboard_deep_series(tmp_path: Path) -> None:
    """Verify HRV acute dip anomaly, TruRelax stress readiness flags, deep prompt cues, and dashboard series."""
    from src.dashboard import build_dashboard_payload

    analyzer = BiometricAnalyzer()
    as_of = date(2026, 12, 26)
    base_series = _make_huawei_wellness_series(
        as_of,
        days=35,
        baseline_rhr=46.0,
        recent_rhr=46.0,
        recent_sleep_min=450.0,
        recent_sleep_score=84.0,
        ctl=22.0,
        atl=24.0,
    )

    # 1. Single-day acute HRV drop (-30% vs 30d baseline) + elevated stress (7d=50 vs 30d=30)
    stressed_series = [
        w.model_copy(
            update={
                "hrv_ms": 98.0 if w.date == as_of - timedelta(days=2) else 140.0,
                "spo2_pct": 98.0,
                "sleep_n3_min": 95.0,
                "sleep_rem_min": 75.0,
                "stress_score": 50.0 if w.date >= as_of - timedelta(days=6) else 30.0,
            }
        )
        for w in base_series
    ]
    snap_high = analyzer.build_weekly_snapshot(stressed_series, [], as_of_date=as_of)
    assert "HRV_DAILY_OUTLIER_DROP" in snap_high.anomaly_flags
    assert "STRESS_ELEVATED" in snap_high.status_flags
    assert snap_high.recovery_status == RecoveryStatus.STRAINED
    assert "HRV" in snap_high.status_summary_vi and "Stress" in snap_high.status_summary_vi

    md_high = render_markdown_report(snap_high)
    assert "HRV_DAILY_OUTLIER_DROP" in md_high
    assert "98.0 ⚠️" in md_high
    assert "`HRV`, `N3`, `REM`, `SpO2`, `Stress`" in md_high

    # 2. Low recovered stress (7d=22) grants positive STRESS_LOW_RECOVERED flag
    calm_series = [
        w.model_copy(
            update={
                "hrv_ms": 145.0,
                "spo2_pct": 98.0,
                "sleep_n3_min": 100.0,
                "sleep_rem_min": 80.0,
                "stress_score": 22.0 if w.date >= as_of - timedelta(days=6) else 30.0,
            }
        )
        for w in base_series
    ]
    snap_calm = analyzer.build_weekly_snapshot(calm_series, [], as_of_date=as_of)
    assert "STRESS_LOW_RECOVERED" in snap_calm.status_flags
    assert "HRV_DAILY_OUTLIER_DROP" not in snap_calm.anomaly_flags

    # 3. Dashboard WellnessTrendPoint exposes deep wearable series fields
    store = BiometricStorage(tmp_path / "deep_dash.db")
    store.upsert_wellness(stressed_series)
    payload = build_dashboard_payload(store, as_of_date=as_of, is_demo=True)
    last_pt = payload.wellness_30d_series[-1]
    assert last_pt.hrv_ms == 140.0
    assert last_pt.spo2_pct == 98.0
    assert last_pt.stress_score == 50.0
    assert last_pt.sleep_n3_min == 95.0
    assert last_pt.sleep_rem_min == 75.0
