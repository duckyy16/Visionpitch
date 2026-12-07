import os, time, sqlite3
from pathlib import Path

os.chdir(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA")

conn = sqlite3.connect("outputs/barca_100m_tracking.db")
conn.execute("PRAGMA journal_mode = WAL;")
conn.execute("PRAGMA synchronous = NORMAL;")
conn.execute("PRAGMA mmap_size = 268435456;")
conn.execute("PRAGMA cache_size = -64000;")
conn.execute("PRAGMA busy_timeout = 5000;")
cur = conn.cursor()

# Warm up
cur.execute("SELECT MAX(frame_idx) FROM frames;")
cur.fetchone()
cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;")
cur.fetchall()

t_max = []
t_query = []
t_format = []
t_total = []

for i in range(100):
    start = (i * 37) % 400
    t0 = time.perf_counter()
    cur.execute("SELECT MAX(frame_idx) FROM frames;")
    max_avail = cur.fetchone()[0]
    t1 = time.perf_counter()
    
    cur.execute(
        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
        (start, start + 100)
    )
    rows = cur.fetchall()
    t2 = time.perf_counter()
    
    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    s = ",".join(frame_chunks)
    t3 = time.perf_counter()
    
    t_max.append((t1 - t0) * 1000.0)
    t_query.append((t2 - t1) * 1000.0)
    t_format.append((t3 - t2) * 1000.0)
    t_total.append((t3 - t0) * 1000.0)

print(f"SELECT MAX avg:   {sum(t_max)/len(t_max):.4f} ms")
print(f"SELECT rows avg:  {sum(t_query)/len(t_query):.4f} ms")
print(f"Format JSON avg:  {sum(t_format)/len(t_format):.4f} ms")
print(f"Total loop avg:   {sum(t_total)/len(t_total):.4f} ms")
print(f"Under 1.0ms count: {sum(1 for x in t_total if x < 1.0)} / {len(t_total)}")
