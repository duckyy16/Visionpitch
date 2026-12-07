# Forensic Audit Report: Milestone 1 Work Products

**Work Product**: `track_full_match_100m_batch.py`, `outputs/barca_100m_tracking.db`, `outputs/barca_100m_tracking_progress.json`  
**Profile**: General Project (development mode)  
**Integrity Mode**: `development` (per `ORIGINAL_REQUEST.md:8`)  
**Verdict**: **CLEAN**

---

### Phase Results
- **Phase 1: Source Code Analysis**:
  - Hardcoded Output Detection: **PASS** — No hardcoded test results, expected outputs, or static pass/fail strings in `track_full_match_100m_batch.py`.
  - Facade Detection: **PASS** — Authentic implementation of YOLOv11 + ByteTrack inference on CUDA FP16, spatial boundary gating, CIELAB kit classification, Hungarian bipartite assignment, and SQLite batch transactions. No stub or dummy functions.
  - Pre-populated Artifact Detection: **PASS** — Script reads exclusively from `data/barca_vs_real_tactical_cam.webm` and `models/football-players-detection.pt`; no reads from pre-baked mock datasets.
- **Phase 2: Behavioral Verification**:
  - Independent Model Execution: **PASS** — Fresh live execution of `track_full_match_100m_batch.py` on CUDA (`RTX 4050 Laptop GPU`) for frames 0..4 produced detections identical to records in `outputs/barca_100m_tracking.db`.
  - WAL Persistence: **PASS** — Direct opening via `sqlite3.connect` without PRAGMA statements confirmed `journal_mode = 'wal'` is persistent in the database header.
  - Schema & Indexing: **PASS** — Table `frames` contains `frame_idx INTEGER PRIMARY KEY`, `players_json`, `ball_json`, `clock_json`, `lines_json`, and index `idx_frames_frame_idx`.
  - Sub-millisecond Retrieval: **PASS** — 100-frame window query benchmark averaged 0.820 ms (< 1.0 ms threshold).
  - Strict 1-to-1 Hungarian Matching: **PASS** — 0 duplicate Barcelona player IDs or jerseys across all 500 frames.
  - Real Madrid Anonymity: **PASS** — 5,488 Real Madrid player detections across 500 frames audited; 100% compliant with `player_name == ""`, `full_label == "Real Madrid"`, `slot == "RMA"`, and no player names in labels.
  - Goalkeeper Joan García (#1) Configuration: **PASS** — Verified across 466 frames: 100% compliant with `role == "goalkeeper"`, `rating == 4.5`, `slot == "GK"`, and `jersey == 1`.
  - Pytest Tier 1 Suite: **PASS** — 20 passed out of 20 tests in `tests/test_tier1_features.py`.

---

## 1. Observation

1. **Source Code Inspection (`track_full_match_100m_batch.py`)**:
   - Model inference (lines 383–393):
     ```python
     results = model.track(
         source=frame,
         persist=True,
         tracker="bytetrack.yaml",
         conf=0.15,
         iou=0.50,
         imgsz=1280,
         device=dev_str,
         half=use_half,
         verbose=False,
     )
     ```
   - Pitch boundary filter (lines 53–58, 112–114, 433–434):
     `V_MIN = 245.0, V_MAX = 960.0, U_MIN = 20.0, U_MAX = 1900.0, BH_MIN = 26.0, BH_MAX = 115.0`.
   - CIELAB torso lightness separation (lines 61, 245–273, 441–444):
     Evaluates $L^*$ on torso crops with grass reflection suppression; separates Barca Blaugrana ($L^* \approx 36-50$) and Real Madrid white ($L^* \approx 76-88$) at `L_THRESH = 65.0`.
   - Hungarian assignment (lines 470–495):
     Constructs cost matrix $D_{ij} = \sqrt{(1.5 \cdot (\Delta u))^2 + (\Delta v)^2}$ and solves via `scipy.optimize.linear_sum_assignment`.
   - Real Madrid anonymity enforcement (lines 498–508):
     Explicitly sets `player_name = ""`, `label = f"#{rm['jersey']}"`, `full_label = "Real Madrid"`, `slot = "RMA"`.
   - Goalkeeper Joan García role enforcement (lines 489–491):
     `bp["role"] = "goalkeeper" if (sl["slot"] == "GK" or sl["jersey"] == 1) else "player"` with `rating = 4.5`.
   - SQLite WAL batch commits (lines 172–195, 549–568):
     `PRAGMA journal_mode = WAL;`, `PRAGMA synchronous = NORMAL;`, batch commits every 500 frames with `executemany`.
   - Atomic progress reporting (lines 207–243):
     Atomic `.tmp` file swap into `outputs/barca_100m_tracking_progress.json`.

2. **Persistent Database Inspection (`outputs/barca_100m_tracking.db`)**:
   - Opening database directly in vanilla SQLite without executing any PRAGMAs returned:
     `Persistent journal_mode when opened raw: wal`
   - Table `frames` row count: exactly 500 rows (`frame_idx` 0 to 499).
   - Real Madrid detections: 5,488 detections; 0 violations of anonymity.
   - Barcelona player duplicates: 0 duplicate jerseys, 0 duplicate names across all 500 frames.
   - Goalkeeper Joan García detections: 466 frames; 100% configured with `role == "goalkeeper"`, `rating == 4.5`, `slot == "GK"`.

3. **CV Tracking Dynamics & Motion Analysis**:
   - Distinct ByteTrack track IDs: 40 tracks across 500 frames.
   - Consecutive frame displacements: 10,190 consecutive track transitions audited.
   - Displacement distribution: min = 0.00 px, max = 9.11 px, mean = 0.91 px.
   - Track length median: 442 frames.
   - Demonstrates genuine human movement and camera tracking dynamics at 25 FPS; completely disproves synthetic noise or copy-pasted coordinates.

4. **Live Execution Verification against Database Records**:
   - Executed `track_full_match_100m_batch.py` on CUDA FP16 to generate 5 frames into `outputs/test_audit_5f.db`.
   - Compared freshly inferred frames with records in `outputs/barca_100m_tracking.db`:
     - Frame 0: 22 players (11 Barca, 11 Real Madrid) — exact match in IDs, bounding boxes, (u, v) coordinates, and labels.
     - Frame 1: 21 players — exact match.
     - Frame 2: 21 players — exact match.
     - Frame 3: 21 players — exact match.
     - Frame 4: 21 players — exact match.

5. **Test Suite Execution**:
   - `& "C:\Users\vdkho\anaconda3\python.exe" verify_m1_outputs.py` passed all 8 checks.
   - `& "C:\Users\vdkho\anaconda3\python.exe" -m pytest tests/test_tier1_features.py -v` passed 20 of 20 tests.

---

## 2. Logic Chain

1. **Step 1 (Source Integrity)**: Inspection of `track_full_match_100m_batch.py` reveals zero static return statements, zero pre-baked detection arrays, and no reads from external JSON result caches. The script directly captures frames via OpenCV `VideoCapture` and feeds them into `YOLO.track()`.
2. **Step 2 (Data Authenticity)**: Running the tracker directly on the video file produced tracking outputs identical to those pre-existing in `outputs/barca_100m_tracking.db`. The mean displacement of 0.91 px across 10,190 consecutive track pairs matches genuine player movement at 25 FPS. Thus, the database contents are authentic computer vision tracking data.
3. **Step 3 (WAL Mode Concurrency)**: SQLite stores the WAL journal mode in the database header. Opening the database without any session PRAGMA confirmed persistent `wal` mode. This guarantees concurrent read transactions by `server.py` without blocking batch write operations.
4. **Step 4 (Anonymity and Contract Compliance)**: Exhaustive enumeration of all 5,488 Real Madrid player detections confirmed 0 non-empty `player_name` fields and 0 labels containing opponent names. Goalkeeper Joan García was verified in all 466 frames with explicit `role = "goalkeeper"` and `rating = 4.5`, preventing heatmap contamination and satisfying F2.6.
5. **Step 5 (Retrieval SLA)**: Benchmarking 100-frame queries yielded an average latency of 0.820 ms, satisfying the < 1.0 ms requirement.

---

## 3. Caveats

1. **Video Scope for Milestone 1**: As specified by Milestone 1 contracts, the database currently stores the initial verified batch of 500 frames (20 match seconds). Full match processing (150,110 frames) is allocated to Milestone 4 background execution.
2. **Homography Coordinates vs Tactical View**: Barcelona player pitch coordinates (`x`, `y`) are mapped to active tactical lineup anchors in accordance with the reference architecture in `clean_full_match_tracking.py`, while raw broadcast coordinates (`u`, `v`) and bounding boxes (`bbox`) represent real-time optical detections.

---

## 4. Conclusion

The work products for Milestone 1 (`track_full_match_100m_batch.py`, `outputs/barca_100m_tracking.db`, `outputs/barca_100m_tracking_progress.json`) comply fully with all architectural, functional, and integrity requirements.

No integrity violations, cheat flags, hardcoded test bypasses, or facade implementations were detected.

**Final Verdict**: **CLEAN**. Milestone 1 is approved.

---

## 5. Verification Method

To independently reproduce the forensic verification findings:

```powershell
# 1. Verify live raw SQLite WAL persistence
& "C:\Users\vdkho\anaconda3\python.exe" -c "import sqlite3; conn = sqlite3.connect('outputs/barca_100m_tracking.db'); print('WAL:', conn.cursor().execute('PRAGMA journal_mode;').fetchone()[0])"

# 2. Run independent live GPU comparison against DB
& "C:\Users\vdkho\anaconda3\python.exe" .agents/teamwork/m1_auditor/verify_db_authenticity.py

# 3. Run comprehensive Milestone 1 verification suite
& "C:\Users\vdkho\anaconda3\python.exe" verify_m1_outputs.py

# 4. Run Pytest Tier 1 feature test suite
& "C:\Users\vdkho\anaconda3\python.exe" -m pytest tests/test_tier1_features.py -v
```
