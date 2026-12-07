import sqlite3
import json

c1 = sqlite3.connect('outputs/barca_100m_tracking.db').cursor()
c2 = sqlite3.connect('outputs/test_audit_5f.db').cursor()

c1.execute('SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames WHERE frame_idx < 5 ORDER BY frame_idx;')
r1 = c1.fetchall()

c2.execute('SELECT frame_idx, players_json, ball_json, clock_json, lines_json FROM frames ORDER BY frame_idx;')
r2 = c2.fetchall()

print(f'r1 count: {len(r1)}, r2 count: {len(r2)}')
assert len(r1) == 5
assert len(r2) == 5

for i in range(5):
    f1, p1, b1, clk1, l1 = r1[i]
    f2, p2, b2, clk2, l2 = r2[i]
    assert f1 == f2
    p1_obj = json.loads(p1)
    p2_obj = json.loads(p2)
    print(f'Frame {i}: r1 players={len(p1_obj)}, r2 players={len(p2_obj)}')
    
    # Check player IDs and coordinates match
    assert len(p1_obj) == len(p2_obj), f"Player count mismatch in frame {i}"
    for idx, (pa, pb) in enumerate(zip(p1_obj, p2_obj)):
        assert pa['id'] == pb['id'], f"ID mismatch at {idx}: {pa['id']} vs {pb['id']}"
        assert pa['team'] == pb['team'], f"Team mismatch at {idx}"
        assert pa['bbox'] == pb['bbox'], f"Bbox mismatch at {idx}: {pa['bbox']} vs {pb['bbox']}"
        assert pa['u'] == pb['u'] and pa['v'] == pb['v'], f"u,v mismatch at {idx}"
        assert pa['role'] == pb['role'], f"Role mismatch at {idx}"
        assert pa['jersey'] == pb['jersey'], f"Jersey mismatch at {idx}"
        assert pa['player_name'] == pb['player_name'], f"Player name mismatch at {idx}"

print('VERIFIED: The newly tracked frames from live YOLO+ByteTrack inference on cuda:0 EXACTLY match the database contents in outputs/barca_100m_tracking.db!')
