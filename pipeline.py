"""
PIPELINE TỔNG HỢP BARÇA TACTICAL AI STUDIO (dùng chung cho CLI `main.py` và giao diện `app.py` / `server.py`):
  Pass 1: Broadcast Scene Filter (lọc cảnh cận/replay) + YOLO11 (CUDA FP16) + BoT-SORT
          -> Dense Pitch Homography (105x68m Spotify Camp Nou) -> Tọa độ sa bàn 2D.
          -> Barça Blaugrana Kit Classifier + Tracklet Stitching (nối ID đứt đoạn)
          -> Gán tên cầu thủ FC Barcelona theo sơ đồ chiến thuật (4-3-3 Hansi Flick) + Tính chỉ số 3 tuyến & Midfield Gap.
  Pass 2: Render video "3D Broadcast Telestrator | Digital Twin 2D 105x68m" & Xuất ảnh Tactical Freeze-Frame.
"""

import inspect
import json
import shutil
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

import cv2
import numpy as np
import pandas as pd

from config import DETECTION_MODEL_PATH, PITCH_LENGTH, PITCH_WIDTH
from digital_twin import PitchCanvas, build_trails, compose_side_by_side
from barca_identity import (
    assign_barca_player_names as _assign_player_names_fn,
    stitch_fragmented_tracks,
)

try:
    from mu_jersey_ocr import HybridIdentityEngine
except ImportError:
    HybridIdentityEngine = None

from step0_broadcast_filter import BroadcastSceneFilter
from step1_tracker import PlayerDetectorTracker, resolve_yolo_weights_path
from step2_homography import PitchHomography
from step4_analytics import (
    assign_teams,
    compute_five_channel_stats,
    compute_instant_speeds_kmh,
    compute_team_metrics,
)
from step5_telestrator import render_broadcast_telestrator

PITCH_MARGIN = 3.5  # mét: điểm lọt ra ngoài đường biên sân quá ngưỡng này (khán giả, biển quảng cáo) bị loại


def _call_assign_player_names(
    df: pd.DataFrame,
    formation_name: str,
    defends_side: str,
    custom_overrides: Optional[Dict[int, str]] = None,
    jersey_engine=None,
) -> Dict[int, Dict[str, str]]:
    """Tự động tương thích chữ ký hàm `assign_barca_player_names`."""
    try:
        sig = inspect.signature(_assign_player_names_fn)
        params = sig.parameters
    except Exception:
        params = {}

    kwargs = {"formation_name": formation_name}
    if "mu_defends" in params:
        kwargs["mu_defends"] = defends_side
    elif "barca_defends" in params:
        kwargs["barca_defends"] = defends_side

    if "custom_overrides" in params:
        kwargs["custom_overrides"] = custom_overrides or {}
    if "jersey_engine" in params and jersey_engine is not None:
        kwargs["jersey_engine"] = jersey_engine

    return _assign_player_names_fn(df, **kwargs)


@dataclass
class PipelineConfig:
    yolo_model: str = field(default_factory=lambda: resolve_yolo_weights_path(str(DETECTION_MODEL_PATH)))
    tracker_cfg: str = "botsort.yaml"
    conf: float = 0.25
    ball_conf: float = 0.15
    imgsz: int = 960
    max_frames: int = 450
    use_flow: bool = True
    filter_broadcast_cuts: bool = True
    kit_mode: str = "barca_home_blaugrana"       # barca_home_blaugrana | barca_away_black | by_side
    mu_formation: str = "4-3-3 (Hansi Flick)"    # 4-3-3 (Hansi Flick) | 4-2-3-1 (Hansi Flick)
    show_3d_line_links: bool = True
    show_3d_midfield_gap: bool = True
    show_3d_halfspaces: bool = False
    spotlight_tids: List[int] = field(default_factory=list)
    custom_player_names: Dict[int, str] = field(default_factory=dict)
    out_height: int = 720
    trail_len: int = 30
    defends: Optional[Dict[int, str]] = None      # {0: "left", 1: "right"}


@dataclass
class PipelineResult:
    df: pd.DataFrame            # cầu thủ: frame_idx, track_id, role, team, conf, foot_u, foot_v, pitch_x, pitch_y, jersey, tactical_role, player_name, bbox
    ball_df: pd.DataFrame       # bóng:    frame_idx, pitch_x, pitch_y, interpolated
    metrics_df: pd.DataFrame    # compactness & cự ly 3 tuyến theo (frame, đội)
    video_path: str
    fps: float
    n_frames: int
    player_names: Dict[int, Dict[str, str]] = field(default_factory=dict)
    channel_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    scene_cut_frames: int = 0
    device_used: str = "cpu"


def reencode_h264(src: Path) -> Path:
    """Trình duyệt không phát được mp4v của OpenCV -> chuyển sang H.264 nếu có ffmpeg."""
    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return src
    dst = src.with_name(src.stem + "_h264.mp4")
    r = subprocess.run(
        [ffmpeg, "-y", "-i", str(src), "-vcodec", "libx264", "-pix_fmt", "yuv420p", str(dst)],
        capture_output=True,
    )
    return dst if r.returncode == 0 and dst.exists() else src


def _in_pitch(xy) -> bool:
    return (
        -PITCH_MARGIN <= xy[0] <= PITCH_LENGTH + PITCH_MARGIN
        and -PITCH_MARGIN <= xy[1] <= PITCH_WIDTH + PITCH_MARGIN
    )


def interpolate_ball(ball_df: pd.DataFrame, n_frames: int, max_gap: int = 12) -> pd.DataFrame:
    """Điền khoảng trống quỹ đạo bóng bằng nội suy tuyến tính, tối đa `max_gap` frame."""
    ball_df = ball_df.astype({"frame_idx": int, "pitch_x": float, "pitch_y": float})
    full = pd.DataFrame({"frame_idx": np.arange(n_frames)})
    b = full.merge(ball_df[["frame_idx", "pitch_x", "pitch_y"]], on="frame_idx", how="left")
    b[["pitch_x", "pitch_y"]] = b[["pitch_x", "pitch_y"]].astype(float)
    detected = b["pitch_x"].notna()
    b[["pitch_x", "pitch_y"]] = b[["pitch_x", "pitch_y"]].interpolate(limit=max_gap, limit_area="inside")
    b["interpolated"] = b["pitch_x"].notna() & ~detected
    return b.dropna(subset=["pitch_x"]).reset_index(drop=True)


def run_pipeline(
    video_path: str,
    homography: PitchHomography,
    cfg: PipelineConfig,
    out_dir: Path,
    progress: Optional[Callable[[float, str], None]] = None,
) -> PipelineResult:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    progress = progress or (lambda f, m: None)
    defends = cfg.defends or {0: "left", 1: "right"}
    mu_defends = defends.get(0, "left")

    # Reset homography về trạng thái chuẩn đầu clip trước khi chạy Pass 1
    homography.reset_to_initial()

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Không thể mở video: {video_path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = min(int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), int(cfg.max_frames))

    resolved_yolo_model = resolve_yolo_weights_path(cfg.yolo_model or str(DETECTION_MODEL_PATH))
    tracker = PlayerDetectorTracker(
        resolved_yolo_model,
        cfg.tracker_cfg,
        conf_threshold=cfg.conf,
        ball_conf_threshold=cfg.ball_conf,
        imgsz=cfg.imgsz,
    )
    scene_filter = BroadcastSceneFilter()
    jersey_engine = HybridIdentityEngine(device=tracker.device) if HybridIdentityEngine is not None else None

    # ---------------------------------------------------------------- PASS 1: TRACKING, HARD-SKIP CLOSE-UPS & HOMOGRAPHY
    frames_players: List[list] = []
    frames_ball: list = []
    frame_H_list: List[np.ndarray] = []
    kept_raw_indices: List[int] = []
    scene_cut_count = 0
    was_skipped_closeup = False

    for i in range(total):
        ok, frame = cap.read()
        if not ok:
            break

        players, ball = tracker.process_frame_full(frame, i)

        # Kiểm tra xem frame hiện tại có phải góc máy rộng chiến thuật không (Hard-Skip cảnh cận mặt / replay)
        if cfg.filter_broadcast_cuts:
            scene_status = scene_filter.evaluate_frame(frame, i, players)
            if not scene_status.is_tactical_wide:
                scene_cut_count += 1
                was_skipped_closeup = True
                progress(
                    0.68 * (i + 1) / total,
                    f"Frame {i + 1}/{total}: BỎ QUA CẢNH CẬN ({scene_status.reason})",
                )
                continue

        # Nếu vừa cắt bỏ cảnh quay cận và trở lại góc máy rộng -> tự động khóa lại mốc vạch sân (Auto Re-lock)
        if was_skipped_closeup:
            relocked = homography.try_auto_relock(frame)
            if not relocked:
                homography._prev_gray = None
            was_skipped_closeup = False
        elif cfg.use_flow:
            homography.update_with_optical_flow(frame, players)

        kept_idx = len(kept_raw_indices)
        kept_raw_indices.append(i)
        frame_H_list.append(homography.H.copy())

        players = homography.transform_tracked_players(players, clamp_to_pitch=False)
        players = [p for p in players if _in_pitch(p.pitch_xy)]
        for p in players:
            p.frame_idx = kept_idx
            p.pitch_xy = (
                float(np.clip(p.pitch_xy[0], 0.0, PITCH_LENGTH)),
                float(np.clip(p.pitch_xy[1], 0.0, PITCH_WIDTH)),
            )
        if jersey_engine is not None and kept_idx % 2 == 0 and players:
            jersey_engine.collect_frame_samples(frame, players, kit_mode=cfg.kit_mode)

        if ball is not None:
            ball.frame_idx = kept_idx
            bxy = homography.image_to_pitch(np.array([ball.foot_uv]))[0]
            ball.pitch_xy = (float(bxy[0]), float(bxy[1])) if _in_pitch(bxy) else None

        frames_players.append(players)
        frames_ball.append(ball)
        progress(
            0.68 * (i + 1) / total,
            f"[{tracker.device.upper()}] Giữ frame rộng #{kept_idx + 1} ( gốc {i + 1}/{total} ) - {len(players)} cầu thủ",
        )
    cap.release()
    n = len(frames_players)

    # Phân đội theo hồ sơ màu áo FC Barcelona vs Real Madrid (team 0 = BARÇA, team 1 = REAL MADRID)
    assign_teams(frames_players, kit_mode=cfg.kit_mode, mu_defends=mu_defends)

    records = []
    for fp in frames_players:
        for p in fp:
            bx_list = None
            if hasattr(p, "bbox") and p.bbox is not None and len(p.bbox) == 4:
                x1, y1, x2, y2 = [float(v) for v in p.bbox]
                bx_list = [round(x1, 1), round(y1, 1), round(max(4.0, x2 - x1), 1), round(max(8.0, y2 - y1), 1)]
            records.append({
                "frame_idx": p.frame_idx,
                "track_id": p.track_id,
                "role": p.role,
                "team": p.team_id,
                "conf": round(p.confidence, 3),
                "foot_u": round(p.foot_uv[0], 1),
                "foot_v": round(p.foot_uv[1], 1),
                "pitch_x": round(p.pitch_xy[0], 2),
                "pitch_y": round(p.pitch_xy[1], 2),
                "bbox": bx_list,
            })

    cols = ["frame_idx", "track_id", "role", "team", "conf", "foot_u", "foot_v", "pitch_x", "pitch_y", "bbox"]
    df = pd.DataFrame(records, columns=cols)

    # Nối tự động các mảnh track_id bị đứt đoạn khi cầu thủ bước ra/vào khung hình
    if not df.empty:
        orig_tids = df["track_id"].to_numpy().copy()
        df = stitch_fragmented_tracks(df, max_frame_gap=int(fps * 3.0))
        new_tids = df["track_id"].to_numpy()
        stitch_id_map = {int(o): int(n_id) for o, n_id in zip(orig_tids, new_tids) if o != n_id}
        if stitch_id_map and jersey_engine is not None:
            jersey_engine.remap_stitched_tracks(stitch_id_map)

        stitched_lookup = {
            (int(r.frame_idx), round(float(r.foot_u), 1), round(float(r.foot_v), 1)): int(r.track_id)
            for r in df.itertuples()
        }
        for fp in frames_players:
            for p in fp:
                key = (p.frame_idx, round(p.foot_uv[0], 1), round(p.foot_uv[1], 1))
                if key in stitched_lookup:
                    p.track_id = stitched_lookup[key]

    # Gán tên & số áo cầu thủ FC Barcelona theo `barca_identity`
    player_names = _call_assign_player_names(
        df,
        formation_name=cfg.mu_formation,
        defends_side=mu_defends,
        custom_overrides=cfg.custom_player_names,
        jersey_engine=jersey_engine,
    )
    if not df.empty:
        def _extract_jersey(tid: int) -> int:
            info = player_names.get(int(tid), {})
            num_str = str(info.get("number", "")).strip()
            return int(num_str) if num_str.isdigit() else int(tid)

        df["jersey"] = df["track_id"].map(_extract_jersey)
        df["tactical_role"] = df["track_id"].map(
            lambda tid: player_names.get(int(tid), {}).get("slot", "MID")
        )
        df["player_name"] = df["track_id"].map(
            lambda tid: player_names.get(int(tid), {}).get("full_name")
            or player_names.get(int(tid), {}).get("label", f"ID {tid}")
        )
        df["id_method"] = df["track_id"].map(
            lambda tid: player_names.get(int(tid), {}).get("id_method", "BARCA_SPATIAL_LOCK")
        )

    ball_rows = [
        {"frame_idx": b.frame_idx, "pitch_x": b.pitch_xy[0], "pitch_y": b.pitch_xy[1]}
        for b in frames_ball
        if b is not None and b.pitch_xy is not None
    ]
    ball_df = interpolate_ball(pd.DataFrame(ball_rows, columns=["frame_idx", "pitch_x", "pitch_y"]), n)
    metrics_df = compute_team_metrics(df, defends, fps=fps) if len(df) else pd.DataFrame()
    channel_df = compute_five_channel_stats(df, team=0) if len(df) else pd.DataFrame()
    instant_speeds = compute_instant_speeds_kmh(df, fps=fps)
    if not df.empty:
        df["speed_kmh"] = [
            round(float(instant_speeds.get((int(r.frame_idx), int(r.track_id)), 0.0)), 1)
            for r in df.itertuples()
        ]

    # ---------------------------------------------------------------- PASS 2: RENDER 3D TELESTRATOR + 2D TWIN (CHỈ GIỮ CẢNH RỘNG)
    twin = PitchCanvas(cfg.out_height)
    raw_video = out_dir / "digital_twin_output.mp4"
    cap = cv2.VideoCapture(str(video_path))
    writer = None
    by_frame = {fi: g for fi, g in df.groupby("frame_idx")} if len(df) else {}
    ball_by_frame = {int(r.frame_idx): (r.pitch_x, r.pitch_y) for r in ball_df.itertuples()}
    trails: Dict[int, list] = defaultdict(list)
    empty = df.iloc[0:0]
    raw_to_kept = {raw_i: kept_idx for kept_idx, raw_i in enumerate(kept_raw_indices)}

    for raw_i in range(total):
        ok, frame = cap.read()
        if not ok:
            break
        if raw_i not in raw_to_kept:
            continue
        i = raw_to_kept[raw_i]
        gdf = by_frame.get(i, empty)
        for r in gdf.itertuples():
            t = trails[r.track_id]
            t.append((r.pitch_x, r.pitch_y))
            if len(t) > cfg.trail_len:
                t.pop(0)
        live = {int(t): list(trails[t]) for t in gdf["track_id"]} if len(gdf) else {}

        # Khôi phục ma trận Homography tại đúng frame i để chiếu ngược đồ họa 3D chuẩn xác
        if i < len(frame_H_list):
            homography.H = frame_H_list[i]
            homography.H_inv = np.linalg.inv(homography.H)

        # 1. Vẽ lớp đồ họa chiến thuật 3D (Dây nối 3 tuyến Barça, Vùng cảnh báo Midfield Gap, Spotlight, HUD)
        ann = render_broadcast_telestrator(
            frame=frame,
            frame_df=gdf,
            homography=homography,
            mu_defends=mu_defends,
            player_names=player_names,
            trails_2d=live,
            instant_speeds=instant_speeds,
            show_line_links=cfg.show_3d_line_links,
            show_midfield_gap=cfg.show_3d_midfield_gap,
            show_halfspaces_3d=cfg.show_3d_halfspaces,
            spotlight_tids=cfg.spotlight_tids,
        )
        # 2. Vẽ vòng elip chân + thẻ tên cầu thủ Barça (#10 Yamal, #8 Pedri...) & quả bóng
        ann = tracker.draw_tracks_on_frame(ann, frames_players[i], player_names=player_names)
        ann = tracker.draw_ball_on_frame(ann, frames_ball[i])

        # 3. Vẽ Sa bàn 2D chuẩn Spotify Camp Nou (105x68m + 5 hành lang dọc + dây nối 3 tuyến)
        board = twin.render(
            gdf,
            ball_by_frame.get(i),
            trails=live,
            defends=defends,
            title=f"SPOTIFY CAMP NOU 2D (105x68m)  |  frame {i}",
            player_names=player_names,
            show_formation_lines=cfg.show_3d_line_links,
        )
        out = compose_side_by_side(ann, board)
        out = out[: out.shape[0] // 2 * 2, : out.shape[1] // 2 * 2]
        if writer is None:
            writer = cv2.VideoWriter(
                str(raw_video),
                cv2.VideoWriter_fourcc(*"mp4v"),
                fps,
                (out.shape[1], out.shape[0]),
            )
        writer.write(out)
        progress(0.68 + 0.32 * (i + 1) / max(1, n), f"Render Barça Tactical Video {i + 1}/{n} (Đã loại {scene_cut_count} frame cận)")
    cap.release()
    if writer is not None:
        writer.release()

    # Khôi phục lại ma trận Homography gốc sau khi kết thúc Pass 2
    homography.reset_to_initial()

    video_out = reencode_h264(raw_video)
    df_csv = df.drop(columns=["bbox"], errors="ignore")
    df_csv.to_csv(out_dir / "player_trajectories_2d.csv", index=False)
    ball_df.to_csv(out_dir / "ball_trajectory_2d.csv", index=False)
    metrics_df.to_csv(out_dir / "team_compactness.csv", index=False)
    if not channel_df.empty:
        channel_df.to_csv(out_dir / "mu_5channels_occupancy.csv", index=False)
    (out_dir / "kept_frames_map.json").write_text(
        json.dumps({"kept_raw_indices": kept_raw_indices, "scene_cut_frames": scene_cut_count}),
        encoding="utf-8",
    )

    return PipelineResult(
        df=df,
        ball_df=ball_df,
        metrics_df=metrics_df,
        video_path=str(video_out),
        fps=float(fps),
        n_frames=n,
        player_names=player_names,
        channel_df=channel_df,
        scene_cut_frames=scene_cut_count,
        device_used=tracker.device,
    )


def render_tactical_freeze_frame(
    raw_frame: np.ndarray,
    df: pd.DataFrame,
    ball_df: pd.DataFrame,
    frame_idx: int,
    homography: Optional[PitchHomography],
    defends: Dict[int, str],
    player_names: Dict[int, Dict[str, str]],
    spotlight_tids: Optional[List[int]] = None,
    show_halfspaces_3d: bool = True,
    fps: float = 25.0,
) -> np.ndarray:
    """
    Xuất ảnh đồ họa 'Tactical Freeze-Frame' chuẩn kênh phân tích chiến thuật (Tifo / K+ Phân Tích).
    """
    gdf = df[df["frame_idx"] == frame_idx] if (df is not None and not df.empty and "frame_idx" in df.columns) else pd.DataFrame()
    if ball_df is not None and not ball_df.empty and "frame_idx" in ball_df.columns:
        bxy_df = ball_df[ball_df["frame_idx"] == frame_idx]
        ball_xy = (float(bxy_df["pitch_x"].iloc[0]), float(bxy_df["pitch_y"].iloc[0])) if len(bxy_df) else None
    else:
        ball_xy = None
    trails = build_trails(df, frame_idx, length=35)
    instant_speeds = compute_instant_speeds_kmh(
        df[(df["frame_idx"] >= max(0, frame_idx - 8)) & (df["frame_idx"] <= frame_idx + 2)],
        fps=fps,
    )

    if not spotlight_tids and not gdf.empty:
        mu_sub = gdf[(gdf["team"] == 0) & (gdf["role"] == "player")]
        spotlight_tids = [int(t) for t in mu_sub["track_id"].head(3).tolist()]

    telestrator_img = render_broadcast_telestrator(
        frame=raw_frame,
        frame_df=gdf,
        homography=homography,
        mu_defends=defends.get(0, "left"),
        player_names=player_names,
        trails_2d=trails,
        instant_speeds=instant_speeds,
        show_line_links=True,
        show_midfield_gap=True,
        show_halfspaces_3d=show_halfspaces_3d,
        spotlight_tids=spotlight_tids,
        dim_background=0.28,
    )

    for r in gdf.itertuples():
        tid = int(r.track_id)
        team_id = int(r.team)
        if team_id == 0 and (
            getattr(r, "role", "") == "goalkeeper"
            or getattr(r, "jersey", 0) == 1
            or tid == 1
            or "garcia" in str(getattr(r, "player_name", "")).lower()
        ):
            continue
        u, v = int(r.foot_u), int(r.foot_v)
        col = (152, 77, 0) if team_id == 0 else ((245, 245, 245) if team_id == 1 else (0, 230, 255))
        cv2.ellipse(telestrator_img, (u, v), (20, 8), 0, -40, 220, col, 2, cv2.LINE_AA)
        p_info = player_names.get(tid, {})
        lbl = p_info.get("short", f"#{tid}") if team_id == 0 else str(tid)
        (tw, th), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.44, 1)
        cv2.rectangle(telestrator_img, (u - tw // 2 - 4, v + 5), (u + tw // 2 + 4, v + th + 11), col, -1)
        cv2.putText(
            telestrator_img,
            lbl,
            (u - tw // 2, v + th + 8),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.44,
            (255, 255, 255) if team_id == 0 else (0, 0, 0),
            1,
            cv2.LINE_AA,
        )

    canvas = PitchCanvas(height=720)
    board = canvas.render(
        gdf,
        ball_xy,
        trails=trails,
        defends=defends,
        title=f"TACTICAL FREEZE-FRAME  |  SPOTIFY CAMP NOU 105x68m  |  Frame {frame_idx}",
        player_names=player_names,
        show_formation_lines=True,
    )
    return compose_side_by_side(telestrator_img, board)