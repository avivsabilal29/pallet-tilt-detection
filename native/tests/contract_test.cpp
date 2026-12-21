#include <gtest/gtest.h>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cstdint>
#include <cstring>
#include <filesystem>
#include <string>
#include <vector>

#include "decision.hpp"
#include "frame_result_v1.hpp"
#include "shm.hpp"

namespace {

std::string temp_path(const std::string& name) {
    return (std::filesystem::temp_directory_path() /
            ("pallet_native_" + name + "_" + std::to_string(::getpid()) + ".shm"))
        .string();
}

std::vector<std::uint8_t> read_file(const std::string& path, std::size_t size) {
    std::vector<std::uint8_t> data(size);
    const int fd = ::open(path.c_str(), O_RDONLY);
    EXPECT_GE(fd, 0);
    if (fd < 0) {
        return data;
    }
    EXPECT_EQ(::read(fd, data.data(), size), static_cast<ssize_t>(size));
    ::close(fd);
    return data;
}

std::uint32_t read_u32(const std::vector<std::uint8_t>& data, std::size_t offset) {
    std::uint32_t value = 0;
    std::memcpy(&value, data.data() + offset, sizeof(value));
    return value;
}

std::uint64_t read_u64(const std::vector<std::uint8_t>& data, std::size_t offset) {
    std::uint64_t value = 0;
    std::memcpy(&value, data.data() + offset, sizeof(value));
    return value;
}

void write_raw(const std::string& path, std::size_t offset, const void* data, std::size_t size) {
    const int fd = ::open(path.c_str(), O_WRONLY);
    ASSERT_GE(fd, 0);
    const ssize_t written = ::pwrite(fd, data, size, static_cast<off_t>(offset));
    ::close(fd);
    EXPECT_EQ(written, static_cast<ssize_t>(size));
}

void write_raw_u32(const std::string& path, std::size_t offset, std::uint32_t value) {
    write_raw(path, offset, &value, sizeof(value));
}

void write_raw_u64(const std::string& path, std::size_t offset, std::uint64_t value) {
    write_raw(path, offset, &value, sizeof(value));
}

}  // namespace

TEST(ContractTest, FrameResultGoldenLayout) {
    EXPECT_EQ(sizeof(pallet::FrameResultV1), 56u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, version), 0u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, seq), 8u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, ts_capture_ns), 16u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, ts_decision_ns), 24u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, tilt_deg), 32u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, offset_x_px), 36u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, offset_y_px), 40u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, verdict), 44u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, reason), 46u);
    EXPECT_EQ(offsetof(pallet::FrameResultV1, latency_ms), 48u);
    EXPECT_EQ(pallet::kResultShmSize, 64u + 2u * 56u);
}

TEST(ContractTest, ResultAndHealthRoundtrip) {
    const std::string path = temp_path("result");
    {
        pallet::ResultWriter writer(path);
        pallet::FrameResultV1 result{};
        result.version = pallet::kFrameResultVersion;
        result.seq = 7;
        result.ts_capture_ns = 1000;
        result.ts_decision_ns = 2000;
        result.tilt_deg = 0.25f;
        result.offset_x_px = 5.0f;
        result.offset_y_px = -2.5f;
        result.verdict = 1;
        result.reason = pallet::kReasonTilt;
        result.latency_ms = 3.3f;
        writer.write_result(result);
        writer.write_health(pallet::kResultStateDegraded, 2, 1, 4, 2, 5);
    }

    const auto bytes = read_file(path, pallet::kResultShmSize);
    EXPECT_EQ(read_u32(bytes, pallet::kResultMagicOffset), pallet::kResultMagic);
    EXPECT_EQ(read_u32(bytes, pallet::kResultVersionOffset), pallet::kFrameResultVersion);
    const std::uint32_t active = read_u32(bytes, pallet::kResultActiveSlotOffset);
    EXPECT_LE(active, 1u);
    const std::size_t slot = pallet::kResultHeaderSize + active * pallet::kResultSlotSize;
    pallet::FrameResultV1 read{};
    std::memcpy(&read, bytes.data() + slot, sizeof(read));
    EXPECT_EQ(read.version, pallet::kFrameResultVersion);
    EXPECT_EQ(read.seq, 7u);
    EXPECT_FLOAT_EQ(read.tilt_deg, 0.25f);
    EXPECT_FLOAT_EQ(read.offset_x_px, 5.0f);
    EXPECT_FLOAT_EQ(read.offset_y_px, -2.5f);
    EXPECT_EQ(read.verdict, 1u);
    EXPECT_EQ(read.reason, pallet::kReasonTilt);
    EXPECT_FLOAT_EQ(read.latency_ms, 3.3f);
    EXPECT_EQ(read_u32(bytes, pallet::kResultStateOffset), pallet::kResultStateDegraded);
    EXPECT_EQ(read_u64(bytes, pallet::kResultMissedOffset), 2u);
    EXPECT_EQ(read_u64(bytes, pallet::kResultDeadlineMissesOffset), 1u);
    EXPECT_EQ(read_u64(bytes, pallet::kResultWriterDroppedOffset), 4u);
    EXPECT_EQ(read_u32(bytes, pallet::kResultRingDepthOffset), 2u);
    EXPECT_EQ(read_u32(bytes, pallet::kResultWriterQueueOffset), 5u);
    std::filesystem::remove(path);
}

TEST(ContractTest, CaptureControlAckRoundtrip) {
    const std::string path = temp_path("capture");
    const std::string filename = "capture_20261221_120000_123Z.png";
    {
        pallet::CaptureControl control(path);
        EXPECT_EQ(control.request_id(), 0u);
        control.write_ack(42, true, filename);
        EXPECT_EQ(control.request_id(), 0u);
        control.write_ack(43, false, "");
    }
    const auto bytes = read_file(path, pallet::kCaptureShmSize);
    EXPECT_EQ(read_u32(bytes, 0), pallet::kCaptureMagic);
    EXPECT_EQ(read_u32(bytes, 4), pallet::kCaptureLayoutVersion);
    EXPECT_EQ(read_u64(bytes, pallet::kCaptureRequestIdOffset), 0u);
    EXPECT_EQ(read_u64(bytes, pallet::kCaptureAckIdOffset), 43u);
    EXPECT_EQ(read_u32(bytes, pallet::kCaptureAckStateOffset), pallet::kCaptureAckError);
    EXPECT_EQ(read_u32(bytes, pallet::kCaptureAckPathLengthOffset), 0u);
    EXPECT_EQ(pallet::kCaptureRequestIdOffset, 8u);
    EXPECT_EQ(pallet::kCaptureAckIdOffset, 16u);
    EXPECT_EQ(pallet::kCaptureAckStateOffset, 24u);
    EXPECT_EQ(pallet::kCaptureAckPathLengthOffset, 28u);
    EXPECT_EQ(pallet::kCapturePathOffset, 32u);
    std::filesystem::remove(path);
}

TEST(ContractTest, PreviewSlotDropOldestAndHeartbeat) {
    const std::string path = temp_path("preview");
    {
        pallet::PreviewWriter writer(path);
        const std::vector<std::uint8_t> first = {0xff, 0xd8, 'a', 0xff, 0xd9};
        writer.write(1, 100, first.data(), first.size());
        const std::vector<std::uint8_t> latest = {0xff, 0xd8, 'z', 0xff, 0xd9};
        writer.write(5, 500, latest.data(), latest.size());
    }
    const auto bytes = read_file(path, pallet::kPreviewShmSize);
    EXPECT_EQ(read_u32(bytes, pallet::kPreviewMagicOffset), pallet::kPreviewMagic);
    EXPECT_EQ(read_u32(bytes, pallet::kPreviewVersionOffset), pallet::kPreviewLayoutVersion);
    EXPECT_EQ(read_u64(bytes, pallet::kPreviewSeqOffset), 5u);
    EXPECT_EQ(read_u64(bytes, pallet::kPreviewTsNsOffset), 500u);
    const std::uint32_t length = read_u32(bytes, pallet::kPreviewLengthOffset);
    EXPECT_EQ(length, 5u);
    EXPECT_EQ(bytes[pallet::kPreviewHeaderSize], 0xff);
    EXPECT_GE(read_u64(bytes, pallet::kPreviewHeartbeatNsOffset), 1u);
    std::filesystem::remove(path);
}

TEST(ContractTest, SettingsGoldenLayout) {
    EXPECT_EQ(pallet::kSettingsMagic, 0x50545353u);
    EXPECT_EQ(pallet::kSettingsLayoutVersion, 1u);
    EXPECT_EQ(pallet::kSettingsShmSize, 16384u);
    EXPECT_EQ(pallet::kSettingsHeaderSize, 128u);
    EXPECT_EQ(pallet::kSettingsEntrySize, 32u);
    EXPECT_EQ(pallet::kSettingsMaxRequestEntries, 16u);
    EXPECT_EQ(pallet::kSettingsMaxApplyEntries, 4u);
    EXPECT_EQ(pallet::kSettingsMaxSnapshotEntries, 128u);
    EXPECT_EQ(pallet::kSettingsRequestOffset, 128u);
    EXPECT_EQ(pallet::kSettingsAckOffset, 640u);
    EXPECT_EQ(pallet::kSettingsSnapshotMetaOffset, 1152u);
    EXPECT_EQ(pallet::kSettingsSnapshotEntriesOffset, 1408u);
    EXPECT_EQ(pallet::kSettingsMagicOffset, 0u);
    EXPECT_EQ(pallet::kSettingsVersionOffset, 4u);
    EXPECT_EQ(pallet::kSettingsGenerationOffset, 8u);
    EXPECT_EQ(pallet::kSettingsRequestIdOffset, 16u);
    EXPECT_EQ(pallet::kSettingsRequestModeOffset, 24u);
    EXPECT_EQ(pallet::kSettingsRequestCountOffset, 28u);
    EXPECT_EQ(pallet::kSettingsAckIdOffset, 32u);
    EXPECT_EQ(pallet::kSettingsAckStateOffset, 40u);
    EXPECT_EQ(pallet::kSettingsAckErrorOffset, 44u);
    EXPECT_EQ(pallet::kSettingsAckCountOffset, 48u);
    EXPECT_EQ(pallet::kSettingsSnapshotSeqOffset, 56u);
    EXPECT_EQ(pallet::kSettingsSnapshotSeqlockOffset, 64u);
    EXPECT_EQ(pallet::kSettingsSnapshotCountOffset, 68u);

    EXPECT_EQ(sizeof(pallet::SettingsEntry), 32u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, field_id), 0u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, selector_id), 2u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, flags), 4u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, value_i64), 8u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, value_f64), 16u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, error_code), 24u);
    EXPECT_EQ(offsetof(pallet::SettingsEntry, reserved), 28u);

    EXPECT_EQ(sizeof(pallet::SettingsSnapshotMeta), 256u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, device_model), 0u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, device_serial), 64u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, device_firmware), 96u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, captured_at_ns), 192u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, entry_count), 200u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, reserved0), 204u);
    EXPECT_EQ(offsetof(pallet::SettingsSnapshotMeta, reserved), 208u);
}

TEST(ContractTest, SettingsRequestAckAndSnapshotRoundtrip) {
    const std::string path = temp_path("settings");
    std::filesystem::remove(path);
    pallet::SettingsEntry entries[2]{};
    entries[0].field_id = pallet::kFieldExposureUs;
    entries[0].selector_id = pallet::kSelectorNone;
    entries[0].value_f64 = 36000.0;
    entries[1].field_id = pallet::kFieldGainRaw;
    entries[1].value_i64 = 239;

    {
        pallet::SettingsControl control(path);
        control.initialize(123);
        EXPECT_EQ(control.generation(), 123u);
        EXPECT_EQ(control.request_id(), 0u);
        EXPECT_EQ(control.ack_id(), 0u);

        control.write_request(42, 123, pallet::kSettingsModeLive, entries, 2);
        EXPECT_EQ(control.request_id(), 42u);
        EXPECT_EQ(control.ack_id(), 0u);

        pallet::SettingsEntry read_entries[16]{};
        std::uint64_t request_id = 0;
        std::uint64_t generation = 0;
        std::uint32_t mode = 99;
        std::uint32_t count = 99;
        EXPECT_TRUE(control.read_request(request_id, generation, mode, read_entries, 16, count));
        EXPECT_EQ(request_id, 42u);
        EXPECT_EQ(generation, 123u);
        EXPECT_EQ(mode, pallet::kSettingsModeLive);
        EXPECT_EQ(count, 2u);
        EXPECT_EQ(read_entries[0].field_id, pallet::kFieldExposureUs);
        EXPECT_DOUBLE_EQ(read_entries[0].value_f64, 36000.0);
        EXPECT_EQ(read_entries[1].field_id, pallet::kFieldGainRaw);
        EXPECT_EQ(read_entries[1].value_i64, 239);

        std::uint32_t state = 0;
        std::uint32_t error_code = 0;
        EXPECT_FALSE(control.read_ack(42, 123, state, error_code, read_entries, 16, count));

        pallet::SettingsEntry ack_entries[2]{};
        ack_entries[0] = entries[0];
        ack_entries[0].error_code = 0;
        ack_entries[1] = entries[1];
        control.write_ack(42, 123, pallet::kSettingsAckApplied, 0, ack_entries, 2);
        EXPECT_EQ(control.ack_id(), 42u);
        EXPECT_TRUE(control.read_ack(42, 123, state, error_code, read_entries, 16, count));
        EXPECT_EQ(state, pallet::kSettingsAckApplied);
        EXPECT_EQ(error_code, 0u);
        EXPECT_EQ(count, 2u);
        EXPECT_DOUBLE_EQ(read_entries[0].value_f64, 36000.0);
        EXPECT_FALSE(control.read_ack(43, 123, state, error_code, read_entries, 16, count));
        EXPECT_FALSE(control.read_ack(42, 124, state, error_code, read_entries, 16, count));

        pallet::SettingsSnapshotMeta meta{};
        std::strncpy(meta.device_model, "acA1920-40gc", sizeof(meta.device_model) - 1);
        std::strncpy(meta.device_serial, "24173813", sizeof(meta.device_serial) - 1);
        std::strncpy(meta.device_firmware, "107761-06;U;acA1920_40g;V1.5-4;1", sizeof(meta.device_firmware) - 1);
        meta.captured_at_ns = 777;
        EXPECT_EQ(control.write_snapshot(123, meta, entries, 2), 1u);
        EXPECT_EQ(control.snapshot_seq(), 1u);
    }

    const std::string other_path = temp_path("settings_read");
    std::filesystem::remove(other_path);
    std::filesystem::copy_file(path, other_path);
    {
        pallet::SettingsControl reader(other_path);
        std::uint64_t generation = 0;
        std::uint64_t seq = 0;
        pallet::SettingsSnapshotMeta meta{};
        pallet::SettingsEntry snapshot_entries[128]{};
        std::uint32_t count = 0;
        EXPECT_TRUE(reader.read_snapshot(generation, seq, meta, snapshot_entries, 128, count));
        EXPECT_EQ(generation, 123u);
        EXPECT_EQ(seq, 1u);
        EXPECT_EQ(count, 2u);
        EXPECT_STREQ(meta.device_model, "acA1920-40gc");
        EXPECT_STREQ(meta.device_serial, "24173813");
        EXPECT_STREQ(meta.device_firmware, "107761-06;U;acA1920_40g;V1.5-4;1");
        EXPECT_EQ(meta.captured_at_ns, 777u);
        EXPECT_EQ(meta.entry_count, 2u);
        EXPECT_EQ(snapshot_entries[0].field_id, pallet::kFieldExposureUs);
    }
    std::filesystem::remove(path);
    std::filesystem::remove(other_path);
}

TEST(ContractTest, SettingsTornPublishAndSnapshotSeqlockRejected) {
    const std::string path = temp_path("settings_torn");
    std::filesystem::remove(path);
    pallet::SettingsEntry entry{};
    entry.field_id = pallet::kFieldGainRaw;
    entry.selector_id = pallet::kSelectorNone;
    entry.value_i64 = 240;

    {
        pallet::SettingsControl control(path);
        control.initialize(7);

        // Payload request sudah ditulis tetapi request_id belum dipublikasikan.
        write_raw(path, pallet::kSettingsRequestOffset, &entry, sizeof(entry));
        write_raw_u64(path, pallet::kSettingsGenerationOffset, 7);
        write_raw_u32(path, pallet::kSettingsRequestModeOffset, pallet::kSettingsModeLive);
        write_raw_u32(path, pallet::kSettingsRequestCountOffset, 1);
        std::uint64_t request_id = 0;
        std::uint64_t generation = 0;
        std::uint32_t mode = 0;
        std::uint32_t count = 0;
        pallet::SettingsEntry read_entries[16]{};
        EXPECT_FALSE(control.read_request(request_id, generation, mode, read_entries, 16, count));
        write_raw_u64(path, pallet::kSettingsRequestIdOffset, 77);
        EXPECT_TRUE(control.read_request(request_id, generation, mode, read_entries, 16, count));
        EXPECT_EQ(request_id, 77u);
        EXPECT_EQ(count, 1u);
        EXPECT_EQ(read_entries[0].value_i64, 240);

        // Payload ack dan state sudah ditulis tetapi ack_id belum dipublikasikan.
        write_raw(path, pallet::kSettingsAckOffset, &entry, sizeof(entry));
        write_raw_u64(path, pallet::kSettingsGenerationOffset, 7);
        write_raw_u32(path, pallet::kSettingsAckStateOffset, pallet::kSettingsAckApplied);
        write_raw_u32(path, pallet::kSettingsAckErrorOffset, 0);
        write_raw_u32(path, pallet::kSettingsAckCountOffset, 1);
        std::uint32_t state = 0;
        std::uint32_t error_code = 0;
        EXPECT_FALSE(control.read_ack(77, 7, state, error_code, read_entries, 16, count));
        write_raw_u64(path, pallet::kSettingsAckIdOffset, 77);
        EXPECT_TRUE(control.read_ack(77, 7, state, error_code, read_entries, 16, count));
        EXPECT_EQ(state, pallet::kSettingsAckApplied);
        EXPECT_EQ(count, 1u);

        // Snapshot dengan seqlock ganjil berarti sedang ditulis.
        pallet::SettingsSnapshotMeta meta{};
        std::strncpy(meta.device_model, "acA1920-40gc", sizeof(meta.device_model) - 1);
        control.write_snapshot(7, meta, &entry, 1);
        std::uint64_t generation_out = 0;
        std::uint64_t seq = 0;
        std::uint32_t snapshot_count = 0;
        pallet::SettingsEntry snapshot_entries[128]{};
        write_raw_u32(path, pallet::kSettingsSnapshotSeqlockOffset, 1);
        EXPECT_FALSE(control.read_snapshot(generation_out, seq, meta, snapshot_entries, 128, snapshot_count));
        write_raw_u32(path, pallet::kSettingsSnapshotSeqlockOffset, 2);
        EXPECT_TRUE(control.read_snapshot(generation_out, seq, meta, snapshot_entries, 128, snapshot_count));
    }
    std::filesystem::remove(path);
}
