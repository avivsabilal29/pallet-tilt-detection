#include "decision.hpp"

#include <cmath>
#include <cstdio>
#include <cstring>

namespace pallet {
namespace {

void append_reason(std::array<char, 192>& reason, const char* text, bool& have_reason) {
    const std::size_t used = std::strlen(reason.data());
    if (used >= reason.size() - 1) {
        return;
    }
    const int written = std::snprintf(reason.data() + used, reason.size() - used, "%s%s",
                                      have_reason ? "; " : "", text);
    if (written > 0) {
        have_reason = true;
    }
}

}  // namespace

const char* verdict_name(Verdict verdict) {
    switch (verdict) {
        case Verdict::kOk:
            return "OK";
        case Verdict::kNg:
            return "NG";
        case Verdict::kNoDetection:
            return "NO_DETECTION";
        case Verdict::kFailsafe:
            return "FAILSAFE";
    }
    return "UNKNOWN";
}

Decision evaluate(const std::optional<double>& tilt_deg,
                  const std::optional<std::pair<double, double>>& offset,
                  const PipelineConfig& thresholds,
                  bool failsafe) {
    Decision decision;
    if (failsafe) {
        decision.verdict = Verdict::kFailsafe;
        decision.result = "FAILSAFE";
        std::snprintf(decision.reason.data(), decision.reason.size(), "fail-safe aktif");
        return decision;
    }

    if (!tilt_deg.has_value() || !offset.has_value()) {
        decision.verdict = Verdict::kNoDetection;
        decision.result = "NO_DETECTION";
        std::snprintf(decision.reason.data(), decision.reason.size(), "geometri tidak terdeteksi");
        return decision;
    }

    decision.has_tilt = true;
    decision.tilt_deg = *tilt_deg;
    decision.has_offset = true;
    decision.offset_x_px = offset->first;
    decision.offset_y_px = offset->second;

    bool have_reason = false;
    char text[64];
    if (std::fabs(decision.tilt_deg) > thresholds.max_tilt_deg) {
        std::snprintf(text, sizeof(text), "tilt %.2f deg > %.2f", decision.tilt_deg,
                      thresholds.max_tilt_deg);
        append_reason(decision.reason, text, have_reason);
    }
    if (std::fabs(decision.offset_x_px) > thresholds.max_offset_px) {
        std::snprintf(text, sizeof(text), "offset_x %.1f px > %.1f", decision.offset_x_px,
                      thresholds.max_offset_px);
        append_reason(decision.reason, text, have_reason);
    }
    if (std::fabs(decision.offset_y_px) > thresholds.max_offset_px) {
        std::snprintf(text, sizeof(text), "offset_y %.1f px > %.1f", decision.offset_y_px,
                      thresholds.max_offset_px);
        append_reason(decision.reason, text, have_reason);
    }
    if (have_reason) {
        decision.verdict = Verdict::kNg;
        decision.result = "NG";
        return decision;
    }
    decision.verdict = Verdict::kOk;
    decision.result = "OK";
    std::snprintf(decision.reason.data(), decision.reason.size(), "dalam batas");
    return decision;
}

std::uint16_t reason_code(const Decision& decision, const PipelineConfig& thresholds) {
    if (decision.verdict == Verdict::kFailsafe) {
        return kReasonFailsafe;
    }
    if (decision.verdict == Verdict::kNoDetection) {
        return kReasonNoDetection;
    }
    if (decision.verdict != Verdict::kNg) {
        return kReasonNone;
    }
    std::uint16_t code = 0;
    if (decision.has_tilt && std::fabs(decision.tilt_deg) > thresholds.max_tilt_deg) {
        code |= kReasonTilt;
    }
    if (decision.has_offset && std::fabs(decision.offset_x_px) > thresholds.max_offset_px) {
        code |= kReasonOffsetX;
    }
    if (decision.has_offset && std::fabs(decision.offset_y_px) > thresholds.max_offset_px) {
        code |= kReasonOffsetY;
    }
    return code;
}

}  // namespace pallet
