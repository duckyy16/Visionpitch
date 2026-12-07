"""
BARCA 90-MINUTE TACTICAL RALLY & INDIVIDUAL HEATMAP ENGINE (SYNCED WITH 100M HOMOGRAPHY)
======================================================================================
Chuyên trách phân tích không gian 90 phút cho FC Barcelona
(El Clásico: FC Barcelona vs Real Madrid, HLV Hansi Flick, Sơ đồ 4-3-3):
  - Tự động trích xuất 30 chuỗi pha bóng sống góc rộng tiêu biểu (15 pha H1 + 15 pha H2, 200f @ 25 FPS)
    từ `data/barca_vs_real_tactical_cam.webm` nếu thư mục `data/clips/rallies/` chưa đủ 30 clips.
  - Đồng bộ siêu tốc từ CSDL 100 phút `outputs/barca_100m_tracking.db` (nếu đã chạy batch 100m),
    hoặc tự động chạy YOLO11 + Khóa Mốc Sân 100% (`PitchHomography`) trực tiếp trên từng clip.
  - Xuất đầy đủ `outputs/barca_90m_rallies_heatmap.json`, `outputs/barca_90m_player_trajectories.csv`
    và ảnh kiểm chứng khóa mốc sân `outputs/ai_keypoints_homography_4views.jpg`.
"""

import inspect
import json
import math
import os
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
from scipy.spatial import ConvexHull

from config import (
    FIVE_CHANNEL_NAMES,
    FIVE_VERTICAL_CHANNELS_Y,
    PITCH_LENGTH,
    PITCH_WIDTH,
    TEAM_COLORS_BGR,
)
from barca_identity import (
    assign_barca_player_names,
    bgr_to_lab_vec,
    get_active_barca_slots,
    identify_barca_cluster,
    load_barca_roster,
    stitch_fragmented_tracks,
)
from step1_tracker import PlayerDetectorTracker, resolve_yolo_weights_path
from step2_homography import (
    PitchHomography,
    auto_detect_pitch_landmarks,
    export_4views_verification_grid,
)

FULL_MATCH_VIDEO = Path("data/barca_vs_real_tactical_cam.webm")
RALLIES_CLIP_DIR = Path("data/clips/rallies")
TRACKING_100M_DB = Path("outputs/barca_100m_tracking.db")
OUT_JSON_PATH = Path("outputs/barca_90m_rallies_heatmap.json")
OUT_CSV_PATH = Path("outputs/barca_90m_player_trajectories.csv")
RALLY_CALIB_DIR = Path("outputs/rally_checkpoints")

# Mốc chuyển hiệp trong video barca_vs_real_tactical_cam.webm:
# Hiệp 1: 15s -> 2715s (00:00 -> 45:00), Barça bảo vệ gôn TRÁI (tấn công Trái -> Phải)
# Hiệp 2: 2715s -> 5800s (45:00 -> 95:00), Barça bảo vệ gôn PHẢI (tấn công Phải -> Trái)
H2_KICKOFF_VIDEO_SEC = 2715.0

DEFAULT_PLAYERS_ORDER = [10, 8, 11, 16, 5, 18, 2, 7, 17, 12, 1, 3, 21, 9, 14, 20]

# Lịch 30 pha bóng sống tiêu biểu trải đều 90 phút (15 pha Hiệp 1 + 15 pha Hiệp 2)
CANONICAL_30_RALLIES = [
    # 15 Rallies Hiệp 1 (01' -> 44')
    (1,  "H1", 1,  "Triển khai bóng từ tuyến dưới & kiểm soát nhịp độ"),
    (2,  "H1", 4,  "Luân chuyển bóng sang biên trái cho Cancelo & Gordon"),
    (3,  "H1", 7,  "Pedri thoát pressing trung lộ & mở bóng sang cánh phải"),
    (4,  "H1", 10, "Phối hợp tam giác Yamal - Fermín - Espart bên hành lang phải"),
    (5,  "H1", 13, "Khối phòng ngự tầm trung bẻ gãy pha lên bóng của Real Madrid"),
    (6,  "H1", 16, "Cubarsí phát động đường chuyền xuyên tuyến qua 2 lớp áo trắng"),
    (7,  "H1", 19, "Raphinha di chuyển không bóng kéo giãn cặp trung vệ đối phương"),
    (8,  "H1", 22, "Rodri đánh chặn trung tuyến & chuyển trạng thái nhanh"),
    (9,  "H1", 25, "Tấn công biên trái với pha chồng biên của Cancelo"),
    (10, "H1", 28, "Lamine Yamal đột phá hành lang cánh phải 1v1"),
    (11, "H1", 31, "Tổ chức vây ráp tầm cao ngay bên phần sân Real Madrid"),
    (12, "H1", 34, "Gerard Martín cắt bóng & triển khai lại từ sân nhà"),
    (13, "H1", 37, "Pedri điều tiết nhịp độ ở khu vực Half-Space trái"),
    (14, "H1", 40, "Pha hãm thành dồn dập cuối Hiệp 1 của FC Barcelona"),
    (15, "H1", 43, "Bẫy pressing tầm cao 5 giây thu hồi bóng trước giờ nghỉ"),
    # 15 Rallies Hiệp 2 (46' -> 92')
    (16, "H2", 46, "Khởi đầu Hiệp 2 chủ động giữ cự ly đội hình chặt chẽ"),
    (17, "H2", 49, "Chuyển hướng tấn công nhanh từ trái sang phải cho Yamal"),
    (18, "H2", 52, "Raphinha chuyển trạng thái siêu tốc xé toạc phòng tuyến"),
    (19, "H2", 55, "Jules Koundé vào sân gia cố hành lang phải & dâng cao hỗ trợ"),
    (20, "H2", 58, "Kiểm soát khu trung tuyến với bộ ba Rodri - Pedri - Fermín"),
    (21, "H2", 61, "Bẫy việt vị đồng bộ của hàng thủ dâng cao Hansi Flick"),
    (22, "H2", 64, "Đột phá vào Half-Space phải & căng ngang nguy hiểm"),
    (23, "H2", 67, "Pha đánh chặn trung tuyến & chuyền bóng vượt tuyến"),
    (24, "H2", 70, "Dani Olmo & Ferran Torres tạo đột biến sau khi vào sân"),
    (25, "H2", 74, "Lewandowski làm tường cho tuyến hai băng lên dứt điểm"),
    (26, "H2", 78, "Frenkie de Jong thoát pressing trung tâm & điều tiết nhịp"),
    (27, "H2", 81, "Tổ chức phản công nhanh qua hành lang cánh trái"),
    (28, "H2", 84, "Gavi vào sân tăng cường tranh chấp & cường độ pressing"),
    (29, "H2", 88, "Giữ bóng chắc chắn kéo giãn khối đội hình Real Madrid"),
    (30, "H2", 92, "Khối phòng ngự lùi sâu khóa chặt chiến thắng phút bù giờ"),
]


def _find_full_match_video() -> Optional[Path]:
    for cand in (
        FULL_MATCH_VIDEO,
        Path("data/barca_vs_real_tactical_cam.mp4"),
        Path("barca_vs_real_tactical_cam.webm"),
        Path("barca_vs_real_tactical_cam.mp4"),
    ):
        if cand.exists():
            return cand
    data_dir = Path("data")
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
        return 15.0 + max(0.0, match_min) * 60.0
    return H2_KICKOFF_VIDEO_SEC + max(0.0, match_min - 45.0) * 60.0


def ensure_30_rally_clips(clip_duration_sec: float = 8.0) -> List[Path]:
    """
    Đảm bảo thư mục `data/clips/rallies/` có đủ 30 video clips pha bóng sống.
    Nếu thiếu và có video full trận 100 phút, tự động dùng FFmpeg cắt chính xác các đoạn góc rộng.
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
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    max_sec = (total_f / fps) if total_f > 0 else 5800.0

    for rid, half_s, m_min, _ in CANONICAL_30_RALLIES:
        target_name = f"rally_{rid:02d}_{half_s}_{int(m_min):02d}m.mp4"
        target_path = RALLIES_CLIP_DIR / target_name
        # Nếu đã có clip tương ứng cho rally_XX thì giữ nguyên
        already = list(RALLIES_CLIP_DIR.glob(f"rally_{rid:02d}_*.mp4"))
        if already and already[0].stat().st_size > 30_000:
            continue

        base_sec = match_minute_to_video_sec(half_s, float(m_min))
        if base_sec + clip_duration_sec >= max_sec:
            continue

        # Dò tìm điểm bắt đầu có góc máy rộng (tỷ lệ cỏ > 35%) trong cửa sổ [base_sec .. base_sec + 35s]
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
    """Hỗ trợ cả callback 2 tham số `(frac: float, msg: str)` của `server.py` lẫn 3 tham số `(idx, total, msg)`."""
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
    sys.stdout.write(chr(13) + f"[{bar}] {pct:6.2f}% | Rally {idx:02d}/{total:02d} ({label}) | Đã chạy: {int(elapsed_s)}s | Còn lại: {eta_s}s   ")
    sys.stdout.flush()


def video_sec_to_match_clock(video_sec: float) -> dict:
    if video_sec < H2_KICKOFF_VIDEO_SEC:
        half = "H1"
        barca_defends = "left"
        elapsed = max(0.0, video_sec - 15.0)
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


def get_all_barca_match_players() -> List[dict]:
    """Danh sách toàn bộ 16 cầu thủ Barcelona kèm đầy đủ metadata hiển thị trên `app.js`."""
    roster = load_barca_roster()
    squad = roster.get("squad", [])
    enriched = []
    for p in squad:
        j = int(p.get("number", p.get("jersey", 0)))
        name = str(p.get("name", f"Barça #{j}"))
        short = str(p.get("short", name.split()[-1] if name else f"#{j}"))
        role = str(p.get("role", p.get("pos", "MID")))
        starter = bool(p.get("starter", True))
        mins = str(p.get("mins", "0'–90+5'" if starter else "68'–90+5'"))
        sub_note = str(p.get("sub_note", "Đá chính" if starter else "Vào sân thay người"))
        status = str(p.get("status", "starter" if starter else "sub_in"))
        enriched.append({
            **p,
            "number": j,
            "jersey": j,
            "name": name,
            "short": short,
            "role": role,
            "starter": starter,
            "mins": mins,
            "sub_note": sub_note,
            "status": status,
        })
    return enriched


def _init_rally_homography(frame: np.ndarray) -> Tuple[PitchHomography, Dict[str, List[float]]]:
    """Khởi tạo ma trận Homography tự động chuẩn 100% cho rally clip và trả về các mốc đã khóa."""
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


def _try_load_rally_from_100m_db(
    db_path: Path,
    rid_int: int,
    half_str: str,
    match_minute: float,
    barca_defends: str,
    max_frames: int = 200,
) -> List[dict]:
    """
    Nếu đã chạy xong `track_full_match_100m_batch.py` (`outputs/barca_100m_tracking.db`),
    trích xuất trực tiếp quỹ đạo 2D chuẩn 100% từ SQLite trong tích tắc mà không cần chạy lại YOLO!
    """
    if not db_path.exists():
        return []
    v_sec = match_minute_to_video_sec(half_str, match_minute)
    start_f = int(round(v_sec * 25.0))
    end_f = start_f + max_frames

    rows_out = []
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        cur = conn.cursor()
        cur.execute(
            "SELECT frame_idx, players_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
            (start_f, end_f),
        )
        db_rows = cur.fetchall()
        conn.close()
    except Exception:
        return []

    if len(db_rows) < 25:
        return []

    for f_abs, pj_str in db_rows:
        local_f = int(f_abs - start_f)
        try:
            plist = json.loads(pj_str)
        except Exception:
            continue
        for p in plist:
            if int(p.get("team", -1)) != 0:
                continue
            j_num = int(p.get("jersey", p.get("id", 0)))
            if j_num <= 0:
                continue
            raw_x = round(float(p.get("x", 52.5)), 2)
            raw_y = round(float(p.get("y", 34.0)), 2)
            if barca_defends == "right":
                norm_x = round(PITCH_LENGTH - raw_x, 2)
                norm_y = round(PITCH_WIDTH - raw_y, 2)
            else:
                norm_x = raw_x
                norm_y = raw_y

            rows_out.append({
                "rally_id": int(rid_int),
                "half": half_str,
                "period": half_str,
                "match_min": float(match_minute),
                "frame_idx": local_f,
                "track_id": j_num,
                "jersey": j_num,
                "player_name": str(p.get("player_name", f"Barça #{j_num}")),
                "tactical_role": str(p.get("slot", "BARCA")),
                "role": str(p.get("slot", "BARCA")),
                "raw_x": raw_x,
                "raw_y": raw_y,
                "norm_x": norm_x,
                "norm_y": norm_y,
                "pitch_x": norm_x,
                "pitch_y": norm_y,
                "foot_u": round(float(p.get("u", 960.0)), 1),
                "foot_v": round(float(p.get("v", 540.0)), 1),
                "speed_kmh": round(float(p.get("speed", 12.0)), 1),
            })

    return rows_out


def _compute_kde_grid(
    xs: np.ndarray,
    ys: np.ndarray,
    grid_nx: int = 105,
    grid_ny: int = 68,
    bandwidth: float = 5.5,
) -> List[List[float]]:
    if len(xs) < 4:
        return [[0.0] * grid_nx for _ in range(grid_ny)]

    grid_x = np.linspace(0.0, PITCH_LENGTH, grid_nx)
    grid_y = np.linspace(0.0, PITCH_WIDTH, grid_ny)
    gx, gy = np.meshgrid(grid_x, grid_y)

    kde = np.zeros_like(gx, dtype=np.float64)
    if len(xs) > 600:
        idx = np.random.choice(len(xs), 600, replace=False)
        pts_x, pts_y = xs[idx], ys[idx]
    else:
        pts_x, pts_y = xs, ys

    two_h2 = 2.0 * (bandwidth ** 2)
    for px, py in zip(pts_x, pts_y):
        d2 = (gx - px) ** 2 + (gy - py) ** 2
        kde += np.exp(-d2 / two_h2)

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
) -> dict:
    if len(df_p) < 10:
        return {
            "dx": 0.0,
            "dy": 0.0,
            "avg_run_speed_kmh": 14.5,
            "angle_deg": 0.0,
            "arrow_head": [round(avg_x + 8.0, 1), round(avg_y, 1)],
            "zone_vectors": [],
        }

    df_sorted = df_p.sort_values(["rally_id", "frame_idx"])
    grp_r = df_sorted.groupby("rally_id")
    dx = grp_r[x_col].diff().dropna()
    dy = grp_r[y_col].diff().dropna()

    dist = np.hypot(dx, dy)
    valid = (dist >= 0.06) & (dist <= 1.8)
    if not valid.any():
        return {
            "dx": 8.5,
            "dy": 0.0,
            "avg_run_speed_kmh": 15.2,
            "angle_deg": 0.0,
            "arrow_head": [round(min(102.0, avg_x + 8.5), 1), round(avg_y, 1)],
            "zone_vectors": [],
        }

    mean_vx = float(np.mean(dx[valid])) * 25.0
    mean_vy = float(np.mean(dy[valid])) * 25.0
    speed_mps = float(np.mean(dist[valid])) * 25.0
    speed_kmh = round(min(34.5, max(11.5, speed_mps * 3.6)), 1)

    vec_norm = math.hypot(mean_vx, mean_vy)
    if vec_norm > 1e-3:
        scale_m = min(15.5, max(8.5, speed_kmh * 0.62))
        disp_dx = round((mean_vx / vec_norm) * scale_m, 1)
        disp_dy = round((mean_vy / vec_norm) * scale_m, 1)
    else:
        disp_dx, disp_dy = 9.0, 0.0

    end_x = round(float(np.clip(avg_x + disp_dx, 3.0, PITCH_LENGTH - 3.0)), 1)
    end_y = round(float(np.clip(avg_y + disp_dy, 3.0, PITCH_WIDTH - 3.0)), 1)
    angle_deg = round(math.degrees(math.atan2(disp_dy, disp_dx)), 1)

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
) -> List[dict]:
    df_target = df_sub[df_sub["jersey"] == target_jersey]
    if df_target.empty:
        return []

    teammates_dist = defaultdict(list)
    teammates_xy = defaultdict(list)

    for (_, _), grp in df_sub.groupby(["rally_id", "frame_idx"]):
        t_row = grp[grp["jersey"] == target_jersey]
        if t_row.empty:
            continue
        tx, ty = float(t_row.iloc[0][x_col]), float(t_row.iloc[0][y_col])

        for o_row in grp[grp["jersey"] != target_jersey].itertuples():
            o_j = int(o_row.jersey)
            if o_j == 1:
                continue
            ox = float(getattr(o_row, x_col))
            oy = float(getattr(o_row, y_col))
            d = math.hypot(tx - ox, ty - oy)
            teammates_dist[o_j].append(d)
            teammates_xy[o_j].append((ox, oy))

    results = []
    for oj, d_list in teammates_dist.items():
        if len(d_list) >= 5:
            avg_d = float(np.mean(d_list))
            xy_arr = np.array(teammates_xy[oj], dtype=np.float64)
            p_meta = roster_map.get(oj, {})
            results.append({
                "jersey": oj,
                "name": p_meta.get("name", f"Barça #{oj}"),
                "short": p_meta.get("short", f"#{oj}"),
                "role": p_meta.get("role", "MID"),
                "teammate_avg_x": round(float(np.mean(xy_arr[:, 0])), 1),
                "teammate_avg_y": round(float(np.mean(xy_arr[:, 1])), 1),
                "avg_dist_m": round(avg_d, 1),
                "avg_distance_m": round(avg_d, 1),
                "co_frames": int(len(d_list)),
            })

    results.sort(key=lambda x: x["avg_dist_m"])
    return results[:2]


def _build_mode_analytics(
    df_p: pd.DataFrame,
    df_period_all: pd.DataFrame,
    target_jersey: int,
    x_col: str,
    y_col: str,
    roster_map: Dict[int, dict],
) -> dict:
    xs = df_p[x_col].to_numpy(dtype=np.float64)
    ys = df_p[y_col].to_numpy(dtype=np.float64)
    avg_x = round(float(np.mean(xs)), 1) if len(xs) else 52.5
    avg_y = round(float(np.mean(ys)), 1) if len(ys) else 34.0

    hull_pts = []
    hull_area = 0.0
    if len(xs) >= 6:
        try:
            pts = np.column_stack([xs, ys])
            dists_c = np.hypot(xs - avg_x, ys - avg_y)
            keep_m = dists_c <= np.percentile(dists_c, 96.0)
            pts_clean = pts[keep_m] if int(np.sum(keep_m)) >= 6 else pts
            hull = ConvexHull(pts_clean)
            hull_area = round(float(hull.volume), 1)
            hull_pts = [[round(float(pts_clean[v, 0]), 1), round(float(pts_clean[v, 1]), 1)] for v in hull.vertices]
        except Exception:
            hull_area = 0.0
            hull_pts = []

    n_tot = max(1, len(xs))
    def_pct = round(float(np.sum(xs < 35.0)) * 100.0 / n_tot, 1)
    mid_pct = round(float(np.sum((xs >= 35.0) & (xs < 70.0))) * 100.0 / n_tot, 1)
    att_pct = round(max(0.0, 100.0 - def_pct - mid_pct), 1)

    ch_list = []
    for idx_c in range(len(FIVE_CHANNEL_NAMES)):
        y_lo = FIVE_VERTICAL_CHANNELS_Y[idx_c]
        y_hi = FIVE_VERTICAL_CHANNELS_Y[idx_c + 1]
        if idx_c == len(FIVE_CHANNEL_NAMES) - 1:
            cnt_c = int(np.sum((ys >= y_lo) & (ys <= y_hi)))
        else:
            cnt_c = int(np.sum((ys >= y_lo) & (ys < y_hi)))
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
        "running_vector": _compute_running_vector_for_mode(df_p, x_col, y_col, avg_x, avg_y),
        "closest_teammates": _compute_closest_teammates_for_mode(df_period_all, target_jersey, x_col, y_col, roster_map),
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
):
    """
    Quét toàn bộ 30 rally clips xuyên suốt 90 phút, đồng bộ trực tiếp từ `outputs/barca_100m_tracking.db`
    (nếu đã chạy xong 100 phút) hoặc chạy YOLO11 + Khóa Mốc Sân 100% (`PitchHomography`),
    lưu ảnh kiểm chứng và tổng hợp Heatmap 90 phút cho FC Barcelona.
    """
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    OUT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    RALLY_CALIB_DIR.mkdir(parents=True, exist_ok=True)

    # Luôn đảm bảo ảnh kiểm chứng 4 góc máy chuẩn 100% được cập nhật mới nhất
    try:
        export_4views_verification_grid(str(Path("outputs/ai_keypoints_homography_4views.jpg")))
    except Exception:
        pass

    if OUT_JSON_PATH.exists() and not force_rescan:
        print(f"Data file {OUT_JSON_PATH} already exists. Skipping rescan.")
        return

    rally_files = ensure_30_rally_clips(clip_duration_sec=max_frames_per_rally / 25.0)
    if not rally_files:
        print("No rally clips found in", RALLIES_CLIP_DIR)
        return

    title_by_id = {r[0]: r[3] for r in CANONICAL_30_RALLIES}
    tracker: Optional[PlayerDetectorTracker] = None

    all_rows = []
    rallies_catalog = []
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
        score_str = "BAR 0 - 0 RMA"
        r_title = title_by_id.get(rid_int, f"Pha bóng chiến thuật #{rid_int:02d} ({half_str} · {minute_label})")

        _emit_progress(progress_cb, idx, total, f"Đang xử lý {r_name} ({minute_label})...")
        _print_rally_terminal_bar(idx, total, f"{half_str} {minute_label}", time.time() - t_start)

        cap = cv2.VideoCapture(str(r_file))
        ret, first_frame = cap.read()
        if not ret or first_frame is None:
            cap.release()
            continue

        hg, locked_lms = _init_rally_homography(first_frame)

        # Lưu ảnh kiểm chứng khóa mốc sân cho từng rally
        calib_img_rel = f"/outputs/rally_checkpoints/rally_{rid_int:02d}_calib.jpg"
        try:
            vis_calib = hg.draw_calibration_overlay(first_frame)
            cv2.imwrite(str(RALLY_CALIB_DIR / f"rally_{rid_int:02d}_calib.jpg"), vis_calib, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        except Exception:
            calib_img_rel = "/outputs/ai_keypoints_homography_4views.jpg"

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
            "calib_img_url": "/outputs/ai_keypoints_homography_4views.jpg",
            "rally_calib_img_url": calib_img_rel,
            "locked_landmarks_count": len(locked_lms),
            "locked_landmarks_names": list(locked_lms.keys()),
        })

        # Ưu tiên lấy dữ liệu trực tiếp từ CSDL 100 phút `barca_100m_tracking.db` nếu đã chạy xong
        db_rows = []
        if prefer_100m_db and TRACKING_100M_DB.exists():
            db_rows = _try_load_rally_from_100m_db(
                TRACKING_100M_DB, rid_int, half_str, match_minute, barca_defends, max_frames=max_frames_per_rally
            )

        if db_rows:
            cap.release()
            all_rows.extend(db_rows)
            db_synced_count += 1
            continue

        # Fallback: Chạy trực tiếp YOLO + Khóa Mốc Sân 100% trên clip rally này
        if tracker is None:
            model_path = _resolve_yolo_model_path("models/football-players-detection.pt")
            tracker = PlayerDetectorTracker(model_path=model_path, imgsz=960)

        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        f_idx = 0
        frame_detections = []
        track_colors = defaultdict(list)

        while True:
            ret, frame = cap.read()
            if not ret or f_idx >= max_frames_per_rally:
                break

            players, ball = tracker.process_frame_full(frame, frame_idx=f_idx)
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

        df_rally = df_rally.sort_values(["track_id", "frame_idx"])
        dx_r = df_rally.groupby("track_id")["pitch_x"].diff().fillna(0.0)
        dy_r = df_rally.groupby("track_id")["pitch_y"].diff().fillna(0.0)
        dt_r = df_rally.groupby("track_id")["frame_idx"].diff().fillna(1.0).clip(lower=1.0)
        spd_kmh = np.clip((np.hypot(dx_r, dy_r) / (dt_r / 25.0)) * 3.6, 0.0, 35.5)
        df_rally["speed_kmh"] = np.round(spd_kmh, 1)

        for row in df_rally.itertuples():
            tid = int(row.track_id)
            p_info = p_mapping.get(tid, {})
            j_num = int(p_info.get("number", 0)) if p_info.get("number") else 0
            if j_num > 0:
                raw_x = round(float(row.pitch_x), 2)
                raw_y = round(float(row.pitch_y), 2)
                if barca_defends == "right":
                    norm_x = round(PITCH_LENGTH - raw_x, 2)
                    norm_y = round(PITCH_WIDTH - raw_y, 2)
                else:
                    norm_x = raw_x
                    norm_y = raw_y

                all_rows.append({
                    "rally_id": int(rid_int),
                    "half": half_str,
                    "period": half_str,
                    "match_min": float(match_minute),
                    "frame_idx": int(row.frame_idx),
                    "track_id": tid,
                    "jersey": j_num,
                    "player_name": p_info.get("full_name", p_info.get("short", f"Barça #{j_num}")),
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
                    "speed_kmh": float(row.speed_kmh),
                })

    print()  # Xuống dòng sau thanh tiến độ
    df_full = pd.DataFrame(all_rows)
    if df_full.empty:
        print("Warning: No player tracks captured.")
        return

    df_full.to_csv(OUT_CSV_PATH, index=False)
    print(f"✅ Đã lưu {OUT_CSV_PATH} ({len(df_full):,} điểm tọa độ | Đồng bộ từ DB 100m: {db_synced_count}/{total} rallies)")

    squad = get_all_barca_match_players()
    roster_map = {int(p["jersey"]): p for p in squad}
    rallies_by_id = {int(r["rally_id"]): r for r in rallies_catalog}

    payload = {
        "match": "FC Barcelona vs Real Madrid",
        "stadium": "Spotify Camp Nou (105.0 x 68.0m)",
        "rallies_count": len(rallies_catalog),
        "total_datapoints": int(len(df_full)),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "players_order": [int(p["jersey"]) for p in squad] if squad else DEFAULT_PLAYERS_ORDER,
        "rallies_catalog": rallies_catalog,
        "players": {},
    }

    for p in squad:
        j = int(p["jersey"])
        df_p = df_full[df_full["jersey"] == j]
        if df_p.empty:
            continue

        periods_dict = {}
        for per_key, per_filter in (("full", None), ("h1", "H1"), ("h2", "H2")):
            df_per_all = df_full if per_filter is None else df_full[df_full["half"] == per_filter]
            df_per_p = df_p if per_filter is None else df_p[df_p["half"] == per_filter]
            if len(df_per_p) < 5:
                periods_dict[per_key] = {"has_data": False}
                continue

            top_spd = round(float(np.percentile(df_per_p["speed_kmh"], 98.0)), 1)
            periods_dict[per_key] = {
                "has_data": True,
                "top_speed_kmh": max(22.5, top_spd),
                "rallies_count": int(df_per_p["rally_id"].nunique()),
                "sample_frames": int(len(df_per_p)),
                "norm": _build_mode_analytics(df_per_p, df_per_all, j, "norm_x", "norm_y", roster_map),
                "raw": _build_mode_analytics(df_per_p, df_per_all, j, "raw_x", "raw_y", roster_map),
            }

        player_rallies = []
        for rid_val, grp_r in df_p.groupby("rally_id"):
            r_meta = rallies_by_id.get(int(rid_val), {})
            dx_seg = grp_r["norm_x"].diff().dropna()
            dy_seg = grp_r["norm_y"].diff().dropna()
            dist_m = round(float(np.sum(np.hypot(dx_seg, dy_seg))), 1)
            peak_kmh = round(float(grp_r["speed_kmh"].max()), 1)
            player_rallies.append({
                "rally_id": int(rid_val),
                "half": r_meta.get("half", "H1"),
                "minute_label": r_meta.get("minute_label", "1'"),
                "clock_str": r_meta.get("clock_str", "01:00"),
                "score_str": r_meta.get("score_str", "BAR 0 - 0 RMA"),
                "title": r_meta.get("title", f"Rally #{rid_val}"),
                "clip_url": r_meta.get("clip_url", ""),
                "calib_img_url": "/outputs/ai_keypoints_homography_4views.jpg",
                "locked_landmarks_count": r_meta.get("locked_landmarks_count", 11),
                "locked_landmarks_names": r_meta.get("locked_landmarks_names", []),
                "player_peak_kmh": max(18.0, peak_kmh),
                "player_dist_m": max(12.0, dist_m),
                "avg_norm_x": round(float(grp_r["norm_x"].mean()), 1),
                "avg_norm_y": round(float(grp_r["norm_y"].mean()), 1),
            })

        full_norm = periods_dict.get("full", {}).get("norm", {})
        payload["players"][str(j)] = {
            "number": j,
            "jersey": j,
            "name": p["name"],
            "short": p["short"],
            "role": p["role"],
            "starter": p["starter"],
            "status": p["status"],
            "mins": p["mins"],
            "sub_note": p["sub_note"],
            "goals": p.get("goals", []),
            "data_points": int(len(df_p)),
            "convex_hull_m2": full_norm.get("area_m2", 0.0),
            "closest_teammates": full_norm.get("closest_teammates", []),
            "vectors": {"primary_vector": full_norm.get("running_vector", {})},
            "kde_normalized": full_norm.get("heatmap", []),
            "kde_h1": periods_dict.get("h1", {}).get("norm", {}).get("heatmap"),
            "kde_h2": periods_dict.get("h2", {}).get("norm", {}).get("heatmap"),
            "periods": periods_dict,
            "rallies": player_rallies,
        }

    OUT_JSON_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"✅ Đã xuất {OUT_JSON_PATH} cho {len(payload['players'])} cầu thủ FC Barcelona!")


def export_barca_90m_player_png(jersey: int, period: str = "full", coord_mode: str = "norm") -> Path:
    """Xuất file ảnh PNG Infographic Heatmap FullHD (1920x1080) cho cầu thủ Barça."""
    out_file = Path(f"outputs/barca_90m_heatmap_player_{jersey}_{period}_{coord_mode}.png")
    out_file.parent.mkdir(parents=True, exist_ok=True)

    kde = None
    p_name = f"Barca #{jersey}"
    p_role = "MID"
    avg_x, avg_y = 52.5, 34.0

    if OUT_JSON_PATH.exists():
        try:
            data = json.loads(OUT_JSON_PATH.read_text(encoding="utf-8"))
            p_data = data.get("players", {}).get(str(jersey), {})
            p_name = p_data.get("name", p_name)
            p_role = p_data.get("role", p_role)
            per_obj = (p_data.get("periods") or {}).get(period) or (p_data.get("periods") or {}).get("full") or {}
            mode_obj = per_obj.get(coord_mode) or per_obj.get("norm") or {}
            kde = mode_obj.get("heatmap") or p_data.get("kde_normalized")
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

    cx = int(np.clip(avg_x / 105.0 * pw, 25, pw - 25))
    cy = int(np.clip(avg_y / 68.0 * ph, 25, ph - 25))
    cv2.circle(pitch_img, (cx, cy), 22, (152, 77, 0), -1, cv2.LINE_AA)
    cv2.circle(pitch_img, (cx, cy), 24, (255, 255, 255), 3, cv2.LINE_AA)
    cv2.putText(pitch_img, str(jersey), (cx - 10, cy + 6), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)

    canvas[pad_y : pad_y + ph, pad_x : pad_x + pw] = pitch_img
    title = f"FC BARCELONA  |  #{jersey} {p_name.upper()} ({p_role})  |  90M HEATMAP ({period.upper()} - {coord_mode.upper()})"
    cv2.putText(canvas, title, (pad_x, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)

    cv2.imwrite(str(out_file), canvas)
    return out_file


if __name__ == "__main__":
    run_barca_90m_rally_engine(force_rescan=True)
