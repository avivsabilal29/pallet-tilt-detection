#include "log_writer.hpp"

#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <nlohmann/json.hpp>

#include "preprocess.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>

namespace pallet {
namespace fs = std::filesystem;

WriterQueue::WriterQueue(int depth, int height, int width) {
    if (depth < 1) {
        throw std::invalid_argument("writer queue depth harus >= 1");
    }
    slots_.resize(static_cast<std::size_t>(depth));
    free_.reserve(static_cast<std::size_t>(depth));
    ready_.reserve(static_cast<std::size_t>(depth));
    for (int i = 0; i < depth; ++i) {
        slots_[static_cast<std::size_t>(i)].frame.create(height, width, CV_8UC1);
        free_.push_back(i);
    }
}

int WriterQueue::slot_index(WriterJob* job) const {
    if (job == nullptr) {
        throw std::invalid_argument("WriterJob null");
    }
    const auto offset = job - slots_.data();
    if (offset < 0 || offset >= static_cast<std::ptrdiff_t>(slots_.size())) {
        throw std::invalid_argument("WriterJob bukan bagian dari queue");
    }
    return static_cast<int>(offset);
}

WriterJob* WriterQueue::acquire(bool& dropped, std::uint64_t* dropped_capture_request) {
    std::lock_guard<std::mutex> guard(mutex_);
    dropped = false;
    if (dropped_capture_request != nullptr) {
        *dropped_capture_request = 0;
    }
    int index;
    if (free_.empty()) {
        if (ready_.empty()) {
            return nullptr;
        }
        index = ready_.front();
        ready_.erase(ready_.begin());
        dropped = true;
        dropped_.fetch_add(1, std::memory_order_relaxed);
        if (dropped_capture_request != nullptr) {
            *dropped_capture_request =
                slots_[static_cast<std::size_t>(index)].capture_request_id;
        }
    } else {
        index = free_.back();
        free_.pop_back();
    }
    WriterJob& job = slots_[static_cast<std::size_t>(index)];
    job.seq = 0;
    job.ts_capture_ns = 0;
    job.ts_decision_ns = 0;
    job.latency_ms = 0.0;
    job.verdict = 2;
    job.reason = 0;
    job.reason_text.fill('\0');
    job.has_tilt = false;
    job.tilt_deg = 0.0;
    job.has_offset = false;
    job.offset_x_px = 0.0;
    job.offset_y_px = 0.0;
    job.line_count = 0;
    job.has_bbox = false;
    job.state.fill('\0');
    job.exposure_us = 0.0;
    job.gain = 0;
    job.capture_request_id = 0;
    return &job;
}

void WriterQueue::publish(WriterJob* job) {
    if (job == nullptr) {
        return;
    }
    std::lock_guard<std::mutex> guard(mutex_);
    ready_.push_back(slot_index(job));
    cv_.notify_one();
}

WriterJob* WriterQueue::wait_pop(std::uint64_t timeout_ms) {
    std::unique_lock<std::mutex> lock(mutex_);
    const auto duration = std::chrono::milliseconds(timeout_ms);
    cv_.wait_for(lock, duration, [&] { return closed_ || !ready_.empty(); });
    if (ready_.empty()) {
        return nullptr;
    }
    const int index = ready_.front();
    ready_.erase(ready_.begin());
    return &slots_[static_cast<std::size_t>(index)];
}

void WriterQueue::release(WriterJob* job) {
    if (job == nullptr) {
        return;
    }
    std::lock_guard<std::mutex> guard(mutex_);
    free_.push_back(slot_index(job));
}

void WriterQueue::close() {
    std::lock_guard<std::mutex> guard(mutex_);
    closed_ = true;
    cv_.notify_all();
}

std::size_t WriterQueue::depth() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return ready_.size();
}

namespace {

std::string iso_timestamp_now() {
    using namespace std::chrono;
    const auto now = system_clock::now();
    const auto ms = duration_cast<milliseconds>(now.time_since_epoch()) % 1000;
    const std::time_t seconds = system_clock::to_time_t(now);
    std::tm utc{};
    gmtime_r(&seconds, &utc);
    char buffer[64];
    std::snprintf(buffer, sizeof(buffer), "%04d-%02d-%02dT%02d:%02d:%02d.%03d+00:00",
                  utc.tm_year + 1900, utc.tm_mon + 1, utc.tm_mday, utc.tm_hour, utc.tm_min,
                  utc.tm_sec, static_cast<int>(ms.count()));
    return buffer;
}

std::string snapshot_stamp_now() {
    using namespace std::chrono;
    const std::time_t seconds = system_clock::to_time_t(system_clock::now());
    std::tm utc{};
    gmtime_r(&seconds, &utc);
    char buffer[32];
    std::snprintf(buffer, sizeof(buffer), "%04d%02d%02d_%02d%02d%02d", utc.tm_year + 1900,
                  utc.tm_mon + 1, utc.tm_mday, utc.tm_hour, utc.tm_min, utc.tm_sec);
    return buffer;
}

std::string capture_stamp_now() {
    using namespace std::chrono;
    const auto now = system_clock::now();
    const auto ms = duration_cast<milliseconds>(now.time_since_epoch()) % 1000;
    const std::time_t seconds = system_clock::to_time_t(now);
    std::tm utc{};
    gmtime_r(&seconds, &utc);
    char buffer[48];
    std::snprintf(buffer, sizeof(buffer), "%04d%02d%02d_%02d%02d%02d_%03dZ",
                  utc.tm_year + 1900, utc.tm_mon + 1, utc.tm_mday, utc.tm_hour, utc.tm_min,
                  utc.tm_sec, static_cast<int>(ms.count()));
    return buffer;
}

std::string capture_filename_now(const fs::path& capture_dir) {
    const std::string stamp = capture_stamp_now();
    for (int suffix = 0; suffix < 1000; ++suffix) {
        char filename[128];
        if (suffix == 0) {
            std::snprintf(filename, sizeof(filename), "capture_%s.png", stamp.c_str());
        } else {
            std::snprintf(filename, sizeof(filename), "capture_%s_%03d.png", stamp.c_str(),
                          suffix);
        }
        if (!fs::exists(capture_dir / filename)) {
            return filename;
        }
    }
    throw std::runtime_error("kapasitas nama file capture penuh");
}

const char* result_name(int verdict) {
    switch (verdict) {
        case 0:
            return "OK";
        case 1:
            return "NG";
        case 2:
            return "NO_DETECTION";
        case 3:
            return "FAILSAFE";
        default:
            return "UNKNOWN";
    }
}

cv::Scalar color_for(int verdict) {
    switch (verdict) {
        case 0:
            return {0, 180, 0};
        case 1:
            return {0, 0, 230};
        case 2:
            return {0, 140, 255};
        case 3:
            return {255, 0, 255};
        default:
            return {255, 255, 255};
    }
}

}  // namespace

LogWriter::LogWriter(const Config& config, const std::string& data_dir, PreviewWriter& preview,
                     WriterQueue& queue, CaptureControl* capture_control)
    : config_(config),
      data_dir_(data_dir),
      log_path_((fs::path(data_dir) / config.data.log_file).string()),
      snapshot_dir_((fs::path(data_dir) / config.data.snapshot_dir).string()),
      capture_dir_((fs::path(data_dir) / config.data.capture_dir).string()),
      preview_(preview),
      queue_(queue),
      capture_control_(capture_control) {
    const std::size_t preview_bytes =
        static_cast<std::size_t>(config.hmi.preview_width) * static_cast<std::size_t>(config.hmi.preview_height) * 3;
    jpeg_buffer_.reserve(std::max<std::size_t>(preview_bytes / 4, 64 * 1024));
}

LogWriter::~LogWriter() { stop(); }

void LogWriter::start() { thread_ = std::thread(&LogWriter::run, this); }

void LogWriter::stop() {
    stop_.store(true, std::memory_order_release);
    if (thread_.joinable()) {
        thread_.join();
    }
}

void LogWriter::run() {
    while (!stop_.load(std::memory_order_acquire)) {
        if (writer_stall_until_ != nullptr) {
            const auto now = std::chrono::duration_cast<std::chrono::nanoseconds>(
                                 std::chrono::steady_clock::now().time_since_epoch())
                                 .count();
            const auto until = writer_stall_until_->load(std::memory_order_relaxed);
            if (until > now) {
                const auto wait_ns = std::min<std::int64_t>(until - now, 200000000LL);
                std::this_thread::sleep_for(std::chrono::nanoseconds(wait_ns));
            }
        }
        WriterJob* job = queue_.wait_pop(100);
        if (job == nullptr) {
            continue;
        }
        try {
            process(*job);
        } catch (const std::exception& exc) {
            errors_.fetch_add(1, std::memory_order_relaxed);
            std::fprintf(stderr, "writer error: %s\n", exc.what());
        } catch (...) {
            errors_.fetch_add(1, std::memory_order_relaxed);
            std::fprintf(stderr, "writer error: unknown exception\n");
        }
        queue_.release(job);
    }
    // Drain jobs that were queued before STOP so a normal shutdown does not
    // silently lose the last frames.
    while (queue_.depth() > 0) {
        WriterJob* job = queue_.wait_pop(0);
        if (job == nullptr) {
            break;
        }
        try {
            process(*job);
        } catch (const std::exception& exc) {
            errors_.fetch_add(1, std::memory_order_relaxed);
            std::fprintf(stderr, "writer error: %s\n", exc.what());
        }
        queue_.release(job);
    }
}

void LogWriter::log_record(const WriterJob& job, const std::string& snapshot_path) {
    nlohmann::json record;
    record["timestamp"] = iso_timestamp_now();
    record["version"] = kFrameResultVersion;
    record["seq"] = job.seq;
    record["ts_capture_ns"] = job.ts_capture_ns;
    record["ts_decision_ns"] = job.ts_decision_ns;
    record["tilt_deg"] = job.has_tilt ? nlohmann::json(job.tilt_deg) : nlohmann::json(nullptr);
    record["offset_x_px"] =
        job.has_offset ? nlohmann::json(job.offset_x_px) : nlohmann::json(nullptr);
    record["offset_y_px"] =
        job.has_offset ? nlohmann::json(job.offset_y_px) : nlohmann::json(nullptr);
    record["verdict"] = job.verdict;
    record["result"] = result_name(job.verdict);
    record["reason"] = job.reason;
    record["reason_text"] = std::string(job.reason_text.data());
    record["latency_ms"] = std::round(job.latency_ms * 1000.0) / 1000.0;
    record["state"] = std::string(job.state.data());
    record["exposure_us"] = job.exposure_us;
    record["gain"] = job.gain;
    record["roi"] = {job.roi.x, job.roi.y, job.roi.w, job.roi.h};
    record["snapshot"] = snapshot_path.empty() ? nlohmann::json(nullptr) : nlohmann::json(snapshot_path);

    const fs::path log_path(log_path_);
    if (!log_path.parent_path().empty()) {
        fs::create_directories(log_path.parent_path());
    }
    std::ofstream output(log_path_, std::ios::app);
    if (!output) {
        throw std::runtime_error("tidak bisa membuka log: " + log_path_);
    }
    output << record.dump() << '\n';
    output.flush();
    if (!output) {
        throw std::runtime_error("gagal menulis log: " + log_path_);
    }
    logged_.fetch_add(1, std::memory_order_relaxed);
}

void LogWriter::draw_overlay(const WriterJob& job, cv::Mat& out) const {
    const cv::Scalar color = color_for(job.verdict);
    for (int i = 0; i < job.line_count && i < 40; ++i) {
        const Line& line = job.lines[static_cast<std::size_t>(i)];
        cv::line(out, {line.x1, line.y1}, {line.x2, line.y2}, color, 2);
    }
    if (job.has_bbox) {
        cv::RotatedRect rect({static_cast<float>(job.bbox[0]), static_cast<float>(job.bbox[1])},
                             {static_cast<float>(job.bbox[2]), static_cast<float>(job.bbox[3])},
                             static_cast<float>(job.bbox[4]));
        cv::Point2f points[4];
        rect.points(points);
        std::vector<cv::Point> polygon;
        polygon.reserve(4);
        for (const auto& point : points) {
            polygon.emplace_back(static_cast<int>(std::lround(point.x)),
                                 static_cast<int>(std::lround(point.y)));
        }
        cv::polylines(out, polygon, true, color, 2);
        cv::circle(out, {static_cast<int>(std::lround(job.bbox[0])),
                         static_cast<int>(std::lround(job.bbox[1]))},
                   4, color, -1);
    }
    char label[256];
    if (job.has_tilt && job.has_offset) {
        std::snprintf(label, sizeof(label), "%s tilt=%+.2fdeg offset=(%+.1f,%+.1f)px",
                      result_name(job.verdict), job.tilt_deg, job.offset_x_px, job.offset_y_px);
    } else if (job.has_tilt) {
        std::snprintf(label, sizeof(label), "%s tilt=%+.2fdeg", result_name(job.verdict),
                      job.tilt_deg);
    } else if (job.has_offset) {
        std::snprintf(label, sizeof(label), "%s offset=(%+.1f,%+.1f)px",
                      result_name(job.verdict), job.offset_x_px, job.offset_y_px);
    } else {
        std::snprintf(label, sizeof(label), "%s", result_name(job.verdict));
    }
    cv::putText(out, label, {16, 36}, cv::FONT_HERSHEY_SIMPLEX, 0.9, color, 2, cv::LINE_AA);
}

void LogWriter::process(const WriterJob& job) {
    const cv::Mat roi_frame = crop_roi(job.frame, job.roi);
    cv::Mat base;
    to_bgr(roi_frame, config_.camera.pixel_format, base);
    if (base.data == nullptr) {
        throw std::runtime_error("frame writer kosong");
    }
    draw_overlay(job, base);

    if (job.capture_request_id != 0 && capture_control_ != nullptr) {
        try {
            cv::Mat capture;
            to_bgr(job.frame, config_.camera.pixel_format, capture);
            if (capture.data == nullptr) {
                throw std::runtime_error("frame capture kosong");
            }
            fs::create_directories(capture_dir_);
            const std::string filename = capture_filename_now(fs::path(capture_dir_));
            const fs::path final_path = fs::path(capture_dir_) / filename;
            const fs::path tmp_path = final_path.string() + ".tmp";
            std::vector<unsigned char> png;
            if (!cv::imencode(".png", capture, png)) {
                throw std::runtime_error("gagal encode PNG capture");
            }
            std::ofstream output(tmp_path, std::ios::binary);
            if (!output) {
                throw std::runtime_error("tidak bisa membuka file capture sementara");
            }
            output.write(reinterpret_cast<const char*>(png.data()),
                         static_cast<std::streamsize>(png.size()));
            output.close();
            if (!output) {
                throw std::runtime_error("gagal menulis capture sementara");
            }
            fs::rename(tmp_path, final_path);
            capture_control_->write_ack(job.capture_request_id, true, filename);
            captures_.fetch_add(1, std::memory_order_relaxed);
        } catch (const std::exception& exc) {
            capture_control_->write_ack(job.capture_request_id, false, "");
            std::fprintf(stderr, "capture error: %s\n", exc.what());
        }
    }

    cv::Mat preview;
    cv::resize(base, preview,
               cv::Size(config_.hmi.preview_width, config_.hmi.preview_height), 0.0, 0.0,
               cv::INTER_AREA);
    jpeg_buffer_.clear();
    const bool encoded = cv::imencode(
        ".jpg", preview, jpeg_buffer_,
        {cv::IMWRITE_JPEG_QUALITY, static_cast<int>(config_.hmi.jpeg_quality)});
    if (encoded && !jpeg_buffer_.empty()) {
        preview_.write(job.seq, job.ts_decision_ns, jpeg_buffer_.data(), jpeg_buffer_.size());
        preview_encoded_.fetch_add(1, std::memory_order_relaxed);
    }

    std::string snapshot_path;
    if (job.verdict == 1 || job.verdict == 3) {
        fs::create_directories(snapshot_dir_);
        char filename[128];
        std::snprintf(filename, sizeof(filename), "ng_%06llu_%s.png",
                      static_cast<unsigned long long>(job.seq), snapshot_stamp_now().c_str());
        const fs::path path = fs::path(snapshot_dir_) / filename;
        if (!cv::imwrite(path.string(), base)) {
            throw std::runtime_error("gagal menulis snapshot: " + path.string());
        }
        snapshot_path = path.string();
        snapshots_.fetch_add(1, std::memory_order_relaxed);
    }
    log_record(job, snapshot_path);
}

}  // namespace pallet
