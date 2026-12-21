"""Skema setting kamera dan validator untuk mailbox settings v1.

F1 membekukan nama field, tipe, grup, level, risiko, selector, enum, rentang,
dan aturan silang. RT C++ tetap menjadi validator otoritatif saat apply.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable

from . import shm

SETTINGS_MAGIC = 0x50545353
SETTINGS_LAYOUT_VERSION = 1
SETTINGS_HEADER_SIZE = 128
SETTINGS_ENTRY_SIZE = 32
SETTINGS_MAX_REQUEST_ENTRIES = 16
SETTINGS_MAX_APPLY_ENTRIES = 4
SETTINGS_MAX_SNAPSHOT_ENTRIES = 128
SETTINGS_REQUEST_OFFSET = 128
SETTINGS_ACK_OFFSET = 640
SETTINGS_SNAPSHOT_META_OFFSET = 1152
SETTINGS_SNAPSHOT_META_SIZE = 256
SETTINGS_SNAPSHOT_ENTRIES_OFFSET = 1408
SETTINGS_SHM_SIZE = 16384

SETTINGS_MAGIC_OFFSET = 0
SETTINGS_VERSION_OFFSET = 4
SETTINGS_GENERATION_OFFSET = 8
SETTINGS_REQUEST_ID_OFFSET = 16
SETTINGS_REQUEST_MODE_OFFSET = 24
SETTINGS_REQUEST_COUNT_OFFSET = 28
SETTINGS_ACK_ID_OFFSET = 32
SETTINGS_ACK_STATE_OFFSET = 40
SETTINGS_ACK_ERROR_OFFSET = 44
SETTINGS_ACK_COUNT_OFFSET = 48
SETTINGS_SNAPSHOT_SEQ_OFFSET = 56
SETTINGS_SNAPSHOT_SEQLOCK_OFFSET = 64
SETTINGS_SNAPSHOT_COUNT_OFFSET = 68

SETTINGS_DEVICE_MODEL_MAX = 64
SETTINGS_DEVICE_SERIAL_MAX = 32
SETTINGS_DEVICE_FIRMWARE_MAX = 96

MODE_LIVE = 0
MODE_TUNING = 1
MODE_NAMES = {MODE_LIVE: "live", MODE_TUNING: "tuning"}
MODE_BY_NAME = {"live": MODE_LIVE, "tuning": MODE_TUNING}

ACK_PENDING = 0
ACK_APPLIED = 1
ACK_REJECTED = 2
ACK_FAILED = 3

ERR_OK = 0
ERR_INVALID_REQUEST = 1
ERR_UNKNOWN_FIELD = 2
ERR_UNSUPPORTED_FIELD = 3
ERR_READ_ONLY_FIELD = 4
ERR_OUT_OF_RANGE = 5
ERR_INVALID_ENUM = 6
ERR_INVALID_SELECTOR = 7
ERR_BATCH_TOO_LARGE = 8
ERR_NOT_ALLOWED_IN_MODE = 9
ERR_INVALID_VALUE = 10
ERR_CAMERA_NOT_READY = 11
ERR_WRITE_FAILED = 12
ERR_READBACK_MISMATCH = 13
ERR_ROLLBACK_INCOMPLETE = 14
ERR_GENERATION_MISMATCH = 15
ERR_EMPTY_BATCH = 16
ERR_INVALID_TYPE = 17
ERR_NOT_ALIGNED = 18

KIND_FLOAT = 1
KIND_INT = 2
KIND_BOOL = 3
KIND_ENUM = 4
KIND_COMMAND = 5

GROUP_IMAGE_LIGHTING = 0
GROUP_COLOR = 1
GROUP_ACQUISITION = 2
GROUP_CAMERA_STATUS = 3

LEVEL_DEFAULT = 0
LEVEL_ADVANCED = 1

RISK_LIVE_SAFE = 0
RISK_TUNING_ONLY = 1
RISK_STRUCTURAL = 2
RISK_READ_ONLY = 3

GROUP_NAMES = {
    GROUP_IMAGE_LIGHTING: "image_lighting",
    GROUP_COLOR: "color",
    GROUP_ACQUISITION: "acquisition",
    GROUP_CAMERA_STATUS: "camera_status",
}
LEVEL_NAMES = {LEVEL_DEFAULT: "default", LEVEL_ADVANCED: "advanced"}
RISK_NAMES = {
    RISK_LIVE_SAFE: "live_safe",
    RISK_TUNING_ONLY: "tuning_only",
    RISK_STRUCTURAL: "structural",
    RISK_READ_ONLY: "read_only",
}


class FieldId(IntEnum):
    EXPOSURE_AUTO = 1
    EXPOSURE_US = 2
    GAIN_AUTO = 3
    GAIN_RAW = 4
    AUTO_FUNCTION_PROFILE = 5
    AUTO_TARGET_VALUE = 6
    AUTO_GAIN_LOWER_LIMIT = 7
    AUTO_GAIN_UPPER_LIMIT = 8
    AUTO_EXPOSURE_LOWER_LIMIT = 9
    AUTO_EXPOSURE_UPPER_LIMIT = 10
    BLACK_LEVEL_RAW = 11
    DIGITAL_SHIFT = 12
    GAMMA_ENABLE = 13
    GAMMA_SELECTOR = 14
    GAMMA_VALUE = 15
    BALANCE_WHITE_AUTO = 16
    BALANCE_RATIO_ABS = 17
    BALANCE_RATIO_RAW = 18
    LIGHT_SOURCE_SELECTOR = 19
    COLOR_MATRIX_FACTOR = 20
    COLOR_ADJUSTMENT_ENABLE = 21
    COLOR_ADJUSTMENT_HUE = 22
    COLOR_ADJUSTMENT_SATURATION = 23
    AUTO_AOI_WIDTH = 24
    AUTO_AOI_HEIGHT = 25
    AUTO_AOI_OFFSET_X = 26
    AUTO_AOI_OFFSET_Y = 27
    BALANCE_WHITE_RESET = 28
    PIXEL_FORMAT = 29
    WIDTH = 30
    HEIGHT = 31
    OFFSET_X = 32
    OFFSET_Y = 33
    FRAME_RATE_HZ = 34
    TRIGGER_MODE = 35
    TRIGGER_SOURCE = 36
    TEMPERATURE_ABS = 37
    LAST_ERROR = 38
    READOUT_TIME_US = 39
    RESULTING_FRAME_PERIOD_US = 40
    RESULTING_FRAME_RATE_HZ = 41
    PAYLOAD_SIZE = 42
    LINE_STATUS_ALL = 43


class SelectorId(IntEnum):
    NONE = 0
    RED = 1
    GREEN = 2
    BLUE = 3
    YELLOW = 4
    CYAN = 5
    MAGENTA = 6
    AOI1 = 7
    AOI2 = 8


SELECTOR_NAMES = {
    SelectorId.NONE: "none",
    SelectorId.RED: "Red",
    SelectorId.GREEN: "Green",
    SelectorId.BLUE: "Blue",
    SelectorId.YELLOW: "Yellow",
    SelectorId.CYAN: "Cyan",
    SelectorId.MAGENTA: "Magenta",
    SelectorId.AOI1: "AOI1",
    SelectorId.AOI2: "AOI2",
}
SELECTOR_BY_NAME = {
    "none": SelectorId.NONE,
    "red": SelectorId.RED,
    "green": SelectorId.GREEN,
    "blue": SelectorId.BLUE,
    "yellow": SelectorId.YELLOW,
    "cyan": SelectorId.CYAN,
    "magenta": SelectorId.MAGENTA,
    "aoi1": SelectorId.AOI1,
    "aoi2": SelectorId.AOI2,
}

ENUM_AUTO_MODES = ("Off", "Once", "Continuous")
ENUM_AUTO_FUNCTION_PROFILE = ("GainMinimum", "ExposureMinimum")
ENUM_GAMMA_SELECTOR = ("User", "sRGB")
ENUM_LIGHT_SOURCE = ("Off", "Custom", "Daylight", "Tungsten", "Daylight6500K")
ENUM_PIXEL_FORMAT = (
    "Mono8",
    "BayerRG8",
    "BayerRG12",
    "BayerRG12Packed",
    "YUV422Packed",
    "YUV422_YUYV_Packed",
)
ENUM_TRIGGER_MODE = ("Off", "On")
ENUM_TRIGGER_SOURCE = ("Software", "Line1", "Line3", "Action1")
ENUM_LAST_ERROR = (
    "NoError",
    "Overtrigger",
    "Userset",
    "InvalidParameter",
    "OverTemperature",
    "PowerFailure",
    "InsufficientTriggerWidth",
    "UserDefPixFailure",
)

RGB = (int(SelectorId.RED), int(SelectorId.GREEN), int(SelectorId.BLUE))
SIX_COLORS = (
    int(SelectorId.RED),
    int(SelectorId.YELLOW),
    int(SelectorId.GREEN),
    int(SelectorId.CYAN),
    int(SelectorId.BLUE),
    int(SelectorId.MAGENTA),
)
AOI_SELECTORS = (int(SelectorId.AOI1), int(SelectorId.AOI2))
NO_SELECTOR = (int(SelectorId.NONE),)


@dataclass(frozen=True)
class FieldSpec:
    key: str
    field_id: int
    node: str
    kind: int
    group: int
    level: int
    risk: int
    min_value: float
    max_value: float
    increment: float
    default: object
    selectors: tuple[int, ...] = NO_SELECTOR
    enum_values: tuple[str, ...] = ()
    unit: str = ""

    @property
    def group_name(self) -> str:
        return GROUP_NAMES[self.group]

    @property
    def level_name(self) -> str:
        return LEVEL_NAMES[self.level]

    @property
    def risk_name(self) -> str:
        return RISK_NAMES[self.risk]

    def selector_names(self) -> tuple[str, ...]:
        return tuple(SELECTOR_NAMES[SelectorId(value)] for value in self.selectors)

    def to_public_dict(self) -> dict:
        return {
            "key": self.key,
            "field_id": self.field_id,
            "node": self.node,
            "kind": self.kind,
            "group": self.group_name,
            "level": self.level_name,
            "risk": self.risk_name,
            "min": self.min_value,
            "max": self.max_value,
            "increment": self.increment,
            "default": self.default,
            "selectors": list(self.selector_names()),
            "enum": list(self.enum_values),
            "unit": self.unit,
        }


def _spec(
    key: str,
    field_id: FieldId,
    node: str,
    kind: int,
    group: int,
    level: int,
    risk: int,
    min_value: float,
    max_value: float,
    increment: float,
    default: object,
    *,
    selectors: tuple[int, ...] = NO_SELECTOR,
    enum_values: tuple[str, ...] = (),
    unit: str = "",
) -> FieldSpec:
    return FieldSpec(
        key=key,
        field_id=int(field_id),
        node=node,
        kind=kind,
        group=group,
        level=level,
        risk=risk,
        min_value=min_value,
        max_value=max_value,
        increment=increment,
        default=default,
        selectors=selectors,
        enum_values=enum_values,
        unit=unit,
    )


_SPECS = [
    _spec("exposure_auto", FieldId.EXPOSURE_AUTO, "ExposureAuto", KIND_ENUM, GROUP_IMAGE_LIGHTING, LEVEL_DEFAULT, RISK_TUNING_ONLY, 0, 0, 0, "Off", enum_values=ENUM_AUTO_MODES),
    _spec("exposure_us", FieldId.EXPOSURE_US, "ExposureTimeAbs", KIND_FLOAT, GROUP_IMAGE_LIGHTING, LEVEL_DEFAULT, RISK_LIVE_SAFE, 200.0, 38000.0, 1.0, 38000.0, unit="us"),
    _spec("gain_auto", FieldId.GAIN_AUTO, "GainAuto", KIND_ENUM, GROUP_IMAGE_LIGHTING, LEVEL_DEFAULT, RISK_TUNING_ONLY, 0, 0, 0, "Off", enum_values=ENUM_AUTO_MODES),
    _spec("gain_raw", FieldId.GAIN_RAW, "GainRaw", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_DEFAULT, RISK_LIVE_SAFE, 0, 360, 1, 238),
    _spec("auto_function_profile", FieldId.AUTO_FUNCTION_PROFILE, "AutoFunctionProfile", KIND_ENUM, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_TUNING_ONLY, 0, 0, 0, "GainMinimum", enum_values=ENUM_AUTO_FUNCTION_PROFILE),
    _spec("auto_target_value", FieldId.AUTO_TARGET_VALUE, "AutoTargetValue", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_TUNING_ONLY, 50, 205, 1, 110),
    _spec("auto_gain_lower_limit", FieldId.AUTO_GAIN_LOWER_LIMIT, "AutoGainRawLowerLimit", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_TUNING_ONLY, 0, 239, 1, 0),
    _spec("auto_gain_upper_limit", FieldId.AUTO_GAIN_UPPER_LIMIT, "AutoGainRawUpperLimit", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_TUNING_ONLY, 0, 360, 1, 360),
    _spec("auto_exposure_lower_limit", FieldId.AUTO_EXPOSURE_LOWER_LIMIT, "AutoExposureTimeAbsLowerLimit", KIND_FLOAT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_TUNING_ONLY, 34.0, 500000.0, 1.0, 200.0, unit="us"),
    _spec("auto_exposure_upper_limit", FieldId.AUTO_EXPOSURE_UPPER_LIMIT, "AutoExposureTimeAbsUpperLimit", KIND_FLOAT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_TUNING_ONLY, 80.0, 10000000.0, 1.0, 38000.0, unit="us"),
    _spec("black_level_raw", FieldId.BLACK_LEVEL_RAW, "BlackLevelRaw", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_LIVE_SAFE, 0, 511, 1, 0),
    _spec("digital_shift", FieldId.DIGITAL_SHIFT, "DigitalShift", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_LIVE_SAFE, 0, 4, 1, 0),
    _spec("gamma_enable", FieldId.GAMMA_ENABLE, "GammaEnable", KIND_BOOL, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_LIVE_SAFE, 0, 1, 1, True),
    _spec("gamma_selector", FieldId.GAMMA_SELECTOR, "GammaSelector", KIND_ENUM, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_READ_ONLY, 0, 0, 0, "sRGB", enum_values=ENUM_GAMMA_SELECTOR),
    _spec("gamma_value", FieldId.GAMMA_VALUE, "Gamma", KIND_FLOAT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_READ_ONLY, 0.0, 3.999985, 0.0, 1.0),
    _spec("balance_white_auto", FieldId.BALANCE_WHITE_AUTO, "BalanceWhiteAuto", KIND_ENUM, GROUP_COLOR, LEVEL_DEFAULT, RISK_TUNING_ONLY, 0, 0, 0, "Off", enum_values=ENUM_AUTO_MODES),
    _spec("balance_ratio_abs", FieldId.BALANCE_RATIO_ABS, "BalanceRatioAbs", KIND_FLOAT, GROUP_COLOR, LEVEL_DEFAULT, RISK_LIVE_SAFE, 0.0, 15.984375, 1.0 / 64.0, 1.0, selectors=RGB),
    _spec("balance_ratio_raw", FieldId.BALANCE_RATIO_RAW, "BalanceRatioRaw", KIND_INT, GROUP_COLOR, LEVEL_DEFAULT, RISK_LIVE_SAFE, 0, 1023, 1, 64, selectors=RGB),
    _spec("light_source_selector", FieldId.LIGHT_SOURCE_SELECTOR, "LightSourceSelector", KIND_ENUM, GROUP_COLOR, LEVEL_DEFAULT, RISK_LIVE_SAFE, 0, 0, 0, "Daylight", enum_values=ENUM_LIGHT_SOURCE),
    _spec("color_matrix_factor", FieldId.COLOR_MATRIX_FACTOR, "ColorTransformationMatrixFactor", KIND_FLOAT, GROUP_COLOR, LEVEL_ADVANCED, RISK_LIVE_SAFE, 0.0, 1.0, 1.0 / 65536.0, 1.0),
    _spec("color_adjustment_enable", FieldId.COLOR_ADJUSTMENT_ENABLE, "ColorAdjustmentEnable", KIND_BOOL, GROUP_COLOR, LEVEL_ADVANCED, RISK_LIVE_SAFE, 0, 1, 1, True),
    _spec("color_adjustment_hue", FieldId.COLOR_ADJUSTMENT_HUE, "ColorAdjustmentHue", KIND_FLOAT, GROUP_COLOR, LEVEL_ADVANCED, RISK_LIVE_SAFE, -4.0, 3.96875, 1.0 / 32.0, 0.0, selectors=SIX_COLORS),
    _spec("color_adjustment_saturation", FieldId.COLOR_ADJUSTMENT_SATURATION, "ColorAdjustmentSaturation", KIND_FLOAT, GROUP_COLOR, LEVEL_ADVANCED, RISK_LIVE_SAFE, 0.0, 1.9921875, 1.0 / 128.0, 1.0, selectors=SIX_COLORS),
    _spec("auto_aoi_width", FieldId.AUTO_AOI_WIDTH, "AutoFunctionAOIWidth", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_STRUCTURAL, 1, 1928, 1, 1920, selectors=AOI_SELECTORS),
    _spec("auto_aoi_height", FieldId.AUTO_AOI_HEIGHT, "AutoFunctionAOIHeight", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_STRUCTURAL, 1, 1208, 1, 1200, selectors=AOI_SELECTORS),
    _spec("auto_aoi_offset_x", FieldId.AUTO_AOI_OFFSET_X, "AutoFunctionAOIOffsetX", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_STRUCTURAL, 0, 16, 1, 8, selectors=AOI_SELECTORS),
    _spec("auto_aoi_offset_y", FieldId.AUTO_AOI_OFFSET_Y, "AutoFunctionAOIOffsetY", KIND_INT, GROUP_IMAGE_LIGHTING, LEVEL_ADVANCED, RISK_STRUCTURAL, 0, 16, 1, 8, selectors=AOI_SELECTORS),
    _spec("balance_white_reset", FieldId.BALANCE_WHITE_RESET, "BalanceWhiteReset", KIND_COMMAND, GROUP_COLOR, LEVEL_ADVANCED, RISK_TUNING_ONLY, 0, 0, 0, 0),
    _spec("pixel_format", FieldId.PIXEL_FORMAT, "PixelFormat", KIND_ENUM, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 0, 0, 0, "BayerRG8", enum_values=ENUM_PIXEL_FORMAT),
    _spec("width", FieldId.WIDTH, "Width", KIND_INT, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 2, 1928, 2, 1920),
    _spec("height", FieldId.HEIGHT, "Height", KIND_INT, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 2, 1208, 2, 1200),
    _spec("offset_x", FieldId.OFFSET_X, "OffsetX", KIND_INT, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 0, 16, 2, 8),
    _spec("offset_y", FieldId.OFFSET_Y, "OffsetY", KIND_INT, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 0, 16, 2, 8),
    _spec("frame_rate_hz", FieldId.FRAME_RATE_HZ, "AcquisitionFrameRateAbs", KIND_FLOAT, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 0.006984919335636941, 1000000.0, 0.0, 25.0, unit="Hz"),
    _spec("trigger_mode", FieldId.TRIGGER_MODE, "TriggerMode", KIND_ENUM, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 0, 0, 0, "Off", enum_values=ENUM_TRIGGER_MODE),
    _spec("trigger_source", FieldId.TRIGGER_SOURCE, "TriggerSource", KIND_ENUM, GROUP_ACQUISITION, LEVEL_DEFAULT, RISK_STRUCTURAL, 0, 0, 0, "Software", enum_values=ENUM_TRIGGER_SOURCE),
    _spec("temperature_abs", FieldId.TEMPERATURE_ABS, "TemperatureAbs", KIND_FLOAT, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, -1e12, 1e12, 0.0, None),
    _spec("last_error", FieldId.LAST_ERROR, "LastError", KIND_ENUM, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, 0, 0, 0, "NoError", enum_values=ENUM_LAST_ERROR),
    _spec("readout_time_us", FieldId.READOUT_TIME_US, "ReadoutTimeAbs", KIND_FLOAT, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, -1e12, 1e12, 0.0, None, unit="us"),
    _spec("resulting_frame_period_us", FieldId.RESULTING_FRAME_PERIOD_US, "ResultingFramePeriodAbs", KIND_FLOAT, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, -1e12, 1e12, 0.0, None, unit="us"),
    _spec("resulting_frame_rate_hz", FieldId.RESULTING_FRAME_RATE_HZ, "ResultingFrameRateAbs", KIND_FLOAT, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, -1e12, 1e12, 0.0, None, unit="Hz"),
    _spec("payload_size", FieldId.PAYLOAD_SIZE, "PayloadSize", KIND_INT, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, 0, 4294967295, 1, 2304000),
    _spec("line_status_all", FieldId.LINE_STATUS_ALL, "LineStatusAll", KIND_INT, GROUP_CAMERA_STATUS, LEVEL_DEFAULT, RISK_READ_ONLY, 0, 4294967295, 1, 0),
]

SCHEMA: dict[str, FieldSpec] = {spec.key: spec for spec in _SPECS}
FIELD_BY_ID: dict[int, FieldSpec] = {spec.field_id: spec for spec in _SPECS}


def spec_for(key_or_id: str | int) -> FieldSpec:
    if isinstance(key_or_id, str):
        return SCHEMA[key_or_id]
    return FIELD_BY_ID[int(key_or_id)]


def selector_id_for(selector: str | int | SelectorId = "none") -> int:
    if isinstance(selector, SelectorId):
        return int(selector)
    if isinstance(selector, int):
        if int(selector) in {int(item) for item in SelectorId}:
            return int(selector)
        raise ValueError(f"selector id tidak dikenal: {selector}")
    key = str(selector).strip().lower()
    if key not in SELECTOR_BY_NAME:
        raise ValueError(f"selector tidak dikenal: {selector}")
    return int(SELECTOR_BY_NAME[key])


def make_entry(key_or_id: str | int, value: object = 0, selector: str | int | SelectorId = "none") -> shm.SettingsEntry:
    """Buat SettingsEntry; enum menerima symbolic string atau indeks."""
    spec = spec_for(key_or_id)
    selector_id = selector_id_for(selector)
    entry = shm.SettingsEntry(field_id=spec.field_id, selector_id=selector_id)
    if spec.kind == KIND_FLOAT:
        entry.value_f64 = float(value)
    elif spec.kind == KIND_INT:
        entry.value_i64 = int(value)
    elif spec.kind == KIND_BOOL:
        entry.value_i64 = int(bool(value)) if isinstance(value, bool) else int(value)
    elif spec.kind == KIND_ENUM:
        if isinstance(value, str):
            try:
                entry.value_i64 = spec.enum_values.index(value)
            except ValueError as exc:
                raise ValueError(f"enum tidak dikenal untuk {spec.key}: {value}") from exc
        else:
            entry.value_i64 = int(value)
    elif spec.kind == KIND_COMMAND:
        entry.value_i64 = int(value)
    else:
        raise ValueError(f"kind tidak dikenal: {spec.kind}")
    return entry


def value_of(entry: shm.SettingsEntry) -> object:
    spec = spec_for(int(entry.field_id))
    if spec.kind == KIND_FLOAT:
        return float(entry.value_f64)
    if spec.kind == KIND_BOOL:
        return bool(entry.value_i64)
    if spec.kind == KIND_ENUM:
        index = int(entry.value_i64)
        if 0 <= index < len(spec.enum_values):
            return spec.enum_values[index]
        return index
    return int(entry.value_i64)


@dataclass
class ValidationResult:
    ok: bool = True
    error_code: int = ERR_OK
    field_id: int = 0
    selector_id: int = 0
    entry_index: int = 0
    message: str = ""


def _error(code: int, spec: FieldSpec | None = None, entry: shm.SettingsEntry | None = None, index: int = 0, message: str = "") -> ValidationResult:
    return ValidationResult(
        ok=False,
        error_code=code,
        field_id=spec.field_id if spec is not None else (int(entry.field_id) if entry is not None else 0),
        selector_id=int(entry.selector_id) if entry is not None else 0,
        entry_index=index,
        message=message or f"settings error {code}",
    )


def _is_aligned(value: float, spec: FieldSpec) -> bool:
    if spec.increment <= 0:
        return True
    ratio = (float(value) - float(spec.min_value)) / float(spec.increment)
    return abs(ratio - round(ratio)) <= 1e-5


def validate_entry(entry: shm.SettingsEntry, mode: int = MODE_LIVE) -> ValidationResult:
    if mode not in (MODE_LIVE, MODE_TUNING):
        return _error(ERR_INVALID_REQUEST, message="mode tidak valid")
    spec = FIELD_BY_ID.get(int(entry.field_id))
    if spec is None:
        return _error(ERR_UNKNOWN_FIELD, entry=entry)
    if int(entry.selector_id) < 0 or int(entry.selector_id) not in spec.selectors:
        return _error(ERR_INVALID_SELECTOR, spec, entry)
    if spec.risk == RISK_STRUCTURAL:
        return _error(ERR_UNSUPPORTED_FIELD, spec, entry)
    if spec.risk == RISK_READ_ONLY:
        return _error(ERR_READ_ONLY_FIELD, spec, entry)
    if spec.risk == RISK_TUNING_ONLY and mode == MODE_LIVE:
        auto_mode = spec.field_id in {int(FieldId.EXPOSURE_AUTO), int(FieldId.GAIN_AUTO), int(FieldId.BALANCE_WHITE_AUTO)}
        if not (auto_mode and int(entry.value_i64) == 0):
            return _error(ERR_NOT_ALLOWED_IN_MODE, spec, entry)

    if spec.kind == KIND_FLOAT:
        value = float(entry.value_f64)
        if not math.isfinite(value):
            return _error(ERR_INVALID_VALUE, spec, entry)
        if value < spec.min_value - 1e-9 or value > spec.max_value + 1e-9:
            return _error(ERR_OUT_OF_RANGE, spec, entry)
        if not _is_aligned(value, spec):
            return _error(ERR_NOT_ALIGNED, spec, entry)
    elif spec.kind == KIND_INT:
        value = int(entry.value_i64)
        if value < spec.min_value - 1e-9 or value > spec.max_value + 1e-9:
            return _error(ERR_OUT_OF_RANGE, spec, entry)
        if not _is_aligned(float(value), spec):
            return _error(ERR_NOT_ALIGNED, spec, entry)
    elif spec.kind == KIND_BOOL:
        if int(entry.value_i64) not in (0, 1):
            return _error(ERR_INVALID_VALUE, spec, entry)
    elif spec.kind == KIND_ENUM:
        index = int(entry.value_i64)
        if index < 0 or index >= len(spec.enum_values):
            return _error(ERR_INVALID_ENUM, spec, entry)
    elif spec.kind == KIND_COMMAND:
        if int(entry.value_i64) != 0:
            return _error(ERR_INVALID_VALUE, spec, entry)
    else:
        return _error(ERR_INVALID_TYPE, spec, entry)
    return ValidationResult(ok=True, field_id=spec.field_id, selector_id=int(entry.selector_id))


def validate_batch(entries: Iterable[shm.SettingsEntry], mode: int = MODE_LIVE, fps_cap: float = 25.0) -> ValidationResult:
    entries_list = list(entries)
    if mode not in (MODE_LIVE, MODE_TUNING) or not (fps_cap > 0):
        return _error(ERR_INVALID_REQUEST, message="mode atau fps_cap tidak valid")
    if not entries_list:
        return _error(ERR_EMPTY_BATCH, message="batch kosong")
    if len(entries_list) > SETTINGS_MAX_REQUEST_ENTRIES:
        return _error(ERR_BATCH_TOO_LARGE, message="melebihi 16 entry")
    if len(entries_list) > SETTINGS_MAX_APPLY_ENTRIES:
        return _error(ERR_BATCH_TOO_LARGE, message="batch live/tuning melebihi 4 entry")

    result = ValidationResult(ok=True)
    seen: dict[int, tuple[int, shm.SettingsEntry]] = {}
    for index, entry in enumerate(entries_list):
        result = validate_entry(entry, mode)
        if not result.ok:
            result.entry_index = index
            return result
        seen[int(entry.field_id)] = (index, entry)

    max_exposure = 0.95 * 1000000.0 / float(fps_cap)
    if int(FieldId.EXPOSURE_US) in seen:
        index, entry = seen[int(FieldId.EXPOSURE_US)]
        if float(entry.value_f64) > max_exposure + 1e-6:
            return _error(ERR_OUT_OF_RANGE, spec_for(int(FieldId.EXPOSURE_US)), entry, index, "exposure melebihi batas fps")
    if int(FieldId.AUTO_GAIN_LOWER_LIMIT) in seen and int(FieldId.AUTO_GAIN_UPPER_LIMIT) in seen:
        lower = int(seen[int(FieldId.AUTO_GAIN_LOWER_LIMIT)][1].value_i64)
        upper_index, upper_entry = seen[int(FieldId.AUTO_GAIN_UPPER_LIMIT)]
        if lower > int(upper_entry.value_i64):
            return _error(ERR_OUT_OF_RANGE, spec_for(int(FieldId.AUTO_GAIN_UPPER_LIMIT)), upper_entry, upper_index)
    if int(FieldId.AUTO_EXPOSURE_LOWER_LIMIT) in seen and int(FieldId.AUTO_EXPOSURE_UPPER_LIMIT) in seen:
        lower = float(seen[int(FieldId.AUTO_EXPOSURE_LOWER_LIMIT)][1].value_f64)
        upper_index, upper_entry = seen[int(FieldId.AUTO_EXPOSURE_UPPER_LIMIT)]
        if lower > float(upper_entry.value_f64):
            return _error(ERR_OUT_OF_RANGE, spec_for(int(FieldId.AUTO_EXPOSURE_UPPER_LIMIT)), upper_entry, upper_index)
    return result


def schema_public() -> dict[str, dict]:
    """Skema siap kirim untuk HMI; daftar field tetap satu sumber."""
    return {spec.key: spec.to_public_dict() for spec in _SPECS}
