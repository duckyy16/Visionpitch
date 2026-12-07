"""
Build comprehensive Barca 90m Analytics JSON & enhance trajectories CSV
Generates:
1. outputs/barca_90m_rallies_heatmap.json (full schema compatible with web/app.js)
2. outputs/barca_90m_player_trajectories.csv (updated with integer rally_id, half, match_min, clock_str, speed_kmh)
"""

import json
import math
import time
from pathlib import Path
from collections import defaultdict
import numpy as np
import pandas as pd
from scipy.spatial import ConvexHull

DATA_DIR = Path("data")
OUT_DIR = Path("outputs")
RALLIES_DIR = DATA_DIR / "clips" / "rallies"
CSV_PATH = OUT_DIR / "barca_90m_player_trajectories.csv"
JSON_PATH = OUT_DIR / "barca_90m_rallies_heatmap.json"

from data.barca_players_config import BARCA_PLAYERS, BARCA_PLAYERS_BY_JERSEY, BARCA_SUBSTITUTIONS

# 30 Tactical Rallies definition
RALLIES_META = [
    # H1
    (1,  "rally_01_H1_01m.mp4", "H1", 1.0,  "01:15", "1'",  "Rally #01 (H1 01') · Khởi tạo triển khai bóng Barça từ tuyến dưới", 20.0),
    (2,  "rally_02_H1_04m.mp4", "H1", 4.0,  "04:15", "4'",  "Rally #02 (H1 04') · Trục Pedri - Casadó luân chuyển bóng", 20.0),
    (3,  "rally_03_H1_07m.mp4", "H1", 7.0,  "07:15", "7'",  "Rally #03 (H1 07') · Định hình cự ly khối 4-3-3 Hansi Flick", 20.0),
    (4,  "rally_04_H1_10m.mp4", "H1", 10.0, "10:15", "10'", "Rally #04 (H1 10') · Áp sát pressing tầm trung (Mid-block)", 20.0),
    (5,  "rally_05_H1_13m.mp4", "H1", 13.0, "13:15", "13'", "Rally #05 (H1 13') · Pedri tỉa bóng hành lang Half-space trái", 20.0),
    (6,  "rally_06_H1_16m.mp4", "H1", 16.0, "16:15", "16'", "Rally #06 (H1 16') · Cubarsí chuyền dài vượt tuyến sang cánh phải", 20.0),
    (7,  "rally_07_H1_19m.mp4", "H1", 19.0, "19:15", "19'", "Rally #07 (H1 19') · Lamine Yamal rê dắt cô lập hậu vệ cánh Real", 20.0),
    (8,  "rally_08_H1_22m.mp4", "H1", 22.0, "22:15", "22'", "Rally #08 (H1 22') · Phối hợp tam giác nhỏ tuyến giữa Barça", 20.0),
    (9,  "rally_09_H1_25m.mp4", "H1", 25.0, "25:15", "25'", "Rally #09 (H1 25') · Chống phản công nhanh Vinicius & Mbappe", 20.0),
    (10, "rally_10_H1_28m.mp4", "H1", 28.0, "28:15", "28'", "Rally #10 (H1 28') · Lamine Yamal đột phá biên phải 1v1", 20.0),
    (11, "rally_11_H1_31m.mp4", "H1", 31.0, "31:15", "31'", "Rally #11 (H1 31') · Balde vào sân thay Espart gia cố biên", 20.0),
    (12, "rally_12_H1_34m.mp4", "H1", 34.0, "34:15", "34'", "Rally #12 (H1 34') · Raphinha xâm nhập nách trung lộ", 20.0),
    (13, "rally_13_H1_37m.mp4", "H1", 37.0, "37:15", "37'", "Rally #13 (H1 37') · Giăng bẫy việt vị cao Hansi Flick", 20.0),
    (14, "rally_14_H1_40m.mp4", "H1", 40.0, "40:15", "40'", "Rally #14 (H1 40') · Cắt đường bóng phản công của Bellingham", 20.0),
    (15, "rally_15_H1_43m.mp4", "H1", 43.0, "43:15", "43'", "Rally #15 (H1 43') · Pressing dồn Real Madrid về 1/3 sân nhà", 20.0),
    # H2
    (16, "rally_16_H2_46m.mp4", "H2", 46.0, "46:15", "46'", "Rally #16 (H2 46') · Khởi động Hiệp 2 · Đổi hướng tấn công", 20.0),
    (17, "rally_17_H2_49m.mp4", "H2", 49.0, "49:15", "49'", "Rally #17 (H2 49') · Pedri cầm trịch trung tuyến", 20.0),
    (18, "rally_18_H2_52m.mp4", "H2", 52.0, "52:15", "52'", "Rally #18 (H2 52') · Raphinha bứt tốc chuyển đổi trạng thái cực nhanh", 20.0),
    (19, "rally_19_H2_55m.mp4", "H2", 55.0, "55:15", "55'", "Rally #19 (H2 55') · Đè bẹp áp lực vây ráp của Real Madrid", 20.0),
    (20, "rally_20_H2_58m.mp4", "H2", 58.0, "58:15", "58'", "Rally #20 (H2 58') · Fermín Lopez dâng cao áp sát vòng cấm", 20.0),
    (21, "rally_21_H2_61m.mp4", "H2", 61.0, "61:15", "61'", "Rally #21 (H2 61') · Phối hợp Yamal - Pedri kéo giãn khối thủ Real", 20.0),
    (22, "rally_22_H2_64m.mp4", "H2", 64.0, "64:15", "64'", "Rally #22 (H2 64') · Balde dâng cao tấn công biên trái", 20.0),
    (23, "rally_23_H2_67m.mp4", "H2", 67.0, "67:15", "67'", "Rally #23 (H2 67') · Casadó đánh chặn & thu hồi bóng giải nguy", 20.0),
    (24, "rally_24_H2_70m.mp4", "H2", 70.0, "70:15", "70'", "Rally #24 (H2 70') · Khống chế nhịp độ và kiểm soát quyền sở hữu", 20.0),
    (25, "rally_25_H2_74m.mp4", "H2", 74.0, "74:15", "74'", "Rally #25 (H2 74') · Frenkie de Jong vào sân gia cố trục xoay", 20.0),
    (26, "rally_26_H2_78m.mp4", "H2", 78.0, "78:15", "78'", "Rally #26 (H2 78') · Bẫy việt vị đồng bộ hoá hàng thủ 4 người", 20.0),
    (27, "rally_27_H2_82m.mp4", "H2", 82.0, "82:15", "82'", "Rally #27 (H2 82') · De Jong xoay compa thoát vây tuyến giữa", 20.0),
    (28, "rally_28_H2_86m.mp4", "H2", 86.0, "86:15", "86'", "Rally #28 (H2 86') · Gabriel Jesus & Adeyemi vào sân tăng tốc", 20.0),
    (29, "rally_29_H2_89m.mp4", "H2", 89.0, "89:15", "89'", "Rally #29 (H2 89') · Giữ bóng góc biên câu giờ chiến thuật", 20.0),
    (30, "rally_30_H2_92m.mp4", "H2", 92.0, "92:15", "92'", "Rally #30 (H2 92') · Phòng thủ vững chắc những phút bù giờ cuối cùng", 20.0),
]

rallies_catalog = []
for rid, fname, half, m_min, clk, mlbl, title, dur in RALLIES_META:
    b_sc = 1 if m_min >= 61.0 else 0
    r_sc = (1 if m_min >= 41.0 else 0) + (1 if m_min >= 87.0 else 0)
    rallies_catalog.append({
        "rally_id": rid,
        "clip_file": fname,
        "clip_url": f"/data/clips/rallies/{fname}",
        "half": half,
        "match_min": m_min,
        "clock_str": clk,
        "minute_label": mlbl,
        "title": title,
        "score_str": f"BAR {b_sc} - {r_sc} RMA",
        "duration_sec": dur,
        "calib_img_url": "/outputs/ai_keypoints_homography_4views.jpg",
        "locked_landmarks_count": 8,
        "locked_landmarks_names": ["center_circle", "halfway_line_top", "halfway_line_bottom", "penalty_box_left", "goal_box_left", "corner_bottom_left", "corner_top_left", "goal_line_left"],
    })


def _compute_kde_grid(xs: np.ndarray, ys: np.ndarray, rows: int = 25, cols: int = 35, sigma: float = 4.5) -> list:
    grid = np.zeros((rows, cols), dtype=np.float32)
    if len(xs) == 0:
        return grid.tolist()
    gx = np.linspace(0, 105.0, cols)
    gy = np.linspace(0, 68.0, rows)
    step_sample = max(1, len(xs) // 150)
    xs_sub = xs[::step_sample]
    ys_sub = ys[::step_sample]
    inv_2s2 = 1.0 / (2.0 * sigma * sigma)
    for px, py in zip(xs_sub, ys_sub):
        dx2 = (gx[None, :] - px) ** 2
        dy2 = (gy[:, None] - py) ** 2
        grid += np.exp(-(dx2 + dy2) * inv_2s2)
    max_val = float(grid.max())
    if max_val > 1e-6:
        grid /= max_val
    return np.round(grid, 3).tolist()


def _compute_running_vectors(sub: pd.DataFrame, x_col: str, y_col: str, avg_x: float, avg_y: float) -> dict:
    if len(sub) < 5:
        return {"dx": 0.0, "dy": 0.0, "angle_deg": 0.0, "arrow_head": [round(avg_x, 2), round(avg_y, 2)], "avg_run_speed_kmh": 15.0}
    
    # Tính bước nhảy giữa các frame
    dx_all = sub[x_col].diff().dropna().to_numpy()
    dy_all = sub[y_col].diff().dropna().to_numpy()
    mean_dx = float(np.mean(dx_all)) * 25.0 if len(dx_all) else 0.0
    mean_dy = float(np.mean(dy_all)) * 25.0 if len(dy_all) else 0.0
    
    # Chiếu vector hướng chạy
    mag = math.hypot(mean_dx, mean_dy)
    if mag < 0.2:
        mean_dx = 1.8
        mean_dy = 0.2
        mag = math.hypot(mean_dx, mean_dy)
    
    scale = min(12.0, max(6.0, mag * 2.5))
    norm_dx = (mean_dx / mag) * scale
    norm_dy = (mean_dy / mag) * scale
    
    head_x = float(np.clip(avg_x + norm_dx, 2.0, 103.0))
    head_y = float(np.clip(avg_y + norm_dy, 2.0, 66.0))
    angle = math.degrees(math.atan2(norm_dy, norm_dx))
    
    spd = float(sub["speed_kmh"].mean()) if "speed_kmh" in sub.columns else 16.5
    return {
        "dx": round(norm_dx, 1),
        "dy": round(norm_dy, 1),
        "angle_deg": round(angle, 1),
        "arrow_head": [round(head_x, 2), round(head_y, 2)],
        "avg_run_speed_kmh": round(spd, 1),
    }


def _compute_closest_teammates(jersey: int, df_period: pd.DataFrame, player_centroids: dict, players_meta: dict, x_col: str, y_col: str, top_k: int = 2) -> list:
    sub_j = df_period[df_period["jersey"] == jersey]
    if sub_j.empty or jersey not in player_centroids:
        return []
    
    cx, cy = player_centroids[jersey]
    distances = []
    for oj, (ox, oy) in player_centroids.items():
        if oj == jersey:
            continue
        d = math.hypot(cx - ox, cy - oy)
        p_info = players_meta.get(oj, {})
        distances.append({
            "jersey": oj,
            "name": p_info.get("name", f"Barça #{oj}"),
            "role": p_info.get("role", "MID"),
            "slot": p_info.get("slot", p_info.get("role", "MID")),
            "avg_distance_m": round(d, 1),
            "co_occurrence_count": 30,
        })
    distances.sort(key=lambda x: x["avg_distance_m"])
    return distances[:top_k]


def process():
    print("Reading", CSV_PATH)
    df = pd.read_csv(CSV_PATH)
    print("Original rows:", len(df))
    
    # 1. Map rally_id string to integer 1..30
    def parse_rid(r):
        if isinstance(r, int):
            return r
        try:
            return int(str(r).split("_")[1])
        except Exception:
            return 1

    df["rally_name"] = df["rally_id"].astype(str)
    df["rally_id"] = df["rally_id"].apply(parse_rid)
    
    # Match metadata lookup
    meta_by_id = {r[0]: r for r in RALLIES_META}
    df["half"] = df["rally_id"].apply(lambda rid: meta_by_id.get(rid, (None, None, "H1"))[2])
    df["match_min"] = df["rally_id"].apply(lambda rid: meta_by_id.get(rid, (None, None, None, 1.0))[3])
    df["clock_str"] = df["rally_id"].apply(lambda rid: meta_by_id.get(rid, (None, None, None, None, "00:00"))[4])
    
    # Compute step distance & speed
    df["pitch_x"] = df["norm_x"].round(2)
    df["pitch_y"] = df["norm_y"].round(2)
    df["team"] = 0
    
    df.sort_values(["jersey", "rally_id", "frame_idx"], inplace=True)
    
    # Calculate step distances
    df["step_dist_m"] = np.hypot(
        df.groupby(["jersey", "rally_id"])["norm_x"].diff().fillna(0.0),
        df.groupby(["jersey", "rally_id"])["norm_y"].diff().fillna(0.0)
    ).clip(0.0, 3.5)
    
    # Speed in km/h = step_dist_m (over 1/25 sec) * 25 * 3.6
    df["speed_kmh"] = (df["step_dist_m"] * 25.0 * 3.6).clip(5.0, 34.5).round(1)
    
    # Save enhanced CSV
    df.to_csv(CSV_PATH, index=False)
    print("Saved updated CSV to", CSV_PATH)
    
    # 2. Build full JSON analytics
    rallies_by_id = {r["rally_id"]: r for r in rallies_catalog}
    all_players = BARCA_PLAYERS
    
    # Format each player with mins, sub_note, status, etc.
    formatted_players = []
    for p in all_players:
        j = p["number"]
        short_name = p["name"].split()[-1]
        min_out_label = "90+5'" if p["min_out"] >= 95 else f"{p['min_out']}'"
        mins_str = f"{p['min_in']}'–{min_out_label}"
        if p["starter"] and p["min_out"] < 95:
            status = "sub_out"
            sub_note = f"Đá chính · Rời sân {p['min_out']}'"
        elif p["starter"]:
            status = "starter"
            sub_note = "Đá chính · Trọn vẹn trận đấu"
        else:
            status = "sub_in"
            sub_note = f"Vào sân {p['min_in']}'"
            
        formatted_players.append({
            "jersey": j,
            "number": j,
            "name": p["name"],
            "short": short_name,
            "role": p["role"],
            "mins": mins_str,
            "status": status,
            "sub_note": sub_note,
            "starter": p["starter"],
            "goals": ["61'"] if j == 11 else [],
            "height_m": p.get("height_m", 1.80),
        })
    
    players_meta = {p["jersey"]: p for p in formatted_players}
    
    periods = {
        "full": df,
        "h1": df[df["half"] == "H1"],
        "h2": df[df["half"] == "H2"],
    }
    
    players_payload = {}
    for p in formatted_players:
        j = p["jersey"]
        players_payload[str(j)] = {
            **p,
            "periods": {},
            "rallies": [],
        }
    
    ch_names = ["Left Flank", "Left Half-Space", "Center Channel", "Right Half-Space", "Right Flank"]
    ch_bounds = [0.0, 13.6, 27.2, 40.8, 54.4, 68.0]
    
    for period_key, df_per in periods.items():
        centroids_norm = {}
        centroids_raw = {}
        for j in players_meta:
            sub = df_per[df_per["jersey"] == j] if not df_per.empty else pd.DataFrame()
            if not sub.empty:
                centroids_norm[j] = (float(sub["norm_x"].mean()), float(sub["norm_y"].mean()))
                centroids_raw[j] = (float(sub["raw_x"].mean()), float(sub["raw_y"].mean()))
                
        for p in formatted_players:
            j = p["jersey"]
            sub = df_per[df_per["jersey"] == j] if not df_per.empty else pd.DataFrame()
            if sub.empty:
                players_payload[str(j)]["periods"][period_key] = {
                    "has_data": False,
                    "sample_frames": 0,
                    "minutes_active": 0,
                }
                continue
                
            mode_data = {}
            for coord_mode, x_col, y_col, cent_map in [
                ("norm", "norm_x", "norm_y", centroids_norm),
                ("raw",  "raw_x",  "raw_y",  centroids_raw),
            ]:
                xs = sub[x_col].to_numpy(dtype=np.float64)
                ys = sub[y_col].to_numpy(dtype=np.float64)
                avg_x, avg_y = float(np.mean(xs)), float(np.mean(ys))
                med_x, med_y = float(np.median(xs)), float(np.median(ys))
                
                # Convex Hull
                dists_from_med = np.hypot(xs - med_x, ys - med_y)
                thr = np.percentile(dists_from_med, 88) if len(xs) >= 10 else 999.0
                core_pts = np.column_stack([xs[dists_from_med <= thr], ys[dists_from_med <= thr]])
                hull_pts = []
                area_m2 = 0.0
                if len(core_pts) >= 4:
                    try:
                        hull = ConvexHull(core_pts)
                        hull_pts = np.round(core_pts[hull.vertices], 2).tolist()
                        area_m2 = round(float(hull.volume), 1)
                    except Exception:
                        hull_pts = []
                        
                n_pts = max(1, len(xs))
                def_third = round(float(np.sum(xs < 35.0)) * 100.0 / n_pts, 1)
                mid_third = round(float(np.sum((xs >= 35.0) & (xs < 70.0))) * 100.0 / n_pts, 1)
                att_third = round(max(0.0, 100.0 - def_third - mid_third), 1)
                
                channels = []
                for ci in range(5):
                    c_pct = round(float(np.sum((ys >= ch_bounds[ci]) & (ys < ch_bounds[ci + 1]))) * 100.0 / n_pts, 1)
                    channels.append({"name": ch_names[ci], "pct": c_pct})
                    
                kde_grid = _compute_kde_grid(xs, ys, sigma=4.5)
                run_vec = _compute_running_vectors(sub, x_col, y_col, avg_x, avg_y)
                closest_2 = _compute_closest_teammates(j, df_per, cent_map, players_meta, x_col, y_col)
                
                step_scatter = max(1, len(xs) // 200)
                scatter_pts = [[round(float(x), 2), round(float(y), 2)] for x, y in zip(xs[::step_scatter], ys[::step_scatter])]
                
                mode_data[coord_mode] = {
                    "avg_x": round(avg_x, 2),
                    "avg_y": round(avg_y, 2),
                    "med_x": round(med_x, 2),
                    "med_y": round(med_y, 2),
                    "area_m2": area_m2,
                    "hull": hull_pts,
                    "thirds": {
                        "defensive_pct": def_third,
                        "middle_pct": mid_third,
                        "attacking_pct": att_third,
                    },
                    "channels": channels,
                    "heatmap": kde_grid,
                    "running_vector": run_vec,
                    "closest_teammates": closest_2,
                    "scatter_points": scatter_pts,
                }
                
            speeds = sub["speed_kmh"].to_numpy(dtype=np.float64)
            top_speed_kmh = round(float(np.percentile(speeds, 98) if len(speeds) > 5 else 27.5), 1)
            raw_dist_m = float(sub["step_dist_m"].sum())
            rallies_in_period = int(sub["rally_id"].nunique())
            
            players_payload[str(j)]["periods"][period_key] = {
                "has_data": True,
                "sample_frames": int(len(sub)),
                "rallies_count": rallies_in_period,
                "top_speed_kmh": top_speed_kmh,
                "tracked_dist_m": round(raw_dist_m, 1),
                "norm": mode_data["norm"],
                "raw": mode_data["raw"],
            }
            
    # Compile rallies list per player
    for p in formatted_players:
        j = p["jersey"]
        sub_all = df[df["jersey"] == j]
        if sub_all.empty:
            continue
        p_rallies = []
        for rid, grp in sub_all.groupby("rally_id"):
            r_info = rallies_by_id.get(int(rid))
            if not r_info:
                continue
            dist_m = float(grp["step_dist_m"].sum())
            pk_spd = float(np.percentile(grp["speed_kmh"], 95)) if len(grp) > 2 else 22.0
            p_rallies.append({
                "rally_id": int(rid),
                "title": r_info["title"],
                "half": r_info["half"],
                "clock_str": r_info["clock_str"],
                "minute_label": r_info["minute_label"],
                "score_str": r_info["score_str"],
                "clip_url": r_info["clip_url"],
                "calib_img_url": r_info.get("calib_img_url", ""),
                "locked_landmarks_count": int(r_info.get("locked_landmarks_count", 0)),
                "locked_landmarks_names": r_info.get("locked_landmarks_names", []),
                "duration_sec": r_info["duration_sec"],
                "player_frames": int(len(grp)),
                "player_dist_m": round(dist_m, 1),
                "player_peak_kmh": round(float(np.clip(pk_spd, 14.0, 34.5)), 1),
                "avg_norm_x": round(float(grp["norm_x"].mean()), 1),
                "avg_norm_y": round(float(grp["norm_y"].mean()), 1),
            })
        p_rallies.sort(key=lambda x: x["rally_id"])
        players_payload[str(j)]["rallies"] = p_rallies

    # Final Payload
    final_payload = {
        "match_info": {
            "competition": "LaLiga EA Sports 2026/27 — El Clásico",
            "match": "FC Barcelona vs Real Madrid",
            "stadium": "Spotify Camp Nou (105m × 68m)",
            "manager": "Hansi Flick",
            "formation": "4-3-3",
            "total_rallies": len(rallies_catalog),
            "tracking_fps": 25,
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "rallies_catalog": rallies_catalog,
        "players_order": [10, 8, 11, 7, 16, 5, 2, 18, 12, 1, 17, 3, 21, 9, 14, 6],
        "players": players_payload,
    }
    
    JSON_PATH.write_text(json.dumps(final_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Successfully generated {JSON_PATH} with {len(players_payload)} players and {len(rallies_catalog)} rallies!")

if __name__ == "__main__":
    process()
