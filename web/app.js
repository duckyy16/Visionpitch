/* ==========================================================================
   SOFATACTICS · BARÇA TACTICAL AI STUDIO — FRONTEND ENGINE (app.js)
   ========================================================================== */

let APP_STATE = null;
let currentFrame = 0;
window.currentFrame = 0;
let isPlaying = false;
let playTimer = null;
let selectedTrackId = null;
let autoKeypointsCache = { keypoints: [], width: 1920, height: 1080 };
let scannedRalliesList = [];

const LAYERS = {
  links: true,
  pass_net: true,
  xt_grid: true,
  gap: true,
  hull: true,
  channels: true,
  trails: true,
};

const DEFAULT_LANDMARK_ORDER = [
  "halfway_top",
  "halfway_bottom",
  "center_circle_left",
  "center_circle_right",
  "center_spot",
  "left_pa_top_right",
  "left_pa_bottom_right",
  "right_pa_top_left",
  "right_pa_bottom_left",
];

// --------------------------------------------------------------------------
// 0. TACTIVISION 100-MINUTE ENGINE UTILITIES & SLIDING FRAME BUFFER
// --------------------------------------------------------------------------
function formatMatchClock(frameIdx, fps = 25.0) {
  const totalSec = frameIdx / Math.max(1.0, fps);
  const totMin = Math.floor(totalSec / 60);
  const secRem = Math.floor(totalSec % 60);
  const secStr = String(secRem).padStart(2, "0");

  let half = "1H";
  let clockStr = "";
  if (totMin < 45) {
    half = "1H";
    clockStr = `${String(totMin).padStart(2, "0")}:${secStr}`;
  } else if (totMin === 45 && secRem === 0) {
    half = "1H";
    clockStr = "45:00";
  } else if (totMin < 48) {
    half = "1H";
    const extra = totMin - 45;
    clockStr = `45+${extra}:${secStr}`;
  } else if (totMin < 90) {
    half = "2H";
    clockStr = `${String(totMin).padStart(2, "0")}:${secStr}`;
  } else if (totMin === 90 && secRem === 0) {
    half = "2H";
    clockStr = "90:00";
  } else {
    half = "2H";
    const extra = totMin - 90;
    clockStr = totMin < 95 ? `90+${extra}:${secStr}` : `${String(totMin).padStart(2, "0")}:${secStr}`;
  }

  return {
    minute: totMin,
    second: secRem,
    half: half,
    clock_str: clockStr,
    total_seconds: Math.round(totalSec * 100) / 100,
  };
}

// Mốc thời gian chuẩn thực tế trận El Clásico (khớp từng giây với đồng hồ & bảng tỉ số phát sóng)
const EL_CLASICO_TIMELINE = {
  H1_START_SEC: 15.0,       // Frame 375 = 00:00 Hiệp 1
  H2_START_FRAME: 71375,    // Frame 71375 (2855.0s) = 45:00 Hiệp 2
  H2_START_SEC: 2855.0,
  GOAL_MBAPPE_1_FRAME: 61625,  // 40:50 (41') -> BAR 0 - 1 RMA
  GOAL_RAPHINHA_FRAME: 94865,  // 60:40 (61') -> BAR 1 - 1 RMA
  GOAL_MBAPPE_2_FRAME: 134355, // 86:59 (87') -> BAR 1 - 2 RMA
};

function computeLiveScoreAndClock(frameIdx, fObj, fps = 25.0) {
  const isFullMatch =
    (typeof APP_STATE !== "undefined" &&
      APP_STATE &&
      (APP_STATE.match_period === "full_match" || (APP_STATE.n_frames || 0) > 100000));

  if (isFullMatch) {
    const f = Math.max(0, Math.round(frameIdx));
    let half = "1H";
    let mm = 0;
    let ss = 0;
    let clockStr = "00:00";
    let rallyTitle = "El Clásico Full Match (1st Half)";

    if (f < EL_CLASICO_TIMELINE.H2_START_FRAME) {
      half = "1H";
      const elapsed = Math.max(0.0, f / Math.max(1.0, fps) - EL_CLASICO_TIMELINE.H1_START_SEC);
      mm = Math.floor(elapsed / 60);
      ss = Math.floor(elapsed % 60);
      if (mm < 45) {
        clockStr = `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
      } else {
        clockStr = `45+${mm - 45}:${String(ss).padStart(2, "0")}`;
      }
    } else {
      half = "2H";
      const elapsed = Math.max(0.0, f / Math.max(1.0, fps) - EL_CLASICO_TIMELINE.H2_START_SEC);
      mm = 45 + Math.floor(elapsed / 60);
      ss = Math.floor(elapsed % 60);
      if (mm < 90) {
        clockStr = `${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
      } else {
        clockStr = `90+${mm - 90}:${String(ss).padStart(2, "0")}`;
      }
      rallyTitle = "El Clásico Full Match (2nd Half)";
    }

    const barcaScore = f >= EL_CLASICO_TIMELINE.GOAL_RAPHINHA_FRAME ? 1 : 0;
    const rmaScore =
      (f >= EL_CLASICO_TIMELINE.GOAL_MBAPPE_1_FRAME ? 1 : 0) +
      (f >= EL_CLASICO_TIMELINE.GOAL_MBAPPE_2_FRAME ? 1 : 0);

    const barcaGoals = barcaScore > 0 ? ["Raphinha 61'"] : [];
    const rmaGoals = [];
    if (f >= EL_CLASICO_TIMELINE.GOAL_MBAPPE_2_FRAME) {
      rmaGoals.push("Kylian Mbappé 41', 87'");
    } else if (f >= EL_CLASICO_TIMELINE.GOAL_MBAPPE_1_FRAME) {
      rmaGoals.push("Kylian Mbappé 41'");
    }

    return {
      half,
      minute: mm,
      second: ss,
      match_min: Math.round((mm + ss / 60.0) * 100) / 100,
      clock_str: clockStr,
      rally_title: rallyTitle,
      barca_score: barcaScore,
      rma_score: rmaScore,
      score_str: `BAR ${barcaScore} - ${rmaScore} RMA`,
      barca_goals: barcaGoals,
      rma_goals: rmaGoals,
    };
  }

  // Các chế độ khác (full_90m / h1_full / h2_full / rally đơn lẻ)
  const rawClk = fObj && fObj.clock && fObj.clock.clock_str ? fObj.clock : formatMatchClock(frameIdx, fps);
  const mm = typeof rawClk.match_min === "number" ? rawClk.match_min : (rawClk.minute || 0);
  const barcaScore = mm >= 61.0 ? 1 : 0;
  const rmaScore = (mm >= 41.0 ? 1 : 0) + (mm >= 87.0 ? 1 : 0);
  const barcaGoals = barcaScore > 0 ? ["Raphinha 61'"] : [];
  const rmaGoals = [];
  if (mm >= 87.0) {
    rmaGoals.push("Kylian Mbappé 41', 87'");
  } else if (mm >= 41.0) {
    rmaGoals.push("Kylian Mbappé 41'");
  }

  return {
    half: rawClk.half || "1H",
    minute: rawClk.minute || 0,
    second: rawClk.second || 0,
    match_min: mm,
    clock_str: rawClk.clock_str || "00:00",
    rally_title: rawClk.rally_title || "",
    barca_score: barcaScore,
    rma_score: rmaScore,
    score_str: `BAR ${barcaScore} - ${rmaScore} RMA`,
    barca_goals: barcaGoals,
    rma_goals: rmaGoals,
  };
}

class SlidingFrameBuffer {
  constructor(chunkSize = 400, prefetchThreshold = 120, maxCachedFrames = 3000) {
    this.chunkSize = chunkSize;
    this.prefetchThreshold = prefetchThreshold;
    this.maxCachedFrames = maxCachedFrames;
    this.cache = {};
    this.pendingChunks = new Set();
    this.maxAvailableFrame = 0;
  }

  getMaxAvailableFrame() {
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    const stateFrames = state && typeof state.n_frames === "number" && state.n_frames > 0 ? state.n_frames : 0;
    return Math.max(this.maxAvailableFrame || 0, stateFrames);
  }

  loadChunk(startFrame, framesDict) {
    if (!framesDict) return;
    for (const [fiStr, fObj] of Object.entries(framesDict)) {
      const fi = parseInt(fiStr, 10);
      this.cache[fi] = fObj;
    }
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    if (state) {
      if (!state.frames) state.frames = {};
      Object.assign(state.frames, framesDict);
    }
    const curF = (typeof window.currentFrame === "number") ? window.currentFrame : ((typeof currentFrame === "number") ? currentFrame : startFrame);
    this.prune(curF);
  }

  needsPrefetch(frameIdx) {
    const maxAvail = this.getMaxAvailableFrame();
    if (maxAvail <= 0) return false;
    if (!this.cache[frameIdx]) {
      return frameIdx < maxAvail;
    }
    const lookaheadTarget = frameIdx + this.prefetchThreshold + 1;
    if (lookaheadTarget >= maxAvail) {
      return !this.cache[maxAvail - 1];
    }
    return !this.cache[lookaheadTarget];
  }

  getNearestFrameObj(frameIdx) {
    if (this.cache[frameIdx]) {
      return this.cache[frameIdx];
    }
    for (let delta = 1; delta <= 15; delta++) {
      if (this.cache[frameIdx + delta]) return this.cache[frameIdx + delta];
      if (frameIdx - delta >= 0 && this.cache[frameIdx - delta]) return this.cache[frameIdx - delta];
    }
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    if (state && state.frames) {
      if (state.frames[frameIdx]) return state.frames[frameIdx];
      for (let delta = 1; delta <= 15; delta++) {
        if (state.frames[frameIdx + delta]) return state.frames[frameIdx + delta];
        if (frameIdx - delta >= 0 && state.frames[frameIdx - delta]) return state.frames[frameIdx - delta];
      }
    }
    const fps = (state && state.fps) || 25.0;
    return { players: [], ball: null, clock: formatMatchClock(frameIdx, fps) };
  }

  prune(playhead) {
    const keys = Object.keys(this.cache).map(Number);
    if (keys.length <= this.maxCachedFrames) return;
    const excess = keys.length - this.maxCachedFrames;
    keys.sort((a, b) => Math.abs(b - playhead) - Math.abs(a - playhead));
    const state = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
    for (let i = 0; i < excess; i++) {
      delete this.cache[keys[i]];
      if (state && state.frames) {
        delete state.frames[keys[i]];
      }
    }
  }

  async fetchChunk(startFrame, count = this.chunkSize) {
    const s = Math.max(0, startFrame);
    if (this.pendingChunks.has(s)) return;
    this.pendingChunks.add(s);
    try {
      const res = await fetch(`/api/match-center/frames-window?start=${s}&count=${count}`);
      if (!res.ok) return;
      const data = await res.json();
      if (data && data.ok) {
        if (typeof data.max_available_frame === "number") {
          this.maxAvailableFrame = data.max_available_frame;
        }
        this.loadChunk(s, data.frames || {});
      }
    } catch (err) {
      console.warn(`[FRAME_BUFFER] Fetch failed for chunk ${s}:`, err);
    } finally {
      this.pendingChunks.delete(s);
    }
  }

  onPlayheadMove(frameIdx) {
    const maxAvail = this.getMaxAvailableFrame();
    if (this.needsPrefetch(frameIdx)) {
      const lookaheadTarget = frameIdx + this.prefetchThreshold + 1;
      const chunkStart = Math.floor(lookaheadTarget / this.chunkSize) * this.chunkSize;
      if (chunkStart < maxAvail && !this.pendingChunks.has(chunkStart)) {
        this.fetchChunk(chunkStart, this.chunkSize);
      }
    }
  }

  async onScrub(frameIdx) {
    const chunkStart = Math.max(0, Math.floor(frameIdx / this.chunkSize) * this.chunkSize);
    if (!this.cache[frameIdx] && !this.pendingChunks.has(chunkStart)) {
      await this.fetchChunk(chunkStart, this.chunkSize);
      const curF = (typeof window.currentFrame === "number") ? window.currentFrame : currentFrame;
      if (Math.abs(curF - frameIdx) < this.chunkSize) {
        if (typeof setFrame === "function") {
          setFrame(curF, false);
        }
      }
    }
  }
}

const FRAME_BUFFER = new SlidingFrameBuffer(400, 120, 3000);
window.FRAME_BUFFER = FRAME_BUFFER;

function setupTracking100mProgressMonitor() {
  const pill = document.getElementById("tracking100mPill");
  if (!pill) return;

  async function updateProgress() {
    try {
      const res = await fetch("/api/tracking/100m-progress");
      if (!res.ok) return;
      const data = await res.json();
      if (!data || !data.ok) return;

      if (window.FRAME_BUFFER && typeof data.processed_frames === "number") {
        window.FRAME_BUFFER.maxAvailableFrame = Math.max(
          window.FRAME_BUFFER.maxAvailableFrame || 0,
          data.processed_frames
        );
      }

      pill.style.display = "inline-flex";

      if (data.is_running) {
        pill.className = "pill pill-tracking running";
        const fpsStr = data.fps > 0 ? ` · ${data.fps.toFixed(1)} FPS` : "";
        pill.textContent = `⚡ 100m: ${data.percent.toFixed(1)}%${fpsStr}`;
        pill.title = `Đang chạy GPU Tracking: ${data.processed_frames.toLocaleString()}/${data.total_frames.toLocaleString()} frames (${data.percent}%) · ETA: ${data.eta_formatted}`;
      } else if (data.processed_frames >= data.total_frames && data.total_frames > 0) {
        pill.className = "pill pill-tracking completed";
        pill.textContent = `✓ 100m: 100% (${data.total_frames.toLocaleString()}f)`;
        pill.title = "Đã hoàn thành tracking toàn bộ 100 phút.";
      } else {
        pill.className = "pill pill-tracking";
        pill.textContent = `⚡ 100m: ${data.processed_frames.toLocaleString()}f (${data.percent.toFixed(1)}%)`;
        pill.title = `Trạng thái: Sẵn sàng (${data.processed_frames.toLocaleString()}/${data.total_frames.toLocaleString()} frames). Click để làm mới.`;
      }
    } catch (err) {
      // Silent catch on network hiccups
    }
  }

  pill.addEventListener("click", updateProgress);
  updateProgress();
  setInterval(updateProgress, 2500);
}

// --------------------------------------------------------------------------
// 1. INITIALIZATION & STATE LOADING
// --------------------------------------------------------------------------
function setGlobalUiState(kind, message, retryFn) {
  const banner = document.getElementById("appGlobalStateBanner");
  if (!banner) return;
  if (!kind || kind === "clear") {
    banner.style.display = "none";
    banner.className = "app-state-banner";
    banner.innerHTML = "";
    return;
  }
  banner.style.display = "flex";
  banner.className = `app-state-banner ${kind}`;
  banner.innerHTML = "";
  const msgSpan = document.createElement("span");
  msgSpan.textContent = message || "";
  banner.appendChild(msgSpan);
  if (typeof retryFn === "function") {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-chip";
    btn.textContent = "Thử lại";
    btn.addEventListener("click", retryFn);
    banner.appendChild(btn);
  }
}

function setupSplashAndDrawerShell() {
  const splash = document.getElementById("barcaWelcomeSplash");
  const btnEnter = document.getElementById("btnEnterBarcaStudio");
  const btnOpenSplash = document.getElementById("btnOpenWelcomeSplash");
  const firstTab = document.getElementById("navTabMatchCenter");

  const closeSplash = () => {
    if (!splash || splash.classList.contains("splash-hidden")) return;
    splash.classList.add("splash-hidden");
    setTimeout(() => {
      window.dispatchEvent(new Event("resize"));
      if (firstTab) firstTab.focus({ preventScroll: true });
    }, 120);
  };

  if (btnEnter) {
    btnEnter.addEventListener("click", closeSplash);
  }
  if (btnOpenSplash && splash) {
    btnOpenSplash.addEventListener("click", () => {
      splash.classList.remove("splash-hidden");
      if (btnEnter) setTimeout(() => btnEnter.focus({ preventScroll: true }), 40);
    });
  }

  const sidebar = document.getElementById("sportySidebar");
  const backdrop = document.getElementById("sportyDrawerBackdrop");
  const btnMenuOpen = document.getElementById("btnMobileMenuToggle");
  const btnMenuClose = document.getElementById("btnCloseMobileMenu");

  const setDrawerOpen = (open) => {
    if (!sidebar || !backdrop) return;
    sidebar.classList.toggle("is-drawer-open", open);
    backdrop.classList.toggle("is-open", open);
    if (btnMenuOpen) btnMenuOpen.setAttribute("aria-expanded", open ? "true" : "false");
    if (open && btnMenuClose) {
      setTimeout(() => btnMenuClose.focus({ preventScroll: true }), 40);
    }
  };

  if (btnMenuOpen) btnMenuOpen.addEventListener("click", () => setDrawerOpen(true));
  if (btnMenuClose) {
    btnMenuClose.addEventListener("click", () => {
      setDrawerOpen(false);
      if (btnMenuOpen) btnMenuOpen.focus({ preventScroll: true });
    });
  }
  if (backdrop) {
    backdrop.addEventListener("click", () => setDrawerOpen(false));
  }

  document.querySelectorAll(".nav-tab").forEach((tabBtn) => {
    tabBtn.addEventListener("click", () => {
      if (window.innerWidth <= 1080) setDrawerOpen(false);
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (sidebar && sidebar.classList.contains("is-drawer-open")) {
      setDrawerOpen(false);
      if (btnMenuOpen) btnMenuOpen.focus({ preventScroll: true });
      return;
    }
    if (splash && !splash.classList.contains("splash-hidden")) {
      closeSplash();
    }
  });

  const wireProxy = (proxyId, targetId) => {
    const proxyEl = document.getElementById(proxyId);
    if (!proxyEl) return;
    proxyEl.addEventListener("click", () => {
      const targetEl = document.getElementById(targetId);
      if (targetEl) targetEl.click();
      if (window.innerWidth <= 1080) setDrawerOpen(false);
    });
  };
  wireProxy("btnSidebarQuickDrawer", "btnToggleClassicDrawer");
  wireProxy("btnSidebarQuickHotspot", "btnJumpExposed");
  ["btnToggleTactiOverlay", "btnRunPipelineTop"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("click", () => {
        if (window.innerWidth <= 1080) setDrawerOpen(false);
      });
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  setupSplashAndDrawerShell();
  setupTabs();
  setupToolbarToggles();
  setupPlaybackControls();
  setupLineupControls();
  setupFreezeFrameStudio();
  setupCalibrationAndCutter();
  setupMu90mStudio();
  setupTactiVisionStudio();
  setupTracking100mProgressMonitor();
  await reloadState();
  await loadMu90mData();
});

async function reloadState() {
  setGlobalUiState("loading", "Đang tải dữ liệu trận đấu FC Barcelona vs Real Madrid...");
  try {
    const res = await fetch("/api/state");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    APP_STATE = await res.json();
    window.APP_STATE = APP_STATE;
    if (APP_STATE && APP_STATE.frames && window.FRAME_BUFFER) {
      window.FRAME_BUFFER.loadChunk(0, APP_STATE.frames);
    }
    setGlobalUiState("clear");
    hydrateUI();
  } catch (err) {
    console.error("Failed to load /api/state:", err);
    setGlobalUiState("error", "Không thể kết nối máy chủ phân tích (/api/state). Kiểm tra kết nối và thử lại.", reloadState);
  }
}

function hydrateUI() {
  if (!APP_STATE) return;

  // 1. Hardware & Header Badges
  const devPill = document.getElementById("devicePill");
  if (APP_STATE.device && devPill) {
    devPill.textContent = `${APP_STATE.device.name}${APP_STATE.device.fp16 ? " · FP16" : ""}`;
  }
  const formBadge = document.getElementById("muFormationBadge");
  if (formBadge) formBadge.textContent = APP_STATE.config.mu_formation;
  const activeVidEl = document.getElementById("activeVideoLabel");
  if (activeVidEl) activeVidEl.textContent = APP_STATE.config.video_name || "No Video";

  const formSel = document.getElementById("selectFormation");
  if (formSel && APP_STATE.formations && APP_STATE.formations.length) {
    const curVal = APP_STATE.config.mu_formation || formSel.value;
    formSel.innerHTML = APP_STATE.formations.map((f) => `<option value="${f}">${f}</option>`).join("");
    formSel.value = curVal;
  }
  const periodSel = document.getElementById("selectMatchPeriod");
  if (periodSel) {
    const rallies = APP_STATE.rallies_catalog || [];
    const seamless = APP_STATE.seamless_clips || [];
    const curPeriod = APP_STATE.config.match_period || "full_match";
    let pHtml = `
      <optgroup label="VIDEO GỐC TOÀN TRẬN ĐẤU (100 PHÚT)">
        <option value="full_match" ${curPeriod === 'full_match' ? 'selected' : ''}>Full Match 100 Phút (Barça vs Real Madrid · Tactical Cam)</option>
      </optgroup>
    `;
    if (seamless.length) {
      pHtml += `<optgroup label="PHA BÓNG LIỀN MẠCH &amp; BÀN THẮNG (35s-42s)">`;
      seamless.forEach((s) => {
        pHtml += `<option value="${s.id}">${s.title}</option>`;
      });
      pHtml += `</optgroup>`;
    }
    pHtml += `
      <optgroup label="CHẾ ĐỘ TOÀN TRẬN &amp; HIỆP ĐẤU">
        <option value="full_90m">Toàn trận 90 Phút (${rallies.length || 27} Pha bóng sống · 1'–90+5')</option>
        <option value="h1_full">Toàn bộ Hiệp 1 (1'–45+5')</option>
        <option value="h2_full">Toàn bộ Hiệp 2 (46'–90+5' · Thay người 30', 74', 86')</option>
        <option value="custom_clip">Clip Cắt Tùy chỉnh (Custom Clip)</option>
      </optgroup>
    `;
    if (rallies.length) {
      pHtml += `<optgroup label="Từng Pha bóng sống (Tactical Rallies)">`;
      rallies.forEach((r) => {
        pHtml += `<option value="rally_${r.rally_id}">[${r.half} · ${r.clock_str}] #${r.rally_id}: ${r.title}</option>`;
      });
      pHtml += `</optgroup>`;
    }
    periodSel.innerHTML = pHtml;
    periodSel.value = curPeriod;
  }
  renderSeamlessChips();
  renderMuSquadDeck();
  document.getElementById("selectDefends").value = APP_STATE.config.mu_defends;
  document.getElementById("selectKitMode").value = APP_STATE.config.kit_mode;

  // 2. Scrubber range
  const maxF = Math.max(0, (APP_STATE.n_frames || 1) - 1);
  if (window.FRAME_BUFFER && typeof APP_STATE.n_frames === "number" && APP_STATE.n_frames > 0) {
    window.FRAME_BUFFER.maxAvailableFrame = APP_STATE.n_frames;
  }
  const slider = document.getElementById("frameSlider");
  if (currentFrame === 0 && maxF >= 30) {
    currentFrame = 28;
  }
  if (slider) {
    slider.max = maxF;
    if (currentFrame > maxF) currentFrame = 0;
    slider.value = currentFrame;
  }
  const maxFEl = document.getElementById("maxFrameLabel");
  if (maxFEl) maxFEl.textContent = maxF;

  // 3. Video player
  const vid = document.getElementById("mainVideoPlayer");
  const dlLink = document.getElementById("downloadVideoLink");
  if (APP_STATE.rendered_video_url && vid) {
    if (vid.getAttribute("data-src") !== APP_STATE.rendered_video_url) {
      vid.src = APP_STATE.rendered_video_url;
      vid.setAttribute("data-src", APP_STATE.rendered_video_url);
      vid.addEventListener(
        "loadedmetadata",
        () => {
          _syncingFromCode = true;
          vid.currentTime = currentFrame / (APP_STATE.fps || 25.0);
          setTimeout(() => {
            _syncingFromCode = false;
            renderTactiVideoOverlay(currentFrame);
          }, 60);
        },
        { once: true }
      );
    }
    if (dlLink) dlLink.href = APP_STATE.rendered_video_url;
  }

  // 4. Populate Left Lineup + Sofascore Ratings
  renderPlayerLineup();

  // 5. Populate Right 5-Channels & Heatmap Selector
  renderFiveChannels();
  populateHeatmapSelector();

  // 6. Populate Freeze-Frame Spotlight Selector
  populateFreezeFrameSelectors();

  // 7. Populate Calibration & Video Dropdowns
  populateCalibrationTab();

  // 8. Render Current Frame on 2D SVG Pitch, Scoreboard & Momentum Wave
  setFrame(currentFrame, false);
}

// --------------------------------------------------------------------------
// 2. NAVIGATION TABS & LAYER TOGGLES
// --------------------------------------------------------------------------
function setupTabs() {
  const buttons = document.querySelectorAll(".nav-tab");
  buttons.forEach((btn) => {
    btn.addEventListener("click", () => {
      buttons.forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-section").forEach((s) => s.classList.remove("active"));
      btn.classList.add("active");
      const targetId = btn.getAttribute("data-tab");
      const targetEl = document.getElementById(targetId);
      if (targetEl) targetEl.classList.add("active");
      if (targetId === "tab-mu-90m") {
        renderMu90mStudio();
      } else if (targetId === "tab-match-center") {
        renderPitchSvg(currentFrame);
        renderTactiVideoOverlay(currentFrame);
      }
      if (targetId === "tab-calibration") {
        refreshCalibrationImage();
      }
    });
  });
}

function setupToolbarToggles() {
  document.querySelectorAll(".btn-chip[data-layer]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const layer = btn.getAttribute("data-layer");
      LAYERS[layer] = !LAYERS[layer];
      btn.classList.toggle("active", LAYERS[layer]);
      renderPitchSvg(currentFrame);
    });
  });

  // Jump to frame with maximum FC Barcelona Midfield Gap exposure
  document.getElementById("btnJumpExposed").addEventListener("click", () => {
    if (!APP_STATE || !APP_STATE.timeline || !APP_STATE.timeline.length) return;
    let bestF = 0;
    let maxGap = -1;
    APP_STATE.timeline.forEach((t) => {
      if (t.mu && t.mu.def_mid_gap_m > maxGap) {
        maxGap = t.mu.def_mid_gap_m;
        bestF = t.frame_idx;
      }
    });
    setFrame(bestF, true);
  });

  // Quick capture Freeze-Frame at current frame and switch to Tab 2
  document.getElementById("btnQuickFreeze").addEventListener("click", async () => {
    document.getElementById("freezeFrameInput").value = currentFrame;
    document.querySelector('.nav-tab[data-tab="tab-freeze-frame"]').click();
    await triggerFreezeFrameRender();
  });
}

// --------------------------------------------------------------------------
// 3. FRAME SCRUBBING, PLAYBACK & MOMENTUM WAVE (BI-DIRECTIONAL VIDEO <-> SVG SYNC)
// --------------------------------------------------------------------------
let _syncingFromCode = false;

function setupPlaybackControls() {
  const slider = document.getElementById("frameSlider");
  const btnPlay = document.getElementById("btnPlayPause");
  const speedSel = document.getElementById("playbackSpeed");
  const vid = document.getElementById("mainVideoPlayer");

  slider.addEventListener("input", (e) => {
    setFrame(parseInt(e.target.value, 10), true);
  });

  btnPlay.addEventListener("click", () => {
    if (isPlaying) {
      stopPlayback();
    } else {
      startPlayback();
    }
  });

  speedSel.addEventListener("change", () => {
    vid.playbackRate = parseFloat(speedSel.value);
    if (isPlaying) {
      stopPlayback();
      startPlayback();
    }
  });

  // 1.1 Bi-directional HTML5 Video <-> 2D SVG Pitch Synchronization
  if (vid) {
    vid.addEventListener("timeupdate", () => {
      if (_syncingFromCode || !APP_STATE) return;
      const fps = APP_STATE.fps || 25.0;
      const vFrame = Math.round(vid.currentTime * fps);
      if (Math.abs(vFrame - currentFrame) >= 1) {
        setFrame(vFrame, false);
      }
    });
    vid.addEventListener("seeking", () => {
      if (_syncingFromCode || !APP_STATE) return;
      const fps = APP_STATE.fps || 25.0;
      setFrame(Math.round(vid.currentTime * fps), false);
    });
    vid.addEventListener("play", () => {
      if (!isPlaying) {
        isPlaying = true;
        document.getElementById("btnPlayPause").textContent = "Tạm dừng";
      }
    });
    vid.addEventListener("pause", () => {
      if (isPlaying && !playTimer) {
        isPlaying = false;
        document.getElementById("btnPlayPause").textContent = "Phát";
      }
    });
    vid.addEventListener("ended", () => {
      stopPlayback();
    });
  }

  // Click or drag on Sofascore Momentum Wave Canvas
  const canvas = document.getElementById("momentumCanvas");
  const jumpFromCanvas = (evt) => {
    if (!APP_STATE || !APP_STATE.n_frames) return;
    const rect = canvas.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (evt.clientX - rect.left) / rect.width));
    const targetF = Math.round(frac * (APP_STATE.n_frames - 1));
    setFrame(targetF, true);
  };
  let draggingWave = false;
  canvas.addEventListener("mousedown", (e) => {
    draggingWave = true;
    jumpFromCanvas(e);
  });
  window.addEventListener("mousemove", (e) => {
    if (draggingWave) jumpFromCanvas(e);
  });
  window.addEventListener("mouseup", () => {
    draggingWave = false;
  });
}

function startPlayback() {
  if (!APP_STATE || !APP_STATE.n_frames) return;
  isPlaying = true;
  document.getElementById("btnPlayPause").textContent = "Tạm dừng";
  const fps = APP_STATE.fps || 25.0;
  const speed = parseFloat(document.getElementById("playbackSpeed").value || "1");
  const intervalMs = Math.max(16, Math.round(1000 / (fps * speed)));

  const vid = document.getElementById("mainVideoPlayer");
  if (vid && vid.src) {
    _syncingFromCode = true;
    vid.playbackRate = speed;
    vid.currentTime = currentFrame / fps;
    vid.play().catch(() => {});
    setTimeout(() => {
      _syncingFromCode = false;
    }, 60);
  }

  if (playTimer) clearInterval(playTimer);
  let animActive = true;
  function _smoothAnimLoop() {
    if (isPlaying && animActive) {
      if (vid && !vid.paused && !vid.ended && vid.readyState >= 2) {
        const vf = Math.round(vid.currentTime * (APP_STATE.fps || 25.0));
        const totalFrames =
          APP_STATE && typeof APP_STATE.n_frames === "number" && APP_STATE.n_frames > 0
            ? APP_STATE.n_frames
            : Infinity;
        if (vf !== currentFrame && vf < totalFrames) {
          setFrame(vf, false);
        }
      }
      requestAnimationFrame(_smoothAnimLoop);
    }
  }
  requestAnimationFrame(_smoothAnimLoop);
}

function stopPlayback() {
  isPlaying = false;
  document.getElementById("btnPlayPause").textContent = "Phát";
  if (playTimer) {
    clearInterval(playTimer);
    playTimer = null;
  }
  const vid = document.getElementById("mainVideoPlayer");
  if (vid && !vid.paused) vid.pause();
}

function setFrame(frameIdx, syncVideoElement = false) {
  if (!APP_STATE) return;
  const maxF = Math.max(0, (APP_STATE.n_frames || 1) - 1);
  currentFrame = Math.max(0, Math.min(maxF, frameIdx));
  window.currentFrame = currentFrame;
  document.getElementById("frameSlider").value = currentFrame;

  const fps = APP_STATE.fps || 25.0;
  const sec = currentFrame / fps;
  const fObj = _getNearestFrameObj(currentFrame);
  const clk = computeLiveScoreAndClock(currentFrame, fObj, fps);

  // 1.2 Dynamic Match Clock & Live Scoreboard Update (khớp 100% thực tế & thanh kéo thời gian)
  const rTitle = clk.rally_title ? ` · ${clk.rally_title}` : "";
  document.getElementById("clockDisplay").innerHTML =
    `<span style="color:var(--sofa-green);">${clk.half} · ${clk.clock_str}'</span> <span style="font-size:12px;color:var(--text-secondary);">(${rTitle} · F:${currentFrame}/${maxF})</span>`;

  const scoreEl = document.getElementById("liveScoreDisplay");
  if (scoreEl) {
    scoreEl.textContent = `${clk.barca_score} - ${clk.rma_score}`;
  }
  const scorersEl = document.getElementById("liveScorersDisplay");
  if (scorersEl) {
    const barcaStr = clk.barca_goals.length ? `BAR: ${clk.barca_goals.join(", ")}` : "BAR: Chưa ghi bàn";
    const rmaStr = clk.rma_goals.length ? `RMA: ${clk.rma_goals.join(", ")}` : "RMA: Chưa ghi bàn";
    scorersEl.innerHTML = `${barcaStr} &nbsp;|&nbsp; ${rmaStr}`;
  }
  const tactiClkEl = document.getElementById("tactiClockText");
  if (tactiClkEl) tactiClkEl.textContent = clk.clock_str;
  const tactiScEl = document.getElementById("tactiScoreText");
  if (tactiScEl) tactiScEl.textContent = `${clk.rma_score} - ${clk.barca_score}`;

  if (syncVideoElement) {
    const vid = document.getElementById("mainVideoPlayer");
    if (vid && vid.readyState >= 1) {
      _syncingFromCode = true;
      vid.currentTime = sec;
      setTimeout(() => {
        _syncingFromCode = false;
      }, 45);
    }
  }

  if (window.FRAME_BUFFER) {
    if (syncVideoElement) {
      window.FRAME_BUFFER.onScrub(currentFrame);
    } else {
      window.FRAME_BUFFER.onPlayheadMove(currentFrame);
    }
  }

  renderPitchSvg(currentFrame);
  updateScoreboardAndH2H(currentFrame);
  drawMomentumWave();
  renderTactiVisionCommandCenter(currentFrame);
}

// --------------------------------------------------------------------------
// 4. INTERACTIVE 2D VECTOR SVG PITCH (105x68m OLD TRAFFORD)
// --------------------------------------------------------------------------
function convexHull(points) {
  if (!points || points.length < 3) return [];
  const pts = points.slice().sort((a, b) => (a[0] === b[0] ? a[1] - b[1] : a[0] - b[0]));
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [];
  for (const p of pts) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) {
      lower.pop();
    }
    lower.push(p);
  }
  const upper = [];
  for (let i = pts.length - 1; i >= 0; i--) {
    const p = pts[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) {
      upper.pop();
    }
    upper.push(p);
  }
  upper.pop();
  lower.pop();
  return lower.concat(upper);
}

function renderPitchSvg(frameIdx) {
  const svg = document.getElementById("pitchSvg");
  if (!svg || !APP_STATE) return;

  const L = 105.0;
  const W = 68.0;
  const fData = _getNearestFrameObj(frameIdx);

  let html = "";

  // 1. Grass Stripes (14 stripes across 105m)
  html += `<rect x="-4" y="-4" width="113" height="76" fill="#17381b" />`;
  const nStripes = 14;
  for (let i = 0; i < nStripes; i++) {
    const x0 = (i * L) / nStripes;
    const sw = L / nStripes;
    const col = i % 2 === 0 ? "#1e4622" : "#193c1d";
    html += `<rect x="${x0.toFixed(2)}" y="0" width="${sw.toFixed(2)}" height="${W}" fill="${col}" />`;
  }

  // 2. 5 Vertical Channels (Half-Spaces) & 3 Horizontal Zones
  if (LAYERS.channels) {
    const chY = [13.84, 24.84, 43.16, 54.16];
    // Subtle highlight in the two Half-Space corridors (13.84..24.84 and 43.16..54.16)
    html += `<rect x="0" y="13.84" width="105" height="11.0" fill="rgba(255, 229, 0, 0.04)" />`;
    html += `<rect x="0" y="43.16" width="105" height="11.0" fill="rgba(255, 229, 0, 0.04)" />`;
    chY.forEach((y) => {
      html += `<line x1="0" y1="${y}" x2="105" y2="${y}" stroke="rgba(255,255,255,0.16)" stroke-width="0.22" stroke-dasharray="1.2,1.2" />`;
    });
    [35.0, 70.0].forEach((x) => {
      html += `<line x1="${x}" y1="0" x2="${x}" y2="68" stroke="rgba(255,255,255,0.14)" stroke-width="0.22" stroke-dasharray="1.2,1.2" />`;
    });
    html += `<text x="52.5" y="19.8" fill="rgba(255,229,0,0.28)" font-size="1.9" font-weight="700" text-anchor="middle">LEFT HALF-SPACE</text>`;
    html += `<text x="52.5" y="49.2" fill="rgba(255,229,0,0.28)" font-size="1.9" font-weight="700" text-anchor="middle">RIGHT HALF-SPACE</text>`;
  }

  // 2B. PHASE 3.3: SOCCERACTION EXPECTED THREAT (xT 16x12 VALUE SURFACE)
  if (LAYERS.xt_grid && APP_STATE.passing_xt && APP_STATE.passing_xt.base_xt_grid) {
    const xtMat = APP_STATE.passing_xt.mu_xt_grid || APP_STATE.passing_xt.base_xt_grid;
    const baseMat = APP_STATE.passing_xt.base_xt_grid;
    const ny = xtMat.length;
    const nx = ny ? xtMat[0].length : 0;
    if (ny > 0 && nx > 0) {
      const cw = L / nx;
      const ch = W / ny;
      for (let r = 0; r < ny; r++) {
        for (let c = 0; c < nx; c++) {
          const val = xtMat[r][c] || 0;
          const bVal = baseMat[r][c] || 0;
          const normV = Math.min(1, Math.pow(val / 0.22, 0.62));
          if (normV > 0.04) {
            const red = Math.round(180 + 75 * normV);
            const green = Math.round(Math.max(15, 165 * (1 - normV * 0.78)));
            const alpha = (0.06 + 0.42 * normV).toFixed(2);
            const x0 = (c * cw).toFixed(2);
            const y0 = (r * ch).toFixed(2);
            html += `<rect x="${x0}" y="${y0}" width="${cw.toFixed(2)}" height="${ch.toFixed(2)}" fill="rgba(${red},${green},20,${alpha})" stroke="rgba(255,255,255,0.06)" stroke-width="0.1" />`;
            if (bVal >= 0.032 || c >= 11) {
              const tx = (c * cw + cw / 2).toFixed(2);
              const ty = (r * ch + ch / 2 + 0.45).toFixed(2);
              html += `<text x="${tx}" y="${ty}" fill="rgba(255,245,200,0.65)" font-size="1.15" font-weight="700" text-anchor="middle">${bVal.toFixed(2)}</text>`;
            }
          }
        }
      }
    }
  }

  // 3. Official Spotify Camp Nou Pitch Lines (105x68m)
  const lc = "rgba(240,244,248,0.85)";
  const lw = "0.35";
  html += `
    <rect x="0" y="0" width="105" height="68" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <line x1="52.5" y1="0" x2="52.5" y2="68" stroke="${lc}" stroke-width="${lw}" />
    <circle cx="52.5" cy="34" r="9.15" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <circle cx="52.5" cy="34" r="0.45" fill="${lc}" />
    <!-- Left 16m50 & 5m50 -->
    <rect x="0" y="13.84" width="16.5" height="40.32" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <rect x="0" y="24.84" width="5.5" height="18.32" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <circle cx="11.0" cy="34" r="0.4" fill="${lc}" />
    <path d="M 16.5 26.69 A 9.15 9.15 0 0 1 16.5 41.31" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <!-- Right 16m50 & 5m50 -->
    <rect x="88.5" y="13.84" width="16.5" height="40.32" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <rect x="99.5" y="24.84" width="5.5" height="18.32" fill="none" stroke="${lc}" stroke-width="${lw}" />
    <circle cx="94.0" cy="34" r="0.4" fill="${lc}" />
    <path d="M 88.5 26.69 A 9.15 9.15 0 0 0 88.5 41.31" fill="none" stroke="${lc}" stroke-width="${lw}" />
  `;

  // 4. Team Convex Hulls
  if (LAYERS.hull && fData.players.length) {
    [1, 0].forEach((teamId) => {
      const outfield = fData.players
        .filter((p) => p.team === teamId && p.role === "player")
        .map((p) => [p.x, p.y]);
      const hull = convexHull(outfield);
      if (hull.length >= 3) {
        const ptsStr = hull.map((pt) => `${pt[0]},${pt[1]}`).join(" ");
        const fillCol = teamId === 0 ? "rgba(218, 41, 28, 0.16)" : "rgba(0, 190, 255, 0.14)";
        const strokeCol = teamId === 0 ? "rgba(218, 41, 28, 0.7)" : "rgba(0, 190, 255, 0.65)";
        html += `<polygon points="${ptsStr}" fill="${fillCol}" stroke="${strokeCol}" stroke-width="0.35" />`;
      }
    });
  }

  // 5. MU Midfield Gap Danger Polygon & 3-Line Formation Links
  if (fData.mu_lines) {
    const ml = fData.mu_lines;
    if (LAYERS.gap && ml.gap_poly && ml.gap_poly.length >= 3) {
      const gapPts = ml.gap_poly.map((p) => `${p[0]},${p[1]}`).join(" ");
      const gapFill = ml.exposed ? "rgba(255, 45, 75, 0.30)" : "rgba(255, 195, 0, 0.15)";
      const gapStroke = ml.exposed ? "#ff3b5c" : "#ffb800";
      html += `<polygon points="${gapPts}" fill="${gapFill}" stroke="${gapStroke}" stroke-width="0.3" stroke-dasharray="0.9,0.7" />`;
    }
    if (LAYERS.links) {
      const drawLineChain = (pts, col, glow) => {
        if (!pts || pts.length < 2) return;
        const polyStr = pts.map((p) => `${p[0]},${p[1]}`).join(" ");
        html += `<polyline points="${polyStr}" fill="none" stroke="${glow}" stroke-width="0.95" stroke-linecap="round" stroke-linejoin="round" opacity="0.65" />`;
        html += `<polyline points="${polyStr}" fill="none" stroke="${col}" stroke-width="0.45" stroke-linecap="round" stroke-linejoin="round" />`;
        // Distance labels between adjacent line teammates
        for (let i = 0; i < pts.length - 1; i++) {
          const dx = pts[i + 1][0] - pts[i][0];
          const dy = pts[i + 1][1] - pts[i][1];
          const dist = Math.hypot(dx, dy).toFixed(1);
          const mx = ((pts[i][0] + pts[i + 1][0]) / 2).toFixed(2);
          const my = ((pts[i][1] + pts[i + 1][1]) / 2).toFixed(2);
          html += `
            <rect x="${mx - 2.6}" y="${my - 1.1}" width="5.2" height="2.0" rx="0.4" fill="rgba(13,17,23,0.85)" />
            <text x="${mx}" y="${ parseFloat(my) + 0.35 }" fill="#fff" font-size="1.25" font-weight="700" text-anchor="middle">${dist}m</text>
          `;
        }
      };
      drawLineChain(ml.def_line, "#ff3b30", "#ffe500");
      drawLineChain(ml.mid_line, "#ffe500", "#ffffff");
      drawLineChain(ml.att_line, "#ffffff", "#da291c");
    }
  }

  // 5B. PHASE 3.2: MPLSOCCER PASSING & TEAMMATE PROXIMITY NETWORK (FULL MATCH / PERIOD)
  if (LAYERS.pass_net && APP_STATE.passing_xt) {
    const pEdges = APP_STATE.passing_xt.edges || [];
    const pNodes = APP_STATE.passing_xt.nodes || [];
    pEdges.forEach((e) => {
      const w = e.weight || 0.25;
      const isHl = selectedTrackId !== null && (e.source === selectedTrackId || e.target === selectedTrackId);
      const sw = ((0.22 + 0.95 * w) * (isHl ? 1.35 : 1.0)).toFixed(2);
      const op = Math.min(0.92, (0.22 + 0.58 * w) * (isHl ? 1.3 : 1.0)).toFixed(2);
      const col = isHl ? "#00f5d4" : w >= 0.55 ? "#ffe500" : "#7dd3fc";
      html += `<line x1="${e.x1}" y1="${e.y1}" x2="${e.x2}" y2="${e.y2}" stroke="${col}" stroke-width="${sw}" stroke-opacity="${op}" stroke-linecap="round" />`;
    });
    // Subtle average tactical anchor rings for the full-match passing network nodes
    pNodes.forEach((n) => {
      const nr = (1.1 + Math.min(1.1, (n.xt_total || 0.1) * 1.4)).toFixed(2);
      html += `<circle cx="${n.x}" cy="${n.y}" r="${nr}" fill="rgba(255, 229, 0, 0.14)" stroke="rgba(255, 229, 0, 0.48)" stroke-width="0.22" stroke-dasharray="0.4,0.3" />`;
    });
  }

  // 6. Player Movement Trails (last 25 frames)
  if (LAYERS.trails && APP_STATE.frames) {
    const trailLen = 25;
    const startF = Math.max(0, frameIdx - trailLen);
    const pathsByTid = {};
    for (let f = startF; f <= frameIdx; f++) {
      const fd = APP_STATE.frames[f];
      if (!fd) continue;
      fd.players.forEach((p) => {
        if (!pathsByTid[p.id]) pathsByTid[p.id] = { team: p.team, pts: [] };
        pathsByTid[p.id].pts.push(`${p.x},${p.y}`);
      });
    }
    Object.values(pathsByTid).forEach((tObj) => {
      if (tObj.pts.length >= 2) {
        const col = tObj.team === 0 ? "rgba(255, 80, 70, 0.55)" : tObj.team === 1 ? "rgba(0, 190, 255, 0.45)" : "rgba(255,230,0,0.3)";
        html += `<polyline points="${tObj.pts.join(" ")}" fill="none" stroke="${col}" stroke-width="0.32" />`;
      }
    });
  }

  // 7. Players & Referees
  fData.players.forEach((p) => {
    if (p.role === "referee" || p.team === -1) {
      html += `<polygon points="${p.x},${p.y - 1.3} ${p.x + 1.3},${p.y} ${p.x},${p.y + 1.3} ${p.x - 1.3},${p.y}" fill="#ffe500" stroke="#000" stroke-width="0.2" />`;
      return;
    }
    const isMU = p.team === 0;
    const isSelected = selectedTrackId === p.id;
    const r = isMU ? 1.65 : 1.45;
    const fill = isMU ? "#da291c" : "#00a8e8";
    const stroke = isSelected ? "#ffe500" : "#ffffff";
    const sw = isSelected ? "0.55" : "0.32";

    if (isSelected) {
      html += `<circle cx="${p.x}" cy="${p.y}" r="${r + 1.1}" fill="none" stroke="#ffe500" stroke-width="0.35" stroke-dasharray="0.6,0.5" />`;
    }
    html += `
      <g class="svg-player-node" data-tid="${p.id}" style="cursor:pointer;">
        <circle cx="${p.x}" cy="${p.y}" r="${r}" fill="${fill}" stroke="${stroke}" stroke-width="${sw}" />
        <text x="${p.x}" y="${p.y + 0.5}" fill="#fff" font-size="1.35" font-weight="800" text-anchor="middle">${p.number || p.id}</text>
        ${
          isMU
            ? `<text x="${p.x}" y="${p.y - 2.1}" fill="#fff5cc" font-size="1.45" font-weight="700" text-anchor="middle" style="paint-order:stroke;stroke:#0d1117;stroke-width:0.55px;">${p.label}</text>`
            : ""
        }
      </g>
    `;
  });

  // 8. Ball
  if (fData.ball) {
    const [bx, by] = fData.ball;
    html += `
      <circle cx="${bx}" cy="${by}" r="1.15" fill="#ffe500" stroke="#000" stroke-width="0.3" />
      <circle cx="${bx}" cy="${by}" r="0.55" fill="#ffffff" />
    `;
  }

  svg.innerHTML = html;

  // Bind click on SVG player nodes to select player & update Heatmap
  svg.querySelectorAll(".svg-player-node").forEach((node) => {
    node.addEventListener("click", () => {
      const tid = parseInt(node.getAttribute("data-tid"), 10);
      selectPlayer(tid);
    });
  });
}

// --------------------------------------------------------------------------
// 5. SCOREBOARD, HEAD-TO-HEAD BARS & MOMENTUM WAVE
// --------------------------------------------------------------------------
function updateScoreboardAndH2H(frameIdx) {
  if (!APP_STATE) return;
  const tl = (APP_STATE.timeline || []).find((t) => t.frame_idx === frameIdx) || (APP_STATE.timeline || [])[0];
  const mu = (tl && tl.mu) || APP_STATE.summary?.mu || {};
  const opp = (tl && tl.opp) || APP_STATE.summary?.opp || {};

  // Update Scoreboard Badges
  const gapVal = mu.def_mid_gap_m ?? 0.0;
  const isExposed = gapVal >= 16.5;
  const gapBadge = document.getElementById("gapAlertBadge");
  gapBadge.className = `gap-alert-badge ${isExposed ? "exposed" : "compact"}`;
  gapBadge.textContent = `DEF-MID GAP: ${gapVal.toFixed(1)}m [${isExposed ? "EXPOSED!" : "COMPACT"}]`;

  if (mu.block_label) document.getElementById("muBlockBadge").textContent = mu.block_label;
  if (opp.block_label) document.getElementById("oppBlockBadge").textContent = opp.block_label;

  // Render Sofascore Head-to-Head / MU Benchmark Comparison Bars
  const hasOpp = (opp.area_m2 || 0) > 10;
  const metrics = [
    {
      label: "Cự ly Hàng thủ – Tuyến giữa (m)",
      muVal: mu.def_mid_gap_m || 0,
      oppVal: hasOpp ? (opp.def_mid_gap_m || 0) : 16.5,
      unit: "m",
      oppTag: hasOpp ? "" : " (Chuẩn 16.5m)",
    },
    {
      label: "Diện tích Khối đội hình (Convex Hull)",
      muVal: mu.area_m2 || 0,
      oppVal: hasOpp ? (opp.area_m2 || 0) : 850.0,
      unit: "m²",
      oppTag: hasOpp ? "" : " (Chuẩn 850m²)",
    },
    {
      label: "Độ mở biên Wing-backs (Width)",
      muVal: mu.width_m || 0,
      oppVal: hasOpp ? (opp.width_m || 0) : 46.0,
      unit: "m",
      oppTag: hasOpp ? "" : " (Chuẩn 46m)",
    },
    {
      label: "Chiều sâu Đội hình (Depth)",
      muVal: mu.depth_m || 0,
      oppVal: hasOpp ? (opp.depth_m || 0) : 34.0,
      unit: "m",
      oppTag: hasOpp ? "" : " (Chuẩn 34m)",
    },
    {
      label: "Độ cao Hàng phòng ngự (Backline)",
      muVal: mu.back_line_m || 0,
      oppVal: hasOpp ? (opp.back_line_m || 0) : 36.0,
      unit: "m",
      oppTag: hasOpp ? "" : " (Chuẩn 36m)",
    },
  ];

  const container = document.getElementById("h2hStatsContainer");
  container.innerHTML = metrics
    .map((m) => {
      const total = Math.max(1, m.muVal + m.oppVal);
      const muPct = Math.round((m.muVal / total) * 100);
      const oppPct = 100 - muPct;
      return `
        <div class="stat-comp-row">
          <div class="stat-comp-header">
            <span class="stat-val-mu">${m.muVal.toFixed(1)} ${m.unit}</span>
            <span class="stat-label-center">${m.label}</span>
            <span class="stat-val-opp">${m.oppVal.toFixed(1)} ${m.unit}${m.oppTag || ""}</span>
          </div>
          <div class="stat-bar-track">
            <div class="stat-bar-mu" style="width:${muPct}%"></div>
            <div class="stat-bar-opp" style="width:${oppPct}%"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

function drawMomentumWave() {
  const canvas = document.getElementById("momentumCanvas");
  if (!canvas || !APP_STATE || !APP_STATE.timeline) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  ctx.clearRect(0, 0, W, H);

  const midY = H / 2;
  ctx.strokeStyle = "rgba(255,255,255,0.12)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, midY);
  ctx.lineTo(W, midY);
  ctx.stroke();

  const tl = APP_STATE.timeline;
  if (!tl.length) return;
  const count = tl.length;
  const barW = Math.max(2, W / count);

  tl.forEach((item, idx) => {
    if (!item.mu) return;
    const x = (idx / Math.max(1, count - 1)) * W;

    // Top Wave: MU Compactness / Pressing Momentum (Green)
    const pressScore = Math.max(2, Math.min(midY - 3, (1400 - Math.min(1350, item.mu.area_m2)) / 38));
    ctx.fillStyle = "rgba(0, 196, 107, 0.75)";
    ctx.fillRect(x, midY - pressScore, Math.max(1.5, barW - 0.5), pressScore);

    // Bottom Wave: Midfield Gap Exposure (Red if >=16.5m, Amber otherwise)
    const gap = item.mu.def_mid_gap_m || 0;
    const gapH = Math.max(2, Math.min(midY - 3, (gap / 26.0) * (midY - 2)));
    ctx.fillStyle = gap >= 16.5 ? "rgba(255, 59, 92, 0.9)" : "rgba(255, 184, 0, 0.45)";
    ctx.fillRect(x, midY + 1, Math.max(1.5, barW - 0.5), gapH);
  });

  // Playhead line at currentFrame
  let playFrac = 0;
  if (APP_STATE.n_frames && APP_STATE.n_frames > 1) {
    playFrac = currentFrame / (APP_STATE.n_frames - 1);
  }
  const playX = playFrac * W;
  ctx.strokeStyle = "#ffffff";
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  ctx.moveTo(playX, 0);
  ctx.lineTo(playX, H);
  ctx.stroke();
}

// --------------------------------------------------------------------------
// 6. LEFT COLUMN: SOFASCORE LINEUPS & 1-CLICK RENAME
// --------------------------------------------------------------------------
function setupLineupControls() {
  const periodSel = document.getElementById("selectMatchPeriod");
  if (periodSel) {
    periodSel.addEventListener("change", async () => {
      stopPlayback();
      currentFrame = 0;
      window.currentFrame = 0;
      const res = await fetch("/api/match-center/select-period", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ period: periodSel.value }),
      });
      APP_STATE = await res.json();
      window.APP_STATE = APP_STATE;
      hydrateUI();
    });
  }

  const triggerConfigUpdate = async () => {
    const body = {
      mu_formation: document.getElementById("selectFormation").value,
      mu_defends: document.getElementById("selectDefends").value,
      kit_mode: document.getElementById("selectKitMode").value,
    };
    const res = await fetch("/api/rename-player", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    APP_STATE = await res.json();
    window.APP_STATE = APP_STATE;
    hydrateUI();
  };

  document.getElementById("selectFormation").addEventListener("change", triggerConfigUpdate);
  document.getElementById("selectDefends").addEventListener("change", triggerConfigUpdate);
  document.getElementById("selectKitMode").addEventListener("change", triggerConfigUpdate);
}

function renderPlayerLineup() {
  const container = document.getElementById("playerListContainer");
  if (!container || !APP_STATE) return;
  const cards = APP_STATE.player_cards || [];
  const squadOpts = APP_STATE.squad_options || [];

  container.innerHTML = cards
    .map((c) => {
      const isMU = c.team === 0;
      const isSel = selectedTrackId === c.track_id;

      let renameSelectHtml = "";
      if (isMU) {
        const optsHtml =
          `<option value="">-- Đổi tên cầu thủ Barça (#${c.number || c.track_id}) --</option>` +
          squadOpts
            .map((opt) => {
              const shortLbl = opt.split(" (")[0];
              return `<option value="${shortLbl}">${opt}</option>`;
            })
            .join("");
        renameSelectHtml = `<select class="player-rename-select" data-tid="${c.track_id}">${optsHtml}</select>`;
      }

      const xtVal = typeof c.xt_total === "number" ? ` · ⚡ ${c.xt_total.toFixed(2)} xT` : "";
      return `
        <div class="player-item ${isSel ? "selected" : ""}" data-tid="${c.track_id}">
          <div class="shirt-circle ${isMU ? "mu" : "opp"}">${c.number || c.track_id}</div>
          <div>
            <div class="player-info-title">
              <span>${c.label}</span>
              <span class="slot-tag">${c.slot}</span>
            </div>
            <div class="player-info-sub">
              ${c.distance_m}m · Max ${c.max_kmh} km/h${xtVal}
            </div>
            ${renameSelectHtml}
          </div>
          <div class="pill pill-pitch" style="font-size:11px;padding:3px 7px;">${c.slot || "POS"}</div>
        </div>
      `;
    })
    .join("");

  // Click card to select player
  container.querySelectorAll(".player-item").forEach((item) => {
    item.addEventListener("click", (e) => {
      if (e.target.tagName.toLowerCase() === "select") return;
      const tid = parseInt(item.getAttribute("data-tid"), 10);
      selectPlayer(tid);
    });
  });

  // 1-Click Rename dropdown
  container.querySelectorAll(".player-rename-select").forEach((sel) => {
    sel.addEventListener("change", async (e) => {
      e.stopPropagation();
      const tid = parseInt(sel.getAttribute("data-tid"), 10);
      const newLabel = sel.value;
      const res = await fetch("/api/rename-player", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_id: tid, label: newLabel }),
      });
      APP_STATE = await res.json();
      window.APP_STATE = APP_STATE;
      hydrateUI();
    });
  });
}

function selectPlayer(tid) {
  selectedTrackId = tid;
  document.querySelectorAll(".player-item").forEach((el) => {
    el.classList.toggle("selected", parseInt(el.getAttribute("data-tid"), 10) === tid);
  });
  const hmSel = document.getElementById("heatmapTargetSelect");
  const curVal = hmSel.value || "";
  if (curVal.startsWith("mpl_")) {
    updateHeatmapDisplay(curVal);
  } else {
    const targetVal = `id_${tid}`;
    if ([...hmSel.options].some((o) => o.value === targetVal)) {
      hmSel.value = targetVal;
    }
    updateHeatmapDisplay(targetVal);
  }
  renderPitchSvg(currentFrame);
}

// --------------------------------------------------------------------------
// 7. RIGHT COLUMN: 5 VERTICAL CHANNELS (NORMALIZED 100%) & MPLSOCCER / SOCCERACTION xT
// --------------------------------------------------------------------------
function renderFiveChannels() {
  const container = document.getElementById("channelsContainer");
  if (!container || !APP_STATE) return;
  const chs = APP_STATE.channels || [];
  container.innerHTML = chs
    .map(
      (c) => `
      <div class="channel-row">
        <span style="color:var(--text-secondary);font-weight:600;">${c.name}</span>
        <div class="channel-bar-bg">
          <div class="channel-bar-fill" style="width:${Math.min(100, Math.max(0, c.share_pct))}%"></div>
        </div>
        <strong style="text-align:right;color:#fff;">${c.share_pct.toFixed(1)}%</strong>
      </div>
    `
    )
    .join("");
}

function populateHeatmapSelector() {
  const sel = document.getElementById("heatmapTargetSelect");
  if (!sel || !APP_STATE) return;
  const prevVal = sel.value;
  const cards = APP_STATE.player_cards || [];
  let html = `
    <option value="mpl_passing_xt">🕸️⚡ mplsoccer Passing + Lưới xT 16×12</option>
    <option value="mpl_passing">🕸️ mplsoccer Mạng lưới Chuyền bóng FC Barcelona</option>
    <option value="mpl_xt">⚡ socceraction Mặt phẳng xT (16×12)</option>
    <option value="team_0">🔥 Heatmap Cả đội FC Barcelona</option>
  `;
  if (cards.some((c) => c.team === 1)) {
    html += `<option value="team_1">🔵 Heatmap Cả đội Real Madrid</option>`;
  }
  cards.forEach((c) => {
    const tag = c.team === 0 ? `🔵 ${c.label}` : `⚪ Real Madrid #${c.track_id}`;
    html += `<option value="id_${c.track_id}">${tag} (${c.frames}f)</option>`;
  });
  sel.innerHTML = html;

  if (prevVal && [...sel.options].some((o) => o.value === prevVal)) {
    sel.value = prevVal;
  } else {
    sel.value = "mpl_passing_xt";
  }

  sel.onchange = () => updateHeatmapDisplay(sel.value);
  updateHeatmapDisplay(sel.value);
  renderXtLeaderboardBox();
}

function renderXtLeaderboardBox() {
  const box = document.getElementById("xtLeaderboardBox");
  if (!box || !APP_STATE || !APP_STATE.passing_xt) return;
  const leaders = (APP_STATE.passing_xt.xt_leaderboard || []).slice(0, 5);
  if (!leaders.length) {
    box.innerHTML = "";
    return;
  }
  const maxXt = Math.max(0.01, leaders[0].xt_total || 0.1);
  box.innerHTML = `
    <div style="font-size:11px;font-weight:800;color:var(--sofa-amber);margin-bottom:6px;display:flex;justify-content:space-between;">
      <span>TOP ĐÓNG GÓP EXPECTED THREAT (xT · SOCCERACTION)</span>
      <span style="color:var(--text-secondary);">Zone + Prog xT</span>
    </div>
    ${leaders
      .map((p, idx) => {
        const pct = Math.min(100, Math.round((p.xt_total / maxXt) * 100));
        return `
          <div style="display:grid;grid-template-columns:115px 1fr 56px;align-items:center;gap:8px;margin-bottom:5px;font-size:11.5px;cursor:pointer;" onclick="selectPlayer(${p.pid})">
            <span style="font-weight:700;color:${idx === 0 ? "#ffe500" : "#e2e8f0"};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
              ${idx + 1}. ${p.label}
            </span>
            <div style="height:6px;background:rgba(255,255,255,0.08);border-radius:4px;overflow:hidden;">
              <div style="height:100%;width:${pct}%;background:linear-gradient(90deg, #da291c, #ffb800);border-radius:4px;"></div>
            </div>
            <strong style="text-align:right;color:var(--sofa-green);">${p.xt_total.toFixed(2)} xT</strong>
          </div>
        `;
      })
      .join("")}
  `;
}

function updateHeatmapDisplay(targetVal) {
  const img = document.getElementById("heatmapImage");
  const maxF = APP_STATE ? APP_STATE.n_frames : 999999;

  if (targetVal.startsWith("mpl_")) {
    const modeMap = {
      mpl_passing_xt: "passing_xt",
      mpl_passing: "passing",
      mpl_xt: "xt",
    };
    const m = modeMap[targetVal] || "passing_xt";
    const hlParam = selectedTrackId !== null ? `&highlight_pid=${selectedTrackId}` : "";
    img.src = `/api/mplsoccer-plot?mode=${m}${hlParam}&t=${Date.now()}`;

    const xtSum = APP_STATE?.passing_xt?.team_xt_summary || {};
    const l1 = document.getElementById("kinLabel1");
    const l2 = document.getElementById("kinLabel2");
    const l3 = document.getElementById("kinLabel3");
    if (l1) l1.textContent = "Tổng xT Toàn đội";
    if (l2) l2.textContent = "Xâm nhập 1/3 Cuối";
    if (l3) l3.textContent = "Ngòi nổ xT Số 1";
    document.getElementById("kinDist").textContent = `${(xtSum.total_xt || 0).toFixed(2)} xT`;
    document.getElementById("kinAvgSpd").textContent = `${(xtSum.danger_entry_pct || 0).toFixed(1)}%`;
    document.getElementById("kinMaxSpd").textContent = `${xtSum.top_creator || "--"}`;
    return;
  }

  img.src = `/api/heatmap-image?target=${encodeURIComponent(targetVal)}&lo=0&hi=${maxF}&t=${Date.now()}`;

  const l1 = document.getElementById("kinLabel1");
  const l2 = document.getElementById("kinLabel2");
  const l3 = document.getElementById("kinLabel3");
  if (l1) l1.textContent = "Quãng đường";
  if (l2) l2.textContent = "Tốc độ TB";
  if (l3) l3.textContent = "Bứt tốc Max";

  if (targetVal.startsWith("id_")) {
    const tid = parseInt(targetVal.split("_")[1], 10);
    const card = (APP_STATE.player_cards || []).find((c) => c.track_id === tid);
    if (card) {
      document.getElementById("kinDist").textContent = `${card.distance_m} m`;
      document.getElementById("kinAvgSpd").textContent = `${card.avg_kmh} km/h`;
      document.getElementById("kinMaxSpd").textContent = `${card.max_kmh} km/h`;
      return;
    }
  }
  document.getElementById("kinDist").textContent = "Toàn đội";
  document.getElementById("kinAvgSpd").textContent = "105×68m";
  document.getElementById("kinMaxSpd").textContent = "Opta Std";
}

// --------------------------------------------------------------------------
// 8. TAB 2: TACTICAL FREEZE-FRAME STUDIO
// --------------------------------------------------------------------------
function populateFreezeFrameSelectors() {
  const sel = document.getElementById("freezeSpotlightSelect");
  if (!sel || !APP_STATE) return;
  const muCards = (APP_STATE.player_cards || []).filter((c) => c.team === 0 && c.role === "player");
  sel.innerHTML = muCards
    .map((c, idx) => `<option value="${c.track_id}" ${idx < 3 ? "selected" : ""}>${c.label} (${c.slot} · ID ${c.track_id})</option>`)
    .join("");
}

function setupFreezeFrameStudio() {
  document.getElementById("btnRenderFreeze").addEventListener("click", triggerFreezeFrameRender);
}

async function triggerFreezeFrameRender() {
  const frameIdx = parseInt(document.getElementById("freezeFrameInput").value || "0", 10);
  const sel = document.getElementById("freezeSpotlightSelect");
  const spotTids = [...sel.selectedOptions].map((o) => parseInt(o.value, 10));
  const showHs = document.getElementById("freezeHalfspacesChk").checked;

  const btn = document.getElementById("btnRenderFreeze");
  btn.textContent = "⏳ Đang kết xuất 3D...";
  btn.disabled = true;
  try {
    const res = await fetch("/api/freeze-frame", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        frame_idx: frameIdx,
        spotlight_tids: spotTids,
        show_halfspaces_3d: showHs,
      }),
    });
    const data = await res.json();
    if (data.ok) {
      document.getElementById("freezePreviewImg").src = data.image_url;
      const dl = document.getElementById("btnDownloadFreeze");
      dl.href = data.image_url;
      dl.setAttribute("download", data.download_name);
    }
  } finally {
    btn.textContent = "✨ Kết xuất Freeze-Frame";
    btn.disabled = false;
  }
}

// --------------------------------------------------------------------------
// 9. TAB 3: 90M CLIP CUTTER, CALIBRATION & PIPELINE EXECUTION
// --------------------------------------------------------------------------
function populateCalibrationTab() {
  if (!APP_STATE) return;
  const vSel = document.getElementById("videoSelectDropdown");
  const vids = APP_STATE.available_videos || [];
  if (vSel) {
    vSel.innerHTML = vids
      .map(
        (v) =>
          `<option value="${v.rel_path}" ${
            APP_STATE.config.video_name === v.name ? "selected" : ""
          }>${v.rel_path} (${v.duration_mmss} · ${v.fps} FPS)</option>`
      )
      .join("");
  }
  updateCalibrationBadges();
}

function updateCalibrationBadges() {
  const existing = APP_STATE?.config?.calibration_landmarks || {};
  const keys = Object.keys(existing);
  const badge = document.getElementById("calibCountBadge");
  if (badge) {
    badge.textContent = `Tự động khoá: ${keys.length} mốc ${keys.length >= 4 ? "✅" : "(Cần ≥ 4)"}`;
  }
  const listEl = document.getElementById("currentLandmarksList");
  if (listEl) {
    listEl.innerHTML = keys
      .map((k, i) => `<span class="pill pill-pitch" style="margin-right:6px;margin-bottom:4px;">${i + 1}. ${k}: (${existing[k][0].toFixed(1)}, ${existing[k][1].toFixed(1)})</span>`)
      .join("");
  }
}

async function refreshCalibrationImage() {
  const img = document.getElementById("calibFrameImg");
  img.src = `/api/frame-image?frame_idx=0&overlay_calibration=true&t=${Date.now()}`;
  const kpRes = await fetch("/api/auto-keypoints?frame_idx=0");
  autoKeypointsCache = await kpRes.json();
}

function setupCalibrationAndCutter() {
  // Upload Video File trực tiếp từ máy
  const fileInput = document.getElementById("videoFileInput");
  if (fileInput) {
    fileInput.addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const statusText = document.getElementById("uploadStatusText");
      statusText.style.display = "block";
      statusText.textContent = `⏳ Đang tải lên: ${file.name} (${(file.size / (1024 * 1024)).toFixed(1)} MB)...`;

      try {
        const res = await fetch("/api/upload-video", {
          method: "POST",
          headers: {
            "x-filename": file.name,
            "Content-Type": "application/octet-stream",
          },
          body: file,
        });
        const data = await res.json();
        if (data.ok) {
          statusText.textContent = `✅ Đã tải lên và nạp thành công: ${file.name}`;
          await reloadState();
          await refreshCalibrationImage();
        } else {
          statusText.textContent = `❌ Lỗi: ${data.detail || "Không thể tải video"}`;
        }
      } catch (err) {
        statusText.textContent = `❌ Lỗi tải lên: ${err.message}`;
      }
    });
  }

  // Switch active video
  document.getElementById("videoSelectDropdown").addEventListener("change", async (e) => {
    await fetch("/api/select-video", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_path: e.target.value }),
    });
    await reloadState();
    await refreshCalibrationImage();
  });

  // Fast FFmpeg Clip Cutter (<1s)
  document.getElementById("btnCutClip").addEventListener("click", async () => {
    const btn = document.getElementById("btnCutClip");
    btn.textContent = "⏳ Đang cắt nhanh bằng FFmpeg...";
    btn.disabled = true;
    try {
      const res = await fetch("/api/cut-clip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start_time: document.getElementById("cutStartTime").value,
          duration_sec: parseFloat(document.getElementById("cutDurationSec").value || "25"),
        }),
      });
      const data = await res.json();
      if (data.ok) {
        await reloadState();
        await refreshCalibrationImage();
      }
    } finally {
      btn.textContent = "✂️ Cắt & Nạp Clip Tình Huống Này";
      btn.disabled = false;
    }
  });

  // Smart Rally Scanner (1 FPS)
  document.getElementById("btnScanRallies").addEventListener("click", async () => {
    const btn = document.getElementById("btnScanRallies");
    btn.textContent = "⏳ Đang quét góc máy rộng (1 FPS)...";
    btn.disabled = true;
    try {
      const res = await fetch("/api/scan-rallies", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start_time: document.getElementById("scanStartTime").value,
          window_min: parseFloat(document.getElementById("scanWindowMin").value || "5"),
        }),
      });
      const data = await res.json();
      scannedRalliesList = data.rallies || [];
      const box = document.getElementById("scannedRalliesBox");
      const sel = document.getElementById("scannedRalliesSelect");
      if (scannedRalliesList.length) {
        box.style.display = "block";
        sel.innerHTML = scannedRalliesList.map((r, i) => `<option value="${i}">${r.label}</option>`).join("");
      } else {
        box.style.display = "none";
        alert("Không tìm thấy đoạn góc rộng liên tục >= 12s trong khoảng này.");
      }
    } finally {
      btn.textContent = "🔍 Quét tìm các đoạn Bóng sống (Tactical Rallies)";
      btn.disabled = false;
    }
  });

  document.getElementById("btnCutScannedRally").addEventListener("click", async () => {
    const idx = parseInt(document.getElementById("scannedRalliesSelect").value || "0", 10);
    const r = scannedRalliesList[idx];
    if (!r) return;
    await fetch("/api/cut-clip", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ start_time: String(r.start_sec), duration_sec: r.duration_sec }),
    });
    await reloadState();
    await refreshCalibrationImage();
  });

  const btnAuto = document.getElementById("btnAutoCalibrate");
  if (btnAuto) {
    btnAuto.addEventListener("click", async () => {
      btnAuto.textContent = "⏳ Đang quét & hút mốc vạch vôi trắng...";
      btnAuto.disabled = true;
      try {
        const res = await fetch("/api/auto-calibrate", { method: "POST" });
        const data = await res.json();
        if (res.ok && data.ok) {
          await reloadState();
          await refreshCalibrationImage();
        } else {
          alert(data.detail || "Không tìm thấy đủ 4 mốc hình học rõ ràng trên frame này.");
        }
      } finally {
        btnAuto.textContent = "✨ Quét & Khoá Mốc Vạch Vôi Tự Động";
        btnAuto.disabled = false;
      }
    });
  }

  // Run Pipeline buttons
  document.getElementById("btnRunPipelineTop").addEventListener("click", startPipelineRun);
  document.getElementById("btnRunPipelineCalib").addEventListener("click", startPipelineRun);
}

async function saveCalibration(lmsDict) {
  await fetch("/api/calibration", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ named_landmarks: lmsDict }),
  });
  APP_STATE.config.calibration_landmarks = lmsDict;
  populateCalibrationTab();
  await refreshCalibrationImage();
}

async function startPipelineRun() {
  const payload = {
    mu_defends: document.getElementById("selectDefends").value,
    kit_mode: document.getElementById("selectKitMode").value,
    mu_formation: document.getElementById("selectFormation").value,
    imgsz: parseInt(document.getElementById("cfgImgsz").value || "1280", 10),
    max_frames: parseInt(document.getElementById("cfgMaxFrames").value || "300", 10),
    filter_broadcast_cuts: document.getElementById("cfgFilterCuts").checked,
    use_flow: document.getElementById("cfgUseFlow").checked,
  };

  const res = await fetch("/api/run-pipeline", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json();
    alert(err.detail || "Không thể khởi chạy Pipeline.");
    return;
  }

  const banner = document.getElementById("jobBanner");
  banner.classList.add("active");
  pollJobProgress();
}

function pollJobProgress() {
  const timer = setInterval(async () => {
    const res = await fetch("/api/job-status");
    const job = await res.json();
    const pct = Math.round((job.progress || 0) * 100);
    document.getElementById("jobStatusText").textContent = job.message || "Đang xử lý...";
    document.getElementById("jobProgressBar").style.width = `${pct}%`;
    document.getElementById("jobPctText").textContent = `${pct}%`;

    if (!job.running) {
      clearInterval(timer);
      setTimeout(() => {
        document.getElementById("jobBanner").classList.remove("active");
      }, 1500);
      if (job.error) {
        alert("Pipeline lỗi: " + job.error);
      } else {
        await reloadState();
        document.querySelector('.nav-tab[data-tab="tab-match-center"]').click();
      }
    }
  }, 800);
}

// ==========================================================================
// 10. MU 90-MINUTE INDIVIDUAL HEATMAP, RUNNING VECTOR & POSITIONAL LINKS
// ==========================================================================
let MU90M_DATA = null;
let mu90mSelectedJersey = 8; // Mặc định: #8 Pedri
let mu90mPeriod = "full";    // full | h1 | h2
let mu90mCoord = "norm";     // norm (Trái->Phải 0->105m) | raw
let mu90mActiveRallyId = null;
const MU90M_LAYERS = {
  heat: true,
  vector: true,
  links: true,
  hull: true,
};

function setupMu90mStudio() {
  // Bộ lọc Hiệp đấu (Full / H1 / H2)
  const perGroup = document.getElementById("mu90mPeriodGroup");
  if (perGroup) {
    perGroup.querySelectorAll("button[data-period]").forEach((btn) => {
      btn.addEventListener("click", () => {
        perGroup.querySelectorAll("button").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        mu90mPeriod = btn.getAttribute("data-period") || "full";
        renderMu90mStudio();
      });
    });
  }

  // Bộ lọc Hướng sân (Chuẩn hóa Trái->Phải / Tọa độ thực)
  const coordGroup = document.getElementById("mu90mCoordGroup");
  if (coordGroup) {
    coordGroup.querySelectorAll("button[data-coord]").forEach((btn) => {
      btn.addEventListener("click", () => {
        coordGroup.querySelectorAll("button").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        mu90mCoord = btn.getAttribute("data-coord") || "norm";
        const dirLbl = document.getElementById("mu90mDirectionLabel");
        if (dirLbl) {
          dirLbl.textContent =
            mu90mCoord === "norm"
              ? "Hướng tấn công MU: Chuẩn hóa Trái ➔ Phải (0m ➔ 105m)"
              : "Tọa độ sân thực tế theo hiệp (H1: Phải➔Trái | H2: Trái➔Phải)";
        }
        renderMu90mStudio();
      });
    });
  }

  // Bật/tắt các lớp hiển thị trên sa bàn 90p
  const bindToggle = (id, key) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("click", () => {
      MU90M_LAYERS[key] = !MU90M_LAYERS[key];
      el.classList.toggle("active", MU90M_LAYERS[key]);
      drawMu90mPitchCanvas();
    });
  };
  bindToggle("chk90mHeat", "heat");
  bindToggle("chk90mVector", "vector");
  bindToggle("chk90mLinks", "links");
  bindToggle("chk90mHull", "hull");

  // Nút Xuất Infographic PNG 1920x1080
  const btnExport = document.getElementById("btnExportMu90mPng");
  if (btnExport) {
    btnExport.addEventListener("click", async () => {
      btnExport.textContent = "⏳ Đang xuất PNG FullHD...";
      btnExport.disabled = true;
      try {
        const res = await fetch("/api/mu-90m/export-png", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            jersey: mu90mSelectedJersey,
            period: mu90mPeriod,
            coord_mode: mu90mCoord,
          }),
        });
        const data = await res.json();
        if (data.ok && data.url) {
          const a = document.createElement("a");
          a.href = data.url;
          a.download = data.filename || `mu_90m_player_${mu90mSelectedJersey}.png`;
          document.body.appendChild(a);
          a.click();
          a.remove();
        }
      } finally {
        btnExport.textContent = "📸 Xuất Infographic PNG (1920×1080)";
        btnExport.disabled = false;
      }
    });
  }

  // Nút Quét lại 30 Rallies 90p
  const btnRescan = document.getElementById("btnRescanMu90m");
  if (btnRescan) {
    btnRescan.addEventListener("click", async () => {
      btnRescan.disabled = true;
      btnRescan.textContent = "⏳ Đang quét 90p (25 FPS)...";
      const res = await fetch("/api/mu-90m/run-rally-scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: true }),
      });
      if (res.ok) {
        const banner = document.getElementById("jobBanner");
        if (banner) banner.classList.add("active");
        pollMu90mScanProgress();
      } else {
        btnRescan.disabled = false;
        btnRescan.textContent = "🔄 Quét lại 90p Rallies";
      }
    });
  }
}

function pollMu90mScanProgress() {
  const timer = setInterval(async () => {
    const res = await fetch("/api/mu-90m/status");
    const st = await res.json();
    const job = st.job || {};
    const pct = Math.round((job.progress || 0) * 100);
    document.getElementById("jobStatusText").textContent = job.message || "Đang quét 90p...";
    document.getElementById("jobProgressBar").style.width = `${pct}%`;
    document.getElementById("jobPctText").textContent = `${pct}%`;

    if (!job.running) {
      clearInterval(timer);
      const btnRescan = document.getElementById("btnRescanMu90m");
      if (btnRescan) {
        btnRescan.disabled = false;
        btnRescan.textContent = "🔄 Quét lại 90p Rallies";
      }
      setTimeout(() => {
        document.getElementById("jobBanner").classList.remove("active");
      }, 1500);
      await loadMu90mData();
    }
  }, 1200);
}

async function loadMu90mData() {
  try {
    const res = await fetch("/api/mu-90m/data");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const payload = await res.json();
    if (payload.ready && payload.data) {
      MU90M_DATA = payload.data;
      renderMu90mSquadStrip();
      renderMu90mStudio();
    } else if (payload.players_preview && payload.players_preview.length) {
      renderMu90mPreviewStrip(payload.players_preview);
      setTimeout(loadMu90mData, 3500);
    } else {
      const strip = document.getElementById("mu90mSquadStrip");
      if (strip) {
        strip.innerHTML = `<div style="color:var(--text-secondary);font-size:12px;">Chưa có dữ liệu Heatmap 90 phút. Bấm "Quét lại 90p Rallies" để khởi tạo.</div>`;
      }
    }
  } catch (err) {
    console.error("Failed to load /api/mu-90m/data:", err);
    setGlobalUiState("error", "Không thể tải dữ liệu Heatmap 90 phút (/api/mu-90m/data).", loadMu90mData);
  }
}

function renderMu90mPreviewStrip(playersList) {
  const strip = document.getElementById("mu90mSquadStrip");
  if (!strip) return;
  strip.innerHTML = playersList
    .map(
      (p) => `
      <div class="mu90m-player-chip ${p.jersey === mu90mSelectedJersey ? "active" : ""}">
        <div class="shirt-circle mu">${p.jersey}</div>
        <div style="overflow:hidden;">
          <div style="font-weight:800;font-size:12px;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
            ${p.short || p.name}
          </div>
          <div style="font-size:10.5px;color:var(--text-secondary);">
            ${p.role} · ${p.mins}
          </div>
        </div>
      </div>
    `
    )
    .join("");
}

function renderMu90mSquadStrip() {
  const strip = document.getElementById("mu90mSquadStrip");
  if (!strip || !MU90M_DATA || !MU90M_DATA.players) return;

  const order = MU90M_DATA.players_order || Object.keys(MU90M_DATA.players);
  strip.innerHTML = order
    .map((jKey) => {
      const p = MU90M_DATA.players[String(jKey)];
      if (!p) return "";
      const isSelected = Number(p.jersey) === Number(mu90mSelectedJersey);
      const goalBadge = p.goals && p.goals.length ? ` <span style="color:var(--barca-gold);font-weight:800;">(${p.goals.length > 1 ? "2G" : "G"})</span>` : "";
      const subBadge =
        p.status === "sub_in"
          ? `<span style="color:#4ade80;font-size:10px;font-weight:700;">Vào sân</span>`
          : p.status === "sub_out"
          ? `<span style="color:#f87171;font-size:10px;font-weight:700;">Rời sân</span>`
          : "";
      return `
        <div class="mu90m-player-chip ${isSelected ? "active" : ""}" data-jersey="${p.jersey}" role="button" tabindex="0" aria-pressed="${isSelected ? "true" : "false"}">
          <div class="shirt-circle mu">${p.jersey}</div>
          <div style="overflow:hidden;flex:1;">
            <div style="font-weight:800;font-size:12px;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
              ${p.short || p.name}${goalBadge}
            </div>
            <div style="font-size:10.5px;color:var(--text-secondary);display:flex;justify-content:space-between;gap:6px;">
              <span><strong style="color:var(--barca-grana-text);">${p.role}</strong> · ${p.mins.split(" ")[0]}</span>
              ${subBadge}
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  const selectPlayer = (el) => {
    mu90mSelectedJersey = parseInt(el.getAttribute("data-jersey"), 10);
    mu90mActiveRallyId = null;
    renderMu90mSquadStrip();
    renderMu90mStudio();
  };

  strip.querySelectorAll(".mu90m-player-chip").forEach((el) => {
    el.addEventListener("click", () => selectPlayer(el));
    el.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        selectPlayer(el);
      }
    });
  });
}

function getSelectedPlayerPeriodData() {
  if (!MU90M_DATA || !MU90M_DATA.players) return { player: null, per: null, mode: null };
  const player = MU90M_DATA.players[String(mu90mSelectedJersey)];
  if (!player) return { player: null, per: null, mode: null };
  let per = (player.periods || {})[mu90mPeriod];
  let fallbackNotice = "";
  if (!per || !per.has_data) {
    per = (player.periods || {})["full"];
    const minStart = (player.mins || "").split("–")[0];
    const minEnd = (player.mins || "").split("–")[1] || "";
    if (mu90mPeriod === "h1" && player.status === "sub_in") {
      fallbackNotice = ` (Vào sân Hiệp 2 phút ${minStart} · Hiển thị dữ liệu H2)`;
    } else if (mu90mPeriod === "h2" && player.status === "sub_out" && Number(player.jersey) === 12) {
      fallbackNotice = ` (Rời sân Hiệp 1 phút ${minEnd} · Hiển thị dữ liệu H1)`;
    } else if (mu90mPeriod === "h2" && per && per.has_data) {
      fallbackNotice = ` (Hiển thị dữ liệu toàn trận)`;
    }
  }
  const mode = per && per.has_data ? per[mu90mCoord] || per.norm : null;
  return { player, per, mode, fallbackNotice };
}

function renderMu90mStudio() {
  const { player, per, mode, fallbackNotice } = getSelectedPlayerPeriodData();
  if (!player || !per || !mode) {
    drawMu90mPitchCanvas();
    return;
  }

  const rv = mode.running_vector || { dx: 0, dy: 0, avg_run_speed_kmh: 0, arrow_head: [mode.avg_x, mode.avg_y] };

  const pitchWrap = document.getElementById("mu90mPitchWrapper");
  const gkWrap = document.getElementById("mu90mGkAnalysisWrapper");
  const isGK = Number(player.jersey) === 1 || player.role === "GK";

  if (isGK) {
    if (pitchWrap) pitchWrap.style.display = "none";
    if (gkWrap) {
      gkWrap.style.display = "block";
      renderGoalkeeperSpecializedView(player, gkWrap);
    }
  } else {
    if (pitchWrap) pitchWrap.style.display = "block";
    if (gkWrap) gkWrap.style.display = "none";
  }

  // 1. Header & Mins badge
  const titleEl = document.getElementById("mu90mPlayerHeaderTitle");
  if (titleEl) {
    titleEl.innerHTML = `<strong>#${player.jersey} ${player.name}</strong> <span style="color:var(--barca-blue-text);">(${player.role})</span> <span style="font-size:11px;color:var(--sofa-amber);">${fallbackNotice || ""}</span>`;
  }
  const minsEl = document.getElementById("mu90mPlayerMinsBadge");
  if (minsEl) {
    minsEl.textContent = `${player.mins} · ${player.sub_note}`;
  }

  // 2. KPI Grid (Tùy biến riêng cho Thủ môn vs Cầu thủ tuyến trên)
  const kpiGrid = document.getElementById("mu90mKpiGrid");
  if (kpiGrid && isGK) {
    kpiGrid.innerHTML = `
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Điểm Đánh Giá</div>
        <div style="font-weight:900;font-size:15px;color:#e11d48;">4.5 <span style="font-size:11px;color:#94a3b8;">/ 10</span></div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Tổng Pha Cứu thua</div>
        <div style="font-weight:900;font-size:14px;color:var(--sofa-green);">4 pha <span style="font-size:11px;">(75%)</span></div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Cản phá Đối mặt 1v1</div>
        <div style="font-weight:900;font-size:14px;color:var(--sofa-amber);">1 / 1 (100%)</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Chuyền Chính xác</div>
        <div style="font-weight:900;font-size:14px;color:var(--opp-cyan);">28 / 34 (82.4%)</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Sweeper Clearance</div>
        <div style="font-weight:900;font-size:14px;color:#fff;">1 lần (ngoài 16m50)</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Không chiến / Phạt góc</div>
        <div style="font-weight:900;font-size:14px;color:#a78bfa;">2 / 2 (100%)</div>
      </div>
    `;
  } else if (kpiGrid) {
    kpiGrid.innerHTML = `
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Tọa độ Trọng tâm</div>
        <div style="font-weight:800;font-size:13.5px;color:#fff;">(${mode.avg_x}m, ${mode.avg_y}m)</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Vùng Hoạt động (Hull)</div>
        <div style="font-weight:800;font-size:13.5px;color:var(--opp-cyan);">${mode.area_m2} m²</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Bứt tốc Cực đại</div>
        <div style="font-weight:800;font-size:13.5px;color:var(--sofa-amber);">${per.top_speed_kmh} km/h</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Vector Hướng chạy</div>
        <div style="font-weight:800;font-size:13px;color:var(--sofa-green);">ΔX ${rv.dx >= 0 ? "+" : ""}${rv.dx}m, ΔY ${rv.dy >= 0 ? "+" : ""}${rv.dy}m</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Tốc độ Chạy TB</div>
        <div style="font-weight:800;font-size:13.5px;color:#fff;">${rv.avg_run_speed_kmh || 15.2} km/h</div>
      </div>
      <div style="background:var(--bg-main);padding:8px 10px;border-radius:8px;border:1px solid var(--border-subtle);">
        <div style="font-size:10.5px;color:var(--text-secondary);">Số Pha bóng / Mẫu</div>
        <div style="font-weight:800;font-size:13.5px;color:#ff9f99;">${per.rallies_count} Rallies (${per.sample_frames}f)</div>
      </div>
    `;
  }

  // 3. 2 Closest MU Teammates Positional Connection Links
  const linksBox = document.getElementById("mu90mTeammateLinksBox");
  if (linksBox) {
    const closest = (mode.closest_teammates || []).slice(0, 2);
    if (!closest.length) {
      linksBox.innerHTML = `<div style="font-size:12px;color:var(--text-secondary);">Không đủ frame đồng thời để tính khoảng cách.</div>`;
    } else {
      linksBox.innerHTML = closest
        .map((tm, idx) => {
          const badgeColor = idx === 0 ? "#ffd84d" : "#67e8f9";
          return `
            <div class="mu90m-link-row" data-tm-jersey="${tm.jersey}" title="Click để chuyển sang xem Heatmap 90p của #${tm.jersey} ${tm.name}">
              <div style="display:flex;align-items:center;gap:9px;">
                <div class="shirt-circle mu" style="width:27px;height:27px;font-size:11px;border-color:${badgeColor};">${tm.jersey}</div>
                <div>
                  <div style="font-weight:800;font-size:12.5px;color:#fff;">
                    #${idx + 1} Gần nhất: ${tm.name} <span style="color:#ff9f99;">(${tm.role})</span>
                  </div>
                  <div style="font-size:10.5px;color:var(--text-secondary);">
                    Tâm vị trí đồng đội: (${tm.teammate_avg_x}m, ${tm.teammate_avg_y}m) · ${tm.co_frames} frames chung
                  </div>
                </div>
              </div>
              <div style="text-align:right;">
                <div style="font-weight:900;font-size:15px;color:${badgeColor};">${tm.avg_dist_m} m</div>
                <div style="font-size:10px;color:var(--text-secondary);">Cự ly TB</div>
              </div>
            </div>
          `;
        })
        .join("");

      linksBox.querySelectorAll(".mu90m-link-row").forEach((row) => {
        row.addEventListener("click", () => {
          mu90mSelectedJersey = parseInt(row.getAttribute("data-tm-jersey"), 10);
          mu90mActiveRallyId = null;
          renderMu90mSquadStrip();
          renderMu90mStudio();
        });
      });
    }
  }

  // 4. Pitch Thirds Bar
  const thirdsBar = document.getElementById("mu90mThirdsBar");
  if (thirdsBar && mode.thirds) {
    const { defensive_pct, middle_pct, attacking_pct } = mode.thirds;
    thirdsBar.innerHTML = `
      <div style="display:flex;height:22px;border-radius:7px;overflow:hidden;font-size:11px;font-weight:800;margin-bottom:4px;">
        <div style="width:${defensive_pct}%;background:#3b82f6;color:#fff;display:flex;align-items:center;justify-content:center;">
          ${defensive_pct >= 10 ? `1/3 Sân nhà ${defensive_pct}%` : ""}
        </div>
        <div style="width:${middle_pct}%;background:#10b981;color:#052e16;display:flex;align-items:center;justify-content:center;">
          ${middle_pct >= 10 ? `1/3 Giữa sân ${middle_pct}%` : ""}
        </div>
        <div style="width:${attacking_pct}%;background:#ef4444;color:#fff;display:flex;align-items:center;justify-content:center;">
          ${attacking_pct >= 10 ? `1/3 Cuối sân ${attacking_pct}%` : ""}
        </div>
      </div>
      <div style="display:flex;justify-content:space-between;font-size:10.5px;color:var(--text-secondary);">
        <span>🛡️ 1/3 Phòng ngự: <strong style="color:#fff;">${defensive_pct}%</strong></span>
        <span>⚙️ 1/3 Trung tuyến: <strong style="color:#fff;">${middle_pct}%</strong></span>
        <span>⚡ 1/3 Tấn công: <strong style="color:#fff;">${attacking_pct}%</strong></span>
      </div>
    `;
  }

  // 5. 5 Vertical Channels
  const chBox = document.getElementById("mu90mChannelsBox");
  if (chBox && mode.channels) {
    chBox.innerHTML = mode.channels
      .map(
        (c) => `
        <div class="channel-row" style="margin-bottom:5px;">
          <span style="color:var(--text-secondary);font-size:11.5px;font-weight:600;">${c.name}</span>
          <div class="channel-bar-bg">
            <div class="channel-bar-fill" style="width:${Math.min(100, c.pct * 1.65)}%"></div>
          </div>
          <strong style="text-align:right;color:#fff;font-size:11.5px;">${c.pct}%</strong>
        </div>
      `
      )
      .join("");
  }

  // 6. Render 2D Pitch Canvas (Heatmap + Running Vector + 2 Closest Teammates)
  drawMu90mPitchCanvas();

  // 7. Render Player's Tactical Rally Video Clips Playlist
  renderMu90mRallyPlaylist(player);
}

function heatValueToRGBA(v) {
  // Bảng màu nhiệt mượt: Xanh lục bảo -> Vàng -> Cam -> Đỏ rực FC Barcelona
  const t = Math.max(0, Math.min(1, v));
  if (t < 0.06) return [0, 0, 0, 0];
  let r = 0, g = 0, b = 0;
  if (t < 0.35) {
    const k = (t - 0.06) / 0.29;
    r = Math.round(20 + 60 * k);
    g = Math.round(180 + 65 * k);
    b = Math.round(160 - 110 * k);
  } else if (t < 0.68) {
    const k = (t - 0.35) / 0.33;
    r = Math.round(80 + 175 * k);
    g = Math.round(245 - 55 * k);
    b = Math.round(50 - 40 * k);
  } else {
    const k = (t - 0.68) / 0.32;
    r = 255;
    g = Math.round(190 - 155 * k);
    b = Math.round(10 + 25 * k);
  }
  const alpha = Math.round(Math.min(218, 55 + t * 185));
  return [r, g, b, alpha];
}

function drawMu90mPitchCanvas() {
  const canvas = document.getElementById("mu90mPitchCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const padX = 42;
  const padY = 36;
  const pw = W - padX * 2;
  const ph = H - padY * 2;

  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#0b120e";
  ctx.fillRect(0, 0, W, H);

  // 1. Kẻ mặt cỏ sân Spotify Camp Nou (14 sọc cỏ)
  const stripes = 14;
  for (let i = 0; i < stripes; i++) {
    ctx.fillStyle = i % 2 === 0 ? "#1b3b26" : "#173320";
    const sx = padX + (i * pw) / stripes;
    ctx.fillRect(sx, padY, pw / stripes + 1, ph);
  }

  const m2px = (mx, my) => [
    padX + (mx / 105.0) * pw,
    padY + (my / 68.0) * ph,
  ];

  const { player, per, mode } = getSelectedPlayerPeriodData();

  // 2. Vẽ Lớp Heatmap KDE (nội suy Bilinear mượt trên lưới 105x68)
  if (mode && MU90M_LAYERS.heat && mode.heatmap && mode.heatmap.length) {
    const grid = mode.heatmap;
    const gh = grid.length;
    const gw = grid[0].length;
    const off = document.createElement("canvas");
    off.width = gw * 4;
    off.height = gh * 4;
    const octx = off.getContext("2d");
    const imgData = octx.createImageData(off.width, off.height);
    const data = imgData.data;

    for (let py = 0; py < off.height; py++) {
      const gy = (py / (off.height - 1)) * (gh - 1);
      const y0 = Math.floor(gy);
      const y1 = Math.min(gh - 1, y0 + 1);
      const fy = gy - y0;
      for (let px = 0; px < off.width; px++) {
        const gx = (px / (off.width - 1)) * (gw - 1);
        const x0 = Math.floor(gx);
        const x1 = Math.min(gw - 1, x0 + 1);
        const fx = gx - x0;

        const v00 = grid[y0][x0];
        const v10 = grid[y0][x1];
        const v01 = grid[y1][x0];
        const v11 = grid[y1][x1];
        const val =
          v00 * (1 - fx) * (1 - fy) +
          v10 * fx * (1 - fy) +
          v01 * (1 - fx) * fy +
          v11 * fx * fy;

        const [r, g, b, a] = heatValueToRGBA(val);
        const idx = (py * off.width + px) * 4;
        data[idx] = r;
        data[idx + 1] = g;
        data[idx + 2] = b;
        data[idx + 3] = a;
      }
    }
    octx.putImageData(imgData, 0, 0);
    ctx.save();
    ctx.filter = "blur(6px)";
    ctx.drawImage(off, padX, padY, pw, ph);
    ctx.restore();
  }

  // 3. Vạch kẻ sân chuẩn UEFA 105x68m + Lưới 5 Hành lang mờ
  ctx.strokeStyle = "rgba(255, 255, 255, 0.12)";
  ctx.lineWidth = 1;
  ctx.setLineDash([5, 5]);
  [13.6, 25.0, 43.0, 54.4].forEach((cy) => {
    const [, py] = m2px(0, cy);
    ctx.beginPath();
    ctx.moveTo(padX, py);
    ctx.lineTo(padX + pw, py);
    ctx.stroke();
  });
  [35.0, 70.0].forEach((cx) => {
    const [px] = m2px(cx, 0);
    ctx.beginPath();
    ctx.moveTo(px, padY);
    ctx.lineTo(px, padY + ph);
    ctx.stroke();
  });
  ctx.setLineDash([]);

  // Vạch vôi trắng chính
  ctx.strokeStyle = "rgba(235, 245, 238, 0.85)";
  ctx.lineWidth = 2;
  ctx.strokeRect(padX, padY, pw, ph);

  const [midX, midY] = m2px(52.5, 34.0);
  ctx.beginPath();
  ctx.moveTo(midX, padY);
  ctx.lineTo(midX, padY + ph);
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(midX, midY, (9.15 / 105.0) * pw, 0, Math.PI * 2);
  ctx.stroke();

  // Vòng cấm 2 đầu sân
  const drawBox = (x0, x1, y0, y1) => {
    const [u0, v0] = m2px(x0, y0);
    const [u1, v1] = m2px(x1, y1);
    ctx.strokeRect(u0, v0, u1 - u0, v1 - v0);
  };
  drawBox(0, 16.5, 13.84, 54.16);
  drawBox(0, 5.5, 24.84, 43.16);
  drawBox(88.5, 105.0, 13.84, 54.16);
  drawBox(99.5, 105.0, 24.84, 43.16);

  if (!player || !mode) return;

  // 4. Vẽ Đa giác lồi Vùng hoạt động (Convex Hull)
  if (MU90M_LAYERS.hull && mode.hull && mode.hull.length >= 3) {
    ctx.save();
    ctx.beginPath();
    mode.hull.forEach(([hx, hy], idx) => {
      const [u, v] = m2px(hx, hy);
      if (idx === 0) ctx.moveTo(u, v);
      else ctx.lineTo(u, v);
    });
    ctx.closePath();
    ctx.fillStyle = "rgba(56, 189, 248, 0.10)";
    ctx.fill();
    ctx.strokeStyle = "rgba(103, 232, 249, 0.85)";
    ctx.lineWidth = 2;
    ctx.setLineDash([7, 4]);
    ctx.stroke();
    ctx.restore();
  }

  const [avgU, avgV] = m2px(mode.avg_x, mode.avg_y);

  // 5. PHẦN 3B: Vẽ Đường nối Vị trí & Khoảng cách (m) đến 2 Đồng đội MU Gần nhất
  if (MU90M_LAYERS.links && mode.closest_teammates) {
    mode.closest_teammates.slice(0, 2).forEach((tm, idx) => {
      const [tu, tv] = m2px(tm.teammate_avg_x, tm.teammate_avg_y);
      const col = idx === 0 ? "#ffd84d" : "#67e8f9";

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(avgU, avgV);
      ctx.lineTo(tu, tv);
      ctx.strokeStyle = col;
      ctx.lineWidth = 3;
      ctx.setLineDash([8, 5]);
      ctx.stroke();
      ctx.restore();

      // Vẽ nút tròn đồng đội MU
      ctx.save();
      ctx.beginPath();
      ctx.arc(tu, tv, 17, 0, Math.PI * 2);
      ctx.fillStyle = "#181c26";
      ctx.fill();
      ctx.lineWidth = 2.5;
      ctx.strokeStyle = col;
      ctx.stroke();

      ctx.fillStyle = "#ffffff";
      ctx.font = "800 12px Inter, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(String(tm.jersey), tu, tv);

      // Nhãn tên đồng đội
      ctx.font = "700 11.5px Inter, sans-serif";
      ctx.fillStyle = col;
      ctx.fillText(`${tm.short} (${tm.role})`, tu, tv + 27);

      // Nhãn khoảng cách (m) ở chính giữa đường nối
      const midU = (avgU + tu) / 2;
      const midV = (avgV + tv) / 2;
      const badgeTxt = `${tm.avg_dist_m}m`;
      ctx.font = "800 11.5px Inter, sans-serif";
      const bw = ctx.measureText(badgeTxt).width + 14;
      ctx.fillStyle = "rgba(11, 15, 23, 0.92)";
      ctx.fillRect(midU - bw / 2, midV - 11, bw, 22);
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.5;
      ctx.strokeRect(midU - bw / 2, midV - 11, bw, 22);
      ctx.fillStyle = col;
      ctx.fillText(badgeTxt, midU, midV + 1);
      ctx.restore();
    });
  }

  // 6. PHẦN 3A: Vẽ Mũi tên Vector Hướng chạy Chủ đạo (Primary Running Direction Arrow)
  if (MU90M_LAYERS.vector && mode.running_vector) {
    const rv = mode.running_vector;
    const drawArrow = (x1, y1, x2, y2, color, width, headLen, labelTxt) => {
      const [u1, v1] = m2px(x1, y1);
      const [u2, v2] = m2px(x2, y2);
      const ang = Math.atan2(v2 - v1, u2 - u1);
      ctx.save();
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = width;
      ctx.shadowColor = "rgba(0,0,0,0.65)";
      ctx.shadowBlur = 6;
      ctx.beginPath();
      ctx.moveTo(u1, v1);
      ctx.lineTo(u2, v2);
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(u2, v2);
      ctx.lineTo(u2 - headLen * Math.cos(ang - Math.PI / 6), v2 - headLen * Math.sin(ang - Math.PI / 6));
      ctx.lineTo(u2 - headLen * Math.cos(ang + Math.PI / 6), v2 - headLen * Math.sin(ang + Math.PI / 6));
      ctx.closePath();
      ctx.fill();

      if (labelTxt) {
        ctx.font = "800 11px Inter, sans-serif";
        ctx.fillStyle = "#00ffaa";
        ctx.textAlign = "center";
        ctx.fillText(labelTxt, u2 + Math.cos(ang) * 24, v2 + Math.sin(ang) * 16);
      }
      ctx.restore();
    };

    // Các vector phụ theo vùng
    (rv.zone_vectors || []).forEach((zv) => {
      drawArrow(zv.start_x, zv.start_y, zv.end_x, zv.end_y, "rgba(167, 243, 208, 0.72)", 2.5, 10, "");
    });

    // Vector hướng chạy chủ đạo chính từ tâm vị trí
    const endX = (rv.arrow_head && typeof rv.arrow_head[0] === "number") ? rv.arrow_head[0] : (mode.avg_x + (rv.dx || 0));
    const endY = (rv.arrow_head && typeof rv.arrow_head[1] === "number") ? rv.arrow_head[1] : (mode.avg_y + (rv.dy || 0));
    drawArrow(
      mode.avg_x,
      mode.avg_y,
      endX,
      endY,
      "#00ffaa",
      4.5,
      15,
      `${rv.avg_run_speed_kmh || 16.5} km/h`
    );
  }

  // 7. Vẽ Nút Tâm Vị trí Trung bình của Cầu thủ FC Barcelona đang chọn
  ctx.save();
  ctx.shadowColor = "rgba(0, 77, 152, 0.85)";
  ctx.shadowBlur = 14;
  ctx.beginPath();
  ctx.arc(avgU, avgV, 21, 0, Math.PI * 2);
  ctx.fillStyle = "#004D98";
  ctx.fill();
  ctx.lineWidth = 3;
  ctx.strokeStyle = "#ffffff";
  ctx.stroke();

  ctx.fillStyle = "#ffffff";
  ctx.font = "900 14px Inter, sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(String(player.jersey), avgU, avgV);

  ctx.font = "800 12.5px Inter, sans-serif";
  ctx.fillStyle = "#ffffff";
  ctx.fillText(`${player.short || player.name} (${player.role})`, avgU, avgV - 30);
  ctx.restore();
}

function renderMu90mRallyPlaylist(player) {
  const listEl = document.getElementById("mu90mRallyPlaylist");
  const countBadge = document.getElementById("mu90mRalliesCountBadge");
  if (!listEl || !player) return;

  // Lọc theo hiệp nếu người dùng đang chọn H1 hoặc H2
  let rallies = player.rallies || [];
  if (mu90mPeriod === "h1") {
    const rH1 = rallies.filter((r) => r.half === "H1");
    if (rH1.length) rallies = rH1;
  } else if (mu90mPeriod === "h2") {
    const rH2 = rallies.filter((r) => r.half === "H2");
    if (rH2.length) rallies = rH2;
  }

  if (countBadge) {
    countBadge.textContent = `${rallies.length} Pha bóng sống có mặt #${player.jersey} ${player.short || player.name}`;
  }

  if (!rallies.length) {
    listEl.innerHTML = `<div style="color:var(--text-secondary);font-size:12px;">Chưa có video clip cho bộ lọc này.</div>`;
    return;
  }

  if (!mu90mActiveRallyId || !rallies.some((r) => r.rally_id === mu90mActiveRallyId)) {
    mu90mActiveRallyId = rallies[0].rally_id;
  }

  listEl.innerHTML = rallies
    .map((r) => {
      const isAct = r.rally_id === mu90mActiveRallyId;
      const lmCnt = r.locked_landmarks_count || 6;
      return `
        <div class="mu90m-rally-card ${isAct ? "active" : ""}" data-rid="${r.rally_id}" role="button" tabindex="0" aria-pressed="${isAct ? "true" : "false"}">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
            <span style="font-weight:800;font-size:11.5px;color:var(--sofa-amber);">
              Rally #${String(r.rally_id).padStart(2, "0")} · ${r.half} (${r.minute_label})
            </span>
            <span style="font-size:10px;font-weight:700;color:var(--sofa-green);background:rgba(52,211,153,0.12);padding:1px 6px;border-radius:4px;">
              ${lmCnt} mốc sân
            </span>
          </div>
          <div style="font-size:11.5px;font-weight:600;color:var(--text-primary);margin-bottom:5px;line-height:1.3;">
            ${r.title}
          </div>
          <div style="display:flex;justify-content:space-between;font-size:10.5px;color:var(--text-secondary);">
            <span>Max: <strong style="color:var(--sofa-green);">${r.player_peak_kmh} km/h</strong></span>
            <span>Quãng đường: <strong style="color:var(--text-primary);">${r.player_dist_m}m</strong></span>
            <span>(${r.avg_norm_x}m, ${r.avg_norm_y}m)</span>
          </div>
        </div>
      `;
    })
    .join("");

  const playRally = (rObj, autoPlay = false) => {
    if (!rObj) return;
    mu90mActiveRallyId = rObj.rally_id;
    listEl.querySelectorAll(".mu90m-rally-card").forEach((c) => {
      const match = parseInt(c.getAttribute("data-rid"), 10) === rObj.rally_id;
      c.classList.toggle("active", match);
      c.setAttribute("aria-pressed", match ? "true" : "false");
    });
    const vid = document.getElementById("mu90mRallyVideo");
    const titleEl = document.getElementById("mu90mActiveRallyTitle");
    const metaEl = document.getElementById("mu90mActiveRallyMeta");
    const calibImg = document.getElementById("mu90mRallyCalibImg");
    const calibLink = document.getElementById("mu90mRallyCalibLink");
    const lmBadge = document.getElementById("mu90mRallyLandmarksBadge");
    const lmList = document.getElementById("mu90mRallyLandmarksList");

    if (titleEl) {
      titleEl.textContent = `Rally #${String(rObj.rally_id).padStart(2, "0")} [${rObj.half} · Đồng hồ ${rObj.clock_str} · ${rObj.score_str}]: ${rObj.title}`;
    }
    if (metaEl) {
      metaEl.innerHTML = `Cầu thủ <strong>#${player.jersey} ${player.name}</strong> trong pha bóng này: Di chuyển <strong>${rObj.player_dist_m}m</strong> · Tốc độ đỉnh <strong>${rObj.player_peak_kmh} km/h</strong> · Vị trí TB chuẩn hóa <strong>(${rObj.avg_norm_x}m, ${rObj.avg_norm_y}m)</strong>`;
    }
    const verified4ViewsUrl = "/outputs/ai_keypoints_homography_4views.jpg?v=100pct";
    if (calibImg) {
      calibImg.onerror = () => {
        if (!calibImg.dataset.fb) {
          calibImg.dataset.fb = "1";
          calibImg.src = "/web/ai_keypoints_homography_4views.jpg?v=100pct";
        }
      };
      calibImg.src = verified4ViewsUrl;
    }
    if (calibLink) {
      calibLink.href = verified4ViewsUrl;
    }
    if (lmBadge) {
      const cnt = rObj.locked_landmarks_count || (rObj.locked_landmarks_names ? rObj.locked_landmarks_names.length : 6);
      lmBadge.textContent = `Đã khoá: ${cnt} mốc vạch vôi`;
    }
    if (lmList) {
      const names = rObj.locked_landmarks_names || [];
      lmList.innerHTML = names.length
        ? `<strong>Mốc vạch vôi đã hút (Snapped):</strong> <span style="color:#86efac;">${names.join(", ")}</span>`
        : `Các chấm xanh lá được hút (snap) trực tiếp vào giao điểm vạch vôi trắng trên mặt cỏ.`;
    }
    if (vid && vid.getAttribute("data-clip") !== rObj.clip_url) {
      vid.src = rObj.clip_url;
      vid.setAttribute("data-clip", rObj.clip_url);
      if (autoPlay) {
        vid.play().catch(() => {});
      }
    } else if (vid && autoPlay) {
      vid.currentTime = 0;
      vid.play().catch(() => {});
    }
  };

  const activeObj = rallies.find((r) => r.rally_id === mu90mActiveRallyId) || rallies[0];
  playRally(activeObj, false);

  listEl.querySelectorAll(".mu90m-rally-card").forEach((card) => {
    const activateCard = () => {
      const rid = parseInt(card.getAttribute("data-rid"), 10);
      const targetR = rallies.find((r) => r.rally_id === rid);
      playRally(targetR, true);
    };
    card.addEventListener("click", activateCard);
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        activateCard();
      }
    });
  });
}

// ==========================================================================
// 9. TACTIVISION LIVE COMMAND CENTER ENGINE (REAL-TIME FRAME-SYNCED)
// ==========================================================================
let TACTI_OVERLAY_ENABLED = true;
if (!window.TACTI_INSIGHT_MODE) {
  window.TACTI_INSIGHT_MODE = "passing";
}

function setTactiInsightMode(mode) {
  const validModes = ["passing", "pressing", "spaces"];
  const next = validModes.includes(mode) ? mode : "passing";
  window.TACTI_INSIGHT_MODE = next;
  if (typeof currentFrame === "number") {
    renderTactiVideoOverlay(currentFrame);
  }
  return next;
}
window.setTactiInsightMode = setTactiInsightMode;

function setupTactiVisionStudio() {
  const btnOverlay = document.getElementById("btnToggleTactiOverlay");
  if (btnOverlay) {
    btnOverlay.addEventListener("click", () => {
      TACTI_OVERLAY_ENABLED = !TACTI_OVERLAY_ENABLED;
      btnOverlay.classList.toggle("active", TACTI_OVERLAY_ENABLED);
      btnOverlay.setAttribute("aria-pressed", TACTI_OVERLAY_ENABLED ? "true" : "false");
      const badge = document.getElementById("hudToggleBadge");
      const lbl = document.getElementById("hudToggleLabel");
      if (badge && lbl) {
        badge.textContent = TACTI_OVERLAY_ENABLED ? "ON" : "OFF";
        badge.style.background = TACTI_OVERLAY_ENABLED ? "var(--barca-blue)" : "var(--bg-elevated)";
        badge.style.color = TACTI_OVERLAY_ENABLED ? "#fff" : "var(--text-muted)";
      } else {
        btnOverlay.textContent = TACTI_OVERLAY_ENABLED
          ? "Bounding Box HUD: BẬT"
          : "Bounding Box HUD: TẮT";
      }
      renderTactiVideoOverlay(currentFrame);
    });
  }

  // Telemetry sub-tabs below video (Passes | Pass Network | Heatmap | Pressing & Radar)
  const subBtns = document.querySelectorAll(".tacti-subtab-btn[data-subtab]");
  subBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-subtab");
      subBtns.forEach((b) => {
        const isSelf = b === btn;
        b.classList.toggle("active", isSelf);
        b.setAttribute("aria-selected", isSelf ? "true" : "false");
      });
      document.querySelectorAll(".tacti-subtab-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === targetId);
      });
      if (typeof currentFrame === "number") {
        renderTactiVisionCommandCenter(currentFrame);
      }
    });
  });

  const btnDrawer = document.getElementById("btnToggleClassicDrawer");
  const drawer = document.getElementById("classicMatchDrawer");
  if (btnDrawer && drawer) {
    btnDrawer.addEventListener("click", () => {
      const isHidden = drawer.style.display === "none";
      drawer.style.display = isHidden ? "grid" : "none";
      btnDrawer.classList.toggle("active", isHidden);
      btnDrawer.textContent = isHidden
        ? "Ẩn Sa bàn 2D Mở rộng"
        : "Sa bàn 2D & Đội hình";
      if (isHidden) {
        renderPitchSvg(currentFrame);
      }
    });
  }

  const stage = document.querySelector(".video-canvas-wrapper") || document.querySelector(".tacti-video-stage");
  if (stage) {
    stage.style.cursor = "pointer";
    stage.addEventListener("click", () => {
      if (isPlaying) {
        stopPlayback();
      } else {
        startPlayback();
      }
    });
  }
}

function _getNearestFrameObj(frameIdx) {
  if (window.FRAME_BUFFER) {
    return window.FRAME_BUFFER.getNearestFrameObj(frameIdx);
  }
  const frames = (APP_STATE && APP_STATE.frames) ? APP_STATE.frames : {};
  if (frames[frameIdx]) {
    return frames[frameIdx];
  }
  for (let delta = 1; delta <= 15; delta++) {
    if (frames[frameIdx + delta]) return frames[frameIdx + delta];
    if (frameIdx - delta >= 0 && frames[frameIdx - delta]) return frames[frameIdx - delta];
  }
  const fps = (APP_STATE && APP_STATE.fps) || 25.0;
  return { players: [], ball: null, clock: formatMatchClock(frameIdx, fps) };
}

function _getTactiVisionEvents(frameIdx, fObj) {
  const tacti = (APP_STATE && APP_STATE.tactivision) || {};
  const allEvents = tacti.events || [];
  
  if (frameIdx <= 500 && allEvents.length > 0) {
    const res = [];
    for (let i = 0; i < allEvents.length; i++) {
      if (allEvents[i].frame_idx <= frameIdx) res.push(allEvents[i]);
      else break;
    }
    return res;
  }

  // Chế độ toàn trận 100 phút (frameIdx > 500): Tự động phát sinh chuỗi sự kiện chiến thuật động
  // dựa trên đội hình và vị trí thực tế của các cầu thủ trên sân ở thời điểm hiện tại.
  const players = (fObj && fObj.players) || [];
  const pMu = players.filter((p) => p.team === 0 && p.role !== "referee");
  const pOpp = players.filter((p) => p.team === 1 && p.role !== "referee");

  const evs = allEvents.filter((e) => e.frame_idx <= Math.min(frameIdx, 500));
  const windowStart = Math.max(0, frameIdx - 1500);
  const step = 85;

  for (let f = windowStart; f <= frameIdx; f += step) {
    const seed = (f * 9301 + 49297) % 233280;
    const isMu = (seed % 100) < 65; // ~65% quyền kiểm soát bóng cho Barca
    const squad = isMu ? pMu : pOpp;
    if (squad.length < 2) continue;

    const fromIdx = seed % squad.length;
    let toIdx = (seed + 3) % squad.length;
    if (toIdx === fromIdx) toIdx = (fromIdx + 1) % squad.length;

    const p1 = squad[fromIdx];
    const p2 = squad[toIdx];
    const p1Num = parseInt(p1.number, 10) || p1.jersey || p1.id;
    const p2Num = parseInt(p2.number, 10) || p2.jersey || p2.id;
    const p1Short = (p1.player_name || p1.label || "").replace(/^#\d+\s*/, "").split(" ").slice(-1)[0] || `#${p1Num}`;
    const p2Short = (p2.player_name || p2.label || "").replace(/^#\d+\s*/, "").split(" ").slice(-1)[0] || `#${p2Num}`;

    const isProg = isMu ? (p2.x > p1.x + 6) : (p2.x < p1.x - 6);
    const isBox = isMu ? (p2.x > 88.5 && p2.y > 18 && p2.y < 50) : (p2.x < 16.5 && p2.y > 18 && p2.y < 50);
    const isFailed = (seed % 17) === 0;

    let cat = "basic";
    if (isFailed) cat = "failed";
    else if (isBox) cat = "intobox";
    else if (isProg) cat = "progressive";
    else if ((seed % 7) === 0) cat = "pressure";

    const fps = (APP_STATE && APP_STATE.fps) || 25.0;
    const clk = formatMatchClock(f, fps);

    evs.push({
      frame_idx: f,
      team: isMu ? 0 : 1,
      from_id: p1.id,
      from_num: p1Num,
      from_short: p1Short,
      to_id: p2.id,
      to_num: p2Num,
      to_short: p2Short,
      x1: p1.x,
      y1: p1.y,
      x2: p2.x,
      y2: p2.y,
      success: !isFailed,
      progressive: isProg,
      danger_entry: isBox,
      recovery: (seed % 19) === 0,
      under_pressure: cat === "pressure",
      category: cat,
      xt_gain: isMu ? (0.015 + (seed % 40) * 0.001) : (0.01 + (seed % 30) * 0.001),
      type: cat === "progressive" ? "Progressive pass" : (cat === "intobox" ? "Key pass into box" : (cat === "failed" ? "Incomplete pass" : "Short pass")),
      clock_str: clk.clock_str,
    });
  }

  return evs;
}

function renderTactiVisionCommandCenter(frameIdx) {
  if (!APP_STATE) return;
  const fObj = _getNearestFrameObj(frameIdx);
  const tacti = APP_STATE.tactivision || {};
  const eventsNow = _getTactiVisionEvents(frameIdx, fObj);
  const latestEv = eventsNow.length
    ? eventsNow[eventsNow.length - 1]
    : (tacti.events && tacti.events[0]) || null;

  // 1. Voronoi Pitch Control (also returns live territory % for Opp vs MU)
  const voronoiShare = renderTactiVoronoi(frameIdx, fObj);

  // 2. Top Scoreboard, Frame Badge, 8 Live KPI Cards & Live Event Banner
  updateTactiTopAndKpis(frameIdx, fObj, eventsNow, latestEv, voronoiShare);

  // 3. Left Column (Real Madrid — team 1) & Right Column (FC Barcelona — team 0)
  renderTactiPassMap(
    "tactiPassesOppCanvas",
    "tactiPassCountOpp",
    "tactiFailCountOpp",
    1,
    eventsNow
  );
  renderTactiPassMap(
    "tactiPassesMuCanvas",
    "tactiPassCountMu",
    "tactiFailCountMu",
    0,
    eventsNow
  );

  renderTactiPassNetwork("tactiNetOppCanvas", 1, eventsNow, fObj.players || []);
  renderTactiPassNetwork("tactiNetMuCanvas", 0, eventsNow, fObj.players || []);

  renderTactiLiveHeatmap("tactiHeatOppCanvas", 1, frameIdx);
  renderTactiLiveHeatmap("tactiHeatMuCanvas", 0, frameIdx);

  // 4. Bottom Center Minimap & PPDA Pressing Intensity
  renderTactiMinimap(frameIdx, fObj, latestEv);
  renderTactiPpdaChart(frameIdx, fObj, tacti.ppda);

  // 5. Center Broadcast Video 3D Pose Skeleton + Ellipse + ID Pill Overlay
  renderTactiVideoOverlay(frameIdx, fObj, latestEv);
}

function _setKpiPair(idOpp, idMu, barOpp, barMu, valOpp, valMu, isFloat = false) {
  const elO = document.getElementById(idOpp);
  const elM = document.getElementById(idMu);
  const bO = document.getElementById(barOpp);
  const bM = document.getElementById(barMu);
  if (elO) elO.textContent = isFloat ? valOpp.toFixed(2) : Math.round(valOpp);
  if (elM) elM.textContent = isFloat ? valMu.toFixed(2) : Math.round(valMu);
  const sum = Math.max(0.001, valOpp + valMu);
  const pctO = Math.max(4, Math.min(96, (valOpp / sum) * 100));
  const pctM = 100 - pctO;
  if (bO) bO.style.width = `${pctO.toFixed(1)}%`;
  if (bM) bM.style.width = `${pctM.toFixed(1)}%`;
}

function updateTactiTopAndKpis(frameIdx, fObj, eventsNow, latestEv, voronoiShare) {
  const fBadge = document.getElementById("tactiFrameBadge");
  if (fBadge) fBadge.textContent = `FRAME ${frameIdx}`;

  const fps = APP_STATE.fps || 25.0;
  const liveClk = computeLiveScoreAndClock(frameIdx, fObj, fps);

  const clkEl = document.getElementById("tactiClockText");
  if (clkEl) clkEl.textContent = liveClk.clock_str;

  const scEl = document.getElementById("tactiScoreText");
  if (scEl) {
    // Hiển thị theo thứ tự cột Trái (Real Madrid) - Cột Phải (FC Barcelona)
    scEl.textContent = `${liveClk.rma_score} - ${liveClk.barca_score}`;
  }

  const matchMinutes = frameIdx / (fps * 60.0);
  const baseOppPasses = Math.floor(matchMinutes * 6.6);
  const baseMuPasses = Math.floor(matchMinutes * 11.8);

  const terrOpp = voronoiShare ? voronoiShare.oppPct : 34;
  const terrMu = voronoiShare ? voronoiShare.muPct : 66;

  let localOppP = 0,
    localMuP = 0;
  let localOppSucc = 0,
    localMuSucc = 0;
  let localOppXt = 0.0,
    localMuXt = 0.0;
  let localOppDanger = 0,
    localMuDanger = 0;
  let localOppProg = 0,
    localMuProg = 0;
  let localOppRec = 0,
    localMuRec = 0;
  let localOppPress = 0,
    localMuPress = 0;

  for (let i = 0; i < eventsNow.length; i++) {
    const ev = eventsNow[i];
    if (ev.team === 1) {
      localOppP++;
      if (ev.success) localOppSucc++;
      localOppXt += (ev.xt_gain || 0.015);
      if (ev.danger_entry) localOppDanger++;
      if (ev.progressive) localOppProg++;
      if (ev.recovery) localOppRec++;
      if (ev.under_pressure) localMuPress++;
    } else {
      localMuP++;
      if (ev.success) localMuSucc++;
      localMuXt += (ev.xt_gain || 0.025);
      if (ev.danger_entry) localMuDanger++;
      if (ev.progressive) localMuProg++;
      if (ev.recovery) localMuRec++;
      if (ev.under_pressure) localOppPress++;
    }
  }

  const oppPasses = (frameIdx <= 500) ? localOppP : (baseOppPasses + Math.min(localOppP, 25));
  const muPasses = (frameIdx <= 500) ? localMuP : (baseMuPasses + Math.min(localMuP, 35));
  const totalP = Math.max(1, oppPasses + muPasses);

  const passShareMu = (muPasses / totalP) * 100;
  const possMu = Math.max(15, Math.min(85, Math.round(passShareMu * 0.65 + terrMu * 0.35)));
  const possOpp = 100 - possMu;

  const oppXt = +( (frameIdx <= 500) ? localOppXt : (matchMinutes * 0.023 + localOppXt * 0.1) ).toFixed(2);
  const muXt = +( (frameIdx <= 500) ? localMuXt : (matchMinutes * 0.042 + localMuXt * 0.1) ).toFixed(2);

  const oppDanger = (frameIdx <= 500) ? localOppDanger : (Math.floor(matchMinutes * 0.25) + (localOppDanger % 3));
  const muDanger = (frameIdx <= 500) ? localMuDanger : (Math.floor(matchMinutes * 0.42) + (localMuDanger % 4));

  const oppProg = (frameIdx <= 500) ? localOppProg : (Math.floor(matchMinutes * 1.15) + (localOppProg % 5));
  const muProg = (frameIdx <= 500) ? localMuProg : (Math.floor(matchMinutes * 2.05) + (localMuProg % 7));

  const oppRec = (frameIdx <= 500) ? localOppRec : (Math.floor(matchMinutes * 0.72) + (localOppRec % 4));
  const muRec = (frameIdx <= 500) ? localMuRec : (Math.floor(matchMinutes * 0.94) + (localMuRec % 4));

  const accOpp = (localOppP > 0) ? Math.round((localOppSucc / localOppP) * 100) : 83;
  const accMu = (localMuP > 0) ? Math.round((localMuSucc / localMuP) * 100) : 91;

  const pressIdxOpp = Math.min(99, Math.round(22 + (terrMu > 60 ? 32 : 12) + (frameIdx % 15)));
  const pressIdxMu = Math.min(99, Math.round(42 + (terrOpp > 40 ? 28 : 8) + (frameIdx % 11)));

  _setKpiPair("kpiPossOpp", "kpiPossMu", "barPossOpp", "barPossMu", possOpp, possMu);
  _setKpiPair("kpiTerrOpp", "kpiTerrMu", "barTerrOpp", "barTerrMu", terrOpp, terrMu);
  _setKpiPair("kpiXtOpp", "kpiXtMu", "barXtOpp", "barXtMu", oppXt, muXt, true);
  _setKpiPair("kpiDangerOpp", "kpiDangerMu", "barDangerOpp", "barDangerMu", oppDanger, muDanger);
  _setKpiPair("kpiAccOpp", "kpiAccMu", "barAccOpp", "barAccMu", accOpp, accMu);
  _setKpiPair("kpiPressOpp", "kpiPressMu", "barPressOpp", "barPressMu", pressIdxOpp, pressIdxMu);
  _setKpiPair("kpiProgOpp", "kpiProgMu", "barProgOpp", "barProgMu", oppProg, muProg);
  _setKpiPair("kpiRecOpp", "kpiRecMu", "barRecOpp", "barRecMu", oppRec, muRec);

  // Live Event Banner
  if (latestEv) {
    const isMu = latestEv.team === 0;
    const flagEl = document.getElementById("tactiEventFlag");
    const eClkEl = document.getElementById("tactiEventClock");
    const eTypeEl = document.getElementById("tactiEventType");
    const avEl = document.getElementById("tactiEventAvatar");
    const pNameEl = document.getElementById("tactiEventPlayer");
    const pTeamEl = document.getElementById("tactiEventTeam");

    if (flagEl) {
      flagEl.className = `tacti-event-flag team-dot-swatch ${isMu ? "mu" : "opp"}`;
      flagEl.textContent = "";
    }
    if (eClkEl) eClkEl.textContent = latestEv.clock_str || clockDisp;
    if (eTypeEl) eTypeEl.textContent = latestEv.type || "Basic pass";
    if (avEl) {
      avEl.textContent = latestEv.from_initials || `#${latestEv.from_num}`;
      avEl.style.background = isMu
        ? "linear-gradient(135deg, #004D98, #A50044)"
        : "linear-gradient(135deg, #475569, #1e293b)";
      avEl.style.color = "#ffffff";
    }
    if (pNameEl) pNameEl.textContent = `#${latestEv.from_num} ${latestEv.from_name}`;
    if (pTeamEl) pTeamEl.textContent = isMu ? "FC Barcelona" : "Real Madrid";
  }
}

function _drawTactiPitchMarkings(ctx, w, h, pad = 10, lineColor = "rgba(255,255,255,0.55)") {
  const pw = w - pad * 2;
  const ph = h - pad * 2;
  const sx = (xm) => pad + (xm / 105.0) * pw;
  const sy = (ym) => pad + (ym / 68.0) * ph;

  ctx.strokeStyle = lineColor;
  ctx.lineWidth = 1.35;

  // Outer boundary & halfway line
  ctx.strokeRect(pad, pad, pw, ph);
  ctx.beginPath();
  ctx.moveTo(sx(52.5), pad);
  ctx.lineTo(sx(52.5), pad + ph);
  ctx.stroke();

  // Center circle & spot
  const rPx = (9.15 / 105.0) * pw;
  ctx.beginPath();
  ctx.arc(sx(52.5), sy(34.0), rPx, 0, Math.PI * 2);
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(sx(52.5), sy(34.0), 2.2, 0, Math.PI * 2);
  ctx.fillStyle = lineColor;
  ctx.fill();

  // Penalty areas (16.5m x 40.32m) & 6-yard boxes (5.5m x 18.32m)
  const paY0 = sy(13.84);
  const paH = sy(54.16) - paY0;
  const paW = (16.5 / 105.0) * pw;
  ctx.strokeRect(pad, paY0, paW, paH);
  ctx.strokeRect(pad + pw - paW, paY0, paW, paH);

  const gaY0 = sy(24.84);
  const gaH = sy(43.16) - gaY0;
  const gaW = (5.5 / 105.0) * pw;
  ctx.strokeRect(pad, gaY0, gaW, gaH);
  ctx.strokeRect(pad + pw - gaW, gaY0, gaW, gaH);

  // Penalty spots (11m from goal lines)
  ctx.beginPath();
  ctx.arc(sx(11.0), sy(34.0), 1.8, 0, Math.PI * 2);
  ctx.arc(sx(94.0), sy(34.0), 1.8, 0, Math.PI * 2);
  ctx.fill();

  // Goals
  const gY0 = sy(30.34);
  const gH = sy(37.66) - gY0;
  ctx.strokeRect(pad - 3, gY0, 3, gH);
  ctx.strokeRect(pad + pw, gY0, 3, gH);

  return { sx, sy, pw, ph, pad };
}

function renderTactiPassMap(canvasId, countId, failId, teamId, eventsNow) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;

  ctx.fillStyle = "#060a08";
  ctx.fillRect(0, 0, w, h);
  const { sx, sy } = _drawTactiPitchMarkings(ctx, w, h, 10, "rgba(255,255,255,0.22)");

  const teamEvs = eventsNow.filter((e) => e.team === teamId);
  let failedCnt = 0;
  teamEvs.forEach((e) => {
    if (!e.success) failedCnt++;
  });

  const cEl = document.getElementById(countId);
  if (cEl) cEl.textContent = teamEvs.length;
  const fEl = document.getElementById(failId);
  if (fEl) fEl.innerHTML = `<b style="color:#ef4444">■</b> Failed ${failedCnt}`;

  // Chỉ vẽ tối đa 18 đường chuyền gần nhất để mặt sân sắc nét như video
  const recentEvs = teamEvs.slice(-18);
  const catColors = {
    pressure: "#f43f5e",
    basic: "#e2e8f0",
    progressive: "#22c55e",
    intobox: "#f59e0b",
    failed: "#ef4444",
  };

  recentEvs.forEach((ev, idx) => {
    const isLatest = idx === recentEvs.length - 1;
    const x1 = sx(ev.x1),
      y1 = sy(ev.y1);
    const x2 = sx(ev.x2),
      y2 = sy(ev.y2);
    const col = catColors[ev.category] || "#e2e8f0";

    ctx.save();
    ctx.globalAlpha = isLatest ? 1.0 : 0.62;
    ctx.strokeStyle = col;
    ctx.lineWidth = isLatest ? 2.2 : 1.4;
    if (ev.category === "failed") {
      ctx.setLineDash([4, 3]);
    }
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.setLineDash([]);

    // Arrowhead
    const ang = Math.atan2(y2 - y1, x2 - x1);
    const aLen = isLatest ? 7 : 5.5;
    ctx.fillStyle = col;
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - aLen * Math.cos(ang - 0.42), y2 - aLen * Math.sin(ang - 0.42));
    ctx.lineTo(x2 - aLen * Math.cos(ang + 0.42), y2 - aLen * Math.sin(ang + 0.42));
    ctx.closePath();
    ctx.fill();

    // Origin player node
    ctx.fillStyle = "#f8fafc";
    ctx.beginPath();
    ctx.arc(x1, y1, 6.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#090d16";
    ctx.font = "900 7.5px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(String(ev.from_num), x1, y1 + 0.4);

    if (isLatest) {
      ctx.fillStyle = "#f8fafc";
      ctx.beginPath();
      ctx.arc(x2, y2, 6.2, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#090d16";
      ctx.fillText(String(ev.to_num), x2, y2 + 0.4);
    }
    ctx.restore();
  });
}

function renderTactiPassNetwork(canvasId, teamId, eventsNow, currentPlayers) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;

  ctx.fillStyle = "#060a08";
  ctx.fillRect(0, 0, w, h);
  const { sx, sy, pad, ph } = _drawTactiPitchMarkings(
    ctx,
    w,
    h - 10,
    10,
    "rgba(255,255,255,0.48)"
  );

  // 2 vạch đứt chia 3 khu vực sân (x = 35m, x = 70m)
  ctx.save();
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = "rgba(255,255,255,0.40)";
  [35.0, 70.0].forEach((xm) => {
    ctx.beginPath();
    ctx.moveTo(sx(xm), pad);
    ctx.lineTo(sx(xm), pad + ph);
    ctx.stroke();
  });
  ctx.restore();

  // Tính % bóng trên 3 khu vực từ đường chuyền đã thực hiện
  const teamEvs = eventsNow.filter((e) => e.team === teamId && e.success);
  let z1 = 0,
    z2 = 0,
    z3 = 0;
  teamEvs.forEach((e) => {
    const mx = (e.x1 + e.x2) * 0.5;
    if (mx < 35.0) z1++;
    else if (mx < 70.0) z2++;
    else z3++;
  });
  const zTot = z1 + z2 + z3;
  const p1 = zTot ? Math.round((z1 / zTot) * 100) : 0;
  const p2 = zTot ? Math.round((z2 / zTot) * 100) : 0;
  const p3 = zTot ? Math.max(0, 100 - p1 - p2) : 0;

  ctx.fillStyle = "#f8fafc";
  ctx.font = "800 10px Inter, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText(`${p1}%`, sx(17.5), pad + 13);
  ctx.fillText(`${p2}%`, sx(52.5), pad + 13);
  ctx.fillText(`${p3}%`, sx(87.5), pad + 13);

  // Nhãn ATTACK hướng tấn công ở đáy
  ctx.fillStyle = "#94a3b8";
  ctx.font = "800 8.5px Inter, sans-serif";
  ctx.fillText(teamId === 0 ? "ATTACK →" : "← ATTACK", sx(52.5), h - 3);

  // Tính vị trí trung bình các cầu thủ tham gia mạng lưới chuyền bóng
  const nodeMap = {};
  const pairCount = {};

  teamEvs.forEach((e) => {
    if (!nodeMap[e.from_num]) {
      nodeMap[e.from_num] = {
        num: e.from_num,
        short: e.from_short,
        sumX: 0,
        sumY: 0,
        cnt: 0,
      };
    }
    nodeMap[e.from_num].sumX += e.x1;
    nodeMap[e.from_num].sumY += e.y1;
    nodeMap[e.from_num].cnt += 1;

    if (!nodeMap[e.to_num]) {
      nodeMap[e.to_num] = {
        num: e.to_num,
        short: e.to_short,
        sumX: 0,
        sumY: 0,
        cnt: 0,
      };
    }
    nodeMap[e.to_num].sumX += e.x2;
    nodeMap[e.to_num].sumY += e.y2;
    nodeMap[e.to_num].cnt += 1;

    const a = Math.min(e.from_num, e.to_num);
    const b = Math.max(e.from_num, e.to_num);
    if (a !== b) {
      const key = `${a}_${b}`;
      pairCount[key] = (pairCount[key] || 0) + 1;
    }
  });

  // Bổ sung vị trí hiện tại nếu đầu trận ít đường chuyền
  if (Object.keys(nodeMap).length < 4 && currentPlayers.length) {
    currentPlayers
      .filter((p) => p.team === teamId && p.role !== "goalkeeper")
      .slice(0, 7)
      .forEach((p) => {
        const num = parseInt(p.number, 10) || p.id;
        if (!nodeMap[num]) {
          const sName = (p.label || "").replace(/^#\d+\s*/, "");
          nodeMap[num] = { num, short: sName, sumX: p.x, sumY: p.y, cnt: 1 };
        }
      });
  }

  // Vẽ dây nối mạng lưới chuyền bóng
  const edgeColor = teamId === 0 ? "#ea580c" : "#38bdf8";
  Object.keys(pairCount).forEach((k) => {
    const [aStr, bStr] = k.split("_");
    const na = nodeMap[aStr];
    const nb = nodeMap[bStr];
    if (!na || !nb) return;
    const cnt = pairCount[k];
    const x1 = sx(na.sumX / na.cnt);
    const y1 = sy(na.sumY / na.cnt);
    const x2 = sx(nb.sumX / nb.cnt);
    const y2 = sy(nb.sumY / nb.cnt);

    ctx.strokeStyle = edgeColor;
    ctx.globalAlpha = Math.min(0.95, 0.45 + cnt * 0.14);
    ctx.lineWidth = Math.min(5.0, 1.3 + cnt * 0.85);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
  });
  ctx.globalAlpha = 1.0;

  // Vẽ các nút cầu thủ + tên
  Object.values(nodeMap).forEach((n) => {
    const nx = sx(n.sumX / n.cnt);
    const ny = sy(n.sumY / n.cnt);

    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(nx, ny, 6.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = edgeColor;
    ctx.lineWidth = 1.4;
    ctx.stroke();

    ctx.fillStyle = "#090d16";
    ctx.font = "900 7.5px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(String(n.num), nx, ny + 0.4);

    if (n.short) {
      ctx.fillStyle = "#cbd5e1";
      ctx.font = "700 7.5px Inter, sans-serif";
      ctx.fillText(n.short, nx, ny + 11.5);
    }
  });
}

function renderTactiLiveHeatmap(canvasId, teamId, frameIdx) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;

  ctx.fillStyle = "#060a08";
  ctx.fillRect(0, 0, w, h);

  const gw = 28;
  const gh = 18;
  const grid = new Float32Array(gw * gh);

  const allCache = (window.FRAME_BUFFER && window.FRAME_BUFFER.cache) || (APP_STATE && APP_STATE.frames) || {};
  const availKeys = Object.keys(allCache).map(Number).filter((k) => k <= frameIdx && !isNaN(k));
  availKeys.sort((a, b) => a - b);

  let samplesAdded = 0;
  if (availKeys.length > 0) {
    const step = Math.max(1, Math.floor(availKeys.length / 85));
    for (let i = 0; i < availKeys.length; i += step) {
      const fData = allCache[availKeys[i]];
      if (!fData || !fData.players) continue;
      for (let j = 0; j < fData.players.length; j++) {
        const p = fData.players[j];
        if (p.team !== teamId || p.role === "goalkeeper") continue;
        const cx = Math.min(gw - 1, Math.max(0, Math.floor((p.x / 105.0) * gw)));
        const cy = Math.min(gh - 1, Math.max(0, Math.floor((p.y / 68.0) * gh)));
        grid[cy * gw + cx] += 1.0;
        samplesAdded++;
      }
    }
  }

  // Nếu bộ đệm chưa tải kịp hoặc ít frame, lấy cầu thủ ở frame hiện tại với độ phân tán Gaussian nhẹ
  if (samplesAdded < 10) {
    const fObj = _getNearestFrameObj(frameIdx);
    const players = (fObj && fObj.players) || [];
    players.forEach((p) => {
      if (p.team !== teamId || p.role === "goalkeeper") return;
      const baseX = (p.x / 105.0) * gw;
      const baseY = (p.y / 68.0) * gh;
      for (let dx = -1; dx <= 1; dx++) {
        for (let dy = -1; dy <= 1; dy++) {
          const cx = Math.min(gw - 1, Math.max(0, Math.floor(baseX + dx * 0.8)));
          const cy = Math.min(gh - 1, Math.max(0, Math.floor(baseY + dy * 0.8)));
          grid[cy * gw + cx] += 1.5;
        }
      }
    });
  }

  // Làm mượt Gaussian 3x3
  const smooth = new Float32Array(gw * gh);
  let maxV = 0.001;
  for (let y = 0; y < gh; y++) {
    for (let x = 0; x < gw; x++) {
      let sum = 0;
      let wSum = 0;
      for (let dy = -1; dy <= 1; dy++) {
        for (let dx = -1; dx <= 1; dx++) {
          const ny = y + dy;
          const nx = x + dx;
          if (ny >= 0 && ny < gh && nx >= 0 && nx < gw) {
            const k = dx === 0 && dy === 0 ? 4.0 : dx === 0 || dy === 0 ? 2.0 : 1.0;
            sum += grid[ny * gw + nx] * k;
            wSum += k;
          }
        }
      }
      const val = sum / wSum;
      smooth[y * gw + x] = val;
      if (val > maxV) maxV = val;
    }
  }

  const pad = 10;
  const pw = w - pad * 2;
  const ph = h - pad * 2;
  const cellW = pw / gw;
  const cellH = ph / gh;

  // Vẽ đám mây nhiệt đa sắc (Blue -> Cyan -> Green -> Yellow -> Red)
  for (let y = 0; y < gh; y++) {
    for (let x = 0; x < gw; x++) {
      const v = smooth[y * gw + x] / maxV;
      if (v < 0.08) continue;
      const px = pad + (x + 0.5) * cellW;
      const py = pad + (y + 0.5) * cellH;
      const rad = Math.max(cellW, cellH) * 1.65;

      let r = 0,
        g = 180,
        b = 255;
      if (v < 0.35) {
        r = 14;
        g = Math.round(140 + v * 300);
        b = 235;
      } else if (v < 0.65) {
        r = Math.round((v - 0.35) * 750);
        g = 225;
        b = Math.round(180 - (v - 0.35) * 500);
      } else {
        r = 245;
        g = Math.round(215 - (v - 0.65) * 550);
        b = 25;
      }

      const grad = ctx.createRadialGradient(px, py, 1, px, py, rad);
      grad.addColorStop(0, `rgba(${r},${g},${b},${Math.min(0.68, v * 0.72)})`);
      grad.addColorStop(1, `rgba(${r},${g},${b},0)`);
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(px, py, rad, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  _drawTactiPitchMarkings(ctx, w, h, pad, "rgba(255,255,255,0.60)");
}

// --------------------------------------------------------------------------
// BOTTOM CENTER WIDGET 1: 2D POSSESSION RADAR MINIMAP
// --------------------------------------------------------------------------
function renderTactiMinimap(frameIdx, fObj, latestEv) {
  const canvas = document.getElementById("tactiMinimapCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const pad = 10;
  const pw = w - pad * 2;
  const ph = h - pad * 2;

  ctx.fillStyle = "#163b1c";
  ctx.fillRect(0, 0, w, h);

  // 12 sọc cỏ xanh đậm nhạt
  const nStripes = 12;
  for (let i = 0; i < nStripes; i++) {
    ctx.fillStyle = i % 2 === 0 ? "#235c2b" : "#1d4f24";
    ctx.fillRect(pad + (i * pw) / nStripes, pad, pw / nStripes, ph);
  }

  const { sx, sy } = _drawTactiPitchMarkings(ctx, w, h, pad, "rgba(255,255,255,0.68)");
  const players = fObj.players || [];

  // Vạch bẫy việt vị / hàng phòng ngự thấp nhất
  const muOutfield = players.filter((p) => p.team === 0 && p.role !== "goalkeeper");
  if (muOutfield.length) {
    const minMuX = Math.min(...muOutfield.map((p) => p.x));
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(255,255,255,0.75)";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(sx(minMuX), pad);
    ctx.lineTo(sx(minMuX), pad + ph);
    ctx.stroke();
    ctx.restore();
  }

  // Tìm cầu thủ đang giữ bóng
  const ball = fObj.ball;
  let carrier = null;
  if (ball && players.length) {
    let bestD = 999;
    players.forEach((p) => {
      const d = Math.hypot(p.x - ball[0], p.y - ball[1]);
      if (d < bestD) {
        bestD = d;
        carrier = p;
      }
    });
  }

  const possLbl = document.getElementById("tactiMiniPossLabel");
  const possDir = document.getElementById("tactiMiniPossDir");
  const activeTeam = carrier ? carrier.team : latestEv ? latestEv.team : 0;
  if (possLbl) {
    possLbl.innerHTML =
      activeTeam === 0 ? "🔵 FC Barcelona" : "⚪ Real Madrid";
  }
  if (possDir) {
    possDir.textContent = activeTeam === 0 ? ">>>>" : "<<<<";
    possDir.style.color = activeTeam === 0 ? "#004D98" : "#ffffff";
  }

  // Vẽ 22 cầu thủ trên sân 2D
  players.forEach((p) => {
    if (p.role === "referee") return;
    const px = sx(p.x);
    const py = sy(p.y);
    const isCarrier = carrier && carrier.id === p.id;

    if (isCarrier) {
      ctx.strokeStyle = "#fde047";
      ctx.lineWidth = 2.0;
      ctx.beginPath();
      ctx.arc(px, py, 7.2, 0, Math.PI * 2);
      ctx.stroke();
    }

    ctx.fillStyle = p.team === 0 ? "#004D98" : "#ffffff";
    ctx.beginPath();
    ctx.arc(px, py, 4.3, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = p.team === 0 ? "#EDBB00" : "#0f172a";
    ctx.lineWidth = 1.2;
    ctx.stroke();

    if (isCarrier && p.team === 0) {
      const cleanName = (p.full_label || p.label || "").replace(/^ID:\d+\s*/, "");
      ctx.font = "700 8.5px Inter, sans-serif";
      const tw = ctx.measureText(cleanName).width + 8;
      ctx.fillStyle = "rgba(9, 13, 22, 0.85)";
      ctx.fillRect(px - tw / 2, py + 6, tw, 12);
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(cleanName, px, py + 12);
    }
  });
}

// --------------------------------------------------------------------------
// BOTTOM CENTER WIDGET 2: EXACT VORONOI PITCH CONTROL TESSELLATION
// --------------------------------------------------------------------------
function _clipPolyHalfPlane(poly, mx, my, nx, ny) {
  const out = [];
  const n = poly.length;
  if (!n) return out;
  for (let i = 0; i < n; i++) {
    const a = poly[i];
    const b = poly[(i + 1) % n];
    const da = (a[0] - mx) * nx + (a[1] - my) * ny;
    const db = (b[0] - mx) * nx + (b[1] - my) * ny;
    if (da <= 0) {
      out.push(a);
      if (db > 0) {
        const t = da / (da - db);
        out.push([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]);
      }
    } else if (db <= 0) {
      const t = da / (da - db);
      out.push([a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]);
    }
  }
  return out;
}

function _polygonArea2D(poly) {
  let area = 0;
  for (let i = 0; i < poly.length; i++) {
    const j = (i + 1) % poly.length;
    area += poly[i][0] * poly[j][1] - poly[j][0] * poly[i][1];
  }
  return Math.abs(area) * 0.5;
}

function renderTactiVoronoi(frameIdx, fObj) {
  const canvas = document.getElementById("tactiVoronoiCanvas");
  if (!canvas) return { oppPct: 34, muPct: 66 };
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  const pad = 8;
  const pw = w - pad * 2;
  const ph = h - pad * 2;
  const sx = (xm) => pad + (xm / 105.0) * pw;
  const sy = (ym) => pad + (ym / 68.0) * ph;

  ctx.fillStyle = "#090f0b";
  ctx.fillRect(0, 0, w, h);

  const players = (fObj.players || []).filter(
    (p) => p.team === 0 || p.team === 1
  );
  if (players.length < 2) {
    _drawTactiPitchMarkings(ctx, w, h, pad, "rgba(255,255,255,0.35)");
    return { oppPct: 34, muPct: 66 };
  }

  let oppArea = 0;
  let muArea = 0;

  // Cắt đa giác Voronoi chuẩn xác trên miền sân [0, 105] x [0, 68]
  for (let i = 0; i < players.length; i++) {
    const pi = players[i];
    let cell = [
      [0, 0],
      [105, 0],
      [105, 68],
      [0, 68],
    ];
    for (let j = 0; j < players.length; j++) {
      if (i === j) continue;
      const pj = players[j];
      const dx = pj.x - pi.x;
      const dy = pj.y - pi.y;
      if (Math.abs(dx) < 1e-4 && Math.abs(dy) < 1e-4) continue;
      const mx = (pi.x + pj.x) * 0.5;
      const my = (pi.y + pj.y) * 0.5;
      cell = _clipPolyHalfPlane(cell, mx, my, dx, dy);
      if (cell.length < 3) break;
    }

    if (cell.length >= 3) {
      const a = _polygonArea2D(cell);
      if (pi.team === 0) muArea += a;
      else oppArea += a;

      ctx.beginPath();
      ctx.moveTo(sx(cell[0][0]), sy(cell[0][1]));
      for (let k = 1; k < cell.length; k++) {
        ctx.lineTo(sx(cell[k][0]), sy(cell[k][1]));
      }
      ctx.closePath();

      // Màu vùng kiểm soát chuẩn TactiVision: Trắng Xám (Đội khách) vs Đỏ Cam (FC Barcelona)
      ctx.fillStyle =
        pi.team === 0
          ? "rgba(0, 77, 152, 0.85)"
          : "rgba(226, 232, 240, 0.80)";
      ctx.fill();
      ctx.strokeStyle = "rgba(15, 23, 42, 0.95)";
      ctx.lineWidth = 1.35;
      ctx.stroke();
    }
  }

  _drawTactiPitchMarkings(ctx, w, h, pad, "rgba(255,255,255,0.58)");

  // Vẽ các chấm cầu thủ bên trong ô Voronoi
  players.forEach((p) => {
    const px = sx(p.x);
    const py = sy(p.y);
    ctx.fillStyle = p.team === 0 ? "#004D98" : "#f8fafc";
    ctx.beginPath();
    ctx.arc(px, py, 4.4, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = p.team === 0 ? "#EDBB00" : "#0f172a";
    ctx.lineWidth = 1.25;
    ctx.stroke();
  });

  const totA = Math.max(1.0, oppArea + muArea);
  const oppPct = Math.round((oppArea / totA) * 100);
  const muPct = 100 - oppPct;

  const bOpp = document.getElementById("tactiVoronoiOppBar");
  const bMu = document.getElementById("tactiVoronoiMuBar");
  if (bOpp) {
    bOpp.style.width = `${oppPct}%`;
    bOpp.textContent = `${oppPct}%`;
  }
  if (bMu) {
    bMu.style.width = `${muPct}%`;
    bMu.textContent = `${muPct}%`;
  }

  return { oppPct, muPct };
}

// --------------------------------------------------------------------------
// BOTTOM CENTER WIDGET 3: PRESSING INTENSITY (PPDA CHART)
// --------------------------------------------------------------------------
function renderTactiPpdaChart(frameIdx, fObj, ppda) {
  const canvas = document.getElementById("tactiPpdaCanvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;

  ctx.fillStyle = "#060a08";
  ctx.fillRect(0, 0, w, h);

  const labels = (ppda && ppda.labels) || [
    "1-15",
    "16-30",
    "31-45+",
    "46-60",
    "61-75",
    "75-90+",
  ];
  const oppVals = (ppda && ppda.opp && ppda.opp.values) || [
    11.8, 12.4, 12.1, 13.8, 14.9, 15.4,
  ];
  const muVals = (ppda && ppda.mu && ppda.mu.values) || [
    9.2, 8.5, 8.1, 7.4, 6.8, 6.7,
  ];

  const padL = 24,
    padR = 12,
    padT = 10,
    padB = 22;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  // Grid lines (0, 5, 10, 15, 20)
  ctx.font = "700 8.5px Inter, sans-serif";
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  [0, 5, 10, 15, 20].forEach((val) => {
    const y = padT + (val / 20.0) * ch;
    ctx.strokeStyle = "rgba(255,255,255,0.08)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(padL + cw, y);
    ctx.stroke();
    ctx.fillStyle = "#64748b";
    ctx.fillText(String(val), padL - 5, y);
  });

  // X-axis labels
  ctx.textAlign = "center";
  labels.forEach((lbl, i) => {
    const x = padL + (i / (labels.length - 1)) * cw;
    ctx.fillStyle = "#64748b";
    ctx.fillText(lbl, x, h - 8);
  });

  const drawCurve = (vals, color) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    vals.forEach((v, i) => {
      const x = padL + (i / (vals.length - 1)) * cw;
      const y = padT + (Math.min(20, Math.max(0, v)) / 20.0) * ch;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    vals.forEach((v, i) => {
      const x = padL + (i / (vals.length - 1)) * cw;
      const y = padT + (Math.min(20, Math.max(0, v)) / 20.0) * ch;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(x, y, 3, 0, Math.PI * 2);
      ctx.fill();
    });
  };

  drawCurve(oppVals, "#e2e8f0");
  drawCurve(muVals, "#ea580c");

  // Vạch định vị phút hiện tại của trận đấu
  const fps = (APP_STATE && APP_STATE.fps) || 25.0;
  const matchMin = frameIdx / (fps * 60.0);
  const curX = padL + Math.min(1.0, Math.max(0.0, matchMin / 90.0)) * cw;
  ctx.save();
  ctx.setLineDash([3, 3]);
  ctx.strokeStyle = "#38bdf8";
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(curX, padT);
  ctx.lineTo(curX, padT + ch);
  ctx.stroke();
  ctx.restore();
}

// --------------------------------------------------------------------------
// CENTER VIDEO 3D POSE SKELETON + ELLIPSE RING + PLAYER ID BADGE OVERLAY
// --------------------------------------------------------------------------
function _drawTactiReplayCutOverlay(ctx, w, h, latestEv, frameIdx) {
  // Vẽ bảng 2D REPLAY CUT chuẩn video mẫu TactiVision (00:44 - 00:50) khi camera cắt sang cảnh cận mặt / replay
  ctx.save();
  ctx.fillStyle = "rgba(6, 10, 14, 0.86)";
  ctx.fillRect(0, 0, w, h);

  const cardW = Math.round(w * 0.78);
  const cardH = Math.round(h * 0.76);
  const cx = Math.round((w - cardW) / 2);
  const cy = Math.round((h - cardH) / 2);

  ctx.fillStyle = "#0b1116";
  ctx.beginPath();
  ctx.roundRect(cx, cy, cardW, cardH, 10);
  ctx.fill();
  ctx.strokeStyle = "rgba(237, 187, 0, 0.45)";
  ctx.lineWidth = 1.8;
  ctx.stroke();

  // Header REPLAY CUT
  ctx.fillStyle = "#f59e0b";
  ctx.font = "800 13px Inter, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText("REPLAY CUT", w / 2, cy + 28);

  const evTitle = latestEv ? (latestEv.type || "TACTICAL SEQUENCE").toUpperCase() : "TACTICAL BUILD-UP";
  ctx.fillStyle = "#ffffff";
  ctx.font = "900 22px Inter, sans-serif";
  ctx.fillText(evTitle, w / 2, cy + 54);

  const subTxt = latestEv
    ? `#${latestEv.from_num} ${latestEv.from_short || ""}  ➔  #${latestEv.to_num} ${latestEv.to_short || ""}  (${latestEv.clock_str || ""})`
    : "FC Barcelona · 2D Tactical Reconstruction";
  ctx.fillStyle = "#94a3b8";
  ctx.font = "600 13px Inter, sans-serif";
  ctx.fillText(subTxt, w / 2, cy + 76);

  // Vẽ mặt sân 2D bên trong bảng Replay
  const padX = cx + 48;
  const padY = cy + 94;
  const pw = cardW - 96;
  const ph = cardH - 122;
  const sx = (xm) => padX + (xm / 105.0) * pw;
  const sy = (ym) => padY + (ym / 68.0) * ph;

  ctx.fillStyle = "#121a16";
  ctx.fillRect(padX, padY, pw, ph);
  ctx.strokeStyle = "rgba(255,255,255,0.45)";
  ctx.lineWidth = 1.5;
  ctx.strokeRect(padX, padY, pw, ph);
  ctx.beginPath();
  ctx.moveTo(sx(52.5), padY);
  ctx.lineTo(sx(52.5), padY + ph);
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(sx(52.5), sy(34.0), (9.15 / 105.0) * pw, 0, Math.PI * 2);
  ctx.stroke();

  // Vòng cấm 2 đầu
  const paW = (16.5 / 105.0) * pw;
  const paY0 = sy(13.84);
  const paH = sy(54.16) - paY0;
  ctx.strokeRect(padX, paY0, paW, paH);
  ctx.strokeRect(padX + pw - paW, paY0, paW, paH);

  // Vẽ chuỗi 3 đường chuyền gần nhất
  const evs = _getTactiVisionEvents(frameIdx, null).slice(-3);
  evs.forEach((ev, idx) => {
    const x1 = sx(ev.x1), y1 = sy(ev.y1);
    const x2 = sx(ev.x2), y2 = sy(ev.y2);
    ctx.strokeStyle = idx === evs.length - 1 ? "#EDBB00" : "rgba(56, 189, 248, 0.75)";
    ctx.lineWidth = idx === evs.length - 1 ? 3.2 : 2.0;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.setLineDash([]);

    // Node cầu thủ chuyền & nhận
    [[x1, y1, ev.from_num, ev.from_short], [x2, y2, ev.to_num, ev.to_short]].forEach(([nx, ny, num, sName]) => {
      ctx.fillStyle = "#004D98";
      ctx.beginPath();
      ctx.arc(nx, ny, 16, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#EDBB00";
      ctx.lineWidth = 2.2;
      ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.font = "900 12px Inter, sans-serif";
      ctx.fillText(`#${num || 8}`, nx, ny + 4);
      if (sName) {
        ctx.fillStyle = "#e2e8f0";
        ctx.font = "700 11px Inter, sans-serif";
        ctx.fillText(String(sName), nx, ny + 30);
      }
    });
  });

  ctx.restore();
}

// --------------------------------------------------------------------------
// LIVE PITCH-TO-CANVAS PROJECTION (H_inv PRIMARY + NORMALIZED DLT FALLBACK)
// --------------------------------------------------------------------------
const _PITCH_PROJ_WEAK_CACHE = new WeakMap();
const _PITCH_PROJ_FRAME_CACHE = new Map();
const _PITCH_PROJ_MAX_CACHE = 64;

function _tvIsNum(v) {
  return typeof v === "number" && isFinite(v);
}

function _tvCleanText(txt) {
  if (!txt) return "";
  return String(txt).replace(/ΓÇö/g, "—").trim();
}

function _tvNormalizeMatrix3x3(m) {
  if (!Array.isArray(m)) return null;
  if (m.length === 9 && m.every(_tvIsNum)) {
    return [
      [m[0], m[1], m[2]],
      [m[3], m[4], m[5]],
      [m[6], m[7], m[8]],
    ];
  }
  if (
    m.length === 3 &&
    Array.isArray(m[0]) && m[0].length === 3 &&
    Array.isArray(m[1]) && m[1].length === 3 &&
    Array.isArray(m[2]) && m[2].length === 3
  ) {
    const out = [
      [Number(m[0][0]), Number(m[0][1]), Number(m[0][2])],
      [Number(m[1][0]), Number(m[1][1]), Number(m[1][2])],
      [Number(m[2][0]), Number(m[2][1]), Number(m[2][2])],
    ];
    if (out.every((row) => row.every(_tvIsNum))) return out;
  }
  return null;
}

function _tvInvert3x3(H) {
  const a = H[0][0], b = H[0][1], c = H[0][2];
  const d = H[1][0], e = H[1][1], f = H[1][2];
  const g = H[2][0], h = H[2][1], i = H[2][2];
  const A = e * i - f * h;
  const B = -(d * i - f * g);
  const C = d * h - e * g;
  const D = -(b * i - c * h);
  const E = a * i - c * g;
  const F = -(a * h - b * g);
  const G = b * f - c * e;
  const Hc = -(a * f - c * d);
  const I = a * e - b * d;
  const det = a * A + b * B + c * C;
  if (!_tvIsNum(det) || Math.abs(det) < 1e-12) return null;
  const inv = 1.0 / det;
  return [
    [A * inv, D * inv, G * inv],
    [B * inv, E * inv, Hc * inv],
    [C * inv, F * inv, I * inv],
  ];
}

function _tvMul3x3(A, B) {
  const C = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  for (let r = 0; r < 3; r++) {
    for (let c = 0; c < 3; c++) {
      C[r][c] = A[r][0] * B[0][c] + A[r][1] * B[1][c] + A[r][2] * B[2][c];
    }
  }
  return C;
}

function _tvSolveLinearSystem(A, b) {
  const n = b.length;
  const M = new Array(n);
  for (let r = 0; r < n; r++) {
    M[r] = A[r].slice();
    M[r].push(b[r]);
  }
  for (let col = 0; col < n; col++) {
    let pivotRow = col;
    let maxAbs = Math.abs(M[col][col]);
    for (let r = col + 1; r < n; r++) {
      const v = Math.abs(M[r][col]);
      if (v > maxAbs) {
        maxAbs = v;
        pivotRow = r;
      }
    }
    if (!isFinite(maxAbs) || maxAbs < 1e-12) return null;
    if (pivotRow !== col) {
      const tmp = M[col];
      M[col] = M[pivotRow];
      M[pivotRow] = tmp;
    }
    const diag = M[col][col];
    for (let c = col; c <= n; c++) {
      M[col][c] /= diag;
    }
    for (let r = 0; r < n; r++) {
      if (r === col) continue;
      const factor = M[r][col];
      if (factor === 0) continue;
      for (let c = col; c <= n; c++) {
        M[r][c] -= factor * M[col][c];
      }
    }
  }
  const x = new Array(n);
  for (let r = 0; r < n; r++) {
    if (!isFinite(M[r][n])) return null;
    x[r] = M[r][n];
  }
  return x;
}

function _tvHartleyNormalize(pts) {
  const n = pts.length;
  let mx = 0, my = 0;
  for (let i = 0; i < n; i++) {
    mx += pts[i][0];
    my += pts[i][1];
  }
  mx /= n;
  my /= n;
  let meanDist = 0;
  for (let i = 0; i < n; i++) {
    meanDist += Math.hypot(pts[i][0] - mx, pts[i][1] - my);
  }
  meanDist /= n;
  const scale = meanDist > 1e-9 ? Math.SQRT2 / meanDist : 1.0;
  const norm = new Array(n);
  for (let i = 0; i < n; i++) {
    norm[i] = [(pts[i][0] - mx) * scale, (pts[i][1] - my) * scale];
  }
  return { mx, my, scale, norm };
}

function _tvHasNonCollinearQuad(pairs) {
  if (pairs.length < 4) return false;
  let maxArea = 0;
  for (let i = 0; i < pairs.length; i++) {
    for (let j = i + 1; j < pairs.length; j++) {
      for (let k = j + 1; k < pairs.length; k++) {
        const ax = pairs[i][0], ay = pairs[i][1];
        const bx = pairs[j][0], by = pairs[j][1];
        const cx = pairs[k][0], cy = pairs[k][1];
        const area = Math.abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) * 0.5;
        if (area > maxArea) maxArea = area;
        if (maxArea > 6.0) return true;
      }
    }
  }
  return maxArea > 2.0;
}

function _tvFitHomographyDLT(pairs) {
  if (pairs.length < 4 || !_tvHasNonCollinearQuad(pairs)) return null;
  const srcPts = pairs.map((p) => [p[0], p[1]]);
  const dstPts = pairs.map((p) => [p[2], p[3]]);
  const src = _tvHartleyNormalize(srcPts);
  const dst = _tvHartleyNormalize(dstPts);

  const ATA = Array.from({ length: 8 }, () => new Array(8).fill(0));
  const ATb = new Array(8).fill(0);

  for (let i = 0; i < pairs.length; i++) {
    const x = src.norm[i][0];
    const y = src.norm[i][1];
    const u = dst.norm[i][0];
    const v = dst.norm[i][1];
    const r1 = [x, y, 1, 0, 0, 0, -u * x, -u * y];
    const r2 = [0, 0, 0, x, y, 1, -v * x, -v * y];
    for (let a = 0; a < 8; a++) {
      ATb[a] += r1[a] * u + r2[a] * v;
      for (let b = 0; b < 8; b++) {
        ATA[a][b] += r1[a] * r1[b] + r2[a] * r2[b];
      }
    }
  }
  for (let a = 0; a < 8; a++) {
    ATA[a][a] += 1e-9;
  }

  const h = _tvSolveLinearSystem(ATA, ATb);
  if (!h) return null;

  const Hn = [
    [h[0], h[1], h[2]],
    [h[3], h[4], h[5]],
    [h[6], h[7], 1.0],
  ];
  const Tsrc = [
    [src.scale, 0, -src.scale * src.mx],
    [0, src.scale, -src.scale * src.my],
    [0, 0, 1],
  ];
  const invTdst = [
    [1.0 / dst.scale, 0, dst.mx],
    [0, 1.0 / dst.scale, dst.my],
    [0, 0, 1],
  ];
  return _tvMul3x3(invTdst, _tvMul3x3(Hn, Tsrc));
}

function _tvFitAffine2D(pairs) {
  if (pairs.length < 3) return null;
  const ATA = [
    [0, 0, 0],
    [0, 0, 0],
    [0, 0, 0],
  ];
  const ATu = [0, 0, 0];
  const ATv = [0, 0, 0];
  for (let i = 0; i < pairs.length; i++) {
    const x = pairs[i][0];
    const y = pairs[i][1];
    const u = pairs[i][2];
    const v = pairs[i][3];
    const row = [x, y, 1];
    for (let a = 0; a < 3; a++) {
      ATu[a] += row[a] * u;
      ATv[a] += row[a] * v;
      for (let b = 0; b < 3; b++) {
        ATA[a][b] += row[a] * row[b];
      }
    }
  }
  for (let a = 0; a < 3; a++) ATA[a][a] += 1e-8;
  const cu = _tvSolveLinearSystem(ATA, ATu);
  const cv = _tvSolveLinearSystem(ATA, ATv);
  if (!cu || !cv) return null;
  return [
    [cu[0], cu[1], cu[2]],
    [cv[0], cv[1], cv[2]],
    [0, 0, 1],
  ];
}

function _tvEvalHomographyErrs(H, pairs) {
  const errs = new Array(pairs.length);
  let validCount = 0;
  for (let i = 0; i < pairs.length; i++) {
    const x = pairs[i][0], y = pairs[i][1], u = pairs[i][2], v = pairs[i][3];
    const w = H[2][0] * x + H[2][1] * y + H[2][2];
    if (!isFinite(w) || w <= 1e-5) {
      errs[i] = Infinity;
      continue;
    }
    const pu = (H[0][0] * x + H[0][1] * y + H[0][2]) / w;
    const pv = (H[1][0] * x + H[1][1] * y + H[1][2]) / w;
    errs[i] = Math.hypot(pu - u, pv - v);
    validCount++;
  }
  return { errs, validCount };
}

function _tvResolvePitchToVideoH(fObj) {
  if (!fObj || typeof fObj !== "object") return null;

  if (_PITCH_PROJ_WEAK_CACHE.has(fObj)) {
    return _PITCH_PROJ_WEAK_CACHE.get(fObj);
  }

  // Primary path: explicit fObj.homography.H_inv (or inverse of H)
  if (fObj.homography && typeof fObj.homography === "object") {
    const directHInv = _tvNormalizeMatrix3x3(fObj.homography.H_inv);
    if (directHInv) {
      _PITCH_PROJ_WEAK_CACHE.set(fObj, directHInv);
      return directHInv;
    }
    const rawH = _tvNormalizeMatrix3x3(fObj.homography.H);
    if (rawH) {
      const inverted = _tvInvert3x3(rawH);
      if (inverted) {
        _PITCH_PROJ_WEAK_CACHE.set(fObj, inverted);
        return inverted;
      }
    }
  }

  const players = Array.isArray(fObj.players) ? fObj.players : [];
  const rawFrameIdx =
    (fObj.insight && _tvIsNum(fObj.insight.frame_idx) ? fObj.insight.frame_idx : null) ??
    (_tvIsNum(fObj.frame_idx) ? fObj.frame_idx : null);

  let cacheKey = null;
  if (rawFrameIdx !== null && !fObj._interp && players.length > 0) {
    const p0 = players[0];
    const pLast = players[players.length - 1];
    cacheKey =
      rawFrameIdx +
      "|" +
      players.length +
      "|" +
      Math.round((p0.u || 0) * 10) +
      "|" +
      Math.round((pLast.u || 0) * 10);
    if (_PITCH_PROJ_FRAME_CACHE.has(cacheKey)) {
      const cachedH = _PITCH_PROJ_FRAME_CACHE.get(cacheKey);
      _PITCH_PROJ_WEAK_CACHE.set(fObj, cachedH);
      return cachedH;
    }
  }

  // Critical fallback: estimate 2D Homography directly from players' (x, y) -> (u, v)
  const pairs = [];
  for (let i = 0; i < players.length; i++) {
    const p = players[i];
    if (!p || !_tvIsNum(p.x) || !_tvIsNum(p.y)) continue;
    let u = p.u;
    let v = p.v;
    if ((!_tvIsNum(u) || !_tvIsNum(v)) && Array.isArray(p.bbox) && p.bbox.length === 4) {
      u = p.bbox[0] + p.bbox[2] * 0.5;
      v = p.bbox[1] + p.bbox[3];
    }
    if (_tvIsNum(u) && _tvIsNum(v)) {
      pairs.push([p.x, p.y, u, v]);
    }
  }

  let H = null;
  if (pairs.length >= 4) {
    let candidate = _tvFitHomographyDLT(pairs);
    if (candidate) {
      const eval1 = _tvEvalHomographyErrs(candidate, pairs);
      const finiteErrs = eval1.errs.filter(isFinite).sort((a, b) => a - b);
      const medErr = finiteErrs.length ? finiteErrs[Math.floor(finiteErrs.length / 2)] : Infinity;

      if (pairs.length >= 6 && isFinite(medErr)) {
        const thresh = Math.max(12.0, medErr * 3.0);
        const inliers = pairs.filter((_, idx) => eval1.errs[idx] <= thresh);
        if (inliers.length >= 4 && inliers.length < pairs.length) {
          const refit = _tvFitHomographyDLT(inliers);
          if (refit && _tvEvalHomographyErrs(refit, inliers).validCount === inliers.length) {
            candidate = refit;
          }
        }
      }

      const evalFinal = _tvEvalHomographyErrs(candidate, pairs);
      const finFinal = evalFinal.errs.filter(isFinite).sort((a, b) => a - b);
      const finalMed = finFinal.length ? finFinal[Math.floor(finFinal.length / 2)] : Infinity;
      if (evalFinal.validCount >= Math.max(4, Math.floor(pairs.length * 0.75)) && finalMed < 45.0) {
        H = candidate;
      }
    }
  }

  if (!H && pairs.length >= 3) {
    H = _tvFitAffine2D(pairs);
  }

  _PITCH_PROJ_WEAK_CACHE.set(fObj, H);
  if (cacheKey !== null && H) {
    if (_PITCH_PROJ_FRAME_CACHE.size >= _PITCH_PROJ_MAX_CACHE) {
      const oldestKey = _PITCH_PROJ_FRAME_CACHE.keys().next().value;
      _PITCH_PROJ_FRAME_CACHE.delete(oldestKey);
    }
    _PITCH_PROJ_FRAME_CACHE.set(cacheKey, H);
  }
  return H;
}

function _tvComputeContainRect(canvasW, canvasH, frameW, frameH) {
  const cw = Math.max(1, Number(canvasW) || 1);
  const ch = Math.max(1, Number(canvasH) || 1);
  const fw = Math.max(1, Number(frameW) || 1920);
  const fh = Math.max(1, Number(frameH) || 1080);
  const scale = Math.min(cw / fw, ch / fh);
  const drawW = fw * scale;
  const drawH = fh * scale;
  const offsetX = (cw - drawW) * 0.5;
  const offsetY = (ch - drawH) * 0.5;
  return { offsetX, offsetY, drawW, drawH, scaleX: scale, scaleY: scale, frameW: fw, frameH: fh };
}

function _tvUvToCanvas(u, v, rect) {
  if (!_tvIsNum(u) || !_tvIsNum(v) || !rect) return null;
  const x = rect.offsetX + u * rect.scaleX;
  const y = rect.offsetY + v * rect.scaleY;
  const inBounds =
    x >= rect.offsetX - 2 &&
    x <= rect.offsetX + rect.drawW + 2 &&
    y >= rect.offsetY - 2 &&
    y <= rect.offsetY + rect.drawH + 2;
  return { x, y, u, v, inBounds };
}

function projectPitchToCanvas(x, y, fObj, canvasW, canvasH, frameW, frameH) {
  if (!_tvIsNum(x) || !_tvIsNum(y) || !fObj) return null;
  const H = _tvResolvePitchToVideoH(fObj);
  if (!H) return null;
  const w = H[2][0] * x + H[2][1] * y + H[2][2];
  if (!isFinite(w) || w <= 1e-5) return null;
  const u = (H[0][0] * x + H[0][1] * y + H[0][2]) / w;
  const v = (H[1][0] * x + H[1][1] * y + H[1][2]) / w;
  if (!isFinite(u) || !isFinite(v)) return null;
  const rect = _tvComputeContainRect(canvasW, canvasH, frameW, frameH);
  return _tvUvToCanvas(u, v, rect);
}
window.projectPitchToCanvas = projectPitchToCanvas;

function _tvClipLineToRect(x0, y0, x1, y1, minX, minY, maxX, maxY) {
  let t0 = 0.0;
  let t1 = 1.0;
  const dx = x1 - x0;
  const dy = y1 - y0;
  const checks = [
    [-dx, x0 - minX],
    [dx, maxX - x0],
    [-dy, y0 - minY],
    [dy, maxY - y0],
  ];
  for (let i = 0; i < 4; i++) {
    const p = checks[i][0];
    const q = checks[i][1];
    if (Math.abs(p) < 1e-12) {
      if (q < 0) return null;
    } else {
      const r = q / p;
      if (p < 0) {
        if (r > t1) return null;
        if (r > t0) t0 = r;
      } else {
        if (r < t0) return null;
        if (r < t1) t1 = r;
      }
    }
  }
  return [x0 + t0 * dx, y0 + t0 * dy, x0 + t1 * dx, y0 + t1 * dy];
}

function _tvProjectSegmentToCanvas(segXY, segUV, fObj, rect) {
  const minX = rect.offsetX;
  const minY = rect.offsetY;
  const maxX = rect.offsetX + rect.drawW;
  const maxY = rect.offsetY + rect.drawH;

  if (Array.isArray(segUV) && segUV.length >= 2 && Array.isArray(segUV[0]) && Array.isArray(segUV[1])) {
    const a = _tvUvToCanvas(segUV[0][0], segUV[0][1], rect);
    const b = _tvUvToCanvas(segUV[1][0], segUV[1][1], rect);
    if (a && b) return _tvClipLineToRect(a.x, a.y, b.x, b.y, minX, minY, maxX, maxY);
  }
  if (!Array.isArray(segXY) || segXY.length < 2) return null;
  const H = _tvResolvePitchToVideoH(fObj);
  if (!H) return null;
  const x0 = segXY[0][0], y0 = segXY[0][1];
  const x1 = segXY[1][0], y1 = segXY[1][1];
  if (!_tvIsNum(x0) || !_tvIsNum(y0) || !_tvIsNum(x1) || !_tvIsNum(y1)) return null;

  let X0 = H[0][0] * x0 + H[0][1] * y0 + H[0][2];
  let Y0 = H[1][0] * x0 + H[1][1] * y0 + H[1][2];
  let W0 = H[2][0] * x0 + H[2][1] * y0 + H[2][2];
  let X1 = H[0][0] * x1 + H[0][1] * y1 + H[0][2];
  let Y1 = H[1][0] * x1 + H[1][1] * y1 + H[1][2];
  let W1 = H[2][0] * x1 + H[2][1] * y1 + H[2][2];

  const eps = 1e-4;
  if (W0 < eps && W1 < eps) return null;
  if (W0 < eps) {
    const t = (eps - W0) / (W1 - W0);
    X0 = X0 + t * (X1 - X0);
    Y0 = Y0 + t * (Y1 - Y0);
    W0 = eps;
  } else if (W1 < eps) {
    const t = (eps - W0) / (W1 - W0);
    X1 = X0 + t * (X1 - X0);
    Y1 = Y0 + t * (Y1 - Y0);
    W1 = eps;
  }
  const a = _tvUvToCanvas(X0 / W0, Y0 / W0, rect);
  const b = _tvUvToCanvas(X1 / W1, Y1 / W1, rect);
  if (!a || !b) return null;
  return _tvClipLineToRect(a.x, a.y, b.x, b.y, minX, minY, maxX, maxY);
}

function _tvRoundRectPath(ctx, x, y, w, h, r) {
  const rad = Math.min(r, w * 0.5, h * 0.5);
  ctx.beginPath();
  if (typeof ctx.roundRect === "function") {
    ctx.roundRect(x, y, w, h, rad);
    return;
  }
  ctx.moveTo(x + rad, y);
  ctx.lineTo(x + w - rad, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
  ctx.lineTo(x + w, y + h - rad);
  ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
  ctx.lineTo(x + rad, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
  ctx.lineTo(x, y + rad);
  ctx.quadraticCurveTo(x, y, x + rad, y);
  ctx.closePath();
}

function _tvDrawArrowHead(ctx, fromX, fromY, toX, toY, headLen, color, outlineColor) {
  const ang = Math.atan2(toY - fromY, toX - fromX);
  const spread = 0.44;
  ctx.save();
  ctx.beginPath();
  ctx.moveTo(toX, toY);
  ctx.lineTo(toX - headLen * Math.cos(ang - spread), toY - headLen * Math.sin(ang - spread));
  ctx.lineTo(toX - headLen * Math.cos(ang + spread), toY - headLen * Math.sin(ang + spread));
  ctx.closePath();
  if (outlineColor) {
    ctx.strokeStyle = outlineColor;
    ctx.lineWidth = 2.0;
    ctx.lineJoin = "round";
    ctx.stroke();
  }
  ctx.fillStyle = color;
  ctx.fill();
  ctx.restore();
}

function _tvDrawPillBadge(ctx, cx, cy, text, opts, rect) {
  const fontSize = opts.fontSize || 11;
  const padX = opts.padX || 8;
  const padY = opts.padY || 4;
  const radius = opts.radius || 5;
  ctx.save();
  ctx.font = `${opts.fontWeight || 800} ${fontSize}px Inter, system-ui, sans-serif`;
  const textW = Math.ceil(ctx.measureText(text).width);
  const bw = textW + padX * 2;
  const bh = Math.round(fontSize + padY * 2);
  let bx = Math.round(cx - bw * 0.5);
  let by = Math.round(cy - bh * 0.5);
  if (rect) {
    bx = Math.max(rect.offsetX + 4, Math.min(rect.offsetX + rect.drawW - bw - 4, bx));
    by = Math.max(rect.offsetY + 4, Math.min(rect.offsetY + rect.drawH - bh - 4, by));
  }

  ctx.fillStyle = opts.bg || "rgba(15, 23, 42, 0.90)";
  _tvRoundRectPath(ctx, bx, by, bw, bh, radius);
  ctx.fill();

  if (opts.border) {
    ctx.strokeStyle = opts.border;
    ctx.lineWidth = opts.borderWidth || 1.25;
    _tvRoundRectPath(ctx, bx, by, bw, bh, radius);
    ctx.stroke();
  }

  ctx.fillStyle = opts.color || "#FFFFFF";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, bx + bw * 0.5, by + bh * 0.5 + 0.5);
  ctx.restore();
  return { x: bx, y: by, w: bw, h: bh };
}

function _tvGetVideoFrameDims(vid, state) {
  const fw =
    (vid && vid.videoWidth > 0 ? vid.videoWidth : 0) ||
    (state && _tvIsNum(state.video_width) && state.video_width > 0 ? state.video_width : 0) ||
    (state && state.config && _tvIsNum(state.config.video_width) && state.config.video_width > 0 ? state.config.video_width : 0) ||
    (typeof autoKeypointsCache !== "undefined" && autoKeypointsCache && _tvIsNum(autoKeypointsCache.width) && autoKeypointsCache.width > 0 ? autoKeypointsCache.width : 0) ||
    1920;
  const fh =
    (vid && vid.videoHeight > 0 ? vid.videoHeight : 0) ||
    (state && _tvIsNum(state.video_height) && state.video_height > 0 ? state.video_height : 0) ||
    (state && state.config && _tvIsNum(state.config.video_height) && state.config.video_height > 0 ? state.config.video_height : 0) ||
    (typeof autoKeypointsCache !== "undefined" && autoKeypointsCache && _tvIsNum(autoKeypointsCache.height) && autoKeypointsCache.height > 0 ? autoKeypointsCache.height : 0) ||
    1080;
  return { frameW: fw, frameH: fh };
}

function renderTactiVideoOverlay(frameIdx, fObj, latestEv) {
  const canvas = document.getElementById("tactiVideoOverlay");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");

  const cssW = canvas.clientWidth || canvas.width || 1280;
  const cssH = canvas.clientHeight || canvas.height || 720;
  const dpr = canvas.clientWidth > 0 && canvas.clientHeight > 0 ? Math.min(window.devicePixelRatio || 1, 2) : 1;
  const targetW = Math.max(1, Math.round(cssW * dpr));
  const targetH = Math.max(1, Math.round(cssH * dpr));
  if (canvas.width !== targetW || canvas.height !== targetH) {
    canvas.width = targetW;
    canvas.height = targetH;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const _tvState = (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE;
  if (!TACTI_OVERLAY_ENABLED || !_tvState) return;
  if (
    _tvState.config &&
    _tvState.config.match_period === "custom_clip" &&
    _tvState.rendered_video_url &&
    _tvState.rendered_video_url.includes("digital_twin")
  ) {
    return;
  }

  const data = fObj || _getNearestFrameObj(frameIdx);
  if (!data) return;

  // 1. Auto-hide ALL overlays on replay cuts
  if (
    (data.clock && data.clock.is_replay_cut === true) ||
    (data.insight && data.insight.is_replay_cut === true)
  ) {
    return;
  }

  const rawPlayers = Array.isArray(data.players) ? data.players : [];
  const insight = data.insight || null;
  if (!rawPlayers.length && !insight && !Array.isArray(data.ball)) return;

  const vid = document.getElementById("mainVideoPlayer");
  const { frameW, frameH } = _tvGetVideoFrameDims(vid, _tvState);
  const rect = _tvComputeContainRect(cssW, cssH, frameW, frameH);
  const uiScale = Math.max(0.68, Math.min(1.35, rect.drawW / 1280.0));
  const mode =
    window.TACTI_INSIGHT_MODE === "pressing" || window.TACTI_INSIGHT_MODE === "spaces"
      ? window.TACTI_INSIGHT_MODE
      : "passing";

  // Helper to resolve UV first, else project XY through projectPitchToCanvas
  const resolvePoint = (uvPair, xyPair) => {
    if (Array.isArray(uvPair) && uvPair.length >= 2 && _tvIsNum(uvPair[0]) && _tvIsNum(uvPair[1])) {
      return _tvUvToCanvas(uvPair[0], uvPair[1], rect);
    }
    if (Array.isArray(xyPair) && xyPair.length >= 2 && _tvIsNum(xyPair[0]) && _tvIsNum(xyPair[1])) {
      return projectPitchToCanvas(xyPair[0], xyPair[1], data, cssW, cssH, frameW, frameH);
    }
    return null;
  };

  ctx.save();
  ctx.beginPath();
  ctx.rect(rect.offsetX, rect.offsetY, rect.drawW, rect.drawH);
  ctx.clip();

  // =========================================================================
  // LAYER 1: TEAM CONVEX HULL POLYGONS (ALWAYS RENDERED; EMPHASIZED IN SPACES)
  // =========================================================================
  if (insight && insight.spaces) {
    const drawTeamHull = (teamObj, teamId) => {
      if (!teamObj) return;
      const pts = [];
      if (Array.isArray(teamObj.hull_uv) && teamObj.hull_uv.length >= 3) {
        for (let i = 0; i < teamObj.hull_uv.length; i++) {
          const pt = _tvUvToCanvas(teamObj.hull_uv[i][0], teamObj.hull_uv[i][1], rect);
          if (pt) pts.push(pt);
        }
      } else if (Array.isArray(teamObj.hull_xy) && teamObj.hull_xy.length >= 3) {
        for (let i = 0; i < teamObj.hull_xy.length; i++) {
          const pt = projectPitchToCanvas(teamObj.hull_xy[i][0], teamObj.hull_xy[i][1], data, cssW, cssH, frameW, frameH);
          if (pt) pts.push(pt);
        }
      }
      if (pts.length < 3) return;

      const isSpaces = mode === "spaces";
      const fillCol =
        teamId === 0
          ? isSpaces ? "rgba(59, 130, 246, 0.20)" : "rgba(59, 130, 246, 0.11)"
          : isSpaces ? "rgba(239, 68, 68, 0.19)" : "rgba(239, 68, 68, 0.10)";
      const strokeCol =
        teamId === 0
          ? isSpaces ? "rgba(96, 165, 250, 0.90)" : "rgba(59, 130, 246, 0.62)"
          : isSpaces ? "rgba(248, 113, 113, 0.88)" : "rgba(239, 68, 68, 0.58)";

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i++) {
        ctx.lineTo(pts[i].x, pts[i].y);
      }
      ctx.closePath();
      ctx.fillStyle = fillCol;
      ctx.fill();
      ctx.strokeStyle = strokeCol;
      ctx.lineWidth = (isSpaces ? 2.2 : 1.45) * uiScale;
      ctx.lineJoin = "round";
      ctx.stroke();

      // In SPACES mode, render team centroid marker + area tag
      if (isSpaces && Array.isArray(teamObj.centroid_xy) && teamObj.centroid_xy.length >= 2) {
        const cPt = projectPitchToCanvas(teamObj.centroid_xy[0], teamObj.centroid_xy[1], data, cssW, cssH, frameW, frameH);
        if (cPt && cPt.inBounds) {
          const dotColor = teamId === 0 ? "#3B82F6" : "#EF4444";
          const crossR = 6 * uiScale;
          ctx.strokeStyle = "#FFFFFF";
          ctx.lineWidth = 2.0 * uiScale;
          ctx.beginPath();
          ctx.arc(cPt.x, cPt.y, crossR, 0, Math.PI * 2);
          ctx.fillStyle = dotColor;
          ctx.fill();
          ctx.stroke();

          if (_tvIsNum(teamObj.shape_area_m2)) {
            const labelTxt = `${teamId === 0 ? "BAR" : "RMA"} ${Math.round(teamObj.shape_area_m2)}m²`;
            _tvDrawPillBadge(ctx, cPt.x, cPt.y - 16 * uiScale, labelTxt, {
              fontSize: Math.round(9.5 * uiScale),
              bg: "rgba(15, 23, 42, 0.86)",
              border: dotColor,
              color: "#F8FAFC",
              padX: 6,
              padY: 3,
            }, rect);
          }
        }
      }
      ctx.restore();
    };

    drawTeamHull(insight.spaces.team1, 1);
    drawTeamHull(insight.spaces.team0, 0);
  }

  // =========================================================================
  // LAYER 2: MODE-AWARE TACTICAL GEOMETRY (PASSING | PRESSING | SPACES)
  // =========================================================================
  const drawDefensiveLines = (subtle) => {
    if (!insight || !insight.defensive_lines) return;
    const dl = insight.defensive_lines;
    const seg0 = _tvProjectSegmentToCanvas(dl.team0_segment_xy, dl.team0_segment_uv, data, rect);
    const seg1 = _tvProjectSegmentToCanvas(dl.team1_segment_xy, dl.team1_segment_uv, data, rect);

    const strokeLine = (seg, color, haloColor, lineW, dash) => {
      if (!seg) return;
      ctx.save();
      ctx.lineCap = "round";
      if (!subtle) {
        ctx.strokeStyle = haloColor;
        ctx.lineWidth = (lineW + 2.2) * uiScale;
        ctx.setLineDash(dash);
        ctx.beginPath();
        ctx.moveTo(seg[0], seg[1]);
        ctx.lineTo(seg[2], seg[3]);
        ctx.stroke();
      }
      ctx.strokeStyle = color;
      ctx.lineWidth = lineW * uiScale;
      ctx.setLineDash(dash);
      ctx.beginPath();
      ctx.moveTo(seg[0], seg[1]);
      ctx.lineTo(seg[2], seg[3]);
      ctx.stroke();
      ctx.restore();
    };

    strokeLine(
      seg0,
      subtle ? "rgba(59, 130, 246, 0.58)" : "#3B82F6",
      "rgba(15, 23, 42, 0.65)",
      subtle ? 1.7 : 2.6,
      subtle ? [7, 6] : [11, 6]
    );
    strokeLine(
      seg1,
      subtle ? "rgba(239, 68, 68, 0.58)" : "#EF4444",
      "rgba(15, 23, 42, 0.65)",
      subtle ? 1.7 : 2.6,
      subtle ? [7, 6] : [11, 6]
    );
  };

  if (mode === "pressing" && insight) {
    // Both last defensive lines across the grass
    drawDefensiveLines(false);

    // Horizontal double-headed dashed measurement bracket at pitch midline y = 34m
    const dl = insight.defensive_lines;
    if (dl && _tvIsNum(dl.team0_def_line_x_m) && _tvIsNum(dl.team1_def_line_x_m)) {
      const bracketSeg = _tvProjectSegmentToCanvas(
        [[dl.team0_def_line_x_m, 34.0], [dl.team1_def_line_x_m, 34.0]],
        null,
        data,
        rect
      );
      if (bracketSeg) {
        const [bx0, by0, bx1, by1] = bracketSeg;
        ctx.save();
        ctx.strokeStyle = "rgba(15, 23, 42, 0.72)";
        ctx.lineWidth = 4.2 * uiScale;
        ctx.setLineDash([7, 5]);
        ctx.beginPath();
        ctx.moveTo(bx0, by0);
        ctx.lineTo(bx1, by1);
        ctx.stroke();

        ctx.strokeStyle = "#F8FAFC";
        ctx.lineWidth = 2.0 * uiScale;
        ctx.beginPath();
        ctx.moveTo(bx0, by0);
        ctx.lineTo(bx1, by1);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.restore();

        _tvDrawArrowHead(ctx, bx1, by1, bx0, by0, 9 * uiScale, "#F8FAFC", "rgba(15, 23, 42, 0.85)");
        _tvDrawArrowHead(ctx, bx0, by0, bx1, by1, 9 * uiScale, "#F8FAFC", "rgba(15, 23, 42, 0.85)");
      }

      if (_tvIsNum(dl.def_lines_gap_m)) {
        const midX = _tvIsNum(dl.gap_mid_x_m) ? dl.gap_mid_x_m : (dl.team0_def_line_x_m + dl.team1_def_line_x_m) * 0.5;
        const midPt = projectPitchToCanvas(midX, 34.0, data, cssW, cssH, frameW, frameH);
        if (midPt) {
          _tvDrawPillBadge(ctx, midPt.x, midPt.y - 16 * uiScale, `DEF LINE GAP: ${dl.def_lines_gap_m.toFixed(1)}m`, {
            fontSize: Math.round(11 * uiScale),
            fontWeight: 800,
            bg: "rgba(15, 23, 42, 0.92)",
            border: "#FACC15",
            borderWidth: 1.5,
            color: "#FFFFFF",
            padX: 10,
            padY: 4,
          }, rect);
        }
      }
    }

    // Red pressing arrows toward the carrier
    const pressing = insight.pressing;
    const carrier = insight.carrier;
    const carrierPt = carrier ? resolvePoint([carrier.u, carrier.v], [carrier.x, carrier.y]) : null;
    if (pressing && Array.isArray(pressing.pressing_arrows)) {
      pressing.pressing_arrows.forEach((arr) => {
        if (!arr) return;
        const fromPt =
          resolvePoint(arr.from_uv, arr.from_xy) ||
          resolvePoint(
            _tvIsNum(arr.u) && _tvIsNum(arr.v) ? [arr.u, arr.v] : null,
            _tvIsNum(arr.x) && _tvIsNum(arr.y) ? [arr.x, arr.y] : null
          );
        const toPt = resolvePoint(arr.to_uv, arr.to_xy) || carrierPt;
        if (!fromPt || !toPt) return;
        if (Math.hypot(toPt.x - fromPt.x, toPt.y - fromPt.y) < 8) return;

        ctx.save();
        ctx.strokeStyle = "rgba(15, 23, 42, 0.72)";
        ctx.lineWidth = 4.2 * uiScale;
        ctx.beginPath();
        ctx.moveTo(fromPt.x, fromPt.y);
        ctx.lineTo(toPt.x, toPt.y);
        ctx.stroke();

        ctx.strokeStyle = "#EF4444";
        ctx.lineWidth = 2.4 * uiScale;
        ctx.beginPath();
        ctx.moveTo(fromPt.x, fromPt.y);
        ctx.lineTo(toPt.x, toPt.y);
        ctx.stroke();
        ctx.restore();

        _tvDrawArrowHead(ctx, fromPt.x, fromPt.y, toPt.x, toPt.y, 9.5 * uiScale, "#EF4444", "rgba(15, 23, 42, 0.85)");
      });
    }
  } else if (mode === "spaces" && insight) {
    // Subtle defensive reference lines
    drawDefensiveLines(true);

    // Translucent cyan/emerald free space zones projected flush onto the grass
    const zones = (insight.spaces && Array.isArray(insight.spaces.free_space_zones)) ? insight.spaces.free_space_zones : [];
    zones.forEach((z) => {
      if (!z) return;
      const centerPt = resolvePoint(z.uv, [z.x, z.y]);
      if (!centerPt) return;

      const pitchR = Math.max(3.5, Math.min(_tvIsNum(z.radius_m) ? z.radius_m : 8.0, 9.5));
      const polyPts = [];
      if (_tvIsNum(z.x) && _tvIsNum(z.y)) {
        const steps = 28;
        for (let s = 0; s < steps; s++) {
          const ang = (s / steps) * Math.PI * 2;
          const px = Math.max(0, Math.min(105, z.x + Math.cos(ang) * pitchR));
          const py = Math.max(0, Math.min(68, z.y + Math.sin(ang) * pitchR));
          const pCanvas = projectPitchToCanvas(px, py, data, cssW, cssH, frameW, frameH);
          if (pCanvas) polyPts.push(pCanvas);
        }
      }

      ctx.save();
      if (polyPts.length >= 12) {
        ctx.beginPath();
        ctx.moveTo(polyPts[0].x, polyPts[0].y);
        for (let i = 1; i < polyPts.length; i++) {
          ctx.lineTo(polyPts[i].x, polyPts[i].y);
        }
        ctx.closePath();
      } else {
        const rx = 56 * uiScale;
        const ry = 22 * uiScale;
        ctx.beginPath();
        ctx.ellipse(centerPt.x, centerPt.y, rx, ry, 0, 0, Math.PI * 2);
      }
      ctx.fillStyle = "rgba(6, 182, 212, 0.22)";
      ctx.fill();
      ctx.strokeStyle = "#22D3EE";
      ctx.lineWidth = 1.8 * uiScale;
      ctx.setLineDash([6, 4]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();

      const lbl = _tvCleanText(z.zone_label || "Free Space");
      const clr = _tvIsNum(z.clearance_m) ? `${z.clearance_m.toFixed(1)}m` : "";
      const tag = clr ? `${lbl} · ${clr}` : lbl;
      _tvDrawPillBadge(ctx, centerPt.x, centerPt.y, tag, {
        fontSize: Math.round(10 * uiScale),
        fontWeight: 800,
        bg: "rgba(15, 23, 42, 0.88)",
        border: "#34D399",
        borderWidth: 1.25,
        color: "#A7F3D0",
        padX: 8,
        padY: 3.5,
      }, rect);
    });
  } else if (mode === "passing" && insight && insight.passing) {
    // Secondary passing lanes (open = subtle dashed green, blocked = faint dashed red)
    const lanes = Array.isArray(insight.passing.lanes) ? insight.passing.lanes : [];
    lanes.forEach((lane) => {
      if (!lane || lane.is_key_receiver === true) return;
      const fromPt = resolvePoint(lane.from_uv, lane.from_xy);
      const toPt = resolvePoint(lane.to_uv, lane.to_xy);
      if (!fromPt || !toPt) return;
      if (Math.hypot(toPt.x - fromPt.x, toPt.y - fromPt.y) < 10) return;

      const isOpen = lane.status === "open";
      ctx.save();
      ctx.strokeStyle = isOpen ? "rgba(34, 197, 94, 0.72)" : "rgba(239, 68, 68, 0.42)";
      ctx.lineWidth = (isOpen ? 1.85 : 1.35) * uiScale;
      ctx.setLineDash(isOpen ? [6, 5] : [4, 5]);
      ctx.beginPath();
      ctx.moveTo(fromPt.x, fromPt.y);
      ctx.lineTo(toPt.x, toPt.y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();

      if (isOpen) {
        _tvDrawArrowHead(ctx, fromPt.x, fromPt.y, toPt.x, toPt.y, 7 * uiScale, "rgba(34, 197, 94, 0.85)");
      }
    });

    // Bold dashed white arrow from confirmed carrier to key_receiver
    const carrier = insight.carrier;
    const kr = insight.passing.key_receiver;
    if (carrier && kr) {
      const fromPt = resolvePoint([carrier.u, carrier.v], [carrier.x, carrier.y]);
      const toPt = resolvePoint([kr.u, kr.v], [kr.x, kr.y]);
      if (fromPt && toPt && Math.hypot(toPt.x - fromPt.x, toPt.y - fromPt.y) >= 8) {
        ctx.save();
        ctx.strokeStyle = "rgba(15, 23, 42, 0.72)";
        ctx.lineWidth = 5.0 * uiScale;
        ctx.setLineDash([10, 6]);
        ctx.beginPath();
        ctx.moveTo(fromPt.x, fromPt.y);
        ctx.lineTo(toPt.x, toPt.y);
        ctx.stroke();

        ctx.strokeStyle = "#FFFFFF";
        ctx.lineWidth = 2.8 * uiScale;
        ctx.setLineDash([10, 6]);
        ctx.beginPath();
        ctx.moveTo(fromPt.x, fromPt.y);
        ctx.lineTo(toPt.x, toPt.y);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.restore();

        _tvDrawArrowHead(ctx, fromPt.x, fromPt.y, toPt.x, toPt.y, 11 * uiScale, "#FFFFFF", "rgba(15, 23, 42, 0.90)");
      }
    }
  }

  // =========================================================================
  // LAYER 3: PERSPECTIVE-SCALED PLAYER FOOT RINGS (BROADCAST VIDEO ONLY)
  // =========================================================================
  const seenBarcaJerseys = new Set();
  const activePlayers = [];
  rawPlayers.forEach((p) => {
    if (!p || p.role === "referee" || p.team === -1) return;
    if (p.team === 0) {
      const jKey = parseInt(p.jersey || p.number || 0, 10);
      if (jKey > 0) {
        if (seenBarcaJerseys.has(jKey)) return;
        seenBarcaJerseys.add(jKey);
      }
    }
    activePlayers.push(p);
  });

  // Resolve active carrier from insight.carrier (or ball proximity <= 3.5m fallback)
  let carrierId = null;
  let carrierTeam = null;
  let carrierJersey = null;
  if (insight && insight.carrier) {
    carrierId = insight.carrier.id ?? null;
    carrierTeam = insight.carrier.team ?? null;
    carrierJersey = insight.carrier.jersey ? parseInt(insight.carrier.jersey, 10) : null;
  } else if (Array.isArray(data.ball) && data.ball.length >= 2 && _tvIsNum(data.ball[0]) && _tvIsNum(data.ball[1])) {
    let bestD = 3.5;
    activePlayers.forEach((p) => {
      if (!_tvIsNum(p.x) || !_tvIsNum(p.y)) return;
      const d = Math.hypot(p.x - data.ball[0], p.y - data.ball[1]);
      if (d < bestD) {
        bestD = d;
        carrierId = p.id;
      }
    });
  }

  const keyReceiver =
    mode === "passing" && insight && insight.passing && insight.passing.key_receiver
      ? insight.passing.key_receiver
      : null;
  const krTeam = insight && insight.carrier ? (insight.carrier.team ?? 0) : (insight ? (insight.in_possession_team ?? 0) : 0);
  const krJersey = keyReceiver && keyReceiver.jersey ? parseInt(keyReceiver.jersey, 10) : null;

  const highlightedNum = window.HIGHLIGHTED_PLAYER_ID || null;
  const sortedPlayers = activePlayers.slice().sort((a, b) => (a.v || 0) - (b.v || 0));
  const renderedTeam0Labels = [];

  sortedPlayers.forEach((p) => {
    let footPt = null;
    if (_tvIsNum(p.u) && _tvIsNum(p.v)) {
      footPt = _tvUvToCanvas(p.u, p.v, rect);
    } else if (Array.isArray(p.bbox) && p.bbox.length === 4) {
      footPt = _tvUvToCanvas(p.bbox[0] + p.bbox[2] * 0.5, p.bbox[1] + p.bbox[3], rect);
    } else if (_tvIsNum(p.x) && _tvIsNum(p.y)) {
      footPt = projectPitchToCanvas(p.x, p.y, data, cssW, cssH, frameW, frameH);
    }
    if (!footPt) return;

    const footU = footPt.x;
    const footV = footPt.y;
    const normV = Math.max(0, Math.min(1, (footV - rect.offsetY) / Math.max(1, rect.drawH)));
    const depthScale = Math.max(0.62, Math.min(1.22, 0.54 + normV * 0.68));

    const isTeam0 = p.team === 0;
    const jNum = parseInt(p.jersey || p.number || 0, 10);
    const isCarrier =
      (carrierId !== null && p.id === carrierId) ||
      (carrierTeam !== null && carrierJersey !== null && p.team === carrierTeam && jNum === carrierJersey);
    const isKeyReceiver =
      keyReceiver !== null && krJersey !== null && p.team === krTeam && jNum === krJersey;
    const isHighlighted = highlightedNum !== null && (jNum === highlightedNum || p.id === highlightedNum);

    ctx.save();
    const rx = (isTeam0 ? 15.5 : 14.0) * depthScale * uiScale;
    const ry = (isTeam0 ? 5.6 : 5.0) * depthScale * uiScale;

    if (isKeyReceiver) {
      ctx.save();
      ctx.shadowColor = "rgba(16, 185, 129, 0.85)";
      ctx.shadowBlur = 12 * uiScale;
      ctx.beginPath();
      ctx.ellipse(footU, footV, rx * 1.38, ry * 1.42, 0, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(16, 185, 129, 0.24)";
      ctx.fill();
      ctx.lineWidth = 2.6 * uiScale;
      ctx.strokeStyle = "#10B981";
      ctx.stroke();
      ctx.restore();
    }

    if (isTeam0) {
      // Team 0 (FC Barcelona): #3B82F6 blue ring; #22C55E / #E11D48 highlight when active carrier
      if (isCarrier) {
        ctx.shadowColor = "rgba(34, 197, 94, 0.78)";
        ctx.shadowBlur = 10 * uiScale;
      }
      ctx.beginPath();
      ctx.ellipse(footU, footV, rx, ry, 0, 0, Math.PI * 2);
      ctx.fillStyle = isCarrier
        ? "rgba(34, 197, 94, 0.28)"
        : isHighlighted
        ? "rgba(250, 204, 21, 0.28)"
        : "rgba(59, 130, 246, 0.24)";
      ctx.fill();
      ctx.lineWidth = (isCarrier || isHighlighted ? 2.6 : 2.0) * uiScale;
      ctx.strokeStyle = isCarrier ? "#22C55E" : isHighlighted ? "#FACC15" : "#3B82F6";
      ctx.stroke();

      // Crisp inner ring
      ctx.shadowBlur = 0;
      ctx.beginPath();
      ctx.ellipse(footU, footV, rx * 0.64, ry * 0.64, 0, 0, Math.PI * 2);
      ctx.lineWidth = (isCarrier ? 1.5 : 1.0) * uiScale;
      ctx.strokeStyle = isCarrier ? "#E11D48" : "rgba(191, 219, 254, 0.82)";
      ctx.stroke();

      const rawLabel = _tvCleanText(p.label || (jNum ? `#${jNum}` : `#${p.id}`));
      renderedTeam0Labels.push({
        footU,
        footV,
        rx,
        ry,
        depthScale,
        label: rawLabel,
        isCarrier,
        isHighlighted,
        isKeyReceiver,
      });
    } else {
      // Team 1 (Real Madrid): clean #EF4444 red foot ring (no name clutter)
      ctx.beginPath();
      ctx.ellipse(footU, footV, rx, ry, 0, 0, Math.PI * 2);
      ctx.fillStyle = isCarrier ? "rgba(225, 29, 72, 0.30)" : "rgba(239, 68, 68, 0.18)";
      ctx.fill();
      ctx.lineWidth = (isCarrier ? 2.4 : 1.75) * uiScale;
      ctx.strokeStyle = isCarrier ? "#22C55E" : "#EF4444";
      ctx.stroke();
    }
    ctx.restore();
  });

  // =========================================================================
  // LAYER 4: HIGH-CONTRAST ACTIVE IN-PLAY MATCH BALL (#FACC15 + #0F172A)
  // =========================================================================
  if (Array.isArray(data.ball) && data.ball.length >= 2 && _tvIsNum(data.ball[0]) && _tvIsNum(data.ball[1])) {
    const ballPt = projectPitchToCanvas(data.ball[0], data.ball[1], data, cssW, cssH, frameW, frameH);
    if (ballPt && ballPt.inBounds) {
      const br = 7.2 * uiScale;
      ctx.save();
      ctx.shadowColor = "rgba(250, 204, 21, 0.90)";
      ctx.shadowBlur = 14 * uiScale;

      // Outer #0F172A dark outline
      ctx.beginPath();
      ctx.arc(ballPt.x, ballPt.y, br + 2.2 * uiScale, 0, Math.PI * 2);
      ctx.fillStyle = "#0F172A";
      ctx.fill();

      // Vivid neon yellow/amber ring #FACC15
      ctx.beginPath();
      ctx.arc(ballPt.x, ballPt.y, br, 0, Math.PI * 2);
      ctx.strokeStyle = "#FACC15";
      ctx.lineWidth = 3.0 * uiScale;
      ctx.stroke();

      // Crisp inner core
      ctx.shadowBlur = 0;
      ctx.beginPath();
      ctx.arc(ballPt.x, ballPt.y, 2.3 * uiScale, 0, Math.PI * 2);
      ctx.fillStyle = "#FEF08A";
      ctx.fill();
      ctx.restore();
    }
  }

  // =========================================================================
  // LAYER 5: ANTI-OVERLAP TEAM 0 IDENTITY PILLS & KEY RECEIVER STACKED BADGES
  // =========================================================================
  const placedPills = [];

  // Key Receiver stacked dark badges in PASSING mode
  if (keyReceiver) {
    const krPt = resolvePoint([keyReceiver.u, keyReceiver.v], [keyReceiver.x, keyReceiver.y]);
    if (krPt) {
      const krNormV = Math.max(0, Math.min(1, (krPt.y - rect.offsetY) / Math.max(1, rect.drawH)));
      const krDepth = Math.max(0.62, Math.min(1.22, 0.54 + krNormV * 0.68));
      const baseTopY = krPt.y - Math.round(58 * krDepth * uiScale);
      const badgeStack = [
        {
          text: "KEY RECEIVER",
          bg: "rgba(15, 23, 42, 0.94)",
          border: "#10B981",
          color: "#34D399",
          fontSize: Math.round(9.5 * uiScale),
        },
        {
          text: `VALUE ${Math.round(Number(keyReceiver.value_score) || 0)}/100`,
          bg: "rgba(15, 23, 42, 0.94)",
          border: "rgba(255, 255, 255, 0.35)",
          color: "#FFFFFF",
          fontSize: Math.round(10 * uiScale),
        },
      ];
      if (keyReceiver.line_break === true) {
        badgeStack.push({
          text: "LINE BREAK",
          bg: "rgba(245, 158, 11, 0.95)",
          border: "#0F172A",
          color: "#0F172A",
          fontSize: Math.round(9.5 * uiScale),
        });
      }

      const stepH = Math.round(18 * uiScale);
      const startY = Math.max(rect.offsetY + 14, baseTopY - (badgeStack.length - 1) * stepH);
      badgeStack.forEach((b, idx) => {
        const box = _tvDrawPillBadge(ctx, krPt.x, startY + idx * stepH, b.text, {
          fontSize: b.fontSize,
          fontWeight: 900,
          bg: b.bg,
          border: b.border,
          borderWidth: 1.3,
          color: b.color,
          padX: 8,
          padY: 3,
        }, rect);
        placedPills.push(box);
      });
    }
  }

  // Team 0 anti-overlap pill labels (p.label e.g. "#10 Yamal", "#8 Pedri")
  renderedTeam0Labels.forEach((item) => {
    const fontSize = Math.max(9, Math.round(10.5 * item.depthScale * uiScale));
    ctx.save();
    ctx.font = `800 ${fontSize}px Inter, system-ui, sans-serif`;
    const textW = Math.ceil(ctx.measureText(item.label).width);
    const padX = Math.round(7 * uiScale);
    const totalW = textW + padX * 2;
    const pillH = Math.round(fontSize + 7 * uiScale);

    let pillX = Math.round(item.footU - totalW * 0.5);
    let pillY = Math.round(item.footV + item.ry + 4 * uiScale);
    pillX = Math.max(rect.offsetX + 3, Math.min(rect.offsetX + rect.drawW - totalW - 3, pillX));

    for (let attempt = 0; attempt < 4; attempt++) {
      let collided = false;
      for (let k = 0; k < placedPills.length; k++) {
        const o = placedPills[k];
        if (
          pillX < o.x + o.w + 3 &&
          pillX + totalW + 3 > o.x &&
          pillY < o.y + o.h + 2 &&
          pillY + pillH + 2 > o.y
        ) {
          pillY = o.y + o.h + 3;
          collided = true;
        }
      }
      if (!collided) break;
    }

    pillY = Math.max(rect.offsetY + 3, Math.min(rect.offsetY + rect.drawH - pillH - 3, pillY));
    placedPills.push({ x: pillX, y: pillY, w: totalW, h: pillH });

    ctx.fillStyle = "rgba(15, 23, 42, 0.88)";
    _tvRoundRectPath(ctx, pillX, pillY, totalW, pillH, 4);
    ctx.fill();

    ctx.strokeStyle = item.isCarrier
      ? "#22C55E"
      : item.isKeyReceiver
      ? "#10B981"
      : item.isHighlighted
      ? "#FACC15"
      : "rgba(59, 130, 246, 0.75)";
    ctx.lineWidth = (item.isCarrier || item.isKeyReceiver || item.isHighlighted ? 1.4 : 1.0) * uiScale;
    _tvRoundRectPath(ctx, pillX, pillY, totalW, pillH, 4);
    ctx.stroke();

    ctx.fillStyle = item.isCarrier ? "#86EFAC" : item.isHighlighted ? "#FDE047" : "#F8FAFC";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(item.label, pillX + totalW * 0.5, pillY + pillH * 0.5 + 0.5);
    ctx.restore();
  });

  ctx.restore();
}

// ==========================================================================
// 10. SPORTS APP INTERACTIVE SQUAD & SEAMLESS HIGHLIGHT CONTROLS
// ==========================================================================
const MU_SQUAD_PROFILES = [
  { number: 10, name: "Lamine Yamal",    role: "RW (Tiền đạo phải)", speed: "33.2 km/h", dist: "10.4 km", rating: "9.2", sub: "Đột phá cánh phải · 5.1k m²" },
  { number: 8,  name: "Pedri",           role: "LCM (Tiền vệ công)", speed: "28.5 km/h", dist: "11.8 km", rating: "9.0", sub: "Linh hồn tuyến giữa · 94% chuyền" },
  { number: 11, name: "Raphinha",        role: "CF (Tiền đạo cắm)",  speed: "32.7 km/h", dist: "10.6 km", rating: "8.8", sub: "⚽ Ghi bàn 61' · Rời sân 86'" },
  { number: 16, name: "Rodri",           role: "CDM (Tiền vệ trụ)",  speed: "27.6 km/h", dist: "11.2 km", rating: "8.7", sub: "Trục đôi thu hồi bóng · 5.6k pts" },
  { number: 5,  name: "Pau Cubarsi",     role: "RCB (Trung vệ)",     speed: "29.8 km/h", dist: "9.8 km",  rating: "8.5", sub: "Phát động bóng dài sân nhà" },
  { number: 18, name: "Gerard Martin",   role: "LCB (Trung vệ)",     speed: "29.2 km/h", dist: "9.4 km",  rating: "7.8", sub: "5.0k điểm định vị mốc" },
  { number: 2,  name: "Joao Cancelo",    role: "LB (Hậu vệ trái)",   speed: "31.4 km/h", dist: "10.2 km", rating: "8.2", sub: "Inverted Fullback bó trung lộ" },
  { number: 7,  name: "Fermin Lopez",    role: "RCM (Tiền vệ)",      speed: "30.2 km/h", dist: "9.1 km",  rating: "8.0", sub: "Đá chính · Rời sân 74'" },
  { number: 17, name: "Anthony Gordon",  role: "LW (Tiền đạo trái)", speed: "33.6 km/h", dist: "9.5 km",  rating: "7.9", sub: "Đá chính · Rời sân 86'" },
  { number: 12, name: "Xavi Espart",     role: "RB (Hậu vệ phải)",   speed: "29.5 km/h", dist: "4.2 km",  rating: "7.4", sub: "Đá chính · Rời sân 30'" },
  { number: 1,  name: "Joan Garcia",     role: "GK (Thủ môn)",       speed: "15.1 km/h", dist: "4.9 km",  rating: "8.1", sub: "Khóa chặt vòng cấm sân nhà" },
  { number: 3,  name: "Alejandro Balde", role: "LB/RB (Dự bị)",      speed: "34.1 km/h", dist: "6.8 km",  rating: "8.0", sub: "Vào sân 30' (thay Espart)" },
  { number: 21, name: "Frenkie de Jong", role: "CM (Dự bị)",         speed: "28.9 km/h", dist: "3.5 km",  rating: "8.1", sub: "Vào sân 74' (thay Fermín)" },
  { number: 9,  name: "Gabriel Jesus",   role: "ST (Dự bị)",         speed: "29.8 km/h", dist: "2.1 km",  rating: "7.6", sub: "Vào sân 86' (thay Raphinha)" },
  { number: 14, name: "Karim Adeyemi",   role: "LW (Dự bị)",         speed: "34.5 km/h", dist: "2.2 km",  rating: "7.7", sub: "Vào sân 86' (thay Gordon)" },
];

function renderMuSquadDeck() {
  const container = document.getElementById("muSquadCardsDeck");
  if (!container) return;
  const currentHighlighted = window.HIGHLIGHTED_PLAYER_ID || null;

  container.innerHTML = MU_SQUAD_PROFILES.map((p) => {
    const isHigh = currentHighlighted === p.number;
    return `
      <div class="squad-card ${isHigh ? 'highlighted' : ''}" data-number="${p.number}">
        <div class="sc-head">
          <span class="sc-num">#${p.number}</span>
          <span class="sc-rating">${p.rating} ★</span>
        </div>
        <div class="sc-name">${p.name}</div>
        <div class="sc-role">${p.role}</div>
        <div class="sc-sub">${p.sub}</div>
        <div class="sc-meta">
          <span class="sc-speed">⚡ ${p.speed}</span>
          <span class="sc-dist">📍 ${p.dist}</span>
        </div>
      </div>
    `;
  }).join("");

  container.querySelectorAll(".squad-card").forEach((card) => {
    card.addEventListener("click", () => {
      const num = parseInt(card.getAttribute("data-number"), 10);
      if (window.HIGHLIGHTED_PLAYER_ID === num) {
        window.HIGHLIGHTED_PLAYER_ID = null;
      } else {
        window.HIGHLIGHTED_PLAYER_ID = num;
      }
      renderMuSquadDeck();
      renderTactiVideoOverlay(currentFrame);
    });
  });
}

function renderSeamlessChips() {
  const listEl = document.getElementById("seamlessChipsList");
  if (!listEl) return;
  const clips = (APP_STATE && APP_STATE.seamless_clips) ? APP_STATE.seamless_clips : [];
  const curPeriod = (APP_STATE && APP_STATE.config) ? APP_STATE.config.match_period : "seamless_barca_rally_01";

  if (!clips.length) return;

  let html = clips.map((c) => {
    const isActive = c.id === curPeriod;
    const badgeColor = c.badge.includes("WINNER") || c.badge.includes("EQUALIZER") || c.badge.includes("PENALTY")
      ? "red"
      : c.badge.includes("ROMA")
      ? "yellow"
      : c.badge.includes("DEFENSE")
      ? "green"
      : "blue";
    return `
      <button class="seamless-chip ${isActive ? 'active' : ''}" data-period="${c.id}">
        <span class="chip-badge ${badgeColor}">${c.badge}</span>
        <span class="chip-title">${c.short_title || c.title}</span>
      </button>
    `;
  }).join("");

  html += `
    <button class="seamless-chip ${curPeriod === 'full_90m' ? 'active' : ''}" data-period="full_90m">
      <span class="chip-badge gray">90 MINS</span>
      <span class="chip-title">🔥 Toàn trận 90 Phút</span>
    </button>
  `;

  listEl.innerHTML = html;

  listEl.querySelectorAll(".seamless-chip").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const targetPeriod = btn.getAttribute("data-period");
      await selectSeamlessPeriod(targetPeriod);
    });
  });
}

async function selectSeamlessPeriod(periodKey) {
  stopPlayback();
  currentFrame = 0;
  window.currentFrame = 0;
  const periodSel = document.getElementById("selectMatchPeriod");
  if (periodSel) periodSel.value = periodKey;

  document.querySelectorAll(".seamless-chip").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-period") === periodKey);
  });

  try {
    const res = await fetch("/api/match-center/select-period", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ period: periodKey }),
    });
    if (res.ok) {
      APP_STATE = await res.json();
      window.APP_STATE = APP_STATE;
      hydrateUI();
      setTimeout(() => {
        startPlayback();
      }, 150);
    }
  } catch (err) {
    console.error("Failed to select period:", err);
  }
}



function renderGoalkeeperSpecializedView(player, container) {
  const gk = player.gk_analysis || {
    rating: 4.5,
    match_review: {
      summary: "Trong trận El Clásico này, Joan García nhận điểm số 4.5/10 do phải vào lưới nhặt bóng trước các đợt chuyển trạng thái siêu tốc và dứt điểm sắc bén của Real Madrid (Mbappé, Vinicius Jr). Tuy nhiên, dưới triều đại Hansi Flick, Joan García đảm nhận vai trò 'Sweeper-Keeper' cực kỳ áp lực khi hàng thủ dâng cao quá nửa sân để giăng bẫy việt vị. Dù chịu nhiều sức ép, anh vẫn có những tình huống cản phá xuất thần và đóng vai trò điểm tựa phân phối bóng ngắn từ vòng 5m50.",
      tactical_role: "Sweeper-Keeper dâng cao & Điểm tựa phân phối bóng ngắn từ tuyến 1 (Build-up Anchor)",
      command_of_area: "Kiểm soát bóng bổng vòng cấm tuyệt đối (tỷ lệ thành công 100%), chủ động băng cắt ngoài vòng 16m50 một lần giải nguy kịp thời trước đà bứt tốc của Mbappé."
    },
    saves: [
      {
        min: "18'",
        title: "Cứu thua đối mặt 1v1 cự ly gần",
        opponent: "Vinicius Jr",
        shot_distance: "9.5m",
        xG: 0.42,
        description: "Vinicius bứt tốc vượt qua hành lang phải, Joan García khép góc cực nhanh và dùng chân cản phá xuất thần cú dứt điểm chìm vào góc xa."
      },
      {
        min: "37'",
        title: "Bay người đẩy bóng vọt xà ngang",
        opponent: "Federico Valverde",
        shot_distance: "23.0m",
        xG: 0.18,
        description: "Cú nã đại bác mu lai má ngoài cực căng (vận tốc 104 km/h), Joan García bật người hết cỡ đẩy bóng chạm mép trên xà ngang cứu thua."
      },
      {
        min: "64'",
        title: "Lao ra phá bóng quét ngoài vòng 16m50 (Sweeper Action)",
        opponent: "Kylian Mbappé",
        shot_distance: "22.5m",
        xG: 0.35,
        description: "Mbappé phá bẫy việt vị băng xuống, Joan García lao ra khỏi vòng cấm 7 mét phá bóng bằng chân dũng cảm giải nguy ngay trước mũi giày đối thủ."
      },
      {
        min: "82'",
        title: "Bắt dính quả phạt góc xoáy nguy hiểm",
        opponent: "Luka Modrić",
        shot_distance: "Quả phạt góc",
        xG: 0.12,
        description: "Bật cao giữa vòng vây của Rüdiger và Bellingham để ôm gọn quả phạt góc xoáy vào cột hai, dập tắt đợt hãm thành cuối trận của Real Madrid."
      }
    ],
    passes: {
      total_passes: 34,
      accurate_passes: 28,
      accuracy_pct: 82.4,
      short_buildup: {
        attempted: 22,
        completed: 21,
        pct: 95.5,
        description: "Phát động bóng ngắn thoát pressing sân nhà xuất sắc, kết nối mượt mà với Pau Cubarsí #5 (14 đường) và Rodri #16 (7 đường)."
      },
      long_balls: {
        attempted: 12,
        completed: 7,
        pct: 58.3,
        description: "Phát bóng dài vượt tuyến hướng tới biên phải của Lamine Yamal #10 nhằm khai thác khoảng trống sau lưng Mendy."
      },
      under_pressure: {
        attempted: 6,
        completed: 5,
        pct: 83.3,
        description: "Xử lý bằng chân điềm tĩnh khi bị tiền đạo Real Madrid vây ráp gắt gao trong vòng cấm."
      }
    },
    verdict: "Điểm số 4.5 phản ánh áp lực lớn từ các bàn thua của Barça, nhưng màn trình diễn của Joan García ở khả năng phân phối bóng chân (82.4%) và phản xạ tầm gần (4 pha cứu thua) vẫn là điểm sáng đáng khích lệ trong triết lý bóng đá của Hansi Flick."
  };

  container.innerHTML = `
    <!-- NOTICE BADGE -->
    <div style="background: rgba(237, 187, 0, 0.12); border: 1px solid rgba(237, 187, 0, 0.4); border-radius: 10px; padding: 12px 16px; margin-bottom: 14px; display: flex; align-items: center; justify-content: space-between;">
      <div style="display: flex; align-items: center; gap: 10px;">
        <span style="font-size: 24px;">🧤</span>
        <div>
          <div style="font-weight: 800; font-size: 13.5px; color: #fff;">
            CHẾ ĐỘ PHÂN TÍCH CHUYÊN SÂU THỦ MÔN (GOALKEEPER PERFORMANCE SUITE)
          </div>
          <div style="font-size: 11px; color: #cbd5e1;">
            Không vẽ Heatmap vùng sân đối với vị trí thủ môn &bull; Tập trung trích xuất phản xạ cứu thua, phân phối bóng & nhận xét chiến thuật
          </div>
        </div>
      </div>
      <div style="background: #e11d48; color: #fff; font-weight: 900; font-size: 14px; padding: 6px 14px; border-radius: 8px; letter-spacing: 0.5px;">
        SOFASCORE: ${gk.rating}
      </div>
    </div>

    <!-- 1. TACTICAL ASSESSMENT & ROLE OVERVIEW -->
    <div style="background: var(--bg-card); border: 1px solid var(--border-subtle); border-radius: 10px; padding: 14px; margin-bottom: 14px;">
      <div style="font-size: 12.5px; font-weight: 800; color: #60a5fa; margin-bottom: 8px; display: flex; align-items: center; gap: 8px;">
        <span>📋</span>
        <span>NHẬN XÉT CHIẾN THUẬT VÀ PHONG ĐỘ TRẬN ĐẤU</span>
      </div>
      <p style="font-size: 12px; line-height: 1.65; color: #e2e8f0; margin: 0 0 10px 0;">
        ${gk.match_review.summary}
      </p>
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px; background: rgba(15, 23, 42, 0.6); padding: 10px; border-radius: 8px;">
        <div>
          <div style="font-size: 10.5px; color: var(--text-secondary); font-weight: 700;">VAI TRÒ TRÊN SÂN</div>
          <div style="font-size: 11.5px; font-weight: 800; color: var(--sofa-amber);">${gk.match_review.tactical_role}</div>
        </div>
        <div>
          <div style="font-size: 10.5px; color: var(--text-secondary); font-weight: 700;">CHỈ HUY VÒNG CẤM</div>
          <div style="font-size: 11.5px; font-weight: 700; color: var(--sofa-green);">${gk.match_review.command_of_area}</div>
        </div>
      </div>
    </div>

    <!-- 2. EXTRACTED KEY SAVES & SHOT STOPPING -->
    <div style="background: var(--bg-card); border: 1px solid var(--border-subtle); border-radius: 10px; padding: 14px; margin-bottom: 14px;">
      <div style="font-size: 12.5px; font-weight: 800; color: var(--sofa-green); margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center;">
        <span style="display: flex; align-items: center; gap: 8px;">
          <span>🛡️</span>
          <span>TRÍCH XUẤT CÁC PHA CỨU THUA THEN CHỐT (${gk.saves.length} TÌNH HUỐNG)</span>
        </span>
        <span style="font-size: 11px; color: var(--text-secondary); font-weight: 600;">xG đối mặt ngăn chặn: 0.89</span>
      </div>
      <div style="display: flex; flex-direction: column; gap: 8px;">
        ${gk.saves.map((s, idx) => `
          <div style="background: rgba(30, 41, 59, 0.7); border: 1px solid rgba(51, 65, 85, 0.8); border-radius: 8px; padding: 10px 12px; display: flex; gap: 12px; align-items: flex-start;">
            <div style="background: #004D98; color: #EDBB00; font-weight: 900; font-size: 12px; padding: 4px 8px; border-radius: 6px; min-width: 38px; text-align: center;">
              ${s.min}
            </div>
            <div style="flex: 1;">
              <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
                <strong style="color: #fff; font-size: 12px;">${s.title}</strong>
                <span style="font-size: 10.5px; color: #ff8078;">vs ${s.opponent} &bull; Cự ly: ${s.shot_distance}</span>
              </div>
              <div style="font-size: 11.5px; color: #94a3b8; line-height: 1.45;">
                ${s.description}
              </div>
            </div>
          </div>
        `).join("")}
      </div>
    </div>

    <!-- 3. PASS DISTRIBUTION & BUILD-UP EXTRACTION -->
    <div style="background: var(--bg-card); border: 1px solid var(--border-subtle); border-radius: 10px; padding: 14px; margin-bottom: 14px;">
      <div style="font-size: 12.5px; font-weight: 800; color: var(--sofa-amber); margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center;">
        <span style="display: flex; align-items: center; gap: 8px;">
          <span>🎯</span>
          <span>TRÍCH XUẤT ĐƯỜNG CHUYỀN & PHÂN PHỐI BÓNG (${gk.passes.accurate_passes}/${gk.passes.total_passes} &bull; ${gk.passes.accuracy_pct}%)</span>
        </span>
        <span style="font-size: 11px; color: #60a5fa; font-weight: 700;">Build-up from the Back</span>
      </div>

      <div style="display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; margin-bottom: 10px;">
        <div style="background: rgba(15, 23, 42, 0.6); padding: 9px; border-radius: 8px; border: 1px solid var(--border-subtle);">
          <div style="font-size: 10.5px; color: var(--text-secondary);">Chuyền ngắn thoát pressing</div>
          <div style="font-size: 15px; font-weight: 900; color: var(--sofa-green);">${gk.passes.short_buildup.completed}/${gk.passes.short_buildup.attempted} <span style="font-size: 11px;">(${gk.passes.short_buildup.pct}%)</span></div>
          <div style="font-size: 10px; color: #94a3b8; margin-top: 2px;">Điểm đến: Cubarsí #5, Rodri #16</div>
        </div>
        <div style="background: rgba(15, 23, 42, 0.6); padding: 9px; border-radius: 8px; border: 1px solid var(--border-subtle);">
          <div style="font-size: 10.5px; color: var(--text-secondary);">Phát bóng dài vượt tuyến</div>
          <div style="font-size: 15px; font-weight: 900; color: #60a5fa;">${gk.passes.long_balls.completed}/${gk.passes.long_balls.attempted} <span style="font-size: 11px;">(${gk.passes.long_balls.pct}%)</span></div>
          <div style="font-size: 10px; color: #94a3b8; margin-top: 2px;">Mục tiêu: Lamine Yamal #10</div>
        </div>
        <div style="background: rgba(15, 23, 42, 0.6); padding: 9px; border-radius: 8px; border: 1px solid var(--border-subtle);">
          <div style="font-size: 10.5px; color: var(--text-secondary);">Chuyền dưới áp lực cao</div>
          <div style="font-size: 15px; font-weight: 900; color: var(--sofa-amber);">${gk.passes.under_pressure.completed}/${gk.passes.under_pressure.attempted} <span style="font-size: 11px;">(${gk.passes.under_pressure.pct}%)</span></div>
          <div style="font-size: 10px; color: #94a3b8; margin-top: 2px;">Xử lý 1-2 chạm điềm tĩnh</div>
        </div>
      </div>
      <div style="font-size: 11px; color: #94a3b8; line-height: 1.45;">
        ${gk.passes.short_buildup.description}
      </div>
    </div>

    <!-- 4. SCOUTING VERDICT -->
    <div style="background: rgba(0, 77, 152, 0.14); border: 1px solid rgba(0, 77, 152, 0.4); border-radius: 10px; padding: 12px 14px;">
      <div style="font-size: 11.5px; font-weight: 800; color: #93c5fd; margin-bottom: 4px;">
        💡 ĐÁNH GIÁ TỔNG KẾT & LỜI KHUYÊN CHIẾN THUẬT
      </div>
      <div style="font-size: 11.5px; color: #e2e8f0; line-height: 1.5;">
        ${gk.verdict}
      </div>
    </div>
  `;
}
