# -*- coding: utf-8 -*-
"""
Multi-process WAL Concurrency Stress Test for SQLite (Milestone 1).
Simulates real production architecture:
- 4 concurrent reader processes (simulating FastAPI / uvicorn workers)
- 1 offline GPU batch writer process (simulating track_full_match_100m_batch.py committing 500-frame batches)
"""

import sys
import os
import time
import random
import sqlite3
import multiprocessing as mp
from pathlib import Path
from typing import List, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DB_SRC = PROJECT_ROOT / "outputs" / "barca_100m_tracking.db"
DB_TEST = PROJECT_ROOT / "outputs" / "test_mp_concurrency.db"


def reader_process_func(db_path_str: str, num_queries: int, res_queue: mp.Queue):
    """Reader process executing sliding window range queries."""
    conn = sqlite3.connect(db_path_str, timeout=5.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    cur = conn.cursor()

    latencies = []
    errors = []

    for _ in range(num_queries):
        start_idx = random.randint(0, 400)
        t0 = time.perf_counter()
        try:
            cur.execute(
                "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
                (start_idx, start_idx + 100)
            )
            rows = cur.fetchall()
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies.append(dt_ms)
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")
        time.sleep(0.002)

    conn.close()
    res_queue.put(("reader", len(latencies), errors, latencies))


def writer_process_func(db_path_str: str, num_batches: int, batch_size: int, res_queue: mp.Queue):
    """Writer process committing 500-frame batches."""
    conn = sqlite3.connect(db_path_str, timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    cur = conn.cursor()

    # Read sample row
    sample = cur.execute("SELECT players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx = 0;").fetchone()
    sample_p, sample_b, sample_c, sample_l = sample

    latencies = []
    errors = []
    base_frame = 500

    for b in range(num_batches):
        batch = [
            (base_frame + b * batch_size + i, sample_p, sample_b, sample_c, sample_l)
            for i in range(batch_size)
        ]
        t0 = time.perf_counter()
        try:
            cur.executemany(
                "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
                batch
            )
            conn.commit()
            dt_ms = (time.perf_counter() - t0) * 1000.0
            latencies.append(dt_ms)

            # Passive checkpoint while readers are active
            if b % 2 == 1:
                cur.execute("PRAGMA wal_checkpoint(PASSIVE);")

        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")

        time.sleep(0.03)

    conn.close()
    res_queue.put(("writer", num_batches, errors, latencies))


def run_mp_concurrency_stress(num_readers=4, num_queries_per_reader=50, num_batches=6, batch_size=500):
    print("=" * 75)
    print("MULTI-PROCESS WAL CONCURRENCY STRESS TEST")
    print(f"Processes: {num_readers} Readers + 1 Writer ({num_batches} batches of {batch_size} rows)")
    print("=" * 75)

    # Initialize fresh DB copy
    for p in [DB_TEST, Path(str(DB_TEST) + "-wal"), Path(str(DB_TEST) + "-shm")]:
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    from track_full_match_100m_batch import init_database
    conn_dst = init_database(DB_TEST)
    conn_src = sqlite3.connect(str(DB_SRC))
    rows = conn_src.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames ORDER BY frame_idx ASC;").fetchall()
    conn_dst.executemany("INSERT INTO frames VALUES (?, ?, ?, ?, ?);", rows)
    conn_dst.commit()
    conn_dst.close()
    conn_src.close()

    res_queue = mp.Queue()
    readers = [
        mp.Process(target=reader_process_func, args=(str(DB_TEST), num_queries_per_reader, res_queue), name=f"ReaderProc-{i}")
        for i in range(num_readers)
    ]
    writer = mp.Process(target=writer_process_func, args=(str(DB_TEST), num_batches, batch_size, res_queue), name="WriterProc")

    t_start = time.perf_counter()
    for r in readers:
        r.start()
    writer.start()

    writer.join(timeout=30.0)
    for r in readers:
        r.join(timeout=15.0)

    total_time = (time.perf_counter() - t_start) * 1000.0

    collected = []
    while not res_queue.empty():
        collected.append(res_queue.get())

    reader_results = [c for c in collected if c[0] == "reader"]
    writer_results = [c for c in collected if c[0] == "writer"]

    total_read_queries = sum(r[1] for r in reader_results)
    all_read_errors = [e for r in reader_results for e in r[2]]
    all_read_latencies = [l for r in reader_results for l in r[3]]

    total_write_batches = sum(w[1] for w in writer_results)
    all_write_errors = [e for w in writer_results for e in w[2]]
    all_write_latencies = [l for w in writer_results for l in w[3]]

    locked_errors = [e for e in (all_read_errors + all_write_errors) if "locked" in e.lower()]

    avg_read_lat = (sum(all_read_latencies) / len(all_read_latencies)) if all_read_latencies else 0.0
    min_read_lat = min(all_read_latencies) if all_read_latencies else 0.0
    max_read_lat = max(all_read_latencies) if all_read_latencies else 0.0
    avg_write_lat = (sum(all_write_latencies) / len(all_write_latencies)) if all_write_latencies else 0.0

    print(f"Elapsed Time:             {total_time:.2f} ms")
    print(f"Total Read Queries:       {total_read_queries}")
    print(f"Total Batches Written:    {total_write_batches} ({total_write_batches * batch_size} rows)")
    print(f"Reader Exceptions:        {len(all_read_errors)}")
    print(f"Writer Exceptions:        {len(all_write_errors)}")
    print(f"'database is locked':     {len(locked_errors)}")
    print(f"Avg Read Query Latency:   {avg_read_lat:.4f} ms")
    print(f"Min Read Query Latency:   {min_read_lat:.4f} ms")
    print(f"Max Read Query Latency:   {max_read_lat:.4f} ms")
    print(f"Avg 500-row Write Latency:{avg_write_lat:.2f} ms")

    # Cleanup test files
    for p in [DB_TEST, Path(str(DB_TEST) + "-wal"), Path(str(DB_TEST) + "-shm")]:
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    passed = (len(locked_errors) == 0) and (len(all_read_errors) == 0) and (len(all_write_errors) == 0)
    print(f">> Multi-Process Stress:  {'[PASS]' if passed else '[FAIL]'}")
    print("=" * 75)
    return {
        "passed": passed,
        "total_read_queries": total_read_queries,
        "total_write_batches": total_write_batches,
        "locked_errors": len(locked_errors),
        "avg_read_lat": avg_read_lat,
        "max_read_lat": max_read_lat,
        "avg_write_lat": avg_write_lat,
    }


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    run_mp_concurrency_stress()
