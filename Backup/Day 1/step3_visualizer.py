"""
BƯỚC 3 - TÔ MÀU (Tactical Visualization với mplsoccer & Seaborn KDE Plot):
Sử dụng tọa độ 2D (X, Y) trên sa bàn đã biến đổi từ Bước 2 để:
1. Vẽ bản đồ nhiệt (KDE Heatmap) mượt mà lên sa bàn sân bóng chuẩn bằng `mplsoccer.Pitch` + `seaborn`.
2. Vẽ sơ đồ vị trí trung bình (Average Position / Tactical Map) của các cầu thủ theo ID.
3. Vẽ Radar 2D (Minimap Bird's-Eye View) đè trực tiếp lên video truyền hình theo thời gian thực.
"""

from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import cv2
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from mplsoccer import Pitch

from config import PITCH_LENGTH, PITCH_WIDTH
from step1_tracker import TrackedPlayer


class TacticalVisualizer:
    """
    Bộ công cụ vẽ Heatmap trên sa bàn `mplsoccer` và Radar 2D thời gian thực.
    """

    def __init__(
        self,
        pitch_color: str = "#1a212b",
        line_color: str = "#d0d6df",
        cmap: str = "YlOrRd",
    ):
        self.pitch_color = pitch_color
        self.line_color = line_color
        self.cmap = cmap
        # Lịch sử di chuyển 2D của từng cầu thủ để vẽ đuôi quỹ đạo (trail) trên radar
        self.trails_2d: Dict[int, List[Tuple[float, float]]] = defaultdict(list)

    def plot_player_kde_heatmap(
        self,
        df: pd.DataFrame,
        track_id: int,
        output_path: str,
        title: Optional[str] = None,
    ) -> str:
        """
        Vẽ KDE Heatmap chuyên nghiệp cho 1 cầu thủ cụ thể (theo `track_id`)
        bằng `mplsoccer.Pitch` kết hợp `pitch.kdeplot` (bọc bên ngoài `seaborn.kdeplot`).
        """
        player_df = df[df["track_id"] == track_id].copy()
        if len(player_df) < 5:
            raise ValueError(f"Cầu thủ ID={track_id} có quá ít dữ liệu điểm ({len(player_df)} điểm) để vẽ KDE Plot.")

        x = player_df["pitch_x"].to_numpy()
        y = player_df["pitch_y"].to_numpy()

        # Khởi tạo sa bàn chuẩn Old Trafford (105 x 68m) của mplsoccer
        # line_zorder=2 giúp vạch vôi sân bóng nổi lên trên lớp màu nhiệt KDE
        pitch = Pitch(
            pitch_type="custom",
            pitch_length=PITCH_LENGTH,
            pitch_width=PITCH_WIDTH,
            pitch_color=self.pitch_color,
            line_color=self.line_color,
            line_zorder=2,
            linewidth=1.8,
        )
        fig, ax = pitch.draw(figsize=(12, 8))
        fig.set_facecolor(self.pitch_color)

        # Vẽ KDE Heatmap bằng mplsoccer (sử dụng seaborn.kdeplot dưới nền)
        pitch.kdeplot(
            x,
            y,
            ax=ax,
            fill=True,
            levels=100,
            thresh=0.04,
            cut=4,
            cmap=self.cmap,
            alpha=0.82,
            zorder=1,
        )

        # Vẽ thêm đường quỹ đạo di chuyển mờ & vị trí trung bình (Average Position)
        pitch.plot(x, y, ax=ax, color="#ffffff", linewidth=1.0, alpha=0.35, zorder=3)
        avg_x, avg_y = float(np.mean(x)), float(np.mean(y))
        pitch.scatter(
            [avg_x],
            [avg_y],
            ax=ax,
            s=380,
            color="#00f5d4",
            edgecolors="#ffffff",
            linewidth=2.5,
            zorder=4,
            label=f"Vị trí TB ({avg_x:.1f}, {avg_y:.1f})",
        )
        ax.text(
            avg_x,
            avg_y,
            str(track_id),
            color="#000000",
            fontsize=11,
            fontweight="bold",
            ha="center",
            va="center",
            zorder=5,
        )

        # Tính quãng đường di chuyển trên hệ mét 105x68m
        diffs = np.sqrt(np.diff(x) ** 2 + np.diff(y) ** 2)
        # Lọc bỏ các bước nhảy nhiễu bất thường (> 3m/frame)
        valid_dist_m = float(np.sum(diffs[diffs < 3.0]))

        header_title = title or f"BẢN ĐỒ NHIỆT (KDE HEATMAP) - CẦU THỦ ID #{track_id}"
        subtitle = (
            f"Số frame xuất hiện: {len(player_df)} frames  |  "
            f"Tọa độ trung bình: ({avg_x:.1f}m, {avg_y:.1f}m)  |  "
            f"Quãng đường ước tính: {valid_dist_m:.1f} m"
        )
        ax.set_title(header_title, color="#ffffff", fontsize=16, fontweight="bold", pad=22)
        ax.text(PITCH_LENGTH / 2.0, -3.5, subtitle, color="#b0bac9", fontsize=11, ha="center", va="center")

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=220, bbox_inches="tight", facecolor=fig.get_facecolor())
        plt.close(fig)
        return output_path

    def plot_team_overview_heatmap(
        self,
        df: pd.DataFrame,
        output_path: str,
        top_n_players: int = 12,
    ) -> str:
        """
        Vẽ tổng hợp 2 bảng trên cùng 1 ảnh:
        - Bên trái: Bản đồ nhiệt KDE tổng thể của toàn bộ cầu thủ trên sân.
        - Bên phải: Sơ đồ vị trí trung bình (Average Tactical Positions) của các cầu thủ xuất hiện nhiều nhất.
        """
        pitch = Pitch(
            pitch_type="custom",
            pitch_length=PITCH_LENGTH,
            pitch_width=PITCH_WIDTH,
            pitch_color=self.pitch_color,
            line_color=self.line_color,
            line_zorder=2,
            linewidth=1.5,
        )
        fig, axs = pitch.draw(nrows=1, ncols=2, figsize=(18, 7.5))
        fig.set_facecolor(self.pitch_color)

        # 1. Trái: KDE Heatmap toàn đội / toàn trận
        x_all = df["pitch_x"].to_numpy()
        y_all = df["pitch_y"].to_numpy()
        pitch.kdeplot(
            x_all,
            y_all,
            ax=axs[0],
            fill=True,
            levels=100,
            thresh=0.03,
            cut=4,
            cmap="magma",
            alpha=0.85,
            zorder=1,
        )
        axs[0].set_title(
            "1. BẢN ĐỒ NHIỆT TỔNG THỂ (MATCH KDE HEATMAP)",
            color="#ffffff",
            fontsize=13,
            fontweight="bold",
            pad=12,
        )

        # 2. Phải: Vị trí trung bình + Vùng hoạt động của Top N cầu thủ
        counts = df.groupby("track_id").size().sort_values(ascending=False)
        top_ids = counts.head(top_n_players).index.tolist()
        palette = sns.color_palette("husl", len(top_ids))

        for idx, tid in enumerate(top_ids):
            sub = df[df["track_id"] == tid]
            mx, my = float(sub["pitch_x"].mean()), float(sub["pitch_y"].mean())
            color_hex = palette[idx]

            # Vẽ đám mây điểm mờ của từng cầu thủ
            pitch.scatter(
                sub["pitch_x"],
                sub["pitch_y"],
                ax=axs[1],
                s=12,
                color=color_hex,
                alpha=0.20,
                zorder=2,
            )
            # Vẽ nút vị trí trung bình
            pitch.scatter(
                [mx],
                [my],
                ax=axs[1],
                s=420,
                color=color_hex,
                edgecolors="#ffffff",
                linewidth=2.0,
                zorder=4,
            )
            axs[1].text(
                mx,
                my,
                str(tid),
                color="#000000",
                fontsize=9.5,
                fontweight="bold",
                ha="center",
                va="center",
                zorder=5,
            )

        axs[1].set_title(
            f"2. SƠ ĐỒ VỊ TRÍ TRUNG BÌNH (TOP {len(top_ids)} TRACKED IDs)",
            color="#ffffff",
            fontsize=13,
            fontweight="bold",
            pad=12,
        )

        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(output_path, dpi=220, bbox_inches="tight", facecolor=fig.get_facecolor())
        plt.close(fig)
        return output_path

    def draw_bird_eye_minimap_on_frame(
        self,
        frame: np.ndarray,
        players: List[TrackedPlayer],
        highlight_player_id: Optional[int] = None,
        minimap_w: int = 360,
        minimap_h: int = 240,
    ) -> np.ndarray:
        """
        Vẽ sa bàn 2D (Bird's-Eye View Minimap) ở góc dưới-giữa khung hình video
        giống giao diện game FIFA / EA Sports FC để đối chiếu trực tiếp với Bước 2.
        """
        out = frame.copy()
        fh, fw = out.shape[:2]

        # Tạo canvas sa bàn 2D
        board = np.zeros((minimap_h, minimap_w, 3), dtype=np.uint8)
        board[:] = (36, 48, 28)  # Màu cỏ tối trên radar (BGR)

        pad = 12
        inner_w = minimap_w - 2 * pad
        inner_h = minimap_h - 2 * pad

        def to_px(px_2d: float, py_2d: float) -> Tuple[int, int]:
            u = int(pad + (px_2d / PITCH_LENGTH) * inner_w)
            v = int(pad + (py_2d / PITCH_WIDTH) * inner_h)
            return (np.clip(u, 0, minimap_w - 1), np.clip(v, 0, minimap_h - 1))

        # Vẽ đường biên sân, vạch giữa sân, vòng tròn trung tâm & 2 vòng cấm địa
        line_col = (210, 220, 210)
        cv2.rectangle(board, to_px(0, 0), to_px(120, 80), line_col, 1, cv2.LINE_AA)
        cv2.line(board, to_px(60, 0), to_px(60, 80), line_col, 1, cv2.LINE_AA)
        center_px = to_px(60, 40)
        radius_px = int((10.0 / PITCH_LENGTH) * inner_w)
        cv2.circle(board, center_px, radius_px, line_col, 1, cv2.LINE_AA)
        cv2.rectangle(board, to_px(0, 18), to_px(18, 62), line_col, 1, cv2.LINE_AA)
        cv2.rectangle(board, to_px(102, 18), to_px(120, 62), line_col, 1, cv2.LINE_AA)

        # Vẽ từng cầu thủ và vệt di chuyển (trail) lên sa bàn 2D
        for p in players:
            if p.pitch_xy is None:
                continue
            self.trails_2d[p.track_id].append(p.pitch_xy)
            if len(self.trails_2d[p.track_id]) > 45:
                self.trails_2d[p.track_id].pop(0)

            is_target = highlight_player_id is not None and p.track_id == highlight_player_id
            dot_color = (0, 255, 255) if is_target else (80, 230, 120)

            # Vẽ đuôi quỹ đạo
            trail_pts = [to_px(tx, ty) for tx, ty in self.trails_2d[p.track_id]]
            if len(trail_pts) >= 2:
                cv2.polylines(
                    board,
                    [np.array(trail_pts, dtype=np.int32)],
                    isClosed=False,
                    color=dot_color,
                    thickness=2 if is_target else 1,
                    lineType=cv2.LINE_AA,
                )

            pt = to_px(p.pitch_xy[0], p.pitch_xy[1])
            cv2.circle(board, pt, 6 if is_target else 4, dot_color, -1, cv2.LINE_AA)
            cv2.circle(board, pt, 6 if is_target else 4, (255, 255, 255), 1, cv2.LINE_AA)

        # Ghép Minimap vào góc dưới-giữa của khung hình chính với độ trong suốt (alpha blend)
        x_offset = (fw - minimap_w) // 2
        y_offset = fh - minimap_h - 16
        roi = out[y_offset : y_offset + minimap_h, x_offset : x_offset + minimap_w]
        blended = cv2.addWeighted(roi, 0.22, board, 0.78, 0)
        out[y_offset : y_offset + minimap_h, x_offset : x_offset + minimap_w] = blended
        cv2.rectangle(
            out,
            (x_offset, y_offset),
            (x_offset + minimap_w, y_offset + minimap_h),
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )

        return out

    def render_mplsoccer_passing_and_xt_png(
        self,
        analytics: dict,
        mode: str = "passing_xt",
        period_label: str = "TOÀN TRẬN 90 PHÚT",
        highlight_pid: Optional[int] = None,
    ) -> bytes:
        """
        Kết xuất đồ họa chiến thuật chuẩn Opta / The Athletic bằng `mplsoccer.Pitch` (105x68m)
        và lưới `socceraction.xthreat` (16x12):
          - `mode == 'passing'`: Mạng lưới Chuyền bóng & Cự ly Phối hợp (`pitch.lines` + `pitch.scatter`).
          - `mode == 'xt'`: Lưới Đe dọa Khung thành `xT` 16x12 (`pitch.heatmap` + thông số xT từng ô).
          - `mode == 'passing_xt'`: Kết hợp nền lưới `xT` 16x12 (`socceraction`) + Mạng lưới Chuyền bóng (`mplsoccer`).
        Trả về buffer PNG (bytes) tốc độ cao cho Web UI.
        """
        import io
        import matplotlib
        matplotlib.use("Agg")

        pitch = Pitch(
            pitch_type="custom",
            pitch_length=PITCH_LENGTH,
            pitch_width=PITCH_WIDTH,
            pitch_color="#111923",
            line_color="#d8e2ef",
            line_zorder=2,
            linewidth=1.6,
        )
        fig, ax = pitch.draw(figsize=(10.5, 6.8))
        fig.set_facecolor("#0d131a")

        # 1. Vẽ lớp Lưới Expected Threat (xT 16x12 từ socceraction) bằng pitch.heatmap()
        if mode in ("xt", "passing_xt"):
            grid_key = "mu_xt_grid" if mode == "passing_xt" else "base_xt_grid"
            xt_mat = np.asarray(analytics.get(grid_key) or analytics.get("base_xt_grid"), dtype=np.float64)
            if xt_mat.ndim == 2 and xt_mat.size > 0:
                ny, nx = xt_mat.shape
                x_edges = np.linspace(0.0, PITCH_LENGTH, nx + 1)
                y_edges = np.linspace(0.0, PITCH_WIDTH, ny + 1)
                stat_bin = {
                    "statistic": xt_mat,
                    "x_grid": np.broadcast_to(x_edges[None, :], (ny + 1, nx + 1)),
                    "y_grid": np.broadcast_to(y_edges[:, None], (ny + 1, nx + 1)),
                }
                pitch.heatmap(
                    stat_bin,
                    ax=ax,
                    cmap="inferno" if mode == "xt" else "magma",
                    alpha=0.78 if mode == "xt" else 0.48,
                    edgecolor="#ffffff18",
                    lw=0.4,
                    zorder=1,
                )
                if mode == "xt":
                    # Hiển thị giá trị xT trực tiếp trên các ô nguy hiểm ở 1/3 sân đối phương
                    dx_c = PITCH_LENGTH / nx
                    dy_c = PITCH_WIDTH / ny
                    for r_i in range(ny):
                        for c_i in range(nx):
                            val = float(xt_mat[r_i, c_i])
                            if val >= 0.025 or c_i >= 10:
                                cx = (c_i + 0.5) * dx_c
                                cy = (r_i + 0.5) * dy_c
                                ax.text(
                                    cx,
                                    cy,
                                    f"{val:.2f}",
                                    color="#ffffff" if val >= 0.08 else "#ffd166",
                                    fontsize=6.5,
                                    fontweight="bold",
                                    ha="center",
                                    va="center",
                                    zorder=3,
                                )

        # 2. Vẽ Mạng lưới Chuyền bóng & Vị trí Trung bình (Passing Network) bằng mplsoccer pitch.lines & pitch.scatter
        nodes = analytics.get("nodes", [])
        edges = analytics.get("edges", [])
        if mode in ("passing", "passing_xt") and nodes:
            for e in edges:
                w = float(e.get("weight", 0.3))
                is_hl = highlight_pid is not None and (e["source"] == highlight_pid or e["target"] == highlight_pid)
                lw = (1.2 + 5.2 * w) * (1.25 if is_hl else 1.0)
                alpha_l = min(0.95, (0.28 + 0.62 * w) * (1.2 if is_hl else 1.0))
                col_l = "#00f5d4" if is_hl else ("#ffe500" if w >= 0.55 else "#7dd3fc")
                pitch.lines(
                    e["x1"],
                    e["y1"],
                    e["x2"],
                    e["y2"],
                    ax=ax,
                    lw=lw,
                    color=col_l,
                    alpha=alpha_l,
                    zorder=3,
                )

            xs = [n["x"] for n in nodes]
            ys = [n["y"] for n in nodes]
            sizes = [max(260, min(720, 220 + n.get("xt_total", 0.1) * 420)) for n in nodes]
            colors = [
                "#ffe500" if (highlight_pid is not None and n["pid"] == highlight_pid) else "#da291c"
                for n in nodes
            ]
            edge_cols = [
                "#00f5d4" if (highlight_pid is not None and n["pid"] == highlight_pid) else "#ffffff"
                for n in nodes
            ]
            pitch.scatter(
                xs,
                ys,
                s=sizes,
                color=colors,
                edgecolors=edge_cols,
                linewidth=2.2,
                ax=ax,
                zorder=4,
            )
            for n in nodes:
                is_sel = highlight_pid is not None and n["pid"] == highlight_pid
                ax.text(
                    n["x"],
                    n["y"],
                    str(n["jersey"]),
                    color="#000000" if is_sel else "#ffffff",
                    fontsize=9.5,
                    fontweight="bold",
                    ha="center",
                    va="center",
                    zorder=5,
                )
                ax.text(
                    n["x"],
                    n["y"] - 3.0,
                    f"{n['label']} ({n['xt_total']:.2f} xT)",
                    color="#fff5cc" if is_sel else "#e2e8f0",
                    fontsize=7.2,
                    fontweight="bold",
                    ha="center",
                    va="center",
                    zorder=5,
                    bbox=dict(boxstyle="round,pad=0.18", facecolor="#0d131acc", edgecolor="none"),
                )

        # Tiêu đề & chú thích hướng tấn công
        xt_sum = analytics.get("team_xt_summary", {})
        mode_titles = {
            "passing_xt": "MPLSOCCER PASSING NETWORK + SOCCERACTION xT (16×12)",
            "passing": "MPLSOCCER TACTICAL PASSING & PROXIMITY NETWORK",
            "xt": "SOCCERACTION EXPECTED THREAT (xT 16×12 VALUE SURFACE)",
        }
        header = f"{mode_titles.get(mode, mode_titles['passing_xt'])} · {period_label}"
        sub = (
            f"Man United Attack: Left ➔ Right (0➔105m)  |  "
            f"Team Total xT: {xt_sum.get('total_xt', 0.0):.2f}  |  "
            f"Top Threat: {xt_sum.get('top_creator', 'N/A')} ({xt_sum.get('top_creator_xt', 0.0):.2f} xT)"
        )
        ax.set_title(header, color="#ffffff", fontsize=12.5, fontweight="bold", pad=14)
        ax.text(PITCH_LENGTH / 2.0, 70.6, sub, color="#94a3b8", fontsize=9.0, ha="center", va="center")

        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=165, bbox_inches="tight", facecolor=fig.get_facecolor())
        plt.close(fig)
        return buf.getvalue()
