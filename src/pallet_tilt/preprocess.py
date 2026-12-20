"""Pre-processing citra: ROI crop, konversi ke gray, CLAHE, blur, morphology."""

from __future__ import annotations

import cv2
import numpy as np


def crop_roi(frame: np.ndarray, roi) -> np.ndarray:
    """Potong ROI [x, y, w, h] dari frame; tolak ROI di luar batas frame."""
    if frame.ndim < 2:
        raise ValueError("frame harus 2D atau 3D")
    try:
        x, y, w, h = (int(v) for v in roi)
    except Exception as exc:
        raise ValueError(f"roi tidak valid: {roi!r}") from exc
    height, width = frame.shape[:2]
    if w <= 0 or h <= 0:
        raise ValueError(f"roi width/height harus > 0: {roi!r}")
    if x < 0 or y < 0 or x + w > width or y + h > height:
        raise ValueError(f"roi {roi} di luar frame {width}x{height}")
    return frame[y : y + h, x : x + w]


def to_gray(frame: np.ndarray, pixel_format: str = "BayerRG8") -> np.ndarray:
    """Konversi frame 2D atau 3D ke satu kanal uint8."""
    if pixel_format == "BayerRG8":
        return cv2.cvtColor(frame, cv2.COLOR_BayerRG2GRAY)
    if frame.ndim == 2:
        return frame
    if pixel_format in ("BGR", "BGR8"):
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    if pixel_format == "Mono8":
        return frame[:, :, 0]
    raise ValueError(f"pixel_format {pixel_format!r} tidak didukung untuk konversi gray")


def to_bgr(frame: np.ndarray, pixel_format: str = "BayerRG8") -> np.ndarray:
    """Pastikan frame punya tiga kanal BGR (untuk overlay, snapshot, dan PNG)."""
    if frame.ndim == 3:
        return frame
    if pixel_format == "BayerRG8":
        return cv2.cvtColor(frame, cv2.COLOR_BayerRG2BGR)
    return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)


def apply_clahe(gray: np.ndarray, clip_limit: float = 2.0, tile_grid=(8, 8)) -> np.ndarray:
    clahe = cv2.createCLAHE(clipLimit=float(clip_limit), tileGridSize=tuple(tile_grid))
    return clahe.apply(gray)


def smooth(gray: np.ndarray, ksize: int = 5, sigma: float = 1.2) -> np.ndarray:
    return cv2.GaussianBlur(gray, (int(ksize), int(ksize)), float(sigma))


def threshold_mask(
    gray: np.ndarray,
    threshold: int = 110,
    close_ksize: int = 25,
    open_ksize: int = 15,
) -> np.ndarray:
    """Mask biner objek terang dengan morphology close lalu open."""
    _, mask = cv2.threshold(gray, int(threshold), 255, cv2.THRESH_BINARY)
    if close_ksize > 0:
        mask = cv2.morphologyEx(
            mask, cv2.MORPH_CLOSE, np.ones((close_ksize, close_ksize), np.uint8)
        )
    if open_ksize > 0:
        mask = cv2.morphologyEx(
            mask, cv2.MORPH_OPEN, np.ones((open_ksize, open_ksize), np.uint8)
        )
    return mask


def prepare_gray(frame: np.ndarray, pixel_format: str = "BayerRG8", roi=None) -> np.ndarray:
    """Crop ROI (opsional) lalu konversi ke gray."""
    cropped = crop_roi(frame, roi) if roi is not None else frame
    return to_gray(cropped, pixel_format)
