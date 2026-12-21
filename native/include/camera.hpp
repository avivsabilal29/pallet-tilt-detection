#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include "camera_settings.hpp"
#include "config.hpp"

namespace pallet {

class CameraError : public std::runtime_error {
  public:
    using std::runtime_error::runtime_error;
};

class CameraTimeout : public CameraError {
  public:
    using CameraError::CameraError;
};

struct DeviceSummary {
    std::string model;
    std::string serial;
    std::string ip;
};

class Camera {
  public:
    Camera();
    ~Camera();
    Camera(const Camera&) = delete;
    Camera& operator=(const Camera&) = delete;

    static std::vector<DeviceSummary> enumerate();

    void open(const CameraConfig& config, const std::string& profile_dir = std::string());
    void close();
    void trigger();
    void retrieve(std::uint8_t* destination, std::size_t capacity, int timeout_ms, int& width,
                  int& height);
    bool is_open() const;
    SettingsNodeBackend* settings_nodes();
    const SettingsDeviceInfo& device_info() const { return device_info_; }
    double exposure_us() const { return exposure_us_; }
    int gain_raw() const { return gain_raw_; }

  private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
    double exposure_us_ = 0.0;
    int gain_raw_ = 0;
    SettingsDeviceInfo device_info_{};
};

}  // namespace pallet
