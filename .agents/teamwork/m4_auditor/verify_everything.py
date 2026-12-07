import sqlite3
import json
import time
import urllib.request
import urllib.error
import sys

def audit_database():
    print("==================================================")
    print("STEP 1: SQLITE DATABASE INTEGRITY FORENSICS")
    print("==================================================")
    db_path = "outputs/barca_100m_tracking.db"
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    # 1. Journal mode and sync
    cur.execute("PRAGMA journal_mode;")
    j_mode = cur.fetchone()[0]
    cur.execute("PRAGMA synchronous;")
    sync_mode = cur.fetchone()[0]
    print(f"[DB] PRAGMA journal_mode = {j_mode} (Expected: wal)")
    print(f"[DB] PRAGMA synchronous = {sync_mode} (Expected: 1 or 2 - NORMAL/FULL)")

    assert j_mode.lower() == "wal", f"Violation: journal_mode is {j_mode}, expected wal"

    # 2. Indexes
    cur.execute("PRAGMA index_list(frames);")
    indexes = cur.fetchall()
    print(f"[DB] Indexes on frames: {indexes}")
    has_frame_idx_index = any("frame_idx" in idx[1] for idx in indexes)
    print(f"[DB] Index on frame_idx exists: {has_frame_idx_index}")
    assert has_frame_idx_index, "Violation: Index on frame_idx is missing"

    # 3. Frame count growth
    cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
    count, min_idx, max_idx = cur.fetchone()
    print(f"[DB] Total Frames: {count}, Min: {min_idx}, Max: {max_idx}")
    assert count > 500, f"Violation: Frame count {count} is not > 500"

    # 4. Deep frame-by-frame verification
    print("\nAuditing frames for Hungarian matching, pitch boundaries, RMA anonymity, and GK...")
    cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames ORDER BY frame_idx")
    
    total_frames = 0
    duplicate_barca_frames = []
    out_of_bounds_detections = []
    named_rma_detections = []
    joan_garcia_checks = []

    for frame_idx, p_json, b_json, clk_json, l_json in cur.fetchall():
        total_frames += 1
        players = json.loads(p_json)
        
        # Check Barcelona players
        barca_players = [p for p in players if p.get("team") == 0]
        rma_players   = [p for p in players if p.get("team") == 1]
        
        # Check Hungarian 1-to-1 matching: 0 duplicate jerseys or player_names
        jerseys = [p.get("jersey") for p in barca_players]
        names = [p.get("player_name") for p in barca_players]
        if len(jerseys) != len(set(jerseys)):
            duplicate_barca_frames.append((frame_idx, "duplicate_jersey", jerseys))
        if len(names) != len(set(names)):
            duplicate_barca_frames.append((frame_idx, "duplicate_name", names))
            
        # Check Pitch boundaries for all players:
        # V_MIN = 245.0, V_MAX = 960.0, U_MIN = 20.0, U_MAX = 1900.0, BH_MIN = 26.0, BH_MAX = 115.0
        for p in players:
            u = p.get("u")
            v = p.get("v")
            bbox = p.get("bbox") # [x, y, w, h]
            bh = bbox[3] if (bbox and len(bbox) >= 4) else None
            
            if u is not None and v is not None and bh is not None:
                # Small tolerance of 1.0 pixel for floating point rounding
                if not (19.0 <= u <= 1901.0 and 244.0 <= v <= 961.0 and 25.0 <= bh <= 116.0):
                    out_of_bounds_detections.append((frame_idx, p.get("id"), u, v, bh))

        # Check Real Madrid anonymity
        for p in rma_players:
            pname = p.get("player_name")
            flabel = p.get("full_label")
            if pname != "" or flabel != "Real Madrid":
                named_rma_detections.append((frame_idx, p))

        # Check Joan Garcia (#1, GK)
        jg = [p for p in barca_players if p.get("jersey") == 1 or p.get("slot") == "GK"]
        if jg:
            gk_p = jg[0]
            if gk_p.get("role") != "goalkeeper" or gk_p.get("rating") != 4.5 or gk_p.get("player_name") != "Joan García":
                joan_garcia_checks.append((frame_idx, gk_p))

    print(f"[DB Audit] Total Frames Inspected: {total_frames}")
    print(f"[DB Audit] Duplicate Barca Frames: {len(duplicate_barca_frames)}")
    assert len(duplicate_barca_frames) == 0, f"Violation: Duplicate Barca players in frames: {duplicate_barca_frames[:5]}"

    print(f"[DB Audit] Out-of-Bounds Detections: {len(out_of_bounds_detections)}")
    if out_of_bounds_detections:
        print(f"Sample out of bounds: {out_of_bounds_detections[:5]}")
    assert len(out_of_bounds_detections) == 0, f"Violation: {len(out_of_bounds_detections)} detections breached pitch boundary filter!"

    print(f"[DB Audit] RMA Named Detections: {len(named_rma_detections)}")
    assert len(named_rma_detections) == 0, f"Violation: RMA players have names: {named_rma_detections[:5]}"

    print(f"[DB Audit] Joan Garcia Non-Conformant Frames: {len(joan_garcia_checks)}")
    assert len(joan_garcia_checks) == 0, f"Violation: Joan Garcia config mismatch in {len(joan_garcia_checks)} frames: {joan_garcia_checks[:5]}"

    print("--> Database Integrity Checks: ALL PASSED")
    conn.close()


def audit_live_server():
    print("\n==================================================")
    print("STEP 2: LIVE FASTAPI SERVER FORENSICS (127.0.0.1:8000)")
    print("==================================================")

    # 1. Query GET /
    print("\n[Server Audit] Querying GET / ...")
    req = urllib.request.Request("http://127.0.0.1:8000/")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=5) as resp:
        t_root = (time.perf_counter() - t0) * 1000.0
        html = resp.read().decode("utf-8")
        status = resp.status
    print(f"[Server] Status: {status}, Payload size: {len(html)} bytes, Roundtrip: {t_root:.2f} ms")
    assert status == 200, f"Root endpoint returned {status}"
    assert len(html) > 10000, "HTML payload too small"
    assert "TactiVision" in html or "fcb-tactical-stage" in html, "TactiVision HTML elements missing"

    # 2. Query GET /api/tracking/100m-progress
    print("\n[Server Audit] Querying GET /api/tracking/100m-progress ...")
    req = urllib.request.Request("http://127.0.0.1:8000/api/tracking/100m-progress")
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=5) as resp:
        t_prog = (time.perf_counter() - t0) * 1000.0
        prog_data = json.loads(resp.read().decode("utf-8"))
        status = resp.status
    print(f"[Server] Status: {status}, Roundtrip: {t_prog:.2f} ms")
    print(f"[Server] Progress Data: {json.dumps(prog_data, indent=2)}")
    assert prog_data.get("ok") is True, "Progress ok flag must be True"
    assert prog_data.get("is_running") is True, "Tracking process must be running (is_running: true)"
    assert prog_data.get("total_frames") == 150110, f"Expected total_frames 150110, got {prog_data.get('total_frames')}"
    assert prog_data.get("processed_frames") > 500, f"Processed frames must be > 500, got {prog_data.get('processed_frames')}"
    assert prog_data.get("fps") > 0.0, "FPS must be > 0"

    # 3. Query GET /api/match-center/frames-window?start=0&count=100
    print("\n[Server Audit] Benchmarking GET /api/match-center/frames-window?start=0&count=100 ...")
    latencies = []
    server_reported_query_times = []
    for i in range(10):
        url = "http://127.0.0.1:8000/api/match-center/frames-window?start=0&count=100"
        t0 = time.perf_counter()
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(dt_ms)
        if "query_time_ms" in data:
            server_reported_query_times.append(data["query_time_ms"])

    avg_roundtrip = sum(latencies) / len(latencies)
    min_roundtrip = min(latencies)
    print(f"[Server] Roundtrip Latencies (10 requests): Min={min_roundtrip:.3f} ms, Avg={avg_roundtrip:.3f} ms, Max={max(latencies):.3f} ms")
    if server_reported_query_times:
        avg_server_q = sum(server_reported_query_times) / len(server_reported_query_times)
        min_server_q = min(server_reported_query_times)
        print(f"[Server] Internal DB Query Time: Min={min_server_q:.3f} ms, Avg={avg_server_q:.3f} ms (Target SLA: < 1.0 ms)")
        assert avg_server_q < 1.0, f"Violation: Internal query time {avg_server_q} ms exceeds 1.0 ms SLA"

    # Verify frame data payload
    assert data.get("ok") is True
    assert data.get("returned") == 100
    assert "0" in data.get("frames", {})
    f0 = data["frames"]["0"]
    assert "players" in f0
    assert "clock" in f0
    print(f"[Server] Frame 0 payload verified: {len(f0['players'])} players, clock: {f0['clock']}")

    # 4. Scrubbing queries across match
    print("\n[Server Audit] Testing scrubbing lookahead and bounds overruns...")
    for start_f in [200, 500, 1000, 2000, 5000, 200000]:
        url = f"http://127.0.0.1:8000/api/match-center/frames-window?start={start_f}&count=100"
        with urllib.request.urlopen(url, timeout=5) as resp:
            s_data = json.loads(resp.read().decode("utf-8"))
            print(f"  Frame {start_f:6d}: HTTP {resp.status}, returned={s_data.get('returned')}, max_available={s_data.get('max_available_frame')}")
            assert resp.status == 200, f"Scrub query failed for frame {start_f}"

    print("--> Live FastAPI Server Checks: ALL PASSED")


if __name__ == "__main__":
    audit_database()
    audit_live_server()
