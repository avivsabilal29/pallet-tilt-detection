#include <opencv2/core.hpp>

#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "camera.hpp"
#include "config.hpp"

int main(int argc, char** argv) {
    std::string config_path;
    bool quick = false;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        if (arg == "--config" && i + 1 < argc) {
            config_path = argv[++i];
        } else if (arg == "--quick") {
            quick = true;
        } else if (arg == "--help" || arg == "-h") {
            std::printf("usage: probe [--config PATH] [--quick]\n");
            return 0;
        } else {
            std::fprintf(stderr, "probe: arg tidak dikenal: %s\n", arg.c_str());
            return 2;
        }
    }
    try {
        const pallet::Config config = pallet::load_config(config_path);
        const auto devices = pallet::Camera::enumerate();
        std::printf("devices: [");
        for (std::size_t i = 0; i < devices.size(); ++i) {
            std::printf("%s('%s','%s','%s')", i == 0 ? "" : ", ", devices[i].model.c_str(),
                        devices[i].ip.c_str(), devices[i].serial.c_str());
        }
        std::printf("]\n");
        if (quick) {
            return devices.empty() ? 1 : 0;
        }
        if (devices.empty()) {
            return 1;
        }
        pallet::Camera camera;
        camera.open(config.camera);
        camera.trigger();
        std::vector<std::uint8_t> buffer(1920 * 1200);
        int width = 0;
        int height = 0;
        camera.retrieve(buffer.data(), buffer.size(), 5000, width, height);
        const std::size_t count = static_cast<std::size_t>(width) * height;
        double sum = 0.0;
        for (std::size_t i = 0; i < count; ++i) {
            sum += buffer[i];
        }
        const double mean = count == 0 ? 0.0 : sum / static_cast<double>(count);
        std::printf("frame: %dx%d uint8 mean %.2f exposure_us=%.1f gain=%d\n", width, height,
                    mean, camera.exposure_us(), camera.gain_raw());
        camera.close();
        return 0;
    } catch (const std::exception& exc) {
        std::fprintf(stderr, "probe error: %s\n", exc.what());
        return 1;
    }
}
