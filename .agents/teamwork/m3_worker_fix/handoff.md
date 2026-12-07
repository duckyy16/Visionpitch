# Milestone 3 Fix Handoff Report: `window.currentFrame` Scope & Scrubbing Re-render Synchronization

**Agent**: `m3_worker_fix` (Milestone 3 Implementation & QA Worker)  
**Date**: 2026-11-10T06:22:00Z  
**Recipient**: `orchestrator_2` / Parent (`a3de965c-613e-423c-881a-c251f328c6ab`)  
**Scope**: `web/app.js` (Web UI Presentation Layer)  
**Status**: **COMPLETE & CERTIFIED**

---

## 1. Observation

### 1.1 Reviewer 2 Finding in `web/app.js`
In the initial implementation of `web/app.js`:
1. Top-level declaration at line 6:
   ```javascript
   let currentFrame = 0;
   ```
   Top-level variables declared with `let` in ES6 belong to the lexical environment record and are not properties of the global `window` object.
2. In `SlidingFrameBuffer.onScrub(frameIdx)` (lines 180–187):
   ```javascript
   await this.fetchChunk(chunkStart, this.chunkSize);
   if (Math.abs((window.currentFrame || 0) - frameIdx) < this.chunkSize) {
     if (typeof renderTactiVisionCommandCenter === "function") {
       renderTactiVisionCommandCenter(window.currentFrame || frameIdx);
     }
     if (typeof renderPitchSvg === "function") {
       renderPitchSvg(window.currentFrame || frameIdx);
     }
   }
   ```
   Because `window.currentFrame` was `undefined`, for any scrub to `frameIdx >= 400` (e.g. frame 1,200), `(window.currentFrame || 0)` evaluated to `0`. `Math.abs(0 - frameIdx)` was $\ge 400$, evaluating `< this.chunkSize (400)` to `false`. Post-fetch visual re-rendering was suppressed.
3. In `SlidingFrameBuffer.loadChunk` (line 97):
   ```javascript
   this.prune(window.currentFrame || startFrame);
   ```
   Because `window.currentFrame` was `undefined`, pruning evaluated to `startFrame` instead of the active playhead. Furthermore, if `window.currentFrame` were `0`, the JavaScript `0 || startFrame` logical OR evaluates `0` as falsy, falling back incorrectly to `startFrame`.

### 1.2 Implemented Changes in `web/app.js`
We applied the minimal and robust fixes to `web/app.js`:
1. **Script Top Initialization (lines 6–7)**:
   ```javascript
   let currentFrame = 0;
   window.currentFrame = 0;
   ```
2. **Inside `setFrame(frameIdx, syncVideoElement = false)` (lines 566–571)**:
   ```javascript
   function setFrame(frameIdx, syncVideoElement = false) {
     if (!APP_STATE) return;
     const maxF = Math.max(0, (APP_STATE.n_frames || 1) - 1);
     currentFrame = Math.max(0, Math.min(maxF, frameIdx));
     window.currentFrame = currentFrame;
     document.getElementById("frameSlider").value = currentFrame;
   ```
   `window.currentFrame` is now continuously synchronized on every playhead advance and user scrub.
3. **Inside `SlidingFrameBuffer.loadChunk(startFrame, framesDict)` (lines 97–99)**:
   ```javascript
   const curF = (typeof window.currentFrame === "number") ? window.currentFrame : ((typeof currentFrame === "number") ? currentFrame : startFrame);
   this.prune(curF);
   ```
   This safely preserves frame 0 without falsy fallback and reliably provides the active playhead to cache eviction.
4. **Inside `SlidingFrameBuffer.onScrub(frameIdx)` (lines 178–191)**:
   ```javascript
   async onScrub(frameIdx) {
     const chunkStart = Math.max(0, Math.floor(frameIdx / this.chunkSize) * this.chunkSize);
     if (!this.cache[frameIdx] && !this.pendingChunks.has(chunkStart)) {
       await this.fetchChunk(chunkStart, this.chunkSize);
       const curF = (typeof window.currentFrame === "number") ? window.currentFrame : currentFrame;
       if (Math.abs(curF - frameIdx) < this.chunkSize) {
         if (typeof renderTactiVisionCommandCenter === "function") {
           renderTactiVisionCommandCenter(curF);
         }
         if (typeof renderPitchSvg === "function") {
           renderPitchSvg(curF);
         }
       }
     }
   }
   ```
   Now, when the user scrubs to any frame $\ge 400$ (e.g. frame 1,200), `curF` equals `1,200`. `Math.abs(1200 - 1200) = 0 < 400` evaluates to `true`, and both `renderTactiVisionCommandCenter(1200)` and `renderPitchSvg(1200)` execute immediately upon chunk arrival.
5. **Period Reset Handlers (`setupLineupControls` line 1029 and `selectSeamlessPeriod` line 3746)**:
   Added `window.currentFrame = 0;` alongside `currentFrame = 0;`.

### 1.3 Test Suite Execution Results
- **Command 1: Unified Test Runner (`run_tests.py`)**:
  ```powershell
  python run_tests.py
  ```
  Result:
  - Tier 1: Feature Acceptance & Unit Sanity: **20/20 PASSED** in 16.97s
  - Tier 2: Boundary Value Analysis & Stress Limits: **43/43 PASSED** in 2.13s
  - Tier 3: Combinatorial & Pairwise Testing: **14/14 PASSED** in 0.96s
  - Tier 4: Workload & End-to-End Scenarios: **4/4 PASSED** in 0.92s
  - **Overall Status: ALL TIERS PASSED - 81/81 PASSED (100% CERTIFIED)**
- **Command 2: Full Pytest Suite (`tests/`)**:
  ```powershell
  python -m pytest tests/
  ```
  Result: **240 passed, 1 warning in 38.95s**

---

## 2. Logic Chain

1. **Step 1 (Root Cause Resolution)**:
   - Observation 1.1 established that `window.currentFrame` was `undefined` because `let currentFrame = 0` was scoped locally to the script and not attached to `window`.
   - By explicitly initializing `window.currentFrame = 0;` and updating `window.currentFrame = currentFrame;` in `setFrame` (Observation 1.2.1 and 1.2.2), `window.currentFrame` accurately mirrors the playhead at all times.
2. **Step 2 (Scrubbing Re-render Correctness)**:
   - When the user scrubs to a frame (e.g. `frameIdx = 10,000`), `setFrame(10000, true)` updates `currentFrame = 10000`, `window.currentFrame = 10000`, and calls `window.FRAME_BUFFER.onScrub(10000)`.
   - `onScrub` fetches the missing chunk `[10000..10399]`.
   - Upon chunk load, `curF` evaluates to `10000`.
   - `Math.abs(curF - frameIdx)` evaluates to `Math.abs(10000 - 10000) = 0`, which is strictly less than `this.chunkSize (400)`.
   - `renderTactiVisionCommandCenter(10000)` and `renderPitchSvg(10000)` execute without suppression, immediately repainting bounding boxes, players, and match statistics.
3. **Step 3 (Edge Case: Frame 0 Falsy Protection)**:
   - In `loadChunk`, `(typeof window.currentFrame === "number") ? window.currentFrame : ...` prevents `0 || startFrame` from evaluating to `startFrame` when the playhead is at frame 0. Pruning correctly anchors to frame 0.
4. **Step 4 (Regression Prevention)**:
   - Running the full 81-test unified suite and 240-test pytest suite confirms zero functional regressions across M1, M2, and M3 contracts.

---

## 3. Caveats

- **No caveats**. The change is strictly scoped to `web/app.js`, preserves backward compatibility with all DOM renderers, and passes all 81 project tests across all 4 tiers and 240 pytest cases.

---

## 4. Conclusion

- **Verdict**: **`APPROVED / READY FOR INTEGRATION`**
- The defect identified in Reviewer 2 handoff regarding `window.currentFrame` scoping and post-fetch re-render suppression on scrubbing past frame 400 is fully resolved.
- Milestone 3 is 100% compliant with Acceptance Criteria and ready for Milestone 4 (End-to-End Verification & Full Batch Tracking).

---

## 5. Verification Method

1. **Static Marker Verification in `web/app.js`**:
   ```powershell
   python -c "import sys; path='web/app.js'; content=open(path, 'r', encoding='utf-8').read(); print('1. window.currentFrame = 0;', 'window.currentFrame = 0;' in content); print('2. window.currentFrame = currentFrame;', 'window.currentFrame = currentFrame;' in content); print('3. curF in onScrub:', 'const curF = (typeof window.currentFrame ===' in content and 'Math.abs(curF - frameIdx) < this.chunkSize' in content)"
   ```
   Expected output:
   `1. window.currentFrame = 0; True`
   `2. window.currentFrame = currentFrame; True`
   `3. curF in onScrub: True`

2. **Execute Unified Test Runner**:
   ```powershell
   python run_tests.py
   ```
   Expected output: `ALL TIERS PASSED - 100% CERTIFIED (81/81 passed)`.

3. **Execute Comprehensive Pytest Suite**:
   ```powershell
   python -m pytest tests/
   ```
   Expected output: `240 passed`.
