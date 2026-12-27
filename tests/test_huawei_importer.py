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
                sleep_total_min=560.0,  # Simulated Intervals.icu total polluted by afternoon nap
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
    # Clean nocturnal sleep total from Huawei stages MUST NOT be overwritten by nap-inflated API total
    assert merged.sleep_total_min == 440.0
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


def test_import_huawei_v17_real_schema_folder_and_encrypted_guard(tmp_path: Path) -> None:
    """Verify real Huawei v17 schemas: 500044, 700013, type=9 intervals (no nap bleed), 400021, 500026, 500024, 400028, 8."""
    folder = tmp_path / "hw_v17_extracted"
    detail_dir = folder / "Health detail data & description"
    seq_dir = folder / "Sample sequence data & description"
    detail_dir.mkdir(parents=True)
    seq_dir.mkdir(parents=True)

    # 2026-12-20 00:00..07:00 UTC+7 = 2026-12-19 17:00..24:00 UTC
    night_start = int(datetime(2026, 12, 19, 17, 0, tzinfo=UTC).timestamp() * 1000)
    deep_end = night_start + 90 * 60_000
    rem_end = deep_end + 60 * 60_000
    light_end = rem_end + 250 * 60_000
    wake_end = light_end + 10 * 60_000
    # Afternoon nap on 2026-12-20 13:00..14:00 UTC+7 (MUST be excluded from night sleep!)
    nap_start = int(datetime(2026, 12, 20, 6, 0, tzinfo=UTC).timestamp() * 1000)
    nap_end = nap_start + 60 * 60_000
    # Daytime sample on 2026-12-20 10:00 UTC+7 & overnight sample on 2026-12-21 03:00 UTC+7
    day_ts = int(datetime(2026, 12, 20, 3, 0, tzinfo=UTC).timestamp() * 1000)
    next_night_ts = int(datetime(2026, 12, 20, 20, 0, tzinfo=UTC).timestamp() * 1000)

    # 1. type=9 minute-level intervals (with duplicate to prove dedup + nap excluded)
    deep_item = {
        "type": 9,
        "samplePoints": [
            {"startTime": night_start, "endTime": deep_end, "key": "PROFESSIONAL_SLEEP_DEEP", "value": '{"sleepVersion":5}'},
            {"startTime": night_start, "endTime": deep_end, "key": "PROFESSIONAL_SLEEP_DEEP", "value": '{"sleepVersion":5}'},
            {"startTime": deep_end, "endTime": rem_end, "key": "PROFESSIONAL_SLEEP_DREAM", "value": '{"sleepVersion":5}'},
            {"startTime": rem_end, "endTime": light_end, "key": "PROFESSIONAL_SLEEP_SHALLOW", "value": '{"sleepVersion":5}'},
            {"startTime": light_end, "endTime": wake_end, "key": "PROFESSIONAL_SLEEP_WAKE", "value": '{"sleepVersion":5}'},
            {"startTime": nap_start, "endTime": nap_end, "key": "PROFESSIONAL_SLEEP_NOON", "value": '{"sleepVersion":5}'},
        ],
    }
    (detail_dir / "sleep.json").write_text(json.dumps([deep_item]), encoding="utf-8")

    # 2. Sample sequence 700013 (nocturnal summary takes priority for HRV on 2026-12-20)
    seq_items = [
        {
            "type": 700013,
            "startTime": night_start,
            "endTime": wake_end,
            "summaryData": json.dumps({"sleepScore": 85, "avgHrv": 112, "avgOxygenSaturation": 96}),
        },
        {
            # Short nap (<180 min) MUST be ignored
            "type": 700013,
            "startTime": nap_start,
            "endTime": nap_end,
            "summaryData": json.dumps({"sleepScore": 10, "avgHrv": 40, "avgOxygenSaturation": 90}),
        },
    ]
    (seq_dir / "sleep_seq.json").write_text(json.dumps(seq_items), encoding="utf-8")

    # 3. type=500044 HRV: day 2026-12-20 has noisy daytime sample, day 2026-12-21 uses overnight fallback
    (detail_dir / "hrv.json").write_text(
        json.dumps([
            {"type": 500044, "samplePoints": [{"startTime": day_ts, "value": '{"heartRateVariabilityRMSSD":70}'}]},
            {"type": 500044, "samplePoints": [{"startTime": next_night_ts, "value": '{"heartRateVariabilityRMSSD":104}'}]},
        ]),
        encoding="utf-8",
    )

    # 4. type=400021 primary SpO2 (overrides type=16 & sleep fallback)
    (detail_dir / "spo2_new.json").write_text(
        json.dumps([{"type": 400021, "samplePoints": [{"startTime": day_ts, "value": '{"spo2":98.0}'}]}]),
        encoding="utf-8",
    )
    (detail_dir / "spo2_old.json").write_text(
        json.dumps([{"type": 16, "samplePoints": [{"startTime": day_ts, "value": '{"avgSaturation":91.0}'}]}]),
        encoding="utf-8",
    )

    # 5. type=500026 primary stress (ignores type=11 calibFlag=1 and uses 500026)
    (detail_dir / "stress.json").write_text(
        json.dumps([
            {"type": 500026, "samplePoints": [{"startTime": day_ts, "value": '{"stressScore":27}'}]},
            {"type": 11, "samplePoints": [{"startTime": day_ts, "value": '{"score":99,"calibFlag":1}'}]},
            {"type": 11, "samplePoints": [{"startTime": next_night_ts, "value": '{"score":35,"calibFlag":0}'}]},
        ]),
        encoding="utf-8",
    )

    # 6. type=500024 resting HR (uses daily MINIMUM), 400028 VO2Max, 8 bodyWeight
    (detail_dir / "rhr.json").write_text(
        json.dumps([
            {"type": 500024, "samplePoints": [{"startTime": day_ts, "value": '{"restBpm":50}'}]},
            {"type": 500024, "samplePoints": [{"startTime": day_ts + 60_000, "value": '{"restBpm":46}'}]},
        ]),
        encoding="utf-8",
    )
    (detail_dir / "vo2.json").write_text(
        json.dumps([{"type": 400028, "samplePoints": [{"startTime": day_ts, "value": '{"vo2Max":51}'}]}]),
        encoding="utf-8",
    )
    (detail_dir / "weight.json").write_text(
        json.dumps([{"type": 8, "samplePoints": [{"startTime": day_ts, "value": '{"bodyWeight":65.0}'}]}]),
        encoding="utf-8",
    )
    # Non-summary high-volume type ignored cleanly
    (detail_dir / "altitude.json").write_text(
        json.dumps([{"type": 200003, "samplePoints": [{"startTime": day_ts, "value": '{"altitude":12}'}]}]),
        encoding="utf-8",
    )
    (detail_dir / "empty.json").write_text("", encoding="utf-8")

    recs, stats = import_huawei_export(folder)
    assert stats.errors_skipped == 0
    by_day = {r.date: r for r in recs}

    d20 = by_day[date(2026, 12, 20)]
    assert d20.sleep_n3_min == 90.0
    assert d20.sleep_rem_min == 60.0
    assert d20.sleep_light_min == 250.0
    assert d20.sleep_total_min == 400.0  # Nap (60m) & wake (10m) excluded, duplicate deep deduped!
    assert d20.sleep_score == 85.0
    assert d20.hrv_ms == 112.0  # Nocturnal 700013 beats daytime 500044 (70)
    assert d20.spo2_pct == 98.0  # Primary 400021 beats type=16 (91) & sleep (96)
    assert d20.stress_score == 27.0  # Primary 500026 beats type=11
    assert d20.rhr_bpm == 46.0  # Daily minimum matches Intervals.icu
    assert d20.vo2max == 51.0
    assert d20.weight_kg == 65.0

    d21 = by_day[date(2026, 12, 21)]
    assert d21.hrv_ms == 104.0  # Overnight 500044 fallback
    assert d21.stress_score == 35.0  # type=11 calibFlag=0 fallback

    # Simulate an encrypted ZIP header (flag_bits bit 0 set) and verify graceful skip
    fake_enc = tmp_path / "encrypted.zip"
    with zipfile.ZipFile(fake_enc, "w") as zf:
        zf.writestr("health.json", "[]")
    raw = bytearray(fake_enc.read_bytes())
    # Set encryption bit in local header (offset 6) & central directory header
    raw[6] |= 0x01
    cd_pos = raw.find(b"PK\x01\x02")
    assert cd_pos != -1
    raw[cd_pos + 8] |= 0x01
    fake_enc.write_bytes(bytes(raw))

    enc_recs, enc_stats = import_huawei_export(fake_enc)
    assert enc_recs == []
    assert enc_stats.encrypted_skipped is True
    assert enc_stats.errors_skipped == 1
