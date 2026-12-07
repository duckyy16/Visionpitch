# BRIEFING — 2026-11-09T16:32:00Z

## Mission
Implement Milestone 2: Backend API in server.py (Features F3.1, F3.2, F3.3) for sliding window tracking frames retrieval (<1.0 ms latency) and 100-minute tracking progress tracking.

## 🔒 My Identity
- Archetype: teamwork_worker
- Roles: implementer, qa, specialist
- Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_worker
- Original parent: 6782bc4e-ba64-4005-9dc7-b03908111e7b
- Milestone: M2 - Backend API

## 🔒 Key Constraints
- Exclusive write ownership: `server.py` and `.agents/teamwork/m2_worker/*`. Do NOT edit other source files.
- PRAGMAs required for SQLite connection:
  - `PRAGMA journal_mode = WAL;`
  - `PRAGMA synchronous = NORMAL;`
  - `PRAGMA mmap_size = 268435456;`
  - `PRAGMA cache_size = -64000;`
  - `PRAGMA busy_timeout = 5000;`
- Query latency must be strictly < 1.0 ms for 100 frames window.
- Edge handling (F3.3): if `start > max_available_frame`, return HTTP 200 with `returned: 0`, `frames: {}`.
- Progress endpoint (F3.2): read `outputs/barca_100m_tracking_progress.json` or fallback to SQLite `outputs/barca_100m_tracking.db`. Return all required keys.
- Integrity: No cheating, no hardcoded test values, genuine logic.

## Current Parent
- Conversation ID: 6782bc4e-ba64-4005-9dc7-b03908111e7b
- Updated: not yet

## Task Summary
- **What to build**:
  - `GET /api/match-center/frames-window?start={start}&count={count}`
  - `GET /api/tracking/100m-progress`
  - Optimized database connection and retrieval logic in `server.py`.
- **Success criteria**:
  - `pytest tests/test_tier1_features.py -k "BackendAPI" -v` passes.
  - `pytest tests/test_tier2_boundaries.py -k "SlidingWindow" -v` passes.
  - Live query latency < 1.0 ms.
- **Interface contracts**: PROJECT.md, ORIGINAL_REQUEST.md
- **Code layout**: `server.py`

## Change Tracker
- **Files modified**: None yet
- **Build status**: Untested
- **Pending issues**: None

## Quality Status
- **Build/test result**: Pending
- **Lint status**: Pending
- **Tests added/modified**: Pending verification

## Loaded Skills
None requested.

## Key Decisions Made
- [TBD]

## Artifact Index
- `.agents/teamwork/m2_worker/DISPATCH.md` — Dispatch prompt instructions
- `.agents/teamwork/m2_worker/BRIEFING.md` — Agent state and memory
