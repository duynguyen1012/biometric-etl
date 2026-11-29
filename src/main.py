"""CLI entrypoint for Personal Holistic Biometric, Multi-Sport & Swim Debug ETL Pipeline."""

from __future__ import annotations

import argparse
import logging
import random
import sys
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

from src.biometric_analyzer import BiometricAnalyzer, current_date_vn
from src.config import Settings, get_settings
from src.drive_exporter import GoogleDriveExporter, export_snapshot_locally
from src.intervals_client import IntervalsClient
from src.models import (
    ActivityRecord,
    CleanedSwimSession,
    RawSwimLap,
    WeeklySnapshot,
    Wellness,
)
from src.storage import BiometricStorage
from src.swim_debugger import SwimDebugConfig, SwimDebugger

logger = logging.getLogger("biometric_etl")


def configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def generate_mock_dataset(
    as_of_date: date,
    days: int,
    debugger: SwimDebugger,
) -> tuple[list[Wellness], list[ActivityRecord], list[CleanedSwimSession]]:
    """Generate realistic 70-day multi-sport Huawei Watch Fit 5 dataset (WoW & MoM ready)."""
    rng = random.Random(42)
    total_days = max(days, 65)
    start_date = as_of_date - timedelta(days=total_days - 1)

    wellness_list: list[Wellness] = []
    all_activities: list[ActivityRecord] = []
    swim_sessions: list[CleanedSwimSession] = []

    ctl_val = 10.5
    atl_val = 13.0

    for offset in range(total_days):
        cur_date = start_date + timedelta(days=offset)
        is_recent_week = cur_date >= (as_of_date - timedelta(days=6))

        progress = offset / max(total_days - 1, 1)
        rhr_base = 51.5 - (2.8 * progress)
        sleep_base = 432.0 if not is_recent_week else 452.0
        sleep_total = round(rng.gauss(sleep_base, 22.0), 1)
        sleep_score = round(min(96.0, max(68.0, rng.gauss(81.0, 4.2))), 0)
        sleep_quality = 2 if sleep_score >= 78 else 3
        vo2_est = round(47.2 + (1.8 * progress), 1)
        weight_est = round(68.4 - (0.9 * progress), 1)

        # Generate daily multi-sport activities
        daily_load = 0.0
        dow = cur_date.weekday()

        # Walk almost daily
        walk_dt = datetime.combine(cur_date, dt_time(hour=12, minute=15))
        walk_load = 3.0
        daily_load += walk_load
        all_activities.append(
            ActivityRecord(
                activity_id=f"mock_walk_{cur_date.strftime('%Y%m%d')}",
                start_date_local=walk_dt,
                activity_date=cur_date,
                type="Walk",
                name="Lunch Walk",
                moving_time_sec=float(rng.randint(600, 1200)),
                distance_m=float(rng.randint(800, 1600)),
                calories=float(rng.randint(45, 95)),
                avg_hr=108.0,
                max_hr=125.0,
                icu_training_load=walk_load,
            )
        )

        # Gym / Strength Workout on Tue & Sat
        if dow in (1, 5):
            gym_dt = datetime.combine(cur_date, dt_time(hour=17, minute=0))
            gym_load = 16.0
            daily_load += gym_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"mock_gym_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=gym_dt,
                    activity_date=cur_date,
                    type="Workout",
                    name="Afternoon Workout",
                    moving_time_sec=3300.0,
                    distance_m=None,
                    calories=210.0,
                    avg_hr=112.0,
                    max_hr=142.0,
                    icu_training_load=gym_load,
                )
            )

        # HIIT on Thu & Sun
        if dow in (3, 6):
            hiit_dt = datetime.combine(cur_date, dt_time(hour=9, minute=15))
            hiit_load = 18.0
            daily_load += hiit_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"mock_hiit_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=hiit_dt,
                    activity_date=cur_date,
                    type="HighIntensityIntervalTraining",
                    name="Morning HIIT",
                    moving_time_sec=1800.0,
                    distance_m=None,
                    calories=195.0,
                    avg_hr=134.0,
                    max_hr=165.0,
                    icu_training_load=hiit_load,
                )
            )

        # Badminton on Sun afternoon every other week
        if dow == 6 and offset % 14 == 0:
            bad_dt = datetime.combine(cur_date, dt_time(hour=16, minute=30))
            bad_load = 32.0
            daily_load += bad_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"mock_badminton_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=bad_dt,
                    activity_date=cur_date,
                    type="Badminton",
                    name="Afternoon Badminton",
                    moving_time_sec=2700.0,
                    distance_m=None,
                    calories=310.0,
                    avg_hr=144.0,
                    max_hr=178.0,
                    icu_training_load=bad_load,
                )
            )

        # Pool Swim on Mon, Wed (every 2w) & Fri with realistic phantom & split-pair glitches
        if dow in (0, 4) or (dow == 2 and offset % 14 == 0):
            swim_dt = datetime.combine(cur_date, dt_time(hour=17, minute=30))
            swim_id = f"demo_swim_{cur_date.strftime('%Y%m%d')}"
            laps: list[RawSwimLap] = []
            lap_seq = 1
            target_valid_laps = rng.choice([32, 36, 40, 44])

            for i in range(target_valid_laps):
                # Inject a realistic mid-pool split-lap pair on some sessions
                if i == 18 and offset % 3 == 0:
                    laps.append(
                        RawSwimLap(
                            lap_index=lap_seq,
                            start_time=swim_dt + timedelta(seconds=i * 31),
                            is_active=True,
                            distance_m=25.0,
                            duration_sec=16.0,
                            strokes=4,
                            stroke_type="breaststroke",
                        )
                    )
                    lap_seq += 1
                    laps.append(
                        RawSwimLap(
                            lap_index=lap_seq,
                            start_time=swim_dt + timedelta(seconds=i * 31 + 16),
                            is_active=True,
                            distance_m=25.0,
                            duration_sec=19.5,
                            strokes=4,
                            stroke_type="breaststroke",
                        )
                    )
                    lap_seq += 1
                    continue

                laps.append(
                    RawSwimLap(
                        lap_index=lap_seq,
                        start_time=swim_dt + timedelta(seconds=i * 31),
                        is_active=True,
                        distance_m=25.0,
                        duration_sec=round(rng.uniform(29.0, 33.5), 1),
                        strokes=rng.randint(6, 7),
                        stroke_type="breaststroke",
                    )
                )
                lap_seq += 1

                # Inject short turn sensor glitch on ~half of sessions
                if i == 11 and offset % 2 == 0:
                    laps.append(
                        RawSwimLap(
                            lap_index=lap_seq,
                            is_active=True,
                            distance_m=25.0,
                            duration_sec=11.0,
                            strokes=3,
                            stroke_type="breaststroke",
                        )
                    )
                    lap_seq += 1

            cleaned = debugger.clean_session(
                activity_id=swim_id,
                name="Pool Swim 25m",
                start_time=swim_dt,
                laps=laps,
                pool_length_m=25.0,
                avg_hr_bpm=float(rng.randint(124, 136)),
                max_hr_bpm=float(rng.randint(140, 152)),
                training_load=float(rng.randint(11, 18)),
                data_source="mock",
            )
            swim_sessions.append(cleaned)
            daily_load += cleaned.training_load or 12.0
            all_activities.append(
                ActivityRecord(
                    activity_id=swim_id,
                    start_date_local=swim_dt,
                    activity_date=cur_date,
                    type="Swim",
                    name="Pool Swim 25m",
                    moving_time_sec=cleaned.true_moving_time_sec,
                    distance_m=cleaned.true_distance_m,
                    calories=float(round(cleaned.true_distance_m * 0.21)),
                    avg_hr=cleaned.avg_hr_bpm,
                    max_hr=cleaned.max_hr_bpm,
                    icu_training_load=cleaned.training_load,
                )
            )

        # Evening Ride twice a week
        if dow in (2, 6):
            ride_dt = datetime.combine(cur_date, dt_time(hour=18, minute=30))
            ride_load = 14.0
            daily_load += ride_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_ride_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=ride_dt,
                    activity_date=cur_date,
                    type="Ride",
                    name="Evening Ride",
                    moving_time_sec=float(rng.randint(1500, 2400)),
                    distance_m=float(rng.randint(9500, 15500)),
                    calories=float(rng.randint(160, 260)),
                    avg_hr=126.0,
                    max_hr=148.0,
                    icu_training_load=ride_load,
                )
            )

        ctl_val = round(ctl_val + (daily_load - ctl_val) / 42.0, 2)
        atl_val = round(atl_val + (daily_load - atl_val) / 7.0, 2)

        wellness_list.append(
            Wellness(
                date=cur_date,
                rhr_bpm=round(max(42.0, rng.gauss(rhr_base, 1.3)), 0),
                sleep_total_min=sleep_total,
                sleep_score=sleep_score,
                sleep_quality=sleep_quality,
                steps=rng.randint(5200, 10800),
                vo2max=vo2_est,
                weight_kg=weight_est,
                ctl=ctl_val,
                atl=atl_val,
                ramp_rate=0.25,
            )
        )

    return wellness_list, all_activities, swim_sessions


def run_pipeline(
    settings: Settings,
    *,
    days: int = 70,
    dry_run: bool = False,
    mock: bool = False,
    include_monthly: bool = False,
    force_refresh_swim: bool = False,
    as_of_date: date | None = None,
    db_path_override: Path | None = None,
    export_dir_override: Path | None = None,
) -> WeeklySnapshot:
    """Execute full Multi-Sport + Wellness + Swim Debug ETL, WoW/MoM Analysis, and Export."""
    target_date = as_of_date or current_date_vn()
    oldest_fetch_date = target_date - timedelta(days=max(days - 1, 0))

    if db_path_override is not None:
        db_path = db_path_override
    elif mock:
        db_path = settings.sqlite_db_path.with_name("mock_biometric_history.db")
    else:
        db_path = settings.sqlite_db_path

    export_dir = export_dir_override or settings.local_export_dir

    if not mock:
        settings.validate_for_intervals()
    if not dry_run and not mock:
        settings.validate_for_gdrive()

    debugger = SwimDebugger(
        SwimDebugConfig(
            default_pool_length_m=settings.default_pool_length_m,
            min_lap_duration_sec=settings.swim_min_lap_duration_sec,
            max_lap_duration_sec=settings.swim_max_lap_duration_sec,
            min_strokes_per_25m=settings.swim_min_strokes_per_25m,
            min_glide_strokes_per_25m=settings.swim_min_glide_strokes_per_25m,
            extreme_outlier_duration_ratio=settings.swim_outlier_duration_ratio,
            split_pair_duration_ratio=settings.swim_split_pair_duration_ratio,
            outlier_strokes_ratio=settings.swim_outlier_strokes_ratio,
        )
    )
    storage = BiometricStorage(db_path=db_path)

    # --- 1. EXTRACT & TRANSFORM (MULTI-SPORT + INCREMENTAL SWIM DEBUG) ---
    if mock:
        logger.info(
            "Running in --mock mode (as_of_date=%s, days=%d). Generating synthetic multi-sport data...",
            target_date.isoformat(),
            days,
        )
        fetched_wellness, fetched_activities, cleaned_swims = generate_mock_dataset(
            as_of_date=target_date,
            days=days,
            debugger=debugger,
        )
    else:
        logger.info(
            "Fetching Intervals.icu multi-sport & wellness data from %s to %s (%d days)...",
            oldest_fetch_date.isoformat(),
            target_date.isoformat(),
            days,
        )
        cached_swim_distances = (
            {} if force_refresh_swim else storage.get_existing_swim_distances()
        )
        skipped_cached_swims = 0
        cleaned_swims = []
        with IntervalsClient(settings) as client:
            fetched_wellness = client.fetch_wellness(oldest_fetch_date, target_date)
            fetched_activities, raw_swim_activities = client.fetch_all_activities(
                oldest_fetch_date, target_date
            )
            for act in raw_swim_activities:
                act_id = str(act.get("id") or "").strip()
                if act_id and act_id in cached_swim_distances:
                    skipped_cached_swims += 1
                    continue
                payload = client.fetch_swim_payload(act)
                cleaned = debugger.process_activity_payload(payload)
                cleaned_swims.append(cleaned)

        if skipped_cached_swims > 0:
            logger.info(
                "Incremental .FIT cache hit: skipped re-downloading %d already-analyzed swim session(s) "
                "(use --force-refresh-swim to re-download).",
                skipped_cached_swims,
            )

        # Reconcile pool swim distances in `activities_all` with phantom-cleaned True Distance
        reconciled_map = dict(cached_swim_distances)
        reconciled_map.update({s.activity_id: s.true_distance_m for s in cleaned_swims})
        for act_rec in fetched_activities:
            if act_rec.activity_id in reconciled_map:
                act_rec.distance_m = reconciled_map[act_rec.activity_id]

    # --- 2. LOAD (IDEMPOTENT SQLITE UPSERT + SAFE WAL CHECKPOINT) ---
    storage.upsert_wellness(fetched_wellness)
    storage.upsert_activities(fetched_activities)
    storage.upsert_swim_sessions(cleaned_swims)
    storage.checkpoint_wal()

    # --- 3. ANALYZE WoW, MoM & 30D BASELINES FROM SQLITE HISTORY ---
    history_query_start = min(oldest_fetch_date, target_date - timedelta(days=69))
    historical_wellness = storage.get_wellness_range(history_query_start, target_date)
    historical_activities = storage.get_activities_range(history_query_start, target_date)
    historical_swims = storage.get_swim_sessions_range(history_query_start, target_date)

    analyzer = BiometricAnalyzer()
    snapshot = analyzer.build_weekly_snapshot(
        wellness_records=historical_wellness,
        swim_sessions=historical_swims,
        as_of_date=target_date,
        activities=historical_activities,
        force_include_monthly=include_monthly,
    )

    logger.info(
        "Analysis complete | Status=%s | Readiness=%d/100 | 7d Multi-Sport=%d sessions (%.0f kcal) | FirstMon=%s",
        snapshot.recovery_status.value,
        snapshot.recovery_score,
        snapshot.multisport_wow.sessions_curr,
        snapshot.multisport_wow.calories_curr,
        snapshot.is_first_monday_of_month,
    )

    # --- 4. RENDER & EXPORT (LOCAL + GOOGLE DRIVE OVERWRITE) ---
    md_path, json_path = export_snapshot_locally(
        snapshot=snapshot,
        export_dir=export_dir,
        md_filename=settings.gdrive_report_md_filename,
        json_filename=settings.gdrive_report_json_filename,
    )

    if dry_run:
        logger.info(
            "--dry-run enabled: Skipping Google Drive upload. Local files ready at '%s'.",
            export_dir,
        )
    else:
        try:
            settings.validate_for_gdrive()
            exporter = GoogleDriveExporter(settings)
            uploaded_ids = exporter.publish_snapshot_files(md_path, json_path)
            logger.info("Successfully synced reports to Google Drive: %s", uploaded_ids)
        except ValueError as exc:
            if mock:
                logger.warning(
                    "Skipping Google Drive upload in --mock mode (%s). Pass --dry-run to silence this warning.",
                    exc,
                )
            else:
                raise

    return snapshot


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="biometric-etl",
        description="Personal Holistic Biometric, Multi-Sport (WoW/MoM) & Swim Debug Pipeline",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=70,
        help="Số ngày cần kéo từ Intervals.icu API (mặc định: 70 để phủ đủ 2 tháng liên tiếp cho MoM).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Chạy toàn bộ pipeline và xuất Markdown/JSON ra ổ cứng cục bộ, bỏ qua bước upload Google Drive.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Sử dụng dữ liệu giả lập đa môn thay vì gọi API thật.",
    )
    parser.add_argument(
        "--include-monthly",
        action="store_true",
        help="Force full Month-over-Month (MoM) breakdown even when not on the First Monday of the month.",
    )
    parser.add_argument(
        "--force-refresh-swim",
        action="store_true",
        help="Re-download and re-parse binary .FIT files even for swim sessions already cached in SQLite.",
    )
    parser.add_argument(
        "--as-of-date",
        type=str,
        default=None,
        help="Ngày chốt báo cáo định dạng YYYY-MM-DD (mặc định: hôm nay theo giờ Asia/Ho_Chi_Minh).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Đường dẫn tùy chọn tới file SQLite database.",
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=None,
        help="Thư mục tùy chọn lưu file báo cáo Markdown/JSON cục bộ.",
    )
    parser.add_argument(
        "--export-demo-dashboard",
        type=Path,
        default=None,
        metavar="HTML_PATH",
        help="Sinh file HTML Dashboard tĩnh độc lập chứa sẵn dữ liệu giả lập ẩn danh 70 ngày (ví dụ: docs/index.html cho GitHub Pages).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)
    if args.days < 1:
        raise SystemExit("--days phải >= 1")

    settings = get_settings()
    configure_logging(settings.log_level)

    parsed_date = date.fromisoformat(args.as_of_date) if args.as_of_date else None

    if args.export_demo_dashboard is not None:
        from src.dashboard import export_static_demo_dashboard

        export_static_demo_dashboard(
            output_path=args.export_demo_dashboard,
            days=max(args.days, 70),
            as_of_date=parsed_date,
        )
        return 0

    run_pipeline(
        settings=settings,
        days=args.days,
        dry_run=args.dry_run,
        mock=args.mock,
        include_monthly=args.include_monthly,
        force_refresh_swim=args.force_refresh_swim,
        as_of_date=parsed_date,
        db_path_override=args.db_path,
        export_dir_override=args.export_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
