import sqlite3
import time
import queue
import threading
from pathlib import Path
from fastapi import FastAPI, Query, Response
from fastapi.testclient import TestClient
import concurrent.futures

app = FastAPI()

_tracking_pool = queue.LifoQueue(maxsize=32)
_max_frame_cache = {"val": None, "time": 0.0, "db_path": None}
_cache_lock = threading.Lock()
_db_exists_cache = {}

def _check_db_exists(path_str: str) -> bool:
    cached = _db_exists_cache.get(path_str)
    if cached is not None:
        return cached
    exists = Path(path_str).exists()
    if exists:
        _db_exists_cache[path_str] = True
    return exists

def _acquire_conn(db_path_str: str) -> sqlite3.Connection:
    try:
        conn = _tracking_pool.get_nowait()
    except queue.Empty:
        conn = sqlite3.connect(db_path_str, timeout=10.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA mmap_size = 268435456;")
        conn.execute("PRAGMA cache_size = -64000;")
        conn.execute("PRAGMA busy_timeout = 5000;")
    return conn

def _release_conn(conn: sqlite3.Connection):
    try:
        _tracking_pool.put_nowait(conn)
    except queue.Full:
        try:
            conn.close()
        except Exception:
            pass

def _get_max_available_frame(conn: sqlite3.Connection, db_path_str: str) -> int:
    now = time.monotonic()
    if (
        _max_frame_cache["val"] is not None
        and _max_frame_cache["db_path"] == db_path_str
        and (now - _max_frame_cache["time"]) < 2.0
    ):
        return _max_frame_cache["val"]

    with _cache_lock:
        now = time.monotonic()
        if (
            _max_frame_cache["val"] is not None
            and _max_frame_cache["db_path"] == db_path_str
            and (now - _max_frame_cache["time"]) < 2.0
        ):
            return _max_frame_cache["val"]

        cur = conn.cursor()
        cur.execute("SELECT MAX(frame_idx) FROM frames;")
        row = cur.fetchone()
        max_avail = row[0] if row and row[0] is not None else 0
        _max_frame_cache["val"] = max_avail
        _max_frame_cache["time"] = now
        _max_frame_cache["db_path"] = db_path_str
        return max_avail

@app.get("/api/match-center/frames-window")
async def get_match_center_frames_window(
    start: int = Query(0, ge=0),
    count: int = Query(100, ge=0, le=1000)
):
    db_path_str = "outputs/barca_100m_tracking.db"
    if not _check_db_exists(db_path_str):
        resp_str = (
            f'{{"ok":true,"start":{start},"count":{count},"returned":0,'
            f'"max_available_frame":0,"frames":{{}},"query_time_ms":0.0}}'
        )
        return Response(content=resp_str, media_type="application/json")

    conn = _acquire_conn(db_path_str)
    try:
        max_avail = _get_max_available_frame(conn, db_path_str)
        effective_count = min(max(count, 0), 1000)

        if start > max_avail or effective_count == 0:
            resp_str = (
                f'{{"ok":true,"start":{start},"count":{count},"returned":0,'
                f'"max_available_frame":{max_avail},"frames":{{}},"query_time_ms":0.0}}'
            )
            return Response(content=resp_str, media_type="application/json")

        cur = conn.cursor()
        t0 = time.perf_counter()
        cur.execute(
            """
            SELECT frame_idx, players_json, ball_json, clock_json, lines_json
            FROM frames
            WHERE frame_idx >= ? AND frame_idx < ?
            ORDER BY frame_idx ASC;
            """,
            (start, start + effective_count),
        )
        rows = cur.fetchall()
        query_ms = (time.perf_counter() - t0) * 1000.0

        frame_chunks = [
            f'"{r[0]}":{{"players":{r[1]},"ball":{r[2] or "null"},"clock":{r[3] or "{}"},"lines":{r[4] or "null"}}}'
            for r in rows
        ]
        frames_json_str = ",".join(frame_chunks)

        resp_str = (
            f'{{"ok":true,"start":{start},"count":{count},"returned":{len(rows)},'
            f'"max_available_frame":{max_avail},"frames":{{{frames_json_str}}},'
            f'"query_time_ms":{round(query_ms, 3)}}}'
        )
        return Response(content=resp_str, media_type="application/json")
    finally:
        _release_conn(conn)

# Test 1: Single-thread TestClient (100 requests)
client = TestClient(app)
r_warmup = client.get("/api/match-center/frames-window?start=0&count=100")
assert r_warmup.status_code == 200

latencies = []
client_times = []
for i in range(100):
    t_c0 = time.perf_counter()
    r = client.get("/api/match-center/frames-window?start=0&count=100")
    t_c1 = time.perf_counter()
    client_times.append((t_c1 - t_c0) * 1000.0)
    latencies.append(r.json()["query_time_ms"])

avg_lat = sum(latencies) / len(latencies)
print(f"Single-thread TestClient query_time_ms over 100 requests: avg={avg_lat:.3f}ms, min={min(latencies):.3f}ms, max={max(latencies):.3f}ms")
print(f"Client elapsed ms: avg={sum(client_times)/len(client_times):.3f}ms")
assert avg_lat < 1.0, f"Average query latency must be <1.0ms, got {avg_lat:.3f}ms"
print("PASS: Single-thread < 1.0 ms!")

# Test 2: 16 threads concurrency (600 requests)
def worker(n):
    c = TestClient(app)
    res = []
    for j in range(n):
        s = (j * 37) % 400
        resp = c.get(f"/api/match-center/frames-window?start={s}&count=100")
        assert resp.status_code == 200
        res.append(resp.json()["query_time_ms"])
    return res

with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
    futs = [ex.submit(worker, 600 // 16) for _ in range(16)]
    all_lats = []
    for f in concurrent.futures.as_completed(futs):
        all_lats.extend(f.result())

avg_conc = sum(all_lats) / len(all_lats)
p95_conc = sorted(all_lats)[int(len(all_lats) * 0.95)]
print(f"16-thread Concurrency over {len(all_lats)} requests: avg={avg_conc:.3f}ms, p95={p95_conc:.3f}ms, min={min(all_lats):.3f}ms, max={max(all_lats):.3f}ms")
