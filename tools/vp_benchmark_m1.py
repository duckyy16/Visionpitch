#!/usr/bin/env python
"""
vp_benchmark_m1.py  Stress test, backtest and benchmark for vp_lines.py before Phase 1 (--stage h).

Run from the project root:
    python tools/vp_benchmark_m1.py
    python tools/vp_benchmark_m1.py --video data/bayern_psg_demo_60s.mp4 --db outputs/bayern_psg_60s.db

Suites
    1  Geometric stress test (synthetic): full view + zoomed views with corners behind the camera
    2  Visual robustness (synthetic): line widths, blur, stripes, shadows, ad boards, blobs, degenerate frames
    3  Real video backtest (DB opened with mode=ro and PRAGMA query_only = ON)
    4  Temporal filter backtest: Hampel + SG(13, 2)
    5  CPU speed on a real 1920x1080 frame

HARD RULE: the DB is never written. It is opened with ?mode=ro and PRAGMA query_only = ON, and its
size and mtime are compared before and after suite 3.
Output: PASS/FAIL table on stdout, details in qa_out/benchmark_m1.json. Exit code 1 if any suite FAILs.
A suite whose input file is missing is reported as SKIP.
"""
import argparse
import importlib.util
import json
import math
import platform
import sqlite3
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from scipy.signal import savgol_filter
from scipy.stats import spearmanr

ROOT = Path(__file__).resolve().parent.parent


def _load_vp_lines():
    path = ROOT / "vp_lines.py"
    spec = importlib.util.spec_from_file_location("vp_lines", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load vp_lines from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vp = _load_vp_lines()

W_IMG, H_IMG = 1920, 1080
IMG_SHAPE = (H_IMG, W_IMG)
PITCH_W, PITCH_H = vp.PITCH_W, vp.PITCH_H
OUTSIDE_BGR = (45, 45, 45)
GRASS_A = (30, 120, 30)      # V = 120
GRASS_B = (35, 140, 35)      # V = 140, light mowing stripe
WHITE = (255, 255, 255)

QA_FRAMES = [100, 205, 600, 1200, 1600]
N_REAL_SAMPLES = 30
GOOD_FIT_PX = 3.0
SPEED_ITERS = 50
SPEED_FRAME = 600
SPEED_TARGET_MS = 25.0
TOTAL_FRAMES = 1800


# ============================================================================
# Small utilities
# ============================================================================
def add_check(checks: List[Dict[str, Any]], name: str, ok: bool, value: Any, rule: str) -> None:
    checks.append({"name": name, "pass": bool(ok), "value": value, "rule": rule})


def sanitize(obj: Any) -> Any:
    """Strict-JSON safe copy (NaN/inf -> None, numpy -> python)."""
    if isinstance(obj, dict):
        return {str(k): sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return v if math.isfinite(v) else None
    return obj


def fin(x: Optional[float]) -> bool:
    return x is not None and math.isfinite(x)


def pct(values: List[float], q: float) -> Optional[float]:
    return float(np.percentile(values, q)) if len(values) else None


def fmt(x: Optional[float], nd: int = 2) -> str:
    return "None" if x is None else f"{x:.{nd}f}"


# ============================================================================
# Synthetic renderer (exact ground truth, handles corners behind the camera)
# ============================================================================
def project_uvw(pts_m: np.ndarray, H: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Returns (u, v, w); u and v are NaN where w <= 0."""
    p = np.hstack([pts_m, np.ones((len(pts_m), 1))]) @ H.T
    w = p[:, 2]
    u = np.full(len(w), np.nan)
    v = np.full(len(w), np.nan)
    ok = w > 0
    u[ok] = p[ok, 0] / w[ok]
    v[ok] = p[ok, 1] / w[ok]
    return u, v, w


def camera_H(cam: Tuple[float, float, float], target: Tuple[float, float, float], f: float) -> np.ndarray:
    """Pinhole camera, pitch (x, y, 0) -> image. w equals the depth, so w <= 0 means behind the camera."""
    c = np.asarray(cam, dtype=np.float64)
    fwd = np.asarray(target, dtype=np.float64) - c
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, np.array([0.0, 0.0, 1.0]))
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    R = np.vstack([right, down, fwd])
    t = -R @ c
    K = np.array([[f, 0.0, W_IMG / 2.0], [0.0, f, H_IMG / 2.0], [0.0, 0.0, 1.0]])
    return K @ np.column_stack([R[:, 0], R[:, 1], t])


def build_views() -> Dict[str, np.ndarray]:
    src = np.array([[0, 0], [105, 0], [105, 68], [0, 68]], dtype=np.float32)
    dst = np.array([[420, 170], [1500, 170], [1820, 980], [100, 980]], dtype=np.float32)
    return {
        "full": cv2.getPerspectiveTransform(src, dst).astype(np.float64),
        "zoom_1_corner_behind": camera_H((88.0, -8.0, 8.0), (97.0, 22.0, 0.0), 800.0),
        "zoom_2_corners_behind": camera_H((95.0, 34.0, 12.0), (105.0, 34.0, 0.0), 600.0),
    }


def corners_behind(H: np.ndarray) -> int:
    corners = np.array([[0, 0], [PITCH_W, 0], [PITCH_W, PITCH_H], [0, PITCH_H]], dtype=np.float64)
    return int(np.sum(project_uvw(corners, H)[2] <= 0))


def _line(p0: Any, p1: Any, step: float = 0.05) -> np.ndarray:
    a = np.asarray(p0, dtype=np.float64)
    b = np.asarray(p1, dtype=np.float64)
    n = max(2, int(math.ceil(np.linalg.norm(b - a) / step)) + 1)
    return a + np.linspace(0.0, 1.0, n)[:, None] * (b - a)


def _path(vertices: List[Tuple[float, float]], step: float = 0.05) -> np.ndarray:
    return np.vstack([_line(a, b, step) for a, b in zip(vertices[:-1], vertices[1:])])


def _arc(cx: float, cy: float, r: float, a0: float, a1: float, step: float = 0.05) -> np.ndarray:
    n = max(2, int(math.ceil(abs(a1 - a0) * r / step)) + 1)
    t = np.linspace(a0, a1, n)
    return np.column_stack([cx + r * np.cos(t), cy + r * np.sin(t)])


_POLYLINES: Optional[List[np.ndarray]] = None


def pitch_polylines() -> List[np.ndarray]:
    """Pitch markings as dense polylines in meters, same geometry as the template."""
    global _POLYLINES
    if _POLYLINES is None:
        W, H = PITCH_W, PITCH_H
        a = math.acos(5.5 / 9.15)

        def rect(x0: float, x1: float, y0: float, y1: float) -> np.ndarray:
            return _path([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])

        _POLYLINES = [
            rect(0, W, 0, H),
            _line((52.5, 0.0), (52.5, H)),
            _arc(52.5, 34.0, 9.15, 0.0, 2 * math.pi),
            rect(0, 16.5, 13.84, 54.16),
            rect(W - 16.5, W, 13.84, 54.16),
            rect(0, 5.5, 24.84, 43.16),
            rect(W - 5.5, W, 24.84, 43.16),
            _arc(11.0, 34.0, 9.15, -a, a),
            _arc(94.0, 34.0, 9.15, math.pi - a, math.pi + a),
        ]
    return _POLYLINES


def draw_polyline(img: np.ndarray, pts_m: np.ndarray, H: np.ndarray, thickness: int) -> None:
    """Draw a pitch polyline, split into runs of points in front of the camera."""
    u, v, w = project_uvw(pts_m, H)
    pos = w[w > 0]
    if len(pos) == 0:
        return
    ok = (w > 1e-3 * float(np.median(pos))) & (np.abs(np.nan_to_num(u, nan=1e9)) < 5e4) \
        & (np.abs(np.nan_to_num(v, nan=1e9)) < 5e4)
    idx = np.flatnonzero(ok)
    if len(idx) < 2:
        return
    for run in np.split(idx, np.flatnonzero(np.diff(idx) > 1) + 1):
        if len(run) >= 2:
            pts = np.rint(np.column_stack([u[run], v[run]])).astype(np.int32).reshape(-1, 1, 2)
            cv2.polylines(img, [pts], False, WHITE, thickness, cv2.LINE_8)


def render_frame(
    H: np.ndarray,
    line_px: int = 3,
    stripes: bool = False,
    boards: bool = False,
    shadow: float = 1.0,
    n_blobs: int = 0,
    blur: float = 0.0,
    seed: int = 0,
    draw_lines: bool = True,
) -> np.ndarray:
    """Synthetic broadcast-like frame. H must have w > 0 for points in front of the camera."""
    img = np.full((H_IMG, W_IMG, 3), OUTSIDE_BGR, dtype=np.uint8)

    def fill(x0: float, x1: float, y0: float, y1: float, color: Tuple[int, int, int]) -> None:
        poly = vp.clip_region_to_image([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], H, IMG_SHAPE, 50.0)
        if len(poly) >= 3:
            cv2.fillPoly(img, [np.rint(poly).astype(np.int32)], color)

    fill(-3.0, PITCH_W + 3.0, -3.0, PITCH_H + 3.0, GRASS_A)
    if stripes:
        for k in range(0, 20, 2):
            fill(k * 5.25, (k + 1) * 5.25, -3.0, PITCH_H + 3.0, GRASS_B)
    if boards:  # white ad boards 3.2 to 3.9 m outside the lines, on all four sides
        fill(-3.9, -3.2, -3.9, PITCH_H + 3.9, WHITE)
        fill(PITCH_W + 3.2, PITCH_W + 3.9, -3.9, PITCH_H + 3.9, WHITE)
        fill(-3.9, PITCH_W + 3.9, -3.9, -3.2, WHITE)
        fill(-3.9, PITCH_W + 3.9, PITCH_H + 3.2, PITCH_H + 3.9, WHITE)
    if draw_lines:
        for pl in pitch_polylines():
            draw_polyline(img, pl, H, line_px)
        spots = np.array([[11.0, 34.0], [94.0, 34.0]])
        su, sv, _ = project_uvw(spots, H)
        for a, b in zip(su, sv):
            if np.isfinite(a) and 0 <= a < W_IMG and 0 <= b < H_IMG:
                cv2.circle(img, (int(round(a)), int(round(b))), max(2, line_px), WHITE, -1)
    if n_blobs > 0:
        rng = np.random.default_rng(seed)
        for _ in range(n_blobs):
            pt = np.array([[rng.uniform(3, PITCH_W - 3), rng.uniform(3, PITCH_H - 3)]])
            bu, bv, _ = project_uvw(pt, H)
            if np.isfinite(bu[0]) and 0 <= bu[0] < W_IMG and 0 <= bv[0] < H_IMG:
                cv2.ellipse(img, (int(bu[0]), int(bv[0])), (5, 12), 0, 0, 360, WHITE, -1)
    if shadow < 1.0:
        m = np.zeros((H_IMG, W_IMG), dtype=np.uint8)
        band = np.array([[0.30 * W_IMG, 0], [0.62 * W_IMG, 0], [0.38 * W_IMG, H_IMG], [0.06 * W_IMG, H_IMG]])
        cv2.fillPoly(m, [band.astype(np.int32)], 1)
        sel = m > 0
        img[sel] = (img[sel].astype(np.float32) * shadow).astype(np.uint8)
    if blur > 0:
        img = cv2.GaussianBlur(img, (0, 0), blur)
    return img


def T(dx: float, dy: float) -> np.ndarray:
    return np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]])


def _centered(M: np.ndarray) -> np.ndarray:
    cx, cy = W_IMG / 2.0, H_IMG / 2.0
    return T(cx, cy) @ M @ T(-cx, -cy)


def rot_about_center(deg: float) -> np.ndarray:
    a = math.radians(deg)
    R = np.array([[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])
    return _centered(R)


def persp_about_center(px: float, py: float) -> np.ndarray:
    P = np.eye(3)
    P[2, 0], P[2, 1] = px, py
    return _centered(P)


def _is_convex(poly: np.ndarray) -> bool:
    if len(poly) < 3:
        return False
    e = np.roll(poly, -1, axis=0) - poly
    cross = e[:, 0] * np.roll(e[:, 1], -1) - e[:, 1] * np.roll(e[:, 0], -1)
    tol = 1e-9 * max(1.0, float(np.abs(cross).max()))
    return bool(np.all(cross >= -tol) or np.all(cross <= tol))


def displacement_px(H_true: np.ndarray, M: np.ndarray) -> float:
    """Median image displacement of the visible template points between H_true and M @ H_true."""
    pts = vp.PITCH_TEMPLATE_PTS
    ut, vt, _ = project_uvw(pts, H_true)
    up, vq, _ = project_uvw(pts, M @ H_true)
    ok = np.isfinite(ut) & np.isfinite(up) & (ut >= 0) & (ut < W_IMG) & (vt >= 0) & (vt < H_IMG)
    if ok.sum() < 10:
        return float("nan")
    return float(np.median(np.hypot(ut[ok] - up[ok], vt[ok] - vq[ok])))


def oracle_distance_map(H: np.ndarray) -> np.ndarray:
    """Exact distance (px) to the true painted 1 px markings, rendered without stripes, boards or noise."""
    img = render_frame(H, line_px=1)
    return cv2.distanceTransform((img.min(axis=2) < 255).astype(np.uint8), cv2.DIST_L2, 5)


def oracle_error_px(dt: np.ndarray, H_true: np.ndarray, M: np.ndarray) -> float:
    """
    Ideal value of the metric: median true distance from the perturbed template points to the true
    markings. A translation along a line costs nothing, so this (not the raw displacement) is the
    quantity line_fit_px should rank by.
    """
    pts = vp.PITCH_TEMPLATE_PTS
    ut, vt, _ = project_uvw(pts, H_true)
    up, vq, _ = project_uvw(pts, M @ H_true)
    ok = np.isfinite(ut) & (ut >= 0) & (ut < W_IMG) & (vt >= 0) & (vt < H_IMG)
    ok &= np.isfinite(up) & (up >= 0) & (up < W_IMG) & (vq >= 0) & (vq < H_IMG)
    if ok.sum() < 10:
        return float("nan")
    return float(np.median(dt[np.rint(vq[ok]).astype(int), np.rint(up[ok]).astype(int)]))


# ============================================================================
# Suite 1: geometric stress test
# ============================================================================
def geometry_samples(H: np.ndarray) -> List[Tuple[str, np.ndarray]]:
    """Translations 0..10 px, rotation +-1.5 deg, and a mild perspective warp scaled to ~3 px median displacement."""
    s: List[Tuple[str, np.ndarray]] = [("t0", T(0.0, 0.0))]
    for t in (1.0, 2.0, 4.0, 6.0, 10.0):
        for ang in (45, 135, 225, 315):
            a = math.radians(ang)
            s.append((f"t{t:g}@{ang}", T(t * math.cos(a), t * math.sin(a))))
    for deg in (-1.5, 1.5):
        s.append((f"rot{deg:+.1f}deg", rot_about_center(deg)))
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        d1 = displacement_px(H, persp_about_center(1e-5 * dx, 1e-5 * dy))
        k = min(10.0, 3.0 / d1) if np.isfinite(d1) and d1 > 1e-3 else 1.0
        s.append((f"persp({dx:+d},{dy:+d})x{k:.1f}", persp_about_center(1e-5 * k * dx, 1e-5 * k * dy)))
    return s


def suite_geometry(args: argparse.Namespace) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    metrics: Dict[str, Any] = {}
    rhos: List[float] = []
    for name, H in build_views().items():
        frame = render_frame(H, line_px=3, stripes=True, boards=True)
        nb = corners_behind(H)
        Ho = vp.orient_homography(H, IMG_SHAPE)
        poly = vp.visible_pitch_polygon(Ho, IMG_SHAPE) if Ho is not None else np.empty((0, 2))
        naive = vp.get_pitch_polygon(H, IMG_SHAPE)
        f0, n0 = vp.line_fit_px(frame, H)
        fneg, _ = vp.line_fit_px(frame, -H)

        if name == "full":
            add_check(checks, f"{name}: no corner behind camera", nb == 0, nb, "== 0")
        else:
            add_check(checks, f"{name}: scenario has corners behind camera", nb >= 1, nb, ">= 1")
        add_check(checks, f"{name}: visible polygon convex, no bowtie", _is_convex(poly), len(poly), "convex, >= 3 vertices")
        add_check(checks, f"{name}: finite valid line_fit_px", fin(f0) and n0 >= vp.MIN_TEMPLATE_PTS,
                  {"median": f0, "n_points": n0}, f"finite, n >= {vp.MIN_TEMPLATE_PTS}")
        add_check(checks, f"{name}: perfect H <= 1.0 px", fin(f0) and f0 <= 1.0, f0, "<= 1.0")
        add_check(checks, f"{name}: sign-flipped H identical", fin(f0) and fin(fneg) and abs(f0 - fneg) < 1e-6,
                  {"H": f0, "-H": fneg}, "|diff| < 1e-6")

        errs: List[float] = []
        vals: List[float] = []
        rows: List[Dict[str, Any]] = []
        n_none = 0
        dt = oracle_distance_map(H)
        for sname, M in geometry_samples(H):
            v, n = vp.line_fit_px(frame, M @ H)
            e = oracle_error_px(dt, H, M)
            if v is None:
                n_none += 1
            elif np.isfinite(e):
                errs.append(e)
                vals.append(v)
            rows.append({"sample": sname, "oracle_error_px": e, "displacement_px": displacement_px(H, M),
                         "line_fit_px": v, "n_points": n})
        rho_raw = float(spearmanr(errs, vals)[0]) if len(errs) > 3 else float("nan")
        # Primary check: the six requested translation levels, line_fit_px averaged over the 4 directions
        # of each level (integer-pixel sampling makes single directions differ by about 1 px).
        levels = [0.0, 1.0, 2.0, 4.0, 6.0, 10.0]
        by_level: Dict[float, List[float]] = {lv: [] for lv in levels}
        for r in rows:
            if r["sample"].startswith("t") and r["line_fit_px"] is not None:
                by_level[float(r["sample"][1:].split("@")[0])].append(r["line_fit_px"])
        lv_fit = [float(np.mean(by_level[lv])) if by_level[lv] else float("nan") for lv in levels]
        rho = float(spearmanr(levels, lv_fit)[0]) if np.isfinite(lv_fit).all() else float("nan")
        rhos.append(rho)
        add_check(checks, f"{name}: Spearman(translation 0..10 px, line_fit_px) >= 0.98", fin(rho) and rho >= 0.98, rho, ">= 0.98")
        add_check(checks, f"{name}: per-sample Spearman vs ideal metric >= 0.95", fin(rho_raw) and rho_raw >= 0.95, rho_raw, ">= 0.95")
        warp = [r for r in rows if not r["sample"].startswith("t") and r["line_fit_px"] is not None]
        warp_dev = max((abs(r["line_fit_px"] - r["oracle_error_px"]) for r in warp), default=float("inf"))
        add_check(checks, f"{name}: rotation and warp within 1.5 px of ideal metric", warp_dev <= 1.5, warp_dev, "<= 1.5")
        add_check(checks, f"{name}: no None under perturbation", n_none == 0, n_none, "== 0")
        metrics[name] = {
            "corners_behind": nb,
            "naive_4_corner_polygon_convex": _is_convex(naive) if np.isfinite(naive).all() else False,
            "visible_polygon_vertices": int(len(poly)),
            "perfect_H": {"median_px": f0, "n_points": n0},
            "spearman_translation_levels": rho,
            "translation_level_fit_px": dict(zip(map(str, levels), lv_fit)),
            "warp_max_deviation_px": warp_dev,
            "spearman_per_sample": rho_raw,
            "samples": rows,
        }
    return {"checks": checks, "metrics": metrics,
            "headline": "min Spearman " + fmt(min(rhos) if rhos else None, 3)}


# ============================================================================
# Suite 2: visual robustness
# ============================================================================
def suite_visual(args: argparse.Namespace) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    metrics: Dict[str, Any] = {}
    H = build_views()["full"]
    H_err = T(3.0, 3.0) @ H   # (+3, +3) px error

    def pair(frame: np.ndarray) -> Tuple[Optional[float], Optional[float]]:
        return vp.line_fit_px(frame, H)[0], vp.line_fit_px(frame, H_err)[0]

    def expect_good(tag: str, frame: np.ndarray, max_perfect: float, min_gap: float = 1.5) -> None:
        a, b = pair(frame)
        add_check(checks, f"{tag}: perfect H <= {max_perfect}", fin(a) and a <= max_perfect, a, f"<= {max_perfect}")
        add_check(checks, f"{tag}: +3,+3 px error raises metric by >= {min_gap}",
                  fin(a) and fin(b) and (b - a) >= min_gap, {"perfect": a, "error": b}, f">= {min_gap}")
        metrics[tag] = {"perfect": a, "error_3_3": b}

    # a) line widths and blur
    for w in (1, 3, 5, 8):
        for sigma in (0.0, 1.5):
            tag = f"width{w}_blur{sigma:g}"
            frame = render_frame(H, line_px=w, blur=sigma)
            if w == 1 and sigma > 0:   # 1 px line blurred below the unsaturated threshold: informational
                a, b = pair(frame)
                add_check(checks, f"{tag}: finite or None", (a is None or fin(a)) and (b is None or fin(b)),
                          {"perfect": a, "error": b}, "finite or None (informational)")
                metrics[tag] = {"perfect": a, "error_3_3": b, "note": "undetectable by design"}
            else:
                expect_good(tag, frame, 1.0 if sigma == 0 else 1.5)

    # b) mowing stripes, shadows
    expect_good("mowing_stripes", render_frame(H, stripes=True), 1.0)
    expect_good("shadow_mild_0.6", render_frame(H, stripes=True, shadow=0.6), 1.0)
    expect_good("shadow_hard_0.4", render_frame(H, stripes=True, shadow=0.4), 2.0, min_gap=1.0)

    # c) ad boards: with lines they must not matter, without lines they must be rejected
    expect_good("ad_boards_with_lines", render_frame(H, boards=True), 1.0)
    only_boards, _ = vp.line_fit_px(render_frame(H, boards=True, draw_lines=False), H)
    add_check(checks, "ad boards without lines are rejected (not used as lines)",
              fin(only_boards) and only_boards >= 100.0, only_boards, ">= 100")
    metrics["boards_only"] = only_boards

    # d) 20 white player-like blobs inside the pitch
    shifts: List[float] = []
    for seed in (1, 2, 3):
        for HH in (H, H_err):
            clean, _ = vp.line_fit_px(render_frame(H), HH)
            blob, _ = vp.line_fit_px(render_frame(H, n_blobs=20, seed=seed), HH)
            shifts.append(abs(blob - clean) if fin(clean) and fin(blob) else float("inf"))
    add_check(checks, "20 blobs shift median < 0.5 px (3 seeds x 2 errors)", max(shifts) < 0.5, max(shifts), "< 0.5")
    metrics["blob_shifts_px"] = shifts

    # e) degenerate frames, zero crashes, zero NaNs
    rng = np.random.default_rng(0)
    crowd = rng.integers(0, 256, (H_IMG, W_IMG, 3), dtype=np.uint8)
    crowd[np.arange(H_IMG)[:, None], np.arange(W_IMG)[None, :], crowd.argmin(axis=2)] = 0  # saturated, no white
    degenerate = {
        "all_black": np.zeros((H_IMG, W_IMG, 3), np.uint8),
        "all_white": np.full((H_IMG, W_IMG, 3), 255, np.uint8),
        "non_pitch_crowd": crowd,
    }
    for name, fr in degenerate.items():
        try:
            val, n = vp.line_fit_px(fr, H)
            ok = val is None or (fin(val) and val >= 20.0)
            add_check(checks, f"degenerate {name}: None or high finite value", ok, val, "None or finite >= 20")
        except Exception as exc:  # noqa: BLE001
            add_check(checks, f"degenerate {name}: no crash", False, repr(exc), "no exception")
    for name, Hbad in {"zeros": np.zeros((3, 3)), "nan": np.full((3, 3), np.nan),
                       "identity": np.eye(3), "singular": np.ones((3, 3))}.items():
        try:
            val, n = vp.line_fit_px(render_frame(H), Hbad)
            add_check(checks, f"degenerate H {name}: None or finite", val is None or fin(val), val, "no NaN, no crash")
        except Exception as exc:  # noqa: BLE001
            add_check(checks, f"degenerate H {name}: no crash", False, repr(exc), "no exception")

    failed = sum(1 for c in checks if not c["pass"])
    return {"checks": checks, "metrics": metrics, "headline": f"{len(checks) - failed}/{len(checks)} checks"}


# ============================================================================
# Real data helpers (DB is strictly read-only)
# ============================================================================
def open_ro(db_path: Path) -> sqlite3.Connection:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.execute("PRAGMA query_only = ON;")
    return conn


def parse_json_cell(raw: Any) -> Tuple[Any, bool]:
    if raw is None:
        return None, True
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        obj = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(obj, str):
            obj = json.loads(obj)
        return obj, True
    except Exception:  # noqa: BLE001
        return None, False


def load_h_inv(conn: sqlite3.Connection, idxs: List[int]) -> Dict[int, np.ndarray]:
    q = "SELECT frame_idx, homography_json FROM frames WHERE frame_idx IN (%s)" % ",".join("?" * len(idxs))
    out: Dict[int, np.ndarray] = {}
    for fi, raw in conn.execute(q, idxs).fetchall():
        obj, ok = parse_json_cell(raw)
        if ok and isinstance(obj, dict) and obj.get("H_inv") is not None:
            try:
                arr = np.array(obj["H_inv"], dtype=np.float64)
                if arr.shape == (3, 3) and np.isfinite(arr).all():
                    out[int(fi)] = arr
            except Exception:  # noqa: BLE001
                pass
    return out


def read_frames(video: Path, wanted: List[int]) -> Dict[int, np.ndarray]:
    """Sequential decode (exact frame indices, no seek drift)."""
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"cannot open video {video}")
    want = set(wanted)
    last = max(wanted)
    out: Dict[int, np.ndarray] = {}
    i = 0
    try:
        while i <= last:
            if not cap.grab():
                break
            if i in want:
                ok, fr = cap.retrieve()
                if ok:
                    out[i] = fr
            i += 1
    finally:
        cap.release()
    return out


def sample_indices(n_total: int, n_samples: int, must: List[int]) -> List[int]:
    chosen = sorted({m for m in must if 0 <= m < n_total})
    density = n_samples
    while len(chosen) < min(n_samples, n_total) and density <= 8 * n_samples:
        for c in np.linspace(0, n_total - 1, density).round().astype(int):
            if len(chosen) >= n_samples:
                break
            if int(c) not in chosen:
                chosen.append(int(c))
        density *= 2
    return sorted(chosen)


def db_signature(db: Path) -> Tuple[int, int]:
    st = db.stat()
    return st.st_size, st.st_mtime_ns


# ============================================================================
# Suite 3: real video backtest
# ============================================================================
def suite_real(args: argparse.Namespace) -> Dict[str, Any]:
    video: Path = args.video
    db: Path = args.db
    if not video.exists() or not db.exists():
        return {"status": "SKIP", "checks": [], "metrics": {},
                "headline": f"missing {'video' if not video.exists() else 'db'}"}
    checks: List[Dict[str, Any]] = []
    sig_before = db_signature(db)
    conn = open_ro(db)
    try:
        qo = conn.execute("PRAGMA query_only").fetchone()[0]
        n_rows, max_idx = conn.execute("SELECT COUNT(*), MAX(frame_idx) FROM frames").fetchone()
        n_total = int(max_idx) + 1
        cap = cv2.VideoCapture(str(video))
        n_video = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        if n_video > 0:
            n_total = min(n_total, n_video)
        idxs = sample_indices(n_total, N_REAL_SAMPLES, QA_FRAMES)
        h_by_idx = load_h_inv(conn, idxs)
    finally:
        conn.close()
    frames = read_frames(video, idxs)
    sig_after = db_signature(db)

    per_frame: List[Dict[str, Any]] = []
    for fi in idxs:
        fr, H = frames.get(fi), h_by_idx.get(fi)
        rec: Dict[str, Any] = {"frame_idx": fi, "has_frame": fr is not None, "has_H": H is not None}
        if fr is not None and H is not None:
            ho = vp.orient_homography(H, fr.shape)
            rec["corners_behind"] = corners_behind(ho) if ho is not None else None
            v0, n0 = vp.line_fit_px(fr, H)
            v4, _ = vp.line_fit_px(fr, T(4.0, 4.0) @ H)
            v8, _ = vp.line_fit_px(fr, T(8.0, 8.0) @ H)
            rec.update({"fit_db": v0, "n_points": n0, "fit_plus4": v4, "fit_plus8": v8})
        per_frame.append(rec)

    with_h = [r for r in per_frame if r["has_frame"] and r["has_H"]]
    valid = [r for r in with_h if fin(r.get("fit_db"))]
    vals = [r["fit_db"] for r in valid]
    good = [r for r in valid if r["fit_db"] <= args.good_px]

    def rate(key: str) -> Optional[float]:
        pairs = [(r["fit_db"], r[key]) for r in good if fin(r.get(key))]
        return float(np.mean([b > a for a, b in pairs])) if pairs else None

    rate4, rate8 = rate("fit_plus4"), rate("fit_plus8")
    qa = {r["frame_idx"]: r for r in per_frame if r["frame_idx"] in QA_FRAMES}

    add_check(checks, "DB opened read-only (query_only = 1)", qo == 1, qo, "== 1")
    add_check(checks, "DB file unchanged (size, mtime)", sig_before == sig_after,
              {"before": sig_before, "after": sig_after}, "identical")
    add_check(checks, "frames decoded and H present", len(with_h) >= 0.9 * len(idxs), len(with_h), f">= {0.9 * len(idxs):.0f}")
    add_check(checks, "valid line_fit_px >= 80% of frames with H", len(valid) >= 0.8 * max(1, len(with_h)),
              {"valid": len(valid), "with_H": len(with_h)}, ">= 80%")
    add_check(checks, "all 5 QA frames valid", all(fin(qa.get(q, {}).get("fit_db")) for q in QA_FRAMES),
              {q: qa.get(q, {}).get("fit_db") for q in QA_FRAMES}, "all finite")
    add_check(checks, f"enough good frames (fit <= {args.good_px} px)", len(good) >= 5, len(good), ">= 5")
    add_check(checks, "sensitivity +4,+4: noise raises fit in >= 80% of good frames",
              rate4 is not None and rate4 >= 0.8, rate4, ">= 0.80")
    add_check(checks, "sensitivity +8,+8: noise raises fit in >= 90% of good frames",
              rate8 is not None and rate8 >= 0.9, rate8, ">= 0.90")

    metrics = {
        "n_db_rows": n_rows, "n_sampled": len(idxs), "sampled_indices": idxs,
        "n_with_homography": len(with_h), "n_valid": len(valid),
        "p50": pct(vals, 50), "p90": pct(vals, 90), "p99": pct(vals, 99),
        "good_threshold_px": args.good_px, "n_good": len(good),
        "sensitivity_rate_plus4": rate4, "sensitivity_rate_plus8": rate8,
        "qa_frames": {str(k): v for k, v in qa.items()},
        "per_frame": per_frame,
        "db_signature_before": sig_before, "db_signature_after": sig_after,
    }
    return {"checks": checks, "metrics": metrics,
            "headline": f"valid {len(valid)}/{len(idxs)}, p50/p90/p99 = "
                        f"{fmt(metrics['p50'])}/{fmt(metrics['p90'])}/{fmt(metrics['p99'])} px"}


# ============================================================================
# Suite 4: temporal filter (Hampel + SG(13, 2))
# ============================================================================
def hampel_mask(x: np.ndarray, window: int = 15, n_sigma: float = 3.5, min_thresh: float = 0.4) -> np.ndarray:
    """Hampel flags (True = outlier). |x - med| > n_sigma * 1.4826 * MAD + min_thresh, truncated edge windows."""
    x = np.asarray(x, dtype=np.float64)
    half = window // 2
    pad = np.full(half, np.nan)
    win = np.lib.stride_tricks.sliding_window_view(np.concatenate([pad, x, pad]), window)
    med = np.nanmedian(win, axis=1)
    mad = np.nanmedian(np.abs(win - med[:, None]), axis=1)
    mad = np.where(mad == 0, min_thresh / 1.4826, mad)
    return np.abs(x - med) > n_sigma * 1.4826 * mad + min_thresh


def hampel_detrended(x: np.ndarray, window: int = 15, n_sigma: float = 3.5, min_thresh: float = 0.4) -> np.ndarray:
    """
    Hampel on the residual from a local Theil-Sen line (median of pairwise slopes). A linear pan is
    removed exactly, so the threshold no longer scales with the pan speed. Odd reflection keeps the
    ramp exact at the edges.
    """
    x = np.asarray(x, dtype=np.float64)
    half = window // 2
    xp = np.pad(x, half, mode="reflect", reflect_type="odd")
    win = np.lib.stride_tricks.sliding_window_view(xp, window)
    ii, jj = np.triu_indices(window, k=1)
    slope = np.median((win[:, jj] - win[:, ii]) / (jj - ii), axis=1)
    k = np.arange(window) - half
    trend = np.median(win - slope[:, None] * k[None, :], axis=1)
    return hampel_mask(x - trend, window, n_sigma, min_thresh)


def clean_and_smooth(x: np.ndarray, mask: np.ndarray) -> np.ndarray:
    idx = np.arange(len(x))
    y = x.copy()
    if mask.any() and (~mask).any():
        y[mask] = np.interp(idx[mask], idx[~mask], x[~mask])
    return savgol_filter(y, 13, 2, mode="interp")


def _positions(rng: np.random.Generator, n: int, count: int, length: int, margin: int = 20, gap: int = 30) -> List[int]:
    pos: List[int] = []
    for _ in range(10000):
        if len(pos) >= count:
            break
        p = int(rng.integers(margin, n - margin - length))
        if all(abs(p - q) >= gap for q in pos):
            pos.append(p)
    return sorted(pos)


def run_scenario(slope: float, length: int, amp: float, count: int, trials: int = 20, n: int = 600) -> Dict[str, Any]:
    tp = {"raw": 0, "det": 0}
    fp = {"raw": 0, "det": 0}
    n_out = 0
    n_clean = 0
    se = {"raw": 0.0, "det": 0.0}
    n_se = 0
    interior = np.zeros(n, dtype=bool)
    interior[7:n - 7] = True
    for t in range(trials):
        rng = np.random.default_rng(1000 + t)
        idx = np.arange(n)
        truth = 500.0 + slope * idx
        x = truth + rng.normal(0.0, 0.5, n)
        inj = np.zeros(n, dtype=bool)
        for p in _positions(rng, n, count, length) if count > 0 else []:
            x[p:p + length] += rng.choice([-1.0, 1.0]) * amp
            inj[p:p + length] = True
        near = np.convolve(inj.astype(int), np.ones(7, dtype=int), mode="same") > 0
        clean_zone = interior & ~near
        masks = {"raw": hampel_mask(x), "det": hampel_detrended(x)}
        n_out += int(inj.sum())
        n_clean += int(clean_zone.sum())
        for k, m in masks.items():
            tp[k] += int((m & inj).sum())
            fp[k] += int((m & clean_zone).sum())
            y = clean_and_smooth(x, m)
            se[k] += float(np.sum((y - truth)[interior] ** 2))
        n_se += int(interior.sum())
    return {
        "n_injected": n_out,
        "recall_raw": tp["raw"] / n_out if n_out else None,
        "recall_detrended": tp["det"] / n_out if n_out else None,
        "fp_rate_raw": fp["raw"] / n_clean,
        "fp_rate_detrended": fp["det"] / n_clean,
        "rmse_raw_px": math.sqrt(se["raw"] / n_se),
        "rmse_detrended_px": math.sqrt(se["det"] / n_se),
    }


def suite_temporal(args: argparse.Namespace) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    sc = {
        "isolated_pm10": run_scenario(0.0, 1, 10.0, 12),
        "burst2_pm15": run_scenario(0.0, 2, 15.0, 10),
        "burst3_pm15": run_scenario(0.0, 3, 15.0, 10),
        "ramp3_clean": run_scenario(3.0, 1, 0.0, 0),
        "ramp8_clean": run_scenario(8.0, 1, 0.0, 0),
        "ramp3_spikes_pm10": run_scenario(3.0, 1, 10.0, 12),
        "ramp8_spikes_pm10": run_scenario(8.0, 1, 10.0, 12),
    }
    # Production filter (raw Hampel) on flat series
    add_check(checks, "isolated +-10 px recall (raw Hampel) >= 0.99", sc["isolated_pm10"]["recall_raw"] >= 0.99,
              sc["isolated_pm10"]["recall_raw"], ">= 0.99")
    add_check(checks, "2-frame +-15 px burst recall (raw) >= 0.95", sc["burst2_pm15"]["recall_raw"] >= 0.95,
              sc["burst2_pm15"]["recall_raw"], ">= 0.95")
    add_check(checks, "3-frame +-15 px burst recall (raw) >= 0.95", sc["burst3_pm15"]["recall_raw"] >= 0.95,
              sc["burst3_pm15"]["recall_raw"], ">= 0.95")
    for k in ("isolated_pm10", "burst2_pm15", "burst3_pm15"):
        add_check(checks, f"{k}: false positives (raw) <= 0.5%", sc[k]["fp_rate_raw"] <= 0.005, sc[k]["fp_rate_raw"], "<= 0.005")
        add_check(checks, f"{k}: SG(13,2) pipeline RMSE (raw) <= 1.0 px", sc[k]["rmse_raw_px"] <= 1.0, sc[k]["rmse_raw_px"], "<= 1.0")
    # Smooth pan ramps
    for k in ("ramp3_clean", "ramp8_clean", "ramp3_spikes_pm10", "ramp8_spikes_pm10"):
        add_check(checks, f"{k}: false positives on ramp (raw) <= 0.5%", sc[k]["fp_rate_raw"] <= 0.005, sc[k]["fp_rate_raw"], "<= 0.005")
        add_check(checks, f"{k}: false positives on ramp (detrended) <= 0.5%", sc[k]["fp_rate_detrended"] <= 0.005,
                  sc[k]["fp_rate_detrended"], "<= 0.005")
    for k in ("ramp3_spikes_pm10", "ramp8_spikes_pm10"):
        add_check(checks, f"{k}: spike recall (detrended) >= 0.95", sc[k]["recall_detrended"] >= 0.95,
                  sc[k]["recall_detrended"], ">= 0.95")
        add_check(checks, f"{k}: pipeline RMSE (detrended) <= 1.0 px", sc[k]["rmse_detrended_px"] <= 1.0,
                  sc[k]["rmse_detrended_px"], "<= 1.0")
    blind = {k: sc[k]["recall_raw"] for k in ("ramp3_spikes_pm10", "ramp8_spikes_pm10")}
    note = ("raw Hampel recall on ramps is informational: its MAD scales with the pan speed, so ramp spikes "
            "need the detrended variant" if max(blind.values()) < 0.5 else "raw Hampel still detects ramp spikes")
    metrics = {"scenarios": sc, "raw_recall_on_ramps": blind, "note": note}
    return {"checks": checks, "metrics": metrics,
            "headline": f"ramp spike recall raw/detr {fmt(blind['ramp8_spikes_pm10'])}/"
                        f"{fmt(sc['ramp8_spikes_pm10']['recall_detrended'])}"}


# ============================================================================
# Suite 5: CPU speed
# ============================================================================
def suite_speed(args: argparse.Namespace) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    source = "synthetic_1080p"
    frame: Optional[np.ndarray] = None
    H: Optional[np.ndarray] = None
    if args.video.exists() and args.db.exists():
        sig = db_signature(args.db)
        conn = open_ro(args.db)
        try:
            n_max = conn.execute("SELECT MAX(frame_idx) FROM frames").fetchone()[0]
            idx = SPEED_FRAME if n_max is not None and SPEED_FRAME <= n_max else 0
            hs = load_h_inv(conn, [idx])
        finally:
            conn.close()
        if idx in hs:
            got = read_frames(args.video, [idx])
            if idx in got:
                frame, H, source = got[idx], hs[idx], f"real_frame_{idx}"
        add_check(checks, "DB file unchanged (size, mtime)", sig == db_signature(args.db), sig, "identical")
    if frame is None or H is None:
        H = build_views()["full"]
        frame = render_frame(H, stripes=True)
    for _ in range(3):
        vp.line_fit_px(frame, H)
    times = []
    for _ in range(SPEED_ITERS):
        t0 = time.perf_counter()
        vp.line_fit_px(frame, H)
        times.append((time.perf_counter() - t0) * 1000.0)
    mean_ms = float(np.mean(times))
    p95_ms = float(np.percentile(times, 95))
    total_s = mean_ms * TOTAL_FRAMES / 1000.0
    add_check(checks, f"mean ms/frame < {SPEED_TARGET_MS:g}", mean_ms < SPEED_TARGET_MS, mean_ms, f"< {SPEED_TARGET_MS:g}")
    metrics = {
        "source": source, "frame_shape": list(frame.shape), "iterations": SPEED_ITERS,
        "mean_ms": mean_ms, "p95_ms": p95_ms, "min_ms": float(np.min(times)), "max_ms": float(np.max(times)),
        "projected_total_s_for_1800_frames": total_s, "cv2_threads": int(cv2.getNumThreads()),
    }
    return {"checks": checks, "metrics": metrics,
            "headline": f"mean {mean_ms:.1f} ms, p95 {p95_ms:.1f} ms, 1800 fr = {total_s:.1f} s ({source})"}


# ============================================================================
# Runner
# ============================================================================
SUITES = [
    ("1", "Geometric stress (synthetic)", suite_geometry),
    ("2", "Visual robustness (synthetic)", suite_visual),
    ("3", "Real video backtest", suite_real),
    ("4", "Temporal filter (Hampel + SG)", suite_temporal),
    ("5", "CPU speed", suite_speed),
]


def main() -> None:
    ap = argparse.ArgumentParser(description="vp_lines.py benchmark M1")
    ap.add_argument("--video", type=Path, default=Path("data/bayern_psg_demo_60s.mp4"))
    ap.add_argument("--db", type=Path, default=Path("outputs/bayern_psg_60s.db"))
    ap.add_argument("--out", type=Path, default=Path("qa_out/benchmark_m1.json"))
    ap.add_argument("--good-px", type=float, default=GOOD_FIT_PX, help="a DB frame counts as good when fit <= this")
    ap.add_argument("--only", default="1,2,3,4,5", help="comma separated suite numbers")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",")}

    results: List[Dict[str, Any]] = []
    for num, name, fn in SUITES:
        if num not in only:
            continue
        t0 = time.perf_counter()
        try:
            res = fn(args)
        except Exception as exc:  # noqa: BLE001
            res = {"status": "FAIL", "checks": [], "metrics": {}, "headline": f"crash: {exc!r}",
                   "error": traceback.format_exc()}
        res.setdefault("checks", [])
        if "status" not in res:
            res["status"] = "FAIL" if any(not c["pass"] for c in res["checks"]) else "PASS"
        res["suite"], res["name"] = num, name
        res["seconds"] = round(time.perf_counter() - t0, 2)
        results.append(res)

    line = "=" * 100
    print(line)
    print(" vp_lines.py benchmark M1")
    print(line)
    print(f" {'#':<2} {'Suite':<32} {'Status':<7} {'Checks':<9} {'Time':<7} Headline")
    print("-" * 100)
    for r in results:
        n_pass = sum(1 for c in r["checks"] if c["pass"])
        print(f" {r['suite']:<2} {r['name']:<32} {r['status']:<7} {n_pass}/{len(r['checks']):<7} "
              f"{r['seconds']:<6.1f}s {r.get('headline', '')}")
    print("-" * 100)
    for r in results:
        bad = [c for c in r["checks"] if not c["pass"]]
        for c in bad:
            print(f" FAIL [{r['suite']}] {c['name']}: value={sanitize(c['value'])} rule {c['rule']}")
        if r.get("error"):
            print(r["error"])
    real = next((r for r in results if r["suite"] == "3" and r["status"] != "SKIP"), None)
    if real and real["metrics"].get("qa_frames"):
        print("\n QA frames (DB H_inv, +4,+4 and +8,+8 px shifts):")
        print(f" {'frame':<7} {'fit_db':>8} {'+4,+4':>8} {'+8,+8':>8} {'n_pts':>7}")
        for k, v in sorted(real["metrics"]["qa_frames"].items(), key=lambda kv: int(kv[0])):
            print(f" {k:<7} {fmt(v.get('fit_db')):>8} {fmt(v.get('fit_plus4')):>8} "
                  f"{fmt(v.get('fit_plus8')):>8} {v.get('n_points', 0):>7}")
    n_fail = sum(1 for r in results if r["status"] == "FAIL")
    n_skip = sum(1 for r in results if r["status"] == "SKIP")
    print(line)
    print(f" RESULT: {len(results) - n_fail - n_skip} PASS, {n_fail} FAIL, {n_skip} SKIP")
    print(line)

    report = {
        "meta": {
            "python": platform.python_version(), "opencv": cv2.__version__, "numpy": np.__version__,
            "video": str(args.video), "db": str(args.db),
            "template_points": int(len(vp.PITCH_TEMPLATE_PTS)),
        },
        "suites": results,
        "summary": {"pass": len(results) - n_fail - n_skip, "fail": n_fail, "skip": n_skip},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        json.dump(sanitize(report), f, indent=2, allow_nan=False)
    print(f" Details: {args.out}")
    sys.exit(1 if n_fail else 0)


if __name__ == "__main__":
    main()