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

SettingsControl::SettingsControl(const std::string& path) : path_(path) {
    ensure_parent_dir(path_);
    fd_ = ::open(path_.c_str(), O_CREAT | O_RDWR, 0666);
    if (fd_ < 0) {
        throw std::runtime_error("open settings shm gagal: " + path_ + ": " + std::strerror(errno));
    }
    if (::ftruncate(fd_, static_cast<off_t>(kSettingsShmSize)) != 0) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("ftruncate settings shm gagal: " + error);
    }
    void* map = ::mmap(nullptr, kSettingsShmSize, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, 0);
    if (map == MAP_FAILED) {
        const std::string error = std::strerror(errno);
        ::close(fd_);
        fd_ = -1;
        throw std::runtime_error("mmap settings shm gagal: " + error);
    }
    map_ = static_cast<std::uint8_t*>(map);
    const std::uint32_t magic = load_u32(map_, kSettingsMagicOffset);
    const std::uint32_t version = load_u32(map_, kSettingsVersionOffset);
    if (magic != kSettingsMagic || version != kSettingsLayoutVersion) {
        std::memset(map_, 0, kSettingsShmSize);
        store_u32(map_, kSettingsMagicOffset, kSettingsMagic);
        store_u32(map_, kSettingsVersionOffset, kSettingsLayoutVersion);
        store_u32(map_, kSettingsAckStateOffset, kSettingsAckPending);
        store_u32(map_, kSettingsSnapshotSeqlockOffset, 0);
    }
}

SettingsControl::~SettingsControl() {
    if (map_ != nullptr) {
        ::munmap(map_, kSettingsShmSize);
        map_ = nullptr;
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

void SettingsControl::initialize(std::uint64_t generation) {
    if (map_ == nullptr) {
        return;
    }
    std::memset(map_, 0, kSettingsShmSize);
    store_u32(map_, kSettingsMagicOffset, kSettingsMagic);
    store_u32(map_, kSettingsVersionOffset, kSettingsLayoutVersion);
    store_u64(map_, kSettingsGenerationOffset, generation);
    store_u32(map_, kSettingsAckStateOffset, kSettingsAckPending);
    store_u32(map_, kSettingsSnapshotSeqlockOffset, 0);
}

std::uint64_t SettingsControl::generation() const {
    return map_ == nullptr ? 0 : load_u64(map_, kSettingsGenerationOffset);
}

std::uint64_t SettingsControl::request_id() const {
    return map_ == nullptr ? 0 : load_u64(map_, kSettingsRequestIdOffset);
}

std::uint64_t SettingsControl::ack_id() const {
    return map_ == nullptr ? 0 : load_u64(map_, kSettingsAckIdOffset);
}

std::uint64_t SettingsControl::snapshot_seq() const {
    return map_ == nullptr ? 0 : load_u64(map_, kSettingsSnapshotSeqOffset);
}

void SettingsControl::write_request(std::uint64_t request_id, std::uint64_t generation,
                                    std::uint32_t mode, const SettingsEntry* entries,
                                    std::uint32_t count) {
    if (map_ == nullptr) {
        return;
    }
    if (count > kSettingsMaxRequestEntries || (count > 0 && entries == nullptr)) {
        throw std::invalid_argument("request settings tidak valid");
    }
    store_u64(map_, kSettingsAckIdOffset, 0);
    store_u32(map_, kSettingsAckStateOffset, kSettingsAckPending);
    store_u32(map_, kSettingsAckErrorOffset, 0);
    store_u32(map_, kSettingsAckCountOffset, 0);
    std::memset(map_ + kSettingsAckOffset, 0, kSettingsAckBytes);
    std::memset(map_ + kSettingsRequestOffset, 0, kSettingsRequestBytes);
    if (count > 0) {
        std::memcpy(map_ + kSettingsRequestOffset, entries, count * sizeof(SettingsEntry));
    }
    store_u64(map_, kSettingsGenerationOffset, generation);
    store_u32(map_, kSettingsRequestModeOffset, mode);
    store_u32(map_, kSettingsRequestCountOffset, count);
    store_u64(map_, kSettingsRequestIdOffset, request_id);
}

bool SettingsControl::read_request(std::uint64_t& request_id, std::uint64_t& generation_out,
                                   std::uint32_t& mode, SettingsEntry* entries,
                                   std::uint32_t capacity, std::uint32_t& count) const {
    count = 0;
    if (map_ == nullptr || load_u32(map_, kSettingsMagicOffset) != kSettingsMagic ||
        load_u32(map_, kSettingsVersionOffset) != kSettingsLayoutVersion) {
        return false;
    }
    const std::uint64_t id = load_u64(map_, kSettingsRequestIdOffset);
    if (id == 0) {
        return false;
    }
    const std::uint64_t gen = load_u64(map_, kSettingsGenerationOffset);
    const std::uint32_t stored_mode = load_u32(map_, kSettingsRequestModeOffset);
    const std::uint32_t stored_count = load_u32(map_, kSettingsRequestCountOffset);
    if (stored_count > kSettingsMaxRequestEntries || stored_count > capacity ||
        (stored_count > 0 && entries == nullptr)) {
        return false;
    }
    if (stored_count > 0) {
        std::memcpy(entries, map_ + kSettingsRequestOffset, stored_count * sizeof(SettingsEntry));
    }
    const std::uint64_t id2 = load_u64(map_, kSettingsRequestIdOffset);
    const std::uint64_t gen2 = load_u64(map_, kSettingsGenerationOffset);
    if (id2 != id || gen2 != gen) {
        return false;
    }
    request_id = id;
    generation_out = gen;
    mode = stored_mode;
    count = stored_count;
    return true;
}

void SettingsControl::write_ack(std::uint64_t ack_id, std::uint64_t generation, std::uint32_t state,
                                std::uint32_t error_code, const SettingsEntry* entries,
                                std::uint32_t count) {
    if (map_ == nullptr) {
        return;
    }
    if (count > kSettingsMaxRequestEntries || (count > 0 && entries == nullptr)) {
        throw std::invalid_argument("ack settings tidak valid");
    }
    std::memset(map_ + kSettingsAckOffset, 0, kSettingsAckBytes);
    if (count > 0) {
        std::memcpy(map_ + kSettingsAckOffset, entries, count * sizeof(SettingsEntry));
    }
    store_u64(map_, kSettingsGenerationOffset, generation);
    store_u32(map_, kSettingsAckStateOffset, state);
    store_u32(map_, kSettingsAckErrorOffset, error_code);
    store_u32(map_, kSettingsAckCountOffset, count);
    store_u64(map_, kSettingsAckIdOffset, ack_id);
}

bool SettingsControl::read_ack(std::uint64_t request_id, std::uint64_t generation,
                               std::uint32_t& state, std::uint32_t& error_code,
                               SettingsEntry* entries, std::uint32_t capacity,
                               std::uint32_t& count) const {
    count = 0;
    if (map_ == nullptr || load_u32(map_, kSettingsMagicOffset) != kSettingsMagic ||
        load_u32(map_, kSettingsVersionOffset) != kSettingsLayoutVersion) {
        return false;
    }
    const std::uint64_t id = load_u64(map_, kSettingsAckIdOffset);
    if (id == 0 || id != request_id) {
        return false;
    }
    const std::uint64_t gen = load_u64(map_, kSettingsGenerationOffset);
    if (gen != generation) {
        return false;
    }
    const std::uint32_t stored_state = load_u32(map_, kSettingsAckStateOffset);
    if (stored_state == kSettingsAckPending) {
        return false;
    }
    const std::uint32_t stored_error = load_u32(map_, kSettingsAckErrorOffset);
    const std::uint32_t stored_count = load_u32(map_, kSettingsAckCountOffset);
    if (stored_count > kSettingsMaxRequestEntries || stored_count > capacity ||
        (stored_count > 0 && entries == nullptr)) {
        return false;
    }
    if (stored_count > 0) {
        std::memcpy(entries, map_ + kSettingsAckOffset, stored_count * sizeof(SettingsEntry));
    }
    const std::uint64_t id2 = load_u64(map_, kSettingsAckIdOffset);
    const std::uint64_t gen2 = load_u64(map_, kSettingsGenerationOffset);
    if (id2 != id || gen2 != gen) {
        return false;
    }
    state = stored_state;
    error_code = stored_error;
    count = stored_count;
    return true;
}

std::uint64_t SettingsControl::write_snapshot(std::uint64_t generation,
                                              const SettingsSnapshotMeta& meta,
                                              const SettingsEntry* entries,
                                              std::uint32_t count) {
    if (map_ == nullptr) {
        return 0;
    }
    if (count > kSettingsMaxSnapshotEntries || (count > 0 && entries == nullptr)) {
        throw std::invalid_argument("snapshot settings tidak valid");
    }
    const std::uint64_t seq = snapshot_seq() + 1;
    const std::uint32_t lock = load_u32(map_, kSettingsSnapshotSeqlockOffset);
    std::uint32_t odd = (lock + 1u) & 0xFFFFFFFFu;
    if (odd % 2u == 0u) {
        odd = (odd + 1u) & 0xFFFFFFFFu;
    }
    store_u32(map_, kSettingsSnapshotSeqlockOffset, odd);
    std::memset(map_ + kSettingsSnapshotMetaOffset, 0, kSettingsSnapshotMetaSize);
    SettingsSnapshotMeta stored_meta = meta;
    stored_meta.entry_count = count;
    stored_meta.reserved0 = 0;
    std::memcpy(map_ + kSettingsSnapshotMetaOffset, &stored_meta, sizeof(SettingsSnapshotMeta));
    std::memset(map_ + kSettingsSnapshotEntriesOffset, 0, kSettingsSnapshotEntriesBytes);
    if (count > 0) {
        std::memcpy(map_ + kSettingsSnapshotEntriesOffset, entries, count * sizeof(SettingsEntry));
    }
    store_u64(map_, kSettingsSnapshotSeqOffset, seq);
    store_u64(map_, kSettingsGenerationOffset, generation);
    store_u32(map_, kSettingsSnapshotCountOffset, count);
    const std::uint32_t even = (odd + 1u) & 0xFFFFFFFFu;
    store_u32(map_, kSettingsSnapshotSeqlockOffset, even);
    return seq;
}

bool SettingsControl::read_snapshot(std::uint64_t& generation_out, std::uint64_t& seq,
                                    SettingsSnapshotMeta& meta, SettingsEntry* entries,
                                    std::uint32_t capacity, std::uint32_t& count) const {
    count = 0;
    if (map_ == nullptr || load_u32(map_, kSettingsMagicOffset) != kSettingsMagic ||
        load_u32(map_, kSettingsVersionOffset) != kSettingsLayoutVersion) {
        return false;
    }
    const std::uint32_t lock1 = load_u32(map_, kSettingsSnapshotSeqlockOffset);
    if (lock1 == 0 || (lock1 & 1u) != 0u) {
        return false;
    }
    const std::uint64_t stored_seq = load_u64(map_, kSettingsSnapshotSeqOffset);
    const std::uint64_t stored_generation = load_u64(map_, kSettingsGenerationOffset);
    const std::uint32_t stored_count = load_u32(map_, kSettingsSnapshotCountOffset);
    if (stored_count > kSettingsMaxSnapshotEntries || stored_count > capacity ||
        (stored_count > 0 && entries == nullptr)) {
        return false;
    }
    std::memcpy(&meta, map_ + kSettingsSnapshotMetaOffset, sizeof(SettingsSnapshotMeta));
    if (stored_count > 0) {
        std::memcpy(entries, map_ + kSettingsSnapshotEntriesOffset, stored_count * sizeof(SettingsEntry));
    }
    const std::uint32_t lock2 = load_u32(map_, kSettingsSnapshotSeqlockOffset);
    const std::uint64_t seq2 = load_u64(map_, kSettingsSnapshotSeqOffset);
    if (lock2 != lock1 || (lock2 & 1u) != 0u || seq2 != stored_seq) {
        return false;
    }
    generation_out = stored_generation;
    seq = stored_seq;
    count = stored_count;
    return true;
}

}  // namespace pallet
