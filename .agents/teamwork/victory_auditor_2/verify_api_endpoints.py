import os
import sys
sys.path.insert(0, os.path.abspath('.'))

import time
import json
from starlette.testclient import TestClient

print("Importing app from server...")
from server import app

client = TestClient(app)

print("\n--- Test 1: GET /api/match-center/frames-window?start=0&count=100 ---")
start_time = time.perf_counter()
res = client.get("/api/match-center/frames-window?start=0&count=100")
elapsed_ms = (time.perf_counter() - start_time) * 1000

print(f"Status: {res.status_code}, Latency: {elapsed_ms:.3f} ms")
data = res.json()
print(f"Keys: {list(data.keys())}")
print(f"Frames count: {len(data.get('frames', {}))}")
print(f"Min frame: {data.get('min_available_frame')}, Max frame: {data.get('max_available_frame')}")
assert res.status_code == 200
assert len(data.get('frames', {})) == 100

print("\n--- Test 2: Latency Benchmark (100 sequential queries) ---")
latencies = []
for i in range(100):
    t0 = time.perf_counter()
    r = client.get(f"/api/match-center/frames-window?start={i*10}&count=50")
    t1 = time.perf_counter()
    latencies.append((t1 - t0) * 1000)

avg_lat = sum(latencies) / len(latencies)
p95_lat = sorted(latencies)[int(len(latencies) * 0.95)]
print(f"100 queries: Avg Latency = {avg_lat:.3f} ms, P95 = {p95_lat:.3f} ms, Min = {min(latencies):.3f} ms, Max = {max(latencies):.3f} ms")

print("\n--- Test 3: GET /api/tracking/100m-progress ---")
res_prog = client.get("/api/tracking/100m-progress")
print(f"Status: {res_prog.status_code}")
prog_data = res_prog.json()
print(f"Progress data: {json.dumps(prog_data, indent=2)}")
assert res_prog.status_code == 200
assert prog_data.get("ok") is True
assert prog_data.get("total_frames") == 150110
assert prog_data.get("processed_frames") >= 40000

print("\n--- Test 4: Verify frame scrubbing past 500 ---")
res_500 = client.get("/api/match-center/frames-window?start=500&count=50")
assert res_500.status_code == 200
frames_500 = res_500.json().get('frames', {})
assert len(frames_500) == 50
print(f"Frames 500..549 successfully fetched: {len(frames_500)} frames verified.")

print("\nALL API CONTRACTS INDEPENDENTLY VERIFIED AND PASSED!")
