#pragma once

#include <cstddef>
#include <cstdint>

#include "camera_settings_v1.hpp"

namespace pallet {

struct SettingsFieldSpec {
    std::uint16_t field_id;
    const char* key;
    SettingsValueKind kind;
    SettingsFieldGroup group;
    SettingsFieldLevel level;
    SettingsFieldRisk risk;
    double min_value;
    double max_value;
    double increment;
    std::uint16_t selector_mask;
    const char* const* enum_values;
    std::uint32_t enum_count;
};

struct SettingsValidationResult {
    bool ok = true;
    std::uint32_t error_code = kSettingsOk;
    std::uint16_t field_id = 0;
    std::uint16_t selector_id = 0;
    std::uint32_t entry_index = 0;
};

const SettingsFieldSpec* find_settings_field(std::uint16_t field_id);
const SettingsFieldSpec* find_settings_field_by_key(const char* key);
bool settings_mode_valid(std::uint32_t mode);
SettingsValidationResult validate_settings_entry(const SettingsEntry& entry, std::uint32_t mode);
SettingsValidationResult validate_settings_batch(const SettingsEntry* entries, std::size_t count,
                                                 std::uint32_t mode, double fps_cap = 25.0);

}  // namespace pallet
