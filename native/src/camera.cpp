#include "camera.hpp"

#include <pylon/PylonIncludes.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <sstream>
#include <string>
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

class PylonSettingsNodeMap : public SettingsNodeBackend {
  public:
    void set(GenApi::INodeMap* nodes) { nodes_ = nodes; }

    bool contains(const char* node) const override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CNodePtr value = nodes_->GetNode(node);
            return value && GenApi::IsAvailable(value);
        } catch (...) {
            return false;
        }
    }

    bool is_writable(const char* node) const override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CNodePtr value = nodes_->GetNode(node);
            return value && GenApi::IsWritable(value);
        } catch (...) {
            return false;
        }
    }

    bool read_double(const char* node, double& value) const override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CFloatPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsReadable(ptr)) {
                return false;
            }
            value = ptr->GetValue();
            return true;
        } catch (...) {
            return false;
        }
    }

    bool read_int(const char* node, std::int64_t& value) const override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CIntegerPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsReadable(ptr)) {
                return false;
            }
            value = ptr->GetValue();
            return true;
        } catch (...) {
            return false;
        }
    }

    bool read_bool(const char* node, bool& value) const override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CBooleanPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsReadable(ptr)) {
                return false;
            }
            value = ptr->GetValue();
            return true;
        } catch (...) {
            return false;
        }
    }

    bool read_enum(const char* node, char* value, std::size_t capacity) const override {
        if (nodes_ == nullptr || node == nullptr || value == nullptr || capacity == 0) {
            return false;
        }
        try {
            GenApi::CEnumerationPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsReadable(ptr)) {
                return false;
            }
            const std::string current = ptr->ToString().c_str();
            std::snprintf(value, capacity, "%s", current.c_str());
            return true;
        } catch (...) {
            return false;
        }
    }

    bool enum_allowed(const char* node, const char* symbol) const override {
        if (nodes_ == nullptr || node == nullptr || symbol == nullptr) {
            return false;
        }
        try {
            GenApi::CEnumerationPtr ptr = nodes_->GetNode(node);
            if (!ptr) {
                return false;
            }
            GenApi::StringList_t symbols;
            ptr->GetSymbolics(symbols);
            for (const auto& entry : symbols) {
                if (std::strcmp(entry.c_str(), symbol) == 0) {
                    return true;
                }
            }
            return false;
        } catch (...) {
            return false;
        }
    }

    bool get_bounds(const char* node, double& min_value, double& max_value,
                    double& increment) const override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CIntegerPtr integer = nodes_->GetNode(node);
            if (integer) {
                min_value = static_cast<double>(integer->GetMin());
                max_value = static_cast<double>(integer->GetMax());
                try {
                    increment = static_cast<double>(integer->GetInc());
                } catch (...) {
                    increment = 0.0;
                }
                return true;
            }
        } catch (...) {
        }
        try {
            GenApi::CFloatPtr floating = nodes_->GetNode(node);
            if (floating) {
                min_value = floating->GetMin();
                max_value = floating->GetMax();
                try {
                    increment = floating->GetInc();
                } catch (...) {
                    increment = 0.0;
                }
                return true;
            }
        } catch (...) {
        }
        return false;
    }

    bool write_double(const char* node, double value) override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CFloatPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsWritable(ptr)) {
                return false;
            }
            ptr->SetValue(value);
            return true;
        } catch (...) {
            return false;
        }
    }

    bool write_int(const char* node, std::int64_t value) override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CIntegerPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsWritable(ptr)) {
                return false;
            }
            ptr->SetValue(value);
            return true;
        } catch (...) {
            return false;
        }
    }

    bool write_bool(const char* node, bool value) override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CBooleanPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsWritable(ptr)) {
                return false;
            }
            ptr->SetValue(value);
            return true;
        } catch (...) {
            return false;
        }
    }

    bool write_enum(const char* node, const char* symbol) override {
        if (nodes_ == nullptr || node == nullptr || symbol == nullptr) {
            return false;
        }
        try {
            GenApi::CEnumerationPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsWritable(ptr)) {
                return false;
            }
            ptr->FromString(symbol);
            return true;
        } catch (...) {
            return false;
        }
    }

    bool execute_command(const char* node) override {
        if (nodes_ == nullptr || node == nullptr) {
            return false;
        }
        try {
            GenApi::CCommandPtr ptr = nodes_->GetNode(node);
            if (!ptr || !GenApi::IsWritable(ptr)) {
                return false;
            }
            ptr->Execute();
            return true;
        } catch (...) {
            return false;
        }
    }

  private:
    GenApi::INodeMap* nodes_ = nullptr;
};

struct Camera::Impl {
    Pylon::CInstantCamera camera;
    PylonSettingsNodeMap nodes;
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

SettingsNodeBackend* Camera::settings_nodes() {
    return impl_ == nullptr ? nullptr : &impl_->nodes;
}

void Camera::open(const CameraConfig& config, const std::string& profile_dir) {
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
    GenApi::INodeMap& node_map = impl_->camera.GetNodeMap();
    impl_->nodes.set(&node_map);
    try {
        const auto& info = impl_->camera.GetDeviceInfo();
        std::snprintf(device_info_.model, sizeof(device_info_.model), "%s",
                      info.GetModelName().c_str());
        std::snprintf(device_info_.serial, sizeof(device_info_.serial), "%s",
                      info.GetSerialNumber().c_str());
        std::string firmware;
        try {
            firmware = info.GetDeviceVersion().c_str();
        } catch (...) {
        }
        try {
            GenApi::CStringPtr fw = node_map.GetNode("DeviceFirmwareVersion");
            if (fw && GenApi::IsReadable(fw)) {
                const std::string node_fw = fw->GetValue().c_str();
                if (!node_fw.empty()) {
                    firmware = node_fw;
                }
            }
        } catch (...) {
        }
        std::snprintf(device_info_.firmware, sizeof(device_info_.firmware), "%s",
                      firmware.c_str());
    } catch (...) {
        std::snprintf(device_info_.model, sizeof(device_info_.model), "%s", "unknown");
        std::snprintf(device_info_.serial, sizeof(device_info_.serial), "%s", "unknown");
        std::snprintf(device_info_.firmware, sizeof(device_info_.firmware), "%s", "unknown");
    }
    SettingsProfile profile;
    bool profile_loaded = false;
    if (!profile_dir.empty()) {
        profile_loaded = load_camera_profile(profile_dir, device_info_.serial,
                                              device_info_.model, config.fps_cap, profile);
        if (profile_loaded) {
            std::fprintf(stderr,
                         "rt: settings profile source=%s id=%s revision=%d entries=%u\n",
                         profile.source == SettingsProfileSource::kLastGood ? "last_good"
                                                                           : "active",
                         profile.profile_id, profile.revision, profile.count);
        } else {
            std::fprintf(stderr, "rt: settings profile fallback YAML: %s\n", profile.note);
        }
    }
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

    if (profile_loaded) {
        SettingsApplyOutcome profile_outcome;
        if (apply_camera_profile(impl_->nodes, profile, config.fps_cap, profile_outcome)) {
            std::fprintf(stderr, "rt: settings profile applied revision=%d entries=%u\n",
                         profile.revision, profile_outcome.entry_count);
        } else {
            std::fprintf(stderr,
                         "rt: settings profile apply gagal code=%u; fallback runtime_locks YAML\n",
                         profile_outcome.error_code);
        }
    }
    double actual_exposure = 0.0;
    if (impl_->nodes.read_double("ExposureTimeAbs", actual_exposure)) {
        exposure_us_ = actual_exposure;
    }
    std::int64_t actual_gain = 0;
    if (impl_->nodes.read_int("GainRaw", actual_gain)) {
        gain_raw_ = static_cast<int>(actual_gain);
    }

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
    impl_->nodes.set(nullptr);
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
