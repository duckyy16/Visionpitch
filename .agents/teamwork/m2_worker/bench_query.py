import sqlite3
import time
import json

db_path = 'outputs/barca_100m_tracking.db'
conn = sqlite3.connect(db_path, timeout=5.0)
conn.execute('PRAGMA journal_mode = WAL;')
conn.execute('PRAGMA synchronous = NORMAL;')
conn.execute('PRAGMA mmap_size = 268435456;')
conn.execute('PRAGMA cache_size = -64000;')
conn.execute('PRAGMA busy_timeout = 5000;')
cursor = conn.cursor()

# Warm up
cursor.execute('SELECT MAX(frame_idx) FROM frames;')
cursor.fetchone()

# Method 1: json.loads dict
times_m1 = []
for _ in range(50):
    t0 = time.perf_counter()
    cursor.execute('SELECT MAX(frame_idx) FROM frames;')
    max_avail = cursor.fetchone()[0] or 0
    cursor.execute('SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;')
    rows = cursor.fetchall()
    frames_dict = {}
    for r in rows:
        frames_dict[str(r[0])] = {
            'players': json.loads(r[1]) if r[1] else [],
            'ball': json.loads(r[2]) if r[2] else None,
            'clock': json.loads(r[3]) if r[3] else {},
            'lines': json.loads(r[4]) if r[4] else None,
        }
    times_m1.append((time.perf_counter() - t0) * 1000.0)

print(f"Method 1 (json.loads dict): min={min(times_m1):.3f}ms, avg={sum(times_m1)/len(times_m1):.3f}ms, max={max(times_m1):.3f}ms")

# Method 2: Direct string concatenation
times_m2 = []
for _ in range(50):
    t0 = time.perf_counter()
    cursor.execute('SELECT MAX(frame_idx) FROM frames;')
    max_avail = cursor.fetchone()[0] or 0
    cursor.execute('SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;')
    rows = cursor.fetchall()
    frame_chunks = []
    for r in rows:
        f_idx = r[0]
        pj = r[1] if r[1] else '[]'
        bj = r[2] if r[2] else 'null'
        cj = r[3] if r[3] else '{}'
        lj = r[4] if r[4] else 'null'
        frame_chunks.append(f'"{f_idx}":{{"players":{pj},"ball":{bj},"clock":{cj},"lines":{lj}}}')
    frames_json_str = ','.join(frame_chunks)
    q_ms = (time.perf_counter() - t0) * 1000.0
    resp_str = f'{{"ok":true,"start":0,"count":100,"returned":{len(rows)},"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},"query_time_ms":{q_ms:.3f}}}'
    total_ms = (time.perf_counter() - t0) * 1000.0
    times_m2.append(total_ms)

print(f"Method 2 (direct string assembly): min={min(times_m2):.3f}ms, avg={sum(times_m2)/len(times_m2):.3f}ms, max={max(times_m2):.3f}ms")

# Verify parsed output matches
parsed_m2 = json.loads(resp_str)
assert len(parsed_m2["frames"]) == 100
assert parsed_m2["ok"] is True
assert "0" in parsed_m2["frames"]
assert "99" in parsed_m2["frames"]
assert len(parsed_m2["frames"]["0"]["players"]) == 22
print("Verification passed! Method 2 output is 100% valid JSON matching contract.")

conn.close()
