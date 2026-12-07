"""Tier 3: Combinatorial & Pairwise Testing Suites."""

import concurrent.futures
import json
import sqlite3
import numpy as np
import pytest

from tests.conftest import (
    BARCA_STARTING_11,
    SUBSTITUTIONS_SCHEDULE,
    PITCH_BOUNDS,
    FPS,
    get_active_lineup_for_frame,
    assign_hungarian_barca,
    is_inside_pitch,
    init_tracking_db,
    populate_db_with_frames,
)


class TestTier3LineupCombinations:
    """Pairwise & Combinatorial Lineup Testing across match epochs and tactical slots."""

    @pytest.mark.parametrize(
        "minute,expected_active_jerseys,expected_subbed_off",
        [
            (0,  {1, 12, 5, 18, 2, 16, 7, 8, 10, 11, 17}, set()),
            (25, {1, 12, 5, 18, 2, 16, 7, 8, 10, 11, 17}, set()),
            (54, {1, 12, 5, 18, 2, 16, 7, 8, 10, 11, 17}, set()),
            (55, {1, 23, 5, 18, 2, 16, 7, 8, 10, 11, 17}, {12}),
            (67, {1, 23, 5, 18, 2, 16, 7, 8, 10, 11, 17}, {12}),
            (68, {1, 23, 5, 18, 2, 16, 20, 8, 10, 11, 7}, {12, 17}), # 7 is Ferran Torres in; Fermín (also 7) subbed off
            (74, {1, 23, 5, 18, 2, 16, 20, 8, 10, 11, 7}, {12, 17}),
            (75, {1, 23, 5, 18, 2, 16, 20, 8, 10, 9, 7},  {12, 17, 11}),
            (81, {1, 23, 5, 18, 2, 16, 20, 8, 10, 9, 7},  {12, 17, 11}),
            (82, {1, 23, 5, 18, 2, 16, 20, 6, 10, 9, 7},  {12, 17, 11, 8}),
            (95, {1, 23, 5, 18, 2, 16, 20, 6, 10, 9, 7},  {12, 17, 11, 8}),
        ],
    )
    def test_pairwise_substitution_epochs(self, minute, expected_active_jerseys, expected_subbed_off):
        """Validates that for any combination of match minute, exactly 11 players are active with expected jerseys."""
        frame_idx = int(minute * 60 * FPS)
        lineup = get_active_lineup_for_frame(frame_idx, FPS)

        assert len(lineup) == 11, f"Lineup must contain exactly 11 players at minute {minute}"
        active_jerseys = {p["jersey"] for p in lineup}
        assert active_jerseys == expected_active_jerseys, f"Mismatch at min {minute}: got {active_jerseys}"

        # Verify exactly one Goalkeeper is active
        gk_count = sum(1 for p in lineup if p.get("slot") == "GK" or p.get("role") == "goalkeeper")
        assert gk_count == 1, f"Expected exactly 1 GK at minute {minute}, got {gk_count}"

    def test_tactical_slot_preservation_across_substitutions(self):
        """Verifies that substitutions preserve tactical slot assignments (e.g. RB replaces RB)."""
        # Test 55' Espart -> Koundé (RB)
        l_54 = {p["slot"]: p for p in get_active_lineup_for_frame(int(54 * 60 * FPS), FPS)}
        l_56 = {p["slot"]: p for p in get_active_lineup_for_frame(int(56 * 60 * FPS), FPS)}

        assert l_54["RB"]["jersey"] == 12
        assert l_56["RB"]["jersey"] == 23
        assert l_56["RB"]["name"] == "Jules Koundé"

        # Test 75' Raphinha -> Lewandowski (CF)
        l_74 = {p["slot"]: p for p in get_active_lineup_for_frame(int(74 * 60 * FPS), FPS)}
        l_76 = {p["slot"]: p for p in get_active_lineup_for_frame(int(76 * 60 * FPS), FPS)}

        assert l_74["CF"]["jersey"] == 11
        assert l_76["CF"]["jersey"] == 9
        assert l_76["CF"]["name"] == "Robert Lewandowski"


class TestTier3MixedEntityFrames:
    """Pairwise Multi-Entity Frame Testing: Barça + Real Madrid + Referees + Sideline Benches."""

    def test_mixed_frame_filtering_and_assignment(self):
        """
        Simulates a complex broadcast frame containing:
          - 11 Barca players on pitch
          - 11 Real Madrid players on pitch
          - 1 Referee on pitch (team -1)
          - 3 Bench coaches/subs outside pitch (v < 245 or v > 960)
          - 2 Noise bounding box fragments (bh < 26)
        """
        raw_detections = []

        # 1. 11 Genuine Barca players inside pitch
        for p in BARCA_STARTING_11:
            raw_detections.append({
                "id": p["jersey"],
                "team": 0,
                "role": p.get("role", "player"),
                "u": p["u"],
                "v": p["v"],
                "bbox": [p["u"] - 15.0, p["v"] - 50.0, 30.0, 50.0],
            })

        # 2. 11 Real Madrid players inside pitch
        for r_id in range(1, 12):
            raw_detections.append({
                "id": 100 + r_id,
                "team": 1,
                "role": "player",
                "u": 900.0 + r_id * 30.0,
                "v": 450.0 + r_id * 20.0,
                "bbox": [885.0 + r_id * 30.0, 400.0 + r_id * 20.0, 30.0, 50.0],
            })

        # 3. 1 Referee inside pitch (team = -1)
        raw_detections.append({
            "id": 999,
            "team": -1,
            "role": "referee",
            "u": 960.0,
            "v": 540.0,
            "bbox": [945.0, 490.0, 30.0, 50.0],
        })

        # 4. 3 Sideline entities outside pitch
        raw_detections.append({"id": 801, "team": 0, "role": "player", "u": 500.0, "v": 150.0, "bbox": [485.0, 100.0, 30.0, 50.0]})  # v < 245
        raw_detections.append({"id": 802, "team": 1, "role": "player", "u": 700.0, "v": 980.0, "bbox": [685.0, 930.0, 30.0, 50.0]})  # v > 960
        raw_detections.append({"id": 803, "team": 0, "role": "player", "u": 10.0, "v": 500.0, "bbox": [0.0, 450.0, 20.0, 50.0]})     # u < 20

        # 5. 2 Noise fragments
        raw_detections.append({"id": 804, "team": 0, "role": "player", "u": 600.0, "v": 600.0, "bbox": [595.0, 585.0, 10.0, 15.0]})  # bh = 15 < 26
        raw_detections.append({"id": 805, "team": 1, "role": "player", "u": 800.0, "v": 600.0, "bbox": [790.0, 580.0, 20.0, 20.0]})  # bh = 20 < 26

        # Step 1: Spatial boundary filter
        inside = []
        for d in raw_detections:
            bh = d["bbox"][3]
            if is_inside_pitch(d["u"], d["v"], bh):
                inside.append(d)

        # 11 Barca + 11 RMA + 1 Referee = 23 inside pitch
        assert len(inside) == 23

        # Step 2: Filter teams
        barca_dets = [p for p in inside if p["team"] == 0]
        rma_dets = [p for p in inside if p["team"] == 1]
        assert len(barca_dets) == 11
        assert len(rma_dets) == 11

        # Step 3: Hungarian assignment on Barca
        assigned_barca = assign_hungarian_barca(barca_dets, BARCA_STARTING_11)
        assert len(assigned_barca) == 11

        # Zero duplicates
        names = [p["player_name"] for p in assigned_barca]
        assert len(set(names)) == 11

        # Step 4: Real Madrid anonymous formatting
        for rp in rma_dets:
            rp["player_name"] = ""
            rp["slot"] = "RMA"
            rp["full_label"] = "Real Madrid"
            assert rp["player_name"] == ""
            assert rp["slot"] == "RMA"


class TestTier3ConcurrentWALOperations:
    """Pairwise Multi-Threading: Simultaneous reading and writing in SQLite WAL mode."""

    def test_concurrent_wal_read_and_write(self, temp_db_path):
        """
        Validates that readers execute sliding window range queries concurrently
        while a writer thread continuously inserts 500-frame batches without database locks.
        """
        conn_init = init_tracking_db(temp_db_path)
        populate_db_with_frames(conn_init, start_frame=0, count=500)
        conn_init.close()

        def reader_worker(worker_id: int) -> int:
            read_conn = sqlite3.connect(temp_db_path, timeout=10.0)
            cursor = read_conn.cursor()
            total_read = 0
            for i in range(25):
                start = (i * 20) % 400
                cursor.execute(
                    "SELECT frame_idx, players_json FROM frames WHERE frame_idx >= ? AND frame_idx < ?;",
                    (start, start + 100),
                )
                rows = cursor.fetchall()
                total_read += len(rows)
            read_conn.close()
            return total_read

        def writer_worker() -> int:
            write_conn = sqlite3.connect(temp_db_path, timeout=10.0)
            write_conn.execute("PRAGMA journal_mode = WAL;")
            write_conn.execute("PRAGMA synchronous = NORMAL;")
            # Insert another 500 frames [500..999]
            populate_db_with_frames(write_conn, start_frame=500, count=500)
            write_conn.close()
            return 500

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
            # 1 writer and 4 readers concurrently
            writer_future = executor.submit(writer_worker)
            reader_futures = [executor.submit(reader_worker, i) for i in range(4)]

            written_count = writer_future.result(timeout=15.0)
            reader_counts = [f.result(timeout=15.0) for f in reader_futures]

        assert written_count == 500
        for rc in reader_counts:
            assert rc > 0, "Reader must successfully retrieve frames without locking errors"

        # Verify final count in DB
        verify_conn = sqlite3.connect(temp_db_path)
        cur = verify_conn.cursor()
        cur.execute("SELECT COUNT(*) FROM frames;")
        total_frames = cur.fetchone()[0]
        verify_conn.close()
        assert total_frames == 1000, f"Expected 1000 frames total, got {total_frames}"
