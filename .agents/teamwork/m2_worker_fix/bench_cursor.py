import sqlite3
import time
from pathlib import Path

db_path = Path("outputs/barca_100m_tracking.db")
conn = sqlite3.connect(str(db_path), timeout=5.0)
conn.execute("PRAGMA journal_mode = WAL;")
conn.execute("PRAGMA synchronous = NORMAL;")
conn.execute("PRAGMA mmap_size = 268435456;")
conn.execute("PRAGMA cache_size = -64000;")

# 1. new cursor every time
times_new_cur = []
for i in range(100):
    start = 0
    count = 100
    cur = conn.cursor()
    t0 = time.perf_counter()
    cur.execute(
        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
        (start, start + count),
    )
    rows = cur.fetchall()
    t1 = time.perf_counter()
    cur.close()
    times_new_cur.append((t1 - t0) * 1000.0)

print(f"New cursor: avg={sum(times_new_cur)/len(times_new_cur):.4f}ms, min={min(times_new_cur):.4f}ms, max={max(times_new_cur):.4f}ms")

# 2. execute only (without fetchall)
times_exec_only = []
cur = conn.cursor()
for i in range(100):
    start = 0
    count = 100
    t0 = time.perf_counter()
    cur.execute(
        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
        (start, start + count),
    )
    t1 = time.perf_counter()
    rows = cur.fetchall()
    times_exec_only.append((t1 - t0) * 1000.0)

print(f"Execute only: avg={sum(times_exec_only)/len(times_exec_only):.4f}ms, min={min(times_exec_only):.4f}ms, max={max(times_exec_only):.4f}ms")

# 3. cached cursor execute + fetchall
times_cached_cur = []
for i in range(100):
    start = 0
    count = 100
    t0 = time.perf_counter()
    cur.execute(
        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
        (start, start + count),
    )
    rows = cur.fetchall()
    t1 = time.perf_counter()
    times_cached_cur.append((t1 - t0) * 1000.0)

print(f"Cached cursor: avg={sum(times_cached_cur)/len(times_cached_cur):.4f}ms, min={min(times_cached_cur):.4f}ms, max={max(times_cached_cur):.4f}ms")
