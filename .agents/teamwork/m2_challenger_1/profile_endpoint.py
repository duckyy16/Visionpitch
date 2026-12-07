import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import time
import os
import server
import sqlite3

db_path = Path(os.environ.get("TRACKING_DB_PATH", str(server.TRACKING_DB_PATH)))

times_env = []
times_get_conn = []
times_max = []
times_edge_check = []
times_query = []
times_format = []
times_resp_str = []

for _ in range(100):
    t0 = time.perf_counter()
    
    t_a = time.perf_counter()
    dp = Path(os.environ.get("TRACKING_DB_PATH", str(server.TRACKING_DB_PATH)))
    exists = dp.exists()
    t_b = time.perf_counter()
    times_env.append((t_b - t_a) * 1000.0)

    conn = server._get_tracking_db_conn(dp)
    cursor = conn.cursor()
    t_c = time.perf_counter()
    times_get_conn.append((t_c - t_b) * 1000.0)

    cursor.execute("SELECT MAX(frame_idx) FROM frames;")
    max_row = cursor.fetchone()
    max_avail = max_row[0] if max_row and max_row[0] is not None else 0
    t_d = time.perf_counter()
    times_max.append((t_d - t_c) * 1000.0)

    start = 0
    count = 100
    if start > max_avail or count == 0:
        pass
    t_e = time.perf_counter()
    times_edge_check.append((t_e - t_d) * 1000.0)

    cursor.execute(
        """
        SELECT frame_idx, players_json, ball_json, clock_json, lines_json
        FROM frames
        WHERE frame_idx >= ? AND frame_idx < ?
        ORDER BY frame_idx ASC;
        """,
        (start, start + count),
    )
    rows = cursor.fetchall()
    t_f = time.perf_counter()
    times_query.append((t_f - t_e) * 1000.0)

    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    frames_json_str = ",".join(frame_chunks)
    t_g = time.perf_counter()
    times_format.append((t_g - t_f) * 1000.0)

    query_ms = (time.perf_counter() - t0) * 1000.0
    resp_str = (
        f'{{"ok":true,"start":{start},"count":{count},"returned":{len(rows)},'
        f'"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},'
        f'"query_time_ms":{round(query_ms, 3)}}}'
    )
    t_h = time.perf_counter()
    times_resp_str.append((t_h - t_g) * 1000.0)

print(f"Env & exists avg:      {sum(times_env)/len(times_env):.4f} ms")
print(f"Get conn avg:          {sum(times_get_conn)/len(times_get_conn):.4f} ms")
print(f"SELECT MAX avg:        {sum(times_max)/len(times_max):.4f} ms")
print(f"Edge check avg:        {sum(times_edge_check)/len(times_edge_check):.4f} ms")
print(f"SELECT rows avg:       {sum(times_query)/len(times_query):.4f} ms")
print(f"Format JSON chunks avg:{sum(times_format)/len(times_format):.4f} ms")
print(f"Resp string avg:       {sum(times_resp_str)/len(times_resp_str):.4f} ms")
total = sum(times_env) + sum(times_get_conn) + sum(times_max) + sum(times_edge_check) + sum(times_query) + sum(times_format) + sum(times_resp_str)
print(f"Total simulated avg:   {total/len(times_env):.4f} ms")
