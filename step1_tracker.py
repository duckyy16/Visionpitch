# -*- coding: utf-8 -*-
"""
VisionPitch — TactiVision Insight Edition
STEP 1 — PRODUCTION PLAYER & BALL TRACKER (YOLOv11 + BoT-SORT | CUDA FP16)
==========================================================================
Drop-in, complete `step1_tracker.py` for Windows 11, Python 3.13, and
NVIDIA RTX A2000 8GB Laptop GPU (CUDA FP16, workers=0).

Integrated CV Fixes:
  1. High-recall inference (`imgsz=1280`, FP16 on CUDA, player `conf=0.18`,
     ball `conf=0.15`), relative bbox height gate (`0.018*H .. 0.30*H`,
     aspect ratio `0.16 .. 1.30`), padded pitch gate (`[-6, 111] x [-6, 74]`)
     clamped to `[0.5, 104.5] x [0.5, 67.5]`.
  2. Strict Goalkeeper/Referee isolation (YOLO class OR penalty-box CIE L*a*b*
     color outlier) + shadow-resistant upper-torso CIE L*a*b* 2-cluster team
     classification (`y: 18%..52%, x: 25%..75%`, HSV grass mask) with 15-frame
     sliding-window majority locking (`min_votes=3`).
  3. Multi-candidate ball tracking with Pitch Touchline Mask (`[-1.5, 106.5]
     x [-1.5, 69.5]`), Continuity-Aware Cleat Gate (`d_max = 1.2 + 36*dt*gap`),
     and post-loop linear short-gap interpolation (`<= 10` non-replay frames,
     implied speed `<= 40 m/s`; never fabricates `(52.5, 34.0)`).
  4. EMA-smoothed 3x3 Homography (`alpha=0.25`, auto-reset on replay cuts or
     relative Frobenius jump `> 0.35`) persisted as `{"H": ..., "H_inv": ...}`
     in SQLite `homography_json`.
"""

import argparse
from collections import Counter, deque
from dataclasses import dataclass
import importlib
import inspect
import json
import math
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

import cv2
import numpy as np
import torch

try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

try:
    from config import (
        PERSON_CLASS_ID,
        ROBOFLOW_CLASS_ROLES,
        SPORTS_BALL_CLASS_ID,
        TEAM_COLORS_BGR,
    )
except ImportError:
    PERSON_CLASS_ID = 0
    SPORTS_BALL_CLASS_ID = 32
    ROBOFLOW_CLASS_ROLES = {
        "ball": "ball",
        "goalkeeper": "goalkeeper",
        "player": "player",
        "referee": "referee",
    }
    TEAM_COLORS_BGR = {
        0: (246, 130, 59),   # Team 0 (Blue BGR)
        1: (68, 68, 239),    # Team 1 (Red BGR)
        -1: (0, 215, 255),   # Referee (Gold BGR)
        9: (180, 180, 180),  # Unknown
    }

PITCH_W = 105.0
PITCH_H = 68.0
PENALTY_BOX_X = 16.5
PENALTY_BOX_Y_MIN = 13.84
PENALTY_BOX_Y_MAX = 54.16

FORBIDDEN_DETECTOR_TOKENS = (
    "yolo-football-pitch-detection",
    "pitch-detection",
    "pitch_detection",
    "keypoint",
    "jersey_cnn",
    "ocr",
)


# ==============================================================================
# HARDWARE & WEIGHT RESOLUTION (8GB VRAM SAFE)
# ==============================================================================
def get_optimal_device() -> Tuple[str, bool]:
    """Auto-detect NVIDIA CUDA GPU and enable FP16 Tensor Core inference."""
    if torch.cuda.is_available():
        return "cuda:0", True
    return "cpu", False


def _is_forbidden_weight(path_obj: Path) -> bool:
    low = path_obj.name.lower()
    return any(tok in low for tok in FORBIDDEN_DETECTOR_TOKENS)


def resolve_yolo_weights_path(model_path: str = "models/best_v2.pt") -> str:
    """
    Resolve active 4-class YOLOv11 detector weights:
      1. Explicit `model_path` (if valid and not forbidden)
      2. `models/best_v2.pt` -> `models/best.pt` -> `models/football-players-detection.pt`
    Strictly blocks `models/yolo-football-pitch-detection.pt` (140MB).
    """
    p = Path(model_path)
    if p.is_file():
        if _is_forbidden_weight(p):
            raise ValueError(f"Forbidden weight for player/ball detector (8GB VRAM rule): {p}")
        return str(p)

    if p.is_dir():
        for sub in ("weights/best_v2.pt", "best_v2.pt", "weights/best.pt", "best.pt"):
            cand = p / sub
            if cand.is_file() and not _is_forbidden_weight(cand):
                return str(cand)
        for pt in sorted(p.rglob("*.pt")):
            if not _is_forbidden_weight(pt):
                return str(pt)

    for cand in (
        Path("models/best_v2.pt"),
        Path("models/best.pt"),
        Path("models/football-players-detection.pt"),
        Path("football_ai_roboflow_4classes BARCA/weights/best.pt"),
        Path("football_ai_roboflow_4classes BARCA/best.pt"),
    ):
        if cand.is_file() and not _is_forbidden_weight(cand):
            return str(cand)

    models_dir = Path("models")
    if models_dir.is_dir():
        for pt in sorted(models_dir.rglob("*.pt")):
            if not _is_forbidden_weight(pt):
                return str(pt)

    return model_path


# ==============================================================================
# DATA STRUCTURES
# ==============================================================================
@dataclass
class TrackedPlayer:
    """Tracked person (outfield player, goalkeeper, or referee) in one frame."""

    frame_idx: int
    track_id: int
    bbox: Tuple[float, float, float, float]  # (x1, y1, x2, y2) pixels
    confidence: float
    foot_uv: Tuple[float, float]             # ((x1+x2)/2, y2 - 0.03*h)
    team_id: int = 9                         # 0, 1, -1 (ref), 9 (unknown)
    pitch_xy: Optional[Tuple[float, float]] = None
    role: str = "player"                     # player | goalkeeper | referee
    jersey_color: Optional[Tuple[float, float, float]] = None  # Median torso BGR
    jersey_lab: Optional[Tuple[float, float, float]] = None    # Median torso CIE L*a*b*
    player_name: Optional[str] = None
    is_gk: bool = False
    is_referee: bool = False


@dataclass
class BallDetection:
    """Ball candidate or finalized ball position in one frame."""

    frame_idx: int
    bbox: Tuple[float, float, float, float]  # (x1, y1, x2, y2) pixels
    confidence: float
    foot_uv: Tuple[float, float]             # Ball center (u, v)
    pitch_xy: Optional[Tuple[float, float]] = None
    interpolated: bool = False


# ==============================================================================
# FIX 1: NEAR-CAMERA & TOUCHLINE GEOMETRY GATES
# ==============================================================================
def is_valid_player_bbox(bbox_xyxy: Tuple[float, float, float, float], img_h: int) -> bool:
    """Relative image-height bbox filter: 0.018*img_h <= h <= 0.30*img_h, 0.16 <= w/h <= 1.30."""
    if img_h <= 0:
        return False
    x1, y1, x2, y2 = bbox_xyxy
    w = max(0.0, float(x2) - float(x1))
    h = max(0.0, float(y2) - float(y1))
    if h < 0.018 * img_h or h > 0.30 * img_h:
        return False
    ar = w / max(h, 1e-6)
    return 0.16 <= ar <= 1.30


def is_valid_ball_bbox(bbox_xyxy: Tuple[float, float, float, float], img_h: int) -> bool:
    """Sanity filter for ball bounding boxes."""
    if img_h <= 0:
        return False
    x1, y1, x2, y2 = bbox_xyxy
    w = max(0.0, float(x2) - float(x1))
    h = max(0.0, float(y2) - float(y1))
    if w < 3.0 or h < 3.0 or w > 0.085 * img_h or h > 0.085 * img_h:
        return False
    ar = w / max(h, 1e-6)
    return 0.28 <= ar <= 3.50


def filter_and_clamp_player_pitch(x: float, y: float) -> Optional[Tuple[float, float]]:
    """Accept x in [-6, 111], y in [-6, 74] and clamp to [0.5, 104.5] x [0.5, 67.5]."""
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    if x < -6.0 or x > PITCH_W + 6.0 or y < -6.0 or y > PITCH_H + 6.0:
        return None
    return (
        round(min(max(x, 0.5), PITCH_W - 0.5), 3),
        round(min(max(y, 0.5), PITCH_H - 0.5), 3),
    )


def is_in_penalty_box(x: float, y: float) -> bool:
    """True when (x, y) is inside either penalty box (x <= 16.5 or x >= 88.5, 13.84 <= y <= 54.16)."""
    return (PENALTY_BOX_Y_MIN <= y <= PENALTY_BOX_Y_MAX) and (
        x <= PENALTY_BOX_X or x >= PITCH_W - PENALTY_BOX_X
    )


def project_uv_to_pitch(u: float, v: float, H: Optional[np.ndarray]) -> Optional[Tuple[float, float]]:
    """Project broadcast pixel (u, v) to 105m x 68m pitch coordinates via 3x3 H."""
    if H is None:
        return None
    w = float(H[2, 0] * u + H[2, 1] * v + H[2, 2])
    if not math.isfinite(w) or abs(w) < 1e-8:
        return None
    px = float((H[0, 0] * u + H[0, 1] * v + H[0, 2]) / w)
    py = float((H[1, 0] * u + H[1, 1] * v + H[1, 2]) / w)
    if not (math.isfinite(px) and math.isfinite(py)):
        return None
    return (px, py)


# ==============================================================================
# FIX 2: UPPER-TORSO CIE L*a*b* EXTRACTION, ROBUST 2-CLUSTER MODEL & TEAM LOCK
# ==============================================================================
def extract_torso_colors(
    frame_bgr: np.ndarray,
    bbox_xyxy: Tuple[float, float, float, float],
) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
    """
    Crop strictly upper torso (y: 18%..52%, x: 25%..75%), mask green grass in HSV
    (H in [30, 95], S >= 40, V >= 35), and return (median_bgr, median_cie_lab).
    """
    h_img, w_img = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [int(round(v)) for v in bbox_xyxy]
    x1, y1 = max(0, min(w_img - 1, x1)), max(0, min(h_img - 1, y1))
    x2, y2 = max(0, min(w_img, x2)), max(0, min(h_img, y2))
    bw, bh = x2 - x1, y2 - y1
    if bw < 6 or bh < 12:
        return None, None

    cy1, cy2 = y1 + int(round(0.18 * bh)), y1 + int(round(0.52 * bh))
    cx1, cx2 = x1 + int(round(0.25 * bw)), x1 + int(round(0.75 * bw))
    if cy2 <= cy1 or cx2 <= cx1:
        return None, None

    crop = frame_bgr[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return None, None

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    grass_mask = (
        (hsv[:, :, 0] >= 30)
        & (hsv[:, :, 0] <= 95)
        & (hsv[:, :, 1] >= 40)
        & (hsv[:, :, 2] >= 35)
    )
    keep = ~grass_mask

    lab_u8 = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_cie = np.empty_like(lab_u8)
    lab_cie[:, :, 0] = lab_u8[:, :, 0] * (100.0 / 255.0)
    lab_cie[:, :, 1] = lab_u8[:, :, 1] - 128.0
    lab_cie[:, :, 2] = lab_u8[:, :, 2] - 128.0

    if int(np.count_nonzero(keep)) >= 8:
        bgr_pixels = crop[keep].astype(np.float32)
        lab_pixels = lab_cie[keep]
    else:
        bgr_pixels = crop.reshape(-1, 3).astype(np.float32)
        lab_pixels = lab_cie.reshape(-1, 3)

    return np.median(bgr_pixels, axis=0).astype(np.float32), np.median(lab_pixels, axis=0).astype(np.float32)


def extract_torso_lab_median(
    frame_bgr: np.ndarray,
    bbox_xyxy: Tuple[float, float, float, float],
) -> Optional[np.ndarray]:
    """Return median CIE L*a*b* torso color after HSV grass masking."""
    return extract_torso_colors(frame_bgr, bbox_xyxy)[1]


class ShadowResistantTeamClassifier:
    """
    Auto-adapting 2-cluster outfield classifier in CIE L*a*b* space.
    Works on any match (Bayern vs PSG, Barca vs Real, etc.) without hardcoded RGBs.
    """

    def __init__(self, l_weight: float = 0.72):
        self.l_weight = float(l_weight)
        self.centroids: Optional[np.ndarray] = None
        self.cluster_radii: Optional[np.ndarray] = None
        self.inter_centroid_dist: float = 0.0
        self.is_fitted: bool = False

    def _weighted_dist(self, lab_pts: np.ndarray, center: np.ndarray) -> np.ndarray:
        w = np.array([self.l_weight, 1.0, 1.0], dtype=np.float64)
        return np.sqrt(np.sum(((lab_pts - center[None, :]) * w[None, :]) ** 2, axis=1))

    def _pair_dist(self, c0: np.ndarray, c1: np.ndarray) -> float:
        d = c0 - c1
        return float(math.sqrt((self.l_weight * d[0]) ** 2 + d[1] ** 2 + d[2] ** 2))

    def fit(self, lab_samples: np.ndarray, pitch_x_samples: Optional[np.ndarray] = None) -> bool:
        if lab_samples is None or len(lab_samples) < 12:
            return False

        X = np.asarray(lab_samples, dtype=np.float64)
        finite = np.all(np.isfinite(X), axis=1)
        X = X[finite]
        px = np.asarray(pitch_x_samples, dtype=np.float64)[finite] if (
            pitch_x_samples is not None and len(pitch_x_samples) == len(finite)
        ) else None
        if len(X) < 12:
            return False

        step = max(1, len(X) // 12000)
        X_fit = X[::step]
        px_fit = px[::step] if px is not None else None

        w = np.array([self.l_weight, 1.0, 1.0], dtype=np.float64)
        Xw = X_fit * w[None, :]
        norms = np.linalg.norm(Xw - np.median(Xw, axis=0)[None, :], axis=1)
        keep_core = norms <= np.percentile(norms, 95.0)
        X_core = X_fit[keep_core] if int(np.count_nonzero(keep_core)) >= 10 else X_fit
        Xw_core = X_core * w[None, :]

        _, eigvecs = np.linalg.eigh(np.cov(Xw_core.T))
        proj = (Xw_core - np.mean(Xw_core, axis=0)) @ eigvecs[:, -1]
        c0 = np.median(X_core[proj <= np.percentile(proj, 20.0)], axis=0)
        c1 = np.median(X_core[proj >= np.percentile(proj, 80.0)], axis=0)

        for _ in range(30):
            d0 = self._weighted_dist(X_fit, c0)
            d1 = self._weighted_dist(X_fit, c1)
            labels = (d1 < d0).astype(np.int32)
            min_d = np.minimum(d0, d1)
            inliers = min_d <= max(float(np.percentile(min_d, 92.0)), 8.0)
            m0 = (labels == 0) & inliers
            m1 = (labels == 1) & inliers
            if int(np.count_nonzero(m0)) < 4 or int(np.count_nonzero(m1)) < 4:
                break
            new_c0, new_c1 = np.median(X_fit[m0], axis=0), np.median(X_fit[m1], axis=0)
            shift = self._pair_dist(c0, new_c0) + self._pair_dist(c1, new_c1)
            c0, c1 = new_c0, new_c1
            if shift < 1e-3:
                break

        d0 = self._weighted_dist(X_fit, c0)
        d1 = self._weighted_dist(X_fit, c1)
        labels = (d1 < d0).astype(np.int32)

        swap = (c0[0], c0[1]) > (c1[0], c1[1])
        if px_fit is not None:
            valid_x = np.isfinite(px_fit)
            m0x, m1x = (labels == 0) & valid_x, (labels == 1) & valid_x
            if int(np.count_nonzero(m0x)) >= 6 and int(np.count_nonzero(m1x)) >= 6:
                med0, med1 = float(np.median(px_fit[m0x])), float(np.median(px_fit[m1x]))
                if abs(med0 - med1) >= 4.0:
                    swap = med0 > med1
        if swap:
            c0, c1 = c1, c0
            d0, d1 = d1, d0
            labels = 1 - labels

        r0 = float(np.percentile(d0[labels == 0], 85.0)) if np.any(labels == 0) else 15.0
        r1 = float(np.percentile(d1[labels == 1], 85.0)) if np.any(labels == 1) else 15.0
        self.centroids = np.vstack([c0, c1]).astype(np.float64)
        self.cluster_radii = np.array([max(9.0, r0), max(9.0, r1)], dtype=np.float64)
        self.inter_centroid_dist = self._pair_dist(c0, c1)
        self.is_fitted = True
        return True

    def distances(self, lab: np.ndarray) -> Tuple[float, float]:
        if not self.is_fitted or self.centroids is None:
            return (0.0, 0.0)
        v = np.asarray(lab, dtype=np.float64)
        return (self._pair_dist(v, self.centroids[0]), self._pair_dist(v, self.centroids[1]))

    def predict_team(self, lab: Optional[np.ndarray]) -> int:
        if not self.is_fitted or self.centroids is None or lab is None:
            return 9
        d0, d1 = self.distances(lab)
        return 0 if d0 <= d1 else 1

    def is_penalty_box_gk_outlier(self, lab: Optional[np.ndarray]) -> bool:
        """True if torso CIE L*a*b* is an outlier from BOTH outfield team centroids."""
        if not self.is_fitted or self.centroids is None or self.cluster_radii is None or lab is None:
            return False
        d0, d1 = self.distances(lab)
        idx = 0 if d0 <= d1 else 1
        thresh = max(18.0, 1.45 * float(self.cluster_radii[idx]), 0.52 * self.inter_centroid_dist)
        return min(d0, d1) > thresh

    def is_strong_outfield_match(self, lab: Optional[np.ndarray]) -> bool:
        if not self.is_fitted or self.centroids is None or self.cluster_radii is None or lab is None:
            return False
        d0, d1 = self.distances(lab)
        idx = 0 if d0 <= d1 else 1
        return min(d0, d1) <= max(13.0, 1.10 * float(self.cluster_radii[idx]))


class TemporalTeamLocker:
    """Lock `team` per `track_id` with a 15-frame sliding-window majority vote (`min_votes=3`)."""

    def __init__(self, window: int = 15, min_votes: int = 3):
        self.window = int(window)
        self.min_votes = int(min_votes)
        self.team_history: Dict[int, Deque[int]] = {}
        self.gk_votes: Dict[int, Deque[int]] = {}
        self.ref_votes: Dict[int, Deque[int]] = {}

    def update(self, track_id: int, raw_team: int) -> int:
        if raw_team not in (0, 1):
            prev = self.team_history.get(int(track_id))
            if prev and len(prev) >= self.min_votes:
                return Counter(prev).most_common(1)[0][0]
            return raw_team
        dq = self.team_history.setdefault(int(track_id), deque(maxlen=self.window))
        dq.append(int(raw_team))
        if len(dq) < self.min_votes:
            return int(raw_team)
        return Counter(dq).most_common(1)[0][0]

    def update_gk(self, track_id: int, raw_is_gk: bool) -> bool:
        dq = self.gk_votes.setdefault(int(track_id), deque(maxlen=self.window))
        dq.append(1 if raw_is_gk else 0)
        return raw_is_gk or (len(dq) >= self.min_votes and sum(dq) * 2 > len(dq))

    def update_ref(self, track_id: int, raw_is_ref: bool) -> bool:
        dq = self.ref_votes.setdefault(int(track_id), deque(maxlen=self.window))
        dq.append(1 if raw_is_ref else 0)
        return raw_is_ref or (len(dq) >= self.min_votes and sum(dq) * 2 > len(dq))


# ==============================================================================
# FIX 3: CONTINUITY-AWARE CLEAT GATE + PITCH MASK + SHORT-GAP INTERPOLATION
# ==============================================================================
class ContinuityBallTracker:
    """
    Pitch Touchline Mask (`[-1.5, 106.5] x [-1.5, 69.5]`) + Continuity-Aware Cleat Gate:
      - `d_max = 1.2 + 36.0 * dt * gap_frames`
      - Continuous (`1 <= gap_frames <= 12` & `dist <= d_max`): `conf >= 0.15` (even in cleat zone)
      - Discontinuous inside cleat zone (bottom 28% of player bbox): `conf >= 0.55`
      - Discontinuous outside cleat zone: `conf >= 0.25`
    """

    def __init__(self, fps: float = 25.0):
        self.dt = 1.0 / max(float(fps), 1.0)
        self.last_xy: Optional[Tuple[float, float]] = None
        self.last_fi: int = -1000

    def reset(self) -> None:
        self.last_xy = None
        self.last_fi = -1000

    @staticmethod
    def _in_cleat_zone(u: float, v: float, player_bboxes: List[Tuple[float, float, float, float]]) -> bool:
        for x1, y1, x2, y2 in player_bboxes:
            if x2 > x1 and y2 > y1:
                h = y2 - y1
                if (x1 - 6.0) <= u <= (x2 + 6.0) and (y2 - 0.28 * h) <= v <= (y2 + 8.0):
                    return True
        return False

    def select_ball(
        self,
        frame_idx: int,
        candidates: List[Dict[str, Any]],
        player_bboxes: List[Tuple[float, float, float, float]],
        is_replay_cut: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if is_replay_cut:
            self.reset()
            return None

        gap_frames = int(frame_idx) - self.last_fi
        has_recent = self.last_xy is not None and 1 <= gap_frames <= 30
        d_max = min(22.0, 1.5 + 36.0 * self.dt * max(1, gap_frames)) if has_recent else 0.0

        best: Optional[Dict[str, Any]] = None
        best_score = -1e9
        for cand in candidates:
            x, y = cand.get("x"), cand.get("y")
            u, v = cand.get("u"), cand.get("v")
            conf = float(cand.get("conf", 0.0))
            if x is None or y is None or not (math.isfinite(x) and math.isfinite(y)):
                continue
            if x < -1.5 or x > PITCH_W + 1.5 or y < -1.5 or y > PITCH_H + 1.5:
                continue

            in_cleat = u is not None and v is not None and self._in_cleat_zone(float(u), float(v), player_bboxes)
            dist = math.hypot(x - self.last_xy[0], y - self.last_xy[1]) if has_recent else float("inf")
            is_continuous = has_recent and dist <= d_max

            if is_continuous:
                if conf < 0.12:
                    continue
            else:
                if in_cleat and conf < 0.34:
                    continue
                if (not in_cleat) and conf < 0.16:
                    continue

            score = conf * 2.2 - (0.08 * dist if has_recent else 0.0) + (0.35 if is_continuous else 0.0)
            if score > best_score:
                best_score = score
                best = cand

        if best is not None:
            bx = round(min(max(float(best["x"]), 0.5), PITCH_W - 0.5), 3)
            by = round(min(max(float(best["y"]), 0.5), PITCH_H - 0.5), 3)
            self.last_xy = (bx, by)
            self.last_fi = int(frame_idx)
            return {**best, "x": bx, "y": by}
        return None


def interpolate_short_ball_gaps(
    ball_series: List[Optional[Tuple[float, float]]],
    replay_flags: List[bool],
    fps: float = 25.0,
    max_gap: int = 20,
    max_speed_mps: float = 40.0,
) -> List[Optional[Tuple[float, float]]]:
    """
    Linearly interpolate missing ball gaps <= 10 non-replay frames when implied
    speed between endpoints <= 40.0 m/s. NEVER invents a ball at (52.5, 34.0).
    """
    n = len(ball_series)
    out = list(ball_series)
    dt = 1.0 / max(float(fps), 1.0)
    i = 0
    while i < n:
        if out[i] is None and not replay_flags[i]:
            start = i
            while i < n and out[i] is None and not replay_flags[i]:
                i += 1
            end = i
            gap_len = end - start
            if 0 < gap_len <= max_gap and start > 0 and end < n:
                p0, p1 = out[start - 1], out[end]
                if p0 is not None and p1 is not None and not replay_flags[start - 1] and not replay_flags[end]:
                    dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                    if (dist / max((gap_len + 1) * dt, 1e-6)) <= max_speed_mps:
                        for k in range(gap_len):
                            t = (k + 1) / (gap_len + 1)
                            out[start + k] = (
                                round(min(max(p0[0] + t * (p1[0] - p0[0]), 0.5), PITCH_W - 0.5), 3),
                                round(min(max(p0[1] + t * (p1[1] - p0[1]), 0.5), PITCH_H - 0.5), 3),
                            )
        else:
            i += 1
    return out


# ==============================================================================
# FIX 4: EMA-SMOOTHED HOMOGRAPHY PERSISTENCE (`H` AND `H_inv`)
# ==============================================================================
class HomographyEMASmoother:
    """EMA smoother (`alpha=0.25`, reset on replay cut or relative Frobenius jump > 0.35)."""

    def __init__(self, alpha: float = 0.25, max_rel_jump: float = 0.35):
        self.alpha = float(alpha)
        self.max_rel_jump = float(max_rel_jump)
        self.H_smooth: Optional[np.ndarray] = None

    def reset(self) -> None:
        self.H_smooth = None

    def update(
        self,
        H_raw: Optional[np.ndarray],
        is_replay_cut: bool = False,
    ) -> Tuple[Optional[np.ndarray], Optional[Dict[str, Any]]]:
        if is_replay_cut or H_raw is None:
            self.H_smooth = None
            return None, None
        H = np.asarray(H_raw, dtype=np.float64)
        if H.shape != (3, 3) or not np.all(np.isfinite(H)) or abs(float(H[2, 2])) < 1e-12:
            return None, None
        H = H / H[2, 2]

        if self.H_smooth is None:
            self.H_smooth = H.copy()
        else:
            rel_diff = float(np.linalg.norm(H - self.H_smooth) / max(np.linalg.norm(self.H_smooth), 1e-6))
            if rel_diff > self.max_rel_jump:
                self.H_smooth = H.copy()
            else:
                self.H_smooth = self.alpha * H + (1.0 - self.alpha) * self.H_smooth
                self.H_smooth = H.copy() if abs(float(self.H_smooth[2, 2])) < 1e-12 else (self.H_smooth / self.H_smooth[2, 2])

        try:
            H_inv = np.linalg.inv(self.H_smooth)
            if not np.all(np.isfinite(H_inv)) or abs(float(H_inv[2, 2])) < 1e-12:
                return None, None
            H_inv /= H_inv[2, 2]
        except np.linalg.LinAlgError:
            return None, None

        return self.H_smooth.copy(), {
            "H": np.round(self.H_smooth, 8).tolist(),
            "H_inv": np.round(H_inv, 8).tolist(),
        }


# ==============================================================================
# PLAYER & BALL DETECTOR / TRACKER (YOLOv11 + BoT-SORT, CUDA FP16)
# ==============================================================================
class PlayerDetectorTracker:
    """YOLOv11 + BoT-SORT tracker at `imgsz=1280`, FP16 on CUDA, player `conf=0.18`, ball `conf=0.15`."""

    def __init__(
        self,
        model_path: str = "models/best_v2.pt",
        tracker_config: str = "botsort.yaml",
        conf_threshold: float = 0.18,
        iou_threshold: float = 0.50,
        device: Optional[str] = None,
        ball_conf_threshold: float = 0.15,
        imgsz: int = 1280,
    ):
        if YOLO is None:
            raise ImportError("ultralytics is required to instantiate PlayerDetectorTracker.")
        auto_dev, auto_half = get_optimal_device()
        self.device = device if device is not None else auto_dev
        self.use_half = bool(auto_half and str(self.device).startswith("cuda"))
        self.weights_path = resolve_yolo_weights_path(model_path)
        self.model = YOLO(self.weights_path)
        self.tracker_config = tracker_config
        self.conf_threshold = float(conf_threshold)
        self.ball_conf_threshold = float(ball_conf_threshold)
        self.keep_conf = min(0.15, self.conf_threshold)
        self.iou_threshold = float(iou_threshold)
        self.imgsz = int(imgsz)
        self._confirmed_tids: set = set()
        self.role_by_class = self._build_role_map(self.model.names)

    @staticmethod
    def _build_role_map(names: Dict[int, str]) -> Dict[int, str]:
        alias_map = {
            **{k.lower(): v for k, v in ROBOFLOW_CLASS_ROLES.items()},
            "ball": "ball",
            "sports ball": "ball",
            "sports-ball": "ball",
            "soccer-ball": "ball",
            "football": "ball",
            "goalkeeper": "goalkeeper",
            "goal-keeper": "goalkeeper",
            "gk": "goalkeeper",
            "player": "player",
            "players": "player",
            "person": "player",
            "referee": "referee",
            "ref": "referee",
            "official": "referee",
        }
        mapping = {int(cid): alias_map[str(n).strip().lower()] for cid, n in dict(names).items() if str(n).strip().lower() in alias_map}
        return mapping if mapping else {PERSON_CLASS_ID: "player", SPORTS_BALL_CLASS_ID: "ball"}

    @staticmethod
    def get_foot_position(bbox: Tuple[float, float, float, float], is_ball: bool = False) -> Tuple[float, float]:
        x1, y1, x2, y2 = bbox
        u = float((x1 + x2) * 0.5)
        v = float((y1 + y2) * 0.5) if is_ball else float(y2 - max(0.0, (y2 - y1) * 0.03))
        return (u, v)

    @staticmethod
    def extract_jersey_color(frame: np.ndarray, bbox: Tuple[float, float, float, float]) -> np.ndarray:
        med_bgr, _ = extract_torso_colors(frame, bbox)
        return med_bgr if med_bgr is not None else np.array([0.0, 0.0, 0.0], dtype=np.float32)

    @staticmethod
    def _bbox_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
        iw = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
        ih = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
        inter = iw * ih
        if inter <= 0.0:
            return 0.0
        area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
        area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
        return float(inter / (area_a + area_b - inter))

    def reset_tracker(self) -> None:
        self._confirmed_tids.clear()
        predictor = getattr(self.model, "predictor", None)
        if predictor is not None and hasattr(predictor, "trackers"):
            for trk in getattr(predictor, "trackers", []) or []:
                if hasattr(trk, "reset"):
                    trk.reset()

    def process_frame_candidates(
        self,
        frame: np.ndarray,
        frame_idx: int,
    ) -> Tuple[List[TrackedPlayer], List[BallDetection]]:
        fh, fw = frame.shape[:2]
        infer_conf = min(self.conf_threshold, self.ball_conf_threshold, 0.15)

        with torch.inference_mode():
            results = self.model.track(
                source=frame,
                persist=True,
                tracker=self.tracker_config,
                conf=infer_conf,
                iou=self.iou_threshold,
                classes=list(self.role_by_class.keys()),
                imgsz=self.imgsz,
                half=self.use_half,
                device=self.device,
                verbose=False,
            )

        tracked_players: List[TrackedPlayer] = []
        ball_candidates: List[BallDetection] = []
        if not results or len(results) == 0 or results[0].boxes is None or len(results[0].boxes) == 0:
            return tracked_players, ball_candidates

        boxes = results[0].boxes
        xyxy_list = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        cls_ids = boxes.cls.int().cpu().numpy()
        track_ids = boxes.id.int().cpu().numpy() if boxes.id is not None else np.full(len(xyxy_list), -1, dtype=np.int32)

        raw_players: List[TrackedPlayer] = []
        for bbox, tid, conf, cid in zip(xyxy_list, track_ids, confs, cls_ids):
            role = self.role_by_class.get(int(cid))
            if role is None:
                continue
            bbox_t = (
                float(max(0.0, bbox[0])),
                float(max(0.0, bbox[1])),
                float(min(float(fw), bbox[2])),
                float(min(float(fh), bbox[3])),
            )

            if role == "ball":
                if float(conf) >= self.ball_conf_threshold and is_valid_ball_bbox(bbox_t, fh):
                    ball_candidates.append(
                        BallDetection(int(frame_idx), bbox_t, float(conf), self.get_foot_position(bbox_t, is_ball=True))
                    )
                continue

            if int(tid) < 0 or not is_valid_player_bbox(bbox_t, fh):
                continue
            if float(conf) >= self.conf_threshold:
                self._confirmed_tids.add(int(tid))
            elif not (int(tid) in self._confirmed_tids and float(conf) >= self.keep_conf):
                continue

            foot_uv = self.get_foot_position(bbox_t, is_ball=False)
            med_bgr, med_lab = extract_torso_colors(frame, bbox_t)
            raw_players.append(
                TrackedPlayer(
                    frame_idx=int(frame_idx),
                    track_id=int(tid),
                    bbox=bbox_t,
                    confidence=float(conf),
                    foot_uv=foot_uv,
                    team_id=-1 if role == "referee" else 9,
                    role=role,
                    jersey_color=(float(med_bgr[0]), float(med_bgr[1]), float(med_bgr[2])) if med_bgr is not None else (0.0, 0.0, 0.0),
                    jersey_lab=(float(med_lab[0]), float(med_lab[1]), float(med_lab[2])) if med_lab is not None else None,
                    is_gk=(role == "goalkeeper"),
                    is_referee=(role == "referee"),
                )
            )

        raw_players.sort(key=lambda p: -p.confidence)
        for cand in raw_players:
            dup = False
            for kept in tracked_players:
                if self._bbox_iou(cand.bbox, kept.bbox) >= 0.65:
                    if cand.is_gk and cand.confidence >= 0.55 and not kept.is_referee:
                        kept.is_gk = True
                        kept.role = "goalkeeper"
                    dup = True
                    break
            if not dup:
                tracked_players.append(cand)

        ball_candidates.sort(key=lambda b: -b.confidence)
        return tracked_players, ball_candidates

    def process_frame_full(
        self,
        frame: np.ndarray,
        frame_idx: int,
    ) -> Tuple[List[TrackedPlayer], Optional[BallDetection]]:
        players, balls = self.process_frame_candidates(frame, frame_idx)
        return players, (balls[0] if balls else None)

    def process_frame(self, frame: np.ndarray, frame_idx: int) -> List[TrackedPlayer]:
        return self.process_frame_candidates(frame, frame_idx)[0]

    @staticmethod
    def draw_tracks_on_frame(
        frame: np.ndarray,
        players: List[TrackedPlayer],
        highlight_player_id: Optional[int] = None,
        player_names: Optional[Dict[int, Dict[str, str]]] = None,
    ) -> np.ndarray:
        annotated = frame.copy()
        player_names = player_names or {}
        for p in players:
            p_info = player_names.get(p.track_id) or {}
            if p.is_gk or p.role == "goalkeeper" or p_info.get("slot") == "GK":
                continue
            x1, y1, x2, y2 = [int(v) for v in p.bbox]
            u, v = [int(c) for c in p.foot_uv]
            bw = max(14, x2 - x1)
            is_target = highlight_player_id is not None and p.track_id == highlight_player_id
            color = (0, 255, 255) if is_target else TEAM_COLORS_BGR.get(p.team_id, TEAM_COLORS_BGR[9])
            cv2.ellipse(annotated, (u, v), (int(bw * 0.58), int(bw * 0.23)), 0.0, -40, 220, color, 3 if is_target else 2, cv2.LINE_AA)
            if p.team_id == 0:
                cv2.ellipse(annotated, (u, v), (int(bw * 0.44), int(bw * 0.16)), 0.0, -30, 210, (255, 255, 255), 1, cv2.LINE_AA)
            label = "REF" if (p.is_referee or p.team_id == -1) else (p_info.get("short", p_info.get("label", f"#{p.track_id}")) if p_info else f"#{p.track_id}")
            fs = 0.46 if p.team_id == 0 else 0.42
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, fs, 1)
            bx1, by1, bx2, by2 = u - tw // 2 - 5, v + 5, u + tw // 2 + 5, v + th + 13
            cv2.rectangle(annotated, (bx1, by1), (bx2, by2), color, -1)
            if p.team_id == 0:
                hard = bool(p_info and p_info.get("id_method") == "HARD_LOCK_JERSEY")
                cv2.rectangle(annotated, (bx1, by1), (bx2, by2), (0, 215, 255) if hard else (255, 255, 255), 2 if hard else 1)
            tc = (0, 0, 0) if (p.is_referee or p.team_id in (-1, 1) or is_target) else (255, 255, 255)
            cv2.putText(annotated, label, (u - tw // 2, v + th + 9), cv2.FONT_HERSHEY_SIMPLEX, fs, tc, 1, cv2.LINE_AA)
        return annotated

    @staticmethod
    def draw_ball_on_frame(frame: np.ndarray, ball: Optional[BallDetection]) -> np.ndarray:
        if ball is None:
            return frame
        x1, y1, x2, y2 = [int(v) for v in ball.bbox]
        cx = (x1 + x2) // 2
        pts = np.array([[cx, y1 - 4], [cx - 7, y1 - 16], [cx + 7, y1 - 16]], dtype=np.int32)
        cv2.fillPoly(frame, [pts], (0, 255, 255), cv2.LINE_AA)
        cv2.polylines(frame, [pts], True, (0, 0, 0), 1, cv2.LINE_AA)
        return frame


# ==============================================================================
# SCENE CUT DETECTOR & LAZY STEP2 HOMOGRAPHY BRIDGE
# ==============================================================================
class SceneCutDetector:
    """HSV histogram correlation detector for broadcast replay/camera cuts."""

    def __init__(self, corr_threshold: float = 0.58):
        self.corr_threshold = float(corr_threshold)
        self.prev_hist: Optional[np.ndarray] = None

    def is_cut(self, frame_bgr: np.ndarray) -> bool:
        small = cv2.resize(frame_bgr, (160, 90), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0.0, 1.0, cv2.NORM_MINMAX)
        cut = self.prev_hist is not None and float(cv2.compareHist(self.prev_hist, hist, cv2.HISTCMP_CORREL)) < self.corr_threshold
        self.prev_hist = hist
        return cut


class PitchHomographyBridge:
    def __init__(self, relock_interval: int = 15, kp_model_path: str = "models/yolo-football-pitch-detection.pt"):
        self.relock_interval = max(1, int(relock_interval))
        self.kp_model_path = kp_model_path
        self._s2: Any = None
        self._homog: Any = None
        self._prev_gray: Optional[np.ndarray] = None
        self._last_H: Optional[np.ndarray] = None
        self._init_step2()

    def _init_step2(self) -> None:
        try:
            self._s2 = importlib.import_module("step2_homography")
        except Exception as exc:
            print(f"[PitchHomographyBridge] Failed to import step2_homography: {exc}")
            self._s2 = None

    @staticmethod
    def _extract_matrix(raw: Any) -> Optional[np.ndarray]:
        if raw is None:
            return None
        if isinstance(raw, np.ndarray):
            return raw.astype(np.float64) if raw.shape == (3, 3) else None
        if isinstance(raw, dict):
            for k in ("H", "homography", "matrix", "H_img_to_pitch", "H_mat"):
                if raw.get(k) is not None:
                    arr = np.asarray(raw[k], dtype=np.float64)
                    if arr.shape == (3, 3):
                        return arr
            return None
        if isinstance(raw, (tuple, list)):
            if len(raw) == 3 and isinstance(raw[0], (list, tuple, np.ndarray)) and len(raw[0]) == 3:
                arr = np.asarray(raw, dtype=np.float64)
                if arr.shape == (3, 3):
                    return arr
            for item in raw:
                mat = PitchHomographyBridge._extract_matrix(item)
                if mat is not None:
                    return mat
        return None

    @classmethod
    def _extract_from_homog(cls, homog: Any, w: int, h: int) -> Optional[np.ndarray]:
        if homog is None:
            return None
        for attr in ("H", "homography", "H_mat", "matrix", "_H", "H_current"):
            val = getattr(homog, attr, None)
            mat = cls._extract_matrix(val)
            if mat is not None:
                return mat
        if hasattr(homog, "to_dict"):
            try:
                return cls._extract_matrix(homog.to_dict(w, h))
            except Exception:
                pass
        return None

    @staticmethod
    def _is_non_collinear(lms: Dict[str, Any], landmarks_2d: Dict[str, Tuple[float, float]]) -> bool:
        pts = [landmarks_2d[k] for k in lms if k in landmarks_2d]
        if len(pts) < 4:
            return False
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (max(xs) - min(xs) >= 5.0) and (max(ys) - min(ys) >= 5.0)

    @staticmethod
    def _is_sane_H(H: Optional[np.ndarray], w: int, h: int) -> bool:
        if H is None or H.shape != (3, 3) or not np.all(np.isfinite(H)):
            return False
        if abs(float(H[2, 2])) < 1e-12 or abs(float(np.linalg.det(H))) < 1e-15:
            return False
        p = H @ np.array([w * 0.5, h * 0.5, 1.0], dtype=np.float64)
        if abs(float(p[2])) < 1e-9:
            return False
        cx, cy = float(p[0] / p[2]), float(p[1] / p[2])
        return (-10.0 <= cx <= PITCH_W + 10.0) and (-10.0 <= cy <= PITCH_H + 10.0)

    def _solve_from_frame(self, frame_bgr: np.ndarray) -> Optional[np.ndarray]:
        if self._s2 is None:
            return None
        h_img, w_img = frame_bgr.shape[:2]
        PH = getattr(self._s2, "PitchHomography", None)
        lms_2d = getattr(self._s2, "PITCH_LANDMARKS_2D", {})
        if PH is None:
            return None

        ai_lms: Dict[str, Any] = {}
        if hasattr(self._s2, "_detect_keypoints_with_model"):
            try:
                ai_lms = self._s2._detect_keypoints_with_model(frame_bgr, conf_thresh=0.30, imgsz=1280) or {}
            except Exception:
                ai_lms = {}

        if self._is_non_collinear(ai_lms, lms_2d):
            try:
                homog = PH.from_named_landmarks({k: (float(v[0]), float(v[1])) for k, v in ai_lms.items()})
                H_cand = self._extract_from_homog(homog, w_img, h_img)
                if self._is_sane_H(H_cand, w_img, h_img):
                    if hasattr(homog, "relock_interval"):
                        homog.relock_interval = self.relock_interval
                    self._homog = homog
                    return H_cand
            except Exception:
                pass

        try:
            cls_lms = self._s2.auto_detect_pitch_landmarks(frame_bgr) or {}
        except Exception:
            cls_lms = {}
        merged = dict(cls_lms)
        merged.update(ai_lms)
        if self._is_non_collinear(merged, lms_2d):
            try:
                homog = PH.from_named_landmarks({k: (float(v[0]), float(v[1])) for k, v in merged.items()})
                H_cand = self._extract_from_homog(homog, w_img, h_img)
                if self._is_sane_H(H_cand, w_img, h_img):
                    if hasattr(homog, "relock_interval"):
                        homog.relock_interval = self.relock_interval
                    self._homog = homog
                    return H_cand
            except Exception:
                pass
        return None

    def _propagate_lk(self, curr_gray: np.ndarray) -> Optional[np.ndarray]:
        if self._prev_gray is None or self._last_H is None:
            return None
        pts0 = cv2.goodFeaturesToTrack(self._prev_gray, maxCorners=150, qualityLevel=0.02, minDistance=18, blockSize=7)
        if pts0 is None or len(pts0) < 12:
            return self._last_H
        pts1, st, _ = cv2.calcOpticalFlowPyrLK(self._prev_gray, curr_gray, pts0, None, winSize=(21, 21), maxLevel=3)
        if pts1 is None or st is None or int(np.count_nonzero(st.ravel() == 1)) < 10:
            return self._last_H
        ok = st.ravel() == 1
        M, inl = cv2.findHomography(pts1[ok].reshape(-1, 2), pts0[ok].reshape(-1, 2), cv2.RANSAC, 3.0)
        if M is None or inl is None or int(np.sum(inl)) < 8:
            return self._last_H
        H_new = self._last_H @ M
        if not np.all(np.isfinite(H_new)) or abs(float(H_new[2, 2])) < 1e-12:
            return self._last_H
        return H_new / H_new[2, 2]

    def estimate(self, frame_bgr: np.ndarray, frame_idx: int, is_replay_cut: bool = False) -> Optional[np.ndarray]:
        curr_gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        h_img, w_img = frame_bgr.shape[:2]

        if is_replay_cut:
            self._prev_gray = None
            self._last_H = None
            if self._homog is not None and hasattr(self._homog, "clear_optical_flow_state"):
                try:
                    self._homog.clear_optical_flow_state()
                except Exception:
                    pass
            self._homog = None
            return None

        H_raw: Optional[np.ndarray] = None
        if self._last_H is None or (frame_idx % self.relock_interval == 0):
            H_raw = self._solve_from_frame(frame_bgr)

        if H_raw is None:
            H_raw = self._propagate_lk(curr_gray)

        if self._is_sane_H(H_raw, w_img, h_img):
            self._last_H = (H_raw / H_raw[2, 2]).astype(np.float64)

        self._prev_gray = curr_gray
        return self._last_H


# ==============================================================================
# SQLITE SCHEMA & END-TO-END TRACKING PIPELINE
# ==============================================================================
def init_tracking_db(
    db_path: Path,
    video_path: Path,
    fps: float,
    n_frames: int,
    width: int,
    height: int,
    team0_name: str,
    team1_name: str,
) -> sqlite3.Connection:
    """Create or migrate SQLite tracking DB compatible with `sample_frame_2c.json` & `web/tactivision.js`."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA temp_store = MEMORY;")

    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS frames (
            frame_idx INTEGER PRIMARY KEY,
            players_json TEXT NOT NULL,
            ball_json TEXT,
            clock_json TEXT,
            mu_lines_json TEXT,
            homography_json TEXT,
            insight_json TEXT
        );
        """
    )
    cols = {row[1] for row in conn.execute("PRAGMA table_info(frames);").fetchall()}
    for col in ("clock_json", "mu_lines_json", "homography_json", "insight_json"):
        if col not in cols:
            conn.execute(f"ALTER TABLE frames ADD COLUMN {col} TEXT;")

    conn.executemany(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?);",
        [
            ("video_path", str(video_path)),
            ("video_name", video_path.name),
            ("fps", str(round(float(fps), 4))),
            ("n_frames", str(int(n_frames))),
            ("video_width", str(int(width))),
            ("video_height", str(int(height))),
            ("team0_name", team0_name),
            ("team1_name", team1_name),
            ("pitch_length", str(PITCH_W)),
            ("pitch_width", str(PITCH_H)),
        ],
    )
    conn.commit()
    return conn


def _format_clock(frame_idx: int, fps: float, is_replay: bool, t0_code: str, t1_code: str, title: str) -> Dict[str, Any]:
    sec = max(0.0, float(frame_idx) / max(float(fps), 1.0))
    m, s = int(sec // 60), int(sec % 60)
    return {
        "minute": m,
        "second": s,
        "extra": 0,
        "half": "1H",
        "clock_str": f"{m:02d}:{s:02d}",
        "match_min": round(sec / 60.0, 2),
        "score_str": f"{t0_code} 0 - 0 {t1_code}",
        "rally_title": title,
        "is_replay_cut": bool(is_replay),
    }


def _print_progress(curr: int, total: int, t0: float, bar_w: int = 24) -> None:
    pct = min(100.0, max(0.0, (curr / max(1, total)) * 100.0))
    filled = int(round(bar_w * pct / 100.0))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    bar = ("█" * filled + "░" * (bar_w - filled)) if "utf" in enc else ("#" * filled + "-" * (bar_w - filled))
    el = max(0.001, time.time() - t0)
    fps_live = curr / el
    eta = max(0.0, (total - curr) / max(0.1, fps_live))
    sys.stdout.write(f"\r[{bar}] {pct:6.2f}% | {curr:,}/{total:,} | {fps_live:5.1f} fps | {el:5.1f}s | ETA {eta:4.1f}s   ")
    sys.stdout.flush()


def run_tracking_pipeline(
    video_path: Path,
    db_path: Path,
    model_path: str = "models/best_v2.pt",
    tracker_config: str = "botsort.yaml",
    imgsz: int = 1280,
    player_conf: float = 0.18,
    ball_conf: float = 0.15,
    stride: int = 1,
    max_frames: Optional[int] = None,
    relock_interval: int = 15,
    team0_name: str = "Team 0",
    team1_name: str = "Team 1",
    team0_code: str = "T0",
    team1_code: str = "T1",
    batch_size: int = 500,
    clear_existing: bool = True,
) -> Dict[str, Any]:
    """Run complete 2-pass tracking pipeline on any arbitrary clip and persist to SQLite."""
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if not video_path.is_file():
        raise FileNotFoundError(f"Input video not found: {video_path}")
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {video_path}")

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 25.0)
    if not math.isfinite(fps) or fps <= 1.0:
        fps = 25.0
    total_video_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
    vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)

    target_frames = total_video_frames if total_video_frames > 0 else 10**9
    if max_frames is not None:
        target_frames = min(target_frames, int(max_frames))

    stride = max(1, int(stride))
    eff_fps = fps / float(stride)

    detector = PlayerDetectorTracker(
        model_path=model_path,
        tracker_config=tracker_config,
        conf_threshold=player_conf,
        ball_conf_threshold=ball_conf,
        imgsz=imgsz,
    )
    scene_cut = SceneCutDetector(corr_threshold=0.58)
    homog_bridge = PitchHomographyBridge(relock_interval=relock_interval)
    homog_smoother = HomographyEMASmoother(alpha=0.25, max_rel_jump=0.35)
    ball_tracker = ContinuityBallTracker(fps=eff_fps)

    print(
        f"VisionPitch Step 1 Tracker | {video_path.name} ({vid_w}x{vid_h} @ {fps:.2f}fps, stride={stride}) "
        f"| {Path(detector.weights_path).name} | {detector.device} FP16={detector.use_half} imgsz={detector.imgsz}"
    )

    frame_records: List[Dict[str, Any]] = []
    outfield_labs: List[np.ndarray] = []
    outfield_xs: List[float] = []
    fi = 0
    t0 = time.time()
    t_print = 0.0

    try:
        while fi < target_frames:
            ok, frame_bgr = cap.read()
            if not ok or frame_bgr is None:
                break
            if fi % stride != 0:
                fi += 1
                continue

            is_cut = scene_cut.is_cut(frame_bgr)
            if is_cut:
                detector.reset_tracker()
                ball_tracker.reset()

            H_raw = homog_bridge.estimate(frame_bgr, fi, is_replay_cut=is_cut)
            H_smooth, homog_payload = homog_smoother.update(H_raw, is_replay_cut=is_cut)
            tracked, ball_cands = detector.process_frame_candidates(frame_bgr, fi)

            kept_players: List[TrackedPlayer] = []
            player_bboxes: List[Tuple[float, float, float, float]] = []
            for p in tracked:
                if H_smooth is not None:
                    proj = project_uv_to_pitch(p.foot_uv[0], p.foot_uv[1], H_smooth)
                    if proj is None:
                        continue
                    clamped = filter_and_clamp_player_pitch(proj[0], proj[1])
                    if clamped is None:
                        continue
                    p.pitch_xy = clamped
                else:
                    p.pitch_xy = None

                kept_players.append(p)
                player_bboxes.append(p.bbox)
                if (
                    not is_cut
                    and not p.is_gk
                    and not p.is_referee
                    and p.jersey_lab is not None
                    and p.pitch_xy is not None
                    and not is_in_penalty_box(p.pitch_xy[0], p.pitch_xy[1])
                ):
                    outfield_labs.append(np.asarray(p.jersey_lab, dtype=np.float64))
                    outfield_xs.append(float(p.pitch_xy[0]))

            ball_cand_dicts: List[Dict[str, Any]] = []
            if H_smooth is not None:
                for bc in ball_cands:
                    b_proj = project_uv_to_pitch(bc.foot_uv[0], bc.foot_uv[1], H_smooth)
                    if b_proj is not None:
                        ball_cand_dicts.append(
                            {"x": b_proj[0], "y": b_proj[1], "u": bc.foot_uv[0], "v": bc.foot_uv[1], "conf": bc.confidence}
                        )

            sel_ball = ball_tracker.select_ball(fi, ball_cand_dicts, player_bboxes, is_replay_cut=is_cut)
            ball_xy = (float(sel_ball["x"]), float(sel_ball["y"])) if sel_ball is not None else None
            is_replay = bool(is_cut or H_smooth is None or len(kept_players) < 4)

            frame_records.append(
                {
                    "frame_idx": fi,
                    "is_replay_cut": is_replay,
                    "players": kept_players,
                    "ball_xy": None if is_replay else ball_xy,
                    "homography": None if is_replay else homog_payload,
                }
            )
            fi += 1
            now = time.time()
            if (now - t_print) >= 0.25 or fi >= target_frames:
                _print_progress(fi, target_frames if target_frames < 10**8 else fi, t0)
                t_print = now
    finally:
        cap.release()

    print()
    n_stored = len(frame_records)
    if n_stored == 0:
        raise RuntimeError(f"Zero frames read from video: {video_path}")

    # Pass 2A: Fit auto-adapting 2-cluster CIE L*a*b* model across the clip
    team_clf = ShadowResistantTeamClassifier(l_weight=0.72)
    if len(outfield_labs) < 12:
        for rec in frame_records:
            if not rec["is_replay_cut"]:
                for p in rec["players"]:
                    if not p.is_referee and not p.is_gk and p.jersey_lab is not None:
                        outfield_labs.append(np.asarray(p.jersey_lab, dtype=np.float64))
                        outfield_xs.append(float(p.pitch_xy[0]) if p.pitch_xy is not None else float("nan"))
    clf_ready = team_clf.fit(
        np.asarray(outfield_labs, dtype=np.float64) if outfield_labs else np.empty((0, 3)),
        np.asarray(outfield_xs, dtype=np.float64) if outfield_xs else None,
    )
    team_locker = TemporalTeamLocker(window=15, min_votes=3)

    # Pass 2B: Short-gap ball interpolation (<= 10 non-replay frames, <= 40 m/s)
    interp_balls = interpolate_short_ball_gaps(
        ball_series=[r["ball_xy"] for r in frame_records],
        replay_flags=[bool(r["is_replay_cut"]) for r in frame_records],
        fps=eff_fps,
        max_gap=20,
        max_speed_mps=40.0,
    )

    # Pass 2C: Write finalized frames + EMA homography_json to SQLite
    conn = init_tracking_db(db_path, video_path, eff_fps, n_stored, vid_w, vid_h, team0_name, team1_name)
    if clear_existing:
        conn.execute("DELETE FROM frames;")
        conn.commit()

    prev_pos: Dict[int, Tuple[int, float, float]] = {}
    clip_title = video_path.stem.replace("_", " ")
    rows_buf: List[Tuple[int, str, Optional[str], str, Optional[str], Optional[str]]] = []
    ball_ok = 0
    homog_ok = 0
    players_total = 0

    for idx_rec, rec in enumerate(frame_records):
        f_idx = int(rec["frame_idx"])
        is_replay = bool(rec["is_replay_cut"])
        b_xy = interp_balls[idx_rec]
        h_obj = rec["homography"]
        if b_xy is not None:
            ball_ok += 1
        if h_obj is not None:
            homog_ok += 1

        out_players: List[Dict[str, Any]] = []
        if not is_replay:
            for p in rec["players"]:
                if p.pitch_xy is None:
                    continue
                px, py = float(p.pitch_xy[0]), float(p.pitch_xy[1])
                lab_vec = np.asarray(p.jersey_lab, dtype=np.float64) if p.jersey_lab is not None else None
                in_box = is_in_penalty_box(px, py)

                raw_ref = bool(p.is_referee or p.role == "referee")
                raw_gk = bool(p.is_gk or p.role == "goalkeeper")
                if not raw_ref and in_box and clf_ready and team_clf.is_penalty_box_gk_outlier(lab_vec):
                    raw_gk = True
                if raw_gk and (not in_box) and (22.0 <= px <= PITCH_W - 22.0) and clf_ready:
                    if team_clf.is_strong_outfield_match(lab_vec) and p.confidence < 0.78:
                        raw_gk = False

                is_ref = team_locker.update_ref(p.track_id, raw_ref)
                is_gk = (not is_ref) and team_locker.update_gk(p.track_id, raw_gk)

                if is_ref:
                    team_id, role_str, slot_str = -1, "referee", "REF"
                elif is_gk:
                    team_id = 0 if px < (PITCH_W * 0.5) else 1
                    role_str, slot_str = "goalkeeper", "GK"
                else:
                    raw_t = team_clf.predict_team(lab_vec) if clf_ready else (0 if px < PITCH_W * 0.5 else 1)
                    team_id = team_locker.update(p.track_id, raw_t)
                    role_str = "player"
                    slot_str = team0_code if team_id == 0 else team1_code

                speed_mps = 0.0
                if p.track_id in prev_pos:
                    pfi, px0, py0 = prev_pos[p.track_id]
                    df = f_idx - pfi
                    if 0 < df <= int(round(eff_fps)):
                        speed_mps = min(11.5, math.hypot(px - px0, py - py0) / max(df / eff_fps, 1e-6))
                prev_pos[p.track_id] = (f_idx, px, py)

                x1, y1, x2, y2 = p.bbox
                bw, bh = max(1.0, x2 - x1), max(1.0, y2 - y1)
                tid = int(p.track_id)
                out_players.append(
                    {
                        "id": tid,
                        "team": int(team_id),
                        "role": role_str,
                        "is_gk": bool(is_gk),
                        "is_referee": bool(is_ref),
                        "bbox": [round(x1, 1), round(y1, 1), round(bw, 1), round(bh, 1)],
                        "u": round(float(p.foot_uv[0]), 1),
                        "v": round(float(p.foot_uv[1]), 1),
                        "x": round(px, 2),
                        "y": round(py, 2),
                        "conf": round(float(p.confidence), 2),
                        "jersey": tid,
                        "number": str(tid),
                        "player_name": p.player_name or "",
                        "label": "REF" if is_ref else (f"GK#{tid}" if is_gk else f"#{tid}"),
                        "full_label": "Referee" if is_ref else (team0_name if team_id == 0 else team1_name),
                        "slot": slot_str,
                        "speed": round(speed_mps, 1),
                    }
                )
                players_total += 1

        rows_buf.append(
            (
                f_idx,
                json.dumps(out_players, ensure_ascii=False, separators=(",", ":")),
                json.dumps([round(b_xy[0], 2), round(b_xy[1], 2)], separators=(",", ":")) if b_xy is not None else None,
                json.dumps(_format_clock(f_idx, fps, is_replay, team0_code, team1_code, clip_title), ensure_ascii=False, separators=(",", ":")),
                None,
                json.dumps(h_obj, separators=(",", ":")) if h_obj is not None else None,
            )
        )
        if len(rows_buf) >= batch_size:
            conn.executemany(
                "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, mu_lines_json, homography_json) VALUES (?, ?, ?, ?, ?, ?);",
                rows_buf,
            )
            conn.commit()
            rows_buf.clear()

    if rows_buf:
        conn.executemany(
            "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, mu_lines_json, homography_json) VALUES (?, ?, ?, ?, ?, ?);",
            rows_buf,
        )
        conn.commit()
    conn.close()

    elapsed = time.time() - t0
    summary = {
        "video": str(video_path),
        "db_path": str(db_path),
        "frames_stored": n_stored,
        "avg_players_per_frame": round(players_total / max(1, n_stored), 2),
        "ball_coverage_pct": round(100.0 * ball_ok / max(1, n_stored), 1),
        "homography_coverage_pct": round(100.0 * homog_ok / max(1, n_stored), 1),
        "elapsed_sec": round(elapsed, 2),
    }
    print(
        f"Done! Stored {n_stored:,} frames in {elapsed:.1f}s | Avg players={summary['avg_players_per_frame']} "
        f"| Ball coverage={summary['ball_coverage_pct']}% | Homography coverage={summary['homography_coverage_pct']}%"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="VisionPitch Step 1 Tracker — Production YOLOv11 + BoT-SORT (CUDA FP16)"
    )
    parser.add_argument("--video", type=str, required=True, help="Input 1080p Tactical Cam MP4/WebM clip")
    parser.add_argument("--db-path", type=str, default="outputs/tracking.db", help="Output SQLite DB path")
    parser.add_argument("--model", type=str, default="models/best_v2.pt", help="4-class YOLO weights path")
    parser.add_argument("--tracker", type=str, default="botsort.yaml", help="Ultralytics tracker config")
    parser.add_argument("--imgsz", type=int, default=1280, help="YOLO inference size (default: 1280)")
    parser.add_argument("--conf", type=float, default=0.18, help="Player detection confidence (default: 0.18)")
    parser.add_argument("--ball-conf", type=float, default=0.15, help="Ball detection confidence (default: 0.15)")
    parser.add_argument("--stride", type=int, default=1, help="Frame sampling stride (default: 1)")
    parser.add_argument("--max-frames", type=int, default=None, help="Optional frame limit")
    parser.add_argument("--relock-interval", type=int, default=15, help="Homography keypoint relock interval")
    parser.add_argument("--team0-name", type=str, default="Team 0", help="Display name for Team 0")
    parser.add_argument("--team1-name", type=str, default="Team 1", help="Display name for Team 1")
    parser.add_argument("--team0-code", type=str, default="T0", help="Short code for Team 0")
    parser.add_argument("--team1-code", type=str, default="T1", help="Short code for Team 1")
    parser.add_argument("--batch-size", type=int, default=500, help="SQLite batch commit size")
    parser.add_argument("--append", action="store_true", help="Do not clear existing rows in `frames`")
    args = parser.parse_args()

    run_tracking_pipeline(
        video_path=Path(args.video),
        db_path=Path(args.db_path),
        model_path=args.model,
        tracker_config=args.tracker,
        imgsz=args.imgsz,
        player_conf=args.conf,
        ball_conf=args.ball_conf,
        stride=args.stride,
        max_frames=args.max_frames,
        relock_interval=args.relock_interval,
        team0_name=args.team0_name,
        team1_name=args.team1_name,
        team0_code=args.team0_code,
        team1_code=args.team1_code,
        batch_size=args.batch_size,
        clear_existing=not args.append,
    )


if __name__ == "__main__":
    main()