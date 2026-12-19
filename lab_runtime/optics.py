"""Mac-owned stereo acquisition, registered liquid observations, and opt-in simulations."""

import hashlib
import json
import math
import os
import platform
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import cv2
import numpy as np

from .vision_vendor.glass_slide import SCALE, detect_glass
from .vision_vendor.registration import (
    CAPTURE_POSE,
)
from .vision_vendor.registration import (
    calibration_revision as bed_revision,
)
from .vision_vendor.slide_drops import detect_drops, ellipse_kernel
from .hardware.windows_cameras import list_cameras as windows_cameras
from .hardware.windows_cameras import assigned_pair_present, capture_external_pair
from .hardware import windows_cameras as windows_driver

VENDOR = Path(__file__).with_name("vision_vendor")
_COMPILER_LOCK = threading.Lock()
SIM_PROJECTIONS = [
    [[4.0, 0.2, -174], [0.07, 4.0, -218], [0, 0, 1]],
    [[4.2, -0.2, -161], [-0.12, 3.7, -177], [0, 0, 1]],
]


def camera_ids():
    return [os.environ.get("LAB_CAMERA_1", ""), os.environ.get("LAB_CAMERA_2", "")]


def calibration_revision():
    """Bind the calibration and configured camera identities into the device plan."""
    data = json.dumps([bed_revision(), camera_ids()])
    return hashlib.sha256(data.encode()).hexdigest()


def project(matrix, points):
    return cv2.perspectiveTransform(
        np.float32([points]), np.asarray(matrix, dtype=float)
    )[0]


def finite_vector(value, length):
    return (
        isinstance(value, (tuple, list))
        and len(value) == length
        and all(type(item) in (int, float) and math.isfinite(item) for item in value)
    )


def checked_pose(reader):
    value = reader()
    if (
        not finite_vector(value.get("capture_pose"), 3)
        or math.dist(value["capture_pose"], CAPTURE_POSE) > 0.005
        or not finite_vector([value.get("motion_time")], 1)
    ):
        raise ValueError(
            "Capture requires the stationary, registered printer pose and a motion timestamp."
        )
    return value


def local_patch(image, bed_to_image, center):
    """Warp the same bed square into a common metric plane in both images."""
    offset = 36
    x, y = center
    bed_to_local = np.array(
        [[SCALE, 0, offset - x * SCALE], [0, SCALE, offset - y * SCALE], [0, 0, 1]]
    )
    warp = bed_to_local @ np.linalg.inv(bed_to_image)
    return cv2.warpPerspective(image, warp, (2 * offset + 1, 2 * offset + 1))


def change_area(sample, baseline):
    """Estimate visible changed footprint on the plane in mm²; reject clipped or ambiguous borders."""
    if sample is None or baseline is None:
        return None
    height, width = sample.shape[:2]
    center = (width // 2, height // 2)
    yy, xx = np.indices((height, width))
    distance = np.hypot(xx - center[0], yy - center[1])
    ring = distance > 0.43 * width
    # Graph paper is periodic; limit translation search to a fraction of one grid cell.
    # Fit only background pixels so refraction inside the drop cannot shift its own reference.
    ring &= (xx >= 5) & (yy >= 5) & (xx < width - 5) & (yy < height - 5)
    bx, by = xx[ring], yy[ring]
    fixed = baseline[by, bx].astype(np.float32)
    aligned = sample
    best = float("inf")
    for dy in range(-4, 5):
        for dx in range(-4, 5):
            delta = sample[by + dy, bx + dx].astype(np.float32) - fixed
            photometric = delta - np.median(delta, axis=0)
            error = np.mean(np.minimum(np.abs(photometric), 15)) + 0.025 * (
                abs(dx) + abs(dy)
            )
            if error < best:
                best = error
                displacement = (dx, dy)
    if best > 8:
        return None
    if displacement != (0, 0):
        affine = np.float32([[1, 0, displacement[0]], [0, 1, displacement[1]]])
        aligned = cv2.warpAffine(
            sample,
            affine,
            (width, height),
            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_REPLICATE,
        )
    sample = aligned
    if np.mean(np.max(sample, axis=2) >= 252) > 0.25:
        return None
    difference = cv2.GaussianBlur(
        sample.astype(np.float32) - baseline.astype(np.float32), (3, 3), 0.8
    )
    difference -= np.median(difference[ring], axis=0)
    residual = np.linalg.norm(difference, axis=2)
    threshold = max(12, np.percentile(residual[ring], 97) * 1.7)
    # A closed rim can contain clear substrate-coloured pixels. Fill only an observed contour.
    mask = cv2.morphologyEx(
        np.uint8(residual > threshold), cv2.MORPH_CLOSE, ellipse_kernel(3)
    )
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        pixels = cv2.contourArea(contour)
        if pixels < 20 or cv2.pointPolygonTest(contour, center, True) < -1:
            continue
        boundary = contour.reshape(-1, 2)
        if np.any(np.linalg.norm(boundary - np.array(center), axis=1) >= 0.42 * width):
            continue
        if pixels < 0.60 * cv2.contourArea(cv2.convexHull(contour)):
            continue
        candidates.append(pixels / SCALE**2)
    return candidates[0] if len(candidates) == 1 else None


def color_area(sample, baseline):
    """Area of a closed chromatic boundary distinguishable from both slide and blank."""
    y, x = np.indices(sample.shape[:2])
    center = (sample.shape[1] // 2, sample.shape[0] // 2)
    radius = np.hypot(x - center[0], y - center[1])
    ring = (radius > 19) & (radius < 25)

    def chroma(frame):
        br = frame[:, :, 0].astype(float) - frame[:, :, 2]
        return br - np.median(br[ring])

    dye = chroma(sample)
    sign_strength = np.median(dye[radius < 6])
    blank_strength = np.median(chroma(baseline)[radius < 6])
    if abs(sign_strength) < 7 or abs(sign_strength - blank_strength) < 0.60 * abs(
        sign_strength
    ):
        return None
    noise = np.median(abs(dye[ring]))
    threshold = max(3, 0.25 * abs(sign_strength), 2.5 * noise)
    mask = np.uint8((radius < 22) & (dye * np.sign(sign_strength) > threshold))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, ellipse_kernel(3))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        if cv2.pointPolygonTest(contour, center, True) < 0:
            continue
        area = cv2.contourArea(contour)
        if area < 20 or area < 0.65 * cv2.contourArea(cv2.convexHull(contour)):
            continue
        if (
            np.max(np.linalg.norm(contour.reshape(-1, 2) - np.array(center), axis=1))
            > 21
        ):
            continue
        return area / SCALE**2
    return None


def analyze_pair(images, profile=None, reference=None, target=None):
    """A reference is (empty_frames, bed_to_image matrices) from this run and camera order."""
    geometry = detect_drops(images, profile)
    projections = geometry["bed_to_image"]
    corners = [
        project(np.linalg.inv(p), box).tolist()
        for p, box in zip(projections, geometry["glass_outlines"])
    ]
    obscured = False
    for image, outline in zip(images, geometry["glass_outlines"]):
        mask = np.zeros(image.shape[:2], np.uint8)
        cv2.fillConvexPoly(mask, np.int32(outline), 255)
        values = image[mask != 0]
        if (
            np.mean(values.min(axis=1) >= 249) > 0.25
            or np.mean(values.max(axis=1) < 10) > 0.25
        ):
            obscured = True
    rows = []
    for row in geometry["drops"]:
        center = row["bed_xy_mm"]
        areas = [None, None]
        if center and reference:
            frames, matrices = reference
            for i in range(2):
                # Use each view's observed center when measuring that view's boundary.
                xy = project(np.linalg.inv(projections[i]), [row["pixels"][i]])[0]
                current = local_patch(images[i], projections[i], xy)
                baseline = local_patch(frames[i], matrices[i], xy)
                if row["color"] in {"yellow", "blue"}:
                    areas[i] = color_area(current, baseline)
                if areas[i] is None:
                    areas[i] = change_area(current, baseline)
        reliable = all(a is not None for a in areas)
        if reliable:
            reliable = abs(areas[0] - areas[1]) <= max(0.8, 0.30 * max(areas))
        rows.append(
            dict(
                row,
                center_xy=center,
                area_mm2=float(np.mean(areas)) if reliable else None,
                area_view_difference_mm2=abs(areas[0] - areas[1]) if reliable else None,
                view_areas_mm2=areas,
                uncertainty=(
                    None
                    if reliable
                    else row.get("review_reason")
                    or "Visible footprint boundary was not independently resolved in both views."
                ),
            )
        )
    center_uncertain = any(row["status"] != "matched" for row in rows) or (
        not rows and obscured
    )
    uncertain = center_uncertain or any(row["area_mm2"] is None for row in rows)
    return {
        "glass_pixels": geometry["glass_outlines"],
        "glass_outlines": geometry["glass_outlines"],
        "slide_polygon_xy": corners[0],
        "slide_polygons_xy": corners,
        "slide_center_xy": geometry["bed_xy_mm"],
        "glass_center_xy": geometry["bed_xy_mm"],
        "camera_order": geometry["camera_order"],
        "bed_to_image": projections,
        "drops": rows,
        "quality": "uncertain" if uncertain else "ok",
        "center_quality": "uncertain" if center_uncertain else "ok",
        "uncertainty": "Slide visibility is insufficient to confirm an empty slide."
        if obscured and not rows
        else None,
        "target_pixels": (
            [project(m, [target])[0].tolist() for m in projections]
            if target
            else [None, None]
        ),
    }


def simulation_frames(kind, index, scenario, target):
    """Deterministic synthetic source. Derive the visible area from each rendered footprint."""
    width, height = 640, 360
    center = list(target)
    index = max(0, index)
    sequences = {
        "fast": [7, 4.8, 3.5, 2.5, 2.3, 2.2],
        "stable": [5] * 8,
        "mixed": [6, 5.5, 4.1, 3.1, 2.8, 2.8, 2.8],
    }
    series = sequences.get(scenario, sequences["mixed"])
    radius = series[min(index, len(series) - 1)]
    glare = scenario == "glare" and index in (1, 2)
    if scenario in ("offset", "shift"):
        center[0] += 9
    corners = [[82, 87.3], [158, 87.3], [158, 112.7], [82, 112.7]]
    frames, glass, pixels, areas = [], [], [], []
    for i, projection in enumerate(SIM_PROJECTIONS):
        image = np.full((height, width, 3), (197, 205, 208), np.uint8)
        for x in range(0, width, 20):
            cv2.line(image, (x, 0), (x, height), (174, 183, 181), 1)
        for y in range(0, height, 20):
            cv2.line(image, (0, y), (width, y), (174, 183, 181), 1)
        border = project(projection, corners)
        glass.append(border.tolist())
        cv2.polylines(image, [np.int32(border)], True, (109, 123, 127), 2, cv2.LINE_AA)
        cu, cv = project(projection, [center])[0].tolist()
        pixels.append([cu, cv])
        if kind != "reference":
            angles = np.linspace(0, 2 * np.pi, 120, endpoint=False)
            circle = np.column_stack(
                (
                    center[0] + radius * np.cos(angles),
                    center[1] + radius * 0.78 * np.sin(angles),
                )
            )
            mask = np.zeros((height, width), np.uint8)
            cv2.fillPoly(mask, [np.int32(np.rint(project(projection, circle)))], 255)
            image[mask > 0] = (103, 164, 193)
            contours, _ = cv2.findContours(
                mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            if contours:
                area = cv2.contourArea(contours[0]) / abs(np.linalg.det(np.asarray(projection)[:2, :2]))
                areas.append(round(float(area), 2))
            else:
                pixels[-1] = None
                areas.append(None)
            if glare and i == 1:
                pixels[-1] = areas[-1] = None
                cv2.rectangle(
                    image,
                    (int(cu) - 43, int(cv) - 28),
                    (int(cu) + 43, int(cv) + 28),
                    (255, 255, 255),
                    -1,
                )
        cv2.putText(
            image,
            "SIMULATION",
            (20, 32),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (73, 82, 70),
            2,
        )
        frames.append(image)
    drops = []
    uncertain = False
    if kind != "reference" and any(pixel is not None for pixel in pixels):
        uncertain = any(pixel is None for pixel in pixels)
        reason = "One-camera glare obscures the drop." if glare else "Drop is outside one camera's view."
        drops.append(
            {
                "id": 1,
                "status": "review" if uncertain else "matched",
                "color": "clear",
                "pixels": pixels,
                "center_xy": None if uncertain else center,
                "bed_xy_mm": None if uncertain else center,
                "area_mm2": None if uncertain else sum(areas) / 2,
                "view_areas_mm2": areas,
                "uncertainty": reason if uncertain else None,
            }
        )
    return frames, {
        "slide_center_xy": [120.0, 100.0],
        "glass_center_xy": [120.0, 100.0],
        "slide_polygon_xy": corners,
        "slide_polygons_xy": [corners, corners],
        "glass_pixels": glass,
        "glass_outlines": glass,
        "bed_to_image": SIM_PROJECTIONS,
        "camera_order": [0, 1],
        "target_pixels": [project(m, [target])[0].tolist() for m in SIM_PROJECTIONS],
        "drops": drops,
        "quality": "uncertain" if uncertain else "ok",
        "center_quality": "uncertain" if uncertain else "ok",
    }


def native_helper(data_dir):
    source = VENDOR / "CapturePair.swift"
    if platform.system() != "Darwin":
        raise RuntimeError("Live stereo capture requires the lab Mac.")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    binary = Path(data_dir) / "native" / ("capture-pair-" + digest)
    with _COMPILER_LOCK:
        if not binary.is_file():
            binary.parent.mkdir(parents=True, exist_ok=True)
            temp = binary.with_suffix("." + uuid.uuid4().hex)
            subprocess.run(
                [
                    "xcrun",
                    "swiftc",
                    "-swift-version",
                    "5",
                    str(source),
                    "-o",
                    str(temp),
                ],
                check=True,
                capture_output=True,
                timeout=90,
            )
            os.replace(temp, binary)
    return str(binary)


class Camera:
    def __init__(self, mode, data_dir, pose_reader=None):
        self.mode = mode
        self.data_dir = Path(data_dir)
        self.pose_reader = pose_reader
        self.lock = threading.Lock()
        self._inventory_lock = threading.Lock()
        self._inventory_until = 0.0
        self._inventory = {}

    def _exposure_targets(self, ids):
        path = self.data_dir / "camera-exposure.json"
        if not path.is_file():
            return {}
        saved = json.loads(path.read_bytes())
        targets = saved["exposure_targets"]
        if saved["mode"] != self.mode or set(ids) != set(targets):
            return {}
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in targets.values()):
            raise ValueError("Invalid saved camera exposure settings.")
        return targets

    def _save_exposure(self, targets):
        self.data_dir.mkdir(exist_ok=True, parents=True)
        with tempfile.NamedTemporaryFile("w", delete=False, dir=self.data_dir, encoding="utf-8") as f:
            target = Path(f.name)
            json.dump({"mode": self.mode, "exposure_targets": targets}, f, allow_nan=False)
        try:
            target.replace(self.data_dir / "camera-exposure.json")
        finally:
            target.unlink(missing_ok=True)

    @staticmethod
    def _simulation_controls(ids, targets):
        return [{"id": identity, "supported": True, "min_log2_s": -13, "max_log2_s": -1, "step_log2_s": 1,
                 "value_log2_s": targets.get(identity, -5), "auto": identity not in targets} for identity in ids]

    def exposure_status(self):
        with self.lock:
            ids = ["sim-left", "sim-right"] if self.mode == "simulation" else camera_ids()
            targets = self._exposure_targets(ids)
            if self.mode == "simulation":
                status = {"cameras": self._simulation_controls(ids, targets)}
            elif platform.system() == "Windows":
                status = windows_driver.external_exposure_status(ids)
            else:
                return {"mode": self.mode, "supported": False, "camera_ids": ids,
                        "message": "Camera exposure control is available on Windows and in simulation."}
            return {**status, "mode": self.mode, "camera_ids": ids, "selected_targets": targets}

    def status(self, *, refresh=False):
        if self.mode == "simulation":
            return {
                "connected": True,
                "mode": "simulation",
                "camera_ids": ["sim-left", "sim-right"],
                "raw_capture_available": True,
            }
        ids = camera_ids()
        if platform.system() == "Windows":
            # PnP inventory never opens a camera. A capture can take up to 90 seconds.
            with self._inventory_lock:
                if refresh or time.monotonic() >= self._inventory_until:
                    try:
                        self._inventory = {"available": windows_cameras()}
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        self._inventory = {"available": [], "error": str(error)}
                    self._inventory_until = time.monotonic() + 5.0
                return {
                    "connected": False, "mode": "hardware", "camera_ids": ids,
                    "raw_capture_available": assigned_pair_present(self._inventory["available"], ids),
                    "registered_capture_available": False, **self._inventory,
                }
        try:
            available = self._native(["list"], 10)
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
            return {
                "connected": False,
                "mode": "hardware",
                "camera_ids": ids,
                "error": str(error),
            }
        seen = {c["id"] for c in available}
        present = len(set(ids)) == 2 and all(x in seen for x in ids)
        return {
            "connected": present, "raw_capture_available": present,
            "mode": "hardware",
            "camera_ids": ids,
            "available": available,
        }

    def _native(self, args, timeout):
        result = subprocess.run(
            [native_helper(self.data_dir), *args],
            check=False,
            capture_output=True,
            timeout=timeout,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace")[-500:])
        return json.loads(result.stdout)

    def _baseline(self, run_dir, revision, ids):
        marker = run_dir / "reference.json"
        if not marker.exists():
            return None
        ref = json.loads(marker.read_text())
        if ref["camera_ids"] != ids or revision != ref["calibration_revision"]:
            return None
        frames = [cv2.imread(str(self.data_dir / path)) for path in ref["images"]]
        if any(frame is None for frame in frames):
            return None
        return frames, ref["bed_to_image"]

    def capture(self, args):
        with self.lock:
            return self._capture(args)

    def capture_raw_pair(self, args):
        """Archive two freshly acquired images without reading or moving the printer."""
        run_id = args.get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", run_id):
            raise ValueError("Invalid run ID.")
        stops = args.get("exposure_stops")
        absolute = args.get("exposure_log2_s")
        if absolute is not None and (type(absolute) is not int or not -13 <= absolute <= -1 or stops is not None):
            raise ValueError("Use an absolute exposure of -13 to -1 log2 seconds without relative reduction.")
        if stops is not None and (type(stops) is not int or not 1 <= stops <= 4):
            raise ValueError("Lower exposure by 1 to 4 stops.")
        with self.lock:
            capture_id = uuid.uuid4().hex
            parent = self.data_dir / "runs" / run_id / "captures"
            parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=parent) as staging:
                directory = Path(staging) / "pair"
                directory.mkdir()
                ids = camera_ids()
                started = time.time()
                suffix = "png"
                if self.mode == "simulation":
                    ids = ["sim-left", "sim-right"]
                    targets = self._exposure_targets(ids)
                    meta = {"frame_times": [started, started]}
                    if absolute is not None:
                        targets = dict.fromkeys(ids, absolute)
                    if stops is not None:
                        new_targets = {ident: max(-13, targets.get(ident, -5) - stops) for ident in ids}
                        if any(new_targets[ident] >= targets.get(ident, -5) for ident in ids):
                            raise ValueError("A camera is already at minimum exposure.")
                        targets = new_targets
                    if targets:
                        meta.update(cameras=self._simulation_controls(ids, targets), exposure_targets=targets)
                    frames, _ = simulation_frames("observation", 0, "mixed", [120, 100])
                    for i, (ident, frame) in enumerate(zip(ids, frames, strict=True), 1):
                        if targets:
                            frame = cv2.convertScaleAbs(frame, alpha=2.0 ** (targets[ident] + 5))
                        if not cv2.imwrite(str(directory / f"camera-{i}.png"), frame):
                            raise OSError("Could not save simulated frame.")
                elif self.mode == "hardware" and platform.system() == "Windows":
                    suffix = "jpg"
                    targets = self._exposure_targets(ids)
                    if absolute is not None:
                        targets = dict.fromkeys(ids, absolute)
                    if stops is not None:
                        meta = windows_driver.adjust_external_exposure(ids, stops=stops, directory=directory,
                                                                     baseline_targets=targets or None)
                    elif targets:
                        meta = capture_external_pair(ids, directory, exposure_targets=targets)
                    else:
                        meta = capture_external_pair(ids, directory)
                elif self.mode == "hardware" and platform.system() == "Darwin":
                    if stops is not None or absolute is not None:
                        raise ValueError("Camera exposure control is available on Windows and in simulation.")
                    if not all(ids) or ids[0] == ids[1]:
                        raise ValueError("Select two distinct camera IDs.")
                    meta = self._native(["capture", *ids, str(directory)], 35)
                else:
                    raise ValueError("Raw capture requires simulation, Windows, or macOS.")
                times = meta.get("frame_times")
                if (not finite_vector(times, 2) or abs(times[0] - times[1]) > 0.101
                        or min(times) < started - 0.05 or max(times) > time.time() + 0.05):
                    raise ValueError("Fresh stereo timing could not be confirmed.")
                names = [f"camera-{i}.{suffix}" for i in (1, 2)]
                if self.mode == "hardware":
                    for name in names:
                        frame = cv2.imread(str(directory / name))
                        if frame is None or frame.shape != (1080, 1920, 3):
                            raise ValueError("Expected two full-resolution camera images.")
                final = parent / capture_id
                record = {
                    "mode": self.mode, "kind": "raw_pair", "capture_id": capture_id, "camera_ids": ids,
                    "frame_times": times, "captured_at": max(times), "stereo_skew_s": abs(times[0] - times[1]),
                    "registered": False, "registration_status": "not_checked",
                    "images": [(final / name).relative_to(self.data_dir).as_posix() for name in names],
                }
                if "system_relative_ticks_100ns" in meta:
                    record["system_relative_ticks_100ns"] = meta["system_relative_ticks_100ns"]
                if absolute is not None or stops is not None or meta.get("exposure_targets"):
                    selected = meta["exposure_targets"]
                    if (set(selected) != set(ids) or len(meta["cameras"]) != 2 or
                            (absolute is not None and selected != dict.fromkeys(ids, absolute)) or
                            [cam["id"] for cam in meta["cameras"]] != ids or
                            any(cam["auto"] is not False or cam["value_log2_s"] != selected[cam["id"]]
                                for cam in meta["cameras"])):
                        raise ValueError("Could not verify manual exposure on both assigned cameras.")
                    record["exposure"] = {"cameras": meta["cameras"], "targets_log2_s": selected}
                    if absolute is not None:
                        record["exposure"]["requested_log2_s"] = absolute
                    if stops is not None:
                        record["exposure"]["requested_reduction_stops"] = stops
                (directory / "evidence.json").write_text(json.dumps(record, allow_nan=False))
                directory.replace(final)
                if stops is not None or absolute is not None:
                    self._save_exposure(selected)
                return record

    def _capture(self, args):
        run = args["run_id"]
        if not isinstance(run, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", run):
            raise ValueError("Invalid run ID.")
        if args.get("source_pair"):
            source, capture = args["source_pair"]
            if not all(re.fullmatch(r"[a-f0-9]{32}", key) for key in (source, capture)):
                raise ValueError("Invalid capture identifier.")
            directory = self.data_dir / "runs" / source / "captures" / capture
            record = json.loads((directory / "evidence.json").read_text())
            if record["mode"] != self.mode or record["capture_id"] != capture:
                raise ValueError("Capture identity changed.")
            if record.get("kind") == "raw_pair":
                raise ValueError("Scientific analysis requires a registered capture from the checked printer pose.")
            if self.mode == "hardware":
                if record["calibration_revision"] != calibration_revision():
                    raise ValueError("Calibration changed. Take a fresh pair.")
                frames = [cv2.imread(str(directory / f"camera-{i}.png")) for i in (1, 2)]
                if any(frame is None for frame in frames):
                    raise ValueError("Could not read both saved camera images.")
                metadata = ("capture_id", "kind", "mode", "camera_ids", "frame_times", "captured_at",
                            "calibration_revision", "pose_before", "pose_after", "images", "stereo_skew_s")
                record = {**{key: record[key] for key in metadata},
                          **self.inspect_images(frames, args.get("glass_only"))}
            record["glass_only"] = bool(args.get("glass_only"))
            if record["glass_only"]:
                record["drops"] = []
            return record
        kind = args["kind"]
        if kind not in {"reference", "observation"}:
            raise ValueError("Unknown capture kind.")
        run_dir = self.data_dir / "runs" / run
        capture_id = uuid.uuid4().hex
        directory = run_dir / "captures" / capture_id
        directory.mkdir(parents=True)
        target = (args.get("plan") or {}).get("target_xy")
        if target is not None and not finite_vector(target, 2):
            raise ValueError("Invalid bed target.")
        if self.mode == "simulation":
            now = args.get("captured_at", args.get("now", time.time()))
            frames, result = simulation_frames(
                kind,
                args.get("index", 0),
                args.get("scenario", "mixed"),
                target or [120.0, 100.0],
            )
            for i, frame in enumerate(frames, 1):
                if not cv2.imwrite(str(directory / f"camera-{i}.png"), frame):
                    raise OSError("Could not save simulated frame.")
            ids = ["sim-left", "sim-right"]
            before = after = {"capture_pose": list(CAPTURE_POSE), "motion_time": 0.0}
            revision = "synthetic-stereo-v1"
            times = [now, now]
        elif self.mode == "hardware":
            ids = camera_ids()
            if not all(ids) or ids[0] == ids[1]:
                raise ValueError(
                    "Select two distinct registered camera IDs in LAB_CAMERA_1 and LAB_CAMERA_2."
                )
            revision = calibration_revision()
            if self.pose_reader is None:
                raise RuntimeError("Printer pose reader unavailable.")
            binary = native_helper(self.data_dir)
            before = checked_pose(self.pose_reader)
            started = time.time()
            process = subprocess.run(
                [binary, "capture", *ids, str(directory)],
                check=False,
                capture_output=True,
                timeout=35,
            )
            if process.returncode:
                raise ValueError(process.stderr.decode(errors="replace")[-400:])
            times = json.loads(process.stdout)["frame_times"]
            now = time.time()
            after = checked_pose(self.pose_reader)
            if (
                not finite_vector(times, 2)
                or abs(times[0] - times[1]) > 0.101
                or min(times) < started - 0.05
                or max(times) > now + 0.05
                or now - started > 15
            ):
                raise ValueError("Stereo timing could not be confirmed.")
            if (
                before["motion_time"] != after["motion_time"]
                or math.dist(before["capture_pose"], after["capture_pose"]) > 0.005
                or revision != calibration_revision()
                or ids != camera_ids()
            ):
                raise ValueError(
                    "Printer or calibration changed during stereo exposure."
                )
            frames = [cv2.imread(str(directory / f"camera-{i}.png")) for i in (1, 2)]
            if any(frame is None or frame.shape != (1080, 1920, 3) for frame in frames):
                raise ValueError("Expected two full-resolution stereo frames.")
            baseline = (
                self._baseline(run_dir, revision, ids)
                if kind == "observation"
                else None
            )
            result = self.inspect_images(frames, args.get("glass_only"), baseline, target)
        else:
            raise ValueError("Unknown optics mode.")
        result.update(
            {
                "capture_id": capture_id,
                "kind": kind,
                "mode": self.mode,
                "camera_ids": ids,
                "frame_times": times,
                "stereo_skew_s": max(times) - min(times),
                "captured_at": max(times),
                "calibration_revision": revision,
                "pose_before": before,
                "pose_after": after,
                "images": [
                    (directory / f"camera-{i}.png").relative_to(self.data_dir).as_posix()
                    for i in (1, 2)
                ],
            }
        )
        payload = json.dumps(result, allow_nan=False)
        (directory / "evidence.json").write_text(payload)
        if kind == "reference" and result["quality"] == "ok" and not result["drops"]:
            temp = run_dir / (capture_id + ".tmp")
            temp.write_text(payload)
            os.replace(temp, run_dir / "reference.json")
        if args.get("glass_only"):
            result.update(drops=[], glass_only=True)
        return result

    @staticmethod
    def inspect_images(frames, glass_only, baseline=None, target=None):
        try:
            if not glass_only:
                return analyze_pair(frames, reference=baseline, target=target)
            glass = detect_glass(frames)
            return {**glass, "glass_pixels": glass["glass_outlines"], "slide_center_xy": glass["bed_xy_mm"],
                    "drops": [], "quality": "ok", "uncertainty": None}
        except (ValueError, cv2.error) as error:
            return {"drops": [], "quality": "uncertain", "center_quality": "uncertain",
                    "uncertainty": str(error), "slide_center_xy": None, "glass_pixels": [[], []],
                    "slide_polygon_xy": None, "target_pixels": [None, None]}

    def close(self):
        pass  # Each stereo exposure releases its two AVFoundation sessions.
