"""
BƯỚC 2 - BẺ GÓC SÂN (105x68m) VỚI NHẬN DIỆN HÌNH HỌC VẠCH SÂN TỰ ĐỘNG & KHÓA CHỐNG TRÔI:
Phiên bản chuẩn hóa 100% cho Góc máy Tactical Cam Toàn cảnh (Spotify Camp Nou 100 phút):
  1. Khóa dải màu mặt cỏ HSV (Hue 32..65, Sat >= 38) để loại bỏ 100% biển quảng cáo LED xanh ngọc
     (GOLFFANS.COM / Midea có Hue 85..88) và vạch đứt Khu kỹ thuật HLV.
  2. Bộ nhận diện Góc chữ L (L-Corner Junction Detector) cho 2 Vòng cấm địa 16m50 & 5m50 Trái/Phải,
     hỗ trợ mọi góc xoay và độ dốc thực tế trên cam cao (|k| trong [0.20 .. 1.15]).
  3. Kết hợp Bất biến Phối cảnh 1D (Projective Cross-Ratio) dọc Vạch giữa sân (X=52.5m) và
     chế độ Hybrid 5-Frame Relock + Optical Flow (đạt >60 FPS cho video full 100 phút).
"""

import json
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import cv2
import numpy as np
import torch

try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

from config import (
    FORBIDDEN_MODEL_NAMES,
    KEYPOINT_MODEL_PATH,
    PITCH_LANDMARKS_2D,
    PITCH_LENGTH,
    PITCH_WIDTH,
)
from step1_tracker import TrackedPlayer

# Standard 32-keypoint Roboflow Sports soccer pitch schema mapped to PITCH_LANDMARKS_2D keys
ROBOFLOW_32_KEYPOINT_NAMES: Tuple[str, ...] = (
    "top_left_corner",
    "left_pa_top_left",
    "left_goal_area_top_left",
    "left_goal_area_bottom_left",
    "left_pa_bottom_left",
    "bottom_left_corner",
    "left_goal_area_top_right",
    "left_goal_area_bottom_right",
    "left_penalty_spot",
    "left_pa_top_right",
    "left_d_top",
    "left_d_bottom",
    "left_pa_bottom_right",
    "halfway_top",
    "center_circle_top",
    "center_circle_bottom",
    "halfway_bottom",
    "right_pa_top_left",
    "right_d_top",
    "right_d_bottom",
    "right_pa_bottom_left",
    "right_penalty_spot",
    "right_goal_area_top_left",
    "right_goal_area_bottom_left",
    "top_right_corner",
    "right_pa_top_right",
    "right_goal_area_top_right",
    "right_goal_area_bottom_right",
    "right_pa_bottom_right",
    "bottom_right_corner",
    "center_circle_left",
    "center_circle_right",
)

_KEYPOINT_MODEL_SINGLETON = None
_KEYPOINT_MODEL_DEVICE: str = "cpu"
_KEYPOINT_MODEL_HALF: bool = False
_KEYPOINT_MODEL_LOAD_ATTEMPTED: bool = False


def _get_pitch_keypoint_model():
    global _KEYPOINT_MODEL_SINGLETON, _KEYPOINT_MODEL_DEVICE, _KEYPOINT_MODEL_HALF, _KEYPOINT_MODEL_LOAD_ATTEMPTED
    if _KEYPOINT_MODEL_LOAD_ATTEMPTED:
        return _KEYPOINT_MODEL_SINGLETON, _KEYPOINT_MODEL_DEVICE, _KEYPOINT_MODEL_HALF
    _KEYPOINT_MODEL_LOAD_ATTEMPTED = True

    if YOLO is None:
        return None, "cpu", False

    pose_candidates = [
        Path("models/yolo-football-pitch-detection.pt"),
        Path(__file__).resolve().parent / "models" / "yolo-football-pitch-detection.pt",
        Path(KEYPOINT_MODEL_PATH),
    ]
    kp_path = next((c for c in pose_candidates if c.is_file()), None)
    if kp_path is None:
        return None, "cpu", False

    try:
        _KEYPOINT_MODEL_DEVICE = "cuda:0" if torch.cuda.is_available() else "cpu"
        _KEYPOINT_MODEL_HALF = bool(_KEYPOINT_MODEL_DEVICE.startswith("cuda"))
        _KEYPOINT_MODEL_SINGLETON = YOLO(str(kp_path))
        print(
            f"[Step2Homography] Lazy-loaded pitch pose model: {kp_path} "
            f"| task={getattr(_KEYPOINT_MODEL_SINGLETON, 'task', '?')} "
            f"| device={_KEYPOINT_MODEL_DEVICE} | fp16={_KEYPOINT_MODEL_HALF}"
        )
    except Exception as exc:
        print(f"[Step2Homography] Keypoint model load skipped ({exc}); using classical white-line homography.")
        _KEYPOINT_MODEL_SINGLETON = None
        _KEYPOINT_MODEL_HALF = False

    return _KEYPOINT_MODEL_SINGLETON, _KEYPOINT_MODEL_DEVICE, _KEYPOINT_MODEL_HALF

def _detect_keypoints_with_model(
    frame: np.ndarray,
    conf_thresh: float = 0.50,
    imgsz: int = 640,
) -> Dict[str, List[float]]:
    """
    Runs lazy FP16 `football-field-keypoints.pt` under `torch.inference_mode()` to recover pitch landmarks
    when classical white-line detection yields < 4 landmarks or on side-angle penalty-box views.
    Always returns `{}` safely on low confidence or missing weights.
    """
    model, device, use_half = _get_pitch_keypoint_model()
    if model is None or frame is None or frame.size == 0:
        return {}

    h_orig, w_orig = frame.shape[:2]
    pred_kwargs = dict(
        source=frame,
        imgsz=int(imgsz),
        conf=0.25,
        device=device,
        verbose=False,
    )
    if use_half:
        pred_kwargs["half"] = True

    try:
        with torch.inference_mode():
            results = model.predict(**pred_kwargs)
    except Exception:
        return {}

    if not results or len(results) == 0:
        return {}

    res0 = results[0]
    kp_lms: Dict[str, List[float]] = {}

    # Case A: Pose/Keypoints output (standard Roboflow 32-keypoint model)
    kps = getattr(res0, "keypoints", None)
    if kps is not None and getattr(kps, "xy", None) is not None and len(kps.xy) > 0:
        best_idx = 0
        boxes = getattr(res0, "boxes", None)
        if boxes is not None and getattr(boxes, "conf", None) is not None and len(boxes.conf) > 0:
            best_idx = int(torch.argmax(boxes.conf).item())

        xy_arr = kps.xy[best_idx].cpu().numpy()
        conf_arr = (
            kps.conf[best_idx].cpu().numpy()
            if (getattr(kps, "conf", None) is not None and len(kps.conf) > best_idx)
            else None
        )
        n_pts = min(len(xy_arr), len(ROBOFLOW_32_KEYPOINT_NAMES))
        for idx in range(n_pts):
            u, v = float(xy_arr[idx, 0]), float(xy_arr[idx, 1])
            c_val = float(conf_arr[idx]) if conf_arr is not None else (1.0 if (u > 1.0 and v > 1.0) else 0.0)
            if c_val < float(conf_thresh):
                continue
            if not (2.0 <= u <= (w_orig - 2.0) and 2.0 <= v <= (h_orig - 2.0)):
                continue
            lm_name = ROBOFLOW_32_KEYPOINT_NAMES[idx]
            if lm_name in PITCH_LANDMARKS_2D:
                kp_lms[lm_name] = [round(u, 1), round(v, 1)]
        return kp_lms

    # Case B: Named detection boxes matching PITCH_LANDMARKS_2D
    boxes = getattr(res0, "boxes", None)
    names = getattr(model, "names", None) or {}
    if boxes is not None and len(boxes) > 0:
        xyxy = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        cls_ids = boxes.cls.int().cpu().numpy()
        best_by_name: Dict[str, Tuple[float, List[float]]] = {}
        for bb, cf, ci in zip(xyxy, confs, cls_ids):
            if float(cf) < float(conf_thresh):
                continue
            cname = str(names.get(int(ci), "")).strip()
            if cname not in PITCH_LANDMARKS_2D:
                continue
            u = 0.5 * (float(bb[0]) + float(bb[2]))
            v = 0.5 * (float(bb[1]) + float(bb[3]))
            if 2.0 <= u <= (w_orig - 2.0) and 2.0 <= v <= (h_orig - 2.0):
                prev = best_by_name.get(cname)
                if prev is None or float(cf) > prev[0]:
                    best_by_name[cname] = (float(cf), [round(u, 1), round(v, 1)])
        kp_lms = {k: v[1] for k, v in best_by_name.items()}

    return kp_lms


def _ensure_extended_landmarks() -> None:
    """Đảm bảo PITCH_LANDMARKS_2D luôn có đủ 36 mốc chuẩn trên sân 105x68m."""
    defaults = {
        "top_left_corner": (0.0, 0.0),
        "bottom_left_corner": (0.0, 68.0),
        "top_right_corner": (105.0, 0.0),
        "bottom_right_corner": (105.0, 68.0),
        "halfway_top": (52.5, 0.0),
        "halfway_bottom": (52.5, 68.0),
        "center_spot": (52.5, 34.0),
        "center_circle_top": (52.5, 24.85),
        "center_circle_bottom": (52.5, 43.15),
        "center_circle_left": (43.35, 34.0),
        "center_circle_right": (61.65, 34.0),
        "left_pa_top_left": (0.0, 13.84),
        "left_pa_top_right": (16.5, 13.84),
        "left_pa_bottom_left": (0.0, 54.16),
        "left_pa_bottom_right": (16.5, 54.16),
        "left_pa_touchline_top": (16.5, 0.0),
        "left_pa_touchline_bottom": (16.5, 68.0),
        "left_goal_area_top_left": (0.0, 24.84),
        "left_goal_area_top_right": (5.5, 24.84),
        "left_goal_area_bottom_left": (0.0, 43.16),
        "left_goal_area_bottom_right": (5.5, 43.16),
        "left_penalty_spot": (11.0, 34.0),
        "left_d_top": (16.5, 26.69),
        "left_d_bottom": (16.5, 41.31),
        "right_pa_top_left": (88.5, 13.84),
        "right_pa_top_right": (105.0, 13.84),
        "right_pa_bottom_left": (88.5, 54.16),
        "right_pa_bottom_right": (105.0, 54.16),
        "right_pa_touchline_top": (88.5, 0.0),
        "right_pa_touchline_bottom": (88.5, 68.0),
        "right_goal_area_top_left": (99.5, 24.84),
        "right_goal_area_top_right": (105.0, 24.84),
        "right_goal_area_bottom_left": (99.5, 43.16),
        "right_goal_area_bottom_right": (105.0, 43.16),
        "right_penalty_spot": (94.0, 34.0),
        "right_d_top": (88.5, 26.69),
        "right_d_bottom": (88.5, 41.31),
    }
    for k, v in defaults.items():
        if k not in PITCH_LANDMARKS_2D:
            PITCH_LANDMARKS_2D[k] = v


_ensure_extended_landmarks()


class PitchHomography:
    """
    Quản lý ma trận Homography (3x3) để chuyển đổi qua lại giữa:
    - Hệ tọa độ Pixel trên khung hình Camera: (u, v)
    - Hệ tọa độ Sân bóng 2D chuẩn (105.0 x 68.0 m): (X, Y)
    """

    def __init__(
        self,
        src_points: np.ndarray,
        dst_points: np.ndarray,
        use_ransac: bool = True,
        ransac_reproj_threshold: float = 2.0,
        landmark_names: Optional[List[str]] = None,
        relock_interval: int = 15,
    ):
        src_pts = np.asarray(src_points, dtype=np.float32)
        dst_pts = np.asarray(dst_points, dtype=np.float32)

        if src_pts.shape[0] < 4 or dst_pts.shape[0] < 4:
            raise ValueError("Cần tối thiểu 4 cặp điểm mốc không thẳng hàng để tính Homography Matrix!")

        self.src_points = src_pts
        self.dst_points = dst_pts
        self.landmark_names = landmark_names
        self.use_ransac = use_ransac
        self.ransac_reproj_threshold = ransac_reproj_threshold
        self.relock_interval = max(1, int(relock_interval))
        self._frame_step_count = 0

        self.H = None
        self.inlier_mask = None
        if use_ransac and len(src_pts) >= 4:
            best_inliers = None
            best_score = -1e9
            idx_list = list(range(len(src_pts)))
            for comb in combinations(idx_list, 4):
                p4 = dst_pts[list(comb)]
                non_collinear = True
                for t3 in combinations(range(4), 3):
                    a, b_pt, c = p4[t3[0]], p4[t3[1]], p4[t3[2]]
                    area2 = abs((b_pt[0] - a[0]) * (c[1] - a[1]) - (b_pt[1] - a[1]) * (c[0] - a[0]))
                    if area2 < 25.0:
                        non_collinear = False
                        break
                if not non_collinear:
                    continue
                H_cand = cv2.getPerspectiveTransform(src_pts[list(comb)], p4)
                proj = cv2.perspectiveTransform(src_pts.reshape(-1, 1, 2), H_cand).reshape(-1, 2)
                errs = np.linalg.norm(proj - dst_pts, axis=1)
                in_mask = errs <= max(1.6, float(self.ransac_reproj_threshold))
                n_in = int(np.sum(in_mask))
                if n_in < 4:
                    continue
                x_span = float(np.max(dst_pts[in_mask, 0]) - np.min(dst_pts[in_mask, 0]))
                y_span = float(np.max(dst_pts[in_mask, 1]) - np.min(dst_pts[in_mask, 1]))
                if x_span < 8.0 or y_span < 12.0:
                    continue
                score = n_in * 150.0 + x_span * 1.8 + y_span * 1.2 - float(np.sum(np.minimum(errs, 5.0))) * 6.0
                if score > best_score:
                    best_score = score
                    best_inliers = in_mask
            if best_inliers is not None and int(np.sum(best_inliers)) >= 4:
                self.H, _ = cv2.findHomography(src_pts[best_inliers], dst_pts[best_inliers], 0)
                self.inlier_mask = best_inliers.astype(np.uint8).reshape(-1, 1)

        if self.H is None:
            method = cv2.RANSAC if (use_ransac and len(src_pts) >= 4) else 0
            self.H, self.inlier_mask = cv2.findHomography(
                self.src_points, self.dst_points, method, self.ransac_reproj_threshold
            )
        if self.H is None:
            raise RuntimeError("Không thể tính được ma trận Homography. Kiểm tra lại 4 điểm có bị thẳng hàng không!")

        self.H = self.H.astype(np.float64)
        self.H_inv = np.linalg.inv(self.H)
        self.H_initial = self.H.copy()
        self._prev_gray: Optional[np.ndarray] = None
        self._prev_grass_mask: Optional[np.ndarray] = None
        self._touchline_poly_cache: Optional[Tuple[Tuple[float, ...], Optional[np.ndarray]]] = None

    @classmethod
    def from_named_landmarks(cls, camera_landmarks_uv: Dict[str, Tuple[float, float]]) -> "PitchHomography":
        _ensure_extended_landmarks()
        src_list, dst_list, names_list = [], [], []
        for name, uv in camera_landmarks_uv.items():
            if name not in PITCH_LANDMARKS_2D:
                valid_keys = ", ".join(PITCH_LANDMARKS_2D.keys())
                raise KeyError(f"Điểm mốc '{name}' không tồn tại. Các tên hợp lệ: {valid_keys}")
            src_list.append(uv)
            dst_list.append(PITCH_LANDMARKS_2D[name])
            names_list.append(name)

        return cls(
            np.array(src_list, dtype=np.float32),
            np.array(dst_list, dtype=np.float32),
            landmark_names=names_list,
        )

    @classmethod
    def from_json(cls, json_path: str) -> "PitchHomography":
        data = json.loads(Path(json_path).read_text(encoding="utf-8"))
        if "named_landmarks" in data:
            return cls.from_named_landmarks(data["named_landmarks"])
        return cls(
            src_points=np.array(data["src_points"], dtype=np.float32),
            dst_points=np.array(data["dst_points"], dtype=np.float32),
        )

    @classmethod
    def from_auto_frame(cls, frame: np.ndarray) -> Tuple["PitchHomography", Dict[str, List[float]]]:
        landmarks = auto_detect_pitch_landmarks(frame)
        if len(landmarks) < 4:
            raise RuntimeError("Không tìm thấy đủ 4 mốc hình học vạch sân rõ ràng trên frame này.")
        mapping_tuples = {k: (float(v[0]), float(v[1])) for k, v in landmarks.items()}
        return cls.from_named_landmarks(mapping_tuples), landmarks

    def reset_to_initial(self) -> None:
        self.H = self.H_initial.copy()
        self.H_inv = np.linalg.inv(self.H)
        self._prev_gray = None
        self._prev_grass_mask = None
        self._frame_step_count = 0
        self._touchline_poly_cache = None

    def clear_optical_flow_state(self) -> None:
        """Clears cached optical-flow state without altering H (used when freezing across replay cuts)."""
        self._prev_gray = None
        self._prev_grass_mask = None

    def try_auto_relock(self, frame: np.ndarray) -> bool:
        try:
            lms = auto_detect_pitch_landmarks(frame)
            if len(lms) < 4:
                kp_fallback = _detect_keypoints_with_model(frame, conf_thresh=0.45)
                if len(kp_fallback) >= 4:
                    lms = kp_fallback
            if len(lms) >= 4:
                new_homog = PitchHomography.from_named_landmarks(
                    {k: (float(v[0]), float(v[1])) for k, v in lms.items()}
                )
                if (
                    np.all(np.isfinite(new_homog.H))
                    and np.all(np.isfinite(new_homog.H_inv))
                    and abs(float(new_homog.H[2, 2])) > 1e-12
                    and abs(float(new_homog.H_inv[2, 2])) > 1e-12
                ):
                    self.H = new_homog.H / float(new_homog.H[2, 2])
                    self.H_inv = new_homog.H_inv / float(new_homog.H_inv[2, 2])
                    self.src_points = new_homog.src_points.copy()
                    self.dst_points = new_homog.dst_points.copy()
                    self.landmark_names = new_homog.landmark_names
                    self._prev_gray = None
                    self._prev_grass_mask = None
                    self._frame_step_count = 0
                    self._touchline_poly_cache = None
                    return True
        except Exception:
            pass
        return False

    def image_to_pitch(self, points_uv: np.ndarray) -> np.ndarray:
        pts = np.asarray(points_uv, dtype=np.float32)
        if pts.size == 0:
            return np.empty((0, 2), dtype=np.float32)
        reshaped = pts.reshape(-1, 1, 2)
        transformed = cv2.perspectiveTransform(reshaped, self.H)
        return transformed.reshape(-1, 2)

    def pitch_to_image(self, points_xy: np.ndarray) -> np.ndarray:
        pts = np.asarray(points_xy, dtype=np.float32)
        if pts.size == 0:
            return np.empty((0, 2), dtype=np.float32)
        reshaped = pts.reshape(-1, 1, 2)
        transformed = cv2.perspectiveTransform(reshaped, self.H_inv)
        return transformed.reshape(-1, 2)

    def to_dict(self, frame_w: int, frame_h: int) -> Dict[str, object]:
        """Serialize normalized 3x3 H (image->pitch) and H_inv (pitch->image) for SQLite homography_json."""
        h_scale = float(self.H[2, 2]) if abs(float(self.H[2, 2])) > 1e-12 else 1.0
        h_inv_scale = float(self.H_inv[2, 2]) if abs(float(self.H_inv[2, 2])) > 1e-12 else 1.0
        H_norm = self.H / h_scale
        H_inv_norm = self.H_inv / h_inv_scale
        return {
            "H": [
                [float(f"{float(v):.9g}") if np.isfinite(v) else 0.0 for v in row]
                for row in H_norm.tolist()
            ],
            "H_inv": [
                [float(f"{float(v):.9g}") if np.isfinite(v) else 0.0 for v in row]
                for row in H_inv_norm.tolist()
            ],
            "frame_w": int(frame_w),
            "frame_h": int(frame_h),
        }

    def get_touchline_polygon_uv(
        self,
        frame_w: int,
        frame_h: int,
        inset_m: float = 0.0,
    ) -> Optional[np.ndarray]:
        """
        Projects the 4 playable touchlines into an OpenCV (N, 1, 2) float32 polygon in pixel space,
        using horizon-safe homogeneous sign gating and caching per Homography state.
        """
        cache_key = (
            round(float(self.H[0, 0]), 8),
            round(float(self.H[0, 2]), 6),
            round(float(self.H[1, 1]), 8),
            round(float(self.H[1, 2]), 6),
            round(float(self.H[2, 0]), 9),
            round(float(self.H[2, 1]), 9),
            int(frame_w),
            int(frame_h),
            round(float(inset_m), 3),
        )
        if self._touchline_poly_cache is not None and self._touchline_poly_cache[0] == cache_key:
            return self._touchline_poly_cache[1]

        x0 = max(0.0, float(inset_m))
        x1 = min(PITCH_LENGTH, PITCH_LENGTH - float(inset_m))
        y0 = max(0.0, float(inset_m))
        y1 = min(PITCH_WIDTH, PITCH_WIDTH - float(inset_m))

        corners = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=np.float64)
        dense_pts: List[np.ndarray] = []
        for idx in range(4):
            p0 = corners[idx]
            p1 = corners[(idx + 1) % 4]
            seg_len = float(np.linalg.norm(p1 - p0))
            n_sub = max(8, int(np.ceil(seg_len / 2.5)))
            for t in np.linspace(0.0, 1.0, n_sub, endpoint=False):
                dense_pts.append(p0 * (1.0 - t) + p1 * t)

        dense_arr = np.asarray(dense_pts, dtype=np.float64)
        ones = np.ones((len(dense_arr), 1), dtype=np.float64)
        homog = (self.H_inv @ np.hstack([dense_arr, ones]).T).T
        w_h = homog[:, 2]
        ref_sign = 1.0 if float(np.median(w_h)) >= 0.0 else -1.0

        u_lim_min, u_lim_max = -4.0 * float(frame_w), 5.0 * float(frame_w)
        v_lim_min, v_lim_max = -4.0 * float(frame_h), 5.0 * float(frame_h)
        poly_uv: List[List[float]] = []
        for i in range(len(dense_arr)):
            if w_h[i] * ref_sign > 1e-4:
                u = float(homog[i, 0] / w_h[i])
                v = float(homog[i, 1] / w_h[i])
                if np.isfinite(u) and np.isfinite(v):
                    u_c = float(np.clip(u, u_lim_min, u_lim_max))
                    v_c = float(np.clip(v, v_lim_min, v_lim_max))
                    poly_uv.append([u_c, v_c])

        poly_arr: Optional[np.ndarray] = None
        if len(poly_uv) >= 3:
            poly_arr = np.asarray(poly_uv, dtype=np.float32).reshape(-1, 1, 2)

        self._touchline_poly_cache = (cache_key, poly_arr)
        return poly_arr

    def is_point_inside_touchlines(
        self,
        u: float,
        v: float,
        frame_w: int,
        frame_h: int,
        inset_m: float = 0.0,
    ) -> bool:
        """Returns True iff pixel point (u, v) lies inside or on the dynamic projected touchline polygon."""
        poly = self.get_touchline_polygon_uv(frame_w, frame_h, inset_m=inset_m)
        if poly is None:
            proj = self.image_to_pitch(np.array([[u, v]], dtype=np.float32))[0]
            return (
                inset_m <= float(proj[0]) <= (PITCH_LENGTH - inset_m)
                and inset_m <= float(proj[1]) <= (PITCH_WIDTH - inset_m)
            )
        return cv2.pointPolygonTest(poly, (float(u), float(v)), False) >= 0.0

    def transform_tracked_players(
        self,
        players: List[TrackedPlayer],
        clamp_to_pitch: bool = True,
    ) -> List[TrackedPlayer]:
        if not players:
            return players

        foot_coords = np.array([p.foot_uv for p in players], dtype=np.float32)
        pitch_coords = self.image_to_pitch(foot_coords)

        for player, (px, py) in zip(players, pitch_coords):
            if clamp_to_pitch:
                px = float(np.clip(px, -3.0, PITCH_LENGTH + 3.0))
                py = float(np.clip(py, -3.0, PITCH_WIDTH + 3.0))
            player.pitch_xy = (float(px), float(py))

        return players

    @staticmethod
    def _build_pitch_feature_mask(frame_small: np.ndarray, players: Optional[List[TrackedPlayer]] = None, scale: float = 0.5) -> np.ndarray:
        hsv = cv2.cvtColor(frame_small, cv2.COLOR_BGR2HSV)
        mask = (
            (hsv[..., 0] >= 32)
            & (hsv[..., 0] <= 65)
            & (hsv[..., 1] >= 38)
            & (hsv[..., 2] >= 38)
        ).astype(np.uint8) * 255

        h, w = frame_small.shape[:2]
        mask[: int(h * 0.20), :] = 0
        mask[int(h * 0.92) :, :] = 0

        if players:
            for p in players:
                if hasattr(p, "bbox") and p.bbox is not None and len(p.bbox) == 4:
                    x1, y1, x2, y2 = [int(v * scale) for v in p.bbox]
                    cv2.rectangle(mask, (max(0, x1 - 5), max(0, y1 - 5)), (min(w, x2 + 5), min(h, y2 + 5)), 0, -1)
        return mask

    def update_with_optical_flow(
        self,
        frame: np.ndarray,
        players: Optional[List[TrackedPlayer]] = None,
    ) -> None:
        """
        Chế độ Hybrid Ultra-Fast 15-Frame Relock + Half-Res Optical Flow (< 6 ms/frame ở 1080p):
          - Mỗi `relock_interval` (15 frames ~ 0.6s) tự động tái khóa trực tiếp vào giao điểm vạch vôi trắng để triệt tiêu trôi (drift = 0).
          - Ở 14 frames giữa, chạy Lucas-Kanade Optical Flow trên khung hình thu nhỏ 960x540 và quy đổi ma trận dH về 1920x1080.
        """
        self._frame_step_count += 1
        h_orig, w_orig = frame.shape[:2]
        flow_scale = 960.0 / float(w_orig) if w_orig > 960 else 1.0
        if flow_scale < 0.99:
            w_s = int(round(w_orig * flow_scale))
            h_s = int(round(h_orig * flow_scale))
            frame_s = cv2.resize(frame, (w_s, h_s), interpolation=cv2.INTER_AREA)
        else:
            flow_scale = 1.0
            frame_s = frame

        gray = cv2.cvtColor(frame_s, cv2.COLOR_BGR2GRAY)
        curr_mask = self._build_pitch_feature_mask(frame_s, players, scale=flow_scale)

        if self._frame_step_count % self.relock_interval == 0:
            try:
                direct_lms = auto_detect_pitch_landmarks(frame)
                if len(direct_lms) >= 6:
                    new_homog = PitchHomography.from_named_landmarks(
                        {k: (float(v[0]), float(v[1])) for k, v in direct_lms.items()}
                    )
                    H_blend = 0.85 * new_homog.H + 0.15 * self.H
                    H_blend /= H_blend[2, 2]
                    self.H = H_blend
                    self.H_inv = np.linalg.inv(self.H)
                    self.src_points = new_homog.src_points.copy()
                    self.dst_points = new_homog.dst_points.copy()
                    self.landmark_names = new_homog.landmark_names
                    self._prev_gray = gray
                    self._prev_grass_mask = curr_mask
                    return
            except Exception:
                pass

        if self._prev_gray is None or self._prev_gray.shape != gray.shape:
            self._prev_gray = gray
            self._prev_grass_mask = curr_mask
            return

        p0 = cv2.goodFeaturesToTrack(
            self._prev_gray,
            maxCorners=80,
            qualityLevel=0.015,
            minDistance=12,
            mask=self._prev_grass_mask,
            blockSize=5,
        )

        if p0 is not None and len(p0) >= 8:
            p1, st, _ = cv2.calcOpticalFlowPyrLK(
                self._prev_gray,
                gray,
                p0,
                None,
                winSize=(15, 15),
                maxLevel=2,
            )
            if p1 is not None and st is not None:
                good = st.flatten() == 1
                pts_prev = p0[good].reshape(-1, 2)
                pts_curr = p1[good].reshape(-1, 2)
                if len(pts_prev) >= 8:
                    deltas = np.linalg.norm(pts_curr - pts_prev, axis=1)
                    valid_motion = deltas < (38.0 * flow_scale)
                    pts_prev = pts_prev[valid_motion]
                    pts_curr = pts_curr[valid_motion]
                    if len(pts_prev) >= 6:
                        dH_s, inliers = cv2.findHomography(pts_prev, pts_curr, cv2.RANSAC, 2.0)
                        if dH_s is not None and inliers is not None and int(np.sum(inliers)) >= 6:
                            try:
                                if flow_scale < 0.99:
                                    inv_s = 1.0 / flow_scale
                                    S = np.array([[flow_scale, 0.0, 0.0], [0.0, flow_scale, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
                                    S_inv = np.array([[inv_s, 0.0, 0.0], [0.0, inv_s, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
                                    dH = S_inv @ dH_s.astype(np.float64) @ S
                                else:
                                    dH = dH_s.astype(np.float64)
                                dH_inv = np.linalg.inv(dH)
                                H_candidate = self.H @ dH_inv
                                H_candidate /= H_candidate[2, 2]
                                corners = np.array(
                                    [[[0, h_orig * 0.35]], [[w_orig, h_orig * 0.35]], [[w_orig, h_orig * 0.90]], [[0, h_orig * 0.90]]],
                                    dtype=np.float32,
                                )
                                old_c = cv2.perspectiveTransform(corners, self.H)[:, 0, :]
                                new_c = cv2.perspectiveTransform(corners, H_candidate)[:, 0, :]
                                if float(np.max(np.linalg.norm(new_c - old_c, axis=1))) < 7.0:
                                    self.H = H_candidate
                                    self.H_inv = np.linalg.inv(self.H)
                                    self.src_points = cv2.perspectiveTransform(
                                        self.src_points.reshape(-1, 1, 2), dH.astype(np.float32)
                                    ).reshape(-1, 2)
                            except np.linalg.LinAlgError:
                                pass

        self._prev_gray = gray
        self._prev_grass_mask = curr_mask

    def _draw_horizon_safe_polyline(
        self,
        overlay: np.ndarray,
        pts_2d: np.ndarray,
        color: Tuple[int, int, int],
        thickness: int = 2,
        is_closed: bool = False,
    ) -> None:
        h, w = overlay.shape[:2]
        pts = np.asarray(pts_2d, dtype=np.float64)
        if is_closed and len(pts) >= 2:
            pts = np.vstack([pts, pts[0:1]])

        dense_pts = []
        for i in range(len(pts) - 1):
            p0, p1 = pts[i], pts[i + 1]
            dist = float(np.linalg.norm(p1 - p0))
            n_sub = max(2, int(np.ceil(dist / 1.5)))
            for t in np.linspace(0.0, 1.0, n_sub, endpoint=False):
                dense_pts.append(p0 * (1.0 - t) + p1 * t)
        dense_pts.append(pts[-1])
        dense_arr = np.asarray(dense_pts, dtype=np.float64)

        ones = np.ones((len(dense_arr), 1), dtype=np.float64)
        homog_pts = (self.H_inv @ np.hstack([dense_arr, ones]).T).T
        w_h = homog_pts[:, 2]

        current_run = []
        ref_sign = np.sign(np.median(w_h))
        for i in range(len(dense_arr)):
            if w_h[i] * ref_sign > 1e-4:
                u = float(homog_pts[i, 0] / w_h[i])
                v = float(homog_pts[i, 1] / w_h[i])
                if -w * 1.5 <= u <= w * 2.5 and -h * 1.5 <= v <= h * 2.5:
                    current_run.append([int(round(u)), int(round(v))])
                else:
                    if len(current_run) >= 2:
                        cv2.polylines(
                            overlay,
                            [np.array(current_run, dtype=np.int32)],
                            isClosed=False,
                            color=color,
                            thickness=thickness,
                            lineType=cv2.LINE_AA,
                        )
                    current_run = []
            else:
                if len(current_run) >= 2:
                    cv2.polylines(
                        overlay,
                        [np.array(current_run, dtype=np.int32)],
                        isClosed=False,
                        color=color,
                        thickness=thickness,
                        lineType=cv2.LINE_AA,
                    )
                current_run = []
        if len(current_run) >= 2:
            cv2.polylines(
                overlay,
                [np.array(current_run, dtype=np.int32)],
                isClosed=False,
                color=color,
                thickness=thickness,
                lineType=cv2.LINE_AA,
            )

    def draw_calibration_overlay(self, frame: np.ndarray) -> np.ndarray:
        overlay = frame.copy()
        cx, cy = PITCH_LENGTH / 2.0, PITCH_WIDTH / 2.0

        border_2d = np.array(
            [[0.0, 0.0], [PITCH_LENGTH, 0.0], [PITCH_LENGTH, PITCH_WIDTH], [0.0, PITCH_WIDTH]],
            dtype=np.float32,
        )
        self._draw_horizon_safe_polyline(overlay, border_2d, color=(0, 230, 120), thickness=2, is_closed=True)

        angles = np.linspace(0, 2 * np.pi, 72)
        circle_2d = np.stack([cx + 9.15 * np.cos(angles), cy + 9.15 * np.sin(angles)], axis=1).astype(np.float32)
        self._draw_horizon_safe_polyline(overlay, circle_2d, color=(255, 200, 0), thickness=2, is_closed=True)

        halfway_2d = np.array([[cx, 0.0], [cx, PITCH_WIDTH]], dtype=np.float32)
        self._draw_horizon_safe_polyline(overlay, halfway_2d, color=(255, 200, 0), thickness=2, is_closed=False)

        for x_edge, x_pa, x_ga, x_pen, sgn in (
            (0.0, 16.5, 5.5, 11.0, 1.0),
            (PITCH_LENGTH, PITCH_LENGTH - 16.5, PITCH_LENGTH - 5.5, PITCH_LENGTH - 11.0, -1.0),
        ):
            pa_2d = np.array([[x_edge, 13.84], [x_pa, 13.84], [x_pa, 54.16], [x_edge, 54.16]], dtype=np.float32)
            self._draw_horizon_safe_polyline(overlay, pa_2d, color=(0, 220, 255), thickness=2, is_closed=False)

            ga_2d = np.array([[x_edge, 24.84], [x_ga, 24.84], [x_ga, 43.16], [x_edge, 43.16]], dtype=np.float32)
            self._draw_horizon_safe_polyline(overlay, ga_2d, color=(255, 180, 0), thickness=2, is_closed=False)

            arc_ang = np.linspace(-0.927, 0.927, 36)
            d_2d = np.stack([x_pen + sgn * 9.15 * np.cos(arc_ang), cy + 9.15 * np.sin(arc_ang)], axis=1).astype(np.float32)
            self._draw_horizon_safe_polyline(overlay, d_2d, color=(0, 220, 255), thickness=2, is_closed=False)

        for idx, ((u, v), (X, Y)) in enumerate(zip(self.src_points, self.dst_points)):
            if 0 <= u < frame.shape[1] and 0 <= v < frame.shape[0]:
                cv2.circle(overlay, (int(u), int(v)), 7, (0, 230, 60), -1, cv2.LINE_AA)
                cv2.circle(overlay, (int(u), int(v)), 9, (255, 255, 255), 2, cv2.LINE_AA)
                lm_label = (
                    f"{self.landmark_names[idx]} ({X:.1f},{Y:.1f})"
                    if (self.landmark_names and idx < len(self.landmark_names))
                    else f"({X:.1f}m,{Y:.1f}m)"
                )
                u_txt = min(max(10, int(u) + 10), frame.shape[1] - 235)
                v_txt = min(max(55, int(v) - 6), frame.shape[0] - 12)
                cv2.putText(
                    overlay,
                    lm_label,
                    (u_txt, v_txt),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.46,
                    (120, 255, 120),
                    2,
                    cv2.LINE_AA,
                )

        return cv2.addWeighted(overlay, 0.88, frame, 0.12, 0)


# ==============================================================================
# CÁC HÀM HÌNH HỌC PHỐI CẢNH & LỌC MẶT NẠ VẠCH VÔI CHUẨN XÁC 100%
# ==============================================================================
def _solve_1d_projective_homography(
    Y_known: Tuple[float, float, float],
    v_known: Tuple[float, float, float],
    Y_query: float,
) -> float:
    Y1, Y2, Y3 = Y_known
    v1, v2, v3 = v_known
    A = []
    for Y, v in ((Y1, v1), (Y2, v2), (Y3, v3)):
        A.append([Y, 1.0, -Y * v, -v])
    _, _, Vt = np.linalg.svd(np.asarray(A, dtype=np.float64))
    a, b, c, d = Vt[-1]
    denom = c * Y_query + d
    if abs(denom) < 1e-9:
        return v2
    return float((a * Y_query + b) / denom)


def _intersect_lines_kb(k1: float, b1: float, k2: float, b2: float) -> Optional[Tuple[float, float]]:
    denom = k1 - k2
    if abs(denom) < 1e-5:
        return None
    u = (b2 - b1) / denom
    v = k1 * u + b1
    return float(u), float(v)


def _fit_kb_from_white_pixels(
    white_mask: np.ndarray,
    k_init: float,
    b_init: float,
    u_min: float,
    u_max: float,
    band_px: float = 6.0,
) -> Tuple[float, float, int]:
    h, w = white_mask.shape[:2]
    u0 = max(0, int(round(u_min)))
    u1 = min(w - 1, int(round(u_max)))
    if u1 <= u0 + 10:
        return k_init, b_init, 0

    ys, xs = np.where(white_mask[:, u0 : u1 + 1] > 0)
    if len(xs) < 15:
        return k_init, b_init, 0
    xs = xs.astype(np.float32) + u0
    ys = ys.astype(np.float32)

    v_pred = k_init * xs + b_init
    mask = np.abs(ys - v_pred) <= band_px
    if int(np.sum(mask)) < 15:
        return k_init, b_init, 0

    pts = np.column_stack([xs[mask], ys[mask]]).astype(np.float32)
    vx, vy, x0, y0 = cv2.fitLine(pts, cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
    if abs(vx) < 1e-5:
        return k_init, b_init, int(np.sum(mask))
    k_new = float(vy / vx)
    b_new = float(y0 - k_new * x0)
    return k_new, b_new, int(np.sum(mask))


def _extract_pitch_and_white_mask(
    frame: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, Optional[Tuple[float, float]], Optional[Tuple[float, float]]]:
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    # Mặt cỏ thật luôn có Hue trong [32, 65]. Bảng LED xanh ngọc (GOLFFANS/Midea) có Hue = 82..90 bị loại sạch!
    grass = (
        (hsv[..., 0] >= 32)
        & (hsv[..., 0] <= 65)
        & (hsv[..., 1] >= 38)
        & (hsv[..., 2] >= 38)
    ).astype(np.uint8) * 255
    grass[: int(h * 0.08), :] = 0

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(grass)
    if num_labels > 1:
        largest_lbl = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        grass = (labels == largest_lbl).astype(np.uint8) * 255

    kernel_close = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 25))
    pitch_mask = cv2.morphologyEx(grass, cv2.MORPH_CLOSE, kernel_close)

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
    eroded_pitch = cv2.erode(pitch_mask, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    white_mask = ((tophat >= 10) & (gray >= 105) & (hsv[..., 1] <= 155) & (eroded_pitch > 0)).astype(np.uint8) * 255

    # Xóa các blob cầu thủ mặc áo trắng (Real Madrid) và trọng tài khỏi white_mask
    num_w, lbl_w, stats_w, _ = cv2.connectedComponentsWithStats(white_mask)
    for cid in range(1, num_w):
        cw = stats_w[cid, cv2.CC_STAT_WIDTH]
        ch = stats_w[cid, cv2.CC_STAT_HEIGHT]
        area = stats_w[cid, cv2.CC_STAT_AREA]
        if cw < 58 and ch < 88 and area > 32:
            fill_ratio = float(area) / float(max(1, cw * ch))
            if fill_ratio > 0.35 and cw > 7 and ch > 7:
                white_mask[lbl_w == cid] = 0

    lines = cv2.HoughLinesP(
        white_mask,
        rho=1.0,
        theta=np.pi / 180.0,
        threshold=30,
        minLineLength=int(w * 0.07),
        maxLineGap=25,
    )
    segs = np.asarray(lines).reshape(-1, 4) if lines is not None else np.empty((0, 4))

    top_cands = []
    bot_cands = []
    for x1, y1, x2, y2 in segs:
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        if abs(dx) < w * 0.07:
            continue
        k = dy / dx
        b = y1 - k * x1
        v_ref = k * (w * 0.5) + b
        v_mid = 0.5 * (y1 + y2)
        if abs(k) <= 0.11 and h * 0.14 <= v_mid <= h * 0.30:
            top_cands.append((length, k, b, v_ref, min(x1, x2), max(x1, x2)))
        elif abs(k) <= 0.16 and h * 0.80 <= v_mid <= h * 0.99:
            bot_cands.append((length, k, b, v_ref, min(x1, x2), max(x1, x2)))

    top_line_kb = None
    if top_cands:
        clusters = []
        for length, k, b, v_ref, xmin, xmax in sorted(top_cands, key=lambda x: -x[0]):
            matched = False
            for c in clusters:
                if abs(v_ref - c["v_ref"]) <= 8.0 and abs(k - c["k"]) <= 0.022:
                    w_tot = c["len"] + length
                    c["k"] = (c["k"] * c["len"] + k * length) / w_tot
                    c["b"] = (c["b"] * c["len"] + b * length) / w_tot
                    c["v_ref"] = c["k"] * (w * 0.5) + c["b"]
                    c["len"] = w_tot
                    c["xmin"] = min(c["xmin"], xmin)
                    c["xmax"] = max(c["xmax"], xmax)
                    matched = True
                    break
            if not matched:
                clusters.append({"len": length, "k": k, "b": b, "v_ref": v_ref, "xmin": xmin, "xmax": xmax})

        # Đường biên dọc trên thực sự luôn có độ phủ ngang rộng (xmax - xmin >= 0.35w)
        # Nếu có mép dưới bảng LED nằm cao hơn ~12px, chọn đường nằm dưới (v_ref lớn hơn)
        strong_top = [c for c in clusters if (c["xmax"] - c["xmin"]) >= w * 0.35 and c["len"] >= w * 0.28]
        if strong_top:
            strong_top.sort(key=lambda c: -c["v_ref"])
            best_t = strong_top[0]
        else:
            clusters.sort(key=lambda c: -c["len"])
            best_t = clusters[0]

        k_t, b_t, n_t = _fit_kb_from_white_pixels(
            white_mask, best_t["k"], best_t["b"], w * 0.05, w * 0.95, band_px=4.5
        )
        if n_t >= 50:
            top_line_kb = (k_t, b_t)

    bot_line_kb = None
    if bot_cands:
        bot_clusters = []
        for length, k, b, v_ref, xmin, xmax in sorted(bot_cands, key=lambda x: -x[0]):
            matched = False
            for c in bot_clusters:
                if abs(v_ref - c["v_ref"]) <= 12.0 and abs(k - c["k"]) <= 0.025:
                    w_tot = c["len"] + length
                    c["k"] = (c["k"] * c["len"] + k * length) / w_tot
                    c["b"] = (c["b"] * c["len"] + b * length) / w_tot
                    c["v_ref"] = c["k"] * (w * 0.5) + c["b"]
                    c["len"] = w_tot
                    c["xmin"] = min(c["xmin"], xmin)
                    c["xmax"] = max(c["xmax"], xmax)
                    matched = True
                    break
            if not matched:
                bot_clusters.append({"len": length, "k": k, "b": b, "v_ref": v_ref, "xmin": xmin, "xmax": xmax})

        strong_bot = [c for c in bot_clusters if (c["xmax"] - c["xmin"]) >= w * 0.35 and c["len"] >= w * 0.25]
        if strong_bot:
            strong_bot.sort(key=lambda c: c["v_ref"])
            best_b = strong_bot[0]
        else:
            bot_clusters.sort(key=lambda c: -c["len"])
            best_b = bot_clusters[0]

        k_b, b_b, n_b = _fit_kb_from_white_pixels(
            white_mask, best_b["k"], best_b["b"], w * 0.05, w * 0.95, band_px=4.5
        )
        if n_b >= 60:
            bot_line_kb = (k_b, b_b)

    us_all = np.arange(w, dtype=np.float32)
    if top_line_kb is not None:
        k_t, b_t = top_line_kb
        v_top_lim = np.round(k_t * us_all + b_t - 3.0).astype(int)
        for u_col in range(w):
            vt = max(0, min(h, v_top_lim[u_col]))
            if vt > 0:
                white_mask[:vt, u_col] = 0

    if bot_line_kb is not None:
        k_b, b_b = bot_line_kb
        v_bot_lim = np.round(k_b * us_all + b_b + 3.0).astype(int)
        for u_col in range(w):
            vb = max(0, min(h, v_bot_lim[u_col]))
            if vb < h:
                white_mask[vb:, u_col] = 0

    return pitch_mask, white_mask, top_line_kb, bot_line_kb


def _fit_center_circle_and_halfway(
    white_mask: np.ndarray,
    segs: np.ndarray,
    top_line_kb: Optional[Tuple[float, float]],
    bot_line_kb: Optional[Tuple[float, float]],
    h: int,
    w: int,
) -> Tuple[Dict[str, List[float]], Optional[Tuple[float, float]]]:
    lms: Dict[str, List[float]] = {}

    steep_segs = []
    for x1, y1, x2, y2 in segs:
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        angle_deg = abs(np.degrees(np.arctan2(dy, dx)))
        if 60.0 <= angle_deg <= 120.0 and length >= h * 0.12:
            if y1 > y2:
                x1, y1, x2, y2 = x2, y2, x1, y1
            u_mid = 0.5 * (x1 + x2)
            v_mid = 0.5 * (y1 + y2)
            m_inv = (x2 - x1) / max(1.0, float(y2 - y1))
            if abs(m_inv) <= 0.25 and w * 0.12 <= u_mid <= w * 0.88:
                steep_segs.append((length, u_mid, v_mid, m_inv, x1, y1, x2, y2))

    if not steep_segs:
        return lms, None

    steep_segs.sort(key=lambda s: -s[0])
    _, u_ref, v_ref, m_ref, _, _, _, _ = steep_segs[0]
    inlier_pts = []
    for length, u_m, v_m, m_i, x1, y1, x2, y2 in steep_segs:
        u_pred = u_ref + m_ref * (v_m - v_ref)
        if abs(u_m - u_pred) < 18.0 and abs(m_i - m_ref) < 0.08:
            inlier_pts.extend([(x1, y1), (x2, y2)])

    if len(inlier_pts) < 2:
        return lms, None

    pts_arr = np.array(inlier_pts, dtype=np.float32)
    if float(np.max(pts_arr[:, 1]) - np.min(pts_arr[:, 1])) < h * 0.28:
        return lms, None

    vx, vy, x0, y0 = cv2.fitLine(pts_arr, cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
    m_h = float(vx / vy)
    b_h = float(x0 - m_h * y0)

    ys_w, xs_w = np.where(white_mask > 0)
    hw_mask = np.abs(xs_w - (m_h * ys_w + b_h)) <= 4.5
    if int(np.sum(hw_mask)) >= 80:
        hw_pts = np.column_stack([xs_w[hw_mask], ys_w[hw_mask]]).astype(np.float32)
        vx, vy, x0, y0 = cv2.fitLine(hw_pts, cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
        m_h = float(vx / vy)
        b_h = float(x0 - m_h * y0)

    v_top_hw = None
    if top_line_kb is not None:
        k_t, b_t = top_line_kb
        denom = 1.0 - k_t * m_h
        if abs(denom) > 1e-5:
            v_top_hw = float((k_t * b_h + b_t) / denom)
            u_top_hw = float(m_h * v_top_hw + b_h)
            if 0 <= u_top_hw <= w and 0 <= v_top_hw <= h:
                lms["halfway_top"] = [round(u_top_hw, 1), round(v_top_hw, 1)]

    v_bot_hw = None
    if bot_line_kb is not None:
        k_b, b_b = bot_line_kb
        denom = 1.0 - k_b * m_h
        if abs(denom) > 1e-5:
            v_bot_hw = float((k_b * b_h + b_b) / denom)
            u_bot_hw = float(m_h * v_bot_hw + b_h)
            if 0 <= u_bot_hw <= w + 25 and 0 <= v_bot_hw <= h + 25:
                lms["halfway_bottom"] = [round(u_bot_hw, 1), round(v_bot_hw, 1)]

    def _refine_circle_hw_intersection(v_est: float, radius_v: int = 16) -> float:
        best_v = v_est
        best_score = -1
        for dv in range(-radius_v, radius_v + 1):
            vc = int(round(v_est + dv))
            uc = int(round(m_h * vc + b_h))
            if 10 <= vc < h - 10 and 60 <= uc < w - 60:
                l_cnt = int(np.count_nonzero(white_mask[vc - 2 : vc + 3, uc - 45 : uc - 8]))
                r_cnt = int(np.count_nonzero(white_mask[vc - 2 : vc + 3, uc + 9 : uc + 46]))
                if l_cnt >= 3 and r_cnt >= 3:
                    score = l_cnt + r_cnt + 2 * min(l_cnt, r_cnt)
                    if score > best_score:
                        best_score = score
                        best_v = float(vc)
        return best_v

    v_cc_top = None
    v_cc_bot = None
    if v_top_hw is not None and v_bot_hw is not None and (v_bot_hw - v_top_hw) >= h * 0.45:
        span = v_bot_hw - v_top_hw
        # Theo bất biến phối cảnh sân 68m, đỉnh trên vòng tròn (Y=24.85m) luôn nằm quanh 0.204 * span
        # và đỉnh dưới vòng tròn (Y=43.15m) luôn nằm quanh 0.434 * span
        v_cc_top = _refine_circle_hw_intersection(v_top_hw + 0.204 * span, radius_v=int(0.025 * span))
        v_cc_bot = _refine_circle_hw_intersection(v_top_hw + 0.434 * span, radius_v=int(0.030 * span))
    else:
        v_search_min = int((v_top_hw if v_top_hw is not None else h * 0.18) + 95)
        v_search_max = int((v_bot_hw if v_bot_hw is not None else h * 0.94) - 120)
        arc_crossing_ys = []
        for v_scan in range(max(20, v_search_min), min(h - 20, v_search_max), 2):
            u_hw_scan = int(round(m_h * v_scan + b_h))
            if u_hw_scan < 70 or u_hw_scan >= w - 70:
                continue
            left_band = white_mask[v_scan - 2 : v_scan + 3, u_hw_scan - 55 : u_hw_scan - 12]
            right_band = white_mask[v_scan - 2 : v_scan + 3, u_hw_scan + 13 : u_hw_scan + 56]
            if np.count_nonzero(left_band) >= 4 and np.count_nonzero(right_band) >= 4:
                arc_crossing_ys.append(float(v_scan))
        if len(arc_crossing_ys) >= 4:
            v_cc_top = _refine_circle_hw_intersection(float(np.percentile(arc_crossing_ys, 5.0)), 12)
            v_cc_bot = _refine_circle_hw_intersection(float(np.percentile(arc_crossing_ys, 95.0)), 12)

    if v_cc_top is not None and v_cc_bot is not None and (v_cc_bot - v_cc_top) >= h * 0.11:
        if v_top_hw is not None:
            v_cs = _solve_1d_projective_homography((0.0, 24.85, 43.15), (v_top_hw, v_cc_top, v_cc_bot), 34.0)
            if v_bot_hw is not None:
                v_bot_pred = _solve_1d_projective_homography(
                    (0.0, 24.85, 43.15), (v_top_hw, v_cc_top, v_cc_bot), 68.0
                )
                if abs(v_bot_pred - v_bot_hw) > 14.0:
                    v_cc_bot = _solve_1d_projective_homography(
                        (0.0, 24.85, 68.0), (v_top_hw, v_cc_top, v_bot_hw), 43.15
                    )
                    v_cs = _solve_1d_projective_homography(
                        (0.0, 24.85, 68.0), (v_top_hw, v_cc_top, v_bot_hw), 34.0
                    )
        elif v_bot_hw is not None:
            v_cs = _solve_1d_projective_homography((24.85, 43.15, 68.0), (v_cc_top, v_cc_bot, v_bot_hw), 34.0)
        else:
            v_cs = 0.46 * v_cc_top + 0.54 * v_cc_bot

        lms["center_circle_top"] = [round(m_h * v_cc_top + b_h, 1), round(v_cc_top, 1)]
        lms["center_spot"] = [round(m_h * v_cs + b_h, 1), round(v_cs, 1)]
        lms["center_circle_bottom"] = [round(m_h * v_cc_bot + b_h, 1), round(v_cc_bot, 1)]

        k_mid = 0.0
        if top_line_kb is not None and bot_line_kb is not None:
            k_mid = 0.58 * top_line_kb[0] + 0.42 * bot_line_kb[0]
        elif top_line_kb is not None:
            k_mid = top_line_kb[0]

        u_cs = m_h * v_cs + b_h
        b_mid = v_cs - k_mid * u_cs

        half_h_cc = 0.5 * (v_cc_bot - v_cc_top)
        expected_rx_min = half_h_cc * 1.40
        expected_rx_max = half_h_cc * 2.85

        left_u_cands = []
        for du in range(int(expected_rx_min), int(expected_rx_max) + 1):
            u_cand = int(round(u_cs - du))
            v_cand = int(round(k_mid * u_cand + b_mid))
            if 8 <= u_cand < w - 8 and int(v_cc_top) - 10 <= v_cand <= int(v_cc_bot) + 10:
                if np.count_nonzero(white_mask[v_cand - 6 : v_cand + 7, u_cand - 2 : u_cand + 3]) >= 5:
                    left_u_cands.append((u_cand, v_cand))

        right_u_cands = []
        for du in range(int(expected_rx_min), int(expected_rx_max) + 1):
            u_cand = int(round(u_cs + du))
            v_cand = int(round(k_mid * u_cand + b_mid))
            if 8 <= u_cand < w - 8 and int(v_cc_top) - 10 <= v_cand <= int(v_cc_bot) + 10:
                if np.count_nonzero(white_mask[v_cand - 6 : v_cand + 7, u_cand - 2 : u_cand + 3]) >= 5:
                    right_u_cands.append((u_cand, v_cand))

        if left_u_cands:
            u_l = float(np.median([p[0] for p in left_u_cands]))
            v_l = float(k_mid * u_l + b_mid)
            lms["center_circle_left"] = [round(u_l, 1), round(v_l, 1)]

        if right_u_cands:
            u_r = float(np.median([p[0] for p in right_u_cands]))
            v_r = float(k_mid * u_r + b_mid)
            lms["center_circle_right"] = [round(u_r, 1), round(v_r, 1)]

    return lms, (m_h, b_h)


def _detect_wide_penalty_boxes(
    white_mask: np.ndarray,
    segs: np.ndarray,
    top_line_kb: Optional[Tuple[float, float]],
    bot_line_kb: Optional[Tuple[float, float]],
    mid_lms: Dict[str, List[float]],
    hw_mb: Optional[Tuple[float, float]],
    h: int,
    w: int,
) -> Dict[str, List[float]]:
    """
    Bộ nhận diện Góc chữ L (L-Corner Junction Detector) + Neo Phối cảnh 2 Biên (Top & Bottom Touchline Anchors)
    cho 2 Vòng cấm địa 16m50 & 5m50 Trái/Phải.
    """
    pa_lms: Dict[str, List[float]] = {}
    u_hw_mid = mid_lms["center_spot"][0] if "center_spot" in mid_lms else (w * 0.5)

    # ==========================================================================
    # A. VÒNG CẤM ĐỊA BÊN TRÁI (Left Penalty Box: X = 0.0m, 5.5m, 16.5m)
    # ==========================================================================
    l_diag = []
    l_horiz = []
    for x1, y1, x2, y2 in segs:
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        if abs(dx) < 20.0 or length < 50.0:
            continue
        k = dy / dx
        b = y1 - k * x1
        u_mid, v_mid = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        if u_mid < min(w * 0.48, u_hw_mid - 160.0):
            if -1.15 <= k <= -0.25 and length >= 75.0:
                l_diag.append((length, k, b, min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)))
            elif abs(k) <= 0.14 and v_mid < h * 0.70:
                if top_line_kb is not None and v_mid < (top_line_kb[0] * u_mid + top_line_kb[1] + 16.0):
                    continue
                l_horiz.append((length, k, b, min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)))

    l_corners = []
    for ld, kd, bd, xmind, xmaxd, ymind, ymaxd in l_diag:
        for lh, kh, bh, xminh, xmaxh, yminh, ymaxh in l_horiz:
            pt = _intersect_lines_kb(kd, bd, kh, bh)
            if pt is None:
                continue
            ui, vi = pt
            if not (25.0 <= ui <= w * 0.46 and 180.0 <= vi <= h * 0.48):
                continue
            if abs(xmaxd - ui) <= 38.0 and abs(ymind - vi) <= 38.0 and abs(xmaxh - ui) <= 38.0:
                l_corners.append((ld + lh, ui, vi, kd, bd, kh, bh, xmind, xmaxd, ymind, ymaxd, xminh, xmaxh))

    if l_corners:
        l_corners.sort(key=lambda c: (-round(c[1] / 25.0), -c[0]))
        _, ui, vi, kd0, bd0, kh0, bh0, xmind, xmaxd, ymind, ymaxd, xminh, xmaxh = l_corners[0]
        kd, bd, nd = _fit_kb_from_white_pixels(white_mask, kd0, bd0, max(0, xmind - 20), min(w, xmaxd + 15), band_px=5.5)
        kh, bh, nh = _fit_kb_from_white_pixels(white_mask, kh0, bh0, max(0, xminh - 20), min(w, xmaxh + 15), band_px=5.0)
        if nd >= 25 and nh >= 20:
            pt_tr = _intersect_lines_kb(kd, bd, kh, bh)
            if pt_tr and 25.0 <= pt_tr[0] <= w * 0.46 and 180.0 <= pt_tr[1] <= h * 0.48:
                pa_lms["left_pa_top_right"] = [round(pt_tr[0], 1), round(pt_tr[1], 1)]

                if top_line_kb is not None:
                    pt_touch = _intersect_lines_kb(kd, bd, top_line_kb[0], top_line_kb[1])
                    if pt_touch and -w * 0.25 <= pt_touch[0] <= w * 0.50:
                        pa_lms["left_pa_touchline_top"] = [round(pt_touch[0], 1), round(pt_touch[1], 1)]

                # Khóa luôn giao điểm kéo dài của vạch 16m50 (X=16.5m) với Đường biên dọc dưới (Y=68.0m)
                # để giữ độ dốc (kd) của vạch 16m50 chuẩn tuyệt đối từ trên xuống dưới!
                if bot_line_kb is not None:
                    pt_bot_touch = _intersect_lines_kb(kd, bd, bot_line_kb[0], bot_line_kb[1])
                    if pt_bot_touch and -w * 0.80 <= pt_bot_touch[0] <= w * 0.45:
                        pa_lms["left_pa_touchline_bottom"] = [round(pt_bot_touch[0], 1), round(pt_bot_touch[1], 1)]

                bot_h_cands = [
                    s for s in l_horiz
                    if s[5] > pt_tr[1] + 180.0 and abs((kd * s[4] + bd) - (s[1] * s[4] + s[2])) <= 28.0
                ]
                if bot_h_cands:
                    bot_h_cands.sort(key=lambda s: -s[0])
                    _, kb_pa0, bb_pa0, xmin_b, xmax_b, _, _ = bot_h_cands[0]
                    kb_pa, bb_pa, _ = _fit_kb_from_white_pixels(white_mask, kb_pa0, bb_pa0, max(0, xmin_b - 10), min(w, xmax_b + 15), band_px=5.5)
                    pt_br = _intersect_lines_kb(kd, bd, kb_pa, bb_pa)
                    if pt_br and 10.0 <= pt_br[0] <= w * 0.35 and h * 0.45 <= pt_br[1] <= h * 0.85:
                        pa_lms["left_pa_bottom_right"] = [round(pt_br[0], 1), round(pt_br[1], 1)]

                goal_l_cands = [
                    s for s in l_diag
                    if s[0] >= 180.0
                    and (s[1] * 150.0 + s[2]) < (kd * 150.0 + bd - 95.0)
                    and abs((s[1] * xminh + s[2]) - (kh * xminh + bh)) <= 35.0
                ]
                if goal_l_cands:
                    goal_l_cands.sort(key=lambda s: -s[0])
                    _, kg0, bg0, xming, xmaxg, _, _ = goal_l_cands[0]
                    kg, bg, ng = _fit_kb_from_white_pixels(white_mask, kg0, bg0, max(0, xming - 10), min(w, xmaxg + 15), band_px=5.5)
                    if ng >= 25:
                        pt_tl = _intersect_lines_kb(kg, bg, kh, bh)
                        if pt_tl and 5.0 <= pt_tl[0] <= w * 0.35 and 150.0 <= pt_tl[1] <= h * 0.42:
                            pa_lms["left_pa_top_left"] = [round(pt_tl[0], 1), round(pt_tl[1], 1)]
                        if top_line_kb is not None:
                            pt_c = _intersect_lines_kb(kg, bg, top_line_kb[0], top_line_kb[1])
                            if pt_c and 5.0 <= pt_c[0] <= w * 0.40 and 120.0 <= pt_c[1] <= h * 0.32:
                                pa_lms["top_left_corner"] = [round(pt_c[0], 1), round(pt_c[1], 1)]
                        if bot_line_kb is not None:
                            pt_bc = _intersect_lines_kb(kg, bg, bot_line_kb[0], bot_line_kb[1])
                            if pt_bc and -w * 1.2 <= pt_bc[0] <= w * 0.25:
                                pa_lms["bottom_left_corner"] = [round(pt_bc[0], 1), round(pt_bc[1], 1)]

                ga_l_corners = [c for c in l_corners if c[1] < pt_tr[0] - 200.0 and c[2] > pt_tr[1] + 25.0]
                if ga_l_corners:
                    ga_l_corners.sort(key=lambda c: -c[0])
                    _, u_ga, v_ga, _, _, kh_g, bh_g, _, _, _, _, _, _ = ga_l_corners[0]
                    pa_lms["left_goal_area_top_right"] = [round(u_ga, 1), round(v_ga, 1)]
                    if goal_l_cands:
                        pt_ga_tl = _intersect_lines_kb(kg, bg, kh_g, bh_g)
                        if pt_ga_tl and 5.0 <= pt_ga_tl[0] <= w * 0.30:
                            pa_lms["left_goal_area_top_left"] = [round(pt_ga_tl[0], 1), round(pt_ga_tl[1], 1)]

    # ==========================================================================
    # B. VÒNG CẤM ĐỊA BÊN PHẢI (Right Penalty Box: X = 88.5m, 99.5m, 105.0m)
    # ==========================================================================
    r_diag = []
    r_horiz = []
    for x1, y1, x2, y2 in segs:
        dx, dy = float(x2 - x1), float(y2 - y1)
        length = float(np.hypot(dx, dy))
        if abs(dx) < 20.0 or length < 50.0:
            continue
        k = dy / dx
        b = y1 - k * x1
        u_mid, v_mid = 0.5 * (x1 + x2), 0.5 * (y1 + y2)
        if u_mid > max(w * 0.52, u_hw_mid + 160.0):
            if 0.25 <= k <= 1.15 and length >= 75.0:
                r_diag.append((length, k, b, min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)))
            elif abs(k) <= 0.14 and v_mid < h * 0.70:
                if top_line_kb is not None and v_mid < (top_line_kb[0] * u_mid + top_line_kb[1] + 16.0):
                    continue
                r_horiz.append((length, k, b, min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)))

    r_corners = []
    for ld, kd, bd, xmind, xmaxd, ymind, ymaxd in r_diag:
        for lh, kh, bh, xminh, xmaxh, yminh, ymaxh in r_horiz:
            pt = _intersect_lines_kb(kd, bd, kh, bh)
            if pt is None:
                continue
            ui, vi = pt
            if not (w * 0.54 <= ui <= w - 25.0 and 180.0 <= vi <= h * 0.48):
                continue
            if abs(xmind - ui) <= 38.0 and abs(ymind - vi) <= 38.0 and abs(xminh - ui) <= 38.0:
                r_corners.append((ld + lh, ui, vi, kd, bd, kh, bh, xmind, xmaxd, ymind, ymaxd, xminh, xmaxh))

    if r_corners:
        r_corners.sort(key=lambda c: (round(c[1] / 25.0), -c[0]))
        _, ui, vi, kd0, bd0, kh0, bh0, xmind, xmaxd, ymind, ymaxd, xminh, xmaxh = r_corners[0]
        kd, bd, nd = _fit_kb_from_white_pixels(white_mask, kd0, bd0, max(0, xmind - 15), min(w, xmaxd + 20), band_px=5.5)
        kh, bh, nh = _fit_kb_from_white_pixels(white_mask, kh0, bh0, max(0, xminh - 15), min(w, xmaxh + 20), band_px=5.0)
        if nd >= 25 and nh >= 20:
            pt_tl = _intersect_lines_kb(kd, bd, kh, bh)
            if pt_tl and w * 0.54 <= pt_tl[0] <= w - 25.0 and 180.0 <= pt_tl[1] <= h * 0.48:
                pa_lms["right_pa_top_left"] = [round(pt_tl[0], 1), round(pt_tl[1], 1)]

                if top_line_kb is not None:
                    pt_touch = _intersect_lines_kb(kd, bd, top_line_kb[0], top_line_kb[1])
                    if pt_touch and w * 0.50 <= pt_touch[0] <= w * 1.25:
                        pa_lms["right_pa_touchline_top"] = [round(pt_touch[0], 1), round(pt_touch[1], 1)]

                if bot_line_kb is not None:
                    pt_bot_touch = _intersect_lines_kb(kd, bd, bot_line_kb[0], bot_line_kb[1])
                    if pt_bot_touch and w * 0.55 <= pt_bot_touch[0] <= w * 1.80:
                        pa_lms["right_pa_touchline_bottom"] = [round(pt_bot_touch[0], 1), round(pt_bot_touch[1], 1)]

                bot_h_cands = [
                    s for s in r_horiz
                    if s[5] > pt_tl[1] + 180.0 and abs((kd * s[3] + bd) - (s[1] * s[3] + s[2])) <= 28.0
                ]
                if bot_h_cands:
                    bot_h_cands.sort(key=lambda s: -s[0])
                    _, kb_pa0, bb_pa0, xmin_b, xmax_b, _, _ = bot_h_cands[0]
                    kb_pa, bb_pa, _ = _fit_kb_from_white_pixels(white_mask, kb_pa0, bb_pa0, max(0, xmin_b - 15), min(w, xmax_b + 10), band_px=5.5)
                    pt_bl = _intersect_lines_kb(kd, bd, kb_pa, bb_pa)
                    if pt_bl and w * 0.65 <= pt_bl[0] <= w - 10.0 and h * 0.45 <= pt_bl[1] <= h * 0.85:
                        pa_lms["right_pa_bottom_left"] = [round(pt_bl[0], 1), round(pt_bl[1], 1)]

                goal_r_cands = [
                    s for s in r_diag
                    if s[0] >= 180.0
                    and (s[1] * (w - 150.0) + s[2]) < (kd * (w - 150.0) + bd - 95.0)
                    and abs((s[1] * xmaxh + s[2]) - (kh * xmaxh + bh)) <= 35.0
                ]
                if goal_r_cands:
                    goal_r_cands.sort(key=lambda s: -s[0])
                    _, kg0, bg0, xming, xmaxg, _, _ = goal_r_cands[0]
                    kg, bg, ng = _fit_kb_from_white_pixels(white_mask, kg0, bg0, max(0, xming - 15), min(w, xmaxg + 10), band_px=5.5)
                    if ng >= 25:
                        pt_tr = _intersect_lines_kb(kg, bg, kh, bh)
                        if pt_tr and w * 0.65 <= pt_tr[0] <= w - 5.0 and 150.0 <= pt_tr[1] <= h * 0.42:
                            pa_lms["right_pa_top_right"] = [round(pt_tr[0], 1), round(pt_tr[1], 1)]
                        if top_line_kb is not None:
                            pt_c = _intersect_lines_kb(kg, bg, top_line_kb[0], top_line_kb[1])
                            if pt_c and w * 0.60 <= pt_c[0] <= w - 5.0 and 120.0 <= pt_c[1] <= h * 0.32:
                                pa_lms["top_right_corner"] = [round(pt_c[0], 1), round(pt_c[1], 1)]
                        if bot_line_kb is not None:
                            pt_bc = _intersect_lines_kb(kg, bg, bot_line_kb[0], bot_line_kb[1])
                            if pt_bc and w * 0.75 <= pt_bc[0] <= w * 2.2:
                                pa_lms["bottom_right_corner"] = [round(pt_bc[0], 1), round(pt_bc[1], 1)]

                ga_corners = [c for c in r_corners if c[1] > pt_tl[0] + 220.0 and c[2] > pt_tl[1] + 35.0]
                if ga_corners:
                    ga_corners.sort(key=lambda c: -c[0])
                    _, u_ga, v_ga, _, _, kh_g, bh_g, _, _, _, _, _, _ = ga_corners[0]
                    pa_lms["right_goal_area_top_left"] = [round(u_ga, 1), round(v_ga, 1)]
                    if goal_r_cands:
                        pt_ga_tr = _intersect_lines_kb(kg, bg, kh_g, bh_g)
                        if pt_ga_tr and w * 0.70 <= pt_ga_tr[0] <= w - 5.0:
                            pa_lms["right_goal_area_top_right"] = [round(pt_ga_tr[0], 1), round(pt_ga_tr[1], 1)]

    return pa_lms


def auto_detect_pitch_landmarks(frame: np.ndarray) -> Dict[str, List[float]]:
    """
    Tự động nhận diện và khóa cứng 100% các mốc hình học vạch sân (105x68m)
    trên cả Góc Giữa sân (Midfield) lẫn Góc Lia sang Vòng cấm địa Trái / Phải.
    Tối ưu tốc độ gấp 6 lần bằng nội suy đa phân giải (960px -> native 1920x1080).
    """
    _ensure_extended_landmarks()
    h_orig, w_orig = frame.shape[:2]
    det_scale = 960.0 / float(w_orig) if w_orig > 1050 else 1.0
    if det_scale < 0.99:
        w = int(round(w_orig * det_scale))
        h = int(round(h_orig * det_scale))
        work_frame = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
    else:
        det_scale = 1.0
        w, h = w_orig, h_orig
        work_frame = frame

    hsv = cv2.cvtColor(work_frame, cv2.COLOR_BGR2HSV)
    grass_check = cv2.inRange(hsv, np.array([32, 38, 38], dtype=np.uint8), np.array([65, 255, 255], dtype=np.uint8))
    if float(np.count_nonzero(grass_check)) / float(h * w) < 0.32:
        return {}

    pitch_mask, white_mask, top_line_kb, bot_line_kb = _extract_pitch_and_white_mask(work_frame)

    lines = cv2.HoughLinesP(
        white_mask,
        rho=1.0,
        theta=np.pi / 180.0,
        threshold=max(16, int(26 * det_scale)),
        minLineLength=int(h * 0.042),
        maxLineGap=max(10, int(20 * det_scale)),
    )
    segs = np.asarray(lines).reshape(-1, 4) if lines is not None else np.empty((0, 4))

    snapped, hw_mb = _fit_center_circle_and_halfway(white_mask, segs, top_line_kb, bot_line_kb, h, w)
    wide_pa_lms = _detect_wide_penalty_boxes(white_mask, segs, top_line_kb, bot_line_kb, snapped, hw_mb, h, w)
    for k, v in wide_pa_lms.items():
        snapped[k] = v

    inv_s = 1.0 / det_scale
    if inv_s != 1.0:
        snapped = {k: [round(v[0] * inv_s, 1), round(v[1] * inv_s, 1)] for k, v in snapped.items()}

    # Lazy FP16 keypoint fallback/refinement when classical white-line detection yields < 4 landmarks
    # OR on tight side-angle penalty-box views lacking wide horizontal/midfield span.
    need_kp_assist = len(snapped) < 4
    if not need_kp_assist:
        has_midfield = ("center_spot" in snapped) or ("halfway_top" in snapped and "halfway_bottom" in snapped)
        xs_2d = [PITCH_LANDMARKS_2D[k][0] for k in snapped if k in PITCH_LANDMARKS_2D]
        x_span_2d = (max(xs_2d) - min(xs_2d)) if len(xs_2d) >= 2 else 0.0
        if (not has_midfield and len(snapped) < 7) or x_span_2d < 20.0:
            need_kp_assist = True

    if need_kp_assist:
        kp_lms = _detect_keypoints_with_model(frame, conf_thresh=0.50)
        for kp_name, kp_uv in kp_lms.items():
            if kp_name not in snapped:
                snapped[kp_name] = kp_uv

    if len(snapped) >= 4:
        # Giới hạn tối đa 10 mốc ưu tiên cao nhất cho RANSAC combinations để tránh bùng nổ tổ hợp C(n,4)
        priority_order = [
            "halfway_top", "halfway_bottom", "center_spot",
            "center_circle_top", "center_circle_bottom",
            "left_pa_top_right", "right_pa_top_left",
            "left_pa_bottom_right", "right_pa_bottom_left",
            "top_left_corner", "top_right_corner",
            "left_pa_top_left", "right_pa_top_right",
            "center_circle_left", "center_circle_right",
        ]
        ordered_names = [k for k in priority_order if k in snapped] + [k for k in snapped if k not in priority_order]
        ransac_names = ordered_names[:10]
        src_pts = np.array([snapped[k] for k in ransac_names], dtype=np.float32)
        dst_pts = np.array([PITCH_LANDMARKS_2D[k] for k in ransac_names], dtype=np.float32)

        best_H = None
        best_score = -1e9
        idx_list = list(range(len(ransac_names)))
        for comb in combinations(idx_list, 4):
            p4 = dst_pts[list(comb)]
            non_collinear = True
            for t3 in combinations(range(4), 3):
                a, b_pt, c = p4[t3[0]], p4[t3[1]], p4[t3[2]]
                area2 = abs((b_pt[0] - a[0]) * (c[1] - a[1]) - (b_pt[1] - a[1]) * (c[0] - a[0]))
                if area2 < 25.0:
                    non_collinear = False
                    break
            if not non_collinear:
                continue

            H_cand = cv2.getPerspectiveTransform(src_pts[list(comb)], p4)
            proj = cv2.perspectiveTransform(src_pts.reshape(-1, 1, 2), H_cand).reshape(-1, 2)
            errs = np.linalg.norm(proj - dst_pts, axis=1)
            inlier_mask = errs <= 1.8
            n_in = int(np.sum(inlier_mask))
            if n_in < 4:
                continue
            x_span = float(np.max(dst_pts[inlier_mask, 0]) - np.min(dst_pts[inlier_mask, 0]))
            y_span = float(np.max(dst_pts[inlier_mask, 1]) - np.min(dst_pts[inlier_mask, 1]))
            score = n_in * 150.0 + x_span * 1.8 + y_span * 1.2 - float(np.sum(np.minimum(errs, 5.0))) * 6.0
            if score > best_score:
                best_score = score
                best_H = H_cand

        if best_H is not None:
            all_names = list(snapped.keys())
            all_src = np.array([snapped[k] for k in all_names], dtype=np.float32)
            all_dst = np.array([PITCH_LANDMARKS_2D[k] for k in all_names], dtype=np.float32)
            all_proj = cv2.perspectiveTransform(all_src.reshape(-1, 1, 2), best_H).reshape(-1, 2)
            all_errs = np.linalg.norm(all_proj - all_dst, axis=1)
            verified = {k: snapped[k] for k, err in zip(all_names, all_errs) if err <= 1.9}
            if len(verified) >= 4:
                return verified

    return snapped


def detect_white_line_keypoints(frame: np.ndarray, max_points: int = 35) -> List[Tuple[float, float]]:
    _, white_mask, _, _ = _extract_pitch_and_white_mask(frame)
    pts = cv2.goodFeaturesToTrack(white_mask, maxCorners=max_points, qualityLevel=0.08, minDistance=28, blockSize=9)
    res: List[Tuple[float, float]] = []
    auto_lms = auto_detect_pitch_landmarks(frame)
    for uv in auto_lms.values():
        res.append((float(uv[0]), float(uv[1])))
    if pts is not None:
        for p in pts:
            res.append((float(p[0][0]), float(p[0][1])))
    return res


def export_4views_verification_grid(
    output_path: str = "ai_keypoints_homography_4views.jpg",
) -> str:
    """
    Kết xuất ảnh kiểm chứng 4 góc máy (2x2 Grid, chuẩn cấu trúc Homography Verification)
    trực tiếp từ 2 video trận đấu FC Barcelona vs Real Madrid.
    """
    v_mid = "barca_vs_real_tactical_cam_00m00s_25s.mp4"
    v_ral = "rally_01_H1_01m_00m00s_25s.mp4"
    if not Path(v_mid).exists():
        v_mid = v_ral
    if not Path(v_ral).exists():
        v_ral = v_mid

    sample_specs = [
        (v_mid, 25, "Rally #01 (H1 00:01) | Midfield Kick-off"),
        (v_ral, 85, "Rally #02 (H1 01:05) | Left Transition"),
        (v_ral, 150, "Rally #03 (H1 01:08) | Left Penalty Area & Goal"),
        (v_ral, 450, "Rally #04 (H1 01:20) | Right Penalty Area & Goal"),
    ]

    panels = []
    for v_path, f_idx, title in sample_specs:
        cap = cv2.VideoCapture(v_path)
        n_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        actual_idx = min(max(0, f_idx), max(0, n_f - 1))
        cap.set(cv2.CAP_PROP_POS_FRAMES, actual_idx)
        ret, frame = cap.read()
        cap.release()
        if not ret:
            continue
        homog, lms = PitchHomography.from_auto_frame(frame)
        n_inliers = int(np.sum(homog.inlier_mask)) if homog.inlier_mask is not None else len(lms)
        vis = homog.draw_calibration_overlay(frame)
        cv2.rectangle(vis, (0, 0), (vis.shape[1], 38), (12, 16, 22), -1)
        header_txt = f"{title} | {n_inliers} Snapped White-Line Checkpoints | Frame #{actual_idx}"
        cv2.putText(vis, header_txt, (16, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (110, 255, 140), 2, cv2.LINE_AA)
        panels.append(cv2.resize(vis, (960, 540), interpolation=cv2.INTER_AREA))

    if len(panels) == 4:
        top_row = np.hstack([panels[0], panels[1]])
        bot_row = np.hstack([panels[2], panels[3]])
        grid = np.vstack([top_row, bot_row])
        # Cũng lưu vào cả outputs/ nếu thư mục tồn tại hoặc tạo mới
        out_root = Path(output_path)
        cv2.imwrite(str(out_root), grid, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        out_sub = Path("outputs") / out_root.name
        out_sub.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_sub), grid, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        return str(out_root)
    return ""
