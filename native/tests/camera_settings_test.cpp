#include <gtest/gtest.h>

#include <cstdint>
#include <cstring>

#include "camera_settings.hpp"

namespace {

pallet::SettingsEntry make_entry(std::uint16_t field_id, std::uint16_t selector_id = pallet::kSelectorNone) {
    pallet::SettingsEntry entry{};
    entry.field_id = field_id;
    entry.selector_id = selector_id;
    return entry;
}

pallet::SettingsEntry entry_float(std::uint16_t field_id, double value,
                                  std::uint16_t selector_id = pallet::kSelectorNone) {
    auto entry = make_entry(field_id, selector_id);
    entry.value_f64 = value;
    return entry;
}

pallet::SettingsEntry entry_int(std::uint16_t field_id, std::int64_t value,
                                std::uint16_t selector_id = pallet::kSelectorNone) {
    auto entry = make_entry(field_id, selector_id);
    entry.value_i64 = value;
    return entry;
}

}  // namespace

TEST(SettingsValidatorTest, SchemaCoversEveryFieldIdAndKey) {
    for (std::uint16_t id = pallet::kFieldExposureAuto; id <= pallet::kFieldLineStatusAll; ++id) {
        const auto* spec = pallet::find_settings_field(id);
        ASSERT_NE(spec, nullptr) << "field id " << id;
        EXPECT_EQ(spec->field_id, id);
        ASSERT_NE(spec->key, nullptr);
        EXPECT_EQ(pallet::find_settings_field_by_key(spec->key), spec);
    }
    EXPECT_EQ(pallet::find_settings_field(0), nullptr);
    EXPECT_EQ(pallet::find_settings_field(999), nullptr);
    EXPECT_EQ(pallet::find_settings_field_by_key("tidak_ada"), nullptr);

    const auto* exposure = pallet::find_settings_field(pallet::kFieldExposureUs);
    ASSERT_NE(exposure, nullptr);
    EXPECT_STREQ(exposure->key, "exposure_us");
    EXPECT_EQ(exposure->risk, pallet::kRiskLiveSafe);
    EXPECT_EQ(exposure->group, pallet::kGroupImageLighting);
    EXPECT_EQ(exposure->level, pallet::kLevelDefault);
    EXPECT_EQ(exposure->min_value, 200.0);
    EXPECT_EQ(exposure->max_value, 38000.0);

    const auto* balance = pallet::find_settings_field(pallet::kFieldBalanceRatioAbs);
    ASSERT_NE(balance, nullptr);
    EXPECT_EQ(balance->selector_mask, pallet::kSelectorMaskRgb);
    EXPECT_NEAR(balance->increment, 1.0 / 64.0, 1e-12);

    const auto* color = pallet::find_settings_field(pallet::kFieldColorAdjustmentHue);
    ASSERT_NE(color, nullptr);
    EXPECT_EQ(color->selector_mask, pallet::kSelectorMaskSixColors);
    EXPECT_NEAR(color->increment, 1.0 / 32.0, 1e-12);

    const auto* gamma_value = pallet::find_settings_field(pallet::kFieldGammaValue);
    ASSERT_NE(gamma_value, nullptr);
    EXPECT_EQ(gamma_value->risk, pallet::kRiskReadOnly);

    const auto* pixel_format = pallet::find_settings_field(pallet::kFieldPixelFormat);
    ASSERT_NE(pixel_format, nullptr);
    EXPECT_EQ(pixel_format->risk, pallet::kRiskStructural);
}

TEST(SettingsValidatorTest, ValidLiveBatchPasses) {
    const pallet::SettingsEntry entries[] = {
        entry_float(pallet::kFieldExposureUs, 36000.0),
        entry_int(pallet::kFieldGainRaw, 239),
        entry_float(pallet::kFieldBalanceRatioAbs, 1.75, pallet::kSelectorRed),
        entry_int(pallet::kFieldGammaEnable, 0),
    };
    const auto result = pallet::validate_settings_batch(entries, 4, pallet::kSettingsModeLive, 25.0);
    EXPECT_TRUE(result.ok) << result.error_code;
    EXPECT_EQ(result.error_code, pallet::kSettingsOk);

    const pallet::SettingsEntry single = entry_float(pallet::kFieldColorAdjustmentHue, -0.0625, pallet::kSelectorRed);
    EXPECT_TRUE(pallet::validate_settings_batch(&single, 1, pallet::kSettingsModeLive, 25.0).ok);
}

TEST(SettingsValidatorTest, RejectsUnknownStructuralAndReadOnlyFields) {
    auto unknown = entry_int(999, 1);
    auto result = pallet::validate_settings_entry(unknown, pallet::kSettingsModeLive);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrUnknownField);

    auto pixel_format = entry_int(pallet::kFieldPixelFormat, 1);
    result = pallet::validate_settings_entry(pixel_format, pallet::kSettingsModeLive);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrUnsupportedField);

    auto aoi = entry_int(pallet::kFieldAutoAoiWidth, 1920, pallet::kSelectorAoi1);
    result = pallet::validate_settings_entry(aoi, pallet::kSettingsModeLive);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrUnsupportedField);

    auto temperature = entry_float(pallet::kFieldTemperatureAbs, 300.0);
    result = pallet::validate_settings_entry(temperature, pallet::kSettingsModeLive);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrReadOnlyField);

    auto gamma_selector = entry_int(pallet::kFieldGammaSelector, 0);
    result = pallet::validate_settings_entry(gamma_selector, pallet::kSettingsModeLive);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrReadOnlyField);
}

TEST(SettingsValidatorTest, AutoModesOnlyAllowedInTuningExceptOffRestore) {
    auto auto_off = entry_int(pallet::kFieldExposureAuto, 0);
    EXPECT_TRUE(pallet::validate_settings_entry(auto_off, pallet::kSettingsModeLive).ok);

    auto auto_continuous = entry_int(pallet::kFieldExposureAuto, 2);
    auto result = pallet::validate_settings_entry(auto_continuous, pallet::kSettingsModeLive);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrNotAllowedInMode);
    EXPECT_TRUE(pallet::validate_settings_entry(auto_continuous, pallet::kSettingsModeTuning).ok);

    auto gain_once = entry_int(pallet::kFieldGainAuto, 1);
    result = pallet::validate_settings_entry(gain_once, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrNotAllowedInMode);
    EXPECT_TRUE(pallet::validate_settings_entry(gain_once, pallet::kSettingsModeTuning).ok);

    auto target = entry_int(pallet::kFieldAutoTargetValue, 110);
    result = pallet::validate_settings_entry(target, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrNotAllowedInMode);
    EXPECT_TRUE(pallet::validate_settings_entry(target, pallet::kSettingsModeTuning).ok);

    auto reset = entry_int(pallet::kFieldBalanceWhiteReset, 0);
    result = pallet::validate_settings_entry(reset, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrNotAllowedInMode);
    EXPECT_TRUE(pallet::validate_settings_entry(reset, pallet::kSettingsModeTuning).ok);
}

TEST(SettingsValidatorTest, RejectsRangeEnumSelectorAndAlignmentErrors) {
    auto high_exposure = entry_float(pallet::kFieldExposureUs, 38001.0);
    auto result = pallet::validate_settings_entry(high_exposure, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrOutOfRange);

    auto unaligned = entry_float(pallet::kFieldBalanceRatioAbs, 1.70, pallet::kSelectorRed);
    result = pallet::validate_settings_entry(unaligned, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrNotAligned);

    auto wrong_selector = entry_float(pallet::kFieldBalanceRatioAbs, 1.75, pallet::kSelectorGreen);
    result = pallet::validate_settings_entry(wrong_selector, pallet::kSettingsModeLive);
    EXPECT_TRUE(result.ok);
    auto no_selector = entry_float(pallet::kFieldBalanceRatioAbs, 1.75, pallet::kSelectorNone);
    result = pallet::validate_settings_entry(no_selector, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidSelector);

    auto bad_bool = entry_int(pallet::kFieldGammaEnable, 2);
    result = pallet::validate_settings_entry(bad_bool, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidValue);

    auto bad_enum = entry_int(pallet::kFieldLightSourceSelector, 99);
    result = pallet::validate_settings_entry(bad_enum, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidEnum);

    auto bad_command = entry_int(pallet::kFieldBalanceWhiteReset, 1);
    result = pallet::validate_settings_entry(bad_command, pallet::kSettingsModeTuning);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidValue);

    auto invalid_selector_high = entry_float(pallet::kFieldBalanceRatioAbs, 1.75, 16);
    result = pallet::validate_settings_entry(invalid_selector_high, pallet::kSettingsModeLive);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidSelector);
}

TEST(SettingsValidatorTest, RejectsCrossFieldViolations) {
    const pallet::SettingsEntry exposure = entry_float(pallet::kFieldExposureUs, 38000.0);
    auto result = pallet::validate_settings_batch(&exposure, 1, pallet::kSettingsModeLive, 30.0);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrOutOfRange);
    EXPECT_EQ(result.field_id, pallet::kFieldExposureUs);

    const pallet::SettingsEntry auto_limits[] = {
        entry_float(pallet::kFieldAutoExposureLowerLimit, 2000.0),
        entry_float(pallet::kFieldAutoExposureUpperLimit, 1000.0),
    };
    result = pallet::validate_settings_batch(auto_limits, 2, pallet::kSettingsModeTuning, 25.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrOutOfRange);
    EXPECT_EQ(result.field_id, pallet::kFieldAutoExposureUpperLimit);

    const pallet::SettingsEntry gain_limits[] = {
        entry_int(pallet::kFieldAutoGainLowerLimit, 200),
        entry_int(pallet::kFieldAutoGainUpperLimit, 100),
    };
    result = pallet::validate_settings_batch(gain_limits, 2, pallet::kSettingsModeTuning, 25.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrOutOfRange);
    EXPECT_EQ(result.field_id, pallet::kFieldAutoGainUpperLimit);
}

TEST(SettingsValidatorTest, BatchLimitsAndInvalidRequest) {
    pallet::SettingsEntry entries[5];
    for (auto& entry : entries) {
        entry = entry_int(pallet::kFieldGainRaw, 239);
    }
    auto result = pallet::validate_settings_batch(entries, 5, pallet::kSettingsModeLive, 25.0);
    EXPECT_FALSE(result.ok);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrBatchTooLarge);

    result = pallet::validate_settings_batch(entries, 0, pallet::kSettingsModeLive, 25.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrEmptyBatch);
    result = pallet::validate_settings_batch(nullptr, 1, pallet::kSettingsModeLive, 25.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrEmptyBatch);

    pallet::SettingsEntry many[17];
    for (auto& entry : many) {
        entry = entry_int(pallet::kFieldGainRaw, 239);
    }
    result = pallet::validate_settings_batch(many, 17, pallet::kSettingsModeLive, 25.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrBatchTooLarge);

    result = pallet::validate_settings_batch(entries, 1, 99, 25.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidRequest);
    result = pallet::validate_settings_batch(entries, 1, pallet::kSettingsModeLive, 0.0);
    EXPECT_EQ(result.error_code, pallet::kSettingsErrInvalidRequest);
}
