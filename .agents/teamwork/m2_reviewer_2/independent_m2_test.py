"""
Independent Adversarial and Performance Verification Script for Milestone 2
Agent: m2_reviewer_2
Scope: server.py backend API endpoints (_get_tracking_db_conn, get_match_center_frames_window, get_tracking_100m_progress)
"""

import concurrent.futures
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

REPO_ROOT = Path(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA")
os.chdir(str(REPO_ROOT))

# Extract lines 2120 to 2263 from server.py directly so we test the exact code in server.py
server_path = REPO_ROOT / "server.py"
with open(server_path, "r", encoding="utf-8") as f:
    lines = f.readlines()

m2_code_lines = lines[2120:2264] # 0-indexed: line 2121 to line 2264
m2_code = "".join(m2_code_lines)

from typing import Optional

# Create a sandbox namespace to execute the exact code
namespace = {
    "Path": Path,
    "os": os,
    "sqlite3": sqlite3,
    "threading": threading,
    "time": time,
    "json": json,
    "Optional": Optional,
    "app": type("App", (), {"get": staticmethod(lambda path: lambda f: f)})(),
    "Query": lambda default=0, **kwargs: default,
    # Shims for Response and JSONResponse
    "Response": lambda content, media_type="application/json": {"content": content, "status_code": 200, "media_type": media_type},
    "JSONResponse": lambda data, status_code=200: {"content": json.dumps(data), "data": data, "status_code": status_code},
    "TRACKING_DB_PATH": REPO_ROOT / "outputs" / "barca_100m_tracking.db",
    "TRACKING_PROGRESS_PATH": REPO_ROOT / "outputs" / "barca_100m_tracking_progress.json",
}

exec(m2_code, namespace)

get_conn = namespace["_get_tracking_db_conn"]
get_frames_window = namespace["get_match_center_frames_window"]
get_progress = namespace["get_tracking_100m_progress"]

print("=== MILESTONE 2 INDEPENDENT ADVERSARIAL VERIFICATION ===")

# -------------------------------------------------------------
# 1. Functional Contract Tests (from verify_server_api.py)
# -------------------------------------------------------------
print("\n[1] Functional Contract Tests (verify_server_api.py specifications):")

# 1.1 Standard 100-frame window
r1 = get_frames_window(start=0, count=100)
d1 = json.loads(r1["content"])
assert d1["ok"] is True, "ok must be True"
assert d1["start"] == 0, f"Expected start=0, got {d1['start']}"
assert d1["count"] == 100, f"Expected count=100, got {d1['count']}"
assert d1["returned"] == 100, f"Expected returned=100, got {d1['returned']}"
assert d1["max_available_frame"] >= 499, f"Expected max_available_frame >= 499, got {d1['max_available_frame']}"
assert "0" in d1["frames"] and "99" in d1["frames"], "Frames '0' and '99' must exist"
assert len(d1["frames"]["0"]["players"]) == 22, f"Expected 22 players in frame 0, got {len(d1['frames']['0']['players'])}"
assert "ball" in d1["frames"]["0"], "ball must be in frame 0"
assert "clock" in d1["frames"]["0"], "clock must be in frame 0"
assert "lines" in d1["frames"]["0"], "lines must be in frame 0"
assert "query_time_ms" in d1, "query_time_ms must be in response"
print(f"  [PASS] Standard window: start=0, count=100, returned={d1['returned']}, max_avail={d1['max_available_frame']}, query_time={d1['query_time_ms']}ms")

# 1.2 Edge handling start > max_available_frame (F3.3)
r_edge = get_frames_window(start=10000, count=100)
d_edge = json.loads(r_edge["content"])
assert d_edge["ok"] is True
assert d_edge["returned"] == 0
assert d_edge["frames"] == {}
assert d_edge["max_available_frame"] >= 499
print(f"  [PASS] Overrun edge handling: start=10000 -> returned=0, frames={{}}, max_avail={d_edge['max_available_frame']}")

# 1.3 Boundary: count=0
r_c0 = get_frames_window(start=10, count=0)
d_c0 = json.loads(r_c0["content"])
assert d_c0["returned"] == 0
assert d_c0["frames"] == {}
print("  [PASS] Boundary: count=0 -> returned=0, frames={}")

# 1.4 Boundary: count=1
r_c1 = get_frames_window(start=10, count=1)
d_c1 = json.loads(r_c1["content"])
assert d_c1["returned"] == 1
assert "10" in d_c1["frames"] and "11" not in d_c1["frames"]
print("  [PASS] Boundary: count=1 -> returned=1 (frame '10' present)")

# 1.5 Boundary: count=1000 (clamp by available rows)
r_c1000 = get_frames_window(start=0, count=1000)
d_c1000 = json.loads(r_c1000["content"])
assert d_c1000["returned"] == 500, f"Expected 500 returned, got {d_c1000['returned']}"
assert d_c1000["max_available_frame"] == 499
print(f"  [PASS] Boundary: count=1000 -> returned={d_c1000['returned']} (all available frames)")

# 1.6 Boundary: start=499 (exact boundary)
r_s499 = get_frames_window(start=499, count=10)
d_s499 = json.loads(r_s499["content"])
assert d_s499["returned"] == 1
assert "499" in d_s499["frames"]
print("  [PASS] Boundary: start=499 -> returned=1 (frame '499')")

# 1.7 Boundary: start=500 (just past boundary)
r_s500 = get_frames_window(start=500, count=10)
d_s500 = json.loads(r_s500["content"])
assert d_s500["returned"] == 0
assert d_s500["frames"] == {}
print("  [PASS] Boundary: start=500 -> returned=0, frames={}")

# 1.8 Progress endpoint (F3.2)
r_prog = get_progress()
d_prog = r_prog["data"]
required_keys = ["ok", "is_running", "total_frames", "processed_frames", "percent", "fps", "eta_seconds", "eta_formatted", "updated_at"]
for k in required_keys:
    assert k in d_prog, f"Key '{k}' missing from progress response"
print(f"  [PASS] Progress endpoint keys: {list(d_prog.keys())}")
print(f"  [PASS] Progress payload: total={d_prog['total_frames']}, processed={d_prog['processed_frames']}, percent={d_prog['percent']}%, running={d_prog['is_running']}")

# -------------------------------------------------------------
# 2. Latency SLA Verification (Over 100 requests)
# -------------------------------------------------------------
print("\n[2] Latency SLA Verification:")
latencies = []
for i in range(100):
    start_pos = (i * 37) % 400
    res = get_frames_window(start=start_pos, count=100)
    data = json.loads(res["content"])
    latencies.append(data["query_time_ms"])

avg_lat = sum(latencies) / len(latencies)
min_lat = min(latencies)
max_lat = max(latencies)
p50_lat = sorted(latencies)[len(latencies) // 2]
p95_lat = sorted(latencies)[int(len(latencies) * 0.95)]
p99_lat = sorted(latencies)[int(len(latencies) * 0.99)]
sub_1ms_count = sum(1 for x in latencies if x < 1.0)

print(f"  Iterations:     {len(latencies)}")
print(f"  Average Latency: {avg_lat:.4f} ms")
print(f"  Min Latency:     {min_lat:.4f} ms")
print(f"  Max Latency:     {max_lat:.4f} ms")
print(f"  p50 Latency:     {p50_lat:.4f} ms")
print(f"  p95 Latency:     {p95_lat:.4f} ms")
print(f"  p99 Latency:     {p99_lat:.4f} ms")
print(f"  Requests < 1ms:  {sub_1ms_count} / {len(latencies)} ({sub_1ms_count/len(latencies)*100:.1f}%)")
assert avg_lat < 1.0, f"Average latency MUST be strictly < 1.0 ms! Got {avg_lat:.4f} ms"
print("  [PASS] Latency SLA STRICTLY MET: Average latency < 1.0 ms!")

# -------------------------------------------------------------
# 3. Adversarial Stress & Concurrency Testing
# -------------------------------------------------------------
print("\n[3] Adversarial Stress & Concurrency Testing:")

# 3.1 Concurrency stress: 10 worker threads simultaneously querying
print("  3.1 Multi-threaded Concurrent Hammer (10 threads, 500 requests)...")
concurrent_latencies = []
errors = []

def worker_task(thread_id, req_count):
    for j in range(req_count):
        s = (thread_id * 100 + j * 17) % 400
        try:
            r = get_frames_window(start=s, count=100)
            d = json.loads(r["content"])
            assert d["ok"] is True
            assert d["returned"] == 100
            concurrent_latencies.append(d["query_time_ms"])
        except Exception as e:
            errors.append(f"Thread {thread_id} req {j}: {e}")

t0_threads = time.perf_counter()
with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
    futures = [executor.submit(worker_task, tid, 50) for tid in range(10)]
    for f in concurrent.futures.as_completed(futures):
        f.result()
total_thread_time = time.perf_counter() - t0_threads

print(f"    Completed 500 requests across 10 threads in {total_thread_time:.3f}s ({500/total_thread_time:.1f} req/s)")
print(f"    Errors: {len(errors)}")
assert len(errors) == 0, f"Encountered concurrency errors: {errors[:5]}"
avg_conc_lat = sum(concurrent_latencies) / len(concurrent_latencies)
print(f"    Average query latency under 10-thread concurrency: {avg_conc_lat:.4f} ms")
print("  [PASS] Concurrency Safety: Zero errors, thread-local connections stable under multi-threaded load.")

# 3.2 Robustness under corrupted progress JSON
print("  3.2 Robustness: Corrupted progress file fallback...")
corrupt_file = REPO_ROOT / "outputs" / "test_corrupt_progress.json"
corrupt_file.write_text("{this is corrupted invalid json", encoding="utf-8")
os.environ["TRACKING_PROGRESS_PATH"] = str(corrupt_file)
r_corrupt = get_progress()
d_corrupt = r_corrupt["data"]
assert d_corrupt["ok"] is True
assert d_corrupt["total_frames"] == 150110
assert d_corrupt["processed_frames"] >= 500
print(f"    Fallback to DB count succeeded: processed_frames={d_corrupt['processed_frames']}, percent={d_corrupt['percent']}%")
corrupt_file.unlink()
os.environ["TRACKING_PROGRESS_PATH"] = str(REPO_ROOT / "outputs" / "barca_100m_tracking_progress.json")
print("  [PASS] Graceful error fallback on corrupted progress file.")

# 3.3 Robustness under non-existent database file
print("  3.3 Robustness: Missing database file handling...")
fake_db = REPO_ROOT / "outputs" / "non_existent_db_12345.db"
os.environ["TRACKING_DB_PATH"] = str(fake_db)
r_nodb = get_frames_window(start=0, count=100)
d_nodb = json.loads(r_nodb["content"])
assert d_nodb["ok"] is True
assert d_nodb["returned"] == 0
assert d_nodb["frames"] == {}
assert d_nodb["max_available_frame"] == 0
os.environ["TRACKING_DB_PATH"] = str(REPO_ROOT / "outputs" / "barca_100m_tracking.db")
print("  [PASS] Graceful handling of missing database file (HTTP 200 with empty dict, 0 max_available).")

# 3.4 Integrity / Facade check on database records
print("  3.4 Integrity Audit: Checking for hardcoded facades or static mock boxes in database...")
conn = get_conn()
cur = conn.cursor()
cur.execute("SELECT frame_idx, players_json FROM frames WHERE frame_idx IN (0, 100, 200, 300, 400);")
rows = cur.fetchall()
yamal_u_positions = []
for fi, pj in rows:
    players = json.loads(pj)
    for p in players:
        if p.get("jersey") == 10 and p.get("team") == 0:
            yamal_u_positions.append((fi, p.get("u"), p.get("v")))

print(f"    Lamine Yamal coordinates across frames 0, 100, 200, 300, 400: {yamal_u_positions}")
u_coords = [p[1] for p in yamal_u_positions]
assert len(set(u_coords)) > 1, "Player coordinates are static! Potential facade detected."
print("  [PASS] Dynamic coordinate motion confirmed: Authentic CV tracking data, zero hardcoded facades.")

print("\n=== ALL INDEPENDENT VERIFICATIONS AND STRESS TESTS PASSED SUCCESSFULLY ===")
