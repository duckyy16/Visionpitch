import time
import os
import sys
import json
from pathlib import Path
ROOT_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT_DIR))

import server

# Warm up
for _ in range(5):
    server.get_match_center_frames_window(0, 100)

times = []
for _ in range(100):
    resp = server.get_match_center_frames_window(0, 100)
    data = json.loads(resp.body)
    times.append(data["query_time_ms"])

print(f"Direct function call query_time_ms: avg={sum(times)/len(times):.3f}ms, min={min(times):.3f}ms, max={max(times):.3f}ms")
print(f"Under 1.0 ms count: {sum(1 for t in times if t < 1.0)} / {len(times)}")
