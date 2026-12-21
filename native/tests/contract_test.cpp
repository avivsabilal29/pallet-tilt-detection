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
