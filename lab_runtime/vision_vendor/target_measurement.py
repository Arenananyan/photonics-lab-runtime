"""Measure operator-reviewed glass and droplet boundaries in two registered images."""

import cv2
import numpy as np


def _pixels(values, image):
    points = np.asarray(values, dtype=np.float64)
    if points.ndim != 2 or points.shape[1] != 2 or not np.isfinite(points).all():
        raise ValueError("Supply finite original-image pixel pairs [x, y].")
    height, width = image.shape[:2]
    if np.any(points < 0) or np.any(points > [width - 1, height - 1]):
        raise ValueError("A selected pixel lies outside its original camera image.")
    return points


def _project(points, matrix):
    hom = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    if not np.isfinite(hom).all() or np.any(np.abs(hom[:, 2]) < 1e-9):
        raise ValueError("The selected pixels cannot be mapped through this calibration.")
    return hom[:, :2] / hom[:, 2, None]


def _edge_support(image, points, tangents):
    """Sample luminance on normals through an annotated boundary, in original pixels."""
    normals = np.column_stack((-tangents[:, 1], tangents[:, 0]))
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    sample = points[:, None, :] + normals[:, None, :] * np.arange(-3, 4)[None, :, None]
    x, y = np.float32(sample).transpose(2, 0, 1)
    light = cv2.remap(image, x, y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).astype(float)
    return np.ptp(light, axis=1) > np.maximum(3., .045 * np.median(light, axis=1))


def _glass(image, matrix, values):
    pixels = _pixels(values, image)
    if len(pixels) != 4:
        raise ValueError("Select four glass corners in perimeter order in each camera.")
    box = _project(pixels, matrix)
    if not cv2.isContourConvex(np.float32(box)):
        raise ValueError("Glass corners must form a convex quadrilateral in perimeter order.")
    sides = np.roll(box, -1, axis=0) - box
    lengths = np.linalg.norm(sides, axis=1)
    short = (22 <= lengths) & (lengths <= 29)
    long = (70 <= lengths) & (lengths <= 81)
    if not np.all((short | long) & (short != np.roll(short, 1))):
        raise ValueError("The registered corners do not describe a 75 × 25 mm microscope slide.")
    directions = sides / lengths[:, None]
    if np.max(np.abs(np.sum(directions * np.roll(directions, 1, axis=0), axis=1))) > .30:
        raise ValueError("The reviewed glass corners do not form a rectangular slide.")
    edges = []
    for p, q in zip(pixels, np.roll(pixels, -1, axis=0)):
        pts = p + np.linspace(.1, .9, 48)[:, None] * (q - p)
        edges.append(_edge_support(image, pts, np.tile(q - p, (len(pts), 1))).mean() >= .4)
    if not any(edges[i] and edges[(i + 1) % 4] for i in range(4)):
        raise ValueError("Two adjacent glass edges could not be resolved in this camera. Review the corners or exposure.")
    return box


def _rim(image, matrix, box, values):
    if values is None or len(values) == 0:
        return None, "one_view"
    pixels = _pixels(values, image)
    if len(np.unique(pixels, axis=0)) < 8:
        return None, "too_few_rim_points"
    points = _project(pixels, matrix)
    contour = np.float32(box)
    if any(cv2.pointPolygonTest(contour, tuple(p), False) <= 0 for p in points):
        return None, "rim_outside_glass"
    center, diameters, angle = cv2.fitEllipse(np.float32(points))
    radii = np.asarray(diameters) / 2
    if (not np.isfinite([*center, *radii, angle]).all() or radii.min() < .25 or
            radii.min() < .4 * radii.max() or radii.max() >= 12.5):
        return None, "degenerate_rim"
    c, s = np.cos(np.deg2rad(angle)), np.sin(np.deg2rad(angle))
    rotation = np.array([[c, -s], [s, c]])
    normalized = (points - center) @ rotation / radii
    phases = np.sort(np.arctan2(normalized[:, 1], normalized[:, 0]))
    radial_errors = np.abs(np.linalg.norm(normalized, axis=1) - 1)
    if np.diff(phases, append=phases[0] + 2*np.pi).max() > np.pi/2 or np.percentile(radial_errors, 90) > .24:
        return None, "incomplete_or_irregular_rim"
    phase = np.arange(64) * (2*np.pi/64)
    ellipse = center + (np.column_stack((np.cos(phase), np.sin(phase))) * radii) @ rotation.T
    if any(cv2.pointPolygonTest(contour, tuple(p), False) <= 0 for p in ellipse):
        return None, "rim_outside_glass"
    boundary = _project(ellipse, np.linalg.inv(matrix))
    tangent = np.roll(boundary, -1, axis=0) - np.roll(boundary, 1, axis=0)
    supported = _edge_support(image, boundary, tangent).reshape(8, 8)
    if np.count_nonzero(supported.mean(axis=1) >= .5) < 6:
        return None, "insufficient_visible_rim"
    return np.array(center), None


def measure_reviewed_targets(images, pixel_to_bed, glass_corners_px, droplet_rims_px):
    """Return sheet-plane coordinates for corresponding outer rims in the original image pair."""
    if len(images) != 2 or len(pixel_to_bed) != 2 or len(glass_corners_px) != 2:
        raise ValueError("Two camera images, XY maps and sets of glass corners are required.")
    if any(image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8 for image in images):
        raise ValueError("Provide the original 8-bit BGR camera images.")
    matrices = [np.asarray(h, dtype=float) for h in pixel_to_bed]
    if any(h.shape != (3, 3) or not np.isfinite(h).all() or np.linalg.matrix_rank(h) != 3 for h in matrices):
        raise ValueError("Invalid camera-to-bed XY map.")
    gray = [cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) for image in images]
    boxes = [_glass(im, mat, pts) for im, mat, pts in zip(gray, matrices, glass_corners_px)]
    distances = np.linalg.norm(boxes[0][:, None] - boxes[1][None, :], axis=2)
    if max(distances.min(axis=0).max(), distances.min(axis=1).max()) > 4.:
        raise ValueError("Reviewed glass outlines differ by more than 4 mm between cameras.")
    drops = []
    for number, rim in enumerate(droplet_rims_px, 1):
        estimates, reasons = zip(*[
            _rim(im, mat, box, rim.get(key)) for im, mat, box, key in
            zip(gray, matrices, boxes, ("first_px", "second_px"))
        ])
        row = {"id": number, "status": "review", "bed_xy_mm": None,
               "view_centers_xy_mm": [None if p is None else p.tolist() for p in estimates]}
        if any(reasons):
            row["review_reason"] = next(reason for reason in reasons if reason)
        else:
            row["view_difference_mm"] = float(np.linalg.norm(estimates[0] - estimates[1]))
            if row["view_difference_mm"] > 4:
                row["review_reason"] = "stereo_disagreement"
        drops.append(row)
    for row in drops:
        if "review_reason" in row:
            continue
        centers = row["view_centers_xy_mm"]
        # A repeated annotation, or competing match in the opposite view, must not produce two doses.
        if any(other is not row and any(point is not None and np.linalg.norm(np.subtract(point, centers[1-i])) <= 4
                                        for i, point in enumerate(other["view_centers_xy_mm"])) for other in drops):
            row["review_reason"] = "ambiguous"
            continue
        row.update(status="matched", bed_xy_mm=np.mean(centers, axis=0).round(1).tolist())
    return {"glass_outlines": [np.asarray(p).tolist() for p in glass_corners_px],
            "slide_polygons_xy": [box.tolist() for box in boxes], "glass_center_xy": np.mean(boxes, axis=(0, 1)).tolist(),
            "drops": drops, "targets_xy_mm": [row["bed_xy_mm"] for row in drops if row["status"] == "matched"]}
