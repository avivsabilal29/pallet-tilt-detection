#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

#include "camera_settings_v1.hpp"

namespace pallet {

class SettingsControl;

struct SettingsFieldSpec {
    std::uint16_t field_id;
    const char* key;
    const char* node_name;
    const char* selector_node;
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

struct SettingsDeviceInfo {
    char model[kSettingsDeviceModelMax]{};
    char serial[kSettingsDeviceSerialMax]{};
    char firmware[kSettingsDeviceFirmwareMax]{};
};

struct SettingsValidationResult {
    bool ok = true;
    std::uint32_t error_code = kSettingsOk;
    std::uint16_t field_id = 0;
    std::uint16_t selector_id = 0;
    std::uint32_t entry_index = 0;
};

class SettingsNodeBackend {
  public:
    virtual ~SettingsNodeBackend() = default;

    virtual bool contains(const char* node) const = 0;
    virtual bool is_writable(const char* node) const = 0;
    virtual bool read_double(const char* node, double& value) const = 0;
    virtual bool read_int(const char* node, std::int64_t& value) const = 0;
    virtual bool read_bool(const char* node, bool& value) const = 0;
    virtual bool read_enum(const char* node, char* value, std::size_t capacity) const = 0;
    virtual bool enum_allowed(const char* node, const char* symbol) const = 0;
    virtual bool get_bounds(const char* node, double& min_value, double& max_value,
                            double& increment) const = 0;
    virtual bool write_double(const char* node, double value) = 0;
    virtual bool write_int(const char* node, std::int64_t value) = 0;
    virtual bool write_bool(const char* node, bool value) = 0;
    virtual bool write_enum(const char* node, const char* symbol) = 0;
    virtual bool execute_command(const char* node) = 0;
};

struct SettingsApplyOutcome {
    std::uint32_t state = kSettingsAckPending;
    std::uint32_t error_code = kSettingsOk;
    std::uint16_t field_id = 0;
    std::uint16_t selector_id = 0;
    std::uint32_t entry_count = 0;
    SettingsEntry entries[kSettingsMaxSnapshotEntries]{};
};

enum class SettingsRequestResult {
    kNone,
    kRejected,
    kFailed,
    kApplied,
};

struct SettingsSnapshotCache {
    SettingsSnapshotMeta meta{};
    SettingsEntry entries[kSettingsMaxSnapshotEntries]{};
    std::uint32_t count = 0;
};

enum class SettingsProfileSource {
    kNone,
    kActive,
    kLastGood,
};

struct SettingsProfile {
    SettingsProfileSource source = SettingsProfileSource::kNone;
    char profile_id[kSettingsDeviceModelMax]{};
    int revision = 0;
    char sha256[65]{};
    std::uint32_t count = 0;
    SettingsEntry entries[kSettingsMaxSnapshotEntries]{};
    char note[160]{};
};

const SettingsFieldSpec* find_settings_field(std::uint16_t field_id);
const SettingsFieldSpec* find_settings_field_by_key(const char* key);
bool settings_mode_valid(std::uint32_t mode);
SettingsValidationResult validate_settings_entry(const SettingsEntry& entry, std::uint32_t mode);
SettingsValidationResult validate_settings_batch(const SettingsEntry* entries, std::size_t count,
                                                 std::uint32_t mode, double fps_cap = 25.0);

SettingsApplyOutcome apply_settings_entries(SettingsNodeBackend& nodes, const SettingsEntry* entries,
                                             std::uint32_t count, std::uint32_t mode,
                                             double fps_cap, bool enforce_apply_limit);

SettingsRequestResult handle_settings_request(SettingsControl& control,
                                              SettingsNodeBackend& nodes,
                                              std::uint64_t generation, double fps_cap,
                                              std::uint64_t& last_request_id,
                                              SettingsSnapshotCache& snapshot_cache);

bool reject_pending_settings_request(SettingsControl& control, std::uint64_t generation,
                                     std::uint64_t& last_request_id);

bool rebuild_settings_snapshot(SettingsControl& control, SettingsNodeBackend& nodes,
                               const SettingsDeviceInfo& device, std::uint64_t generation,
                               std::uint64_t captured_at_ns, SettingsSnapshotCache& cache);

bool refresh_settings_frame_stats(SettingsControl& control, SettingsNodeBackend& nodes,
                                  std::uint64_t generation, std::uint64_t captured_at_ns,
                                  SettingsSnapshotCache& cache);

bool load_camera_profile(const std::string& profile_dir, const char* camera_serial,
                         const char* camera_model, double fps_cap, SettingsProfile& out);

bool apply_camera_profile(SettingsNodeBackend& nodes, const SettingsProfile& profile,
                          double fps_cap, SettingsApplyOutcome& outcome);

std::string sha256_hex(const std::string& data);

}  // namespace pallet
