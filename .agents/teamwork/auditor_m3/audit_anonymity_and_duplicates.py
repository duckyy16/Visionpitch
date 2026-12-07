import sqlite3
import json
import pathlib

db_path = pathlib.Path(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\outputs\barca_100m_tracking.db")
conn = sqlite3.connect(str(db_path))
cur = conn.cursor()

cur.execute("SELECT COUNT(*) FROM frames;")
total_frames = cur.fetchone()[0]
print(f"Auditing RMA anonymity across all {total_frames:,} frames in DB...")

cur.execute("SELECT frame_idx, players_json FROM frames;")
violations = []
checked_frames = 0
rma_detections = 0
barca_duplicates = 0

while True:
    rows = cur.fetchmany(5000)
    if not rows:
        break
    for fi, p_json in rows:
        checked_frames += 1
        players = json.loads(p_json)
        barca_jerseys = set()
        for p in players:
            if p.get("team") == 1: # RMA
                rma_detections += 1
                p_name = p.get("player_name")
                if p_name:
                    violations.append((fi, p.get("id"), p_name))
            elif p.get("team") == 0: # Barca
                j = p.get("jersey")
                if j in barca_jerseys:
                    barca_duplicates += 1
                barca_jerseys.add(j)

conn.close()

print(f"Checked frames: {checked_frames:,}")
print(f"Total RMA player detections: {rma_detections:,}")
print(f"RMA anonymity violations (non-empty player_name): {len(violations)}")
print(f"Barcelona duplicate jersey instances in a frame: {barca_duplicates}")
if violations:
    print(f"Sample violations: {violations[:5]}")
