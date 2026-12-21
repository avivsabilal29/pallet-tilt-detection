#include <nlohmann/json.hpp>
#include <opencv2/core.hpp>
#include <sched.h>
#include <sys/mman.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "camera.hpp"
#include "config.hpp"
#include "decision.hpp"
#include "detect.hpp"
#include "geometry.hpp"
#include "log_writer.hpp"
#include "preprocess.hpp"
#include "ring.hpp"
#include "shm.hpp"
#include "watchdog.hpp"

namespace pallet {
namespace {

constexpr int kSensorWidth = 1920;
constexpr int kSensorHeight = 1200;
constexpr std::size_t kCaptureSlotCount = 16;

std::atomic<bool> g_stop{false};

void handle_signal(int signum) {
    std::fprintf(stderr, "rt: sinyal %d; berhenti rapi\n", signum);
    g_stop.store(true, std::memory_order_release);
}

std::uint64_t monotonic_ns() {
    return static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch())
            .count());
}

void wait_stop_ms(std::atomic<bool>& stop, int milliseconds) {
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(std::max(0, milliseconds));
    while (!stop.load(std::memory_order_acquire) && std::chrono::steady_clock::now() < deadline) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
}

void configure_thread(int cpu, int priority, const char* label) {
    std::string affinity = "cpu=bebas";
    if (cpu >= 0) {
        cpu_set_t set;
        CPU_ZERO(&set);
        CPU_SET(cpu, &set);
        if (::sched_setaffinity(0, sizeof(set), &set) == 0) {
            affinity = "cpu=" + std::to_string(cpu);
        } else {
            affinity = "cpu=" + std::to_string(cpu) + " gagal";
        }
    }
    std::string scheduler = "SCHED_OTHER";
    if (priority > 0) {
        sched_param param{};
        param.sched_priority = priority;
        if (::sched_setscheduler(0, SCHED_FIFO, &param) == 0) {
            scheduler = "SCHED_FIFO " + std::to_string(priority);
        } else {
            scheduler = "SCHED_FIFO " + std::to_string(priority) + " gagal";
        }
    }
    std::fprintf(stderr, "rt: thread %s: %s %s\n", label, affinity.c_str(), scheduler.c_str());
}

bool try_mlockall() {
    return ::mlockall(MCL_CURRENT | MCL_FUTURE) == 0;
}

struct FrameSlot {
    std::vector<std::uint8_t> data;
    int width = 0;
    int height = 0;
};

struct FrameView {
    std::uint64_t seq = 0;
    std::uint64_t ts_capture_ns = 0;
    int width = 0;
    int height = 0;
    const std::uint8_t* data = nullptr;
};

struct FaultState {
    std::mutex mutex;
    std::optional<nlohmann::json> camera_request;
    std::atomic<std::int64_t> writer_stall_until_ns{0};

    void submit_camera(const nlohmann::json& command) {
        std::lock_guard<std::mutex> guard(mutex);
        camera_request = command;
    }

    std::optional<nlohmann::json> take_camera() {
        std::lock_guard<std::mutex> guard(mutex);
        auto request = camera_request;
        camera_request.reset();
        return request;
    }
};

void fault_control_loop(const std::string& path, FaultState& state, std::atomic<bool>& stop) {
    configure_thread(0, 0, "fault-control");
    std::string last_id;
    try {
        if (std::filesystem::exists(path)) {
            std::ifstream input(path);
            nlohmann::json existing;
            input >> existing;
            if (existing.is_object() && existing.contains("id")) {
                last_id = existing["id"].get<std::string>();
            }
        }
    } catch (...) {
    }
    while (!stop.load(std::memory_order_acquire)) {
        try {
            if (std::filesystem::exists(path)) {
                std::ifstream input(path);
                nlohmann::json command;
                input >> command;
                if (command.is_object()) {
                    const std::string command_id =
                        command.contains("id") && command["id"].is_string()
                            ? command["id"].get<std::string>()
                            : "";
                    if (command_id != last_id) {
                        last_id = command_id;
                        const std::string kind = command.value("kind", "");
                        if (kind == "camera_loss" || kind == "camera_timeout") {
                            state.submit_camera(command);
                            std::fprintf(stderr, "rt: FAULT queued %s id=%s\n", kind.c_str(),
                                         command_id.c_str());
                        } else if (kind == "writer_stall") {
                            const double duration_ms = command.value("duration_ms", 3000.0);
                            const auto until = static_cast<std::int64_t>(monotonic_ns()) +
                                               static_cast<std::int64_t>(duration_ms * 1e6);
                            state.writer_stall_until_ns.store(until, std::memory_order_relaxed);
                            std::fprintf(stderr,
                                         "rt: FAULT writer_stall duration_ms=%.0f id=%s\n",
                                         duration_ms, command_id.c_str());
                        } else {
                            std::fprintf(stderr, "rt: FAULT tidak dikenal: %s\n", kind.c_str());
                        }
                    }
                }
            }
        } catch (...) {
        }
        wait_stop_ms(stop, 250);
    }
}

struct RunStats {
    std::atomic<std::uint64_t> last_capture_ns{0};
    std::atomic<std::uint64_t> captured_seq{0};
    std::atomic<std::uint64_t> processed{0};
    std::atomic<double> exposure_us{0.0};
    std::atomic<int> gain{0};
};

struct DetectConfig {
    DetectParams params;
};

class PipelineBuffers {
  public:
    cv::Mat gray;
    DetectBuffers detect;
};

}  // namespace

int run_rt(int argc, char** argv, const std::string& config_path, const std::string& data_dir_arg,
           int frames_limit, double duration_s, const std::string& result_path_arg,
           const std::string& preview_path_arg, const std::string& roi_name, int timeout_ms,
           double reconnect_delay, const std::string& fault_control_file,
           const std::string& default_result_path, const std::string& default_preview_path) {
    Config config = load_config(config_path);
    const std::string data_dir =
        data_dir_arg.empty() ? config.data.dir : data_dir_arg;
    const std::string result_path =
        result_path_arg.empty() ? default_result_path : result_path_arg;
    const std::string preview_path =
        preview_path_arg.empty() ? default_preview_path : preview_path_arg;
    const Roi roi = roi_name == "side" ? config.pipeline.roi_side : config.pipeline.roi_top;

    std::fprintf(stderr, "rt: mlockall %s\n", try_mlockall() ? "ok" : "gagal (lanjut)");
    cv::setNumThreads(1);

    ResultWriter result_writer(result_path);
    PreviewWriter preview_writer(preview_path);
    const char* capture_env = std::getenv("PALLET_SHM_CAPTURE");
    const std::string capture_path =
        (capture_env != nullptr && capture_env[0] != '\0') ? capture_env
                                                           : "/dev/shm/pallet_tilt_capture";
    CaptureControl capture_control(capture_path);
    const char* settings_env = std::getenv("PALLET_SHM_SETTINGS");
    const std::string settings_path =
        (settings_env != nullptr && settings_env[0] != '\0') ? settings_env
                                                             : "/dev/shm/pallet_tilt_settings";
    SettingsControl settings_control(settings_path);
    const std::uint64_t settings_generation =
        std::max<std::uint64_t>(settings_control.generation() + 1, monotonic_ns());
    settings_control.initialize(settings_generation);
    const std::string profile_dir =
        (std::filesystem::path(data_dir) / config.data.profile_dir).string();
    SpscRing<FrameView, 8> ring;
    WriterQueue writer_queue(config.rt.writer_queue_depth, kSensorHeight, kSensorWidth);
    Watchdog watchdog(config.rt.deadline_ms, config.rt.frame_timeout_ms);
    RunStats stats;
    LogWriter log_writer(config, data_dir, preview_writer, writer_queue, &capture_control);
    std::optional<FaultState> fault_state;
    if (!fault_control_file.empty()) {
        fault_state.emplace();
        log_writer.set_writer_stall(&fault_state->writer_stall_until_ns);
    }
    std::atomic<std::uint64_t> ring_dropped{0};
    std::atomic<bool> stop{false};
    g_stop.store(false, std::memory_order_release);
    std::signal(SIGTERM, handle_signal);
    std::signal(SIGINT, handle_signal);

    auto stop_requested = [&]() {
        return stop.load(std::memory_order_acquire) || g_stop.load(std::memory_order_acquire);
    };
    auto publish_health = [&]() {
        result_writer.write_health(watchdog.state_code(),
                                   ring_dropped.load(std::memory_order_relaxed),
                                   watchdog.deadline_misses(),
                                   writer_queue.dropped(),
                                   static_cast<std::uint32_t>(ring.depth()),
                                   static_cast<std::uint32_t>(writer_queue.depth()));
    };

    result_writer.write_health(kResultStateRunning, 0, 0, 0, 0, 0);
    std::fprintf(stderr,
                 "rt: start result=%s preview=%s capture=%s data=%s frames=%d duration_s=%.1f "
                 "deadline_ms=%.1f ring_depth=%d writer_queue_depth=%d\n",
                 result_path.c_str(), preview_path.c_str(), capture_path.c_str(),
                 data_dir.c_str(), frames_limit,
                 duration_s, config.rt.deadline_ms, config.rt.ring_depth,
                 config.rt.writer_queue_depth);
    std::fprintf(stderr, "rt: settings mailbox=%s generation=%llu profile_dir=%s\n",
                 settings_path.c_str(),
                 static_cast<unsigned long long>(settings_generation), profile_dir.c_str());

    std::vector<FrameSlot> slots(kCaptureSlotCount);
    for (auto& slot : slots) {
        slot.data.resize(static_cast<std::size_t>(kSensorWidth) * kSensorHeight);
    }

    std::uint64_t last_settings_request_id = 0;

    auto capture_loop = [&]() {
        configure_thread(config.rt.cpu_capture, 90, "capture");
        Camera camera;
        std::uint64_t seq = 0;
        while (!stop_requested()) {
            reject_pending_settings_request(settings_control, settings_generation,
                                            last_settings_request_id);
            try {
                camera.open(config.camera, profile_dir);
                stats.exposure_us.store(camera.exposure_us(), std::memory_order_relaxed);
                stats.gain.store(camera.gain_raw(), std::memory_order_relaxed);
                SettingsNodeBackend* settings_backend = camera.settings_nodes();
                SettingsSnapshotCache settings_snapshot{};
                int stats_refresh_countdown = 0;
                if (settings_backend != nullptr) {
                    rebuild_settings_snapshot(settings_control, *settings_backend,
                                              camera.device_info(), settings_generation,
                                              monotonic_ns(), settings_snapshot);
                }
                std::fprintf(stderr,
                             "rt: camera ready exposure_us=%.1f gain=%d trigger=%s/%s\n",
                             camera.exposure_us(), camera.gain_raw(),
                             config.camera.trigger.mode.c_str(),
                             config.camera.trigger.source.c_str());
                camera.trigger();
                std::size_t slot_index = 0;
                FrameSlot* current = &slots[slot_index];
                int width = 0;
                int height = 0;
                camera.retrieve(current->data.data(), current->data.size(), timeout_ms, width,
                                height);
                current->width = width;
                current->height = height;
                std::uint64_t ts_capture_ns = monotonic_ns();
                while (!stop_requested()) {
                    ++seq;
                    stats.captured_seq.store(seq, std::memory_order_relaxed);
                    stats.last_capture_ns.store(ts_capture_ns, std::memory_order_relaxed);
                    FrameView view{seq, ts_capture_ns, current->width, current->height,
                                   current->data.data()};
                    if (ring.depth() >= static_cast<std::size_t>(config.rt.ring_depth) ||
                        !ring.push(view)) {
                        ring_dropped.fetch_add(1, std::memory_order_relaxed);
                    }
                    if (fault_state.has_value()) {
                        auto request = fault_state->take_camera();
                        if (request.has_value()) {
                            const std::string kind = request->value("kind", "");
                            if (kind == "camera_loss") {
                                const double duration_ms =
                                    std::max(0.0, request->value("duration_ms", 3000.0));
                                std::fprintf(stderr,
                                             "rt: FAULT camera_loss frame=%llu duration_ms=%.0f\n",
                                             static_cast<unsigned long long>(seq), duration_ms);
                                camera.close();
                                wait_stop_ms(stop, static_cast<int>(duration_ms));
                                throw CameraError("simulated camera loss");
                            }
                            if (kind == "camera_timeout") {
                                const int timeout =
                                    request->value("timeout_ms", timeout_ms);
                                std::fprintf(stderr,
                                             "rt: FAULT camera_timeout frame=%llu timeout_ms=%d\n",
                                             static_cast<unsigned long long>(seq), timeout);
                                int unused_w = 0;
                                int unused_h = 0;
                                camera.retrieve(current->data.data(), current->data.size(),
                                                timeout, unused_w, unused_h);
                                throw CameraError("simulated camera timeout returned frame");
                            }
                            std::fprintf(stderr, "rt: FAULT tidak dikenal: %s\n", kind.c_str());
                        }
                    }
                    if (settings_backend != nullptr) {
                        const SettingsRequestResult settings_result = handle_settings_request(
                            settings_control, *settings_backend, settings_generation,
                            config.camera.fps_cap, last_settings_request_id, settings_snapshot);
                        if (settings_result == SettingsRequestResult::kApplied) {
                            double actual_exposure = 0.0;
                            if (settings_backend->read_double("ExposureTimeAbs", actual_exposure)) {
                                stats.exposure_us.store(actual_exposure,
                                                        std::memory_order_relaxed);
                            }
                            std::int64_t actual_gain = 0;
                            if (settings_backend->read_int("GainRaw", actual_gain)) {
                                stats.gain.store(static_cast<int>(actual_gain),
                                                 std::memory_order_relaxed);
                            }
                            stats_refresh_countdown = 2;
                        } else if (stats_refresh_countdown > 0) {
                            --stats_refresh_countdown;
                            if (stats_refresh_countdown == 0) {
                                refresh_settings_frame_stats(settings_control, *settings_backend,
                                                             settings_generation, monotonic_ns(),
                                                             settings_snapshot);
                            }
                        }
                    }
                    camera.trigger();
                    slot_index = (slot_index + 1) % kCaptureSlotCount;
                    FrameSlot* next = &slots[slot_index];
                    camera.retrieve(next->data.data(), next->data.size(), timeout_ms, width, height);
                    next->width = width;
                    next->height = height;
                    current = next;
                    ts_capture_ns = monotonic_ns();
                }
            } catch (const CameraTimeout& exc) {
                std::fprintf(stderr, "rt: camera error: %s; reconnect in %.1fs\n", exc.what(),
                             reconnect_delay);
            } catch (const CameraError& exc) {
                std::fprintf(stderr, "rt: camera error: %s; reconnect in %.1fs\n", exc.what(),
                             reconnect_delay);
            } catch (const std::exception& exc) {
                std::fprintf(stderr, "rt: camera error tak terduga: %s; reconnect in %.1fs\n",
                             exc.what(), reconnect_delay);
            }
            camera.close();
            const auto reconnect_until =
                std::chrono::steady_clock::now() +
                std::chrono::milliseconds(
                    static_cast<int>(std::max(0.1, reconnect_delay) * 1000.0));
            while (!stop_requested() && std::chrono::steady_clock::now() < reconnect_until) {
                reject_pending_settings_request(settings_control, settings_generation,
                                                last_settings_request_id);
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            }
        }
        camera.close();
    };

    std::uint64_t last_capture_request_id = 0;

    auto geometry_loop = [&]() {
        configure_thread(config.rt.cpu_geometry, 80, "geometry");
        PipelineBuffers buffers;
        while (!stop_requested()) {
            FrameView view;
            if (!ring.pop(view)) {
                std::this_thread::sleep_for(std::chrono::microseconds(200));
                continue;
            }
            const auto start = std::chrono::steady_clock::now();
            (void)start;
            cv::Mat raw(view.height, view.width, CV_8UC1,
                        const_cast<std::uint8_t*>(view.data));
            const cv::Mat roi_frame = crop_roi(raw, roi);
            to_gray(roi_frame, config.camera.pixel_format, buffers.gray);
            const cv::Mat& gray = buffers.gray;

            const TiltResult tilt = detect_tilt(gray, DetectParams{}, buffers.detect);
            const ObjectResult object = detect_object(gray, DetectParams{}, buffers.detect);
            std::optional<double> tilt_opt;
            if (tilt.has_tilt) {
                tilt_opt = tilt.tilt_deg;
            }
            std::optional<std::pair<double, double>> offset_opt;
            double offset_x = std::numeric_limits<double>::quiet_NaN();
            double offset_y = std::numeric_limits<double>::quiet_NaN();
            if (object.has_object) {
                const auto reference = default_reference_center(roi);
                const auto offset = measure_offset(object.center_x, object.center_y, reference);
                offset_opt = offset;
                offset_x = offset.first;
                offset_y = offset.second;
            }
            Decision decision = evaluate(tilt_opt, offset_opt, config.pipeline);
            const std::uint64_t ts_decision_ns = monotonic_ns();
            const double latency_ms =
                static_cast<double>(ts_decision_ns - view.ts_capture_ns) / 1e6;
            const bool deadline_ok = watchdog.check_latency(latency_ms, ts_decision_ns);
            const bool failsafe = !deadline_ok;
            std::uint16_t reason = failsafe ? kReasonFailsafe
                                            : reason_code(decision, config.pipeline);
            int verdict = failsafe ? static_cast<int>(Verdict::kFailsafe)
                                   : static_cast<int>(decision.verdict);
            const float tilt_value = failsafe
                                         ? std::numeric_limits<float>::quiet_NaN()
                                         : (tilt.has_tilt ? static_cast<float>(tilt.tilt_deg)
                                                          : std::numeric_limits<float>::quiet_NaN());
            const float ox = failsafe ? std::numeric_limits<float>::quiet_NaN()
                                      : static_cast<float>(offset_x);
            const float oy = failsafe ? std::numeric_limits<float>::quiet_NaN()
                                      : static_cast<float>(offset_y);

            FrameResultV1 result{};
            result.version = kFrameResultVersion;
            result.seq = view.seq;
            result.ts_capture_ns = view.ts_capture_ns;
            result.ts_decision_ns = ts_decision_ns;
            result.tilt_deg = tilt_value;
            result.offset_x_px = ox;
            result.offset_y_px = oy;
            result.verdict = static_cast<std::uint8_t>(verdict);
            result.reason = reason;
            result.latency_ms = static_cast<float>(latency_ms);
            result_writer.write_result(result);

            bool dropped = false;
            std::uint64_t dropped_capture_request = 0;
            WriterJob* job = writer_queue.acquire(dropped, &dropped_capture_request);
            if (dropped_capture_request != 0) {
                capture_control.write_ack(dropped_capture_request, false, "");
            }
            if (job != nullptr) {
                bool capture_enqueued = false;
                const std::uint64_t capture_request = capture_control.request_id();
                if (capture_request != 0 && capture_request != last_capture_request_id) {
                    job->capture_request_id = capture_request;
                    capture_enqueued = true;
                }
                job->seq = view.seq;
                job->ts_capture_ns = view.ts_capture_ns;
                job->ts_decision_ns = ts_decision_ns;
                job->latency_ms = latency_ms;
                job->verdict = verdict;
                job->reason = reason;
                const char* reason_text =
                    failsafe ? "fail-safe deadline" : decision.reason.data();
                std::snprintf(job->reason_text.data(), job->reason_text.size(), "%s",
                              reason_text);
                job->has_tilt = tilt.has_tilt && !failsafe;
                job->tilt_deg = tilt.has_tilt ? tilt.tilt_deg : 0.0;
                job->has_offset = object.has_object && !failsafe;
                job->offset_x_px = offset_x;
                job->offset_y_px = offset_y;
                job->line_count =
                    std::min(tilt.num_lines, static_cast<int>(job->lines.size()));
                for (int i = 0; i < job->line_count; ++i) {
                    job->lines[static_cast<std::size_t>(i)] =
                        tilt.lines[static_cast<std::size_t>(i)];
                }
                job->has_bbox = object.has_object;
                if (object.has_object) {
                    job->bbox[0] = object.center_x;
                    job->bbox[1] = object.center_y;
                    job->bbox[2] = object.width;
                    job->bbox[3] = object.height;
                    job->bbox[4] = object.angle_deg;
                }
                raw.copyTo(job->frame);
                const char* state_name = watchdog.state_code() == kResultStateDegraded
                                             ? "DEGRADED"
                                             : "RUNNING";
                std::snprintf(job->state.data(), job->state.size(), "%s", state_name);
                job->exposure_us = stats.exposure_us.load(std::memory_order_relaxed);
                job->gain = stats.gain.load(std::memory_order_relaxed);
                job->roi = roi;
                writer_queue.publish(job);
                if (capture_enqueued) {
                    last_capture_request_id = capture_request;
                }
            } else {
                dropped = true;
            }
            int processed = static_cast<int>(stats.processed.fetch_add(1) + 1);
            publish_health();
            if (frames_limit > 0 && processed >= frames_limit) {
                stop.store(true, std::memory_order_release);
                break;
            }
        }
    };

    auto watchdog_loop = [&]() {
        configure_thread(0, 0, "watchdog");
        while (!stop_requested()) {
            const std::uint64_t now = monotonic_ns();
            const std::uint64_t last_capture =
                stats.last_capture_ns.load(std::memory_order_relaxed);
            const bool was_degraded = watchdog.degraded();
            (void)watchdog.check_stale(now, last_capture);
            preview_writer.touch_heartbeat();
            publish_health();
            if (watchdog.degraded() && !was_degraded) {
                std::fprintf(stderr, "rt: watchdog DEGRADED (%s)\n",
                             watchdog.reason().c_str());
            } else if (!watchdog.degraded() && was_degraded) {
                std::fprintf(stderr, "rt: watchdog pulih ke RUNNING\n");
            }
            wait_stop_ms(stop, 100);
        }
    };

    log_writer.start();
    std::thread capture_thread(capture_loop);
    std::thread geometry_thread(geometry_loop);
    std::thread watchdog_thread(watchdog_loop);
    std::thread fault_thread;
    if (fault_state.has_value() && !fault_control_file.empty()) {
        std::fprintf(stderr, "rt: fault control file %s\n", fault_control_file.c_str());
        fault_thread = std::thread([&] {
            fault_control_loop(fault_control_file, *fault_state, stop);
        });
    }

    const auto deadline =
        std::chrono::steady_clock::now() +
        (duration_s > 0.0 ? std::chrono::duration<double>(duration_s)
                          : std::chrono::duration<double>(1e12));
    if (frames_limit <= 0 && duration_s > 0.0) {
        while (!stop_requested() && std::chrono::steady_clock::now() < deadline) {
            wait_stop_ms(stop, 50);
        }
    } else {
        while (!stop_requested()) {
            wait_stop_ms(stop, 50);
        }
    }
    stop.store(true, std::memory_order_release);
    if (capture_thread.joinable()) {
        capture_thread.join();
    }
    if (geometry_thread.joinable()) {
        geometry_thread.join();
    }
    if (watchdog_thread.joinable()) {
        watchdog_thread.join();
    }
    if (fault_thread.joinable()) {
        fault_thread.join();
    }
    log_writer.stop();
    publish_health();
    std::fprintf(stderr,
                 "rt: selesai captured_seq=%llu processed=%llu logged=%llu snapshots=%llu "
                 "captures=%llu ring_dropped=%llu writer_dropped=%llu deadline_misses=%llu "
                 "state=%s writer_errors=%llu\n",
                 static_cast<unsigned long long>(
                     stats.captured_seq.load(std::memory_order_relaxed)),
                 static_cast<unsigned long long>(stats.processed.load(std::memory_order_relaxed)),
                 static_cast<unsigned long long>(log_writer.logged()),
                 static_cast<unsigned long long>(log_writer.snapshots()),
                 static_cast<unsigned long long>(log_writer.captures()),
                 static_cast<unsigned long long>(ring_dropped.load(std::memory_order_relaxed)),
                 static_cast<unsigned long long>(writer_queue.dropped()),
                 static_cast<unsigned long long>(watchdog.deadline_misses()),
                 watchdog.state_name().c_str(),
                 static_cast<unsigned long long>(log_writer.errors()));
    return 0;
}

}  // namespace pallet

int main(int argc, char** argv) {
    std::string config_path;
    std::string data_dir;
    std::string result_path;
    std::string preview_path;
    std::string roi_name = "top";
    std::string fault_control_file = std::getenv("RT_FAULT_CONTROL_FILE")
                                         ? std::getenv("RT_FAULT_CONTROL_FILE")
                                         : "";
    int frames = 0;
    int timeout_ms = 1500;
    double duration_s = 0.0;
    double reconnect_delay = 2.0;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        auto next = [&](const char* name) -> std::string {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "rt: arg %s butuh nilai\n", name);
                std::exit(2);
            }
            return argv[++i];
        };
        if (arg == "--config") {
            config_path = next("--config");
        } else if (arg == "--data-dir") {
            data_dir = next("--data-dir");
        } else if (arg == "--result-path") {
            result_path = next("--result-path");
        } else if (arg == "--preview-path") {
            preview_path = next("--preview-path");
        } else if (arg == "--roi") {
            roi_name = next("--roi");
        } else if (arg == "--fault-control-file") {
            fault_control_file = next("--fault-control-file");
        } else if (arg == "--frames") {
            frames = std::stoi(next("--frames"));
        } else if (arg == "--duration-s") {
            duration_s = std::stod(next("--duration-s"));
        } else if (arg == "--timeout-ms") {
            timeout_ms = std::stoi(next("--timeout-ms"));
        } else if (arg == "--reconnect-delay") {
            reconnect_delay = std::stod(next("--reconnect-delay"));
        } else if (arg == "--help" || arg == "-h") {
            std::printf("usage: rt_core [--config PATH] [--frames N] [--duration-s S] ...\n");
            return 0;
        } else {
            std::fprintf(stderr, "rt: arg tidak dikenal: %s\n", arg.c_str());
            return 2;
        }
    }
    const std::string result_env = std::getenv("PALLET_SHM_RESULT")
                                       ? std::getenv("PALLET_SHM_RESULT")
                                       : "/dev/shm/pallet_tilt_result";
    const std::string preview_env = std::getenv("PALLET_SHM_PREVIEW")
                                        ? std::getenv("PALLET_SHM_PREVIEW")
                                        : "/dev/shm/pallet_tilt_preview";
    try {
        return pallet::run_rt(argc, argv, config_path, data_dir, frames, duration_s, result_path,
                              preview_path, roi_name, timeout_ms, reconnect_delay,
                              fault_control_file, result_env, preview_env);
    } catch (const std::exception& exc) {
        std::fprintf(stderr, "rt: config/error: %s\n", exc.what());
        return 2;
    }
}
