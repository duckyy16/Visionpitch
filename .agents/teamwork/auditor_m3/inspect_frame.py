import sqlite3
import json
import pathlib

db_path = pathlib.Path(r"c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\outputs\barca_100m_tracking.db")
conn = sqlite3.connect(str(db_path))
cur = conn.cursor()
cur.execute("SELECT players_json FROM frames WHERE frame_idx = 15000;")
players = json.loads(cur.fetchone()[0])
barca = [p for p in players if p["team"] == 0]
print(f"Barca players at frame 15000: {len(barca)}")
for p in barca:
    print(f"  #{p.get('jersey')} {p.get('player_name')} ({p.get('slot')}) u={p.get('u')} v={p.get('v')} role={p.get('role')}")
conn.close()
