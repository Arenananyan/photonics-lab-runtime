"""Find liquid footprints on a registered glass slide from the two original camera frames."""

from dataclasses import dataclass

import cv2
import numpy as np

from .glass_slide import MARGIN, SCALE, glass_geometry


@dataclass
class ViewDrop:
    pixel: list
    bed_xy: np.ndarray
    chroma: float
    rim_visible: bool


def has_refracted_detail(gray, distance, mask):
    """A clear drop also distorts the grid outside its brightest specular patch."""
    background = mask & (distance > 17) & (distance < 22)
    if not background.any():
        return False
    contrast = gray - np.median(gray[background])
    footprint = mask & (distance < 17)
    peak = contrast[footprint].max()
    glints = footprint & (contrast > .65 * peak)
    away_from_glints = cv2.distanceTransform((~glints).astype(np.uint8), cv2.DIST_L2, 3) > 5.5
    rim = mask & (distance > 4) & (distance < 14) & away_from_glints
    if not rim.any():
        return False
    grid_contrast = np.percentile(abs(contrast[background]), 95)
    return np.percentile(abs(contrast[rim]), 95) > 1.25 * grid_contrast


def ellipse_kernel(size):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def shaded_footprints(gray, mask, blue_red):
    """Find a dark liquid silhouette where a broad reflection washes out the substrate."""
    envelope = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, ellipse_kernel(31))
    # Saturation lifts both the rim and interior. Retain their contrast below the clipped peak.
    threshold = 23 if np.median(gray[mask]) >= 250 else 30
    shade = np.uint8(mask & ((envelope - gray) > threshold))
    shade = cv2.morphologyEx(shade, cv2.MORPH_OPEN, ellipse_kernel(5))
    shade = cv2.morphologyEx(shade, cv2.MORPH_CLOSE, ellipse_kernel(5))
    edge_distance = cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)
    contours, _ = cv2.findContours(shade, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        _, _, w, h = cv2.boundingRect(contour)
        area = cv2.contourArea(contour)
        if min(w, h) < 9 or max(w, h) > 55 or area < .38 * w * h:
            continue
        region = np.zeros_like(shade)
        cv2.drawContours(region, [contour], -1, 1, cv2.FILLED)
        inside = region.astype(bool)
        if edge_distance[inside].min() < 2:
            continue
        ring = mask & ~inside & (cv2.dilate(region, ellipse_kernel(15)) > 0)
        if not ring.any() or np.median(gray[ring]) - np.median(gray[inside]) < 22:
            continue
        moment = cv2.moments(contour)
        center = np.array([moment["m10"], moment["m01"]]) / moment["m00"]
        chroma = np.median(blue_red[inside]) - np.median(blue_red[ring])
        # A flat opaque spot also casts a silhouette. Require tonal structure
        # within the footprint, away from its antialiased boundary.
        core = cv2.erode(region, ellipse_kernel(7)).astype(bool)
        textured = False
        if core.any():
            dark, middle, highlight = np.percentile(gray[core], [10, 50, 95])
            substrate = np.median(gray[ring])
            textured = (substrate > 190 and highlight - dark >= 18
                        and substrate - highlight < .55 * (substrate - middle))
        yield center, chroma, contour, textured


def larger_clear_rims(gray, mask):
    """Find closed oval boundaries for large clear drops whose glint is off center."""
    contours = []
    # The weak liquid rim may break at different graph lines as exposure changes.
    for low, high in ((10, 20), (15, 28), (21, 38)):
        edges = cv2.Canny(gray, low, high)
        for size in ((1, 13), (13, 1)):
            # The graph paper also makes closed contours. Suppress long straight edges.
            straight = cv2.morphologyEx(edges, cv2.MORPH_OPEN, np.ones(size, np.uint8))
            edges = cv2.subtract(edges, straight)
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, ellipse_kernel(3))
        contours.extend(cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)[0])
    gy, gx = np.gradient(gray.astype(np.float32))
    phase = np.arange(72) * np.pi / 36
    unit = np.array([np.cos(phase), np.sin(phase)])
    rims = []
    for contour in contours:
        if len(contour) < 30:
            continue
        center, (minor, major), angle = cv2.fitEllipse(contour)
        if minor < 15 or major > 53 or minor / major < .48:
            continue
        a = np.deg2rad(angle)
        rotation = np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])
        axes = np.array([[minor], [major]])
        boundary = np.array(center)[:, None] + rotation @ (unit * axes / 2)
        bx, by = np.rint(boundary).astype(int)
        if (bx.min() < 0 or by.min() < 0 or bx.max() >= mask.shape[1]
                or by.max() >= mask.shape[0] or not mask[by, bx].all()):
            continue
        normals = rotation @ (unit / axes)
        normals /= np.linalg.norm(normals, axis=0)
        samples = []
        for offset in (-2, -1, 0, 1, 2):
            px, py = np.float32(boundary + offset * normals)
            dx = cv2.remap(gx, px[None], py[None], cv2.INTER_LINEAR)[0]
            dy = cv2.remap(gy, px[None], py[None], cv2.INTER_LINEAR)[0]
            samples.append(abs(dx * normals[0] + dy * normals[1]))
        # Require edges following the ellipse around the footprint, beyond a single highlight.
        sectors = np.percentile(np.max(samples, axis=0).reshape(8, 9), 65, axis=1)
        if np.percentile(sectors, 25) > 5.5 and np.count_nonzero(sectors > 4) >= 7:
            rims.append((np.array(center), minor, major, rotation))
    return rims


def view_drops(image, outline, transform):
    """Use a local brightness / blue-yellow residual on the rectified slide."""
    box = cv2.perspectiveTransform(np.float32([outline]), transform)[0]
    x, y, width, height = cv2.boundingRect(box)
    crop_transform = np.array([[1, 0, -x], [0, 1, -y], [0, 0, 1]]) @ transform
    slide = cv2.warpPerspective(image, crop_transform, (width, height)).astype(np.float32)
    mask = np.zeros((height, width), np.uint8)
    cv2.fillConvexPoly(mask, np.int32(box - [x, y]), 255)
    # Exclude the reflecting glass rim (~2 mm) from both seed and centroid calculations.
    mask = cv2.erode(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (13, 13)),
                     borderType=cv2.BORDER_CONSTANT, borderValue=0) > 0
    smooth = cv2.GaussianBlur(slide, (0, 0), .7)
    gray = cv2.cvtColor(smooth, cv2.COLOR_BGR2GRAY)
    # Normalize local contrast to a common exposure before extracting bright reflection seeds.
    substrate = max(float(np.median(gray[mask])), 1)
    gain = 175 / substrate if substrate < 205 else 1
    residual = (smooth - cv2.GaussianBlur(slide, (0, 0), 9)) * gain
    light = residual.mean(axis=2)
    tint = residual[:, :, 0] - residual[:, :, 2]
    seeds = mask & ((light > 18) | (abs(tint) > 13.5))
    # A single drop can reflect the lights at opposite edges of its footprint.
    merged = cv2.dilate(seeds.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (21, 21)))
    count, labels = cv2.connectedComponents(merged)
    yy, xx = np.indices(mask.shape)
    # Limit the influence of saturated highlights; the surrounding rim determines the center.
    texture = np.clip(abs(light) - 6, 0, 18) + 1.2 * np.clip(abs(tint) - 6, 0, 14)
    strength = texture ** 1.2 * mask
    blue_red = smooth[:, :, 0] - smooth[:, :, 2]
    inverse = np.linalg.inv(crop_transform)
    shaded = list(shaded_footprints(gray, mask, blue_red))
    rims = None
    results = []

    def candidate(center, chroma, supported):
        bed = (center + [x, y] - MARGIN) / SCALE
        pixel = cv2.perspectiveTransform(np.float32([[center]]), inverse)[0, 0]
        return ViewDrop(pixel.tolist(), bed, float(chroma), supported)

    for center, chroma, _, supported in shaded:
        results.append(candidate(center, chroma, supported))
    for label in range(1, count):
        sy, sx = np.where(seeds & (labels == label))
        if len(sx) < 3:
            continue
        u, v = sx.mean(), sy.mean()
        for radius in (15, 13):
            weights = strength * (np.hypot(xx - u, yy - v) < radius)
            total = weights.sum()
            if total:
                u, v = (weights * xx).sum() / total, (weights * yy).sum() / total
        if any(cv2.pointPolygonTest(contour, (u, v), True) >= -3 for _, _, contour, _ in shaded):
            continue
        distance = np.hypot(xx - u, yy - v)
        inside = mask & (distance < 7.5)
        background = mask & (distance > 14) & (distance < 19)
        if not inside.any() or not background.any():
            continue
        chroma = np.median(blue_red[inside]) - np.median(blue_red[background])
        ry, rx = np.where(mask & (distance > 7) & (distance < 14) & (texture > 5))
        angles = np.arctan2(ry - v, rx - u)
        sectors = np.floor((angles + np.pi) * 4 / np.pi).astype(int) % 8
        supported = np.count_nonzero(np.bincount(sectors, minlength=8) >= 2)
        # A merged bright streak or an isolated glint cannot corroborate a drop footprint.
        narrow, wide = sorted((np.ptp(sx), np.ptp(sy)))
        compact = wide < 30
        two_dimensional = wide < 45 and wide + 1 <= 2 * (narrow + 1)
        rim_visible = supported >= 4 and (compact or two_dimensional)
        if rim_visible and (abs(chroma) <= 7 or not compact):
            rim_visible = has_refracted_detail(smooth.mean(2), distance, mask)
        center = np.array([u, v])
        if not rim_visible and abs(chroma) <= 7:
            if rims is None:
                luminance = cv2.cvtColor(slide.astype(np.uint8), cv2.COLOR_BGR2GRAY)
                rims = []
                for level in (180, 190):
                    normalized = cv2.convertScaleAbs(luminance, alpha=level / substrate)
                    rims.extend(larger_clear_rims(cv2.GaussianBlur(normalized, (3, 3), .7), mask))
            # The glint must lie inside one observable rim. Nearby competing rims stay unverified.
            enclosing = [point for point, minor, major, rotation in rims
                         if np.linalg.norm((rotation.T @ (center - point)) / [minor / 2, major / 2]) <= 1.15]
            if enclosing and np.ptp(enclosing, axis=0).max() < 3:
                center = np.mean(enclosing, axis=0)
                rim_visible = True
        results.append(candidate(center, chroma, rim_visible))
    return results


def appearance(chroma):
    if chroma > 7:
        return "blue"
    if chroma < -7:
        return "yellow"
    return "clear"


def match_views(first, second):
    """Only a unique, mutually supported correspondence may supply a bed position."""
    matches = [[j for j, other in enumerate(second) if np.linalg.norm(drop.bed_xy - other.bed_xy) <= 4]
               for drop in first]
    used = set()
    rows = []
    for i, drop in enumerate(first):
        row = {"color": appearance(drop.chroma), "status": "review", "bed_xy_mm": None,
               "pixels": [drop.pixel, None], "review_reason": "one_view"}
        candidates = matches[i]
        if len(candidates) == 1 and sum(candidates[0] in options for options in matches) == 1:
            j = candidates[0]
            used.add(j)
            other = second[j]
            row["pixels"][1] = other.pixel
            if not (drop.rim_visible and other.rim_visible):
                row["review_reason"] = "reflection"
            elif drop.chroma * other.chroma < 0 and abs(drop.chroma - other.chroma) > 14:
                row.update(color="unknown", review_reason="appearance")
            else:
                row.update(color=appearance((drop.chroma + other.chroma) / 2), status="matched",
                           bed_xy_mm=((drop.bed_xy + other.bed_xy) / 2).tolist())
                del row["review_reason"]
        elif candidates:
            row["review_reason"] = "ambiguous"
        rows.append((drop.bed_xy, row))

    for j, other in enumerate(second):
        if j not in used:
            reason = "ambiguous" if any(j in options for options in matches) else "one_view"
            rows.append((other.bed_xy, {"color": appearance(other.chroma), "status": "review",
                        "bed_xy_mm": None, "pixels": [None, other.pixel], "review_reason": reason}))

    # Number horizontally on the registered bed; the browser may reverse camera order.
    rows.sort(key=lambda item: (item[1]["status"] == "review", -item[0][0], item[0][1]))
    return [dict(id=i, **row) for i, (_, row) in enumerate(rows, 1)]


def detect_drops(images, profile=None):
    result, transforms = glass_geometry(images, profile)
    views = [view_drops(image, outline, transform)
             for image, outline, transform in zip(images, result["glass_outlines"], transforms)]
    result["drops"] = match_views(*views)
    matched = sum(row["status"] == "matched" for row in result["drops"])
    review = len(result["drops"]) - matched
    result["summary"] = f"Slide detected. Matched drops: {matched}. Candidates for review: {review}."
    return result
