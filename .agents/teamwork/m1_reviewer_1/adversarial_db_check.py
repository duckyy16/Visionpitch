import sqlite3
import json
import statistics

def check_db():
    conn = sqlite3.connect("outputs/barca_100m_tracking.db")
    cur = conn.cursor()

    # 1. Total row count & range
    cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
    cnt, min_f, max_f = cur.fetchone()
    print(f"Total rows: {cnt}, Frame range: {min_f} to {max_f}")

    # 2. Inspect sample frames
    cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames ORDER BY frame_idx ASC LIMIT 5;")
    first_5 = cur.fetchall()
    print("\n--- First 5 frames ---")
    for f_idx, p_json, b_json, c_json, l_json in first_5:
        players = json.loads(p_json)
        ball = json.loads(b_json) if b_json else None
        clock = json.loads(c_json)
        print(f"Frame {f_idx}: {len(players)} players, ball={ball is not None}, clock={clock.get('clock_str')}")
        p0 = players[0] if players else {}
        print(f"  Sample Player: id={p0.get('id')}, name={p0.get('player_name')}, u={p0.get('u')}, v={p0.get('v')}, bbox={p0.get('bbox')}")

    # 3. Dynamic motion check across frames 0..499
    # Track movement of track IDs and bounding boxes across frames to confirm non-static, genuine tracking
    cur.execute("SELECT frame_idx, players_json, ball_json FROM frames ORDER BY frame_idx ASC;")
    all_rows = cur.fetchall()

    positions_by_player = {}
    ball_positions = []
    unique_track_ids = set()
    rma_player_names = set()
    barca_duplicates = []
    gk_roles = set()
    gk_ratings = set()
    gk_appearances = 0

    for f_idx, p_json, b_json in all_rows:
        players = json.loads(p_json)
        ball = json.loads(b_json) if b_json else None
        if ball:
            ball_positions.append((f_idx, ball.get("u"), ball.get("v")))

        b_jerseys = []
        for p in players:
            unique_track_ids.add(p.get("id"))
            if p.get("team") == 0:
                b_jerseys.append(p.get("jersey"))
                positions_by_player.setdefault(p.get("jersey"), []).append((p.get("u"), p.get("v")))
                if p.get("jersey") == 1:
                    gk_appearances += 1
                    gk_roles.add(p.get("role"))
                    gk_ratings.add(p.get("rating"))
            elif p.get("team") == 1:
                rma_player_names.add(p.get("player_name"))

        if len(b_jerseys) != len(set(b_jerseys)):
            barca_duplicates.append(f_idx)

    print("\n--- Motion & Variance Analysis ---")
    print(f"Total unique YOLO/ByteTrack IDs seen across 500 frames: {len(unique_track_ids)}")
    print(f"Ball detected in {len(ball_positions)} / {cnt} frames")
    if ball_positions:
        u_vals = [bp[1] for bp in ball_positions]
        v_vals = [bp[2] for bp in ball_positions]
        print(f"Ball U variance: min={min(u_vals)}, max={max(u_vals)}, stdev={statistics.stdev(u_vals):.2f}")
        print(f"Ball V variance: min={min(v_vals)}, max={max(v_vals)}, stdev={statistics.stdev(v_vals):.2f}")

    print("\n--- Barcelona Player Trajectories (stdev of motion) ---")
    for j, coords in sorted(positions_by_player.items()):
        us = [c[0] for c in coords]
        vs = [c[1] for c in coords]
        std_u = statistics.stdev(us) if len(us) > 1 else 0.0
        std_v = statistics.stdev(vs) if len(vs) > 1 else 0.0
        print(f"  Jersey #{j:2d}: frames={len(coords):3d}, stdev_u={std_u:6.2f}, stdev_v={std_v:6.2f}, range_u=({min(us):.1f}, {max(us):.1f})")

    print("\n--- Integrity & Requirements Check ---")
    print(f"Duplicate Barca frames: {len(barca_duplicates)}")
    print(f"Real Madrid player_name set: {rma_player_names}")
    print(f"Joan Garcia GK appearances: {gk_appearances}, roles: {gk_roles}, ratings: {gk_ratings}")

    # Latency check: 100-frame queries
    import time
    timings = []
    for _ in range(50):
        t0 = time.perf_counter()
        cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx >= 150 AND frame_idx < 250 ORDER BY frame_idx ASC;")
        res = cur.fetchall()
        t1 = time.perf_counter()
        timings.append((t1 - t0) * 1000.0)
    print(f"\n--- Latency Benchmark (50 iterations of 100-frame window) ---")
    print(f"Mean: {statistics.mean(timings):.3f} ms, Median: {statistics.median(timings):.3f} ms, Min: {min(timings):.3f} ms, Max: {max(timings):.3f} ms")

    conn.close()

if __name__ == "__main__":
    check_db()
