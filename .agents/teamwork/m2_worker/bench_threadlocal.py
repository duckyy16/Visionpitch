import sqlite3
import time
import threading

db = 'outputs/barca_100m_tracking.db'
_local = threading.local()

def get_conn():
    conn = getattr(_local, 'conn', None)
    if conn is None:
        conn = sqlite3.connect(db, timeout=5.0, check_same_thread=False)
        conn.execute('PRAGMA journal_mode = WAL;')
        conn.execute('PRAGMA synchronous = NORMAL;')
        conn.execute('PRAGMA mmap_size = 268435456;')
        conn.execute('PRAGMA cache_size = -64000;')
        conn.execute('PRAGMA busy_timeout = 5000;')
        _local.conn = conn
    return conn

# Warm up
get_conn()

times = []
for _ in range(100):
    t0 = time.perf_counter()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute('SELECT MAX(frame_idx) FROM frames;')
    max_row = cur.fetchone()
    max_avail = max_row[0] if max_row and max_row[0] is not None else 0
    cur.execute('SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;')
    rows = cur.fetchall()
    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    frames_json_str = ','.join(frame_chunks)
    q_ms = (time.perf_counter() - t0) * 1000.0
    resp_str = f'{{"ok":true,"start":0,"count":100,"returned":{len(rows)},"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},"query_time_ms":{round(q_ms, 3)}}}'
    t1 = time.perf_counter()
    times.append((t1 - t0) * 1000.0)

print(f"Thread-local cached conn: avg={sum(times)/len(times):.3f}ms, min={min(times):.3f}ms, max={max(times):.3f}ms")
print(f"Under 1.0 ms count: {sum(1 for t in times if t < 1.0)} / {len(times)}")
