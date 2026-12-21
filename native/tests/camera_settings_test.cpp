#include <gtest/gtest.h>

#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "camera_settings.hpp"
#include "shm.hpp"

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

namespace {

class FakeSettingsNodeMap : public pallet::SettingsNodeBackend {
  public:
    struct Spec {
        enum Type { kFloat,
                    kInt,
                    kBool,
                    kEnum,
                    kCommand } type = kFloat;
        double min_value = 0.0;
        double max_value = 0.0;
        double increment = 0.0;
        std::vector<std::string> symbols;
        bool available = true;
        bool writable = true;
    };

    FakeSettingsNodeMap() { setup(); }

    void set_selector(const std::string& node, const std::string& symbol) {
        enums[node] = symbol;
    }

    std::string selector(const std::string& node) const {
        const auto it = enums.find(node);
        return it == enums.end() ? std::string() : it->second;
    }

    double float_value(const std::string& node) const {
        const auto it = floats.find(storage_key(node));
        return it == floats.end() ? 0.0 : it->second;
    }

    std::int64_t int_value(const std::string& node) const {
        const auto it = ints.find(storage_key(node));
        return it == ints.end() ? 0 : it->second;
    }

    bool contains(const char* node) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        return it != specs.end() && it->second.available;
    }

    bool is_writable(const char* node) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        return it != specs.end() && it->second.available && it->second.writable;
    }

    bool read_double(const char* node, double& value) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kFloat || !it->second.available) {
            return false;
        }
        const std::string key = storage_key(node);
        const auto value_it = floats.find(key);
        if (value_it == floats.end()) {
            return false;
        }
        value = value_it->second;
        return true;
    }

    bool read_int(const char* node, std::int64_t& value) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kInt || !it->second.available) {
            return false;
        }
        const auto value_it = ints.find(storage_key(node));
        if (value_it == ints.end()) {
            return false;
        }
        value = value_it->second;
        return true;
    }

    bool read_bool(const char* node, bool& value) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kBool || !it->second.available) {
            return false;
        }
        const auto value_it = bools.find(node);
        if (value_it == bools.end()) {
            return false;
        }
        value = value_it->second;
        return true;
    }

    bool read_enum(const char* node, char* value, std::size_t capacity) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kEnum || !it->second.available ||
            value == nullptr || capacity == 0) {
            return false;
        }
        const auto value_it = enums.find(node);
        if (value_it == enums.end()) {
            return false;
        }
        std::snprintf(value, capacity, "%s", value_it->second.c_str());
        return true;
    }

    bool enum_allowed(const char* node, const char* symbol) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kEnum || symbol == nullptr) {
            return false;
        }
        for (const auto& item : it->second.symbols) {
            if (item == symbol) {
                return true;
            }
        }
        return false;
    }

    bool get_bounds(const char* node, double& min_value, double& max_value,
                    double& increment) const override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() ||
            (it->second.type != Spec::kFloat && it->second.type != Spec::kInt)) {
            return false;
        }
        min_value = it->second.min_value;
        max_value = it->second.max_value;
        increment = it->second.increment;
        return true;
    }

    bool write_double(const char* node, double value) override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kFloat || !it->second.writable) {
            return false;
        }
        const std::string key = storage_key(node);
        const auto fail = fail_write_values.find(key);
        if (fail != fail_write_values.end() &&
            std::fabs(fail->second - value) <= 1e-9) {
            return false;
        }
        double stored = value;
        const auto corrupt = corrupt_next_write.find(key);
        if (corrupt != corrupt_next_write.end()) {
            stored += corrupt->second;
            corrupt_next_write.erase(corrupt);
        }
        floats[key] = stored;
        return true;
    }

    bool write_int(const char* node, std::int64_t value) override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kInt || !it->second.writable) {
            return false;
        }
        const std::string key = storage_key(node);
        const auto fail = fail_write_values.find(key);
        if (fail != fail_write_values.end() &&
            std::fabs(fail->second - static_cast<double>(value)) <= 1e-9) {
            return false;
        }
        std::int64_t stored = value;
        const auto corrupt = corrupt_next_write.find(key);
        if (corrupt != corrupt_next_write.end()) {
            stored += static_cast<std::int64_t>(corrupt->second);
            corrupt_next_write.erase(corrupt);
        }
        ints[key] = stored;
        return true;
    }

    bool write_bool(const char* node, bool value) override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kBool || !it->second.writable) {
            return false;
        }
        bools[node] = value;
        return true;
    }

    bool write_enum(const char* node, const char* symbol) override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kEnum || !it->second.writable ||
            !enum_allowed(node, symbol)) {
            return false;
        }
        enums[node] = symbol;
        return true;
    }

    bool execute_command(const char* node) override {
        const auto it = specs.find(node == nullptr ? "" : node);
        if (it == specs.end() || it->second.type != Spec::kCommand || !it->second.writable) {
            return false;
        }
        command_count += 1;
        return true;
    }

    std::map<std::string, double> fail_write_values;
    std::map<std::string, double> corrupt_next_write;
    int command_count = 0;

  private:
    std::string storage_key(const std::string& node) const {
        if (node == "BalanceRatioAbs" || node == "BalanceRatioRaw") {
            return node + "|" + selector("BalanceRatioSelector");
        }
        if (node == "ColorAdjustmentHue" || node == "ColorAdjustmentSaturation") {
            return node + "|" + selector("ColorAdjustmentSelector");
        }
        if (node == "AutoFunctionAOIWidth" || node == "AutoFunctionAOIHeight" ||
            node == "AutoFunctionAOIOffsetX" || node == "AutoFunctionAOIOffsetY") {
            return node + "|" + selector("AutoFunctionAOISelector");
        }
        return node;
    }

    void add_float(const std::string& name, double min_value, double max_value, double increment,
                   double value) {
        Spec spec;
        spec.type = Spec::kFloat;
        spec.min_value = min_value;
        spec.max_value = max_value;
        spec.increment = increment;
        specs[name] = spec;
        floats[name] = value;
    }

    void add_int(const std::string& name, double min_value, double max_value, double increment,
                 std::int64_t value) {
        Spec spec;
        spec.type = Spec::kInt;
        spec.min_value = min_value;
        spec.max_value = max_value;
        spec.increment = increment;
        specs[name] = spec;
        ints[name] = value;
    }

    void add_bool(const std::string& name, bool value) {
        Spec spec;
        spec.type = Spec::kBool;
        spec.min_value = 0.0;
        spec.max_value = 1.0;
        specs[name] = spec;
        bools[name] = value;
    }

    void add_enum(const std::string& name, std::vector<std::string> symbols,
                  const std::string& value) {
        Spec spec;
        spec.type = Spec::kEnum;
        spec.symbols = std::move(symbols);
        specs[name] = spec;
        enums[name] = value;
    }

    void add_command(const std::string& name) {
        Spec spec;
        spec.type = Spec::kCommand;
        specs[name] = spec;
    }

    void setup() {
        add_float("ExposureTimeAbs", 200.0, 38000.0, 1.0, 38000.0);
        add_int("GainRaw", 0.0, 360.0, 1.0, 238);
        add_bool("GammaEnable", true);
        add_int("BlackLevelRaw", 0.0, 511.0, 1.0, 0);
        add_int("DigitalShift", 0.0, 4.0, 1.0, 0);
        add_enum("BalanceWhiteAuto", {"Off", "Once", "Continuous"}, "Off");
        add_enum("ExposureAuto", {"Off", "Once", "Continuous"}, "Off");
        add_enum("GainAuto", {"Off", "Once", "Continuous"}, "Off");
        add_enum("LightSourceSelector", {"Off", "Custom", "Daylight", "Tungsten", "Daylight6500K"},
                 "Daylight");
        add_float("ColorTransformationMatrixFactor", 0.0, 1.0, 1.0 / 65536.0, 1.0);
        add_bool("ColorAdjustmentEnable", true);
        add_command("BalanceWhiteReset");

        add_enum("BalanceRatioSelector", {"Red", "Green", "Blue"}, "Green");
        add_float("BalanceRatioAbs", 0.0, 15.984375, 1.0 / 64.0, 0.0);
        add_int("BalanceRatioRaw", 0.0, 1023.0, 1.0, 0);
        for (const char* color : {"Red", "Green", "Blue"}) {
            floats[std::string("BalanceRatioAbs|") + color] = 1.0;
            ints[std::string("BalanceRatioRaw|") + color] = 64;
        }

        add_enum("ColorAdjustmentSelector", {"Red", "Yellow", "Green", "Cyan", "Blue", "Magenta"},
                 "Cyan");
        add_float("ColorAdjustmentHue", -4.0, 3.96875, 1.0 / 32.0, 0.0);
        add_float("ColorAdjustmentSaturation", 0.0, 1.9921875, 1.0 / 128.0, 1.0);
        for (const char* color : {"Red", "Yellow", "Green", "Cyan", "Blue", "Magenta"}) {
            floats[std::string("ColorAdjustmentHue|") + color] = 0.0;
            floats[std::string("ColorAdjustmentSaturation|") + color] = 1.0;
        }

        add_float("ResultingFramePeriodAbs", 1.0, 1e9, 0.0, 40000.0);
        add_float("ResultingFrameRateAbs", 0.0, 1e6, 0.0, 25.0);
    }

    std::map<std::string, Spec> specs;
    std::map<std::string, double> floats;
    std::map<std::string, std::int64_t> ints;
    std::map<std::string, bool> bools;
    std::map<std::string, std::string> enums;
};

std::string temp_file(const char* label) {
    const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
    return (std::filesystem::temp_directory_path() /
            (std::string("pallet_") + label + "_" + std::to_string(stamp) + ".shm"))
        .string();
}

void write_text_file(const std::filesystem::path& path, const std::string& content) {
    std::filesystem::create_directories(path.parent_path());
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    output << content;
    output.close();
}

}  // namespace

TEST(SettingsApplyTest, AppliesBatchReadbackSnapshotAndSelectorRestore) {
    const std::string path = temp_file("apply");
    std::filesystem::remove(path);
    FakeSettingsNodeMap nodes;
    nodes.set_selector("BalanceRatioSelector", "Green");
    nodes.set_selector("ColorAdjustmentSelector", "Cyan");
    pallet::SettingsControl control(path);
    control.initialize(55);
    pallet::SettingsSnapshotCache cache;
    const pallet::SettingsDeviceInfo device = {"acA1920-40gc", "24173813", "fw"};
    EXPECT_TRUE(pallet::rebuild_settings_snapshot(control, nodes, device, 55, 1000, cache));
    ASSERT_GT(cache.count, 0u);

    const pallet::SettingsEntry entries[] = {
        entry_float(pallet::kFieldExposureUs, 36000.0),
        entry_int(pallet::kFieldGainRaw, 240),
        entry_float(pallet::kFieldBalanceRatioAbs, 1.75, pallet::kSelectorRed),
        entry_float(pallet::kFieldColorAdjustmentHue, -0.0625, pallet::kSelectorYellow),
    };
    control.write_request(101, 55, pallet::kSettingsModeLive, entries, 4);
    std::uint64_t last_id = 0;
    EXPECT_EQ(pallet::handle_settings_request(control, nodes, 55, 25.0, last_id, cache),
              pallet::SettingsRequestResult::kApplied);
    EXPECT_EQ(last_id, 101u);
    std::uint32_t state = 0;
    std::uint32_t error = 0;
    std::uint32_t count = 0;
    pallet::SettingsEntry ack[16]{};
    ASSERT_TRUE(control.read_ack(101, 55, state, error, ack, 16, count));
    EXPECT_EQ(state, pallet::kSettingsAckApplied);
    EXPECT_EQ(error, pallet::kSettingsOk);
    EXPECT_EQ(count, 4u);
    EXPECT_DOUBLE_EQ(ack[0].value_f64, 36000.0);
    EXPECT_EQ(ack[1].value_i64, 240);
    EXPECT_DOUBLE_EQ(ack[2].value_f64, 1.75);
    EXPECT_DOUBLE_EQ(ack[3].value_f64, -0.0625);
    EXPECT_DOUBLE_EQ(nodes.float_value("ExposureTimeAbs"), 36000.0);
    EXPECT_EQ(nodes.int_value("GainRaw"), 240);
    EXPECT_DOUBLE_EQ(nodes.float_value("BalanceRatioAbs"), 1.0);
    EXPECT_EQ(nodes.selector("BalanceRatioSelector"), "Green");
    EXPECT_EQ(nodes.selector("ColorAdjustmentSelector"), "Cyan");
    EXPECT_DOUBLE_EQ(nodes.float_value("ColorAdjustmentHue"), 0.0);
    EXPECT_TRUE(pallet::handle_settings_request(control, nodes, 55, 25.0, last_id, cache) ==
                pallet::SettingsRequestResult::kNone);

    std::uint64_t generation = 0;
    std::uint64_t seq = 0;
    pallet::SettingsSnapshotMeta meta{};
    pallet::SettingsEntry snapshot[128]{};
    ASSERT_TRUE(control.read_snapshot(generation, seq, meta, snapshot, 128, count));
    bool found_exposure = false;
    bool found_balance = false;
    for (std::uint32_t i = 0; i < count; ++i) {
        if (snapshot[i].field_id == pallet::kFieldExposureUs &&
            snapshot[i].selector_id == pallet::kSelectorNone) {
            found_exposure = true;
            EXPECT_DOUBLE_EQ(snapshot[i].value_f64, 36000.0);
        }
        if (snapshot[i].field_id == pallet::kFieldBalanceRatioAbs &&
            snapshot[i].selector_id == pallet::kSelectorRed) {
            found_balance = true;
            EXPECT_DOUBLE_EQ(snapshot[i].value_f64, 1.75);
        }
    }
    EXPECT_TRUE(found_exposure);
    EXPECT_TRUE(found_balance);
    EXPECT_GT(seq, 1u);
    std::filesystem::remove(path);
}

TEST(SettingsApplyTest, RejectsGenerationMismatchAndProductionAuto) {
    const std::string path = temp_file("reject");
    std::filesystem::remove(path);
    FakeSettingsNodeMap nodes;
    pallet::SettingsControl control(path);
    control.initialize(77);
    pallet::SettingsSnapshotCache cache;
    const pallet::SettingsDeviceInfo device = {"acA1920-40gc", "24173813", "fw"};
    ASSERT_TRUE(pallet::rebuild_settings_snapshot(control, nodes, device, 77, 1000, cache));

    const pallet::SettingsEntry exposure = entry_float(pallet::kFieldExposureUs, 35000.0);
    control.write_request(201, 76, pallet::kSettingsModeLive, &exposure, 1);
    std::uint64_t last_id = 0;
    EXPECT_EQ(pallet::handle_settings_request(control, nodes, 77, 25.0, last_id, cache),
              pallet::SettingsRequestResult::kRejected);
    EXPECT_DOUBLE_EQ(nodes.float_value("ExposureTimeAbs"), 38000.0);
    std::uint32_t state = 0;
    std::uint32_t error = 0;
    std::uint32_t count = 0;
    pallet::SettingsEntry ack[16]{};
    ASSERT_TRUE(control.read_ack(201, 77, state, error, ack, 16, count));
    EXPECT_EQ(state, pallet::kSettingsAckRejected);
    EXPECT_EQ(error, pallet::kSettingsErrGenerationMismatch);
    EXPECT_EQ(count, 0u);

    const pallet::SettingsEntry auto_continuous =
        entry_int(pallet::kFieldExposureAuto, 2);
    control.write_request(202, 77, pallet::kSettingsModeLive, &auto_continuous, 1);
    EXPECT_EQ(pallet::handle_settings_request(control, nodes, 77, 25.0, last_id, cache),
              pallet::SettingsRequestResult::kRejected);
    ASSERT_TRUE(control.read_ack(202, 77, state, error, ack, 16, count));
    EXPECT_EQ(state, pallet::kSettingsAckRejected);
    EXPECT_EQ(error, pallet::kSettingsErrNotAllowedInMode);
    EXPECT_EQ(nodes.selector("ExposureAuto"), "Off");

    control.write_request(203, 77, pallet::kSettingsModeTuning, &auto_continuous, 1);
    EXPECT_EQ(pallet::handle_settings_request(control, nodes, 77, 25.0, last_id, cache),
              pallet::SettingsRequestResult::kApplied);
    EXPECT_EQ(nodes.selector("ExposureAuto"), "Continuous");
    std::filesystem::remove(path);
}

TEST(SettingsApplyTest, RollbackRestoresValuesAndSelectorOnReadbackMismatch) {
    const std::string path = temp_file("rollback");
    std::filesystem::remove(path);
    FakeSettingsNodeMap nodes;
    nodes.set_selector("BalanceRatioSelector", "Blue");
    pallet::SettingsControl control(path);
    control.initialize(9);
    pallet::SettingsSnapshotCache cache;
    const pallet::SettingsDeviceInfo device = {"acA1920-40gc", "24173813", "fw"};
    ASSERT_TRUE(pallet::rebuild_settings_snapshot(control, nodes, device, 9, 1000, cache));
    nodes.corrupt_next_write["BalanceRatioAbs|Red"] = 0.5;

    const pallet::SettingsEntry entries[] = {
        entry_float(pallet::kFieldExposureUs, 35000.0),
        entry_float(pallet::kFieldBalanceRatioAbs, 1.75, pallet::kSelectorRed),
    };
    control.write_request(301, 9, pallet::kSettingsModeLive, entries, 2);
    std::uint64_t last_id = 0;
    EXPECT_EQ(pallet::handle_settings_request(control, nodes, 9, 25.0, last_id, cache),
              pallet::SettingsRequestResult::kFailed);
    std::uint32_t state = 0;
    std::uint32_t error = 0;
    std::uint32_t count = 0;
    pallet::SettingsEntry ack[16]{};
    ASSERT_TRUE(control.read_ack(301, 9, state, error, ack, 16, count));
    EXPECT_EQ(state, pallet::kSettingsAckFailed);
    EXPECT_EQ(error, pallet::kSettingsErrReadbackMismatch);
    EXPECT_EQ(count, 2u);
    EXPECT_DOUBLE_EQ(nodes.float_value("ExposureTimeAbs"), 38000.0);
    EXPECT_DOUBLE_EQ(nodes.float_value("BalanceRatioAbs"), 1.0);
    EXPECT_EQ(nodes.selector("BalanceRatioSelector"), "Blue");
    EXPECT_DOUBLE_EQ(ack[0].value_f64, 38000.0);
    EXPECT_DOUBLE_EQ(ack[1].value_f64, 1.0);
    EXPECT_EQ(ack[1].error_code, pallet::kSettingsErrReadbackMismatch);
    std::filesystem::remove(path);
}

TEST(SettingsApplyTest, RollbackIncompleteIsReportedAndRollbackAfterSuccessfulPrefix) {
    const std::string path = temp_file("incomplete");
    std::filesystem::remove(path);
    FakeSettingsNodeMap nodes;
    nodes.fail_write_values["ExposureTimeAbs"] = 38000.0;
    pallet::SettingsControl control(path);
    control.initialize(33);
    pallet::SettingsSnapshotCache cache;
    const pallet::SettingsDeviceInfo device = {"acA1920-40gc", "24173813", "fw"};
    ASSERT_TRUE(pallet::rebuild_settings_snapshot(control, nodes, device, 33, 1000, cache));
    nodes.corrupt_next_write["GainRaw"] = 5.0;
    const pallet::SettingsEntry valid_entries[] = {
        entry_float(pallet::kFieldExposureUs, 35000.0),
        entry_int(pallet::kFieldGainRaw, 240),
    };
    control.write_request(401, 33, pallet::kSettingsModeLive, valid_entries, 2);
    std::uint64_t last_id = 0;
    EXPECT_EQ(pallet::handle_settings_request(control, nodes, 33, 25.0, last_id, cache),
              pallet::SettingsRequestResult::kFailed);
    std::uint32_t state = 0;
    std::uint32_t error = 0;
    std::uint32_t count = 0;
    pallet::SettingsEntry ack[16]{};
    ASSERT_TRUE(control.read_ack(401, 33, state, error, ack, 16, count));
    EXPECT_EQ(state, pallet::kSettingsAckFailed);
    EXPECT_EQ(error, pallet::kSettingsErrRollbackIncomplete);
    EXPECT_DOUBLE_EQ(nodes.float_value("ExposureTimeAbs"), 35000.0);
    EXPECT_EQ(nodes.int_value("GainRaw"), 238);
    std::filesystem::remove(path);
}

TEST(SettingsApplyTest, AllSixColorSectorsAndRgbChannelsApplyWithSelectorRestore) {
    const std::string path = temp_file("sectors");
    std::filesystem::remove(path);
    FakeSettingsNodeMap nodes;
    pallet::SettingsControl control(path);
    control.initialize(88);
    pallet::SettingsSnapshotCache cache;
    const pallet::SettingsDeviceInfo device = {"acA1920-40gc", "24173813", "fw"};
    ASSERT_TRUE(pallet::rebuild_settings_snapshot(control, nodes, device, 88, 1000, cache));

    const std::pair<std::uint16_t, const char*> rgb[] = {
        {pallet::kSelectorRed, "Red"}, {pallet::kSelectorGreen, "Green"},
        {pallet::kSelectorBlue, "Blue"}};
    double value = 1.0;
    std::uint64_t request_id = 500;
    for (const auto& channel : rgb) {
        const pallet::SettingsEntry entry =
            entry_float(pallet::kFieldBalanceRatioAbs, value, channel.first);
        control.write_request(++request_id, 88, pallet::kSettingsModeLive, &entry, 1);
        std::uint64_t last_id = request_id - 1;
        EXPECT_EQ(pallet::handle_settings_request(control, nodes, 88, 25.0, last_id, cache),
                  pallet::SettingsRequestResult::kApplied);
        EXPECT_EQ(nodes.selector("BalanceRatioSelector"), "Green");
        value += 1.0 / 64.0;
    }

    const std::pair<std::uint16_t, const char*> colors[] = {
        {pallet::kSelectorRed, "Red"},   {pallet::kSelectorYellow, "Yellow"},
        {pallet::kSelectorGreen, "Green"}, {pallet::kSelectorCyan, "Cyan"},
        {pallet::kSelectorBlue, "Blue"}, {pallet::kSelectorMagenta, "Magenta"}};
    double hue = 0.0;
    for (const auto& color : colors) {
        const pallet::SettingsEntry entry =
            entry_float(pallet::kFieldColorAdjustmentHue, hue, color.first);
        control.write_request(++request_id, 88, pallet::kSettingsModeLive, &entry, 1);
        std::uint64_t last_id = request_id - 1;
        EXPECT_EQ(pallet::handle_settings_request(control, nodes, 88, 25.0, last_id, cache),
                  pallet::SettingsRequestResult::kApplied);
        EXPECT_EQ(nodes.selector("ColorAdjustmentSelector"), "Cyan");
        hue += 1.0 / 32.0;
    }
    for (const auto& color : colors) {
        const pallet::SettingsEntry entry =
            entry_float(pallet::kFieldColorAdjustmentSaturation, 1.5, color.first);
        control.write_request(++request_id, 88, pallet::kSettingsModeLive, &entry, 1);
        std::uint64_t last_id = request_id - 1;
        EXPECT_EQ(pallet::handle_settings_request(control, nodes, 88, 25.0, last_id, cache),
                  pallet::SettingsRequestResult::kApplied);
    }
    EXPECT_EQ(nodes.selector("ColorAdjustmentSelector"), "Cyan");
    std::filesystem::remove(path);
}

TEST(SettingsProfileTest, Sha256KnownVector) {
    EXPECT_EQ(pallet::sha256_hex("abc"),
              "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    EXPECT_EQ(pallet::sha256_hex(""),
              "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
}

TEST(SettingsProfileTest, LoadsActiveFallsBackToLastGoodAndThenYaml) {
    const std::filesystem::path root =
        std::filesystem::temp_directory_path() /
        ("pallet_profile_" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    const std::string yaml =
        "schema_version: 1\n"
        "profile_id: production\n"
        "revision: 1\n"
        "created_at: \"2026-12-21T00:00:00Z\"\n"
        "camera:\n"
        "  serial: \"24173813\"\n"
        "  model: \"acA1920-40gc\"\n"
        "controls:\n"
        "  - key: exposure_us\n"
        "    selector: none\n"
        "    value: 36000.0\n"
        "  - key: gain_raw\n"
        "    selector: none\n"
        "    value: 240\n"
        "  - key: balance_ratio_abs\n"
        "    selector: Red\n"
        "    value: 1.75\n";
    const std::filesystem::path profile_path = root / "profiles" / "production" / "1.yaml";
    write_text_file(profile_path, yaml);
    const std::string good_hash = pallet::sha256_hex(yaml);
    const std::filesystem::path active_path = root / "active.json";
    write_text_file(active_path,
                    std::string("{\"schema_version\":1,\"active\":{\"profile_id\":\"production\","
                                "\"revision\":1,\"sha256\":\"") +
                        good_hash +
                        "\",\"applied_at\":\"2026-12-21T00:00:00Z\"},\"last_good\":null}\n");

    pallet::SettingsProfile profile;
    EXPECT_TRUE(pallet::load_camera_profile(root.string(), "24173813", "acA1920-40gc", 25.0,
                                            profile));
    EXPECT_EQ(profile.source, pallet::SettingsProfileSource::kActive);
    EXPECT_STREQ(profile.profile_id, "production");
    EXPECT_EQ(profile.revision, 1);
    EXPECT_EQ(profile.count, 3u);
    EXPECT_DOUBLE_EQ(profile.entries[0].value_f64, 36000.0);
    EXPECT_EQ(profile.entries[2].selector_id, pallet::kSelectorRed);
    EXPECT_STREQ(profile.sha256, good_hash.c_str());

    write_text_file(active_path,
                    std::string("{\"schema_version\":1,\"active\":{\"profile_id\":\"production\","
                                "\"revision\":2,\"sha256\":\"00000000000000000000000000000000"
                                "00000000000000000000000000000000\"},\"last_good\":{"
                                "\"profile_id\":\"production\",\"revision\":1,\"sha256\":\"") +
                        good_hash +
                        "\",\"applied_at\":\"2026-12-21T00:00:00Z\"}}\n");
    EXPECT_TRUE(pallet::load_camera_profile(root.string(), "24173813", "acA1920-40gc", 25.0,
                                            profile));
    EXPECT_EQ(profile.source, pallet::SettingsProfileSource::kLastGood);
    EXPECT_EQ(profile.revision, 1);

    EXPECT_FALSE(pallet::load_camera_profile(root.string(), "99999999", "acA1920-40gc", 25.0,
                                             profile));
    EXPECT_EQ(profile.source, pallet::SettingsProfileSource::kNone);

    write_text_file(active_path,
                    std::string("{\"schema_version\":1,\"active\":{\"profile_id\":\"production\","
                                "\"revision\":1,\"sha256\":\"") +
                        good_hash + "\"},\"last_good\":null}\n");
    const std::string broken_yaml = yaml.substr(0, yaml.find("schema_version: 1")) +
                                    "schema_version: 2" + yaml.substr(yaml.find("\n")) +
                                    "  - key: width\n    selector: none\n    value: 1920\n";
    write_text_file(profile_path, broken_yaml);
    const std::string broken_hash = pallet::sha256_hex(broken_yaml);
    write_text_file(active_path,
                    std::string("{\"schema_version\":1,\"active\":{\"profile_id\":\"production\","
                                "\"revision\":1,\"sha256\":\"") +
                        broken_hash + "\"},\"last_good\":null}\n");
    EXPECT_FALSE(pallet::load_camera_profile(root.string(), "24173813", "acA1920-40gc", 25.0,
                                             profile));
    EXPECT_EQ(profile.source, pallet::SettingsProfileSource::kNone);
    std::filesystem::remove_all(root);
}

TEST(SettingsProfileTest, ApplyProfileUsesFakeNodesAndValidatesLiveOnly) {
    FakeSettingsNodeMap nodes;
    pallet::SettingsProfile profile;
    profile.source = pallet::SettingsProfileSource::kActive;
    profile.count = 2;
    profile.entries[0] = entry_float(pallet::kFieldExposureUs, 36000.0);
    profile.entries[1] = entry_int(pallet::kFieldGainRaw, 240);
    pallet::SettingsApplyOutcome outcome;
    EXPECT_TRUE(pallet::apply_camera_profile(nodes, profile, 25.0, outcome));
    EXPECT_EQ(outcome.state, pallet::kSettingsAckApplied);
    EXPECT_DOUBLE_EQ(nodes.float_value("ExposureTimeAbs"), 36000.0);
    EXPECT_EQ(nodes.int_value("GainRaw"), 240);

    profile.entries[0] = entry_int(pallet::kFieldExposureAuto, 0);
    EXPECT_FALSE(pallet::apply_camera_profile(nodes, profile, 25.0, outcome));
    EXPECT_EQ(outcome.state, pallet::kSettingsAckRejected);
    EXPECT_EQ(outcome.error_code, pallet::kSettingsErrNotAllowedInMode);
}
