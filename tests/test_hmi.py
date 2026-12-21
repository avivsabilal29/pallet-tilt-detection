"""Test HMI web: halaman `/`, `/status`, `/health`, WebSocket pull, `/mjpeg` cadangan."""

from __future__ import annotations

import socket
import struct
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import httpx
import numpy as np
import pytest
import uvicorn
from fastapi.testclient import TestClient

from pallet_tilt import hmi, shm
from pallet_tilt.config import load_config

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"
REQUIRED_STATUS_KEYS = {
    "tilt_deg",
    "offset_px",
    "result",
    "fps",
    "timestamp",
    "camera_connected",
    "state",
}


def _jpeg(color=(40, 80, 120)) -> bytes:
    image = np.zeros((60, 90, 3), np.uint8)
    image[:] = color
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
    assert ok
    return buffer.tobytes()


def _write_result(
    writer: shm.ShmResultWriter,
    seq: int,
    *,
    verdict: int = 0,
    tilt: float = 0.5,
    ox: float = 2.0,
    oy: float = -3.0,
    reason: int = 0,
    latency_ms: float = 4.0,
    ts_capture_ns: int | None = None,
    ts_decision_ns: int | None = None,
) -> None:
    now = time.monotonic_ns()
    capture = now if ts_capture_ns is None else int(ts_capture_ns)
    decision = now if ts_decision_ns is None else int(ts_decision_ns)
    writer.write(
        shm.FrameResultV1(
            version=shm.FRAME_RESULT_VERSION,
            seq=seq,
            ts_capture_ns=capture,
            ts_decision_ns=decision,
            tilt_deg=tilt,
            offset_x_px=ox,
            offset_y_px=oy,
            verdict=verdict,
            reason=reason,
            latency_ms=latency_ms,
        )
    )


def _make_app(tmp_path: Path, capture_timeout_s: float = 2.5):
    cfg = load_config(DEFAULT_PATH)
    result_path = tmp_path / "result.shm"
    preview_path = tmp_path / "preview.shm"
    capture_path = tmp_path / "capture.shm"
    data_dir = tmp_path / "data"
    app = hmi.create_app(
        config=cfg,
        result_path=result_path,
        preview_path=preview_path,
        capture_path=capture_path,
        data_dir=data_dir,
        capture_timeout_s=capture_timeout_s,
        frame_timeout_s=5.0,
        heartbeat_timeout_s=5.0,
    )
    return app, result_path, preview_path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _ServerThread(threading.Thread):
    def __init__(self, app, port: int):
        super().__init__(daemon=True)
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
        self.server = uvicorn.Server(config)

    def run(self) -> None:
        self.server.run()

    def start_and_wait(self, timeout: float = 8.0):
        self.start()
        deadline = time.monotonic() + timeout
        while not self.server.started:
            if time.monotonic() >= deadline:
                raise AssertionError("uvicorn tidak start")
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.join(5)


def test_home_page_has_video_element(tmp_path):
    app, _, _ = _make_app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/")
        js_response = client.get("/assets/app.js")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert '<video id="stream"' in response.text
    assert 'id="capture-btn"' in response.text
    assert "Capture photo" in response.text
    assert js_response.status_code == 200
    assert "/ws" in js_response.text
    assert "fetch('/capture'" in js_response.text


def test_capture_without_rt_returns_503(tmp_path):
    app, _, _ = _make_app(tmp_path)
    with TestClient(app) as client:
        response = client.post("/capture")
    assert response.status_code == 503
    assert response.json()["ok"] is False


def test_capture_endpoint_saves_and_serves_png(tmp_path):
    app, result_path, preview_path = _make_app(tmp_path)
    capture_path = tmp_path / "capture.shm"
    capture_filename = "capture_20261221_120000_123Z.png"
    capture_png = tmp_path / "src.png"
    image = np.zeros((1200, 1920, 3), np.uint8)
    image[:, :960] = (10, 20, 30)
    image[:, 960:] = (200, 210, 220)
    ok, encoded = cv2.imencode(".png", image)
    assert ok
    capture_png.write_bytes(encoded.tobytes())

    with shm.ShmResultWriter(result_path) as result_writer, shm.ShmPreviewWriter(
        preview_path
    ) as preview_writer:
        now = time.monotonic_ns()
        _write_result(
            result_writer,
            21,
            ts_capture_ns=now - 4_000_000,
            ts_decision_ns=now,
            latency_ms=4.0,
        )
        preview_writer.write(21, now, _jpeg())
        shm.CaptureControl(capture_path, reset=True).close()

        def fake_rt() -> None:
            deadline = time.monotonic() + 3.0
            with shm.CaptureControl(capture_path) as control:
                while time.monotonic() < deadline:
                    request_id = control.read_request()
                    if request_id:
                        capture_dir = tmp_path / "data" / "captures"
                        capture_dir.mkdir(parents=True, exist_ok=True)
                        (capture_dir / capture_filename).write_bytes(capture_png.read_bytes())
                        control.write_ack(request_id, True, capture_filename)
                        return
                    time.sleep(0.01)

        worker = threading.Thread(target=fake_rt, daemon=True)
        worker.start()
        with TestClient(app) as client:
            response = client.post("/capture")
            assert response.status_code == 200
            payload = response.json()
            assert payload["ok"] is True
            assert payload["filename"] == capture_filename
            assert payload["url"] == f"/captures/{capture_filename}"

            download = client.get(payload["url"])
            assert download.status_code == 200
            assert download.headers["content-type"] == "image/png"
            assert download.content == capture_png.read_bytes()
            assert "attachment" in download.headers.get("content-disposition", "")

            missing = client.get("/captures/capture_missing.png")
            assert missing.status_code == 404
        worker.join(timeout=1.0)


def test_capture_times_out_without_ack(tmp_path):
    app, result_path, preview_path = _make_app(tmp_path, capture_timeout_s=0.2)
    with shm.ShmResultWriter(result_path) as result_writer, shm.ShmPreviewWriter(
        preview_path
    ) as preview_writer:
        now = time.monotonic_ns()
        _write_result(
            result_writer,
            22,
            ts_capture_ns=now - 4_000_000,
            ts_decision_ns=now,
            latency_ms=4.0,
        )
        preview_writer.write(22, now, _jpeg())
        with TestClient(app) as client:
            response = client.post("/capture")
    assert response.status_code == 504
    assert response.json()["ok"] is False
    assert "timeout" in response.json()["error"]


def test_status_and_health_without_writer(tmp_path):
    app, _, _ = _make_app(tmp_path)
    with TestClient(app) as client:
        status = client.get("/status")
        assert status.status_code == 200
        data = status.json()
        assert REQUIRED_STATUS_KEYS.issubset(data.keys())
        assert data["state"] == "NO_DATA"
        assert data["result"] is None
        assert data["offset_px"] is None
        assert data["camera_connected"] is False

        health = client.get("/health")
        assert health.status_code == 503
        payload = health.json()
        assert payload["status"] == "degraded"
        assert payload["state"] == "NO_DATA"
        assert payload["rt_alive"] is False


def test_status_health_and_ws_pull_latest_without_accumulation(tmp_path):
    app, result_path, preview_path = _make_app(tmp_path)
    with shm.ShmResultWriter(result_path) as result_writer, shm.ShmPreviewWriter(
        preview_path
    ) as preview_writer:
        now = time.monotonic_ns()
        _write_result(
            result_writer,
            5,
            verdict=0,
            tilt=0.42,
            ox=1.5,
            oy=-2.25,
            ts_capture_ns=now - 4_000_000,
            ts_decision_ns=now,
            latency_ms=4.0,
        )
        first_jpeg = _jpeg((20, 40, 60))
        preview_writer.write(5, now, first_jpeg)

        with TestClient(app) as client:
            status = client.get("/status")
            assert status.status_code == 200
            data = status.json()
            assert REQUIRED_STATUS_KEYS.issubset(data.keys())
            assert data["state"] == "RUNNING"
            assert data["result"] == "OK"
            assert data["camera_connected"] is True
            assert data["tilt_deg"] == pytest.approx(0.42)
            assert data["offset_px"] == pytest.approx([1.5, -2.25])
            assert data["seq"] == 5
            assert data["latency_ms"] == pytest.approx(4.0)
            assert datetime.fromisoformat(data["timestamp"]).tzinfo is not None
            assert client.get("/health").status_code == 200

            with client.websocket_connect("/ws") as ws:
                ws.send_bytes(b"n")
                message = ws.receive_bytes()
                seq, ts = struct.unpack(">QQ", message[:16])
                assert seq == 5
                assert ts == now
                assert message[16:] == first_jpeg

                # Writer menulis beberapa frame saat client tidak meminta.
                latest_jpegs = {}
                for index in range(6, 11):
                    stamp = time.monotonic_ns()
                    _write_result(
                        result_writer,
                        index,
                        ts_capture_ns=stamp - 1_000_000,
                        ts_decision_ns=stamp,
                    )
                    jpeg = _jpeg((index * 25, 0, 0))
                    latest_jpegs[index] = jpeg
                    preview_writer.write(index, stamp, jpeg)

                ws.send_bytes(b"n")
                message = ws.receive_bytes()
                seq, _ = struct.unpack(">QQ", message[:16])
                assert seq == 10
                assert message[16:] == latest_jpegs[10]

                # Permintaan berulang tanpa frame baru tetap mengembalikan frame terbaru.
                for _ in range(3):
                    ws.send_bytes(b"n")
                    message = ws.receive_bytes()
                    seq, _ = struct.unpack(">QQ", message[:16])
                    assert seq == 10

            # Frame basi lebih dari 5 detik: heartbeat tetap segar (writer hidup).
            stale_ts = time.monotonic_ns() - 6_000_000_000
            _write_result(
                result_writer,
                11,
                ts_capture_ns=stale_ts - 1_000_000,
                ts_decision_ns=stale_ts,
            )
            preview_writer.write(11, stale_ts, _jpeg((0, 0, 0)))
            stale = client.get("/status").json()
            assert stale["state"] == "DEGRADED"
            assert stale["camera_connected"] is False
            stale_health = client.get("/health")
            assert stale_health.status_code == 503
            assert stale_health.json()["rt_alive"] is True
            assert stale_health.json()["camera_connected"] is False

            # Frame segar lagi: health kembali 200.
            fresh_ts = time.monotonic_ns()
            _write_result(
                result_writer,
                12,
                ts_capture_ns=fresh_ts - 1_000_000,
                ts_decision_ns=fresh_ts,
            )
            preview_writer.write(12, fresh_ts, _jpeg((255, 255, 255)))
            assert client.get("/health").status_code == 200
            assert client.get("/status").json()["state"] == "RUNNING"


def test_status_degraded_when_watchdog_degraded(tmp_path):
    app, result_path, preview_path = _make_app(tmp_path)
    with shm.ShmResultWriter(result_path) as result_writer, shm.ShmPreviewWriter(
        preview_path
    ) as preview_writer:
        now = time.monotonic_ns()
        _write_result(result_writer, 7, ts_capture_ns=now - 1_000_000, ts_decision_ns=now)
        preview_writer.write(7, now, _jpeg((1, 2, 3)))
        result_writer.write_health(
            state=shm.RESULT_STATE_DEGRADED,
            missed=1,
            deadline_misses=2,
            writer_dropped=3,
            ring_depth=0,
            writer_queue=1,
        )
        with TestClient(app) as client:
            status = client.get("/status").json()
            assert status["state"] == "DEGRADED"
            assert status["camera_connected"] is True
            assert status["rt_state"] == "DEGRADED"
            assert status["missed"] == 1
            assert status["deadline_misses"] == 2
            assert status["writer_dropped"] == 3
            assert status["ring_depth"] == 0
            assert status["writer_queue"] == 1

            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["rt_state"] == "DEGRADED"


def test_mjpeg_backup_streams_jpeg(tmp_path):
    app, _, preview_path = _make_app(tmp_path)
    jpeg = _jpeg((99, 88, 77))
    with shm.ShmPreviewWriter(preview_path) as preview_writer:
        preview_writer.write(1, time.monotonic_ns(), jpeg)
        port = _free_port()
        server = _ServerThread(app, port).start_and_wait()
        try:
            with httpx.Client(timeout=5.0) as client:
                with client.stream("GET", f"http://127.0.0.1:{port}/mjpeg") as response:
                    assert response.status_code == 200
                    assert "multipart/x-mixed-replace" in response.headers["content-type"]
                    collected = b""
                    for chunk in response.iter_bytes():
                        collected += chunk
                        if b"\xff\xd9" in collected:
                            break
            assert b"--frame\r\n" in collected
            assert b"Content-Type: image/jpeg" in collected
            start = collected.find(b"\xff\xd8")
            end = collected.find(b"\xff\xd9") + 2
            assert start != -1 and end > start
            assert collected[start:end] == jpeg
        finally:
            server.stop()


def test_ws_pull_15fps_for_5_seconds(tmp_path):
    from websockets.sync.client import connect

    cfg = load_config(DEFAULT_PATH)
    result_path = tmp_path / "result.shm"
    preview_path = tmp_path / "preview.shm"
    app = hmi.create_app(
        config=cfg,
        result_path=result_path,
        preview_path=preview_path,
        frame_timeout_s=5.0,
        heartbeat_timeout_s=5.0,
    )

    stop = threading.Event()
    period = 1.0 / 25.0
    jpeg = _jpeg((12, 34, 56))

    def producer() -> None:
        seq = 0
        next_tick = time.monotonic()
        with shm.ShmResultWriter(result_path) as result_writer, shm.ShmPreviewWriter(
            preview_path
        ) as preview_writer:
            while not stop.is_set():
                seq += 1
                stamp = time.monotonic_ns()
                _write_result(
                    result_writer,
                    seq,
                    ts_capture_ns=stamp - 1_000_000,
                    ts_decision_ns=stamp,
                )
                preview_writer.write(seq, stamp, jpeg)
                next_tick += period
                delay = next_tick - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_tick = time.monotonic()

    writer_thread = threading.Thread(target=producer, daemon=True)
    writer_thread.start()
    try:
        reader = shm.ShmPreviewReader(preview_path)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and reader.read() is None:
            time.sleep(0.01)
        assert reader.read() is not None

        port = _free_port()
        server = _ServerThread(app, port).start_and_wait()
        try:
            duration = 5.0
            start = time.monotonic()
            replies = 0
            seqs: list[int] = []
            max_latency_ms = 0.0
            with connect(f"ws://127.0.0.1:{port}/ws", max_size=None) as ws:
                while time.monotonic() - start < duration:
                    ws.send(b"n")
                    message = bytes(ws.recv())
                    assert len(message) > 16
                    seq, ts_ns = struct.unpack(">QQ", message[:16])
                    seqs.append(seq)
                    replies += 1
                    latency_ms = (time.monotonic_ns() - ts_ns) / 1e6
                    max_latency_ms = max(max_latency_ms, latency_ms)
                    target = start + replies * (1.0 / 15.0)
                    sleep_s = target - time.monotonic()
                    if sleep_s > 0:
                        time.sleep(sleep_s)
            elapsed = time.monotonic() - start
            fps = replies / elapsed
            assert 13.5 <= fps <= 16.5, (replies, elapsed, fps)
            assert seqs == sorted(seqs)
            assert seqs[-1] > seqs[0]
            assert max_latency_ms < 500.0

            status = httpx.get(f"http://127.0.0.1:{port}/status", timeout=5.0).json()
            assert status["state"] == "RUNNING"
            assert status["seq"] >= seqs[-1]
            assert status["fps"] >= 10.0
        finally:
            server.stop()
    finally:
        stop.set()
        writer_thread.join(2)
