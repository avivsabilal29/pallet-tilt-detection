"""CLI probe: enumerate Basler GigE camera, optionally grab one frame.

Dipakai untuk healthcheck container dan uji pindah PC.

Contoh:
    python -m pallet_tilt.probe
    python -m pallet_tilt.probe --quick
    python -m pallet_tilt.probe --quick --loop --interval 5
"""

from __future__ import annotations

import argparse
import sys
import time

from pypylon import pylon


def enumerate_devices() -> list:
    """Enumerate GigE Vision devices lewat transport layer Basler."""
    factory = pylon.TlFactory.GetInstance()
    with factory.TransportLayer(pylon.BaslerGigEDeviceClass) as gige:
        return list(gige.EnumerateAllDevices())


def enumerate_with_retry(retries: int, delay: float) -> list:
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        infos = enumerate_devices()
        if infos:
            return infos
        if attempt < attempts:
            print(
                f"probe: no device (attempt {attempt}/{attempts}), retry in {delay:.1f}s",
                flush=True,
            )
            time.sleep(delay)
    return []


def device_summary(infos: list) -> list[tuple[str, str, str]]:
    return [(info.ModelName, str(info.IpAddress), str(info.SerialNumber)) for info in infos]


def grab_one(infos: list, timeout_ms: int) -> bool:
    """Buka kamera pertama dan grab satu frame; cetak resolusi, dtype, dan mean."""
    factory = pylon.TlFactory.GetInstance()
    camera = pylon.InstantCamera(factory.CreateDevice(infos[0]))
    opened = False
    grabbing = False
    try:
        try:
            camera.MaxNumBuffer.TrySetValue(10)
        except Exception:
            pass
        camera.Open()
        opened = True
        # probe selalu mode free-run: jangan biarkan TriggerMode On dari sesi lain
        try:
            camera.TriggerMode.Value = "Off"
        except Exception:
            pass
        print(
            f"opened: {camera.DeviceInfo.ModelName} interface: {camera.DeviceInfo.Interface}",
            flush=True,
        )
        camera.StartGrabbing(1)
        grabbing = True
        with camera.RetrieveResult(timeout_ms, pylon.TimeoutHandling_ThrowException) as result:
            if not result.GrabSucceeded():
                raise RuntimeError(
                    f"grab failed code={result.ErrorCode} desc={result.ErrorDescription}"
                )
            array = result.Array
            mean = float(array.mean()) if array.size else float("nan")
            print(
                f"frame: {result.Width}x{result.Height} {array.dtype} mean {mean:.2f}",
                flush=True,
            )
            return True
    finally:
        if grabbing:
            try:
                camera.StopGrabbing()
            except Exception:
                pass
        if opened:
            try:
                camera.Close()
            except Exception:
                pass
        try:
            camera.DestroyDevice()
        except Exception:
            pass


def run_once(args: argparse.Namespace) -> bool:
    infos = enumerate_with_retry(args.retries, args.delay)
    print(f"devices: {device_summary(infos)}", flush=True)
    if not infos:
        print("probe: no camera found", flush=True)
        return False
    if args.quick:
        return True
    return grab_one(infos, args.timeout_ms)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe kamera Basler GigE.")
    parser.add_argument(
        "--quick",
        action="store_true",
        help="enumerate saja tanpa grab frame (healthcheck)",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="ulangi pemeriksaan setiap --interval detik (dev mode)",
    )
    parser.add_argument("--interval", type=float, default=5.0, help="jeda loop dalam detik")
    parser.add_argument("--retries", type=int, default=15, help="jumlah percobaan enumerasi")
    parser.add_argument("--delay", type=float, default=2.0, help="jeda antar percobaan dalam detik")
    parser.add_argument("--timeout-ms", type=int, default=5000, help="timeout grab dalam milidetik")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if args.loop:
        print("[probe] loop mode aktif", flush=True)
        try:
            while True:
                try:
                    run_once(args)
                except Exception as exc:  # keep dev loop alive across camera resets
                    print(f"probe error: {type(exc).__name__}: {exc}", flush=True)
                time.sleep(max(0.1, args.interval))
        except KeyboardInterrupt:
            print("[probe] loop dihentikan", flush=True)
            return 0

    try:
        return 0 if run_once(args) else 1
    except Exception as exc:
        print(f"probe error: {type(exc).__name__}: {exc}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
