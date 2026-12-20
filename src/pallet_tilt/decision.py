"""Evaluasi keputusan OK/NG dan fail-safe dari hasil geometri."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any


class Verdict(IntEnum):
    OK = 0
    NG = 1
    NO_DETECTION = 2
    FAILSAFE = 3


REASON_NONE = 0
REASON_TILT = 1 << 0
REASON_OFFSET_X = 1 << 1
REASON_OFFSET_Y = 1 << 2
REASON_NO_DETECTION = 1 << 3
REASON_FAILSAFE = 1 << 4


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    result: str
    reason: str
    tilt_deg: float | None = None
    offset_x_px: float | None = None
    offset_y_px: float | None = None


def _read_thresholds(thresholds: Any) -> tuple[float, float]:
    if hasattr(thresholds, "max_tilt_deg") and hasattr(thresholds, "max_offset_px"):
        max_tilt = float(thresholds.max_tilt_deg)
        max_offset = float(thresholds.max_offset_px)
    elif isinstance(thresholds, dict):
        max_tilt = float(thresholds["max_tilt_deg"])
        max_offset = float(thresholds["max_offset_px"])
    elif isinstance(thresholds, (tuple, list)) and len(thresholds) == 2:
        max_tilt, max_offset = float(thresholds[0]), float(thresholds[1])
    else:
        raise ValueError("thresholds harus punya max_tilt_deg dan max_offset_px")
    if max_tilt <= 0 or max_offset <= 0:
        raise ValueError("threshold harus > 0")
    return max_tilt, max_offset


def _offset_parts(offset) -> tuple[float, float] | None:
    if offset is None:
        return None
    if isinstance(offset, (tuple, list)):
        if len(offset) == 1:
            return float(offset[0]), 0.0
        if len(offset) >= 2:
            return float(offset[0]), float(offset[1])
        raise ValueError("offset tuple kosong")
    return float(offset), 0.0


def evaluate(
    tilt_deg: float | None,
    offset,
    thresholds,
    *,
    failsafe: bool = False,
) -> Decision:
    """Hasilkan Decision dari tilt dan offset; None berarti NO_DETECTION."""
    max_tilt, max_offset = _read_thresholds(thresholds)
    if failsafe:
        return Decision(Verdict.FAILSAFE, "FAILSAFE", "fail-safe aktif")

    tilt = None if tilt_deg is None else float(tilt_deg)
    parts = _offset_parts(offset)
    if tilt is None or parts is None:
        return Decision(Verdict.NO_DETECTION, "NO_DETECTION", "geometri tidak terdeteksi")

    dx, dy = parts
    reasons: list[str] = []
    if abs(tilt) > max_tilt:
        reasons.append(f"tilt {tilt:+.2f} deg > {max_tilt:.2f}")
    if abs(dx) > max_offset:
        reasons.append(f"offset_x {dx:+.1f} px > {max_offset:.1f}")
    if abs(dy) > max_offset:
        reasons.append(f"offset_y {dy:+.1f} px > {max_offset:.1f}")
    if reasons:
        return Decision(Verdict.NG, "NG", "; ".join(reasons), tilt, dx, dy)
    return Decision(Verdict.OK, "OK", "dalam batas", tilt, dx, dy)


def reason_code(decision: Decision, thresholds) -> int:
    """Kode alasan u16 untuk kontrak FrameResult v1 (bitmask)."""
    if decision.verdict is Verdict.FAILSAFE:
        return REASON_FAILSAFE
    if decision.verdict is Verdict.NO_DETECTION:
        return REASON_NO_DETECTION
    if decision.verdict is not Verdict.NG:
        return REASON_NONE
    max_tilt, max_offset = _read_thresholds(thresholds)
    code = 0
    if decision.tilt_deg is not None and abs(decision.tilt_deg) > max_tilt:
        code |= REASON_TILT
    if decision.offset_x_px is not None and abs(decision.offset_x_px) > max_offset:
        code |= REASON_OFFSET_X
    if decision.offset_y_px is not None and abs(decision.offset_y_px) > max_offset:
        code |= REASON_OFFSET_Y
    return code
