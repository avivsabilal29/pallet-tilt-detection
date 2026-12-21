"""HMI web FastAPI: halaman status, WebSocket pull, MJPEG cadangan, /status, /health."""

from __future__ import annotations

import asyncio
import math
import struct
import time
import threading
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

from . import shm
from .config import Config, load_config

VERDICT_NAMES = {0: "OK", 1: "NG", 2: "NO_DETECTION", 3: "FAILSAFE"}


class FpsTracker:
    """Perkiraan fps dari kenaikan seq pada jendela waktu singkat."""

    def __init__(self, window_s: float = 2.0):
        self.window_s = float(window_s)
        self.samples: deque[tuple[int, int]] = deque()
        self._last_seq: int | None = None
        self._last_fps = 0.0

    def update(self, seq: int | None, now_ns: int) -> float:
        if seq is None:
            return 0.0
        seq = int(seq)
        if self._last_seq is not None and seq < self._last_seq:
            self.samples.clear()
        if seq == self._last_seq and self.samples:
            return self._last_fps
        self._last_seq = seq
        self.samples.append((now_ns, seq))
        cutoff = now_ns - int(self.window_s * 1e9)
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        if len(self.samples) < 2:
            self._last_fps = 0.0
            return 0.0
        t0, s0 = self.samples[0]
        t1, s1 = self.samples[-1]
        dt = (t1 - t0) / 1e9
        self._last_fps = max(0.0, (s1 - s0) / dt) if dt > 0 else 0.0
        return self._last_fps

    @property
    def last_fps(self) -> float:
        return self._last_fps


@dataclass
class HmiContext:
    config_path: str | None = None
    config: Config | None = None
    result_path: str | Path = shm.DEFAULT_RESULT_PATH
    preview_path: str | Path = shm.DEFAULT_PREVIEW_PATH
    capture_path: str | Path = shm.DEFAULT_CAPTURE_PATH
    capture_timeout_s: float = 2.5
    data_dir: str | Path | None = None
    frame_timeout_s: float = 5.0
    heartbeat_timeout_s: float = 5.0
    capture_lock: threading.Lock = field(default_factory=threading.Lock)
    fps_tracker: FpsTracker = field(default_factory=FpsTracker)

    def get_config(self) -> Config:
        if self.config is None:
            self.config = load_config(self.config_path)
        return self.config


def _collect(ctx: HmiContext) -> dict:
    now_ns = time.monotonic_ns()
    result_reader = shm.ShmResultReader(ctx.result_path)
    result = result_reader.read()
    health = result_reader.read_health()
    preview_reader = shm.ShmPreviewReader(ctx.preview_path)
    preview = preview_reader.read()
    heartbeat_ns = preview.heartbeat_ns if preview is not None else preview_reader.heartbeat_ns()
    rt_alive = (
        heartbeat_ns is not None
        and 0 <= now_ns - heartbeat_ns <= int(ctx.heartbeat_timeout_s * 1e9)
    )
    frame_age_s = None
    frame_fresh = False
    if result is not None:
        age_ns = now_ns - int(result.ts_decision_ns)
        frame_age_s = max(0.0, age_ns / 1e9)
        frame_fresh = age_ns <= int(ctx.frame_timeout_s * 1e9) and age_ns >= int(-1e9)
    rt_degraded = bool(health and int(health["state"]) == shm.RESULT_STATE_DEGRADED)
    if not rt_alive:
        state = "NO_DATA"
    elif rt_degraded or not frame_fresh:
        state = "DEGRADED"
    else:
        state = "RUNNING"
    return {
        "now_ns": now_ns,
        "result": result,
        "health": health,
        "rt_degraded": rt_degraded,
        "preview": preview,
        "heartbeat_ns": heartbeat_ns,
        "rt_alive": rt_alive,
        "frame_age_s": frame_age_s,
        "frame_fresh": frame_fresh,
        "state": state,
    }


def _status_dict(ctx: HmiContext) -> dict:
    data = _collect(ctx)
    now_ns = data["now_ns"]
    result = data["result"]
    frame_age_s = data["frame_age_s"]

    tilt_deg = None
    offset_px = None
    result_name = None
    timestamp = None
    seq = None
    latency_ms = None
    if result is not None:
        seq = int(result.seq)
        latency_ms = round(float(result.latency_ms), 2)
        tilt_deg = None if math.isnan(result.tilt_deg) else round(float(result.tilt_deg), 3)
        if not (math.isnan(result.offset_x_px) or math.isnan(result.offset_y_px)):
            offset_px = [
                round(float(result.offset_x_px), 2),
                round(float(result.offset_y_px), 2),
            ]
        result_name = VERDICT_NAMES.get(int(result.verdict), "UNKNOWN")
        age_s = max(0.0, (now_ns - int(result.ts_decision_ns)) / 1e9)
        ts_wall = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        timestamp = ts_wall.isoformat(timespec="milliseconds")

    fps = ctx.fps_tracker.update(seq, now_ns)
    health = data["health"] or {}
    return {
        "tilt_deg": tilt_deg,
        "offset_px": offset_px,
        "result": result_name,
        "fps": round(fps, 1),
        "timestamp": timestamp,
        "camera_connected": bool(data["frame_fresh"]),
        "state": data["state"],
        "seq": seq,
        "latency_ms": latency_ms,
        "age_ms": None if frame_age_s is None else round(frame_age_s * 1000.0, 1),
        "rt_alive": bool(data["rt_alive"]),
        "rt_state": health.get("state_name"),
        "missed": health.get("missed"),
        "deadline_misses": health.get("deadline_misses"),
        "writer_dropped": health.get("writer_dropped"),
        "ring_depth": health.get("ring_depth"),
        "writer_queue": health.get("writer_queue"),
    }


async def _wait_preview(path: str | Path, timeout_ms: float = 250.0) -> shm.PreviewFrame | None:
    reader = shm.ShmPreviewReader(path)
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        frame = reader.read()
        if frame is not None:
            return frame
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.005)


async def _fps_sampler(ctx: HmiContext) -> None:
    """Sampel seq di latar belakang agar /status punya fps walau client jarang memanggil."""
    reader = shm.ShmResultReader(ctx.result_path)
    while True:
        result = reader.read()
        if result is not None:
            ctx.fps_tracker.update(int(result.seq), time.monotonic_ns())
        await asyncio.sleep(0.1)


INDEX_HTML = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pallet Tilt HMI</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; background: #111; color: #eee; }
  header { display: flex; align-items: center; gap: 12px; padding: 12px 16px; background: #1c1c1c; }
  header h1 { font-size: 18px; margin: 0; }
  #state-badge { padding: 2px 10px; border-radius: 10px; background: #555; font-size: 13px; }
  #state-badge.RUNNING { background: #1b7f3a; }
  #state-badge.DEGRADED { background: #b26a00; }
  #state-badge.NO_DATA { background: #8a1f1f; }
  main { padding: 16px; display: grid; gap: 12px; max-width: 1000px; }
  #stream { width: 100%; max-width: 960px; aspect-ratio: 16 / 10; background: #000; border: 1px solid #333; }
  .capture-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  #capture-btn { padding: 8px 16px; border: 1px solid #444; border-radius: 6px; background: #1b7f3a; color: #fff; font-size: 14px; cursor: pointer; }
  #capture-btn:hover:not(:disabled) { background: #229347; }
  #capture-btn:disabled { opacity: 0.6; cursor: wait; }
  #capture-msg { font-size: 13px; color: #bbb; overflow-wrap: anywhere; }
  #capture-msg a { color: #7fc8ff; margin-left: 8px; }
  pre { background: #1a1a1a; padding: 12px; border-radius: 6px; overflow: auto; font-size: 12px; }
</style>
</head>
<body>
<header>
  <h1>Pallet Tilt HMI</h1>
  <span id="state-badge">...</span>
</header>
<main>
  <video id="stream" autoplay muted playsinline></video>
  <canvas id="frame-buffer" width="960" height="600" hidden></canvas>
  <pre id="status">memuat status...</pre>
  <div class="capture-row">
    <button id="capture-btn" type="button">Capture photo</button>
    <span id="capture-msg">Belum ada capture.</span>
  </div>
  <p>Cadangan MJPEG: <a href="/mjpeg">/mjpeg</a> | Status JSON: <a href="/status">/status</a> | Health: <a href="/health">/health</a></p>
</main>
<script>
(() => {
  const video = document.getElementById('stream');
  const canvas = document.getElementById('frame-buffer');
  const ctx = canvas.getContext('2d');
  const statusEl = document.getElementById('status');
  const badge = document.getElementById('state-badge');
  const captureBtn = document.getElementById('capture-btn');
  const captureMsg = document.getElementById('capture-msg');

  function ensureStream() {
    if (!video.srcObject) {
      try {
        video.srcObject = canvas.captureStream(15);
        video.play().catch(() => {});
      } catch (err) {}
    }
  }

  const ws = new WebSocket((location.protocol === 'https:' ? 'wss' : 'ws') + '://' + location.host + '/ws');
  ws.binaryType = 'arraybuffer';
  let pending = false;
  let lastSeq = 0;
  let received = 0;

  function requestFrame() {
    if (ws.readyState === WebSocket.OPEN && !pending) {
      pending = true;
      ws.send(new Uint8Array([0x6e]));
    }
  }

  ws.onopen = () => {
    requestFrame();
    setInterval(requestFrame, 66);
  };
  ws.onclose = () => {
    pending = false;
    setTimeout(() => location.reload(), 2000);
  };
  ws.onmessage = async (ev) => {
    pending = false;
    const bytes = new Uint8Array(ev.data);
    if (bytes.length <= 16) return;
    const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const seq = Number(dv.getBigUint64(0, false));
    const ts = Number(dv.getBigUint64(8, false));
    if (seq === lastSeq) return;
    lastSeq = seq;
    const blob = new Blob([bytes.slice(16)], { type: 'image/jpeg' });
    try {
      const bitmap = await createImageBitmap(blob);
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      if (bitmap.close) bitmap.close();
      ensureStream();
      received += 1;
    } catch (err) {}
  };

  async function refreshStatus() {
    try {
      const res = await fetch('/status');
      const data = await res.json();
      data.client_frames = received;
      statusEl.textContent = JSON.stringify(data, null, 2);
      badge.textContent = data.state || '?';
      badge.className = data.state || '';
    } catch (err) {
      statusEl.textContent = 'status error: ' + err;
    }
  }

  refreshStatus();
  setInterval(refreshStatus, 1000);

  captureBtn.addEventListener('click', async () => {
    if (captureBtn.disabled) return;
    captureBtn.disabled = true;
    captureMsg.textContent = 'Capturing...';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 6000);
    try {
      const res = await fetch('/capture', { method: 'POST', signal: controller.signal });
      let data = {};
      try { data = await res.json(); } catch (err) {}
      if (!res.ok || !data.ok) {
        throw new Error(data.error || ('HTTP ' + res.status));
      }
      captureMsg.textContent = 'Saved: ' + data.filename;
      const link = document.createElement('a');
      link.href = data.url;
      link.download = data.filename;
      link.textContent = 'Download';
      captureMsg.appendChild(link);
    } catch (err) {
      captureMsg.textContent = 'Capture failed: ' + (err.name === 'AbortError' ? 'timeout' : err.message);
    } finally {
      clearTimeout(timer);
      captureBtn.disabled = false;
    }
  });
})();
</script>
</body>
</html>
"""


def _capture_dir(ctx: HmiContext) -> Path:
    cfg = ctx.get_config()
    base = Path(ctx.data_dir) if ctx.data_dir is not None else Path(cfg.data.dir)
    return base / cfg.data.capture_dir


def create_app(
    config: Config | None = None,
    config_path: str | None = None,
    result_path: str | Path | None = None,
    preview_path: str | Path | None = None,
    capture_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    capture_timeout_s: float = 2.5,
    frame_timeout_s: float = 5.0,
    heartbeat_timeout_s: float = 5.0,
) -> FastAPI:
    """Buat app FastAPI; path shared memory bisa di-override untuk test."""
    ctx = HmiContext(
        config_path=config_path if config_path is not None else None,
        config=config,
        result_path=result_path or shm.result_path_from_env(),
        preview_path=preview_path or shm.preview_path_from_env(),
        capture_path=capture_path or shm.capture_path_from_env(),
        capture_timeout_s=capture_timeout_s,
        data_dir=data_dir,
        frame_timeout_s=frame_timeout_s,
        heartbeat_timeout_s=heartbeat_timeout_s,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        task = asyncio.create_task(_fps_sampler(application.state.ctx))
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="pallet-tilt HMI", version="1.0.0", lifespan=lifespan)
    app.state.ctx = ctx

    @app.get("/", response_class=HTMLResponse)
    async def home() -> HTMLResponse:
        return HTMLResponse(INDEX_HTML)

    @app.get("/status")
    async def status() -> dict:
        return _status_dict(app.state.ctx)

    @app.post("/capture")
    async def capture() -> JSONResponse:
        ctx = app.state.ctx
        data = _collect(ctx)
        if not data["rt_alive"]:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": "RT process not alive"},
            )
        if not ctx.capture_lock.acquire(blocking=False):
            return JSONResponse(
                status_code=409,
                content={"ok": False, "error": "capture already in progress"},
            )
        try:
            with shm.CaptureControl(ctx.capture_path) as control:
                request_id = time.time_ns() or 1
                control.set_request(request_id)
                deadline = time.monotonic() + float(ctx.capture_timeout_s)
                ack = None
                while time.monotonic() < deadline:
                    ack = control.read_ack()
                    if ack is not None and int(ack["ack_id"]) == request_id:
                        break
                    await asyncio.sleep(0.02)
                if ack is None or int(ack["ack_id"]) != request_id:
                    return JSONResponse(
                        status_code=504,
                        content={"ok": False, "error": "capture timeout"},
                    )
                if int(ack["state"]) == shm.CAPTURE_ACK_SAVED and ack["filename"]:
                    filename = str(ack["filename"])
                    return JSONResponse(
                        status_code=200,
                        content={
                            "ok": True,
                            "filename": filename,
                            "url": f"/captures/{filename}",
                        },
                    )
                return JSONResponse(
                    status_code=500,
                    content={"ok": False, "error": "capture failed"},
                )
        except OSError as exc:
            return JSONResponse(
                status_code=503,
                content={"ok": False, "error": f"capture control unavailable: {exc}"},
            )
        finally:
            ctx.capture_lock.release()

    @app.get("/captures/{filename}")
    async def saved_capture(filename: str) -> FileResponse:
        ctx = app.state.ctx
        if (
            not filename.startswith("capture_")
            or not filename.endswith(".png")
            or Path(filename).name != filename
            or "/" in filename
            or "\\" in filename
        ):
            raise HTTPException(status_code=404, detail="capture not found")
        capture_dir = _capture_dir(ctx).resolve()
        path = (capture_dir / filename).resolve()
        try:
            path.relative_to(capture_dir)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="capture not found") from exc
        if not path.is_file():
            raise HTTPException(status_code=404, detail="capture not found")
        return FileResponse(path, media_type="image/png", filename=filename)

    @app.get("/health")
    async def health() -> JSONResponse:
        data = _collect(app.state.ctx)
        healthy = bool(data["rt_alive"] and data["frame_fresh"])
        result = data["result"]
        age_ms = (
            None
            if data["frame_age_s"] is None
            else round(data["frame_age_s"] * 1000.0, 1)
        )
        payload = {
            "status": "ok" if healthy else "degraded",
            "rt_alive": bool(data["rt_alive"]),
            "camera_connected": bool(data["frame_fresh"]),
            "state": data["state"],
            "rt_state": (data["health"] or {}).get("state_name"),
            "age_ms": age_ms,
            "seq": int(result.seq) if result is not None else None,
        }
        return JSONResponse(status_code=200 if healthy else 503, content=payload)

    @app.websocket("/ws")
    async def ws_pull(websocket: WebSocket) -> None:
        await websocket.accept()
        ctx_inner: HmiContext = app.state.ctx
        try:
            while True:
                await websocket.receive()
                preview = await _wait_preview(ctx_inner.preview_path)
                if preview is None:
                    await websocket.send_bytes(struct.pack(">QQ", 0, 0))
                else:
                    ctx_inner.fps_tracker.update(preview.seq, time.monotonic_ns())
                    await websocket.send_bytes(
                        struct.pack(">QQ", preview.seq, preview.ts_ns) + preview.jpeg
                    )
        except WebSocketDisconnect:
            return
        except Exception:
            return

    @app.get("/mjpeg")
    async def mjpeg() -> StreamingResponse:
        ctx_inner: HmiContext = app.state.ctx
        interval_s = max(0.001, ctx_inner.get_config().hmi.pull_interval_ms / 1000.0)

        async def frames():
            reader = shm.ShmPreviewReader(ctx_inner.preview_path)
            try:
                while True:
                    preview = reader.read()
                    if preview is not None and preview.jpeg:
                        header = (
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            b"Content-Length: "
                            + str(len(preview.jpeg)).encode()
                            + b"\r\n\r\n"
                        )
                        yield header + preview.jpeg + b"\r\n"
                    await asyncio.sleep(interval_s)
            except asyncio.CancelledError:
                return

        return StreamingResponse(
            frames(),
            media_type="multipart/x-mixed-replace; boundary=frame",
        )

    return app


app = create_app()
