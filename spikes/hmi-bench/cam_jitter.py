"""Measure camera frame arrival jitter at 25 fps cap."""
import time

import numpy as np
from pypylon import pylon

tl = pylon.TlFactory.GetInstance()
for _ in range(10):
    with tl.TransportLayer(pylon.BaslerGigEDeviceClass) as g:
        infos = g.EnumerateAllDevices()
    if infos:
        break
    time.sleep(2)

cam = pylon.InstantCamera(tl.CreateDevice(infos[0]))
cam.Open()
cam.AcquisitionFrameRateEnable.Value = True
cam.AcquisitionFrameRateAbs.Value = 25.0
cam.ExposureAuto.Value = "Continuous"
cam.GainAuto.Value = "Continuous"
cam.AutoTargetValue.Value = 110
cam.StartGrabbing(pylon.GrabStrategy_LatestImageOnly)
ts = []
t0 = time.monotonic()
while time.monotonic() - t0 < 6.0 and len(ts) < 200:
    with cam.RetrieveResult(2000, pylon.TimeoutHandling_Return) as r:
        if r is not None and r.GrabSucceeded():
            ts.append(time.monotonic())
cam.StopGrabbing()
cam.Close()
cam.DestroyDevice()
iv = np.diff(ts) * 1000
print(f"frames={len(ts)} over {ts[-1]-ts[0]:.2f}s fps={(len(ts)-1)/(ts[-1]-ts[0]):.1f}")
print(f"interval ms p50={np.percentile(iv,50):.1f} p95={np.percentile(iv,95):.1f} "
      f"p99={np.percentile(iv,99):.1f} max={iv.max():.1f} stdev={iv.std():.1f}")
