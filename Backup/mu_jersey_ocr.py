"""
MU JERSEY OCR & HYBRID IDENTITY ENGINE (Fallback stub)
"""

from typing import Dict, List, Optional, Any
import numpy as np

class HybridIdentityEngine:
    def __init__(self, device: str = "cpu"):
        self.device = device
        self.samples = {}

    def collect_frame_samples(self, frame: np.ndarray, players: list, kit_mode: str = "home"):
        pass

    def remap_stitched_tracks(self, stitch_id_map: dict):
        pass

    def resolve_identities(self, *args, **kwargs) -> dict:
        return {}
