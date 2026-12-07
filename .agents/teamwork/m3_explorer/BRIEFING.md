# BRIEFING — 2026-11-10T05:36:00Z

## Mission
Investigate web/app.js, web/index.html, video playback freeze at 19s, frame 500 restrictions, clock formatting, tracking pill, and design the sliding window frame buffer for 100m match.

## 🔒 My Identity
- Archetype: explorer
- Roles: explorer, investigator, designer
- Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m3_explorer
- Original parent: a3de965c-613e-423c-881a-c251f328c6ab
- Milestone: Milestone 3 (Web UI in web/app.js and web/index.html)

## 🔒 Key Constraints
- Read-only investigation — do NOT implement
- Strictly read-only on source files, only write inside working directory

## Current Parent
- Conversation ID: a3de965c-613e-423c-881a-c251f328c6ab
- Updated: not yet

## Investigation State
- **Explored paths**:
  - `web/app.js` (lines 1-150, 236-360, 362-460, 678-720, 757-825, 2240-2345, 2750-2785, 3190-3260)
  - `web/index.html` (lines 30-110, 250-320, 325-360)
  - `web/styles.css` (lines 160-185)
  - `server.py` (lines 760-800, 1290-1335, 1400-1600, 2086-2088, 2240-2390)
  - `data/barca_vs_real_tactical_cam.webm` (probed via ffprobe: 6004.381s duration, 1080p, 25 fps, 150,110 frames)
  - `tests/test_tier1_features.py`, `tests/test_tier2_boundaries.py`, `tests/test_tier4_scenarios.py`, `tests/conftest.py`
- **Key findings**:
  - Line 2264 in `web/app.js` has the sole hardcoded `if (frameIdx < 500)` restriction in `_getNearestFrameObj`.
  - Second 19 freeze explained: 19s * 25 FPS = 475f. Playback ran out of initial 500 frames (0..499). Because no sliding window fetch existed and `_getNearestFrameObj` had `if (frameIdx < 500)`, overlays froze/blanked at frame 500. Additionally, clips in `data/clips` are only 25s long.
  - Video file `data/barca_vs_real_tactical_cam.webm` is confirmed present and full length (6004.381s = 100m 04s).
  - `#tracking100mPill` already exists in `web/index.html` (line 44), but is hidden and unpolled. Needs periodic polling of `/api/tracking/100m-progress` and pulse CSS animation.
  - Clock formatting needs unified client `formatMatchClock(frameIdx, fps)` up to 100:00 without string truncation.
  - Client-side sliding window buffer `FRAME_BUFFER` designed: 400 chunk size, 120 prefetch threshold, 3000 max cached frames with distance pruning, non-blocking asynchronous fetch, and seamless integration with `APP_STATE.frames`.
- **Unexplored areas**: None for M3 exploration.

## Key Decisions Made
- `FRAME_BUFFER` will synchronize loaded frames into `APP_STATE.frames` to preserve 100% backward compatibility for all canvas and SVG renderers.
- `_getNearestFrameObj` delegates to `window.FRAME_BUFFER.getNearestFrameObj` with unconditional ±15 tolerance delta search.
- Exact line numbers and drop-in code snippets mapped out for `m3_worker`.

## Artifact Index
- DISPATCH.md — incoming dispatch instructions
- progress.md — liveness heartbeat
- BRIEFING.md — situational awareness
- handoff.md — comprehensive 5-component handoff report for m3_worker and orchestrator
