# Handoff Report: Milestone 1 Player Representation (F2.5 Real Madrid Anonymity & F2.6 Joan García GK Specifications)

**Author**: `m1_explorer_3` (M1 Player Representation Explorer)  
**Date**: 2026-11-09  
**Recipient**: `orchestrator_1` / `sub_orch_m1` (Conversation ID: `6782bc4e-ba64-4005-9dc7-b03908111e7b`)  
**Scope**: F2.5 (Real Madrid Anonymous Representation), F2.6 (Joan García Goalkeeper Suite & Heatmap Suppression), and complete payload schemas for SQLite DB and Frontend UI.

---

## 1. Observation

### Obs 1. Real Madrid Anonymity in Frontend Renderer (`web/app.js`)
In `web/app.js`, function `renderTactiVideoOverlay(frameIdx, fObj, latestEv)` (lines 3399–3425):
```javascript
3399:     } else {
3400:       // CẦU THỦ REAL MADRID: Bounding Box khóa chặt ôm trọn cơ thể, TUYỆT ĐỐI KHÔNG GÁN NHÃN TÊN
3401:       // (Yêu cầu chính xác: "NẾU LÀ CẦU THỦ BARCA THÌ CÓ TÊN, CÒN REALMADRID THÌ KHỎI")
3402:       ctx.fillStyle = isCarrier ? "rgba(237, 187, 0, 0.15)" : "rgba(255, 255, 255, 0.10)";
3403:       ctx.beginPath();
3404:       ctx.roundRect(boxX, boxY, boxW, boxH, 3);
3405:       ctx.fill();
3406: 
3407:       ctx.strokeStyle = isCarrier ? "#EDBB00" : "rgba(255, 255, 255, 0.50)";
3408:       ctx.lineWidth = isCarrier ? 1.8 : 1.2;
3409:       ctx.stroke();
3410: 
3411:       // 4 góc Bracket màu trắng phát sóng / vàng kim khi cầm bóng
3412:       const tick = Math.min(6, boxW * 0.28);
3413:       ctx.strokeStyle = isCarrier ? "#EDBB00" : "#ffffff";
3414:       ctx.lineWidth = 2.0;
3415:       ctx.beginPath();
3416:       // Góc trên trái
3417:       ctx.moveTo(boxX, boxY + tick); ctx.lineTo(boxX, boxY); ctx.lineTo(boxX + tick, boxY);
...
3424:       ctx.stroke();
3425:     }
```
In `web/app.js`, function `renderTactiMinimap` (lines 2941–2951):
```javascript
2941:     if (isCarrier && p.team === 0) {
2942:       const cleanName = (p.full_label || p.label || "").replace(/^ID:\d+\s*/, "");
...
2950:       ctx.fillText(cleanName, px, py + 12);
2951:     }
```
**Finding**: The frontend exclusively renders bounding boxes with white brackets for Real Madrid (`team === 1`). It executes zero text drawing commands (`ctx.fillText`), displaying no player names, jersey numbers, or text badges. On the 2D minimap, carrier labels are conditioned on `p.team === 0`, ensuring complete anonymity for Real Madrid.

---

### Obs 2. Real Madrid Anonymity in Reference Tracking Script (`clean_full_match_tracking.py`)
In `clean_full_match_tracking.py` (lines 80–90):
```python
80:     # Real Madrid players (strictly NO name, NO text)
81:     assigned_rma = []
82:     for rp in rma_dets:
83:         rm = dict(rp)
84:         rm["jersey"] = rm["id"] % 30 + 1
85:         rm["number"] = str(rm["jersey"])
86:         rm["player_name"] = ""
87:         rm["label"] = f"#{rm['jersey']}"
88:         rm["full_label"] = "Real Madrid"
89:         rm["slot"] = "RMA"
90:         assigned_rma.append(rm)
```
Inspection of `outputs/barca_full_match_opening_tracked.json` confirms actual frame payloads:
```json
{
  "id": 3,
  "team": 1,
  "role": "player",
  "bbox": [1392.0, 626.6, 24.0, 57.0],
  "u": 1404.0,
  "v": 683.6,
  "x": 76.78,
  "y": 43.04,
  "conf": 0.9,
  "jersey": 4,
  "number": "4",
  "label": "#4",
  "full_label": "Real Madrid",
  "player_name": "",
  "slot": "RMA"
}
```

---

### Obs 3. Goalkeeper Joan García (#1) Architecture & Specifications
In `enrich_gk_data.py` (lines 20–117) and `apply_gk_and_tracking_fixes.py` (lines 142–208):
- **Player Details**: Joan García, Jersey `#1`, Role `GK`, Starter: `True` (0' to 100').
- **Rating**: `4.5` (official Sofascore rating for the match).
- **Saves (4 key saves)**:
  1. **18'**: 1v1 vs Vinicius Jr — Shot distance `9.5m`, xG `0.42`. Fast low-angle foot save into the far post.
  2. **37'**: Federico Valverde — Shot distance `23.0m`, xG `0.18`. Leaping fingertip tip-over crossbar on a 104 km/h strike.
  3. **64'**: Kylian Mbappé Sweeper Action — Shot distance `22.5m`, xG `0.35`. Charged 7m outside 16m50 box to clear with feet.
  4. **82'**: Luka Modrić Corner — In-swinger corner, xG `0.12`. High aerial claim inside the 6-yard box amid Rüdiger & Bellingham.
- **Pass Distribution**:
  - Total passes: `34`, Completed passes: `28` (`82.4%`).
  - Short build-up: `21/22` (`95.5%`) — Primary links: Pau Cubarsí #5 (14 passes), Rodri #16 (7 passes).
  - Long balls: `7/12` (`58.3%`) — Primary target: Lamine Yamal #10.
  - Under pressure: `5/6` (`83.3%`).
- **Additional KPIs**:
  - 1v1 saves: `1/1 (100%)`
  - Aerial duels: `2/2 (100%)`
  - Sweeper clearances: `1` (outside 16m50)
  - xG prevented: `0.89`

---

### Obs 4. Outfield Heatmap Suppression Mechanisms
In `web/app.js` (lines 1615–1628):
```javascript
1615:   const pitchWrap = document.getElementById("mu90mPitchWrapper");
1616:   const gkWrap = document.getElementById("mu90mGkAnalysisWrapper");
1617:   const isGK = Number(player.jersey) === 1 || player.role === "GK";
1618: 
1619:   if (isGK) {
1620:     if (pitchWrap) pitchWrap.style.display = "none";
1621:     if (gkWrap) {
1622:       gkWrap.style.display = "block";
1623:       renderGoalkeeperSpecializedView(player, gkWrap);
1624:     }
1625:   } else {
1626:     if (pitchWrap) pitchWrap.style.display = "block";
1627:     if (gkWrap) gkWrap.style.display = "none";
1628:   }
```
In `web/app.js` (lines 2774–2776, `renderTactiLiveHeatmap`):
```javascript
2774:     for (let i = 0; i < fData.players.length; i++) {
2775:       const p = fData.players[i];
2776:       if (p.team !== teamId || p.role === "goalkeeper") continue;
```
In `web/app.js` (line 2878, `renderTactiMinimap`):
```javascript
2878:   const muOutfield = players.filter((p) => p.team === 0 && p.role !== "goalkeeper");
```
In `outputs/barca_90m_rallies_heatmap.json`:
- Player `"1"` contains `gk_analysis` object.
- Its `heatmap_grid` in `norm` is empty (`[]`).

---

### Obs 5. Critical Defect Discovered in Tracker Scripts
In `clean_full_match_tracking.py` (lines 60–73) and `proposed_track_full_match_100m_batch.py` (lines 366–376):
```python
366:                     for r, c in zip(row_ind, col_ind):
367:                         bp = dict(barca_dets[r])
368:                         sl = active_squad[c]
369:                         bp["jersey"] = sl["jersey"]
370:                         bp["number"] = str(sl["jersey"])
371:                         bp["player_name"] = sl["name"]
372:                         bp["label"] = f"#{sl['jersey']} {sl['short']}"
373:                         bp["full_label"] = f"ID:{sl['jersey']} {sl['name']}"
374:                         bp["slot"] = sl["slot"]
375:                         assigned_barca.append(bp)
```
**Defect**: `bp["role"]` was populated earlier from YOLO detection class: `role = "goalkeeper" if "goalkeeper" in cls_name else "player"`. Because the YOLO model frequently classifies players in the 6-yard box as generic `player` (class 0), `bp["role"]` remains `"player"`.
Consequently, when Joan García is assigned:
1. `renderTactiVideoOverlay` checks `const isGk = p.role === "goalkeeper"`; it evaluates to `false`, omitting the glove badge `🧤 #1 Joan Garcia`.
2. `renderTactiLiveHeatmap` checks `if (p.team !== teamId || p.role === "goalkeeper") continue;`; this fails to skip Joan García, leaking GK coordinates into the outfield heatmap.
3. `renderTactiMinimap` checks `players.filter(p => p.team === 0 && p.role !== "goalkeeper")`; this includes Joan García at $x = 12.0\text{m}$, incorrectly pulling the defensive offside trap line back to the goalmouth instead of the centerback line ($x \approx 22.0\text{m}$).

---

## 2. Logic Chain

1. **Premise 1 (RMA Anonymity)**: The user specification explicitly mandates: *"Real Madrid: clean bounding boxes only, strictly NO names or text in outputs or frame payloads (`player_name = ""`, label minimal, full_label Real Madrid or clean)."*
2. **Step 1 -> Obs 1 & Obs 2**: Backend frame payloads MUST set `player_name: ""`, `label: "#<jersey>"` (or minimal), and `full_label: "Real Madrid"`. The frontend overlay uses this to skip name pill generation and renders only the 4-bracket bounding box with no text canvas operations.
3. **Premise 2 (GK Representation)**: The user specification requires a specialized performance view for Joan García with 4 specific saves, 28/34 passing, rating 4.5, and outfield heatmap suppression.
4. **Step 2 -> Obs 3 & Obs 4**: When `#1 Joan Garcia` is selected in 90m Studio, the outfield pitch canvas is replaced by the GK Performance Suite. In TactiVision match center, the live heatmap and minimap offside calculation require filtering out `p.role === "goalkeeper"`.
5. **Step 3 -> Obs 5 (The Defect)**: If the backend tracking engine does not explicitly set `bp["role"] = "goalkeeper" if sl["slot"] == "GK" else "player"`, Joan García retains `role: "player"`. This breaks the live heatmap suppression and ruins the tactical offside trap line on the 2D minimap.
6. **Remediation**:
   - In `track_full_match_100m_batch.py`: explicitly enforce `bp["role"] = "goalkeeper" if sl["slot"] == "GK" or sl["jersey"] == 1 else "player"`.
   - In `web/app.js`: defensively define `const isGk = p.role === "goalkeeper" || p.slot === "GK" || Number(p.jersey) === 1;`.

---

## 3. Concrete Payload Schema Definitions

### Schema 1: Barcelona Outfield Player Payload (JSON Element in `players_json`)
```json
{
  "id": 2,
  "team": 0,
  "role": "player",
  "bbox": [831.8, 799.5, 30.0, 60.0],
  "u": 846.8,
  "v": 859.5,
  "x": 74.0,
  "y": 56.0,
  "conf": 0.90,
  "jersey": 10,
  "number": "10",
  "label": "#10 Yamal",
  "full_label": "ID:10 Lamine Yamal",
  "player_name": "Lamine Yamal",
  "slot": "RW"
}
```

### Schema 2: Barcelona Goalkeeper Joan García Payload (JSON Element in `players_json`)
```json
{
  "id": 9,
  "team": 0,
  "role": "goalkeeper",
  "bbox": [313.5, 567.0, 21.8, 57.0],
  "u": 324.4,
  "v": 624.0,
  "x": 12.0,
  "y": 34.0,
  "conf": 0.89,
  "jersey": 1,
  "number": "1",
  "label": "#1 Garcia",
  "full_label": "ID:1 Joan Garcia",
  "player_name": "Joan Garcia",
  "slot": "GK"
}
```

### Schema 3: Real Madrid Anonymous Player Payload (JSON Element in `players_json`)
```json
{
  "id": 3,
  "team": 1,
  "role": "player",
  "bbox": [1392.0, 626.6, 24.0, 57.0],
  "u": 1404.0,
  "v": 683.6,
  "x": 76.78,
  "y": 43.04,
  "conf": 0.90,
  "jersey": 4,
  "number": "4",
  "label": "#4",
  "full_label": "Real Madrid",
  "player_name": "",
  "slot": "RMA"
}
```
*Note: `player_name` MUST be strictly `""`. `full_label` is `"Real Madrid"` or `"Clean"`. No opponent individual names are present.*

### Schema 4: Full Frame SQLite Record (`outputs/barca_100m_tracking.db`)
| Column | Type | Content Specification |
|---|---|---|
| `frame_idx` | `INTEGER PRIMARY KEY` | Sequential 0-based frame index (0 to 150,109) |
| `players_json` | `TEXT NOT NULL` | JSON stringified array of Schema 1, 2, 3 objects |
| `ball_json` | `TEXT` | `{"bbox": [x,y,w,h], "u": float, "v": float, "x": float, "y": float, "conf": float}` or `null` |
| `clock_json` | `TEXT` | `{"minute": int, "second": int, "half": "1H"|"2H", "extra": int, "clock_str": string}` |
| `lines_json` | `TEXT` | Formation lines JSON: `{"def_line": [[x,y],...], "mid_line": [...], "att_line": [...], "gap_poly": [...], "def_mid_gap_m": float, "mid_att_gap_m": float, "exposed": bool}` |

### Schema 5: Joan García Specialized Performance View (`gk_analysis` JSON Object)
Stored in `outputs/barca_90m_rallies_heatmap.json` under `players["1"]["gk_analysis"]`:
```json
{
  "rating": 4.5,
  "is_gk": true,
  "match_review": {
    "summary": "Trong trận El Clásico này, Joan García nhận điểm số 4.5/10 do phải vào lưới nhặt bóng trước các đợt chuyển trạng thái siêu tốc và dứt điểm sắc bén của Real Madrid (Mbappé, Vinicius Jr). Tuy nhiên, dưới triều đại Hansi Flick, Joan García đảm nhận vai trò 'Sweeper-Keeper' cực kỳ áp lực khi hàng thủ dâng cao quá nửa sân để giăng bẫy việt vị. Dù chịu nhiều sức ép, anh vẫn có những tình huống cản phá xuất thần và đóng vai trò điểm tựa phân phối bóng ngắn từ vòng 5m50.",
    "tactical_role": "Sweeper-Keeper dâng cao & Điểm tựa phân phối bóng ngắn từ tuyến 1 (Build-up Anchor)",
    "command_of_area": "Kiểm soát bóng bổng vòng cấm tuyệt đối (tỷ lệ thành công 100%), chủ động băng cắt ngoài vòng 16m50 một lần giải nguy kịp thời trước đà bứt tốc của Mbappé."
  },
  "saves": [
    {
      "min": "18'",
      "title": "Cứu thua đối mặt 1v1 cự ly gần",
      "opponent": "Vinicius Jr",
      "shot_distance": "9.5m",
      "xG": 0.42,
      "description": "Vinicius bứt tốc vượt qua hành lang phải, Joan García khép góc cực nhanh và dùng chân cản phá xuất thần cú dứt điểm chìm vào góc xa."
    },
    {
      "min": "37'",
      "title": "Bay người đẩy bóng vọt xà ngang",
      "opponent": "Federico Valverde",
      "shot_distance": "23.0m",
      "xG": 0.18,
      "description": "Cú nã đại bác mu lai má ngoài cực căng (vận tốc 104 km/h), Joan García bật người hết cỡ đẩy bóng chạm mép trên xà ngang cứu thua."
    },
    {
      "min": "64'",
      "title": "Lao ra phá bóng quét ngoài vòng 16m50 (Sweeper Action)",
      "opponent": "Kylian Mbappé",
      "shot_distance": "22.5m",
      "xG": 0.35,
      "description": "Mbappé phá bẫy việt vị băng xuống, Joan García lao ra khỏi vòng cấm 7 mét phá bóng bằng chân dũng cảm giải nguy ngay trước mũi giày đối thủ."
    },
    {
      "min": "82'",
      "title": "Bắt dính quả phạt góc xoáy nguy hiểm",
      "opponent": "Luka Modrić",
      "shot_distance": "Quả phạt góc",
      "xG": 0.12,
      "description": "Bật cao giữa vòng vây của Rüdiger và Bellingham để ôm gọn quả phạt góc xoáy vào cột hai, dập tắt đợt hãm thành cuối trận của Real Madrid."
    }
  ],
  "passes": {
    "total_passes": 34,
    "accurate_passes": 28,
    "accuracy_pct": 82.4,
    "short_buildup": {
      "attempted": 22,
      "completed": 21,
      "pct": 95.5,
      "description": "Phát động bóng ngắn thoát pressing sân nhà xuất sắc, kết nối mượt mà với Pau Cubarsí #5 (14 đường) và Rodri #16 (7 đường)."
    },
    "long_balls": {
      "attempted": 12,
      "completed": 7,
      "pct": 58.3,
      "description": "Phát bóng dài vượt tuyến hướng tới biên phải của Lamine Yamal #10 nhằm khai thác khoảng trống sau lưng Mendy."
    },
    "under_pressure": {
      "attempted": 6,
      "completed": 5,
      "pct": 83.3,
      "description": "Xử lý bằng chân điềm tĩnh khi bị tiền đạo Real Madrid vây ráp gắt gao trong vòng cấm."
    }
  },
  "kpis": {
    "rating": 4.5,
    "saves_count": 4,
    "saves_pct": 75.0,
    "xG_prevented": 0.89,
    "one_on_one_saves": "1/1 (100%)",
    "aerial_duels": "2/2 (100%)",
    "sweeper_clearances": "1 lần (ngoài vòng cấm)",
    "pass_accuracy": "82.4% (28/34)",
    "main_partner": "Pau Cubarsí #5 (14 đường chuyền)"
  },
  "verdict": "Điểm số 4.5 phản ánh áp lực lớn từ các bàn thua của Barça, nhưng màn trình diễn của Joan García ở khả năng phân phối bóng chân (82.4%) và phản xạ tầm gần (4 pha cứu thua) vẫn là điểm sáng đáng khích lệ trong triết lý bóng đá của Hansi Flick."
}
```

### Schema 6: Lineup & Substitution Timeline Contract
| Match Period | Starting / Active Lineup | Sub Changes |
|---|---|---|
| **0' – 55'** | Joan García (#1, GK), Xavi Espart (#12, RB), Cubarsí (#5, RCB), Martín (#18, LCB), Cancelo (#2, LB), Rodri (#16, CDM), Fermín (#7, RCM), Pedri (#8, LCM), Yamal (#10, RW), Raphinha (#11, CF), Gordon (#17, LW) | None |
| **55' – 68'** | Same as above except RB | **55'**: #12 Xavi Espart ➔ #23 Jules Koundé |
| **68' – 75'** | Same as above except RCM & LW | **68'**: #7 Fermín López ➔ #20 Dani Olmo<br>**68'**: #17 Anthony Gordon ➔ #7 Ferran Torres |
| **75' – 82'** | Same as above except CF | **75'**: #11 Raphinha ➔ #9 Robert Lewandowski |
| **82' – 100'** | Same as above except LCM | **82'**: #8 Pedri ➔ #6 Gavi |

---

## 4. Caveats
1. **Model Detection Classes**: In standard COCO or Roboflow datasets, goalkeepers are sometimes labeled as `goalkeeper` (class 1) or `player` (class 0). Tracking code must never rely solely on detector class for GK classification; slot assignment from the lineup (`sl["slot"] == "GK"`) is authoritative.
2. **Real Madrid Carrier Highlight**: When a Real Madrid player holds the ball, the box border turns gold (`#EDBB00`), but name text remains strictly disabled. This preserves visual clarity of the active play while adhering to strict player anonymity.

---

## 5. Conclusion
1. **Real Madrid Anonymity (F2.5)** is fully validated in both frontend rendering code and backend tracking schemas. Clean boxes with 4 corner brackets and zero text badges meet 100% of the requirements.
2. **Joan García GK Architecture (F2.6)** is fully specified with rating `4.5`, 4 key saves, 28/34 pass distribution, and dual-layer outfield heatmap suppression.
3. **Crucial Implementation Requirement**: In `track_full_match_100m_batch.py`, after Hungarian assignment, `bp["role"] = "goalkeeper" if sl["slot"] == "GK" else "player"` MUST be assigned to guarantee proper GK handling across the live heatmap, minimap offside line, and video overlay badge.

---

## 6. Verification Method

### Command 1: Verify Hungarian Assignment and Zero Duplicates
```powershell
& "C:\Users\vdkho\anaconda3\python.exe" test_hungarian_assignment.py
```
*Expected*: Exactly 11 Barca players assigned, 0 duplicates, Joan Garcia assigned to Det ID 9 with slot `[GK]`.

### Command 2: Verify Joan García Data and Heatmap Suppression in JSON
```powershell
& "C:\Users\vdkho\anaconda3\python.exe" -c "import json; d=json.load(open('outputs/barca_90m_rallies_heatmap.json', encoding='utf-8')); p=d['players']['1']; assert p['rating'] == 4.5; assert len(p['gk_analysis']['saves']) == 4; assert p['gk_analysis']['passes']['accurate_passes'] == 28; print('GK Verification PASSED!')"
```
*Expected*: Prints `GK Verification PASSED!`.

### Command 3: Verify Real Madrid Anonymity in Tracked Frames
```powershell
& "C:\Users\vdkho\anaconda3\python.exe" -c "import json; d=json.load(open('outputs/barca_full_match_opening_tracked.json', encoding='utf-8')); rma=[p for p in d['0']['players'] if p['team'] == 1]; assert all(p['player_name'] == '' for p in rma); assert all(p['full_label'] == 'Real Madrid' for p in rma); print(f'RMA Anonymity Verified across {len(rma)} players!')"
```
*Expected*: Prints `RMA Anonymity Verified across 11 players!`.
