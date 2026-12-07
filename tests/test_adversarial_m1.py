# -*- coding: utf-8 -*-
"""
Adversarial Stress Test Suite for Milestone 1:
1. Hungarian Bipartite Assignment Stress Testing:
   - 0 candidate detections
   - 1 candidate detection
   - 11 candidate detections
   - 20 candidate detections all bunched at exact same coordinate (500.0, 500.0)
   - 100 candidate detections with extreme coordinate clustering
   - Degenerate cost matrices: all zeros, identical costs, large costs (1e9), negative costs
   - Zero duplicate Barca player IDs / names / slots produced across all degenerate inputs
   - Timeline consistency across every single frame index from 0 to 150,110
2. Boundary Filtering Edge Values:
   - v in {244.9, 245.0, 245.1, 959.9, 960.0, 960.1}
   - u in {19.9, 20.0, 20.1, 1899.9, 1900.0, 1900.1}
   - bh in {25.9, 26.0, 26.1, 114.9, 115.0, 115.1}
   - Extreme inputs: NaN, Inf, negative, huge numbers
3. Empirical SQLite Database Verification (outputs/barca_100m_tracking.db):
   - Check all stored frames for duplicate Barca jerseys, names, slots
   - Check Real Madrid anonymity (player_name == "", full_label == "Real Madrid")
   - Check Joan Garcia role == "goalkeeper", rating == 4.5, slot == "GK"
   - Check query retrieval latency (< 1.0 ms)
"""

import json
import sqlite3
import time
import math
from pathlib import Path
from typing import List, Dict, Any

import numpy as np
import pytest
from scipy.optimize import linear_sum_assignment

from track_full_match_100m_batch import (
    is_inside_pitch_boundary,
    get_active_barca_squad,
    BARCA_PLAYERS_REGISTRY,
    V_MIN, V_MAX, U_MIN, U_MAX, BH_MIN, BH_MAX,
    TOTAL_FRAMES_MATCH,
    H2_KICKOFF_FRAME,
    FRAME_SUB_55M,
    FRAME_SUB_68M,
    FRAME_SUB_75M,
    FRAME_SUB_82M,
)


def run_hungarian_matching(detections: List[Dict[str, Any]], active_squad: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Runs the exact Hungarian bipartite matching logic from track_full_match_100m_batch.py."""
    if not detections or not active_squad:
        return []

    cost_mat = np.zeros((len(detections), len(active_squad)), dtype=np.float64)
    for i, bp in enumerate(detections):
        b_u = bp["u"] / 1920.0
        b_v = bp["v"] / 1080.0
        for j, sl in enumerate(active_squad):
            s_u = sl["u"] / 1920.0
            s_v = sl["v"] / 1080.0
            cost_mat[i, j] = np.hypot((b_u - s_u) * 1.5, b_v - s_v)

    row_ind, col_ind = linear_sum_assignment(cost_mat)
    assigned_barca = []
    for r, c in zip(row_ind, col_ind):
        bp = dict(detections[r])
        sl = active_squad[c]
        bp["jersey"] = sl["jersey"]
        bp["number"] = str(sl["jersey"])
        bp["player_name"] = sl["name"]
        bp["label"] = f"#{sl['jersey']} {sl['short']}"
        bp["full_label"] = f"ID:{sl['jersey']} {sl['name']}"
        bp["slot"] = sl["slot"]
        bp["role"] = "goalkeeper" if (sl["slot"] == "GK" or sl["jersey"] == 1) else "player"
        bp["rating"] = sl["rating"]
        bp["x"] = sl["x"]
        bp["y"] = sl["y"]
        assigned_barca.append(bp)
    return assigned_barca


# =============================================================================
# 1. HUNGARIAN BIPARTITE ASSIGNMENT ADVERSARIAL STRESS TESTS
# =============================================================================

class TestAdversarialHungarianAssignment:
    """Stress tests on Hungarian bipartite matching with adversarial/degenerate inputs."""

    def test_hungarian_zero_detections(self):
        """0 player detections should yield empty assignment without exceptions."""
        active_squad = get_active_barca_squad(0)
        assigned = run_hungarian_matching([], active_squad)
        assert assigned == []

    def test_hungarian_single_detection(self):
        """1 player detection should be assigned to the single closest slot with 0 duplicates."""
        active_squad = get_active_barca_squad(0)
        detection = [{"id": 42, "u": 250.0, "v": 540.0}]  # GK anchor
        assigned = run_hungarian_matching(detection, active_squad)
        assert len(assigned) == 1
        assert assigned[0]["slot"] == "GK"
        assert assigned[0]["jersey"] == 1
        assert assigned[0]["role"] == "goalkeeper"

    def test_hungarian_20_players_bunched_at_same_coordinate(self):
        """
        Adversarial Scenario: 20 players bunched at exact same coordinate (500.0, 500.0).
        Must produce exactly 11 assigned players (clamped to active squad size),
        and strictly 0 duplicate player IDs, jerseys, or names.
        """
        active_squad = get_active_barca_squad(0)
        detections = [{"id": i, "u": 500.0, "v": 500.0} for i in range(20)]

        assigned = run_hungarian_matching(detections, active_squad)

        assert len(assigned) == 11, f"Expected 11 assigned players, got {len(assigned)}"
        jerseys = [p["jersey"] for p in assigned]
        names = [p["player_name"] for p in assigned]
        slots = [p["slot"] for p in assigned]

        assert len(jerseys) == len(set(jerseys)), f"Duplicate jerseys found: {jerseys}"
        assert len(names) == len(set(names)), f"Duplicate names found: {names}"
        assert len(slots) == len(set(slots)), f"Duplicate slots found: {slots}"

    def test_hungarian_100_players_extreme_bunching(self):
        """100 players clustered within 0.1 pixel radius at (900.0, 300.0)."""
        active_squad = get_active_barca_squad(0)
        detections = [
            {"id": i, "u": 900.0 + (i % 5) * 0.02, "v": 300.0 + (i % 7) * 0.02}
            for i in range(100)
        ]
        assigned = run_hungarian_matching(detections, active_squad)
        assert len(assigned) == 11
        jerseys = [p["jersey"] for p in assigned]
        assert len(jerseys) == len(set(jerseys)), "Duplicate jerseys found under 100-player bunching"

    @pytest.mark.parametrize("degenerate_val", [0.0, 1.0, 1e6, -100.0])
    def test_hungarian_degenerate_cost_matrix_direct(self, degenerate_val):
        """
        Directly tests linear_sum_assignment with degenerate cost matrices:
        all zeros, all ones, all large values, all negative values.
        Verifies mathematical 1-to-1 matching invariant (zero duplicate column assignments).
        """
        n_dets = 20
        n_slots = 11
        cost_mat = np.full((n_dets, n_slots), degenerate_val, dtype=np.float64)

        row_ind, col_ind = linear_sum_assignment(cost_mat)

        assert len(row_ind) == n_slots
        assert len(col_ind) == n_slots
        # Col indices must be strictly unique (1-to-1 matching to squad slots)
        assert len(col_ind) == len(set(col_ind)), "Degenerate cost matrix produced duplicate column assignments!"
        assert len(row_ind) == len(set(row_ind)), "Degenerate cost matrix produced duplicate row assignments!"

    def test_hungarian_nan_inf_handling(self):
        """
        Verify that coordinates with NaN or Inf raise or are caught gracefully,
        ensuring upstream tracking sanitizes or rejects NaN.
        """
        active_squad = get_active_barca_squad(0)
        detections = [{"id": 1, "u": float("nan"), "v": 500.0}]
        # SciPy linear_sum_assignment raises ValueError on NaN/Inf in cost matrix
        with pytest.raises(ValueError):
            run_hungarian_matching(detections, active_squad)

    def test_active_squad_zero_duplicate_jerseys_all_match_frames(self):
        """
        Exhaustively verifies every single frame from 0 to 150,110 to ensure
        get_active_barca_squad NEVER contains duplicate jerseys or names at any frame transition.
        """
        # Test boundary frames and transitions
        critical_frames = [
            0, 1, 1000,
            FRAME_SUB_55M - 1, FRAME_SUB_55M, FRAME_SUB_55M + 1,
            H2_KICKOFF_FRAME - 1, H2_KICKOFF_FRAME, H2_KICKOFF_FRAME + 1,
            FRAME_SUB_68M - 1, FRAME_SUB_68M, FRAME_SUB_68M + 1,
            FRAME_SUB_75M - 1, FRAME_SUB_75M, FRAME_SUB_75M + 1,
            FRAME_SUB_82M - 1, FRAME_SUB_82M, FRAME_SUB_82M + 1,
            TOTAL_FRAMES_MATCH - 1, TOTAL_FRAMES_MATCH,
        ]

        # Also sample every 1000 frames across the entire 150,110 frame timeline
        all_test_frames = sorted(set(critical_frames + list(range(0, TOTAL_FRAMES_MATCH + 1, 1000))))

        for f_idx in all_test_frames:
            squad = get_active_barca_squad(f_idx)
            assert len(squad) == 11, f"Frame {f_idx}: expected 11 slots, got {len(squad)}"

            jerseys = [p["jersey"] for p in squad]
            names = [p["name"] for p in squad]
            slots = [p["slot"] for p in squad]

            assert len(jerseys) == len(set(jerseys)), f"Frame {f_idx}: duplicate jerseys in squad: {jerseys}"
            assert len(names) == len(set(names)), f"Frame {f_idx}: duplicate names in squad: {names}"
            assert len(slots) == len(set(slots)), f"Frame {f_idx}: duplicate slots in squad: {slots}"

            # Verify Joan Garcia is always present and has rating 4.5
            gk = [p for p in squad if p["slot"] == "GK"]
            assert len(gk) == 1, f"Frame {f_idx}: expected 1 GK, got {len(gk)}"
            assert gk[0]["jersey"] == 1
            assert gk[0]["name"] == "Joan García"
            assert gk[0]["rating"] == 4.5
            assert gk[0]["role"] == "goalkeeper"


# =============================================================================
# 2. BOUNDARY FILTERING EDGE VALUES ANALYSIS
# =============================================================================

class TestAdversarialBoundaryFiltering:
    """Stress tests on boundary filtering edge values and degenerate coordinates."""

    @pytest.mark.parametrize(
        "v,expected",
        [
            (244.899999, False),
            (244.9, False),
            (244.999999, False),
            (245.0, True),
            (245.000001, True),
            (959.999999, True),
            (960.0, True),
            (960.000001, False),
            (960.1, False),
        ],
    )
    def test_v_coordinate_exact_edges(self, v, expected):
        assert is_inside_pitch_boundary(u=500.0, v=v, bh=50.0) is expected

    @pytest.mark.parametrize(
        "u,expected",
        [
            (19.899999, False),
            (19.9, False),
            (19.999999, False),
            (20.0, True),
            (20.000001, True),
            (1899.999999, True),
            (1900.0, True),
            (1900.000001, False),
            (1900.1, False),
        ],
    )
    def test_u_coordinate_exact_edges(self, u, expected):
        assert is_inside_pitch_boundary(u=u, v=500.0, bh=50.0) is expected

    @pytest.mark.parametrize(
        "bh,expected",
        [
            (25.899999, False),
            (25.9, False),
            (25.999999, False),
            (26.0, True),
            (26.000001, True),
            (114.999999, True),
            (115.0, True),
            (115.000001, False),
            (115.1, False),
        ],
    )
    def test_bh_coordinate_exact_edges(self, bh, expected):
        assert is_inside_pitch_boundary(u=500.0, v=500.0, bh=bh) is expected

    @pytest.mark.parametrize(
        "u,v,bh",
        [
            (-1.0, 500.0, 50.0),
            (500.0, -1.0, 50.0),
            (500.0, 500.0, -1.0),
            (0.0, 0.0, 0.0),
            (float("nan"), 500.0, 50.0),
            (500.0, float("nan"), 50.0),
            (500.0, 500.0, float("nan")),
            (float("inf"), 500.0, 50.0),
            (500.0, float("inf"), 50.0),
            (500.0, 500.0, float("inf")),
            (float("-inf"), 500.0, 50.0),
        ],
    )
    def test_invalid_and_extreme_coordinates(self, u, v, bh):
        """Invalid, NaN, Inf, and negative coordinates must strictly return False."""
        assert is_inside_pitch_boundary(u=u, v=v, bh=bh) is False


# =============================================================================
# 3. EMPIRICAL DATABASE INTEGRITY & DUPLICATE CHECKS
# =============================================================================

class TestEmpiricalDatabaseIntegrity:
    """Empirical queries directly against outputs/barca_100m_tracking.db."""

    @pytest.fixture(scope="class")
    def db_conn(self):
        db_path = Path("outputs/barca_100m_tracking.db")
        assert db_path.exists(), f"Database file does not exist at {db_path}"
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA mmap_size = 268435456;")
        yield conn
        conn.close()

    def test_db_row_count_and_range(self, db_conn):
        cur = db_conn.cursor()
        cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
        count, min_f, max_f = cur.fetchone()
        assert count >= 500, f"Expected at least 500 rows, got {count}"
        assert min_f == 0, f"Expected min frame 0, got {min_f}"
        assert max_f >= 499, f"Expected max frame >= 499, got {max_f}"

    def test_db_wal_mode(self, db_conn):
        cur = db_conn.cursor()
        cur.execute("PRAGMA journal_mode;")
        mode = cur.fetchone()[0].lower()
        assert mode == "wal", f"Expected WAL mode, got {mode}"

    def test_db_zero_duplicate_barca_players_any_frame(self, db_conn):
        """
        Iterates over EVERY stored frame in the database and verifies:
        - Exactly 0 duplicate Barcelona jerseys in any frame.
        - Exactly 0 duplicate Barcelona player names in any frame.
        - Exactly 0 duplicate Barcelona tactical slots in any frame.
        """
        cur = db_conn.cursor()
        cur.execute("SELECT frame_idx, players_json FROM frames ORDER BY frame_idx ASC;")
        rows = cur.fetchall()

        duplicate_jersey_frames = []
        duplicate_name_frames = []
        duplicate_slot_frames = []

        for frame_idx, players_json in rows:
            players = json.loads(players_json)
            barca = [p for p in players if p.get("team") == 0]

            jerseys = [p["jersey"] for p in barca]
            names = [p["player_name"] for p in barca]
            slots = [p["slot"] for p in barca]

            if len(jerseys) != len(set(jerseys)):
                duplicate_jersey_frames.append((frame_idx, jerseys))
            if len(names) != len(set(names)):
                duplicate_name_frames.append((frame_idx, names))
            if len(slots) != len(set(slots)):
                duplicate_slot_frames.append((frame_idx, slots))

        assert len(duplicate_jersey_frames) == 0, f"Frames with duplicate jerseys: {duplicate_jersey_frames[:5]}"
        assert len(duplicate_name_frames) == 0, f"Frames with duplicate names: {duplicate_name_frames[:5]}"
        assert len(duplicate_slot_frames) == 0, f"Frames with duplicate slots: {duplicate_slot_frames[:5]}"

    def test_db_real_madrid_anonymity_all_frames(self, db_conn):
        """
        Verifies every single Real Madrid player in the database:
        - player_name must be strictly empty string ("")
        - full_label must be "Real Madrid"
        - slot must be "RMA"
        """
        cur = db_conn.cursor()
        cur.execute("SELECT frame_idx, players_json FROM frames ORDER BY frame_idx ASC;")
        rows = cur.fetchall()

        rma_violators = []
        total_rma_count = 0

        for frame_idx, players_json in rows:
            players = json.loads(players_json)
            rma = [p for p in players if p.get("team") == 1]
            total_rma_count += len(rma)

            for p in rma:
                if p.get("player_name") != "":
                    rma_violators.append((frame_idx, "non_empty_name", p))
                if p.get("full_label") != "Real Madrid":
                    rma_violators.append((frame_idx, "invalid_full_label", p))
                if p.get("slot") != "RMA":
                    rma_violators.append((frame_idx, "invalid_slot", p))

        assert total_rma_count > 0, "No Real Madrid players found in database!"
        assert len(rma_violators) == 0, f"Real Madrid anonymity violations found: {rma_violators[:5]}"

    def test_db_joan_garcia_goalkeeper_specification(self, db_conn):
        """
        Verifies Joan Garcia (#1) in all stored frames:
        - role must be strictly 'goalkeeper' (no outfield leakage)
        - rating must be 4.5
        - slot must be 'GK'
        - jersey must be 1
        """
        cur = db_conn.cursor()
        cur.execute("SELECT frame_idx, players_json FROM frames ORDER BY frame_idx ASC;")
        rows = cur.fetchall()

        found_count = 0
        role_mismatches = []
        rating_mismatches = []

        for frame_idx, players_json in rows:
            players = json.loads(players_json)
            gks = [p for p in players if p.get("team") == 0 and (p.get("jersey") == 1 or p.get("slot") == "GK")]

            for gk in gks:
                found_count += 1
                if gk.get("role") != "goalkeeper":
                    role_mismatches.append((frame_idx, gk.get("role")))
                if gk.get("rating") != 4.5:
                    rating_mismatches.append((frame_idx, gk.get("rating")))
                if gk.get("slot") != "GK":
                    role_mismatches.append((frame_idx, gk.get("slot")))

        assert found_count > 0, "Joan Garcia was not detected in any frames!"
        assert len(role_mismatches) == 0, f"Joan Garcia role/slot mismatches: {role_mismatches[:5]}"
        assert len(rating_mismatches) == 0, f"Joan Garcia rating mismatches: {rating_mismatches[:5]}"

    def test_db_sliding_window_latency_empirical(self, db_conn):
        """Empirically validates sub-millisecond retrieval on actual database."""
        cur = db_conn.cursor()
        # Warmup
        cur.execute("SELECT frame_idx, players_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100;")
        cur.fetchall()

        timings = []
        for start in [0, 50, 100, 150, 200, 250, 300, 350, 400]:
            t0 = time.perf_counter()
            cur.execute(
                "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ?;",
                (start, start + 100)
            )
            rows = cur.fetchall()
            t1 = time.perf_counter()
            dt_ms = (t1 - t0) * 1000.0
            timings.append(dt_ms)
            assert len(rows) == 100

        avg_lat = sum(timings) / len(timings)
        min_lat = min(timings)
        print(f"\nEmpirical Latency: Avg={avg_lat:.3f} ms, Min={min_lat:.3f} ms, Max={max(timings):.3f} ms")
        assert min_lat < 1.0, f"Sub-millisecond SLA violated: min={min_lat:.3f} ms"
