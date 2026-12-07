#!/usr/bin/env python3
"""
Interactive 5-keyframe pitch anchor tool + bidirectional masked LK propagation.
Produces outputs/bayern_psg_60s_cache_pass1b_H_v2.pkl compatible with ultra_refine_60s.py.
"""
import argparse
import json
import pickle
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ultra_refine_60s as ur
from vp_lines import PITCH_TEMPLATE_PTS, line_fit_px, project_points

PITCH_W = 105.0
PITCH_H = 68.0

LANDMARKS: List[Tuple[str, float, float]] = [
    ("L_Corner_Top",      0.0,   0.0),
    ("L_PA_Goal_Top",     0.0,  13.84),
    ("L_6yd_Goal_Top",    0.0,  24.84),
    ("L_6yd_Goal_Bot",    0.0,  43.16),
    ("L_PA_Goal_Bot",     0.0,  54.16),
    ("L_Corner_Bot",      0.0,  68.0),
    ("L_6yd_In_Top",      5.5,  24.84),
    ("L_6yd_In_Bot",      5.5,  43.16),
    ("L_Penalty_Spot",   11.0,  34.0),
    ("L_PA_In_Top",      16.5,  13.84),
    ("L_PA_In_Bot",      16.5,  54.16),
    ("Half_Top",         52.5,   0.0),
    ("Center_Cir_Top",   52.5,  24.85),
    ("Center_Spot",      52.5,  34.0),
    ("Center_Cir_Bot",   52.5,  43.15),
    ("Half_Bot",         52.5,  68.0),
    ("R_PA_In_Top",      88.5,  13.84),
    ("R_PA_In_Bot",      88.5,  54.16),
    ("R_Penalty_Spot",   94.0,  34.0),
    ("R_6yd_In_Top",     99.5,  24.84),
    ("R_6yd_In_Bot",     99.5,  43.16),
    ("R_Corner_Top",    105.0,   0.0),
    ("R_Corner_Bot",    105.0,  68.0),
]

DISP_W, DISP_H = 1440, 810
MAP_X0, MAP_Y0, MAP_W, MAP_H = 14, 46, 336, 218


def _draw_minimap(canvas: np.ndarray, selected_idx: int, used_idxs: set) -> List[Tuple[int, int]]:
    cv2.rectangle(canvas, (MAP_X0 - 6, MAP_Y0 - 6), (MAP_X0 + MAP_W + 6, MAP_Y0 + MAP_H + 6), (20, 20, 20), -1)
    cv2.rectangle(canvas, (MAP_X0, MAP_Y0), (MAP_X0 + MAP_W, MAP_Y0 + MAP_H), (34, 110, 34), -1)
    cv2.rectangle(canvas, (MAP_X0, MAP_Y0), (MAP_X0 + MAP_W, MAP_Y0 + MAP_H), (220, 220, 220), 1)

    def m2p(xm: float, ym: float) -> Tuple[int, int]:
        return (int(round(MAP_X0 + (xm / PITCH_W) * MAP_W)), int(round(MAP_Y0 + (ym / PITCH_H) * MAP_H)))

    cv2.line(canvas, m2p(52.5, 0), m2p(52.5, 68), (200, 200, 200), 1)
    cv2.circle(canvas, m2p(52.5, 34.0), int(round(9.15 / PITCH_W * MAP_W)), (200, 200, 200), 1)
    cv2.rectangle(canvas, m2p(0, 13.84), m2p(16.5, 54.16), (200, 200, 200), 1)
    cv2.rectangle(canvas, m2p(88.5, 13.84), m2p(105, 54.16), (200, 200, 200), 1)

    pts_disp: List[Tuple[int, int]] = []
    for i, (_, xm, ym) in enumerate(LANDMARKS):
        px, py = m2p(xm, ym)
        pts_disp.append((px, py))
        if i == selected_idx:
            col, r = (0, 0, 255), 7
        elif i in used_idxs:
            col, r = (0, 230, 0), 5
        else:
            col, r = (0, 220, 255), 4
        cv2.circle(canvas, (px, py), r, col, -1)
    return pts_disp


def annotate_keyframe(fi: int, total_kf: int, kf_num: int, bgr: np.ndarray) -> np.ndarray:
    h, w = bgr.shape[:2]
    sx, sy = DISP_W / float(w), DISP_H / float(h)
    base_disp = cv2.resize(bgr, (DISP_W, DISP_H), interpolation=cv2.INTER_AREA)

    selected_idx = 9
    pairs: List[Tuple[int, float, float]] = []
    mouse_disp = [DISP_W // 2, DISP_H // 2]
    map_pts: List[Tuple[int, int]] = []
    cached_H: Optional[np.ndarray] = None
    cached_lf: Optional[float] = None

    def recompute_H() -> None:
        nonlocal cached_H, cached_lf
        if len(pairs) < 4:
            cached_H, cached_lf = None, None
            return
        dst_m = np.array([[LANDMARKS[idx][1], LANDMARKS[idx][2]] for idx, _, _ in pairs], dtype=np.float64)
        src_px = np.array([[u, v] for _, u, v in pairs], dtype=np.float64)
        Hinv, _ = cv2.findHomography(dst_m, src_px, cv2.RANSAC, 4.0) if len(pairs) >= 5 else cv2.findHomography(dst_m, src_px, 0)
        if Hinv is None or not np.isfinite(Hinv).all():
            cached_H, cached_lf = None, None
            return
        try:
            H = np.linalg.inv(Hinv)
            if abs(H[2, 2]) < 1e-12:
                cached_H, cached_lf = None, None
                return
            H = H / H[2, 2]
            if not ur.is_sane_H(H, w, h):
                cached_H, cached_lf = None, None
                return
            cached_H = H
            lf, _ = line_fit_px(bgr, np.linalg.inv(H), None)
            cached_lf = lf
        except Exception:
            cached_H, cached_lf = None, None

    def on_mouse(event: int, x: int, y: int, flags: int, param: object) -> None:
        nonlocal selected_idx
        mouse_disp[0], mouse_disp[1] = x, y
        if event == cv2.EVENT_RBUTTONDOWN:
            if pairs:
                pairs.pop()
                recompute_H()
            return
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if MAP_X0 - 8 <= x <= MAP_X0 + MAP_W + 8 and MAP_Y0 - 8 <= y <= MAP_Y0 + MAP_H + 8 and map_pts:
            dists = [np.hypot(x - px, y - py) for px, py in map_pts]
            best_i = int(np.argmin(dists))
            if dists[best_i] <= 16.0:
                selected_idx = best_i
            return
        u_orig = x / sx
        v_orig = y / sy
        for j, (idx, _, _) in enumerate(pairs):
            if idx == selected_idx:
                pairs[j] = (selected_idx, u_orig, v_orig)
                recompute_H()
                return
        pairs.append((selected_idx, u_orig, v_orig))
        recompute_H()

    win_name = "VisionPitch Anchor Homography (ENTER=Accept, Z/RightClick=Undo, C=Clear, Q=Quit)"
    cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win_name, DISP_W, DISP_H)
    cv2.setMouseCallback(win_name, on_mouse)

    while True:
        vis = base_disp.copy()
        if cached_H is not None:
            uv = project_points(PITCH_TEMPLATE_PTS, np.linalg.inv(cached_H))
            ok = np.isfinite(uv).all(1) & (uv[:, 0] >= 0) & (uv[:, 0] < w) & (uv[:, 1] >= 0) & (uv[:, 1] < h)
            for u0, v0 in uv[ok]:
                cv2.circle(vis, (int(round(u0 * sx)), int(round(v0 * sy))), 2, (255, 255, 0), -1)

        for idx, u0, v0 in pairs:
            dx, dy = int(round(u0 * sx)), int(round(v0 * sy))
            cv2.circle(vis, (dx, dy), 6, (0, 255, 0), -1)
            cv2.circle(vis, (dx, dy), 8, (0, 0, 0), 1)
            cv2.putText(vis, LANDMARKS[idx][0], (dx + 8, dy - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1, cv2.LINE_AA)

        cv2.rectangle(vis, (0, 0), (DISP_W, 34), (15, 15, 15), -1)
        lm_name, xm, ym = LANDMARKS[selected_idx]
        lf_str = "N/A" if cached_lf is None else f"{cached_lf:.2f} px"
        status = (f"KF {kf_num}/{total_kf} (frame {fi}) | pts={len(pairs)} | line_fit={lf_str} | "
                  f"ACTIVE: [{selected_idx}] {lm_name} ({xm:.1f}, {ym:.1f}m) | ENTER=Next  Z/RClick=Undo")
        cv2.putText(vis, status, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)

        map_pts = _draw_minimap(vis, selected_idx, {idx for idx, _, _ in pairs})

        ux = int(np.clip(round(mouse_disp[0] / sx), 0, w - 1))
        vy = int(np.clip(round(mouse_disp[1] / sy), 0, h - 1))
        rad = 32
        x0, x1 = max(0, ux - rad), min(w, ux + rad)
        y0, y1 = max(0, vy - rad), min(h, vy + rad)
        patch = bgr[y0:y1, x0:x1]
        if patch.size > 0:
            loupe = cv2.resize(patch, (180, 180), interpolation=cv2.INTER_NEAREST)
            lx0, ly0 = DISP_W - 194, DISP_H - 194
            vis[ly0:ly0 + 180, lx0:lx0 + 180] = loupe
            cv2.rectangle(vis, (lx0, ly0), (lx0 + 180, ly0 + 180), (0, 255, 255), 2)
            cv2.line(vis, (lx0 + 90, ly0 + 70), (lx0 + 90, ly0 + 110), (0, 0, 255), 1)
            cv2.line(vis, (lx0 + 70, ly0 + 90), (lx0 + 110, ly0 + 90), (0, 0, 255), 1)

        cv2.imshow(win_name, vis)
        key = cv2.waitKey(20) & 0xFF
        if key in (13, 10, 32):
            if cached_H is not None:
                cv2.destroyWindow(win_name)
                return cached_H
        elif key in (ord("z"), ord("Z"), 8):
            if pairs:
                pairs.pop()
                recompute_H()
        elif key in (ord("c"), ord("C")):
            pairs.clear()
            recompute_H()
        elif key in (ord("q"), ord("Q"), 27):
            cv2.destroyAllWindows()
            print("Aborted by user.")
            sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", type=Path, default=Path("data/bayern_psg_demo_60s.mp4"))
    ap.add_argument("--db-path", type=Path, default=Path("outputs/bayern_psg_60s.db"))
    ap.add_argument("--n-keyframes", type=int, default=5)
    args = ap.parse_args()

    conn = ur.open_db(args.db_path, True)
    rows = ur.load_rows(conn, "players_json, homography_json")
    conn.close()
    n = len(rows)

    boxes_by_frame: Dict[int, list] = {}
    existing_H: Dict[int, Optional[np.ndarray]] = {}
    for fi, pj, hj in rows:
        boxes_by_frame[fi] = [p["bbox"] for p in (json.loads(pj) if pj else []) if isinstance(p.get("bbox"), list)]
        existing_H[fi], _ = ur.parse_H_json(hj)

    cap = cv2.VideoCapture(str(args.video))
    vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    bgrs: List[np.ndarray] = []
    grays: List[np.ndarray] = []
    for _ in range(n):
        ok, frame = cap.read()
        if not ok:
            break
        bgrs.append(frame)
        grays.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
    cap.release()
    n = len(bgrs)

    kfs = sorted(set(np.linspace(0, n - 1, args.n_keyframes, dtype=int).tolist()))
    print(f"Annotating {len(kfs)} keyframes: {kfs} (total frames={n}, {vid_w}x{vid_h})")

    H_locked: Dict[int, np.ndarray] = {}
    for idx_k, kf in enumerate(kfs, 1):
        H_locked[kf] = annotate_keyframe(kf, len(kfs), idx_k, bgrs[kf])
        lf, _ = line_fit_px(bgrs[kf], np.linalg.inv(H_locked[kf]), None)
        print(f"  [LOCKED] frame {kf:3d}: line_fit_px = {None if lf is None else round(lf, 2)} px")

    t0 = time.time()
    stats: Counter = Counter()
    H_fwd: List[Optional[np.ndarray]] = [None] * n
    H_bwd: List[Optional[np.ndarray]] = [None] * n

    for fi in range(n):
        if fi in H_locked:
            H_fwd[fi] = H_locked[fi]
        elif fi > 0 and H_fwd[fi - 1] is not None:
            res = ur.lk_propagate(grays[fi - 1], grays[fi], bgrs[fi - 1], bgrs[fi],
                                  H_fwd[fi - 1], boxes_by_frame.get(fi - 1, []), stats)
            if res is not None:
                H_fwd[fi] = res[0]

    for fi in range(n - 1, -1, -1):
        if fi in H_locked:
            H_bwd[fi] = H_locked[fi]
        elif fi + 1 < n and H_bwd[fi + 1] is not None:
            res = ur.lk_propagate(grays[fi + 1], grays[fi], bgrs[fi + 1], bgrs[fi],
                                  H_bwd[fi + 1], boxes_by_frame.get(fi + 1, []), stats)
            if res is not None:
                H_bwd[fi] = res[0]

    img_anchors = np.array([[vid_w * u, vid_h * v] for v in ur.ANCHOR_V for u in ur.ANCHOR_U], dtype=np.float64)
    raw_anchors = np.full((n, 9, 2), np.nan, dtype=np.float64)
    src_list = ["interp"] * n

    def _anchors_of(H: Optional[np.ndarray]) -> Optional[np.ndarray]:
        if H is None:
            return None
        pts = [ur.project_pt(H, float(u), float(v)) for u, v in img_anchors]
        return np.array(pts, dtype=np.float64) if all(p is not None for p in pts) else None

    for fi in range(n):
        if fi in H_locked:
            raw_anchors[fi] = _anchors_of(H_locked[fi])
            src_list[fi] = "ai"
            continue
        ka = max(k for k in kfs if k <= fi)
        kb = min(k for k in kfs if k >= fi)
        alpha = (fi - ka) / float(max(1, kb - ka))
        af = _anchors_of(H_fwd[fi])
        ab = _anchors_of(H_bwd[fi])
        if af is not None and ab is not None:
            raw_anchors[fi] = (1.0 - alpha) * af + alpha * ab
            src_list[fi] = "lk"
        elif af is not None:
            raw_anchors[fi] = af
            src_list[fi] = "lk"
        elif ab is not None:
            raw_anchors[fi] = ab
            src_list[fi] = "lk"

    fa = np.arange(n, dtype=np.float64)
    for k in range(9):
        for c in range(2):
            col = raw_anchors[:, k, c]
            fin = np.isfinite(col)
            col_i = np.interp(fa, fa[fin], col[fin])
            col_s = ur.zero_phase_smooth_1d(col_i, win=ur.SG_WIN, poly=ur.SG_POLY)
            raw_anchors[:, k, c] = col_s
    for kf in kfs:
        raw_anchors[kf] = _anchors_of(H_locked[kf])

    frames: Dict[int, Optional[dict]] = {}
    for fi in range(n):
        if fi in H_locked:
            H = H_locked[fi]
        else:
            H, _ = cv2.findHomography(img_anchors, raw_anchors[fi], 0)
            H = H / H[2, 2]
        Hi = np.linalg.inv(H)
        lf, _ = line_fit_px(bgrs[fi], Hi, None)
        frames[fi] = {"H": H, "H_inv": Hi, "src": src_list[fi], "line_fit_px": lf}

    payload = {"frames": frames, "meta": dict(stats)}
    out_path = args.db_path.with_name(args.db_path.stem + "_cache_pass1b_H_v2.pkl")
    out_path.write_bytes(pickle.dumps(payload))
    print(f"[CACHE SAVED] {out_path} in {time.time() - t0:.1f}s")
    ur.print_gate_g1(payload, existing_H, n)


if __name__ == "__main__":
    main()
