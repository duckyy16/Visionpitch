# Phase 0 Discovery Report

## 1. Model & Library Versions

```
Interpreter: C:/Users/stsre/Documents/Full/.venv/Scripts/python.exe
Python version: 3.13.14
Model names: {0: 'ball', 1: 'goalkeeper', 2: 'player', 3: 'referee'}
ultralytics version: 8.4.228
opencv version: 5.1.0
scipy version: 1.18.1
sklearn version: 1.9.1
torch version: 2.11.0+cu128
CUDA available: True (NVIDIA RTX A2000 8GB Laptop GPU)
```

**Note:** Verified against the project `.venv` interpreter. PyTorch `2.11.0+cu128` has full CUDA acceleration enabled on the `NVIDIA RTX A2000 8GB Laptop GPU` (ready for GPU FP16 passes in Phase 1A landmarks).

## 2. step1_tracker.py Detector Settings

| Parameter | Value | Source |
|-----------|-------|--------|
| `imgsz` | 1280 | Line 640, 1184 |
| `conf_threshold` (player) | 0.18 | Line 636, 1187 |
| `ball_conf_threshold` | 0.15 | Line 639, 1188 |
| `iou_threshold` | 0.50 | Line 637 |
| `tracker_config` | `botsort.yaml` | Line 635, 1186 |
| `device` | auto (CUDA if available, else CPU) | Line 93-95, 644-646 |
| `half` (FP16) | True if CUDA | Line 646, 728 |

**GK/Referee/Team Assignment Logic** (lines 1344-1364):
- `raw_ref = p.is_referee or p.role == "referee"`
- `raw_gk = p.is_gk or p.role == "goalkeeper"`
- Penalty box GK override: `is_in_penalty_box(px, py)` AND `team_clf.is_penalty_box_gk_outlier(lab_vec)` → forces `raw_gk = True`
- Non-penalty-box GK suppression: if `raw_gk` AND outside penalty box AND `team_clf.is_strong_outfield_match(lab_vec)` AND `conf < 0.78` → `raw_gk = False`
- `is_ref = team_locker.update_ref(track_id, raw_ref)` (15-frame sliding window, min_votes=3)
- `is_gk = (not is_ref) AND team_locker.update_gk(track_id, raw_gk)`
- Team: `team_clf.predict_team(lab_vec)` → `team_locker.update(track_id, raw_t)` (15-frame window)
- GK team: `team_id = 0 if px < 52.5 else 1` (pitch center split)

## 3. SQL Distinct Role/Team Encodings (from `bayern_psg_60s.db`)

| team | role | is_gk | is_referee | slot | full_label | count |
|------|------|-------|------------|------|------------|-------|
| 0 | outfield | 0 | 0 | FCB | FC Bayern | 15626 |
| 1 | outfield | 0 | 0 | PSG | PSG | 15303 |
| -1 | referee | 0 | 1 | PSG | PSG | 1663 |
| -1 | goalkeeper | 1 | 0 | GK | FC Bayern | 1018 |
| -1 | referee | 0 | 1 | REF | Referee | 945 |
| 1 | outfield | 0 | 0 | REF | Referee | 436 |
| 0 | outfield | 0 | 0 | PSG | PSG | 276 |
| -1 | goalkeeper | 1 | 0 | PSG | PSG | 219 |
| 1 | outfield | 0 | 0 | FCB | FC Bayern | 162 |
| -1 | goalkeeper | 1 | 0 | REF | Referee | 66 |
| 1 | outfield | 0 | 0 | GK | FC Bayern | 24 |
| -1 | referee | 0 | 1 | GK | FC Bayern | 21 |
| 1 | outfield | 0 | 0 | GK | PSG | 17 |
| 0 | outfield | 0 | 0 | REF | Referee | 12 |
| -1 | goalkeeper | 1 | 0 | FCB | FC Bayern | 9 |
| -1 | referee | 0 | 1 | FCB | FC Bayern | 8 |
| -1 | goalkeeper | 1 | 0 | GK | PSG | 4 |
| 0 | outfield | 0 | 0 | GK | FC Bayern | 2 |

**Key observations:**
- Referee encoding is inconsistent: `team=-1, role="referee", is_referee=1` with `slot` ∈ {REF, PSG, GK, FCB} and `full_label` ∈ {Referee, PSG, FC Bayern}
- GK encoding: `team=-1, role="goalkeeper", is_gk=1` with `slot=GK` but `full_label` varies (FC Bayern, PSG, Referee)
- Some outfield players have `slot=REF` or `slot=GK` — likely misclassification
- **Standard encodings to use:**
  - Outfield team 0: `team=0, role="outfield", is_gk=0, is_referee=0, slot="FCB", full_label="FC Bayern"`
  - Outfield team 1: `team=1, role="outfield", is_gk=0, is_referee=0, slot="PSG", full_label="PSG"`
  - GK team 0: `team=0, role="goalkeeper", is_gk=1, is_referee=0, slot="GK", full_label="FC Bayern"`
  - GK team 1: `team=1, role="goalkeeper", is_gk=1, is_referee=0, slot="GK", full_label="PSG"`
  - Referee: `team=-1, role="referee", is_gk=0, is_referee=1, slot="REF", full_label="Referee"`

## 4. Speed Unit in `web/tactivision.js`

- Heatmap displays `top_speed_kmh` and `avg_speed_kmh` (lines 1743-1747)
- Server reads `p.get("speed")` from DB and assigns directly to `speed_kmh` (lines 540, 1779)
- **But** `step1_tracker.py` computes `speed_mps` (meters/second) and stores `round(speed_mps, 1)` (line 1371, 1396)
- **Conclusion:** DB `speed` field is in **m/s** but server/UI treats it as **km/h**. This is a known unit mismatch (RC10). For baseline, we'll note the DB values are m/s.

## 5. Baseline Generation Results

`tools/vp_baseline.py` executed successfully. Key metrics:

| Metric | Value |
|--------|-------|
| ball_sha1 | `996cc98c409846e96233b07585f7323e02bec3e2` |
| ball_non_null_count | 1692 |
| per_team_outfield_count_mean (team0) | 8.81 |
| per_team_outfield_count_mean (team1) | 8.83 |
| team0_length_mean | 30.35 m |
| team0_length_max | 97.77 m |
| team1_length_mean | 34.92 m |
| team1_length_max | 75.10 m |
| carrier_lock_pct | 0.0% |
| illegal_center_balls | 0 |
| phantom_passing_frames | 0 |
| homography_coverage_pct | 100.0% |
| displacement_field_p99_px | 896.61 px |
| V_ART_MAX_calibrated | 1344.92 m/s |

**Note:** The displacement field p99 is extremely high due to homography errors in some frames (outliers with huge pixel jumps). This will be addressed in Phase 1 homography refinement. The V_ART_MAX formula `max(2.0, 1.5 * p99)` gives an unreasonably high value — in Phase 6 we'll use a more robust measure (e.g., p99 of inlier frames only).

## 6. Backup Status

```
outputs/bayern_psg_60s_before_plan.db: CREATED (copied from bayern_psg_60s.db)
```

---

*Report generated during Phase 0 discovery. Will be updated after baseline generation and visual QA.*