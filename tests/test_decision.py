"""Unit test decision OK/NG, NO_DETECTION, dan FAILSAFE."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pallet_tilt.decision import Verdict, evaluate

THRESHOLDS = {"max_tilt_deg": 1.0, "max_offset_px": 20.0}


def test_ok_within_thresholds():
    result = evaluate(0.5, (10.0, -5.0), THRESHOLDS)
    assert result.verdict is Verdict.OK
    assert result.result == "OK"
    assert result.tilt_deg == pytest.approx(0.5)
    assert result.offset_x_px == pytest.approx(10.0)
    assert result.offset_y_px == pytest.approx(-5.0)


def test_boundary_values_are_ok():
    result = evaluate(1.0, (20.0, -20.0), THRESHOLDS)
    assert result.verdict is Verdict.OK


def test_ng_on_tilt():
    result = evaluate(1.01, (0.0, 0.0), THRESHOLDS)
    assert result.verdict is Verdict.NG
    assert result.result == "NG"
    assert "tilt" in result.reason


def test_ng_on_offset_x_and_y():
    assert evaluate(0.0, (20.5, 0.0), THRESHOLDS).verdict is Verdict.NG
    assert evaluate(0.0, (0.0, -20.5), THRESHOLDS).verdict is Verdict.NG


def test_no_detection_when_geometry_missing():
    assert evaluate(None, None, THRESHOLDS).verdict is Verdict.NO_DETECTION
    assert evaluate(0.5, None, THRESHOLDS).verdict is Verdict.NO_DETECTION
    assert evaluate(None, (0.0, 0.0), THRESHOLDS).verdict is Verdict.NO_DETECTION


def test_failsafe_overrides():
    result = evaluate(None, None, THRESHOLDS, failsafe=True)
    assert result.verdict is Verdict.FAILSAFE
    assert result.result == "FAILSAFE"


def test_thresholds_and_scalar_offset_variants():
    obj = SimpleNamespace(max_tilt_deg=1.0, max_offset_px=20.0)
    assert evaluate(0.5, 5.0, obj).verdict is Verdict.OK
    assert evaluate(0.5, 5.0, (1.0, 20.0)).verdict is Verdict.OK
    with pytest.raises(ValueError):
        evaluate(0.5, 5.0, {"max_tilt_deg": 0.0, "max_offset_px": 20.0})
