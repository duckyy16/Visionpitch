# PLAN_BACKEND.md (VisionPitch — Unified Audit & Patched Specification)

Executor: Hermes Agent. Run phases in order. A phase is done only when its visual QA images were opened and inspected. JSON averages alone never close a phase.

## 0. Ground rules

1. Backup first: `cp outputs/bayern_psg_60s.db outputs/bayern_psg_60s_before_plan.db` (skip if it exists).
2. Never run the old Pass 2 ball solver in `ultra_refine_60s.py`. The DB ball is the Viterbi result. Only reproject it (Phase 6).
3. Old cache files stay untouched. New caches use the `_v2` / `_v1` names given below.
4. Every threshold is a named constant at the top of the module that uses it. No frame numbers, no pixel rectangles, no club colors in code.
5. After each phase write `qa_out/phaseN_report.md` with commands run, numbers, image paths, pass/fail.
6. GPU: one model resident at a time, FP16 inference, `torch.cuda.empty_cache()` between passes. Peak target under 6 GB.

## 0.5. Stop milestones for Hermes

Three strict stop milestones: Phase 0 to 1, Phase 2 to 5, and Phase 6 to 9. Only the final milestone is allowed to write to the DB.

**General rule:** Each milestone ends with `qa_out/GATE_Mx.md` recording `PASS` or `FAIL` along with metrics and image paths. Hermes stops completely. Only proceed to the next milestone after the user replies `GO Mx+1`. Hermes must not loosen thresholds or downgrade flags when a gate fails. `--stage h` and `--stage players` open the DB in `mode=ro` and only write caches. Only `--stage write` may `UPDATE` the DB.

### M1: Phase 0 and Phase 1 (homography), DB read-only

Gate G1 PASSES only when all of the following hold:
- `vp_math_check.py` items 1 to 4 of §9.1 pass.
- A1 (median `line_fit_px` <= 6 on QA frames, fail if > 10) and A8 (coverage >= baseline, schema, `H @ H_inv` within 1e-6).
- All 5 overlay images have been opened and inspected; template lines match painted pitch lines within ~6 px.
- Log the `src` breakdown (`ai/lk/interp/legacy`) and any LK chains stopped due to `line_fit_px`.

If G1 fails: at most 2 tuning rounds on the CPU step `pass1b_solve`, reusing the `pass1a` cache (do not re-run the GPU). Then stop and report.

### M2: Phase 2 to 5 (detect, track, filter, roles), DB still read-only

Results are written to a new cache `outputs/<db_stem>_cache_passR_roles_v1.pkl`, which Phase 6 reads from. `vp_visual_qa.py` must support `--source {cache,db}` to render overlays directly from cache.

Gate G2 PASSES only when all of the following hold:
- A2, A3, A4, A6 computed on the track table pass.
- `dropped.csv` and `rigid_candidates.csv` are printed, along with whether 4.R was active or log-only.
- GK and REF counts per frame are reported; `ref_missing` is logged if applicable.
- Overlays for f205, f600, f1200 rendered from cache pass the §9.4 protocol: no object behind the left goal post at f205, REF in the center circle at f600, isolated PSG player detected at f1200. Missed-player check: if > 2 missed players have bbox height >= 24 px, re-run Phase 2 with `--sahi-players` exactly once.

### M3: Phase 6 to 9 (DB write, engine, heatmap, QA)

- **M3a:** Verify backup exists, run `--stage write` (6.1 to 6.5). Check A7 (including the new assertions in 6.3), A8, and schema before running the engine. If it fails, restore `outputs/bayern_psg_60s_before_plan.db` and stop.
- **M3b:** Run engine, patch server, verify A5, A9 to A11, full 5-frame §9.4 visual protocol, and write `final_report.md`.

Gate G3 PASSES when both M3a and M3b PASS and `final_report.md` contains all baseline-vs-final numbers.

## 1. Root causes (mapped to code)

- **RC1 `ultra_refine_60s.py::pass3_global_player_refinement`, first loop.** Projected `(x,y)` inside `[-6, 111]x[-6, 74]` is clamped to `[0.5, 104.5]x[0.5, 67.5]`. Off-pitch objects (camera behind the goal post, stewards behind boards) become boundary players. Outside that range the old stale `x,y` is kept. This explains PSG LENGTH 45.8 m at f205 (junk at x about 0.5 plus a real player at x about 46).
- **RC2 No role resolution after upstream tagging.** `team_votes` skips flagged players, so GK/referee tracks never get a track-level lock. `is_gk` is per frame. The Bayern GK at f205 carries `team=1, is_gk=false` and counts as a PSG outfielder.
- **RC3 `tactical_insight_engine.py::_filter_outfield_players`.** Flag-only filter. The "untagged deep GK" heuristic removes at most one player, only for the team whose `_team_defends_left` matches. A GK mislabeled as team 1 has own-goal distance about 100 m, so it never triggers. No cap of 10 outfielders.
- **RC4 `_team_defends_left` + `H2_KICKOFF_FRAME = 71375`.** Attack direction comes from a hardcoded kickoff frame of another match. Breaks xT, defensive lines and formation on any other clip.
- **RC5 `solve_homography_from_landmarks`.** `cv2.findHomography(src_px, dst_m, ..., 2.5)` takes its RANSAC threshold in destination units, so it is 2.5 **meters** (3.0 in the fallback). The 22 px median check runs on all points, not inliers. Only 4 points needed, no non-collinearity or area check.
- **RC6 `pass1_ultra_homography` LK fallback and smoothing.** LK chain has no length limit, `last_H` is overwritten by LK output (drift accumulates), features are unmasked (scrolling LED boards, players, crowd). `existing_H` fallback is unvalidated. Segmenting uses `jump > 12.0 m`, so errors under 12 m pass, and SG(13) smears isolated bad solves. The 4 anchors sit at 22-78% x 36-84% of the image, so the far touchline (v about 110-130 px at f600) is extrapolated. This is the likely reason the LED-board object lands inside the pitch.
- **RC7 Referee labeled GK at f600.** Role assignment lives in `step1_tracker.py` (not in this chat). The person stands visibly in the center circle, so a correct H puts him near x=52; an H error large enough to fake a penalty-box position is implausible. Most likely cause is a cluster-index or color based GK/REF assignment with no position or team-side check. Phase 0 reprojection grid confirms or refutes this.
- **RC8 Missed players (f600, f1200).** Detector settings live in `step1_tracker.py`. Far players are about 25-35 px tall at 1080p. If inference ran at imgsz 960 they shrink to 12-17 px, and conf 0.25 cuts the rest. Phase 0 must read the actual values.
- **RC9 `in_cleat_zone` (ball Pass 2A).** Treats `bbox` as `x1,y1,x2,y2` but DB boxes are `[x, y, w, h]`. The filter never fires. **Do not fix in this milestone**, it would change ball candidates. Log as follow-up.
- **RC10 Synthetic DB fields.** `conf=0.92` and `speed=11.5` are constant in the sample; `jersey == id`; labels show `#id` track ids as shirt numbers. They carry no quality signal. Re-detection must supply real conf.
- **RC11 `server.py::_build_db_outfield_heatmaps`.** Two hardcoded isolated-GK heuristics (`fx<=12`, `13.84<=fy<=54.16`, `mean_x` rule), not team or side aware. Step distance is summed from raw positions, so jitter inflates it. Team aggregate is already per track over all valid tracks (no top-10 truncation); keep that.
- **RC12 `ultra_refine_60s.py::main`.** Overwrites `ball_json` with the bidirectional solver output. Also, when H changes, stored ball `[x,y]` (list schema, no u,v) becomes inconsistent with players.

## 2. Invariants (must not regress)

- Ball: same set of non-null frames (coverage 93.7%), 12 tracklets, 0 center-spot `(52.5, 34.0)` balls, 0 phantom passing frames (`carrier None` and `lanes > 0`).
- Carrier thresholds untouched: `CARRIER_MAX_DIST_M=2.2`, `CARRIER_MAX_BALL_SPEED_MPS=11.5`, lock 3 frames. Carrier lock % stays within +/-2.0 pp of the Phase 0 baseline (26.7-29.9%).
- `homography_json` schema: `{"H": 3x3, "H_inv": 3x3}`. Additive keys `src` and `line_fit_px` are allowed. `H @ H_inv` equals identity within 1e-6.
- `players_json` item keys unchanged: `id, team, role, is_gk, is_referee, bbox[x,y,w,h], u, v, x, y, conf, jersey, number, player_name, label, full_label, slot, speed`. Additive key allowed: `interp` (bool).
- Never write `mu_lines_json` or `insight_json` from `ultra_refine`. The engine rebuilds `insight_json`.
- No `TactiVision`, `FC Barcelona`, `Real Madrid`, `Barca` strings in DB columns or in `/api/state`, `/api/heatmap-roster` output.

## 3. Files

New: `vp_lines.py`, `vp_players.py`, `tools/vp_baseline.py`, `tools/vp_visual_qa.py`, `tools/vp_math_check.py`.
Modified: `ultra_refine_60s.py` (add `--stage {h,players,write,all}`, `--rebuild-ball` default off), `tactical_insight_engine.py`, `server.py`.

## 4. Phases

### Phase 0. Baseline and discovery (no code changes)

1. Print `YOLO("models/best_v2.pt").names`, `ultralytics.__version__`, versions of `scipy, scikit-learn, opencv-python`.
2. Read `step1_tracker.py`; record detector `imgsz`, `conf`, `iou`, tracker yaml, and how `is_gk`, `is_referee`, `team` are assigned. Write findings to `qa_out/phase0_report.md`.
3. SQL: `DISTINCT` combinations of `(team, role, is_gk, is_referee, slot, full_label)` with counts. Copy the exact encodings for outfield, GK and referee. If no referee rows exist, use `team=-1, role="referee", slot="REF"`.
4. `grep -n "\.speed" web/tactivision.js` to decide the unit of `speed`. Default km/h if unclear.
5. `tools/vp_baseline.py` writes `qa_out/baseline.json`: SHA1 of concatenated `ball_json`, ball non-null count, per-frame ball image position `H_inv @ ball_xy` (array), per-team outfield count mean, per-team LENGTH mean and max, carrier lock %, illegal center balls, phantom passing frames, homography coverage. Also measure the baseline noise floor of the displacement field `d` to calibrate `V_ART_MAX = max(2.0, 1.5 * measured p99)` in Phase 6.3.
6. Render baseline overlays (tool from Phase 9) for frames `100, 205, 600, 1200, 1600` into `qa_out/baseline_f*.jpg`. Confirm the screenshot bugs reproduce. Open them.

### Phase 1. Homography (replaces Pass 1 internals, keeps function name `pass1_ultra_homography` as a wrapper)

**1A. `pass1a_landmarks` (GPU, cached).** Keep the existing two-scale pose inference and landmark merge. Do not solve. Save `{fi: {name: (u, v, conf)}}` to `outputs/<db_stem>_cache_pass1a_lms_v2.pkl`. Tuning below never re-runs the GPU.

**1B. `pass1b_solve` (CPU).**

1. Per frame estimate pitch to image: `Hinv_px, mask = cv2.findHomography(dst_pitch_m, src_px, cv2.USAC_MAGSAC, ransacReprojThreshold=4.0, maxIters=5000, confidence=0.999)`. Fallback `cv2.RANSAC, 4.0`. Now the threshold is in pixels. `H = inv(Hinv_px)`, normalize `H[2,2]=1`.
2. Accept only if all hold: inliers >= 4; inlier pitch points convex hull area >= 60 m^2; inlier RMS <= 3.5 px and max <= 8 px; if >= 6 landmarks, inliers >= 60% of them; `is_sane_H` passes.
3. Compute `line_fit_px` (1C) on accepted H. Reject if it is computable and > 10 px.
4. Gaps (LK propagation with RANSAC + inlier refit):
   - Feature mask: pitch polygon from the nearest accepted H, eroded 10 px, restricted to grass or line pixels, excluding legacy bboxes dilated by 8 px.
   - Step-by-step LK `t -> t+1`, forward-backward check <= 1.0 px.
   - Estimate image-to-image motion: `G, mask = cv2.findHomography(p_t, p_t1, cv2.RANSAC, 1.5, maxIters=2000, confidence=0.995)`, then **least-squares refit on inliers only**.
   - Accept `G` only if inliers >= 40, inlier ratio >= 0.5, inlier bounding box covers >= 25% of the pitch polygon bounding box, and `sqrt(|det A|)` of `G` lies in `[0.97, 1.03]`.
   - Update `H_{t+1} = H_t @ inv(G)` (`H` maps image to pitch).
   - Keep existing limits: max 8 frames per chain (forward and backward), stop if `line_fit_px > 12`, never assign `last_H` from LK output across more than 8 frames.
5. Cut detection: median over 9 anchors of pixel displacement `> 200 px` for 3 consecutive frames starts a new segment. Isolated jumps are outliers, not cuts.
6. Anchors: 3x3 image grid at `u in {0.15, 0.5, 0.85}*W`, `v in {0.45, 0.65, 0.85}*H`, projected to pitch meters. Hampel per coordinate, window 15 frames, reject if `|x - med| > 3.5*1.4826*MAD + 0.4 m`. A frame with >= 3 of 9 anchors flagged loses its H.
7. Interpolate lost runs <= 15 frames inside a segment (linear on anchors). Longer runs stay `None`.
8. Smooth anchors with SG window 13, order 2 per segment (segments >= 13 frames). Rebuild each H by least squares: `cv2.findHomography(img_anchors_px, smoothed_anchors_m, 0)`. Guard: if `line_fit_px` after smoothing exceeds the unsmoothed value by more than 2 px, keep the unsmoothed H.
9. Coverage: for frames still `None`, fall back to legacy `existing_H` only if its `line_fit_px <= 12`. Final coverage must be >= the legacy coverage.
10. Output `{"H","H_inv","src":"ai|lk|interp|legacy","line_fit_px":float}`. Cache to `_cache_pass1b_H_v2.pkl`.

**1C. `vp_lines.py::line_fit_px(frame_bgr, H_inv, grass_hue)`.**
Template (FIFA 105x68): touchlines, goal lines, halfway, center circle r=9.15, penalty areas 16.5 x 40.32, six-yard boxes 5.5 x 18.32, penalty spots at 11 m, penalty arcs r=9.15 outside the box. Sample every 0.5 m.
Line mask: white top-hat (`MORPH_TOPHAT`, ellipse 15x15) > 25 and V >= 150, S <= 70, inside the projected pitch polygon eroded 3 px. Distance transform of the inverted mask. Project template points, keep those inside the image and below the pitch polygon top edge. Return median distance in px and point count; return `None` if fewer than 120 points.

### Phase 2. Player detection pass (GPU, cached)

`vp_players.py::detect_players`. Cache: `outputs/<db_stem>_cache_passP_dets_v1.pkl`.

**Constants:** `GRASS_PCT = (2, 98)`, `GRASS_MARGIN = (H: 3, S: 12, V: 12)`, `GRASS_MODEL_REFRESH = 300` frames.

1. Class set: names in `{player, goalkeeper, referee, person}` (case-insensitive). If none exist, stop and use `yolo11l.pt` with `classes=[0]`.
2. Per frame: `predict(frame, imgsz=1920, conf=0.10, iou=0.55, half=True)`. On OOM retry at 1536. Flag `--sahi-players` adds 2x2 tiles at 1280 (reuse `get_sahi_tiles`) merged with class-agnostic NMS IoU 0.5. Enable it only if Phase 9 recall fails.
3. Per box store: `xyxy, conf, cls, lab(3), n_valid_px, grass_frac`.
4. Descriptor: torso rect (`x1+0.2w .. x1+0.8w`, `y1+0.18h .. y1+0.55h`) and conversion to Lab (`L=Lcv*100/255`, `a=acv-128`, `b=bcv-128`) remain unchanged. New adaptive HSV grass mask:
   - Grass model: every `GRASS_MODEL_REFRESH` (300) frames, sample 5 evenly spaced frames, collect HSV pixels inside the projected pitch polygon (eroded 10 px), excluding line pixels (top-hat mask from 1C) and legacy bboxes. Compute p2 and p98 percentiles independently for H, S, and V.
   - A pixel is classified as grass **if and only if** all three channels fall within `[p2 - margin, p98 + margin]`. All remaining pixels are kit pixels.
   - Descriptor is valid only if >= 12 kit pixels remain. Otherwise set `desc_valid = False` and the track goes to pool N (Step 5.4).
   - Remove the old `|hue - grass_hue| <= 14, S >= 40` threshold.
   - *(Unresolved risk note: dark-green kits overlapping shadowed grass at low V can still be masked as grass; they fall into `desc_valid = False` -> pool N, and GKs are still recovered by position in Step 5.5.)*
5. Expected cost: about 1806 frames at a few fps on the A2000. If Phase 9 recall passes without tiles, keep tiles off.

### Phase 3. Pitch-space tracking (CPU)

`vp_players.py::track_pitch_space`. Tracking in meters removes camera pan.

1. Foot point `(u, v) = ((x1+x2)/2, y2 - 2)`, project with the frame's H. Frames with `H=None` are skipped and tracks coast.
2. Kalman constant velocity in `[x, y, vx, vy]`, `dt = 1/fps`, accel noise 3.0 m/s^2, measurement sigma 0.4 m.
3. Stage 1: detections with `conf >= 0.35` vs active tracks, Hungarian on `cost = d_m + 0.04*dE_w`. Gate `d_m <= 1.2 + 0.35*k` (k = frames since last update), `dE_w <= 45` when both descriptors valid.
4. Stage 2: unmatched tracks vs detections with `0.10 <= conf < 0.35`, gate `d_m <= 1.0 + 0.3*k`.
5. New track from an unmatched detection with `conf >= 0.45`; confirmed after 5 hits in 10 frames. Lost buffer 45 frames. All tracks terminate at a segment cut from Phase 1.
6. `dE_w = sqrt((0.5*dL)^2 + da^2 + db^2)`. L is down-weighted for stadium shadows.
7. Stitch tracklets: gap <= 150 frames, no overlap, `d <= 8.0*gap_s + 1.0 m`, `dE_w <= 25`, greedy by cost.
8. Drop tracks shorter than 12 frames. Linearly interpolate gaps <= 6 frames in meters and pixels (including bbox), set `interp: true`, `conf = min(neighbor conf)`.

### Phase 4. Pitch and artifact gating

Frame-level drop of a detection if any:
- foot outside `[-2.0, 107.0] x [-2.0, 70.0]`;
- `h/w` outside `[1.0, 5.0]`;
- height outside `[0.62, 1.45] * h_fit(v)`, where `h_fit(v)` is a Theil-Sen line (`scipy.stats.theilslopes`) of box height vs foot `v` over detections with `conf >= 0.35` inside the pitch. Needs >= 8 points; otherwise use the median coefficients of the surrounding +/-15 frames; if none, skip this gate. Perspective makes person height linear in `v`.

Track-level drop if any:
- fraction of frames with foot inside `[-0.5, 105.5] x [-0.5, 68.5]` is below 0.6;
- median signed boundary distance `< 0.0 m` (outside the pitch);
- static and on a touchline: extent (max distance from median) <= 0.8 m, length >= 150 frames, median `min(y, 68-y) <= 2.0 m`. Goal-line side is excluded here so a GK standing still is never dropped by this touchline rule. A throw-in taker waiting more than 5 s can be dropped; accepted trade-off.

**Phase 4.R. Rigid-object filter near the goal line (runs before Phase 5)**

Position variance alone is unsafe for GKs; the discriminating signal is bbox width fluctuation (`CVw`), combined with high-pass stabilized foot RMS and a self-disabling safety guard. Runs **before Phase 5** so a long static rigid object cannot win GK selection via `score = length` in Step 5.5.

**Constants:** `RIGID_MIN_LEN = 240`, `RIGID_GOAL_BAND_M = 4.0`, `RIGID_HP_WIN = 31`, `RIGID_HP_RMS_PX = 1.6`, `RIGID_CVW_ABS = 0.05`, `RIGID_CVW_REL = 0.5`, `RIGID_MIN_BOX_W_PX = 20`.

Drop a track if **all** of the following hold simultaneously:
1. Continuous run >= `RIGID_MIN_LEN` (240) frames (gaps <= 3 frames) and median signed distance to the nearest goal line <= `RIGID_GOAL_BAND_M` (4.0 m, including outside the pitch).
2. Stabilized foot position: `(u', v') = H_ref_inv @ H_t @ [u, v, 1]`, where `H_ref` is the segment median H. High-pass residual `x - movmedian(RIGID_HP_WIN)` has max-axis RMS <= `RIGID_HP_RMS_PX` (1.6 px).
3. Bbox width coefficient of variation `CVw = std(w) / mean(w)` <= `min(RIGID_CVW_ABS, RIGID_CVW_REL * median_CVw_outfield)`, where `median_CVw_outfield` is computed across outfield tracks of length >= 240 in the clip.
4. Median bbox width >= `RIGID_MIN_BOX_W_PX` (20 px). If smaller, log-only (do not drop).

**Self-disable safety guard:** If `0.5 * median_CVw_outfield < 0.03`, switch Phase 4.R to log-only mode (real-player CV is hitting the bbox noise floor). Write `qa_out/rigid_candidates.csv` for all tracks in the goal band with columns: `track, len, hp_rms, CVw, median_w, dropped`.

Log every drop with `(frame, track, reason)` into `qa_out/dropped.csv`. The overlay tool draws them as red X.

### Phase 5. Role and team classification (unsupervised)

**Constants:** `TEAM_W_CAP = 300`, `N_THR_FLOOR = 12`, `N_THR_K = 3.0`, `TRIM_K = 2.5`, `REF_MAX_OVERLAP = 2` frames.

1. Track descriptor: median Lab over valid frames (>= 8).
2. Team candidates: length >= 30, inside ratio >= 0.8, descriptor valid.
3. KMeans clustering with capped weights and K=3 probe:
   - Run KMeans on `(0.5*L, a, b)` with `sample_weight = min(length, TEAM_W_CAP)`.
   - Before fitting `K=2`, run a `K=3` probe. Any cluster with `<= 3` tracks is treated as a seed for pool N. If exactly 2 remaining clusters have `>= 4` tracks, use their centroids to initialize `K=2`. Otherwise fit `K=2` normally.
4. Trimmed centroid refinement and per-cluster outlier gating:
   - Perform 2 rounds of trimmed refinement: in each round, drop tracks whose `dE_w` to their assigned centroid exceeds `max(12, TRIM_K * median_cluster)`, then recompute each centroid as the median of the remaining tracks.
   - Compute a **per-cluster** threshold: `thr_c = max(N_THR_FLOOR, median_c + N_THR_K * 1.4826 * MAD_c)`, where `median_c` and `MAD_c` are computed over tracks assigned to cluster `c` (not pooled globally).
   - Tracks exceeding `thr_c`, or with `desc_valid == False`, go to pool N.
   - Keep `dE_w` with `0.5` weight on `L` to remain robust to stadium shadows.
5. GK, per goal side `g in {x=0, x=105}`: candidate if median distance to goal line `<= 20 m`, median `|y-34| <= 20.16`, and 90% of frames within 40 m of the goal line. Score = `length * (1.0 if in N else 0.25)`. Take candidates greedily with no temporal overlap, max 1 GK per side per frame. A candidate outside N (position-only fallback) also needs a median distance of >= 12 m to the nearest same-team outfield track. Record `gk_source` as `color` or `position`.
6. GK team: the team whose outfield centroid is closer to goal `g`, averaged over frames where both teams have >= 5 outfield tracks. Never assign GK team by color.
7. Referee (greedy non-overlapping selection):
   - Candidates: tracks in pool N minus tracks already assigned as GK in Step 5.5, with `length >= 30` and `inside_ratio >= 0.6`.
   - Score = number of in-pitch frames.
   - Select greedily in descending score order. Accept a candidate if its frame overlap with all already-selected REF tracks is `<= REF_MAX_OVERLAP` (2 frames, allowing ID handoff). Max 1 REF per frame (same as GK).
   - Unselected tracks in N are dropped with reason `N_unassigned` and logged to `qa_out/dropped.csv`.
   - A referee has no position prior, so an interior center-circle person cannot become a GK. *(Note: if the referee kit genuinely matches a team kit in color, the error will surface at the f600 visual check in §9.4; Hermes logs `ref_missing=true` in the report without guessing.)*
8. Cluster to team index: for each cluster, the share of its frames overlapping (foot distance <= 25 px, same frame) a legacy DB player with `team=0`. Majority maps to team 0. If no legacy rows exist, brighter centroid is team 0.
9. Caps: per frame per team `> 10` outfield, drop the lowest `q = conf * inside_ratio * min(1, len/90)`. Duplicates: same team, foot distance `< 0.7 m` and box IoU `> 0.5`, drop the shorter track's detection. Log counts.
10. Orientation per clock half group: `team0_defends_left = True` if team-0 GK median `x < 52.5`; if no GK, sign of `mean(x_team0 - x_team1) < 0`. Written to `clock_json["team0_defends_left"]`.
11. Diagnostic only: if detector classes include goalkeeper/referee, log the agreement rate. Never use them as the decision.

Write Phase 2–5 outputs to `outputs/<db_stem>_cache_passR_roles_v1.pkl`.

### Phase 6. Assembly, ball reprojection, DB write

1. Player item: `id` = track id, `team`, `role`, `is_gk`, `is_referee` per Phase 0 encodings. `bbox=[x1,y1,w,h]` rounded 1, `u`, `v` as in Phase 3, `x,y = H @ (u,v)` rounded 3, clamp to `[0,105]x[0,68]`. `conf` real. `jersey=id`, `number=str(id)`, `player_name=""`. `label="#id"` outfield, `"GK"`, `"REF"`. `slot`: team code outfield, `"GK"`, `"REF"`. `full_label` from Phase 0 encodings (`"Referee"` for officials).
2. Smooth `x,y` per continuous track segment with the existing `zero_phase_smooth_1d(win=7, poly=2)`. `speed` = km/h from central difference over +/-3 frames of smoothed positions (unit per Phase 0).
3. Ball reprojection with smooth displacement field `d` (replaces direct per-frame overwrite):
   **Constants:** `BALL_HAMPEL = (15, 3.5, 0.15 m)`, `V_ART_MAX = 2.0 m/s` (calibrated in Phase 0 as `max(2.0, 1.5 * measured p99)`).
   - Capture `H_old_inv` before overwriting `homography_json`.
   - For frames with non-null `ball_json` and both `H_old` and `H_new` available: compute `uv = H_old_inv @ [bx, by, 1]`, `xy_new = H_new @ uv` (unclipped), and displacement `d_t = xy_new - xy_old`.
   - A frame is eligible if `line_fit_px(H_new) <= 10`. Within each ball tracklet, apply Hampel filtering (`BALL_HAMPEL`) separately to each axis of `d`. Flagged frames are excluded from the trusted set `ok`.
   - Compute `d_use` by linearly interpolating `d` across `ok` frames within the tracklet, holding the nearest value at both ends. Frames with `H_new = None` also apply `d_use` instead of leaving `xy_old` unshifted (avoiding mixed coordinate frames).
   - Compute `xy = clip(xy_old + d_use)` to `[0.5, 104.5] x [0.5, 67.5]`, write list schema `[x, y]` rounded to 3 decimals. If a tracklet has zero `ok` frames, keep `xy_old` and increment `ball_h_mismatch`.
4. Ball reprojection assertions:
   - (a) `ok` frames: image-space ball position error before vs after `< 0.5 px`;
   - (b) intervened frames (flagged or `H_new=None` gaps): log max pixel error, must be `<= 20 px` and account for `<= 5%` of non-null ball frames;
   - (c) artificial velocity `|Δd_use| * fps / gap <= V_ART_MAX` on every consecutive ball-frame pair;
   - (d) count of frames with ball speed `> 11.5 m/s`: new `<= baseline + 2`;
   - (e) non-null ball frame count equals baseline.
5. `UPDATE frames SET players_json, ball_json, clock_json, homography_json` only.
6. Run `python tactical_insight_engine.py --db-path outputs/bayern_psg_60s.db --fps 30`.

### Phase 7. Engine patches (`tactical_insight_engine.py`)

1. In `process_frame`: `half_display = self._resolve_half(...)` (unchanged, goes to payload `"half"`). Orientation variable `half = 1 if clock.get("team0_defends_left") is True else 2 if ... is False else half_display`. Use `half` for every orientation call.
2. Delete the untagged-GK block in `_filter_outfield_players`. Add a deterministic cap: if a team has more than 10 players, keep the 10 with highest `conf`, ties by `id`.
3. Remove `TactiVision` strings in docstrings and comments of this file.
4. Do not touch carrier, passing, pressing code.

### Phase 8. Heatmap backend (`server.py::_build_db_outfield_heatmaps`)

1. Delete the per-frame `is_isolated_gk` block and the track-level `mean_x <= 10.5 / >= 94.5` block. Exclusion uses `_is_gk_or_ref_player` flags only.
2. In `_summarize_team_outfield` and the per-player summary: split each track into runs where consecutive frame gaps <= 3, smooth each run with `scipy.signal.savgol_filter(window=15, polyorder=2)` (shrink to the largest odd window <= run length, skip runs < 5), then sum step distances. Keep the 38.5 km/h step cap and count dropped steps.
3. Keep team aggregation over all valid tracks. Add additive response fields `n_valid_tracks`, `n_excluded_flagged`, `n_excluded_short`, `dropped_steps`.
4. Do not import `ultra_refine_60s` or torch into `server.py`.

## 5. Phase 9. QA and acceptance

### 9.1 `tools/vp_math_check.py` (pure Python, runs first)

- Project the pitch template with a known synthetic H, add 2 px noise, assert `line_fit_px` between 1.0 and 3.5.
- Inject 10 px outliers into a smooth anchor series, assert Hampel flags every one and flags no clean sample.
- SG(13, 2) frequency response at 30 FPS: -3 dB point must lie between 2 and 8 Hz. Print it.
- `H @ H_inv` close to identity for 100 random valid H, tolerance 1e-6.
- Torso crop: test 3 kits (neon lime, pale green, yellow-green) at box heights `24, 28, 40, 66 px` with border grass mixing. Assert `>= 12` valid non-grass pixels in `>= 99%` of trials. When running on real data, also log `grass_leak`.

### 9.2 `tools/vp_visual_qa.py --source {cache,db} --frames 100 205 600 1200 1600 --out qa_out/`

Per frame produce `f{idx}_overlay.jpg`:
- projected pitch template lines (thin cyan) from `H_inv`;
- player boxes in team colors read from the DB `meta` table, GK white ring `GK`, referee yellow ring `REF`;
- dropped detections as red X with reason;
- header `fNNNN | T0=n | T1=n | REF=n | GK=n`.

Also `f{idx}_map.jpg`: 2D pitch with players and both hulls from `insight_json`, to check no hull reaches behind a goal.

### 9.3 Automated assertions (all 1806 frames unless stated)

| ID | Check | Pass |
|---|---|---|
| A1 | median `line_fit_px` over QA frames | <= 6 (fail > 10) |
| A2 | outfield foot outside `[-0.5,105.5]x[-0.5,68.5]` | 0 detections |
| A3 | outfield per team per frame | <= 10; GK <= 1 per side; REF <= 1 |
| A4 | every GK detection within 40 m of a goal line | 100% |
| A5 | team LENGTH per frame | max <= 80 m, no hull vertex `x < -0.5` or `> 105.5` |
| A6 | GK count in QA frames 600 | 0 if no goal region is in view; no GK inside `|x-52.5| <= 15` anywhere |
| A7 | ball: non-null count, illegal center balls, phantom passing, carrier lock %, max artificial speed, `ball_h_mismatch` | equal / 0 / 0 / within 2.0 pp of baseline / `<= V_ART_MAX` / reported |
| A8 | homography coverage | >= baseline; schema check |
| A9 | heatmap: sum of per-track distance equals team distance within 0.1 m; `n_tracks_used == n_valid_tracks` | pass |
| A10 | per-player mean speed within 3-14 km/h, p98 <= 36 km/h | pass; list violators |
| A11 | forbidden strings in DB text columns and API JSON | 0 |

### 9.4 Visual protocol (mandatory, written into `qa_out/visual_report.md`)

For each of frames `100, 205, 600, 1200, 1600`, open the overlay and also the raw frame at 2x zoom per quadrant. Record per frame: players visible by eye, detections drawn, missed players (note bbox height), and the checks below.

- Template lines coincide with painted lines (within about 6 px).
- f205: Bayern GK is `GK` with Bayern ring, no object behind the left goal post, PSG outfield count <= 10, the PSG midfielder bottom-center is present.
- f600: the referee in the center circle is `REF`, no `T1` on the far-touchline LED board, no GK label.
- f1200: the isolated PSG player in bottom-right open midfield is detected.
- Fail rule: more than 2 missed players with bbox height >= 24 px in any frame. Then rerun Phase 2 with `--sahi-players` and `conf=0.08`, redo Phases 3-6, and repeat.

### 9.5 Exit

All A-checks pass, all five frames pass the visual protocol, `qa_out/final_report.md` lists baseline vs final numbers for: PSG mean/max LENGTH, outfield count means, GK/REF counts, homography coverage, mean `line_fit_px`, carrier lock %, ball hash result. No phase closes on these numbers without the images.

## 6. Open items for Chat 2 and later

- UI work (`PLAN_UI.md`): hull only in SPACES, no GK/REF rings, DPI clipping, 4-tab Playwright checks. Needs `web/index.html`, `web/tactivision.js`, `web/styles.css`.
- Decide whether `tactivision.js` consumes `mu_lines_json` (stale after this run).
- Fix `in_cleat_zone` bbox format only together with a deliberate ball re-run.
- Labels show track ids as `#id`. UI should render `ID 12`, not a shirt number.

## 7. Appendix: Simulation verification notes & assumptions

The patch thresholds above were verified via numpy/scipy/OpenCV simulations (math-tools/SymPy used for pixel counts) to validate logic and boundary behavior; they do not replace real clip measurements. Hermes re-measures these quantities in Phase 0 and at each gate, and critical rules include self-calibration or self-disable guards.

| Assumption | Value used in simulation | Applied in |
|---|---|---|
| Kit and referee Lab colors, descriptor noise | L SD 4.5, a & b SD 3.5; 20% of tracks shadowed with L reduced by 6 to 16 | Phase 5.3–5.4 (Patch 2) |
| Standing human bbox fluctuation | SD ~8% of bbox width | Phase 4.R (Patch 3) |
| Displacement field `d` noise | SD 0.005 m/frame (assuming smoothed `H_new`) | Phase 6.3 (Patch 4) |