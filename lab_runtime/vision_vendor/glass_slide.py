"""Locate a flat microscope slide using its four edges on the marked bed."""

import cv2
import numpy as np

from .registration import IMAGE_SIZE, load_registration

SCALE = 3  # Rectified pixels per mm
MARGIN = 45


def bed_transform(gray, anchors, patches, camera):
    key = ("first_px", "second_px")[camera]
    expected = np.float32([a[key] for a in anchors])
    corners = []
    # The two isolated bottom dots establish camera identity and local paper shift.
    for j in (2, 3):
        x, y = np.rint(expected[j]).astype(int)
        patch = patches[19 * camera : 19 * camera + 19, 19 * j : 19 * j + 19]
        search = gray[y - 45 : y + 46, x - 45 : x + 46]
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (u, v) = cv2.minMaxLoc(scores)
        if score < 0.78:
            return None
        corners.append([x + u - 36, y + v - 36])
    shifts = corners - expected[2:]
    if np.linalg.norm(shifts[0] - shifts[1]) > 16:
        return None
    top = []
    for j, estimate in enumerate(expected[:2] + shifts.mean(axis=0)):
        x, y = np.rint(estimate).astype(int)
        # The pen can look gray after exposure changes. Match its registered
        # appearance near the position predicted from the two bottom marks.
        patch = patches[19 * camera : 19 * camera + 19, 19 * j : 19 * j + 19]
        search = gray[y - 22 : y + 23, x - 22 : x + 23]
        scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
        _, score, _, (u, v) = cv2.minMaxLoc(scores)
        if score >= 0.78:
            scores[max(0, v - 3) : v + 4, max(0, u - 3) : u + 4] = -1
            if np.linalg.norm([u - 13, v - 13]) > 13 or scores.max() >= max(0.78, score - 0.05):
                return None
            top.append([x + u - 13, y + v - 13])
            continue
        # Earlier registrations have different lettering around the same ink dots.
        roi = gray[y - 15 : y + 16, x - 15 : x + 16]
        _, _, stats, centers = cv2.connectedComponentsWithStats(np.uint8(roi < 65))
        choices = []
        for (_, _, w, h, area), center in zip(stats[1:], centers[1:]):
            if 2 <= w <= 9 and 3 <= h <= 10 and 4 <= area <= 50 and area >= 0.42 * w * h:
                choices.append((np.linalg.norm(center - 15), center))
        if not choices:
            return None
        dist, dot = min(choices, key=lambda item: item[0])
        if dist > 13:
            return None
        top.append(dot + [x - 15, y - 15])
    return cv2.getPerspectiveTransform(
        np.float32(top + corners), np.float32([a["xy_mm"] for a in anchors]) * SCALE + MARGIN
    )


def slide_proposals(bed):
    # Long blue grid lines have less contrast in the blue channel.
    blue = bed[:, :, 0]
    contrast = cv2.createCLAHE(3, (8, 8)).apply(blue)
    lines = cv2.createLineSegmentDetector().detect(contrast)[0]
    if lines is None:
        return []
    proposals = []
    for p, q in lines.reshape(-1, 2, 2):
        length = np.linalg.norm(q - p)
        if not 12 * SCALE <= length <= 29 * SCALE:
            continue
        direction = (q - p) / length
        for angle in np.deg2rad([-2.0, 0.0, 2.0]):
            short = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]]) @ direction
            normal = np.array([-short[1], short[0]])
            for inward in (normal, -normal):
                for shift in (-5, 0, 5):
                    midpoint = (p + q) / 2 + short * shift * SCALE
                    a = midpoint - short * 12.7 * SCALE
                    b = midpoint + short * 12.7 * SCALE
                    along = inward * 76 * SCALE
                    box = np.array([a, b, b + along, a + along])
                    if box.min() >= 2 and box.max() < blue.shape[0] - 2:
                        proposals.append(box)
    return proposals


def slide_candidates(bed, proposals):
    blue = bed[:, :, 0]
    ridge = cv2.morphologyEx(
        blue, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    )
    ridge = cv2.dilate(ridge, np.ones((3, 3), np.uint8))
    candidates = []
    # Refine each of the four sides independently. Compare with parallel samples
    # one graph-paper square away to suppress recurring grid lines.
    fractions = np.linspace(0.08, 0.92, 40)
    offsets = np.arange(-9, 10, 2)
    for start in range(0, len(proposals), 48):
        boxes = np.array(proposals[start : start + 48])
        spans = np.roll(boxes, -1, axis=1) - boxes
        normals = spans[:, :, [1, 0]] * [-1, 1] / np.linalg.norm(spans, axis=2)[:, :, None]
        probes = boxes[:, :, None, :] + spans[:, :, None, :] * fractions[None, None, :, None]
        probes = probes[:, :, None] + normals[:, :, None, None] * offsets[None, None, :, None, None]

        def sample(shift):
            xy = np.rint(probes + normals[:, :, None, None] * shift).astype(int).clip(0, len(ridge) - 1)
            return np.minimum(ridge[xy[..., 1], xy[..., 0]], 55).astype(np.float32)

        response = (sample(0) - 0.5 * (sample(15) + sample(-15))).mean(axis=-1)
        best = response.argmax(axis=2)
        strengths = response.max(axis=2)
        for j in np.where((strengths.min(1) > 1) & (strengths.mean(1) > 9))[0]:
            adjust = normals[j] * offsets[best[j], None]
            box = boxes[j] + adjust + np.roll(adjust, 1, axis=0)
            sides = np.linalg.norm(np.roll(box, -1, axis=0) - box, axis=1) / SCALE
            if 22 <= sides.min() <= 29 and 70 <= sides.max() <= 81:
                candidates.append((float(strengths[j].mean() + strengths[j].min()), box))
    return candidates


def registered_bed_views(images, profile=None):
    """Identify the physical camera of each frame and its pixel-to-rectified-paper transform."""
    if len(images) != 2 or any(im.shape != (IMAGE_SIZE[1], IMAGE_SIZE[0], 3) for im in images):
        raise ValueError("Glass detection needs two Full HD camera frames.")
    anchors, patches = load_registration(profile)
    grays = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) for im in images]
    orders = []
    for order in ((0, 1), (1, 0)):
        matrices = [bed_transform(grays[i], anchors, patches, camera) for camera, i in enumerate(order)]
        if all(matrix is not None for matrix in matrices):
            orders.append((order, matrices))
    if len(orders) != 1:
        raise ValueError("Could not identify the four bed marks in both views. Keep A through D visible.")
    return orders[0]


def bed_to_image(order, matrices):
    """Map physical bed XY in mm to original image pixels, in the browser's frame order."""
    paper = np.array([[SCALE, 0, MARGIN], [0, SCALE, MARGIN], [0, 0, 1]], dtype=float)
    projections = [None, None]
    for index, matrix in zip(order, matrices):
        projection = np.linalg.solve(matrix, paper)
        projections[index] = (projection / projection[2, 2]).tolist()
    return projections


def glass_geometry(images, profile=None):
    """Return the visible slide and its pixel-to-rectified-bed transforms in capture order."""
    order, matrices = registered_bed_views(images, profile)
    views = []
    beds = [cv2.warpPerspective(images[i], matrix, (690, 690)) for i, matrix in zip(order, matrices)]
    proposals = [box for bed in beds for box in slide_proposals(bed)]
    for bed in beds:
        candidates = []
        for score, box in sorted(slide_candidates(bed, proposals), key=lambda item: -item[0]):
            if all(np.linalg.norm(box.mean(0) - other.mean(0)) > 3 * SCALE for _, other in candidates):
                candidates.append((score, box))
            if len(candidates) == 25:
                break
        views.append(candidates)
    matches = []
    for s, a in views[0]:
        for t, b in views[1]:
            distances = np.linalg.norm(a[:, None] - b[None, :], axis=2)
            if distances.min(1).max() < 4 * SCALE and min(s, t) >= 13 and max(s, t) >= 30:
                matches.append((min(s, t), a, b))
    matches.sort(key=lambda item: -item[0])
    if not matches:
        raise ValueError("No matching microscope slide outline found in both views.")
    best, a, b = matches[0]
    if any(
        score >= 0.86 * best and np.linalg.norm(a.mean(0) - box.mean(0)) > 7 * SCALE
        for score, box, _ in matches[1:]
    ):
        raise ValueError("Several slide outlines match. Place one slide on the bed.")
    outlines = [None, None]
    for i, matrix, box in zip(order, matrices, (a, b)):
        outlines[i] = cv2.perspectiveTransform(np.float32([box]), np.linalg.inv(matrix))[0].tolist()
    center = ((a.mean(0) + b.mean(0)) / 2 - MARGIN) / SCALE
    result = {
        "glass_outlines": outlines,
        "camera_order": list(order),
        "bed_to_image": bed_to_image(order, matrices),
        "bed_xy_mm": center.tolist(),
        "summary": f"Glass slide detected. Estimated center on the marked bed: X {center[0]:.1f}, Y {center[1]:.1f} mm. Surface Z is unmeasured.",
    }

    transforms = [None, None]
    for index, matrix in zip(order, matrices):
        transforms[index] = matrix
    return result, transforms


def detect_glass(images, profile=None):
    result, _ = glass_geometry(images, profile)
    return result
