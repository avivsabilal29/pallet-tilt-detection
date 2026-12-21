#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>

namespace pallet {

struct TriggerConfig {
    std::string mode;
    std::string source;
    std::string activation;
    double delay_us = 0.0;
};

struct CommissioningConfig {
    int auto_target_value = 110;
    double exposure_low_us = 200.0;
    double exposure_high_us = 38000.0;
    int gain_max = 360;
    std::string profile = "GainMinimum";
};

struct RuntimeLocks {
    double exposure_us = 38000.0;
    int gain_raw = 238;
    std::string white_balance = "Off";
};

struct CameraConfig {
    std::string pixel_format = "BayerRG8";
    double fps_cap = 25.0;
    TriggerConfig trigger;
    CommissioningConfig commissioning;
    RuntimeLocks runtime_locks;
};

struct Roi {
    int x = 0;
    int y = 0;
    int w = 0;
    int h = 0;
};

struct PipelineConfig {
    Roi roi_top;
    Roi roi_side;
    double max_tilt_deg = 1.0;
    double max_offset_px = 20.0;
};

struct RtConfig {
    int ring_depth = 2;
    double deadline_ms = 40.0;
    int cpu_capture = 2;
    int cpu_geometry = 3;
    int writer_queue_depth = 8;
    double frame_timeout_ms = 2000.0;
};

struct HmiConfig {
    int port = 8080;
    double pull_interval_ms = 66.0;
    int preview_width = 960;
    int preview_height = 600;
    int jpeg_quality = 80;
};

struct DataConfig {
    std::string dir = "/app/data";
    std::string log_file = "logs/detections.jsonl";
    std::string snapshot_dir = "snapshots";
    std::string capture_dir = "captures";
    std::string profile_dir = "camera";
};

struct Config {
    CameraConfig camera;
    PipelineConfig pipeline;
    RtConfig rt;
    HmiConfig hmi;
    DataConfig data;
    std::string source_path;
};

Config load_config(const std::string& path);

}  // namespace pallet
