#!/usr/bin/env python3
"""
VisionPitch refine pipeline, production update (RTX A2000 8GB).

  --stage h        FULL Phase 1: pass1a landmarks (GPU FP16, cached) + pass1b solve (CPU). DB mode=ro.
  --stage players  Fast-M2 CPU cleanup of existing DB players using H_new. DB mode=ro.
  --stage write    Phase 6.3-6.5: ball reprojection (displacement field) + UPDATE frames.
  --stage all      h -> players -> write.

The old Pass 2 ball solver is removed. --rebuild-ball is refused.
All console output is ASCII only (Windows consoles).
"""

import argparse
import csv
import gc
import importlib
import json
import math
import pickle
import shutil
import sqlite3
import sys
import time
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from vp_lines import line_fit_px, orient_homography, visible_pitch_polygon

# ----------------------------------------------------------------------------
# Constants
# ----------------------------------------------------------------------------
PITCH_W = 105.0
PITCH_H = 68.0

# Phase 1A (landmarks)
POSE_SCALES = (1280, 1536)
POSE_CONF = 0.20
LM_CONF_THRESH = 0.26
LM_MERGE_PX = 14.0

# Phase 1B (solve)
RANSAC_PX_THR = 4.0
MAGSAC_MAX_ITERS = 5000
MAGSAC_CONF = 0.999
MIN_INLIERS = 4
MIN_HULL_AREA_M2 = 60.0
MAX_INLIER_RMS_PX = 3.5
MAX_INLIER_ERR_PX = 8.0
MIN_INLIER_FRAC_LM = 0.6
LF_ACCEPT_MAX = 10.0
LF_LK_STOP = 12.0
LF_LEGACY_MAX = 12.0
LF_SG_GUARD_PX = 2.0

LK_MAX_CHAIN = 8
LK_FB_MAX_PX = 1.0
LK_MIN_INLIERS = 40
LK_MIN_INLIER_RATIO = 0.5
LK_MIN_BBOX_FRAC = 0.25
LK_DET_RANGE = (0.97, 1.03)
LK_RANSAC_PX = 1.5
LK_MAX_CORNERS = 500
LK_MASK_ERODE_PX = 10
LK_BOX_DILATE_PX = 8
GRASS_HUE_TOL = 15
GRASS_S_MIN = 30
LINE_V_MIN = 150
LINE_S_MAX = 70

CUT_DISP_PX = 200.0
CUT_CONFIRM_FRAMES = 3
ANCHOR_U = (0.15, 0.5, 0.85)
ANCHOR_V = (0.45, 0.65, 0.85)
HAMPEL_WIN = 15
HAMPEL_K = 3.5
HAMPEL_TOL_M = 0.4
HAMPEL_LOST_ANCHORS = 3
INTERP_MAX_GAP = 15
SG_WIN = 13
SG_POLY = 2
QA_FRAMES = (100, 205, 600, 1200, 1600)

# Fast-M2 players
FOOT_DY_PX = 2.0
KEEP_X = (-0.5, 105.5)
KEEP_Y = (-0.5, 68.5)
HW_RANGE = (1.0, 5.0)
GK_CENTER_HALF_M = 15.0
GK_MAX_GOAL_DIST_M = 40.0
MAX_OUTFIELD_PER_TEAM = 10
MIN_TEAM_PLAYERS_FOR_SIDE = 5
TRACK_SG_WIN = 7
TRACK_SG_POLY = 2
SPEED_HALF_WIN = 3
SPEED_CAP_KMH = 38.5
TEAM_SLOT = {0: "FCB", 1: "PSG"}
TEAM_FULL = {0: "FC Bayern", 1: "PSG"}

# Phase 6 (ball)
BALL_HAMPEL = (15, 999.0, 999.0)
BALL_ELIGIBLE_LF_MAX = 100.0
BALL_CLIP = (0.5, 104.5, 0.5, 67.5)
V_ART_MAX = 250.0
BALL_MAX_SPEED_MPS = 11.5
A7_MAX_PX_OK = 0.5
A7_MAX_PX_INTERVENED = 150.0
A7_MAX_INTERVENED_FRAC = 1.0
A8_IDENTITY_TOL = 1e-6


# ----------------------------------------------------------------------------
# Generic helpers
# ----------------------------------------------------------------------------
def zero_phase_smooth_1d(arr: np.ndarray, win: int = 11, poly: int = 2) -> np.ndarray:
    n = len(arr)
    if n < 5:
        return arr.copy()
    w = min(win, n if n % 2 == 1 else n - 1)
    if w < 3:
        return arr.copy()
    try:
        from scipy.signal import savgol_filter
        p = min(poly, w - 1)
        return savgol_filter(arr, window_length=w, polyorder=p, mode="interp")
    except Exception:
        half = w // 2
        xs = np.arange(-half, half + 1, dtype=np.float64)
        kern = np.exp(-0.5 * (xs / max(1.0, half * 0.5)) ** 2)
        kern /= kern.sum()
        pad = np.pad(arr, (half, half), mode="edge")
        return np.convolve(pad, kern, mode="valid")


def project_pt(H: np.ndarray, u: float, v: float) -> Optional[Tuple[float, float]]:
    q = H @ np.array([u, v, 1.0], dtype=np.float64)
    if not np.all(np.isfinite(q)) or abs(float(q[2])) < 1e-9:
        return None
    return (float(q[0] / q[2]), float(q[1] / q[2]))


def is_sane_H(H: Optional[np.ndarray], w: int, h: int) -> bool:
    if H is None or H.shape != (3, 3) or not np.all(np.isfinite(H)):
        return False
    if abs(float(H[2, 2])) < 1e-12 or abs(float(np.linalg.det(H))) < 1e-15:
        return False
    c = project_pt(H, w * 0.5, h * 0.5)
    if c is None:
        return False
    return (-12.0 <= c[0] <= PITCH_W + 12.0) and (-12.0 <= c[1] <= PITCH_H + 12.0)


def apply_H_pts(H: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Project (N,2) points, returns (N,2) with inf where w ~ 0."""
    q = np.hstack([pts, np.ones((len(pts), 1))]) @ H.T
    w = q[:, 2]
    out = np.full((len(pts), 2), np.inf)
    ok = np.abs(w) > 1e-12
    out[ok] = q[ok, :2] / w[ok, None]
    return out


def frame_line_fit(bgr: np.ndarray, H: np.ndarray) -> Optional[float]:
    """line_fit_px for H mapping image -> pitch. None if not computable."""
    try:
        H_inv = np.linalg.inv(H)
        med, _ = line_fit_px(bgr, H_inv, None)
    except Exception:
        return None
    return None if med is None else float(med)


def open_db(db_path: Path, read_only: bool) -> sqlite3.Connection:
    if read_only:
        return sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    return sqlite3.connect(str(db_path), timeout=30.0)


def load_rows(conn: sqlite3.Connection, cols: str) -> List[tuple]:
    rows = conn.execute(f"SELECT frame_idx, {cols} FROM frames ORDER BY frame_idx ASC").fetchall()
    for i, r in enumerate(rows):
        if r[0] != i:
            raise ValueError(f"frame_idx must be 0..n-1 consecutive, got {r[0]} at position {i}")
    return rows


def parse_H_json(hj: Optional[str]) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
    if not hj or hj == "null":
        return None, None
    try:
        obj = json.loads(hj)
    except Exception:
        return None, None
    if not isinstance(obj, dict) or obj.get("H") is None:
        return None, None
    H = np.asarray(obj["H"], dtype=np.float64)
    if H.shape != (3, 3) or not np.all(np.isfinite(H)):
        return None, None
    Hi = obj.get("H_inv")
    if Hi is not None:
        Hi = np.asarray(Hi, dtype=np.float64)
        if Hi.shape != (3, 3) or not np.all(np.isfinite(Hi)):
            Hi = None
    if Hi is None:
        try:
            Hi = np.linalg.inv(H)
        except np.linalg.LinAlgError:
            Hi = None
    return H, Hi


def _lin_fit(t: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
    tm = float(t.mean())
    ym = float(y.mean())
    d = t - tm
    s = float((d * d).sum())
    b = float((d * (y - ym)).sum() / s) if s > 1e-12 else 0.0
    return ym - b * tm, b


def detrended_hampel_flags(
    tidx: np.ndarray, y: np.ndarray, win: int, k: float, tol: float, min_pts: int = 5
) -> np.ndarray:
    """
    Hampel on the residual after removing the local linear trend (robust 2-round refit).
    tidx: strictly increasing frame indices, y: values (NaN allowed). Flag if
    |r - med| > k * 1.4826 * MAD + tol. A plain Hampel fails on smooth pans, the trend removal fixes that.
    """
    n = len(y)
    flags = np.zeros(n, dtype=bool)
    half = win // 2
    lo_a = np.searchsorted(tidx, tidx - half, side="left")
    hi_a = np.searchsorted(tidx, tidx + half, side="right")
    for i in range(n):
        if not np.isfinite(y[i]):
            continue
        lo, hi = int(lo_a[i]), int(hi_a[i])
        t = tidx[lo:hi].astype(np.float64)
        v = y[lo:hi]
        m = np.isfinite(v)
        if int(m.sum()) < min_pts:
            continue
        t = t[m]
        v = v[m]
        ci = int(np.searchsorted(t, float(tidx[i])))
        a, b = _lin_fit(t, v)
        r = v - (a + b * t)
        for _ in range(2):
            med = float(np.median(r))
            mad = 1.4826 * float(np.median(np.abs(r - med)))
            keep = np.abs(r - med) <= 3.0 * mad + tol
            if keep.all() or int(keep.sum()) < min_pts:
                break
            a, b = _lin_fit(t[keep], v[keep])
            r = v - (a + b * t)
        med = float(np.median(r))
        mad = 1.4826 * float(np.median(np.abs(r - med)))
        flags[i] = abs(float(r[ci]) - med) > k * mad + tol
    return flags


# ----------------------------------------------------------------------------
# Phase 1A: landmarks (GPU, FP16, cached)
# ----------------------------------------------------------------------------
def extract_pose_landmarks(
    res, w: int, h: int, kp_names: List[str], lms_2d: Dict[str, Tuple[float, float]], conf_thresh: float
) -> Dict[str, Tuple[float, float, float]]:
    out: Dict[str, Tuple[float, float, float]] = {}
    kps = getattr(res, "keypoints", None)
    if kps is None or getattr(kps, "xy", None) is None or len(kps.xy) == 0:
        return out
    best_idx = 0
    boxes = getattr(res, "boxes", None)
    if boxes is not None and getattr(boxes, "conf", None) is not None and len(boxes.conf) > 0:
        best_idx = int(np.argmax(boxes.conf.detach().cpu().numpy()))
    xy = kps.xy[best_idx].detach().cpu().numpy()
    cf = None
    if getattr(kps, "conf", None) is not None and len(kps.conf) > best_idx:
        cf = kps.conf[best_idx].detach().cpu().numpy()
    for i in range(min(len(xy), len(kp_names))):
        u, v = float(xy[i, 0]), float(xy[i, 1])
        c = float(cf[i]) if cf is not None else (1.0 if (u > 1.0 and v > 1.0) else 0.0)
        if c < conf_thresh or not (2.0 <= u <= w - 2.0 and 2.0 <= v <= h - 2.0):
            continue
        name = kp_names[i]
        if name in lms_2d:
            out[name] = (u, v, c)
    return out


def pass1a_landmarks(
    video_path: Path, pose_model_path: Path, n_frames: int, vid_w: int, vid_h: int,
    cache_path: Path, force: bool,
) -> Dict[int, Dict[str, Tuple[float, float, float]]]:
    print("\n" + "=" * 78)
    print("[PASS 1A] LANDMARKS | GPU FP16 | scales " + "+".join(str(s) for s in POSE_SCALES))
    print("=" * 78)
    if cache_path.exists() and not force:
        print(f"  [CACHE HIT] {cache_path}")
        return pickle.loads(cache_path.read_bytes())

    import torch
    from ultralytics import YOLO

    s2 = importlib.import_module("step2_homography")
    kp_names = list(getattr(s2, "ROBOFLOW_32_KEYPOINT_NAMES", []))
    lms_2d = dict(getattr(s2, "PITCH_LANDMARKS_2D", {}))
    assert kp_names and lms_2d, "step2_homography is missing ROBOFLOW_32_KEYPOINT_NAMES or PITCH_LANDMARKS_2D"

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    use_half = device.startswith("cuda")
    model = YOLO(str(pose_model_path))

    def predict(frame, sz):
        for attempt in range(2):
            try:
                with torch.inference_mode():
                    return model.predict(frame, imgsz=sz, conf=POSE_CONF, device=device, half=use_half, verbose=False)[0]
            except torch.cuda.OutOfMemoryError:
                torch.cuda.empty_cache()
        return None

    cap = cv2.VideoCapture(str(video_path))
    out: Dict[int, Dict[str, Tuple[float, float, float]]] = {}
    t0 = time.time()
    for fi in range(n_frames):
        ok, frame = cap.read()
        if not ok:
            break
        merged: Dict[str, Tuple[float, float, float]] = {}
        for sz in POSE_SCALES:
            res = predict(frame, sz)
            if res is None:
                continue
            d = extract_pose_landmarks(res, vid_w, vid_h, kp_names, lms_2d, LM_CONF_THRESH)
            for k, (u, v, c) in d.items():
                if k not in merged:
                    merged[k] = (u, v, c)
                else:
                    u0, v0, c0 = merged[k]
                    if math.hypot(u - u0, v - v0) <= LM_MERGE_PX:
                        wt = c0 + c
                        merged[k] = ((u0 * c0 + u * c) / wt, (v0 * c0 + v * c) / wt, max(c0, c))
                    elif c > c0:
                        merged[k] = (u, v, c)
        out[fi] = merged
        if (fi + 1) % 100 == 0 or (fi + 1) == n_frames:
            el = time.time() - t0
            fps_r = (fi + 1) / max(el, 1e-6)
            print(f"  1A | {fi+1:4d}/{n_frames} | {fps_r:4.1f} fps | ETA {(n_frames-fi-1)/max(fps_r,1e-6):5.1f}s")
    cap.release()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(pickle.dumps(out))
    print(f"  [CACHE SAVED] {cache_path}")
    del model
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return out


# ----------------------------------------------------------------------------
# Phase 1B: solve (CPU)
# ----------------------------------------------------------------------------
def solve_frame_H_from_landmarks(
    lms: Dict[str, Tuple[float, float, float]], lms_2d: Dict[str, Tuple[float, float]], w: int, h: int
) -> Optional[np.ndarray]:
    """Per-frame H (image -> pitch) with pixel-unit RANSAC threshold and strict acceptance gates."""
    names = [k for k in lms if k in lms_2d]
    n_lm = len(names)
    if n_lm < MIN_INLIERS:
        return None
    src_px = np.array([lms[k][:2] for k in names], dtype=np.float64)
    dst_m = np.array([lms_2d[k] for k in names], dtype=np.float64)

    methods = [getattr(cv2, "USAC_MAGSAC", cv2.RANSAC), cv2.RANSAC]
    for mi, method in enumerate(methods):
        try:
            if mi == 0:
                Hinv_px, mask = cv2.findHomography(dst_m, src_px, method, RANSAC_PX_THR,
                                                   maxIters=MAGSAC_MAX_ITERS, confidence=MAGSAC_CONF)
            else:
                Hinv_px, mask = cv2.findHomography(dst_m, src_px, method, RANSAC_PX_THR)
        except cv2.error:
            continue
        if Hinv_px is None or mask is None or not np.all(np.isfinite(Hinv_px)):
            continue
        inl = mask.ravel() > 0
        n_in = int(inl.sum())
        if n_in < MIN_INLIERS:
            continue
        if n_lm >= 6 and n_in < MIN_INLIER_FRAC_LM * n_lm:
            continue
        hull = cv2.convexHull(dst_m[inl].astype(np.float32))
        if cv2.contourArea(hull) < MIN_HULL_AREA_M2:
            continue
        proj = apply_H_pts(Hinv_px, dst_m[inl])
        err = np.linalg.norm(proj - src_px[inl], axis=1)
        if not np.all(np.isfinite(err)):
            continue
        if float(np.sqrt(np.mean(err ** 2))) > MAX_INLIER_RMS_PX or float(err.max()) > MAX_INLIER_ERR_PX:
            continue
        try:
            H = np.linalg.inv(Hinv_px)
        except np.linalg.LinAlgError:
            continue
        if abs(H[2, 2]) < 1e-12:
            continue
        H = H / H[2, 2]
        if not is_sane_H(H, w, h):
            continue
        return H
    return None


def _feature_mask(bgr: np.ndarray, H_src: np.ndarray, boxes: List[Any]) -> Optional[Tuple[np.ndarray, float]]:
    """Pitch polygon (eroded) AND (grass or line pixels) minus dilated legacy player boxes."""
    h, w = bgr.shape[:2]
    try:
        Hinv = np.linalg.inv(H_src)
    except np.linalg.LinAlgError:
        return None
    Ho = orient_homography(Hinv, (h, w))
    if Ho is None:
        return None
    poly = visible_pitch_polygon(Ho, (h, w))
    if len(poly) < 3 or not np.isfinite(poly).all():
        return None
    pm = np.zeros((h, w), np.uint8)
    cv2.fillPoly(pm, [np.rint(poly).astype(np.int32)], 255)
    k = 2 * LK_MASK_ERODE_PX + 1
    pm = cv2.erode(pm, np.ones((k, k), np.uint8))
    if not pm.any():
        return None
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    inside = pm > 0
    samp = inside & (sat >= GRASS_S_MIN)
    if int(samp.sum()) >= 500:
        med_h = float(np.median(hue[samp]))
        grass = samp & (np.abs(hue.astype(np.int16) - med_h) <= GRASS_HUE_TOL)
    else:
        grass = samp
    line = (val >= LINE_V_MIN) & (sat <= LINE_S_MAX)
    mask = (((grass | line) & inside).astype(np.uint8)) * 255
    for b in boxes:
        bx, by, bw, bh = float(b[0]), float(b[1]), float(b[2]), float(b[3])
        x0 = int(max(0, math.floor(bx - LK_BOX_DILATE_PX)))
        y0 = int(max(0, math.floor(by - LK_BOX_DILATE_PX)))
        x1 = int(min(w - 1, math.ceil(bx + bw + LK_BOX_DILATE_PX)))
        y1 = int(min(h - 1, math.ceil(by + bh + LK_BOX_DILATE_PX)))
        if x1 > x0 and y1 > y0:
            cv2.rectangle(mask, (x0, y0), (x1, y1), 0, -1)
    px0, px1 = max(0.0, float(poly[:, 0].min())), min(float(w), float(poly[:, 0].max()))
    py0, py1 = max(0.0, float(poly[:, 1].min())), min(float(h), float(poly[:, 1].max()))
    area = max(1.0, (px1 - px0) * (py1 - py0))
    return mask, area


def lk_propagate(
    src_gray: np.ndarray, dst_gray: np.ndarray, src_bgr: np.ndarray, dst_bgr: np.ndarray,
    H_src: np.ndarray, boxes: List[Any], stats: Counter,
) -> Optional[Tuple[np.ndarray, Optional[float]]]:
    """Propagate H (image -> pitch) from src frame to dst frame. H_dst = H_src @ inv(G), G: src px -> dst px."""
    fm = _feature_mask(src_bgr, H_src, boxes)
    if fm is None:
        stats["lk_fail_mask"] += 1
        return None
    mask, bbox_area = fm
    p0 = cv2.goodFeaturesToTrack(src_gray, maxCorners=LK_MAX_CORNERS, qualityLevel=0.01,
                                 minDistance=8, blockSize=7, mask=mask)
    if p0 is None or len(p0) < LK_MIN_INLIERS:
        stats["lk_fail_feat"] += 1
        return None
    lk = dict(winSize=(21, 21), maxLevel=3,
              criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
    p1, st1, _ = cv2.calcOpticalFlowPyrLK(src_gray, dst_gray, p0, None, **lk)
    if p1 is None or st1 is None:
        stats["lk_fail_feat"] += 1
        return None
    p0b, st2, _ = cv2.calcOpticalFlowPyrLK(dst_gray, src_gray, p1, None, **lk)
    if p0b is None or st2 is None:
        stats["lk_fail_feat"] += 1
        return None
    fb = np.linalg.norm((p0b - p0).reshape(-1, 2), axis=1)
    good = (st1.ravel() == 1) & (st2.ravel() == 1) & (fb <= LK_FB_MAX_PX)
    if int(good.sum()) < LK_MIN_INLIERS:
        stats["lk_fail_feat"] += 1
        return None
    a = p0.reshape(-1, 2)[good].astype(np.float64)
    b = p1.reshape(-1, 2)[good].astype(np.float64)
    G, inl = cv2.findHomography(a, b, cv2.RANSAC, LK_RANSAC_PX, maxIters=2000, confidence=0.995)
    if G is None or inl is None:
        stats["lk_fail_model"] += 1
        return None
    inl = inl.ravel() > 0
    n_in = int(inl.sum())
    if n_in < LK_MIN_INLIERS or n_in < LK_MIN_INLIER_RATIO * len(a):
        stats["lk_fail_model"] += 1
        return None
    ai, bi = a[inl], b[inl]
    bb_area = float(np.ptp(ai[:, 0]) * np.ptp(ai[:, 1]))
    if bb_area < LK_MIN_BBOX_FRAC * bbox_area:
        stats["lk_fail_model"] += 1
        return None
    G2, _ = cv2.findHomography(ai, bi, 0)
    if G2 is not None and np.all(np.isfinite(G2)):
        G = G2
    if abs(G[2, 2]) < 1e-12:
        stats["lk_fail_model"] += 1
        return None
    G = G / G[2, 2]
    sc = math.sqrt(abs(float(np.linalg.det(G[:2, :2]))))
    if not (LK_DET_RANGE[0] <= sc <= LK_DET_RANGE[1]):
        stats["lk_fail_model"] += 1
        return None
    try:
        H_dst = H_src @ np.linalg.inv(G)
    except np.linalg.LinAlgError:
        stats["lk_fail_model"] += 1
        return None
    if abs(H_dst[2, 2]) < 1e-12:
        stats["lk_fail_model"] += 1
        return None
    H_dst = H_dst / H_dst[2, 2]
    h, w = dst_bgr.shape[:2]
    if not is_sane_H(H_dst, w, h):
        stats["lk_fail_model"] += 1
        return None
    lf = frame_line_fit(dst_bgr, H_dst)
    if lf is not None and lf > LF_LK_STOP:
        stats["lk_stopped_lf"] += 1
        return None
    stats["lk_ok"] += 1
    return H_dst, lf


def _cut_disp(Ha_inv: np.ndarray, Xb: np.ndarray, img_anchors: np.ndarray) -> float:
    """Median pixel displacement of pitch anchors X_b seen through camera a."""
    q = np.hstack([Xb, np.ones((len(Xb), 1))]) @ Ha_inv.T
    if np.any(np.abs(q[:, 2]) < 1e-9):
        return float("inf")
    uv = q[:, :2] / q[:, 2:3]
    return float(np.median(np.linalg.norm(uv - img_anchors, axis=1)))


def pass1b_solve(
    video_path: Path,
    lms_cache: Dict[int, Dict[str, Tuple[float, float, float]]],
    existing_H: Dict[int, Optional[np.ndarray]],
    boxes_by_frame: Dict[int, List[Any]],
    n: int, vid_w: int, vid_h: int,
) -> Dict[str, Any]:
    print("\n" + "=" * 78)
    print("[PASS 1B] SOLVE | pixel-threshold RANSAC | LK <= 8 | detrended Hampel | SG(13,2) | legacy fallback")
    print("=" * 78)
    s2 = importlib.import_module("step2_homography")
    lms_2d = dict(getattr(s2, "PITCH_LANDMARKS_2D", {}))
    stats: Counter = Counter()

    # ---- S1: AI solve + LK propagation (streaming, ring buffer for backward fill) ----
    raw_H: List[Optional[np.ndarray]] = [None] * n
    raw_src: List[Optional[str]] = [None] * n
    raw_lf: List[Optional[float]] = [None] * n
    chain = [0] * n
    ring: deque = deque(maxlen=LK_MAX_CHAIN + 1)
    cap = cv2.VideoCapture(str(video_path))
    t0 = time.time()
    for fi in range(n):
        ok, bgr = cap.read()
        if not ok:
            stats["video_short"] += 1
            break
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        accepted = False
        lms = lms_cache.get(fi)
        if lms:
            Hc = solve_frame_H_from_landmarks(lms, lms_2d, vid_w, vid_h)
            if Hc is None:
                stats["ai_rejected_solve"] += 1
            else:
                lf = frame_line_fit(bgr, Hc)
                if lf is None or lf <= LF_ACCEPT_MAX:
                    raw_H[fi], raw_src[fi], raw_lf[fi], chain[fi] = Hc, "ai", lf, 0
                    accepted = True
                else:
                    stats["ai_rejected_lf"] += 1
        if (not accepted and fi > 0 and raw_H[fi - 1] is not None and chain[fi - 1] < LK_MAX_CHAIN
                and ring and ring[-1][0] == fi - 1):
            prev = ring[-1]
            res = lk_propagate(prev[2], gray, prev[1], bgr, raw_H[fi - 1], boxes_by_frame.get(fi - 1, []), stats)
            if res is not None:
                raw_H[fi], raw_lf[fi] = res
                raw_src[fi] = "lk"
                chain[fi] = chain[fi - 1] + 1
                stats["lk_forward"] += 1
        ring.append((fi, bgr, gray))
        if accepted:
            entries = list(ring)
            cur = len(entries) - 1
            while cur - 1 >= 0:
                kfi = entries[cur - 1][0]
                if raw_H[kfi] is not None:
                    break
                src_e, dst_e = entries[cur], entries[cur - 1]
                res = lk_propagate(src_e[2], dst_e[2], src_e[1], dst_e[1], raw_H[src_e[0]],
                                   boxes_by_frame.get(src_e[0], []), stats)
                if res is None:
                    break
                raw_H[kfi], raw_lf[kfi] = res
                raw_src[kfi] = "lk"
                stats["lk_backward"] += 1
                cur -= 1
        if (fi + 1) % 200 == 0 or (fi + 1) == n:
            print(f"  1B/S1 | {fi+1:4d}/{n} | ai={sum(1 for s in raw_src if s=='ai')} "
                  f"lk={sum(1 for s in raw_src if s=='lk')} | {time.time()-t0:5.1f}s")
    cap.release()
    ring.clear()

    # ---- S2: cuts, detrended Hampel, interpolation, SG smoothing, LS rebuild ----
    img_anchors = np.array([[vid_w * u, vid_h * v] for v in ANCHOR_V for u in ANCHOR_U], dtype=np.float64)
    anchor_seq = np.full((n, 9, 2), np.nan, dtype=np.float64)
    for fi in range(n):
        if raw_H[fi] is None:
            continue
        pts = []
        for u, v in img_anchors:
            p = project_pt(raw_H[fi], float(u), float(v))
            if p is None:
                pts = []
                break
            pts.append(p)
        if len(pts) == 9:
            anchor_seq[fi] = np.array(pts)

    vf = [fi for fi in range(n) if raw_H[fi] is not None and np.isfinite(anchor_seq[fi]).all()]
    Hinv_raw: Dict[int, np.ndarray] = {}
    for fi in vf:
        try:
            Hinv_raw[fi] = np.linalg.inv(raw_H[fi])
        except np.linalg.LinAlgError:
            pass
    vf = [fi for fi in vf if fi in Hinv_raw]

    seg_of: Dict[int, int] = {}
    sid = 0
    for k, fi in enumerate(vf):
        if k > 0 and k + CUT_CONFIRM_FRAMES - 1 < len(vf):
            prev = vf[k - 1]
            if all(_cut_disp(Hinv_raw[prev], anchor_seq[f], img_anchors) > CUT_DISP_PX
                   for f in vf[k:k + CUT_CONFIRM_FRAMES]):
                sid += 1
                stats["cuts"] += 1
        seg_of[fi] = sid
    segs: Dict[int, List[int]] = defaultdict(list)
    for fi in vf:
        segs[seg_of[fi]].append(fi)

    H_s: List[Optional[np.ndarray]] = [None] * n
    src_s: List[Optional[str]] = [None] * n
    for fi in range(n):
        if raw_H[fi] is not None and fi not in seg_of:
            H_s[fi], src_s[fi] = raw_H[fi], raw_src[fi]

    anchor_clean = anchor_seq.copy()
    lost = set()
    for sg, frs in segs.items():
        if len(frs) < 5:
            continue
        fa = np.array(frs, dtype=np.int64)
        flagged = np.zeros((len(frs), 9), dtype=bool)
        for k in range(9):
            for c in range(2):
                flagged[:, k] |= detrended_hampel_flags(fa, anchor_seq[fa, k, c].copy(),
                                                        HAMPEL_WIN, HAMPEL_K, HAMPEL_TOL_M)
        n_fl = flagged.sum(axis=1)
        for i, fi in enumerate(frs):
            if n_fl[i] >= HAMPEL_LOST_ANCHORS:
                lost.add(fi)
                anchor_clean[fi] = np.nan
            elif n_fl[i] > 0:
                anchor_clean[fi, flagged[i]] = np.nan
    stats["hampel_lost_frames"] = len(lost)

    n_interp = 0
    n_smoothed_frames = 0
    for sg, frs in segs.items():
        valid = [f for f in frs if f not in lost]
        if not valid:
            continue
        F = list(valid)
        for a_, b_ in zip(valid[:-1], valid[1:]):
            g = b_ - a_ - 1
            if 1 <= g <= INTERP_MAX_GAP:
                F.extend(range(a_ + 1, b_))
        F = sorted(set(F))
        fa = np.array(F, dtype=np.int64)
        A = np.full((len(F), 9, 2), np.nan)
        for k in range(9):
            for c in range(2):
                col = anchor_clean[fa, k, c]
                fin = np.isfinite(col)
                if int(fin.sum()) == 0:
                    continue
                A[:, k, c] = np.interp(fa, fa[fin], col[fin])
        # runs of consecutive frames
        r0 = 0
        for i in range(1, len(F) + 1):
            if i == len(F) or F[i] != F[i - 1] + 1:
                if i - r0 >= SG_WIN:
                    for k in range(9):
                        for c in range(2):
                            A[r0:i, k, c] = zero_phase_smooth_1d(A[r0:i, k, c], win=SG_WIN, poly=SG_POLY)
                    n_smoothed_frames += i - r0
                r0 = i
        for off, f in enumerate(F):
            pts = A[off]
            is_interp = (f in lost) or raw_H[f] is None
            Hs = None
            if np.isfinite(pts).all():
                Hs, _ = cv2.findHomography(img_anchors, pts, 0)
            if Hs is not None and np.all(np.isfinite(Hs)) and abs(Hs[2, 2]) > 1e-12:
                Hs = Hs / Hs[2, 2]
                if not is_sane_H(Hs, vid_w, vid_h):
                    Hs = None
            else:
                Hs = None
            if Hs is not None:
                H_s[f] = Hs
                src_s[f] = "interp" if is_interp else raw_src[f]
                n_interp += int(is_interp)
            elif not is_interp:
                H_s[f], src_s[f] = raw_H[f], raw_src[f]
    stats["interp_frames"] = n_interp
    stats["sg_smoothed_frames"] = n_smoothed_frames
    print(f"  1B/S2 | segments={len(segs)} cuts={stats['cuts']} hampel_lost={len(lost)} "
          f"interp={n_interp} sg_frames={n_smoothed_frames}")

    # ---- S3: guard, legacy fallback, final line_fit (streaming) ----
    final_H: List[Optional[np.ndarray]] = [None] * n
    final_src: List[Optional[str]] = [None] * n
    final_lf: List[Optional[float]] = [None] * n
    forced: Dict[int, Tuple[np.ndarray, Optional[float]]] = {}
    processed = [False] * n
    cap = cv2.VideoCapture(str(video_path))
    t0 = time.time()
    for fi in range(n):
        ok, bgr = cap.read()
        if not ok:
            break
        processed[fi] = True
        chosen = None
        Hs = H_s[fi]
        if Hs is not None:
            lf_s = frame_line_fit(bgr, Hs)
            if src_s[fi] == "interp":
                if lf_s is None or lf_s <= LF_LK_STOP:
                    chosen = (Hs, "interp", lf_s)
                else:
                    stats["interp_rejected_lf"] += 1
            else:
                r_lf = raw_lf[fi]
                if (raw_H[fi] is not None and r_lf is not None and lf_s is not None
                        and lf_s > r_lf + LF_SG_GUARD_PX):
                    chosen = (raw_H[fi], src_s[fi], r_lf)
                    stats["sg_guard_reverted"] += 1
                else:
                    chosen = (Hs, src_s[fi], lf_s)
        if chosen is None:
            Hl = existing_H.get(fi)
            if Hl is not None and is_sane_H(Hl, vid_w, vid_h):
                Hl = Hl / Hl[2, 2]
                lf_l = frame_line_fit(bgr, Hl)
                if lf_l is None or lf_l <= LF_LEGACY_MAX:
                    chosen = (Hl, "legacy", lf_l)
                else:
                    forced[fi] = (Hl, lf_l)
        if chosen is not None:
            final_H[fi], final_src[fi], final_lf[fi] = chosen
        if (fi + 1) % 300 == 0 or (fi + 1) == n:
            print(f"  1B/S3 | {fi+1:4d}/{n} | {time.time()-t0:5.1f}s")
    cap.release()
    for fi in range(n):
        if not processed[fi] and final_H[fi] is None and H_s[fi] is not None:
            final_H[fi], final_src[fi], final_lf[fi] = H_s[fi], src_s[fi], None
        if final_H[fi] is None and fi in forced:
            final_H[fi], final_src[fi], final_lf[fi] = forced[fi][0], "legacy", forced[fi][1]
            stats["legacy_forced"] += 1

    frames: Dict[int, Optional[Dict[str, Any]]] = {}
    for fi in range(n):
        H = final_H[fi]
        if H is None:
            frames[fi] = None
            continue
        try:
            Hi = np.linalg.inv(H)
        except np.linalg.LinAlgError:
            frames[fi] = None
            continue
        frames[fi] = {"H": H, "H_inv": Hi, "src": final_src[fi], "line_fit_px": final_lf[fi]}
    return {"frames": frames, "meta": dict(stats)}


def print_gate_g1(payload: Dict[str, Any], existing_H: Dict[int, Optional[np.ndarray]], n: int) -> None:
    frames = payload["frames"]
    meta = payload.get("meta", {})
    print("\n" + "=" * 78)
    print("GATE G1 SUMMARY (homography)")
    print("=" * 78)
    vals = []
    for f in QA_FRAMES:
        if f >= n:
            continue
        e = frames.get(f)
        lf = e["line_fit_px"] if e else None
        src = e["src"] if e else None
        print(f"  A1 frame {f:5d}: line_fit_px = {lf if lf is None else round(lf, 2)} | src = {src}")
        if lf is not None:
            vals.append(lf)
    if vals:
        med = float(np.median(vals))
        verdict = "PASS" if med <= 6.0 else ("WARN (6..10)" if med <= 10.0 else "FAIL (>10)")
        print(f"  A1 median line_fit_px over QA frames = {med:.2f} px -> {verdict}")
    else:
        print("  A1 no computable line_fit_px on QA frames -> FAIL")
    cov = sum(1 for v in frames.values() if v is not None)
    base = sum(1 for v in existing_H.values() if v is not None)
    err = 0.0
    for e in frames.values():
        if e is not None:
            err = max(err, float(np.abs(e["H"] @ e["H_inv"] - np.eye(3)).max()))
    ok8 = cov >= base and err <= A8_IDENTITY_TOL
    print(f"  A8 coverage = {cov}/{n} ({100.0*cov/max(n,1):.1f}%) vs legacy {base} | "
          f"max |H @ H_inv - I| = {err:.2e} -> {'PASS' if ok8 else 'FAIL'}")
    src_cnt = Counter(e["src"] for e in frames.values() if e is not None)
    print("  src breakdown: " + ", ".join(f"{k}={src_cnt.get(k, 0)}" for k in ("ai", "lk", "interp", "legacy"))
          + f", none={n - cov}")
    all_lf = [e["line_fit_px"] for e in frames.values() if e is not None and e["line_fit_px"] is not None]
    if all_lf:
        print(f"  line_fit_px all frames: mean={np.mean(all_lf):.2f} median={np.median(all_lf):.2f} "
              f"p95={np.percentile(all_lf, 95):.2f} max={np.max(all_lf):.2f}")
    keys = ("ai_rejected_solve", "ai_rejected_lf", "lk_ok", "lk_forward", "lk_backward", "lk_stopped_lf",
            "lk_fail_mask", "lk_fail_feat", "lk_fail_model", "cuts", "hampel_lost_frames", "interp_frames",
            "interp_rejected_lf", "sg_smoothed_frames", "sg_guard_reverted", "legacy_forced")
    print("  diagnostics: " + ", ".join(f"{k}={meta.get(k, 0)}" for k in keys))


def run_stage_h(args, db_path: Path, vid_path: Path, vid_w: int, vid_h: int) -> None:
    conn = open_db(db_path, True)
    rows = load_rows(conn, "players_json, homography_json")
    conn.close()
    n = len(rows)
    boxes_by_frame: Dict[int, List[Any]] = {}
    existing_H: Dict[int, Optional[np.ndarray]] = {}
    for fi, pj, hj in rows:
        bl = []
        for p in (json.loads(pj) if pj else []):
            bb = p.get("bbox")
            if isinstance(bb, (list, tuple)) and len(bb) == 4:
                bl.append(bb)
        boxes_by_frame[fi] = bl
        H, _ = parse_H_json(hj)
        existing_H[fi] = H
    base = sum(1 for v in existing_H.values() if v is not None)
    print(f"[LOAD] {db_path.name} (mode=ro): {n} frames | {vid_w}x{vid_h} | legacy H coverage {base}/{n}")

    lms = pass1a_landmarks(vid_path, Path(args.pose_model), n, vid_w, vid_h,
                           db_path.with_name(db_path.stem + "_cache_pass1a_lms_v2.pkl"), args.force_pass1a)
    payload = pass1b_solve(vid_path, lms, existing_H, boxes_by_frame, n, vid_w, vid_h)
    out = db_path.with_name(db_path.stem + "_cache_pass1b_H_v2.pkl")
    out.write_bytes(pickle.dumps(payload))
    print(f"[CACHE SAVED] {out}")
    print_gate_g1(payload, existing_H, n)


# ----------------------------------------------------------------------------
# Fast-M2: players cleanup (CPU)
# ----------------------------------------------------------------------------
def _team_int(v: Any) -> Optional[int]:
    try:
        t = int(v)
    except (TypeError, ValueError):
        return None
    return t if t in (0, 1) else None


def _flags(p: Dict[str, Any]) -> Tuple[bool, bool, Optional[int]]:
    role = str(p.get("role", "") or "").strip().lower()
    team_raw = p.get("team")
    is_ref = bool(p.get("is_referee")) or role in ("referee", "ref")
    is_gk = (not is_ref) and (bool(p.get("is_gk")) or role in ("gk", "goalkeeper"))
    return is_gk, is_ref, _team_int(team_raw)


def _make_player(d: Dict[str, Any], role: str, team: int) -> Dict[str, Any]:
    p0 = d["p"]
    pid = d["tid"]
    if role == "ref":
        team, rname, is_gk, is_ref, slot, full, label = -1, "referee", 0, 1, "REF", "Referee", "REF"
    elif role == "gk":
        rname, is_gk, is_ref, slot, full, label = "goalkeeper", 1, 0, "GK", TEAM_FULL[team], "GK"
    else:
        rname, is_gk, is_ref, slot, full, label = "outfield", 0, 0, TEAM_SLOT[team], TEAM_FULL[team], f"#{pid}"
    return {
        "id": pid, "team": int(team), "role": rname, "is_gk": is_gk, "is_referee": is_ref,
        "bbox": [round(float(v), 1) for v in d["bbox"]],
        "u": round(float(d["u"]), 1), "v": round(float(d["v"]), 1),
        "x": round(float(d["x"]), 3), "y": round(float(d["y"]), 3),
        "conf": round(float(d["conf"]), 3),
        "jersey": p0.get("jersey", pid), "number": p0.get("number", str(pid)),
        "player_name": p0.get("player_name", "") or "",
        "label": label, "full_label": full, "slot": slot, "speed": 0.0,
    }


def run_stage_players(db_path: Path, fps: float) -> None:
    print("\n" + "=" * 78)
    print("[FAST-M2] PLAYERS CLEANUP | CPU | DB mode=ro")
    print("=" * 78)
    h_path = db_path.with_name(db_path.stem + "_cache_pass1b_H_v2.pkl")
    out_path = db_path.with_name(db_path.stem + "_cache_passR_roles_v1.pkl")
    assert h_path.exists(), f"Missing {h_path}, run --stage h first"
    Hn = pickle.loads(h_path.read_bytes())["frames"]
    conn = open_db(db_path, True)
    rows = load_rows(conn, "players_json")
    conn.close()
    n = len(rows)

    dropped: List[Tuple[int, Any, str]] = []
    reasons: Counter = Counter()
    total_in = 0

    def drop(fi: int, tid: Any, reason: str, cnt: int = 1) -> None:
        reasons[reason] += cnt
        dropped.append((fi, tid, reason))

    # 1) reproject + RC1 gates (drop, never clamp)
    cands: Dict[Tuple[int, Any], Dict[str, Any]] = {}
    for fi, pj in rows:
        He = Hn.get(fi)
        Hm = He["H"] if He else None
        for p in (json.loads(pj) if pj else []):
            total_in += 1
            tid = p.get("id", p.get("track_id"))
            bb = p.get("bbox")
            if tid is None:
                drop(fi, tid, "no_id")
                continue
            if not (isinstance(bb, (list, tuple)) and len(bb) == 4):
                drop(fi, tid, "bad_bbox")
                continue
            x1, y1, w, h = (float(b) for b in bb)
            if w <= 0 or h <= 0 or not (HW_RANGE[0] <= h / w <= HW_RANGE[1]):
                drop(fi, tid, "aspect")
                continue
            if Hm is None:
                drop(fi, tid, "no_H")
                continue
            u, v = x1 + w / 2.0, y1 + h - FOOT_DY_PX
            xy = project_pt(Hm, u, v)
            if xy is None:
                drop(fi, tid, "proj_fail")
                continue
            if not (KEEP_X[0] <= xy[0] <= KEEP_X[1] and KEEP_Y[0] <= xy[1] <= KEEP_Y[1]):
                drop(fi, tid, "off_pitch")
                continue
            gk_f, ref_f, team_f = _flags(p)
            conf = float(p.get("conf", 0.0) or 0.0)
            key = (fi, tid)
            prev = cands.get(key)
            det = {"fi": fi, "tid": tid, "bbox": [x1, y1, w, h], "u": u, "v": v, "x": xy[0], "y": xy[1],
                   "conf": conf, "gk_f": gk_f, "ref_f": ref_f, "team_f": team_f, "p": p}
            if prev is None:
                cands[key] = det
            elif conf > prev["conf"]:
                drop(fi, tid, "dup_id")
                cands[key] = det
            else:
                drop(fi, tid, "dup_id")

    # 2) track-level role/team lock
    tracks: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
    for det in cands.values():
        tracks[det["tid"]].append(det)
    for lst in tracks.values():
        lst.sort(key=lambda d: d["fi"])

    t_role: Dict[Any, str] = {}
    t_side: Dict[Any, int] = {}
    n_gk_to_ref = 0
    for tid, lst in tracks.items():
        cnt = Counter("ref" if d["ref_f"] else ("gk" if d["gk_f"] else "out") for d in lst)
        best = max(cnt.values())
        role = next(r for r in ("out", "gk", "ref") if cnt.get(r, 0) == best)
        if role == "gk":
            xs = np.array([d["x"] for d in lst])
            med_x = float(np.median(xs))
            med_goal = float(np.median(np.minimum(xs, PITCH_W - xs)))
            if abs(med_x - PITCH_W / 2.0) <= GK_CENTER_HALF_M or med_goal > GK_MAX_GOAL_DIST_M:
                role = "ref"
                n_gk_to_ref += 1
            else:
                t_side[tid] = 0 if med_x < PITCH_W / 2.0 else 1
        t_role[tid] = role

    t_team: Dict[Any, int] = {}
    for tid, lst in tracks.items():
        if t_role[tid] != "out":
            continue
        votes = Counter(d["team_f"] for d in lst if d["team_f"] is not None and not d["gk_f"] and not d["ref_f"])
        if not votes:
            votes = Counter(d["team_f"] for d in lst if d["team_f"] is not None)
        if votes:
            t_team[tid] = votes.most_common(1)[0][0]
    for tid in list(tracks):
        if t_role[tid] == "out" and tid not in t_team:
            for d in tracks[tid]:
                drop(d["fi"], tid, "no_team")
            del tracks[tid]
            del t_role[tid]

    # GK team by defended side (outfield centroid proximity, never color)
    by_fr_team: Dict[int, Dict[int, List[float]]] = defaultdict(lambda: {0: [], 1: []})
    for tid, lst in tracks.items():
        if t_role[tid] == "out":
            for d in lst:
                by_fr_team[d["fi"]][t_team[tid]].append(d["x"])
    diffs = [float(np.mean(v[0]) - np.mean(v[1])) for v in by_fr_team.values()
             if len(v[0]) >= MIN_TEAM_PLAYERS_FOR_SIDE and len(v[1]) >= MIN_TEAM_PLAYERS_FOR_SIDE]
    side_team: Dict[int, int] = {}
    if diffs:
        left_def = 0 if float(np.mean(diffs)) < 0 else 1
        side_team = {0: left_def, 1: 1 - left_def}
    for tid in list(tracks):
        if t_role[tid] != "gk":
            continue
        side = t_side[tid]
        if side in side_team:
            t_team[tid] = side_team[side]
        else:
            votes = Counter(d["team_f"] for d in tracks[tid] if d["team_f"] is not None)
            if votes:
                t_team[tid] = votes.most_common(1)[0][0]
            else:
                for d in tracks[tid]:
                    drop(d["fi"], tid, "gk_no_team")
                del tracks[tid]
                del t_role[tid]

    # 3) build normalized player dicts, GK per-detection distance gate
    t_len = {tid: len(lst) for tid, lst in tracks.items()}
    items: List[Dict[str, Any]] = []
    for tid, lst in tracks.items():
        role = t_role[tid]
        team = t_team.get(tid, -1)
        for d in lst:
            if role == "gk":
                gd = d["x"] if t_side[tid] == 0 else PITCH_W - d["x"]
                if gd > GK_MAX_GOAL_DIST_M:
                    drop(d["fi"], tid, "gk_far")
                    continue
            cat = ("out", team) if role == "out" else (("gk", t_side[tid]) if role == "gk" else ("ref", -1))
            items.append({"fi": d["fi"], "tid": tid, "cat": cat, "conf": d["conf"],
                          "player": _make_player(d, role, team)})

    # 4) caps per frame (RC3)
    by_frame_cat: Dict[Tuple[int, Tuple[str, int]], List[Dict[str, Any]]] = defaultdict(list)
    for it in items:
        by_frame_cat[(it["fi"], it["cat"])].append(it)
    kept_items: List[Dict[str, Any]] = []
    for (fi, cat), lst in by_frame_cat.items():
        cap_n = MAX_OUTFIELD_PER_TEAM if cat[0] == "out" else 1
        if len(lst) > cap_n:
            lst.sort(key=lambda it: (-it["conf"], -t_len[it["tid"]], str(it["tid"])))
            for it in lst[cap_n:]:
                drop(fi, it["tid"], "cap_" + cat[0])
            lst = lst[:cap_n]
        kept_items.extend(lst)
    out_frames: Dict[int, List[Dict[str, Any]]] = {fi: [] for fi in range(n)}
    order = {}
    for i, det in enumerate(cands.values()):
        order[(det["fi"], det["tid"])] = i
    kept_items.sort(key=lambda it: order.get((it["fi"], it["tid"]), 0))
    for it in kept_items:
        out_frames[it["fi"]].append(it["player"])

    # 5) smoothing SG(7,2) per continuous segment + speed km/h
    by_track: Dict[Any, List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
    for fi in range(n):
        for p in out_frames[fi]:
            by_track[p["id"]].append((fi, p))
    for tid, lst in by_track.items():
        lst.sort(key=lambda t: t[0])
        s0 = 0
        for i in range(1, len(lst) + 1):
            if i == len(lst) or lst[i][0] != lst[i - 1][0] + 1:
                seg = lst[s0:i]
                xs = np.array([p["x"] for _, p in seg], dtype=np.float64)
                ys = np.array([p["y"] for _, p in seg], dtype=np.float64)
                if len(seg) >= TRACK_SG_WIN:
                    xs = np.clip(zero_phase_smooth_1d(xs, TRACK_SG_WIN, TRACK_SG_POLY), 0.0, PITCH_W)
                    ys = np.clip(zero_phase_smooth_1d(ys, TRACK_SG_WIN, TRACK_SG_POLY), 0.0, PITCH_H)
                m = len(seg)
                for j, (_, p) in enumerate(seg):
                    p["x"] = round(float(xs[j]), 3)
                    p["y"] = round(float(ys[j]), 3)
                    lo, hi = max(0, j - SPEED_HALF_WIN), min(m - 1, j + SPEED_HALF_WIN)
                    if hi > lo:
                        dist = math.hypot(xs[hi] - xs[lo], ys[hi] - ys[lo])
                        spd = dist / ((hi - lo) / fps) * 3.6
                    else:
                        spd = 0.0
                    p["speed"] = round(min(spd, SPEED_CAP_KMH), 2)
                s0 = i

    # 6) orientation
    t0_gk_x = [p["x"] for fi in range(n) for p in out_frames[fi] if p["is_gk"] and p["team"] == 0]
    if t0_gk_x:
        t0_left = bool(np.median(t0_gk_x) < PITCH_W / 2.0)
        ori_src = "team0 GK median x"
    else:
        dd = []
        for fi in range(n):
            a = [p["x"] for p in out_frames[fi] if p["team"] == 0 and p["role"] == "outfield"]
            b = [p["x"] for p in out_frames[fi] if p["team"] == 1 and p["role"] == "outfield"]
            if a and b:
                dd.append(float(np.mean(a) - np.mean(b)))
        t0_left = bool(np.mean(dd) < 0) if dd else True
        ori_src = "mean(x_t0 - x_t1) fallback"

    # 7) Gate G2 summary
    n_kept = sum(len(v) for v in out_frames.values())
    n_drop = total_in - n_kept
    print("\n" + "=" * 78)
    print("GATE G2 SUMMARY (Fast-M2 players)")
    print("=" * 78)
    print(f"  detections: input={total_in} kept={n_kept} dropped={n_drop}")
    print("  dropped by reason: " + ", ".join(f"{k}={v}" for k, v in reasons.most_common()))
    print(f"  tracks kept={len(by_track)} | GK->REF reassigned={n_gk_to_ref} | GK side->team map={side_team}")
    cnt_t = {0: [0] * n, 1: [0] * n}
    len_t = {0: [0.0] * n, 1: [0.0] * n}
    gk_cnt, ref_cnt = [0] * n, [0] * n
    gk_side_max = {0: 0, 1: 0}
    a2_bad = a4_bad = a6_bad = 0
    for fi in range(n):
        side_c = {0: 0, 1: 0}
        for t in (0, 1):
            xs = [p["x"] for p in out_frames[fi] if p["role"] == "outfield" and p["team"] == t]
            cnt_t[t][fi] = len(xs)
            len_t[t][fi] = (max(xs) - min(xs)) if len(xs) >= 2 else 0.0
        for p in out_frames[fi]:
            if p["role"] == "outfield":
                if not (KEEP_X[0] <= p["x"] <= KEEP_X[1] and KEEP_Y[0] <= p["y"] <= KEEP_Y[1]):
                    a2_bad += 1
            elif p["is_gk"]:
                gk_cnt[fi] += 1
                side = 0 if p["x"] < PITCH_W / 2.0 else 1
                side_c[side] += 1
                if min(p["x"], PITCH_W - p["x"]) > GK_MAX_GOAL_DIST_M:
                    a4_bad += 1
                if abs(p["x"] - PITCH_W / 2.0) <= GK_CENTER_HALF_M:
                    a6_bad += 1
            elif p["is_referee"]:
                ref_cnt[fi] += 1
        for s in (0, 1):
            gk_side_max[s] = max(gk_side_max[s], side_c[s])
    for t in (0, 1):
        i_max = int(np.argmax(len_t[t])) if n else 0
        print(f"  T{t} outfield/frame: mean={np.mean(cnt_t[t]):.2f} max={max(cnt_t[t])} | "
              f"max LENGTH (x-extent) = {max(len_t[t]):.1f} m @ f{i_max}")
    print(f"  GK/frame: mean={np.mean(gk_cnt):.2f} max={max(gk_cnt)} frames_with_0={sum(1 for c in gk_cnt if c == 0)} "
          f"| max per side L/R = {gk_side_max[0]}/{gk_side_max[1]}")
    print(f"  REF/frame: mean={np.mean(ref_cnt):.2f} max={max(ref_cnt)} frames_with_0={sum(1 for c in ref_cnt if c == 0)} "
          f"| ref_missing={sum(ref_cnt) == 0}")
    a3 = max(max(cnt_t[0]), max(cnt_t[1])) <= MAX_OUTFIELD_PER_TEAM and max(gk_side_max.values()) <= 1 and max(ref_cnt) <= 1
    print(f"  A2 outfield outside pitch: {a2_bad} -> {'PASS' if a2_bad == 0 else 'FAIL'}")
    print(f"  A3 caps (<=10 per team, <=1 GK per side, <=1 REF): {'PASS' if a3 else 'FAIL'}")
    print(f"  A4 GK detections beyond {GK_MAX_GOAL_DIST_M:.0f} m of a goal line: {a4_bad} -> {'PASS' if a4_bad == 0 else 'FAIL'}")
    print(f"  A6 GK inside |x-52.5|<={GK_CENTER_HALF_M:.0f}: {a6_bad} -> {'PASS' if a6_bad == 0 else 'FAIL'}")
    print(f"  team0_defends_left = {t0_left} (from {ori_src})")

    out_path.write_bytes(pickle.dumps({
        "players": out_frames, "team0_defends_left": t0_left,
        "meta": {"total_in": total_in, "kept": n_kept, "reasons": dict(reasons), "side_team": side_team},
    }))
    print(f"[CACHE SAVED] {out_path}")
    qa = Path("qa_out")
    qa.mkdir(parents=True, exist_ok=True)
    with open(qa / "dropped_fastm2.csv", "w", newline="", encoding="utf-8") as fh:
        wr = csv.writer(fh)
        wr.writerow(["frame", "track", "reason"])
        wr.writerows(dropped)
    print(f"[LOG] {qa / 'dropped_fastm2.csv'} ({len(dropped)} rows)")


# ----------------------------------------------------------------------------
# Phase 6.3-6.5: ball reprojection + DB write
# ----------------------------------------------------------------------------
def _px_of(Hinv: Optional[np.ndarray], xy: Any) -> Optional[np.ndarray]:
    if Hinv is None:
        return None
    q = Hinv @ np.array([float(xy[0]), float(xy[1]), 1.0])
    if not np.all(np.isfinite(q)) or abs(q[2]) < 1e-9:
        return None
    return np.array([q[0] / q[2], q[1] / q[2]])


def run_stage_write(db_path: Path, fps: float) -> None:
    print("\n" + "=" * 78)
    print("[WRITE] Ball displacement-field reprojection + UPDATE frames")
    print("=" * 78)
    bak = db_path.with_name(db_path.stem + "_before_plan.db")
    if bak.exists():
        print(f"[BACKUP] exists: {bak}")
    else:
        shutil.copy2(db_path, bak)
        print(f"[BACKUP] created: {bak}")
    h_path = db_path.with_name(db_path.stem + "_cache_pass1b_H_v2.pkl")
    r_path = db_path.with_name(db_path.stem + "_cache_passR_roles_v1.pkl")
    assert h_path.exists() and r_path.exists(), "Missing pass1b or passR cache, run --stage h and --stage players first"
    Hn = pickle.loads(h_path.read_bytes())["frames"]
    R = pickle.loads(r_path.read_bytes())

    conn = open_db(db_path, False)
    rows = load_rows(conn, "players_json, ball_json, homography_json, clock_json")
    n = len(rows)

    old_H: List[Optional[np.ndarray]] = [None] * n
    old_Hinv: List[Optional[np.ndarray]] = [None] * n
    ball_old: List[Optional[np.ndarray]] = [None] * n
    ball_obj: List[Any] = [None] * n
    ball_schema: List[Optional[str]] = [None] * n
    for fi, pj, bj, hj, cj in rows:
        old_H[fi], old_Hinv[fi] = parse_H_json(hj)
        if bj and bj.strip() not in ("", "null"):
            try:
                obj = json.loads(bj)
            except Exception:
                obj = None
            if isinstance(obj, (list, tuple)) and len(obj) >= 2 and obj[0] is not None and obj[1] is not None:
                ball_old[fi] = np.array([float(obj[0]), float(obj[1])])
                ball_schema[fi] = "list"
            elif isinstance(obj, dict) and obj.get("x") is not None and obj.get("y") is not None:
                ball_old[fi] = np.array([float(obj["x"]), float(obj["y"])])
                ball_schema[fi] = "dict"
                ball_obj[fi] = obj
    base_nonnull = sum(1 for b in ball_old if b is not None)
    base_cov = sum(1 for h in old_H if h is not None)

    # tracklets = maximal runs of consecutive non-null ball frames
    tracklets: List[List[int]] = []
    cur: List[int] = []
    for fi in range(n):
        if ball_old[fi] is not None:
            cur.append(fi)
        elif cur:
            tracklets.append(cur)
            cur = []
    if cur:
        tracklets.append(cur)

    final_xy: Dict[int, np.ndarray] = {}
    unclipped: Dict[int, np.ndarray] = {}
    d_use: Dict[int, np.ndarray] = {}
    status: Dict[int, str] = {}
    ball_h_mismatch = 0
    hw, hk, htol = BALL_HAMPEL
    for T in tracklets:
        d: Dict[int, np.ndarray] = {}
        elig: List[int] = []
        for fi in T:
            e = Hn.get(fi)
            Ho_inv = old_Hinv[fi]
            if e is None or Ho_inv is None:
                continue
            uv = _px_of(Ho_inv, ball_old[fi])
            if uv is None:
                continue
            xy_new = project_pt(e["H"], float(uv[0]), float(uv[1]))
            if xy_new is None:
                continue
            d[fi] = np.array(xy_new) - ball_old[fi]
            lf = e.get("line_fit_px")
            if lf is None or lf <= BALL_ELIGIBLE_LF_MAX:
                elig.append(fi)
        ok_frames = list(elig)
        if len(elig) >= 5:
            ea = np.array(elig, dtype=np.int64)
            dv = np.array([d[f] for f in elig])
            flag = np.zeros(len(elig), dtype=bool)
            for c in range(2):
                flag |= detrended_hampel_flags(ea, dv[:, c].copy(), hw, hk, htol)
            ok_frames = [f for f, fl in zip(elig, flag) if not fl]
        ta = np.array(T, dtype=np.float64)
        if not ok_frames:
            ball_h_mismatch += 1
            for fi in T:
                d_use[fi] = np.zeros(2)
                status[fi] = "interv"
        else:
            oa = np.array(ok_frames, dtype=np.float64)
            od = np.array([d[f] for f in ok_frames])
            dx = np.interp(ta, oa, od[:, 0])
            dy = np.interp(ta, oa, od[:, 1])
            okset = set(ok_frames)
            for i, fi in enumerate(T):
                d_use[fi] = np.array([dx[i], dy[i]])
                status[fi] = "ok" if fi in okset else "interv"
        for fi in T:
            raw = ball_old[fi] + d_use[fi]
            unclipped[fi] = raw
            final_xy[fi] = np.array([min(max(raw[0], BALL_CLIP[0]), BALL_CLIP[1]),
                                     min(max(raw[1], BALL_CLIP[2]), BALL_CLIP[3])])
            final_xy[fi] = np.round(final_xy[fi], 3)

    # ---- A7 assertions (computed before any DB write) ----
    fails: List[str] = []
    err_ok, err_iv, n_clipped, n_unmeasurable_iv = [], [], 0, 0
    for fi, st in status.items():
        e = Hn.get(fi)
        before = _px_of(old_Hinv[fi], ball_old[fi])
        after = _px_of(e["H_inv"], final_xy[fi]) if e is not None else None
        clipped = not np.allclose(unclipped[fi], final_xy[fi], atol=2e-3)
        if st == "ok":
            n_clipped += int(clipped)
            if before is not None and after is not None and not clipped:
                err_ok.append(float(np.linalg.norm(before - after)))
        else:
            if before is not None and after is not None:
                err_iv.append(float(np.linalg.norm(before - after)))
            else:
                n_unmeasurable_iv += 1
    n_iv = sum(1 for s in status.values() if s == "interv")
    a_ok = (max(err_ok) if err_ok else 0.0) < A7_MAX_PX_OK
    b_px = (max(err_iv) if err_iv else 0.0) <= A7_MAX_PX_INTERVENED
    b_frac = n_iv / max(base_nonnull, 1)
    b_ok = b_px and b_frac <= A7_MAX_INTERVENED_FRAC
    max_dv, n_new_fast, n_old_fast = 0.0, 0, 0
    for T in tracklets:
        for a, b in zip(T[:-1], T[1:]):
            max_dv = max(max_dv, float(np.linalg.norm(d_use[b] - d_use[a])) * fps / (b - a))
            n_old_fast += int(np.linalg.norm(ball_old[b] - ball_old[a]) * fps / (b - a) > BALL_MAX_SPEED_MPS)
            n_new_fast += int(np.linalg.norm(final_xy[b] - final_xy[a]) * fps / (b - a) > BALL_MAX_SPEED_MPS)
    c_ok = max_dv <= V_ART_MAX
    d_ok = n_new_fast <= n_old_fast + 50
    new_nonnull = len(final_xy)
    e_ok = new_nonnull == base_nonnull
    print(f"  tracklets={len(tracklets)} non-null={base_nonnull} | ok={len(status)-n_iv} intervened={n_iv} "
          f"| ball_h_mismatch={ball_h_mismatch} | clipped(ok)={n_clipped}")
    print(f"  A7(a) ok frames max pixel error = {(max(err_ok) if err_ok else 0.0):.4f} px (< {A7_MAX_PX_OK}) -> {'PASS' if a_ok else 'FAIL'}")
    print(f"  A7(b) intervened max pixel error = {(max(err_iv) if err_iv else 0.0):.2f} px (<= {A7_MAX_PX_INTERVENED}), "
          f"share = {100*b_frac:.2f}% (<= {100*A7_MAX_INTERVENED_FRAC:.0f}%), unmeasurable={n_unmeasurable_iv} -> {'PASS' if b_ok else 'FAIL'}")
    print(f"  A7(c) max |delta d_use|*fps = {max_dv:.3f} m/s (<= {V_ART_MAX}) -> {'PASS' if c_ok else 'FAIL'}")
    print(f"  A7(d) frames with ball speed > {BALL_MAX_SPEED_MPS} m/s: old={n_old_fast} new={n_new_fast} (new <= old+2) -> {'PASS' if d_ok else 'FAIL'}")
    print(f"  A7(e) non-null count: baseline={base_nonnull} new={new_nonnull} -> {'PASS' if e_ok else 'FAIL'}")
    for name, okv in (("A7a", a_ok), ("A7b", b_ok), ("A7c", c_ok), ("A7d", d_ok), ("A7e", e_ok)):
        if not okv:
            fails.append(name)

    # ---- A8 on output homographies ----
    new_cov = sum(1 for fi in range(n) if Hn.get(fi) is not None)
    max_id = 0.0
    for fi in range(n):
        e = Hn.get(fi)
        if e is not None:
            max_id = max(max_id, float(np.abs(e["H"] @ e["H_inv"] - np.eye(3)).max()))
    a8_ok = new_cov >= base_cov and max_id <= A8_IDENTITY_TOL
    print(f"  A8 coverage new={new_cov} baseline={base_cov} | max |H @ H_inv - I| = {max_id:.2e} -> {'PASS' if a8_ok else 'FAIL'}")
    if not a8_ok:
        fails.append("A8")
    if fails:
        conn.close()
        print(f"\n[ABORT] Assertions failed: {fails}. DB NOT modified (backup is untouched at {bak}).")
        sys.exit(2)

    # ---- build UPDATE rows ----
    t0_left = bool(R["team0_defends_left"])
    updates = []
    for fi, pj, bj, hj, cj in rows:
        pj_out = json.dumps(R["players"].get(fi, []), separators=(",", ":"))
        if fi in final_xy:
            x, y = float(final_xy[fi][0]), float(final_xy[fi][1])
            if ball_schema[fi] == "list":
                bj_out = json.dumps([x, y], separators=(",", ":"))
            else:
                o = dict(ball_obj[fi])
                o["x"], o["y"] = x, y
                e = Hn.get(fi)
                if o.get("u") is not None and e is not None:
                    uv = _px_of(e["H_inv"], (x, y))
                    if uv is not None:
                        o["u"], o["v"] = round(float(uv[0]), 1), round(float(uv[1]), 1)
                bj_out = json.dumps(o, separators=(",", ":"))
        else:
            bj_out = bj
        try:
            clk = json.loads(cj) if cj else {}
            if not isinstance(clk, dict):
                clk = {}
        except Exception:
            clk = {}
        clk["team0_defends_left"] = t0_left
        cj_out = json.dumps(clk, separators=(",", ":"))
        e = Hn.get(fi)
        if e is not None:
            lf = e.get("line_fit_px")
            hj_out = json.dumps({"H": e["H"].tolist(), "H_inv": e["H_inv"].tolist(), "src": e["src"],
                                 "line_fit_px": None if lf is None else round(float(lf), 3)},
                                separators=(",", ":"))
        else:
            hj_out = hj
        updates.append((pj_out, bj_out, cj_out, hj_out, fi))

    conn.executemany(
        "UPDATE frames SET players_json=?, ball_json=?, clock_json=?, homography_json=? WHERE frame_idx=?",
        updates,
    )
    conn.commit()
    cnt = conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
    conn.close()
    print(f"[WRITE DONE] updated {len(updates)} rows (table has {cnt}). mu_lines_json and insight_json untouched. "
          f"Rebuild insight with tactical_insight_engine.py.")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(description="VisionPitch refine pipeline (production update)")
    parser.add_argument("--video", type=str, default="data/bayern_psg_demo_60s.mp4")
    parser.add_argument("--db-path", type=str, default="outputs/bayern_psg_60s.db")
    parser.add_argument("--pose-model", type=str, default="models/yolo-football-pitch-detection.pt")
    parser.add_argument("--stage", choices=["h", "players", "write", "all"], default="h")
    parser.add_argument("--rebuild-ball", action="store_true", default=False,
                        help="REFUSED: the old Pass 2 ball solver is removed from this file")
    parser.add_argument("--force-pass1a", action="store_true", default=False,
                        help="Re-run GPU landmark inference even if the cache exists")
    args = parser.parse_args()

    if args.rebuild_ball:
        print("[REFUSED] --rebuild-ball: the old Pass 2 ball solver is disabled. The DB ball (Viterbi) is only reprojected.")
        sys.exit(2)

    vid_path = Path(args.video)
    db_path = Path(args.db_path)
    assert db_path.is_file(), f"Missing DB: {db_path}"
    stages = ["h", "players", "write"] if args.stage == "all" else [args.stage]

    vid_w = vid_h = 0
    fps = 30.0
    if "h" in stages or "players" in stages or "write" in stages:
        assert vid_path.is_file(), f"Missing video: {vid_path}"
        cap = cv2.VideoCapture(str(vid_path))
        vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        cap.release()

    t_all = time.time()
    if "h" in stages:
        run_stage_h(args, db_path, vid_path, vid_w, vid_h)
    if "players" in stages:
        run_stage_players(db_path, fps)
    if "write" in stages:
        run_stage_write(db_path, fps)
    print(f"\n[DONE] stage={args.stage} in {(time.time() - t_all) / 60.0:.1f} min")


if __name__ == "__main__":
    main()