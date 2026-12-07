# -*- coding: utf-8 -*-
import cv2
from pathlib import Path

video_path = Path("data/barca_vs_real_tactical_cam.webm")
if not video_path.exists():
    print("Video does not exist")
    exit(0)

cap = cv2.VideoCapture(str(video_path))
total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
print(f"Total video frames reported: {total}")

# Test seeking to frame 500
cap.set(cv2.CAP_PROP_POS_FRAMES, 500)
pos = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
print(f"Requested frame 500, CAP_PROP_POS_FRAMES reports: {pos}")

ret, frame = cap.read()
pos_after = int(cap.get(cv2.CAP_PROP_POS_FRAMES))
print(f"Read frame success: {ret}, frame shape: {frame.shape if ret else None}, pos after read: {pos_after}")
cap.release()
