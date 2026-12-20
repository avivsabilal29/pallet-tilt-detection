"""Feasibility spike: classical OpenCV geometry pipeline on a synthetic pallet stack.

Generates a synthetic 1920x1200 pallet-stack scene with a known tilt angle and
lateral offset, then runs the proposed pipeline:
    gray -> blur -> Canny -> HoughLinesP -> dominant angle (tilt)
    mask/contour -> bounding box centre -> offset vs reference
and compares the measurements to ground truth.
"""
import cv2
import numpy as np

W, H = 1920, 1200
GT_TILT_DEG = 2.8          # stack rotated counter-clockwise by 2.8 deg
GT_OFFSET_PX = 40.0        # stack centre shifted +40 px in x vs reference
REFERENCE = (W / 2.0, H / 2.0)


def make_synthetic(tilt_deg=GT_TILT_DEG, offset_px=GT_OFFSET_PX):
    rng = np.random.default_rng(7)
    img = np.full((H, W, 3), 45, np.uint8)
    img += rng.integers(-6, 7, img.shape, dtype=np.int16).astype(np.uint8)

    cx, cy = REFERENCE[0] + offset_px, REFERENCE[1]
    angle = np.deg2rad(tilt_deg)
    stack_w, pallet_h, n_pallets = 760, 170, 3
    layer_gap = 12

    for layer in range(n_pallets):
        ly = cy + (layer - (n_pallets - 1) / 2.0) * (pallet_h + layer_gap)
        # rotate the layer corners around the layer centre
        rect = ((cx, ly), (stack_w, pallet_h), tilt_deg)
        box = cv2.boxPoints(rect).astype(np.int32)
        cv2.fillPoly(img, [box], (150, 150, 150))
        cv2.polylines(img, [box], True, (235, 235, 235), 3)

        # slats: 6 vertical-ish boards inside the pallet layer
        for k in range(1, 6):
            x = cx - stack_w / 2 + k * stack_w / 6
            p1 = (x, ly - pallet_h / 2 + 12)
            p2 = (x, ly + pallet_h / 2 - 12)
            rp1 = rotate(p1, (cx, ly), angle)
            rp2 = rotate(p2, (cx, ly), angle)
            cv2.line(img, tuple(np.round(rp1).astype(int)), tuple(np.round(rp2).astype(int)),
                     (215, 215, 215), 4)

    # a few decoy objects so the ROI matters
    cv2.rectangle(img, (40, 900), (300, 1150), (90, 90, 90), 3)
    cv2.line(img, (1550, 120), (1850, 180), (200, 200, 200), 4)
    return img


def rotate(p, c, a):
    x, y = p[0] - c[0], p[1] - c[1]
    ca, sa = np.cos(a), np.sin(a)
    return np.array([c[0] + ca * x - sa * y, c[1] + sa * x + ca * y])


def measure_tilt(gray):
    blur = cv2.GaussianBlur(gray, (5, 5), 1.2)
    edges = cv2.Canny(blur, 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=120, minLineLength=260, maxLineGap=25)
    if lines is None:
        return None, 0, edges
    angles = []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        ang = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        # fold into (-90, 90]
        if ang > 90:
            ang -= 180
        elif ang <= -90:
            ang += 180
        if abs(ang) <= 20:            # near-horizontal structural edges
            angles.append(ang)
    if not angles:
        return None, 0, edges
    # robust: median of the near-horizontal line angles, weighted by length would also work
    return float(np.median(angles)), len(angles), edges


def measure_offset(gray):
    mask = (gray > 110).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None, mask
    big = max(contours, key=cv2.contourArea)
    rect = cv2.minAreaRect(big)
    (cx, cy), (w, h), ang = rect
    return (cx - REFERENCE[0], cy - REFERENCE[1], w, h, ang), mask


def main():
    img = make_synthetic()
    cv2.imwrite("spike_input.png", img)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    tilt, n_lines, edges = measure_tilt(gray)
    off, mask = measure_offset(gray)

    print(f"ground truth tilt = {GT_TILT_DEG:+.2f} deg, offset dx = {GT_OFFSET_PX:+.1f} px")
    print(f"measured tilt = {tilt:+.2f} deg (from {n_lines} near-horizontal Hough lines; "
          f"error {tilt - GT_TILT_DEG:+.3f} deg)" if tilt is not None else "tilt: no lines detected")
    if off is not None:
        print(f"measured offset dx = {off[0]:+.1f} px dy = {off[1]:+.1f} px "
              f"(bbox {off[2]:.0f}x{off[3]:.0f} ang {off[4]:.2f}, error {off[0] - GT_OFFSET_PX:+.1f} px)")

    # decision logic (example thresholds from the architecture doc)
    max_tilt_deg = 1.0     # illustrative threshold
    max_offset_px = 20.0
    ok = abs(tilt) <= max_tilt_deg and abs(off[0]) <= max_offset_px
    print(f"decision with max_tilt={max_tilt_deg} deg, max_offset={max_offset_px} px -> {'OK' if ok else 'NG'}")

    cv2.imwrite("spike_edges.png", edges)
    cv2.imwrite("spike_mask.png", mask)


if __name__ == "__main__":
    main()
