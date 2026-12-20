#pragma once

#include <array>
#include <cstdint>
#include <optional>
#include <string>

#include "config.hpp"

namespace pallet {

enum class Verdict : std::uint8_t {
    kOk = 0,
    kNg = 1,
    kNoDetection = 2,
    kFailsafe = 3,
};

constexpr std::uint16_t kReasonNone = 0;
constexpr std::uint16_t kReasonTilt = 1u << 0;
constexpr std::uint16_t kReasonOffsetX = 1u << 1;
constexpr std::uint16_t kReasonOffsetY = 1u << 2;
constexpr std::uint16_t kReasonNoDetection = 1u << 3;
constexpr std::uint16_t kReasonFailsafe = 1u << 4;

struct Decision {
    Verdict verdict = Verdict::kNoDetection;
    const char* result = "NO_DETECTION";
    std::array<char, 192> reason{};
    bool has_tilt = false;
    double tilt_deg = 0.0;
    bool has_offset = false;
    double offset_x_px = 0.0;
    double offset_y_px = 0.0;
};

Decision evaluate(const std::optional<double>& tilt_deg,
                  const std::optional<std::pair<double, double>>& offset,
                  const PipelineConfig& thresholds,
                  bool failsafe = false);

std::uint16_t reason_code(const Decision& decision, const PipelineConfig& thresholds);

const char* verdict_name(Verdict verdict);

}  // namespace pallet
