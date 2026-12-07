"""
BƯỚC 1 - PHÁT HIỆN & ĐA ĐỐI TƯỢNG TRACKING (YOLOv11 + BoT-SORT tối ưu NVIDIA CUDA FP16):
Sử dụng mô hình Roboflow 4-Classes (`ball`, `goalkeeper`, `player`, `referee`) kết hợp BoT-SORT
tích hợp trong Ultralytics để phát hiện cầu thủ FC Barcelona, Real Madrid, Trọng tài + QUẢ BÓNG,
gán ID duy nhất (`track_id`) xuyên suốt các frame và trích xuất tọa độ bàn chân (`foot_uv`)
chuẩn bị cho bước Homography 105x68m.

Tự động kích hoạt tăng tốc phần cứng NVIDIA GPU (CUDA + FP16 Tensor Cores) nếu máy có card rời.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import cv2
import numpy as np
import torch
try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

from config import PERSON_CLASS_ID, SPORTS_BALL_CLASS_ID, ROBOFLOW_CLASS_ROLES, TEAM_COLORS_BGR


def get_optimal_device() -> Tuple[str, bool]:
    """Tự động phát hiện NVIDIA GPU (CUDA) và bật FP16 (half precision) để tối đa hóa tốc độ & độ chính xác."""
    if torch.cuda.is_available():
        return "cuda:0", True
    return "cpu", False


def resolve_yolo_weights_path(model_path: str = "models/football-players-detection.pt") -> str:
    """
    Tự động dò tìm file trọng số `.pt` hợp lệ từ đường dẫn truyền vào hoặc thư mục
    `football_ai_roboflow_4classes BARCA` / `models/`.
    """
    p = Path(model_path)
    if p.is_file():
        return str(p)
    if p.is_dir():
        for sub in ("weights/best.pt", "best.pt", "weights/last.pt", "last.pt"):
            if (p / sub).is_file():
                return str(p / sub)
        pts = sorted(p.rglob("*.pt"))
        if pts:
            return str(pts[0])

    # Dò tìm trong các thư mục phổ biến của dự án
    search_Candidates = [
        Path("football_ai_roboflow_4classes BARCA/weights/best.pt"),
        Path("football_ai_roboflow_4classes BARCA/best.pt"),
        Path("models/football_ai_roboflow_4classes BARCA.pt"),
        Path("models/football_ai_roboflow_4classes_BARCA.pt"),
        Path("models/football-players-detection.pt"),
        Path("models/best.pt"),
    ]
    for cand in search_Candidates:
        if cand.is_file():
            return str(cand)

    for folder_name in ("football_ai_roboflow_4classes BARCA", "models"):
        folder = Path(folder_name)
        if folder.is_dir():
            for pt in sorted(folder.rglob("*.pt")):
                low = pt.name.lower()
                if "pitch" not in low and "keypoint" not in low:
                    return str(pt)

    return model_path


@dataclass
class TrackedPlayer:
    """Thông tin của 1 cầu thủ trong 1 frame sau khi qua YOLO + BoT-SORT/ByteTrack."""
    frame_idx: int
    track_id: int
    bbox: Tuple[float, float, float, float]  # (x1, y1, x2, y2) trên khung hình camera
    confidence: float
    foot_uv: Tuple[float, float]             # Điểm chạm đất: ((x1 + x2)/2, y2)
    team_id: int = 0                         # 0 = FC BARCELONA, 1 = REAL MADRID, -1 = Trọng tài, 9 = chưa rõ
    pitch_xy: Optional[Tuple[float, float]] = None  # Tọa độ 2D trên sa bàn 105x68m sau khi bẻ góc
    role: str = "player"                     # player | goalkeeper | referee
    jersey_color: Optional[Tuple[float, float, float]] = None  # Màu áo trung bình (BGR)
    player_name: Optional[str] = None        # Tên định danh cầu thủ Barça (vd: "#10 Yamal", "#8 Pedri")


@dataclass
class BallDetection:
    """Quả bóng (conf cao nhất) trong 1 frame."""
    frame_idx: int
    bbox: Tuple[float, float, float, float]
    confidence: float
    foot_uv: Tuple[float, float]             # Điểm tâm quả bóng / điểm tiếp đất
    pitch_xy: Optional[Tuple[float, float]] = None


class PlayerDetectorTracker:
    """
    Wrapper kết hợp YOLOv11 (Roboflow 4-Classes) + BoT-SORT / ByteTrack.
    Tự động ưu tiên chạy trên NVIDIA GPU (CUDA FP16) ở độ phân giải cao (1280/1600) để bắt bóng nhỏ chính xác.
    """

    def __init__(
        self,
        model_path: str = "models/football-players-detection.pt",
        tracker_config: str = "botsort.yaml",
        conf_threshold: float = 0.30,
        iou_threshold: float = 0.50,
        device: Optional[str] = None,
        ball_conf_threshold: float = 0.15,
        imgsz: int = 1280,
    ):
        auto_dev, auto_half = get_optimal_device()
        self.device = device if device is not None else auto_dev
        self.use_half = bool(auto_half and str(self.device).startswith("cuda"))
        resolved_weights = resolve_yolo_weights_path(model_path)
        self.model = YOLO(resolved_weights)
        self.tracker_config = tracker_config
        self.conf_threshold = conf_threshold
        self.keep_conf = min(0.15, conf_threshold)
        self._confirmed_tids: set = set()
        self.ball_conf_threshold = ball_conf_threshold
        self.iou_threshold = iou_threshold
        self.imgsz = imgsz
        self.role_by_class = self._build_role_map(self.model.names)

    @staticmethod
    def _build_role_map(names: Dict[int, str]) -> Dict[int, str]:
        alias_map = {
            **{k.lower(): v for k, v in ROBOFLOW_CLASS_ROLES.items()},
            "ball": "ball",
            "sports ball": "ball",
            "sports-ball": "ball",
            "soccer-ball": "ball",
            "football": "ball",
            "goalkeeper": "goalkeeper",
            "goal-keeper": "goalkeeper",
            "gk": "goalkeeper",
            "player": "player",
            "players": "player",
            "person": "player",
            "referee": "referee",
            "ref": "referee",
            "official": "referee",
        }
        mapping = {}
        for cid, n in dict(names).items():
            key = str(n).strip().lower()
            if key in alias_map:
                mapping[int(cid)] = alias_map[key]
        if mapping:
            return mapping
        return {PERSON_CLASS_ID: "player", SPORTS_BALL_CLASS_ID: "ball"}

    @staticmethod
    def get_foot_position(bbox: Tuple[float, float, float, float], is_ball: bool = False) -> Tuple[float, float]:
        x1, y1, x2, y2 = bbox
        u = float((x1 + x2) / 2.0)
        if is_ball:
            v = float((y1 + y2) / 2.0)
        else:
            # Điểm tiếp đất thực tế của 2 bàn chân nằm cao hơn mép dưới bbox ~3% chiều cao hộp
            v = float(y2 - max(0.0, (y2 - y1) * 0.03))
        return (u, v)

    @staticmethod
    def extract_jersey_color(frame: np.ndarray, bbox: Tuple[float, float, float, float]) -> np.ndarray:
        """
        Trích xuất màu áo chủ đạo ở nửa trên của cơ thể cầu thủ (Torso region)
        để phân biệt FC Barcelona (Blaugrana) vs Real Madrid (Trắng). Loại bỏ các pixel cỏ xanh lọt vào bbox.
        """
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = [int(v) for v in bbox]
        box_h = max(1, y2 - y1)
        box_w = max(1, x2 - x1)
        crop_y1 = max(0, y1 + int(box_h * 0.16))
        crop_y2 = min(h, y1 + int(box_h * 0.48))
        crop_x1 = max(0, x1 + int(box_w * 0.24))
        crop_x2 = min(w, x2 - int(box_w * 0.24))

        crop = frame[crop_y1:crop_y2, crop_x1:crop_x2]
        if crop.size == 0:
            return np.array([0.0, 0.0, 0.0])

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        # Chỉ lọc đúng dải màu mặt cỏ xanh lá (Hue 32..68), bảo toàn tuyệt đối màu áo xanh lam Blaugrana (Hue 95..125)
        grass = (hsv[..., 0] >= 32) & (hsv[..., 0] <= 68) & (hsv[..., 1] >= 40)
        pixels = crop[~grass]
        if pixels.shape[0] < 8:
            pixels = crop.reshape(-1, 3)
        return np.median(pixels, axis=0)

    @staticmethod
    def _bbox_iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
        ix1 = max(a[0], b[0])
        iy1 = max(a[1], b[1])
        ix2 = min(a[2], b[2])
        iy2 = min(a[3], b[3])
        iw = max(0.0, ix2 - ix1)
        ih = max(0.0, iy2 - iy1)
        inter = iw * ih
        if inter <= 0.0:
            return 0.0
        area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
        area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
        return float(inter / (area_a + area_b - inter))

    def process_frame_full(
        self, frame: np.ndarray, frame_idx: int
    ) -> Tuple[List[TrackedPlayer], Optional[BallDetection]]:
        fh, fw = frame.shape[:2]
        results = self.model.track(
            source=frame,
            persist=True,
            tracker=self.tracker_config,
            conf=min(self.conf_threshold, self.ball_conf_threshold),
            iou=self.iou_threshold,
            classes=list(self.role_by_class.keys()),
            imgsz=self.imgsz,
            device=self.device,
            verbose=False,
        )

        tracked_players: List[TrackedPlayer] = []
        ball: Optional[BallDetection] = None
        if not results or len(results) == 0:
            return tracked_players, ball

        boxes = results[0].boxes
        if boxes is None or len(boxes) == 0:
            return tracked_players, ball

        xyxy_list = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        cls_ids = boxes.cls.int().cpu().numpy()
        track_ids = boxes.id.int().cpu().numpy() if boxes.id is not None else np.full(len(xyxy_list), -1)

        raw_candidates: List[TrackedPlayer] = []
        for bbox, tid, conf, cid in zip(xyxy_list, track_ids, confs, cls_ids):
            role = self.role_by_class.get(int(cid))
            if role is None:
                continue
            bbox_tuple = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))

            if role == "ball":
                foot_uv = self.get_foot_position(bbox_tuple, is_ball=True)
                if conf >= self.ball_conf_threshold and (ball is None or conf > ball.confidence):
                    ball = BallDetection(frame_idx, bbox_tuple, float(conf), foot_uv)
                continue

            if tid < 0:
                continue
            if conf >= self.conf_threshold:
                self._confirmed_tids.add(int(tid))
            elif not (int(tid) in self._confirmed_tids and conf >= self.keep_conf):
                continue

            foot_uv = self.get_foot_position(bbox_tuple, is_ball=False)

            # Chống nhận nhầm hậu vệ/tiền vệ ở khu vực giữa sân thành thủ môn (Goalkeeper false positive):
            # Nếu một cầu thủ đứng ở khu vực trung lộ khung hình (24%..76% chiều ngang) mà bị model gắn nhãn goalkeeper
            # với độ tự tin vừa phải, chuyển role về "player" để không bị khóa nhầm thành thủ môn Joan Garcia (#1).
            if role == "goalkeeper" and (fw * 0.24 <= foot_uv[0] <= fw * 0.76) and conf < 0.82:
                role = "player"

            color = self.extract_jersey_color(frame, bbox_tuple)
            raw_candidates.append(
                TrackedPlayer(
                    frame_idx=frame_idx,
                    track_id=int(tid),
                    bbox=bbox_tuple,
                    confidence=float(conf),
                    foot_uv=foot_uv,
                    team_id=-1 if role == "referee" else 9,
                    role=role,
                    jersey_color=(float(color[0]), float(color[1]), float(color[2])),
                )
            )

        # Khử trùng lặp Class-Agnostic NMS (tránh 1 cầu thủ bị đóng 2 khung `player` + `goalkeeper` / `referee` đè lên nhau)
        raw_candidates.sort(key=lambda p: -p.confidence)
        for cand in raw_candidates:
            duplicate = False
            for kept in tracked_players:
                if self._bbox_iou(cand.bbox, kept.bbox) >= 0.65:
                    duplicate = True
                    break
            if not duplicate:
                tracked_players.append(cand)

        return tracked_players, ball

    def process_frame(self, frame: np.ndarray, frame_idx: int) -> List[TrackedPlayer]:
        return self.process_frame_full(frame, frame_idx)[0]

    @staticmethod
    def draw_tracks_on_frame(
        frame: np.ndarray,
        players: List[TrackedPlayer],
        highlight_player_id: Optional[int] = None,
        player_names: Optional[Dict[int, Dict[str, str]]] = None,
    ) -> np.ndarray:
        """
        Vẽ elip dưới chân cầu thủ (phong cách K+ / Sky Sports) kèm tên cầu thủ FC Barcelona hoặc ID.
        Bỏ qua vẽ nhãn thủ môn Joan Garcia (#1) để tránh rối hình và nhầm lẫn với hậu vệ.
        """
        annotated = frame.copy()
        player_names = player_names or {}
        for p in players:
            p_info = player_names.get(p.track_id) or {}
            # Bỏ qua vẽ box/nhãn của thủ môn Joan Garcia (#1) theo đúng thiết kế trên giao diện Web
            if p.role == "goalkeeper" or str(p_info.get("number", "")) == "1" or p_info.get("slot") == "GK":
                continue

            x1, y1, x2, y2 = [int(v) for v in p.bbox]
            u, v = [int(c) for c in p.foot_uv]
            bw = max(14, x2 - x1)

            is_target = highlight_player_id is not None and p.track_id == highlight_player_id
            color = (0, 255, 255) if is_target else TEAM_COLORS_BGR.get(p.team_id, TEAM_COLORS_BGR[9])
            thickness = 3 if is_target else 2

            # Vẽ vòng elip kép dưới chân cầu thủ Barça để nổi bật trên mặt cỏ
            cv2.ellipse(
                annotated,
                center=(u, v),
                axes=(int(bw * 0.58), int(bw * 0.23)),
                angle=0.0,
                startAngle=-40,
                endAngle=220,
                color=color,
                thickness=thickness,
                lineType=cv2.LINE_AA,
            )
            if p.team_id == 0:
                cv2.ellipse(
                    annotated,
                    center=(u, v),
                    axes=(int(bw * 0.44), int(bw * 0.16)),
                    angle=0.0,
                    startAngle=-30,
                    endAngle=210,
                    color=(255, 255, 255),
                    thickness=1,
                    lineType=cv2.LINE_AA,
                )

            if p.role == "referee" or p.team_id == -1:
                label = "REF"
            elif p_info and p.team_id == 0:
                label = p_info.get("short", p_info.get("label", f"FCB#{p.track_id}"))
            else:
                label = f"{p.track_id}"

            font_scale = 0.46 if p.team_id == 0 else 0.42
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
            bx1, by1 = u - tw // 2 - 5, v + 5
            bx2, by2 = u + tw // 2 + 5, v + th + 13
            cv2.rectangle(annotated, (bx1, by1), (bx2, by2), color, -1)
            if p.team_id == 0:
                is_hard_lock = bool(p_info and p_info.get("id_method") == "HARD_LOCK_JERSEY")
                border_col = (0, 215, 255) if is_hard_lock else (255, 255, 255)
                cv2.rectangle(annotated, (bx1, by1), (bx2, by2), border_col, 2 if is_hard_lock else 1)
            text_color = (0, 0, 0) if (p.role == "referee" or p.team_id in (-1, 1) or is_target) else (255, 255, 255)
            cv2.putText(
                annotated,
                label,
                (u - tw // 2, v + th + 9),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                text_color,
                1,
                cv2.LINE_AA,
            )

        return annotated

    @staticmethod
    def draw_ball_on_frame(frame: np.ndarray, ball: Optional[BallDetection]) -> np.ndarray:
        if ball is None:
            return frame
        x1, y1, x2, y2 = [int(v) for v in ball.bbox]
        cx = (x1 + x2) // 2
        pts = np.array([[cx, y1 - 4], [cx - 7, y1 - 16], [cx + 7, y1 - 16]], dtype=np.int32)
        cv2.fillPoly(frame, [pts], (0, 255, 255), cv2.LINE_AA)
        cv2.polylines(frame, [pts], True, (0, 0, 0), 1, cv2.LINE_AA)
        return frame
