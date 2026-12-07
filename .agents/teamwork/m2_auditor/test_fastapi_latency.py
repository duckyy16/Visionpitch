import time
import os
import sys
from pathlib import Path
ROOT_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT_DIR))

import server
from fastapi.testclient import TestClient

client = TestClient(server.app)

# Warm up
for _ in range(10):
    client.get("/api/match-center/frames-window?start=0&count=100")

times_reported = []
times_client = []
for _ in range(100):
    t0 = time.perf_counter()
    r = client.get("/api/match-center/frames-window?start=0&count=100")
    t1 = time.perf_counter()
    data = r.json()
    times_reported.append(data["query_time_ms"])
    times_client.append((t1 - t0) * 1000)

print(f"Reported query_time_ms: avg={sum(times_reported)/len(times_reported):.3f}ms, min={min(times_reported):.3f}ms, max={max(times_reported):.3f}ms")
print(f"Client elapsed time:    avg={sum(times_client)/len(times_client):.3f}ms, min={min(times_client):.3f}ms, max={max(times_client):.3f}ms")
