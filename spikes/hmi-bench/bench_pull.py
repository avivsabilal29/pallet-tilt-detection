"""Test the WebSocket pull model: client asks for one frame, server answers with
the LATEST frame (no server-side push queue) -> stale frames cannot accumulate.

Scenario: a slow consumer (sleeps 150 ms per frame) must still see a fresh frame
every time it asks, with low latency.
"""
import asyncio
import struct
import threading
import time

import cv2
import numpy as np
import uvicorn
import websockets
from fastapi import FastAPI, WebSocket

SRC = "/home/avivsabilalm/tools/basler/sample_frame.png"
FPS = 25.0
OUT_W, OUT_H = 960, 600
JPEG_Q = 80
PORT = 8098

lock = threading.Lock()
slot = {"seq": 0, "ts_ns": 0, "jpeg": b""}


def producer(stop):
    src = cv2.imread(SRC)
    src = cv2.resize(src, (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)
    period = 1.0 / FPS
    nxt = time.perf_counter()
    seq = 0
    while not stop.is_set():
        ts = time.monotonic_ns()
        ok, buf = cv2.imencode(".jpg", src, [cv2.IMWRITE_JPEG_QUALITY, JPEG_Q])
        seq += 1
        with lock:
            slot.update(seq=seq, ts_ns=ts, jpeg=buf.tobytes())
        nxt += period
        s = nxt - time.perf_counter()
        time.sleep(max(s, 0.0))
        if s < 0:
            nxt = time.perf_counter()


app = FastAPI()


@app.websocket("/ws_pull")
async def ws_pull(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.receive()                      # client asks for a frame
            with lock:
                seq, ts, jpeg = slot["seq"], slot["ts_ns"], slot["jpeg"]
            await websocket.send_bytes(struct.pack(">QQ", seq, ts) + jpeg)
    except Exception as exc:
        print("ws_pull handler exit:", type(exc).__name__, exc, flush=True)
        return


async def pull_client(url, duration, out, sleep_s):
    t_end = time.monotonic() + duration
    async with websockets.connect(url, max_size=None) as ws:
        while time.monotonic() < t_end:
            await ws.send(b"n")
            msg = await ws.recv()
            seq, ts = struct.unpack(">QQ", msg[:16])
            out.append((seq, ts, time.monotonic_ns()))
            if sleep_s:
                await asyncio.sleep(sleep_s)


def summarize(label, s, duration):
    lat = [(now - ts) / 1e6 for _, ts, now in s]
    gaps = [s[i][0] - s[i - 1][0] for i in range(1, len(s))]
    skipped = sum(max(0, g - 1) for g in gaps)
    print(f"{label}: frames={len(s)} fps={len(s)/duration:.1f} skipped-between-requests={skipped} "
          f"latency ms p50={np.percentile(lat,50):.1f} p95={np.percentile(lat,95):.1f} "
          f"max={max(lat):.1f}")


async def main_async():
    fast, slow = [], []
    await pull_client(f"ws://127.0.0.1:{PORT}/ws_pull", 8.0, fast, 0.0)
    summarize("PULL fast (ask on every frame)", fast, 8.0)
    await pull_client(f"ws://127.0.0.1:{PORT}/ws_pull", 8.0, slow, 0.15)
    summarize("PULL slow (sleep 150 ms after each frame)", slow, 8.0)


def main():
    stop = threading.Event()
    threading.Thread(target=producer, args=(stop,), daemon=True).start()
    time.sleep(0.4)
    cfg = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    srv = uvicorn.Server(cfg)
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    try:
        asyncio.run(main_async())
    finally:
        stop.set()
        srv.should_exit = True


if __name__ == "__main__":
    main()
