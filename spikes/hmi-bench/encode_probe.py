"""Measure JPEG encode cost and bandwidth at several output sizes."""
import time

import cv2
import numpy as np

SRC = "/home/avivsabilalm/tools/basler/sample_frame.png"

src = cv2.imread(SRC)
print("source shape:", src.shape)
for w, h in ((1920, 1200), (1280, 800), (960, 600), (640, 400)):
    img = cv2.resize(src, (w, h), interpolation=cv2.INTER_AREA)
    for q in (80, 85):
        ts = []
        size = 0
        for _ in range(15):
            t0 = time.perf_counter()
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
            ts.append((time.perf_counter() - t0) * 1000)
            size = len(buf)
        print(f"{w}x{h} q{q}: encode p50={np.percentile(ts,50):.1f}ms "
              f"p99={np.percentile(ts,99):.1f}ms size={size//1024}KB -> "
              f"{size*25/1e6:.2f} MB/s @25fps")
