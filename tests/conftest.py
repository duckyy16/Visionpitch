"""Shared Pytest Fixtures, Mock Generators, and Interface Contracts for TactiVision E2E Tests."""

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pytest
from scipy.optimize import linear_sum_assignment


# -----------------------------------------------------------------------------
# 1. CONSTANTS & LINEUP SPECIFICATIONS
# -----------------------------------------------------------------------------

BARCA_STARTING_11 = [
    {"jersey": 1,  "name": "Joan Garcia",    "short": "Garcia",   "slot": "GK",  "u": 250.0, "v": 540.0, "x": 12.0, "y": 34.0, "role": "goalkeeper"},
    {"jersey": 12, "name": "Xavi Espart",   "short": "Espart",   "slot": "RB",  "u": 420.0, "v": 880.0, "x": 26.0, "y": 56.0, "role": "player"},
    {"jersey": 5,  "name": "Pau Cubarsí",    "short": "Cubarsí",  "slot": "RCB", "u": 380.0, "v": 680.0, "x": 22.0, "y": 42.0, "role": "player"},
    {"jersey": 18, "name": "Gerard Martín",  "short": "Martín",   "slot": "LCB", "u": 380.0, "v": 400.0, "x": 22.0, "y": 26.0, "role": "player"},
    {"jersey": 2,  "name": "Joao Cancelo",   "short": "Cancelo",  "slot": "LB",  "u": 420.0, "v": 280.0, "x": 26.0, "y": 12.0, "role": "player"},
    {"jersey": 16, "name": "Rodri",         "short": "Rodri",    "slot": "CDM", "u": 580.0, "v": 540.0, "x": 40.0, "y": 34.0, "role": "player"},
    {"jersey": 7,  "name": "Fermin Lopez",   "short": "Fermín",   "slot": "RCM", "u": 720.0, "v": 720.0, "x": 53.0, "y": 46.0, "role": "player"},
    {"jersey": 8,  "name": "Pedri",          "short": "Pedri",    "slot": "LCM", "u": 720.0, "v": 360.0, "x": 53.0, "y": 22.0, "role": "player"},
    {"jersey": 10, "name": "Lamine Yamal",  "short": "Yamal",    "slot": "RW",  "u": 880.0, "v": 820.0, "x": 74.0, "y": 56.0, "role": "player"},
    {"jersey": 11, "name": "Raphinha",      "short": "Raphinha", "slot": "CF",  "u": 940.0, "v": 540.0, "x": 80.0, "y": 34.0, "role": "player"},
    {"jersey": 17, "name": "Anthony Gordon", "short": "Gordon",   "slot": "LW",  "u": 880.0, "v": 280.0, "x": 74.0, "y": 12.0, "role": "player"},
]

SUBSTITUTIONS_SCHEDULE = [
    {"minute": 55, "out_jersey": 12, "in_player": {"jersey": 23, "name": "Jules Koundé", "short": "Koundé", "slot": "RB", "u": 420.0, "v": 880.0, "x": 26.0, "y": 56.0, "role": "player"}},
    {"minute": 68, "out_jersey": 7,  "in_player": {"jersey": 20, "name": "Dani Olmo", "short": "Olmo", "slot": "RCM", "u": 720.0, "v": 720.0, "x": 53.0, "y": 46.0, "role": "player"}},
    {"minute": 68, "out_jersey": 17, "in_player": {"jersey": 7,  "name": "Ferran Torres", "short": "Ferran", "slot": "LW", "u": 880.0, "v": 280.0, "x": 74.0, "y": 12.0, "role": "player"}},
    {"minute": 75, "out_jersey": 11, "in_player": {"jersey": 9,  "name": "Robert Lewandowski", "short": "Lewandowski", "slot": "CF", "u": 940.0, "v": 540.0, "x": 80.0, "y": 34.0, "role": "player"}},
    {"minute": 82, "out_jersey": 8,  "in_player": {"jersey": 6,  "name": "Gavi", "short": "Gavi", "slot": "LCM", "u": 720.0, "v": 360.0, "x": 53.0, "y": 22.0, "role": "player"}},
]

JOAN_GARCIA_STATS = {
    "jersey": 1,
    "name": "Joan Garcia",
    "role": "goalkeeper",
    "slot": "GK",
    "rating": 4.5,
    "saves": 4,
    "passes_completed": 28,
    "passes_attempted": 34,
    "pass_accuracy_pct": round(28.0 / 34.0 * 100.0, 1),
}

# Pitch boundary thresholds (1920x1080 broadcast view)
PITCH_BOUNDS = {
    "v_min": 245.0,
    "v_max": 960.0,
    "u_min": 20.0,
    "u_max": 1900.0,
    "bh_min": 26.0,
    "bh_max": 115.0,
}

TOTAL_MATCH_FRAMES = 150110
FPS = 25.0


# -----------------------------------------------------------------------------
# 2. HELPER FUNCTIONS: MATCH CLOCK, BOUNDARY FILTER, HUNGARIAN
# -----------------------------------------------------------------------------

def is_inside_pitch(u: float, v: float, bh: float) -> bool:
    """Checks whether a detected bounding box foot position (u, v) and height (bh) are on pitch."""
    return (
        PITCH_BOUNDS["v_min"] <= v <= PITCH_BOUNDS["v_max"]
        and PITCH_BOUNDS["u_min"] <= u <= PITCH_BOUNDS["u_max"]
        and PITCH_BOUNDS["bh_min"] <= bh <= PITCH_BOUNDS["bh_max"]
    )


def get_active_lineup_for_frame(frame_idx: int, fps: float = 25.0) -> List[Dict[str, Any]]:
    """Derives active 11 Barcelona players for a given frame index based on the substitution timeline."""
    current_min = (frame_idx / fps) / 60.0
    lineup = [dict(p) for p in BARCA_STARTING_11]

    for sub in SUBSTITUTIONS_SCHEDULE:
        if current_min >= sub["minute"]:
            # Find and replace player
            out_j = sub["out_jersey"]
            for idx, p in enumerate(lineup):
                if p["jersey"] == out_j:
                    lineup[idx] = dict(sub["in_player"])
                    break
    return lineup


def assign_hungarian_barca(detections: List[Dict[str, Any]], active_lineup: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Applies strict 1-to-1 bipartite Hungarian assignment matching detections to lineup slots."""
    if not detections or not active_lineup:
        return []

    cost_mat = np.zeros((len(detections), len(active_lineup)), dtype=np.float64)
    for i, bp in enumerate(detections):
        bu, bv = bp["u"] / 1920.0, bp["v"] / 1080.0
        for j, sl in enumerate(active_lineup):
            su, sv = sl["u"] / 1920.0, sl["v"] / 1080.0
            cost_mat[i, j] = np.hypot((bu - su) * 1.5, bv - sv)

    row_ind, col_ind = linear_sum_assignment(cost_mat)
    assigned = []
    for r, c in zip(row_ind, col_ind):
        p = dict(detections[r])
        sl = active_lineup[c]
        p["jersey"] = sl["jersey"]
        p["number"] = str(sl["jersey"])
        p["player_name"] = sl["name"]
        p["label"] = f"#{sl['jersey']} {sl['short']}"
        p["full_label"] = f"ID:{sl['jersey']} {sl['name']}"
        p["slot"] = sl["slot"]
        p["role"] = sl.get("role", "player")
        p["x"] = sl.get("x", 50.0)
        p["y"] = sl.get("y", 34.0)
        assigned.append(p)
    return assigned


def format_match_clock(frame_idx: int, fps: float = 25.0) -> Dict[str, Any]:
    """
    Computes official match clock display up to 100:00 without string truncation.
    Halves: 0' - 45': 1H; 45' - 90': 2H; 90'+: ET / Stoppage.
    """
    total_sec = frame_idx / max(1.0, fps)
    tot_min = int(total_sec // 60)
    sec_rem = int(total_sec % 60)

    if tot_min < 45:
        half = "1H"
        clock_str = f"{tot_min:02d}:{sec_rem:02d}"
    elif tot_min == 45 and sec_rem == 0:
        half = "1H"
        clock_str = "45:00"
    elif tot_min < 48:  # 1H extra time
        half = "1H"
        extra = tot_min - 45
        clock_str = f"45+{extra}:{sec_rem:02d}"
    elif tot_min < 90:
        half = "2H"
        clock_str = f"{tot_min:02d}:{sec_rem:02d}"
    elif tot_min == 90 and sec_rem == 0:
        half = "2H"
        clock_str = "90:00"
    else:  # 2H extra time extending to 100:00
        half = "2H"
        extra = tot_min - 90
        clock_str = f"90+{extra}:{sec_rem:02d}" if tot_min < 95 else f"{tot_min:02d}:{sec_rem:02d}"

    return {
        "minute": tot_min,
        "second": sec_rem,
        "half": half,
        "clock_str": clock_str,
        "total_seconds": round(total_sec, 2),
    }


# -----------------------------------------------------------------------------
# 3. CLIENT-SIDE SLIDING WINDOW BUFFER SIMULATOR (F4.2)
# -----------------------------------------------------------------------------

class FrameBufferSimulator:
    """
    Simulates the client-side FRAME_BUFFER contract defined in PROJECT.md:
      - chunkSize = 400 frames
      - prefetchThreshold = 120 frames
      - maxCachedFrames = 3000 frames
      - tolerance delta = ±15 frames
      - No frameIdx < 500 restriction
    """
    def __init__(self, chunk_size: int = 400, prefetch_threshold: int = 120, max_cached: int = 3000):
        self.chunk_size = chunk_size
        self.prefetch_threshold = prefetch_threshold
        self.max_cached = max_cached
        self.cache: Dict[int, Dict[str, Any]] = {}
        self.current_window_start: Optional[int] = None
        self.fetch_history: List[Tuple[int, int]] = []

    def load_chunk(self, start_frame: int, frames_dict: Dict[int, Dict[str, Any]]) -> None:
        """Loads a fetched chunk into cache and manages LRU/distance eviction."""
        self.fetch_history.append((start_frame, len(frames_dict)))
        for fi, fobj in frames_dict.items():
            self.cache[fi] = fobj

        # Prune if cache exceeds maxCachedFrames
        if len(self.cache) > self.max_cached:
            sorted_keys = sorted(self.cache.keys())
            excess = len(self.cache) - self.max_cached
            # Evict frames furthest from start_frame
            for k in sorted_keys[:excess]:
                del self.cache[k]

    def needs_prefetch(self, frame_idx: int) -> bool:
        """Determines if the playhead is within prefetchThreshold of the current cached bounds."""
        if not self.cache:
            return True
        cached_keys = sorted(self.cache.keys())
        max_cached_f = cached_keys[-1]
        remaining = max_cached_f - frame_idx
        return remaining <= self.prefetch_threshold

    def get_nearest_frame_obj(self, frame_idx: int) -> Dict[str, Any]:
        """
        Unconditional nearest-frame search with ±15 tolerance delta across all frames up to 150,110.
        Eliminates the legacy `if (frameIdx < 500)` cap.
        """
        if not self.cache:
            return {"players": [], "ball": None, "clock": {}}

        if frame_idx in self.cache:
            return self.cache[frame_idx]

        # Search delta from 1 to 15
        for delta in range(1, 16):
            if (frame_idx + delta) in self.cache:
                return self.cache[frame_idx + delta]
            if (frame_idx - delta) >= 0 and (frame_idx - delta) in self.cache:
                return self.cache[frame_idx - delta]

        return {"players": [], "ball": None, "clock": {}}


# -----------------------------------------------------------------------------
# 4. DATABASE INITIALIZATION & INGESTION HELPERS
# -----------------------------------------------------------------------------

def init_tracking_db(db_path: str) -> sqlite3.Connection:
    """Initializes SQLite database with WAL mode and the exact frames table schema."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS frames (
            frame_idx INTEGER PRIMARY KEY,
            players_json TEXT NOT NULL,
            ball_json TEXT,
            clock_json TEXT,
            lines_json TEXT
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_frames_frame_idx ON frames(frame_idx);")
    conn.commit()
    return conn


def populate_db_with_frames(conn: sqlite3.Connection, start_frame: int = 0, count: int = 500) -> None:
    """Populates SQLite database with synthetic match tracking frames matching production contracts."""
    cursor = conn.cursor()
    batch_rows = []

    for fi in range(start_frame, start_frame + count):
        lineup = get_active_lineup_for_frame(fi)
        clk = format_match_clock(fi)

        # 11 Barca players
        barca_players = []
        for idx, p in enumerate(lineup):
            barca_players.append({
                "id": p["jersey"],
                "team": 0,
                "role": p.get("role", "player"),
                "bbox": [p["u"] - 15.0, p["v"] - 50.0, 30.0, 50.0],
                "u": p["u"],
                "v": p["v"],
                "x": p["x"],
                "y": p["y"],
                "jersey": p["jersey"],
                "number": str(p["jersey"]),
                "player_name": p["name"],
                "label": f"#{p['jersey']} {p['short']}",
                "full_label": f"ID:{p['jersey']} {p['name']}",
                "slot": p["slot"],
                "speed": 12.5,
            })

        # 11 Real Madrid players (strictly anonymous)
        rma_players = []
        for r_id in range(1, 12):
            rma_players.append({
                "id": 100 + r_id,
                "team": 1,
                "role": "goalkeeper" if r_id == 1 else "player",
                "bbox": [900.0 + r_id * 30.0, 400.0 + r_id * 20.0, 28.0, 48.0],
                "u": 915.0 + r_id * 30.0,
                "v": 424.0 + r_id * 20.0,
                "x": 60.0 + r_id * 2.0,
                "y": 20.0 + r_id * 2.5,
                "jersey": r_id,
                "number": str(r_id),
                "player_name": "",  # Strictly empty string
                "label": f"#{r_id}",
                "full_label": "Real Madrid",
                "slot": "RMA",
                "speed": 11.0,
            })

        all_players = barca_players + rma_players
        ball = {"x": 52.5, "y": 34.0, "u": 960.0, "v": 540.0, "w": 8.0, "h": 8.0}
        lines = {
            "def_line": [[25.0, 15.0], [25.0, 55.0]],
            "mid_line": [[48.0, 15.0], [48.0, 55.0]],
            "att_line": [[72.0, 15.0], [72.0, 55.0]],
            "gap_poly": [[25.0, 15.0], [48.0, 15.0], [48.0, 55.0], [25.0, 55.0]],
            "def_mid_gap_m": 23.0,
            "mid_att_gap_m": 24.0,
            "exposed": False,
        }

        batch_rows.append((
            fi,
            json.dumps(all_players, ensure_ascii=False),
            json.dumps(ball),
            json.dumps(clk),
            json.dumps(lines),
        ))

        # Commit every 500 frames (F2.7)
        if len(batch_rows) >= 500:
            cursor.executemany(
                "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?)",
                batch_rows,
            )
            conn.commit()
            batch_rows.clear()

    if batch_rows:
        cursor.executemany(
            "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?)",
            batch_rows,
        )
        conn.commit()


# -----------------------------------------------------------------------------
# 5. PYTEST FIXTURES
# -----------------------------------------------------------------------------

@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Returns the workspace project root directory."""
    return Path(__file__).resolve().parent.parent


@pytest.fixture
def temp_db_path():
    """Provides a fresh temporary SQLite database path, automatically cleaned up after test."""
    temp_dir = tempfile.mkdtemp()
    db_file = os.path.join(temp_dir, "test_barca_100m.db")
    yield db_file
    try:
        if os.path.exists(db_file):
            os.remove(db_file)
        wal_file = db_file + "-wal"
        shm_file = db_file + "-shm"
        if os.path.exists(wal_file):
            os.remove(wal_file)
        if os.path.exists(shm_file):
            os.remove(shm_file)
        os.rmdir(temp_dir)
    except Exception:
        pass


@pytest.fixture
def populated_temp_db(temp_db_path):
    """Provides a populated SQLite database containing 500 frames of verified data."""
    conn = init_tracking_db(temp_db_path)
    populate_db_with_frames(conn, start_frame=0, count=500)
    conn.close()
    return temp_db_path


@pytest.fixture
def client_buffer_sim():
    """Provides a fresh instance of FrameBufferSimulator with standard 400/120/3000 settings."""
    return FrameBufferSimulator(chunk_size=400, prefetch_threshold=120, max_cached=3000)
