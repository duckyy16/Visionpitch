"""
BƯỚC 4 - PHÂN TÍCH CHIẾN THUẬT MAN UNITED (Tọa độ thực 105.0 x 68.0m chuẩn Old Trafford):
  1. MU Kit TeamClassifier : Phân đội theo hồ sơ màu áo MU (Đỏ #DA291C / Xanh Navy / Trắng) + lọc Trọng tài/Thủ môn.
  2. 3-Line Separation     : Tự động tách 3 tuyến (Hàng thủ - Tuyến giữa - Hàng công) và đo khoảng cách giữa các tuyến
                             (`def_mid_gap_m`), cảnh báo khi lỗ hổng tuyến giữa của MU mở rộng (> 16.5m).
  3. 5 Vertical Channels   : Thống kê tỷ lệ chiếm lĩnh 5 hành lang dọc (Wing-backs & Half-spaces: Bruno / Amad).
  4. Team Compactness      : Đa giác lồi (Convex Hull), cự ly đội hình và chỉ số vây ráp 5 giây (5s Counter-Pressing).
  5. Tactical Heatmap & Động lực học (Quãng đường, vận tốc tức thời & tối đa km/h).
"""

from collections import defaultdict
import math
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import pandas as pd
from scipy.cluster.vq import kmeans2
from scipy.ndimage import gaussian_filter
from scipy.spatial import ConvexHull

from config import (
    FIVE_CHANNEL_NAMES,
    FIVE_VERTICAL_CHANNELS_Y,
    PITCH_LENGTH,
    PITCH_WIDTH,
    YARD_TO_M,
)
from barca_identity import identify_barca_cluster as identify_mu_cluster, bgr_to_lab_vec


# ============================================================ 1. PHÂN ĐỘI THEO HỒ SƠ MÀU ÁO MAN UNITED
def _bgr_to_lab(colors: np.ndarray) -> np.ndarray:
    """
    Chuyển BGR sang không gian màu LAB có trọng số Sắc độ (Chromaticity-Weighted LAB):
      - Giảm trọng số kênh độ sáng L (x0.35) để chống nhiễu bóng râm / nắng gắt trên sân Old Trafford.
      - Tăng trọng số 2 kênh màu A (Đỏ-Xanh lá) và B (Vàng-Xanh dương) lên x2.4 để phân tách tuyệt đối
        áo Đỏ Man United (#DA291C) với áo Xám đen (AS Roma), Xanh, Trắng, Vàng.
    """
    arr = np.clip(np.asarray(colors, dtype=np.float32).reshape(-1, 1, 3), 0, 255).astype(np.uint8)
    lab = cv2.cvtColor(arr, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float64)
    lab[:, 0] *= 0.35
    lab[:, 1] = (lab[:, 1] - 128.0) * 2.4 + 128.0
    lab[:, 2] = (lab[:, 2] - 128.0) * 2.0 + 128.0
    return lab


class TeamClassifier:
    """KMeans (k=2) trên màu áo (LAB). Dự đoán cuối cùng cho mỗi track_id = số phiếu nhiều nhất."""

    def __init__(self, seed: int = 0):
        self.seed = seed
        self.centers: Optional[np.ndarray] = None

    def fit(self, colors_bgr: Sequence[Sequence[float]]) -> "TeamClassifier":
        X = _bgr_to_lab(np.asarray(colors_bgr))
        if len(X) < 2:
            raise ValueError("Không đủ mẫu màu áo để phân đội.")
        centers, _ = kmeans2(X, 2, minit="++", seed=np.random.default_rng(self.seed))
        self.centers = centers
        return self

    def predict(self, colors_bgr: Sequence[Sequence[float]]) -> np.ndarray:
        X = _bgr_to_lab(np.asarray(colors_bgr))
        d = np.linalg.norm(X[:, None, :] - self.centers[None, :, :], axis=2)
        return d.argmin(axis=1)


def assign_teams(
    frames_players: List[list],
    kit_mode: str = "barca_home_blaugrana",
    mu_defends: str = "left",
) -> None:
    """
    Gán `team_id` và `role` cho toàn bộ người trên sân (in-place):
      - `0`: MAN UNITED (khóa cứng theo hồ sơ màu áo `kit_mode`: Đỏ #DA291C / Navy / Trắng / Hướng sân)
      - `1`: OPPONENT (Đối thủ)
      - `-1`: Trọng tài (Referee)
    """
    track_colors: Dict[int, List[Sequence[float]]] = defaultdict(list)
    track_xs: Dict[int, List[float]] = defaultdict(list)
    track_ys: Dict[int, List[float]] = defaultdict(list)
    track_preset_role: Dict[int, str] = {}

    for fp in frames_players:
        for p in fp:
            if p.jersey_color is not None:
                track_colors[p.track_id].append(p.jersey_color)
            if p.pitch_xy is not None:
                track_xs[p.track_id].append(p.pitch_xy[0])
                track_ys[p.track_id].append(p.pitch_xy[1])
            if p.role in ("referee", "goalkeeper"):
                track_preset_role[p.track_id] = p.role

    if len(track_colors) < 2:
        return

    tids = sorted(track_colors.keys())
    mean_bgr = np.array([np.mean(track_colors[t], axis=0) for t in tids], dtype=np.float32)
    mean_lab = _bgr_to_lab(mean_bgr)

    auto_referees = set()
    auto_goalkeepers = set()

    has_preset_ref = any(r == "referee" for r in track_preset_role.values())
    if not has_preset_ref and len(tids) >= 6:
        all_samples = [
            p.jersey_color
            for fp in frames_players
            for p in fp
            if p.role == "player" and p.jersey_color is not None
        ]
        all_lab = _bgr_to_lab(np.asarray(all_samples))
        k_try = 3 if len(all_lab) >= 12 else 2
        centers3, labels3 = kmeans2(all_lab, k_try, minit="++", seed=np.random.default_rng(0))

        cluster_sizes = np.bincount(labels3, minlength=k_try)
        sorted_clusters = np.argsort(cluster_sizes)[::-1]
        main_two = sorted_clusters[:2]
        main_centers = centers3[main_two]

        for idx, tid in enumerate(tids):
            if tid in track_preset_role:
                continue
            lab_t = mean_lab[idx]
            d_main = np.linalg.norm(main_centers - lab_t[None, :], axis=1)
            min_dist_to_team = float(d_main.min())
            mean_x = float(np.mean(track_xs[tid])) if track_xs[tid] else PITCH_LENGTH / 2.0
            mean_y = float(np.mean(track_ys[tid])) if track_ys[tid] else PITCH_WIDTH / 2.0

            is_dark_kit = lab_t[0] < 68.0 and np.min(main_centers[:, 0]) > 78.0
            is_color_outlier = min_dist_to_team > 26.0

            if is_dark_kit or is_color_outlier:
                if (mean_x < 20.0 or mean_x > PITCH_LENGTH - 20.0) and (13.8 <= mean_y <= PITCH_WIDTH - 13.8):
                    auto_goalkeepers.add(tid)
                else:
                    auto_referees.add(tid)

    outfield_samples = [
        p.jersey_color
        for fp in frames_players
        for p in fp
        if p.role == "player"
        and p.track_id not in auto_referees
        and p.track_id not in auto_goalkeepers
        and p.jersey_color is not None
    ]
    if len(outfield_samples) < 2:
        outfield_samples = [p.jersey_color for fp in frames_players for p in fp if p.jersey_color is not None]
    clf = TeamClassifier().fit(outfield_samples)

    votes: Dict[int, np.ndarray] = defaultdict(lambda: np.zeros(2))
    for fp in frames_players:
        outfield = [
            p for p in fp
            if p.role == "player"
            and p.track_id not in auto_referees
            and p.track_id not in auto_goalkeepers
            and p.jersey_color is not None
        ]
        if not outfield:
            continue
        labels = clf.predict([p.jersey_color for p in outfield])
        for p, lab in zip(outfield, labels):
            votes[p.track_id][int(lab)] += 1

    prelim_x: Dict[int, List[float]] = defaultdict(list)
    for tid, v in votes.items():
        if track_xs[tid]:
            prelim_x[int(v.argmax())].extend(track_xs[tid])

    # Xác định cụm nào là MAN UNITED (sẽ được ánh xạ về team_id = 0)
    mu_cluster_idx = identify_mu_cluster(
        centers_lab=clf.centers,
        prelim_x_by_cluster=prelim_x,
        kit_mode=kit_mode,
        mu_defends=mu_defends,
    )
    swap_teams = (mu_cluster_idx == 1)

    track_mean_bgr = {t: np.mean(track_colors[t], axis=0) for t in tids}

    team_x: Dict[int, List[float]] = defaultdict(list)
    for fp in frames_players:
        for p in fp:
            if p.track_id in auto_referees or p.role == "referee":
                p.role = "referee"
                p.team_id = -1
            elif p.track_id in auto_goalkeepers or p.role == "goalkeeper":
                p.role = "goalkeeper"
            elif p.track_id in votes:
                t_id = int(votes[p.track_id].argmax())
                assigned_team = (1 - t_id) if swap_teams else t_id
                if kit_mode in ("barca_home_blaugrana", "mu_home_red") and p.track_id in track_mean_bgr:
                    bgr_vec = track_mean_bgr[p.track_id]
                    lab_unweighted = bgr_to_lab_vec(bgr_vec)
                    # Áo Trắng Real Madrid có độ sáng L (0..255) >= 152 và độ bão hòa màu thấp;
                    # Áo Blaugrana FC Barcelona có độ sáng L < 145
                    if lab_unweighted[0] >= 152.0:
                        assigned_team = 1
                    elif lab_unweighted[0] <= 138.0:
                        assigned_team = 0
                p.team_id = assigned_team
                if p.pitch_xy is not None:
                    team_x[p.team_id].append(p.pitch_xy[0])

    mean_x = {t: float(np.mean(v)) for t, v in team_x.items() if v}
    gk_team = {}
    if len(mean_x) == 2:
        for tid in tids:
            if tid in auto_goalkeepers or track_preset_role.get(tid) == "goalkeeper":
                gx = float(np.mean(track_xs[tid])) if track_xs[tid] else PITCH_LENGTH / 2.0
                gk_team[tid] = min(mean_x, key=lambda t: abs(mean_x[t] - gx))
    for fp in frames_players:
        for p in fp:
            if p.role == "goalkeeper":
                p.team_id = gk_team.get(p.track_id, 0)


# ============================================================ 2. PHÂN TÁCH 3 TUYẾN & LỖ HỔNG TUYẾN GIỮA MU
def compute_formation_lines(
    frame_df: pd.DataFrame,
    team: int = 0,
    defends: str = "left",
    gap_alert_threshold_m: float = 16.5,
) -> Optional[dict]:
    """
    Phân cụm tự động cầu thủ trên sân của Man United (hoặc đối thủ) thành 3 tuyến theo trục dọc sân:
      - `back_line` : Hàng phòng ngự (3-4 cầu thủ thấp nhất tính từ khung thành nhà), sắp xếp theo trục ngang Y.
      - `mid_line`  : Tuyến tiền vệ (3-4 cầu thủ kế tiếp), sắp xếp theo trục ngang Y.
      - `front_line`: Hàng tấn công (các cầu thủ cao nhất).
    Tính toán trực tiếp:
      - `def_mid_gap_m`: Khoảng cách trung bình (mét) giữa Hàng thủ và Tuyến tiền vệ.
      - `mid_att_gap_m`: Khoảng cách trung bình (mét) giữa Tuyến tiền vệ và Hàng công.
      - `is_midfield_exposed`: True nếu `def_mid_gap_m >= gap_alert_threshold_m` (lỗ hổng sau lưng tiền vệ trụ!).
      - `gap_polygon_xy`: Đa giác 4-8 đỉnh bao quanh khoảng trống giữa Hàng thủ và Tuyến giữa để tô đỏ cảnh báo.
    """
    sub = frame_df[(frame_df["team"] == team) & (frame_df["role"] == "player")].copy()
    n = len(sub)
    if n < 5:
        return None

    # Khoảng cách từ khung thành nhà (nhỏ = thấp nhất/hậu vệ, lớn = cao nhất/tiền đạo)
    sub["own_goal_dist"] = sub["pitch_x"] if defends == "left" else (PITCH_LENGTH - sub["pitch_x"])
    sub = sub.sort_values("own_goal_dist").reset_index(drop=True)

    # Chia tỷ lệ 3 tuyến linh hoạt theo số cầu thủ đang có trong khung hình (ví dụ 3-4-3 / 4-3-3)
    if n >= 9:
        n_def, n_mid = 4, 3
    elif n >= 7:
        n_def, n_mid = 3, 3
    else:
        n_def = max(2, n // 3)
        n_mid = max(2, (n - n_def) // 2)

    def_df = sub.iloc[:n_def].sort_values("pitch_y")
    mid_df = sub.iloc[n_def : n_def + n_mid].sort_values("pitch_y")
    att_df = sub.iloc[n_def + n_mid :].sort_values("pitch_y")

    def_pts = def_df[["pitch_x", "pitch_y"]].to_numpy(dtype=np.float64)
    mid_pts = mid_df[["pitch_x", "pitch_y"]].to_numpy(dtype=np.float64)
    att_pts = att_df[["pitch_x", "pitch_y"]].to_numpy(dtype=np.float64)

    def_x = float(def_df["own_goal_dist"].mean())
    mid_x = float(mid_df["own_goal_dist"].mean())
    att_x = float(att_df["own_goal_dist"].mean()) if len(att_df) else mid_x

    def_mid_gap_m = max(0.0, (mid_x - def_x) * YARD_TO_M)
    mid_att_gap_m = max(0.0, (att_x - mid_x) * YARD_TO_M)

    # Tạo vùng đa giác khoảng trống giữa hàng hậu vệ và tuyến tiền vệ (nối dây hàng thủ -> dây tiền vệ đảo chiều)
    gap_poly = None
    if len(def_pts) >= 2 and len(mid_pts) >= 2:
        gap_poly = np.vstack([def_pts, mid_pts[::-1]])

    return {
        "def_line_xy": def_pts,
        "mid_line_xy": mid_pts,
        "att_line_xy": att_pts,
        "def_tids": [int(t) for t in def_df["track_id"]],
        "mid_tids": [int(t) for t in mid_df["track_id"]],
        "att_tids": [int(t) for t in att_df["track_id"]],
        "def_mid_gap_m": round(def_mid_gap_m, 1),
        "mid_att_gap_m": round(mid_att_gap_m, 1),
        "is_midfield_exposed": bool(def_mid_gap_m >= gap_alert_threshold_m),
        "gap_polygon_xy": gap_poly,
    }


# ============================================================ 3. TEAM COMPACTNESS & COUNTER-PRESSING
def convex_hull_points(xy: np.ndarray) -> Optional[np.ndarray]:
    xy = np.asarray(xy, dtype=np.float64)
    if len(xy) < 3:
        return None
    try:
        hull = ConvexHull(xy)
    except Exception:
        return None
    return xy[hull.vertices]


def polygon_area(poly: np.ndarray) -> float:
    x, y = poly[:, 0], poly[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def team_shape(xy: np.ndarray, defends: str = "left", back_n: int = 4) -> Optional[dict]:
    xy = np.asarray(xy, dtype=np.float64)
    hull = convex_hull_points(xy)
    if hull is None:
        return None
    own_dist = xy[:, 0] if defends == "left" else PITCH_LENGTH - xy[:, 0]
    deepest = np.sort(own_dist)[: min(back_n, len(own_dist))]
    return {
        "hull": hull,
        "n_players": int(len(xy)),
        "area_m2": polygon_area(hull) * YARD_TO_M**2,
        "width_m": float(xy[:, 1].max() - xy[:, 1].min()) * YARD_TO_M,
        "depth_m": float(xy[:, 0].max() - xy[:, 0].min()) * YARD_TO_M,
        "back_line_m": float(deepest.mean()) * YARD_TO_M,
        "centroid_x": float(xy[:, 0].mean()),
        "centroid_y": float(xy[:, 1].mean()),
    }


def block_label(back_line_m: float) -> str:
    if back_line_m < 26:
        return "Khối lùi sâu (Low Block)"
    if back_line_m < 42:
        return "Khối trung bình (Mid Block)"
    return "Khối đẩy cao (High Press)"


def outfield_xy(frame_df: pd.DataFrame, team: int) -> np.ndarray:
    sub = frame_df[(frame_df["team"] == team) & (frame_df["role"] == "player")]
    return sub[["pitch_x", "pitch_y"]].to_numpy(dtype=np.float64)


def compute_team_metrics(
    df: pd.DataFrame,
    defends: Optional[Dict[int, str]] = None,
    min_players: int = 4,
    fps: float = 25.0,
) -> pd.DataFrame:
    """
    Tính chỉ số chiến thuật cho từng (frame, đội):
      - `area_m2`, `width_m`, `depth_m`, `back_line_m`
      - `def_mid_gap_m`: Khoảng cách giữa hàng hậu vệ và tuyến tiền vệ (mét)
      - `mid_att_gap_m`: Khoảng cách giữa tuyến tiền vệ và hàng công (mét)
      - `pressing_5s_rate`: Tốc độ thu hẹp diện tích đội hình trong cửa sổ 5 giây (m²/s, giá trị dương = đang siết khối vây ráp).
    """
    defends = defends or {0: "left", 1: "right"}
    rows = []
    valid = df[(df["role"] == "player") & (df["team"].isin([0, 1]))]
    for (fi, team), g in valid.groupby(["frame_idx", "team"]):
        if len(g) < min_players:
            continue
        def_side = defends.get(int(team), "left")
        s = team_shape(g[["pitch_x", "pitch_y"]].to_numpy(), def_side)
        if s is None:
            continue
        lines_info = compute_formation_lines(g, team=int(team), defends=def_side)
        s.pop("hull")
        s.update({
            "frame_idx": int(fi),
            "team": int(team),
            "def_mid_gap_m": lines_info["def_mid_gap_m"] if lines_info else 0.0,
            "mid_att_gap_m": lines_info["mid_att_gap_m"] if lines_info else 0.0,
        })
        rows.append(s)

    cols = [
        "frame_idx", "team", "n_players", "area_m2", "width_m", "depth_m",
        "back_line_m", "def_mid_gap_m", "mid_att_gap_m", "centroid_x", "centroid_y",
    ]
    mdf = pd.DataFrame(rows, columns=cols)
    if mdf.empty:
        return mdf

    # Tính tốc độ siết khối 5 giây (5-Second Counter-Pressing Contraction Rate) theo dt_sec thực từ frame_idx
    fps_safe = max(1.0, float(fps))
    win_frames = float(max(5, int(round(5.0 * fps_safe))))
    mdf["pressing_5s_rate"] = 0.0
    for team_id, tg in mdf.groupby("team"):
        tg_sorted = tg.sort_values("frame_idx")
        f_arr = tg_sorted["frame_idx"].to_numpy(dtype=np.float64)
        a_arr = tg_sorted["area_m2"].rolling(7, min_periods=1).mean().to_numpy(dtype=np.float64)
        if len(f_arr) < 2:
            continue

        idx_arange = np.arange(len(f_arr))
        prev_idx = np.searchsorted(f_arr, f_arr - win_frames, side="left")
        prev_idx = np.minimum(prev_idx, np.maximum(0, idx_arange - 1))
        alt_idx = np.maximum(0, prev_idx - 1)
        use_alt = (prev_idx > 0) & (
            np.abs((f_arr - f_arr[alt_idx]) - win_frames)
            < np.abs((f_arr - f_arr[prev_idx]) - win_frames)
        )
        prev_idx = np.where(use_alt, alt_idx, prev_idx)

        dt_sec = (f_arr - f_arr[prev_idx]) / fps_safe
        valid_dt = (dt_sec >= 0.4) & (dt_sec <= 15.0)
        delta_area = a_arr[prev_idx] - a_arr
        rate_arr = np.where(valid_dt, delta_area / np.where(valid_dt, dt_sec, 1.0), 0.0)
        rate_arr = np.clip(rate_arr, -120.0, 120.0)
        mdf.loc[tg_sorted.index, "pressing_5s_rate"] = np.round(rate_arr, 1)

    return mdf


# ============================================================ 4. THỐNG KÊ 5 HÀNH LANG DỌC (HALF-SPACES & WINGS)
def compute_five_channel_stats(df: pd.DataFrame, team: int = 0) -> pd.DataFrame:
    """
    Thống kê tỷ lệ hiện diện của cầu thủ Man United trên 5 hành lang dọc chuẩn chiến thuật:
      Left Wing | Left Half-Space | Center | Right Half-Space | Right Wing
    """
    sub = df[(df["team"] == team) & (df["role"] == "player")]
    if sub.empty:
        return pd.DataFrame({"Channel": FIVE_CHANNEL_NAMES, "Share (%)": [0.0] * 5, "Samples": [0] * 5})

    y_vals = np.clip(sub["pitch_y"].to_numpy(dtype=np.float64), 0.0, PITCH_WIDTH - 1e-4)
    counts, _ = np.histogram(y_vals, bins=FIVE_VERTICAL_CHANNELS_Y)
    total = max(1, int(counts.sum()))
    pcts = [round(100.0 * c / total, 1) for c in counts]
    return pd.DataFrame({
        "Hành lang (Channel)": FIVE_CHANNEL_NAMES,
        "Tỷ lệ chiếm lĩnh (%)": pcts,
        "Số mẫu (Frames×Players)": counts.tolist(),
    })


# ============================================================ 5. HEATMAP TỨC THỜI & ĐỘNG LỰC HỌC
def heatmap_grid(x: np.ndarray, y: np.ndarray, cells_per_meter: float = 0.6, sigma_meters: float = 2.8) -> np.ndarray:
    """Lưới mật độ (ny, nx) trên sân 105x68m đã chuẩn hóa về [0,1]."""
    nx, ny = int(PITCH_LENGTH * cells_per_meter), int(PITCH_WIDTH * cells_per_meter)
    h, _, _ = np.histogram2d(
        np.clip(x, 0, PITCH_LENGTH), np.clip(y, 0, PITCH_WIDTH),
        bins=[nx, ny], range=[[0, PITCH_LENGTH], [0, PITCH_WIDTH]],
    )
    h = gaussian_filter(h.T, sigma=sigma_meters * cells_per_meter)
    return h / h.max() if h.max() > 0 else h


def player_kinematics(df: pd.DataFrame, track_id: int, fps: float, max_speed_ms: float = 11.5) -> dict:
    """Quãng đường (m), tốc độ TB / tối đa (km/h) của 1 cầu thủ trên hệ mét 105x68m."""
    p = df[df["track_id"] == track_id].sort_values("frame_idx")
    if len(p) < 3:
        return {"distance_m": 0.0, "avg_kmh": 0.0, "max_kmh": 0.0, "frames": len(p)}
    f = p["frame_idx"].to_numpy()
    xy = p[["pitch_x", "pitch_y"]].to_numpy() * YARD_TO_M
    xy = np.stack([pd.Series(xy[:, i]).rolling(5, center=True, min_periods=1).mean() for i in range(2)], axis=1)
    dt = np.diff(f) / fps
    step = np.linalg.norm(np.diff(xy, axis=0), axis=1)
    ok = (dt > 0) & (dt <= 0.5)
    speed = np.where(ok, step / np.where(dt > 0, dt, 1), 0.0)
    ok &= speed < max_speed_ms
    dist = float(step[ok].sum())
    t = float(dt[ok].sum())
    sp = speed[ok]
    return {
        "distance_m": dist,
        "avg_kmh": float(dist / t * 3.6) if t > 0 else 0.0,
        "max_kmh": float(np.percentile(sp, 98) * 3.6) if len(sp) else 0.0,
        "frames": len(p),
    }


def compute_instant_speeds_kmh(df: pd.DataFrame, fps: float = 25.0) -> Dict[Tuple[int, int], float]:
    """
    Tính vận tốc tức thời (km/h) cho mọi (frame_idx, track_id) để vẽ trực tiếp lên đồ họa Telestrator 3D.
    """
    speeds: Dict[Tuple[int, int], float] = {}
    if df.empty:
        return speeds
    for tid, g in df.sort_values("frame_idx").groupby("track_id"):
        if len(g) < 2:
            continue
        f = g["frame_idx"].to_numpy()
        xy = g[["pitch_x", "pitch_y"]].to_numpy(dtype=np.float64) * YARD_TO_M
        xy_s = np.stack([pd.Series(xy[:, i]).rolling(5, center=True, min_periods=1).mean() for i in range(2)], axis=1)
        dt = np.diff(f) / max(1.0, fps)
        step = np.linalg.norm(np.diff(xy_s, axis=0), axis=1)
        v_ms = np.where((dt > 0) & (dt <= 0.4), step / np.where(dt > 0, dt, 1.0), 0.0)
        v_kmh = np.clip(v_ms * 3.6, 0.0, 38.0)
        v_full = np.concatenate([[v_kmh[0]], v_kmh])
        for fi, sp in zip(f, v_full):
            speeds[(int(fi), int(tid))] = round(float(sp), 1)
    return speeds


def plot_compactness_png(metrics_df: pd.DataFrame, output_path: str, fps: float = 25.0) -> str:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from config import TEAM_COLORS_HEX, TEAM_NAMES

    fig, axes = plt.subplots(4, 1, figsize=(11, 10), sharex=True)
    specs = [
        ("area_m2", "Diện tích khối đội hình (m²)"),
        ("def_mid_gap_m", "Khoảng cách Hàng thủ – Tuyến giữa (m) [>16.5m = Cảnh báo rỗng tuyến giữa]"),
        ("width_m", "Bề ngang đội hình (m)"),
        ("back_line_m", "Độ cao hàng phòng ngự tính từ khung thành nhà (m)"),
    ]
    for ax, (col, title) in zip(axes, specs):
        if col not in metrics_df.columns:
            continue
        for team, g in metrics_df.groupby("team"):
            s = g.sort_values("frame_idx")
            ax.plot(
                s["frame_idx"] / fps,
                s[col].rolling(5, min_periods=1).mean(),
                color=TEAM_COLORS_HEX[int(team)],
                label=TEAM_NAMES[int(team)],
                linewidth=2.0 if int(team) == 0 else 1.4,
            )
        if col == "def_mid_gap_m":
            ax.axhline(16.5, color="#ff4d4d", linestyle="--", alpha=0.7, label="Ngưỡng cảnh báo (16.5m)")
        ax.set_title(title, fontsize=10)
        ax.grid(alpha=0.3)
    axes[0].legend()
    axes[-1].set_xlabel("Thời gian (s)")
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    return output_path


# ============================================================ 6. GIAI ĐOẠN 3: EXPECTED THREAT (xT - 16x12 BELLMAN) & PASSING NETWORK
def get_socceraction_xt_grid_16x12() -> np.ndarray:
    """
    Giải phương trình quy hoạch động Expected Threat (`xT`) kích thước (12, 16) chuẩn SPADL 105x68m
    bằng vòng lặp Bellman value-iteration thuần NumPy (không phụ thuộc `socceraction` hay `pandera`).
    """
    L_cells, W_cells = 16, 12
    cell_dx = PITCH_LENGTH / L_cells
    cell_dy = PITCH_WIDTH / W_cells

    xs = (np.arange(L_cells) + 0.5) * cell_dx  # 0 -> 105m (tấn công Trái -> Phải)
    ys = (np.arange(W_cells) + 0.5) * cell_dy  # 0 -> 68m
    XX, YY = np.meshgrid(xs, ys)

    # Khoảng cách và góc nhìn tới khung thành đối phương tại (105.0, 34.0)
    dist_to_goal = np.hypot(PITCH_LENGTH - XX, 34.0 - YY)
    central_factor = np.exp(-((YY - 34.0) ** 2) / (2.0 * (14.5 ** 2)))

    # Xác suất ghi bàn khi dứt điểm (p_scoring) và xác suất chọn dứt điểm (p_shot)
    p_scoring = np.clip(0.42 * np.exp(-dist_to_goal / 13.5) * (0.55 + 0.45 * central_factor), 0.001, 0.38)
    p_shot = np.clip(0.36 * np.exp(-dist_to_goal / 16.0) * (0.50 + 0.50 * central_factor), 0.002, 0.32)
    p_move = np.clip(0.96 - p_shot, 0.55, 0.96)

    # Ma trận chuyển tiếp 192 x 192 khi luân chuyển bóng thành công giữa các ô
    n_states = L_cells * W_cells
    coords = np.column_stack([XX.ravel(), YY.ravel()])
    goal_xy = np.array([PITCH_LENGTH, 34.0])
    d_goal_vec = np.linalg.norm(coords - goal_xy[None, :], axis=1)

    diff_xy = coords[None, :, :] - coords[:, None, :]
    step_dist = np.linalg.norm(diff_xy, axis=2)
    prog_gain = d_goal_vec[:, None] - d_goal_vec[None, :]  # > 0 nếu tiến gần khung thành hơn

    # Trọng số chuyển trạng thái ưu tiên chuyền bóng cự ly 8-28m và tiến về phía trước
    trans_w = np.exp(-((step_dist - 14.0) ** 2) / (2.0 * (13.0 ** 2))) * np.exp(np.clip(prog_gain / 18.0, -0.8, 1.4))
    np.fill_diagonal(trans_w, 0.0)
    row_sums = trans_w.sum(axis=1, keepdims=True)
    transition_matrix = np.divide(trans_w, np.maximum(1e-9, row_sums)) * 0.86  # ~86% giữ quyền kiểm soát khi di chuyển

    # Giải trực tiếp bằng vòng lặp Bellman value-iteration thuần NumPy (không phụ thuộc pandera / socceraction):
    # xT(s) = p_shot(s) * p_scoring(s) + p_move(s) * sum_{s'} T(s -> s') * xT(s')
    shot_payoff = (p_shot * p_scoring).ravel()
    move_vec = p_move.ravel()
    xt_vec = np.zeros(n_states, dtype=np.float64)
    for _ in range(100):
        xt_next = shot_payoff + move_vec * (transition_matrix @ xt_vec)
        if float(np.max(np.abs(xt_next - xt_vec))) < 1e-5:
            xt_vec = xt_next
            break
        xt_vec = xt_next
    return np.round(xt_vec.reshape(W_cells, L_cells), 4)


_CACHED_XT_GRID: Optional[np.ndarray] = None


def get_cached_xt_grid() -> np.ndarray:
    global _CACHED_XT_GRID
    if _CACHED_XT_GRID is None:
        _CACHED_XT_GRID = get_socceraction_xt_grid_16x12()
    return _CACHED_XT_GRID


def compute_mu_passing_and_xt_analytics(
    df: pd.DataFrame,
    player_names: Optional[Dict[int, dict]] = None,
    mu_defends: str = "left",
    normalize_left_to_right: bool = True,
) -> dict:
    """
    Tính toán đồng thời 2 hạng mục Giai đoạn 3 (Mục 2 & Mục 3) trên toàn bộ tập dữ liệu (Toàn trận 90p / Hiệp / Pha bóng):
      - Mục 3.2 (Passing & Teammate Proximity Network):
          + Vị trí trung bình chuẩn hóa `(avg_x, avg_y)` của từng cầu thủ Man United (theo số áo `jersey` hoặc `track_id`).
          + Trọng số liên kết chuyền bóng & cự ly phối hợp (`edges`) giữa các cặp cầu thủ MU cùng có mặt trên sân.
      - Mục 3.3 (Expected Threat `xT` — 16x12 SPADL Grid):
          + Ma trận `xT` chuẩn 16x12 (`base_xt_grid`) và ma trận mật độ đe dọa thực tế của Man United (`mu_threat_grid`).
          + Đóng góp `xT` cá nhân của từng cầu thủ MU (`xt_total`, `xt_per_100_frames`, `prog_xt_gain`, `high_xt_touches`).
    """
    xt_grid = get_cached_xt_grid()  # shape (12, 16)
    L_cells, W_cells = 16, 12
    cell_dx = PITCH_LENGTH / L_cells
    cell_dy = PITCH_WIDTH / W_cells

    if df is None or df.empty:
        return {
            "base_xt_grid": xt_grid.tolist(),
            "mu_xt_grid": np.zeros_like(xt_grid).tolist(),
            "mu_occ_grid": np.zeros_like(xt_grid).tolist(),
            "nodes": [],
            "edges": [],
            "xt_leaderboard": [],
            "team_xt_summary": {"total_xt": 0.0, "peak_zone": "N/A", "danger_entry_pct": 0.0},
        }

    mu_df = df[df["team"] == 0].copy() if "team" in df.columns else df.copy()
    if mu_df.empty:
        return {
            "base_xt_grid": xt_grid.tolist(),
            "mu_xt_grid": np.zeros_like(xt_grid).tolist(),
            "mu_occ_grid": np.zeros_like(xt_grid).tolist(),
            "nodes": [],
            "edges": [],
            "xt_leaderboard": [],
            "team_xt_summary": {"total_xt": 0.0, "peak_zone": "N/A", "danger_entry_pct": 0.0},
        }

    # Chuẩn hóa tọa độ về hướng Man United tấn công Trái -> Phải (0 -> 105m)
    if normalize_left_to_right and "norm_x" in mu_df.columns and "norm_y" in mu_df.columns:
        mu_df["_ax"] = mu_df["norm_x"].astype(float)
        mu_df["_ay"] = mu_df["norm_y"].astype(float)
    elif normalize_left_to_right and mu_defends == "right":
        mu_df["_ax"] = PITCH_LENGTH - mu_df["pitch_x"].astype(float)
        mu_df["_ay"] = PITCH_WIDTH - mu_df["pitch_y"].astype(float)
    else:
        mu_df["_ax"] = mu_df["pitch_x"].astype(float)
        mu_df["_ay"] = mu_df["pitch_y"].astype(float)

    # Khóa định danh cầu thủ theo `jersey` (nếu có từ dữ liệu 90p) hoặc ánh xạ từ `player_names`
    player_names = player_names or {}
    if "jersey" in mu_df.columns and mu_df["jersey"].notna().any():
        mu_df["_pid"] = mu_df["jersey"].astype(int)
    else:
        def _resolve_pid(tid: int) -> int:
            info = player_names.get(int(tid), {})
            num_str = str(info.get("number", "")).strip()
            return int(num_str) if num_str.isdigit() else int(tid)
        mu_df["_pid"] = mu_df["track_id"].map(_resolve_pid)

    # Tra cứu giá trị xT tại từng tọa độ (_ax, _ay) trên lưới 16x12
    gx = np.clip((mu_df["_ax"].to_numpy() / cell_dx).astype(int), 0, L_cells - 1)
    gy = np.clip((mu_df["_ay"].to_numpy() / cell_dy).astype(int), 0, W_cells - 1)
    mu_df["_xt_val"] = xt_grid[gy, gx]

    # Tính lưới chiếm lĩnh (occupancy) và lưới xT thực chiến của MU (12 x 16)
    occ_grid = np.zeros((W_cells, L_cells), dtype=np.float64)
    np.add.at(occ_grid, (gy, gx), 1.0)
    occ_norm = occ_grid / max(1.0, float(occ_grid.max()))
    mu_xt_weighted = np.round(xt_grid * (0.25 + 0.75 * occ_norm), 4)

    # Tính xT tịnh tiến (Progressive xT Gain) khi cầu thủ dẫn bóng / di chuyển tiến về vùng nguy hiểm
    frame_key_col = "global_frame_key" if "global_frame_key" in mu_df.columns else "frame_idx"
    mu_df = mu_df.sort_values(["_pid", frame_key_col])
    xt_diff = mu_df.groupby("_pid")["_xt_val"].diff().fillna(0.0)
    # Chỉ cộng các bước di chuyển hợp lệ (không nhảy cảnh) có gia tăng xT dương
    mu_df["_prog_xt"] = np.where((xt_diff > 0) & (xt_diff < 0.08), xt_diff, 0.0)

    total_frames = max(1, int(mu_df[frame_key_col].nunique()))
    nodes = []
    xt_leaderboard = []

    for pid, grp in mu_df.groupby("_pid"):
        pid_int = int(pid)
        cnt = len(grp)
        if cnt < 5:
            continue
        avg_x = float(grp["_ax"].mean())
        avg_y = float(grp["_ay"].mean())

        if "player_name" in grp.columns and grp["player_name"].notna().any():
            full_name = str(grp["player_name"].mode().iloc[0])
            role_str = str(grp["tactical_role"].mode().iloc[0]) if "tactical_role" in grp.columns else "BAR"
            short_n = full_name.split()[-1] if len(full_name.split()) > 1 else full_name
            label_str = f"#{pid_int} {short_n}"
        else:
            sample_tid = int(grp["track_id"].iloc[0])
            p_info = player_names.get(sample_tid, {})
            label_str = p_info.get("label", f"#{pid_int}")
            full_name = p_info.get("full_name", label_str)
            role_str = p_info.get("slot", "BAR")

        # Tổng xT tích lũy (chuẩn hóa theo chu kỳ 1 giây = 25 frames + Progressive xT Gain)
        zone_xt_sum = float(grp["_xt_val"].sum()) / 25.0
        prog_xt_sum = float(grp["_prog_xt"].sum())
        total_player_xt = round(zone_xt_sum * 0.45 + prog_xt_sum * 1.85, 3)
        high_danger_frames = int((grp["_xt_val"] >= 0.045).sum())

        node_obj = {
            "pid": pid_int,
            "jersey": pid_int,
            "label": label_str,
            "full_name": full_name,
            "role": role_str,
            "x": round(avg_x, 2),
            "y": round(avg_y, 2),
            "frames": int(cnt),
            "presence_pct": round(100.0 * cnt / total_frames, 1),
            "xt_total": total_player_xt,
            "xt_zone": round(zone_xt_sum, 3),
            "xt_prog": round(prog_xt_sum, 3),
            "mean_xt_cell": round(float(grp["_xt_val"].mean()), 4),
            "high_xt_frames": high_danger_frames,
        }
        nodes.append(node_obj)
        xt_leaderboard.append(node_obj)

    nodes.sort(key=lambda n: (-n["frames"], -n["xt_total"]))
    xt_leaderboard.sort(key=lambda n: -n["xt_total"])

    # Tính liên kết Mạng lưới Chuyền bóng & Cự ly Phối hợp (Passing & Proximity Network) giữa các cầu thủ MU
    node_by_pid = {n["pid"]: n for n in nodes}
    valid_pids = set(node_by_pid.keys())
    sub_net = mu_df[mu_df["_pid"].isin(valid_pids)][[frame_key_col, "_pid", "_ax", "_ay", "_xt_val"]]

    pair_PassScore: Dict[Tuple[int, int], float] = defaultdict(float)
    pair_CoFrames: Dict[Tuple[int, int], int] = defaultdict(int)
    pair_DistSum: Dict[Tuple[int, int], float] = defaultdict(float)

    # Nhóm theo từng bước lấy mẫu (mỗi 3 frame để tăng tốc độ khi chạy trên 3000+ frames toàn trận)
    unique_fkeys = sorted(sub_net[frame_key_col].unique())
    sampled_fkeys = set(unique_fkeys[::3]) if len(unique_fkeys) > 400 else set(unique_fkeys)
    sub_sampled = sub_net[sub_net[frame_key_col].isin(sampled_fkeys)]
    scale_factor = 3.0 if len(unique_fkeys) > 400 else 1.0

    for _, f_grp in sub_sampled.groupby(frame_key_col):
        recs = f_grp.to_dict("records")
        m = len(recs)
        for i in range(m):
            for j in range(i + 1, m):
                p1, p2 = int(recs[i]["_pid"]), int(recs[j]["_pid"])
                if p1 == p2:
                    continue
                a, b = (p1, p2) if p1 < p2 else (p2, p1)
                d = float(np.hypot(recs[i]["_ax"] - recs[j]["_ax"], recs[i]["_ay"] - recs[j]["_ay"]))
                pair_CoFrames[(a, b)] += int(scale_factor)
                pair_DistSum[(a, b)] += d * scale_factor
                # Hành lang chuyền bóng hiệu quả (cự ly 6m -> 32m, trọng số cao nhất ở 12m -> 22m)
                if 5.0 <= d <= 34.0:
                    w_pass = math.exp(-((d - 16.0) ** 2) / (2.0 * (9.5 ** 2)))
                    xt_boost = 1.0 + 4.0 * max(float(recs[i]["_xt_val"]), float(recs[j]["_xt_val"]))
                    pair_PassScore[(a, b)] += w_pass * xt_boost * scale_factor

    edges = []
    max_score = max(pair_PassScore.values()) if pair_PassScore else 1.0
    for (a, b), score in pair_PassScore.items():
        co_f = pair_CoFrames[(a, b)]
        if co_f < max(12, int(total_frames * 0.04)):
            continue
        avg_d = pair_DistSum[(a, b)] / max(1, co_f)
        norm_w = round(float(score / max(1e-6, max_score)), 3)
        if norm_w < 0.18:
            continue
        na, nb = node_by_pid[a], node_by_pid[b]
        edges.append({
            "source": a,
            "target": b,
            "source_label": na["label"],
            "target_label": nb["label"],
            "x1": na["x"],
            "y1": na["y"],
            "x2": nb["x"],
            "y2": nb["y"],
            "weight": norm_w,
            "pass_index": int(round(score / 8.0)),
            "avg_dist_m": round(avg_d, 1),
            "co_frames": co_f,
        })

    edges.sort(key=lambda e: -e["weight"])
    edges = edges[:22]  # Giữ tối đa 22 liên kết mạnh nhất trên sa bàn để đồ họa sắc nét

    danger_touches = int((mu_df["_ax"] >= 70.0).sum())
    danger_pct = round(100.0 * danger_touches / max(1, len(mu_df)), 1)
    total_team_xt = round(sum(n["xt_total"] for n in nodes), 2)

    return {
        "base_xt_grid": xt_grid.tolist(),
        "mu_xt_grid": mu_xt_weighted.tolist(),
        "mu_occ_grid": np.round(occ_norm, 4).tolist(),
        "nodes": nodes,
        "edges": edges,
        "xt_leaderboard": xt_leaderboard,
        "team_xt_summary": {
            "total_xt": total_team_xt,
            "danger_entry_pct": danger_pct,
            "top_creator": xt_leaderboard[0]["label"] if xt_leaderboard else "N/A",
            "top_creator_xt": xt_leaderboard[0]["xt_total"] if xt_leaderboard else 0.0,
        },
    }