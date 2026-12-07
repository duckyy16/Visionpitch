/*
 * overlay_sync_patch.js — 60FPS Broadcast Sync & Tactical Overlay Interpolation
 * VisionPitch — TactiVision Insight Edition (Session 3A)
 * Load IMMEDIATELY AFTER web/app.js in index.html.
 *
 * 1. Drives renderTactiVideoOverlay via requestVideoFrameCallback (meta.mediaTime)
 *    with dynamic videoWidth/videoHeight + APP_STATE.n_frames bounds (no hardcoded sizes).
 * 2. Smoothly interpolates players, in-play ball, defensive lines, and syncs insight UV anchors
 *    to smoothed player feet so convex hulls, passing lanes & carrier rings stay locked at 60FPS.
 * 3. Immediately clears overlays on replay cuts and resets EMA state on seeks/scene jumps.
 * 4. Throttles heavy dashboard redraws (Voronoi, heatmap, pass map, SVG) to ~10Hz while playing.
 */
(function () {
  "use strict";

  const CFG = {
    FRAME_OFFSET: 0,
    EMA: 0.68,
    BALL_EMA: 0.78,
    JUMP_PX_1080P: 38,
    BALL_JUMP_M: 12.0,
    DEF_LINE_JUMP_M: 6.0,
    HEAVY_INTERVAL_MS: 95,
    HOLD_MS: 120,
    MAX_DPR: 2,
  };

  const isNum = (x) => typeof x === "number" && isFinite(x);
  const lerp = (a, b, t) => (isNum(a) && isNum(b) ? a + (b - a) * t : isNum(a) ? a : b);
  const hasBox = (p) => Array.isArray(p && p.bbox) && p.bbox.length === 4 && p.bbox.every(isNum);
  const hasBall = (f) => Array.isArray(f && f.ball) && f.ball.length >= 2 && isNum(f.ball[0]) && isNum(f.ball[1]);
  const isReplayCut = (f) =>
    Boolean(f && ((f.clock && f.clock.is_replay_cut === true) || (f.insight && f.insight.is_replay_cut === true)));

  const playerKey = (p) => {
    if (!p) return "unknown";
    if (p.team === 0 && (p.jersey || p.number)) {
      return `barca_${p.jersey || p.number}`;
    }
    return `t_${p.team ?? 0}_id_${p.id}`;
  };

  const footOf = (p) => {
    if (!p) return [0, 0];
    if (isNum(p.u) && isNum(p.v)) return [p.u, p.v];
    if (hasBox(p)) return [p.bbox[0] + p.bbox[2] * 0.5, p.bbox[1] + p.bbox[3]];
    return [0, 0];
  };

  function getJumpPx(frameW) {
    const scale = isNum(frameW) && frameW > 0 ? frameW / 1920.0 : 1.0;
    return Math.max(16, CFG.JUMP_PX_1080P * scale);
  }

  function lerpPlayer(a, b, t, jumpPx) {
    const maxJump = isNum(jumpPx) ? jumpPx : CFG.JUMP_PX_1080P;
    const [au, av] = footOf(a);
    const [bu, bv] = footOf(b);
    if (Math.hypot(bu - au, bv - av) > maxJump) {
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

  function interpBall(aBall, bBall, t) {
    const aOk = Array.isArray(aBall) && aBall.length >= 2 && isNum(aBall[0]) && isNum(aBall[1]);
    const bOk = Array.isArray(bBall) && bBall.length >= 2 && isNum(bBall[0]) && isNum(bBall[1]);
    if (!aOk && !bOk) return null;
    if (!aOk) return t >= 0.5 ? [bBall[0], bBall[1]] : null;
    if (!bOk) return t < 0.5 ? [aBall[0], aBall[1]] : null;
    if (Math.hypot(bBall[0] - aBall[0], bBall[1] - aBall[1]) > CFG.BALL_JUMP_M) {
      return t >= 0.5 ? [bBall[0], bBall[1]] : [aBall[0], aBall[1]];
    }
    return [lerp(aBall[0], bBall[0], t), lerp(aBall[1], bBall[1], t)];
  }

  function interpDefensiveLines(dlA, dlB, t) {
    if (!dlA && !dlB) return null;
    if (!dlA) return dlB;
    if (!dlB) return dlA;
    const t0A = dlA.team0_def_line_x_m;
    const t0B = dlB.team0_def_line_x_m;
    const t1A = dlA.team1_def_line_x_m;
    const t1B = dlB.team1_def_line_x_m;
    if (
      !isNum(t0A) ||
      !isNum(t0B) ||
      !isNum(t1A) ||
      !isNum(t1B) ||
      Math.abs(t0B - t0A) > CFG.DEF_LINE_JUMP_M ||
      Math.abs(t1B - t1A) > CFG.DEF_LINE_JUMP_M
    ) {
      return t >= 0.5 ? dlB : dlA;
    }
    const x0 = lerp(t0A, t0B, t);
    const x1 = lerp(t1A, t1B, t);
    const gap = Math.abs(x1 - x0);
    const mid = (x0 + x1) * 0.5;
    return Object.assign({}, t >= 0.5 ? dlB : dlA, {
      team0_def_line_x_m: x0,
      team1_def_line_x_m: x1,
      def_lines_gap_m:
        isNum(dlA.def_lines_gap_m) && isNum(dlB.def_lines_gap_m)
          ? lerp(dlA.def_lines_gap_m, dlB.def_lines_gap_m, t)
          : gap,
      gap_mid_x_m:
        isNum(dlA.gap_mid_x_m) && isNum(dlB.gap_mid_x_m)
          ? lerp(dlA.gap_mid_x_m, dlB.gap_mid_x_m, t)
          : mid,
      team0_segment_xy: [
        [x0, 0.0],
        [x0, 68.0],
      ],
      team1_segment_xy: [
        [x1, 0.0],
        [x1, 68.0],
      ],
      team0_segment_uv: null,
      team1_segment_uv: null,
    });
  }

  function syncInsightToPlayers(fr, origPlayers) {
    if (!fr || !fr.insight || !Array.isArray(fr.players) || !fr.players.length) return fr;
    const byId = new Map();
    const byTeamJersey = new Map();
    const uvShiftList = [];

    const origMap = new Map();
    if (Array.isArray(origPlayers)) {
      for (let i = 0; i < origPlayers.length; i++) {
        origMap.set(playerKey(origPlayers[i]), origPlayers[i]);
      }
    }

    for (let i = 0; i < fr.players.length; i++) {
      const p = fr.players[i];
      if (!p) continue;
      byId.set(p.id, p);
      const j = parseInt(p.jersey || p.number || 0, 10);
      if (j > 0) byTeamJersey.set(`${p.team}_${j}`, p);
      const orig = origMap.get(playerKey(p));
      if (orig && isNum(orig.u) && isNum(orig.v) && isNum(p.u) && isNum(p.v)) {
        uvShiftList.push({ ou: orig.u, ov: orig.v, nu: p.u, nv: p.v });
      }
    }

    const insight = Object.assign({}, fr.insight);

    // Sync carrier UV/XY to smoothed player
    if (insight.carrier) {
      const c = insight.carrier;
      const match =
        byId.get(c.id) ||
        (c.jersey ? byTeamJersey.get(`${c.team ?? 0}_${parseInt(c.jersey, 10)}`) : null);
      if (match && isNum(match.u) && isNum(match.v)) {
        insight.carrier = Object.assign({}, c, {
          u: match.u,
          v: match.v,
          x: isNum(match.x) ? match.x : c.x,
          y: isNum(match.y) ? match.y : c.y,
        });
      }
    }

    // Sync passing key_receiver and lanes UV/XY
    if (insight.passing) {
      const passing = Object.assign({}, insight.passing);
      const carrierTeam = insight.carrier ? (insight.carrier.team ?? 0) : (insight.in_possession_team ?? 0);

      if (passing.key_receiver) {
        const kr = passing.key_receiver;
        const krMatch = kr.jersey ? byTeamJersey.get(`${carrierTeam}_${parseInt(kr.jersey, 10)}`) : null;
        if (krMatch && isNum(krMatch.u) && isNum(krMatch.v)) {
          passing.key_receiver = Object.assign({}, kr, {
            u: krMatch.u,
            v: krMatch.v,
            x: isNum(krMatch.x) ? krMatch.x : kr.x,
            y: isNum(krMatch.y) ? krMatch.y : kr.y,
          });
        }
      }

      if (Array.isArray(passing.lanes)) {
        const cU = insight.carrier && isNum(insight.carrier.u) ? insight.carrier.u : null;
        const cV = insight.carrier && isNum(insight.carrier.v) ? insight.carrier.v : null;
        passing.lanes = passing.lanes.map((lane) => {
          if (!lane) return lane;
          const out = Object.assign({}, lane);
          if (cU !== null && cV !== null) {
            out.from_uv = [cU, cV];
          }
          if (lane.target_jersey) {
            const tm = byTeamJersey.get(`${carrierTeam}_${parseInt(lane.target_jersey, 10)}`);
            if (tm && isNum(tm.u) && isNum(tm.v)) {
              out.to_uv = [tm.u, tm.v];
            }
          }
          return out;
        });
      }
      insight.passing = passing;
    }

    // Sync team Convex Hull UV vertices to smoothed player feet
    if (insight.spaces && uvShiftList.length) {
      const spaces = Object.assign({}, insight.spaces);
      const syncHullUv = (teamObj) => {
        if (!teamObj || !Array.isArray(teamObj.hull_uv) || !teamObj.hull_uv.length) return teamObj;
        const nextHullUv = teamObj.hull_uv.map((pt) => {
          if (!Array.isArray(pt) || pt.length < 2) return pt;
          let best = null;
          let bestD = 3.5;
          for (let i = 0; i < uvShiftList.length; i++) {
            const s = uvShiftList[i];
            const d = Math.hypot(pt[0] - s.ou, pt[1] - s.ov);
            if (d < bestD) {
              bestD = d;
              best = s;
            }
          }
          return best ? [best.nu, best.nv] : pt;
        });
        return Object.assign({}, teamObj, { hull_uv: nextHullUv });
      };
      if (spaces.team0) spaces.team0 = syncHullUv(spaces.team0);
      if (spaces.team1) spaces.team1 = syncHullUv(spaces.team1);
      insight.spaces = spaces;
    }

    return Object.assign({}, fr, { insight });
  }

  function interpFrame(fpos, getFrame, frameW) {
    const i0 = Math.floor(fpos);
    const t = Math.max(0, Math.min(1, fpos - i0));
    const A = getFrame(i0);
    const B = t > 1e-3 ? getFrame(i0 + 1) : null;
    if (!A && !B) return null;
    if (!A) return B;
    if (!B) return A;

    if (isReplayCut(A)) return A;
    if (isReplayCut(B)) return t >= 0.5 ? B : A;

    const jumpPx = getJumpPx(frameW);
    const mapB = new Map((B.players || []).map((p) => [playerKey(p), p]));
    const players = (A.players || []).map((a) => {
      const b = mapB.get(playerKey(a));
      return b ? lerpPlayer(a, b, t, jumpPx) : a;
    });

    const ball = interpBall(A.ball, B.ball, t);
    const baseInsight = t >= 0.5 && B.insight ? B.insight : A.insight;
    let insight = baseInsight ? Object.assign({}, baseInsight) : null;
    if (insight && A.insight && B.insight && A.insight.defensive_lines && B.insight.defensive_lines) {
      insight.defensive_lines = interpDefensiveLines(A.insight.defensive_lines, B.insight.defensive_lines, t);
    }

    const blended = Object.assign({}, A, {
      players,
      ball,
      insight,
      _interp: true,
    });
    const baseOrigPlayers = t >= 0.5 && B.insight ? B.players : A.players;
    return syncInsightToPlayers(blended, baseOrigPlayers);
  }

  function makeSmoother(getCfg) {
    const prevPlayers = new Map();
    let prevBall = null;

    function smooth(fr, frameW) {
      if (!fr) return fr;
      if (isReplayCut(fr)) {
        prevPlayers.clear();
        prevBall = null;
        return fr;
      }
      if (!Array.isArray(fr.players)) return fr;

      const cfg = getCfg();
      const EMA = cfg.EMA;
      const BALL_EMA = cfg.BALL_EMA || 0.78;
      const jumpPx = getJumpPx(frameW);
      const seen = new Set();
      const origPlayers = fr.players;

      const players = origPlayers.map((p) => {
        const k = playerKey(p);
        seen.add(k);
        const s = prevPlayers.get(k);
        const [cu, cv] = footOf(p);
        const cur = {
          u: cu,
          v: cv,
          x: p.x,
          y: p.y,
          bbox: hasBox(p) ? p.bbox.slice() : null,
        };
        if (!s || Math.hypot(cu - s.u, cv - s.v) > jumpPx) {
          prevPlayers.set(k, cur);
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
        prevPlayers.set(k, cur);
        return o;
      });

      for (const k of Array.from(prevPlayers.keys())) {
        if (!seen.has(k)) prevPlayers.delete(k);
      }

      let ball = fr.ball;
      if (hasBall(fr)) {
        const bx = fr.ball[0];
        const by = fr.ball[1];
        if (!prevBall || Math.hypot(bx - prevBall[0], by - prevBall[1]) > CFG.BALL_JUMP_M) {
          prevBall = [bx, by];
          ball = [bx, by];
        } else {
          prevBall = [
            prevBall[0] + (bx - prevBall[0]) * BALL_EMA,
            prevBall[1] + (by - prevBall[1]) * BALL_EMA,
          ];
          ball = [prevBall[0], prevBall[1]];
        }
      } else {
        prevBall = null;
        ball = null;
      }

      const smoothed = Object.assign({}, fr, { players, ball, _interp: true });
      return syncInsightToPlayers(smoothed, origPlayers);
    }

    smooth.reset = function () {
      prevPlayers.clear();
      prevBall = null;
    };

    return smooth;
  }

  if (typeof window === "undefined" || typeof document === "undefined") {
    if (typeof module !== "undefined") {
      module.exports = {
        CFG,
        interpFrame,
        makeSmoother,
        lerpPlayer,
        interpBall,
        interpDefensiveLines,
        syncInsightToPlayers,
        isReplayCut,
      };
    }
    return;
  }

  window.OVERLAY_SYNC = CFG;
  if (!window.TACTI_INSIGHT_MODE) {
    window.TACTI_INSIGHT_MODE = "passing";
  }

  const vid = document.getElementById("mainVideoPlayer");
  if (!vid || typeof window.renderTactiVideoOverlay !== "function" || typeof window.setFrame !== "function") {
    return;
  }

  const getState = () => (typeof APP_STATE !== "undefined" && APP_STATE) || window.APP_STATE || null;
  const playingNow = () => !vid.paused && !vid.ended && !vid.seeking;
  const fpsOf = () => {
    const st = getState();
    return st && isNum(st.fps) && st.fps > 0 ? st.fps : 25.0;
  };
  const maxFrameOf = () => {
    const st = getState();
    if (st && isNum(st.n_frames) && st.n_frames > 0) return st.n_frames - 1;
    const fb = window.FRAME_BUFFER;
    if (fb && isNum(fb.maxAvailableFrame) && fb.maxAvailableFrame > 0) return fb.maxAvailableFrame - 1;
    return Infinity;
  };
  const videoWidthOf = () => {
    if (vid.videoWidth > 0) return vid.videoWidth;
    const st = getState();
    if (st && isNum(st.video_width) && st.video_width > 0) return st.video_width;
    return 1920;
  };

  const exactFrame = (i) => {
    const fb = window.FRAME_BUFFER;
    if (fb && fb.cache && fb.cache[i]) return fb.cache[i];
    const st = getState();
    return (st && st.frames && st.frames[i]) || null;
  };

  function syncOverlayCanvasSize() {
    const canvas = document.getElementById("tactiVideoOverlay");
    if (!canvas) return;
    const cssW = canvas.clientWidth;
    const cssH = canvas.clientHeight;
    if (cssW <= 0 || cssH <= 0) return;
    const dpr = Math.min(window.devicePixelRatio || 1, CFG.MAX_DPR);
    const targetW = Math.max(1, Math.round(cssW * dpr));
    const targetH = Math.max(1, Math.round(cssH * dpr));
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
  }

  const smooth = makeSmoother(() => CFG);
  const origOverlay = window.renderTactiVideoOverlay;
  const origSetFrame = window.setFrame;
  let lastEv = null;
  let lastOk = 0;
  let lastSetFrame = 0;
  let lastFpos = -999;

  window.renderTactiVideoOverlay = function (frameIdx, fObj, latestEv) {
    if (latestEv) lastEv = latestEv;
    if (playingNow()) return;
    syncOverlayCanvasSize();
    return origOverlay.call(this, frameIdx, fObj, latestEv);
  };

  window.setFrame = function (frameIdx, syncVideoElement) {
    if (syncVideoElement) {
      smooth.reset();
      lastFpos = -999;
    }
    const now = performance.now();
    if (!syncVideoElement && playingNow() && now - lastSetFrame < CFG.HEAVY_INTERVAL_MS) return;
    lastSetFrame = now;
    return origSetFrame.apply(this, arguments);
  };

  function drawAt(rawFpos) {
    const st = getState();
    if (!st) return;
    syncOverlayCanvasSize();

    const maxF = maxFrameOf();
    const fpos = Math.max(0, isFinite(maxF) ? Math.min(maxF, rawFpos) : rawFpos);
    const rounded = Math.round(fpos);

    if (lastFpos >= 0 && Math.abs(fpos - lastFpos) > 3.5) {
      smooth.reset();
    }
    lastFpos = fpos;

    const frameW = videoWidthOf();
    const fr = interpFrame(fpos, exactFrame, frameW);
    const now = performance.now();
    if (!fr) {
      if (now - lastOk > CFG.HOLD_MS) {
        smooth.reset();
        origOverlay.call(window, rounded, { players: [], ball: null }, lastEv);
      }
      if (window.FRAME_BUFFER) window.FRAME_BUFFER.onPlayheadMove(rounded);
      return;
    }
    lastOk = now;
    origOverlay.call(window, rounded, smooth(fr, frameW), lastEv);
  }

  function redrawCurrentStatic() {
    syncOverlayCanvasSize();
    const st = getState();
    if (!st) return;
    const fIdx = Math.max(0, Math.round(vid.currentTime * fpsOf() + CFG.FRAME_OFFSET));
    const maxF = maxFrameOf();
    const clamped = isFinite(maxF) ? Math.min(maxF, fIdx) : fIdx;
    const fr = exactFrame(clamped);
    origOverlay.call(window, clamped, fr || undefined, lastEv);
  }

  vid.addEventListener("loadedmetadata", () => {
    smooth.reset();
    redrawCurrentStatic();
  });
  vid.addEventListener("seeked", () => {
    smooth.reset();
    lastFpos = -999;
    if (!playingNow()) redrawCurrentStatic();
  });
  vid.addEventListener("pause", () => {
    redrawCurrentStatic();
  });

  if (typeof ResizeObserver !== "undefined") {
    const canvas = document.getElementById("tactiVideoOverlay");
    const targetEl = (canvas && canvas.parentElement) || vid;
    if (targetEl) {
      const ro = new ResizeObserver(() => {
        syncOverlayCanvasSize();
        if (!playingNow()) redrawCurrentStatic();
      });
      ro.observe(targetEl);
    }
  } else {
    window.addEventListener("resize", () => {
      syncOverlayCanvasSize();
      if (!playingNow()) redrawCurrentStatic();
    });
  }

  if ("requestVideoFrameCallback" in HTMLVideoElement.prototype) {
    const cb = (_now, meta) => {
      if (!vid.seeking) {
        drawAt(meta.mediaTime * fpsOf() + CFG.FRAME_OFFSET);
      }
      vid.requestVideoFrameCallback(cb);
    };
    vid.requestVideoFrameCallback(cb);
  } else {
    const cb = () => {
      if (playingNow()) {
        drawAt(vid.currentTime * fpsOf() + CFG.FRAME_OFFSET);
      }
      requestAnimationFrame(cb);
    };
    requestAnimationFrame(cb);
  }
})();