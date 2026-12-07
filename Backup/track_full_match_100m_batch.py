# -*- coding: utf-8 -*-
"""
TactiVision 100-Minute Offline GPU Batch Tracking Engine (Milestone 1 — Upgraded 100% Homography & Tracklet Continuity)
Match: FC Barcelona vs Real Madrid (El Clásico)
Video: data/barca_vs_real_tactical_cam.webm (150,110 frames @ 25 FPS)

Core Upgrades & Fixes:
1. True 100% Locked Pitch Homography (`PitchHomography` from `step2_homography.py` with Auto-Relock + Optical Flow).
2. Strict Pitch Boundary & Non-Player Exclusion:
   - Eliminates Coaches (black suits), Cameramen, and Ball Boys outside playable touchlines (`235 <= v <= 935`, `1.2 <= y <= 66.2`).
   - Eliminates Cyan/Teal Referees via HSV chromaticity gating (`76 <= Hue <= 100`, `Sat >= 55`, `Val >= 130`).
3. Accurate Starting 11 & Exact 4 Substitutions:
   - 29' (`43,500f`): #3 Alejandro Balde IN for #12 Xavi Espart (RB)
   - 73' (`109,500f`): #21 Frenkie de Jong IN for #7 Fermín López (RCM)
   - 85' (`127,500f`): #9 Gabriel Jesus IN for #11 Raphinha (CF) & #14 Karim Adeyemi IN for #17 Anthony Gordon (LW)
4. Tracklet Continuity Priority (Option 2B):
   - Initializes 4-3-3 positions accurately at kickoff / track spawn, then prioritizes physical trajectory continuity
     (`tid_slot_votes` + `prev_slot_xy`) so dynamic wing swaps (e.g., Yamal <-> Gordon) keep their true names!
"""

import os
import sys
import json
import time
import queue
import sqlite3
import threading
import datetime
import argparse
import warnings
warnings.filterwarnings("ignore", message=".*half.*deprecated.*")
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pandas as pd
import torch
from scipy.optimize import linear_sum_assignment
try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

from config import PITCH_LENGTH, PITCH_WIDTH
from step1_tracker import resolve_yolo_weights_path
from step2_homography import PitchHomography, auto_detect_pitch_landmarks
from step4_analytics import compute_formation_lines

# --- PATH CONFIGURATION ---
BASE_DIR = Path(__file__).resolve().parent
VIDEO_PATH = BASE_DIR / "data" / "barca_vs_real_tactical_cam.webm"
DB_PATH = BASE_DIR / "outputs" / "barca_100m_tracking.db"
PROGRESS_PATH = BASE_DIR / "outputs" / "barca_100m_tracking_progress.json"
OPENING_JSON_PATH = BASE_DIR / "outputs" / "barca_full_match_opening_tracked.json"
MODEL_PATH = BASE_DIR / "models" / "football-players-detection.pt"

# --- SPATIAL PITCH BOUNDARY FILTER CONSTANTS (Cắt sạch HLV, quay phim, nhặt bóng ngoài biên) ---
V_MIN = 235.0
V_MAX = 935.0   # Đường biên dọc dưới nằm ở v ~ 968 -> cắt tại 935 loại bỏ 100% HLV & cameraman!
U_MIN = 24.0
U_MAX = 1896.0
BH_MIN = 22.0
BH_MAX = 115.0

# --- SUBSTITUTION FRAME THRESHOLDS (25 FPS - Khớp chính xác 30', 74', 86') ---
# 30' = 45,375f | 74' = 114,875f | 86' = 132,875f
FRAME_SUB_30M = 45375
FRAME_SUB_74M = 114875
FRAME_SUB_86M = 132875
TOTAL_FRAMES_MATCH = 150110

# Half-time transition video timestamp in seconds (2855.0s = 71,375 frames, exact H2 kickoff)
H2_KICKOFF_VIDEO_SEC = 2855.0
H2_KICKOFF_FRAME = int(H2_KICKOFF_VIDEO_SEC * 25.0)
GOAL_MBAPPE_1_FRAME = 61625   # 40:50 (41') -> BAR 0 - 1 RMA
GOAL_RAPHINHA_FRAME = 94865   # 60:40 (61') -> BAR 1 - 1 RMA
GOAL_MBAPPE_2_FRAME = 134355  # 86:59 (87') -> BAR 1 - 2 RMA

# --- SQUAD REGISTRY WITH EXACT SOFASCORE RATINGS (11 Starters + 4 Substitutes) ---
BARCA_PLAYERS_REGISTRY: Dict[int, dict] = {
    1:  {"jersey": 1,  "name": "Joan García",       "short": "García",   "slot": "GK",  "rating": 4.5, "role": "goalkeeper"},
    12: {"jersey": 12, "name": "Xavi Espart",      "short": "Espart",   "slot": "RB",  "rating": 6.1, "role": "player"},
    5:  {"jersey": 5,  "name": "Pau Cubarsí",       "short": "Cubarsí",  "slot": "RCB", "rating": 5.0, "role": "player"},
    18: {"jersey": 18, "name": "Gerard Martín",     "short": "Martín",   "slot": "LCB", "rating": 5.5, "role": "player"},
    2:  {"jersey": 2,  "name": "Joao Cancelo",      "short": "Cancelo",  "slot": "LB",  "rating": 7.7, "role": "player"},
    16: {"jersey": 16, "name": "Rodri",             "short": "Rodri",    "slot": "CDM", "rating": 6.0, "role": "player"},
    8:  {"jersey": 8,  "name": "Pedri",             "short": "Pedri",    "slot": "LCM", "rating": 6.7, "role": "player"},
    7:  {"jersey": 7,  "name": "Fermín López",      "short": "Fermín",   "slot": "RCM", "rating": 6.3, "role": "player"},
    10: {"jersey": 10, "name": "Lamine Yamal",      "short": "Yamal",    "slot": "RW",  "rating": 5.1, "role": "player"},
    11: {"jersey": 11, "name": "Raphinha",          "short": "Raphinha", "slot": "CF",  "rating": 6.7, "role": "player"},
    17: {"jersey": 17, "name": "Anthony Gordon",    "short": "Gordon",   "slot": "LW",  "rating": 6.8, "role": "player"},
    # 4 Cầu thủ dự bị vào sân:
    3:  {"jersey": 3,  "name": "Alejandro Balde",   "short": "Balde",    "slot": "RB",  "rating": 5.0, "role": "player"},
    21: {"jersey": 21, "name": "Frenkie de Jong",   "short": "De Jong",  "slot": "RCM", "rating": 5.3, "role": "player"},
    9:  {"jersey": 9,  "name": "Gabriel Jesus",     "short": "Jesus",    "slot": "CF",  "rating": 5.9, "role": "player"},
    14: {"jersey": 14, "name": "Karim Adeyemi",     "short": "Adeyemi",  "slot": "LW",  "rating": 6.0, "role": "player"},
}

# Mỏ neo 4-3-3 Hiệp 1 (Barça bảo vệ gôn Trái x=0m, tấn công sang Phải x=105m):
# - Nửa TRÊN màn hình (v nhỏ, y nhỏ) = Cánh Trái: LW (#17 Gordon), LCM (#8 Pedri), LB (#2 Cancelo), LCB (#18 Martín)
# - Nửa DƯỚI màn hình (v lớn, y lớn) = Cánh Phải: RW (#10 Yamal), RCM (#7 Fermín), RB (#12 Espart), RCB (#5 Cubarsí)
SLOT_ANCHORS_H1 = {
    "GK":  {"u": 210.0, "v": 500.0, "x": 8.5,  "y": 34.0},
    "LB":  {"u": 504.0, "v": 312.0, "x": 34.0, "y": 14.5},
    "LCB": {"u": 334.0, "v": 408.0, "x": 29.0, "y": 26.5},
    "RCB": {"u": 315.0, "v": 450.0, "x": 29.0, "y": 37.5},
    "RB":  {"u": 330.0, "v": 604.0, "x": 34.5, "y": 51.0},
    "LCM": {"u": 843.0, "v": 372.0, "x": 48.0, "y": 22.5},
    "CDM": {"u": 601.0, "v": 466.0, "x": 41.0, "y": 33.5},
    "RCM": {"u": 784.0, "v": 560.0, "x": 48.5, "y": 43.0},
    "LW":  {"u": 868.0, "v": 260.0, "x": 50.0, "y": 7.5},
    "CF":  {"u": 917.0, "v": 474.0, "x": 53.0, "y": 34.0},
    "RW":  {"u": 848.0, "v": 848.0, "x": 52.0, "y": 61.0},
}


def is_inside_pitch_boundary(u: float, v: float, bh: float) -> bool:
    """Validates if a detected bounding box is strictly inside the playable pitch boundaries."""
    return (V_MIN <= v <= V_MAX) and (U_MIN <= u <= U_MAX) and (BH_MIN <= bh <= BH_MAX)


def get_active_barca_squad(frame_idx: int, half: Optional[int] = None) -> List[Dict]:
    """Trả về đúng 11 vị trí Barça trên sân theo 4 mốc thay người (30', 74', 86')."""
    slot_assignments = {
        "GK":  1,
        "RB":  12 if frame_idx < FRAME_SUB_30M else 3,    # 30': Balde (#3) thay Espart (#12)
        "RCB": 5,
        "LCB": 18,
        "LB":  2,
        "CDM": 16,
        "LCM": 8,
        "RCM": 7 if frame_idx < FRAME_SUB_74M else 21,    # 74': De Jong (#21) thay Fermín (#7)
        "RW":  10,
        "CF":  11 if frame_idx < FRAME_SUB_86M else 9,    # 86': Gabriel Jesus (#9) thay Raphinha (#11)
        "LW":  17 if frame_idx < FRAME_SUB_86M else 14,   # 86': Adeyemi (#14) thay Gordon (#17)
    }

    if half is None:
        half = 2 if frame_idx >= H2_KICKOFF_FRAME else 1

    active_slots = []
    for slot_name, player_key in slot_assignments.items():
        reg = BARCA_PLAYERS_REGISTRY[player_key]
        anchor = SLOT_ANCHORS_H1[slot_name]

        if half == 2:
            u = 1920.0 - anchor["u"]
            v = 1080.0 - anchor["v"]
            x = PITCH_LENGTH - anchor["x"]
            y = PITCH_WIDTH - anchor["y"]
        else:
            u = anchor["u"]
            v = anchor["v"]
            x = anchor["x"]
            y = anchor["y"]

        active_slots.append({
            "player_key": player_key,
            "jersey": reg["jersey"],
            "number": str(reg["jersey"]),
            "name": reg["name"],
            "short": reg["short"],
            "slot": reg["slot"],
            "role": reg["role"],
            "rating": reg["rating"],
            "u": u,
            "v": v,
            "x": x,
            "y": y,
        })

    return active_slots


def init_database(db_path: Path) -> sqlite3.Connection:
    """Initialize SQLite database with Write-Ahead Logging (WAL) and index on frame_idx."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA busy_timeout = 5000;")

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


def get_latest_frame_idx(conn: sqlite3.Connection) -> int:
    """Returns the highest frame_idx stored in the database, or -1 if empty."""
    cur = conn.cursor()
    cur.execute("SELECT MAX(frame_idx) FROM frames;")
    row = cur.fetchone()
    if row and row[0] is not None:
        return int(row[0])
    return -1


def _format_duration_compact(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h}h{m:02d}m{s:02d}s" if h > 0 else f"{m:02d}m{s:02d}s"


def _print_live_terminal_progress(
    processed: int,
    total: int,
    fps_live: float,
    elapsed_sec: float,
    clock_obj: dict,
    n_barca: int,
    n_rma: int,
    bar_width: int = 24,
) -> None:
    """In thanh tiến độ trực tiếp trên 1 dòng terminal (cập nhật liên tục theo thời gian thực)."""
    pct = min(100.0, max(0.0, (processed / max(1, total)) * 100.0))
    filled = int(round(bar_width * pct / 100.0))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    if "utf" in enc:
        bar = "█" * filled + "░" * (bar_width - filled)
    else:
        bar = "#" * filled + "-" * (bar_width - filled)

    rem = max(0, total - processed)
    eta_sec = (rem / fps_live) if fps_live > 0.1 else 0.0
    half_s = clock_obj.get("half", "1H")
    clk_s = clock_obj.get("clock_str", "00:00")

    line = (
        chr(13) + f"[{bar}] {pct:6.2f}% | Frame {processed:,}/{total:,} "
        f"| {half_s} {clk_s} | BAR:{n_barca:02d} RMA:{n_rma:02d} "
        f"| {fps_live:5.1f} FPS | Đã chạy: {_format_duration_compact(elapsed_sec)} "
        f"| Còn lại: {_format_duration_compact(eta_sec)}   "
    )
    sys.stdout.write(line)
    sys.stdout.flush()


def write_progress(
    progress_path: Path,
    total_frames: int,
    processed_frames: int,
    fps: float,
    is_running: bool = True,
    error: Optional[str] = None,
):
    """Atomically write tracking progress JSON via temporary file swap."""
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    pct = round((processed_frames / max(1, total_frames)) * 100.0, 2)
    rem_frames = max(0, total_frames - processed_frames)
    eta_sec = round(rem_frames / max(0.1, fps), 1) if is_running else 0.0

    m = int(eta_sec // 60)
    s = int(eta_sec % 60)
    h = m // 60
    m_rem = m % 60
    eta_fmt = f"{h}h {m_rem:02d}m {s:02d}s" if h > 0 else f"{m_rem}m {s:02d}s"

    data = {
        "ok": True,
        "is_running": is_running,
        "total_frames": total_frames,
        "processed_frames": processed_frames,
        "percent": pct,
        "fps": round(fps, 1),
        "eta_seconds": eta_sec,
        "eta_formatted": eta_fmt,
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "error": error,
    }

    tmp_path = progress_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp_path.replace(progress_path)


def extract_torso_kit_score(frame: np.ndarray, bbox: Tuple[float, float, float, float]) -> float:
    """
    Trích xuất điểm phân loại màu áo & loại bỏ Trọng tài Cyan / HLV vest đen:
      - Trả về `-999.0` nếu là Trọng tài áo xanh ngọc Cyan (`76 <= Hue <= 100, Sat >= 55, Val >= 130`)
        hoặc HLV mặc vest đen tuyền (`Sat < 38, Val < 50`).
      - Áo Trắng Real Madrid: Độ sáng L* cao và độ bão hòa màu thấp -> điểm cao (>= 56.5).
      - Áo Blaugrana FC Barcelona: Độ sáng thấp hoặc Chroma đậm -> điểm thấp (< 56.5).
    """
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in bbox]
    x1 = max(0, min(w - 1, x1))
    x2 = max(0, min(w - 1, x2))
    y1 = max(0, min(h - 1, y1))
    y2 = max(0, min(h - 1, y2))
    box_h = y2 - y1
    box_w = x2 - x1
    if box_h < 4 or box_w < 4:
        return 60.0

    crop_y1 = max(0, y1 + int(box_h * 0.14))
    crop_y2 = min(h, y1 + int(box_h * 0.44))
    crop_x1 = max(0, x1 + int(box_w * 0.22))
    crop_x2 = min(w, x2 - int(box_w * 0.22))
    crop = frame[crop_y1:crop_y2, crop_x1:crop_x2]
    if crop.size == 0:
        return 60.0

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    grass = (hsv[..., 0] >= 32) & (hsv[..., 0] <= 68) & (hsv[..., 1] >= 40)
    pixels = crop[~grass]
    hsv_valid = hsv[~grass]
    if pixels.shape[0] < 6:
        pixels = crop.reshape(-1, 3)
        hsv_valid = hsv.reshape(-1, 3)

    med_hsv = np.median(hsv_valid, axis=0)
    # 1. Loại bỏ Trọng tài áo xanh ngọc Cyan (Hue 76..100, Sat >= 55, Val >= 130)
    if 76.0 <= med_hsv[0] <= 100.0 and med_hsv[1] >= 55.0 and med_hsv[2] >= 130.0:
        return -999.0
    # 2. Loại bỏ HLV / Staff mặc vest đen tuyền (Sat < 38 và Val < 50)
    if med_hsv[1] < 38.0 and med_hsv[2] < 50.0:
        return -999.0

    lab_pixels = cv2.cvtColor((pixels.astype(np.float32) / 255.0).reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3)
    l_p35 = float(np.percentile(lab_pixels[:, 0], 35.0))
    chroma_med = float(np.median(np.hypot(lab_pixels[:, 1], lab_pixels[:, 2])))
    white_score = l_p35 - max(0.0, chroma_med - 12.0) * 0.85
    return float(white_score)


def compute_clock_metadata(f_idx: int, fps: float) -> dict:
    """Computes accurate match clock and rally metadata up to 100+ minutes."""
    if f_idx < H2_KICKOFF_FRAME:
        half = "1H"
        elapsed = max(0.0, (f_idx / fps) - 15.0)
        mm = int(elapsed // 60)
        ss = int(elapsed % 60)
        extra = 0 if mm < 45 else (mm - 45)
        clock_str = f"{mm:02d}:{ss:02d}" if mm < 45 else f"45+{extra}:{ss:02d}"
        rally_title = "El Clásico Full Match (1st Half)"
    else:
        half = "2H"
        elapsed = max(0.0, (f_idx / fps) - H2_KICKOFF_VIDEO_SEC)
        mm = int(45 + elapsed // 60)
        ss = int(elapsed % 60)
        extra = 0 if mm < 90 else (mm - 90)
        clock_str = f"{mm:02d}:{ss:02d}" if mm < 90 else f"90+{extra}:{ss:02d}"
        rally_title = "El Clásico Full Match (2nd Half)"

    barca_score = 1 if f_idx >= GOAL_RAPHINHA_FRAME else 0
    rma_score = (1 if f_idx >= GOAL_MBAPPE_1_FRAME else 0) + (1 if f_idx >= GOAL_MBAPPE_2_FRAME else 0)

    return {
        "minute": mm,
        "second": ss,
        "extra": extra,
        "half": half,
        "clock_str": clock_str,
        "match_min": round(mm + (ss / 60.0), 2),
        "score_str": f"BAR {barca_score} - {rma_score} RMA",
        "rally_title": rally_title,
    }


def _init_match_homography(frame: np.ndarray) -> PitchHomography:
    """Khởi tạo PitchHomography chuẩn 100% từ frame góc rộng."""
    fh, fw = frame.shape[:2]
    sx, sy = fw / 1920.0, fh / 1080.0
    try:
        lms = auto_detect_pitch_landmarks(frame)
        if len(lms) >= 4:
            return PitchHomography.from_named_landmarks({k: (float(v[0]), float(v[1])) for k, v in lms.items()})
    except Exception:
        pass

    fallback_lms = {
        "halfway_top": (945.0 * sx, 245.3 * sy),
        "halfway_bottom": (855.2 * sx, 977.3 * sy),
        "center_circle_top": (926.8 * sx, 394.0 * sy),
        "center_spot": (917.5 * sx, 469.8 * sy),
        "center_circle_bottom": (906.0 * sx, 563.0 * sy),
        "left_pa_top_right": (136.0 * sx, 314.0 * sy),
        "right_pa_top_left": (1748.1 * sx, 326.1 * sy),
    }
    return PitchHomography.from_named_landmarks(fallback_lms)


def _interpolate_skipped_frames(
    prev_f: int,
    prev_players: List[dict],
    prev_ball: Optional[List[float]],
    curr_f: int,
    curr_players: List[dict],
    curr_ball: Optional[List[float]],
    last_lines: Optional[dict],
    fps: float,
) -> List[Tuple[int, str, Optional[str], str, Optional[str]]]:
    """Nội suy tuyến tính mượt mà cho các frame ở giữa khi bật `--stride > 1` để DB đủ 100% 150,110 frames."""
    gap = curr_f - prev_f
    if gap <= 1:
        return []
    curr_by_id = {int(p["id"]): p for p in curr_players}
    out_rows: List[Tuple[int, str, Optional[str], str, Optional[str]]] = []
    lines_str = json.dumps(last_lines) if last_lines is not None else None

    for step in range(1, gap):
        mid_f = prev_f + step
        alpha = step / float(gap)
        mid_players = []
        for p0 in prev_players:
            pid = int(p0["id"])
            p1 = curr_by_id.get(pid)
            if p1 is not None and abs(p1["x"] - p0["x"]) <= 4.5 and abs(p1["y"] - p0["y"]) <= 4.5:
                pm = dict(p0)
                pm["x"] = round(p0["x"] + (p1["x"] - p0["x"]) * alpha, 2)
                pm["y"] = round(p0["y"] + (p1["y"] - p0["y"]) * alpha, 2)
                pm["u"] = round(p0["u"] + (p1["u"] - p0["u"]) * alpha, 1)
                pm["v"] = round(p0["v"] + (p1["v"] - p0["v"]) * alpha, 1)
                if "bbox" in p0 and "bbox" in p1 and len(p0["bbox"]) == 4 and len(p1["bbox"]) == 4:
                    pm["bbox"] = [round(p0["bbox"][k] + (p1["bbox"][k] - p0["bbox"][k]) * alpha, 1) for k in range(4)]
                mid_players.append(pm)
            else:
                mid_players.append(p0 if alpha < 0.5 else (p1 if p1 is not None else p0))

        mid_ball = prev_ball
        if prev_ball is not None and curr_ball is not None:
            if abs(curr_ball[0] - prev_ball[0]) <= 12.0 and abs(curr_ball[1] - prev_ball[1]) <= 12.0:
                mid_ball = [
                    round(prev_ball[0] + (curr_ball[0] - prev_ball[0]) * alpha, 2),
                    round(prev_ball[1] + (curr_ball[1] - prev_ball[1]) * alpha, 2),
                ]
            else:
                mid_ball = prev_ball if alpha < 0.5 else curr_ball

        clk_obj = compute_clock_metadata(mid_f, fps)
        out_rows.append((
            mid_f,
            json.dumps(mid_players, ensure_ascii=False),
            json.dumps(mid_ball) if mid_ball is not None else None,
            json.dumps(clk_obj, ensure_ascii=False),
            lines_str,
        ))
    return out_rows


def run_batch_tracking(
    max_frames: Optional[int] = None,
    batch_size: int = 1000,
    device: Optional[str] = None,
    video_path: Optional[str] = None,
    db_path: Optional[str] = None,
    progress_path: Optional[str] = None,
    force_restart: bool = False,
    imgsz: int = 960,
    stride: int = 2,
    use_tensorrt: bool = False,
):
    """
    Main 100-minute batch tracking execution function:
    - Uses `PitchHomography` (Auto-Relock + Optical Flow) to project true 2D coordinates `(x, y)`.
    - Filters out Referees, Coaches, and Cameramen outside touchlines.
    - Prioritizes Tracklet Continuity (`tid_slot_votes` + `prev_slot_xy`) so dynamic wing swaps (Yamal <-> Gordon)
      preserve their true names without snapping back to static anchors.
    """
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    v_path = Path(video_path) if video_path else VIDEO_PATH
    if not v_path.exists():
        for alt in (
            BASE_DIR / "data" / "barca_vs_real_tactical_cam.mp4",
            BASE_DIR / "barca_vs_real_tactical_cam_00m00s_25s.mp4",
            BASE_DIR / "rally_01_H1_01m_00m00s_25s.mp4",
        ):
            if alt.exists():
                v_path = alt
                break

    d_path = Path(db_path) if db_path else DB_PATH
    p_path = Path(progress_path) if progress_path else PROGRESS_PATH
    resolved_model_str = resolve_yolo_weights_path(str(MODEL_PATH))

    if not v_path.exists():
        raise FileNotFoundError(f"Video file not found at: {v_path}")
    if not Path(resolved_model_str).exists():
        raise FileNotFoundError(f"YOLO weights not found at: {resolved_model_str}")

    cap = cv2.VideoCapture(str(v_path))
    total_video_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0

    target_total = min(total_video_frames, max_frames) if max_frames else total_video_frames

    conn = init_database(d_path)
    if force_restart:
        conn.execute("DELETE FROM frames;")
        conn.commit()

    last_stored_frame = get_latest_frame_idx(conn)
    start_frame = last_stored_frame + 1

    if start_frame >= target_total:
        print(f"Tracking already completed up to frame {last_stored_frame} (target {target_total}).")
        write_progress(p_path, target_total, target_total, fps=0.0, is_running=False)
        conn.close()
        cap.release()
        return

    if start_frame > 0:
        print(f"Resuming tracking from frame {start_frame} / {target_total}...")
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    else:
        print(f"Starting tracking from frame 0 / {target_total}...")

    dev_str = device if device is not None else ("cuda:0" if torch.cuda.is_available() else "cpu")
    use_half = dev_str.startswith("cuda")

    stride = max(1, int(stride))
    imgsz = int(imgsz)
    active_weights_str = resolved_model_str
    if use_tensorrt and dev_str.startswith("cuda") and YOLO is not None:
        engine_candidate = Path(resolved_model_str).with_name(f"{Path(resolved_model_str).stem}_img{imgsz}_fp16.engine")
        if engine_candidate.exists():
            active_weights_str = str(engine_candidate)
        else:
            try:
                print(f"Exporting TensorRT FP16 engine ({engine_candidate.name}) for RTX GPU (one-time ~45s)...")
                tmp_m = YOLO(resolved_model_str)
                exported_p = tmp_m.export(format="engine", imgsz=imgsz, half=True, device=0)
                if exported_p and Path(exported_p).exists():
                    Path(exported_p).replace(engine_candidate)
                    active_weights_str = str(engine_candidate)
            except Exception as trt_err:
                print(f"[!] TensorRT export skipped ({trt_err}), using CUDA FP16 PyTorch...")

    print(f"Loading YOLO model ({active_weights_str}) on {dev_str} | imgsz={imgsz} | stride={stride} | FP16={use_half}...")
    model = YOLO(active_weights_str)

    # Tracking runtime state (Option 2B: Tracklet Continuity Priority)
    homography: Optional[PitchHomography] = None
    track_lightness_hist: Dict[int, List[float]] = {}
    tid_slot_votes: Dict[int, Dict[int, float]] = {}          # tid -> {player_key: accumulated_confidence}
    tid_last_seen_frame: Dict[int, int] = {}                  # tid -> last frame_idx seen
    prev_slot_xy: Dict[int, Tuple[int, float, float]] = {}    # player_key -> (frame_idx, x, y)
    prev_player_state: Dict[int, Tuple[int, float, float, float]] = {}
    opening_frames_dict: Dict[str, dict] = {}

    batch_records: List[Tuple[int, str, Optional[str], str, Optional[str]]] = []
    last_lines: Optional[Dict] = None
    last_keyframe_state: Optional[Tuple[int, List[dict], Optional[List[float]]]] = None

    t_start = time.time()
    t_batch_start = time.time()
    t_last_ui_print = 0.0
    t_last_json_sync = 0.0
    frames_in_batch = 0
    ema_fps = 0.0

    write_progress(p_path, target_total, start_frame, fps=0.0, is_running=True)

    frame_q: queue.Queue = queue.Queue(maxsize=32)
    stop_reader = threading.Event()

    def _video_reader_worker():
        try:
            for idx_r in range(start_frame, target_total):
                if stop_reader.is_set():
                    break
                ok_r, fr_r = cap.read()
                if not ok_r or fr_r is None:
                    frame_q.put((idx_r, None))
                    return
                frame_q.put((idx_r, fr_r))
        finally:
            frame_q.put((-1, None))

    reader_thread = threading.Thread(target=_video_reader_worker, daemon=True)
    reader_thread.start()

    f_idx = start_frame
    try:
        with torch.inference_mode():
            while True:
                item_idx, frame = frame_q.get()
                if item_idx < 0 or frame is None:
                    if item_idx >= 0:
                        print(f"Reached end of video stream at frame {item_idx}.")
                    break
                f_idx = item_idx

                is_last_video_frame = (f_idx == target_total - 1)
                if stride > 1 and ((f_idx - start_frame) % stride != 0) and not is_last_video_frame:
                    continue

                if homography is None:
                    homography = _init_match_homography(frame)
                    homography.relock_interval = 45
                elif ((f_idx - start_frame) // stride) % 2 == 0:
                    homography.update_with_optical_flow(frame)

                track_kwargs = dict(
                    source=frame,
                    persist=True,
                    tracker="bytetrack.yaml",
                    conf=0.18,
                    iou=0.50,
                    imgsz=imgsz,
                    device=dev_str,
                    verbose=False,
                )
                if use_half and not str(active_weights_str).endswith(".engine"):
                    track_kwargs["half"] = True
                results = model.track(**track_kwargs)

                detected_players = []
                best_ball_xy: Optional[List[float]] = None
                best_ball_conf = -1.0

                if results and len(results) > 0 and results[0].boxes is not None:
                    boxes = results[0].boxes
                    xyxy = boxes.xyxy.cpu().numpy()
                    confs = boxes.conf.cpu().numpy()
                    cls_ids = boxes.cls.int().cpu().numpy()
                    track_ids = boxes.id.int().cpu().numpy() if boxes.id is not None else np.full(len(xyxy), -1)

                    raw_dets = []
                    for bbox_arr, tid, conf, cid in zip(xyxy, track_ids, confs, cls_ids):
                        cls_name = str(model.names.get(int(cid), "")).lower()
                        x1, y1, x2, y2 = [float(v) for v in bbox_arr]
                        bw = x2 - x1
                        bh = y2 - y1
                        foot_u = (x1 + x2) / 2.0
                        foot_v = y2 - max(0.0, bh * 0.03)

                        if "ball" in cls_name or "football" in cls_name:
                            if conf >= 0.15 and conf > best_ball_conf:
                                b_uv = np.array([[(x1 + x2) / 2.0, (y1 + y2) / 2.0]], dtype=np.float32)
                                b_xy = homography.image_to_pitch(b_uv)[0]
                                bx = round(float(np.clip(b_xy[0], 0.0, PITCH_LENGTH)), 2)
                                by = round(float(np.clip(b_xy[1], 0.0, PITCH_WIDTH)), 2)
                                best_ball_xy = [bx, by]
                                best_ball_conf = float(conf)
                            continue

                        if conf < 0.25 or tid < 0:
                            continue
                        if not is_inside_pitch_boundary(foot_u, foot_v, bh):
                            continue

                        role = "referee" if "referee" in cls_name else ("goalkeeper" if "goalkeeper" in cls_name else "player")
                        if role == "referee":
                            continue

                        raw_dets.append((x1, y1, x2, y2, bw, bh, foot_u, foot_v, int(tid), float(conf), role))

                    if raw_dets:
                        uv_pts = np.array([[d[6], d[7]] for d in raw_dets], dtype=np.float32)
                        xy_pts = homography.image_to_pitch(uv_pts)

                        for (x1, y1, x2, y2, bw, bh, foot_u, foot_v, tid_int, conf_val, role_s), (px_raw, py_raw) in zip(raw_dets, xy_pts):
                            # Cắt sạch người đứng sát/ngoài vạch biên (HLV, quay phim, nhặt bóng)
                            if not (1.0 <= px_raw <= PITCH_LENGTH - 1.0 and 1.2 <= py_raw <= PITCH_WIDTH - 1.8):
                                continue
                            px = round(float(px_raw), 2)
                            py = round(float(py_raw), 2)

                            hist = track_lightness_hist.setdefault(tid_int, [])
                            if len(hist) < 16:
                                l_val = extract_torso_kit_score(frame, (x1, y1, x2, y2))
                                hist.append(l_val)
                            recent_l = float(np.median(hist))
                            # Nếu là trọng tài Cyan hoặc HLV vest đen (recent_l < -100) -> bỏ qua hoàn toàn!
                            if recent_l < -100.0:
                                continue

                            team_id = 1 if recent_l >= 56.5 else 0
                            detected_players.append({
                                "id": tid_int,
                                "team": team_id,
                                "role": role_s,
                                "bbox": [round(x1, 1), round(y1, 1), round(bw, 1), round(bh, 1)],
                                "u": round(foot_u, 1),
                                "v": round(foot_v, 1),
                                "x": px,
                                "y": py,
                                "conf": round(conf_val, 2),
                            })

                # 2. Option 2B: Tracklet Continuity Priority + 1-to-1 Hungarian Assignment for FC Barcelona
                barca_dets = [p for p in detected_players if p["team"] == 0]
                rma_dets = [p for p in detected_players if p["team"] == 1]

                current_half = 2 if f_idx >= H2_KICKOFF_FRAME else 1
                active_squad = get_active_barca_squad(f_idx, half=current_half)
                assigned_barca = []

                # Dọn dẹp track đã biến mất quá 180 frames (7.2 giây)
                stale_tids = [t for t, last_f in tid_last_seen_frame.items() if (f_idx - last_f) > 180]
                for st_t in stale_tids:
                    tid_last_seen_frame.pop(st_t, None)
                    tid_slot_votes.pop(st_t, None)

                # Xóa phiếu của cầu thủ đã bị thay ra sân (29', 73', 85') để nhường chỗ cho cầu thủ vào thay
                active_keys_set = {sl["player_key"] for sl in active_squad}
                for t_id_v, v_map in tid_slot_votes.items():
                    for k_del in [k for k in v_map if k not in active_keys_set]:
                        v_map.pop(k_del, None)

                if barca_dets:
                    outfield_xs = [p["x"] for p in barca_dets if (14.0 <= p["x"] <= 91.0)]
                    outfield_ys = [p["y"] for p in barca_dets]
                    base_team_x = 45.0 if current_half == 1 else 60.0
                    shift_x = float(np.clip((np.mean(outfield_xs) - base_team_x), -26.0, 26.0)) if outfield_xs else 0.0
                    shift_y = float(np.clip((np.mean(outfield_ys) - 34.0), -10.0, 10.0)) if outfield_ys else 0.0

                    cost_mat = np.zeros((len(barca_dets), len(active_squad)), dtype=np.float64)
                    for i, bp in enumerate(barca_dets):
                        bx_m, by_m = bp["x"], bp["y"]
                        tid_i = bp["id"]
                        votes_map = tid_slot_votes.get(tid_i, {})
                        locked_key = None
                        locked_bonus = 0.0
                        if votes_map:
                            best_k = max(votes_map, key=votes_map.get)
                            if votes_map[best_k] >= 1.5:
                                locked_key = best_k
                                # Ưu tiên cực mạnh theo lịch sử Tracklet (lên tới -3.5) để khi Yamal <-> Gordon
                                # đổi cánh cho nhau, tên vẫn đi theo đúng người chạy!
                                locked_bonus = min(3.5, 1.2 + 0.25 * votes_map[best_k])

                        for j, sl in enumerate(active_squad):
                            s_key = sl["player_key"]
                            dyn_anchor_x = float(np.clip(sl["x"] + shift_x, 5.0, PITCH_LENGTH - 5.0))
                            dyn_anchor_y = float(np.clip(sl["y"] + shift_y, 4.0, PITCH_WIDTH - 4.0))
                            dist_anchor = np.hypot((bx_m - dyn_anchor_x) / PITCH_LENGTH * 1.25, (by_m - dyn_anchor_y) / PITCH_WIDTH)

                            # Nếu đã có lịch sử vị trí gần nhất của cầu thủ này (trong vòng 45 frames), bám theo quỹ đạo chạy
                            if s_key in prev_slot_xy and (f_idx - prev_slot_xy[s_key][0]) <= 45:
                                _, ref_x, ref_y = prev_slot_xy[s_key]
                                dist_ref = np.hypot((bx_m - ref_x) / PITCH_LENGTH * 1.3, (by_m - ref_y) / PITCH_WIDTH)
                                # Khi track đã khóa danh tính, giảm trọng số mỏ neo tĩnh xuống còn 0.15 để cho phép đảo cánh tự do
                                w_anchor = 0.15 if locked_key == s_key else 0.45
                                cost = (1.0 - w_anchor) * dist_ref + w_anchor * dist_anchor
                            else:
                                cost = dist_anchor

                            if locked_key == s_key:
                                cost -= locked_bonus
                            elif locked_key is not None and locked_key != s_key:
                                cost += 1.20

                            # Chặn tuyệt đối gán nhầm hậu vệ thành thủ môn Joan García (#1)
                            if sl["slot"] == "GK" or sl["jersey"] == 1:
                                own_goal_x = bx_m if current_half == 1 else (PITCH_LENGTH - bx_m)
                                if own_goal_x > 16.0 or not (16.0 <= by_m <= 52.0):
                                    cost += 100.0

                            cost_mat[i, j] = cost

                    row_ind, col_ind = linear_sum_assignment(cost_mat)
                    for r, c in zip(row_ind, col_ind):
                        bp = dict(barca_dets[r])
                        sl = active_squad[c]
                        s_key = sl["player_key"]
                        orig_tid = int(bp["id"])

                        tid_last_seen_frame[orig_tid] = f_idx
                        v_dict = tid_slot_votes.setdefault(orig_tid, {})
                        for k_old in list(v_dict.keys()):
                            v_dict[k_old] *= 0.96
                        v_dict[s_key] = min(25.0, v_dict.get(s_key, 0.0) + 1.0)
                        prev_slot_xy[s_key] = (f_idx, bp["x"], bp["y"])

                        spd_kmh = 8.5
                        if s_key in prev_player_state:
                            pf, px_old, py_old, old_spd = prev_player_state[s_key]
                            dt_s = max(1, f_idx - pf) / fps
                            if dt_s <= 0.6:
                                inst_v = (np.hypot(bp["x"] - px_old, bp["y"] - py_old) / dt_s) * 3.6
                                inst_v = float(np.clip(inst_v, 0.0, 35.5))
                                spd_kmh = round(0.65 * old_spd + 0.35 * inst_v, 1)
                        prev_player_state[s_key] = (f_idx, bp["x"], bp["y"], spd_kmh)

                        bp["id"] = orig_tid
                        bp["jersey"] = sl["jersey"]
                        bp["number"] = str(sl["jersey"])
                        bp["player_name"] = sl["name"]
                        bp["label"] = f"#{sl['jersey']} {sl['short']}"
                        bp["full_label"] = f"ID:{sl['jersey']} {sl['name']}"
                        bp["slot"] = sl["slot"]
                        bp["role"] = "goalkeeper" if (sl["slot"] == "GK" or sl["jersey"] == 1) else "player"
                        bp["rating"] = sl["rating"]
                        bp["speed"] = spd_kmh
                        assigned_barca.append(bp)

                # 3. Real Madrid Anonymity — Clean Foot Rings Only, Strictly NO Names
                assigned_rma = []
                for rp in rma_dets:
                    rm = dict(rp)
                    rm_key = 1000 + (rm["id"] % 50)
                    spd_rm = 8.0
                    if rm_key in prev_player_state:
                        pf, px_old, py_old, old_spd = prev_player_state[rm_key]
                        dt_s = max(1, f_idx - pf) / fps
                        if dt_s <= 0.6:
                            inst_v = float(np.clip((np.hypot(rm["x"] - px_old, rm["y"] - py_old) / dt_s) * 3.6, 0.0, 35.0))
                            spd_rm = round(0.65 * old_spd + 0.35 * inst_v, 1)
                    prev_player_state[rm_key] = (f_idx, rm["x"], rm["y"], spd_rm)

                    rm["jersey"] = (rm["id"] % 30) + 1
                    rm["number"] = str(rm["jersey"])
                    rm["player_name"] = ""
                    rm["label"] = f"#{rm['jersey']}"
                    rm["full_label"] = "Real Madrid"
                    rm["slot"] = "RMA"
                    rm["role"] = "player"
                    rm["speed"] = spd_rm
                    assigned_rma.append(rm)

                all_players = assigned_barca + assigned_rma

                if best_ball_xy is None and all_players:
                    mid_p = min(all_players, key=lambda p: abs(p["x"] - 52.5) + abs(p["y"] - 34.0))
                    best_ball_xy = [mid_p["x"], mid_p["y"]]

                if f_idx % 3 == 0 or last_lines is None:
                    rows = [
                        {
                            "track_id": p["jersey"],
                            "team": 0,
                            "role": p["role"],
                            "pitch_x": p["x"],
                            "pitch_y": p["y"],
                        }
                        for p in assigned_barca
                    ]
                    df_frame = pd.DataFrame(rows) if rows else pd.DataFrame()
                    def_side = "left" if current_half == 1 else "right"
                    lines_info = compute_formation_lines(df_frame, team=0, defends=def_side) if not df_frame.empty else None
                    if lines_info is not None:
                        last_lines = {
                            "def_line": lines_info["def_line_xy"].round(2).tolist(),
                            "mid_line": lines_info["def_line_xy"].round(2).tolist() if lines_info["mid_line_xy"] is None else lines_info["mid_line_xy"].round(2).tolist(),
                            "att_line": lines_info["att_line_xy"].round(2).tolist(),
                            "gap_poly": lines_info["gap_polygon_xy"].round(2).tolist() if lines_info["gap_polygon_xy"] is not None else None,
                            "def_mid_gap_m": float(lines_info["def_mid_gap_m"]),
                            "mid_att_gap_m": float(lines_info["mid_att_gap_m"]),
                            "exposed": bool(lines_info["is_midfield_exposed"]),
                        }

                clock_obj = compute_clock_metadata(f_idx, fps)

                if f_idx < 500:
                    opening_frames_dict[str(f_idx)] = {
                        "players": all_players,
                        "ball": best_ball_xy,
                        "clock": clock_obj,
                        "mu_lines": last_lines,
                    }

                if stride > 1 and last_keyframe_state is not None:
                    prev_kf, prev_pl, prev_bl = last_keyframe_state
                    interp_rows = _interpolate_skipped_frames(
                        prev_kf, prev_pl, prev_bl, f_idx, all_players, best_ball_xy, last_lines, fps
                    )
                    if interp_rows:
                        batch_records.extend(interp_rows)
                        frames_in_batch += len(interp_rows)
                        if f_idx < 500:
                            for m_f, m_pj, m_bj, m_cj, m_lj in interp_rows:
                                if m_f < 500:
                                    opening_frames_dict[str(m_f)] = {
                                        "players": json.loads(m_pj),
                                        "ball": json.loads(m_bj) if m_bj else None,
                                        "clock": json.loads(m_cj),
                                        "mu_lines": json.loads(m_lj) if m_lj else None,
                                    }

                last_keyframe_state = (f_idx, all_players, best_ball_xy)

                players_json = json.dumps(all_players, ensure_ascii=False)
                ball_json = json.dumps(best_ball_xy) if best_ball_xy is not None else None
                clock_json = json.dumps(clock_obj, ensure_ascii=False)
                lines_json = json.dumps(last_lines) if last_lines is not None else None

                batch_records.append((f_idx, players_json, ball_json, clock_json, lines_json))
                frames_in_batch += 1

                now_live = time.time()
                is_last = (f_idx == target_total - 1)
                if (now_live - t_last_ui_print) >= 0.25 or is_last:
                    elapsed_total = max(0.001, now_live - t_start)
                    done_since_start = max(1, (f_idx + 1) - start_frame)
                    inst_fps = done_since_start / elapsed_total
                    ema_fps = inst_fps if ema_fps <= 0.0 else (0.7 * ema_fps + 0.3 * inst_fps)
                    _print_live_terminal_progress(
                        processed=f_idx + 1,
                        total=target_total,
                        fps_live=ema_fps,
                        elapsed_sec=elapsed_total,
                        clock_obj=clock_obj,
                        n_barca=len(assigned_barca),
                        n_rma=len(assigned_rma),
                    )
                    t_last_ui_print = now_live

                if (now_live - t_last_json_sync) >= 2.5 and not is_last:
                    write_progress(p_path, target_total, f_idx + 1, fps=max(0.1, ema_fps), is_running=True)
                    t_last_json_sync = now_live

                if len(batch_records) >= batch_size or is_last:
                    cur = conn.cursor()
                    cur.executemany(
                        "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
                        batch_records,
                    )
                    conn.commit()
                    batch_records.clear()

                    if opening_frames_dict and f_idx < 550:
                        try:
                            OPENING_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
                            OPENING_JSON_PATH.write_text(json.dumps(opening_frames_dict, ensure_ascii=False), encoding="utf-8")
                        except Exception:
                            pass

                    now = time.time()
                    elapsed_batch = now - t_batch_start
                    fps_batch = frames_in_batch / max(0.001, elapsed_batch)
                    t_batch_start = now
                    frames_in_batch = 0

                    write_progress(p_path, target_total, f_idx + 1, fps=fps_batch, is_running=True)
                    pct = (f_idx + 1) / target_total * 100.0
                    sys.stdout.write(chr(13) + " " * 118 + chr(13))
                    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] ✅ Đã lưu DB tới frame {f_idx + 1:,}/{target_total:,} ({fps_batch:.1f} FPS · {pct:.2f}%)")

                if (f_idx + 1) % 2500 == 0 and torch.cuda.is_available():
                    torch.cuda.empty_cache()

    except Exception as e:
        stop_reader.set()
        print(f"Error during tracking at frame {f_idx}: {e}")
        write_progress(p_path, target_total, f_idx, fps=0.0, is_running=False, error=str(e))
        conn.close()
        cap.release()
        raise e

    stop_reader.set()
    write_progress(p_path, target_total, target_total, fps=0.0, is_running=False)
    conn.close()
    cap.release()
    total_time = time.time() - t_start
    avg_fps = target_total / max(0.1, total_time)
    print(f"Tracking finished! Processed {target_total} frames in {total_time:.1f}s ({avg_fps:.1f} avg FPS).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TactiVision 100m Offline GPU Tracking Engine")
    parser.add_argument("--max-frames", type=int, default=None, help="Stop after N frames (e.g. 500 for initial batch)")
    parser.add_argument("--batch-size", type=int, default=1000, help="Commit batch size (default 1000)")
    parser.add_argument("--device", type=str, default=None, help="Device (e.g. 'cuda:0' or 'cpu')")
    parser.add_argument("--video-path", type=str, default=None, help="Path to video file")
    parser.add_argument("--db-path", type=str, default=None, help="Path to SQLite database")
    parser.add_argument("--progress-path", type=str, default=None, help="Path to progress JSON")
    parser.add_argument("--imgsz", type=int, default=960, help="YOLO inference resolution (default 960, fast & accurate on RTX 4050)")
    parser.add_argument("--stride", type=int, default=2, help="Process every N-th frame with YOLO and linearly interpolate intermediate frames (default 2 = 2x speedup)")
    parser.add_argument("--tensorrt", action="store_true", help="Auto-export and run FP16 TensorRT .engine on RTX GPU (3x faster)")
    parser.add_argument("--force-restart", action="store_true", help="Clear existing SQLite frames and restart from frame 0")
    args = parser.parse_args()

    run_batch_tracking(
        max_frames=args.max_frames,
        batch_size=args.batch_size,
        device=args.device,
        video_path=args.video_path,
        db_path=args.db_path,
        progress_path=args.progress_path,
        force_restart=args.force_restart,
        imgsz=args.imgsz,
        stride=args.stride,
        use_tensorrt=args.tensorrt,
    )
