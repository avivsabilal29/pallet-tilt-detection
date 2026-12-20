#pragma once

#include <opencv2/core.hpp>
#include <opencv2/imgproc.hpp>

#include <string>

#include "config.hpp"

namespace pallet {

cv::Mat crop_roi(const cv::Mat& frame, const Roi& roi);
void to_gray(const cv::Mat& frame, const std::string& pixel_format, cv::Mat& out);
void to_bgr(const cv::Mat& frame, const std::string& pixel_format, cv::Mat& out);
void threshold_mask(const cv::Mat& gray, int threshold, const cv::Mat& close_kernel,
                    const cv::Mat& open_kernel, cv::Mat& out);

}  // namespace pallet
