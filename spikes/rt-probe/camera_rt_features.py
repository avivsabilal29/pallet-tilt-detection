"""Inspect camera determinism/time-related nodes and measure classic pipeline cost."""
import time

import cv2
import numpy as np
from pypylon import pylon

tl = pylon.TlFactory.GetInstance()
for _ in range(15):
    with tl.TransportLayer(pylon.BaslerGigEDeviceClass) as g:
        infos = g.EnumerateAllDevices()
    if infos:
        break
    time.sleep(2)

cam = pylon.InstantCamera(tl.CreateDevice(infos[0]))
cam.Open()
nm = cam.NodeMap
names = set()
for p in nm.GetNodes():
    try:
        names.add(p.Node.Name)
    except Exception:
        pass
kw = ("Gev", "Timestamp", "Packet", "Throughput", "IEEE", "Trigger", "Line", "Sync", "Timer",
      "ChunkEnable", "Frame", "Exposure", "Gain", "Auto")
hits = sorted(n for n in names if any(k.lower() in n.lower() for k in kw))
print("nodes matching determinism/time keywords:", len(hits))
for n in hits:
    if any(k in n for k in ("Gev", "Throughput", "Timestamp", "Packet", "IEEE", "Trigger", "Line")):
        try:
            p = getattr(cam, n)
            val = p.Value if p.IsReadable() else ("W" if p.IsWritable() else "n/a")
            print(f"  {n:42s} {type(p).__name__:16s} R={p.IsReadable()} W={p.IsWritable()} val={val}")
        except Exception as e:
            print(f"  {n:42s} ERR {str(e)[:60]}")

# capture one real frame and time the classic pipeline
cam.AcquisitionFrameRateEnable.Value = True
cam.AcquisitionFrameRateAbs.Value = 25.0
cam.StartGrabbing(1)
with cam.RetrieveResult(5000, pylon.TimeoutHandling_ThrowException) as r:
    frame = r.Array.copy()
    print("frame ts (pylon):", r.TimeStamp, "payload:", r.PayloadType, "fps_result:", cam.ResultingFrameRateAbs.Value)
cam.StopGrabbing()
cam.Close()
cam.DestroyDevice()

bgr = cv2.cvtColor(frame, cv2.COLOR_BayerRG2BGR)   # debayer
gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
times = []
for _ in range(30):
    t0 = time.perf_counter()
    blur = cv2.GaussianBlur(gray, (5, 5), 1.2)
    edges = cv2.Canny(blur, 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=120, minLineLength=260, maxLineGap=25)
    n = 0 if lines is None else len(lines.reshape(-1, 4))
    times.append((time.perf_counter() - t0) * 1000)
print(f"classic CV (blur+canny+hough) on 1920x1200: p50={np.percentile(times,50):.1f} ms "
      f"p99={np.percentile(times,99):.1f} ms max={max(times):.1f} (hough lines ~{n})")
deb = []
for _ in range(20):
    t0 = time.perf_counter()
    cv2.cvtColor(frame, cv2.COLOR_BayerRG2BGR)
    deb.append((time.perf_counter() - t0) * 1000)
print(f"debayer 1920x1200: p50={np.percentile(deb,50):.1f} ms")
