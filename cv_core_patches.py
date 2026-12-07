# cv_core_patches.py
"""
4 bản vá lõi Computer Vision & Tactical Engine cho TactiVision:
  1. Giữ cầu thủ bám biên & nửa dưới gần camera (nới biên [-6, 111] x [-6, 74] + bbox theo chiều cao ảnh)
  2. Tách cứng Thủ môn/Trọng tài khỏi Convex Hull & phân loại màu áo CIE L*a*b* vùng thân áo + khóa đa số trượt
  3. Continuity-Aware Cleat Gate + Pitch Touchline Mask (diệt chấm trắng biển LED & giày trắng) + nội suy đoạn khuất ngắn
  4. Khóa Carrier theo vận tốc bóng cửa sổ 4-frame (diệt đường chuyền ma) + làm mượt EMA ma trận Homography lưu vào DB
"""

from collections import Counter, deque
import math
from typing import Any, Dict, List, Optional, Tuple
import cv2
import numpy as np

PITCH_W = 105.0
PITCH_H = 68.0


# ==============================================================================
# FIX 1: GIỮ CẦU THỦ NỬA DƯỚI SÂN & BÁM BIÊN
# ==============================================================================
def is_valid_player_bbox(bbox_xyxy: Tuple[float, float, float, float], img_h: int) -> bool:
    """Lọc bbox cầu thủ theo tỷ lệ chiều cao khung hình để không xóa cầu thủ đứng gần camera."""
    x1, y1, x2, y2 = bbox_xyxy
    w = max(0.0, x2 - x1)
    h = max(0.0, y2 - y1)
    if h < 0.018 * img_h or h > 0.30 * img_h:
        return False
    ar = w / max(h, 1e-6)
    return 0.16 <= ar <= 1.30


def filter_and_clamp_player_pitch(x: float, y: float) -> Optional[Tuple[float, float]]:
    """Chấp nhận cầu thủ trong vùng đệm [-6, 111] x [-6, 74] rồi ép gọn về [0.5, 104.5] x [0.5, 67.5]."""
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    if x < -6.0 or x > PITCH_W + 6.0 or y < -6.0 or y > PITCH_H + 6.0:
        return None
    return (
        round(min(max(x, 0.5), PITCH_W - 0.5), 3),
        round(min(max(y, 0.5), PITCH_H - 0.5), 3),
    )


# ==============================================================================
# FIX 2: TÁCH THỦ MÔN/TRỌNG TÀI + PHÂN LOẠI MÀU ÁO THÂN TRÊN CIE L*a*b*
# ==============================================================================
def extract_torso_lab_median(frame_bgr: np.ndarray, bbox_xyxy: Tuple[float, float, float, float]) -> Optional[np.ndarray]:
    """Cắt vùng thân áo (y: 18%..52%, x: 25%..75%), lọc cỏ xanh HSV, trả về trung vị CIE L*a*b*."""
    h_img, w_img = frame_bgr.shape[:2]
    x1, y1, x2, y2 = [int(round(v)) for v in bbox_xyxy]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w_img, x2), min(h_img, y2)
    bw, bh = x2 - x1, y2 - y1
    if bw < 6 or bh < 12:
        return None
    crop = frame_bgr[
        y1 + int(0.18 * bh) : y1 + int(0.52 * bh),
        x1 + int(0.25 * bw) : x1 + int(0.75 * bw),
    ]
    if crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    grass_mask = (hsv[:, :, 0] >= 30) & (hsv[:, :, 0] <= 95) & (hsv[:, :, 1] >= 40) & (hsv[:, :, 2] >= 35)
    keep = ~grass_mask
    lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB).astype(np.float32)
    pixels = lab[keep] if np.count_nonzero(keep) >= 8 else lab.reshape(-1, 3)
    return np.median(pixels, axis=0)


def is_in_penalty_box(x: float, y: float) -> bool:
    return (13.84 <= y <= 54.16) and (x <= 16.5 or x >= PITCH_W - 16.5)


def is_goalkeeper_or_ref(p: Dict[str, Any]) -> bool:
    cls_name = str(p.get("cls", p.get("class_name", ""))).lower()
    role = str(p.get("role", "")).upper()
    if p.get("is_gk") or p.get("is_referee"):
        return True
    if cls_name in ("goalkeeper", "gk", "referee", "ref"):
        return True
    if role == "GK":
        return True
    return p.get("team") not in (0, 1)


def filter_outfield_players(players: List[Dict[str, Any]], team_id: int) -> List[Dict[str, Any]]:
    """Luôn gọi hàm này TRƯỚC khi tính Convex Hull, WIDTH, LENGTH, LINES và DEF LINE."""
    return [p for p in players if p.get("team") == team_id and not is_goalkeeper_or_ref(p)]


class TemporalTeamLocker:
    """Khóa team_id theo track_id bằng bầu chọn đa số trượt để chống nhấp nháy đổi đội."""

    def __init__(self, window: int = 15, min_votes: int = 3):
        self.window = window
        self.min_votes = min_votes
        self.history: Dict[int, deque] = {}

    def update(self, track_id: int, raw_team: int) -> int:
        if raw_team not in (0, 1):
            return raw_team
        dq = self.history.setdefault(int(track_id), deque(maxlen=self.window))
        dq.append(int(raw_team))
        if len(dq) < self.min_votes:
            return int(raw_team)
        return Counter(dq).most_common(1)[0][0]


# ==============================================================================
# FIX 3: CONTINUITY-AWARE CLEAT GATE + PITCH MASK + NỘI SUY ĐOẠN KHUẤT NGẮN
# ==============================================================================
class ContinuityBallTracker:
    """Giữ bóng đang rê sát chân (conf>=0.15), chặn giày trắng ở xa (conf<0.55) và chấm biển LED ngoài biên."""

    def __init__(self, fps: float = 25.0):
        self.dt = 1.0 / max(fps, 1.0)
        self.last_xy: Optional[Tuple[float, float]] = None
        self.last_fi: int = -100

    @staticmethod
    def _in_cleat_zone(u: float, v: float, players: List[Dict[str, Any]]) -> bool:
        for p in players:
            bbox = p.get("bbox")
            if bbox and len(bbox) == 4:
                x1, y1, x2, y2 = bbox
                if x2 > x1 and y2 > y1:
                    h = y2 - y1
                    if (x1 - 6.0) <= u <= (x2 + 6.0) and (y2 - 0.28 * h) <= v <= (y2 + 8.0):
                        return True
        return False

    def select_ball(
        self,
        frame_idx: int,
        candidates: List[Dict[str, Any]],
        players: List[Dict[str, Any]],
        is_replay_cut: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if is_replay_cut:
            self.last_xy = None
            self.last_fi = -100
            return None

        gap_frames = frame_idx - self.last_fi
        has_recent = self.last_xy is not None and 1 <= gap_frames <= 12
        max_jump_m = (1.2 + 36.0 * self.dt * max(1, gap_frames)) if has_recent else 0.0

        best = None
        best_score = -1e9
        for cand in candidates:
            x, y = cand.get("x"), cand.get("y")
            u, v = cand.get("u"), cand.get("v")
            conf = float(cand.get("conf", 0.0))
            if x is None or y is None or not (math.isfinite(x) and math.isfinite(y)):
                continue
            # 1) Pitch Mask: chặn toàn bộ ứng viên ngoài mặt cỏ (biển LED, bóng dự bị)
            if x < -1.5 or x > PITCH_W + 1.5 or y < -1.5 or y > PITCH_H + 1.5:
                continue

            in_cleat = (u is not None and v is not None) and self._in_cleat_zone(u, v, players)
            dist = math.hypot(x - self.last_xy[0], y - self.last_xy[1]) if has_recent else float("inf")
            is_continuous = has_recent and dist <= max_jump_m

            # 2) Continuity-Aware Cleat Gate
            if is_continuous:
                if conf < 0.15:
                    continue
            else:
                if in_cleat and conf < 0.55:
                    continue
                if not in_cleat and conf < 0.25:
                    continue

            score = conf * 2.0 - (0.08 * dist if has_recent else 0.0)
            if score > best_score:
                best_score = score
                best = cand

        if best is not None:
            bx = min(max(best["x"], 0.5), PITCH_W - 0.5)
            by = min(max(best["y"], 0.5), PITCH_H - 0.5)
            self.last_xy = (bx, by)
            self.last_fi = frame_idx
            return {**best, "x": round(bx, 3), "y": round(by, 3)}
        return None


def interpolate_short_ball_gaps(
    ball_series: List[Optional[Tuple[float, float]]],
    replay_flags: List[bool],
    max_gap: int = 10,
) -> List[Optional[Tuple[float, float]]]:
    """Nội suy tuyến tính đoạn khuất bóng ngắn (<= 10 frame); KHÔNG bao giờ gán bóng giả tâm sân (52.5, 34.0)."""
    n = len(ball_series)
    out = list(ball_series)
    i = 0
    while i < n:
        if out[i] is None and not replay_flags[i]:
            start = i
            while i < n and out[i] is None and not replay_flags[i]:
                i += 1
            end = i
            gap_len = end - start
            if 0 < gap_len <= max_gap and start > 0 and end < n:
                p0, p1 = out[start - 1], out[end]
                if p0 is not None and p1 is not None:
                    dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                    if dist <= 1.6 * (gap_len + 1) + 2.0:
                        for k in range(gap_len):
                            t = (k + 1) / (gap_len + 1)
                            out[start + k] = (
                                round(p0[0] + t * (p1[0] - p0[0]), 3),
                                round(p0[1] + t * (p1[1] - p0[1]), 3),
                            )
        else:
            i += 1
    return out


# ==============================================================================
# FIX 4: KHÓA CARRIER 4-FRAME + LÀM MƯỢT EMA HOMOGRAPHY LƯU SQLITE
# ==============================================================================
class CarrierLockEngine:
    """Chỉ xác nhận carrier khi tốc độ bóng cửa sổ 4-frame <= 11.5 m/s, dist <= 2.2m trong >= 3 frame liên tiếp."""

    def __init__(self, fps: float = 25.0, max_speed_mps: float = 11.5, max_dist_m: float = 2.2, lock_frames: int = 3):
        self.dt = 1.0 / max(fps, 1.0)
        self.max_speed_mps = max_speed_mps
        self.max_dist_m = max_dist_m
        self.lock_frames = lock_frames
        self.ball_hist: deque = deque(maxlen=4)
        self.cand_id: Optional[int] = None
        self.cand_streak: int = 0
        self.locked_id: Optional[int] = None
        self.miss_streak: int = 0

    def reset(self) -> None:
        self.ball_hist.clear()
        self.cand_id = None
        self.cand_streak = 0
        self.locked_id = None
        self.miss_streak = 0

    def update(
        self,
        frame_idx: int,
        ball_xy: Optional[Tuple[float, float]],
        players: List[Dict[str, Any]],
        is_replay_cut: bool = False,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        if is_replay_cut or ball_xy is None:
            self.reset()
            return None, "none"

        self.ball_hist.append((frame_idx, ball_xy[0], ball_xy[1]))
        speed_mps = 0.0
        if len(self.ball_hist) >= 2:
            f0, x0, y0 = self.ball_hist[0]
            f1, x1, y1 = self.ball_hist[-1]
            span_s = max(1, f1 - f0) * self.dt
            speed_mps = math.hypot(x1 - x0, y1 - y0) / span_s

        outfield = [p for p in players if not is_goalkeeper_or_ref(p) and p.get("x") is not None]
        nearest, min_d = None, float("inf")
        for p in outfield:
            d = math.hypot(p["x"] - ball_xy[0], p["y"] - ball_xy[1])
            if d < min_d:
                min_d = d
                nearest = p

        if nearest is not None and min_d <= self.max_dist_m and speed_mps <= self.max_speed_mps:
            pid = nearest.get("id", nearest.get("jersey"))
            if pid == self.cand_id:
                self.cand_streak += 1
            else:
                self.cand_id = pid
                self.cand_streak = 1

            if self.cand_streak >= self.lock_frames or self.locked_id == pid:
                self.locked_id = pid
                self.miss_streak = 0
                return nearest, "confirmed"
            return None, "tentative"

        self.cand_id = None
        self.cand_streak = 0
        self.miss_streak += 1
        if self.miss_streak >= 3:
            self.locked_id = None
        return None, "none"


class HomographyEMASmoother:
    """Làm mượt ma trận Homography theo EMA (alpha=0.25) và xuất sẵn H + H_inv để lưu vào homography_json."""

    def __init__(self, alpha: float = 0.25):
        self.alpha = alpha
        self.H_smooth: Optional[np.ndarray] = None

    def update(self, H_raw: Optional[np.ndarray], is_replay_cut: bool = False) -> Optional[Dict[str, Any]]:
        if is_replay_cut or H_raw is None:
            self.H_smooth = None
            return None
        H = np.asarray(H_raw, dtype=np.float64)
        if H.shape != (3, 3) or not np.all(np.isfinite(H)) or abs(H[2, 2]) < 1e-12:
            return None
        H = H / H[2, 2]
        if self.H_smooth is None:
            self.H_smooth = H.copy()
        else:
            rel_diff = np.linalg.norm(H - self.H_smooth) / max(np.linalg.norm(self.H_smooth), 1e-6)
            if rel_diff > 0.35:
                self.H_smooth = H.copy()
            else:
                self.H_smooth = self.alpha * H + (1.0 - self.alpha) * self.H_smooth
                self.H_smooth /= self.H_smooth[2, 2]
        try:
            H_inv = np.linalg.inv(self.H_smooth)
            H_inv /= H_inv[2, 2]
        except np.linalg.LinAlgError:
            return None
        return {
            "H": np.round(self.H_smooth, 8).tolist(),
            "H_inv": np.round(H_inv, 8).tolist(),
        }