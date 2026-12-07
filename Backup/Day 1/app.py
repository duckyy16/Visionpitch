"""
BARÇA TACTICAL AI — EL CLÁSICO STUDIO (105x68m)
Khởi chạy giao diện Web cho Local (máy cá nhân, mạng LAN) và Đường dẫn ngoài (Internet qua Cloudflare Tunnel).
Tự động đồng bộ ảnh kiểm chứng khóa mốc sân 100% (ai_keypoints_homography_4views.jpg) vào outputs/ trước khi khởi chạy server.

Cách chạy:
  python app.py
"""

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
    Đảm bảo outputs/ai_keypoints_homography_4views.jpg luôn là bản kiểm chứng 4 góc máy 100% chuẩn xác mới nhất,
    ghi đè hoàn toàn ảnh cũ bị lỗi trước khi server FastAPI khởi động.
    """
    target_img = OUT_DIR / "ai_keypoints_homography_4views.jpg"
    candidates = [
        WEB_DIR / "ai_keypoints_homography_4views.jpg",
        BASE_DIR / "ai_keypoints_homography_4views.jpg",
    ]

    for src in candidates:
        if src.exists() and src.stat().st_size > 10_000:
            try:
                if not target_img.exists() or src.stat().st_size != target_img.stat().st_size or src.stat().st_mtime > target_img.stat().st_mtime:
                    shutil.copy2(src, target_img)
                    print(f"  [OK] Đã đồng bộ ảnh khóa mốc sân chuẩn 100% -> {target_img.name}", flush=True)
                return
            except Exception as e:
                print(f"  [WARN] Không thể copy {src.name}: {e}", flush=True)

    # Nếu chưa có sẵn ảnh 4 góc máy, tự động gọi bộ nhận diện hình học mới từ step2_homography.py để kết xuất
    try:
        from step2_homography import export_4views_verification_grid
        generated = export_4views_verification_grid(str(target_img))
        if generated:
            print(f"  [OK] Đã tự động kết xuất mới ảnh khóa mốc sân 4 góc máy -> {target_img.name}", flush=True)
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
    """Khởi động Cloudflare Tunnel sử dụng file cloudflared.exe có sẵn trong thư mục."""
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

    # Chạy luồng xả stdout nền để tunnel không bao giờ bị nghẽn pipe giữa chừng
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
    sync_verified_homography_assets()

    import uvicorn
    from server import app

    port = 8000
    lan_ip = get_lan_ip()

    print("=" * 72, flush=True)
    print("  🚀 BARÇA TACTICAL AI — EL CLÁSICO STUDIO (105x68m)", flush=True)
    print("=" * 72, flush=True)
    print(f"  [1] Localhost:           http://localhost:{port}", flush=True)
    print(f"  [2] Mạng nội bộ (LAN):   http://{lan_ip}:{port}", flush=True)

    # Khởi động đường dẫn ngoài nếu có cloudflared
    tunnel_proc, tunnel_url = start_cloudflare_tunnel(port)
    if tunnel_url:
        print(f"  [3] Đường dẫn ngoài (Public): {tunnel_url}", flush=True)
    else:
        print("  [3] Đường dẫn ngoài: (Chưa tạo hoặc dùng Cloudflare Tunnel độc lập)", flush=True)
    print("=" * 72, flush=True)
    print("  Nhấn Ctrl+C để dừng server.\n", flush=True)

    try:
        uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")
    finally:
        if tunnel_proc and tunnel_proc.poll() is None:
            tunnel_proc.terminate()


if __name__ == "__main__":
    main()
