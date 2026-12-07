"""
JERSEY NUMBER OCR & HYBRID IDENTITY VOTING ENGINE (VisionPitch — TactiVision Insight Edition)
Lazy-loads `JERSEY_OCR_MODEL_PATH` (`models/mu_jersey_cnn.pt`, ~2.6 MB) on CUDA/CPU under
`torch.inference_mode()`. Strictly gated by `bbox_height >= 55px` and `confidence >= 0.70`.
"""

from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from config import JERSEY_OCR_MODEL_PATH


def _parse_jersey_label(raw_label: Any) -> Optional[int]:
    """Converts a class label (int or str like '#10', '10', 'jersey_10') to a valid jersey number (1..99)."""
    if raw_label is None:
        return None
    if isinstance(raw_label, (int, np.integer)):
        num = int(raw_label)
        return num if 1 <= num <= 99 else None
    text = str(raw_label).strip().lower()
    if not text or text in {"none", "unknown", "bg", "background", "no_number", "0", "-1"}:
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return None
    num = int(digits)
    return num if 1 <= num <= 99 else None


class _CompactJerseyCNN(nn.Module):
    """Fallback architecture matcher when checkpoint stores a raw sequential CNN state_dict."""

    def __init__(self, in_channels: int, conv_channels: List[int], num_classes: int):
        super().__init__()
        layers: List[nn.Module] = []
        c_in = in_channels
        for c_out in conv_channels:
            layers.extend([
                nn.Conv2d(c_in, c_out, kernel_size=3, padding=1),
                nn.BatchNorm2d(c_out),
                nn.ReLU(inplace=True),
                nn.MaxPool2d(2),
            ])
            c_in = c_out
        self.features = nn.Sequential(*layers)
        self.pool = nn.AdaptiveAvgPool2d((1, 1))
        self.classifier = nn.Linear(c_in, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.features(x)
        x = self.pool(x).flatten(1)
        return self.classifier(x)


class _JerseyOCRSingleton:
    """Lazy-loaded FP16/FP32 singleton wrapper for `models/mu_jersey_cnn.pt`."""

    def __init__(self, model_path: Path = JERSEY_OCR_MODEL_PATH):
        self.model_path = Path(model_path)
        self.device: str = "cuda:0" if torch.cuda.is_available() else "cpu"
        self.use_half: bool = False
        self.model: Optional[nn.Module] = None
        self.idx_to_jersey: Dict[int, Optional[int]] = {}
        self.in_channels: int = 3
        self.input_size: Tuple[int, int] = (64, 64)  # (width, height)
        self._load_attempted: bool = False
        self._available: bool = False

    def _extract_class_mapping(self, meta_obj: Any, num_classes: int) -> Dict[int, Optional[int]]:
        mapping: Dict[int, Optional[int]] = {}
        if isinstance(meta_obj, dict):
            for k, v in meta_obj.items():
                try:
                    idx = int(k)
                    mapping[idx] = _parse_jersey_label(v)
                except (TypeError, ValueError):
                    continue
        elif isinstance(meta_obj, (list, tuple)):
            for idx, v in enumerate(meta_obj):
                mapping[idx] = _parse_jersey_label(v)

        if not mapping:
            # Default direct index mapping (0 = background/unreadable, 1..99 = jersey number)
            for idx in range(num_classes):
                mapping[idx] = idx if 1 <= idx <= 99 else None
        return mapping

    def _infer_input_spec_from_module(self, mod: nn.Module) -> None:
        for layer in mod.modules():
            if isinstance(layer, nn.Conv2d):
                self.in_channels = int(layer.in_channels)
                break

    def _try_build_from_state_dict(self, state_dict: Dict[str, torch.Tensor]) -> Optional[nn.Module]:
        """Attempts exact-match reconstruction only when keys match _CompactJerseyCNN cleanly."""
        conv_weights = [
            (k, v)
            for k, v in state_dict.items()
            if isinstance(v, torch.Tensor) and v.ndim == 4 and "weight" in k
        ]
        linear_weights = [
            (k, v)
            for k, v in state_dict.items()
            if isinstance(v, torch.Tensor) and v.ndim == 2 and "weight" in k
        ]
        if not conv_weights or not linear_weights:
            return None

        in_ch = int(conv_weights[0][1].shape[1])
        conv_chs = [int(w.shape[0]) for _, w in conv_weights]
        num_classes = int(linear_weights[-1][1].shape[0])
        self.in_channels = in_ch

        candidate = _CompactJerseyCNN(in_ch, conv_chs, num_classes)
        try:
            candidate.load_state_dict(state_dict, strict=True)
            return candidate
        except Exception:
            return None

    def ensure_loaded(self) -> bool:
        if self._load_attempted:
            return self._available
        self._load_attempted = True

        if not self.model_path.is_file():
            print(f"[JerseyOCR] Model not found at {self.model_path}; OCR voting disabled.")
            return False

        # 1. Try TorchScript archive first
        try:
            scripted = torch.jit.load(str(self.model_path), map_location=self.device)
            scripted.eval()
            self.model = scripted
            raw_classes = getattr(scripted, "classes", None) or getattr(scripted, "idx_to_class", None)
            self._infer_input_spec_from_module(scripted)
            num_cls = len(raw_classes) if raw_classes is not None else 100
            self.idx_to_jersey = self._extract_class_mapping(raw_classes, num_cls)
            self._configure_precision()
            self._available = True
            print(
                f"[JerseyOCR] Loaded TorchScript CNN: {self.model_path} "
                f"| device={self.device} | fp16={self.use_half}"
            )
            return True
        except Exception:
            pass

        # 2. Try standard PyTorch checkpoint / pickled nn.Module
        try:
            ckpt = torch.load(str(self.model_path), map_location=self.device, weights_only=False)
        except Exception as exc:
            print(f"[JerseyOCR] Failed to load {self.model_path} ({exc}); OCR voting disabled.")
            return False

        loaded_mod: Optional[nn.Module] = None
        raw_classes: Any = None
        num_classes = 100

        if isinstance(ckpt, nn.Module):
            loaded_mod = ckpt
            raw_classes = getattr(ckpt, "classes", None) or getattr(ckpt, "idx_to_class", None)
        elif isinstance(ckpt, dict):
            raw_classes = (
                ckpt.get("idx_to_class")
                or ckpt.get("classes")
                or ckpt.get("class_names")
                or ckpt.get("jerseys")
            )
            in_sz = ckpt.get("input_size") or ckpt.get("img_size")
            if isinstance(in_sz, int) and in_sz >= 16:
                self.input_size = (in_sz, in_sz)
            elif isinstance(in_sz, (list, tuple)) and len(in_sz) == 2:
                self.input_size = (int(in_sz[0]), int(in_sz[1]))

            if isinstance(ckpt.get("model"), nn.Module):
                loaded_mod = ckpt["model"]
            else:
                sd = ckpt.get("model_state_dict") or ckpt.get("state_dict")
                if sd is None and all(isinstance(v, torch.Tensor) for v in ckpt.values()):
                    sd = ckpt
                if isinstance(sd, dict):
                    loaded_mod = self._try_build_from_state_dict(sd)

        if loaded_mod is None:
            print(f"[JerseyOCR] Unsupported checkpoint schema in {self.model_path}; OCR voting disabled.")
            return False

        loaded_mod = loaded_mod.to(self.device)
        loaded_mod.eval()
        self._infer_input_spec_from_module(loaded_mod)

        # Infer output class count safely
        for mod in reversed(list(loaded_mod.modules())):
            if isinstance(mod, nn.Linear):
                num_classes = int(mod.out_features)
                break

        self.model = loaded_mod
        self.idx_to_jersey = self._extract_class_mapping(raw_classes, num_classes)
        self._configure_precision()
        self._available = True
        print(
            f"[JerseyOCR] Loaded CNN: {self.model_path} | device={self.device} "
            f"| fp16={self.use_half} | classes={num_classes}"
        )
        return True

    def _configure_precision(self) -> None:
        if self.model is None or not self.device.startswith("cuda"):
            self.use_half = False
            return
        try:
            self.model.half()
            dummy = torch.zeros(
                (1, self.in_channels, self.input_size[1], self.input_size[0]),
                device=self.device,
                dtype=torch.float16,
            )
            with torch.inference_mode():
                _ = self.model(dummy)
            self.use_half = True
        except Exception:
            self.model.float()
            self.use_half = False

    def predict_crop(self, crop_bgr: np.ndarray) -> Optional[Tuple[int, float]]:
        if not self.ensure_loaded() or self.model is None:
            return None
        if crop_bgr is None or crop_bgr.size == 0 or crop_bgr.shape[0] < 8 or crop_bgr.shape[1] < 8:
            return None

        w_in, h_in = self.input_size
        resized = cv2.resize(crop_bgr, (w_in, h_in), interpolation=cv2.INTER_LINEAR)

        if self.in_channels == 1:
            gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0
            arr = gray[None, None, :, :]
        else:
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            arr = np.transpose(rgb, (2, 0, 1))[None, :, :, :]

        tensor = torch.from_numpy(np.ascontiguousarray(arr)).to(self.device)
        if self.use_half:
            tensor = tensor.half()

        try:
            with torch.inference_mode():
                logits = self.model(tensor)
                if isinstance(logits, (tuple, list)):
                    logits = logits[0]
                probs = F.softmax(logits.float(), dim=-1).squeeze(0)
                conf_t, cls_t = torch.max(probs, dim=-1)
                cls_idx = int(cls_t.item())
                conf = float(conf_t.item())
        except Exception:
            return None

        jersey_num = self.idx_to_jersey.get(cls_idx)
        if jersey_num is None:
            return None
        return int(jersey_num), round(conf, 4)


_OCR_SINGLETON: Optional[_JerseyOCRSingleton] = None


def _get_ocr_singleton() -> _JerseyOCRSingleton:
    global _OCR_SINGLETON
    if _OCR_SINGLETON is None:
        _OCR_SINGLETON = _JerseyOCRSingleton(JERSEY_OCR_MODEL_PATH)
    return _OCR_SINGLETON


def read_jersey_vote(
    frame: np.ndarray,
    bbox: Tuple[float, float, float, float],
    min_bbox_h: float = 55.0,
    min_conf: float = 0.70,
) -> Optional[Tuple[int, float]]:
    """
    Reads a player's jersey number from the upper-torso/back ROI using lazy-loaded `mu_jersey_cnn.pt`.
    Strictly enforces `bbox_height >= min_bbox_h` (default 55.0px) and `conf >= min_conf` (default 0.70).
    Returns `(jersey_number, conf)` or `None`.
    """
    if frame is None or frame.size == 0 or bbox is None or len(bbox) != 4:
        return None

    fh, fw = frame.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox]
    bw = x2 - x1
    bh = y2 - y1
    if bh < float(min_bbox_h) or bw < 14.0:
        return None

    # Torso / upper-back jersey number ROI
    cy1 = max(0, min(fh - 1, int(round(y1 + bh * 0.14))))
    cy2 = max(cy1 + 1, min(fh, int(round(y1 + bh * 0.56))))
    cx1 = max(0, min(fw - 1, int(round(x1 + bw * 0.16))))
    cx2 = max(cx1 + 1, min(fw, int(round(x2 - bw * 0.16))))

    crop = frame[cy1:cy2, cx1:cx2]
    if crop.size == 0 or crop.shape[0] < 8 or crop.shape[1] < 8:
        return None

    pred = _get_ocr_singleton().predict_crop(crop)
    if pred is None:
        return None

    jersey_num, conf = pred
    if conf < float(min_conf):
        return None
    return (int(jersey_num), float(conf))


class HybridIdentityEngine:
    """
    Track-level jersey OCR vote accumulator compatible with existing pipeline callers.
    Collects high-confidence votes via `read_jersey_vote()` and resolves locked jersey IDs per track.
    """

    def __init__(
        self,
        device: str = "cpu",
        min_bbox_h: float = 55.0,
        min_conf: float = 0.70,
    ):
        self.device = device
        self.min_bbox_h = float(min_bbox_h)
        self.min_conf = float(min_conf)
        self.samples: Dict[int, Dict[int, float]] = defaultdict(lambda: defaultdict(float))

    def collect_frame_samples(self, frame: np.ndarray, players: list, kit_mode: str = "home") -> None:
        if frame is None or not players:
            return
        for p in players:
            tid = getattr(p, "track_id", None)
            bbox = getattr(p, "bbox", None)
            team_id = getattr(p, "team_id", 0)
            if tid is None or bbox is None or team_id != 0:
                continue
            vote = read_jersey_vote(
                frame,
                bbox,
                min_bbox_h=self.min_bbox_h,
                min_conf=self.min_conf,
            )
            if vote is not None:
                jersey_num, conf = vote
                self.samples[int(tid)][int(jersey_num)] += float(conf)

    def remap_stitched_tracks(self, stitch_id_map: dict) -> None:
        if not stitch_id_map:
            return
        merged: Dict[int, Dict[int, float]] = defaultdict(lambda: defaultdict(float))
        for old_tid, votes in self.samples.items():
            new_tid = int(stitch_id_map.get(old_tid, old_tid))
            for jersey_num, score in votes.items():
                merged[new_tid][jersey_num] += score
        self.samples = merged

    def resolve_identities(self, *args, min_total_score: float = 1.4, **kwargs) -> Dict[int, Dict[str, Any]]:
        resolved: Dict[int, Dict[str, Any]] = {}
        for tid, votes in self.samples.items():
            if not votes:
                continue
            best_jersey = max(votes, key=votes.get)
            best_score = float(votes[best_jersey])
            total_score = float(sum(votes.values()))
            if best_score >= float(min_total_score) and (best_score / max(1e-6, total_score)) >= 0.60:
                resolved[int(tid)] = {
                    "number": str(best_jersey),
                    "jersey": int(best_jersey),
                    "score": round(best_score, 3),
                    "id_method": "HARD_LOCK_JERSEY",
                }
        return resolved