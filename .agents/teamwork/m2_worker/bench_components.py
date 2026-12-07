import sqlite3
import time
import json

db_path = 'outputs/barca_100m_tracking.db'
conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
conn.execute('PRAGMA journal_mode = WAL;')
conn.execute('PRAGMA synchronous = NORMAL;')
conn.execute('PRAGMA mmap_size = 268435456;')
conn.execute('PRAGMA cache_size = -64000;')
conn.execute('PRAGMA busy_timeout = 5000;')

# Warm up
cursor = conn.cursor()
cursor.execute('SELECT MAX(frame_idx) FROM frames;')
cursor.fetchone()

# Measure individual components
t_max_list = []
t_select_list = []
t_str_list = []
total_list = []

for _ in range(100):
    t0 = time.perf_counter()
    cursor.execute('SELECT MAX(frame_idx) FROM frames;')
    max_row = cursor.fetchone()
    max_avail = max_row[0] if max_row and max_row[0] is not None else 0
    t1 = time.perf_counter()

    cursor.execute('SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;')
    rows = cursor.fetchall()
    t2 = time.perf_counter()

    # Optimized string assembly: list comprehension with f-string or string template
    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    frames_json_str = ','.join(frame_chunks)
    q_ms = (t2 - t0) * 1000.0  # query time (database time)
    # Total time including serialization:
    resp_str = f'{{"ok":true,"start":0,"count":100,"returned":{len(rows)},"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},"query_time_ms":{q_ms:.3f}}}'
    t3 = time.perf_counter()

    t_max_list.append((t1 - t0) * 1000.0)
    t_select_list.append((t2 - t1) * 1000.0)
    t_str_list.append((t3 - t2) * 1000.0)
    total_list.append((t3 - t0) * 1000.0)

print(f"MAX query: min={min(t_max_list):.3f}ms, avg={sum(t_max_list)/len(t_max_list):.3f}ms")
print(f"SELECT rows: min={min(t_select_list):.3f}ms, avg={sum(t_select_list)/len(t_select_list):.3f}ms")
print(f"String formatting: min={min(t_str_list):.3f}ms, avg={sum(t_str_list)/len(t_str_list):.3f}ms")
print(f"Database query_ms: min={min([m for m in total_list]):.3f}ms, avg={sum(total_list)/len(total_list):.3f}ms, max={max(total_list):.3f}ms")
print(f"Pure DB query_time_ms (t2 - t0): avg={sum(t_max_list + t_select_list)/(2*len(t_max_list)):.3f}ms")
