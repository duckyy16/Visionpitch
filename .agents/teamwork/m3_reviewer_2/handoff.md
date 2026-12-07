# Milestone 3 Independent Code & Robustness Review Report

**Agent**: `m3_reviewer_2` (Milestone 3 Independent High-Reliability Reviewer & Adversarial Critic)  
**Date**: 2026-11-10T06:06:00Z  
**Recipient**: `orchestrator_2` / Parent (`a3de965c-613e-423c-881a-c251f328c6ab`)  
**Scope**: Milestone 3 Web UI Presentation Layer in `web/app.js`, `web/index.html`, `web/styles.css`, and test suites in `tests/`.  
**Verdict**: **`REQUEST_CHANGES`** (Major Functional Defect: Post-fetch UI re-render in `SlidingFrameBuffer.onScrub` is disabled for all `frameIdx >= 400` due to `window.currentFrame` being `undefined`).

---

## 1. Observation

### 1.1 Test Suite Execution Results (Independent Verification)
Both test commands were executed directly using Python 3.13.5 (Anaconda) with `BypassSandbox: true`:

1. **Unified Test Suite (`run_tests.py`)**:
   - **Command**: `& "C:\Users\vdkho\anaconda3\python.exe" run_tests.py`
   - **Result**:
     - Tier 1 (Feature Acceptance & Unit Sanity): **20/20 PASSED** (17.74s)
     - Tier 2 (Boundary Value Analysis & Stress Limits): **43/43 PASSED** (2.08s)
     - Tier 3 (Combinatorial & Pairwise Testing): **14/14 PASSED** (0.97s)
     - Tier 4 (Workload & End-to-End Scenarios): **4/4 PASSED** (0.98s)
     - Overall Status: **ALL TIERS PASSED - 81/81 PASSED (100% CERTIFIED)**.
2. **Comprehensive Pytest Suite (`tests/`)**:
   - **Command**: `& "C:\Users\vdkho\anaconda3\python.exe" -m pytest tests/`
   - **Result**: **240 passed**, 1 warning in 40.14s.

### 1.2 Inspection of `web/app.js`

#### A. Eviction Logic in `SlidingFrameBuffer.prune` (Lines 131–142)
```javascript
  prune(playhead) {
    const keys = Object.keys(this.cache).map(Number);
    if (keys.length <= this.maxCachedFrames) return;
    const excess = keys.length - this.maxCachedFrames;
    keys.sort((a, b) => Math.abs(b - playhead) - Math.abs(a - playhead));
    for (let i = 0; i < excess; i++) {
      delete this.cache[keys[i]];
      if (window.APP_STATE && window.APP_STATE.frames) {
        delete window.APP_STATE.frames[keys[i]];
      }
    }
  }
```
- **Sort Order**: `(a, b) => Math.abs(b - playhead) - Math.abs(a - playhead)` sorts distances in descending order. `keys[0]` is the frame furthest from `playhead`.
- **Preservation**: The loop deletes `keys[0..excess-1]`, strictly removing the `excess` frames furthest from `playhead` and retaining the `maxCachedFrames` (3,000 frames) closest to the playhead.
- **Memory Bounding**: Keys are deleted from both `this.cache` and `window.APP_STATE.frames`, bounding memory footprint to ~6 MB and preventing browser memory bloat across 150,110 frames.

#### B. Error Handling During Fetch in `fetchChunk` (Lines 144–163)
```javascript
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
```
- **Resilience**: Network errors (`fetch` rejection), non-200 HTTP statuses, and invalid JSON responses are caught without throwing unhandled exceptions.
- **Deduplication**: `pendingChunks` tracks in-flight requests and cleanly removes `s` in the `finally` block even on failure.
- **Fallback**: When frames are missing or fail to load, `_getNearestFrameObj` returns `{ players: [], ball: null, clock: formatMatchClock(frameIdx, fps) }`. All rendering components (`renderPitchSvg`, `renderTactiVideoOverlay`, `renderTactiVisionCommandCenter`) check for null/empty players safely.

#### C. Video Playback Continuity Past Second 19 (Frames 475–500+)
- **Restriction Removal**: In `web/app.js` lines 2465–2479, the legacy restriction `if (frameIdx < 500)` has been completely removed. `_getNearestFrameObj` delegates to `window.FRAME_BUFFER.getNearestFrameObj(frameIdx)` across all frames $0 \le \text{frameIdx} \le 150,110$.
- **Seamless Advance**: `startPlayback` lines 538–549 runs `_smoothAnimLoop`, advancing `setFrame(vf, false)` driven by HTML5 video playback up to `APP_STATE.n_frames` (150,110).
- **Background Prefetch**: In `setFrame` (line 619), `window.FRAME_BUFFER.onPlayheadMove(currentFrame)` checks `needsPrefetch(currentFrame)` (120-frame threshold) and fetches subsequent 400-frame chunks before cache exhaustion. Playback does not stall or pause at second 19.

### 1.3 Major Defect: `window.currentFrame` Unattached Scope & Post-Fetch Re-render Failure
In `web/app.js`:
- Line 6 declares top-level script variable:
  ```javascript
  let currentFrame = 0;
  ```
- In ECMAScript specifications (ECMA-262 § 8.1.1.4), top-level declarations using `let` or `const` belong to the script Declarative Record and **never** create properties on the global `window` object.
- Throughout `web/app.js`, `window.currentFrame` is never assigned.
- In `web/app.js` line 180:
  ```javascript
  async onScrub(frameIdx) {
    const chunkStart = Math.max(0, Math.floor(frameIdx / this.chunkSize) * this.chunkSize);
    if (!this.cache[frameIdx] && !this.pendingChunks.has(chunkStart)) {
      await this.fetchChunk(chunkStart, this.chunkSize);
      if (Math.abs((window.currentFrame || 0) - frameIdx) < this.chunkSize) {
        if (typeof renderTactiVisionCommandCenter === "function") {
          renderTactiVisionCommandCenter(window.currentFrame || frameIdx);
        }
        if (typeof renderPitchSvg === "function") {
          renderPitchSvg(window.currentFrame || frameIdx);
        }
      }
    }
  }
  ```
- When the user scrubs to any frame $\ge 400$ (e.g. frame 1,000 or frame 50,000):
  1. `(window.currentFrame || 0)` evaluates to `(undefined || 0) = 0`.
  2. `Math.abs(0 - frameIdx)` evaluates to `frameIdx` ($\ge 400$).
  3. `frameIdx < this.chunkSize (400)` evaluates to **`false`**.
  4. The post-fetch re-render blocks `renderTactiVisionCommandCenter(...)` and `renderPitchSvg(...)` **never execute**.
  5. The canvas and SVG pitch remain rendered with the initial empty fallback (0 players) after the network request has succeeded.
- Furthermore, in line 97:
  ```javascript
  this.prune(window.currentFrame || startFrame);
  ```
  `window.currentFrame` evaluates to `undefined`, causing `loadChunk` to prune around `startFrame` instead of the active playhead.

---

## 2. Logic Chain

1. **Step 1 (Integrity Check)**:
   - We inspected `web/app.js`, `web/styles.css`, `web/index.html`, and `tests/test_tier1_features.py`.
   - No hardcoded test results, facade shortcuts, or fabricated outputs were detected. The Milestone 3 implementation is genuine.
2. **Step 2 (Memory Bounding & Eviction Correctness)**:
   - Observation 1.2.A confirms that `prune(playhead)` calculates absolute distance $|k - \text{playhead}|$ and sorts descending.
   - Deleting the first `excess` elements deletes only the furthest frames from the playhead, keeping the nearest 3,000 frames intact.
   - Memory is strictly bounded to 3,000 frames in both `this.cache` and `APP_STATE.frames`.
3. **Step 3 (Error Handling & Playback Continuity)**:
   - Observation 1.2.B and 1.2.C confirm that network errors are caught cleanly in `fetchChunk` and the 500-frame cap is removed, allowing continuous 100-minute playback.
4. **Step 4 (Scope Flaw & UI Blanking Root Cause)**:
   - Observation 1.3 proves that `window.currentFrame` is `undefined` because `let currentFrame = 0` does not bind to `window`.
   - Consequently, for any scrubbing event targeting frames $\ge 400$, the re-render condition `Math.abs((window.currentFrame || 0) - frameIdx) < this.chunkSize` evaluates to `false`.
   - The user experiences blank pitch/command center displays after scrubbing to frames $\ge 400$ while paused.
   - This violates the Acceptance Criteria: *"Scrubbing past frame 500 in the UI smoothly displays bounding boxes without blanking or freezing."*

---

## 3. Caveats

1. The test runner `run_tests.py` and `pytest tests/` pass 100% (81/81 and 240/240) because the test suite uses `FrameBufferSimulator` (a Python simulation class in `tests/conftest.py`) rather than executing `web/app.js` in a browser headless DOM.
2. The bug manifests in interactive browser usage when scrubbing while video is paused. When video is actively playing, the continuous playback animation loop `_smoothAnimLoop` periodically calls `setFrame`, which masks the missed re-render.

---

## 4. Conclusion

- **Verdict**: **`REQUEST_CHANGES`**
- **Required Fix**:
  In `web/app.js`:
  1. Synchronize `window.currentFrame` with the active playhead:
     In `setFrame` (line 566):
     ```javascript
     currentFrame = Math.max(0, Math.min(maxF, frameIdx));
     window.currentFrame = currentFrame;
     ```
     And at line 6:
     ```javascript
     let currentFrame = 0;
     window.currentFrame = 0;
     ```
  2. Or in `SlidingFrameBuffer.onScrub` (line 180) and `loadChunk` (line 97), directly reference the in-scope variable:
     ```javascript
     const activePlayhead = (typeof currentFrame !== "undefined") ? currentFrame : (window.currentFrame || 0);
     ```

---

## 5. Verification Method

1. **Verify `window.currentFrame` Bug**:
   Inspect `web/app.js` line 6 (`let currentFrame = 0;`) vs lines 97, 180, 182, 185 (`window.currentFrame`).
2. **Execute Full Test Suites**:
   ```powershell
   & "C:\Users\vdkho\anaconda3\python.exe" run_tests.py
   & "C:\Users\vdkho\anaconda3\python.exe" -m pytest tests/
   ```
3. **Invalidation Condition**:
   If `setFrame` assigns `window.currentFrame = currentFrame`, then for any scrub target (e.g. `frameIdx = 1200`), `Math.abs(window.currentFrame - frameIdx) = 0 < 400` evaluates to `true`, and the post-fetch re-render executes immediately upon chunk arrival.
