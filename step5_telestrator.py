"""
BƯỚC 5 - ĐỒ HỌA CHIẾN THUẬT TRÊN SÂN 3D & TACTICAL FREEZE-FRAME (Chuẩn K+ Phân Tích / Tifo / Sky Sports):
  1. Dây nối 3 tuyến phát sáng (3D Formation Line Links: Hàng thủ - Tuyến giữa - Hàng công của FC Barcelona)
     kèm thông số cự ly thực tế (mét) giữa từng cặp cầu thủ.
  2. Cảnh báo 'Lỗ hổng tuyến giữa' (Midfield Gap Polygon): Tô vùng cảnh báo bán trong suốt trên mặt cỏ
     giữa Hàng hậu vệ và Tuyến tiền vệ Barça khi cự ly bị kéo giãn (> 16.5m).
  3. Cột sáng Spotlight & Mũi tên hướng di chuyển (Tactical Run Vectors + Tốc độ tức thời km/h).
  4. Xuất ảnh / đoạn dừng hình 'Tactical Freeze-Frame' chuẩn kênh phân tích chiến thuật chuyên nghiệp.
"""

from typing import Dict, List, Optional, Tuple
import cv2
import numpy as np
import pandas as pd

from config import FIVE_VERTICAL_CHANNELS_Y, PITCH_LENGTH, PITCH_WIDTH, TEAM_COLORS_BGR
from step2_homography import PitchHomography
from step4_analytics import block_label, compute_formation_lines, outfield_xy, team_shape


def _draw_dashed_line(
    img: np.ndarray,
    pt1: Tuple[int, int],
    pt2: Tuple[int, int],
    color: Tuple[int, int, int],
    thickness: int = 2,
    dash_len: int = 10,
) -> None:
    dist = float(np.hypot(pt2[0] - pt1[0], pt2[1] - pt1[1]))
    if dist < 1.0:
        return
    n_dashes = max(1, int(dist // (dash_len * 2)))
    for i in range(n_dashes + 1):
        t0 = (i * 2 * dash_len) / dist
        t1 = min(1.0, ((i * 2 + 1) * dash_len) / dist)
        if t0 >= 1.0:
            break
        p0 = (int(pt1[0] + (pt2[0] - pt1[0]) * t0), int(pt1[1] + (pt2[1] - pt1[1]) * t0))
        p1 = (int(pt1[0] + (pt2[0] - pt1[0]) * t1), int(pt1[1] + (pt2[1] - pt1[1]) * t1))
        cv2.line(img, p0, p1, color, thickness, cv2.LINE_AA)


def render_broadcast_telestrator(
    frame: np.ndarray,
    frame_df: pd.DataFrame,
    homography: Optional[PitchHomography] = None,
    mu_defends: str = "left",
    player_names: Optional[Dict[int, Dict[str, str]]] = None,
    trails_2d: Optional[Dict[int, List[Tuple[float, float]]]] = None,
    instant_speeds: Optional[Dict[Tuple[int, int], float]] = None,
    show_line_links: bool = True,
    show_midfield_gap: bool = True,
    show_halfspaces_3d: bool = False,
    spotlight_tids: Optional[List[int]] = None,
    dim_background: float = 0.0,
) -> np.ndarray:
    """
    Vẽ lớp đồ họa phân tích chiến thuật 3D (Broadcast Telestrator) trực tiếp lên khung hình video gốc:
      - `dim_background`: 0.0 (video bình thường) -> 0.35 (làm tối nhẹ mặt sân khi xuất Freeze-Frame để nổi bật đồ họa).
      - `show_halfspaces_3d`: Chiếu ngược 2 hành lang trong (Left/Right Half-Space) lên mặt cỏ 3D.
      - `show_midfield_gap`: Tô vùng không gian giữa Hàng thủ & Tuyến tiền vệ Barça, đổi màu Đỏ cảnh báo khi > 16.5m.
      - `show_line_links`: Vẽ dây nối Hàng thủ, Tuyến giữa và Hàng công Barça kèm khoảng cách (m).
      - `spotlight_tids`: Chiếu cột sáng dọc (Spotlight Beam) và vận tốc (km/h) vào các cầu thủ tâm điểm.
    """
    out = frame.copy()
    if dim_background > 0.01:
        out = (out.astype(np.float32) * (1.0 - dim_background)).astype(np.uint8)

    if frame_df.empty:
        return out

    player_names = player_names or {}
    spotlight_tids = spotlight_tids or []
    instant_speeds = instant_speeds or {}

    # 1. Chiếu ngược 2 đường Half-Space chuẩn (Y = 13.84m..24.84m và 43.16m..54.16m) lên mặt cỏ nếu bật
    if show_halfspaces_3d and homography is not None:
        hs_overlay = out.copy()
        for y_top, y_bot in ((13.84, 24.84), (43.16, 54.16)):
            poly_2d = np.array([[0.0, y_top], [PITCH_LENGTH, y_top], [PITCH_LENGTH, y_bot], [0.0, y_bot]], dtype=np.float32)
            poly_img = homography.pitch_to_image(poly_2d).astype(np.int32)
            cv2.fillPoly(hs_overlay, [poly_img], (255, 220, 80))
        out = cv2.addWeighted(hs_overlay, 0.10, out, 0.90, 0)
        for y_line in FIVE_VERTICAL_CHANNELS_Y[1:-1]:
            pts_2d = np.array([[0.0, y_line], [PITCH_LENGTH, y_line]], dtype=np.float32)
            pts_img = homography.pitch_to_image(pts_2d).astype(np.int32)
            _draw_dashed_line(out, tuple(pts_img[0]), tuple(pts_img[1]), (220, 220, 220), 1, 14)

    # 2. Phân tách 3 tuyến của FC BARCELONA (team == 0) và vẽ vùng khoảng trống + dây nối tuyến
    lines_info = compute_formation_lines(frame_df, team=0, defends=mu_defends)
    by_tid = {int(r.track_id): r for r in frame_df.itertuples()}

    if lines_info is not None:
        def_tids = [t for t in lines_info["def_tids"] if t in by_tid]
        mid_tids = [t for t in lines_info["mid_tids"] if t in by_tid]
        att_tids = [t for t in lines_info["att_tids"] if t in by_tid]

        def_uv = [(int(by_tid[t].foot_u), int(by_tid[t].foot_v)) for t in def_tids]
        mid_uv = [(int(by_tid[t].foot_u), int(by_tid[t].foot_v)) for t in mid_tids]
        att_uv = [(int(by_tid[t].foot_u), int(by_tid[t].foot_v)) for t in att_tids]

        # 2a. Vùng khoảng trống giữa Hàng thủ và Tuyến tiền vệ Barça (Midfield Gap Polygon)
        if show_midfield_gap and len(def_uv) >= 2 and len(mid_uv) >= 2:
            gap_uv = np.array(def_uv + mid_uv[::-1], dtype=np.int32)
            gap_overlay = out.copy()
            is_exposed = lines_info["is_midfield_exposed"]
            fill_col = (35, 35, 240) if is_exposed else (0, 200, 255)
            alpha_gap = 0.28 if is_exposed else 0.16
            cv2.fillPoly(gap_overlay, [gap_uv], fill_col)
            out = cv2.addWeighted(gap_overlay, alpha_gap, out, 1.0 - alpha_gap, 0)

            _draw_dashed_line(out, def_uv[0], mid_uv[0], fill_col, 2, 10)
            _draw_dashed_line(out, def_uv[-1], mid_uv[-1], fill_col, 2, 10)

            cx = int(np.mean(gap_uv[:, 0]))
            cy = int(np.mean(gap_uv[:, 1]))
            gap_m = lines_info["def_mid_gap_m"]
            status_txt = "EXPOSED!" if is_exposed else "COMPACT"
            badge_txt = f"DEF-MID GAP: {gap_m:.1f}m [{status_txt}]"
            (tw, th), _ = cv2.getTextSize(badge_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.52, 2)
            cv2.rectangle(out, (cx - tw // 2 - 8, cy - th - 6), (cx + tw // 2 + 8, cy + 8), (15, 15, 20), -1)
            cv2.rectangle(out, (cx - tw // 2 - 8, cy - th - 6), (cx + tw // 2 + 8, cy + 8), fill_col, 2)
            cv2.putText(
                out,
                badge_txt,
                (cx - tw // 2, cy + 2),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.52,
                (255, 255, 255) if is_exposed else (0, 230, 255),
                2,
                cv2.LINE_AA,
            )

        # 2b. Vẽ dây nối 3 tuyến của FC Barcelona trên mặt cỏ (Blaugrana + Gold Line Links)
        if show_line_links:
            line_specs = [
                (def_tids, def_uv, (152, 77, 0), (0, 215, 255)),     # Hàng thủ Barça: Xanh Blaugrana viền Vàng
                (mid_tids, mid_uv, (0, 215, 255), (255, 255, 255)),  # Tuyến giữa Barça: Vàng Kim viền Trắng
                (att_tids, att_uv, (68, 0, 165), (255, 255, 255)),   # Hàng công Barça: Đỏ Garnet viền Trắng
            ]
            for tids_line, uv_line, main_col, glow_col in line_specs:
                if len(uv_line) < 2:
                    continue
                pts_arr = np.array(uv_line, dtype=np.int32)
                cv2.polylines(out, [pts_arr], False, glow_col, 5, cv2.LINE_AA)
                cv2.polylines(out, [pts_arr], False, main_col, 2, cv2.LINE_AA)

                for idx in range(len(tids_line) - 1):
                    r1, r2 = by_tid[tids_line[idx]], by_tid[tids_line[idx + 1]]
                    dist_m = float(np.hypot(r1.pitch_x - r2.pitch_x, r1.pitch_y - r2.pitch_y))
                    mx = (uv_line[idx][0] + uv_line[idx + 1][0]) // 2
                    my = (uv_line[idx][1] + uv_line[idx + 1][1]) // 2
                    d_txt = f"{dist_m:.1f}m"
                    (dw, dh), _ = cv2.getTextSize(d_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.40, 1)
                    cv2.rectangle(out, (mx - dw // 2 - 3, my - dh - 2), (mx + dw // 2 + 3, my + 4), (20, 20, 25), -1)
                    cv2.putText(out, d_txt, (mx - dw // 2, my + 1), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (255, 255, 255), 1, cv2.LINE_AA)

    # 3. Vẽ mũi tên hướng chạy (Run Vector) & Cột sáng Spotlight cho các cầu thủ tâm điểm
    for r in frame_df.itertuples():
        tid = int(r.track_id)
        if getattr(r, "role", "") == "goalkeeper" or getattr(r, "jersey", 0) == 1:
            continue
        is_spot = tid in spotlight_tids
        if not is_spot and int(r.team) != 0:
            continue

        u, v = int(r.foot_u), int(r.foot_v)
        if trails_2d and homography is not None and tid in trails_2d and len(trails_2d[tid]) >= 6:
            path = trails_2d[tid]
            p_prev = np.array(path[-6], dtype=np.float64)
            p_curr = np.array([r.pitch_x, r.pitch_y], dtype=np.float64)
            disp = p_curr - p_prev
            step_m = float(np.linalg.norm(disp))
            if step_m >= 0.65:
                unit_v = disp / step_m
                p_future = p_curr + unit_v * min(4.2, step_m * 2.2)
                uv_pair = homography.pitch_to_image(np.array([p_curr, p_future], dtype=np.float32)).astype(np.int32)
                arrow_col = (0, 255, 255) if is_spot else (180, 240, 255)
                cv2.arrowedLine(out, tuple(uv_pair[0]), tuple(uv_pair[1]), arrow_col, 2, cv2.LINE_AA, tipLength=0.28)

        if is_spot:
            beam_overlay = out.copy()
            beam_w = 24
            top_y = max(0, v - 140)
            beam_poly = np.array(
                [[u - beam_w // 2, top_y], [u + beam_w // 2, top_y], [u + beam_w, v], [u - beam_w, v]],
                dtype=np.int32,
            )
            cv2.fillPoly(beam_overlay, [beam_poly], (0, 255, 255))
            out = cv2.addWeighted(beam_overlay, 0.22, out, 0.78, 0)
            cv2.ellipse(out, (u, v), (28, 12), 0, 0, 360, (0, 255, 255), 2, cv2.LINE_AA)

            sp_kmh = instant_speeds.get((int(r.frame_idx), tid), float(getattr(r, "speed_kmh", 0.0) or 0.0))
            p_info = player_names.get(tid, {})
            name_str = p_info.get("label", f"FCB #{tid}")
            sp_txt = f"{name_str} | {sp_kmh:.1f} km/h"
            (sw, sh), _ = cv2.getTextSize(sp_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.48, 1)
            top_tag_y = max(25, v - 82)
            cv2.rectangle(out, (u - sw // 2 - 5, top_tag_y - sh - 4), (u + sw // 2 + 5, top_tag_y + 5), (0, 0, 0), -1)
            cv2.rectangle(out, (u - sw // 2 - 5, top_tag_y - sh - 4), (u + sw // 2 + 5, top_tag_y + 5), (0, 255, 255), 1)
            cv2.putText(out, sp_txt, (u - sw // 2, top_tag_y), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 255), 1, cv2.LINE_AA)

    # 4. Thanh HUD Chiến thuật FC Barcelona ở góc trên video (Broadcast Scorebug Style)
    mu_xy = outfield_xy(frame_df, 0)
    mu_shape = team_shape(mu_xy, mu_defends) if len(mu_xy) >= 4 else None
    hud_overlay = out.copy()
    cv2.rectangle(hud_overlay, (10, 10), (760, 46), (18, 18, 24), -1)
    cv2.rectangle(hud_overlay, (10, 10), (18, 46), TEAM_COLORS_BGR[0], -1)
    out = cv2.addWeighted(hud_overlay, 0.78, out, 0.22, 0)

    if mu_shape is not None and lines_info is not None:
        gap_val = lines_info["def_mid_gap_m"]
        hud_text = (
            f"BARCA TACTICAL AI  |  DEF-MID GAP: {gap_val:.1f}m  |  "
            f"WIDTH: {mu_shape['width_m']:.0f}m  |  BACKLINE: {mu_shape['back_line_m']:.0f}m"
        )
    else:
        hud_text = "BARCA TACTICAL AI  |  SPOTIFY CAMP NOU 105x68m"
    cv2.putText(out, hud_text, (26, 33), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (255, 255, 255), 1, cv2.LINE_AA)

    return out
