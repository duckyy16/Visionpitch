#!/usr/bin/env python
"""
vp_baseline.py — Compute baseline metrics from the SQLite DB (strictly read-only).
Outputs qa_out/baseline.json (PLAN_BACKEND.md Phase 0.5).

Run from the project root:
    python tools/vp_baseline.py
    python tools/vp_baseline.py --carrier-key <dotted.path>   # only if auto-discovery picks the wrong key

Changes vs. the first version:
  * The DB is opened with SQLite URI mode=ro (a write raises an error).
  * Every JSON cell goes through parse_json_cell(); parse failures are counted and
    reported instead of being swallowed by `except: continue`.
  * carrier_lock_pct / phantom_passing_frames discover the real key names in
    insight_json, report which key was used, and return null (not 0.0) when the key
    cannot be found, so a parsing problem can never look like a measurement.
  * "displacement_field_p99_px" ignores non-consecutive frames, ball positions outside the
    image (bad H) and in-image jumps above a MAD threshold. It is a pixel quantity and is
    NOT used for V_ART_MAX.
  * V_ART_MAX is in m/s. It stays at the plan floor (2.0) at Phase 0 because the
    displacement field d = H_new(H_old_inv(xy)) - xy needs H_new, which does not exist
    yet. calibrate_v_art_max() is provided for Phase 6.3.
"""
import argparse
import hashlib
import json
import math
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

import numpy as np

DB_PATH = Path("outputs/bayern_psg_60s.db")
OUT_PATH = Path("qa_out/baseline.json")

FPS = 30.0
IMG_W = 1920
IMG_H = 1080
IMG_MARGIN_PX = 50.0              # ball image positions farther outside the frame are bad-H artefacts
STEP_OUTLIER_K = 10.0             # consecutive-frame ball steps above median + K*1.4826*MAD are bad-H jumps
STEP_OUTLIER_MIN_PX = 60.0        # ...but never trim below this (MAD can be ~0 on very smooth ball tracks)
CARRIER_MAX_BALL_SPEED_MPS = 11.5  # same constant as the engine (Invariants)
V_ART_MAX_FLOOR_MPS = 2.0
V_ART_MAX_P99_FACTOR = 1.5

_NULL_STRINGS = {"", "none", "null", "nan", "-1"}


# ----------------------------------------------------------------------------
# DB / JSON helpers
# ----------------------------------------------------------------------------
def open_ro(db_path: Path) -> sqlite3.Connection:
    """Open the SQLite DB read-only (URI mode=ro). Works with Windows paths."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    conn.execute("PRAGMA query_only = ON;")
    return conn


def parse_json_cell(raw: Any) -> Tuple[Any, bool]:
    """Return (obj, ok). Handles str/bytes and double-encoded JSON. None -> (None, True)."""
    if raw is None:
        return None, True
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        obj = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(obj, str):  # JSON string containing JSON
            obj = json.loads(obj)
        return obj, True
    except Exception:
        return None, False


def _finite(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _sanitize(obj: Any) -> Any:
    """Make the structure strict-JSON safe (NaN/inf -> None, numpy -> python)."""
    if isinstance(obj, dict):
        sanitized: dict[str, Any] = {}
        obj_dict = cast(Dict[Any, Any], obj)
        for k, v in obj_dict.items():
            key: str = str(k)
            sanitized[key] = _sanitize(v)
        return sanitized
    if isinstance(obj, (list, tuple)):
        obj_list = cast(List[Any], obj)
        return [_sanitize(item) for item in obj_list]
    if isinstance(obj, (np.integer,)):
        return int(cast(Any, obj))
    if isinstance(obj, (np.floating, float)):
        v = float(cast(Any, obj))
        return v if math.isfinite(v) else None
    return obj


def _pct(values: List[float], q: float) -> Optional[float]:
    return float(np.percentile(values, q)) if len(values) else None


# ----------------------------------------------------------------------------
# Ball metrics
# ----------------------------------------------------------------------------
def sha1_of_concat_ball_json(conn: sqlite3.Connection) -> str:
    """SHA1 of concatenated ball_json strings (non-null only, ordered by frame_idx)."""
    cursor = conn.cursor()
    cursor.execute("SELECT ball_json FROM frames WHERE ball_json IS NOT NULL ORDER BY frame_idx")
    parts = [row[0] if isinstance(row[0], str) else str(row[0]) for row in cursor.fetchall()]
    return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()


def ball_non_null_count(conn: sqlite3.Connection) -> int:
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM frames WHERE ball_json IS NOT NULL")
    return cursor.fetchone()[0]


def _load_ball_rows(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """Rows with a usable ball [x, y]. H_inv is None when homography is missing/unparsable."""
    cursor = conn.cursor()
    cursor.execute(
        "SELECT frame_idx, ball_json, homography_json FROM frames "
        "WHERE ball_json IS NOT NULL ORDER BY frame_idx"
    )
    rows: List[Dict[str, Any]] = []
    for frame_idx, ball_json, homog_json in cursor.fetchall():
        ball, ok = parse_json_cell(ball_json)
        if not ok or not isinstance(ball, (list, tuple)):
            continue
        ball_values = cast(List[Any] | Tuple[Any, ...], ball)
        if len(ball_values) < 2:
            continue
        bx, by = _finite(ball_values[0]), _finite(ball_values[1])
        if bx is None or by is None:
            continue
        H_inv = None
        homog, ok_h = parse_json_cell(homog_json)
        if ok_h and isinstance(homog, dict):
            homog_dict = cast(Dict[str, Any], homog)
            if homog_dict.get("H_inv") is not None:
                try:
                    arr = np.array(homog_dict["H_inv"], dtype=np.float64)
                    if arr.shape == (3, 3) and np.isfinite(arr).all():
                        H_inv = arr
                except Exception:
                    H_inv = None
        rows.append({"frame_idx": int(frame_idx), "x": bx, "y": by, "H_inv": H_inv})
    return rows


def _project_ball(row: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    if row["H_inv"] is None:
        return None
    uvw = row["H_inv"] @ np.array([row["x"], row["y"], 1.0])
    if abs(uvw[2]) < 1e-8:
        return None
    u, v = uvw[0] / uvw[2], uvw[1] / uvw[2]
    if not (math.isfinite(u) and math.isfinite(v)):
        return None
    return float(u), float(v)


def _in_image(u: float, v: float, img_w: int, img_h: int, margin: float) -> bool:
    return (-margin <= u <= img_w + margin) and (-margin <= v <= img_h + margin)


def ball_image_stats(rows: List[Dict[str, Any]], img_w: int, img_h: int) -> Dict[str, Any]:
    """
    Per-frame ball image position H_inv @ ball_xy (kept for Phase 6.4a, all finite
    positions, with a parallel frame_idx list) plus outlier-robust step statistics.
    """
    positions: List[List[float]] = []
    frame_idxs: List[int] = []
    n_no_h = 0
    for r in rows:
        uv = _project_ball(r)
        if uv is None:
            n_no_h += 1
            continue
        positions.append([uv[0], uv[1]])
        frame_idxs.append(r["frame_idx"])

    inside_flags = [_in_image(u, v, img_w, img_h, IMG_MARGIN_PX) for u, v in positions]
    n_outside = int(len(positions) - sum(inside_flags))

    steps: List[float] = []
    for i in range(1, len(positions)):
        if frame_idxs[i] - frame_idxs[i - 1] != 1:
            continue  # only consecutive frames
        if not (inside_flags[i] and inside_flags[i - 1]):
            continue  # skip bad-H artefacts (ball projected far outside the image)
        steps.append(float(np.hypot(positions[i][0] - positions[i - 1][0],
                                    positions[i][1] - positions[i - 1][1])))

    # Remaining bad-H frames stay inside the image but jump. Trim them with a MAD rule.
    thr = None
    inliers = steps
    if steps:
        med = float(np.median(steps))
        mad = float(np.median(np.abs(np.array(steps) - med)))
        thr = max(STEP_OUTLIER_MIN_PX, med + STEP_OUTLIER_K * 1.4826 * mad)
        inliers = [s for s in steps if s <= thr]

    return {
        "positions": positions,
        "frame_idx": frame_idxs,
        "n_no_homography": n_no_h,
        "n_outside_image": n_outside,
        "step_px": {
            "n_pairs_consecutive_inside": len(steps),
            "n_outlier_excluded": len(steps) - len(inliers),
            "outlier_threshold_px": thr,
            "p50": _pct(inliers, 50),
            "p99": _pct(inliers, 99),          # robust value, used for displacement_field_p99_px
            "p99_raw": _pct(steps, 99),
            "max_raw": float(max(steps)) if steps else None,
        },
    }


def ball_speed_stats(rows: List[Dict[str, Any]], fps: float) -> Dict[str, Any]:
    """Ball speed in m/s from consecutive-frame pitch positions (Phase 6.4d reference)."""
    speeds: List[float] = []
    for i in range(1, len(rows)):
        if rows[i]["frame_idx"] - rows[i - 1]["frame_idx"] != 1:
            continue
        speeds.append(math.hypot(rows[i]["x"] - rows[i - 1]["x"], rows[i]["y"] - rows[i - 1]["y"]) * fps)
    return {
        "unit": "m/s",
        "fps": fps,
        "n_pairs": len(speeds),
        "p50": _pct(speeds, 50),
        "p99": _pct(speeds, 99),
        "max": float(max(speeds)) if speeds else None,
        "frames_gt_11p5_mps": int(sum(1 for s in speeds if s > CARRIER_MAX_BALL_SPEED_MPS)),
    }


def calibrate_v_art_max(
    d_xy_m: np.ndarray,
    frame_idx: np.ndarray,
    fps: float = FPS,
    floor_mps: float = V_ART_MAX_FLOOR_MPS,
    factor: float = V_ART_MAX_P99_FACTOR,
) -> Dict[str, Any]:
    """
    For Phase 6.3. d_xy_m: (N, 2) displacement-field samples in METERS on the trusted
    (Hampel-passed) ball frames, frame_idx: (N,) ascending frame numbers.
    Artificial velocity between neighbouring samples = |d[k+1] - d[k]| * fps / gap  [m/s].
    Returns V_ART_MAX = max(floor, factor * p99).
    """
    d = np.asarray(d_xy_m, dtype=np.float64).reshape(-1, 2)
    f = np.asarray(frame_idx, dtype=np.float64).reshape(-1)
    if len(d) < 2 or len(d) != len(f):
        return {"V_ART_MAX": floor_mps, "n_pairs": 0, "p99_mps": None, "unit": "m/s"}
    gap = np.diff(f)
    ok = gap > 0
    v = np.hypot(*np.diff(d, axis=0).T)[ok] * fps / gap[ok]
    v = v[np.isfinite(v)]
    p99 = float(np.percentile(v, 99)) if len(v) else None
    return {
        "V_ART_MAX": float(max(floor_mps, factor * p99)) if p99 is not None else floor_mps,
        "n_pairs": int(len(v)),
        "p99_mps": p99,
        "unit": "m/s",
    }


# ----------------------------------------------------------------------------
# Player metrics (semantics unchanged from the first version)
# ----------------------------------------------------------------------------
def _outfield(p: Any, team: int) -> bool:
    if not isinstance(p, dict):
        return False
    player = cast(Dict[str, Any], p)
    return (
        player.get("team") == team
        and not bool(player.get("is_gk"))
        and not bool(player.get("is_referee"))
    )


def per_team_outfield_counts(conn: sqlite3.Connection) -> Dict[str, Any]:
    cursor = conn.cursor()
    cursor.execute("SELECT players_json FROM frames WHERE players_json IS NOT NULL")
    c0: List[int] = []
    c1: List[int] = []
    errors = 0
    for (raw,) in cursor.fetchall():
        players, ok = parse_json_cell(raw)
        if not ok or not isinstance(players, list):
            errors += 1
            continue
        c0.append(sum(1 for player in cast(List[Any], players) if _outfield(player, 0)))
        c1.append(sum(1 for player in cast(List[Any], players) if _outfield(player, 1)))
    return {
        "team0_mean": float(np.mean(c0)) if c0 else 0.0,
        "team1_mean": float(np.mean(c1)) if c1 else 0.0,
        "n_parse_errors": errors,
    }


def team_length_stats(conn: sqlite3.Connection) -> Dict[str, Any]:
    """LENGTH (max x - min x) per team per frame from player pitch positions."""
    cursor = conn.cursor()
    cursor.execute("SELECT players_json FROM frames WHERE players_json IS NOT NULL")
    l0: List[float] = []
    l1: List[float] = []
    errors = 0
    for (raw,) in cursor.fetchall():
        players, ok = parse_json_cell(raw)
        if not ok or not isinstance(players, list):
            errors += 1
            continue
        try:
            player_rows = cast(List[Any], players)
            x0: List[float] = [
                cast(Dict[str, float], p)["x"] for p in player_rows if _outfield(p, 0)
            ]
            x1: List[float] = [
                cast(Dict[str, float], p)["x"] for p in player_rows if _outfield(p, 1)
            ]
        except (KeyError, TypeError):
            errors += 1
            continue
        if len(x0) >= 2:
            l0.append(max(x0) - min(x0))
        if len(x1) >= 2:
            l1.append(max(x1) - min(x1))
    return {
        "team0_mean": float(np.mean(l0)) if l0 else 0.0,
        "team0_max": float(np.max(l0)) if l0 else 0.0,
        "team1_mean": float(np.mean(l1)) if l1 else 0.0,
        "team1_max": float(np.max(l1)) if l1 else 0.0,
        "n_parse_errors": errors,
    }


def illegal_center_balls(rows: List[Dict[str, Any]]) -> int:
    """Ball frames at exactly (52.5, 34.0)."""
    return sum(1 for r in rows if abs(r["x"] - 52.5) < 1e-6 and abs(r["y"] - 34.0) < 1e-6)


def homography_coverage(conn: sqlite3.Connection) -> float:
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM frames")
    total = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM frames WHERE homography_json IS NOT NULL")
    with_h = cursor.fetchone()[0]
    return round(100.0 * with_h / max(1, total), 1)


# ----------------------------------------------------------------------------
# insight_json: carrier lock and phantom passing
# ----------------------------------------------------------------------------
def _is_present(v: Any) -> bool:
    """True when a carrier/lane value carries information (0 is a valid track id)."""
    if v is None or v is False:
        return False
    if isinstance(v, str):
        return v.strip().lower() not in _NULL_STRINGS
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return math.isfinite(v) and v != -1
    if isinstance(v, (list, tuple, dict, set)):
        return bool(cast(object, v))
    return True


def _lookup(obj: Any, dotted: str) -> Tuple[bool, Any]:
    cur: Any = obj
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cast(Dict[str, Any], cur)[part]
        else:
            return False, None
    return True, cur


def _paths_containing(obj: Any, needle: str, max_depth: int = 2, prefix: str = "", depth: int = 0) -> List[str]:
    """Dotted key paths (depth <= max_depth) whose last key contains `needle`."""
    out: List[str] = []
    if not isinstance(obj, dict) or depth > max_depth:
        return out
    for k, v in cast(Dict[str, Any], obj).items():
        path = f"{prefix}{k}"
        if needle in str(k).lower():
            out.append(path)
        out.extend(_paths_containing(v, needle, max_depth, path + ".", depth + 1))
    return out


def _discover_key(insights: List[Any], needle: str, preferred: str, override: Optional[str]) -> Tuple[Optional[str], Dict[str, int]]:
    """Pick the path to read. Returns (path, {candidate_path: rows_where_it_exists})."""
    counts: Counter[str] = Counter()
    for ins in insights:
        for path in set(_paths_containing(ins, needle)):
            counts[path] += 1
    if override:
        return override, dict(counts)
    if not counts:
        return None, {}
    if preferred in counts:
        return preferred, dict(counts)
    # Most frequent, shallowest, then alphabetical (deterministic)
    best = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].count("."), kv[0]))[0][0]
    return best, dict(counts)


def insight_metrics(
    conn: sqlite3.Connection,
    ball_frame_idx: set[int],
    carrier_key: Optional[str] = None,
    lanes_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    carrier_lock_pct = frames with a carrier / frames with a ball (ball_json non-null), in %.
    phantom_passing_frames = frames with no carrier but passing lanes present.
    Both are None when the needed key cannot be found; see `carrier_lock_detail`.
    """
    cursor = conn.cursor()
    cursor.execute("SELECT frame_idx, insight_json FROM frames ORDER BY frame_idx")
    raw_rows = cursor.fetchall()

    n_null = n_parse_err = n_not_dict = 0
    parsed: List[Tuple[int, Dict[str, Any]]] = []
    top_keys: Counter[str] = Counter()
    for frame_idx, raw in raw_rows:
        if raw is None:
            n_null += 1
            continue
        obj, ok = parse_json_cell(raw)
        if not ok:
            n_parse_err += 1
            continue
        if not isinstance(obj, dict):
            n_not_dict += 1
            continue
        typed_obj = cast(Dict[str, Any], obj)
        parsed.append((int(frame_idx), typed_obj))
        top_keys.update(typed_obj.keys())

    insights = [o for _, o in parsed]
    c_path, c_candidates = _discover_key(insights, "carrier", "carrier", carrier_key)
    l_path, l_candidates = _discover_key(insights, "lane", "passing_lanes", lanes_key)

    detail: Dict[str, Any] = {
        "n_frames_total": len(raw_rows),
        "n_insight_null": n_null,
        "n_insight_parse_errors": n_parse_err,
        "n_insight_not_dict": n_not_dict,
        "n_insight_dict": len(parsed),
        "top_level_keys": dict(top_keys.most_common(40)),
        "carrier_key_used": c_path,
        "carrier_key_candidates": c_candidates,
        "lanes_key_used": l_path,
        "lanes_key_candidates": l_candidates,
    }

    carrier_pct: Optional[float] = None
    phantom: Optional[int] = None

    if c_path is not None:
        in_ball = with_carrier = 0
        carrier_by_frame: Dict[int, bool] = {}
        for fi, ins in parsed:
            found, val = _lookup(ins, c_path)
            carrier_by_frame[fi] = found and _is_present(val)
        for fi in ball_frame_idx:
            in_ball += 1
            if carrier_by_frame.get(fi, False):
                with_carrier += 1
        detail["carrier_numerator"] = with_carrier
        detail["carrier_denominator_ball_frames"] = in_ball
        if in_ball > 0 and parsed:
            carrier_pct = round(100.0 * with_carrier / in_ball, 1)

        if l_path is not None:
            phantom = 0
            for fi, ins in parsed:
                if carrier_by_frame.get(fi, False):
                    continue
                found, lanes = _lookup(ins, l_path)
                if found and _is_present(lanes):
                    phantom += 1

    problems: List[str] = []
    if not parsed:
        problems.append("no parsable insight_json rows")
    if c_path is None:
        problems.append("no key containing 'carrier' found in insight_json")
    if l_path is None:
        problems.append("no key containing 'lane' found in insight_json")
    if n_parse_err:
        problems.append(f"{n_parse_err} insight_json rows failed to parse")
    detail["problems"] = problems
    return {"carrier_lock_pct": carrier_pct, "phantom_passing_frames": phantom, "detail": detail}


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def build_baseline(db_path: Path, fps: float, img_w: int, img_h: int,
                   carrier_key: Optional[str], lanes_key: Optional[str]) -> Dict[str, Any]:
    conn = open_ro(db_path)
    try:
        ball_rows = _load_ball_rows(conn)
        img = ball_image_stats(ball_rows, img_w, img_h)
        speed = ball_speed_stats(ball_rows, fps)
        ins = insight_metrics(conn, {r["frame_idx"] for r in ball_rows}, carrier_key, lanes_key)

        return {
            "ball_sha1": sha1_of_concat_ball_json(conn),
            "ball_non_null_count": ball_non_null_count(conn),
            "ball_image_positions": img["positions"],
            "ball_image_frame_idx": img["frame_idx"],
            "ball_image_outside_count": img["n_outside_image"],
            "ball_image_no_homography_count": img["n_no_homography"],
            "per_team_outfield_count_mean": per_team_outfield_counts(conn),
            "team_length_mean_max": team_length_stats(conn),
            "carrier_lock_pct": ins["carrier_lock_pct"],
            "carrier_lock_detail": ins["detail"],
            "illegal_center_balls": illegal_center_balls(ball_rows),
            "phantom_passing_frames": ins["phantom_passing_frames"],
            "homography_coverage_pct": homography_coverage(conn),
            # Pixel quantity: ball image step between consecutive frames, bad-H frames excluded.
            # It is NOT the plan's displacement field d and is not used for V_ART_MAX.
            "displacement_field_p99_px": img["step_px"]["p99"],
            "ball_image_step_px": img["step_px"],
            "ball_speed_mps": speed,
            # m/s. Phase 0 keeps the plan floor; recalibrate in Phase 6.3 with calibrate_v_art_max().
            "V_ART_MAX_calibrated": V_ART_MAX_FLOOR_MPS,
            "V_ART_MAX_unit": "m/s",
            "V_ART_MAX_status": "floor_only_phase0_recalibrate_in_phase6.3_with_H_new",
        }
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Read-only baseline metrics for PLAN_BACKEND Phase 0.5")
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--out", type=Path, default=OUT_PATH)
    ap.add_argument("--fps", type=float, default=FPS)
    ap.add_argument("--img-w", type=int, default=IMG_W)
    ap.add_argument("--img-h", type=int, default=IMG_H)
    ap.add_argument("--carrier-key", default=None, help="dotted path inside insight_json, e.g. ball.carrier")
    ap.add_argument("--lanes-key", default=None, help="dotted path inside insight_json, e.g. passing_lanes")
    args = ap.parse_args()

    if not args.db.exists():
        print(f"ERROR: DB not found at {args.db}", file=sys.stderr)
        sys.exit(1)

    baseline = _sanitize(build_baseline(args.db, args.fps, args.img_w, args.img_h,
                                        args.carrier_key, args.lanes_key))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as f:
        json.dump(baseline, f, indent=2, allow_nan=False)

    summary = {k: v for k, v in baseline.items() if k not in ("ball_image_positions", "ball_image_frame_idx")}
    summary["ball_image_positions"] = f"<{len(baseline['ball_image_positions'])} points, see {args.out}>"
    print(f"Baseline written to {args.out}")
    print(json.dumps(summary, indent=2))

    problems = baseline["carrier_lock_detail"]["problems"]
    if problems:
        print("\nWARNING: carrier/passing metrics are not reliable:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        print("  Check carrier_lock_detail.top_level_keys / *_key_candidates in the output, "
              "then re-run with --carrier-key / --lanes-key if needed.", file=sys.stderr)


if __name__ == "__main__":
    main()