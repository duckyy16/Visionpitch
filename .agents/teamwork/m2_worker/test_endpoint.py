import time
from fastapi import FastAPI, Query, Response
from fastapi.testclient import TestClient
import sqlite3

app = FastAPI()

db_path = 'outputs/barca_100m_tracking.db'

def get_db():
    conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
    conn.execute('PRAGMA journal_mode = WAL;')
    conn.execute('PRAGMA synchronous = NORMAL;')
    conn.execute('PRAGMA mmap_size = 268435456;')
    conn.execute('PRAGMA cache_size = -64000;')
    conn.execute('PRAGMA busy_timeout = 5000;')
    return conn

@app.get("/api/match-center/frames-window")
def get_frames_window(start: int = Query(0, ge=0), count: int = Query(100, ge=0)):
    t0 = time.perf_counter()
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT MAX(frame_idx) FROM frames;")
    max_row = cursor.fetchone()
    max_avail = max_row[0] if max_row and max_row[0] is not None else 0

    if start > max_avail:
        conn.close()
        resp_str = f'{{"ok":true,"start":{start},"count":{count},"returned":0,"max_available_frame":{max_avail},"frames":{{}}}}'
        return Response(content=resp_str, media_type="application/json")

    cursor.execute(
        """
        SELECT frame_idx, players_json, ball_json, clock_json, lines_json
        FROM frames
        WHERE frame_idx >= ? AND frame_idx < ?
        ORDER BY frame_idx ASC;
        """,
        (start, start + count),
    )
    rows = cursor.fetchall()
    conn.close()

    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] if r[2] else "null"},"clock":{r[3] if r[3] else "{}"},"lines":{r[4] if r[4] else "null"}}}'
        for r in rows
    ]
    frames_json_str = ','.join(frame_chunks)
    query_ms = (time.perf_counter() - t0) * 1000.0

    resp_str = (
        f'{{"ok":true,"start":{start},"count":{count},"returned":{len(rows)},'
        f'"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},'
        f'"query_time_ms":{round(query_ms, 3)}}}'
    )
    return Response(content=resp_str, media_type="application/json")

client = TestClient(app)
resp = client.get("/api/match-center/frames-window?start=0&count=100")
assert resp.status_code == 200
data = resp.json()
assert data["ok"] is True
assert data["start"] == 0
assert data["count"] == 100
assert data["returned"] == 100
assert data["max_available_frame"] == 499
assert "0" in data["frames"]
assert "99" in data["frames"]
assert len(data["frames"]["0"]["players"]) == 22
assert "ball" in data["frames"]["0"]
print("Success! TestClient received valid response, query_time_ms:", data["query_time_ms"])

resp_edge = client.get("/api/match-center/frames-window?start=10000&count=100")
assert resp_edge.status_code == 200
data_edge = resp_edge.json()
assert data_edge["ok"] is True
assert data_edge["returned"] == 0
assert data_edge["frames"] == {}
assert data_edge["max_available_frame"] == 499
print("Edge test passed! returned=0, frames={}")
