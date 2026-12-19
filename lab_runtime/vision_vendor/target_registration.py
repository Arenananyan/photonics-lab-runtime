"""Measure the marked sheet in a raw stereo pair using a lab's local planar profile."""

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

from .registration import IMAGE_SIZE


def _quad(anchors, key):
    points = np.asarray([anchor[key] for anchor in anchors], dtype=np.float32)
    if points.shape != (4, 2) or not np.isfinite(points).all() or not cv2.isContourConvex(points):
        raise ValueError(f"Expected four finite corners in A–D order for {key}.")
    # Reject nearly collinear points, which cannot locate features between the marks reliably.
    edges = np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1)
    if cv2.contourArea(points) < 0.05 * edges.max() ** 2:
        raise ValueError(f"The A–D quadrilateral for {key} is too thin for planar registration.")
    return points


def load_target_profile(profile_path):
    if not profile_path:
        raise ValueError("Configure the local A–D target bed profile.")
    try:
        path = Path(profile_path)
        data = path.read_bytes()
        profile = json.loads(data)
        if profile["image_size"] != list(IMAGE_SIZE) or [a["mark"] for a in profile["anchors"]] != list("ABCD"):
            raise ValueError("Expected a Full HD target profile with four anchors in A–D order.")
        filename = profile["mark_templates"]
        if not isinstance(filename, str) or Path(filename).name != filename or not filename.lower().endswith(".png"):
            raise ValueError("Use a sibling PNG file for the A–D mark templates.")
        template_file = path.with_name(filename)
        if template_file.resolve().parent != path.resolve().parent:
            raise ValueError("Keep the A–D mark templates beside the target profile.")
        raw = template_file.read_bytes()
        tiles = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
        if tiles is None or tiles.shape != (38, 76):
            raise ValueError("Expected eight 19 × 19 pixel mark templates in two rows.")
        world = _quad(profile["anchors"], "xy_mm")
        expected = [_quad(profile["anchors"], key) for key in ("first_px", "second_px")]
        ids = profile["camera_ids"]
        if not isinstance(ids, list) or len(ids) != 2 or not all(isinstance(i, str) and i.strip() for i in ids) or ids[0] == ids[1]:
            raise ValueError("The target profile needs two distinct camera identities.")
    except (OSError, KeyError, TypeError, UnicodeError, json.JSONDecodeError, cv2.error) as err:
        raise ValueError("Could not read the local A–D target profile and its template image.") from err
    return ids, world, expected, tiles, hashlib.sha256(data + raw).hexdigest()


def _unique_peak(search, template, label):
    if float(template.std()) < 1:
        raise ValueError(f"Reference mark {label} has no distinctive template.")
    scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (u, v) = cv2.minMaxLoc(scores)
    # Adjacent responses describe the same physical dot.
    scores[max(v-3, 0):v+4, max(u-3, 0):u+4] = -1
    if score < 0.65 or score - float(scores.max()) < 0.10:
        raise ValueError(f"Reference mark {label} is missing or ambiguous; check lighting and framing.")
    return u, v, score


def _observed_point(gray, template, expected, label):
    # Search beyond the accepted displacement so a large or ambiguous movement is visible.
    x, y = np.rint(expected).astype(int)
    if not (21 <= x < gray.shape[1] - 21 and 21 <= y < gray.shape[0] - 21):
        raise ValueError(f"Reference mark {label} is too close to the frame boundary.")
    u, v, score = _unique_peak(gray[y-21:y+22, x-21:x+22], template, label)
    delta = np.array([u-12, v-12])
    if np.linalg.norm(delta) > 10:
        raise ValueError(f"Reference mark {label} moved too far; check the sheet and camera mounting.")
    return expected + delta, score


def register_target_pair(images, camera_ids, profile_path):
    """Return fresh pixel-to-bed homographies in capture order and all eight observed marks."""
    return register_loaded_pair(images, camera_ids, load_target_profile(profile_path))


def register_loaded_pair(images, camera_ids, profile):
    """Apply the ordinary registration checks to an installed or proposed profile."""
    ids, world, expected, tiles, revision = profile
    if list(camera_ids or []) != ids:
        raise ValueError("The target calibration camera identities or order differ from this capture.")
    if len(images) != 2 or any(not isinstance(im, np.ndarray) or im.dtype != np.uint8 or
                               im.shape != (IMAGE_SIZE[1], IMAGE_SIZE[0], 3) for im in images):
        raise ValueError("Target measurement requires two original Full HD BGR frames.")
    anchors = [{"mark": letter, "xy_mm": point.tolist(), "pixels": [], "scores": []}
               for letter, point in zip("ABCD", world)]
    maps = []
    for i, im in enumerate(images):
        gray = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        observed, scores = [], []
        for j, anchor in enumerate(anchors):
            template = tiles[19*i:19*(i+1), 19*j:19*(j+1)]
            point, score = _observed_point(gray, template, expected[i][j], f"{anchor['mark']} in camera {i+1}")
            observed.append(point)
            scores.append(score)
            anchor["pixels"].append(point.tolist())
            anchor["scores"].append(float(score))
        shifts = observed - expected[i]
        # In a darker frame a single mark may have weak contrast. Its position must agree
        # with the translation measured independently from the other three marks.
        if (sum(score >= 0.77 for score in scores) < 3 or
                np.max(np.linalg.norm(shifts - np.median(shifts, axis=0), axis=1)) > 3):
            raise ValueError(f"The four marks in camera {i+1} do not agree. Check lighting or recalibrate.")
        points = np.array(observed, np.float32)
        if not cv2.isContourConvex(points):
            raise ValueError(f"The detected marks in camera {i+1} do not enclose a valid sheet.")
        maps.append(cv2.getPerspectiveTransform(points, world).tolist())
    return {"camera_ids": ids, "pixel_to_bed_xy_mm": maps, "anchors": anchors, "calibration_revision": revision}
