"""Multi-schema importer for Huawei Health Privacy Export ZIP archives & extracted folders.

Supports both real Huawei Health Privacy Export v17+ JSON schemas:
- `type=500044` (`heartRateVariabilityRMSSD`) — overnight (`00:00-08:00`) & 24h RMSSD
- `Sample sequence type=700013` (`SLEEP_DETAILS`) — nocturnal `avgHrv`, `sleepScore`, `avgOxygenSaturation`
- `type=9` (`PROFESSIONAL_SLEEP_DEEP/DREAM/SHALLOW/WAKE/NOON`) — minute-level sleep stages (naps excluded)
- `type=400021` (`spo2`) with `type=16` (`avgSaturation`) fallback — blood oxygen saturation
- `type=500026` (`stressScore`) with `type=11` (`STRESS_DATA`) fallback — TruRelax stress
- `type=500024` (`restBpm`) — daily minimum resting heart rate (matches Intervals.icu)
- `type=400028` (`vo2Max`) & `type=8`/`10006` (`bodyWeight`)
and legacy/flat JSON schemas (`type=9` dict payloads, `type=2004`, `type=2103`, `type="hrv"`).

Encrypted WinZip-AES archives (`compress_type == 99`) are detected safely without crashing.
"""

from __future__ import annotations

import json
import logging
import shutil
import statistics
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from src.biometric_analyzer import get_vn_timezone
from src.models import Wellness
from src.storage import BiometricStorage

logger = logging.getLogger(__name__)

_VN_TZ = get_vn_timezone()

MAX_JSON_MEMBER_BYTES = 100 * 1024 * 1024  # 100 MB safety cap against zip bombs
NIGHT_SLEEP_MIN_DURATION_MIN = 180.0

_IGNORED_V17_TYPES: frozenset[str] = frozenset(
    {
        "7", "12", "14", "30001", "32001", "200003", "200004", "200005", "300002", "300009",
        "300011", "300014", "400027", "500001", "500002", "500005", "500006", "500007", "500010",
        "500018", "500019", "500023", "500025", "500031", "500050", "500052", "600002", "600004",
        "700004", "700021",
    }
)

_AVG_METRICS = ("spo2_pct", "stress_score", "vo2max", "weight_kg")
_MIN_METRICS = ("rhr_bpm",)
_MAX_METRICS = (
    "sleep_n3_min",
    "sleep_rem_min",
    "sleep_light_min",
    "sleep_total_min",
    "sleep_score",
)

_SLEEP_STAGE_KEY_MAP: dict[str, str] = {
    "PROFESSIONAL_SLEEP_DEEP": "sleep_n3_min",
    "PROFESSIONAL_SLEEP_DREAM": "sleep_rem_min",
    "PROFESSIONAL_SLEEP_SHALLOW": "sleep_light_min",
}


@dataclass
class HuaweiImportStats:
    """Summary counters produced by a Huawei Health Privacy Export import run."""

    files_scanned: int = 0
    days_imported: int = 0
    metrics_found: list[str] = field(default_factory=list)
    errors_skipped: int = 0
    encrypted_skipped: bool = False


@dataclass
class _ParsedAccumulator:
    """Per-day multi-source accumulator keeping preferred vs fallback wearable streams cleanly separated."""

    buckets: dict[date, dict[str, list[float]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list))
    )
    # Priority-separated streams to avoid double-counting or mixing incompatible windows
    hrv_sleep_seq: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    hrv_overnight_500044: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    hrv_all_day: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    spo2_primary_400021: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    spo2_fallback_16: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    spo2_fallback_sleep: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    stress_primary_500026: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    stress_fallback_legacy: dict[date, list[float]] = field(default_factory=lambda: defaultdict(list))
    # Minute-level sleep stage accumulation with exact interval deduplication
    sleep_seen_intervals: set[tuple[int, int, str]] = field(default_factory=set)
    sleep_stage_totals: dict[date, dict[str, float]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(float))
    )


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


def _parse_huawei_datetime(raw_ts: Any) -> datetime | None:
    """Convert epoch ms/s or ISO timestamp into Asia/Ho_Chi_Minh datetime."""
    if raw_ts is None or isinstance(raw_ts, bool):
        return None

    if isinstance(raw_ts, (int, float)):
        num = int(raw_ts)
        try:
            if num >= 1_000_000_000_000:
                return datetime.fromtimestamp(num / 1000.0, tz=UTC).astimezone(_VN_TZ)
            if num >= 1_000_000_000:
                return datetime.fromtimestamp(num, tz=UTC).astimezone(_VN_TZ)
        except (OverflowError, OSError, ValueError):
            return None
        return None

    text = str(raw_ts).strip()
    if not text:
        return None
    if text.isdigit():
        return _parse_huawei_datetime(int(text))
    if len(text) >= 10 and text[4] == "-" and text[7] == "-" and ("T" in text or " " in text):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.astimezone(_VN_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=_VN_TZ)
        except ValueError:
            return None
    return None


def _parse_huawei_date(raw_ts: Any) -> date | None:
    """Convert epoch ms/s, ISO string, or YYYYMMDD integer into local VN calendar date."""
    if raw_ts is None or isinstance(raw_ts, bool):
        return None
    if isinstance(raw_ts, (int, float)):
        num = int(raw_ts)
        if 19700101 <= num <= 21001231:
            try:
                return date(num // 10000, (num // 100) % 100, num % 100)
            except ValueError:
                return None
        dt = _parse_huawei_datetime(num)
        return dt.date() if dt is not None else None
    text = str(raw_ts).strip()
    if not text:
        return None
    if text.isdigit():
        num = int(text)
        if 19700101 <= num <= 21001231:
            try:
                return date(num // 10000, (num // 100) % 100, num % 100)
            except ValueError:
                return None
        dt = _parse_huawei_datetime(num)
        return dt.date() if dt is not None else None
    dt = _parse_huawei_datetime(text)
    if dt is not None:
        return dt.date()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _wake_up_date(end_dt: datetime) -> date:
    """Assign nocturnal sleep segments ending >= 18:00 local time to the next wake-up calendar day."""
    return (end_dt + timedelta(days=1)).date() if end_dt.hour >= 18 else end_dt.date()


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


def _add_to_dict(
    target: dict[date, list[float]],
    day: date,
    val: float | None,
    *,
    low: float,
    high: float,
) -> None:
    if val is not None and low <= val <= high:
        target[day].append(val)


def _add_metric(
    acc: _ParsedAccumulator,
    day: date,
    field_name: str,
    val: float | None,
    *,
    low: float,
    high: float,
) -> None:
    if val is not None and low <= val <= high:
        acc.buckets[day][field_name].append(val)


def _extract_sleep_dict(payload: dict[str, Any], day: date, acc: _ParsedAccumulator) -> None:
    deep = _normalize_duration_min(
        _pick_first(
            payload, ("deepSleepTime", "deepSleep", "deep_sleep_min", "n3SleepMins", "deepSleepSecs")
        )
    )
    rem = _normalize_duration_min(
        _pick_first(
            payload, ("dreamTime", "remSleepTime", "remTime", "rem_sleep_min", "remSleepSecs")
        )
    )
    light = _normalize_duration_min(
        _pick_first(
            payload,
            ("shallowSleepTime", "lightSleepTime", "light_sleep_min", "lightSleepSecs"),
        )
    )
    total = _normalize_duration_min(
        _pick_first(payload, ("allSleepTime", "totalSleepTime", "total_sleep_min", "sleepSecs"))
    )
    if total is None and any(v is not None for v in (deep, rem, light)):
        total = round((deep or 0.0) + (rem or 0.0) + (light or 0.0), 1)

    _add_metric(acc, day, "sleep_n3_min", deep, low=0.1, high=1440.0)
    _add_metric(acc, day, "sleep_rem_min", rem, low=0.1, high=1440.0)
    _add_metric(acc, day, "sleep_light_min", light, low=0.1, high=1440.0)
    _add_metric(acc, day, "sleep_total_min", total, low=0.1, high=1440.0)

    score = _to_float(_pick_first(payload, ("sleepScore", "score")))
    _add_metric(acc, day, "sleep_score", score, low=0.1, high=100.0)


def _extract_sleep_sequence_700013(entry: dict[str, Any], acc: _ParsedAccumulator) -> None:
    """Parse Huawei `Sample sequence` `type=700013` (`SLEEP_DETAILS`) nocturnal summaries."""
    start_dt = _parse_huawei_datetime(entry.get("startTime"))
    end_dt = _parse_huawei_datetime(entry.get("endTime"))
    if start_dt is None or end_dt is None:
        return
    dur_min = (end_dt - start_dt).total_seconds() / 60.0
    if dur_min < NIGHT_SLEEP_MIN_DURATION_MIN or dur_min > 1440.0:
        return

    summary = _decode_maybe_json_dict(entry.get("summaryData"))
    if summary is None:
        return

    wake_day = _wake_up_date(end_dt)
    _add_metric(acc, wake_day, "sleep_score", _to_float(summary.get("sleepScore")), low=1.0, high=100.0)
    _add_to_dict(acc.hrv_sleep_seq, wake_day, _to_float(summary.get("avgHrv")), low=1.0, high=300.0)
    _add_to_dict(
        acc.spo2_fallback_sleep,
        wake_day,
        _to_float(summary.get("avgOxygenSaturation")),
        low=50.0,
        high=100.0,
    )


def _extract_sleep_stage_interval(sp: dict[str, Any], key_upper: str, acc: _ParsedAccumulator) -> bool:
    """Accumulate minute-level `PROFESSIONAL_SLEEP_*` intervals, excluding naps (`NOON`)."""
    if key_upper not in _SLEEP_STAGE_KEY_MAP:
        return key_upper in {"PROFESSIONAL_SLEEP_NOON", "PROFESSIONAL_SLEEP_WAKE"}

    start_raw = _to_float(sp.get("startTime"))
    end_raw = _to_float(sp.get("endTime"))
    if start_raw is None or end_raw is None:
        return False
    start_ms = int(start_raw)
    end_ms = int(end_raw)
    if end_ms <= start_ms:
        return False

    dedup_key = (start_ms, end_ms, key_upper)
    if dedup_key in acc.sleep_seen_intervals:
        return True
    acc.sleep_seen_intervals.add(dedup_key)

    start_dt = _parse_huawei_datetime(start_ms)
    end_dt = _parse_huawei_datetime(end_ms)
    if start_dt is None or end_dt is None:
        return False
    dur_min = (end_dt - start_dt).total_seconds() / 60.0
    if dur_min <= 0.0 or dur_min > 720.0:
        return False

    wake_day = _wake_up_date(end_dt)
    stage_col = _SLEEP_STAGE_KEY_MAP[key_upper]
    acc.sleep_stage_totals[wake_day][stage_col] += dur_min
    return True


def _extract_from_sample_point(
    sp: dict[str, Any],
    *,
    record_type: Any,
    filename_hint: str,
    fallback_day: date | None,
    acc: _ParsedAccumulator,
) -> None:
    type_code = str(record_type) if record_type is not None else ""
    if type_code in _IGNORED_V17_TYPES:
        return

    key_str = str(sp.get("key") or "")
    key_upper = key_str.upper()

    # Fast path for Huawei v17 minute-level sleep stage records (`type=9`)
    if type_code == "9" and key_upper.startswith("PROFESSIONAL_SLEEP_"):
        _extract_sleep_stage_interval(sp, key_upper, acc)
        return

    sp_dt = _parse_huawei_datetime(_pick_first(sp, ("startTime", "endTime", "timestamp", "time")))
    day = (
        sp_dt.date()
        if sp_dt is not None
        else _parse_huawei_date(_pick_first(sp, ("date",))) or fallback_day
    )
    if day is None:
        return

    raw_val = sp.get("value")
    val_dict = _decode_maybe_json_dict(raw_val)

    # Exact Huawei Health v17 numeric type codes first
    if type_code == "500044":
        hrv_val = _to_float(val_dict.get("heartRateVariabilityRMSSD")) if val_dict else _to_float(raw_val)
        if hrv_val is not None:
            if sp_dt is not None and 0 <= sp_dt.hour < 8:
                _add_to_dict(acc.hrv_overnight_500044, day, hrv_val, low=1.0, high=300.0)
            _add_to_dict(acc.hrv_all_day, day, hrv_val, low=1.0, high=300.0)
        return

    if type_code == "400021":
        spo2_val = _to_float(val_dict.get("spo2")) if val_dict else _to_float(raw_val)
        _add_to_dict(acc.spo2_primary_400021, day, spo2_val, low=50.0, high=100.0)
        return

    if type_code == "16":
        spo2_val = _to_float(val_dict.get("avgSaturation")) if val_dict else _to_float(raw_val)
        _add_to_dict(acc.spo2_fallback_16, day, spo2_val, low=50.0, high=100.0)
        return

    if type_code == "500026":
        stress_val = _to_float(val_dict.get("stressScore")) if val_dict else _to_float(raw_val)
        _add_to_dict(acc.stress_primary_500026, day, stress_val, low=1.0, high=100.0)
        return

    if type_code == "11":
        if val_dict is not None:
            if val_dict.get("calibFlag") == 1:
                return
            _add_to_dict(
                acc.stress_fallback_legacy,
                day,
                _to_float(val_dict.get("score")),
                low=1.0,
                high=100.0,
            )
        return

    if type_code == "500024":
        rhr_val = _to_float(val_dict.get("restBpm")) if val_dict else _to_float(raw_val)
        _add_metric(acc, day, "rhr_bpm", rhr_val, low=25.0, high=220.0)
        return

    if type_code == "400028":
        vo2_val = _to_float(val_dict.get("vo2Max")) if val_dict else _to_float(raw_val)
        _add_metric(acc, day, "vo2max", vo2_val, low=10.0, high=100.0)
        return

    if type_code in {"8", "10006"}:
        wt_val = _to_float(val_dict.get("bodyWeight")) if val_dict else None
        _add_metric(acc, day, "weight_kg", wt_val, low=20.0, high=250.0)
        return

    # Legacy / generic schema handling (type=9 dict, type=2004, type=2103, type="hrv")
    type_str = f"{type_code} {key_str}".lower()
    hint = f"{type_str} {filename_hint.lower()}"

    is_sleep = type_code == "9" or "sleep" in hint
    is_stress = type_code == "2004" or "stress" in hint or "emotion" in hint
    is_spo2 = type_code == "2103" or "spo2" in hint or "bloodoxygen" in hint or "oxygen" in hint
    is_hrv = "hrv" in hint or "rmssd" in hint or "rri" in hint
    is_rhr = "restheart" in hint or "restinghr" in hint or "rhr" in hint

    if val_dict is not None:
        if is_sleep or any(k in val_dict for k in ("deepSleepTime", "dreamTime", "shallowSleepTime")):
            _extract_sleep_dict(val_dict, day, acc)
        if is_stress or "stressScore" in val_dict or "avgStress" in val_dict:
            _add_to_dict(
                acc.stress_fallback_legacy,
                day,
                _to_float(_pick_first(val_dict, ("stressScore", "avgStress", "score", "value"))),
                low=1.0,
                high=100.0,
            )
        if is_spo2 or "spo2" in val_dict or "avgSpo2" in val_dict or "bloodOxygen" in val_dict:
            _add_to_dict(
                acc.spo2_fallback_16,
                day,
                _to_float(_pick_first(val_dict, ("spo2", "avgSpo2", "bloodOxygen", "value"))),
                low=50.0,
                high=100.0,
            )
        if is_hrv or "hrv" in val_dict or "rmssd" in val_dict or "avgHrv" in val_dict:
            _add_to_dict(
                acc.hrv_all_day,
                day,
                _to_float(_pick_first(val_dict, ("hrv", "rmssd", "avgHrv", "heartRateVariabilityRMSSD", "value"))),
                low=0.1,
                high=300.0,
            )
        if is_rhr or "restingHR" in val_dict or "restHeartRate" in val_dict:
            _add_metric(
                acc,
                day,
                "rhr_bpm",
                _to_float(_pick_first(val_dict, ("restingHR", "restHeartRate", "rhr", "value"))),
                low=25.0,
                high=220.0,
            )
        return

    scalar = _to_float(raw_val)
    if scalar is None:
        return
    if is_stress:
        _add_to_dict(acc.stress_fallback_legacy, day, scalar, low=1.0, high=100.0)
    elif is_spo2:
        _add_to_dict(acc.spo2_fallback_16, day, scalar, low=50.0, high=100.0)
    elif is_hrv:
        _add_to_dict(acc.hrv_all_day, day, scalar, low=0.1, high=300.0)
    elif is_rhr:
        _add_metric(acc, day, "rhr_bpm", scalar, low=25.0, high=220.0)


def _extract_entry(entry: dict[str, Any], filename_hint: str, acc: _ParsedAccumulator) -> None:
    record_type = entry.get("type") if entry.get("type") is not None else entry.get("dataType")
    type_code = str(record_type) if record_type is not None else ""
    if type_code in _IGNORED_V17_TYPES:
        return
    if type_code == "700013" and "summaryData" in entry:
        _extract_sleep_sequence_700013(entry, acc)
        return
    # Skip `sport per minute merged data` & `user route data` quickly
    if not type_code and ("sportDataUserData" in entry or "recordDay" in entry):
        return

    fallback_day = _parse_huawei_date(
        _pick_first(entry, ("startTime", "endTime", "date", "timestamp", "day"))
    )

    sample_points = entry.get("samplePoints")
    if isinstance(sample_points, list):
        for sp in sample_points:
            if isinstance(sp, dict):
                _extract_from_sample_point(
                    sp,
                    record_type=record_type,
                    filename_hint=filename_hint,
                    fallback_day=fallback_day,
                    acc=acc,
                )
        return

    # Flat daily JSON schema (possibly with nested summarizedSleepTime)
    if fallback_day is None:
        return

    sleep_nested = entry.get("summarizedSleepTime")
    if isinstance(sleep_nested, dict):
        _extract_sleep_dict(sleep_nested, fallback_day, acc)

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
        _extract_sleep_dict(entry, fallback_day, acc)

    _add_to_dict(
        acc.spo2_fallback_16,
        fallback_day,
        _to_float(_pick_first(entry, ("spo2", "spO2", "avgSpo2", "bloodOxygen"))),
        low=50.0,
        high=100.0,
    )
    _add_to_dict(
        acc.hrv_all_day,
        fallback_day,
        _to_float(_pick_first(entry, ("hrv", "hrvRMSSD", "rmssd", "avgHrv"))),
        low=0.1,
        high=300.0,
    )
    _add_to_dict(
        acc.stress_fallback_legacy,
        fallback_day,
        _to_float(_pick_first(entry, ("stressScore", "avgStress", "stress_score"))),
        low=1.0,
        high=100.0,
    )
    _add_metric(
        acc,
        fallback_day,
        "rhr_bpm",
        _to_float(_pick_first(entry, ("restingHR", "restHeartRate", "rhr"))),
        low=25.0,
        high=220.0,
    )


def _finalize_records(acc: _ParsedAccumulator) -> tuple[list[Wellness], list[str]]:
    """Consolidate priority-separated streams into clean daily Wellness Pydantic models."""
    # 1. Minute-level sleep stage sums (`type=9` PROFESSIONAL_SLEEP_*)
    for day, stage_sums in acc.sleep_stage_totals.items():
        deep = round(stage_sums.get("sleep_n3_min", 0.0), 1)
        rem = round(stage_sums.get("sleep_rem_min", 0.0), 1)
        light = round(stage_sums.get("sleep_light_min", 0.0), 1)
        total = round(deep + rem + light, 1)
        if total <= 0.0:
            continue
        if deep > 0.0:
            _add_metric(acc, day, "sleep_n3_min", deep, low=0.1, high=1440.0)
        if rem > 0.0:
            _add_metric(acc, day, "sleep_rem_min", rem, low=0.1, high=1440.0)
        if light > 0.0:
            _add_metric(acc, day, "sleep_light_min", light, low=0.1, high=1440.0)
        _add_metric(acc, day, "sleep_total_min", total, low=0.1, high=1440.0)

    all_days = sorted(
        set(acc.buckets.keys())
        | set(acc.hrv_sleep_seq.keys())
        | set(acc.hrv_overnight_500044.keys())
        | set(acc.hrv_all_day.keys())
        | set(acc.spo2_primary_400021.keys())
        | set(acc.spo2_fallback_16.keys())
        | set(acc.spo2_fallback_sleep.keys())
        | set(acc.stress_primary_500026.keys())
        | set(acc.stress_fallback_legacy.keys())
    )

    records: list[Wellness] = []
    metrics_seen: set[str] = set()
    for day in all_days:
        day_data = acc.buckets.get(day, {})
        kwargs: dict[str, Any] = {"date": day}

        # HRV priority: nocturnal sleep_seq (700013) -> overnight 00:00-08:00 (500044) -> legacy/24h
        hrv_vals = (
            acc.hrv_sleep_seq.get(day)
            or acc.hrv_overnight_500044.get(day)
            or acc.hrv_all_day.get(day)
        )
        if hrv_vals:
            kwargs["hrv_ms"] = round(statistics.mean(hrv_vals), 1)
            metrics_seen.add("hrv_ms")

        # SpO2 priority: type=400021 -> type=16 / legacy -> sleep summary
        spo2_vals = (
            acc.spo2_primary_400021.get(day)
            or acc.spo2_fallback_16.get(day)
            or acc.spo2_fallback_sleep.get(day)
        )
        if spo2_vals:
            kwargs["spo2_pct"] = round(statistics.mean(spo2_vals), 1)
            metrics_seen.add("spo2_pct")

        # Stress priority: type=500026 -> type=11 (calibFlag filtered) / legacy
        stress_vals = acc.stress_primary_500026.get(day) or acc.stress_fallback_legacy.get(day)
        if stress_vals:
            kwargs["stress_score"] = round(statistics.mean(stress_vals), 1)
            metrics_seen.add("stress_score")

        for col in _AVG_METRICS:
            if col in kwargs:
                continue
            vals = day_data.get(col)
            if vals:
                kwargs[col] = round(statistics.mean(vals), 1)
                metrics_seen.add(col)

        for col in _MIN_METRICS:
            vals = day_data.get(col)
            if vals:
                kwargs[col] = round(min(vals), 1)
                metrics_seen.add(col)

        for col in _MAX_METRICS:
            vals = day_data.get(col)
            if vals:
                kwargs[col] = round(max(vals), 1)
                metrics_seen.add(col)

        if len(kwargs) > 1:
            records.append(Wellness(**kwargs))

    return records, sorted(metrics_seen)


def _ingest_json_bytes(
    raw_bytes: bytes,
    filename_hint: str,
    acc: _ParsedAccumulator,
    stats: HuaweiImportStats,
) -> None:
    stats.files_scanned += 1
    stripped = raw_bytes.strip()
    if not stripped:
        return
    try:
        payload = json.loads(stripped.decode("utf-8-sig"))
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
            _extract_entry(entry, filename_hint, acc)


def import_huawei_export(source_path: Path | str) -> tuple[list[Wellness], HuaweiImportStats]:
    """Parse a Huawei Health Privacy Export ZIP archive or extracted folder into Wellness records."""
    path = Path(source_path)
    if not path.exists():
        raise FileNotFoundError(f"Huawei export path not found: {path}")

    acc = _ParsedAccumulator()
    stats = HuaweiImportStats()

    if path.is_file():
        try:
            with zipfile.ZipFile(path, "r") as zf:
                json_infos = [
                    info
                    for info in zf.infolist()
                    if not info.is_dir() and info.filename.lower().endswith(".json")
                ]
                for info in json_infos:
                    if (info.flag_bits & 0x1) or info.compress_type == 99:
                        logger.warning(
                            "Huawei ZIP '%s' is password-encrypted (WinZip AES / ZipCrypto). "
                            "Extract it with WinRAR/7-Zip and pass the extracted folder to "
                            "`--import-huawei-zip <folder>`.",
                            path.name,
                        )
                        stats.encrypted_skipped = True
                        stats.errors_skipped += 1
                        return [], stats
                    if info.file_size > MAX_JSON_MEMBER_BYTES:
                        logger.warning(
                            "Skipping oversized JSON member '%s' (%d bytes) inside '%s'.",
                            info.filename,
                            info.file_size,
                            path.name,
                        )
                        stats.errors_skipped += 1
                        continue
                    try:
                        raw_bytes = zf.read(info)
                    except (RuntimeError, NotImplementedError, zipfile.BadZipFile) as exc:
                        logger.warning(
                            "Skipping encrypted/unreadable ZIP member '%s' in '%s': %s",
                            info.filename,
                            path.name,
                            exc,
                        )
                        stats.errors_skipped += 1
                        continue
                    _ingest_json_bytes(raw_bytes, info.filename, acc, stats)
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
            _ingest_json_bytes(json_file.read_bytes(), str(json_file.name), acc, stats)
    else:
        raise ValueError(f"Unsupported Huawei export path: {path}")

    records, metrics_seen = _finalize_records(acc)
    stats.days_imported = len(records)
    stats.metrics_found = metrics_seen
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
                "Leaving unreadable/encrypted archive '%s' in inbox for inspection.", zip_path.name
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
