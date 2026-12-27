"""Biometric & Multi-Sport Analyzer: WoW, MoM, 30d rolling baselines, and readiness flagging."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Literal
from collections.abc import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.models import (
    ActivityRecord,
    AnomalyAlert,
    CleanedSwimSession,
    HIIT_MAX_VALID_Z1_SHARE_PCT,
    HIIT_MIN_VALID_AVG_HR_BPM,
    HRV_DAILY_OUTLIER_DROP_PCT,
    HRZoneDistribution,
    MetricComparison,
    MonthlyMetricComparison,
    MultiSportPeriodComparison,
    OVERLAPPING_WORKOUT_MIN_RATIO,
    OVERLAPPING_WORKOUT_MIN_SEC,
    RecoveryCorrelationSummary,
    RecoveryStatus,
    RHR_DAILY_OUTLIER_DELTA_BPM,
    STRESS_ELEVATED_SCORE,
    STRESS_LOW_RECOVERED_SCORE,
    SportGroupComparison,
    SwimPeriodSummary,
    TrainingLoadSnapshot,
    WeeklySnapshot,
    Wellness,
    WORKOUT_IDLE_ABSOLUTE_SEC,
    WORKOUT_IDLE_GAP_MIN_SEC,
    WORKOUT_IDLE_RATIO_THRESHOLD,
    compute_z1_share_pct,
    format_pace_mmss,
    is_incomplete_sleep_fragment,
    is_low_intensity_hiit_mismatch,
)

VN_TZ_NAME = "Asia/Ho_Chi_Minh"


def get_vn_timezone() -> tzinfo:
    """Return Asia/Ho_Chi_Minh timezone (UTC+7), falling back safely on Windows without tzdata."""
    try:
        return ZoneInfo(VN_TZ_NAME)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=7), name=VN_TZ_NAME)


def current_date_vn() -> date:
    """Return current calendar date in Asia/Ho_Chi_Minh (UTC+7)."""
    return datetime.now(get_vn_timezone()).date()


def check_is_first_monday_of_month(target_date: date) -> bool:
    """Return True if target_date is a Monday (weekday 0) and day of month is 1..7."""
    return target_date.weekday() == 0 and 1 <= target_date.day <= 7


def _pct_change(curr: float | None, prev: float | None) -> float | None:
    if curr is None or prev is None or abs(prev) < 0.5:
        return None
    return round(((curr - prev) / abs(prev)) * 100.0, 1)


def _winsorize_iqr(values: list[float], *, fence_k: float = 2.5, min_iqr: float = 0.8) -> list[float]:
    """Clamp extreme single-day optical sensor spikes using Tukey IQR fences when n >= 10."""
    if len(values) < 10:
        return values
    q1, _med, q3 = statistics.quantiles(values, n=4)
    effective_iqr = max(q3 - q1, min_iqr)
    lower = q1 - fence_k * effective_iqr
    upper = q3 + fence_k * effective_iqr
    return [min(upper, max(lower, v)) for v in values]


class BiometricAnalyzer:
    """Computes holistic Wellness & Multi-Sport trends (WoW, MoM, 30d Baseline) and Readiness."""

    def _compare_weekly_and_baseline(
        self,
        *,
        metric_name: str,
        unit: str,
        records_curr_7d: list[Wellness],
        records_prev_7d: list[Wellness],
        records_30d: list[Wellness],
        extractor: Callable[[Wellness], float | int | None],
        polarity: Literal["higher_better", "lower_better", "neutral"],
        robust_baseline: bool = False,
        exclude_single_day_outlier_delta: float | None = None,
    ) -> MetricComparison:
        vals_7d = [float(v) for r in records_curr_7d if (v := extractor(r)) is not None]
        vals_prev_7d = [float(v) for r in records_prev_7d if (v := extractor(r)) is not None]
        vals_30d = [float(v) for r in records_30d if (v := extractor(r)) is not None]
        baseline_pool = _winsorize_iqr(vals_30d) if robust_baseline else vals_30d

        avg_30d = round(statistics.mean(baseline_pool), 2) if baseline_pool else None

        if (
            exclude_single_day_outlier_delta is not None
            and avg_30d is not None
            and len(vals_7d) >= 5
        ):
            outliers = [
                v for v in vals_7d if (v - avg_30d) > exclude_single_day_outlier_delta
            ]
            if len(outliers) == 1:
                spike_val = outliers[0]
                removed = False
                cleaned_7d: list[float] = []
                for v in vals_7d:
                    if not removed and v == spike_val:
                        removed = True
                        continue
                    cleaned_7d.append(v)
                vals_7d = cleaned_7d

        avg_7d = round(statistics.mean(vals_7d), 2) if vals_7d else None
        avg_prev_7d = round(statistics.mean(vals_prev_7d), 2) if vals_prev_7d else None

        std_30d: float | None = None
        if len(baseline_pool) >= 2:
            std_30d = round(statistics.stdev(baseline_pool), 2)
        elif len(baseline_pool) == 1:
            std_30d = 0.0

        wow_delta_abs: float | None = None
        wow_delta_pct: float | None = None
        if avg_7d is not None and avg_prev_7d is not None:
            wow_delta_abs = round(avg_7d - avg_prev_7d, 2)
            wow_delta_pct = _pct_change(avg_7d, avg_prev_7d)

        delta_abs: float | None = None
        delta_pct: float | None = None
        z_score: float | None = None
        if avg_7d is not None and avg_30d is not None:
            delta_abs = round(avg_7d - avg_30d, 2)
            delta_pct = _pct_change(avg_7d, avg_30d)
            if std_30d is not None and std_30d > 0:
                z_score = round((avg_7d - avg_30d) / std_30d, 2)

        interpretation = self._interpret_delta(delta_abs, delta_pct, z_score, polarity)
        return MetricComparison(
            metric_name=metric_name,
            unit=unit,
            avg_7d=avg_7d,
            avg_prev_7d=avg_prev_7d,
            wow_delta_abs=wow_delta_abs,
            wow_delta_pct=wow_delta_pct,
            avg_30d=avg_30d,
            std_30d=std_30d,
            delta_abs=delta_abs,
            delta_pct=delta_pct,
            z_score=z_score,
            days_7d=len(vals_7d),
            days_prev_7d=len(vals_prev_7d),
            days_30d=len(vals_30d),
            interpretation=interpretation,
        )

    def _compare_monthly_metric(
        self,
        *,
        metric_name: str,
        unit: str,
        records_curr: list[Wellness],
        records_prev: list[Wellness],
        extractor: Callable[[Wellness], float | int | None],
        polarity: Literal["higher_better", "lower_better", "neutral"],
    ) -> MonthlyMetricComparison:
        vals_curr = [float(v) for r in records_curr if (v := extractor(r)) is not None]
        vals_prev = [float(v) for r in records_prev if (v := extractor(r)) is not None]

        avg_curr = round(statistics.mean(vals_curr), 2) if vals_curr else None
        avg_prev = round(statistics.mean(vals_prev), 2) if vals_prev else None

        delta_abs: float | None = None
        delta_pct: float | None = None
        if avg_curr is not None and avg_prev is not None:
            delta_abs = round(avg_curr - avg_prev, 2)
            delta_pct = _pct_change(avg_curr, avg_prev)

        interpretation = self._interpret_delta(delta_abs, delta_pct, None, polarity)
        return MonthlyMetricComparison(
            metric_name=metric_name,
            unit=unit,
            avg_curr_month=avg_curr,
            avg_prev_month=avg_prev,
            mom_delta_abs=delta_abs,
            mom_delta_pct=delta_pct,
            days_curr=len(vals_curr),
            days_prev=len(vals_prev),
            interpretation=interpretation,
        )

    @staticmethod
    def _interpret_delta(
        delta_abs: float | None,
        delta_pct: float | None,
        z_score: float | None,
        polarity: Literal["higher_better", "lower_better", "neutral"],
    ) -> str:
        if delta_abs is None:
            return "Chưa đủ dữ liệu"

        pct_mag = abs(delta_pct) if delta_pct is not None else 0.0

        if polarity == "neutral":
            if pct_mag >= 15.0 or (z_score is not None and z_score >= 0.8):
                return (
                    "Tăng cao hơn kỳ đối chiếu"
                    if delta_abs > 0
                    else "Giảm nhẹ so với kỳ đối chiếu"
                )
            return "Duy trì ổn định"

        if pct_mag < 3.0 or (pct_mag < 4.5 and (z_score is None or abs(z_score) < 0.85)):
            return "Ổn định quanh nền chuẩn"

        is_favorable = (
            delta_abs > 0 if polarity == "higher_better" else delta_abs < 0
        )
        if is_favorable:
            if pct_mag >= 8.0 or (z_score is not None and abs(z_score) >= 1.0):
                return "Cải thiện rõ rệt"
            return "Xu hướng tích cực nhẹ"

        if pct_mag >= 12.0 or (z_score is not None and abs(z_score) >= 1.2):
            return "Biến động bất lợi rõ (cần lưu ý)"
        return "Lệch nhẹ theo hướng bất lợi"

    @staticmethod
    def summarize_swim_period(sessions: list[CleanedSwimSession]) -> SwimPeriodSummary:
        """Aggregate cleaned swim sessions over a window using distance-weighted pace."""
        if not sessions:
            return SwimPeriodSummary()

        raw_dist = round(sum(s.raw_distance_m for s in sessions), 2)
        true_dist = round(sum(s.true_distance_m for s in sessions), 2)
        phantom_dist = round(
            sum(max(0.0, s.raw_distance_m - s.true_distance_m) for s in sessions), 2
        )
        phantom_laps = sum(s.phantom_laps_count for s in sessions)
        moving_time = round(sum(s.true_moving_time_sec for s in sessions), 2)
        total_load = round(sum(s.training_load or 0.0 for s in sessions), 1)

        avg_pace_sec: float | None = None
        if true_dist > 0 and moving_time > 0:
            avg_pace_sec = round((moving_time / true_dist) * 100.0, 2)

        stroke_sessions = [
            s for s in sessions if s.true_strokes_per_25m is not None and s.true_distance_m > 0
        ]
        avg_strokes: float | None = None
        if stroke_sessions:
            total_w = sum(s.true_distance_m for s in stroke_sessions)
            avg_strokes = round(
                sum((s.true_strokes_per_25m or 0.0) * s.true_distance_m for s in stroke_sessions)
                / total_w,
                1,
            )

        swolf_sessions = [
            s for s in sessions if s.true_swolf is not None and s.true_distance_m > 0
        ]
        avg_swolf: float | None = None
        if swolf_sessions:
            total_w = sum(s.true_distance_m for s in swolf_sessions)
            avg_swolf = round(
                sum((s.true_swolf or 0.0) * s.true_distance_m for s in swolf_sessions)
                / total_w,
                1,
            )

        return SwimPeriodSummary(
            sessions_count=len(sessions),
            raw_total_distance_m=raw_dist,
            true_total_distance_m=true_dist,
            phantom_distance_removed_m=phantom_dist,
            phantom_laps_removed=phantom_laps,
            total_moving_time_sec=moving_time,
            avg_true_pace_per_100m_sec=avg_pace_sec,
            avg_true_pace_per_100m_str=format_pace_mmss(avg_pace_sec),
            avg_true_strokes_per_25m=avg_strokes,
            avg_true_swolf=avg_swolf,
            total_training_load=total_load,
        )

    @staticmethod
    def detect_anomalies(
        wellness_7d: list[Wellness],
        activities_7d: list[ActivityRecord],
        baselines: dict[str, MetricComparison],
    ) -> tuple[list[str], list[AnomalyAlert]]:
        """Detect low-HR HIIT mode mismatches, excessive pause/idle gaps, and RHR > +8 bpm spikes."""
        alerts: list[AnomalyAlert] = []
        flags: list[str] = []

        rhr_comp = baselines.get("rhr_bpm")
        rhr_30d = rhr_comp.avg_30d if rhr_comp is not None else None
        hrv_comp = baselines.get("hrv_ms")
        hrv_30d = hrv_comp.avg_30d if hrv_comp is not None else None
        hrv_std_30d = hrv_comp.std_30d if hrv_comp is not None else None
        for w in sorted(wellness_7d, key=lambda x: x.date):
            if rhr_30d is not None and w.rhr_bpm is not None:
                delta = round(w.rhr_bpm - rhr_30d, 1)
                if delta > RHR_DAILY_OUTLIER_DELTA_BPM:
                    if "RHR_DAILY_OUTLIER_SPIKE" not in flags:
                        flags.append("RHR_DAILY_OUTLIER_SPIKE")
                    alerts.append(
                        AnomalyAlert(
                            code="RHR_DAILY_OUTLIER_SPIKE",
                            category="biometric",
                            severity="outlier",
                            reference_id=w.date.isoformat(),
                            timestamp_label=w.date.isoformat(),
                            title=f"RHR ngoại lai {w.rhr_bpm:.0f} bpm (+{delta:.1f} bpm vs nền 30d)",
                            detail_vi=(
                                f"Ngày `{w.date.isoformat()}` ghi nhận RHR `{w.rhr_bpm:.0f} bpm`, "
                                f"vọt `+{delta:.1f} bpm` (vượt ngưỡng `+{RHR_DAILY_OUTLIER_DELTA_BPM:.0f} bpm`) "
                                f"so với nền 30 ngày (`{rhr_30d:.1f} bpm`) — nghi nhiễu cảm biến khi ngủ "
                                "hoặc phản ứng sinh lý cấp tính (thức khuya, mất nước, ốm nhẹ)."
                            ),
                        )
                    )
            if hrv_30d is not None and hrv_30d > 0 and w.hrv_ms is not None:
                drop_pct = round(((w.hrv_ms - hrv_30d) / hrv_30d) * 100.0, 1)
                z_hrv = (
                    round((w.hrv_ms - hrv_30d) / hrv_std_30d, 2)
                    if hrv_std_30d is not None and hrv_std_30d > 0
                    else None
                )
                if drop_pct <= -HRV_DAILY_OUTLIER_DROP_PCT or (
                    z_hrv is not None and z_hrv <= -1.8 and drop_pct <= -15.0
                ):
                    if "HRV_DAILY_OUTLIER_DROP" not in flags:
                        flags.append("HRV_DAILY_OUTLIER_DROP")
                    alerts.append(
                        AnomalyAlert(
                            code="HRV_DAILY_OUTLIER_DROP",
                            category="biometric",
                            severity="outlier",
                            reference_id=w.date.isoformat(),
                            timestamp_label=w.date.isoformat(),
                            title=f"HRV sụt sâu {w.hrv_ms:.1f} ms ({drop_pct:.1f}% vs nền 30d)",
                            detail_vi=(
                                f"Ngày `{w.date.isoformat()}` ghi nhận HRV `{w.hrv_ms:.1f} ms`, "
                                f"sụt `{drop_pct:.1f}%` so với nền 30 ngày (`{hrv_30d:.1f} ms`) — "
                                "cảnh báo căng thẳng hệ thần kinh tự chủ (quá tải, thiếu ngủ hoặc ốm nhẹ)."
                            ),
                        )
                    )
            if is_incomplete_sleep_fragment(w) and w.sleep_total_min is not None:
                if "SLEEP_DATA_INCOMPLETE_GLITCH" not in flags:
                    flags.append("SLEEP_DATA_INCOMPLETE_GLITCH")
                sleep_h = w.sleep_hours if w.sleep_hours is not None else round(w.sleep_total_min / 60.0, 2)
                alerts.append(
                    AnomalyAlert(
                        code="SLEEP_DATA_INCOMPLETE_GLITCH",
                        category="biometric",
                        severity="outlier",
                        reference_id=w.date.isoformat(),
                        timestamp_label=w.date.isoformat(),
                        title=f"Dữ liệu ngủ không đầy đủ ({w.sleep_total_min:.0f}p / {sleep_h:.2f}h)",
                        detail_vi=(
                            f"Ngày `{w.date.isoformat()}` chỉ ghi nhận `{w.sleep_total_min:.0f}p` "
                            f"(`{sleep_h:.2f}h`) và không có `sleepScore` — nghi đoạn ngủ trưa hoặc "
                            "tháo đồng hồ giữa đêm; đã tự động loại khỏi trung bình ngủ đêm 7d/30d để "
                            "tránh làm lệch điểm sẵn sàng."
                        ),
                    )
                )

        sorted_acts = sorted(activities_7d, key=lambda a: a.start_date_local)
        for idx, act in enumerate(sorted_acts):
            dt_label = act.start_date_local.strftime("%Y-%m-%d %H:%M")
            dur_min = max(1, round(act.moving_time_sec / 60.0))

            if act.moving_time_sec >= OVERLAPPING_WORKOUT_MIN_SEC:
                start_curr = act.start_date_local.replace(tzinfo=None)
                end_curr = start_curr + timedelta(seconds=act.moving_time_sec)
                for prev in sorted_acts[:idx]:
                    if (
                        prev.activity_id == act.activity_id
                        or prev.moving_time_sec < OVERLAPPING_WORKOUT_MIN_SEC
                    ):
                        continue
                    start_prev = prev.start_date_local.replace(tzinfo=None)
                    end_prev = start_prev + timedelta(seconds=prev.moving_time_sec)
                    if start_curr >= end_prev:
                        continue
                    overlap_sec = (min(end_curr, end_prev) - max(start_curr, start_prev)).total_seconds()
                    shorter_sec = min(act.moving_time_sec, prev.moving_time_sec)
                    if shorter_sec > 0 and (overlap_sec / shorter_sec) >= OVERLAPPING_WORKOUT_MIN_RATIO:
                        if "OVERLAPPING_DUPLICATE_WORKOUT" not in flags:
                            flags.append("OVERLAPPING_DUPLICATE_WORKOUT")
                        overlap_min = max(1, round(overlap_sec / 60.0))
                        overlap_pct = round((overlap_sec / shorter_sec) * 100.0)
                        alerts.append(
                            AnomalyAlert(
                                code="OVERLAPPING_DUPLICATE_WORKOUT",
                                category="activity",
                                severity="warning",
                                reference_id=act.activity_id,
                                timestamp_label=dt_label,
                                title=f"{act.name} trùng {overlap_min}p ({overlap_pct}%) với {prev.name}",
                                detail_vi=(
                                    f"Buổi `{act.name}` (`{dt_label}`, `{dur_min}p`) trùng `{overlap_min}p` "
                                    f"(`{overlap_pct}%`) với buổi `{prev.name}` "
                                    f"(`{prev.start_date_local.strftime('%Y-%m-%d %H:%M')}`) — nghi ghi kép "
                                    "từ hai thiết bị/ứng dụng đồng thời, có thể làm nhân đôi tải tập & calo."
                                ),
                            )
                        )
                        break

            if is_low_intensity_hiit_mismatch(
                act.type, name=act.name, avg_hr=act.avg_hr, hr_zone_sec=act.hr_zone_sec
            ):
                if "HIIT_LOW_INTENSITY_MISMATCH" not in flags:
                    flags.append("HIIT_LOW_INTENSITY_MISMATCH")
                z1_pct = compute_z1_share_pct(act.hr_zone_sec)
                reasons: list[str] = []
                if act.avg_hr is not None and act.avg_hr < HIIT_MIN_VALID_AVG_HR_BPM:
                    reasons.append(f"HR TB `{act.avg_hr:.0f} bpm` < `{HIIT_MIN_VALID_AVG_HR_BPM:.0f} bpm`")
                if z1_pct is not None and z1_pct > HIIT_MAX_VALID_Z1_SHARE_PCT:
                    reasons.append(f"`{z1_pct:.1f}%` ở vùng `Z1` (> `{HIIT_MAX_VALID_Z1_SHARE_PCT:.0f}%`)")
                alerts.append(
                    AnomalyAlert(
                        code="HIIT_LOW_INTENSITY_MISMATCH",
                        category="activity",
                        severity="warning",
                        reference_id=act.activity_id,
                        timestamp_label=dt_label,
                        title=f"{act.name} ({dur_min}p, nhãn gốc {act.type})",
                        detail_vi=(
                            f"Buổi `{act.name}` (`{dt_label}`, `{dur_min}p`, nhãn gốc `{act.type}`) có "
                            f"{' và '.join(reasons)} — nghi chọn nhầm chế độ tập trên đồng hồ hoặc quên tắt đồng hồ; "
                            "đã tự động tách sang nhóm `Tập tự do / Vận động nhẹ (Free Training)`."
                        ),
                    )
                )

            if act.elapsed_time_sec is not None and act.moving_time_sec > 0:
                idle_sec = act.elapsed_time_sec - act.moving_time_sec
                ratio = act.elapsed_time_sec / act.moving_time_sec
                if (
                    idle_sec >= WORKOUT_IDLE_GAP_MIN_SEC and ratio >= WORKOUT_IDLE_RATIO_THRESHOLD
                ) or idle_sec >= WORKOUT_IDLE_ABSOLUTE_SEC:
                    if "WORKOUT_EXCESSIVE_IDLE_TIME" not in flags:
                        flags.append("WORKOUT_EXCESSIVE_IDLE_TIME")
                    alerts.append(
                        AnomalyAlert(
                            code="WORKOUT_EXCESSIVE_IDLE_TIME",
                            category="activity",
                            severity="warning",
                            reference_id=act.activity_id,
                            timestamp_label=dt_label,
                            title=(
                                f"{act.name} (elapsed {act.elapsed_time_sec / 60.0:.0f}p "
                                f"vs moving {act.moving_time_sec / 60.0:.0f}p)"
                            ),
                            detail_vi=(
                                f"Buổi `{act.name}` (`{dt_label}`) có `elapsed_time` "
                                f"(`{act.elapsed_time_sec / 60.0:.0f}p`) chênh `+{idle_sec / 60.0:.0f}p` "
                                f"(`{ratio:.2f}x`) so với `moving_time` (`{act.moving_time_sec / 60.0:.0f}p`) "
                                "— nghi tạm dừng quá lâu hoặc quên kết thúc buổi tập trên đồng hồ."
                            ),
                        )
                    )

        return flags, alerts

    @staticmethod
    def summarize_multisport_comparison(
        curr_acts: list[ActivityRecord],
        prev_acts: list[ActivityRecord],
        cleaned_swim_map: dict[str, CleanedSwimSession] | None = None,
    ) -> MultiSportPeriodComparison:
        """Group all sports into categories and compute WoW or MoM deltas."""
        swim_map = cleaned_swim_map or {}

        def _effective_dist_m(act: ActivityRecord) -> float:
            if act.activity_id in swim_map:
                return swim_map[act.activity_id].true_distance_m
            return act.distance_m or 0.0

        curr_by_group: dict[str, list[ActivityRecord]] = defaultdict(list)
        prev_by_group: dict[str, list[ActivityRecord]] = defaultdict(list)

        for act in curr_acts:
            curr_by_group[act.sport_group].append(act)
        for act in prev_acts:
            prev_by_group[act.sport_group].append(act)

        tot_dur_c = round(sum(a.moving_time_sec for a in curr_acts) / 60.0, 1)
        tot_dur_p = round(sum(a.moving_time_sec for a in prev_acts) / 60.0, 1)
        tot_cal_c = round(sum(a.calories or 0.0 for a in curr_acts), 0)
        tot_cal_p = round(sum(a.calories or 0.0 for a in prev_acts), 0)
        tot_load_c = round(sum(a.icu_training_load or 0.0 for a in curr_acts), 1)
        tot_load_p = round(sum(a.icu_training_load or 0.0 for a in prev_acts), 1)

        all_groups = set(curr_by_group.keys()) | set(prev_by_group.keys())
        sport_rows: list[SportGroupComparison] = []

        for grp in all_groups:
            c_list = curr_by_group[grp]
            p_list = prev_by_group[grp]

            dur_c = round(sum(a.moving_time_sec for a in c_list) / 60.0, 1)
            dur_p = round(sum(a.moving_time_sec for a in p_list) / 60.0, 1)

            dist_km_c = round(sum(_effective_dist_m(a) for a in c_list) / 1000.0, 2)
            dist_km_p = round(sum(_effective_dist_m(a) for a in p_list) / 1000.0, 2)

            cal_c = round(sum(a.calories or 0.0 for a in c_list), 0)
            cal_p = round(sum(a.calories or 0.0 for a in p_list), 0)

            load_c = round(sum(a.icu_training_load or 0.0 for a in c_list), 1)
            load_p = round(sum(a.icu_training_load or 0.0 for a in p_list), 1)

            dur_share = round((dur_c / tot_dur_c) * 100.0, 1) if tot_dur_c > 0 else 0.0
            load_share = round((load_c / tot_load_c) * 100.0, 1) if tot_load_c > 0 else dur_share

            # Duration-weighted average HR and peak Max HR for current period
            hr_items = [
                (a.avg_hr, max(a.moving_time_sec, 1.0))
                for a in c_list
                if a.avg_hr is not None and a.avg_hr > 0
            ]
            avg_hr_c: float | None = None
            if hr_items:
                total_w = sum(w for _, w in hr_items)
                avg_hr_c = round(sum((hr or 0.0) * w for hr, w in hr_items) / total_w, 0)

            max_hrs = [a.max_hr for a in c_list if a.max_hr is not None and a.max_hr > 0]
            max_hr_c = round(max(max_hrs), 0) if max_hrs else None

            sport_rows.append(
                SportGroupComparison(
                    sport_group=grp,
                    sessions_curr=len(c_list),
                    sessions_prev=len(p_list),
                    duration_min_curr=dur_c,
                    duration_min_prev=dur_p,
                    duration_delta_pct=_pct_change(dur_c, dur_p),
                    duration_share_pct=dur_share,
                    distance_km_curr=dist_km_c,
                    distance_km_prev=dist_km_p,
                    calories_curr=cal_c,
                    calories_prev=cal_p,
                    calories_delta_pct=_pct_change(cal_c, cal_p),
                    load_curr=load_c,
                    load_prev=load_p,
                    load_delta_pct=_pct_change(load_c, load_p),
                    load_share_pct=load_share,
                    avg_hr_curr=avg_hr_c,
                    max_hr_curr=max_hr_c,
                )
            )

        sport_rows.sort(
            key=lambda r: (r.load_curr, r.duration_min_curr, r.load_prev, r.duration_min_prev),
            reverse=True,
        )

        return MultiSportPeriodComparison(
            sessions_curr=len(curr_acts),
            sessions_prev=len(prev_acts),
            sessions_delta=len(curr_acts) - len(prev_acts),
            active_days_curr=len({a.activity_date for a in curr_acts}),
            active_days_prev=len({a.activity_date for a in prev_acts}),
            duration_min_curr=tot_dur_c,
            duration_min_prev=tot_dur_p,
            duration_delta_pct=_pct_change(tot_dur_c, tot_dur_p),
            calories_curr=tot_cal_c,
            calories_prev=tot_cal_p,
            calories_delta_pct=_pct_change(tot_cal_c, tot_cal_p),
            load_curr=tot_load_c,
            load_prev=tot_load_p,
            load_delta_pct=_pct_change(tot_load_c, tot_load_p),
            by_sport=sport_rows,
        )

    @staticmethod
    def _extract_training_load_snapshot(
        records_30d: list[Wellness],
        acts_7d: list[ActivityRecord] | None = None,
        window_7d_start: date | None = None,
        as_of_date: date | None = None,
    ) -> TrainingLoadSnapshot:
        monotony: float | None = None
        strain: float | None = None
        max_streak = 0

        if acts_7d is not None and window_7d_start is not None and as_of_date is not None:
            daily_loads: list[float] = []
            streak = 0
            cur = window_7d_start
            load_by_day: dict[date, float] = defaultdict(float)
            for a in acts_7d:
                load_by_day[a.activity_date] += a.icu_training_load or 0.0
            while cur <= as_of_date:
                d_load = round(load_by_day[cur], 2)
                daily_loads.append(d_load)
                if d_load >= 28.0:
                    streak += 1
                    max_streak = max(max_streak, streak)
                else:
                    streak = 0
                cur += timedelta(days=1)

            total_7d_load = sum(daily_loads)
            if len(daily_loads) >= 2 and total_7d_load > 0:
                mean_l = statistics.mean(daily_loads)
                sd_l = statistics.stdev(daily_loads)
                monotony = round(mean_l / sd_l, 2) if sd_l > 0.5 else round(mean_l, 2)
                strain = round(total_7d_load * monotony, 1)

        if not records_30d:
            return TrainingLoadSnapshot(
                weekly_monotony=monotony,
                weekly_strain=strain,
                max_consecutive_hard_days=max_streak,
            )
        latest = records_30d[-1]
        latest_vo2 = next(
            (r.vo2max for r in reversed(records_30d) if r.vo2max is not None), None
        )
        latest_wt = next(
            (r.weight_kg for r in reversed(records_30d) if r.weight_kg is not None), None
        )
        return TrainingLoadSnapshot(
            latest_ctl=latest.ctl,
            latest_atl=latest.atl,
            latest_tsb=latest.tsb,
            latest_acwr=latest.acwr,
            latest_ramp_rate=latest.ramp_rate,
            latest_vo2max=latest_vo2,
            latest_weight_kg=latest_wt,
            weekly_monotony=monotony,
            weekly_strain=strain,
            max_consecutive_hard_days=max_streak,
        )

    @staticmethod
    def summarize_hr_zones(activities: list[ActivityRecord]) -> HRZoneDistribution:
        """Aggregate 5-zone HR durations [Z1..Z5] and classify 80/20 polarization."""
        totals_sec = [0, 0, 0, 0, 0]
        for act in activities:
            if len(act.hr_zone_sec) >= 5:
                for idx in range(5):
                    totals_sec[idx] += max(0, int(act.hr_zone_sec[idx]))

        tot_sec = sum(totals_sec)
        if tot_sec <= 0:
            return HRZoneDistribution()

        mins = [round(s / 60.0, 1) for s in totals_sec]
        tot_min = round(tot_sec / 60.0, 1)
        low_pct = round(((totals_sec[0] + totals_sec[1]) / tot_sec) * 100.0, 1)
        mod_pct = round(((totals_sec[2] + totals_sec[3]) / tot_sec) * 100.0, 1)
        high_pct = round((totals_sec[4] / tot_sec) * 100.0, 1)

        if low_pct >= 65.0 and high_pct <= 20.0:
            status = "POLARIZED_AEROBIC_BASE"
            note_vi = f"Phân cực tốt (nền Aerobic Z1–Z2 chiếm {low_pct:.0f}%, Z5 yếm khí {high_pct:.0f}%)."
            note_en = f"Well-polarized aerobic base (Z1–Z2 {low_pct:.0f}%, Z5 anaerobic {high_pct:.0f}%)."
        elif high_pct > 22.0 or (mod_pct + high_pct) >= 60.0:
            status = "HIGH_INTENSITY_HEAVY"
            note_vi = (
                f"Tỷ trọng ngưỡng & yếm khí cao (Z3–Z4 {mod_pct:.0f}%, Z5 {high_pct:.0f}%) — "
                "cần xen kẽ thêm buổi Z1–Z2 hồi phục."
            )
            note_en = (
                f"High threshold/anaerobic density (Z3–Z4 {mod_pct:.0f}%, Z5 {high_pct:.0f}%) — "
                "prioritize Z1–Z2 aerobic recovery."
            )
        else:
            status = "BALANCED_HYBRID"
            note_vi = f"Phân bổ hỗn hợp cân bằng (Z1–Z2 {low_pct:.0f}% • Z3–Z4 {mod_pct:.0f}% • Z5 {high_pct:.0f}%)."
            note_en = f"Balanced hybrid distribution (Z1–Z2 {low_pct:.0f}% • Z3–Z4 {mod_pct:.0f}% • Z5 {high_pct:.0f}%)."

        return HRZoneDistribution(
            z1_min=mins[0],
            z2_min=mins[1],
            z3_min=mins[2],
            z4_min=mins[3],
            z5_min=mins[4],
            total_tracked_min=tot_min,
            low_aerobic_pct=low_pct,
            moderate_tempo_pct=mod_pct,
            high_anaerobic_pct=high_pct,
            polarization_status=status,
            polarization_note_vi=note_vi,
            polarization_note_en=note_en,
        )

    @staticmethod
    def compute_recovery_correlation(
        wellness_records: list[Wellness],
        activities: list[ActivityRecord],
        as_of_date: date,
    ) -> RecoveryCorrelationSummary:
        """Analyze personalized lag effect of high daily load & late workouts on next-day RHR & sleep."""
        wellness_by_date = {w.date: w for w in wellness_records}
        load_by_date: dict[date, float] = defaultdict(float)
        late_dates_30d: set[date] = set()
        cutoff_30d = as_of_date - timedelta(days=29)

        for act in activities:
            load_by_date[act.activity_date] += act.icu_training_load or 0.0
            if act.activity_date >= cutoff_30d and act.start_date_local.hour >= 19:
                late_dates_30d.add(act.activity_date)

        hard_next_rhrs: list[float] = []
        easy_next_rhrs: list[float] = []
        late_sleep_scores: list[float] = []
        normal_sleep_scores: list[float] = []

        sorted_dates = sorted(wellness_by_date.keys())
        for d in sorted_dates:
            w_today = wellness_by_date[d]
            if d >= cutoff_30d and w_today.sleep_score is not None:
                if d in late_dates_30d:
                    late_sleep_scores.append(w_today.sleep_score)
                else:
                    normal_sleep_scores.append(w_today.sleep_score)

            w_next = wellness_by_date.get(d + timedelta(days=1))
            if w_next is None or w_next.rhr_bpm is None:
                continue
            day_load = load_by_date.get(d, 0.0)
            if day_load >= 28.0:
                hard_next_rhrs.append(w_next.rhr_bpm)
            elif day_load <= 12.0:
                easy_next_rhrs.append(w_next.rhr_bpm)

        sample_pairs = len(hard_next_rhrs) + len(easy_next_rhrs)
        avg_hard_rhr = round(statistics.mean(hard_next_rhrs), 1) if hard_next_rhrs else None
        avg_easy_rhr = round(statistics.mean(easy_next_rhrs), 1) if easy_next_rhrs else None
        rhr_delta = (
            round(avg_hard_rhr - avg_easy_rhr, 1)
            if avg_hard_rhr is not None and avg_easy_rhr is not None
            else None
        )
        avg_late_slp = round(statistics.mean(late_sleep_scores), 1) if late_sleep_scores else None
        avg_norm_slp = round(statistics.mean(normal_sleep_scores), 1) if normal_sleep_scores else None

        if rhr_delta is not None:
            vi_parts = [
                f"Sau ngày tải cao (≥28 load), RHR sáng hôm sau TB là {avg_hard_rhr:.1f} bpm "
                f"({rhr_delta:+.1f} bpm so với sau ngày nhẹ/nghỉ {avg_easy_rhr:.1f} bpm)."
            ]
            en_parts = [
                f"Following high-load days (≥28 ICU load), next-morning RHR averages {avg_hard_rhr:.1f} bpm "
                f"({rhr_delta:+.1f} bpm vs {avg_easy_rhr:.1f} bpm after easy/rest days)."
            ]
            if avg_late_slp is not None and avg_norm_slp is not None:
                slp_diff = round(avg_late_slp - avg_norm_slp, 1)
                vi_parts.append(
                    f"Các buổi tập tối muộn (≥19:00, {len(late_dates_30d)} ngày/30d) có Sleep Score TB {avg_late_slp:.1f} ({slp_diff:+.1f} điểm)."
                )
                en_parts.append(
                    f"Late evening sessions (≥19:00, {len(late_dates_30d)}d in 30d) average Sleep Score {avg_late_slp:.1f} ({slp_diff:+.1f} pts)."
                )
            insight_vi = " ".join(vi_parts)
            insight_en = " ".join(en_parts)
        else:
            insight_vi = "Đang tích lũy thêm cặp ngày tải cao vs ngày nghỉ để hiệu chỉnh độ nhạy RHR cá nhân."
            insight_en = "Accumulating paired high-load vs rest days to calibrate personal RHR lag sensitivity."

        return RecoveryCorrelationSummary(
            sample_pairs=sample_pairs,
            avg_next_rhr_after_hard_day=avg_hard_rhr,
            avg_next_rhr_after_easy_day=avg_easy_rhr,
            hard_day_rhr_delta_bpm=rhr_delta,
            late_workouts_count_30d=len(late_dates_30d),
            avg_sleep_score_after_late_workout=avg_late_slp,
            avg_sleep_score_baseline=avg_norm_slp,
            insight_vi=insight_vi,
            insight_en=insight_en,
        )

    @staticmethod
    def resolve_monthly_windows(
        as_of_date: date,
    ) -> tuple[
        Literal["CALENDAR_MONTH", "ROLLING_30D"],
        str,
        date,
        date,
        str,
        date,
        date,
    ]:
        """Resolve Month-over-Month windows.

        - Days 1..7 of month (e.g. First Monday): compare the just-completed calendar month
          against the prior calendar month.
        - Days 8..31: compare trailing 30 days [as_of-29..as_of] vs prior 30 days [as_of-59..as_of-30].
        """
        if 1 <= as_of_date.day <= 7:
            curr_end = as_of_date.replace(day=1) - timedelta(days=1)
            curr_start = curr_end.replace(day=1)
            prev_end = curr_start - timedelta(days=1)
            prev_start = prev_end.replace(day=1)
            curr_label = f"Tháng {curr_start.month:02d}/{curr_start.year}"
            prev_label = f"Tháng {prev_start.month:02d}/{prev_start.year}"
            return (
                "CALENDAR_MONTH",
                curr_label,
                curr_start,
                curr_end,
                prev_label,
                prev_start,
                prev_end,
            )

        curr_end = as_of_date
        curr_start = as_of_date - timedelta(days=29)
        prev_end = as_of_date - timedelta(days=30)
        prev_start = as_of_date - timedelta(days=59)
        return (
            "ROLLING_30D",
            "30 ngày gần nhất",
            curr_start,
            curr_end,
            "30 ngày liền trước",
            prev_start,
            prev_end,
        )

    def evaluate_recovery(
        self,
        records_7d: list[Wellness],
        baselines: dict[str, MetricComparison],
        load_snapshot: TrainingLoadSnapshot,
    ) -> tuple[RecoveryStatus, int, list[str], str]:
        """Classify readiness from RHR, Sleep Duration/Score/Quality, CTL/ATL/TSB (+ optional HRV/SpO2)."""
        if len(records_7d) < 3:
            return (
                RecoveryStatus.INSUFFICIENT_DATA,
                50,
                ["INSUFFICIENT_7D_WELLNESS_DATA"],
                "Chưa đủ tối thiểu 3 ngày dữ liệu Wellness trong 7 ngày gần nhất để đánh giá phục hồi.",
            )

        score = 82
        severe_flags: list[str] = []
        negative_flags: list[str] = []
        positive_flags: list[str] = []

        # 1. RHR vs 30d Rolling Baseline
        rhr = baselines.get("rhr_bpm")
        if rhr and rhr.delta_abs is not None and rhr.delta_pct is not None:
            if rhr.delta_abs >= 5.0 or rhr.delta_pct >= 10.0 or (
                rhr.z_score is not None and rhr.z_score >= 1.8 and rhr.delta_abs >= 3.0
            ):
                severe_flags.append("RHR_SEVERELY_ELEVATED")
                score -= 28
            elif rhr.delta_abs >= 2.5 or rhr.delta_pct >= 5.0 or (
                rhr.z_score is not None and rhr.z_score >= 1.2 and rhr.delta_abs >= 1.8
            ):
                negative_flags.append("RHR_ELEVATED")
                score -= 16
            elif rhr.delta_abs <= -1.2 or (
                rhr.z_score is not None and rhr.z_score <= -0.8 and rhr.delta_abs <= -0.8
            ):
                positive_flags.append("RHR_IMPROVED")
                score += 6

        # 2. Sleep Duration
        sleep_tot = baselines.get("sleep_total_min")
        if sleep_tot and sleep_tot.avg_7d is not None:
            if sleep_tot.avg_7d < 360.0:
                severe_flags.append("SEVERE_SLEEP_DEBT")
                score -= 22
            elif sleep_tot.avg_7d < 395.0 or (
                sleep_tot.delta_pct is not None and sleep_tot.delta_pct <= -12.0
            ):
                negative_flags.append("SLEEP_DEBT")
                score -= 12
            elif sleep_tot.avg_7d >= 440.0:
                positive_flags.append("SLEEP_DURATION_OPTIMAL")
                score += 5

        # 3. Sleep Score & Quality
        sleep_sc = baselines.get("sleep_score")
        if sleep_sc and sleep_sc.avg_7d is not None:
            if sleep_sc.avg_7d < 68.0:
                severe_flags.append("POOR_SLEEP_SCORE")
                score -= 18
            elif sleep_sc.avg_7d < 75.0 or (
                sleep_sc.delta_pct is not None and sleep_sc.delta_pct <= -8.0
            ):
                negative_flags.append("SLEEP_SCORE_DIP")
                score -= 10
            elif sleep_sc.avg_7d >= 80.0:
                positive_flags.append("HIGH_SLEEP_SCORE")
                score += 4

        sleep_qual = baselines.get("sleep_quality")
        if sleep_qual and sleep_qual.avg_7d is not None:
            if sleep_qual.avg_7d >= 3.3:
                negative_flags.append("POOR_SLEEP_QUALITY")
                score -= 8
            elif sleep_qual.avg_7d <= 2.3:
                positive_flags.append("GOOD_SLEEP_QUALITY")
                score += 3

        # 4. Training Load Balance: CTL / ATL / TSB & ACWR
        tsb = load_snapshot.latest_tsb
        acwr = load_snapshot.latest_acwr
        ctl = load_snapshot.latest_ctl
        if tsb is not None:
            if tsb <= -25.0 or (
                tsb <= -18.0 and acwr is not None and acwr >= 1.85
            ):
                severe_flags.append("HIGH_ACUTE_FATIGUE_TSB")
                score -= 20
            elif tsb <= -12.0 or (
                ctl is not None and ctl >= 10.0 and acwr is not None and acwr >= 1.75
            ):
                negative_flags.append("ELEVATED_TRAINING_LOAD_ATL")
                score -= 10
            elif -10.5 <= tsb <= 8.0 and (ctl is None or ctl >= 8.0):
                positive_flags.append("BALANCED_TRAINING_FORM_TSB")
                score += 4

        if (
            load_snapshot.weekly_monotony is not None
            and load_snapshot.weekly_monotony >= 2.2
        ):
            negative_flags.append("HIGH_TRAINING_MONOTONY")
            score -= 6
        if load_snapshot.max_consecutive_hard_days >= 4:
            negative_flags.append("CONSECUTIVE_HARD_DAYS_STREAK")
            score -= 8

        # 5. Optional metrics (HRV, N3, REM, SpO2)
        hrv = baselines.get("hrv_ms")
        if hrv and hrv.delta_pct is not None:
            if hrv.delta_pct <= -18.0 or (
                hrv.z_score is not None and hrv.z_score <= -1.5 and hrv.delta_pct <= -10.0
            ):
                severe_flags.append("HRV_SEVERELY_SUPPRESSED")
                score -= 28
            elif hrv.delta_pct <= -10.0 or (
                hrv.z_score is not None and hrv.z_score <= -1.0 and hrv.delta_pct <= -6.0
            ):
                negative_flags.append("HRV_SUPPRESSED")
                score -= 16
            elif hrv.delta_pct >= 5.0:
                positive_flags.append("HRV_IMPROVED")
                score += 8

        sleep_n3 = baselines.get("sleep_n3_min")
        if (
            sleep_n3
            and sleep_n3.avg_7d is not None
            and (
                sleep_n3.avg_7d < 45.0
                or (sleep_n3.delta_pct is not None and sleep_n3.delta_pct <= -18.0)
            )
        ):
            negative_flags.append("DEEP_SLEEP_N3_DEFICIT")
            score -= 10

        sleep_rem = baselines.get("sleep_rem_min")
        if (
            sleep_rem
            and sleep_rem.avg_7d is not None
            and (
                sleep_rem.avg_7d < 55.0
                or (sleep_rem.delta_pct is not None and sleep_rem.delta_pct <= -18.0)
            )
        ):
            negative_flags.append("REM_SLEEP_DEFICIT")
            score -= 8

        spo2 = baselines.get("spo2_pct")
        if (
            spo2
            and spo2.avg_7d is not None
            and (
                spo2.avg_7d < 94.0
                or (spo2.delta_abs is not None and spo2.delta_abs <= -2.0)
            )
        ):
            severe_flags.append("SPO2_LOW_WARNING")
            score -= 25

        stress = baselines.get("stress_score")
        if stress and stress.avg_7d is not None:
            if stress.avg_7d >= STRESS_ELEVATED_SCORE or (
                stress.delta_pct is not None
                and stress.delta_abs is not None
                and stress.delta_pct >= 20.0
                and stress.delta_abs >= 5.0
            ):
                negative_flags.append("STRESS_ELEVATED")
                score -= 8
            elif stress.avg_7d <= STRESS_LOW_RECOVERED_SCORE or (
                stress.delta_pct is not None
                and stress.delta_abs is not None
                and stress.delta_pct <= -10.0
                and stress.delta_abs <= -3.0
            ):
                positive_flags.append("STRESS_LOW_RECOVERED")
                score += 3

        score = max(0, min(100, score))

        has_hrv_drop = (
            "HRV_SUPPRESSED" in negative_flags
            or "HRV_SEVERELY_SUPPRESSED" in severe_flags
        )
        has_rhr_rise = (
            "RHR_ELEVATED" in negative_flags
            or "RHR_SEVERELY_ELEVATED" in severe_flags
        )
        dual_autonomic_strain = has_hrv_drop and has_rhr_rise

        if severe_flags or dual_autonomic_strain or len(negative_flags) >= 3:
            status = RecoveryStatus.RED_FLAG
            summary_vi = (
                "CẢNH BÁO ĐỎ (RED_FLAG): Nhịp tim nghỉ (RHR), giấc ngủ hoặc tải cấp tính đa môn (ATL/TSB) "
                "đang quá tải rõ rệt so với nền 30 ngày. Khuyến nghị giảm các buổi cường độ cao (HIIT/Cầu lông), "
                "ưu tiên vận động hồi phục nhẹ và ngủ bù."
            )
        elif len(negative_flags) >= 1:
            status = RecoveryStatus.STRAINED
            summary_vi = (
                "CĂNG THẲNG NHẸ (STRAINED): Tải tập luyện đa môn (ATL) hoặc chỉ số RHR/giấc ngủ "
                "đang lệch nhẹ so với đường nền 30 ngày. Nên duy trì khối lượng Aerobic vừa phải, tránh tăng tải đột ngột."
            )
        elif positive_flags and score >= 85:
            status = RecoveryStatus.OPTIMAL
            summary_vi = (
                "PHỤC HỒI TỐI ƯU (OPTIMAL): Nhịp tim nghỉ (RHR), thời lượng/điểm giấc ngủ và cân bằng tải đa môn "
                "CTL/ATL/TSB đều rất tốt so với nền 30 ngày. Cơ thể sẵn sàng cho các buổi tập chủ đạo hoặc tăng khối lượng."
            )
        else:
            status = RecoveryStatus.NORMAL
            summary_vi = (
                "ỔN ĐỊNH (NORMAL): Nhịp tim nghỉ (RHR), giấc ngủ và tải vận động đa môn (CTL/ATL/TSB) nằm trong "
                "biên độ cân bằng của đường nền 30 ngày. Có thể duy trì lịch tập tiêu chuẩn."
            )

        deep_available = [
            label
            for key, label in (
                ("hrv_ms", "HRV"),
                ("spo2_pct", "SpO2"),
                ("stress_score", "Stress"),
            )
            if key in baselines and baselines[key].avg_7d is not None
        ]
        if deep_available:
            summary_vi += f" Đã tích hợp thêm chỉ số chuyên sâu từ đồng hồ: {', '.join(deep_available)}."

        all_flags = severe_flags + negative_flags + positive_flags
        return status, score, all_flags, summary_vi

    def build_weekly_snapshot(
        self,
        wellness_records: list[Wellness],
        swim_sessions: list[CleanedSwimSession],
        as_of_date: date | None = None,
        activities: list[ActivityRecord] | None = None,
        force_include_monthly: bool = False,
    ) -> WeeklySnapshot:
        """Compute holistic WoW, MoM, 30d baselines and Multi-Sport analytics."""
        vn_tz = get_vn_timezone()
        if as_of_date is None:
            candidate_dates: list[date] = (
                [r.date for r in wellness_records]
                + [s.session_date for s in swim_sessions]
                + ([a.activity_date for a in activities] if activities else [])
            )
            as_of_date = max(candidate_dates) if candidate_dates else current_date_vn()

        is_first_monday = (
            check_is_first_monday_of_month(as_of_date) or force_include_monthly
        )

        # Weekly windows (WoW + 30d rolling baseline)
        window_7d_start = as_of_date - timedelta(days=6)
        window_prev_7d_end = as_of_date - timedelta(days=7)
        window_prev_7d_start = as_of_date - timedelta(days=13)
        window_30d_start = as_of_date - timedelta(days=29)

        # Monthly windows (MoM)
        (
            month_mode,
            month_curr_label,
            month_curr_start,
            month_curr_end,
            month_prev_label,
            month_prev_start,
            month_prev_end,
        ) = self.resolve_monthly_windows(as_of_date)

        # Fallback: synthesize swim ActivityRecords if caller did not supply `activities`
        effective_activities: list[ActivityRecord]
        if activities is not None:
            effective_activities = sorted(activities, key=lambda a: a.start_date_local)
        else:
            effective_activities = [
                ActivityRecord(
                    activity_id=s.activity_id,
                    start_date_local=s.start_time,
                    activity_date=s.session_date,
                    type="Swim",
                    name=s.name,
                    moving_time_sec=s.true_moving_time_sec,
                    distance_m=s.true_distance_m,
                    avg_hr=s.avg_hr_bpm,
                    max_hr=s.max_hr_bpm,
                    icu_training_load=s.training_load,
                )
                for s in swim_sessions
            ]

        cleaned_swim_map = {s.activity_id: s for s in swim_sessions}

        # Slice Wellness windows
        sorted_wellness = sorted(wellness_records, key=lambda r: r.date)
        wellness_30d = [
            r for r in sorted_wellness if window_30d_start <= r.date <= as_of_date
        ]
        wellness_7d = [r for r in wellness_30d if r.date >= window_7d_start]
        wellness_prev_7d = [
            r
            for r in sorted_wellness
            if window_prev_7d_start <= r.date <= window_prev_7d_end
        ]
        wellness_curr_month = [
            r
            for r in sorted_wellness
            if month_curr_start <= r.date <= month_curr_end
        ]
        wellness_prev_month = [
            r
            for r in sorted_wellness
            if month_prev_start <= r.date <= month_prev_end
        ]

        # Slice Multi-Sport Activity windows
        acts_curr_7d = [
            a
            for a in effective_activities
            if window_7d_start <= a.activity_date <= as_of_date
        ]
        acts_prev_7d = [
            a
            for a in effective_activities
            if window_prev_7d_start <= a.activity_date <= window_prev_7d_end
        ]
        acts_curr_month = [
            a
            for a in effective_activities
            if month_curr_start <= a.activity_date <= month_curr_end
        ]
        acts_prev_month = [
            a
            for a in effective_activities
            if month_prev_start <= a.activity_date <= month_prev_end
        ]

        # Slice Cleaned Swim windows
        sorted_swims = sorted(swim_sessions, key=lambda s: s.start_time)
        swim_30d = [
            s for s in sorted_swims if window_30d_start <= s.session_date <= as_of_date
        ]
        swim_7d = [s for s in swim_30d if s.session_date >= window_7d_start]
        swim_curr_month = [
            s
            for s in sorted_swims
            if month_curr_start <= s.session_date <= month_curr_end
        ]
        swim_prev_month = [
            s
            for s in sorted_swims
            if month_prev_start <= s.session_date <= month_prev_end
        ]

        metric_specs: list[
            tuple[
                str,
                str,
                str,
                Callable[[Wellness], float | int | None],
                Literal["higher_better", "lower_better", "neutral"],
            ]
        ] = [
            ("rhr_bpm", "Nhịp tim nghỉ (RHR)", "bpm", lambda r: r.rhr_bpm, "lower_better"),
            (
                "sleep_total_min",
                "Tổng thời lượng ngủ",
                "phút",
                lambda r: None if is_incomplete_sleep_fragment(r) else r.sleep_total_min,
                "higher_better",
            ),
            (
                "sleep_score",
                "Điểm giấc ngủ (Sleep Score)",
                "điểm",
                lambda r: r.sleep_score,
                "higher_better",
            ),
            (
                "sleep_quality",
                "Chất lượng ngủ (1=Tốt..4=Kém)",
                "mức",
                lambda r: r.sleep_quality,
                "lower_better",
            ),
            ("steps", "Số bước chân hàng ngày", "bước", lambda r: r.steps, "neutral"),
            ("weight_kg", "Cân nặng cơ thể", "kg", lambda r: r.weight_kg, "neutral"),
            ("vo2max", "VO2Max ước tính", "ml/kg/ph", lambda r: r.vo2max, "higher_better"),
            ("ctl", "Fitness nền 42 ngày (CTL)", "load", lambda r: r.ctl, "higher_better"),
            ("atl", "Tải mệt mỏi 7 ngày (ATL)", "load", lambda r: r.atl, "neutral"),
            (
                "tsb",
                "Chỉ số Sung sức / Form (TSB)",
                "điểm",
                lambda r: r.tsb,
                "higher_better",
            ),
            ("hrv_ms", "HRV (rMSSD)", "ms", lambda r: r.hrv_ms, "higher_better"),
            (
                "sleep_n3_min",
                "Ngủ sâu (Stage N3)",
                "phút",
                lambda r: r.sleep_n3_min,
                "higher_better",
            ),
            (
                "sleep_rem_min",
                "Ngủ REM",
                "phút",
                lambda r: r.sleep_rem_min,
                "higher_better",
            ),
            ("spo2_pct", "SpO2 trung bình", "%", lambda r: r.spo2_pct, "higher_better"),
            (
                "stress_score",
                "Mức căng thẳng (Stress)",
                "điểm",
                lambda r: r.stress_score,
                "lower_better",
            ),
        ]

        baselines: dict[str, MetricComparison] = {}
        monthly_biometrics: dict[str, MonthlyMetricComparison] = {}
        unavailable_metrics: list[str] = []

        for key, label, unit, extractor, polarity in metric_specs:
            comp = self._compare_weekly_and_baseline(
                metric_name=label,
                unit=unit,
                records_curr_7d=wellness_7d,
                records_prev_7d=wellness_prev_7d,
                records_30d=wellness_30d,
                extractor=extractor,
                polarity=polarity,
                robust_baseline=key in {"rhr_bpm", "sleep_total_min", "hrv_ms", "spo2_pct"},
                exclude_single_day_outlier_delta=(
                    RHR_DAILY_OUTLIER_DELTA_BPM if key == "rhr_bpm" else None
                ),
            )
            if comp.days_30d > 0:
                baselines[key] = comp
            elif key in {"hrv_ms", "sleep_n3_min", "sleep_rem_min", "spo2_pct", "stress_score"}:
                unavailable_metrics.append(label)

            m_comp = self._compare_monthly_metric(
                metric_name=label,
                unit=unit,
                records_curr=wellness_curr_month,
                records_prev=wellness_prev_month,
                extractor=extractor,
                polarity=polarity,
            )
            if m_comp.days_curr > 0 or m_comp.days_prev > 0:
                monthly_biometrics[key] = m_comp

        load_snapshot = self._extract_training_load_snapshot(
            wellness_30d,
            acts_7d=acts_curr_7d,
            window_7d_start=window_7d_start,
            as_of_date=as_of_date,
        )
        status, score, flags, summary_vi = self.evaluate_recovery(
            wellness_7d, baselines, load_snapshot
        )

        hr_zones_7d = self.summarize_hr_zones(acts_curr_7d)
        hr_zones_curr_month = self.summarize_hr_zones(acts_curr_month)
        recovery_corr = self.compute_recovery_correlation(
            sorted_wellness, effective_activities, as_of_date
        )

        multisport_wow = self.summarize_multisport_comparison(
            acts_curr_7d, acts_prev_7d, cleaned_swim_map
        )
        multisport_mom = self.summarize_multisport_comparison(
            acts_curr_month, acts_prev_month, cleaned_swim_map
        )

        # Build reconciled 7-day activities & top highlighted workouts across ALL sports
        reconciled_7d: list[ActivityRecord] = []
        for act in acts_curr_7d:
            if act.activity_id in cleaned_swim_map:
                reconciled_7d.append(
                    act.model_copy(
                        update={"distance_m": cleaned_swim_map[act.activity_id].true_distance_m}
                    )
                )
            else:
                reconciled_7d.append(act)

        highlighted_7d = sorted(
            reconciled_7d,
            key=lambda a: (
                a.icu_training_load or 0.0,
                a.moving_time_sec,
                a.calories or 0.0,
            ),
            reverse=True,
        )[:8]
        anomaly_flags, anomaly_alerts = self.detect_anomalies(
            wellness_7d, reconciled_7d, baselines
        )

        return WeeklySnapshot(
            generated_at=datetime.now(vn_tz),
            timezone_name=VN_TZ_NAME,
            as_of_date=as_of_date,
            is_first_monday_of_month=is_first_monday,
            month_comparison_mode=month_mode,
            window_7d_start=window_7d_start,
            window_prev_7d_start=window_prev_7d_start,
            window_prev_7d_end=window_prev_7d_end,
            window_30d_start=window_30d_start,
            month_curr_label=month_curr_label,
            month_curr_start=month_curr_start,
            month_curr_end=month_curr_end,
            month_prev_label=month_prev_label,
            month_prev_start=month_prev_start,
            month_prev_end=month_prev_end,
            recovery_status=status,
            recovery_score=score,
            status_flags=flags,
            status_summary_vi=summary_vi,
            training_load=load_snapshot,
            hr_zones_7d=hr_zones_7d,
            hr_zones_curr_month=hr_zones_curr_month,
            recovery_correlation=recovery_corr,
            unavailable_metrics=unavailable_metrics,
            biometric_baselines=baselines,
            monthly_biometrics=monthly_biometrics,
            multisport_wow=multisport_wow,
            multisport_mom=multisport_mom,
            swim_summary_7d=self.summarize_swim_period(swim_7d),
            swim_summary_30d=self.summarize_swim_period(swim_30d),
            swim_summary_curr_month=self.summarize_swim_period(swim_curr_month),
            swim_summary_prev_month=self.summarize_swim_period(swim_prev_month),
            wellness_7d=wellness_7d,
            activities_7d=reconciled_7d,
            highlighted_activities_7d=highlighted_7d,
            swim_sessions_7d=swim_7d,
            anomaly_flags=anomaly_flags,
            anomaly_alerts=anomaly_alerts,
        )
