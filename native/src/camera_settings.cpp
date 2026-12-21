#include "camera_settings.hpp"

#include <nlohmann/json.hpp>
#include <yaml-cpp/yaml.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

#include "shm.hpp"

namespace pallet {
namespace {

const char* const kEnumAutoModes[] = {"Off", "Once", "Continuous"};
const char* const kEnumAutoFunctionProfile[] = {"GainMinimum", "ExposureMinimum"};
const char* const kEnumGammaSelector[] = {"User", "sRGB"};
const char* const kEnumLightSource[] = {"Off", "Custom", "Daylight", "Tungsten", "Daylight6500K"};
const char* const kEnumPixelFormat[] = {"Mono8", "BayerRG8", "BayerRG12", "BayerRG12Packed",
                                        "YUV422Packed", "YUV422_YUYV_Packed"};
const char* const kEnumTriggerMode[] = {"Off", "On"};
const char* const kEnumTriggerSource[] = {"Software", "Line1", "Line3", "Action1"};
const char* const kEnumLastError[] = {"NoError",       "Overtrigger", "Userset",
                                      "InvalidParameter", "OverTemperature", "PowerFailure",
                                      "InsufficientTriggerWidth", "UserDefPixFailure"};

constexpr double kLargeFloatMin = -1e12;
constexpr double kLargeFloatMax = 1e12;

const SettingsFieldSpec kFields[] = {
    {kFieldExposureAuto, "exposure_auto", "ExposureAuto", nullptr, kValueEnum, kGroupImageLighting, kLevelDefault, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoModes, 3},
    {kFieldExposureUs, "exposure_us", "ExposureTimeAbs", nullptr, kValueFloat, kGroupImageLighting, kLevelDefault, kRiskLiveSafe, 200.0, 38000.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldGainAuto, "gain_auto", "GainAuto", nullptr, kValueEnum, kGroupImageLighting, kLevelDefault, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoModes, 3},
    {kFieldGainRaw, "gain_raw", "GainRaw", nullptr, kValueInt, kGroupImageLighting, kLevelDefault, kRiskLiveSafe, 0.0, 360.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoFunctionProfile, "auto_function_profile", "AutoFunctionProfile", nullptr, kValueEnum, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoFunctionProfile, 2},
    {kFieldAutoTargetValue, "auto_target_value", "AutoTargetValue", nullptr, kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 50.0, 205.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoGainLowerLimit, "auto_gain_lower_limit", "AutoGainRawLowerLimit", nullptr, kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 0.0, 239.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoGainUpperLimit, "auto_gain_upper_limit", "AutoGainRawUpperLimit", nullptr, kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 0.0, 360.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoExposureLowerLimit, "auto_exposure_lower_limit", "AutoExposureTimeAbsLowerLimit", nullptr, kValueFloat, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 34.0, 500000.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldAutoExposureUpperLimit, "auto_exposure_upper_limit", "AutoExposureTimeAbsUpperLimit", nullptr, kValueFloat, kGroupImageLighting, kLevelAdvanced, kRiskTuningOnly, 80.0, 10000000.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldBlackLevelRaw, "black_level_raw", "BlackLevelRaw", nullptr, kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskLiveSafe, 0.0, 511.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldDigitalShift, "digital_shift", "DigitalShift", nullptr, kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskLiveSafe, 0.0, 4.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldGammaEnable, "gamma_enable", "GammaEnable", nullptr, kValueBool, kGroupImageLighting, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldGammaSelector, "gamma_selector", "GammaSelector", nullptr, kValueEnum, kGroupImageLighting, kLevelAdvanced, kRiskReadOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumGammaSelector, 2},
    {kFieldGammaValue, "gamma_value", "Gamma", nullptr, kValueFloat, kGroupImageLighting, kLevelAdvanced, kRiskReadOnly, 0.0, 3.999985, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldBalanceWhiteAuto, "balance_white_auto", "BalanceWhiteAuto", nullptr, kValueEnum, kGroupColor, kLevelDefault, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumAutoModes, 3},
    {kFieldBalanceRatioAbs, "balance_ratio_abs", "BalanceRatioAbs", "BalanceRatioSelector", kValueFloat, kGroupColor, kLevelDefault, kRiskLiveSafe, 0.0, 15.984375, 1.0 / 64.0, kSelectorMaskRgb, nullptr, 0},
    {kFieldBalanceRatioRaw, "balance_ratio_raw", "BalanceRatioRaw", "BalanceRatioSelector", kValueInt, kGroupColor, kLevelDefault, kRiskLiveSafe, 0.0, 1023.0, 1.0, kSelectorMaskRgb, nullptr, 0},
    {kFieldLightSourceSelector, "light_source_selector", "LightSourceSelector", nullptr, kValueEnum, kGroupColor, kLevelDefault, kRiskLiveSafe, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumLightSource, 5},
    {kFieldColorMatrixFactor, "color_matrix_factor", "ColorTransformationMatrixFactor", nullptr, kValueFloat, kGroupColor, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.0, 1.0 / 65536.0, kSelectorMaskNone, nullptr, 0},
    {kFieldColorAdjustmentEnable, "color_adjustment_enable", "ColorAdjustmentEnable", nullptr, kValueBool, kGroupColor, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldColorAdjustmentHue, "color_adjustment_hue", "ColorAdjustmentHue", "ColorAdjustmentSelector", kValueFloat, kGroupColor, kLevelAdvanced, kRiskLiveSafe, -4.0, 3.96875, 1.0 / 32.0, kSelectorMaskSixColors, nullptr, 0},
    {kFieldColorAdjustmentSaturation, "color_adjustment_saturation", "ColorAdjustmentSaturation", "ColorAdjustmentSelector", kValueFloat, kGroupColor, kLevelAdvanced, kRiskLiveSafe, 0.0, 1.9921875, 1.0 / 128.0, kSelectorMaskSixColors, nullptr, 0},
    {kFieldAutoAoiWidth, "auto_aoi_width", "AutoFunctionAOIWidth", "AutoFunctionAOISelector", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 1.0, 1928.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldAutoAoiHeight, "auto_aoi_height", "AutoFunctionAOIHeight", "AutoFunctionAOISelector", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 1.0, 1208.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldAutoAoiOffsetX, "auto_aoi_offset_x", "AutoFunctionAOIOffsetX", "AutoFunctionAOISelector", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 0.0, 16.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldAutoAoiOffsetY, "auto_aoi_offset_y", "AutoFunctionAOIOffsetY", "AutoFunctionAOISelector", kValueInt, kGroupImageLighting, kLevelAdvanced, kRiskStructural, 0.0, 16.0, 1.0, kSelectorMaskAoi, nullptr, 0},
    {kFieldBalanceWhiteReset, "balance_white_reset", "BalanceWhiteReset", nullptr, kValueCommand, kGroupColor, kLevelAdvanced, kRiskTuningOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldPixelFormat, "pixel_format", "PixelFormat", nullptr, kValueEnum, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumPixelFormat, 6},
    {kFieldWidth, "width", "Width", nullptr, kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 2.0, 1928.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldHeight, "height", "Height", nullptr, kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 2.0, 1208.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldOffsetX, "offset_x", "OffsetX", nullptr, kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 16.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldOffsetY, "offset_y", "OffsetY", nullptr, kValueInt, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 16.0, 2.0, kSelectorMaskNone, nullptr, 0},
    {kFieldFrameRateHz, "frame_rate_hz", "AcquisitionFrameRateAbs", nullptr, kValueFloat, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.006984919335636941, 1000000.0, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldTriggerMode, "trigger_mode", "TriggerMode", nullptr, kValueEnum, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumTriggerMode, 2},
    {kFieldTriggerSource, "trigger_source", "TriggerSource", nullptr, kValueEnum, kGroupAcquisition, kLevelDefault, kRiskStructural, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumTriggerSource, 4},
    {kFieldTemperatureAbs, "temperature_abs", "TemperatureAbs", nullptr, kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldLastError, "last_error", "LastError", nullptr, kValueEnum, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, 0.0, 0.0, 0.0, kSelectorMaskNone, kEnumLastError, 8},
    {kFieldReadoutTimeUs, "readout_time_us", "ReadoutTimeAbs", nullptr, kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldResultingFramePeriodUs, "resulting_frame_period_us", "ResultingFramePeriodAbs", nullptr, kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldResultingFrameRateHz, "resulting_frame_rate_hz", "ResultingFrameRateAbs", nullptr, kValueFloat, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, kLargeFloatMin, kLargeFloatMax, 0.0, kSelectorMaskNone, nullptr, 0},
    {kFieldPayloadSize, "payload_size", "PayloadSize", nullptr, kValueInt, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, 0.0, 4294967295.0, 1.0, kSelectorMaskNone, nullptr, 0},
    {kFieldLineStatusAll, "line_status_all", "LineStatusAll", nullptr, kValueInt, kGroupCameraStatus, kLevelDefault, kRiskReadOnly, 0.0, 4294967295.0, 1.0, kSelectorMaskNone, nullptr, 0},
};

bool is_auto_mode_field(std::uint16_t field_id) {
    return field_id == kFieldExposureAuto || field_id == kFieldGainAuto ||
           field_id == kFieldBalanceWhiteAuto;
}

bool value_aligned(double value, const SettingsFieldSpec& spec) {
    if (spec.increment <= 0.0) {
        return true;
    }
    const double ratio = (value - spec.min_value) / spec.increment;
    return std::fabs(ratio - std::round(ratio)) <= 1e-5;
}

bool value_close(double expected, double actual, double increment) {
    const double tolerance = std::max(1e-5, increment > 0.0 ? 0.51 * increment : 1e-5);
    return std::isfinite(expected) && std::isfinite(actual) &&
           std::fabs(expected - actual) <= tolerance;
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

const char* selector_symbol_name(std::uint16_t selector_id) {
    switch (selector_id) {
        case kSelectorRed:
            return "Red";
        case kSelectorGreen:
            return "Green";
        case kSelectorBlue:
            return "Blue";
        case kSelectorYellow:
            return "Yellow";
        case kSelectorCyan:
            return "Cyan";
        case kSelectorMagenta:
            return "Magenta";
        case kSelectorAoi1:
            return "AOI1";
        case kSelectorAoi2:
            return "AOI2";
        default:
            return nullptr;
    }
}

bool parse_selector_name(const std::string& text, std::uint16_t& selector_id) {
    std::string lower = text;
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
    if (lower == "none") {
        selector_id = kSelectorNone;
    } else if (lower == "red") {
        selector_id = kSelectorRed;
    } else if (lower == "green") {
        selector_id = kSelectorGreen;
    } else if (lower == "blue") {
        selector_id = kSelectorBlue;
    } else if (lower == "yellow") {
        selector_id = kSelectorYellow;
    } else if (lower == "cyan") {
        selector_id = kSelectorCyan;
    } else if (lower == "magenta") {
        selector_id = kSelectorMagenta;
    } else if (lower == "aoi1") {
        selector_id = kSelectorAoi1;
    } else if (lower == "aoi2") {
        selector_id = kSelectorAoi2;
    } else {
        return false;
    }
    return true;
}

const char* enum_symbol_at(const SettingsFieldSpec& spec, std::int64_t index) {
    if (spec.enum_values == nullptr || index < 0 ||
        static_cast<std::uint64_t>(index) >= spec.enum_count) {
        return nullptr;
    }
    return spec.enum_values[index];
}

bool enum_index_of(const SettingsFieldSpec& spec, const char* symbol, std::int64_t& index) {
    if (symbol == nullptr || spec.enum_values == nullptr) {
        return false;
    }
    for (std::uint32_t i = 0; i < spec.enum_count; ++i) {
        if (std::strcmp(spec.enum_values[i], symbol) == 0) {
            index = static_cast<std::int64_t>(i);
            return true;
        }
    }
    return false;
}

bool read_raw_value(SettingsNodeBackend& nodes, const SettingsFieldSpec& spec,
                    SettingsEntry& out) {
    switch (spec.kind) {
        case kValueFloat: {
            double value = 0.0;
            if (!nodes.read_double(spec.node_name, value)) {
                return false;
            }
            out.value_f64 = value;
            out.value_i64 = 0;
            return true;
        }
        case kValueInt: {
            std::int64_t value = 0;
            if (!nodes.read_int(spec.node_name, value)) {
                return false;
            }
            out.value_i64 = value;
            return true;
        }
        case kValueBool: {
            bool value = false;
            if (!nodes.read_bool(spec.node_name, value)) {
                return false;
            }
            out.value_i64 = value ? 1 : 0;
            return true;
        }
        case kValueEnum: {
            char symbol[64]{};
            if (!nodes.read_enum(spec.node_name, symbol, sizeof(symbol))) {
                return false;
            }
            std::int64_t index = 0;
            if (!enum_index_of(spec, symbol, index)) {
                return false;
            }
            out.value_i64 = index;
            return true;
        }
        case kValueCommand:
            out.value_i64 = 0;
            return true;
        default:
            return false;
    }
}

bool write_raw_value(SettingsNodeBackend& nodes, const SettingsFieldSpec& spec,
                     const SettingsEntry& entry) {
    switch (spec.kind) {
        case kValueFloat:
            return nodes.write_double(spec.node_name, entry.value_f64);
        case kValueInt:
            return nodes.write_int(spec.node_name, entry.value_i64);
        case kValueBool:
            return nodes.write_bool(spec.node_name, entry.value_i64 != 0);
        case kValueEnum: {
            const char* symbol = enum_symbol_at(spec, entry.value_i64);
            return symbol != nullptr && nodes.write_enum(spec.node_name, symbol);
        }
        case kValueCommand:
            return nodes.execute_command(spec.node_name);
        default:
            return false;
    }
}

bool read_entry_via_selector(SettingsNodeBackend& nodes, const SettingsFieldSpec& spec,
                             std::uint16_t selector_id, SettingsEntry& out) {
    if (spec.selector_node == nullptr) {
        return read_raw_value(nodes, spec, out);
    }
    const char* target = selector_symbol_name(selector_id);
    if (target == nullptr) {
        return false;
    }
    char old_symbol[64]{};
    if (!nodes.read_enum(spec.selector_node, old_symbol, sizeof(old_symbol))) {
        return false;
    }
    bool ok = false;
    if (std::strcmp(old_symbol, target) == 0) {
        ok = read_raw_value(nodes, spec, out);
    } else if (nodes.write_enum(spec.selector_node, target)) {
        char current[64]{};
        if (nodes.read_enum(spec.selector_node, current, sizeof(current)) &&
            std::strcmp(current, target) == 0) {
            ok = read_raw_value(nodes, spec, out);
        }
    }
    if (std::strcmp(old_symbol, target) != 0) {
        char current[64]{};
        if (!nodes.write_enum(spec.selector_node, old_symbol) ||
            !nodes.read_enum(spec.selector_node, current, sizeof(current)) ||
            std::strcmp(current, old_symbol) != 0) {
            return false;
        }
    }
    return ok;
}

bool values_match(const SettingsEntry& expected, const SettingsEntry& actual,
                  const SettingsFieldSpec& spec) {
    switch (spec.kind) {
        case kValueFloat:
            return value_close(expected.value_f64, actual.value_f64, spec.increment);
        case kValueInt:
        case kValueBool:
        case kValueEnum:
        case kValueCommand:
            return expected.value_i64 == actual.value_i64;
        default:
            return false;
    }
}

SettingsValidationResult validate_profile_entries(const SettingsEntry* entries,
                                                  std::size_t count, double fps_cap) {
    if (!entries || count == 0) {
        return error_result(kSettingsErrEmptyBatch, nullptr, nullptr, 0);
    }
    if (count > kSettingsMaxSnapshotEntries) {
        return error_result(kSettingsErrBatchTooLarge, nullptr, nullptr, 0);
    }
    SettingsValidationResult result;
    bool have_exposure = false;
    double exposure_value = 0.0;
    std::uint32_t exposure_index = 0;
    for (std::size_t i = 0; i < count; ++i) {
        const SettingsEntry& entry = entries[i];
        const SettingsFieldSpec* spec = find_settings_field(entry.field_id);
        if (spec == nullptr) {
            return error_result(kSettingsErrUnknownField, nullptr, &entry,
                                static_cast<std::uint32_t>(i));
        }
        if (spec->risk != kRiskLiveSafe) {
            return error_result(kSettingsErrNotAllowedInMode, spec, &entry,
                                static_cast<std::uint32_t>(i));
        }
        result = validate_settings_entry(entry, kSettingsModeLive);
        if (!result.ok) {
            result.entry_index = static_cast<std::uint32_t>(i);
            return result;
        }
        if (entry.field_id == kFieldExposureUs) {
            have_exposure = true;
            exposure_value = entry.value_f64;
            exposure_index = static_cast<std::uint32_t>(i);
        }
    }
    if (!(fps_cap > 0.0)) {
        return error_result(kSettingsErrInvalidRequest, nullptr, nullptr, 0);
    }
    const double max_exposure = 0.95 * 1000000.0 / fps_cap;
    if (have_exposure && exposure_value > max_exposure + 1e-6) {
        return error_result(kSettingsErrOutOfRange, find_settings_field(kFieldExposureUs),
                            nullptr, exposure_index);
    }
    return result;
}

struct SavedEntry {
    SettingsEntry old{};
    bool old_read_ok = false;
    bool selector_used = false;
    char old_selector[64]{};
};

struct PrecheckResult {
    bool ok = true;
    std::uint32_t error_code = kSettingsOk;
    std::uint16_t field_id = 0;
    std::uint16_t selector_id = 0;
    std::uint32_t entry_index = 0;
};

PrecheckResult precheck_entry(SettingsNodeBackend& nodes, const SettingsEntry& entry,
                              std::uint32_t index) {
    PrecheckResult result;
    result.entry_index = index;
    result.field_id = entry.field_id;
    result.selector_id = entry.selector_id;
    const SettingsFieldSpec* spec = find_settings_field(entry.field_id);
    if (spec == nullptr) {
        result.ok = false;
        result.error_code = kSettingsErrUnknownField;
        return result;
    }
    if (spec->node_name == nullptr || !nodes.contains(spec->node_name)) {
        result.ok = false;
        result.error_code = kSettingsErrUnsupportedField;
        return result;
    }
    if (!nodes.is_writable(spec->node_name)) {
        result.ok = false;
        result.error_code = kSettingsErrReadOnlyField;
        return result;
    }
    if (spec->selector_node != nullptr) {
        const char* symbol = selector_symbol_name(entry.selector_id);
        if (symbol == nullptr || !nodes.contains(spec->selector_node) ||
            !nodes.is_writable(spec->selector_node) ||
            !nodes.enum_allowed(spec->selector_node, symbol)) {
            result.ok = false;
            result.error_code = kSettingsErrInvalidSelector;
            return result;
        }
    }
    switch (spec->kind) {
        case kValueFloat: {
            double min_value = 0.0;
            double max_value = 0.0;
            double increment = 0.0;
            if (!nodes.get_bounds(spec->node_name, min_value, max_value, increment)) {
                result.ok = false;
                result.error_code = kSettingsErrUnsupportedField;
                return result;
            }
            if (!std::isfinite(entry.value_f64) || entry.value_f64 < min_value - 1e-9 ||
                entry.value_f64 > max_value + 1e-9) {
                result.ok = false;
                result.error_code = kSettingsErrOutOfRange;
                return result;
            }
            if (increment > 0.0) {
                const double ratio = (entry.value_f64 - min_value) / increment;
                if (std::fabs(ratio - std::round(ratio)) > 1e-5) {
                    result.ok = false;
                    result.error_code = kSettingsErrNotAligned;
                    return result;
                }
            }
            break;
        }
        case kValueInt: {
            double min_value = 0.0;
            double max_value = 0.0;
            double increment = 0.0;
            if (!nodes.get_bounds(spec->node_name, min_value, max_value, increment)) {
                result.ok = false;
                result.error_code = kSettingsErrUnsupportedField;
                return result;
            }
            const double value = static_cast<double>(entry.value_i64);
            if (value < min_value - 1e-9 || value > max_value + 1e-9) {
                result.ok = false;
                result.error_code = kSettingsErrOutOfRange;
                return result;
            }
            if (increment > 0.0) {
                const double ratio = (value - min_value) / increment;
                if (std::fabs(ratio - std::round(ratio)) > 1e-5) {
                    result.ok = false;
                    result.error_code = kSettingsErrNotAligned;
                    return result;
                }
            }
            break;
        }
        case kValueBool:
            break;
        case kValueEnum: {
            const char* symbol = enum_symbol_at(*spec, entry.value_i64);
            if (symbol == nullptr || !nodes.enum_allowed(spec->node_name, symbol)) {
                result.ok = false;
                result.error_code = kSettingsErrInvalidEnum;
                return result;
            }
            break;
        }
        case kValueCommand:
            break;
        default:
            result.ok = false;
            result.error_code = kSettingsErrInvalidType;
            return result;
    }
    return result;
}

void copy_request_entries(SettingsApplyOutcome& outcome, const SettingsEntry* entries,
                          std::uint32_t count, std::uint32_t error_code,
                          std::uint32_t failed_index) {
    outcome.entry_count = std::min<std::uint32_t>(count, kSettingsMaxSnapshotEntries);
    for (std::uint32_t i = 0; i < outcome.entry_count; ++i) {
        outcome.entries[i] = entries[i];
        outcome.entries[i].error_code = i == failed_index ? error_code : 0;
        outcome.entries[i].reserved = 0;
    }
}

bool read_profile_text(const std::filesystem::path& path, std::string& data) {
    std::ifstream input(path, std::ios::binary);
    if (!input) {
        return false;
    }
    data.assign(std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>());
    return input.good() || input.eof();
}

bool valid_profile_id(const std::string& id) {
    if (id.empty() || id.size() > 63) {
        return false;
    }
    const unsigned char first = static_cast<unsigned char>(id.front());
    if (!std::isalnum(first)) {
        return false;
    }
    for (char ch : id) {
        if (!(std::isalnum(static_cast<unsigned char>(ch)) || ch == '.' || ch == '_' || ch == '-')) {
            return false;
        }
    }
    return true;
}

bool valid_sha256_hex(const std::string& text) {
    if (text.size() != 64) {
        return false;
    }
    for (char ch : text) {
        if (!std::isxdigit(static_cast<unsigned char>(ch))) {
            return false;
        }
    }
    return true;
}

bool parse_profile_yaml(const std::string& content, const char* camera_serial,
                        const char* camera_model, double fps_cap, SettingsProfile& out,
                        std::string& reason) {
    YAML::Node root;
    try {
        root = YAML::Load(content);
    } catch (const YAML::Exception& exc) {
        reason = std::string("yaml: ") + exc.what();
        return false;
    }
    try {
        if (!root.IsMap()) {
            reason = "yaml root bukan mapping";
            return false;
        }
        if (!root["schema_version"] || root["schema_version"].as<int>() != 1) {
            reason = "schema_version tidak didukung";
            return false;
        }
        const std::string profile_id = root["profile_id"] ? root["profile_id"].as<std::string>() : "";
        const int revision = root["revision"] ? root["revision"].as<int>() : 0;
        if (!valid_profile_id(profile_id) || revision < 1) {
            reason = "profile_id atau revision tidak valid";
            return false;
        }
        if (!root["created_at"] || !root["camera"] || !root["controls"]) {
            reason = "field profil wajib tidak lengkap";
            return false;
        }
        const YAML::Node camera = root["camera"];
        if (!camera.IsMap() || !camera["serial"]) {
            reason = "camera.serial wajib ada";
            return false;
        }
        const std::string serial = camera["serial"].as<std::string>();
        const std::string model = camera["model"] ? camera["model"].as<std::string>() : "";
        if (camera_serial != nullptr && std::strcmp(serial.c_str(), camera_serial) != 0) {
            reason = "serial kamera tidak cocok";
            return false;
        }
        if (camera_model != nullptr && camera_model[0] != '\0' && !model.empty() &&
            std::strcmp(model.c_str(), camera_model) != 0) {
            reason = "model kamera tidak cocok";
            return false;
        }
        const YAML::Node controls = root["controls"];
        if (!controls.IsSequence() || controls.size() == 0 ||
            controls.size() > kSettingsMaxSnapshotEntries) {
            reason = "controls tidak valid";
            return false;
        }
        SettingsEntry entries[kSettingsMaxSnapshotEntries]{};
        std::uint32_t count = 0;
        for (const auto& node : controls) {
            if (!node.IsMap() || !node["key"] || !node["value"]) {
                reason = "control tidak lengkap";
                return false;
            }
            const std::string key = node["key"].as<std::string>();
            const SettingsFieldSpec* spec = find_settings_field_by_key(key.c_str());
            if (spec == nullptr || spec->risk != kRiskLiveSafe) {
                reason = "control bukan field live-safe";
                return false;
            }
            std::uint16_t selector_id = kSelectorNone;
            if (node["selector"]) {
                if (!parse_selector_name(node["selector"].as<std::string>(), selector_id)) {
                    reason = "selector tidak dikenal";
                    return false;
                }
            }
            if (selector_id >= 16u ||
                (spec->selector_mask & static_cast<std::uint16_t>(1u << selector_id)) == 0) {
                reason = "selector tidak cocok untuk field";
                return false;
            }
            for (std::uint32_t j = 0; j < count; ++j) {
                if (entries[j].field_id == spec->field_id &&
                    entries[j].selector_id == selector_id) {
                    reason = "control duplikat";
                    return false;
                }
            }
            SettingsEntry entry{};
            entry.field_id = spec->field_id;
            entry.selector_id = selector_id;
            const YAML::Node value = node["value"];
            switch (spec->kind) {
                case kValueFloat:
                    entry.value_f64 = value.as<double>();
                    break;
                case kValueInt:
                    entry.value_i64 = value.as<std::int64_t>();
                    break;
                case kValueBool:
                    entry.value_i64 = value.as<bool>() ? 1 : 0;
                    break;
                case kValueEnum: {
                    std::int64_t index = 0;
                    if (!enum_index_of(*spec, value.as<std::string>().c_str(), index)) {
                        reason = "nilai enum tidak dikenal";
                        return false;
                    }
                    entry.value_i64 = index;
                    break;
                }
                default:
                    reason = "tipe control tidak didukung";
                    return false;
            }
            const SettingsValidationResult valid =
                validate_settings_entry(entry, kSettingsModeLive);
            if (!valid.ok) {
                reason = "nilai control tidak valid";
                return false;
            }
            entries[count++] = entry;
        }
        const SettingsValidationResult batch = validate_profile_entries(entries, count, fps_cap);
        if (!batch.ok) {
            reason = "batch profil tidak valid";
            return false;
        }
        out.source = SettingsProfileSource::kActive;
        std::snprintf(out.profile_id, sizeof(out.profile_id), "%s", profile_id.c_str());
        out.revision = revision;
        out.count = count;
        for (std::uint32_t i = 0; i < count; ++i) {
            out.entries[i] = entries[i];
        }
        return true;
    } catch (const YAML::Exception& exc) {
        reason = std::string("yaml: ") + exc.what();
        return false;
    }
}

bool try_profile_pointer(const std::filesystem::path& profile_dir, const nlohmann::json& pointer,
                         const char* camera_serial, const char* camera_model, double fps_cap,
                         SettingsProfile& out, std::string& reason) {
    if (!pointer.is_object()) {
        reason = "pointer bukan object";
        return false;
    }
    const std::string profile_id =
        pointer.contains("profile_id") && pointer["profile_id"].is_string()
            ? pointer["profile_id"].get<std::string>()
            : "";
    const int revision =
        pointer.contains("revision") && pointer["revision"].is_number_integer()
            ? pointer["revision"].get<int>()
            : 0;
    const std::string expected_hash =
        pointer.contains("sha256") && pointer["sha256"].is_string()
            ? pointer["sha256"].get<std::string>()
            : "";
    if (!valid_profile_id(profile_id) || revision < 1 || !valid_sha256_hex(expected_hash)) {
        reason = "pointer profil tidak valid";
        return false;
    }
    const std::filesystem::path path =
        profile_dir / "profiles" / profile_id / (std::to_string(revision) + ".yaml");
    std::string content;
    if (!read_profile_text(path, content)) {
        reason = "file profil tidak ada";
        return false;
    }
    std::string digest = sha256_hex(content);
    std::string expected_lower = expected_hash;
    std::transform(expected_lower.begin(), expected_lower.end(), expected_lower.begin(),
                   [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
    if (digest != expected_lower) {
        reason = "sha256 profil tidak cocok";
        return false;
    }
    SettingsProfile parsed;
    if (!parse_profile_yaml(content, camera_serial, camera_model, fps_cap, parsed, reason)) {
        return false;
    }
    if (profile_id != parsed.profile_id || revision != parsed.revision) {
        reason = "profile_id atau revision tidak cocok dengan pointer";
        return false;
    }
    out = parsed;
    std::snprintf(out.sha256, sizeof(out.sha256), "%s", digest.c_str());
    return true;
}

void append_reason(char* note, std::size_t capacity, const std::string& reason) {
    if (note == nullptr || capacity == 0) {
        return;
    }
    const std::size_t existing = std::strlen(note);
    if (existing >= capacity - 1) {
        return;
    }
    const std::size_t remaining = capacity - existing;
    std::snprintf(note + existing, remaining, "%s%s", existing > 0 ? "; " : "", reason.c_str());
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
            return error_result(kSettingsErrUnknownField, nullptr, &entry,
                                static_cast<std::uint32_t>(index));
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

SettingsApplyOutcome apply_settings_entries(SettingsNodeBackend& nodes, const SettingsEntry* entries,
                                             std::uint32_t count, std::uint32_t mode,
                                             double fps_cap, bool enforce_apply_limit) {
    SettingsApplyOutcome outcome;
    const SettingsValidationResult validation =
        enforce_apply_limit
            ? validate_settings_batch(entries, count, mode, fps_cap)
            : validate_profile_entries(entries, count, fps_cap);
    if (!validation.ok) {
        outcome.state = kSettingsAckRejected;
        outcome.error_code = validation.error_code;
        outcome.field_id = validation.field_id;
        outcome.selector_id = validation.selector_id;
        if (entries != nullptr && count > 0) {
            copy_request_entries(outcome, entries, count, validation.error_code,
                                 validation.entry_index);
        }
        return outcome;
    }
    if (count > kSettingsMaxSnapshotEntries) {
        outcome.state = kSettingsAckRejected;
        outcome.error_code = kSettingsErrBatchTooLarge;
        return outcome;
    }

    for (std::uint32_t i = 0; i < count; ++i) {
        const PrecheckResult pre = precheck_entry(nodes, entries[i], i);
        if (!pre.ok) {
            outcome.state = kSettingsAckRejected;
            outcome.error_code = pre.error_code;
            outcome.field_id = pre.field_id;
            outcome.selector_id = pre.selector_id;
            copy_request_entries(outcome, entries, count, pre.error_code, i);
            return outcome;
        }
    }

    SavedEntry saved[kSettingsMaxSnapshotEntries]{};
    constexpr std::uint32_t kCapacity = kSettingsMaxSnapshotEntries;
    std::uint32_t touched = 0;
    std::uint32_t failed_index = 0;
    std::uint32_t failure_code = kSettingsOk;
    SettingsEntry readbacks[kCapacity]{};
    bool failed = false;

    for (std::uint32_t i = 0; i < count; ++i) {
        touched = i + 1;
        const SettingsEntry& entry = entries[i];
        const SettingsFieldSpec* spec = find_settings_field(entry.field_id);
        SavedEntry& save = saved[i];
        save.old.field_id = entry.field_id;
        save.old.selector_id = entry.selector_id;
        if (spec->selector_node != nullptr) {
            if (!nodes.read_enum(spec->selector_node, save.old_selector, sizeof(save.old_selector))) {
                failure_code = kSettingsErrCameraNotReady;
                failed_index = i;
                failed = true;
                break;
            }
            save.selector_used = true;
            const char* symbol = selector_symbol_name(entry.selector_id);
            char current[64]{};
            if (symbol == nullptr || !nodes.write_enum(spec->selector_node, symbol) ||
                !nodes.read_enum(spec->selector_node, current, sizeof(current)) ||
                std::strcmp(current, symbol) != 0) {
                failure_code = kSettingsErrWriteFailed;
                failed_index = i;
                failed = true;
                break;
            }
        }
        if (!read_raw_value(nodes, *spec, save.old)) {
            failure_code = kSettingsErrCameraNotReady;
            failed_index = i;
            failed = true;
            break;
        }
        save.old_read_ok = true;

        if (spec->kind == kValueCommand) {
            if (!write_raw_value(nodes, *spec, entry)) {
                failure_code = kSettingsErrWriteFailed;
                failed_index = i;
                failed = true;
                break;
            }
            readbacks[i] = entry;
            readbacks[i].value_i64 = 0;
            readbacks[i].value_f64 = 0.0;
        } else {
            if (!write_raw_value(nodes, *spec, entry)) {
                failure_code = kSettingsErrWriteFailed;
                failed_index = i;
                failed = true;
                break;
            }
            SettingsEntry actual = entry;
            if (!read_raw_value(nodes, *spec, actual) || !values_match(entry, actual, *spec)) {
                failure_code = kSettingsErrReadbackMismatch;
                failed_index = i;
                failed = true;
                break;
            }
            actual.error_code = 0;
            actual.reserved = 0;
            readbacks[i] = actual;
        }

        if (save.selector_used) {
            char current[64]{};
            if (!nodes.write_enum(spec->selector_node, save.old_selector) ||
                !nodes.read_enum(spec->selector_node, current, sizeof(current)) ||
                std::strcmp(current, save.old_selector) != 0) {
                failure_code = kSettingsErrWriteFailed;
                failed_index = i;
                failed = true;
                break;
            }
        }
    }

    if (!failed) {
        outcome.state = kSettingsAckApplied;
        outcome.error_code = kSettingsOk;
        outcome.entry_count = count;
        for (std::uint32_t i = 0; i < count; ++i) {
            outcome.entries[i] = readbacks[i];
            outcome.entries[i].error_code = 0;
            outcome.entries[i].reserved = 0;
        }
        return outcome;
    }

    bool rollback_ok = true;
    for (std::uint32_t r = touched; r > 0; --r) {
        const std::uint32_t j = r - 1;
        const SettingsEntry& requested = entries[j];
        const SettingsFieldSpec* spec = find_settings_field(requested.field_id);
        SavedEntry& save = saved[j];
        if (save.selector_used) {
            const char* target = selector_symbol_name(requested.selector_id);
            char current[64]{};
            if (target == nullptr || !nodes.write_enum(spec->selector_node, target) ||
                !nodes.read_enum(spec->selector_node, current, sizeof(current)) ||
                std::strcmp(current, target) != 0) {
                rollback_ok = false;
            }
        }
        if (spec->kind != kValueCommand && save.old_read_ok) {
            SettingsEntry actual{};
            actual.field_id = save.old.field_id;
            actual.selector_id = save.old.selector_id;
            if (!write_raw_value(nodes, *spec, save.old) ||
                !read_raw_value(nodes, *spec, actual) ||
                !values_match(save.old, actual, *spec)) {
                rollback_ok = false;
            }
        }
        if (save.selector_used) {
            char current[64]{};
            if (!nodes.write_enum(spec->selector_node, save.old_selector) ||
                !nodes.read_enum(spec->selector_node, current, sizeof(current)) ||
                std::strcmp(current, save.old_selector) != 0) {
                rollback_ok = false;
            }
        }
    }

    outcome.state = kSettingsAckFailed;
    outcome.error_code = rollback_ok ? failure_code : kSettingsErrRollbackIncomplete;
    outcome.field_id = entries[failed_index].field_id;
    outcome.selector_id = entries[failed_index].selector_id;
    copy_request_entries(outcome, entries, count, failure_code, failed_index);
    for (std::uint32_t i = 0; i < outcome.entry_count; ++i) {
        const SettingsFieldSpec* spec = find_settings_field(entries[i].field_id);
        if (spec == nullptr) {
            continue;
        }
        SettingsEntry actual{};
        actual.field_id = entries[i].field_id;
        actual.selector_id = entries[i].selector_id;
        if (spec->kind != kValueCommand &&
            read_entry_via_selector(nodes, *spec, entries[i].selector_id, actual)) {
            actual.error_code = outcome.entries[i].error_code;
            actual.reserved = 0;
            outcome.entries[i] = actual;
        }
    }
    return outcome;
}

SettingsRequestResult handle_settings_request(SettingsControl& control,
                                              SettingsNodeBackend& nodes,
                                              std::uint64_t generation, double fps_cap,
                                              std::uint64_t& last_request_id,
                                              SettingsSnapshotCache& snapshot_cache) {
    SettingsEntry request_entries[kSettingsMaxRequestEntries]{};
    std::uint64_t request_id = 0;
    std::uint64_t request_generation = 0;
    std::uint32_t mode = 0;
    std::uint32_t count = 0;
    if (!control.read_request(request_id, request_generation, mode, request_entries,
                              kSettingsMaxRequestEntries, count)) {
        return SettingsRequestResult::kNone;
    }
    if (request_id == last_request_id) {
        return SettingsRequestResult::kNone;
    }
    last_request_id = request_id;
    if (request_generation != generation) {
        control.write_ack(request_id, generation, kSettingsAckRejected,
                          kSettingsErrGenerationMismatch, nullptr, 0);
        return SettingsRequestResult::kRejected;
    }

    SettingsApplyOutcome outcome =
        apply_settings_entries(nodes, request_entries, count, mode, fps_cap, true);
    if (outcome.state == kSettingsAckApplied) {
        const std::uint64_t now_ns = static_cast<std::uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::steady_clock::now().time_since_epoch())
                .count());
        for (std::uint32_t i = 0; i < outcome.entry_count; ++i) {
            bool found = false;
            for (std::uint32_t j = 0; j < snapshot_cache.count; ++j) {
                if (snapshot_cache.entries[j].field_id == outcome.entries[i].field_id &&
                    snapshot_cache.entries[j].selector_id == outcome.entries[i].selector_id) {
                    const std::uint32_t flags = snapshot_cache.entries[j].flags;
                    snapshot_cache.entries[j] = outcome.entries[i];
                    snapshot_cache.entries[j].flags = flags;
                    found = true;
                    break;
                }
            }
            if (!found && snapshot_cache.count < kSettingsMaxSnapshotEntries) {
                snapshot_cache.entries[snapshot_cache.count++] = outcome.entries[i];
            }
        }
        snapshot_cache.meta.captured_at_ns = now_ns;
        snapshot_cache.meta.entry_count = snapshot_cache.count;
        control.write_snapshot(generation, snapshot_cache.meta, snapshot_cache.entries,
                               snapshot_cache.count);
        control.write_ack(request_id, generation, kSettingsAckApplied, kSettingsOk,
                          outcome.entries, outcome.entry_count);
        return SettingsRequestResult::kApplied;
    }
    control.write_ack(request_id, generation, outcome.state, outcome.error_code,
                      outcome.entries, outcome.entry_count);
    return outcome.state == kSettingsAckRejected ? SettingsRequestResult::kRejected
                                                 : SettingsRequestResult::kFailed;
}

bool reject_pending_settings_request(SettingsControl& control, std::uint64_t generation,
                                     std::uint64_t& last_request_id) {
    SettingsEntry unused[kSettingsMaxRequestEntries]{};
    std::uint64_t request_id = 0;
    std::uint64_t request_generation = 0;
    std::uint32_t mode = 0;
    std::uint32_t count = 0;
    if (!control.read_request(request_id, request_generation, mode, unused,
                              kSettingsMaxRequestEntries, count)) {
        return false;
    }
    if (request_id == last_request_id) {
        return false;
    }
    last_request_id = request_id;
    const std::uint32_t code =
        request_generation == generation ? kSettingsErrCameraNotReady
                                         : kSettingsErrGenerationMismatch;
    control.write_ack(request_id, generation, kSettingsAckRejected, code, nullptr, 0);
    return true;
}

bool rebuild_settings_snapshot(SettingsControl& control, SettingsNodeBackend& nodes,
                               const SettingsDeviceInfo& device, std::uint64_t generation,
                               std::uint64_t captured_at_ns, SettingsSnapshotCache& cache) {
    cache = SettingsSnapshotCache{};
    std::snprintf(cache.meta.device_model, sizeof(cache.meta.device_model), "%s", device.model);
    std::snprintf(cache.meta.device_serial, sizeof(cache.meta.device_serial), "%s", device.serial);
    std::snprintf(cache.meta.device_firmware, sizeof(cache.meta.device_firmware), "%s",
                  device.firmware);
    cache.meta.captured_at_ns = captured_at_ns;

    for (std::uint32_t field_id = kFieldExposureAuto; field_id <= kFieldLineStatusAll; ++field_id) {
        const SettingsFieldSpec* spec = find_settings_field(static_cast<std::uint16_t>(field_id));
        if (spec == nullptr || spec->kind == kValueCommand) {
            continue;
        }
        for (std::uint16_t selector_id = 0; selector_id < 9; ++selector_id) {
            if ((spec->selector_mask & static_cast<std::uint16_t>(1u << selector_id)) == 0) {
                continue;
            }
            if (cache.count >= kSettingsMaxSnapshotEntries) {
                break;
            }
            SettingsEntry entry{};
            entry.field_id = spec->field_id;
            entry.selector_id = selector_id;
            if (!read_entry_via_selector(nodes, *spec, selector_id, entry)) {
                continue;
            }
            entry.error_code = 0;
            entry.reserved = 0;
            cache.entries[cache.count++] = entry;
        }
    }
    cache.meta.entry_count = cache.count;
    const std::uint64_t seq =
        control.write_snapshot(generation, cache.meta, cache.entries, cache.count);
    return seq != 0;
}

bool refresh_settings_frame_stats(SettingsControl& control, SettingsNodeBackend& nodes,
                                  std::uint64_t generation, std::uint64_t captured_at_ns,
                                  SettingsSnapshotCache& cache) {
    const std::uint16_t fields[] = {kFieldResultingFramePeriodUs, kFieldResultingFrameRateHz};
    bool updated = false;
    for (std::uint16_t field_id : fields) {
        const SettingsFieldSpec* spec = find_settings_field(field_id);
        if (spec == nullptr) {
            continue;
        }
        double value = 0.0;
        if (!nodes.read_double(spec->node_name, value)) {
            continue;
        }
        for (std::uint32_t i = 0; i < cache.count; ++i) {
            if (cache.entries[i].field_id == field_id && cache.entries[i].selector_id == kSelectorNone) {
                cache.entries[i].value_f64 = value;
                cache.entries[i].error_code = 0;
                updated = true;
                break;
            }
        }
    }
    if (!updated) {
        return false;
    }
    cache.meta.captured_at_ns = captured_at_ns;
    cache.meta.entry_count = cache.count;
    control.write_snapshot(generation, cache.meta, cache.entries, cache.count);
    return true;
}

bool load_camera_profile(const std::string& profile_dir, const char* camera_serial,
                         const char* camera_model, double fps_cap, SettingsProfile& out) {
    out = SettingsProfile{};
    out.source = SettingsProfileSource::kNone;
    const std::filesystem::path dir(profile_dir);
    const std::filesystem::path active_path = dir / "active.json";
    std::string active_text;
    if (!read_profile_text(active_path, active_text)) {
        append_reason(out.note, sizeof(out.note), "active.json tidak ada");
        return false;
    }
    nlohmann::json root;
    try {
        root = nlohmann::json::parse(active_text);
    } catch (const nlohmann::json::exception& exc) {
        append_reason(out.note, sizeof(out.note), std::string("active.json rusak: ") + exc.what());
        return false;
    }
    if (!root.is_object() || !root.contains("active") || !root["active"].is_object()) {
        append_reason(out.note, sizeof(out.note), "active.json tidak punya pointer active");
        return false;
    }
    std::string reason;
    SettingsProfile candidate;
    if (try_profile_pointer(dir, root["active"], camera_serial, camera_model, fps_cap, candidate,
                            reason)) {
        candidate.source = SettingsProfileSource::kActive;
        out = candidate;
        std::snprintf(out.note, sizeof(out.note), "active");
        return true;
    }
    append_reason(out.note, sizeof(out.note), "active gagal: " + reason);
    if (root.contains("last_good") && root["last_good"].is_object()) {
        SettingsProfile fallback;
        std::string fallback_reason;
        if (try_profile_pointer(dir, root["last_good"], camera_serial, camera_model, fps_cap,
                                fallback, fallback_reason)) {
            fallback.source = SettingsProfileSource::kLastGood;
            out = fallback;
            char preserved[kSettingsDeviceFirmwareMax * 2]{};
            std::snprintf(preserved, sizeof(preserved), "%s; last_good", out.note);
            std::snprintf(out.note, sizeof(out.note), "%s", preserved);
            return true;
        }
        append_reason(out.note, sizeof(out.note), "last_good gagal: " + fallback_reason);
    } else {
        append_reason(out.note, sizeof(out.note), "last_good tidak ada");
    }
    out.source = SettingsProfileSource::kNone;
    return false;
}

bool apply_camera_profile(SettingsNodeBackend& nodes, const SettingsProfile& profile,
                          double fps_cap, SettingsApplyOutcome& outcome) {
    if (profile.count == 0 || profile.count > kSettingsMaxSnapshotEntries) {
        outcome = SettingsApplyOutcome{};
        outcome.state = kSettingsAckRejected;
        outcome.error_code = kSettingsErrEmptyBatch;
        return false;
    }
    outcome = apply_settings_entries(nodes, profile.entries, profile.count, kSettingsModeLive,
                                     fps_cap, false);
    return outcome.state == kSettingsAckApplied;
}

std::string sha256_hex(const std::string& data) {
    static constexpr std::uint32_t kK[64] = {
        0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u,
        0xab1c5ed5u, 0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu,
        0x9bdc06a7u, 0xc19bf174u, 0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu,
        0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau, 0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
        0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u, 0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu,
        0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u, 0xa2bfe8a1u, 0xa81a664bu,
        0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u, 0x19a4c116u,
        0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
        0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffau, 0xa4506cebu, 0xbef9a3f7u,
        0xc67178f2u};
    std::uint32_t h[8] = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
                          0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
    std::string padded = data;
    const std::uint64_t bit_length = static_cast<std::uint64_t>(data.size()) * 8u;
    padded.push_back(static_cast<char>(0x80));
    while ((padded.size() % 64u) != 56u) {
        padded.push_back('\0');
    }
    for (int shift = 56; shift >= 0; shift -= 8) {
        padded.push_back(static_cast<char>((bit_length >> shift) & 0xffu));
    }
    for (std::size_t offset = 0; offset < padded.size(); offset += 64) {
        std::uint32_t w[64]{};
        for (int i = 0; i < 16; ++i) {
            const auto* p = reinterpret_cast<const unsigned char*>(padded.data() + offset + i * 4);
            w[i] = (static_cast<std::uint32_t>(p[0]) << 24) |
                   (static_cast<std::uint32_t>(p[1]) << 16) |
                   (static_cast<std::uint32_t>(p[2]) << 8) |
                   static_cast<std::uint32_t>(p[3]);
        }
        for (int i = 16; i < 64; ++i) {
            const std::uint32_t s0 = (w[i - 15] >> 7 | w[i - 15] << 25) ^
                                     (w[i - 15] >> 18 | w[i - 15] << 14) ^ (w[i - 15] >> 3);
            const std::uint32_t s1 = (w[i - 2] >> 17 | w[i - 2] << 15) ^
                                     (w[i - 2] >> 19 | w[i - 2] << 13) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        std::uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6],
                      hh = h[7];
        for (int i = 0; i < 64; ++i) {
            const std::uint32_t s1 = (e >> 6 | e << 26) ^ (e >> 11 | e << 21) ^ (e >> 25 | e << 7);
            const std::uint32_t ch = (e & f) ^ (~e & g);
            const std::uint32_t temp1 = hh + s1 + ch + kK[i] + w[i];
            const std::uint32_t s0 = (a >> 2 | a << 30) ^ (a >> 13 | a << 19) ^ (a >> 22 | a << 10);
            const std::uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            const std::uint32_t temp2 = s0 + maj;
            hh = g;
            g = f;
            f = e;
            e = d + temp1;
            d = c;
            c = b;
            b = a;
            a = temp1 + temp2;
        }
        h[0] += a;
        h[1] += b;
        h[2] += c;
        h[3] += d;
        h[4] += e;
        h[5] += f;
        h[6] += g;
        h[7] += hh;
    }
    char hex[65]{};
    for (int i = 0; i < 8; ++i) {
        std::snprintf(hex + i * 8, 9, "%08x", h[i]);
    }
    return std::string(hex, 64);
}

}  // namespace pallet
