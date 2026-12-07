import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import time
import sqlite3
import concurrent.futures
import server

db_path = server.TRACKING_DB_PATH

# Test A: 10 threads doing only SELECT MAX(frame_idx)
def test_max_only():
    def worker(n):
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode = WAL;")
        cur = conn.cursor()
        lats = []
        for _ in range(n):
            t0 = time.perf_counter()
            cur.execute("SELECT MAX(frame_idx) FROM frames;")
            cur.fetchone()
            lats.append((time.perf_counter() - t0) * 1000.0)
        conn.close()
        return lats

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(worker, 50) for _ in range(10)]
        all_lats = []
        for f in concurrent.futures.as_completed(futs):
            all_lats.extend(f.result())
    print(f"Test A (SELECT MAX only, 10 threads): mean={sum(all_lats)/len(all_lats):.3f} ms, max={max(all_lats):.3f} ms")

# Test B: 10 threads doing SELECT 100 rows
def test_select_100_rows():
    def worker(n):
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA mmap_size = 268435456;")
        cur = conn.cursor()
        lats = []
        for i in range(n):
            start = (i * 37) % 400
            t0 = time.perf_counter()
            cur.execute(
                "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
                (start, start + 100)
            )
            rows = cur.fetchall()
            lats.append((time.perf_counter() - t0) * 1000.0)
        conn.close()
        return lats

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(worker, 50) for _ in range(10)]
        all_lats = []
        for f in concurrent.futures.as_completed(futs):
            all_lats.extend(f.result())
    print(f"Test B (SELECT 100 rows, 10 threads): mean={sum(all_lats)/len(all_lats):.3f} ms, max={max(all_lats):.3f} ms")

# Test C: 10 threads doing string formatting only (pre-fetched rows)
def test_string_formatting():
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;")
    rows = cur.fetchall()
    conn.close()

    def worker(n):
        lats = []
        for _ in range(n):
            t0 = time.perf_counter()
            frame_chunks = [
                f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
                for r in rows
            ]
            frames_json_str = ",".join(frame_chunks)
            lats.append((time.perf_counter() - t0) * 1000.0)
        return lats

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(worker, 50) for _ in range(10)]
        all_lats = []
        for f in concurrent.futures.as_completed(futs):
            all_lats.extend(f.result())
    print(f"Test C (String formatting only, 10 threads): mean={sum(all_lats)/len(all_lats):.3f} ms, max={max(all_lats):.3f} ms")

test_max_only()
test_select_100_rows()
test_string_formatting()
