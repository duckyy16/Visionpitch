# Project: TactiVision 100-Minute El Clásico Architecture

## Architecture
TactiVision processes full-match 1080p tactical broadcast video (`data/barca_vs_real_tactical_cam.webm`, 150,110 frames @ 25 FPS) into high-performance interactive visualizations.
The system is structured into four decoupled layers:
1. **Offline GPU Batch Processing Engine (`track_full_match_100m_batch.py`)**:
   - Ultralytics YOLOv11 + ByteTrack/DeepSORT running with PyTorch CUDA FP16.
   - Spatial boundary filter ($245 \le v \le 960, 20 \le u \le 1900, 26 \le bh \le 115$) eliminating sidelines, coaching zones, and benches.
   - Strict 1-to-1 Hungarian bipartite matching (`scipy.optimize.linear_sum_assignment`) preventing duplicate Barcelona player IDs.
   - Match timeline substitution logic (Starting 11 -> Koundé 55', Olmo & Ferran 68', Lewandowski 75', Gavi 82').
   - Real Madrid anonymous bounding boxes (clean box with white corners, strictly NO names/labels).
   - Joan García (#1, GK) specialized performance stats (Rating 4.5, 4 saves, 28/34 passing) and outfield heatmap suppression.
   - Batch insert transactions committing every 500 frames into SQLite.
   - Atomic progress reporting to `outputs/barca_100m_tracking_progress.json`.

2. **Persistent Storage Layer (`outputs/barca_100m_tracking.db`)**:
   - SQLite 3 database with Write-Ahead Logging (`PRAGMA journal_mode = WAL;`) and `synchronous = NORMAL`.
   - Table `frames (frame_idx INTEGER PRIMARY KEY, players_json TEXT NOT NULL, ball_json TEXT, clock_json TEXT, lines_json TEXT)`.
   - Primary key index on `frame_idx` providing <1ms range retrieval for 100-frame windows.

3. **Backend Service Layer (`server.py`)**:
   - FastAPI application serving static assets and JSON endpoints on `127.0.0.1:8000`.
   - Sliding window endpoint: `GET /api/match-center/frames-window?start={start}&count={count}`.
     - Direct string joining of database JSON columns yielding <1ms latency.
     - Edge handling: returns HTTP 200 with `{}` if frames not yet reached, along with `max_available_frame`.
   - Progress endpoint: `GET /api/tracking/100m-progress` returning total frames, processed frames, percent, fps, and eta.

4. **Web UI Presentation Layer (`web/app.js`, `web/index.html`)**:
   - Dynamic client-side sliding window buffer (`FRAME_BUFFER`) with 400-frame chunks and 120-frame prefetch.
   - Elimination of the hardcoded `if (frameIdx < 500)` restriction in `_getNearestFrameObj`.
   - Elimination of the second-19 playback freeze by linking 100-minute video (`150,110` frames).
   - Unified match clock formatter rendering accurate times up to `100:00` without string truncation.

---

## Feature Inventory
| # | Feature | Description | Milestone | Source |
|---|---------|-------------|-----------|--------|
| F1.1 | SQLite Database Creation | Create `outputs/barca_100m_tracking.db` | M1 | R1 |
| F1.2 | Schema Definition | Table `frames (frame_idx INTEGER PRIMARY KEY, players_json TEXT, ball_json TEXT, clock_json TEXT, lines_json TEXT)` | M1 | R1 |
| F1.3 | WAL Mode & Indexing | Enable WAL mode (`PRAGMA journal_mode = WAL;`) and index `frame_idx` for <1ms query retrieval | M1 | R1 |
| F2.1 | Batch GPU Tracker Script | Implement `track_full_match_100m_batch.py` running YOLO + ByteTrack FP16 on CUDA | M1 | R2 |
| F2.2 | Pitch Boundary Filter | Exclude sidelines/coaches via $245 \le v \le 960, 20 \le u \le 1900, 26 \le bh \le 115$ | M1 | R2 |
| F2.3 | Hungarian Assignment | Strict 1-to-1 bipartite matching (`linear_sum_assignment`) preventing duplicate Barcelona players | M1 | R2 |
| F2.4 | Substitution Timeline | Accurate lineup from 0' to 100' (Start 11; 55' Koundé; 68' Olmo, Ferran; 75' Lewandowski; 82' Gavi) | M1 | R2 |
| F2.5 | Real Madrid Anonymity | Clean bounding boxes only, strictly NO names or text labels | M1 | R2 |
| F2.6 | Joan García GK Config | Specialized performance view (Rating 4.5, 4 saves, 28/34 passing, no outfield heatmap) | M1 | R2 |
| F2.7 | 500-Frame Batch Commit | Batch commit SQLite inserts every 500 frames for transactional throughput | M1 | R2 |
| F2.8 | Initial Batch & Full Launch | Process & verify initial batch (500–1,000 frames) in SQLite and launch full-match background job | M4 | R2 |
| F2.9 | Progress File Output | Emit atomic `outputs/barca_100m_tracking_progress.json` on each commit | M1 | R2 |
| F3.1 | Frames Window API | `GET /api/match-center/frames-window?start={start}&count={count}` serving windows in <1ms | M2 | R3 |
| F3.2 | Progress API | `GET /api/tracking/100m-progress` returning total, processed, percent, fps, eta | M2 | R3 |
| F3.3 | API Edge Handling | Return empty dict with max_available_frame on bounds overrun without 404/500 | M2 | R3 |
| F4.1 | Remove 500-Frame Restriction | Remove `if (frameIdx < 500)` in `_getNearestFrameObj` in `web/app.js` | M3 | R4 |
| F4.2 | Client Sliding Window Buffer | Dynamic `FRAME_BUFFER` fetching surrounding chunks on demand during playback & scrub | M3 | R4 |
| F4.3 | Smooth 100-Minute Playback | Seamless HTML5 video playback without pausing at second 19 | M3 | R4 |
| F4.4 | 100:00 Clock Display | Correct clock rendering up to 100:00 across all UI elements | M3 | R4 |
| F4.5 | UI Error-Free Scrubbing | No console errors or UI freezes when navigating any portion of the match | M3 | R4 |

---

## Milestones
| # | Name | Scope | Dependencies | Status |
|---|------|-------|-------------|--------|
| M1 | Data Storage & GPU Tracking Engine | F1.1, F1.2, F1.3, F2.1, F2.2, F2.3, F2.4, F2.5, F2.6, F2.7, F2.9 | none | DONE |
| M2 | Backend API in server.py | F3.1, F3.2, F3.3 | M1 Contract | DONE |
| M3 | Web UI Sliding Window & 100m Sync | F4.1, F4.2, F4.3, F4.4, F4.5 | M2 Contract | DONE |
| M4 | Final Milestone & Full Match Execution | F2.8, 100% E2E test verification, full match background run | M1, M2, M3, E2E Track | IN_PROGRESS (37,500+/150,110 frames, ~14 FPS on GPU) |

---

## Interface Contracts

### 1. Database Schema (`outputs/barca_100m_tracking.db`)
- **Table**: `frames`
  - `frame_idx INTEGER PRIMARY KEY`
  - `players_json TEXT NOT NULL` (JSON array of player objects)
  - `ball_json TEXT` (JSON object with x, y, u, v, w, h or null)
  - `clock_json TEXT` (JSON object: `{ "minute": int, "second": int, "extra": int, "half": "1H"|"2H"|"ET" }`)
  - `lines_json TEXT` (JSON array or null)
- **PRAGMA**:
  - `PRAGMA journal_mode = WAL;`
  - `PRAGMA synchronous = NORMAL;`

### 2. Backend API Endpoint Contracts
- `GET /api/match-center/frames-window?start={start}&count={count}`
  - Response:
    ```json
    {
      "ok": true,
      "start": 0,
      "count": 100,
      "returned": 100,
      "max_available_frame": 1000,
      "frames": {
        "0": { "players": [...], "ball": {...}, "clock": {...}, "lines": [...] },
        ...
      }
    }
    ```
  - Performance requirement: `< 1.0 ms` query execution.
- `GET /api/tracking/100m-progress`
  - Response:
    ```json
    {
      "ok": true,
      "is_running": true,
      "total_frames": 150110,
      "processed_frames": 1000,
      "percent": 0.67,
      "fps": 48.5,
      "eta_seconds": 3074.4,
      "eta_formatted": "51m 14s",
      "updated_at": "2026-11-09T15:35:00Z"
    }
    ```

### 3. Frontend Sliding Window Buffer Contract
- Client buffer `FRAME_BUFFER`:
  - `chunkSize`: 400 frames
  - `prefetchThreshold`: 120 frames before buffer exhaustion
  - `maxCachedFrames`: 3,000 frames (pruned based on distance from current playhead)
  - Frame lookup API: `_getNearestFrameObj(frameIdx)` uses tolerance delta search ($\pm 15$ frames) unconditionally across all frames.

---

## Code Layout
- `track_full_match_100m_batch.py`: Full match offline GPU batch tracking script.
- `server.py`: FastAPI server handling static files, match-center API, and progress API.
- `web/app.js`: Client-side logic, sliding window buffer, canvas overlay renderer, clock formatter.
- `web/index.html`: Client layout, scoreboard, video stage, clock DOM elements.
- `outputs/barca_100m_tracking.db`: Primary SQLite database file (WAL mode).
- `outputs/barca_100m_tracking_progress.json`: Real-time tracking progress log.
- `tests/`: Automated unit and E2E verification test suites.
