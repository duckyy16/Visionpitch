## 2026-11-10T04:55:52Z

You are m2_worker_fix, a versatile implementation and QA worker assigned to Milestone 2 (Backend API in server.py).
Your working directory is: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_worker_fix

MANDATORY INPUTS (You MUST read these before starting work):
- ORIGINAL_REQUEST.md: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\ORIGINAL_REQUEST.md
- PROJECT.md: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\PROJECT.md
- Reviewer 1 Handoff: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_reviewer_1\handoff.md
- Reviewer 2 Handoff: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_reviewer_2\handoff.md
- Challenger 1 Handoff: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m2_challenger_1\handoff.md

MANDATORY INTEGRITY WARNING:
DO NOT CHEAT. All implementations must be genuine. DO NOT hardcode test results, create dummy/facade implementations, or circumvent the intended task. A teamwork_auditor will independently verify your work. Integrity violations WILL be detected and your work WILL be rejected.

WRITE OWNERSHIP:
You exclusively own edits to `server.py`, `.agents/teamwork/m2_worker/verify_server_api.py`, and `tests/`.

TASKS:
1. Optimize `/api/match-center/frames-window` in `server.py` to achieve strictly < 1.0 ms query latency:
   - Cache `max_available_frame` (e.g. timestamped cache refreshed at most once every 2 seconds or on DB write, avoiding repeated `SELECT MAX(frame_idx)` on every single HTTP request).
   - Eliminate per-request filesystem checks (`db_path.exists()`). Check existence once at connection initialization or cache the existence flag.
   - Enforce upper bound on `count`: `count = min(max(count, 0), 1000)` and add Query validation `le=1000`.
   - Ensure PRAGMAs on SQLite connections are executed strictly once per connection, never on every function invocation.
   - Optimize response string assembly and return `Response(content=resp_str, media_type="application/json")`.
2. Run `.agents/teamwork/m2_worker/verify_server_api.py` and ensure line 107 assertion passes:
   `avg_lat < 1.0 ms` over 100 requests. Verify minimum, maximum, and average latencies.
3. Verify test suites:
   Run `python run_tests.py --tier 1` and `python run_tests.py --tier 2` and `python -m pytest tests/`.
4. Write your full implementation and verification report in `handoff.md` in your working directory.
5. Send completion message to orchestrator with your handoff path and benchmark results.
