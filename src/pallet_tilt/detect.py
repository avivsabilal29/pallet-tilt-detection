"""Deteksi klasik: garis dominan (Hough) untuk tilt dan objek (contour) untuk offset."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .geometry import normalize_angle_deg
from .preprocess import threshold_mask


@dataclass(frozen=True)
class TiltDetection:
    tilt_deg: float | None
    num_lines: int
    edges: np.ndarray
    lines: tuple[tuple[int, int, int, int], ...] = ()


@dataclass(frozen=True)
class ObjectDetection:
    center_x: float
    center_y: float
    width: float
    height: float
    angle_deg: float
    mask: np.ndarray


def detect_tilt(
    gray: np.ndarray,
    canny_low: int = 50,
    canny_high: int = 150,
    hough_threshold: int = 120,
    min_line_length: int = 260,
    max_line_gap: int = 25,
    max_abs_angle: float = 20.0,
) -> TiltDetection:
    """Deteksi garis hampir horizontal dan hitung median sudutnya."""
    blur = cv2.GaussianBlur(gray, (5, 5), 1.2)
    edges = cv2.Canny(blur, canny_low, canny_high)
    raw = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 180,
        threshold=hough_threshold,
        minLineLength=min_line_length,
        maxLineGap=max_line_gap,
    )
    if raw is None:
        return TiltDetection(None, 0, edges, ())
    kept_angles: list[float] = []
    kept_lines: list[tuple[int, int, int, int]] = []
    for x1, y1, x2, y2 in raw.reshape(-1, 4):
        ang = normalize_angle_deg(np.degrees(np.arctan2(float(y2 - y1), float(x2 - x1))))
        if abs(ang) <= max_abs_angle:
            kept_angles.append(ang)
            kept_lines.append((int(x1), int(y1), int(x2), int(y2)))
    if not kept_angles:
        return TiltDetection(None, 0, edges, ())
    return TiltDetection(
        tilt_deg=float(np.median(kept_angles)),
        num_lines=len(kept_angles),
        edges=edges,
        lines=tuple(kept_lines),
    )


def detect_object(
    gray: np.ndarray,
    threshold: int = 110,
    close_ksize: int = 25,
    open_ksize: int = 15,
) -> ObjectDetection | None:
    """Cari kontur terbesar lalu hitung minAreaRect sebagai bbox berorientasi."""
    mask = threshold_mask(gray, threshold=threshold, close_ksize=close_ksize, open_ksize=open_ksize)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    biggest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(biggest) <= 0:
        return None
    (cx, cy), (w, h), angle = cv2.minAreaRect(biggest)
    return ObjectDetection(
        center_x=float(cx),
        center_y=float(cy),
        width=float(w),
        height=float(h),
        angle_deg=float(angle),
        mask=mask,
    )
