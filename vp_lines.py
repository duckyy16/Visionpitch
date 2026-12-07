#!/usr/bin/env python
"""
vp_lines.py  Pitch template line fitting metric (Phase 1C).

Implements `line_fit_px(frame_bgr, H_inv, grass_hue)` per PLAN_BACKEND.md 1C.

Metric: median distance from each projected template point to the nearest painted-line
CENTERLINE pixel (ridge of the inside distance transform), so a wide painted band cannot
hide an offset of up to half its width.

Hardening for broadcast footage (this version):
  1. Homogeneous w sign. H_inv is oriented (and normalised) so visible points have w > 0.
     The pitch polygon is NOT built by projecting 4 corners (a corner behind the camera
     gives a bowtie). The pitch rectangle is clipped in pitch space against w > eps and the
     four image borders (all linear in pitch coordinates), then projected. The result is a
     convex polygon with bounded coordinates.
  2. Touchlines and goal lines stay valid. The pitch rectangle is grown by PITCH_MARGIN_M
     in pitch space (plus POLY_DILATE_PX in image space) instead of eroded, so painted
     boundary lines are inside the mask while ad boards a few meters away stay outside.
  3. Vectorised mask lookup (poly_mask[vi, ui] > 0) and all image work runs on the ROI of
     the visible polygon.
"""
import cv2
import numpy as np
from typing import Optional, Tuple

# FIFA 105x68 pitch template (meters)
PITCH_W = 105.0
PITCH_H = 68.0

# Distances are clipped to this value so an empty / garbage line mask yields a
# large finite number (JSON safe) instead of a huge float from distanceTransform.
DIST_CAP_PX = 200.0
MIN_TEMPLATE_PTS = 120
TOPHAT_KERNEL = 15
TOPHAT_MIN = 25
LINE_V_MIN = 150
LINE_S_MAX = 70
PITCH_MARGIN_M = 0.6        # pitch rectangle is grown by this much (meters) before masking
POLY_DILATE_PX = 2          # extra image-space dilation of the pitch mask
IMG_CLIP_MARGIN_PX = 20.0   # visible polygon is clipped to the image grown by this margin
W_EPS = 1e-3                # w > W_EPS after normalisation (median visible w == 1)
_COORD_LIMIT = 1e5
_ROI_PAD = TOPHAT_KERNEL // 2 + POLY_DILATE_PX + 2

# Rectangular kernel: ~4x faster than the ellipse (separable) and equally good at removing
# structures wider than 15 px (players, grass blobs) while keeping thin painted lines.
_TOPHAT_SE = cv2.getStructuringElement(cv2.MORPH_RECT, (TOPHAT_KERNEL, TOPHAT_KERNEL))
_DILATE_3 = np.ones((3, 3), np.uint8)
_POLY_SE = np.ones((2 * POLY_DILATE_PX + 1, 2 * POLY_DILATE_PX + 1), np.uint8)


def generate_pitch_template_points(step_m: float = 0.5) -> np.ndarray:
    """Generate all pitch template points sampled every `step_m` meters."""
    points: list[list[float]] = []

    # Touchlines (x = 0 and x = 105, running along y)
    for x in [0.0, PITCH_W]:
        y = 0.0
        while y <= PITCH_H:
            points.append([x, y])
            y += step_m

    # Goal lines (y = 0 and y = 68, running along x)
    for y in [0.0, PITCH_H]:
        x = 0.0
        while x <= PITCH_W:
            points.append([x, y])
            x += step_m

    # Halfway line (x = 52.5)
    x = 52.5
    y = 0.0
    while y <= PITCH_H:
        points.append([x, y])
        y += step_m

    # Center circle (radius 9.15 m at 52.5, 34)
    cx, cy, r = 52.5, 34.0, 9.15
    theta = 0.0
    while theta < 2 * np.pi:
        points.append([cx + r * np.cos(theta), cy + r * np.sin(theta)])
        theta += step_m / r

    # Left penalty area: x in [0, 16.5], y in [13.84, 54.16]
    for x in [0.0, 16.5]:
        y = 13.84
        while y <= 54.16:
            points.append([x, y])
            y += step_m
    for y in [13.84, 54.16]:
        x = 0.0
        while x <= 16.5:
            points.append([x, y])
            x += step_m

    # Right penalty area: x in [88.5, 105], y in [13.84, 54.16]
    for x in [88.5, 105.0]:
        y = 13.84
        while y <= 54.16:
            points.append([x, y])
            y += step_m
    for y in [13.84, 54.16]:
        x = 88.5
        while x <= 105.0:
            points.append([x, y])
            x += step_m

    # Left six-yard box: x in [0, 5.5], y in [24.84, 43.16]
    for x in [0.0, 5.5]:
        y = 24.84
        while y <= 43.16:
            points.append([x, y])
            y += step_m
    for y in [24.84, 43.16]:
        x = 0.0
        while x <= 5.5:
            points.append([x, y])
            x += step_m

    # Right six-yard box: x in [99.5, 105], y in [24.84, 43.16]
    for x in [99.5, 105.0]:
        y = 24.84
        while y <= 43.16:
            points.append([x, y])
            y += step_m
    for y in [24.84, 43.16]:
        x = 99.5
        while x <= 105.0:
            points.append([x, y])
            x += step_m

    # Penalty spots (11 m from goal line)
    points.append([11.0, 34.0])
    points.append([94.0, 34.0])

    # Left penalty arc: center (11, 34), only the part outside the box (x >= 16.5)
    cx, cy, r = 11.0, 34.0, 9.15
    theta = -np.pi / 2
    while theta <= np.pi / 2:
        x = cx + r * np.cos(theta)
        if x >= 16.5:
            points.append([x, cy + r * np.sin(theta)])
        theta += step_m / r

    # Right penalty arc: center (94, 34), only the part outside the box (x <= 88.5)
    cx, cy, r = 94.0, 34.0, 9.15
    theta = np.pi / 2
    while theta <= 3 * np.pi / 2:
        x = cx + r * np.cos(theta)
        if x <= 88.5:
            points.append([x, cy + r * np.sin(theta)])
        theta += step_m / r

    return np.array(points, dtype=np.float64)


PITCH_TEMPLATE_PTS = generate_pitch_template_points(0.5)


def project_points(pts_m: np.ndarray, H_inv: np.ndarray) -> np.ndarray:
    """Project pitch points (meters, (N,2)) to image pixels with a 3x3 pitch->image matrix."""
    pts_h = np.hstack([pts_m, np.ones((len(pts_m), 1))])
    proj = (H_inv @ pts_h.T).T
    w = proj[:, 2]
    valid = np.abs(w) > 1e-8
    uv = np.full((len(pts_m), 2), np.nan)
    if np.any(valid):
        uv[valid] = proj[valid, :2] / w[valid, np.newaxis]
    return uv


def get_pitch_polygon(H_inv: np.ndarray, img_shape: Tuple[int, int]) -> np.ndarray:
    """Raw projection of the 4 pitch corners (NOT safe when a corner is behind the camera).

    Kept for backward compatibility. line_fit_px uses visible_pitch_polygon instead.
    """
    corners_m = np.array([
        [0.0, 0.0],
        [PITCH_W, 0.0],
        [PITCH_W, PITCH_H],
        [0.0, PITCH_H],
    ], dtype=np.float64)
    return project_points(corners_m, H_inv)


def erode_polygon(poly: np.ndarray, erosion_px: float) -> np.ndarray:
    """Legacy helper (no longer used by line_fit_px)."""
    centroid = np.mean(poly, axis=0)
    return centroid + (poly - centroid) * (
        1.0 - erosion_px / max(np.linalg.norm(poly - centroid, axis=1).max(), 1e-6)
    )


def point_in_polygon(pt: np.ndarray, poly: np.ndarray) -> bool:
    """Legacy ray casting test (no longer used by line_fit_px)."""
    x, y = pt
    n = len(poly)
    inside = False
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if ((y1 > y) != (y2 > y)) and (x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-9) + x1):
            inside = not inside
    return inside


def _project_hom(pts_m: np.ndarray, H: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Homogeneous projection, returns (u*w, v*w, w) without dividing."""
    p = np.hstack([pts_m, np.ones((len(pts_m), 1))]) @ H.T
    return p[:, 0], p[:, 1], p[:, 2]


def orient_homography(H_inv: np.ndarray, img_shape: Tuple[int, ...]) -> Optional[np.ndarray]:
    """
    Return H with the sign flipped (if needed) and the scale normalised so that template
    points visible in the image have w > 0 and a median w of 1. None if H is unusable.

    Sign rule: the sign that puts clearly more in-image template points at w > 0 wins
    (factor 2). When that is ambiguous, the sign of w at the pitch center decides.
    """
    H = np.asarray(H_inv, dtype=np.float64)
    if H.shape != (3, 3) or not np.isfinite(H).all():
        return None
    h_img, w_img = img_shape[:2]
    px, py, pw = _project_hom(PITCH_TEMPLATE_PTS, H)
    with np.errstate(all="ignore"):
        u = px / pw
        v = py / pw
        in_img = (np.abs(pw) > 1e-12) & (u >= 0) & (u < w_img) & (v >= 0) & (v < h_img)
    n_pos = int(np.count_nonzero(in_img & (pw > 0)))
    n_neg = int(np.count_nonzero(in_img & (pw < 0)))
    if n_pos == 0 and n_neg == 0:
        return None
    if n_pos >= 2 * n_neg:
        sign = 1.0
    elif n_neg >= 2 * n_pos:
        sign = -1.0
    else:
        w_c = float((H @ np.array([PITCH_W / 2.0, PITCH_H / 2.0, 1.0]))[2])
        sign = 1.0 if w_c >= 0 else -1.0
    sel = in_img & (sign * pw > 0)
    if not sel.any():
        return None
    scale = float(np.median(sign * pw[sel]))
    if not scale > 0:
        return None
    return H * (sign / scale)


def clip_polygon_halfplane(poly: np.ndarray, a: np.ndarray) -> np.ndarray:
    """Sutherland-Hodgman clip of a polygon (N,2) to {p : a[0]*x + a[1]*y + a[2] >= 0}."""
    n = len(poly)
    if n == 0:
        return np.empty((0, 2))
    f = poly @ a[:2] + a[2]
    out = []
    for i in range(n):
        j = (i + 1) % n
        fi, fj = f[i], f[j]
        if fi >= 0:
            out.append(poly[i])
        if (fi >= 0) != (fj >= 0):
            t = fi / (fi - fj)
            out.append(poly[i] + t * (poly[j] - poly[i]))
    return np.array(out, dtype=np.float64).reshape(-1, 2)


def clip_region_to_image(
    region_m: np.ndarray,
    H: np.ndarray,
    img_shape: Tuple[int, ...],
    img_margin_px: float = IMG_CLIP_MARGIN_PX,
) -> np.ndarray:
    """
    Clip a convex pitch region (meters, (N,2)) to w > W_EPS and to the image grown by
    `img_margin_px`, then project it. H must be oriented (w > 0 in front of the camera).
    Every constraint is linear in (x, y, 1), so the clip happens in pitch space and the
    projected polygon is convex and bounded. Returns (M,2) pixels or an empty (0,2) array.
    """
    h_img, w_img = img_shape[:2]
    r0, r1, r2 = H[0], H[1], H[2]
    m = float(img_margin_px)
    planes = (
        r2 - np.array([0.0, 0.0, W_EPS]),   # w >= W_EPS
        r0 + m * r2,                        # u >= -m
        (w_img + m) * r2 - r0,              # u <= w_img + m
        r1 + m * r2,                        # v >= -m
        (h_img + m) * r2 - r1,              # v <= h_img + m
    )
    poly = np.asarray(region_m, dtype=np.float64).reshape(-1, 2)
    for a in planes:
        poly = clip_polygon_halfplane(poly, a)
        if len(poly) < 3:
            return np.empty((0, 2))
    px, py, pw = _project_hom(poly, H)
    pw = np.maximum(pw, 1e-12)
    return np.column_stack([px / pw, py / pw])


def visible_pitch_polygon(
    H: np.ndarray,
    img_shape: Tuple[int, ...],
    margin_m: float = PITCH_MARGIN_M,
) -> np.ndarray:
    """Visible part of the pitch (grown by margin_m) in image pixels. H must be oriented."""
    m = float(margin_m)
    region = np.array([
        [-m, -m],
        [PITCH_W + m, -m],
        [PITCH_W + m, PITCH_H + m],
        [-m, PITCH_H + m],
    ], dtype=np.float64)
    return clip_region_to_image(region, H, img_shape)


def line_centerline_mask(line_mask: np.ndarray) -> np.ndarray:
    """
    Reduce a boolean line mask to its centerline (ridge of the inside distance
    transform). Works for 1 px lines (ridge == line) and wide bands alike.
    """
    mask_u8 = line_mask.astype(np.uint8)
    d_in = cv2.distanceTransform(mask_u8, cv2.DIST_L2, 5)  # 0 on background
    local_max = cv2.dilate(d_in, _DILATE_3)
    return (d_in > 0) & (d_in >= local_max)


def line_fit_px(
    frame_bgr: np.ndarray,
    H_inv: np.ndarray,
    grass_hue: Optional[float] = None,
) -> Tuple[Optional[float], int]:
    """
    Median distance (px) from projected pitch template points to the nearest painted-line
    centerline pixel.

    Args:
        frame_bgr: BGR image (H, W, 3)
        H_inv: 3x3 matrix mapping pitch meters -> image pixels (any overall sign/scale)
        grass_hue: unused, kept for API compatibility

    Returns:
        (median_distance_px, num_points_used), or (None, 0) if H is unusable or fewer than
        MIN_TEMPLATE_PTS template points are usable. A frame without any line pixels returns
        (DIST_CAP_PX, n).
    """
    h_img, w_img = frame_bgr.shape[:2]

    # 1. Orient H, visible pitch polygon (clipped in pitch space, never a bowtie)
    H = orient_homography(H_inv, (h_img, w_img))
    if H is None:
        return None, 0
    poly = visible_pitch_polygon(H, (h_img, w_img))
    if len(poly) < 3 or not np.isfinite(poly).all():
        return None, 0

    # 2. ROI of the polygon
    x0 = max(0, int(np.floor(poly[:, 0].min())) - _ROI_PAD)
    y0 = max(0, int(np.floor(poly[:, 1].min())) - _ROI_PAD)
    x1 = min(w_img, int(np.ceil(poly[:, 0].max())) + _ROI_PAD + 1)
    y1 = min(h_img, int(np.ceil(poly[:, 1].max())) + _ROI_PAD + 1)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None, 0
    rh, rw = y1 - y0, x1 - x0

    poly_mask = np.zeros((rh, rw), dtype=np.uint8)
    cv2.fillPoly(poly_mask, [np.rint(poly - (x0, y0)).astype(np.int32)], 1)
    poly_mask = cv2.dilate(poly_mask, _POLY_SE)

    # 3. Template points: in front of the camera, inside the ROI, inside the pitch mask
    px, py, pw = _project_hom(PITCH_TEMPLATE_PTS, H)
    front = pw > W_EPS
    u = np.full(len(pw), -1e6)
    v = np.full(len(pw), -1e6)
    np.divide(px, pw, out=u, where=front)
    np.divide(py, pw, out=v, where=front)
    ui = np.rint(u).astype(np.int64) - x0
    vi = np.rint(v).astype(np.int64) - y0
    in_roi = (ui >= 0) & (ui < rw) & (vi >= 0) & (vi < rh)
    ui, vi = ui[in_roi], vi[in_roi]
    keep = poly_mask[vi, ui] > 0
    ui, vi = ui[keep], vi[keep]
    n_pts = int(len(ui))
    if n_pts < MIN_TEMPLATE_PTS:
        return None, 0

    # 4. Line mask: white top-hat on V, bright, unsaturated, inside the pitch mask
    roi = np.ascontiguousarray(frame_bgr[y0:y1, x0:x1])
    b, g, r = cv2.split(roi)
    vmax = cv2.max(cv2.max(b, g), r)
    tophat = cv2.morphologyEx(vmax, cv2.MORPH_TOPHAT, _TOPHAT_SE)
    cand = cv2.threshold(tophat, TOPHAT_MIN, 255, cv2.THRESH_BINARY)[1]
    cand = cv2.bitwise_and(cand, cv2.threshold(vmax, LINE_V_MIN - 1, 255, cv2.THRESH_BINARY)[1], mask=poly_mask)
    ys, xs = np.nonzero(cand)
    if len(ys) == 0:
        return float(DIST_CAP_PX), n_pts
    vmin = cv2.min(cv2.min(b, g), r)
    vm = vmax[ys, xs].astype(np.int32)
    vn = vmin[ys, xs].astype(np.int32)
    unsat = (vm - vn) * 510 < LINE_S_MAX * 2 * vm + vm  # HSV S = round(255*(V-min)/V) <= LINE_S_MAX
    if not unsat.any():
        return float(DIST_CAP_PX), n_pts
    line_u8 = np.zeros((rh, rw), dtype=np.uint8)
    line_u8[ys[unsat], xs[unsat]] = 1

    # 5. Centerline pixels, then distance to the nearest centerline pixel
    d_in = cv2.distanceTransform(line_u8, cv2.DIST_L2, 3)  # only the ridge is needed here
    ridge = cv2.compare(d_in, cv2.dilate(d_in, _DILATE_3), cv2.CMP_GE)
    center = cv2.bitwise_and(ridge, cv2.compare(d_in, 0.0, cv2.CMP_GT))
    dist = cv2.distanceTransform(cv2.bitwise_not(center), cv2.DIST_L2, 5)  # 0 on centerline pixels

    # 6. Sample at projected template points
    distances = np.minimum(dist[vi, ui], DIST_CAP_PX)
    return float(np.median(distances)), n_pts


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        img = cv2.imread(sys.argv[1])
        if img is not None:
            h_i, w_i = img.shape[:2]
            # Rough full-frame pitch->image matrix, only for a smoke test
            H_pitch_to_img = np.eye(3, dtype=np.float64)
            H_pitch_to_img[0, 0] = w_i / PITCH_W
            H_pitch_to_img[1, 1] = h_i / PITCH_H
            med, n = line_fit_px(img, H_pitch_to_img)
            print(f"median={med}, n={n}")