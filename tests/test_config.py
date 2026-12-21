"""Unit test loader dan validasi config."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from pallet_tilt.config import ConfigError, load_config

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"


def _load_modified(tmp_path: Path, mutate):
    data = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))
    mutate(data)
    target = tmp_path / "config.yaml"
    target.write_text(yaml.safe_dump(data), encoding="utf-8")
    return load_config(target)


def test_load_default_config():
    cfg = load_config(DEFAULT_PATH)
    assert cfg.camera.pixel_format == "BayerRG8"
    assert cfg.camera.fps_cap == 25.0
    assert cfg.camera.trigger.mode == "Off"
    assert cfg.camera.trigger.source == "Software"
    assert cfg.camera.trigger.activation == "RisingEdge"
    assert cfg.camera.trigger.delay_us == 10.0
    assert cfg.camera.commissioning.auto_target_value == 110
    assert cfg.camera.commissioning.exposure_us_range == (200.0, 38000.0)
    assert cfg.camera.commissioning.gain_max == 360
    assert cfg.camera.commissioning.profile == "GainMinimum"
    assert cfg.camera.runtime_locks.exposure_us == 38000.0
    assert cfg.camera.runtime_locks.gain_raw == 238
    assert cfg.camera.runtime_locks.white_balance == "Off"
    assert cfg.camera.runtime_locks.light_source == "Daylight6500K"
    assert cfg.camera.runtime_locks.saturation == 0.75
    assert cfg.pipeline.roi_top == (0, 0, 1920, 1200)
    assert cfg.pipeline.roi_side == (0, 0, 1920, 1200)
    assert cfg.pipeline.max_tilt_deg == 1.0
    assert cfg.pipeline.max_offset_px == 20.0
    assert cfg.rt.ring_depth == 2
    assert cfg.rt.deadline_ms == 40.0
    assert (cfg.rt.cpu_capture, cfg.rt.cpu_geometry) == (2, 3)
    assert cfg.rt.writer_queue_depth == 8
    assert cfg.rt.frame_timeout_ms == 2000.0
    assert cfg.hmi.port == 8080
    assert cfg.hmi.pull_interval_ms == 66.0
    assert cfg.hmi.preview_size == (960, 600)
    assert cfg.hmi.jpeg_quality == 80
    assert cfg.data.dir == "/app/data"
    assert cfg.data.log_file == "logs/detections.jsonl"
    assert cfg.data.snapshot_dir == "snapshots"
    assert cfg.data.capture_dir == "captures"


@pytest.mark.parametrize("bad_target", [40, 205 + 1, 10])
def test_invalid_auto_target(tmp_path, bad_target):
    def mutate(data):
        data["camera"]["commissioning"]["auto_target_value"] = bad_target

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate)


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [("max_tilt_deg", 0.0), ("max_tilt_deg", -1.0), ("max_offset_px", 0.0), ("max_offset_px", -5.0)],
)
def test_invalid_threshold(tmp_path, field, bad_value):
    def mutate(data):
        data["pipeline"][field] = bad_value

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate)


@pytest.mark.parametrize(
    ("field", "bad_roi"),
    [
        ("roi_top", [1900, 0, 100, 100]),
        ("roi_top", [-1, 0, 100, 100]),
        ("roi_side", [0, 1100, 100, 200]),
        ("roi_side", [0, 0, 0, 200]),
    ],
)
def test_invalid_roi(tmp_path, field, bad_roi):
    def mutate(data):
        data["pipeline"][field] = bad_roi

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate)


def test_invalid_pixel_format(tmp_path):
    def mutate(data):
        data["camera"]["pixel_format"] = "RGB8"

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate)


def test_invalid_trigger_source(tmp_path):
    def mutate(data):
        data["camera"]["trigger"]["source"] = "Line9"

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate)


def test_missing_key(tmp_path):
    def mutate(data):
        del data["camera"]["pixel_format"]

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate)


def test_invalid_rt_and_hmi(tmp_path):
    for mutate_rt in (
        lambda data: data["rt"].__setitem__("ring_depth", 0),
        lambda data: data["rt"].__setitem__("writer_queue_depth", 0),
        lambda data: data["rt"].__setitem__("frame_timeout_ms", 0),
    ):
        with pytest.raises(ConfigError):
            _load_modified(tmp_path, mutate_rt)

    def mutate_port(data):
        data["hmi"]["port"] = 70000

    with pytest.raises(ConfigError):
        _load_modified(tmp_path, mutate_port)


def test_invalid_jpeg_quality(tmp_path):
    for bad in (0, 101):
        def mutate(data, bad=bad):
            data["hmi"]["jpeg_quality"] = bad

        with pytest.raises(ConfigError):
            _load_modified(tmp_path, mutate)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "tidak_ada.yaml")
