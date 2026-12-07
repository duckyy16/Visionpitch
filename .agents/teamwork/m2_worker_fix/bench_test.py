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
c.execute("SELECT MAX(frame_idx) FROM frames;")
print("Max frame in DB:", c.fetchone()[0])

query_times = []
format_times = []
total_times = []

for i in range(100):
    start = (i * 37) % 400
    count = 100
    t0 = time.perf_counter()
    c.execute(
        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
        (start, start + count),
    )
    rows = c.fetchall()
    t1 = time.perf_counter()
    chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] or "null"},"clock":{r[3] or "{}"},"lines":{r[4] or "null"}}}'
        for r in rows
    ]
    frames_str = ",".join(chunks)
    t2 = time.perf_counter()

    query_times.append((t1 - t0) * 1000)
    format_times.append((t2 - t1) * 1000)
    total_times.append((t2 - t0) * 1000)

print(f"Query only: avg={sum(query_times)/len(query_times):.4f}ms, min={min(query_times):.4f}ms, max={max(query_times):.4f}ms")
print(f"Format only: avg={sum(format_times)/len(format_times):.4f}ms, min={min(format_times):.4f}ms, max={max(format_times):.4f}ms")
print(f"Total (query+format): avg={sum(total_times)/len(total_times):.4f}ms, min={min(total_times):.4f}ms, max={max(total_times):.4f}ms")
