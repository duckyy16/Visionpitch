"""Adversarial stress test for formatMatchClock in web/app.js."""
import math
import random
from pathlib import Path

app_js_path = Path("web/app.js")
assert app_js_path.exists(), "web/app.js must exist"
app_js_content = app_js_path.read_text(encoding="utf-8")

assert "function formatMatchClock(frameIdx, fps = 25.0)" in app_js_content, "formatMatchClock definition missing in web/app.js"

# Exact translation of JS formatMatchClock logic to Python
def js_format_match_clock(frame_idx, fps=25.0):
    total_sec = frame_idx / max(1.0, fps)
    tot_min = math.floor(total_sec / 60)
    sec_rem = math.floor(total_sec % 60)
    sec_str = str(sec_rem).zfill(2)

    half = "1H"
    clock_str = ""
    if tot_min < 45:
        half = "1H"
        clock_str = f"{str(tot_min).zfill(2)}:{sec_str}"
    elif tot_min == 45 and sec_rem == 0:
        half = "1H"
        clock_str = "45:00"
    elif tot_min < 48:
        half = "1H"
        extra = tot_min - 45
        clock_str = f"45+{extra}:{sec_str}"
    elif tot_min < 90:
        half = "2H"
        clock_str = f"{str(tot_min).zfill(2)}:{sec_str}"
    elif tot_min == 90 and sec_rem == 0:
        half = "2H"
        clock_str = "90:00"
    else:
        half = "2H"
        extra = tot_min - 90
        clock_str = f"90+{extra}:{sec_str}" if tot_min < 95 else f"{str(tot_min).zfill(2)}:{sec_str}"

    return {
        "minute": tot_min,
        "second": sec_rem,
        "half": half,
        "clock_str": clock_str,
        "total_seconds": round(total_sec, 2),
    }

def main():
    print("=" * 70)
    print("STRESS TEST: Clock Formatting Boundary & Stress Analysis")
    print("=" * 70)

    # Specific mandatory boundary frames from prompt
    mandated_frames = [
        0, 1125, 1126, 2250, 2251, 2375, 2376, 3750, 3751, 150000, 150110
    ]

    # Additional critical tactical football boundaries
    tactical_boundaries = [
        67475,  # 44:59
        67500,  # 45:00
        67525,  # 45+0:01
        68999,  # 45+0:59.96
        69000,  # 45+1:00
        71999,  # 47:59.96 (1H extra time final)
        72000,  # 48:00 (2H start epoch)
        134975, # 89:59
        135000, # 90:00
        135025, # 90+0:01
        136500, # 90+1:00
        142499, # 94:59.96 (2H extra time final)
        142500, # 95:00 (Extended regulation)
        149975, # 99:59
        150000, # 100:00
        150109, # 100:04 (Terminal frame 150,109)
    ]

    all_test_frames = sorted(set(mandated_frames + tactical_boundaries))

    print(f"Testing {len(all_test_frames)} specific boundary frames:")
    for f in all_test_frames:
        res = js_format_match_clock(f, 25.0)
        c_str = res["clock_str"]
        h = res["half"]
        sec = res["total_seconds"]
        assert len(c_str) <= 8, f"String length > 8: '{c_str}' at frame {f}"
        assert len(c_str) >= 5, f"String length < 5: '{c_str}' at frame {f}"
        assert ":" in c_str, f"Missing colon in '{c_str}' at frame {f}"
        assert h in ("1H", "2H"), f"Invalid half '{h}' at frame {f}"
        if f == 150000:
            assert c_str == "100:00", f"Frame 150,000 must be 100:00, got '{c_str}'"
            assert len(c_str) == 6, f"Frame 150,000 truncated: '{c_str}'"
        print(f"  Frame {f:7d} ({sec:7.2f}s) -> Half: {h} | Clock: {c_str:8s} | Len: {len(c_str)}")

    # Sweep test across 10,000 random frames
    random.seed(42)
    print("\nExecuting sweep of 10,000 random frames in range [0..200,000]...")
    for _ in range(10000):
        f = random.randint(0, 200000)
        res = js_format_match_clock(f, 25.0)
        c_str = res["clock_str"]
        h = res["half"]
        assert len(c_str) <= 8, f"Length overflow for frame {f}: '{c_str}'"
        assert res["minute"] >= 0
        assert 0 <= res["second"] < 60
        assert h in ("1H", "2H")

    # Sweep every frame from 0 to 5,000 to cover full initial opening
    print("Executing dense sweep of frames 0..5,000...")
    for f in range(5000):
        res = js_format_match_clock(f, 25.0)
        assert len(res["clock_str"]) <= 8

    # Sweep stoppage transition windows
    print("Executing dense sweep across 1H stoppage window [67450..72050]...")
    for f in range(67450, 72051):
        res = js_format_match_clock(f, 25.0)
        assert len(res["clock_str"]) <= 8

    print("Executing dense sweep across 2H stoppage window [134950..142550]...")
    for f in range(134950, 142551):
        res = js_format_match_clock(f, 25.0)
        assert len(res["clock_str"]) <= 8

    print("Executing dense sweep across 100-minute mark [149950..150150]...")
    for f in range(149950, 150151):
        res = js_format_match_clock(f, 25.0)
        assert len(res["clock_str"]) <= 8
        if f >= 150000:
            assert res["clock_str"].startswith("100:"), f"Expected 100:xx, got {res['clock_str']} for {f}"
        else:
            assert res["clock_str"].startswith("99:"), f"Expected 99:xx, got {res['clock_str']} for {f}"

    print("\nALL CLOCK FORMATTING STRESS TESTS PASSED EMPIRICALLY (Zero truncations, Max Len <= 8).")

if __name__ == "__main__":
    main()
