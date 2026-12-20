"""Benchmark HMI transports for the pallet tilt detection app (FastAPI + uvicorn).

Measures end-to-end latency and jitter of:
  * MJPEG over HTTP (StreamingResponse, multipart/x-mixed-replace)
  * WebSocket binary frames (JPEG + 16 byte header)
from a 25 Hz synthetic producer that uses a real 1920x1200 camera frame
(resized to 960x600 then JPEG encoded, as the HMI preview would).

Run:  .venv/bin/python bench.py
"""
import asyncio
import statistics
import struct
import threading
import time

import cv2
import httpx
import numpy as np
import uvicorn
import websockets
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import StreamingResponse

SRC = "/home/avivsabilalm/tools/basler/sample_frame.png"
FPS = 25.0
OUT_W, OUT_H = 960, 600
JPEG_Q = 80
PORT = 8099

# ---- shared latest-frame slot -------------------------------------------------
lock = threading.Lock()
slot = {"ver": 0, "seq": 0, "ts_ns": 0, "jpeg": b""}
producer_stats = {"tick_lag_ms": [], "encode_ms": [], "size": 0}


def producer(stop: threading.Event):
    src = cv2.imread(SRC)
    src = cv2.resize(src, (OUT_W, OUT_H), interpolation=cv2.INTER_AREA)
    period = 1.0 / FPS
    next_tick = time.perf_counter()
    seq = 0
    while not stop.is_set():
        now = time.perf_counter()
        lag_ms = (now - next_tick) * 1000.0
        producer_stats["tick_lag_ms"].append(lag_ms)
        ts_ns = time.monotonic_ns()          # capture timestamp of this frame
        t0 = time.perf_counter()
        ok, buf = cv2.imencode(".jpg", src, [cv2.IMWRITE_JPEG_QUALITY, JPEG_Q])
        enc_ms = (time.perf_counter() - t0) * 1000.0
        producer_stats["encode_ms"].append(enc_ms)
        producer_stats["size"] = len(buf)
        seq += 1
        with lock:
            slot.update(ver=slot["ver"] + 1, seq=seq, ts_ns=ts_ns, jpeg=buf.tobytes())
        next_tick += period
        sleep = next_tick - time.perf_counter()
        if sleep > 0:
            time.sleep(sleep)
        else:
            next_tick = time.perf_counter()


# ---- FastAPI app --------------------------------------------------------------
app = FastAPI()


def snapshot():
    with lock:
        return slot["ver"], slot["seq"], slot["ts_ns"], slot["jpeg"]


@app.get("/mjpeg")
async def mjpeg(request: Request):
    async def gen():
        last = 0
        while True:
            if await request.is_disconnected():
                return
            ver, seq, ts, jpeg = snapshot()
            if ver == last:
                await asyncio.sleep(0.002)
                continue
            last = ver
            head = (f"--frame\r\nContent-Type: image/jpeg\r\n"
                    f"X-Seq: {seq}\r\nX-Ts: {ts}\r\n"
                    f"Content-Length: {len(jpeg)}\r\n\r\n").encode()
            yield head + jpeg + b"\r\n"
    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    await websocket.accept()
    last = 0
    try:
        while True:
            ver, seq, ts, jpeg = snapshot()
            if ver == last:
                await asyncio.sleep(0.002)
                continue
            last = ver
            await websocket.send_bytes(struct.pack(">QQ", seq, ts) + jpeg)
    except Exception:
        return


@app.get("/status")
async def status():
    ver, seq, ts, jpeg = snapshot()
    return {"seq": seq, "ver": ver, "ts_ns": ts, "jpeg_bytes": len(jpeg)}


# ---- parsers / clients --------------------------------------------------------
def parse_mjpeg(buf: bytearray, out):
    while True:
        start = buf.find(b"--frame\r\n")
        if start < 0:
            return
        hend = buf.find(b"\r\n\r\n", start)
        if hend < 0:
            return
        headers = {}
        for line in buf[start + 9:hend].decode().split("\r\n"):
            if ": " in line:
                k, v = line.split(": ", 1)
                headers[k] = v
        length = int(headers.get("Content-Length", "0"))
        body_start = hend + 4
        if len(buf) < body_start + length + 2:
            return
        ts = int(headers["X-Ts"]); seq = int(headers["X-Seq"])
        now = time.monotonic_ns()
        out.append((seq, ts, now))
        del buf[:body_start + length + 2]


async def mjpeg_client(url, duration, out, slow_delay=0.0):
    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream("GET", url) as r:
            buf = bytearray()
            t_end = time.monotonic() + duration
            async for chunk in r.aiter_raw():
                buf.extend(chunk)
                before = len(out)
                parse_mjpeg(buf, out)
                if len(out) > before and slow_delay:
                    await asyncio.sleep(slow_delay)
                if time.monotonic() >= t_end:
                    return


async def ws_client(url, duration, out, slow_delay=0.0):
    t_end = time.monotonic() + duration
    async with websockets.connect(url, max_size=None) as ws_conn:
        while time.monotonic() < t_end:
            try:
                msg = await asyncio.wait_for(ws_conn.recv(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            seq, ts = struct.unpack(">QQ", msg[:16])
            out.append((seq, ts, time.monotonic_ns()))
            if slow_delay:
                await asyncio.sleep(slow_delay)


def summarize(label, samples, duration):
    if not samples:
        print(f"{label}: no frames")
        return
    lat = [(now - ts) / 1e6 for _, ts, now in samples]
    arr = [samples[i][2] for i in range(len(samples))]
    gaps = [samples[i][0] - samples[i - 1][0] for i in range(1, len(samples))]
    iv = [(b - a) / 1e6 for a, b in zip(arr, arr[1:])]
    dropped = sum(g - 1 for g in gaps if g > 1)
    pct = lambda v, q: np.percentile(v, q) if v else float("nan")
    print(f"{label}: frames={len(samples)} fps={len(samples)/duration:.1f} dropped(seq gaps)={dropped}")
    print(f"   latency ms p50={pct(lat,50):.1f} p95={pct(lat,95):.1f} p99={pct(lat,99):.1f} max={max(lat):.1f}")
    print(f"   inter-arrival ms p50={pct(iv,50):.1f} p99={pct(iv,99):.1f} max={max(iv):.1f}")


async def run_phase(duration=8.0):
    base = f"http://127.0.0.1:{PORT}"
    results = {}

    # 1) MJPEG single fast client
    out = []
    await mjpeg_client(base + "/mjpeg", duration, out)
    summarize("MJPEG 1 client", out, duration)
    results["mjpeg"] = out

    # 2) WS single fast client
    out = []
    await ws_client(f"ws://127.0.0.1:{PORT}/ws", duration, out)
    summarize("WS    1 client", out, duration)
    results["ws"] = out

    # 3) slow MJPEG client + fast WS client together (does slow reader hurt fast?)
    slow, fast = [], []
    await asyncio.gather(
        mjpeg_client(base + "/mjpeg", duration, slow, slow_delay=0.15),
        ws_client(f"ws://127.0.0.1:{PORT}/ws", duration, fast),
    )
    summarize("SLOW MJPEG (sleep 0.15s/frame)", slow, duration)
    summarize("FAST WS while SLOW client attached", fast, duration)

    # 4) 3 concurrent fast clients (2 MJPEG + 1 WS)
    a, b, c = [], [], []
    await asyncio.gather(
        mjpeg_client(base + "/mjpeg", duration, a),
        mjpeg_client(base + "/mjpeg", duration, b),
        ws_client(f"ws://127.0.0.1:{PORT}/ws", duration, c),
    )
    summarize("MJPEG #1 under 3 clients", a, duration)
    summarize("MJPEG #2 under 3 clients", b, duration)
    summarize("WS     under 3 clients", c, duration)
    return results


def main():
    stop = threading.Event()
    prod = threading.Thread(target=producer, args=(stop,), daemon=True)
    prod.start()
    time.sleep(0.5)

    config = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    srv = threading.Thread(target=server.run, daemon=True)
    srv.start()
    t0 = time.time()
    while not server.started and time.time() - t0 < 10:
        time.sleep(0.05)
    print("server started:", server.started, "port", PORT)

    try:
        asyncio.run(run_phase(8.0))
    finally:
        stop.set()
        server.should_exit = True
        time.sleep(0.5)

    lag = producer_stats["tick_lag_ms"]
    enc = producer_stats["encode_ms"]
    print(f"producer: frames={len(enc)} encode ms p50={np.percentile(enc,50):.1f} "
          f"p99={np.percentile(enc,99):.1f} max={max(enc):.1f}; tick lag ms p50={np.percentile(lag,50):.1f} "
          f"p99={np.percentile(lag,99):.1f} max={max(lag):.1f}; jpeg={producer_stats['size']} B "
          f"(~{producer_stats['size']*FPS/1e6:.1f} MB/s)")


if __name__ == "__main__":
    main()
