"""Tests for Huawei Health Privacy Export importer, COALESCE multi-source merge, and auto-inbox."""

from __future__ import annotations

import json
import zipfile
from datetime import date, datetime, timedelta, UTC
from pathlib import Path

from src.config import Settings
from src.huawei_importer import import_huawei_export, process_huawei_inbox
from src.main import run_pipeline
from src.models import Wellness
from src.report_renderer import render_markdown_report
from src.storage import BiometricStorage


def _build_sample_huawei_zip(zip_path: Path, target_day: date) -> Path:
    """Create a realistic Huawei Privacy Export ZIP mixing `samplePoints` & flat JSON schemas."""
    # Epoch ms at 07:00 UTC+7 (00:00 UTC)
    ts_ms = int(datetime(target_day.year, target_day.month, target_day.day, 0, 0, tzinfo=UTC).timestamp() * 1000)
    sample_records = [
        {
            "type": 9,
            "startTime": ts_ms,
            "samplePoints": [
                {
                    "startTime": ts_ms,
                    "value": json.dumps(
                        {
                            "deepSleepTime": 95,
                            "dreamTime": 80,
                            "shallowSleepTime": 265,
                            "allSleepTime": 440,
                            "sleepScore": 86,
                        }
                    ),
                }
            ],
        },
        {
            "type": 2004,
            "startTime": ts_ms,
            "samplePoints": [
                {"startTime": ts_ms, "value": json.dumps({"stressScore": 24})},
                {"startTime": ts_ms + 3600_000, "value": json.dumps({"stressScore": 32})},
            ],
        },
        {
            "type": 2103,
            "startTime": ts_ms,
            "samplePoints": [
                {"startTime": ts_ms, "value": 98},
                {"startTime": ts_ms + 1800_000, "value": 97},
            ],
        },
        {
            "type": "hrv",
            "startTime": ts_ms,
            "samplePoints": [
                {"startTime": ts_ms, "value": json.dumps({"rmssd": 62.0})},
            ],
        },
    ]

    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "Health detail data & description/health detail data.json",
            json.dumps(sample_records),
        )
        zf.writestr(
            "Health detail data & description/corrupt.json",
            "{not valid json",
        )
    return zip_path


def test_import_huawei_zip_and_coalesce_preserves_deep_metrics(tmp_path: Path) -> None:
    """Verify Huawei ZIP parsing + COALESCE prevents Intervals.icu NULL overwrites."""
    target_day = date(2026, 12, 24)
    zip_file = _build_sample_huawei_zip(tmp_path / "huawei_export.zip", target_day)

    records, stats = import_huawei_export(zip_file)
    assert stats.files_scanned == 2
    assert stats.errors_skipped == 1
    assert stats.days_imported == 1
    assert set(["hrv_ms", "sleep_n3_min", "sleep_rem_min", "spo2_pct", "stress_score"]).issubset(
        set(stats.metrics_found)
    )

    rec = records[0]
    assert rec.date == target_day
    assert rec.sleep_n3_min == 95.0
    assert rec.sleep_rem_min == 80.0
    assert rec.sleep_light_min == 265.0
    assert rec.sleep_total_min == 440.0
    assert rec.stress_score == 28.0
    assert rec.spo2_pct == 97.5
    assert rec.hrv_ms == 62.0

    # Store Huawei deep metrics first, then simulate daily Intervals.icu sync with NULL deep fields
    db_path = tmp_path / "coalesce.db"
    store = BiometricStorage(db_path)
    store.upsert_wellness(records)
    store.upsert_wellness(
        [
            Wellness(
                date=target_day,
                rhr_bpm=45.0,
                ctl=25.0,
                atl=38.0,
                hrv_ms=None,
                spo2_pct=None,
                sleep_n3_min=None,
                sleep_rem_min=None,
                stress_score=None,
            )
        ]
    )

    merged = store.get_wellness_range(target_day, target_day)[0]
    assert merged.rhr_bpm == 45.0
    assert merged.ctl == 25.0
    # All deep Huawei fields MUST remain intact!
    assert merged.hrv_ms == 62.0
    assert merged.spo2_pct == 97.5
    assert merged.sleep_n3_min == 95.0
    assert merged.sleep_rem_min == 80.0
    assert merged.stress_score == 28.0


def test_import_huawei_folder_flat_schema_and_corrupt_zip(tmp_path: Path) -> None:
    """Verify extracted folder flat JSON parsing (incl. seconds->minutes) and corrupt ZIP safety."""
    folder = tmp_path / "extracted"
    folder.mkdir()
    (folder / "sleep_flat.json").write_text(
        json.dumps(
            [
                {
                    "date": "2026-12-25",
                    "deepSleepTime": 5400,  # seconds -> 90.0 min
                    "remTime": 75,
                    "lightSleepTime": 270,
                    "spo2": 98.0,
                    "hrv": 58.0,
                    "stressScore": 22.0,
                    "restingHR": 44.0,
                }
            ]
        ),
        encoding="utf-8",
    )
    recs, stats = import_huawei_export(folder)
    assert stats.days_imported == 1
    assert recs[0].sleep_n3_min == 90.0
    assert recs[0].sleep_total_min == 435.0
    assert recs[0].rhr_bpm == 44.0

    bad_zip = tmp_path / "broken.zip"
    bad_zip.write_bytes(b"NOT_A_ZIP")
    bad_recs, bad_stats = import_huawei_export(bad_zip)
    assert bad_recs == []
    assert bad_stats.errors_skipped == 1


def test_process_huawei_inbox_and_pipeline_markdown_columns(tmp_path: Path) -> None:
    """Verify inbox auto-processes ZIP to processed/, and Markdown displays N3/REM & Stress columns."""
    inbox = tmp_path / "huawei_inbox"
    inbox.mkdir()
    target_day = date(2026, 12, 24)
    _build_sample_huawei_zip(inbox / "batch_01.zip", target_day)

    # Also leave a corrupt zip to confirm it stays untouched in inbox
    (inbox / "corrupt.zip").write_bytes(b"bad")

    db_path = tmp_path / "inbox_test.db"
    store = BiometricStorage(db_path)
    files_done, days_upserted = process_huawei_inbox(inbox, store)
    assert files_done == 1
    assert days_upserted == 1
    assert (inbox / "processed" / "batch_01.zip").is_file()
    assert not (inbox / "batch_01.zip").exists()
    assert (inbox / "corrupt.zip").is_file()

    # Verify explicit --import-huawei-zip flow renders Stress & N3 / REM (p) columns
    pipe_db = tmp_path / "pipe_hw.db"
    pipe_exp = tmp_path / "pipe_exports"
    explicit_zip = _build_sample_huawei_zip(tmp_path / "explicit.zip", date(2026, 12, 25))
    cfg = Settings(
        sqlite_db_path=pipe_db,
        local_export_dir=pipe_exp,
        huawei_inbox_dir=tmp_path / "empty_inbox",
    )
    snap = run_pipeline(
        cfg,
        days=20,
        dry_run=True,
        mock=True,
        import_huawei_zip=explicit_zip,
        as_of_date=date(2026, 12, 26),
        db_path_override=pipe_db,
        export_dir_override=pipe_exp,
    )
    assert "stress_score" in snap.data_coverage.available_wellness_fields
    md = render_markdown_report(snap)
    assert "N3 / REM (p)" in md
    assert "Stress" in md
    assert "HRV (ms)" in md
    assert "SpO2 (%)" in md
    assert (date(2026, 12, 25) - timedelta(days=0)).isoformat() in md
