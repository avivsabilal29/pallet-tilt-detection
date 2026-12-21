#pragma once

#include <opencv2/core.hpp>

#include <array>
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "config.hpp"
#include "detect.hpp"
#include "frame_result_v1.hpp"
#include "shm.hpp"

namespace pallet {

struct WriterJob {
    std::uint64_t seq = 0;
    std::uint64_t ts_capture_ns = 0;
    std::uint64_t ts_decision_ns = 0;
    double latency_ms = 0.0;
    int verdict = 2;
    std::uint16_t reason = 0;
    std::array<char, 192> reason_text{};
    bool has_tilt = false;
    double tilt_deg = 0.0;
    bool has_offset = false;
    double offset_x_px = 0.0;
    double offset_y_px = 0.0;
    int line_count = 0;
    std::array<Line, 256> lines{};
    bool has_bbox = false;
    double bbox[5] = {0, 0, 0, 0, 0};
    cv::Mat frame;
    std::array<char, 16> state{};
    double exposure_us = 0.0;
    int gain = 0;
    Roi roi;
    std::uint64_t capture_request_id = 0;
};

class WriterQueue {
  public:
    WriterQueue(int depth, int height, int width);
    WriterQueue(const WriterQueue&) = delete;
    WriterQueue& operator=(const WriterQueue&) = delete;

    // Returns a free slot. If the ready queue is full, the oldest slot is
    // recycled and counted as a writer drop, matching the Python drop-oldest
    // policy without allocating in the hot path.
    WriterJob* acquire(bool& dropped, std::uint64_t* dropped_capture_request = nullptr);
    void publish(WriterJob* job);
    WriterJob* wait_pop(std::uint64_t timeout_ms);
    void release(WriterJob* job);
    void close();
    std::size_t depth() const;
    std::uint64_t dropped() const { return dropped_.load(std::memory_order_relaxed); }

  private:
    int slot_index(WriterJob* job) const;
    std::vector<WriterJob> slots_;
    std::vector<int> free_;
    std::vector<int> ready_;
    mutable std::mutex mutex_;
    std::condition_variable cv_;
    bool closed_ = false;
    std::atomic<std::uint64_t> dropped_{0};
};

class LogWriter {
  public:
    LogWriter(const Config& config, const std::string& data_dir, PreviewWriter& preview,
              WriterQueue& queue, CaptureControl* capture_control = nullptr);
    ~LogWriter();
    LogWriter(const LogWriter&) = delete;
    LogWriter& operator=(const LogWriter&) = delete;

    void start();
    void stop();
    std::uint64_t logged() const { return logged_.load(std::memory_order_relaxed); }
    std::uint64_t snapshots() const { return snapshots_.load(std::memory_order_relaxed); }
    std::uint64_t captures() const { return captures_.load(std::memory_order_relaxed); }
    std::uint64_t errors() const { return errors_.load(std::memory_order_relaxed); }
    std::uint64_t preview_encoded() const { return preview_encoded_.load(std::memory_order_relaxed); }
    void set_writer_stall(std::atomic<std::int64_t>* until_ns) { writer_stall_until_ = until_ns; }

  private:
    void run();
    void process(const WriterJob& job);
    void log_record(const WriterJob& job, const std::string& snapshot_path);
    void draw_overlay(const WriterJob& job, cv::Mat& out) const;

    Config config_;
    std::string data_dir_;
    std::string log_path_;
    std::string snapshot_dir_;
    std::string capture_dir_;
    PreviewWriter& preview_;
    WriterQueue& queue_;
    CaptureControl* capture_control_ = nullptr;
    std::thread thread_;
    std::atomic<bool> stop_{false};
    std::atomic<std::uint64_t> logged_{0};
    std::atomic<std::uint64_t> snapshots_{0};
    std::atomic<std::uint64_t> captures_{0};
    std::atomic<std::uint64_t> errors_{0};
    std::atomic<std::uint64_t> preview_encoded_{0};
    std::atomic<std::int64_t>* writer_stall_until_ = nullptr;
    std::vector<unsigned char> jpeg_buffer_;
};

}  // namespace pallet
