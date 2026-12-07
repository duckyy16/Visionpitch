"""
PIPELINE CLI - Football Digital Twin:
  - YOLOv11 + ByteTrack: cầu thủ + bóng  -> Homography -> sa bàn 2D.
  - Video "video gốc | Digital Twin 2D" (outputs/digital_twin_output*.mp4).
  - Heatmap tức thời (đội / cầu thủ), KDE mplsoccer, biểu đồ Team Compactness (Convex Hull).

Cách chạy:
  1. Tự động tải video mẫu & chạy:
       python main.py --auto-download
  2. Video của bạn + click chọn 4 điểm mốc:
       python main.py --video path/to/match.mp4 --interactive-calibrate
  3. Dùng weights Roboflow football (ball/goalkeeper/player/referee):
       python main.py --video match.mp4 --landmarks-json data/homography_landmarks.json --yolo-model models/football-players-detection.pt
"""

import argparse
from pathlib import Path
from typing import Optional

import cv2

from digital_twin import PitchCanvas
try:
    from download_sample_data import download_sample_video
except ImportError:
    def download_sample_video():
        return "data/barca_vs_real_tactical_cam.webm", None
from pipeline import PipelineConfig, run_pipeline
from step2_homography import PitchHomography, interactive_calibrate_from_video
from step3_visualizer import TacticalVisualizer
from step4_analytics import heatmap_grid, plot_compactness_png


def scale_landmarks_to_resolution(
    homography: PitchHomography,
    frame_w: int,
    frame_h: int,
    ref_w: int = 1920,
    ref_h: int = 1080,
) -> PitchHomography:
    """Tự động co giãn tọa độ điểm mốc nếu độ phân giải video khác với 1920x1080."""
    if frame_w == ref_w and frame_h == ref_h:
        return homography
    scale_x = frame_w / float(ref_w)
    scale_y = frame_h / float(ref_h)
    scaled_src = homography.src_points.copy()
    scaled_src[:, 0] *= scale_x
    scaled_src[:, 1] *= scale_y
    return PitchHomography(scaled_src, homography.dst_points)


def run_cli(
    video_path: str,
    landmarks_json: Optional[str] = None,
    interactive_calibrate: bool = False,
    yolo_model: str = "models/football-players-detection.pt",
    target_player_id: Optional[int] = None,
    max_frames: int = 250,
    enable_optical_flow_pan: bool = True,
    team_a_defends: str = "left",
    imgsz: int = 1280,
    output_dir: str = "outputs",
) -> None:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Không thể mở file video: {video_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    print("[1/3] Hiệu chuẩn Homography (Camera -> Sa bàn 2D)...")
    if interactive_calibrate:
        homography = interactive_calibrate_from_video(
            video_path=video_path,
            landmark_names=["halfway_top", "halfway_bottom", "center_circle_left", "center_circle_right"],
            save_json_path=str(out_dir / "custom_landmarks.json"),
        )
    elif landmarks_json and Path(landmarks_json).exists():
        homography = scale_landmarks_to_resolution(PitchHomography.from_json(landmarks_json), width, height)
    else:
        # Tự động phát hiện điểm mốc bằng AI hình học vạch sân trên frame đầu
        from step2_homography import auto_detect_pitch_landmarks
        cap_temp = cv2.VideoCapture(video_path)
        ok_f, first_frame = cap_temp.read()
        cap_temp.release()
        detected_lms = auto_detect_pitch_landmarks(first_frame) if ok_f else {}
        if len(detected_lms) >= 4:
            print(f"  [Auto-Snap] Đã tự động phát hiện {len(detected_lms)} điểm mốc vạch sân: {list(detected_lms.keys())}")
            homography = PitchHomography.from_named_landmarks({k: (float(v[0]), float(v[1])) for k, v in detected_lms.items()})
        else:
            default_json = Path("data/homography_landmarks.json")
            if default_json.exists():
                print(f"  [Default-Homography] Nạp điểm mốc từ {default_json}")
                homography = scale_landmarks_to_resolution(PitchHomography.from_json(str(default_json)), width, height)
            else:
                raise ValueError("Không thể tự động phát hiện mốc sân và không tìm thấy file cấu hình homography_landmarks.json!")

    defends = {0: team_a_defends, 1: "right" if team_a_defends == "left" else "left"}
    cfg = PipelineConfig(
        yolo_model=yolo_model, max_frames=max_frames, use_flow=enable_optical_flow_pan,
        imgsz=imgsz, defends=defends,
    )

    print("[2/3] YOLOv11 + ByteTrack -> Digital Twin...")
    last = {"pct": -1}

    def on_progress(frac: float, msg: str):
        pct = int(frac * 100)
        if pct != last["pct"] and pct % 5 == 0:
            last["pct"] = pct
            print(f"  {pct:3d}%  {msg}")

    r = run_pipeline(video_path, homography, cfg, out_dir, on_progress)
    if r.df.empty:
        print("Không phát hiện được cầu thủ nào trong video!")
        return

    print("[3/3] Heatmap & Team Compactness...")
    if target_player_id is None:
        target_player_id = int(r.df["track_id"].value_counts().index[0])

    viz = TacticalVisualizer()
    overview = viz.plot_team_overview_heatmap(df=r.df, output_path=str(out_dir / "heatmap_match_overview.png"))
    player_kde = viz.plot_player_kde_heatmap(
        df=r.df, track_id=target_player_id, output_path=str(out_dir / f"heatmap_player_{target_player_id}.png"))

    canvas = PitchCanvas(720)
    p = r.df[r.df["track_id"] == target_player_id]
    quick = canvas.render(p.iloc[0:0], None, show_hull=False,
                          heat_grid=heatmap_grid(p["pitch_x"].to_numpy(), p["pitch_y"].to_numpy()),
                          title=f"HEATMAP - ID {target_player_id}")
    quick_path = str(out_dir / f"heatmap_quick_player_{target_player_id}.png")
    cv2.imwrite(quick_path, quick)

    compact_png = None
    if not r.metrics_df.empty:
        compact_png = plot_compactness_png(r.metrics_df, str(out_dir / "team_compactness.png"), r.fps)

    print("\n============================================================")
    print("HOÀN TẤT! KẾT QUẢ ĐÃ LƯU TẠI:")
    print(f"  1. Video Digital Twin (trái video | phải sa bàn): {r.video_path}")
    print(f"  2. Tọa độ cầu thủ / bóng / compactness (CSV)    : {out_dir}")
    print(f"  3. Heatmap nhanh cầu thủ #{target_player_id:<4}               : {quick_path}")
    print(f"  4. KDE Heatmap cầu thủ                          : {player_kde}")
    print(f"  5. KDE Heatmap tổng hợp                         : {overview}")
    print(f"  6. Biểu đồ Team Compactness                     : {compact_png}")
    print("============================================================")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Football Digital Twin: YOLOv11 + ByteTrack + Heatmap + Convex Hull")
    parser.add_argument("--video", type=str, default=None, help="Đường dẫn video bóng đá (.mp4).")
    parser.add_argument("--auto-download", action="store_true", help="Tải video mẫu về để chạy thử.")
    parser.add_argument("--landmarks-json", type=str, default=None, help="File JSON các cặp điểm mốc Homography.")
    parser.add_argument("--interactive-calibrate", action="store_true", help="Click chọn 4 điểm mốc trên frame đầu.")
    parser.add_argument("--yolo-model", type=str, default="models/football-players-detection.pt",
                        help="Weights Roboflow 4 lớp (ball/goalkeeper/player/referee) hoặc yolo11n/s/m.pt.")
    parser.add_argument("--player-id", type=int, default=None, help="ID cầu thủ xuất heatmap riêng.")
    parser.add_argument("--max-frames", type=int, default=250, help="Số frame tối đa (mặc định 250).")
    parser.add_argument("--team-a-defends", choices=["left", "right"], default="left",
                        help="Team A phòng ngự bên nào (để tính độ cao hàng thủ).")
    parser.add_argument("--imgsz", type=int, default=1280, help="Độ phân giải suy luận YOLO (bóng nhỏ cần cao).")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    video_file = args.video
    landmarks_file = args.landmarks_json

    if args.auto_download or video_file is None:
        local_cand = Path("data/clips/rallies/rally_03_H1_07m.mp4")
        if not local_cand.exists():
            local_cand = Path("data/clip_1_midfield.mp4")
        if local_cand.exists() and not args.auto_download:
            video_file = str(local_cand)
        else:
            video_file, default_landmarks = download_sample_video()
            if landmarks_file is None:
                landmarks_file = default_landmarks

    run_cli(
        video_path=video_file,
        landmarks_json=landmarks_file,
        interactive_calibrate=args.interactive_calibrate,
        yolo_model=args.yolo_model,
        target_player_id=args.player_id,
        max_frames=args.max_frames,
        team_a_defends=args.team_a_defends,
        imgsz=args.imgsz,
    )
