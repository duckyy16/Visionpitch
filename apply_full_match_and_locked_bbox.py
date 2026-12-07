# -*- coding: utf-8 -*-
"""
Script to apply:
1. Full Match video as default in server.py, index.html, and app.js.
2. Real-world YOLO locked bounding box [x1, y1, w, h] rendering in web/app.js.
3. requestAnimationFrame sync for buttery-smooth 60 FPS video tracking.
"""
import re
from pathlib import Path

# ==============================================================================
# 1. UPDATE SERVER.PY
# ==============================================================================
server_p = Path("server.py")
server_code = server_p.read_text(encoding="utf-8").replace("\r\n", "\n")

full_match_handler = '''    if period_mode == "full_match":
        full_match_path = DATA_DIR / "barca_vs_real_tactical_cam.webm"
        tracked_json_p = OUT_DIR / "barca_full_match_opening_tracked.json"
        
        frames_prebuilt = {}
        if tracked_json_p.exists():
            try:
                import json
                frames_prebuilt = json.loads(tracked_json_p.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"Error loading {tracked_json_p}: {e}")
                
        STATE["video_path"] = str(full_match_path)
        STATE["rendered_video_url"] = "/data/barca_vs_real_tactical_cam.webm"
        STATE["match_period"] = "full_match"
        STATE["mu_defends"] = "left"
        STATE["fps"] = 25.0
        STATE["n_frames"] = len(frames_prebuilt) if frames_prebuilt else 500
        STATE["frames_prebuilt"] = frames_prebuilt
        STATE["cached_payload"] = None

        rows = []
        for fi_str, f_obj in frames_prebuilt.items():
            fi = int(fi_str)
            for p in f_obj.get("players", []):
                rows.append({
                    "frame_idx": fi,
                    "track_id": p["id"],
                    "team": p["team"],
                    "role": p.get("role", "player"),
                    "pitch_x": p.get("x", 50.0),
                    "pitch_y": p.get("y", 34.0),
                    "foot_u": p.get("u", 640.0),
                    "foot_v": p.get("v", 400.0),
                    "jersey": p.get("jersey", 10),
                    "player_name": p.get("player_name", ""),
                    "speed_kmh": p.get("speed", 10.0),
                })
        df_full = pd.DataFrame(rows) if rows else pd.DataFrame(columns=["frame_idx", "track_id", "team", "pitch_x", "pitch_y"])
        
        frame_clock_map = {
            int(fi): f_obj.get("clock", {})
            for fi, f_obj in frames_prebuilt.items()
        }
        
        p_names = {}
        for b in BARCA_SQUAD_11:
            p_names[b["tid"]] = {
                "label": f"#{b['jersey']} {b['short']}",
                "short": f"#{b['jersey']} {b['short']}",
                "full_name": b["name"],
                "number": str(b["jersey"]),
                "slot": b["slot"],
            }
        for rm in REAL_MADRID_SQUAD_11:
            p_names[rm["tid"]] = {
                "label": f"#{rm['jersey']} {rm['short']}",
                "short": f"#{rm['jersey']} {rm['short']}",
                "full_name": rm["name"],
                "number": str(rm["jersey"]),
                "slot": rm["slot"],
            }
            
        tacti_payload, ball_df = _build_tactivision_analytics(
            df_full,
            frame_clock_map=frame_clock_map,
            player_names=p_names,
            fps=25.0,
        )
        defends = {0: "left", 1: "right"}
        df_metrics_sub = df_full[df_full["frame_idx"] % 3 == 0] if not df_full.empty else df_full
        mdf = compute_team_metrics(df_metrics_sub, defends, fps=25.0)
        ch_df = compute_five_channel_stats(df_full, team=0)
        pxt = compute_mu_passing_and_xt_analytics(
            df_full,
            player_names=p_names,
            mu_defends="left",
            normalize_left_to_right=True,
        )
        STATE["df"] = df_full
        STATE["ball_df"] = ball_df
        STATE["metrics_df"] = mdf
        STATE["channel_df"] = ch_df
        STATE["player_names"] = p_names
        STATE["passing_xt_analytics"] = pxt
        STATE["tactivision"] = tacti_payload
        STATE["frame_clock_map"] = frame_clock_map
        return
'''

# Insert full_match handler before if period_mode.startswith("seamless_"):
target_anchor = '    if period_mode.startswith("seamless_"):'
if target_anchor in server_code and 'if period_mode == "full_match":' not in server_code:
    server_code = server_code.replace(target_anchor, full_match_handler + "\n" + target_anchor)
    print("Added full_match handler to server.py")

# In _serialize_frames_payload, handle frames_prebuilt:
prebuilt_serialize = '''    if STATE.get("frames_prebuilt") and STATE.get("match_period") == "full_match":
        frames_dict = STATE["frames_prebuilt"]'''
target_ser = '    frames_dict: Dict[int, dict] = {}'
if target_ser in server_code and 'STATE.get("frames_prebuilt")' not in server_code:
    server_code = server_code.replace(target_ser, target_ser + "\n" + prebuilt_serialize)
    print("Added frames_prebuilt check to _serialize_frames_payload")

# In _load_initial_state, load full_match by default:
server_code = server_code.replace(
    '_load_match_period_into_state("seamless_barca_rally_01")',
    '_load_match_period_into_state("full_match")'
)
server_code = server_code.replace(
    'STATE["video_path"] = str(DATA_DIR / chosen["rel_path"])',
    'STATE["video_path"] = str(DATA_DIR / "barca_vs_real_tactical_cam.webm")\n        STATE["rendered_video_url"] = "/data/barca_vs_real_tactical_cam.webm"'
)
server_p.write_text(server_code, encoding="utf-8")
print("Updated server.py successfully!")

# ==============================================================================
# 2. UPDATE WEB/INDEX.HTML
# ==============================================================================
index_p = Path("web/index.html")
index_code = index_p.read_text(encoding="utf-8").replace("\r\n", "\n")

old_select_top = '''              <select id="selectMatchPeriod" class="select-ctrl tacti-period-select" title="Chọn phạm vi phân tích">
                <option value="seamless_barca_rally_01" selected>⚽ Khởi đầu El Clásico 01' (Barça kiểm soát nhịp độ)</option>'''

new_select_top = '''              <select id="selectMatchPeriod" class="select-ctrl tacti-period-select" title="Chọn phạm vi phân tích">
                <option value="full_match" selected>🔥 Full Match 100 Phút (Barça vs Real Madrid · Tactical Cam)</option>
                <option value="seamless_barca_rally_01">⚽ Khởi đầu El Clásico 01' (Barça kiểm soát nhịp độ)</option>'''

if old_select_top in index_code:
    index_code = index_code.replace(old_select_top, new_select_top)
    print("Added full_match option to web/index.html")
elif 'value="full_match"' not in index_code:
    index_code = index_code.replace(
        '<select id="selectMatchPeriod" class="select-ctrl tacti-period-select" title="Chọn phạm vi phân tích">',
        '<select id="selectMatchPeriod" class="select-ctrl tacti-period-select" title="Chọn phạm vi phân tích">\n                <option value="full_match" selected>🔥 Full Match 100 Phút (Barça vs Real Madrid · Tactical Cam)</option>'
    )
    print("Added full_match option to web/index.html (fallback)")

index_p.write_text(index_code, encoding="utf-8")

# ==============================================================================
# 3. UPDATE WEB/APP.JS
# ==============================================================================
app_p = Path("web/app.js")
app_code = app_p.read_text(encoding="utf-8").replace("\r\n", "\n")

# Update select dropdown generation in initUIFromState:
old_optgroups = '''    const curPeriod = APP_STATE.config.match_period || "seamless_barca_rally_01";
    let pHtml = "";'''

new_optgroups = '''    const curPeriod = APP_STATE.config.match_period || "full_match";
    let pHtml = `
      <optgroup label="--- 🎬 VIDEO GỐC TOÀN TRẬN ĐẤU (100 PHÚT) ---">
        <option value="full_match">🔥 Full Match 100 Phút (Barça vs Real Madrid · Tactical Cam)</option>
      </optgroup>
    `;'''
if old_optgroups in app_code:
    app_code = app_code.replace(old_optgroups, new_optgroups)
    print("Updated select dropdown groups in web/app.js")

# In renderTactiVideoOverlay, replace player iteration with exact YOLO bbox locked rendering:
old_overlay_loop = re.compile(
    r'  players\.forEach\(\(p\) => \{\n    const u = p\.u \|\| \(p\.x / 105\.0\) \* w;[\s\S]*?    ctx\.save\(\);',
    re.MULTILINE
)

new_overlay_loop = r"""  players.forEach((p) => {
    // Tỷ lệ khung hình chuẩn từ độ phân giải phát sóng 1920x1080 sang Canvas hiển thị
    const scaleX = w / 1920.0;
    const scaleY = h / 1080.0;
    let boxX, boxY, boxW, boxH, footU, footV;

    if (p.bbox && p.bbox.length === 4) {
      // KHÓA CỐ ĐỊNH 100% THEO TỌA ĐỘ OBJECT DETECTION YOLO (KHÔNG RUNG LẮC, KHÔNG TRÔI)
      boxX = Math.round(p.bbox[0] * scaleX);
      boxY = Math.round(p.bbox[1] * scaleY);
      boxW = Math.round(p.bbox[2] * scaleX);
      boxH = Math.round(p.bbox[3] * scaleY);
      footU = Math.round(boxX + boxW / 2);
      footV = Math.round(boxY + boxH);
    } else {
      const u = p.u ? p.u * (w / 1280.0) : (p.x / 105.0) * w;
      const v = p.v ? p.v * (h / 720.0) : (p.y / 68.0) * h;
      const depthScale = Math.max(0.60, Math.min(1.20, 0.52 + (v / h) * 0.72));
      boxW = Math.round(28 * depthScale);
      boxH = Math.round(58 * depthScale);
      boxX = Math.round(u - boxW / 2);
      boxY = Math.round(v - boxH);
      footU = u;
      footV = v;
    }

    const depthScale = Math.max(0.60, Math.min(1.20, 0.52 + (footV / h) * 0.72));
    const isBarca = p.team === 0;
    const isGk = p.role === "goalkeeper";
    const isCarrier = p.id === carrierId;
    const isHighlighted = highlightedNum !== null && (p.number == highlightedNum || p.id == highlightedNum);

    ctx.save();"""

app_code, cnt_loop = old_overlay_loop.subn(lambda m: new_overlay_loop, app_code, count=1)
print(f"Replaced overlay player loop with locked bbox: {cnt_loop}")

# Update foot ellipse and badge text to anchor at footU, footV and boxY:
app_code = app_code.replace(
    'ctx.ellipse(u, v, rx, ry, 0, 0, Math.PI * 2);',
    'ctx.ellipse(footU, footV, rx, ry, 0, 0, Math.PI * 2);'
)
app_code = app_code.replace(
    'ctx.ellipse(u, v, rx + 4, ry + 2, 0, 0, Math.PI * 2);',
    'ctx.ellipse(footU, footV, rx + 4, ry + 2, 0, 0, Math.PI * 2);'
)
app_code = app_code.replace(
    'const bx = Math.round(u - bw / 2);',
    'const bx = Math.round(footU - bw / 2);'
)
app_code = app_code.replace(
    'ctx.fillText(badgeText, u, by + bh / 2 + 0.5);',
    'ctx.fillText(badgeText, footU, by + bh / 2 + 0.5);'
)
app_code = app_code.replace(
    'ctx.roundRect(u - spdW / 2, v + 6, spdW, spdH, 3);',
    'ctx.roundRect(footU - spdW / 2, footV + 6, spdW, spdH, 3);'
)
app_code = app_code.replace(
    'ctx.fillText(spdText, u, v + 6 + spdH / 2);',
    'ctx.fillText(spdText, footU, footV + 6 + spdH / 2);'
)

# Smooth playback via requestAnimationFrame
old_start_play = re.compile(
    r'  if \(playTimer\) clearInterval\(playTimer\);[\s\S]*?  \}, intervalMs\);\n\}',
    re.MULTILINE
)

new_start_play = r"""  if (playTimer) clearInterval(playTimer);
  let animActive = true;
  function _smoothAnimLoop() {
    if (isPlaying && animActive) {
      if (vid && !vid.paused && !vid.ended && vid.readyState >= 2) {
        const vf = Math.round(vid.currentTime * fps);
        if (vf !== currentFrame && vf < (APP_STATE.n_frames || 1)) {
          setFrame(vf, false);
        }
      }
      requestAnimationFrame(_smoothAnimLoop);
    }
  }
  requestAnimationFrame(_smoothAnimLoop);
}"""

app_code, cnt_anim = old_start_play.subn(lambda m: new_start_play, app_code, count=1)
print(f"Replaced playback loop with smooth requestAnimationFrame: {cnt_anim}")

app_p.write_text(app_code, encoding="utf-8")
print("Updated web/app.js successfully!")
