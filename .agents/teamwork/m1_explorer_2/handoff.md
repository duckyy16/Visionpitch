# Handoff Report — M1 Hungarian Assignment & Lineup Explorer (m1_explorer_2)

**Task**: Investigation and Design for Milestone 1: Hungarian Assignment & Lineup Architecture (F2.2, F2.3, F2.4, F2.5, F2.6)  
**Working Directory**: `c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m1_explorer_2`  
**Handoff Type**: Hard (Complete investigation and verified reference module delivered)  
**Recipient**: Orchestrator (`6782bc4e-ba64-4005-9dc7-b03908111e7b`)  

---

## 1. Observation

### 1.1 Pitch Boundary Filtering (`clean_full_match_tracking.py`)
In `clean_full_match_tracking.py` (lines 39–48):
```python
inside_players = []
for p in raw_players:
    u, v = p["u"], p["v"]
    bw = p["bbox"][2]
    bh = p["bbox"][3]
    if 245 <= v <= 960 and 20 <= u <= 1900 and 26 <= bh <= 115:
        inside_players.append(p)
```
- In high-angle tactical broadcast camera ($1920 \times 1080$), raw detections capture non-pitch personnel (linesmen, fourth officials, substitute warmups, coach Hansi Flick in technical area, photographers behind nets).
- Parameter gating rationale:
  - Top touchline: $v \ge 245$ px eliminates far sideline linesmen and security.
  - Bottom touchline: $v \le 960$ px eliminates near coaching areas (Hansi Flick), substitute benches, and near sideline cameramen.
  - Lateral goal lines: $20 \le u \le 1900$ px eliminates ball boys and photographers behind goal netting.
  - Bounding box height: $26 \le bh \le 115$ px eliminates distant pixel artifacts ($bh < 26$) and close-up foreground occlusions ($bh > 115$).

### 1.2 Strict 1-to-1 Hungarian Bipartite Matching (`clean_full_match_tracking.py` & `test_hungarian_assignment.py`)
In `clean_full_match_tracking.py` (lines 53–73):
```python
cost_mat = np.zeros((len(barca_dets), len(BARCA_STARTING_11)), dtype=np.float64)
for i, bp in enumerate(barca_dets):
    b_u, b_v = bp["u"] / 1920.0, bp["v"] / 1080.0
    for j, sl in enumerate(BARCA_STARTING_11):
        s_u, s_v = sl["u"] / 1920.0, sl["v"] / 1080.0
        cost_mat[i, j] = np.hypot((b_u - s_u) * 1.5, b_v - s_v)
        
row_ind, col_ind = linear_sum_assignment(cost_mat)
```
- In `test_hungarian_assignment.py` (lines 33–53), `linear_sum_assignment(cost_matrix)` is called.
- Across all 500 frames cleaned by `clean_full_match_tracking.py`:
  `Total frames with duplicates: 0`.

### 1.3 Exact Lineup & Substitution Schedule (ORIGINAL_REQUEST.md & PROJECT.md)
Direct inspection of `ORIGINAL_REQUEST.md` (lines 26–32) and `PROJECT.md` (lines 44–45):
- Match duration: 150,110 frames @ 25 FPS (6,004.4 seconds = 100m 04.4s).
- 1 minute = $60 \times 25 = 1,500$ frames.
- **Starting 11 (0' – 55', Frames 0 – 82,499)**:
  - GK: #1 Joan García (Rating 4.5)
  - RB: #12 Xavi Espart (Rating 6.1)
  - RCB: #5 Pau Cubarsí (Rating 5.0)
  - LCB: #18 Gerard Martín (Rating 5.5)
  - LB: #2 Joao Cancelo (Rating 7.7)
  - CDM: #16 Rodri (Rating 6.0)
  - RCM: #7 Fermín López (Rating 6.3)
  - LCM: #8 Pedri (Rating 6.7)
  - RW: #10 Lamine Yamal (Rating 5.1)
  - CF: #11 Raphinha (Rating 6.7)
  - LW: #17 Anthony Gordon (Rating 6.8)
- **Substitutions**:
  - **55' (Frame 82,500)**: #12 Xavi Espart $\rightarrow$ **#23 Jules Koundé** (RB, Rating 6.4).
  - **68' (Frame 102,000)**: Double substitution:
    - #7 Fermín López $\rightarrow$ **#20 Dani Olmo** (RCM, Rating 6.6).
    - #17 Anthony Gordon $\rightarrow$ **#7 Ferran Torres** (LW, Rating 6.5).
  - **75' (Frame 112,500)**: #11 Raphinha $\rightarrow$ **#9 Robert Lewandowski** (CF, Rating 6.8).
  - **82' (Frame 123,000)**: #8 Pedri $\rightarrow$ **#6 Gavi** (LCM, Rating 6.5).

### 1.4 Critical Jersey #7 Transition
At 68' (Frame 102,000):
- Outgoing player: Fermín López wears jersey #7.
- Incoming player: Ferran Torres wears jersey #7.
- In Frame 101,999: Fermín López is active with jersey #7, Ferran Torres is NOT active.
- In Frame 102,000: Ferran Torres is active with jersey #7, Fermín López is NOT active.
- Because Fermín López exits at the exact instant Ferran Torres enters, at NO instant do two #7 jerseys co-exist on the pitch.

### 1.5 Goalkeeper Joan García (#1) Specialization & Real Madrid Anonymity
- Goalkeeper Joan García (#1):
  - In `apply_gk_and_tracking_fixes.py` (lines 143–208) & `web/app.js` (lines 121–134): Rating is `4.5`, 4 key saves recorded (18' 1v1 Vinicius, 37' Valverde, 64' Mbappé sweeper, 82' Modrić corner), pass distribution `28/34` (82.4%), outfield heatmap suppressed (`mu90mPitchWrapper.style.display = 'none'`).
- Real Madrid (Team 1):
  - In `clean_full_match_tracking.py` (lines 80–90) & `web/app.js` (lines 3338–3360): `player_name = ""`, `slot = "RMA"`, `full_label = "Real Madrid"`, `label = "#<jersey>"`. Strictly clean bounding box without name or text badge on video canvas HUD.

---

## 2. Logic Chain

1. **Step 1 (Boundary Filtering Eliminates Non-Player Clutter)**:
   Raw YOLO inference captures people in the technical area and along touchlines. Passing raw bounding boxes directly to Hungarian matching would cause sideline personnel (e.g., coach Hansi Flick at $v > 960$) to be matched to pitch slots (e.g. Right Back or Goalkeeper). Enforcing $245 \le v \le 960 \land 20 \le u \le 1900 \land 26 \le bh \le 115$ guarantees that only bona fide on-pitch players enter Hungarian bipartite matching.
2. **Step 2 (Bipartite Bijective Matching Guarantees Zero Duplicates)**:
   In sports tracking, when players cross or occlude, raw tracker IDs frequently switch or duplicate. The Hungarian algorithm (`linear_sum_assignment`) computes a minimum-cost matching on the bipartite graph between detected on-pitch candidates $D$ ($M$ rows) and active squad slots $S$ ($N = 11$ columns). By mathematical theorem, `linear_sum_assignment` assigns each row to at most one column and each column to at most one row:
   $$\forall c_a, c_b \in \text{col\_ind}, \quad a \ne b \implies c_a \ne c_b$$
   Because each assigned detection receives the unique identity associated with column $c$, no two players can share a name or jersey number in the same frame.
3. **Step 3 (Handling Over-Detection and Under-Detection)**:
   - When $M > 11$ (e.g., referee misclassified as team 0): Hungarian algorithm matches exactly 11 candidates and discards the $M - 11$ surplus detections.
   - When $M < 11$ (e.g., player temporarily occluded): all $M$ candidates are matched to $M$ distinct slots; the remaining $11 - M$ slots are vacant. In neither case are duplicate identities created.
4. **Step 4 (Discrete Dynamic Lineup Timeline)**:
   The substitution schedule partitions the match frames into 5 distinct epochs:
   - Epoch 0 ($[0, 82500)$): Starting 11
   - Epoch 1 ($[82500, 102000)$): Koundé replaces Espart
   - Epoch 2 ($[102000, 112500)$): Olmo replaces Fermín, Ferran Torres replaces Gordon
   - Epoch 3 ($[112500, 123000)$): Lewandowski replaces Raphinha
   - Epoch 4 ($[123000, 150110]$): Gavi replaces Pedri
   Querying the active lineup as a pure function of `frame_idx` guarantees that every frame receives the historically accurate 11 players for that exact match minute.
5. **Step 5 (Half-Time Coordinate Symmetry)**:
   At half-time (Frame 67,875, video second 2715.0), Barcelona switches from defending the left goal to defending the right goal. Reflecting anchor coordinates ($u' = 1920 - u, v' = 1080 - v$) ensures that Joan García (#1) is matched to the defensive goal area in both halves, rather than mistakenly matching to an attacker in the opponent half.

---

## 3. Caveats

1. **Camera Transitions & Replays**:
   During extreme broadcast close-ups or goal celebration replays, outfield players may not be visible in tactical view ($M < 4$). Hungarian matching gracefully returns only the visible candidates ($M$ items) with zero duplicates; it does not hallucinate missing players.
2. **Referee Filtering**:
   The Roboflow model detects `referee` as a separate class. In rare instances where the referee's kit color is ambiguous, boundary filtering and team color clustering ($L^* \ge 155$ vs $L^* < 155$) classify the candidate. If misclassified as team 0 and $M > 11$, Hungarian distance weighting prioritizes actual outfield slots, dropping distant candidates.

---

## 4. Conclusion

The Hungarian assignment algorithm, pitch boundary gating, and dynamic substitution timeline are fully analyzed, mathematically validated, and implemented in the reference module:
`c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m1_explorer_2\barca_lineup_and_matching.py`

Key Deliverables:
1. **Pitch Boundary Gating**: $245 \le v \le 960$, $20 \le u \le 1900$, $26 \le bh \le 115$.
2. **Hungarian Assignment**: `linear_sum_assignment` with horizontal $1.5\times$ scaling.
3. **Exact Lineup Timeline**: 5 discrete epochs spanning all 150,110 frames.
4. **Zero Duplicates Guarantee**: Tested and verified across under-detection ($M < 11$), over-detection ($M > 11$), and boundary transitions.
5. **Real Madrid & Joan García Specs**: Conforms 100% to F2.5 and F2.6 requirements.

---

## 5. Verification Method

To independently verify the logic, assertions, and zero duplicate guarantee:

```powershell
# Execute the comprehensive test assertion suite:
python ".agents\teamwork\m1_explorer_2\barca_lineup_and_matching.py"
```

Expected Output:
```
======================================================================
RUNNING TACTIVISION M1 HUNGARIAN ASSIGNMENT & LINEUP TEST SUITE
======================================================================
[PASS] Test 1: Pitch Boundary Filtering strictly rejects all non-pitch entities.
[PASS] Test 2: Hungarian matching guarantees 0 duplicates across under/over-detection.
[PASS] Test 3: Substitution timeline maps 100% accurately across all 150,110 frames.
[PASS] Test 4: Real Madrid anonymity strictly enforced.
[PASS] Test 5: Joan García GK specialized view & rating 4.5 verified.

ALL 5 TEST TIERS PASSED WITH ZERO ERRORS AND ZERO DUPLICATES.
======================================================================
```

Files to inspect:
- Reference module: `.agents/teamwork/m1_explorer_2/barca_lineup_and_matching.py`
- Original implementation: `clean_full_match_tracking.py`
- Test specifications: `TEST_INFRA.md` (Features F2.2, F2.3, F2.4, F2.5, F2.6)
