#pragma once

#include <cmath>
#include <optional>
#include <utility>
#include <vector>

#include "config.hpp"

namespace pallet {

double normalize_angle_deg(double angle);
double median_angles(const double* values, std::size_t count);
std::pair<double, double> default_reference_center(const Roi& roi);
std::pair<double, double> measure_offset(double center_x, double center_y,
                                         const std::pair<double, double>& reference);
double px_to_mm(double value_px, double pixels_per_mm);

}  // namespace pallet
