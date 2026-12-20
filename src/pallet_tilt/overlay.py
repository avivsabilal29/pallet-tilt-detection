"""Overlay hasil deteksi: garis, bbox, sudut, offset, dan label OK/NG."""

from __future__ import annotations

import cv2
import numpy as np

from .decision import Verdict

_COLORS = {
    Verdict.OK: (0, 180, 0),
    Verdict.NG: (0, 0, 230),
    Verdict.NO_DETECTION: (0, 140, 255),
    Verdict.FAILSAFE: (255, 0, 255),
}


def _as_bgr(frame: np.ndarray) -> np.ndarray:
    if frame.ndim == 2:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    return frame.copy()


def draw_overlay(
    frame: np.ndarray,
    *,
    verdict: Verdict,
    tilt_deg: float | None = None,
    offset: tuple[float, float] | None = None,
    lines=(),
    bbox: tuple[float, float, float, float, float] | None = None,
    extra_text: str | None = None,
) -> np.ndarray:
    """Gambar garis, bbox, dan teks status pada salinan frame (BGR atau gray)."""
    img = _as_bgr(frame)
    color = _COLORS.get(verdict, (255, 255, 255))

    for x1, y1, x2, y2 in list(lines)[:40]:
        cv2.line(img, (int(x1), int(y1)), (int(x2), int(y2)), color, 2)

    if bbox is not None:
        cx, cy, w, h, angle = (float(v) for v in bbox)
        box = cv2.boxPoints(((cx, cy), (w, h), angle)).astype(np.int32)
        cv2.polylines(img, [box], True, color, 2)
        cv2.circle(img, (int(round(cx)), int(round(cy))), 4, color, -1)

    parts = [str(verdict.name)]
    if tilt_deg is not None:
        parts.append(f"tilt={tilt_deg:+.2f}deg")
    if offset is not None:
        parts.append(f"offset=({float(offset[0]):+.1f},{float(offset[1]):+.1f})px")
    if extra_text:
        parts.append(extra_text)
    cv2.putText(
        img,
        " ".join(parts),
        (16, 36),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        color,
        2,
        cv2.LINE_AA,
    )
    return img
