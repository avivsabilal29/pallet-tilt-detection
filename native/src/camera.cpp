#include "camera.hpp"

#include <pylon/PylonIncludes.h>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <mutex>
#include <sstream>
#include <thread>

namespace pallet {
namespace {

void pylon_init_once() {
    static std::once_flag once;
    std::call_once(once, [] { Pylon::PylonInitialize(); });
}

void set_enum(GenApi::INodeMap& nodes, const char* name, const std::string& value) {
    GenApi::CEnumerationPtr node = nodes.GetNode(name);
    if (!node) {
        throw CameraError(std::string("node enum tidak ada: ") + name);
    }
    node->FromString(value.c_str());
}

void set_integer(GenApi::INodeMap& nodes, const char* name, int value) {
    GenApi::CIntegerPtr node = nodes.GetNode(name);
    if (!node) {
        throw CameraError(std::string("node integer tidak ada: ") + name);
    }
    node->SetValue(value);
}

void set_boolean(GenApi::INodeMap& nodes, const char* name, bool value) {
    GenApi::CBooleanPtr node = nodes.GetNode(name);
    if (!node) {
        throw CameraError(std::string("node boolean tidak ada: ") + name);
    }
    node->SetValue(value);
}

void set_float(GenApi::INodeMap& nodes, const char* name, double value) {
    GenApi::CFloatPtr node = nodes.GetNode(name);
    if (!node) {
        throw CameraError(std::string("node float tidak ada: ") + name);
    }
    node->SetValue(value);
}

void try_float(GenApi::INodeMap& nodes, const char* name, double value) {
    try {
        GenApi::CFloatPtr node = nodes.GetNode(name);
        if (node) {
            node->SetValue(value);
        }
    } catch (const Pylon::GenericException&) {
        // Node opsional; kamera tetap dapat dipakai bila node bukan bagian model.
    }
}

}  // namespace

struct Camera::Impl {
    Pylon::CInstantCamera camera;
    bool open = false;
    bool grabbing = false;
};

Camera::Camera() : impl_(std::make_unique<Impl>()) { pylon_init_once(); }

Camera::~Camera() {
    try {
        close();
    } catch (...) {
    }
}

std::vector<DeviceSummary> Camera::enumerate() {
    pylon_init_once();
    std::vector<DeviceSummary> result;
    Pylon::CTlFactory& factory = Pylon::CTlFactory::GetInstance();
    Pylon::DeviceInfoList_t devices;
    factory.EnumerateDevices(devices);
    for (const auto& info : devices) {
        DeviceSummary summary;
        try {
            summary.model = info.GetModelName();
        } catch (...) {
            summary.model = "unknown";
        }
        try {
            summary.serial = info.GetSerialNumber();
        } catch (...) {
            summary.serial = "unknown";
        }
        try {
            summary.ip = info.GetIpAddress().c_str();
        } catch (...) {
            summary.ip = "";
        }
        result.push_back(std::move(summary));
    }
    return result;
}

bool Camera::is_open() const { return impl_ != nullptr && impl_->open; }

void Camera::open(const CameraConfig& config) {
    close();
    Pylon::CTlFactory& factory = Pylon::CTlFactory::GetInstance();
    Pylon::DeviceInfoList_t devices;
    factory.EnumerateDevices(devices);
    if (devices.empty()) {
        throw CameraError("tidak ada kamera Basler");
    }
    Pylon::CDeviceInfo chosen;
    bool found = false;
    for (const auto& info : devices) {
        try {
            const std::string device_class = info.GetDeviceClass().c_str();
            if (device_class == Pylon::BaslerGigEDeviceClass) {
                chosen = info;
                found = true;
                break;
            }
        } catch (...) {
        }
    }
    if (!found) {
        chosen = devices.front();
    }
    impl_->camera.Attach(factory.CreateDevice(chosen));
    impl_->camera.Open();
    impl_->open = true;
    try {
        const bool buffers_ok = impl_->camera.MaxNumBuffer.TrySetValue(20);
        std::fprintf(stderr, "rt: MaxNumBuffer set=%d value=%lld\n", buffers_ok ? 1 : 0,
                     static_cast<long long>(impl_->camera.MaxNumBuffer.GetValue()));
    } catch (const Pylon::GenericException& exc) {
        std::fprintf(stderr, "rt: MaxNumBuffer gagal: %s\n", exc.what());
    }

    GenApi::INodeMap& nodes = impl_->camera.GetNodeMap();
    try {
        const int packet_size = std::getenv("PALLET_CAM_PACKET_SIZE")
                                    ? std::atoi(std::getenv("PALLET_CAM_PACKET_SIZE"))
                                    : 1476;
        GenApi::CIntegerPtr packet = nodes.GetNode("GevSCPSPacketSize");
        if (packet && packet_size > 0) {
            packet->SetValue(packet_size);
            std::fprintf(stderr, "rt: GevSCPSPacketSize=%d\n", packet_size);
        }
    } catch (const Pylon::GenericException& exc) {
        std::fprintf(stderr, "rt: GevSCPSPacketSize gagal: %s\n", exc.what());
    }
    set_enum(nodes, "PixelFormat", config.pixel_format);
    set_boolean(nodes, "AcquisitionFrameRateEnable", true);
    try_float(nodes, "AcquisitionFrameRateAbs", config.fps_cap);
    try_float(nodes, "AcquisitionFrameRate", config.fps_cap);

    set_enum(nodes, "TriggerMode", config.trigger.mode);
    set_enum(nodes, "TriggerSource", config.trigger.source);
    set_enum(nodes, "TriggerActivation", config.trigger.activation);
    try_float(nodes, "TriggerDelayAbs", config.trigger.delay_us);

    set_enum(nodes, "ExposureAuto", "Off");
    set_enum(nodes, "GainAuto", "Off");
    set_enum(nodes, "BalanceWhiteAuto", config.runtime_locks.white_balance);
    set_float(nodes, "ExposureTimeAbs", config.runtime_locks.exposure_us);
    set_integer(nodes, "GainRaw", config.runtime_locks.gain_raw);
    exposure_us_ = config.runtime_locks.exposure_us;
    gain_raw_ = config.runtime_locks.gain_raw;

    impl_->camera.StartGrabbing(Pylon::GrabStrategy_OneByOne, Pylon::GrabLoop_ProvidedByUser);
    impl_->grabbing = true;
}

void Camera::close() {
    if (impl_ == nullptr) {
        return;
    }
    try {
        if (impl_->grabbing) {
            impl_->camera.StopGrabbing();
            impl_->grabbing = false;
        }
    } catch (...) {
    }
    try {
        if (impl_->open) {
            impl_->camera.Close();
        }
    } catch (...) {
    }
    try {
        if (impl_->open) {
            impl_->camera.DestroyDevice();
        }
    } catch (...) {
    }
    impl_->open = false;
}

void Camera::trigger() {
    if (!impl_->open || !impl_->grabbing) {
        throw CameraError("kamera belum siap untuk trigger");
    }
    try {
        GenApi::CCommandPtr command = impl_->camera.GetNodeMap().GetNode("TriggerSoftware");
        if (!command) {
            throw CameraError("node TriggerSoftware tidak ada");
        }
        command->Execute();
    } catch (const Pylon::GenericException& exc) {
        throw CameraError(std::string("trigger gagal: ") + exc.what());
    }
}

void Camera::retrieve(std::uint8_t* destination, std::size_t capacity, int timeout_ms, int& width,
                      int& height) {
    if (!impl_->open || !impl_->grabbing) {
        throw CameraError("kamera belum open/grabbing");
    }
    Pylon::CGrabResultPtr result;
    try {
        impl_->camera.RetrieveResult(timeout_ms, result, Pylon::TimeoutHandling_Return);
    } catch (const Pylon::GenericException& exc) {
        throw CameraError(std::string("retrieve gagal: ") + exc.what());
    }
    if (!result) {
        throw CameraTimeout("tidak ada frame dalam timeout");
    }
    if (!result->GrabSucceeded()) {
        throw CameraError(std::string("grab gagal: ") + result->GetErrorDescription().c_str());
    }
    width = static_cast<int>(result->GetWidth());
    height = static_cast<int>(result->GetHeight());
    std::size_t stride = static_cast<std::size_t>(width);
    std::size_t reported_stride = 0;
    if (result->GetStride(reported_stride) && reported_stride >= static_cast<std::size_t>(width)) {
        stride = reported_stride;
    }
    const std::size_t row_bytes = static_cast<std::size_t>(width);
    if (stride < row_bytes || static_cast<std::size_t>(height) * row_bytes > capacity) {
        throw CameraError("frame lebih besar dari buffer tujuan");
    }
    const auto* source = static_cast<const std::uint8_t*>(result->GetBuffer());
    for (int row = 0; row < height; ++row) {
        std::memcpy(destination + static_cast<std::size_t>(row) * row_bytes,
                    source + static_cast<std::size_t>(row) * stride, row_bytes);
    }
}

}  // namespace pallet
