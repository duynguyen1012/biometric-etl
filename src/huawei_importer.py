"""Multi-schema importer for Huawei Health Privacy Export ZIP archives & extracted folders.

Extracts deep wearable metrics that Huawei Health does not expose to Intervals.icu:
- Sleep stages (`sleep_n3_min`, `sleep_rem_min`, `sleep_light_min`, `sleep_total_min`, `sleep_score`)
- Blood oxygen (`spo2_pct`)
- Heart Rate Variability (`hrv_ms`)
- TruRelax Stress (`stress_score`)
- Resting Heart Rate (`rhr_bpm`)
"""

from __future__ import annotations

import json
import logging
import shutil
import statistics
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from src.biometric_analyzer import get_vn_timezone
from src.models import Wellness
from src.storage import BiometricStorage

logger = logging.getLogger(__name__)

MAX_JSON_MEMBER_BYTES = 100 * 1024 * 1024  # 100 MB safety cap against zip bombs

_AVG_METRICS = ("hrv_ms", "spo2_pct", "stress_score", "rhr_bpm")
_MAX_METRICS = (
    "sleep_n3_min",
    "sleep_rem_min",
    "sleep_light_min",
    "sleep_total_min",
    "sleep_score",
)


@dataclass
class HuaweiImportStats:
    """Summary counters produced by a Huawei Health Privacy Export import run."""

    files_scanned: int = 0
    days_imported: int = 0
    metrics_found: list[str] = field(default_factory=list)
    errors_skipped: int = 0


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN guard
        return None
    return num


def _normalize_duration_min(value: Any) -> float | None:
    num = _to_float(value)
    if num is None or num <= 0:
        return None
    # Values > 1440 are treated as seconds (e.g. 28800s = 480min)
    mins = num / 60.0 if num > 1440.0 else num
    if 0.0 < mins <= 1440.0:
        return round(mins, 1)
    return None


def _parse_huawei_date(raw_ts: Any) -> date | None:
    """Convert epoch ms/s, ISO string, or YYYYMMDD integer into local VN calendar date."""
    if raw_ts is None or isinstance(raw_ts, bool):
        return None
    vn_tz = get_vn_timezone()

    if isinstance(raw_ts, (int, float)):
        num = int(raw_ts)
        if 19700101 <= num <= 21001231:
            try:
                return date(num // 10000, (num // 100) % 100, num % 100)
            except ValueError:
                return None
        try:
            if num >= 1_000_000_000_000:
                return datetime.fromtimestamp(num / 1000.0, tz=UTC).astimezone(vn_tz).date()
            if num >= 1_000_000_000:
                return datetime.fromtimestamp(num, tz=UTC).astimezone(vn_tz).date()
        except (OverflowError, OSError, ValueError):
            return None
        return None

    text = str(raw_ts).strip()
    if not text:
        return None
    if text.isdigit():
        return _parse_huawei_date(int(text))
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            if "T" in text or " " in text:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    return dt.astimezone(vn_tz).date()
                return dt.date()
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _decode_maybe_json_dict(raw_value: Any) -> dict[str, Any] | None:
    if isinstance(raw_value, dict):
        return raw_value
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return None
    return None


def _pick_first(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in mapping and mapping[k] is not None:
            return mapping[k]
    return None


def _add_metric(
    buckets: dict[date, dict[str, list[float]]],
    day: date,
    field_name: str,
    val: float | None,
    *,
    low: float,
    high: float,
) -> None:
    if val is not None and low <= val <= high:
        buckets[day][field_name].append(val)


def _extract_sleep_dict(
    payload: dict[str, Any],
    day: date,
    buckets: dict[date, dict[str, list[float]]],
) -> None:
    deep = _normalize_duration_min(
        _pick_first(payload, ("deepSleepTime", "deepSleep", "deep_sleep_min", "n3SleepMins", "deepSleepSecs"))
    )
    rem = _normalize_duration_min(
        _pick_first(payload, ("dreamTime", "remSleepTime", "remTime", "rem_sleep_min", "remSleepSecs"))
    )
    light = _normalize_duration_min(
        _pick_first(payload, ("shallowSleepTime", "lightSleepTime", "light_sleep_min", "lightSleepSecs"))
    )
    total = _normalize_duration_min(
        _pick_first(payload, ("allSleepTime", "totalSleepTime", "total_sleep_min", "sleepSecs"))
    )
    if total is None and any(v is not None for v in (deep, rem, light)):
        total = round((deep or 0.0) + (rem or 0.0) + (light or 0.0), 1)

    _add_metric(buckets, day, "sleep_n3_min", deep, low=0.1, high=1440.0)
    _add_metric(buckets, day, "sleep_rem_min", rem, low=0.1, high=1440.0)
    _add_metric(buckets, day, "sleep_light_min", light, low=0.1, high=1440.0)
    _add_metric(buckets, day, "sleep_total_min", total, low=0.1, high=1440.0)

    score = _to_float(_pick_first(payload, ("sleepScore", "score")))
    _add_metric(buckets, day, "sleep_score", score, low=0.1, high=100.0)


def _extract_from_sample_point(
    sp: dict[str, Any],
    *,
    record_type: Any,
    filename_hint: str,
    fallback_day: date | None,
    buckets: dict[date, dict[str, list[float]]],
) -> None:
    day = (
        _parse_huawei_date(_pick_first(sp, ("startTime", "endTime", "timestamp", "date", "time")))
        or fallback_day
    )
    if day is None:
        return

    raw_val = sp.get("value")
    val_dict = _decode_maybe_json_dict(raw_val)
    type_str = str(record_type or sp.get("key") or "").lower()
    hint = f"{type_str} {filename_hint.lower()}"

    is_sleep = str(record_type) == "9" or "sleep" in hint
    is_stress = str(record_type) == "2004" or "stress" in hint or "emotion" in hint
    is_spo2 = str(record_type) == "2103" or "spo2" in hint or "bloodoxygen" in hint or "oxygen" in hint
    is_hrv = "hrv" in hint or "rmssd" in hint or "rri" in hint
    is_rhr = "restheart" in hint or "restinghr" in hint or "rhr" in hint

    if val_dict is not None:
        if is_sleep or any(k in val_dict for k in ("deepSleepTime", "dreamTime", "shallowSleepTime")):
            _extract_sleep_dict(val_dict, day, buckets)
        if is_stress or "stressScore" in val_dict or "avgStress" in val_dict:
            _add_metric(
                buckets, day, "stress_score",
                _to_float(_pick_first(val_dict, ("stressScore", "avgStress", "score", "value"))),
                low=1.0, high=100.0,
            )
        if is_spo2 or "spo2" in val_dict or "avgSpo2" in val_dict or "bloodOxygen" in val_dict:
            _add_metric(
                buckets, day, "spo2_pct",
                _to_float(_pick_first(val_dict, ("spo2", "avgSpo2", "bloodOxygen", "value"))),
                low=50.0, high=100.0,
            )
        if is_hrv or "hrv" in val_dict or "rmssd" in val_dict or "avgHrv" in val_dict:
            _add_metric(
                buckets, day, "hrv_ms",
                _to_float(_pick_first(val_dict, ("hrv", "rmssd", "avgHrv", "value"))),
                low=0.1, high=300.0,
            )
        if is_rhr or "restingHR" in val_dict or "restHeartRate" in val_dict:
            _add_metric(
                buckets, day, "rhr_bpm",
                _to_float(_pick_first(val_dict, ("restingHR", "restHeartRate", "rhr", "value"))),
                low=25.0, high=220.0,
            )
        return

    scalar = _to_float(raw_val)
    if scalar is None:
        return
    if is_stress:
        _add_metric(buckets, day, "stress_score", scalar, low=1.0, high=100.0)
    elif is_spo2:
        _add_metric(buckets, day, "spo2_pct", scalar, low=50.0, high=100.0)
    elif is_hrv:
        _add_metric(buckets, day, "hrv_ms", scalar, low=0.1, high=300.0)
    elif is_rhr:
        _add_metric(buckets, day, "rhr_bpm", scalar, low=25.0, high=220.0)


def _extract_entry(
    entry: dict[str, Any],
    filename_hint: str,
    buckets: dict[date, dict[str, list[float]]],
) -> None:
    fallback_day = _parse_huawei_date(
        _pick_first(entry, ("startTime", "endTime", "date", "timestamp", "day"))
    )
    record_type = entry.get("type") if entry.get("type") is not None else entry.get("dataType")

    # 1. Official Huawei Privacy Export schema: {type, startTime, samplePoints: [...]}
    sample_points = entry.get("samplePoints")
    if isinstance(sample_points, list):
        for sp in sample_points:
            if isinstance(sp, dict):
                _extract_from_sample_point(
                    sp,
                    record_type=record_type,
                    filename_hint=filename_hint,
                    fallback_day=fallback_day,
                    buckets=buckets,
                )
        return

    # 2. Flat daily JSON schema (possibly with nested summarizedSleepTime)
    if fallback_day is None:
        return

    sleep_nested = entry.get("summarizedSleepTime")
    if isinstance(sleep_nested, dict):
        _extract_sleep_dict(sleep_nested, fallback_day, buckets)

    if any(
        k in entry
        for k in (
            "deepSleepTime",
            "deepSleep",
            "deep_sleep_min",
            "dreamTime",
            "remSleepTime",
            "remTime",
            "shallowSleepTime",
            "lightSleepTime",
            "allSleepTime",
            "totalSleepTime",
        )
    ):
        _extract_sleep_dict(entry, fallback_day, buckets)

    _add_metric(
        buckets,
        fallback_day,
        "spo2_pct",
        _to_float(_pick_first(entry, ("spo2", "spO2", "avgSpo2", "bloodOxygen"))),
        low=50.0,
        high=100.0,
    )
    _add_metric(
        buckets,
        fallback_day,
        "hrv_ms",
        _to_float(_pick_first(entry, ("hrv", "hrvRMSSD", "rmssd", "avgHrv"))),
        low=0.1,
        high=300.0,
    )
    _add_metric(
        buckets,
        fallback_day,
        "stress_score",
        _to_float(_pick_first(entry, ("stressScore", "avgStress", "stress_score"))),
        low=1.0,
        high=100.0,
    )
    _add_metric(
        buckets,
        fallback_day,
        "rhr_bpm",
        _to_float(_pick_first(entry, ("restingHR", "restHeartRate", "rhr"))),
        low=25.0,
        high=220.0,
    )


def _ingest_json_bytes(
    raw_bytes: bytes,
    filename_hint: str,
    buckets: dict[date, dict[str, list[float]]],
    stats: HuaweiImportStats,
) -> None:
    stats.files_scanned += 1
    try:
        payload = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Skipping unreadable Huawei JSON '%s': %s", filename_hint, exc)
        stats.errors_skipped += 1
        return

    entries: list[Any]
    if isinstance(payload, list):
        entries = payload
    elif isinstance(payload, dict):
        nested = payload.get("sampleData") or payload.get("detailData") or payload.get("data")
        entries = nested if isinstance(nested, list) else [payload]
    else:
        return

    for entry in entries:
        if isinstance(entry, dict):
            _extract_entry(entry, filename_hint, buckets)


def import_huawei_export(source_path: Path | str) -> tuple[list[Wellness], HuaweiImportStats]:
    """Parse a Huawei Health Privacy Export ZIP archive or extracted folder into Wellness records."""
    path = Path(source_path)
    if not path.exists():
        raise FileNotFoundError(f"Huawei export path not found: {path}")

    buckets: dict[date, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    stats = HuaweiImportStats()

    if path.is_file():
        try:
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir() or not info.filename.lower().endswith(".json"):
                        continue
                    if info.file_size > MAX_JSON_MEMBER_BYTES:
                        logger.warning(
                            "Skipping oversized JSON member '%s' (%d bytes) inside '%s'.",
                            info.filename,
                            info.file_size,
                            path.name,
                        )
                        stats.errors_skipped += 1
                        continue
                    _ingest_json_bytes(zf.read(info), info.filename, buckets, stats)
        except (zipfile.BadZipFile, OSError) as exc:
            logger.warning("Corrupted or unreadable Huawei ZIP '%s': %s", path.name, exc)
            stats.errors_skipped += 1
            return [], stats
    elif path.is_dir():
        for json_file in sorted(path.rglob("*.json")):
            if not json_file.is_file():
                continue
            if json_file.stat().st_size > MAX_JSON_MEMBER_BYTES:
                logger.warning("Skipping oversized JSON file '%s'.", json_file.name)
                stats.errors_skipped += 1
                continue
            _ingest_json_bytes(json_file.read_bytes(), str(json_file.name), buckets, stats)
    else:
        raise ValueError(f"Unsupported Huawei export path: {path}")

    records: list[Wellness] = []
    metrics_seen: set[str] = set()
    for day in sorted(buckets.keys()):
        day_data = buckets[day]
        kwargs: dict[str, Any] = {"date": day}
        for col in _AVG_METRICS:
            vals = day_data.get(col)
            if vals:
                kwargs[col] = round(statistics.mean(vals), 1)
                metrics_seen.add(col)
        for col in _MAX_METRICS:
            vals = day_data.get(col)
            if vals:
                kwargs[col] = round(max(vals), 1)
                metrics_seen.add(col)
        if len(kwargs) > 1:
            records.append(Wellness(**kwargs))

    stats.days_imported = len(records)
    stats.metrics_found = sorted(metrics_seen)
    logger.info(
        "Parsed Huawei export '%s': files=%d, days=%d, metrics=%s, errors_skipped=%d",
        path.name,
        stats.files_scanned,
        stats.days_imported,
        stats.metrics_found,
        stats.errors_skipped,
    )
    return records, stats


def process_huawei_inbox(inbox_dir: Path, storage: BiometricStorage) -> tuple[int, int]:
    """Scan `inbox_dir/*.zip`, merge parsed deep metrics into SQLite, and archive to `processed/`."""
    inbox_dir.mkdir(parents=True, exist_ok=True)
    processed_dir = inbox_dir / "processed"
    zip_files = sorted(p for p in inbox_dir.glob("*.zip") if p.is_file())
    if not zip_files:
        return 0, 0

    files_done = 0
    days_upserted = 0
    for zip_path in zip_files:
        records, stats = import_huawei_export(zip_path)
        if not records and stats.errors_skipped > 0:
            logger.warning(
                "Leaving unreadable archive '%s' in inbox for inspection.", zip_path.name
            )
            continue
        if records:
            days_upserted += storage.upsert_wellness(records)
        processed_dir.mkdir(parents=True, exist_ok=True)
        dest = processed_dir / zip_path.name
        if dest.exists():
            ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            dest = processed_dir / f"{zip_path.stem}_{ts}{zip_path.suffix}"
        shutil.move(str(zip_path), str(dest))
        files_done += 1
        logger.info("Archived processed Huawei export '%s' -> 'processed/%s'.", zip_path.name, dest.name)

    return files_done, days_upserted
