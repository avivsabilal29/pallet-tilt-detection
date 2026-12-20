"""Test integrasi ringan kamera GigE: enumerate dan grab satu frame lewat wrapper S2."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pypylon")

from pallet_tilt import camera  # noqa: E402
from pallet_tilt.config import load_config  # noqa: E402

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.yaml"


def test_camera_enumerate_and_grab_one_frame():
    infos = camera.enumerate_devices(retries=2, delay=0.5)
    if not infos:
        pytest.skip("kamera GigE tidak terhubung")

    cfg = load_config(DEFAULT_PATH)
    cam = camera.open_camera(retries=2, delay=0.5)
    try:
        settings = camera.apply_runtime_locks(cam, cfg)
        assert settings["pixel_format"] == cfg.camera.pixel_format
        assert settings["trigger_mode"] == cfg.camera.trigger.mode
        assert settings["trigger_source"] == cfg.camera.trigger.source

        camera.start_grabbing(cam)
        frame = camera.grab_one(cam, timeout_ms=5000)
        assert frame.ndim == 2
        assert frame.dtype.name == "uint8"
        height = int(settings["height"])
        width = int(settings["width"])
        assert frame.shape == (height, width)
    finally:
        camera.close_camera(cam)
