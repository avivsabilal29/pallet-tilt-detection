"""Unit test pipeline geometri pada citra sintetis (kasus spike S2)."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from pallet_tilt import detect, geometry, preprocess

W, H = 1920, 1200
GT_TILT_DEG = 2.8
GT_OFFSET_PX = 40.0
REFERENCE = (W / 2.0, H / 2.0)


def _rotate(point, center, angle_rad):
    x, y = point[0] - center[0], point[1] - center[1]
    ca, sa = np.cos(angle_rad), np.sin(angle_rad)
    return np.array([center[0] + ca * x - sa * y, center[1] + sa * x + ca * y])


def make_synthetic(tilt_deg=GT_TILT_DEG, offset_px=GT_OFFSET_PX):
    rng = np.random.default_rng(7)
    img = np.full((H, W, 3), 45, np.uint8)
    img += rng.integers(-6, 7, img.shape, dtype=np.int16).astype(np.uint8)

    cx, cy = REFERENCE[0] + offset_px, REFERENCE[1]
    angle = np.deg2rad(tilt_deg)
    stack_w, pallet_h, n_pallets = 760, 170, 3
    layer_gap = 12

    for layer in range(n_pallets):
        ly = cy + (layer - (n_pallets - 1) / 2.0) * (pallet_h + layer_gap)
        rect = ((cx, ly), (stack_w, pallet_h), tilt_deg)
        box = cv2.boxPoints(rect).astype(np.int32)
        cv2.fillPoly(img, [box], (150, 150, 150))
        cv2.polylines(img, [box], True, (235, 235, 235), 3)
        for k in range(1, 6):
            x = cx - stack_w / 2 + k * stack_w / 6
            p1 = (x, ly - pallet_h / 2 + 12)
            p2 = (x, ly + pallet_h / 2 - 12)
            rp1 = _rotate(p1, (cx, ly), angle)
            rp2 = _rotate(p2, (cx, ly), angle)
            cv2.line(
                img,
                tuple(np.round(rp1).astype(int)),
                tuple(np.round(rp2).astype(int)),
                (215, 215, 215),
                4,
            )

    cv2.rectangle(img, (40, 900), (300, 1150), (90, 90, 90), 3)
    cv2.line(img, (1550, 120), (1850, 180), (200, 200, 200), 4)
    return img


def test_synthetic_tilt_and_offset():
    img = make_synthetic()
    gray = preprocess.to_gray(img, "BGR8")

    tilt = detect.detect_tilt(gray)
    assert tilt.tilt_deg is not None
    assert tilt.num_lines >= 10
    assert abs(tilt.tilt_deg - GT_TILT_DEG) < 0.3
    assert len(tilt.lines) == tilt.num_lines

    obj = detect.detect_object(gray)
    assert obj is not None
    ref = geometry.default_reference_center((0, 0, W, H))
    dx, dy = geometry.measure_offset(obj, ref)
    assert abs(dx - GT_OFFSET_PX) < 1.0
    assert abs(dy) < 1.0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(91.0, -89.0), (-90.0, 90.0), (180.0, 0.0), (0.0, 0.0), (-95.0, 85.0), (270.0, 90.0)],
)
def test_normalize_angle_deg(raw, expected):
    assert geometry.normalize_angle_deg(raw) == pytest.approx(expected)


def test_median_tilt_and_px_to_mm():
    assert geometry.median_tilt([2.0, 2.5, 3.0]) == pytest.approx(2.5)
    assert geometry.median_tilt([]) is None
    assert geometry.median_tilt(None) is None
    assert geometry.px_to_mm(100.0, 2.0) == pytest.approx(50.0)
    with pytest.raises(ValueError):
        geometry.px_to_mm(10.0, 0.0)


def test_no_detection_on_blank_frame():
    blank = np.zeros((H, W), np.uint8)
    tilt = detect.detect_tilt(blank)
    assert tilt.tilt_deg is None
    assert tilt.num_lines == 0
    assert detect.detect_object(blank) is None


def test_roi_crop_and_bgr_conversion():
    frame = np.zeros((H, W, 3), np.uint8)
    cropped = preprocess.crop_roi(frame, [10, 20, 100, 50])
    assert cropped.shape == (50, 100, 3)
    with pytest.raises(ValueError):
        preprocess.crop_roi(frame, [-1, 0, 10, 10])
    bayer = np.zeros((H, W), np.uint8)
    bgr = preprocess.to_bgr(bayer, "BayerRG8")
    assert bgr.shape == (H, W, 3)
    gray = preprocess.to_gray(bayer, "BayerRG8")
    assert gray.shape == (H, W)
    assert not np.shares_memory(bayer, gray)
    mono = preprocess.to_gray(bayer, "Mono8")
    assert np.shares_memory(bayer, mono)
