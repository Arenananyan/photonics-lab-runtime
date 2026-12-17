"""Local stereo geometry and the lifetime of a measurement and its move target."""
from base64 import b64decode
import json
import math
import os
from pathlib import Path
import re
import sys
import time

from .experimenter import ROOT, TIP_GAP_MM, vector
from .printer_chat import NUMBER, printer_query

sys.path.insert(0, str(ROOT / "vision"))

VISION_COMMANDS = {"camera pose", "begin capture", "finish capture", "invalidate camera setup", "map pump reach",
                   "verify reference", "detect object", "analyze glass frames", "analyze drops frames", "measure point"}
CAPTURE_SIZES = ((1024, 576), (1920, 1080))
POSE_TOLERANCE_MM = .005
REFERENCE_TOLERANCE_PX = 3.0  # At the native calibration resolution.
GLASS_MOVE = "preview raman head over glass"
GLASS_FRESH_SECONDS = 120
POINT_MOVE = re.compile(rf"move to point ([1-9][0-9]{{0,5}}) {NUMBER}(?: {NUMBER})?")


def measured_raman_offset_xy():
    try:
        path = Path(os.environ.get("LAB_RAMAN_XY_PROFILE") or ROOT / "profiles/raman-glass-xy-20261210.json")
        profile = json.loads(path.read_text())
        nozzle = vector(profile["nozzle_xy_mm"], 2)
        spot = vector(profile["raman_spot_xy_mm"], 2)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ValueError("The saved Raman XY calibration is unavailable. Check the calibration file.") from error
    return [s - n for s, n in zip(spot, nozzle)]


def capture_pose():
    state = printer_query({"action": "status"})["state"]
    try:
        report = state["motion_report"]
        velocity, = vector([report["live_velocity"]], 1)
        if (state["webhooks"]["state"] != "ready" or set(state["toolhead"]["homed_axes"]) != set("xyz")
                or state["print_stats"]["state"] not in {"standby", "complete"} or abs(velocity) > .001):
            raise ValueError("Keep the printer idle and home XYZ before taking a measurement pair.")
        live = vector(report["live_position"][:3], 3)
        for reported in (state["toolhead"]["position"], state["gcode_move"]["position"]):
            if math.dist(live, vector(reported[:3], 3)) > POSE_TOLERANCE_MM:
                raise ValueError("Wait for all queued printer moves to finish before capturing.")
        return {"capture_pose": live, "motion_time": state["toolhead"].get("print_time")}
    except (KeyError, TypeError) as error:
        raise ValueError("Incomplete printer status. Read its status again before measuring.") from error


def require_capture_target(pose, target):
    stamp = pose.get("motion_time")
    if type(stamp) not in (int, float) or not math.isfinite(stamp):
        raise ValueError("Printer motion timestamps are unavailable. Stationarity could not be verified.")
    if math.dist(vector(pose["capture_pose"], 3), target) > POSE_TOLERANCE_MM:
        raise ValueError("The printer is away from the registered capture position. Prepare a fresh capture.")


def read_pair(frames, size, cv2, np):
    if not isinstance(frames, list) or len(frames) != 2 or not all(isinstance(frame, str) for frame in frames):
        raise ValueError("Capture an image from each of the two calibrated cameras.")
    images = []
    for frame in frames:
        raw = b64decode(frame, validate=True)
        # Browser analysis frames are PNG originals or local JPEG encodings.
        if not raw:
            raise ValueError("A camera frame is empty.")
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape[1::-1] != size:
            raise ValueError(f"Both camera frames must be {size[0]} × {size[1]}.")
        images.append(image)
    return images


def detect_object(frames, size, profile, calibration):
    import cv2
    import numpy as np
    from cylinder_fit import View, fit_cylinder, project
    from measure_point import cameras_for_size, printer_coordinates
    from stereo_scan import Camera

    images = read_pair(frames, size, cv2, np)
    cameras = cameras_for_size(calibration, size, same_framing=True)
    plane = np.asarray(profile["paper_plane_stereo"], dtype=float)
    normal = plane[:3] / np.linalg.norm(plane[:3])
    x_axis = np.array([1., 0., 0.]) - normal[0] * normal
    x_axis /= np.linalg.norm(x_axis)
    basis = np.column_stack((x_axis, np.cross(normal, x_axis), normal))
    origin = np.array([0., 0., -plane[3] / plane[2]])
    # Fit in a frame whose horizontal plane is the registered physical paper.
    views = [View.create(image, Camera(camera.matrix, camera.distortion, camera.rotation @ basis,
                                       camera.rotation @ origin + camera.translation))
             for image, camera in zip(images, cameras)]
    params, evidence = fit_cylinder(views, (0, 215, 0, 215), (6, 40), (10, 120))
    x, y, radius, height = map(float, params)
    center = basis @ np.array([x, y, height]) + origin
    coverage = [round(100 * float(view["rim_coverage"])) for view in evidence]
    overlap = [round(100 * float(view["silhouette_iou"])) for view in evidence]
    summary = (f"Upright cylinder, stereo diameter {2 * radius:.1f} mm and height {height:.1f} mm. "
               f"Rim coverage {coverage[0]}% / {coverage[1]}%, silhouette overlap {overlap[0]}% / {overlap[1]}%.")
    return {"summary": summary, "point": printer_coordinates(profile, center),
            "marks": [project(center.reshape(1, 3), camera)[0].tolist() for camera in cameras]}


def field_id(request, name):
    value = request.get(name)
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        raise ValueError("Capture requires a current chat and connected camera setup.")
    return value


class StereoSession:
    """One pair can authorize motion in the shared physical setup at a time.

    Experiment holds its equipment lock around each call. The browser keeps
    originals and historical results. A server restart requires a fresh capture.
    """
    def __init__(self):
        self.pair = None
        self.verified_setup = None
        self.revision = 0

    def forget_thread(self, thread_id):
        if self.pair and self.pair["thread_id"] == thread_id:
            self.pair = None

    def require_current(self, request):
        if not self.pair or any(self.pair[key] != request.get(key)
                                for key in ("capture_id", "thread_id", "setup_id")):
            raise ValueError("This pair is no longer current. Capture again in this chat with the connected cameras.")
        return self.pair

    def begin(self, request, *, capture_target=None):
        if capture_target is not None:
            self.pair = None
            if not isinstance(capture_target, (tuple, list)):
                raise ValueError("Expected three capture coordinates.")
            capture_target = tuple(vector(list(capture_target), 3))
        keys = {key: field_id(request, key) for key in ("capture_id", "thread_id", "setup_id")}
        size = tuple(vector(request.get("image_size"), 2))
        if size not in CAPTURE_SIZES:
            raise ValueError("Select a supported calibrated or Full HD capture size.")
        devices = request.get("camera_ids")
        if (not isinstance(devices, list) or len(devices) != 2
                or not all(isinstance(device, str) and 0 < len(device) <= 512 for device in devices)
                or devices[0] == devices[1]):
            raise ValueError("Choose two distinct camera devices in calibration order.")
        setup = (keys["setup_id"], tuple(devices), size)
        replacement = request.get("registration") == "replacement-bed"
        if replacement and size != (1920, 1080):
            raise ValueError("Use Full HD (1920 × 1080) for the replacement bed.")
        if setup != self.verified_setup or request.get("camera_order_verified") is not True:
            self.verified_setup = None
        self.revision += 1
        pair = {**keys, "setup": setup, "size": size, "order": request.get("camera_order_verified") is True,
                "points": [], "reference_version": self.revision, "started": time.monotonic(), "finished": False, "reason": ""}
        if replacement:
            pair["dry_run_id"] = field_id(request, "run_id")
            self.verified_setup = None
        pair["glass_capture"] = not replacement and request.get("glass_capture") is True and size == (1920, 1080)
        try:
            pair["before"] = capture_pose()
            if capture_target is not None:
                require_capture_target(pair["before"], capture_target)
                pair["capture_target"] = capture_target
        except ValueError as error:
            if capture_target is not None:
                raise
            pair["reason"] = str(error)
        self.pair = pair
        return {"capture_id": keys["capture_id"]}

    def finish(self, request, profile=None, calibration=None):
        pair = self.require_current(request)
        if pair["finished"]:
            raise ValueError("This pair was already captured.")
        target = pair.get("capture_target")
        if target is not None:
            # Publish a reserved pair only after all final checks and result generation succeed.
            self.pair = None
        pair["finished"] = True
        if not pair["reason"]:
            try:
                deadline = pair["started"] + 15
                if time.monotonic() > deadline:
                    raise ValueError("The capture took too long. Take a fresh pair.")
                after = capture_pose()
                if target is not None:
                    require_capture_target(after, target)
                    if time.monotonic() > deadline:
                        raise ValueError("The capture took too long. Take a fresh pair.")
                before = pair["before"]
                if math.dist(before["capture_pose"], after["capture_pose"]) > POSE_TOLERANCE_MM:
                    raise ValueError("The printer moved during capture. Capture again when stationary.")
                # Klipper's last scheduled print time advances even if a move returns to its start.
                first_time, last_time = vector([before["motion_time"], after["motion_time"]], 2)
                if first_time != last_time:
                    raise ValueError("Printer motion was scheduled during capture. Take another pair.")
                if "dry_run_id" in pair:
                    from replacement_bed import CAPTURE_XYZ
                    if any(math.dist(p["capture_pose"], CAPTURE_XYZ) > POSE_TOLERANCE_MM for p in (before, after)):
                        raise ValueError("Take a fresh pair at the replacement bed’s registered capture position.")
                elif not pair.get("glass_capture"):
                    from measure_point import require_capture_y
                    require_capture_y(profile, before["capture_pose"][1])
                    require_capture_y(profile, after["capture_pose"][1])
                pair["after"] = after
            except ValueError as error:
                if target is not None:
                    raise
                pair["reason"] = (str(error) if "finite numbers" not in str(error)
                                  else "Printer motion timestamps are unavailable. Stationarity could not be verified.")
        result = {"capture_id": pair["capture_id"], "pose_error": pair["reason"],
                  "capture_pose": pair.get("before", {}).get("capture_pose"),
                  "framing_verified": pair["setup"] == self.verified_setup}
        if "dry_run_id" not in pair and not pair.get("glass_capture"):
            from reference_marks import reference_projections
            result["reference_projections"] = reference_projections(pair["size"], profile, calibration)
        if target is not None:
            self.pair = pair
        return result

    def detect_dry_cap(self, request):
        pair = self.require_current(request)
        if not pair.get("dry_run_id") or pair["dry_run_id"] != request.get("run_id"):
            raise ValueError("Capture a new replacement-bed pair for this dry run.")
        if pair["reason"] or not pair["finished"]:
            raise ValueError(pair["reason"] or "Finish capturing both images first.")
        pair.pop("dry_cap_xy", None)
        try:
            import cv2
            import numpy as np
            from replacement_bed import detect_cap
        except ImportError as error:
            raise ValueError("Install vision/requirements.txt in the web server’s Python environment.") from error
        try:
            result = detect_cap(read_pair(request.get("frames"), pair["size"], cv2, np))
        except (cv2.error, OSError) as error:
            raise ValueError(f"Replacement-bed detection failed. {error}") from error
        pair["dry_cap_xy"] = vector([result["x"], result["y"]], 2)
        return result

    def verify_reference(self, pair, pixels, profile, calibration, frames=None):
        from reference_marks import reference_projections

        self.revision += 1
        pair["reference_version"] = self.revision
        self.verified_setup = None
        pair["points"].clear()
        pair.pop("cylinder_point", None)
        if frames is not None:
            import cv2
            import numpy as np
            from reference_marks import locate_reference
            images = read_pair(frames, pair["size"], cv2, np)
            pixels = locate_reference(images, pair["size"], profile, calibration, REFERENCE_TOLERANCE_PX)
        marks = profile["registration_points"]
        if not isinstance(pixels, dict) or set(pixels) != {p["mark"] for p in marks}:
            raise ValueError("Select registration marks A, B and C in both saved frames.")
        projections = reference_projections(pair["size"], profile, calibration)
        scale = pair["size"][0] / calibration["image_size"][0]
        worst = 0.
        for mark in marks:
            picks = pixels[mark["mark"]]
            if not isinstance(picks, list) or len(picks) != 2:
                raise ValueError("Select each registration mark in both saved frames.")
            for index, (expected, pick) in enumerate(zip(projections[mark["mark"]], picks), 1):
                error = math.dist(vector(pick, 2), expected)
                if error > REFERENCE_TOLERANCE_PX * scale:
                    raise ValueError(f"Mark {mark['mark']} in view {index} differs by {error:.1f} px. Check the camera order, "
                                     "mark, focus and framing, then retry.")
                worst = max(worst, error)
        self.verified_setup = pair["setup"]
        pair["order"] = True
        return {"reference_pixels": pixels, "framing_verified": True, "summary": f"Registration A/B/C verified in both views. "
                f"Maximum residual {worst:.2f} px (limit {REFERENCE_TOLERANCE_PX * scale:.2f} px)."}

    def current_glass_target(self, request, *, capture_target=None):
        pair = self.require_current(request)
        if not pair.get("glass_xy") or time.monotonic() >= pair["started"] + GLASS_FRESH_SECONDS:
            raise ValueError("Capture a fresh pair and detect the slide or drops again before previewing.")
        pose = capture_pose()
        before = pair["before"]
        if capture_target is not None:
            for observation in (before, pair.get("after", {}), pose):
                require_capture_target(observation, capture_target)
        if (pose["motion_time"] != before["motion_time"] or
                math.dist(pose["capture_pose"], before["capture_pose"]) > POSE_TOLERANCE_MM):
            raise ValueError("The printer moved since the glass capture. Capture a new pair and repeat detection.")
        return pair

    def glass_move_command(self, request):
        pair = self.current_glass_target(request)
        if "drop_id" in request:
            drop_id = request["drop_id"]
            revision = request.get("detection_revision")
            if type(revision) is not int or revision != pair["reference_version"]:
                raise ValueError("Drop detection changed. Select a drop from the current results.")
            if type(drop_id) is not int or drop_id not in pair.get("drop_targets", {}):
                raise ValueError("Select a drop matched in both views before previewing an approach.")
            if measured_raman_offset_xy() != pair["drop_offset"]:
                raise ValueError("The Raman calibration changed. Detect the drops again.")
            x, y = pair["drop_targets"][drop_id]
        else:
            if "detection_revision" in request:
                raise ValueError("Select a drop from the current results.")
            if request.get("clearance_confirmed") is not True:
                raise ValueError("Confirm the registered paper position and clearance for the Raman head.")
            dx, dy = vector(request["spot_offset_mm"], 2) if "spot_offset_mm" in request else measured_raman_offset_xy()
            center_x, center_y = pair["glass_xy"]
            x, y = center_x - dx, center_y - dy
        z = request.get("working_z_mm")
        if z is None:
            z = pair["before"]["capture_pose"][2]
        else:
            z, = vector([z], 1)
        return f"move {x:.3f} {y:.3f} {z:.3f}"

    def analyze_slide(self, request, *, drops):
        import cv2
        import numpy as np
        from glass_slide import detect_glass
        from replacement_bed import IMAGE_SIZE

        pair = self.pair
        current = (pair and pair["size"] == IMAGE_SIZE and "dry_run_id" not in pair
                   and (pair.get("glass_capture") or "capture_target" in pair)
                   and pair["finished"] and not pair["reason"]
                   and all(pair[k] == request.get(k) for k in ("capture_id", "thread_id", "setup_id")))
        if current:
            # Invalidate the previous results even if a replacement analysis fails.
            self.revision += 1
            pair["reference_version"] = self.revision
            pair.pop("glass_xy", None)
            pair.pop("drop_targets", None)
            pair.pop("drop_offset", None)
            pair.pop("pump_tip_baselines", None)
        try:
            images = read_pair(request.get("frames"), IMAGE_SIZE, cv2, np)
            if drops:
                from slide_drops import detect_drops
                result = detect_drops(images)
            else:
                result = detect_glass(images)
        except cv2.error as error:
            raise ValueError("Could not analyze the camera pair. Capture both Full HD frames again.") from error
        result["capture_id"] = request.get("capture_id")
        try:
            offset = measured_raman_offset_xy()
        except ValueError as error:
            offset = None
            result["calibration_error"] = str(error)
        result["raman_spot_offset_xy_mm"] = offset
        targets = {}
        for drop in result.get("drops", []):
            drop["raman_xy_mm"] = None
            if drop["status"] == "matched" and offset is not None:
                bed_xy = vector(drop["bed_xy_mm"], 2)
                drop["raman_xy_mm"] = [value - delta for value, delta in zip(bed_xy, offset)]
                targets[drop["id"]] = drop["raman_xy_mm"]
        remaining = max(0., pair["started"] + GLASS_FRESH_SECONDS - time.monotonic()) if current else 0.
        result["preview_remaining_seconds"] = remaining
        if remaining > 0:
            pair["glass_xy"] = vector(result["bed_xy_mm"], 2)
            result["glass_target_available"] = offset is not None
            result["detection_revision"] = pair["reference_version"]
            if drops:
                pair["drop_targets"] = targets
                pair["drop_offset"] = offset
        return result

    def move_command(self, request):
        pair = self.require_current(request)
        if not pair["finished"] or pair["reason"] or self.verified_setup != pair["setup"]:
            raise ValueError("Verify the capture pose, camera order and registration before moving to a point.")
        match = POINT_MOVE.fullmatch(" ".join(request["text"].lower().split()))
        if not match:
            raise ValueError("Use move to point NUMBER Z [SPEED] with a travel Z in printer mm.")
        number, travel_z, speed = match.groups()
        if int(number) > len(pair["points"]):
            raise ValueError("Choose a measured point number from this capture.")
        point = pair["points"][int(number) - 1]
        if float(travel_z) < point["z"] + TIP_GAP_MM:
            raise ValueError(f"Use travel Z at least {TIP_GAP_MM:g} mm above the surface "
                             f"({math.ceil((point['z'] + TIP_GAP_MM)*1000)/1000:.3f} mm or higher).")
        return f"move {point['x']:.3f} {point['y']:.3f} {travel_z}" + (f" {speed}" if speed else "")

    def respond(self, intent, request):
        if intent == "map pump reach":
            import cv2
            import numpy as np
            from glass_slide import bed_to_image, registered_bed_views
            from replacement_bed import IMAGE_SIZE

            capture_id = field_id(request, "capture_id")
            images = read_pair(request.get("frames"), IMAGE_SIZE, cv2, np)
            return {"capture_id": capture_id, "bed_to_image": bed_to_image(*registered_bed_views(images))}
        if intent in {"analyze glass frames", "analyze drops frames"}:
            return self.analyze_slide(request, drops=intent == "analyze drops frames")
        if intent == "camera pose":
            return capture_pose()
        if intent == "invalidate camera setup":
            setup = field_id(request, "setup_id")
            if self.pair and setup == self.pair["setup_id"]:
                self.pair = None
            if self.verified_setup and setup == self.verified_setup[0]:
                self.verified_setup = None
            return {"invalidated": True}
        if intent == "begin capture":
            return self.begin(request)
        pair = self.require_current(request)
        if pair.get("glass_capture"):
            if intent == "finish capture":
                return self.finish(request)
            raise ValueError("Use the glass detection controls for this capture.")
        if "dry_run_id" in pair:
            if intent == "finish capture" and pair["dry_run_id"] == request.get("run_id"):
                return self.finish(request)
            raise ValueError("Use the dry run controls for this replacement-bed capture.")
        try:
            import cv2
            from measure_point import load_registration, measure_point
        except ImportError as error:
            raise ValueError("Install vision/requirements.txt in the server's Python environment.") from error
        try:
            profile, calibration = load_registration()
            if intent == "finish capture":
                return self.finish(request, profile, calibration)
            if not pair["finished"] or pair["reason"]:
                raise ValueError(pair["reason"] or "Finish capturing both images first.")
            if intent == "verify reference" and "frames" in request:
                return self.verify_reference(pair, None, profile, calibration, request["frames"])
            if not pair["order"]:
                raise ValueError("Confirm the calibration camera order in Camera setup and take a fresh pair.")
            if intent == "verify reference":
                return self.verify_reference(pair, request.get("reference_pixels"), profile, calibration)
            if self.verified_setup != pair["setup"]:
                raise ValueError("Verify physical registration marks A, B and C in this pair before measuring.")
            if intent == "detect object":
                pair.pop("cylinder_point", None)
                result = detect_object(request.get("frames"), pair["size"], profile, calibration)
            elif intent == "measure point":
                pixels = request.get("pixels")
                if not isinstance(pixels, list) or len(pixels) != 2:
                    raise ValueError("Select the same physical point in both captured images.")
                measured = measure_point(*[vector(pixel, 2) for pixel in pixels], pair["size"],
                                         pair["before"]["capture_pose"][1], same_framing=True)
                errors = measured["reprojection_error_px"]
                limit = 2 * pair["size"][0] / calibration["image_size"][0]
                if max(errors.values()) > limit:
                    raise ValueError(f"The selected marks disagree by {max(errors.values()):.1f} px. "
                                     "Select the same physical mark in both photos.")
                result = {"point": measured["printer_xyz_mm"], "marks": pixels, "summary":
                          f"Matched mark. Reprojection error {errors['left']:.2f} / {errors['right']:.2f} px."}
            else:
                raise ValueError("Unknown stereo operation.")
        except (OSError, cv2.error) as error:
            raise ValueError(f"Stereo analysis failed. {error}") from error
        pair["points"].append(result["point"])
        if intent == "detect object":
            pair["cylinder_point"] = len(pair["points"])
        result.update(capture_id=pair["capture_id"], point_number=len(pair["points"]))
        return result
