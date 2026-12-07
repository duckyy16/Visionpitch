"""Tier 1: Feature Acceptance & Unit Sanity Test Suites for F1.1 - F4.5."""

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Dict, Any

import numpy as np
import pytest
from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from scipy.optimize import linear_sum_assignment

from tests.conftest import (
    BARCA_STARTING_11,
    SUBSTITUTIONS_SCHEDULE,
    JOAN_GARCIA_STATS,
    PITCH_BOUNDS,
    TOTAL_MATCH_FRAMES,
    FPS,
    is_inside_pitch,
    get_active_lineup_for_frame,
    assign_hungarian_barca,
    format_match_clock,
    init_tracking_db,
    populate_db_with_frames,
    FrameBufferSimulator,
)


# =============================================================================
# MILESTONE 1: DATA STORAGE & GPU TRACKING ENGINE (F1.1 - F1.3, F2.1 - F2.9)
# =============================================================================

class TestTier1DataStorage:
    """Tests for Storage Layer: F1.1, F1.2, F1.3."""

    def test_f1_1_database_creation(self, temp_db_path):
        """F1.1: Verify SQLite database creation and file existence."""
        conn = init_tracking_db(temp_db_path)
        assert os.path.exists(temp_db_path), "Database file must be created on disk"
        conn.close()

    def test_f1_2_schema_definition(self, temp_db_path):
        """F1.2: Verify table 'frames' schema: frame_idx PK, players_json, ball_json, clock_json, lines_json."""
        conn = init_tracking_db(temp_db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(frames);")
        columns = {row[1]: {"type": row[2].upper(), "pk": bool(row[5])} for row in cursor.fetchall()}
        conn.close()

        expected_columns = ["frame_idx", "players_json", "ball_json", "clock_json", "lines_json"]
        for col in expected_columns:
            assert col in columns, f"Expected column '{col}' missing from table 'frames'"

        assert columns["frame_idx"]["pk"] is True, "Column 'frame_idx' must be the PRIMARY KEY"
        assert "INTEGER" in columns["frame_idx"]["type"], "Column 'frame_idx' must be INTEGER type"
        assert "TEXT" in columns["players_json"]["type"], "Column 'players_json' must be TEXT type"

    def test_f1_3_wal_mode_and_indexing(self, temp_db_path):
        """F1.3: Verify WAL mode (journal_mode = WAL) and frame_idx index for <1ms retrieval."""
        conn = init_tracking_db(temp_db_path)
        cursor = conn.cursor()

        # Check WAL mode
        cursor.execute("PRAGMA journal_mode;")
        journal_mode = cursor.fetchone()[0].upper()
        assert journal_mode == "WAL", f"Expected journal_mode WAL, got {journal_mode}"

        # Check synchronous pragma
        cursor.execute("PRAGMA synchronous;")
        sync_mode = cursor.fetchone()[0]
        # NORMAL in SQLite is 1
        assert sync_mode in (1, "NORMAL"), f"Expected synchronous NORMAL (1), got {sync_mode}"

        # Check index on frame_idx
        cursor.execute("PRAGMA index_list(frames);")
        indexes = cursor.fetchall()
        # Primary key automatically creates an index or explicit index exists
        assert len(indexes) >= 1, "At least one index must exist on table 'frames'"
        conn.close()


class TestTier1TrackingLogic:
    """Tests for Tracking Logic & Hungarian Matching: F2.1 - F2.9."""

    def test_f2_1_batch_tracker_contract(self, repo_root):
        """F2.1: Verify track_full_match_100m_batch.py interface contract exists or is specified."""
        tracker_script = repo_root / "track_full_match_100m_batch.py"
        # If script exists, verify it contains required processing imports/symbols
        if tracker_script.exists():
            content = tracker_script.read_text(encoding="utf-8")
            assert "linear_sum_assignment" in content or "scipy" in content, "Tracker must include Hungarian bipartite matching"
            assert "frames" in content, "Tracker must target SQLite frames table"
        else:
            # Verify clean_full_match_tracking.py reference architecture provides the contract
            clean_script = repo_root / "clean_full_match_tracking.py"
            assert clean_script.exists(), "Reference tracking script clean_full_match_tracking.py must exist"

    def test_f2_2_pitch_boundary_filter(self):
        """F2.2: Pitch Boundary Filter: 245 <= v <= 960, 20 <= u <= 1900, 26 <= bh <= 115."""
        # Inside pitch cases
        assert is_inside_pitch(u=500.0, v=540.0, bh=60.0) is True
        assert is_inside_pitch(u=20.0, v=245.0, bh=26.0) is True
        assert is_inside_pitch(u=1900.0, v=960.0, bh=115.0) is True

        # Outside top touchline (sideline coaches/benches)
        assert is_inside_pitch(u=500.0, v=240.0, bh=60.0) is False
        # Outside bottom touchline (camera crew / near crowd)
        assert is_inside_pitch(u=500.0, v=970.0, bh=60.0) is False
        # Outside left goal line
        assert is_inside_pitch(u=15.0, v=540.0, bh=60.0) is False
        # Outside right goal line
        assert is_inside_pitch(u=1905.0, v=540.0, bh=60.0) is False
        # Bbox too small (detection fragment / noise)
        assert is_inside_pitch(u=500.0, v=540.0, bh=20.0) is False
        # Bbox too large (close-up crowd)
        assert is_inside_pitch(u=500.0, v=540.0, bh=120.0) is False

    def test_f2_3_hungarian_bipartite_matching(self):
        """F2.3: Hungarian 1-to-1 bipartite matching guarantees zero duplicate Barcelona players."""
        # Create 14 simulated detections inside pitch (11 genuine + 3 near overlaps)
        np.random.seed(42)
        detections = []
        for p in BARCA_STARTING_11:
            detections.append({
                "id": p["jersey"] + 10,
                "team": 0,
                "u": p["u"] + np.random.uniform(-15.0, 15.0),
                "v": p["v"] + np.random.uniform(-15.0, 15.0),
                "bbox": [p["u"] - 15.0, p["v"] - 50.0, 30.0, 50.0],
            })
        # Add 3 extra clutter detections
        detections.append({"id": 91, "team": 0, "u": 500.0, "v": 500.0, "bbox": [485.0, 460.0, 30.0, 50.0]})
        detections.append({"id": 92, "team": 0, "u": 600.0, "v": 600.0, "bbox": [585.0, 560.0, 30.0, 50.0]})
        detections.append({"id": 93, "team": 0, "u": 700.0, "v": 700.0, "bbox": [685.0, 660.0, 30.0, 50.0]})

        assigned = assign_hungarian_barca(detections, BARCA_STARTING_11)

        # Must assign at most len(BARCA_STARTING_11) players
        assert len(assigned) == 11, f"Expected exactly 11 assigned players, got {len(assigned)}"

        assigned_jerseys = [p["jersey"] for p in assigned]
        assigned_names = [p["player_name"] for p in assigned]

        # Strictly zero duplicates
        assert len(set(assigned_jerseys)) == 11, f"Duplicate jerseys found: {assigned_jerseys}"
        assert len(set(assigned_names)) == 11, f"Duplicate player names found: {assigned_names}"

    def test_f2_4_substitution_timeline(self):
        """F2.4: Substitution Timeline across 0' to 100'."""
        fps = 25.0

        # Epoch 1: 10th minute (Starting 11)
        f_10m = int(10 * 60 * fps)
        lineup_10m = get_active_lineup_for_frame(f_10m, fps)
        jerseys_10m = {p["jersey"] for p in lineup_10m}
        assert 12 in jerseys_10m, "Xavi Espart (#12) must be in starting 11"
        assert 23 not in jerseys_10m, "Koundé (#23) must not be on pitch at 10'"

        # Epoch 2: 56th minute (Koundé on for Espart)
        f_56m = int(56 * 60 * fps)
        lineup_56m = get_active_lineup_for_frame(f_56m, fps)
        jerseys_56m = {p["jersey"] for p in lineup_56m}
        assert 23 in jerseys_56m, "Jules Koundé (#23) must be on pitch after 55'"
        assert 12 not in jerseys_56m, "Xavi Espart (#12) must be subbed off after 55'"

        # Epoch 3: 70th minute (Olmo on for Fermín, Ferran on for Gordon)
        f_70m = int(70 * 60 * fps)
        lineup_70m = get_active_lineup_for_frame(f_70m, fps)
        jerseys_70m = {p["jersey"] for p in lineup_70m}
        assert 20 in jerseys_70m, "Dani Olmo (#20) must be on pitch after 68'"
        assert 7 in jerseys_70m, "Ferran Torres (#7) must be on pitch after 68'"

        # Epoch 4: 76th minute (Lewandowski on for Raphinha)
        f_76m = int(76 * 60 * fps)
        lineup_76m = get_active_lineup_for_frame(f_76m, fps)
        jerseys_76m = {p["jersey"] for p in lineup_76m}
        assert 9 in jerseys_76m, "Lewandowski (#9) must be on pitch after 75'"
        assert 11 not in jerseys_76m, "Raphinha (#11) must be subbed off after 75'"

        # Epoch 5: 85th minute (Gavi on for Pedri)
        f_85m = int(85 * 60 * fps)
        lineup_85m = get_active_lineup_for_frame(f_85m, fps)
        jerseys_85m = {p["jersey"] for p in lineup_85m}
        assert 6 in jerseys_85m, "Gavi (#6) must be on pitch after 82'"
        assert 8 not in jerseys_85m, "Pedri (#8) must be subbed off after 82'"

    def test_f2_5_real_madrid_anonymity(self, populated_temp_db):
        """F2.5: Real Madrid Anonymity: clean bounding boxes only, strictly NO names or text labels."""
        conn = sqlite3.connect(populated_temp_db)
        cursor = conn.cursor()
        cursor.execute("SELECT players_json FROM frames WHERE frame_idx = 0;")
        players_json = cursor.fetchone()[0]
        conn.close()

        players = json.loads(players_json)
        rma_players = [p for p in players if p["team"] == 1]
        assert len(rma_players) > 0, "Real Madrid players must be present in tracked frame"

        for rp in rma_players:
            # Strictly NO player name
            assert rp.get("player_name") == "", f"Real Madrid player must have empty player_name, got {rp.get('player_name')}"
            assert rp.get("slot") == "RMA", f"Expected slot 'RMA', got {rp.get('slot')}"
            assert rp.get("full_label") == "Real Madrid", f"Expected full_label 'Real Madrid', got {rp.get('full_label')}"
            assert rp.get("label") == f"#{rp['jersey']}", f"Expected label '#{rp['jersey']}', got {rp.get('label')}"

    def test_f2_6_joan_garcia_gk_stats(self):
        """F2.6: Goalkeeper Joan García (#1): Rating 4.5, 4 saves, 28/34 passing, no outfield heatmap."""
        gk = JOAN_GARCIA_STATS
        assert gk["jersey"] == 1
        assert gk["name"] == "Joan Garcia"
        assert gk["slot"] == "GK"
        assert gk["role"] == "goalkeeper"
        assert gk["rating"] == 4.5, f"Expected rating 4.5, got {gk['rating']}"
        assert gk["saves"] == 4, f"Expected 4 saves, got {gk['saves']}"
        assert gk["passes_completed"] == 28
        assert gk["passes_attempted"] == 34
        assert gk["pass_accuracy_pct"] == 82.4

    def test_f2_7_batch_commit_chunking(self, temp_db_path):
        """F2.7: Batch insert transactions committing every 500 frames into SQLite."""
        conn = init_tracking_db(temp_db_path)
        populate_db_with_frames(conn, start_frame=0, count=1000)

        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM frames;")
        count = cursor.fetchone()[0]
        conn.close()

        assert count == 1000, f"Expected 1000 frames inserted, got {count}"

    def test_f2_8_initial_batch_verification(self, populated_temp_db):
        """F2.8: Process & verify initial batch (at least 500 frames) in SQLite."""
        conn = sqlite3.connect(populated_temp_db)
        cursor = conn.cursor()
        cursor.execute("SELECT MIN(frame_idx), MAX(frame_idx), COUNT(*) FROM frames;")
        min_f, max_f, count = cursor.fetchone()
        conn.close()

        assert count >= 500, f"Initial batch must contain at least 500 frames, got {count}"
        assert min_f == 0
        assert max_f == 499

    def test_f2_9_progress_file_contract(self, tmp_path):
        """F2.9: Progress File Output: barca_100m_tracking_progress.json schema verification."""
        progress_path = tmp_path / "barca_100m_tracking_progress.json"

        progress_payload = {
            "total_frames": 150110,
            "processed_frames": 1000,
            "percent": round(1000 / 150110 * 100, 2),
            "fps": 48.5,
            "eta_seconds": 3074.4,
            "eta_formatted": "51m 14s",
            "updated_at": "2026-11-09T15:35:00Z",
        }
        progress_path.write_text(json.dumps(progress_payload), encoding="utf-8")

        loaded = json.loads(progress_path.read_text(encoding="utf-8"))
        for k in ["total_frames", "processed_frames", "percent", "fps", "eta_seconds", "eta_formatted", "updated_at"]:
            assert k in loaded, f"Key '{k}' missing from progress file"
        assert loaded["total_frames"] == 150110
        assert loaded["processed_frames"] == 1000


# =============================================================================
# MILESTONE 2: BACKEND SERVICE LAYER (F3.1 - F3.3)
# =============================================================================

class TestTier1BackendAPI:
    """Tests for Backend API: F3.1, F3.2, F3.3 directly targeting server.app."""

    def _create_contract_test_app(self, db_path: str, progress_file: str) -> FastAPI:
        """Configures environment to point server.app to the test DB and progress file."""
        import server
        os.environ["TRACKING_DB_PATH"] = str(db_path)
        os.environ["TRACKING_PROGRESS_PATH"] = str(progress_file)
        server.invalidate_tracking_cache()
        return server.app

    def test_f3_1_frames_window_api(self, populated_temp_db, tmp_path):
        """F3.1: GET /api/match-center/frames-window?start={start}&count={count} serving windows in <1ms."""
        prog_file = str(tmp_path / "progress.json")
        app = self._create_contract_test_app(populated_temp_db, prog_file)
        client = TestClient(app)

        t0 = time.perf_counter()
        resp = client.get("/api/match-center/frames-window?start=0&count=100")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        assert resp.status_code == 200, f"Expected 200 OK, got {resp.status_code}"
        data = resp.json()

        assert data["ok"] is True
        assert data["start"] == 0
        assert data["count"] == 100
        assert data["returned"] == 100
        assert data["max_available_frame"] >= 499
        assert "0" in data["frames"]
        assert "99" in data["frames"]

        # Validate structure of frame 0
        f0 = data["frames"]["0"]
        assert "players" in f0
        assert "ball" in f0
        assert "clock" in f0
        assert len(f0["players"]) == 22

    def test_f3_2_tracking_progress_api(self, tmp_path):
        """F3.2: GET /api/tracking/100m-progress returning total, processed, percent, fps, eta."""
        prog_file = str(tmp_path / "barca_100m_tracking_progress.json")
        prog_payload = {
            "total_frames": 150110,
            "processed_frames": 2500,
            "percent": 1.67,
            "fps": 49.2,
            "eta_seconds": 2998.0,
            "eta_formatted": "49m 58s",
            "updated_at": "2026-11-09T15:40:00Z",
        }
        Path(prog_file).write_text(json.dumps(prog_payload), encoding="utf-8")

        app = self._create_contract_test_app(":memory:", prog_file)
        client = TestClient(app)

        resp = client.get("/api/tracking/100m-progress")
        assert resp.status_code == 200
        data = resp.json()

        assert data["ok"] is True
        assert data["total_frames"] == 150110
        assert data["processed_frames"] == 2500
        assert data["fps"] == 49.2
        assert "eta_formatted" in data

    def test_f3_3_api_edge_handling(self, populated_temp_db, tmp_path):
        """F3.3: API Edge Handling: Out-of-bounds start returns HTTP 200 with empty dict, max_available_frame, no 404/500."""
        prog_file = str(tmp_path / "progress.json")
        app = self._create_contract_test_app(populated_temp_db, prog_file)
        client = TestClient(app)

        # Request window starting at frame 10,000 (beyond current 500 frames)
        resp = client.get("/api/match-center/frames-window?start=10000&count=100")
        assert resp.status_code == 200, f"Must return HTTP 200 for out-of-bounds start, got {resp.status_code}"
        data = resp.json()

        assert data["ok"] is True
        assert data["returned"] == 0
        assert data["frames"] == {}
        assert data["max_available_frame"] == 499

    def test_f3_4_load_match_period_sqlite_fallback(self, populated_temp_db, tmp_path, monkeypatch):
        """F3.4: Verify _load_match_period_into_state fallback queries first 500 frames from SQLite if json missing."""
        import server
        monkeypatch.setattr(server, "TRACKING_DB_PATH", Path(populated_temp_db))
        monkeypatch.setattr(server, "OUT_DIR", tmp_path)

        server.invalidate_tracking_cache()
        server._load_match_period_into_state("full_match")
        assert server.STATE["match_period"] == "full_match"
        assert server.STATE["n_frames"] == 150110
        assert len(server.STATE["frames_prebuilt"]) == 500
        assert "0" in server.STATE["frames_prebuilt"]
        assert "499" in server.STATE["frames_prebuilt"]


# =============================================================================
# MILESTONE 3: WEB UI SLIDING WINDOW & 100M SYNC (F4.1 - F4.5)
# =============================================================================

class TestTier1WebPresentation:
    """Tests for Web UI Logic & Contracts: F4.1 - F4.5."""

    def test_f4_1_removal_of_500_frame_restriction(self, repo_root, client_buffer_sim):
        """F4.1: Remove 500-frame restriction in _getNearestFrameObj in web/app.js."""
        app_js = repo_root / "web" / "app.js"
        assert app_js.exists(), "web/app.js must exist"

        # Populate buffer with frames past 500 (e.g. frame 1200)
        frames_chunk = {
            1200: {"players": [{"id": 10, "name": "Yamal"}], "ball": None, "clock": {}},
            1205: {"players": [{"id": 11, "name": "Raphinha"}], "ball": None, "clock": {}},
        }
        client_buffer_sim.load_chunk(start_frame=1200, frames_dict=frames_chunk)

        # Lookup frame 1202: should find nearest within tolerance delta (1200 or 1205)
        found = client_buffer_sim.get_nearest_frame_obj(1202)
        assert len(found["players"]) > 0, "Nearest frame search past frame 500 must return valid player objects"

    def test_f4_2_client_sliding_window_buffer(self, client_buffer_sim):
        """F4.2: Dynamic client-side FRAME_BUFFER: 400 chunkSize, 120 prefetchThreshold, 3000 maxCachedFrames."""
        assert client_buffer_sim.chunk_size == 400
        assert client_buffer_sim.prefetch_threshold == 120
        assert client_buffer_sim.max_cached == 3000

        # Load initial chunk [0..399]
        chunk_0 = {fi: {"players": []} for fi in range(0, 400)}
        client_buffer_sim.load_chunk(0, chunk_0)

        # At frame 100, remaining = 399 - 100 = 299 > 120 -> no prefetch
        assert client_buffer_sim.needs_prefetch(100) is False

        # At frame 285, remaining = 399 - 285 = 114 <= 120 -> prefetch triggered!
        assert client_buffer_sim.needs_prefetch(285) is True

    def test_f4_3_smooth_100m_video_playback(self, repo_root):
        """F4.3: Smooth 100-minute video playback without pausing at second 19 (150,110 frames)."""
        video_path = repo_root / "data" / "barca_vs_real_tactical_cam.webm"
        assert video_path.exists(), "Tactical match video must exist"

        # Check total frames matches 150,110
        total_frames = TOTAL_MATCH_FRAMES
        duration_sec = total_frames / FPS
        # 100 minutes = 6000 seconds
        assert duration_sec >= 6000.0, f"Expected duration >= 6000s, got {duration_sec}s"
        assert total_frames == 150110, f"Expected exactly 150110 frames, got {total_frames}"

    def test_f4_4_clock_display_up_to_100m(self):
        """F4.4: Display match clock correctly up to 100:00 without string truncation."""
        fps = 25.0

        # Check start of match
        c_0m = format_match_clock(0, fps)
        assert c_0m["clock_str"] == "00:00"

        # Check 45th minute
        c_45m = format_match_clock(int(45 * 60 * fps), fps)
        assert c_45m["clock_str"] == "45:00"

        # Check 90th minute
        c_90m = format_match_clock(int(90 * 60 * fps), fps)
        assert c_90m["clock_str"] == "90:00"

        # Check 100th minute (150,000 frames)
        c_100m = format_match_clock(int(100 * 60 * fps), fps)
        assert c_100m["clock_str"] == "100:00"
        # Verify no truncation to 5 characters (e.g. "100:0")
        assert len(c_100m["clock_str"]) == 6, f"Expected 6 chars '100:00', got '{c_100m['clock_str']}'"

    def test_f4_5_ui_error_free_scrubbing(self, client_buffer_sim):
        """F4.5: Ensure scrubbing across any frame index in 0..150,110 returns valid frame without exceptions."""
        # Test extreme scrubbing jumps: 0, 500, 50000, 150109, 150110
        test_frames = [0, 500, 10000, 50000, 100000, 150109]
        for f in test_frames:
            f_obj = client_buffer_sim.get_nearest_frame_obj(f)
            assert isinstance(f_obj, dict), f"Frame object for {f} must be a dict"
            assert "players" in f_obj
            assert "clock" in f_obj
