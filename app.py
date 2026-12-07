"""
VISIONPITCH — TACTIVISION INSIGHT EDITION (105x68m)
Khởi chạy giao diện Web Local / LAN, và tùy chọn Public Tunnel (chỉ bật khi truyền `--public-tunnel`
hoặc biến môi trường `ENABLE_PUBLIC_TUNNEL=1`).
Không ghi đè ảnh kiểm chứng Homography đã tồn tại trong `outputs/`.

Cách chạy:
  python app.py
  python app.py --public-tunnel
"""

import argparse
import atexit
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
OUT_DIR = BASE_DIR / "outputs"
WEB_DIR = BASE_DIR / "web"
OUT_DIR.mkdir(exist_ok=True)


def sync_verified_homography_assets() -> None:
    """
    Chỉ tạo mới `outputs/ai_keypoints_homography_4views.jpg` nếu file CHƯA tồn tại hoặc rỗng.
    Tuyệt đối KHÔNG ghi đè ảnh kiểm chứng Homography đã có sẵn trong `outputs/`.
    """
    target_img = OUT_DIR / "ai_keypoints_homography_4views.jpg"
    if target_img.exists() and target_img.stat().st_size > 10_000:
        print(f"  [OK] Giữ nguyên ảnh kiểm chứng Homography hiện có -> {target_img.name}", flush=True)
        return

    candidates = [
        WEB_DIR / "ai_keypoints_homography_4views.jpg",
        BASE_DIR / "ai_keypoints_homography_4views.jpg",
    ]

    for src in candidates:
        if src.exists() and src.stat().st_size > 10_000:
            try:
                shutil.copy2(src, target_img)
                print(f"  [OK] Đã khởi tạo ảnh khóa mốc sân -> {target_img.name}", flush=True)
                return
            except Exception as e:
                print(f"  [WARN] Không thể copy {src.name}: {e}", flush=True)

    try:
        from step2_homography import export_4views_verification_grid
        generated = export_4views_verification_grid(str(target_img))
        if generated:
            print(f"  [OK] Đã tự động kết xuất ảnh khóa mốc sân 4 góc máy -> {target_img.name}", flush=True)
    except Exception:
        pass


def get_lan_ip() -> str:
    """Lấy địa chỉ IP nội bộ của máy trong mạng Wi-Fi/LAN."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _drain_pipe(pipe) -> None:
    """Đọc xả log nền để tránh đầy bộ đệm stdout của cloudflared khi chạy trận 100 phút."""
    try:
        for _ in iter(pipe.readline, ""):
            pass
    except Exception:
        pass


def start_cloudflare_tunnel(port: int = 8000):
    """Khởi động Cloudflare Tunnel (chỉ chạy khi người dùng chủ động bật opt-in)."""
    cloudflared_exe = BASE_DIR / "cloudflared.exe"
    if not cloudflared_exe.exists():
        return None, None

    cmd = [
        str(cloudflared_exe),
        "tunnel",
        "--edge-ip-version", "4",
        "--protocol", "http2",
        "--url", f"http://127.0.0.1:{port}",
    ]

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )

    tunnel_url = None
    url_pattern = re.compile(r"https://[a-zA-Z0-9\-]+\.trycloudflare\.com")

    start_t = time.time()
    while time.time() - start_t < 18:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
            continue
        match = url_pattern.search(line)
        if match:
            tunnel_url = match.group(0)
            break

    if proc.poll() is not None and not tunnel_url:
        return None, None

    if proc.stdout is not None:
        t = threading.Thread(target=_drain_pipe, args=(proc.stdout,), daemon=True)
        t.start()

    if tunnel_url:
        try:
            (OUT_DIR / "public_url.txt").write_text(tunnel_url, encoding="utf-8")
        except Exception:
            pass

    atexit.register(lambda: proc.terminate() if proc.poll() is None else None)
    return proc, tunnel_url


def main():
    parser = argparse.ArgumentParser(description="VisionPitch — TactiVision Insight Edition Launcher")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8000, help="Server port (default: 8000)")
    parser.add_argument(
        "--public-tunnel",
        action="store_true",
        default=False,
        help="Opt-in to launch Cloudflare public tunnel (or set ENABLE_PUBLIC_TUNNEL=1)",
    )
    args = parser.parse_args()

    enable_tunnel = args.public_tunnel or (
        os.environ.get("ENABLE_PUBLIC_TUNNEL", "").strip().lower() in {"1", "true", "yes", "on"}
    )

    sync_verified_homography_assets()

    import uvicorn
    from server import app, print_startup_model_audit

    print_startup_model_audit()
    port = int(args.port)
    lan_ip = get_lan_ip()

    print("=" * 72, flush=True)
    print("  VISIONPITCH — TACTIVISION INSIGHT EDITION (105x68m)", flush=True)
    print("=" * 72, flush=True)
    print(f"  [1] Localhost:           http://localhost:{port}", flush=True)
    print(f"  [2] Mạng nội bộ (LAN):   http://{lan_ip}:{port}", flush=True)

    tunnel_proc = None
    if enable_tunnel:
        tunnel_proc, tunnel_url = start_cloudflare_tunnel(port)
        if tunnel_url:
            print(f"  [3] Đường dẫn ngoài (Public): {tunnel_url}", flush=True)
        else:
            print("  [3] Đường dẫn ngoài: Không khởi động được cloudflared.exe", flush=True)
    else:
        print("  [3] Đường dẫn ngoài: Tắt mặc định (dùng --public-tunnel hoặc ENABLE_PUBLIC_TUNNEL=1 để bật)", flush=True)
    print("=" * 72, flush=True)
    print("  Nhấn Ctrl+C để dừng server.\n", flush=True)

    try:
        uvicorn.run(app, host=args.host, port=port, log_level="info")
    finally:
        if tunnel_proc and tunnel_proc.poll() is None:
            tunnel_proc.terminate()


if __name__ == "__main__":
    main()