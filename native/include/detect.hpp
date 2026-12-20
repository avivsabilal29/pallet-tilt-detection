#pragma once

#include <opencv2/core.hpp>

#include <array>
#include <vector>

namespace pallet {

struct Line {
    int x1 = 0;
    int y1 = 0;
    int x2 = 0;
    int y2 = 0;
};

struct TiltResult {
    bool has_tilt = false;
    double tilt_deg = 0.0;
    int num_lines = 0;
    std::array<Line, 256> lines{};
};

struct ObjectResult {
    bool has_object = false;
    double center_x = 0.0;
    double center_y = 0.0;
    double width = 0.0;
    double height = 0.0;
    double angle_deg = 0.0;
};

struct DetectBuffers {
    cv::Mat blur;
    cv::Mat edges;
    cv::Mat mask;
    cv::Mat close_kernel;
    cv::Mat open_kernel;
    std::vector<cv::Vec4i> hough_lines;
    std::array<double, 256> angles{};
    std::vector<std::vector<cv::Point>> contours;
    std::vector<cv::Vec4i> hierarchy;

    DetectBuffers();
};

struct DetectParams {
    int canny_low = 50;
    int canny_high = 150;
    int hough_threshold = 120;
    int min_line_length = 260;
    int max_line_gap = 25;
    double max_abs_angle = 20.0;
    int object_threshold = 110;
    int close_ksize = 25;
    int open_ksize = 15;
};

TiltResult detect_tilt(const cv::Mat& gray, const DetectParams& params, DetectBuffers& buffers);
ObjectResult detect_object(const cv::Mat& gray, const DetectParams& params, DetectBuffers& buffers);

}  // namespace pallet
