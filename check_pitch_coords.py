import cv2
import json
import numpy as np
from step2_homography import auto_detect_pitch_landmarks, PitchHomography

img = cv2.imread("outputs/frame_0_test.jpg")
lms = auto_detect_pitch_landmarks(img)
h = PitchHomography.from_named_landmarks(lms)

d = json.load(open("outputs/barca_full_match_opening_tracked.json", encoding="utf-8"))
f0 = d["0"]["players"]

print(f"{'ID':<4} {'Team':<5} {'Role':<10} {'u':<7} {'v':<7} {'Pitch X':<9} {'Pitch Y':<9} {'Inside Pitch'}")
print("-" * 65)
for p in f0:
    pid = p["id"]
    team = p["team"]
    role = p["role"]
    u, v = p["u"], p["v"]
    pts = np.array([[u, v]], dtype=np.float32)
    res = h.image_to_pitch(pts)
    X, Y = float(res[0][0]), float(res[0][1])
    inside = (-1.0 <= X <= 106.0) and (-1.0 <= Y <= 69.0)
    print(f"{pid:<4} {team:<5} {role:<10} {u:<7.1f} {v:<7.1f} {X:<9.2f} {Y:<9.2f} {inside}")
