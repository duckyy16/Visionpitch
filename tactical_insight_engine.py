# -*- coding: utf-8 -*-
"""
VisionPitch
TACTICAL INSIGHT ENGINE (CPU-Only | Pure NumPy / SciPy / SQLite)
================================================================
Drop-in, production-ready `tactical_insight_engine.py` aligned with the upgraded
`step1_tracker.py`, `sample_frame_2c.json`, and `web/tactivision.js`.

Core Deterministic Guarantees (ZERO Fake Metrics):
  1. Strict Outfield-Only Geometry: excludes every player where `is_gk`,
     `is_referee`, `role`/`cls` in goalkeeper/referee, `slot` in GK/REF, or
     `team not in (0, 1)` BEFORE computing Convex Hulls, WIDTH, LENGTH,
     SHAPE AREA, SPACING, 3-line formation, and Defensive Lines.
  2. 4-Frame Ball Velocity Carrier Lock: confirms `carrier` ONLY when
     `not is_replay_cut`, `ball is not None`, nearest outfield player
     `dist <= 2.2m`, 4-frame ball velocity `<= 11.5 m/s`, sustained for
     `>= 3` consecutive frames (releases after 3 missed frames or immediately
     on replay cut). Whenever unconfirmed, `carrier = None`,
     `in_possession_team = None`, and `passing.lanes = []`.
  3. Accurate Grass Projection via Saved `homography_json["H_inv"]`: projects
     `hull_xy -> hull_uv`, passing lane `from_uv`/`to_uv`, pressing arrows
     `from_uv`/`to_uv`, defensive line segments, and free space pockets with
     direct player `(u, v)` fallback when `H_inv` is unavailable.
  4. End-of-Run QA Audit Summary: prints real metrics & anomaly flags directly
     from the enriched SQLite database (zero hardcoded values).

STRICT CPU-ONLY MODULE: NEVER imports PyTorch or YOLO weights.
"""

import argparse
from collections import Counter, deque
import json
import math
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import ConvexHull

try:
    from config import (
        BASE_DIR,
        FIVE_CHANNEL_NAMES,
        FIVE_VERTICAL_CHANNELS_Y,
        PITCH_LENGTH,
        PITCH_WIDTH,
    )
except ImportError:
    BASE_DIR = Path(__file__).resolve().parent
    PITCH_LENGTH = 105.0
    PITCH_WIDTH = 68.0
    FIVE_VERTICAL_CHANNELS_Y = [0.0, 13.84, 24.84, 43.16, 54.16, 68.0]
    FIVE_CHANNEL_NAMES = [
        "Left Wing",
        "Left Half-Space",
        "Center",
        "Right Half-Space",
        "Right Wing",
    ]

# ---------------------------------------------------------------------------
# Constants (Match Geometry, 4-Frame Carrier Lock & Tactical Thresholds)
# ---------------------------------------------------------------------------
DEFAULT_DB_PATH = BASE_DIR / "outputs" / "tracking.db"
H2_KICKOFF_FRAME = 71375

BALL_X_MIN = 0.5
BALL_X_MAX = PITCH_LENGTH - 0.5
BALL_Y_MIN = 0.5
BALL_Y_MAX = PITCH_WIDTH - 0.5

# 4-Frame Ball Velocity Carrier Lock Thresholds
CARRIER_BALL_WINDOW = 4
CARRIER_MAX_DIST_M = 2.2
CARRIER_MAX_BALL_SPEED_MPS = 11.5
CARRIER_LOCK_FRAMES = 3
CARRIER_RELEASE_MISS_FRAMES = 3
TRANSITION_WINDOW_SEC = 4.5

# Passing Evaluation Thresholds
PASS_MIN_DIST_M = 4.0
PASS_MAX_DIST_M = 52.0
PASS_BASE_INTERCEPT_RADIUS_M = 1.6
PASS_SLOPE_INTERCEPT_RADIUS = 0.14

# Pressing Thresholds
PRESSER_RADIUS_M = 5.5
UNDER_PRESSURE_NEAR_M = 4.0
UNDER_PRESSURE_DOUBLE_M = 6.0
PRESS_ARROW_MAX_M = 7.5

# Free Space Grid (19 x 11 = 209 candidate points over [10..95]m x [6..62]m)
_SPACE_GRID_X = np.linspace(10.0, 95.0, 19, dtype=np.float64)
_SPACE_GRID_Y = np.linspace(6.0, 62.0, 11, dtype=np.float64)
_SPACE_XX, _SPACE_YY = np.meshgrid(_SPACE_GRID_X, _SPACE_GRID_Y)
SPACE_CANDIDATES_XY = np.column_stack([_SPACE_XX.ravel(), _SPACE_YY.ravel()])
FREE_SPACE_MIN_CLEARANCE_M = 6.0

GK_REF_TOKENS = frozenset({"goalkeeper", "goal-keeper", "gk", "referee", "ref", "official"})


# ---------------------------------------------------------------------------
# Deterministic 16x12 Expected Threat (xT) Grid (Pure NumPy SPADL 105x68m)
# ---------------------------------------------------------------------------
def _build_xt_grid_16x12() -> np.ndarray:
    """Iterative Markov Expected Threat surface (attacking Left 0m -> Right 105m)."""
    l_cells, w_cells = 16, 12
    xs = (np.arange(l_cells) + 0.5) * (PITCH_LENGTH / l_cells)
    ys = (np.arange(w_cells) + 0.5) * (PITCH_WIDTH / w_cells)
    xx, yy = np.meshgrid(xs, ys)

    dist_to_goal = np.hypot(PITCH_LENGTH - xx, 34.0 - yy)
    central_factor = np.exp(-((yy - 34.0) ** 2) / (2.0 * (14.5 ** 2)))

    p_scoring = np.clip(0.42 * np.exp(-dist_to_goal / 13.5) * (0.55 + 0.45 * central_factor), 0.001, 0.38)
    p_shot = np.clip(0.36 * np.exp(-dist_to_goal / 16.0) * (0.50 + 0.50 * central_factor), 0.002, 0.32)
    p_move = np.clip(0.96 - p_shot, 0.55, 0.96)

    coords = np.column_stack([xx.ravel(), yy.ravel()])
    goal_xy = np.array([PITCH_LENGTH, 34.0], dtype=np.float64)
    d_goal = np.linalg.norm(coords - goal_xy[None, :], axis=1)
    step_dist = np.linalg.norm(coords[None, :, :] - coords[:, None, :], axis=2)
    prog_gain = d_goal[:, None] - d_goal[None, :]

    trans_w = np.exp(-((step_dist - 14.0) ** 2) / (2.0 * (13.0 ** 2))) * np.exp(
        np.clip(prog_gain / 18.0, -0.8, 1.4)
    )
    np.fill_diagonal(trans_w, 0.0)
    t_mat = np.divide(trans_w, np.maximum(1e-9, trans_w.sum(axis=1, keepdims=True))) * 0.86

    shot_payoff = (p_shot * p_scoring).ravel()
    move_vec = p_move.ravel()
    xt = np.zeros(l_cells * w_cells, dtype=np.float64)
    for _ in range(30):
        xt_next = shot_payoff + move_vec * (t_mat @ xt)
        if float(np.max(np.abs(xt_next - xt))) < 1e-5:
            xt = xt_next
            break
        xt = xt_next
    return xt.reshape(w_cells, l_cells)


XT_GRID_16X12 = _build_xt_grid_16x12()


def lookup_xt(att_x: float, att_y: float) -> float:
    """Lookup Expected Threat value for attacking-normalized pitch coordinates."""
    gx = int(np.clip(att_x / (PITCH_LENGTH / 16.0), 0, 15))
    gy = int(np.clip(att_y / (PITCH_WIDTH / 12.0), 0, 11))
    return float(XT_GRID_16X12[gy, gx])


# ---------------------------------------------------------------------------
# Pure Geometry, Outfield Filtering & Homography Projection Helpers
# ---------------------------------------------------------------------------
def _team_defends_left(team: int, half: int) -> bool:
    """1H: Team 0 defends Left (x=0), Team 1 defends Right (x=105); flipped in 2H."""
    return (team == 0) if half == 1 else (team == 1)


def _to_attacking_xy(x: float, y: float, team: int, half: int) -> Tuple[float, float]:
    """Normalize coordinates so `team` always attacks Left (0m) -> Right (105m)."""
    if _team_defends_left(team, half):
        return x, y
    return PITCH_LENGTH - x, PITCH_WIDTH - y


def _is_illegal_center_spot_ball(ball_raw: object) -> bool:
    """Detect legacy fake center-spot placeholder `(52.5, 34.0)`."""
    bx, by = _parse_ball_raw_xy(ball_raw)
    if bx is None or by is None:
        return False
    return abs(bx - 52.5) < 0.02 and abs(by - 34.0) < 0.02


def _parse_ball_raw_xy(ball_raw: object) -> Tuple[Optional[float], Optional[float]]:
    if ball_raw is None:
        return None, None
    try:
        if isinstance(ball_raw, (list, tuple)) and len(ball_raw) >= 2:
            bx, by = float(ball_raw[0]), float(ball_raw[1])
        elif isinstance(ball_raw, dict) and "x" in ball_raw and "y" in ball_raw:
            bx, by = float(ball_raw["x"]), float(ball_raw["y"])
        else:
            return None, None
    except (TypeError, ValueError):
        return None, None
    if not (math.isfinite(bx) and math.isfinite(by)):
        return None, None
    return bx, by


def _sanitize_ball(ball_raw: object) -> Optional[Tuple[float, float]]:
    """Parse real in-play ball `[bx, by]`; reject `(52.5, 34.0)` placeholders & out-of-bounds."""
    bx, by = _parse_ball_raw_xy(ball_raw)
    if bx is None or by is None:
        return None
    if abs(bx - 52.5) < 0.02 and abs(by - 34.0) < 0.02:
        return None
    if not (BALL_X_MIN <= bx <= BALL_X_MAX and BALL_Y_MIN <= by <= BALL_Y_MAX):
        return None
    return (bx, by)


def _extract_h_inv(homog_obj: Optional[dict]) -> Optional[np.ndarray]:
    if not isinstance(homog_obj, dict):
        return None
    h_inv_raw = homog_obj.get("H_inv")
    if h_inv_raw is None:
        return None
    try:
        mat = np.asarray(h_inv_raw, dtype=np.float64)
        if mat.shape == (3, 3) and np.all(np.isfinite(mat)) and abs(float(mat[2, 2])) > 1e-12:
            return mat
    except Exception:
        pass
    return None


def _project_pitch_pts_to_uv(pts_xy: np.ndarray, h_inv: Optional[np.ndarray]) -> Optional[List[List[float]]]:
    """Project (N, 2) pitch meters to broadcast pixel [[u, v], ...] using 3x3 H_inv."""
    if h_inv is None or len(pts_xy) == 0:
        return None
    pts = np.asarray(pts_xy, dtype=np.float64).reshape(-1, 2)
    hom = np.column_stack([pts, np.ones(len(pts), dtype=np.float64)])
    proj = hom @ h_inv.T
    w = proj[:, 2]
    if np.any(np.abs(w) < 1e-6) or not np.all(np.isfinite(proj)):
        return None
    uv = proj[:, :2] / w[:, None]
    if not np.all(np.isfinite(uv)):
        return None
    return [[round(float(u), 1), round(float(v), 1)] for u, v in uv]


def _project_point_uv(
    x: float,
    y: float,
    h_inv: Optional[np.ndarray],
    fallback_u: Optional[float] = None,
    fallback_v: Optional[float] = None,
) -> Optional[List[float]]:
    """
    Project pitch point (x, y) to image (u, v) via saved `H_inv`, falling back
    to the player's direct `(u, v)` coordinates when `H_inv` is absent.
    """
    if h_inv is not None:
        projected = _project_pitch_pts_to_uv(np.array([[x, y]], dtype=np.float64), h_inv)
        if projected is not None:
            return projected[0]
    if fallback_u is not None and fallback_v is not None:
        try:
            fu, fv = float(fallback_u), float(fallback_v)
            if math.isfinite(fu) and math.isfinite(fv):
                return [round(fu, 1), round(fv, 1)]
        except (TypeError, ValueError):
            pass
    return None


def _polygon_area_xy(poly: np.ndarray) -> float:
    x = poly[:, 0]
    y = poly[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _safe_int(val: Any, default: int = -1) -> int:
    try:
        if val is None or isinstance(val, bool):
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_player_label(p: dict) -> str:
    """
    Guarantee a non-empty human-readable label (`#jersey Name` or `#jersey` or `#id`),
    NEVER empty or `undefined`.
    """
    raw_label = str(p.get("label") or "").strip()
    if raw_label and raw_label.lower() not in ("undefined", "none", "null"):
        return raw_label

    jersey = _safe_int(p.get("jersey", p.get("number")), -1)
    pid = _safe_int(p.get("id"), -1)
    name = str(p.get("player_name") or p.get("name") or "").strip()
    if name.lower() in ("undefined", "none", "null"):
        name = ""

    num_tag = f"#{jersey}" if jersey >= 0 else (f"#{pid}" if pid >= 0 else "#0")
    if name:
        short_name = name.split()[-1] if len(name) > 16 else name
        return f"{num_tag} {short_name}"
    return num_tag


def is_goalkeeper_or_ref(p: dict) -> bool:
    """
    STRICT Goalkeeper / Referee exclusion gate:
    Returns True if ANY flag, class, role, slot, or team indicates GK or Referee.
    """
    if not isinstance(p, dict):
        return True
    if bool(p.get("is_gk")) or bool(p.get("is_referee")):
        return True
    team = _safe_int(p.get("team"), -1)
    if team not in (0, 1):
        return True
    role = str(p.get("role", "")).strip().lower()
    slot = str(p.get("slot", "")).strip().upper()
    cls_name = str(p.get("cls", p.get("class_name", ""))).strip().lower()
    if role in GK_REF_TOKENS or cls_name in GK_REF_TOKENS:
        return True
    if slot in ("GK", "REF"):
        return True
    if p.get("x") is None or p.get("y") is None:
        return True
    try:
        x, y = float(p["x"]), float(p["y"])
        if not (math.isfinite(x) and math.isfinite(y)):
            return True
    except (TypeError, ValueError):
        return True
    return False


def _filter_outfield_players(players: List[dict], team: int, half: int) -> List[dict]:
    """
    Return strictly outfield players for `team`:
      1. Exclude all `is_goalkeeper_or_ref(p)` entries.
      2. Exclude any untagged deep goalkeeper outlier isolated inside own penalty
         box (`<= 12.0m` from own goal line, `13.84 <= y <= 54.16`, `>= 6.0m`
         behind the deepest outfield defender).
    """
    team_ps = [p for p in players if _safe_int(p.get("team"), -1) == team and not is_goalkeeper_or_ref(p)]
    if len(team_ps) < 5:
        return team_ps

    defends_left = _team_defends_left(team, half)
    own_dists = [
        (float(p["x"]) if defends_left else (PITCH_LENGTH - float(p["x"])), float(p["y"]), idx)
        for idx, p in enumerate(team_ps)
    ]
    own_dists.sort(key=lambda item: item[0])
    d0, y0, idx0 = own_dists[0]
    d1 = own_dists[1][0]
    if d0 <= 12.0 and (13.84 <= y0 <= 54.16) and (d1 - d0) >= 6.0:
        return [p for i, p in enumerate(team_ps) if i != idx0]
    return team_ps


def _compute_last_defensive_line(
    outfield_players: List[dict],
    team: int,
    half: int,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Compute Last Defensive Line strictly from outfield players (GK excluded):
      - Deepest outfield defender X, or mean of 2 deepest if within 1.5m to suppress jitter.
    Returns `(def_line_x_m, def_line_height_m)`.
    """
    if len(outfield_players) < 2:
        return None, None

    defends_left = _team_defends_left(team, half)
    own_dists = np.sort(
        np.array(
            [
                float(p["x"]) if defends_left else (PITCH_LENGTH - float(p["x"]))
                for p in outfield_players
            ],
            dtype=np.float64,
        )
    )
    d0, d1 = float(own_dists[0]), float(own_dists[1])
    height_m = 0.5 * (d0 + d1) if (d1 - d0) <= 1.5 else d0
    height_m = float(np.clip(height_m, 0.5, PITCH_LENGTH - 0.5))
    line_x_m = height_m if defends_left else (PITCH_LENGTH - height_m)
    return round(line_x_m, 2), round(height_m, 1)


def _estimate_3line_formation(outfield_players: List[dict], team: int, half: int) -> Optional[str]:
    """Deterministic 1D X-gap optimal 3-line clustering on attacking-normalized outfield X."""
    n = len(outfield_players)
    if n < 6:
        return None

    defends_left = _team_defends_left(team, half)
    xs = np.sort(
        np.array(
            [
                float(p["x"]) if defends_left else (PITCH_LENGTH - float(p["x"]))
                for p in outfield_players
            ],
            dtype=np.float64,
        )
    )

    min_def = 3 if n >= 8 else 2
    max_def = min(5, n - 3)
    best_obj = 1e18
    best_tuple: Optional[Tuple[int, int, int]] = None

    for n_def in range(min_def, max_def + 1):
        rem = n - n_def
        min_mid = 2 if rem >= 3 else 1
        max_mid = min(5, rem - 1)
        for n_mid in range(min_mid, max_mid + 1):
            n_att = n - n_def - n_mid
            if n_att < 1 or n_att > 4:
                continue
            g_def = xs[:n_def]
            g_mid = xs[n_def : n_def + n_mid]
            g_att = xs[n_def + n_mid :]
            sse = (
                float(np.sum((g_def - g_def.mean()) ** 2))
                + float(np.sum((g_mid - g_mid.mean()) ** 2))
                + float(np.sum((g_att - g_att.mean()) ** 2))
            )
            gap1 = float(g_mid[0] - g_def[-1])
            gap2 = float(g_att[0] - g_mid[-1])
            obj = sse - 2.5 * (gap1 + gap2)
            if obj < best_obj:
                best_obj = obj
                best_tuple = (n_def, n_mid, n_att)

    return f"{best_tuple[0]}-{best_tuple[1]}-{best_tuple[2]}" if best_tuple is not None else None


def _compute_team_shape(
    outfield_players: List[dict],
    team: int,
    half: int,
    formation_window: Deque[str],
    h_inv: Optional[np.ndarray],
) -> dict:
    """
    Compute Convex Hull (`hull_xy` and `H_inv`-projected `hull_uv` with direct
    player `(u, v)` fallback), area, width, length, spacing, and 15-frame smoothed
    3-line formation strictly from outfield players.
    """
    n = len(outfield_players)
    raw_form = _estimate_3line_formation(outfield_players, team, half)
    if raw_form is not None:
        formation_window.append(raw_form)
    smoothed_lines = Counter(formation_window).most_common(1)[0][0] if formation_window else None

    if n < 2:
        return {
            "n_outfield": n,
            "hull_xy": [],
            "hull_uv": [],
            "shape_area_m2": 0.0,
            "width_m": 0.0,
            "length_m": 0.0,
            "spacing_m": 0.0,
            "centroid_xy": None,
            "lines": smoothed_lines,
        }

    xy = np.array([[float(p["x"]), float(p["y"])] for p in outfield_players], dtype=np.float64)
    uv_direct = np.array(
        [[float(p.get("u", 0.0)), float(p.get("v", 0.0))] for p in outfield_players],
        dtype=np.float64,
    )

    width_m = round(float(xy[:, 1].max() - xy[:, 1].min()), 1)
    length_m = round(float(xy[:, 0].max() - xy[:, 0].min()), 1)
    centroid_xy = [round(float(xy[:, 0].mean()), 2), round(float(xy[:, 1].mean()), 2)]

    diff = xy[:, None, :] - xy[None, :, :]
    dist_mat = np.hypot(diff[:, :, 0], diff[:, :, 1])
    np.fill_diagonal(dist_mat, np.inf)
    spacing_m = round(float(np.mean(np.min(dist_mat, axis=1))), 1)

    hull_xy_list: List[List[float]] = []
    hull_uv_list: List[List[float]] = []
    area_m2 = 0.0
    if n >= 3:
        try:
            hull = ConvexHull(xy)
            verts = hull.vertices
            poly_xy = xy[verts]
            poly_uv_direct = uv_direct[verts]
            area_m2 = round(_polygon_area_xy(poly_xy), 1)
            hull_xy_list = [[round(float(pt[0]), 2), round(float(pt[1]), 2)] for pt in poly_xy]

            # Project hull_xy -> hull_uv via saved H_inv (fallback to direct player u,v)
            proj_uv = _project_pitch_pts_to_uv(poly_xy, h_inv)
            if proj_uv is not None and len(proj_uv) == len(poly_xy):
                hull_uv_list = proj_uv
            else:
                hull_uv_list = [[round(float(pt[0]), 1), round(float(pt[1]), 1)] for pt in poly_uv_direct]
        except Exception:
            area_m2 = 0.0

    return {
        "n_outfield": n,
        "hull_xy": hull_xy_list,
        "hull_uv": hull_uv_list,
        "shape_area_m2": area_m2,
        "width_m": width_m,
        "length_m": length_m,
        "spacing_m": spacing_m,
        "centroid_xy": centroid_xy,
        "lines": smoothed_lines,
    }


def _zone_label_from_xy(att_x: float, att_y: float) -> str:
    third = "Defensive" if att_x < 35.0 else ("Midfield" if att_x < 70.0 else "Final Third")
    ch_idx = int(np.clip(np.searchsorted(FIVE_VERTICAL_CHANNELS_Y, att_y, side="right") - 1, 0, 4))
    return f"{third} — {FIVE_CHANNEL_NAMES[ch_idx]}"


def _detect_free_space_and_overloads(
    outfield_0: List[dict],
    outfield_1: List[dict],
    att_team: int,
    half: int,
    ball_xy: Optional[Tuple[float, float]],
    h_inv: Optional[np.ndarray],
) -> Tuple[List[dict], int, List[dict]]:
    """
    Detect top 1-2 free-space pockets (>= 6.0m clearance from opposing outfield
    defenders) and 5-channel numerical overloads strictly from outfield players.
    """
    att_players = outfield_0 if att_team == 0 else outfield_1
    def_players = outfield_1 if att_team == 0 else outfield_0

    free_spaces: List[dict] = []
    if len(def_players) >= 3:
        def_xy = np.array([[float(p["x"]), float(p["y"])] for p in def_players], dtype=np.float64)
        att_xy = (
            np.array([[float(p["x"]), float(p["y"])] for p in att_players], dtype=np.float64)
            if att_players
            else np.empty((0, 2), dtype=np.float64)
        )

        dx_d = SPACE_CANDIDATES_XY[:, 0:1] - def_xy[None, :, 0]
        dy_d = SPACE_CANDIDATES_XY[:, 1:2] - def_xy[None, :, 1]
        min_def_dist = np.min(np.hypot(dx_d, dy_d), axis=1)

        defends_left = _team_defends_left(att_team, half)
        cand_att_x = SPACE_CANDIDATES_XY[:, 0] if defends_left else (PITCH_LENGTH - SPACE_CANDIDATES_XY[:, 0])
        cand_att_y = SPACE_CANDIDATES_XY[:, 1] if defends_left else (PITCH_WIDTH - SPACE_CANDIDATES_XY[:, 1])

        valid_mask = (min_def_dist >= FREE_SPACE_MIN_CLEARANCE_M) & (cand_att_x >= 32.0) & (cand_att_x <= 94.0)
        valid_indices = np.where(valid_mask)[0]

        if len(valid_indices) > 0:
            scores = np.zeros(len(valid_indices), dtype=np.float64)
            for k, idx_g in enumerate(valid_indices):
                gx, gy = float(SPACE_CANDIDATES_XY[idx_g, 0]), float(SPACE_CANDIDATES_XY[idx_g, 1])
                ax_g, ay_g = float(cand_att_x[idx_g]), float(cand_att_y[idx_g])
                clr = min(16.0, float(min_def_dist[idx_g]))

                xt_val = lookup_xt(ax_g, ay_g)
                ball_bonus = 0.0
                if ball_xy is not None:
                    d_ball = math.hypot(gx - ball_xy[0], gy - ball_xy[1])
                    if 8.0 <= d_ball <= 42.0:
                        ball_bonus = 4.5 * math.exp(-((d_ball - 20.0) ** 2) / (2.0 * (12.0 ** 2)))

                teammate_bonus = 0.0
                if len(att_xy) > 0:
                    d_tm = float(np.min(np.hypot(att_xy[:, 0] - gx, att_xy[:, 1] - gy)))
                    if d_tm <= 14.0:
                        teammate_bonus = 3.5 * (1.0 - d_tm / 14.0)

                scores[k] = clr * 1.15 + xt_val * 38.0 + ball_bonus + teammate_bonus

            selected_pts: List[Tuple[float, float]] = []
            for ord_i in np.argsort(scores)[::-1]:
                idx_g = int(valid_indices[ord_i])
                gx, gy = float(SPACE_CANDIDATES_XY[idx_g, 0]), float(SPACE_CANDIDATES_XY[idx_g, 1])
                if any(math.hypot(gx - sx, gy - sy) < 16.0 for sx, sy in selected_pts):
                    continue
                clr_m = float(min_def_dist[idx_g])
                ax_g, ay_g = float(cand_att_x[idx_g]), float(cand_att_y[idx_g])
                uv_proj = _project_pitch_pts_to_uv(np.array([[gx, gy]], dtype=np.float64), h_inv)
                free_spaces.append(
                    {
                        "x": round(gx, 2),
                        "y": round(gy, 2),
                        "uv": uv_proj[0] if uv_proj else None,
                        "clearance_m": round(clr_m, 1),
                        "radius_m": round(min(10.0, max(5.0, clr_m * 0.72)), 1),
                        "zone_label": _zone_label_from_xy(ax_g, ay_g),
                        "team_opportunity": int(att_team),
                    }
                )
                selected_pts.append((gx, gy))
                if len(free_spaces) >= 2:
                    break

    overload_zones: List[dict] = []
    if att_players and def_players:
        if ball_xy is not None:
            bx = ball_xy[0]
            att_band = [p for p in att_players if abs(float(p["x"]) - bx) <= 28.0]
            def_band = [p for p in def_players if abs(float(p["x"]) - bx) <= 28.0]
        else:
            att_band = att_players
            def_band = def_players

        att_ch = np.zeros(5, dtype=np.int32)
        def_ch = np.zeros(5, dtype=np.int32)
        for p in att_band:
            _, ay = _to_attacking_xy(float(p["x"]), float(p["y"]), att_team, half)
            ci = int(np.clip(np.searchsorted(FIVE_VERTICAL_CHANNELS_Y, ay, side="right") - 1, 0, 4))
            att_ch[ci] += 1
        for p in def_band:
            _, dy = _to_attacking_xy(float(p["x"]), float(p["y"]), att_team, half)
            ci = int(np.clip(np.searchsorted(FIVE_VERTICAL_CHANNELS_Y, dy, side="right") - 1, 0, 4))
            def_ch[ci] += 1

        for ci in range(5):
            if att_ch[ci] >= 2 and att_ch[ci] > def_ch[ci]:
                overload_zones.append(
                    {
                        "channel": FIVE_CHANNEL_NAMES[ci],
                        "att_players": int(att_ch[ci]),
                        "def_players": int(def_ch[ci]),
                        "advantage": int(att_ch[ci] - def_ch[ci]),
                    }
                )

    return free_spaces, len(overload_zones), overload_zones


# ---------------------------------------------------------------------------
# 4-Frame Ball Velocity Carrier Lock State Machine
# ---------------------------------------------------------------------------
class CarrierVelocityLockEngine:
    """
    Confirms a ball carrier ONLY when:
      - `not is_replay_cut` and `ball_xy is not None`
      - nearest outfield player distance `<= 2.2 m`
      - 4-frame sliding-window ball velocity `<= 11.5 m/s`
      - sustained for `>= 3` consecutive frames (releases after 3 missed frames
        or immediately on replay cut / missing ball).
    """

    def __init__(
        self,
        fps: float = 25.0,
        max_dist_m: float = CARRIER_MAX_DIST_M,
        max_speed_mps: float = CARRIER_MAX_BALL_SPEED_MPS,
        lock_frames: int = CARRIER_LOCK_FRAMES,
        release_miss_frames: int = CARRIER_RELEASE_MISS_FRAMES,
    ):
        self.dt = 1.0 / max(float(fps), 1.0)
        self.max_dist_m = float(max_dist_m)
        self.max_speed_mps = float(max_speed_mps)
        self.lock_frames = int(lock_frames)
        self.release_miss_frames = int(release_miss_frames)

        self.ball_hist: Deque[Tuple[int, float, float]] = deque(maxlen=CARRIER_BALL_WINDOW)
        self.cand_key: Optional[Tuple[int, int, int]] = None
        self.cand_streak: int = 0
        self.locked_key: Optional[Tuple[int, int, int]] = None
        self.miss_streak: int = 0

    def reset(self) -> None:
        self.ball_hist.clear()
        self.cand_key = None
        self.cand_streak = 0
        self.locked_key = None
        self.miss_streak = 0

    @staticmethod
    def _player_key(p: dict) -> Tuple[int, int, int]:
        return (
            _safe_int(p.get("team"), -1),
            _safe_int(p.get("id"), -1),
            _safe_int(p.get("jersey"), -1),
        )

    def update(
        self,
        frame_idx: int,
        ball_xy: Optional[Tuple[float, float]],
        outfield_players: List[dict],
        is_replay_cut: bool = False,
    ) -> Tuple[Optional[dict], str, Optional[float], Optional[float]]:
        """
        Returns `(confirmed_player_dict_or_None, status_str, ball_speed_mps, nearest_dist_m)`.
        `status_str` is `"confirmed"` ONLY when `confirmed_player_dict_or_None is not None`.
        """
        if is_replay_cut:
            self.reset()
            return None, "no confirmed carrier", None, None

        if ball_xy is None:
            self.ball_hist.clear()
            self.cand_key = None
            self.cand_streak = 0
            self.miss_streak += 1
            if self.miss_streak >= self.release_miss_frames:
                self.locked_key = None
            return None, "no confirmed carrier", None, None

        # Reset ball history if there was a large frame jump (> 15 frames)
        if self.ball_hist and (frame_idx - self.ball_hist[-1][0]) > 15:
            self.ball_hist.clear()
        self.ball_hist.append((int(frame_idx), float(ball_xy[0]), float(ball_xy[1])))

        ball_speed_mps: float = 0.0
        if len(self.ball_hist) >= 2:
            f0, x0, y0 = self.ball_hist[0]
            f1, x1, y1 = self.ball_hist[-1]
            span_s = max(1, f1 - f0) * self.dt
            ball_speed_mps = min(45.0, math.hypot(x1 - x0, y1 - y0) / span_s)

        if not outfield_players:
            self.cand_key = None
            self.cand_streak = 0
            self.miss_streak += 1
            if self.miss_streak >= self.release_miss_frames:
                self.locked_key = None
            return None, "no confirmed carrier", round(ball_speed_mps, 2), None

        xy = np.array([[float(p["x"]), float(p["y"])] for p in outfield_players], dtype=np.float64)
        dists = np.hypot(xy[:, 0] - ball_xy[0], xy[:, 1] - ball_xy[1])
        min_idx = int(np.argmin(dists))
        min_dist = float(dists[min_idx])
        nearest = outfield_players[min_idx]
        nearest_key = self._player_key(nearest)

        if min_dist <= self.max_dist_m and ball_speed_mps <= self.max_speed_mps:
            if nearest_key == self.cand_key:
                self.cand_streak += 1
            else:
                self.cand_key = nearest_key
                self.cand_streak = 1

            if self.cand_streak >= self.lock_frames or self.locked_key == nearest_key:
                self.locked_key = nearest_key
                self.miss_streak = 0
                return nearest, "confirmed", round(ball_speed_mps, 2), round(min_dist, 2)

            return None, "tentative", round(ball_speed_mps, 2), round(min_dist, 2)

        # Condition missed on this frame: release lock after 3 consecutive misses
        self.cand_key = None
        self.cand_streak = 0
        self.miss_streak += 1
        if self.miss_streak >= self.release_miss_frames:
            self.locked_key = None
        return None, "no confirmed carrier", round(ball_speed_mps, 2), round(min_dist, 2)


# ---------------------------------------------------------------------------
# Main Stateful Tactical Insight Engine
# ---------------------------------------------------------------------------
class TacticalInsightEngine:
    """Deterministic CPU-only per-frame tactical engine aligned with `web/tactivision.js`."""

    def __init__(self, fps: float = 25.0):
        self.fps = max(1.0, float(fps))
        self.transition_window_frames = int(round(TRANSITION_WINDOW_SEC * self.fps))

        self._last_half: Optional[int] = None
        self._carrier_lock = CarrierVelocityLockEngine(
            fps=self.fps,
            max_dist_m=CARRIER_MAX_DIST_M,
            max_speed_mps=CARRIER_MAX_BALL_SPEED_MPS,
            lock_frames=CARRIER_LOCK_FRAMES,
            release_miss_frames=CARRIER_RELEASE_MISS_FRAMES,
        )
        self._last_confirmed_team: Optional[int] = None
        self._last_turnover_frame: int = -999999

        # 15-frame formation mode windows per team
        self._form_window_0: Deque[str] = deque(maxlen=15)
        self._form_window_1: Deque[str] = deque(maxlen=15)

        # Rolling match pressing accumulators (over confirmed-carrier frames)
        self._confirmed_carrier_frames: int = 0
        self._press_frames: int = 0
        self._under_pressure_frames: int = 0
        self._pressers_sum: int = 0

    def reset_temporal_continuity(self, clear_formations: bool = False) -> None:
        self._carrier_lock.reset()
        self._last_confirmed_team = None
        self._last_turnover_frame = -999999
        if clear_formations:
            self._form_window_0.clear()
            self._form_window_1.clear()

    def _rolling_pressing_snapshot(self) -> dict:
        cf = self._confirmed_carrier_frames
        pf = self._press_frames
        upf = self._under_pressure_frames
        return {
            "pressing_pct": round(100.0 * pf / max(1, cf), 1) if cf > 0 else 0.0,
            "avg_pressers": round(self._pressers_sum / max(1, pf), 2) if pf > 0 else 0.0,
            "press_frames": int(pf),
            "confirmed_carrier_frames": int(cf),
            "under_pressure_pct": round(100.0 * upf / max(1, cf), 1) if cf > 0 else 0.0,
        }

    @staticmethod
    def _empty_passing_payload(status_msg: str = "no confirmed carrier") -> dict:
        return {
            "carrier_status": status_msg,
            "options_count": 0,
            "open_count": 0,
            "blocked_count": 0,
            "open_lanes_pct": 0.0,
            "blocked_pct": 0.0,
            "best_progression_m": 0.0,
            "best_option_score": 0.0,
            "key_receiver": None,
            "lanes": [],
        }

    def _evaluate_passing(
        self,
        carrier: dict,
        outfield_0: List[dict],
        outfield_1: List[dict],
        half: int,
        h_inv: Optional[np.ndarray],
    ) -> dict:
        """
        Vectorized PASSING Engine (runs ONLY when carrier is strictly confirmed):
          - Evaluates every same-team outfield teammate within `4.0m <= d <= 52.0m`.
          - Dynamic interception corridor `r = 1.6m + 0.14 * d` against opposing outfielders.
          - Projects `from_uv`/`to_uv` via `H_inv` with direct `(u, v)` fallback.
        """
        c_team = int(carrier["team"])
        cx, cy = float(carrier["x"]), float(carrier["y"])
        from_uv = [float(carrier["u"]), float(carrier["v"])]
        c_id = int(carrier["id"])
        c_jersey = int(carrier["jersey"])

        att_cx, att_cy = _to_attacking_xy(cx, cy, c_team, half)
        carrier_xt = lookup_xt(att_cx, att_cy)

        same_outfield = outfield_0 if c_team == 0 else outfield_1
        opp_outfield = outfield_1 if c_team == 0 else outfield_0

        teammates = [
            p
            for p in same_outfield
            if not (_safe_int(p.get("id"), -1) == c_id and _safe_int(p.get("jersey"), -2) == c_jersey)
        ]

        opp_xy = (
            np.array([[float(p["x"]), float(p["y"])] for p in opp_outfield], dtype=np.float64)
            if opp_outfield
            else np.empty((0, 2), dtype=np.float64)
        )
        opp_att_x = (
            np.array(
                [_to_attacking_xy(float(p["x"]), float(p["y"]), c_team, half)[0] for p in opp_outfield],
                dtype=np.float64,
            )
            if opp_outfield
            else np.empty(0, dtype=np.float64)
        )

        evaluated: List[dict] = []
        a_pt = np.array([cx, cy], dtype=np.float64)

        for tm in teammates:
            tx, ty = float(tm["x"]), float(tm["y"])
            vx, vy = tx - cx, ty - cy
            d = math.hypot(vx, vy)
            if d < PASS_MIN_DIST_M or d > PASS_MAX_DIST_M:
                continue

            att_tx, att_ty = _to_attacking_xy(tx, ty, c_team, half)
            progression_m = att_tx - att_cx
            target_xt = lookup_xt(att_tx, att_ty)
            xt_gain = max(0.0, target_xt - carrier_xt)

            intercept_r = PASS_BASE_INTERCEPT_RADIUS_M + PASS_SLOPE_INTERCEPT_RADIUS * d
            is_blocked = False
            min_blocker_dist = 99.0
            receiver_clearance_m = 15.0

            if len(opp_xy) > 0:
                receiver_clearance_m = float(np.min(np.hypot(opp_xy[:, 0] - tx, opp_xy[:, 1] - ty)))
                rel_o = opp_xy - a_pt[None, :]
                vec = np.array([vx, vy], dtype=np.float64)
                t_proj = (rel_o @ vec) / (d * d)
                corridor = (t_proj >= 0.06) & (t_proj <= 1.03)
                if np.any(corridor):
                    t_clamped = np.clip(t_proj[corridor], 0.0, 1.0)
                    closest_pts = a_pt[None, :] + t_clamped[:, None] * vec[None, :]
                    perp_dists = np.linalg.norm(opp_xy[corridor] - closest_pts, axis=1)
                    min_blocker_dist = float(np.min(perp_dists))
                    is_blocked = bool(min_blocker_dist <= intercept_r)

            if progression_m > 1.0 and len(opp_att_x) > 0:
                bypassed_opponents = int(
                    np.sum((opp_att_x > (att_cx + 0.5)) & (opp_att_x < (att_tx - 0.5)))
                )
            else:
                bypassed_opponents = 0
            line_break = bool(bypassed_opponents >= 2)

            prog_pts = float(np.clip((progression_m + 5.0) / 35.0, 0.0, 1.0)) * 32.0
            bypass_pts = min(1.0, bypassed_opponents / 4.0) * 26.0 + (6.0 if line_break else 0.0)
            space_pts = float(np.clip((receiver_clearance_m - 1.5) / 8.5, 0.0, 1.0)) * 20.0
            xt_pts = (
                float(np.clip(target_xt / 0.14, 0.0, 1.0)) * 14.0
                + float(np.clip(xt_gain / 0.06, 0.0, 1.0)) * 8.0
            )
            raw_score = min(100.0, max(0.0, prog_pts + bypass_pts + space_pts + xt_pts))
            value_score = round(raw_score * (0.38 if is_blocked else 1.0), 1)

            tm_jersey = _safe_int(tm.get("jersey", tm.get("id")), 0)
            tm_label = _safe_player_label(tm)
            tm_name = str(tm.get("player_name") or tm_label).strip() or tm_label
            to_uv = _project_point_uv(tx, ty, h_inv, tm.get("u"), tm.get("v")) or [0.0, 0.0]

            evaluated.append(
                {
                    "from_xy": [round(cx, 2), round(cy, 2)],
                    "to_xy": [round(tx, 2), round(ty, 2)],
                    "from_uv": from_uv,
                    "to_uv": to_uv,
                    "target_jersey": tm_jersey,
                    "target_name": tm_name,
                    "target_label": tm_label,
                    "target_slot": str(tm.get("slot", "")),
                    "status": "blocked" if is_blocked else "open",
                    "distance_m": round(d, 1),
                    "progression_m": round(progression_m, 1),
                    "bypassed_opponents": bypassed_opponents,
                    "line_break": line_break,
                    "clearance_m": round(receiver_clearance_m, 1),
                    "intercept_radius_m": round(intercept_r, 2),
                    "min_blocker_dist_m": round(min_blocker_dist, 2) if min_blocker_dist < 90.0 else None,
                    "target_xt": round(target_xt, 4),
                    "value_score": value_score,
                    "is_key_receiver": False,
                }
            )

        options_count = len(evaluated)
        if options_count == 0:
            return self._empty_passing_payload(status_msg="confirmed")

        open_lanes = sorted([ln for ln in evaluated if ln["status"] == "open"], key=lambda x: -x["value_score"])
        blocked_lanes = sorted([ln for ln in evaluated if ln["status"] == "blocked"], key=lambda x: -x["value_score"])

        open_count = len(open_lanes)
        blocked_count = len(blocked_lanes)
        open_pct = round(100.0 * open_count / options_count, 1)
        blocked_pct = round(100.0 * blocked_count / options_count, 1)

        primary_pool = open_lanes if open_lanes else blocked_lanes
        best_lane = primary_pool[0]
        best_lane["is_key_receiver"] = True
        best_prog = round(max(ln["progression_m"] for ln in primary_pool), 1)
        best_score = float(best_lane["value_score"])

        key_receiver = {
            "jersey": best_lane["target_jersey"],
            "name": best_lane["target_name"],
            "label": best_lane["target_label"],
            "slot": best_lane["target_slot"],
            "x": best_lane["to_xy"][0],
            "y": best_lane["to_xy"][1],
            "u": best_lane["to_uv"][0],
            "v": best_lane["to_uv"][1],
            "value_score": best_lane["value_score"],
            "line_break": best_lane["line_break"],
            "progression_m": best_lane["progression_m"],
            "bypassed_opponents": best_lane["bypassed_opponents"],
            "clearance_m": best_lane["clearance_m"],
            "status": best_lane["status"],
        }

        top_lanes: List[dict] = []
        top_lanes.extend(open_lanes[:3])
        if blocked_lanes:
            top_lanes.append(blocked_lanes[0])
        if len(top_lanes) < 4:
            for extra in open_lanes[3:] + blocked_lanes[1:]:
                if len(top_lanes) >= 4:
                    break
                top_lanes.append(extra)

        return {
            "carrier_status": "confirmed",
            "options_count": options_count,
            "open_count": open_count,
            "blocked_count": blocked_count,
            "open_lanes_pct": open_pct,
            "blocked_pct": blocked_pct,
            "best_progression_m": best_prog,
            "best_option_score": best_score,
            "key_receiver": key_receiver,
            "lanes": top_lanes,
        }

    @staticmethod
    def _resolve_half(frame_idx: int, clock_obj: Optional[dict]) -> int:
        if isinstance(clock_obj, dict) and clock_obj.get("half") is not None:
            h_str = str(clock_obj.get("half")).strip().upper()
            if h_str in ("2", "2H", "SECOND"):
                return 2
            if h_str in ("1", "1H", "FIRST"):
                return 1
        return 2 if frame_idx >= H2_KICKOFF_FRAME else 1

    def process_frame(
        self,
        frame_idx: int,
        players: List[dict],
        ball_raw: object,
        clock_obj: Optional[dict] = None,
        homog_obj: Optional[dict] = None,
    ) -> dict:
        """Compute complete deterministic TactiVision Insight payload for one frame."""
        half = self._resolve_half(frame_idx, clock_obj)
        if self._last_half is not None and half != self._last_half:
            self.reset_temporal_continuity(clear_formations=True)
        self._last_half = half

        # STRICT OUTFIELD-ONLY FILTER BEFORE ANY GEOMETRY OR CARRIER LOGIC
        outfield_0 = _filter_outfield_players(players, team=0, half=half)
        outfield_1 = _filter_outfield_players(players, team=1, half=half)
        all_outfield = outfield_0 + outfield_1

        is_replay_cut = bool((clock_obj or {}).get("is_replay_cut", False)) or len(all_outfield) < 4
        if is_replay_cut:
            self.reset_temporal_continuity(clear_formations=False)
            return {
                "frame_idx": int(frame_idx),
                "half": half,
                "is_replay_cut": True,
                "in_possession_team": None,
                "phase": None,
                "ball_speed_mps": None,
                "carrier_status": "no confirmed carrier",
                "carrier": None,
                "passing": self._empty_passing_payload("no confirmed carrier"),
                "defensive_lines": {
                    "team0_def_line_x_m": None,
                    "team0_def_line_height_m": None,
                    "team1_def_line_x_m": None,
                    "team1_def_line_height_m": None,
                    "def_lines_gap_m": None,
                    "gap_mid_x_m": None,
                    "team0_segment_xy": None,
                    "team1_segment_xy": None,
                    "team0_segment_uv": None,
                    "team1_segment_uv": None,
                },
                "pressing": {
                    "pressers_count": 0,
                    "under_pressure": False,
                    "nearest_presser_m": None,
                    "pressing_arrows": [],
                    **self._rolling_pressing_snapshot(),
                },
                "spaces": {
                    "team0": {
                        "n_outfield": 0,
                        "hull_xy": [],
                        "hull_uv": [],
                        "shape_area_m2": 0.0,
                        "width_m": 0.0,
                        "length_m": 0.0,
                        "spacing_m": 0.0,
                        "centroid_xy": None,
                        "lines": None,
                    },
                    "team1": {
                        "n_outfield": 0,
                        "hull_xy": [],
                        "hull_uv": [],
                        "shape_area_m2": 0.0,
                        "width_m": 0.0,
                        "length_m": 0.0,
                        "spacing_m": 0.0,
                        "centroid_xy": None,
                        "lines": None,
                    },
                    "free_space_zones": [],
                    "overload_count": 0,
                    "overload_zones": [],
                },
            }

        h_inv = _extract_h_inv(homog_obj)
        ball_xy = _sanitize_ball(ball_raw)

        # ------------------------------------------------------------------
        # 1. 4-FRAME BALL VELOCITY CARRIER LOCK & POSSESSION STATE
        # ------------------------------------------------------------------
        raw_carrier_p, lock_status, ball_speed_mps, carrier_dist_m = self._carrier_lock.update(
            frame_idx=frame_idx,
            ball_xy=ball_xy,
            outfield_players=all_outfield,
            is_replay_cut=False,
        )

        carrier: Optional[dict] = None
        if raw_carrier_p is not None and lock_status == "confirmed":
            c_team = int(raw_carrier_p["team"])
            if self._last_confirmed_team is not None and c_team != self._last_confirmed_team:
                self._last_turnover_frame = int(frame_idx)
            self._last_confirmed_team = c_team

            cx, cy = float(raw_carrier_p["x"]), float(raw_carrier_p["y"])
            c_uv = _project_point_uv(cx, cy, h_inv, raw_carrier_p.get("u"), raw_carrier_p.get("v")) or [0.0, 0.0]
            c_jersey = _safe_int(raw_carrier_p.get("jersey", raw_carrier_p.get("id")), 0)
            c_label = _safe_player_label(raw_carrier_p)
            c_name = str(raw_carrier_p.get("player_name") or c_label).strip() or c_label

            carrier = {
                "id": _safe_int(raw_carrier_p.get("id"), c_jersey),
                "team": c_team,
                "jersey": c_jersey,
                "player_name": c_name,
                "label": c_label,
                "slot": str(raw_carrier_p.get("slot", "")),
                "x": round(cx, 2),
                "y": round(cy, 2),
                "u": c_uv[0],
                "v": c_uv[1],
                "dist_to_ball_m": carrier_dist_m if carrier_dist_m is not None else 0.0,
            }
            in_possession_team: Optional[int] = c_team
            carrier_status = "confirmed"
        else:
            # STRICT: unconfirmed -> carrier=None, in_possession_team=None, zero phantom lanes
            in_possession_team = None
            carrier_status = "no confirmed carrier"

        # Match Phase Classification
        if ball_xy is None:
            phase: Optional[str] = None
        elif in_possession_team is None:
            phase = "Transition"
        elif (frame_idx - self._last_turnover_frame) <= self.transition_window_frames:
            phase = "Transition"
        else:
            att_bx, _ = _to_attacking_xy(ball_xy[0], ball_xy[1], in_possession_team, half)
            if att_bx < 35.0:
                phase = "Build-up"
            elif att_bx < 70.0:
                phase = "Progression"
            else:
                phase = "Final Third"

        # ------------------------------------------------------------------
        # 2. PASSING ENGINE (STRICTLY CONFIRMED CARRIER ONLY)
        # ------------------------------------------------------------------
        if carrier is not None and carrier_status == "confirmed":
            passing_payload = self._evaluate_passing(
                carrier=carrier,
                outfield_0=outfield_0,
                outfield_1=outfield_1,
                half=half,
                h_inv=h_inv,
            )
        else:
            passing_payload = self._empty_passing_payload("no confirmed carrier")

        # ------------------------------------------------------------------
        # 3. OUTFIELD DEFENSIVE LINES & PRESSING ENGINE
        # ------------------------------------------------------------------
        t0_def_x, t0_def_h = _compute_last_defensive_line(outfield_0, team=0, half=half)
        t1_def_x, t1_def_h = _compute_last_defensive_line(outfield_1, team=1, half=half)

        def_lines_gap_m: Optional[float] = None
        gap_mid_x_m: Optional[float] = None
        if t0_def_x is not None and t1_def_x is not None:
            def_lines_gap_m = round(abs(t1_def_x - t0_def_x), 1)
            gap_mid_x_m = round(0.5 * (t0_def_x + t1_def_x), 2)

        t0_seg_xy = [[t0_def_x, 0.0], [t0_def_x, PITCH_WIDTH]] if t0_def_x is not None else None
        t1_seg_xy = [[t1_def_x, 0.0], [t1_def_x, PITCH_WIDTH]] if t1_def_x is not None else None
        t0_seg_uv = (
            _project_pitch_pts_to_uv(np.array(t0_seg_xy, dtype=np.float64), h_inv)
            if t0_seg_xy is not None
            else None
        )
        t1_seg_uv = (
            _project_pitch_pts_to_uv(np.array(t1_seg_xy, dtype=np.float64), h_inv)
            if t1_seg_xy is not None
            else None
        )

        defensive_lines_payload = {
            "team0_def_line_x_m": t0_def_x,
            "team0_def_line_height_m": t0_def_h,
            "team1_def_line_x_m": t1_def_x,
            "team1_def_line_height_m": t1_def_h,
            "def_lines_gap_m": def_lines_gap_m,
            "gap_mid_x_m": gap_mid_x_m,
            "team0_segment_xy": t0_seg_xy,
            "team1_segment_xy": t1_seg_xy,
            "team0_segment_uv": t0_seg_uv,
            "team1_segment_uv": t1_seg_uv,
        }

        pressers_count = 0
        under_pressure = False
        nearest_presser_m: Optional[float] = None
        pressing_arrows: List[dict] = []

        if carrier is not None:
            c_team = int(carrier["team"])
            opp_team = 1 - c_team
            cx, cy = float(carrier["x"]), float(carrier["y"])
            to_uv = [float(carrier["u"]), float(carrier["v"])]

            opps = outfield_1 if c_team == 0 else outfield_0
            if opps:
                opp_xy = np.array([[float(p["x"]), float(p["y"])] for p in opps], dtype=np.float64)
                opp_dists = np.hypot(opp_xy[:, 0] - cx, opp_xy[:, 1] - cy)

                nearest_presser_m = round(float(np.min(opp_dists)), 2)
                pressers_count = int(np.sum(opp_dists <= PRESSER_RADIUS_M))
                within_4m = int(np.sum(opp_dists <= UNDER_PRESSURE_NEAR_M))
                within_6m = int(np.sum(opp_dists <= UNDER_PRESSURE_DOUBLE_M))
                under_pressure = bool((within_4m >= 1) or (within_6m >= 2))

                for idx_o in np.argsort(opp_dists)[:4]:
                    d_o = float(opp_dists[idx_o])
                    if d_o > PRESS_ARROW_MAX_M:
                        break
                    op = opps[int(idx_o)]
                    ox, oy = float(op["x"]), float(op["y"])
                    from_uv = _project_point_uv(ox, oy, h_inv, op.get("u"), op.get("v")) or [0.0, 0.0]
                    pressing_arrows.append(
                        {
                            "from_xy": [round(ox, 2), round(oy, 2)],
                            "to_xy": [round(cx, 2), round(cy, 2)],
                            "from_uv": from_uv,
                            "to_uv": to_uv,
                            "dist_m": round(d_o, 2),
                            "is_active_presser": bool(d_o <= PRESSER_RADIUS_M),
                            "team": opp_team,
                            "jersey": _safe_int(op.get("jersey", op.get("id")), 0),
                        }
                    )

            self._confirmed_carrier_frames += 1
            if pressers_count >= 1:
                self._press_frames += 1
                self._pressers_sum += pressers_count
            if under_pressure:
                self._under_pressure_frames += 1

        pressing_payload = {
            "pressers_count": pressers_count,
            "under_pressure": under_pressure,
            "nearest_presser_m": nearest_presser_m,
            "pressing_arrows": pressing_arrows,
            **self._rolling_pressing_snapshot(),
        }

        # ------------------------------------------------------------------
        # 4. OUTFIELD SPACES & DYNAMIC TEAM SHAPE ENGINE (BOTH TEAMS)
        # ------------------------------------------------------------------
        shape_team0 = _compute_team_shape(
            outfield_players=outfield_0,
            team=0,
            half=half,
            formation_window=self._form_window_0,
            h_inv=h_inv,
        )
        shape_team1 = _compute_team_shape(
            outfield_players=outfield_1,
            team=1,
            half=half,
            formation_window=self._form_window_1,
            h_inv=h_inv,
        )

        att_team_spaces = int(in_possession_team) if in_possession_team is not None else 0
        free_space_zones, overload_count, overload_zones = _detect_free_space_and_overloads(
            outfield_0=outfield_0,
            outfield_1=outfield_1,
            att_team=att_team_spaces,
            half=half,
            ball_xy=ball_xy,
            h_inv=h_inv,
        )

        spaces_payload = {
            "team0": shape_team0,
            "team1": shape_team1,
            "free_space_zones": free_space_zones,
            "overload_count": overload_count,
            "overload_zones": overload_zones,
        }

        return {
            "frame_idx": int(frame_idx),
            "half": half,
            "is_replay_cut": False,
            "in_possession_team": in_possession_team,
            "phase": phase,
            "ball_speed_mps": ball_speed_mps,
            "carrier_status": carrier_status,
            "carrier": carrier,
            "passing": passing_payload,
            "defensive_lines": defensive_lines_payload,
            "pressing": pressing_payload,
            "spaces": spaces_payload,
        }


def compute_frame_insight(
    frame_idx: int,
    players: List[dict],
    ball_raw: object,
    clock_obj: Optional[dict] = None,
    homog_obj: Optional[dict] = None,
    fps: float = 25.0,
) -> dict:
    """Stateless single-frame convenience wrapper (e.g. for on-demand server.py fallback)."""
    engine = TacticalInsightEngine(fps=fps)
    return engine.process_frame(
        frame_idx=frame_idx,
        players=players,
        ball_raw=ball_raw,
        clock_obj=clock_obj,
        homog_obj=homog_obj,
    )


# ---------------------------------------------------------------------------
# 5. BATCH SQLITE ENRICHER, `timeline_1hz` BUILDER & QA AUDIT REPORT
# ---------------------------------------------------------------------------
def _print_enrich_progress(curr: int, total: int, t0: float, bar_w: int = 24) -> None:
    pct = min(100.0, max(0.0, (curr / max(1, total)) * 100.0))
    filled = int(round(bar_w * pct / 100.0))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    bar = ("█" * filled + "░" * (bar_w - filled)) if "utf" in enc else ("#" * filled + "-" * (bar_w - filled))
    elapsed = max(0.001, time.time() - t0)
    fps_live = curr / elapsed
    eta = max(0.0, (total - curr) / max(0.1, fps_live))
    sys.stdout.write(
        "\r"
        + f"[{bar}] {pct:6.2f}% | Insight {curr:,}/{total:,} "
        + f"| {fps_live:6.0f} fps | Elapsed {elapsed:5.1f}s | ETA {eta:4.1f}s   "
    )
    sys.stdout.flush()


def _init_timeline_1hz_table(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS timeline_1hz;")
    conn.execute(
        """
        CREATE TABLE timeline_1hz (
            second_idx INTEGER PRIMARY KEY,
            frame_idx INTEGER NOT NULL,
            half TEXT,
            clock_str TEXT,
            match_min REAL,
            is_replay_cut INTEGER NOT NULL,
            in_possession_team INTEGER,
            phase TEXT,
            ball_x REAL,
            ball_y REAL,
            carrier_jersey INTEGER,
            carrier_name TEXT,
            options_count INTEGER,
            open_lanes_pct REAL,
            best_progression_m REAL,
            best_option_score REAL,
            pressers_count INTEGER,
            under_pressure INTEGER,
            pressing_pct REAL,
            avg_pressers REAL,
            team0_def_line_x_m REAL,
            team0_def_line_height_m REAL,
            team1_def_line_x_m REAL,
            team1_def_line_height_m REAL,
            def_lines_gap_m REAL,
            team0_area_m2 REAL,
            team0_width_m REAL,
            team0_length_m REAL,
            team0_spacing_m REAL,
            team0_lines TEXT,
            team1_area_m2 REAL,
            team1_width_m REAL,
            team1_length_m REAL,
            team1_spacing_m REAL,
            team1_lines TEXT,
            overload_count INTEGER,
            free_spaces_count INTEGER
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_timeline_1hz_frame ON timeline_1hz(frame_idx);")


def _build_timeline_row(
    sec_idx: int,
    frame_idx: int,
    clock_obj: dict,
    ball_xy: Optional[Tuple[float, float]],
    insight: dict,
) -> tuple:
    carrier = insight.get("carrier") or {}
    passing = insight.get("passing") or {}
    dlines = insight.get("defensive_lines") or {}
    press = insight.get("pressing") or {}
    spaces = insight.get("spaces") or {}
    t0 = spaces.get("team0") or {}
    t1 = spaces.get("team1") or {}

    return (
        int(sec_idx),
        int(frame_idx),
        str(clock_obj.get("half", "1H" if frame_idx < H2_KICKOFF_FRAME else "2H")),
        str(clock_obj.get("clock_str", "")),
        float(clock_obj.get("match_min", 0.0)),
        1 if insight.get("is_replay_cut") else 0,
        insight.get("in_possession_team"),
        insight.get("phase"),
        round(ball_xy[0], 2) if ball_xy is not None else None,
        round(ball_xy[1], 2) if ball_xy is not None else None,
        carrier.get("jersey"),
        carrier.get("player_name"),
        int(passing.get("options_count", 0)),
        float(passing.get("open_lanes_pct", 0.0)),
        float(passing.get("best_progression_m", 0.0)),
        float(passing.get("best_option_score", 0.0)),
        int(press.get("pressers_count", 0)),
        1 if press.get("under_pressure") else 0,
        float(press.get("pressing_pct", 0.0)),
        float(press.get("avg_pressers", 0.0)),
        dlines.get("team0_def_line_x_m"),
        dlines.get("team0_def_line_height_m"),
        dlines.get("team1_def_line_x_m"),
        dlines.get("team1_def_line_height_m"),
        dlines.get("def_lines_gap_m"),
        float(t0.get("shape_area_m2", 0.0)),
        float(t0.get("width_m", 0.0)),
        float(t0.get("length_m", 0.0)),
        float(t0.get("spacing_m", 0.0)),
        t0.get("lines"),
        float(t1.get("shape_area_m2", 0.0)),
        float(t1.get("width_m", 0.0)),
        float(t1.get("length_m", 0.0)),
        float(t1.get("spacing_m", 0.0)),
        t1.get("lines"),
        int(spaces.get("overload_count", 0)),
        len(spaces.get("free_space_zones") or []),
    )


def _read_db_fps(conn: sqlite3.Connection, fallback_fps: float) -> float:
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
        if "meta" in tables:
            row = conn.execute("SELECT value FROM meta WHERE key = 'fps';").fetchone()
            if row and row[0] is not None:
                v = float(row[0])
                if math.isfinite(v) and v > 1.0:
                    return v
    except Exception:
        pass
    return fallback_fps


def _print_qa_audit_summary(audit: Dict[str, Any]) -> None:
    """Print deterministic end-of-run QA audit report from real enriched frames."""
    n = max(1, int(audit["total_frames"]))
    n_active = max(1, int(audit["active_frames"]))

    avg_t0_out = audit["sum_t0_outfield"] / n_active
    avg_t1_out = audit["sum_t1_outfield"] / n_active
    ball_cov_pct = 100.0 * audit["ball_valid_frames"] / n
    homog_cov_pct = 100.0 * audit["h_inv_valid_frames"] / n
    carrier_pct = 100.0 * audit["confirmed_carrier_frames"] / n_active

    mean_t0_w = float(np.mean(audit["t0_widths"])) if audit["t0_widths"] else 0.0
    mean_t0_l = float(np.mean(audit["t0_lengths"])) if audit["t0_lengths"] else 0.0
    mean_t1_w = float(np.mean(audit["t1_widths"])) if audit["t1_widths"] else 0.0
    mean_t1_l = float(np.mean(audit["t1_lengths"])) if audit["t1_lengths"] else 0.0
    mean_gap = float(np.mean(audit["def_gaps"])) if audit["def_gaps"] else 0.0

    t0_short_cnt = int(audit["t0_len_lt_8m"])
    t1_short_cnt = int(audit["t1_len_lt_8m"])
    t0_flag = " [ANOMALY: MEAN LENGTH < 8m!]" if (audit["t0_lengths"] and mean_t0_l < 8.0) else ""
    t1_flag = " [ANOMALY: MEAN LENGTH < 8m!]" if (audit["t1_lengths"] and mean_t1_l < 8.0) else ""

    illegal_ball_status = "PASS" if audit["illegal_center_balls"] == 0 else "FAIL"
    phantom_pass_status = "PASS" if audit["phantom_passing_frames"] == 0 else "FAIL"

    print("=" * 78)
    print("VisionPitch — END-OF-RUN QA AUDIT REPORT (ZERO FAKE METRICS)")
    print("=" * 78)
    print(f"  Total frames processed        : {audit['total_frames']:,} (active={audit['active_frames']:,}, replay/cut={audit['replay_frames']:,})")
    print(f"  Avg outfield players / frame  : Team 0 = {avg_t0_out:.2f} | Team 1 = {avg_t1_out:.2f} (total = {avg_t0_out + avg_t1_out:.2f})")
    print(f"  Ball coverage                 : {ball_cov_pct:.1f}% ({audit['ball_valid_frames']:,}/{audit['total_frames']:,})")
    print(f"  Illegal (52.5, 34.0) balls    : {audit['illegal_center_balls']} [{illegal_ball_status}]")
    print(f"  Homography H_inv coverage     : {homog_cov_pct:.1f}% ({audit['h_inv_valid_frames']:,}/{audit['total_frames']:,})")
    print(f"  Confirmed carrier coverage    : {carrier_pct:.1f}% ({audit['confirmed_carrier_frames']:,}/{audit['active_frames']:,} active frames)")
    print(f"  Phantom passing frames        : {audit['phantom_passing_frames']} [{phantom_pass_status}] (carrier=None & len(lanes)>0)")
    print(f"  Team 0 mean shape             : WIDTH={mean_t0_w:.1f}m | LENGTH={mean_t0_l:.1f}m{t0_flag} (frames LENGTH<8m: {t0_short_cnt})")
    print(f"  Team 1 mean shape             : WIDTH={mean_t1_w:.1f}m | LENGTH={mean_t1_l:.1f}m{t1_flag} (frames LENGTH<8m: {t1_short_cnt})")
    print(f"  Mean inter-defensive-line GAP : {mean_gap:.1f}m")
    print("=" * 78)


def enrich_database_with_insights(
    db_path: Path = DEFAULT_DB_PATH,
    fps: Optional[float] = None,
    batch_size: int = 2000,
    max_frames: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Batch SQLite Enricher:
      - Ensures `insight_json TEXT` exists on `frames`.
      - Updates ONLY `insight_json` (NEVER touches `homography_json`).
      - Builds `timeline_1hz` summary table.
      - Prints end-of-run QA Audit Summary.
    """
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if not db_path.exists():
        raise FileNotFoundError(f"SQLite tracking database not found: {db_path}")

    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA temp_store = MEMORY;")

    resolved_fps = float(fps) if (fps is not None and fps > 1.0) else _read_db_fps(conn, 25.0)

    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(frames);").fetchall()}
    if "insight_json" not in existing_cols:
        conn.execute("ALTER TABLE frames ADD COLUMN insight_json TEXT;")
        conn.commit()
    has_homog_col = "homography_json" in existing_cols

    _init_timeline_1hz_table(conn)
    conn.commit()

    total_rows = int(conn.execute("SELECT COUNT(*) FROM frames;").fetchone()[0] or 0)
    if max_frames is not None:
        total_rows = min(total_rows, int(max_frames))
    if total_rows == 0:
        print("[!] Database `frames` table is empty.")
        conn.close()
        return {"total_frames": 0}

    print(
        f"VisionPitch Insight Engine (CPU-Only) | Enriching {total_rows:,} frames in {db_path.name} "
        f"| fps={resolved_fps:.2f} | homography_json=UNTOUCHED"
    )

    select_sql = (
        "SELECT frame_idx, players_json, ball_json, clock_json, homography_json FROM frames ORDER BY frame_idx ASC"
        if has_homog_col
        else "SELECT frame_idx, players_json, ball_json, clock_json, NULL FROM frames ORDER BY frame_idx ASC"
    )
    if max_frames is not None:
        select_sql += f" LIMIT {int(max_frames)}"

    read_cur = conn.cursor()
    write_cur = conn.cursor()
    read_cur.execute(select_sql)

    engine = TacticalInsightEngine(fps=resolved_fps)
    fps_int = max(1, int(round(resolved_fps)))

    pending_updates: List[Tuple[str, int]] = []
    pending_timeline: List[tuple] = []
    last_recorded_sec = -1

    audit: Dict[str, Any] = {
        "total_frames": 0,
        "active_frames": 0,
        "replay_frames": 0,
        "sum_t0_outfield": 0,
        "sum_t1_outfield": 0,
        "ball_valid_frames": 0,
        "illegal_center_balls": 0,
        "h_inv_valid_frames": 0,
        "confirmed_carrier_frames": 0,
        "phantom_passing_frames": 0,
        "t0_widths": [],
        "t0_lengths": [],
        "t1_widths": [],
        "t1_lengths": [],
        "t0_len_lt_8m": 0,
        "t1_len_lt_8m": 0,
        "def_gaps": [],
    }

    processed = 0
    t0 = time.time()
    t_last_print = 0.0

    while True:
        chunk = read_cur.fetchmany(batch_size)
        if not chunk:
            break

        for f_idx, pj_s, bj_s, cj_s, hg_s in chunk:
            fi = int(f_idx)
            try:
                players = json.loads(pj_s) if pj_s else []
            except Exception:
                players = []
            try:
                ball_raw = json.loads(bj_s) if bj_s else None
            except Exception:
                ball_raw = None
            try:
                clock_obj = json.loads(cj_s) if cj_s else {}
                if not isinstance(clock_obj, dict):
                    clock_obj = {}
            except Exception:
                clock_obj = {}
            try:
                homog_obj = json.loads(hg_s) if hg_s else None
            except Exception:
                homog_obj = None

            if _is_illegal_center_spot_ball(ball_raw):
                audit["illegal_center_balls"] += 1
            ball_clean = _sanitize_ball(ball_raw)
            if ball_clean is not None:
                audit["ball_valid_frames"] += 1
            if _extract_h_inv(homog_obj) is not None:
                audit["h_inv_valid_frames"] += 1

            insight = engine.process_frame(
                frame_idx=fi,
                players=players,
                ball_raw=ball_raw,
                clock_obj=clock_obj,
                homog_obj=homog_obj,
            )

            # Audit counters on the exact serialized payload
            audit["total_frames"] += 1
            if insight.get("is_replay_cut"):
                audit["replay_frames"] += 1
            else:
                audit["active_frames"] += 1
                sp = insight.get("spaces") or {}
                s0 = sp.get("team0") or {}
                s1 = sp.get("team1") or {}
                audit["sum_t0_outfield"] += int(s0.get("n_outfield", 0))
                audit["sum_t1_outfield"] += int(s1.get("n_outfield", 0))

                if int(s0.get("n_outfield", 0)) >= 3:
                    w0, l0 = float(s0.get("width_m", 0.0)), float(s0.get("length_m", 0.0))
                    audit["t0_widths"].append(w0)
                    audit["t0_lengths"].append(l0)
                    if l0 < 8.0:
                        audit["t0_len_lt_8m"] += 1
                if int(s1.get("n_outfield", 0)) >= 3:
                    w1, l1 = float(s1.get("width_m", 0.0)), float(s1.get("length_m", 0.0))
                    audit["t1_widths"].append(w1)
                    audit["t1_lengths"].append(l1)
                    if l1 < 8.0:
                        audit["t1_len_lt_8m"] += 1

                dl = insight.get("defensive_lines") or {}
                if dl.get("def_lines_gap_m") is not None:
                    audit["def_gaps"].append(float(dl["def_lines_gap_m"]))

                if insight.get("carrier") is not None and insight.get("carrier_status") == "confirmed":
                    audit["confirmed_carrier_frames"] += 1

            passing_lanes = (insight.get("passing") or {}).get("lanes") or []
            if insight.get("carrier") is None and len(passing_lanes) > 0:
                audit["phantom_passing_frames"] += 1

            pending_updates.append((json.dumps(insight, ensure_ascii=False, separators=(",", ":")), fi))

            sec_idx = fi // fps_int
            if sec_idx > last_recorded_sec:
                pending_timeline.append(
                    _build_timeline_row(
                        sec_idx,
                        fi,
                        clock_obj,
                        ball_clean if not insight["is_replay_cut"] else None,
                        insight,
                    )
                )
                last_recorded_sec = sec_idx

            processed += 1

        if pending_updates:
            write_cur.executemany(
                "UPDATE frames SET insight_json = ? WHERE frame_idx = ?;",
                pending_updates,
            )
            pending_updates.clear()

        if pending_timeline:
            write_cur.executemany(
                """
                INSERT OR REPLACE INTO timeline_1hz (
                    second_idx, frame_idx, half, clock_str, match_min, is_replay_cut,
                    in_possession_team, phase, ball_x, ball_y, carrier_jersey, carrier_name,
                    options_count, open_lanes_pct, best_progression_m, best_option_score,
                    pressers_count, under_pressure, pressing_pct, avg_pressers,
                    team0_def_line_x_m, team0_def_line_height_m,
                    team1_def_line_x_m, team1_def_line_height_m, def_lines_gap_m,
                    team0_area_m2, team0_width_m, team0_length_m, team0_spacing_m, team0_lines,
                    team1_area_m2, team1_width_m, team1_length_m, team1_spacing_m, team1_lines,
                    overload_count, free_spaces_count
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?
                );
                """,
                pending_timeline,
            )
            pending_timeline.clear()

        conn.commit()
        now = time.time()
        if (now - t_last_print) >= 0.25 or processed >= total_rows:
            _print_enrich_progress(processed, total_rows, t0)
            t_last_print = now

    print()
    tl_count = int(conn.execute("SELECT COUNT(*) FROM timeline_1hz;").fetchone()[0] or 0)
    snap = engine._rolling_pressing_snapshot()
    conn.close()

    elapsed_total = time.time() - t0
    print(
        f"Done! Enriched {processed:,} frames + built timeline_1hz ({tl_count:,} seconds) in {elapsed_total:.1f}s "
        f"| Carrier frames={snap['confirmed_carrier_frames']:,} | Pressing={snap['pressing_pct']}% "
        f"| UnderPressure={snap['under_pressure_pct']}% | AvgPressers={snap['avg_pressers']}"
    )
    _print_qa_audit_summary(audit)
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="VisionPitch Insight Engine — Deterministic CPU-Only SQLite Enricher"
    )
    parser.add_argument(
        "--db-path",
        type=str,
        default=str(DEFAULT_DB_PATH),
        help="Path to SQLite tracking database (default: outputs/tracking.db)",
    )
    parser.add_argument(
        "--fps",
        type=float,
        default=None,
        help="Optional override video FPS (auto-detected from SQLite meta table if omitted)",
    )
    parser.add_argument("--batch-size", type=int, default=2000, help="SQLite batch commit size (default: 2000)")
    parser.add_argument("--max-frames", type=int, default=None, help="Optional limit for quick validation")
    args = parser.parse_args()

    enrich_database_with_insights(
        db_path=Path(args.db_path),
        fps=args.fps,
        batch_size=args.batch_size,
        max_frames=args.max_frames,
    )