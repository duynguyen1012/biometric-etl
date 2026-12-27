"""Pure Markdown report renderer for Biometric & Multi-Sport weekly/monthly snapshots."""

from __future__ import annotations

from src.biometric_analyzer import BiometricAnalyzer, get_vn_timezone
from src.models import (
    ActivityRecord,
    AnomalyAlert,
    MultiSportPeriodComparison,
    WeeklySnapshot,
)

def _md_safe_cell(text: str | None) -> str:
    """Sanitize user-editable strings (e.g., workout titles) so pipes or newlines never break Markdown tables."""
    if not text:
        return "—"
    collapsed = " ".join(str(text).splitlines()).strip()
    if not collapsed:
        return "—"
    return collapsed.replace("|", "\\|")


def _fmt_num(val: float | int | None, decimals: int = 1, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:.{decimals}f}{suffix}"


def _fmt_signed(val: float | None, decimals: int = 1, suffix: str = "") -> str:
    if val is None:
        return "—"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.{decimals}f}{suffix}"


def _fmt_delta_pair(
    delta_abs: float | None, delta_pct: float | None, decimals: int = 1
) -> str:
    if delta_abs is None:
        return "—"
    if delta_pct is not None:
        return f"{_fmt_signed(delta_abs, decimals)} ({_fmt_signed(delta_pct, 1, '%')})"
    return _fmt_signed(delta_abs, decimals)


def _fmt_hours_mins(minutes: float) -> str:
    total_m = int(round(minutes))
    h, m = divmod(total_m, 60)
    if h > 0:
        return f"{h}h{m:02d}p"
    return f"{m}p"


def _fmt_hr_pair(avg_hr: float | None, max_hr: float | None) -> str:
    if avg_hr is None and max_hr is None:
        return "—"
    if avg_hr is not None and max_hr is not None:
        return f"{avg_hr:.0f} / {max_hr:.0f} bpm"
    if avg_hr is not None:
        return f"{avg_hr:.0f} bpm"
    return f"Max {max_hr:.0f} bpm"


def _render_multisport_table(
    ms: MultiSportPeriodComparison, curr_col: str, prev_col: str
) -> list[str]:
    lines: list[str] = []
    if not ms.by_sport:
        lines.append("_Không ghi nhận hoạt động thể thao nào trong giai đoạn này._")
        return lines

    lines.append(
        f"| Nhóm môn thể thao | Số buổi ({curr_col} / {prev_col}) | "
        f"Thời lượng ({curr_col} / Δ%) | Tỷ trọng tải | Cự ly ({curr_col}) | "
        f"Calo ({curr_col} / Δ%) | Tải ICU Load ({curr_col} / Δ%) | HR TB / Max |"
    )
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")

    for row in ms.by_sport:
        dur_cell = f"{_fmt_hours_mins(row.duration_min_curr)} ({_fmt_signed(row.duration_delta_pct, 1, '%')})"
        share_cell = f"{row.load_share_pct:.1f}%"
        dist_cell = f"{row.distance_km_curr:.2f} km" if row.distance_km_curr > 0 else "—"
        cal_cell = f"{row.calories_curr:,.0f} kcal ({_fmt_signed(row.calories_delta_pct, 1, '%')})"
        load_cell = f"{row.load_curr:.0f} ({_fmt_signed(row.load_delta_pct, 1, '%')})"
        hr_cell = _fmt_hr_pair(row.avg_hr_curr, row.max_hr_curr)
        lines.append(
            f"| **{row.sport_group}** | {row.sessions_curr} / {row.sessions_prev} "
            f"| {dur_cell} | {share_cell} | {dist_cell} | {cal_cell} | {load_cell} | {hr_cell} |"
        )

    tot_dist_km = sum(r.distance_km_curr for r in ms.by_sport)
    tot_dur_cell = (
        f"**{_fmt_hours_mins(ms.duration_min_curr)}** "
        f"({_fmt_signed(ms.duration_delta_pct, 1, '%')})"
    )
    tot_cal_cell = (
        f"**{ms.calories_curr:,.0f} kcal** "
        f"({_fmt_signed(ms.calories_delta_pct, 1, '%')})"
    )
    tot_load_cell = (
        f"**{ms.load_curr:.0f}** "
        f"({_fmt_signed(ms.load_delta_pct, 1, '%')})"
    )
    lines.append(
        f"| **TỔNG CỘNG ĐA MÔN** | **{ms.sessions_curr}** / {ms.sessions_prev} "
        f"({_fmt_signed(float(ms.sessions_delta), 0)} buổi) | {tot_dur_cell} "
        f"| **100%** | **{tot_dist_km:.2f} km** | {tot_cal_cell} | {tot_load_cell} | — |"
    )
    return lines


def _format_synced_at_vn(snapshot: WeeklySnapshot) -> str:
    """Format `generated_at` as `YYYY-MM-DD HH:MM +07:00` in Asia/Ho_Chi_Minh."""
    vn_tz = get_vn_timezone()
    gen_dt = (
        snapshot.generated_at.astimezone(vn_tz)
        if snapshot.generated_at.tzinfo is not None
        else snapshot.generated_at.replace(tzinfo=vn_tz)
    )
    raw_off = gen_dt.strftime("%z")
    tz_off = f"{raw_off[:3]}:{raw_off[3:]}" if len(raw_off) == 5 else "+07:00"
    return f"{gen_dt.strftime('%Y-%m-%d %H:%M')} {tz_off}"


def _render_anomaly_guard_section(
    flags: list[str], alerts: list[AnomalyAlert], activities_7d: list[ActivityRecord]
) -> list[str]:
    """Render Activity & Biometric Anomaly Guard block when suspicious telemetry is detected."""
    if not alerts:
        return []

    lines: list[str] = []
    lines.append("## Kiểm Soát Chất Lượng Dữ Liệu (Activity & Biometric Anomaly Guard)")
    lines.append("")
    flag_badges = ", ".join(f"`{f}`" for f in flags) if flags else "`ANOMALY_DETECTED`"
    lines.append(f"- **Cờ cảnh báo chất lượng dữ liệu:** {flag_badges} (`{len(alerts)}` mục cần lưu ý)")

    rhr_alerts = [a for a in alerts if a.code == "RHR_DAILY_OUTLIER_SPIKE"]
    hrv_alerts = [a for a in alerts if a.code == "HRV_DAILY_OUTLIER_DROP"]
    sleep_alerts = [a for a in alerts if a.code == "SLEEP_DATA_INCOMPLETE_GLITCH"]
    hiit_alerts = [a for a in alerts if a.code == "HIIT_LOW_INTENSITY_MISMATCH"]
    idle_alerts = [a for a in alerts if a.code == "WORKOUT_EXCESSIVE_IDLE_TIME"]
    overlap_alerts = [a for a in alerts if a.code == "OVERLAPPING_DUPLICATE_WORKOUT"]

    for alert in rhr_alerts:
        lines.append(f"- **⚠️ Ngoại lai sinh trắc học (`{alert.code}`):** {alert.detail_vi}")

    for alert in hrv_alerts:
        lines.append(f"- **⚠️ Sụt giảm HRV bất thường (`{alert.code}`):** {alert.detail_vi}")

    for alert in sleep_alerts:
        lines.append(f"- **⚠️ Dữ liệu ngủ thiếu (`{alert.code}`):** {alert.detail_vi}")

    if hiit_alerts:
        flagged_ids = {a.reference_id for a in hiit_alerts}
        flagged_min = sum(a.moving_time_sec for a in activities_7d if a.activity_id in flagged_ids) / 60.0
        lines.append(
            f"- **⚠️ Cảnh báo chế độ tập / quên tắt đồng hồ (`HIIT_LOW_INTENSITY_MISMATCH` — "
            f"`{len(hiit_alerts)} buổi`, tổng `{_fmt_hours_mins(flagged_min)}`):** "
            "Các buổi dưới đây mang nhãn gốc `HIIT`/cường độ cao nhưng nhịp tim trung bình `< 105 bpm` "
            "hoặc `> 90%` thời lượng ở vùng `Z1`; hệ thống đã tự động tách sang nhóm "
            "`Tập tự do / Vận động nhẹ (Free Training)` để không làm sai lệch tải HIIT thực:"
        )
        for alert in hiit_alerts[:6]:
            lines.append(f"  - {alert.detail_vi}")
        if len(hiit_alerts) > 6:
            lines.append(
                f"  - _(... và `{len(hiit_alerts) - 6}` buổi tương tự khác trong cùng tuần đã được phân loại lại.)_"
            )

    for alert in idle_alerts:
        lines.append(f"- **⚠️ Chênh lệch thời gian tạm dừng (`{alert.code}`):** {alert.detail_vi}")

    for alert in overlap_alerts:
        lines.append(f"- **⚠️ Buổi tập trùng khung giờ / nghi ghi kép (`{alert.code}`):** {alert.detail_vi}")

    lines.append("")
    return lines


def _render_highlighted_workouts(
    activities: list[ActivityRecord], flagged_activity_ids: set[str] | None = None
) -> list[str]:
    lines: list[str] = []
    if not activities:
        return lines

    flagged_ids = flagged_activity_ids or set()
    lines.append("### 3.1. Nhật Ký Các Buổi Tập Nổi Bật Trong Tuần")
    lines.append("")
    lines.append(
        "| Thời điểm | Nhóm môn | Tên buổi tập | Thời lượng | Cự ly | Calo | HR TB / Max | ICU Load |"
    )
    lines.append("| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: |")

    for act in activities:
        dt_str = act.start_date_local.strftime("%Y-%m-%d %H:%M")
        dur_str = _fmt_hours_mins(act.moving_time_sec / 60.0)
        dist_str = f"{act.distance_m / 1000.0:.2f} km" if act.distance_m and act.distance_m > 0 else "—"
        cal_str = f"{act.calories:,.0f} kcal" if act.calories is not None else "—"
        hr_str = _fmt_hr_pair(act.avg_hr, act.max_hr)
        load_str = f"**{act.icu_training_load:.0f}**" if act.icu_training_load is not None else "—"
        name_cell = _md_safe_cell(act.name)
        if act.activity_id in flagged_ids:
            name_cell = f"{name_cell} ⚠️"
        lines.append(
            f"| `{dt_str}` | {_md_safe_cell(act.sport_group)} | {name_cell} | {dur_str} "
            f"| {dist_str} | {cal_str} | {hr_str} | {load_str} |"
        )
    lines.append("")
    return lines


def render_markdown_report(snapshot: WeeklySnapshot) -> str:
    """Render full Biometric & Multi-Sport Snapshot (with conditional Swim Audit)."""
    anomaly_flags = list(snapshot.anomaly_flags)
    anomaly_alerts = list(snapshot.anomaly_alerts)
    if not anomaly_flags and not anomaly_alerts:
        anomaly_flags, anomaly_alerts = BiometricAnalyzer.detect_anomalies(
            snapshot.wellness_7d, snapshot.activities_7d, snapshot.biometric_baselines
        )
    rhr_outlier_dates = {
        a.reference_id for a in anomaly_alerts if a.code == "RHR_DAILY_OUTLIER_SPIKE"
    }
    hrv_outlier_dates = {
        a.reference_id for a in anomaly_alerts if a.code == "HRV_DAILY_OUTLIER_DROP"
    }
    sleep_glitch_dates = {
        a.reference_id for a in anomaly_alerts if a.code == "SLEEP_DATA_INCOMPLETE_GLITCH"
    }
    flagged_activity_ids = {
        a.reference_id for a in anomaly_alerts if a.category == "activity"
    }
    synced_at_str = _format_synced_at_vn(snapshot)

    lines: list[str] = []
    lines.append(
        "# Báo Cáo Sức Khỏe Tổng Quan & Tập Luyện Đa Môn (Weekly Biometric & Multi-Sport Snapshot)"
    )
    lines.append("")
    lines.append(f"- **Synced at: {synced_at_str}**")
    lines.append(
        f"- **`AS_OF_DATE` (`{snapshot.timezone_name}`):** `{snapshot.as_of_date.isoformat()}`"
    )
    lines.append(
        f"- **`IS_FIRST_MONDAY_OF_MONTH`:** `{snapshot.is_first_monday_of_month}`"
    )
    lines.append(
        f"- **Tuần này (Current 7d):** `{snapshot.window_7d_start.isoformat()}` → `{snapshot.as_of_date.isoformat()}` "
        f"| **Tuần trước (Prev 7d):** `{snapshot.window_prev_7d_start.isoformat()}` → `{snapshot.window_prev_7d_end.isoformat()}`"
    )
    lines.append(
        f"- **So sánh Tháng (`{snapshot.month_comparison_mode}`):** "
        f"{snapshot.month_curr_label} (`{snapshot.month_curr_start.isoformat()}` → `{snapshot.month_curr_end.isoformat()}`) "
        f"vs {snapshot.month_prev_label} (`{snapshot.month_prev_start.isoformat()}` → `{snapshot.month_prev_end.isoformat()}`)"
    )
    lines.append(
        f"- **Thời điểm kết xuất:** `{snapshot.generated_at.strftime('%Y-%m-%d %H:%M:%S %Z')}`"
    )
    lines.append(
        f"- **Trạng thái Anomaly Guard:** "
        f"`{'CLEAN (0 cảnh báo)' if not anomaly_alerts else f'{len(anomaly_alerts)} CẢNH BÁO DỮ LIỆU'}`"
    )
    dc = snapshot.data_coverage
    if dc.total_wellness_days > 0:
        dev_str = ", ".join(dc.watch_devices) if dc.watch_devices else "Unknown"
        rng_str = (
            f"{dc.history_start_date.isoformat()} → {dc.history_end_date.isoformat()}"
            if dc.history_start_date and dc.history_end_date
            else "—"
        )
        lines.append(
            f"- **Phạm vi kho dữ liệu đã đồng bộ:** `{dc.total_wellness_days} ngày Wellness` & "
            f"`{dc.total_activities} buổi tập` (`{rng_str}`) | Thiết bị: `{dev_str}`"
        )
    lines.append("")
    lines.extend(
        _render_anomaly_guard_section(anomaly_flags, anomaly_alerts, snapshot.activities_7d)
    )

    # =========================================================================
    # MỤC 1: Trạng thái Phục hồi, Điểm Sẵn sàng & Tải tập luyện tổng thể
    # =========================================================================
    lines.append("## 1. Trạng Thái Phục Hồi, Điểm Sẵn Sàng & Tải Tập Luyện Tổng Thể")
    lines.append("")
    lines.append(f"- **Phân loại phục hồi:** **{snapshot.recovery_status.value}**")
    lines.append(f"- **Điểm sẵn sàng (Readiness Score):** **{snapshot.recovery_score}/100**")
    flags_str = (
        ", ".join(f"`{fl}`" for fl in snapshot.status_flags)
        if snapshot.status_flags
        else "`NONE`"
    )
    lines.append(f"- **Cờ tín hiệu sinh lý & tải tập:** {flags_str}")

    tl = snapshot.training_load
    if tl.latest_ctl is not None or tl.latest_atl is not None:
        lines.append(
            f"- **Mô hình tải tập Banister:** "
            f"Fitness `CTL = {_fmt_num(tl.latest_ctl, 1)}` | "
            f"Fatigue `ATL = {_fmt_num(tl.latest_atl, 1)}` | "
            f"Form `TSB = {_fmt_signed(tl.latest_tsb, 1)}` | "
            f"Tỷ lệ `ACWR = {_fmt_num(tl.latest_acwr, 2)}`"
        )
    if tl.weekly_monotony is not None or tl.weekly_strain is not None:
        lines.append(
            f"- **Chỉ số Đơn điệu & Sức ép Tuần (Foster):** "
            f"Monotony = `{_fmt_num(tl.weekly_monotony, 2)}` | "
            f"Weekly Strain = `{_fmt_num(tl.weekly_strain, 0)}` | "
            f"Chuỗi ngày tải cao liên tiếp: `{tl.max_consecutive_hard_days} ngày`"
        )
    extra_phys: list[str] = []
    if tl.latest_vo2max is not None:
        extra_phys.append(f"VO2Max ước tính: `{tl.latest_vo2max:.1f} ml/kg/phút`")
    if tl.latest_weight_kg is not None:
        extra_phys.append(f"Cân nặng gần nhất: `{tl.latest_weight_kg:.1f} kg`")
    steps_comp = snapshot.biometric_baselines.get("steps")
    if steps_comp and steps_comp.avg_7d is not None:
        extra_phys.append(f"Bước chân TB 7d: `{steps_comp.avg_7d:,.0f} bước/ngày`")
    if extra_phys:
        lines.append(f"- **Chỉ số thể chất & vận động nền:** {' | '.join(extra_phys)}")

    if snapshot.recovery_correlation.sample_pairs > 0:
        lines.append(
            f"- **Phản ứng sinh học cá nhân hóa:** {snapshot.recovery_correlation.insight_vi}"
        )

    lines.append(f"- **Nhận định tổng hợp:** {snapshot.status_summary_vi}")
    lines.append("")

    if snapshot.wellness_7d:
        lines.append("**Nhật ký Sinh trắc học & Giấc ngủ 7 ngày gần nhất:**")
        lines.append("")
        has_hrv = any(w.hrv_ms is not None for w in snapshot.wellness_7d)
        has_spo2 = any(w.spo2_pct is not None for w in snapshot.wellness_7d)
        has_stress = any(w.stress_score is not None for w in snapshot.wellness_7d)
        has_n3_rem = any(
            w.sleep_n3_min is not None or w.sleep_rem_min is not None
            for w in snapshot.wellness_7d
        )
        headers = [
            "Ngày",
            "RHR (bpm)",
            "Tổng ngủ (giờ)",
            "Sleep Score",
            "Chất lượng ngủ",
            "Bước chân",
            "CTL / ATL / TSB",
        ]
        if has_hrv:
            headers.insert(1, "HRV (ms)")
        if has_n3_rem:
            headers.insert(headers.index("Sleep Score"), "N3 / REM (p)")
        if has_spo2:
            headers.append("SpO2 (%)")
        if has_stress:
            headers.append("Stress")

        lines.append("| " + " | ".join(headers) + " |")
        lines.append("| " + " | ".join(":---:" for _ in headers) + " |")
        for w in snapshot.wellness_7d:
            load_cell = (
                f"{w.ctl:.1f} / {w.atl:.1f} / {_fmt_signed(w.tsb, 1)}"
                if w.ctl is not None and w.atl is not None
                else "—"
            )
            rhr_cell = _fmt_num(w.rhr_bpm, 0)
            if w.date.isoformat() in rhr_outlier_dates and w.rhr_bpm is not None:
                rhr_cell = f"{rhr_cell} ⚠️"
            sleep_cell = _fmt_num(w.sleep_hours, 2)
            if w.date.isoformat() in sleep_glitch_dates and w.sleep_hours is not None:
                sleep_cell = f"{sleep_cell} ⚠️"
            cells = [
                f"`{w.date.isoformat()}`",
                rhr_cell,
                sleep_cell,
                _fmt_num(w.sleep_score, 0),
                w.sleep_quality_label,
                f"{w.steps:,}" if w.steps is not None else "—",
                load_cell,
            ]
            if has_hrv:
                hrv_cell = _fmt_num(w.hrv_ms, 1)
                if w.date.isoformat() in hrv_outlier_dates and w.hrv_ms is not None:
                    hrv_cell = f"{hrv_cell} ⚠️"
                cells.insert(1, hrv_cell)
            if has_n3_rem:
                n3_s = _fmt_num(w.sleep_n3_min, 0)
                rem_s = _fmt_num(w.sleep_rem_min, 0)
                cells.insert(headers.index("N3 / REM (p)"), f"{n3_s} / {rem_s}")
            if has_spo2:
                cells.append(_fmt_num(w.spo2_pct, 1))
            if has_stress:
                cells.append(_fmt_num(w.stress_score, 0))
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    # =========================================================================
    # MỤC 2: Xu hướng Sinh trắc học & Giấc ngủ (Tuần này vs Tuần trước + Nền 30d)
    # =========================================================================
    lines.append("## 2. Xu Hướng Sinh Trắc Học & Giấc Ngủ (Tuần Này vs Tuần Trước & Nền 30 Ngày)")
    lines.append("")
    lines.append(
        "| Chỉ số | Tuần này (7d) | Tuần trước (8-14d) | Thay đổi WoW | Nền 30 ngày (±SD) | Lệch vs Nền 30d | Đánh giá |"
    )
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")

    for key, comp in snapshot.biometric_baselines.items():
        decimals = 0 if key == "steps" else 1
        baseline_str = _fmt_num(comp.avg_30d, decimals, f" {comp.unit}")
        if comp.avg_30d is not None and comp.std_30d is not None:
            baseline_str += f" (±{comp.std_30d:.{decimals}f})"
        wow_str = _fmt_delta_pair(comp.wow_delta_abs, comp.wow_delta_pct, decimals)
        base_delta_str = _fmt_delta_pair(comp.delta_abs, comp.delta_pct, decimals)
        lines.append(
            f"| **{comp.metric_name}** | {_fmt_num(comp.avg_7d, decimals, f' {comp.unit}')} "
            f"| {_fmt_num(comp.avg_prev_7d, decimals, f' {comp.unit}')} | {wow_str} "
            f"| {baseline_str} | {base_delta_str} | {comp.interpretation} |"
        )
    lines.append("")
    if snapshot.unavailable_metrics:
        lines.append(
            f"> _Ghi chú đồng bộ: Nguồn thiết bị hiện không xuất "
            f"{', '.join(f'`{m}`' for m in snapshot.unavailable_metrics)}; các trường rỗng đã được ẩn tự động._"
        )
        lines.append("")

    # =========================================================================
    # MỤC 3: Bức tranh Vận động Đa môn Chi tiết (WoW + Highlighted Sessions)
    # =========================================================================
    ms_w = snapshot.multisport_wow
    lines.append("## 3. Bức Tranh Vận Động Đa Môn Chi Tiết (Tuần Này vs Tuần Trước — WoW)")
    lines.append("")
    lines.append(
        f"- **Số ngày có tập luyện:** `{ms_w.active_days_curr}/7 ngày` (Tuần trước: `{ms_w.active_days_prev}/7 ngày`) "
        f"| **Tổng số buổi tập:** `{ms_w.sessions_curr} buổi` (`{_fmt_signed(float(ms_w.sessions_delta), 0)} buổi`)"
    )
    lines.append(
        f"- **Tổng thời lượng vận động:** `{_fmt_hours_mins(ms_w.duration_min_curr)}` (`{_fmt_signed(ms_w.duration_delta_pct, 1, '%')}` WoW) "
        f"| **Tổng Calo tập luyện:** `{ms_w.calories_curr:,.0f} kcal` (`{_fmt_signed(ms_w.calories_delta_pct, 1, '%')}` WoW) "
        f"| **Tổng tải ICU Load:** `{ms_w.load_curr:.0f}` (`{_fmt_signed(ms_w.load_delta_pct, 1, '%')}` WoW)"
    )
    hz7 = snapshot.hr_zones_7d
    if hz7.total_tracked_min > 0:
        lines.append(
            f"- **Phân vùng Nhịp tim 5-Zones (7d):** "
            f"Z1 `{hz7.z1_min:.0f}p` • Z2 `{hz7.z2_min:.0f}p` (Aerobic nền `{hz7.low_aerobic_pct:.0f}%`) | "
            f"Z3 `{hz7.z3_min:.0f}p` • Z4 `{hz7.z4_min:.0f}p` (`{hz7.moderate_tempo_pct:.0f}%`) | "
            f"Z5 `{hz7.z5_min:.0f}p` (`{hz7.high_anaerobic_pct:.0f}%`) → _{hz7.polarization_note_vi}_"
        )
    lines.append("")
    lines.extend(_render_multisport_table(ms_w, "7d", "Trước"))
    lines.append("")

    # 3.1. Nhật ký các buổi tập nổi bật của MỌI môn trong tuần
    lines.extend(
        _render_highlighted_workouts(snapshot.highlighted_activities_7d, flagged_activity_ids)
    )

    # 3.2. Tiểu mục ẩn có điều kiện: CHỈ hiển thị khi tuần hiện tại có >= 1 buổi bơi
    s7 = snapshot.swim_summary_7d
    has_swim_7d = s7.sessions_count > 0 and len(snapshot.swim_sessions_7d) > 0
    if has_swim_7d:
        lines.append("### 3.2. Phụ Lục Kiểm Toán Dữ Liệu Cảm Biến Bơi Lội (.FIT Sensor Audit)")
        lines.append("")
        lines.append(
            f"- **Tóm tắt khử nhiễu (`{s7.sessions_count} buổi`):** Cự ly thực **`{s7.true_total_distance_m:.0f} m`** "
            f"(đồng hồ báo `{s7.raw_total_distance_m:.0f} m`, đã lọc `-{s7.phantom_distance_removed_m:.0f} m / {s7.phantom_laps_removed} vòng ảo`) "
            f"| True Pace TB: `{s7.avg_true_pace_per_100m_str}/100m` | True SWOLF: `{_fmt_num(s7.avg_true_swolf, 1)}`"
        )
        lines.append("")
        lines.append(
            "| Thời điểm | Tên buổi | Kiểu bơi | Raw → True (m) | Vòng ảo | True Pace | SWOLF | HR TB |"
        )
        lines.append("| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
        for sess in snapshot.swim_sessions_7d:
            dt_str = f"{sess.session_date.isoformat()} {sess.start_time.strftime('%H:%M')}"
            dist_cell = f"{sess.raw_distance_m:.0f} → **{sess.true_distance_m:.0f}m**"
            phantom_cell = f"-{sess.phantom_laps_count}" if sess.phantom_laps else "0"
            lines.append(
                f"| `{dt_str}` | {_md_safe_cell(sess.name)} | `{_md_safe_cell(sess.primary_stroke)}` | {dist_cell} "
                f"| {phantom_cell} | **{sess.true_pace_per_100m_str}** "
                f"| {_fmt_num(sess.true_swolf, 1)} | {_fmt_num(sess.avg_hr_bpm, 0)} |"
            )
        lines.append("")

    # =========================================================================
    # MỤC 4: Xu hướng Sức khỏe Toàn tháng (Tháng này vs Tháng trước - MoM)
    # =========================================================================
    ms_m = snapshot.multisport_mom
    sc_m = snapshot.swim_summary_curr_month
    sp_m = snapshot.swim_summary_prev_month

    if snapshot.is_first_monday_of_month:
        lines.append(
            f"## 4. Xu Hướng Sức Khỏe Toàn Tháng Đầy Đủ ({snapshot.month_curr_label} vs {snapshot.month_prev_label} — MoM)"
        )
        lines.append("")
        lines.append(
            "> **Chế độ Báo cáo Đầu Tháng (`IS_FIRST_MONDAY_OF_MONTH = True`):** "
            "Xuất đầy đủ phân tích sinh trắc học và khối lượng vận động đa môn của toàn tháng."
        )
        lines.append("")
        lines.append("### 4.1. Sinh Trắc Học & Giấc Ngủ Toàn Tháng (MoM)")
        lines.append("")
        lines.append(
            f"| Chỉ số | {snapshot.month_curr_label} | {snapshot.month_prev_label} | Thay đổi MoM | Số ngày | Đánh giá |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :--- |")
        for key, mc in snapshot.monthly_biometrics.items():
            decimals = 0 if key == "steps" else 1
            mom_str = _fmt_delta_pair(mc.mom_delta_abs, mc.mom_delta_pct, decimals)
            lines.append(
                f"| **{mc.metric_name}** | {_fmt_num(mc.avg_curr_month, decimals, f' {mc.unit}')} "
                f"| {_fmt_num(mc.avg_prev_month, decimals, f' {mc.unit}')} | {mom_str} "
                f"| {mc.days_curr}/{mc.days_prev} | {mc.interpretation} |"
            )
        lines.append("")

        lines.append("### 4.2. Vận Động Đa Môn Toàn Tháng (MoM)")
        lines.append("")
        lines.extend(
            _render_multisport_table(
                ms_m, snapshot.month_curr_label, snapshot.month_prev_label
            )
        )
        lines.append("")

        if sc_m.sessions_count > 0:
            lines.append("### 4.3. Ghi Chú Khử Nhiễu Cự Ly Bơi Toàn Tháng")
            lines.append("")
            lines.append(
                f"- **{snapshot.month_curr_label}:** `{sc_m.sessions_count} buổi` | True Distance: **`{sc_m.true_total_distance_m:.0f} m`** "
                f"(đã lọc `-{sc_m.phantom_distance_removed_m:.0f} m`) | True Pace: `{sc_m.avg_true_pace_per_100m_str}/100m` "
                f"| True SWOLF: `{_fmt_num(sc_m.avg_true_swolf, 1)}`"
            )
            if sp_m.sessions_count > 0:
                lines.append(
                    f"- **{snapshot.month_prev_label}:** `{sp_m.sessions_count} buổi` | True Distance: `{sp_m.true_total_distance_m:.0f} m` "
                    f"| True Pace: `{sp_m.avg_true_pace_per_100m_str}/100m` | True SWOLF: `{_fmt_num(sp_m.avg_true_swolf, 1)}`"
                )
            lines.append("")
    else:
        lines.append(
            f"## 4. Tóm Tắt Xu Hướng Toàn Tháng ({snapshot.month_curr_label} vs {snapshot.month_prev_label} — MoM)"
        )
        lines.append("")
        lines.append(
            "> _Bảng tóm tắt gọn định kỳ hàng tuần (`IS_FIRST_MONDAY_OF_MONTH = False`). "
            "Báo cáo phân rã chi tiết từng môn toàn tháng sẽ tự động bung đầy đủ vào sáng Thứ Hai đầu tiên của tháng._"
        )
        lines.append("")
        lines.append(
            f"| Hạng mục Toàn Tháng | {snapshot.month_curr_label} | {snapshot.month_prev_label} | Chênh lệch MoM |"
        )
        lines.append("| :--- | :---: | :---: | :---: |")

        compact_keys = (
            "rhr_bpm",
            "hrv_ms",
            "sleep_total_min",
            "sleep_n3_min",
            "sleep_rem_min",
            "sleep_score",
            "spo2_pct",
            "stress_score",
            "steps",
            "weight_kg",
            "ctl",
            "tsb",
        )
        for key in compact_keys:
            mc = snapshot.monthly_biometrics.get(key)
            if not mc:
                continue
            decimals = 0 if key == "steps" else 1
            lines.append(
                f"| **{mc.metric_name}** | {_fmt_num(mc.avg_curr_month, decimals, f' {mc.unit}')} "
                f"| {_fmt_num(mc.avg_prev_month, decimals, f' {mc.unit}')} "
                f"| {_fmt_delta_pair(mc.mom_delta_abs, mc.mom_delta_pct, decimals)} |"
            )

        lines.append(
            f"| **Tổng buổi tập đa môn** | **{ms_m.sessions_curr} buổi** ({ms_m.active_days_curr} ngày) "
            f"| {ms_m.sessions_prev} buổi ({ms_m.active_days_prev} ngày) "
            f"| {_fmt_signed(float(ms_m.sessions_delta), 0)} buổi |"
        )
        lines.append(
            f"| **Tổng thời lượng tập đa môn** | **{_fmt_hours_mins(ms_m.duration_min_curr)}** "
            f"| {_fmt_hours_mins(ms_m.duration_min_prev)} "
            f"| {_fmt_signed(ms_m.duration_delta_pct, 1, '%')} |"
        )
        lines.append(
            f"| **Tổng Calo tập luyện** | **{ms_m.calories_curr:,.0f} kcal** "
            f"| {ms_m.calories_prev:,.0f} kcal "
            f"| {_fmt_signed(ms_m.calories_delta_pct, 1, '%')} |"
        )
        lines.append(
            f"| **Tổng tải vận động (ICU Load)** | **{ms_m.load_curr:.0f}** "
            f"| {ms_m.load_prev:.0f} "
            f"| {_fmt_signed(ms_m.load_delta_pct, 1, '%')} |"
        )
        if has_swim_7d and sc_m.sessions_count > 0:
            lines.append(
                f"| **Cự ly bơi thực tế** | **{sc_m.true_total_distance_m:.0f} m** (SWOLF {_fmt_num(sc_m.avg_true_swolf, 1)}) "
                f"| {sp_m.true_total_distance_m:.0f} m "
                f"| {_fmt_signed(sc_m.true_total_distance_m - sp_m.true_total_distance_m, 0, ' m')} |"
            )
        lines.append("")

    # =========================================================================
    # MỤC 5: Hướng dẫn dành cho Gemini Spark (Không nhắc bơi lội khi tuần có 0 buổi bơi)
    # =========================================================================
    active_groups = [r.sport_group for r in ms_w.by_sport if r.sessions_curr > 0]
    active_desc = (
        ", ".join(active_groups)
        if active_groups
        else "các nhóm môn kháng lực, tim mạch và vận động hàng ngày"
    )

    lines.append("## 5. Hướng Dẫn Phân Tích Dành Cho Gemini Spark (Monday Health Briefing)")
    lines.append("")
    deep_prompt_bits = [
        lbl
        for key, lbl in (
            ("hrv_ms", "`HRV`"),
            ("sleep_n3_min", "`N3`"),
            ("sleep_rem_min", "`REM`"),
            ("spo2_pct", "`SpO2`"),
            ("stress_score", "`Stress`"),
        )
        if key in snapshot.biometric_baselines
    ]
    deep_prompt_clause = f", {', '.join(deep_prompt_bits)}" if deep_prompt_bits else ""
    lines.append(
        f"1. **Đánh giá Phục hồi Thần kinh Tự chủ & Giấc ngủ:** Đối chiếu điểm sẵn sàng `{snapshot.recovery_score}/100` "
        f"(`{snapshot.recovery_status.value}`), biến thiên `RHR`, thời lượng/điểm giấc ngủ{deep_prompt_clause} và chỉ số `TSB / ACWR` "
        "với đường nền 30 ngày để xác định mức độ thích nghi sinh lý."
    )
    lines.append(
        f"2. **Cân bằng Tải Tập Luyện Đa Môn ({active_desc}):** Phân tích tỷ trọng thời lượng, calo tiêu hao, "
        "cường độ nhịp tim (`HR TB / Max`) và sự cân đối giữa sức bền tim mạch (Cardio) với sức mạnh kháng lực (Resistance) "
        "so với tuần trước (`WoW`)."
    )
    bullet_idx = 3
    if has_swim_7d:
        lines.append(
            f"{bullet_idx}. **Đối chiếu Cự ly Bơi Đã Khử Nhiễu:** Sử dụng số liệu thực sau lọc vòng ảo ở Mục 3.2 "
            "khi tính khối lượng vận động dưới nước."
        )
        bullet_idx += 1

    if snapshot.is_first_monday_of_month:
        lines.append(
            f"{bullet_idx}. **Tổng kết Chiến lược Đầu Tháng (`IS_FIRST_MONDAY_OF_MONTH = True`):** Dựa vào Mục 4 để tổng kết "
            f"toàn diện {snapshot.month_curr_label} so với {snapshot.month_prev_label} và đề xuất mục tiêu thể lực cho tháng mới."
        )
    else:
        lines.append(
            f"{bullet_idx}. **Khuyến nghị Điều chỉnh Tuần tới:** Đề xuất lịch phân bổ buổi tập, cường độ mục tiêu và chiến lược "
            f"ngủ hồi phục phù hợp với trạng thái `{snapshot.recovery_status.value}`."
        )
    lines.append("")
    return "\n".join(lines)
