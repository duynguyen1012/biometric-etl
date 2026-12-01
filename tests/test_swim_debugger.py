"""Unit and integration tests for Swim Debug Engine, .FIT binary parsing, and Huawei breaststroke filtering."""

from __future__ import annotations

import gzip
import struct
from datetime import datetime

import fitdecode.utils
import httpx
import pytest

from src.config import Settings
from src.intervals_client import IntervalsClient, SwimActivityPayload
from src.models import RawSwimLap
from src.swim_debugger import SwimDebugConfig, SwimDebugger


def _build_minimal_swim_fit_bytes(
    pool_length_m: float,
    lengths: list[tuple[int, float, int, int]],
    avg_hr: int = 142,
) -> bytes:
    """Build a valid ANT+ .FIT binary containing 'session' (mesg 18) and 'length' (mesg 101) frames."""
    body = bytearray()

    body.extend(
        struct.pack(
            "<BBBHB",
            0x40,
            0,
            0,
            18,
            4,
        )
    )
    body.extend(struct.pack("<3B", 9, 4, 0x86))
    body.extend(struct.pack("<3B", 8, 4, 0x86))
    body.extend(struct.pack("<3B", 44, 2, 0x84))
    body.extend(struct.pack("<3B", 16, 1, 0x02))

    active_count = sum(1 for lt, _, _, _ in lengths if lt == 1)
    total_dist_scaled = int(round(active_count * pool_length_m * 100))
    total_time_scaled = int(round(sum(dur for lt, dur, _, _ in lengths if lt == 1) * 1000))
    pool_len_scaled = int(round(pool_length_m * 100))

    body.extend(
        struct.pack(
            "<BIIHB",
            0x00,
            total_dist_scaled,
            total_time_scaled,
            pool_len_scaled,
            avg_hr,
        )
    )

    body.extend(
        struct.pack(
            "<BBBHB",
            0x41,
            0,
            0,
            101,
            4,
        )
    )
    body.extend(struct.pack("<3B", 3, 4, 0x86))
    body.extend(struct.pack("<3B", 5, 2, 0x84))
    body.extend(struct.pack("<3B", 7, 1, 0x00))
    body.extend(struct.pack("<3B", 12, 1, 0x00))

    for length_type, dur_sec, strokes, stroke_enum in lengths:
        body.extend(
            struct.pack(
                "<BIHBB",
                0x01,
                int(round(dur_sec * 1000)),
                strokes,
                stroke_enum,
                length_type,
            )
        )

    header_without_crc = struct.pack(
        "<BBHI4s",
        14,
        0x20,
        2132,
        len(body),
        b".FIT",
    )
    header_crc = fitdecode.utils.compute_crc(header_without_crc)
    header = header_without_crc + struct.pack("<H", header_crc)

    full_without_crc = header + bytes(body)
    file_crc = fitdecode.utils.compute_crc(full_without_crc)
    return full_without_crc + struct.pack("<H", file_crc)


def test_parse_gzipped_fit_binary_and_filter_phantom_laps() -> None:
    """Verify real fitdecode binary parsing + GZIP decompression + true metric recalculation."""
    fit_raw = _build_minimal_swim_fit_bytes(
        pool_length_m=25.0,
        lengths=[
            (1, 30.0, 18, 0),
            (1, 30.0, 18, 0),
            (1, 6.5, 2, 0),    # Phantom lap!
            (0, 20.0, 0, 0),   # Wall rest (not active, not phantom)
            (1, 30.0, 18, 0),
            (1, 30.0, 18, 0),
        ],
        avg_hr=145,
    )
    fit_gz = gzip.compress(fit_raw)

    debugger = SwimDebugger()
    payload = SwimActivityPayload(
        activity_id="i998877",
        name="Morning Huawei Swim",
        start_time=datetime(2026, 11, 28, 6, 30, 0),
        pool_length_m=25.0,
        raw_distance_m=125.0,
        raw_moving_time_sec=126.5,
        fit_bytes=fit_gz,
        data_source="fit_file",
    )

    cleaned = debugger.process_activity_payload(payload)

    assert cleaned.pool_length_m == 25.0
    assert cleaned.raw_laps_count == 5
    assert cleaned.valid_laps_count == 4
    assert cleaned.phantom_laps_count == 1
    assert cleaned.rest_laps_count == 1

    assert cleaned.raw_distance_m == 125.0
    assert cleaned.true_distance_m == 100.0
    assert cleaned.distance_error_m == 25.0
    assert cleaned.true_pace_per_100m_str == "02:00"
    assert cleaned.true_strokes_per_25m == pytest.approx(18.0)
    assert cleaned.true_swolf == pytest.approx(48.0)
    assert "DURATION_TOO_SHORT" in (cleaned.phantom_laps[0].anomaly_reason or "")


def test_huawei_breaststroke_1100m_to_1000m_exact_filtering() -> None:
    """Replicate 25m breaststroke sensor-glitch pattern (44 lengths = 1100m -> 40 valid = 1000m)."""
    raw_spec = [
        (29, 6), (24, 7), (46, 8), (22, 5), (32, 7), (35, 6), (30, 6), (69, 9),
        (30, 6), (37, 5), (38, 7), (29, 6), (14, 4), (30, 6), (32, 6), (21, 3),
        (37, 6), (30, 7), (45, 6), (18, 4), (22, 3), (31, 5), (25, 4), (16, 4),
        (20, 4), (31, 6), (40, 8), (25, 6), (14, 4), (24, 5), (33, 7), (33, 7),
        (33, 7), (35, 7), (30, 6), (31, 7), (16, 4), (29, 5), (24, 5), (31, 6),
        (30, 6), (14, 4), (19, 5), (21, 4),
    ]
    laps = [
        RawSwimLap(
            lap_index=i,
            is_active=True,
            distance_m=25.0,
            duration_sec=float(dur),
            strokes=strk,
            stroke_type="breaststroke",
        )
        for i, (dur, strk) in enumerate(raw_spec, start=1)
    ]

    debugger = SwimDebugger()
    cleaned = debugger.clean_session(
        activity_id="swim_demo_001",
        name="Afternoon Swim",
        start_time=datetime(2026, 11, 24, 17, 30, 0),
        laps=laps,
        raw_distance_m=1100.0,
        raw_moving_time_sec=1275.0,
    )

    assert cleaned.raw_laps_count == 44
    assert cleaned.phantom_laps_count == 4
    assert cleaned.valid_laps_count == 40
    assert cleaned.true_distance_m == 1000.0
    assert cleaned.distance_error_m == 100.0
    assert [p.lap_index for p in cleaned.phantom_laps] == [13, 24, 29, 42]

    # Verify MID_POOL_SPLIT_PAIR merged duration & strokes into the next lap without losing data:
    # - #24 (16s, 4 strokes) + #25 (20s, 4 strokes) -> #25 becomes (36s, 8 strokes)
    # - #42 (14s, 4 strokes) + #43 (19s, 5 strokes) -> #43 becomes (33s, 9 strokes)
    lap_by_idx = {lap.lap_index: lap for lap in cleaned.laps}
    assert lap_by_idx[25].is_phantom is False
    assert lap_by_idx[25].duration_sec == pytest.approx(36.0)
    assert lap_by_idx[25].strokes == 8

    assert lap_by_idx[43].is_phantom is False
    assert lap_by_idx[43].duration_sec == pytest.approx(33.0)
    assert lap_by_idx[43].strokes == 9


def test_split_pair_merge_preserves_exact_total_time_and_strokes() -> None:
    """When a session only has a split-lap pair, merging keeps 100% of total time & strokes."""
    laps = [
        RawSwimLap(lap_index=1, is_active=True, distance_m=25.0, duration_sec=30.0, strokes=6, stroke_type="breaststroke"),
        RawSwimLap(lap_index=2, is_active=True, distance_m=25.0, duration_sec=30.0, strokes=6, stroke_type="breaststroke"),
        RawSwimLap(lap_index=3, is_active=True, distance_m=25.0, duration_sec=31.0, strokes=6, stroke_type="breaststroke"),
        RawSwimLap(lap_index=4, is_active=True, distance_m=25.0, duration_sec=29.0, strokes=6, stroke_type="breaststroke"),
        # Split pair: 16s (4 strk) + 20s (4 strk) = 36s (8 strk)
        RawSwimLap(lap_index=5, is_active=True, distance_m=25.0, duration_sec=16.0, strokes=4, stroke_type="breaststroke"),
        RawSwimLap(lap_index=6, is_active=True, distance_m=25.0, duration_sec=20.0, strokes=4, stroke_type="breaststroke"),
        RawSwimLap(lap_index=7, is_active=True, distance_m=25.0, duration_sec=30.0, strokes=6, stroke_type="breaststroke"),
    ]
    raw_total_time = sum(lap.duration_sec for lap in laps)
    raw_total_strokes = sum(lap.strokes or 0 for lap in laps)

    debugger = SwimDebugger()
    cleaned = debugger.clean_session(
        activity_id="split_merge_test",
        name="Split Pair Merge",
        start_time=datetime(2026, 11, 24, 17, 0, 0),
        laps=laps,
    )

    assert cleaned.raw_laps_count == 7
    assert cleaned.phantom_laps_count == 1
    assert cleaned.valid_laps_count == 6
    assert cleaned.true_distance_m == 150.0
    # 100% of time and strokes preserved!
    assert cleaned.true_moving_time_sec == pytest.approx(raw_total_time)
    valid_strokes_sum = sum(lap.strokes or 0 for lap in cleaned.laps if not lap.is_phantom)
    assert valid_strokes_sum == raw_total_strokes
    assert cleaned.true_strokes_per_25m == pytest.approx(raw_total_strokes / 6.0, abs=0.1)


def test_detects_freestyle_low_strokes_and_outliers() -> None:
    """Verify freestyle low-stroke glitches, split outliers, and wall idle drift."""
    debugger = SwimDebugger(
        SwimDebugConfig(
            min_lap_duration_sec=12.5,
            min_strokes_per_25m=5,
            extreme_outlier_duration_ratio=0.50,
            outlier_strokes_ratio=0.60,
        )
    )

    laps = [
        RawSwimLap(lap_index=i, is_active=True, distance_m=25.0, duration_sec=32.0, strokes=20)
        for i in range(1, 6)
    ]
    # Isolated low-stroke glitch
    laps.append(
        RawSwimLap(lap_index=6, is_active=True, distance_m=25.0, duration_sec=19.0, strokes=3)
    )
    # Isolated extreme fast split (<50% of 32s) followed by a normal 32s lap
    laps.append(
        RawSwimLap(lap_index=7, is_active=True, distance_m=25.0, duration_sec=15.0, strokes=9)
    )
    laps.append(
        RawSwimLap(lap_index=8, is_active=True, distance_m=25.0, duration_sec=32.0, strokes=20)
    )
    # Isolated high-cadence mid-pool turn anomaly (20s < 68% of 32s AND 10 strk < 60% of 20 strk)
    laps.append(
        RawSwimLap(lap_index=9, is_active=True, distance_m=25.0, duration_sec=20.0, strokes=10)
    )
    # Unpaused wall idle drift
    laps.append(
        RawSwimLap(lap_index=10, is_active=True, distance_m=25.0, duration_sec=150.0, strokes=5)
    )

    cleaned = debugger.clean_session(
        activity_id="swim_test_outliers",
        name="Outlier Test",
        start_time=datetime(2026, 11, 27, 7, 0, 0),
        laps=laps,
    )

    assert cleaned.raw_laps_count == 10
    assert cleaned.valid_laps_count == 6
    assert cleaned.phantom_laps_count == 4
    assert cleaned.true_distance_m == 150.0


def test_intervals_client_huawei_wellness_and_json_fallback() -> None:
    """Verify HTTP 429 retry, Huawei wellness fields (sleepScore vs sleepQuality, CTL/ATL), and fallback."""
    attempts = {"wellness": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/wellness"):
            attempts["wellness"] += 1
            if attempts["wellness"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "2026-11-28",
                        "restingHR": 52,
                        "sleepSecs": 27000,
                        "sleepScore": 84.0,
                        "sleepQuality": 2,
                        "steps": 8200,
                        "vo2max": 48.0,
                        "weight": 68.0,
                        "ctl": 24.5,
                        "atl": 31.0,
                        "rampRate": 0.35,
                    },
                    {
                        "id": "2026-11-27",
                        "restingHR": 0,
                        "sleepSecs": 0,
                    },
                ],
            )
        if path.endswith("/activities"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "i555",
                        "type": "Swim",
                        "name": "Afternoon Swim",
                        "start_date_local": "2026-11-28T17:00:00",
                        "moving_time": 60,
                        "distance": 50.0,
                        "calories": 45,
                        "average_heartrate": 122,
                        "max_heartrate": 135,
                        "icu_training_load": 5,
                    },
                    {
                        "id": "i556",
                        "type": "Badminton",
                        "name": "Evening Badminton",
                        "start_date_local": "2026-11-28T19:00:00",
                        "moving_time": 2400,
                        "distance": None,
                        "calories": 290,
                        "average_heartrate": 144,
                        "max_heartrate": 176,
                        "icu_training_load": 32,
                    },
                ],
            )
        if path.endswith("/file") or path.endswith("/fit-file"):
            return httpx.Response(404)
        if path == "/api/v1/activity/i555":
            return httpx.Response(
                200,
                json={
                    "id": "i555",
                    "icu_intervals": [
                        {"distance": 50.0, "moving_time": 60.0, "total_strokes": 14, "type": "WORK"},
                        {"distance": 0.0, "moving_time": 15.0, "type": "RECOVERY"},
                    ],
                },
            )
        return httpx.Response(404)

    settings = Settings(
        intervals_athlete_id="i000000",
        intervals_api_key="secret_key",  # type: ignore[arg-type]
        intervals_max_retries=2,
    )
    mock_http = httpx.Client(
        base_url="https://intervals.icu/api/v1",
        transport=httpx.MockTransport(handler),
    )

    with IntervalsClient(settings, http_client=mock_http, sleep_fn=lambda _: None) as client:
        wellness = client.fetch_wellness(
            oldest=datetime(2026, 11, 20).date(),
            newest=datetime(2026, 11, 28).date(),
        )
        assert attempts["wellness"] == 2
        assert len(wellness) == 1
        assert wellness[0].rhr_bpm == 52.0
        assert wellness[0].sleep_total_min == 450.0
        assert wellness[0].sleep_score == 84.0
        assert wellness[0].sleep_quality == 2
        assert wellness[0].tsb == pytest.approx(-6.5)
        assert wellness[0].hrv_ms is None

        all_acts, pool_swims = client.fetch_all_activities(
            oldest=datetime(2026, 11, 20).date(),
            newest=datetime(2026, 11, 28).date(),
        )
        assert len(all_acts) == 2
        assert len(pool_swims) == 1
        assert {a.type for a in all_acts} == {"Swim", "Badminton"}

        payload = client.fetch_swim_payload(
            {
                "id": "i555",
                "name": "Fallback Swim",
                "start_date_local": "2026-11-28T06:00:00",
                "pool_length": 25.0,
                "distance": 50.0,
                "moving_time": 60.0,
            }
        )
        assert payload.data_source == "api_fallback"

        debugger = SwimDebugger()
        cleaned = debugger.process_activity_payload(payload)
        assert cleaned.data_source == "api_fallback"
        assert cleaned.valid_laps_count == 2
        assert cleaned.true_distance_m == 50.0


def test_intervals_client_edge_cases_timezone_glitches_and_bad_archives() -> None:
    """Verify mixed UTC/local timestamps, sensor spike sanitization, corrupt .gz/.zip fallback, and ID redaction."""
    import io
    import zipfile
    from src.intervals_client import IntervalsAPIError, decompress_fit_payload

    # 1. Corrupted GZIP & empty ZIP buffers return b"" without raising exceptions
    assert decompress_fit_payload(b"\x1f\x8b\x08corrupted_gzip_stream") == b""
    empty_zip_buf = io.BytesIO()
    with zipfile.ZipFile(empty_zip_buf, mode="w"):
        pass
    assert decompress_fit_payload(empty_zip_buf.getvalue()) == b""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/wellness"):
            return httpx.Response(
                200,
                json=[
                    {"id": "malformed-date", "restingHR": 50},
                    {
                        "id": "2026-11-29",
                        "restingHR": 14,       # Sensor glitch (< 25 bpm) -> sanitized to None
                        "hrv": 420,            # Sensor glitch (> 300 ms) -> sanitized to None
                        "sleepSecs": 95000,    # Glitch (> 24h) -> sanitized to None
                        "steps": 8400,         # Valid -> preserved!
                        "ctl": 19.5,
                        "atl": 22.0,
                    },
                ],
            )
        if path.endswith("/activities"):
            return httpx.Response(
                200,
                json=[
                    # Naive local timestamp
                    {
                        "id": "act_local",
                        "type": "Badminton",
                        "name": "Local Time Match",
                        "start_date_local": "2026-11-29T18:00:00",
                        "moving_time": 2400,
                        "icu_training_load": 35,
                    },
                    # UTC Z timestamp fallback -> converted to naive Asia/Ho_Chi_Minh (12:30Z = 19:30+07)
                    {
                        "id": "act_utc",
                        "type": "Run",
                        "name": "UTC Fallback Run",
                        "start_date": "2026-11-29T12:30:00Z",
                        "moving_time": 1800,
                        "distance": 5000,
                        "icu_training_load": 28,
                    },
                    # Empty shell placeholder -> skipped cleanly
                    {
                        "id": "act_empty_shell",
                        "type": "Workout",
                        "start_date_local": "2026-11-29T08:00:00",
                        "moving_time": 0,
                        "distance": 0,
                    },
                ],
            )
        if path.endswith("/file"):
            return httpx.Response(200, content=b"\x1f\x8b\x08broken_gzip")
        if path.endswith("/fit-file"):
            return httpx.Response(200, content=empty_zip_buf.getvalue())
        if path == "/api/v1/activity/swim_corrupt":
            return httpx.Response(
                200,
                json={"icu_intervals": [{"distance": 25.0, "moving_time": 30.0, "total_strokes": 6, "type": "WORK"}]},
            )
        if path.endswith("/forbidden"):
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(404)

    settings = Settings(
        intervals_athlete_id="i987654",
        intervals_api_key="secret_key",  # type: ignore[arg-type]
        intervals_max_retries=1,
    )
    mock_http = httpx.Client(
        base_url="https://intervals.icu/api/v1",
        transport=httpx.MockTransport(handler),
    )

    with IntervalsClient(settings, http_client=mock_http, sleep_fn=lambda _: None) as client:
        wellness = client.fetch_wellness(
            oldest=datetime(2026, 11, 28).date(),
            newest=datetime(2026, 11, 29).date(),
        )
        assert len(wellness) == 1
        assert wellness[0].rhr_bpm is None
        assert wellness[0].hrv_ms is None
        assert wellness[0].sleep_total_min is None
        assert wellness[0].steps == 8400

        acts, _ = client.fetch_all_activities(
            oldest=datetime(2026, 11, 28).date(),
            newest=datetime(2026, 11, 29).date(),
        )
        assert [a.activity_id for a in acts] == ["act_local", "act_utc"]
        assert acts[1].start_date_local.tzinfo is None
        assert acts[1].start_date_local.hour == 19

        swim_payload = client.fetch_swim_payload(
            {"id": "swim_corrupt", "name": "Corrupt FIT Swim", "start_date": "2026-11-29T10:00:00Z"}
        )
        assert swim_payload.data_source == "api_fallback"
        assert len(swim_payload.fallback_intervals) == 1

        with pytest.raises(IntervalsAPIError) as exc_info:
            client._request_with_retry("GET", "/athlete/i987654/forbidden")
        assert "i987654" not in str(exc_info.value)
        assert "<athlete>" in str(exc_info.value)


def test_swim_debugger_lap_message_normalization_and_corrupt_fit_fallback() -> None:
    """Verify multi-25m FIT `lap` frame splitting and fallback when FIT body is truncated."""
    from types import SimpleNamespace

    debugger = SwimDebugger()
    fake_lap_frames = [
        SimpleNamespace(
            get_value=lambda name, fallback=None: {
                "total_distance": 50.0,
                "total_timer_time": 62.0,
                "intensity": "active",
                "total_strokes": 14,
                "swim_stroke": "breaststroke",
                "avg_swimming_cadence": 16,
                "avg_heart_rate": 132,
            }.get(name, fallback)
        ),
        SimpleNamespace(
            get_value=lambda name, fallback=None: {
                "total_distance": 0.0,
                "total_timer_time": 18.0,
                "intensity": "rest",
            }.get(name, fallback)
        ),
    ]
    notes: list[str] = []
    extracted = debugger._extract_laps_from_fit_lap_messages(fake_lap_frames, 25.0, notes)  # type: ignore[arg-type]
    assert len(extracted) == 3
    assert extracted[0].distance_m == 25.0 and extracted[0].strokes == 7
    assert extracted[2].is_active is False

    # Valid 14-byte .FIT header prefix followed by truncated garbage -> falls back cleanly to JSON intervals
    corrupt_fit_with_header = b"\x0e\x20\x54\x08\xff\x00\x00\x00.FIT\x00\x00\xff\xff\xff"
    payload = SwimActivityPayload(
        activity_id="trunc_fit_1",
        name="Truncated FIT Swim",
        start_time=datetime(2026, 11, 29, 17, 0),
        pool_length_m=25.0,
        raw_distance_m=50.0,
        raw_moving_time_sec=60.0,
        fit_bytes=corrupt_fit_with_header,
        fallback_intervals=[
            {"distance": 50.0, "moving_time": 60.0, "total_strokes": 12, "type": "WORK"}
        ],
        data_source="fit_file",
    )
    cleaned = debugger.process_activity_payload(payload)
    assert cleaned.data_source == "api_fallback"
    assert cleaned.true_distance_m == 50.0
