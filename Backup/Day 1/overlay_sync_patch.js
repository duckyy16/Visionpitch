/*
 * overlay_sync_patch.js — Đồng bộ 60FPS & làm mượt quỹ đạo vòng elip chân TactiVision Clean Style.
 * Nạp NGAY SAU app.js trong index.html.
 *
 * 1. Vẽ vòng elip chân & thẻ tên theo requestVideoFrameCallback (meta.mediaTime = frame GPU thực).
 * 2. Khóa ghép cặp nội suy theo mã định danh ổn định (team + jersey/track_id) với ngưỡng chống nhảy 38px.
 * 3. Hạ tần số dashboard nặng (Voronoi, heatmap, pass map, SVG...) xuống ~10Hz khi đang phát.
 */
(function () {
  "use strict";

  const CFG = {
    FRAME_OFFSET: 0,
    EMA: 0.68, // Làm mượt vừa khít để vòng elip chân trượt êm như nhung trên cỏ
    JUMP_PX: 38, // Nếu lệch > 38px giữa 2 frame liên tiếp thì ngắt nội suy ngay (chống bay chéo màn hình 100%)
    HEAVY_INTERVAL_MS: 95,
    HOLD_MS: 120,
  };

  const isNum = (x) => typeof x === "number" && isFinite(x);
  const lerp = (a, b, t) => (isNum(a) && isNum(b) ? a + (b - a) * t : isNum(a) ? a : b);
  const hasBox = (p) => Array.isArray(p.bbox) && p.bbox.length === 4 && p.bbox.every(isNum);

  const playerKey = (p) => {
    if (!p) return "unknown";
    if (p.team === 0 && (p.jersey || p.number)) {
      return `barca_${p.jersey || p.number}`;
    }
    return `t_${p.team || 0}_id_${p.id}`;
  };

  const footOf = (p) => {
    if (isNum(p.u) && isNum(p.v)) return [p.u, p.v];
    if (hasBox(p)) return [p.bbox[0] + p.bbox[2] * 0.5, p.bbox[1] + p.bbox[3]];
    return [0, 0];
  };

  function lerpPlayer(a, b, t) {
    const [au, av] = footOf(a);
    const [bu, bv] = footOf(b);
    if (Math.hypot(bu - au, bv - av) > CFG.JUMP_PX) {
      return t >= 0.5 ? b : a;
    }
    const o = Object.assign({}, a);
    for (const k of ["u", "v", "x", "y"]) {
      if (k in a || k in b) o[k] = lerp(a[k], b[k], t);
    }
    if (hasBox(a) && hasBox(b)) {
      o.bbox = a.bbox.map((v, i) => v + (b.bbox[i] - v) * t);
    }
    return o;
  }

  function interpFrame(fpos, getFrame) {
    const i0 = Math.floor(fpos);
    const t = fpos - i0;
    const A = getFrame(i0);
    const B = t > 1e-3 ? getFrame(i0 + 1) : null;
    if (!A && !B) return null;
    if (!A) return B;
    if (!B) return A;
    if (A.clock && A.clock.is_replay_cut) return A;

    const mapB = new Map((B.players || []).map((p) => [playerKey(p), p]));
    const players = (A.players || []).map((a) => {
      const b = mapB.get(playerKey(a));
      return b ? lerpPlayer(a, b, t) : a;
    });
    return Object.assign({}, A, { players });
  }

  function makeSmoother(getCfg) {
    const prev = new Map();
    return function smooth(fr) {
      if (!fr || !fr.players) return fr;
      const { EMA, JUMP_PX } = getCfg();
      const seen = new Set();
      const players = fr.players.map((p) => {
        const k = playerKey(p);
        seen.add(k);
        const s = prev.get(k);
        const [cu, cv] = footOf(p);
        const cur = {
          u: cu,
          v: cv,
          x: p.x,
          y: p.y,
          bbox: hasBox(p) ? p.bbox.slice() : null,
        };
        if (!s) {
          prev.set(k, cur);
          return p;
        }
        if (Math.hypot(cu - s.u, cv - s.v) > JUMP_PX) {
          prev.set(k, cur);
          return p;
        }
        const o = Object.assign({}, p);
        for (const prop of ["u", "v", "x", "y"]) {
          if (isNum(cur[prop]) && isNum(s[prop])) {
            cur[prop] = s[prop] + (cur[prop] - s[prop]) * EMA;
            o[prop] = cur[prop];
          }
        }
        if (cur.bbox && s.bbox) {
          cur.bbox = cur.bbox.map((v, i) => s.bbox[i] + (v - s.bbox[i]) * EMA);
          o.bbox = cur.bbox.slice();
        }
        prev.set(k, cur);
        return o;
      });
      for (const k of Array.from(prev.keys())) {
        if (!seen.has(k)) prev.delete(k);
      }
      return Object.assign({}, fr, { players });
    };
  }

  if (typeof window === "undefined" || typeof document === "undefined") {
    if (typeof module !== "undefined") module.exports = { interpFrame, makeSmoother, lerpPlayer };
    return;
  }

  window.OVERLAY_SYNC = CFG;
  const vid = document.getElementById("mainVideoPlayer");
  if (!vid || typeof window.renderTactiVideoOverlay !== "function" || typeof window.setFrame !== "function") {
    return;
  }

  const getState = () => (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE || null;
  const playingNow = () => !vid.paused && !vid.ended && !vid.seeking;
  const exactFrame = (i) => {
    const fb = window.FRAME_BUFFER;
    if (fb && fb.cache && fb.cache[i]) return fb.cache[i];
    const st = getState();
    return (st && st.frames && st.frames[i]) || null;
  };

  const smooth = makeSmoother(() => CFG);
  const origOverlay = window.renderTactiVideoOverlay;
  const origSetFrame = window.setFrame;
  let lastEv = null;
  let lastOk = 0;
  let lastSetFrame = 0;

  window.renderTactiVideoOverlay = function (frameIdx, fObj, latestEv) {
    if (latestEv) lastEv = latestEv;
    if (playingNow()) return;
    return origOverlay.call(this, frameIdx, fObj, latestEv);
  };

  window.setFrame = function (frameIdx, syncVideoElement) {
    const now = performance.now();
    if (!syncVideoElement && playingNow() && now - lastSetFrame < CFG.HEAVY_INTERVAL_MS) return;
    lastSetFrame = now;
    return origSetFrame.apply(this, arguments);
  };

  function drawAt(fpos) {
    if (!getState()) return;
    const fr = interpFrame(fpos, exactFrame);
    const now = performance.now();
    if (!fr) {
      if (now - lastOk > CFG.HOLD_MS) origOverlay.call(window, Math.round(fpos), { players: [], ball: null }, lastEv);
      if (window.FRAME_BUFFER) window.FRAME_BUFFER.onPlayheadMove(Math.round(fpos));
      return;
    }
    lastOk = now;
    origOverlay.call(window, Math.round(fpos), smooth(fr), lastEv);
  }

  const fpsOf = () => (getState() && getState().fps) || 25.0;
  if ("requestVideoFrameCallback" in HTMLVideoElement.prototype) {
    const cb = (_now, meta) => {
      if (!vid.seeking) drawAt(meta.mediaTime * fpsOf() + CFG.FRAME_OFFSET);
      vid.requestVideoFrameCallback(cb);
    };
    vid.requestVideoFrameCallback(cb);
  } else {
    const cb = () => {
      if (playingNow()) drawAt(vid.currentTime * fpsOf() + CFG.FRAME_OFFSET);
      requestAnimationFrame(cb);
    };
    requestAnimationFrame(cb);
  }
})();
