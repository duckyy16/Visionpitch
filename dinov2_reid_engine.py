"""
DINOv2 PART-BASED RE-ID ENGINE — FC BARCELONA (VisionPitch — TactiVision Insight Edition)
Uses Meta AI `facebook/dinov2-small` (lazy FP16 on CUDA under `torch.inference_mode()`)
with 3-part embeddings (Head 45%, Torso 20%, Legs 35%) bound to `ROSTER_JSON_PATH`
(`data/barca_squad_roster.json`) and local `BASE_DIR` paths from `config.py`.
Gracefully falls back to `None` if offline or if `data/player_references/` is missing/empty.
"""

import json
import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image
from scipy.optimize import linear_sum_assignment
import torch
import torch.nn.functional as F

from config import (
    BASE_DIR,
    DETECTION_MODEL_PATH,
    PITCH_LENGTH,
    PITCH_WIDTH,
    ROSTER_JSON_PATH,
)

REF_DIR = BASE_DIR / "data" / "player_references"
OUT_DIR = BASE_DIR / "outputs"
OUT_CROPS_DIR = OUT_DIR / "player_crops"
GALLERY_REVIEW_DIR = OUT_DIR / "gallery_review"
MAPPING_JSON_PATH = OUT_DIR / "track_player_map.json"
DEFAULT_DINOV2_MODEL_ID = "facebook/dinov2-small"

_FALLBACK_BARCA_META: Dict[str, Dict[str, object]] = {
    "01_garcia":   {"jersey": 1,  "name": "Joan Garcia",     "role": "GK",  "min": (0, 95),  "h_norm": 0.84},
    "12_espart":   {"jersey": 12, "name": "Xavi Espart",     "role": "RB",  "min": (0, 30),  "h_norm": 0.32},
    "05_cubarsi":  {"jersey": 5,  "name": "Pau Cubarsi",     "role": "RCB", "min": (0, 95),  "h_norm": 0.56},
    "18_martin":   {"jersey": 18, "name": "Gerard Martin",   "role": "LCB", "min": (0, 95),  "h_norm": 0.64},
    "02_cancelo":  {"jersey": 2,  "name": "Joao Cancelo",    "role": "LB",  "min": (0, 95),  "h_norm": 0.48},
    "16_rodri":    {"jersey": 16, "name": "Rodri",           "role": "CDM", "min": (0, 95),  "h_norm": 0.84},
    "08_pedri":    {"jersey": 8,  "name": "Pedri",           "role": "LCM", "min": (0, 95),  "h_norm": 0.16},
    "07_fermin":   {"jersey": 7,  "name": "Fermin Lopez",    "role": "RCM", "min": (0, 74),  "h_norm": 0.16},
    "10_yamal":    {"jersey": 10, "name": "Lamine Yamal",    "role": "RW",  "min": (0, 95),  "h_norm": 0.40},
    "11_raphinha": {"jersey": 11, "name": "Raphinha",        "role": "CF",  "min": (0, 86),  "h_norm": 0.24},
    "17_gordon":   {"jersey": 17, "name": "Anthony Gordon",  "role": "LW",  "min": (0, 86),  "h_norm": 0.52},
    "03_balde":    {"jersey": 3,  "name": "Alejandro Balde", "role": "LB",  "min": (30, 95), "h_norm": 0.20},
    "21_dejong":   {"jersey": 21, "name": "Frenkie de Jong", "role": "CM",  "min": (74, 95), "h_norm": 0.44},
    "09_jesus":    {"jersey": 9,  "name": "Gabriel Jesus",   "role": "ST",  "min": (86, 95), "h_norm": 0.20},
    "14_adeyemi":  {"jersey": 14, "name": "Karim Adeyemi",   "role": "LW",  "min": (86, 95), "h_norm": 0.40},
    "06_gavi":     {"jersey": 6,  "name": "Gavi",            "role": "CM",  "min": (95, 95), "h_norm": 0.12},
}


def load_squad_meta(roster_path: Path = ROSTER_JSON_PATH) -> Dict[str, Dict[str, object]]:
    """Loads FC Barcelona squad anthropometric & substitution metadata from `ROSTER_JSON_PATH`."""
    if not roster_path.is_file():
        return dict(_FALLBACK_BARCA_META)
    try:
        payload = json.loads(roster_path.read_text(encoding="utf-8"))
        squad_list = payload.get("squad", [])
        meta: Dict[str, Dict[str, object]] = {}
        for item in squad_list:
            key = str(item.get("key", "")).strip()
            number = item.get("number")
            if not key or number is None:
                continue
            meta[key] = {
                "jersey": int(number),
                "name": str(item.get("name", key)),
                "role": str(item.get("role", "player")),
                "min": (float(item.get("min_in", 0)), float(item.get("min_out", 95))),
                "h_norm": float(item.get("h_norm", 0.5)),
                "starter": bool(item.get("starter", False)),
            }
        return meta if meta else dict(_FALLBACK_BARCA_META)
    except Exception:
        return dict(_FALLBACK_BARCA_META)


PLAYER_META: Dict[str, Dict[str, object]] = load_squad_meta(ROSTER_JSON_PATH)
JERSEY_TO_KEY: Dict[int, str] = {int(v["jersey"]): k for k, v in PLAYER_META.items()}


class DINOv2ReIDEngine:
    """
    Lazy FP16 DINOv2 Re-ID Engine (`facebook/dinov2-small`) extracting 3-part body embeddings
    (Head 45%, Torso 20%, Legs 35%) under `torch.inference_mode()`.
    Gracefully disables itself (returning None) if offline or if `data/player_references/` is absent.
    """

    def __init__(
        self,
        model_id: str = DEFAULT_DINOV2_MODEL_ID,
        ref_dir: Path = REF_DIR,
        roster_path: Path = ROSTER_JSON_PATH,
        device: Optional[str] = None,
    ):
        self.model_id = str(model_id)
        self.ref_dir = Path(ref_dir)
        self.player_meta = load_squad_meta(roster_path)
        self.jersey_to_key = {int(v["jersey"]): k for k, v in self.player_meta.items()}

        self.device = device if device is not None else ("cuda:0" if torch.cuda.is_available() else "cpu")
        self.use_half = bool(str(self.device).startswith("cuda"))

        self.processor = None
        self.model = None
        self.gallery: Dict[str, torch.Tensor] = {}
        self._load_attempted: bool = False
        self._available: bool = False

    def _has_reference_images(self) -> bool:
        if not self.ref_dir.is_dir():
            return False
        return any(
            fname.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
            for fname in os.listdir(self.ref_dir)
        )

    def ensure_loaded(self, require_references: bool = True) -> bool:
        """Lazy-loads `facebook/dinov2-small` in FP16 on CUDA and encodes the reference gallery once."""
        if self._load_attempted:
            return self._available
        self._load_attempted = True

        if require_references and not self._has_reference_images():
            print(f"[DINOv2ReID] Reference folder missing or empty ({self.ref_dir}); Re-ID fallback disabled.")
            self._available = False
            return False

        try:
            from transformers import AutoImageProcessor, AutoModel

            print(
                f"[DINOv2ReID] Lazy-loading {self.model_id} on {self.device} "
                f"| fp16={self.use_half} | refs={self.ref_dir}"
            )
            self.processor = AutoImageProcessor.from_pretrained(self.model_id)
            model = AutoModel.from_pretrained(self.model_id).to(self.device)
            if self.use_half:
                model = model.half()
            model.eval()
            self.model = model
        except Exception as exc:
            print(f"[DINOv2ReID] Offline/unavailable ({exc}); gracefully falling back to None.")
            self.processor = None
            self.model = None
            self._available = False
            return False

        if self._has_reference_images():
            self.load_reference_gallery()

        self._available = (self.model is not None) and (not require_references or len(self.gallery) > 0)
        return self._available

    def extract_part_embedding(self, img_bgr: np.ndarray) -> Optional[torch.Tensor]:
        """Extracts 3-part normalized embedding (Head 25%, Torso 45%, Legs 30%) under torch.inference_mode()."""
        if self.model is None or self.processor is None:
            if not self.ensure_loaded(require_references=False):
                return None
        if img_bgr is None or img_bgr.size == 0:
            return None

        h, w = img_bgr.shape[:2]
        if h < 12 or w < 6:
            return None

        img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        y_head = max(2, int(h * 0.25))
        y_torso = max(y_head + 2, int(h * 0.70))
        y_torso = min(h - 1, y_torso)

        head = Image.fromarray(img_rgb[0:y_head, :])
        torso = Image.fromarray(img_rgb[y_head:y_torso, :])
        legs = Image.fromarray(img_rgb[y_torso:h, :])

        with torch.inference_mode():
            inputs = self.processor(images=[head, torso, legs], return_tensors="pt").to(self.device)
            if self.use_half:
                inputs = {
                    k: (v.half() if torch.is_floating_point(v) else v)
                    for k, v in inputs.items()
                }
            outputs = self.model(**inputs)
            feats = F.normalize(outputs.last_hidden_state[:, 0, :].float(), dim=-1)
            combined = torch.cat([feats[0] * 0.45, feats[1] * 0.20, feats[2] * 0.35], dim=0)
            return F.normalize(combined, dim=0)

    def load_reference_gallery(self) -> int:
        """Encodes reference images from `data/player_references/` matching roster keys or jersey prefixes."""
        if not self.ref_dir.is_dir():
            self.gallery = {}
            return 0
        if self.model is None and not self.ensure_loaded(require_references=False):
            return 0

        raw_embs: Dict[str, List[torch.Tensor]] = {}
        for fname in sorted(os.listdir(self.ref_dir)):
            if not fname.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                continue
            stem = os.path.splitext(fname)[0]
            parts = stem.split("_")
            player_key: Optional[str] = None
            if len(parts) >= 2:
                cand_key = f"{parts[0]}_{parts[1]}".lower()
                if cand_key in self.player_meta:
                    player_key = cand_key
            if player_key is None and parts and parts[0].isdigit():
                player_key = self.jersey_to_key.get(int(parts[0]))
            if player_key is None:
                continue

            img = cv2.imread(str(self.ref_dir / fname))
            if img is None:
                continue
            emb = self.extract_part_embedding(img)
            if emb is not None:
                raw_embs.setdefault(player_key, []).append(emb)

        self.gallery = {
            k: F.normalize(torch.stack(v).mean(dim=0), dim=0)
            for k, v in raw_embs.items()
        }
        print(f"[DINOv2ReID] Loaded {len(self.gallery)}/{len(self.player_meta)} reference players from {self.ref_dir}")
        return len(self.gallery)

    def match_tracklet(
        self,
        crops_bgr: List[np.ndarray],
        bbox_ratios: List[float],
        match_minute: Optional[float] = None,
    ) -> Tuple[str, str, float, float]:
        """Matches up to 8 crops from a tracklet against the loaded reference gallery."""
        if not crops_bgr or not self.ensure_loaded(require_references=True) or not self.gallery:
            return "unknown", "Unknown", 1.0, 0.0

        embs = []
        for crop in crops_bgr[:8]:
            e = self.extract_part_embedding(crop)
            if e is not None:
                embs.append(e)
        if not embs:
            return "unknown", "Unknown", 1.0, 0.0

        track_emb = F.normalize(torch.stack(embs).mean(dim=0), dim=0)
        avg_ratio = float(np.median(bbox_ratios)) if bbox_ratios else 2.2
        est_h_norm = float(np.clip((avg_ratio - 1.8) / (2.8 - 1.8), 0.0, 1.0))

        best_candidates = []
        for p_key, ref_emb in self.gallery.items():
            meta = self.player_meta.get(p_key, {"name": p_key, "min": (0, 95), "h_norm": 0.5})
            min_range = meta["min"]
            if match_minute is not None and not (min_range[0] <= match_minute <= min_range[1]):
                continue
            cos_sim = float(torch.dot(track_emb, ref_emb).item())
            cos_dist = max(0.0, 1.0 - cos_sim)
            height_diff = abs(est_h_norm - float(meta["h_norm"]))
            total_dist = 0.85 * cos_dist + 0.15 * height_diff
            confidence = max(0.0, min(1.0, 1.0 - total_dist))
            best_candidates.append((p_key, str(meta["name"]), total_dist, confidence))

        best_candidates.sort(key=lambda x: x[2])
        return best_candidates[0] if best_candidates else ("unknown", "Unknown", 1.0, 0.0)

    def match_tracklet_identity(
        self,
        frame: np.ndarray,
        bbox: Tuple[float, float, float, float],
        active_jerseys: Optional[Iterable[int]] = None,
        min_conf: float = 0.55,
    ) -> Optional[Tuple[int, float]]:
        """
        Matches a newly spawned or post-occlusion tracklet crop against active squad reference embeddings.
        Returns `(jersey_number, confidence)` or `None` gracefully if offline, no references exist,
        or confidence is below `min_conf`.
        """
        if frame is None or frame.size == 0 or bbox is None or len(bbox) != 4:
            return None
        if not self.ensure_loaded(require_references=True) or not self.gallery:
            return None

        fh, fw = frame.shape[:2]
        x1, y1, x2, y2 = [float(v) for v in bbox]
        bw = x2 - x1
        bh = y2 - y1
        if bh < 24.0 or bw < 10.0:
            return None

        pad_x = bw * 0.08
        pad_y = bh * 0.06
        cx1 = max(0, min(fw - 1, int(round(x1 - pad_x))))
        cy1 = max(0, min(fh - 1, int(round(y1 - pad_y))))
        cx2 = max(cx1 + 1, min(fw, int(round(x2 + pad_x))))
        cy2 = max(cy1 + 1, min(fh, int(round(y2 + pad_y))))
        crop = frame[cy1:cy2, cx1:cx2]
        if crop.size == 0:
            return None

        emb = self.extract_part_embedding(crop)
        if emb is None:
            return None

        active_set = {int(j) for j in active_jerseys} if active_jerseys is not None else None
        est_h_norm = float(np.clip(((bh / max(1.0, bw)) - 1.8) / (2.8 - 1.8), 0.0, 1.0))

        best_jersey: Optional[int] = None
        best_conf: float = -1.0
        for p_key, ref_emb in self.gallery.items():
            meta = self.player_meta.get(p_key)
            if meta is None:
                continue
            jersey_num = int(meta["jersey"])
            if active_set is not None and jersey_num not in active_set:
                continue

            cos_sim = float(torch.dot(emb, ref_emb).item())
            cos_dist = max(0.0, 1.0 - cos_sim)
            h_diff = abs(est_h_norm - float(meta["h_norm"]))
            total_dist = 0.85 * cos_dist + 0.15 * h_diff
            conf = float(np.clip(1.0 - total_dist, 0.0, 1.0))
            if conf > best_conf:
                best_conf = conf
                best_jersey = jersey_num

        if best_jersey is None or best_conf < float(min_conf):
            return None
        return (int(best_jersey), round(best_conf, 4))


_REID_ENGINE_SINGLETON: Optional[DINOv2ReIDEngine] = None


def get_reid_engine() -> DINOv2ReIDEngine:
    global _REID_ENGINE_SINGLETON
    if _REID_ENGINE_SINGLETON is None:
        _REID_ENGINE_SINGLETON = DINOv2ReIDEngine(
            model_id=DEFAULT_DINOV2_MODEL_ID,
            ref_dir=REF_DIR,
            roster_path=ROSTER_JSON_PATH,
        )
    return _REID_ENGINE_SINGLETON


def match_tracklet_identity(
    frame: np.ndarray,
    bbox: Tuple[float, float, float, float],
    active_jerseys: Optional[Iterable[int]] = None,
    min_conf: float = 0.55,
) -> Optional[Tuple[int, float]]:
    """
    Top-level lazy FP16 Re-ID matcher for newly spawned / post-occlusion tracklets.
    Gracefully returns `None` when offline or when `data/player_references/` is missing.
    """
    return get_reid_engine().match_tracklet_identity(
        frame=frame,
        bbox=bbox,
        active_jerseys=active_jerseys,
        min_conf=min_conf,
    )


def run_dinov2_match_pipeline(rallies_json_path: Optional[Path] = None) -> None:
    """
    Batch gallery extractor using `BASE_DIR`, `ROSTER_JSON_PATH`, and `DETECTION_MODEL_PATH`.
    """
    from step1_tracker import PlayerDetectorTracker
    from step4_analytics import assign_teams

    engine = get_reid_engine()
    if not engine.ensure_loaded(require_references=True):
        print("[DINOv2ReID] Pipeline skipped (model offline or reference folder missing).")
        return

    OUT_CROPS_DIR.mkdir(parents=True, exist_ok=True)
    GALLERY_REVIEW_DIR.mkdir(parents=True, exist_ok=True)

    json_path = Path(rallies_json_path) if rallies_json_path else (OUT_DIR / "barca_rallies_heatmap.json")
    if not json_path.is_file():
        print(f"[DINOv2ReID] Rallies catalog not found at {json_path}; skipping batch export.")
        return

    rallies_json = json.loads(json_path.read_text(encoding="utf-8"))
    rallies_cat = {r["rally_id"]: r for r in rallies_json.get("rallies_catalog", [])}
    collected_by_player: Dict[str, List[dict]] = {k: [] for k in engine.player_meta}
    track_mapping: Dict[str, dict] = {}

    tracker = PlayerDetectorTracker(
        model_path=str(DETECTION_MODEL_PATH),
        tracker_config="botsort.yaml",
        conf_threshold=0.25,
        ball_conf_threshold=0.15,
        imgsz=960,
    )

    for rid, r_info in sorted(rallies_cat.items()):
        clip_rel = str(r_info.get("clip_url", "")).lstrip("/")
        clip_path = BASE_DIR / clip_rel
        if not clip_path.is_file():
            continue

        half = r_info.get("half", "1H")
        match_min = float(r_info.get("match_min", 0.0))
        clock_str = str(r_info.get("clock_str", "00:00"))
        defends_side = r_info.get("defends_raw", "left")

        cap = cv2.VideoCapture(str(clip_path))
        f_idx = 0
        frames_players = []
        raw_frames = {}
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            f_idx += 1
            if f_idx % 2 == 0:
                continue
            raw_frames[f_idx] = frame.copy()
            players, _ = tracker.process_frame_full(frame, f_idx)
            if players:
                frames_players.append(players)
        cap.release()

        if not frames_players:
            continue

        assign_teams(frames_players, kit_mode="barca_home", mu_defends=defends_side)

        track_crops: Dict[int, List[dict]] = {}
        track_ratios: Dict[int, List[float]] = {}
        for fp in frames_players:
            for p in fp:
                if p.team_id != 0:
                    continue
                tid = int(p.track_id)
                orig_frame = raw_frames.get(int(p.frame_idx))
                if orig_frame is None:
                    continue
                fh, fw = orig_frame.shape[:2]
                x1, y1, x2, y2 = p.bbox
                bw, bh = x2 - x1, y2 - y1
                if bh < 45 or bw < 18:
                    continue
                cx1 = max(0, int(round(x1 - bw * 0.12)))
                cy1 = max(0, int(round(y1 - bh * 0.10)))
                cx2 = min(fw, int(round(x2 + bw * 0.12)))
                cy2 = min(fh, int(round(y2 + bh * 0.10)))
                crop_img = orig_frame[cy1:cy2, cx1:cx2]
                if crop_img.size == 0:
                    continue
                track_crops.setdefault(tid, []).append({
                    "crop": crop_img,
                    "frame_idx": int(p.frame_idx),
                    "area": bw * bh,
                    "bw": bw,
                    "bh": bh,
                })
                track_ratios.setdefault(tid, []).append(bh / max(1.0, bw))

        active_keys = [
            k for k, v in engine.player_meta.items()
            if float(v["min"][0]) <= match_min <= float(v["min"][1])
        ]
        valid_tids = [tid for tid, clist in track_crops.items() if len(clist) >= 2]
        if not valid_tids or not active_keys:
            continue

        cost_matrix = np.full((len(valid_tids), len(active_keys)), 999.0, dtype=np.float32)
        for i, tid in enumerate(valid_tids):
            top_crops = sorted(track_crops[tid], key=lambda x: -x["area"])[:6]
            embs = [engine.extract_part_embedding(c["crop"]) for c in top_crops]
            embs = [e for e in embs if e is not None]
            if not embs:
                continue
            t_emb = F.normalize(torch.stack(embs).mean(dim=0), dim=0)
            avg_ratio = float(np.median(track_ratios[tid])) if track_ratios[tid] else 2.2
            est_h_norm = float(np.clip((avg_ratio - 1.8) / (2.8 - 1.8), 0.0, 1.0))

            for j_col, p_key in enumerate(active_keys):
                ref_emb = engine.gallery.get(p_key)
                if ref_emb is None:
                    continue
                cos_dist = max(0.0, 1.0 - float(torch.dot(t_emb, ref_emb).item()))
                h_diff = abs(est_h_norm - float(engine.player_meta[p_key]["h_norm"]))
                cost_matrix[i, j_col] = 0.85 * cos_dist + 0.15 * h_diff

        row_ind, col_ind = linear_sum_assignment(cost_matrix)
        for r, c in zip(row_ind, col_ind):
            dist = float(cost_matrix[r, c])
            if dist >= 50.0:
                continue
            tid = valid_tids[r]
            p_key = active_keys[c]
            conf = float(np.clip(1.0 - dist, 0.0, 1.0))
            p_name = str(engine.player_meta[p_key]["name"])

            track_mapping[f"r{rid}_t{tid}"] = {
                "player_key": p_key,
                "player_name": p_name,
                "jersey": int(engine.player_meta[p_key]["jersey"]),
                "distance": round(dist, 4),
                "confidence": round(conf, 4),
                "rally_id": rid,
                "clock": clock_str,
            }
            for item in sorted(track_crops[tid], key=lambda x: -x["area"])[:6]:
                collected_by_player[p_key].append({
                    "crop_img": item["crop"],
                    "rally_id": rid,
                    "frame_idx": item["frame_idx"],
                    "clock_str": clock_str,
                    "half": half,
                    "match_min": match_min,
                    "width": item["bw"],
                    "height": item["bh"],
                    "area": item["area"],
                    "conf": conf,
                    "dist": dist,
                })

    for p_key, p_info in sorted(engine.player_meta.items()):
        items = sorted(collected_by_player[p_key], key=lambda x: (x["dist"], -x["area"]))
        selected: List[dict] = []
        for cand in items:
            if not any(s["rally_id"] == cand["rally_id"] and s["frame_idx"] == cand["frame_idx"] for s in selected):
                selected.append(cand)
            if len(selected) == 3:
                break
        player_review_dir = GALLERY_REVIEW_DIR / p_key
        player_review_dir.mkdir(parents=True, exist_ok=True)
        j = int(p_info["jersey"])
        name = str(p_info["name"])
        for rank, s in enumerate(selected, start=1):
            fname = f"barca_{j:02d}_{name.replace(' ', '_')}_crop{rank}.jpg"
            cv2.imwrite(str(OUT_CROPS_DIR / fname), s["crop_img"])
            cv2.imwrite(str(player_review_dir / f"crop_{rank}_conf_{s['conf']:.2f}.jpg"), s["crop_img"])

    MAPPING_JSON_PATH.write_text(json.dumps(track_mapping, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[DINOv2ReID] Saved track mapping to {MAPPING_JSON_PATH}")


if __name__ == "__main__":
    run_dinov2_match_pipeline()