"""Refit an existing A–D bed plane from two idle, archived stereo pairs."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import cv2
import numpy as np

from .camera_targets import _read_raw_pair, target_profile_path
from .optics import camera_ids
from .vision_vendor.registration import IMAGE_SIZE
from .vision_vendor.target_registration import _unique_peak, load_target_profile, register_loaded_pair


def _locate(frame, expected, templates, camera):
    """Wider search is only used for the fit. Keep windows separated and labels fixed."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    spacing = np.linalg.norm(expected[:, None] - expected[None, :], axis=2)
    pairs = np.triu_indices(4, 1)
    radius = min(180, int(spacing[pairs].min() / 3))
    found = []
    for j, (x, y) in enumerate(np.rint(expected).astype(int)):
        r = radius + 9
        left, top = max(0, x-r), max(0, y-r)
        search = gray[top:y+r+1, left:x+r+1]
        if min(search.shape) < 19:
            raise ValueError("Expected A–D marks must be in the original frame.")
        u, v, _ = _unique_peak(search, templates[:, 19*j:19*(j+1)], f"{'ABCD'[j]} in camera {camera}")
        found.append([left + u + 9, top + v + 9])
    points = np.float32(found)
    distances = np.linalg.norm(points[:, None] - points[None, :], axis=2)
    if (not cv2.isContourConvex(points)
            or cv2.contourArea(points, oriented=True) * cv2.contourArea(expected, oriented=True) <= 0
            or np.max(np.abs(distances[pairs] / spacing[pairs] - 1)) > .10):
        raise ValueError(f"Camera {camera} A–D geometry changed too much. Check the sheet and mounting.")
    return points


def _source(runner, run, ids):
    if (run["status"] != "completed" or run["protocol"] != "capture_camera_pair"
            or run["mode"] != runner.mode or run.get("chat_deleted") or len(run["observations"]) != 1):
        raise ValueError("Take two consecutive raw camera pairs at the same stationary pose.")
    rid, cid = run["id"], run["observations"][0]["capture_id"]
    evidence, frames = _read_raw_pair(runner, rid, cid)
    if evidence["camera_ids"] != ids:
        raise ValueError("The capture camera identities or order differ from the A–D profile.")
    if any(frame.shape != (IMAGE_SIZE[1], IMAGE_SIZE[0], 3) for frame in frames):
        raise ValueError("Recalibration requires original Full HD images.")
    source = {"run_id": rid, "capture_id": cid, "frame_times": evidence["frame_times"],
              "images": evidence["images"],
              "sha256": [hashlib.sha256((runner.root / name).read_bytes()).hexdigest()
                         for name in evidence["images"]]}
    return source, frames


def _verify(fit, check, proposed):
    ids, world, expected, _, _ = proposed
    fitted = register_loaded_pair(fit, ids, proposed)
    checked = register_loaded_pair(check, ids, proposed)
    # Four points determine the fit exactly. Test the original fit on the other
    # exposure, without estimating a new mapping for the error calculation.
    residuals, shifts = [], []
    for i, matrix in enumerate(fitted["pixel_to_bed_xy_mm"]):
        observed = np.float32([a["pixels"][i] for a in checked["anchors"]])
        measured = cv2.perspectiveTransform(observed[None], np.float64(matrix))[0]
        residuals.append(float(np.linalg.norm(measured - world, axis=1).max()))
        shifts.append(float(np.linalg.norm(observed - expected[i], axis=1).max()))
    if not np.isfinite(residuals).all() or max(residuals) > 1.0 or max(shifts) > 2.0:
        raise ValueError("The independent A–D check moved more than 2 pixels or 1 mm. Keep the bed still.")
    validation = {"max_repeat_error_mm": residuals, "max_shift_px": shifts,
                  "check_scores": [a["scores"] for a in checked["anchors"]]}
    return fitted, validation


def _install(path, old_bytes, old_revision, new_bytes, revision):
    """Keep the original, immutable PNG. Replace only the referencing JSON atomically."""
    backup = path.with_name(f"{path.stem}.before-{old_revision}.json")
    if backup.is_symlink():
        raise ValueError("Unexpected calibration backup link.")
    if backup.exists():
        if backup.read_bytes() != old_bytes:
            raise ValueError("The existing calibration backup differs. No changes made.")
    else:
        with backup.open("xb") as stream:
            stream.write(old_bytes)
            stream.flush()
            os.fsync(stream.fileno())
    with NamedTemporaryFile(dir=path.parent, suffix=".json", delete=False) as stream:
        temp = Path(stream.name)
    try:
        with temp.open("wb") as stream:
            stream.write(new_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        if load_target_profile(temp)[-1] != revision or load_target_profile(path)[-1] != old_revision:
            raise ValueError("Calibration changed during review. Preview again.")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return backup.name


def recalibrate(runner, confirm_revision=None):
    """Caller holds the journal lock. No device I/O, arbitrary paths or writable tool offsets."""
    runner.require_idle_lab()
    path = target_profile_path(runner.root)
    if not path.is_file() or path.is_symlink():
        raise ValueError("An existing local A–D profile and its templates are required.")
    old_bytes = path.read_bytes()
    ids, world, expected, tiles, previous = load_target_profile(path)
    if runner.mode == "hardware" and camera_ids() != ids:
        raise ValueError("The configured camera order differs from the A–D profile.")
    prior = json.loads(old_bytes)
    template_bytes = path.with_name(prior["mark_templates"]).read_bytes()
    if hashlib.sha256(old_bytes + template_bytes).hexdigest() != previous:
        raise ValueError("The A–D profile changed. Preview again.")
    latest = runner.store.runs()[:2]
    if len(latest) != 2:
        raise ValueError("Take two consecutive raw camera pairs at the same stationary pose.")
    fit, images = _source(runner, latest[1], ids)
    check, holdout = _source(runner, latest[0], ids)
    if (fit["capture_id"] == check["capture_id"] or max(fit["frame_times"]) >= min(check["frame_times"])
            or any(np.array_equal(a, b) for a, b in zip(images, holdout))):
        raise ValueError("Use two independent, time-ordered camera pairs.")
    centers = [_locate(im, expected[i], tiles[19*i:19*(i+1)], i+1) for i, im in enumerate(images)]
    fitted, validation = _verify(images, holdout, (ids, world, centers, tiles, previous))
    anchors = [{"mark": a["mark"], "xy_mm": a["xy_mm"], "first_px": a["pixels"][0],
                "second_px": a["pixels"][1]} for a in fitted["anchors"]]
    profile = {"scope": "XY on the marked bed plane only. Does not measure height.",
               "image_size": list(IMAGE_SIZE), "camera_ids": ids, "anchors": anchors,
               "mark_templates": prior["mark_templates"], "previous_revision": previous,
               "pixel_to_bed_xy_mm": fitted["pixel_to_bed_xy_mm"],
               "source_captures": {"fit": fit, "check": check}, "validation": validation}
    data = (json.dumps(profile, indent=2, allow_nan=False) + "\n").encode("utf-8")
    revision = hashlib.sha256(data + template_bytes).hexdigest()
    result = {"mode": runner.mode, "saved": False, "previous_revision": previous,
              "proposed_revision": revision, "anchors": fitted["anchors"], "validation": validation,
              "source_captures": {"fit": fit["capture_id"], "check": check["capture_id"]},
              "scope": profile["scope"]}
    if confirm_revision is not None:
        if confirm_revision != revision:
            raise ValueError("The reviewed A–D fit, frames or profile changed. Preview again.")
        backup = _install(path, old_bytes, previous, data, revision)
        result.update(saved=True, calibration_revision=revision, backup=backup)
    return result
