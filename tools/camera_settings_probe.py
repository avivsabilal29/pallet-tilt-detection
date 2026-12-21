#!/usr/bin/env python3
"""F0 camera-settings probe for the Basler acA1920-40gc.

The script is read-mostly and runs only while rt-core does not own the camera.
It measures pypylon node write/read-back/restore cost, selector switching,
rollback cost, and frame gaps while applying a 16-entry live-safe batch during
free-run streaming. It restores the production base settings before exit.

Example inside the pallet-tilt container:
    python tools/camera_settings_probe.py --output-dir /app/data/settings-probe
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from pypylon import pylon


PRODUCTION = {
    "pixel_format": "BayerRG8",
    "fps_cap": 25.0,
    "packet_size": 4096,
    "exposure_us": 38000.0,
    "gain_raw": 238,
    "trigger_mode": "Off",
}


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def us(ns: float | int) -> float:
    return round(float(ns) / 1000.0, 3)


def pct(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * percentile
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    fraction = rank - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def stats_us(samples_ns: list[int]) -> dict:
    values = [us(value) for value in samples_ns]
    if not values:
        return {"count": 0, "p50_us": 0.0, "p99_us": 0.0, "max_us": 0.0, "mean_us": 0.0}
    return {
        "count": len(values),
        "p50_us": round(pct(values, 0.50), 3),
        "p99_us": round(pct(values, 0.99), 3),
        "max_us": round(max(values), 3),
        "mean_us": round(statistics.fmean(values), 3),
    }


def normalize(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int,)):
        return int(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return round(float(value), 6)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return str(value)
    except Exception:
        return None


def get_param(camera, name: str):
    try:
        return getattr(camera, name)
    except Exception:
        return None


def read_value(param):
    if param is None:
        return None
    try:
        return normalize(param.Value)
    except Exception:
        try:
            return normalize(param.GetValue())
        except Exception:
            return None


def node_info(camera, name: str) -> dict:
    param = get_param(camera, name)
    if param is None:
        return {"node": name, "available": False, "error": "node lookup failed"}
    info: dict = {"node": name, "available": True}
    info["value"] = read_value(param)
    for attr, key in (("GetMin", "min"), ("GetMax", "max"), ("GetInc", "inc"), ("GetUnit", "unit")):
        try:
            value = getattr(param, attr)()
            info[key] = normalize(value) if key != "unit" else str(value)
        except Exception:
            info[key] = None
    try:
        symbols = param.GetSymbolics()
        info["enum"] = [str(item) for item in symbols]
    except Exception:
        pass
    try:
        info["readable"] = bool(param.IsReadable())
    except Exception:
        pass
    try:
        info["writable"] = bool(param.IsWritable())
    except Exception:
        pass
    return info


def set_value(param, value) -> tuple[bool, int, str, str]:
    """Set a parameter, measuring elapsed nanoseconds and recording the API used."""
    start = time.perf_counter_ns()
    try:
        if hasattr(param, "TrySetValue"):
            result = param.TrySetValue(value)
            elapsed = time.perf_counter_ns() - start
            ok = True if result is None else bool(result)
            if not ok:
                return False, elapsed, "TrySetValue returned false", "TrySetValue"
            return True, elapsed, "", "TrySetValue"
        if hasattr(param, "SetValue"):
            param.SetValue(value)
            elapsed = time.perf_counter_ns() - start
            return True, elapsed, "", "SetValue"
        setattr(param, "Value", value)
        elapsed = time.perf_counter_ns() - start
        return True, elapsed, "", "Value"
    except Exception as exc:
        elapsed = time.perf_counter_ns() - start
        error = f"{type(exc).__name__}: {exc}"
        # Some enum parameters expose assignment through .Value rather than TrySetValue.
        if not isinstance(value, (int, float, bool)):
            start2 = time.perf_counter_ns()
            try:
                param.Value = value
                elapsed2 = time.perf_counter_ns() - start2
                return True, elapsed2, "", "Value"
            except Exception as exc2:
                error = error + " | fallback: " + f"{type(exc2).__name__}: {exc2}"
        return False, elapsed, error, "failed"


def read_timed(param) -> tuple[object | None, int, str]:
    start = time.perf_counter_ns()
    try:
        value = param.Value
        elapsed = time.perf_counter_ns() - start
        return normalize(value), elapsed, ""
    except Exception as value_exc:
        try:
            start2 = time.perf_counter_ns()
            value = param.GetValue()
            elapsed2 = time.perf_counter_ns() - start2
            return normalize(value), elapsed2, ""
        except Exception as get_exc:
            return None, time.perf_counter_ns() - start, f"Value: {value_exc}; GetValue: {get_exc}"


def values_equal(expected, actual, tolerance: float = 1e-5) -> bool:
    if expected is None or actual is None:
        return expected is actual
    if isinstance(expected, float) or isinstance(actual, float):
        try:
            return abs(float(expected) - float(actual)) <= max(1e-5, tolerance)
        except Exception:
            return False
    return expected == actual


def choose_alt(original, kind: str, explicit=None, increment: float | None = None, min_value=None, max_value=None):
    if explicit is not None:
        return explicit
    if original is None:
        return None
    if kind == "bool":
        return not bool(original)
    if kind == "int":
        value = int(original)
        return value + 1 if max_value is None or value + 1 <= int(max_value) else value - 1
    if kind == "float":
        value = float(original)
        if increment is not None and float(increment) > 0:
            delta = float(increment)
            candidate = value + delta if max_value is None or value + delta <= float(max_value) else value - delta
            if min_value is not None and candidate < float(min_value):
                candidate = value + delta
            return candidate
        if abs(value) < 1e-9:
            return 0.05
        return value * 0.98 if value > 0.1 else value + 0.05
    return None


def configure_production(camera, args) -> dict:
    applied: dict = {}
    packet = int(args.packet_size)
    config_steps = [
        ("MaxNumBuffer", "TrySetValue", 20),
        ("GevSCPSPacketSize", "TrySetValue", packet),
        ("PixelFormat", "Value", PRODUCTION["pixel_format"]),
        ("AcquisitionFrameRateEnable", "Value", True),
        ("AcquisitionFrameRateAbs", "Value", PRODUCTION["fps_cap"]),
        ("TriggerMode", "Value", PRODUCTION["trigger_mode"]),
        ("TriggerSource", "Value", "Software"),
        ("TriggerActivation", "Value", "RisingEdge"),
        ("ExposureAuto", "Value", "Off"),
        ("GainAuto", "Value", "Off"),
        ("BalanceWhiteAuto", "Value", "Off"),
        ("ExposureTimeAbs", "Value", float(args.exposure_us)),
        ("GainRaw", "TrySetValue", int(args.gain_raw)),
    ]
    for name, method, value in config_steps:
        param = get_param(camera, name)
        if param is None:
            applied[name] = {"ok": False, "error": "node missing"}
            continue
        if method == "TrySetValue" and hasattr(param, "TrySetValue"):
            ok, elapsed, error, used = set_value(param, value)
        else:
            start = time.perf_counter_ns()
            try:
                param.Value = value
                ok, elapsed, error, used = True, time.perf_counter_ns() - start, "", "Value"
            except Exception as exc:
                ok, elapsed, error, used = False, time.perf_counter_ns() - start, f"{type(exc).__name__}: {exc}", "Value"
        applied[name] = {
            "ok": ok,
            "value": read_value(param),
            "elapsed_us": us(elapsed),
            "method": used,
            "error": error,
        }
    return applied


def set_selector(camera, selector_node: str, selector_value: str | None):
    if selector_value is None:
        return None
    param = get_param(camera, selector_node)
    if param is None:
        return {"node": selector_node, "value": selector_value, "ok": False, "error": "selector node missing"}
    original = read_value(param)
    ok, elapsed, error, used = set_value(param, selector_value)
    return {
        "node": selector_node,
        "requested": selector_value,
        "original": original,
        "ok": ok,
        "elapsed_us": us(elapsed),
        "method": used,
        "error": error,
    }


def restore_selector(camera, selector_node: str, original: str | None):
    if selector_node is None or original is None:
        return None
    param = get_param(camera, selector_node)
    if param is None:
        return {"ok": False, "error": "selector node missing"}
    ok, elapsed, error, _ = set_value(param, original)
    return {"node": selector_node, "restored": original, "ok": ok, "elapsed_us": us(elapsed), "error": error}


def measure_field(
    camera,
    key: str,
    node: str,
    kind: str,
    iterations: int,
    selector_node: str | None = None,
    selector_value: str | None = None,
    explicit_test=None,
    increment: float | None = None,
) -> dict:
    result: dict = {
        "key": key,
        "node": node,
        "kind": kind,
        "selector_node": selector_node,
        "selector_value": selector_value,
        "increment": increment,
    }
    param = get_param(camera, node)
    if param is None:
        result.update({"ok": False, "error": "node missing"})
        return result
    original = read_value(param)
    result["original"] = original
    result["node_info"] = node_info(camera, node)
    info = result["node_info"]
    min_value, max_value = info.get("min"), info.get("max")
    test_value = explicit_test if explicit_test is not None else choose_alt(original, kind, increment=increment, min_value=min_value, max_value=max_value)
    if test_value is None:
        result.update({"ok": False, "error": "could not choose test value"})
        return result
    # Keep floats safely inside node limits and on a readable increment when known.
    if kind == "float" and min_value is not None and max_value is not None:
        value = float(test_value)
        if value < float(min_value) or value > float(max_value):
            if increment is not None:
                delta = float(increment)
                value = float(original) + delta if float(original) + delta <= float(max_value) else float(original) - delta
            else:
                value = float(original) * 0.95 if float(original) * 0.95 >= float(min_value) else float(original) + 0.01
            test_value = value
        if abs(float(test_value) - float(original)) < 1e-8:
            if increment is not None:
                test_value = float(original) - float(increment) if float(original) - float(increment) >= float(min_value) else float(original) + float(increment)
            else:
                test_value = float(original) * 1.02 if float(original) * 1.02 <= float(max_value) else float(original) * 0.98
    if kind == "int" and min_value is not None and max_value is not None:
        value = int(test_value)
        if value < int(min_value) or value > int(max_value):
            value = int(original) - 1 if int(original) - 1 >= int(min_value) else int(original) + 1
            test_value = value
    result["test_value"] = test_value
    tolerance = 1e-5 if increment is None else max(1e-5, 0.51 * float(increment))

    selector_switch = None
    if selector_node is not None:
        selector_param = get_param(camera, selector_node)
        selector_switch = set_selector(camera, selector_node, selector_value)
        result["selector_switch"] = selector_switch
        if not selector_switch["ok"]:
            result.update({"ok": False, "error": selector_switch.get("error", "selector switch failed")})
            return result
        param = get_param(camera, node)
        if param is None:
            result.update({"ok": False, "error": "node unavailable after selector switch"})
            return result
        original = read_value(param)
        result["original"] = original
        result["node_info"] = node_info(camera, node)
        info = result["node_info"]
        min_value, max_value = info.get("min"), info.get("max")
        test_value = explicit_test if explicit_test is not None else choose_alt(original, kind, increment=increment, min_value=min_value, max_value=max_value)
        if test_value is None:
            result.update({"ok": False, "error": "could not choose test value"})
            return result
        result["test_value"] = test_value

    write_samples: list[int] = []
    read_samples: list[int] = []
    restore_samples: list[int] = []
    readback_failures = 0
    restore_failures = 0
    write_failures = 0
    errors: list[str] = []

    for _ in range(max(1, iterations)):
        ok, elapsed, error, _ = set_value(param, test_value)
        if not ok:
            write_failures += 1
            if error and len(errors) < 3:
                errors.append(error)
            continue
        write_samples.append(elapsed)
        actual, read_elapsed, read_error = read_timed(param)
        read_samples.append(read_elapsed)
        if read_error or not values_equal(test_value, actual, tolerance=tolerance):
            readback_failures += 1
            if (read_error or f"readback {actual!r} != {test_value!r}") and len(errors) < 3:
                errors.append(read_error or f"readback {actual!r} != {test_value!r}")
        ok_restore, restore_elapsed, restore_error, _ = set_value(param, original)
        if not ok_restore:
            restore_failures += 1
            if restore_error and len(errors) < 3:
                errors.append("restore: " + restore_error)
            continue
        restore_samples.append(restore_elapsed)
        actual_restored, _, restore_read_error = read_timed(param)
        if restore_read_error or not values_equal(original, actual_restored, tolerance=tolerance):
            restore_failures += 1
            if (restore_read_error or f"restore readback {actual_restored!r} != {original!r}") and len(errors) < 3:
                errors.append("restore readback mismatch")

    if selector_node is not None and selector_switch is not None:
        result["selector_restore"] = restore_selector(camera, selector_node, selector_switch.get("original"))

    result.update(
        {
            "ok": write_failures == 0 and readback_failures == 0 and restore_failures == 0,
            "iterations_requested": max(1, iterations),
            "write_ok": len(write_samples),
            "write_failures": write_failures,
            "readback_failures": readback_failures,
            "restore_failures": restore_failures,
            "write_us": stats_us(write_samples),
            "read_us": stats_us(read_samples),
            "restore_us": stats_us(restore_samples),
            "errors": errors,
        }
    )
    return result


def measure_gamma_selector_and_value(camera, iterations: int) -> tuple[list[dict], dict]:
    gamma_selector = get_param(camera, "GammaSelector")
    gamma_enable = get_param(camera, "GammaEnable")
    gamma_param = get_param(camera, "Gamma")
    before = {
        "enable": read_value(gamma_enable),
        "selector": read_value(gamma_selector),
        "gamma": read_value(gamma_param),
        "gamma_info_before": node_info(camera, "Gamma"),
    }
    switch = set_selector(camera, "GammaSelector", "User")
    after_user = {
        "selector": read_value(get_param(camera, "GammaSelector")),
        "gamma": read_value(get_param(camera, "Gamma")),
        "gamma_info": node_info(camera, "Gamma"),
    }
    gamma_measurements: list[dict] = []
    if after_user["gamma_info"].get("available") and after_user["gamma"].__class__ is not None:
        gamma_measurements.append(
            measure_field(
                camera,
                "gamma_value",
                "Gamma",
                "float",
                iterations,
                explicit_test=0.98,
            )
        )
    else:
        gamma_measurements.append(
            {
                "key": "gamma_value",
                "node": "Gamma",
                "kind": "float",
                "ok": False,
                "error": "Gamma node unavailable after GammaSelector=User",
                "node_info": after_user["gamma_info"],
            }
        )
    restore = restore_selector(camera, "GammaSelector", switch.get("original"))
    # Measure GammaEnable as a normal scalar while selector is restored.
    enable_measurement = measure_field(camera, "gamma_enable", "GammaEnable", "bool", iterations, explicit_test=False)
    # Final restore of selector/enable to original values.
    if before["enable"] is not None:
        param = get_param(camera, "GammaEnable")
        if param is not None:
            set_value(param, before["enable"])
    if before["selector"] is not None:
        param = get_param(camera, "GammaSelector")
        if param is not None:
            set_value(param, before["selector"])
    summary = {
        "before": before,
        "after_selector_user": after_user,
        "selector_switch": switch,
        "selector_restore": restore,
        "final": {
            "enable": read_value(get_param(camera, "GammaEnable")),
            "selector": read_value(get_param(camera, "GammaSelector")),
            "gamma": read_value(get_param(camera, "Gamma")),
        },
    }
    return gamma_measurements + [enable_measurement], summary


def collect_node_snapshot(camera) -> dict:
    nodes = [
        "ExposureAuto",
        "ExposureTimeAbs",
        "ExposureTimeRaw",
        "GainAuto",
        "GainSelector",
        "GainRaw",
        "AutoFunctionProfile",
        "AutoTargetValue",
        "AutoGainRawLowerLimit",
        "AutoGainRawUpperLimit",
        "AutoExposureTimeAbsLowerLimit",
        "AutoExposureTimeAbsUpperLimit",
        "BlackLevelRaw",
        "DigitalShift",
        "GammaEnable",
        "GammaSelector",
        "Gamma",
        "BalanceWhiteAuto",
        "BalanceRatioSelector",
        "BalanceRatioAbs",
        "BalanceRatioRaw",
        "LightSourceSelector",
        "ColorTransformationSelector",
        "ColorTransformationMatrixFactor",
        "ColorAdjustmentEnable",
        "ColorAdjustmentSelector",
        "ColorAdjustmentHue",
        "ColorAdjustmentHueRaw",
        "ColorAdjustmentSaturation",
        "ColorAdjustmentSaturationRaw",
        "AutoFunctionAOISelector",
        "AutoFunctionAOIWidth",
        "AutoFunctionAOIHeight",
        "AutoFunctionAOIOffsetX",
        "AutoFunctionAOIOffsetY",
        "PixelFormat",
        "Width",
        "Height",
        "OffsetX",
        "OffsetY",
        "AcquisitionFrameRateEnable",
        "AcquisitionFrameRateAbs",
        "ResultingFramePeriodAbs",
        "ResultingFrameRateAbs",
        "ReadoutTimeAbs",
        "TriggerMode",
        "TriggerSource",
        "TriggerActivation",
        "TemperatureAbs",
        "TemperatureState",
        "LastError",
        "PayloadSize",
        "LineStatusAll",
    ]
    output = {}
    for name in nodes:
        try:
            output[name] = node_info(camera, name)
        except Exception as exc:
            output[name] = {"node": name, "available": False, "error": f"{type(exc).__name__}: {exc}"}
    return output


def build_live_batch_specs(camera) -> list[dict]:
    """Sixteen live-safe operations for the streaming stress portion of F0."""
    members = [
        ("exposure_us", "ExposureTimeAbs", "float", None, None, None),
        ("gain_raw", "GainRaw", "int", None, None, None),
        ("black_level_raw", "BlackLevelRaw", "int", None, None, None),
        ("digital_shift", "DigitalShift", "int", None, None, None),
        ("gamma_enable", "GammaEnable", "bool", None, None, None),
        ("balance_ratio_abs_red", "BalanceRatioAbs", "float", "BalanceRatioSelector", "Red", 1.0 / 64.0),
        ("balance_ratio_abs_green", "BalanceRatioAbs", "float", "BalanceRatioSelector", "Green", 1.0 / 64.0),
        ("balance_ratio_abs_blue", "BalanceRatioAbs", "float", "BalanceRatioSelector", "Blue", 1.0 / 64.0),
        ("light_source_selector", "LightSourceSelector", "enum", None, None, None),
        ("color_transformation_matrix_factor", "ColorTransformationMatrixFactor", "float", None, None, None),
        ("color_adjustment_hue_red", "ColorAdjustmentHue", "float", "ColorAdjustmentSelector", "Red", 1.0 / 32.0),
        ("color_adjustment_saturation_red", "ColorAdjustmentSaturation", "float", "ColorAdjustmentSelector", "Red", 1.0 / 128.0),
        ("color_adjustment_hue_green", "ColorAdjustmentHue", "float", "ColorAdjustmentSelector", "Green", 1.0 / 32.0),
        ("color_adjustment_saturation_green", "ColorAdjustmentSaturation", "float", "ColorAdjustmentSelector", "Green", 1.0 / 128.0),
        ("color_adjustment_hue_blue", "ColorAdjustmentHue", "float", "ColorAdjustmentSelector", "Blue", 1.0 / 32.0),
        ("color_adjustment_saturation_blue", "ColorAdjustmentSaturation", "float", "ColorAdjustmentSelector", "Blue", 1.0 / 128.0),
    ]
    specs: list[dict] = []
    for key, node, kind, selector_node, selector_value, increment in members:
        param = get_param(camera, node)
        if param is None:
            specs.append({"key": key, "node": node, "kind": kind, "available": False, "error": "node missing"})
            continue
        if selector_node:
            selector_param = get_param(camera, selector_node)
            original_selector = read_value(selector_param)
            switch = set_selector(camera, selector_node, selector_value)
            original = read_value(param)
            if not switch or not switch.get("ok"):
                specs.append({"key": key, "node": node, "kind": kind, "available": False, "error": "selector switch failed"})
                restore_selector(camera, selector_node, original_selector)
                continue
            restore_selector(camera, selector_node, original_selector)
        else:
            original_selector = None
            original = read_value(param)
        info = node_info(camera, node)
        explicit = None
        if node == "LightSourceSelector":
            explicit = "Tungsten" if original == "Daylight" else "Daylight"
        elif node == "GammaEnable":
            explicit = not bool(original)
        elif node == "ColorTransformationMatrixFactor":
            explicit = 0.953125
        alt = choose_alt(
            original,
            kind,
            explicit=explicit,
            increment=increment,
            min_value=info.get("min"),
            max_value=info.get("max"),
        )
        if kind == "float" and alt is not None and increment is not None:
            min_value, max_value = info.get("min"), info.get("max")
            if min_value is not None and max_value is not None:
                if float(alt) < float(min_value) or float(alt) > float(max_value):
                    alt = float(original) - float(increment) if float(original) - float(increment) >= float(min_value) else float(original) + float(increment)
        if kind == "int" and alt is not None:
            min_value, max_value = info.get("min"), info.get("max")
            if min_value is not None and max_value is not None:
                if int(alt) < int(min_value) or int(alt) > int(max_value):
                    alt = int(original) - 1 if int(original) - 1 >= int(min_value) else int(original) + 1
        specs.append(
            {
                "key": key,
                "node": node,
                "kind": kind,
                "selector_node": selector_node,
                "selector_value": selector_value,
                "original_selector": original_selector,
                "original": original,
                "alternate": alt,
                "increment": increment,
                "node_info": info,
                "available": alt is not None and original is not None,
            }
        )
    return specs


def restore_batch_specs(camera, specs: list[dict]) -> list[dict]:
    results = []
    for spec in reversed(specs):
        if not spec.get("available"):
            continue
        entry = {"key": spec["key"]}
        selector_node = spec.get("selector_node")
        selector_value = spec.get("selector_value")
        if selector_node:
            selector_original = spec.get("original_selector")
            if selector_original is not None:
                set_selector(camera, selector_node, selector_value)
        param = get_param(camera, spec["node"])
        if param is None:
            entry.update({"ok": False, "error": "node missing"})
        else:
            ok, elapsed, error, _ = set_value(param, spec["original"])
            actual = read_value(param)
            entry.update(
                {
                    "ok": ok and values_equal(spec["original"], actual),
                    "original": spec["original"],
                    "actual": actual,
                    "elapsed_us": us(elapsed),
                    "error": error,
                }
            )
        if selector_node:
            selector_original = spec.get("original_selector")
            if selector_original is not None:
                restore_selector(camera, selector_node, selector_original)
        results.append(entry)
    return results


def apply_batch(camera, specs: list[dict], state: str) -> dict:
    start = time.perf_counter_ns()
    operations = []
    failures = 0
    for spec in specs:
        if not spec.get("available"):
            continue
        selector_node = spec.get("selector_node")
        selector_value = spec.get("selector_value")
        selector_elapsed = None
        if selector_node:
            switch = set_selector(camera, selector_node, selector_value)
            selector_elapsed = switch["elapsed_us"] if switch else None
            if not switch or not switch.get("ok"):
                failures += 1
                operations.append({"key": spec["key"], "ok": False, "error": "selector switch failed"})
                continue
        value = spec["alternate"] if state == "alternate" else spec["original"]
        param = get_param(camera, spec["node"])
        if param is None:
            failures += 1
            operations.append({"key": spec["key"], "ok": False, "error": "node missing"})
            continue
        ok, write_ns, error, _ = set_value(param, value)
        actual, read_ns, read_error = read_timed(param)
        readback_ok = not read_error and values_equal(value, actual)
        if not ok or not readback_ok:
            failures += 1
        operations.append(
            {
                "key": spec["key"],
                "value": value,
                "write_us": us(write_ns),
                "read_us": us(read_ns),
                "selector_switch_us": selector_elapsed,
                "ok": ok and not read_error,
                "readback_ok": readback_ok,
                "readback": actual,
                "error": error or read_error,
            }
        )
        if selector_node:
            selector_original = spec.get("original_selector")
            if selector_original is not None:
                restore_selector(camera, selector_node, selector_original)
    elapsed_ns = time.perf_counter_ns() - start
    return {"state": state, "elapsed_us": us(elapsed_ns), "failures": failures, "operations": operations}


def streaming_gap_test(camera, args, output_dir: Path) -> dict:
    specs = build_live_batch_specs(camera)
    available = [spec for spec in specs if spec.get("available")]
    batch_size = max(1, min(int(args.batch_size), len(specs)))
    batch_specs = available[:batch_size]
    result: dict = {
        "requested_entries": len(specs),
        "available_entries": len(available),
        "batch_size": batch_size,
        "entries": [
            {
                "key": spec["key"],
                "node": spec["node"],
                "selector_node": spec.get("selector_node"),
                "selector_value": spec.get("selector_value"),
                "original": spec.get("original"),
                "alternate": spec.get("alternate"),
                "available": spec.get("available"),
                "error": spec.get("error"),
            }
            for spec in specs
        ],
        "stream_seconds": args.stream_seconds,
        "apply_interval_s": args.apply_interval,
        "warmup_frames": args.warmup_frames,
    }
    if len(batch_specs) < batch_size:
        result["ok"] = False
        result["error"] = f"only {len(available)} available entries for requested batch size {batch_size}"
        restore_batch_specs(camera, specs)
        return result

    time.sleep(0.3)
    camera.StartGrabbing(pylon.GrabStrategy_OneByOne)
    frame_times: list[int] = []
    gaps_ms: list[float] = []
    gaps_after_apply_ms: list[float] = []
    baseline_gaps_ms: list[float] = []
    apply_records: list[dict] = []
    timeouts = 0
    failures = 0
    state = "alternate"
    last_frame_ns: int | None = None
    pending_apply_ns: int | None = None
    stream_start = time.perf_counter_ns()
    next_apply_ns = stream_start + int(max(0.1, args.apply_interval) * 1e9)
    last_apply_was_pending = False

    try:
        # Warmup: wait for the first successful frame and discard startup timeouts.
        warmup_seen = 0
        warmup_deadline = time.perf_counter_ns() + 8_000_000_000
        while warmup_seen < max(1, args.warmup_frames) and time.perf_counter_ns() < warmup_deadline:
            result_handle = camera.RetrieveResult(1500, pylon.TimeoutHandling_Return)
            if result_handle is None:
                timeouts += 1
                continue
            try:
                succeeded = result_handle.GrabSucceeded()
            except Exception:
                succeeded = False
            try:
                result_handle.Release()
            except Exception:
                pass
            if succeeded:
                warmup_seen += 1
        if warmup_seen < max(1, args.warmup_frames):
            result.update({"ok": False, "error": f"warmup only got {warmup_seen} frames", "timeouts": timeouts})
            return result

        baseline_start = time.perf_counter_ns()
        baseline_deadline = baseline_start + 1_500_000_000
        baseline_last = None
        while time.perf_counter_ns() < baseline_deadline:
            result_handle = camera.RetrieveResult(1500, pylon.TimeoutHandling_Return)
            now = time.perf_counter_ns()
            if result_handle is None:
                timeouts += 1
                continue
            try:
                succeeded = result_handle.GrabSucceeded()
            except Exception:
                succeeded = False
            try:
                result_handle.Release()
            except Exception:
                pass
            if not succeeded:
                timeouts += 1
                continue
            if baseline_last is not None:
                baseline_gaps_ms.append((now - baseline_last) / 1e6)
            baseline_last = now

        last_frame_ns = None
        pending_apply_ns = None
        last_apply_started_before_gap = False
        stream_end = time.perf_counter_ns() + int(max(1.0, args.stream_seconds) * 1e9)
        while time.perf_counter_ns() < stream_end:
            result_handle = camera.RetrieveResult(1500, pylon.TimeoutHandling_Return)
            now = time.perf_counter_ns()
            if result_handle is None:
                timeouts += 1
            else:
                try:
                    succeeded = result_handle.GrabSucceeded()
                except Exception:
                    succeeded = False
                try:
                    result_handle.Release()
                except Exception:
                    pass
                if succeeded:
                    if last_frame_ns is not None:
                        gap = (now - last_frame_ns) / 1e6
                        gaps_ms.append(gap)
                        if pending_apply_ns is not None:
                            gaps_after_apply_ms.append(gap)
                            pending_apply_ns = None
                    last_frame_ns = now
                    frame_times.append(now)
            if now >= next_apply_ns:
                apply_start = time.perf_counter_ns()
                record = apply_batch(camera, batch_specs, state)
                apply_end = time.perf_counter_ns()
                record["started_ns"] = apply_start
                record["finished_ns"] = apply_end
                record["duration_us"] = us(apply_end - apply_start)
                record["frame_index"] = len(frame_times) - 1
                apply_records.append(record)
                if record["failures"]:
                    failures += record["failures"]
                state = "original" if state == "alternate" else "alternate"
                next_apply_ns = now + int(max(0.1, args.apply_interval) * 1e9)
                pending_apply_ns = apply_end
                last_apply_started_before_gap = True
    finally:
        try:
            camera.StopGrabbing()
        except Exception:
            pass
        restore_results = restore_batch_specs(camera, specs)

    def gap_stats(values: list[float]) -> dict:
        if not values:
            return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0}
        ordered = sorted(values)
        return {
            "count": len(ordered),
            "p50_ms": round(pct(ordered, 0.50), 3),
            "p95_ms": round(pct(ordered, 0.95), 3),
            "p99_ms": round(pct(ordered, 0.99), 3),
            "max_ms": round(max(ordered), 3),
        }

    apply_budget_us = 20000.0
    after_apply = gap_stats(gaps_after_apply_ms)
    baseline = gap_stats(baseline_gaps_ms)
    all_gaps = gap_stats(gaps_ms)
    max_apply_us = max((record["duration_us"] for record in apply_records), default=0.0)
    apply_budget_ok = max_apply_us <= apply_budget_us
    gap_limit_ms = round(max(baseline["max_ms"] * 1.25, baseline["p99_ms"] * 1.25), 3)
    gap_ok = after_apply["count"] == 0 or after_apply["max_ms"] <= gap_limit_ms
    result.update(
        {
            "ok": failures == 0 and timeouts == 0 and apply_budget_ok and gap_ok,
            "frames": len(frame_times),
            "timeouts": timeouts,
            "apply_failures": failures,
            "apply_count": len(apply_records),
            "apply_duration_us": [record["duration_us"] for record in apply_records],
            "apply_duration_max_us": max_apply_us,
            "apply_budget_us": apply_budget_us,
            "apply_budget_ok": apply_budget_ok,
            "gap_limit_ms": gap_limit_ms,
            "gap_ok": gap_ok,
            "baseline_gaps": baseline,
            "all_gaps": all_gaps,
            "gaps_after_apply": after_apply,
            "apply_records": apply_records,
            "restore": restore_results,
        }
    )
    return result


def write_markdown(path: Path, report: dict) -> None:
    lines = [
        "# F0 Camera Settings Probe",
        "",
        f"- timestamp_utc: {report['timestamp_utc']}",
        f"- host: {report.get('host', {})}",
        f"- device: {report.get('device', {})}",
        f"- production_base: {report.get('production_base', {})}",
        f"- host_tuning_check: {report.get('host_tuning_check', {})}",
        f"- streaming_gap_ok: {report.get('streaming', {}).get('ok')}",
        "",
        "## Node write, read-back, restore",
        "",
        "| Key | Node | Selector | Original | Test | Write p50/p99/max us | Read p50/p99/max us | Restore p50/p99/max us | Failures write/read/restore |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for item in report.get("fields", []):
        if item.get("selector_value"):
            selector = f"{item.get('selector_node')}={item['selector_value']}"
        else:
            selector = "-"
        write = item.get("write_us", {})
        read = item.get("read_us", {})
        restore = item.get("restore_us", {})
        lines.append(
            "| {key} | {node} | {selector} | {orig} | {test} | {wp50}/{wp99}/{wmax} | {rp50}/{rp99}/{rmax} | {sp50}/{sp99}/{smax} | {wfail}/{rfail}/{sfail} |".format(
                key=item.get("key"),
                node=item.get("node"),
                selector=selector,
                orig=item.get("original"),
                test=item.get("test_value"),
                wp50=write.get("p50_us", 0),
                wp99=write.get("p99_us", 0),
                wmax=write.get("max_us", 0),
                rp50=read.get("p50_us", 0),
                rp99=read.get("p99_us", 0),
                rmax=read.get("max_us", 0),
                sp50=restore.get("p50_us", 0),
                sp99=restore.get("p99_us", 0),
                smax=restore.get("max_us", 0),
                wfail=item.get("write_failures", 0),
                rfail=item.get("readback_failures", 0),
                sfail=item.get("restore_failures", 0),
            )
        )
    lines.extend(["", "## Streaming batch", ""])
    streaming = report.get("streaming", {})
    for key in ("requested_entries", "available_entries", "frames", "timeouts", "apply_count", "apply_failures", "apply_duration_max_us", "baseline_gaps", "all_gaps", "gaps_after_apply"):
        lines.append(f"- {key}: {streaming.get(key)}")
    lines.extend(["", "## Gamma", "", "```json", json.dumps(report.get("gamma", {}), indent=2), "```"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="F0 probe setting kamera Basler acA1920-40gc")
    parser.add_argument("--output-dir", default="/app/data/settings-probe")
    parser.add_argument("--iterations", type=int, default=25)
    parser.add_argument("--stream-seconds", type=float, default=10.0)
    parser.add_argument("--apply-interval", type=float, default=1.0)
    parser.add_argument("--batch-size", type=int, default=16, help="jumlah entry live-safe untuk streaming stress (1..16)")
    parser.add_argument("--skip-microbench", action="store_true", help="lewati pengukuran node per field; hanya streaming batch")
    parser.add_argument("--warmup-frames", type=int, default=10)
    parser.add_argument("--packet-size", type=int, default=int(os.environ.get("PALLET_CAM_PACKET_SIZE", "4096")))
    parser.add_argument("--exposure-us", type=float, default=PRODUCTION["exposure_us"])
    parser.add_argument("--gain-raw", type=int, default=PRODUCTION["gain_raw"])
    parser.add_argument("--host-tuning-check", default="", help="optional path to host tuning check output file")
    parser.add_argument("--retries", type=int, default=15)
    parser.add_argument("--delay", type=float, default=2.0)
    return parser.parse_args(argv)


def open_camera(retries: int, delay: float):
    factory = pylon.TlFactory.GetInstance()
    for attempt in range(1, max(1, retries) + 1):
        try:
            with factory.TransportLayer(pylon.BaslerGigEDeviceClass) as gige:
                infos = list(gige.EnumerateAllDevices())
            if infos:
                camera = pylon.InstantCamera(factory.CreateDevice(infos[0]))
                camera.Open()
                return camera, infos[0]
        except Exception as exc:
            print(f"probe: open attempt {attempt}/{retries}: {type(exc).__name__}: {exc}", flush=True)
        if attempt < retries:
            time.sleep(delay)
    raise RuntimeError("tidak ada kamera GigE yang bisa dibuka")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "phase": "F0",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "args": vars(args),
        "host": {
            "hostname": os.uname().nodename,
            "uname": " ".join(os.uname()),
            "packet_size": args.packet_size,
        },
        "host_tuning_check": {},
    }
    if args.host_tuning_check:
        try:
            report["host_tuning_check"] = {"path": args.host_tuning_check, "output": Path(args.host_tuning_check).read_text(encoding="utf-8")}
        except Exception as exc:
            report["host_tuning_check"] = {"path": args.host_tuning_check, "error": str(exc)}
    camera = None
    try:
        camera, info = open_camera(args.retries, args.delay)
        report["device"] = {
            "model": str(getattr(info, "ModelName", "")),
            "serial": str(getattr(info, "SerialNumber", "")),
            "ip": str(getattr(info, "IpAddress", "")),
        }
        report["production_base"] = configure_production(camera, args)
        report["node_snapshot"] = collect_node_snapshot(camera)

        fields: list[dict] = []
        if args.skip_microbench:
            report["gamma"] = {}
        else:
            gamma_fields, gamma_summary = measure_gamma_selector_and_value(camera, args.iterations)
            fields.extend(gamma_fields)
            fields.append(measure_field(camera, "exposure_us", "ExposureTimeAbs", "float", args.iterations))
            fields.append(measure_field(camera, "gain_raw", "GainRaw", "int", args.iterations))
            fields.append(measure_field(camera, "black_level_raw", "BlackLevelRaw", "int", args.iterations))
            fields.append(measure_field(camera, "digital_shift", "DigitalShift", "int", args.iterations))
            fields.append(measure_field(camera, "light_source_selector", "LightSourceSelector", "enum", args.iterations, explicit_test="Tungsten"))
            fields.append(measure_field(camera, "color_transformation_matrix_factor", "ColorTransformationMatrixFactor", "float", args.iterations, explicit_test=0.953125))
            fields.append(measure_field(camera, "color_adjustment_enable", "ColorAdjustmentEnable", "bool", args.iterations, explicit_test=False))
            fields.append(measure_field(camera, "balance_white_auto", "BalanceWhiteAuto", "enum", args.iterations, explicit_test="Once"))
            for channel in ("Red", "Green", "Blue"):
                fields.append(measure_field(camera, "balance_ratio_abs", "BalanceRatioAbs", "float", args.iterations, "BalanceRatioSelector", channel, increment=1.0 / 64.0))
                fields.append(measure_field(camera, "balance_ratio_raw", "BalanceRatioRaw", "int", args.iterations, "BalanceRatioSelector", channel))
            for sector in ("Red", "Yellow", "Green", "Cyan", "Blue", "Magenta"):
                fields.append(measure_field(camera, "color_adjustment_hue", "ColorAdjustmentHue", "float", args.iterations, "ColorAdjustmentSelector", sector, increment=1.0 / 32.0))
                fields.append(measure_field(camera, "color_adjustment_saturation", "ColorAdjustmentSaturation", "float", args.iterations, "ColorAdjustmentSelector", sector, increment=1.0 / 128.0))
            report["gamma"] = gamma_summary
        report["fields"] = fields

        # Streaming test runs after restoring every microbenchmark value.
        report["streaming"] = streaming_gap_test(camera, args, output_dir)
        report["restored_base_after_streaming"] = {
            "exposure_us": read_value(get_param(camera, "ExposureTimeAbs")),
            "gain_raw": read_value(get_param(camera, "GainRaw")),
            "gamma_selector": read_value(get_param(camera, "GammaSelector")),
            "gamma_enable": read_value(get_param(camera, "GammaEnable")),
            "balance_ratio_selector": read_value(get_param(camera, "BalanceRatioSelector")),
            "color_adjustment_selector": read_value(get_param(camera, "ColorAdjustmentSelector")),
            "light_source_selector": read_value(get_param(camera, "LightSourceSelector")),
        }
    except Exception as exc:
        report["fatal_error"] = f"{type(exc).__name__}: {exc}"
        print(f"probe fatal: {report['fatal_error']}", file=sys.stderr, flush=True)
    finally:
        if camera is not None:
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

    stamp = utc_stamp()
    json_path = output_dir / f"settings_probe_{stamp}.json"
    md_path = output_dir / f"settings_probe_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    write_markdown(md_path, report)
    print(f"report_json={json_path}")
    print(f"report_md={md_path}")
    print(f"fatal_error={report.get('fatal_error', '')}")
    print(f"streaming_ok={report.get('streaming', {}).get('ok')}")
    return 1 if report.get("fatal_error") else 0


if __name__ == "__main__":
    sys.exit(main())
