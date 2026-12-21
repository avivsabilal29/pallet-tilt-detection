#pragma once

#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

#include "camera_settings_v1.hpp"
#include "frame_result_v1.hpp"

namespace pallet {

class ResultWriter {
  public:
    explicit ResultWriter(const std::string& path);
    ~ResultWriter();
    ResultWriter(const ResultWriter&) = delete;
    ResultWriter& operator=(const ResultWriter&) = delete;

    void write_result(const FrameResultV1& result);
    void write_health(std::uint32_t state, std::uint64_t missed,
                      std::uint64_t deadline_misses, std::uint64_t writer_dropped,
                      std::uint32_t ring_depth, std::uint32_t writer_queue);

    const std::string& path() const { return path_; }

  private:
    void reset();
    std::string path_;
    int fd_ = -1;
    std::uint8_t* map_ = nullptr;
    std::uint32_t active_slot_ = 0;
    std::uint32_t seqlocks_[2] = {0, 0};
    mutable std::mutex health_mutex_;
};

class PreviewWriter {
  public:
    explicit PreviewWriter(const std::string& path);
    ~PreviewWriter();
    PreviewWriter(const PreviewWriter&) = delete;
    PreviewWriter& operator=(const PreviewWriter&) = delete;

    void write(std::uint64_t seq, std::uint64_t ts_ns, const std::uint8_t* data,
               std::size_t length);
    void touch_heartbeat();
    const std::string& path() const { return path_; }

  private:
    std::string path_;
    int fd_ = -1;
    std::uint8_t* map_ = nullptr;
    std::uint32_t seqlock_ = 0;
    mutable std::mutex write_mutex_;
};

class CaptureControl {
  public:
    explicit CaptureControl(const std::string& path);
    ~CaptureControl();
    CaptureControl(const CaptureControl&) = delete;
    CaptureControl& operator=(const CaptureControl&) = delete;

    std::uint64_t request_id() const;
    void write_ack(std::uint64_t request_id, bool ok, const std::string& filename);
    const std::string& path() const { return path_; }

  private:
    std::string path_;
    int fd_ = -1;
    std::uint8_t* map_ = nullptr;
};

class SettingsControl {
  public:
    explicit SettingsControl(const std::string& path);
    ~SettingsControl();
    SettingsControl(const SettingsControl&) = delete;
    SettingsControl& operator=(const SettingsControl&) = delete;

    void initialize(std::uint64_t generation);
    std::uint64_t generation() const;
    std::uint64_t request_id() const;
    std::uint64_t ack_id() const;
    std::uint64_t snapshot_seq() const;

    void write_request(std::uint64_t request_id, std::uint64_t generation, std::uint32_t mode,
                       const SettingsEntry* entries, std::uint32_t count);
    bool read_request(std::uint64_t& request_id, std::uint64_t& generation_out, std::uint32_t& mode,
                      SettingsEntry* entries, std::uint32_t capacity, std::uint32_t& count) const;

    void write_ack(std::uint64_t ack_id, std::uint64_t generation, std::uint32_t state,
                   std::uint32_t error_code, const SettingsEntry* entries, std::uint32_t count);
    bool read_ack(std::uint64_t request_id, std::uint64_t generation, std::uint32_t& state,
                  std::uint32_t& error_code, SettingsEntry* entries, std::uint32_t capacity,
                  std::uint32_t& count) const;

    std::uint64_t write_snapshot(std::uint64_t generation, const SettingsSnapshotMeta& meta,
                                 const SettingsEntry* entries, std::uint32_t count);
    bool read_snapshot(std::uint64_t& generation_out, std::uint64_t& seq, SettingsSnapshotMeta& meta,
                       SettingsEntry* entries, std::uint32_t capacity, std::uint32_t& count) const;

    const std::string& path() const { return path_; }

  private:
    std::string path_;
    int fd_ = -1;
    std::uint8_t* map_ = nullptr;
};

}  // namespace pallet
