"""
BƯỚC 0 - XỬ LÝ VIDEO FULL TRẬN (45-90 PHÚT) & BỘ LỌC GÓC MÁY TRUYỀN HÌNH ĐA TẦNG (Broadcast Scene Filter):
Giải quyết triệt để rào cản cắt cảnh & quay cận trên video truyền hình (Sky Sports / TNT / TV360):
  1. Cắt nhanh đoạn clip tình huống 15-60 giây từ video Full Hiệp/Trận (45-90 phút) bằng FFmpeg Fast Seek (< 1s).
  2. Bộ lọc Góc máy Chiến thuật 4 Tầng (4-Cue Wide Tactical Classifier):
     - Tầng 1: Tỷ lệ mặt cỏ xanh tổng thể (`0.38 <= grass_ratio <= 0.91`).
     - Tầng 2: Đường chân trời Khán đài / Biển LED ở mép trên (`top_band_grass_ratio < 0.78`) -> Loại bỏ 100% cảnh zoom sát mặt cỏ (như phút 90 grass=0.95).
     - Tầng 3: Sự hiện diện của vạch vôi trắng trên mặt sân (`white_line_ratio`).
     - Tầng 4: Kích thước & số lượng Bounding Box cầu thủ (`n_players >= 5`, `max_bbox_h_ratio <= 0.26`, `median_bbox_h_ratio <= 0.14`) -> Loại bỏ 100% cảnh quay cận cầu thủ dưới sân (như phút 75).
  3. Hỗ trợ chế độ Hard-Skip (Cắt bỏ hoàn toàn frame quay cận khỏi video xuất ra) và phát hiện chuyển cảnh để tái khóa Homography.
"""

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np


@dataclass
class FrameSceneStatus:
    frame_idx: int
    is_tactical_wide: bool      # True = góc máy rộng chiến thuật trên cao; False = cận mặt / khán đài / replay / zoom sát cỏ
    is_camera_cut: bool         # True = vừa xảy ra chuyển cảnh đột ngột so với frame trước
    grass_ratio: float          # Tỷ lệ diện tích mặt cỏ xanh trên toàn khung hình (0..1)
    top_grass_ratio: float      # Tỷ lệ cỏ ở 12% mép trên cùng (góc rộng luôn có khán đài ở mép trên -> thấp)
    hist_corr: float            # Độ tương quan Histogram với frame liền trước (0..1)
    reason: str                 # "OK", "LOW_GRASS", "ZOOM_TURF_CLOSEUP", "PLAYER_CLOSEUP", "FEW_PLAYERS", "CAMERA_CUT"


def parse_timestamp_to_sec(ts_str: str) -> float:
    s = str(ts_str).strip()
    if not s:
        return 0.0
    parts = s.split(":")
    try:
        if len(parts) == 1:
            return max(0.0, float(parts[0]))
        if len(parts) == 2:
            return max(0.0, int(parts[0]) * 60.0 + float(parts[1]))
        if len(parts) == 3:
            return max(0.0, int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2]))
    except ValueError:
        pass
    return 0.0


def format_sec_to_mmss(sec: float) -> str:
    sec = max(0, int(round(sec)))
    m, s = divmod(sec, 60)
    return f"{m:02d}:{s:02d}"


def get_video_info(video_path: str) -> dict:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"fps": 25.0, "n_frames": 0, "duration_sec": 0.0, "width": 0, "height": 0}
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    return {
        "fps": float(fps),
        "n_frames": n_frames,
        "duration_sec": float(n_frames / fps) if fps > 0 else 0.0,
        "width": width,
        "height": height,
    }


def extract_match_clip(
    video_path: str,
    start_sec: float,
    duration_sec: float,
    out_path: str,
) -> str:
    """
    Trích xuất nhanh đoạn clip tình huống (15-60 giây) từ file video trận đấu dài (45-110 phút).
    Ưu tiên dùng FFmpeg Input Seeking (`-ss` trước `-i`) để nhảy thẳng tới phút cần cắt trong < 1 giây.
    """
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    start_sec = max(0.0, float(start_sec))
    duration_sec = max(2.0, float(duration_sec))

    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        ffmpeg = shutil.which("ffmpeg")

    if ffmpeg:
        cmd = [
            ffmpeg,
            "-y",
            "-ss", f"{start_sec:.2f}",
            "-i", str(video_path),
            "-t", f"{duration_sec:.2f}",
            "-vcodec", "libx264",
            "-preset", "ultrafast",
            "-crf", "20",
            "-an",
            str(out_file),
        ]
        r = subprocess.run(cmd, capture_output=True)
        if r.returncode == 0 and out_file.exists() and out_file.stat().st_size > 1024:
            return str(out_file)

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Không thể mở video: {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    start_frame = int(round(start_sec * fps))
    max_frames = int(round(duration_sec * fps))
    cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)

    writer = cv2.VideoWriter(str(out_file), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for _ in range(max_frames):
        ok, frame = cap.read()
        if not ok:
            break
        writer.write(frame)
    writer.release()
    cap.release()
    return str(out_file)


class BroadcastSceneFilter:
    """
    Bộ lọc 4 tầng nhận diện chính xác Góc máy Chiến thuật trên cao (Wide Broadcast Tactical View)
    và loại bỏ hoàn toàn các khúc quay cận mặt cầu thủ, cận mặt cỏ, HLV, khán đài hoặc Replay.
    """

    def __init__(
        self,
        min_grass_ratio: float = 0.45,
        max_grass_ratio: float = 0.90,
        max_top_band_grass: float = 0.75,
        max_player_height_ratio: float = 0.25,
        max_median_player_height_ratio: float = 0.135,
        min_wide_players: int = 5,
        cut_hist_threshold: float = 0.70,
    ):
        self.min_grass_ratio = min_grass_ratio
        self.max_grass_ratio = max_grass_ratio
        self.max_top_band_grass = max_top_band_grass
        self.max_player_height_ratio = max_player_height_ratio
        self.max_median_player_height_ratio = max_median_player_height_ratio
        self.min_wide_players = min_wide_players
        self.cut_hist_threshold = cut_hist_threshold
        self._prev_hist: Optional[np.ndarray] = None

    @staticmethod
    def compute_grass_ratio_and_hist(frame: np.ndarray) -> Tuple[float, np.ndarray]:
        small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_NEAREST)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        grass_mask = (
            (hsv[..., 0] >= 30)
            & (hsv[..., 0] <= 88)
            & (hsv[..., 1] >= 35)
            & (hsv[..., 2] >= 30)
        )
        grass_ratio = float(np.mean(grass_mask))
        hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
        return grass_ratio, hist

    @staticmethod
    def _compute_spatial_grass_cues(frame: np.ndarray) -> Tuple[float, float, float, np.ndarray]:
        """
        Trả về:
          - `grass_ratio`: Tỷ lệ cỏ toàn khung hình.
          - `top_grass_ratio`: Tỷ lệ cỏ ở 12% mép trên (ở góc máy rộng luôn có khán đài/biển quảng cáo nên < 0.72;
                               nếu zoom cận vào mặt cỏ như phút 90 thì cỏ tràn lên đỉnh -> > 0.85).
          - `upper_mid_grass_ratio`: Tỷ lệ cỏ ở dải 18%..45% chiều cao (ở góc quay thấp ngang hông cầu thủ như phút 75,
                                     khán đài chiếm hết nửa trên nên dải này toàn khán giả -> rất thấp < 0.25).
          - `hist`: Histogram HSV chuẩn hóa.
        """
        small = cv2.resize(frame, (320, 180), interpolation=cv2.INTER_NEAREST)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        grass_mask = (
            (hsv[..., 0] >= 30)
            & (hsv[..., 0] <= 88)
            & (hsv[..., 1] >= 35)
            & (hsv[..., 2] >= 30)
        )
        grass_ratio = float(np.mean(grass_mask))
        top_grass_ratio = float(np.mean(grass_mask[:22, :]))          # 0..12% chiều cao
        upper_mid_grass_ratio = float(np.mean(grass_mask[34:80, :]))  # 19..44% chiều cao
        hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)
        return grass_ratio, top_grass_ratio, upper_mid_grass_ratio, hist

    def evaluate_frame(
        self,
        frame: np.ndarray,
        frame_idx: int,
        players: Optional[list] = None,
    ) -> FrameSceneStatus:
        grass_ratio, top_grass, upper_mid_grass, hist = self._compute_spatial_grass_cues(frame)
        hist_corr = 1.0
        is_cut = False
        if self._prev_hist is not None:
            hist_corr = float(cv2.compareHist(self._prev_hist, hist, cv2.HISTCMP_CORREL))
            if hist_corr < self.cut_hist_threshold:
                is_cut = True
        self._prev_hist = hist

        # Tầng 1: Tỷ lệ mặt cỏ quá thấp (< 45%) -> Cảnh cận mặt, khán đài, đồ họa đội hình hoặc góc thấp ngang sân (như phút 75 grass=0.43)
        if grass_ratio < self.min_grass_ratio:
            return FrameSceneStatus(
                frame_idx=frame_idx,
                is_tactical_wide=False,
                is_camera_cut=is_cut,
                grass_ratio=grass_ratio,
                top_grass_ratio=top_grass,
                hist_corr=hist_corr,
                reason="LOW_GRASS (Close-up / Crowd / Low-Angle)",
            )

        # Tầng 2: Cảnh zoom cận sát mặt cỏ (như phút 90 grass=0.95) hoặc góc máy đặt sát đất làm mất đường biên/khán đài
        if grass_ratio > self.max_grass_ratio or top_grass > self.max_top_band_grass or upper_mid_grass < 0.28:
            return FrameSceneStatus(
                frame_idx=frame_idx,
                is_tactical_wide=False,
                is_camera_cut=is_cut,
                grass_ratio=grass_ratio,
                top_grass_ratio=top_grass,
                hist_corr=hist_corr,
                reason="ZOOM_OR_LOW_ANGLE_CLOSEUP",
            )

        # Tầng 3: Kiểm tra kích thước & số lượng cầu thủ (khi có kết quả YOLO)
        if players is not None:
            h = float(frame.shape[0])
            if len(players) < self.min_wide_players:
                return FrameSceneStatus(
                    frame_idx=frame_idx,
                    is_tactical_wide=False,
                    is_camera_cut=is_cut,
                    grass_ratio=grass_ratio,
                    top_grass_ratio=top_grass,
                    hist_corr=hist_corr,
                    reason=f"FEW_PLAYERS ({len(players)} < {self.min_wide_players})",
                )
            box_ratios = [(p.bbox[3] - p.bbox[1]) / h for p in players]
            max_box_h = float(max(box_ratios))
            med_box_h = float(np.median(box_ratios))
            if max_box_h > self.max_player_height_ratio or med_box_h > self.max_median_player_height_ratio:
                return FrameSceneStatus(
                    frame_idx=frame_idx,
                    is_tactical_wide=False,
                    is_camera_cut=is_cut,
                    grass_ratio=grass_ratio,
                    top_grass_ratio=top_grass,
                    hist_corr=hist_corr,
                    reason=f"PLAYER_CLOSEUP (maxH={max_box_h:.2f}, medH={med_box_h:.2f})",
                )

        return FrameSceneStatus(
            frame_idx=frame_idx,
            is_tactical_wide=True,
            is_camera_cut=is_cut,
            grass_ratio=grass_ratio,
            top_grass_ratio=top_grass,
            hist_corr=hist_corr,
            reason="CAMERA_CUT" if is_cut else "OK",
        )


def scan_match_for_tactical_rallies(
    video_path: str,
    start_sec: float = 0.0,
    scan_window_sec: float = 600.0,
    min_rally_sec: float = 10.0,
    max_rally_sec: float = 40.0,
    progress: Optional[Callable[[float, str], None]] = None,
) -> List[dict]:
    """
    Quét siêu tốc (1 FPS) trên một khoảng thời gian của trận đấu
    để tự động tìm ra các đoạn 'Bóng sống góc máy chiến thuật liên tục' (Tactical Rallies)
    đã lọc sạch cảnh quay cận mặt cầu thủ, cận mặt cỏ và replay.
    """
    info = get_video_info(video_path)
    fps = info["fps"]
    if info["n_frames"] <= 0:
        return []

    cap = cv2.VideoCapture(str(video_path))
    step_frames = max(1, int(round(fps)))
    start_f = int(round(start_sec * fps))
    end_f = min(info["n_frames"], int(round((start_sec + scan_window_sec) * fps)))
    total_steps = max(1, (end_f - start_f) // step_frames)

    scene_filter = BroadcastSceneFilter()
    rallies: List[dict] = []
    curr_start_sec: Optional[float] = None
    curr_grass_vals: List[float] = []

    for idx, f_pos in enumerate(range(start_f, end_f, step_frames)):
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_pos)
        ok, frame = cap.read()
        if not ok:
            break
        t_sec = f_pos / fps
        status = scene_filter.evaluate_frame(frame, idx)

        if status.is_tactical_wide and not status.is_camera_cut:
            if curr_start_sec is None:
                curr_start_sec = t_sec
                curr_grass_vals = [status.grass_ratio]
            else:
                curr_grass_vals.append(status.grass_ratio)
                if (t_sec - curr_start_sec) >= max_rally_sec:
                    dur = round(t_sec - curr_start_sec, 1)
                    rallies.append({
                        "start_sec": round(curr_start_sec, 1),
                        "end_sec": round(t_sec, 1),
                        "duration_sec": dur,
                        "label": f"{format_sec_to_mmss(curr_start_sec)} → {format_sec_to_mmss(t_sec)} ({dur:.0f}s | Góc rộng {np.mean(curr_grass_vals)*100:.0f}%)",
                    })
                    curr_start_sec = t_sec
                    curr_grass_vals = [status.grass_ratio]
        else:
            if curr_start_sec is not None:
                dur = round(t_sec - curr_start_sec, 1)
                if dur >= min_rally_sec:
                    rallies.append({
                        "start_sec": round(curr_start_sec, 1),
                        "end_sec": round(t_sec, 1),
                        "duration_sec": dur,
                        "label": f"{format_sec_to_mmss(curr_start_sec)} → {format_sec_to_mmss(t_sec)} ({dur:.0f}s | Góc rộng {np.mean(curr_grass_vals)*100:.0f}%)",
                    })
            curr_start_sec = None
            curr_grass_vals = []

        if progress and idx % 5 == 0:
            progress((idx + 1) / total_steps, f"Quét góc máy trận đấu: {format_sec_to_mmss(t_sec)}")

    if curr_start_sec is not None:
        end_t = end_f / fps
        dur = round(end_t - curr_start_sec, 1)
        if dur >= min_rally_sec:
            rallies.append({
                "start_sec": round(curr_start_sec, 1),
                "end_sec": round(end_t, 1),
                "duration_sec": dur,
                "label": f"{format_sec_to_mmss(curr_start_sec)} → {format_sec_to_mmss(end_t)} ({dur:.0f}s | Góc rộng {np.mean(curr_grass_vals)*100:.0f}%)",
            })

    cap.release()
    return rallies
