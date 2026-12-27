"""Pydantic v2 domain models for Multi-Sport Activities, Wellness, Swim Debug, WoW & MoM Snapshots."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SLEEP_QUALITY_LABELS: dict[int, str] = {
    1: "1 (Rất tốt)",
    2: "2 (Tốt)",
    3: "3 (Trung bình)",
    4: "4 (Kém)",
}


HIGH_INTENSITY_RAW_TYPES: frozenset[str] = frozenset(
    {"highintensityintervaltraining", "hiit", "crossfit", "circuittraining"}
)
HIIT_MIN_VALID_AVG_HR_BPM: float = 105.0
HIIT_MAX_VALID_Z1_SHARE_PCT: float = 90.0
WORKOUT_IDLE_GAP_MIN_SEC: float = 600.0
WORKOUT_IDLE_RATIO_THRESHOLD: float = 1.5
WORKOUT_IDLE_ABSOLUTE_SEC: float = 1800.0
RHR_DAILY_OUTLIER_DELTA_BPM: float = 8.0
HRV_DAILY_OUTLIER_DROP_PCT: float = 20.0
STRESS_ELEVATED_SCORE: float = 45.0
STRESS_LOW_RECOVERED_SCORE: float = 25.0
SLEEP_INCOMPLETE_MAX_MIN: float = 150.0
OVERLAPPING_WORKOUT_MIN_SEC: float = 300.0
OVERLAPPING_WORKOUT_MIN_RATIO: float = 0.5


def compute_z1_share_pct(hr_zone_sec: list[int] | None) -> float | None:
    """Return Zone 1 duration share (%) when 5-zone telemetry is non-empty."""
    if not hr_zone_sec:
        return None
    total = sum(max(0, int(z)) for z in hr_zone_sec)
    if total <= 0:
        return None
    return round((max(0, int(hr_zone_sec[0])) / total) * 100.0, 1)


def is_low_intensity_hiit_mismatch(
    raw_type: str,
    *,
    name: str = "",
    avg_hr: float | None = None,
    hr_zone_sec: list[int] | None = None,
) -> bool:
    """Detect sessions labeled HIIT/high-intensity whose HR stays at resting/light levels."""
    tl = (raw_type or "").strip().lower()
    nl = (name or "").strip().lower()
    if tl not in HIGH_INTENSITY_RAW_TYPES and "hiit" not in nl:
        return False
    z1_pct = compute_z1_share_pct(hr_zone_sec)
    low_hr = avg_hr is not None and avg_hr < HIIT_MIN_VALID_AVG_HR_BPM
    mostly_z1 = z1_pct is not None and z1_pct > HIIT_MAX_VALID_Z1_SHARE_PCT
    return low_hr or mostly_z1


def classify_sport_group(
    raw_type: str,
    *,
    name: str = "",
    avg_hr: float | None = None,
    hr_zone_sec: list[int] | None = None,
) -> str:
    """Map Intervals.icu / Huawei activity type into a clean multi-sport category.

    Separates Gym/Workout, Free Training, HIIT, and Other cleanly, and prevents
    low-heart-rate sessions (`avg_hr < 105 bpm` or `> 90% Z1`) from inflating HIIT totals.
    """
    t = (raw_type or "").strip()
    tl = t.lower()
    if tl in {"swim", "poolswim", "openwaterswim", "virtualswim"} or "swim" in tl:
        return "Bơi lội (Swim)"
    if tl in {"weighttraining", "workout", "strength", "functionalstrength", "gym"}:
        return "Gym / Kháng lực (Workout)"
    if tl in {
        "freetraining",
        "freestyletraining",
        "free_training",
        "generaltraining",
        "training",
        "yoga",
        "pilates",
        "stretching",
        "mobility",
    }:
        return "Tập tự do / Bổ trợ (Free Training)"
    if tl in HIGH_INTENSITY_RAW_TYPES:
        if is_low_intensity_hiit_mismatch(
            t, name=name, avg_hr=avg_hr, hr_zone_sec=hr_zone_sec
        ):
            return "Tập tự do / Vận động nhẹ (Free Training)"
        return "HIIT / Cường độ cao"
    if tl in {"badminton", "tennis", "tabletennis", "pickleball", "racquetball", "squash"}:
        return "Cầu lông / Thể thao vợt"
    if tl in {"ride", "virtualride", "ebikeride", "mountainbikeride", "gravelride"}:
        return "Đạp xe (Ride)"
    if tl in {"run", "virtualrun", "trailrun", "treadmill"}:
        return "Chạy bộ (Run)"
    if tl in {"walk", "hike"}:
        return "Đi bộ (Walk)"
    if tl in {"stairstepper", "elliptical", "rowing", "indoorrowing"}:
        return "Cardio máy (Stepper/Row)"
    return f"Khác ({t or 'Other'})"


class RecoveryStatus(StrEnum):
    """Autonomic, sleep & training-load recovery classification for readiness."""

    OPTIMAL = "OPTIMAL"
    NORMAL = "NORMAL"
    STRAINED = "STRAINED"
    RED_FLAG = "RED_FLAG"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


def format_pace_mmss(pace_per_100m_sec: float | None) -> str:
    """Format pace in seconds/100m into 'MM:SS' string."""
    if pace_per_100m_sec is None or pace_per_100m_sec <= 0:
        return "N/A"
    rounded = int(round(pace_per_100m_sec))
    minutes, seconds = divmod(rounded, 60)
    return f"{minutes:02d}:{seconds:02d}"


class Wellness(BaseModel):
    """Daily biometric, sleep & training load record from Huawei Health -> Intervals.icu."""

    model_config = ConfigDict(extra="ignore")

    date: date
    rhr_bpm: float | None = Field(
        default=None, ge=25.0, le=220.0, description="Resting heart rate in bpm"
    )
    sleep_total_min: float | None = Field(
        default=None, ge=0.0, le=1440.0, description="Total sleep duration in minutes"
    )
    sleep_score: float | None = Field(
        default=None, ge=0.0, le=100.0, description="Huawei/Intervals sleep score (0-100)"
    )
    sleep_quality: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description="Intervals.icu sleep quality (1=Great, 2=Good, 3=Avg, 4=Poor)",
    )
    steps: int | None = Field(default=None, ge=0, description="Daily step count")
    vo2max: float | None = Field(
        default=None, ge=10.0, le=100.0, description="Estimated VO2Max (ml/kg/min)"
    )
    weight_kg: float | None = Field(
        default=None, ge=20.0, le=250.0, description="Body weight (kg)"
    )
    ctl: float | None = Field(
        default=None, ge=0.0, description="Chronic Training Load / Fitness (42d)"
    )
    atl: float | None = Field(
        default=None, ge=0.0, description="Acute Training Load / Fatigue (7d)"
    )
    ramp_rate: float | None = Field(default=None, description="Fitness ramp rate")

    # Optional wearable metrics (None when Huawei Health does not sync them)
    hrv_ms: float | None = Field(default=None, ge=0.0, le=300.0)
    sleep_n3_min: float | None = Field(default=None, ge=0.0, le=1440.0)
    sleep_rem_min: float | None = Field(default=None, ge=0.0, le=1440.0)
    sleep_light_min: float | None = Field(default=None, ge=0.0, le=1440.0)
    spo2_pct: float | None = Field(default=None, ge=50.0, le=100.0)
    stress_score: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Huawei TruRelax daily stress score (0-100)",
    )

    @property
    def sleep_hours(self) -> float | None:
        if self.sleep_total_min is None:
            return None
        return round(self.sleep_total_min / 60.0, 2)

    @property
    def tsb(self) -> float | None:
        """Training Stress Balance (Form) = CTL - ATL."""
        if self.ctl is None or self.atl is None:
            return None
        return round(self.ctl - self.atl, 2)

    @property
    def acwr(self) -> float | None:
        """Acute:Chronic Workload Ratio = ATL / CTL."""
        if self.ctl is None or self.atl is None or self.ctl <= 1.0:
            return None
        return round(self.atl / self.ctl, 2)

    @property
    def sleep_quality_label(self) -> str:
        if self.sleep_quality is None:
            return "—"
        return SLEEP_QUALITY_LABELS.get(self.sleep_quality, str(self.sleep_quality))


def is_incomplete_sleep_fragment(wellness: Wellness) -> bool:
    """Return True for short nap/watch-off fragments (<2.5h with no sleep score) mistaken for night sleep."""
    return (
        wellness.sleep_total_min is not None
        and 0.0 < wellness.sleep_total_min < SLEEP_INCOMPLETE_MAX_MIN
        and wellness.sleep_score is None
    )


class ActivityRecord(BaseModel):
    """Universal multi-sport workout record stored in `activities_all`."""

    model_config = ConfigDict(extra="ignore")

    activity_id: str
    start_date_local: datetime
    activity_date: date
    type: str
    name: str = "Workout"
    moving_time_sec: float = Field(default=0.0, ge=0.0)
    elapsed_time_sec: float | None = Field(default=None, ge=0.0)
    distance_m: float | None = Field(default=None, ge=0.0)
    calories: float | None = Field(default=None, ge=0.0)
    avg_hr: float | None = Field(default=None, ge=0.0)
    max_hr: float | None = Field(default=None, ge=0.0)
    icu_training_load: float | None = Field(default=None, ge=0.0)
    trimp: float | None = Field(default=None, ge=0.0)
    source: str | None = None
    device_name: str | None = None
    average_speed_mps: float | None = Field(default=None, ge=0.0)
    elevation_gain_m: float | None = Field(default=None, ge=0.0)
    avg_cadence: float | None = Field(default=None, ge=0.0)
    hr_recovery_bpm: int | None = Field(default=None, ge=0)
    hr_zone_sec: list[int] = Field(
        default_factory=list,
        description="5-zone HR duration in seconds [Z1, Z2, Z3, Z4, Z5]",
    )

    @property
    def sport_group(self) -> str:
        return classify_sport_group(
            self.type,
            name=self.name,
            avg_hr=self.avg_hr,
            hr_zone_sec=self.hr_zone_sec,
        )


class RawSwimLap(BaseModel):
    """Individual 25m pool length parsed from Huawei Watch .fit file."""

    model_config = ConfigDict(extra="ignore")

    lap_index: int = Field(ge=1, description="1-based sequential length index")
    start_time: datetime | None = None
    is_active: bool = Field(default=True)
    distance_m: float = Field(default=25.0, ge=0.0)
    duration_sec: float = Field(ge=0.0)
    strokes: int | None = Field(default=None, ge=0)
    stroke_type: str = Field(default="freestyle")
    avg_cadence_spm: float | None = Field(default=None, ge=0.0)
    avg_hr_bpm: float | None = Field(default=None, ge=0.0)

    is_phantom: bool = Field(default=False)
    anomaly_reason: str | None = Field(default=None)

    @property
    def swolf(self) -> float | None:
        if not self.is_active or self.strokes is None or self.duration_sec <= 0:
            return None
        return round(self.duration_sec + self.strokes, 1)

    @property
    def pace_per_100m_sec(self) -> float | None:
        if not self.is_active or self.distance_m <= 0 or self.duration_sec <= 0:
            return None
        return round((self.duration_sec / self.distance_m) * 100.0, 2)


class CleanedSwimSession(BaseModel):
    """Swim workout session after filtering phantom laps and recalculating true metrics."""

    model_config = ConfigDict(extra="ignore")

    activity_id: str
    name: str = "Pool Swim"
    start_time: datetime
    session_date: date
    pool_length_m: float = Field(default=25.0, gt=0.0)
    primary_stroke: str = Field(default="unknown")
    data_source: Literal["fit_file", "api_fallback", "mock"] = "fit_file"

    raw_distance_m: float = Field(ge=0.0)
    raw_moving_time_sec: float = Field(ge=0.0)
    raw_laps_count: int = Field(ge=0)

    valid_laps_count: int = Field(ge=0)
    phantom_laps_count: int = Field(ge=0)
    rest_laps_count: int = Field(default=0, ge=0)
    true_distance_m: float = Field(ge=0.0)
    distance_error_m: float = Field(default=0.0)
    true_moving_time_sec: float = Field(ge=0.0)
    true_pace_per_100m_sec: float | None = Field(default=None, ge=0.0)
    true_pace_per_100m_str: str = Field(default="N/A")
    true_strokes_per_25m: float | None = Field(default=None, ge=0.0)
    true_swolf: float | None = Field(default=None, ge=0.0)

    avg_hr_bpm: float | None = Field(default=None, ge=0.0)
    max_hr_bpm: float | None = Field(default=None, ge=0.0)
    training_load: float | None = Field(default=None, ge=0.0)

    laps: list[RawSwimLap] = Field(default_factory=list)
    phantom_laps: list[RawSwimLap] = Field(default_factory=list)
    debug_notes: list[str] = Field(default_factory=list)


class MetricComparison(BaseModel):
    """Wellness metric comparison across This Week (7d), Prev Week (WoW), and 30d Rolling Baseline."""

    metric_name: str
    unit: str
    # Current 7d vs Previous 7d (WoW)
    avg_7d: float | None = None
    avg_prev_7d: float | None = None
    wow_delta_abs: float | None = None
    wow_delta_pct: float | None = None
    # Current 7d vs 30d Rolling Baseline
    avg_30d: float | None = None
    std_30d: float | None = None
    delta_abs: float | None = None
    delta_pct: float | None = None
    z_score: float | None = None
    days_7d: int = 0
    days_prev_7d: int = 0
    days_30d: int = 0
    interpretation: str = "Chưa đủ dữ liệu"


class MonthlyMetricComparison(BaseModel):
    """Month-over-Month (MoM) wellness comparison."""

    metric_name: str
    unit: str
    avg_curr_month: float | None = None
    avg_prev_month: float | None = None
    mom_delta_abs: float | None = None
    mom_delta_pct: float | None = None
    days_curr: int = 0
    days_prev: int = 0
    interpretation: str = "Chưa đủ dữ liệu"


class SportGroupComparison(BaseModel):
    """Aggregated workout stats for a single sport category across current vs previous period."""

    sport_group: str
    sessions_curr: int = 0
    sessions_prev: int = 0
    duration_min_curr: float = 0.0
    duration_min_prev: float = 0.0
    duration_delta_pct: float | None = None
    duration_share_pct: float = 0.0
    distance_km_curr: float = 0.0
    distance_km_prev: float = 0.0
    calories_curr: float = 0.0
    calories_prev: float = 0.0
    calories_delta_pct: float | None = None
    load_curr: float = 0.0
    load_prev: float = 0.0
    load_delta_pct: float | None = None
    load_share_pct: float = 0.0
    avg_hr_curr: float | None = None
    max_hr_curr: float | None = None


class MultiSportPeriodComparison(BaseModel):
    """Complete multi-sport aggregation & period-over-period comparison (WoW or MoM)."""

    sessions_curr: int = 0
    sessions_prev: int = 0
    sessions_delta: int = 0

    active_days_curr: int = 0
    active_days_prev: int = 0

    duration_min_curr: float = 0.0
    duration_min_prev: float = 0.0
    duration_delta_pct: float | None = None

    calories_curr: float = 0.0
    calories_prev: float = 0.0
    calories_delta_pct: float | None = None

    load_curr: float = 0.0
    load_prev: float = 0.0
    load_delta_pct: float | None = None

    by_sport: list[SportGroupComparison] = Field(default_factory=list)


class HRZoneDistribution(BaseModel):
    """Aggregated 5-zone cardiovascular distribution & 80/20 polarization breakdown."""

    z1_min: float = 0.0
    z2_min: float = 0.0
    z3_min: float = 0.0
    z4_min: float = 0.0
    z5_min: float = 0.0
    total_tracked_min: float = 0.0
    low_aerobic_pct: float = 0.0
    moderate_tempo_pct: float = 0.0
    high_anaerobic_pct: float = 0.0
    polarization_status: str = "NO_ZONE_DATA"
    polarization_note_vi: str = "Chưa có dữ liệu phân vùng nhịp tim Z1–Z5."
    polarization_note_en: str = "No 5-zone heart rate telemetry recorded in this window."


class RecoveryCorrelationSummary(BaseModel):
    """Personalized lag impact of training load & evening workouts on next-day RHR & Sleep."""

    sample_pairs: int = 0
    avg_next_rhr_after_hard_day: float | None = None
    avg_next_rhr_after_easy_day: float | None = None
    hard_day_rhr_delta_bpm: float | None = None
    late_workouts_count_30d: int = 0
    avg_sleep_score_after_late_workout: float | None = None
    avg_sleep_score_baseline: float | None = None
    insight_vi: str = "Chưa đủ cặp ngày liên tiếp để ước lượng phản ứng phục hồi cá nhân."
    insight_en: str = "Insufficient paired historical days to estimate personal recovery lag."


class TrainingLoadSnapshot(BaseModel):
    """Latest Banister impulse-response & Foster monotony/strain snapshot."""

    latest_ctl: float | None = None
    latest_atl: float | None = None
    latest_tsb: float | None = None
    latest_acwr: float | None = None
    latest_ramp_rate: float | None = None
    latest_vo2max: float | None = None
    latest_weight_kg: float | None = None
    weekly_monotony: float | None = None
    weekly_strain: float | None = None
    max_consecutive_hard_days: int = 0


class SwimPeriodSummary(BaseModel):
    """Aggregated swim volume and efficiency metrics over a date window."""

    sessions_count: int = 0
    raw_total_distance_m: float = 0.0
    true_total_distance_m: float = 0.0
    phantom_distance_removed_m: float = 0.0
    phantom_laps_removed: int = 0
    total_moving_time_sec: float = 0.0
    avg_true_pace_per_100m_sec: float | None = None
    avg_true_pace_per_100m_str: str = "N/A"
    avg_true_strokes_per_25m: float | None = None
    avg_true_swolf: float | None = None
    total_training_load: float = 0.0


class AnomalyAlert(BaseModel):
    """Data-quality or physiological outlier alert surfaced in the weekly report."""

    code: Literal[
        "HIIT_LOW_INTENSITY_MISMATCH",
        "WORKOUT_EXCESSIVE_IDLE_TIME",
        "RHR_DAILY_OUTLIER_SPIKE",
        "HRV_DAILY_OUTLIER_DROP",
        "SLEEP_DATA_INCOMPLETE_GLITCH",
        "OVERLAPPING_DUPLICATE_WORKOUT",
    ]
    category: Literal["activity", "biometric"]
    severity: Literal["warning", "outlier"] = "warning"
    reference_id: str
    timestamp_label: str
    title: str
    detail_vi: str


class DataCoverageSummary(BaseModel):
    """Audit summary of full warehouse history synced and attached to the Drive JSON snapshot."""

    total_wellness_days: int = 0
    total_activities: int = 0
    total_swim_sessions: int = 0
    history_start_date: date | None = None
    history_end_date: date | None = None
    watch_devices: list[str] = Field(default_factory=list)
    available_wellness_fields: list[str] = Field(default_factory=list)
    unavailable_wellness_fields: list[str] = Field(default_factory=list)


class WeeklySnapshot(BaseModel):
    """Complete holistic health, multi-sport WoW/MoM, and swim-debug snapshot."""

    generated_at: datetime
    timezone_name: str = "Asia/Ho_Chi_Minh"
    as_of_date: date
    is_first_monday_of_month: bool = False
    month_comparison_mode: Literal["CALENDAR_MONTH", "ROLLING_30D"] = "ROLLING_30D"

    # Weekly windows (WoW)
    window_7d_start: date
    window_prev_7d_start: date
    window_prev_7d_end: date
    window_30d_start: date

    # Monthly windows (MoM)
    month_curr_label: str = ""
    month_curr_start: date
    month_curr_end: date
    month_prev_label: str = ""
    month_prev_start: date
    month_prev_end: date

    recovery_status: RecoveryStatus
    recovery_score: int = Field(ge=0, le=100)
    status_flags: list[str] = Field(default_factory=list)
    status_summary_vi: str

    training_load: TrainingLoadSnapshot = Field(default_factory=TrainingLoadSnapshot)
    hr_zones_7d: HRZoneDistribution = Field(default_factory=HRZoneDistribution)
    hr_zones_curr_month: HRZoneDistribution = Field(default_factory=HRZoneDistribution)
    recovery_correlation: RecoveryCorrelationSummary = Field(
        default_factory=RecoveryCorrelationSummary
    )
    unavailable_metrics: list[str] = Field(default_factory=list)

    # Biometric comparisons (WoW + 30d Baseline, and MoM)
    biometric_baselines: dict[str, MetricComparison] = Field(default_factory=dict)
    monthly_biometrics: dict[str, MonthlyMetricComparison] = Field(default_factory=dict)

    # Multi-sport comparisons (WoW & MoM)
    multisport_wow: MultiSportPeriodComparison = Field(
        default_factory=MultiSportPeriodComparison
    )
    multisport_mom: MultiSportPeriodComparison = Field(
        default_factory=MultiSportPeriodComparison
    )

    # Swim Debug summaries (7d, 30d, MoM)
    swim_summary_7d: SwimPeriodSummary
    swim_summary_30d: SwimPeriodSummary
    swim_summary_curr_month: SwimPeriodSummary = Field(default_factory=SwimPeriodSummary)
    swim_summary_prev_month: SwimPeriodSummary = Field(default_factory=SwimPeriodSummary)

    wellness_7d: list[Wellness] = Field(default_factory=list)
    activities_7d: list[ActivityRecord] = Field(default_factory=list)
    highlighted_activities_7d: list[ActivityRecord] = Field(default_factory=list)
    swim_sessions_7d: list[CleanedSwimSession] = Field(default_factory=list)
    anomaly_flags: list[str] = Field(default_factory=list)
    anomaly_alerts: list[AnomalyAlert] = Field(default_factory=list)
    data_coverage: DataCoverageSummary = Field(default_factory=DataCoverageSummary)
    wellness_history_full: list[Wellness] = Field(default_factory=list)
    activities_history_full: list[ActivityRecord] = Field(default_factory=list)
