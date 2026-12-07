(() => {
  'use strict';

  const PITCH_W = 105.0;
  const PITCH_H = 68.0;
  const CHUNK_SIZE = 150;
  const MAX_CACHED_CHUNKS = 40;
  const PREFETCH_AHEAD_CHUNKS = 2;
  const KR_HYSTERESIS_FRAMES = 6;
  const REPLAY_FADE_MS = 150;
  const DLT_MIN_PLAYERS = 8;
  const DLT_MAX_MEDIAN_ERR_PX = 8.0;

  document.title = 'VisionPitch';

  function hexToRgba(hex, alpha) {
    const clean = String(hex || '').replace('#', '').trim();
    if (clean.length === 3) {
      const r = parseInt(clean[0] + clean[0], 16);
      const g = parseInt(clean[1] + clean[1], 16);
      const b = parseInt(clean[2] + clean[2], 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
    if (clean.length === 6) {
      const r = parseInt(clean.slice(0, 2), 16);
      const g = parseInt(clean.slice(2, 4), 16);
      const b = parseInt(clean.slice(4, 6), 16);
      return `rgba(${r}, ${g}, ${b}, ${alpha})`;
    }
    return `rgba(59, 130, 246, ${alpha})`;
  }

  function isOutfieldPlayer(p) {
    if (!p || typeof p !== 'object') return false;
    if (p.is_gk || p.is_referee) return false;
    const role = String(p.role || p.cls || '').trim().toLowerCase();
    const slot = String(p.slot || p.pos || p.tactical_role || '').trim().toUpperCase();
    if (role === 'gk' || role === 'goalkeeper' || role === 'goal-keeper' || role === 'referee' || role === 'ref' || role === 'official') {
      return false;
    }
    if (slot === 'GK' || slot === 'REF' || slot === 'GOALKEEPER' || slot === 'REFEREE') {
      return false;
    }
    return true;
  }
  const COLOR_EMERALD = '#10B981';
  const COLOR_BALL = '#FACC15';
  const COLOR_BALL_STROKE = '#0F172A';
  const COLOR_PITCH_BG = '#080c14';
  const COLOR_PITCH_LINE = '#243045';

  const MODE_KPI_LABELS = {
    PASSING: ['OPTIONS', 'OPEN LANES', 'BLOCKED', 'PROGRESSION', 'BEST OPTION'],
    PRESSING: ['PRESSING', 'PRESSERS', 'PRESS FRAMES', 'UNDER PRESSURE', 'DEF LINE'],
  };

  // ==================== APPLICATION STATE ====================
  const app = {
    mode: 'PASSING',
    fps: 30,
    nFrames: 1,
    team0Name: 'FC Bayern',
    team0Code: 'FCB',
    team0Color: '#DC052D',
    team1Name: 'PSG',
    team1Code: 'PSG',
    team1Color: '#3B82F6',
    stateVideoW: 0,
    stateVideoH: 0,
    currentFrameIdx: 0,
    isScrubbing: false,
    overlayAlpha: 1.0,
    lastRenderTs: performance.now(),
    lastHudKey: '',

    // Key Receiver 6-frame UI hysteresis
    krStable: null,
    krCandidateJersey: null,
    krCandidateCount: 0,
    krMissCount: 0,

    // LRU Chunk Cache: Map<chunkStart, Object<frameIdxStr, frameObj>>
    chunkCache: new Map(),
    inFlightChunks: new Set(),
    activeControllers: new Map(),
    seekEpoch: 0,

    // Heatmap modal state (outfield-only, dynamic team filter)
    roster: [],
    hmTeamFilter: 0,
    hmOpen: false,
    hmKey: 'team_0',
    hmPeriod: 'full',
    hmMode: 'norm',
    hmCache: new Map(),
    hmAbort: null,
    hmLastPayload: null,
  };

  // ==================== DOM REFERENCES ====================
  const dom = {
    video: document.getElementById('tv-video'),
    overlay: document.getElementById('tv-overlay'),
    mapCanvas: document.getElementById('tv-map'),
    videoClock: document.getElementById('tv-video-clock'),
    playBtn: document.getElementById('tv-play-btn'),
    iconPlay: document.getElementById('tv-icon-play'),
    iconPause: document.getElementById('tv-icon-pause'),
    scrubber: document.getElementById('tv-scrubber'),
    frameCounter: document.getElementById('tv-frame-counter'),
    footerMode: document.getElementById('tv-footer-mode'),
    modeBtns: Array.from(document.querySelectorAll('.tv-mode-btn')),
    speedBtns: Array.from(document.querySelectorAll('.tv-speed-btn')),

    kpiLabels: [0, 1, 2, 3, 4].map((i) => document.getElementById(`kpi-label-${i}`)),
    kpiT0: [0, 1, 2, 3, 4].map((i) => document.getElementById(`kpi-t0-${i}`)),
    kpiT1: [0, 1, 2, 3, 4].map((i) => document.getElementById(`kpi-t1-${i}`)),

    possDot: document.getElementById('tv-poss-dot'),
    possTeam: document.getElementById('tv-poss-team'),
    possSub: document.getElementById('tv-poss-sub'),
    phaseTitle: document.getElementById('tv-phase-title'),
    phaseSub: document.getElementById('tv-phase-sub'),

    matchT0Name: document.getElementById('tv-match-t0-name'),
    matchT1Name: document.getElementById('tv-match-t1-name'),
    cardT0Name: document.getElementById('tv-card-t0-name'),
    cardT1Name: document.getElementById('tv-card-t1-name'),
    t0Width: document.getElementById('tv-t0-width'),
    t0Length: document.getElementById('tv-t0-length'),
    t0Lines: document.getElementById('tv-t0-lines'),
    t1Width: document.getElementById('tv-t1-width'),
    t1Length: document.getElementById('tv-t1-length'),
    t1Lines: document.getElementById('tv-t1-lines'),

    hmOpenBtn: document.getElementById('tv-heatmap-open'),
    hmModal: document.getElementById('tv-heatmap-modal'),
    hmCloseBtn: document.getElementById('tv-heatmap-close'),
    hmTeamTabs: Array.from(document.querySelectorAll('.tv-hm-team-tab')),
    hmTabT0: document.getElementById('tv-hm-tab-t0'),
    hmTabT1: document.getElementById('tv-hm-tab-t1'),
    hmRoster: document.getElementById('tv-hm-roster'),
    hmJersey: document.getElementById('tv-hm-jersey'),
    hmPlayerName: document.getElementById('tv-hm-player-name'),
    hmPlayerMeta: document.getElementById('tv-hm-player-meta'),
    hmPeriodBtns: Array.from(document.querySelectorAll('#tv-hm-period-group .tv-seg-btn')),
    hmModeBtns: Array.from(document.querySelectorAll('#tv-hm-mode-group .tv-seg-btn')),
    hmCanvas: document.getElementById('tv-hm-canvas'),
    hmEmpty: document.getElementById('tv-hm-empty'),
    hmEmptyTitle: document.getElementById('tv-hm-empty-title'),
    hmEmptySub: document.getElementById('tv-hm-empty-sub'),
    hmDist: document.getElementById('tv-hm-dist'),
    hmTopSpeed: document.getElementById('tv-hm-top-speed'),
    hmAvgSpeed: document.getElementById('tv-hm-avg-speed'),
    hmArea: document.getElementById('tv-hm-area'),
    hmAvgPos: document.getElementById('tv-hm-avg-pos'),
    hmSamples: document.getElementById('tv-hm-samples'),
    hmChBars: [0, 1, 2, 3, 4].map((i) => document.getElementById(`tv-hm-ch-${i}`)),
    hmChPcts: [0, 1, 2, 3, 4].map((i) => document.getElementById(`tv-hm-ch-pct-${i}`)),
  };

  const overlayCtx = dom.overlay.getContext('2d');
  const mapCtx = dom.mapCanvas.getContext('2d');
  const hmCtx = dom.hmCanvas.getContext('2d');

  // ==================== UTILITIES ====================
  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function isFiniteNum(v) {
    return typeof v === 'number' && Number.isFinite(v);
  }

  function formatMMSS(sec) {
    const s = Math.max(0, Math.floor(Number.isFinite(sec) ? sec : 0));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${String(m).padStart(2, '0')}:${String(rem).padStart(2, '0')}`;
  }

  function formatFrameNum(n) {
    const v = Math.max(0, Math.floor(Number.isFinite(n) ? n : 0));
    return String(v).padStart(6, '0');
  }

  function safeCarrierLabel(carrier) {
    if (!carrier) return '';
    if (typeof carrier.label === 'string' && carrier.label.trim().length > 0) {
      return carrier.label.trim();
    }
    if (carrier.jersey !== null && carrier.jersey !== undefined && carrier.jersey !== '') {
      return `#${carrier.jersey}`;
    }
    if (typeof carrier.player_name === 'string' && carrier.player_name.trim().length > 0) {
      return carrier.player_name.trim();
    }
    return 'Player';
  }

  function syncCanvasSize(canvas) {
    const rect = canvas.getBoundingClientRect();
    const cssW = Math.max(1, Math.round(rect.width));
    const cssH = Math.max(1, Math.round(rect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = Math.round(cssW * dpr);
    const targetH = Math.round(cssH * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    return { cssW, cssH, dpr };
  }

  // Exact rendered video rect accounting for object-fit: contain letterboxing (never hardcoded 1920x1080)
  function getVideoRect(canvasCssW, canvasCssH) {
    const vw = dom.video.videoWidth || app.stateVideoW;
    const vh = dom.video.videoHeight || app.stateVideoH;
    if (!vw || !vh || !canvasCssW || !canvasCssH) return null;
    const scale = Math.min(canvasCssW / vw, canvasCssH / vh);
    const rw = vw * scale;
    const rh = vh * scale;
    const rx = (canvasCssW - rw) * 0.5;
    const ry = (canvasCssH - rh) * 0.5;
    return { rx, ry, rw, rh, vw, vh, scale };
  }

  function uvToCanvas(u, v, vRect) {
    return [
      vRect.rx + (u / vRect.vw) * vRect.rw,
      vRect.ry + (v / vRect.vh) * vRect.rh,
    ];
  }

  function isUVInVideo(u, v, vRect, margin = 6) {
    return (
      isFiniteNum(u) &&
      isFiniteNum(v) &&
      u >= -margin &&
      u <= vRect.vw + margin &&
      v >= -margin &&
      v <= vRect.vh + margin
    );
  }

  function roundRectPath(ctx, x, y, w, h, r) {
    const rad = Math.min(r, w * 0.5, h * 0.5);
    ctx.beginPath();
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

  function drawArrowHead(ctx, fromX, fromY, toX, toY, size, color) {
    const angle = Math.atan2(toY - fromY, toX - fromX);
    ctx.save();
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(toX, toY);
    ctx.lineTo(toX - size * Math.cos(angle - Math.PI / 6.5), toY - size * Math.sin(angle - Math.PI / 6.5));
    ctx.lineTo(toX - size * Math.cos(angle + Math.PI / 6.5), toY - size * Math.sin(angle + Math.PI / 6.5));
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  // ==================== HOMOGRAPHY & NORMALIZED DLT ====================
  function projectMatrix3x3(H, x, y) {
    if (!Array.isArray(H) || H.length !== 3) return null;
    const r0 = H[0];
    const r1 = H[1];
    const r2 = H[2];
    const w = r2[0] * x + r2[1] * y + r2[2];
    if (!Number.isFinite(w) || Math.abs(w) < 1e-8) return null;
    const u = (r0[0] * x + r0[1] * y + r0[2]) / w;
    const v = (r1[0] * x + r1[1] * y + r1[2]) / w;
    if (!Number.isFinite(u) || !Number.isFinite(v)) return null;
    return [u, v];
  }

  function multiply3x3(A, B) {
    const C = [
      [0, 0, 0],
      [0, 0, 0],
      [0, 0, 0],
    ];
    for (let i = 0; i < 3; i++) {
      for (let j = 0; j < 3; j++) {
        C[i][j] = A[i][0] * B[0][j] + A[i][1] * B[1][j] + A[i][2] * B[2][j];
      }
    }
    return C;
  }

  // Symmetric 9x9 Jacobi eigensolver returning eigenvector of smallest eigenvalue
  function smallestEigenvector9x9(M) {
    const n = 9;
    const A = Array.from({ length: n }, (_, i) => M[i].slice());
    const V = Array.from({ length: n }, (_, i) => {
      const row = new Array(n).fill(0);
      row[i] = 1;
      return row;
    });

    for (let iter = 0; iter < 85; iter++) {
      let maxVal = 0;
      let p = 0;
      let q = 1;
      for (let i = 0; i < n; i++) {
        for (let j = i + 1; j < n; j++) {
          const val = Math.abs(A[i][j]);
          if (val > maxVal) {
            maxVal = val;
            p = i;
            q = j;
          }
        }
      }
      if (maxVal < 1e-12) break;

      const appVal = A[p][p];
      const aqqVal = A[q][q];
      const apqVal = A[p][q];
      const tau = (aqqVal - appVal) / (2 * apqVal);
      const t = tau >= 0 ? 1 / (tau + Math.hypot(1, tau)) : -1 / (-tau + Math.hypot(1, tau));
      const c = 1 / Math.hypot(1, t);
      const s = t * c;

      for (let k = 0; k < n; k++) {
        if (k !== p && k !== q) {
          const akp = A[k][p];
          const akq = A[k][q];
          A[k][p] = c * akp - s * akq;
          A[p][k] = A[k][p];
          A[k][q] = s * akp + c * akq;
          A[q][k] = A[k][q];
        }
      }
      A[p][p] = c * c * appVal - 2 * s * c * apqVal + s * s * aqqVal;
      A[q][q] = s * s * appVal + 2 * s * c * apqVal + c * c * aqqVal;
      A[p][q] = 0;
      A[q][p] = 0;

      for (let k = 0; k < n; k++) {
        const vkp = V[k][p];
        const vkq = V[k][q];
        V[k][p] = c * vkp - s * vkq;
        V[k][q] = s * vkp + c * vkq;
      }
    }

    let minIdx = 0;
    let minVal = A[0][0];
    for (let i = 1; i < n; i++) {
      if (A[i][i] < minVal) {
        minVal = A[i][i];
        minIdx = i;
      }
    }
    const vec = new Array(n);
    for (let k = 0; k < n; k++) {
      vec[k] = V[k][minIdx];
    }
    return vec;
  }

  // Hartley-normalized DLT from >= 8 tracked players with strict < 8px median reprojection validation
  function computeValidatedDLT(players) {
    if (!Array.isArray(players) || players.length < DLT_MIN_PLAYERS) return null;

    const pts = [];
    for (let i = 0; i < players.length; i++) {
      const p = players[i];
      if (isFiniteNum(p.x) && isFiniteNum(p.y) && isFiniteNum(p.u) && isFiniteNum(p.v)) {
        pts.push(p);
      }
    }
    if (pts.length < DLT_MIN_PLAYERS) return null;

    let mx = 0;
    let my = 0;
    let mu = 0;
    let mv = 0;
    for (let i = 0; i < pts.length; i++) {
      mx += pts[i].x;
      my += pts[i].y;
      mu += pts[i].u;
      mv += pts[i].v;
    }
    const invN = 1 / pts.length;
    mx *= invN;
    my *= invN;
    mu *= invN;
    mv *= invN;

    let dxy = 0;
    let duv = 0;
    for (let i = 0; i < pts.length; i++) {
      dxy += Math.hypot(pts[i].x - mx, pts[i].y - my);
      duv += Math.hypot(pts[i].u - mu, pts[i].v - mv);
    }
    dxy *= invN;
    duv *= invN;
    if (dxy < 1e-4 || duv < 1e-4) return null;

    const sXY = Math.SQRT2 / dxy;
    const sUV = Math.SQRT2 / duv;

    // Accumulate 9x9 normal matrix A^T A directly
    const ATA = Array.from({ length: 9 }, () => new Array(9).fill(0));
    const addRow = (r) => {
      for (let i = 0; i < 9; i++) {
        const ri = r[i];
        if (ri === 0) continue;
        for (let j = i; j < 9; j++) {
          ATA[i][j] += ri * r[j];
        }
      }
    };

    for (let i = 0; i < pts.length; i++) {
      const nx = (pts[i].x - mx) * sXY;
      const ny = (pts[i].y - my) * sXY;
      const nu = (pts[i].u - mu) * sUV;
      const nv = (pts[i].v - mv) * sUV;
      addRow([-nx, -ny, -1, 0, 0, 0, nu * nx, nu * ny, nu]);
      addRow([0, 0, 0, -nx, -ny, -1, nv * nx, nv * ny, nv]);
    }
    for (let i = 0; i < 9; i++) {
      for (let j = 0; j < i; j++) {
        ATA[i][j] = ATA[j][i];
      }
    }

    const h = smallestEigenvector9x9(ATA);
    const Hn = [
      [h[0], h[1], h[2]],
      [h[3], h[4], h[5]],
      [h[6], h[7], h[8]],
    ];

    const Txy = [
      [sXY, 0, -sXY * mx],
      [0, sXY, -sXY * my],
      [0, 0, 1],
    ];
    const TuvInv = [
      [1 / sUV, 0, mu],
      [0, 1 / sUV, mv],
      [0, 0, 1],
    ];

    const H = multiply3x3(multiply3x3(TuvInv, Hn), Txy);
    const norm = H[2][2];
    if (!Number.isFinite(norm) || Math.abs(norm) < 1e-12) return null;
    for (let i = 0; i < 3; i++) {
      for (let j = 0; j < 3; j++) {
        H[i][j] /= norm;
      }
    }

    // Strict median reprojection error check (< 8px)
    const errs = [];
    for (let i = 0; i < pts.length; i++) {
      const proj = projectMatrix3x3(H, pts[i].x, pts[i].y);
      if (!proj) return null;
      errs.push(Math.hypot(proj[0] - pts[i].u, proj[1] - pts[i].v));
    }
    errs.sort((a, b) => a - b);
    const mid = Math.floor(errs.length / 2);
    const medianErr = errs.length % 2 === 1 ? errs[mid] : 0.5 * (errs[mid - 1] + errs[mid]);
    if (!Number.isFinite(medianErr) || medianErr >= DLT_MAX_MEDIAN_ERR_PX) {
      return null;
    }
    return H;
  }

  function resolvePitchToVideoMatrix(fObj) {
    if (!fObj) return null;
    if (fObj._cachedPitchToVideo !== undefined) {
      return fObj._cachedPitchToVideo;
    }
    let mat = null;
    if (fObj.homography && Array.isArray(fObj.homography.H_inv) && fObj.homography.H_inv.length === 3) {
      mat = fObj.homography.H_inv;
    } else if (Array.isArray(fObj.players) && fObj.players.length >= DLT_MIN_PLAYERS) {
      mat = computeValidatedDLT(fObj.players);
    }
    fObj._cachedPitchToVideo = mat;
    return mat;
  }

  // ==================== LRU CHUNK PREFETCH ENGINE ====================
  function chunkStartForFrame(frameIdx) {
    return Math.max(0, Math.floor(frameIdx / CHUNK_SIZE) * CHUNK_SIZE);
  }

  function touchChunkLRU(chunkStart, framesMap) {
    if (app.chunkCache.has(chunkStart)) {
      app.chunkCache.delete(chunkStart);
    }
    app.chunkCache.set(chunkStart, framesMap);
    while (app.chunkCache.size > MAX_CACHED_CHUNKS) {
      const oldestKey = app.chunkCache.keys().next().value;
      app.chunkCache.delete(oldestKey);
    }
  }

  function getCachedFrame(frameIdx) {
    const cs = chunkStartForFrame(frameIdx);
    const bucket = app.chunkCache.get(cs);
    if (!bucket) return null;
    const fObj = bucket[String(frameIdx)];
    if (fObj) return fObj;
    // Slight tolerance +/-1 frame if exact key absent
    return bucket[String(frameIdx - 1)] || bucket[String(frameIdx + 1)] || null;
  }

  function abortInFlightFetches() {
    app.seekEpoch += 1;
    app.activeControllers.forEach((ctrl) => {
      try {
        ctrl.abort();
      } catch (_) {
        // ignore
      }
    });
    app.activeControllers.clear();
    app.inFlightChunks.clear();
  }

  async function fetchChunk(chunkStart, epochSnapshot) {
    if (chunkStart < 0 || chunkStart >= app.nFrames) return;
    if (app.chunkCache.has(chunkStart) || app.inFlightChunks.has(chunkStart)) return;

    app.inFlightChunks.add(chunkStart);
    const controller = new AbortController();
    app.activeControllers.set(chunkStart, controller);

    try {
      const url = `/api/match-center/frames-window?start=${chunkStart}&count=${CHUNK_SIZE}`;
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) return;
      const data = await res.json();
      if (epochSnapshot !== app.seekEpoch) return;

      if (data && data.ok && data.frames && typeof data.frames === 'object') {
        touchChunkLRU(chunkStart, data.frames);
        if (isFiniteNum(data.max_available_frame) && data.max_available_frame + 1 > app.nFrames) {
          app.nFrames = Math.max(app.nFrames, data.max_available_frame + 1);
          dom.scrubber.max = String(Math.max(1, app.nFrames - 1));
        }
        // If video is paused on a frame in this chunk, refresh immediately
        if (chunkStartForFrame(app.currentFrameIdx) === chunkStart) {
          renderFrameNow(app.currentFrameIdx, true);
        }
      }
    } catch (err) {
      if (err && err.name !== 'AbortError') {
        console.warn('[VisionPitch] Chunk fetch error:', chunkStart, err);
      }
    } finally {
      app.inFlightChunks.delete(chunkStart);
      if (app.activeControllers.get(chunkStart) === controller) {
        app.activeControllers.delete(chunkStart);
      }
    }
  }

  function ensureChunksForFrame(frameIdx) {
    const baseChunk = chunkStartForFrame(frameIdx);
    const epoch = app.seekEpoch;
    for (let i = 0; i <= PREFETCH_AHEAD_CHUNKS; i++) {
      const cs = baseChunk + i * CHUNK_SIZE;
      if (cs < app.nFrames && !app.chunkCache.has(cs) && !app.inFlightChunks.has(cs)) {
        fetchChunk(cs, epoch);
      }
    }
  }

  function flushAndSeekToFrame(targetFrame) {
    const clamped = clamp(Math.round(targetFrame), 0, Math.max(0, app.nFrames - 1));
    app.currentFrameIdx = clamped;
    resetKeyReceiverHysteresis();
    abortInFlightFetches();

    // Update video currentTime if loaded
    if (dom.video && Number.isFinite(app.fps) && app.fps > 0) {
      const targetSec = clamped / app.fps;
      if (Math.abs((dom.video.currentTime || 0) - targetSec) > 0.02) {
        dom.video.currentTime = targetSec;
      }
    }

    ensureChunksForFrame(clamped);
    renderFrameNow(clamped, true);
  }

  // ==================== KEY RECEIVER 6-FRAME HYSTERESIS ====================
  function resetKeyReceiverHysteresis() {
    app.krStable = null;
    app.krCandidateJersey = null;
    app.krCandidateCount = 0;
    app.krMissCount = 0;
  }

  function resolveStableKeyReceiver(insight) {
    const passing = insight && insight.passing;
    const confirmed = Boolean(insight && insight.carrier && passing && passing.carrier_status === 'confirmed');
    const rawKr = confirmed && passing.key_receiver ? passing.key_receiver : null;

    if (!confirmed || !rawKr) {
      app.krMissCount += 1;
      app.krCandidateJersey = null;
      app.krCandidateCount = 0;
      if (app.krMissCount >= KR_HYSTERESIS_FRAMES) {
        app.krStable = null;
      }
      return null;
    }

    app.krMissCount = 0;
    const rawKey = `${insight.in_possession_team}:${rawKr.jersey}`;

    if (!app.krStable) {
      app.krStable = { key: rawKey, data: rawKr };
      app.krCandidateJersey = null;
      app.krCandidateCount = 0;
      return rawKr;
    }

    if (app.krStable.key === rawKey) {
      app.krStable.data = rawKr;
      app.krCandidateJersey = null;
      app.krCandidateCount = 0;
      return rawKr;
    }

    // Different candidate: require KR_HYSTERESIS_FRAMES consecutive frames before switching
    if (app.krCandidateJersey === rawKey) {
      app.krCandidateCount += 1;
    } else {
      app.krCandidateJersey = rawKey;
      app.krCandidateCount = 1;
    }

    if (app.krCandidateCount >= KR_HYSTERESIS_FRAMES) {
      app.krStable = { key: rawKey, data: rawKr };
      app.krCandidateJersey = null;
      app.krCandidateCount = 0;
      return rawKr;
    }

    // Keep previous key receiver's updated coordinates from current frame lanes if still available
    const lanes = Array.isArray(passing.lanes) ? passing.lanes : [];
    const prevJersey = app.krStable.data ? app.krStable.data.jersey : null;
    const matchingLane = lanes.find((ln) => ln.target_jersey === prevJersey && ln.status === 'open');
    if (matchingLane) {
      return {
        ...app.krStable.data,
        x: matchingLane.to_xy[0],
        y: matchingLane.to_xy[1],
        u: matchingLane.to_uv ? matchingLane.to_uv[0] : app.krStable.data.u,
        v: matchingLane.to_uv ? matchingLane.to_uv[1] : app.krStable.data.v,
        value_score: matchingLane.value_score,
      };
    }

    return rawKr;
  }

  // ==================== HEADER KPI & CONTEXT CARDS UPDATE ====================
  function setKpiCell(el, text) {
    const val = text === null || text === undefined || text === '' ? '—' : String(text);
    if (el.textContent !== val) {
      el.textContent = val;
    }
    el.classList.toggle('is-muted', val === '—');
  }

  function updateHeaderKPIs(insight) {
    const labels = MODE_KPI_LABELS[app.mode] || MODE_KPI_LABELS.PASSING;
    for (let i = 0; i < 5; i++) {
      if (dom.kpiLabels[i].textContent !== labels[i]) {
        dom.kpiLabels[i].textContent = labels[i];
      }
    }

    let t0Vals = ['—', '—', '—', '—', '—'];
    let t1Vals = ['—', '—', '—', '—', '—'];

    if (insight) {
      const possTeam = insight.in_possession_team;
      const hasCarrier = Boolean(insight.carrier);

      if (app.mode === 'PASSING') {
        const p = insight.passing;
        if (hasCarrier && p && (possTeam === 0 || possTeam === 1)) {
          const opts = isFiniteNum(p.options_count) ? String(p.options_count) : '—';
          const openPct = isFiniteNum(p.open_lanes_pct) ? `${Math.round(p.open_lanes_pct)}%` : '—';
          const blkPct = isFiniteNum(p.blocked_pct) ? `${Math.round(p.blocked_pct)}%` : '—';
          const prog = isFiniteNum(p.best_progression_m) ? `${p.best_progression_m.toFixed(1)}m` : '—';
          const best = isFiniteNum(p.best_option_score) ? String(Math.round(p.best_option_score)) : '—';
          const row = [opts, openPct, blkPct, prog, best];
          if (possTeam === 0) t0Vals = row;
          else t1Vals = row;
        }
      } else if (app.mode === 'PRESSING') {
        const pr = insight.pressing;
        const dl = insight.defensive_lines;
        const t0DefLine = dl && isFiniteNum(dl.team0_def_line_height_m) ? `${dl.team0_def_line_height_m.toFixed(1)}m` : '—';
        const t1DefLine = dl && isFiniteNum(dl.team1_def_line_height_m) ? `${dl.team1_def_line_height_m.toFixed(1)}m` : '—';
        t0Vals[4] = t0DefLine;
        t1Vals[4] = t1DefLine;

        if (pr && (possTeam === 0 || possTeam === 1)) {
          const pressingTeam = 1 - possTeam;
          const prPct = isFiniteNum(pr.pressing_pct) ? `${Math.round(pr.pressing_pct)}%` : '—';
          const avgPr = isFiniteNum(pr.avg_pressers) ? pr.avg_pressers.toFixed(2) : '—';
          const prFrames = isFiniteNum(pr.press_frames) ? String(pr.press_frames) : '—';
          const underPct = isFiniteNum(pr.under_pressure_pct) ? `${Math.round(pr.under_pressure_pct)}%` : '—';
          if (pressingTeam === 0) {
            t0Vals[0] = prPct;
            t0Vals[1] = avgPr;
            t0Vals[2] = prFrames;
            t0Vals[3] = underPct;
          } else {
            t1Vals[0] = prPct;
            t1Vals[1] = avgPr;
            t1Vals[2] = prFrames;
            t1Vals[3] = underPct;
          }
        }
      }
    }

    for (let i = 0; i < 5; i++) {
      setKpiCell(dom.kpiT0[i], t0Vals[i]);
      setKpiCell(dom.kpiT1[i], t1Vals[i]);
    }
  }

  function updateContextCards(insight) {
    // 1. IN POSSESSION
    const possTeam = insight ? insight.in_possession_team : null;
    const carrier = insight ? insight.carrier : null;

    dom.possDot.classList.remove('is-barca', 'is-real', 'is-neutral');
    dom.possTeam.classList.remove('is-barca', 'is-real');

    if (possTeam === 0) {
      dom.possDot.classList.add('is-barca');
      dom.possTeam.classList.add('is-barca');
      dom.possTeam.textContent = app.team0Name;
    } else if (possTeam === 1) {
      dom.possDot.classList.add('is-real');
      dom.possTeam.classList.add('is-real');
      dom.possTeam.textContent = app.team1Name;
    } else {
      dom.possDot.classList.add('is-neutral');
      dom.possTeam.textContent = 'Contested';
    }

    if (carrier) {
      const label = safeCarrierLabel(carrier);
      dom.possSub.textContent = `${label} on the ball`;
    } else {
      dom.possSub.textContent = 'no confirmed carrier';
    }

    // 2. PHASE
    const phaseText = (insight && insight.phase) ? insight.phase : 'Transition';
    dom.phaseTitle.textContent = phaseText;
    const pressCount = insight && insight.pressing && isFiniteNum(insight.pressing.pressers_count)
      ? insight.pressing.pressers_count
      : 0;
    dom.phaseSub.textContent = pressCount > 0 ? `${pressCount} pressing hard` : 'no high pressure';

    // 3 & 4. Team 0 & Team 1 Shape Cards
    const s0 = insight && insight.spaces ? insight.spaces.team0 : null;
    const s1 = insight && insight.spaces ? insight.spaces.team1 : null;

    dom.t0Width.textContent = s0 && isFiniteNum(s0.width_m) ? `${s0.width_m.toFixed(1)}m` : '—';
    dom.t0Length.textContent = s0 && isFiniteNum(s0.length_m) ? `${s0.length_m.toFixed(1)}m` : '—';
    dom.t0Lines.textContent = s0 && s0.lines ? String(s0.lines) : '—';

    dom.t1Width.textContent = s1 && isFiniteNum(s1.width_m) ? `${s1.width_m.toFixed(1)}m` : '—';
    dom.t1Length.textContent = s1 && isFiniteNum(s1.length_m) ? `${s1.length_m.toFixed(1)}m` : '—';
    dom.t1Lines.textContent = s1 && s1.lines ? String(s1.lines) : '—';
  }

  function updatePlaybackChrome(frameIdx) {
    const totalSec = Math.max(0, app.nFrames - 1) / Math.max(1, app.fps);
    const curSec = (!app.isScrubbing && dom.video && Number.isFinite(dom.video.currentTime))
      ? dom.video.currentTime
      : frameIdx / Math.max(1, app.fps);

    dom.videoClock.textContent = `${formatMMSS(curSec)} / ${formatMMSS(totalSec)}`;
    dom.frameCounter.textContent = `FRAME ${formatFrameNum(frameIdx)} / ${formatFrameNum(Math.max(0, app.nFrames - 1))}`;
    if (!app.isScrubbing) {
      dom.scrubber.value = String(clamp(frameIdx, 0, Math.max(0, app.nFrames - 1)));
    }
  }

  // ==================== BROADCAST VIDEO OVERLAY CANVAS ====================
  function drawHullUV(ctx, hullUv, strokeColor, fillColor, vRect) {
    if (!Array.isArray(hullUv) || hullUv.length < 3) return;
    const pts = [];
    for (let i = 0; i < hullUv.length; i++) {
      const pt = hullUv[i];
      if (!Array.isArray(pt) || pt.length < 2) continue;
      if (!isFiniteNum(pt[0]) || !isFiniteNum(pt[1])) continue;
      pts.push(uvToCanvas(pt[0], pt[1], vRect));
    }
    if (pts.length < 3) return;

    ctx.save();
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) {
      ctx.lineTo(pts[i][0], pts[i][1]);
    }
    ctx.closePath();
    if (fillColor) {
      ctx.fillStyle = fillColor;
      ctx.fill();
    }
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.stroke();
    ctx.restore();
  }

  function drawFootEllipse(ctx, u, v, bboxH, color, vRect, isHighlighted = false) {
    if (!isUVInVideo(u, v, vRect, 12)) return;
    const [cx, cy] = uvToCanvas(u, v, vRect);
    const scaleH = isFiniteNum(bboxH) ? bboxH * (vRect.rh / vRect.vh) : clamp(vRect.rh * 0.045, 16, 44);
    const rx = clamp(scaleH * 0.28, 7, 22);
    const ry = rx * 0.38;

    ctx.save();
    ctx.beginPath();
    ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
    ctx.fillStyle = isHighlighted ? 'rgba(16, 185, 129, 0.22)' : 'rgba(6, 9, 15, 0.28)';
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = isHighlighted ? 2.6 : 1.9;
    ctx.stroke();
    ctx.restore();
  }

  function drawStackedKeyReceiverPills(ctx, cx, cy, score) {
    ctx.save();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';

    const pill1Text = 'KEY RECEIVER';
    const pill2Text = `VALUE ${Math.round(isFiniteNum(score) ? score : 0)}/100`;

    ctx.font = '700 10px "Plus Jakarta Sans", sans-serif';
    const w1 = ctx.measureText(pill1Text).width + 14;
    const h1 = 18;

    ctx.font = '700 10px "JetBrains Mono", monospace';
    const w2 = ctx.measureText(pill2Text).width + 14;
    const h2 = 18;

    const gap = 3;
    const y2 = cy - 28;
    const y1 = y2 - h1 - gap;

    // Top pill: KEY RECEIVER
    roundRectPath(ctx, cx - w1 * 0.5, y1, w1, h1, 4);
    ctx.fillStyle = 'rgba(6, 9, 15, 0.90)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(16, 185, 129, 0.85)';
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.font = '700 10px "Plus Jakarta Sans", sans-serif';
    ctx.fillStyle = '#34D399';
    ctx.fillText(pill1Text, cx, y1 + h1 * 0.5 + 0.5);

    // Bottom pill: VALUE XX/100
    roundRectPath(ctx, cx - w2 * 0.5, y2, w2, h2, 4);
    ctx.fillStyle = 'rgba(6, 9, 15, 0.90)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.45)';
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.font = '700 10px "JetBrains Mono", monospace';
    ctx.fillStyle = '#F8FAFC';
    ctx.fillText(pill2Text, cx, y2 + h2 * 0.5 + 0.5);

    ctx.restore();
  }

  function drawPassingVideoLayer(ctx, insight, vRect) {
    const passing = insight && insight.passing;
    const carrier = insight && insight.carrier;
    if (!carrier || !passing || passing.carrier_status !== 'confirmed') {
      resolveStableKeyReceiver(insight);
      return;
    }

    const lanes = Array.isArray(passing.lanes) ? passing.lanes : [];
    const kr = resolveStableKeyReceiver(insight);
    const krJersey = kr ? kr.jersey : null;

    // Carrier white highlight ring
    if (isFiniteNum(carrier.u) && isFiniteNum(carrier.v)) {
      drawFootEllipse(ctx, carrier.u, carrier.v, null, '#F8FAFC', vRect, false);
    }

    // Secondary open & blocked lanes
    for (let i = 0; i < lanes.length; i++) {
      const ln = lanes[i];
      if (!ln.from_uv || !ln.to_uv) continue;
      if (krJersey !== null && ln.target_jersey === krJersey && ln.status === 'open') continue;
      if (!isUVInVideo(ln.from_uv[0], ln.from_uv[1], vRect, 30) || !isUVInVideo(ln.to_uv[0], ln.to_uv[1], vRect, 30)) {
        continue;
      }

      const [x1, y1] = uvToCanvas(ln.from_uv[0], ln.from_uv[1], vRect);
      const [x2, y2] = uvToCanvas(ln.to_uv[0], ln.to_uv[1], vRect);

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      if (ln.status === 'blocked') {
        ctx.strokeStyle = 'rgba(239, 68, 68, 0.65)';
        ctx.lineWidth = 1.6;
        ctx.setLineDash([6, 5]);
      } else {
        ctx.strokeStyle = 'rgba(16, 185, 129, 0.45)';
        ctx.lineWidth = 1.5;
        ctx.setLineDash([5, 4]);
      }
      ctx.stroke();
      ctx.restore();
    }

    // Key Receiver bright green/white dashed arrow + emerald foot ring + stacked dark pills
    if (kr && isFiniteNum(carrier.u) && isFiniteNum(carrier.v) && isFiniteNum(kr.u) && isFiniteNum(kr.v)) {
      if (isUVInVideo(carrier.u, carrier.v, vRect, 30) && isUVInVideo(kr.u, kr.v, vRect, 30)) {
        const [x1, y1] = uvToCanvas(carrier.u, carrier.v, vRect);
        const [x2, y2] = uvToCanvas(kr.u, kr.v, vRect);

        // Soft emerald glow under dashed vector
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.strokeStyle = 'rgba(16, 185, 129, 0.35)';
        ctx.lineWidth = 5;
        ctx.stroke();

        // Crisp bright green/white dashed passing arrow
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.strokeStyle = '#6EE7B7';
        ctx.lineWidth = 2.4;
        ctx.setLineDash([8, 5]);
        ctx.stroke();
        ctx.restore();

        drawArrowHead(ctx, x1, y1, x2, y2, 10, '#A7F3D0');
        drawFootEllipse(ctx, kr.u, kr.v, null, COLOR_EMERALD, vRect, true);
        drawStackedKeyReceiverPills(ctx, x2, y2, kr.value_score);
      }
    }
  }

  function computeTeamYBounds(players, teamId) {
    let minY = Infinity;
    let maxY = -Infinity;
    if (Array.isArray(players)) {
      for (let i = 0; i < players.length; i++) {
        const p = players[i];
        if (p.team === teamId && isOutfieldPlayer(p) && isFiniteNum(p.y)) {
          if (p.y < minY) minY = p.y;
          if (p.y > maxY) maxY = p.y;
        }
      }
    }
    if (!Number.isFinite(minY) || !Number.isFinite(maxY)) {
      return [8.0, PITCH_H - 8.0];
    }
    return [clamp(minY - 5.0, 0.0, PITCH_H), clamp(maxY + 5.0, 0.0, PITCH_H)];
  }

  function drawProjectedDefLine(ctx, Hinv, lineX, yLo, yHi, color, vRect) {
    if (!Hinv || !isFiniteNum(lineX)) return;
    const samples = 10;
    const pts = [];
    for (let i = 0; i <= samples; i++) {
      const y = yLo + (yHi - yLo) * (i / samples);
      const uv = projectMatrix3x3(Hinv, lineX, y);
      if (!uv) continue;
      if (!isUVInVideo(uv[0], uv[1], vRect, 40)) continue;
      pts.push(uvToCanvas(uv[0], uv[1], vRect));
    }
    if (pts.length < 2) return;

    ctx.save();
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) {
      ctx.lineTo(pts[i][0], pts[i][1]);
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.0;
    ctx.setLineDash([7, 5]);
    ctx.stroke();
    ctx.restore();
  }

  function drawPressingVideoLayer(ctx, fObj, insight, Hinv, vRect) {
    // 1. Projected last defensive lines ONLY when H_inv or validated normalized DLT (< 8px median error) exists
    const dl = insight && insight.defensive_lines;
    if (dl && Hinv) {
      const [y0Lo, y0Hi] = computeTeamYBounds(fObj.players, 0);
      const [y1Lo, y1Hi] = computeTeamYBounds(fObj.players, 1);
      drawProjectedDefLine(ctx, Hinv, dl.team0_def_line_x_m, y0Lo, y0Hi, hexToRgba(app.team0Color, 0.88), vRect);
      drawProjectedDefLine(ctx, Hinv, dl.team1_def_line_x_m, y1Lo, y1Hi, hexToRgba(app.team1Color, 0.88), vRect);
    }

    // 2. Pressing arrows
    const pr = insight && insight.pressing;
    const arrows = pr && Array.isArray(pr.pressing_arrows) ? pr.pressing_arrows : [];
    for (let i = 0; i < arrows.length; i++) {
      const arr = arrows[i];
      if (!arr.from_uv || !arr.to_uv) continue;
      if (!isUVInVideo(arr.from_uv[0], arr.from_uv[1], vRect, 20) || !isUVInVideo(arr.to_uv[0], arr.to_uv[1], vRect, 20)) {
        continue;
      }
      const [x1, y1] = uvToCanvas(arr.from_uv[0], arr.from_uv[1], vRect);
      const [x2, y2] = uvToCanvas(arr.to_uv[0], arr.to_uv[1], vRect);
      const col = arr.team === 0 ? app.team0Color : app.team1Color;

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.strokeStyle = arr.is_active_presser ? col : 'rgba(248, 113, 113, 0.55)';
      ctx.lineWidth = arr.is_active_presser ? 2.4 : 1.6;
      ctx.stroke();
      ctx.restore();

      drawArrowHead(ctx, x1, y1, x2, y2, 8, col);

      if (i === 0 && isFiniteNum(arr.dist_m)) {
        const mx = (x1 + x2) * 0.5;
        const my = (y1 + y2) * 0.5 - 12;
        const tag = `PRESS ${arr.dist_m.toFixed(1)}m`;
        ctx.save();
        ctx.font = '700 9.5px "JetBrains Mono", monospace';
        const tw = ctx.measureText(tag).width + 12;
        roundRectPath(ctx, mx - tw * 0.5, my - 9, tw, 17, 4);
        ctx.fillStyle = 'rgba(6, 9, 15, 0.88)';
        ctx.fill();
        ctx.strokeStyle = 'rgba(239, 68, 68, 0.75)';
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = '#F8FAFC';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(tag, mx, my);
        ctx.restore();
      }
    }
  }

  function drawVideoOverlay(fObj, dtMs) {
    const { cssW, cssH, dpr } = syncCanvasSize(dom.overlay);
    overlayCtx.save();
    overlayCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    overlayCtx.clearRect(0, 0, cssW, cssH);

    if (!fObj) {
      overlayCtx.restore();
      return;
    }

    const vRect = getVideoRect(cssW, cssH);
    if (!vRect) {
      overlayCtx.restore();
      return;
    }

    // Smooth ~150ms fade to 0 during replay cuts
    const isReplay = Boolean(
      (fObj.clock && fObj.clock.is_replay_cut) ||
      (fObj.insight && fObj.insight.is_replay_cut)
    );
    const targetAlpha = isReplay ? 0.0 : 1.0;
    const step = clamp(dtMs / REPLAY_FADE_MS, 0.05, 1.0);
    app.overlayAlpha += (targetAlpha - app.overlayAlpha) * step;
    if (Math.abs(app.overlayAlpha - targetAlpha) < 0.01) {
      app.overlayAlpha = targetAlpha;
    }
    if (app.overlayAlpha <= 0.01) {
      overlayCtx.restore();
      return;
    }

    overlayCtx.globalAlpha = app.overlayAlpha;
    // Clip strictly to the active video rect (no bleeding into letterbox bars)
    overlayCtx.beginPath();
    overlayCtx.rect(vRect.rx, vRect.ry, vRect.rw, vRect.rh);
    overlayCtx.clip();

    const insight = fObj.insight || null;
    const Hinv = resolvePitchToVideoMatrix(fObj);

    // 1. Crisp 2px Convex Hull outlines from hull_uv
    if (insight && insight.spaces) {
      if (insight.spaces.team0 && insight.spaces.team0.hull_uv) {
        drawHullUV(overlayCtx, insight.spaces.team0.hull_uv, hexToRgba(app.team0Color, 0.85), null, vRect);
      }
      if (insight.spaces.team1 && insight.spaces.team1.hull_uv) {
        drawHullUV(overlayCtx, insight.spaces.team1.hull_uv, hexToRgba(app.team1Color, 0.85), null, vRect);
      }
    }

    // 2. Clean perspective-scaled foot ellipses (NO cluttered floating name tags on every player)
    if (Array.isArray(fObj.players)) {
      for (let i = 0; i < fObj.players.length; i++) {
        const p = fObj.players[i];
        if (p.team !== 0 && p.team !== 1) continue;
        if (!isFiniteNum(p.u) || !isFiniteNum(p.v)) continue;
        const bboxH = Array.isArray(p.bbox) && isFiniteNum(p.bbox[3]) ? p.bbox[3] : null;
        drawFootEllipse(overlayCtx, p.u, p.v, bboxH, p.team === 0 ? app.team0Color : app.team1Color, vRect, false);
      }
    }

    // 3. Mode-specific tactical layer
    if (app.mode === 'PASSING' && insight) {
      drawPassingVideoLayer(overlayCtx, insight, vRect);
    } else if (app.mode === 'PRESSING' && insight) {
      drawPressingVideoLayer(overlayCtx, fObj, insight, Hinv, vRect);
    }

    // 4. High-contrast neon-yellow active ball ring when fObj.ball projects safely inside video rect
    if (Array.isArray(fObj.ball) && fObj.ball.length >= 2 && isFiniteNum(fObj.ball[0]) && isFiniteNum(fObj.ball[1])) {
      let ballUV = null;
      if (Hinv) {
        ballUV = projectMatrix3x3(Hinv, fObj.ball[0], fObj.ball[1]);
      }
      if (ballUV && isUVInVideo(ballUV[0], ballUV[1], vRect, 0)) {
        const [bx, by] = uvToCanvas(ballUV[0], ballUV[1], vRect);
        overlayCtx.save();
        overlayCtx.beginPath();
        overlayCtx.arc(bx, by, 7.5, 0, Math.PI * 2);
        overlayCtx.fillStyle = 'rgba(250, 204, 21, 0.22)';
        overlayCtx.fill();
        overlayCtx.beginPath();
        overlayCtx.arc(bx, by, 4.8, 0, Math.PI * 2);
        overlayCtx.fillStyle = COLOR_BALL;
        overlayCtx.fill();
        overlayCtx.strokeStyle = COLOR_BALL_STROKE;
        overlayCtx.lineWidth = 1.8;
        overlayCtx.stroke();
        overlayCtx.restore();
      }
    }

    overlayCtx.restore();
  }

  // ==================== CLEAN 2D TACTICAL MAP (105x68m) ====================
  function drawPitchMarkings(ctx, ox, oy, pw, ph) {
    const sx = pw / PITCH_W;
    const sy = ph / PITCH_H;
    const px = (x) => ox + x * sx;
    const py = (y) => oy + y * sy;

    ctx.save();
    ctx.fillStyle = COLOR_PITCH_BG;
    ctx.fillRect(ox, oy, pw, ph);

    ctx.strokeStyle = COLOR_PITCH_LINE;
    ctx.lineWidth = 1;

    // Outer boundary & halfway line
    ctx.strokeRect(ox, oy, pw, ph);
    ctx.beginPath();
    ctx.moveTo(px(PITCH_W * 0.5), oy);
    ctx.lineTo(px(PITCH_W * 0.5), oy + ph);
    ctx.stroke();

    // Center circle & spot
    ctx.beginPath();
    ctx.ellipse(px(PITCH_W * 0.5), py(PITCH_H * 0.5), 9.15 * sx, 9.15 * sy, 0, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(px(PITCH_W * 0.5), py(PITCH_H * 0.5), 1.6, 0, Math.PI * 2);
    ctx.fillStyle = COLOR_PITCH_LINE;
    ctx.fill();

    // Left & Right penalty areas (16.5m x 40.32m)
    const penW = 16.5 * sx;
    const penH = 40.32 * sy;
    const penY = py((PITCH_H - 40.32) * 0.5);
    ctx.strokeRect(ox, penY, penW, penH);
    ctx.strokeRect(ox + pw - penW, penY, penW, penH);

    // Left & Right 6-yard boxes (5.5m x 18.32m)
    const goalBoxW = 5.5 * sx;
    const goalBoxH = 18.32 * sy;
    const goalBoxY = py((PITCH_H - 18.32) * 0.5);
    ctx.strokeRect(ox, goalBoxY, goalBoxW, goalBoxH);
    ctx.strokeRect(ox + pw - goalBoxW, goalBoxY, goalBoxW, goalBoxH);

    // Penalty spots
    ctx.beginPath();
    ctx.arc(px(11.0), py(PITCH_H * 0.5), 1.3, 0, Math.PI * 2);
    ctx.arc(px(PITCH_W - 11.0), py(PITCH_H * 0.5), 1.3, 0, Math.PI * 2);
    ctx.fill();

    // Penalty arcs
    const arcAng = Math.acos(5.5 / 9.15);
    ctx.beginPath();
    ctx.ellipse(px(11.0), py(PITCH_H * 0.5), 9.15 * sx, 9.15 * sy, 0, -arcAng, arcAng);
    ctx.stroke();
    ctx.beginPath();
    ctx.ellipse(px(PITCH_W - 11.0), py(PITCH_H * 0.5), 9.15 * sx, 9.15 * sy, 0, Math.PI - arcAng, Math.PI + arcAng);
    ctx.stroke();

    ctx.restore();
  }

  function hasDetectedTeam1Goalkeeper(players) {
    if (!Array.isArray(players)) return false;
    for (let i = 0; i < players.length; i++) {
      const p = players[i];
      if (p && p.team === 1 && (p.is_gk === 1 || p.is_gk === true)) return true;
    }
    return false;
  }

  function drawEstimatedTeam1Goalkeeper(fObj, toX, toY) {
    if (!fObj) return;
    if (fObj.clock && fObj.clock.is_replay_cut) return;
    if (hasDetectedTeam1Goalkeeper(fObj.players)) return;

    const ball = fObj.ball;
    const ballY = Array.isArray(ball) && ball.length >= 2 && isFiniteNum(ball[1]) ? ball[1] : null;
    const gkX = 98.5;
    const gkY = ballY === null ? 34 : clamp(34 + (ballY - 34) * 0.15, 28, 40);
    const cx = toX(gkX);
    const cy = toY(gkY);

    mapCtx.save();
    mapCtx.globalAlpha = 0.45;
    mapCtx.beginPath();
    mapCtx.arc(cx, cy, 4, 0, Math.PI * 2);
    mapCtx.fillStyle = hexToRgba(app.team1Color, 0.25);
    mapCtx.fill();
    mapCtx.strokeStyle = '#93C5FD';
    mapCtx.lineWidth = 1.2;
    mapCtx.setLineDash([2, 2]);
    mapCtx.stroke();
    mapCtx.setLineDash([]);
    mapCtx.font = '600 7px "JetBrains Mono", monospace';
    mapCtx.fillStyle = '#BFDBFE';
    mapCtx.textAlign = 'right';
    mapCtx.textBaseline = 'middle';
    mapCtx.fillText('GK (est)', cx - 7, cy);
    mapCtx.restore();
  }

  function draw2DTacticalMap(fObj) {
    const { cssW, cssH, dpr } = syncCanvasSize(dom.mapCanvas);
    mapCtx.save();
    mapCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    mapCtx.fillStyle = COLOR_PITCH_BG;
    mapCtx.fillRect(0, 0, cssW, cssH);

    const pad = 8;
    const pw = Math.max(10, cssW - pad * 2);
    const ph = Math.max(10, cssH - pad * 2);
    const sx = pw / PITCH_W;
    const sy = ph / PITCH_H;
    const toX = (x) => pad + clamp(x, 0, PITCH_W) * sx;
    const toY = (y) => pad + clamp(y, 0, PITCH_H) * sy;

    drawPitchMarkings(mapCtx, pad, pad, pw, ph);

    if (!fObj) {
      mapCtx.restore();
      return;
    }

    const insight = fObj.insight || null;

    // 1. Thin Convex Hull outlines with subtle 8% fill
    if (insight && insight.spaces) {
      const drawHullXY = (hull, strokeCol, fillCol) => {
        if (!Array.isArray(hull) || hull.length < 3) return;
        mapCtx.save();
        mapCtx.beginPath();
        mapCtx.moveTo(toX(hull[0][0]), toY(hull[0][1]));
        for (let i = 1; i < hull.length; i++) {
          mapCtx.lineTo(toX(hull[i][0]), toY(hull[i][1]));
        }
        mapCtx.closePath();
        mapCtx.fillStyle = fillCol;
        mapCtx.fill();
        mapCtx.strokeStyle = strokeCol;
        mapCtx.lineWidth = 1.4;
        mapCtx.stroke();
        mapCtx.restore();
      };
      if (insight.spaces.team0 && insight.spaces.team0.hull_xy) {
        drawHullXY(insight.spaces.team0.hull_xy, hexToRgba(app.team0Color, 0.85), hexToRgba(app.team0Color, 0.09));
      }
      if (insight.spaces.team1 && insight.spaces.team1.hull_xy) {
        drawHullXY(insight.spaces.team1.hull_xy, hexToRgba(app.team1Color, 0.85), hexToRgba(app.team1Color, 0.09));
      }
    }

    // 2. Mode-specific tactical geometry on 2D map (STRICTLY NO player names or jersey numbers)
    if (app.mode === 'PASSING' && insight && insight.carrier && insight.passing && insight.passing.carrier_status === 'confirmed') {
      const lanes = Array.isArray(insight.passing.lanes) ? insight.passing.lanes : [];
      const kr = insight.passing.key_receiver || null;
      const krJersey = kr ? kr.jersey : null;

      for (let i = 0; i < lanes.length; i++) {
        const ln = lanes[i];
        if (!Array.isArray(ln.from_xy) || !Array.isArray(ln.to_xy)) continue;
        if (krJersey !== null && ln.target_jersey === krJersey && ln.status === 'open') continue;
        mapCtx.save();
        mapCtx.beginPath();
        mapCtx.moveTo(toX(ln.from_xy[0]), toY(ln.from_xy[1]));
        mapCtx.lineTo(toX(ln.to_xy[0]), toY(ln.to_xy[1]));
        mapCtx.strokeStyle = ln.status === 'blocked' ? 'rgba(239, 68, 68, 0.55)' : 'rgba(16, 185, 129, 0.38)';
        mapCtx.lineWidth = 1.1;
        mapCtx.setLineDash([3, 3]);
        mapCtx.stroke();
        mapCtx.restore();
      }

      if (kr && isFiniteNum(insight.carrier.x) && isFiniteNum(insight.carrier.y) && isFiniteNum(kr.x) && isFiniteNum(kr.y)) {
        const x1 = toX(insight.carrier.x);
        const y1 = toY(insight.carrier.y);
        const x2 = toX(kr.x);
        const y2 = toY(kr.y);
        mapCtx.save();
        mapCtx.beginPath();
        mapCtx.moveTo(x1, y1);
        mapCtx.lineTo(x2, y2);
        mapCtx.strokeStyle = '#34D399';
        mapCtx.lineWidth = 1.9;
        mapCtx.stroke();
        mapCtx.restore();
        drawArrowHead(mapCtx, x1, y1, x2, y2, 6, '#34D399');
      }
    } else if (app.mode === 'PRESSING' && insight) {
      const dl = insight.defensive_lines;
      if (dl) {
        const drawDefSeg = (seg, color) => {
          if (!Array.isArray(seg) || seg.length < 2) return;
          mapCtx.save();
          mapCtx.beginPath();
          mapCtx.moveTo(toX(seg[0][0]), toY(seg[0][1]));
          mapCtx.lineTo(toX(seg[1][0]), toY(seg[1][1]));
          mapCtx.strokeStyle = color;
          mapCtx.lineWidth = 1.5;
          mapCtx.setLineDash([4, 3]);
          mapCtx.stroke();
          mapCtx.restore();
        };
        drawDefSeg(dl.team0_segment_xy, app.team0Color);
        drawDefSeg(dl.team1_segment_xy, app.team1Color);

        // Compact GAP XX.Xm pill
        if (isFiniteNum(dl.def_lines_gap_m) && isFiniteNum(dl.gap_mid_x_m)) {
          const gx = toX(dl.gap_mid_x_m);
          const gy = pad + 12;
          const label = `GAP ${dl.def_lines_gap_m.toFixed(1)}m`;
          mapCtx.save();
          mapCtx.font = '700 9px "JetBrains Mono", monospace';
          const tw = mapCtx.measureText(label).width + 10;
          const bx = clamp(gx - tw * 0.5, pad + 2, pad + pw - tw - 2);
          roundRectPath(mapCtx, bx, gy - 7, tw, 14, 3);
          mapCtx.fillStyle = 'rgba(6, 9, 15, 0.90)';
          mapCtx.fill();
          mapCtx.strokeStyle = '#334155';
          mapCtx.lineWidth = 1;
          mapCtx.stroke();
          mapCtx.fillStyle = '#E2E8F0';
          mapCtx.textAlign = 'center';
          mapCtx.textBaseline = 'middle';
          mapCtx.fillText(label, bx + tw * 0.5, gy);
          mapCtx.restore();
        }
      }

      // Pressing vectors on 2D map
      const arrows = insight.pressing && Array.isArray(insight.pressing.pressing_arrows)
        ? insight.pressing.pressing_arrows
        : [];
      for (let i = 0; i < arrows.length; i++) {
        const arr = arrows[i];
        if (!Array.isArray(arr.from_xy) || !Array.isArray(arr.to_xy)) continue;
        const x1 = toX(arr.from_xy[0]);
        const y1 = toY(arr.from_xy[1]);
        const x2 = toX(arr.to_xy[0]);
        const y2 = toY(arr.to_xy[1]);
        mapCtx.save();
        mapCtx.beginPath();
        mapCtx.moveTo(x1, y1);
        mapCtx.lineTo(x2, y2);
        mapCtx.strokeStyle = arr.team === 0 ? app.team0Color : app.team1Color;
        mapCtx.lineWidth = 1.4;
        mapCtx.stroke();
        mapCtx.restore();
      }
    }

    // 3. Clean 4px team dots (ZERO names, ZERO jersey numbers)
    if (Array.isArray(fObj.players)) {
      for (let i = 0; i < fObj.players.length; i++) {
        const p = fObj.players[i];
        if (p.team !== 0 && p.team !== 1) continue;
        if (!isFiniteNum(p.x) || !isFiniteNum(p.y)) continue;
        const cx = toX(p.x);
        const cy = toY(p.y);
        mapCtx.beginPath();
        mapCtx.arc(cx, cy, 4, 0, Math.PI * 2);
        mapCtx.fillStyle = p.team === 0 ? app.team0Color : app.team1Color;
        mapCtx.fill();
        mapCtx.strokeStyle = '#06090f';
        mapCtx.lineWidth = 1;
        mapCtx.stroke();
      }
    }


    // 3b. UI-only estimated off-screen PSG GK (never part of hulls, lines, GAP or metrics)
    drawEstimatedTeam1Goalkeeper(fObj, toX, toY);

    // 4. High-contrast neon-yellow ball dot (#FACC15)
    if (Array.isArray(fObj.ball) && fObj.ball.length >= 2 && isFiniteNum(fObj.ball[0]) && isFiniteNum(fObj.ball[1])) {
      const bx = toX(fObj.ball[0]);
      const by = toY(fObj.ball[1]);
      mapCtx.save();
      mapCtx.beginPath();
      mapCtx.arc(bx, by, 6.2, 0, Math.PI * 2);
      mapCtx.fillStyle = 'rgba(250, 204, 21, 0.25)';
      mapCtx.fill();
      mapCtx.beginPath();
      mapCtx.arc(bx, by, 3.6, 0, Math.PI * 2);
      mapCtx.fillStyle = COLOR_BALL;
      mapCtx.fill();
      mapCtx.strokeStyle = COLOR_BALL_STROKE;
      mapCtx.lineWidth = 1.2;
      mapCtx.stroke();
      mapCtx.restore();
    }

    mapCtx.restore();
  }

  // ==================== MAIN RENDER TICK ====================
  function renderFrameNow(frameIdx, forceHud = false) {
    const now = performance.now();
    const dtMs = clamp(now - app.lastRenderTs, 1, 100);
    app.lastRenderTs = now;

    const clamped = clamp(Math.round(frameIdx), 0, Math.max(0, app.nFrames - 1));
    app.currentFrameIdx = clamped;
    ensureChunksForFrame(clamped);

    const fObj = getCachedFrame(clamped);
    drawVideoOverlay(fObj, dtMs);
    draw2DTacticalMap(fObj);
    updatePlaybackChrome(clamped);

    const hudKey = `${clamped}:${app.mode}:${fObj ? 1 : 0}`;
    if (forceHud || hudKey !== app.lastHudKey) {
      app.lastHudKey = hudKey;
      const insight = fObj ? fObj.insight : null;
      updateHeaderKPIs(insight);
      updateContextCards(insight);
    }
  }

  function startSyncLoop() {
    const hasRVFC = typeof dom.video.requestVideoFrameCallback === 'function';

    if (hasRVFC) {
      const onVideoFrame = (_now, metadata) => {
        const mediaSec = isFiniteNum(metadata && metadata.mediaTime)
          ? metadata.mediaTime
          : (dom.video.currentTime || 0);
        const fi = Math.round(mediaSec * app.fps);
        renderFrameNow(fi, false);
        dom.video.requestVideoFrameCallback(onVideoFrame);
      };
      dom.video.requestVideoFrameCallback(onVideoFrame);
    }

    // Fallback + smooth overlay fade while paused/seeking
    const onRaf = () => {
      if (!hasRVFC || dom.video.paused) {
        const fi = app.isScrubbing
          ? app.currentFrameIdx
          : Math.round((dom.video.currentTime || 0) * app.fps);
        renderFrameNow(fi, false);
      }
      window.requestAnimationFrame(onRaf);
    };
    window.requestAnimationFrame(onRaf);
  }

  // ==================== INDIVIDUAL PLAYER KDE HEATMAP MODAL ====================
  function kdeColorRamp(normVal) {
    const t = clamp(normVal, 0, 1);
    if (t < 0.06) return [0, 0, 0, 0];
    let r = 0;
    let g = 0;
    let b = 0;
    if (t < 0.35) {
      const u = (t - 0.06) / 0.29;
      r = Math.round(20 + u * 39);
      g = Math.round(60 + u * 120);
      b = Math.round(180 + u * 66);
    } else if (t < 0.65) {
      const u = (t - 0.35) / 0.30;
      r = Math.round(59 + u * 186);
      g = Math.round(180 + u * 24);
      b = Math.round(246 - u * 225);
    } else {
      const u = (t - 0.65) / 0.35;
      r = Math.round(245 + u * 10);
      g = Math.round(204 - u * 144);
      b = Math.round(21 + u * 10);
    }
    const a = Math.round(clamp(Math.pow(t, 0.72) * 220, 0, 225));
    return [r, g, b, a];
  }

  function renderHeatmapCanvas(payload) {
    const { cssW, cssH, dpr } = syncCanvasSize(dom.hmCanvas);
    hmCtx.save();
    hmCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    hmCtx.fillStyle = COLOR_PITCH_BG;
    hmCtx.fillRect(0, 0, cssW, cssH);

    const pad = 16;
    const availW = Math.max(10, cssW - pad * 2);
    const availH = Math.max(10, cssH - pad * 2);
    const aspect = PITCH_W / PITCH_H;
    let pw = availW;
    let ph = pw / aspect;
    if (ph > availH) {
      ph = availH;
      pw = ph * aspect;
    }
    const ox = (cssW - pw) * 0.5;
    const oy = (cssH - ph) * 0.5;

    drawPitchMarkings(hmCtx, ox, oy, pw, ph);

    if (!payload || !payload.has_data || !Array.isArray(payload.heatmap) || payload.heatmap.length === 0) {
      hmCtx.restore();
      return;
    }

    const grid = payload.heatmap;
    const rows = grid.length;
    const cols = Array.isArray(grid[0]) ? grid[0].length : 0;
    if (rows > 0 && cols > 0) {
      let maxVal = 0;
      for (let r = 0; r < rows; r++) {
        const row = grid[r];
        for (let c = 0; c < cols; c++) {
          if (row[c] > maxVal) maxVal = row[c];
        }
      }
      if (maxVal > 0) {
        const off = document.createElement('canvas');
        off.width = cols;
        off.height = rows;
        const offCtx = off.getContext('2d');
        const img = offCtx.createImageData(cols, rows);
        const buf = img.data;
        let ptr = 0;
        for (let r = 0; r < rows; r++) {
          const row = grid[r];
          for (let c = 0; c < cols; c++) {
            const [cr, cg, cb, ca] = kdeColorRamp(row[c] / maxVal);
            buf[ptr++] = cr;
            buf[ptr++] = cg;
            buf[ptr++] = cb;
            buf[ptr++] = ca;
          }
        }
        offCtx.putImageData(img, 0, 0);
        hmCtx.save();
        hmCtx.imageSmoothingEnabled = true;
        hmCtx.drawImage(off, ox, oy, pw, ph);
        hmCtx.restore();
      }
    }

    // Re-stroke pitch lines subtly on top for spatial clarity
    hmCtx.save();
    hmCtx.globalAlpha = 0.42;
    hmCtx.strokeStyle = '#64748b';
    hmCtx.lineWidth = 1;
    hmCtx.strokeRect(ox, oy, pw, ph);
    hmCtx.restore();

    const toX = (x) => ox + (clamp(x, 0, PITCH_W) / PITCH_W) * pw;
    const toY = (y) => oy + (clamp(y, 0, PITCH_H) / PITCH_H) * ph;

    // Player convex hull
    if (Array.isArray(payload.hull) && payload.hull.length >= 3) {
      hmCtx.save();
      hmCtx.beginPath();
      hmCtx.moveTo(toX(payload.hull[0][0]), toY(payload.hull[0][1]));
      for (let i = 1; i < payload.hull.length; i++) {
        hmCtx.lineTo(toX(payload.hull[i][0]), toY(payload.hull[i][1]));
      }
      hmCtx.closePath();
      hmCtx.strokeStyle = 'rgba(248, 250, 252, 0.75)';
      hmCtx.lineWidth = 1.4;
      hmCtx.setLineDash([5, 4]);
      hmCtx.stroke();
      hmCtx.restore();
    }

    // Average position marker (dynamic team color)
    if (isFiniteNum(payload.avg_x) && isFiniteNum(payload.avg_y)) {
      const ax = toX(payload.avg_x);
      const ay = toY(payload.avg_y);
      const markerColor = payload.player && payload.player.team === 1 ? app.team1Color : app.team0Color;
      hmCtx.save();
      hmCtx.beginPath();
      hmCtx.arc(ax, ay, 7, 0, Math.PI * 2);
      hmCtx.fillStyle = markerColor;
      hmCtx.fill();
      hmCtx.strokeStyle = '#FFFFFF';
      hmCtx.lineWidth = 2;
      hmCtx.stroke();
      hmCtx.restore();
    }

    // Direction arrow indicator in L->R norm mode
    if (app.hmMode === 'norm') {
      hmCtx.save();
      hmCtx.font = '700 9.5px "JetBrains Mono", monospace';
      hmCtx.fillStyle = 'rgba(148, 163, 184, 0.7)';
      hmCtx.textAlign = 'right';
      hmCtx.fillText('ATTACKING DIRECTION →', ox + pw - 6, oy + ph - 6);
      hmCtx.restore();
    }

    hmCtx.restore();
  }

  function renderHeatmapStats(payload, rosterEntry) {
    const entry = rosterEntry || (payload && payload.player) || null;
    const isTeamEntry = Boolean(entry && entry.is_team);
    const numLabel = entry ? (isTeamEntry ? String(entry.team_code || entry.number || 'XI') : `#${entry.number}`) : String(app.hmKey);
    const name = entry ? entry.name : 'Outfield Player';
    const role = entry ? (entry.role || '') : '';
    const teamName = entry ? (entry.team_name || (entry.team === 1 ? app.team1Name : app.team0Name)) : app.team0Name;

    dom.hmJersey.textContent = numLabel;
    dom.hmPlayerName.textContent = name;
    dom.hmPlayerMeta.textContent = [teamName, role].filter(Boolean).join(' • ');

    const hasData = Boolean(payload && payload.has_data);
    dom.hmEmpty.hidden = hasData;

    if (!hasData) {
      dom.hmEmptyTitle.textContent = `${name} — No Active Data`;
      const periodLabel = app.hmPeriod === 'h1' ? '1st Half' : app.hmPeriod === 'h2' ? '2nd Half' : 'Full Match';
      dom.hmEmptySub.textContent = `No tracked pitch samples available for ${periodLabel}.`;
      dom.hmDist.textContent = '—';
      dom.hmTopSpeed.textContent = '—';
      dom.hmAvgSpeed.textContent = '—';
      dom.hmArea.textContent = '—';
      dom.hmAvgPos.textContent = '—';
      dom.hmSamples.textContent = '0';
      for (let i = 0; i < 5; i++) {
        dom.hmChBars[i].style.width = '0%';
        dom.hmChPcts[i].textContent = '0%';
      }
      renderHeatmapCanvas(null);
      return;
    }

    dom.hmDist.textContent = isFiniteNum(payload.tracked_dist_m)
      ? `${(payload.tracked_dist_m / 1000).toFixed(2)} km`
      : '—';
    dom.hmTopSpeed.textContent = isFiniteNum(payload.top_speed_kmh)
      ? `${payload.top_speed_kmh.toFixed(1)} km/h`
      : '—';
    dom.hmAvgSpeed.textContent = isFiniteNum(payload.avg_speed_kmh)
      ? `${payload.avg_speed_kmh.toFixed(1)} km/h`
      : '—';
    dom.hmArea.textContent = isFiniteNum(payload.area_m2)
      ? `${Math.round(payload.area_m2)} m²`
      : '—';
    dom.hmAvgPos.textContent = isFiniteNum(payload.avg_x) && isFiniteNum(payload.avg_y)
      ? `${payload.avg_x.toFixed(1)}, ${payload.avg_y.toFixed(1)}m`
      : '—';
    dom.hmSamples.textContent = isFiniteNum(payload.sample_frames)
      ? payload.sample_frames.toLocaleString()
      : '—';

    const ch = Array.isArray(payload.channels) ? payload.channels : [0, 0, 0, 0, 0];
    for (let i = 0; i < 5; i++) {
      const pct = clamp(isFiniteNum(ch[i]) ? ch[i] : 0, 0, 100);
      dom.hmChBars[i].style.width = `${pct.toFixed(1)}%`;
      dom.hmChPcts[i].textContent = `${Math.round(pct)}%`;
    }

    renderHeatmapCanvas(payload);
  }

  async function loadPlayerHeatmap() {
    if (!app.hmOpen) return;
    const key = String(app.hmKey || 'team_0');
    const period = app.hmPeriod;
    const mode = app.hmMode;
    const cacheKey = `${key}:${period}:${mode}`;
    const rosterEntry = app.roster.find((p) => String(p.key) === key) || null;

    if (app.hmCache.has(cacheKey)) {
      const cached = app.hmCache.get(cacheKey);
      app.hmLastPayload = cached;
      renderHeatmapStats(cached, rosterEntry);
      return;
    }

    if (app.hmAbort) {
      try {
        app.hmAbort.abort();
      } catch (_) {
        // ignore
      }
    }
    const ctrl = new AbortController();
    app.hmAbort = ctrl;

    try {
      const url = `/api/player-heatmap/${encodeURIComponent(key)}?period=${encodeURIComponent(period)}&mode=${encodeURIComponent(mode)}`;
      const res = await fetch(url, { signal: ctrl.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = await res.json();
      app.hmCache.set(cacheKey, payload);
      app.hmLastPayload = payload;
      renderHeatmapStats(payload, rosterEntry);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      app.hmLastPayload = null;
      renderHeatmapStats({ has_data: false }, rosterEntry);
    }
  }

  function renderHeatmapRoster() {
    dom.hmRoster.innerHTML = '';
    const filtered = app.roster.filter((p) => isOutfieldPlayer(p) && Number(p.team) === Number(app.hmTeamFilter));

    if (!filtered.some((p) => String(p.key) === String(app.hmKey)) && filtered.length > 0) {
      app.hmKey = String(filtered[0].key);
    }

    filtered.forEach((player) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tv-hm-roster-btn';
      if (Number(player.team) === 1) btn.classList.add('is-team1');
      btn.dataset.key = String(player.key);
      if (String(player.key) === String(app.hmKey)) {
        btn.classList.add('is-active');
      }

      const left = document.createElement('span');
      left.className = 'tv-hm-roster-left';

      const numEl = document.createElement('span');
      numEl.className = 'tv-hm-roster-num';
      numEl.textContent = player.is_team ? String(player.team_code || 'XI') : `#${player.number}`;

      const nameEl = document.createElement('span');
      nameEl.className = 'tv-hm-roster-name';
      nameEl.textContent = player.name;

      left.appendChild(numEl);
      left.appendChild(nameEl);

      const roleEl = document.createElement('span');
      roleEl.className = 'tv-hm-roster-role';
      roleEl.textContent = player.role || '';

      btn.appendChild(left);
      btn.appendChild(roleEl);

      btn.addEventListener('click', () => {
        app.hmKey = String(player.key);
        Array.from(dom.hmRoster.querySelectorAll('.tv-hm-roster-btn')).forEach((b) => {
          b.classList.toggle('is-active', b.dataset.key === app.hmKey);
        });
        loadPlayerHeatmap();
      });

      dom.hmRoster.appendChild(btn);
    });
  }

  function openHeatmapModal() {
    app.hmOpen = true;
    dom.hmModal.hidden = false;
    window.requestAnimationFrame(() => {
      loadPlayerHeatmap();
    });
  }

  function closeHeatmapModal() {
    app.hmOpen = false;
    dom.hmModal.hidden = true;
  }

  // ==================== CONTROLS & EVENT BINDINGS ====================
  function updatePlayPauseIcon() {
    const paused = dom.video.paused;
    dom.iconPlay.hidden = !paused;
    dom.iconPause.hidden = paused;
  }

  function setMode(nextMode) {
    if (!MODE_KPI_LABELS[nextMode]) return;
    app.mode = nextMode;
    dom.modeBtns.forEach((btn) => {
      btn.classList.toggle('is-active', btn.dataset.mode === nextMode);
    });
    dom.footerMode.textContent = `VisionPitch / ${nextMode}`;
    renderFrameNow(app.currentFrameIdx, true);
  }

  function bindEvents() {
    // Mode pills
    dom.modeBtns.forEach((btn) => {
      btn.addEventListener('click', () => setMode(btn.dataset.mode));
    });

    // Play / Pause
    dom.playBtn.addEventListener('click', () => {
      if (dom.video.paused) {
        dom.video.play().catch(() => {});
      } else {
        dom.video.pause();
      }
    });

    dom.video.addEventListener('play', updatePlayPauseIcon);
    dom.video.addEventListener('pause', updatePlayPauseIcon);
    dom.video.addEventListener('loadedmetadata', () => {
      if (dom.video.videoWidth > 0 && dom.video.videoHeight > 0) {
        app.stateVideoW = dom.video.videoWidth;
        app.stateVideoH = dom.video.videoHeight;
      }
      if (Number.isFinite(dom.video.duration) && dom.video.duration > 0) {
        const videoFrames = Math.ceil(dom.video.duration * app.fps);
        if (app.nFrames <= 1 && videoFrames > 1) {
          app.nFrames = videoFrames;
          dom.scrubber.max = String(Math.max(1, app.nFrames - 1));
        }
      }
      renderFrameNow(app.currentFrameIdx, true);
    });

    dom.video.addEventListener('seeked', () => {
      const fi = Math.round((dom.video.currentTime || 0) * app.fps);
      ensureChunksForFrame(fi);
      renderFrameNow(fi, true);
    });

    // Scrubber: flush and fetch immediately on seek
    dom.scrubber.addEventListener('pointerdown', () => {
      app.isScrubbing = true;
    });

    dom.scrubber.addEventListener('input', () => {
      app.isScrubbing = true;
      const targetFrame = Number(dom.scrubber.value) || 0;
      flushAndSeekToFrame(targetFrame);
    });

    dom.scrubber.addEventListener('change', () => {
      app.isScrubbing = false;
      const targetFrame = Number(dom.scrubber.value) || 0;
      flushAndSeekToFrame(targetFrame);
    });

    window.addEventListener('pointerup', () => {
      if (app.isScrubbing) app.isScrubbing = false;
    });

    // Playback speed toggle (0.5x | 1.0x)
    dom.speedBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const rate = Number(btn.dataset.speed) || 1.0;
        dom.video.playbackRate = rate;
        dom.speedBtns.forEach((b) => b.classList.toggle('is-active', b === btn));
      });
    });

    // Heatmap modal events
    dom.hmOpenBtn.addEventListener('click', openHeatmapModal);
    dom.hmCloseBtn.addEventListener('click', closeHeatmapModal);
    dom.hmModal.addEventListener('click', (ev) => {
      if (ev.target === dom.hmModal) closeHeatmapModal();
    });

    dom.hmTeamTabs.forEach((btn) => {
      btn.addEventListener('click', () => {
        app.hmTeamFilter = Number(btn.dataset.team) === 1 ? 1 : 0;
        dom.hmTeamTabs.forEach((b) => b.classList.toggle('is-active', Number(b.dataset.team) === app.hmTeamFilter));
        renderHeatmapRoster();
        loadPlayerHeatmap();
      });
    });

    dom.hmPeriodBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        app.hmPeriod = btn.dataset.period || 'full';
        dom.hmPeriodBtns.forEach((b) => b.classList.toggle('is-active', b === btn));
        loadPlayerHeatmap();
      });
    });

    dom.hmModeBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        app.hmMode = btn.dataset.hmode || 'norm';
        dom.hmModeBtns.forEach((b) => b.classList.toggle('is-active', b === btn));
        loadPlayerHeatmap();
      });
    });

    // Keyboard shortcuts
    window.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && app.hmOpen) {
        closeHeatmapModal();
        return;
      }
      if (app.hmOpen) return;
      if (ev.code === 'Space') {
        ev.preventDefault();
        if (dom.video.paused) dom.video.play().catch(() => {});
        else dom.video.pause();
      } else if (ev.key === 'ArrowRight') {
        ev.preventDefault();
        dom.video.pause();
        const step = ev.shiftKey ? Math.max(1, Math.round(app.fps)) : 1;
        flushAndSeekToFrame(app.currentFrameIdx + step);
      } else if (ev.key === 'ArrowLeft') {
        ev.preventDefault();
        dom.video.pause();
        const step = ev.shiftKey ? Math.max(1, Math.round(app.fps)) : 1;
        flushAndSeekToFrame(app.currentFrameIdx - step);
      } else if (ev.key === '1') {
        setMode('PASSING');
      } else if (ev.key === '2') {
        setMode('PRESSING');
      }
    });

    window.addEventListener('resize', () => {
      renderFrameNow(app.currentFrameIdx, false);
      if (app.hmOpen) {
        renderHeatmapCanvas(app.hmLastPayload);
      }
    });
  }

  function applyTeamBranding(teamsObj) {
    if (!teamsObj || typeof teamsObj !== 'object') return;
    const t0 = teamsObj.team0 || teamsObj.mu || null;
    const t1 = teamsObj.team1 || teamsObj.opp || null;
    if (t0) {
      if (t0.name) app.team0Name = String(t0.name);
      if (t0.short) app.team0Code = String(t0.short);
      if (t0.color) app.team0Color = String(t0.color);
    }
    if (t1) {
      if (t1.name) app.team1Name = String(t1.name);
      if (t1.short) app.team1Code = String(t1.short);
      if (t1.color) app.team1Color = String(t1.color);
    }
    document.documentElement.style.setProperty('--team0', app.team0Color);
    document.documentElement.style.setProperty('--team1', app.team1Color);
    document.documentElement.style.setProperty('--barca', app.team0Color);
    document.documentElement.style.setProperty('--real', app.team1Color);

    if (dom.matchT0Name) dom.matchT0Name.textContent = app.team0Name;
    if (dom.matchT1Name) dom.matchT1Name.textContent = app.team1Name;
    if (dom.cardT0Name) dom.cardT0Name.textContent = app.team0Name;
    if (dom.cardT1Name) dom.cardT1Name.textContent = app.team1Name;
    if (dom.hmTabT0) dom.hmTabT0.textContent = app.team0Name;
    if (dom.hmTabT1) dom.hmTabT1.textContent = app.team1Name;
  }

  // ==================== BOOTSTRAP ====================
  async function init() {
    document.title = 'VisionPitch';
    bindEvents();

    // Load /api/state and active outfield-only /api/heatmap-roster in parallel
    const [stateRes, rosterRes] = await Promise.allSettled([
      fetch('/api/state').then((r) => (r.ok ? r.json() : null)),
      fetch('/api/heatmap-roster').then((r) => (r.ok ? r.json() : null)),
    ]);

    const state = stateRes.status === 'fulfilled' ? stateRes.value : null;
    const rosterData = rosterRes.status === 'fulfilled' ? rosterRes.value : null;

    if (state) {
      applyTeamBranding(state.teams || (state.tactivision && state.tactivision.teams) || state.teams_info);
    } else if (rosterData && rosterData.teams) {
      applyTeamBranding(rosterData.teams);
    }

    if (rosterData && Array.isArray(rosterData.players)) {
      app.roster = rosterData.players.filter((p) => isOutfieldPlayer(p));
      const firstT0 = app.roster.find((p) => Number(p.team) === 0) || app.roster[0];
      if (firstT0) {
        app.hmTeamFilter = Number(firstT0.team) === 1 ? 1 : 0;
        app.hmKey = String(firstT0.key);
      }
      renderHeatmapRoster();
    }

    const videoUrl = (state && state.rendered_video_url) || '/data/bayern_psg_demo_60s.mp4';
    app.fps = (state && isFiniteNum(state.fps) && state.fps > 0) ? state.fps : 30;
    app.nFrames = (state && isFiniteNum(state.n_frames) && state.n_frames > 0) ? state.n_frames : 1;

    if (state && state.config) {
      const vw = state.config.video_width || (state.config.video_info && state.config.video_info.width);
      const vh = state.config.video_height || (state.config.video_info && state.config.video_info.height);
      if (isFiniteNum(vw) && vw > 0) app.stateVideoW = vw;
      if (isFiniteNum(vh) && vh > 0) app.stateVideoH = vh;
    }

    // Seed opening frames from /api/state into chunk cache (including partial final chunk)
    if (state && state.frames && typeof state.frames === 'object') {
      const grouped = new Map();
      const keys = Object.keys(state.frames);
      for (let i = 0; i < keys.length; i++) {
        const k = keys[i];
        const fi = Number(k);
        if (!Number.isFinite(fi)) continue;
        const cs = chunkStartForFrame(fi);
        if (!grouped.has(cs)) grouped.set(cs, {});
        grouped.get(cs)[k] = state.frames[k];
      }
      grouped.forEach((bucket, cs) => {
        if (Object.keys(bucket).length > 0) {
          touchChunkLRU(cs, bucket);
        }
      });
    }

    if (typeof ResizeObserver === 'function') {
      const ro = new ResizeObserver(() => {
        renderFrameNow(app.currentFrameIdx, false);
        if (app.hmOpen) renderHeatmapCanvas(app.hmLastPayload);
      });
      const vShell = dom.video && dom.video.parentElement;
      const mCard = dom.mapCanvas && dom.mapCanvas.parentElement;
      if (vShell) ro.observe(vShell);
      if (mCard) ro.observe(mCard);
    }

    dom.scrubber.min = '0';
    dom.scrubber.max = String(Math.max(1, app.nFrames - 1));
    dom.scrubber.value = '0';

    dom.video.src = videoUrl;
    dom.video.load();

    ensureChunksForFrame(0);
    renderFrameNow(0, true);
    startSyncLoop();
  }

  init();
})();