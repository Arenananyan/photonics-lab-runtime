"""Measure the cylinder axis XY and dome height above the registered bed paper."""
import json
import os
from pathlib import Path

import cv2
import numpy as np
from scipy.optimize import least_squares

from case_fit import project
from stereo_scan import Camera


PROFILE_PATH = Path(os.environ.get(
    "RAMAN_BED_PROFILE", Path(__file__).with_name("replacement-bed-20261203.json")
))
CAPTURE_XYZ = (100.0, 222.94, 200.0)
IMAGE_SIZE = (1920, 1080)


def load_registration():
    try:
        profile = json.loads(PROFILE_PATH.read_text())
        cameras = [Camera.from_dict(spec) for spec in profile["cameras"]]
        anchors = profile["anchors"]
        patches = cv2.imread(str(PROFILE_PATH.with_name(profile["mark_templates"])), cv2.IMREAD_GRAYSCALE)
        if (len(cameras) != 2 or [mark["mark"] for mark in anchors] != list("ABCD") or
                tuple(profile["image_size"]) != IMAGE_SIZE or tuple(profile["capture_printer_xyz_mm"]) != CAPTURE_XYZ or
                patches is None or patches.shape != (38, 76)):
            raise ValueError("Unexpected registration geometry.")
        return cameras, anchors, patches, float(profile["measured_dome_height_above_paper_mm"])
    except (OSError, KeyError, TypeError, ValueError, cv2.error) as error:
        raise ValueError(f"Could not load the replacement-bed registration and A/B/C/D templates from {PROFILE_PATH}.") from error


def _mark_shift(gray, anchors, patches, camera_index):
    """Estimate a small common translation from independent registered ink marks."""
    matches = {}
    view_key = ("first_px", "second_px")[camera_index]
    for i, mark in enumerate(anchors):
        x, y = np.rint(mark[view_key]).astype(int)
        patch = patches[19*camera_index:19*(camera_index+1), 19*i:19*(i+1)]
        search = gray[y-20:y+21, x-20:x+21]
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (u, v) = cv2.minMaxLoc(scores)
        if score < .77:
            continue
        # Neighboring pixels belong to the same dot. Exclude a second distinct,
        # similarly strong match instead of resolving it by iteration order.
        scores[max(0, v-3):v+4, max(0, u-3):u+4] = -1
        if scores.max() >= max(.77, score - .05):
            continue
        matches[mark["mark"]] = np.array([u - 11, v - 11], dtype=float)

    if len(matches) < 3:
        return None
    shifts = np.array(list(matches.values()))
    shift = np.median(shifts, axis=0)
    if np.linalg.norm(shift) > 6 or np.max(np.linalg.norm(shifts - shift, axis=1)) > 3:
        return None
    return shift, set(matches)


def _order_views(images, anchors, patches):
    grays = [cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) for image in images]
    orders = []
    for order in ((0, 1), (1, 0)):
        first = _mark_shift(grays[order[0]], anchors, patches, 0)
        second = _mark_shift(grays[order[1]], anchors, patches, 1)
        if first and second and first[1] | second[1] == set("ABCD"):
            orders.append((order, (first[0], second[0])))
    if len(orders) != 1:
        raise ValueError("Could not identify the replacement bed and camera order from its A/B/C/D marks. "
                         "Check the paper, framing and camera positions, then capture again.")
    return orders[0]


def _red_cap(image):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    hue, saturation, value = cv2.split(hsv)
    red = ((hue < 12) | (hue > 169)) & (saturation > 80) & (value > 28)
    contours, _ = cv2.findContours(red.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    candidates = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if not 5000 < area < 42000:
            continue
        hull = cv2.convexHull(contour)
        if len(hull) < 16 or area / cv2.contourArea(hull) <= .82:
            continue
        center, axes, _ = cv2.fitEllipse(hull)
        if min(axes) > 65 and max(axes) / min(axes) < 1.75:
            candidates.append((np.array(center), hull[:, 0].astype(float)))
    if len(candidates) != 1:
        raise ValueError(f"Found {len(candidates)} possible red caps in a view. "
                         "Keep one upright red-capped cylinder visible in both cameras.")
    return candidates[0]


def _triangulate(centers, cameras):
    projections = [np.column_stack((camera.rotation, camera.translation)) for camera in cameras]
    normalized = [cv2.undistortPoints(center.reshape(1, 1, 2), camera.matrix, camera.distortion).reshape(2, 1)
                  for center, camera in zip(centers, cameras)]
    homogeneous = cv2.triangulatePoints(*projections, *normalized).ravel()
    if not np.isfinite(homogeneous).all() or abs(homogeneous[3]) < 1e-12:
        return None
    return homogeneous[:3] / homogeneous[3]


def _center_from_stereo(centers, cameras):
    approx = _triangulate(centers, cameras)
    if approx is None:
        raise ValueError("The cap centers could not be triangulated.")
    if not (np.all((approx[:2] >= 0) & (approx[:2] <= 200)) and 45 <= approx[2] <= 95):
        raise ValueError("The cap lies outside the registered bed or does not match the upright cylinder.")
    for center, camera in zip(centers, cameras):
        if ((camera.rotation @ approx + camera.translation)[2] <= 0 or
                np.linalg.norm(project([approx], camera)[0] - center) > 5):
            raise ValueError("The detected caps do not agree between the two cameras.")
    return approx


def _outline_rays(outline, center, approx, camera):
    vertical = project([[*approx[:2], 0], [*approx[:2], 65]], camera)
    body = vertical[0] - vertical[1]
    radial = outline - center
    cosine = (radial @ body) / (np.linalg.norm(body) * np.linalg.norm(radial, axis=1))
    normalized = cv2.undistortPoints(outline.reshape(-1, 1, 2), camera.matrix, camera.distortion)[:, 0]
    directions = np.column_stack((normalized, np.ones(len(outline)))) @ camera.rotation
    origin = -camera.rotation.T @ camera.translation
    return origin, directions, cosine


def _fit_cap(views, approx, object_height):
    # The body-facing arc follows the circular seam at the top of the collar.
    # Fit increasingly narrow arcs to check whether the axis is well constrained.
    fits = []
    for cutoff in (0., .25, .55):
        arcs = [(origin, rays[cosine > cutoff]) for origin, rays, cosine in views]
        if any(len(rays) < 4 for _, rays in arcs):
            raise ValueError("Too little of the cap seam is visible in both views.")

        def seam_errors(parameters):
            x, y, height, radius = parameters
            errors = []
            for origin, rays in arcs:
                world = origin + rays * ((height - origin[2]) / rays[:, 2:3])
                errors.extend(np.linalg.norm(world[:, :2] - (x, y), axis=1) - radius)
            return np.array(errors)

        fit = least_squares(seam_errors, [*approx[:2], 64, 21], loss="soft_l1", f_scale=.3)
        rms = np.sqrt(np.mean(fit.fun ** 2))
        if not (fit.success and rms <= 1.2 and 17 < fit.x[3] < 26 and 58 < fit.x[2] < 72):
            raise ValueError("The two-view seam does not match the measured capped cylinder.")
        fits.append(fit.x[:2])

    xy = fits[0]
    if (np.linalg.norm(xy - approx[:2]) > 4 or max(np.linalg.norm(point - xy) for point in fits) > 1.7 or
            not np.all((xy >= 0) & (xy <= 200))):
        raise ValueError("The cap outlines do not give a consistent center within the registered bed.")

    # Rays along the opposite arc are tangent to the dome. Its independently
    # measured height above the paper checks identity; it cannot supply printer Z.
    tangent_arcs = []
    for origin, rays, cosine in views:
        rays = rays[cosine < -.25]
        if len(rays) < 4:
            raise ValueError("Too little of the red dome is visible in both views.")
        tangent_arcs.append((origin, rays / np.linalg.norm(rays, axis=1, keepdims=True)))

    def dome_errors(parameters):
        height, radius = parameters
        errors = []
        for origin, directions in tangent_arcs:
            vector = np.array([*xy, height]) - origin
            errors.extend(np.linalg.norm(np.cross(directions, vector), axis=1) - radius)
        return np.array(errors)

    fit = least_squares(dome_errors, [62, 22], loss="soft_l1", f_scale=.3)
    apex_height = float(fit.x[0] + fit.x[1])
    if not (fit.success and np.sqrt(np.mean(fit.fun ** 2)) <= 1.3 and abs(apex_height - object_height) <= 5):
        raise ValueError("The dome in the images does not match the measured height of the capped cylinder.")
    return xy, apex_height


def _ink_candidates(image, expected):
    """Find compact dark spots surrounded by red plastic near the projected apex."""
    x, y = np.rint(expected).astype(int)
    start = np.array([x - 34, y - 34])
    crop = image[y-34:y+35, x-34:x+35]
    if crop.shape[:2] != (69, 69):
        return []
    blue, green, red = cv2.split(crop.astype(float))
    red_plastic = (red > 45) & (red > 1.8 * green) & (red > 1.8 * blue)
    if np.count_nonzero(red_plastic) < 100:
        return []
    typical_red = np.median(red[red_plastic])
    # Red-channel contrast is stronger here than grayscale contrast between
    # black ink and dark red plastic. A local ring excludes the pale cutouts.
    dark = np.max(crop, axis=2) < min(100., .57 * typical_red)
    count, labels, stats, centers = cv2.connectedComponentsWithStats(dark.astype(np.uint8))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    candidates = []
    for i in range(1, count):
        _, _, width, height, area = stats[i]
        point = start + centers[i]
        if (not 6 <= area <= 280 or min(width, height) < 2 or max(width, height) > 24 or
                max(width, height) > 3 * min(width, height) or area < .40 * width * height or
                np.linalg.norm(point - expected) > 22):
            continue
        core = labels == i
        ring = cv2.dilate(core.astype(np.uint8), kernel).astype(bool) & ~core
        if np.mean(red_plastic[ring]) < .78:
            continue
        if np.median(red[core]) > .45 * np.median(red[ring]):
            continue
        candidates.append((point, area))
    return candidates


def _apex_mark(images, cameras, order, shifts, xy, height):
    # The outline supplies a search window. Only the observed ink centers in
    # the two frames enter triangulation, so the result is a separate height.
    expected = [project([[*xy, height]], cam)[0] + shift for cam, shift in zip(cameras, shifts)]
    candidates = [_ink_candidates(images[index], point) for index, point in zip(order, expected)]
    matches = []
    for first, area1 in candidates[0]:
        for second, area2 in candidates[1]:
            if max(area1, area2) > 3 * min(area1, area2):
                continue
            observed = [first - shifts[0], second - shifts[1]]
            world = _triangulate(observed, cameras)
            if (world is None or not np.all((world[:2] >= 0) & (world[:2] <= 200)) or
                    np.linalg.norm(world[:2] - xy) > 4.5 or abs(world[2] - height) > 5):
                continue
            if any((cam.rotation @ world + cam.translation)[2] <= 0 for cam in cameras):
                continue
            errors = [float(np.linalg.norm(project([world], cam)[0] - pixel))
                      for cam, pixel in zip(cameras, observed)]
            # Corner registration RMS is 1.2–1.6 px. Allow up to 2.5 px for
            # a broad mark, while requiring tighter agreement for fine dots.
            max_error = min(2.5, .55 * np.sqrt(min(area1, area2) / np.pi))
            if max(errors) > max_error:
                continue
            pixels = [first.tolist(), second.tolist()]
            matches.append({"height_above_paper_mm": float(world[2]), "xy_mm": world[:2].tolist(),
                            "pixels": [pixels[i] for i in order],
                            "reprojection_errors_px": [errors[i] for i in order]})
    return matches[0] if len(matches) == 1 else None


def detect_cap(images):
    """Measure the cap axis, dome outline, and optional apex ink mark from registered BGR frames."""
    if (not isinstance(images, (list, tuple)) or len(images) != 2 or
            any(not isinstance(image, np.ndarray) or image.dtype != np.uint8 or
                image.shape != (IMAGE_SIZE[1], IMAGE_SIZE[0], 3) for image in images)):
        raise ValueError("Replacement-bed detection requires two original 1920 × 1080 color frames.")
    cameras, anchors, patches, object_height = load_registration()
    order, shifts = _order_views(images, anchors, patches)
    centers, outlines = [], []
    marks = [None, None]
    image_caps = [None, None]
    for index, shift in zip(order, shifts):
        center, outline = _red_cap(images[index])
        marks[index] = center.tolist()
        low = outline.min(axis=0)
        high = outline.max(axis=0)
        cx, cy = (low + high + 1) / (2 * np.array(IMAGE_SIZE))
        width, height = (high - low + 1) / IMAGE_SIZE
        image_caps[index] = {"cx": float(cx), "cy": float(cy), "width": float(width), "height": float(height)}
        centers.append(center - shift)
        outlines.append(outline - shift)
    approx = _center_from_stereo(centers, cameras)
    views = [_outline_rays(outline, center, approx, camera)
             for outline, center, camera in zip(outlines, centers, cameras)]
    xy, height = _fit_cap(views, approx, object_height)
    return {"x": float(xy[0]), "y": float(xy[1]), "cap_height_above_paper_mm": height,
            "apex_mark": _apex_mark(images, cameras, order, shifts, xy, height),
            "view_order": list(order), "marks": marks, "image_caps": image_caps}
