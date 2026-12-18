"""Read archived raw camera pairs and measure features on their marked bed plane."""

import json
import os
from pathlib import Path
from typing import Annotated

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .vision_vendor import target_glass
from .vision_vendor.target_measurement import measure_reviewed_targets
from .vision_vendor.target_registration import register_target_pair
from .vision_vendor.target_rims import detect_target_rims


CaptureID = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
Pixel = Annotated[list[Annotated[float, Field(allow_inf_nan=False, strict=True)]], Field(min_length=2, max_length=2)]
GlassCorners = Annotated[list[Annotated[list[Pixel], Field(min_length=4, max_length=4)]], Field(min_length=2, max_length=2)]
RimPixels = Annotated[list[Pixel], Field(max_length=256)]


class DropletRim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_px: RimPixels
    second_px: RimPixels


DropletRims = Annotated[list[DropletRim], Field(max_length=64)]


def _read_raw_pair(runner, run_id, capture_id):
    run = runner.store.get(run_id)
    observation = next((o for o in run["observations"] if o.get("capture_id") == capture_id), None)
    cycle_pair = (run.get("protocol") == "custom_cycle" and observation
                  and run.get("approved_revision") == run.get("revision") and run.get("revision")
                  and any(route.get("action") == "camera_pair" and route.get("leg") == observation.get("leg")
                          and route.get("camera_ids") == observation.get("camera_ids")
                          for route in (run.get("plan") or {}).get("routes", [])))
    if not observation or run["status"] != "completed" or not (run.get("protocol") == "capture_camera_pair" or cycle_pair):
        raise ValueError("Select a completed raw pair from capture_camera_pair, set_camera_exposure or a camera_pair step.")
    relative = Path("runs", run_id, "captures", capture_id)
    root = runner.root.resolve()
    directory = root / relative
    if directory.resolve() != directory:
        raise ValueError("Unexpected camera capture directory.")
    archive = directory / "evidence.json"
    if archive.resolve() != archive:
        raise ValueError("Unexpected camera evidence path.")
    evidence = json.loads(archive.read_bytes())
    if (evidence.get("kind") != "raw_pair" or evidence.get("registered") is not False or
            evidence.get("mode") != run["mode"] or any(evidence.get(k) != observation.get(k)
            for k in ("capture_id", "camera_ids", "images", "frame_times"))):
        raise ValueError("Saved camera evidence does not match the experiment.")
    times = np.asarray(evidence["frame_times"], dtype=float)
    if times.shape != (2,) or not np.isfinite(times).all() or abs(times[0]-times[1]) > .101:
        raise ValueError("A synchronized camera pair is required.")
    expected = [[(relative / f"camera-{i}.{suffix}").as_posix() for i in (1, 2)] for suffix in ("png", "jpg")]
    if evidence["images"] not in expected:
        raise ValueError("The original two numbered camera images are required.")
    frames = []
    for name in evidence["images"]:
        path = root / name
        if path.resolve() != path:
            raise ValueError("Unexpected camera image path.")
        frame = cv2.imread(str(path))
        if frame is None:
            raise ValueError("The archived original camera image could not be opened.")
        frames.append(frame)
    return evidence, frames


def target_profile_path(root):
    return Path(os.getenv("LAB_TARGET_BED_PROFILE") or root / "target-calibration" / "bed-plane.json")


def measure_saved_targets(runner, run_id, capture_id, corners, rims):
    evidence, images = _read_raw_pair(runner, run_id, capture_id)
    path = target_profile_path(runner.root)
    if not path.is_file():
        raise ValueError("Install this lab's bed-plane.json and its mark templates in target-calibration, "
                         "or set LAB_TARGET_BED_PROFILE on the service.")
    registration = register_target_pair(images, evidence["camera_ids"], path)
    maps = registration["pixel_to_bed_xy_mm"]
    if corners is None:
        corners = target_glass.detect_target_glass(images, maps)
    for i, box in enumerate(corners):
        bed = np.float32([a["pixels"][i] for a in registration["anchors"]])
        if any(cv2.pointPolygonTest(bed, (float(p[0]), float(p[1])), False) < 0 for p in box):
            raise ValueError("Glass corners must lie inside the calibrated A–D region in both views.")
    if rims is None:
        # Bound the search to an independently validated glass polygon in each view.
        measure_reviewed_targets(images, maps, corners, [])
        traces = detect_target_rims(images, maps, corners)
    else:
        traces = [r.model_dump() for r in rims]
    measured = measure_reviewed_targets(images, maps, corners, traces)
    result = {**measured, "run_id": run_id, "capture_id": capture_id, "mode": evidence["mode"],
              "registration": registration, "frame_times": evidence["frame_times"],
              "rim_source": "camera_detection" if rims is None else "supplied_pixel_traces"}
    annotated = []
    for view, (im, h, box) in enumerate(zip(images, maps, corners, strict=True)):
        cv2.polylines(im, [np.rint(box).astype(np.int32)], True, (74, 202, 58), 2, cv2.LINE_AA)
        for drop in measured["drops"]:
            if drop["status"] != "matched":
                continue
            xy = np.float64([[drop["view_centers_xy_mm"][view]]])
            u, v = np.rint(cv2.perspectiveTransform(xy, np.linalg.inv(h))[0, 0]).astype(int)
            cv2.circle(im, (u, v), 15, (0, 220, 255), 2, cv2.LINE_AA)
            cv2.putText(im, str(drop["id"]), (u+17, v-4), cv2.FONT_HERSHEY_SIMPLEX,
                        .7, (0, 220, 255), 2, cv2.LINE_AA)
        ok, jpeg = cv2.imencode(".jpg", im)
        if not ok:
            raise ValueError("Could not render the camera overlay.")
        annotated.append(jpeg.tobytes())
    return result, annotated
