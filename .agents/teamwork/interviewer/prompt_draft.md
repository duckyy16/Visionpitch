Resume TactiVision 100-minute match tracking from checkpoint, execute Milestone 3 acceptance tests, launch the web server, and continue GPU tracking to 150,110 frames.

Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA
Integrity mode: [OPEN: Which restrictions apply?]

## Verification Resources
- Checkpoint guide: `C:\Users\vdkho\.gemini\antigravity\brain\3e93d67d-be6f-42fc-8c41-6a8e1c56919d\checkpoint_progress_and_resume_guide.md`
- Reference architecture plan: `C:\Users\vdkho\.gemini\antigravity\brain\3e93d67d-be6f-42fc-8c41-6a8e1c56919d\full_match_100m_tracking_plan.md`
- Automated test suites: `tests/`
- SQLite database: `outputs/barca_100m_tracking.db`
- Batch progress file: `outputs/barca_100m_tracking_progress.json`
- [OPEN: Are there additional test suites or verification resources?]

## Requirements

### R1. Checkpoint Reading & Milestone 3 Acceptance Verification
Read `checkpoint_progress_and_resume_guide.md` and run the Milestone 3 acceptance test suite to verify the sliding window buffer, frame queries, and frontend integration.

### R2. Web Server Execution
Start the web application server (`app.py`) serving on `http://127.0.0.1:8000` to support interactive video playback and tracking visualization.

### R3. Resumed GPU Batch Tracking
Launch the GPU batch tracking script (`track_full_match_100m_batch.py`) resuming from the latest processed frame in `outputs/barca_100m_tracking.db` up to the total of 150,110 frames, writing updates to `outputs/barca_100m_tracking_progress.json`.

## Acceptance Criteria

### Milestone 3 Verification
- [ ] [OPEN: What specific test criteria and pass threshold define M3 acceptance?]

### Service & Tracking Execution
- [ ] Server `app.py` is running and accessible on `http://127.0.0.1:8000`.
- [ ] GPU tracking process is actively processing frames, resuming from the latest frame in `outputs/barca_100m_tracking.db` towards 150,110 frames.
- [ ] `outputs/barca_100m_tracking_progress.json` updates with current progress and status.
