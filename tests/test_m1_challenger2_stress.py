# -*- coding: utf-8 -*-
"""
Empirical Adversarial Challenge Suite 2 for Milestone 1:
1. Concurrency Stress under SQLite WAL Mode:
   - Multi-threaded: 8 concurrent reader threads + 1 batch writer committing 500-frame batches.
   - Multi-process: 4 independent reader processes + 1 writer process.
   - Passive WAL checkpoints tested under active concurrency.
   - Verifies 0 `database is locked` errors and 0 query exceptions.
2. Latency SLA Benchmark across 100 Randomly Sampled Window Intervals:
   - Sliding window queries: SELECT ... WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC
   - Evaluates Average, Min, Max, P50, P95, P99 latency against < 1.0 ms SLA.
3. Exhaustive Real Madrid Anonymity Audit:
   - Inspects all RMA players across the entire 500 frames in outputs/barca_100m_tracking.db.
   - Verifies strictly 0 player names, 0 identifying text labels, and 100% compliance with anonymity contract.
"""

import sys
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import gc
import json
import time
import random
import sqlite3
import threading
import multiprocessing as mp
from typing import List, Dict, Tuple, Any

DB_PATH = PROJECT_ROOT / "outputs" / "barca_100m_tracking.db"
TEST_DB_PATH = PROJECT_ROOT / "outputs" / "test_concurrency_stress.db"
TEST_MP_DB_PATH = PROJECT_ROOT / "outputs" / "test_mp_concurrency.db"

KNOWN_RMA_NAMES = [
    "vinicius", "vini", "mbappe", "bellingham", "rodrygo", "valverde",
    "camavinga", "tchouameni", "modric", "kroos", "courtois", "lunin",
    "carvajal", "militao", "rudiger", "mendy", "alaba", "garcia",
    "guler", "endrick", "brahim", "vazquez", "ceballos", "ancelotti"
]


# =============================================================================
# PART 1: EXHAUSTIVE REAL MADRID ANONYMITY AUDIT
# =============================================================================

def audit_real_madrid_anonymity(db_path: Path) -> Dict[str, Any]:
    print("\n" + "=" * 75)
    print("CHALLENGE 1: EXHAUSTIVE REAL MADRID ANONYMITY AUDIT (500 FRAMES)")
    print("=" * 75)

    assert db_path.exists(), f"Target database does not exist: {db_path}"

    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()

    cur.execute("SELECT frame_idx, players_json FROM frames ORDER BY frame_idx ASC;")
    rows = cur.fetchall()
    conn.close()

    total_frames = len(rows)
    total_rma_detections = 0
    total_barca_detections = 0

    violations = []
    suspicious_labels = []

    for frame_idx, players_json in rows:
        players = json.loads(players_json)
        for p in players:
            team = p.get("team")
            if team == 0:
                total_barca_detections += 1
                continue
            elif team == 1:
                total_rma_detections += 1
            else:
                violations.append({
                    "frame": frame_idx,
                    "reason": f"Unknown team id: {team}",
                    "player": p
                })
                continue

            # RMA Anonymity assertions
            player_name = p.get("player_name")
            if player_name != "":
                violations.append({
                    "frame": frame_idx,
                    "reason": f"Non-empty player_name: '{player_name}'",
                    "player": p
                })

            # Check for leaked real player names anywhere in textual fields
            p_str_dump = json.dumps(p).lower()
            for known_name in KNOWN_RMA_NAMES:
                # 'garcia' is Barca GK Joan Garcia, ignore if mentioned in Barca context,
                # but in RMA player dictionary it should never appear
                if known_name == "garcia" and "joan" in p_str_dump:
                    continue
                if f'"{known_name}"' in p_str_dump or f': "{known_name}' in p_str_dump:
                    violations.append({
                        "frame": frame_idx,
                        "reason": f"Known Real Madrid name '{known_name}' detected in RMA player JSON",
                        "player": p
                    })

            # Check label format: should be clean '#<jersey>'
            lbl = p.get("label", "")
            if not lbl.startswith("#"):
                suspicious_labels.append({"frame": frame_idx, "label": lbl})

            # Check full_label: should be 'Real Madrid'
            flbl = p.get("full_label", "")
            if flbl != "Real Madrid":
                suspicious_labels.append({"frame": frame_idx, "full_label": flbl})

            # Check slot: should be 'RMA'
            slot = p.get("slot", "")
            if slot != "RMA":
                suspicious_labels.append({"frame": frame_idx, "slot": slot})

    print(f"Total Frames Inspected:        {total_frames}")
    print(f"Total Barca Player Detections: {total_barca_detections}")
    print(f"Total RMA Player Detections:   {total_rma_detections}")
    print(f"Strict Anonymity Violations:   {len(violations)}")
    print(f"Suspicious Labels/Slots:       {len(suspicious_labels)}")

    if violations:
        for v in violations[:10]:
            print(f"  [VIOLATION] Frame {v['frame']}: {v['reason']}")
    else:
        print(">> [PASS] Strictly 0 Real Madrid player names or text labels exist across all 500 frames.")

    return {
        "total_frames": total_frames,
        "total_barca": total_barca_detections,
        "total_rma": total_rma_detections,
        "violations_count": len(violations),
        "suspicious_count": len(suspicious_labels),
        "violations": violations[:5],
        "passed": len(violations) == 0 and len(suspicious_labels) == 0
    }


# =============================================================================
# PART 2: SLIDING WINDOW QUERY LATENCY BENCHMARK (< 1.0 ms SLA)
# =============================================================================

def benchmark_sliding_window_latency(db_path: Path, n_samples: int = 100) -> Dict[str, Any]:
    print("\n" + "=" * 75)
    print(f"CHALLENGE 2: SLIDING WINDOW LATENCY BENCHMARK ({n_samples} RANDOM INTERVALS)")
    print("=" * 75)

    gc.collect()

    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    cur = conn.cursor()

    # Determine max frame in database
    cur.execute("SELECT MIN(frame_idx), MAX(frame_idx) FROM frames;")
    min_f, max_f = cur.fetchone()
    print(f"Database frame range: [{min_f}, {max_f}]")

    # Warmup query
    cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 0 AND frame_idx < 100 ORDER BY frame_idx ASC;")
    _ = cur.fetchall()

    rng = random.Random(42)
    latencies_ms = []
    max_valid_start = max(0, max_f - 100)

    for i in range(n_samples):
        start_idx = rng.randint(0, max_valid_start)
        end_idx = start_idx + 100

        t0 = time.perf_counter()
        cur.execute(
            "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
            (start_idx, end_idx)
        )
        rows = cur.fetchall()
        t1 = time.perf_counter()

        dt_ms = (t1 - t0) * 1000.0
        latencies_ms.append(dt_ms)
        assert len(rows) == 100, f"Sample {i}: Expected 100 rows, got {len(rows)}"

    conn.close()

    latencies_sorted = sorted(latencies_ms)
    avg_latency = sum(latencies_ms) / len(latencies_ms)
    min_latency = latencies_sorted[0]
    max_latency = latencies_sorted[-1]
    p50_latency = latencies_sorted[int(len(latencies_sorted) * 0.50)]
    p95_latency = latencies_sorted[int(len(latencies_sorted) * 0.95)]
    p99_latency = latencies_sorted[int(len(latencies_sorted) * 0.99)]
    sla_violations = [lat for lat in latencies_ms if lat >= 1.0]

    print(f"Total Samples:          {n_samples}")
    print(f"Average Latency:        {avg_latency:.4f} ms")
    print(f"Min Latency:            {min_latency:.4f} ms")
    print(f"Max Latency:            {max_latency:.4f} ms")
    print(f"Median (P50) Latency:   {p50_latency:.4f} ms")
    print(f"P95 Latency:            {p95_latency:.4f} ms")
    print(f"P99 Latency:            {p99_latency:.4f} ms")
    print(f"SLA Violations (>=1ms): {len(sla_violations)} / {n_samples}")

    passed = (avg_latency < 1.0) and (p95_latency < 1.0)
    print(f">> Latency SLA (< 1.0 ms) [Avg & P95]: {'[PASS]' if passed else '[FAIL]'}")

    return {
        "n_samples": n_samples,
        "avg_ms": avg_latency,
        "min_ms": min_latency,
        "max_ms": max_latency,
        "p50_ms": p50_latency,
        "p95_ms": p95_latency,
        "p99_ms": p99_latency,
        "sla_violations": len(sla_violations),
        "passed": passed
    }


# =============================================================================
# PART 3: CONCURRENCY STRESS UNDER WAL MODE (MULTI-THREADED)
# =============================================================================

def _init_stress_db(src_db: Path, dst_db: Path):
    """Sets up a fresh test database with WAL mode and initial 500 frames."""
    for p in [dst_db, Path(str(dst_db) + "-wal"), Path(str(dst_db) + "-shm")]:
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    from track_full_match_100m_batch import init_database
    conn_dst = init_database(dst_db)

    # Copy 500 rows from source
    conn_src = sqlite3.connect(str(src_db))
    cur_src = conn_src.cursor()
    cur_src.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames ORDER BY frame_idx ASC;")
    rows = cur_src.fetchall()
    conn_src.close()

    conn_dst.executemany(
        "INSERT INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
        rows
    )
    conn_dst.commit()
    conn_dst.close()


def run_concurrency_stress_test(
    db_path: Path,
    num_readers: int = 8,
    write_batches: int = 6,
    batch_size: int = 500,
    stress_seconds: float = 6.0
) -> Dict[str, Any]:
    print("\n" + "=" * 75)
    print(f"CHALLENGE 3A: WAL CONCURRENCY STRESS (MULTI-THREADED: {num_readers} READERS + BATCH WRITER)")
    print("=" * 75)

    _init_stress_db(DB_PATH, db_path)

    # Pre-generate sample batch records
    conn_read = sqlite3.connect(str(db_path))
    sample_row = conn_read.execute("SELECT players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx = 0;").fetchone()
    conn_read.close()
    sample_p, sample_b, sample_c, sample_l = sample_row

    stop_event = threading.Event()
    reader_stats = [{"queries": 0, "errors": [], "latencies": []} for _ in range(num_readers)]
    writer_stats = {"batches_committed": 0, "errors": [], "latencies": []}

    def reader_worker(worker_id: int):
        try:
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA mmap_size = 268435456;")
            conn.execute("PRAGMA cache_size = -64000;")
            cur = conn.cursor()

            while not stop_event.is_set():
                start_frame = random.randint(0, 400)
                t0 = time.perf_counter()
                try:
                    cur.execute(
                        "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
                        (start_frame, start_frame + 100)
                    )
                    rows = cur.fetchall()
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    reader_stats[worker_id]["queries"] += 1
                    reader_stats[worker_id]["latencies"].append(dt_ms)
                except Exception as ex:
                    reader_stats[worker_id]["errors"].append(str(ex))
                time.sleep(0.001)

            conn.close()
        except Exception as e:
            reader_stats[worker_id]["errors"].append(f"Connection error: {e}")

    def writer_worker():
        try:
            conn = sqlite3.connect(str(db_path), timeout=10.0)
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA mmap_size = 268435456;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            cur = conn.cursor()

            base_frame = 500
            for b in range(write_batches):
                if stop_event.is_set():
                    break

                batch_data = []
                for i in range(batch_size):
                    f_idx = base_frame + b * batch_size + i
                    batch_data.append((f_idx, sample_p, sample_b, sample_c, sample_l))

                t0 = time.perf_counter()
                try:
                    cur.executemany(
                        "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
                        batch_data
                    )
                    conn.commit()
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    writer_stats["batches_committed"] += 1
                    writer_stats["latencies"].append(dt_ms)

                    if b % 2 == 1:
                        conn.execute("PRAGMA wal_checkpoint(PASSIVE);")

                except Exception as ex:
                    writer_stats["errors"].append(str(ex))

                time.sleep(0.05)

            conn.close()
        except Exception as e:
            writer_stats["errors"].append(f"Writer connection error: {e}")

    threads = []
    for r_idx in range(num_readers):
        t = threading.Thread(target=reader_worker, args=(r_idx,), name=f"Reader-{r_idx}")
        threads.append(t)
        t.start()

    w_thread = threading.Thread(target=writer_worker, name="BatchWriter")
    threads.append(w_thread)
    w_thread.start()

    w_thread.join(timeout=stress_seconds)
    time.sleep(1.0)
    stop_event.set()

    for t in threads:
        t.join(timeout=3.0)

    total_queries = sum(s["queries"] for s in reader_stats)
    total_reader_errors = sum(len(s["errors"]) for s in reader_stats)
    total_writer_errors = len(writer_stats["errors"])
    all_reader_latencies = [lat for s in reader_stats for lat in s["latencies"]]

    avg_read_lat = (sum(all_reader_latencies) / len(all_reader_latencies)) if all_reader_latencies else 0.0
    max_read_lat = max(all_reader_latencies) if all_reader_latencies else 0.0
    avg_write_lat = (sum(writer_stats["latencies"]) / len(writer_stats["latencies"])) if writer_stats["latencies"] else 0.0

    print(f"Concurrent Readers:        {num_readers}")
    print(f"Total Read Queries Done:   {total_queries}")
    print(f"Batches Committed:         {writer_stats['batches_committed']} ({writer_stats['batches_committed'] * batch_size} rows written)")
    print(f"Reader Errors:             {total_reader_errors}")
    print(f"Writer Errors:             {total_writer_errors}")
    print(f"Avg Read Latency (Stress): {avg_read_lat:.4f} ms")
    print(f"Max Read Latency (Stress): {max_read_lat:.4f} ms")
    print(f"Avg Batch Write Latency:   {avg_write_lat:.2f} ms")

    locked_errors = [e for s in reader_stats for e in s["errors"] if "locked" in e.lower()]
    locked_errors += [e for e in writer_stats["errors"] if "locked" in e.lower()]

    print(f"'Database is locked' count: {len(locked_errors)}")
    passed = (total_reader_errors == 0) and (total_writer_errors == 0) and (len(locked_errors) == 0)
    print(f">> Multi-Threaded Stress Result: {'[PASS]' if passed else '[FAIL]'}")

    for p in [db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")]:
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    return {
        "num_readers": num_readers,
        "total_queries": total_queries,
        "batches_committed": writer_stats["batches_committed"],
        "reader_errors": total_reader_errors,
        "writer_errors": total_writer_errors,
        "locked_errors_count": len(locked_errors),
        "avg_read_ms": avg_read_lat,
        "max_read_ms": max_read_lat,
        "avg_write_ms": avg_write_lat,
        "passed": passed
    }


# =============================================================================
# PART 4: CONCURRENCY STRESS UNDER WAL MODE (MULTI-PROCESS)
# =============================================================================

def reader_proc_entry(db_str: str, num_queries: int, res_queue: mp.Queue):
    conn = sqlite3.connect(db_str, timeout=5.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA cache_size = -64000;")
    cur = conn.cursor()

    lats = []
    errors = []
    for _ in range(num_queries):
        start = random.randint(0, 400)
        t0 = time.perf_counter()
        try:
            cur.execute(
                "SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= ? AND frame_idx < ? ORDER BY frame_idx ASC;",
                (start, start + 100)
            )
            rows = cur.fetchall()
            dt = (time.perf_counter() - t0) * 1000.0
            lats.append(dt)
        except Exception as e:
            errors.append(str(e))
        time.sleep(0.002)

    conn.close()
    res_queue.put(("reader", len(lats), errors, lats))


def writer_proc_entry(db_str: str, num_batches: int, batch_size: int, res_queue: mp.Queue):
    conn = sqlite3.connect(db_str, timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA mmap_size = 268435456;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    cur = conn.cursor()

    sample = cur.execute("SELECT players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx = 0;").fetchone()
    sample_p, sample_b, sample_c, sample_l = sample

    errors = []
    w_lats = []
    base_frame = 500

    for b in range(num_batches):
        records = [
            (base_frame + b * batch_size + i, sample_p, sample_b, sample_c, sample_l)
            for i in range(batch_size)
        ]
        t0 = time.perf_counter()
        try:
            cur.executemany(
                "INSERT OR REPLACE INTO frames (frame_idx, players_json, ball_json, clock_json, lines_json) VALUES (?, ?, ?, ?, ?);",
                records
            )
            conn.commit()
            dt = (time.perf_counter() - t0) * 1000.0
            w_lats.append(dt)

            if b % 2 == 1:
                cur.execute("PRAGMA wal_checkpoint(PASSIVE);")
        except Exception as e:
            errors.append(str(e))
        time.sleep(0.03)

    conn.close()
    res_queue.put(("writer", num_batches, errors, w_lats))


def run_mp_concurrency_stress(db_path: Path, num_readers: int = 4, num_queries: int = 50, num_batches: int = 6, batch_size: int = 500) -> Dict[str, Any]:
    print("\n" + "=" * 75)
    print(f"CHALLENGE 3B: WAL CONCURRENCY STRESS (MULTI-PROCESS: {num_readers} READERS + BATCH WRITER)")
    print("=" * 75)

    _init_stress_db(DB_PATH, db_path)

    res_queue = mp.Queue()
    readers = [
        mp.Process(target=reader_proc_entry, args=(str(db_path), num_queries, res_queue), name=f"ReaderProc-{i}")
        for i in range(num_readers)
    ]
    writer = mp.Process(target=writer_proc_entry, args=(str(db_path), num_batches, batch_size, res_queue), name="WriterProc")

    for r in readers:
        r.start()
    writer.start()

    writer.join(timeout=30.0)
    for r in readers:
        r.join(timeout=15.0)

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

    print(f"Total Read Queries:       {total_read_queries}")
    print(f"Total Batches Written:    {total_write_batches} ({total_write_batches * batch_size} rows)")
    print(f"Reader Exceptions:        {len(all_read_errors)}")
    print(f"Writer Exceptions:        {len(all_write_errors)}")
    print(f"'database is locked':     {len(locked_errors)}")
    print(f"Avg Read Query Latency:   {avg_read_lat:.4f} ms")
    print(f"Min Read Query Latency:   {min_read_lat:.4f} ms")
    print(f"Max Read Query Latency:   {max_read_lat:.4f} ms")
    print(f"Avg 500-row Write Latency:{avg_write_lat:.2f} ms")

    for p in [db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")]:
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass

    passed = (len(locked_errors) == 0) and (len(all_read_errors) == 0) and (len(all_write_errors) == 0)
    print(f">> Multi-Process Stress Result: {'[PASS]' if passed else '[FAIL]'}")

    return {
        "num_readers": num_readers,
        "total_queries": total_read_queries,
        "batches_committed": total_write_batches,
        "reader_errors": len(all_read_errors),
        "writer_errors": len(all_write_errors),
        "locked_errors_count": len(locked_errors),
        "avg_read_ms": avg_read_lat,
        "max_read_ms": max_read_lat,
        "avg_write_ms": avg_write_lat,
        "passed": passed
    }


# =============================================================================
# MAIN RUNNER
# =============================================================================

def run_all_challenges():
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 75)
    print("TACTIVISION M1 ADVERSARIAL CHALLENGER 2 — EMPIRICAL VERIFICATION SUITE")
    print("=" * 75)

    res_anonymity = audit_real_madrid_anonymity(DB_PATH)
    res_latency = benchmark_sliding_window_latency(DB_PATH, n_samples=100)
    res_concurrency_mt = run_concurrency_stress_test(TEST_DB_PATH, num_readers=8, write_batches=6, batch_size=500, stress_seconds=6.0)
    res_concurrency_mp = run_mp_concurrency_stress(TEST_MP_DB_PATH, num_readers=4, num_queries=50, num_batches=6, batch_size=500)

    print("\n" + "=" * 75)
    print("FINAL SUMMARY OF EMPIRICAL CHALLENGES")
    print("=" * 75)
    print(f"1. RMA Anonymity Check (500 frames):           {'PASSED' if res_anonymity['passed'] else 'FAILED'}")
    print(f"   - Total RMA Player Detections: {res_anonymity['total_rma']}")
    print(f"   - Violations: {res_anonymity['violations_count']}")
    print(f"2. Sliding Window Latency (100 random intervals): {'PASSED' if res_latency['passed'] else 'FAILED'}")
    print(f"   - Average Latency: {res_latency['avg_ms']:.4f} ms (< 1.0 ms SLA)")
    print(f"   - Min Latency:     {res_latency['min_ms']:.4f} ms")
    print(f"   - Max Latency:     {res_latency['max_ms']:.4f} ms")
    print(f"   - Median (P50):    {res_latency['p50_ms']:.4f} ms")
    print(f"   - P95 Latency:     {res_latency['p95_ms']:.4f} ms")
    print(f"   - SLA Compliance:  {((100 - res_latency['sla_violations']) / 100.0) * 100:.1f}%")
    print(f"3. WAL Concurrency Stress (Multi-Threaded 8R + 1W): {'PASSED' if res_concurrency_mt['passed'] else 'FAILED'}")
    print(f"   - Queries: {res_concurrency_mt['total_queries']} | Batches: {res_concurrency_mt['batches_committed']} (3000 rows)")
    print(f"   - 'Database is locked' errors: {res_concurrency_mt['locked_errors_count']}")
    print(f"4. WAL Concurrency Stress (Multi-Process 4R + 1W):  {'PASSED' if res_concurrency_mp['passed'] else 'FAILED'}")
    print(f"   - Queries: {res_concurrency_mp['total_queries']} | Batches: {res_concurrency_mp['batches_committed']} (3000 rows)")
    print(f"   - 'Database is locked' errors: {res_concurrency_mp['locked_errors_count']}")
    print("=" * 75)

    all_passed = (
        res_anonymity["passed"] and
        res_latency["passed"] and
        res_concurrency_mt["passed"] and
        res_concurrency_mp["passed"]
    )
    verdict = "APPROVE" if all_passed else "REQUEST_CHANGES"
    print(f"OVERALL EMPIRICAL VERDICT: {verdict}")
    print("=" * 75)

    return {
        "anonymity": res_anonymity,
        "latency": res_latency,
        "concurrency_mt": res_concurrency_mt,
        "concurrency_mp": res_concurrency_mp,
        "verdict": verdict
    }


if __name__ == "__main__":
    results = run_all_challenges()
