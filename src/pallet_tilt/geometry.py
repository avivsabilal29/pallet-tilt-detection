"""Perhitungan geometri: normalisasi sudut, median, offset, konversi px ke mm."""

from __future__ import annotations

import numpy as np


def normalize_angle_deg(angle: float) -> float:
    """Lipat sudut ke rentang (-90, 90]."""
    ang = float(angle)
    while ang > 90.0:
        ang -= 180.0
    while ang <= -90.0:
        ang += 180.0
    return ang


def median_tilt(angles) -> float | None:
    """Median sudut garis setelah normalisasi; None bila tidak ada garis."""
    if angles is None:
        return None
    values = [normalize_angle_deg(a) for a in angles]
    if not values:
        return None
    return float(np.median(values))


def default_reference_center(roi) -> tuple[float, float]:
    """Titik tengah ROI dalam koordinat ROI (x=0, y=0 di pojok kiri atas ROI)."""
    x, y, w, h = (int(v) for v in roi)
    if w <= 0 or h <= 0:
        raise ValueError(f"roi tidak valid: {roi!r}")
    return (w / 2.0, h / 2.0)


def measure_offset(obj, reference_center) -> tuple[float, float] | None:
    """Offset pusat objek terhadap referensi (dx, dy) dalam piksel."""
    if obj is None:
        return None
    ref_x, ref_y = float(reference_center[0]), float(reference_center[1])
    return (float(obj.center_x) - ref_x, float(obj.center_y) - ref_y)


def px_to_mm(value_px: float, pixels_per_mm: float) -> float:
    """Konversi jarak piksel ke milimeter berdasarkan kalibrasi pixels_per_mm."""
    scale = float(pixels_per_mm)
    if scale <= 0:
        raise ValueError("pixels_per_mm harus > 0")
    return float(value_px) / scale
