"""Intervals.icu REST API client with multi-sport ingestion, retry, and multi-tier fallbacks."""

from __future__ import annotations

import gzip
import io
import logging
import random
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import httpx

from src.biometric_analyzer import get_vn_timezone
from src.config import Settings
from src.models import ActivityRecord, Wellness

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
MAX_FIT_DECOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB safety ceiling against archive bombs
MAX_RETRY_AFTER_SEC = 30.0


class IntervalsAPIError(RuntimeError):
    """Raised when Intervals.icu API returns a non-recoverable error."""


@dataclass
class SwimActivityPayload:
    """Container for fetched swim activity metadata and binary .fit or fallback intervals."""

    activity_id: str
    name: str
    start_time: datetime
    pool_length_m: float
    raw_distance_m: float
    raw_moving_time_sec: float
    avg_hr_bpm: float | None = None
    max_hr_bpm: float | None = None
    training_load: float | None = None
    fit_bytes: bytes | None = None
    fallback_intervals: list[dict[str, Any]] = field(default_factory=list)
    data_source: str = "fit_file"


def decompress_fit_payload(raw_bytes: bytes) -> bytes:
    """Transparently decompress GZIP or ZIP archives wrapping a .fit binary with corruption & size guards."""
    if not raw_bytes:
        return b""
    try:
        if raw_bytes[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes)) as gz:
                data = gz.read(MAX_FIT_DECOMPRESSED_BYTES + 1)
                if len(data) > MAX_FIT_DECOMPRESSED_BYTES:
                    logger.warning("GZIP .FIT payload exceeded %d bytes ceiling; rejecting.", MAX_FIT_DECOMPRESSED_BYTES)
                    return b""
                return data
        if raw_bytes[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                names = zf.namelist()
                if not names:
                    return b""
                fit_names = [n for n in names if n.lower().endswith(".fit")]
                target = fit_names[0] if fit_names else names[0]
                info = zf.getinfo(target)
                if info.file_size > MAX_FIT_DECOMPRESSED_BYTES:
                    logger.warning("ZIP .FIT member '%s' exceeded %d bytes ceiling; rejecting.", target, MAX_FIT_DECOMPRESSED_BYTES)
                    return b""
                return zf.read(target)
    except (gzip.BadGzipFile, zipfile.BadZipFile, zlib.error, EOFError, KeyError, IndexError, OSError) as exc:
        logger.warning("Corrupted compressed .FIT payload (%s); returning empty buffer for fallback.", exc)
        return b""
    return raw_bytes


def parse_local_vn_datetime(raw_value: Any) -> datetime:
    """Parse ISO datetime into naive local time (Asia/Ho_Chi_Minh) so sorting & evening-hour checks never mix tzinfo."""
    vn_tz = get_vn_timezone()
    if isinstance(raw_value, datetime):
        dt = raw_value
    else:
        raw_str = str(raw_value or "").strip()
        if not raw_str:
            return datetime.now(vn_tz).replace(tzinfo=None)
        try:
            dt = datetime.fromisoformat(raw_str.replace("Z", "+00:00"))
        except ValueError:
            try:
                d_only = date.fromisoformat(raw_str[:10])
                return datetime(d_only.year, d_only.month, d_only.day)
            except ValueError:
                return datetime.now(vn_tz).replace(tzinfo=None)

    if dt.tzinfo is not None:
        return dt.astimezone(vn_tz).replace(tzinfo=None)
    return dt


def is_valid_fit_header(data: bytes) -> bool:
    """Check whether byte buffer starts with a valid ANT+ .FIT header signature."""
    if len(data) < 14:
        return False
    header_size = data[0]
    if header_size not in (12, 14):
        return False
    return data[8:12] == b".FIT"


def is_pool_swim_activity(act: dict[str, Any]) -> bool:
    """Return True if raw Intervals.icu activity represents a pool swim for FIT lap debugging."""
    act_type = str(act.get("type") or "").strip()
    if act_type in {"Swim", "PoolSwim", "VirtualSwim"}:
        return True
    return "swim" in act_type.lower() and act_type != "OpenWaterSwim"


class IntervalsClient:
    """Synchronous HTTPX client for Intervals.icu Wellness & Multi-Sport Activity endpoints."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.Client | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.settings = settings
        self.athlete_id = settings.intervals_athlete_id.strip()
        self.max_retries = settings.intervals_max_retries
        self._sleep = sleep_fn
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=settings.intervals_base_url,
            auth=("API_KEY", settings.intervals_api_key.get_secret_value().strip()),
            timeout=httpx.Timeout(settings.intervals_timeout_sec),
            headers={"Accept": "application/json, application/octet-stream"},
            follow_redirects=True,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> IntervalsClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _request_with_retry(
        self,
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> httpx.Response | None:
        """Execute HTTP request with exponential backoff + jitter on transient failures."""
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.request(method, url, params=params)
                if allow_404 and response.status_code in (204, 404):
                    return None
                if response.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    retry_after = response.headers.get("Retry-After")
                    delay = self._compute_retry_delay(retry_after, attempt)
                    logger.warning(
                        "Intervals API returned %d on %s (attempt %d/%d). Retrying in %.2fs...",
                        response.status_code,
                        self._redact_url(url),
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                if response.status_code >= 400:
                    snippet = response.text[:300] if response.text else ""
                    raise IntervalsAPIError(
                        f"Intervals.icu HTTP {response.status_code} for {self._redact_url(url)}: {snippet}"
                    )
                return response
            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
            ) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = self._compute_retry_delay(None, attempt)
                    logger.warning(
                        "Transient network error '%s' on %s (attempt %d/%d). Retrying in %.2fs...",
                        exc,
                        self._redact_url(url),
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise IntervalsAPIError(
                    f"Exhausted {self.max_retries + 1} attempts calling {self._redact_url(url)}: {exc}"
                ) from exc

        raise IntervalsAPIError(f"Request failed for {self._redact_url(url)}: {last_exc}")

    def _redact_url(self, url: str) -> str:
        """Redact personal athlete ID from logged or raised endpoint paths."""
        if self.athlete_id and self.athlete_id in url:
            return url.replace(self.athlete_id, "<athlete>")
        return url

    @staticmethod
    def _compute_retry_delay(retry_after: str | None, attempt: int) -> float:
        if retry_after:
            try:
                parsed = float(retry_after.strip())
                if parsed >= 0:
                    return min(parsed, MAX_RETRY_AFTER_SEC)
            except ValueError:
                pass
        return (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)

    @staticmethod
    def _positive_float(value: Any) -> float | None:
        if value is None:
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        return round(num, 2) if num > 0 else None

    @staticmethod
    def _nullable_float(value: Any, non_negative: bool = False) -> float | None:
        if value is None:
            return None
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if non_negative and num < 0:
            return None
        return round(num, 2)

    @staticmethod
    def _positive_int(value: Any, allow_zero: bool = False) -> int | None:
        if value is None:
            return None
        try:
            num = int(round(float(value)))
        except (TypeError, ValueError):
            return None
        if allow_zero and num >= 0:
            return num
        return num if num > 0 else None

    @classmethod
    def _extract_minutes(
        cls,
        payload: dict[str, Any],
        sec_keys: tuple[str, ...],
        min_keys: tuple[str, ...],
    ) -> float | None:
        for key in sec_keys:
            val = cls._positive_float(payload.get(key))
            if val is not None:
                return round(val / 60.0, 1)
        for key in min_keys:
            val = cls._positive_float(payload.get(key))
            if val is not None:
                return round(val, 1)
        return None

    @classmethod
    def _bounded_float(
        cls,
        value: Any,
        *,
        low: float,
        high: float,
        field_name: str = "",
    ) -> float | None:
        num = cls._positive_float(value)
        if num is None:
            return None
        if low <= num <= high:
            return num
        if field_name:
            logger.warning(
                "Discarding out-of-range wearable reading %s=%.2f (expected %.1f..%.1f).",
                field_name,
                num,
                low,
                high,
            )
        return None

    def fetch_wellness(self, oldest: date, newest: date) -> list[Wellness]:
        """Fetch daily Wellness & Training Load metrics from Intervals.icu."""
        url = f"/athlete/{self.athlete_id}/wellness"
        params = {"oldest": oldest.isoformat(), "newest": newest.isoformat()}
        resp = self._request_with_retry("GET", url, params=params)
        if resp is None:
            return []

        raw_items = resp.json()
        if not isinstance(raw_items, list):
            raise IntervalsAPIError("Unexpected non-list payload from /wellness endpoint")

        records: list[Wellness] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            raw_date = item.get("id") or item.get("date")
            if not raw_date:
                continue
            try:
                parsed_date = date.fromisoformat(str(raw_date)[:10])
            except ValueError:
                logger.warning("Skipping wellness item with malformed date: %r", raw_date)
                continue

            rhr_bpm = self._bounded_float(
                item.get("restingHR"), low=25.0, high=220.0, field_name="restingHR"
            )
            sleep_score = self._bounded_float(
                item.get("sleepScore"), low=0.1, high=100.0, field_name="sleepScore"
            )
            raw_sq = self._positive_int(item.get("sleepQuality"))
            sleep_quality = raw_sq if raw_sq is not None and 1 <= raw_sq <= 4 else None

            steps = self._positive_int(item.get("steps"), allow_zero=False)
            vo2max = self._bounded_float(
                item.get("vo2max"), low=10.0, high=100.0, field_name="vo2max"
            )
            weight_kg = self._bounded_float(
                item.get("weight"), low=20.0, high=250.0, field_name="weight"
            )
            ctl = self._nullable_float(item.get("ctl"), non_negative=True)
            atl = self._nullable_float(item.get("atl"), non_negative=True)
            ramp_rate = self._nullable_float(item.get("rampRate"), non_negative=False)

            hrv_ms = self._bounded_float(
                item.get("hrv") or item.get("hrvRMSSD"),
                low=0.1,
                high=300.0,
                field_name="hrv",
            )
            spo2_pct = self._bounded_float(
                item.get("spO2") or item.get("spo2"),
                low=50.0,
                high=100.0,
                field_name="spo2",
            )
            stress_score = self._bounded_float(
                item.get("stressScore") or item.get("huaweiStress"),
                low=0.1,
                high=100.0,
                field_name="stressScore",
            )

            raw_sleep_tot = self._extract_minutes(
                item,
                sec_keys=("sleepSecs", "sleep_secs"),
                min_keys=("sleepMins", "sleep_total_min"),
            )
            sleep_total_min = (
                raw_sleep_tot
                if raw_sleep_tot is not None and 0.0 <= raw_sleep_tot <= 1440.0
                else None
            )
            raw_n3 = self._extract_minutes(
                item,
                sec_keys=("deepSleepSecs", "n3SleepSecs", "deep_sleep_secs", "sleepDeepSecs"),
                min_keys=("deepSleepMins", "n3SleepMins", "sleepDeepMins", "sleep_n3_min"),
            )
            sleep_n3_min = raw_n3 if raw_n3 is not None and 0.0 <= raw_n3 <= 1440.0 else None
            raw_rem = self._extract_minutes(
                item,
                sec_keys=("remSleepSecs", "rem_sleep_secs", "sleepRemSecs"),
                min_keys=("remSleepMins", "sleepRemMins", "sleep_rem_min"),
            )
            sleep_rem_min = raw_rem if raw_rem is not None and 0.0 <= raw_rem <= 1440.0 else None
            raw_light = self._extract_minutes(
                item,
                sec_keys=("lightSleepSecs", "light_sleep_secs", "sleepLightSecs"),
                min_keys=("lightSleepMins", "sleepLightMins", "sleep_light_min"),
            )
            sleep_light_min = (
                raw_light if raw_light is not None and 0.0 <= raw_light <= 1440.0 else None
            )

            if all(
                v is None
                for v in (
                    rhr_bpm,
                    sleep_total_min,
                    sleep_score,
                    hrv_ms,
                    spo2_pct,
                    stress_score,
                    steps,
                    ctl,
                    atl,
                )
            ):
                continue

            records.append(
                Wellness(
                    date=parsed_date,
                    rhr_bpm=rhr_bpm,
                    sleep_total_min=sleep_total_min,
                    sleep_score=sleep_score,
                    sleep_quality=sleep_quality,
                    steps=steps,
                    vo2max=vo2max,
                    weight_kg=weight_kg,
                    ctl=ctl,
                    atl=atl,
                    ramp_rate=ramp_rate,
                    hrv_ms=hrv_ms,
                    sleep_n3_min=sleep_n3_min,
                    sleep_rem_min=sleep_rem_min,
                    sleep_light_min=sleep_light_min,
                    spo2_pct=spo2_pct,
                    stress_score=stress_score,
                )
            )

        records.sort(key=lambda r: r.date)
        logger.info(
            "Fetched %d non-empty daily wellness records (%s -> %s).",
            len(records),
            oldest.isoformat(),
            newest.isoformat(),
        )
        return records

    @staticmethod
    def normalize_hr_zone_times(raw_zones: Any) -> list[int]:
        """Collapse Intervals.icu 5..7 zone seconds array into canonical 5 zones [Z1..Z5]."""
        if not isinstance(raw_zones, list) or not raw_zones:
            return []
        cleaned: list[int] = []
        for val in raw_zones:
            try:
                cleaned.append(max(0, int(round(float(val or 0)))))
            except (TypeError, ValueError):
                cleaned.append(0)
        if sum(cleaned) <= 0:
            return []
        while len(cleaned) < 5:
            cleaned.append(0)
        return [
            cleaned[0],
            cleaned[1],
            cleaned[2],
            cleaned[3],
            sum(cleaned[4:]),
        ]

    def parse_activity_record(self, act: dict[str, Any]) -> ActivityRecord | None:
        """Convert a raw Intervals.icu activity JSON object into an ActivityRecord."""
        raw_id = act.get("id")
        if not raw_id:
            return None
        act_type = str(act.get("type") or "").strip()
        if not act_type:
            return None

        start_dt = parse_local_vn_datetime(
            act.get("start_date_local") or act.get("start_date")
        )
        elapsed_sec = self._nullable_float(act.get("elapsed_time"), non_negative=True)
        moving_sec = (
            self._nullable_float(act.get("moving_time"), non_negative=True)
            or elapsed_sec
            or 0.0
        )
        distance_m = self._positive_float(act.get("distance"))
        calories = self._positive_float(act.get("calories") or act.get("kcal"))
        avg_hr = self._bounded_float(
            act.get("average_heartrate"), low=25.0, high=240.0, field_name="average_heartrate"
        )
        max_hr = self._bounded_float(
            act.get("max_heartrate"), low=25.0, high=250.0, field_name="max_heartrate"
        )
        load = self._nullable_float(act.get("icu_training_load"), non_negative=True)
        trimp = self._positive_float(act.get("trimp"))
        source = str(act.get("source") or "").strip() or None
        device_name = str(act.get("device_name") or "").strip() or None
        average_speed_mps = self._positive_float(act.get("average_speed"))
        elevation_gain_m = self._nullable_float(
            act.get("total_elevation_gain"), non_negative=True
        )
        avg_cadence = self._positive_float(act.get("average_cadence"))
        hrr_obj = act.get("icu_hrr")
        hr_recovery_bpm = (
            self._positive_int(hrr_obj.get("hrr")) if isinstance(hrr_obj, dict) else None
        )
        hr_zone_sec = self.normalize_hr_zone_times(act.get("icu_hr_zone_times"))

        # Skip empty planned/deleted shell entries that carry zero duration, distance, calories, and load
        if moving_sec <= 0 and distance_m is None and calories is None and (load is None or load <= 0):
            return None

        return ActivityRecord(
            activity_id=str(raw_id),
            start_date_local=start_dt,
            activity_date=start_dt.date(),
            type=act_type,
            name=str(act.get("name") or act_type),
            moving_time_sec=round(max(0.0, moving_sec), 2),
            elapsed_time_sec=round(max(0.0, elapsed_sec), 2) if elapsed_sec is not None else None,
            distance_m=distance_m,
            calories=calories,
            avg_hr=avg_hr,
            max_hr=max_hr,
            icu_training_load=load,
            trimp=trimp,
            source=source,
            device_name=device_name,
            average_speed_mps=average_speed_mps,
            elevation_gain_m=elevation_gain_m,
            avg_cadence=avg_cadence,
            hr_recovery_bpm=hr_recovery_bpm,
            hr_zone_sec=hr_zone_sec,
        )

    def fetch_all_activities(
        self, oldest: date, newest: date
    ) -> tuple[list[ActivityRecord], list[dict[str, Any]]]:
        """Fetch ALL multi-sport activities + return raw dicts for pool swim .fit processing."""
        url = f"/athlete/{self.athlete_id}/activities"
        params = {"oldest": oldest.isoformat(), "newest": newest.isoformat()}
        resp = self._request_with_retry("GET", url, params=params)
        if resp is None:
            return [], []

        items = resp.json()
        if not isinstance(items, list):
            raise IntervalsAPIError("Unexpected non-list payload from /activities endpoint")

        all_records: list[ActivityRecord] = []
        pool_swim_raws: list[dict[str, Any]] = []

        for item in items:
            if not isinstance(item, dict):
                continue
            parsed = self.parse_activity_record(item)
            if parsed is not None:
                all_records.append(parsed)
            if is_pool_swim_activity(item):
                pool_swim_raws.append(item)

        all_records.sort(key=lambda r: r.start_date_local)
        logger.info(
            "Fetched %d total multi-sport activities (%d pool swims) in range %s -> %s.",
            len(all_records),
            len(pool_swim_raws),
            oldest.isoformat(),
            newest.isoformat(),
        )
        return all_records, pool_swim_raws

    def fetch_swim_activities(self, oldest: date, newest: date) -> list[dict[str, Any]]:
        """Backward-compatible helper returning only raw pool swim activities."""
        _, swim_raws = self.fetch_all_activities(oldest, newest)
        return swim_raws

    def fetch_swim_payload(self, activity: dict[str, Any]) -> SwimActivityPayload:
        """Download original .fit file with 3-tier fallback (raw file -> fit-file -> JSON intervals)."""
        activity_id = str(activity["id"])
        name = str(activity.get("name") or "Pool Swim")
        start_time = parse_local_vn_datetime(
            activity.get("start_date_local") or activity.get("start_date")
        )
        pool_length_m = float(
            activity.get("pool_length") or self.settings.default_pool_length_m
        )
        raw_distance_m = float(activity.get("distance") or 0.0)
        raw_moving_time_sec = float(
            activity.get("moving_time") or activity.get("elapsed_time") or 0.0
        )
        avg_hr_bpm = self._positive_float(activity.get("average_heartrate"))
        max_hr_bpm = self._positive_float(activity.get("max_heartrate"))
        training_load = self._nullable_float(
            activity.get("icu_training_load"), non_negative=True
        )

        for endpoint_suffix in ("file", "fit-file"):
            url = f"/activity/{activity_id}/{endpoint_suffix}"
            try:
                resp = self._request_with_retry("GET", url, allow_404=True)
                if resp is not None and resp.content:
                    raw_bytes = decompress_fit_payload(resp.content)
                    if is_valid_fit_header(raw_bytes):
                        logger.info(
                            "Downloaded valid .FIT binary (%d bytes) for activity %s via /%s",
                            len(raw_bytes),
                            activity_id,
                            endpoint_suffix,
                        )
                        return SwimActivityPayload(
                            activity_id=activity_id,
                            name=name,
                            start_time=start_time,
                            pool_length_m=pool_length_m,
                            raw_distance_m=raw_distance_m,
                            raw_moving_time_sec=raw_moving_time_sec,
                            avg_hr_bpm=avg_hr_bpm,
                            max_hr_bpm=max_hr_bpm,
                            training_load=training_load,
                            fit_bytes=raw_bytes,
                            data_source="fit_file",
                        )
                    logger.warning(
                        "Payload from /%s for activity %s is not a valid .FIT binary; trying fallback.",
                        endpoint_suffix,
                        activity_id,
                    )
            except IntervalsAPIError as exc:
                logger.warning(
                    "Failed fetching /%s for activity %s (%s); trying fallback.",
                    endpoint_suffix,
                    activity_id,
                    exc,
                )

        detail_url = f"/activity/{activity_id}"
        fallback_intervals: list[dict[str, Any]] = []
        resp = self._request_with_retry(
            "GET", detail_url, params={"intervals": "true"}, allow_404=True
        )
        if resp is not None:
            detail_json = resp.json()
            if isinstance(detail_json, dict):
                raw_ivs = detail_json.get("icu_intervals") or detail_json.get("laps") or []
                if isinstance(raw_ivs, list):
                    fallback_intervals = raw_ivs

        logger.warning(
            "Using API JSON fallback (%d intervals) for swim activity %s.",
            len(fallback_intervals),
            activity_id,
        )
        return SwimActivityPayload(
            activity_id=activity_id,
            name=name,
            start_time=start_time,
            pool_length_m=pool_length_m,
            raw_distance_m=raw_distance_m,
            raw_moving_time_sec=raw_moving_time_sec,
            avg_hr_bpm=avg_hr_bpm,
            max_hr_bpm=max_hr_bpm,
            training_load=training_load,
            fit_bytes=None,
            fallback_intervals=fallback_intervals,
            data_source="api_fallback",
        )
