"""Locate corresponding finite microscope-slide outlines on the registered sheet."""

import cv2
import numpy as np

from .glass_slide import MARGIN, SCALE, slide_proposals


def _edge_strength(gx, gy, samples, shifts, normals):
    """Mean normal-gradient strength along each edge, allowing for the width of its rim."""
    pos = samples[:, :, None, :, :] + normals[:, :, None, None, :] * shifts[None, None, :, None, None]
    px, py = np.moveaxis(np.int32(np.rint(pos)).clip(0, gx.shape[0]-1), -1, 0)
    horizontal = gx[py, px] * normals[:, :, None, None, 0]
    vertical = gy[py, px] * normals[:, :, None, None, 1]
    response = np.abs(horizontal + vertical)
    window = np.lib.stride_tricks.sliding_window_view(response, 5, axis=2)
    return np.minimum(window.max(axis=-1), 45).mean(axis=-1)


def _outline_candidates(bed, proposals):
    """Score all four finite edges independent of their orientation on the sheet."""
    gray = cv2.cvtColor(bed, cv2.COLOR_BGR2GRAY).astype(np.float32)
    median = np.median(gray[MARGIN:-MARGIN, MARGIN:-MARGIN])
    gray = cv2.GaussianBlur(gray, (3, 3), .7) * (150 / max(median, 30))
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3) / 4
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3) / 4
    results = []
    offsets = np.arange(-7, 8, dtype=float)
    fractions = np.linspace(.05, .95, 35)
    for start in range(0, len(proposals), 32):
        boxes = np.asarray(proposals[start:start + 32])
        spans = np.roll(boxes, -1, axis=1) - boxes
        lengths = np.linalg.norm(spans, axis=2)
        directions = spans / lengths[:, :, None]
        normals = directions[:, :, [1, 0]] * [-1, 1]
        probes = boxes[:, :, None, :] + spans[:, :, None, :] * fractions[None, None, :, None]
        extensions = np.arange(9, 36, 3)
        outside = np.concatenate([
            boxes[:, :, None, :] - directions[:, :, None, :] * extensions[None, None, :, None],
            (boxes + spans)[:, :, None, :] + directions[:, :, None, :] * extensions[None, None, :, None],
        ], axis=2)
        window = np.arange(offsets[0] - 2, offsets[-1] + 3)
        inside = _edge_strength(gx, gy, probes, window, normals)
        outside_strength = _edge_strength(gx, gy, outside, window, normals)
        parallel = (_edge_strength(gx, gy, probes, window - 15, normals) +
                    _edge_strength(gx, gy, probes, window + 15, normals)) / 2
        # A grid line continues beyond a supposed corner; a glass edge terminates there.
        improvement = inside - np.maximum(outside_strength, parallel)
        selected = improvement.argmax(axis=2)
        sides = improvement.max(axis=2)
        strengths = np.take_along_axis(inside, selected[:, :, None], axis=2)[:, :, 0]
        for j in range(len(boxes)):
            score = float(sides[j].mean() + .75 * np.percentile(sides[j], 25))
            if (sides[j].min() < 2.5 or np.count_nonzero(sides[j] > 5) < 3 or
                    strengths[j].min() <= 5 or score <= 11):
                continue
            correction = normals[j] * offsets[selected[j], None]
            box = boxes[j] + correction + np.roll(correction, 1, axis=0)
            sizes = np.linalg.norm(np.roll(box, -1, axis=0) - box, axis=1) / SCALE
            if 22 <= sizes.min() <= 29 and 70 <= sizes.max() <= 81:
                results.append((score, box))
    return results


def _corner_distance(a, b):
    distances = np.linalg.norm(a[:, None] - b[None, :], axis=2)
    return max(distances.min(axis=0).max(), distances.min(axis=1).max())


def detect_target_glass(images, pixel_to_bed):
    """Find one uniquely matched 75 × 25 mm slide; return corners in original frame pixels."""
    if len(images) != 2 or len(pixel_to_bed) != 2:
        raise ValueError("Provide both original camera images and their planar registrations.")
    rectified = np.array([[SCALE, 0, MARGIN], [0, SCALE, MARGIN], [0, 0, 1]])
    transforms = [rectified @ np.asarray(h) for h in pixel_to_bed]
    size = 2 * MARGIN + 200 * SCALE
    beds = [cv2.warpPerspective(im, mat, (size, size)) for im, mat in zip(images, transforms, strict=True)]
    proposals = [box for bed in beds for box in slide_proposals(bed)
                 if box.min() >= MARGIN and box.max() <= size - MARGIN]
    if len(proposals) > 4000:
        raise ValueError("Too many possible glass outlines. Review the glass corners in both frames.")
    candidates = []
    for bed in beds:
        distinct = []
        for score, box in sorted(_outline_candidates(bed, proposals), key=lambda entry: -entry[0]):
            if all(_corner_distance(box, other) > 2 * SCALE for _, other in distinct):
                distinct.append((score, box))
        candidates.append(distinct)
    alternatives = [(min(s, t), a, b) for s, a in candidates[0] for t, b in candidates[1]
                    if _corner_distance(a, b) < 3 * SCALE]
    if not alternatives:
        raise ValueError("No single microscope slide has four matching edges in both views. Review the glass corners.")
    alternatives.sort(key=lambda entry: -entry[0])
    _, first, second = alternatives[0]
    # Nearby outline variants arise from the inner and outer glass rims. Distinct
    # centers or a crossing slide with different corners require operator review.
    if any(np.linalg.norm(first.mean(axis=0) - other.mean(axis=0)) > 5 * SCALE or
           _corner_distance(first, other) > 8 * SCALE for _, other, _ in alternatives[1:]):
        raise ValueError("Several glass outlines match. Review the intended slide in both views.")
    return [cv2.perspectiveTransform(np.float32([box]), np.linalg.inv(mat))[0].tolist()
            for box, mat in zip((first, second), transforms)]
