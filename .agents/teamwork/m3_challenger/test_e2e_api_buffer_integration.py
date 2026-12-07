"""End-to-end integration test: SlidingFrameBuffer with FastAPI backend."""
import json
import sqlite3
import time
import sys
from pathlib import Path
repo_root = Path(__file__).resolve().parents[3]
if str(repo_root) not in sys.path:
    sys.path.insert(0, str(repo_root))

from starlette.testclient import TestClient

from server import app, TRACKING_DB_PATH
from tests.conftest import TOTAL_MATCH_FRAMES, FPS

def main():
    print("=" * 70)
    print("E2E INTEGRATION: FastAPI Server & Client SlidingFrameBuffer Contract")
    print("=" * 70)

    client = TestClient(app)

    # 1. Check /api/tracking/100m-progress endpoint
    res_prog = client.get("/api/tracking/100m-progress")
    assert res_prog.status_code == 200, f"Expected 200, got {res_prog.status_code}"
    prog_data = res_prog.json()
    assert prog_data["ok"] is True
    assert prog_data["total_frames"] in (500, 150110), f"Unexpected total_frames: {prog_data['total_frames']}"
    print(f"Tracking Progress Endpoint: OK | Processed: {prog_data['processed_frames']}/{prog_data['total_frames']} ({prog_data['percent']}%)")

    # 2. Check /api/match-center/frames-window for initial batch [0..99]
    t0 = time.perf_counter()
    res_win = client.get("/api/match-center/frames-window?start=0&count=100")
    t1 = time.perf_counter()
    assert res_win.status_code == 200
    win_data = res_win.json()
    assert win_data["ok"] is True
    assert win_data["start"] == 0
    assert win_data["count"] == 100
    assert win_data["returned"] == 100
    assert "0" in win_data["frames"]
    assert "99" in win_data["frames"]
    f0 = win_data["frames"]["0"]
    assert "players" in f0
    assert "clock" in f0
    assert len(f0["players"]) > 0, "Frame 0 should have tracked players"
    print(f"Frames Window [0..99]: OK | Latency: {(t1 - t0)*1000:.2f}ms | Returned: {win_data['returned']}")

    # 3. Check /api/match-center/frames-window chunk [400..499]
    res_win400 = client.get("/api/match-center/frames-window?start=400&count=100")
    assert res_win400.status_code == 200
    win400_data = res_win400.json()
    assert win400_data["returned"] == 100
    assert "499" in win400_data["frames"]
    print(f"Frames Window [400..499]: OK | Returned: {win400_data['returned']}")

    # 4. Check edge handling for frame 500+ (currently uncommitted or boundary)
    res_win500 = client.get("/api/match-center/frames-window?start=500&count=100")
    assert res_win500.status_code == 200
    win500_data = res_win500.json()
    assert win500_data["ok"] is True
    print(f"Frames Window [500..599] Edge Overrun: OK | Returned: {win500_data['returned']} | max_avail: {win500_data.get('max_available_frame')}")

    # 5. Check extreme boundary overrun (frame 150,000)
    res_win150k = client.get("/api/match-center/frames-window?start=150000&count=100")
    assert res_win150k.status_code == 200
    win150k_data = res_win150k.json()
    assert win150k_data["ok"] is True
    assert win150k_data["returned"] == 0
    assert win150k_data["frames"] == {}
    print(f"Frames Window [150,000..150,100] Overrun: OK | Returned: 0 without error")

    # 6. Stress: 50 concurrent-style fast sequential requests
    print("Testing 50 rapid sequential window queries...")
    latencies = []
    for i in range(50):
        st = (i * 10) % 400
        t_start = time.perf_counter()
        r = client.get(f"/api/match-center/frames-window?start={st}&count=50")
        t_end = time.perf_counter()
        assert r.status_code == 200
        latencies.append((t_end - t_start) * 1000.0)

    avg_lat = sum(latencies) / len(latencies)
    p95_lat = sorted(latencies)[int(0.95 * len(latencies))]
    print(f"50 Queries Finished: Avg Latency = {avg_lat:.2f}ms | P95 Latency = {p95_lat:.2f}ms")
    print("ALL E2E FASTAPI & BUFFER INTEGRATION TESTS PASSED.")
    print("=" * 70)

if __name__ == "__main__":
    main()
