"""SQLite persistence layer with UPSERT idempotency for wellness, multi-sport activities, and swim sessions."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, UTC
from pathlib import Path
from collections.abc import Iterator

from src.models import ActivityRecord, CleanedSwimSession, Wellness

logger = logging.getLogger(__name__)

_SCHEMA_LOCK = threading.Lock()
_INITIALIZED_DBS: dict[Path, tuple[int, int]] = {}


class BiometricStorage:
    """Idempotent SQLite repository for daily wellness, all sports activities, and cleaned swims."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema_once()

    @staticmethod
    def _file_signature(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        if st.st_size <= 0:
            return None
        return (st.st_ino, st.st_ctime_ns)

    def _ensure_schema_once(self) -> None:
        resolved = self.db_path.resolve()
        sig = self._file_signature(resolved)
        with _SCHEMA_LOCK:
            if sig is not None and _INITIALIZED_DBS.get(resolved) == sig:
                return
            try:
                self._init_schema()
            except sqlite3.DatabaseError as exc:
                logger.error(
                    "Corrupted SQLite database detected at '%s' (%s); quarantining and re-initializing.",
                    self.db_path,
                    exc,
                )
                self._quarantine_corrupt_files()
                self._init_schema()
            new_sig = self._file_signature(resolved)
            if new_sig is not None:
                _INITIALIZED_DBS[resolved] = new_sig

    def _quarantine_corrupt_files(self) -> Path | None:
        """Move corrupted `.db` (and `-wal`/`-shm` sidecars) aside to `.corrupt.<ts>.bak`."""
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup_path: Path | None = None
        if self.db_path.exists():
            backup_path = self.db_path.with_name(f"{self.db_path.name}.corrupt.{ts}.bak")
            shutil.move(str(self.db_path), str(backup_path))
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{self.db_path}{suffix}")
            if sidecar.exists():
                sidecar.unlink(missing_ok=True)
        _INITIALIZED_DBS.pop(self.db_path.resolve(), None)
        return backup_path

    def verify_or_recover_db(self) -> bool:
        """Run `PRAGMA quick_check;`. Returns True if healthy, or quarantines & rebuilds if corrupt."""
        try:
            with self._connect(readonly=True) as conn:
                rows = conn.execute("PRAGMA quick_check;").fetchall()
                ok = bool(rows) and all(str(r[0]).lower() == "ok" for r in rows)
                if ok:
                    return True
                logger.error("SQLite quick_check failed on '%s': %s", self.db_path, [r[0] for r in rows])
        except sqlite3.DatabaseError as exc:
            logger.error("SQLite integrity error on '%s': %s", self.db_path, exc)

        with _SCHEMA_LOCK:
            self._quarantine_corrupt_files()
            self._init_schema()
            sig = self._file_signature(self.db_path.resolve())
            if sig is not None:
                _INITIALIZED_DBS[self.db_path.resolve()] = sig
        return False

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 15000;")
            if not readonly:
                conn.execute("PRAGMA foreign_keys = ON;")
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA synchronous = NORMAL;")
            if readonly:
                yield conn
            else:
                with conn:
                    yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS wellness_daily (
                    date TEXT PRIMARY KEY,
                    rhr_bpm REAL,
                    sleep_total_min REAL,
                    sleep_score REAL,
                    sleep_quality INTEGER,
                    steps INTEGER,
                    vo2max REAL,
                    weight_kg REAL,
                    ctl REAL,
                    atl REAL,
                    ramp_rate REAL,
                    hrv_ms REAL,
                    sleep_n3_min REAL,
                    sleep_rem_min REAL,
                    sleep_light_min REAL,
                    spo2_pct REAL,
                    stress_score REAL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS activities_all (
                    activity_id TEXT PRIMARY KEY,
                    start_date_local TEXT NOT NULL,
                    activity_date TEXT NOT NULL,
                    type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    moving_time_sec REAL NOT NULL,
                    elapsed_time_sec REAL,
                    distance_m REAL,
                    calories REAL,
                    avg_hr REAL,
                    max_hr REAL,
                    icu_training_load REAL,
                    trimp REAL,
                    source TEXT,
                    device_name TEXT,
                    average_speed_mps REAL,
                    elevation_gain_m REAL,
                    avg_cadence REAL,
                    hr_recovery_bpm INTEGER,
                    hr_zones_json TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_activities_all_date
                    ON activities_all(activity_date);

                CREATE TABLE IF NOT EXISTS swim_sessions (
                    activity_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    session_date TEXT NOT NULL,
                    pool_length_m REAL NOT NULL,
                    primary_stroke TEXT NOT NULL DEFAULT 'unknown',
                    data_source TEXT NOT NULL,
                    raw_distance_m REAL NOT NULL,
                    raw_moving_time_sec REAL NOT NULL,
                    raw_laps_count INTEGER NOT NULL,
                    valid_laps_count INTEGER NOT NULL,
                    phantom_laps_count INTEGER NOT NULL,
                    rest_laps_count INTEGER NOT NULL,
                    true_distance_m REAL NOT NULL,
                    distance_error_m REAL NOT NULL,
                    true_moving_time_sec REAL NOT NULL,
                    true_pace_per_100m_sec REAL,
                    true_pace_per_100m_str TEXT NOT NULL,
                    true_strokes_per_25m REAL,
                    true_swolf REAL,
                    avg_hr_bpm REAL,
                    max_hr_bpm REAL,
                    training_load REAL,
                    session_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_swim_sessions_date
                    ON swim_sessions(session_date);

                CREATE TABLE IF NOT EXISTS swim_laps (
                    activity_id TEXT NOT NULL,
                    lap_index INTEGER NOT NULL,
                    start_time TEXT,
                    is_active INTEGER NOT NULL,
                    is_phantom INTEGER NOT NULL,
                    anomaly_reason TEXT,
                    distance_m REAL NOT NULL,
                    duration_sec REAL NOT NULL,
                    strokes INTEGER,
                    stroke_type TEXT NOT NULL,
                    avg_cadence_spm REAL,
                    avg_hr_bpm REAL,
                    swolf REAL,
                    pace_per_100m_sec REAL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (activity_id, lap_index),
                    FOREIGN KEY (activity_id)
                        REFERENCES swim_sessions(activity_id)
                        ON DELETE CASCADE
                );
                """
            )
            self._ensure_columns(
                conn,
                "wellness_daily",
                {
                    "sleep_quality": "INTEGER",
                    "steps": "INTEGER",
                    "vo2max": "REAL",
                    "weight_kg": "REAL",
                    "ctl": "REAL",
                    "atl": "REAL",
                    "ramp_rate": "REAL",
                    "stress_score": "REAL",
                },
            )
            self._ensure_columns(
                conn,
                "swim_sessions",
                {"primary_stroke": "TEXT NOT NULL DEFAULT 'unknown'"},
            )
            self._ensure_columns(
                conn,
                "activities_all",
                {
                    "elapsed_time_sec": "REAL",
                    "trimp": "REAL",
                    "source": "TEXT",
                    "device_name": "TEXT",
                    "average_speed_mps": "REAL",
                    "elevation_gain_m": "REAL",
                    "avg_cadence": "REAL",
                    "hr_recovery_bpm": "INTEGER",
                    "hr_zones_json": "TEXT",
                },
            )

    @staticmethod
    def _ensure_columns(
        conn: sqlite3.Connection, table: str, expected_cols: dict[str, str]
    ) -> None:
        existing = {
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table});").fetchall()
        }
        for col_name, col_type in expected_cols.items():
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type};")

    def upsert_wellness(self, records: list[Wellness]) -> int:
        """Insert or update daily wellness records idempotently by date."""
        if not records:
            return 0
        now_iso = datetime.now(UTC).isoformat()
        rows = [
            (
                rec.date.isoformat(),
                rec.rhr_bpm,
                rec.sleep_total_min,
                rec.sleep_score,
                rec.sleep_quality,
                rec.steps,
                rec.vo2max,
                rec.weight_kg,
                rec.ctl,
                rec.atl,
                rec.ramp_rate,
                rec.hrv_ms,
                rec.sleep_n3_min,
                rec.sleep_rem_min,
                rec.sleep_light_min,
                rec.spo2_pct,
                rec.stress_score,
                now_iso,
            )
            for rec in records
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO wellness_daily (
                    date, rhr_bpm, sleep_total_min, sleep_score, sleep_quality,
                    steps, vo2max, weight_kg, ctl, atl, ramp_rate,
                    hrv_ms, sleep_n3_min, sleep_rem_min, sleep_light_min, spo2_pct,
                    stress_score, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    rhr_bpm = COALESCE(excluded.rhr_bpm, wellness_daily.rhr_bpm),
                    sleep_total_min = CASE
                        WHEN excluded.sleep_n3_min IS NOT NULL
                          OR excluded.sleep_rem_min IS NOT NULL
                          OR excluded.sleep_light_min IS NOT NULL
                        THEN COALESCE(excluded.sleep_total_min, wellness_daily.sleep_total_min)
                        WHEN wellness_daily.sleep_n3_min IS NOT NULL
                          OR wellness_daily.sleep_rem_min IS NOT NULL
                          OR wellness_daily.sleep_light_min IS NOT NULL
                        THEN wellness_daily.sleep_total_min
                        ELSE COALESCE(excluded.sleep_total_min, wellness_daily.sleep_total_min)
                    END,
                    sleep_score = COALESCE(excluded.sleep_score, wellness_daily.sleep_score),
                    sleep_quality = COALESCE(excluded.sleep_quality, wellness_daily.sleep_quality),
                    steps = COALESCE(excluded.steps, wellness_daily.steps),
                    vo2max = COALESCE(excluded.vo2max, wellness_daily.vo2max),
                    weight_kg = COALESCE(excluded.weight_kg, wellness_daily.weight_kg),
                    ctl = COALESCE(excluded.ctl, wellness_daily.ctl),
                    atl = COALESCE(excluded.atl, wellness_daily.atl),
                    ramp_rate = COALESCE(excluded.ramp_rate, wellness_daily.ramp_rate),
                    hrv_ms = COALESCE(excluded.hrv_ms, wellness_daily.hrv_ms),
                    sleep_n3_min = COALESCE(excluded.sleep_n3_min, wellness_daily.sleep_n3_min),
                    sleep_rem_min = COALESCE(excluded.sleep_rem_min, wellness_daily.sleep_rem_min),
                    sleep_light_min = COALESCE(excluded.sleep_light_min, wellness_daily.sleep_light_min),
                    spo2_pct = COALESCE(excluded.spo2_pct, wellness_daily.spo2_pct),
                    stress_score = COALESCE(excluded.stress_score, wellness_daily.stress_score),
                    updated_at = excluded.updated_at;
                """,
                rows,
            )
        logger.info("Upserted %d wellness daily records into SQLite.", len(rows))
        return len(rows)

    def upsert_activities(self, activities: list[ActivityRecord]) -> int:
        """Insert or update all multi-sport activities idempotently in `activities_all`."""
        if not activities:
            return 0
        now_iso = datetime.now(UTC).isoformat()
        rows = [
            (
                act.activity_id,
                act.start_date_local.isoformat(),
                act.activity_date.isoformat(),
                act.type,
                act.name,
                act.moving_time_sec,
                act.elapsed_time_sec,
                act.distance_m,
                act.calories,
                act.avg_hr,
                act.max_hr,
                act.icu_training_load,
                act.trimp,
                act.source,
                act.device_name,
                act.average_speed_mps,
                act.elevation_gain_m,
                act.avg_cadence,
                act.hr_recovery_bpm,
                json.dumps(act.hr_zone_sec) if act.hr_zone_sec else None,
                now_iso,
            )
            for act in activities
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO activities_all (
                    activity_id, start_date_local, activity_date, type, name,
                    moving_time_sec, elapsed_time_sec, distance_m, calories, avg_hr, max_hr,
                    icu_training_load, trimp, source, device_name, average_speed_mps,
                    elevation_gain_m, avg_cadence, hr_recovery_bpm, hr_zones_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(activity_id) DO UPDATE SET
                    start_date_local = excluded.start_date_local,
                    activity_date = excluded.activity_date,
                    type = excluded.type,
                    name = excluded.name,
                    moving_time_sec = excluded.moving_time_sec,
                    elapsed_time_sec = COALESCE(excluded.elapsed_time_sec, activities_all.elapsed_time_sec),
                    distance_m = excluded.distance_m,
                    calories = excluded.calories,
                    avg_hr = excluded.avg_hr,
                    max_hr = excluded.max_hr,
                    icu_training_load = excluded.icu_training_load,
                    trimp = COALESCE(excluded.trimp, activities_all.trimp),
                    source = COALESCE(excluded.source, activities_all.source),
                    device_name = COALESCE(excluded.device_name, activities_all.device_name),
                    average_speed_mps = COALESCE(excluded.average_speed_mps, activities_all.average_speed_mps),
                    elevation_gain_m = COALESCE(excluded.elevation_gain_m, activities_all.elevation_gain_m),
                    avg_cadence = COALESCE(excluded.avg_cadence, activities_all.avg_cadence),
                    hr_recovery_bpm = COALESCE(excluded.hr_recovery_bpm, activities_all.hr_recovery_bpm),
                    hr_zones_json = COALESCE(excluded.hr_zones_json, activities_all.hr_zones_json),
                    updated_at = excluded.updated_at;
                """,
                rows,
            )
        logger.info("Upserted %d multi-sport activities into `activities_all`.", len(rows))
        return len(rows)

    def upsert_swim_sessions(self, sessions: list[CleanedSwimSession]) -> int:
        """Insert or update cleaned swim sessions and their 25m laps idempotently."""
        if not sessions:
            return 0
        now_iso = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            for session in sessions:
                session_json = session.model_dump_json()
                conn.execute(
                    """
                    INSERT INTO swim_sessions (
                        activity_id, name, start_time, session_date, pool_length_m,
                        primary_stroke, data_source, raw_distance_m, raw_moving_time_sec,
                        raw_laps_count, valid_laps_count, phantom_laps_count,
                        rest_laps_count, true_distance_m, distance_error_m,
                        true_moving_time_sec, true_pace_per_100m_sec,
                        true_pace_per_100m_str, true_strokes_per_25m, true_swolf,
                        avg_hr_bpm, max_hr_bpm, training_load, session_json, updated_at
                    )
                    VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    ON CONFLICT(activity_id) DO UPDATE SET
                        name = excluded.name,
                        start_time = excluded.start_time,
                        session_date = excluded.session_date,
                        pool_length_m = excluded.pool_length_m,
                        primary_stroke = excluded.primary_stroke,
                        data_source = excluded.data_source,
                        raw_distance_m = excluded.raw_distance_m,
                        raw_moving_time_sec = excluded.raw_moving_time_sec,
                        raw_laps_count = excluded.raw_laps_count,
                        valid_laps_count = excluded.valid_laps_count,
                        phantom_laps_count = excluded.phantom_laps_count,
                        rest_laps_count = excluded.rest_laps_count,
                        true_distance_m = excluded.true_distance_m,
                        distance_error_m = excluded.distance_error_m,
                        true_moving_time_sec = excluded.true_moving_time_sec,
                        true_pace_per_100m_sec = excluded.true_pace_per_100m_sec,
                        true_pace_per_100m_str = excluded.true_pace_per_100m_str,
                        true_strokes_per_25m = excluded.true_strokes_per_25m,
                        true_swolf = excluded.true_swolf,
                        avg_hr_bpm = excluded.avg_hr_bpm,
                        max_hr_bpm = excluded.max_hr_bpm,
                        training_load = excluded.training_load,
                        session_json = excluded.session_json,
                        updated_at = excluded.updated_at;
                    """,
                    (
                        session.activity_id,
                        session.name,
                        session.start_time.isoformat(),
                        session.session_date.isoformat(),
                        session.pool_length_m,
                        session.primary_stroke,
                        session.data_source,
                        session.raw_distance_m,
                        session.raw_moving_time_sec,
                        session.raw_laps_count,
                        session.valid_laps_count,
                        session.phantom_laps_count,
                        session.rest_laps_count,
                        session.true_distance_m,
                        session.distance_error_m,
                        session.true_moving_time_sec,
                        session.true_pace_per_100m_sec,
                        session.true_pace_per_100m_str,
                        session.true_strokes_per_25m,
                        session.true_swolf,
                        session.avg_hr_bpm,
                        session.max_hr_bpm,
                        session.training_load,
                        session_json,
                        now_iso,
                    ),
                )

                conn.execute(
                    "DELETE FROM swim_laps WHERE activity_id = ? AND lap_index > ?;",
                    (session.activity_id, len(session.laps)),
                )

                lap_rows = [
                    (
                        session.activity_id,
                        lap.lap_index,
                        lap.start_time.isoformat() if lap.start_time else None,
                        int(lap.is_active),
                        int(lap.is_phantom),
                        lap.anomaly_reason,
                        lap.distance_m,
                        lap.duration_sec,
                        lap.strokes,
                        lap.stroke_type,
                        lap.avg_cadence_spm,
                        lap.avg_hr_bpm,
                        lap.swolf,
                        lap.pace_per_100m_sec,
                        now_iso,
                    )
                    for lap in session.laps
                ]
                if lap_rows:
                    conn.executemany(
                        """
                        INSERT INTO swim_laps (
                            activity_id, lap_index, start_time, is_active, is_phantom,
                            anomaly_reason, distance_m, duration_sec, strokes, stroke_type,
                            avg_cadence_spm, avg_hr_bpm, swolf, pace_per_100m_sec, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(activity_id, lap_index) DO UPDATE SET
                            start_time = excluded.start_time,
                            is_active = excluded.is_active,
                            is_phantom = excluded.is_phantom,
                            anomaly_reason = excluded.anomaly_reason,
                            distance_m = excluded.distance_m,
                            duration_sec = excluded.duration_sec,
                            strokes = excluded.strokes,
                            stroke_type = excluded.stroke_type,
                            avg_cadence_spm = excluded.avg_cadence_spm,
                            avg_hr_bpm = excluded.avg_hr_bpm,
                            swolf = excluded.swolf,
                            pace_per_100m_sec = excluded.pace_per_100m_sec,
                            updated_at = excluded.updated_at;
                        """,
                        lap_rows,
                    )
        logger.info("Upserted %d swim sessions into SQLite.", len(sessions))
        return len(sessions)

    def get_wellness_range(self, start_date: date, end_date: date) -> list[Wellness]:
        """Fetch daily wellness records between start_date and end_date (inclusive)."""
        with self._connect(readonly=True) as conn:
            cursor = conn.execute(
                """
                SELECT date, rhr_bpm, sleep_total_min, sleep_score, sleep_quality,
                       steps, vo2max, weight_kg, ctl, atl, ramp_rate,
                       hrv_ms, sleep_n3_min, sleep_rem_min, sleep_light_min, spo2_pct,
                       stress_score
                FROM wellness_daily
                WHERE date >= ? AND date <= ?
                ORDER BY date ASC;
                """,
                (start_date.isoformat(), end_date.isoformat()),
            )
            return [Wellness(**dict(row)) for row in cursor.fetchall()]

    def get_all_wellness(self, *, max_date: date | None = None) -> list[Wellness]:
        """Fetch complete stored wellness history ordered chronologically."""
        with self._connect(readonly=True) as conn:
            if max_date is not None:
                cursor = conn.execute(
                    """
                    SELECT date, rhr_bpm, sleep_total_min, sleep_score, sleep_quality,
                           steps, vo2max, weight_kg, ctl, atl, ramp_rate,
                           hrv_ms, sleep_n3_min, sleep_rem_min, sleep_light_min, spo2_pct,
                           stress_score
                    FROM wellness_daily
                    WHERE date <= ?
                    ORDER BY date ASC;
                    """,
                    (max_date.isoformat(),),
                )
            else:
                cursor = conn.execute(
                    """
                    SELECT date, rhr_bpm, sleep_total_min, sleep_score, sleep_quality,
                           steps, vo2max, weight_kg, ctl, atl, ramp_rate,
                           hrv_ms, sleep_n3_min, sleep_rem_min, sleep_light_min, spo2_pct,
                           stress_score
                    FROM wellness_daily
                    ORDER BY date ASC;
                    """
                )
            return [Wellness(**dict(row)) for row in cursor.fetchall()]

    @staticmethod
    def _row_to_activity(row: sqlite3.Row) -> ActivityRecord:
        data = dict(row)
        raw_zones = data.pop("hr_zones_json", None)
        zones: list[int] = []
        if raw_zones:
            try:
                parsed = json.loads(raw_zones)
                if isinstance(parsed, list):
                    zones = [int(x) for x in parsed]
            except (ValueError, TypeError):
                zones = []
        data["hr_zone_sec"] = zones
        return ActivityRecord(**data)

    def get_activities_range(
        self, start_date: date, end_date: date
    ) -> list[ActivityRecord]:
        """Fetch all multi-sport activities between start_date and end_date (inclusive)."""
        with self._connect(readonly=True) as conn:
            cursor = conn.execute(
                """
                SELECT activity_id, start_date_local, activity_date, type, name,
                       moving_time_sec, elapsed_time_sec, distance_m, calories, avg_hr, max_hr,
                       icu_training_load, trimp, source, device_name, average_speed_mps,
                       elevation_gain_m, avg_cadence, hr_recovery_bpm, hr_zones_json
                FROM activities_all
                WHERE activity_date >= ? AND activity_date <= ?
                ORDER BY start_date_local ASC;
                """,
                (start_date.isoformat(), end_date.isoformat()),
            )
            return [self._row_to_activity(row) for row in cursor.fetchall()]

    def get_all_activities(self, *, max_date: date | None = None) -> list[ActivityRecord]:
        """Fetch complete stored multi-sport activity history ordered chronologically."""
        with self._connect(readonly=True) as conn:
            if max_date is not None:
                cursor = conn.execute(
                    """
                    SELECT activity_id, start_date_local, activity_date, type, name,
                           moving_time_sec, elapsed_time_sec, distance_m, calories, avg_hr, max_hr,
                           icu_training_load, trimp, source, device_name, average_speed_mps,
                           elevation_gain_m, avg_cadence, hr_recovery_bpm, hr_zones_json
                    FROM activities_all
                    WHERE activity_date <= ?
                    ORDER BY start_date_local ASC;
                    """,
                    (max_date.isoformat(),),
                )
            else:
                cursor = conn.execute(
                    """
                    SELECT activity_id, start_date_local, activity_date, type, name,
                           moving_time_sec, elapsed_time_sec, distance_m, calories, avg_hr, max_hr,
                           icu_training_load, trimp, source, device_name, average_speed_mps,
                           elevation_gain_m, avg_cadence, hr_recovery_bpm, hr_zones_json
                    FROM activities_all
                    ORDER BY start_date_local ASC;
                    """
                )
            return [self._row_to_activity(row) for row in cursor.fetchall()]

    def get_recent_activities(
        self,
        *,
        sport_type: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 15,
    ) -> list[ActivityRecord]:
        """Fetch recent multi-sport workouts (newest first) with optional sport_type filter."""
        safe_limit = max(1, min(int(limit), 200))
        clauses: list[str] = []
        params: list[object] = []

        if start_date is not None:
            clauses.append("activity_date >= ?")
            params.append(start_date.isoformat())
        if end_date is not None:
            clauses.append("activity_date <= ?")
            params.append(end_date.isoformat())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect(readonly=True) as conn:
            cursor = conn.execute(
                f"""
                SELECT activity_id, start_date_local, activity_date, type, name,
                       moving_time_sec, elapsed_time_sec, distance_m, calories, avg_hr, max_hr,
                       icu_training_load, trimp, source, device_name, average_speed_mps,
                       elevation_gain_m, avg_cadence, hr_recovery_bpm, hr_zones_json
                FROM activities_all
                {where_sql}
                ORDER BY start_date_local DESC;
                """,
                tuple(params),
            )
            records = [self._row_to_activity(row) for row in cursor.fetchall()]

        if sport_type and sport_type.strip():
            needle = sport_type.strip().lower()
            records = [
                r
                for r in records
                if needle in r.type.lower()
                or needle in r.sport_group.lower()
                or needle in r.name.lower()
            ]

        return records[:safe_limit]

    def get_swim_sessions_range(
        self, start_date: date, end_date: date
    ) -> list[CleanedSwimSession]:
        """Fetch cleaned swim sessions between start_date and end_date (inclusive)."""
        with self._connect(readonly=True) as conn:
            cursor = conn.execute(
                """
                SELECT session_json
                FROM swim_sessions
                WHERE session_date >= ? AND session_date <= ?
                ORDER BY start_time ASC;
                """,
                (start_date.isoformat(), end_date.isoformat()),
            )
            return [
                CleanedSwimSession.model_validate(json.loads(row["session_json"]))
                for row in cursor.fetchall()
            ]

    def get_latest_swim_sessions(self, limit: int = 10) -> list[CleanedSwimSession]:
        """Fetch the N most recent cleaned swim sessions (newest first)."""
        safe_limit = max(1, min(int(limit), 200))
        with self._connect(readonly=True) as conn:
            cursor = conn.execute(
                """
                SELECT session_json
                FROM swim_sessions
                ORDER BY start_time DESC
                LIMIT ?;
                """,
                (safe_limit,),
            )
            return [
                CleanedSwimSession.model_validate(json.loads(row["session_json"]))
                for row in cursor.fetchall()
            ]

    def get_latest_recorded_date(self, *, max_date: date | None = None) -> date | None:
        """Return the latest date present across wellness_daily, activities_all, or swim_sessions."""
        with self._connect(readonly=True) as conn:
            candidates: list[date] = []
            bound = max_date.isoformat() if max_date is not None else None
            queries = (
                ("SELECT MAX(date) AS max_d FROM wellness_daily WHERE (? IS NULL OR date <= ?);", (bound, bound)),
                ("SELECT MAX(activity_date) AS max_d FROM activities_all WHERE (? IS NULL OR activity_date <= ?);", (bound, bound)),
                ("SELECT MAX(session_date) AS max_d FROM swim_sessions WHERE (? IS NULL OR session_date <= ?);", (bound, bound)),
            )
            for sql, params in queries:
                row = conn.execute(sql, params).fetchone()
                if row and row["max_d"]:
                    candidates.append(date.fromisoformat(str(row["max_d"])[:10]))
            return max(candidates) if candidates else None

    def get_existing_swim_distances(self) -> dict[str, float]:
        """Return `{activity_id: true_distance_m}` for all swim sessions already stored in SQLite."""
        with self._connect(readonly=True) as conn:
            cursor = conn.execute(
                "SELECT activity_id, true_distance_m FROM swim_sessions;"
            )
            return {
                str(row["activity_id"]): float(row["true_distance_m"])
                for row in cursor.fetchall()
            }

    def get_table_counts(self) -> dict[str, int]:
        """Return row counts across all 4 warehouse tables for health & observability audits."""
        with self._connect(readonly=True) as conn:
            return {
                table: int(conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()[0])
                for table in ("wellness_daily", "activities_all", "swim_sessions", "swim_laps")
            }

    def sync_cached_swim_metadata(self, activities: list[ActivityRecord]) -> int:
        """Propagate recalculated training_load, HR, or renamed titles onto cached `swim_sessions`."""
        if not activities:
            return 0
        act_by_id = {a.activity_id: a for a in activities}
        updated_count = 0
        now_iso = datetime.now(UTC).isoformat()

        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT activity_id, session_json FROM swim_sessions;"
            ).fetchall()

        updates: list[tuple[str, float | None, float | None, float | None, str, str, str]] = []
        for row in rows:
            act_id = str(row["activity_id"])
            act = act_by_id.get(act_id)
            if act is None:
                continue
            sess = CleanedSwimSession.model_validate(json.loads(row["session_json"]))
            new_name = act.name or sess.name
            new_avg_hr = act.avg_hr if act.avg_hr is not None else sess.avg_hr_bpm
            new_max_hr = act.max_hr if act.max_hr is not None else sess.max_hr_bpm
            new_load = (
                act.icu_training_load
                if act.icu_training_load is not None
                else sess.training_load
            )
            if (
                new_name != sess.name
                or new_avg_hr != sess.avg_hr_bpm
                or new_max_hr != sess.max_hr_bpm
                or new_load != sess.training_load
            ):
                updated_sess = sess.model_copy(
                    update={
                        "name": new_name,
                        "avg_hr_bpm": new_avg_hr,
                        "max_hr_bpm": new_max_hr,
                        "training_load": new_load,
                    }
                )
                updates.append(
                    (
                        new_name,
                        new_avg_hr,
                        new_max_hr,
                        new_load,
                        updated_sess.model_dump_json(),
                        now_iso,
                        act_id,
                    )
                )

        if updates:
            with self._connect() as conn:
                conn.executemany(
                    """
                    UPDATE swim_sessions
                    SET name = ?,
                        avg_hr_bpm = ?,
                        max_hr_bpm = ?,
                        training_load = ?,
                        session_json = ?,
                        updated_at = ?
                    WHERE activity_id = ?;
                    """,
                    updates,
                )
            updated_count = len(updates)
            logger.info("Synchronized updated metadata onto %d cached swim session(s).", updated_count)
        return updated_count

    def checkpoint_wal(self) -> tuple[int, int, int]:
        """Flush and truncate SQLite WAL into the main `.db` file for single-file cache safety."""
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        try:
            conn.execute("PRAGMA busy_timeout = 15000;")
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE);").fetchone()
            status = (
                (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)
            )
            logger.debug(
                "SQLite WAL checkpoint(TRUNCATE) completed: busy=%d, log=%d, checkpointed=%d",
                *status,
            )
            return status
        finally:
            conn.close()
