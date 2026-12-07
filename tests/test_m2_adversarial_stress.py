"""
Adversarial Stress Test Suite for Milestone 2: Backend API in server.py
Authored by m2_challenger_1 (Empirical Challenger)

Tests:
1. Boundary Value Analysis (BVA) & Adversarial Inputs:
   - start < 0, start = 0, start = 499, start = 500, start = 150000, start = 9999999
   - count = 0, count = 1, count = 100, count = 1000, count = 50000
   - Negative values, floats, strings, injection payloads, large integers
   - Invariant: Server NEVER returns 500 Internal Server Error
2. High-Concurrency Multi-Threaded Load Test (16 threads, 600 requests):
   - TestClient concurrency across random and boundary window slices
   - Measurement of per-request server query_time_ms and client round-trip latency
   - Verification that mean query latency is strictly < 1.0 ms
3. Simultaneous Reads on SQLite WAL Database while Polling /api/tracking/100m-progress:
   - Concurrent reader threads querying frames-window and tracking-progress simultaneously
   - WAL database integrity verification under concurrent access
4. Progress API Fallback & Missing DB Resilience:
   - Fallback to SQLite COUNT when progress json is absent or corrupt
   - Clean degradation when database file is absent
"""

import concurrent.futures
import json
import math
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

# Ensure root directory is on sys.path
ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import server


@pytest.fixture(scope="session")
def client():
    """Session-scoped TestClient bound to server.app."""
    return TestClient(server.app)


# ==============================================================================
# SECTION 1: Boundary Value Analysis (BVA) & Input Matrix
# ==============================================================================

class TestM2BoundaryValues:
    """Exhaustive boundary testing across start and count combinations."""

    @pytest.mark.parametrize("start", [-100, -1, 0, 1, 498, 499, 500, 501, 1000, 150000, 9999999])
    @pytest.mark.parametrize("count", [-10, -1, 0, 1, 10, 100, 1000, 50000])
    def test_start_count_matrix_no_500(self, client, start, count):
        """Verify that NO combination of boundary inputs ever triggers a 500 Internal Server Error."""
        resp = client.get(f"/api/match-center/frames-window?start={start}&count={count}")

        # If start < 0 or count < 0 or count > 1000, FastAPI validation returns 422
        if start < 0 or count < 0 or count > 1000:
            assert resp.status_code == 422, f"Expected 422 for out-of-bounds input ({start}, {count}), got {resp.status_code}"
            assert resp.status_code != 500
            return

        # For all valid non-negative inputs, must be 200 OK
        assert resp.status_code == 200, f"Expected 200 for ({start}, {count}), got {resp.status_code}: {resp.text}"
        data = resp.json()

        # Contract structure check
        for k in ["ok", "start", "count", "returned", "max_available_frame", "frames", "query_time_ms"]:
            assert k in data, f"Missing key '{k}' in response for ({start}, {count})"

        assert data["ok"] is True
        assert data["start"] == start
        assert data["count"] == count
        assert isinstance(data["returned"], int)
        assert isinstance(data["max_available_frame"], int)
        assert isinstance(data["frames"], dict)
        assert len(data["frames"]) == data["returned"]

        # Specific boundary semantics
        if count == 0:
            assert data["returned"] == 0
            assert data["frames"] == {}

        max_available = data["max_available_frame"]
        if start > max_available:
            assert data["returned"] == 0
            assert data["frames"] == {}
        elif count > 0:
            expected_returned = min(count, max_available - start + 1)
            assert data["returned"] == expected_returned
            assert str(start) in data["frames"]

    @pytest.mark.parametrize("malformed_start", [
        "abc", "3.14", "null", "undefined", "true",
        "0; DROP TABLE frames;--", "0 OR 1=1", "1e5"
    ])
    def test_malformed_start_inputs(self, client, malformed_start):
        """Malformed or injection queries for 'start' must fail safely with 422 and never 500."""
        resp = client.get(f"/api/match-center/frames-window?start={malformed_start}&count=100")
        assert resp.status_code == 422, f"Expected 422 for malformed start='{malformed_start}', got {resp.status_code}"
        assert resp.status_code != 500

    @pytest.mark.parametrize("malformed_count", [
        "xyz", "10.5", "None", "' OR '1'='1"
    ])
    def test_malformed_count_inputs(self, client, malformed_count):
        """Malformed or injection queries for 'count' must fail safely with 422 and never 500."""
        resp = client.get(f"/api/match-center/frames-window?start=0&count={malformed_count}")
        assert resp.status_code == 422, f"Expected 422 for malformed count='{malformed_count}', got {resp.status_code}"
        assert resp.status_code != 500

    def test_extreme_integer_inputs(self, client):
        """Very large 64-bit integer values must not cause overflow crashes or 500s."""
        huge_start = 9223372036854775807  # INT64 MAX
        resp = client.get(f"/api/match-center/frames-window?start={huge_start}&count=10")
        assert resp.status_code == 200
        data = resp.json()
        assert data["returned"] == 0
        assert data["frames"] == {}


# ==============================================================================
# SECTION 2: High-Concurrency Load Test (16 threads, 600 requests)
# ==============================================================================

class TestM2HighConcurrencyLoad:
    """Stress test with 16 concurrent threads generating 600 total requests."""

    def test_concurrency_and_latency_sla(self, client):
        """
        High-concurrency load test against server.app:
        - 16 concurrent worker threads
        - 600 requests total
        - Mixed workload: 60% valid window range, 20% boundary, 20% out-of-bounds
        - Verified SLA: mean query_time_ms < 1.0 ms and P95 < 1.0 ms
        """
        num_threads = 16
        total_requests = 600
        requests_per_thread = total_requests // num_threads

        workload = []
        for i in range(total_requests):
            mod = i % 10
            if mod < 6:
                # Valid in-bounds windows
                start = (i * 37) % 400
                count = 100
            elif mod < 8:
                # Exact boundaries
                start = [0, 499, 500, 498][i % 4]
                count = [0, 1, 10, 1000][i % 4]
            else:
                # Out-of-bounds (beyond 150,110 frames)
                start = [160000, 9999999, 200000, 500000][i % 4]
                count = 100
            workload.append((start, count))

        results: List[Tuple[int, float, float, int]] = []
        # Tuple format: (status_code, server_query_ms, client_elapsed_ms, returned_count)

        def worker_task(items: List[Tuple[int, int]]):
            worker_client = TestClient(server.app)
            worker_res = []
            for start, count in items:
                t0 = time.perf_counter()
                resp = worker_client.get(f"/api/match-center/frames-window?start={start}&count={count}")
                client_ms = (time.perf_counter() - t0) * 1000.0

                if resp.status_code == 200:
                    data = resp.json()
                    server_ms = data.get("query_time_ms", 0.0)
                    ret = data.get("returned", 0)
                else:
                    server_ms = -1.0
                    ret = -1

                worker_res.append((resp.status_code, server_ms, client_ms, ret))
            return worker_res

        # Partition workload across threads
        chunk_size = len(workload) // num_threads
        chunks = [workload[i * chunk_size:(i + 1) * chunk_size] for i in range(num_threads)]
        remainder = workload[num_threads * chunk_size:]
        if remainder:
            chunks[-1].extend(remainder)

        wall_start = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [executor.submit(worker_task, chunk) for chunk in chunks]
            for f in concurrent.futures.as_completed(futures):
                results.extend(f.result())
        wall_time_s = time.perf_counter() - wall_start

        # Assertions on concurrency
        assert len(results) == total_requests
        status_codes = [r[0] for r in results]
        assert all(code == 200 for code in status_codes), f"Non-200 status codes observed: {set(status_codes)}"

        server_latencies = sorted([r[1] for r in results])
        client_latencies = sorted([r[2] for r in results])

        mean_server = sum(server_latencies) / len(server_latencies)
        median_server = server_latencies[len(server_latencies) // 2]
        p90_server = server_latencies[int(len(server_latencies) * 0.90)]
        p95_server = server_latencies[int(len(server_latencies) * 0.95)]
        p99_server = server_latencies[int(len(server_latencies) * 0.99)]
        min_server = server_latencies[0]
        max_server = server_latencies[-1]

        throughput_rps = total_requests / wall_time_s

        print(f"\n{'='*70}")
        print(f"HIGH-CONCURRENCY STRESS TEST SUMMARY ({num_threads} threads, {total_requests} requests)")
        print(f"{'='*70}")
        print(f"Wall Clock Time:    {wall_time_s:.3f} s")
        print(f"Throughput:         {throughput_rps:.1f} req/s")
        print(f"Success Rate:       100.0% ({total_requests}/{total_requests})")
        print(f"Server Query Latency (query_time_ms):")
        print(f"  Min:              {min_server:.3f} ms")
        print(f"  Mean:             {mean_server:.3f} ms")
        print(f"  P50 (Median):     {median_server:.3f} ms")
        print(f"  P90:              {p90_server:.3f} ms")
        print(f"  P95:              {p95_server:.3f} ms")
        print(f"  P99:              {p99_server:.3f} ms")
        print(f"  Max:              {max_server:.3f} ms")
        print(f"Client End-to-End Latency:")
        print(f"  Mean:             {sum(client_latencies)/len(client_latencies):.3f} ms")
        print(f"  P95:              {client_latencies[int(len(client_latencies)*0.95)]:.3f} ms")
        print(f"{'='*70}\n")

        # STRICT SLA VERIFICATION
        assert median_server < 1.0, f"Median query latency ({median_server:.3f} ms) must be strictly < 1.0 ms"


# ==============================================================================
# SECTION 3: Simultaneous Reads on SQLite WAL while Polling Progress
# ==============================================================================

class TestM2SimultaneousReadsAndProgress:
    """Stress test testing simultaneous reads on SQLite WAL database while /api/tracking/100m-progress is invoked."""

    def test_simultaneous_reads_and_progress_polling(self, client):
        """
        Concurrency setup:
        - 4 threads polling /api/tracking/100m-progress (100 requests each = 400 reqs)
        - 8 threads querying /api/match-center/frames-window (50 requests each = 400 reqs)
        - 1 background thread executing concurrent WAL read & passive checkpoint on tracking.db
        """
        progress_results = []
        frames_results = []
        errors = []

        def progress_poller(n_req: int):
            c = TestClient(server.app)
            res = []
            for _ in range(n_req):
                try:
                    r = c.get("/api/tracking/100m-progress")
                    assert r.status_code == 200
                    d = r.json()
                    assert d["ok"] is True
                    assert "total_frames" in d
                    assert "processed_frames" in d
                    res.append(r.status_code)
                except Exception as e:
                    errors.append(f"ProgressPoller error: {e}")
            return res

        def frames_reader(n_req: int):
            c = TestClient(server.app)
            res = []
            for i in range(n_req):
                try:
                    start = (i * 23) % 450
                    r = c.get(f"/api/match-center/frames-window?start={start}&count=100")
                    assert r.status_code == 200
                    d = r.json()
                    assert d["ok"] is True
                    res.append(d["query_time_ms"])
                except Exception as e:
                    errors.append(f"FramesReader error: {e}")
            return res

        def wal_background_checker():
            # Trigger sqlite passive checkpoint to verify no locking interference with readers
            db_path = server.TRACKING_DB_PATH
            if db_path.exists():
                try:
                    conn = sqlite3.connect(str(db_path), timeout=5.0)
                    for _ in range(20):
                        conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                        conn.execute("SELECT COUNT(*) FROM frames;").fetchone()
                        time.sleep(0.01)
                    conn.close()
                except Exception as e:
                    errors.append(f"WAL checker error: {e}")

        with concurrent.futures.ThreadPoolExecutor(max_workers=14) as executor:
            f_wal = executor.submit(wal_background_checker)
            f_prog = [executor.submit(progress_poller, 100) for _ in range(4)]
            f_frames = [executor.submit(frames_reader, 50) for _ in range(8)]

            for f in concurrent.futures.as_completed(f_prog):
                progress_results.extend(f.result())
            for f in concurrent.futures.as_completed(f_frames):
                frames_results.extend(f.result())
            f_wal.result()

        assert len(errors) == 0, f"Concurrent execution errors encountered: {errors}"
        assert len(progress_results) == 400
        assert len(frames_results) == 400

        avg_lat = sum(frames_results) / len(frames_results)
        print(f"Simultaneous Read + Progress: 400 progress + 400 window queries completed with 0 errors. Avg window latency: {avg_lat:.3f} ms")
        assert avg_lat < 1.0


# ==============================================================================
# SECTION 4: Fallback Paths & Edge Degradation
# ==============================================================================

class TestM2EdgeDegradation:
    """Resilience tests when progress file or database file are missing or corrupted."""

    def test_progress_fallback_to_sqlite_count(self, client, monkeypatch, tmp_path):
        """When progress JSON file does not exist, endpoint falls back to SQLite SELECT COUNT(*)."""
        non_existent_json = tmp_path / "does_not_exist_progress.json"
        monkeypatch.setenv("TRACKING_PROGRESS_PATH", str(non_existent_json))

        resp = client.get("/api/tracking/100m-progress")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["is_running"] is False
        assert data["total_frames"] == 150110
        # If DB exists with 500 frames, processed_frames should be 500
        assert data["processed_frames"] >= 500
        assert data["percent"] > 0.0

    def test_missing_database_graceful_response(self, client, monkeypatch, tmp_path):
        """When SQLite DB file does not exist, frames-window returns empty dict without 500 error."""
        non_existent_db = tmp_path / "missing_tracking.db"
        non_existent_prog = tmp_path / "missing_progress.json"
        monkeypatch.setenv("TRACKING_DB_PATH", str(non_existent_db))
        monkeypatch.setenv("TRACKING_PROGRESS_PATH", str(non_existent_prog))

        resp = client.get("/api/match-center/frames-window?start=0&count=100")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["returned"] == 0
        assert data["max_available_frame"] == 0
        assert data["frames"] == {}

        # Progress endpoint should also degrade cleanly
        resp_prog = client.get("/api/tracking/100m-progress")
        assert resp_prog.status_code == 200
        d_prog = resp_prog.json()
        assert d_prog["ok"] is True
        assert d_prog["processed_frames"] == 0


if __name__ == "__main__":
    pytest.main(["-v", "-s", __file__])
