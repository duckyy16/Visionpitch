# -*- coding: utf-8 -*-
"""
VisionPitch — TactiVision Insight Edition (Session 1A)
100-Minute Offline GPU Batch Tracking Engine (Windows 11 | Python 3.13 | NVIDIA RTX A2000 8GB CUDA)
Match: FC Barcelona vs Real Madrid (El Clásico)

Upgrades (Session 1A):
1. Model & Resolution Adaptation:
   - `--model` CLI flag defaulting to `models/best_v2.pt` (automatic fallback to `models/football-players-detection.pt`).
   - Zero hardcoded 1920x1080 pixel bounds; all spatial limits and formation anchors scale dynamically from `(frame_w, frame_h)`.
   - `BroadcastSceneFilter` (`step0_broadcast_filter.py`) freezes Homography, BallKalmanTracker, kit classifier, and
     player identity memory during close-ups/replays (`is_replay_cut = True`), and cleanly re-locks Homography when
     the tactical wide view resumes.
   - Persists normalized 3x3 Homography `H` and `H_inv` per frame in SQLite (`homography_json`) for grass projection.
2. In-Play Match Ball Isolation vs. Sideline Spare Balls:
   - Strictly rejects detections outside playable turf (`0.5 <= x <= 104.5`, `0.5 <= y <= 67.5`) OR outside the dynamic
     touchline polygon in pixel space.
   - `BallKalmanTracker` (2D constant-velocity Kalman filter) scores multi-ball candidates by Mahalanobis/Euclidean
     proximity, active velocity consistency, sideline static-ball suppression (> 25 frames within 2.5m of touchlines),
     proximity to active players during transitions, and hard rejection of impossible jumps (> 25m/frame).
   - Coasts predictions for at most 12 video frames (0.48s @ 25 FPS) before outputting `None` (`null`); legacy fallback
     snapping missing balls to the player nearest `(52.5, 34.0)` is completely removed.
3. Adaptive Team & Referee Separation:
   - Excludes YOLO `referee` detections + HSV chromaticity gating (Cyan referees & black-suit coaches).
   - `AdaptiveLabKitClassifier` uses per-track sliding windows and per-window 2-means CIE L*a*b* clustering/thresholding
     that smoothly adapts across sunlight/shadow shifts without freezing after 16 frames.
"""

import argparse
from collections import deque
import datetime
import json
import math
from pathlib import Path
import queue
import sqlite3
import sys
import threading
import time
from typing import Deque, Dict, List, Optional, Tuple
import warnings

warnings.filterwarnings("ignore", message=".*half.*deprecated.*")

import cv2
import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment
import torch

try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

from config import PITCH_LENGTH, PITCH_WIDTH, DETECTION_MODEL_PATH, KEYPOINT_MODEL_PATH, JERSEY_OCR_MODEL_PATH, ROSTER_JSON_PATH
FORBIDDEN_MODEL_NAMES = {"yolo-football-pitch-detection.pt"}
from step0_broadcast_filter import BroadcastSceneFilter
from step1_tracker import resolve_yolo_weights_path
from step2_homography import PitchHomography, auto_detect_pitch_landmarks
from step4_analytics import compute_formation_lines

# --- PATH CONFIGURATION ---
BASE_DIR = Path(__file__).resolve().parent
VIDEO_PATH = BASE_DIR / "data" / "barca_vs_real_tactical_cam.webm"
DB_PATH = BASE_DIR / "outputs" / "barca_100m_tracking.db"
PROGRESS_PATH = BASE_DIR / "outputs" / "barca_100m_tracking_progress.json"
OPENING_JSON_PATH = BASE_DIR / "outputs" / "barca_full_match_opening_tracked.json"
DEFAULT_MODEL_REL = "models/best_v2.pt"
DEFAULT_MODEL_PATH = BASE_DIR / "models" / "best_v2.pt"
FALLBACK_MODEL_PATH = BASE_DIR / "models" / "football-players-detection.pt"

# --- RESOLUTION-INDEPENDENT NORMALIZED SPATIAL RATIOS (Scaled dynamically from frame_w, frame_h) ---
V_MIN_RATIO = 0.2176
V_MAX_RATIO = 0.8657
U_MIN_RATIO = 0.0125
U_MAX_RATIO = 0.9875
BH_MIN_RATIO = 0.0204
BH_MAX_RATIO = 0.1065

# --- IN-PLAY BALL ISOLATION CONSTANTS (Meters & Video Frames @ 25 FPS) ---
BALL_X_MIN = 0.5
BALL_X_MAX = PITCH_LENGTH - 0.5
BALL_Y_MIN = 0.5
BALL_Y_MAX = PITCH_WIDTH - 0.5
BALL_SIDELINE_MARGIN_M = 2.5
BALL_SIDELINE_STATIC_FRAMES = 25
BALL_MAX_JUMP_M_PER_FRAME = 25.0
BALL_MAX_COAST_FRAMES = 12

# --- SUBSTITUTION FRAME THRESHOLDS (25 FPS: 30', 74', 86') ---
FRAME_SUB_30M = 45375
FRAME_SUB_74M = 114875
FRAME_SUB_86M = 132875
TOTAL_FRAMES_MATCH = 150110

H2_KICKOFF_VIDEO_SEC = 2855.0
H2_KICKOFF_FRAME = int(H2_KICKOFF_VIDEO_SEC * 25.0)
GOAL_MBAPPE_1_FRAME = 61625   # 40:50 (41') -> BAR 0 - 1 RMA
GOAL_RAPHINHA_FRAME = 94865   # 60:40 (61') -> BAR 1 - 1 RMA
GOAL_MBAPPE_2_FRAME = 134355  # 86:59 (87') -> BAR 1 - 2 RMA

# --- SQUAD REGISTRY (11 Starters + 4 Substitutes) ---
BARCA_PLAYERS_REGISTRY: Dict[int, dict] = {
    1:  {"jersey": 1,  "name": "Joan García",     "short": "García",   "slot": "GK",  "rating": 4.5, "role": "goalkeeper"},
    12: {"jersey": 12, "name": "Xavi Espart",     "short": "Espart",   "slot": "RB",  "rating": 6.1, "role": "player"},
    5:  {"jersey": 5,  "name": "Pau Cubarsí",     "short": "Cubarsí",  "slot": "RCB", "rating": 5.0, "role": "player"},
    18: {"jersey": 18, "name": "Gerard Martín",   "short": "Martín",   "slot": "LCB", "rating": 5.5, "role": "player"},
    2:  {"jersey": 2,  "name": "Joao Cancelo",    "short": "Cancelo",  "slot": "LB",  "rating": 7.7, "role": "player"},
    16: {"jersey": 16, "name": "Rodri",           "short": "Rodri",    "slot": "CDM", "rating": 6.0, "role": "player"},
    8:  {"jersey": 8,  "name": "Pedri",           "short": "Pedri",    "slot": "LCM", "rating": 6.7, "role": "player"},
    7:  {"jersey": 7,  "name": "Fermín López",    "short": "Fermín",   "slot": "RCM", "rating": 6.3, "role": "player"},
    10: {"jersey": 10, "name": "Lamine Yamal",    "short": "Yamal",    "slot": "RW",  "rating": 5.1, "role": "player"},
    11: {"jersey": 11, "name": "Raphinha",        "short": "Raphinha", "slot": "CF",  "rating": 6.7, "role": "player"},
    17: {"jersey": 17, "name": "Anthony Gordon",  "short": "Gordon",   "slot": "LW",  "rating": 6.8, "role": "player"},
    3:  {"jersey": 3,  "name": "Alejandro Balde", "short": "Balde",    "slot": "RB",  "rating": 5.0, "role": "player"},
    21: {"jersey": 21, "name": "Frenkie de Jong", "short": "De Jong",  "slot": "RCM", "rating": 5.3, "role": "player"},
    9:  {"jersey": 9,  "name": "Gabriel Jesus",   "short": "Jesus",    "slot": "CF",  "rating": 5.9, "role": "player"},
    14: {"jersey": 14, "name": "Karim Adeyemi",   "short": "Adeyemi",  "slot": "LW",  "rating": 6.0, "role": "player"},
}

# 4-3-3 Anchors in 1H (Barça defends Left x=0m, attacks Right x=105m); u_norm/v_norm are resolution-independent [0..1]
SLOT_ANCHORS_H1: Dict[str, Dict[str, float]] = {
    "GK":  {"u_norm": 0.1094, "v_norm": 0.4630, "x": 8.5,  "y": 34.0},
    "LB":  {"u_norm": 0.2625, "v_norm": 0.2889, "x": 34.0, "y": 14.5},
    "LCB": {"u_norm": 0.1740, "v_norm": 0.3778, "x": 29.0, "y": 26.5},
    "RCB": {"u_norm": 0.1641, "v_norm": 0.4167, "x": 29.0, "y": 37.5},
    "RB":  {"u_norm": 0.1719, "v_norm": 0.5593, "x": 34.5, "y": 51.0},
    "LCM": {"u_norm": 0.4391, "v_norm": 0.3444, "x": 48.0, "y": 22.5},
    "CDM": {"u_norm": 0.3130, "v_norm": 0.4315, "x": 41.0, "y": 33.5},
    "RCM": {"u_norm": 0.4083, "v_norm": 0.5185, "x": 48.5, "y": 43.0},
    "LW":  {"u_norm": 0.4521, "v_norm": 0.2407, "x": 50.0, "y": 7.5},
    "CF":  {"u_norm": 0.4776, "v_norm": 0.4389, "x": 53.0, "y": 34.0},
    "RW":  {"u_norm": 0.4417, "v_norm": 0.7852, "x": 52.0, "y": 61.0},
}

# Normalized [0..1] fallback landmark ratios if Frame 0 auto-detection needs bootstrapping
FALLBACK_LANDMARK_RATIOS: Dict[str, Tuple[float, float]] = {
    "halfway_top":          (0.4922, 0.2271),
    "halfway_bottom":       (0.4454, 0.9049),
    "center_circle_top":    (0.4827, 0.3648),
    "center_spot":          (0.4779, 0.4350),
    "center_circle_bottom": (0.4719, 0.5213),
    "left_pa_top_right":    (0.0708, 0.2907),
    "right_pa_top_left":    (0.9105, 0.3019),
}


def resolve_model_path(model_arg: Optional[str]) -> str:
    """
    Resolve --model weights path strictly prioritizing:
      DETECTION_MODEL_PATH (models/best_v2.pt) -> models/best.pt -> models/football-players-detection.pt
    Explicitly rejects forbidden heavy models (yolo-football-pitch-detection.pt) and keypoint weights.
    """
    candidates: List[Path] = []
    if model_arg:
        raw_p = Path(model_arg)
        candidates.append(raw_p)
        if not raw_p.is_absolute():
            candidates.append(BASE_DIR / raw_p)
    candidates.append(DETECTION_MODEL_PATH)
    candidates.append(BASE_DIR / "models" / "best.pt")
    candidates.append(FALLBACK_MODEL_PATH)

    for cand in candidates:
        low_name = cand.name.lower()
        if low_name in FORBIDDEN_MODEL_NAMES or "keypoint" in low_name:
            continue
        if cand.exists() and cand.is_file():
            return str(cand.resolve())

    fallback_resolved = resolve_yolo_weights_path(str(DETECTION_MODEL_PATH))
    if Path(fallback_resolved).exists():
        return fallback_resolved

    raise FileNotFoundError(
        f"YOLO weights not found. Checked: {model_arg or DEFAULT_MODEL_REL}, "
        f"{DETECTION_MODEL_PATH}, {BASE_DIR / 'models' / 'best.pt'}, and {FALLBACK_MODEL_PATH}"
    )


def _print_startup_model_audit(
    detection_weights: str,
    dev_str: str,
    use_half: bool,
    imgsz: int,
    stride: int,
    enable_ocr: bool,
    ocr_ready: bool,
    enable_reid: bool,
    reid_ready: bool,
) -> None:
    """Print a single structured 1-block Startup Model Audit Log for 8GB VRAM routing verification."""
    gpu_label = "CPU"
    if dev_str.startswith("cuda") and torch.cuda.is_available():
        try:
            gpu_label = torch.cuda.get_device_name(0)
        except Exception:
            gpu_label = "CUDA GPU"

    kp_status = "READY (lazy FP16)" if KEYPOINT_MODEL_PATH.exists() else "MISSING (classical line fallback)"
    if not enable_ocr:
        ocr_status = f"DISABLED (--enable-ocr off) | {JERSEY_OCR_MODEL_PATH.name}"
    elif ocr_ready and JERSEY_OCR_MODEL_PATH.exists():
        ocr_status = f"ENABLED (bh>=55px, conf>=0.70) | {JERSEY_OCR_MODEL_PATH}"
    else:
        ocr_status = f"DEGRADED (weights/module unavailable) | {JERSEY_OCR_MODEL_PATH}"

    if not enable_reid:
        reid_status = "DISABLED (--enable-reid off) | facebook/dinov2-small"
    elif reid_ready:
        reid_status = "ENABLED (spawn/post-occlusion, lazy FP16) | facebook/dinov2-small"
    else:
        reid_status = "DEGRADED (module/offline fallback) | facebook/dinov2-small"

    print(
        "\n"
        + "=" * 78 + "\n"
        + " VISIONPITCH — TACTIVISION STARTUP MODEL AUDIT LOG (8GB VRAM ROUTING)\n"
        + "-" * 78 + "\n"
        + f"  [1] Detection        : {detection_weights} (imgsz={imgsz}, stride={stride})\n"
        + f"  [2] Pitch Keypoints  : {KEYPOINT_MODEL_PATH} [{kp_status}]\n"
        + f"  [3] Jersey OCR       : {ocr_status}\n"
        + f"  [4] DINOv2 Re-ID     : {reid_status}\n"
        + f"  [5] Device / FP16    : {dev_str} ({gpu_label}) | FP16={use_half} | ForbiddenGuard=ACTIVE\n"
        + "=" * 78
    )


def compute_spatial_bounds(frame_w: int, frame_h: int) -> Tuple[float, float, float, float, float, float]:
    """Scale spatial pitch/bbox filter bounds dynamically from actual (frame_w, frame_h)."""
    fw = float(max(1, frame_w))
    fh = float(max(1, frame_h))
    return (
        U_MIN_RATIO * fw,
        U_MAX_RATIO * fw,
        V_MIN_RATIO * fh,
        V_MAX_RATIO * fh,
        BH_MIN_RATIO * fh,
        BH_MAX_RATIO * fh,
    )


def is_inside_pitch_boundary(u: float, v: float, bh: float, frame_w: int, frame_h: int) -> bool:
    """Validates if a detected player bounding box is strictly inside dynamically scaled playable bounds."""
    u_min, u_max, v_min, v_max, bh_min, bh_max = compute_spatial_bounds(frame_w, frame_h)
    return (v_min <= v <= v_max) and (u_min <= u <= u_max) and (bh_min <= bh <= bh_max)


def get_active_barca_squad(
    frame_idx: int,
    half: Optional[int] = None,
    frame_w: int = 1280,
    frame_h: int = 720,
) -> List[Dict]:
    """Returns exact 11 active FC Barcelona slots with dynamic resolution-scaled screen anchors."""
    slot_assignments = {
        "GK":  1,
        "RB":  12 if frame_idx < FRAME_SUB_30M else 3,
        "RCB": 5,
        "LCB": 18,
        "LB":  2,
        "CDM": 16,
        "LCM": 8,
        "RCM": 7 if frame_idx < FRAME_SUB_74M else 21,
        "RW":  10,
        "CF":  11 if frame_idx < FRAME_SUB_86M else 9,
        "LW":  17 if frame_idx < FRAME_SUB_86M else 14,
    }

    if half is None:
        half = 2 if frame_idx >= H2_KICKOFF_FRAME else 1

    fw = float(max(1, frame_w))
    fh = float(max(1, frame_h))
    active_slots: List[Dict] = []

    for slot_name, player_key in slot_assignments.items():
        reg = BARCA_PLAYERS_REGISTRY[player_key]
        anchor = SLOT_ANCHORS_H1[slot_name]
        if half == 2:
            u = (1.0 - anchor["u_norm"]) * fw
            v = (1.0 - anchor["v_norm"]) * fh
            x = PITCH_LENGTH - anchor["x"]
            y = PITCH_WIDTH - anchor["y"]
        else:
            u = anchor["u_norm"] * fw
            v = anchor["v_norm"] * fh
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


class BallKalmanTracker:
    """
    2D Constant-Velocity Kalman Filter for In-Play Match Ball Isolation:
    - State: [x, y, vx, vy] in pitch meters & meters/second.
    - Scores multi-ball candidates by:
        (a) Mahalanobis + Euclidean proximity to predicted position,
        (b) Active velocity consistency + suppression of static sideline balls (>25 frames within 2.5m of touchlines),
        (c) Proximity to active players during possession transitions,
        (d) Hard rejection of physically impossible jumps (>25m/frame).
    - Coasts predictions for at most 12 video frames (0.48s @ 25 FPS) before outputting None.
    """

    def __init__(
        self,
        fps: float = 25.0,
        max_coast_frames: int = BALL_MAX_COAST_FRAMES,
        max_jump_m_per_frame: float = BALL_MAX_JUMP_M_PER_FRAME,
        sideline_margin_m: float = BALL_SIDELINE_MARGIN_M,
        sideline_static_frames: int = BALL_SIDELINE_STATIC_FRAMES,
    ):
        self.fps = max(1.0, float(fps))
        self.max_coast_frames = int(max_coast_frames)
        self.max_jump_m_per_frame = float(max_jump_m_per_frame)
        self.sideline_margin_m = float(sideline_margin_m)
        self.sideline_static_frames = int(sideline_static_frames)

        self.x: np.ndarray = np.zeros(4, dtype=np.float64)
        self.P: np.ndarray = np.diag([4.0, 4.0, 64.0, 64.0]).astype(np.float64)
        self.H_m: np.ndarray = np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
        self.R: np.ndarray = np.diag([0.65 ** 2, 0.65 ** 2]).astype(np.float64)

        self.initialized: bool = False
        self.missed_frames: int = 0
        self.last_meas_xy: Optional[Tuple[float, float]] = None
        self._allow_reacquire: bool = False

        # Sideline static spare-ball clusters: [cx, cy, static_video_frames, last_seen_clock]
        self._static_clusters: List[List[float]] = []
        self._clock_frames: int = 0

    def reset(self) -> None:
        """Stop active coasting without discarding learned sideline spare-ball clusters."""
        self.initialized = False
        self.missed_frames = 0
        self.last_meas_xy = None
        self._allow_reacquire = False
        self.x = np.zeros(4, dtype=np.float64)
        self.P = np.diag([4.0, 4.0, 64.0, 64.0]).astype(np.float64)

    def on_replay_resume(self, replay_frames_skipped: int) -> None:
        """
        Called when returning to tactical wide view after a replay cut.
        Short flickers (<5 frames) retain frozen Kalman state; longer replays unlock clean re-acquisition.
        """
        if replay_frames_skipped >= 5 and self.initialized:
            self._allow_reacquire = True
            self.P = np.diag([16.0, 16.0, 100.0, 100.0]).astype(np.float64)

    def _is_near_touchline(self, bx: float, by: float) -> bool:
        m = self.sideline_margin_m
        return (
            bx <= m
            or bx >= (PITCH_LENGTH - m)
            or by <= m
            or by >= (PITCH_WIDTH - m)
        )

    def _update_sideline_memory(self, candidates: List[Tuple[float, float, float]], frame_step: int) -> None:
        self._clock_frames += max(1, int(frame_step))
        matched_cluster_ids = set()
        for bx, by, _ in candidates:
            if not self._is_near_touchline(bx, by):
                continue
            best_idx = -1
            best_d = 1.25
            for idx, cl in enumerate(self._static_clusters):
                d = math.hypot(bx - cl[0], by - cl[1])
                if d < best_d:
                    best_d = d
                    best_idx = idx
            if best_idx >= 0:
                if best_idx not in matched_cluster_ids:
                    cl = self._static_clusters[best_idx]
                    cl[0] = 0.85 * cl[0] + 0.15 * bx
                    cl[1] = 0.85 * cl[1] + 0.15 * by
                    cl[2] += float(max(1, frame_step))
                    cl[3] = float(self._clock_frames)
                    matched_cluster_ids.add(best_idx)
            else:
                self._static_clusters.append([bx, by, float(max(1, frame_step)), float(self._clock_frames)])
                matched_cluster_ids.add(len(self._static_clusters) - 1)

        self._static_clusters = [
            cl for cl in self._static_clusters if (self._clock_frames - cl[3]) <= 180.0
        ]

    def _sideline_static_age(self, bx: float, by: float) -> float:
        if not self._is_near_touchline(bx, by):
            return 0.0
        max_age = 0.0
        for cl in self._static_clusters:
            if math.hypot(bx - cl[0], by - cl[1]) <= 1.25:
                if cl[2] > max_age:
                    max_age = cl[2]
        return max_age

    def _predict(self, dt_sec: float) -> Tuple[np.ndarray, np.ndarray]:
        drag = 0.94 ** (dt_sec * 25.0)
        F = np.array(
            [
                [1.0, 0.0, dt_sec, 0.0],
                [0.0, 1.0, 0.0, dt_sec],
                [0.0, 0.0, drag, 0.0],
                [0.0, 0.0, 0.0, drag],
            ],
            dtype=np.float64,
        )
        q_var = 18.0 ** 2
        dt2 = dt_sec * dt_sec
        dt3 = dt2 * dt_sec
        dt4 = dt2 * dt2
        Q = q_var * np.array(
            [
                [0.25 * dt4, 0.0, 0.5 * dt3, 0.0],
                [0.0, 0.25 * dt4, 0.0, 0.5 * dt3],
                [0.5 * dt3, 0.0, dt2, 0.0],
                [0.0, 0.5 * dt3, 0.0, dt2],
            ],
            dtype=np.float64,
        ) + np.diag([0.05, 0.05, 0.5, 0.5])
        x_pred = F @ self.x
        P_pred = F @ self.P @ F.T + Q
        return x_pred, P_pred

    def update(
        self,
        candidates: List[Tuple[float, float, float]],
        players_xy: List[Tuple[float, float]],
        frame_step: int = 1,
    ) -> Optional[List[float]]:
        """
        Ingests in-play ball candidates [(bx, by, conf), ...] and active player coords [(px, py), ...].
        Returns smoothed/coasted [x, y] in pitch meters, or None when unconfirmed/beyond 12 coast frames.
        """
        step_f = max(1, int(frame_step))
        dt_sec = float(step_f) / self.fps

        valid_cands = [
            (float(bx), float(by), float(conf))
            for bx, by, conf in candidates
            if (BALL_X_MIN <= bx <= BALL_X_MAX) and (BALL_Y_MIN <= by <= BALL_Y_MAX)
        ]
        self._update_sideline_memory(valid_cands, step_f)

        x_pred: Optional[np.ndarray] = None
        P_pred: Optional[np.ndarray] = None
        S_inv: Optional[np.ndarray] = None
        if self.initialized:
            x_pred, P_pred = self._predict(dt_sec)
            S = self.H_m @ P_pred @ self.H_m.T + self.R
            S_inv = np.linalg.inv(S)

        best_cand: Optional[Tuple[float, float, float]] = None
        best_score = -1e9

        for bx, by, conf in valid_cands:
            min_p_dist = (
                min(math.hypot(bx - px, by - py) for px, py in players_xy)
                if players_xy
                else 99.0
            )
            static_age = self._sideline_static_age(bx, by)

            # (b) Penalize / reject stationary sideline spare balls (>25 frames within 2.5m of touchlines)
            if static_age > float(self.sideline_static_frames):
                if min_p_dist > 2.2:
                    continue
                sideline_penalty = -12.0
            elif static_age > 8.0:
                sideline_penalty = -0.30 * static_age
            else:
                sideline_penalty = 0.0

            if self.initialized and not self._allow_reacquire and x_pred is not None and S_inv is not None:
                frames_gap = max(1, self.missed_frames + step_f)
                ref_x, ref_y = self.last_meas_xy if self.last_meas_xy is not None else (float(self.x[0]), float(self.x[1]))
                dist_last = math.hypot(bx - ref_x, by - ref_y)

                # (d) Hard rejection of physically impossible jumps (> 25m/frame)
                if (dist_last / float(frames_gap)) > self.max_jump_m_per_frame:
                    continue
                if dist_last > (self.max_jump_m_per_frame * float(min(frames_gap, 2))):
                    continue

                # (a) Mahalanobis & Euclidean proximity to Kalman predicted state
                innov = np.array([bx - float(x_pred[0]), by - float(x_pred[1])], dtype=np.float64)
                mahal = math.sqrt(max(0.0, float(innov.T @ S_inv @ innov)))
                euclid = math.hypot(float(innov[0]), float(innov[1]))
                score = -1.60 * mahal - 0.65 * euclid

                # (b) Active velocity consistency
                pred_speed = math.hypot(float(x_pred[2]), float(x_pred[3]))
                dt_gap = float(frames_gap) / self.fps
                vx_c = (bx - ref_x) / dt_gap
                vy_c = (by - ref_y) / dt_gap
                cand_speed = math.hypot(vx_c, vy_c)
                if pred_speed > 2.5 and cand_speed > 1.0:
                    cos_sim = (vx_c * float(x_pred[2]) + vy_c * float(x_pred[3])) / (cand_speed * pred_speed)
                    score += 2.5 * cos_sim - 0.10 * abs(cand_speed - pred_speed)

                # (c) Proximity to active players during possession transitions
                player_bonus = 4.5 * max(0.0, 1.0 - min_p_dist / 6.0)
                if self.missed_frames > 0:
                    player_bonus *= 1.5
                score += player_bonus + 2.5 * conf + sideline_penalty
            else:
                # Fresh lock or post-replay re-acquisition
                player_bonus = 6.0 * max(0.0, 1.0 - min_p_dist / 8.0)
                score = player_bonus + 3.0 * conf + sideline_penalty

            if score > best_score:
                best_score = score
                best_cand = (bx, by, conf)

        accept_thresh = -28.0 if (self.initialized and not self._allow_reacquire) else -6.0
        if best_cand is not None and best_score > accept_thresh:
            bx, by, _ = best_cand
            if self.initialized and not self._allow_reacquire and x_pred is not None and P_pred is not None and S_inv is not None:
                z = np.array([bx, by], dtype=np.float64)
                innov = z - (self.H_m @ x_pred)
                K = P_pred @ self.H_m.T @ S_inv
                x_upd = x_pred + K @ innov
                I_KH = np.eye(4, dtype=np.float64) - (K @ self.H_m)
                P_upd = I_KH @ P_pred @ I_KH.T + K @ self.R @ K.T

                # Clamp velocity to physically realistic football speed (<= 42 m/s ~ 151 km/h)
                spd = math.hypot(float(x_upd[2]), float(x_upd[3]))
                if spd > 42.0:
                    scale_v = 42.0 / spd
                    x_upd[2] *= scale_v
                    x_upd[3] *= scale_v

                self.x = x_upd
                self.P = P_upd
            else:
                self.x = np.array([bx, by, 0.0, 0.0], dtype=np.float64)
                self.P = np.diag([2.0, 2.0, 64.0, 64.0]).astype(np.float64)
                self.initialized = True
                self._allow_reacquire = False

            self.missed_frames = 0
            self.last_meas_xy = (bx, by)
            out_x = float(np.clip(self.x[0], BALL_X_MIN, BALL_X_MAX))
            out_y = float(np.clip(self.x[1], BALL_Y_MIN, BALL_Y_MAX))
            return [round(out_x, 2), round(out_y, 2)]

        # No valid measurement -> coast at most 12 video frames (0.48s), then return None
        if self.initialized and x_pred is not None and P_pred is not None:
            self.missed_frames += step_f
            if self.missed_frames <= self.max_coast_frames:
                self.x = x_pred
                self.P = P_pred
                cx = float(self.x[0])
                cy = float(self.x[1])
                if (BALL_X_MIN <= cx <= BALL_X_MAX) and (BALL_Y_MIN <= cy <= BALL_Y_MAX):
                    return [round(cx, 2), round(cy, 2)]
                self.reset()
                return None
            self.reset()
            return None

        return None


def extract_torso_lab_feature(
    frame: np.ndarray,
    bbox: Tuple[float, float, float, float],
) -> Optional[Tuple[float, np.ndarray]]:
    """
    Extracts upper-torso CIE L*a*b* descriptor & whiteness score while gating out:
      - Cyan/Teal referees (76 <= Hue <= 100, Sat >= 55, Val >= 130)
      - Black-suit coaches / staff (Sat < 38, Val < 50)
    Returns None when excluded, or (kit_score, np.array([L_p35, a_med, b_med], float32)).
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
        return (55.0, np.array([55.0, 0.0, 0.0], dtype=np.float32))

    crop_y1 = max(0, y1 + int(box_h * 0.14))
    crop_y2 = min(h, y1 + int(box_h * 0.44))
    crop_x1 = max(0, x1 + int(box_w * 0.22))
    crop_x2 = min(w, x2 - int(box_w * 0.22))
    crop = frame[crop_y1:crop_y2, crop_x1:crop_x2]
    if crop.size == 0:
        return (55.0, np.array([55.0, 0.0, 0.0], dtype=np.float32))

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    grass = (hsv[..., 0] >= 32) & (hsv[..., 0] <= 68) & (hsv[..., 1] >= 40)
    pixels = crop[~grass]
    hsv_valid = hsv[~grass]
    if pixels.shape[0] < 6:
        pixels = crop.reshape(-1, 3)
        hsv_valid = hsv.reshape(-1, 3)

    med_hsv = np.median(hsv_valid, axis=0)
    # 1. Exclude Cyan/Teal Referees
    if 76.0 <= float(med_hsv[0]) <= 100.0 and float(med_hsv[1]) >= 55.0 and float(med_hsv[2]) >= 130.0:
        return None
    # 2. Exclude Black-suit Coaches / Technical Staff
    if float(med_hsv[1]) < 38.0 and float(med_hsv[2]) < 50.0:
        return None

    lab_pixels = cv2.cvtColor(
        (pixels.astype(np.float32) / 255.0).reshape(-1, 1, 3),
        cv2.COLOR_BGR2LAB,
    ).reshape(-1, 3)
    l_p35 = float(np.percentile(lab_pixels[:, 0], 35.0))
    a_med = float(np.median(lab_pixels[:, 1]))
    b_med = float(np.median(lab_pixels[:, 2]))
    chroma_med = float(np.median(np.hypot(lab_pixels[:, 1], lab_pixels[:, 2])))
    kit_score = l_p35 - max(0.0, chroma_med - 12.0) * 0.85
    return (float(kit_score), np.array([l_p35, a_med, b_med], dtype=np.float32))


def extract_torso_kit_score(frame: np.ndarray, bbox: Tuple[float, float, float, float]) -> float:
    """Backward-compatible scalar CIE L*a*b* kit score (-999.0 for Cyan referee or black-suit coach)."""
    feat = extract_torso_lab_feature(frame, bbox)
    if feat is None:
        return -999.0
    return feat[0]


class AdaptiveLabKitClassifier:
    """
    Adaptive per-window CIE L*a*b* team classifier (Team 0 = FC Barcelona, Team 1 = Real Madrid):
    - Maintains a sliding deque per track (never freezes after 16 frames) so players crossing sunlight/shadow
      boundaries adapt smoothly.
    - Runs periodic warm-started 2-means clustering in weighted CIE L*a*b* space over a rolling global window
      of outfield torso descriptors and EMA-blends centroids + scalar threshold.
    """

    def __init__(
        self,
        track_window: int = 24,
        global_window: int = 320,
        recluster_interval: int = 10,
    ):
        self.track_window = int(track_window)
        self.recluster_interval = max(1, int(recluster_interval))
        self.lab_weights = np.array([1.0, 0.75, 0.75], dtype=np.float32)

        # Priors: Blaugrana (Team 0) vs. White Los Blancos (Team 1)
        self.centroid_barca = np.array([38.0, 12.0, -18.0], dtype=np.float32)
        self.centroid_rma = np.array([78.0, 0.0, 2.0], dtype=np.float32)
        self.adaptive_threshold: float = 56.5

        self._window_samples: Deque[Tuple[float, np.ndarray]] = deque(maxlen=int(global_window))
        self._track_hist: Dict[int, Deque[Tuple[float, np.ndarray]]] = {}
        self._track_ref_flags: Dict[int, Deque[int]] = {}
        self._track_last_seen: Dict[int, int] = {}
        self._last_cluster_step: int = -999

    def _maybe_update_clusters(self, tactical_step: int) -> None:
        if (tactical_step - self._last_cluster_step) < self.recluster_interval:
            return
        if len(self._window_samples) < 24:
            return

        self._last_cluster_step = tactical_step
        scores = np.array([s[0] for s in self._window_samples], dtype=np.float32)
        X = np.stack([s[1] for s in self._window_samples], axis=0)
        Xw = X * self.lab_weights

        c0 = (self.centroid_barca * self.lab_weights).copy()
        c1 = (self.centroid_rma * self.lab_weights).copy()

        labels = np.zeros(len(X), dtype=np.int32)
        for _ in range(6):
            d0 = np.sum((Xw - c0) ** 2, axis=1)
            d1 = np.sum((Xw - c1) ** 2, axis=1)
            labels = (d1 < d0).astype(np.int32)
            m0 = labels == 0
            m1 = labels == 1
            if int(np.sum(m0)) < 4 or int(np.sum(m1)) < 4:
                return
            c0 = np.mean(Xw[m0], axis=0)
            c1 = np.mean(Xw[m1], axis=0)

        c0_raw = c0 / self.lab_weights
        c1_raw = c1 / self.lab_weights

        # Enforce ordering: Real Madrid (Team 1) has higher L* / whiteness than Barcelona (Team 0)
        if c0_raw[0] > c1_raw[0]:
            c0_raw, c1_raw = c1_raw, c0_raw
            labels = 1 - labels

        n_min = max(4, int(0.12 * len(X)))
        if int(np.sum(labels == 0)) < n_min or int(np.sum(labels == 1)) < n_min:
            return

        sep = float(np.linalg.norm((c1_raw - c0_raw) * self.lab_weights))
        if sep < 14.0 or (float(c1_raw[0]) - float(c0_raw[0])) < 8.0:
            return

        alpha = 0.25
        self.centroid_barca = (1.0 - alpha) * self.centroid_barca + alpha * c0_raw
        self.centroid_rma = (1.0 - alpha) * self.centroid_rma + alpha * c1_raw

        med_dark = float(np.median(scores[labels == 0]))
        med_white = float(np.median(scores[labels == 1]))
        cand_thresh = float(np.clip(0.5 * (med_dark + med_white), 42.0, 72.0))
        self.adaptive_threshold = (1.0 - alpha) * self.adaptive_threshold + alpha * cand_thresh

    def classify_track(
        self,
        tid: int,
        frame: np.ndarray,
        bbox: Tuple[float, float, float, float],
        tactical_step: int,
    ) -> Optional[int]:
        """Returns 0 (FC Barcelona), 1 (Real Madrid), or None if excluded as Referee/Coach."""
        self._track_last_seen[tid] = tactical_step
        ref_q = self._track_ref_flags.setdefault(tid, deque(maxlen=12))

        feat = extract_torso_lab_feature(frame, bbox)
        if feat is None:
            ref_q.append(1)
            if (sum(ref_q) / float(len(ref_q))) >= 0.5:
                return None
        else:
            ref_q.append(0)
            hist = self._track_hist.setdefault(tid, deque(maxlen=self.track_window))
            hist.append(feat)
            self._window_samples.append(feat)

        if (sum(ref_q) / float(len(ref_q))) >= 0.5:
            return None

        hist = self._track_hist.get(tid)
        if not hist:
            return None

        self._maybe_update_clusters(tactical_step)

        score_med = float(np.median([item[0] for item in hist]))
        lab_med = np.median(np.stack([item[1] for item in hist], axis=0), axis=0)

        d_barca = float(np.linalg.norm((lab_med - self.centroid_barca) * self.lab_weights))
        d_rma = float(np.linalg.norm((lab_med - self.centroid_rma) * self.lab_weights))

        if (d_rma < d_barca and score_med >= self.adaptive_threshold - 6.0) or (
            score_med >= self.adaptive_threshold + 6.0
        ):
            return 1
        return 0

    def prune_stale_tracks(self, tactical_step: int, max_age: int = 180) -> None:
        stale = [t for t, last_s in self._track_last_seen.items() if (tactical_step - last_s) > max_age]
        for t in stale:
            self._track_last_seen.pop(t, None)
            self._track_hist.pop(t, None)
            self._track_ref_flags.pop(t, None)


def init_database(db_path: Path) -> sqlite3.Connection:
    """Initialize SQLite WAL database with homography_json column and backward-compatible migration."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.execute("PRAGMA busy_timeout = 5000;")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS frames (
            frame_idx INTEGER PRIMARY KEY,
            players_json TEXT NOT NULL,
            ball_json TEXT,
            clock_json TEXT,
            lines_json TEXT,
            homography_json TEXT
        );
        """
    )
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(frames);").fetchall()}
    if "homography_json" not in existing_cols:
        conn.execute("ALTER TABLE frames ADD COLUMN homography_json TEXT;")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_frames_frame_idx ON frames(frame_idx);")
    conn.commit()
    return conn


def get_latest_frame_idx(conn: sqlite3.Connection) -> int:
    cur = conn.cursor()
    cur.execute("SELECT MAX(frame_idx) FROM frames;")
    row = cur.fetchone()
    return int(row[0]) if (row and row[0] is not None) else -1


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
    is_replay_cut: bool = False,
    bar_width: int = 24,
) -> None:
    pct = min(100.0, max(0.0, (processed / max(1, total)) * 100.0))
    filled = int(round(bar_width * pct / 100.0))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    bar = ("█" * filled + "░" * (bar_width - filled)) if "utf" in enc else ("#" * filled + "-" * (bar_width - filled))
    rem = max(0, total - processed)
    eta_sec = (rem / fps_live) if fps_live > 0.1 else 0.0
    half_s = clock_obj.get("half", "1H")
    clk_s = clock_obj.get("clock_str", "00:00")
    tag = "REPLAY/CUT   " if is_replay_cut else f"BAR:{n_barca:02d} RMA:{n_rma:02d}"

    line = (
        "\r"
        + f"[{bar}] {pct:6.2f}% | Frame {processed:,}/{total:,} "
        + f"| {half_s} {clk_s} | {tag} "
        + f"| {fps_live:5.1f} FPS | Elapsed: {_format_duration_compact(elapsed_sec)} "
        + f"| ETA: {_format_duration_compact(eta_sec)}   "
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
) -> None:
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


def compute_clock_metadata(
    f_idx: int,
    fps: float,
    is_replay_cut: bool = False,
    scene_reason: str = "OK",
) -> dict:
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
        "is_replay_cut": bool(is_replay_cut),
        "scene_reason": scene_reason,
    }


def _init_match_homography(frame: np.ndarray) -> PitchHomography:
    """Initialize PitchHomography dynamically from any resolution frame."""
    fh, fw = frame.shape[:2]
    try:
        lms = auto_detect_pitch_landmarks(frame)
        if len(lms) >= 4:
            return PitchHomography.from_named_landmarks({k: (float(v[0]), float(v[1])) for k, v in lms.items()})
    except Exception:
        pass

    fallback_lms = {
        name: (u_r * float(fw), v_r * float(fh))
        for name, (u_r, v_r) in FALLBACK_LANDMARK_RATIOS.items()
    }
    return PitchHomography.from_named_landmarks(fallback_lms)


def _check_player_closeup_tier(
    player_bboxes_xyxy: List[Tuple[float, float, float, float]],
    frame_h: int,
    scene_filter: BroadcastSceneFilter,
) -> Tuple[bool, str]:
    """Tier-3 close-up check using YOLO player boxes without double-mutating BroadcastSceneFilter._prev_hist."""
    if len(player_bboxes_xyxy) < scene_filter.min_wide_players:
        return True, f"FEW_PLAYERS ({len(player_bboxes_xyxy)} < {scene_filter.min_wide_players})"
    h_f = float(max(1, frame_h))
    box_ratios = [(b[3] - b[1]) / h_f for b in player_bboxes_xyxy]
    max_h = float(max(box_ratios))
    med_h = float(np.median(box_ratios))
    if max_h > scene_filter.max_player_height_ratio or med_h > scene_filter.max_median_player_height_ratio:
        return True, f"PLAYER_CLOSEUP (maxH={max_h:.2f}, medH={med_h:.2f})"
    return False, "OK"


def _blend_homography_dicts(
    h0: Optional[Dict[str, object]],
    h1: Optional[Dict[str, object]],
    alpha: float,
) -> Optional[Dict[str, object]]:
    """Smoothly interpolates 3x3 Homography matrices between adjacent keyframes."""
    if h0 is None or h1 is None:
        return h0 if alpha < 0.5 else h1
    if h0.get("frame_w") != h1.get("frame_w") or h0.get("frame_h") != h1.get("frame_h"):
        return h0 if alpha < 0.5 else h1
    try:
        M0 = np.asarray(h0["H"], dtype=np.float64)
        M1 = np.asarray(h1["H"], dtype=np.float64)
        M_mid = (1.0 - alpha) * M0 + alpha * M1
        if abs(float(M_mid[2, 2])) < 1e-12:
            return h0 if alpha < 0.5 else h1
        M_mid /= float(M_mid[2, 2])
        M_inv = np.linalg.inv(M_mid)
        if abs(float(M_inv[2, 2])) < 1e-12 or not np.all(np.isfinite(M_inv)):
            return h0 if alpha < 0.5 else h1
        M_inv /= float(M_inv[2, 2])
        return {
            "H": [[float(f"{float(v):.9g}") for v in row] for row in M_mid.tolist()],
            "H_inv": [[float(f"{float(v):.9g}") for v in row] for row in M_inv.tolist()],
            "frame_w": int(h0["frame_w"]),
            "frame_h": int(h0["frame_h"]),
        }
    except Exception:
        return h0 if alpha < 0.5 else h1


def _interpolate_skipped_frames(
    prev_f: int,
    prev_players: List[dict],
    prev_ball: Optional[List[float]],
    prev_homog: Optional[Dict[str, object]],
    curr_f: int,
    curr_players: List[dict],
    curr_ball: Optional[List[float]],
    curr_homog: Optional[Dict[str, object]],
    last_lines: Optional[dict],
    fps: float,
) -> List[Tuple[int, str, Optional[str], str, Optional[str], Optional[str]]]:
    """
    Linearly interpolates players, in-play ball, and Homography across `--stride > 1` gaps.
    Matches strictly by `(id, jersey)` and enforces `seen_barca_jerseys` so duplicate
    FC Barcelona jersey numbers can NEVER occur on interpolated frames.
    """
    gap = curr_f - prev_f
    if gap <= 1:
        return []

    curr_by_key: Dict[Tuple[int, int], dict] = {
        (int(p["id"]), int(p.get("jersey", -1))): p for p in curr_players
    }
    out_rows: List[Tuple[int, str, Optional[str], str, Optional[str], Optional[str]]] = []
    lines_str = json.dumps(last_lines) if last_lines is not None else None

    for step in range(1, gap):
        mid_f = prev_f + step
        alpha = step / float(gap)
        mid_players: List[dict] = []
        seen_barca_jerseys = set()
        used_curr_keys = set()

        for p0 in prev_players:
            key0 = (int(p0["id"]), int(p0.get("jersey", -1)))
            p1 = curr_by_key.get(key0)
            cand: Optional[dict] = None

            if p1 is not None and abs(p1["x"] - p0["x"]) <= 4.5 and abs(p1["y"] - p0["y"]) <= 4.5:
                used_curr_keys.add(key0)
                pm = dict(p0)
                pm["x"] = round(p0["x"] + (p1["x"] - p0["x"]) * alpha, 2)
                pm["y"] = round(p0["y"] + (p1["y"] - p0["y"]) * alpha, 2)
                pm["u"] = round(p0["u"] + (p1["u"] - p0["u"]) * alpha, 1)
                pm["v"] = round(p0["v"] + (p1["v"] - p0["v"]) * alpha, 1)
                if "bbox" in p0 and "bbox" in p1 and len(p0["bbox"]) == 4 and len(p1["bbox"]) == 4:
                    pm["bbox"] = [round(p0["bbox"][k] + (p1["bbox"][k] - p0["bbox"][k]) * alpha, 1) for k in range(4)]
                cand = pm
            elif alpha < 0.5:
                cand = dict(p0)
            elif p1 is not None:
                used_curr_keys.add(key0)
                cand = dict(p1)

            if cand is None:
                continue
            if int(cand.get("team", -1)) == 0:
                j_num = int(cand.get("jersey", -1))
                if j_num in seen_barca_jerseys:
                    continue
                seen_barca_jerseys.add(j_num)
            mid_players.append(cand)

        if alpha >= 0.5:
            for p1 in curr_players:
                key1 = (int(p1["id"]), int(p1.get("jersey", -1)))
                if key1 in used_curr_keys:
                    continue
                cand = dict(p1)
                if int(cand.get("team", -1)) == 0:
                    j_num = int(cand.get("jersey", -1))
                    if j_num in seen_barca_jerseys:
                        continue
                    seen_barca_jerseys.add(j_num)
                mid_players.append(cand)

        # Only interpolate real tracked ball positions; never synthesize missing balls
        mid_ball: Optional[List[float]] = None
        if prev_ball is not None and curr_ball is not None:
            dist_b = math.hypot(curr_ball[0] - prev_ball[0], curr_ball[1] - prev_ball[1])
            if dist_b <= (15.0 * float(gap)):
                mid_ball = [
                    round(prev_ball[0] + (curr_ball[0] - prev_ball[0]) * alpha, 2),
                    round(prev_ball[1] + (curr_ball[1] - prev_ball[1]) * alpha, 2),
                ]
            else:
                mid_ball = prev_ball if alpha < 0.5 else curr_ball

        mid_homog = _blend_homography_dicts(prev_homog, curr_homog, alpha)
        clk_obj = compute_clock_metadata(mid_f, fps, is_replay_cut=False, scene_reason="OK")
        out_rows.append((
            mid_f,
            json.dumps(mid_players, ensure_ascii=False),
            json.dumps(mid_ball) if mid_ball is not None else None,
            json.dumps(clk_obj, ensure_ascii=False),
            lines_str,
            json.dumps(mid_homog) if mid_homog is not None else None,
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
    model_path: Optional[str] = None,
    enable_ocr: bool = False,
    enable_reid: bool = False,
) -> None:
    """
    Production 100-minute offline GPU tracking pipeline:
    - Dynamic resolution scaling + BroadcastSceneFilter replay/close-up freezing & clean Homography re-lock.
    - Persists normalized 3x3 Homography (H & H_inv) in SQLite `homography_json`.
    - In-play ball isolation via touchline polygon + playable turf gating + BallKalmanTracker (max 12f coast, else null).
    - Adaptive per-window CIE L*a*b* team classification + Cyan referee / black-suit coach exclusion.
    - Tracklet Continuity Priority (Option 2B) preserving exact FC Barcelona identities across wing swaps & 4 subs.
    """
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if YOLO is None:
        raise ImportError("ultralytics is required to run batch tracking.")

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

    if not v_path.exists():
        raise FileNotFoundError(f"Video file not found at: {v_path}")

    d_path = Path(db_path) if db_path else DB_PATH
    p_path = Path(progress_path) if progress_path else PROGRESS_PATH
    resolved_model_str = resolve_model_path(model_path)

    cap = cv2.VideoCapture(str(v_path))
    total_video_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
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
        print(f"Resuming tracking from frame {start_frame:,} / {target_total:,}...")
        cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    else:
        print(f"Starting tracking from frame 0 / {target_total:,}...")

    dev_str = device if device is not None else ("cuda:0" if torch.cuda.is_available() else "cpu")
    use_half = dev_str.startswith("cuda")
    stride = max(1, int(stride))
    imgsz = int(imgsz)

    active_weights_str = resolved_model_str
    if use_tensorrt and dev_str.startswith("cuda"):
        engine_candidate = Path(resolved_model_str).with_name(f"{Path(resolved_model_str).stem}_img{imgsz}_fp16.engine")
        if engine_candidate.exists():
            active_weights_str = str(engine_candidate)
        else:
            try:
                print(f"Exporting TensorRT FP16 engine ({engine_candidate.name}) on {dev_str}...")
                tmp_m = YOLO(resolved_model_str)
                exported_p = tmp_m.export(format="engine", imgsz=imgsz, half=True, device=0)
                if exported_p and Path(exported_p).exists():
                    Path(exported_p).replace(engine_candidate)
                    active_weights_str = str(engine_candidate)
            except Exception as trt_err:
                print(f"[!] TensorRT export skipped ({trt_err}), using CUDA FP16 PyTorch.")

    # Optional lazy OCR & Re-ID hooks (zero VRAM consumed unless explicitly enabled)
    ocr_read_fn = None
    if enable_ocr:
        try:
            from mu_jersey_ocr import read_jersey_vote as _read_jersey_vote
            ocr_read_fn = _read_jersey_vote
        except Exception as ocr_err:
            print(f"[!] Jersey OCR disabled (import error: {ocr_err})")

    reid_match_fn = None
    if enable_reid:
        try:
            from dinov2_reid_engine import match_tracklet_identity as _match_tracklet_identity
            reid_match_fn = _match_tracklet_identity
        except Exception as reid_err:
            print(f"[!] DINOv2 Re-ID disabled (import error: {reid_err})")

    _print_startup_model_audit(
        detection_weights=active_weights_str,
        dev_str=dev_str,
        use_half=use_half,
        imgsz=imgsz,
        stride=stride,
        enable_ocr=enable_ocr,
        ocr_ready=(ocr_read_fn is not None),
        enable_reid=enable_reid,
        reid_ready=(reid_match_fn is not None),
    )
    model = YOLO(active_weights_str)

    # Core runtime modules
    scene_filter = BroadcastSceneFilter()
    ball_tracker = BallKalmanTracker(fps=fps)
    kit_classifier = AdaptiveLabKitClassifier(track_window=24, global_window=320, recluster_interval=10)
    homography: Optional[PitchHomography] = None

    # Tactical identity continuity state (indexed by tactical_frame_count so replay cuts freeze all timers)
    tactical_frame_count: int = 0
    last_tactical_half: int = 2 if start_frame >= H2_KICKOFF_FRAME else 1
    tid_slot_votes: Dict[int, Dict[int, float]] = {}
    tid_last_seen_tactical: Dict[int, int] = {}
    tid_locked_slot: Dict[int, int] = {}
    tid_last_ocr_tf: Dict[int, int] = {}
    tid_last_reid_tf: Dict[int, int] = {}
    tid_ocr_hint: Dict[int, Tuple[int, float, int]] = {}
    tid_reid_hint: Dict[int, Tuple[int, float, int]] = {}
    # prev_slot_xy[s_key] = (tactical_frame_count, x_m, y_m, vx_mps, vy_mps, video_frame_idx)
    prev_slot_xy: Dict[int, Tuple[int, float, float, float, float, int]] = {}
    prev_player_state: Dict[int, Tuple[int, float, float, float]] = {}

    was_in_replay_cut: bool = False
    replay_cut_run_frames: int = 0
    need_homography_relock: bool = False

    opening_frames_dict: Dict[str, dict] = {}
    batch_records: List[Tuple[int, str, Optional[str], str, Optional[str], Optional[str]]] = []
    last_lines: Optional[Dict] = None
    last_keyframe_state: Optional[Tuple[int, List[dict], Optional[List[float]], Optional[Dict[str, object]]]] = None
    last_written_frame: int = start_frame - 1
    last_processed_kf: Optional[int] = None

    t_start = time.time()
    t_batch_start = time.time()
    t_last_ui_print = 0.0
    t_last_json_sync = 0.0
    frames_in_batch = 0
    ema_fps = 0.0

    write_progress(p_path, target_total, start_frame, fps=0.0, is_running=True)

    frame_q: queue.Queue = queue.Queue(maxsize=24)
    stop_reader = threading.Event()

    def _video_reader_worker() -> None:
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
                        print(f"\nReached end of video stream at frame {item_idx}.")
                    break
                f_idx = item_idx

                is_last_video_frame = f_idx == (target_total - 1)
                is_half_boundary = f_idx == H2_KICKOFF_FRAME
                if stride > 1 and ((f_idx - start_frame) % stride != 0) and not is_last_video_frame and not is_half_boundary:
                    continue

                # Cleanly reset identity, velocity, and ball state when crossing H2_KICKOFF_FRAME = 71375
                current_half = 2 if f_idx >= H2_KICKOFF_FRAME else 1
                if current_half != last_tactical_half:
                    tid_slot_votes.clear()
                    tid_last_seen_tactical.clear()
                    tid_locked_slot.clear()
                    tid_last_ocr_tf.clear()
                    tid_last_reid_tf.clear()
                    tid_ocr_hint.clear()
                    tid_reid_hint.clear()
                    prev_slot_xy.clear()
                    prev_player_state.clear()
                    ball_tracker.reset()
                    last_keyframe_state = None
                    last_lines = None
                    if homography is not None:
                        homography.clear_optical_flow_state()
                        need_homography_relock = True
                    last_tactical_half = current_half

                frame_h, frame_w = frame.shape[:2]
                frame_step = (f_idx - last_processed_kf) if last_processed_kf is not None else stride
                frame_step = max(1, int(frame_step))
                last_processed_kf = f_idx

                # 1. BroadcastSceneFilter (Tiers 1 & 2: grass ratio, horizon band, camera cut histogram)
                scene_status = scene_filter.evaluate_frame(frame, f_idx, players=None)
                is_replay_cut = not scene_status.is_tactical_wide
                scene_reason = scene_status.reason

                results = None
                if not is_replay_cut:
                    track_kwargs = dict(
                        source=frame,
                        persist=True,
                        tracker="bytetrack.yaml",
                        conf=0.14,
                        iou=0.50,
                        imgsz=imgsz,
                        device=dev_str,
                        verbose=False,
                    )
                    if use_half and not str(active_weights_str).endswith(".engine"):
                        track_kwargs["half"] = True
                    results = model.track(**track_kwargs)

                    # Tier 3 check: player count & bounding box height ratios
                    if results and len(results) > 0 and results[0].boxes is not None:
                        b_tmp = results[0].boxes
                        xyxy_tmp = b_tmp.xyxy.cpu().numpy()
                        confs_tmp = b_tmp.conf.cpu().numpy()
                        cls_tmp = b_tmp.cls.int().cpu().numpy()
                        non_ball_boxes = [
                            (float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3]))
                            for bb, cf, ci in zip(xyxy_tmp, confs_tmp, cls_tmp)
                            if cf >= 0.25 and "ball" not in str(model.names.get(int(ci), "")).lower()
                        ]
                        tier3_cut, tier3_reason = _check_player_closeup_tier(non_ball_boxes, frame_h, scene_filter)
                        if tier3_cut:
                            is_replay_cut = True
                            scene_reason = tier3_reason
                    else:
                        is_replay_cut = True
                        scene_reason = "NO_DETECTIONS"

                # 2. Freeze Homography, BallKalmanTracker, and Player Identity Memory during Replay / Close-up Cut
                if is_replay_cut:
                    if homography is not None:
                        homography.clear_optical_flow_state()
                    was_in_replay_cut = True
                    replay_cut_run_frames += frame_step
                    need_homography_relock = True
                    last_keyframe_state = None

                    # Fill any skipped stride frames as replay-cut rows so SQLite remains contiguous
                    for cut_f in range(max(start_frame, last_written_frame + 1), f_idx + 1):
                        cut_clk = compute_clock_metadata(cut_f, fps, is_replay_cut=True, scene_reason=scene_reason)
                        batch_records.append((
                            cut_f,
                            "[]",
                            None,
                            json.dumps(cut_clk, ensure_ascii=False),
                            None,
                            None,
                        ))
                        frames_in_batch += 1
                        if cut_f < 500:
                            opening_frames_dict[str(cut_f)] = {
                                "players": [],
                                "ball": None,
                                "clock": cut_clk,
                                "mu_lines": None,
                                "homography": None,
                            }
                    last_written_frame = f_idx
                    clock_obj = compute_clock_metadata(f_idx, fps, is_replay_cut=True, scene_reason=scene_reason)
                    n_barca_disp, n_rma_disp = 0, 0
                else:
                    # 3. Tactical Wide View Active — Cleanly Re-lock or Update Homography
                    tactical_frame_count += 1
                    if homography is None:
                        homography = _init_match_homography(frame)
                        homography.relock_interval = 45
                        need_homography_relock = False
                    elif need_homography_relock or scene_status.is_camera_cut:
                        homography.clear_optical_flow_state()
                        if homography.try_auto_relock(frame):
                            need_homography_relock = False
                    elif (tactical_frame_count % 2) == 0:
                        homography.update_with_optical_flow(frame)

                    if was_in_replay_cut:
                        ball_tracker.on_replay_resume(replay_cut_run_frames)
                        was_in_replay_cut = False
                        replay_cut_run_frames = 0

                    homog_dict = homography.to_dict(frame_w, frame_h)

                    # 4. Parse Detections: Players (Exclude Referees/Coaches) & Strict In-Play Ball Candidates
                    detected_players: List[dict] = []
                    ball_candidates: List[Tuple[float, float, float]] = []

                    if results and len(results) > 0 and results[0].boxes is not None:
                        boxes = results[0].boxes
                        xyxy = boxes.xyxy.cpu().numpy()
                        confs = boxes.conf.cpu().numpy()
                        cls_ids = boxes.cls.int().cpu().numpy()
                        track_ids = boxes.id.int().cpu().numpy() if boxes.id is not None else np.full(len(xyxy), -1)

                        raw_player_dets = []
                        raw_ball_dets = []

                        for bbox_arr, tid, conf, cid in zip(xyxy, track_ids, confs, cls_ids):
                            cls_name = str(model.names.get(int(cid), "")).lower()
                            x1, y1, x2, y2 = [float(v) for v in bbox_arr]
                            bw = x2 - x1
                            bh = y2 - y1
                            center_u = 0.5 * (x1 + x2)
                            center_v = 0.5 * (y1 + y2)
                            foot_v = y2 - max(0.0, bh * 0.03)

                            if "ball" in cls_name or "football" in cls_name:
                                if float(conf) >= 0.14:
                                    # Reject balls whose pixel center OR foot lies outside the dynamic touchline polygon
                                    if homography.is_point_inside_touchlines(center_u, center_v, frame_w, frame_h) and (
                                        homography.is_point_inside_touchlines(center_u, y2, frame_w, frame_h)
                                    ):
                                        raw_ball_dets.append((center_u, center_v, float(conf)))
                                continue

                            if float(conf) < 0.25 or int(tid) < 0:
                                continue
                            if not is_inside_pitch_boundary(center_u, foot_v, bh, frame_w, frame_h):
                                continue

                            role = (
                                "referee"
                                if "referee" in cls_name
                                else ("goalkeeper" if "goalkeeper" in cls_name else "player")
                            )
                            if role == "referee":
                                continue

                            raw_player_dets.append(
                                (x1, y1, x2, y2, bw, bh, center_u, foot_v, int(tid), float(conf), role)
                            )

                        # Project player foot coordinates via Homography & classify via AdaptiveLabKitClassifier
                        if raw_player_dets:
                            uv_pts = np.array([[d[6], d[7]] for d in raw_player_dets], dtype=np.float32)
                            xy_pts = homography.image_to_pitch(uv_pts)

                            for (x1, y1, x2, y2, bw, bh, foot_u, foot_v, tid_int, conf_val, role_s), (px_raw, py_raw) in zip(
                                raw_player_dets, xy_pts
                            ):
                                px_f = float(px_raw)
                                py_f = float(py_raw)
                                # Allow goalkeeper detections right near own goal line (0.4m .. PITCH_LENGTH - 0.4m)
                                x_margin = 0.4 if role_s == "goalkeeper" else 1.0
                                if not (x_margin <= px_f <= (PITCH_LENGTH - x_margin) and 1.2 <= py_f <= (PITCH_WIDTH - 1.8)):
                                    continue

                                # Assign GK team spatially inside own penalty box so distinct GK kits never pollute Lab clustering
                                team_id: Optional[int] = None
                                if role_s == "goalkeeper" and (14.0 <= py_f <= 54.0):
                                    barca_own_x = px_f if current_half == 1 else (PITCH_LENGTH - px_f)
                                    rma_own_x = (PITCH_LENGTH - px_f) if current_half == 1 else px_f
                                    if barca_own_x <= 22.0:
                                        team_id = 0
                                    elif rma_own_x <= 22.0:
                                        team_id = 1

                                if team_id is None:
                                    team_id = kit_classifier.classify_track(
                                        tid_int,
                                        frame,
                                        (x1, y1, x2, y2),
                                        tactical_frame_count,
                                    )
                                if team_id is None:
                                    continue

                                detected_players.append({
                                    "id": tid_int,
                                    "team": team_id,
                                    "role": role_s,
                                    "bbox": [round(x1, 1), round(y1, 1), round(bw, 1), round(bh, 1)],
                                    "u": round(foot_u, 1),
                                    "v": round(foot_v, 1),
                                    "x": round(px_f, 2),
                                    "y": round(py_f, 2),
                                    "conf": round(conf_val, 2),
                                })

                        # Project in-play ball candidates and strictly reject outside (0.5..104.5, 0.5..67.5)
                        if raw_ball_dets:
                            b_uv_pts = np.array([[b[0], b[1]] for b in raw_ball_dets], dtype=np.float32)
                            b_xy_pts = homography.image_to_pitch(b_uv_pts)
                            for (_, _, b_conf), (bx_raw, by_raw) in zip(raw_ball_dets, b_xy_pts):
                                bx_f = float(bx_raw)
                                by_f = float(by_raw)
                                if (BALL_X_MIN <= bx_f <= BALL_X_MAX) and (BALL_Y_MIN <= by_f <= BALL_Y_MAX):
                                    ball_candidates.append((bx_f, by_f, b_conf))

                    # 5. Tracklet Continuity Priority (Session 1B Anti-ID-Switch) + Hungarian Assignment for FC Barcelona
                    barca_dets = [p for p in detected_players if p["team"] == 0]
                    rma_dets = [p for p in detected_players if p["team"] == 1]

                    active_squad = get_active_barca_squad(f_idx, half=current_half, frame_w=frame_w, frame_h=frame_h)
                    assigned_barca: List[dict] = []

                    # Prune stale identities using tactical_frame_count (frozen during replay cuts)
                    stale_tids = [t for t, last_tf in tid_last_seen_tactical.items() if (tactical_frame_count - last_tf) > 220]
                    for st_t in stale_tids:
                        tid_last_seen_tactical.pop(st_t, None)
                        tid_slot_votes.pop(st_t, None)
                        tid_locked_slot.pop(st_t, None)
                        tid_last_ocr_tf.pop(st_t, None)
                        tid_last_reid_tf.pop(st_t, None)
                        tid_ocr_hint.pop(st_t, None)
                        tid_reid_hint.pop(st_t, None)
                    kit_classifier.prune_stale_tracks(tactical_frame_count, max_age=220)

                    active_keys_set = {sl["player_key"] for sl in active_squad}
                    active_jerseys_sorted = sorted(active_keys_set)
                    for v_map in tid_slot_votes.values():
                        for k_del in [k for k in v_map if k not in active_keys_set]:
                            v_map.pop(k_del, None)
                    for lk_tid in [t for t, k_val in tid_locked_slot.items() if k_val not in active_keys_set]:
                        tid_locked_slot.pop(lk_tid, None)

                    if barca_dets:
                        # Optional OCR (bh >= 55px, conf >= 0.70) & DINOv2 Re-ID (newly spawned / post-occlusion only)
                        reid_calls_this_frame = 0
                        for bp in barca_dets:
                            tid_i = int(bp["id"])
                            bx1, by1, bbw, bbh = bp["bbox"]
                            bbox_xyxy = (bx1, by1, bx1 + bbw, by1 + bbh)

                            if ocr_read_fn is not None and bbh >= 55.0:
                                last_ocr = tid_last_ocr_tf.get(tid_i, -999)
                                if (tactical_frame_count - last_ocr) >= 5:
                                    tid_last_ocr_tf[tid_i] = tactical_frame_count
                                    try:
                                        ocr_res = ocr_read_fn(frame, bbox_xyxy, min_bbox_h=55.0, min_conf=0.70)
                                    except Exception:
                                        ocr_res = None
                                    if ocr_res is not None:
                                        ocr_j, ocr_c = int(ocr_res[0]), float(ocr_res[1])
                                        if ocr_j in active_keys_set and ocr_c >= 0.70:
                                            v_map_i = tid_slot_votes.setdefault(tid_i, {})
                                            v_map_i[ocr_j] = min(25.0, v_map_i.get(ocr_j, 0.0) + 2.5 * ocr_c)
                                            tid_ocr_hint[tid_i] = (ocr_j, ocr_c, tactical_frame_count)

                            if reid_match_fn is not None and bbh >= 36.0 and reid_calls_this_frame < 4:
                                is_newly_spawned = tid_i not in tid_last_seen_tactical
                                is_post_occlusion = (
                                    (not is_newly_spawned)
                                    and ((tactical_frame_count - tid_last_seen_tactical[tid_i]) > 6)
                                )
                                last_reid = tid_last_reid_tf.get(tid_i, -999)
                                if (is_newly_spawned or is_post_occlusion) and (tactical_frame_count - last_reid) >= 15:
                                    tid_last_reid_tf[tid_i] = tactical_frame_count
                                    reid_calls_this_frame += 1
                                    try:
                                        reid_res = reid_match_fn(frame, bbox_xyxy, active_jerseys_sorted)
                                    except Exception:
                                        reid_res = None
                                    reid_j: Optional[int] = None
                                    reid_c: float = 0.0
                                    if isinstance(reid_res, (tuple, list)) and len(reid_res) >= 2:
                                        reid_j, reid_c = int(reid_res[0]), float(reid_res[1])
                                    elif isinstance(reid_res, dict) and "jersey" in reid_res:
                                        reid_j = int(reid_res["jersey"])
                                        reid_c = float(reid_res.get("conf", reid_res.get("score", 0.0)))
                                    if reid_j is not None and reid_j in active_keys_set and reid_c >= 0.55:
                                        v_map_i = tid_slot_votes.setdefault(tid_i, {})
                                        v_map_i[reid_j] = min(25.0, v_map_i.get(reid_j, 0.0) + 2.0 * reid_c)
                                        tid_reid_hint[tid_i] = (reid_j, reid_c, tactical_frame_count)

                        outfield_xs = [p["x"] for p in barca_dets if 14.0 <= p["x"] <= 91.0]
                        outfield_ys = [p["y"] for p in barca_dets]
                        base_team_x = 45.0 if current_half == 1 else 60.0
                        shift_x = float(np.clip(np.mean(outfield_xs) - base_team_x, -26.0, 26.0)) if outfield_xs else 0.0
                        shift_y = float(np.clip(np.mean(outfield_ys) - 34.0, -10.0, 10.0)) if outfield_ys else 0.0

                        cost_mat = np.zeros((len(barca_dets), len(active_squad)), dtype=np.float64)
                        for i, bp in enumerate(barca_dets):
                            bx_m, by_m = bp["x"], bp["y"]
                            tid_i = int(bp["id"])
                            votes_map = tid_slot_votes.get(tid_i, {})

                            # Hysteresis Track Lock: lock >= 4.0 votes (+1.5 margin); require >= 6.0 & +3.5 lead to switch
                            locked_key = tid_locked_slot.get(tid_i)
                            if locked_key is not None and locked_key not in active_keys_set:
                                locked_key = None
                                tid_locked_slot.pop(tid_i, None)

                            if votes_map:
                                sorted_votes = sorted(votes_map.items(), key=lambda kv: kv[1], reverse=True)
                                best_k, best_v = sorted_votes[0]
                                second_v = sorted_votes[1][1] if len(sorted_votes) > 1 else 0.0
                                if locked_key is None:
                                    if best_v >= 4.0 and (best_v - second_v) >= 1.5:
                                        locked_key = best_k
                                        tid_locked_slot[tid_i] = best_k
                                elif best_k != locked_key:
                                    curr_locked_v = votes_map.get(locked_key, 0.0)
                                    if best_v >= 6.0 and (best_v - curr_locked_v) >= 3.5:
                                        locked_key = best_k
                                        tid_locked_slot[tid_i] = best_k

                            locked_bonus = 0.0
                            if locked_key is not None:
                                locked_votes = votes_map.get(locked_key, 4.0)
                                locked_bonus = min(4.5, 1.8 + 0.20 * locked_votes)

                            ocr_h = tid_ocr_hint.get(tid_i)
                            if ocr_h is not None and (tactical_frame_count - ocr_h[2]) > 25:
                                ocr_h = None
                            reid_h = tid_reid_hint.get(tid_i)
                            if reid_h is not None and (tactical_frame_count - reid_h[2]) > 25:
                                reid_h = None

                            for j, sl in enumerate(active_squad):
                                s_key = sl["player_key"]
                                dyn_anchor_x = float(np.clip(sl["x"] + shift_x, 5.0, PITCH_LENGTH - 5.0))
                                dyn_anchor_y = float(np.clip(sl["y"] + shift_y, 4.0, PITCH_WIDTH - 4.0))
                                dist_anchor = math.hypot(
                                    (bx_m - dyn_anchor_x) / PITCH_LENGTH * 1.25,
                                    (by_m - dyn_anchor_y) / PITCH_WIDTH,
                                )

                                # 200-tactical-frame continuity memory with damped velocity prediction & 13.5 m/s gate
                                if s_key in prev_slot_xy:
                                    last_tf, ref_x, ref_y, ref_vx, ref_vy, last_vf = prev_slot_xy[s_key]
                                    dt_tf = tactical_frame_count - last_tf
                                    if 0 < dt_tf <= 200:
                                        dt_sec = max(1.0 / fps, float(max(1, f_idx - last_vf)) / fps)
                                        eff_dt = (1.0 - math.exp(-1.25 * dt_sec)) / 1.25
                                        pred_x = float(np.clip(ref_x + ref_vx * eff_dt, 0.5, PITCH_LENGTH - 0.5))
                                        pred_y = float(np.clip(ref_y + ref_vy * eff_dt, 0.5, PITCH_WIDTH - 0.5))
                                        dist_ref = math.hypot(
                                            (bx_m - pred_x) / PITCH_LENGTH * 1.3,
                                            (by_m - pred_y) / PITCH_WIDTH,
                                        )
                                        age_ratio = dt_tf / 200.0
                                        w_anchor = (
                                            min(0.30, 0.12 + 0.18 * age_ratio)
                                            if locked_key == s_key
                                            else min(0.65, 0.30 + 0.35 * age_ratio)
                                        )
                                        cost = (1.0 - w_anchor) * dist_ref + w_anchor * dist_anchor

                                        # Physical speed gating (> 13.5 m/s penalty)
                                        raw_dist_m = math.hypot(bx_m - ref_x, by_m - ref_y)
                                        req_speed_mps = raw_dist_m / max(0.08, dt_sec)
                                        if raw_dist_m > 1.8 and req_speed_mps > 13.5:
                                            cost += min(18.0, 2.5 + 0.85 * (req_speed_mps - 13.5))
                                    else:
                                        cost = dist_anchor
                                else:
                                    cost = dist_anchor

                                if locked_key == s_key:
                                    cost -= locked_bonus
                                elif locked_key is not None and locked_key != s_key:
                                    cost += 2.20

                                if ocr_h is not None and ocr_h[0] == s_key:
                                    cost -= 3.2 * ocr_h[1]
                                if reid_h is not None and reid_h[0] == s_key:
                                    cost -= 2.4 * reid_h[1]

                                if sl["slot"] == "GK" or sl["jersey"] == 1:
                                    own_goal_x = bx_m if current_half == 1 else (PITCH_LENGTH - bx_m)
                                    if own_goal_x > 22.0 or not (14.0 <= by_m <= 54.0):
                                        cost += 100.0
                                    elif bp.get("role") == "goalkeeper":
                                        cost -= 2.0

                                cost_mat[i, j] = cost

                        row_ind, col_ind = linear_sum_assignment(cost_mat)
                        for r, c in zip(row_ind, col_ind):
                            sl = active_squad[c]
                            # GK #1 Spatial Gate: NEVER force an outfield player into #1
                            if (sl["slot"] == "GK" or sl["jersey"] == 1) and cost_mat[r, c] >= 50.0:
                                continue

                            bp = dict(barca_dets[r])
                            s_key = sl["player_key"]
                            orig_tid = int(bp["id"])

                            tid_last_seen_tactical[orig_tid] = tactical_frame_count
                            v_dict = tid_slot_votes.setdefault(orig_tid, {})
                            for k_old in list(v_dict.keys()):
                                v_dict[k_old] *= 0.96
                            v_dict[s_key] = min(25.0, v_dict.get(s_key, 0.0) + 1.0)

                            new_vx, new_vy = 0.0, 0.0
                            if s_key in prev_slot_xy:
                                _, old_x, old_y, old_vx, old_vy, old_vf = prev_slot_xy[s_key]
                                dt_v = float(max(1, f_idx - old_vf)) / fps
                                if 0.0 < dt_v <= 1.0:
                                    inst_vx = (bp["x"] - old_x) / dt_v
                                    inst_vy = (bp["y"] - old_y) / dt_v
                                    inst_spd = math.hypot(inst_vx, inst_vy)
                                    if inst_spd <= 13.5:
                                        if inst_spd > 11.0:
                                            sc_v = 11.0 / inst_spd
                                            inst_vx *= sc_v
                                            inst_vy *= sc_v
                                        new_vx = 0.65 * old_vx + 0.35 * inst_vx
                                        new_vy = 0.65 * old_vy + 0.35 * inst_vy
                            prev_slot_xy[s_key] = (tactical_frame_count, bp["x"], bp["y"], new_vx, new_vy, f_idx)

                            spd_kmh = 8.5
                            if s_key in prev_player_state:
                                pf, px_old, py_old, old_spd = prev_player_state[s_key]
                                dt_s = max(1, f_idx - pf) / fps
                                if dt_s <= 0.6:
                                    inst_v = float(np.clip((math.hypot(bp["x"] - px_old, bp["y"] - py_old) / dt_s) * 3.6, 0.0, 35.5))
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

                    # 6. Real Madrid Anonymity (Foot rings only, no player names)
                    assigned_rma: List[dict] = []
                    for rp in rma_dets:
                        rm = dict(rp)
                        rm_key = 1000 + (rm["id"] % 50)
                        spd_rm = 8.0
                        if rm_key in prev_player_state:
                            pf, px_old, py_old, old_spd = prev_player_state[rm_key]
                            dt_s = max(1, f_idx - pf) / fps
                            if dt_s <= 0.6:
                                inst_v = float(np.clip((math.hypot(rm["x"] - px_old, rm["y"] - py_old) / dt_s) * 3.6, 0.0, 35.0))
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

                    # 7. In-Play Ball Tracking via BallKalmanTracker (Max 12f coast -> None; zero fake fallback)
                    active_players_xy = [(p["x"], p["y"]) for p in all_players]
                    best_ball_xy = ball_tracker.update(ball_candidates, active_players_xy, frame_step=frame_step)

                    # 8. Deterministic Formation Lines from Tracked 2D Pitch Coordinates
                    if (tactical_frame_count % 3) == 1 or last_lines is None:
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
                                "mid_line": (
                                    lines_info["def_line_xy"].round(2).tolist()
                                    if lines_info["mid_line_xy"] is None
                                    else lines_info["mid_line_xy"].round(2).tolist()
                                ),
                                "att_line": lines_info["att_line_xy"].round(2).tolist(),
                                "gap_poly": (
                                    lines_info["gap_polygon_xy"].round(2).tolist()
                                    if lines_info["gap_polygon_xy"] is not None
                                    else None
                                ),
                                "def_mid_gap_m": float(lines_info["def_mid_gap_m"]),
                                "mid_att_gap_m": float(lines_info["mid_att_gap_m"]),
                                "exposed": bool(lines_info["is_midfield_exposed"]),
                            }

                    clock_obj = compute_clock_metadata(f_idx, fps, is_replay_cut=False, scene_reason="OK")

                    if f_idx < 500:
                        opening_frames_dict[str(f_idx)] = {
                            "players": all_players,
                            "ball": best_ball_xy,
                            "clock": clock_obj,
                            "mu_lines": last_lines,
                            "homography": homog_dict,
                        }

                    if stride > 1 and last_keyframe_state is not None:
                        prev_kf, prev_pl, prev_bl, prev_hg = last_keyframe_state
                        interp_rows = _interpolate_skipped_frames(
                            prev_kf,
                            prev_pl,
                            prev_bl,
                            prev_hg,
                            f_idx,
                            all_players,
                            best_ball_xy,
                            homog_dict,
                            last_lines,
                            fps,
                        )
                        if interp_rows:
                            batch_records.extend(interp_rows)
                            frames_in_batch += len(interp_rows)
                            if f_idx < 500:
                                for m_f, m_pj, m_bj, m_cj, m_lj, m_hj in interp_rows:
                                    if m_f < 500:
                                        opening_frames_dict[str(m_f)] = {
                                            "players": json.loads(m_pj),
                                            "ball": json.loads(m_bj) if m_bj else None,
                                            "clock": json.loads(m_cj),
                                            "mu_lines": json.loads(m_lj) if m_lj else None,
                                            "homography": json.loads(m_hj) if m_hj else None,
                                        }

                    last_keyframe_state = (f_idx, all_players, best_ball_xy, homog_dict)
                    last_written_frame = f_idx

                    batch_records.append((
                        f_idx,
                        json.dumps(all_players, ensure_ascii=False),
                        json.dumps(best_ball_xy) if best_ball_xy is not None else None,
                        json.dumps(clock_obj, ensure_ascii=False),
                        json.dumps(last_lines) if last_lines is not None else None,
                        json.dumps(homog_dict),
                    ))
                    frames_in_batch += 1
                    n_barca_disp, n_rma_disp = len(assigned_barca), len(assigned_rma)

                # 9. Terminal Progress & Batched SQLite Commit
                now_live = time.time()
                if (now_live - t_last_ui_print) >= 0.25 or is_last_video_frame:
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
                        n_barca=n_barca_disp,
                        n_rma=n_rma_disp,
                        is_replay_cut=is_replay_cut,
                    )
                    t_last_ui_print = now_live

                if (now_live - t_last_json_sync) >= 2.5 and not is_last_video_frame:
                    write_progress(p_path, target_total, f_idx + 1, fps=max(0.1, ema_fps), is_running=True)
                    t_last_json_sync = now_live

                if len(batch_records) >= batch_size or is_last_video_frame:
                    cur = conn.cursor()
                    cur.executemany(
                        """
                        INSERT OR REPLACE INTO frames
                        (frame_idx, players_json, ball_json, clock_json, lines_json, homography_json)
                        VALUES (?, ?, ?, ?, ?, ?);
                        """,
                        batch_records,
                    )
                    conn.commit()
                    batch_records.clear()

                    if opening_frames_dict and f_idx < 550:
                        try:
                            OPENING_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
                            OPENING_JSON_PATH.write_text(
                                json.dumps(opening_frames_dict, ensure_ascii=False),
                                encoding="utf-8",
                            )
                        except Exception:
                            pass

                    now = time.time()
                    elapsed_batch = now - t_batch_start
                    fps_batch = frames_in_batch / max(0.001, elapsed_batch)
                    t_batch_start = now
                    frames_in_batch = 0

                    write_progress(p_path, target_total, f_idx + 1, fps=fps_batch, is_running=True)
                    pct = (f_idx + 1) / max(1, target_total) * 100.0
                    sys.stdout.write("\r" + " " * 124 + "\r")
                    print(
                        f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Saved DB up to frame "
                        f"{f_idx + 1:,}/{target_total:,} ({fps_batch:.1f} FPS | {pct:.2f}%)"
                    )

                if (f_idx + 1) % 2500 == 0 and torch.cuda.is_available():
                    torch.cuda.empty_cache()

    except Exception as exc:
        stop_reader.set()
        print(f"\nError during tracking at frame {f_idx}: {exc}")
        write_progress(p_path, target_total, f_idx, fps=0.0, is_running=False, error=str(exc))
        conn.close()
        cap.release()
        raise

    stop_reader.set()
    write_progress(p_path, target_total, target_total, fps=0.0, is_running=False)
    conn.close()
    cap.release()
    total_time = time.time() - t_start
    avg_fps = target_total / max(0.1, total_time)
    print(f"\nTracking finished! Processed {target_total:,} frames in {total_time:.1f}s ({avg_fps:.1f} avg FPS).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="VisionPitch TactiVision 100m Offline GPU Tracking Engine")
    parser.add_argument(
        "--model",
        type=str,
        default=DEFAULT_MODEL_REL,
        help="Path to YOLO weights (default: config.DETECTION_MODEL_PATH -> models/best_v2.pt)",
    )
    parser.add_argument("--max-frames", type=int, default=None, help="Stop after N frames (e.g. 500 for quick validation)")
    parser.add_argument("--batch-size", type=int, default=1000, help="SQLite commit batch size (default: 1000)")
    parser.add_argument("--device", type=str, default=None, help="Compute device (e.g. 'cuda:0' or 'cpu')")
    parser.add_argument("--video-path", type=str, default=None, help="Path to match video file")
    parser.add_argument("--db-path", type=str, default=None, help="Path to SQLite tracking database")
    parser.add_argument("--progress-path", type=str, default=None, help="Path to progress JSON")
    parser.add_argument("--imgsz", type=int, default=960, help="YOLO inference size (default: 960 for RTX A2000 8GB)")
    parser.add_argument("--stride", type=int, default=2, help="Keyframe stride for YOLO with linear interpolation (default: 2)")
    parser.add_argument("--tensorrt", action="store_true", help="Auto-export and run FP16 TensorRT .engine on RTX GPU")
    parser.add_argument("--enable-ocr", action="store_true", help="Enable mu_jersey_cnn.pt jersey OCR voting (bh>=55px, conf>=0.70)")
    parser.add_argument("--enable-reid", action="store_true", help="Enable DINOv2-small FP16 Re-ID on spawned/post-occlusion tracklets")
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
        model_path=args.model,
        enable_ocr=args.enable_ocr,
        enable_reid=args.enable_reid,
    )
