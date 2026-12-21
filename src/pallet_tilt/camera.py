"""Wrapper pypylon untuk kamera Basler acA1920-40gc (fase Python S2)."""

from __future__ import annotations

import time

import numpy as np
from pypylon import pylon

from .config import Config

MAX_NUM_BUFFER = 20


class CameraError(RuntimeError):
    """Kamera tidak bisa dibuka atau grab gagal."""


class CameraTimeout(CameraError):
    """Tidak ada frame dalam batas waktu."""


def enumerate_devices(retries: int = 15, delay: float = 2.0) -> list:
    factory = pylon.TlFactory.GetInstance()
    attempts = max(1, int(retries))
    for attempt in range(1, attempts + 1):
        with factory.TransportLayer(pylon.BaslerGigEDeviceClass) as gige:
            infos = list(gige.EnumerateAllDevices())
        if infos:
            return infos
        if attempt < attempts:
            time.sleep(delay)
    return []


def open_camera(retries: int = 20, delay: float = 2.0):
    """Enumerate lewat GigE transport layer lalu buka kamera pertama."""
    factory = pylon.TlFactory.GetInstance()
    attempts = max(1, int(retries))
    for attempt in range(1, attempts + 1):
        try:
            with factory.TransportLayer(pylon.BaslerGigEDeviceClass) as gige:
                infos = list(gige.EnumerateAllDevices())
            if infos:
                camera = pylon.InstantCamera(factory.CreateDevice(infos[0]))
                try:
                    camera.Open()
                    return camera
                except Exception:
                    close_camera(camera)
        except Exception:
            pass
        if attempt < attempts:
            time.sleep(delay)
    raise CameraError("tidak ada kamera GigE yang bisa dibuka; cek link dan IP kamera")


def close_camera(camera) -> None:
    if camera is None:
        return
    try:
        camera.StopGrabbing()
    except Exception:
        pass
    try:
        camera.Close()
    except Exception:
        pass
    try:
        camera.DestroyDevice()
    except Exception:
        pass


def reconnect_camera(camera, retries: int = 20, delay: float = 2.0):
    close_camera(camera)
    time.sleep(1.0)
    return open_camera(retries=retries, delay=delay)


def _try_value(owner, name: str, value) -> bool:
    try:
        getattr(owner, name).Value = value
        return True
    except Exception:
        return False


def _apply_common(camera, config: Config) -> None:
    cfg = config.camera
    try:
        current = camera.PixelFormat.Value
    except Exception:
        current = None
    if current != cfg.pixel_format:
        if not camera.PixelFormat.TrySetValue(cfg.pixel_format):
            raise CameraError(f"pixel format {cfg.pixel_format!r} tidak didukung kamera")

    try:
        camera.MaxNumBuffer.TrySetValue(MAX_NUM_BUFFER)
    except Exception:
        pass

    if cfg.fps_cap:
        try:
            camera.AcquisitionFrameRateEnable.Value = True
            camera.AcquisitionFrameRateAbs.Value = float(cfg.fps_cap)
        except Exception:
            pass

    trigger = cfg.trigger
    if not _try_value(camera, "TriggerMode", trigger.mode):
        raise CameraError(f"gagal set TriggerMode={trigger.mode}")
    if trigger.mode == "On":
        if not _try_value(camera, "TriggerSource", trigger.source):
            raise CameraError(f"gagal set TriggerSource={trigger.source}")
        _try_value(camera, "TriggerActivation", trigger.activation)
        try:
            camera.TriggerDelayAbs.Value = float(trigger.delay_us)
        except Exception:
            pass


def read_settings(camera) -> dict:
    out: dict = {}
    try:
        out["exposure_us"] = round(float(camera.ExposureTimeAbs.Value), 1)
    except Exception:
        out["exposure_us"] = None
    try:
        out["gain"] = int(camera.GainRaw.Value)
    except Exception:
        out["gain"] = None
    try:
        out["pixel_format"] = str(camera.PixelFormat.Value)
    except Exception:
        out["pixel_format"] = None
    try:
        out["width"] = int(camera.Width.Value)
        out["height"] = int(camera.Height.Value)
    except Exception:
        pass
    try:
        out["trigger_mode"] = str(camera.TriggerMode.Value)
        out["trigger_source"] = str(camera.TriggerSource.Value)
    except Exception:
        pass
    return out


def configure_commissioning(camera, config: Config) -> dict:
    """Setelan auto image untuk mencari exposure dan gain pada commissioning."""
    _apply_common(camera, config)
    cfg = config.camera.commissioning
    low, high = cfg.exposure_us_range
    if config.camera.fps_cap:
        high = min(float(high), 1_000_000.0 / float(config.camera.fps_cap) * 0.95)

    camera.AutoFunctionProfile.Value = cfg.profile
    camera.AutoTargetValue.Value = int(cfg.auto_target_value)
    camera.AutoExposureTimeAbsLowerLimit.Value = float(low)
    camera.AutoExposureTimeAbsUpperLimit.Value = float(high)
    camera.AutoGainRawLowerLimit.Value = 0
    camera.AutoGainRawUpperLimit.Value = int(min(cfg.gain_max, 360))
    camera.ExposureAuto.Value = "Continuous"
    camera.GainAuto.Value = "Continuous"
    try:
        camera.BalanceWhiteAuto.Value = "Once"
        camera.BalanceWhiteAuto.Value = "Continuous"
    except Exception:
        pass
    try:
        camera.GammaEnable.Value = True
        camera.GammaSelector.Value = "sRGB"
    except Exception:
        pass
    return read_settings(camera)


def apply_runtime_locks(camera, config: Config) -> dict:
    """Kunci exposure, gain, white balance, dan color untuk start produksi."""
    _apply_common(camera, config)
    locks = config.camera.runtime_locks
    camera.ExposureAuto.Value = "Off"
    camera.GainAuto.Value = "Off"
    try:
        camera.BalanceWhiteAuto.Value = locks.white_balance
    except Exception:
        pass

    # Light source preset untuk tone warna (Daylight6500K = cool/neutral)
    try:
        camera.LightSourceSelector.Value = locks.light_source
    except Exception:
        pass

    # Gamma sRGB untuk kontras natural (sama seperti commissioning)
    try:
        camera.GammaEnable.Value = True
        camera.GammaSelector.Value = "sRGB"
    except Exception:
        pass

    # Saturation control — turun dari 1.0 agar warna tidak terlalu jenuh
    if locks.saturation is not None and locks.saturation != 1.0:
        for selector in ("Red", "Yellow", "Green", "Cyan", "Blue", "Magenta"):
            try:
                camera.ColorAdjustmentSaturationSelector.Value = selector
                camera.ColorAdjustmentSaturation.Value = float(locks.saturation)
            except Exception:
                pass
        try:
            camera.ColorAdjustmentEnable.Value = True
        except Exception:
            pass

    camera.ExposureTimeAbs.Value = float(locks.exposure_us)
    camera.GainRaw.Value = int(locks.gain_raw)
    return read_settings(camera)


def start_grabbing(camera, strategy=None) -> None:
    if strategy is None:
        strategy = pylon.GrabStrategy_OneByOne
    camera.StartGrabbing(strategy)


def stop_grabbing(camera) -> None:
    try:
        camera.StopGrabbing()
    except Exception:
        pass


def _needs_software_trigger(camera) -> bool:
    try:
        return (
            str(camera.TriggerMode.Value) == "On"
            and str(camera.TriggerSource.Value) == "Software"
        )
    except Exception:
        return False


def trigger_software(camera) -> None:
    """Kirim software trigger bila kamera dikonfigurasi TriggerMode=On, Source=Software."""
    if _needs_software_trigger(camera):
        camera.TriggerSoftware.Execute()


def retrieve_one(camera, timeout_ms: int = 1500) -> np.ndarray:
    """Ambil satu frame hasil grab/trigger (copy)."""
    with camera.RetrieveResult(int(timeout_ms), pylon.TimeoutHandling_Return) as result:
        if result is None:
            raise CameraTimeout(f"tidak ada frame dalam {timeout_ms} ms")
        try:
            succeeded = bool(result.GrabSucceeded())
        except Exception as exc:
            text = str(exc)
            if "No grab result data" in text or "NULL pointer" in text:
                raise CameraTimeout(f"tidak ada frame dalam {timeout_ms} ms") from exc
            raise CameraError(f"grab gagal: {type(exc).__name__}: {exc}") from exc
        if not succeeded:
            raise CameraError(
                f"grab gagal: code={result.ErrorCode} desc={result.ErrorDescription}"
            )
        return np.array(result.Array, copy=True)


def grab_one(camera, timeout_ms: int = 1500) -> np.ndarray:
    """Kirim software trigger bila perlu lalu ambil satu frame (copy)."""
    trigger_software(camera)
    return retrieve_one(camera, timeout_ms=timeout_ms)
