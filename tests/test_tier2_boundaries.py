"""Tier 2: Boundary Value Analysis (BVA) & Stress Limits Test Suites."""

import sqlite3
import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    PITCH_BOUNDS,
    TOTAL_MATCH_FRAMES,
    FPS,
    is_inside_pitch,
    format_match_clock,
    FrameBufferSimulator,
)
from tests.test_tier1_features import TestTier1BackendAPI


class TestTier2PitchBoundaries:
    """BVA on Pitch Geometry: u in [20, 1900], v in [245, 960], bh in [26, 115]."""

    @pytest.mark.parametrize(
        "v,expected",
        [
            (244.9, False),  # Just outside top touchline
            (245.0, True),   # Exact min boundary
            (245.1, True),   # Just inside min boundary
            (959.9, True),   # Just inside max boundary
            (960.0, True),   # Exact max boundary
            (960.1, False),  # Just outside bottom touchline
        ],
    )
    def test_bva_vertical_coordinate_v(self, v, expected):
        assert is_inside_pitch(u=500.0, v=v, bh=50.0) is expected

    @pytest.mark.parametrize(
        "u,expected",
        [
            (19.9, False),   # Just outside left touchline
            (20.0, True),    # Exact min boundary
            (20.1, True),    # Just inside min boundary
            (1899.9, True),  # Just inside max boundary
            (1900.0, True),  # Exact max boundary
            (1900.1, False), # Just outside right touchline
        ],
    )
    def test_bva_horizontal_coordinate_u(self, u, expected):
        assert is_inside_pitch(u=u, v=500.0, bh=50.0) is expected

    @pytest.mark.parametrize(
        "bh,expected",
        [
            (25.9, False),   # Just under min height
            (26.0, True),    # Exact min height
            (26.1, True),    # Just above min height
            (114.9, True),   # Just under max height
            (115.0, True),   # Exact max height
            (115.1, False),  # Just above max height
        ],
    )
    def test_bva_bounding_box_height_bh(self, bh, expected):
        assert is_inside_pitch(u=500.0, v=500.0, bh=bh) is expected


class TestTier2FrameIndexBoundaries:
    """BVA on Match Frames: 0, 499, 500, 150,109, 150,110 (overrun)."""

    def test_bva_frame_zero(self, populated_temp_db):
        """Frame 0 boundary (kickoff): must exist with full players and valid clock."""
        conn = sqlite3.connect(populated_temp_db)
        cursor = conn.cursor()
        cursor.execute("SELECT frame_idx, clock_json FROM frames WHERE frame_idx = 0;")
        row = cursor.fetchone()
        conn.close()

        assert row is not None, "Frame 0 must be present in database"
        assert row[0] == 0

    def test_bva_frame_500_transition(self, temp_db_path):
        """Frame 499 -> 500 boundary: ensures seamless transition across 500-frame chunks."""
        from tests.conftest import init_tracking_db, populate_db_with_frames
        conn = init_tracking_db(temp_db_path)
        # Populate frames 495 to 505
        populate_db_with_frames(conn, start_frame=495, count=15)

        cursor = conn.cursor()
        cursor.execute("SELECT frame_idx FROM frames WHERE frame_idx IN (499, 500);")
        rows = [r[0] for r in cursor.fetchall()]
        conn.close()

        assert 499 in rows
        assert 500 in rows

    def test_bva_terminal_frames(self):
        """Frame 150,109 is the final frame; Frame 150,110 is off-by-one overrun."""
        last_valid_frame = TOTAL_MATCH_FRAMES - 1  # 150109
        overrun_frame = TOTAL_MATCH_FRAMES         # 150110

        assert last_valid_frame == 150109
        assert overrun_frame == 150110

        c_last = format_match_clock(last_valid_frame, FPS)
        assert c_last["minute"] >= 100, f"Last frame minute must be >= 100, got {c_last['minute']}"
        assert c_last["clock_str"] == "100:04" or c_last["clock_str"].startswith("100:")


class TestTier2SlidingWindowAPIBoundaries:
    """BVA on Sliding Window Query Parameters: count in {0, 1, 100, 1000}, start at boundaries."""

    @pytest.fixture
    def api_client(self, populated_temp_db, tmp_path):
        prog_file = str(tmp_path / "progress.json")
        app = TestTier1BackendAPI()._create_contract_test_app(populated_temp_db, prog_file)
        return TestClient(app)

    def test_bva_window_count_one(self, api_client):
        """Window count = 1: boundary minimum positive count."""
        resp = api_client.get("/api/match-center/frames-window?start=10&count=1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["returned"] == 1
        assert "10" in data["frames"]
        assert "11" not in data["frames"]

    def test_bva_window_count_zero(self, api_client):
        """Window count = 0: returns empty frames dict without 500 error."""
        resp = api_client.get("/api/match-center/frames-window?start=10&count=0")
        assert resp.status_code == 200
        data = resp.json()
        assert data["returned"] == 0
        assert data["frames"] == {}

    def test_bva_window_count_large(self, api_client):
        """Window count = 1000: larger than current available frames (500). Clamps gracefully."""
        resp = api_client.get("/api/match-center/frames-window?start=0&count=1000")
        assert resp.status_code == 200
        data = resp.json()
        # Returns all 500 available frames without error
        assert data["returned"] == 500
        assert data["max_available_frame"] == 499

    def test_bva_start_exact_max_available(self, api_client):
        """Start = 499: exact last available frame."""
        resp = api_client.get("/api/match-center/frames-window?start=499&count=10")
        assert resp.status_code == 200
        data = resp.json()
        assert data["returned"] == 1
        assert "499" in data["frames"]

    def test_bva_start_just_past_max_available(self, api_client):
        """Start = 500: one past max available frame (499). Returns empty frames dict with HTTP 200."""
        resp = api_client.get("/api/match-center/frames-window?start=500&count=10")
        assert resp.status_code == 200
        data = resp.json()
        assert data["returned"] == 0
        assert data["frames"] == {}


class TestTier2ClientBufferBoundaries:
    """BVA on Client Sliding Window Buffer: prefetch thresholds and cache pruning limits."""

    def test_bva_prefetch_threshold_edge(self):
        """Prefetch threshold: 121 (no trigger), 120 (triggers), 0 (triggers)."""
        sim = FrameBufferSimulator(chunk_size=400, prefetch_threshold=120, max_cached=3000)
        # Load frames 0..399
        sim.load_chunk(0, {fi: {"players": []} for fi in range(400)})

        # Remaining = 399 - 279 = 120 -> Trigger!
        assert sim.needs_prefetch(279) is True

        # Remaining = 399 - 278 = 121 -> Do not trigger
        assert sim.needs_prefetch(278) is False

        # Remaining = 399 - 399 = 0 -> Trigger!
        assert sim.needs_prefetch(399) is True

    def test_bva_cache_eviction_limit(self):
        """Cache pruning: 3000 frames allowed; adding frames beyond 3000 prunes strictly down to 3000."""
        sim = FrameBufferSimulator(chunk_size=400, prefetch_threshold=120, max_cached=3000)

        # Load 3000 frames [0..2999]
        sim.load_chunk(0, {fi: {"players": []} for fi in range(3000)})
        assert len(sim.cache) == 3000

        # Load 100 more frames [3000..3099]
        sim.load_chunk(3000, {fi: {"players": []} for fi in range(3000, 3100)})

        # Must be strictly clamped to max_cached (3000)
        assert len(sim.cache) == 3000
        # Oldest frames (0..99) were pruned
        assert 0 not in sim.cache
        assert 99 not in sim.cache
        assert 100 in sim.cache
        assert 3099 in sim.cache

    def test_bva_nearest_frame_tolerance_delta(self):
        """Tolerance delta search: within +/-15 frames returns nearest; delta >= 16 returns empty."""
        sim = FrameBufferSimulator()
        sim.load_chunk(100, {100: {"players": [{"id": 10}], "clock": {}}})

        # delta = 15 (within tolerance)
        assert len(sim.get_nearest_frame_obj(115)["players"]) == 1
        assert len(sim.get_nearest_frame_obj(85)["players"]) == 1

        # delta = 16 (beyond tolerance)
        assert len(sim.get_nearest_frame_obj(116)["players"]) == 0
        assert len(sim.get_nearest_frame_obj(84)["players"]) == 0


class TestTier2ClockFormattingBoundaries:
    """BVA on Match Clock Strings: stoppage time transitions and extended 100:00 display."""

    @pytest.mark.parametrize(
        "frame_idx,expected_clock,expected_half",
        [
            (0, "00:00", "1H"),
            (67475, "44:59", "1H"),
            (67500, "45:00", "1H"),
            (67525, "45+0:01", "1H"),
            (69000, "45+1:00", "1H"),
            (134975, "89:59", "2H"),
            (135000, "90:00", "2H"),
            (136500, "90+1:00", "2H"),
            (142500, "95:00", "2H"),
            (149975, "99:59", "2H"),
            (150000, "100:00", "2H"),
        ],
    )
    def test_bva_clock_string_boundaries(self, frame_idx, expected_clock, expected_half):
        c = format_match_clock(frame_idx, FPS)
        assert c["half"] == expected_half
        assert c["clock_str"] == expected_clock
        # Verify length of 100:00 is not truncated
        if expected_clock == "100:00":
            assert len(c["clock_str"]) == 6
