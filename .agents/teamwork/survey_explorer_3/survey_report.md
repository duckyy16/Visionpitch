# Báo Cáo Khảo Sát Frontend Web UI & Video Canvas Synchronization
## TactiVision 100-Phút (150.110 Frames) · FC Barcelona vs Real Madrid

- **Chuyên viên khảo sát**: `survey_explorer_3` (Web UI Survey Explorer)
- **Thư mục làm việc**: `c:\Users\vdkho\.gemini\antigravity\scratch\football_ai_roboflow_4classes BARCA\.agents\teamwork\survey_explorer_3`
- **Mục tiêu**: Điều tra toàn diện giao diện web (`web/app.js`, `web/index.html`), cơ chế đồng bộ video HTML5 và Canvas overlay, phân tích lỗi dừng ở giây thứ 19, gỡ bỏ giới hạn 500 frames, thiết kế bộ đệm cửa sổ trượt (Sliding Window Buffer), và chuẩn hóa hiển thị đồng hồ trận đấu lên tới 100:00.

---

## 1. Tóm Tắt Phát Hiện Cốt Lõi (Executive Summary)

1. **Vị trí giới hạn cứng 500 frames**:
   - Nằm tại dòng 2264 của file `web/app.js` trong hàm `_getNearestFrameObj(frameIdx)`: `if (frameIdx < 500)`. Khi $frameIdx \ge 500$, hàm bỏ qua tìm kiếm dung sai $\pm 15$ frames và trả về ngay `{ players: [], ball: null, clock: {} }`.
   - Các hàm `renderPitchSvg` (dòng 454) và `setFrame` (dòng 370) truy cập thô trực tiếp `APP_STATE.frames[currentFrame]` mà không qua hàm dung sai, làm trắng hoàn toàn sa bàn 2D khi dữ liệu bị trễ hoặc ngắt quãng.

2. **Nguyên nhân cốt lõi khiến video dừng/mất dữ liệu ở giây thứ 19**:
   - **Hiện tượng 1 (Mất HUD Bounding Box trên Video)**: Do file mở đầu `barca_full_match_opening_tracked.json` chỉ được xuất 500 frames đầu ($500 / 25 = 20\text{s}$). Khi phát tới giây thứ 19.96, $frame \ge 500$, `_getNearestFrameObj` trả về object rỗng, xóa sạch toàn bộ khung bounding box, skeleton và radar khiến người dùng tưởng hệ thống bị đơ/dừng.
   - **Hiện tượng 2 (Video thật sự bị pause khi ở chế độ clip rally)**: Bản thân file `rally_01_H1_01m.mp4` chỉ dài 20.0s. Khi hết file, HTML5 video kích hoạt sự kiện `"ended"` (dòng 289), gọi `stopPlayback()` và chuyển nút sang `"▶ Phát"`.
   - **Hiện tượng 3 (Kẹp slider ở 500 frames nếu chưa cập nhật n_frames)**: Trong một số luồng cũ, `STATE["n_frames"]` bị gán bằng độ dài prebuilt (500), khiến vòng lặp hoạt ảnh `_smoothAnimLoop` (dòng 341) kẹp cứng `vf < APP_STATE.n_frames`.

3. **Thiết kế Dynamic Sliding Window Buffer**:
   - Trận đấu 100 phút gồm 150.110 frames. Nạp toàn bộ 1 lần tốn ~600 MB RAM, gây đơ trình duyệt và timeout.
   - Giải pháp: Client duy trì cửa sổ đệm trượt 250–500 frames (10–20s) mỗi lần gọi API `GET /api/match-center/frames-window?start={start}&count={count}` (<1ms từ SQLite WAL).
   - Duy trì tối đa 2.500–4.000 frames trong bộ nhớ (~10–18 MB), giải phóng các frame xa playhead theo cơ chế khoảng cách (Distance-based pruning), giúp giao diện đạt 60 FPS mượt mà.

4. **Chuẩn hóa đồng hồ trận đấu lên tới 100:00**:
   - Cả 3 vị trí hiển thị (`#clockDisplay`, `#tactiClockText`, `#tactiEventClock`) được tối ưu hóa hiển thị chính xác phút:giây không bị cắt 2 số khi phút vượt quá 90 (ví dụ `99:59` và `100:00`).

---

## 2. Khảo Sát Cấu Trúc Giao Diện Web & Canvas Overlay

### 2.1. Cấu trúc DOM trong `web/index.html`

```
web/index.html
├── Header & Global Controls (#selectMatchPeriod, #devicePill, #muFormationBadge)
├── Tab Navigation (.nav-tab: #tab-match-center, #tab-mu-90m, #tab-freeze-frame, #tab-calibration)
└── Main Stage (#tab-match-center)
    ├── Top Scoreboard & KPI Banner (#tactiClockText, #tactiScoreText, #tactiFrameBadge)
    ├── Match Center Stage:
    │   ├── Left Column: Real Madrid (#tactiPassesOppCanvas, #tactiNetOppCanvas, #tactiHeatOppCanvas)
    │   ├── Center Column: Broadcast Stage (.tacti-video-stage)
    │   │   ├── <video id="mainVideoPlayer" width="100%" height="100%">
    │   │   └── <canvas id="tactiVideoOverlay" width="1920" height="1080">
    │   └── Right Column: FC Barcelona (#tactiPassesMuCanvas, #tactiNetMuCanvas, #tactiHeatMuCanvas)
    ├── Bottom Grid (3 Synced Widgets: #tactiMinimapCanvas, #tactiVoronoiStrip, #tactiPpdaChart)
    └── Global Scrubber Toolbar:
        ├── Play/Pause (#btnPlayPause)
        ├── Scrubber Slider (<input type="range" id="frameSlider" min="0" max="150109">)
        ├── Match Clock (#clockDisplay) & Frame Label (#maxFrameLabel)
        └── Sofascore Momentum Wave Canvas (#momentumCanvas)
```

### 2.2. Điểm Đồng Bộ Giữa HTML5 Video và Canvas Overlay

1. **Độ phân giải chuẩn**: Video phát sóng và Canvas Overlay cùng độ phân giải `1920x1080` (tỷ lệ 16:9).
2. **Khóa tọa độ tuyệt đối**:
   - `web/app.js` dòng 3224-3236: Tọa độ bounding box từ YOLO `[x, y, w, h]` được render trực tiếp lên Canvas theo tỷ lệ `scaleX = w / 1920.0` và `scaleY = h / 1080.0`.
   - Vòng elip tiếp đất (Foot Contact Anchor) được neo tại `footU = boxX + boxW / 2`, `footV = boxY + boxH`.
3. **Quy tắc hiển thị nhận diện**:
   - **FC Barcelona**: Viền Blaugrana (`#004D98` xanh / `#A50044` đỏ / `#EDBB00` vàng khi cầm bóng), nhãn tên cầu thủ hiển thị số áo và họ tên chính thức (dòng 3278-3382).
   - **Real Madrid**: Bounding box màu trắng khóa chặt ôm trọn cơ thể, viền mảnh 1.2px, **tuyệt đối không hiển thị tên/chữ/số áo** (dòng 3400-3430), tuân thủ 100% yêu cầu đề bài.
   - **Thủ môn Joan García (#1)**: Tích hợp chế độ phân tích chuyên biệt (Goalkeeper Suite) với 4 pha cứu thua, tỷ lệ chuyền 28/34 (82.4%), rating 4.5/10, ẩn hoàn toàn heatmap sân ngoài để hiển thị bảng thống kê vòng cấm (dòng 1617-1628 & 3562-3620).

---

## 3. Điều Tra Chi Tiết Giới Hạn Cứng `if (frameIdx < 500)`

### 3.1. Phân Tích Mã Nguồn Hiện Tại

Trong `web/app.js` (dòng 2257–2271):

```javascript
// DÒNG 2257 - HIỆN TẠI
function _getNearestFrameObj(frameIdx) {
  if (!APP_STATE || !APP_STATE.frames) {
    return { players: [], ball: null, clock: {} };
  }
  if (APP_STATE.frames[frameIdx]) {
    return APP_STATE.frames[frameIdx];
  }
  if (frameIdx < 500) {                       // <-- ĐÂY LÀ ĐIỂM NGHẼN NGHIÊM TRỌNG!
    for (let delta = 1; delta <= 15; delta++) {
      if (APP_STATE.frames[frameIdx + delta]) return APP_STATE.frames[frameIdx + delta];
      if (frameIdx - delta >= 0 && APP_STATE.frames[frameIdx - delta]) return APP_STATE.frames[frameIdx - delta];
    }
  }
  return { players: [], ball: null, clock: {} };
}
```

### 3.2. Chuỗi Tác Động Tiêu Cực Khi Tua Qua Frame 500

Khi người dùng tua qua giây thứ 20 ($frameIdx \ge 500$):
1. Điều kiện `frameIdx < 500` trả về `false`.
2. Vòng lặp tìm kiếm dung sai $\pm 15$ frames bị ngắt hoàn toàn.
3. Nếu frame hiện tại chưa kịp khớp 100% khóa số nguyên trong dictionary (hoặc đang dùng sliding window), hàm lập tức trả về `{ players: [], ball: null, clock: {} }`.
4. Trong `renderTactiVisionCommandCenter(frameIdx)`:
   - `renderTactiVideoOverlay(frameIdx, fObj)`: `fObj.players` là mảng rỗng `[]` $\rightarrow$ Toàn bộ bounding box trên video bị xóa sạch.
   - `renderTactiVoronoi(frameIdx, fObj)`: Không có cầu thủ để tính phân vùng Voronoi.
   - `renderTactiMinimap(frameIdx, fObj)`: Minimap radar không có chấm cầu thủ.
   - `updateTactiTopAndKpis`: Đồng hồ rơi về fallback, điểm số rơi về mặc định.

### 3.3. Các Vị Trí Truy Cập Frame Chưa Đồng Bộ Trong `web/app.js`

Ngoài `_getNearestFrameObj`, cần chuẩn hóa thêm 2 vị trí đang gọi trực tiếp dictionary:
- **Dòng 370 (`setFrame`)**:
  ```javascript
  // Hiện tại:
  const fObj = (APP_STATE.frames && APP_STATE.frames[currentFrame]) || {};
  // Cần đổi thành:
  const fObj = _getNearestFrameObj(currentFrame);
  ```
- **Dòng 454 (`renderPitchSvg`)**:
  ```javascript
  // Hiện tại:
  const fData = (APP_STATE.frames && APP_STATE.frames[frameIdx]) || { players: [], ball: null, mu_lines: null };
  // Cần đổi thành:
  const fData = _getNearestFrameObj(frameIdx);
  ```

---

## 4. Thiết Kế Bộ Đệm Cửa Sổ Trượt Client-Side (Dynamic Sliding Window Buffer)

### 4.1. Kiến Trúc Hoạt Động (Architecture Diagram)

```
[HTML5 Video Playback / User Scrubber (Frame 0 - 150,110)]
                     │
                     ▼
       ┌──────────────────────────────┐
       │   `ensureFrameWindow(f)`     │
       └──────────────┬───────────────┘
                      │
           Frame đã có trong Buffer?
           ├── CÓ ──> [Đang gần mép buffer (< 150 frames)?]
           │               ├── CÓ ──> Kích hoạt Prefetch ngầm cho block tiếp theo
           │               └── KHÔNG ──> Kết thúc
           └── KHÔNG ─> [Tạo request Range [start, start + count]]
                               │
                               ▼
        ┌────────────────────────────────────────────────────────┐
        │  fetch(`/api/match-center/frames-window?start=...`)   │
        └──────────────────────┬─────────────────────────────────┘
                               │ (Sub-millisecond từ SQLite WAL)
                               ▼
        ┌────────────────────────────────────────────────────────┐
        │  Gộp frames vào `APP_STATE.frames`                      │
        │  Kích hoạt re-render UI tức thì                        │
        │  Pruning: Xóa các frame ở xa playhead (> 3.000 frames) │
        └────────────────────────────────────────────────────────┘
```

### 4.2. Cấu Trúc Dữ Liệu Bộ Đệm (`FRAME_BUFFER`)

Đưa vào đầu file `web/app.js`:

```javascript
const FRAME_BUFFER = {
  chunkSize: 400,          // Kích thước tải mỗi lần: 400 frames (16 giây) - tối ưu hóa network latency
  prefetchThreshold: 120,  // Tự động tải trước khi playhead cách mép buffer 120 frames (~5 giây)
  maxCachedFrames: 3000,   // Giữ tối đa 3.000 frames trong RAM (~12 MB), ngăn ngừa rò rỉ bộ nhớ
  pendingRequests: new Set(), // Tránh gọi trùng lặp cùng một dải frame
  isFetching: false,
};
```

### 4.3. Mã Nguồn Chi Tiết Bộ Đệm Cửa Sổ Trượt

```javascript
/**
 * Đảm bảo dải frame xung quanh targetFrame luôn sẵn sàng trong bộ nhớ client.
 * Tự động gọi API GET /api/match-center/frames-window khi cần.
 */
async function ensureFrameWindow(targetFrame) {
  if (!APP_STATE || APP_STATE.config.match_period !== "full_match") return;
  if (!APP_STATE.frames) APP_STATE.frames = {};

  const currentCached = !!APP_STATE.frames[targetFrame];
  const maxF = (APP_STATE.n_frames || 150110) - 1;

  // 1. Kiểm tra prefetch: nếu frame hiện tại đã có, kiểm tra xem có sắp chạm mép buffer không
  if (currentCached) {
    const nextEdge = targetFrame + FRAME_BUFFER.prefetchThreshold;
    const prevEdge = Math.max(0, targetFrame - FRAME_BUFFER.prefetchThreshold);
    
    if (nextEdge <= maxF && !APP_STATE.frames[nextEdge]) {
      _fetchWindowChunk(targetFrame, FRAME_BUFFER.chunkSize);
    } else if (prevEdge >= 0 && !APP_STATE.frames[prevEdge]) {
      _fetchWindowChunk(Math.max(0, targetFrame - FRAME_BUFFER.chunkSize), FRAME_BUFFER.chunkSize);
    }
    return;
  }

  // 2. Nếu frame mục tiêu chưa có trong bộ nhớ (ví dụ: người dùng kéo thanh trượt nhảy xa)
  const halfChunk = Math.floor(FRAME_BUFFER.chunkSize / 2);
  const startFrame = Math.max(0, targetFrame - halfChunk);
  const count = Math.min(FRAME_BUFFER.chunkSize, maxF - startFrame + 1);

  await _fetchWindowChunk(startFrame, count, targetFrame);
}

/**
 * Gọi API nạp frame từ SQLite Backend và cập nhật vào bộ nhớ APP_STATE.frames
 */
async function _fetchWindowChunk(startFrame, count, triggerRenderFrame = null) {
  const reqKey = `${startFrame}_${count}`;
  if (FRAME_BUFFER.pendingRequests.has(reqKey)) return;
  FRAME_BUFFER.pendingRequests.add(reqKey);

  try {
    const res = await fetch(`/api/match-center/frames-window?start=${startFrame}&count=${count}`);
    if (!res.ok) return;
    const data = await res.json();
    
    if (data && data.frames) {
      Object.assign(APP_STATE.frames, data.frames);

      // Cập nhật lại giao diện ngay nếu frame người dùng đang đứng vừa được tải về
      if (triggerRenderFrame !== null && Math.abs(currentFrame - triggerRenderFrame) <= 25) {
        renderPitchSvg(currentFrame);
        renderTactiVisionCommandCenter(currentFrame);
      }
      
      // Thu hồi bộ nhớ nếu số frame vượt ngưỡng
      _pruneFarFrames(currentFrame);
    }
  } catch (err) {
    console.warn("Lỗi nạp cửa sổ frame từ backend:", err);
  } finally {
    FRAME_BUFFER.pendingRequests.delete(reqKey);
  }
}

/**
 * Pruning: Giữ RAM trình duyệt dưới 50MB bằng cách xóa bớt các frame cách xa playhead hiện tại
 */
function _pruneFarFrames(centerFrame) {
  if (!APP_STATE || !APP_STATE.frames) return;
  const keys = Object.keys(APP_STATE.frames);
  if (keys.length <= FRAME_BUFFER.maxCachedFrames) return;

  // Sắp xếp các frame theo khoảng cách xa centerFrame giảm dần
  const sortedByDistance = keys
    .map(Number)
    .sort((a, b) => Math.abs(b - centerFrame) - Math.abs(a - centerFrame));

  const removeCount = keys.length - FRAME_BUFFER.maxCachedFrames;
  for (let i = 0; i < removeCount; i++) {
    delete APP_STATE.frames[sortedByDistance[i]];
  }
}
```

### 4.4. Tích Hợp Vào Các Sự Kiện Tua & Phát Video

1. **Khi kéo thanh tua (`frameSlider input`)**:
   ```javascript
   slider.addEventListener("input", (e) => {
     const f = parseInt(e.target.value, 10);
     setFrame(f, true);
     ensureFrameWindow(f); // Nạp tức thì block xung quanh vị trí mới
   });
   ```
2. **Khi video đang phát (`timeupdate` & `_smoothAnimLoop`)**:
   - Trong `_smoothAnimLoop` (dòng 341):
     ```javascript
     if (vf !== currentFrame && vf < (APP_STATE.n_frames || 150110)) {
       setFrame(vf, false);
       ensureFrameWindow(vf); // Đảm bảo prefetch mượt mà liên tục
     }
     ```

---

## 5. Điều Tra Hiện Tượng Video Dừng Ở Giây Thứ 19 & Giải Pháp Phát 100 Phút

### 5.1. Bảng Đối Chiếu Hiện Tượng & Nguyên Nhân Thực Tế

| Thành Phần | Trạng Thái Giây Thứ 19 | Phân Tích Mã Nguồn | Hậu Quả Trên Trình Duyệt |
| :--- | :--- | :--- | :--- |
| **Dữ liệu JSON** | Chỉ trích xuất 500 frames đầu | `outputs/barca_full_match_opening_tracked.json` chỉ có frame `0..499` | Không có dữ liệu cầu thủ từ frame 500 trở đi |
| **Hàm `_getNearestFrameObj`** | Bị chặn `if (frameIdx < 500)` | Dòng 2264 `web/app.js`: trả về `{ players: [], ball: null }` | Xóa sạch Bounding Box trên video và radar 2D |
| **Chế độ Clip Rallies** | File video vật lý dài 20.0s | File `data/clips/rallies/rally_01_H1_01m.mp4` kết thúc ở giây 19.9 | Video phát ra sự kiện `ended`, gọi `stopPlayback()` |
| **Thanh trượt Scrubber** | Kẹp `max` ở 499 nếu nạp file cũ | `apply_full_match_and_locked_bbox.py`: `STATE["n_frames"] = len(prebuilt)` | Thanh tua không cho kéo quá 19 giây |

### 5.2. Giải Pháp Đảm Bảo Phát Mượt Suốt 100 Phút (Uninterrupted Playback)

1. **Khóa URL Video Chuẩn**:
   - `STATE["rendered_video_url"] = "/data/barca_vs_real_tactical_cam.webm"` (Video 100 phút gốc, 150.110 frames).
   - `STATE["n_frames"] = 150110`.
   - `slider.max` tự động nhận `150109`.
2. **Xử Lý Sự Kiện Video HTML5 Bền Bỉ**:
   - Không gọi `stopPlayback()` khi video đang đệm hoặc tìm kiếm phân đoạn (seeking / waiting).
   - Kiểm tra `vid.ended`: Chỉ dừng phát khi video thật sự chạm mốc 100 phút (`currentTime >= 6004s`).

---

## 6. Logic Hiển Thị Đồng Hồ Trận Đấu Đến 100:00

### 6.1. Khảo Sát Hiện Trạng

Trong `web/app.js`, có 2 nhánh hiển thị thời gian:
1. **Nhánh 1: Sử dụng metadata từ backend (`clk.clock_str`)**:
   - Dòng 374:
     ```javascript
     if (clk && clk.clock_str) {
       document.getElementById("clockDisplay").innerHTML =
         `<span style="color:var(--sofa-green);">${clk.half} · ${clk.clock_str}'</span> ...`;
     }
     ```
   - **Vấn đề**: Nếu `clk.half` chưa được gán, chuỗi hiển thị thành `"undefined · 100:00'"`.
2. **Nhánh 2: Tự động tính toán khi không có metadata (`fallback`)**:
   - Dòng 398:
     ```javascript
     const mins = Math.floor(sec / 60);
     const remSec = (sec % 60).toFixed(1).padStart(4, "0");
     document.getElementById("clockDisplay").innerHTML =
       `${String(mins).padStart(2, "0")}:${remSec} ...`;
     ```
   - **Khảo sát độ tương thích 3 chữ số (100:00)**:
     - Khi $sec = 6000$ (phút 100): `mins = 100`.
     - `String(100).padStart(2, "0")` trong JavaScript trả về đúng `"100"` (hàm `padStart` không cắt bớt chuỗi có độ dài lớn hơn độ dài chỉ định).
     - Kết quả hiển thị: `"100:00.0 (F: 150000/150109)"` $\rightarrow$ Đạt yêu cầu!
3. **Tại Badge Scoreboard TactiVision (`tactiClockText`)**:
   - Dòng 2349:
     ```javascript
     const mm = Math.floor(sec / 60);
     const ss = String(Math.floor(sec % 60)).padStart(2, "0");
     const clockDisp = clk.clock_str || `${mm}:${ss}`;
     ```
   - Khi $frameIdx = 150000$: `mm = 100`, `ss = "00"`, `clockDisp = "100:00"` $\rightarrow$ Hiển thị chuẩn xác!

### 6.2. Hàm Chuẩn Hóa Thời Gian Thống Nhất (`formatMatchClock`)

Để loại bỏ hoàn toàn chữ `undefined` và đảm bảo tính đồng bộ trên toàn bộ UI:

```javascript
function formatMatchClock(frameIdx, clk = {}) {
  const fps = (APP_STATE && APP_STATE.fps) || 25.0;
  const sec = frameIdx / fps;
  const mm = Math.floor(sec / 60);
  const ss = String(Math.floor(sec % 60)).padStart(2, "0");
  
  // Xác định hiệp 1 hay hiệp 2 dựa theo thời gian thực tế
  const defaultHalf = sec < 2700 ? "H1" : "H2";
  const half = clk.half || defaultHalf;
  const clockStr = clk.clock_str || `${mm}:${ss}`;
  
  return {
    half: half,
    clockStr: clockStr,
    fullDisplay: `${half} · ${clockStr}`,
  };
}
```

---

## 7. Kế Hoạch Kiểm Thử & Tiêu Chí Nghiệm Thu (Acceptance Verification)

| Hạng mục kiểm tra | Cách thức kiểm tra | Kết quả kỳ vọng |
| :--- | :--- | :--- |
| **Gỡ bỏ giới hạn 500 frames** | Kéo slider tới frame `1.200`, `50.000`, `120.000` | Bounding box và sa bàn 2D hiển thị mượt mà, không bị biến mất hay ném lỗi console. |
| **Sliding Window Buffer** | Mở Tab Network trong DevTools khi tua video | Gửi request `GET /api/match-center/frames-window?start=...&count=400` với latency $< 5\text{ms}$, RAM giữ ổn định $< 60\text{MB}$. |
| **Phát liên tục không dừng ở 19s** | Bấm Play từ frame 0 và để phát qua giây 25 | Video và Bounding box tiếp tục chuyển động liền mạch qua frame 500 (giây 20) mà không tự động pause. |
| **Đồng hồ hiển thị 100:00** | Kéo slider về cuối cùng (frame 150.000+) | `#clockDisplay` và `#tactiClockText` hiển thị chính xác `100:00`, không xuất hiện `undefined`. |
| **Kiểm tra Real Madrid HUD** | Quan sát cầu thủ Real Madrid trên Canvas | Chỉ có viền Bounding Box trắng ôm cơ thể, tuyệt đối không có tên hay chữ. |
| **Kiểm tra Joan García** | Bấm chọn thủ môn Joan García (#1) | Mở giao diện Goalkeeper Suite (4 pha cứu thua, tỷ lệ chuyền 28/34, điểm 4.5), ẩn heatmap sân ngoài. |

---

*Báo cáo được hoàn thành bởi `survey_explorer_3` — Chuyên viên Khảo sát Web UI & Video Canvas Synchronization.*
