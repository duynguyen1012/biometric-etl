"""SQLite persistence layer with UPSERT idempotency for wellness, multi-sport activities, and swim sessions."""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, UTC
from pathlib import Path
from collections.abc import Iterator

from src.models import ActivityRecord, CleanedSwimSession, Wellness, classify_sport_group

logger = logging.getLogger(__name__)


class BiometricStorage:
    """Idempotent SQLite repository for daily wellness, all sports activities, and cleaned swims."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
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
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS activities_all (
                    activity_id TEXT PRIMARY KEY,
                    start_date_local TEXT NOT NULL,
                    activity_date TEXT NOT NULL,
                    type TEXT NOT NULL,
                    name TEXT NOT NULL,
                    moving_time_sec REAL NOT NULL,
                    distance_m REAL,
                    calories REAL,
                    avg_hr REAL,
                    max_hr REAL,
                    icu_training_load REAL,
                    trimp REAL,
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
                    "trimp": "REAL",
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
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    rhr_bpm = excluded.rhr_bpm,
                    sleep_total_min = excluded.sleep_total_min,
                    sleep_score = excluded.sleep_score,
                    sleep_quality = excluded.sleep_quality,
                    steps = excluded.steps,
                    vo2max = excluded.vo2max,
                    weight_kg = excluded.weight_kg,
                    ctl = excluded.ctl,
                    atl = excluded.atl,
                    ramp_rate = excluded.ramp_rate,
                    hrv_ms = excluded.hrv_ms,
                    sleep_n3_min = excluded.sleep_n3_min,
                    sleep_rem_min = excluded.sleep_rem_min,
                    sleep_light_min = excluded.sleep_light_min,
                    spo2_pct = excluded.spo2_pct,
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
                act.distance_m,
                act.calories,
                act.avg_hr,
                act.max_hr,
                act.icu_training_load,
                act.trimp,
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
                    moving_time_sec, distance_m, calories, avg_hr, max_hr,
                    icu_training_load, trimp, hr_zones_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(activity_id) DO UPDATE SET
                    start_date_local = excluded.start_date_local,
                    activity_date = excluded.activity_date,
                    type = excluded.type,
                    name = excluded.name,
                    moving_time_sec = excluded.moving_time_sec,
                    distance_m = excluded.distance_m,
                    calories = excluded.calories,
                    avg_hr = excluded.avg_hr,
                    max_hr = excluded.max_hr,
                    icu_training_load = excluded.icu_training_load,
                    trimp = COALESCE(excluded.trimp, activities_all.trimp),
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
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT date, rhr_bpm, sleep_total_min, sleep_score, sleep_quality,
                       steps, vo2max, weight_kg, ctl, atl, ramp_rate,
                       hrv_ms, sleep_n3_min, sleep_rem_min, sleep_light_min, spo2_pct
                FROM wellness_daily
                WHERE date >= ? AND date <= ?
                ORDER BY date ASC;
                """,
                (start_date.isoformat(), end_date.isoformat()),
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
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT activity_id, start_date_local, activity_date, type, name,
                       moving_time_sec, distance_m, calories, avg_hr, max_hr,
                       icu_training_load, trimp, hr_zones_json
                FROM activities_all
                WHERE activity_date >= ? AND activity_date <= ?
                ORDER BY start_date_local ASC;
                """,
                (start_date.isoformat(), end_date.isoformat()),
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
        with self._connect() as conn:
            cursor = conn.execute(
                f"""
                SELECT activity_id, start_date_local, activity_date, type, name,
                       moving_time_sec, distance_m, calories, avg_hr, max_hr,
                       icu_training_load, trimp, hr_zones_json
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
                or needle in classify_sport_group(r.type).lower()
                or needle in r.name.lower()
            ]

        return records[:safe_limit]

    def get_swim_sessions_range(
        self, start_date: date, end_date: date
    ) -> list[CleanedSwimSession]:
        """Fetch cleaned swim sessions between start_date and end_date (inclusive)."""
        with self._connect() as conn:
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
        with self._connect() as conn:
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

    def get_latest_recorded_date(self) -> date | None:
        """Return the latest date present across wellness_daily, activities_all, or swim_sessions."""
        with self._connect() as conn:
            candidates: list[date] = []
            for query in (
                "SELECT MAX(date) AS max_d FROM wellness_daily;",
                "SELECT MAX(activity_date) AS max_d FROM activities_all;",
                "SELECT MAX(session_date) AS max_d FROM swim_sessions;",
            ):
                row = conn.execute(query).fetchone()
                if row and row["max_d"]:
                    candidates.append(date.fromisoformat(str(row["max_d"])[:10]))
            return max(candidates) if candidates else None

    def get_existing_swim_distances(self) -> dict[str, float]:
        """Return `{activity_id: true_distance_m}` for all swim sessions already stored in SQLite."""
        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT activity_id, true_distance_m FROM swim_sessions;"
            )
            return {
                str(row["activity_id"]): float(row["true_distance_m"])
                for row in cursor.fetchall()
            }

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
