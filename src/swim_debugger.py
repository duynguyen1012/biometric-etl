"""Swim Debug Engine: Parse Huawei Watch .fit files, filter phantom laps, recalculate true metrics."""

from __future__ import annotations

import io
import logging
import statistics
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import fitdecode

from src.intervals_client import SwimActivityPayload, decompress_fit_payload
from src.models import CleanedSwimSession, RawSwimLap, format_pace_mmss

logger = logging.getLogger(__name__)

GLIDE_STROKES = frozenset({"breaststroke", "backstroke"})


@dataclass(frozen=True)
class SwimDebugConfig:
    """Configurable physical and statistical thresholds for 25m phantom lap detection."""

    default_pool_length_m: float = 25.0
    min_lap_duration_sec: float = 12.5
    max_lap_duration_sec: float = 120.0
    min_strokes_per_25m: int = 5
    min_glide_strokes_per_25m: int = 3
    extreme_outlier_duration_ratio: float = 0.50
    split_pair_duration_ratio: float = 0.58
    split_partner_duration_ratio: float = 0.72
    split_pair_combined_max_ratio: float = 1.35
    outlier_strokes_ratio: float = 0.60


@dataclass
class ParsedFitSwimData:
    """Intermediate representation extracted from a .fit binary."""

    pool_length_m: float
    start_time: datetime | None
    raw_distance_m: float | None
    raw_moving_time_sec: float | None
    avg_hr_bpm: float | None
    max_hr_bpm: float | None
    laps: list[RawSwimLap]
    notes: list[str]


class SwimDebugger:
    """Domain engine for parsing pool swim .fit files and eliminating sensor phantom laps."""

    def __init__(self, config: SwimDebugConfig | None = None) -> None:
        self.config = config or SwimDebugConfig()

    @staticmethod
    def _get_field(frame: fitdecode.FitDataMessage, name: str, default: Any = None) -> Any:
        try:
            val = frame.get_value(name, fallback=default)
            return default if val is None else val
        except KeyError:
            return default

    def _min_strokes_for_style(self, stroke_type: str) -> int:
        """Glide strokes (breaststroke/backstroke) legitimately cover 25m in 3-4 cycles."""
        if stroke_type.lower().strip() in GLIDE_STROKES:
            return self.config.min_glide_strokes_per_25m
        return self.config.min_strokes_per_25m

    def parse_fit_bytes(self, fit_bytes: bytes) -> ParsedFitSwimData:
        """Parse ANT+ .FIT binary stream into pool metadata and 25m RawSwimLap items."""
        raw_data = decompress_fit_payload(fit_bytes)
        if not raw_data:
            raise ValueError("Empty .fit payload provided to SwimDebugger.parse_fit_bytes")

        pool_length_m: float = self.config.default_pool_length_m
        session_start_time: datetime | None = None
        session_distance_m: float | None = None
        session_timer_sec: float | None = None
        avg_hr_bpm: float | None = None
        max_hr_bpm: float | None = None

        length_frames: list[fitdecode.FitDataMessage] = []
        lap_frames: list[fitdecode.FitDataMessage] = []
        record_hrs: list[float] = []
        notes: list[str] = []

        with fitdecode.FitReader(
            io.BytesIO(raw_data),
            check_crc=fitdecode.CrcCheck.WARN,
        ) as reader:
            for frame in reader:
                if not isinstance(frame, fitdecode.FitDataMessage):
                    continue

                if frame.name == "session":
                    raw_pool = self._get_field(frame, "pool_length")
                    pool_unit = self._get_field(frame, "pool_length_unit")
                    if raw_pool and float(raw_pool) > 0:
                        pl = float(raw_pool)
                        if str(pool_unit).lower() in ("statute", "1"):
                            pl = round(pl * 0.9144, 2)
                        pool_length_m = pl

                    st = self._get_field(frame, "start_time")
                    if isinstance(st, datetime):
                        session_start_time = st

                    dist = self._get_field(frame, "total_distance")
                    if dist is not None and float(dist) >= 0:
                        session_distance_m = float(dist)

                    timer = self._get_field(frame, "total_timer_time") or self._get_field(
                        frame, "total_elapsed_time"
                    )
                    if timer is not None and float(timer) >= 0:
                        session_timer_sec = float(timer)

                    ahr = self._get_field(frame, "avg_heart_rate")
                    if ahr and float(ahr) > 0:
                        avg_hr_bpm = float(ahr)

                    mhr = self._get_field(frame, "max_heart_rate")
                    if mhr and float(mhr) > 0:
                        max_hr_bpm = float(mhr)

                elif frame.name == "length":
                    length_frames.append(frame)

                elif frame.name == "lap":
                    lap_frames.append(frame)

                elif frame.name == "record":
                    hr = self._get_field(frame, "heart_rate")
                    if hr and float(hr) > 0:
                        record_hrs.append(float(hr))

        if avg_hr_bpm is None and record_hrs:
            avg_hr_bpm = round(statistics.mean(record_hrs), 1)
        if max_hr_bpm is None and record_hrs:
            max_hr_bpm = round(max(record_hrs), 1)

        laps: list[RawSwimLap] = []
        if length_frames:
            for idx, lf in enumerate(length_frames, start=1):
                raw_ltype = self._get_field(lf, "length_type", "active")
                is_active = str(raw_ltype).lower() in ("active", "1")
                dur = float(
                    self._get_field(lf, "total_timer_time")
                    or self._get_field(lf, "total_elapsed_time")
                    or 0.0
                )
                raw_strokes = self._get_field(lf, "total_strokes")
                strokes = int(raw_strokes) if raw_strokes is not None else None
                stroke_type = str(self._get_field(lf, "swim_stroke", "freestyle")).lower()
                cadence = self._get_field(lf, "avg_swimming_cadence")
                st = self._get_field(lf, "start_time")

                laps.append(
                    RawSwimLap(
                        lap_index=idx,
                        start_time=st if isinstance(st, datetime) else None,
                        is_active=is_active,
                        distance_m=pool_length_m if is_active else 0.0,
                        duration_sec=round(dur, 2),
                        strokes=strokes,
                        stroke_type=stroke_type,
                        avg_cadence_spm=float(cadence) if cadence is not None else None,
                    )
                )
        elif lap_frames:
            notes.append(
                "FIT file thiếu bản ghi 'length'; đã trích xuất từ bản ghi 'lap'."
            )
            laps = self._extract_laps_from_fit_lap_messages(lap_frames, pool_length_m, notes)

        # Huawei's FIT 'session.total_timer_time' often includes post-swim pause before saving;
        # prefer the exact sum of active length timer durations when available.
        active_laps_sum_sec = round(
            sum(lap.duration_sec for lap in laps if lap.is_active and lap.distance_m > 0), 2
        )
        effective_raw_timer = (
            active_laps_sum_sec if active_laps_sum_sec > 0 else session_timer_sec
        )

        return ParsedFitSwimData(
            pool_length_m=pool_length_m,
            start_time=session_start_time,
            raw_distance_m=session_distance_m,
            raw_moving_time_sec=effective_raw_timer,
            avg_hr_bpm=avg_hr_bpm,
            max_hr_bpm=max_hr_bpm,
            laps=laps,
            notes=notes,
        )

    def _extract_laps_from_fit_lap_messages(
        self,
        lap_frames: list[fitdecode.FitDataMessage],
        pool_length_m: float,
        notes: list[str],
    ) -> list[RawSwimLap]:
        """Fallback converter when wearable exports 25m/multi-25m segments as FIT 'lap' records."""
        extracted: list[RawSwimLap] = []
        seq_idx = 1
        for lf in lap_frames:
            dist = float(self._get_field(lf, "total_distance") or 0.0)
            dur = float(
                self._get_field(lf, "total_timer_time")
                or self._get_field(lf, "total_elapsed_time")
                or 0.0
            )
            intensity = str(self._get_field(lf, "intensity", "active")).lower()
            is_rest = dist <= 0.0 or intensity in ("rest", "recovery", "1")
            raw_strokes = self._get_field(lf, "total_strokes")
            if raw_strokes is None:
                raw_strokes = self._get_field(lf, "total_cycles")
            strokes = int(raw_strokes) if raw_strokes is not None else None
            stroke_type = str(self._get_field(lf, "swim_stroke", "freestyle")).lower()
            cadence = self._get_field(lf, "avg_swimming_cadence") or self._get_field(
                lf, "avg_cadence"
            )
            hr = self._get_field(lf, "avg_heart_rate")
            st = self._get_field(lf, "start_time")

            if is_rest:
                extracted.append(
                    RawSwimLap(
                        lap_index=seq_idx,
                        start_time=st if isinstance(st, datetime) else None,
                        is_active=False,
                        distance_m=0.0,
                        duration_sec=round(dur, 2),
                        strokes=0,
                        stroke_type="rest",
                    )
                )
                seq_idx += 1
                continue

            num_lengths = max(1, int(round(dist / pool_length_m)))
            if num_lengths > 1:
                notes.append(
                    f"Chuẩn hóa 1 lap gộp {dist:.0f}m thành {num_lengths} vòng {pool_length_m:.0f}m."
                )
            per_dur = round(dur / num_lengths, 2)
            per_strokes = (
                int(round(strokes / num_lengths)) if strokes is not None else None
            )
            for _ in range(num_lengths):
                extracted.append(
                    RawSwimLap(
                        lap_index=seq_idx,
                        start_time=st if isinstance(st, datetime) else None,
                        is_active=True,
                        distance_m=pool_length_m,
                        duration_sec=per_dur,
                        strokes=per_strokes,
                        stroke_type=stroke_type,
                        avg_cadence_spm=float(cadence) if cadence is not None else None,
                        avg_hr_bpm=float(hr) if hr is not None else None,
                    )
                )
                seq_idx += 1

        return extracted

    def _laps_from_api_intervals(
        self,
        intervals: list[dict[str, Any]],
        pool_length_m: float,
        notes: list[str],
    ) -> list[RawSwimLap]:
        """Convert Intervals.icu JSON interval summaries into normalized 25m RawSwimLap items."""
        laps: list[RawSwimLap] = []
        seq_idx = 1
        for iv in intervals:
            iv_type = str(iv.get("type") or "WORK").upper()
            dist = float(iv.get("distance") or 0.0)
            dur = float(iv.get("moving_time") or iv.get("elapsed_time") or 0.0)
            if dist <= 0 or dur <= 0 or iv_type == "RECOVERY":
                laps.append(
                    RawSwimLap(
                        lap_index=seq_idx,
                        is_active=False,
                        distance_m=0.0,
                        duration_sec=round(max(dur, 0.0), 2),
                        stroke_type="rest",
                    )
                )
                seq_idx += 1
                continue

            num_lengths = max(1, int(round(dist / pool_length_m)))
            total_strokes = iv.get("total_strokes") or iv.get("strokes")
            per_strokes = (
                int(round(float(total_strokes) / num_lengths))
                if total_strokes is not None
                else None
            )
            hr = iv.get("average_heartrate")
            cad = iv.get("average_cadence")
            for _ in range(num_lengths):
                laps.append(
                    RawSwimLap(
                        lap_index=seq_idx,
                        is_active=True,
                        distance_m=pool_length_m,
                        duration_sec=round(dur / num_lengths, 2),
                        strokes=per_strokes,
                        stroke_type="unknown",
                        avg_cadence_spm=float(cad) if cad else None,
                        avg_hr_bpm=float(hr) if hr else None,
                    )
                )
                seq_idx += 1

        if laps:
            notes.append("Sử dụng dữ liệu intervals JSON dự phòng do không có file .fit gốc.")
        return laps

    def evaluate_laps(self, laps: list[RawSwimLap]) -> list[RawSwimLap]:
        """Detect phantom laps via stroke-aware physical bounds + split-pair & median outlier rules."""
        evaluated = [lap.model_copy(deep=True) for lap in laps]

        # Pass 1: Hard physical biomechanics thresholds (normalized per 25m)
        candidates: list[RawSwimLap] = []
        for lap in evaluated:
            if not lap.is_active or lap.distance_m <= 0:
                lap.is_phantom = False
                lap.anomaly_reason = None
                continue

            scale_25m = lap.distance_m / 25.0
            eff_dur = lap.duration_sec / scale_25m
            eff_strokes = (lap.strokes / scale_25m) if lap.strokes is not None else None
            min_req_strokes = self._min_strokes_for_style(lap.stroke_type)

            if eff_dur < self.config.min_lap_duration_sec:
                lap.is_phantom = True
                lap.anomaly_reason = (
                    f"DURATION_TOO_SHORT ({lap.duration_sec:.1f}s < "
                    f"{self.config.min_lap_duration_sec:.1f}s/25m)"
                )
            elif eff_strokes is not None and eff_strokes < min_req_strokes:
                lap.is_phantom = True
                lap.anomaly_reason = (
                    f"STROKES_TOO_LOW ({lap.strokes} strokes < "
                    f"{min_req_strokes}/25m [{lap.stroke_type}])"
                )
            elif eff_dur > self.config.max_lap_duration_sec and (
                eff_strokes is not None and eff_strokes < min_req_strokes * 1.4
            ):
                # Only treat >120s as phantom idle drift when stroke count is also near-minimal;
                # Huawei Watch Fit 5 bundles wall rest into valid laps that have normal stroke counts.
                lap.is_phantom = True
                lap.anomaly_reason = (
                    f"UNPAUSED_WALL_GLITCH ({lap.duration_sec:.1f}s idle drift)"
                )
            else:
                candidates.append(lap)

        # Pass 2: Session-adaptive statistical outlier & split-lap pair detection
        if len(candidates) >= 4:
            # Exclude wall-rest-inflated laps (>65s/25m) when estimating true swimming pace median
            pure_swim_durs = [
                c.duration_sec / (c.distance_m / 25.0)
                for c in candidates
                if (c.duration_sec / (c.distance_m / 25.0)) <= 65.0
            ]
            if len(pure_swim_durs) >= 4:
                median_dur_25m = statistics.median(pure_swim_durs)
            else:
                median_dur_25m = min(
                    45.0,
                    statistics.median(
                        c.duration_sec / (c.distance_m / 25.0) for c in candidates
                    ),
                )

            candidate_strokes = [
                c.strokes / (c.distance_m / 25.0)
                for c in candidates
                if c.strokes is not None
                and (c.duration_sec / (c.distance_m / 25.0)) <= 65.0
            ]
            median_strokes_25m = (
                statistics.median(candidate_strokes)
                if len(candidate_strokes) >= 4
                else None
            )

            # Sub-pass 2A: Mid-pool split-lap pair detection & merge
            # When 1 real 25m lap is split into two consecutive short halves (e.g. #24: 16s/4strk + #25: 20s/4strk),
            # mark the first half as phantom and MERGE its duration & strokes into the second half so total
            # real swimming time and total strokes remain 100% intact while reducing lap count by 1.
            active_seq = [lap for lap in evaluated if lap.is_active and lap.distance_m > 0]
            idx = 0
            while idx < len(active_seq) - 1:
                first = active_seq[idx]
                second = active_seq[idx + 1]
                if first.is_phantom or second.is_phantom:
                    idx += 1
                    continue

                eff_first = first.duration_sec / (first.distance_m / 25.0)
                eff_second = second.duration_sec / (second.distance_m / 25.0)

                if (
                    min(eff_first, eff_second) < median_dur_25m * self.config.split_pair_duration_ratio
                    and max(eff_first, eff_second) < median_dur_25m * self.config.split_partner_duration_ratio
                    and (eff_first + eff_second) <= median_dur_25m * self.config.split_pair_combined_max_ratio
                ):
                    orig_dur = first.duration_sec
                    orig_strokes = first.strokes
                    merged_dur = round(second.duration_sec + orig_dur, 2)
                    merged_strokes = (
                        (second.strokes or 0) + (orig_strokes or 0)
                        if (second.strokes is not None or orig_strokes is not None)
                        else None
                    )

                    second.duration_sec = merged_dur
                    second.strokes = merged_strokes
                    if first.start_time is not None:
                        second.start_time = first.start_time

                    first.is_phantom = True
                    first.anomaly_reason = (
                        f"MID_POOL_SPLIT_PAIR (đã gộp {orig_dur:.0f}s & "
                        f"{orig_strokes if orig_strokes is not None else 0} strk vào vòng "
                        f"#{second.lap_index} → {merged_dur:.0f}s, "
                        f"{merged_strokes if merged_strokes is not None else '—'} strk)"
                    )
                    # Advance past the merged pair so `second` is not paired again
                    idx += 2
                    continue

                idx += 1

            # Sub-pass 2B: Extreme fast single-lap split (< 50% median) & high-cadence turn anomaly
            for lap in candidates:
                if lap.is_phantom:
                    continue
                scale_25m = lap.distance_m / 25.0
                eff_dur = lap.duration_sec / scale_25m
                eff_strokes = (
                    (lap.strokes / scale_25m) if lap.strokes is not None else None
                )

                if eff_dur < median_dur_25m * self.config.extreme_outlier_duration_ratio:
                    lap.is_phantom = True
                    lap.anomaly_reason = (
                        f"PACE_SPLIT_OUTLIER ({lap.duration_sec:.1f}s vs "
                        f"median {median_dur_25m:.1f}s/25m)"
                    )
                elif (
                    median_strokes_25m is not None
                    and median_strokes_25m >= 10.0
                    and eff_strokes is not None
                    and eff_dur < median_dur_25m * 0.68
                    and eff_strokes < median_strokes_25m * self.config.outlier_strokes_ratio
                ):
                    lap.is_phantom = True
                    lap.anomaly_reason = (
                        f"MID_POOL_TURN_ANOMALY ({lap.duration_sec:.1f}s, {lap.strokes} strk "
                        f"vs median {median_dur_25m:.1f}s, {median_strokes_25m:.0f} strk)"
                    )

        return evaluated

    def clean_session(
        self,
        *,
        activity_id: str,
        name: str,
        start_time: datetime,
        laps: list[RawSwimLap],
        pool_length_m: float = 25.0,
        raw_distance_m: float | None = None,
        raw_moving_time_sec: float | None = None,
        avg_hr_bpm: float | None = None,
        max_hr_bpm: float | None = None,
        training_load: float | None = None,
        data_source: Literal["fit_file", "api_fallback", "mock"] = "fit_file",
        extra_notes: list[str] | None = None,
    ) -> CleanedSwimSession:
        """Filter phantom laps, merge split pairs, and compute true distance, pace, strokes/25m, and SWOLF."""
        raw_active_input = [lap for lap in laps if lap.is_active and lap.distance_m > 0]
        computed_raw_dist = sum(lap.distance_m for lap in raw_active_input)
        computed_raw_time = sum(lap.duration_sec for lap in raw_active_input)

        evaluated_laps = self.evaluate_laps(laps)

        active_laps = [lap for lap in evaluated_laps if lap.is_active and lap.distance_m > 0]
        rest_laps = [lap for lap in evaluated_laps if not lap.is_active or lap.distance_m <= 0]
        phantom_laps = [lap for lap in active_laps if lap.is_phantom]
        valid_laps = [lap for lap in active_laps if not lap.is_phantom]

        stroke_counts = Counter(
            lap.stroke_type for lap in valid_laps if lap.stroke_type and lap.stroke_type != "rest"
        )
        primary_stroke = stroke_counts.most_common(1)[0][0] if stroke_counts else "unknown"

        effective_raw_dist = (
            round(raw_distance_m, 2)
            if raw_distance_m is not None and raw_distance_m > 0
            else round(computed_raw_dist, 2)
        )
        effective_raw_time = (
            round(raw_moving_time_sec, 2)
            if raw_moving_time_sec is not None and raw_moving_time_sec > 0
            else round(computed_raw_time, 2)
        )

        if not evaluated_laps and effective_raw_dist > 0:
            true_distance_m = effective_raw_dist
            true_moving_time_sec = effective_raw_time
        else:
            true_distance_m = round(sum(lap.distance_m for lap in valid_laps), 2)
            true_moving_time_sec = round(sum(lap.duration_sec for lap in valid_laps), 2)

        true_pace_sec: float | None = None
        if true_distance_m > 0 and true_moving_time_sec > 0:
            true_pace_sec = round((true_moving_time_sec / true_distance_m) * 100.0, 2)

        laps_with_strokes = [lap for lap in valid_laps if lap.strokes is not None]
        true_strokes_per_25m: float | None = None
        true_swolf: float | None = None
        if laps_with_strokes:
            total_25m_units = sum(lap.distance_m / 25.0 for lap in laps_with_strokes)
            if total_25m_units > 0:
                true_strokes_per_25m = round(
                    sum(lap.strokes for lap in laps_with_strokes if lap.strokes is not None)
                    / total_25m_units,
                    1,
                )
                # Compute SWOLF on pure swimming laps (<=90s/25m) if available so unpaused wall rest
                # does not distort stroke-efficiency SWOLF
                pure_swolf_laps = [
                    lap
                    for lap in laps_with_strokes
                    if (lap.duration_sec / (lap.distance_m / 25.0)) <= 90.0
                ]
                target_swolf_laps = pure_swolf_laps if pure_swolf_laps else laps_with_strokes
                swolf_values = [
                    (lap.duration_sec / (lap.distance_m / 25.0))
                    + ((lap.strokes or 0) / (lap.distance_m / 25.0))
                    for lap in target_swolf_laps
                ]
                true_swolf = round(statistics.mean(swolf_values), 1)

        notes = list(extra_notes or [])
        if phantom_laps:
            notes.append(
                f"Phát hiện & loại bỏ {len(phantom_laps)} vòng bơi ảo "
                f"(-{sum(lap.distance_m for lap in phantom_laps):.0f}m sai số cảm biến)."
            )
        elif active_laps:
            notes.append("Không phát hiện vòng bơi ảo; cảm biến đếm vòng ổn định.")

        wall_rest_laps = [
            lap for lap in valid_laps if (lap.duration_sec / (lap.distance_m / 25.0)) > 90.0
        ]
        if wall_rest_laps:
            pure_laps = [
                lap for lap in valid_laps if (lap.duration_sec / (lap.distance_m / 25.0)) <= 90.0
            ]
            pure_pace_note = ""
            if pure_laps:
                p_dist = sum(lap.distance_m for lap in pure_laps)
                p_time = sum(lap.duration_sec for lap in pure_laps)
                if p_dist > 0:
                    pure_pace_note = (
                        f" (Pace bơi thuần không tính đứng nghỉ thành bể: "
                        f"{format_pace_mmss((p_time / p_dist) * 100.0)}/100m)"
                    )
            notes.append(
                f"Có {len(wall_rest_laps)} vòng hợp lệ ghi nhận >90s do đứng nghỉ tại thành bể không bấm Pause{pure_pace_note}."
            )

        return CleanedSwimSession(
            activity_id=activity_id,
            name=name,
            start_time=start_time,
            session_date=start_time.date(),
            pool_length_m=pool_length_m,
            primary_stroke=primary_stroke,
            data_source=data_source,
            raw_distance_m=effective_raw_dist,
            raw_moving_time_sec=effective_raw_time,
            raw_laps_count=len(active_laps),
            valid_laps_count=len(valid_laps),
            phantom_laps_count=len(phantom_laps),
            rest_laps_count=len(rest_laps),
            true_distance_m=true_distance_m,
            distance_error_m=round(effective_raw_dist - true_distance_m, 2),
            true_moving_time_sec=true_moving_time_sec,
            true_pace_per_100m_sec=true_pace_sec,
            true_pace_per_100m_str=format_pace_mmss(true_pace_sec),
            true_strokes_per_25m=true_strokes_per_25m,
            true_swolf=true_swolf,
            avg_hr_bpm=avg_hr_bpm,
            max_hr_bpm=max_hr_bpm,
            training_load=training_load,
            laps=evaluated_laps,
            phantom_laps=phantom_laps,
            debug_notes=notes,
        )

    def process_activity_payload(self, payload: SwimActivityPayload) -> CleanedSwimSession:
        """End-to-end processing of an Intervals.icu SwimActivityPayload into CleanedSwimSession."""
        notes: list[str] = []
        laps: list[RawSwimLap] = []
        pool_length_m = payload.pool_length_m
        start_time = payload.start_time
        raw_dist = payload.raw_distance_m
        raw_time = payload.raw_moving_time_sec
        avg_hr = payload.avg_hr_bpm
        max_hr = payload.max_hr_bpm
        source: Literal["fit_file", "api_fallback", "mock"] = (
            "fit_file" if payload.data_source == "fit_file" else "api_fallback"
        )

        if payload.fit_bytes:
            try:
                parsed = self.parse_fit_bytes(payload.fit_bytes)
                pool_length_m = parsed.pool_length_m or pool_length_m
                if parsed.raw_distance_m:
                    raw_dist = parsed.raw_distance_m
                # Prefer Intervals moving_time if available, else sum of active FIT length durations
                if not raw_time and parsed.raw_moving_time_sec:
                    raw_time = parsed.raw_moving_time_sec
                avg_hr = avg_hr or parsed.avg_hr_bpm
                max_hr = max_hr or parsed.max_hr_bpm
                laps = parsed.laps
                notes.extend(parsed.notes)
            except Exception as exc:
                logger.warning(
                    "FIT parsing failed for activity %s (%s); falling back to JSON intervals.",
                    payload.activity_id,
                    exc,
                )
                source = "api_fallback"
                notes.append(f"Lỗi đọc file .fit ({exc}); chuyển sang fallback API.")

        if not laps and payload.fallback_intervals:
            source = "api_fallback"
            laps = self._laps_from_api_intervals(
                payload.fallback_intervals, pool_length_m, notes
            )

        return self.clean_session(
            activity_id=payload.activity_id,
            name=payload.name,
            start_time=start_time,
            laps=laps,
            pool_length_m=pool_length_m,
            raw_distance_m=raw_dist,
            raw_moving_time_sec=raw_time,
            avg_hr_bpm=avg_hr,
            max_hr_bpm=max_hr,
            training_load=payload.training_load,
            data_source=source,
            extra_notes=notes,
        )
