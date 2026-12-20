#include "watchdog.hpp"

#include <algorithm>
#include <stdexcept>

#include "frame_result_v1.hpp"

namespace pallet {

Watchdog::Watchdog(double deadline_ms, double frame_timeout_ms, int recover_frames)
    : deadline_ms_(deadline_ms),
      frame_timeout_ns_(static_cast<std::uint64_t>(std::max(0.0, frame_timeout_ms) * 1e6)),
      recover_frames_(std::max(1, recover_frames)) {
    if (deadline_ms <= 0.0) {
        throw std::invalid_argument("deadline_ms harus > 0");
    }
}

void Watchdog::degrade(const std::string& reason) {
    degraded_ = true;
    reason_ = reason;
    good_streak_ = 0;
}

void Watchdog::good_frame() {
    if (!degraded_) {
        return;
    }
    ++good_streak_;
    if (good_streak_ >= recover_frames_) {
        degraded_ = false;
        reason_.clear();
        good_streak_ = 0;
    }
}

bool Watchdog::check_latency(double latency_ms, std::uint64_t /*now_ns*/) {
    std::lock_guard<std::mutex> guard(mutex_);
    if (latency_ms > deadline_ms_) {
        ++deadline_misses_;
        degrade("deadline");
        return false;
    }
    good_frame();
    return true;
}

bool Watchdog::check_stale(std::uint64_t now_ns, std::uint64_t last_capture_ns) {
    std::lock_guard<std::mutex> guard(mutex_);
    if (last_capture_ns > 0 && now_ns - last_capture_ns > frame_timeout_ns_) {
        degrade("camera_stale");
    }
    return degraded_;
}

bool Watchdog::degraded() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return degraded_;
}

std::uint32_t Watchdog::state_code() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return degraded_ ? kResultStateDegraded : kResultStateRunning;
}

std::string Watchdog::state_name() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return degraded_ ? "DEGRADED" : "RUNNING";
}

std::string Watchdog::reason() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return reason_;
}

std::uint64_t Watchdog::deadline_misses() const {
    std::lock_guard<std::mutex> guard(mutex_);
    return deadline_misses_;
}

}  // namespace pallet
