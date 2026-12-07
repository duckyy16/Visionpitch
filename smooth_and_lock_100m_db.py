# -*- coding: utf-8 -*-
"""
TACTIVISION POST-PROCESSOR: GLOBAL TRAJECTORY SMOOTHING & ZERO-DROP IDENTITY LOCK (Session 1B)
==============================================================================================
Chạy trực tiếp trên file `outputs/barca_100m_tracking.db` hiện có (CPU-Only, KHÔNG load .pt/GPU):
  1. Đồng bộ chuẩn xác các mốc thay người thực tế: 30' (FRAME_SUB_30M), 74' (FRAME_SUB_74M), 86' (FRAME_SUB_86M).
  2. Bảo toàn & làm mượt độc lập thủ môn Joan García (#1) qua GK Spatial Gate (`own_goal_x <= 22.0m`,
     `14.0 <= y <= 54.0`) + Bidirectional Gaussian Smoothing riêng biệt — không bao giờ xóa mất `#1`
     và không bao giờ để `#1` rò ra giữa sân.
  3. Ngắt tracklet sạch sẽ tại mốc hiệp 2 (`H2_KICKOFF_FRAME = 71375`) để tránh trộn quỹ đạo khi đổi sân.
  4. Xóa sạch mọi bóng giả legacy `(52.5, 34.0)` và bóng ngoài vùng sân hợp lệ.
  5. Cưỡng chế 0 trùng số áo FC Barcelona trên từng frame, điền đầy đủ cờ `is_replay_cut` trên 100%
     các dòng trong database, và giữ nguyên cột `homography_json` không bị ghi đè trong quá trình `UPDATE frames`.
  6. Tự động cập nhật `outputs/barca_full_match_opening_tracked.json`.

Cách chạy:
  python smooth_and_lock_100m_db.py
"""

import argparse
import json
import math
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import linear_sum_assignment

from config import BASE_DIR, PITCH_LENGTH, PITCH_WIDTH
from step4_analytics import compute_formation_lines
from track_full_match_100m_batch import (
    BALL_X_MAX,
    BALL_X_MIN,
    BALL_Y_MAX,
    BALL_Y_MIN,
    BARCA_PLAYERS_REGISTRY,
    FRAME_SUB_30M,
    FRAME_SUB_74M,
    FRAME_SUB_86M,
    H2_KICKOFF_FRAME,
    OPENING_JSON_PATH,
    U_MAX_RATIO,
    U_MIN_RATIO,
    V_MAX_RATIO,
    V_MIN_RATIO,
    get_active_barca_squad,
)

DEFAULT_DB_PATH = BASE_DIR / "outputs" / "barca_100m_tracking.db"

# Dedicated Goalkeeper Spatial Gate constants (in meters)
GK_OWN_GOAL_X_MIN = 0.4
GK_OWN_GOAL_X_MAX = 22.0
GK_Y_MIN = 14.0
GK_Y_MAX = 54.0


def _print_smooth_progress(curr: int, total: int, phase_msg: str, t0: float, bar_w: int = 24) -> None:
    pct = min(100.0, max(0.0, (curr / max(1, total)) * 100.0))
    filled = int(round(bar_w * pct / 100.0))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    bar = ("█" * filled + "░" * (bar_w - filled)) if "utf" in enc else ("#" * filled + "-" * (bar_w - filled))
    elapsed = time.time() - t0
    sys.stdout.write(chr(13) + f"[{bar}] {pct:6.2f}% | {phase_msg} ({curr:,}/{total:,}) | {elapsed:.1f}s   ")
    sys.stdout.flush()


def _smooth_1d(arr: np.ndarray, sigma: float = 2.0) -> np.ndarray:
    if len(arr) < 3:
        return arr
    return gaussian_filter1d(arr.astype(np.float64), sigma=sigma, mode="nearest")


def _reset_carry_state_for_half(carry_state: Dict[str, object]) -> None:
    """Break all tracklets, GK state, and identity continuity cleanly across H2_KICKOFF_FRAME."""
    carry_state["tail_tracklets"] = {}
    carry_state["tid_to_player_key"] = {}
    carry_state["last_player_xy"] = {}
    carry_state["gk_tail"] = None


def _sanitize_ball_xy(ball_raw: object, is_replay_cut: bool) -> Optional[List[float]]:
    """Strip legacy (52.5, 34.0) center-spot placeholders, replay-cut balls, and out-of-bounds entries."""
    if is_replay_cut or ball_raw is None:
        return None
    bx: Optional[float] = None
    by: Optional[float] = None
    if isinstance(ball_raw, (list, tuple)) and len(ball_raw) >= 2:
        try:
            bx = float(ball_raw[0])
            by = float(ball_raw[1])
        except (TypeError, ValueError):
            return None
    elif isinstance(ball_raw, dict):
        if "x" not in ball_raw or "y" not in ball_raw:
            return None
        try:
            bx = float(ball_raw["x"])
            by = float(ball_raw["y"])
        except (TypeError, ValueError):
            return None
    else:
        return None

    if not (math.isfinite(bx) and math.isfinite(by)):
        return None
    # Strip legacy center-spot fallback (52.5, 34.0)
    if abs(bx - 52.5) < 0.02 and abs(by - 34.0) < 0.02:
        return None
    # Enforce playable turf bounds
    if not (BALL_X_MIN <= bx <= BALL_X_MAX and BALL_Y_MIN <= by <= BALL_Y_MAX):
        return None
    return [round(bx, 2), round(by, 2)]


def _extract_frame_dims(homog_s: Optional[str], default_w: int = 1920, default_h: int = 1080) -> Tuple[int, int]:
    if homog_s:
        try:
            h_obj = json.loads(homog_s)
            if isinstance(h_obj, dict) and h_obj.get("frame_w") and h_obj.get("frame_h"):
                return int(h_obj["frame_w"]), int(h_obj["frame_h"])
        except Exception:
            pass
    return default_w, default_h


def _is_inside_gk_spatial_gate(x_val: float, y_val: float, half: int) -> bool:
    own_goal_x = x_val if half == 1 else (PITCH_LENGTH - x_val)
    return (GK_OWN_GOAL_X_MIN <= own_goal_x <= GK_OWN_GOAL_X_MAX) and (GK_Y_MIN <= y_val <= GK_Y_MAX)


def _remap_substituted_key(p_key: int, frame_idx: int) -> int:
    """Smoothly hand over tracklet continuity when a substitution occurs mid-window."""
    if frame_idx >= FRAME_SUB_30M and p_key == 12:
        return 3
    if frame_idx >= FRAME_SUB_74M and p_key == 7:
        return 21
    if frame_idx >= FRAME_SUB_86M:
        if p_key == 11:
            return 9
        if p_key == 17:
            return 14
    return p_key


def _smooth_gk_observations(
    gk_raw_seq: List[Tuple[int, dict, int]],
    replay_cut_frames: set,
    carry_state: Dict[str, object],
    fps: float,
) -> Dict[int, dict]:
    """
    Independent bidirectional Gaussian smoothing & gap-bridging for Barça GK #1 (Joan García).
    Strictly enforces GK Spatial Gate (`own_goal_x <= 22.0m`, `14.0 <= y <= 54.0`) and
    breaks segments cleanly across H2_KICKOFF_FRAME or occlusion gaps > 10 frames.
    """
    gk_by_frame: Dict[int, dict] = {}
    if not gk_raw_seq:
        carry_state["gk_tail"] = None
        return gk_by_frame

    gk_raw_seq.sort(key=lambda item: item[0])
    segments: List[List[Tuple[int, dict, int]]] = []

    for fi, det, half_val in gk_raw_seq:
        if fi in replay_cut_frames:
            continue
        if not segments:
            segments.append([(fi, det, half_val)])
            continue
        prev_fi, prev_det, prev_half = segments[-1][-1]
        gap = fi - prev_fi
        dist_m = math.hypot(float(det["x"]) - float(prev_det["x"]), float(det["y"]) - float(prev_det["y"]))
        # Break cleanly across half-time flip, long occlusions, or physical jumps
        if half_val != prev_half or gap > 10 or dist_m > (4.0 + 0.7 * gap):
            segments.append([(fi, det, half_val)])
        else:
            segments[-1].append((fi, det, half_val))

    gk_reg = BARCA_PLAYERS_REGISTRY[1]
    prev_tail = carry_state.get("gk_tail")

    for seg in segments:
        is_tail_continued = (
            isinstance(prev_tail, dict)
            and prev_tail.get("half") == seg[0][2]
            and 0 < (seg[0][0] - int(prev_tail.get("last_f", -999))) <= 10
        )
        if len(seg) < 2 and not is_tail_continued:
            continue

        seg_half = seg[0][2]
        dense_gk: List[Tuple[int, dict]] = []
        for idx_s in range(len(seg)):
            f_cur, d_cur, _ = seg[idx_s]
            dense_gk.append((f_cur, dict(d_cur)))
            if idx_s + 1 < len(seg):
                f_next, d_next, _ = seg[idx_s + 1]
                gap = f_next - f_cur
                if 1 < gap <= 8:
                    has_cut_in_gap = any((f_cur + st) in replay_cut_frames for st in range(1, gap))
                    if not has_cut_in_gap:
                        for st in range(1, gap):
                            alpha = st / float(gap)
                            d_mid = dict(d_cur)
                            for k in ("u", "v", "x", "y"):
                                v0 = float(d_cur.get(k, 0.0))
                                v1 = float(d_next.get(k, 0.0))
                                d_mid[k] = round(v0 + (v1 - v0) * alpha, 2)
                            if (
                                isinstance(d_cur.get("bbox"), list)
                                and len(d_cur["bbox"]) == 4
                                and isinstance(d_next.get("bbox"), list)
                                and len(d_next["bbox"]) == 4
                            ):
                                b0, b1 = d_cur["bbox"], d_next["bbox"]
                                d_mid["bbox"] = [round(b0[k] + (b1[k] - b0[k]) * alpha, 1) for k in range(4)]
                            dense_gk.append((f_cur + st, d_mid))

        us = _smooth_1d(np.array([float(d.get("u", 0.0)) for _, d in dense_gk]), sigma=2.0)
        vs = _smooth_1d(np.array([float(d.get("v", 0.0)) for _, d in dense_gk]), sigma=2.0)
        xs = _smooth_1d(np.array([float(d.get("x", 8.5)) for _, d in dense_gk]), sigma=2.0)
        ys = _smooth_1d(np.array([float(d.get("y", 34.0)) for _, d in dense_gk]), sigma=2.0)

        has_all_bbox = all(isinstance(d.get("bbox"), list) and len(d["bbox"]) == 4 for _, d in dense_gk)
        if has_all_bbox:
            bw_arr = _smooth_1d(np.array([float(d["bbox"][2]) for _, d in dense_gk]), sigma=2.5)
            bh_arr = _smooth_1d(np.array([float(d["bbox"][3]) for _, d in dense_gk]), sigma=2.5)

        if len(xs) >= 2:
            dx = np.gradient(xs)
            dy = np.gradient(ys)
            spd_raw = np.clip(np.hypot(dx, dy) * fps * 3.6, 0.0, 28.0)
            spds = np.round(_smooth_1d(spd_raw, sigma=2.2), 1)
        else:
            spds = np.full(len(xs), 4.0)

        for i_pt, (f_val, d_obj) in enumerate(dense_gk):
            x_sm = float(xs[i_pt])
            y_sm = float(np.clip(ys[i_pt], GK_Y_MIN, GK_Y_MAX))
            if seg_half == 1:
                x_sm = float(np.clip(x_sm, GK_OWN_GOAL_X_MIN, GK_OWN_GOAL_X_MAX))
            else:
                x_sm = float(np.clip(x_sm, PITCH_LENGTH - GK_OWN_GOAL_X_MAX, PITCH_LENGTH - GK_OWN_GOAL_X_MIN))

            d_obj["id"] = int(d_obj.get("id", 1))
            d_obj["team"] = 0
            d_obj["jersey"] = 1
            d_obj["number"] = "1"
            d_obj["player_name"] = gk_reg["name"]
            d_obj["label"] = f"#1 {gk_reg['short']}"
            d_obj["full_label"] = f"ID:1 {gk_reg['name']}"
            d_obj["slot"] = "GK"
            d_obj["role"] = "goalkeeper"
            d_obj["rating"] = gk_reg["rating"]
            d_obj["u"] = round(float(us[i_pt]), 1)
            d_obj["v"] = round(float(vs[i_pt]), 1)
            d_obj["x"] = round(x_sm, 2)
            d_obj["y"] = round(y_sm, 2)
            d_obj["speed"] = float(spds[i_pt])
            if has_all_bbox:
                w_box = round(float(bw_arr[i_pt]), 1)
                h_box = round(float(bh_arr[i_pt]), 1)
                d_obj["bbox"] = [
                    round(float(us[i_pt] - w_box * 0.5), 1),
                    round(float(vs[i_pt] - h_box), 1),
                    w_box,
                    h_box,
                ]
            gk_by_frame[f_val] = d_obj

    if gk_by_frame:
        last_gk_f = max(gk_by_frame.keys())
        last_gk_obj = gk_by_frame[last_gk_f]
        carry_state["gk_tail"] = {
            "last_f": int(last_gk_f),
            "half": 2 if last_gk_f >= H2_KICKOFF_FRAME else 1,
            "x": float(last_gk_obj["x"]),
            "y": float(last_gk_obj["y"]),
        }
    else:
        carry_state["gk_tail"] = None

    return gk_by_frame


def _process_window_frames(
    window_rows: List[Tuple[int, str, Optional[str], Optional[str], Optional[str], Optional[str]]],
    carry_state: Dict[str, object],
    fps: float = 25.0,
) -> List[Tuple[str, Optional[str], str, Optional[str], int]]:
    """
    Làm mượt toàn cục 2 chiều & khóa cứng danh tính cấp độ Tracklet trên một nửa sân đồng nhất
    (không bao giờ nối xuyên qua `H2_KICKOFF_FRAME = 71375`).
    Trả về tuple 5 phần tử `(players_json, ball_json, clock_json, lines_json, frame_idx)`
    để `UPDATE frames` giữ nguyên tuyệt đối cột `homography_json`.
    """
    if not window_rows:
        return []

    # Defensive split if caller passes rows spanning H2_KICKOFF_FRAME in a single batch
    has_h1 = any(int(r[0]) < H2_KICKOFF_FRAME for r in window_rows)
    has_h2 = any(int(r[0]) >= H2_KICKOFF_FRAME for r in window_rows)
    if has_h1 and has_h2:
        h1_rows = [r for r in window_rows if int(r[0]) < H2_KICKOFF_FRAME]
        h2_rows = [r for r in window_rows if int(r[0]) >= H2_KICKOFF_FRAME]
        out_h1 = _process_window_frames(h1_rows, carry_state=carry_state, fps=fps)
        _reset_carry_state_for_half(carry_state)
        out_h2 = _process_window_frames(h2_rows, carry_state=carry_state, fps=fps)
        return out_h1 + out_h2

    parsed_frames = []
    gk_raw_observations: List[Tuple[int, dict, int]] = []
    replay_cut_frames = set()

    # Determine nominal frame resolution from homography_json if available
    win_fw, win_fh = int(carry_state.get("frame_w", 1920)), int(carry_state.get("frame_h", 1080))
    for r in window_rows:
        if len(r) >= 6 and r[5]:
            win_fw, win_fh = _extract_frame_dims(r[5], win_fw, win_fh)
            break
    carry_state["frame_w"] = win_fw
    carry_state["frame_h"] = win_fh

    for row in window_rows:
        f_idx = int(row[0])
        pj_s, bj_s, cj_s, lj_s = row[1], row[2], row[3], row[4]
        hg_s = row[5] if len(row) >= 6 else None
        fw, fh = _extract_frame_dims(hg_s, win_fw, win_fh)
        u_min, u_max = U_MIN_RATIO * float(fw), U_MAX_RATIO * float(fw)
        v_min, v_max = V_MIN_RATIO * float(fh), V_MAX_RATIO * float(fh)

        try:
            plist = json.loads(pj_s) if pj_s else []
        except Exception:
            plist = []
        try:
            ball_parsed = json.loads(bj_s) if bj_s else None
        except Exception:
            ball_parsed = None
        try:
            clk = json.loads(cj_s) if cj_s else {}
            if not isinstance(clk, dict):
                clk = {}
        except Exception:
            clk = {}
        try:
            lines = json.loads(lj_s) if lj_s else None
        except Exception:
            lines = None

        f_half = 2 if f_idx >= H2_KICKOFF_FRAME else 1
        orig_is_cut = bool(clk.get("is_replay_cut", False))

        clean_outfield = []
        gk_candidates_in_frame: List[Tuple[float, dict]] = []

        if not orig_is_cut:
            for d in plist:
                if not isinstance(d, dict):
                    continue
                u_val = float(d.get("u", fw * 0.5))
                v_val = float(d.get("v", fh * 0.5))
                x_val = float(d.get("x", 52.5))
                y_val = float(d.get("y", 34.0))
                role_s = str(d.get("role", "player")).lower()
                team_i = int(d.get("team", 0))
                jersey_i = int(d.get("jersey", -1)) if str(d.get("jersey", "")).lstrip("-").isdigit() else -1
                slot_s = str(d.get("slot", "")).upper()

                if not (v_min <= v_val <= v_max and u_min <= u_val <= u_max):
                    continue

                is_gk_tag = (role_s == "goalkeeper") or (team_i == 0 and (jersey_i == 1 or slot_s == "GK"))
                own_goal_x = x_val if f_half == 1 else (PITCH_LENGTH - x_val)

                # Dedicated GK Spatial Gate for Barça #1 (own_goal_x <= 22.0m, 14.0 <= y <= 54.0)
                if is_gk_tag and _is_inside_gk_spatial_gate(x_val, y_val, f_half):
                    if team_i == 0 or (role_s == "goalkeeper" and own_goal_x <= 16.5 and 18.0 <= y_val <= 50.0):
                        # Lower score = stronger GK match (prefer explicit goalkeeper role & closer to own goal)
                        gk_score = (
                            (0.0 if role_s == "goalkeeper" else 3.0)
                            + (0.0 if jersey_i == 1 else 1.5)
                            + own_goal_x * 0.45
                            + abs(y_val - 34.0) * 0.15
                        )
                        gk_candidates_in_frame.append((gk_score, dict(d)))
                        continue

                # Non-GK / outfield player pitch bounds (never drop real outfield players mistakenly tagged #1)
                if not (1.0 <= x_val <= (PITCH_LENGTH - 1.0) and 1.8 <= y_val <= (PITCH_WIDTH - 1.8)):
                    continue

                d_clean = dict(d)
                if team_i == 0 and (jersey_i == 1 or slot_s == "GK" or role_s == "goalkeeper"):
                    # Prevent #1 from ever leaking into midfield — demote to outfield candidate
                    d_clean["role"] = "player"
                    d_clean["slot"] = "BARCA"
                    d_clean["jersey"] = -1
                clean_outfield.append(d_clean)

        if gk_candidates_in_frame:
            gk_candidates_in_frame.sort(key=lambda item: item[0])
            gk_raw_observations.append((f_idx, gk_candidates_in_frame[0][1], f_half))

        total_detected_in_frame = len(clean_outfield) + (1 if gk_candidates_in_frame else 0)
        is_cut_frame = orig_is_cut or (total_detected_in_frame < 5)
        if is_cut_frame:
            replay_cut_frames.add(f_idx)

        clean_ball = _sanitize_ball_xy(ball_parsed, is_replay_cut=is_cut_frame)

        parsed_frames.append({
            "frame_idx": f_idx,
            "frame_w": fw,
            "frame_h": fh,
            "players": [] if is_cut_frame else clean_outfield,
            "ball": clean_ball,
            "clock": clk,
            "lines": lines,
            "orig_is_cut": orig_is_cut,
        })

    # ------------------------------------------------------------------
    # BƯỚC 0: LÀM MƯỢT ĐỘC LẬP CHO THỦ MÔN JOAN GARCÍA (#1)
    # ------------------------------------------------------------------
    gk_by_frame = _smooth_gk_observations(
        gk_raw_observations,
        replay_cut_frames=replay_cut_frames,
        carry_state=carry_state,
        fps=fps,
    )

    # ------------------------------------------------------------------
    # BƯỚC 1: NỐI QUỸ ĐẠO VẬT LÝ (SPATIAL TRACKLET LINKING TRÊN TỌA ĐỘ (u, v))
    # ------------------------------------------------------------------
    next_tracklet_id = int(carry_state.get("next_tid", 1))
    active_tracklets: Dict[int, dict] = {}
    tracklet_history: Dict[int, List[Tuple[int, dict]]] = defaultdict(list)

    first_f = parsed_frames[0]["frame_idx"]
    for prev_tid, p_meta in dict(carry_state.get("tail_tracklets", {})).items():
        if (first_f - int(p_meta["last_f"])) <= 8:
            active_tracklets[int(prev_tid)] = dict(p_meta)

    for item in parsed_frames:
        fi = item["frame_idx"]
        dets = item["players"]
        px_scale = float(item["frame_w"]) / 1920.0

        expired = [tid for tid, meta in active_tracklets.items() if (fi - meta["last_f"]) > 8]
        for tid in expired:
            active_tracklets.pop(tid, None)

        if not dets:
            continue

        for team_val in (0, 1):
            team_dets = [d for d in dets if int(d.get("team", 0)) == team_val]
            team_active = [tid for tid, meta in active_tracklets.items() if meta["team"] == team_val]

            matched_det_indices = set()
            if team_dets and team_active:
                cost = np.full((len(team_active), len(team_dets)), 1e6, dtype=np.float64)
                for r_i, tid in enumerate(team_active):
                    meta = active_tracklets[tid]
                    dt_f = max(1, fi - meta["last_f"])
                    pred_u = meta["u"] + meta.get("vu", 0.0) * dt_f
                    pred_v = meta["v"] + meta.get("vv", 0.0) * dt_f
                    max_jump_px = (36.0 + dt_f * 13.5) * px_scale
                    for c_i, d in enumerate(team_dets):
                        du = float(d.get("u", item["frame_w"] * 0.5)) - pred_u
                        dv = float(d.get("v", item["frame_h"] * 0.5)) - pred_v
                        dist_px = math.hypot(du, dv)
                        if dist_px <= max_jump_px:
                            cost[r_i, c_i] = dist_px

                row_ind, col_ind = linear_sum_assignment(cost)
                for r_i, c_i in zip(row_ind, col_ind):
                    if cost[r_i, c_i] < 1e5:
                        tid = team_active[r_i]
                        d = team_dets[c_i]
                        old_meta = active_tracklets[tid]
                        dt_f = max(1, fi - old_meta["last_f"])
                        nu = float(d.get("u", item["frame_w"] * 0.5))
                        nv = float(d.get("v", item["frame_h"] * 0.5))
                        vu = float(np.clip((nu - old_meta["u"]) / dt_f, -12.0 * px_scale, 12.0 * px_scale))
                        vv = float(np.clip((nv - old_meta["v"]) / dt_f, -12.0 * px_scale, 12.0 * px_scale))

                        matched_det_indices.add(c_i)
                        active_tracklets[tid] = {
                            "last_f": fi,
                            "u": nu,
                            "v": nv,
                            "vu": 0.6 * old_meta.get("vu", 0.0) + 0.4 * vu,
                            "vv": 0.6 * old_meta.get("vv", 0.0) + 0.4 * vv,
                            "team": team_val,
                            "player_key": old_meta.get("player_key"),
                        }
                        tracklet_history[tid].append((fi, d))

            for c_i, d in enumerate(team_dets):
                if c_i not in matched_det_indices:
                    tid = next_tracklet_id
                    next_tracklet_id += 1
                    active_tracklets[tid] = {
                        "last_f": fi,
                        "u": float(d.get("u", item["frame_w"] * 0.5)),
                        "v": float(d.get("v", item["frame_h"] * 0.5)),
                        "vu": 0.0,
                        "vv": 0.0,
                        "team": team_val,
                        "player_key": None,
                    }
                    tracklet_history[tid].append((fi, d))

    # ------------------------------------------------------------------
    # BƯỚC 2: LỌC NHIỄU NGẮN (< 4 FRAMES), NỘI SUY KHOẢNG TRỐNG & LÀM MƯỢT 2 CHIỀU
    # ------------------------------------------------------------------
    smoothed_tracklets: Dict[int, dict] = {}
    frames_by_idx: Dict[int, List[dict]] = defaultdict(list)
    prev_tid_map = dict(carry_state.get("tid_to_player_key", {}))

    for tid, seq in tracklet_history.items():
        if len(seq) < 4 and tid not in prev_tid_map:
            continue

        seq.sort(key=lambda x: x[0])
        team_val = int(seq[0][1].get("team", 0))

        dense_seq: List[Tuple[int, dict]] = []
        for idx_s in range(len(seq)):
            f_cur, d_cur = seq[idx_s]
            dense_seq.append((f_cur, dict(d_cur)))
            if idx_s + 1 < len(seq):
                f_next, d_next = seq[idx_s + 1]
                gap = f_next - f_cur
                if 1 < gap <= 6:
                    has_cut_in_gap = any((f_cur + st) in replay_cut_frames for st in range(1, gap))
                    if not has_cut_in_gap:
                        for step in range(1, gap):
                            alpha = step / float(gap)
                            d_mid = dict(d_cur)
                            for k in ("u", "v", "x", "y"):
                                v0 = float(d_cur.get(k, 0.0))
                                v1 = float(d_next.get(k, 0.0))
                                d_mid[k] = round(v0 + (v1 - v0) * alpha, 2)
                            if (
                                isinstance(d_cur.get("bbox"), list)
                                and len(d_cur["bbox"]) == 4
                                and isinstance(d_next.get("bbox"), list)
                                and len(d_next["bbox"]) == 4
                            ):
                                b0, b1 = d_cur["bbox"], d_next["bbox"]
                                d_mid["bbox"] = [round(b0[i] + (b1[i] - b0[i]) * alpha, 1) for i in range(4)]
                            dense_seq.append((f_cur + step, d_mid))

        us = _smooth_1d(np.array([float(d.get("u", win_fw * 0.5)) for _, d in dense_seq]), sigma=2.2)
        vs = _smooth_1d(np.array([float(d.get("v", win_fh * 0.5)) for _, d in dense_seq]), sigma=2.2)
        xs = _smooth_1d(np.array([float(d.get("x", 52.5)) for _, d in dense_seq]), sigma=2.2)
        ys = _smooth_1d(np.array([float(d.get("y", 34.0)) for _, d in dense_seq]), sigma=2.2)

        has_all_bbox = all(isinstance(d.get("bbox"), list) and len(d["bbox"]) == 4 for _, d in dense_seq)
        if has_all_bbox:
            bw_arr = _smooth_1d(np.array([float(d["bbox"][2]) for _, d in dense_seq]), sigma=2.8)
            bh_arr = _smooth_1d(np.array([float(d["bbox"][3]) for _, d in dense_seq]), sigma=2.8)

        if len(xs) >= 2:
            dx = np.gradient(xs)
            dy = np.gradient(ys)
            spd_raw = np.clip(np.hypot(dx, dy) * fps * 3.6, 0.0, 34.5)
            spds = np.round(_smooth_1d(spd_raw, sigma=2.5), 1)
        else:
            spds = np.full(len(xs), 8.5)

        start_f = dense_seq[0][0]
        end_f = dense_seq[-1][0]
        smoothed_tracklets[tid] = {
            "tid": tid,
            "team": team_val,
            "start_f": start_f,
            "end_f": end_f,
            "start_x": float(xs[0]),
            "start_y": float(ys[0]),
            "end_x": float(xs[-1]),
            "end_y": float(ys[-1]),
            "mean_x": float(np.mean(xs)),
            "mean_y": float(np.mean(ys)),
            "inherited_key": prev_tid_map.get(tid),
        }

        for i_pt, (f_val, d_obj) in enumerate(dense_seq):
            d_obj["id"] = int(tid)
            d_obj["team"] = team_val
            d_obj["u"] = round(float(us[i_pt]), 1)
            d_obj["v"] = round(float(vs[i_pt]), 1)
            d_obj["x"] = round(float(np.clip(xs[i_pt], 0.0, PITCH_LENGTH)), 2)
            d_obj["y"] = round(float(np.clip(ys[i_pt], 0.0, PITCH_WIDTH)), 2)
            d_obj["speed"] = float(spds[i_pt])
            if has_all_bbox:
                w_box = round(float(bw_arr[i_pt]), 1)
                h_box = round(float(bh_arr[i_pt]), 1)
                d_obj["bbox"] = [
                    round(float(us[i_pt] - w_box * 0.5), 1),
                    round(float(vs[i_pt] - h_box), 1),
                    w_box,
                    h_box,
                ]
            frames_by_idx[f_val].append(d_obj)

    # ------------------------------------------------------------------
    # BƯỚC 3: KHÓA DANH TÍNH CẤP ĐỘ TRACKLET (TRACKLET CONTINUITY PRIORITY)
    # ------------------------------------------------------------------
    barca_tracklets = sorted(
        [t for t in smoothed_tracklets.values() if t["team"] == 0],
        key=lambda t: (t["start_f"], -(t["end_f"] - t["start_f"])),
    )

    last_player_xy: Dict[int, Tuple[int, float, float]] = dict(carry_state.get("last_player_xy", {}))
    tid_assigned_key: Dict[int, int] = {}

    clusters: List[List[dict]] = []
    for tr in barca_tracklets:
        if not clusters or (tr["start_f"] - clusters[-1][0]["start_f"]) > 15:
            clusters.append([tr])
        else:
            clusters[-1].append(tr)

    for cl in clusters:
        cl_start = cl[0]["start_f"]
        cl_half = 2 if cl_start >= H2_KICKOFF_FRAME else 1
        cl_squad = [
            s for s in get_active_barca_squad(cl_start, half=cl_half, frame_w=win_fw, frame_h=win_fh)
            if s["slot"] != "GK" and s["jersey"] != 1
        ]
        if not cl_squad:
            continue

        cl_xs = [t["start_x"] for t in cl if 12.0 <= t["start_x"] <= 93.0]
        cl_ys = [t["start_y"] for t in cl]
        base_x = 45.0 if cl_half == 1 else 60.0
        sx_shift = float(np.clip(np.mean(cl_xs) - base_x, -26.0, 26.0)) if cl_xs else 0.0
        sy_shift = float(np.clip(np.mean(cl_ys) - 34.0, -10.0, 10.0)) if cl_ys else 0.0

        cost_m = np.zeros((len(cl), len(cl_squad)), dtype=np.float64)
        for i_t, tr in enumerate(cl):
            inh_raw = tr.get("inherited_key")
            inh_key = _remap_substituted_key(int(inh_raw), cl_start) if inh_raw is not None else None
            for j_s, sl in enumerate(cl_squad):
                p_key = sl["player_key"]
                ax = float(np.clip(sl["x"] + sx_shift, 4.0, PITCH_LENGTH - 4.0))
                ay = float(np.clip(sl["y"] + sy_shift, 4.0, PITCH_WIDTH - 4.0))
                dist_anchor = math.hypot((tr["start_x"] - ax) / PITCH_LENGTH * 1.25, (tr["start_y"] - ay) / PITCH_WIDTH)

                if p_key in last_player_xy and 0 < (tr["start_f"] - last_player_xy[p_key][0]) <= 250:
                    _, lx, ly = last_player_xy[p_key]
                    dist_last = math.hypot((tr["start_x"] - lx) / PITCH_LENGTH * 1.3, (tr["start_y"] - ly) / PITCH_WIDTH)
                    cost = 0.80 * dist_last + 0.20 * dist_anchor
                else:
                    cost = dist_anchor

                if inh_key == p_key:
                    cost -= 5.0

                cost_m[i_t, j_s] = cost

        r_ind, c_ind = linear_sum_assignment(cost_m)
        for r_i, c_i in zip(r_ind, c_ind):
            tr = cl[r_i]
            sl = cl_squad[c_i]
            p_key = sl["player_key"]
            tid_assigned_key[tr["tid"]] = p_key
            last_player_xy[p_key] = (tr["end_f"], tr["end_x"], tr["end_y"])

    # Cập nhật carry_state cho cửa sổ tiếp theo
    last_frame_idx = parsed_frames[-1]["frame_idx"]
    tail_tracklets = {}
    for tid, meta in active_tracklets.items():
        if (last_frame_idx - meta["last_f"]) <= 8:
            meta_copy = dict(meta)
            meta_copy["player_key"] = tid_assigned_key.get(tid)
            tail_tracklets[tid] = meta_copy

    carry_state["next_tid"] = next_tracklet_id
    carry_state["tail_tracklets"] = tail_tracklets
    carry_state["tid_to_player_key"] = tid_assigned_key
    carry_state["last_player_xy"] = last_player_xy

    # ------------------------------------------------------------------
    # BƯỚC 4: GÁN NHÃN CUỐI CÙNG CHO TỪNG FRAME, BẢO TOÀN #1 GK & 0 TRÙNG SỐ ÁO BARÇA
    # ------------------------------------------------------------------
    updates_out: List[Tuple[str, Optional[str], str, Optional[str], int]] = []
    last_lines = None

    for item in parsed_frames:
        fi = item["frame_idx"]
        f_players = frames_by_idx.get(fi, [])
        barca_p = [p for p in f_players if p["team"] == 0]
        rma_p = [p for p in f_players if p["team"] == 1]
        gk_obj = gk_by_frame.get(fi)

        f_half = 2 if fi >= H2_KICKOFF_FRAME else 1
        f_squad_map = {
            s["player_key"]: s
            for s in get_active_barca_squad(fi, half=f_half, frame_w=item["frame_w"], frame_h=item["frame_h"])
            if s["slot"] != "GK" and s["jersey"] != 1
        }

        total_present = len(f_players) + (1 if gk_obj is not None else 0)
        is_replay_cut = bool(item["orig_is_cut"]) or (total_present < 5)

        # Populate `is_replay_cut` on 100% of rows
        clk_obj = dict(item["clock"] or {})
        clk_obj["is_replay_cut"] = bool(is_replay_cut)

        assigned_barca: List[dict] = []
        used_keys_in_frame = set()
        used_barca_jerseys = set()

        if not is_replay_cut:
            # 1. Dedicated #1 GK (strictly verified by GK Spatial Gate & independent smoothing)
            if gk_obj is not None and _is_inside_gk_spatial_gate(float(gk_obj["x"]), float(gk_obj["y"]), f_half):
                assigned_barca.append(dict(gk_obj))
                used_keys_in_frame.add(1)
                used_barca_jerseys.add(1)

            # 2. Outfield FC Barcelona players (strictly zero duplicate Barça jerseys)
            for bp in barca_p:
                tid = int(bp["id"])
                raw_key = tid_assigned_key.get(tid)
                if raw_key is None:
                    continue
                p_key = _remap_substituted_key(int(raw_key), fi)
                if p_key not in f_squad_map or p_key in used_keys_in_frame:
                    continue
                sl = f_squad_map[p_key]
                j_num = int(sl["jersey"])
                if j_num in used_barca_jerseys:
                    continue
                used_keys_in_frame.add(p_key)
                used_barca_jerseys.add(j_num)

                p_out = dict(bp)
                p_out["jersey"] = j_num
                p_out["number"] = str(j_num)
                p_out["player_name"] = sl["name"]
                p_out["label"] = f"#{j_num} {sl['short']}"
                p_out["full_label"] = f"ID:{j_num} {sl['name']}"
                p_out["slot"] = sl["slot"]
                p_out["role"] = "player"
                p_out["rating"] = sl["rating"]
                assigned_barca.append(p_out)

        assigned_rma: List[dict] = []
        if not is_replay_cut:
            rma_sorted = sorted(rma_p, key=lambda r: abs(float(r.get("y", 34.0)) - 34.0))[:11]
            for rp in rma_sorted:
                rm = dict(rp)
                rm["jersey"] = (int(rm["id"]) % 30) + 1
                rm["number"] = str(rm["jersey"])
                rm["player_name"] = ""
                rm["label"] = f"#{rm['jersey']}"
                rm["full_label"] = "Real Madrid"
                rm["slot"] = "RMA"
                rm["role"] = "player"
                assigned_rma.append(rm)

        final_players = assigned_barca + assigned_rma
        final_ball = None if is_replay_cut else item["ball"]

        if is_replay_cut:
            lines_payload = None
        else:
            outfield_barca = [p for p in assigned_barca if p.get("role") != "goalkeeper"]
            if (fi % 3 == 0 or last_lines is None) and len(outfield_barca) >= 5:
                df_f = pd.DataFrame([
                    {"track_id": p["jersey"], "team": 0, "role": p["role"], "pitch_x": p["x"], "pitch_y": p["y"]}
                    for p in assigned_barca
                ])
                def_side = "left" if f_half == 1 else "right"
                l_info = compute_formation_lines(df_f, team=0, defends=def_side)
                if l_info is not None:
                    last_lines = {
                        "def_line": l_info["def_line_xy"].round(2).tolist(),
                        "mid_line": (
                            l_info["def_line_xy"].round(2).tolist()
                            if l_info["mid_line_xy"] is None
                            else l_info["mid_line_xy"].round(2).tolist()
                        ),
                        "att_line": l_info["att_line_xy"].round(2).tolist(),
                        "gap_poly": l_info["gap_polygon_xy"].round(2).tolist() if l_info["gap_polygon_xy"] is not None else None,
                        "def_mid_gap_m": float(l_info["def_mid_gap_m"]),
                        "mid_att_gap_m": float(l_info["mid_att_gap_m"]),
                        "exposed": bool(l_info["is_midfield_exposed"]),
                    }
            lines_payload = last_lines if last_lines is not None else item["lines"]

        updates_out.append((
            json.dumps(final_players, ensure_ascii=False),
            json.dumps(final_ball) if final_ball is not None else None,
            json.dumps(clk_obj, ensure_ascii=False),
            json.dumps(lines_payload) if lines_payload is not None else None,
            fi,
        ))

    return updates_out


def smooth_and_lock_database(db_path: Path = DEFAULT_DB_PATH, window_size: int = 1500) -> None:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if not db_path.exists():
        print(f"[!] Không tìm thấy file database: {db_path}")
        return

    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    cur = conn.cursor()

    existing_cols = {row[1] for row in cur.execute("PRAGMA table_info(frames);").fetchall()}
    has_homog_col = "homography_json" in existing_cols

    cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
    row = cur.fetchone()
    total_rows = int(row[0] or 0)
    min_f = int(row[1] or 0)
    max_f = int(row[2] or 0)

    if total_rows == 0:
        print("[!] Database hiện đang trống.")
        conn.close()
        return

    print(
        f"🚀 Bắt đầu làm mượt 2 chiều & khóa danh tính Zero-Drop cho {total_rows:,} frames ({min_f}..{max_f}) "
        f"| homography_json={'PRESERVED' if has_homog_col else 'N/A'}..."
    )
    t0 = time.time()
    processed = 0
    opening_dict = {}
    carry_state: Dict[str, object] = {
        "next_tid": 1,
        "tail_tracklets": {},
        "tid_to_player_key": {},
        "last_player_xy": {},
        "gk_tail": None,
        "frame_w": 1920,
        "frame_h": 1080,
    }
    prev_half_seen: Optional[int] = None

    select_sql = (
        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json, homography_json "
        "FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;"
        if has_homog_col
        else "SELECT frame_idx, players_json, ball_json, clock_json, lines_json, NULL "
        "FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;"
    )

    for w_start in range(min_f, max_f + 1, window_size):
        w_end = w_start + window_size
        cur.execute(select_sql, (w_start, w_end))
        w_rows = cur.fetchall()
        if not w_rows:
            continue

        # Split cleanly across H2_KICKOFF_FRAME = 71375 if this window straddles halftime
        sub_batches = []
        h1_part = [r for r in w_rows if int(r[0]) < H2_KICKOFF_FRAME]
        h2_part = [r for r in w_rows if int(r[0]) >= H2_KICKOFF_FRAME]
        if h1_part:
            sub_batches.append((1, h1_part))
        if h2_part:
            sub_batches.append((2, h2_part))

        homog_by_fi = {int(r[0]): r[5] for r in w_rows if len(r) >= 6 and r[5]}
        all_updates: List[Tuple[str, Optional[str], str, Optional[str], int]] = []

        for batch_half, batch_rows in sub_batches:
            if prev_half_seen is not None and batch_half != prev_half_seen:
                _reset_carry_state_for_half(carry_state)
            updates = _process_window_frames(batch_rows, carry_state=carry_state, fps=25.0)
            all_updates.extend(updates)
            prev_half_seen = batch_half

        if all_updates:
            # STRICT: Never overwrite `homography_json` during UPDATE frames
            cur.executemany(
                "UPDATE frames SET players_json = ?, ball_json = ?, clock_json = ?, lines_json = ? WHERE frame_idx = ?;",
                all_updates,
            )
            conn.commit()

            if w_start < 500:
                for pj_s, bj_s, cj_s, lj_s, fi in all_updates:
                    if fi < 500:
                        hg_raw = homog_by_fi.get(fi)
                        opening_dict[str(fi)] = {
                            "players": json.loads(pj_s),
                            "ball": json.loads(bj_s) if bj_s else None,
                            "clock": json.loads(cj_s),
                            "mu_lines": json.loads(lj_s) if lj_s else None,
                            "homography": json.loads(hg_raw) if hg_raw else None,
                        }

        processed += len(w_rows)
        _print_smooth_progress(processed, total_rows, "Đang làm mượt & khóa danh tính", t0)

    print()
    if opening_dict:
        OPENING_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
        OPENING_JSON_PATH.write_text(json.dumps(opening_dict, ensure_ascii=False), encoding="utf-8")
        print(f"✅ Đã cập nhật {OPENING_JSON_PATH} ({len(opening_dict)} frames đầu siêu mượt)!")

    conn.close()
    print(f"🎉 Hoàn tất làm mượt {total_rows:,} frames trong {time.time() - t0:.1f}s!")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="TactiVision Global Trajectory Smoother & Zero-Drop Identity Locker")
    parser.add_argument("--db-path", type=str, default=str(DEFAULT_DB_PATH), help="Path to SQLite tracking DB")
    parser.add_argument("--window-size", type=int, default=1500, help="Frame window size per smoothing pass")
    args = parser.parse_args()
    smooth_and_lock_database(Path(args.db_path), window_size=args.window_size)