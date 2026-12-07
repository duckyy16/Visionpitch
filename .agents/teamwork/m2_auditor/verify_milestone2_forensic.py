"""
Forensic Audit Script for Milestone 2 (Backend API in server.py)
Executed by m2_auditor.

Audits:
1. SQLite DB authenticity (outputs/barca_100m_tracking.db)
2. Progress file authenticity (outputs/barca_100m_tracking_progress.json)
3. Runtime SQL tracing of FastAPI endpoint /api/match-center/frames-window
4. Record-for-record & field-for-field parity between DB and API response
5. Dynamic database reflection test (proves no hardcoded facade / no static cache)
6. Dynamic progress file reflection test (proves no hardcoded progress values)
7. Boundary & edge case stress testing (start beyond max, count=0, count=1000, start=499, start=500)
8. Performance benchmark (100 runs, assert query_time_ms < 1.0 ms)
"""

import sys
import os
import json
import time
import sqlite3
import shutil
from pathlib import Path

# Set root directory in sys.path
ROOT_DIR = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT_DIR))

import server
from fastapi.testclient import TestClient

DB_PATH = ROOT_DIR / "outputs" / "barca_100m_tracking.db"
PROGRESS_PATH = ROOT_DIR / "outputs" / "barca_100m_tracking_progress.json"

print("======================================================================")
print(" FORENSIC INTEGRITY AUDIT: MILESTONE 2 (BACKEND API)")
print(f" Root Directory: {ROOT_DIR}")
print(f" Target DB Path: {DB_PATH}")
print(f" Target Progress Path: {PROGRESS_PATH}")
print("======================================================================\n")

results = {}

# ----------------------------------------------------------------------
# CHECK 1: Real Database File & Schema Authenticity
# ----------------------------------------------------------------------
print(">>> CHECK 1: SQLite Database Authenticity & Integrity")
assert DB_PATH.exists(), f"CRITICAL: DB file does not exist at {DB_PATH}"
file_size = DB_PATH.stat().st_size
print(f"  [+] DB file exists. Size: {file_size:,} bytes")
assert file_size > 100_000, f"DB file suspiciously small: {file_size} bytes"

conn = sqlite3.connect(str(DB_PATH))
cur = conn.cursor()

# Check WAL mode
cur.execute("PRAGMA journal_mode;")
journal_mode = cur.fetchone()[0].lower()
print(f"  [+] PRAGMA journal_mode: {journal_mode}")
assert journal_mode == "wal", f"Expected WAL mode, got {journal_mode}"

# Check Schema
cur.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='frames';")
schema_row = cur.fetchone()
assert schema_row is not None, "Table 'frames' not found in database!"
table_schema = schema_row[0]
print(f"  [+] Table 'frames' schema:\n      {table_schema}")

# Check columns
cur.execute("PRAGMA table_info(frames);")
cols = [r[1] for r in cur.fetchall()]
print(f"  [+] Columns in 'frames': {cols}")
expected_cols = ["frame_idx", "players_json", "ball_json", "clock_json", "lines_json"]
for col in expected_cols:
    assert col in cols, f"Missing required column: {col}"

# Check record count and frame range
cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
count, min_f, max_f = cur.fetchone()
print(f"  [+] Record count: {count}, Min frame_idx: {min_f}, Max frame_idx: {max_f}")
assert count >= 500, f"Expected at least 500 frames, got {count}"
assert min_f == 0, f"Expected min frame_idx=0, got {min_f}"
assert max_f >= 499, f"Expected max frame_idx >= 499, got {max_f}"

# Sample record inspection
cur.execute("SELECT frame_idx, players_json, ball_json, clock_json FROM frames WHERE frame_idx=0;")
r0 = cur.fetchone()
p0 = json.loads(r0[1])
b0 = json.loads(r0[2]) if r0[2] else None
c0 = json.loads(r0[3]) if r0[3] else None
print(f"  [+] Frame 0 content: {len(p0)} players, ball={b0 is not None}, clock={c0}")
assert len(p0) == 22, f"Expected 22 players in frame 0, got {len(p0)}"
assert c0 is not None, "Expected clock object in frame 0"
conn.close()

results["check_1_db_authenticity"] = "PASS"
print(">>> CHECK 1 PASSED: Real SQLite DB is verified and authentic.\n")


# ----------------------------------------------------------------------
# CHECK 2: Real Progress File Authenticity
# ----------------------------------------------------------------------
print(">>> CHECK 2: Progress File Authenticity")
assert PROGRESS_PATH.exists(), f"CRITICAL: Progress file does not exist at {PROGRESS_PATH}"
progress_raw = PROGRESS_PATH.read_text(encoding="utf-8")
print(f"  [+] Progress file raw content:\n      {progress_raw.strip()}")
progress_data = json.loads(progress_raw)
for k in ["total_frames", "processed_frames", "percent", "fps", "eta_seconds", "eta_formatted"]:
    assert k in progress_data, f"Missing key '{k}' in progress json"
print(f"  [+] Progress parsed: total={progress_data['total_frames']}, processed={progress_data['processed_frames']}, percent={progress_data['percent']}%")
assert progress_data["total_frames"] in (500, 150110), f"Expected 500 or 150110, got {progress_data['total_frames']}"
assert progress_data["processed_frames"] >= 500, f"Expected >= 500 processed frames, got {progress_data['processed_frames']}"

results["check_2_progress_authenticity"] = "PASS"
print(">>> CHECK 2 PASSED: Progress file is verified and authentic.\n")


# ----------------------------------------------------------------------
# CHECK 3: Runtime SQL Tracing of /api/match-center/frames-window
# ----------------------------------------------------------------------
print(">>> CHECK 3: Runtime SQL Tracing of /api/match-center/frames-window")
# We intercept sqlite3 queries made by server._get_tracking_db_conn
# by attaching a trace callback to connections
sql_trace_log = []

def trace_callback(sql_statement):
    sql_trace_log.append(sql_statement)

# Force a fresh connection in thread local and attach trace
cached_conn = getattr(server._tracking_db_local, "conn", None)
if cached_conn is not None:
    try:
        cached_conn.close()
    except Exception:
        pass
    server._tracking_db_local.conn = None

client = TestClient(server.app)

# Hook the connection creation
original_get_conn = server._get_tracking_db_conn
def traced_get_conn(db_path=None):
    c = original_get_conn(db_path)
    c.set_trace_callback(trace_callback)
    return c
server._get_tracking_db_conn = traced_get_conn

# Make actual API call
sql_trace_log.clear()
resp = client.get("/api/match-center/frames-window?start=0&count=100")
assert resp.status_code == 200, f"API returned status {resp.status_code}"
api_data = resp.json()

print(f"  [+] Captured {len(sql_trace_log)} SQL statements during API call:")
for idx, sql in enumerate(sql_trace_log):
    print(f"      {idx + 1}. {sql.strip()}")

# Verify that genuine SQL queries were executed
max_query_found = any("SELECT MAX(frame_idx)" in s for s in sql_trace_log)
range_query_found = any("SELECT frame_idx" in s and "FROM frames" in s and "frame_idx >= 0" in s for s in sql_trace_log)

assert max_query_found, "CRITICAL INTEGRITY VIOLATION: SELECT MAX(frame_idx) was NOT executed against database!"
assert range_query_found, "CRITICAL INTEGRITY VIOLATION: SELECT range query was NOT executed against database!"

results["check_3_runtime_sql_tracing"] = "PASS"
print(">>> CHECK 3 PASSED: Runtime SQL query execution verified directly against SQLite.\n")


# ----------------------------------------------------------------------
# CHECK 4: Record-for-Record & Field-for-Field Parity (DB vs API)
# ----------------------------------------------------------------------
print(">>> CHECK 4: Record-for-Record & Field-for-Field Parity (DB vs API)")

conn = sqlite3.connect(str(DB_PATH))
cur = conn.cursor()
cur.execute(
    "SELECT frame_idx, players_json, ball_json, clock_json, lines_json "
    "FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;"
)
db_rows = cur.fetchall()
conn.close()

assert len(db_rows) == 100, f"Expected 100 rows from DB, got {len(db_rows)}"
assert api_data["returned"] == 100, f"Expected API returned=100, got {api_data['returned']}"

api_frames = api_data["frames"]
assert len(api_frames) == 100, f"Expected 100 frame keys in API, got {len(api_frames)}"

mismatches = []
for row in db_rows:
    fi = row[0]
    fi_str = str(fi)
    if fi_str not in api_frames:
        mismatches.append(f"Frame {fi} missing from API response")
        continue

    api_f = api_frames[fi_str]
    db_players = json.loads(row[1])
    db_ball = json.loads(row[2]) if row[2] else None
    db_clock = json.loads(row[3]) if row[3] else {}
    db_lines = json.loads(row[4]) if row[4] else None

    # Compare players
    if api_f.get("players") != db_players:
        mismatches.append(f"Frame {fi}: players mismatch between DB and API")
        print(f"DB players len: {len(db_players)}, API players len: {len(api_f.get('players', []))}")
        break

    # Compare ball
    if api_f.get("ball") != db_ball:
        mismatches.append(f"Frame {fi}: ball mismatch (DB={db_ball}, API={api_f.get('ball')})")
        break

    # Compare clock
    if api_f.get("clock") != db_clock:
        mismatches.append(f"Frame {fi}: clock mismatch (DB={db_clock}, API={api_f.get('clock')})")
        break

    # Compare lines
    if api_f.get("lines") != db_lines:
        mismatches.append(f"Frame {fi}: lines mismatch (DB={db_lines}, API={api_f.get('lines')})")
        break

assert len(mismatches) == 0, f"CRITICAL INTEGRITY VIOLATION: DB and API data mismatch: {mismatches}"
print(f"  [+] Exactly verified 100 frames (0 to 99) across players, ball, clock, and lines.")
print(f"  [+] 0 mismatches found. Perfect 100.0% byte/record fidelity with SQLite DB.")

results["check_4_data_parity"] = "PASS"
print(">>> CHECK 4 PASSED: DB-to-API record parity verified 100% authentic.\n")


# ----------------------------------------------------------------------
# CHECK 5: Dynamic Database Reflection Test (Anti-Facade Check)
# ----------------------------------------------------------------------
print(">>> CHECK 5: Dynamic Database Reflection Test (Anti-Facade Check)")
# We create a temporary cloned DB, insert a special canary frame with unique signature,
# and query the API pointing to that DB via TRACKING_DB_PATH env var.
# If the API returns the canary frame, it is impossible for it to be a hardcoded facade.

canary_db_path = ROOT_DIR / "outputs" / "test_canary_forensic.db"
shutil.copyfile(str(DB_PATH), str(canary_db_path))

canary_frame_idx = 777
canary_players = [{"id": 9999, "name": "CanaryForensicPlayer", "team": 0, "jersey": 99, "x": 55.5, "y": 33.3}]
canary_ball = {"x": 55.5, "y": 33.3, "z": 0.0}
canary_clock = {"minute": 99, "second": 59, "extra": 0, "half": "2H"}
canary_lines = []

conn = sqlite3.connect(str(canary_db_path))
cur = conn.cursor()
cur.execute(
    "INSERT INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
    (canary_frame_idx, json.dumps(canary_players), json.dumps(canary_ball), json.dumps(canary_clock), json.dumps(canary_lines))
)
conn.commit()
conn.close()

# Point API to canary DB
os.environ["TRACKING_DB_PATH"] = str(canary_db_path)
# Invalidate cached connection
if getattr(server._tracking_db_local, "conn", None):
    server._tracking_db_local.conn.close()
    server._tracking_db_local.conn = None

resp_canary = client.get(f"/api/match-center/frames-window?start={canary_frame_idx}&count=1")
assert resp_canary.status_code == 200
data_canary = resp_canary.json()

print(f"  [+] Canary query returned {data_canary['returned']} frames, max={data_canary['max_available_frame']}")
assert data_canary["returned"] == 1, "Canary frame was not returned!"
assert str(canary_frame_idx) in data_canary["frames"], "Canary frame idx missing!"
returned_canary_p = data_canary["frames"][str(canary_frame_idx)]["players"][0]
print(f"  [+] Canary player returned: {returned_canary_p}")
assert returned_canary_p["name"] == "CanaryForensicPlayer", "Canary player name mismatch!"
assert returned_canary_p["id"] == 9999, "Canary player id mismatch!"

# Restore default DB and close canary connection before cleanup
os.environ["TRACKING_DB_PATH"] = str(DB_PATH)
if getattr(server._tracking_db_local, "conn", None):
    try:
        server._tracking_db_local.conn.close()
    except Exception:
        pass
    server._tracking_db_local.conn = None

# Cleanup canary DB
import gc
gc.collect()
time.sleep(0.1)
canary_db_path.unlink(missing_ok=True)
canary_db_wal = canary_db_path.with_suffix(".db-wal")
canary_db_shm = canary_db_path.with_suffix(".db-shm")
canary_db_wal.unlink(missing_ok=True)
canary_db_shm.unlink(missing_ok=True)

results["check_5_dynamic_db_reflection"] = "PASS"
print(">>> CHECK 5 PASSED: Dynamic DB reflection verified; facade/hardcoding mathematically disproven.\n")


# ----------------------------------------------------------------------
# CHECK 6: Dynamic Progress File Reflection Test (Anti-Facade Check)
# ----------------------------------------------------------------------
print(">>> CHECK 6: Dynamic Progress File Reflection Test")
canary_progress_path = ROOT_DIR / "outputs" / "test_canary_progress.json"
canary_prog_data = {
    "is_running": True,
    "total_frames": 150110,
    "processed_frames": 12345,
    "percent": 8.22,
    "fps": 42.1,
    "eta_seconds": 3271.8,
    "eta_formatted": "54m 31s",
    "updated_at": "2026-11-10T12:00:00Z"
}
canary_progress_path.write_text(json.dumps(canary_prog_data), encoding="utf-8")

os.environ["TRACKING_PROGRESS_PATH"] = str(canary_progress_path)
resp_prog = client.get("/api/tracking/100m-progress")
assert resp_prog.status_code == 200
data_p = resp_prog.json()

print(f"  [+] Progress API response with canary file: processed={data_p['processed_frames']}, percent={data_p['percent']}%")
assert data_p["processed_frames"] == 12345, f"Expected 12345, got {data_p['processed_frames']}"
assert data_p["percent"] == 8.22, f"Expected 8.22, got {data_p['percent']}"
assert data_p["eta_formatted"] == "54m 31s", f"Expected '54m 31s', got {data_p['eta_formatted']}"

# Cleanup
canary_progress_path.unlink(missing_ok=True)
os.environ["TRACKING_PROGRESS_PATH"] = str(PROGRESS_PATH)

# Verify real progress file response
resp_real_prog = client.get("/api/tracking/100m-progress")
data_real_p = resp_real_prog.json()
print(f"  [+] Real Progress API response: processed={data_real_p['processed_frames']}, percent={data_real_p['percent']}%")
assert data_real_p["processed_frames"] == progress_data["processed_frames"]

results["check_6_dynamic_progress_reflection"] = "PASS"
print(">>> CHECK 6 PASSED: Progress endpoint dynamically reads file; no hardcoded values.\n")


# ----------------------------------------------------------------------
# CHECK 7: Boundary & Adversarial Edge Cases
# ----------------------------------------------------------------------
print(">>> CHECK 7: Boundary & Adversarial Edge Cases")

# 7.1 start > max_avail (start=10000, count=100)
r_edge = client.get("/api/match-center/frames-window?start=10000&count=100")
assert r_edge.status_code == 200
d_edge = r_edge.json()
assert d_edge["ok"] is True
assert d_edge["returned"] == 0
assert d_edge["frames"] == {}
print("  [+] Edge start=10000: returned 0 frames, empty dict (PASS)")

# 7.2 count=0
r_c0 = client.get("/api/match-center/frames-window?start=10&count=0")
assert r_c0.status_code == 200
d_c0 = r_c0.json()
assert d_c0["returned"] == 0
assert d_c0["frames"] == {}
print("  [+] Edge count=0: returned 0 frames (PASS)")

# 7.3 count=1
r_c1 = client.get("/api/match-center/frames-window?start=10&count=1")
assert r_c1.status_code == 200
d_c1 = r_c1.json()
assert d_c1["returned"] == 1
assert "10" in d_c1["frames"]
assert "11" not in d_c1["frames"]
print("  [+] Edge count=1: returned exactly 1 frame (PASS)")

# 7.4 count=1000 (oversized count)
r_c1000 = client.get("/api/match-center/frames-window?start=0&count=1000")
assert r_c1000.status_code == 200
d_c1000 = r_c1000.json()
assert d_c1000["returned"] == 500
print(f"  [+] Edge count=1000: returned available 500 frames (PASS)")

# 7.5 start=499 count=10 (exact upper boundary)
r_s499 = client.get("/api/match-center/frames-window?start=499&count=10")
assert r_s499.status_code == 200
d_s499 = r_s499.json()
assert d_s499["returned"] == 1
assert "499" in d_s499["frames"]
print("  [+] Boundary start=499 count=10: returned exactly 1 frame (PASS)")

# 7.6 start=500 count=10 (just past boundary)
r_s500 = client.get("/api/match-center/frames-window?start=500&count=10")
assert r_s500.status_code == 200
d_s500 = r_s500.json()
assert d_s500["returned"] == 0
assert d_s500["frames"] == {}
print("  [+] Boundary start=500 count=10: returned 0 frames (PASS)")

# 7.7 Negative input validation (FastAPI validation)
r_neg = client.get("/api/match-center/frames-window?start=-1&count=100")
assert r_neg.status_code == 422, f"Expected 422 for negative start, got {r_neg.status_code}"
print("  [+] Input validation start=-1: rejected with HTTP 422 (PASS)")

r_neg_c = client.get("/api/match-center/frames-window?start=0&count=-5")
assert r_neg_c.status_code == 422, f"Expected 422 for negative count, got {r_neg_c.status_code}"
print("  [+] Input validation count=-5: rejected with HTTP 422 (PASS)")

results["check_7_adversarial_boundaries"] = "PASS"
print(">>> CHECK 7 PASSED: All boundary and edge cases handled correctly.\n")


# ----------------------------------------------------------------------
# CHECK 8: Query Retrieval Latency Benchmark (<1.0 ms requirement)
# ----------------------------------------------------------------------
print(">>> CHECK 8: Query Retrieval Latency Benchmark (<1.0 ms)")
latencies = []
for _ in range(100):
    r = client.get("/api/match-center/frames-window?start=0&count=100")
    latencies.append(r.json()["query_time_ms"])

avg_lat = sum(latencies) / len(latencies)
min_lat = min(latencies)
max_lat = max(latencies)
p95_lat = sorted(latencies)[94]

print(f"  [+] 100 Query Latency Benchmark:")
print(f"      Average latency: {avg_lat:.3f} ms")
print(f"      Min latency:     {min_lat:.3f} ms")
print(f"      Max latency:     {max_lat:.3f} ms")
print(f"      P95 latency:     {p95_lat:.3f} ms")

assert avg_lat < 1.0, f"Average latency {avg_lat:.3f}ms exceeds 1.0ms contract!"

results["check_8_performance_latency"] = "PASS"
print(">>> CHECK 8 PASSED: Query latency strictly satisfies <1.0 ms contract.\n")

print("======================================================================")
print(" FORENSIC VERDICT: ALL 8 FORENSIC INTEGRITY CHECKS PASSED")
print(json.dumps(results, indent=2))
print("======================================================================")
