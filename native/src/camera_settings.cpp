#include "camera_settings.hpp"

#include <cmath>
#include <cstring>

namespace pallet {
namespace {

const char* const kEnumAutoModes[] = {"Off", "Once", "Continuous"};
const char* const kEnumAutoFunctionProfile[] = {"GainMinimum", "ExposureMinimum"};
const char* const kEnumGammaSelector[] = {"User", "sRGB"};
const char* const kEnumLightSource[] = {"Off", "Custom", "Daylight", "Tungsten", "Daylight6500K"};
const char* const kEnumPixelFormat[] = {"Mono8", "BayerRG8", "BayerRG12", "BayerRG12Packed", "YUV422Packed", "YUV422_YUYV_Packed"};
const char* const kEnumTriggerMode[] = {"Off", "On"};
const char* const kEnumTriggerSource[] = {"Software", "Line1", "Line3", "Action1"};
const char* const kEnumLastError[] = {"NoError", "Overtrigger", "Userset", "InvalidParameter", "OverTemperature", "PowerFailure", "InsufficientTriggerWidth", "UserDefPixFailure"};

constexpr double kLargeFloatMin = -1e12;
constexpr double kLargeFloatMax = 1e12;

const SettingsFieldSpec kFields[] = {
    {kFieldExposureAuto, "exposure_auto", kValueEnum, kGroupImageLighting, kLevelDefault, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoModes, 3},
    {kFieldExposureUs, "exposure_us", kValueFloat, kGroupImageLighting, kLevelDefault, kRiskLiveSafe, 200.0, 38000.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldGainAuto, "gain_auto", kValueEnum, kGroupImageLighting, kLevelDefault, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoModes, 3},
    {kFieldGainRaw, "gain_raw", kValueInt, kGroupImageLighting, kLevelDefault, kRiskLiveSafe, 0.0, 360.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoFunctionProfile, "auto_function_profile", kValueEnum, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoFunctionProfile, 2},
    {kFieldAutoTargetValue, "auto_target_value", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 50.0, 205.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoGainLowerLimit, "auto_gain_lower_limit", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 0.0, 239.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoGainUpperLimit, "auto_gain_upper_limit", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 0.0, 360.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoExposureLowerLimit, "auto_exposure_lower_limit", kValueFloat, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 34.0, 500000.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoExposureUpperLimit, "auto_exposure_upper_limit", kValueFloat, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 80.0, 10000000.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldBlackLevelRaw, "black_level_raw", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskLiveSafe, 0.0, 511.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldDigitalShift, "digital_shift", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskLiveSafe, 0.0, 4.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldGammaEnable, "gamma_enable", kValueBool, kGroupImageLighting, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldGammaSelector, "gamma_selector", kValueEnum, kGroupImageLighting, kLevelAdvanced, kRiskReadOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumGammaSelector, 2},
    {kFieldGammaValue, "gamma_value", kValueFloat, kGroupImageLighting, kLevelAdvanced, kRiskReadOnly, 0.0, 3.999985, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldBalanceWhiteAuto, "balance_white_auto", kValueEnum, kGroupColor, kLevelDefault, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoModes, 3},
    {kFieldBalanceRatioAbs, "balance_ratio_abs", kValueFloat, kGroupColor, kLevelDefault, kRiskLiveSafe, 0.0, 15.984375, 1.0 / 64.0, kSelectorMaskRgb, nullptr, 0},
    {kFieldBalanceRatioRaw, "balance_ratio_raw", kValueInt, kGroupColor, kLevelDefault, kRiskLiveSafe, 0.0, 1023.0, 1.0, kSelectorMaskRgb, nullptr, 0},
    {kFieldLightSourceSelector, "light_source_selector", kValueEnum, kGroupColor, kLevelDefault, kRiskLiveSafe, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumLightSource, 5},
    {kFieldColorMatrixFactor, "color_matrix_factor", kValueFloat, kGroupColor, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.0, 1.0 / 65536.0, kSelectorMaskNone, nullptr, 0},
    {kFieldColorAdjustmentEnable, "color_adjustment_enable", kValueBool, kGroupColor, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldColorAdjustmentHue, "color_adjustment_hue", kValueFloat, kGroupColor, kLevelAdvanced, kRiskLiveSafe, -4.0, 3.96875, 1.0 / 32.0, kSelectorMaskSixColors, nullptr, 0},
    {kFieldColorAdjustmentSaturation, "color_adjustment_saturation", kValueFloat, kGroupColor, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.9921875, 1.0 / 128.0, kSelectorMaskSixColors, nullptr, 0},
    {kFieldAutoAoiWidth, "auto_aoi_width", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 1.0, 1928.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldAutoAoiHeight, "auto_aoi_height", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 1.0, 1208.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldAutoAoiOffsetX, "auto_aoi_offset_x", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 0.0, 16.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldAutoAoiOffsetY, "auto_aoi_offset_y", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 0.0, 16.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldBalanceWhiteReset, "balance_white_reset", kValueCommand, kGroupColor, kLevelAdvanced, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldPixelFormat, "pixel_format", kValueEnum, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumPixelFormat, 6},
    {kFieldWidth, "width", kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 2.0, 1928.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldHeight, "height", kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 2.0, 1208.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldOffsetX, "offset_x", kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 16.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldOffsetY, "offset_y", kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 16.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldFrameRateHz, "frame_rate_hz", kValueFloat, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.006984919335636941, 1000000.0, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldTriggerMode, "trigger_mode", kValueEnum, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumTriggerMode, 2},
    {kFieldTriggerSource, "trigger_source", kValueEnum, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumTriggerSource, 4},
    {kFieldTemperatureAbs, "temperature_abs", kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldLastError, "last_error", kValueEnum, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumLastError, 8},
    {kFieldReadoutTimeUs, "readout_time_us", kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldResultingFramePeriodUs, "resulting_frame_period_us", kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldResultingFrameRateHz, "resulting_frame_rate_hz", kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldPayloadSize, "payload_size", kValueInt, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, 0.0, 4294967295.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldLineStatusAll, "line_status_all", kValueInt, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, 0.0, 4294967295.0, 1.0, kSelectorMaskNone, nullptr, 0},
};

constexpr std::size_t kFieldCount = sizeof(kFields) / sizeof(kFields[0]);

bool is_auto_mode_field(std::uint16_t field_id) {
    return field_id == kFieldExposureAuto || field_id == kFieldGainAuto || field_id == kFieldBalanceWhiteAuto;
}

bool value_aligned(double value, const SettingsFieldSpec& spec) {
    if (spec.increment <= 0.0) {
        return true;
    }
    const double ratio = (value - spec.min_value) / spec.increment;
    return std::fabs(ratio - std::round(ratio)) <= 1e-5;
}

SettingsValidationResult error_result(std::uint32_t error_code, const SettingsFieldSpec* spec,
                                      const SettingsEntry* entry, std::uint32_t index) {
    SettingsValidationResult result;
    result.ok = false;
    result.error_code = error_code;
    if (spec != nullptr) {
        result.field_id = spec->field_id;
    } else if (entry != nullptr) {
        result.field_id = entry->field_id;
    }
    if (entry != nullptr) {
        result.selector_id = entry->selector_id;
    }
    result.entry_index = index;
    return result;
}

}  // namespace

const SettingsFieldSpec* find_settings_field(std::uint16_t field_id) {
    for (const auto& spec : kFields) {
        if (spec.field_id == field_id) {
            return &spec;
        }
    }
    return nullptr;
}

const SettingsFieldSpec* find_settings_field_by_key(const char* key) {
    if (key == nullptr) {
        return nullptr;
    }
    for (const auto& spec : kFields) {
        if (std::strcmp(spec.key, key) == 0) {
            return &spec;
        }
    }
    return nullptr;
}

bool settings_mode_valid(std::uint32_t mode) {
    return mode == kSettingsModeLive || mode == kSettingsModeTuning;
}

SettingsValidationResult validate_settings_entry(const SettingsEntry& entry, std::uint32_t mode) {
    if (!settings_mode_valid(mode)) {
        return error_result(kSettingsErrInvalidRequest, nullptr, &entry, 0);
    }
    const SettingsFieldSpec* spec = find_settings_field(entry.field_id);
    if (spec == nullptr) {
        return error_result(kSettingsErrUnknownField, nullptr, &entry, 0);
    }
    if (entry.selector_id >= 16u ||
        (spec->selector_mask & static_cast<std::uint16_t>(1u << entry.selector_id)) == 0) {
        return error_result(kSettingsErrInvalidSelector, spec, &entry, 0);
    }
    if (spec->risk == kRiskStructural) {
        return error_result(kSettingsErrUnsupportedField, spec, &entry, 0);
    }
    if (spec->risk == kRiskReadOnly) {
        return error_result(kSettingsErrReadOnlyField, spec, &entry, 0);
    }
    if (spec->risk == kRiskTuningOnly && mode == kSettingsModeLive) {
        if (!(is_auto_mode_field(spec->field_id) && entry.value_i64 == 0)) {
            return error_result(kSettingsErrNotAllowedInMode, spec, &entry, 0);
        }
    }

    switch (spec->kind) {
        case kValueFloat: {
            if (!std::isfinite(entry.value_f64)) {
                return error_result(kSettingsErrInvalidValue, spec, &entry, 0);
            }
            if (entry.value_f64 < spec->min_value - 1e-9 || entry.value_f64 > spec->max_value + 1e-9) {
                return error_result(kSettingsErrOutOfRange, spec, &entry, 0);
            }
            if (!value_aligned(entry.value_f64, *spec)) {
                return error_result(kSettingsErrNotAligned, spec, &entry, 0);
            }
            break;
        }
        case kValueInt: {
            const double value = static_cast<double>(entry.value_i64);
            if (value < spec->min_value - 1e-9 || value > spec->max_value + 1e-9) {
                return error_result(kSettingsErrOutOfRange, spec, &entry, 0);
            }
            if (!value_aligned(value, *spec)) {
                return error_result(kSettingsErrNotAligned, spec, &entry, 0);
            }
            break;
        }
        case kValueBool: {
            if (entry.value_i64 != 0 && entry.value_i64 != 1) {
                return error_result(kSettingsErrInvalidValue, spec, &entry, 0);
            }
            break;
        }
        case kValueEnum: {
            if (spec->enum_values == nullptr || spec->enum_count == 0 ||
                entry.value_i64 < 0 ||
                static_cast<std::uint64_t>(entry.value_i64) >= spec->enum_count) {
                return error_result(kSettingsErrInvalidEnum, spec, &entry, 0);
            }
            break;
        }
        case kValueCommand: {
            if (entry.value_i64 != 0) {
                return error_result(kSettingsErrInvalidValue, spec, &entry, 0);
            }
            break;
        }
        default:
            return error_result(kSettingsErrInvalidType, spec, &entry, 0);
    }
    SettingsValidationResult result;
    result.field_id = spec->field_id;
    result.selector_id = entry.selector_id;
    return result;
}

SettingsValidationResult validate_settings_batch(const SettingsEntry* entries, std::size_t count,
                                                 std::uint32_t mode, double fps_cap) {
    if (!settings_mode_valid(mode) || !(fps_cap > 0.0)) {
        return error_result(kSettingsErrInvalidRequest, nullptr, nullptr, 0);
    }
    if (entries == nullptr || count == 0) {
        return error_result(kSettingsErrEmptyBatch, nullptr, nullptr, 0);
    }
    if (count > kSettingsMaxRequestEntries) {
        return error_result(kSettingsErrBatchTooLarge, nullptr, nullptr, 0);
    }
    if ((mode == kSettingsModeLive || mode == kSettingsModeTuning) && count > kSettingsMaxApplyEntries) {
        return error_result(kSettingsErrBatchTooLarge, nullptr, nullptr, 0);
    }

    SettingsValidationResult result;
    bool have_exposure = false;
    double exposure_value = 0.0;
    std::uint32_t exposure_index = 0;
    bool have_auto_gain_lower = false;
    bool have_auto_gain_upper = false;
    double auto_gain_lower = 0.0;
    double auto_gain_upper = 0.0;
    bool have_auto_exposure_lower = false;
    bool have_auto_exposure_upper = false;
    double auto_exposure_lower = 0.0;
    double auto_exposure_upper = 0.0;
    std::uint32_t auto_gain_upper_index = 0;
    std::uint32_t auto_exposure_upper_index = 0;

    for (std::size_t index = 0; index < count; ++index) {
        const SettingsEntry& entry = entries[index];
        const SettingsFieldSpec* spec = find_settings_field(entry.field_id);
        result = validate_settings_entry(entry, mode);
        if (!result.ok) {
            result.entry_index = static_cast<std::uint32_t>(index);
            return result;
        }
        if (spec == nullptr) {
            return error_result(kSettingsErrUnknownField, nullptr, &entry, static_cast<std::uint32_t>(index));
        }
        if (spec->field_id == kFieldExposureUs) {
            have_exposure = true;
            exposure_value = entry.value_f64;
            exposure_index = static_cast<std::uint32_t>(index);
        } else if (spec->field_id == kFieldAutoGainLowerLimit) {
            have_auto_gain_lower = true;
            auto_gain_lower = static_cast<double>(entry.value_i64);
        } else if (spec->field_id == kFieldAutoGainUpperLimit) {
            have_auto_gain_upper = true;
            auto_gain_upper = static_cast<double>(entry.value_i64);
            auto_gain_upper_index = static_cast<std::uint32_t>(index);
        } else if (spec->field_id == kFieldAutoExposureLowerLimit) {
            have_auto_exposure_lower = true;
            auto_exposure_lower = entry.value_f64;
        } else if (spec->field_id == kFieldAutoExposureUpperLimit) {
            have_auto_exposure_upper = true;
            auto_exposure_upper = entry.value_f64;
            auto_exposure_upper_index = static_cast<std::uint32_t>(index);
        }
    }

    const double max_exposure = 0.95 * 1000000.0 / fps_cap;
    if (have_exposure && exposure_value > max_exposure + 1e-6) {
        const SettingsFieldSpec* spec = find_settings_field(kFieldExposureUs);
        SettingsValidationResult error = error_result(kSettingsErrOutOfRange, spec, nullptr, exposure_index);
        error.selector_id = kSelectorNone;
        return error;
    }
    if (have_auto_gain_lower && have_auto_gain_upper && auto_gain_lower > auto_gain_upper + 1e-9) {
        const SettingsFieldSpec* spec = find_settings_field(kFieldAutoGainUpperLimit);
        SettingsValidationResult error = error_result(kSettingsErrOutOfRange, spec, nullptr, auto_gain_upper_index);
        error.selector_id = kSelectorNone;
        return error;
    }
    if (have_auto_exposure_lower && have_auto_exposure_upper && auto_exposure_lower > auto_exposure_upper + 1e-9) {
        const SettingsFieldSpec* spec = find_settings_field(kFieldAutoExposureUpperLimit);
        SettingsValidationResult error = error_result(kSettingsErrOutOfRange, spec, nullptr, auto_exposure_upper_index);
        error.selector_id = kSelectorNone;
        return error;
    }
    return result;
}

}  // namespace pallet
