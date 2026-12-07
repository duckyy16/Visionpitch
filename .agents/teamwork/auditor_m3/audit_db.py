import sqlite3
import json
import pathlib
import sys

db_path = pathlib.Path(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\outputs\barca_100m_tracking.db")
prog_path = pathlib.Path(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\outputs\barca_100m_tracking_progress.json")

print("=== DATABASE FORENSICS ===")
print(f"DB Exists: {db_path.exists()}")
print(f"DB File Size: {db_path.stat().st_size:,} bytes")

conn = sqlite3.connect(str(db_path))
cur = conn.cursor()

cur.execute("PRAGMA journal_mode;")
print(f"Journal Mode: {cur.fetchone()[0]}")

cur.execute("PRAGMA synchronous;")
print(f"Synchronous: {cur.fetchone()[0]}")

cur.execute("SELECT sql FROM sqlite_master WHERE type IN ('table', 'index');")
for row in cur.fetchall():
    if row[0]:
        print(f"Schema: {row[0].strip()}")

cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;")
count, min_f, max_f = cur.fetchone()
print(f"Frames Row Count: {count:,}, Min Frame: {min_f}, Max Frame: {max_f}")

cur.execute("SELECT COUNT(DISTINCT frame_idx) FROM frames;")
distinct_count = cur.fetchone()[0]
print(f"Distinct Frame Count: {distinct_count:,}")

# Sample inspections across different frame zones
test_frames = [0, 100, 500, 1000, 5000, 15000, 20000, min(max_f, 22500)]
print("\n=== SAMPLE FRAME ROW INSPECTIONS ===")
for fi in test_frames:
    cur.execute("SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx = ?;", (fi,))
    row = cur.fetchone()
    if not row:
        print(f"Frame {fi}: NOT FOUND")
        continue
    
    players = json.loads(row[1]) if row[1] else []
    ball = json.loads(row[2]) if row[2] else None
    clock = json.loads(row[3]) if row[3] else {}
    lines = json.loads(row[4]) if row[4] else None
    
    barca_players = [p for p in players if p.get("team") == 0]
    rma_players = [p for p in players if p.get("team") == 1]
    
    # Check Joan Garcia
    jg = next((p for p in barca_players if p.get("jersey") == 1 or p.get("slot") == "GK"), None)
    jg_info = f"JG(#1): role={jg.get('role')} rating={jg.get('rating')} name='{jg.get('player_name')}'" if jg else "JG(#1): None"
    
    # Check RMA anonymity
    rma_names = [p.get("player_name") for p in rma_players if p.get("player_name")]
    rma_clean = (len(rma_names) == 0)
    
    # Check boundary compliance of all players
    v_bounds_ok = all(245.0 <= p.get("v", 500.0) <= 960.0 for p in players)
    
    print(f"Frame {fi:6d} | Total Players: {len(players):2d} (Barca: {len(barca_players):2d}, RMA: {len(rma_players):2d}) | Ball: {'Yes' if ball else 'None'} | Clock: {clock.get('clock_str')} (m:{clock.get('minute')}) | Lines: {'Yes' if lines else 'None'} | RMA Clean: {rma_clean} | V-Bounds OK: {v_bounds_ok} | {jg_info}")

conn.close()

print("\n=== PROGRESS FILE FORENSICS ===")
if prog_path.exists():
    prog_data = json.loads(prog_path.read_text(encoding="utf-8"))
    print(json.dumps(prog_data, indent=2))
else:
    print("Progress file NOT FOUND")
