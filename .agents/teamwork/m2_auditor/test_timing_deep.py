import time
import os
import sys
from pathlib import Path
ROOT_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT_DIR))

import server
from fastapi.testclient import TestClient

# Let's inspect what happens in each line of the actual endpoint function
import inspect

func = server.get_match_center_frames_window
print("Function source lines:")
print(inspect.getsource(func))

# Let's instrument the endpoint function temporarily to print microsecond timings
orig_func = server.get_match_center_frames_window

timings = {"t_stat": [], "t_conn": [], "t_max": [], "t_query": [], "t_fetch": [], "t_fmt": [], "t_total": []}

def profiled_endpoint(start=0, count=100):
    t0 = time.perf_counter()
    db_path = Path(os.environ.get("TRACKING_DB_PATH", str(server.TRACKING_DB_PATH)))
    
    t1 = time.perf_counter()
    exists = db_path.exists()
    t2 = time.perf_counter()
    
    conn = server._get_tracking_db_conn(db_path)
    cursor = conn.cursor()
    t3 = time.perf_counter()
    
    cursor.execute("SELECT MAX(frame_idx) FROM frames;")
    max_row = cursor.fetchone()
    max_avail = max_row[0] if max_row and max_row[0] is not None else 0
    t4 = time.perf_counter()
    
    cursor.execute(
        """
        SELECT frame_idx, players_json, ball_json, clock_json, lines_json
        FROM frames
        WHERE frame_idx >= ? AND frame_idx < ?
        ORDER BY frame_idx ASC;
        """,
        (start, start + count),
    )
    t5 = time.perf_counter()
    
    rows = cursor.fetchall()
    t6 = time.perf_counter()
    
    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    frames_json_str = ",".join(frame_chunks)
    t7 = time.perf_counter()
    
    timings["t_stat"].append((t2 - t1) * 1000)
    timings["t_conn"].append((t3 - t2) * 1000)
    timings["t_max"].append((t4 - t3) * 1000)
    timings["t_query"].append((t5 - t4) * 1000)
    timings["t_fetch"].append((t6 - t5) * 1000)
    timings["t_fmt"].append((t7 - t6) * 1000)
    timings["t_total"].append((t7 - t0) * 1000)
    
    resp_str = (
        f'{{"ok":true,"start":{start},"count":{count},"returned":{len(rows)},'
        f'"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},'
        f'"query_time_ms":{round((t7-t0)*1000, 3)}}}'
    )
    return server.Response(content=resp_str, media_type="application/json")

server.app.dependency_overrides = {}
for route in server.app.routes:
    if getattr(route, "path", None) == "/api/match-center/frames-window":
        route.endpoint = profiled_endpoint

client = TestClient(server.app)

# Warm up
for _ in range(5):
    client.get("/api/match-center/frames-window?start=0&count=100")

timings = {k: [] for k in timings}

for _ in range(50):
    client.get("/api/match-center/frames-window?start=0&count=100")

for k, v in timings.items():
    print(f"{k:10s}: avg={sum(v)/len(v):.3f}ms, min={min(v):.3f}ms, max={max(v):.3f}ms")
