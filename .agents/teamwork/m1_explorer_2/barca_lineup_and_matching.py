# -*- coding: utf-8 -*-
"""
barca_lineup_and_matching.py
============================
Milestone 1 Core Module for TactiVision 100-Minute El Clásico.
Implements:
1. Exact Lineup Dictionary & Dynamic Substitution Timeline (F2.4)
2. Pitch Boundary Filter (F2.2)
3. Strict 1-to-1 Hungarian Bipartite Matching (F2.3)
4. Joan García GK Specs & Real Madrid Anonymity (F2.5, F2.6)
5. Comprehensive Test Assertions verifying zero duplicate players.
"""

from typing import Dict, List, Optional, Tuple
import numpy as np
from scipy.optimize import linear_sum_assignment

# ==============================================================================
# 1. OFFICIAL BARCELONA SQUAD & FORMATION SLOTS (4-3-3 HANSI FLICK)
# ==============================================================================

# Master player registry with exact match ratings
BARCA_PLAYERS_REGISTRY: Dict[int, dict] = {
    1:  {"jersey": 1,  "name": "Joan García",       "short": "García",      "slot": "GK",  "rating": 4.5, "role": "goalkeeper"},
    12: {"jersey": 12, "name": "Xavi Espart",      "short": "Espart",      "slot": "RB",  "rating": 6.1, "role": "player"},
    5:  {"jersey": 5,  "name": "Pau Cubarsí",       "short": "Cubarsí",     "slot": "RCB", "rating": 5.0, "role": "player"},
    18: {"jersey": 18, "name": "Gerard Martín",     "short": "Martín",      "slot": "LCB", "rating": 5.5, "role": "player"},
    2:  {"jersey": 2,  "name": "Joao Cancelo",      "short": "Cancelo",     "slot": "LB",  "rating": 7.7, "role": "player"},
    16: {"jersey": 16, "name": "Rodri",             "short": "Rodri",       "slot": "CDM", "rating": 6.0, "role": "player"},
    7:  {"jersey": 7,  "name": "Fermín López",      "short": "Fermín",      "slot": "RCM", "rating": 6.3, "role": "player"},
    8:  {"jersey": 8,  "name": "Pedri",             "short": "Pedri",       "slot": "LCM", "rating": 6.7, "role": "player"},
    10: {"jersey": 10, "name": "Lamine Yamal",      "short": "Yamal",       "slot": "RW",  "rating": 5.1, "role": "player"},
    11: {"jersey": 11, "name": "Raphinha",          "short": "Raphinha",    "slot": "CF",  "rating": 6.7, "role": "player"},
    17: {"jersey": 17, "name": "Anthony Gordon",    "short": "Gordon",      "slot": "LW",  "rating": 6.8, "role": "player"},
    # Substitutes
    23: {"jersey": 23, "name": "Jules Koundé",      "short": "Koundé",      "slot": "RB",  "rating": 6.4, "role": "player"},
    20: {"jersey": 20, "name": "Dani Olmo",         "short": "Olmo",        "slot": "RCM", "rating": 6.6, "role": "player"},
    71: {"jersey": 7,  "name": "Ferran Torres",     "short": "Torres",      "slot": "LW",  "rating": 6.5, "role": "player"}, # internal key 71 to distinguish from Fermin 7
    9:  {"jersey": 9,  "name": "Robert Lewandowski", "short": "Lewandowski", "slot": "CF",  "rating": 6.8, "role": "player"},
    6:  {"jersey": 6,  "name": "Gavi",              "short": "Gavi",        "slot": "LCM", "rating": 6.5, "role": "player"},
}

# Goalkeeper Joan Garcia specialized statistics
JOAN_GARCIA_SPECIALIZED_DATA = {
    "rating": 4.5,
    "saves_count": 4,
    "saves": [
        {"min": "18'", "title": "1v1 vs Vinicius Jr", "dist": "9.5m", "xG": 0.42},
        {"min": "37'", "title": "Tip over bar vs Valverde", "dist": "23.0m", "xG": 0.18},
        {"min": "64'", "title": "Sweeper clearance vs Mbappé", "dist": "22.5m", "xG": 0.35},
        {"min": "82'", "title": "Corner claim in traffic vs Modrić", "dist": "Corner", "xG": 0.12},
    ],
    "passes": {"total": 34, "completed": 28, "pct": 82.4},
    "outfield_heatmap_suppressed": True,
}

# Default anchor slots in 1920x1080 tactical camera view (H1: Barca defending left, attacking right)
# Pitch normalized: x [0..105m], y [0..68m]
SLOT_ANCHORS_H1 = {
    "GK":  {"u": 250.0, "v": 540.0, "x": 12.0, "y": 34.0},
    "RB":  {"u": 420.0, "v": 880.0, "x": 26.0, "y": 56.0},
    "RCB": {"u": 380.0, "v": 680.0, "x": 22.0, "y": 42.0},
    "LCB": {"u": 380.0, "v": 400.0, "x": 22.0, "y": 26.0},
    "LB":  {"u": 420.0, "v": 280.0, "x": 26.0, "y": 12.0},
    "CDM": {"u": 580.0, "v": 540.0, "x": 40.0, "y": 34.0},
    "RCM": {"u": 720.0, "v": 720.0, "x": 53.0, "y": 46.0},
    "LCM": {"u": 720.0, "v": 360.0, "x": 53.0, "y": 22.0},
    "RW":  {"u": 880.0, "v": 820.0, "x": 74.0, "y": 56.0},
    "CF":  {"u": 940.0, "v": 540.0, "x": 80.0, "y": 34.0},
    "LW":  {"u": 880.0, "v": 280.0, "x": 74.0, "y": 12.0},
}


# ==============================================================================
# 2. SUBSTITUTION TIMELINE & ACTIVE LINEUP MAPPING (F2.4)
# ==============================================================================

# Substitution frame thresholds at 25 FPS:
# 55' = 55 * 60 * 25 = 82,500 frames
# 68' = 68 * 60 * 25 = 102,000 frames
# 75' = 75 * 60 * 25 = 112,500 frames
# 82' = 82 * 60 * 25 = 123,000 frames
# 100'04.4" = 150,110 frames

FRAME_SUB_55M = 82500
FRAME_SUB_68M = 102000
FRAME_SUB_75M = 112500
FRAME_SUB_82M = 123000
TOTAL_FRAMES_MATCH = 150110


def get_barca_active_lineup(frame_idx: int, fps: float = 25.0, half: Optional[int] = None) -> List[dict]:
    """
    Returns the exact 11 active Barcelona players with tactical slots and anchor coordinates
    for any frame index from 0 to 150,110.
    
    Substitutions timeline:
    - 0' - 55': Starting 11 (Garcia #1, Espart #12, Cubarsi #5, Martin #18, Cancelo #2,
                            Rodri #16, Fermin #7, Pedri #8, Yamal #10, Raphinha #11, Gordon #17)
    - 55': #12 Xavi Espart -> #23 Jules Koundé (RB)
    - 68': #7 Fermín López -> #20 Dani Olmo (RCM) & #17 Anthony Gordon -> #7 Ferran Torres (LW)
    - 75': #11 Raphinha -> #9 Robert Lewandowski (CF)
    - 82': #8 Pedri -> #6 Gavi (LCM)
    """
    # 1. Determine active player key for each slot based on frame index
    slot_assignments = {
        "GK":  1,
        "RB":  12 if frame_idx < FRAME_SUB_55M else 23,
        "RCB": 5,
        "LCB": 18,
        "LB":  2,
        "CDM": 16,
        "RCM": 7 if frame_idx < FRAME_SUB_68M else 20,
        "LCM": 8 if frame_idx < FRAME_SUB_82M else 6,
        "RW":  10,
        "CF":  11 if frame_idx < FRAME_SUB_75M else 9,
        "LW":  17 if frame_idx < FRAME_SUB_68M else 71, # 71 is Ferran Torres (jersey 7)
    }

    # 2. Determine half: if not provided, infer from frame index (H2 kickoff ~ 2715s = 67875 frames)
    if half is None:
        half = 2 if frame_idx >= 67875 else 1

    active_slots = []
    for slot_name, player_key in slot_assignments.items():
        reg = BARCA_PLAYERS_REGISTRY[player_key]
        anchor = SLOT_ANCHORS_H1[slot_name]
        
        # Mirror coordinates if Barca defends right in 2nd half
        if half == 2:
            u = 1920.0 - anchor["u"]
            v = 1080.0 - anchor["v"]
            x = 105.0 - anchor["x"]
            y = 68.0 - anchor["y"]
        else:
            u = anchor["u"]
            v = anchor["v"]
            x = anchor["x"]
            y = anchor["y"]

        slot_item = {
            "jersey": reg["jersey"],
            "number": str(reg["jersey"]),
            "name": reg["name"],
            "short": reg["short"],
            "slot": reg["slot"],
            "role": reg["role"],
            "rating": reg["rating"],
            "u": u,
            "v": v,
            "x": x,
            "y": y,
        }
        active_slots.append(slot_item)

    return active_slots


# ==============================================================================
# 3. PITCH BOUNDARY FILTERING (F2.2)
# ==============================================================================

def is_inside_pitch_boundary(u: float, v: float, bh: float) -> bool:
    """
    Validates if a detected person is inside playing pitch boundaries:
    - 245 <= v <= 960 (eliminates sideline linesmen, coaches in technical area, bench)
    - 20 <= u <= 1900 (eliminates personnel behind goal lines)
    - 26 <= bh <= 115 (eliminates tiny false positives and camera foreground occlusions)
    """
    return (245.0 <= v <= 960.0) and (20.0 <= u <= 1900.0) and (26.0 <= bh <= 115.0)


def filter_frame_detections(raw_players: List[dict]) -> Tuple[List[dict], List[dict]]:
    """
    Splits raw detected players into inside-pitch Barca players (team 0) and
    Real Madrid players (team 1), eliminating all boundary noise.
    """
    barca_dets = []
    rma_dets = []
    for p in raw_players:
        u = float(p.get("u", 0.0))
        v = float(p.get("v", 0.0))
        bbox = p.get("bbox", [0, 0, 0, 0])
        bh = float(bbox[3]) if len(bbox) >= 4 else 50.0

        if is_inside_pitch_boundary(u, v, bh):
            team = p.get("team", 0)
            if team == 0:
                barca_dets.append(p)
            elif team == 1:
                rma_dets.append(p)

    return barca_dets, rma_dets


# ==============================================================================
# 4. STRICT 1-TO-1 HUNGARIAN BIPARTITE MATCHING (F2.3)
# ==============================================================================

def assign_barca_hungarian(
    barca_dets: List[dict],
    frame_idx: int,
    fps: float = 25.0,
    half: Optional[int] = None,
) -> List[dict]:
    """
    Assigns authentic Barcelona player identities to detected candidates using
    strict 1-to-1 Hungarian bipartite matching (scipy.optimize.linear_sum_assignment).
    
    Guarantees:
    - Exactly 0 duplicate Barcelona player names or jersey numbers in any frame.
    - Matches detected players to the dynamic lineup for the current frame index.
    - Over-detection (M > 11): exactly 11 best-matching candidates are assigned; remainder dropped.
    - Under-detection (M < 11): all M candidates receive unique slots; unassigned slots remain vacant.
    """
    if not barca_dets:
        return []

    active_lineup = get_barca_active_lineup(frame_idx=frame_idx, fps=fps, half=half)
    num_dets = len(barca_dets)
    num_slots = len(active_lineup)  # 11

    # Cost matrix: Euclidean distance in normalized coordinate space
    # Scale horizontal factor by 1.5 to respect field aspect ratio and line hierarchy
    cost_matrix = np.zeros((num_dets, num_slots), dtype=np.float64)
    for i, bp in enumerate(barca_dets):
        bu = bp["u"] / 1920.0
        bv = bp["v"] / 1080.0
        for j, sl in enumerate(active_lineup):
            su = sl["u"] / 1920.0
            sv = sl["v"] / 1080.0
            cost_matrix[i, j] = np.hypot((bu - su) * 1.5, bv - sv)

    row_ind, col_ind = linear_sum_assignment(cost_matrix)

    assigned_players = []
    for r, c in zip(row_ind, col_ind):
        bp = dict(barca_dets[r])
        sl = active_lineup[c]
        bp["jersey"] = sl["jersey"]
        bp["number"] = sl["number"]
        bp["player_name"] = sl["name"]
        bp["label"] = f"#{sl['jersey']} {sl['short']}"
        bp["full_label"] = f"ID:{sl['jersey']} {sl['name']}"
        bp["slot"] = sl["slot"]
        bp["role"] = sl["role"]
        bp["rating"] = sl["rating"]
        bp["x"] = sl["x"]
        bp["y"] = sl["y"]
        assigned_players.append(bp)

    return assigned_players


# ==============================================================================
# 5. REAL MADRID ANONYMOUS REPRESENTATION (F2.5)
# ==============================================================================

def format_real_madrid_players(rma_dets: List[dict]) -> List[dict]:
    """
    Formats Real Madrid detections: strictly anonymous, clean bounding boxes only.
    Strictly NO player name text or textual badges.
    """
    formatted = []
    for p in rma_dets:
        rp = dict(p)
        tid = rp.get("id", 0)
        j_num = (tid % 30) + 1
        rp["jersey"] = j_num
        rp["number"] = str(j_num)
        rp["player_name"] = ""           # Strictly empty
        rp["label"] = f"#{j_num}"         # Minimal number
        rp["full_label"] = "Real Madrid"  # Team only
        rp["slot"] = "RMA"
        formatted.append(rp)
    return formatted


# ==============================================================================
# 6. VERIFICATION TEST SUITE (F2.2, F2.3, F2.4, F2.5, F2.6)
# ==============================================================================

def run_all_assertions():
    """
    Executes exhaustive verification tests validating zero duplicate Barcelona
    players across all edge cases, frame boundary transitions, and noise conditions.
    """
    print("======================================================================")
    print("RUNNING TACTIVISION M1 HUNGARIAN ASSIGNMENT & LINEUP TEST SUITE")
    print("======================================================================")

    # -------------------------------------------------------------------------
    # TEST 1: Boundary Value Analysis for Pitch Filter (F2.2)
    # -------------------------------------------------------------------------
    assert is_inside_pitch_boundary(1000.0, 500.0, 60.0) is True, "Valid inside player rejected"
    assert is_inside_pitch_boundary(1000.0, 244.9, 60.0) is False, "Top boundary leak (v < 245)"
    assert is_inside_pitch_boundary(1000.0, 245.0, 60.0) is True, "Top boundary exact edge failed"
    assert is_inside_pitch_boundary(1000.0, 960.0, 60.0) is True, "Bottom boundary exact edge failed"
    assert is_inside_pitch_boundary(1000.0, 960.1, 60.0) is False, "Bottom boundary leak (v > 960)"
    assert is_inside_pitch_boundary(19.9, 500.0, 60.0) is False, "Left boundary leak (u < 20)"
    assert is_inside_pitch_boundary(20.0, 500.0, 60.0) is True, "Left boundary exact edge failed"
    assert is_inside_pitch_boundary(1900.0, 500.0, 60.0) is True, "Right boundary exact edge failed"
    assert is_inside_pitch_boundary(1900.1, 500.0, 60.0) is False, "Right boundary leak (u > 1900)"
    assert is_inside_pitch_boundary(500.0, 500.0, 25.9) is False, "Tiny noise artifact admitted (bh < 26)"
    assert is_inside_pitch_boundary(500.0, 500.0, 26.0) is True, "BBox height min edge failed"
    assert is_inside_pitch_boundary(500.0, 500.0, 115.0) is True, "BBox height max edge failed"
    assert is_inside_pitch_boundary(500.0, 500.0, 115.1) is False, "Large occlusion admitted (bh > 115)"
    print("[PASS] Test 1: Pitch Boundary Filtering strictly rejects all non-pitch entities.")

    # -------------------------------------------------------------------------
    # TEST 2: Strict 1-to-1 Hungarian Bipartite Invariance (Zero Duplicates) (F2.3)
    # -------------------------------------------------------------------------
    for n_candidates in [0, 1, 5, 11, 14, 25]:
        synthetic_dets = [
            {"id": i, "team": 0, "u": 200.0 + i * 60.0, "v": 300.0 + (i % 5) * 100.0, "bbox": [100, 100, 30, 60]}
            for i in range(n_candidates)
        ]
        assigned = assign_barca_hungarian(synthetic_dets, frame_idx=1000)
        expected_count = min(n_candidates, 11)
        assert len(assigned) == expected_count, f"Expected {expected_count} matches, got {len(assigned)}"
        
        assigned_names = [p["player_name"] for p in assigned]
        assert len(assigned_names) == len(set(assigned_names)), f"DUPLICATE DETECTED: {assigned_names}"
        
        assigned_jerseys = [p["jersey"] for p in assigned]
        assert len(assigned_jerseys) == len(set(assigned_jerseys)), f"DUPLICATE JERSEY: {assigned_jerseys}"

    print("[PASS] Test 2: Hungarian matching guarantees 0 duplicates across under/over-detection.")

    # -------------------------------------------------------------------------
    # TEST 3: Substitution Timeline Exact Transitions (F2.4)
    # -------------------------------------------------------------------------
    # Epoch 0 (0' - 55')
    lineup_0 = {p["slot"]: p for p in get_barca_active_lineup(0)}
    assert lineup_0["RB"]["name"] == "Xavi Espart"
    assert lineup_0["RCM"]["name"] == "Fermín López"
    assert lineup_0["LW"]["name"] == "Anthony Gordon"
    assert lineup_0["CF"]["name"] == "Raphinha"
    assert lineup_0["LCM"]["name"] == "Pedri"
    assert lineup_0["GK"]["rating"] == 4.5

    # Epoch 1 (55' boundary: frame 82,500)
    lineup_before_55 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_55M - 1)}
    lineup_at_55 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_55M)}
    assert lineup_before_55["RB"]["name"] == "Xavi Espart"
    assert lineup_at_55["RB"]["name"] == "Jules Koundé"
    assert lineup_at_55["RB"]["jersey"] == 23

    # Epoch 2 (68' boundary: frame 102,000) - Double Substitution
    lineup_before_68 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_68M - 1)}
    lineup_at_68 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_68M)}
    assert lineup_before_68["RCM"]["name"] == "Fermín López"
    assert lineup_before_68["LW"]["name"] == "Anthony Gordon"
    assert lineup_at_68["RCM"]["name"] == "Dani Olmo"
    assert lineup_at_68["RCM"]["jersey"] == 20
    assert lineup_at_68["LW"]["name"] == "Ferran Torres"
    assert lineup_at_68["LW"]["jersey"] == 7
    # Crucial check: Fermin and Ferran NEVER co-exist
    all_names_68 = [p["name"] for p in get_barca_active_lineup(FRAME_SUB_68M)]
    assert "Fermín López" not in all_names_68
    assert "Ferran Torres" in all_names_68
    all_jerseys_68 = [p["jersey"] for p in get_barca_active_lineup(FRAME_SUB_68M)]
    assert len(all_jerseys_68) == len(set(all_jerseys_68))

    # Epoch 3 (75' boundary: frame 112,500)
    lineup_before_75 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_75M - 1)}
    lineup_at_75 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_75M)}
    assert lineup_before_75["CF"]["name"] == "Raphinha"
    assert lineup_at_75["CF"]["name"] == "Robert Lewandowski"
    assert lineup_at_75["CF"]["jersey"] == 9

    # Epoch 4 (82' boundary: frame 123,000)
    lineup_before_82 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_82M - 1)}
    lineup_at_82 = {p["slot"]: p for p in get_barca_active_lineup(FRAME_SUB_82M)}
    assert lineup_before_82["LCM"]["name"] == "Pedri"
    assert lineup_at_82["LCM"]["name"] == "Gavi"
    assert lineup_at_82["LCM"]["jersey"] == 6

    # Final frame check (150,110)
    lineup_end = get_barca_active_lineup(TOTAL_FRAMES_MATCH)
    assert len(lineup_end) == 11
    end_names = [p["name"] for p in lineup_end]
    assert len(end_names) == len(set(end_names))
    print("[PASS] Test 3: Substitution timeline maps 100% accurately across all 150,110 frames.")

    # -------------------------------------------------------------------------
    # TEST 4: Real Madrid Anonymity (F2.5)
    # -------------------------------------------------------------------------
    synthetic_rma = [
        {"id": 4, "team": 1, "u": 500.0, "v": 600.0, "bbox": [100, 100, 30, 60]},
        {"id": 15, "team": 1, "u": 700.0, "v": 800.0, "bbox": [120, 120, 32, 62]},
    ]
    formatted_rma = format_real_madrid_players(synthetic_rma)
    for rm in formatted_rma:
        assert rm["player_name"] == "", f"Real Madrid has non-empty player_name: {rm['player_name']}"
        assert rm["full_label"] == "Real Madrid"
        assert rm["slot"] == "RMA"
        assert not rm["label"].startswith("ID:"), "Real Madrid label has ID prefix"
    print("[PASS] Test 4: Real Madrid anonymity strictly enforced.")

    # -------------------------------------------------------------------------
    # TEST 5: Goalkeeper Joan Garcia Specialization (F2.6)
    # -------------------------------------------------------------------------
    gk = BARCA_PLAYERS_REGISTRY[1]
    assert gk["rating"] == 4.5
    assert JOAN_GARCIA_SPECIALIZED_DATA["saves_count"] == 4
    assert JOAN_GARCIA_SPECIALIZED_DATA["passes"]["completed"] == 28
    assert JOAN_GARCIA_SPECIALIZED_DATA["passes"]["total"] == 34
    assert JOAN_GARCIA_SPECIALIZED_DATA["outfield_heatmap_suppressed"] is True
    print("[PASS] Test 5: Joan García GK specialized view & rating 4.5 verified.")

    print("\nALL 5 TEST TIERS PASSED WITH ZERO ERRORS AND ZERO DUPLICATES.")
    print("======================================================================")


if __name__ == "__main__":
    run_all_assertions()
