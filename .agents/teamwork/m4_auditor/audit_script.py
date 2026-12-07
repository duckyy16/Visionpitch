import sqlite3
import json
import os
import sys

db_path = "outputs/barca_100m_tracking.db"
progress_path = "outputs/barca_100m_tracking_progress.json"

print(f"=== AUDITING SQLITE DB: {db_path} ===")
if not os.path.exists(db_path):
    print("ERROR: Database file does not exist!")
    sys.exit(1)

conn = sqlite3.connect(db_path)
c = conn.cursor()

c.execute("PRAGMA journal_mode;")
journal_mode = c.fetchone()[0]
print(f"Journal Mode: {journal_mode}")

c.execute("PRAGMA synchronous;")
synchronous = c.fetchone()[0]
print(f"Synchronous: {synchronous}")

c.execute("PRAGMA table_info(frames);")
table_info = c.fetchall()
print(f"Table columns: {table_info}")

c.execute("PRAGMA index_list(frames);")
indexes = c.fetchall()
print(f"Indexes on frames: {indexes}")

c.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
count, min_idx, max_idx = c.fetchone()
print(f"Frame Count: {count}, Min frame_idx: {min_idx}, Max frame_idx: {max_idx}")

# Inspect Hungarian matching and duplicates
print("\n=== AUDITING HUNGARIAN MATCHING & DUPLICATES ===")
c.execute("SELECT frame_idx, players_json FROM frames ORDER BY frame_idx")
duplicate_found = False
total_frames_checked = 0
total_barca_players = 0
total_rma_players = 0
rma_with_name = []
out_of_bounds = []

for frame_idx, p_json in c.fetchall():
    total_frames_checked += 1
    players = json.loads(p_json)
    barca_ids = []
    for p in players:
        team = p.get("team")
        pid = p.get("player_id") or p.get("id")
        name = p.get("name")
        box = p.get("box") or p.get("bbox")
        
        if team == "barca" or team == "FC Barcelona":
            total_barca_players += 1
            if pid in barca_ids:
                print(f"DUPLICATE Barca player ID {pid} in frame {frame_idx}!")
                duplicate_found = True
            barca_ids.append(pid)
        elif team in ("madrid", "real_madrid", "Real Madrid", "rma"):
            total_rma_players += 1
            if name is not None and name != "" and name != "Real Madrid":
                rma_with_name.append((frame_idx, p))
                
        # Pitch boundary check
        if box:
            x1, y1, x2, y2 = box
            u = (x1 + x2) / 2.0
            v = y2
            bh = y2 - y1
            # Filter condition from spec: 245 <= v <= 960, 20 <= u <= 1900, 26 <= bh <= 115
            # Check if any detected player severely violates these boundaries
            if not (20 <= u <= 1900 and 245 <= v <= 960 and 26 <= bh <= 115):
                out_of_bounds.append((frame_idx, pid, (u, v, bh)))

print(f"Frames checked: {total_frames_checked}")
print(f"Duplicate Barca player IDs found: {duplicate_found}")
print(f"Total Barca player detections: {total_barca_players}")
print(f"Total RMA player detections: {total_rma_players}")
print(f"RMA detections with named identity: {len(rma_with_name)}")
if rma_with_name:
    print(f"Sample RMA with name: {rma_with_name[:5]}")
print(f"Detections outside pitch boundary filter: {len(out_of_bounds)}")
if out_of_bounds:
    print(f"Sample out of bounds: {out_of_bounds[:5]}")

# Inspect Joan Garcia configuration
print("\n=== AUDITING JOAN GARCIA (#1, GK) CONFIGURATION ===")
c.execute("SELECT frame_idx, players_json FROM frames WHERE frame_idx = 0")
row = c.fetchone()
if row:
    players = json.loads(row[1])
    jg = [p for p in players if p.get("player_id") == 1 or p.get("number") == 1 or p.get("name") == "Joan García"]
    print(f"Joan Garcia in frame 0: {jg}")

# Check progress JSON
print("\n=== AUDITING PROGRESS JSON ===")
if os.path.exists(progress_path):
    with open(progress_path) as f:
        prog = json.load(f)
    print(json.dumps(prog, indent=2))
else:
    print(f"Progress file {progress_path} missing!")

conn.close()
