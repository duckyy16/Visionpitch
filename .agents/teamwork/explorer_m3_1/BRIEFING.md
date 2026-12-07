# BRIEFING — 2026-11-10T07:20:00Z

## Mission
Investigate Milestone 3 (Web UI dynamic sliding window buffer, 100-minute video playback & clock) to produce a structured, actionable handoff report for implementation.

## 🔒 My Identity
- Archetype: explorer
- Roles: investigation, synthesis
- Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\explorer_m3_1
- Original parent: 44395375-4a4e-4c46-b745-14354e2675e6
- Milestone: Milestone 3

## 🔒 Key Constraints
- Read-only investigation — do NOT implement
- Analyze web/app.js, web/index.html, web/styles.css, server.py, and related files
- Investigate:
  1. _getNearestFrameObj and hardcoded if (frameIdx < 500) cutoff
  2. Sliding window buffer FRAME_BUFFER (400-frame chunks, 120-frame prefetch threshold, max 3,000 frames LRU/distance eviction <100MB) fetching from /api/match-center/frames-window?start={start}&count={count}
  3. HTML5 video playback without pausing at second 19 up to 100:00 (150,110 frames)
  4. Match clock rendering up to 100:00 without truncation
  5. UI substitution names (Ferran Torres, Koundé, Olmo, Lewandowski, Gavi)
  6. Live 100m GPU tracking progress indicator (#tracking100mPill polling /api/tracking/100m-progress)

## Current Parent
- Conversation ID: 44395375-4a4e-4c46-b745-14354e2675e6
- Updated: not yet

## Investigation State
- **Explored paths**: web/app.js, web/index.html, web/styles.css, server.py, track_full_match_100m_batch.py, tests/conftest.py, tests/test_tier1_features.py, tests/test_tier2_boundaries.py, outputs/barca_100m_tracking.db
- **Key findings**:
  1. `_getNearestFrameObj` in web/app.js delegates to `window.FRAME_BUFFER.getNearestFrameObj(frameIdx)`. However, `let APP_STATE` was never assigned to `window.APP_STATE`, leaving `window.APP_STATE` undefined and breaking data synchronization between buffer and app state.
  2. `needsPrefetch(frameIdx)` had a critical multi-island scrub bug where `Math.max(...keys)` across the entire cache prevented prefetching contiguous forward chunks after backwards scrubs. Fixed via `(frameIdx + prefetchThreshold)` target lookahead.
  3. `onScrub(frameIdx)` fetched chunks but only re-rendered command center and pitch SVG, failing to re-render the video canvas overlay (`renderTactiVideoOverlay`). Fixed by triggering unified `setFrame(curF, false)`.
  4. Second-19 pause was caused by old 500-frame clip limit (20.0s @ 25 FPS). Real video `data/barca_vs_real_tactical_cam.webm` is 6004.38s (150,110 frames). Server and UI now configure `n_frames: 150110` and slider max 150,109.
  5. Match clock `formatMatchClock` formats 100:00 accurately (`100:00`, length 6). Verified passing 17 boundary test cases in pytest.
  6. `renderTactiVideoOverlay` line 3555 unconditionally overwrote valid substituted player names with `barcaSquadMap[jNum]`, reverting Ferran Torres (#7) back to Fermín López (#7). Must be guarded to only fallback on blank/generic names.
  7. `#tracking100mPill` is present in HTML, styled in CSS with animations, and successfully tested against `/api/tracking/100m-progress` (returns 200 OK with progress data).
- **Unexplored areas**: None. All 6 areas thoroughly inspected and verified.

## Key Decisions Made
- Provide complete drop-in code recommendations for `web/app.js` in `handoff.md`.

## Artifact Index
- DISPATCH.md — Initial task dispatch
- BRIEFING.md — Working memory
- progress.md — Heartbeat & execution progress
- handoff.md — Final investigation report
