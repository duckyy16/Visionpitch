# Milestone 3 Investigation Report: Overlay Rendering, Barca Substitution Name Fix, Styling & GPU Tracking Pill

## 1. Observation

### 1.1 `renderTactiVideoOverlay` and `barcaSquadMap` in `web/app.js`
In `web/app.js` (lines 3524–3565):
```javascript
// 3. GÁN TÊN CẦU THỦ TRỰC TIẾP LÊN VIDEO (CHỈ DÀNH CHO FC BARCELONA!)
const jNum = parseInt(p.number || p.id, 10);
const barcaSquadMap = {
  1: "Joan Garcia",
  2: "Joao Cancelo",
  3: "Alejandro Balde",
  5: "Pau Cubarsí",
  7: "Fermin Lopez",
  8: "Pedri",
  9: "Lewandowski",
  10: "Lamine Yamal",
  11: "Raphinha",
  12: "Xavi Espart",
  13: "Iñaki Peña",
  14: "Karim Adeyemi",
  16: "Rodri",
  17: "Anthony Gordon",
  18: "Gerard Martin",
  21: "Frenkie de Jong",
  23: "Jules Koundé",
  24: "Eric García",
  26: "Marc Bernal",
  30: "Gavi"
};

let displayName = p.player_name || p.name || p.label || "";
displayName = displayName.replace(/^ID:\d+\s*/, "").replace(/^#\d+\s*/, "").trim();

// Xóa sạch mọi tên MU cũ nếu sót
if (!displayName || displayName === "MU" || displayName.includes("Bruno") || displayName.includes("Cunha") || displayName.includes("Amad") || displayName.includes("Lammens") || displayName.includes("Dalot") || displayName.includes("Martínez") || displayName.startsWith("Cầu thủ") || displayName.startsWith("#")) {
  displayName = barcaSquadMap[jNum] || `Barça #${jNum}`;
} else if (barcaSquadMap[jNum]) {
  displayName = barcaSquadMap[jNum];
}
```

### 1.2 Timeline & Player Serialization in `track_full_match_100m_batch.py`
In `track_full_match_100m_batch.py` (lines 76–94, 121–133, 480–495):
- Squad registry contains:
  - `7: {"jersey": 7, "name": "Fermín López", "short": "Fermín", "slot": "RCM"}`
  - `71: {"jersey": 7, "name": "Ferran Torres", "short": "Torres", "slot": "LW"}`
  - `20: {"jersey": 20, "name": "Dani Olmo", "short": "Olmo", "slot": "RCM"}`
  - `23: {"jersey": 23, "name": "Jules Koundé", "short": "Koundé", "slot": "RB"}`
  - `9: {"jersey": 9, "name": "Robert Lewandowski", "short": "Lewandowski", "slot": "CF"}`
  - `6: {"jersey": 6, "name": "Gavi", "short": "Gavi", "slot": "LCM"}`
- Substitution frames (25 FPS):
  - 55' (frame 82,500): #12 Xavi Espart -> #23 Jules Koundé
  - 68' (frame 102,000): #7 Fermín López -> #20 Dani Olmo
  - 68' (frame 102,000): #17 Anthony Gordon -> #7 Ferran Torres
  - 75' (frame 112,500): #11 Raphinha -> #9 Robert Lewandowski
  - 82' (frame 123,000): #8 Pedri -> #6 Gavi
- Stored frame object fields for Barcelona players in SQLite `frames`:
  `bp["jersey"] = sl["jersey"]`
  `bp["number"] = str(sl["jersey"])`
  `bp["player_name"] = sl["name"]`
  `bp["label"] = f"#{sl['jersey']} {sl['short']}"`
  `bp["slot"] = sl["slot"]`

### 1.3 Real Madrid Anonymity in `web/app.js`
In `web/app.js` (lines 3610–3636):
- For `p.team !== 0`, the overlay draws pure bounding boxes and 4 bracket corners with zero text/names:
  `(Yêu cầu chính xác: "NẾU LÀ CẦU THỦ BARCA THÌ CÓ TÊN, CÒN REALMADRID THÌ KHỎI")`
- This is 100% compliant with F2.5 / Acceptance Criteria.

### 1.4 HTML Element `#tracking100mPill` in `web/index.html`
In `web/index.html` (line 44):
```html
<span id="tracking100mPill" class="pill pill-tracking" style="display:none; cursor:pointer;" title="Tiến độ Tracking 100 phút GPU">⚡ 100m: 0%</span>
```

### 1.5 CSS Styling for `.pill-tracking` in `web/styles.css`
In `web/styles.css` (lines 183–213):
- `.pill-tracking`: Cyan background `rgba(0, 245, 212, 0.12)`, text `#00f5d4`, border `rgba(0, 245, 212, 0.4)`.
- `.pill-tracking:hover`: Brightened background `rgba(0, 245, 212, 0.22)`, lift `translateY(-1px)`.
- `.pill-tracking.running`: Amber background `rgba(255, 170, 0, 0.16)`, text `#ffaa00`, pulsing glow `animation: trackingPulse 2s infinite ease-in-out`.
- `.pill-tracking.completed`: Green background `rgba(0, 196, 107, 0.18)`, text `#00c46b`.

### 1.6 Polling Monitor in `web/app.js`
In `web/app.js` (lines 198–233, called at line 247 on `DOMContentLoaded`):
- `setupTracking100mProgressMonitor()` polls `GET /api/tracking/100m-progress` every 2500ms and updates `#tracking100mPill`.
- `/outputs/barca_100m_tracking_progress.json` exists and returns:
  `{"ok": true, "is_running": true, "total_frames": 150110, "processed_frames": 20000, "percent": 13.32, "fps": 13.5, "eta_formatted": "2h 41m 01s"}`.

---

## 2. Logic Chain

### 2.1 The Barca Substitution Name Overwrite Defect
1. **Source of Truth**: When `track_full_match_100m_batch.py` processes frames, each player dictionary is explicitly stamped with `player_name` according to the match substitution timeline:
   - For frames $\ge 102,000$ (68'), slot LW is assigned `sl["jersey"] = 7` and `sl["name"] = "Ferran Torres"`.
   - When serialized into JSON and served via `/api/match-center/frames-window`, `p.player_name === "Ferran Torres"` and `p.number === "7"`.
2. **First Step in `web/app.js`**: Line 3549 correctly extracts:
   `let displayName = p.player_name || p.name || p.label || "";` -> `displayName = "Ferran Torres"`.
3. **The Destructive Overwrite**: Lines 3555–3557 execute:
   ```javascript
   } else if (barcaSquadMap[jNum]) {
     displayName = barcaSquadMap[jNum];
   }
   ```
   Because `jNum === 7`, and `barcaSquadMap[7]` is defined as `"Fermin Lopez"`, this `else if` branch unconditionally executes for any valid `displayName`.
   As a result, "Ferran Torres" is violently discarded and overwritten back to "Fermin Lopez"!
4. **Additional Missing / Incorrect Mappings in `barcaSquadMap`**:
   - **Gavi**: Pedri (#8) is substituted for Gavi at 82' (frame 123,000) with `jersey: 6`. In `barcaSquadMap`, Gavi was incorrectly assigned key `30: "Gavi"`. Key `6` was absent.
   - **Dani Olmo**: Fermín López (#7) is substituted for Dani Olmo at 68' (frame 102,000) with `jersey: 20`. Key `20` was completely absent from `barcaSquadMap`.
   - **Robert Lewandowski**: Substituted at 75' (frame 112,500) for Raphinha (#11) with `jersey: 9`. `barcaSquadMap[9]` has `"Lewandowski"`, truncating his full name `"Robert Lewandowski"`.
   - **Jules Koundé**: Substituted at 55' (frame 82,500) for Xavi Espart (#12) with `jersey: 23`. `barcaSquadMap[23]` is `"Jules Koundé"`.

### 2.2 Preservation & Priority Fix
To permanently prevent overwrites and support dynamic substitutions:
1. **Dynamic Frame Priority**: The frame's `p.player_name || p.name` is the primary dynamic authority. If present and not matching legacy placeholder junk, it must be kept unconditionally.
2. **Remove Destructive Overwrite**: Delete `else if (barcaSquadMap[jNum]) { displayName = barcaSquadMap[jNum]; }`.
3. **Smart Fallback**: `barcaSquadMap` should only be consulted if `displayName` is blank or contains legacy MU placeholder strings (`MU`, `Bruno`, `Cunha`, etc.).
4. **Disambiguate Shared Jersey #7 in Fallback**: If fallback is needed for `jNum === 7`, check `p.slot === "LW"` or `frameIdx >= 102000` to distinguish between Ferran Torres and Fermín López.
5. **Complete `barcaSquadMap` Keys**: Add `6: "Gavi"`, `20: "Dani Olmo"`, `9: "Robert Lewandowski"`.

### 2.3 Live GPU Tracking Pill Integration
1. `#tracking100mPill` is already in the DOM in `web/index.html`.
2. `.pill-tracking`, `.pill-tracking.running`, and `.pill-tracking.completed` are already defined in `web/styles.css`.
3. `setupTracking100mProgressMonitor()` in `web/app.js` is already functioning and polling `/api/tracking/100m-progress` every 2500ms.
4. **Key Enhancement**: Inside `setupTracking100mProgressMonitor()`, when new progress data arrives, update `window.FRAME_BUFFER.maxAvailableFrame = Math.max(window.FRAME_BUFFER.maxAvailableFrame || 0, data.processed_frames)`. This ensures that as the offline batch tracker processes frames, the client sliding window buffer immediately knows they are available for prefetching.
5. **Scrubbing Enhancement**: In `window.FRAME_BUFFER.onScrub`, ensure `renderTactiVideoOverlay(curF)` is invoked so the video overlay refreshes promptly when scrubbing into newly fetched frame windows.

---

## 3. Caveats
1. **No Backend Model Changes Needed**: Milestone 1 tracking output (`track_full_match_100m_batch.py`) already contains accurate player names (`bp["player_name"]`) for all substitutions. The defect was 100% in frontend presentation logic in `web/app.js`.
2. **Video Asset Synchronization**: HTML5 video playback up to frame 150,110 relies on `data/barca_vs_real_tactical_cam.webm` being linked in `APP_STATE.rendered_video_url` when `period_mode == "full_match"`. `server.py` lines 760–778 already configure this.

---

## 4. Conclusion & Precise Code Proposals

### 4.1 Proposed Code Change in `web/app.js` (`renderTactiVideoOverlay`)
Location: `web/app.js`, lines 3524–3560.

#### Before:
```javascript
      // 3. GÁN TÊN CẦU THỦ TRỰC TIẾP LÊN VIDEO (CHỈ DÀNH CHO FC BARCELONA!)
      const jNum = parseInt(p.number || p.id, 10);
      const barcaSquadMap = {
        1: "Joan Garcia",
        2: "Joao Cancelo",
        3: "Alejandro Balde",
        5: "Pau Cubarsí",
        7: "Fermin Lopez",
        8: "Pedri",
        9: "Lewandowski",
        10: "Lamine Yamal",
        11: "Raphinha",
        12: "Xavi Espart",
        13: "Iñaki Peña",
        14: "Karim Adeyemi",
        16: "Rodri",
        17: "Anthony Gordon",
        18: "Gerard Martin",
        21: "Frenkie de Jong",
        23: "Jules Koundé",
        24: "Eric García",
        26: "Marc Bernal",
        30: "Gavi"
      };

      let displayName = p.player_name || p.name || p.label || "";
      displayName = displayName.replace(/^ID:\d+\s*/, "").replace(/^#\d+\s*/, "").trim();

      // Xóa sạch mọi tên MU cũ nếu sót
      if (!displayName || displayName === "MU" || displayName.includes("Bruno") || displayName.includes("Cunha") || displayName.includes("Amad") || displayName.includes("Lammens") || displayName.includes("Dalot") || displayName.includes("Martínez") || displayName.startsWith("Cầu thủ") || displayName.startsWith("#")) {
        displayName = barcaSquadMap[jNum] || `Barça #${jNum}`;
      } else if (barcaSquadMap[jNum]) {
        displayName = barcaSquadMap[jNum];
      }
```

#### After (Proposed Fix):
```javascript
      // 3. GÁN TÊN CẦU THỦ TRỰC TIẾP LÊN VIDEO (CHỈ DÀNH CHO FC BARCELONA!)
      const jNum = parseInt(p.number || p.jersey || p.id, 10);
      const barcaSquadMap = {
        1: "Joan Garcia",
        2: "Joao Cancelo",
        3: "Alejandro Balde",
        5: "Pau Cubarsí",
        6: "Gavi",
        7: "Fermin Lopez",
        8: "Pedri",
        9: "Robert Lewandowski",
        10: "Lamine Yamal",
        11: "Raphinha",
        12: "Xavi Espart",
        13: "Iñaki Peña",
        14: "Karim Adeyemi",
        16: "Rodri",
        17: "Anthony Gordon",
        18: "Gerard Martin",
        20: "Dani Olmo",
        21: "Frenkie de Jong",
        23: "Jules Koundé",
        24: "Eric García",
        26: "Marc Bernal",
        30: "Gavi"
      };

      // Ưu tiên 1: Giữ nguyên tên cầu thủ từ timeline tracking frame (p.player_name hoặc p.name)
      let displayName = p.player_name || p.name || "";
      if (displayName) {
        displayName = displayName.replace(/^ID:\d+\s*/, "").replace(/^#\d+\s*/, "").trim();
      }

      // Kiểm tra xem tên có bị rỗng hoặc dính nhãn placeholder MU cũ không
      const isLegacyOrEmpty = !displayName ||
        displayName === "MU" ||
        displayName.includes("Bruno") ||
        displayName.includes("Cunha") ||
        displayName.includes("Amad") ||
        displayName.includes("Lammens") ||
        displayName.includes("Dalot") ||
        displayName.includes("Martínez") ||
        displayName.startsWith("Cầu thủ") ||
        displayName.startsWith("#");

      if (isLegacyOrEmpty) {
        // Fallback: nếu p.label có tên hợp lệ không bắt đầu bằng ID/số
        if (p.label && !p.label.startsWith("#") && !p.label.startsWith("ID:")) {
          displayName = p.label.trim();
        } else if (jNum === 7) {
          // Xử lý động số áo 7: Fermin Lopez (0' - 68', slot RCM) vs Ferran Torres (68' - 100', slot LW)
          const isSecondHalfSub = (p.slot === "LW") || (typeof frameIdx === "number" && frameIdx >= 102000);
          displayName = isSecondHalfSub ? "Ferran Torres" : "Fermin Lopez";
        } else if (barcaSquadMap[jNum]) {
          displayName = barcaSquadMap[jNum];
        } else {
          displayName = `Barça #${jNum}`;
        }
      }
      // TUYỆT ĐỐI KHÔNG overwrite displayName bằng barcaSquadMap[jNum] nếu displayName đã hợp lệ từ frame!
```

### 4.2 Proposed Enhancement in `setupTracking100mProgressMonitor`
Location: `web/app.js`, lines 208–225.

```javascript
      if (window.FRAME_BUFFER && typeof data.processed_frames === "number") {
        window.FRAME_BUFFER.maxAvailableFrame = Math.max(
          window.FRAME_BUFFER.maxAvailableFrame || 0,
          data.processed_frames
        );
      }
```

### 4.3 Proposed Enhancement in `SlidingFrameBuffer.onScrub`
Location: `web/app.js`, lines 182–190.

```javascript
      const curF = (typeof window.currentFrame === "number") ? window.currentFrame : currentFrame;
      if (Math.abs(curF - frameIdx) < this.chunkSize) {
        if (typeof renderTactiVisionCommandCenter === "function") {
          renderTactiVisionCommandCenter(curF);
        }
        if (typeof renderPitchSvg === "function") {
          renderPitchSvg(curF);
        }
        if (typeof renderTactiVideoOverlay === "function") {
          renderTactiVideoOverlay(curF);
        }
      }
```

---

## 5. Verification Method

### 5.1 Automated Unit Tests
Run the existing pytest test suite to ensure substitutions and timeline definitions pass:
```powershell
python -m pytest tests/test_tier1_features.py tests/test_tier2_boundaries.py tests/test_tier3_combinations.py -v
```

### 5.2 JavaScript Verification Script
Verify player name resolution across substitution epochs with node:
```javascript
const testCases = [
  // 1. Fermín López at frame 5000 (0'-68')
  { p: { jersey: 7, number: "7", player_name: "Fermín López", slot: "RCM" }, f: 5000, expected: "Fermín López" },
  // 2. Jules Koundé at frame 85000 (55')
  { p: { jersey: 23, number: "23", player_name: "Jules Koundé", slot: "RB" }, f: 85000, expected: "Jules Koundé" },
  // 3. Dani Olmo at frame 105000 (68')
  { p: { jersey: 20, number: "20", player_name: "Dani Olmo", slot: "RCM" }, f: 105000, expected: "Dani Olmo" },
  // 4. Ferran Torres at frame 105000 (68') - CRITICAL TEST CASE
  { p: { jersey: 7, number: "7", player_name: "Ferran Torres", slot: "LW" }, f: 105000, expected: "Ferran Torres" },
  // 5. Robert Lewandowski at frame 115000 (75')
  { p: { jersey: 9, number: "9", player_name: "Robert Lewandowski", slot: "CF" }, f: 115000, expected: "Robert Lewandowski" },
  // 6. Gavi at frame 125000 (82')
  { p: { jersey: 6, number: "6", player_name: "Gavi", slot: "LCM" }, f: 125000, expected: "Gavi" },
  // 7. Fallback when player_name is empty for #7 at frame 105000
  { p: { jersey: 7, number: "7", slot: "LW" }, f: 105000, expected: "Ferran Torres" },
  // 8. Fallback when player_name is empty for #7 at frame 5000
  { p: { jersey: 7, number: "7", slot: "RCM" }, f: 5000, expected: "Fermin Lopez" }
];
```

### 5.3 Live UI Verification
1. Start FastAPI server: `python -m uvicorn server:app --host 127.0.0.1 --port 8000`
2. Open `http://127.0.0.1:8000` in browser.
3. Check header: `#tracking100mPill` is visible with cyan/amber styling and live GPU progress `⚡ 100m: 13.3% · 13.5 FPS`.
4. Scrub video past frame 82,500 (55'), 102,000 (68'), 112,500 (75'), and 123,000 (82') to observe that player overlay tags render Jules Koundé, Dani Olmo, Ferran Torres, Robert Lewandowski, and Gavi without any name flicker or reset to Fermín López.
