## 2026-11-10T06:22:47Z
You are m4_worker, a versatile implementation and QA worker assigned to Milestone 4 (Final Milestone: End-to-End Verification & Full Batch Tracking).
Your working directory is: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m4_worker

MANDATORY INPUTS (You MUST read these before starting work):
- ORIGINAL_REQUEST.md: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\ORIGINAL_REQUEST.md
- PROJECT.md: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\PROJECT.md
- TEST_READY.md: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\TEST_READY.md

MANDATORY INTEGRITY WARNING:
DO NOT CHEAT. All implementations must be genuine. DO NOT hardcode test results, create dummy/facade implementations, or circumvent the intended task. A teamwork_auditor will independently verify your work. Integrity violations WILL be detected and your work WILL be rejected.

WRITE OWNERSHIP:
You exclusively own executing verification commands, launching the server, launching the batch tracker, and writing reports in your working directory.

TASKS:
1. Run Full E2E Verification Test Suite:
   - Run `python run_tests.py` and confirm 100% pass across all 4 tiers (81/81).
   - Run `python -m pytest tests/` and confirm 240/240 tests pass.
2. Live Server Verification:
   - Check if server is already running on port 8000 (e.g. `curl http://127.0.0.1:8000/api/tracking/100m-progress`). If not, launch FastAPI server in the background:
     `python -m uvicorn server:app --host 127.0.0.1 --port 8000` (using run_command with IsDaemon=True).
   - Test endpoints with curl/requests/python:
     `http://127.0.0.1:8000/api/match-center/frames-window?start=0&count=100` (confirm < 1ms query time).
     `http://127.0.0.1:8000/api/tracking/100m-progress`
     `http://127.0.0.1:8000/` (confirm 200 OK HTML).
   - Test UI scrubbing queries across frames 0, 200, 400, 1000.
3. Launch Full Match Background Batch GPU Tracking:
   - Inspect `track_full_match_100m_batch.py` to check resume logic and arguments.
   - Launch the background tracking process on GPU for the full match (resuming from frame 500 to 150,110) with `IsDaemon=True`:
     `python track_full_match_100m_batch.py` (with appropriate flags if any).
   - Verify that it starts running with PyTorch CUDA FP16, detects existing 500 frames, resumes from frame 500, updates `outputs/barca_100m_tracking_progress.json`, and inserts frames into `outputs/barca_100m_tracking.db`.
   - Verify that `/api/tracking/100m-progress` reflects `is_running: true` and active progress metrics.
4. Document all verification outputs, live server responses, and tracking process status in `handoff.md`.
5. Send completion message to orchestrator with your handoff path.
