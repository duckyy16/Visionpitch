import time
import sqlite3
import os
import threading
from pathlib import Path

db_path = Path("outputs/barca_100m_tracking.db")

_tracking_db_local = threading.local()

def _get_tracking_db_conn(db_path):
    cached_conn = getattr(_tracking_db_local, "conn", None)
    if cached_conn is not None:
        return cached_conn
    conn = sqlite3.connect(str(db_path), timeout=5.0, check_same_thread=False)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    _tracking_db_local.conn = conn
    return conn

conn = _get_tracking_db_conn(db_path)

# Breakdown benchmark
t_get_conn = []
t_max = []
t_select = []
t_fetchall = []
t_str_build = []
t_total = []

for _ in range(100):
    t0 = time.perf_counter()
    
    t_a = time.perf_counter()
    c = _get_tracking_db_conn(db_path)
    cur = c.cursor()
    t_b = time.perf_counter()
    
    cur.execute("SELECT MAX(frame_idx) FROM frames;")
    max_row = cur.fetchone()
    max_avail = max_row[0]
    t_c = time.perf_counter()
    
    cur.execute(
        """
        SELECT frame_idx, players_json, ball_json, clock_json, lines_json
        FROM frames
        WHERE frame_idx >= ? AND frame_idx < ?
        ORDER BY frame_idx ASC;
        """,
        (0, 100),
    )
    t_d = time.perf_counter()
    rows = cur.fetchall()
    t_e = time.perf_counter()
    
    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    frames_json_str = ",".join(frame_chunks)
    t_f = time.perf_counter()
    
    t_get_conn.append((t_b - t_a) * 1000)
    t_max.append((t_c - t_b) * 1000)
    t_select.append((t_d - t_c) * 1000)
    t_fetchall.append((t_e - t_d) * 1000)
    t_str_build.append((t_f - t_e) * 1000)
    t_total.append((t_f - t0) * 1000)

print(f"conn+cursor: avg={sum(t_get_conn)/100:.3f}ms")
print(f"SELECT MAX:  avg={sum(t_max)/100:.3f}ms")
print(f"execute:     avg={sum(t_select)/100:.3f}ms")
print(f"fetchall:    avg={sum(t_fetchall)/100:.3f}ms")
print(f"str build:   avg={sum(t_str_build)/100:.3f}ms")
print(f"TOTAL:       avg={sum(t_total)/100:.3f}ms")
