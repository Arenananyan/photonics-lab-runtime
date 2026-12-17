"""Find two-view candidates for clear droplet rims inside a measured glass outline."""

import cv2
import numpy as np

from .glass_slide import SCALE


def _rims_in_view(image, pixel_to_bed, corners):
    scale = np.diag([SCALE, SCALE, 1.0]) @ pixel_to_bed
    polygon = cv2.perspectiveTransform(np.float32([corners]), scale)[0]
    x, y, w, h = cv2.boundingRect(polygon)
    if min(w, h) < 14 or max(w, h) > 100 * SCALE:
        raise ValueError("Glass outline has unexpected dimensions in bed coordinates.")
    transform = np.array([[1, 0, -x], [0, 1, -y], [0, 0, 1]]) @ scale
    gray = cv2.warpPerspective(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), transform, (w, h))
    mask = np.zeros(gray.shape, np.uint8)
    cv2.fillConvexPoly(mask, np.int32(polygon - [x, y]), 1)
    # Keep the reflecting edge of the slide out of the droplet search.
    mask = cv2.erode(mask, np.ones((13, 13), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
    if not mask.any():
        raise ValueError("Too little glass interior for droplet measurement.")
    interior = gray[mask != 0]
    if (interior >= 249).mean() > .5 or (interior < 10).mean() > .5:
        raise ValueError("Glass illumination obscures droplet rims. Adjust the exposure and capture again.")
    residual = gray.astype(np.float32) - cv2.medianBlur(gray, 21)
    background = residual[mask != 0]
    noise = 1.4826 * np.median(np.abs(background - np.median(background)))
    bright = np.uint8((residual >= max(8, 3 * noise)) & (mask != 0))
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    smooth = cv2.GaussianBlur(residual, (3, 3), .7)
    angles = np.arange(24) * 2 * np.pi / 24
    inverse = np.linalg.inv(transform)
    found = []
    for contour in cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0]:
        if len(contour) < 8 or cv2.contourArea(contour) < 20:
            continue
        (cx, cy), (minor, major), _ = cv2.fitEllipse(contour)
        if not (5 <= minor <= major <= 40 and minor >= .35 * major):
            continue
        # A glint supplies a search location. Look for a darker outer rim, sampling
        # independently around it, so the target follows the liquid boundary.
        radii = np.arange(max(3., .35 * minor), min(24., .8 * major) + .25, .5)
        xs = np.float32(cx + np.cos(angles)[:, None] * radii)
        ys = np.float32(cy + np.sin(angles)[:, None] * radii)
        samples = cv2.remap(smooth, xs, ys, cv2.INTER_LINEAR)
        best = np.argmin(samples, axis=1)
        rows = np.arange(len(angles))
        supported = samples[rows, best] < -max(3., 1.1 * noise)
        if supported.sum() < 14 or supported.reshape(8, 3).any(1).sum() < 7:
            continue
        points = np.column_stack((xs[rows,best], ys[rows,best]))[supported]
        if not np.all(mask[np.rint(points[:,1]).astype(int).clip(0,h-1),
                           np.rint(points[:,0]).astype(int).clip(0,w-1)]):
            continue
        center, axes, _ = cv2.fitEllipse(points)
        if min(axes) < 6 or max(axes) > 48 or min(axes) < .45 * max(axes):
            continue
        raw = cv2.perspectiveTransform(points[None], inverse)[0]
        found.append(((np.array(center) + [x, y]) / SCALE, raw.tolist()))
    return sorted(found, key=lambda detection: tuple(detection[0]))


def detect_target_rims(images, pixel_to_bed, corners):
    """Return paired outer-rim samples in original pixels; unpaired features get one trace."""
    first, second = [_rims_in_view(im, np.asarray(h), box)
                     for im, h, box in zip(images, pixel_to_bed, corners, strict=True)]
    # Only a unique correspondence in both directions supplies two traces.
    near = [[j for j, (other, _) in enumerate(second) if np.linalg.norm(xy - other) <= 4]
            for xy, _ in first]
    paired, used = [], set()
    for (_, trace), matches in zip(first, near):
        other = []
        if len(matches) == 1 and sum(matches[0] in options for options in near) == 1:
            used.add(matches[0])
            other = second[matches[0]][1]
        paired.append({"first_px": trace, "second_px": other})
    paired.extend({"first_px": [], "second_px": trace}
                  for j, (_, trace) in enumerate(second) if j not in used)
    return paired
