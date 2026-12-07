import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import time
import json
import concurrent.futures
import server

def run_direct_concurrent(num_threads=10, total_requests=500):
    latencies = []
    
    def worker(reqs):
        local_lats = []
        for _ in range(reqs):
            resp = server.get_match_center_frames_window(0, 100)
            d = json.loads(resp.body.decode("utf-8"))
            local_lats.append(d["query_time_ms"])
        return local_lats

    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as ex:
        futures = [ex.submit(worker, total_requests // num_threads) for _ in range(num_threads)]
        for f in concurrent.futures.as_completed(futures):
            latencies.extend(f.result())
    wall = time.perf_counter() - t0

    mean_lat = sum(latencies) / len(latencies)
    sorted_lat = sorted(latencies)
    p50 = sorted_lat[len(sorted_lat) // 2]
    p95 = sorted_lat[int(len(sorted_lat) * 0.95)]
    p99 = sorted_lat[int(len(sorted_lat) * 0.99)]
    print(f"\n--- DIRECT CONCURRENT EXECUTION ({num_threads} threads, {total_requests} requests) ---")
    print(f"Wall time:    {wall:.3f} s")
    print(f"Throughput:   {total_requests / wall:.1f} req/s")
    print(f"Min latency:  {sorted_lat[0]:.3f} ms")
    print(f"Mean latency: {mean_lat:.3f} ms")
    print(f"P50 latency:  {p50:.3f} ms")
    print(f"P95 latency:  {p95:.3f} ms")
    print(f"P99 latency:  {p99:.3f} ms")
    print(f"Max latency:  {sorted_lat[-1]:.3f} ms")

run_direct_concurrent(10, 500)
