"""Local stereo parallax calibration against independently measured printer focus coordinates.

A bed homography alone cannot measure depth. Work only with saved, synchronized views at
one camera pose. This produces an optical starting estimate, never an approved height.
"""

import hashlib
import json
import re
from typing import Annotated

import cv2
import numpy as np
from pydantic import Field, model_validator

from .camera_targets import CaptureID, Pixel, _read_raw_pair, measure_saved_targets, target_profile_path
from .cycle import Step
from .raman_focus import Height
from .vision_vendor.target_registration import register_target_pair

CalibrationID = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class StereoPoint(Step):
    run_id: CaptureID
    capture_id: CaptureID
    first_px: Pixel | None = None
    second_px: Pixel | None = None
    drop_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def correspondence(self):
        if self.drop_id is None:
            if self.first_px is None or self.second_px is None:
                raise ValueError("Mark the same visible point in both original frames or select a matched droplet.")
        elif self.first_px is not None or self.second_px is not None:
            raise ValueError("Choose either one matched droplet or two corresponding pixels.")
        return self


class ZReference(StereoPoint):
    focus_z_mm: Height = Field(description="Independently measured absolute printer Z at focus with this lens.")


class ZObservation(Step):
    calibration_id: CalibrationID
    point: StereoPoint


def _project(matrix, pixel):
    q = np.asarray(matrix, dtype=float) @ [*pixel, 1.]
    if not np.isfinite(q).all() or abs(q[2]) < 1e-9:
        raise ValueError("Invalid camera projection.")
    return q[:2] / q[2]


def _views(runner, point):
    if runner.store.get(point.run_id).get("chat_deleted"):
        raise ValueError("Choose a retained camera pair.")
    if point.drop_id is None:
        evidence, frames = _read_raw_pair(runner, point.run_id, point.capture_id)
        reg = register_target_pair(frames, evidence["camera_ids"], target_profile_path(runner.root))
        pixels = [point.first_px, point.second_px]
    else:
        evidence, _ = measure_saved_targets(runner, point.run_id, point.capture_id, None, None)
        reg = evidence["registration"]
        drop = next((d for d in evidence["drops"] if d["id"] == point.drop_id), None)
        if not drop or drop["status"] != "matched":
            raise ValueError("No unambiguous match for that droplet in both images.")
        pixels = [_project(np.linalg.inv(m), p) for m, p in zip(
            reg["pixel_to_bed_xy_mm"], drop["view_centers_xy_mm"], strict=True)]
    if evidence["mode"] != runner.mode:
        raise ValueError("Use camera evidence from the current operating mode.")
    mapped, pixel_error = [], 0.
    for i, (matrix, p) in enumerate(zip(reg["pixel_to_bed_xy_mm"], pixels, strict=True)):
        quad = np.float32([a["pixels"][i] for a in reg["anchors"]])
        if cv2.pointPolygonTest(quad, tuple(map(float, p)), False) < 0:
            raise ValueError("Use points within the A-D marks in both original images.")
        xy = _project(matrix, p)
        mapped.append(xy)
        # Local effect of a one-pixel marking error in each view, in projected bed mm.
        pixel_error += max(float(np.linalg.norm(_project(matrix, np.add(p, d)) - xy))
                           for d in ((1, 0), (0, 1), (-1, 0), (0, -1)))
    return reg["calibration_revision"], np.asarray(mapped), pixel_error


def _line(z, values):
    origin = z.mean()
    scale = float(np.sum((z - origin) ** 2))
    slope = (z - origin) @ values / scale
    return values.mean(axis=0) - slope * origin, slope


def _project_z(delta, intercept, slope):
    if np.linalg.norm(slope) < 1e-8:
        raise ValueError("The camera pair has no usable parallax over these reference heights.")
    return float((delta - intercept) @ slope / (slope @ slope))


def fit(z, pairs, pixel_error):
    """Small-range empirical model with independent leave-one-height-out validation."""
    z, pairs = np.asarray(z, dtype=float), np.asarray(pairs, dtype=float)
    if (len(z) < 3 or len(set(z)) != len(z) or pairs.shape != (len(z), 2, 2)
            or not np.isfinite(pairs).all() or not np.isfinite(z).all() or not np.isfinite(pixel_error)
            or pixel_error <= 0 or min(z) < 0 or np.min(np.diff(np.sort(z))) <= .004):
        raise ValueError("Use at least three distinct measured printer focus heights and valid paired points.")
    delta = pairs[:, 0] - pairs[:, 1]
    center = pairs.mean(axis=1)
    offset, slope = _line(z, delta)
    origin, drift = _line(z, center)
    per_mm = float(np.linalg.norm(slope))
    if per_mm * float(np.ptp(z)) <= 4 * pixel_error:
        raise ValueError("Too little stereo separation to resolve this Z range. Use the verified printer Z.")
    errors, side_errors = [], []
    for i, height in enumerate(z):
        keep = np.arange(len(z)) != i
        estimate = _project_z(delta[i], *_line(z[keep], delta[keep]))
        errors.append(abs(estimate - height))
        a, b = _line(z[keep], center[keep])
        side_errors.append(float(np.linalg.norm(center[i] - a - b * height)))
    residuals = np.linalg.norm(delta - (offset + np.outer(z, slope)), axis=1)
    if (max(errors) > .15 * float(np.ptp(z)) or max(residuals) > 2 * pixel_error
            or max(side_errors) > 2 * pixel_error):
        raise ValueError("Reference errors are too large. Check point matches, local XY, camera pose and actual Z.")
    return {"range_mm": [float(z.min()), float(z.max())], "intercept": offset.tolist(), "slope": slope.tolist(),
            "origin": origin.tolist(), "drift": drift.tolist(), "pixel_error_mm": pixel_error,
            "max_holdout_error_mm": max(errors), "reference_count": len(z)}


def predict(model, pair, pixel_error):
    delta = pair[0] - pair[1]
    offset, slope = np.array(model["intercept"]), np.array(model["slope"])
    z = _project_z(delta, offset, slope)
    lo, hi = model["range_mm"]
    if not lo - 1e-7 <= z <= hi + 1e-7:
        raise ValueError("Outside the reference range. No camera extrapolation.")
    noise = max(pixel_error, model["pixel_error_mm"])
    if np.linalg.norm(delta - offset - z * slope) > 2 * noise:
        raise ValueError("The stereo pair is inconsistent with the calibrated disparity direction.")
    center = pair.mean(axis=0)
    expected = np.array(model["origin"]) + z * np.array(model["drift"])
    if np.linalg.norm(center - expected) > 2 * noise:
        raise ValueError("Use a calibration from the same local position and camera pose.")
    # A diagnostic error scale, not a confidence bound or proof of physical clearance.
    error = model["max_holdout_error_mm"] + noise / float(np.linalg.norm(slope))
    if not np.isfinite([z, error]).all() or error >= .5 * (hi - lo):
        raise ValueError("Depth is too uncertain for this calibration. Use an actual printer Z.")
    return {"estimated_focus_z_mm": round(z, 3), "error_scale_mm": round(error, 4),
            "projected_center_xy_mm": center.round(3).tolist(), "range_mm": model["range_mm"],
            "clearance_verified": False, "can_move": False,
            "limits": "Local parallax estimate only. A droplet rim need not coincide with its optical focus."}


def _file(root, key):
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("Invalid stereo calibration identifier.")
    path = root.resolve() / "raman-z" / (key + ".json")
    if path.resolve() != path:
        raise ValueError("Unexpected stereo calibration path.")
    return path


def calibrate(runner, references, working_distance_mm):
    if len({r.capture_id for r in references}) != len(references):
        raise ValueError("Each reference must be a different saved camera pair.")
    pairs = [_views(runner, r) for r in references]
    if len({r[0] for r in pairs}) != 1:
        raise ValueError("Camera calibration changed while processing the references.")
    model = fit([r.focus_z_mm for r in references], [r[1] for r in pairs], max(r[2] for r in pairs))
    data = {"version": 1, "mode": runner.mode, "camera_revision": pairs[0][0], "model": model,
            "working_distance_mm": working_distance_mm, "references": [r.model_dump(exclude_none=True) for r in references]}
    raw = json.dumps(data, sort_keys=True, allow_nan=False).encode()
    key = hashlib.sha256(raw).hexdigest()
    path = _file(runner.root, key)
    path.parent.mkdir(exist_ok=True)
    try:
        with path.open("xb") as out:
            out.write(raw)
    except FileExistsError:
        if path.read_bytes() != raw:
            raise ValueError("Stored calibration changed. Check the local evidence.")
    return {"mode": runner.mode, "calibration_id": key, "camera_revision": pairs[0][0],
            "reference_count": len(pairs), "range_mm": model["range_mm"], "working_distance_mm": working_distance_mm,
            "max_holdout_error_mm": model["max_holdout_error_mm"], "active_profile_changed": False,
            "next": "Validate on an independent saved pair at this location using estimate_raman_z."}


def estimate(runner, observation, working_distance_mm):
    key = observation.calibration_id
    try:
        with _file(runner.root, key).open("rb") as stream:
            raw = stream.read(65537)
    except FileNotFoundError:
        raise ValueError("Unknown local calibration. Use calibrate_raman_z with measured focus references.") from None
    if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != key:
        raise ValueError("The stored calibration differs from its original content.")
    data = json.loads(raw)
    if (data["version"] != 1 or data["mode"] != runner.mode
            or data["working_distance_mm"] != working_distance_mm):
        raise ValueError("Calibration mode or fitted lens differs. Collect matching local references.")
    if observation.point.capture_id in {row["capture_id"] for row in data["references"]}:
        raise ValueError("Use an independent pair, not a calibration reference.")
    revision, views, error = _views(runner, observation.point)
    if revision != data["camera_revision"]:
        raise ValueError("The A-D map or camera order changed. Repeat the height calibration.")
    return {"mode": runner.mode, "calibration_id": key, "working_distance_mm": working_distance_mm,
            "capture_id": observation.point.capture_id, **predict(data["model"], views, error)}
