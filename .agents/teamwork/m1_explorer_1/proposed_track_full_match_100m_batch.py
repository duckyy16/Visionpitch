# -*- coding: utf-8 -*-
"""
TactiVision 100-Minute Offline GPU Batch Tracking Engine (Milestone 1)
Match: FC Barcelona vs Real Madrid (El Clásico)
Video: data/barca_vs_real_tactical_cam.webm (150,110 frames @ 25 FPS)

Key Components:
1. SQLite WAL persistent storage (outputs/barca_100m_tracking.db).
2. CUDA FP16 YOLOv11 + ByteTrack inference loop with periodic VRAM cache clearing.
3. Spatial pitch boundary gating (245 <= v <= 960, 20 <= u <= 1900, 26 <= bh <= 115).
4. CIELAB color classification: Real Madrid (white, L* >= 155) vs Barca (Blaugrana, L* < 155).
5. Strict 1-to-1 Hungarian bipartite matching (scipy.optimize.linear_sum_assignment) guaranteeing zero duplicates.
6. Dynamic substitution timeline (Starting 11 -> 55' Kounde -> 68' Olmo, Ferran -> 75' Lewandowski -> 82' Gavi).
7. Anonymous Real Madrid bounding boxes (strictly NO player names or text).
8. Goalkeeper Joan Garcia (#1) configuration (rating 4.5, 4 saves, 28/34 passes).
9. Batch insert transactions committing every 500 frames into SQLite.
10. Atomic progress reporting to outputs/barca_100m_tracking_progress.json.
11. Automatic resume from max(frame_idx) in SQLite.
"""

import os
import sys
import json
import time
import sqlite3
import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pandas as pd
import torch
from scipy.optimize import linear_sum_assignment
from ultralytics import YOLO

from step4_analytics import compute_formation_lines

# --- PATH DEFINITIONS ---
BASE_DIR = Path(__file__).resolve().parent
VIDEO_PATH = BASE_DIR / "data" / "barca_vs_real_tactical_cam.webm"
DB_PATH = BASE_DIR / "outputs" / "barca_100m_tracking.db"
PROGRESS_PATH = BASE_DIR / "outputs" / "barca_100m_tracking_progress.json"
MODEL_PATH = BASE_DIR / "models" / "football-players-detection.pt"

# --- SPATIAL BOUNDARY FILTER CONSTANTS ---
V_MIN = 245.0
V_MAX = 960.0
U_MIN = 20.0
U_MAX = 1900.0
BH_MIN = 26.0
BH_MAX = 115.0

# --- BATCH COMMIT SETTINGS ---
BATCH_SIZE = 500
CACHE_CLEAR_INTERVAL = 2500

# --- SQUAD TIMELINE DEFINITION ---
def get_active_barca_squad(frame_idx: int) -> List[Dict]:
    """
    Returns the active 11 tactical slots for FC Barcelona based on match minute.
    Timeline:
      0' - 55': Starting 11
      55': #12 Xavi Espart -> #23 Jules Koundé (RB)
      68': #7 Fermín López -> #20 Dani Olmo (RCM)
      68': #17 Anthony Gordon -> #7 Ferran Torres (LW)
      75': #11 Raphinha -> #9 Robert Lewandowski (CF)
      82': #8 Pedri -> #6 Gavi (LCM)
    """
    minute = frame_idx / (25.0 * 60.0)

    # Base Starting 11
    squad_dict = {
        "GK":  {"jersey": 1,  "name": "Joan Garcia",        "short": "Garcia",      "slot": "GK",  "u": 250.0, "v": 540.0, "x": 12.0, "y": 34.0},
        "RB":  {"jersey": 12, "name": "Xavi Espart",       "short": "Espart",      "slot": "RB",  "u": 420.0, "v": 880.0, "x": 26.0, "y": 56.0},
        "RCB": {"jersey": 5,  "name": "Pau Cubarsí",        "short": "Cubarsí",     "slot": "RCB", "u": 380.0, "v": 680.0, "x": 22.0, "y": 42.0},
        "LCB": {"jersey": 18, "name": "Gerard Martín",      "short": "Martín",      "slot": "LCB", "u": 380.0, "v": 400.0, "x": 22.0, "y": 26.0},
        "LB":  {"jersey": 2,  "name": "Joao Cancelo",       "short": "Cancelo",     "slot": "LB",  "u": 420.0, "v": 280.0, "x": 26.0, "y": 12.0},
        "CDM": {"jersey": 16, "name": "Rodri",             "short": "Rodri",       "slot": "CDM", "u": 580.0, "v": 540.0, "x": 40.0, "y": 34.0},
        "RCM": {"jersey": 7,  "name": "Fermin Lopez",       "short": "Fermín",      "slot": "RCM", "u": 720.0, "v": 720.0, "x": 53.0, "y": 46.0},
        "LCM": {"jersey": 8,  "name": "Pedri",              "short": "Pedri",       "slot": "LCM", "u": 720.0, "v": 360.0, "x": 53.0, "y": 22.0},
        "RW":  {"jersey": 10, "name": "Lamine Yamal",      "short": "Yamal",       "slot": "RW",  "u": 880.0, "v": 820.0, "x": 74.0, "y": 56.0},
        "CF":  {"jersey": 11, "name": "Raphinha",          "short": "Raphinha",    "slot": "CF",  "u": 940.0, "v": 540.0, "x": 80.0, "y": 34.0},
        "LW":  {"jersey": 17, "name": "Anthony Gordon",     "short": "Gordon",      "slot": "LW",  "u": 880.0, "v": 280.0, "x": 74.0, "y": 12.0},
    }

    if minute >= 55.0:
        squad_dict["RB"] = {"jersey": 23, "name": "Jules Koundé", "short": "Koundé", "slot": "RB", "u": 420.0, "v": 880.0, "x": 26.0, "y": 56.0}
    if minute >= 68.0:
        squad_dict["RCM"] = {"jersey": 20, "name": "Dani Olmo", "short": "Olmo", "slot": "RCM", "u": 720.0, "v": 720.0, "x": 53.0, "y": 46.0}
        squad_dict["LW"]  = {"jersey": 7,  "name": "Ferran Torres", "short": "Ferran", "slot": "LW", "u": 880.0, "v": 280.0, "x": 74.0, "y": 12.0}
    if minute >= 75.0:
        squad_dict["CF"] = {"jersey": 9, "name": "Robert Lewandowski", "short": "Lewandowski", "slot": "CF", "u": 940.0, "v": 540.0, "x": 80.0, "y": 34.0}
    if minute >= 82.0:
        squad_dict["LCM"] = {"jersey": 6, "name": "Gavi", "short": "Gavi", "slot": "LCM", "u": 720.0, "v": 360.0, "x": 53.0, "y": 22.0}

    return list(squad_dict.values())


def init_database(db_path: Path) -> sqlite3.Connection:
    """Initialize SQLite database with WAL mode and indexed frames table."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -64000;")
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
    """Returns the highest frame_idx stored, or -1 if empty."""
    cur = conn.cursor()
    cur.execute("SELECT MAX(frame_idx) FROM frames;")
    row = cur.fetchone()
    if row and row[0] is not None:
        return int(row[0])
    return -1


def write_progress(
    progress_path: Path,
    total_frames: int,
    processed_frames: int,
    fps: float,
    is_running: bool = True,
    error: Optional[str] = None
):
    """Atomically write tracking progress JSON."""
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


def extract_torso_lightness(frame: np.ndarray, bbox: Tuple[float, float, float, float]) -> float:
    """Extract CIELAB lightness (L*) from player torso, filtering grass pixels."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in bbox]
    x1 = max(0, min(w - 1, x1)); x2 = max(0, min(w - 1, x2))
    y1 = max(0, min(h - 1, y1)); y2 = max(0, min(h - 1, y2))
    box_h = y2 - y1
    box_w = x2 - x1
    if box_h < 4 or box_w < 4:
        return 140.0

    crop_y1 = max(0, y1 + int(box_h * 0.15))
    crop_y2 = min(h, y1 + int(box_h * 0.48))
    crop_x1 = max(0, x1 + int(box_w * 0.24))
    crop_x2 = min(w, x2 - int(box_w * 0.24))
    crop = frame[crop_y1:crop_y2, crop_x1:crop_x2]
    if crop.size == 0:
        return 140.0

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    grass = (hsv[..., 0] >= 30) & (hsv[..., 0] <= 88) & (hsv[..., 1] > 45)
    pixels = crop[~grass]
    if pixels.shape[0] < 8:
        pixels = crop.reshape(-1, 3)

    mean_bgr = np.mean(pixels, axis=0).astype(np.float32).reshape(1, 1, 3)
    lab = cv2.cvtColor(mean_bgr / 255.0, cv2.COLOR_BGR2LAB)[0, 0]
    return float(lab[0])


def run_batch_tracking(
    max_frames: Optional[int] = None,
    batch_size: int = BATCH_SIZE,
    device: Optional[str] = None
):
    """
    Main batch tracking execution function.
    Processes video frames, runs YOLO + ByteTrack FP16, applies Hungarian matching,
    and commits batches of 500 frames into SQLite WAL database.
    """
    if not VIDEO_PATH.exists():
        raise FileNotFoundError(f"Video not found at: {VIDEO_PATH}")
    if not MODEL_PATH.exists():
        raise FileNotFoundError(f"YOLO weights not found at: {MODEL_PATH}")

    cap = cv2.VideoCapture(str(VIDEO_PATH))
    total_video_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1920
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1080

    target_total = min(total_video_frames, max_frames) if max_frames else total_video_frames

    conn = init_database(DB_PATH)
    last_stored_frame = get_latest_frame_idx(conn)
    start_frame = last_stored_frame + 1

    if start_frame >= target_total:
        print(f"Tracking already completed up to frame {last_stored_frame} (target {target_total}).")
        write_progress(PROGRESS_PATH, target_total, target_total, fps=0.0, is_running=False)
        conn.close()
        cap.release()
        return

    if start_frame > 0:
        print(f"Resuming tracking from frame {start_frame} / {target_total}...")
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    else:
        print(f"Starting tracking from frame 0 / {target_total}...")

    # Hardware setup
    if device is None:
        dev_str = "cuda:0" if torch.cuda.is_available() else "cpu"
    else:
        dev_str = device
    use_half = dev_str.startswith("cuda")

    print(f"Loading YOLOv11 on {dev_str} (FP16={use_half})...")
    model = YOLO(str(MODEL_PATH))

    # Tracking state
    track_lightness_hist: Dict[int, List[float]] = {}
    batch_records: List[Tuple[int, str, Optional[str], str, Optional[str]]] = []
    last_lines: Optional[Dict] = None

    t_start = time.time()
    t_batch_start = time.time()
    frames_in_batch = 0

    write_progress(PROGRESS_PATH, target_total, start_frame, fps=0.0, is_running=True)

    try:
        with torch.inference_mode():
            for f_idx in range(start_frame, target_total):
                ret, frame = cap.read()
                if not ret:
                    print(f"Reached end of video stream at frame {f_idx}.")
                    break

                # 1. Ultralytics YOLOv11 + ByteTrack
                results = model.track(
                    source=frame,
                    persist=True,
                    tracker="bytetrack.yaml",
                    conf=0.15,
                    iou=0.50,
                    imgsz=1280,
                    device=dev_str,
                    half=use_half,
                    verbose=False,
                )

                detected_players = []
                best_ball = None

                if results and len(results) > 0 and results[0].boxes is not None:
                    boxes = results[0].boxes
                    xyxy = boxes.xyxy.cpu().numpy()
                    confs = boxes.conf.cpu().numpy()
                    cls_ids = boxes.cls.int().cpu().numpy()
                    track_ids = boxes.id.int().cpu().numpy() if boxes.id is not None else np.full(len(xyxy), -1)

                    for bbox_arr, tid, conf, cid in zip(xyxy, track_ids, confs, cls_ids):
                        cls_name = model.names.get(int(cid), "").lower()
                        x1, y1, x2, y2 = [float(v) for v in bbox_arr]
                        foot_u = (x1 + x2) / 2.0
                        foot_v = y2
                        bw = x2 - x1
                        bh = y2 - y1

                        if "ball" in cls_name:
                            if conf >= 0.15 and (best_ball is None or conf > best_ball["conf"]):
                                bx = float(np.clip((foot_u / w) * 105.0, 0.0, 105.0))
                                by = float(np.clip((foot_v / h) * 68.0, 0.0, 68.0))
                                best_ball = {
                                    "bbox": [round(x1, 1), round(y1, 1), round(bw, 1), round(bh, 1)],
                                    "u": round(foot_u, 1),
                                    "v": round(foot_v, 1),
                                    "x": round(bx, 2),
                                    "y": round(by, 2),
                                    "conf": round(float(conf), 2),
                                }
                            continue

                        # Person / Goalkeeper / Referee
                        if conf < 0.25 or tid < 0:
                            continue

                        # Spatial Pitch Boundary Filter
                        if not (V_MIN <= foot_v <= V_MAX and U_MIN <= foot_u <= U_MAX and BH_MIN <= bh <= BH_MAX):
                            continue

                        role = "referee" if "referee" in cls_name else ("goalkeeper" if "goalkeeper" in cls_name else "player")
                        if role == "referee":
                            continue

                        # Torso lightness classification
                        l_val = extract_torso_lightness(frame, (x1, y1, x2, y2))
                        track_lightness_hist.setdefault(int(tid), []).append(l_val)
                        recent_l = float(np.mean(track_lightness_hist[int(tid)][-10:]))
                        team_id = 1 if recent_l >= 155.0 else 0

                        norm_x = float(np.clip((foot_u / w) * 105.0, 0.0, 105.0))
                        norm_y = float(np.clip((foot_v / h) * 68.0, 0.0, 68.0))

                        detected_players.append({
                            "id": int(tid),
                            "team": team_id,
                            "role": role,
                            "bbox": [round(x1, 1), round(y1, 1), round(bw, 1), round(bh, 1)],
                            "u": round(foot_u, 1),
                            "v": round(foot_v, 1),
                            "x": round(norm_x, 2),
                            "y": round(norm_y, 2),
                            "conf": round(float(conf), 2),
                        })

                # 2. Strict 1-to-1 Hungarian Bipartite Assignment for Barca
                barca_dets = [p for p in detected_players if p["team"] == 0]
                rma_dets   = [p for p in detected_players if p["team"] == 1]

                active_squad = get_active_barca_squad(f_idx)
                assigned_barca = []

                if barca_dets:
                    cost_mat = np.zeros((len(barca_dets), len(active_squad)), dtype=np.float64)
                    for i, bp in enumerate(barca_dets):
                        b_u = bp["u"] / 1920.0
                        b_v = bp["v"] / 1080.0
                        for j, sl in enumerate(active_squad):
                            s_u = sl["u"] / 1920.0
                            s_v = sl["v"] / 1080.0
                            cost_mat[i, j] = np.hypot((b_u - s_u) * 1.5, b_v - s_v)

                    row_ind, col_ind = linear_sum_assignment(cost_mat)
                    for r, c in zip(row_ind, col_ind):
                        bp = dict(barca_dets[r])
                        sl = active_squad[c]
                        bp["jersey"] = sl["jersey"]
                        bp["number"] = str(sl["jersey"])
                        bp["player_name"] = sl["name"]
                        bp["label"] = f"#{sl['jersey']} {sl['short']}"
                        bp["full_label"] = f"ID:{sl['jersey']} {sl['name']}"
                        bp["slot"] = sl["slot"]
                        assigned_barca.append(bp)

                # 3. Real Madrid Anonymity (strictly NO names or text)
                assigned_rma = []
                for rp in rma_dets:
                    rm = dict(rp)
                    rm["jersey"] = (rm["id"] % 30) + 1
                    rm["number"] = str(rm["jersey"])
                    rm["player_name"] = ""
                    rm["label"] = f"#{rm['jersey']}"
                    rm["full_label"] = "Real Madrid"
                    rm["slot"] = "RMA"
                    assigned_rma.append(rm)

                all_players = assigned_barca + assigned_rma

                # 4. Tactical Formation Lines (every 3 frames)
                if f_idx % 3 == 0 or last_lines is None:
                    rows = []
                    for p in assigned_barca:
                        rows.append({
                            "track_id": p["jersey"],
                            "team": 0,
                            "role": "player" if p["slot"] != "GK" else "goalkeeper",
                            "pitch_x": p["x"],
                            "pitch_y": p["y"],
                        })
                    df_frame = pd.DataFrame(rows)
                    lines_info = compute_formation_lines(df_frame, team=0, defends="left")
                    if lines_info is not None:
                        last_lines = {
                            "def_line": lines_info["def_line_xy"].round(2).tolist(),
                            "mid_line": lines_info["mid_line_xy"].round(2).tolist(),
                            "att_line": lines_info["att_line_xy"].round(2).tolist(),
                            "gap_poly": lines_info["gap_polygon_xy"].round(2).tolist() if lines_info["gap_polygon_xy"] is not None else None,
                            "def_mid_gap_m": float(lines_info["def_mid_gap_m"]),
                            "mid_att_gap_m": float(lines_info["mid_att_gap_m"]),
                            "exposed": bool(lines_info["is_midfield_exposed"]),
                        }

                # 5. Clock Metadata
                sec_total = int(f_idx / fps)
                min_total = sec_total // 60
                sec_rem = sec_total % 60
                half = "1H" if min_total < 48 else "2H"
                extra = 0 if min_total < 45 else (min_total - 45 if half == "1H" else (min_total - 90 if min_total >= 90 else 0))

                clock_obj = {
                    "minute": min_total,
                    "second": sec_rem,
                    "extra": extra,
                    "half": half,
                    "clock_str": f"{min_total:02d}:{sec_rem:02d}",
                    "match_min": round(f_idx / (fps * 60.0), 2),
                    "score_str": "BAR 0 - 0 RMA",
                    "rally_title": "El Clásico Full Match",
                }

                # 6. Append to batch buffer
                players_json = json.dumps(all_players)
                ball_json = json.dumps(best_ball) if best_ball is not None else None
                clock_json = json.dumps(clock_obj)
                lines_json = json.dumps(last_lines) if last_lines is not None else None

                batch_records.append((f_idx, players_json, ball_json, clock_json, lines_json))
                frames_in_batch += 1

                # 7. Commit batch every BATCH_SIZE frames
                is_last = (f_idx == target_total - 1)
                if len(batch_records) >= batch_size or is_last:
                    cur = conn.cursor()
                    cur.executemany(
                        "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
                        batch_records
                    )
                    conn.commit()
                    batch_records.clear()

                    now = time.time()
                    elapsed_batch = now - t_batch_start
                    fps_batch = frames_in_batch / max(0.001, elapsed_batch)
                    t_batch_start = now
                    frames_in_batch = 0

                    write_progress(PROGRESS_PATH, target_total, f_idx + 1, fps=fps_batch, is_running=True)
                    print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Committed up to frame {f_idx + 1}/{target_total} ({fps_batch:.1f} FPS, {(f_idx + 1)/target_total*100:.1f}%)")

                # Periodic VRAM cache clearing to prevent CUDA memory fragmentation
                if (f_idx + 1) % CACHE_CLEAR_INTERVAL == 0 and torch.cuda.is_available():
                    torch.cuda.empty_cache()

    except Exception as e:
        print(f"Error during tracking at frame: {e}")
        write_progress(PROGRESS_PATH, target_total, f_idx, fps=0.0, is_running=False, error=str(e))
        conn.close()
        cap.release()
        raise e

    # Final wrap-up
    write_progress(PROGRESS_PATH, target_total, target_total, fps=0.0, is_running=False)
    conn.close()
    cap.release()
    total_time = time.time() - t_start
    print(f"Tracking finished! Processed {target_total} frames in {total_time:.1f}s ({target_total / max(0.1, total_time):.1f} avg FPS).")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="TactiVision 100m Offline GPU Tracking Engine")
    parser.add_argument("--max-frames", type=int, default=None, help="Stop after N frames (e.g. 500 or 1000 for initial test)")
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE, help="Commit batch size (default 500)")
    parser.add_argument("--device", type=str, default=None, help="Device (cuda:0 or cpu)")
    args = parser.parse_args()

    run_batch_tracking(
        max_frames=args.max_frames,
        batch_size=args.batch_size,
        device=args.device
    )
