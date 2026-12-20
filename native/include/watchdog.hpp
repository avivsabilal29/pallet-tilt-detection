#pragma once

#include <cstdint>
#include <mutex>
#include <string>

namespace pallet {

class Watchdog {
  public:
    Watchdog(double deadline_ms, double frame_timeout_ms = 2000.0, int recover_frames = 3);
    bool check_latency(double latency_ms, std::uint64_t now_ns);
    bool check_stale(std::uint64_t now_ns, std::uint64_t last_capture_ns);
    bool degraded() const;
    std::uint32_t state_code() const;
    std::string state_name() const;
    std::string reason() const;
    std::uint64_t deadline_misses() const;

  private:
    void degrade(const std::string& reason);
    void good_frame();

    mutable std::mutex mutex_;
    double deadline_ms_;
    std::uint64_t frame_timeout_ns_;
    int recover_frames_;
    bool degraded_ = false;
    std::string reason_;
    std::uint64_t deadline_misses_ = 0;
    int good_streak_ = 0;
};

}  // namespace pallet
