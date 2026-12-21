"""Test skema dan validator settings kamera F1."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pallet_tilt import settings, shm


def test_settings_layout_matches_cpp_header() -> None:
    header = (Path(__file__).resolve().parents[1] / "native/include/camera_settings_v1.hpp").read_text(
        encoding="utf-8"
    )

    field_consts = {
        name: int(value)
        for name, value in re.findall(r"\bkField([A-Za-z0-9]+)\s*=\s*(\d+)\s*,", header)
    }
    expected_fields = {re.sub(r"(?<!^)(?=[A-Z])", "_", name).upper(): value for name, value in field_consts.items()}
    assert expected_fields == {member.name: member.value for member in settings.FieldId}

    selector_consts = {
        name: int(value)
        for name, value in re.findall(r"\bkSelector([A-Za-z0-9]+)\s*=\s*(\d+)\s*,", header)
    }
    expected_selectors = {name.upper(): value for name, value in selector_consts.items()}
    assert expected_selectors == {member.name: member.value for member in settings.SelectorId}

    assert settings.SETTINGS_MAGIC == shm.SETTINGS_MAGIC == 0x50545353
    assert settings.SETTINGS_MAGIC_OFFSET == 0
    assert settings.SETTINGS_VERSION_OFFSET == 4
    assert settings.SETTINGS_GENERATION_OFFSET == 8
    assert settings.SETTINGS_REQUEST_ID_OFFSET == 16
    assert settings.SETTINGS_ACK_ID_OFFSET == 32
    assert settings.SETTINGS_ACK_STATE_OFFSET == 40
    assert settings.SETTINGS_SNAPSHOT_SEQLOCK_OFFSET == 64
    assert settings.SETTINGS_SHM_SIZE == shm.SETTINGS_SHM_SIZE == 16384
    assert settings.SETTINGS_ENTRY_SIZE == shm.SETTINGS_ENTRY_SIZE == 32
    assert settings.SETTINGS_ENTRY_SIZE == shm.SETTINGS_ENTRY_ACTUAL_SIZE
    assert settings.SETTINGS_SNAPSHOT_META_SIZE == shm.SETTINGS_SNAPSHOT_META_ACTUAL_SIZE == 256
    assert shm.SETTINGS_ENTRY_OFFSETS == {
        "field_id": 0,
        "selector_id": 2,
        "flags": 4,
        "value_i64": 8,
        "value_f64": 16,
        "error_code": 24,
        "reserved": 28,
    }
    assert settings.SETTINGS_MAX_REQUEST_ENTRIES == shm.SETTINGS_MAX_REQUEST_ENTRIES == 16
    assert settings.SETTINGS_MAX_APPLY_ENTRIES == shm.SETTINGS_MAX_APPLY_ENTRIES == 4
    assert settings.SETTINGS_MAX_SNAPSHOT_ENTRIES == shm.SETTINGS_MAX_SNAPSHOT_ENTRIES == 128


def test_schema_covers_all_fields_with_groups_and_risks() -> None:
    assert len(settings.SCHEMA) == 43
    assert set(settings.FIELD_BY_ID) == set(range(1, 44))
    for key, spec in settings.SCHEMA.items():
        assert spec.key == key
        assert spec.node
        assert spec.selectors
        assert spec.group_name in {"image_lighting", "color", "acquisition", "camera_status"}
        assert spec.level_name in {"default", "advanced"}
        assert spec.risk_name in {"live_safe", "tuning_only", "structural", "read_only"}
        if spec.kind == settings.KIND_ENUM:
            assert len(spec.enum_values) >= 2
            assert 0 <= spec.enum_values.index(spec.default) < len(spec.enum_values)
        elif spec.kind == settings.KIND_BOOL:
            assert spec.default in (True, False)

    assert settings.SCHEMA["exposure_us"].risk_name == "live_safe"
    assert settings.SCHEMA["exposure_us"].level_name == "default"
    assert settings.SCHEMA["exposure_auto"].risk_name == "tuning_only"
    assert settings.SCHEMA["pixel_format"].risk_name == "structural"
    assert settings.SCHEMA["gamma_selector"].risk_name == "read_only"
    assert settings.SCHEMA["gamma_value"].risk_name == "read_only"
    assert settings.SCHEMA["balance_ratio_abs"].selectors == settings.RGB
    assert settings.SCHEMA["balance_ratio_abs"].increment == pytest.approx(1.0 / 64.0)
    assert settings.SCHEMA["color_adjustment_hue"].selectors == settings.SIX_COLORS
    assert settings.SCHEMA["color_adjustment_hue"].increment == pytest.approx(1.0 / 32.0)
    assert settings.SCHEMA["color_adjustment_saturation"].increment == pytest.approx(1.0 / 128.0)
    assert settings.SCHEMA["auto_aoi_width"].selectors == settings.AOI_SELECTORS
    assert settings.SCHEMA["auto_aoi_width"].risk_name == "structural"
    assert settings.SCHEMA["temperature_abs"].risk_name == "read_only"
    assert settings.SCHEMA["last_error"].enum_values[0] == "NoError"

    public = settings.schema_public()
    assert set(public) == set(settings.SCHEMA)
    assert public["exposure_us"]["group"] == "image_lighting"
    assert public["exposure_us"]["level"] == "default"
    assert public["exposure_us"]["risk"] == "live_safe"
    assert public["balance_ratio_abs"]["selectors"] == ["Red", "Green", "Blue"]
    assert public["light_source_selector"]["enum"] == [
        "Off",
        "Custom",
        "Daylight",
        "Tungsten",
        "Daylight6500K",
    ]


def test_make_entry_encodes_declared_value_kind() -> None:
    exposure = settings.make_entry("exposure_us", 36000.0)
    assert exposure.field_id == settings.FieldId.EXPOSURE_US
    assert exposure.value_f64 == pytest.approx(36000.0)
    assert exposure.value_i64 == 0

    light = settings.make_entry("light_source_selector", "Tungsten")
    assert light.value_i64 == settings.ENUM_LIGHT_SOURCE.index("Tungsten")
    assert settings.value_of(light) == "Tungsten"

    balance = settings.make_entry("balance_ratio_abs", 1.75, "Red")
    assert balance.selector_id == settings.SelectorId.RED
    assert balance.value_f64 == pytest.approx(1.75)

    gamma = settings.make_entry("gamma_enable", False)
    assert gamma.value_i64 == 0
    assert settings.value_of(gamma) is False

    command = settings.make_entry("balance_white_reset", 0)
    assert command.value_i64 == 0
    with pytest.raises(ValueError):
        settings.make_entry("light_source_selector", "TidakAda")


def test_valid_live_batch_and_default_schema() -> None:
    entries = [
        settings.make_entry("exposure_us", 36000.0),
        settings.make_entry("gain_raw", 239),
        settings.make_entry("balance_ratio_abs", 1.75, "Red"),
        settings.make_entry("gamma_enable", False),
    ]
    result = settings.validate_batch(entries, settings.MODE_LIVE, fps_cap=25.0)
    assert result.ok, result.message
    assert result.error_code == settings.ERR_OK

    hue = settings.make_entry("color_adjustment_hue", -0.0625, "Red")
    saturation = settings.make_entry("color_adjustment_saturation", 1.0234375, "Red")
    result = settings.validate_batch([hue, saturation], settings.MODE_LIVE)
    assert result.ok, result.message


def test_validation_rejects_unknown_structural_and_read_only() -> None:
    unknown = shm.SettingsEntry(field_id=999, selector_id=0, value_i64=1)
    assert settings.validate_entry(unknown).error_code == settings.ERR_UNKNOWN_FIELD

    pixel = settings.make_entry("pixel_format", "BayerRG8")
    assert settings.validate_entry(pixel).error_code == settings.ERR_UNSUPPORTED_FIELD

    aoi = settings.make_entry("auto_aoi_width", 1920, "AOI1")
    assert settings.validate_entry(aoi).error_code == settings.ERR_UNSUPPORTED_FIELD

    temperature = settings.make_entry("temperature_abs", 300.0)
    assert settings.validate_entry(temperature).error_code == settings.ERR_READ_ONLY_FIELD

    gamma_selector = settings.make_entry("gamma_selector", "User")
    assert settings.validate_entry(gamma_selector).error_code == settings.ERR_READ_ONLY_FIELD


def test_auto_modes_are_tuning_only_except_off_restore() -> None:
    assert settings.validate_entry(settings.make_entry("exposure_auto", "Off")).ok

    continuous = settings.make_entry("exposure_auto", "Continuous")
    assert settings.validate_entry(continuous, settings.MODE_LIVE).error_code == settings.ERR_NOT_ALLOWED_IN_MODE
    assert settings.validate_entry(continuous, settings.MODE_TUNING).ok

    target = settings.make_entry("auto_target_value", 110)
    assert settings.validate_entry(target, settings.MODE_LIVE).error_code == settings.ERR_NOT_ALLOWED_IN_MODE
    assert settings.validate_entry(target, settings.MODE_TUNING).ok

    reset = settings.make_entry("balance_white_reset", 0)
    assert settings.validate_entry(reset, settings.MODE_LIVE).error_code == settings.ERR_NOT_ALLOWED_IN_MODE
    assert settings.validate_entry(reset, settings.MODE_TUNING).ok


def test_validation_rejects_range_selector_alignment_and_type_errors() -> None:
    high_exposure = settings.make_entry("exposure_us", 38001.0)
    assert settings.validate_entry(high_exposure).error_code == settings.ERR_OUT_OF_RANGE

    unaligned = settings.make_entry("balance_ratio_abs", 1.70, "Red")
    assert settings.validate_entry(unaligned).error_code == settings.ERR_NOT_ALIGNED

    no_selector = settings.make_entry("balance_ratio_abs", 1.75, "none")
    assert settings.validate_entry(no_selector).error_code == settings.ERR_INVALID_SELECTOR

    wrong_selector = shm.SettingsEntry(
        field_id=int(settings.FieldId.BALANCE_RATIO_ABS),
        selector_id=16,
        value_f64=1.75,
    )
    assert settings.validate_entry(wrong_selector).error_code == settings.ERR_INVALID_SELECTOR

    bad_bool = shm.SettingsEntry(field_id=int(settings.FieldId.GAMMA_ENABLE), selector_id=0, value_i64=2)
    assert settings.validate_entry(bad_bool).error_code == settings.ERR_INVALID_VALUE

    bad_enum = shm.SettingsEntry(
        field_id=int(settings.FieldId.LIGHT_SOURCE_SELECTOR), selector_id=0, value_i64=99
    )
    assert settings.validate_entry(bad_enum).error_code == settings.ERR_INVALID_ENUM

    bad_command = shm.SettingsEntry(
        field_id=int(settings.FieldId.BALANCE_WHITE_RESET), selector_id=0, value_i64=1
    )
    assert settings.validate_entry(bad_command, settings.MODE_TUNING).error_code == settings.ERR_INVALID_VALUE

    nan_value = shm.SettingsEntry(
        field_id=int(settings.FieldId.EXPOSURE_US), selector_id=0, value_f64=float("nan")
    )
    assert settings.validate_entry(nan_value).error_code == settings.ERR_INVALID_VALUE


def test_validation_rejects_cross_field_and_batch_limits() -> None:
    exposure = settings.make_entry("exposure_us", 38000.0)
    result = settings.validate_batch([exposure], settings.MODE_LIVE, fps_cap=30.0)
    assert not result.ok
    assert result.error_code == settings.ERR_OUT_OF_RANGE
    assert result.field_id == settings.FieldId.EXPOSURE_US

    auto_exposure = [
        settings.make_entry("auto_exposure_lower_limit", 2000.0),
        settings.make_entry("auto_exposure_upper_limit", 1000.0),
    ]
    result = settings.validate_batch(auto_exposure, settings.MODE_TUNING)
    assert result.error_code == settings.ERR_OUT_OF_RANGE
    assert result.field_id == settings.FieldId.AUTO_EXPOSURE_UPPER_LIMIT

    auto_gain = [
        settings.make_entry("auto_gain_lower_limit", 200),
        settings.make_entry("auto_gain_upper_limit", 100),
    ]
    result = settings.validate_batch(auto_gain, settings.MODE_TUNING)
    assert result.error_code == settings.ERR_OUT_OF_RANGE
    assert result.field_id == settings.FieldId.AUTO_GAIN_UPPER_LIMIT

    batch_five = [settings.make_entry("gain_raw", 239) for _ in range(5)]
    result = settings.validate_batch(batch_five, settings.MODE_LIVE)
    assert result.error_code == settings.ERR_BATCH_TOO_LARGE

    batch_empty = settings.validate_batch([], settings.MODE_LIVE)
    assert batch_empty.error_code == settings.ERR_EMPTY_BATCH

    batch_seventeen = [settings.make_entry("gain_raw", 239) for _ in range(17)]
    result = settings.validate_batch(batch_seventeen, settings.MODE_LIVE)
    assert result.error_code == settings.ERR_BATCH_TOO_LARGE

    result = settings.validate_batch([settings.make_entry("gain_raw", 239)], mode=99)
    assert result.error_code == settings.ERR_INVALID_REQUEST
    result = settings.validate_batch([settings.make_entry("gain_raw", 239)], fps_cap=0)
    assert result.error_code == settings.ERR_INVALID_REQUEST
