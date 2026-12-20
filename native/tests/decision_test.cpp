#include <gtest/gtest.h>

#include <cmath>

#include "decision.hpp"

namespace {

pallet::PipelineConfig thresholds() {
    pallet::PipelineConfig cfg;
    cfg.max_tilt_deg = 1.0;
    cfg.max_offset_px = 20.0;
    return cfg;
}

}  // namespace

TEST(DecisionTest, OkWithinThresholds) {
    const auto decision = pallet::evaluate(0.5, std::make_pair(10.0, -5.0), thresholds());
    EXPECT_EQ(decision.verdict, pallet::Verdict::kOk);
    EXPECT_STREQ(decision.result, "OK");
    EXPECT_TRUE(decision.has_tilt);
    EXPECT_NEAR(decision.tilt_deg, 0.5, 1e-9);
    EXPECT_NEAR(decision.offset_x_px, 10.0, 1e-9);
    EXPECT_NEAR(decision.offset_y_px, -5.0, 1e-9);
}

TEST(DecisionTest, BoundaryValuesAreOk) {
    const auto decision = pallet::evaluate(1.0, std::make_pair(20.0, -20.0), thresholds());
    EXPECT_EQ(decision.verdict, pallet::Verdict::kOk);
}

TEST(DecisionTest, NgOnTiltAndOffsets) {
    EXPECT_EQ(pallet::evaluate(1.01, std::make_pair(0.0, 0.0), thresholds()).verdict,
              pallet::Verdict::kNg);
    EXPECT_EQ(pallet::evaluate(0.0, std::make_pair(20.5, 0.0), thresholds()).verdict,
              pallet::Verdict::kNg);
    EXPECT_EQ(pallet::evaluate(0.0, std::make_pair(0.0, -20.5), thresholds()).verdict,
              pallet::Verdict::kNg);
}

TEST(DecisionTest, NoDetectionAndFailsafe) {
    EXPECT_EQ(pallet::evaluate(std::nullopt, std::nullopt, thresholds()).verdict,
              pallet::Verdict::kNoDetection);
    EXPECT_EQ(pallet::evaluate(0.5, std::nullopt, thresholds()).verdict,
              pallet::Verdict::kNoDetection);
    EXPECT_EQ(pallet::evaluate(std::nullopt, std::make_pair(0.0, 0.0), thresholds()).verdict,
              pallet::Verdict::kNoDetection);
    const auto failsafe = pallet::evaluate(std::nullopt, std::nullopt, thresholds(), true);
    EXPECT_EQ(failsafe.verdict, pallet::Verdict::kFailsafe);
    EXPECT_STREQ(failsafe.result, "FAILSAFE");
}

TEST(DecisionTest, ReasonCodeMask) {
    const auto cfg = thresholds();
    EXPECT_EQ(pallet::reason_code(pallet::evaluate(0.5, std::make_pair(0.0, 0.0), cfg), cfg), 0);
    const auto ng = pallet::evaluate(2.0, std::make_pair(25.0, -30.0), cfg);
    const std::uint16_t code = pallet::reason_code(ng, cfg);
    EXPECT_TRUE(code & pallet::kReasonTilt);
    EXPECT_TRUE(code & pallet::kReasonOffsetX);
    EXPECT_TRUE(code & pallet::kReasonOffsetY);
    EXPECT_EQ(pallet::reason_code(pallet::evaluate(std::nullopt, std::nullopt, cfg), cfg),
              pallet::kReasonNoDetection);
    EXPECT_EQ(pallet::reason_code(
                  pallet::evaluate(0.0, std::make_pair(0.0, 0.0), cfg, true), cfg),
              pallet::kReasonFailsafe);
}
