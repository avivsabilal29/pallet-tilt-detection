#include "preprocess.hpp"

#include <opencv2/imgproc.hpp>

#include <stdexcept>
#include <string>

namespace pallet {

cv::Mat crop_roi(const cv::Mat& frame, const Roi& roi) {
    if (frame.dims < 2) {
        throw std::invalid_argument("frame harus 2D atau 3D");
    }
    if (roi.w <= 0 || roi.h <= 0) {
        throw std::invalid_argument("roi width/height harus > 0");
    }
    if (roi.x < 0 || roi.y < 0 || roi.x + roi.w > frame.cols || roi.y + roi.h > frame.rows) {
        throw std::invalid_argument("roi di luar frame");
    }
    return frame(cv::Rect(roi.x, roi.y, roi.w, roi.h));
}

void to_gray(const cv::Mat& frame, const std::string& pixel_format, cv::Mat& out) {
    if (pixel_format == "BayerRG8") {
        cv::cvtColor(frame, out, cv::COLOR_BayerRG2GRAY);
        return;
    }
    if (frame.channels() == 1) {
        out = frame;
        return;
    }
    if (pixel_format == "BGR" || pixel_format == "BGR8") {
        cv::cvtColor(frame, out, cv::COLOR_BGR2GRAY);
        return;
    }
    if (pixel_format == "Mono8") {
        cv::extractChannel(frame, out, 0);
        return;
    }
    throw std::invalid_argument("pixel_format tidak didukung untuk konversi gray");
}

void to_bgr(const cv::Mat& frame, const std::string& pixel_format, cv::Mat& out) {
    if (frame.channels() == 3) {
        out = frame;
        return;
    }
    if (pixel_format == "BayerRG8") {
        cv::cvtColor(frame, out, cv::COLOR_BayerRG2BGR);
        return;
    }
    cv::cvtColor(frame, out, cv::COLOR_GRAY2BGR);
}

void threshold_mask(const cv::Mat& gray, int threshold, const cv::Mat& close_kernel,
                    const cv::Mat& open_kernel, cv::Mat& out) {
    cv::threshold(gray, out, threshold, 255, cv::THRESH_BINARY);
    if (!close_kernel.empty()) {
        cv::morphologyEx(out, out, cv::MORPH_CLOSE, close_kernel);
    }
    if (!open_kernel.empty()) {
        cv::morphologyEx(out, out, cv::MORPH_OPEN, open_kernel);
    }
}

}  // namespace pallet
