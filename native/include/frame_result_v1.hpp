#pragma once

#include <cstddef>
#include <cstdint>

namespace pallet {

constexpr std::uint16_t kFrameResultVersion = 1;
constexpr std::uint32_t kResultMagic = 0x50544C54u;  // "PTLT"
constexpr std::size_t kResultHeaderSize = 64;
constexpr std::size_t kResultSlotSize = 56;
constexpr std::size_t kResultShmSize = kResultHeaderSize + 2 * kResultSlotSize;

constexpr std::size_t kResultMagicOffset = 0;
constexpr std::size_t kResultVersionOffset = 4;
constexpr std::size_t kResultActiveSlotOffset = 8;
constexpr std::size_t kResultSeqlock0Offset = 12;
constexpr std::size_t kResultSeqlock1Offset = 16;
constexpr std::size_t kResultStateOffset = 20;
constexpr std::size_t kResultMissedOffset = 24;
constexpr std::size_t kResultDeadlineMissesOffset = 32;
constexpr std::size_t kResultWriterDroppedOffset = 40;
constexpr std::size_t kResultRingDepthOffset = 48;
constexpr std::size_t kResultWriterQueueOffset = 52;

constexpr std::uint32_t kResultStateRunning = 0;
constexpr std::uint32_t kResultStateDegraded = 1;

constexpr std::uint32_t kPreviewMagic = 0x50545056u;  // "PTPV"
constexpr std::uint32_t kPreviewLayoutVersion = 1;
constexpr std::size_t kPreviewHeaderSize = 64;
constexpr std::size_t kPreviewJpegMax = 1024 * 1024;
constexpr std::size_t kPreviewShmSize = kPreviewHeaderSize + kPreviewJpegMax;

constexpr std::size_t kPreviewMagicOffset = 0;
constexpr std::size_t kPreviewVersionOffset = 4;
constexpr std::size_t kPreviewSeqOffset = 8;
constexpr std::size_t kPreviewTsNsOffset = 16;
constexpr std::size_t kPreviewLengthOffset = 24;
constexpr std::size_t kPreviewSeqlockOffset = 28;
constexpr std::size_t kPreviewHeartbeatNsOffset = 32;

// Capture control shared memory: request/ack for full-resolution still capture.
constexpr std::uint32_t kCaptureMagic = 0x50544350u;  // "PTCP"
constexpr std::uint32_t kCaptureLayoutVersion = 1;
constexpr std::size_t kCaptureHeaderSize = 32;
constexpr std::size_t kCapturePathMax = 256;
constexpr std::size_t kCaptureShmSize = kCaptureHeaderSize + kCapturePathMax;
constexpr std::size_t kCaptureRequestIdOffset = 8;
constexpr std::size_t kCaptureAckIdOffset = 16;
constexpr std::size_t kCaptureAckStateOffset = 24;
constexpr std::size_t kCaptureAckPathLengthOffset = 28;
constexpr std::size_t kCapturePathOffset = 32;
constexpr std::uint32_t kCaptureAckPending = 0;
constexpr std::uint32_t kCaptureAckSaved = 1;
constexpr std::uint32_t kCaptureAckError = 2;

struct FrameResultV1 {
    std::uint16_t version;
    std::uint64_t seq;
    std::uint64_t ts_capture_ns;
    std::uint64_t ts_decision_ns;
    float tilt_deg;
    float offset_x_px;
    float offset_y_px;
    std::uint8_t verdict;
    std::uint16_t reason;
    float latency_ms;
};

static_assert(sizeof(FrameResultV1) == 56, "FrameResultV1 must be 56 bytes");
static_assert(offsetof(FrameResultV1, version) == 0, "bad version offset");
static_assert(offsetof(FrameResultV1, seq) == 8, "bad seq offset");
static_assert(offsetof(FrameResultV1, ts_capture_ns) == 16, "bad capture offset");
static_assert(offsetof(FrameResultV1, ts_decision_ns) == 24, "bad decision offset");
static_assert(offsetof(FrameResultV1, tilt_deg) == 32, "bad tilt offset");
static_assert(offsetof(FrameResultV1, offset_x_px) == 36, "bad offset x");
static_assert(offsetof(FrameResultV1, offset_y_px) == 40, "bad offset y");
static_assert(offsetof(FrameResultV1, verdict) == 44, "bad verdict offset");
static_assert(offsetof(FrameResultV1, reason) == 46, "bad reason offset");
static_assert(offsetof(FrameResultV1, latency_ms) == 48, "bad latency offset");

}  // namespace pallet
