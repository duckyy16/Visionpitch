import sqlite3
import time
from pathlib import Path

db_path = Path("outputs/barca_100m_tracking.db")
conn = sqlite3.connect(str(db_path), timeout=5.0)
conn.execute("PRAGMA journal_mode = WAL;")
conn.execute("PRAGMA synchronous = NORMAL;")
conn.execute("PRAGMA mmap_size = 268435456;")
conn.execute("PRAGMA cache_size = -64000;")

c = conn.cursor()

# Test 1: group_concat directly in SQLite
sql_gc = """
SELECT count(*), group_concat('"' || frame_idx || '":{"players":' || players_json || ',"ball":' || coalesce(ball_json, 'null') || ',"clock":' || coalesce(clock_json, '{}') || ',"lines":' || coalesce(lines_json, 'null') || '}')
FROM (
    SELECT frame_idx, players_json, ball_json, clock_json, lines_json
    FROM frames
    WHERE frame_idx >= ? AND frame_idx < ?
    ORDER BY frame_idx ASC
);
"""

times_gc = []
for i in range(100):
    start = (i * 37) % 400
    t0 = time.perf_counter()
    c.execute(sql_gc, (start, start + 100))
    row = c.fetchone()
    count = row[0]
    frames_json_str = row[1] or ""
    t1 = time.perf_counter()
    times_gc.append((t1 - t0) * 1000.0)

print(f"group_concat in C: avg={sum(times_gc)/len(times_gc):.4f}ms, min={min(times_gc):.4f}ms, max={max(times_gc):.4f}ms")

# Test 2: 1 column per row in SQLite
sql_1col = """
SELECT '"' || frame_idx || '":{"players":' || players_json || ',"ball":' || coalesce(ball_json, 'null') || ',"clock":' || coalesce(clock_json, '{}') || ',"lines":' || coalesce(lines_json, 'null') || '}'
FROM frames
WHERE frame_idx >= ? AND frame_idx < ?
ORDER BY frame_idx ASC;
"""

times_1col = []
for i in range(100):
    start = (i * 37) % 400
    t0 = time.perf_counter()
    c.execute(sql_1col, (start, start + 100))
    rows = c.fetchall()
    frames_json_str = ",".join([r[0] for r in rows])
    t1 = time.perf_counter()
    times_1col.append((t1 - t0) * 1000.0)

print(f"1-column per row: avg={sum(times_1col)/len(times_1col):.4f}ms, min={min(times_1col):.4f}ms, max={max(times_1col):.4f}ms")
