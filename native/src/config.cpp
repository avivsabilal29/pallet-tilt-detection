#include "config.hpp"

#include <yaml-cpp/yaml.h>

#include <cstdlib>
#include <stdexcept>
#include <string>

namespace pallet {
namespace {

[[noreturn]] void fail(const std::string& message) {
    throw std::runtime_error("config: " + message);
}

YAML::Node require(const YAML::Node& node, const std::string& key,
                   const std::string& context) {
    if (!node || !node.IsMap() || !node[key]) {
        fail(context + "." + key + " wajib ada");
    }
    return node[key];
}

std::string as_string(const YAML::Node& node, const std::string& context) {
    try {
        return node.as<std::string>();
    } catch (const YAML::Exception& exc) {
        fail(context + ": " + exc.what());
    }
}

double as_double(const YAML::Node& node, const std::string& context) {
    try {
        return node.as<double>();
    } catch (const YAML::Exception& exc) {
        fail(context + ": " + exc.what());
    }
}

int as_int(const YAML::Node& node, const std::string& context) {
    try {
        return node.as<int>();
    } catch (const YAML::Exception& exc) {
        fail(context + ": " + exc.what());
    }
}

Roi parse_roi(const YAML::Node& node, const std::string& context) {
    if (!node || !node.IsSequence() || node.size() != 4) {
        fail(context + " harus [x, y, w, h]");
    }
    Roi roi{as_int(node[0], context + "[0]"), as_int(node[1], context + "[1]"),
            as_int(node[2], context + "[2]"), as_int(node[3], context + "[3]")};
    if (roi.w <= 0 || roi.h <= 0 || roi.x < 0 || roi.y < 0 || roi.x + roi.w > 1920 ||
        roi.y + roi.h > 1200) {
        fail(context + " di luar frame 1920x1200 atau width/height <= 0");
    }
    return roi;
}

}  // namespace

Config load_config(const std::string& path) {
    const char* env_path = std::getenv("APP_CONFIG");
    const std::string chosen = path.empty() ? (env_path ? env_path : "/app/configs/default.yaml") : path;
    YAML::Node root;
    try {
        root = YAML::LoadFile(chosen);
    } catch (const YAML::Exception& exc) {
        fail("tidak bisa membaca " + chosen + ": " + exc.what());
    }
    if (!root.IsMap()) {
        fail("root harus mapping");
    }

    Config cfg;
    cfg.source_path = chosen;

    const YAML::Node camera = require(root, "camera", "config");
    cfg.camera.pixel_format = as_string(require(camera, "pixel_format", "camera"), "camera.pixel_format");
    cfg.camera.fps_cap = as_double(require(camera, "fps_cap", "camera"), "camera.fps_cap");
    if (!(cfg.camera.fps_cap > 0.0 && cfg.camera.fps_cap <= 1000.0)) {
        fail("camera.fps_cap harus > 0 dan <= 1000");
    }

    const YAML::Node trigger = require(camera, "trigger", "camera");
    cfg.camera.trigger.mode = as_string(require(trigger, "mode", "camera.trigger"), "camera.trigger.mode");
    cfg.camera.trigger.source =
        as_string(require(trigger, "source", "camera.trigger"), "camera.trigger.source");
    cfg.camera.trigger.activation =
        as_string(require(trigger, "activation", "camera.trigger"), "camera.trigger.activation");
    cfg.camera.trigger.delay_us =
        as_double(require(trigger, "delay_us", "camera.trigger"), "camera.trigger.delay_us");
    if (cfg.camera.trigger.delay_us < 0.0) {
        fail("camera.trigger.delay_us harus >= 0");
    }

    const YAML::Node commissioning = require(camera, "commissioning", "camera");
    cfg.camera.commissioning.auto_target_value =
        as_int(require(commissioning, "auto_target_value", "camera.commissioning"),
               "camera.commissioning.auto_target_value");
    const YAML::Node exposure_range =
        require(commissioning, "exposure_us_range", "camera.commissioning");
    if (!exposure_range.IsSequence() || exposure_range.size() != 2) {
        fail("camera.commissioning.exposure_us_range harus dua nilai");
    }
    cfg.camera.commissioning.exposure_low_us =
        as_double(exposure_range[0], "camera.commissioning.exposure_us_range[0]");
    cfg.camera.commissioning.exposure_high_us =
        as_double(exposure_range[1], "camera.commissioning.exposure_us_range[1]");
    cfg.camera.commissioning.gain_max =
        as_int(require(commissioning, "gain_max", "camera.commissioning"),
               "camera.commissioning.gain_max");
    cfg.camera.commissioning.profile =
        as_string(require(commissioning, "profile", "camera.commissioning"),
                  "camera.commissioning.profile");

    const YAML::Node locks = require(camera, "runtime_locks", "camera");
    cfg.camera.runtime_locks.exposure_us =
        as_double(require(locks, "exposure_us", "camera.runtime_locks"),
                  "camera.runtime_locks.exposure_us");
    cfg.camera.runtime_locks.gain_raw =
        as_int(require(locks, "gain_raw", "camera.runtime_locks"), "camera.runtime_locks.gain_raw");
    cfg.camera.runtime_locks.white_balance =
        as_string(require(locks, "white_balance", "camera.runtime_locks"),
                  "camera.runtime_locks.white_balance");
    if (cfg.camera.runtime_locks.exposure_us <= 0.0 ||
        cfg.camera.runtime_locks.gain_raw < 0 || cfg.camera.runtime_locks.gain_raw > 360) {
        fail("camera.runtime_locks exposure/gain di luar batas");
    }

    const YAML::Node pipeline = require(root, "pipeline", "config");
    cfg.pipeline.roi_top = parse_roi(require(pipeline, "roi_top", "pipeline"), "pipeline.roi_top");
    cfg.pipeline.roi_side = parse_roi(require(pipeline, "roi_side", "pipeline"), "pipeline.roi_side");
    cfg.pipeline.max_tilt_deg =
        as_double(require(pipeline, "max_tilt_deg", "pipeline"), "pipeline.max_tilt_deg");
    cfg.pipeline.max_offset_px =
        as_double(require(pipeline, "max_offset_px", "pipeline"), "pipeline.max_offset_px");
    if (!(cfg.pipeline.max_tilt_deg > 0.0 && cfg.pipeline.max_tilt_deg <= 45.0) ||
        cfg.pipeline.max_offset_px <= 0.0) {
        fail("pipeline.max_tilt_deg/max_offset_px tidak valid");
    }

    const YAML::Node rt = require(root, "rt", "config");
    cfg.rt.ring_depth = as_int(require(rt, "ring_depth", "rt"), "rt.ring_depth");
    cfg.rt.deadline_ms = as_double(require(rt, "deadline_ms", "rt"), "rt.deadline_ms");
    cfg.rt.cpu_capture = as_int(require(rt, "cpu_capture", "rt"), "rt.cpu_capture");
    cfg.rt.cpu_geometry = as_int(require(rt, "cpu_geometry", "rt"), "rt.cpu_geometry");
    cfg.rt.writer_queue_depth =
        as_int(require(rt, "writer_queue_depth", "rt"), "rt.writer_queue_depth");
    cfg.rt.frame_timeout_ms =
        as_double(require(rt, "frame_timeout_ms", "rt"), "rt.frame_timeout_ms");
    if (cfg.rt.ring_depth < 1 || cfg.rt.ring_depth > 8) {
        fail("rt.ring_depth harus 1..8");
    }
    if (cfg.rt.writer_queue_depth < 1 || cfg.rt.writer_queue_depth > 64) {
        fail("rt.writer_queue_depth harus 1..64");
    }
    if (cfg.rt.deadline_ms <= 0.0 || cfg.rt.frame_timeout_ms <= 0.0 ||
        cfg.rt.cpu_capture < 0 || cfg.rt.cpu_geometry < 0) {
        fail("rt.deadline_ms/frame_timeout_ms/cpu tidak valid");
    }

    const YAML::Node hmi = require(root, "hmi", "config");
    cfg.hmi.port = as_int(require(hmi, "port", "hmi"), "hmi.port");
    cfg.hmi.pull_interval_ms =
        as_double(require(hmi, "pull_interval_ms", "hmi"), "hmi.pull_interval_ms");
    const YAML::Node preview = require(hmi, "preview_size", "hmi");
    if (!preview.IsSequence() || preview.size() != 2) {
        fail("hmi.preview_size harus dua nilai");
    }
    cfg.hmi.preview_width = as_int(preview[0], "hmi.preview_size[0]");
    cfg.hmi.preview_height = as_int(preview[1], "hmi.preview_size[1]");
    cfg.hmi.jpeg_quality = hmi["jpeg_quality"] ? as_int(hmi["jpeg_quality"], "hmi.jpeg_quality") : 80;

    const YAML::Node data = require(root, "data", "config");
    cfg.data.dir = as_string(require(data, "dir", "data"), "data.dir");
    cfg.data.log_file = as_string(require(data, "log_file", "data"), "data.log_file");
    cfg.data.snapshot_dir = as_string(require(data, "snapshot_dir", "data"), "data.snapshot_dir");
    cfg.data.capture_dir = data["capture_dir"]
                               ? as_string(data["capture_dir"], "data.capture_dir")
                               : "captures";
    cfg.data.profile_dir = data["profile_dir"]
                               ? as_string(data["profile_dir"], "data.profile_dir")
                               : "camera";
    if (cfg.data.profile_dir.empty() || cfg.data.profile_dir[0] == '/' ||
        cfg.data.profile_dir.find("..") != std::string::npos) {
        fail("data.profile_dir harus subdirektori relatif data.dir");
    }
    return cfg;
}

}  // namespace pallet
