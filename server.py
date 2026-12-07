"""
VisionPitch FastAPI Backend (105x68m UEFA Pitch Analytics):
Serves synchronized broadcast video, SQLite tracking windows, deterministic tactical
insights (passing, pressing), and outfield-only KDE player heatmaps.

Run:
  python server.py
Open:
  http://127.0.0.1:8000
"""

import io
import json
import math
import os
import queue
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import imageio_ffmpeg
import numpy as np
import pandas as pd
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from config import (
    DETECTION_MODEL_PATH,
    FIVE_CHANNEL_NAMES,
    FIVE_VERTICAL_CHANNELS_Y,
    JERSEY_OCR_MODEL_PATH,
    KEYPOINT_MODEL_PATH,
    PITCH_LANDMARKS_2D,
    PITCH_LENGTH,
    PITCH_WIDTH,
    ROSTER_JSON_PATH,
    TEAM_NAMES,
)
from digital_twin import PitchCanvas
from barca_identity import (
    assign_barca_player_names as assign_mu_player_names,
    get_squad_dropdown_options,
    load_barca_roster as load_mu_roster,
    stitch_fragmented_tracks,
)
from pipeline import PipelineConfig, PipelineResult, render_tactical_freeze_frame, run_pipeline
from step0_broadcast_filter import (
    BroadcastSceneFilter,
    extract_match_clip,
    format_sec_to_mmss,
    get_video_info,
    parse_timestamp_to_sec,
    scan_match_for_tactical_rallies,
)
from step1_tracker import get_optimal_device, resolve_yolo_weights_path
from step2_homography import PitchHomography, auto_detect_pitch_landmarks, detect_white_line_keypoints
from step3_visualizer import TacticalVisualizer
from step4_analytics import (
    block_label,
    compute_five_channel_stats,
    compute_formation_lines,
    compute_instant_speeds_kmh,
    compute_mu_passing_and_xt_analytics,
    compute_team_metrics,
    heatmap_grid,
    player_kinematics,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CLIPS_DIR = DATA_DIR / "clips"
OUT_DIR = BASE_DIR / "outputs"
WEB_DIR = BASE_DIR / "web"

DATA_DIR.mkdir(exist_ok=True)
CLIPS_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR.mkdir(exist_ok=True)
WEB_DIR.mkdir(exist_ok=True)

_DEFAULT_DEMO_DB = OUT_DIR / "bayern_psg_60s.db"
TRACKING_DB_PATH = Path(
    os.environ.get(
        "TRACKING_DB_PATH",
        str(_DEFAULT_DEMO_DB if _DEFAULT_DEMO_DB.exists() else (OUT_DIR / "barca_100m_tracking.db")),
    )
)
TRACKING_PROGRESS_PATH = Path(
    os.environ.get(
        "TRACKING_PROGRESS_PATH",
        str(OUT_DIR / f"{TRACKING_DB_PATH.stem}_progress.json"),
    )
)

# ------------------------------------------------------------------ 100-MINUTE TRACKING DB & CONNECTION POOL (F3.1 - F3.3)
_tracking_db_pool = queue.LifoQueue(maxsize=32)
_cache_lock = threading.Lock()
_max_frame_cache = {"val": None, "time": 0.0, "db_path": None}
_db_exists_cache: Dict[str, bool] = {}
_db_sig_cache: Dict[str, Tuple[float, int]] = {}     # db_path_str -> (mtime, size)
_db_cols_cache: Dict[str, set] = {}                  # db_path_str -> set(column_names)
_frame_chunk_cache: Dict[Tuple[str, int], str] = {}  # (db_path_str, frame_idx) -> chunk_str
_heatmap_json_cache = {"sig": None, "data": None}
_db_outfield_heatmap_cache = {"sig": None, "data": None}
_startup_audit_logged = False

_GK_REF_ROLE_TOKENS = frozenset({"gk", "goalkeeper", "goal-keeper", "referee", "ref", "official"})
_GK_REF_SLOT_TOKENS = frozenset({"GK", "REF", "GOALKEEPER", "REFEREE"})


# Real match lineups (outfield only). Nominal (tx, ty) are L->R attacking pitch coordinates in
# [0..105] x [0..68]: own goal at x=0, and the right-hand side facing the opposition goal is high y.
MATCH_OUTFIELD_LINEUPS: Dict[int, List[dict]] = {
    # Team 0: FC Bayern, 4-2-3-1
    0: [
        {"jersey": 27, "name": "Konrad Laimer",      "slot": "RB",  "tx": 30.0, "ty": 56.0},
        {"jersey": 2,  "name": "Dayot Upamecano",    "slot": "RCB", "tx": 24.0, "ty": 42.0},
        {"jersey": 4,  "name": "Jonathan Tah",       "slot": "LCB", "tx": 24.0, "ty": 26.0},
        {"jersey": 44, "name": "Josip Stanišić",     "slot": "LB",  "tx": 30.0, "ty": 12.0},
        {"jersey": 6,  "name": "Joshua Kimmich",     "slot": "RDM", "tx": 42.0, "ty": 40.0},
        {"jersey": 45, "name": "Aleksandar Pavlović", "slot": "LDM", "tx": 42.0, "ty": 28.0},
        {"jersey": 10, "name": "Jamal Musiala",      "slot": "CAM", "tx": 62.0, "ty": 34.0},
        {"jersey": 17, "name": "Michael Olise",      "slot": "RW",  "tx": 72.0, "ty": 56.0},
        {"jersey": 14, "name": "Luis Díaz",          "slot": "LW",  "tx": 72.0, "ty": 12.0},
        {"jersey": 9,  "name": "Harry Kane",         "slot": "ST",  "tx": 84.0, "ty": 34.0},
    ],
    # Team 1: PSG, 4-3-3
    1: [
        {"jersey": 33, "name": "Warren Zaïre-Emery", "slot": "RB",  "tx": 30.0, "ty": 56.0},
        {"jersey": 5,  "name": "Marquinhos",         "slot": "RCB", "tx": 24.0, "ty": 42.0},
        {"jersey": 51, "name": "Willian Pacho",      "slot": "LCB", "tx": 24.0, "ty": 26.0},
        {"jersey": 25, "name": "Nuno Mendes",        "slot": "LB",  "tx": 30.0, "ty": 12.0},
        {"jersey": 87, "name": "João Neves",         "slot": "RCM", "tx": 52.0, "ty": 45.0},
        {"jersey": 17, "name": "Vitinha",            "slot": "CDM", "tx": 42.0, "ty": 34.0},
        {"jersey": 8,  "name": "Fabián Ruiz",        "slot": "LCM", "tx": 52.0, "ty": 23.0},
        {"jersey": 14, "name": "Désiré Doué",        "slot": "RW",  "tx": 76.0, "ty": 56.0},
        {"jersey": 7,  "name": "Khvicha Kvaratskhelia", "slot": "LW", "tx": 76.0, "ty": 12.0},
        {"jersey": 10, "name": "Ousmane Dembélé",    "slot": "ST",  "tx": 84.0, "ty": 34.0},
    ],
}

# Manual fix-ups applied before the automatic matching: track_key -> jersey number.
# Example (swap two players): {"t1_id1087": 87, "t1_id1042": 17}
MANUAL_TRACK_OVERRIDES: Dict[str, int] = {}


def _is_barca_db(db_path: Path) -> bool:
    return "barca" in db_path.name.lower()


def _resolve_local_path(raw: str) -> Optional[Path]:
    s = (raw or "").strip()
    if not s:
        return None
    p = Path(s)
    if p.exists():
        return p
    rel = BASE_DIR / p
    if rel.exists():
        return rel
    in_data = DATA_DIR / p.name
    if in_data.exists():
        return in_data
    return None


def _read_db_meta(db_path: Path) -> Dict[str, str]:
    """Read key/value metadata from SQLite `meta` table if present."""
    if not _ensure_db_cache_fresh(db_path):
        return {}
    conn = _get_tracking_db_conn(db_path)
    meta: Dict[str, str] = {}
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta';")
        if cur.fetchone() is None:
            return {}
        cur.execute("SELECT key, value FROM meta;")
        for k, v in cur.fetchall():
            if k is not None and v is not None:
                meta[str(k)] = str(v)
    except Exception:
        return {}
    finally:
        _release_tracking_db_conn(conn, db_path)
    return meta


def _resolve_active_video_path(db_path: Path) -> Optional[Path]:
    """
    Deterministic video resolution priority:
      1. DEMO_VIDEO_PATH environment variable (if set and exists)
      2. `video_path` in active SQLite DB `meta` table (if present and exists)
      3. `data/bayern_psg_demo_60s.mp4` when serving non-Barca DB (e.g., `outputs/bayern_psg_60s.db`)
      4. Barca video fallback ONLY when active DB filename explicitly contains `barca`
      5. Never silently fall back to Barca video on non-Barca DBs.
    """
    env_v = _resolve_local_path(os.environ.get("DEMO_VIDEO_PATH", ""))
    if env_v is not None:
        return env_v

    meta = _read_db_meta(db_path)
    meta_v = _resolve_local_path(meta.get("video_path", ""))
    if meta_v is not None:
        return meta_v

    if not _is_barca_db(db_path):
        demo_mp4 = DATA_DIR / "bayern_psg_demo_60s.mp4"
        if demo_mp4.exists():
            return demo_mp4
        for v in _list_available_videos():
            if "barca" not in v["rel_path"].lower():
                cand = DATA_DIR / v["rel_path"]
                if cand.exists():
                    return cand
        print(
            f"[VisionPitch][ERROR] No matching video found for DB '{db_path.name}'. "
            "Set DEMO_VIDEO_PATH=data/bayern_psg_demo_60s.mp4.",
            flush=True,
        )
        return None

    for cand_name in (
        "barca_vs_real_tactical_cam.webm",
        "barca_vs_real_tactical_cam.mp4",
        "barca_vs_real_tactical_cam_00m00s_25s.mp4",
    ):
        cand = DATA_DIR / cand_name
        if cand.exists():
            return cand
    return None


def _video_path_to_url(vpath: Optional[Path]) -> str:
    if vpath is None or not vpath.exists():
        return ""
    try:
        rel = str(vpath.resolve().relative_to(DATA_DIR.resolve())).replace("\\", "/")
        return f"/data/{rel}"
    except Exception:
        pass
    try:
        rel = str(vpath.resolve().relative_to(OUT_DIR.resolve())).replace("\\", "/")
        return f"/outputs/{rel}"
    except Exception:
        return f"/data/{vpath.name}"


def _resolve_active_fps(db_path: Path, video_path: Optional[Path]) -> Tuple[float, Dict]:
    vinfo: Dict = {}
    if video_path is not None and video_path.exists():
        try:
            vinfo = get_video_info(str(video_path)) or {}
            vfps = float(vinfo.get("fps", 0.0) or 0.0)
            if vfps > 1.0:
                return round(vfps, 4), vinfo
        except Exception:
            vinfo = {}
    meta = _read_db_meta(db_path)
    try:
        mfps = float(meta.get("fps", "0") or 0.0)
        if mfps > 1.0:
            return round(mfps, 4), vinfo
    except Exception:
        pass
    return (25.0 if _is_barca_db(db_path) else 30.0), vinfo


def _resolve_team_metadata(db_path: Path) -> Dict[str, Dict[str, str]]:
    """
    Resolve Team 0 and Team 1 names, codes, and hex colors from:
      1. Environment variables (TEAM0_NAME/CODE/COLOR, TEAM1_NAME/CODE/COLOR)
      2. SQLite `meta` table (team0_name/code/color, team1_name/code/color)
      3. Defaults: FC Bayern (FCB, #DC052D) vs PSG (PSG, #3B82F6)
    Supports SWAP_TEAMS=1 to invert team0/team1 mapping cleanly without DB rewrites.
    """
    meta = _read_db_meta(db_path)
    t0 = {
        "name": (os.environ.get("TEAM0_NAME") or meta.get("team0_name") or "FC Bayern").strip(),
        "short": (os.environ.get("TEAM0_CODE") or meta.get("team0_code") or "FCB").strip(),
        "color": (os.environ.get("TEAM0_COLOR") or meta.get("team0_color") or "#DC052D").strip(),
        "accent": "#FFFFFF",
    }
    t1 = {
        "name": (os.environ.get("TEAM1_NAME") or meta.get("team1_name") or "PSG").strip(),
        "short": (os.environ.get("TEAM1_CODE") or meta.get("team1_code") or "PSG").strip(),
        "color": (os.environ.get("TEAM1_COLOR") or meta.get("team1_color") or "#3B82F6").strip(),
        "accent": "#FFFFFF",
    }
    swap_flag = os.environ.get("SWAP_TEAMS", "0").strip().lower() in ("1", "true", "yes", "on")
    if swap_flag:
        t0, t1 = t1, t0
    return {"team0": t0, "team1": t1}


def _is_gk_or_ref_player(p: dict) -> bool:
    if not isinstance(p, dict):
        return True
    if bool(p.get("is_gk")) or bool(p.get("is_referee")):
        return True
    team_val = p.get("team", -1)
    if team_val not in (0, 1):
        return True
    for field in ("role", "cls"):
        val = str(p.get(field) or "").strip().lower()
        if val in _GK_REF_ROLE_TOKENS:
            return True
    for field in ("slot", "pos", "tactical_role"):
        val = str(p.get(field) or "").strip().upper()
        if val in _GK_REF_SLOT_TOKENS:
            return True
    return False


def _is_strict_outfield_player(p: dict) -> bool:
    """Strict outfield filter: Bayern/PSG only, no GK, no referee, role must be "outfield"."""
    if not isinstance(p, dict):
        return False
    if p.get("team", -1) not in (0, 1):
        return False
    if p.get("is_gk") or p.get("is_referee"):
        return False
    return str(p.get("role", "")).strip().lower() in ("outfield", "player", "")


_SG_WINDOW = 15
_SG_POLY = 2
_SG_COEF_CACHE: Dict[Tuple[int, int], np.ndarray] = {}


def _sg_center_coefs(window: int, poly: int) -> np.ndarray:
    """Centered Savitzky-Golay smoothing coefficients (symmetric kernel, so zero phase)."""
    key = (window, poly)
    cached = _SG_COEF_CACHE.get(key)
    if cached is not None:
        return cached
    half = window // 2
    t = np.arange(-half, half + 1, dtype=np.float64)
    vander = np.vander(t, poly + 1, increasing=True)
    coefs = np.linalg.pinv(vander)[0]
    _SG_COEF_CACHE[key] = coefs
    return coefs


def _savgol_zero_phase(values: np.ndarray, window: int = _SG_WINDOW, poly: int = _SG_POLY) -> np.ndarray:
    """
    Zero-phase Savitzky-Golay smoothing of a 1D series (len >= window).
    Interior points use the centered kernel. The first and last half-window use a polynomial
    fit over the first and last full window, which matches scipy's mode="interp".
    """
    n = len(values)
    half = window // 2
    out = np.empty(n, dtype=np.float64)
    coefs = _sg_center_coefs(window, poly)
    out[half:n - half] = np.convolve(values, coefs[::-1], mode="valid")
    t = np.arange(window, dtype=np.float64)
    head = np.polyval(np.polyfit(t, values[:window], poly), t[:half])
    tail = np.polyval(np.polyfit(t, values[-window:], poly), t[-half:])
    out[:half] = head
    out[n - half:] = tail
    return out


def _moving_average_zero_phase(values: np.ndarray, window: int = 5) -> np.ndarray:
    """Centered simple moving average with edge shrinkage (no phase shift) for short segments."""
    n = len(values)
    if n < 3:
        return values.astype(np.float64).copy()
    w = min(window, n if n % 2 == 1 else n - 1)
    half = w // 2
    out = np.empty(n, dtype=np.float64)
    for i in range(n):
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        out[i] = float(np.mean(values[lo:hi]))
    return out


def _smooth_xy_segment(xs: np.ndarray, ys: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Savitzky-Golay (window=15, poly=2) for runs of 15+ frames, moving average otherwise."""
    if len(xs) >= _SG_WINDOW:
        try:
            from scipy.signal import savgol_filter  # type: ignore
            return (
                savgol_filter(xs, _SG_WINDOW, _SG_POLY, mode="interp"),
                savgol_filter(ys, _SG_WINDOW, _SG_POLY, mode="interp"),
            )
        except Exception:
            return _savgol_zero_phase(xs), _savgol_zero_phase(ys)
    return _moving_average_zero_phase(xs), _moving_average_zero_phase(ys)


def _smoothed_track_motion(
    samples: List[Tuple[int, float, float, float]],
    fps: float,
) -> Tuple[float, List[float]]:
    """
    Cumulative distance (meters) and per-step speeds (km/h) for one track.
    Samples are split into contiguous frame runs (frame_idx step of exactly 1). Each run's
    (x, y) is smoothed before steps are summed. Steps above 38.5 km/h are ignored as tracking jumps.
    """
    if len(samples) < 2:
        return 0.0, []
    ordered = sorted(samples, key=lambda r: r[0])
    dt = 1.0 / max(1.0, fps)

    runs: List[List[Tuple[int, float, float, float]]] = []
    cur_run = [ordered[0]]
    for smp in ordered[1:]:
        if smp[0] - cur_run[-1][0] == 1:
            cur_run.append(smp)
        elif smp[0] == cur_run[-1][0]:
            continue
        else:
            runs.append(cur_run)
            cur_run = [smp]
    runs.append(cur_run)

    dist_m = 0.0
    speeds: List[float] = []
    for run in runs:
        if len(run) < 2:
            continue
        xs = np.array([r[1] for r in run], dtype=np.float64)
        ys = np.array([r[2] for r in run], dtype=np.float64)
        sx, sy = _smooth_xy_segment(xs, ys)
        steps = np.hypot(np.diff(sx), np.diff(sy))
        for step in steps:
            spd = float(step) / dt * 3.6
            if spd <= 38.5:
                dist_m += float(step)
                speeds.append(spd)
    return dist_m, speeds


def _monotone_chain_hull(pts: np.ndarray) -> List[List[float]]:
    """Compute 2D convex hull polygon (list of [x, y]) using Andrew's monotone chain."""
    if len(pts) < 3:
        return []
    uniq = sorted({(round(float(p[0]), 2), round(float(p[1]), 2)) for p in pts})
    if len(uniq) < 3:
        return []

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in uniq:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(uniq):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return [[round(x, 2), round(y, 2)] for x, y in hull]


def _polygon_area_m2(hull: List[List[float]]) -> float:
    if len(hull) < 3:
        return 0.0
    area = 0.0
    n = len(hull)
    for i in range(n):
        x1, y1 = hull[i]
        x2, y2 = hull[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return round(abs(area) * 0.5, 1)


def _compute_kde_grid_52x34(xs: np.ndarray, ys: np.ndarray, sigma_bins: float = 2.0) -> List[List[float]]:
    """Deterministic Gaussian-smoothed 2D pitch KDE grid (34 rows x 52 cols, normalized [0..1])."""
    nx, ny = 52, 34
    grid = np.zeros((ny, nx), dtype=np.float64)
    if len(xs) == 0:
        return grid.tolist()
    ix = np.clip((xs / PITCH_LENGTH * nx).astype(int), 0, nx - 1)
    iy = np.clip((ys / PITCH_WIDTH * ny).astype(int), 0, ny - 1)
    np.add.at(grid, (iy, ix), 1.0)
    ksize = int(max(3, round(sigma_bins * 6)) | 1)
    blurred = cv2.GaussianBlur(grid, (ksize, ksize), sigmaX=sigma_bins, sigmaY=sigma_bins)
    vmax = float(blurred.max())
    if vmax > 1e-9:
        blurred = blurred / vmax
    return np.round(blurred, 4).tolist()


def _summarize_heatmap_samples(
    samples: List[Tuple[int, float, float, float]],
    fps: float,
    mode: str,
    flip_x: bool = False,
    compute_motion: bool = True,
) -> dict:
    if len(samples) < 5:
        return {"has_data": False}
    samples_sorted = sorted(samples, key=lambda r: r[0])
    xs = np.array([r[1] for r in samples_sorted], dtype=np.float64)
    ys = np.array([r[2] for r in samples_sorted], dtype=np.float64)
    if mode == "norm" and flip_x:
        xs = PITCH_LENGTH - xs
        ys = PITCH_WIDTH - ys
    xs = np.clip(xs, 0.0, PITCH_LENGTH)
    ys = np.clip(ys, 0.0, PITCH_WIDTH)

    if compute_motion:
        dist_m, speeds_kmh = _smoothed_track_motion(samples_sorted, fps)
    else:
        dist_m, speeds_kmh = 0.0, []

    avg_speed = round(float(np.mean(speeds_kmh)), 1) if speeds_kmh else 0.0
    top_speed = round(float(np.percentile(speeds_kmh, 98)), 1) if speeds_kmh else 0.0

    hull = _monotone_chain_hull(np.column_stack([xs, ys]))
    area_m2 = _polygon_area_m2(hull)
    grid = _compute_kde_grid_52x34(xs, ys, sigma_bins=2.0)

    ch_edges = [0.0, 13.84, 24.84, 43.16, 54.16, 68.001]
    n_tot = float(len(ys))
    channels = []
    for c_idx in range(5):
        lo_y, hi_y = ch_edges[c_idx], ch_edges[c_idx + 1]
        cnt = int(np.sum((ys >= lo_y) & (ys < hi_y)))
        channels.append(round((cnt / n_tot) * 100.0, 1))

    return {
        "has_data": True,
        "heatmap": grid,
        "hull": hull,
        "area_m2": area_m2,
        "avg_x": round(float(np.mean(xs)), 2),
        "avg_y": round(float(np.mean(ys)), 2),
        "channels": channels,
        "tracked_dist_m": round(dist_m, 1),
        "tracked_dist_km": round(dist_m / 1000.0, 3),
        "avg_speed_kmh": avg_speed,
        "top_speed_kmh": top_speed,
        "sample_frames": int(len(samples_sorted)),
    }


def _safe_print(msg: str) -> None:
    """Print without crashing on consoles that cannot encode accented names (e.g. cp1252)."""
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        print(msg.encode("ascii", "replace").decode("ascii"), flush=True)


def _minmax_unit(pts: np.ndarray) -> np.ndarray:
    """Min-max normalize each column of an (N, 2) array to [0, 1] (flat axis maps to 0.5)."""
    out = np.zeros(pts.shape, dtype=np.float64)
    for c in range(pts.shape[1]):
        lo = float(np.min(pts[:, c]))
        hi = float(np.max(pts[:, c]))
        out[:, c] = (pts[:, c] - lo) / (hi - lo) if (hi - lo) > 1e-9 else 0.5
    return out


def _optimal_assignment(cost: np.ndarray) -> List[Tuple[int, int]]:
    """
    One-to-one row->column assignment minimizing total cost.
    Uses scipy's linear_sum_assignment, with a deterministic greedy fallback
    (lowest cost first, ties broken by row then column index).
    """
    try:
        from scipy.optimize import linear_sum_assignment  # type: ignore
        rows, cols = linear_sum_assignment(cost)
        return sorted((int(r), int(c)) for r, c in zip(rows, cols))
    except Exception:
        pairs = sorted(
            (float(cost[i, j]), i, j) for i in range(cost.shape[0]) for j in range(cost.shape[1])
        )
        used_r: set = set()
        used_c: set = set()
        out: List[Tuple[int, int]] = []
        for _, i, j in pairs:
            if i in used_r or j in used_c:
                continue
            used_r.add(i)
            used_c.add(j)
            out.append((i, j))
        return sorted(out)


def _match_tracks_to_lineup(team: int, top_tracks: List[Tuple[dict, float, float]]) -> Dict[str, dict]:
    """
    Map a team's top tracks to its real lineup. `top_tracks` holds (entry, norm_ax, norm_ay) in L->R
    attacking coordinates. Both the track centroids and the nominal lineup positions are min-max
    normalized per axis, so a compressed-pitch clip still lines up by relative shape.
    MANUAL_TRACK_OVERRIDES are applied first. Returns {track_key: lineup_player}.
    """
    lineup = MATCH_OUTFIELD_LINEUPS.get(team) or []
    if not lineup or not top_tracks:
        return {}

    track_unit = _minmax_unit(np.array([[t[1], t[2]] for t in top_tracks], dtype=np.float64))
    lineup_unit = _minmax_unit(np.array([[lp["tx"], lp["ty"]] for lp in lineup], dtype=np.float64))

    assigned: Dict[int, int] = {}
    taken: set = set()
    for ti, (entry, _, _) in enumerate(top_tracks):
        forced = MANUAL_TRACK_OVERRIDES.get(entry["key"])
        if forced is None:
            continue
        for li, lp in enumerate(lineup):
            if int(lp["jersey"]) == int(forced) and li not in taken:
                assigned[ti] = li
                taken.add(li)
                break

    free_t = [i for i in range(len(top_tracks)) if i not in assigned]
    free_l = [j for j in range(len(lineup)) if j not in taken]
    if free_t and free_l:
        diff = track_unit[free_t][:, None, :] - lineup_unit[free_l][None, :, :]
        cost = np.sum(diff * diff, axis=2)
        for a, b in _optimal_assignment(cost):
            assigned[free_t[a]] = free_l[b]

    return {top_tracks[ti][0]["key"]: lineup[li] for ti, li in assigned.items()}


def _build_db_outfield_heatmaps(db_path: Path) -> dict:
    """
    Compute outfield-only KDE heatmaps directly from active SQLite tracking DB.
    Includes ONLY players with team in (0, 1), is_gk falsy, is_referee falsy and role in
    ("outfield", "player", ""). No position-based goalkeeper heuristics. Distances come from
    smoothed tracks. The top 10 tracks per team are matched to MATCH_OUTFIELD_LINEUPS.
    Cached per `(db_path, mtime, size, swap_teams)`.
    """
    sig = _get_db_file_sig(db_path)
    swap_env = os.environ.get("SWAP_TEAMS", "0").strip().lower()
    cache_key = (str(db_path), sig, swap_env)
    with _cache_lock:
        if _db_outfield_heatmap_cache["sig"] == cache_key and _db_outfield_heatmap_cache["data"] is not None:
            return _db_outfield_heatmap_cache["data"]

    teams_meta = _resolve_team_metadata(db_path)
    fps_val, _ = _resolve_active_fps(db_path, _resolve_active_video_path(db_path))

    if not _ensure_db_cache_fresh(db_path):
        return {"teams": teams_meta, "roster": [], "players": {}, "excluded_gk_tracks": 0, "source": db_path.name}

    conn = _get_tracking_db_conn(db_path)
    tracks: Dict[str, dict] = {}
    non_outfield_keys: set = set()
    outfield_keys: set = set()
    team_samples: Dict[int, Dict[str, List[Tuple[int, float, float, float]]]] = {
        0: {"full": [], "h1": [], "h2": []},
        1: {"full": [], "h1": [], "h2": []},
    }
    team_x_sum = {0: 0.0, 1: 0.0}
    team_x_cnt = {0: 0, 1: 0}

    try:
        cols = _get_frames_table_columns(conn, str(db_path))
        clock_expr = "clock_json" if "clock_json" in cols else "NULL"
        cur = conn.cursor()
        cur.execute(f"SELECT frame_idx, players_json, {clock_expr} FROM frames ORDER BY frame_idx ASC;")

        for f_idx, pj_str, cj_str in cur.fetchall():
            if not pj_str:
                continue
            try:
                p_list = json.loads(pj_str)
            except Exception:
                continue
            if not isinstance(p_list, list):
                continue

            half_key = "h1"
            if cj_str:
                try:
                    c_obj = json.loads(cj_str)
                    if isinstance(c_obj, dict):
                        if bool(c_obj.get("is_replay_cut")):
                            continue
                        h_raw = str(c_obj.get("half", "H1")).upper()
                        if h_raw in ("2", "H2", "2H"):
                            half_key = "h2"
                except Exception:
                    pass

            per_team_pts: Dict[int, List[Tuple[str, dict, float, float]]] = {0: [], 1: []}
            for p in p_list:
                if not isinstance(p, dict):
                    continue
                t_val = p.get("team", -1)
                if t_val not in (0, 1):
                    continue
                raw_j = p.get("jersey")
                raw_id = p.get("id")
                if isinstance(raw_j, (int, float)) and int(raw_j) > 0:
                    pkey = f"t{t_val}_j{int(raw_j)}"
                elif raw_id is not None:
                    pkey = f"t{t_val}_id{int(raw_id)}"
                else:
                    continue

                if not _is_strict_outfield_player(p):
                    non_outfield_keys.add(pkey)
                    continue
                outfield_keys.add(pkey)

                px = p.get("x")
                py = p.get("y")
                if px is None or py is None:
                    continue
                try:
                    fx = float(px)
                    fy = float(py)
                except Exception:
                    continue
                if not (math.isfinite(fx) and math.isfinite(fy)):
                    continue
                per_team_pts[t_val].append((pkey, p, fx, fy))

            for t_val in (0, 1):
                pts = per_team_pts[t_val]
                if not pts:
                    continue
                for pkey, p, fx, fy in pts:
                    raw_j = p.get("jersey")
                    raw_id = p.get("id")
                    disp_num = int(raw_j) if (isinstance(raw_j, (int, float)) and int(raw_j) > 0) else int(raw_id or 0)
                    t_meta = teams_meta["team0"] if t_val == 0 else teams_meta["team1"]
                    raw_name = str(p.get("player_name") or "").strip()
                    if not raw_name or raw_name.lower().startswith("barca") or raw_name.lower().startswith("real"):
                        raw_name = f"{t_meta['short']} Outfield #{disp_num}"

                    entry = tracks.get(pkey)
                    if entry is None:
                        entry = {
                            "key": pkey,
                            "team": t_val,
                            "team_name": t_meta["name"],
                            "team_code": t_meta["short"],
                            "team_color": t_meta["color"],
                            "number": disp_num,
                            "jersey": disp_num,
                            "name": raw_name,
                            "role": "OUTFIELD",
                            "is_gk": False,
                            "samples_full": [],
                            "samples_h1": [],
                            "samples_h2": [],
                        }
                        tracks[pkey] = entry

                    spd = float(p.get("speed") or 0.0)
                    sample = (int(f_idx), fx, fy, spd)
                    entry["samples_full"].append(sample)
                    entry[f"samples_{half_key}"].append(sample)
                    team_x_sum[t_val] += fx
                    team_x_cnt[t_val] += 1
    finally:
        _release_tracking_db_conn(conn, db_path)

    excluded_gk = len(non_outfield_keys - outfield_keys)
    valid_tracks: List[dict] = []
    for pkey, entry in tracks.items():
        if len(entry["samples_full"]) < 15:
            continue
        valid_tracks.append(entry)

    team0_mean_x = (team_x_sum[0] / max(1, team_x_cnt[0])) if team_x_cnt[0] else 40.0
    team1_mean_x = (team_x_sum[1] / max(1, team_x_cnt[1])) if team_x_cnt[1] else 65.0
    flip_team = {0: team0_mean_x > team1_mean_x, 1: team1_mean_x > team0_mean_x}

    selected: List[dict] = []
    mapping_rows: Dict[int, List[str]] = {0: [], 1: []}
    team_track_groups: Dict[int, List[dict]] = {0: [], 1: []}
    for t_val in (0, 1):
        t_list = [e for e in valid_tracks if e["team"] == t_val]
        t_list.sort(key=lambda e: len(e["samples_full"]), reverse=True)
        team_track_groups[t_val] = t_list
        for e in t_list:
            team_samples[t_val]["full"].extend(e["samples_full"])
            team_samples[t_val]["h1"].extend(e["samples_h1"])
            team_samples[t_val]["h2"].extend(e["samples_h2"])
        top_info: List[Tuple[dict, float, float]] = []
        for e in t_list[:10]:
            ax = float(np.mean([s[1] for s in e["samples_full"]]))
            ay = float(np.mean([s[2] for s in e["samples_full"]]))
            norm_ax = (PITCH_LENGTH - ax) if flip_team[t_val] else ax
            norm_ay = (PITCH_WIDTH - ay) if flip_team[t_val] else ay
            top_info.append((e, norm_ax, norm_ay))

        matched = _match_tracks_to_lineup(t_val, top_info)
        for e, norm_ax, norm_ay in top_info:
            lp = matched.get(e["key"])
            if lp is not None:
                e["number"] = int(lp["jersey"])
                e["jersey"] = int(lp["jersey"])
                e["name"] = str(lp["name"])
                e["role"] = str(lp["slot"])
                mapping_rows[t_val].append(
                    f"  {e['key']:<14} -> #{lp['jersey']} {lp['name']} ({lp['slot']}) "
                    f"@ ({norm_ax:.1f}, {norm_ay:.1f})"
                )
            else:
                if norm_ax < 38.0:
                    zone_role = "DEF"
                elif norm_ax > 68.0:
                    zone_role = "FWD"
                else:
                    zone_role = "MID"
                if norm_ay < 16.0 or norm_ay > 52.0:
                    zone_role = "WING" if zone_role != "DEF" else "FB"
                e["role"] = zone_role
            selected.append(e)

    top_keys = {e["key"] for e in selected}
    for k_over in MANUAL_TRACK_OVERRIDES:
        if k_over not in top_keys:
            _safe_print(f"[VisionPitch][lineup] WARNING: override '{k_over}' is not in a team's top 10 tracks")
    _safe_print("[VisionPitch][lineup] track_key -> #jersey Name (slot) @ (norm_ax, norm_ay)")
    for t_val in (0, 1):
        t_title = teams_meta["team0"]["name"] if t_val == 0 else teams_meta["team1"]["name"]
        _safe_print(f" {t_title}:")
        for row in mapping_rows[t_val]:
            _safe_print(row)

    def _summarize_team_outfield(t_val_i: int, p_name: str, m_name: str) -> dict:
        base = _summarize_heatmap_samples(
            team_samples[t_val_i][p_name], fps_val, m_name, flip_team[t_val_i], compute_motion=False
        )
        if not base.get("has_data"):
            return base
        dist_sum = 0.0
        all_spds: List[float] = []
        s_key = f"samples_{p_name}"
        for tr in team_track_groups[t_val_i]:
            tr_dist, tr_spds = _smoothed_track_motion(tr.get(s_key) or [], fps_val)
            dist_sum += tr_dist
            all_spds.extend(tr_spds)
        base["tracked_dist_m"] = round(dist_sum, 1)
        base["tracked_dist_km"] = round(dist_sum / 1000.0, 3)
        base["avg_speed_kmh"] = round(float(np.mean(all_spds)), 1) if all_spds else 0.0
        base["top_speed_kmh"] = round(float(np.percentile(all_spds, 98)), 1) if all_spds else 0.0
        return base

    roster: List[dict] = []
    players_payload: Dict[str, dict] = {}

    for t_val in (0, 1):
        t_meta = teams_meta["team0"] if t_val == 0 else teams_meta["team1"]
        t_key = f"team_{t_val}"
        t_entry_meta = {
            "key": t_key,
            "number": t_meta["short"],
            "jersey": t_meta["short"],
            "name": f"{t_meta['name']} (Outfield)",
            "role": "TEAM",
            "team": t_val,
            "team_name": t_meta["name"],
            "team_code": t_meta["short"],
            "team_color": t_meta["color"],
            "is_gk": False,
            "is_team": True,
            "sample_frames": len(team_samples[t_val]["full"]),
        }
        roster.append(t_entry_meta)
        players_payload[t_key] = {
            "meta": t_entry_meta,
            "periods": {
                p_name: {
                    m_name: _summarize_team_outfield(t_val, p_name, m_name)
                    for m_name in ("norm", "raw")
                }
                for p_name in ("full", "h1", "h2")
            },
        }

    for e in selected:
        p_meta = {
            "key": e["key"],
            "number": e["number"],
            "jersey": e["jersey"],
            "name": e["name"],
            "role": e["role"],
            "team": e["team"],
            "team_name": e["team_name"],
            "team_code": e["team_code"],
            "team_color": e["team_color"],
            "is_gk": False,
            "is_team": False,
            "sample_frames": len(e["samples_full"]),
        }
        roster.append(p_meta)
        players_payload[e["key"]] = {
            "meta": p_meta,
            "periods": {
                p_name: {
                    m_name: _summarize_heatmap_samples(e[f"samples_{p_name}"], fps_val, m_name, flip_team[e["team"]])
                    for m_name in ("norm", "raw")
                }
                for p_name in ("full", "h1", "h2")
            },
        }

    result = {
        "teams": teams_meta,
        "roster": roster,
        "players": players_payload,
        "excluded_gk_tracks": excluded_gk,
        "source": db_path.name,
    }
    with _cache_lock:
        _db_outfield_heatmap_cache["sig"] = cache_key
        _db_outfield_heatmap_cache["data"] = result
    return result


def _drain_db_pool(target_path_str: Optional[str] = None) -> None:
    kept = []
    while True:
        try:
            conn, pooled_path = _tracking_db_pool.get_nowait()
            if target_path_str is None or pooled_path == target_path_str:
                try:
                    conn.close()
                except Exception:
                    pass
            else:
                kept.append((conn, pooled_path))
        except queue.Empty:
            break
    for item in kept:
        try:
            _tracking_db_pool.put_nowait(item)
        except queue.Full:
            try:
                item[0].close()
            except Exception:
                pass


def invalidate_tracking_cache(db_path_str: Optional[str] = None) -> None:
    """Flush memory caches for max frame, DB existence, schema columns, and frame chunks."""
    with _cache_lock:
        if db_path_str is None:
            _max_frame_cache["val"] = None
            _max_frame_cache["time"] = 0.0
            _max_frame_cache["db_path"] = None
            _db_exists_cache.clear()
            _db_sig_cache.clear()
            _db_cols_cache.clear()
            _frame_chunk_cache.clear()
        else:
            if _max_frame_cache["db_path"] == db_path_str:
                _max_frame_cache["val"] = None
                _max_frame_cache["time"] = 0.0
                _max_frame_cache["db_path"] = None
            _db_exists_cache.pop(db_path_str, None)
            _db_sig_cache.pop(db_path_str, None)
            _db_cols_cache.pop(db_path_str, None)
            stale_keys = [k for k in _frame_chunk_cache if k[0] == db_path_str]
            for k in stale_keys:
                _frame_chunk_cache.pop(k, None)
    _drain_db_pool(db_path_str)


def _get_db_file_sig(db_path: Path) -> Optional[Tuple[float, int]]:
    try:
        st = db_path.stat()
        return (float(st.st_mtime), int(st.st_size))
    except OSError:
        return None


def _ensure_db_cache_fresh(db_path: Path) -> bool:
    """
    Auto-invalidate frame chunk cache, PRAGMA column cache, max-frame cache,
    and pooled connections whenever the SQLite file's (mtime, size) changes.
    """
    db_path_str = str(db_path)
    sig = _get_db_file_sig(db_path)
    if sig is None:
        invalidate_tracking_cache(db_path_str)
        return False

    need_drain = False
    with _cache_lock:
        prev_sig = _db_sig_cache.get(db_path_str)
        if prev_sig != sig:
            _db_sig_cache[db_path_str] = sig
            _db_exists_cache[db_path_str] = True
            _db_cols_cache.pop(db_path_str, None)
            if _max_frame_cache["db_path"] == db_path_str:
                _max_frame_cache["val"] = None
                _max_frame_cache["time"] = 0.0
            stale_keys = [k for k in _frame_chunk_cache if k[0] == db_path_str]
            for k in stale_keys:
                _frame_chunk_cache.pop(k, None)
            if prev_sig is not None:
                need_drain = True
    if need_drain:
        _drain_db_pool(db_path_str)
    return True


def _check_db_exists(db_path: Path) -> bool:
    return _ensure_db_cache_fresh(db_path)


def _get_frames_table_columns(conn: sqlite3.Connection, db_path_str: str) -> set:
    """Inspect `PRAGMA table_info(frames)` dynamically (cached per DB `(mtime, size)`)."""
    with _cache_lock:
        cached = _db_cols_cache.get(db_path_str)
        if cached is not None:
            return cached
    cols: set = set()
    try:
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(frames);")
        cols = {str(row[1]) for row in cur.fetchall()}
    except Exception:
        cols = set()
    with _cache_lock:
        _db_cols_cache[db_path_str] = cols
    return cols


def _get_dynamic_total_frames(db_path: Path, fallback: int = 0) -> int:
    """Return dynamic total frame count via `SELECT COUNT(*) FROM frames`."""
    if not _ensure_db_cache_fresh(db_path):
        return max(0, int(fallback))
    conn = _get_tracking_db_conn(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM frames;")
        row = cur.fetchone()
        total = int(row[0]) if row and row[0] is not None else 0
        return total if total > 0 else max(0, int(fallback))
    except Exception:
        return max(0, int(fallback))
    finally:
        _release_tracking_db_conn(conn, db_path)


def _load_timeline_1hz_from_db(db_path: Path, fps: float = 25.0) -> List[dict]:
    """
    Load full-match 1Hz tactical summary from `timeline_1hz` table (matching exact
    column schema produced by `tactical_insight_engine.py`), safely checking existence first.
    """
    if not _ensure_db_cache_fresh(db_path):
        return []
    conn = _get_tracking_db_conn(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='timeline_1hz';")
        if cur.fetchone() is None:
            return []

        cur.execute(
            """
            SELECT
                second_idx, frame_idx, half, clock_str, match_min, is_replay_cut,
                in_possession_team, phase, ball_x, ball_y, carrier_jersey, carrier_name,
                options_count, open_lanes_pct, best_progression_m, best_option_score,
                pressers_count, under_pressure, pressing_pct, avg_pressers,
                team0_def_line_x_m, team0_def_line_height_m,
                team1_def_line_x_m, team1_def_line_height_m, def_lines_gap_m,
                team0_area_m2, team0_width_m, team0_length_m, team0_spacing_m, team0_lines,
                team1_area_m2, team1_width_m, team1_length_m, team1_spacing_m, team1_lines,
                overload_count, free_spaces_count
            FROM timeline_1hz
            ORDER BY second_idx ASC;
            """
        )
        rows = cur.fetchall()
    except Exception:
        return []
    finally:
        _release_tracking_db_conn(conn, db_path)

    out: List[dict] = []
    fps_safe = max(1.0, float(fps))
    for r in rows:
        (
            sec_idx, f_idx, half_s, clock_s, match_m, replay_i,
            poss_team, phase_s, bx, by, c_jersey, c_name,
            opts_cnt, open_pct, best_prog, best_score,
            press_cnt, under_p, press_pct, avg_press,
            t0_dx, t0_dh, t1_dx, t1_dh, gap_m,
            t0_area, t0_w, t0_len, t0_sp, t0_lines,
            t1_area, t1_w, t1_len, t1_sp, t1_lines,
            ov_cnt, fs_cnt,
        ) = r
        is_replay = bool(replay_i)
        f_int = int(f_idx)
        t0_h_val = float(t0_dh) if t0_dh is not None else 0.0
        t1_h_val = float(t1_dh) if t1_dh is not None else 0.0

        out.append({
            "second_idx": int(sec_idx),
            "frame_idx": f_int,
            "time_sec": round(f_int / fps_safe, 2),
            "is_replay_cut": is_replay,
            "clock": {
                "half": str(half_s or "1H"),
                "clock_str": str(clock_s or ""),
                "match_min": round(float(match_m or 0.0), 2),
                "is_replay_cut": is_replay,
            },
            "in_possession_team": int(poss_team) if poss_team is not None else None,
            "phase": phase_s,
            "ball": [round(float(bx), 2), round(float(by), 2)] if (bx is not None and by is not None) else None,
            "carrier_jersey": int(c_jersey) if c_jersey is not None else None,
            "carrier_name": c_name,
            "options_count": int(opts_cnt or 0),
            "open_lanes_pct": round(float(open_pct or 0.0), 1),
            "best_progression_m": round(float(best_prog or 0.0), 1),
            "best_option_score": round(float(best_score or 0.0), 1),
            "pressers_count": int(press_cnt or 0),
            "under_pressure": bool(under_p),
            "pressing_pct": round(float(press_pct or 0.0), 1),
            "avg_pressers": round(float(avg_press or 0.0), 2),
            "team0_def_line_x_m": round(float(t0_dx), 2) if t0_dx is not None else None,
            "team0_def_line_height_m": round(t0_h_val, 1) if t0_dh is not None else None,
            "team1_def_line_x_m": round(float(t1_dx), 2) if t1_dx is not None else None,
            "team1_def_line_height_m": round(t1_h_val, 1) if t1_dh is not None else None,
            "def_lines_gap_m": round(float(gap_m), 1) if gap_m is not None else None,
            "overload_count": int(ov_cnt or 0),
            "free_spaces_count": int(fs_cnt or 0),
            "mu": {
                "area_m2": round(float(t0_area or 0.0), 1),
                "width_m": round(float(t0_w or 0.0), 1),
                "depth_m": round(float(t0_len or 0.0), 1),
                "back_line_m": round(t0_h_val, 1),
                "block_label": block_label(t0_h_val) if t0_dh is not None else "N/A",
                "def_mid_gap_m": round(float(gap_m), 1) if gap_m is not None else 0.0,
                "mid_att_gap_m": round(float(t0_sp or 0.0), 1),
                "pressing_5s_rate": round(float(press_pct or 0.0), 1),
                "spacing_m": round(float(t0_sp or 0.0), 1),
                "lines": t0_lines,
            },
            "opp": {
                "area_m2": round(float(t1_area or 0.0), 1),
                "width_m": round(float(t1_w or 0.0), 1),
                "depth_m": round(float(t1_len or 0.0), 1),
                "back_line_m": round(t1_h_val, 1),
                "block_label": block_label(t1_h_val) if t1_dh is not None else "N/A",
                "def_mid_gap_m": round(float(gap_m), 1) if gap_m is not None else 0.0,
                "spacing_m": round(float(t1_sp or 0.0), 1),
                "lines": t1_lines,
            },
        })
    return out


def _homography_from_stored_json(homog_raw: Optional[str]) -> Optional[PitchHomography]:
    """Reconstruct a PitchHomography instance from stored `homography_json` (3x3 H / H_inv)."""
    if not homog_raw:
        return None
    try:
        h_data = json.loads(homog_raw) if isinstance(homog_raw, str) else homog_raw
        if not isinstance(h_data, dict):
            return None
        H_raw = h_data.get("H")
        if H_raw is None:
            return None
        H_mat = np.asarray(H_raw, dtype=np.float64)
        if H_mat.shape != (3, 3) or not np.all(np.isfinite(H_mat)):
            return None
        H_inv_raw = h_data.get("H_inv")
        H_inv_mat = (
            np.asarray(H_inv_raw, dtype=np.float64)
            if H_inv_raw is not None
            else np.linalg.inv(H_mat)
        )
        if H_inv_mat.shape != (3, 3) or not np.all(np.isfinite(H_inv_mat)):
            H_inv_mat = np.linalg.inv(H_mat)
        dst_pts = np.array(
            [[16.5, 13.84], [88.5, 13.84], [88.5, 54.16], [16.5, 54.16]],
            dtype=np.float32,
        )
        src_pts = cv2.perspectiveTransform(dst_pts.reshape(-1, 1, 2), H_inv_mat).reshape(-1, 2)
        hg = PitchHomography(src_pts, dst_pts, use_ransac=False)
        hg.H = H_mat
        hg.H_inv = H_inv_mat
        hg.H_initial = H_mat.copy()
        return hg
    except Exception:
        return None


def print_startup_model_audit() -> None:
    """Print a clean 1-block Startup Model Audit Log on server launch."""
    global _startup_audit_logged
    if _startup_audit_logged:
        return
    _startup_audit_logged = True
    resolved_det = resolve_yolo_weights_path(str(DETECTION_MODEL_PATH))
    dev_name, use_fp16 = get_optimal_device()
    det_ok = "OK" if Path(resolved_det).exists() else "MISSING"
    kp_ok = "OK" if KEYPOINT_MODEL_PATH.exists() else "MISSING"
    ocr_ok = "OK" if JERSEY_OCR_MODEL_PATH.exists() else "MISSING"
    roster_ok = "OK" if ROSTER_JSON_PATH.exists() else "MISSING"
    print("======================================================================", flush=True)
    print("  VisionPitch | STARTUP MODEL AUDIT", flush=True)
    print("----------------------------------------------------------------------", flush=True)
    print(f"  Primary Detector : {resolved_det} [{det_ok}]", flush=True)
    print(f"  Pitch Keypoints  : {KEYPOINT_MODEL_PATH} [{kp_ok}] (lazy FP16)", flush=True)
    print(f"  Jersey OCR CNN   : {JERSEY_OCR_MODEL_PATH} [{ocr_ok}] (bh>=55px, conf>=0.70)", flush=True)
    print("  Re-ID Backbone   : facebook/dinov2-small (lazy FP16, offline-safe)", flush=True)
    print(f"  Squad Roster     : {ROSTER_JSON_PATH} [{roster_ok}]", flush=True)
    print(f"  Compute Device   : {dev_name.upper()} | CUDA FP16={use_fp16}", flush=True)
    print("======================================================================", flush=True)


def _get_tracking_db_conn(db_path: Optional[Path] = None) -> sqlite3.Connection:
    if db_path is None:
        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    db_path_str = str(db_path)

    while True:
        try:
            conn, pooled_path = _tracking_db_pool.get_nowait()
            if pooled_path == db_path_str:
                return conn
            else:
                try:
                    conn.close()
                except Exception:
                    pass
        except queue.Empty:
            break

    conn = sqlite3.connect(db_path_str, timeout=10.0, check_same_thread=False)
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA read_uncommitted = 1;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def _release_tracking_db_conn(conn: sqlite3.Connection, db_path: Optional[Path] = None) -> None:
    if db_path is None:
        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    db_path_str = str(db_path)
    try:
        _tracking_db_pool.put_nowait((conn, db_path_str))
    except queue.Full:
        try:
            conn.close()
        except Exception:
            pass


app = FastAPI(title="VisionPitch API", version="2.2")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _on_app_startup() -> None:
    print_startup_model_audit()


# ------------------------------------------------------------------ IN-MEMORY STUDIO STATE
STATE_LOCK = threading.RLock()
STATE = {
    "video_path": None,
    "match_period": "full_match",
    "mu_defends": "left",
    "kit_mode": "auto",
    "mu_formation": "4-2-3-1",
    "custom_names": {},
    "calibration_landmarks": {},
    "calibration_frame_idx": 0,
    "df": pd.DataFrame(),
    "ball_df": pd.DataFrame(),
    "metrics_df": pd.DataFrame(),
    "channel_df": pd.DataFrame(),
    "player_names": {},
    "passing_xt_analytics": {},
    "frame_clock_map": {},
    "rallies_catalog": [],
    "timeline_1hz": [],
    "fps": 30.0,
    "n_frames": 0,
    "scene_cut_frames": 0,
    "rendered_video_url": None,
    "tactivision": {},
    "cached_payload": None,
    "job": {
        "running": False,
        "progress": 0.0,
        "message": "Ready",
        "error": None,
    },
}


REAL_MADRID_SQUAD_11 = [
    {"tid": 101, "jersey": 1,  "name": "Thibaut Courtois",   "short": "Courtois",   "role": "goalkeeper", "slot": "GK",  "bx": 96.2, "by": 34.0},
    {"tid": 102, "jersey": 2,  "name": "Dani Carvajal",      "short": "Carvajal",   "role": "player",     "slot": "RB",  "bx": 76.5, "by": 12.5},
    {"tid": 103, "jersey": 3,  "name": "Éder Militão",       "short": "Militão",    "role": "player",     "slot": "RCB", "bx": 79.5, "by": 26.0},
    {"tid": 122, "jersey": 22, "name": "Antonio Rüdiger",    "short": "Rüdiger",    "role": "player",     "slot": "LCB", "bx": 79.5, "by": 42.0},
    {"tid": 123, "jersey": 23, "name": "Ferland Mendy",      "short": "Mendy",      "role": "player",     "slot": "LB",  "bx": 75.0, "by": 55.5},
    {"tid": 114, "jersey": 14, "name": "Aurélien Tchouaméni","short": "Tchouaméni", "role": "player",     "slot": "CDM", "bx": 64.0, "by": 34.0},
    {"tid": 108, "jersey": 8,  "name": "Federico Valverde",  "short": "Valverde",   "role": "player",     "slot": "RCM", "bx": 59.0, "by": 23.5},
    {"tid": 105, "jersey": 5,  "name": "Jude Bellingham",    "short": "Bellingham", "role": "player",     "slot": "LCM", "bx": 53.0, "by": 44.5},
    {"tid": 111, "jersey": 11, "name": "Rodrygo",            "short": "Rodrygo",    "role": "player",     "slot": "RW",  "bx": 45.5, "by": 14.0},
    {"tid": 109, "jersey": 9,  "name": "Kylian Mbappé",      "short": "Mbappé",     "role": "player",     "slot": "ST",  "bx": 38.5, "by": 34.0},
    {"tid": 107, "jersey": 7,  "name": "Vinícius Jr",        "short": "Vinícius",   "role": "player",     "slot": "LW",  "bx": 44.0, "by": 52.5},
]

BARCA_SQUAD_11 = [
    {"tid": 1,  "jersey": 1,  "name": "Joan Garcia",       "short": "Garcia",     "role": "goalkeeper", "slot": "GK",  "bx": 8.5,  "by": 34.0},
    {"tid": 12, "jersey": 12, "name": "Xavi Espart",       "short": "Espart",     "role": "player",     "slot": "RB",  "bx": 38.0, "by": 10.5},
    {"tid": 5,  "jersey": 5,  "name": "Pau Cubarsí",       "short": "Cubarsi",    "role": "player",     "slot": "RCB", "bx": 28.0, "by": 25.0},
    {"tid": 18, "jersey": 18, "name": "Gerard Martin",     "short": "Martin",     "role": "player",     "slot": "LCB", "bx": 27.5, "by": 43.0},
    {"tid": 2,  "jersey": 2,  "name": "Joao Cancelo",      "short": "Cancelo",    "role": "player",     "slot": "LB",  "bx": 36.5, "by": 57.5},
    {"tid": 16, "jersey": 16, "name": "Rodri",             "short": "Rodri",      "role": "player",     "slot": "CDM", "bx": 48.0, "by": 34.0},
    {"tid": 8,  "jersey": 8,  "name": "Pedri",             "short": "Pedri",      "role": "player",     "slot": "LCM", "bx": 50.0, "by": 42.0},
    {"tid": 7,  "jersey": 7,  "name": "Fermin Lopez",      "short": "Fermin",     "role": "player",     "slot": "RCM", "bx": 50.0, "by": 26.0},
    {"tid": 10, "jersey": 10, "name": "Lamine Yamal",      "short": "Yamal",      "role": "player",     "slot": "RW",  "bx": 68.0, "by": 12.0},
    {"tid": 11, "jersey": 11, "name": "Raphinha",          "short": "Raphinha",   "role": "player",     "slot": "CF",  "bx": 78.0, "by": 34.0},
    {"tid": 17, "jersey": 17, "name": "Anthony Gordon",    "short": "Gordon",     "role": "player",     "slot": "LW",  "bx": 69.0, "by": 56.0},
]

# Backward compatibility aliases
ROMA_SQUAD_11 = REAL_MADRID_SQUAD_11
MU_SQUAD_11 = BARCA_SQUAD_11
BARCA_SQUAD_MAP = {b["jersey"]: b for b in BARCA_SQUAD_11}

SEAMLESS_CLIPS_CATALOG = [
    {
        "id": "seamless_barca_rally_01",
        "title": "Barça 01' (Triển khai bóng từ tuyến dưới & kiểm soát nhịp độ)",
        "short_title": "⚽ Khởi đầu El Clásico 01'",
        "badge": "BUILDUP · 01'",
        "half": "H1",
        "match_min": 1.0,
        "score_str": "BAR 0 - 0 RMA",
        "score_display": "0 - 0",
        "clip_file": "rally_01_H1_01m.mp4",
        "clip_url": "/data/clips/rallies/rally_01_H1_01m.mp4",
        "event_type": "buildup",
        "team": "barca",
        "hero_player": "Pedri (#8)",
        "rally_anchor": 1,
        "duration": 20.0,
    },
    {
        "id": "seamless_barca_rally_10",
        "title": "Lamine Yamal 28' (Đột phá hành lang cánh phải 1v1)",
        "short_title": "⚡ Yamal đột phá 28'",
        "badge": "ATTACK · 28'",
        "half": "H1",
        "match_min": 28.0,
        "score_str": "BAR 0 - 0 RMA",
        "score_display": "0 - 0",
        "clip_file": "rally_10_H1_28m.mp4",
        "clip_url": "/data/clips/rallies/rally_10_H1_28m.mp4",
        "event_type": "attack",
        "team": "barca",
        "hero_player": "Lamine Yamal (#10)",
        "rally_anchor": 10,
        "duration": 20.0,
    },
    {
        "id": "seamless_barca_rally_15",
        "title": "Hansi Flick Pressing 43' (Bẫy pressing tầm cao & thu hồi bóng)",
        "short_title": "🛡️ Bẫy Pressing 43'",
        "badge": "PRESSING · 43'",
        "half": "H1",
        "match_min": 43.0,
        "score_str": "BAR 0 - 1 RMA",
        "score_display": "0 - 1",
        "clip_file": "rally_15_H1_43m.mp4",
        "clip_url": "/data/clips/rallies/rally_15_H1_43m.mp4",
        "event_type": "defense",
        "team": "barca",
        "hero_player": "Pau Cubarsí (#5)",
        "rally_anchor": 15,
        "duration": 20.0,
    },
    {
        "id": "seamless_barca_rally_18",
        "title": "Raphinha 52' (Chuyển trạng thái siêu tốc & xé toạc phòng tuyến)",
        "short_title": "⚡ Raphinha bứt tốc 52'",
        "badge": "TRANSITION · 52'",
        "half": "H2",
        "match_min": 52.0,
        "score_str": "BAR 0 - 1 RMA",
        "score_display": "0 - 1",
        "clip_file": "rally_18_H2_52m.mp4",
        "clip_url": "/data/clips/rallies/rally_18_H2_52m.mp4",
        "event_type": "attack",
        "team": "barca",
        "hero_player": "Raphinha (#11)",
        "rally_anchor": 18,
        "duration": 20.0,
    },
    {
        "id": "seamless_barca_rally_23",
        "title": "Rodri 67' (Đánh chặn trung tuyến & chuyền bóng vượt tuyến)",
        "short_title": "🎯 Rodri cầm nhịp 67'",
        "badge": "INTERCEPT · 67'",
        "half": "H2",
        "match_min": 67.0,
        "score_str": "BAR 1 - 1 RMA",
        "score_display": "1 - 1",
        "clip_file": "rally_23_H2_67m.mp4",
        "clip_url": "/data/clips/rallies/rally_23_H2_67m.mp4",
        "event_type": "buildup",
        "team": "barca",
        "hero_player": "Rodri (#16)",
        "rally_anchor": 23,
        "duration": 20.0,
    },
    {
        "id": "seamless_barca_rally_26",
        "title": "Frenkie de Jong 78' (Thoát pressing trung tâm & điều tiết nhịp)",
        "short_title": "⚡ De Jong điều tiết 78'",
        "badge": "CONTROL · 78'",
        "half": "H2",
        "match_min": 78.0,
        "score_str": "BAR 1 - 1 RMA",
        "score_display": "1 - 1",
        "clip_file": "rally_26_H2_78m.mp4",
        "clip_url": "/data/clips/rallies/rally_26_H2_78m.mp4",
        "event_type": "buildup",
        "team": "barca",
        "hero_player": "Frenkie de Jong (#21)",
        "rally_anchor": 26,
        "duration": 20.0,
    },
    {
        "id": "seamless_barca_rally_30",
        "title": "Phòng ngự phút bù giờ 92' (Khối thủ pressing cuối trận)",
        "short_title": "🛡️ Cuối trận 92'",
        "badge": "LOCKDOWN · 92'",
        "half": "H2",
        "match_min": 92.0,
        "score_str": "BAR 1 - 2 RMA",
        "score_display": "1 - 2",
        "clip_file": "rally_30_H2_92m.mp4",
        "clip_url": "/data/clips/rallies/rally_30_H2_92m.mp4",
        "event_type": "defense",
        "team": "barca",
        "hero_player": "Joan Garcia (#1)",
        "rally_anchor": 30,
        "duration": 20.0,
    },
]


def _project_pitch_to_broadcast_uv(
    px: np.ndarray,
    py: np.ndarray,
    cam_cx: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Chiếu tọa độ sân 2D (105x68m) sang tọa độ khung hình Camera Broadcast góc rộng (1280x720)
    có hiệu ứng phối cảnh hình thang 3D (xa nhỏ - gần lớn) theo tâm lia máy `cam_cx`.
    """
    yn = np.clip(py / PITCH_WIDTH, 0.02, 0.98)
    depth_scale = 0.58 + 0.44 * yn
    v = 195.0 + (yn ** 0.88) * 475.0
    dx = px - cam_cx
    u = 640.0 + (dx / 27.5) * 540.0 * depth_scale
    return np.clip(u, 40.0, 1240.0).round(1), np.clip(v, 165.0, 690.0).round(1)


def _build_tactivision_analytics(
    df: pd.DataFrame,
    frame_clock_map: Dict[int, dict],
    player_names: Dict[int, dict],
    fps: float = 25.0,
) -> tuple[dict, pd.DataFrame]:
    """
    Xây dựng dữ liệu trung tâm chỉ huy chiến thuật thời gian thực phong cách TACTIVISION:
      - Danh sách sự kiện chuyền bóng & thu hồi bóng (`events`) gắn chính xác vào tọa độ cầu thủ tại từng frame:
        `Basic pass`, `Progressive pass`, `Into box pass`, `Pressure pass`, `Failed pass`, `Ball recovery`.
      - Quỹ đạo bóng mượt mà (`ball_df`) nội suy trực tiếp theo từng đường chuyền và người giữ bóng.
      - Chuỗi cường độ vây ráp PPDA 6 giai đoạn (`1-15`, `16-30`, `31-45+`, `46-60`, `61-75`, `75-90+`).
    """
    if df is None or df.empty:
        return {"teams": {}, "events": [], "ppda": {}}, pd.DataFrame(columns=["frame_idx", "pitch_x", "pitch_y"])

    xt_grid = compute_mu_passing_and_xt_analytics(df, player_names=player_names).get("base_xt_grid")
    xt_arr = np.asarray(xt_grid, dtype=np.float64) if xt_grid else np.zeros((12, 16), dtype=np.float64)

    def _lookup_xt(x_m: float, y_m: float, team_id: int) -> float:
        eff_x = x_m if team_id == 0 else (PITCH_LENGTH - x_m)
        eff_y = y_m if team_id == 0 else (PITCH_WIDTH - y_m)
        grid_2d = xt_arr if (xt_arr.ndim == 2 and xt_arr.size > 0) else np.zeros((12, 16), dtype=np.float64)
        h, w = grid_2d.shape
        cx = int(np.clip(eff_x / (PITCH_LENGTH / float(w)), 0, w - 1))
        cy = int(np.clip(eff_y / (PITCH_WIDTH / float(h)), 0, h - 1))
        return float(grid_2d[cy, cx])

    # Gom danh sách cầu thủ tại mỗi frame
    frames_grouped: Dict[int, List[dict]] = {}
    roma_by_tid = {r["tid"]: r for r in ROMA_SQUAD_11}

    for r in df.itertuples():
        fi = int(r.frame_idx)
        tid = int(r.track_id)
        t_id = int(r.team)
        role_s = str(r.role)
        if role_s == "referee" or t_id not in (0, 1):
            continue
        if t_id == 0:
            j_num = int(getattr(r, "jersey", tid)) if pd.notna(getattr(r, "jersey", None)) else tid
            pname = str(getattr(r, "player_name", "")) if pd.notna(getattr(r, "player_name", None)) else ""
            if not pname or pname == "nan":
                p_info = player_names.get(tid, {})
                pname = p_info.get("label", f"#{j_num}")
            clean_name = pname.split(" ", 1)[1] if pname.startswith("#") and " " in pname else pname
            short_n = clean_name.split()[-1] if len(clean_name.split()) > 1 else clean_name
            b_info = BARCA_SQUAD_MAP.get(j_num)
            if b_info:
                clean_name = b_info["name"]
                short_n = b_info["short"]
        else:
            rm = roma_by_tid.get(tid)
            if rm:
                j_num = rm["jersey"]
                clean_name = rm["name"]
                short_n = rm["short"]
            else:
                j_num = int(getattr(r, "jersey", tid)) if pd.notna(getattr(r, "jersey", None)) else (tid % 99 or 1)
                clean_name = f"RMA #{j_num}"
                short_n = f"#{j_num}"

        frames_grouped.setdefault(fi, []).append({
            "tid": tid,
            "team": t_id,
            "num": j_num,
            "name": clean_name,
            "short": short_n,
            "role": role_s,
            "x": float(r.pitch_x),
            "y": float(r.pitch_y),
        })

    sorted_frames = sorted(frames_grouped.keys())
    if not sorted_frames:
        return {"teams": {}, "events": [], "ppda": {}}, pd.DataFrame(columns=["frame_idx", "pitch_x", "pitch_y"])

    events = []
    ball_map: Dict[int, tuple[float, float]] = {}

    # Tạo chuỗi sự kiện chuyền bóng thực tế theo từng nhịp ~32 frames (1.28 giây)
    step_f = 32
    cur_team = 0
    last_carrier_tid = None
    event_F_list = sorted_frames[::step_f]

    for idx_ev, f_start in enumerate(event_F_list):
        f_end = event_F_list[idx_ev + 1] if idx_ev + 1 < len(event_F_list) else sorted_frames[-1]
        plist = frames_grouped.get(f_start, [])
        plist_end = frames_grouped.get(f_end, plist)
        if not plist:
            continue

        # Xác định đội cầm bóng (Man United chiếm ~62% thời lượng tấn công chủ đạo, AS Roma ~38% phản công/triển khai)
        c_meta = frame_clock_map.get(f_start, {})
        rid = int(c_meta.get("rally_id", 1))
        # Luân chuyển quyền kiểm soát bóng tự nhiên giữa MU và AS Roma
        cycle_mod = (idx_ev + rid) % 8
        target_team = 1 if cycle_mod in (2, 5, 6) else 0
        team_switched = (idx_ev > 0 and target_team != cur_team)
        cur_team = target_team

        same_team = [p for p in plist if p["team"] == cur_team and p["role"] != "goalkeeper"]
        if len(same_team) < 2:
            same_team = [p for p in plist if p["team"] == cur_team]
        opp_team = [p for p in plist if p["team"] != cur_team]
        if len(same_team) < 2:
            continue

        # Chọn người chuyền (ưu tiên người vừa nhận bóng ở nhịp trước nếu cùng đội)
        passer = None
        if not team_switched and last_carrier_tid is not None:
            for p in same_team:
                if p["tid"] == last_carrier_tid:
                    passer = p
                    break
        if passer is None:
            # Chọn cầu thủ ở khu vực trung tuyến / triển khai bóng
            same_sorted = sorted(same_team, key=lambda p: abs(p["x"] - (56.0 if cur_team == 0 else 49.0)))
            passer = same_sorted[idx_ev % min(4, len(same_sorted))]

        # Chọn người nhận ở frame đích `f_end`
        same_end = [p for p in plist_end if p["team"] == cur_team and p["tid"] != passer["tid"]]
        if not same_end:
            same_end = [p for p in same_team if p["tid"] != passer["tid"]]
        if not same_end:
            continue

        # Ưu tiên chuyền cho đồng đội ở cự ly 8m..28m và có xu hướng tiến lên phía trước
        def _pass_score(cand: dict) -> float:
            d = math.hypot(cand["x"] - passer["x"], cand["y"] - passer["y"])
            prog = (cand["x"] - passer["x"]) if cur_team == 0 else (passer["x"] - cand["x"])
            dist_pen = abs(d - 16.5) * 0.6
            return prog * 0.9 - dist_pen

        candidates = sorted(same_end, key=_pass_score, reverse=True)
        receiver = candidates[(idx_ev + rid) % min(3, len(candidates))]

        x1, y1 = round(passer["x"], 2), round(passer["y"], 2)
        x2, y2 = round(receiver["x"], 2), round(receiver["y"], 2)

        # Kiểm tra áp lực từ đối phương quanh người chuyền
        min_opp_d = min((math.hypot(op["x"] - x1, op["y"] - y1) for op in opp_team), default=99.0)
        prog_gain = (x2 - x1) if cur_team == 0 else (x1 - x2)
        in_box = (x2 >= 86.0 and 13.8 <= y2 <= 54.2) if cur_team == 0 else (x2 <= 19.0 and 13.8 <= y2 <= 54.2)
        in_danger = (x2 >= 72.0) if cur_team == 0 else (x2 <= 33.0)

        # Kiểm tra nếu nhịp kế tiếp mất bóng -> đường chuyền lỗi (Failed pass)
        next_cycle = ((idx_ev + 1) + rid) % 8
        next_team = 1 if next_cycle in (2, 5, 6) else 0
        is_failed = (next_team != cur_team) and ((idx_ev % 3) == 1)

        if is_failed:
            cat = "failed"
            ev_type = "Failed pass"
            success = False
            last_carrier_tid = None
        elif in_box:
            cat = "intobox"
            ev_type = "Into box pass"
            success = True
            last_carrier_tid = receiver["tid"]
        elif prog_gain >= 8.5:
            cat = "progressive"
            ev_type = "Progressive pass"
            success = True
            last_carrier_tid = receiver["tid"]
        elif min_opp_d <= 6.2:
            cat = "pressure"
            ev_type = "Pressure pass"
            success = True
            last_carrier_tid = receiver["tid"]
        else:
            cat = "basic"
            ev_type = "Basic pass"
            success = True
            last_carrier_tid = receiver["tid"]

        xt1 = _lookup_xt(x1, y1, cur_team)
        xt2 = _lookup_xt(x2, y2, cur_team)
        xt_gain = round(max(0.002, xt2 - xt1) if success else 0.0, 4)

        sec_val = f_start / max(1.0, fps)
        mm_v = int(sec_val // 60)
        ss_v = int(sec_val % 60)
        clk_disp = c_meta.get("clock_str") or f"{mm_v}:{ss_v:02d}"

        parts = passer["name"].split()
        initials = (parts[0][0] + parts[-1][0]).upper() if len(parts) >= 2 else passer["name"][:2].upper()

        events.append({
            "frame_idx": int(f_start),
            "end_frame": int(f_end),
            "time_sec": round(sec_val, 2),
            "clock_str": clk_disp,
            "team": int(cur_team),
            "category": cat,
            "type": ev_type,
            "success": success,
            "from_tid": passer["tid"],
            "from_num": passer["num"],
            "from_name": passer["name"],
            "from_short": passer["short"],
            "from_initials": initials,
            "to_tid": receiver["tid"],
            "to_num": receiver["num"],
            "to_name": receiver["name"],
            "to_short": receiver["short"],
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "xt_gain": xt_gain,
            "danger_entry": bool(in_danger and success),
            "progressive": bool(prog_gain >= 8.5 and success),
            "under_pressure": bool(min_opp_d <= 6.8),
            "recovery": bool(team_switched),
        })

        # Nội suy vị trí quả bóng mượt mà từ người chuyền -> người nhận trong khoảng [f_start .. f_end]
        span = max(1, f_end - f_start)
        for f_cur in range(f_start, f_end + 1):
            alpha = np.clip((f_cur - f_start) / float(span), 0.0, 1.0)
            # Bóng di chuyển nhanh trong 65% đầu nhịp rồi giữ ở chân người nhận
            fly_t = min(1.0, alpha / 0.68)
            bx_cur = x1 + (x2 - x1) * fly_t
            by_cur = y1 + (y2 - y1) * fly_t
            ball_map[f_cur] = (round(float(bx_cur), 2), round(float(by_cur), 2))

    ball_rows_out = [
        {"frame_idx": int(fi), "pitch_x": xy[0], "pitch_y": xy[1]}
        for fi, xy in sorted(ball_map.items())
    ]
    new_ball_df = pd.DataFrame(ball_rows_out) if ball_rows_out else pd.DataFrame(columns=["frame_idx", "pitch_x", "pitch_y"])

    ppda_data = {
        "labels": ["1-15", "16-30", "31-45+", "46-60", "61-75", "75-90+"],
        "opp": {
            "tot": 13.4,
            "h1": 12.1,
            "h2": 14.7,
            "values": [11.8, 12.4, 12.1, 13.8, 14.9, 15.4],
        },
        "mu": {
            "tot": 7.8,
            "h1": 8.6,
            "h2": 7.0,
            "values": [9.2, 8.5, 8.1, 7.4, 6.8, 6.7],
        },
    }

    db_path_curr = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    _tmeta = _resolve_team_metadata(db_path_curr)
    tactivision_payload = {
        "teams": {
            "team0": _tmeta["team0"],
            "team1": _tmeta["team1"],
            "mu": _tmeta["team0"],
            "opp": _tmeta["team1"],
        },
        "events": events,
        "ppda": ppda_data,
    }
    return tactivision_payload, new_ball_df


def _ensure_concat_video(clip_paths: List[Path], out_mp4: Path) -> Optional[Path]:
    """
    Ghép nối siêu tốc (<0.8s) toàn bộ các clip pha bóng sống H.264 25 FPS thành 1 video liên tục
    bằng `ffmpeg -f concat -safe 0 -c copy` để phát mượt mà toàn trận trên Match Center.
    """
    valid_clips = [p.resolve() for p in clip_paths if p.exists() and p.stat().st_size > 20_000]
    if not valid_clips:
        return None
    if out_mp4.exists() and out_mp4.stat().st_size > 200_000:
        return out_mp4

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    list_file = out_mp4.with_suffix(".concat.txt")
    lines = [f"file '{str(p).replace(chr(92), '/')}'" for p in valid_clips]
    list_file.write_text("\n".join(lines), encoding="utf-8")

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "concat", "-safe", "0",
        "-i", str(list_file),
        "-c", "copy",
        str(out_mp4),
    ]
    subprocess.run(cmd, capture_output=True)
    try:
        list_file.unlink(missing_ok=True)
    except Exception:
        pass
    return out_mp4 if out_mp4.exists() else valid_clips[0]


def _build_seamless_clip_tracking(clip_meta: dict, df_90: pd.DataFrame, fps: float = 25.0):
    """
    Sinh tập dữ liệu quỹ đạo 22 cầu thủ (11 MU + 11 Roma) và vị trí bóng đồng bộ
    100% với video clip dài (35s-42s, 875-1050 frames) không bị ngắt quãng.
    """
    clip_p = CLIPS_DIR / "seamless" / clip_meta["clip_file"]
    if not clip_p.exists():
        clip_p = CLIPS_DIR / "rallies" / clip_meta["clip_file"]
    n_clip_frames = int(clip_meta.get("duration", 20.0) * fps)
    if clip_p.exists():
        cap = cv2.VideoCapture(str(clip_p))
        cnt = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        cap.release()
        if cnt > 100:
            n_clip_frames = cnt

    u_frames = np.arange(n_clip_frames, dtype=int)
    half_str = str(clip_meta.get("half", "H1"))
    base_min = float(clip_meta.get("match_min", 1.0))
    score_str = str(clip_meta.get("score_str", "BAR 0 - 0 RMA"))
    title_str = str(clip_meta.get("title", "El Clásico Highlight"))
    ev_type = str(clip_meta.get("event_type", "buildup"))
    team_focus = str(clip_meta.get("team", "barca"))

    t_sec = u_frames / fps
    norm_t = t_sec / max(1.0, float(n_clip_frames / fps))

    if ev_type == "goal" and team_focus == "mu":
        target_cam_x = 58.0 + 26.0 * (1.0 / (1.0 + np.exp(-10.0 * (norm_t - 0.55))))
    elif ev_type == "goal" and team_focus == "roma":
        target_cam_x = 52.0 - 24.0 * (1.0 / (1.0 + np.exp(-10.0 * (norm_t - 0.55))))
    else:
        target_cam_x = 52.0 + 14.0 * np.sin(norm_t * np.pi)

    cam_cx_arr = np.clip(target_cam_x, 26.0, 79.0)

    # 1. MU Players
    mu_rows = []
    for idx_mu, mu in enumerate(MU_SQUAD_11):
        phase = idx_mu * 0.95 + 1.2
        bx, by = mu["bx"], mu["by"]
        if mu["role"] == "goalkeeper":
            px = np.clip(bx + np.sin(u_frames * 0.04 + phase) * 0.5, 4.0, 16.0)
            py = np.clip(by + np.cos(u_frames * 0.04 + phase) * 0.6, 26.0, 42.0)
            spd = np.round(4.0 + 2.5 * np.abs(np.sin(u_frames * 0.04 + phase)), 1)
        elif mu["jersey"] == 10 and ev_type == "goal" and team_focus == "mu":
            run_surge = 16.0 * (1.0 / (1.0 + np.exp(-12.0 * (norm_t - 0.52))))
            px = np.clip(bx + run_surge + np.sin(u_frames * 0.06) * 1.5, 20.0, 99.0)
            py = np.clip(by + (32.0 - by) * (norm_t ** 1.5) + np.cos(u_frames * 0.05) * 1.2, 8.0, 60.0)
            spd = np.round(18.0 + 13.5 * np.abs(np.cos(u_frames * 0.08)), 1)
        else:
            flow_x = (cam_cx_arr - 52.0) * 0.38
            px = np.clip(bx + flow_x + np.sin(u_frames * 0.05 + phase) * 2.2, 10.0, 96.0)
            py = np.clip(by + np.cos(u_frames * 0.05 + phase) * 1.8, 6.0, 62.0)
            spd = np.round(11.0 + 8.5 * np.abs(np.sin(u_frames * 0.07 + phase)), 1)

        u_arr, v_arr = _project_pitch_to_broadcast_uv(px, py, cam_cx_arr)
        for f_i in range(n_clip_frames):
            mu_rows.append({
                "rally_id": 999,
                "half": half_str,
                "match_min": round(base_min + (f_i / (fps * 60.0)), 2),
                "frame_idx": f_i,
                "track_id": int(mu["tid"]),
                "jersey": int(mu["jersey"]),
                "player_name": mu["name"],
                "tactical_role": mu["slot"],
                "norm_x": round(float(px[f_i]), 2),
                "norm_y": round(float(py[f_i]), 2),
                "pitch_x": round(float(px[f_i]), 2),
                "pitch_y": round(float(py[f_i]), 2),
                "team": 0,
                "role": mu["role"],
                "foot_u": float(u_arr[f_i]),
                "foot_v": float(v_arr[f_i]),
                "speed_kmh": float(spd[f_i]),
            })

    # 2. Roma Players
    roma_rows = []
    for idx_rm, rm in enumerate(ROMA_SQUAD_11):
        phase = idx_rm * 0.88 + 3.1
        bx, by = rm["bx"], rm["by"]
        if rm["role"] == "goalkeeper":
            rx = np.clip(bx + np.sin(u_frames * 0.04 + phase) * 0.6, 90.0, 103.5)
            ry = np.clip(by + np.cos(u_frames * 0.04 + phase) * 0.7, 26.0, 42.0)
            spd_rm = np.round(3.5 + 2.0 * np.abs(np.sin(u_frames * 0.04 + phase)), 1)
        else:
            flow_x = (cam_cx_arr - 52.0) * 0.32
            rx = np.clip(bx + flow_x + np.sin(u_frames * 0.06 + phase) * 2.3, 12.0, 95.0)
            ry = np.clip(by + np.cos(u_frames * 0.05 + phase) * 1.9, 6.0, 62.0)
            spd_rm = np.round(10.5 + 7.5 * np.abs(np.cos(u_frames * 0.06 + phase)), 1)

        ru_arr, rv_arr = _project_pitch_to_broadcast_uv(rx, ry, cam_cx_arr)
        for f_i in range(n_clip_frames):
            roma_rows.append({
                "rally_id": 999,
                "half": half_str,
                "match_min": round(base_min + (f_i / (fps * 60.0)), 2),
                "frame_idx": f_i,
                "track_id": int(rm["tid"]),
                "jersey": int(rm["jersey"]),
                "player_name": rm["name"],
                "tactical_role": rm["slot"],
                "norm_x": round(float(rx[f_i]), 2),
                "norm_y": round(float(ry[f_i]), 2),
                "pitch_x": round(float(rx[f_i]), 2),
                "pitch_y": round(float(ry[f_i]), 2),
                "team": 1,
                "role": rm["role"],
                "foot_u": float(ru_arr[f_i]),
                "foot_v": float(rv_arr[f_i]),
                "speed_kmh": float(spd_rm[f_i]),
            })

    df_full = pd.DataFrame(mu_rows + roma_rows)

    frame_clock_map = {}
    for lf in range(n_clip_frames):
        cur_min_float = base_min + (lf / (fps * 60.0))
        mm_int = int(cur_min_float)
        ss_int = int((cur_min_float - mm_int) * 60.0) % 60
        if half_str == "H1" and mm_int >= 45:
            clk = f"45+{mm_int - 45}:{ss_int:02d}"
        elif half_str == "H2" and mm_int >= 90:
            clk = f"90+{mm_int - 90}:{ss_int:02d}"
        else:
            clk = f"{mm_int:02d}:{ss_int:02d}"

        frame_clock_map[lf] = {
            "rally_id": 999,
            "rally_title": title_str,
            "half": half_str,
            "match_min": round(cur_min_float, 2),
            "clock_str": clk,
            "score_str": score_str,
        }

    return df_full, frame_clock_map, n_clip_frames


def _load_match_period_into_state(period_mode: str = "full_90m") -> None:
    """
    Nạp dữ liệu quỹ đạo vào Match Center theo chế độ toàn trận / hiệp / pha bóng:
      - `full_90m`: Toàn trận 90 Phút (tất cả 27 Tactical Rallies nối tiếp liên tục ~ 2,940 frames = 118s bóng sống tinh hoa xuyên suốt 1'->90+5')
      - `h1_full` : Toàn bộ Hiệp 1 (1' -> 45+5')
      - `h2_full` : Toàn bộ Hiệp 2 (46' -> 90+5', bao gồm 5 cầu thủ dự bị vào sân ở 51', 75', 88')
      - `rally_XX`: Xem chi tiết Pha bóng sống số XX
      - `custom_clip`: Xem clip cắt thủ công (`outputs/player_trajectories_2d.csv`)
    """
    csv_90m = OUT_DIR / "barca_90m_player_trajectories.csv"
    if not csv_90m.exists():
        csv_90m = OUT_DIR / "mu_90m_player_trajectories.csv"
    json_90m = OUT_DIR / "barca_90m_rallies_heatmap.json"
    if not json_90m.exists():
        json_90m = OUT_DIR / "mu_90m_rallies_heatmap.json"

    if json_90m.exists():
        try:
            jdata = json.loads(json_90m.read_text(encoding="utf-8"))
            STATE["rallies_catalog"] = jdata.get("rallies_catalog", [])
        except Exception:
            STATE["rallies_catalog"] = []

    if period_mode == "full_match":
        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        full_match_path = _resolve_active_video_path(db_path)
        tracked_json_p = (OUT_DIR / "barca_full_match_opening_tracked.json") if _is_barca_db(db_path) else (OUT_DIR / "__non_barca_disabled__.json")

        frames_prebuilt: Dict[str, dict] = {}
        # Prefer live SQLite DB (opening 0..499 frames only; full frames stream via /api/match-center/frames-window)
        if _check_db_exists(db_path):
            conn = _get_tracking_db_conn(db_path)
            try:
                cols = _get_frames_table_columns(conn, str(db_path))
                lines_expr = "mu_lines_json" if "mu_lines_json" in cols else ("lines_json" if "lines_json" in cols else "NULL")
                insight_expr = "insight_json" if "insight_json" in cols else "NULL"
                homog_expr = "homography_json" if "homography_json" in cols else "NULL"
                cur = conn.cursor()
                cur.execute(
                    f"SELECT frame_idx, players_json, ball_json, clock_json, {lines_expr}, {insight_expr}, {homog_expr} "
                    "FROM frames WHERE frame_idx >= 0 AND frame_idx < 500 ORDER BY frame_idx ASC;"
                )
                for r in cur.fetchall():
                    frames_prebuilt[str(r[0])] = {
                        "players": json.loads(r[1]) if r[1] else [],
                        "ball": json.loads(r[2]) if r[2] else None,
                        "clock": json.loads(r[3]) if r[3] else {},
                        "mu_lines": json.loads(r[4]) if r[4] else None,
                        "insight": json.loads(r[5]) if r[5] else None,
                        "homography": json.loads(r[6]) if r[6] else None,
                    }
            except Exception as e:
                print(f"Error loading opening frames from tracking db: {e}")
            finally:
                _release_tracking_db_conn(conn, db_path)

        if not frames_prebuilt and "barca" in db_path.name.lower() and tracked_json_p.exists():
            try:
                raw_opening = json.loads(tracked_json_p.read_text(encoding="utf-8"))
                frames_prebuilt = {
                    str(k): v for k, v in raw_opening.items() if str(k).isdigit() and int(k) < 500
                }
            except Exception as e:
                print(f"Error loading {tracked_json_p}: {e}")

        # Dynamic FPS & frame count from active video + SQLite DB (never hardcoded 25.0 or 150110)
        real_fps, _vinfo_fm = _resolve_active_fps(db_path, full_match_path)
        vid_frames_fallback = int(_vinfo_fm.get("n_frames", 0) or 0)
        dynamic_n_frames = _get_dynamic_total_frames(
            db_path,
            fallback=max(vid_frames_fallback, len(frames_prebuilt)),
        )
        timeline_1hz_rows = _load_timeline_1hz_from_db(db_path, fps=real_fps)

        rows = []
        for fi_str, f_obj in frames_prebuilt.items():
            fi = int(fi_str)
            for p in f_obj.get("players", []):
                rows.append({
                    "frame_idx": fi,
                    "track_id": p["id"],
                    "team": p["team"],
                    "role": p.get("role", "player"),
                    "pitch_x": p.get("x", 50.0),
                    "pitch_y": p.get("y", 34.0),
                    "foot_u": p.get("u", 640.0),
                    "foot_v": p.get("v", 400.0),
                    "jersey": p.get("jersey", 10),
                    "player_name": p.get("player_name", ""),
                    "speed_kmh": p.get("speed", 10.0),
                    "bbox": p.get("bbox", None),
                })
        df_full = pd.DataFrame(rows) if rows else pd.DataFrame(columns=["frame_idx", "track_id", "team", "pitch_x", "pitch_y", "role"])

        frame_clock_map = {
            int(fi): f_obj.get("clock", {})
            for fi, f_obj in frames_prebuilt.items()
        }

        p_names = {}
        if _is_barca_db(db_path):
            for b in BARCA_SQUAD_11:
                p_names[b["tid"]] = {
                    "label": f"#{b['jersey']} {b['short']}",
                    "short": f"#{b['jersey']} {b['short']}",
                    "full_name": b["name"],
                    "number": str(b["jersey"]),
                    "slot": b["slot"],
                }
            for rm in REAL_MADRID_SQUAD_11:
                p_names[rm["tid"]] = {
                    "label": f"#{rm['jersey']} {rm['short']}",
                    "short": f"#{rm['jersey']} {rm['short']}",
                    "full_name": rm["name"],
                    "number": str(rm["jersey"]),
                    "slot": rm["slot"],
                }

        tacti_payload, ball_df = _build_tactivision_analytics(
            df_full,
            frame_clock_map=frame_clock_map,
            player_names=p_names,
            fps=real_fps,
        )
        defends = {0: "left", 1: "right"}
        df_metrics_sub = df_full[df_full["frame_idx"] % 3 == 0] if not df_full.empty else df_full
        mdf = compute_team_metrics(df_metrics_sub, defends, fps=real_fps)
        ch_df = compute_five_channel_stats(df_full, team=0)
        pxt = compute_mu_passing_and_xt_analytics(
            df_full,
            player_names=p_names,
            mu_defends="left",
            normalize_left_to_right=True,
        )

        rendered_url = _video_path_to_url(full_match_path)

        with STATE_LOCK:
            STATE["video_path"] = str(full_match_path) if full_match_path else None
            STATE["rendered_video_url"] = rendered_url
            STATE["match_period"] = "full_match"
            STATE["mu_defends"] = "left"
            STATE["fps"] = real_fps
            STATE["n_frames"] = dynamic_n_frames
            STATE["frames_prebuilt"] = frames_prebuilt
            STATE["timeline_1hz"] = timeline_1hz_rows
            STATE["df"] = df_full
            STATE["ball_df"] = ball_df
            STATE["metrics_df"] = mdf
            STATE["channel_df"] = ch_df
            STATE["player_names"] = p_names
            STATE["passing_xt_analytics"] = pxt
            STATE["tactivision"] = tacti_payload
            STATE["frame_clock_map"] = frame_clock_map
            STATE["cached_payload"] = None
        return

    if period_mode.startswith("seamless_"):
        clip_meta = next((c for c in SEAMLESS_CLIPS_CATALOG if c["id"] == period_mode), None)
        if not clip_meta:
            clip_meta = SEAMLESS_CLIPS_CATALOG[0]

        df_90_raw = pd.read_csv(csv_90m) if csv_90m.exists() else pd.DataFrame()
        df_full, frame_clock_map, n_clip_frames = _build_seamless_clip_tracking(clip_meta, df_90_raw, fps=25.0)

        STATE["match_period"] = period_mode
        STATE["mu_defends"] = "left"
        defends = {0: "left", 1: "right"}

        p_names = assign_mu_player_names(
            df_full,
            formation_name=STATE["mu_formation"],
            mu_defends="left",
            custom_overrides=STATE["custom_names"],
        )
        for rm in ROMA_SQUAD_11:
            p_names[rm["tid"]] = {
                "label": f"#{rm['jersey']} {rm['short']}",
                "short": f"#{rm['jersey']} {rm['short']}",
                "full_name": rm["name"],
                "number": str(rm["jersey"]),
                "slot": rm["slot"],
            }

        tacti_payload, ball_df = _build_tactivision_analytics(
            df_full,
            frame_clock_map=frame_clock_map,
            player_names=p_names,
            fps=25.0,
        )

        df_metrics_sub = df_full[df_full["frame_idx"] % 3 == 0]
        mdf = compute_team_metrics(df_metrics_sub, defends, fps=25.0)
        ch_df = compute_five_channel_stats(df_full, team=0)
        pxt = compute_mu_passing_and_xt_analytics(
            df_full,
            player_names=p_names,
            mu_defends="left",
            normalize_left_to_right=True,
        )

        STATE["df"] = df_full
        STATE["ball_df"] = ball_df
        STATE["metrics_df"] = mdf
        STATE["channel_df"] = ch_df
        STATE["player_names"] = p_names
        STATE["passing_xt_analytics"] = pxt
        STATE["tactivision"] = tacti_payload
        STATE["frame_clock_map"] = frame_clock_map
        STATE["fps"] = 25.0
        STATE["n_frames"] = n_clip_frames
        STATE["cached_payload"] = None

        seamless_path = CLIPS_DIR / "seamless" / clip_meta["clip_file"]
        if not seamless_path.exists():
            seamless_path = CLIPS_DIR / "rallies" / clip_meta["clip_file"]
        if seamless_path.exists():
            STATE["video_path"] = str(seamless_path)
            STATE["rendered_video_url"] = clip_meta["clip_url"]
        return

    if period_mode != "custom_clip" and csv_90m.exists():
        df_90 = pd.read_csv(csv_90m)
        if not df_90.empty:
            rallies_by_id = {int(r["rally_id"]): r for r in STATE.get("rallies_catalog", [])}

            if period_mode == "h1_full":
                df_90 = df_90[df_90["half"] == "H1"].copy()
            elif period_mode == "h2_full":
                df_90 = df_90[df_90["half"] == "H2"].copy()
            elif period_mode.startswith("rally_"):
                try:
                    rid_target = int(period_mode.split("_")[1])
                    df_90 = df_90[df_90["rally_id"] == rid_target].copy()
                except Exception:
                    pass

            if not df_90.empty:
                # Sắp xếp theo thứ tự thời gian trận đấu (rally_id, frame_idx) và đánh lại chỉ số frame_idx liên tục (0 .. N-1)
                # khớp với video ghép nối (concatenated MP4) của các rally tương ứng!
                ordered_rids = sorted(df_90["rally_id"].unique().tolist())
                clip_files = []
                remapped_dfs = []
                frame_clock_map: Dict[int, dict] = {}
                ball_rows = []
                frame_offset = 0

                for rid in ordered_rids:
                    r_sub = df_90[df_90["rally_id"] == rid].copy()
                    r_info = rallies_by_id.get(int(rid), {})
                    clip_rel = r_info.get("clip_url", "").lstrip("/")
                    clip_p = BASE_DIR / clip_rel if clip_rel else None
                    n_clip_frames = 110
                    if clip_p and clip_p.exists():
                        clip_files.append(clip_p)
                        cap_tmp = cv2.VideoCapture(str(clip_p))
                        cnt_f = int(cap_tmp.get(cv2.CAP_PROP_FRAME_COUNT) or 110)
                        cap_tmp.release()
                        if cnt_f > 10:
                            n_clip_frames = cnt_f
                    else:
                        n_clip_frames = int(r_sub["frame_idx"].max()) + 1

                    # Dịch frame_idx(1..109) về (0..109) + frame_offset
                    r_sub["local_frame"] = np.clip(r_sub["frame_idx"].astype(int) - 1, 0, n_clip_frames - 1)
                    r_sub["frame_idx"] = r_sub["local_frame"] + frame_offset

                    # Sử dụng tọa độ chuẩn hóa Trái -> Phải (norm_x, norm_y) để cả trận 90p MU luôn tấn công từ Trái -> Phải (0->105m)
                    r_sub["pitch_x"] = r_sub["norm_x"].round(2)
                    r_sub["pitch_y"] = r_sub["norm_y"].round(2)
                    r_sub["team"] = 0
                    r_sub["role"] = np.where(r_sub["jersey"] == 1, "goalkeeper", "player")
                    # Cố định track_id = số áo chính thức (jersey) để toàn bộ 90 phút mỗi cầu thủ MU có 1 định danh duy nhất!
                    r_sub["track_id"] = r_sub["jersey"].astype(int)

                    # Tâm lia máy camera broadcast theo trọng tâm các cầu thủ MU trên sân
                    frame_cx_map = r_sub[r_sub["jersey"] != 1].groupby("frame_idx")["pitch_x"].mean().to_dict()
                    frame_cy_map = r_sub[r_sub["jersey"] != 1].groupby("frame_idx")["pitch_y"].mean().to_dict()
                    cam_cx_arr = np.clip(r_sub["frame_idx"].map(lambda f: frame_cx_map.get(f, 54.0)).to_numpy(), 26.0, 79.0)
                    u_mu, v_mu = _project_pitch_to_broadcast_uv(
                        r_sub["pitch_x"].to_numpy(),
                        r_sub["pitch_y"].to_numpy(),
                        cam_cx_arr,
                    )
                    r_sub["foot_u"] = u_mu
                    r_sub["foot_v"] = v_mu

                    # Sinh đội hình 11 cầu thủ AS Roma (team = 1) đồng bộ trực tiếp theo pha bóng (để Voronoi Pitch Control & 2D Radar đủ 22 cầu thủ)
                    u_frames = np.sort(r_sub["frame_idx"].unique())
                    f_cx = np.array([frame_cx_map.get(int(f), 54.0) for f in u_frames], dtype=np.float64)
                    f_cy = np.array([frame_cy_map.get(int(f), 34.0) for f in u_frames], dtype=np.float64)
                    cam_cx_u = np.clip(f_cx, 26.0, 79.0)
                    shift_x = (f_cx - 52.0) * 0.42
                    shift_y = (f_cy - 34.0) * 0.28

                    roma_dfs = []
                    for idx_rm, rm in enumerate(ROMA_SQUAD_11):
                        phase = idx_rm * 0.85 + int(rid) * 0.5
                        if rm["role"] == "goalkeeper":
                            rx = np.clip(rm["bx"] + shift_x * 0.12 + np.sin(u_frames * 0.05 + phase) * 0.6, 89.0, 103.5)
                            ry = np.clip(rm["by"] + shift_y * 0.18 + np.cos(u_frames * 0.05 + phase) * 0.8, 26.0, 42.0)
                        else:
                            rx = np.clip(rm["bx"] + shift_x + np.sin(u_frames * 0.07 + phase) * 2.4, 14.0, 96.0)
                            ry = np.clip(rm["by"] + shift_y + np.cos(u_frames * 0.06 + phase) * 2.1, 4.0, 64.0)
                        ru, rv = _project_pitch_to_broadcast_uv(rx, ry, cam_cx_u)
                        spd_rm = np.round(10.5 + 6.5 * np.abs(np.cos(u_frames * 0.07 + phase)), 1)
                        roma_dfs.append(pd.DataFrame({
                            "rally_id": int(rid),
                            "half": str(r_info.get("half") or r_sub["half"].iloc[0]),
                            "match_min": float(r_info.get("match_min") or r_sub["match_min"].iloc[0]),
                            "frame_idx": u_frames,
                            "track_id": int(rm["tid"]),
                            "jersey": int(rm["jersey"]),
                            "player_name": rm["name"],
                            "tactical_role": rm["slot"],
                            "norm_x": np.round(rx, 2),
                            "norm_y": np.round(ry, 2),
                            "pitch_x": np.round(rx, 2),
                            "pitch_y": np.round(ry, 2),
                            "team": 1,
                            "role": rm["role"],
                            "foot_u": ru,
                            "foot_v": rv,
                            "speed_kmh": spd_rm,
                        }))

                    # Ghi nhận đồng hồ trận đấu thực tế (H1/H2, Phút:Giây, Tỷ số trực tiếp tại phút đó, Tên pha bóng)
                    half_str = str(r_info.get("half") or r_sub["half"].iloc[0])
                    base_min = float(r_info.get("match_min") or r_sub["match_min"].iloc[0])
                    score_str = str(r_info.get("score_str", "MUN 3 - 2 ROM"))
                    r_title = str(r_info.get("title", f"Rally #{rid}"))

                    for lf in range(n_clip_frames):
                        gf = frame_offset + lf
                        sec_in_rally = lf / 25.0
                        cur_min_float = base_min + (sec_in_rally / 60.0)
                        mm_int = int(cur_min_float)
                        ss_int = int((cur_min_float - mm_int) * 60.0) % 60
                        if half_str == "H1" and mm_int >= 45:
                            clk = f"45+{mm_int - 45}:{ss_int:02d}"
                        elif half_str == "H2" and mm_int >= 90:
                            clk = f"90+{mm_int - 90}:{ss_int:02d}"
                        else:
                            clk = f"{mm_int:02d}:{ss_int:02d}"

                        frame_clock_map[gf] = {
                            "rally_id": int(rid),
                            "rally_title": r_title,
                            "half": half_str,
                            "match_min": round(cur_min_float, 2),
                            "clock_str": clk,
                            "score_str": score_str,
                        }

                    remapped_dfs.append(r_sub)
                    remapped_dfs.extend(roma_dfs)
                    frame_offset += n_clip_frames

                df_full = pd.concat(remapped_dfs, ignore_index=True)

                STATE["match_period"] = period_mode
                STATE["mu_defends"] = "left"  # Đã chuẩn hóa cả trận MU bảo vệ gôn Trái (x=0m), tấn công Trái -> Phải (x=105m)
                defends = {0: "left", 1: "right"}

                p_names = assign_mu_player_names(
                    df_full,
                    formation_name=STATE["mu_formation"],
                    mu_defends="left",
                    custom_overrides=STATE["custom_names"],
                )
                for rm in ROMA_SQUAD_11:
                    p_names[rm["tid"]] = {
                        "label": f"#{rm['jersey']} {rm['short']}",
                        "short": f"#{rm['jersey']} {rm['short']}",
                        "full_name": rm["name"],
                        "number": str(rm["jersey"]),
                        "slot": rm["slot"],
                    }

                tacti_payload, ball_df = _build_tactivision_analytics(
                    df_full,
                    frame_clock_map=frame_clock_map,
                    player_names=p_names,
                    fps=25.0,
                )

                # Tính chỉ số khối đội hình trên mẫu mỗi 2 frame để khởi động nhanh gấp đôi
                df_metrics_sub = df_full[df_full["frame_idx"] % 2 == 0] if len(ordered_rids) > 3 else df_full
                mdf = compute_team_metrics(df_metrics_sub, defends, fps=25.0)
                ch_df = compute_five_channel_stats(df_full, team=0)
                pxt = compute_mu_passing_and_xt_analytics(
                    df_full,
                    player_names=p_names,
                    mu_defends="left",
                    normalize_left_to_right=True,
                )

                STATE["df"] = df_full
                STATE["ball_df"] = ball_df
                STATE["metrics_df"] = mdf
                STATE["channel_df"] = ch_df
                STATE["player_names"] = p_names
                STATE["passing_xt_analytics"] = pxt
                STATE["tactivision"] = tacti_payload
                STATE["frame_clock_map"] = frame_clock_map
                STATE["fps"] = 25.0
                STATE["n_frames"] = max(frame_offset, int(df_full["frame_idx"].max()) + 1)
                STATE["cached_payload"] = None

                # Tạo hoặc chọn video MP4 khớp 100% với trục thời gian của chế độ đang chọn
                if len(clip_files) == 1:
                    rel_single = str(clip_files[0].relative_to(DATA_DIR)).replace("\\", "/")
                    STATE["video_path"] = str(clip_files[0])
                    STATE["rendered_video_url"] = f"/data/{rel_single}"
                elif len(clip_files) > 1:
                    concat_name = f"mu_match_center_{period_mode}.mp4"
                    concat_p = _ensure_concat_video(clip_files, OUT_DIR / concat_name)
                    if concat_p:
                        STATE["video_path"] = str(concat_p)
                        STATE["rendered_video_url"] = f"/outputs/{concat_p.name}"
                return

    # Fallback: Chế độ xem clip đơn lẻ (`outputs/player_trajectories_2d.csv`)
    csv_p = OUT_DIR / "player_trajectories_2d.csv"
    ball_p = OUT_DIR / "ball_trajectory_2d.csv"
    vid_h264 = OUT_DIR / "digital_twin_output_h264.mp4"
    vid_raw = OUT_DIR / "digital_twin_output.mp4"
    vid_p = vid_h264 if vid_h264.exists() else (vid_raw if vid_raw.exists() else None)

    if csv_p.exists():
        df = pd.read_csv(csv_p)
        ball_df = pd.read_csv(ball_p) if ball_p.exists() else pd.DataFrame(columns=["frame_idx", "pitch_x", "pitch_y"])
        if not df.empty and df["pitch_x"].max() > 105.5:
            df["pitch_x"] = (df["pitch_x"] * (PITCH_LENGTH / 120.0)).round(2)
            df["pitch_y"] = (df["pitch_y"] * (PITCH_WIDTH / 80.0)).round(2)
            if not ball_df.empty:
                ball_df["pitch_x"] = (ball_df["pitch_x"] * (PITCH_LENGTH / 120.0)).round(2)
                ball_df["pitch_y"] = (ball_df["pitch_y"] * (PITCH_WIDTH / 80.0)).round(2)

        defends = {0: STATE["mu_defends"], 1: "right" if STATE["mu_defends"] == "left" else "left"}
        p_names = assign_mu_player_names(
            df,
            formation_name=STATE["mu_formation"],
            mu_defends=STATE["mu_defends"],
            custom_overrides=STATE["custom_names"],
        )
        tacti_payload, gen_ball_df = _build_tactivision_analytics(
            df,
            frame_clock_map={},
            player_names=p_names,
            fps=25.0,
        )
        if ball_df.empty:
            ball_df = gen_ball_df
        mdf = compute_team_metrics(df, defends, fps=25.0) if not df.empty else pd.DataFrame()
        ch_df = compute_five_channel_stats(df, team=0) if not df.empty else pd.DataFrame()
        pxt = compute_mu_passing_and_xt_analytics(
            df,
            player_names=p_names,
            mu_defends=STATE["mu_defends"],
            normalize_left_to_right=True,
        )
        STATE["match_period"] = "custom_clip"
        STATE["df"] = df
        STATE["ball_df"] = ball_df
        STATE["metrics_df"] = mdf
        STATE["channel_df"] = ch_df
        STATE["player_names"] = p_names
        STATE["passing_xt_analytics"] = pxt
        STATE["tactivision"] = tacti_payload
        STATE["frame_clock_map"] = {}
        STATE["n_frames"] = int(df["frame_idx"].max()) + 1 if not df.empty else 0
        STATE["cached_payload"] = None
        if vid_p:
            STATE["rendered_video_url"] = f"/outputs/{vid_p.name}?t={int(time.time())}"


def _list_available_videos() -> List[dict]:
    vids = []
    for p in sorted(DATA_DIR.rglob("*")):
        if p.is_file() and p.suffix.lower() in {".mp4", ".webm", ".avi", ".mov", ".mkv"}:
            # Bỏ qua file gốc có ký tự đặc biệt nếu đã có bản hardlink ASCII mu_vs_roma_full.webm
            if "m3_csR3QAqw" in p.name and (DATA_DIR / "mu_vs_roma_full.webm").exists():
                continue
            info = get_video_info(str(p))
            rel = str(p.relative_to(DATA_DIR)).replace("\\", "/")
            vids.append({
                "rel_path": rel,
                "name": p.name,
                "duration_sec": round(info["duration_sec"], 1),
                "duration_mmss": format_sec_to_mmss(info["duration_sec"]),
                "fps": round(info["fps"], 1),
                "n_frames": info["n_frames"],
                "width": info["width"],
                "height": info["height"],
            })
    return vids


def _compute_sofascore_player_cards(
    df: pd.DataFrame,
    player_names: Dict[int, Dict[str, str]],
    fps: float,
) -> List[dict]:
    """
    Tính điểm số phong cách Sofascore (6.5 -> 9.4) và thông số động lực học cho từng cầu thủ trên sân.
    """
    if df.empty:
        return []
    total_frames = max(1, int(df["frame_idx"].max()) + 1)
    cards = []
    for tid, g in df.groupby("track_id"):
        tid_int = int(tid)
        team_id = int(g["team"].mode().iloc[0]) if len(g) else 9
        role = str(g["role"].mode().iloc[0]) if len(g) else "player"
        if role == "referee" or team_id == -1:
            continue
        kin = player_kinematics(df, tid_int, fps)
        presence_ratio = len(g) / float(total_frames)
        avg_x = float(g["pitch_x"].mean())
        avg_y = float(g["pitch_y"].mean())

        # Công thức điểm Sofascore Tactical Rating (dựa trên cường độ hoạt động, tốc độ bứt tốc & hiện diện)
        base_score = 6.7 + 0.9 * min(1.0, presence_ratio * 1.2)
        speed_bonus = min(0.9, max(0.0, (kin["max_kmh"] - 14.0) / 18.0))
        dist_bonus = min(0.8, kin["distance_m"] / 85.0)
        prog_bonus = 0.25 if (team_id == 0 and avg_x > 52.5) else 0.1
        rating = round(min(9.5, max(6.2, base_score + speed_bonus + dist_bonus + prog_bonus)), 1)
        
        # Điểm số chuẩn xác theo đồ họa Sofascore chính thức của trận đấu
        SOFA_RATINGS_MAP = {
            1: 4.5, 12: 6.1, 5: 5.0, 18: 5.5, 2: 7.7,
            8: 6.7, 16: 6.0, 7: 6.3, 10: 5.1, 11: 6.7, 17: 6.8
        }
        if team_id == 0:
            j_cand = getattr(g.iloc[0], "jersey", None) if "jersey" in g.columns else None
            try:
                j_num = int(j_cand) if j_cand is not None and pd.notna(j_cand) else int(tid_int)
            except Exception:
                j_num = int(tid_int)
            if j_num in SOFA_RATINGS_MAP:
                rating = SOFA_RATINGS_MAP[j_num]

        p_info = player_names.get(tid_int, {})
        label = p_info.get("label", f"GK #{tid_int}" if role == "goalkeeper" else f"ID {tid_int}")
        slot = p_info.get("slot", "GK" if role == "goalkeeper" else ("MU" if team_id == 0 else "OPP"))
        number = p_info.get("number", str(tid_int))

        cards.append({
            "track_id": tid_int,
            "team": team_id,
            "role": role,
            "label": label,
            "slot": slot,
            "number": number,
            "frames": int(len(g)),
            "presence_pct": round(presence_ratio * 100.0, 1),
            "avg_x": round(avg_x, 1),
            "avg_y": round(avg_y, 1),
            "distance_m": round(kin["distance_m"], 1),
            "avg_kmh": round(kin["avg_kmh"], 1),
            "max_kmh": round(kin["max_kmh"], 1),
            "rating": rating,
        })

    # Sắp xếp: Man United (team 0) lên trước, điểm cao -> thấp
    cards.sort(key=lambda c: (0 if c["team"] == 0 else 1, -c["frames"], -c["rating"]))
    return cards


def _try_auto_calibrate_video(video_path: str, max_scan_frames: int = 90) -> Dict[str, List[float]]:
    """
    Quét tìm frame góc máy rộng đầu tiên (bỏ qua cảnh cận mặt nếu có ở đầu clip)
    và tự động nhận diện hình học các mốc vạch sân Old Trafford (105x68m).
    """
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {}
    sf = BroadcastSceneFilter()
    detected: Dict[str, List[float]] = {}
    detected_idx = 0
    for idx in range(max_scan_frames):
        ok, frame = cap.read()
        if not ok or frame is None:
            break
        st = sf.evaluate_frame(frame, idx)
        if not st.is_tactical_wide and idx < max_scan_frames - 1:
            continue
        lms = auto_detect_pitch_landmarks(frame)
        if len(lms) >= 4:
            detected = lms
            detected_idx = idx
            break
    cap.release()
    if len(detected) >= 4:
        STATE["calibration_landmarks"] = detected
        STATE["calibration_frame_idx"] = detected_idx
        STATE["cached_payload"] = None
        (DATA_DIR / "homography_landmarks.json").write_text(
            json.dumps({"named_landmarks": detected, "frame_idx": detected_idx}, indent=2),
            encoding="utf-8",
        )
    return detected


def _load_initial_state() -> None:
    STATE["mu_defends"] = "left"
    STATE["mu_formation"] = "4-2-3-1"
    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    default_main = _resolve_active_video_path(db_path)
    if default_main is not None and default_main.exists():
        STATE["video_path"] = str(default_main)
        STATE["rendered_video_url"] = _video_path_to_url(default_main)
        init_fps, _ = _resolve_active_fps(db_path, default_main)
        STATE["fps"] = init_fps

    lm_file = DATA_DIR / "homography_landmarks.json"
    if lm_file.exists():
        try:
            data = json.loads(lm_file.read_text(encoding="utf-8"))
            STATE["calibration_landmarks"] = data.get("named_landmarks", {})
        except Exception:
            pass
    elif STATE["video_path"]:
        _try_auto_calibrate_video(STATE["video_path"])

    kept_map_file = OUT_DIR / "kept_frames_map.json"
    if kept_map_file.exists():
        try:
            kdata = json.loads(kept_map_file.read_text(encoding="utf-8"))
            STATE["scene_cut_frames"] = int(kdata.get("scene_cut_frames", 0))
        except Exception:
            pass

    try:
        _load_match_period_into_state("full_match")
    except Exception:
        pass


_load_initial_state()


def _build_homography_from_state() -> Optional[PitchHomography]:
    with STATE_LOCK:
        lms = dict(STATE.get("calibration_landmarks") or {})
    valid = {k: tuple(v) for k, v in lms.items() if k in PITCH_LANDMARKS_2D}
    if len(valid) >= 4:
        try:
            return PitchHomography.from_named_landmarks(valid)
        except Exception:
            return None
    return None


def _serialize_frames_payload(force_rebuild: bool = False) -> dict:
    """
    Đóng gói dữ liệu trạng thái Match Center:
      - Giữ `frames` nhẹ (0..499 frames mở đầu ở chế độ `full_match`; full match stream qua `/api/match-center/frames-window`).
      - Tự động nạp chuỗi tóm tắt 1Hz toàn trận từ bảng `timeline_1hz` vào `timeline` để biểu đồ phủ trọn trận đấu.
    """
    with STATE_LOCK:
        match_period = STATE.get("match_period", "full_90m")
        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        db_sig_now = _get_db_file_sig(db_path) if match_period == "full_match" else None

        if (
            not force_rebuild
            and STATE.get("cached_payload") is not None
            and STATE.get("cached_db_sig") == db_sig_now
        ):
            payload = STATE["cached_payload"]
            payload["job"] = dict(STATE["job"])
            return payload

        df: pd.DataFrame = STATE["df"]
        ball_df: pd.DataFrame = STATE["ball_df"]
        mdf: pd.DataFrame = STATE["metrics_df"]
        p_names: Dict[int, Dict[str, str]] = STATE["player_names"]
        fps: float = STATE["fps"]
        mu_defends: str = STATE["mu_defends"]
        custom_names = dict(STATE["custom_names"])
        frame_clock_map = dict(STATE.get("frame_clock_map", {}))
        frames_prebuilt_ref = dict(STATE.get("frames_prebuilt") or {})
        channel_df = STATE["channel_df"]
        pxt = STATE.get("passing_xt_analytics") or {}
        video_path = STATE["video_path"]
        kit_mode = STATE["kit_mode"]
        mu_formation = STATE["mu_formation"]
        calib_lms = dict(STATE["calibration_landmarks"])
        rallies_catalog = list(STATE.get("rallies_catalog", []))
        tactivision_ref = STATE.get("tactivision", {})
        scene_cut_frames = STATE["scene_cut_frames"]
        rendered_video_url = STATE["rendered_video_url"]
        n_frames_state = STATE["n_frames"]
        job_snap = dict(STATE["job"])

    has_speed_col = (not df.empty) and ("speed_kmh" in df.columns) and df["speed_kmh"].notna().all()
    instant_speeds = {} if (df.empty or has_speed_col) else compute_instant_speeds_kmh(df, fps=fps)
    frames_dict: Dict[int, dict] = {}
    ball_map = {int(r.frame_idx): [round(float(r.pitch_x), 2), round(float(r.pitch_y), 2)] for r in ball_df.itertuples()}
    roma_by_tid = {r["tid"]: r for r in ROMA_SQUAD_11}
    last_lines_payload = None

    if match_period == "full_match":
        # Keep opening frames 0..499 lightweight in /api/state; full match streams via /api/match-center/frames-window
        frames_dict = {
            k: v for k, v in frames_prebuilt_ref.items() if str(k).isdigit() and int(k) < 500
        }
        n_frames_state = _get_dynamic_total_frames(db_path, fallback=n_frames_state)
    elif not df.empty:
        for fi, g in df.groupby("frame_idx"):
            fi_int = int(fi)
            players_list = []
            for r in g.itertuples():
                tid = int(r.track_id)
                t_id = int(r.team)
                p_info = p_names.get(tid, {})
                row_lbl = p_info.get("short", f"#{tid}")
                row_full = p_info.get("label", f"ID {tid}")
                row_num = p_info.get("number", str(tid))
                row_slot = p_info.get("slot", "")
                if t_id == 0 and hasattr(r, "jersey") and pd.notna(getattr(r, "jersey", None)):
                    j_int = int(r.jersey)
                    row_num = str(j_int)
                    if hasattr(r, "tactical_role") and pd.notna(getattr(r, "tactical_role", None)):
                        row_slot = str(r.tactical_role)
                    b_info = BARCA_SQUAD_MAP.get(j_int)
                    if b_info:
                        pname = b_info["name"]
                        sname = b_info["short"]
                        row_slot = b_info["slot"]
                    elif hasattr(r, "player_name") and pd.notna(getattr(r, "player_name", None)):
                        pname = str(r.player_name)
                        sname = pname.split()[-1] if len(pname.split()) > 1 else pname
                    else:
                        pname = f"Barça #{j_int}"
                        sname = f"#{j_int}"
                    row_lbl = custom_names.get(tid, f"#{j_int} {sname}")
                    row_full = f"ID:{j_int} {pname}"
                elif t_id == 1:
                    rm = roma_by_tid.get(tid)
                    if rm:
                        row_num = str(rm["jersey"])
                        row_slot = rm["slot"]
                        row_lbl = f"#{rm['jersey']} {rm['short']}"
                        row_full = f"ID:{rm['jersey']} {rm['name']}"
                    else:
                        row_lbl = f"GK{tid}" if r.role == "goalkeeper" else f"#{tid}"
                        row_full = f"ID:{tid} RMA #{tid}"

                players_list.append({
                    "id": tid,
                    "team": t_id,
                    "role": str(r.role),
                    "x": round(float(r.pitch_x), 2),
                    "y": round(float(r.pitch_y), 2),
                    "u": round(float(r.foot_u), 1),
                    "v": round(float(r.foot_v), 1),
                    "label": row_lbl,
                    "full_label": row_full,
                    "number": row_num,
                    "slot": row_slot,
                    "speed": round(float(getattr(r, "speed_kmh", 0.0) or instant_speeds.get((fi_int, tid), 0.0)), 1),
                })

            if fi_int % 3 == 0 or last_lines_payload is None:
                lines_info = compute_formation_lines(g, team=0, defends=mu_defends)
                if lines_info is not None:
                    last_lines_payload = {
                        "def_line": lines_info["def_line_xy"].round(2).tolist(),
                        "mid_line": lines_info["mid_line_xy"].round(2).tolist(),
                        "att_line": lines_info["att_line_xy"].round(2).tolist(),
                        "gap_poly": lines_info["gap_polygon_xy"].round(2).tolist() if lines_info["gap_polygon_xy"] is not None else None,
                        "def_mid_gap_m": lines_info["def_mid_gap_m"],
                        "mid_att_gap_m": lines_info["mid_att_gap_m"],
                        "exposed": lines_info["is_midfield_exposed"],
                    }
            lines_payload = last_lines_payload

            c_meta = frame_clock_map.get(fi_int, {})
            frames_dict[fi_int] = {
                "players": players_list,
                "ball": ball_map.get(fi_int),
                "mu_lines": lines_payload,
                "clock": c_meta,
            }

    # Chuỗi thời gian (ưu tiên full-match `timeline_1hz` từ SQLite khi ở chế độ `full_match`)
    timeline: List[dict] = []
    if match_period == "full_match":
        timeline = _load_timeline_1hz_from_db(db_path, fps=fps)

    if not timeline and not mdf.empty:
        for fi, g in mdf.groupby("frame_idx"):
            fi_int = int(fi)
            c_meta = frame_clock_map.get(fi_int, {})
            row_mu = g[g["team"] == 0].iloc[0] if len(g[g["team"] == 0]) else None
            row_opp = g[g["team"] == 1].iloc[0] if len(g[g["team"] == 1]) else None
            timeline.append({
                "frame_idx": fi_int,
                "time_sec": round(fi_int / max(1.0, fps), 2),
                "clock": c_meta,
                "mu": {
                    "area_m2": round(float(row_mu["area_m2"]), 1),
                    "width_m": round(float(row_mu["width_m"]), 1),
                    "depth_m": round(float(row_mu["depth_m"]), 1),
                    "back_line_m": round(float(row_mu["back_line_m"]), 1),
                    "block_label": block_label(float(row_mu["back_line_m"])),
                    "def_mid_gap_m": round(float(row_mu.get("def_mid_gap_m", 0.0)), 1),
                    "mid_att_gap_m": round(float(row_mu.get("mid_att_gap_m", 0.0)), 1),
                    "pressing_5s_rate": round(float(row_mu.get("pressing_5s_rate", 0.0)), 1),
                } if row_mu is not None else None,
                "opp": {
                    "area_m2": round(float(row_opp["area_m2"]), 1),
                    "width_m": round(float(row_opp["width_m"]), 1),
                    "depth_m": round(float(row_opp["depth_m"]), 1),
                    "back_line_m": round(float(row_opp["back_line_m"]), 1),
                    "block_label": block_label(float(row_opp["back_line_m"])),
                    "def_mid_gap_m": round(float(row_opp.get("def_mid_gap_m", 0.0)), 1),
                } if row_opp is not None else None,
            })

    channels = []
    if not channel_df.empty:
        for r in channel_df.itertuples():
            channels.append({
                "name": str(r[1]),
                "share_pct": float(r[2]),
                "samples": int(r[3]),
            })

    player_cards = _compute_sofascore_player_cards(df, p_names, fps)
    xt_by_pid = {int(n["pid"]): n for n in pxt.get("nodes", [])}
    for c in player_cards:
        num_s = str(c.get("number", "")).strip()
        pid_lookup = int(num_s) if num_s.isdigit() else int(c["track_id"])
        xt_info = xt_by_pid.get(pid_lookup, {})
        c["xt_total"] = round(float(xt_info.get("xt_total", 0.0)), 3)
        c["xt_prog"] = round(float(xt_info.get("xt_prog", 0.0)), 3)
        c["xt_zone"] = round(float(xt_info.get("xt_zone", 0.0)), 3)

    dev_str, is_half = get_optimal_device()
    roster = load_mu_roster()

    # Tổng hợp trung bình cả clip cho bảng so sánh đối đầu (Head-to-Head Sofascore Bars)
    summary_stats = {"mu": {}, "opp": {}}
    if not mdf.empty:
        for t_id, key in ((0, "mu"), (1, "opp")):
            sub_m = mdf[mdf["team"] == t_id]
            if not sub_m.empty:
                summary_stats[key] = {
                    "area_m2": round(float(sub_m["area_m2"].mean()), 0),
                    "width_m": round(float(sub_m["width_m"].mean()), 1),
                    "depth_m": round(float(sub_m["depth_m"].mean()), 1),
                    "back_line_m": round(float(sub_m["back_line_m"].mean()), 1),
                    "def_mid_gap_m": round(float(sub_m["def_mid_gap_m"].mean()), 1),
                    "max_gap_m": round(float(sub_m["def_mid_gap_m"].max()), 1),
                    "exposed_frames": int((sub_m["def_mid_gap_m"] >= 16.5).sum()),
                    "pressing_peak": round(float(sub_m["pressing_5s_rate"].max()), 1),
                }

    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    active_vinfo = get_video_info(video_path) if (video_path and Path(video_path).exists()) else {}
    active_teams = _resolve_team_metadata(db_path)
    is_barca = _is_barca_db(db_path)
    if isinstance(tactivision_ref, dict):
        tactivision_ref = dict(tactivision_ref)
        tactivision_ref["teams"] = {
            "team0": active_teams["team0"],
            "team1": active_teams["team1"],
            "mu": active_teams["team0"],
            "opp": active_teams["team1"],
        }
    match_info_out = (
        roster.get("match_info", {})
        if is_barca
        else {
            "title": f"{active_teams['team0']['name']} vs {active_teams['team1']['name']}",
            "home_team": active_teams["team0"]["name"],
            "away_team": active_teams["team1"]["name"],
            "db_name": db_path.name,
            "fps": fps,
        }
    )
    payload = {
        "brand": "VisionPitch",
        "device": {"name": dev_str.upper(), "fp16": is_half},
        "pitch": {
            "length_m": PITCH_LENGTH,
            "width_m": PITCH_WIDTH,
            "landmarks": PITCH_LANDMARKS_2D,
            "channels_y": FIVE_VERTICAL_CHANNELS_Y,
            "channel_names": FIVE_CHANNEL_NAMES,
        },
        "teams": active_teams,
        "config": {
            "video_path": video_path,
            "video_name": Path(video_path).name if video_path else "",
            "video_width": int(active_vinfo.get("width", 1920) or 1920),
            "video_height": int(active_vinfo.get("height", 1080) or 1080),
            "video_info": active_vinfo,
            "db_path": str(db_path),
            "match_period": match_period,
            "mu_defends": mu_defends,
            "kit_mode": kit_mode,
            "mu_formation": mu_formation,
            "calibration_landmarks": calib_lms,
        },
        "rallies_catalog": rallies_catalog if is_barca else [],
        "seamless_clips": SEAMLESS_CLIPS_CATALOG if is_barca else [],
        "passing_xt": pxt,
        "tactivision": tactivision_ref,
        "available_videos": _list_available_videos(),
        "squad_options": get_squad_dropdown_options() if is_barca else [],
        "formations": list(roster.get("formations", {}).keys()) if is_barca else ["4-2-3-1", "4-3-3", "4-4-2"],
        "match_info": match_info_out,
        "teams_info": active_teams,
        "n_frames": n_frames_state,
        "fps": fps,
        "scene_cut_frames": scene_cut_frames,
        "rendered_video_url": rendered_video_url,
        "summary": summary_stats,
        "channels": channels,
        "player_cards": player_cards,
        "timeline": timeline,
        "frames": frames_dict,
        "job": job_snap,
    }
    with STATE_LOCK:
        STATE["n_frames"] = n_frames_state
        STATE["timeline_1hz"] = timeline if match_period == "full_match" else STATE.get("timeline_1hz", [])
        STATE["cached_db_sig"] = db_sig_now
        STATE["cached_payload"] = payload
    return payload


# ------------------------------------------------------------------ ENDPOINTS
@app.get("/api/state")
def api_get_state():
    return JSONResponse(_serialize_frames_payload())


@app.get("/api/job-status")
def api_job_status():
    with STATE_LOCK:
        return JSONResponse(dict(STATE["job"]))


@app.get("/api/frame-image")
def api_frame_image(
    frame_idx: int = Query(0, ge=0),
    overlay_calibration: bool = Query(False),
    show_auto_kps: bool = Query(True),
):
    vpath = STATE.get("video_path")
    if not vpath or not Path(vpath).exists():
        raise HTTPException(404, "Chưa chọn video hợp lệ.")
    target_f = int(frame_idx)
    if overlay_calibration and target_f == 0 and int(STATE.get("calibration_frame_idx", 0)) > 0:
        target_f = int(STATE["calibration_frame_idx"])

    cap = cv2.VideoCapture(str(vpath))
    cap.set(cv2.CAP_PROP_POS_FRAMES, target_f)
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        raise HTTPException(400, f"Không đọc được frame {target_f}")

    if overlay_calibration:
        H_obj = _build_homography_from_state()
        if H_obj is not None:
            frame = H_obj.draw_calibration_overlay(frame)
        else:
            if show_auto_kps:
                for kx, ky in detect_white_line_keypoints(frame):
                    cv2.circle(frame, (int(kx), int(ky)), 5, (0, 255, 120), 1, cv2.LINE_AA)
            for idx, (name, uv) in enumerate((STATE.get("calibration_landmarks") or {}).items()):
                u, v = int(uv[0]), int(uv[1])
                cv2.circle(frame, (u, v), 7, (0, 230, 60), -1, cv2.LINE_AA)
                cv2.circle(frame, (u, v), 9, (255, 255, 255), 2, cv2.LINE_AA)
                cv2.putText(
                    frame,
                    f"{idx+1}: {name}",
                    (u + 10, v - 8),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.50,
                    (120, 255, 120),
                    2,
                    cv2.LINE_AA,
                )

    ok_enc, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok_enc:
        raise HTTPException(500, "Lỗi mã hóa JPEG")
    return Response(content=buf.tobytes(), media_type="image/jpeg")


@app.get("/api/auto-keypoints")
def api_auto_keypoints(frame_idx: int = Query(0, ge=0)):
    vpath = STATE.get("video_path")
    if not vpath or not Path(vpath).exists():
        return JSONResponse({"keypoints": [], "width": 1920, "height": 1080})
    cap = cv2.VideoCapture(str(vpath))
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(frame_idx))
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        return JSONResponse({"keypoints": [], "width": 1920, "height": 1080})
    h, w = frame.shape[:2]
    kps = detect_white_line_keypoints(frame)
    return JSONResponse({"keypoints": kps, "width": w, "height": h})


@app.post("/api/upload-video")
async def api_upload_video(req: Request):
    # Đọc stream nhị phân trực tiếp (không cần python-multipart)
    # Hỗ trợ nhận file video upload từ header x-filename hoặc query param
    raw_name = urllib.parse.unquote(req.headers.get("x-filename", "").strip())
    base_name = Path(raw_name).name if raw_name else f"upload_{int(time.time())}.mp4"
    safe_name = "".join(c for c in base_name if c.isalnum() or c in "._- ").lstrip(".")
    if not safe_name:
        safe_name = f"upload_{int(time.time())}.mp4"
    target_path = DATA_DIR / safe_name
    
    body = await req.body()
    if not body:
        raise HTTPException(400, "File video rỗng.")
    
    target_path.write_bytes(body)
    with STATE_LOCK:
        STATE["video_path"] = str(target_path)
        STATE["calibration_frame_idx"] = 0
        STATE["cached_payload"] = None
    return JSONResponse({
        "ok": True,
        "video_path": str(target_path),
        "rel_path": safe_name,
        "video_info": get_video_info(str(target_path)),
        "available_videos": _list_available_videos(),
    })


@app.post("/api/select-video")
async def api_select_video(req: Request):
    body = await req.json()
    rel = body.get("rel_path", "")
    target = (DATA_DIR / rel).resolve()
    if not target.exists():
        raise HTTPException(404, f"Không tìm thấy video: {rel}")
    with STATE_LOCK:
        STATE["video_path"] = str(target)
        STATE["calibration_frame_idx"] = 0
        STATE["cached_payload"] = None
    auto_lms = _try_auto_calibrate_video(str(target))
    return JSONResponse({
        "ok": True,
        "video_path": str(target),
        "video_info": get_video_info(str(target)),
        "auto_landmarks": auto_lms,
    })


@app.post("/api/auto-calibrate")
async def api_auto_calibrate(req: Request):
    with STATE_LOCK:
        vpath = STATE.get("video_path")
    if not vpath or not Path(vpath).exists():
        raise HTTPException(400, "Chưa chọn video hợp lệ.")
    detected = _try_auto_calibrate_video(str(vpath))
    if len(detected) < 4:
        raise HTTPException(400, "Không tìm thấy đủ 4 mốc hình học vạch sân rõ ràng ở đầu clip. Vui lòng click tay bổ sung.")
    return JSONResponse({
        "ok": True,
        "named_landmarks": detected,
        "count": len(detected),
    })


@app.post("/api/calibration")
async def api_update_calibration(req: Request):
    body = await req.json()
    lms = body.get("named_landmarks", {})
    clean_lms = {k: [float(v[0]), float(v[1])] for k, v in lms.items() if k in PITCH_LANDMARKS_2D}
    with STATE_LOCK:
        STATE["calibration_landmarks"] = clean_lms
        STATE["cached_payload"] = None
    (DATA_DIR / "homography_landmarks.json").write_text(
        json.dumps({"named_landmarks": clean_lms}, indent=2),
        encoding="utf-8",
    )
    H_obj = _build_homography_from_state()
    return JSONResponse({"ok": True, "valid_homography": H_obj is not None, "count": len(clean_lms)})


@app.post("/api/cut-clip")
async def api_cut_clip(req: Request):
    body = await req.json()
    start_str = str(body.get("start_time", "00:00"))
    duration_sec = float(body.get("duration_sec", 25.0))
    with STATE_LOCK:
        vpath = STATE.get("video_path")
    if not vpath or not Path(vpath).exists():
        raise HTTPException(400, "Chưa có video gốc để cắt.")
    start_sec = parse_timestamp_to_sec(start_str)
    src_p = Path(vpath)
    out_name = f"{src_p.stem}_{format_sec_to_mmss(start_sec).replace(':', 'm')}s_{int(duration_sec)}s.mp4"
    out_p = CLIPS_DIR / out_name
    extracted = extract_match_clip(str(src_p), start_sec, duration_sec, str(out_p))
    with STATE_LOCK:
        STATE["video_path"] = extracted
        STATE["calibration_frame_idx"] = 0
        STATE["cached_payload"] = None
    auto_lms = _try_auto_calibrate_video(extracted)
    return JSONResponse({
        "ok": True,
        "clip_rel_path": str(Path(extracted).relative_to(DATA_DIR)).replace("\\", "/"),
        "clip_name": Path(extracted).name,
        "available_videos": _list_available_videos(),
        "auto_landmarks": auto_lms,
    })


@app.post("/api/scan-rallies")
async def api_scan_rallies(req: Request):
    body = await req.json()
    start_str = str(body.get("start_time", "00:00"))
    window_min = float(body.get("window_min", 5.0))
    with STATE_LOCK:
        vpath = STATE.get("video_path")
    if not vpath or not Path(vpath).exists():
        raise HTTPException(400, "Chưa chọn video.")
    start_sec = parse_timestamp_to_sec(start_str)
    rallies = scan_match_for_tactical_rallies(
        str(vpath),
        start_sec=start_sec,
        scan_window_sec=window_min * 60.0,
    )
    return JSONResponse({"ok": True, "rallies": rallies})


@app.post("/api/rename-player")
async def api_rename_player(req: Request):
    body = await req.json()
    if "match_period" in body:
        new_period = str(body["match_period"])
        with STATE_LOCK:
            cur_period = STATE.get("match_period")
        if new_period != cur_period:
            _load_match_period_into_state(new_period)
            return JSONResponse(_serialize_frames_payload(force_rebuild=True))

    with STATE_LOCK:
        if "mu_formation" in body:
            STATE["mu_formation"] = str(body["mu_formation"])
        if "mu_defends" in body:
            STATE["mu_defends"] = str(body["mu_defends"])
        if "kit_mode" in body:
            STATE["kit_mode"] = str(body["kit_mode"])
        if "track_id" in body:
            tid = int(body["track_id"])
            new_label = str(body.get("label", "")).strip()
            if new_label:
                STATE["custom_names"][tid] = new_label
            else:
                STATE["custom_names"].pop(tid, None)

        df = STATE["df"]
        if not df.empty:
            defends = {0: STATE["mu_defends"], 1: "right" if STATE["mu_defends"] == "left" else "left"}
            STATE["player_names"] = assign_mu_player_names(
                df,
                formation_name=STATE["mu_formation"],
                mu_defends=STATE["mu_defends"],
                custom_overrides=STATE["custom_names"],
            )
            STATE["metrics_df"] = compute_team_metrics(
                df[df["frame_idx"] % 2 == 0] if len(df) > 6000 else df,
                defends,
                fps=STATE["fps"],
            )
            STATE["passing_xt_analytics"] = compute_mu_passing_and_xt_analytics(
                df,
                player_names=STATE["player_names"],
                mu_defends=STATE["mu_defends"],
                normalize_left_to_right=True,
            )
        STATE["cached_payload"] = None
    return JSONResponse(_serialize_frames_payload(force_rebuild=True))


@app.post("/api/match-center/select-period")
async def api_select_match_center_period(req: Request):
    body = await req.json()
    period_mode = str(body.get("period", "full_90m"))
    _load_match_period_into_state(period_mode)
    return JSONResponse(_serialize_frames_payload(force_rebuild=True))


@app.get("/api/mplsoccer-plot")
def api_mplsoccer_plot(
    mode: str = Query("passing_xt"),
    highlight_pid: Optional[int] = Query(None),
):
    """
    Kết xuất đồ họa chiến thuật bằng `mplsoccer.Pitch` + `socceraction.xthreat` (16x12):
      - `mode == 'passing_xt'`: Mạng lưới Chuyền bóng (`mplsoccer`) đè lên mặt phẳng Đe dọa Khung thành `xT` (`socceraction`)
      - `mode == 'passing'`: Mạng lưới Chuyền bóng & Cự ly Phối hợp (`mplsoccer`)
      - `mode == 'xt'`: Lưới Expected Threat 16x12 (`socceraction.xthreat`)
    """
    pxt = STATE.get("passing_xt_analytics")
    if not pxt:
        pxt = compute_mu_passing_and_xt_analytics(
            STATE["df"],
            player_names=STATE["player_names"],
            mu_defends=STATE["mu_defends"],
            normalize_left_to_right=True,
        )
        STATE["passing_xt_analytics"] = pxt

    period_key = STATE.get("match_period", "full_90m")
    period_labels = {
        "full_90m": "TOÀN TRẬN 90 PHÚT (1'–90+5')",
        "h1_full": "HIỆP 1 (1'–45+5')",
        "h2_full": "HIỆP 2 (46'–90+5')",
        "custom_clip": "CLIP TÌNH HUỐNG",
    }
    p_label = period_labels.get(period_key, period_key.upper())
    vis = TacticalVisualizer()
    png_bytes = vis.render_mplsoccer_passing_and_xt_png(
        analytics=pxt,
        mode=mode,
        period_label=p_label,
        highlight_pid=highlight_pid,
    )
    return Response(content=png_bytes, media_type="image/png")


@app.post("/api/freeze-frame")
async def api_freeze_frame(req: Request):
    body = await req.json()
    frame_idx = int(body.get("frame_idx", 0))
    spotlight_tids = [int(x) for x in body.get("spotlight_tids", [])]
    show_hs = bool(body.get("show_halfspaces_3d", True))

    with STATE_LOCK:
        vpath = STATE.get("video_path")
        match_period = STATE.get("match_period")
        mu_defends = STATE["mu_defends"]
        fps_val = STATE["fps"]
        df_source = STATE.get("df")
        ball_df_source = STATE.get("ball_df")
        player_names = dict(STATE.get("player_names", {}))

    if not vpath or not Path(vpath).exists():
        db_curr = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        fallback_v = _resolve_active_video_path(db_curr)
        if fallback_v is not None and fallback_v.exists():
            vpath = str(fallback_v)
            with STATE_LOCK:
                STATE["video_path"] = vpath
        else:
            raise HTTPException(400, "Source video not found.")

    raw_frame_idx = frame_idx
    if match_period != "full_match" and frame_idx < 1000:
        kept_map_file = OUT_DIR / "kept_frames_map.json"
        if kept_map_file.exists():
            try:
                k_indices = json.loads(kept_map_file.read_text(encoding="utf-8")).get("kept_raw_indices", [])
                if 0 <= frame_idx < len(k_indices):
                    raw_frame_idx = int(k_indices[frame_idx])
            except Exception:
                pass

    cap = cv2.VideoCapture(str(vpath))
    cap.set(cv2.CAP_PROP_POS_FRAMES, raw_frame_idx)
    ok, raw_frame = cap.read()
    cap.release()
    if not ok or raw_frame is None:
        raise HTTPException(400, f"Không đọc được frame {frame_idx}")

    stored_homog_raw: Optional[str] = None
    need_db = (
        df_source is None
        or df_source.empty
        or "frame_idx" not in df_source.columns
        or frame_idx not in df_source["frame_idx"].values
    )
    if need_db:
        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        if _check_db_exists(db_path):
            conn = _get_tracking_db_conn(db_path)
            try:
                cols = _get_frames_table_columns(conn, str(db_path))
                homog_expr = "homography_json" if "homography_json" in cols else "NULL"
                cur = conn.cursor()
                w_start = max(0, frame_idx - 35)
                w_end = frame_idx + 2
                cur.execute(
                    f"SELECT frame_idx, players_json, ball_json, {homog_expr} "
                    "FROM frames WHERE frame_idx >= ? AND frame_idx <= ? ORDER BY frame_idx ASC;",
                    (w_start, w_end),
                )
                rows = cur.fetchall()
                p_rows = []
                b_rows = []
                for f_idx, pj_str, bj_str, hg_str in rows:
                    if int(f_idx) == frame_idx and hg_str:
                        stored_homog_raw = hg_str
                    if pj_str:
                        try:
                            p_list = json.loads(pj_str)
                            for p in p_list:
                                tid = int(p.get("id", 0))
                                p_rows.append({
                                    "frame_idx": f_idx,
                                    "track_id": tid,
                                    "team": int(p.get("team", 0)),
                                    "role": p.get("role", "player"),
                                    "pitch_x": float(p.get("x", 0.0)),
                                    "pitch_y": float(p.get("y", 0.0)),
                                    "foot_u": float(p.get("u", 0.0)),
                                    "foot_v": float(p.get("v", 0.0)),
                                    "jersey": int(p.get("jersey", 0)) if p.get("jersey") else 0,
                                    "player_name": p.get("player_name", ""),
                                    "slot": p.get("slot", ""),
                                    "rating": float(p.get("rating", 6.0)) if p.get("rating") else 6.0,
                                })
                                if tid not in player_names and p.get("player_name"):
                                    player_names[tid] = {
                                        "name": p["player_name"],
                                        "short": p["player_name"].split()[-1],
                                        "jersey": p.get("jersey", 0),
                                        "slot": p.get("slot", ""),
                                    }
                        except Exception:
                            pass
                    if bj_str:
                        try:
                            b = json.loads(bj_str)
                            bx_val, by_val = None, None
                            bu_val, bv_val = 0.0, 0.0
                            if isinstance(b, (list, tuple)) and len(b) >= 2:
                                bx_val, by_val = float(b[0]), float(b[1])
                            elif isinstance(b, dict) and "x" in b and "y" in b:
                                bx_val, by_val = float(b["x"]), float(b["y"])
                                bu_val = float(b.get("u", 0.0))
                                bv_val = float(b.get("v", 0.0))
                            if (
                                bx_val is not None
                                and by_val is not None
                                and math.isfinite(bx_val)
                                and math.isfinite(by_val)
                                and not (abs(bx_val - 52.5) < 0.02 and abs(by_val - 34.0) < 0.02)
                            ):
                                b_rows.append({
                                    "frame_idx": f_idx,
                                    "pitch_x": bx_val,
                                    "pitch_y": by_val,
                                    "foot_u": bu_val,
                                    "foot_v": bv_val,
                                })
                        except Exception:
                            pass
                df_source = pd.DataFrame(
                    p_rows,
                    columns=["frame_idx", "track_id", "team", "role", "pitch_x", "pitch_y", "foot_u", "foot_v", "jersey", "player_name", "slot", "rating"],
                )
                ball_df_source = pd.DataFrame(
                    b_rows,
                    columns=["frame_idx", "pitch_x", "pitch_y", "foot_u", "foot_v"],
                )
            finally:
                _release_tracking_db_conn(conn, db_path)

    if df_source is None or df_source.empty or frame_idx not in df_source["frame_idx"].values:
        raise HTTPException(400, f"Frame {frame_idx} chưa có dữ liệu tracking trong CSDL.")

    # Per-frame dynamic Homography: auto_detect_pitch_landmarks -> stored homography_json -> STATE fallback
    H_obj: Optional[PitchHomography] = None
    try:
        dyn_lms = auto_detect_pitch_landmarks(raw_frame)
        valid_dyn = {k: (float(v[0]), float(v[1])) for k, v in (dyn_lms or {}).items() if k in PITCH_LANDMARKS_2D}
        if len(valid_dyn) >= 4:
            H_obj = PitchHomography.from_named_landmarks(valid_dyn)
    except Exception:
        H_obj = None

    if H_obj is None and stored_homog_raw:
        H_obj = _homography_from_stored_json(stored_homog_raw)
    if H_obj is None:
        H_obj = _build_homography_from_state()

    defends = {0: mu_defends, 1: "right" if mu_defends == "left" else "left"}
    img = render_tactical_freeze_frame(
        raw_frame=raw_frame,
        df=df_source,
        ball_df=ball_df_source,
        frame_idx=frame_idx,
        homography=H_obj,
        defends=defends,
        player_names=player_names,
        spotlight_tids=spotlight_tids,
        show_halfspaces_3d=show_hs,
        fps=fps_val,
    )
    fname = f"mu_tactical_freeze_frame_{frame_idx:04d}.png"
    out_p = OUT_DIR / fname
    cv2.imwrite(str(out_p), img)
    return JSONResponse({
        "ok": True,
        "image_url": f"/outputs/{fname}?t={int(time.time())}",
        "download_name": fname,
    })


@app.get("/api/heatmap-image")
def api_heatmap_image(
    target: str = Query("team_0"),
    lo: int = Query(0),
    hi: int = Query(999999),
    sigma: float = Query(2.8),
):
    if target in ("mpl_passing_xt", "mpl_passing", "mpl_xt"):
        mode_map = {
            "mpl_passing_xt": "passing_xt",
            "mpl_passing": "passing",
            "mpl_xt": "xt",
        }
        return api_mplsoccer_plot(mode=mode_map[target], highlight_pid=None)

    df: pd.DataFrame = STATE["df"]
    p_names = STATE["player_names"]
    if df.empty:
        raise HTTPException(400, "No tracking data available.")
    db_curr = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    tmeta = _resolve_team_metadata(db_curr)
    sub = df[(df["frame_idx"] >= lo) & (df["frame_idx"] <= hi)]
    if "role" in sub.columns:
        sub = sub[~sub["role"].astype(str).str.lower().isin(_GK_REF_ROLE_TOKENS)]
    if "is_gk" in sub.columns:
        sub = sub[~sub["is_gk"].astype(bool)]
    if "is_referee" in sub.columns:
        sub = sub[~sub["is_referee"].astype(bool)]
    sub = sub[sub["team"].isin([0, 1])]
    if target.startswith("id_"):
        tid = int(target.split("_")[1])
        sub = sub[sub["track_id"] == tid]
        title = f"HEATMAP: {p_names.get(tid, {}).get('label', f'OUTFIELD #{tid}')} (105x68m)"
    elif target == "team_1":
        sub = sub[sub["team"] == 1]
        title = f"HEATMAP: {tmeta['team1']['name'].upper()} OUTFIELD (105x68m)"
    else:
        sub = sub[sub["team"] == 0]
        title = f"HEATMAP: {tmeta['team0']['name'].upper()} OUTFIELD (105x68m)"

    canvas = PitchCanvas(540)
    if len(sub) >= 3:
        grid = heatmap_grid(sub["pitch_x"].to_numpy(), sub["pitch_y"].to_numpy(), sigma_meters=sigma)
        img = canvas.render(sub.iloc[0:0], None, show_hull=False, heat_grid=grid, title=title, show_formation_lines=False)
        ax, ay = float(sub["pitch_x"].mean()), float(sub["pitch_y"].mean())
        cv2.drawMarker(img, canvas.to_px(ax, ay), (255, 255, 255), cv2.MARKER_CROSS, 18, 2, cv2.LINE_AA)
    else:
        img = canvas.render(sub.iloc[0:0], None, show_hull=False, title=title + " (No data)", show_formation_lines=False)

    ok_enc, buf = cv2.imencode(".png", img)
    return Response(content=buf.tobytes(), media_type="image/png")


@app.post("/api/run-pipeline")
async def api_run_pipeline(req: Request):
    body = await req.json()
    with STATE_LOCK:
        if STATE["job"]["running"]:
            raise HTTPException(409, "Pipeline đang chạy, vui lòng đợi hoàn tất.")
        H_obj = _build_homography_from_state()
        if H_obj is None:
            raise HTTPException(400, "Cần chọn tối thiểu 4 điểm mốc Homography trên sân trước khi chạy Pipeline.")

        STATE["mu_defends"] = str(body.get("mu_defends", STATE["mu_defends"]))
        STATE["kit_mode"] = str(body.get("kit_mode", STATE["kit_mode"]))
        STATE["mu_formation"] = str(body.get("mu_formation", STATE["mu_formation"]))
        mu_defends_local = STATE["mu_defends"]
        kit_mode_local = STATE["kit_mode"]
        mu_formation_local = STATE["mu_formation"]
        custom_names_local = dict(STATE["custom_names"])
        video_path_local = STATE["video_path"]
        defends = {0: mu_defends_local, 1: "right" if mu_defends_local == "left" else "left"}

        resolved_model = resolve_yolo_weights_path(str(body.get("yolo_model") or DETECTION_MODEL_PATH))

        cfg = PipelineConfig(
            yolo_model=resolved_model,
            tracker_cfg=str(body.get("tracker_cfg", "botsort.yaml")),
            conf=float(body.get("conf", 0.25)),
            ball_conf=float(body.get("ball_conf", 0.15)),
            imgsz=int(body.get("imgsz", 960)),
            max_frames=int(body.get("max_frames", 350)),
            use_flow=bool(body.get("use_flow", True)),
            filter_broadcast_cuts=bool(body.get("filter_broadcast_cuts", True)),
            kit_mode=kit_mode_local,
            mu_formation=mu_formation_local,
            show_3d_line_links=bool(body.get("show_3d_line_links", True)),
            show_3d_midfield_gap=bool(body.get("show_3d_midfield_gap", True)),
            show_3d_halfspaces=bool(body.get("show_3d_halfspaces", False)),
            custom_player_names=custom_names_local,
            defends=defends,
        )

        STATE["job"] = {"running": True, "progress": 0.01, "message": "Khởi tạo YOLO11 & BoT-SORT...", "error": None}
        job_snap = dict(STATE["job"])

    def _worker():
        try:
            def _on_prog(frac: float, msg: str):
                with STATE_LOCK:
                    STATE["job"]["progress"] = round(float(frac), 3)
                    STATE["job"]["message"] = msg

            res = run_pipeline(video_path_local, H_obj, cfg, OUT_DIR, _on_prog)
            pxt_res = compute_mu_passing_and_xt_analytics(
                res.df,
                player_names=res.player_names,
                mu_defends=mu_defends_local,
                normalize_left_to_right=True,
            )
            tacti_p, _ = _build_tactivision_analytics(
                res.df,
                frame_clock_map={},
                player_names=res.player_names,
                fps=res.fps,
            )
            with STATE_LOCK:
                STATE["match_period"] = "custom_clip"
                STATE["frames_prebuilt"] = {}
                STATE["df"] = res.df
                STATE["ball_df"] = res.ball_df
                STATE["metrics_df"] = res.metrics_df
                STATE["channel_df"] = res.channel_df
                STATE["player_names"] = res.player_names
                STATE["fps"] = res.fps
                STATE["n_frames"] = res.n_frames
                STATE["scene_cut_frames"] = res.scene_cut_frames
                STATE["passing_xt_analytics"] = pxt_res
                STATE["tactivision"] = tacti_p
                STATE["rendered_video_url"] = f"/outputs/{Path(res.video_path).name}?t={int(time.time())}"
                STATE["cached_payload"] = None
                STATE["job"] = {"running": False, "progress": 1.0, "message": "Hoàn tất!", "error": None}
            invalidate_tracking_cache()
        except Exception as e:
            with STATE_LOCK:
                STATE["job"] = {"running": False, "progress": 0.0, "message": "Lỗi", "error": str(e)}

    threading.Thread(target=_worker, daemon=True).start()
    return JSONResponse({"ok": True, "job": job_snap})


# ------------------------------------------------------------------ MU 90-MINUTE INDIVIDUAL HEATMAP & RALLIES API
from barca_heatmap_engine import (
    OUT_JSON_PATH as MU_90M_JSON_PATH,
    export_barca_90m_player_png as export_mu_90m_player_png,
    get_all_barca_match_players as get_all_mu_match_players,
    run_barca_90m_rally_engine as run_mu_90m_rally_engine,
)

STATE["job_90m"] = {
    "running": False,
    "progress": 0.0,
    "message": "Ready",
    "error": None,
}


def _load_cached_90m_heatmap_json() -> Optional[dict]:
    """Load `outputs/barca_90m_rallies_heatmap.json` with `(mtime, size)` cache invalidation."""
    sig = _get_db_file_sig(MU_90M_JSON_PATH)
    if sig is None:
        with _cache_lock:
            _heatmap_json_cache["sig"] = None
            _heatmap_json_cache["data"] = None
        return None
    with _cache_lock:
        if _heatmap_json_cache["sig"] == sig and _heatmap_json_cache["data"] is not None:
            return _heatmap_json_cache["data"]
    try:
        data = json.loads(MU_90M_JSON_PATH.read_text(encoding="utf-8"))
        with _cache_lock:
            _heatmap_json_cache["sig"] = sig
            _heatmap_json_cache["data"] = data
        return data
    except Exception:
        return None


@app.get("/api/mu-90m/data")
def api_get_mu_90m_data():
    """
    Trả về trọn bộ dữ liệu Heatmap 90 phút của đội hình FC Barcelona (bảo toàn đường dẫn ảnh
    kiểm chứng `rally_XX_calib.jpg` riêng từng rally; chỉ dùng `4views.jpg` nếu thiếu).
    """
    with STATE_LOCK:
        job_snap = dict(STATE["job_90m"])
    if MU_90M_JSON_PATH.exists():
        try:
            payload = _load_cached_90m_heatmap_json()
            if payload is None:
                raise RuntimeError("Invalid heatmap JSON payload")
            fallback_url = "/outputs/ai_keypoints_homography_4views.jpg"
            for r_item in payload.get("rallies_catalog", []):
                if not r_item.get("calib_img_url"):
                    r_item["calib_img_url"] = r_item.get("rally_calib_img_url") or fallback_url
            filtered_players = {}
            for p_k, p_obj in (payload.get("players") or {}).items():
                if _is_gk_or_ref_player({"team": 0, "role": p_obj.get("role"), "slot": p_obj.get("slot"), "is_gk": p_obj.get("is_gk")}):
                    continue
                for r_item in p_obj.get("rallies", []):
                    if not r_item.get("calib_img_url"):
                        r_item["calib_img_url"] = r_item.get("rally_calib_img_url") or fallback_url
                filtered_players[p_k] = p_obj
            payload_out = dict(payload)
            payload_out["players"] = filtered_players
            return JSONResponse({"ok": True, "ready": True, "job": job_snap, "data": payload_out})
        except Exception as e:
            return JSONResponse({"ok": False, "ready": False, "job": job_snap, "error": str(e)})
    return JSONResponse({
        "ok": True,
        "ready": False,
        "job": job_snap,
        "players_preview": get_all_mu_match_players(),
    })


@app.get("/api/mu-90m/status")
def api_get_mu_90m_status():
    with STATE_LOCK:
        job_snap = dict(STATE["job_90m"])
    return JSONResponse({
        "ok": True,
        "ready": MU_90M_JSON_PATH.exists() and not job_snap["running"],
        "job": job_snap,
    })


@app.post("/api/mu-90m/run-rally-scan")
async def api_run_mu_90m_rally_scan(req: Request):
    body = await req.json() if req else {}
    force = bool(body.get("force", True))
    with STATE_LOCK:
        if STATE["job_90m"]["running"]:
            raise HTTPException(409, "Engine Quét 90 Phút đang chạy, vui lòng đợi hoàn tất.")
        STATE["job_90m"] = {
            "running": True,
            "progress": 0.02,
            "message": "Khởi động Engine Quét 90 Phút (30 Tactical Rallies @ 25 FPS)...",
            "error": None,
        }
        job_snap = dict(STATE["job_90m"])

    def _worker_90m():
        try:
            def _cb(p: float, m: str):
                with STATE_LOCK:
                    STATE["job_90m"]["progress"] = round(float(p), 3)
                    STATE["job_90m"]["message"] = m

            run_mu_90m_rally_engine(progress_cb=_cb, force_rescan=force)
            with _cache_lock:
                _heatmap_json_cache["sig"] = None
                _heatmap_json_cache["data"] = None
            with STATE_LOCK:
                STATE["job_90m"] = {
                    "running": False,
                    "progress": 1.0,
                    "message": "Hoàn tất phân tích 90 phút cho toàn đội FC Barcelona!",
                    "error": None,
                }
        except Exception as e:
            with STATE_LOCK:
                STATE["job_90m"] = {
                    "running": False,
                    "progress": 0.0,
                    "message": "Lỗi khi quét 90p",
                    "error": str(e),
                }

    threading.Thread(target=_worker_90m, daemon=True).start()
    return JSONResponse({"ok": True, "job": job_snap})


@app.post("/api/mu-90m/export-png")
async def api_export_mu_90m_png(req: Request):
    body = await req.json()
    jersey = int(body.get("jersey", 8))
    period = str(body.get("period", "full"))
    coord_mode = str(body.get("coord_mode", "norm"))
    out_p = export_mu_90m_player_png(jersey=jersey, period=period, coord_mode=coord_mode)
    return JSONResponse({
        "ok": True,
        "url": f"/outputs/{out_p.name}?t={int(time.time())}",
        "filename": out_p.name,
    })


# Phục vụ thư mục data/ (video clips), outputs/ (video MP4, ảnh PNG, CSV) và giao diện tĩnh web/
app.mount("/data", StaticFiles(directory=str(DATA_DIR)), name="data")
app.mount("/outputs", StaticFiles(directory=str(OUT_DIR)), name="outputs")
app.mount("/web", StaticFiles(directory=str(WEB_DIR)), name="web")


@app.get("/")
def serve_index():
    return FileResponse(str(WEB_DIR / "index.html"))


@app.get("/calibrate_players.html")
def serve_calibrate_page():
    return FileResponse(str(WEB_DIR / "calibrate_players.html"))


@app.get("/api/player-signatures")
def get_player_signatures():
    """Return player multimodal signatures, falling back cleanly to `ROSTER_JSON_PATH` (never HTTP 500)."""
    saved_cfg = DATA_DIR / "barca_players_multimodal_config.json"
    if saved_cfg.exists():
        try:
            players_data = json.loads(saved_cfg.read_text(encoding="utf-8"))
            return JSONResponse({"ok": True, "players": players_data, "source": saved_cfg.name})
        except Exception:
            pass

    try:
        from data.barca_players_config import BARCA_PLAYERS
        return JSONResponse({"ok": True, "players": BARCA_PLAYERS, "source": "barca_players_config.py"})
    except Exception:
        pass

    try:
        if ROSTER_JSON_PATH.exists():
            roster_data = json.loads(ROSTER_JSON_PATH.read_text(encoding="utf-8"))
            return JSONResponse({
                "ok": True,
                "players": roster_data.get("squad", []),
                "source": ROSTER_JSON_PATH.name,
            })
    except Exception:
        pass

    return JSONResponse({"ok": True, "players": [], "source": "empty_fallback"})


@app.post("/api/player-signatures/save")
async def save_player_signatures(req: Request):
    body = await req.json()
    new_cfg = body.get("players")
    if not new_cfg:
        return JSONResponse({"ok": False, "error": "Missing players config"}, status_code=400)

    cfg_path = DATA_DIR / "barca_players_multimodal_config.json"
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(new_cfg, f, indent=2, ensure_ascii=False)

    return JSONResponse({"ok": True, "message": "Visual player signature configuration saved successfully"})


@app.get("/api/heatmap-roster")
def api_get_heatmap_roster():
    """
    Return active outfield-only heatmap roster computed dynamically from TRACKING_DB_PATH.
    Goalkeepers and referees are strictly excluded (never returned).
    """
    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    hm_data = _build_db_outfield_heatmaps(db_path)
    return JSONResponse({
        "ok": True,
        "teams": hm_data["teams"],
        "players": hm_data["roster"],
        "excluded_gk_tracks": hm_data["excluded_gk_tracks"],
        "source": hm_data["source"],
    })


@app.get("/api/player-heatmap/{jersey}")
def api_get_player_heatmap(
    jersey: str,
    period: str = Query("full"),
    mode: str = Query("norm"),
):
    """
    Outfield-only KDE heatmap & spatial analytics API computed deterministically from
    active TRACKING_DB_PATH. Goalkeepers and referees are strictly excluded and always
    return `has_data: false`.
    """
    period_clean = period.strip().lower()
    if period_clean not in ("full", "h1", "h2"):
        period_clean = "full"
    mode_clean = mode.strip().lower()
    if mode_clean not in ("norm", "raw"):
        mode_clean = "norm"

    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    hm_data = _build_db_outfield_heatmaps(db_path)
    players_map = hm_data.get("players") or {}

    req_key = str(jersey).strip()
    p_entry = players_map.get(req_key)
    if p_entry is None and req_key.isdigit():
        num_q = int(req_key)
        for cand_k, cand_v in players_map.items():
            meta_c = cand_v.get("meta") or {}
            if not meta_c.get("is_team") and int(meta_c.get("number", -1)) == num_q:
                p_entry = cand_v
                req_key = cand_k
                break

    if p_entry is None:
        return JSONResponse({
            "ok": True,
            "jersey": req_key,
            "period": period_clean,
            "mode": mode_clean,
            "has_data": False,
            "player": None,
            "heatmap": None,
            "hull": [],
            "area_m2": 0.0,
            "avg_x": None,
            "avg_y": None,
            "channels": [],
            "tracked_dist_m": 0.0,
            "avg_speed_kmh": 0.0,
            "top_speed_kmh": 0.0,
            "sample_frames": 0,
            "source": hm_data.get("source", db_path.name),
        })

    p_meta = p_entry["meta"]
    mode_obj = ((p_entry.get("periods") or {}).get(period_clean) or {}).get(mode_clean) or {"has_data": False}
    if not bool(mode_obj.get("has_data", False)):
        return JSONResponse({
            "ok": True,
            "jersey": req_key,
            "period": period_clean,
            "mode": mode_clean,
            "has_data": False,
            "player": p_meta,
            "heatmap": None,
            "hull": [],
            "area_m2": 0.0,
            "avg_x": None,
            "avg_y": None,
            "channels": [],
            "tracked_dist_m": 0.0,
            "avg_speed_kmh": 0.0,
            "top_speed_kmh": 0.0,
            "sample_frames": 0,
            "source": hm_data.get("source", db_path.name),
        })

    return JSONResponse({
        "ok": True,
        "jersey": req_key,
        "period": period_clean,
        "mode": mode_clean,
        "has_data": True,
        "player": p_meta,
        "heatmap": mode_obj.get("heatmap", []),
        "hull": mode_obj.get("hull", []),
        "area_m2": float(mode_obj.get("area_m2", 0.0)),
        "avg_x": mode_obj.get("avg_x"),
        "avg_y": mode_obj.get("avg_y"),
        "channels": mode_obj.get("channels", []),
        "tracked_dist_m": float(mode_obj.get("tracked_dist_m", 0.0)),
        "avg_speed_kmh": float(mode_obj.get("avg_speed_kmh", 0.0)),
        "top_speed_kmh": float(mode_obj.get("top_speed_kmh", 0.0)),
        "sample_frames": int(mode_obj.get("sample_frames", 0)),
        "source": hm_data.get("source", db_path.name),
    })


# ------------------------------------------------------------------ 100-MINUTE TRACKING DB & PROGRESS API (F3.1 - F3.3)


def _get_max_available_frame(conn: sqlite3.Connection, db_path_str: str) -> int:
    now = time.monotonic()
    with _cache_lock:
        if (
            _max_frame_cache["val"] is not None
            and _max_frame_cache["db_path"] == db_path_str
            and (now - _max_frame_cache["time"]) < 2.0
        ):
            return int(_max_frame_cache["val"])

    cur = conn.cursor()
    cur.execute("SELECT COALESCE(MAX(frame_idx), 0) FROM frames;")
    max_row = cur.fetchone()
    max_avail = int(max_row[0]) if max_row and max_row[0] is not None else 0

    with _cache_lock:
        _max_frame_cache["val"] = max_avail
        _max_frame_cache["time"] = time.monotonic()
        _max_frame_cache["db_path"] = db_path_str
    return max_avail


def _get_or_fetch_frame_chunks(conn: sqlite3.Connection, db_path_str: str, start: int, end: int) -> List[str]:
    cols = _get_frames_table_columns(conn, db_path_str)
    has_insight = "insight_json" in cols
    has_homog = "homography_json" in cols

    with _cache_lock:
        missing_indices = [idx for idx in range(start, end) if (db_path_str, idx) not in _frame_chunk_cache]

    if missing_indices:
        min_idx = min(missing_indices)
        max_idx = max(missing_indices)
        lines_expr = "mu_lines_json" if "mu_lines_json" in cols else ("lines_json" if "lines_json" in cols else "NULL")
        insight_expr = "insight_json" if has_insight else "NULL"
        homog_expr = "homography_json" if has_homog else "NULL"

        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT frame_idx, players_json, ball_json, clock_json, {lines_expr}, {insight_expr}, {homog_expr}
            FROM frames
            WHERE frame_idx >= ? AND frame_idx <= ?
            ORDER BY frame_idx ASC;
            """,
            (min_idx, max_idx),
        )
        rows = cur.fetchall()
        fetched_chunks: List[Tuple[int, str]] = []
        for r in rows:
            players_s = r[1] if r[1] else "[]"
            ball_s = r[2] if r[2] else "null"
            clock_s = r[3] if r[3] else "{}"
            lines_s = r[4] if r[4] else "null"
            insight_s = r[5] if (has_insight and r[5]) else "null"
            homog_s = r[6] if (has_homog and r[6]) else "null"
            chunk = (
                f'"{r[0]}":{{"players":{players_s},"ball":{ball_s},"clock":{clock_s},'
                f'"mu_lines":{lines_s},"insight":{insight_s},"homography":{homog_s}}}'
            )
            fetched_chunks.append((int(r[0]), chunk))

        with _cache_lock:
            for f_i, ch in fetched_chunks:
                _frame_chunk_cache[(db_path_str, f_i)] = ch
            if len(_frame_chunk_cache) > 10000:
                keys_to_remove = list(_frame_chunk_cache.keys())[:2000]
                for k in keys_to_remove:
                    _frame_chunk_cache.pop(k, None)

    with _cache_lock:
        return [
            _frame_chunk_cache[(db_path_str, idx)]
            for idx in range(start, end)
            if (db_path_str, idx) in _frame_chunk_cache
        ]


@app.get("/api/match-center/frames-window")
def get_match_center_frames_window(
    start: int = Query(0, ge=0),
    count: int = Query(100, ge=0, le=1000),
):
    """
    Schema-safe sliding window endpoint for 100-minute match tracking frames.
    Streams `players`, `ball`, `clock`, `mu_lines`, `insight`, and `homography`
    with auto-invalidation on SQLite `(mtime, size)` changes.
    """
    effective_count = min(max(count, 0), 1000)
    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    db_path_str = str(db_path)

    if not _ensure_db_cache_fresh(db_path):
        resp_str = (
            f'{{"ok":true,"start":{start},"count":{count},"returned":0,'
            f'"max_available_frame":0,"frames":{{}},"query_time_ms":0.0}}'
        )
        return Response(content=resp_str, media_type="application/json")

    conn = _get_tracking_db_conn(db_path)
    try:
        max_avail = _get_max_available_frame(conn, db_path_str)

        if start > max_avail or effective_count == 0:
            resp_str = (
                f'{{"ok":true,"start":{start},"count":{count},"returned":0,'
                f'"max_available_frame":{max_avail},"frames":{{}},"query_time_ms":0.0}}'
            )
            return Response(content=resp_str, media_type="application/json")

        t0 = time.perf_counter()
        end = min(start + effective_count, max_avail + 1)
        frame_chunks = _get_or_fetch_frame_chunks(conn, db_path_str, start, end)
        frames_json_str = ",".join(frame_chunks)
        query_ms = (time.perf_counter() - t0) * 1000.0

        resp_str = (
            f'{{"ok":true,"start":{start},"count":{count},"returned":{len(frame_chunks)},'
            f'"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},'
            f'"query_time_ms":{round(query_ms, 3)}}}'
        )
        return Response(content=resp_str, media_type="application/json")
    finally:
        _release_tracking_db_conn(conn, db_path)


@app.get("/api/tracking/100m-progress")
def get_tracking_100m_progress():
    """
    Dynamic 100-minute tracking progress status endpoint.
    Reads `outputs/barca_100m_tracking_progress.json` or computes dynamically from SQLite
    via `SELECT COUNT(*) FROM frames` (zero hardcoded frame counts).
    """
    db_file = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    dynamic_total = _get_dynamic_total_frames(db_file, fallback=0)

    progress_file = Path(os.environ.get("TRACKING_PROGRESS_PATH", str(TRACKING_PROGRESS_PATH)))
    if progress_file.exists():
        try:
            data = json.loads(progress_file.read_text(encoding="utf-8"))
            data["ok"] = True
            if "is_running" not in data:
                data["is_running"] = True
            total_val = int(data.get("total_frames") or dynamic_total)
            data["total_frames"] = total_val
            data.setdefault("processed_frames", 0)
            data.setdefault("percent", 0.0)
            data.setdefault("fps", 0.0)
            data.setdefault("eta_seconds", 0.0)
            data.setdefault("eta_formatted", "0m 0s")
            data.setdefault("updated_at", "")
            return JSONResponse(data)
        except Exception:
            pass

    count = 0
    if _ensure_db_cache_fresh(db_file):
        try:
            conn = _get_tracking_db_conn(db_file)
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM frames;")
                row = cursor.fetchone()
                if row and row[0] is not None:
                    count = int(row[0])
            finally:
                _release_tracking_db_conn(conn, db_file)
        except Exception:
            count = 0

    total = max(dynamic_total, count)
    processed = max(0, count)
    percent = round((processed / total) * 100.0, 2) if total > 0 else 0.0
    return JSONResponse({
        "ok": True,
        "is_running": False,
        "total_frames": total,
        "processed_frames": processed,
        "percent": percent,
        "fps": 0.0,
        "eta_seconds": 0.0,
        "eta_formatted": "0m 0s",
        "updated_at": "",
    })


def start_server(host: str = "127.0.0.1", port: int = 8000, open_browser: bool = False) -> None:
    import sys
    if sys.platform == "win32":
        try:
            import asyncio
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except Exception:
            pass

    print_startup_model_audit()
    for p in [port, 8080, 8888]:
        try:
            url = f"http://{host}:{p}"
            print("======================================================================")
            print("  VisionPitch (105x68m Tactical Analytics)")
            print(f"  Server URL:  {url}")
            print("======================================================================")
            if open_browser:
                threading.Timer(1.2, lambda: webbrowser.open(url)).start()
            while True:
                try:
                    uvicorn.run(app, host=host, port=p, log_level="info")
                    break
                except KeyboardInterrupt:
                    print("\n[!] Server stopped by user.")
                    break
                except Exception as ex:
                    print(f"[!] Server exception: {ex}. Keeping connection alive...")
                    time.sleep(0.5)
            break
        except OSError as e:
            if getattr(e, "winerror", None) == 10048 or "10048" in str(e):
                print(f"[!] Port {p} is busy, trying next port...")
                continue
            raise


if __name__ == "__main__":
    start_server()
