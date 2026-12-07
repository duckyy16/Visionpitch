"""
BARCA 90-MINUTE TACTICAL RALLY & INDIVIDUAL HEATMAP ENGINE (SYNCED WITH 100M HOMOGRAPHY)
======================================================================================
VisionPitch — TactiVision Insight Edition (FC Barcelona vs Real Madrid, Spotify Camp Nou 105x68m):
  - Synced to exact match timeline (H2_KICKOFF_VIDEO_SEC = 2855.0s / frame 71375 @ 25 FPS)
    and exact squad substitutions from `data/barca_squad_roster.json` (30', 74', 86').
  - Computes deterministic per-player KDE heatmaps directly from locked identities in
    `outputs/barca_100m_tracking.db` (`full`, `h1`, `h2` in both `norm` left-to-right and `raw`
    coordinates), strictly marking inactive halves as `{"has_data": False}`.
  - Zero artificial metric floors: genuine `tracked_dist_m`, `top_speed_kmh`, `avg_x`, `avg_y`,
    Convex Hull (`area_m2`, `hull`), running vectors, teammate proximity, thirds, and
    5-channel shares using `FIVE_VERTICAL_CHANNELS_Y` from `config.py`.
  - Preserves per-rally homography calibration checkpoint images (`rally_XX_calib.jpg`)
    and uses centralized `DETECTION_MODEL_PATH` via `resolve_yolo_weights_path()`.
"""

import argparse
import inspect
import json
import math
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np
import pandas as pd
from scipy.ndimage import gaussian_filter
from scipy.spatial import ConvexHull

from barca_identity import (
    assign_barca_player_names,
    bgr_to_lab_vec,
    load_barca_roster,
    stitch_fragmented_tracks,
)
from config import (
    BASE_DIR,
    DETECTION_MODEL_PATH,
    FIVE_CHANNEL_NAMES,
    FIVE_VERTICAL_CHANNELS_Y,
    PITCH_LENGTH,
    PITCH_WIDTH,
    TEAM_COLORS_BGR,
)
from step1_tracker import PlayerDetectorTracker, resolve_yolo_weights_path
from step2_homography import (
    PitchHomography,
    auto_detect_pitch_landmarks,
    export_4views_verification_grid,
)

FULL_MATCH_VIDEO = BASE_DIR / "data" / "barca_vs_real_tactical_cam.webm"
RALLIES_CLIP_DIR = BASE_DIR / "data" / "clips" / "rallies"
TRACKING_100M_DB = BASE_DIR / "outputs" / "barca_100m_tracking.db"
OUT_JSON_PATH = BASE_DIR / "outputs" / "barca_90m_rallies_heatmap.json"
OUT_CSV_PATH = BASE_DIR / "outputs" / "barca_90m_player_trajectories.csv"
RALLY_CALIB_DIR = BASE_DIR / "outputs" / "rally_checkpoints"
FALLBACK_4VIEWS_URL = "/outputs/ai_keypoints_homography_4views.jpg"

# Exact H2 kickoff timestamp in `data/barca_vs_real_tactical_cam.webm` (25 FPS -> frame 71375)
DEFAULT_FPS = 25.0
H1_KICKOFF_VIDEO_SEC = 15.0
H2_KICKOFF_VIDEO_SEC = 2855.0
H2_KICKOFF_FRAME = int(round(H2_KICKOFF_VIDEO_SEC * DEFAULT_FPS))

# Physical tracking limits (zero fake lower bounds; upper bound filters homography spikes only)
MAX_PHYS_SPEED_MPS = 11.5   # ~41.4 km/h hard outlier gate
MAX_STEP_DT_SEC = 0.45      # ignore frame gaps larger than 0.45s (replay cuts / occlusions)
MIN_MOVING_STEP_M = 0.04    # suppress sub-4cm micro-jitter in direction vector averaging

DEFAULT_PLAYERS_ORDER = [10, 8, 11, 16, 5, 18, 2, 7, 17, 12, 1, 3, 21, 9, 14, 6]

CANONICAL_30_RALLIES = [
    # 15 Rallies H1 (01' -> 43')
    (1,  "H1", 1,  "Build-up from deep and initial possession tempo"),
    (2,  "H1", 4,  "Switch to left flank through Cancelo and Gordon"),
    (3,  "H1", 7,  "Pedri press-resistance in center and diagonal switch right"),
    (4,  "H1", 10, "Right-channel triangle: Yamal, Fermin, and Espart"),
    (5,  "H1", 13, "Mid-block defensive compactness breaking Real Madrid progression"),
    (6,  "H1", 16, "Cubarsi line-breaking vertical pass through two pressing lines"),
    (7,  "H1", 19, "Raphinha off-ball central movement stretching opponent center-backs"),
    (8,  "H1", 22, "Rodri central interception and vertical transition"),
    (9,  "H1", 25, "Left-flank overload with Cancelo overlapping run"),
    (10, "H1", 28, "Lamine Yamal 1v1 isolation on the right touchline"),
    (11, "H1", 31, "High counter-press following Balde introduction at 30'"),
    (12, "H1", 34, "Gerard Martin ball recovery and clean progression out of pressure"),
    (13, "H1", 37, "Pedri tempo control inside the left half-space"),
    (14, "H1", 40, "Sustained final-third siege late in the first half"),
    (15, "H1", 43, "5-second counter-press trap before halftime"),
    # 15 Rallies H2 (46' -> 92')
    (16, "H2", 46, "Second-half restart with compact 4-3-3 midfield distances"),
    (17, "H2", 49, "Rapid side-to-side switch releasing Yamal on the right"),
    (18, "H2", 52, "Raphinha high-speed vertical run attacking space behind the back line"),
    (19, "H2", 55, "Balde progressive carry advancing down the flank"),
    (20, "H2", 58, "Central midfield control via Rodri, Pedri, and Fermin"),
    (21, "H2", 61, "Synchronized high defensive line pushing Real Madrid back"),
    (22, "H2", 64, "Right half-space penetration and low cut-back threat"),
    (23, "H2", 67, "Midfield turnover and direct vertical progression"),
    (24, "H2", 70, "Attacking-third rotation stretching the opponent back four"),
    (25, "H2", 75, "Frenkie de Jong entering at 74' to stabilize central progression"),
    (26, "H2", 78, "De Jong press escape and diagonal circulation across channels"),
    (27, "H2", 81, "Fast transition attack through the left half-space"),
    (28, "H2", 84, "Sustained high block pinning Real Madrid near their box"),
    (29, "H2", 88, "Fresh attacking runners Gabriel Jesus and Adeyemi stretching lines"),
    (30, "H2", 92, "Stoppage-time compactness and final-phase ball circulation"),
]


def _find_full_match_video() -> Optional[Path]:
    for cand in (
        FULL_MATCH_VIDEO,
        BASE_DIR / "data" / "barca_vs_real_tactical_cam.mp4",
        BASE_DIR / "barca_vs_real_tactical_cam.webm",
        BASE_DIR / "barca_vs_real_tactical_cam.mp4",
    ):
        if cand.exists():
            return cand
    data_dir = BASE_DIR / "data"
    if data_dir.exists():
        for p in sorted(data_dir.glob("*")):
            if p.is_file() and p.suffix.lower() in {".webm", ".mp4", ".mkv"} and p.stat().st_size > 100_000_000:
                return p
    return None


def _get_ffmpeg_bin() -> Optional[str]:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def match_minute_to_video_sec(half: str, match_min: float) -> float:
    if half == "H1":
        return H1_KICKOFF_VIDEO_SEC + max(0.0, match_min) * 60.0
    return H2_KICKOFF_VIDEO_SEC + max(0.0, match_min - 45.0) * 60.0


def video_sec_to_match_clock(video_sec: float) -> dict:
    if video_sec < H2_KICKOFF_VIDEO_SEC:
        half = "H1"
        barca_defends = "left"
        elapsed = max(0.0, video_sec - H1_KICKOFF_VIDEO_SEC)
        mm = int(elapsed // 60)
        ss = int(elapsed % 60)
        match_min_float = elapsed / 60.0
        if mm < 45:
            clock_str = f"{mm:02d}:{ss:02d}"
            minute_label = f"{mm + 1}'"
        else:
            plus_m = mm - 45
            clock_str = f"45+{plus_m}:{ss:02d}"
            minute_label = f"45+{plus_m + 1}'"
    else:
        half = "H2"
        barca_defends = "right"
        elapsed = max(0.0, video_sec - H2_KICKOFF_VIDEO_SEC)
        mm = int(45 + elapsed // 60)
        ss = int(elapsed % 60)
        match_min_float = 45.0 + elapsed / 60.0
        if mm < 90:
            clock_str = f"{mm:02d}:{ss:02d}"
            minute_label = f"{mm + 1}'"
        else:
            plus_m = mm - 90
            clock_str = f"90+{plus_m}:{ss:02d}"
            minute_label = f"90+{plus_m + 1}'"

    return {
        "half": half,
        "video_sec": float(video_sec),
        "match_minute": float(match_min_float),
        "minute_label": minute_label,
        "clock_str": clock_str,
        "barca_defends": barca_defends,
    }


def _score_for_minute(half_str: str, match_minute: float) -> str:
    if half_str == "H1":
        return "BAR 0 - 1 RMA" if match_minute >= 41.0 else "BAR 0 - 0 RMA"
    if match_minute >= 87.0:
        return "BAR 1 - 2 RMA"
    if match_minute >= 61.0:
        return "BAR 1 - 1 RMA"
    return "BAR 0 - 1 RMA"


def _is_player_active_in_period(p_meta: dict, period_key: str) -> bool:
    """Strictly gate active halves using `min_in` / `min_out` from `barca_squad_roster.json`."""
    min_in = float(p_meta.get("min_in", 0.0))
    min_out = float(p_meta.get("min_out", 95.0))
    if min_in >= min_out:
        return False
    if period_key == "h1":
        return min_in < 45.0 and min_out > 0.0
    if period_key == "h2":
        return min_out > 45.0 and min_in < 95.0
    return True


def ensure_30_rally_clips(clip_duration_sec: float = 8.0) -> List[Path]:
    """
    Ensure `data/clips/rallies/` contains 30 tactical wide-cam rally clips.
    If missing and full match video is present, automatically extracts clips via FFmpeg.
    """
    RALLIES_CLIP_DIR.mkdir(parents=True, exist_ok=True)
    existing = sorted(list(RALLIES_CLIP_DIR.glob("rally_*.mp4")))
    if len(existing) >= 30:
        return existing

    full_vid = _find_full_match_video()
    ffmpeg_exe = _get_ffmpeg_bin()
    if full_vid is None or ffmpeg_exe is None:
        return existing

    cap = cv2.VideoCapture(str(full_vid))
    fps = cap.get(cv2.CAP_PROP_FPS) or DEFAULT_FPS
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    max_sec = (total_f / fps) if total_f > 0 else 6000.0

    for rid, half_s, m_min, _ in CANONICAL_30_RALLIES:
        target_name = f"rally_{rid:02d}_{half_s}_{int(m_min):02d}m.mp4"
        target_path = RALLIES_CLIP_DIR / target_name
        already = list(RALLIES_CLIP_DIR.glob(f"rally_{rid:02d}_*.mp4"))
        if already and already[0].stat().st_size > 30_000:
            continue

        base_sec = match_minute_to_video_sec(half_s, float(m_min))
        if base_sec + clip_duration_sec >= max_sec:
            continue

        chosen_sec = base_sec
        for offset_s in range(0, 36, 3):
            probe_s = base_sec + offset_s
            if probe_s + clip_duration_sec >= max_sec:
                break
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(probe_s * fps))
            ok, fr = cap.read()
            if ok and fr is not None:
                hsv = cv2.cvtColor(fr, cv2.COLOR_BGR2HSV)
                grass = (hsv[..., 0] >= 32) & (hsv[..., 0] <= 65) & (hsv[..., 1] >= 38)
                if float(np.count_nonzero(grass)) / float(fr.shape[0] * fr.shape[1]) >= 0.36:
                    chosen_sec = probe_s
                    break

        cmd = [
            ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{chosen_sec:.2f}",
            "-i", str(full_vid),
            "-t", f"{clip_duration_sec:.2f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-an",
            str(target_path),
        ]
        subprocess.run(cmd, capture_output=True)

    cap.release()
    return sorted(list(RALLIES_CLIP_DIR.glob("rally_*.mp4")))


def _emit_progress(progress_cb: Optional[Callable], idx: int, total: int, msg: str) -> None:
    if progress_cb is None:
        return
    frac = round(float(idx) / float(max(1, total)), 3)
    try:
        sig = inspect.signature(progress_cb)
        n_params = len(sig.parameters)
    except Exception:
        n_params = 2
    if n_params >= 3:
        progress_cb(idx, total, msg)
    else:
        progress_cb(frac, msg)


def _print_rally_terminal_bar(idx: int, total: int, label: str, elapsed_s: float, bar_width: int = 24) -> None:
    pct = min(100.0, max(0.0, (idx / max(1, total)) * 100.0))
    filled = int(round(bar_width * pct / 100.0))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    bar = ("█" * filled + "░" * (bar_width - filled)) if "utf" in enc else ("#" * filled + "-" * (bar_width - filled))
    avg_per_item = elapsed_s / max(1, idx)
    eta_s = max(0, int(round(avg_per_item * (total - idx))))
    sys.stdout.write(
        "\r"
        + f"[{bar}] {pct:6.2f}% | Rally {idx:02d}/{total:02d} ({label}) | Elapsed: {int(elapsed_s)}s | ETA: {eta_s}s   "
    )
    sys.stdout.flush()


def get_all_barca_match_players() -> List[dict]:
    """Return all FC Barcelona squad players enriched with substitution window metadata."""
    roster = load_barca_roster()
    squad = roster.get("squad", [])
    enriched = []
    for p in squad:
        j = int(p.get("number", p.get("jersey", 0)))
        name = str(p.get("name", f"Barca #{j}"))
        short = str(p.get("short", name.split()[-1] if name else f"#{j}"))
        role = str(p.get("role", p.get("pos", "MID")))
        starter = bool(p.get("starter", True))
        min_in = int(p.get("min_in", 0 if starter else 74))
        min_out = int(p.get("min_out", 95))

        if min_in >= min_out:
            mins = "Unused"
            sub_note = "Unused substitute"
            status = "unused"
        elif starter and min_out < 95:
            mins = f"0'-{min_out}'"
            sub_note = f"Subbed off at {min_out}'"
            status = "sub_out"
        elif starter:
            mins = "0'-90+5'"
            sub_note = "Starter (Full match)"
            status = "starter"
        else:
            mins = f"{min_in}'-90+5'"
            sub_note = f"Subbed on at {min_in}'"
            status = "sub_in"

        enriched.append({
            **p,
            "number": j,
            "jersey": j,
            "name": name,
            "short": short,
            "role": role,
            "starter": starter,
            "min_in": min_in,
            "min_out": min_out,
            "mins": str(p.get("mins", mins)),
            "sub_note": str(p.get("sub_note", sub_note)),
            "status": str(p.get("status", status)),
        })
    return enriched


def _init_rally_homography(frame: np.ndarray) -> Tuple[PitchHomography, Dict[str, List[float]]]:
    """Initialize PitchHomography automatically from detected pitch landmarks with scaled fallback."""
    fh, fw = frame.shape[:2]
    sx, sy = fw / 1920.0, fh / 1080.0
    try:
        lms = auto_detect_pitch_landmarks(frame)
        if len(lms) >= 4:
            mapping_tuples = {k: (float(v[0]), float(v[1])) for k, v in lms.items()}
            return PitchHomography.from_named_landmarks(mapping_tuples), lms
    except Exception:
        pass

    default_hd = {
        "halfway_top": [round(945.0 * sx, 1), round(245.3 * sy, 1)],
        "halfway_bottom": [round(855.2 * sx, 1), round(977.3 * sy, 1)],
        "center_circle_top": [round(926.8 * sx, 1), round(394.0 * sy, 1)],
        "center_spot": [round(917.5 * sx, 1), round(469.8 * sy, 1)],
        "center_circle_bottom": [round(906.0 * sx, 1), round(563.0 * sy, 1)],
        "left_pa_top_right": [round(136.0 * sx, 1), round(314.0 * sy, 1)],
        "right_pa_top_left": [round(1748.1 * sx, 1), round(326.1 * sy, 1)],
    }
    mapping_tuples = {k: (float(v[0]), float(v[1])) for k, v in default_hd.items()}
    return PitchHomography.from_named_landmarks(mapping_tuples), default_hd


def _db_has_column(conn: sqlite3.Connection, table: str, col: str) -> bool:
    try:
        cur = conn.cursor()
        cur.execute(f"PRAGMA table_info({table});")
        return any(str(row[1]) == col for row in cur.fetchall())
    except Exception:
        return False


def _try_load_rally_from_100m_db(
    db_path: Path,
    rid_int: int,
    half_str: str,
    match_minute: float,
    barca_defends: str,
    max_frames: int = 200,
    fps: float = DEFAULT_FPS,
) -> List[dict]:
    """Load one rally window directly from locked identities in `outputs/barca_100m_tracking.db`."""
    if not db_path.exists():
        return []
    v_sec = match_minute_to_video_sec(half_str, match_minute)
    start_f = int(round(v_sec * fps))
    end_f = start_f + max_frames

    rows_out: List[dict] = []
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        has_replay_col = _db_has_column(conn, "frames", "is_replay_cut")
        cur = conn.cursor()
        if has_replay_col:
            cur.execute(
                "SELECT frame_idx, players_json FROM frames "
                "WHERE frame_idx >= ? AND frame_idx < ? AND COALESCE(is_replay_cut, 0) = 0 "
                "ORDER BY frame_idx ASC;",
                (start_f, end_f),
            )
        else:
            cur.execute(
                "SELECT frame_idx, players_json FROM frames "
                "WHERE frame_idx >= ? AND frame_idx < ? "
                "ORDER BY frame_idx ASC;",
                (start_f, end_f),
            )
        db_rows = cur.fetchall()
        conn.close()
    except Exception:
        return []

    if len(db_rows) < 20:
        return []

    for f_abs, pj_str in db_rows:
        local_f = int(f_abs - start_f)
        try:
            plist = json.loads(pj_str) if pj_str else []
        except Exception:
            continue
        for p in plist:
            if int(p.get("team", -1)) != 0:
                continue
            j_num = int(p.get("jersey", p.get("id", 0)))
            if j_num <= 0:
                continue
            raw_x = float(np.clip(float(p.get("x", 52.5)), 0.0, PITCH_LENGTH))
            raw_y = float(np.clip(float(p.get("y", 34.0)), 0.0, PITCH_WIDTH))
            if barca_defends == "right":
                norm_x = round(PITCH_LENGTH - raw_x, 2)
                norm_y = round(PITCH_WIDTH - raw_y, 2)
            else:
                norm_x = round(raw_x, 2)
                norm_y = round(raw_y, 2)

            rows_out.append({
                "rally_id": int(rid_int),
                "segment_id": int(rid_int),
                "half": half_str,
                "period": half_str,
                "match_min": float(match_minute),
                "frame_idx": local_f,
                "track_id": j_num,
                "jersey": j_num,
                "player_name": str(p.get("player_name", f"Barca #{j_num}")),
                "tactical_role": str(p.get("slot", "BARCA")),
                "role": str(p.get("slot", "BARCA")),
                "raw_x": round(raw_x, 2),
                "raw_y": round(raw_y, 2),
                "norm_x": norm_x,
                "norm_y": norm_y,
                "pitch_x": norm_x,
                "pitch_y": norm_y,
                "foot_u": round(float(p.get("u", 0.0)), 1),
                "foot_v": round(float(p.get("v", 0.0)), 1),
            })

    return rows_out


def _load_full_match_barca_from_100m_db(
    db_path: Path,
    roster_map: Dict[int, dict],
    fps: float = DEFAULT_FPS,
) -> pd.DataFrame:
    """
    Stream ALL non-replay tactical frames from `outputs/barca_100m_tracking.db` to build
    100% deterministic full-match, H1, and H2 per-player KDE heatmaps and genuine kinematics.
    """
    if not db_path.exists():
        return pd.DataFrame()

    try:
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        has_replay_col = _db_has_column(conn, "frames", "is_replay_cut")
        cur = conn.cursor()
        if has_replay_col:
            cur.execute(
                "SELECT frame_idx, players_json FROM frames "
                "WHERE COALESCE(is_replay_cut, 0) = 0 "
                "ORDER BY frame_idx ASC;"
            )
        else:
            cur.execute(
                "SELECT frame_idx, players_json FROM frames ORDER BY frame_idx ASC;"
            )
        rows = cur.fetchall()
        conn.close()
    except Exception:
        return pd.DataFrame()

    if not rows:
        return pd.DataFrame()

    seg_ids: List[int] = []
    halves: List[str] = []
    frame_idxs: List[int] = []
    jerseys: List[int] = []
    raw_xs: List[float] = []
    raw_ys: List[float] = []
    norm_xs: List[float] = []
    norm_ys: List[float] = []

    h2_frame = int(round(H2_KICKOFF_VIDEO_SEC * fps))
    valid_jerseys = set(roster_map.keys()) if roster_map else set(DEFAULT_PLAYERS_ORDER)

    for f_abs, pj_str in rows:
        if not pj_str:
            continue
        try:
            plist = json.loads(pj_str)
        except Exception:
            continue

        f_int = int(f_abs)
        is_h2 = f_int >= h2_frame
        half_str = "H2" if is_h2 else "H1"
        per_key = "h2" if is_h2 else "h1"
        seg_id = 2 if is_h2 else 1

        for p in plist:
            if int(p.get("team", -1)) != 0:
                continue
            j_num = int(p.get("jersey", p.get("id", 0)))
            if j_num <= 0 or (valid_jerseys and j_num not in valid_jerseys):
                continue
            p_meta = roster_map.get(j_num)
            if p_meta is not None and not _is_player_active_in_period(p_meta, per_key):
                continue

            rx = float(p.get("x", -1.0))
            ry = float(p.get("y", -1.0))
            if not (0.0 <= rx <= PITCH_LENGTH and 0.0 <= ry <= PITCH_WIDTH):
                continue

            if is_h2:
                nx = PITCH_LENGTH - rx
                ny = PITCH_WIDTH - ry
            else:
                nx = rx
                ny = ry

            seg_ids.append(seg_id)
            halves.append(half_str)
            frame_idxs.append(f_int)
            jerseys.append(j_num)
            raw_xs.append(round(rx, 2))
            raw_ys.append(round(ry, 2))
            norm_xs.append(round(nx, 2))
            norm_ys.append(round(ny, 2))

    if not frame_idxs:
        return pd.DataFrame()

    return pd.DataFrame({
        "segment_id": np.array(seg_ids, dtype=np.int32),
        "rally_id": np.array(seg_ids, dtype=np.int32),
        "half": halves,
        "frame_idx": np.array(frame_idxs, dtype=np.int32),
        "jersey": np.array(jerseys, dtype=np.int16),
        "raw_x": np.array(raw_xs, dtype=np.float32),
        "raw_y": np.array(raw_ys, dtype=np.float32),
        "norm_x": np.array(norm_xs, dtype=np.float32),
        "norm_y": np.array(norm_ys, dtype=np.float32),
    })


def _compute_genuine_kinematics(
    df_p: pd.DataFrame,
    x_col: str = "norm_x",
    y_col: str = "norm_y",
    group_col: str = "segment_id",
    fps: float = DEFAULT_FPS,
) -> dict:
    """
    Compute genuine tracked distance (m), average speed (km/h), and peak speed (km/h)
    from tracked 2D pitch coordinates with zero artificial lower floors.
    """
    if df_p.empty or len(df_p) < 3:
        return {"tracked_dist_m": 0.0, "avg_speed_kmh": 0.0, "top_speed_kmh": 0.0}

    fps_safe = max(1.0, float(fps))
    total_dist = 0.0
    total_time = 0.0
    valid_speeds_mps: List[np.ndarray] = []

    grp_key = group_col if group_col in df_p.columns else "rally_id"
    for _, grp in df_p.groupby(grp_key, sort=False):
        if len(grp) < 3:
            continue
        g_sorted = grp.sort_values("frame_idx")
        f_arr = g_sorted["frame_idx"].to_numpy(dtype=np.float64)
        x_s = pd.Series(g_sorted[x_col].to_numpy(dtype=np.float64)).rolling(5, center=True, min_periods=1).mean().to_numpy()
        y_s = pd.Series(g_sorted[y_col].to_numpy(dtype=np.float64)).rolling(5, center=True, min_periods=1).mean().to_numpy()

        dt = np.diff(f_arr) / fps_safe
        step = np.hypot(np.diff(x_s), np.diff(y_s))
        valid = (dt > 0.0) & (dt <= MAX_STEP_DT_SEC)
        if not valid.any():
            continue
        spd_mps = np.where(valid, step / np.where(valid, dt, 1.0), 0.0)
        valid &= (spd_mps <= MAX_PHYS_SPEED_MPS)
        if not valid.any():
            continue

        total_dist += float(step[valid].sum())
        total_time += float(dt[valid].sum())
        valid_speeds_mps.append(spd_mps[valid])

    if not valid_speeds_mps or total_time <= 0.0:
        return {"tracked_dist_m": 0.0, "avg_speed_kmh": 0.0, "top_speed_kmh": 0.0}

    all_sp = np.concatenate(valid_speeds_mps)
    top_kmh = float(np.percentile(all_sp, 98.5) * 3.6)
    avg_kmh = float((total_dist / total_time) * 3.6)

    return {
        "tracked_dist_m": round(total_dist, 1),
        "avg_speed_kmh": round(min(38.0, avg_kmh), 1),
        "top_speed_kmh": round(min(38.0, top_kmh), 1),
    }


def _compute_kde_grid(
    xs: np.ndarray,
    ys: np.ndarray,
    grid_nx: int = 105,
    grid_ny: int = 68,
    bandwidth: float = 4.8,
) -> List[List[float]]:
    """
    Fast vectorized Gaussian KDE over 100% of tracked 2D pitch coordinates (no random subsampling).
    Returns normalized `(grid_ny, grid_nx)` grid in `[0.0, 1.0]`.
    """
    if len(xs) < 4:
        return [[0.0] * grid_nx for _ in range(grid_ny)]

    x_c = np.clip(xs.astype(np.float64, copy=False), 0.0, PITCH_LENGTH)
    y_c = np.clip(ys.astype(np.float64, copy=False), 0.0, PITCH_WIDTH)

    hist, _, _ = np.histogram2d(
        x_c,
        y_c,
        bins=[grid_nx, grid_ny],
        range=[[0.0, PITCH_LENGTH], [0.0, PITCH_WIDTH]],
    )
    sigma_x = bandwidth * (grid_nx / PITCH_LENGTH)
    sigma_y = bandwidth * (grid_ny / PITCH_WIDTH)
    kde = gaussian_filter(hist.T, sigma=(sigma_y, sigma_x), mode="constant", cval=0.0)

    kde_max = float(kde.max())
    if kde_max > 1e-6:
        kde = kde / kde_max

    return np.round(kde, 4).tolist()


def _compute_running_vector_for_mode(
    df_p: pd.DataFrame,
    x_col: str,
    y_col: str,
    avg_x: float,
    avg_y: float,
    fps: float = DEFAULT_FPS,
) -> dict:
    """Compute genuine dominant movement vector & average moving speed with zero fake floors."""
    zero_vec = {
        "dx": 0.0,
        "dy": 0.0,
        "avg_run_speed_kmh": 0.0,
        "angle_deg": 0.0,
        "arrow_head": [round(avg_x, 1), round(avg_y, 1)],
        "zone_vectors": [],
    }
    if len(df_p) < 6:
        return zero_vec

    fps_safe = max(1.0, float(fps))
    grp_key = "segment_id" if "segment_id" in df_p.columns else "rally_id"
    vx_sum, vy_sum = 0.0, 0.0
    dist_sum, dt_sum = 0.0, 0.0
    valid_cnt = 0

    for _, grp in df_p.groupby(grp_key, sort=False):
        if len(grp) < 3:
            continue
        g_sorted = grp.sort_values("frame_idx")
        f_arr = g_sorted["frame_idx"].to_numpy(dtype=np.float64)
        x_arr = g_sorted[x_col].to_numpy(dtype=np.float64)
        y_arr = g_sorted[y_col].to_numpy(dtype=np.float64)

        dt = np.diff(f_arr) / fps_safe
        dx = np.diff(x_arr)
        dy = np.diff(y_arr)
        step = np.hypot(dx, dy)

        valid = (dt > 0.0) & (dt <= MAX_STEP_DT_SEC) & (step >= MIN_MOVING_STEP_M)
        if not valid.any():
            continue
        spd_mps = step[valid] / dt[valid]
        phys = spd_mps <= MAX_PHYS_SPEED_MPS
        if not phys.any():
            continue

        dx_v = dx[valid][phys]
        dy_v = dy[valid][phys]
        dt_v = dt[valid][phys]
        st_v = step[valid][phys]

        vx_sum += float(np.sum(dx_v))
        vy_sum += float(np.sum(dy_v))
        dist_sum += float(np.sum(st_v))
        dt_sum += float(np.sum(dt_v))
        valid_cnt += int(len(dx_v))

    if valid_cnt == 0 or dt_sum <= 1e-6:
        return zero_vec

    mean_vx = vx_sum / dt_sum
    mean_vy = vy_sum / dt_sum
    speed_mps = dist_sum / dt_sum
    speed_kmh = round(min(38.0, speed_mps * 3.6), 1)

    vec_norm = math.hypot(mean_vx, mean_vy)
    if vec_norm > 1e-3:
        scale_m = min(14.0, max(2.5, speed_kmh * 0.45))
        disp_dx = round((mean_vx / vec_norm) * scale_m, 1)
        disp_dy = round((mean_vy / vec_norm) * scale_m, 1)
    else:
        disp_dx, disp_dy = 0.0, 0.0

    end_x = round(float(np.clip(avg_x + disp_dx, 2.0, PITCH_LENGTH - 2.0)), 1)
    end_y = round(float(np.clip(avg_y + disp_dy, 2.0, PITCH_WIDTH - 2.0)), 1)
    angle_deg = round(math.degrees(math.atan2(disp_dy, disp_dx)), 1) if (disp_dx != 0.0 or disp_dy != 0.0) else 0.0

    return {
        "dx": disp_dx,
        "dy": disp_dy,
        "avg_run_speed_kmh": speed_kmh,
        "angle_deg": angle_deg,
        "arrow_head": [end_x, end_y],
        "zone_vectors": [],
    }


def _compute_closest_teammates_for_mode(
    df_sub: pd.DataFrame,
    target_jersey: int,
    x_col: str,
    y_col: str,
    roster_map: Dict[int, dict],
    max_eval_frames: int = 2500,
) -> List[dict]:
    """Vectorized teammate proximity calculation across co-occurring frames."""
    grp_key = "segment_id" if "segment_id" in df_sub.columns else "rally_id"
    df_target = df_sub[df_sub["jersey"] == target_jersey][[grp_key, "frame_idx", x_col, y_col]]
    if df_target.empty:
        return []

    if len(df_target) > max_eval_frames:
        stride = max(1, len(df_target) // max_eval_frames)
        df_target = df_target.iloc[::stride]

    df_others = df_sub[(df_sub["jersey"] != target_jersey) & (df_sub["jersey"] != 1)][
        [grp_key, "frame_idx", "jersey", x_col, y_col]
    ]
    if df_others.empty:
        return []

    merged = df_target.merge(df_others, on=[grp_key, "frame_idx"], suffixes=("_t", "_o"))
    if merged.empty:
        return []

    merged["dist"] = np.hypot(
        merged[f"{x_col}_t"].to_numpy(dtype=np.float64) - merged[f"{x_col}_o"].to_numpy(dtype=np.float64),
        merged[f"{y_col}_t"].to_numpy(dtype=np.float64) - merged[f"{y_col}_o"].to_numpy(dtype=np.float64),
    )

    agg = merged.groupby("jersey").agg(
        avg_dist=("dist", "mean"),
        avg_ox=(f"{x_col}_o", "mean"),
        avg_oy=(f"{y_col}_o", "mean"),
        co_frames=("dist", "count"),
    )

    results = []
    for oj, row in agg.iterrows():
        co_n = int(row["co_frames"])
        if co_n < 5:
            continue
        oj_int = int(oj)
        avg_d = float(row["avg_dist"])
        p_meta = roster_map.get(oj_int, {})
        results.append({
            "jersey": oj_int,
            "name": p_meta.get("name", f"Barca #{oj_int}"),
            "short": p_meta.get("short", f"#{oj_int}"),
            "role": p_meta.get("role", "MID"),
            "teammate_avg_x": round(float(row["avg_ox"]), 1),
            "teammate_avg_y": round(float(row["avg_oy"]), 1),
            "avg_dist_m": round(avg_d, 1),
            "avg_distance_m": round(avg_d, 1),
            "co_frames": co_n,
        })

    results.sort(key=lambda item: item["avg_dist_m"])
    return results[:2]


def _build_mode_analytics(
    df_p: pd.DataFrame,
    df_period_all: pd.DataFrame,
    target_jersey: int,
    x_col: str,
    y_col: str,
    roster_map: Dict[int, dict],
    fps: float = DEFAULT_FPS,
) -> dict:
    xs = df_p[x_col].to_numpy(dtype=np.float64)
    ys = df_p[y_col].to_numpy(dtype=np.float64)
    avg_x = round(float(np.mean(xs)), 1) if len(xs) else 52.5
    avg_y = round(float(np.mean(ys)), 1) if len(ys) else 34.0

    hull_pts: List[List[float]] = []
    hull_area = 0.0
    if len(xs) >= 6:
        try:
            pts = np.column_stack([xs, ys])
            dists_c = np.hypot(xs - avg_x, ys - avg_y)
            keep_m = dists_c <= np.percentile(dists_c, 96.0)
            pts_clean = pts[keep_m] if int(np.sum(keep_m)) >= 6 else pts
            hull = ConvexHull(pts_clean)
            hull_area = round(float(hull.volume), 1)
            hull_pts = [
                [round(float(pts_clean[v, 0]), 1), round(float(pts_clean[v, 1]), 1)]
                for v in hull.vertices
            ]
        except Exception:
            hull_area = 0.0
            hull_pts = []

    n_tot = max(1, len(xs))
    def_pct = round(float(np.sum(xs < 35.0)) * 100.0 / n_tot, 1)
    mid_pct = round(float(np.sum((xs >= 35.0) & (xs < 70.0))) * 100.0 / n_tot, 1)
    att_pct = round(max(0.0, 100.0 - def_pct - mid_pct), 1)

    ys_clamped = np.clip(ys, 0.0, PITCH_WIDTH)
    ch_list = []
    for idx_c in range(len(FIVE_CHANNEL_NAMES)):
        y_lo = float(FIVE_VERTICAL_CHANNELS_Y[idx_c])
        y_hi = float(FIVE_VERTICAL_CHANNELS_Y[idx_c + 1])
        if idx_c == len(FIVE_CHANNEL_NAMES) - 1:
            cnt_c = int(np.sum((ys_clamped >= y_lo) & (ys_clamped <= y_hi)))
        else:
            cnt_c = int(np.sum((ys_clamped >= y_lo) & (ys_clamped < y_hi)))
        ch_list.append({
            "name": FIVE_CHANNEL_NAMES[idx_c],
            "pct": round(cnt_c * 100.0 / n_tot, 1),
        })

    return {
        "avg_x": avg_x,
        "avg_y": avg_y,
        "area_m2": hull_area,
        "hull": hull_pts,
        "heatmap": _compute_kde_grid(xs, ys),
        "running_vector": _compute_running_vector_for_mode(df_p, x_col, y_col, avg_x, avg_y, fps=fps),
        "closest_teammates": _compute_closest_teammates_for_mode(
            df_period_all, target_jersey, x_col, y_col, roster_map
        ),
        "thirds": {
            "defensive_pct": def_pct,
            "middle_pct": mid_pct,
            "attacking_pct": att_pct,
        },
        "channels": ch_list,
    }


def run_barca_90m_rally_engine(
    progress_cb: Optional[Callable] = None,
    force_rescan: bool = False,
    max_frames_per_rally: int = 200,
    prefer_100m_db: bool = True,
    db_path: Optional[Path] = None,
):
    """
    Build `outputs/barca_90m_rallies_heatmap.json` and `outputs/barca_90m_player_trajectories.csv`:
      1. Extracts/processes 30 tactical rally clips + preserves per-rally calibration images
         (`outputs/rally_checkpoints/rally_XX_calib.jpg`).
      2. Computes full-match, H1, and H2 per-player KDE heatmaps (`norm` + `raw`) and genuine
         kinematics directly from locked player identities in `outputs/barca_100m_tracking.db`
         when available (falling back to the 30 rallies if DB does not exist).
      3. Enforces exact half activity windows (`has_data: False` for inactive halves).
    """
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    active_db_path = Path(db_path) if db_path is not None else TRACKING_100M_DB
    OUT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    RALLY_CALIB_DIR.mkdir(parents=True, exist_ok=True)

    try:
        export_4views_verification_grid(str(BASE_DIR / "outputs" / "ai_keypoints_homography_4views.jpg"))
    except Exception:
        pass

    if OUT_JSON_PATH.exists() and not force_rescan:
        print(f"Data file {OUT_JSON_PATH} already exists. Skipping rescan.")
        return

    squad = get_all_barca_match_players()
    roster_map = {int(p["jersey"]): p for p in squad}
    title_by_id = {r[0]: r[3] for r in CANONICAL_30_RALLIES}

    rally_files = ensure_30_rally_clips(clip_duration_sec=max_frames_per_rally / DEFAULT_FPS)
    tracker: Optional[PlayerDetectorTracker] = None

    all_rally_rows: List[dict] = []
    rallies_catalog: List[dict] = []
    total = len(rally_files)
    t_start = time.time()
    db_synced_count = 0

    for idx, r_file in enumerate(rally_files, 1):
        r_name = r_file.stem
        m_num = re.search(r"rally_(\d+)", r_name)
        rid_int = int(m_num.group(1)) if m_num else idx
        is_h2 = "_H2_" in r_name
        half_str = "H2" if is_h2 else "H1"
        barca_defends = "right" if is_h2 else "left"

        try:
            minute_str = r_name.split("_")[-1].replace("m", "")
            match_minute = float(minute_str)
        except Exception:
            match_minute = 46.0 if is_h2 else 5.0

        mm_int = int(match_minute)
        clock_str = f"{mm_int:02d}:00"
        minute_label = f"{mm_int}'"
        score_str = _score_for_minute(half_str, match_minute)
        r_title = title_by_id.get(rid_int, f"Tactical Phase #{rid_int:02d} ({half_str} · {minute_label})")

        _emit_progress(progress_cb, idx, max(1, total), f"Processing {r_name} ({minute_label})...")
        _print_rally_terminal_bar(idx, max(1, total), f"{half_str} {minute_label}", time.time() - t_start)

        cap = cv2.VideoCapture(str(r_file))
        ret, first_frame = cap.read()
        if not ret or first_frame is None:
            cap.release()
            continue

        hg, locked_lms = _init_rally_homography(first_frame)

        # Save and preserve per-rally homography calibration image path
        calib_file = RALLY_CALIB_DIR / f"rally_{rid_int:02d}_calib.jpg"
        calib_img_rel = f"/outputs/rally_checkpoints/rally_{rid_int:02d}_calib.jpg"
        try:
            vis_calib = hg.draw_calibration_overlay(first_frame)
            ok_write = cv2.imwrite(str(calib_file), vis_calib, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok_write:
                calib_img_rel = FALLBACK_4VIEWS_URL
        except Exception:
            calib_img_rel = FALLBACK_4VIEWS_URL

        rallies_catalog.append({
            "rally_id": rid_int,
            "rally_Key": r_name,
            "half": half_str,
            "match_min": match_minute,
            "minute_label": minute_label,
            "clock_str": clock_str,
            "score_str": score_str,
            "title": r_title,
            "clip_url": f"/data/clips/rallies/{r_file.name}",
            "calib_img_url": calib_img_rel,
            "rally_calib_img_url": calib_img_rel,
            "locked_landmarks_count": len(locked_lms),
            "locked_landmarks_names": list(locked_lms.keys()),
        })

        db_rows: List[dict] = []
        if prefer_100m_db and active_db_path.exists():
            db_rows = _try_load_rally_from_100m_db(
                active_db_path,
                rid_int,
                half_str,
                match_minute,
                barca_defends,
                max_frames=max_frames_per_rally,
                fps=DEFAULT_FPS,
            )

        if db_rows:
            cap.release()
            all_rally_rows.extend(db_rows)
            db_synced_count += 1
            continue

        # Fallback: run centralized detector + PitchHomography on this rally clip
        if tracker is None:
            model_path = resolve_yolo_weights_path(str(DETECTION_MODEL_PATH))
            tracker = PlayerDetectorTracker(model_path=model_path, imgsz=960)

        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        f_idx = 0
        frame_detections = []
        track_colors = defaultdict(list)

        while True:
            ret, frame = cap.read()
            if not ret or f_idx >= max_frames_per_rally:
                break

            players, _ball = tracker.process_frame_full(frame, frame_idx=f_idx)
            if f_idx > 0:
                hg.update_with_optical_flow(frame, players)
            hg.transform_tracked_players(players)

            for p in players:
                if p.pitch_xy is not None:
                    px, py = p.pitch_xy
                    if 0.0 <= px <= PITCH_LENGTH and 0.0 <= py <= PITCH_WIDTH:
                        if p.jersey_color is not None:
                            track_colors[p.track_id].append(p.jersey_color)

                        frame_detections.append({
                            "rally_id": rid_int,
                            "frame_idx": f_idx,
                            "track_id": p.track_id,
                            "role": p.role,
                            "foot_u": float(p.foot_uv[0]),
                            "foot_v": float(p.foot_uv[1]),
                            "pitch_x": float(px),
                            "pitch_y": float(py),
                        })
            f_idx += 1
        cap.release()

        if not frame_detections:
            continue

        df_rally = pd.DataFrame(frame_detections)

        barca_tracks = set()
        for tid, clist in track_colors.items():
            if len(clist) >= 3:
                mean_bgr = np.mean(clist, axis=0)
                lab = bgr_to_lab_vec(mean_bgr)
                if lab[0] < 155:
                    barca_tracks.add(tid)

        df_rally["team"] = df_rally["track_id"].apply(lambda tid: 0 if tid in barca_tracks else 1)
        df_rally = stitch_fragmented_tracks(df_rally)

        p_mapping = assign_barca_player_names(
            df_rally,
            formation_name="4-3-3 (Hansi Flick)",
            barca_defends=barca_defends,
            match_minute=match_minute,
        )

        for row in df_rally.itertuples():
            tid = int(row.track_id)
            p_info = p_mapping.get(tid, {})
            j_num = int(p_info.get("number", 0)) if p_info.get("number") else 0
            if j_num <= 0:
                continue

            raw_x = round(float(np.clip(row.pitch_x, 0.0, PITCH_LENGTH)), 2)
            raw_y = round(float(np.clip(row.pitch_y, 0.0, PITCH_WIDTH)), 2)
            if barca_defends == "right":
                norm_x = round(PITCH_LENGTH - raw_x, 2)
                norm_y = round(PITCH_WIDTH - raw_y, 2)
            else:
                norm_x = raw_x
                norm_y = raw_y

            all_rally_rows.append({
                "rally_id": int(rid_int),
                "segment_id": int(rid_int),
                "half": half_str,
                "period": half_str,
                "match_min": float(match_minute),
                "frame_idx": int(row.frame_idx),
                "track_id": tid,
                "jersey": j_num,
                "player_name": p_info.get("full_name", p_info.get("short", f"Barca #{j_num}")),
                "tactical_role": p_info.get("slot", "BARCA"),
                "role": p_info.get("slot", "BARCA"),
                "raw_x": raw_x,
                "raw_y": raw_y,
                "norm_x": norm_x,
                "norm_y": norm_y,
                "pitch_x": norm_x,
                "pitch_y": norm_y,
                "foot_u": round(float(row.foot_u), 1),
                "foot_v": round(float(row.foot_v), 1),
            })

    if total > 0:
        print()

    df_rallies = pd.DataFrame(all_rally_rows)
    if not df_rallies.empty:
        df_rallies.to_csv(OUT_CSV_PATH, index=False)
        print(
            f"[HeatmapEngine] Saved {OUT_CSV_PATH} "
            f"({len(df_rallies):,} rally samples | DB-synced: {db_synced_count}/{total} rallies)"
        )

    # Prefer full locked-identity 100m tracking DB for accurate per-player KDE heatmaps & kinematics
    df_full_db = pd.DataFrame()
    if prefer_100m_db and active_db_path.exists():
        df_full_db = _load_full_match_barca_from_100m_db(active_db_path, roster_map, fps=DEFAULT_FPS)

    if len(df_full_db) >= 50:
        df_heatmap_src = df_full_db
        heatmap_source_label = "barca_100m_tracking.db"
        print(
            f"[HeatmapEngine] Loaded {len(df_full_db):,} locked Barça detections from {active_db_path} "
            f"(H2 split >= frame {H2_KICKOFF_FRAME})"
        )
    elif not df_rallies.empty:
        df_heatmap_src = df_rallies
        heatmap_source_label = "30_rallies_fallback"
    else:
        print("Warning: No player tracks available in either 100m DB or rally clips.")
        return

    rallies_by_id = {int(r["rally_id"]): r for r in rallies_catalog}

    payload = {
        "match": "FC Barcelona vs Real Madrid",
        "stadium": "Spotify Camp Nou (105.0 x 68.0m)",
        "h2_kickoff_video_sec": H2_KICKOFF_VIDEO_SEC,
        "heatmap_source": heatmap_source_label,
        "rallies_count": len(rallies_catalog),
        "total_datapoints": int(len(df_heatmap_src)),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "players_order": [int(p["jersey"]) for p in squad] if squad else DEFAULT_PLAYERS_ORDER,
        "rallies_catalog": rallies_catalog,
        "players": {},
    }

    for p in squad:
        j = int(p["jersey"])
        df_p_src = df_heatmap_src[df_heatmap_src["jersey"] == j]
        df_p_rally = df_rallies[df_rallies["jersey"] == j] if not df_rallies.empty else pd.DataFrame()

        periods_dict = {}
        for per_key, per_filter in (("full", None), ("h1", "H1"), ("h2", "H2")):
            if not _is_player_active_in_period(p, per_key):
                periods_dict[per_key] = {"has_data": False}
                continue

            df_per_all = df_heatmap_src if per_filter is None else df_heatmap_src[df_heatmap_src["half"] == per_filter]
            df_per_p = df_p_src if per_filter is None else df_p_src[df_p_src["half"] == per_filter]
            if len(df_per_p) < 5:
                periods_dict[per_key] = {"has_data": False}
                continue

            kin = _compute_genuine_kinematics(
                df_per_p, x_col="norm_x", y_col="norm_y", group_col="segment_id", fps=DEFAULT_FPS
            )
            if not df_p_rally.empty:
                r_sub = df_p_rally if per_filter is None else df_p_rally[df_p_rally["half"] == per_filter]
                r_cnt = int(r_sub["rally_id"].nunique()) if not r_sub.empty else 0
            else:
                r_cnt = 0

            periods_dict[per_key] = {
                "has_data": True,
                "tracked_dist_m": kin["tracked_dist_m"],
                "avg_speed_kmh": kin["avg_speed_kmh"],
                "top_speed_kmh": kin["top_speed_kmh"],
                "rallies_count": r_cnt,
                "sample_frames": int(len(df_per_p)),
                "norm": _build_mode_analytics(df_per_p, df_per_all, j, "norm_x", "norm_y", roster_map, fps=DEFAULT_FPS),
                "raw": _build_mode_analytics(df_per_p, df_per_all, j, "raw_x", "raw_y", roster_map, fps=DEFAULT_FPS),
            }

        player_rallies = []
        if not df_p_rally.empty:
            for rid_val, grp_r in df_p_rally.groupby("rally_id"):
                r_meta = rallies_by_id.get(int(rid_val), {})
                half_r = str(r_meta.get("half", "H1"))
                if not _is_player_active_in_period(p, "h2" if half_r == "H2" else "h1"):
                    continue
                r_kin = _compute_genuine_kinematics(
                    grp_r, x_col="norm_x", y_col="norm_y", group_col="rally_id", fps=DEFAULT_FPS
                )
                player_rallies.append({
                    "rally_id": int(rid_val),
                    "half": half_r,
                    "minute_label": r_meta.get("minute_label", "1'"),
                    "clock_str": r_meta.get("clock_str", "01:00"),
                    "score_str": r_meta.get("score_str", _score_for_minute(half_r, float(r_meta.get("match_min", 1.0)))),
                    "title": r_meta.get("title", f"Rally #{rid_val}"),
                    "clip_url": r_meta.get("clip_url", ""),
                    "calib_img_url": r_meta.get("calib_img_url", r_meta.get("rally_calib_img_url", FALLBACK_4VIEWS_URL)),
                    "locked_landmarks_count": r_meta.get("locked_landmarks_count", 0),
                    "locked_landmarks_names": r_meta.get("locked_landmarks_names", []),
                    "player_peak_kmh": r_kin["top_speed_kmh"],
                    "player_dist_m": r_kin["tracked_dist_m"],
                    "avg_norm_x": round(float(grp_r["norm_x"].mean()), 1),
                    "avg_norm_y": round(float(grp_r["norm_y"].mean()), 1),
                })

        full_period = periods_dict.get("full", {})
        full_norm = full_period.get("norm", {}) if full_period.get("has_data") else {}
        h1_period = periods_dict.get("h1", {})
        h2_period = periods_dict.get("h2", {})

        payload["players"][str(j)] = {
            "number": j,
            "jersey": j,
            "name": p["name"],
            "short": p["short"],
            "role": p["role"],
            "starter": p["starter"],
            "status": p["status"],
            "min_in": p["min_in"],
            "min_out": p["min_out"],
            "mins": p["mins"],
            "sub_note": p["sub_note"],
            "goals": p.get("goals", []),
            "has_data": bool(full_period.get("has_data", False)),
            "data_points": int(full_period.get("sample_frames", 0)),
            "tracked_dist_m": float(full_period.get("tracked_dist_m", 0.0)),
            "top_speed_kmh": float(full_period.get("top_speed_kmh", 0.0)),
            "avg_x": full_norm.get("avg_x"),
            "avg_y": full_norm.get("avg_y"),
            "convex_hull_m2": float(full_norm.get("area_m2", 0.0)),
            "channels": full_norm.get("channels", []),
            "closest_teammates": full_norm.get("closest_teammates", []),
            "vectors": {"primary_vector": full_norm.get("running_vector", {})},
            "kde_normalized": full_norm.get("heatmap", []),
            "kde_h1": h1_period.get("norm", {}).get("heatmap") if h1_period.get("has_data") else None,
            "kde_h2": h2_period.get("norm", {}).get("heatmap") if h2_period.get("has_data") else None,
            "periods": periods_dict,
            "rallies": player_rallies,
        }

    OUT_JSON_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    active_cnt = sum(1 for v in payload["players"].values() if v.get("has_data"))
    print(
        f"[HeatmapEngine] Exported {OUT_JSON_PATH} "
        f"({active_cnt}/{len(payload['players'])} active players | source={heatmap_source_label})"
    )


def export_barca_90m_player_png(jersey: int, period: str = "full", coord_mode: str = "norm") -> Path:
    """Export a 1920x1080 PNG heatmap infographic for one FC Barcelona player."""
    out_file = BASE_DIR / "outputs" / f"barca_90m_heatmap_player_{jersey}_{period}_{coord_mode}.png"
    out_file.parent.mkdir(parents=True, exist_ok=True)

    kde = None
    p_name = f"Barca #{jersey}"
    p_role = "MID"
    avg_x, avg_y = 52.5, 34.0
    has_data = False

    if OUT_JSON_PATH.exists():
        try:
            data = json.loads(OUT_JSON_PATH.read_text(encoding="utf-8"))
            p_data = data.get("players", {}).get(str(jersey), {})
            p_name = p_data.get("name", p_name)
            p_role = p_data.get("role", p_role)
            per_obj = (p_data.get("periods") or {}).get(period) or {}
            has_data = bool(per_obj.get("has_data", False))
            if has_data:
                mode_obj = per_obj.get(coord_mode) or per_obj.get("norm") or {}
                kde = mode_obj.get("heatmap")
                avg_x = float(mode_obj.get("avg_x", 52.5))
                avg_y = float(mode_obj.get("avg_y", 34.0))
        except Exception:
            pass

    if not kde:
        kde = [[0.0] * 105 for _ in range(68)]

    kde_arr = np.clip(np.array(kde, dtype=np.float32), 0.0, 1.0)
    heat_color = cv2.applyColorMap((kde_arr * 255).astype(np.uint8), cv2.COLORMAP_JET)
    heat_resized = cv2.resize(heat_color, (1680, 920), interpolation=cv2.INTER_CUBIC)

    canvas = np.full((1080, 1920, 3), (14, 20, 16), dtype=np.uint8)
    pad_x, pad_y = 120, 100
    pw, ph = 1680, 920

    pitch_img = np.full((ph, pw, 3), (28, 62, 38), dtype=np.uint8)
    mask_active = cv2.resize(kde_arr, (pw, ph), interpolation=cv2.INTER_LINEAR) > 0.05
    blended_pitch = cv2.addWeighted(heat_resized, 0.62, pitch_img, 0.38, 0)
    pitch_img[mask_active] = blended_pitch[mask_active]

    cv2.rectangle(pitch_img, (0, 0), (pw - 1, ph - 1), (235, 245, 238), 3)
    cv2.line(pitch_img, (pw // 2, 0), (pw // 2, ph), (235, 245, 238), 2)
    cv2.circle(pitch_img, (pw // 2, ph // 2), int(9.15 / 105.0 * pw), (235, 245, 238), 2)

    if has_data:
        cx = int(np.clip(avg_x / 105.0 * pw, 25, pw - 25))
        cy = int(np.clip(avg_y / 68.0 * ph, 25, ph - 25))
        cv2.circle(pitch_img, (cx, cy), 22, TEAM_COLORS_BGR[0], -1, cv2.LINE_AA)
        cv2.circle(pitch_img, (cx, cy), 24, (255, 255, 255), 3, cv2.LINE_AA)
        cv2.putText(
            pitch_img, str(jersey), (cx - 10, cy + 6),
            cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA,
        )
    else:
        cv2.putText(
            pitch_img,
            f"NO ACTIVE MINUTES IN {period.upper()}",
            (pw // 2 - 260, ph // 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.1,
            (220, 225, 230),
            2,
            cv2.LINE_AA,
        )

    canvas[pad_y : pad_y + ph, pad_x : pad_x + pw] = pitch_img
    title = (
        f"FC BARCELONA  |  #{jersey} {p_name.upper()} ({p_role})  |  "
        f"90M HEATMAP ({period.upper()} - {coord_mode.upper()})"
    )
    cv2.putText(canvas, title, (pad_x, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)

    cv2.imwrite(str(out_file), canvas)
    return out_file


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="VisionPitch — Barca 90m Individual Heatmap & Rally Engine")
    parser.add_argument("--db-path", type=str, default=str(TRACKING_100M_DB), help="Path to barca_100m_tracking.db")
    parser.add_argument("--force-rescan", action="store_true", default=True, help="Rebuild heatmap JSON from scratch")
    parser.add_argument("--no-db", action="store_true", help="Ignore 100m tracking DB and process 30 clips directly")
    args = parser.parse_args()
    run_barca_90m_rally_engine(
        force_rescan=args.force_rescan,
        prefer_100m_db=not args.no_db,
        db_path=Path(args.db_path),
    )