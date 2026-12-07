import concurrent.futures
import sqlite3
import time
from pathlib import Path
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import server
from fastapi.testclient import TestClient

db_path = server.TRACKING_DB_PATH
print(f"Tracking DB: {db_path}, exists: {db_path.exists()}")

# Diagnostic 1: Pure SQLite without FastAPI/TestClient
def bench_sqlite(n_threads, n_reqs):
    t_conn = []
    t_max = []
    t_query = []
    t_format = []

    def task(req_count):
        conn = server._get_tracking_db_conn(db_path)
        cur = conn.cursor()
        for i in range(req_count):
            start = (i * 37) % 400
            
            t0 = time.perf_counter()
            cur.execute("SELECT MAX(frame_idx) FROM frames;")
            max_avail = cur.fetchone()[0]
            t1 = time.perf_counter()
            t_max.append((t1 - t0) * 1000.0)

            cur.execute(
                "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
                (start, start + 100)
            )
            rows = cur.fetchall()
            t2 = time.perf_counter()
            t_query.append((t2 - t1) * 1000.0)

            frame_chunks = [
                f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
                for r in rows
            ]
            frames_json_str = ",".join(frame_chunks)
            t3 = time.perf_counter()
            t_format.append((t3 - t2) * 1000.0)

    start_wall = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=n_threads) as ex:
        futures = [ex.submit(task, n_reqs // n_threads) for _ in range(n_threads)]
        for f in concurrent.futures.as_completed(futures):
            f.result()
    wall = time.perf_counter() - start_wall

    print(f"\n--- Pure SQLite Threading ({n_threads} threads, {n_reqs} reqs, wall: {wall:.3f}s) ---")
    print(f"SELECT MAX avg:   {sum(t_max)/len(t_max):.4f} ms")
    print(f"SELECT rows avg:  {sum(t_query)/len(t_query):.4f} ms")
    print(f"Format JSON avg:  {sum(t_format)/len(t_format):.4f} ms")
    total_avg = (sum(t_max) + sum(t_query) + sum(t_format)) / len(t_max)
    print(f"Total loop avg:   {total_avg:.4f} ms")

# Diagnostic 2: TestClient over multiple threads
def bench_testclient(n_threads, n_reqs):
    t_server = []
    t_client = []

    def task(req_count):
        c = TestClient(server.app)
        for i in range(req_count):
            start = (i * 37) % 400
            t0 = time.perf_counter()
            r = c.get(f"/api/match-center/frames-window?start={start}&count=100")
            client_ms = (time.perf_counter() - t0) * 1000.0
            t_client.append(client_ms)
            if r.status_code == 200:
                t_server.append(r.json()["query_time_ms"])

    start_wall = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=n_threads) as ex:
        futures = [ex.submit(task, n_reqs // n_threads) for _ in range(n_threads)]
        for f in concurrent.futures.as_completed(futures):
            f.result()
    wall = time.perf_counter() - start_wall

    print(f"\n--- TestClient Threading ({n_threads} threads, {n_reqs} reqs, wall: {wall:.3f}s) ---")
    print(f"Server query_time_ms avg: {sum(t_server)/len(t_server):.4f} ms")
    print(f"Client elapsed_ms avg:    {sum(t_client)/len(t_client):.4f} ms")

print("1 thread (baseline):")
bench_sqlite(1, 100)
bench_testclient(1, 100)

print("\n4 threads:")
bench_sqlite(4, 100)
bench_testclient(4, 100)

print("\n10 threads:")
bench_sqlite(10, 100)
bench_testclient(10, 100)
