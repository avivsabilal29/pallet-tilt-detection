"""Loader dan validasi konfigurasi pallet-tilt (configs/default.yaml)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

SENSOR_WIDTH = 1920
SENSOR_HEIGHT = 1200
SUPPORTED_PIXEL_FORMATS = frozenset(
    {
        "Mono8",
        "BayerRG8",
        "BayerRG12",
        "BayerRG12Packed",
        "YUV422Packed",
        "YUV422_YUYV_Packed",
    }
)
TRIGGER_MODES = frozenset({"On", "Off"})
TRIGGER_SOURCES = frozenset({"Software", "Line1", "Line3", "Action1"})
TRIGGER_ACTIVATIONS = frozenset({"RisingEdge", "FallingEdge", "AnyEdge", "LevelHigh", "LevelLow"})
AUTO_PROFILES = frozenset({"GainMinimum", "ExposureMinimum"})
LIGHT_SOURCE_PRESETS = frozenset({"Off", "Custom", "Daylight", "Tungsten", "Daylight6500K"})
WHITE_BALANCE_MODES = frozenset({"Off", "Once", "Continuous"})


class ConfigError(ValueError):
    """Konfigurasi tidak valid."""


@dataclass(frozen=True)
class TriggerConfig:
    mode: str
    source: str
    activation: str
    delay_us: float


@dataclass(frozen=True)
class CommissioningConfig:
    auto_target_value: int
    exposure_us_range: tuple[float, float]
    gain_max: int
    profile: str


@dataclass(frozen=True)
class RuntimeLocks:
    exposure_us: float
    gain_raw: int
    white_balance: str
    light_source: str
    saturation: float


@dataclass(frozen=True)
class CameraConfig:
    pixel_format: str
    fps_cap: float
    trigger: TriggerConfig
    commissioning: CommissioningConfig
    runtime_locks: RuntimeLocks


@dataclass(frozen=True)
class PipelineConfig:
    roi_top: tuple[int, int, int, int]
    roi_side: tuple[int, int, int, int]
    max_tilt_deg: float
    max_offset_px: float


@dataclass(frozen=True)
class RtConfig:
    ring_depth: int
    deadline_ms: float
    cpu_capture: int
    cpu_geometry: int
    writer_queue_depth: int
    frame_timeout_ms: float


@dataclass(frozen=True)
class HmiConfig:
    port: int
    pull_interval_ms: float
    preview_size: tuple[int, int]
    jpeg_quality: int


@dataclass(frozen=True)
class DataConfig:
    dir: str
    log_file: str
    snapshot_dir: str
    capture_dir: str = "captures"
    profile_dir: str = "camera"


@dataclass(frozen=True)
class Config:
    camera: CameraConfig
    pipeline: PipelineConfig
    rt: RtConfig
    hmi: HmiConfig
    data: DataConfig
    source_path: str


def _mapping(value: Any, ctx: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{ctx} harus berupa mapping")
    return value


def _get(mapping: dict[str, Any], key: str, ctx: str) -> Any:
    if key not in mapping:
        raise ConfigError(f"{ctx}.{key} wajib ada")
    return mapping[key]


def _as_str(value: Any, ctx: str, allowed: frozenset[str] | None = None) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{ctx} harus string tidak kosong")
    if allowed is not None and value not in allowed:
        raise ConfigError(f"{ctx}={value!r} tidak didukung; pilihan {sorted(allowed)}")
    return value


def _as_int(value: Any, ctx: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{ctx} harus integer")
    return int(value)


def _as_float(value: Any, ctx: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{ctx} harus angka")
    return float(value)


def _as_int_pair(value: Any, ctx: str) -> tuple[int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError(f"{ctx} harus dua nilai integer")
    return _as_int(value[0], f"{ctx}[0]"), _as_int(value[1], f"{ctx}[1]")


def _as_float_pair(value: Any, ctx: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError(f"{ctx} harus dua nilai angka")
    return _as_float(value[0], f"{ctx}[0]"), _as_float(value[1], f"{ctx}[1]")


def _parse_roi(value: Any, ctx: str) -> tuple[int, int, int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ConfigError(f"{ctx} harus [x, y, w, h]")
    x, y, w, h = (_as_int(v, f"{ctx}[{i}]") for i, v in enumerate(value))
    if w <= 0 or h <= 0:
        raise ConfigError(f"{ctx} width/height harus > 0")
    if x < 0 or y < 0 or x + w > SENSOR_WIDTH or y + h > SENSOR_HEIGHT:
        raise ConfigError(
            f"{ctx}={[x, y, w, h]} di luar frame {SENSOR_WIDTH}x{SENSOR_HEIGHT}"
        )
    return x, y, w, h


def _parse_camera(raw: Any) -> CameraConfig:
    cam = _mapping(raw, "camera")
    pixel_format = _as_str(
        _get(cam, "pixel_format", "camera"), "camera.pixel_format", SUPPORTED_PIXEL_FORMATS
    )
    fps_cap = _as_float(_get(cam, "fps_cap", "camera"), "camera.fps_cap")
    if not (0 < fps_cap <= 1000):
        raise ConfigError("camera.fps_cap harus > 0 dan <= 1000")

    trig_raw = _mapping(_get(cam, "trigger", "camera"), "camera.trigger")
    trigger = TriggerConfig(
        mode=_as_str(_get(trig_raw, "mode", "camera.trigger"), "camera.trigger.mode", TRIGGER_MODES),
        source=_as_str(
            _get(trig_raw, "source", "camera.trigger"), "camera.trigger.source", TRIGGER_SOURCES
        ),
        activation=_as_str(
            _get(trig_raw, "activation", "camera.trigger"),
            "camera.trigger.activation",
            TRIGGER_ACTIVATIONS,
        ),
        delay_us=_as_float(_get(trig_raw, "delay_us", "camera.trigger"), "camera.trigger.delay_us"),
    )
    if trigger.delay_us < 0:
        raise ConfigError("camera.trigger.delay_us harus >= 0")

    comm_raw = _mapping(_get(cam, "commissioning", "camera"), "camera.commissioning")
    target = _as_int(
        _get(comm_raw, "auto_target_value", "camera.commissioning"),
        "camera.commissioning.auto_target_value",
    )
    if not (50 <= target <= 205):
        raise ConfigError("camera.commissioning.auto_target_value harus 50..205")
    exp_low, exp_high = _as_float_pair(
        _get(comm_raw, "exposure_us_range", "camera.commissioning"),
        "camera.commissioning.exposure_us_range",
    )
    if exp_low <= 0 or exp_low > exp_high:
        raise ConfigError("camera.commissioning.exposure_us_range harus 0 < low <= high")
    gain_max = _as_int(
        _get(comm_raw, "gain_max", "camera.commissioning"), "camera.commissioning.gain_max"
    )
    if not (0 <= gain_max <= 360):
        raise ConfigError("camera.commissioning.gain_max harus 0..360")
    profile = _as_str(
        _get(comm_raw, "profile", "camera.commissioning"),
        "camera.commissioning.profile",
        AUTO_PROFILES,
    )
    commissioning = CommissioningConfig(
        auto_target_value=target,
        exposure_us_range=(exp_low, exp_high),
        gain_max=gain_max,
        profile=profile,
    )

    locks_raw = _mapping(_get(cam, "runtime_locks", "camera"), "camera.runtime_locks")
    exposure_us = _as_float(
        _get(locks_raw, "exposure_us", "camera.runtime_locks"), "camera.runtime_locks.exposure_us"
    )
    if exposure_us <= 0:
        raise ConfigError("camera.runtime_locks.exposure_us harus > 0")
    gain_raw = _as_int(
        _get(locks_raw, "gain_raw", "camera.runtime_locks"), "camera.runtime_locks.gain_raw"
    )
    if not (0 <= gain_raw <= 360):
        raise ConfigError("camera.runtime_locks.gain_raw harus 0..360")
    white_balance = _as_str(
        _get(locks_raw, "white_balance", "camera.runtime_locks"),
        "camera.runtime_locks.white_balance",
        WHITE_BALANCE_MODES,
    )
    light_source = _as_str(
        _get(locks_raw, "light_source", "camera.runtime_locks"),
        "camera.runtime_locks.light_source",
        LIGHT_SOURCE_PRESETS,
    )
    saturation = _as_float(
        _get(locks_raw, "saturation", "camera.runtime_locks"),
        "camera.runtime_locks.saturation",
    )
    if not (0.0 <= saturation <= 2.0):
        raise ConfigError("camera.runtime_locks.saturation harus 0..2")
    runtime_locks = RuntimeLocks(
        exposure_us=exposure_us, gain_raw=gain_raw, white_balance=white_balance,
        light_source=light_source, saturation=saturation,
    )

    return CameraConfig(
        pixel_format=pixel_format,
        fps_cap=fps_cap,
        trigger=trigger,
        commissioning=commissioning,
        runtime_locks=runtime_locks,
    )


def _parse_pipeline(raw: Any) -> PipelineConfig:
    pipe = _mapping(raw, "pipeline")
    roi_top = _parse_roi(_get(pipe, "roi_top", "pipeline"), "pipeline.roi_top")
    roi_side = _parse_roi(_get(pipe, "roi_side", "pipeline"), "pipeline.roi_side")
    max_tilt = _as_float(_get(pipe, "max_tilt_deg", "pipeline"), "pipeline.max_tilt_deg")
    max_offset = _as_float(_get(pipe, "max_offset_px", "pipeline"), "pipeline.max_offset_px")
    if not (0 < max_tilt <= 45):
        raise ConfigError("pipeline.max_tilt_deg harus > 0 dan <= 45")
    if max_offset <= 0:
        raise ConfigError("pipeline.max_offset_px harus > 0")
    return PipelineConfig(
        roi_top=roi_top,
        roi_side=roi_side,
        max_tilt_deg=max_tilt,
        max_offset_px=max_offset,
    )


def _parse_rt(raw: Any) -> RtConfig:
    rt = _mapping(raw, "rt")
    ring_depth = _as_int(_get(rt, "ring_depth", "rt"), "rt.ring_depth")
    if ring_depth < 1:
        raise ConfigError("rt.ring_depth harus >= 1")
    deadline_ms = _as_float(_get(rt, "deadline_ms", "rt"), "rt.deadline_ms")
    if deadline_ms <= 0:
        raise ConfigError("rt.deadline_ms harus > 0")
    cpu_capture = _as_int(_get(rt, "cpu_capture", "rt"), "rt.cpu_capture")
    cpu_geometry = _as_int(_get(rt, "cpu_geometry", "rt"), "rt.cpu_geometry")
    if cpu_capture < 0 or cpu_geometry < 0:
        raise ConfigError("rt.cpu_capture dan rt.cpu_geometry harus >= 0")
    writer_queue_depth = _as_int(
        _get(rt, "writer_queue_depth", "rt"), "rt.writer_queue_depth"
    )
    if writer_queue_depth < 1:
        raise ConfigError("rt.writer_queue_depth harus >= 1")
    frame_timeout_ms = _as_float(_get(rt, "frame_timeout_ms", "rt"), "rt.frame_timeout_ms")
    if frame_timeout_ms <= 0:
        raise ConfigError("rt.frame_timeout_ms harus > 0")
    return RtConfig(
        ring_depth=ring_depth,
        deadline_ms=deadline_ms,
        cpu_capture=cpu_capture,
        cpu_geometry=cpu_geometry,
        writer_queue_depth=writer_queue_depth,
        frame_timeout_ms=frame_timeout_ms,
    )


def _parse_hmi(raw: Any) -> HmiConfig:
    hmi = _mapping(raw, "hmi")
    port = _as_int(_get(hmi, "port", "hmi"), "hmi.port")
    if not (1 <= port <= 65535):
        raise ConfigError("hmi.port harus 1..65535")
    pull_ms = _as_float(_get(hmi, "pull_interval_ms", "hmi"), "hmi.pull_interval_ms")
    if pull_ms <= 0:
        raise ConfigError("hmi.pull_interval_ms harus > 0")
    preview = _as_int_pair(_get(hmi, "preview_size", "hmi"), "hmi.preview_size")
    if preview[0] <= 0 or preview[1] <= 0:
        raise ConfigError("hmi.preview_size harus dua nilai > 0")
    if "jpeg_quality" in hmi:
        jpeg_quality = _as_int(hmi["jpeg_quality"], "hmi.jpeg_quality")
    else:
        jpeg_quality = 80
    if not (1 <= jpeg_quality <= 100):
        raise ConfigError("hmi.jpeg_quality harus 1..100")
    return HmiConfig(
        port=port,
        pull_interval_ms=pull_ms,
        preview_size=preview,
        jpeg_quality=jpeg_quality,
    )


def _parse_data(raw: Any) -> DataConfig:
    data = _mapping(raw, "data")
    capture_dir = (
        _as_str(data["capture_dir"], "data.capture_dir")
        if "capture_dir" in data
        else "captures"
    )
    profile_dir = (
        _as_str(data["profile_dir"], "data.profile_dir")
        if "profile_dir" in data
        else "camera"
    )
    profile_path = Path(profile_dir)
    if profile_path.is_absolute() or ".." in profile_path.parts:
        raise ConfigError("data.profile_dir harus subdirektori relatif data.dir")
    return DataConfig(
        dir=_as_str(_get(data, "dir", "data"), "data.dir"),
        log_file=_as_str(_get(data, "log_file", "data"), "data.log_file"),
        snapshot_dir=_as_str(_get(data, "snapshot_dir", "data"), "data.snapshot_dir"),
        capture_dir=capture_dir,
        profile_dir=profile_dir,
    )


def load_config(path: str | Path | None = None) -> Config:
    """Muat dan validasi config YAML. Default path dari env APP_CONFIG atau configs/default.yaml."""
    chosen = Path(path) if path is not None else Path(os.environ.get("APP_CONFIG", "configs/default.yaml"))
    if not chosen.is_file():
        raise ConfigError(f"file config tidak ditemukan: {chosen}")
    try:
        raw = yaml.safe_load(chosen.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"YAML tidak valid ({chosen}): {exc}") from exc
    root = _mapping(raw, "config")
    return Config(
        camera=_parse_camera(_get(root, "camera", "config")),
        pipeline=_parse_pipeline(_get(root, "pipeline", "config")),
        rt=_parse_rt(_get(root, "rt", "config")),
        hmi=_parse_hmi(_get(root, "hmi", "config")),
        data=_parse_data(_get(root, "data", "config")),
        source_path=str(chosen),
    )
