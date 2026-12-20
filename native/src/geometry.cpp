#include "geometry.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>

namespace pallet {

double normalize_angle_deg(double angle) {
    double value = angle;
    while (value > 90.0) {
        value -= 180.0;
    }
    while (value <= -90.0) {
        value += 180.0;
    }
    return value;
}

double median_angles(const double* values, std::size_t count) {
    if (values == nullptr || count == 0) {
        return std::nan("");
    }
    std::array<double, 256> sorted{};
    const std::size_t usable = std::min(count, sorted.size());
    std::copy(values, values + usable, sorted.begin());
    std::sort(sorted.begin(), sorted.begin() + static_cast<std::ptrdiff_t>(usable));
    const std::size_t mid = usable / 2;
    if (usable % 2 == 1) {
        return sorted[mid];
    }
    return 0.5 * (sorted[mid - 1] + sorted[mid]);
}

std::pair<double, double> default_reference_center(const Roi& roi) {
    if (roi.w <= 0 || roi.h <= 0) {
        throw std::runtime_error("roi tidak valid");
    }
    return {roi.w / 2.0, roi.h / 2.0};
}

std::pair<double, double> measure_offset(double center_x, double center_y,
                                         const std::pair<double, double>& reference) {
    return {center_x - reference.first, center_y - reference.second};
}

double px_to_mm(double value_px, double pixels_per_mm) {
    if (pixels_per_mm <= 0.0) {
        throw std::runtime_error("pixels_per_mm harus > 0");
    }
    return value_px / pixels_per_mm;
}

}  // namespace pallet
