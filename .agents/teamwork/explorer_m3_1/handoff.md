# Milestone 3 Investigation Handoff Report: Web UI Dynamic Sliding Window Buffer, 100-Minute Video Playback & Clock

## 1. Observation

### 1.1 `_getNearestFrameObj` and State Sync Defect in `web/app.js`
- **Location**: `web/app.js:5`, `web/app.js:88-144`, `web/app.js:2470-2484`, `web/app.js:252-263`.
- **Direct Code Observation**:
  Line 5 declares:
  ```javascript
  let APP_STATE = null;
  ```
  In `reloadState()` (lines 252-258):
  ```javascript
  const res = await fetch("/api/state");
  APP_STATE = await res.json();
  if (APP_STATE && APP_STATE.frames && window.FRAME_BUFFER) {
    window.FRAME_BUFFER.loadChunk(0, APP_STATE.frames);
  }
  ```
  `APP_STATE` is NEVER assigned to `window.APP_STATE`.
  Inside `SlidingFrameBuffer.loadChunk` (lines 94-97):
  ```javascript
  if (window.APP_STATE) {
    if (!window.APP_STATE.frames) window.APP_STATE.frames = {};
    Object.assign(window.APP_STATE.frames, framesDict);
  }
  ```
  Because `window.APP_STATE` is `undefined`, `window.APP_STATE.frames` is never populated.
  Inside `SlidingFrameBuffer.getNearestFrameObj` (lines 122-128) and `_getNearestFrameObj` (lines 2474-2481):
  Lookups falling back to `window.APP_STATE.frames` fail because `window.APP_STATE` remains `undefined`.
- **Legacy `< 500` restriction**:
  Search for `500` in `web/app.js` confirms that no hardcoded `if (frameIdx < 500)` remains in `_getNearestFrameObj`. However, the fallback mechanism in `_getNearestFrameObj` was decoupled from the cache due to the `window.APP_STATE` scoping mismatch.

### 1.2 Sliding Frame Buffer Prefetch & Scrubbing Algorithms
- **Location**: `web/app.js:102-112`, `web/app.js:167-176`, `web/app.js:178-192`.
- **Direct Code Observation**:
  ```javascript
  needsPrefetch(frameIdx) {
    const keys = Object.keys(this.cache);
    if (!keys.length) return true;
    let maxCached = -1;
    for (let i = 0; i < keys.length; i++) {
      const k = parseInt(keys[i], 10);
      if (k > maxCached) maxCached = k;
    }
    const remaining = maxCached - frameIdx;
    return remaining <= this.prefetchThreshold;
  }
  ```
  - **Defect**: Calculating `maxCached` across the entire cache causes a critical defect when scrubbing backwards. For example, if a user scrubs to frame 50,000 (cache contains [50000..50400]) and then scrubs back to frame 100, `maxCached` is 50,400. As playback advances past frame 280, `remaining = 50400 - 280 = 50120 > 120`. `needsPrefetch` returns `false`, resulting in buffer starvation and missing bounding boxes when the playhead enters frame 400.
  - In `onScrub(frameIdx)` (lines 183-191):
  ```javascript
  if (Math.abs(curF - frameIdx) < this.chunkSize) {
    if (typeof renderTactiVisionCommandCenter === "function") {
      renderTactiVisionCommandCenter(curF);
    }
    if (typeof renderPitchSvg === "function") {
      renderPitchSvg(curF);
    }
  }
  ```
  `onScrub` re-renders `renderTactiVisionCommandCenter` and `renderPitchSvg`, but **omits `renderTactiVideoOverlay(curF)`**. The canvas bounding boxes over the tactical video fail to update after a scrub chunk fetch completes.

### 1.3 HTML5 Video Playback & Second-19 Freeze Investigation
- **Location**: `data/barca_vs_real_tactical_cam.webm`, `server.py:760-780`, `web/app.js:324-358`, `web/app.js:520-565`.
- **Direct Observation**:
  - `ffprobe -v error -show_entries format=duration,size -of default=noprint_wrappers=1 "data/barca_vs_real_tactical_cam.webm"`:
    - `duration=6004.381000` (100 minutes, 4.38 seconds = 150,110 frames @ 25 FPS).
    - `size=1178743818` bytes (~1.18 GB).
  - The previous second-19 freeze occurred because the legacy demo relied on `outputs/barca_full_match_opening_tracked.json` (500 frames / 25 FPS = 20.0 seconds, frames 0..499).
  - In `server.py:778`, `STATE["n_frames"] = 150110` and `STATE["rendered_video_url"] = "/data/barca_vs_real_tactical_cam.webm"`.
  - In `web/app.js:325`, `maxF = Math.max(0, (APP_STATE.n_frames || 1) - 1)` correctly sets `slider.max` to 150,109.
  - In `web/app.js:544-546`:
    ```javascript
    const vf = Math.round(vid.currentTime * (APP_STATE.fps || 25.0));
    if (vf !== currentFrame && vf < (APP_STATE.n_frames || 150110)) {
      setFrame(vf, false);
    }
    ```
    Playback smoothly processes frames up to 150,110 without any 19-second or 500-frame limit.

### 1.4 Match Clock Display
- **Location**: `web/app.js:39-76`, `tests/conftest.py:127-164`, `web/styles.css:291-297`, `web/styles.css:503-509`.
- **Direct Observation**:
  - `formatMatchClock(150000, 25.0)` produces `{ minute: 100, second: 0, half: '2H', clock_str: '100:00', total_seconds: 6000 }`.
  - `clock_str` length is 6 characters (`100:00`).
  - Scoreboard clock container `.match-clock` in `web/styles.css:291` has `min-width: 310px; font-size: 22px; font-variant-numeric: tabular-nums;`. It does not truncate or apply `text-overflow: ellipsis`.
  - CommandCenter clock `.tacti-clock-sub` in `web/styles.css:503` displays `11px` tabular numbers without width constraints.
  - Test suite `test_tier2_boundaries.py::TestTier2ClockFormattingBoundaries` passed all 10 boundary tests:
    - Frame 0 -> `00:00` (1H)
    - Frame 67,475 -> `44:59` (1H)
    - Frame 67,500 -> `45:00` (1H)
    - Frame 67,525 -> `45+0:01` (1H)
    - Frame 69,000 -> `45+1:00` (1H)
    - Frame 134,975 -> `89:59` (2H)
    - Frame 135,000 -> `90:00` (2H)
    - Frame 136,500 -> `90+1:00` (2H)
    - Frame 142,500 -> `95:00` (2H)
    - Frame 149,975 -> `99:59` (2H)
    - Frame 150,000 -> `100:00` (2H)

### 1.5 Substituted Player Name Overwrite Defect in `renderTactiVideoOverlay`
- **Location**: `web/app.js:3525-3558`.
- **Direct Observation**:
  ```javascript
  const jNum = parseInt(p.number || p.id, 10);
  const barcaSquadMap = {
    1: "Joan Garcia",
    2: "Joao Cancelo",
    3: "Alejandro Balde",
    5: "Pau Cubarsí",
    7: "Fermin Lopez",
    8: "Pedri",
    9: "Lewandowski",
    10: "Lamine Yamal",
    11: "Raphinha",
    12: "Xavi Espart",
    13: "Iñaki Peña",
    14: "Karim Adeyemi",
    16: "Rodri",
    17: "Anthony Gordon",
    18: "Gerard Martin",
    21: "Frenkie de Jong",
    23: "Jules Koundé",
    24: "Eric García",
    26: "Marc Bernal",
    30: "Gavi"
  };

  let displayName = p.player_name || p.name || p.label || "";
  displayName = displayName.replace(/^ID:\d+\s*/, "").replace(/^#\d+\s*/, "").trim();

  // Xóa sạch mọi tên MU cũ nếu sót
  if (!displayName || displayName === "MU" || displayName.includes("Bruno") || displayName.includes("Cunha") || displayName.includes("Amad") || displayName.includes("Lammens") || displayName.includes("Dalot") || displayName.includes("Martínez") || displayName.startsWith("Cầu thủ") || displayName.startsWith("#")) {
    displayName = barcaSquadMap[jNum] || `Barça #${jNum}`;
  } else if (barcaSquadMap[jNum]) {
    displayName = barcaSquadMap[jNum];
  }
  ```
  - **Defect**: Line 3555 unconditionally overrides `displayName = barcaSquadMap[jNum]`. When the offline tracker assigns substitute Ferran Torres to `#7` at 68', line 3555 forces `displayName` back to `"Fermin Lopez"` because `barcaSquadMap[7] === "Fermin Lopez"`.
  - Furthermore, `barcaSquadMap` does not have an entry for `20` (Dani Olmo, subbed on at 68') and incorrectly maps Gavi to `30` instead of `6`.

### 1.6 Live 100m GPU Tracking Progress Indicator (`#tracking100mPill`)
- **Location**: `web/index.html:44`, `web/styles.css:205-240`, `web/app.js:198-234`, `server.py:2294-2325`.
- **Direct Observation**:
  - `#tracking100mPill` is present in `web/index.html`:
    `<span id="tracking100mPill" class="pill pill-tracking" style="display:none; cursor:pointer;" title="Tiến độ Tracking 100 phút GPU">⚡ 100m: 0%</span>`
  - `.pill-tracking`, `.pill-tracking.running`, and `.pill-tracking.completed` are styled in `web/styles.css` with active box-shadow pulse animation `@keyframes trackingPulse`.
  - Calling `GET /api/tracking/100m-progress` returns:
    `HTTP 200: {"ok": true, "is_running": true, "total_frames": 150110, "processed_frames": 20000, "percent": 13.32, "fps": 13.5, "eta_seconds": 9661.0, "eta_formatted": "2h 41m 01s", ...}`.
  - In `web/app.js:231-232`, `updateProgress` runs on load and every 2,500ms.

---

## 2. Logic Chain

1. **State Export & Cache Synchronization**:
   - In `web/app.js:5`, `APP_STATE` is in script scope.
   - When `SlidingFrameBuffer.loadChunk` tries to sync loaded chunks into `window.APP_STATE.frames`, `window.APP_STATE` is undefined, causing cached chunks to remain isolated.
   - *Inference*: Assigning `window.APP_STATE = APP_STATE;` whenever `APP_STATE` is initialized or reloaded ensures all UI components (`renderPitchSvg`, `renderPlayerLineup`, trails) access newly fetched window frames.

2. **Contiguous Lookahead vs Global Max Cache**:
   - `needsPrefetch(frameIdx)` currently evaluates `maxCached = Math.max(...keys)`.
   - If a user scrubs to frame 50,000 and returns to frame 100, `maxCached` is 50,400.
   - For any frame index $f \in [100, 50280]$, $(50400 - f) > 120$, so prefetching never fires. The playhead abruptly encounters uncached frames at frame 400.
   - *Inference*: `needsPrefetch` must check whether the playhead's lookahead target $(frameIdx + prefetchThreshold)$ is cached:
     $$\text{needsPrefetch}(f) = (\text{cache}[f + \text{prefetchThreshold}] == \text{undefined}) \land (f + \text{prefetchThreshold} < \text{maxAvailableFrame})$$
     This guarantees lookahead prefetching regardless of past scrubbing jumps and complies with the feature tests.

3. **Complete Canvas Overlay Refresh on Scrub**:
   - `onScrub(frameIdx)` fetches missing chunks asynchronously. When the fetch completes, it currently only calls `renderTactiVisionCommandCenter` and `renderPitchSvg`.
   - The video overlay bounding boxes are rendered by `renderTactiVideoOverlay`.
   - *Inference*: When `fetchChunk` completes inside `onScrub`, calling `setFrame(curF, false)` triggers the complete render pipeline: vector pitch SVG, scoreboard, momentum wave, command center, and tactical video overlay canvas.

4. **Player Name Overwrite Resolution**:
   - In `renderTactiVideoOverlay`, `p.player_name` emitted by `track_full_match_100m_batch.py` contains the authoritative player name based on the substitution timeline:
     - 0' - 55': Starting 11 (Fermín López #7, Xavi Espart #12, Anthony Gordon #17)
     - 55': Jules Koundé #23
     - 68': Dani Olmo #20 (for Fermín #7) & Ferran Torres #7 (for Gordon #17)
     - 75': Robert Lewandowski #9 (for Raphinha #11)
     - 82': Gavi #6 (for Pedri #8)
   - Line 3555 unconditionally overwritten `displayName` with `barcaSquadMap[jNum]`.
   - *Inference*: Removing line 3555 and only using `barcaSquadMap[jNum]` as a fallback when `displayName` is blank or generic ensures substituted players retain their accurate identities.

---

## 3. Caveats

- **Video Seeking Latency**: Seeking in a 1.18 GB WebM file across 100 minutes depends on keyframe placement (GOP size). When dragging the scrubber rapidly, `vid.currentTime = sec` should be throttled so the browser HTML5 media engine does not drop frames or queue excessive seek operations.
- **Background Tracking Completion**: The SQLite database currently has 20,000 frames (up to frame 19,999 = 13m 20s). Scrubbing beyond frame 20,000 will query `/api/match-center/frames-window` and receive HTTP 200 with `returned: 0, frames: {}` until the background tracking job advances. The UI handles this gracefully with `_getNearestFrameObj` falling back to empty players and extrapolated match clock.

---

## 4. Conclusion & Proposed Code Modifications

To achieve 100% compliance with Milestone 3 (F4.1 - F4.5), the implementer agent (`m3_worker`) should apply the following precise edits in `web/app.js`:

### 4.1 Fix `window.APP_STATE` Export
In `web/app.js`:
- In `reloadState()`:
  ```javascript
  APP_STATE = await res.json();
  window.APP_STATE = APP_STATE;
  ```
- In `setupLineupControls()`:
  ```javascript
  APP_STATE = await res.json();
  window.APP_STATE = APP_STATE;
  ```
- In `selectSeamlessPeriod()`:
  ```javascript
  APP_STATE = await res.json();
  window.APP_STATE = APP_STATE;
  ```

### 4.2 Update `SlidingFrameBuffer` Implementation
In `web/app.js:78-195`:
```javascript
class SlidingFrameBuffer {
  constructor(chunkSize = 400, prefetchThreshold = 120, maxCachedFrames = 3000) {
    this.chunkSize = chunkSize;
    this.prefetchThreshold = prefetchThreshold;
    this.maxCachedFrames = maxCachedFrames;
    this.cache = {};
    this.pendingChunks = new Set();
    this.maxAvailableFrame = 150110;
  }

  loadChunk(startFrame, framesDict) {
    if (!framesDict) return;
    for (const [fiStr, fObj] of Object.entries(framesDict)) {
      const fi = parseInt(fiStr, 10);
      this.cache[fi] = fObj;
    }
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    if (state) {
      if (!state.frames) state.frames = {};
      Object.assign(state.frames, framesDict);
    }
    const curF = (typeof window.currentFrame === "number") ? window.currentFrame : ((typeof currentFrame === "number") ? currentFrame : startFrame);
    this.prune(curF);
  }

  needsPrefetch(frameIdx) {
    const target = frameIdx + this.prefetchThreshold;
    if (!this.cache[target]) {
      return target < this.maxAvailableFrame;
    }
    return false;
  }

  getNearestFrameObj(frameIdx) {
    if (this.cache[frameIdx]) {
      return this.cache[frameIdx];
    }
    for (let delta = 1; delta <= 15; delta++) {
      if (this.cache[frameIdx + delta]) return this.cache[frameIdx + delta];
      if (frameIdx - delta >= 0 && this.cache[frameIdx - delta]) return this.cache[frameIdx - delta];
    }
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    if (state && state.frames) {
      if (state.frames[frameIdx]) return state.frames[frameIdx];
      for (let delta = 1; delta <= 15; delta++) {
        if (state.frames[frameIdx + delta]) return state.frames[frameIdx + delta];
        if (frameIdx - delta >= 0 && state.frames[frameIdx - delta]) return state.frames[frameIdx - delta];
      }
    }
    const fps = (state && state.fps) || 25.0;
    return { players: [], ball: null, clock: formatMatchClock(frameIdx, fps) };
  }

  prune(playhead) {
    const keys = Object.keys(this.cache).map(Number);
    if (keys.length <= this.maxCachedFrames) return;
    const excess = keys.length - this.maxCachedFrames;
    keys.sort((a, b) => Math.abs(b - playhead) - Math.abs(a - playhead));
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    for (let i = 0; i < excess; i++) {
      delete this.cache[keys[i]];
      if (state && state.frames) {
        delete state.frames[keys[i]];
      }
    }
  }

  async fetchChunk(startFrame, count = this.chunkSize) {
    const s = Math.max(0, startFrame);
    if (this.pendingChunks.has(s)) return;
    this.pendingChunks.add(s);
    try {
      const res = await fetch(`/api/match-center/frames-window?start=${s}&count=${count}`);
      if (!res.ok) return;
      const data = await res.json();
      if (data && data.ok) {
        if (typeof data.max_available_frame === "number") {
          this.maxAvailableFrame = data.max_available_frame;
        }
        this.loadChunk(s, data.frames || {});
      }
    } catch (err) {
      console.warn(`[FRAME_BUFFER] Fetch failed for chunk ${s}:`, err);
    } finally {
      this.pendingChunks.delete(s);
    }
  }

  onPlayheadMove(frameIdx) {
    if (this.needsPrefetch(frameIdx)) {
      const chunkStart = Math.floor((frameIdx + this.prefetchThreshold) / this.chunkSize) * this.chunkSize;
      if (chunkStart < this.maxAvailableFrame && !this.pendingChunks.has(chunkStart)) {
        this.fetchChunk(chunkStart, this.chunkSize);
      }
    }
  }

  async onScrub(frameIdx) {
    const chunkStart = Math.max(0, Math.floor(frameIdx / this.chunkSize) * this.chunkSize);
    if (!this.cache[frameIdx] && !this.pendingChunks.has(chunkStart)) {
      await this.fetchChunk(chunkStart, this.chunkSize);
      const curF = (typeof window.currentFrame === "number") ? window.currentFrame : currentFrame;
      if (Math.abs(curF - frameIdx) < this.chunkSize) {
        if (typeof setFrame === "function") {
          setFrame(curF, false);
        }
      }
    }
  }
}
```

### 4.3 Fix Substituted Player Name Overwrite in `renderTactiVideoOverlay`
In `web/app.js:3525-3558`:
```javascript
      // 3. GÁN TÊN CẦU THỦ TRỰC TIẾP LÊN VIDEO (CHỈ DÀNH CHO FC BARCELONA!)
      const jNum = parseInt(p.number || p.id, 10);
      const barcaSquadMap = {
        1: "Joan Garcia",
        2: "Joao Cancelo",
        3: "Alejandro Balde",
        5: "Pau Cubarsí",
        6: "Gavi",
        7: "Fermin Lopez",
        8: "Pedri",
        9: "Robert Lewandowski",
        10: "Lamine Yamal",
        11: "Raphinha",
        12: "Xavi Espart",
        13: "Iñaki Peña",
        14: "Karim Adeyemi",
        16: "Rodri",
        17: "Anthony Gordon",
        18: "Gerard Martin",
        20: "Dani Olmo",
        21: "Frenkie de Jong",
        23: "Jules Koundé",
        24: "Eric García",
        26: "Marc Bernal",
        30: "Gavi"
      };

      let displayName = p.player_name || p.name || p.label || "";
      displayName = displayName.replace(/^ID:\d+\s*/, "").replace(/^#\d+\s*/, "").trim();

      // Chỉ fallback vào barcaSquadMap nếu tên trống hoặc mang định dạng chung/lỗi
      const isGenericOrOutdated = !displayName ||
        displayName === "MU" ||
        displayName.includes("Bruno") ||
        displayName.includes("Cunha") ||
        displayName.includes("Amad") ||
        displayName.includes("Lammens") ||
        displayName.includes("Dalot") ||
        displayName.includes("Martínez") ||
        displayName.startsWith("Cầu thủ") ||
        displayName.startsWith("#") ||
        displayName.startsWith("Barça #");

      if (isGenericOrOutdated) {
        displayName = barcaSquadMap[jNum] || `Barça #${jNum}`;
      }
      // TUYỆT ĐỐI KHÔNG GHI ĐÈ barcaSquadMap[jNum] lên tên hợp lệ (Ferran Torres, Dani Olmo, Koundé, Lewandowski, Gavi)!
```

---

## 5. Verification Method

### 5.1 Automated Test Suites
Run the verified pytest commands:
```powershell
# 1. Feature tests for F4.1 - F4.5
python -m pytest tests/test_tier1_features.py -k "WebPresentation" -v

# 2. Boundary value analysis tests for client buffer, frame indices, and 100m clock
python -m pytest tests/test_tier2_boundaries.py -k "Buffer or Clock or FrameIndex" -v

# 3. Workload scenario tests for 100m timeline and scrubbing lookahead
python -m pytest tests/test_tier4_scenarios.py -k "100m" -v
```

### 5.2 Live Verification Steps
1. Verify `/api/match-center/frames-window?start=500&count=400` returns `status: 200`, `returned: 400`, `max_available_frame >= 19999`, and `< 5.0ms` latency.
2. Verify `/api/tracking/100m-progress` returns `status: 200`, `total_frames: 150110`, and active tracking stats.
3. Open http://127.0.0.1:8000:
   - Scrub frame slider past frame 500 (e.g. frame 1,200).
   - Observe bounding boxes on video overlay and 2D SVG pitch updating smoothly without blanking or freezing.
   - Observe `#tracking100mPill` displaying live tracking status.
   - Observe match clock formatting correctly across all timeline points up to `100:00`.
