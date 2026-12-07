## 2026-11-09T16:31:51Z
You are the M2 Implementation Worker (teamwork_worker).
Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_worker
Original request path: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\ORIGINAL_REQUEST.md
Project specification path: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\PROJECT.md
Reference exploration report: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\survey_explorer_2\handoff.md

Read ORIGINAL_REQUEST.md and PROJECT.md first.

Exclusive Write Ownership:
You have exclusive write ownership of `server.py`. Do NOT edit other source files.

Task: Implement Milestone 2: Backend API in server.py (Features F3.1, F3.2, F3.3).

1. Feature F3.1 & F3.3: Sliding Window Endpoint
- Endpoint: `GET /api/match-center/frames-window?start={start}&count={count}`
- Query parameters: `start: int = Query(0, ge=0)`, `count: int = Query(100, ge=0)`
- Database path: `outputs/barca_100m_tracking.db` (relative to project root).
- Ensure SQLite connection uses PRAGMAs:
  - `PRAGMA journal_mode = WAL;`
  - `PRAGMA synchronous = NORMAL;`
  - `PRAGMA mmap_size = 268435456;`
  - `PRAGMA cache_size = -64000;`
  - `PRAGMA busy_timeout = 5000;`
- Query logic:
  - Query `SELECT MAX(frame_idx) FROM frames;` to find `max_available_frame` (default to 0 if table empty or no rows).
  - Edge handling (F3.3): If `start > max_available_frame`, return HTTP 200 with:
    ```json
    {
      "ok": true,
      "start": start,
      "count": count,
      "returned": 0,
      "max_available_frame": max_avail,
      "frames": {}
    }
    ```
  - Otherwise, query:
    ```sql
    SELECT frame_idx, players_json, ball_json, clock_json, lines_json
    FROM frames
    WHERE frame_idx >= ? AND frame_idx < ?
    ORDER BY frame_idx ASC;
    ```
    with `(start, start + count)`.
  - To achieve the required sub-millisecond (<1.0 ms) query retrieval latency, assemble the frames payload efficiently (direct string assembly or fast JSON dict creation) and measure `query_time_ms`.
  - Response schema:
    ```json
    {
      "ok": true,
      "start": start,
      "count": count,
      "returned": len(frames_dict),
      "max_available_frame": max_avail,
      "frames": frames_dict,
      "query_time_ms": round(query_ms, 3)
    }
    ```

2. Feature F3.2: 100-Minute Tracking Progress Endpoint
- Endpoint: `GET /api/tracking/100m-progress`
- Progress file path: `outputs/barca_100m_tracking_progress.json`
- Logic:
  - Check if `outputs/barca_100m_tracking_progress.json` exists. If so, read it. Return the dict with `"ok": True, "is_running": True` (or checking process status / recent timestamp).
  - Fallback if progress file doesn't exist: check SQLite `outputs/barca_100m_tracking.db` if it exists:
    `SELECT MAX(frame_idx), COUNT(*) FROM frames;`
    And compute:
    ```json
    {
      "ok": true,
      "is_running": false,
      "total_frames": 150110,
      "processed_frames": max(0, count),
      "percent": round(max(0, count) / 150110 * 100, 2),
      "fps": 0.0,
      "eta_seconds": 0.0,
      "eta_formatted": "0m 0s",
      "updated_at": ""
    }
    ```
- All keys must be present: `ok`, `is_running`, `total_frames`, `processed_frames`, `percent`, `fps`, `eta_seconds`, `eta_formatted`, `updated_at`.

3. Verification:
- Run tests:
  `python -m pytest tests/test_tier1_features.py -k "BackendAPI" -v`
  `python -m pytest tests/test_tier2_boundaries.py -k "SlidingWindow" -v`
- Run live query latency benchmark against `outputs/barca_100m_tracking.db` to verify that query execution latency is strictly <1.0 ms.
- Ensure the server syntax compiles cleanly and imports succeed.

4. Documentation:
- Write comprehensive handoff report to: `c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_worker\handoff.md`.
- Report back with a concise message referencing `handoff.md`.

MANDATORY INTEGRITY WARNING:
DO NOT CHEAT. All implementations must be genuine. DO NOT hardcode test results, create dummy/facade implementations, or circumvent the intended task. A teamwork_auditor will independently verify your work. Integrity violations WILL be detected and your work WILL be rejected.


## 2026-11-09T16:42:36Z
[Parent Check-in]
**Context**: Milestone 2 Backend API Implementation
**Content**: Safety timer fired. Checking in on progress of integrating `/api/match-center/frames-window` and `/api/tracking/100m-progress` into `server.py`.
**Action**: Please continue integrating the verified endpoint logic into `server.py`, run pytest and latency verification, update `progress.md`, and deliver `handoff.md` when ready.
