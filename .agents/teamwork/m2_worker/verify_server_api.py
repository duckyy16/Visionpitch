import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import time
import json
from fastapi.testclient import TestClient
import server

client = TestClient(server.app)

print("--- Testing server.app directly ---")

# 1. Test F3.1: frames-window at start=0, count=100
t0 = time.perf_counter()
resp = client.get("/api/match-center/frames-window?start=0&count=100")
t_client_ms = (time.perf_counter() - t0) * 1000.0

assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
data = resp.json()

assert data["ok"] is True
assert data["start"] == 0
assert data["count"] == 100
assert data["returned"] == 100
assert data["max_available_frame"] >= 499
assert "0" in data["frames"]
assert "99" in data["frames"]
assert len(data["frames"]["0"]["players"]) == 22
assert "ball" in data["frames"]["0"]
assert "clock" in data["frames"]["0"]
assert "lines" in data["frames"]["0"]
assert "query_time_ms" in data
print(f"F3.1 PASS: start=0, count=100, returned={data['returned']}, query_time_ms={data['query_time_ms']}ms, client_elapsed={t_client_ms:.3f}ms")

# 2. Test F3.3: edge handling start > max_available_frame
resp_edge = client.get("/api/match-center/frames-window?start=10000&count=100")
assert resp_edge.status_code == 200
data_edge = resp_edge.json()
assert data_edge["ok"] is True
assert data_edge["returned"] == 0
assert data_edge["frames"] == {}
assert data_edge["max_available_frame"] >= 499
print(f"F3.3 PASS: start=10000, returned=0, frames={{}}, max_available_frame={data_edge['max_available_frame']}")

# 3. Test BVA: count=0
resp_c0 = client.get("/api/match-center/frames-window?start=10&count=0")
assert resp_c0.status_code == 200
data_c0 = resp_c0.json()
assert data_c0["returned"] == 0
assert data_c0["frames"] == {}
print("BVA count=0 PASS")

# 4. Test BVA: count=1
resp_c1 = client.get("/api/match-center/frames-window?start=10&count=1")
assert resp_c1.status_code == 200
data_c1 = resp_c1.json()
assert data_c1["returned"] == 1
assert "10" in data_c1["frames"]
assert "11" not in data_c1["frames"]
print("BVA count=1 PASS")

# 5. Test BVA: count=1000 (clamp)
resp_c1000 = client.get("/api/match-center/frames-window?start=0&count=1000")
assert resp_c1000.status_code == 200
data_c1000 = resp_c1000.json()
assert data_c1000["returned"] == 500
assert data_c1000["max_available_frame"] == 499
print(f"BVA count=1000 PASS: returned={data_c1000['returned']}")

# 6. Test BVA: start=499 (exact boundary)
resp_s499 = client.get("/api/match-center/frames-window?start=499&count=10")
assert resp_s499.status_code == 200
data_s499 = resp_s499.json()
assert data_s499["returned"] == 1
assert "499" in data_s499["frames"]
print("BVA start=499 PASS")

# 7. Test BVA: start=500 (just past boundary)
resp_s500 = client.get("/api/match-center/frames-window?start=500&count=10")
assert resp_s500.status_code == 200
data_s500 = resp_s500.json()
assert data_s500["returned"] == 0
assert data_s500["frames"] == {}
print("BVA start=500 PASS")

# 8. Test F3.2: 100m-progress
resp_prog = client.get("/api/tracking/100m-progress")
assert resp_prog.status_code == 200
data_prog = resp_prog.json()
required_keys = ["ok", "is_running", "total_frames", "processed_frames", "percent", "fps", "eta_seconds", "eta_formatted", "updated_at"]
for k in required_keys:
    assert k in data_prog, f"Key '{k}' missing from progress response"
print(f"F3.2 PASS: progress keys verified: {list(data_prog.keys())}")
print(f"Progress data: total={data_prog['total_frames']}, processed={data_prog['processed_frames']}, percent={data_prog['percent']}%, running={data_prog['is_running']}")

# 9. Query latency benchmark over 100 requests
latencies = []
for _ in range(100):
    r = client.get("/api/match-center/frames-window?start=0&count=100")
    latencies.append(r.json()["query_time_ms"])

avg_lat = sum(latencies) / len(latencies)
min_lat = min(latencies)
max_lat = max(latencies)
print(f"Latency benchmark (query_time_ms) over 100 requests: avg={avg_lat:.3f}ms, min={min_lat:.3f}ms, max={max_lat:.3f}ms")
assert avg_lat < 1.0, f"Average query latency must be <1.0ms, got {avg_lat:.3f}ms"
print("SUCCESS: Latency is strictly < 1.0 ms!")
