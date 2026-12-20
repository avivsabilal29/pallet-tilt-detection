#include <gtest/gtest.h>
#include <opencv2/imgproc.hpp>

#include <cmath>

#include "detect.hpp"
#include "geometry.hpp"
#include "preprocess.hpp"

namespace {

constexpr int kW = 1920;
constexpr int kH = 1200;
constexpr double kGtTilt = 2.8;
constexpr double kGtOffset = 40.0;

cv::Point2d rotate_point(const cv::Point2d& point, const cv::Point2d& center, double angle_rad) {
    const double x = point.x - center.x;
    const double y = point.y - center.y;
    const double ca = std::cos(angle_rad);
    const double sa = std::sin(angle_rad);
    return {center.x + ca * x - sa * y, center.y + sa * x + ca * y};
}

cv::Mat make_synthetic(double tilt_deg = kGtTilt, double offset_px = kGtOffset) {
    cv::Mat image(kH, kW, CV_8UC3, cv::Scalar(45, 45, 45));
    cv::RNG rng(7);
    cv::Mat noise(kH, kW, CV_16SC3);
    cv::randu(noise, -6, 7);
    cv::Mat image16;
    image.convertTo(image16, CV_16SC3);
    image16 += noise;
    image16.convertTo(image, CV_8UC3);

    const cv::Point2d center(kW / 2.0 + offset_px, kH / 2.0);
    const double angle = tilt_deg * CV_PI / 180.0;
    const double stack_w = 760.0;
    const double pallet_h = 170.0;
    const int n_pallets = 3;
    const double layer_gap = 12.0;

    for (int layer = 0; layer < n_pallets; ++layer) {
        const double ly = center.y + (layer - (n_pallets - 1) / 2.0) * (pallet_h + layer_gap);
        cv::RotatedRect rect(cv::Point2f(static_cast<float>(center.x), static_cast<float>(ly)),
                             cv::Size2f(static_cast<float>(stack_w), static_cast<float>(pallet_h)),
                             static_cast<float>(tilt_deg));
        cv::Point2f points[4];
        rect.points(points);
        std::vector<cv::Point> polygon;
        for (const auto& point : points) {
            polygon.emplace_back(cv::Point(static_cast<int>(std::lround(point.x)),
                                           static_cast<int>(std::lround(point.y))));
        }
        cv::fillConvexPoly(image, polygon, cv::Scalar(150, 150, 150));
        cv::polylines(image, polygon, true, cv::Scalar(235, 235, 235), 3);

        for (int k = 1; k <= 5; ++k) {
            const double x = center.x - stack_w / 2.0 + k * stack_w / 6.0;
            const cv::Point2d p1(x, ly - pallet_h / 2.0 + 12.0);
            const cv::Point2d p2(x, ly + pallet_h / 2.0 - 12.0);
            const cv::Point2d rp1 = rotate_point(p1, {center.x, ly}, angle);
            const cv::Point2d rp2 = rotate_point(p2, {center.x, ly}, angle);
            cv::line(image, cv::Point(static_cast<int>(std::lround(rp1.x)), static_cast<int>(std::lround(rp1.y))),
                     cv::Point(static_cast<int>(std::lround(rp2.x)), static_cast<int>(std::lround(rp2.y))),
                     cv::Scalar(215, 215, 215), 4);
        }
    }
    cv::rectangle(image, cv::Rect(40, 900, 260, 250), cv::Scalar(90, 90, 90), 3);
    cv::line(image, cv::Point(1550, 120), cv::Point(1850, 180), cv::Scalar(200, 200, 200), 4);
    return image;
}

}  // namespace

TEST(GeometryTest, NormalizeAngleWrapsToHalfOpenRange) {
    EXPECT_NEAR(pallet::normalize_angle_deg(91.0), -89.0, 1e-9);
    EXPECT_NEAR(pallet::normalize_angle_deg(-90.0), 90.0, 1e-9);
    EXPECT_NEAR(pallet::normalize_angle_deg(180.0), 0.0, 1e-9);
    EXPECT_NEAR(pallet::normalize_angle_deg(270.0), 90.0, 1e-9);
}

TEST(GeometryTest, MedianAndOffset) {
    const double values[] = {2.0, 2.5, 3.0};
    EXPECT_NEAR(pallet::median_angles(values, 3), 2.5, 1e-9);
    EXPECT_TRUE(std::isnan(pallet::median_angles(nullptr, 0)));
    const pallet::Roi roi{0, 0, kW, kH};
    const auto reference = pallet::default_reference_center(roi);
    EXPECT_NEAR(reference.first, 960.0, 1e-9);
    EXPECT_NEAR(reference.second, 600.0, 1e-9);
    const auto offset = pallet::measure_offset(1000.0, 600.0, reference);
    EXPECT_NEAR(offset.first, 40.0, 1e-9);
    EXPECT_NEAR(pallet::px_to_mm(100.0, 2.0), 50.0, 1e-9);
}

TEST(GeometryTest, SyntheticTiltAndOffsetMatchPythonReference) {
    const cv::Mat image = make_synthetic();
    cv::Mat gray;
    pallet::to_gray(image, "BGR8", gray);
    pallet::DetectBuffers buffers;
    const pallet::DetectParams params;

    const pallet::TiltResult tilt = pallet::detect_tilt(gray, params, buffers);
    ASSERT_TRUE(tilt.has_tilt);
    EXPECT_GE(tilt.num_lines, 10);
    EXPECT_NEAR(tilt.tilt_deg, kGtTilt, 0.3);

    const pallet::ObjectResult object = pallet::detect_object(gray, params, buffers);
    ASSERT_TRUE(object.has_object);
    const auto reference = pallet::default_reference_center(pallet::Roi{0, 0, kW, kH});
    const auto offset = pallet::measure_offset(object.center_x, object.center_y, reference);
    EXPECT_NEAR(offset.first, kGtOffset, 1.0);
    EXPECT_NEAR(offset.second, 0.0, 1.0);
}

TEST(GeometryTest, BlankFrameHasNoDetection) {
    const cv::Mat blank = cv::Mat::zeros(kH, kW, CV_8UC1);
    pallet::DetectBuffers buffers;
    const pallet::TiltResult tilt = pallet::detect_tilt(blank, pallet::DetectParams{}, buffers);
    EXPECT_FALSE(tilt.has_tilt);
    EXPECT_EQ(tilt.num_lines, 0);
    const pallet::ObjectResult object = pallet::detect_object(blank, pallet::DetectParams{}, buffers);
    EXPECT_FALSE(object.has_object);
}

TEST(GeometryTest, RoiCropAndBayerConversion) {
    const cv::Mat frame = cv::Mat::zeros(kH, kW, CV_8UC3);
    const cv::Mat cropped = pallet::crop_roi(frame, pallet::Roi{10, 20, 100, 50});
    EXPECT_EQ(cropped.rows, 50);
    EXPECT_EQ(cropped.cols, 100);
    EXPECT_THROW(pallet::crop_roi(frame, pallet::Roi{-1, 0, 10, 10}), std::invalid_argument);

    const cv::Mat bayer = cv::Mat::zeros(kH, kW, CV_8UC1);
    cv::Mat bgr;
    pallet::to_bgr(bayer, "BayerRG8", bgr);
    EXPECT_EQ(bgr.channels(), 3);
    cv::Mat gray;
    pallet::to_gray(bayer, "BayerRG8", gray);
    EXPECT_EQ(gray.rows, kH);
    EXPECT_EQ(gray.cols, kW);
    cv::Mat mono;
    pallet::to_gray(bayer, "Mono8", mono);
    EXPECT_EQ(mono.data, bayer.data);
}
