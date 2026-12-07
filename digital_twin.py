"""
DIGITAL TWIN PITCH - Sa bàn số hóa 2D chuẩn sân Old Trafford (105.0 x 68.0m, render bằng OpenCV thời gian thực):
  - Lưới chiến thuật 5 Hành lang dọc (5 Vertical Channels: Wing & Half-Spaces) + 3 Khu vực ngang.
  - Dây nối 3 tuyến Man United (Hàng thủ - Tuyến giữa - Hàng công) + Cảnh báo 'Lỗ hổng tuyến giữa' (Midfield Gap).
  - Chấm tròn cầu thủ kèm tên & số áo Man United (#8 Bruno, #37 Mainoo, #6 Martinez...).
  - Đa giác lồi (Convex Hull) từng đội + Lớp phủ Heatmap tức thời.
"""

from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pandas as pd

from config import (
    FIVE_VERTICAL_CHANNELS_Y,
    PITCH_LENGTH,
    PITCH_WIDTH,
    TEAM_COLORS_BGR,
    TEAM_NAMES,
    THREE_HORIZONTAL_ZONES_X,
)
from step4_analytics import compute_formation_lines, outfield_xy, team_shape


class PitchCanvas:
    def __init__(self, height: int = 720):
        self.h = int(height)
        self.margin = int(self.h * 0.05)
        self.scale = (self.h - 2 * self.margin) / PITCH_WIDTH
        self.w = int(PITCH_LENGTH * self.scale + 2 * self.margin)
        self._base = self._draw_pitch()

    def to_px(self, x: float, y: float) -> Tuple[int, int]:
        return int(round(self.margin + x * self.scale)), int(round(self.margin + y * self.scale))

    def _draw_lines(self, img: np.ndarray, show_channels: bool = True) -> None:
        c, t = (235, 235, 235), max(1, int(self.h / 360))
        P = self.to_px
        L, W = PITCH_LENGTH, PITCH_WIDTH  # 105.0 x 68.0m
        cx, cy = L / 2.0, W / 2.0         # (52.5, 34.0)

        # Vẽ lưới 5 hành lang dọc (Half-Spaces) & 3 khu vực ngang bằng nét mờ chiến thuật
        if show_channels:
            grid_col = (48, 102, 52)
            for y_ch in FIVE_VERTICAL_CHANNELS_Y[1:-1]:
                p0, p1 = P(0.0, y_ch), P(L, y_ch)
                cv2.line(img, p0, p1, grid_col, 1, cv2.LINE_AA)
            for x_z in THREE_HORIZONTAL_ZONES_X[1:-1]:
                p0, p1 = P(x_z, 0.0), P(x_z, W)
                cv2.line(img, p0, p1, grid_col, 1, cv2.LINE_AA)

        # Đường biên sân & vạch giữa sân (105 x 68m)
        cv2.rectangle(img, P(0, 0), P(L, W), c, t, cv2.LINE_AA)
        cv2.line(img, P(cx, 0), P(cx, W), c, t, cv2.LINE_AA)
        cv2.circle(img, P(cx, cy), int(9.15 * self.scale), c, t, cv2.LINE_AA)
        cv2.circle(img, P(cx, cy), max(2, t + 1), c, -1, cv2.LINE_AA)

        # Vòng cấm địa 16m50 (rộng 40.32m -> y: 13.84..54.16), khu 5m50 (y: 24.84..43.16), chấm 11m & cung chữ D
        for sx, sgn in ((0.0, 1.0), (L, -1.0)):
            cv2.rectangle(img, P(sx, 13.84), P(sx + sgn * 16.5, 54.16), c, t, cv2.LINE_AA)
            cv2.rectangle(img, P(sx, 24.84), P(sx + sgn * 5.5, 43.16), c, t, cv2.LINE_AA)
            cv2.circle(img, P(sx + sgn * 11.0, cy), max(2, t + 1), c, -1, cv2.LINE_AA)
            r = int(9.15 * self.scale)
            a0, a1 = (-53.13, 53.13) if sgn == 1.0 else (126.87, 233.13)
            cv2.ellipse(img, P(sx + sgn * 11.0, cy), (r, r), 0, a0, a1, c, t, cv2.LINE_AA)

    def _draw_pitch(self) -> np.ndarray:
        img = np.zeros((self.h, self.w, 3), np.uint8)
        img[:] = (28, 72, 30)
        stripes = 14
        for i in range(stripes):
            if i % 2 == 0:
                x0, _ = self.to_px(i * PITCH_LENGTH / stripes, 0)
                x1, _ = self.to_px((i + 1) * PITCH_LENGTH / stripes, 0)
                y0, y1 = self.to_px(0, 0)[1], self.to_px(0, PITCH_WIDTH)[1]
                img[y0:y1, x0:x1] = (34, 84, 36)
        self._draw_lines(img, show_channels=True)
        return img

    def base(self) -> np.ndarray:
        return self._base.copy()

    def overlay_heatmap(self, img: np.ndarray, grid: np.ndarray, alpha: float = 0.85) -> np.ndarray:
        x0, y0 = self.to_px(0, 0)
        x1, y1 = self.to_px(PITCH_LENGTH, PITCH_WIDTH)
        g = cv2.resize(grid.astype(np.float32), (x1 - x0, y1 - y0), interpolation=cv2.INTER_CUBIC)
        g = np.clip(g, 0, 1)
        color = cv2.applyColorMap((g * 255).astype(np.uint8), cv2.COLORMAP_JET)
        a = (np.clip(g * 1.6 - 0.08, 0, 1) * alpha)[..., None]
        roi = img[y0:y1, x0:x1].astype(np.float32)
        img[y0:y1, x0:x1] = (roi * (1 - a) + color.astype(np.float32) * a).astype(np.uint8)
        self._draw_lines(img, show_channels=True)
        return img

    def render(
        self,
        frame_df: pd.DataFrame,
        ball_xy: Optional[Tuple[float, float]] = None,
        trails: Optional[Dict[int, List[Tuple[float, float]]]] = None,
        show_hull: bool = True,
        show_ids: bool = True,
        highlight_id: Optional[int] = None,
        defends: Optional[Dict[int, str]] = None,
        heat_grid: Optional[np.ndarray] = None,
        title: Optional[str] = None,
        player_names: Optional[Dict[int, Dict[str, str]]] = None,
        show_formation_lines: bool = True,
    ) -> np.ndarray:
        img = self.base()
        if heat_grid is not None:
            img = self.overlay_heatmap(img, heat_grid)
        defends = defends or {0: "left", 1: "right"}
        player_names = player_names or {}
        r = max(5, int(self.h * 0.014))

        # --- 1. Convex hull + chỉ số
        info_lines = []
        if show_hull:
            overlay = img.copy()
            for team in (0, 1):
                xy = outfield_xy(frame_df, team)
                s = team_shape(xy, defends.get(team, "left"))
                if s is None:
                    continue
                pts = np.array([self.to_px(*p) for p in s["hull"]], np.int32)
                col = TEAM_COLORS_BGR[team]
                cv2.fillPoly(overlay, [pts], col)
                info_lines.append(
                    (
                        team,
                        f"{TEAM_NAMES[team]}: Area {s['area_m2']:.0f}m2 | W {s['width_m']:.0f}m | "
                        f"D {s['depth_m']:.0f}m | Backline {s['back_line_m']:.0f}m",
                    )
                )
            img = cv2.addWeighted(overlay, 0.18, img, 0.82, 0)
            for team in (0, 1):
                s = team_shape(outfield_xy(frame_df, team), defends.get(team, "left"))
                if s is not None:
                    pts = np.array([self.to_px(*p) for p in s["hull"]], np.int32)
                    cv2.polylines(img, [pts], True, TEAM_COLORS_BGR[team], 2, cv2.LINE_AA)

        # --- 2. Dây nối 3 tuyến của Man United (team == 0) & Cảnh báo Lỗ hổng tuyến giữa trên Sa bàn 2D
        if show_formation_lines and not frame_df.empty:
            lines_info = compute_formation_lines(frame_df, team=0, defends=defends.get(0, "left"))
            if lines_info is not None:
                if lines_info["gap_polygon_xy"] is not None:
                    gap_px = np.array([self.to_px(*p) for p in lines_info["gap_polygon_xy"]], dtype=np.int32)
                    gap_ov = img.copy()
                    is_exp = lines_info["is_midfield_exposed"]
                    g_col = (30, 30, 245) if is_exp else (0, 210, 255)
                    cv2.fillPoly(gap_ov, [gap_px], g_col)
                    img = cv2.addWeighted(gap_ov, 0.25 if is_exp else 0.12, img, 0.75 if is_exp else 0.88, 0)

                for line_key, line_col in (
                    ("def_line_xy", (60, 80, 255)),
                    ("mid_line_xy", (0, 230, 255)),
                    ("att_line_xy", (255, 255, 255)),
                ):
                    pts_2d = lines_info[line_key]
                    if len(pts_2d) >= 2:
                        pts_px = np.array([self.to_px(*p) for p in pts_2d], dtype=np.int32)
                        cv2.polylines(img, [pts_px], False, line_col, 2, cv2.LINE_AA)

                gap_val = lines_info["def_mid_gap_m"]
                status_str = "EXPOSED!" if lines_info["is_midfield_exposed"] else "OK"
                info_lines.insert(0, (0, f"MU Midfield Gap (Def-Mid): {gap_val:.1f}m [{status_str}]"))

        # --- 3. Vệt di chuyển (Trails)
        if trails:
            for tid, path in trails.items():
                if len(path) < 2:
                    continue
                row = frame_df[frame_df["track_id"] == tid]
                team = int(row["team"].iloc[0]) if len(row) else 9
                cv2.polylines(
                    img,
                    [np.array([self.to_px(*p) for p in path], np.int32)],
                    False,
                    TEAM_COLORS_BGR.get(team, TEAM_COLORS_BGR[9]),
                    1,
                    cv2.LINE_AA,
                )

        # --- 4. Cầu thủ, Thủ môn & Trọng tài
        for row in frame_df.itertuples():
            tid = int(row.track_id)
            team_int = int(row.team)
            col = TEAM_COLORS_BGR.get(team_int, TEAM_COLORS_BGR[9])
            c = self.to_px(row.pitch_x, row.pitch_y)
            if row.role == "referee" or team_int == -1:
                d = r + 1
                diamond = np.array([[c[0], c[1] - d], [c[0] + d, c[1]], [c[0], c[1] + d], [c[0] - d, c[1]]], np.int32)
                cv2.fillPoly(img, [diamond], TEAM_COLORS_BGR[-1], cv2.LINE_AA)
                cv2.polylines(img, [diamond], True, (0, 0, 0), 1, cv2.LINE_AA)
                continue

            rad = r + (1 if team_int == 0 else 0)
            cv2.circle(img, c, rad, col, -1, cv2.LINE_AA)
            edge = (0, 255, 255) if highlight_id == tid else (255, 255, 255)
            cv2.circle(
                img,
                c,
                rad + (2 if highlight_id == tid else 0),
                edge,
                2 if (row.role == "goalkeeper" or team_int == 0) else 1,
                cv2.LINE_AA,
            )

            # Hiển thị số áo / tên cầu thủ MU trực tiếp trên sa bàn
            p_info = player_names.get(tid)
            if p_info and team_int == 0:
                num_str = p_info.get("number", "")
                if num_str:
                    (nw, nh), _ = cv2.getTextSize(num_str, cv2.FONT_HERSHEY_SIMPLEX, 0.33, 1)
                    cv2.putText(img, num_str, (c[0] - nw // 2, c[1] + nh // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.33, (255, 255, 255), 1, cv2.LINE_AA)
                if show_ids or highlight_id == tid:
                    tag = p_info.get("short", p_info.get("label", f"#{tid}"))
                    cv2.putText(img, tag, (c[0] + rad + 3, c[1] + 3), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 240, 200), 1, cv2.LINE_AA)
            elif show_ids or highlight_id == tid or row.role == "goalkeeper":
                tag = f"GK{tid}" if row.role == "goalkeeper" else str(tid)
                cv2.putText(img, tag, (c[0] + rad + 2, c[1] - rad + 2), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (220, 220, 220), 1, cv2.LINE_AA)

        # --- 5. Quả bóng
        if ball_xy is not None and not np.isnan(ball_xy[0]):
            b = self.to_px(*ball_xy)
            cv2.circle(img, b, r, (0, 255, 255), -1, cv2.LINE_AA)
            cv2.circle(img, b, max(2, r - 2), (255, 255, 255), -1, cv2.LINE_AA)
            cv2.circle(img, b, r, (0, 0, 0), 1, cv2.LINE_AA)

        # --- 6. Tiêu đề & Hộp thông tin chiến thuật
        if title:
            cv2.putText(img, title, (self.margin, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
        y = self.h - self.margin - 8
        x = self.margin + 6
        if info_lines:
            box_h = 16 * len(info_lines) + 8
            x0, y0 = self.margin, max(0, self.h - self.margin - box_h)
            x1 = min(self.w, x0 + 580)
            roi = img[y0 : y0 + box_h, x0:x1]
            img[y0 : y0 + box_h, x0:x1] = (roi * 0.30).astype(np.uint8)
        for team, text in info_lines:
            cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.41, TEAM_COLORS_BGR[team], 1, cv2.LINE_AA)
            y -= 16
        return img


def build_trails(df: pd.DataFrame, frame_idx: int, length: int = 40) -> Dict[int, List[Tuple[float, float]]]:
    sub = df[(df["frame_idx"] <= frame_idx) & (df["frame_idx"] > frame_idx - length)]
    return {int(t): list(zip(g["pitch_x"], g["pitch_y"])) for t, g in sub.sort_values("frame_idx").groupby("track_id")}


def compose_side_by_side(frame: np.ndarray, twin: np.ndarray) -> np.ndarray:
    h = twin.shape[0]
    w = int(frame.shape[1] * h / frame.shape[0])
    left = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
    sep = np.full((h, 4, 3), 255, np.uint8)
    out = np.hstack([left, sep, twin])
    return out
