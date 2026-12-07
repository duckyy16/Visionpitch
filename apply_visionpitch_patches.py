#!/usr/bin/env python3
"""
VisionPitch Automated Patch Script
Creates `.bak` backups and applies deterministic patches to:
  - server.py
  - tactical_insight_engine.py
  - web/tactivision.js
  - web/styles.css
  - web/calibrate_players.html
Verifies all modified Python files with `py_compile`.
"""

import py_compile
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _read_norm(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _backup_and_write(path: Path, content: str) -> None:
    bak = path.with_suffix(path.suffix + ".bak")
    if not bak.exists():
        shutil.copy2(path, bak)
    path.write_text(content, encoding="utf-8", newline="\n")


def _replace_once(src: str, old: str, new: str, label: str) -> str:
    old_n = old.replace("\r\n", "\n")
    new_n = new.replace("\r\n", "\n")
    count = src.count(old_n)
    if count != 1:
        raise RuntimeError(f"[{label}] Expected exactly 1 match, found {count}.")
    return src.replace(old_n, new_n, 1)


def patch_server_py(path: Path) -> None:
    src = _read_norm(path)

    src = _replace_once(
        src,
        r'''"""
SOFASCORE-STYLE FASTAPI BACKEND CHO MAN UNITED TACTICAL AI STUDIO (Old Trafford 105x68m):
Cung cấp REST API tốc độ cao cho giao diện Web chuyên nghiệp phong cách Sofascore / Opta Analyst:
  - Phục vụ dữ liệu quỹ đạo 2D (105x68m), chỉ số 3 tuyến, Midfield Gap, 5 hành lang dọc và điểm số Sofascore Rating.
  - Hỗ trợ cắt clip siêu tốc từ video Full Hiệp/Trận (45-90 phút), quét góc máy rộng (Smart Rally Scanner).
  - Hiệu chuẩn Homography trực quan với Auto White-Line Keypoint Snap & xem trước lưới 3D chiếu ngược.
  - Kết xuất ảnh Tactical Freeze-Frame (K+ / Tifo) và chạy Pipeline YOLO11 (CUDA FP16) bất đồng bộ.

Chạy trực tiếp:
  python server.py
Mở trình duyệt tại:
  http://localhost:8000
"""''',
        r'''"""
VisionPitch FastAPI Backend (105x68m UEFA Pitch Analytics):
Serves synchronized broadcast video, SQLite tracking windows, deterministic tactical
insights (passing, pressing, spaces), and outfield-only KDE player heatmaps.

Run:
  python server.py
Open:
  http://127.0.0.1:8000
"""''',
        "server.py:docstring",
    )

    src = _replace_once(
        src,
        r'''TRACKING_DB_PATH = Path(os.environ.get("TRACKING_DB_PATH", str(OUT_DIR / "barca_100m_tracking.db")))
TRACKING_PROGRESS_PATH = Path(os.environ.get("TRACKING_PROGRESS_PATH", str(OUT_DIR / "barca_100m_tracking_progress.json")))''',
        r'''_DEFAULT_DEMO_DB = OUT_DIR / "bayern_psg_60s.db"
TRACKING_DB_PATH = Path(
    os.environ.get(
        "TRACKING_DB_PATH",
        str(_DEFAULT_DEMO_DB if _DEFAULT_DEMO_DB.exists() else (OUT_DIR / "barca_100m_tracking.db")),
    )
)
TRACKING_PROGRESS_PATH = Path(
    os.environ.get(
        "TRACKING_PROGRESS_PATH",
        str(OUT_DIR / f"{TRACKING_DB_PATH.stem}_progress.json"),
    )
)''',
        "server.py:default_db_path",
    )

    src = _replace_once(
        src,
        r'''_heatmap_json_cache = {"sig": None, "data": None}
_startup_audit_logged = False''',
        r'''_heatmap_json_cache = {"sig": None, "data": None}
_db_outfield_heatmap_cache = {"sig": None, "data": None}
_startup_audit_logged = False

_GK_REF_ROLE_TOKENS = frozenset({"gk", "goalkeeper", "goal-keeper", "referee", "ref", "official"})
_GK_REF_SLOT_TOKENS = frozenset({"GK", "REF", "GOALKEEPER", "REFEREE"})


def _is_barca_db(db_path: Path) -> bool:
    return "barca" in db_path.name.lower()


def _resolve_local_path(raw: str) -> Optional[Path]:
    s = (raw or "").strip()
    if not s:
        return None
    p = Path(s)
    if p.exists():
        return p
    rel = BASE_DIR / p
    if rel.exists():
        return rel
    in_data = DATA_DIR / p.name
    if in_data.exists():
        return in_data
    return None


def _read_db_meta(db_path: Path) -> Dict[str, str]:
    """Read key/value metadata from SQLite `meta` table if present."""
    if not _ensure_db_cache_fresh(db_path):
        return {}
    conn = _get_tracking_db_conn(db_path)
    meta: Dict[str, str] = {}
    try:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta';")
        if cur.fetchone() is None:
            return {}
        cur.execute("SELECT key, value FROM meta;")
        for k, v in cur.fetchall():
            if k is not None and v is not None:
                meta[str(k)] = str(v)
    except Exception:
        return {}
    finally:
        _release_tracking_db_conn(conn, db_path)
    return meta


def _resolve_active_video_path(db_path: Path) -> Optional[Path]:
    """
    Deterministic video resolution priority:
      1. DEMO_VIDEO_PATH environment variable (if set and exists)
      2. `video_path` in active SQLite DB `meta` table (if present and exists)
      3. `data/bayern_psg_demo_60s.mp4` when serving non-Barca DB (e.g., `outputs/bayern_psg_60s.db`)
      4. Barca video fallback ONLY when active DB filename explicitly contains `barca`
      5. Never silently fall back to Barca video on non-Barca DBs.
    """
    env_v = _resolve_local_path(os.environ.get("DEMO_VIDEO_PATH", ""))
    if env_v is not None:
        return env_v

    meta = _read_db_meta(db_path)
    meta_v = _resolve_local_path(meta.get("video_path", ""))
    if meta_v is not None:
        return meta_v

    if not _is_barca_db(db_path):
        demo_mp4 = DATA_DIR / "bayern_psg_demo_60s.mp4"
        if demo_mp4.exists():
            return demo_mp4
        for v in _list_available_videos():
            if "barca" not in v["rel_path"].lower():
                cand = DATA_DIR / v["rel_path"]
                if cand.exists():
                    return cand
        print(
            f"[VisionPitch][ERROR] No matching video found for DB '{db_path.name}'. "
            "Set DEMO_VIDEO_PATH=data/bayern_psg_demo_60s.mp4.",
            flush=True,
        )
        return None

    for cand_name in (
        "barca_vs_real_tactical_cam.webm",
        "barca_vs_real_tactical_cam.mp4",
        "barca_vs_real_tactical_cam_00m00s_25s.mp4",
    ):
        cand = DATA_DIR / cand_name
        if cand.exists():
            return cand
    return None


def _video_path_to_url(vpath: Optional[Path]) -> str:
    if vpath is None or not vpath.exists():
        return ""
    try:
        rel = str(vpath.resolve().relative_to(DATA_DIR.resolve())).replace("\\", "/")
        return f"/data/{rel}"
    except Exception:
        pass
    try:
        rel = str(vpath.resolve().relative_to(OUT_DIR.resolve())).replace("\\", "/")
        return f"/outputs/{rel}"
    except Exception:
        return f"/data/{vpath.name}"


def _resolve_active_fps(db_path: Path, video_path: Optional[Path]) -> Tuple[float, Dict]:
    vinfo: Dict = {}
    if video_path is not None and video_path.exists():
        try:
            vinfo = get_video_info(str(video_path)) or {}
            vfps = float(vinfo.get("fps", 0.0) or 0.0)
            if vfps > 1.0:
                return round(vfps, 4), vinfo
        except Exception:
            vinfo = {}
    meta = _read_db_meta(db_path)
    try:
        mfps = float(meta.get("fps", "0") or 0.0)
        if mfps > 1.0:
            return round(mfps, 4), vinfo
    except Exception:
        pass
    return (25.0 if _is_barca_db(db_path) else 30.0), vinfo


def _resolve_team_metadata(db_path: Path) -> Dict[str, Dict[str, str]]:
    """
    Resolve Team 0 and Team 1 names, codes, and hex colors from:
      1. Environment variables (TEAM0_NAME/CODE/COLOR, TEAM1_NAME/CODE/COLOR)
      2. SQLite `meta` table (team0_name/code/color, team1_name/code/color)
      3. Defaults: FC Bayern (FCB, #DC052D) vs PSG (PSG, #3B82F6)
    Supports SWAP_TEAMS=1 to invert team0/team1 mapping cleanly without DB rewrites.
    """
    meta = _read_db_meta(db_path)
    t0 = {
        "name": (os.environ.get("TEAM0_NAME") or meta.get("team0_name") or "FC Bayern").strip(),
        "short": (os.environ.get("TEAM0_CODE") or meta.get("team0_code") or "FCB").strip(),
        "color": (os.environ.get("TEAM0_COLOR") or meta.get("team0_color") or "#DC052D").strip(),
        "accent": "#FFFFFF",
    }
    t1 = {
        "name": (os.environ.get("TEAM1_NAME") or meta.get("team1_name") or "PSG").strip(),
        "short": (os.environ.get("TEAM1_CODE") or meta.get("team1_code") or "PSG").strip(),
        "color": (os.environ.get("TEAM1_COLOR") or meta.get("team1_color") or "#3B82F6").strip(),
        "accent": "#FFFFFF",
    }
    swap_flag = os.environ.get("SWAP_TEAMS", "0").strip().lower() in ("1", "true", "yes", "on")
    if swap_flag:
        t0, t1 = t1, t0
    return {"team0": t0, "team1": t1}


def _is_gk_or_ref_player(p: dict) -> bool:
    if not isinstance(p, dict):
        return True
    if bool(p.get("is_gk")) or bool(p.get("is_referee")):
        return True
    team_val = p.get("team", -1)
    if team_val not in (0, 1):
        return True
    for field in ("role", "cls"):
        val = str(p.get(field) or "").strip().lower()
        if val in _GK_REF_ROLE_TOKENS:
            return True
    for field in ("slot", "pos", "tactical_role"):
        val = str(p.get(field) or "").strip().upper()
        if val in _GK_REF_SLOT_TOKENS:
            return True
    return False


def _monotone_chain_hull(pts: np.ndarray) -> List[List[float]]:
    """Compute 2D convex hull polygon (list of [x, y]) using Andrew's monotone chain."""
    if len(pts) < 3:
        return []
    uniq = sorted({(round(float(p[0]), 2), round(float(p[1]), 2)) for p in pts})
    if len(uniq) < 3:
        return []

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in uniq:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(uniq):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return [[round(x, 2), round(y, 2)] for x, y in hull]


def _polygon_area_m2(hull: List[List[float]]) -> float:
    if len(hull) < 3:
        return 0.0
    area = 0.0
    n = len(hull)
    for i in range(n):
        x1, y1 = hull[i]
        x2, y2 = hull[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return round(abs(area) * 0.5, 1)


def _compute_kde_grid_52x34(xs: np.ndarray, ys: np.ndarray, sigma_bins: float = 2.0) -> List[List[float]]:
    """Deterministic Gaussian-smoothed 2D pitch KDE grid (34 rows x 52 cols, normalized [0..1])."""
    nx, ny = 52, 34
    grid = np.zeros((ny, nx), dtype=np.float64)
    if len(xs) == 0:
        return grid.tolist()
    ix = np.clip((xs / PITCH_LENGTH * nx).astype(int), 0, nx - 1)
    iy = np.clip((ys / PITCH_WIDTH * ny).astype(int), 0, ny - 1)
    np.add.at(grid, (iy, ix), 1.0)
    ksize = int(max(3, round(sigma_bins * 6)) | 1)
    blurred = cv2.GaussianBlur(grid, (ksize, ksize), sigmaX=sigma_bins, sigmaY=sigma_bins)
    vmax = float(blurred.max())
    if vmax > 1e-9:
        blurred = blurred / vmax
    return np.round(blurred, 4).tolist()


def _summarize_heatmap_samples(
    samples: List[Tuple[int, float, float, float]],
    fps: float,
    mode: str,
    flip_x: bool = False,
) -> dict:
    if len(samples) < 5:
        return {"has_data": False}
    samples_sorted = sorted(samples, key=lambda r: r[0])
    xs = np.array([r[1] for r in samples_sorted], dtype=np.float64)
    ys = np.array([r[2] for r in samples_sorted], dtype=np.float64)
    if mode == "norm" and flip_x:
        xs = PITCH_LENGTH - xs
        ys = PITCH_WIDTH - ys
    xs = np.clip(xs, 0.0, PITCH_LENGTH)
    ys = np.clip(ys, 0.0, PITCH_WIDTH)

    dist_m = 0.0
    speeds_kmh: List[float] = []
    dt_base = 1.0 / max(1.0, fps)
    for i in range(1, len(samples_sorted)):
        df_i = samples_sorted[i][0] - samples_sorted[i - 1][0]
        if 1 <= df_i <= 10:
            step = math.hypot(
                samples_sorted[i][1] - samples_sorted[i - 1][1],
                samples_sorted[i][2] - samples_sorted[i - 1][2],
            )
            dt = df_i * dt_base
            spd = (step / dt) * 3.6
            if spd <= 38.5:
                dist_m += step
                speeds_kmh.append(spd)

    avg_speed = round(float(np.mean(speeds_kmh)), 1) if speeds_kmh else 0.0
    top_speed = round(float(np.percentile(speeds_kmh, 98)), 1) if speeds_kmh else 0.0

    hull = _monotone_chain_hull(np.column_stack([xs, ys]))
    area_m2 = _polygon_area_m2(hull)
    grid = _compute_kde_grid_52x34(xs, ys, sigma_bins=2.0)

    ch_edges = [0.0, 13.84, 24.84, 43.16, 54.16, 68.001]
    n_tot = float(len(ys))
    channels = []
    for c_idx in range(5):
        lo_y, hi_y = ch_edges[c_idx], ch_edges[c_idx + 1]
        cnt = int(np.sum((ys >= lo_y) & (ys < hi_y)))
        channels.append(round((cnt / n_tot) * 100.0, 1))

    return {
        "has_data": True,
        "heatmap": grid,
        "hull": hull,
        "area_m2": area_m2,
        "avg_x": round(float(np.mean(xs)), 2),
        "avg_y": round(float(np.mean(ys)), 2),
        "channels": channels,
        "tracked_dist_m": round(dist_m, 1),
        "avg_speed_kmh": avg_speed,
        "top_speed_kmh": top_speed,
        "sample_frames": int(len(samples_sorted)),
    }


def _build_db_outfield_heatmaps(db_path: Path) -> dict:
    """
    Compute outfield-only KDE heatmaps directly from active SQLite tracking DB.
    Strictly excludes ALL goalkeepers and referees (explicit flags + isolated deep-box GK filter).
    Cached per `(db_path, mtime, size, swap_teams)`.
    """
    sig = _get_db_file_sig(db_path)
    swap_env = os.environ.get("SWAP_TEAMS", "0").strip().lower()
    cache_key = (str(db_path), sig, swap_env)
    with _cache_lock:
        if _db_outfield_heatmap_cache["sig"] == cache_key and _db_outfield_heatmap_cache["data"] is not None:
            return _db_outfield_heatmap_cache["data"]

    teams_meta = _resolve_team_metadata(db_path)
    fps_val, _ = _resolve_active_fps(db_path, _resolve_active_video_path(db_path))

    if not _ensure_db_cache_fresh(db_path):
        return {"teams": teams_meta, "roster": [], "players": {}, "excluded_gk_tracks": 0, "source": db_path.name}

    conn = _get_tracking_db_conn(db_path)
    tracks: Dict[str, dict] = {}
    gk_flag_counts: Dict[str, int] = {}
    total_seen_counts: Dict[str, int] = {}
    team_samples: Dict[int, Dict[str, List[Tuple[int, float, float, float]]]] = {
        0: {"full": [], "h1": [], "h2": []},
        1: {"full": [], "h1": [], "h2": []},
    }
    team_x_sum = {0: 0.0, 1: 0.0}
    team_x_cnt = {0: 0, 1: 0}

    try:
        cols = _get_frames_table_columns(conn, str(db_path))
        clock_expr = "clock_json" if "clock_json" in cols else "NULL"
        cur = conn.cursor()
        cur.execute(f"SELECT frame_idx, players_json, {clock_expr} FROM frames ORDER BY frame_idx ASC;")

        for f_idx, pj_str, cj_str in cur.fetchall():
            if not pj_str:
                continue
            try:
                p_list = json.loads(pj_str)
            except Exception:
                continue
            if not isinstance(p_list, list):
                continue

            half_key = "h1"
            if cj_str:
                try:
                    c_obj = json.loads(cj_str)
                    if isinstance(c_obj, dict):
                        if bool(c_obj.get("is_replay_cut")):
                            continue
                        h_raw = str(c_obj.get("half", "H1")).upper()
                        if h_raw in ("2", "H2", "2H"):
                            half_key = "h2"
                except Exception:
                    pass

            per_team_pts: Dict[int, List[Tuple[str, dict, float, float]]] = {0: [], 1: []}
            for p in p_list:
                if not isinstance(p, dict):
                    continue
                t_val = p.get("team", -1)
                if t_val not in (0, 1):
                    continue
                raw_j = p.get("jersey")
                raw_id = p.get("id")
                if isinstance(raw_j, (int, float)) and int(raw_j) > 0:
                    pkey = f"t{t_val}_j{int(raw_j)}"
                elif raw_id is not None:
                    pkey = f"t{t_val}_id{int(raw_id)}"
                else:
                    continue

                total_seen_counts[pkey] = total_seen_counts.get(pkey, 0) + 1
                if _is_gk_or_ref_player(p):
                    gk_flag_counts[pkey] = gk_flag_counts.get(pkey, 0) + 1
                    continue

                px = p.get("x")
                py = p.get("y")
                if px is None or py is None:
                    continue
                try:
                    fx = float(px)
                    fy = float(py)
                except Exception:
                    continue
                if not (math.isfinite(fx) and math.isfinite(fy)):
                    continue
                per_team_pts[t_val].append((pkey, p, fx, fy))

            for t_val in (0, 1):
                pts = per_team_pts[t_val]
                if not pts:
                    continue
                xs_only = sorted(item[2] for item in pts)
                for pkey, p, fx, fy in pts:
                    is_isolated_gk = False
                    if 13.84 <= fy <= 54.16 and len(xs_only) >= 3:
                        if fx <= 12.0 and (xs_only[1] - fx) >= 6.0:
                            is_isolated_gk = True
                        elif fx >= (PITCH_LENGTH - 12.0) and (fx - xs_only[-2]) >= 6.0:
                            is_isolated_gk = True
                    if is_isolated_gk:
                        gk_flag_counts[pkey] = gk_flag_counts.get(pkey, 0) + 1
                        continue

                    raw_j = p.get("jersey")
                    raw_id = p.get("id")
                    disp_num = int(raw_j) if (isinstance(raw_j, (int, float)) and int(raw_j) > 0) else int(raw_id or 0)
                    t_meta = teams_meta["team0"] if t_val == 0 else teams_meta["team1"]
                    raw_name = str(p.get("player_name") or "").strip()
                    if not raw_name or raw_name.lower().startswith("barca") or raw_name.lower().startswith("real"):
                        raw_name = f"{t_meta['short']} Outfield #{disp_num}"

                    entry = tracks.get(pkey)
                    if entry is None:
                        entry = {
                            "key": pkey,
                            "team": t_val,
                            "team_name": t_meta["name"],
                            "team_code": t_meta["short"],
                            "team_color": t_meta["color"],
                            "number": disp_num,
                            "jersey": disp_num,
                            "name": raw_name,
                            "role": "OUTFIELD",
                            "is_gk": False,
                            "samples_full": [],
                            "samples_h1": [],
                            "samples_h2": [],
                        }
                        tracks[pkey] = entry

                    spd = float(p.get("speed") or 0.0)
                    sample = (int(f_idx), fx, fy, spd)
                    entry["samples_full"].append(sample)
                    entry[f"samples_{half_key}"].append(sample)
                    team_x_sum[t_val] += fx
                    team_x_cnt[t_val] += 1
    finally:
        _release_tracking_db_conn(conn, db_path)

    excluded_gk = 0
    valid_tracks: List[dict] = []
    for pkey, entry in tracks.items():
        seen = max(1, total_seen_counts.get(pkey, len(entry["samples_full"])))
        gk_hits = gk_flag_counts.get(pkey, 0)
        if gk_hits > 0 and (gk_hits / seen) >= 0.25:
            excluded_gk += 1
            continue
        if len(entry["samples_full"]) < 15:
            continue
        mean_x = float(np.mean([s[1] for s in entry["samples_full"]]))
        mean_y = float(np.mean([s[2] for s in entry["samples_full"]]))
        if (mean_x <= 10.5 or mean_x >= (PITCH_LENGTH - 10.5)) and (18.0 <= mean_y <= 50.0):
            excluded_gk += 1
            continue
        valid_tracks.append(entry)

    team0_mean_x = (team_x_sum[0] / max(1, team_x_cnt[0])) if team_x_cnt[0] else 40.0
    team1_mean_x = (team_x_sum[1] / max(1, team_x_cnt[1])) if team_x_cnt[1] else 65.0
    flip_team = {0: team0_mean_x > team1_mean_x, 1: team1_mean_x > team0_mean_x}

    selected: List[dict] = []
    team_track_groups: Dict[int, List[dict]] = {0: [], 1: []}
    for t_val in (0, 1):
        t_list = [e for e in valid_tracks if e["team"] == t_val]
        t_list.sort(key=lambda e: len(e["samples_full"]), reverse=True)
        team_track_groups[t_val] = t_list
        for e in t_list:
            team_samples[t_val]["full"].extend(e["samples_full"])
            team_samples[t_val]["h1"].extend(e["samples_h1"])
            team_samples[t_val]["h2"].extend(e["samples_h2"])
        for e in t_list[:10]:
            ax = float(np.mean([s[1] for s in e["samples_full"]]))
            ay = float(np.mean([s[2] for s in e["samples_full"]]))
            norm_ax = (PITCH_LENGTH - ax) if flip_team[t_val] else ax
            if norm_ax < 38.0:
                zone_role = "DEF"
            elif norm_ax > 68.0:
                zone_role = "FWD"
            else:
                zone_role = "MID"
            if ay < 16.0 or ay > 52.0:
                zone_role = "WING" if zone_role != "DEF" else "FB"
            e["role"] = zone_role
            selected.append(e)

    def _summarize_team_outfield(t_val_i: int, p_name: str, m_name: str) -> dict:
        base = _summarize_heatmap_samples(team_samples[t_val_i][p_name], fps_val, m_name, flip_team[t_val_i])
        if not base.get("has_data"):
            return base
        dt_base = 1.0 / max(1.0, fps_val)
        dist_sum = 0.0
        all_spds: List[float] = []
        s_key = f"samples_{p_name}"
        for tr in team_track_groups[t_val_i]:
            pts_s = sorted(tr.get(s_key) or [], key=lambda r: r[0])
            for idx_k in range(1, len(pts_s)):
                df_i = pts_s[idx_k][0] - pts_s[idx_k - 1][0]
                if 1 <= df_i <= 10:
                    step = math.hypot(pts_s[idx_k][1] - pts_s[idx_k - 1][1], pts_s[idx_k][2] - pts_s[idx_k - 1][2])
                    spd = (step / (df_i * dt_base)) * 3.6
                    if spd <= 38.5:
                        dist_sum += step
                        all_spds.append(spd)
        base["tracked_dist_m"] = round(dist_sum, 1)
        base["avg_speed_kmh"] = round(float(np.mean(all_spds)), 1) if all_spds else 0.0
        base["top_speed_kmh"] = round(float(np.percentile(all_spds, 98)), 1) if all_spds else 0.0
        return base

    roster: List[dict] = []
    players_payload: Dict[str, dict] = {}

    for t_val in (0, 1):
        t_meta = teams_meta["team0"] if t_val == 0 else teams_meta["team1"]
        t_key = f"team_{t_val}"
        t_entry_meta = {
            "key": t_key,
            "number": t_meta["short"],
            "jersey": t_meta["short"],
            "name": f"{t_meta['name']} (Outfield)",
            "role": "TEAM",
            "team": t_val,
            "team_name": t_meta["name"],
            "team_code": t_meta["short"],
            "team_color": t_meta["color"],
            "is_gk": False,
            "is_team": True,
            "sample_frames": len(team_samples[t_val]["full"]),
        }
        roster.append(t_entry_meta)
        players_payload[t_key] = {
            "meta": t_entry_meta,
            "periods": {
                p_name: {
                    m_name: _summarize_team_outfield(t_val, p_name, m_name)
                    for m_name in ("norm", "raw")
                }
                for p_name in ("full", "h1", "h2")
            },
        }

    for e in selected:
        p_meta = {
            "key": e["key"],
            "number": e["number"],
            "jersey": e["jersey"],
            "name": e["name"],
            "role": e["role"],
            "team": e["team"],
            "team_name": e["team_name"],
            "team_code": e["team_code"],
            "team_color": e["team_color"],
            "is_gk": False,
            "is_team": False,
            "sample_frames": len(e["samples_full"]),
        }
        roster.append(p_meta)
        players_payload[e["key"]] = {
            "meta": p_meta,
            "periods": {
                p_name: {
                    m_name: _summarize_heatmap_samples(e[f"samples_{p_name}"], fps_val, m_name, flip_team[e["team"]])
                    for m_name in ("norm", "raw")
                }
                for p_name in ("full", "h1", "h2")
            },
        }

    result = {
        "teams": teams_meta,
        "roster": roster,
        "players": players_payload,
        "excluded_gk_tracks": excluded_gk,
        "source": db_path.name,
    }
    with _cache_lock:
        _db_outfield_heatmap_cache["sig"] = cache_key
        _db_outfield_heatmap_cache["data"] = result
    return result''',
        "server.py:helpers_and_outfield_heatmap_engine",
    )

    src = _replace_once(
        src,
        r'    print("  VISIONPITCH — TACTIVISION INSIGHT EDITION | STARTUP MODEL AUDIT", flush=True)',
        r'    print("  VisionPitch | STARTUP MODEL AUDIT", flush=True)',
        "server.py:startup_banner",
    )
    src = _replace_once(
        src,
        r'app = FastAPI(title="VisionPitch — TactiVision Insight Edition API", version="2.1")',
        r'app = FastAPI(title="VisionPitch API", version="2.2")',
        "server.py:fastapi_title",
    )
    src = _replace_once(
        src,
        r'''# ------------------------------------------------------------------ TRẠNG THÁI STUDIO TRONG BỘ NHỚ
STATE_LOCK = threading.RLock()
STATE = {
    "video_path": None,
    "match_period": "full_90m",
    "mu_defends": "left",
    "kit_mode": "barca_home_blaugrana",
    "mu_formation": "4-3-3 (Hansi Flick)",''',
        r'''# ------------------------------------------------------------------ IN-MEMORY STUDIO STATE
STATE_LOCK = threading.RLock()
STATE = {
    "video_path": None,
    "match_period": "full_match",
    "mu_defends": "left",
    "kit_mode": "auto",
    "mu_formation": "4-2-3-1",''',
        "server.py:state_init",
    )
    src = _replace_once(
        src,
        r'''    "rallies_catalog": [],
    "timeline_1hz": [],
    "fps": 25.0,
    "n_frames": 0,''',
        r'''    "rallies_catalog": [],
    "timeline_1hz": [],
    "fps": 30.0,
    "n_frames": 0,''',
        "server.py:state_default_fps",
    )
    src = _replace_once(
        src,
        r'''    "job": {
        "running": False,
        "progress": 0.0,
        "message": "Sẵn sàng",
        "error": None,
    },''',
        r'''    "job": {
        "running": False,
        "progress": 0.0,
        "message": "Ready",
        "error": None,
    },''',
        "server.py:state_job_ready",
    )

    src = _replace_once(
        src,
        r'''    tactivision_payload = {
        "teams": {
            "opp": {"name": os.environ.get("TEAM1_NAME", "Real Madrid"), "short": os.environ.get("TEAM1_CODE", "RMA"), "color": os.environ.get("TEAM1_COLOR", "#004170"), "accent": "#ffffff"},
            "mu": {"name": os.environ.get("TEAM0_NAME", "FC Barcelona"), "short": os.environ.get("TEAM0_CODE", "FCB"), "color": os.environ.get("TEAM0_COLOR", "#dc052d"), "accent": "#ffffff"},
        },
        "events": events,
        "ppda": ppda_data,
    }''',
        r'''    db_path_curr = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    _tmeta = _resolve_team_metadata(db_path_curr)
    tactivision_payload = {
        "teams": {
            "team0": _tmeta["team0"],
            "team1": _tmeta["team1"],
            "mu": _tmeta["team0"],
            "opp": _tmeta["team1"],
        },
        "events": events,
        "ppda": ppda_data,
    }''',
        "server.py:tactivision_payload_teams",
    )

    src = _replace_once(
        src,
        r'''    if period_mode == "full_match":
        full_match_path = Path(os.environ["DEMO_VIDEO_PATH"]) if os.environ.get("DEMO_VIDEO_PATH") and Path(os.environ["DEMO_VIDEO_PATH"]).exists() else (DATA_DIR / "barca_vs_real_tactical_cam.webm")
        if not full_match_path.exists():
            for cand_name in ("barca_vs_real_tactical_cam.mp4", "barca_vs_real_tactical_cam_00m00s_25s.mp4"):
                if (DATA_DIR / cand_name).exists():
                    full_match_path = DATA_DIR / cand_name
                    break
            else:
                avail = _list_available_videos()
                if avail:
                    full_match_path = DATA_DIR / avail[0]["rel_path"]

        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        tracked_json_p = OUT_DIR / "barca_full_match_opening_tracked.json"''',
        r'''    if period_mode == "full_match":
        db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        full_match_path = _resolve_active_video_path(db_path)
        tracked_json_p = (OUT_DIR / "barca_full_match_opening_tracked.json") if _is_barca_db(db_path) else (OUT_DIR / "__non_barca_disabled__.json")''',
        "server.py:full_match_video_lock",
    )

    src = _replace_once(
        src,
        r'''        # Dynamic match frame count from SQLite (never hardcoded 150110)
        vid_frames_fallback = 0
        real_fps = 25.0
        if full_match_path.exists():
            try:
                _vinfo_fm = get_video_info(str(full_match_path)); vid_frames_fallback = int(_vinfo_fm.get("n_frames", 0)); real_fps = float(_vinfo_fm.get("fps", 25.0) or 25.0)
            except Exception:
                vid_frames_fallback = 0
        dynamic_n_frames = _get_dynamic_total_frames(
            db_path,
            fallback=max(vid_frames_fallback, len(frames_prebuilt)),
        )
        timeline_1hz_rows = _load_timeline_1hz_from_db(db_path, fps=real_fps)''',
        r'''        # Dynamic FPS & frame count from active video + SQLite DB (never hardcoded 25.0 or 150110)
        real_fps, _vinfo_fm = _resolve_active_fps(db_path, full_match_path)
        vid_frames_fallback = int(_vinfo_fm.get("n_frames", 0) or 0)
        dynamic_n_frames = _get_dynamic_total_frames(
            db_path,
            fallback=max(vid_frames_fallback, len(frames_prebuilt)),
        )
        timeline_1hz_rows = _load_timeline_1hz_from_db(db_path, fps=real_fps)''',
        "server.py:full_match_dynamic_fps",
    )

    src = _replace_once(
        src,
        r'''        p_names = {}
        for b in BARCA_SQUAD_11:
            p_names[b["tid"]] = {
                "label": f"#{b['jersey']} {b['short']}",
                "short": f"#{b['jersey']} {b['short']}",
                "full_name": b["name"],
                "number": str(b["jersey"]),
                "slot": b["slot"],
            }
        for rm in REAL_MADRID_SQUAD_11:
            p_names[rm["tid"]] = {
                "label": f"#{rm['jersey']} {rm['short']}",
                "short": f"#{rm['jersey']} {rm['short']}",
                "full_name": rm["name"],
                "number": str(rm["jersey"]),
                "slot": rm["slot"],
            }

        tacti_payload, ball_df = _build_tactivision_analytics(
            df_full,
            frame_clock_map=frame_clock_map,
            player_names=p_names,
            fps=25.0,
        )
        defends = {0: "left", 1: "right"}
        df_metrics_sub = df_full[df_full["frame_idx"] % 3 == 0] if not df_full.empty else df_full
        mdf = compute_team_metrics(df_metrics_sub, defends, fps=25.0)
        ch_df = compute_five_channel_stats(df_full, team=0)
        pxt = compute_mu_passing_and_xt_analytics(
            df_full,
            player_names=p_names,
            mu_defends="left",
            normalize_left_to_right=True,
        )

        try:
            rel_fm = str(full_match_path.relative_to(DATA_DIR)).replace("\\", "/")
            rendered_url = f"/data/{rel_fm}"
        except Exception:
            rendered_url = "/data/barca_vs_real_tactical_cam.webm"

        with STATE_LOCK:
            STATE["video_path"] = str(full_match_path)
            STATE["rendered_video_url"] = rendered_url''',
        r'''        p_names = {}
        if _is_barca_db(db_path):
            for b in BARCA_SQUAD_11:
                p_names[b["tid"]] = {
                    "label": f"#{b['jersey']} {b['short']}",
                    "short": f"#{b['jersey']} {b['short']}",
                    "full_name": b["name"],
                    "number": str(b["jersey"]),
                    "slot": b["slot"],
                }
            for rm in REAL_MADRID_SQUAD_11:
                p_names[rm["tid"]] = {
                    "label": f"#{rm['jersey']} {rm['short']}",
                    "short": f"#{rm['jersey']} {rm['short']}",
                    "full_name": rm["name"],
                    "number": str(rm["jersey"]),
                    "slot": rm["slot"],
                }

        tacti_payload, ball_df = _build_tactivision_analytics(
            df_full,
            frame_clock_map=frame_clock_map,
            player_names=p_names,
            fps=real_fps,
        )
        defends = {0: "left", 1: "right"}
        df_metrics_sub = df_full[df_full["frame_idx"] % 3 == 0] if not df_full.empty else df_full
        mdf = compute_team_metrics(df_metrics_sub, defends, fps=real_fps)
        ch_df = compute_five_channel_stats(df_full, team=0)
        pxt = compute_mu_passing_and_xt_analytics(
            df_full,
            player_names=p_names,
            mu_defends="left",
            normalize_left_to_right=True,
        )

        rendered_url = _video_path_to_url(full_match_path)

        with STATE_LOCK:
            STATE["video_path"] = str(full_match_path) if full_match_path else None
            STATE["rendered_video_url"] = rendered_url''',
        "server.py:full_match_fps_and_url",
    )

    src = _replace_once(
        src,
        r'''def _load_initial_state() -> None:
    STATE["mu_defends"] = "left"
    STATE["mu_formation"] = "4-3-3 (Hansi Flick)"
    vids = _list_available_videos()
    env_v = os.environ.get("DEMO_VIDEO_PATH", "").strip()
    default_main = Path(env_v) if (env_v and Path(env_v).exists()) else (DATA_DIR / "barca_vs_real_tactical_cam.webm")
    if default_main.exists():
        STATE["video_path"] = str(default_main)
        STATE["rendered_video_url"] = ("/data/" + str(default_main.resolve().relative_to(DATA_DIR.resolve())).replace("\\", "/")) if DATA_DIR.resolve() in default_main.resolve().parents else ("/data/" + default_main.name)
    elif vids:
        main_vids = [v for v in vids if not v["rel_path"].startswith("clips/")]
        chosen = main_vids[0] if main_vids else vids[0]
        STATE["video_path"] = str(DATA_DIR / chosen["rel_path"])
        STATE["rendered_video_url"] = f"/data/{chosen['rel_path']}"''',
        r'''def _load_initial_state() -> None:
    STATE["mu_defends"] = "left"
    STATE["mu_formation"] = "4-2-3-1"
    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    default_main = _resolve_active_video_path(db_path)
    if default_main is not None and default_main.exists():
        STATE["video_path"] = str(default_main)
        STATE["rendered_video_url"] = _video_path_to_url(default_main)
        init_fps, _ = _resolve_active_fps(db_path, default_main)
        STATE["fps"] = init_fps''',
        "server.py:load_initial_state",
    )

    src = _replace_once(
        src,
        r'''    active_vinfo = get_video_info(video_path) if video_path else {}
    payload = {
        "device": {"name": dev_str.upper(), "fp16": is_half},
        "pitch": {
            "length_m": PITCH_LENGTH,
            "width_m": PITCH_WIDTH,
            "landmarks": PITCH_LANDMARKS_2D,
            "channels_y": FIVE_VERTICAL_CHANNELS_Y,
            "channel_names": FIVE_CHANNEL_NAMES,
        },
        "config": {
            "video_path": video_path,
            "video_name": Path(video_path).name if video_path else "",
            "video_info": active_vinfo,
            "match_period": match_period,
            "mu_defends": mu_defends,
            "kit_mode": kit_mode,
            "mu_formation": mu_formation,
            "calibration_landmarks": calib_lms,
        },
        "rallies_catalog": rallies_catalog,
        "seamless_clips": SEAMLESS_CLIPS_CATALOG,
        "passing_xt": pxt,
        "tactivision": tactivision_ref,
        "available_videos": _list_available_videos(),
        "squad_options": get_squad_dropdown_options(),
        "formations": list(roster.get("formations", {}).keys()),
        "match_info": roster.get("match_info", {}),
        "teams_info": roster.get("teams", {}),
        "n_frames": n_frames_state,
        "fps": fps,
        "scene_cut_frames": scene_cut_frames,
        "rendered_video_url": rendered_video_url,
        "summary": summary_stats,
        "channels": channels,
        "player_cards": player_cards,
        "timeline": timeline,
        "frames": frames_dict,
        "job": job_snap,
    }''',
        r'''    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    active_vinfo = get_video_info(video_path) if (video_path and Path(video_path).exists()) else {}
    active_teams = _resolve_team_metadata(db_path)
    is_barca = _is_barca_db(db_path)
    if isinstance(tactivision_ref, dict):
        tactivision_ref = dict(tactivision_ref)
        tactivision_ref["teams"] = {
            "team0": active_teams["team0"],
            "team1": active_teams["team1"],
            "mu": active_teams["team0"],
            "opp": active_teams["team1"],
        }
    match_info_out = (
        roster.get("match_info", {})
        if is_barca
        else {
            "title": f"{active_teams['team0']['name']} vs {active_teams['team1']['name']}",
            "home_team": active_teams["team0"]["name"],
            "away_team": active_teams["team1"]["name"],
            "db_name": db_path.name,
            "fps": fps,
        }
    )
    payload = {
        "brand": "VisionPitch",
        "device": {"name": dev_str.upper(), "fp16": is_half},
        "pitch": {
            "length_m": PITCH_LENGTH,
            "width_m": PITCH_WIDTH,
            "landmarks": PITCH_LANDMARKS_2D,
            "channels_y": FIVE_VERTICAL_CHANNELS_Y,
            "channel_names": FIVE_CHANNEL_NAMES,
        },
        "teams": active_teams,
        "config": {
            "video_path": video_path,
            "video_name": Path(video_path).name if video_path else "",
            "video_width": int(active_vinfo.get("width", 1920) or 1920),
            "video_height": int(active_vinfo.get("height", 1080) or 1080),
            "video_info": active_vinfo,
            "db_path": str(db_path),
            "match_period": match_period,
            "mu_defends": mu_defends,
            "kit_mode": kit_mode,
            "mu_formation": mu_formation,
            "calibration_landmarks": calib_lms,
        },
        "rallies_catalog": rallies_catalog if is_barca else [],
        "seamless_clips": SEAMLESS_CLIPS_CATALOG if is_barca else [],
        "passing_xt": pxt,
        "tactivision": tactivision_ref,
        "available_videos": _list_available_videos(),
        "squad_options": get_squad_dropdown_options() if is_barca else [],
        "formations": list(roster.get("formations", {}).keys()) if is_barca else ["4-2-3-1", "4-3-3", "4-4-2"],
        "match_info": match_info_out,
        "teams_info": active_teams,
        "n_frames": n_frames_state,
        "fps": fps,
        "scene_cut_frames": scene_cut_frames,
        "rendered_video_url": rendered_video_url,
        "summary": summary_stats,
        "channels": channels,
        "player_cards": player_cards,
        "timeline": timeline,
        "frames": frames_dict,
        "job": job_snap,
    }''',
        "server.py:api_state_payload",
    )

    src = _replace_once(
        src,
        r'''    if not vpath or not Path(vpath).exists():
        fallback_v = DATA_DIR / "barca_vs_real_tactical_cam.webm"
        if fallback_v.exists():
            vpath = str(fallback_v)
            with STATE_LOCK:
                STATE["video_path"] = vpath
        else:
            raise HTTPException(400, "Không tìm thấy video nguồn.")''',
        r'''    if not vpath or not Path(vpath).exists():
        db_curr = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
        fallback_v = _resolve_active_video_path(db_curr)
        if fallback_v is not None and fallback_v.exists():
            vpath = str(fallback_v)
            with STATE_LOCK:
                STATE["video_path"] = vpath
        else:
            raise HTTPException(400, "Source video not found.")''',
        "server.py:freeze_frame_fallback",
    )

    src = _replace_once(
        src,
        r'''    df: pd.DataFrame = STATE["df"]
    p_names = STATE["player_names"]
    if df.empty:
        raise HTTPException(400, "Chưa có dữ liệu quỹ đạo.")
    sub = df[(df["frame_idx"] >= lo) & (df["frame_idx"] <= hi)]
    if target.startswith("id_"):
        tid = int(target.split("_")[1])
        sub = sub[sub["track_id"] == tid]
        title = f"HEATMAP: {p_names.get(tid, {}).get('label', f'ID {tid}')} (105x68m)"
    elif target == "team_1":
        sub = sub[(sub["team"] == 1) & (sub["role"] == "player")]
        title = "HEATMAP: OPPONENT TEAM (105x68m)"
    else:
        sub = sub[(sub["team"] == 0) & (sub["role"] == "player")]
        title = "HEATMAP: MANCHESTER UNITED (105x68m)"''',
        r'''    df: pd.DataFrame = STATE["df"]
    p_names = STATE["player_names"]
    if df.empty:
        raise HTTPException(400, "No tracking data available.")
    db_curr = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    tmeta = _resolve_team_metadata(db_curr)
    sub = df[(df["frame_idx"] >= lo) & (df["frame_idx"] <= hi)]
    if "role" in sub.columns:
        sub = sub[~sub["role"].astype(str).str.lower().isin(_GK_REF_ROLE_TOKENS)]
    if "is_gk" in sub.columns:
        sub = sub[~sub["is_gk"].astype(bool)]
    if "is_referee" in sub.columns:
        sub = sub[~sub["is_referee"].astype(bool)]
    sub = sub[sub["team"].isin([0, 1])]
    if target.startswith("id_"):
        tid = int(target.split("_")[1])
        sub = sub[sub["track_id"] == tid]
        title = f"HEATMAP: {p_names.get(tid, {}).get('label', f'OUTFIELD #{tid}')} (105x68m)"
    elif target == "team_1":
        sub = sub[sub["team"] == 1]
        title = f"HEATMAP: {tmeta['team1']['name'].upper()} OUTFIELD (105x68m)"
    else:
        sub = sub[sub["team"] == 0]
        title = f"HEATMAP: {tmeta['team0']['name'].upper()} OUTFIELD (105x68m)"''',
        "server.py:api_heatmap_image_outfield_only",
    )

    src = _replace_once(
        src,
        r'''STATE["job_90m"] = {
    "running": False,
    "progress": 0.0,
    "message": "Sẵn sàng",
    "error": None,
}''',
        r'''STATE["job_90m"] = {
    "running": False,
    "progress": 0.0,
    "message": "Ready",
    "error": None,
}''',
        "server.py:job_90m_ready",
    )

    src = _replace_once(
        src,
        r'''            for p_obj in (payload.get("players") or {}).values():
                for r_item in p_obj.get("rallies", []):
                    if not r_item.get("calib_img_url"):
                        r_item["calib_img_url"] = r_item.get("rally_calib_img_url") or fallback_url
            return JSONResponse({"ok": True, "ready": True, "job": job_snap, "data": payload})''',
        r'''            filtered_players = {}
            for p_k, p_obj in (payload.get("players") or {}).items():
                if _is_gk_or_ref_player({"team": 0, "role": p_obj.get("role"), "slot": p_obj.get("slot"), "is_gk": p_obj.get("is_gk")}):
                    continue
                for r_item in p_obj.get("rallies", []):
                    if not r_item.get("calib_img_url"):
                        r_item["calib_img_url"] = r_item.get("rally_calib_img_url") or fallback_url
                filtered_players[p_k] = p_obj
            payload_out = dict(payload)
            payload_out["players"] = filtered_players
            return JSONResponse({"ok": True, "ready": True, "job": job_snap, "data": payload_out})''',
        "server.py:api_mu_90m_strip_gk",
    )

    src = _replace_once(
        src,
        r'''@app.get("/api/player-heatmap/{jersey}")
def api_get_player_heatmap(
    jersey: int,
    period: str = Query("full"),
    mode: str = Query("norm"),
):
    """
    Individual per-player KDE heatmap & spatial analytics API backed by `barca_heatmap_engine.py`
    (`outputs/barca_90m_rallies_heatmap.json`). Always returns HTTP 200 with `has_data: false`
    cleanly when a substitute did not play in the requested half or data is not yet generated.
    """
    period_clean = period.strip().lower()
    if period_clean not in ("full", "h1", "h2"):
        period_clean = "full"
    mode_clean = mode.strip().lower()
    if mode_clean not in ("norm", "raw"):
        mode_clean = "norm"

    data = _load_cached_90m_heatmap_json()
    p_obj = ((data or {}).get("players") or {}).get(str(jersey)) if isinstance(data, dict) else None

    # Safe fallback metadata from ROSTER_JSON_PATH if JSON not yet built or jersey absent
    if p_obj is None:
        roster_player = None
        try:
            for item in get_all_mu_match_players():
                if int(item.get("jersey", item.get("number", -1))) == int(jersey):
                    roster_player = item
                    break
        except Exception:
            roster_player = None

        return JSONResponse({
            "ok": True,
            "jersey": int(jersey),
            "period": period_clean,
            "mode": mode_clean,
            "has_data": False,
            "player": roster_player,
            "heatmap": None,
            "hull": [],
            "area_m2": 0.0,
            "avg_x": None,
            "avg_y": None,
            "channels": [],
            "thirds": None,
            "running_vector": None,
            "closest_teammates": [],
            "tracked_dist_m": 0.0,
            "avg_speed_kmh": 0.0,
            "top_speed_kmh": 0.0,
            "sample_frames": 0,
            "rallies_count": 0,
            "source": "unavailable",
        })

    player_meta = {
        "number": int(p_obj.get("number", jersey)),
        "jersey": int(p_obj.get("jersey", jersey)),
        "name": p_obj.get("name", f"Barca #{jersey}"),
        "short": p_obj.get("short", f"#{jersey}"),
        "role": p_obj.get("role", "MID"),
        "starter": bool(p_obj.get("starter", True)),
        "status": p_obj.get("status", "starter"),
        "min_in": p_obj.get("min_in", 0),
        "min_out": p_obj.get("min_out", 95),
        "mins": p_obj.get("mins", ""),
        "sub_note": p_obj.get("sub_note", ""),
        "goals": p_obj.get("goals", []),
    }

    per_obj = (p_obj.get("periods") or {}).get(period_clean) or {}
    if not bool(per_obj.get("has_data", False)):
        return JSONResponse({
            "ok": True,
            "jersey": int(jersey),
            "period": period_clean,
            "mode": mode_clean,
            "has_data": False,
            "player": player_meta,
            "heatmap": None,
            "hull": [],
            "area_m2": 0.0,
            "avg_x": None,
            "avg_y": None,
            "channels": [],
            "thirds": None,
            "running_vector": None,
            "closest_teammates": [],
            "tracked_dist_m": 0.0,
            "avg_speed_kmh": 0.0,
            "top_speed_kmh": 0.0,
            "sample_frames": 0,
            "rallies_count": 0,
            "source": (data or {}).get("heatmap_source", "barca_90m_rallies_heatmap.json"),
        })

    mode_obj = per_obj.get(mode_clean) or per_obj.get("norm") or {}
    return JSONResponse({
        "ok": True,
        "jersey": int(jersey),
        "period": period_clean,
        "mode": mode_clean,
        "has_data": True,
        "player": player_meta,
        "heatmap": mode_obj.get("heatmap", []),
        "hull": mode_obj.get("hull", []),
        "area_m2": float(mode_obj.get("area_m2", 0.0)),
        "avg_x": mode_obj.get("avg_x"),
        "avg_y": mode_obj.get("avg_y"),
        "channels": mode_obj.get("channels", []),
        "thirds": mode_obj.get("thirds", {}),
        "running_vector": mode_obj.get("running_vector", {}),
        "closest_teammates": mode_obj.get("closest_teammates", []),
        "tracked_dist_m": float(per_obj.get("tracked_dist_m", 0.0)),
        "avg_speed_kmh": float(per_obj.get("avg_speed_kmh", 0.0)),
        "top_speed_kmh": float(per_obj.get("top_speed_kmh", 0.0)),
        "sample_frames": int(per_obj.get("sample_frames", 0)),
        "rallies_count": int(per_obj.get("rallies_count", 0)),
        "source": (data or {}).get("heatmap_source", "barca_90m_rallies_heatmap.json"),
    })''',
        r'''@app.get("/api/heatmap-roster")
def api_get_heatmap_roster():
    """
    Return active outfield-only heatmap roster computed dynamically from TRACKING_DB_PATH.
    Goalkeepers and referees are strictly excluded (never returned).
    """
    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    hm_data = _build_db_outfield_heatmaps(db_path)
    return JSONResponse({
        "ok": True,
        "teams": hm_data["teams"],
        "players": hm_data["roster"],
        "excluded_gk_tracks": hm_data["excluded_gk_tracks"],
        "source": hm_data["source"],
    })


@app.get("/api/player-heatmap/{jersey}")
def api_get_player_heatmap(
    jersey: str,
    period: str = Query("full"),
    mode: str = Query("norm"),
):
    """
    Outfield-only KDE heatmap & spatial analytics API computed deterministically from
    active TRACKING_DB_PATH. Goalkeepers and referees are strictly excluded and always
    return `has_data: false`.
    """
    period_clean = period.strip().lower()
    if period_clean not in ("full", "h1", "h2"):
        period_clean = "full"
    mode_clean = mode.strip().lower()
    if mode_clean not in ("norm", "raw"):
        mode_clean = "norm"

    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(TRACKING_DB_PATH)))
    hm_data = _build_db_outfield_heatmaps(db_path)
    players_map = hm_data.get("players") or {}

    req_key = str(jersey).strip()
    p_entry = players_map.get(req_key)
    if p_entry is None and req_key.isdigit():
        num_q = int(req_key)
        for cand_k, cand_v in players_map.items():
            meta_c = cand_v.get("meta") or {}
            if not meta_c.get("is_team") and int(meta_c.get("number", -1)) == num_q:
                p_entry = cand_v
                req_key = cand_k
                break

    if p_entry is None:
        return JSONResponse({
            "ok": True,
            "jersey": req_key,
            "period": period_clean,
            "mode": mode_clean,
            "has_data": False,
            "player": None,
            "heatmap": None,
            "hull": [],
            "area_m2": 0.0,
            "avg_x": None,
            "avg_y": None,
            "channels": [],
            "tracked_dist_m": 0.0,
            "avg_speed_kmh": 0.0,
            "top_speed_kmh": 0.0,
            "sample_frames": 0,
            "source": hm_data.get("source", db_path.name),
        })

    p_meta = p_entry["meta"]
    mode_obj = ((p_entry.get("periods") or {}).get(period_clean) or {}).get(mode_clean) or {"has_data": False}
    if not bool(mode_obj.get("has_data", False)):
        return JSONResponse({
            "ok": True,
            "jersey": req_key,
            "period": period_clean,
            "mode": mode_clean,
            "has_data": False,
            "player": p_meta,
            "heatmap": None,
            "hull": [],
            "area_m2": 0.0,
            "avg_x": None,
            "avg_y": None,
            "channels": [],
            "tracked_dist_m": 0.0,
            "avg_speed_kmh": 0.0,
            "top_speed_kmh": 0.0,
            "sample_frames": 0,
            "source": hm_data.get("source", db_path.name),
        })

    return JSONResponse({
        "ok": True,
        "jersey": req_key,
        "period": period_clean,
        "mode": mode_clean,
        "has_data": True,
        "player": p_meta,
        "heatmap": mode_obj.get("heatmap", []),
        "hull": mode_obj.get("hull", []),
        "area_m2": float(mode_obj.get("area_m2", 0.0)),
        "avg_x": mode_obj.get("avg_x"),
        "avg_y": mode_obj.get("avg_y"),
        "channels": mode_obj.get("channels", []),
        "tracked_dist_m": float(mode_obj.get("tracked_dist_m", 0.0)),
        "avg_speed_kmh": float(mode_obj.get("avg_speed_kmh", 0.0)),
        "top_speed_kmh": float(mode_obj.get("top_speed_kmh", 0.0)),
        "sample_frames": int(mode_obj.get("sample_frames", 0)),
        "source": hm_data.get("source", db_path.name),
    })''',
        "server.py:outfield_heatmap_endpoints",
    )

    src = _replace_once(
        src,
        r'''            print("======================================================================")
            print("  VISIONPITCH — TACTIVISION INSIGHT EDITION (105x68m)")
            print(f"  URL truy cập:  {url}")
            print("======================================================================")
            if open_browser:
                threading.Timer(1.2, lambda: webbrowser.open(url)).start()
            while True:
                try:
                    uvicorn.run(app, host=host, port=p, log_level="info")
                    break
                except KeyboardInterrupt:
                    print("\n[!] Dừng server theo yêu cầu.")
                    break
                except Exception as ex:
                    print(f"[!] Server exception: {ex}. Đang giữ kết nối...")
                    time.sleep(0.5)
            break
        except OSError as e:
            if getattr(e, "winerror", None) == 10048 or "10048" in str(e):
                print(f"[!] Cổng {p} đang bận, thử cổng kế tiếp...")''',
        r'''            print("======================================================================")
            print("  VisionPitch (105x68m Tactical Analytics)")
            print(f"  Server URL:  {url}")
            print("======================================================================")
            if open_browser:
                threading.Timer(1.2, lambda: webbrowser.open(url)).start()
            while True:
                try:
                    uvicorn.run(app, host=host, port=p, log_level="info")
                    break
                except KeyboardInterrupt:
                    print("\n[!] Server stopped by user.")
                    break
                except Exception as ex:
                    print(f"[!] Server exception: {ex}. Keeping connection alive...")
                    time.sleep(0.5)
            break
        except OSError as e:
            if getattr(e, "winerror", None) == 10048 or "10048" in str(e):
                print(f"[!] Port {p} is busy, trying next port...")''',
        "server.py:start_server_logs",
    )

    src = _replace_once(
        src,
        r'    return JSONResponse({"ok": True, "message": "Đã lưu cấu hình chữ ký thị giác thành công"})',
        r'    return JSONResponse({"ok": True, "message": "Visual player signature configuration saved successfully"})',
        "server.py:save_signatures_msg",
    )

    _backup_and_write(path, src)
    py_compile.compile(str(path), doraise=True)
    print(f"[OK] Patched & compiled {path.name}")


def patch_tactical_insight_engine_py(path: Path) -> None:
    src = _read_norm(path)

    src = _replace_once(
        src,
        r'VisionPitch — TactiVision Insight Edition',
        r'VisionPitch',
        "insight:docstring_brand",
    )
    src = _replace_once(
        src,
        r'    print("TACTIVISION INSIGHT — END-OF-RUN QA AUDIT REPORT (ZERO FAKE METRICS)")',
        r'    print("VisionPitch — END-OF-RUN QA AUDIT REPORT (ZERO FAKE METRICS)")',
        "insight:audit_banner",
    )
    src = _replace_once(
        src,
        r'        f"VisionPitch TactiVision Insight Engine (CPU-Only) | Enriching {total_rows:,} frames in {db_path.name} "',
        r'        f"VisionPitch Insight Engine (CPU-Only) | Enriching {total_rows:,} frames in {db_path.name} "',
        "insight:start_log",
    )
    src = _replace_once(
        src,
        r'        description="VisionPitch TactiVision Insight Engine — Deterministic CPU-Only SQLite Enricher"',
        r'        description="VisionPitch Insight Engine — Deterministic CPU-Only SQLite Enricher"',
        "insight:argparse_desc",
    )

    # Carrier lock thresholds (2.2m / 11.5 m/s) kept strict for Zero Fake Metrics.

    _backup_and_write(path, src)
    py_compile.compile(str(path), doraise=True)
    print(f"[OK] Patched & compiled {path.name}")


def patch_tactivision_js(path: Path) -> None:
    src = _read_norm(path)

    src = _replace_once(
        src,
        r'''  const COLOR_BARCA = '#3B82F6';
  const COLOR_BARCA_FILL = 'rgba(59, 130, 246, 0.08)';
  const COLOR_REAL = '#EF4444';
  const COLOR_REAL_FILL = 'rgba(239, 68, 68, 0.08)';''',
        r'''  document.title = 'VisionPitch';

  function hexToRgba(hex, alpha) {
    const clean = String(hex || '').replace('#', '').trim();
    if (clean.length === 3) {
      const r = parseInt(clean[0] + clean[0], 16);
      const g = parseInt(clean[1] + clean[1], 16);
      const b = parseInt(clean[2] + clean[2], 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
    if (clean.length === 6) {
      const r = parseInt(clean.slice(0, 2), 16);
      const g = parseInt(clean.slice(2, 4), 16);
      const b = parseInt(clean.slice(4, 6), 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
    return `rgba(59, 130, 246, ${alpha})`;
  }

  function isOutfieldPlayer(p) {
    if (!p || typeof p !== 'object') return false;
    if (p.is_gk || p.is_referee) return false;
    const role = String(p.role || p.cls || '').trim().toLowerCase();
    const slot = String(p.slot || p.pos || p.tactical_role || '').trim().toUpperCase();
    if (role === 'gk' || role === 'goalkeeper' || role === 'goal-keeper' || role === 'referee' || role === 'ref' || role === 'official') {
      return false;
    }
    if (slot === 'GK' || slot === 'REF' || slot === 'GOALKEEPER' || slot === 'REFEREE') {
      return false;
    }
    return true;
  }''',
        "js:header_helpers",
    )

    src = _replace_once(
        src,
        r'''  const app = {
    mode: 'PASSING',
    fps: 25,
    nFrames: 1,''',
        r'''  const app = {
    mode: 'PASSING',
    fps: 30,
    nFrames: 1,
    team0Name: 'FC Bayern',
    team0Code: 'FCB',
    team0Color: '#DC052D',
    team1Name: 'PSG',
    team1Code: 'PSG',
    team1Color: '#3B82F6',''',
        "js:app_state_teams",
    )

    src = _replace_once(
        src,
        r'''    // Heatmap modal state
    roster: [],
    hmOpen: false,
    hmJersey: 10,
    hmPeriod: 'full',
    hmMode: 'norm',
    hmCache: new Map(),
    hmAbort: null,
    hmLastPayload: null,
  };''',
        r'''    // Heatmap modal state (outfield-only, dynamic team filter)
    roster: [],
    hmTeamFilter: 0,
    hmOpen: false,
    hmKey: 'team_0',
    hmPeriod: 'full',
    hmMode: 'norm',
    hmCache: new Map(),
    hmAbort: null,
    hmLastPayload: null,
  };''',
        "js:app_state_hm",
    )

    src = _replace_once(
        src,
        r'''    t0Width: document.getElementById('tv-t0-width'),
    t0Length: document.getElementById('tv-t0-length'),
    t0Lines: document.getElementById('tv-t0-lines'),
    t1Width: document.getElementById('tv-t1-width'),
    t1Length: document.getElementById('tv-t1-length'),
    t1Lines: document.getElementById('tv-t1-lines'),

    hmOpenBtn: document.getElementById('tv-heatmap-open'),
    hmModal: document.getElementById('tv-heatmap-modal'),
    hmCloseBtn: document.getElementById('tv-heatmap-close'),
    hmRoster: document.getElementById('tv-hm-roster'),''',
        r'''    matchT0Name: document.getElementById('tv-match-t0-name'),
    matchT1Name: document.getElementById('tv-match-t1-name'),
    cardT0Name: document.getElementById('tv-card-t0-name'),
    cardT1Name: document.getElementById('tv-card-t1-name'),
    t0Width: document.getElementById('tv-t0-width'),
    t0Length: document.getElementById('tv-t0-length'),
    t0Lines: document.getElementById('tv-t0-lines'),
    t1Width: document.getElementById('tv-t1-width'),
    t1Length: document.getElementById('tv-t1-length'),
    t1Lines: document.getElementById('tv-t1-lines'),

    hmOpenBtn: document.getElementById('tv-heatmap-open'),
    hmModal: document.getElementById('tv-heatmap-modal'),
    hmCloseBtn: document.getElementById('tv-heatmap-close'),
    hmTeamTabs: Array.from(document.querySelectorAll('.tv-hm-team-tab')),
    hmTabT0: document.getElementById('tv-hm-tab-t0'),
    hmTabT1: document.getElementById('tv-hm-tab-t1'),
    hmRoster: document.getElementById('tv-hm-roster'),''',
        "js:dom_refs",
    )

    src = _replace_once(
        src,
        r"        console.warn('[TactiVision] Chunk fetch error:', chunkStart, err);",
        r"        console.warn('[VisionPitch] Chunk fetch error:', chunkStart, err);",
        "js:console_brand",
    )

    src = _replace_once(
        src,
        r'''    if (possTeam === 0) {
      dom.possDot.classList.add('is-barca');
      dom.possTeam.classList.add('is-barca');
      dom.possTeam.textContent = 'FC Barcelona';
    } else if (possTeam === 1) {
      dom.possDot.classList.add('is-real');
      dom.possTeam.classList.add('is-real');
      dom.possTeam.textContent = 'Real Madrid';
    } else {''',
        r'''    if (possTeam === 0) {
      dom.possDot.classList.add('is-barca');
      dom.possTeam.classList.add('is-barca');
      dom.possTeam.textContent = app.team0Name;
    } else if (possTeam === 1) {
      dom.possDot.classList.add('is-real');
      dom.possTeam.classList.add('is-real');
      dom.possTeam.textContent = app.team1Name;
    } else {''',
        "js:poss_team_names",
    )

    src = _replace_once(
        src,
        r"    // 3 & 4. FC Barcelona & Real Madrid Shape Cards",
        r"    // 3 & 4. Team 0 & Team 1 Shape Cards",
        "js:shape_cards_comment",
    )

    src = _replace_once(
        src,
        r'''  function updatePlaybackChrome(frameIdx) {
    const totalSec = (app.nFrames / Math.max(1, app.fps));
    const curSec = dom.video && Number.isFinite(dom.video.currentTime)
      ? dom.video.currentTime
      : frameIdx / Math.max(1, app.fps);''',
        r'''  function updatePlaybackChrome(frameIdx) {
    const totalSec = Math.max(0, app.nFrames - 1) / Math.max(1, app.fps);
    const curSec = (!app.isScrubbing && dom.video && Number.isFinite(dom.video.currentTime))
      ? dom.video.currentTime
      : frameIdx / Math.max(1, app.fps);''',
        "js:playback_chrome",
    )

    src = _replace_once(
        src,
        r'''  function computeTeamYBounds(players, teamId) {
    let minY = Infinity;
    let maxY = -Infinity;
    if (Array.isArray(players)) {
      for (let i = 0; i < players.length; i++) {
        const p = players[i];
        if (p.team === teamId && isFiniteNum(p.y)) {
          if (p.y < minY) minY = p.y;
          if (p.y > maxY) maxY = p.y;
        }
      }
    }''',
        r'''  function computeTeamYBounds(players, teamId) {
    let minY = Infinity;
    let maxY = -Infinity;
    if (Array.isArray(players)) {
      for (let i = 0; i < players.length; i++) {
        const p = players[i];
        if (p.team === teamId && isOutfieldPlayer(p) && isFiniteNum(p.y)) {
          if (p.y < minY) minY = p.y;
          if (p.y > maxY) maxY = p.y;
        }
      }
    }''',
        "js:def_line_outfield_ybounds",
    )

    src = _replace_once(
        src,
        r'''      drawProjectedDefLine(ctx, Hinv, dl.team0_def_line_x_m, y0Lo, y0Hi, 'rgba(59, 130, 246, 0.85)', vRect);
      drawProjectedDefLine(ctx, Hinv, dl.team1_def_line_x_m, y1Lo, y1Hi, 'rgba(239, 68, 68, 0.85)', vRect);
    }

    // 2. Pressing arrows
    const pr = insight && insight.pressing;
    const arrows = pr && Array.isArray(pr.pressing_arrows) ? pr.pressing_arrows : [];
    for (let i = 0; i < arrows.length; i++) {
      const arr = arrows[i];
      if (!arr.from_uv || !arr.to_uv) continue;
      if (!isUVInVideo(arr.from_uv[0], arr.from_uv[1], vRect, 20) || !isUVInVideo(arr.to_uv[0], arr.to_uv[1], vRect, 20)) {
        continue;
      }
      const [x1, y1] = uvToCanvas(arr.from_uv[0], arr.from_uv[1], vRect);
      const [x2, y2] = uvToCanvas(arr.to_uv[0], arr.to_uv[1], vRect);
      const col = arr.team === 0 ? COLOR_BARCA : COLOR_REAL;''',
        r'''      drawProjectedDefLine(ctx, Hinv, dl.team0_def_line_x_m, y0Lo, y0Hi, hexToRgba(app.team0Color, 0.88), vRect);
      drawProjectedDefLine(ctx, Hinv, dl.team1_def_line_x_m, y1Lo, y1Hi, hexToRgba(app.team1Color, 0.88), vRect);
    }

    // 2. Pressing arrows
    const pr = insight && insight.pressing;
    const arrows = pr && Array.isArray(pr.pressing_arrows) ? pr.pressing_arrows : [];
    for (let i = 0; i < arrows.length; i++) {
      const arr = arrows[i];
      if (!arr.from_uv || !arr.to_uv) continue;
      if (!isUVInVideo(arr.from_uv[0], arr.from_uv[1], vRect, 20) || !isUVInVideo(arr.to_uv[0], arr.to_uv[1], vRect, 20)) {
        continue;
      }
      const [x1, y1] = uvToCanvas(arr.from_uv[0], arr.from_uv[1], vRect);
      const [x2, y2] = uvToCanvas(arr.to_uv[0], arr.to_uv[1], vRect);
      const col = arr.team === 0 ? app.team0Color : app.team1Color;''',
        "js:pressing_dynamic_colors",
    )

    src = _replace_once(
        src,
        r'''    // 1. Crisp 2px Convex Hull outlines from hull_uv
    if (insight && insight.spaces) {
      const fill0 = app.mode === 'SPACES' ? 'rgba(59, 130, 246, 0.12)' : null;
      const fill1 = app.mode === 'SPACES' ? 'rgba(239, 68, 68, 0.12)' : null;
      if (insight.spaces.team0 && insight.spaces.team0.hull_uv) {
        drawHullUV(overlayCtx, insight.spaces.team0.hull_uv, 'rgba(59, 130, 246, 0.85)', fill0, vRect);
      }
      if (insight.spaces.team1 && insight.spaces.team1.hull_uv) {
        drawHullUV(overlayCtx, insight.spaces.team1.hull_uv, 'rgba(239, 68, 68, 0.85)', fill1, vRect);
      }
    }

    // 2. Clean perspective-scaled foot ellipses (NO cluttered floating name tags on every player)
    if (Array.isArray(fObj.players)) {
      for (let i = 0; i < fObj.players.length; i++) {
        const p = fObj.players[i];
        if (p.team !== 0 && p.team !== 1) continue;
        if (!isFiniteNum(p.u) || !isFiniteNum(p.v)) continue;
        const bboxH = Array.isArray(p.bbox) && isFiniteNum(p.bbox[3]) ? p.bbox[3] : null;
        drawFootEllipse(overlayCtx, p.u, p.v, bboxH, p.team === 0 ? COLOR_BARCA : COLOR_REAL, vRect, false);
      }
    }''',
        r'''    // 1. Crisp 2px Convex Hull outlines from hull_uv
    if (insight && insight.spaces) {
      const fill0 = app.mode === 'SPACES' ? hexToRgba(app.team0Color, 0.12) : null;
      const fill1 = app.mode === 'SPACES' ? hexToRgba(app.team1Color, 0.12) : null;
      if (insight.spaces.team0 && insight.spaces.team0.hull_uv) {
        drawHullUV(overlayCtx, insight.spaces.team0.hull_uv, hexToRgba(app.team0Color, 0.85), fill0, vRect);
      }
      if (insight.spaces.team1 && insight.spaces.team1.hull_uv) {
        drawHullUV(overlayCtx, insight.spaces.team1.hull_uv, hexToRgba(app.team1Color, 0.85), fill1, vRect);
      }
    }

    // 2. Clean perspective-scaled foot ellipses (NO cluttered floating name tags on every player)
    if (Array.isArray(fObj.players)) {
      for (let i = 0; i < fObj.players.length; i++) {
        const p = fObj.players[i];
        if (p.team !== 0 && p.team !== 1) continue;
        if (!isFiniteNum(p.u) || !isFiniteNum(p.v)) continue;
        const bboxH = Array.isArray(p.bbox) && isFiniteNum(p.bbox[3]) ? p.bbox[3] : null;
        drawFootEllipse(overlayCtx, p.u, p.v, bboxH, p.team === 0 ? app.team0Color : app.team1Color, vRect, false);
      }
    }''',
        "js:video_overlay_dynamic_colors",
    )

    src = _replace_once(
        src,
        r'''      if (insight.spaces.team0 && insight.spaces.team0.hull_xy) {
        drawHullXY(insight.spaces.team0.hull_xy, 'rgba(59, 130, 246, 0.8)', COLOR_BARCA_FILL);
      }
      if (insight.spaces.team1 && insight.spaces.team1.hull_xy) {
        drawHullXY(insight.spaces.team1.hull_xy, 'rgba(239, 68, 68, 0.8)', COLOR_REAL_FILL);
      }''',
        r'''      if (insight.spaces.team0 && insight.spaces.team0.hull_xy) {
        drawHullXY(insight.spaces.team0.hull_xy, hexToRgba(app.team0Color, 0.85), hexToRgba(app.team0Color, 0.09));
      }
      if (insight.spaces.team1 && insight.spaces.team1.hull_xy) {
        drawHullXY(insight.spaces.team1.hull_xy, hexToRgba(app.team1Color, 0.85), hexToRgba(app.team1Color, 0.09));
      }''',
        "js:map_hull_colors",
    )

    src = _replace_once(
        src,
        r'''        drawDefSeg(dl.team0_segment_xy, COLOR_BARCA);
        drawDefSeg(dl.team1_segment_xy, COLOR_REAL);''',
        r'''        drawDefSeg(dl.team0_segment_xy, app.team0Color);
        drawDefSeg(dl.team1_segment_xy, app.team1Color);''',
        "js:map_def_colors",
    )

    src = _replace_once(
        src,
        r'''        mapCtx.strokeStyle = arr.team === 0 ? COLOR_BARCA : COLOR_REAL;''',
        r'''        mapCtx.strokeStyle = arr.team === 0 ? app.team0Color : app.team1Color;''',
        "js:map_press_colors",
    )

    src = _replace_once(
        src,
        r'''        mapCtx.fillStyle = p.team === 0 ? COLOR_BARCA : COLOR_REAL;''',
        r'''        mapCtx.fillStyle = p.team === 0 ? app.team0Color : app.team1Color;''',
        "js:map_dot_colors",
    )

    src = _replace_once(
        src,
        r'''    // Average position marker
    if (isFiniteNum(payload.avg_x) && isFiniteNum(payload.avg_y)) {
      const ax = toX(payload.avg_x);
      const ay = toY(payload.avg_y);
      hmCtx.save();
      hmCtx.beginPath();
      hmCtx.arc(ax, ay, 7, 0, Math.PI * 2);
      hmCtx.fillStyle = COLOR_BARCA;
      hmCtx.fill();
      hmCtx.strokeStyle = '#FFFFFF';
      hmCtx.lineWidth = 2;
      hmCtx.stroke();
      hmCtx.restore();
    }''',
        r'''    // Average position marker (dynamic team color)
    if (isFiniteNum(payload.avg_x) && isFiniteNum(payload.avg_y)) {
      const ax = toX(payload.avg_x);
      const ay = toY(payload.avg_y);
      const markerColor = payload.player && payload.player.team === 1 ? app.team1Color : app.team0Color;
      hmCtx.save();
      hmCtx.beginPath();
      hmCtx.arc(ax, ay, 7, 0, Math.PI * 2);
      hmCtx.fillStyle = markerColor;
      hmCtx.fill();
      hmCtx.strokeStyle = '#FFFFFF';
      hmCtx.lineWidth = 2;
      hmCtx.stroke();
      hmCtx.restore();
    }''',
        "js:hm_avg_marker_color",
    )

    src = _replace_once(
        src,
        r'''  function renderHeatmapStats(payload, rosterEntry) {
    const num = rosterEntry ? rosterEntry.number : app.hmJersey;
    const name = rosterEntry ? rosterEntry.name : (payload && payload.player ? payload.player.name : `Player #${num}`);
    const role = rosterEntry ? (rosterEntry.role || rosterEntry.pos || '') : '';
    const mins = rosterEntry ? `${rosterEntry.min_in}'–${rosterEntry.min_out}'` : '';

    dom.hmJersey.textContent = `#${num}`;
    dom.hmPlayerName.textContent = name;
    dom.hmPlayerMeta.textContent = [role, mins].filter(Boolean).join(' • ') || 'FC Barcelona';

    const hasData = Boolean(payload && payload.has_data);
    dom.hmEmpty.hidden = hasData;

    if (!hasData) {
      dom.hmEmptyTitle.textContent = `${name} (#${num}) — No Active Data`;''',
        r'''  function renderHeatmapStats(payload, rosterEntry) {
    const entry = rosterEntry || (payload && payload.player) || null;
    const isTeamEntry = Boolean(entry && entry.is_team);
    const numLabel = entry ? (isTeamEntry ? String(entry.team_code || entry.number || 'XI') : `#${entry.number}`) : String(app.hmKey);
    const name = entry ? entry.name : 'Outfield Player';
    const role = entry ? (entry.role || '') : '';
    const teamName = entry ? (entry.team_name || (entry.team === 1 ? app.team1Name : app.team0Name)) : app.team0Name;

    dom.hmJersey.textContent = numLabel;
    dom.hmPlayerName.textContent = name;
    dom.hmPlayerMeta.textContent = [teamName, role].filter(Boolean).join(' • ');

    const hasData = Boolean(payload && payload.has_data);
    dom.hmEmpty.hidden = hasData;

    if (!hasData) {
      dom.hmEmptyTitle.textContent = `${name} — No Active Data`;''',
        "js:hm_stats_header",
    )

    src = _replace_once(
        src,
        r'''  async function loadPlayerHeatmap() {
    if (!app.hmOpen) return;
    const jersey = app.hmJersey;
    const period = app.hmPeriod;
    const mode = app.hmMode;
    const cacheKey = `${jersey}:${period}:${mode}`;
    const rosterEntry = app.roster.find((p) => Number(p.number) === Number(jersey)) || null;

    if (app.hmCache.has(cacheKey)) {
      const cached = app.hmCache.get(cacheKey);
      app.hmLastPayload = cached;
      renderHeatmapStats(cached, rosterEntry);
      return;
    }

    if (app.hmAbort) {
      try {
        app.hmAbort.abort();
      } catch (_) {
        // ignore
      }
    }
    const ctrl = new AbortController();
    app.hmAbort = ctrl;

    try {
      const url = `/api/player-heatmap/${encodeURIComponent(jersey)}?period=${encodeURIComponent(period)}&mode=${encodeURIComponent(mode)}`;
      const res = await fetch(url, { signal: ctrl.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = await res.json();
      app.hmCache.set(cacheKey, payload);
      app.hmLastPayload = payload;
      renderHeatmapStats(payload, rosterEntry);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      app.hmLastPayload = null;
      renderHeatmapStats({ has_data: false }, rosterEntry);
    }
  }

  function renderHeatmapRoster() {
    dom.hmRoster.innerHTML = '';
    const sorted = [...app.roster].sort((a, b) => {
      if (Boolean(a.starter) !== Boolean(b.starter)) return a.starter ? -1 : 1;
      return Number(a.number) - Number(b.number);
    });

    sorted.forEach((player) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tv-hm-roster-btn';
      btn.dataset.jersey = String(player.number);
      if (Number(player.number) === Number(app.hmJersey)) {
        btn.classList.add('is-active');
      }

      const left = document.createElement('span');
      left.className = 'tv-hm-roster-left';

      const numEl = document.createElement('span');
      numEl.className = 'tv-hm-roster-num';
      numEl.textContent = `#${player.number}`;

      const nameEl = document.createElement('span');
      nameEl.className = 'tv-hm-roster-name';
      nameEl.textContent = player.name;

      left.appendChild(numEl);
      left.appendChild(nameEl);

      const roleEl = document.createElement('span');
      roleEl.className = 'tv-hm-roster-role';
      roleEl.textContent = player.role || player.pos || '';

      btn.appendChild(left);
      btn.appendChild(roleEl);

      btn.addEventListener('click', () => {
        app.hmJersey = Number(player.number);
        Array.from(dom.hmRoster.querySelectorAll('.tv-hm-roster-btn')).forEach((b) => {
          b.classList.toggle('is-active', Number(b.dataset.jersey) === app.hmJersey);
        });
        loadPlayerHeatmap();
      });

      dom.hmRoster.appendChild(btn);
    });
  }''',
        r'''  async function loadPlayerHeatmap() {
    if (!app.hmOpen) return;
    const key = String(app.hmKey || 'team_0');
    const period = app.hmPeriod;
    const mode = app.hmMode;
    const cacheKey = `${key}:${period}:${mode}`;
    const rosterEntry = app.roster.find((p) => String(p.key) === key) || null;

    if (app.hmCache.has(cacheKey)) {
      const cached = app.hmCache.get(cacheKey);
      app.hmLastPayload = cached;
      renderHeatmapStats(cached, rosterEntry);
      return;
    }

    if (app.hmAbort) {
      try {
        app.hmAbort.abort();
      } catch (_) {
        // ignore
      }
    }
    const ctrl = new AbortController();
    app.hmAbort = ctrl;

    try {
      const url = `/api/player-heatmap/${encodeURIComponent(key)}?period=${encodeURIComponent(period)}&mode=${encodeURIComponent(mode)}`;
      const res = await fetch(url, { signal: ctrl.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = await res.json();
      app.hmCache.set(cacheKey, payload);
      app.hmLastPayload = payload;
      renderHeatmapStats(payload, rosterEntry);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      app.hmLastPayload = null;
      renderHeatmapStats({ has_data: false }, rosterEntry);
    }
  }

  function renderHeatmapRoster() {
    dom.hmRoster.innerHTML = '';
    const filtered = app.roster.filter((p) => isOutfieldPlayer(p) && Number(p.team) === Number(app.hmTeamFilter));

    if (!filtered.some((p) => String(p.key) === String(app.hmKey)) && filtered.length > 0) {
      app.hmKey = String(filtered[0].key);
    }

    filtered.forEach((player) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tv-hm-roster-btn';
      if (Number(player.team) === 1) btn.classList.add('is-team1');
      btn.dataset.key = String(player.key);
      if (String(player.key) === String(app.hmKey)) {
        btn.classList.add('is-active');
      }

      const left = document.createElement('span');
      left.className = 'tv-hm-roster-left';

      const numEl = document.createElement('span');
      numEl.className = 'tv-hm-roster-num';
      numEl.textContent = player.is_team ? String(player.team_code || 'XI') : `#${player.number}`;

      const nameEl = document.createElement('span');
      nameEl.className = 'tv-hm-roster-name';
      nameEl.textContent = player.name;

      left.appendChild(numEl);
      left.appendChild(nameEl);

      const roleEl = document.createElement('span');
      roleEl.className = 'tv-hm-roster-role';
      roleEl.textContent = player.role || '';

      btn.appendChild(left);
      btn.appendChild(roleEl);

      btn.addEventListener('click', () => {
        app.hmKey = String(player.key);
        Array.from(dom.hmRoster.querySelectorAll('.tv-hm-roster-btn')).forEach((b) => {
          b.classList.toggle('is-active', b.dataset.key === app.hmKey);
        });
        loadPlayerHeatmap();
      });

      dom.hmRoster.appendChild(btn);
    });
  }''',
        "js:outfield_heatmap_loader_and_roster",
    )

    src = _replace_once(
        src,
        r"    dom.footerMode.textContent = `TACTIVISION INSIGHT / ${nextMode}`;",
        r"    dom.footerMode.textContent = `VisionPitch / ${nextMode}`;",
        "js:footer_brand",
    )

    src = _replace_once(
        src,
        r'''    dom.hmPeriodBtns.forEach((btn) => {''',
        r'''    dom.hmTeamTabs.forEach((btn) => {
      btn.addEventListener('click', () => {
        app.hmTeamFilter = Number(btn.dataset.team) === 1 ? 1 : 0;
        dom.hmTeamTabs.forEach((b) => b.classList.toggle('is-active', Number(b.dataset.team) === app.hmTeamFilter));
        renderHeatmapRoster();
        loadPlayerHeatmap();
      });
    });

    dom.hmPeriodBtns.forEach((btn) => {''',
        "js:hm_team_tabs_events",
    )

    src = _replace_once(
        src,
        r'''      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        dom.video.pause();
        flushAndSeekToFrame(app.currentFrameIdx + (ev.shiftKey ? 25 : 1));
      } else if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        dom.video.pause();
        flushAndSeekToFrame(app.currentFrameIdx - (ev.shiftKey ? 25 : 1));''',
        r'''      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        dom.video.pause();
        const step = ev.shiftKey ? Math.max(1, Math.round(app.fps)) : 1;
        flushAndSeekToFrame(app.currentFrameIdx + step);
      } else if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        dom.video.pause();
        const step = ev.shiftKey ? Math.max(1, Math.round(app.fps)) : 1;
        flushAndSeekToFrame(app.currentFrameIdx - step);''',
        "js:keyboard_dynamic_fps",
    )

    src = _replace_once(
        src,
        r'''  // ==================== BOOTSTRAP ====================
  async function init() {
    bindEvents();

    // Load /api/state and /data/barca_squad_roster.json in parallel
    const [stateRes, rosterRes] = await Promise.allSettled([
      fetch('/api/state').then((r) => (r.ok ? r.json() : null)),
      fetch('/data/barca_squad_roster.json').then((r) => (r.ok ? r.json() : null)),
    ]);

    const state = stateRes.status === 'fulfilled' ? stateRes.value : null;
    const rosterData = rosterRes.status === 'fulfilled' ? rosterRes.value : null;

    if (rosterData && Array.isArray(rosterData.squad)) {
      app.roster = rosterData.squad;
      const defaultPlayer = app.roster.find((p) => Number(p.number) === 10) || app.roster[0];
      if (defaultPlayer) app.hmJersey = Number(defaultPlayer.number);
      renderHeatmapRoster();
    }

    const videoUrl = (state && state.rendered_video_url) || '/data/barca_vs_real_tactical_cam.webm';
    app.fps = (state && isFiniteNum(state.fps) && state.fps > 0) ? state.fps : 25;
    app.nFrames = (state && isFiniteNum(state.n_frames) && state.n_frames > 0) ? state.n_frames : 1;

    if (state && state.config) {
      if (isFiniteNum(state.config.video_width)) app.stateVideoW = state.config.video_width;
      if (isFiniteNum(state.config.video_height)) app.stateVideoH = state.config.video_height;
    }

    // Seed opening frames from /api/state into chunk cache if present
    if (state && state.frames && typeof state.frames === 'object') {
      const grouped = new Map();
      const keys = Object.keys(state.frames);
      for (let i = 0; i < keys.length; i++) {
        const k = keys[i];
        const fi = Number(k);
        if (!Number.isFinite(fi)) continue;
        const cs = chunkStartForFrame(fi);
        if (!grouped.has(cs)) grouped.set(cs, {});
        grouped.get(cs)[k] = state.frames[k];
      }
      grouped.forEach((bucket, cs) => {
        if (Object.keys(bucket).length >= CHUNK_SIZE) {
          touchChunkLRU(cs, bucket);
        }
      });
    }

    dom.scrubber.min = '0';
    dom.scrubber.max = String(Math.max(1, app.nFrames - 1));
    dom.scrubber.value = '0';

    dom.video.src = videoUrl;
    dom.video.load();

    ensureChunksForFrame(0);
    renderFrameNow(0, true);
    startSyncLoop();
  }''',
        r'''  function applyTeamBranding(teamsObj) {
    if (!teamsObj || typeof teamsObj !== 'object') return;
    const t0 = teamsObj.team0 || teamsObj.mu || null;
    const t1 = teamsObj.team1 || teamsObj.opp || null;
    if (t0) {
      if (t0.name) app.team0Name = String(t0.name);
      if (t0.short) app.team0Code = String(t0.short);
      if (t0.color) app.team0Color = String(t0.color);
    }
    if (t1) {
      if (t1.name) app.team1Name = String(t1.name);
      if (t1.short) app.team1Code = String(t1.short);
      if (t1.color) app.team1Color = String(t1.color);
    }
    document.documentElement.style.setProperty('--team0', app.team0Color);
    document.documentElement.style.setProperty('--team1', app.team1Color);
    document.documentElement.style.setProperty('--barca', app.team0Color);
    document.documentElement.style.setProperty('--real', app.team1Color);

    if (dom.matchT0Name) dom.matchT0Name.textContent = app.team0Name;
    if (dom.matchT1Name) dom.matchT1Name.textContent = app.team1Name;
    if (dom.cardT0Name) dom.cardT0Name.textContent = app.team0Name;
    if (dom.cardT1Name) dom.cardT1Name.textContent = app.team1Name;
    if (dom.hmTabT0) dom.hmTabT0.textContent = app.team0Name;
    if (dom.hmTabT1) dom.hmTabT1.textContent = app.team1Name;
  }

  // ==================== BOOTSTRAP ====================
  async function init() {
    document.title = 'VisionPitch';
    bindEvents();

    // Load /api/state and active outfield-only /api/heatmap-roster in parallel
    const [stateRes, rosterRes] = await Promise.allSettled([
      fetch('/api/state').then((r) => (r.ok ? r.json() : null)),
      fetch('/api/heatmap-roster').then((r) => (r.ok ? r.json() : null)),
    ]);

    const state = stateRes.status === 'fulfilled' ? stateRes.value : null;
    const rosterData = rosterRes.status === 'fulfilled' ? rosterRes.value : null;

    if (state) {
      applyTeamBranding(state.teams || (state.tactivision && state.tactivision.teams) || state.teams_info);
    } else if (rosterData && rosterData.teams) {
      applyTeamBranding(rosterData.teams);
    }

    if (rosterData && Array.isArray(rosterData.players)) {
      app.roster = rosterData.players.filter((p) => isOutfieldPlayer(p));
      const firstT0 = app.roster.find((p) => Number(p.team) === 0) || app.roster[0];
      if (firstT0) {
        app.hmTeamFilter = Number(firstT0.team) === 1 ? 1 : 0;
        app.hmKey = String(firstT0.key);
      }
      renderHeatmapRoster();
    }

    const videoUrl = (state && state.rendered_video_url) || '/data/bayern_psg_demo_60s.mp4';
    app.fps = (state && isFiniteNum(state.fps) && state.fps > 0) ? state.fps : 30;
    app.nFrames = (state && isFiniteNum(state.n_frames) && state.n_frames > 0) ? state.n_frames : 1;

    if (state && state.config) {
      const vw = state.config.video_width || (state.config.video_info && state.config.video_info.width);
      const vh = state.config.video_height || (state.config.video_info && state.config.video_info.height);
      if (isFiniteNum(vw) && vw > 0) app.stateVideoW = vw;
      if (isFiniteNum(vh) && vh > 0) app.stateVideoH = vh;
    }

    // Seed opening frames from /api/state into chunk cache (including partial final chunk)
    if (state && state.frames && typeof state.frames === 'object') {
      const grouped = new Map();
      const keys = Object.keys(state.frames);
      for (let i = 0; i < keys.length; i++) {
        const k = keys[i];
        const fi = Number(k);
        if (!Number.isFinite(fi)) continue;
        const cs = chunkStartForFrame(fi);
        if (!grouped.has(cs)) grouped.set(cs, {});
        grouped.get(cs)[k] = state.frames[k];
      }
      grouped.forEach((bucket, cs) => {
        if (Object.keys(bucket).length > 0) {
          touchChunkLRU(cs, bucket);
        }
      });
    }

    if (typeof ResizeObserver === 'function') {
      const ro = new ResizeObserver(() => {
        renderFrameNow(app.currentFrameIdx, false);
        if (app.hmOpen) renderHeatmapCanvas(app.hmLastPayload);
      });
      const vShell = dom.video && dom.video.parentElement;
      const mCard = dom.mapCanvas && dom.mapCanvas.parentElement;
      if (vShell) ro.observe(vShell);
      if (mCard) ro.observe(mCard);
    }

    dom.scrubber.min = '0';
    dom.scrubber.max = String(Math.max(1, app.nFrames - 1));
    dom.scrubber.value = '0';

    dom.video.src = videoUrl;
    dom.video.load();

    ensureChunksForFrame(0);
    renderFrameNow(0, true);
    startSyncLoop();
  }''',
        "js:bootstrap_and_team_branding",
    )

    _backup_and_write(path, src)
    print(f"[OK] Patched {path.name}")


def patch_styles_css(path: Path) -> None:
    src = _read_norm(path)
    src = _replace_once(
        src,
        r'''  --barca: #3b82f6;
  --real: #ef4444;''',
        r'''  --team0: #dc052d;
  --team1: #3b82f6;
  --barca: var(--team0);
  --real: var(--team1);''',
        "styles.css:team_vars",
    )
    if ".tv-hm-team-tabs" not in src:
        src = src.rstrip() + r'''

/* Dynamic Team Filter Tabs inside Outfield Heatmap Modal */
.tv-hm-team-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  padding: 6px 8px 8px;
  border-bottom: 1px solid var(--border);
}

.tv-hm-team-tab {
  height: 26px;
  padding: 0 8px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--text-dim);
  font-family: var(--font-ui);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.05em;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tv-hm-team-tab.is-active {
  border-color: var(--team0);
  color: #ffffff;
  background: rgba(255, 255, 255, 0.08);
}

.tv-hm-team-tab[data-team="1"].is-active {
  border-color: var(--team1);
}

.tv-hm-roster-btn.is-team1 .tv-hm-roster-num {
  color: var(--team1);
}
'''
    _backup_and_write(path, src)
    print(f"[OK] Patched {path.name}")


def patch_calibrate_html(path: Path) -> None:
    if not path.exists():
        return
    src = _read_norm(path)
    src = src.replace(
        "<title>Hiệu Chuẩn Đặc Trưng Đa Phương Thức — Manchester United</title>",
        "<title>VisionPitch</title>",
    )
    src = src.replace('<html lang="vi">', '<html lang="en">')
    _backup_and_write(path, src)
    print(f"[OK] Patched {path.name}")


def main() -> None:
    patch_server_py(BASE_DIR / "server.py")
    patch_tactical_insight_engine_py(BASE_DIR / "tactical_insight_engine.py")
    patch_tactivision_js(BASE_DIR / "web" / "tactivision.js")
    patch_styles_css(BASE_DIR / "web" / "styles.css")
    patch_calibrate_html(BASE_DIR / "web" / "calibrate_players.html")
    print("[SUCCESS] All VisionPitch patches applied and verified.")


if __name__ == "__main__":
    main()