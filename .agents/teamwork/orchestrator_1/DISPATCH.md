# Dispatch Log

## 2026-11-09T15:18:02Z
Implement the complete 100-minute TactiVision architecture for the match FC Barcelona vs Real Madrid (video: data/barca_vs_real_tactical_cam.webm, 150,110 frames @ 25 FPS).

Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA
Integrity mode: development

## Verification Resources
- Match tactical video: `data/barca_vs_real_tactical_cam.webm` (150,110 frames @ 25 FPS)
- Reference architecture plan: `C:\Users\vdkho\.gemini\antigravity\brain\3e93d67d-be6f-42fc-8c41-6a8e1c56919d\full_match_100m_tracking_plan.md`
- Reference clean tracking logic: `clean_full_match_tracking.py` (Hungarian 1-to-1 bipartite matching and boundary filtering)
- Existing backend and frontend: `server.py`, `web/app.js`, `web/index.html` running on http://127.0.0.1:8000

## Requirements

### R1. SQLite Database Storage
Create and manage `outputs/barca_100m_tracking.db` containing table `frames (frame_idx INTEGER PRIMARY KEY, players_json TEXT, ball_json TEXT, clock_json TEXT, lines_json TEXT)`.
Enable SQLite WAL (Write-Ahead Logging) mode and index `frame_idx` for sub-millisecond retrieval.

### R2. Background Batch GPU Processing
Implement `track_full_match_100m_batch.py` running YOLO + DeepSORT/ByteTrack with CUDA FP16.
- Apply spatial boundary filtering ($245 \le v \le 960, 20 \le u \le 1900, 26 \le bh \le 115$) to exclude linesmen, coaches, and substitutes.
- Apply strict 1-to-1 Hungarian bipartite matching (`scipy.optimize.linear_sum_assignment`) preventing duplicate players.
- Apply the lineup and substitutions timeline:
  - Starting 11 (0' - 55'): Joan García (#1, GK, Rating 4.5), Xavi Espart (#12, RB), Cubarsí (#5, RCB), Martín (#18, LCB), Cancelo (#2, LB), Rodri (#16, CDM), Fermín (#7, RCM), Pedri (#8, LCM), Yamal (#10, RW), Raphinha (#11, CF), Gordon (#17, LW).
  - 55': #12 Xavi Espart -> #23 Jules Koundé
  - 68': #7 Fermín López -> #20 Dani Olmo
  - 68': #17 Anthony Gordon -> #7 Ferran Torres
  - 75': #11 Raphinha -> #9 Robert Lewandowski
  - 82': #8 Pedri -> #6 Gavi
- Real Madrid: Clean bounding boxes only, strictly NO names or text.
- Goalkeeper Joan García (#1): Specialized performance view, 4 saves, pass distribution 28/34, rating 4.5, no outfield heatmap.
- Commit batch inserts every 500 frames into SQLite.
- Process and verify an initial batch (500–1,000 frames) into SQLite for end-to-end verification, and launch the background processing task for the full 150,110 frames.

### R3. Backend API in server.py
- Implement endpoint `GET /api/match-center/frames-window?start={start_frame}&count={count}` to serve sliding windows of frames (<1ms per query).
- Implement endpoint `GET /api/tracking/100m-progress` returning total frames, processed frames, percent, FPS, and ETA.

### R4. Web UI in web/app.js and web/index.html
- Remove hardcoded `if (frameIdx < 500)` restriction in `_getNearestFrameObj`.
- Implement dynamic client-side sliding window buffer to fetch surrounding frames on demand when scrubbing across 100 minutes.
- Ensure HTML5 video playback continues smoothly across 100 minutes without pausing at second 19.
- Display match clock correctly up to 100:00.
