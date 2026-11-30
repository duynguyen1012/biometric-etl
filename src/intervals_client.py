"""Intervals.icu REST API client with multi-sport ingestion, retry, and multi-tier fallbacks."""

from __future__ import annotations

import gzip
import io
import logging
import random
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import httpx

from src.config import Settings
from src.models import ActivityRecord, Wellness

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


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
    """Transparently decompress GZIP or ZIP archives wrapping a .fit binary."""
    if not raw_bytes:
        return b""
    if raw_bytes[:2] == b"\x1f\x8b":
        return gzip.decompress(raw_bytes)
    if raw_bytes[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            fit_names = [n for n in zf.namelist() if n.lower().endswith(".fit")]
            target = fit_names[0] if fit_names else zf.namelist()[0]
            return zf.read(target)
    return raw_bytes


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
                if response.status_code in RETRYABLE_STATUS_CODES:
                    if attempt < self.max_retries:
                        retry_after = response.headers.get("Retry-After")
                        delay = (
                            float(retry_after)
                            if retry_after and retry_after.isdigit()
                            else (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
                        )
                        logger.warning(
                            "Intervals API returned %d on %s (attempt %d/%d). Retrying in %.2fs...",
                            response.status_code,
                            url,
                            attempt + 1,
                            self.max_retries + 1,
                            delay,
                        )
                        self._sleep(delay)
                        continue
                if response.status_code >= 400:
                    snippet = response.text[:300] if response.text else ""
                    raise IntervalsAPIError(
                        f"Intervals.icu HTTP {response.status_code} for {url}: {snippet}"
                    )
                return response
            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
            ) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
                    logger.warning(
                        "Transient network error '%s' on %s (attempt %d/%d). Retrying in %.2fs...",
                        exc,
                        url,
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise IntervalsAPIError(
                    f"Exhausted {self.max_retries + 1} attempts calling {url}: {exc}"
                ) from exc

        raise IntervalsAPIError(f"Request failed for {url}: {last_exc}")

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
            raw_date = item.get("id") or item.get("date")
            if not raw_date:
                continue

            rhr_bpm = self._positive_float(item.get("restingHR"))
            sleep_score = self._positive_float(item.get("sleepScore"))
            raw_sq = self._positive_int(item.get("sleepQuality"))
            sleep_quality = raw_sq if raw_sq is not None and 1 <= raw_sq <= 4 else None

            steps = self._positive_int(item.get("steps"), allow_zero=False)
            vo2max = self._positive_float(item.get("vo2max"))
            weight_kg = self._positive_float(item.get("weight"))
            ctl = self._nullable_float(item.get("ctl"), non_negative=True)
            atl = self._nullable_float(item.get("atl"), non_negative=True)
            ramp_rate = self._nullable_float(item.get("rampRate"), non_negative=False)

            hrv_ms = self._positive_float(item.get("hrv") or item.get("hrvRMSSD"))
            spo2_pct = self._positive_float(item.get("spO2") or item.get("spo2"))

            sleep_total_min = self._extract_minutes(
                item,
                sec_keys=("sleepSecs", "sleep_secs"),
                min_keys=("sleepMins", "sleep_total_min"),
            )
            sleep_n3_min = self._extract_minutes(
                item,
                sec_keys=("deepSleepSecs", "n3SleepSecs", "deep_sleep_secs", "sleepDeepSecs"),
                min_keys=("deepSleepMins", "n3SleepMins", "sleepDeepMins", "sleep_n3_min"),
            )
            sleep_rem_min = self._extract_minutes(
                item,
                sec_keys=("remSleepSecs", "rem_sleep_secs", "sleepRemSecs"),
                min_keys=("remSleepMins", "sleepRemMins", "sleep_rem_min"),
            )
            sleep_light_min = self._extract_minutes(
                item,
                sec_keys=("lightSleepSecs", "light_sleep_secs", "sleepLightSecs"),
                min_keys=("lightSleepMins", "sleepLightMins", "sleep_light_min"),
            )

            if all(
                v is None
                for v in (
                    rhr_bpm,
                    sleep_total_min,
                    sleep_score,
                    hrv_ms,
                    spo2_pct,
                    steps,
                    ctl,
                    atl,
                )
            ):
                continue

            records.append(
                Wellness(
                    date=date.fromisoformat(str(raw_date)[:10]),
                    rhr_bpm=rhr_bpm,
                    sleep_total_min=sleep_total_min,
                    sleep_score=sleep_score if sleep_score and sleep_score <= 100 else None,
                    sleep_quality=sleep_quality,
                    steps=steps,
                    vo2max=vo2max if vo2max and 10 <= vo2max <= 100 else None,
                    weight_kg=weight_kg if weight_kg and 20 <= weight_kg <= 250 else None,
                    ctl=ctl,
                    atl=atl,
                    ramp_rate=ramp_rate,
                    hrv_ms=hrv_ms,
                    sleep_n3_min=sleep_n3_min,
                    sleep_rem_min=sleep_rem_min,
                    sleep_light_min=sleep_light_min,
                    spo2_pct=spo2_pct if spo2_pct and 50 <= spo2_pct <= 100 else None,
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

        start_raw = str(
            act.get("start_date_local")
            or act.get("start_date")
            or datetime.now().isoformat()
        )
        start_dt = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
        moving_sec = float(act.get("moving_time") or act.get("elapsed_time") or 0.0)
        distance_m = self._positive_float(act.get("distance"))
        calories = self._positive_float(act.get("calories") or act.get("kcal"))
        avg_hr = self._positive_float(act.get("average_heartrate"))
        max_hr = self._positive_float(act.get("max_heartrate"))
        load = self._nullable_float(act.get("icu_training_load"), non_negative=True)
        trimp = self._positive_float(act.get("trimp"))
        hr_zone_sec = self.normalize_hr_zone_times(act.get("icu_hr_zone_times"))

        return ActivityRecord(
            activity_id=str(raw_id),
            start_date_local=start_dt,
            activity_date=start_dt.date(),
            type=act_type,
            name=str(act.get("name") or act_type),
            moving_time_sec=round(max(0.0, moving_sec), 2),
            distance_m=distance_m,
            calories=calories,
            avg_hr=avg_hr,
            max_hr=max_hr,
            icu_training_load=load,
            trimp=trimp,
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
        start_raw = str(
            activity.get("start_date_local")
            or activity.get("start_date")
            or datetime.now().isoformat()
        )
        start_time = datetime.fromisoformat(start_raw.replace("Z", "+00:00"))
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
