"""Locate the registered ink dots on light graph paper in original camera pixels."""

import cv2
import numpy as np

from case_fit import project
from measure_point import cameras_for_size


def reference_projections(size, profile, calibration):
    cameras = cameras_for_size(calibration, size, same_framing=True)
    return {mark["mark"]: [project(np.array([mark["stereo_xyz_mm"]]), camera)[0].tolist()
                           for camera in cameras] for mark in profile["registration_points"]}


def find_dot(gray, expected, scale):
    # Search beyond the acceptance tolerance so a displaced dot can be reported.
    radius = round(20 * scale)
    x, y = np.rint(expected).astype(int)
    x0, y0 = max(0, x - radius), max(0, y - radius)
    patch = gray[y0:y + radius + 1, x0:x + radius + 1]
    paper = np.percentile(patch, 75)
    if paper < 65:
        return []
    ink = np.uint8(patch < min(0.62 * paper, paper - 40))
    # Opening separates the thick pen dot from the thin intersecting grid lines.
    # Narrow real dots can be only four Full HD pixels wide. Use a
    # three-pixel opening at the supported sizes so they survive.
    k = 3
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    _, _, stats, centers = cv2.connectedComponentsWithStats(ink)
    dots = []
    for (left, top, width, height, area), (cx, cy) in zip(stats[1:], centers[1:]):
        if not (2 * scale <= width <= 10 * scale and 2 * scale <= height <= 10 * scale
                and 0.45 <= width / height <= 2.2 and area >= 0.52 * width * height):
            continue
        # The dot must be surrounded by lighter paper on every side.
        angles = np.arange(16) * np.pi / 8
        ring = max(width, height) * 0.85 + scale
        rx = np.rint(cx + ring * np.cos(angles)).astype(int)
        ry = np.rint(cy + ring * np.sin(angles)).astype(int)
        if rx.min() < 0 or ry.min() < 0 or rx.max() >= patch.shape[1] or ry.max() >= patch.shape[0]:
            continue
        if np.count_nonzero(patch[ry, rx] >= 0.72 * paper) >= 13:
            dots.append([float(cx + x0), float(cy + y0)])
    return dots


def locate_reference(images, size, profile, calibration, tolerance_px):
    projections = reference_projections(size, profile, calibration)
    scale = size[0] / calibration["image_size"][0]
    pixels = {m["mark"]: [] for m in profile["registration_points"]}
    limit = tolerance_px * scale
    failures = []
    for index, image in enumerate(images, 1):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        for name, views in projections.items():
            expected = np.asarray(views[index - 1])
            dots = find_dot(gray, expected, scale)
            distances = [float(np.linalg.norm(expected - dot)) for dot in dots]
            matches = [dot for dot, distance in zip(dots, distances) if distance <= limit]
            if len(matches) == 1:
                pixels[name].append(matches[0])
                continue
            if matches:
                reason = f"multiple possible dots inside the {limit:.2f} px limit"
            elif dots:
                reason = f"nearest candidate differs by {min(distances):.1f} px (limit {limit:.2f})"
            else:
                reason = "no clear dot near the registered position"
            failures.append(f"{name} in view {index}: {reason}")
    if failures:
        raise ValueError("Reference check failed. " + ". ".join(failures) + ". "
                         "Check camera order and restore the registered camera and paper positions.")
    return pixels
