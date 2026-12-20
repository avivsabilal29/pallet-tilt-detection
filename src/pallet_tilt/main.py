"""CLI aplikasi referensi pallet-tilt: capture kamera dan analyze citra (S2)."""

from __future__ import annotations

import argparse
import math
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from . import camera as camera_mod
from . import detect, geometry, overlay, preprocess, shm
from .config import Config, ConfigError, PipelineConfig, load_config
from .decision import Decision, Verdict, evaluate, reason_code
from .detect import ObjectDetection, TiltDetection
from .logging_store import DetectionLogger


@dataclass(frozen=True)
class AnalysisResult:
    decision: Decision
    tilt: TiltDetection
    obj: ObjectDetection | None
    offset: tuple[float, float] | None
    overlay: np.ndarray
    roi: tuple[int, int, int, int]


def analyze_frame(
    frame: np.ndarray,
    pixel_format: str,
    pipeline: PipelineConfig,
    roi_name: str = "top",
) -> AnalysisResult:
    """Jalankan preprocess, deteksi, geometri, decision, dan overlay untuk satu frame."""
    roi = pipeline.roi_top if roi_name == "top" else pipeline.roi_side
    roi_frame = preprocess.crop_roi(frame, roi)
    gray = preprocess.to_gray(roi_frame, pixel_format)
    tilt = detect.detect_tilt(gray)
    obj = detect.detect_object(gray)

    offset = None
    if obj is not None:
        reference = geometry.default_reference_center(roi)
        offset = geometry.measure_offset(obj, reference)

    decision_result = evaluate(tilt.tilt_deg, offset, pipeline)
    bbox = (
        (obj.center_x, obj.center_y, obj.width, obj.height, obj.angle_deg)
        if obj is not None
        else None
    )
    overlay_img = overlay.draw_overlay(
        preprocess.to_bgr(roi_frame, pixel_format),
        verdict=decision_result.verdict,
        tilt_deg=tilt.tilt_deg,
        offset=offset,
        lines=tilt.lines,
        bbox=bbox,
    )
    return AnalysisResult(
        decision=decision_result,
        tilt=tilt,
        obj=obj,
        offset=offset,
        overlay=overlay_img,
        roi=tuple(roi),
    )


def build_record(
    result: AnalysisResult,
    seq: int,
    exposure_us: float | None,
    gain: int | None,
    snapshot: Path | None = None,
) -> dict:
    return {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "seq": int(seq),
        "result": result.decision.result,
        "reason": result.decision.reason,
        "verdict": int(result.decision.verdict),
        "tilt_deg": result.decision.tilt_deg,
        "offset_x_px": result.decision.offset_x_px,
        "offset_y_px": result.decision.offset_y_px,
        "exposure_us": exposure_us,
        "gain": gain,
        "roi": list(result.roi),
        "snapshot": str(snapshot) if snapshot is not None else None,
    }


def _log_result(
    args: argparse.Namespace,
    cfg: Config,
    result: AnalysisResult,
    exposure_us: float | None,
    gain: int | None,
) -> tuple[Path, Path | None]:
    logger = DetectionLogger(
        args.data_dir or cfg.data.dir,
        cfg.data.log_file,
        cfg.data.snapshot_dir,
    )
    snapshot = None
    if result.decision.verdict == Verdict.NG:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot = logger.save_snapshot(result.overlay, args.seq, stamp=stamp)
    record = build_record(result, args.seq, exposure_us, gain, snapshot=snapshot)
    log_path = logger.log(record)
    return log_path, snapshot


def _print_result(prefix: str, result: AnalysisResult) -> None:
    print(
        f"{prefix}: result={result.decision.result} "
        f"tilt_deg={result.decision.tilt_deg} "
        f"offset_x_px={result.decision.offset_x_px} "
        f"offset_y_px={result.decision.offset_y_px} "
        f"reason={result.decision.reason}",
        flush=True,
    )


def cmd_capture(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    out_path = (
        Path(args.out) if args.out else Path(cfg.data.dir) / "captures" / "sample.png"
    )

    cam = camera_mod.open_camera(retries=args.retries, delay=args.delay)
    settings: dict = {}
    frame: np.ndarray | None = None
    try:
        if args.mode == "commissioning":
            settings = camera_mod.configure_commissioning(cam, cfg)
        else:
            settings = camera_mod.apply_runtime_locks(cam, cfg)
        camera_mod.start_grabbing(cam)
        frame_count = max(1, int(args.frames))
        for _ in range(frame_count):
            frame = camera_mod.grab_one(cam, timeout_ms=args.timeout_ms)
        camera_mod.stop_grabbing(cam)
        settings.update(camera_mod.read_settings(cam))
    finally:
        camera_mod.close_camera(cam)

    if frame is None:
        print("capture: tidak ada frame", file=sys.stderr)
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    bgr = preprocess.to_bgr(frame, cfg.camera.pixel_format)
    if not cv2.imwrite(str(out_path), bgr):
        print(f"capture: gagal menulis {out_path}", file=sys.stderr)
        return 1
    check = cv2.imread(str(out_path), cv2.IMREAD_UNCHANGED)
    if check is None or check.shape[:2] != frame.shape[:2]:
        print(f"capture: PNG tidak valid di {out_path}", file=sys.stderr)
        return 1
    print(
        f"capture: frames={args.frames} out={out_path} "
        f"size={check.shape[1]}x{check.shape[0]} "
        f"exposure_us={settings.get('exposure_us')} gain={settings.get('gain')} "
        f"trigger={settings.get('trigger_mode')}/{settings.get('trigger_source')}",
        flush=True,
    )

    result = analyze_frame(frame, cfg.camera.pixel_format, cfg.pipeline, roi_name=args.roi)
    _print_result("analysis", result)
    log_path, snapshot = _log_result(
        args, cfg, result, settings.get("exposure_us"), settings.get("gain")
    )
    print(f"log: {log_path}", flush=True)
    if snapshot is not None:
        print(f"snapshot: {snapshot}", flush=True)
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    image = cv2.imread(str(args.image), cv2.IMREAD_UNCHANGED)
    if image is None:
        print(f"analyze: gagal membaca gambar {args.image}", file=sys.stderr)
        return 1

    if args.pixel_format in ("BGR", "BGR8"):
        frame = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    elif args.pixel_format == "Mono8":
        frame = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    else:  # BayerRG8
        if image.ndim != 2:
            print("analyze: gambar harus 2D untuk pixel format BayerRG8", file=sys.stderr)
            return 1
        frame = image

    result = analyze_frame(frame, args.pixel_format, cfg.pipeline, roi_name=args.roi)
    _print_result("analysis", result)
    log_path, snapshot = _log_result(args, cfg, result, None, None)
    print(f"log: {log_path}", flush=True)
    if snapshot is not None:
        print(f"snapshot: {snapshot}", flush=True)
    return 0


def _frame_result_for(
    analysis: AnalysisResult,
    seq: int,
    ts_capture_ns: int,
    ts_decision_ns: int,
    pipeline: PipelineConfig,
) -> shm.FrameResultV1:
    decision_result = analysis.decision
    tilt = (
        float(decision_result.tilt_deg)
        if decision_result.tilt_deg is not None
        else float("nan")
    )
    offset_x = (
        float(decision_result.offset_x_px)
        if decision_result.offset_x_px is not None
        else float("nan")
    )
    offset_y = (
        float(decision_result.offset_y_px)
        if decision_result.offset_y_px is not None
        else float("nan")
    )
    return shm.FrameResultV1(
        version=shm.FRAME_RESULT_VERSION,
        seq=int(seq),
        ts_capture_ns=int(ts_capture_ns),
        ts_decision_ns=int(ts_decision_ns),
        tilt_deg=tilt,
        offset_x_px=offset_x,
        offset_y_px=offset_y,
        verdict=int(decision_result.verdict),
        reason=int(reason_code(decision_result, pipeline)),
        latency_ms=float(ts_decision_ns - ts_capture_ns) / 1e6,
    )


def cmd_rt(args: argparse.Namespace) -> int:
    """Loop RT referensi: kamera, pipeline, tulis FrameResult v1 dan preview JPEG."""
    cfg = load_config(args.config)
    result_path = args.result_path or shm.result_path_from_env()
    preview_path = args.preview_path or shm.preview_path_from_env()
    writer_result = shm.ShmResultWriter(result_path)
    writer_preview = shm.ShmPreviewWriter(preview_path)
    seq = 0
    processed = 0
    print(
        f"rt: start result={result_path} preview={preview_path} "
        f"max_frames={args.frames}",
        flush=True,
    )
    try:
        while args.frames <= 0 or processed < args.frames:
            writer_preview.touch_heartbeat()
            cam = None
            try:
                cam = camera_mod.open_camera(retries=args.retries, delay=args.delay)
                settings = camera_mod.apply_runtime_locks(cam, cfg)
                camera_mod.start_grabbing(cam)
                print(
                    f"rt: camera ready exposure_us={settings.get('exposure_us')} "
                    f"gain={settings.get('gain')} "
                    f"trigger={settings.get('trigger_mode')}/{settings.get('trigger_source')}",
                    flush=True,
                )
                camera_mod.trigger_software(cam)
                frame = camera_mod.retrieve_one(cam, timeout_ms=args.timeout_ms)
                ts_capture_ns = time.monotonic_ns()
                while args.frames <= 0 or processed < args.frames:
                    seq += 1
                    # Overlap eksposur frame berikutnya dengan pipeline frame sekarang.
                    camera_mod.trigger_software(cam)
                    analysis = analyze_frame(
                        frame,
                        cfg.camera.pixel_format,
                        cfg.pipeline,
                        roi_name=args.roi,
                    )
                    ts_decision_ns = time.monotonic_ns()
                    writer_result.write(
                        _frame_result_for(
                            analysis, seq, ts_capture_ns, ts_decision_ns, cfg.pipeline
                        )
                    )
                    preview_ts_ns = time.monotonic_ns()
                    width, height = cfg.hmi.preview_size
                    preview_img = cv2.resize(
                        analysis.overlay,
                        (int(width), int(height)),
                        interpolation=cv2.INTER_AREA,
                    )
                    ok, buffer = cv2.imencode(
                        ".jpg",
                        preview_img,
                        [cv2.IMWRITE_JPEG_QUALITY, int(cfg.hmi.jpeg_quality)],
                    )
                    if ok:
                        writer_preview.write(seq, preview_ts_ns, buffer.tobytes())
                    processed += 1
                    if args.frames > 0 and processed >= args.frames:
                        break
                    frame = camera_mod.retrieve_one(cam, timeout_ms=args.timeout_ms)
                    ts_capture_ns = time.monotonic_ns()
            except (camera_mod.CameraError, camera_mod.CameraTimeout) as exc:
                print(
                    f"rt: camera error: {exc}; reconnect in {args.reconnect_delay:.1f}s",
                    flush=True,
                )
                writer_preview.touch_heartbeat()
                time.sleep(max(0.1, float(args.reconnect_delay)))
            finally:
                if cam is not None:
                    camera_mod.close_camera(cam)
        print(f"rt: selesai frames={processed} seq={seq}", flush=True)
        return 0
    except KeyboardInterrupt:
        print("rt: dihentikan", flush=True)
        return 0
    finally:
        writer_result.close()
        writer_preview.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pallet_tilt.main",
        description="Aplikasi referensi pallet-tilt (S2): capture kamera dan analyze citra.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    capture = sub.add_parser("capture", help="grab kamera, simpan PNG, analisis, tulis log")
    capture.add_argument("--config", default=None, help="path YAML (default APP_CONFIG)")
    capture.add_argument("--out", default=None, help="path PNG keluaran")
    capture.add_argument("--frames", type=int, default=1)
    capture.add_argument("--mode", choices=("locked", "commissioning"), default="locked")
    capture.add_argument("--roi", choices=("top", "side"), default="top")
    capture.add_argument("--data-dir", default=None)
    capture.add_argument("--seq", type=int, default=1)
    capture.add_argument("--timeout-ms", type=int, default=3000)
    capture.add_argument("--retries", type=int, default=20)
    capture.add_argument("--delay", type=float, default=2.0)
    capture.set_defaults(func=cmd_capture)

    analyze = sub.add_parser("analyze", help="analisis file gambar yang sudah ada")
    analyze.add_argument("--image", required=True, help="path gambar input")
    analyze.add_argument("--pixel-format", choices=("BGR8", "Mono8", "BayerRG8"), default="BGR8")
    analyze.add_argument("--roi", choices=("top", "side"), default="top")
    analyze.add_argument("--config", default=None)
    analyze.add_argument("--data-dir", default=None)
    analyze.add_argument("--seq", type=int, default=1)
    analyze.set_defaults(func=cmd_analyze)

    rt = sub.add_parser("rt", help="loop RT: capture, analisis, shared memory, preview JPEG")
    rt.add_argument("--config", default=None)
    rt.add_argument("--roi", choices=("top", "side"), default="top")
    rt.add_argument("--frames", type=int, default=0, help="0 = tanpa batas")
    rt.add_argument("--timeout-ms", type=int, default=1500)
    rt.add_argument("--retries", type=int, default=5)
    rt.add_argument("--delay", type=float, default=1.0)
    rt.add_argument("--reconnect-delay", type=float, default=2.0)
    rt.add_argument("--result-path", default=None)
    rt.add_argument("--preview-path", default=None)
    rt.set_defaults(func=cmd_rt)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except camera_mod.CameraError as exc:
        print(f"camera error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
