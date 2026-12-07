# -*- coding: utf-8 -*-
import sqlite3
import json
import numpy as np

def check_db():
    conn = sqlite3.connect("outputs/barca_100m_tracking.db")
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM frames")
    total_rows = cur.fetchone()[0]
    print(f"Total rows in DB: {total_rows}")

    cur.execute("SELECT MIN(frame_idx), MAX(frame_idx) FROM frames")
    min_idx, max_idx = cur.fetchone()
    print(f"Frame range: {min_idx} to {max_idx}")

    # Check for gaps in frame_idx
    cur.execute("SELECT frame_idx FROM frames ORDER BY frame_idx ASC")
    all_indices = [r[0] for r in cur.fetchall()]
    expected_indices = list(range(min_idx, max_idx + 1))
    assert all_indices == expected_indices, f"Gaps detected in frame indices!"
    print("[PASS] Frame continuity: 0 gaps detected.")

    # Check variations in player coordinates across frames to ensure real detections
    cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx IN (0, 50, 100, 200, 300, 400, 499)")
    sample_frames = cur.fetchall()

    positions_by_player = {}
    for f_idx, p_json, b_json, c_json, l_json in sample_frames:
        players = json.loads(p_json)
        print(f"Frame {f_idx}: {len(players)} players")
        for p in players:
            if p["team"] == 0:
                name = p["player_name"]
                bbox = tuple(p["bbox"])
                positions_by_player.setdefault(name, []).append((f_idx, bbox))

    # Verify that player bboxes actually change over time (not static dummy data)
    static_count = 0
    movement_count = 0
    for name, positions in positions_by_player.items():
        if len(positions) > 1:
            bboxes = [pos[1] for pos in positions]
            if len(set(bboxes)) == 1:
                static_count += 1
                print(f"WARNING: Static player {name}: bbox={bboxes[0]}")
            else:
                movement_count += 1
                diff = np.abs(np.array(bboxes[-1]) - np.array(bboxes[0]))
                print(f"[OK] Player {name} moved: f0={bboxes[0]} -> fn={bboxes[-1]}, delta={diff.tolist()}")

    print(f"Players with detected movement: {movement_count}, static: {static_count}")
    assert movement_count > 0, "All players are static - possible fake data!"

    # Verify Ball detection
    cur.execute("SELECT COUNT(*) FROM frames WHERE ball_json IS NOT NULL")
    ball_count = cur.fetchone()[0]
    print(f"Frames with ball detected: {ball_count} / {total_rows}")

    # Check Real Madrid anonymity strictly across every single frame in DB
    cur.execute("SELECT frame_idx, players_json FROM frames")
    rma_name_violations = []
    barca_dup_violations = []
    gk_violations = []

    for f_idx, p_json in cur.fetchall():
        players = json.loads(p_json)
        barca_jerseys = set()
        for p in players:
            if p.get("team") == 1:
                if p.get("player_name") != "":
                    rma_name_violations.append((f_idx, p))
                if p.get("full_label") != "Real Madrid":
                    rma_name_violations.append((f_idx, p))
            elif p.get("team") == 0:
                j = p.get("jersey")
                if j in barca_jerseys:
                    barca_dup_violations.append((f_idx, j))
                barca_jerseys.add(j)
                if j == 1 or p.get("slot") == "GK":
                    if p.get("role") != "goalkeeper" or p.get("rating") != 4.5:
                        gk_violations.append((f_idx, p))

    print(f"RMA anonymity violations across entire DB: {len(rma_name_violations)}")
    print(f"Barca duplicate violations across entire DB: {len(barca_dup_violations)}")
    print(f"GK Joan Garcia violations across entire DB: {len(gk_violations)}")
    assert len(rma_name_violations) == 0
    assert len(barca_dup_violations) == 0
    assert len(gk_violations) == 0

    conn.close()
    print("Database integrity check PASSED without errors!")

if __name__ == "__main__":
    check_db()
