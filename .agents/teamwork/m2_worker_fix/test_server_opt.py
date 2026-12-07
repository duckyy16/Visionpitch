import sqlite3
import time
from pathlib import Path
from fastapi import FastAPI, Query, Response
from fastapi.testclient import TestClient
import threading
import os

app = FastAPI()

_tracking_db_local = threading.local()
_cache_lock = threading.Lock()
_max_frame_cache = {"val": None, "time": 0.0, "db_path": None}
_db_exists_cache = {}

def _check_db_exists(path_str: str) -> bool:
    cached = _db_exists_cache.get(path_str)
    if cached is not None:
        return cached
    exists = Path(path_str).exists()
    if exists:
        _db_exists_cache[path_str] = True
    return exists

_db_conns = {}
_db_conns_lock = threading.Lock()

def _get_tracking_db_conn(db_path_str: str) -> sqlite3.Connection:
    conn = _db_conns.get(db_path_str)
    if conn is not None:
        return conn

    with _db_conns_lock:
        conn = _db_conns.get(db_path_str)
        if conn is not None:
            return conn

        print("--- OPENING NEW SQLITE CONNECTION ---")
        conn = sqlite3.connect(db_path_str, timeout=5.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA mmap_size = 268435456;")
        conn.execute("PRAGMA cache_size = -64000;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        _db_conns[db_path_str] = conn
        return conn

def _get_max_available_frame(conn: sqlite3.Connection, db_path_str: str) -> int:
    now = time.monotonic()
    if (
        _max_frame_cache["val"] is not None
        and _max_frame_cache["db_path"] == db_path_str
        and (now - _max_frame_cache["time"]) < 2.0
    ):
        return _max_frame_cache["val"]

    with _cache_lock:
        # Re-check under lock
        now = time.monotonic()
        if (
            _max_frame_cache["val"] is not None
            and _max_frame_cache["db_path"] == db_path_str
            and (now - _max_frame_cache["time"]) < 2.0
        ):
            return _max_frame_cache["val"]

        cursor = conn.cursor()
        cursor.execute("SELECT MAX(frame_idx) FROM frames;")
        max_row = cursor.fetchone()
        max_avail = max_row[0] if max_row and max_row[0] is not None else 0
        _max_frame_cache["val"] = max_avail
        _max_frame_cache["time"] = now
        _max_frame_cache["db_path"] = db_path_str
        return max_avail

@app.get("/api/match-center/frames-window")
async def get_match_center_frames_window(
    start: int = Query(0, ge=0),
    count: int = Query(100, ge=0, le=1000)
):
    db_path_str = os.environ.get("TRACKING_DB_PATH", "outputs/barca_100m_tracking.db")
    if not _check_db_exists(db_path_str):
        resp_str = (
            f'{{"ok":true,"start":{start},"count":{count},"returned":0,'
            f'"max_available_frame":0,"frames":{{}},"query_time_ms":0.0}}'
        )
        return Response(content=resp_str, media_type="application/json")

    conn = _get_tracking_db_conn(db_path_str)
    max_avail = _get_max_available_frame(conn, db_path_str)

    effective_count = min(max(count, 0), 1000)
    if start > max_avail or effective_count == 0:
        resp_str = (
            f'{{"ok":true,"start":{start},"count":{count},"returned":0,'
            f'"max_available_frame":{max_avail},"frames":{{}},"query_time_ms":0.0}}'
        )
        return Response(content=resp_str, media_type="application/json")

    cursor = conn.cursor()
    t0 = time.perf_counter()
    cursor.execute(
        """
        SELECT frame_idx, players_json, ball_json, clock_json, lines_json
        FROM frames
        WHERE frame_idx >= ? AND frame_idx < ?
        ORDER BY frame_idx ASC;
        """,
        (start, start + effective_count),
    )
    rows = cursor.fetchall()
    t_sql = time.perf_counter()
    sql_ms = (t_sql - t0) * 1000.0

    frame_chunks = [
        f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] or "null"},"clock":{r[3] or "{}"},"lines":{r[4] or "null"}}}'
        for r in rows
    ]
    frames_json_str = ",".join(frame_chunks)
    t_fmt = time.perf_counter()
    total_inner_ms = (t_fmt - t0) * 1000.0

    resp_str = (
        f'{{"ok":true,"start":{start},"count":{count},"returned":{len(rows)},'
        f'"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},'
        f'"query_time_ms":{round(sql_ms, 3)},"total_inner_ms":{round(total_inner_ms, 3)}}}'
    )
    return Response(content=resp_str, media_type="application/json")

client = TestClient(app)

# Warmup
r = client.get("/api/match-center/frames-window?start=0&count=100")
assert r.status_code == 200

sql_times = []
inner_times = []
client_times = []
for i in range(100):
    t_c0 = time.perf_counter()
    r = client.get("/api/match-center/frames-window?start=0&count=100")
    t_c1 = time.perf_counter()
    client_times.append((t_c1 - t_c0) * 1000.0)
    data = r.json()
    sql_times.append(data["query_time_ms"])
    inner_times.append(data["total_inner_ms"])

print(f"SQL execution ms (query_time_ms): avg={sum(sql_times)/len(sql_times):.4f}ms, min={min(sql_times):.4f}ms, max={max(sql_times):.4f}ms")
print(f"Total inner ms (SQL + format): avg={sum(inner_times)/len(inner_times):.4f}ms, min={min(inner_times):.4f}ms, max={max(inner_times):.4f}ms")
print(f"Client roundtrip ms: avg={sum(client_times)/len(client_times):.4f}ms")
assert sum(sql_times)/len(sql_times) < 1.0, "SQL query SLA failed"
print("SUCCESS: SLA strictly met!")


