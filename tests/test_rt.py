"""Test R1: watchdog, bounded queue, writer async, dan simulasi deadline rt_app."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from pallet_tilt import camera, settings, shm
from pallet_tilt.config import load_config
from pallet_tilt.decision import Decision, REASON_FAILSAFE, Verdict
from pallet_tilt.rt_app import (
    AsyncWriter,
    BoundedDropQueue,
    FaultState,
    Watchdog,
    WriterJob,
    build_frame_result,
)

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"
LOG_REQUIRED_KEYS = {
    "timestamp",
    "version",
    "seq",
    "ts_capture_ns",
    "ts_decision_ns",
    "tilt_deg",
    "offset_x_px",
    "offset_y_px",
    "verdict",
    "result",
    "reason",
    "reason_text",
    "latency_ms",
    "state",
    "exposure_us",
    "gain",
    "roi",
    "snapshot",
}


def test_bounded_drop_queue_drops_oldest():
    queue = BoundedDropQueue(2)
    assert queue.put(1) is False
    assert queue.put(2) is False
    assert queue.put(3) is True
    assert queue.dropped == 1
    assert queue.depth == 2
    assert queue.get(0.1) == 2
    assert queue.get(0.1) == 3
    assert queue.get(0.01) is None
    queue.close()


def test_watchdog_deadline_degrades_and_recovers():
    watchdog = Watchdog(deadline_ms=40.0, frame_timeout_ms=2000.0, recover_frames=3)
    now = 1_000_000_000
    assert watchdog.check_latency(19.0, now) is True
    assert watchdog.state == "RUNNING"

    assert watchdog.check_latency(40.1, now) is False
    assert watchdog.degraded is True
    assert watchdog.reason == "deadline"
    assert watchdog.deadline_misses == 1
    assert watchdog.state_code() == shm.RESULT_STATE_DEGRADED

    assert watchdog.check_latency(10.0, now) is True
    assert watchdog.degraded is True
    assert watchdog.check_latency(10.0, now) is True
    assert watchdog.degraded is True
    assert watchdog.check_latency(10.0, now) is True
    assert watchdog.degraded is False
    assert watchdog.reason is None
    assert watchdog.state_code() == shm.RESULT_STATE_RUNNING


def test_watchdog_camera_stale_degrades_and_recovers():
    watchdog = Watchdog(deadline_ms=40.0, frame_timeout_ms=2000.0, recover_frames=3)
    now = 5_000_000_000
    assert watchdog.check_stale(now, now - 100_000_000) is False
    assert watchdog.degraded is False

    assert watchdog.check_stale(now, now - 2_500_000_000) is True
    assert watchdog.degraded is True
    assert watchdog.reason == "camera_stale"
    assert watchdog.check_stale(now, now - 100_000_000) is True

    for _ in range(3):
        watchdog.check_latency(10.0, now)
    assert watchdog.state == "RUNNING"


def test_build_frame_result_simulated_deadline_overrun():
    cfg = load_config(DEFAULT_PATH)
    thresholds = cfg.pipeline
    ok = Decision(Verdict.OK, "OK", "dalam batas", 0.5, 1.0, -2.0)
    watchdog = Watchdog(cfg.rt.deadline_ms, cfg.rt.frame_timeout_ms)
    ts0 = 1_000_000_000

    normal = build_frame_result(
        seq=1,
        ts_capture_ns=ts0,
        ts_decision_ns=ts0 + 5_000_000,
        decision_result=ok,
        tilt_deg=0.5,
        offset=(1.0, -2.0),
        pipeline=thresholds,
        watchdog=watchdog,
    )
    assert int(normal.verdict) == int(Verdict.OK)
    assert watchdog.state == "RUNNING"

    overrun = build_frame_result(
        seq=2,
        ts_capture_ns=ts0,
        ts_decision_ns=ts0 + 60_000_000,
        decision_result=ok,
        tilt_deg=0.5,
        offset=(1.0, -2.0),
        pipeline=thresholds,
        watchdog=watchdog,
    )
    assert int(overrun.verdict) == int(Verdict.FAILSAFE)
    assert int(overrun.reason) == REASON_FAILSAFE
    assert float(overrun.latency_ms) == pytest.approx(60.0)
    assert watchdog.degraded is True
    assert watchdog.deadline_misses == 1

    for index in range(3):
        recovered = build_frame_result(
            seq=3 + index,
            ts_capture_ns=ts0,
            ts_decision_ns=ts0 + 5_000_000,
            decision_result=ok,
            tilt_deg=0.5,
            offset=(1.0, -2.0),
            pipeline=thresholds,
            watchdog=watchdog,
        )
        assert int(recovered.verdict) == int(Verdict.OK)
    assert watchdog.state == "RUNNING"


def test_async_writer_logs_snapshot_and_preview(tmp_path):
    cfg = load_config(DEFAULT_PATH)
    preview_path = tmp_path / "preview.shm"
    data_dir = tmp_path / "data"
    queue = BoundedDropQueue(4)
    preview_writer = shm.ShmPreviewWriter(preview_path)
    writer = AsyncWriter(cfg, "BGR8", "top", data_dir, preview_writer, queue)
    frame = np.full((1200, 1920, 3), 80, np.uint8)
    now = time.monotonic_ns()

    queue.put(
        WriterJob(
            seq=1,
            ts_capture_ns=now - 20_000_000,
            ts_decision_ns=now,
            latency_ms=20.0,
            verdict=int(Verdict.NG),
            reason=1,
            reason_text="tilt 2.00 deg > 1.00",
            tilt_deg=2.0,
            offset=(30.0, -5.0),
            lines=((100, 100, 500, 120),),
            bbox=(960.0, 600.0, 800.0, 400.0, 2.0),
            frame=frame,
            state="RUNNING",
            exposure_us=38000.0,
            gain=238,
        )
    )
    queue.put(
        WriterJob(
            seq=2,
            ts_capture_ns=now - 20_000_000,
            ts_decision_ns=now,
            latency_ms=20.0,
            verdict=int(Verdict.OK),
            reason=0,
            reason_text="dalam batas",
            tilt_deg=0.2,
            offset=(1.0, 2.0),
            lines=(),
            bbox=None,
            frame=frame,
            state="RUNNING",
            exposure_us=38000.0,
            gain=238,
        )
    )
    writer.start()
    log_path = data_dir / "logs" / "detections.jsonl"
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if log_path.exists() and len(log_path.read_text().splitlines()) >= 2:
            break
        time.sleep(0.05)
    writer.stop(timeout=5.0)
    queue.close()
    preview_writer.close()

    lines = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
    assert len(lines) == 2
    assert LOG_REQUIRED_KEYS.issubset(lines[0].keys())
    ng_record, ok_record = lines
    assert ng_record["result"] == "NG"
    assert ng_record["verdict"] == int(Verdict.NG)
    assert ng_record["snapshot"] is not None
    snapshot = cv2.imread(ng_record["snapshot"], cv2.IMREAD_UNCHANGED)
    assert snapshot is not None and snapshot.shape == (1200, 1920, 3)
    assert ok_record["result"] == "OK"
    assert ok_record["snapshot"] is None

    preview = shm.ShmPreviewReader(preview_path).read()
    assert preview is not None
    assert preview.seq == 2
    decoded = cv2.imdecode(np.frombuffer(preview.jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape == (600, 960, 3)


def test_rt_app_cli_camera_and_deadline_simulation(tmp_path):
    pytest.importorskip("pypylon")
    infos = camera.enumerate_devices(retries=2, delay=0.5)
    if not infos:
        pytest.skip("kamera GigE tidak terhubung")

    result_path = tmp_path / "result.shm"
    preview_path = tmp_path / "preview.shm"
    data_dir = tmp_path / "data"
    command = [
        sys.executable,
        "-m",
        "pallet_tilt.rt_app",
        "--config",
        str(DEFAULT_PATH),
        "--frames",
        "5",
        "--simulate-deadline-overrun-frame",
        "2",
        "--simulate-delay-ms",
        "60",
        "--data-dir",
        str(data_dir),
        "--result-path",
        str(result_path),
        "--preview-path",
        str(preview_path),
        "--retries",
        "2",
        "--delay",
        "0.5",
        "--timeout-ms",
        "3000",
    ]
    run = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "rt: mlockall ok" in run.stdout
    assert "rt: gc.freeze ok" in run.stdout
    assert "thread capture: cpu=2 SCHED_FIFO 90" in run.stdout
    assert "thread geometry: cpu=3 SCHED_FIFO 80" in run.stdout

    log_path = data_dir / "logs" / "detections.jsonl"
    lines = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
    assert [line["seq"] for line in lines] == [1, 2, 3, 4, 5]
    assert LOG_REQUIRED_KEYS.issubset(lines[0].keys())
    assert lines[1]["verdict"] == int(Verdict.FAILSAFE)
    assert lines[1]["result"] == "FAILSAFE"
    assert lines[1]["reason"] == REASON_FAILSAFE
    assert lines[1]["latency_ms"] >= 60.0
    assert lines[1]["state"] == "DEGRADED"
    assert lines[4]["state"] == "RUNNING"
    assert lines[1]["snapshot"] is not None

    latest = shm.ShmResultReader(result_path).read()
    assert latest is not None and int(latest.seq) == 5
    health = shm.ShmResultReader(result_path).read_health()
    assert health is not None
    assert health["state_name"] == "RUNNING"
    assert health["deadline_misses"] == 1
    assert health["missed"] == 0
    assert health["ring_depth"] == 0
    assert health["writer_queue"] == 0

    preview = shm.ShmPreviewReader(preview_path).read()
    assert preview is not None and preview.seq == 5
    decoded = cv2.imdecode(np.frombuffer(preview.jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape == (600, 960, 3)


def test_fault_state_camera_request_and_writer_stall():
    state = FaultState()
    assert state.take_camera() is None
    request = {"kind": "camera_loss", "duration_ms": 2500}
    state.submit_camera(request)
    assert state.take_camera() == request
    assert state.take_camera() is None
    state.set_writer_stall_until(time.monotonic_ns() + 150_000_000)
    remaining = state.writer_stall_remaining_ns()
    assert 0 < remaining <= 150_000_000
    state.set_writer_stall_until(0)
    assert state.writer_stall_remaining_ns() == 0


def test_async_writer_capture_fullres_clean_png_with_ack(tmp_path):
    cfg = load_config(DEFAULT_PATH)
    preview_path = tmp_path / "preview.shm"
    capture_path = tmp_path / "capture.shm"
    data_dir = tmp_path / "data"
    queue = BoundedDropQueue(4)
    preview_writer = shm.ShmPreviewWriter(preview_path)
    capture_control = shm.CaptureControl(capture_path, reset=True)
    writer = AsyncWriter(
        cfg,
        "BGR8",
        "top",
        data_dir,
        preview_writer,
        queue,
        capture_control=capture_control,
    )
    frame = np.zeros((1200, 1920, 3), np.uint8)
    frame[:, :960] = (10, 20, 30)
    frame[:, 960:] = (200, 210, 220)
    now = time.monotonic_ns()
    request_id = 987654321
    capture_control.set_request(request_id)
    queue.put(
        WriterJob(
            seq=7,
            ts_capture_ns=now - 5_000_000,
            ts_decision_ns=now,
            latency_ms=5.0,
            verdict=int(Verdict.OK),
            reason=0,
            reason_text="dalam batas",
            tilt_deg=0.2,
            offset=(1.0, 2.0),
            lines=(),
            bbox=None,
            frame=frame,
            state="RUNNING",
            exposure_us=38000.0,
            gain=238,
            capture_request_id=request_id,
        )
    )
    writer.start()
    ack = None
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        ack = capture_control.read_ack()
        if ack is not None and int(ack["ack_id"]) == request_id:
            break
        time.sleep(0.02)
    writer.stop(timeout=5.0)
    queue.close()
    assert ack is not None and int(ack["ack_id"]) == request_id
    assert int(ack["state"]) == shm.CAPTURE_ACK_SAVED
    filename = str(ack["filename"])
    assert filename.startswith("capture_")
    assert filename.endswith(".png")
    capture_path_file = data_dir / cfg.data.capture_dir / filename
    assert capture_path_file.is_file()
    saved = cv2.imread(str(capture_path_file), cv2.IMREAD_COLOR)
    assert saved is not None and saved.shape == (1200, 1920, 3)
    # Capture harus frame penuh yang bersih (tanpa overlay) dan lossless PNG.
    assert np.array_equal(saved, frame)
    assert writer.captures == 1
    assert writer.errors == 0
    preview_writer.close()
    capture_control.close()


class _NullGrabResult:
    def GrabSucceeded(self):
        raise RuntimeError("No grab result data is referenced. Cannot access NULL pointer.")


class _FakeRetrieveContext:
    def __enter__(self):
        return _NullGrabResult()

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeCamera:
    def RetrieveResult(self, timeout_ms, timeout_handling):
        return _FakeRetrieveContext()


def test_camera_retrieve_null_pointer_maps_to_timeout():
    with pytest.raises(camera.CameraTimeout):
        camera.retrieve_one(_FakeCamera(), timeout_ms=10)


def test_rt_app_does_not_implement_settings_apply():
    source = (Path(__file__).resolve().parents[1] / "src" / "pallet_tilt" / "rt_app.py").read_text(
        encoding="utf-8"
    )
    assert "SettingsControl" not in source
    assert "handle_settings_request" not in source
    assert "apply_settings_entries" not in source


def test_rt_core_live_settings_gate_600_frames(tmp_path):
    binary = Path(os.environ.get("PALLET_RT_CORE_BIN", "/app/bin/rt-core"))
    if not binary.is_file():
        pytest.skip("rt-core binary tidak tersedia di environment ini")
    pytest.importorskip("pypylon")
    infos = camera.enumerate_devices(retries=1, delay=0.2)
    if not infos:
        pytest.skip("kamera tidak terhubung untuk gate rt-core")

    result_path = tmp_path / "result.shm"
    preview_path = tmp_path / "preview.shm"
    capture_path = tmp_path / "capture.shm"
    settings_path = tmp_path / "settings.shm"
    data_dir = tmp_path / "data"
    env = os.environ.copy()
    env.update(
        {
            "APP_CONFIG": str(DEFAULT_PATH),
            "PALLET_SHM_RESULT": str(result_path),
            "PALLET_SHM_PREVIEW": str(preview_path),
            "PALLET_SHM_CAPTURE": str(capture_path),
            "PALLET_SHM_SETTINGS": str(settings_path),
            "RT_FAULT_CONTROL_FILE": "",
        }
    )
    command = [
        str(binary),
        "--config",
        str(DEFAULT_PATH),
        "--frames",
        "600",
        "--data-dir",
        str(data_dir),
        "--result-path",
        str(result_path),
        "--preview-path",
        str(preview_path),
        "--roi",
        "top",
        "--timeout-ms",
        "1500",
        "--reconnect-delay",
        "1",
    ]
    process = subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    control = shm.SettingsControl(settings_path)
    try:
        generation = 0
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and process.poll() is None:
            snapshot = control.read_snapshot()
            if snapshot is not None and int(snapshot["generation"]) > 0:
                generation = int(snapshot["generation"])
                break
            time.sleep(0.05)
        if generation == 0:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(f"snapshot settings tidak siap:\n{stdout}\n{stderr}")

        request_id = 1000
        rejected = None
        auto = settings.make_entry("exposure_auto", "Continuous")
        control.write_request(request_id, generation, shm.SETTINGS_MODE_LIVE, [auto])
        ack_deadline = time.monotonic() + 2.0
        while time.monotonic() < ack_deadline:
            rejected = control.read_ack(request_id, generation)
            if rejected is not None:
                break
            time.sleep(0.01)
        assert rejected is not None
        assert int(rejected["state"]) == shm.SETTINGS_ACK_REJECTED
        assert int(rejected["error_code"]) == settings.ERR_NOT_ALLOWED_IN_MODE

        applied = 0
        frame_floor = 0
        next_apply_seq = 20
        start = time.monotonic()
        while time.monotonic() - start < 45.0 and process.poll() is None:
            latest = shm.ShmResultReader(result_path).read()
            if latest is not None:
                frame_floor = max(frame_floor, int(latest.seq))
            if frame_floor >= next_apply_seq and frame_floor <= 560:
                next_apply_seq = frame_floor + 20
                request_id += 1
                exposure = 30000.0 + float((applied % 5) * 1000)
                gain = 230 + (applied % 10)
                batch = [
                    settings.make_entry("exposure_us", exposure),
                    settings.make_entry("gain_raw", gain),
                ]
                control.write_request(request_id, generation, shm.SETTINGS_MODE_LIVE, batch)
                ack = None
                ack_deadline = time.monotonic() + 2.5
                while time.monotonic() < ack_deadline:
                    ack = control.read_ack(request_id, generation)
                    if ack is not None:
                        break
                    time.sleep(0.005)
                assert ack is not None, f"ack timeout request {request_id}"
                assert int(ack["state"]) == shm.SETTINGS_ACK_APPLIED, ack
                assert int(ack["error_code"]) == 0
                assert len(ack["entries"]) == 2
                returned = [settings.value_of(entry) for entry in ack["entries"]]
                assert returned[0] == pytest.approx(exposure)
                assert int(returned[1]) == gain
                applied += 1
            time.sleep(0.01)

        stdout, stderr = process.communicate(timeout=20)
        assert process.returncode == 0, stdout + stderr
        assert applied >= 5
        log_path = data_dir / "logs" / "detections.jsonl"
        records = [json.loads(line) for line in log_path.read_text().splitlines() if line.strip()]
        assert len(records) == 600
        latencies = sorted(float(record["latency_ms"]) for record in records)
        p99 = float(np.percentile(latencies, 99.0))
        p999 = float(np.percentile(latencies, 99.9))
        print(
            f"latency p99={p99:.3f} p99.9={p999:.3f} max={max(latencies):.3f} "
            f"applied={applied}"
        )
        assert p999 <= 20.0, p999
        assert max(latencies) <= 30.0, max(latencies)
        health = shm.ShmResultReader(result_path).read_health()
        assert health is not None
        assert health["missed"] == 0
        assert health["deadline_misses"] == 0
        assert health["writer_dropped"] == 0
        assert "ring_dropped=0" in stderr
        assert "processed=600" in stderr
    finally:
        control.close()
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
