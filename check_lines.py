import cv2
import numpy as np

img = cv2.imread("outputs/frame_0_test.jpg")
h, w = img.shape[:2]

# Detect white lines
gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
# White pitch lines have high brightness relative to green turf
# Let's inspect rows around v=200..300 (top) and v=850..1050 (bottom)
# Halfway line top is at v=233
# Where is the bottom touchline?
# In tactical camera, where does the pitch end at the bottom?
# Let's check center circle bottom:
# In data/homography_landmarks.json:
# center_circle_left: [388.0, 971.5], center_circle_right: [1316.0, 984.0]
# That's at v ~ 975! But the center circle bottom is at pitch Y = 34 - 9.15 = 24.85m or 34 + 9.15 = 43.15m!
# Wait! In homography_landmarks.json, why was center_circle_left at [388.0, 971.5]?
# Let's check the pitch dimensions and perspective!
print(f"Image shape: {h}x{w}")

# Let's check the 25 detections and their crops
import json
d = json.load(open("outputs/barca_full_match_opening_tracked.json", encoding="utf-8"))
f0 = d["0"]["players"]
for p in sorted(f0, key=lambda x: x["v"]):
    print(f"ID {p['id']:2d} | team={p['team']} | u={p['u']:6.1f}, v={p['v']:6.1f} | bbox={[round(x,1) for x in p['bbox']]}")
