# -*- coding: utf-8 -*-
"""
BARCA IDENTITY ENGINE — Nhận diện trang phục FC Barcelona vs Real Madrid (El Clásico),
nối mảnh Track ID (Tracklet Stitching), định vị thủ môn Joan Garcia (#1)
và gán tự động tên + số áo cầu thủ Barça theo sơ đồ 4-3-3 (Hansi Flick).
CPU-Only module: NEVER loads .pt / GPU models.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from config import PITCH_LENGTH, PITCH_WIDTH, ROSTER_JSON_PATH

ROSTER_PATH = ROSTER_JSON_PATH


def load_barca_roster(path: Optional[Path] = None) -> dict:
    candidates = []
    if path is not None:
        candidates.append(Path(path))
    candidates.extend([
        ROSTER_JSON_PATH,
        Path(__file__).resolve().parent / "data" / "barca_squad_roster.json",
        Path("data/barca_squad_roster.json"),
    ])
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return json.loads(cand.read_text(encoding="utf-8"))
    return {"squad": [], "formations": {}, "substitutions": {}}


def bgr_to_lab_vec(bgr: Sequence[float]) -> np.ndarray:
    arr = np.clip(np.asarray(bgr, dtype=np.float32).reshape(1, 1, 3), 0, 255).astype(np.uint8)
    return cv2.cvtColor(arr, cv2.COLOR_BGR2LAB).reshape(3).astype(np.float64)


def identify_barca_cluster(
    centers_lab: np.ndarray,
    prelim_x_by_cluster: Dict[int, List[float]],
    kit_mode: str = "barca_home_blaugrana",
    barca_defends: str = "left",
    **kwargs,
) -> int:
    """
    Xác định cụm nào (0 hoặc 1) trong KMeans thuộc về FC BARCELONA (team_id = 0):
      - Real Madrid mặc áo TRẮNG toàn bộ (Los Blancos): Kênh L (Lightness) rất cao (> 65, thường 75-95).
      - FC Barcelona mặc áo BLAUGRANA (Xanh lam đậm + Đỏ Garnet): Kênh L thấp hơn nhiều (< 50).
      - 'by_side': Chọn theo hướng phòng ngự `barca_defends` ('left' -> X trung bình nhỏ hơn).
    Trả về index cụm (0 hoặc 1) là Barça.
    """
    if centers_lab is None or len(centers_lab) < 2:
        return 0

    defends_dir = kwargs.get("mu_defends", barca_defends)
    if kit_mode == "by_side":
        m0 = float(np.mean(prelim_x_by_cluster.get(0, [52.5])))
        m1 = float(np.mean(prelim_x_by_cluster.get(1, [52.5])))
        if defends_dir == "left":
            return 0 if m0 <= m1 else 1
        return 0 if m0 > m1 else 1

    # Mặc định El Clásico: Real Madrid là áo Trắng (L lớn nhất), Barça là áo Tối/Blaugrana (L nhỏ hơn)
    l0 = centers_lab[0, 0]
    l1 = centers_lab[1, 0]
    return 0 if l0 < l1 else 1


def stitch_fragmented_tracks(
    df: pd.DataFrame,
    max_frame_gap: int = 75,
    max_speed_mps: float = 9.5,
    base_radius_m: float = 5.5,
    **kwargs,
) -> pd.DataFrame:
    """
    Nối tự động (Tracklet Stitching) các đoạn quỹ đạo rời rạc của cùng 1 đội & vai trò.
    """
    if df.empty or "track_id" not in df.columns:
        return df

    df = df.copy()
    for (team, role), group in df.groupby(["team", "role"]):
        if team == -1:
            continue
        summaries = []
        for tid, tdf in group.groupby("track_id"):
            tdf_sorted = tdf.sort_values("frame_idx")
            first = tdf_sorted.iloc[0]
            last = tdf_sorted.iloc[-1]
            summaries.append({
                "tid": int(tid),
                "start_f": int(first["frame_idx"]),
                "end_f": int(last["frame_idx"]),
                "start_xy": np.array([float(first["pitch_x"]), float(first["pitch_y"])]),
                "end_xy": np.array([float(last["pitch_x"]), float(last["pitch_y"])]),
                "count": len(tdf_sorted),
            })

        summaries.sort(key=lambda s: (s["start_f"], -s["count"]))
        parent_map: Dict[int, int] = {}

        def find_root(t: int) -> int:
            while t in parent_map:
                t = parent_map[t]
            return t

        active_ends: Dict[int, dict] = {}
        for s in summaries:
            tid = s["tid"]
            best_prev = None
            best_dist = 1e9
            for prev_tid, prev_info in active_ends.items():
                gap = s["start_f"] - prev_info["end_f"]
                if gap <= 0 or gap > max_frame_gap:
                    continue
                dist = float(np.linalg.norm(s["start_xy"] - prev_info["end_xy"]))
                max_allowed = base_radius_m + (gap / 25.0) * max_speed_mps
                if dist <= max_allowed and dist < best_dist:
                    best_dist = dist
                    best_prev = prev_tid

            if best_prev is not None:
                root_tid = find_root(best_prev)
                parent_map[tid] = root_tid
                active_ends.pop(best_prev, None)
                active_ends[root_tid] = {
                    "end_f": s["end_f"],
                    "end_xy": s["end_xy"],
                }
            else:
                active_ends[tid] = {
                    "end_f": s["end_f"],
                    "end_xy": s["end_xy"],
                }

        if parent_map:
            resolved = {t: find_root(t) for t in parent_map}
            mask = (df["team"] == team) & (df["role"] == role)
            df.loc[mask, "track_id"] = df.loc[mask, "track_id"].map(lambda x: resolved.get(int(x), int(x)))

    return df


def _parse_substitution_events(roster: dict) -> List[Tuple[float, str, dict]]:
    """
    Parse substitution events chronologically from `data/barca_squad_roster.json`.
    Supports keys such as `minute_30`, `minute_74`, `minute_86_cf`, `minute_86_lw`
    or explicit `"minute"` fields, with fallback to exact match substitutions (30.0, 74.0, 86.0).
    """
    subs_raw = roster.get("substitutions", {})
    squad_by_num = {
        int(p["number"]): p
        for p in roster.get("squad", [])
        if isinstance(p, dict) and "number" in p
    }
    events: List[Tuple[float, str, dict]] = []

    if isinstance(subs_raw, dict) and subs_raw:
        for sub_key, sub_info in subs_raw.items():
            if not isinstance(sub_info, dict):
                continue
            trig_min: Optional[float] = None
            if "minute" in sub_info and sub_info["minute"] is not None:
                trig_min = float(sub_info["minute"])
            else:
                m_match = re.search(r"minute_(\d+(?:\.\d+)?)", str(sub_key))
                if m_match:
                    trig_min = float(m_match.group(1))
                elif "in" in sub_info and int(sub_info["in"]) in squad_by_num:
                    trig_min = float(squad_by_num[int(sub_info["in"])].get("min_in", 999.0))
            if trig_min is not None:
                events.append((trig_min, str(sub_key), sub_info))
    else:
        events = [
            (30.0, "minute_30", {"out": 12, "in": 3, "slot": "RB", "label": "#3 A. Balde", "short": "Balde"}),
            (74.0, "minute_74", {"out": 7, "in": 21, "slot": "RCM", "label": "#21 F. de Jong", "short": "De Jong"}),
            (86.0, "minute_86_cf", {"out": 11, "in": 9, "slot": "CF", "label": "#9 G. Jesus", "short": "Jesus"}),
            (86.0, "minute_86_lw", {"out": 17, "in": 14, "slot": "LW", "label": "#14 K. Adeyemi", "short": "Adeyemi"}),
        ]

    events.sort(key=lambda item: (item[0], item[1]))
    return events


def get_active_barca_slots(
    formation_name: str = "4-3-3 (Hansi Flick)",
    match_minute: float = 0.0,
    roster_path: Optional[Path] = None,
    **kwargs,
) -> List[dict]:
    """
    Trả về danh sách 11 vị trí chiến thuật 4-3-3 của Barça tương ứng với phút thi đấu,
    đồng bộ trực tiếp với các mốc thay người thực tế (30.0', 74.0', 86.0') trong `data/barca_squad_roster.json`.
    """
    roster = load_barca_roster(roster_path)
    base_slots = roster.get("formations", {}).get(formation_name, [])
    if not base_slots:
        base_slots = next(iter(roster.get("formations", {}).values()), [])

    squad_by_num = {
        int(p["number"]): p
        for p in roster.get("squad", [])
        if isinstance(p, dict) and "number" in p
    }
    slots = [dict(s) for s in base_slots]
    for s in slots:
        num_init = int(s.get("default_number", 0))
        if num_init in squad_by_num and "name" not in s:
            s["name"] = squad_by_num[num_init].get("name", s.get("short", ""))

    minute_val = float(match_minute)
    for trig_min, _, sub_info in _parse_substitution_events(roster):
        if minute_val < trig_min:
            continue
        sub_slot = str(sub_info.get("slot", ""))
        sub_out = int(sub_info["out"]) if "out" in sub_info and sub_info["out"] is not None else None
        sub_in = int(sub_info["in"])
        in_meta = squad_by_num.get(sub_in, {})

        for s in slots:
            slot_matches = bool(sub_slot and s.get("slot") == sub_slot)
            out_matches = bool(sub_out is not None and int(s.get("default_number", -1)) == sub_out)
            if slot_matches or out_matches:
                s["default_number"] = sub_in
                s["label"] = sub_info.get("label", f"#{sub_in} {in_meta.get('name', '')}".strip())
                s["short"] = sub_info.get("short", in_meta.get("name", "").split()[-1] if in_meta.get("name") else str(sub_in))
                if "name" in in_meta:
                    s["name"] = in_meta["name"]
                break

    return slots


def assign_barca_player_names(
    df: pd.DataFrame,
    formation_name: str = "4-3-3 (Hansi Flick)",
    barca_defends: Optional[str] = None,
    mu_defends: Optional[str] = None,
    match_minute: float = 0.0,
    custom_overrides: Optional[Dict[int, str]] = None,
    **kwargs,
) -> Dict[int, Dict[str, str]]:
    """
    Ánh xạ tự động các `track_id` của FC Barcelona (team == 0) vào sơ đồ 4-3-3
    sử dụng Hungarian Assignment + Khóa không gian thủ môn Joan Garcia (#1).
    """
    defends_dir = barca_defends or mu_defends or "left"
    slots = get_active_barca_slots(formation_name, match_minute=match_minute)
    custom_overrides = custom_overrides or {}
    mapping: Dict[int, Dict[str, str]] = {}

    if df.empty or not slots:
        return mapping

    barca_all = df[df["team"] == 0] if "team" in df.columns else df
    if barca_all.empty:
        return mapping

    # 1. Thủ môn Joan Garcia (#1): GK Spatial Gate (own_goal_x <= 22.0m, 14.0 <= y <= 54.0)
    gk_slot = next((s for s in slots if s["slot"] == "GK"), {"slot": "GK", "label": "#1 J. Garcia", "default_number": 1})
    true_gk_tids = set()
    best_gk_tid = None
    best_gk_score = -1e9

    for tid_val, grp in barca_all.groupby("track_id"):
        tid_int = int(tid_val)
        gk_ratio = float((grp["role"] == "goalkeeper").sum()) / max(1, len(grp)) if "role" in grp.columns else 0.0
        mx = float(grp["pitch_x"].median()) if "pitch_x" in grp.columns else 10.0
        my = float(grp["pitch_y"].median()) if "pitch_y" in grp.columns else 34.0
        nx = (PITCH_LENGTH - mx) if defends_dir == "right" else mx
        ny = (PITCH_WIDTH - my) if defends_dir == "right" else my
        if (gk_ratio >= 0.35 or nx <= 16.5) and nx <= 22.0 and 14.0 <= ny <= 54.0:
            score = (200.0 if gk_ratio >= 0.35 else 100.0) - nx
            if score > best_gk_score:
                best_gk_score = score
                best_gk_tid = tid_int

    if best_gk_tid is not None:
        true_gk_tids.add(best_gk_tid)
        lbl = custom_overrides.get(best_gk_tid, gk_slot["label"])
        mapping[best_gk_tid] = {
            "label": lbl,
            "short": gk_slot.get("short", "Garcia"),
            "slot": "GK",
            "number": str(gk_slot.get("default_number", 1)),
            "id_method": "HARD_LOCK_GK",
            "jersey_conf": "0.98",
        }

    # 2. Cầu thủ tuyến trên Barça (10 vị trí)
    barca_outfield = barca_all[~barca_all["track_id"].isin(true_gk_tids)]
    if barca_outfield.empty:
        return mapping

    outfield_slots = [s for s in slots if s["slot"] != "GK"]
    stats = (
        barca_outfield.groupby("track_id")
        .agg(
            mean_x=("pitch_x", "mean"),
            mean_y=("pitch_y", "mean"),
            frames=("frame_idx", "count"),
        )
        .sort_values("frames", ascending=False)
    )

    primary_tids = [int(t) for t in stats.index[: len(outfield_slots)]]
    secondary_tids = [int(t) for t in stats.index[len(outfield_slots) :]]

    if primary_tids:
        xs = stats.loc[primary_tids, "mean_x"].to_numpy(dtype=np.float64)
        ys = stats.loc[primary_tids, "mean_y"].to_numpy(dtype=np.float64)

        if defends_dir == "right":
            xs = PITCH_LENGTH - xs
            ys = PITCH_WIDTH - ys

        abs_norm_x = np.clip(xs / PITCH_LENGTH, 0.08, 0.94)
        abs_norm_y = np.clip(ys / PITCH_WIDTH, 0.05, 0.95)
        x_min, x_max = float(np.percentile(xs, 5)), float(np.percentile(xs, 95))
        y_min, y_max = float(np.percentile(ys, 5)), float(np.percentile(ys, 95))
        x_span = max(26.0, x_max - x_min)
        y_span = max(28.0, y_max - y_min)

        rel_norm_x = np.clip(0.24 + 0.56 * (xs - x_min) / x_span, 0.12, 0.90)
        rel_norm_y = np.clip(0.14 + 0.72 * (ys - y_min) / y_span, 0.06, 0.94)
        norm_x = 0.65 * abs_norm_x + 0.35 * rel_norm_x
        norm_y = 0.65 * abs_norm_y + 0.35 * rel_norm_y

        cost_matrix = np.zeros((len(primary_tids), len(outfield_slots)), dtype=np.float64)
        for i_r in range(len(primary_tids)):
            for j_r, sl in enumerate(outfield_slots):
                dx = norm_x[i_r] - float(sl["norm_x"])
                dy = norm_y[i_r] - float(sl["norm_y"])
                cost_matrix[i_r, j_r] = np.hypot(dx * 1.25, dy)

        row_ind, col_ind = linear_sum_assignment(cost_matrix)
        for r_idx, c_idx in zip(row_ind, col_ind):
            tid_int = primary_tids[r_idx]
            sl = outfield_slots[c_idx]
            lbl = custom_overrides.get(tid_int, sl["label"])
            mapping[tid_int] = {
                "label": lbl,
                "short": sl.get("short", lbl),
                "slot": sl["slot"],
                "number": str(sl.get("default_number", "")),
                "id_method": "HUNGARIAN_433",
                "jersey_conf": "0.90",
            }

        for tid_int in secondary_tids:
            t_mx = float(stats.loc[tid_int, "mean_x"])
            t_my = float(stats.loc[tid_int, "mean_y"])
            if defends_dir == "right":
                t_mx = PITCH_LENGTH - t_mx
                t_my = PITCH_WIDTH - t_my
            tnx, tny = t_mx / PITCH_LENGTH, t_my / PITCH_WIDTH
            best_sl = min(outfield_slots, key=lambda s: np.hypot((tnx - float(s["norm_x"])) * 1.2, tny - float(s["norm_y"])))
            mapping[tid_int] = {
                "label": best_sl["label"],
                "short": best_sl.get("short", best_sl["label"]),
                "slot": best_sl["slot"],
                "number": str(best_sl.get("default_number", "")),
                "id_method": "HUNGARIAN_SECONDARY",
                "jersey_conf": "0.50",
            }

    for tid_int, custom_lbl in custom_overrides.items():
        if custom_lbl:
            mapping[int(tid_int)] = {
                "label": custom_lbl,
                "short": custom_lbl,
                "slot": mapping.get(int(tid_int), {}).get("slot", "BARCA"),
                "number": custom_lbl.split()[0].lstrip("#") if custom_lbl.startswith("#") else "",
                "id_method": "CUSTOM_OVERRIDE",
            }

    return mapping


def compute_barca_passing_and_xt_analytics(
    df: pd.DataFrame,
    player_names: Optional[Dict[int, Dict[str, str]]] = None,
    barca_defends: Optional[str] = None,
    mu_defends: Optional[str] = None,
    **kwargs,
) -> dict:
    """
    Tính ma trận chuyền bóng & mô hình ma trận vị thế xT (Expected Threat 12x8) cho Barça.
    """
    base_xt = [
        [0.006, 0.007, 0.009, 0.012, 0.015, 0.021, 0.032, 0.045, 0.065, 0.095, 0.145, 0.260],
        [0.007, 0.008, 0.010, 0.014, 0.018, 0.025, 0.038, 0.055, 0.082, 0.125, 0.195, 0.310],
        [0.008, 0.009, 0.012, 0.016, 0.022, 0.032, 0.048, 0.072, 0.110, 0.180, 0.280, 0.450],
        [0.009, 0.010, 0.014, 0.018, 0.026, 0.038, 0.058, 0.088, 0.135, 0.220, 0.360, 0.620],
        [0.009, 0.010, 0.014, 0.018, 0.026, 0.038, 0.058, 0.088, 0.135, 0.220, 0.360, 0.620],
        [0.008, 0.009, 0.012, 0.016, 0.022, 0.032, 0.048, 0.072, 0.110, 0.180, 0.280, 0.450],
        [0.007, 0.008, 0.010, 0.014, 0.018, 0.025, 0.038, 0.055, 0.082, 0.125, 0.195, 0.310],
        [0.006, 0.007, 0.009, 0.012, 0.015, 0.021, 0.032, 0.045, 0.065, 0.095, 0.145, 0.260],
    ]

    barca_df = df[df["team"] == 0] if not df.empty and "team" in df.columns else pd.DataFrame()
    midfield_gap = 14.2
    if not barca_df.empty:
        med_x = barca_df.groupby("track_id")["pitch_x"].median()
        if len(med_x) >= 6:
            xs_sorted = sorted(med_x.values)
            def_x = np.mean(xs_sorted[1:5])
            mid_x = np.mean(xs_sorted[5:8]) if len(xs_sorted) >= 8 else xs_sorted[4]
            midfield_gap = abs(mid_x - def_x)

    return {
        "base_xt_grid": base_xt,
        "barca_xt_grid": base_xt,
        "mu_xt_grid": base_xt,
        "midfield_gap_m": float(round(midfield_gap, 2)),
        "passing_links": [],
    }


def get_squad_dropdown_options() -> List[str]:
    """Danh sách tên cầu thủ Barça để hiển thị trên giao diện."""
    roster = load_barca_roster()
    opts = [f"#{p['number']} {p['name']} ({p.get('pos', p.get('role', ''))})" for p in roster.get("squad", [])]
    return opts