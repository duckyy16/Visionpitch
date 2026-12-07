import sqlite3
import json

DB_PATH = 'outputs/barca_100m_tracking.db'

print(f"Connecting to {DB_PATH}...")
con = sqlite3.connect(DB_PATH)
con.row_factory = sqlite3.Row
cur = con.cursor()

# Check row counts
row_stats = cur.execute("SELECT COUNT(*), MIN(frame_idx), MAX(frame_idx) FROM frames;").fetchone()
count, min_f, max_f = row_stats[0], row_stats[1], row_stats[2]
print(f"Total frames in DB: {count}, range: [{min_f}, {max_f}]")

step = max(1, count // 3000)
cur.execute(f"SELECT frame_idx, players_json, ball_json, clock_json FROM frames WHERE frame_idx % {step} == 0")
sampled_rows = cur.fetchall()
print(f"Auditing {len(sampled_rows)} sampled frames (step={step})...")

total_rma_players = 0
rma_violations = 0

total_barca_players = 0
barca_dup_violations = 0

joan_garcia_found = 0
joan_garcia_ratings = set()

# Boundary limits: 245 <= v <= 960, 20 <= u <= 1900, 26 <= bh <= 115
boundary_checked = 0
boundary_violations = 0

for row in sampled_rows:
    f_idx = row['frame_idx']
    players_raw = row['players_json']
    if not players_raw:
        continue
    players = json.loads(players_raw)

    barca_jerseys = set()

    for p in players:
        team = p.get('team')
        pname = p.get('player_name', '')
        jnum = p.get('jersey')
        bbox = p.get('bbox', [])
        u = p.get('u')
        v = p.get('v')

        # Check boundary filter
        if bbox and len(bbox) == 4 and u is not None and v is not None:
            bh = bbox[3]
            boundary_checked += 1
            # Note: Boundary filter in track_full_match_100m_batch is:
            # 245 <= v <= 960, 20 <= u <= 1900, 26 <= bh <= 115
            if not (20 <= u <= 1900 and 245 <= v <= 960 and 26 <= bh <= 115):
                boundary_violations += 1
                if boundary_violations <= 5:
                    print(f"Boundary violation frame {f_idx}: u={u}, v={v}, bh={bh}")

        # Real Madrid anonymity
        if team == 1:
            total_rma_players += 1
            if pname != "":
                rma_violations += 1
                if rma_violations <= 5:
                    print(f"RMA name violation frame {f_idx}: player_name='{pname}'")
            # Also check if any RMA text labels contain names of Madrid players
            full_label = p.get('full_label', '')
            label = p.get('label', '')
            if any(name in (full_label + label).lower() for name in ['vinicius', 'mbappe', 'bellingham', 'valverde', 'modric', 'courtois', 'rodrygo']):
                rma_violations += 1

        # Barca duplicate check
        if team == 0:
            total_barca_players += 1
            if jnum is not None:
                if jnum in barca_jerseys:
                    barca_dup_violations += 1
                    if barca_dup_violations <= 5:
                        print(f"Barca dup violation frame {f_idx}: duplicate jersey {jnum}")
                barca_jerseys.add(jnum)

            # Joan Garcia check
            if jnum == 1:
                joan_garcia_found += 1
                joan_garcia_ratings.add(p.get('rating'))

print(f"\nAudit completed:")
print(f"- Total RMA player detections checked: {total_rma_players}")
print(f"- Real Madrid anonymity violations: {rma_violations}")
print(f"- Total Barca player detections checked: {total_barca_players}")
print(f"- Barca 1-to-1 Hungarian duplicate violations: {barca_dup_violations}")
print(f"- Joan Garcia (#1) appearances: {joan_garcia_found}, distinct ratings: {joan_garcia_ratings}")
print(f"- Boundary checks: {boundary_checked}, boundary violations: {boundary_violations}")

con.close()
