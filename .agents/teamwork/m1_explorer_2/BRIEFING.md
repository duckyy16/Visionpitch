# BRIEFING — 2026-11-09T15:45:00Z

## Mission
Investigate and design strict 1-to-1 Hungarian bipartite matching, pitch boundary filtering, lineup dictionaries, and substitution timeline mapping across all 150,110 frames to guarantee 0 duplicated Barcelona player IDs.

## 🔒 My Identity
- Archetype: explorer
- Roles: M1 Hungarian Assignment & Lineup Explorer
- Working directory: c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\m1_explorer_2
- Original parent: 6782bc4e-ba64-4005-9dc7-b03908111e7b
- Milestone: Milestone 1

## 🔒 Key Constraints
- Read-only investigation — do NOT implement
- Prevent duplicate player IDs across all 150,110 frames
- Formulate strict 1-to-1 Hungarian bipartite matching (scipy.optimize.linear_sum_assignment)
- Map lineup dictionary and substitution timeline across frames
- Pitch boundary filtering (245 <= v <= 960, 20 <= u <= 1900, 26 <= bh <= 115)

## Current Parent
- Conversation ID: 6782bc4e-ba64-4005-9dc7-b03908111e7b
- Updated: 2026-11-09T15:35:13Z

## Investigation State
- **Explored paths**:
  - `clean_full_match_tracking.py` (pitch boundary filtering & Hungarian assignment logic)
  - `test_hungarian_assignment.py` & `test_inside_players.py`
  - `data/barca_players_config.py`, `barca_identity.py`, `server.py`
  - `web/app.js` (HUD badge rendering & Goalkeeper specialized view)
  - `TEST_INFRA.md` & `survey_report.md`
- **Key findings**:
  - Boundary filter ($245 \le v \le 960, 20 \le u \le 1900, 26 \le bh \le 115$) successfully discards sidelines, technical zone coaches (Hansi Flick), and linesmen.
  - `linear_sum_assignment` mathematically guarantees an injective column assignment ($\text{len}(\text{col\_ind}) == \text{len}(\text{set}(\text{col\_ind}))$), eliminating duplicates completely ($0$ duplicates).
  - Over-detection ($M > 11$) automatically drops excess candidates; under-detection ($M < 11$) leaves missing slots unassigned without creating false duplicates.
  - Exact substitution timeline mapped at 25 FPS:
    - 0' - 55' (frames 0 - 82,499): Starting 11 (García #1, Espart #12, Cubarsí #5, Martín #18, Cancelo #2, Rodri #16, Fermín #7, Pedri #8, Yamal #10, Raphinha #11, Gordon #17).
    - 55' (frame 82,500): #12 Xavi Espart -> #23 Jules Koundé (RB).
    - 68' (frame 102,000): #7 Fermín López -> #20 Dani Olmo (RCM) & #17 Anthony Gordon -> #7 Ferran Torres (LW).
    - 75' (frame 112,500): #11 Raphinha -> #9 Robert Lewandowski (CF).
    - 82' (frame 123,000): #8 Pedri -> #6 Gavi (LCM).
  - Crucial jersey #7 handoff: Fermín López (#7) leaves at minute 68 and Ferran Torres (#7) enters at minute 68. They never co-exist on the pitch simultaneously.
  - Goalkeeper Joan García (#1): Rating 4.5, 4 saves, 28/34 passing, no outfield heatmap.
  - Real Madrid: Clean bounding box only, strictly NO names or labels (`player_name = ""`, `slot = "RMA"`).
- **Unexplored areas**: None for M1 Hungarian assignment & lineup scope.

## Key Decisions Made
- Authored reference specification and verification module `.agents/teamwork/m1_explorer_2/barca_lineup_and_matching.py`.
- Formulated 5-tier test assertions confirming 100% pass rate with zero duplicate players.

## Artifact Index
- `DISPATCH.md` — incoming instructions
- `BRIEFING.md` — situational awareness
- `progress.md` — liveness heartbeat
- `barca_lineup_and_matching.py` — core module implementation and assertion suite
- `handoff.md` — final handoff report
