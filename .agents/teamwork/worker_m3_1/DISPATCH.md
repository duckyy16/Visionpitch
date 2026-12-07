## 2026-11-10T07:20:46Z
You are worker_m3_1, a teamwork_worker.
Your working directory is: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\worker_m3_1\
Your task dispatch file is: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\worker_m3_1\DISPATCH.md

MANDATORY FIRST STEP:
Read ORIGINAL_REQUEST.md at: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\ORIGINAL_REQUEST.md
Read PROJECT.md at: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\PROJECT.md
Read the 3 Explorer handoff reports:
- c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\explorer_m2_1\handoff.md
- c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\explorer_m3_1\handoff.md
- c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\explorer_m3_2\handoff.md

WRITE OWNERSHIP:
You exclusively own:
- server.py
- web/app.js
- web/styles.css

IMPLEMENTATION INSTRUCTIONS:
1. In server.py (_load_match_period_into_state):
   Add fallback to query first 500 frames from outputs/barca_100m_tracking.db into frames_prebuilt if barca_full_match_opening_tracked.json does not exist.
2. In web/app.js:
   - Synchronize window.APP_STATE = APP_STATE in reloadState(), setupLineupControls(), and selectSeamlessPeriod().
   - Redesign SlidingFrameBuffer per explorer_m3_1 handoff (contiguous lookahead in needsPrefetch, prune from cache & state, setFrame on onScrub chunk arrival).
   - In renderTactiVideoOverlay: preserve dynamic p.player_name || p.name; REMOVE destructive line 3555 (else if (barcaSquadMap[jNum])) that forces Ferran Torres #7 back to Fermín López; add missing squad entries 6 (Gavi), 20 (Dani Olmo), 9 (Robert Lewandowski); disambiguate shared #7 in fallback.
   - In setupTracking100mProgressMonitor(): update window.FRAME_BUFFER.maxAvailableFrame from data.processed_frames.
   - Verify .pill-tracking in web/styles.css and live GPU progress display on #tracking100mPill.
3. Verification:
   Run automated test suites:
   python -m pytest tests/test_tier1_features.py tests/test_tier2_boundaries.py tests/test_tier3_combinations.py tests/test_tier4_scenarios.py -v
   Verify all tests pass with zero regressions. Document test execution commands and results in handoff.md.

MANDATORY INTEGRITY WARNING:
DO NOT CHEAT. All implementations must be genuine. DO NOT hardcode test results, create dummy/facade implementations, or circumvent the intended task. A teamwork_auditor will independently verify your work. Integrity violations WILL be detected and your work WILL be rejected.

When completed, write handoff.md in your working directory and notify orchestrator_3 via send_message.
