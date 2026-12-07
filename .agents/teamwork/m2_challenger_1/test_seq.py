import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import time
import server
from fastapi.testclient import TestClient

client = TestClient(server.app)

# Let's inspect what thread names/IDs are running
from fastapi import Request
import threading

# Let's measure with a single request first
r = client.get("/api/match-center/frames-window?start=0&count=100")
print("First call:", r.json()["query_time_ms"])

for i in range(10):
    r = client.get("/api/match-center/frames-window?start=0&count=100")
    print(f"Call {i+1}: {r.json()['query_time_ms']} ms")
