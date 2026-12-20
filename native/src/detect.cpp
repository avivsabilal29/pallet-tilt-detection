#include "detect.hpp"

#include <opencv2/imgproc.hpp>

#include <algorithm>
#include <cmath>
#include <limits>

#include "geometry.hpp"
#include "preprocess.hpp"

namespace pallet {

DetectBuffers::DetectBuffers() {
    hough_lines.reserve(512);
    contours.reserve(64);
    close_kernel = cv::Mat::ones(25, 25, CV_8UC1) * 255;
    open_kernel = cv::Mat::ones(15, 15, CV_8UC1) * 255;
}

TiltResult detect_tilt(const cv::Mat& gray, const DetectParams& params, DetectBuffers& buffers) {
    TiltResult result;
    cv::GaussianBlur(gray, buffers.blur, cv::Size(5, 5), 1.2);
    cv::Canny(buffers.blur, buffers.edges, params.canny_low, params.canny_high);
    buffers.hough_lines.clear();
    cv::HoughLinesP(buffers.edges, buffers.hough_lines, 1.0, CV_PI / 180.0, params.hough_threshold,
                    params.min_line_length, params.max_line_gap);
    std::size_t kept = 0;
    for (const cv::Vec4i& line : buffers.hough_lines) {
        const int x1 = line[0];
        const int y1 = line[1];
        const int x2 = line[2];
        const int y2 = line[3];
        const double angle = normalize_angle_deg(
            std::atan2(static_cast<double>(y2 - y1), static_cast<double>(x2 - x1)) * 180.0 / CV_PI);
        if (std::fabs(angle) <= params.max_abs_angle) {
            if (kept < result.lines.size()) {
                result.lines[kept] = Line{x1, y1, x2, y2};
                buffers.angles[kept] = angle;
            }
            ++kept;
        }
    }
    const std::size_t usable = std::min<std::size_t>(kept, result.lines.size());
    if (usable == 0) {
        return result;
    }
    result.has_tilt = true;
    result.tilt_deg = median_angles(buffers.angles.data(), usable);
    result.num_lines = static_cast<int>(kept);
    return result;
}

ObjectResult detect_object(const cv::Mat& gray, const DetectParams& params, DetectBuffers& buffers) {
    ObjectResult result;
    if (buffers.close_kernel.rows != params.close_ksize ||
        buffers.open_kernel.rows != params.open_ksize) {
        buffers.close_kernel = cv::Mat::ones(params.close_ksize, params.close_ksize, CV_8UC1) * 255;
        buffers.open_kernel = cv::Mat::ones(params.open_ksize, params.open_ksize, CV_8UC1) * 255;
    }
    threshold_mask(gray, params.object_threshold, buffers.close_kernel, buffers.open_kernel,
                   buffers.mask);
    buffers.contours.clear();
    buffers.hierarchy.clear();
    cv::findContours(buffers.mask, buffers.contours, buffers.hierarchy, cv::RETR_EXTERNAL,
                     cv::CHAIN_APPROX_SIMPLE);
    if (buffers.contours.empty()) {
        return result;
    }
    double best_area = 0.0;
    std::size_t best = 0;
    for (std::size_t i = 0; i < buffers.contours.size(); ++i) {
        const double area = cv::contourArea(buffers.contours[i]);
        if (area > best_area) {
            best_area = area;
            best = i;
        }
    }
    if (best_area <= 0.0) {
        return result;
    }
    const cv::RotatedRect rect = cv::minAreaRect(buffers.contours[best]);
    result.has_object = true;
    result.center_x = rect.center.x;
    result.center_y = rect.center.y;
    result.width = rect.size.width;
    result.height = rect.size.height;
    result.angle_deg = rect.angle;
    return result;
}

}  // namespace pallet
