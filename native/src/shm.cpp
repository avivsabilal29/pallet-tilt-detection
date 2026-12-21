#include "shm.hpp"

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <atomic>
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <stdexcept>
#include <string>

namespace pallet {
namespace {

void store_u32(std::uint8_t* map, std::size_t offset, std::uint32_t value) {
    auto* ptr = reinterpret_cast<std::uint32_t*>(map + offset);
    __atomic_store_n(ptr, value, __ATOMIC_RELEASE);
}

std::uint32_t load_u32(const std::uint8_t* map, std::size_t offset) {
    auto* ptr = reinterpret_cast<const std::uint32_t*>(map + offset);
    return __atomic_load_n(ptr, __ATOMIC_ACQUIRE);
}

void store_u64(std::uint8_t* map, std::size_t offset, std::uint64_t value) {
    auto* ptr = reinterpret_cast<std::uint64_t*>(map + offset);
    __atomic_store_n(ptr, value, __ATOMIC_RELEASE);
}

std::uint64_t load_u64(const std::uint8_t* map, std::size_t offset) {
    auto* ptr = reinterpret_cast<const std::uint64_t*>(map + offset);
    return __atomic_load_n(ptr, __ATOMIC_ACQUIRE);
}

std::uint32_t seqlock_for_slot(int slot) {
    return slot == 0 ? static_cast<std::uint32_t>(kResultSeqlock0Offset)
                     : static_cast<std::uint32_t>(kResultSeqlock1Offset);
}

std::size_t slot_offset(int slot) {
    return kResultHeaderSize + static_cast<std::size_t>(slot) * kResultSlotSize;
}

void ensure_parent_dir(const std::string& path) {
    const std::size_t slash = path.find_last_of('/');
    if (slash != std::string::npos && slash > 0) {
        const std::string dir = path.substr(0, slash);
        ::mkdir(dir.c_str(), 0777);
    }
}

}  // namespace

ResultWriter::ResultWriter(const std::string& path) : path_(path) {
    ensure_parent_dir(path_);
    fd_ = ::open(path_.c_str(), O_CREAT | O_RDWR, 0666);
    if (fd_ < 0) {
        throw std::runtime_error("open result shm gagal: " + path_ + ": " + std::strerror(errno));
    }
    if (::ftruncate(fd_, static_cast<off_t>(kResultShmSize)) != 0) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("ftruncate result shm gagal: " + error);
    }
    void* map = ::mmap(nullptr, kResultShmSize, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, 0);
    if (map == MAP_FAILED) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("mmap result shm gagal: " + error);
    }
    map_ = static_cast<std::uint8_t*>(map);
    reset();
}

ResultWriter::~ResultWriter() {
    if (map_ != nullptr) {
        ::munmap(map_, kResultShmSize);
        map_ = nullptr;
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

void ResultWriter::reset() {
    std::memset(map_, 0, kResultShmSize);
    store_u32(map_, kResultMagicOffset, kResultMagic);
    store_u32(map_, kResultVersionOffset, kFrameResultVersion);
    active_slot_ = 0;
    seqlocks_[0] = 0;
    seqlocks_[1] = 0;
}

void ResultWriter::write_result(const FrameResultV1& result) {
    const int slot = 1 - static_cast<int>(active_slot_);
    std::uint32_t odd = (seqlocks_[slot] + 1u) & 0xFFFFFFFFu;
    if (odd % 2u == 0u) {
        odd = (odd + 1u) & 0xFFFFFFFFu;
    }
    const std::uint32_t lock_offset = seqlock_for_slot(slot);
    store_u32(map_, lock_offset, odd);
    std::memcpy(map_ + slot_offset(slot), &result, sizeof(result));
    const std::uint32_t even = (odd + 1u) & 0xFFFFFFFFu;
    store_u32(map_, lock_offset, even);
    seqlocks_[slot] = even;
    active_slot_ = static_cast<std::uint32_t>(slot);
    store_u32(map_, kResultActiveSlotOffset, active_slot_);
}

void ResultWriter::write_health(std::uint32_t state, std::uint64_t missed,
                                std::uint64_t deadline_misses, std::uint64_t writer_dropped,
                                std::uint32_t ring_depth, std::uint32_t writer_queue) {
    std::lock_guard<std::mutex> guard(health_mutex_);
    store_u32(map_, kResultStateOffset, state);
    store_u64(map_, kResultMissedOffset, missed);
    store_u64(map_, kResultDeadlineMissesOffset, deadline_misses);
    store_u64(map_, kResultWriterDroppedOffset, writer_dropped);
    store_u32(map_, kResultRingDepthOffset, ring_depth);
    store_u32(map_, kResultWriterQueueOffset, writer_queue);
}

PreviewWriter::PreviewWriter(const std::string& path) : path_(path) {
    ensure_parent_dir(path_);
    fd_ = ::open(path_.c_str(), O_CREAT | O_RDWR, 0666);
    if (fd_ < 0) {
        throw std::runtime_error("open preview shm gagal: " + path_ + ": " + std::strerror(errno));
    }
    if (::ftruncate(fd_, static_cast<off_t>(kPreviewShmSize)) != 0) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("ftruncate preview shm gagal: " + error);
    }
    void* map = ::mmap(nullptr, kPreviewShmSize, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, 0);
    if (map == MAP_FAILED) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("mmap preview shm gagal: " + error);
    }
    map_ = static_cast<std::uint8_t*>(map);
    std::memset(map_, 0, kPreviewShmSize);
    store_u32(map_, kPreviewMagicOffset, kPreviewMagic);
    store_u32(map_, kPreviewVersionOffset, kPreviewLayoutVersion);
    touch_heartbeat();
}

PreviewWriter::~PreviewWriter() {
    if (map_ != nullptr) {
        ::munmap(map_, kPreviewShmSize);
        map_ = nullptr;
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

void PreviewWriter::touch_heartbeat() {
    std::lock_guard<std::mutex> guard(write_mutex_);
    store_u64(map_, kPreviewHeartbeatNsOffset,
              static_cast<std::uint64_t>(std::chrono::steady_clock::now().time_since_epoch().count()));
}

void PreviewWriter::write(std::uint64_t seq, std::uint64_t ts_ns, const std::uint8_t* data,
                          std::size_t length) {
    if (data == nullptr || length == 0 || length > kPreviewJpegMax) {
        throw std::invalid_argument("payload preview tidak valid");
    }
    std::lock_guard<std::mutex> guard(write_mutex_);
    std::uint32_t odd = (seqlock_ + 1u) & 0xFFFFFFFFu;
    if (odd % 2u == 0u) {
        odd = (odd + 1u) & 0xFFFFFFFFu;
    }
    store_u32(map_, kPreviewSeqlockOffset, odd);
    store_u64(map_, kPreviewSeqOffset, seq);
    store_u64(map_, kPreviewTsNsOffset, ts_ns);
    std::memcpy(map_ + kPreviewHeaderSize, data, length);
    store_u32(map_, kPreviewLengthOffset, static_cast<std::uint32_t>(length));
    store_u64(map_, kPreviewHeartbeatNsOffset,
              static_cast<std::uint64_t>(std::chrono::steady_clock::now().time_since_epoch().count()));
    const std::uint32_t even = (odd + 1u) & 0xFFFFFFFFu;
    store_u32(map_, kPreviewSeqlockOffset, even);
    seqlock_ = even;
}

CaptureControl::CaptureControl(const std::string& path) : path_(path) {
    ensure_parent_dir(path_);
    fd_ = ::open(path_.c_str(), O_CREAT | O_RDWR, 0666);
    if (fd_ < 0) {
        throw std::runtime_error("open capture shm gagal: " + path_ + ": " + std::strerror(errno));
    }
    if (::ftruncate(fd_, static_cast<off_t>(kCaptureShmSize)) != 0) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("ftruncate capture shm gagal: " + error);
    }
    void* map = ::mmap(nullptr, kCaptureShmSize, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, 0);
    if (map == MAP_FAILED) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("mmap capture shm gagal: " + error);
    }
    map_ = static_cast<std::uint8_t*>(map);
    std::memset(map_, 0, kCaptureShmSize);
    store_u32(map_, 0, kCaptureMagic);
    store_u32(map_, 4, kCaptureLayoutVersion);
    store_u32(map_, kCaptureAckStateOffset, kCaptureAckPending);
}

CaptureControl::~CaptureControl() {
    if (map_ != nullptr) {
        ::munmap(map_, kCaptureShmSize);
        map_ = nullptr;
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

std::uint64_t CaptureControl::request_id() const {
    if (map_ == nullptr) {
        return 0;
    }
    return load_u64(map_, kCaptureRequestIdOffset);
}

void CaptureControl::write_ack(std::uint64_t request_id, bool ok, const std::string& filename) {
    if (map_ == nullptr) {
        return;
    }
    std::memset(map_ + kCapturePathOffset, 0, kCapturePathMax);
    if (ok) {
        const std::size_t length = std::min(filename.size(), kCapturePathMax - 1);
        std::memcpy(map_ + kCapturePathOffset, filename.data(), length);
        store_u32(map_, kCaptureAckPathLengthOffset, static_cast<std::uint32_t>(length));
        store_u32(map_, kCaptureAckStateOffset, kCaptureAckSaved);
    } else {
        store_u32(map_, kCaptureAckPathLengthOffset, 0);
        store_u32(map_, kCaptureAckStateOffset, kCaptureAckError);
    }
    store_u64(map_, kCaptureAckIdOffset, request_id);
}

}  // namespace pallet
