"""Proses RT fase rujukan (R1): capture, pipeline, decision, watchdog, writer async.

Prinsip:
- Kamera hanya dimiliki proses ini. HMI dan tool lain membaca shared memory.
- Capture thread: OneByOne + software trigger overlap, SCHED_FIFO 90, core 2.
- Geometry thread: pipeline + decision + watchdog, SCHED_FIFO 80, core 3.
- Writer thread: log JSONL, snapshot NG/FAILSAFE, encode preview JPEG, SCHED_OTHER core 0.
- Watchdog thread: memantau deadline dan stale kamera, menulis health ke shared memory.
- Tidak ada logging, snapshot, atau encode JPEG di jalur capture/geometry.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import os
import signal
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from . import camera as camera_mod
from . import overlay, preprocess, shm
from .config import Config, ConfigError, PipelineConfig, load_config
from .decision import Decision, REASON_FAILSAFE, Verdict, reason_code
from .logging_store import DetectionLogger
from .main import analyze_frame

VERDICT_NAMES = {0: "OK", 1: "NG", 2: "NO_DETECTION", 3: "FAILSAFE"}
MCL_CURRENT = 1
MCL_FUTURE = 2


class BoundedDropQueue:
    """Antrean bounded non-blocking dengan kebijakan drop-oldest dan counter drop."""

    def __init__(self, maxsize: int):
        if int(maxsize) < 1:
            raise ValueError("maxsize harus >= 1")
        self.maxsize = int(maxsize)
        self._items: deque[Any] = deque()
        self._cond = threading.Condition()
        self.dropped = 0
        self._closed = False

    @property
    def depth(self) -> int:
        with self._cond:
            return len(self._items)

    def put(self, item: Any) -> bool:
        """Masukkan item tanpa memblokir; True bila item tertua terbuang."""
        dropped = False
        with self._cond:
            if len(self._items) >= self.maxsize:
                self._items.popleft()
                self.dropped += 1
                dropped = True
            self._items.append(item)
            self._cond.notify()
        return dropped

    def get(self, timeout: float | None = None) -> Any:
        with self._cond:
            if not self._items and not self._closed and timeout:
                self._cond.wait(timeout)
            if self._items:
                return self._items.popleft()
            return None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class Watchdog:
    """Watchdog deadline dan stale kamera; state RUNNING atau DEGRADED."""

    def __init__(
        self,
        deadline_ms: float,
        frame_timeout_ms: float = 2000.0,
        recover_frames: int = 3,
    ):
        if deadline_ms <= 0:
            raise ValueError("deadline_ms harus > 0")
        self.deadline_ms = float(deadline_ms)
        self.frame_timeout_ns = int(float(frame_timeout_ms) * 1e6)
        self.recover_frames = max(1, int(recover_frames))
        self.state = "RUNNING"
        self.reason: str | None = None
        self.deadline_misses = 0
        self._good_streak = 0

    @property
    def degraded(self) -> bool:
        return self.state == "DEGRADED"

    def state_code(self) -> int:
        return shm.RESULT_STATE_DEGRADED if self.degraded else shm.RESULT_STATE_RUNNING

    def _degrade(self, reason: str) -> None:
        self.state = "DEGRADED"
        self.reason = reason
        self._good_streak = 0

    def _good_frame(self) -> None:
        if self.state != "DEGRADED":
            return
        self._good_streak += 1
        if self._good_streak >= self.recover_frames:
            self.state = "RUNNING"
            self.reason = None
            self._good_streak = 0

    def check_latency(self, latency_ms: float, now_ns: int) -> bool:
        """False bila latency melewati deadline dan state menjadi DEGRADED."""
        if float(latency_ms) > self.deadline_ms:
            self.deadline_misses += 1
            self._degrade("deadline")
            return False
        self._good_frame()
        return True

    def check_stale(self, now_ns: int, last_capture_ns: int) -> bool:
        """True bila kamera stale atau watchdog sedang DEGRADED."""
        if last_capture_ns > 0 and now_ns - last_capture_ns > self.frame_timeout_ns:
            self._degrade("camera_stale")
        return self.degraded


class FaultState:
    """Kanal fault injection R2 (control file) ke capture dan writer thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._camera_request: dict[str, Any] | None = None
        self._writer_stall_until_ns = 0

    def submit_camera(self, request: dict[str, Any]) -> None:
        with self._lock:
            self._camera_request = dict(request)

    def take_camera(self) -> dict[str, Any] | None:
        with self._lock:
            request = self._camera_request
            self._camera_request = None
            return request

    def set_writer_stall_until(self, until_ns: int) -> None:
        with self._lock:
            self._writer_stall_until_ns = int(until_ns)

    def writer_stall_remaining_ns(self) -> int:
        with self._lock:
            return max(0, int(self._writer_stall_until_ns) - time.monotonic_ns())


@dataclass
class WriterJob:
    seq: int
    ts_capture_ns: int
    ts_decision_ns: int
    latency_ms: float
    verdict: int
    reason: int
    reason_text: str
    tilt_deg: float | None
    offset: tuple[float, float] | None
    lines: tuple[tuple[int, int, int, int], ...]
    bbox: tuple[float, float, float, float, float] | None
    frame: np.ndarray
    state: str
    exposure_us: float | None
    gain: int | None
    capture_request_id: int = 0


class RunStats:
    def __init__(self) -> None:
        self.last_capture_ns = 0
        self.exposure_us: float | None = None
        self.gain: int | None = None
        self.captured_seq = 0
        self.processed = 0


def build_frame_result(
    *,
    seq: int,
    ts_capture_ns: int,
    ts_decision_ns: int,
    decision_result: Decision,
    tilt_deg: float | None,
    offset: tuple[float, float] | None,
    pipeline: PipelineConfig,
    watchdog: Watchdog | None = None,
    forced_failsafe: bool = False,
) -> shm.FrameResultV1:
    """Bangun FrameResult v1; watchdog yang gagal deadline memaksa verdict FAILSAFE."""
    latency_ms = float(ts_decision_ns - ts_capture_ns) / 1e6
    failsafe = bool(forced_failsafe)
    if watchdog is not None and not watchdog.check_latency(latency_ms, ts_decision_ns):
        failsafe = True

    tilt = float(tilt_deg) if tilt_deg is not None else float("nan")
    ox = float(offset[0]) if offset is not None else float("nan")
    oy = float(offset[1]) if offset is not None else float("nan")
    if failsafe:
        return shm.FrameResultV1(
            version=shm.FRAME_RESULT_VERSION,
            seq=int(seq),
            ts_capture_ns=int(ts_capture_ns),
            ts_decision_ns=int(ts_decision_ns),
            tilt_deg=tilt,
            offset_x_px=ox,
            offset_y_px=oy,
            verdict=int(Verdict.FAILSAFE),
            reason=int(REASON_FAILSAFE),
            latency_ms=latency_ms,
        )
    return shm.FrameResultV1(
        version=shm.FRAME_RESULT_VERSION,
        seq=int(seq),
        ts_capture_ns=int(ts_capture_ns),
        ts_decision_ns=int(ts_decision_ns),
        tilt_deg=tilt,
        offset_x_px=ox,
        offset_y_px=oy,
        verdict=int(decision_result.verdict),
        reason=int(reason_code(decision_result, pipeline)),
        latency_ms=latency_ms,
    )


def configure_thread(cpu: int | None, priority: int | None, label: str) -> None:
    """Best-effort affinity dan SCHED_FIFO per thread; kegagalan hanya dilaporkan."""
    affinity_text = "cpu=bebas"
    if cpu is not None:
        try:
            os.sched_setaffinity(0, {int(cpu)})
            affinity_text = f"cpu={int(cpu)}"
        except (OSError, AttributeError) as exc:
            affinity_text = f"cpu={int(cpu)} gagal ({exc})"
    scheduler_text = "SCHED_OTHER"
    if priority is not None and hasattr(os, "SCHED_FIFO"):
        try:
            os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(int(priority)))
            scheduler_text = f"SCHED_FIFO {int(priority)}"
        except OSError as exc:
            scheduler_text = f"SCHED_FIFO {int(priority)} gagal ({exc})"
    print(f"rt: thread {label}: {affinity_text} {scheduler_text}", flush=True)


def try_mlockall() -> bool:
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        return libc.mlockall(MCL_CURRENT | MCL_FUTURE) == 0
    except Exception:
        return False


class AsyncWriter:
    """Writer thread: log JSONL, snapshot NG/FAILSAFE, encode preview JPEG."""

    def __init__(
        self,
        config: Config,
        pixel_format: str,
        roi_name: str,
        data_dir: str | Path,
        preview_writer: shm.ShmPreviewWriter,
        queue: BoundedDropQueue,
        logger: DetectionLogger | None = None,
        cpu: int = 0,
        fault_state: FaultState | None = None,
        capture_control: shm.CaptureControl | None = None,
    ):
        self.config = config
        self.roi = config.pipeline.roi_top if roi_name == "top" else config.pipeline.roi_side
        self.pixel_format = pixel_format
        self.data_dir = Path(data_dir)
        self.logger = logger or DetectionLogger(
            data_dir,
            config.data.log_file,
            config.data.snapshot_dir,
            config.data.capture_dir,
        )
        self.preview_writer = preview_writer
        self.queue = queue
        self.cpu = cpu
        self.fault_state = fault_state
        self.capture_control = capture_control
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="writer", daemon=True)
        self.logged = 0
        self.snapshots = 0
        self.captures = 0
        self.preview_encoded = 0
        self.errors = 0

    def start(self) -> None:
        self.thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.stop_event.set()
        self.thread.join(timeout)

    def _run(self) -> None:
        configure_thread(self.cpu, None, "writer")
        while not self.stop_event.is_set():
            job = self.queue.get(timeout=0.1)
            if job is None:
                continue
            if self.fault_state is not None:
                remaining_ns = self.fault_state.writer_stall_remaining_ns()
                if remaining_ns > 0:
                    time.sleep(min(remaining_ns / 1e9, 0.2))
            self._safe_process(job)
        while True:
            job = self.queue.get(timeout=0.0)
            if job is None:
                break
            self._safe_process(job)

    def _safe_process(self, job: WriterJob) -> None:
        try:
            self.process(job)
        except Exception as exc:
            self.errors += 1
            print(f"writer error: {type(exc).__name__}: {exc}", flush=True)

    def process(self, job: WriterJob) -> None:
        roi_frame = preprocess.crop_roi(job.frame, self.roi)
        base = preprocess.to_bgr(roi_frame, self.pixel_format)
        overlay_img = overlay.draw_overlay(
            base,
            verdict=Verdict(job.verdict),
            tilt_deg=job.tilt_deg,
            offset=job.offset,
            lines=job.lines,
            bbox=job.bbox,
        )

        if job.capture_request_id and self.capture_control is not None:
            try:
                capture_frame = preprocess.to_bgr(job.frame, self.pixel_format)
                capture_path = self.logger.save_capture(capture_frame)
                self.capture_control.write_ack(
                    job.capture_request_id, True, capture_path.name
                )
                self.captures += 1
            except Exception as exc:
                try:
                    self.capture_control.write_ack(job.capture_request_id, False)
                except Exception:
                    pass
                print(f"capture error: {type(exc).__name__}: {exc}", flush=True)

        preview_w, preview_h = self.config.hmi.preview_size
        preview_img = cv2.resize(
            overlay_img,
            (int(preview_w), int(preview_h)),
            interpolation=cv2.INTER_AREA,
        )
        ok, buffer = cv2.imencode(
            ".jpg",
            preview_img,
            [cv2.IMWRITE_JPEG_QUALITY, int(self.config.hmi.jpeg_quality)],
        )
        if ok:
            self.preview_writer.write(job.seq, job.ts_decision_ns, buffer.tobytes())
            self.preview_encoded += 1

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        snapshot_path = None
        if job.verdict in (int(Verdict.NG), int(Verdict.FAILSAFE)):
            snapshot_path = self.logger.save_snapshot(overlay_img, job.seq, stamp=stamp)
            self.snapshots += 1

        age_s = max(0.0, (time.monotonic_ns() - job.ts_decision_ns) / 1e9)
        ts_wall = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        record = {
            "timestamp": ts_wall.isoformat(timespec="milliseconds"),
            "version": shm.FRAME_RESULT_VERSION,
            "seq": int(job.seq),
            "ts_capture_ns": int(job.ts_capture_ns),
            "ts_decision_ns": int(job.ts_decision_ns),
            "tilt_deg": None if job.tilt_deg is None else round(float(job.tilt_deg), 6),
            "offset_x_px": None if job.offset is None else round(float(job.offset[0]), 3),
            "offset_y_px": None if job.offset is None else round(float(job.offset[1]), 3),
            "verdict": int(job.verdict),
            "result": VERDICT_NAMES.get(int(job.verdict), "UNKNOWN"),
            "reason": int(job.reason),
            "reason_text": job.reason_text,
            "latency_ms": round(float(job.latency_ms), 3),
            "state": job.state,
            "exposure_us": job.exposure_us,
            "gain": job.gain,
            "roi": list(self.roi),
            "snapshot": str(snapshot_path) if snapshot_path is not None else None,
        }
        self.logger.log(record)
        self.logged += 1


def _publish_health(
    writer_result: shm.ShmResultWriter,
    watchdog: Watchdog,
    ring: BoundedDropQueue,
    writer_queue: BoundedDropQueue,
) -> None:
    writer_result.write_health(
        state=watchdog.state_code(),
        missed=ring.dropped,
        deadline_misses=watchdog.deadline_misses,
        writer_dropped=writer_queue.dropped,
        ring_depth=ring.depth,
        writer_queue=writer_queue.depth,
    )


def capture_loop(
    config: Config,
    args: argparse.Namespace,
    ring: BoundedDropQueue,
    stats: RunStats,
    stop_event: threading.Event,
    fault_state: FaultState | None = None,
) -> None:
    configure_thread(config.rt.cpu_capture, 90, "capture")
    seq = 0
    while not stop_event.is_set():
        cam = None
        try:
            cam = camera_mod.open_camera(retries=args.retries, delay=args.delay)
            settings = camera_mod.apply_runtime_locks(cam, config)
            stats.exposure_us = settings.get("exposure_us")
            stats.gain = settings.get("gain")
            camera_mod.start_grabbing(cam)
            print(
                f"rt: camera ready exposure_us={stats.exposure_us} gain={stats.gain} "
                f"trigger={settings.get('trigger_mode')}/{settings.get('trigger_source')}",
                flush=True,
            )
            camera_mod.trigger_software(cam)
            frame = camera_mod.retrieve_one(cam, timeout_ms=args.timeout_ms)
            ts_capture_ns = time.monotonic_ns()
            while not stop_event.is_set():
                seq += 1
                stats.captured_seq = seq
                stats.last_capture_ns = ts_capture_ns
                ring.put((seq, ts_capture_ns, frame))
                if fault_state is not None:
                    request = fault_state.take_camera()
                    if request is not None:
                        kind = str(request.get("kind"))
                        if kind == "camera_loss":
                            duration_ms = max(0.0, float(request.get("duration_ms", 3000.0)))
                            print(
                                f"rt: FAULT camera_loss frame={seq} duration_ms={duration_ms:.0f}",
                                flush=True,
                            )
                            camera_mod.close_camera(cam)
                            cam = None
                            stop_event.wait(duration_ms / 1000.0)
                            raise camera_mod.CameraError(
                                f"simulated camera loss {duration_ms:.0f} ms"
                            )
                        if kind == "camera_timeout":
                            timeout_ms = int(request.get("timeout_ms", args.timeout_ms))
                            print(
                                f"rt: FAULT camera_timeout frame={seq} timeout_ms={timeout_ms}",
                                flush=True,
                            )
                            camera_mod.retrieve_one(cam, timeout_ms=timeout_ms)
                            raise camera_mod.CameraError(
                                "simulated camera timeout returned frame"
                            )
                        print(f"rt: FAULT tidak dikenal: {kind}", flush=True)
                camera_mod.trigger_software(cam)
                frame = camera_mod.retrieve_one(cam, timeout_ms=args.timeout_ms)
                ts_capture_ns = time.monotonic_ns()
        except (camera_mod.CameraError, camera_mod.CameraTimeout) as exc:
            print(
                f"rt: camera error: {exc}; reconnect in {args.reconnect_delay:.1f}s",
                flush=True,
            )
            stop_event.wait(max(0.1, float(args.reconnect_delay)))
        except Exception as exc:
            print(
                f"rt: camera error tak terduga: {type(exc).__name__}: {exc}; "
                f"reconnect in {args.reconnect_delay:.1f}s",
                flush=True,
            )
            stop_event.wait(max(0.1, float(args.reconnect_delay)))
        finally:
            if cam is not None:
                camera_mod.close_camera(cam)


def geometry_loop(
    config: Config,
    args: argparse.Namespace,
    ring: BoundedDropQueue,
    writer_queue: BoundedDropQueue,
    writer_result: shm.ShmResultWriter,
    watchdog: Watchdog,
    stats: RunStats,
    stop_event: threading.Event,
    capture_control: shm.CaptureControl | None = None,
) -> None:
    configure_thread(config.rt.cpu_geometry, 80, "geometry")
    processed = 0
    last_capture_request = 0
    while not stop_event.is_set():
        item = ring.get(timeout=0.1)
        if item is None:
            continue
        seq, ts_capture_ns, frame = item
        if (
            args.simulate_deadline_overrun_frame
            and int(seq) == int(args.simulate_deadline_overrun_frame)
            and args.simulate_delay_ms > 0
        ):
            time.sleep(float(args.simulate_delay_ms) / 1000.0)
        analysis = analyze_frame(
            frame,
            config.camera.pixel_format,
            config.pipeline,
            roi_name=args.roi,
            draw_overlay_image=False,
        )
        ts_decision_ns = time.monotonic_ns()
        latency_ms = float(ts_decision_ns - ts_capture_ns) / 1e6
        result = build_frame_result(
            seq=seq,
            ts_capture_ns=ts_capture_ns,
            ts_decision_ns=ts_decision_ns,
            decision_result=analysis.decision,
            tilt_deg=analysis.tilt.tilt_deg,
            offset=analysis.offset,
            pipeline=config.pipeline,
            watchdog=watchdog,
        )
        writer_result.write(result)

        bbox = (
            (
                analysis.obj.center_x,
                analysis.obj.center_y,
                analysis.obj.width,
                analysis.obj.height,
                analysis.obj.angle_deg,
            )
            if analysis.obj is not None
            else None
        )
        failsafe = int(result.verdict) == int(Verdict.FAILSAFE)
        capture_request_id = 0
        if capture_control is not None:
            request_id = capture_control.read_request()
            if request_id and request_id != last_capture_request:
                capture_request_id = request_id
        job = WriterJob(
            seq=seq,
            ts_capture_ns=ts_capture_ns,
            ts_decision_ns=ts_decision_ns,
            latency_ms=latency_ms,
            verdict=int(result.verdict),
            reason=int(result.reason),
            reason_text="fail-safe deadline" if failsafe else analysis.decision.reason,
            tilt_deg=analysis.tilt.tilt_deg,
            offset=analysis.offset,
            lines=tuple(analysis.tilt.lines),
            bbox=bbox,
            frame=frame,
            state=watchdog.state,
            exposure_us=stats.exposure_us,
            gain=stats.gain,
            capture_request_id=capture_request_id,
        )
        writer_queue.put(job)
        if capture_request_id:
            last_capture_request = capture_request_id
        _publish_health(writer_result, watchdog, ring, writer_queue)
        processed += 1
        stats.processed = processed
        if args.frames > 0 and processed >= args.frames:
            stop_event.set()
            break


def watchdog_loop(
    config: Config,
    watchdog: Watchdog,
    stats: RunStats,
    writer_result: shm.ShmResultWriter,
    preview_writer: shm.ShmPreviewWriter,
    ring: BoundedDropQueue,
    writer_queue: BoundedDropQueue,
    stop_event: threading.Event,
) -> None:
    configure_thread(0, None, "watchdog")
    while not stop_event.is_set():
        now_ns = time.monotonic_ns()
        was_degraded = watchdog.degraded
        watchdog.check_stale(now_ns, int(stats.last_capture_ns))
        preview_writer.touch_heartbeat()
        _publish_health(writer_result, watchdog, ring, writer_queue)
        if watchdog.degraded and not was_degraded:
            print(f"rt: watchdog DEGRADED ({watchdog.reason})", flush=True)
        elif was_degraded and not watchdog.degraded:
            print("rt: watchdog pulih ke RUNNING", flush=True)
        stop_event.wait(0.1)


def fault_control_loop(
    control_path: str,
    fault_state: FaultState,
    stop_event: threading.Event,
) -> None:
    """Poll file JSON perintah fault R2; perintah dengan id sama diabaikan."""
    configure_thread(0, None, "fault-control")
    path = Path(control_path)
    last_id: str | None = None
    try:
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                last_id = existing.get("id")
    except (OSError, ValueError):
        last_id = None
    while not stop_event.is_set():
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    command_id = data.get("id")
                    if command_id != last_id:
                        last_id = command_id
                        kind = str(data.get("kind", ""))
                        if kind in ("camera_loss", "camera_timeout"):
                            fault_state.submit_camera(data)
                            print(
                                f"rt: FAULT queued {kind} id={command_id} "
                                f"duration_ms={data.get('duration_ms')} "
                                f"timeout_ms={data.get('timeout_ms')}",
                                flush=True,
                            )
                        elif kind == "writer_stall":
                            duration_ms = max(0.0, float(data.get("duration_ms", 3000.0)))
                            until_ns = time.monotonic_ns() + int(duration_ms * 1e6)
                            fault_state.set_writer_stall_until(until_ns)
                            print(
                                f"rt: FAULT writer_stall duration_ms={duration_ms:.0f} "
                                f"id={command_id}",
                                flush=True,
                            )
                        else:
                            print(
                                f"rt: FAULT tidak dikenal: {kind!r} id={command_id}",
                                flush=True,
                            )
        except (OSError, ValueError, TypeError):
            pass
        stop_event.wait(0.25)


def run_rt(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    data_dir = Path(args.data_dir) if args.data_dir else Path(config.data.dir)
    result_path = args.result_path or shm.result_path_from_env()
    preview_path = args.preview_path or shm.preview_path_from_env()
    capture_path = shm.capture_path_from_env()

    locked = try_mlockall()
    print(f"rt: mlockall {'ok' if locked else 'gagal (lanjut)'}", flush=True)
    cv2.setNumThreads(1)
    gc.collect()
    gc.freeze()
    gc.disable()
    print(f"rt: gc.freeze ok + gc.disable (frozen={gc.get_freeze_count()})", flush=True)

    writer_result = shm.ShmResultWriter(result_path)
    preview_writer = shm.ShmPreviewWriter(preview_path)
    capture_control = shm.CaptureControl(capture_path, reset=True)
    ring = BoundedDropQueue(config.rt.ring_depth)
    writer_queue = BoundedDropQueue(config.rt.writer_queue_depth)
    watchdog = Watchdog(
        deadline_ms=config.rt.deadline_ms,
        frame_timeout_ms=config.rt.frame_timeout_ms,
    )
    stats = RunStats()
    logger = DetectionLogger(
        data_dir, config.data.log_file, config.data.snapshot_dir, config.data.capture_dir
    )
    fault_state = FaultState() if args.fault_control_file else None
    writer = AsyncWriter(
        config,
        config.camera.pixel_format,
        args.roi,
        data_dir,
        preview_writer,
        writer_queue,
        logger=logger,
        fault_state=fault_state,
        capture_control=capture_control,
    )
    stop_event = threading.Event()
    writer_result.write_health(state=shm.RESULT_STATE_RUNNING)

    def _handle_signal(signum, _frame):
        print(f"rt: sinyal {signum}; berhenti rapi", flush=True)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    print(
        f"rt: start result={result_path} preview={preview_path} capture={capture_path} "
        f"data={data_dir} frames={args.frames} duration_s={args.duration_s} "
        f"deadline_ms={config.rt.deadline_ms} ring_depth={config.rt.ring_depth} "
        f"writer_queue_depth={config.rt.writer_queue_depth}",
        flush=True,
    )

    writer.start()
    capture_thread = threading.Thread(
        target=capture_loop,
        args=(config, args, ring, stats, stop_event, fault_state),
        name="capture",
        daemon=True,
    )
    geometry_thread = threading.Thread(
        target=geometry_loop,
        args=(
            config,
            args,
            ring,
            writer_queue,
            writer_result,
            watchdog,
            stats,
            stop_event,
            capture_control,
        ),
        name="geometry",
        daemon=True,
    )
    watchdog_thread = threading.Thread(
        target=watchdog_loop,
        args=(config, watchdog, stats, writer_result, preview_writer, ring, writer_queue, stop_event),
        name="watchdog",
        daemon=True,
    )
    capture_thread.start()
    geometry_thread.start()
    watchdog_thread.start()
    fault_thread = None
    if fault_state is not None and args.fault_control_file:
        print(f"rt: fault control file {args.fault_control_file}", flush=True)
        fault_thread = threading.Thread(
            target=fault_control_loop,
            args=(args.fault_control_file, fault_state, stop_event),
            name="fault-control",
            daemon=True,
        )
        fault_thread.start()

    try:
        if args.frames <= 0 and args.duration_s > 0:
            deadline = time.monotonic() + float(args.duration_s)
            while not stop_event.is_set() and time.monotonic() < deadline:
                stop_event.wait(0.05)
            stop_event.set()
        else:
            while not stop_event.is_set():
                stop_event.wait(0.1)
    finally:
        stop_event.set()

    capture_thread.join(timeout=4.0)
    geometry_thread.join(timeout=4.0)
    watchdog_thread.join(timeout=2.0)
    if fault_thread is not None:
        fault_thread.join(timeout=1.0)
    ring.close()
    writer_queue.close()
    writer.stop(timeout=5.0)
    _publish_health(writer_result, watchdog, ring, writer_queue)
    print(
        f"rt: selesai captured_seq={stats.captured_seq} processed={stats.processed} "
        f"logged={writer.logged} snapshots={writer.snapshots} captures={writer.captures} "
        f"ring_dropped={ring.dropped} writer_dropped={writer_queue.dropped} "
        f"deadline_misses={watchdog.deadline_misses} state={watchdog.state} "
        f"writer_errors={writer.errors}",
        flush=True,
    )
    capture_control.close()
    preview_writer.close()
    writer_result.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pallet_tilt.rt_app",
        description="Proses RT rujukan: capture, pipeline, decision, watchdog, writer async.",
    )
    parser.add_argument("--config", default=None)
    parser.add_argument("--frames", type=int, default=0, help="0 = tanpa batas")
    parser.add_argument("--duration-s", type=float, default=0.0, help="0 = tanpa batas waktu")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--result-path", default=None)
    parser.add_argument("--preview-path", default=None)
    parser.add_argument("--roi", choices=("top", "side"), default="top")
    parser.add_argument("--timeout-ms", type=int, default=1500)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--reconnect-delay", type=float, default=2.0)
    parser.add_argument("--simulate-deadline-overrun-frame", type=int, default=0)
    parser.add_argument("--simulate-delay-ms", type=float, default=0.0)
    parser.add_argument(
        "--fault-control-file",
        default=None,
        help="file JSON perintah fault R2 (camera_loss, camera_timeout, writer_stall)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_rt(args)
    except ConfigError as exc:
        print(f"rt: config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"rt: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
