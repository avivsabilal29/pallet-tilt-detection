#pragma once

#include <cstddef>
#include <cstdint>

namespace pallet {

constexpr std::uint32_t kSettingsMagic = 0x50545353u;  // "PTSS"
constexpr std::uint32_t kSettingsLayoutVersion = 1;
constexpr std::size_t kSettingsHeaderSize = 128;
constexpr std::size_t kSettingsEntrySize = 32;
constexpr std::size_t kSettingsMaxRequestEntries = 16;
constexpr std::size_t kSettingsMaxApplyEntries = 4;
constexpr std::size_t kSettingsMaxSnapshotEntries = 128;
constexpr std::size_t kSettingsRequestOffset = 128;
constexpr std::size_t kSettingsRequestBytes = kSettingsMaxRequestEntries * kSettingsEntrySize;
constexpr std::size_t kSettingsAckOffset = 640;
constexpr std::size_t kSettingsAckBytes = kSettingsMaxRequestEntries * kSettingsEntrySize;
constexpr std::size_t kSettingsSnapshotMetaOffset = 1152;
constexpr std::size_t kSettingsSnapshotMetaSize = 256;
constexpr std::size_t kSettingsSnapshotEntriesOffset = 1408;
constexpr std::size_t kSettingsSnapshotEntriesBytes = kSettingsMaxSnapshotEntries * kSettingsEntrySize;
constexpr std::size_t kSettingsShmSize = 16384;

constexpr std::size_t kSettingsMagicOffset = 0;
constexpr std::size_t kSettingsVersionOffset = 4;
constexpr std::size_t kSettingsGenerationOffset = 8;
constexpr std::size_t kSettingsRequestIdOffset = 16;
constexpr std::size_t kSettingsRequestModeOffset = 24;
constexpr std::size_t kSettingsRequestCountOffset = 28;
constexpr std::size_t kSettingsAckIdOffset = 32;
constexpr std::size_t kSettingsAckStateOffset = 40;
constexpr std::size_t kSettingsAckErrorOffset = 44;
constexpr std::size_t kSettingsAckCountOffset = 48;
constexpr std::size_t kSettingsSnapshotSeqOffset = 56;
constexpr std::size_t kSettingsSnapshotSeqlockOffset = 64;
constexpr std::size_t kSettingsSnapshotCountOffset = 68;

constexpr std::size_t kSettingsDeviceModelMax = 64;
constexpr std::size_t kSettingsDeviceSerialMax = 32;
constexpr std::size_t kSettingsDeviceFirmwareMax = 96;

constexpr std::uint32_t kSettingsModeLive = 0;
constexpr std::uint32_t kSettingsModeTuning = 1;

constexpr std::uint32_t kSettingsAckPending = 0;
constexpr std::uint32_t kSettingsAckApplied = 1;
constexpr std::uint32_t kSettingsAckRejected = 2;
constexpr std::uint32_t kSettingsAckFailed = 3;

constexpr std::uint32_t kSettingsOk = 0;
constexpr std::uint32_t kSettingsErrInvalidRequest = 1;
constexpr std::uint32_t kSettingsErrUnknownField = 2;
constexpr std::uint32_t kSettingsErrUnsupportedField = 3;
constexpr std::uint32_t kSettingsErrReadOnlyField = 4;
constexpr std::uint32_t kSettingsErrOutOfRange = 5;
constexpr std::uint32_t kSettingsErrInvalidEnum = 6;
constexpr std::uint32_t kSettingsErrInvalidSelector = 7;
constexpr std::uint32_t kSettingsErrBatchTooLarge = 8;
constexpr std::uint32_t kSettingsErrNotAllowedInMode = 9;
constexpr std::uint32_t kSettingsErrInvalidValue = 10;
constexpr std::uint32_t kSettingsErrCameraNotReady = 11;
constexpr std::uint32_t kSettingsErrWriteFailed = 12;
constexpr std::uint32_t kSettingsErrReadbackMismatch = 13;
constexpr std::uint32_t kSettingsErrRollbackIncomplete = 14;
constexpr std::uint32_t kSettingsErrGenerationMismatch = 15;
constexpr std::uint32_t kSettingsErrEmptyBatch = 16;
constexpr std::uint32_t kSettingsErrInvalidType = 17;
constexpr std::uint32_t kSettingsErrNotAligned = 18;

enum SettingsValueKind : std::uint8_t {
    kValueFloat = 1,
    kValueInt = 2,
    kValueBool = 3,
    kValueEnum = 4,
    kValueCommand = 5,
};

enum SettingsFieldGroup : std::uint8_t {
    kGroupImageLighting = 0,
    kGroupColor = 1,
    kGroupAcquisition = 2,
    kGroupCameraStatus = 3,
};

enum SettingsFieldLevel : std::uint8_t {
    kLevelDefault = 0,
    kLevelAdvanced = 1,
};

enum SettingsFieldRisk : std::uint8_t {
    kRiskLiveSafe = 0,
    kRiskTuningOnly = 1,
    kRiskStructural = 2,
    kRiskReadOnly = 3,
};

enum SettingsFieldId : std::uint16_t {
    kFieldExposureAuto = 1,
    kFieldExposureUs = 2,
    kFieldGainAuto = 3,
    kFieldGainRaw = 4,
    kFieldAutoFunctionProfile = 5,
    kFieldAutoTargetValue = 6,
    kFieldAutoGainLowerLimit = 7,
    kFieldAutoGainUpperLimit = 8,
    kFieldAutoExposureLowerLimit = 9,
    kFieldAutoExposureUpperLimit = 10,
    kFieldBlackLevelRaw = 11,
    kFieldDigitalShift = 12,
    kFieldGammaEnable = 13,
    kFieldGammaSelector = 14,
    kFieldGammaValue = 15,
    kFieldBalanceWhiteAuto = 16,
    kFieldBalanceRatioAbs = 17,
    kFieldBalanceRatioRaw = 18,
    kFieldLightSourceSelector = 19,
    kFieldColorMatrixFactor = 20,
    kFieldColorAdjustmentEnable = 21,
    kFieldColorAdjustmentHue = 22,
    kFieldColorAdjustmentSaturation = 23,
    kFieldAutoAoiWidth = 24,
    kFieldAutoAoiHeight = 25,
    kFieldAutoAoiOffsetX = 26,
    kFieldAutoAoiOffsetY = 27,
    kFieldBalanceWhiteReset = 28,
    kFieldPixelFormat = 29,
    kFieldWidth = 30,
    kFieldHeight = 31,
    kFieldOffsetX = 32,
    kFieldOffsetY = 33,
    kFieldFrameRateHz = 34,
    kFieldTriggerMode = 35,
    kFieldTriggerSource = 36,
    kFieldTemperatureAbs = 37,
    kFieldLastError = 38,
    kFieldReadoutTimeUs = 39,
    kFieldResultingFramePeriodUs = 40,
    kFieldResultingFrameRateHz = 41,
    kFieldPayloadSize = 42,
    kFieldLineStatusAll = 43,
};

enum SettingsSelectorId : std::uint16_t {
    kSelectorNone = 0,
    kSelectorRed = 1,
    kSelectorGreen = 2,
    kSelectorBlue = 3,
    kSelectorYellow = 4,
    kSelectorCyan = 5,
    kSelectorMagenta = 6,
    kSelectorAoi1 = 7,
    kSelectorAoi2 = 8,
};

constexpr std::uint16_t kSelectorMaskNone = 1u << kSelectorNone;
constexpr std::uint16_t kSelectorMaskRgb =
    static_cast<std::uint16_t>((1u << kSelectorRed) | (1u << kSelectorGreen) | (1u << kSelectorBlue));
constexpr std::uint16_t kSelectorMaskSixColors = static_cast<std::uint16_t>(
    (1u << kSelectorRed) | (1u << kSelectorGreen) | (1u << kSelectorBlue) |
    (1u << kSelectorYellow) | (1u << kSelectorCyan) | (1u << kSelectorMagenta));
constexpr std::uint16_t kSelectorMaskAoi =
    static_cast<std::uint16_t>((1u << kSelectorAoi1) | (1u << kSelectorAoi2));

struct SettingsEntry {
    std::uint16_t field_id;
    std::uint16_t selector_id;
    std::uint32_t flags;
    std::int64_t value_i64;
    double value_f64;
    std::uint32_t error_code;
    std::uint32_t reserved;
};

static_assert(sizeof(SettingsEntry) == kSettingsEntrySize, "SettingsEntry must be 32 bytes");
static_assert(offsetof(SettingsEntry, field_id) == 0, "bad field_id offset");
static_assert(offsetof(SettingsEntry, selector_id) == 2, "bad selector_id offset");
static_assert(offsetof(SettingsEntry, flags) == 4, "bad flags offset");
static_assert(offsetof(SettingsEntry, value_i64) == 8, "bad value_i64 offset");
static_assert(offsetof(SettingsEntry, value_f64) == 16, "bad value_f64 offset");
static_assert(offsetof(SettingsEntry, error_code) == 24, "bad error_code offset");
static_assert(offsetof(SettingsEntry, reserved) == 28, "bad reserved offset");

struct SettingsSnapshotMeta {
    char device_model[kSettingsDeviceModelMax];
    char device_serial[kSettingsDeviceSerialMax];
    char device_firmware[kSettingsDeviceFirmwareMax];
    std::uint64_t captured_at_ns;
    std::uint32_t entry_count;
    std::uint32_t reserved0;
    std::uint8_t reserved[48];
};

static_assert(sizeof(SettingsSnapshotMeta) == kSettingsSnapshotMetaSize, "SettingsSnapshotMeta must be 256 bytes");
static_assert(offsetof(SettingsSnapshotMeta, device_model) == 0, "bad model offset");
static_assert(offsetof(SettingsSnapshotMeta, device_serial) == 64, "bad serial offset");
static_assert(offsetof(SettingsSnapshotMeta, device_firmware) == 96, "bad firmware offset");
static_assert(offsetof(SettingsSnapshotMeta, captured_at_ns) == 192, "bad captured_at_ns offset");
static_assert(offsetof(SettingsSnapshotMeta, entry_count) == 200, "bad entry_count offset");
static_assert(offsetof(SettingsSnapshotMeta, reserved0) == 204, "bad reserved0 offset");
static_assert(offsetof(SettingsSnapshotMeta, reserved) == 208, "bad reserved offset");

static_assert(kSettingsHeaderSize == 128, "header must be 128 bytes");
static_assert(kSettingsRequestOffset == kSettingsHeaderSize, "request offset");
static_assert(kSettingsAckOffset == kSettingsRequestOffset + kSettingsRequestBytes, "ack offset");
static_assert(kSettingsSnapshotMetaOffset == kSettingsAckOffset + kSettingsAckBytes, "snapshot meta offset");
static_assert(kSettingsSnapshotEntriesOffset == kSettingsSnapshotMetaOffset + kSettingsSnapshotMetaSize, "snapshot entries offset");
static_assert(kSettingsSnapshotEntriesOffset + kSettingsSnapshotEntriesBytes <= kSettingsShmSize, "settings shm size");

}  // namespace pallet
