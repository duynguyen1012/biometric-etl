"""Render holistic Health & Multi-Sport Markdown/JSON reports and sync onto Google Drive."""

from __future__ import annotations

import base64
import json
import logging
import os
import random
import tempfile
import time
from pathlib import Path
from typing import Any

import google_auth_httplib2
import httplib2
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from src.config import Settings
from src.models import ActivityRecord, MultiSportPeriodComparison, WeeklySnapshot

logger = logging.getLogger(__name__)

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]
DRIVE_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


def atomic_write_text(target_path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a same-directory temporary file and `os.replace`."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(content)
            fh.flush()
        os.replace(str(tmp_path), str(target_path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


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


def _render_highlighted_workouts(activities: list[ActivityRecord]) -> list[str]:
    lines: list[str] = []
    if not activities:
        return lines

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
        lines.append(
            f"| `{dt_str}` | {_md_safe_cell(act.sport_group)} | {_md_safe_cell(act.name)} | {dur_str} "
            f"| {dist_str} | {cal_str} | {hr_str} | {load_str} |"
        )
    lines.append("")
    return lines


def render_markdown_report(snapshot: WeeklySnapshot) -> str:
    """Render holistic Biometric & Multi-Sport Snapshot (with conditional Swim Audit)."""
    lines: list[str] = []
    lines.append(
        "# Báo Cáo Sức Khỏe Tổng Quan & Tập Luyện Đa Môn (Weekly Biometric & Multi-Sport Snapshot)"
    )
    lines.append("")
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
    lines.append("")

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
        if has_spo2:
            headers.append("SpO2 (%)")

        lines.append("| " + " | ".join(headers) + " |")
        lines.append("| " + " | ".join(":---:" for _ in headers) + " |")
        for w in snapshot.wellness_7d:
            load_cell = (
                f"{w.ctl:.1f} / {w.atl:.1f} / {_fmt_signed(w.tsb, 1)}"
                if w.ctl is not None and w.atl is not None
                else "—"
            )
            cells = [
                f"`{w.date.isoformat()}`",
                _fmt_num(w.rhr_bpm, 0),
                _fmt_num(w.sleep_hours, 2),
                _fmt_num(w.sleep_score, 0),
                w.sleep_quality_label,
                f"{w.steps:,}" if w.steps is not None else "—",
                load_cell,
            ]
            if has_hrv:
                cells.insert(1, _fmt_num(w.hrv_ms, 1))
            if has_spo2:
                cells.append(_fmt_num(w.spo2_pct, 1))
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
    lines.extend(_render_highlighted_workouts(snapshot.highlighted_activities_7d))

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

        compact_keys = ("rhr_bpm", "sleep_total_min", "sleep_score", "steps", "weight_kg", "ctl", "tsb")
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
    lines.append(
        f"1. **Đánh giá Phục hồi Thần kinh Tự chủ & Giấc ngủ:** Đối chiếu điểm sẵn sàng `{snapshot.recovery_score}/100` "
        f"(`{snapshot.recovery_status.value}`), biến thiên `RHR`, thời lượng/điểm giấc ngủ và chỉ số `TSB / ACWR` "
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


def export_snapshot_locally(
    snapshot: WeeklySnapshot,
    export_dir: Path,
    md_filename: str,
    json_filename: str,
) -> tuple[Path, Path]:
    """Write clean Markdown and JSON snapshot files atomically to local disk."""
    export_dir.mkdir(parents=True, exist_ok=True)
    md_path = export_dir / md_filename
    json_path = export_dir / json_filename

    md_content = render_markdown_report(snapshot)
    json_content = snapshot.model_dump_json(indent=2)

    atomic_write_text(md_path, md_content, encoding="utf-8")
    atomic_write_text(json_path, json_content, encoding="utf-8")

    logger.info("Saved local Markdown report to %s", md_path)
    logger.info("Saved local JSON snapshot to %s", json_path)
    return md_path, json_path


def _load_service_account_info(settings: Settings) -> dict[str, Any]:
    """Parse Google Service Account dictionary from raw/base64 JSON env or file path."""
    raw_secret = settings.gdrive_service_account_json.get_secret_value().strip()
    if raw_secret:
        if raw_secret.startswith("{"):
            return json.loads(raw_secret)
        decoded = base64.b64decode(raw_secret).decode("utf-8")
        return json.loads(decoded)

    if settings.gdrive_service_account_file:
        sa_path = settings.gdrive_service_account_file.expanduser()
        if sa_path.is_file():
            return json.loads(sa_path.read_text(encoding="utf-8"))

    raise ValueError("Unable to load Google Service Account credentials.")


class GoogleDriveExporter:
    """Uploads and overwrites fixed report files in a target Google Drive folder."""

    def __init__(
        self,
        settings: Settings,
        drive_service: Any | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.settings = settings
        self.folder_id = settings.gdrive_folder_id.strip()
        self.max_retries = settings.intervals_max_retries
        self._sleep = sleep_fn
        if drive_service is not None:
            self._service = drive_service
        else:
            sa_info = _load_service_account_info(settings)
            creds = service_account.Credentials.from_service_account_info(
                sa_info, scopes=DRIVE_SCOPES
            )
            authed_http = google_auth_httplib2.AuthorizedHttp(
                creds,
                http=httplib2.Http(timeout=settings.intervals_timeout_sec),
            )
            self._service = build(
                "drive", "v3", http=authed_http, cache_discovery=False
            )

    def _execute_with_retry(self, request_obj: Any, operation_desc: str) -> dict[str, Any]:
        """Execute a Google Drive API request with exponential backoff on 429/5xx & socket timeouts."""
        for attempt in range(self.max_retries + 1):
            try:
                return dict(request_obj.execute())
            except HttpError as exc:
                status = getattr(exc.resp, "status", 0)
                if status in DRIVE_RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    delay = (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
                    logger.warning(
                        "Google Drive API HTTP %d on %s (attempt %d/%d). Retrying in %.2fs...",
                        status,
                        operation_desc,
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise
            except (TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    delay = (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
                    logger.warning(
                        "Transient network error '%s' on Google Drive %s (attempt %d/%d). Retrying in %.2fs...",
                        exc,
                        operation_desc,
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise RuntimeError(
                    f"Google Drive network timeout/error during {operation_desc}: {exc}"
                ) from exc
        raise RuntimeError(f"Exhausted retries during Google Drive {operation_desc}")

    def upload_or_overwrite(
        self, local_path: Path, remote_filename: str, mime_type: str
    ) -> str:
        """Overwrite existing file by name in target Drive folder, or create if absent."""
        escaped_name = remote_filename.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"'{self.folder_id}' in parents and "
            f"name = '{escaped_name}' and trashed = false"
        )
        search_req = self._service.files().list(
            q=query,
            spaces="drive",
            fields="files(id, name)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        search_resp = self._execute_with_retry(search_req, f"list('{remote_filename}')")
        existing_files = search_resp.get("files", [])
        media = MediaFileUpload(str(local_path), mimetype=mime_type, resumable=False)

        if existing_files:
            target_id = existing_files[0]["id"]
            update_req = self._service.files().update(
                fileId=target_id,
                media_body=media,
                supportsAllDrives=True,
                fields="id, name",
            )
            updated = self._execute_with_retry(update_req, f"update('{remote_filename}')")
            logger.info("Overwrote existing Google Drive file '%s'.", remote_filename)
            return str(updated["id"])

        try:
            create_req = self._service.files().create(
                body={"name": remote_filename, "parents": [self.folder_id]},
                media_body=media,
                supportsAllDrives=True,
                fields="id, name",
            )
            created = self._execute_with_retry(create_req, f"create('{remote_filename}')")
        except HttpError as exc:
            raw_body = (
                exc.content.decode("utf-8", errors="ignore")
                if getattr(exc, "content", None)
                else ""
            )
            if exc.resp.status == 403 and (
                "storageQuotaExceeded" in str(exc) or "storageQuotaExceeded" in raw_body
            ):
                raise RuntimeError(
                    f"Google Drive từ chối tạo mới '{remote_filename}' do Service Account không có quota riêng trên My Drive cá nhân. "
                    f"Hãy tạo sẵn 1 file trống trùng tên '{remote_filename}' trong thư mục Drive được chia sẻ bằng tài khoản Google cá nhân "
                    f"của bạn để Service Account ghi đè (files.update) vĩnh viễn không tốn quota."
                ) from exc
            raise

        logger.info("Created new Google Drive file '%s' in target folder.", remote_filename)
        return str(created["id"])

    def publish_snapshot_files(self, md_path: Path, json_path: Path) -> dict[str, str]:
        """Upload both Markdown and JSON reports to the configured Google Drive folder."""
        md_id = self.upload_or_overwrite(
            local_path=md_path,
            remote_filename=self.settings.gdrive_report_md_filename,
            mime_type="text/markdown",
        )
        json_id = self.upload_or_overwrite(
            local_path=json_path,
            remote_filename=self.settings.gdrive_report_json_filename,
            mime_type="application/json",
        )
        return {"markdown_file_id": md_id, "json_file_id": json_id}
