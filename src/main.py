"""CLI entrypoint for Personal Holistic Biometric, Multi-Sport & Swim Debug ETL Pipeline."""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

from src.biometric_analyzer import BiometricAnalyzer, current_date_vn
from src.config import DEFAULT_ENV_FILE, Settings, get_settings
from src.drive_exporter import GoogleDriveExporter, export_snapshot_locally
from src.huawei_importer import import_huawei_export, process_huawei_inbox
from src.intervals_client import IntervalsClient
from src.models import (
    ActivityRecord,
    CleanedSwimSession,
    DataCoverageSummary,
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
        stream=sys.stderr,
    )
    for noisy_logger in ("httpx", "httpcore", "googleapiclient.discovery"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)


def generate_mock_dataset(
    as_of_date: date,
    days: int,
    debugger: SwimDebugger,
    *,
    include_swims: bool = True,
) -> tuple[list[Wellness], list[ActivityRecord], list[CleanedSwimSession]]:
    """Generate realistic 70-day multi-sport biometric dataset (Strength, Badminton, Run, Ride, HIIT, Walk)."""
    rng = random.Random(42)
    total_days = max(days, 65)
    start_date = as_of_date - timedelta(days=total_days - 1)

    wellness_list: list[Wellness] = []
    all_activities: list[ActivityRecord] = []
    swim_sessions: list[CleanedSwimSession] = []

    ctl_val = 22.0
    atl_val = 24.0

    for offset in range(total_days):
        cur_date = start_date + timedelta(days=offset)
        is_recent_week = cur_date >= (as_of_date - timedelta(days=6))

        progress = offset / max(total_days - 1, 1)
        rhr_base = 52.0 - (2.6 * progress)
        sleep_base = 434.0 if not is_recent_week else 454.0
        sleep_total = round(rng.gauss(sleep_base, 20.0), 1)
        sleep_score = round(min(96.0, max(70.0, rng.gauss(82.0, 4.0))), 0)
        sleep_quality = 2 if sleep_score >= 78 else 3
        vo2_est = round(47.5 + (2.0 * progress), 1)
        weight_est = round(68.6 - (1.0 * progress), 1)

        daily_load = 0.0
        dow = cur_date.weekday()

        # 1. Active Recovery / Mobility Walk (Mon..Sat)
        if dow != 6:
            walk_dt = datetime.combine(cur_date, dt_time(hour=12, minute=20))
            walk_dur = float(rng.randint(900, 1500))
            walk_load = 4.0
            daily_load += walk_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_walk_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=walk_dt,
                    activity_date=cur_date,
                    type="Walk",
                    name="Midday Brisk Walk",
                    moving_time_sec=walk_dur,
                    distance_m=float(rng.randint(1200, 2200)),
                    calories=float(rng.randint(65, 115)),
                    avg_hr=float(rng.randint(102, 112)),
                    max_hr=float(rng.randint(120, 130)),
                    icu_training_load=walk_load,
                    trimp=round(walk_dur / 180.0, 1),
                    hr_zone_sec=[int(walk_dur * 0.78), int(walk_dur * 0.22), 0, 0, 0],
                )
            )

        # 2. Strength / Resistance Training on Tue, Thu & Sat
        if dow in (1, 3, 5):
            gym_dt = datetime.combine(cur_date, dt_time(hour=17, minute=30))
            gym_dur = float(rng.randint(2700, 3600))
            gym_load = float(rng.randint(20, 28))
            daily_load += gym_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_gym_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=gym_dt,
                    activity_date=cur_date,
                    type="Workout",
                    name="Strength & Conditioning",
                    moving_time_sec=gym_dur,
                    distance_m=None,
                    calories=float(rng.randint(240, 330)),
                    avg_hr=float(rng.randint(116, 126)),
                    max_hr=float(rng.randint(146, 158)),
                    icu_training_load=gym_load,
                    trimp=round(gym_load * 1.15, 1),
                    hr_zone_sec=[
                        int(gym_dur * 0.35),
                        int(gym_dur * 0.38),
                        int(gym_dur * 0.20),
                        int(gym_dur * 0.07),
                        0,
                    ],
                )
            )

        # 3. Tempo / Aerobic Run on Mon & Fri morning
        if dow in (0, 4):
            run_dt = datetime.combine(cur_date, dt_time(hour=6, minute=15))
            run_dist = float(rng.randint(5200, 8200))
            run_dur = round(run_dist * rng.uniform(0.31, 0.35), 0)
            run_load = float(rng.randint(32, 46))
            daily_load += run_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_run_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=run_dt,
                    activity_date=cur_date,
                    type="Run",
                    name="Morning Aerobic Run",
                    moving_time_sec=run_dur,
                    distance_m=run_dist,
                    calories=float(round(run_dist * 0.062)),
                    avg_hr=float(rng.randint(146, 156)),
                    max_hr=float(rng.randint(168, 178)),
                    icu_training_load=run_load,
                    trimp=round(run_load * 1.3, 1),
                    hr_zone_sec=[
                        int(run_dur * 0.08),
                        int(run_dur * 0.48),
                        int(run_dur * 0.26),
                        int(run_dur * 0.14),
                        int(run_dur * 0.04),
                    ],
                )
            )

        # 4. Badminton Match Play on Wed evening & Sun afternoon
        if dow == 2 or (dow == 6 and offset % 2 == 0):
            bad_dt = datetime.combine(cur_date, dt_time(hour=19, minute=15))
            bad_dur = float(rng.randint(3000, 4200))
            bad_load = float(rng.randint(36, 50))
            daily_load += bad_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_badminton_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=bad_dt,
                    activity_date=cur_date,
                    type="Badminton",
                    name="Club Badminton Session",
                    moving_time_sec=bad_dur,
                    distance_m=None,
                    calories=float(rng.randint(360, 490)),
                    avg_hr=float(rng.randint(142, 152)),
                    max_hr=float(rng.randint(174, 184)),
                    icu_training_load=bad_load,
                    trimp=round(bad_load * 1.25, 1),
                    hr_zone_sec=[
                        int(bad_dur * 0.12),
                        int(bad_dur * 0.28),
                        int(bad_dur * 0.28),
                        int(bad_dur * 0.20),
                        int(bad_dur * 0.12),
                    ],
                )
            )

        # 5. Endurance Cycling on Sunday morning
        if dow == 6:
            ride_dt = datetime.combine(cur_date, dt_time(hour=7, minute=0))
            ride_dur = float(rng.randint(2400, 3900))
            ride_dist = float(rng.randint(16000, 26000))
            ride_load = float(rng.randint(28, 40))
            daily_load += ride_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_ride_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=ride_dt,
                    activity_date=cur_date,
                    type="Ride",
                    name="Endurance Road Ride",
                    moving_time_sec=ride_dur,
                    distance_m=ride_dist,
                    calories=float(rng.randint(290, 430)),
                    avg_hr=float(rng.randint(130, 140)),
                    max_hr=float(rng.randint(154, 165)),
                    icu_training_load=ride_load,
                    trimp=round(ride_load * 1.2, 1),
                    hr_zone_sec=[
                        int(ride_dur * 0.18),
                        int(ride_dur * 0.58),
                        int(ride_dur * 0.18),
                        int(ride_dur * 0.06),
                        0,
                    ],
                )
            )

        # 6. Metabolic HIIT finisher once a week (Thursday morning)
        if dow == 3:
            hiit_dt = datetime.combine(cur_date, dt_time(hour=7, minute=10))
            hiit_dur = float(rng.randint(1400, 1800))
            hiit_load = float(rng.randint(22, 30))
            daily_load += hiit_load
            all_activities.append(
                ActivityRecord(
                    activity_id=f"demo_hiit_{cur_date.strftime('%Y%m%d')}",
                    start_date_local=hiit_dt,
                    activity_date=cur_date,
                    type="HighIntensityIntervalTraining",
                    name="Metabolic HIIT Circuit",
                    moving_time_sec=hiit_dur,
                    distance_m=None,
                    calories=float(rng.randint(210, 275)),
                    avg_hr=float(rng.randint(140, 149)),
                    max_hr=float(rng.randint(170, 179)),
                    icu_training_load=hiit_load,
                    trimp=round(hiit_load * 1.3, 1),
                    hr_zone_sec=[
                        int(hiit_dur * 0.10),
                        int(hiit_dur * 0.22),
                        int(hiit_dur * 0.24),
                        int(hiit_dur * 0.26),
                        int(hiit_dur * 0.18),
                    ],
                )
            )

        # 7. Sparse, optional Cross-Training Pool Swim (~3 historical sessions across 70 days)
        if include_swims and offset in {14, 38, total_days - 4}:
            swim_dt = datetime.combine(cur_date, dt_time(hour=18, minute=0))
            swim_id = f"demo_swim_{cur_date.strftime('%Y%m%d')}"
            laps: list[RawSwimLap] = []
            lap_seq = 1
            target_valid_laps = 36 if offset == 14 else 40

            for i in range(target_valid_laps):
                if i == 18:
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
                        duration_sec=round(rng.uniform(29.0, 33.0), 1),
                        strokes=rng.randint(6, 7),
                        stroke_type="breaststroke",
                    )
                )
                lap_seq += 1

                if i == 10:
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
                name="Recovery Cross-Training Swim",
                start_time=swim_dt,
                laps=laps,
                pool_length_m=25.0,
                avg_hr_bpm=126.0,
                max_hr_bpm=142.0,
                training_load=14.0,
                data_source="mock",
            )
            swim_sessions.append(cleaned)
            daily_load += 14.0
            all_activities.append(
                ActivityRecord(
                    activity_id=swim_id,
                    start_date_local=swim_dt,
                    activity_date=cur_date,
                    type="Swim",
                    name="Recovery Cross-Training Swim",
                    moving_time_sec=cleaned.true_moving_time_sec,
                    distance_m=cleaned.true_distance_m,
                    calories=float(round(cleaned.true_distance_m * 0.21)),
                    avg_hr=cleaned.avg_hr_bpm,
                    max_hr=cleaned.max_hr_bpm,
                    icu_training_load=14.0,
                )
            )

        ctl_val = round(ctl_val + (daily_load - ctl_val) / 42.0, 2)
        atl_val = round(atl_val + (daily_load - atl_val) / 7.0, 2)

        wellness_list.append(
            Wellness(
                date=cur_date,
                rhr_bpm=round(max(43.0, rng.gauss(rhr_base, 1.2)), 0),
                sleep_total_min=sleep_total,
                sleep_score=sleep_score,
                sleep_quality=sleep_quality,
                steps=rng.randint(6200, 11800),
                vo2max=vo2_est,
                weight_kg=weight_est,
                ctl=ctl_val,
                atl=atl_val,
                ramp_rate=0.25,
            )
        )

    return wellness_list, all_activities, swim_sessions


def _build_data_coverage(
    all_wellness: list[Wellness],
    all_activities: list[ActivityRecord],
    all_swims: list[CleanedSwimSession],
    unavailable_metrics: list[str],
) -> DataCoverageSummary:
    """Summarize full warehouse history coverage & wearable fields attached to snapshot JSON."""
    all_dates: list[date] = (
        [w.date for w in all_wellness]
        + [a.activity_date for a in all_activities]
        + [s.session_date for s in all_swims]
    )
    watch_devices = sorted(
        {a.device_name.strip() for a in all_activities if a.device_name and a.device_name.strip()}
    )
    wellness_check_fields = (
        "rhr_bpm",
        "sleep_total_min",
        "sleep_score",
        "sleep_quality",
        "steps",
        "vo2max",
        "weight_kg",
        "ctl",
        "atl",
        "ramp_rate",
        "hrv_ms",
        "sleep_n3_min",
        "sleep_rem_min",
        "sleep_light_min",
        "spo2_pct",
        "stress_score",
    )
    available_fields = [
        fname
        for fname in wellness_check_fields
        if any(getattr(w, fname) is not None for w in all_wellness)
    ]
    return DataCoverageSummary(
        total_wellness_days=len(all_wellness),
        total_activities=len(all_activities),
        total_swim_sessions=len(all_swims),
        history_start_date=min(all_dates) if all_dates else None,
        history_end_date=max(all_dates) if all_dates else None,
        watch_devices=watch_devices,
        available_wellness_fields=available_fields,
        unavailable_wellness_fields=list(unavailable_metrics),
    )


def run_pipeline(
    settings: Settings,
    *,
    days: int = 70,
    dry_run: bool = False,
    mock: bool = False,
    include_monthly: bool = False,
    force_refresh_swim: bool = False,
    import_huawei_zip: Path | None = None,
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
    storage.verify_or_recover_db()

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
    if not mock:
        storage.sync_cached_swim_metadata(fetched_activities)

    # --- 2B. OPTIONAL HUAWEI PRIVACY EXPORT MERGE (EXPLICIT ZIP + AUTO-INBOX) ---
    if import_huawei_zip is not None:
        hw_records, hw_stats = import_huawei_export(import_huawei_zip)
        if hw_records:
            storage.upsert_wellness(hw_records)
        logger.info(
            "Merged explicit Huawei export '%s': %d days, metrics=%s",
            import_huawei_zip.name,
            hw_stats.days_imported,
            hw_stats.metrics_found,
        )

    if not mock:
        inbox_dir = settings.huawei_inbox_dir
        inbox_dir.mkdir(parents=True, exist_ok=True)
        guide_path = inbox_dir / "HUONG_DAN.txt"
        if not guide_path.exists():
            guide_path.write_text(
                "HUONG DAN NHAP DU LIEU SAU TU HUAWEI HEALTH v17 (HRV, SpO2, Deep/REM/Light Sleep, Stress)\n"
                "=====================================================================================\n"
                "1. Mo https://id.huawei.com (hoac Account Center -> Privacy Center trong app Huawei Health).\n"
                "2. Chon 'Yeu cau du lieu cua ban' -> CHI TICH DUY NHAT muc 'Suc khoe' (Health) -> Gui.\n"
                "3. Cho Huawei gui link -> tai file .zip ve may tinh.\n"
                "4. Neu file .zip co mat khau WinZip AES: giai nen bang WinRAR/7-Zip ra mot thu muc, sau do chay:\n"
                "     .\\.venv\\Scripts\\python.exe -m src.main --days 90 --import-huawei-zip <thu-muc-da-giai-nen>\n"
                "   (Neu file .zip khong ma hoa: chep thang vao thu muc nay, lich tu dong se nap & chuyen vao processed/.)\n"
                "5. Sau khi nap, du lieu sau & tong ngu dem sach duoc giu vinh vien trong SQLite nho SQL COALESCE/CASE.\n",
                encoding="utf-8",
            )
        proc_files, proc_days = process_huawei_inbox(inbox_dir, storage)
        if proc_files > 0:
            logger.info(
                "Huawei auto-inbox merged %d archive(s) (%d wellness day records).",
                proc_files,
                proc_days,
            )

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

    # Attach complete warehouse history strictly to exported Drive JSON snapshot
    all_wellness = storage.get_all_wellness(max_date=target_date)
    all_activities = storage.get_all_activities(max_date=target_date)
    all_swims = storage.get_swim_sessions_range(date(2000, 1, 1), target_date)
    coverage = _build_data_coverage(
        all_wellness=all_wellness,
        all_activities=all_activities,
        all_swims=all_swims,
        unavailable_metrics=snapshot.unavailable_metrics,
    )
    snapshot = snapshot.model_copy(
        update={
            "data_coverage": coverage,
            "wellness_history_full": all_wellness,
            "activities_history_full": all_activities,
        }
    )

    if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        logger.info(
            "Analysis complete for %s (CI privacy mode: personal biometric figures suppressed from public logs).",
            snapshot.as_of_date.isoformat(),
        )
    else:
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
            exporter.publish_snapshot_files(md_path, json_path)
            logger.info("Successfully synced Markdown & JSON snapshot reports to Google Drive.")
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
        "--import-huawei-zip",
        type=Path,
        default=None,
        metavar="PATH",
        help="Đường dẫn tới file Huawei Health Privacy Export (.zip hoặc thư mục đã giải nén) để hợp nhất HRV/SpO2/Deep/REM/Stress.",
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
    parser.add_argument(
        "--check-health",
        action="store_true",
        help="Chạy kiểm tra chẩn đoán nhanh trạng thái SQLite WAL, cấu hình biến môi trường (ẩn secret) và thoát.",
    )
    return parser.parse_args(argv)


def run_health_check(settings: Settings, db_path_override: Path | None = None) -> dict[str, object]:
    """Run non-destructive operational & SQLite integrity diagnostics (zero personal metrics exposed)."""
    target_db = db_path_override or settings.sqlite_db_path
    storage = BiometricStorage(target_db)
    db_ok = storage.verify_or_recover_db()
    counts = storage.get_table_counts()
    latest_dt = storage.get_latest_recorded_date()
    today_vn = current_date_vn()
    has_gdrive_creds = bool(
        settings.gdrive_folder_id.strip()
        and (
            settings.gdrive_service_account_json.get_secret_value().strip()
            or (
                settings.gdrive_service_account_file is not None
                and settings.gdrive_service_account_file.expanduser().is_file()
            )
        )
    )
    report: dict[str, object] = {
        "status": "ok" if db_ok else "recovered",
        "timezone": "Asia/Ho_Chi_Minh",
        "current_date_vn": today_vn.isoformat(),
        "latest_recorded_date": latest_dt.isoformat() if latest_dt else None,
        "staleness_days": max(0, (today_vn - latest_dt).days) if latest_dt else None,
        "sqlite_integrity": "ok" if db_ok else "recovered",
        "table_counts": counts,
        "intervals_credentials_configured": settings.has_intervals_credentials(),
        "gdrive_credentials_configured": has_gdrive_creds,
        "mock_mode": settings.biometric_mock_mode,
    }
    return report


def main(argv: list[str] | None = None) -> int:
    load_dotenv(DEFAULT_ENV_FILE)
    args = parse_args(argv)
    if args.days < 1:
        raise SystemExit("--days phải >= 1")

    settings = get_settings()
    configure_logging(settings.log_level)

    if args.check_health:
        diag = run_health_check(settings=settings, db_path_override=args.db_path)
        sys.stdout.write(json.dumps(diag, indent=2) + "\n")
        return 0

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
        import_huawei_zip=args.import_huawei_zip,
        as_of_date=parsed_date,
        db_path_override=args.db_path,
        export_dir_override=args.export_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
