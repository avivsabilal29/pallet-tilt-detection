#!/usr/bin/env python3
"""Measure camera frame arrival jitter and host receive counters (R0 link check).

Contoh:
    python scripts/cam_jitter.py --seconds 20 \
        --packet-size 8986 --fps 25 --exposure-us 10000 --gain-raw 0 --gate

Skrip membuka kamera pertama, mengunci exposure dan gain (default 10 ms, gain 0),
mengatur frame rate cap, mengukur interval antarfrerame dengan `time.monotonic()`,
serta melaporkan delta counter rx di /sys/class/net/<iface>/statistics.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from pypylon import pylon

HOST_STAT_KEYS = [
    "rx_packets",
    "rx_bytes",
    "rx_errors",
    "rx_dropped",
    "rx_missed_errors",
    "rx_length_errors",
    "rx_fifo_errors",
    "rx_crc_errors",
    "rx_frame_errors",
]
DROP_KEYS = [
    "rx_dropped",
    "rx_missed_errors",
    "rx_errors",
    "rx_length_errors",
    "rx_fifo_errors",
    "rx_crc_errors",
    "rx_frame_errors",
]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ukur jitter interval frame kamera dan counter host (R0).")
    parser.add_argument("--seconds", type=float, default=30.0, help="durasi ukur setelah warmup (default 30)")
    parser.add_argument("--warmup", type=float, default=2.0, help="buang frame awal selama ini (default 2 s)")
    parser.add_argument("--fps", type=float, default=25.0, help="AcquisitionFrameRateAbs (default 25)")
    parser.add_argument("--exposure-us", type=float, default=10000.0, help="ExposureTimeAbs tetap dalam us")
    parser.add_argument("--gain-raw", type=int, default=0, help="GainRaw tetap")
    parser.add_argument("--auto-exposure", action="store_true", help="ExposureAuto/GainAuto Continuous, target 110")
    parser.add_argument("--packet-size", type=int, default=None, help="set GevSCPSPacketSize sebelum start grabbing")
    parser.add_argument("--iface", default=None, help="interface host untuk statistik; default lewat route kamera")
    parser.add_argument("--retries", type=int, default=15)
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--min-fps", type=float, default=24.0)
    parser.add_argument("--max-p99-ms", type=float, default=60.0)
    parser.add_argument("--gate", action="store_true", help="exit 1 bila kriteria gate gagal")
    return parser.parse_args(argv)


def enumerate_with_retry(retries: int, delay: float):
    factory = pylon.TlFactory.GetInstance()
    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        with factory.TransportLayer(pylon.BaslerGigEDeviceClass) as gige:
            infos = list(gige.EnumerateAllDevices())
        if infos:
            return factory, infos
        if attempt < attempts:
            print(f"no device (attempt {attempt}/{attempts}), retry in {delay:.1f}s", flush=True)
            time.sleep(delay)
    return factory, []


def resolve_iface(camera_ip: str, explicit: str | None) -> str | None:
    if explicit:
        return explicit
    try:
        out = subprocess.check_output(
            ["ip", "-o", "route", "get", camera_ip],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        parts = out.split()
        if "dev" in parts:
            return parts[parts.index("dev") + 1]
    except Exception:
        pass
    return None


def read_stats(iface: str | None) -> dict[str, int | None]:
    stats: dict[str, int | None] = {}
    if not iface:
        return stats
    base = Path(f"/sys/class/net/{iface}/statistics")
    for key in HOST_STAT_KEYS:
        try:
            stats[key] = int((base / key).read_text().strip())
        except Exception:
            stats[key] = None
    return stats


def delta_stats(before: dict[str, int | None], after: dict[str, int | None]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for key in HOST_STAT_KEYS:
        b, a = before.get(key), after.get(key)
        out[key] = (a - b) if (b is not None and a is not None) else None
    return out


def node_info(camera, name: str):
    try:
        node = camera.GetNodeMap().GetNode(name)
        value = node.GetValue() if node.IsReadable() else None
        vmin = vmax = None
        try:
            vmin = node.GetMin()
        except Exception:
            pass
        try:
            vmax = node.GetMax()
        except Exception:
            pass
        return value, vmin, vmax
    except Exception:
        return None, None, None


def set_value(camera, name: str, value) -> bool:
    try:
        param = getattr(camera, name)
        param.Value = value
        return True
    except Exception as exc:
        print(f"warn: gagal set {name}={value!r}: {type(exc).__name__}: {exc}", flush=True)
        return False


def grab_succeeded(result) -> bool:
    """Return True only for a valid grab result; null-timeout results raise."""
    if result is None:
        return False
    try:
        return bool(result.GrabSucceeded())
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    factory, infos = enumerate_with_retry(args.retries, args.delay)
    if not infos:
        print("probe: no camera found", flush=True)
        return 1

    info = infos[0]
    print(
        f"devices: {[(i.ModelName, str(i.IpAddress), str(i.SerialNumber)) for i in infos]}",
        flush=True,
    )

    camera = pylon.InstantCamera(factory.CreateDevice(info))
    iface = None
    before_stats: dict[str, int | None] = {}
    after_stats: dict[str, int | None] = {}
    timestamps: list[float] = []
    block_ids: list[int] = []
    timeouts = 0
    failed = 0

    try:
        camera.Open()
        print(
            f"camera: {camera.DeviceInfo.ModelName} {camera.DeviceInfo.Interface} "
            f"ip={info.IpAddress} sn={info.SerialNumber}",
            flush=True,
        )
        iface = resolve_iface(str(info.IpAddress), args.iface)
        if iface:
            mtu_path = Path(f"/sys/class/net/{iface}/mtu")
            mtu = mtu_path.read_text().strip() if mtu_path.exists() else "?"
            print(f"iface: {iface} mtu={mtu}", flush=True)

        set_value(camera, "TriggerMode", "Off")
        set_value(camera, "AcquisitionFrameRateEnable", True)
        set_value(camera, "AcquisitionFrameRateAbs", float(args.fps))
        if args.auto_exposure:
            set_value(camera, "ExposureAuto", "Continuous")
            set_value(camera, "GainAuto", "Continuous")
            set_value(camera, "AutoTargetValue", 110)
        else:
            set_value(camera, "ExposureAuto", "Off")
            set_value(camera, "GainAuto", "Off")
            set_value(camera, "ExposureTimeAbs", float(args.exposure_us))
            set_value(camera, "GainRaw", int(args.gain_raw))

        pkt_val, pkt_min, pkt_max = node_info(camera, "GevSCPSPacketSize")
        if args.packet_size is not None:
            ps = int(args.packet_size)
            if pkt_min is not None and not (int(pkt_min) <= ps <= int(pkt_max)):
                print(
                    f"error: packet size {ps} di luar range kamera {pkt_min}..{pkt_max}",
                    flush=True,
                )
                return 2
            if not set_value(camera, "GevSCPSPacketSize", ps):
                return 2
            pkt_val, pkt_min, pkt_max = node_info(camera, "GevSCPSPacketSize")
        print(
            f"config: fps_cap={args.fps} exposure_us={args.exposure_us} gain_raw={args.gain_raw} "
            f"auto={args.auto_exposure} packet_size={pkt_val} ({pkt_min}..{pkt_max})",
            flush=True,
        )

        try:
            camera.MaxNumBuffer.TrySetValue(20)
        except Exception:
            pass

        time.sleep(0.5)
        before_stats = read_stats(iface)
        camera.StartGrabbing(pylon.GrabStrategy_OneByOne)

        # warmup: buang frame awal; hasil null saat timeout bukan error
        warm_end = time.monotonic() + max(0.0, args.warmup)
        while time.monotonic() < warm_end:
            with camera.RetrieveResult(2000, pylon.TimeoutHandling_Return) as result:
                if result is not None and grab_succeeded(result):
                    pass

        t_start = time.monotonic()
        t_end = t_start + max(0.1, args.seconds)
        while time.monotonic() < t_end:
            with camera.RetrieveResult(2000, pylon.TimeoutHandling_Return) as result:
                if result is None:
                    timeouts += 1
                    continue
                try:
                    succeeded = result.GrabSucceeded()
                except Exception:
                    timeouts += 1
                    continue
                if not succeeded:
                    failed += 1
                    continue
                ts = time.monotonic()
                timestamps.append(ts)
                try:
                    block_ids.append(int(result.BlockID))
                except Exception:
                    pass

        camera.StopGrabbing()
        after_stats = read_stats(iface)
    finally:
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

    if len(timestamps) >= 2:
        arr = np.asarray(timestamps, dtype=np.float64)
        span = float(arr[-1] - arr[0])
        intervals = np.diff(arr) * 1000.0
        fps = (len(arr) - 1) / span if span > 0 else 0.0
        p50, p95, p99 = (float(v) for v in np.percentile(intervals, [50, 95, 99]))
        iv_max = float(intervals.max())
        iv_std = float(intervals.std())
    else:
        span = 0.0
        fps = 0.0
        p50 = p95 = p99 = iv_max = iv_std = float("nan")

    frame_gaps = 0
    if len(block_ids) >= 2:
        diffs = np.diff(np.asarray(block_ids, dtype=np.int64))
        gaps = diffs[(diffs > 1) & (diffs < 1_000_000)]
        frame_gaps = int((gaps - 1).sum())

    delta = delta_stats(before_stats, after_stats) if iface else {}
    host_drops = None
    if delta:
        vals = [delta.get(k) for k in DROP_KEYS]
        if any(v is not None for v in vals):
            host_drops = sum(v for v in vals if isinstance(v, int))

    print(
        f"frames={len(timestamps)} over {span:.2f}s fps={fps:.2f} "
        f"timeouts={timeouts} failed_grabs={failed} frame_gaps={frame_gaps}",
        flush=True,
    )
    print(
        f"interval_ms p50={p50:.1f} p95={p95:.1f} p99={p99:.1f} max={iv_max:.1f} stdev={iv_std:.1f}",
        flush=True,
    )
    if delta:
        print(
            "host rx_packets=+{} rx_bytes=+{} drops=+{} ({})".format(
                delta.get("rx_packets"),
                delta.get("rx_bytes"),
                host_drops,
                ", ".join(f"{k}=+{delta.get(k)}" for k in DROP_KEYS if delta.get(k) is not None),
            ),
            flush=True,
        )

    criteria: list[tuple[str, bool, str]] = [
        ("fps", fps >= args.min_fps, f"{fps:.2f} >= {args.min_fps}"),
        ("interval_p99", p99 <= args.max_p99_ms, f"{p99:.1f} ms <= {args.max_p99_ms} ms"),
        ("timeouts", timeouts == 0, str(timeouts)),
        ("failed_grabs", failed == 0, str(failed)),
        ("frame_gaps", frame_gaps == 0, str(frame_gaps)),
    ]
    if host_drops is not None:
        criteria.append(("host_drops", host_drops == 0, str(host_drops)))
    else:
        criteria.append(("host_drops", True, "n/a (counter host tidak terbaca)"))

    all_ok = True
    print("GATE:", flush=True)
    for name, ok, detail in criteria:
        print(f"  {name}: {'PASS' if ok else 'FAIL'} ({detail})", flush=True)
        if not ok:
            all_ok = False

    if args.gate and not all_ok:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
