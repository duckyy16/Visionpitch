"""Check static syntax and contract compliance in web/app.js, web/index.html, web/styles.css."""
import re
from pathlib import Path

def main():
    app_js = Path("web/app.js").read_text(encoding="utf-8")
    index_html = Path("web/index.html").read_text(encoding="utf-8")
    styles_css = Path("web/styles.css").read_text(encoding="utf-8")

    # 1. Check for legacy 500 frame restriction in _getNearestFrameObj
    assert "if (frameIdx < 500)" not in app_js, "Found legacy restriction 'if (frameIdx < 500)' in web/app.js!"

    # 2. Check SlidingFrameBuffer instance and methods
    assert "class SlidingFrameBuffer" in app_js
    assert "window.FRAME_BUFFER = FRAME_BUFFER;" in app_js or "window.FRAME_BUFFER =" in app_js
    assert "getNearestFrameObj(" in app_js
    assert "loadChunk(" in app_js
    assert "prune(" in app_js
    assert "onScrub(" in app_js
    assert "onPlayheadMove(" in app_js

    # 3. Check formatMatchClock
    assert "function formatMatchClock(" in app_js
    assert "100:00" not in app_js or "totMin < 95" in app_js

    # 4. Check DOM element #tracking100mPill in index.html and app.js
    assert 'id="tracking100mPill"' in index_html, "Missing #tracking100mPill in web/index.html"
    assert 'document.getElementById("tracking100mPill")' in app_js

    # 5. Check CSS classes in styles.css
    assert ".pill-tracking" in styles_css
    assert ".pill-tracking.running" in styles_css
    assert ".pill-tracking.completed" in styles_css
    assert "@keyframes trackingPulse" in styles_css

    print("STATIC SYNTAX & CONTRACT CHECKS ALL PASSED.")

if __name__ == "__main__":
    main()
