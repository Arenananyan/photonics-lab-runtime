"""One device owner per hardware installation; all motion uses the checked Klipper watchdog."""

import copy
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .connections import camera_profile_state, discover_equipment
from .cycle import CycleSpeeds, circle_points, droplet_recipe, normalized_droplet_settings, normalized_steps, site_heights
from .hardware import avasoft, pump
from . import printer_only, raman_sop, spectra
from .hardware.creality_status import read_status as creality_status
from .hardware.laser import Laser
from .hardware.lcu_visa import LcuVisa
from .lcu_sequence import LcuSequence
from .raman_focus import FocusSweep
from .locking import open_lock
from .hardware.nano import Nano, capabilities
from .hardware.printer_client import MockPrinter, PrinterError, PrinterLoginRequired, SSHPrinter, checked, run_prepared
from .hardware.printer_policy import (
    REPORT_ROUNDOFF,
    TRAVEL_CLEARANCE_MM,
    absolute_geometry,
    check_state,
    check_target,
    firmware_speed_limits,
    fixed_z_offset,
    mesh_active,
    number,
    plan_absolute,
    plan_path,
    same_position,
    travel_limits,
)
from .hardware.printer_watchdog import saved_mesh_identity
from .manual_motion import HOME_XYZ, ToolTarget, tool_printer_xyz
from .optics import CAPTURE_POSE, Camera, calibration_revision


def _json(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _write_dose_marker(marker: Path, record: dict):
    """Durably claim this dose before the Nano can receive the command."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        from tempfile import TemporaryDirectory

        # MoveFileExW provides a write-through rename and refuses to replace
        # an existing marker. Keep the staging file on the same volume.
        move_file = ctypes.WinDLL("kernel32", use_last_error=True).MoveFileExW
        move_file.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
        move_file.restype = wintypes.BOOL
        with TemporaryDirectory(dir=marker.parent, prefix=".pending-dose-") as staging:
            pending = Path(staging) / marker.name
            with pending.open("xb") as f:
                f.write(_json(record))
                f.flush()
                os.fsync(f.fileno())
            movefile_write_through = 0x8
            if not move_file(str(pending), str(marker), movefile_write_through):
                raise ctypes.WinError(ctypes.get_last_error())
        return

    with marker.open("xb") as f:
        f.write(_json(record))
        f.flush()
        os.fsync(f.fileno())
    directory_fd = os.open(marker.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _project(state, point):
    next_state = copy.deepcopy(state)
    for obj, key in (
        ("motion_report", "live_position"),
        ("toolhead", "position"),
        ("gcode_move", "position"),
        ("gcode_move", "gcode_position"),
    ):
        next_state[obj][key][:3] = point
    next_state["gcode_move"]["gcode_position"][2] -= fixed_z_offset(state)
    return next_state


def _route_summary(movement, leg):
    return {
        "leg": leg,
        "start": movement["start"],
        "end": movement["end"],
        "waypoints": movement["targets"],
        "speeds_mm_s": movement["step_speeds_mm_s"],
        "limits": movement["firmware_limits_mm"],
        "z_offset_mm": movement["z_offset_mm"],
    }


def _route(state, end, leg, speed_mm_s=None, *, mesh_preview=False, cycle_speeds=None):
    target = dict(zip("xyz", end))
    xy_speed, z_speed = 10.0, 5.0
    if cycle_speeds is not None:
        xy_speed, z_speed = cycle_speeds["xy_mm_s"], cycle_speeds["z_mm_s"]
        if speed_mm_s is not None:
            start = state["motion_report"]["live_position"]
            xy_changes = any(abs(a - round(b, 3)) > REPORT_ROUNDOFF for a, b in zip(start[:2], end[:2]))
            z_changes = round(start[2], 3) != round(end[2], 3)
            if (xy_changes and speed_mm_s != xy_speed) or (z_changes and speed_mm_s != z_speed):
                raise ValueError("The requested manual speed conflicts with the specified XY or Z speed.")
        xy_limit, z_limit = firmware_speed_limits(state)
        if xy_speed > xy_limit or z_speed > z_limit:
            raise ValueError(f"Speeds exceed verified firmware limits (XY {xy_limit:g}, Z {z_limit:g} mm/s).")
    elif speed_mm_s is not None:
        start = state["motion_report"]["live_position"]
        if any(round(start[i], 3) != round(end[i], 3) for i in (0, 1)):
            xy_speed = speed_mm_s
        if round(start[2], 3) != round(end[2], 3):
            z_speed = speed_mm_s
    if mesh_preview:
        movement = absolute_geometry(state, target, xy_speed, clearance_path=True,
                                     z_speed=z_speed, allow_mesh_geometry=True)
    else:
        movement = plan_absolute(state, target, xy_speed, clearance_path=True, z_speed=z_speed)
    return movement, _route_summary(movement, leg)


def _path_route(state, route, speeds, *, mesh_preview=False):
    xy_limit, z_limit = firmware_speed_limits(state)
    if speeds["xy_mm_s"] > xy_limit or speeds["z_mm_s"] > z_limit:
        raise ValueError(f"Speeds exceed verified firmware limits (XY {xy_limit:g}, Z {z_limit:g} mm/s).")
    if "circle" in route:
        # Check the full requested envelope even if the polygon misses an extremum.
        x, y, z = route["circle"]["center_xyz"]
        radius = route["circle"]["radius_mm"]
        for sign in (-1, 1):
            check_target([x + sign * radius, y + sign * radius, z], travel_limits(state))
    movement = plan_path(state, route["path"], speeds["xy_mm_s"], allow_mesh_geometry=mesh_preview)
    return movement, _route_summary(movement, route["leg"])


def _stationary_route(state, start):
    return {"leg": "manual_move", "start": list(start), "end": list(start), "waypoints": [],
            "speeds_mm_s": [], "limits": travel_limits(state), "z_offset_mm": fixed_z_offset(state)}


def _same_route(new, approved):
    return (
        same_position(new["start"], approved["start"])
        and len(new["waypoints"]) == len(approved["waypoints"])
        and all(
            same_position(a, b) for a, b in zip(new["waypoints"], approved["waypoints"])
        )
        and all(
            new[k] == approved[k]
            for k in ("limits", "z_offset_mm", "speeds_mm_s", "leg")
        )
    )


def _empty_reference(pair):
    if (
        pair.get("quality") != "ok"
        or pair.get("drops")
        or not pair.get("slide_center_xy")
    ):
        raise ValueError(
            "A registered, empty slide with a clear stereo boundary is required."
        )
    if len(pair.get("slide_polygon_xy", [])) != 4:
        raise ValueError("Slide boundary missing; acquire a new registered pair.")


def _check_pulse_limits(profile, channel, power, seconds):
    limits = profile.get("pump_limits", {}).get(str(channel), {})
    if (abs(power) > number(limits.get("max_power_pct", 100), "Power limit")
            or ("max_seconds" in limits and seconds > number(limits["max_seconds"], "Duration limit"))):
        raise ValueError(f"Pump {channel} settings exceed its commissioned limits.")


def _in_slide(point, polygon):
    # Convex ordered quadrilateral. Require a 1 mm interior margin for a deposition target.
    distances = []
    for first, second in zip(polygon, polygon[1:] + polygon[:1]):
        dx, dy = second[0] - first[0], second[1] - first[1]
        length = math.hypot(dx, dy)
        if not length:
            return False
        distances.append(
            (dx * (point[1] - first[1]) - dy * (point[0] - first[0])) / length
        )
    return min(distances) >= 1 or max(distances) <= -1


def _state_pose(state):
    velocity = number(state["motion_report"]["live_velocity"], "Velocity")
    if (
        state["webhooks"]["state"] != "ready"
        or set(state["toolhead"]["homed_axes"]) != set("xyz")
        or state["print_stats"]["state"] not in {"standby", "complete"}
        or abs(velocity) > 0.001
    ):
        raise ValueError("Capture requires an idle, ready printer with XYZ homed.")
    live = state["motion_report"]["live_position"][:3]
    if not all(
        same_position(live, point)
        for point in (state["toolhead"]["position"], state["gcode_move"]["position"])
    ):
        raise ValueError(
            "Printer positions disagree. Wait for queued motion to settle."
        )
    return {"capture_pose": live, "motion_time": state["toolhead"].get("print_time")}


class Devices:
    def __init__(self, mode, data_dir):
        if mode not in {"simulation", "hardware"}:
            raise ValueError("Unknown equipment mode")
        self.printer_only = printer_only.configured(mode)
        self.printer_session = secrets.token_hex(16) if self.printer_only else None
        self.standalone_session = secrets.token_hex(16)
        self.isolated_move = False
        self.mode, self.data_dir = mode, Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        key_path = self.data_dir / ".device-plan-key"
        try:
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
        self.key = key_path.read_bytes()
        if len(self.key) != 32:
            raise ValueError("Device plan signing key is unavailable.")
        self.owner = None
        self.lock = threading.Lock()
        self.status_lock = threading.Lock()
        self.fresh = {}
        self.nano = Nano()
        self.laser = Laser(mode, self.data_dir)
        self.lcu_visa = LcuVisa(self.laser)
        self.laser_ticket_valid = None
        self.motion_ticket_valid = None
        self.desk_reserved = False
        self.generation = secrets.randbits(40)
        self.printer = None
        if mode == "hardware":
            # Independent of data_dir: two runtime instances cannot own the same physical equipment.
            lock_path = Path.home() / ".photonics-lab-hardware.lock"
            try:
                self.owner = open_lock(lock_path)
            except BlockingIOError:
                raise RuntimeError("Another service owns the lab hardware.")
        else:
            self.printer = MockPrinter()
            pose_file = self.data_dir / "mock-position.json"
            pose = (
                json.loads(pose_file.read_text())
                if pose_file.exists()
                else list(CAPTURE_POSE)
            )
            self.printer.state = _project(self.printer.state, pose)
        self.camera = Camera(mode, self.data_dir, lambda: _state_pose(self._state()))

    def _printer(self):
        if self.printer is None:
            self.printer = SSHPrinter()
        return self.printer

    def _state(self):
        return checked(self._printer(), {"action": "status"})["state"]

    def _motion_enabled(self):
        return self.mode == "simulation" or os.environ.get("PRINTER_ALLOW_MOTION") == "1"

    def _check_printer_session(self):
        if (self.printer_only != printer_only.configured(self.mode)
                or self.printer_only != bool(self.printer_session)):
            raise ValueError("Printer configuration changed. Restart the service and preview again.")
        if self.printer_only and (self.nano.port is not None or self.nano.interrupt is not None or self.desk_reserved):
            raise ValueError("Printer-only mode cannot share an active Nano or instrument desk.")

    @contextmanager
    def _positioning_scope(self, plan):
        # The device lock excludes doses. Do not hold the cancellation lock
        # across motion. A concurrent status probe must not open the Nano.
        if not printer_only.standalone(plan):
            yield
            return
        with self.nano.lock:
            printer_only.require_no_pump_session(self)
            self.isolated_move = True
        try:
            yield
        finally:
            with self.nano.lock:
                self.isolated_move = False

    def _pump(self):
        if self.printer_only or self.isolated_move:
            raise ValueError("Pumps are disabled in printer-only mode.")
        return (
            self.nano.status()
            if self.mode == "hardware"
            else capabilities(pump.PWM4_FIRMWARE)
        )

    def _pump_status(self):
        with self.nano.lock:
            if self.desk_reserved:
                return {"connected": None, "owner": "instrument desk", "channels": []}
            return self._pump()

    def _device_profile(self, *, require_deposition=False):
        path = os.getenv("LAB_DEVICE_PROFILE") if self.mode == "hardware" else None
        if path:
            return json.loads(Path(path).read_text())
        if require_deposition and self.mode == "hardware":
            raise ValueError("Set LAB_DEVICE_PROFILE with the measured absolute pump deposition Z.")
        return {}

    def _outlet_offset(self, channel, profile):
        from .hardware import __file__ as drivers

        if type(channel) is not int or channel not in (1, 2, 3, 4):
            raise ValueError("Choose pump 1, 2, 3 or 4.")
        overrides = profile.get("pump_offsets_xy_mm", {})
        if str(channel) in overrides:
            offset = overrides[str(channel)]
        else:
            offsets = json.loads(Path(drivers).with_name("tool-offsets.raman-20261205.json").read_text())
            offset = offsets[f"pump_{channel}"]["tip_from_nozzle_mm"][:2]
        if not isinstance(offset, list) or len(offset) != 2:
            raise ValueError("Expected a calibrated XY outlet offset.")
        return [number(n, "Outlet offset") for n in offset]

    def _outlet_position(self, channel, xy, profile, heights_by_site):
        offset = self._outlet_offset(channel, profile)
        printer_xy = [xy[0] - offset[0], xy[1] - offset[1]]
        return printer_xy, self._outlet_height(channel, xy, profile, heights_by_site)

    def _outlet_height(self, channel, xy, profile, heights_by_site):
        if self.mode == "simulation":
            return 20.0
        key = str(channel)
        z = heights_by_site.get(tuple(xy), {}).get(key, profile.get("pump_working_z_mm", {}).get(key))
        return None if z is None else number(z, "Verified deposition Z")

    def _configuration(self, channel):
        profile = self._device_profile(require_deposition=True)
        xy = self._outlet_offset(channel, profile)
        z = (number(profile.get("pump_working_z_mm", {}).get(str(channel)), "Verified deposition Z")
             if self.mode == "hardware" else 20.0)
        revision = hashlib.sha256(
            _json(
                [
                    self.mode,
                    channel,
                    xy,
                    z,
                    self._camera_revision(),
                    profile,
                    os.getenv("LAB_PUMP_PORT") if self.mode == "hardware" else None,
                    os.getenv("SSH_HOST") if self.mode == "hardware" else None,
                ]
            )
        ).hexdigest()
        return xy, z, revision

    def _camera_revision(self):
        return (
            calibration_revision() if self.mode == "hardware" else "synthetic-stereo-v1"
        )

    def _raman_offset(self):
        from .hardware import __file__ as drivers

        path = Path(
            (os.getenv("LAB_RAMAN_XY_PROFILE") if self.mode == "hardware" else None)
            or Path(drivers).with_name("raman-glass-xy-20261210.json")
        )
        profile = json.loads(path.read_text())
        spot, nozzle = profile["raman_spot_xy_mm"], profile["nozzle_xy_mm"]
        if len(spot) != 2 or len(nozzle) != 2:
            raise ValueError("Raman XY calibration has invalid dimensions.")
        offset = [number(s, "Spot") - number(n, "Nozzle") for s, n in zip(spot, nozzle)]
        revision = hashlib.sha256(
            _json(
                [
                    profile,
                    self.mode,
                    self._camera_revision(),
                    os.getenv("SSH_HOST") if self.mode == "hardware" else None,
                ]
            )
        ).hexdigest()
        return offset, revision

    def _motion_offset(self, motion):
        if motion["frame"] == "raman_absolute":
            return self._raman_offset()
        xy = self._outlet_offset(motion["channel"], self._device_profile())
        return xy, hashlib.sha256(_json([motion["channel"], xy])).hexdigest()

    def _resolve_tool_coordinates(self, args):
        target = ToolTarget.model_validate(args)
        if target.tool == "nozzle":
            offset = [0.0, 0.0]
            revision = hashlib.sha256(_json(["nozzle", offset])).hexdigest()
        else:
            offset, revision = self._motion_offset(target.frame())
        carriage = tool_printer_xyz({"x": target.x, "y": target.y, "z": target.z}, offset)
        return {
            "mode": self.mode, "tool": target.tool, "tool_target_xy_mm": [target.x, target.y],
            "tool_offset_from_nozzle_xy_mm": offset,
            "printer_xy_mm": [number(n, "Calculated printer coordinate") for n in carriage[:2]],
            "printer_z_mm": carriage[2], "calibration_revision": revision, "route_checked": False,
            "convention": "printer XY = tool target XY minus calibrated tool offset from the nozzle",
        }

    def _tool_positions(self, tools, targets_xy):
        if not 1 <= len(tools) <= 6 or len(set(tools)) != len(tools) or len(targets_xy) > 100:
            raise ValueError("Specify unique tools and up to 100 bed points.")
        profile = self._device_profile() if any(t.startswith("pump_") for t in tools) else {}
        heights = site_heights(profile)
        result = {}
        for tool in tools:
            try:
                frame = ToolTarget(tool=tool, x=0, y=0).frame()
                channel = frame.get("channel")
                if channel:
                    offset = self._outlet_offset(channel, profile)
                elif tool == "raman":
                    offset, _ = self._raman_offset()
                else:
                    offset = [0.0, 0.0]
                row = {"offset_from_nozzle_xy_mm": offset}
                if targets_xy:
                    row["printer_xy_mm"] = [[number(x - offset[0], "Printer X"), number(y - offset[1], "Printer Y")]
                                            for x, y in targets_xy]
                    if channel:
                        row["working_z_mm"] = [self._outlet_height(channel, xy, profile, heights) for xy in targets_xy]
                result[tool] = row
            except (OSError, ValueError, KeyError, TypeError) as error:
                result[tool] = {"error": str(error)}
        return {"mode": self.mode, "route_checked": False, "targets_xy_mm": targets_xy, "tools": result,
                "convention": "printer XY = bed XY minus offset. Null working Z means unverified."}

    def _calibration_summary(self):
        """Expose commissioned instrument values, never the raw profile or credentials."""
        profile = self._device_profile()
        points = site_heights(profile)
        summary = self._tool_positions(["nozzle", "pump_1", "pump_2", "pump_3", "pump_4", "raman"], [])
        summary["pump_sites"] = [{"target_xy_mm": list(xy), "working_z_mm": heights}
                                 for xy, heights in points.items()]
        for channel in range(1, 5):
            row = summary["tools"][f"pump_{channel}"]
            limits = profile.get("pump_limits", {}).get(str(channel), {})
            row["default_z_mm"] = self._outlet_height(channel, [0, 0], profile, {})
            row["limits"] = {"max_power_pct": number(limits.get("max_power_pct", 100), "Power limit"),
                             "max_seconds": number(limits["max_seconds"], "Duration limit")
                             if "max_seconds" in limits else None}
        return summary

    def _signature(self, plan):
        fields = ("mode", "purpose", "device_run_id", "nonce", "routes", "dose")
        if "raman_sop" in plan:
            fields += ("raman_sop",)
        if "printer_only" in plan or "printer_session" in plan:
            fields += ("printer_only", "printer_session")
        if "speeds" in plan:
            fields += ("speeds",)
        if "droplet_settings" in plan:
            fields += ("droplet_settings",)
        if plan["purpose"] in {"four_pump_cycle", "custom_cycle"}:
            fields += ("calibration_revision", "blockers")
            if "focus" in plan:
                fields += ("focus",)
            if plan["purpose"] == "custom_cycle":
                fields += ("steps",)
                if "without_nano" in plan:
                    fields += ("without_nano",)
        elif plan["purpose"] == "manual_move":
            fields += ("motion", "printer_host", "motion_enabled", "preview_blocker")
            if plan["motion"]["frame"] in ("raman_absolute", "pump_absolute"):
                fields += ("calibration_revision",)
        elif plan["purpose"] == "spectrum":
            fields += ("settings", "blockers")
            if "lcu_sequence" in plan:
                fields += ("lcu_sequence",)
            if (plan.get("raman_sop") or {}).get("focus_point"):
                fields += ("laser_pose", "tool_target", "calibration_revision")
            elif plan["settings"].get("laser") or "focus_parent" in plan:
                fields += ("laser_pose",)
            if "focus_parent" in plan:
                fields += ("focus_parent", "focus_leg", "tool_target")
        elif plan["purpose"] == "manual_pump":
            fields += ("pump_port", "pump_enabled")
        else:
            fields += (
                "preview_slide_center_xy",
                "target_xy",
                "calibration_revision",
                "capture_pose",
                "slide_polygon_xy",
            )
        if plan["purpose"] == "pump_off_rehearsal":
            fields += ("pump_channel",)
        return hmac.digest(
            self.key, _json({k: plan[k] for k in fields}), "sha256"
        ).hex()

    def _signed(self, plan, speeds, settings=None, *, raman=None):
        raman_sop.attach(plan, raman)
        if speeds is not None:
            plan["speeds"] = speeds
        if settings is not None:
            plan["droplet_settings"] = settings
            doses = [plan["dose"], *(r.get("dose_after_arrival") for r in plan["routes"])]
            for dose in filter(None, doses):
                recipe = settings.get(str(dose["channel"]))
                if recipe:
                    dose["material"] = recipe["material"]
        session = printer_only.session_for(self, plan)
        if session and plan["purpose"] != "spectrum":
            plan.update(printer_only=True, printer_session=session)
            printer_only.check_plan(plan, session)
        plan["device_proof"] = self._signature(plan)
        return plan

    def _validate(self, plan):
        self._check_printer_session()
        if plan.get("purpose") != "spectrum":
            printer_only.check_plan(plan, printer_only.session_for(self, plan))
        if plan["mode"] != self.mode or not hmac.compare_digest(
            self._signature(plan), plan["device_proof"]
        ):
            raise ValueError("Physical plan differs from its device preview.")
        raman_sop.check_version(plan)
        if plan["purpose"] in {"four_pump_cycle", "custom_cycle"}:
            if "focus" in plan:
                self.laser.require_off(plan["focus"]["settings"])
            if plan["purpose"] == "four_pump_cycle":
                _, _, _, revision, blockers = self._cycle_setup()
            else:
                _, revision, blockers = self._custom_stops(
                    plan["steps"], plan.get("droplet_settings"), without_nano=printer_only.standalone(plan)
                )
            if plan["blockers"] or blockers or revision != plan["calibration_revision"]:
                raise ValueError("Cycle configuration changed or is locked. Refresh the route before approval.")
            return
        if plan["purpose"] == "spectrum":
            Laser.require_supported(self.mode, plan["settings"])
            if "lcu_sequence" in plan:
                LcuSequence.bind(self.mode, plan["settings"], plan["lcu_sequence"])
            if plan["raman_sop"].get("focus_point") and plan["calibration_revision"] != self._raman_offset()[1]:
                raise ValueError("Raman offset changed. Request a fresh focus point preview.")
            settings, blockers = spectra.resolve_settings(plan["settings"], spectra.instrument_status(self.mode, refresh=True))
            if plan["blockers"] or blockers or settings != plan["settings"]:
                raise ValueError("The approved detector is unavailable. Refresh the spectrum preview.")
            return
        if plan["purpose"] == "manual_pump":
            if plan["pump_port"] != os.getenv("LAB_PUMP_PORT"):
                raise ValueError("Pump port changed. Preview the pulse again.")
            return
        if plan["purpose"] == "manual_move":
            if plan["printer_host"] != self._manual_host():
                raise ValueError("Printer connection changed; preview the move again.")
            if plan["motion"]["frame"] in ("raman_absolute", "pump_absolute"):
                if plan["calibration_revision"] != self._motion_offset(plan["motion"])[1]:
                    raise ValueError("Tool calibration changed. Refresh the movement preview.")
            return
        revision = (
            self._raman_offset()[1]
            if plan["purpose"] == "inspect_center"
            else self._configuration(
                plan["pump_channel"]
                if plan["purpose"] == "pump_off_rehearsal"
                else plan["dose"]["channel"]
            )[2]
        )
        if revision != plan["calibration_revision"]:
            raise ValueError("Calibration changed; prepare a new preview.")

    def _capture(self, args):
        args = dict(args)
        plan = args.get("plan")
        cycle = (plan or {}).get("purpose") == "custom_cycle"
        target_xy = (plan or {}).get("target_xy")
        if cycle:
            self._authorized(args.get("generation"))
            self._validate(plan)
            route = next((r for r in plan["routes"] if r["leg"] == args.get("leg")), None)
            if (not route or not route.get("capture_after_arrival") or args.get("kind") != "observation"
                    or args.get("source_pair") or args.get("run_id") != plan["device_run_id"]):
                raise ValueError("Capture must match the approved camera step.")
            before = _state_pose(self._state())
            if not same_position(before["capture_pose"], route["end"]):
                raise ValueError("Printer is not at the approved camera pose.")
            if route["action"] == "camera_pair":
                self._authorized(args.get("generation"))
                pair = self.camera.capture_raw_pair({"run_id": args["run_id"]})
                after = _state_pose(self._state())
                if (pair["camera_ids"] != route["camera_ids"] or not same_position(after["capture_pose"], route["end"])
                        or before["motion_time"] != after["motion_time"]):
                    raise ValueError("Camera assignment or printer pose changed during the paired capture.")
                return {**pair, "pose_before": before, "pose_after": after}
            target_xy = next((s["target_xy"] for s in reversed(plan["steps"][:route["step_index"]])
                              if s["action"] in ("pump", "droplet")), None)
        if args.get("source_pair"):
            return self.camera.capture(args)
        if self.mode == "simulation":
            if not same_position(
                _state_pose(self._state())["capture_pose"], CAPTURE_POSE
            ):
                raise ValueError("Stereo capture requires the registered camera pose.")
            args["captured_at"] = args.get("now", time.time())
            scenario = args.get("scenario", "drying")
            args["scenario"] = {"offset": "shift", "drying": "mixed"}.get(
                scenario, scenario
            )
        if plan and not cycle:
            self._validate(plan)
        if cycle:
            # Center the synthetic frame and observation analysis on the last approved outlet target.
            args["plan"] = {"target_xy": target_xy}
            self._authorized(args.get("generation"))
        result = self.camera.capture(args)
        if args["kind"] == "observation":
            run_dir = self.data_dir / "runs" / args["run_id"]
            tmp = run_dir / ("last-observation-" + uuid.uuid4().hex + ".tmp")
            tmp.write_bytes(
                _json(
                    {
                        "target_xy": target_xy,
                        "scenario": args.get("scenario"),
                        "index": args.get("index", 0),
                        "capture_id": result["capture_id"],
                    }
                )
            )
            os.replace(tmp, run_dir / "last-observation.json")
        if plan and args["kind"] == "reference":
            self.fresh.pop(plan["device_proof"], None)
            self._reference_marker(plan).unlink(missing_ok=True)
            if result.get("quality") != "ok" or result.get("drops"):
                return result
            _empty_reference(result)
            corners = result["slide_polygon_xy"]
            corner_drift = max(
                min(math.dist(old, new) for new in corners)
                for old in plan["slide_polygon_xy"]
            )
            if (
                not _in_slide(plan["target_xy"], corners)
                or corner_drift > 1.0
                or math.dist(result["slide_center_xy"], plan["preview_slide_center_xy"])
                > 1.0
            ):
                raise ValueError(
                    "Slide position changed since preview. Capture and approve a new route."
                )
            self._reference_marker(plan).write_text(result["capture_id"])
            self.fresh[plan["device_proof"]] = time.monotonic()
        return result

    def _observed_target(self, args):
        run_id = args["run_id"]
        if not isinstance(run_id, str) or not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,128}", run_id
        ):
            raise ValueError("Invalid run ID.")
        marker = self.data_dir / "runs" / run_id / "last-observation.json"
        if not marker.exists():
            raise ValueError(
                "Acquire a measured stereo observation before requesting a corrected route."
            )
        last = json.loads(marker.read_text())
        pair = self.camera.capture(
            {
                "run_id": run_id,
                "kind": "observation",
                "index": last["index"],
                "plan": {"target_xy": last["target_xy"]},
                "scenario": last["scenario"],
                "captured_at": args.get("now", time.time()),
            }
        )
        xy = args["target_xy"]
        if not isinstance(xy, (list, tuple)) or len(xy) != 2:
            raise ValueError("Choose the measured XY center of the drop.")
        xy = [number(n, "Drop center") for n in xy]
        matches = [
            d
            for d in pair["drops"]
            if d.get("status") == "matched"
            and d.get("center_xy")
            and math.dist(d["center_xy"], xy) <= 1.0
        ]
        if (
            pair.get("center_quality", pair["quality"]) != "ok"
            or len(matches) != 1
            or not pair.get("slide_polygon_xy")
            or not _in_slide(xy, pair["slide_polygon_xy"])
            or not all(0 <= v <= 200 for v in xy)
        ):
            raise ValueError(
                "Corrected target is not confirmed by a fresh stereo pair."
            )
        return pair

    def _preview_center(self, args, speeds=None):
        state = self._state()
        if not same_position(_state_pose(state)["capture_pose"], CAPTURE_POSE):
            raise ValueError(
                "A corrected route must start at the registered capture pose."
            )
        pair = self._observed_target(args)
        xy = list(args["target_xy"])
        offset, revision = self._raman_offset()
        endpoint = [xy[0] - offset[0], xy[1] - offset[1], CAPTURE_POSE[2]]
        movement, a = _route(state, endpoint, "retarget", cycle_speeds=speeds)
        _, b = _route(_project(state, movement["end"]), list(CAPTURE_POSE), "return", cycle_speeds=speeds)
        plan = {
            "device_run_id": args["run_id"],
            "nonce": secrets.token_hex(12),
            "purpose": "inspect_center",
            "mode": self.mode,
            "target_xy": xy,
            "dose": None,
            "calibration_revision": revision,
            "capture_pose": list(CAPTURE_POSE),
            "tool": "Raman spot XY at travel height",
            "focus_z_mm": None,
            "preview_slide_center_xy": pair["slide_center_xy"],
            "slide_polygon_xy": pair["slide_polygon_xy"],
            "reference_images": pair["images"],
            "routes": [a, b],
        }
        return self._signed(plan, speeds, args.get("droplet_settings"))

    def _manual_host(self):
        return os.getenv("SSH_HOST") if self.mode == "hardware" else None

    def _preview_manual(self, args, speeds=None):
        motion = args.get("motion")
        required = {"frame", "axes"}
        preset = motion.get("preset") if isinstance(motion, dict) else None
        if preset is not None:
            required.update(("preset", "clear_saved_mesh", "without_nano"))
            if (preset not in ("home", "mesh_only") or motion.get("frame") != "absolute"
                    or "speed_mm_s" in motion or type(motion.get("clear_saved_mesh")) is not bool
                    or type(motion.get("without_nano")) is not bool
                    or (preset == "home" and (motion.get("axes") != dict(zip("xyz", HOME_XYZ)) or not speeds))
                    or (preset == "mesh_only" and (motion.get("axes") != {} or not motion["clear_saved_mesh"]))):
                raise ValueError("Use preview_home or preview_mesh_clear for a fixed printer request.")
        if isinstance(motion, dict) and "clear_saved_mesh" in motion:
            if type(motion["clear_saved_mesh"]) is not bool or (motion["clear_saved_mesh"] and not preset and not speeds):
                raise ValueError("A combined mesh and travel preview requires speeds and an explicit unload flag.")
            required.add("clear_saved_mesh")
        if isinstance(motion, dict) and "without_nano" in motion:
            required.add("without_nano")
            if type(motion["without_nano"]) is not bool:
                raise ValueError("Specify whether the printer is isolated.")
            if motion["without_nano"]:
                printer_only.check_request("manual_move", motion=motion, settings=args.get("droplet_settings"))
                if not speeds:
                    raise ValueError("Specify this move's XY and Z speeds.")
        if isinstance(motion, dict) and motion.get("frame") == "pump_absolute":
            required.add("channel")
        if not isinstance(motion, dict) or set(motion) - {"speed_mm_s"} != required:
            raise ValueError("Specify the motion frame and the printer axes in millimeters.")
        axes = motion["axes"]
        if motion["frame"] not in ("relative", "absolute", "raman_absolute", "pump_absolute"):
            raise ValueError("Use relative or absolute printer coordinates.")
        if not isinstance(axes, dict) or (not axes and preset != "mesh_only") or not axes.keys() <= {"x", "y", "z"}:
            raise ValueError("Specify at least one of the printer axes x, y or z.")
        state = self._state()
        has_mesh = mesh_active(state.get("bed_mesh"))
        start, _ = check_state(
            state, stationary=True, z_offset=fixed_z_offset(state),
            allow_mesh_z_correction=has_mesh,
        )
        end = list(start)
        for axis, value in axes.items():
            i = "xyz".index(axis)
            value = number(value, axis.upper() + " in millimeters")
            end[i] = start[i] + value if motion["frame"] == "relative" else value
        if motion["frame"] in ("raman_absolute", "pump_absolute"):
            if set(axes) != set("xyz"):
                raise ValueError("Specify the tool target X and Y and absolute printer Z.")
            offset, revision = self._motion_offset(motion)
            end = tool_printer_xyz(dict(zip("xyz", end)), offset)
        speed = number(motion["speed_mm_s"], "Speed in mm/s") if "speed_mm_s" in motion else None
        if preset == "mesh_only":
            route = _stationary_route(state, start)
        else:
            _, route = _route(state, end, "manual_move", speed, mesh_preview=has_mesh, cycle_speeds=speeds)
        blocker = None if self._motion_enabled() else "motion_disabled"
        if has_mesh and motion.get("clear_saved_mesh"):
            try:
                route["unload_mesh"] = saved_mesh_identity(state["bed_mesh"])
            except ValueError:
                blocker = "mesh_not_saved"
        elif has_mesh:
            blocker = "bed_mesh_active"
        if not route["waypoints"] and not preset:
            raise ValueError("Requested move is already at the current printer position.")
        if motion.get("without_nano") and route["waypoints"]:
            with self.nano.lock:
                try:
                    printer_only.require_no_pump_session(self)
                except (ValueError, OSError, RuntimeError):
                    blocker = "nano_isolation_required"
        elif (preset == "home" and route["waypoints"] and not blocker
                and self.mode == "hardware" and not self.printer_only):
            try:
                board = self._pump_status()
                if not board.get("connected") or board.get("active_pulse") or "ON" in board.get("output_state", "").split():
                    blocker = "nano_not_idle"
            except (OSError, RuntimeError, ValueError, pump.PumpError, subprocess.SubprocessError):
                blocker = "nano_unavailable"
        plan = {
            "device_run_id": args["run_id"],
            "nonce": secrets.token_hex(12),
            "purpose": "manual_move",
            "mode": self.mode,
            "motion": motion,
            "motion_enabled": blocker is None,
            "preview_blocker": blocker,
            "printer_host": self._manual_host(),
            "routes": [route],
            "dose": None,
        }
        if motion["frame"] in ("raman_absolute", "pump_absolute"):
            plan["calibration_revision"] = revision
        return self._signed(plan, speeds, args.get("droplet_settings"))

    def _cycle_setup(self):
        profile = self._device_profile()
        offsets = [self._outlet_offset(i, profile) for i in range(1, 5)]
        raman, raman_revision = self._raman_offset()
        board = self._pump()
        if not set(range(1, 5)).issubset(board["channels"]):
            raise ValueError("This cycle requires four connected pump channels.")
        blockers = []
        if not self._motion_enabled():
            blockers.append("motionLocked")
        if self.mode == "hardware":
            if os.getenv("LAB_ALLOW_DISPENSE") != "1":
                blockers.append("cycleDosingLocked")
            if any(profile.get("pump_working_z_mm", {}).get(str(i)) != 2 for i in range(1, 5)):
                blockers.append("cycleWorkingZ")
        revision = hashlib.sha256(_json([offsets, profile, raman_revision, board["firmware"],
                                         self._manual_host(), os.getenv("LAB_PUMP_PORT")])).hexdigest()
        return offsets, raman, board["firmware"], revision, blockers

    def _preview_cycle(self, run_id, speeds=None, settings=None):
        offsets, raman, firmware, revision, blockers = self._cycle_setup()
        try:
            state = self._state()
        except PrinterError:
            # The calibrated stops are still useful to review. Only a new live
            # preview can supply the initial pose, checked path and approval.
            state = None
            blockers.append("cyclePrinterOffline")
        mesh = state is not None and mesh_active(state.get("bed_mesh"))
        if mesh:
            blockers.append("bedMeshPreview")
        routes = []

        def add(leg, point, *, target=None, dose=None):
            nonlocal state
            if state is None:
                route = {"leg": leg, "end": point}
            else:
                _, route = _route(state, point, leg, mesh_preview=mesh, cycle_speeds=speeds)
                state = _project(state, route["end"])
            if target is not None:
                route["tool_target"] = target
            if dose is not None:
                route["dose_after_arrival"] = dose
            routes.append(route)

        home = list(HOME_XYZ)
        target = {"x": 100, "y": 100, "z": 2}
        add("cycleHome", home)
        add("cycleNozzle", list(target.values()))
        for channel, offset in enumerate(offsets, 1):
            add(f"lift_{channel}", [*routes[-1]["end"][:2], 20])
            add(f"pump_{channel}", tool_printer_xyz(target, offset), target=list(target.values()),
                dose={"channel": channel, "power_pct": 100, "seconds": 2, "firmware": firmware})
        add("lift_raman", [*routes[-1]["end"][:2], 20])
        target = {**target, "z": 5}
        add("cycleRaman", tool_printer_xyz(target, raman), target=list(target.values()))
        add("cycleReturn", home)
        plan = {"purpose": "four_pump_cycle", "mode": self.mode, "device_run_id": run_id,
                "nonce": secrets.token_hex(12), "calibration_revision": revision,
                "blockers": blockers, "routes": routes, "dose": None}
        return self._signed(plan, speeds, settings)

    def _custom_stops(self, steps, settings=None, *, without_nano=False):
        """Resolve only the requested tools. Unknown hardware stays visible and unapprovable."""
        for step in steps:
            Laser.require_supported(self.mode, step)
        if self.printer_only or without_nano:
            printer_only.check_request("custom_cycle", steps=steps, settings=settings)
        pumps = [s for s in steps if s["action"] in ("pump", "droplet")]
        profile = self._device_profile() if pumps else {}
        heights_by_site = site_heights(profile)
        blockers = []
        if not self._motion_enabled():
            blockers.append("motionLocked")
        if pumps and self.mode == "hardware" and os.getenv("LAB_ALLOW_DISPENSE") != "1":
            blockers.append("cycleDosingLocked")
        # A serial fault in the ordinary configuration always blocks motion.
        firmware = None
        if without_nano:
            with self.nano.lock:
                try:
                    printer_only.require_no_pump_session(self)
                except (ValueError, OSError, RuntimeError):
                    blockers.append("cycleIsolationRequired")
        elif not self.printer_only:
            try:
                board = self._pump_status()
            except (OSError, RuntimeError, ValueError, pump.PumpError, subprocess.SubprocessError):
                board = {}
            firmware = board.get("firmware")
            if (not board.get("connected") or board.get("active_pulse") or "ON" in board.get("output_state", "").split()
                    or any(s["channel"] not in board["channels"] for s in pumps)):
                blockers.append("cyclePumpUnavailable")
        camera_revision = None
        if any(s["action"] == "capture" for s in steps):
            try:
                camera = self.camera.status()
                camera_revision = self._camera_revision()
                camera_ready = camera["connected"] and camera.get("registered_capture_available", True)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                camera_ready = False
            if not camera_ready:
                blockers.append("cycleCameraUnavailable")
        pair_ids = None
        if any(s["action"] == "camera_pair" for s in steps):
            try:
                camera = self.camera.status(refresh=True)
                if camera.get("raw_capture_available"):
                    pair_ids = camera["camera_ids"]
            except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
            if not pair_ids:
                blockers.append("cycleRawPairUnavailable")
        detector = (spectra.instrument_status(self.mode, refresh=True)
                    if any(s["action"] == "spectrum" for s in steps) else None)
        raman = detector is not None or any(s.get("tool") == "raman" for s in steps)
        raman_offset, raman_revision = self._raman_offset() if raman else (None, None)
        stops = []
        for index, step in enumerate(steps):
            action = step["action"]
            stop = {"action": action, "step_index": index, "leg": f"step_{index + 1}_{action}"}
            if action in ("pump", "droplet"):
                channel = step["channel"]
                pulse = droplet_recipe(settings, channel) if action == "droplet" else step
                power, seconds = pulse["power_pct"], pulse["seconds"]
                _check_pulse_limits(profile, channel, power, seconds)
                ms = pump.pwm_parameters(channel, power, seconds)[2]
                if ms / 1000 != seconds:
                    raise ValueError("Use a whole number of milliseconds for each pump pulse.")
                if firmware and firmware not in pump.PWM_VERSIONS:
                    try:
                        pump.pulse_duration_ms(seconds)
                    except ValueError:
                        blockers.append("cyclePulseUnsupported")
                    if power != 100:
                        blockers.append("cyclePulseUnsupported")
                xy = step["target_xy"]
                stop["printer_xy"], z = self._outlet_position(channel, xy, profile, heights_by_site)
                if z is None:
                    blockers.append("cycleWorkingZ")
                elif "target_z_mm" in step and step["target_z_mm"] != z:
                    raise ValueError(f"Pump {channel} must use its calibrated working Z ({z:g} mm).")
                stop["end"] = [*stop["printer_xy"], z] if z is not None else None
                stop["tool_target"] = [*xy, z]
                stop["dose_after_arrival"] = {"channel": channel, "power_pct": power,
                                              "seconds": seconds, "firmware": firmware}
                if action == "droplet":
                    stop["dose_after_arrival"]["requested_droplets"] = 1
            elif action in ("path", "circle"):
                points = circle_points(step) if action == "circle" else step["targets_xyz"]
                path = ([tool_printer_xyz(dict(zip("xyz", point)), raman_offset) for point in points]
                        if step["tool"] == "raman" else points)
                stop.update(path=path, tool_entry=points[0], tool_target=points[-1], end=path[-1])
                if action == "circle":
                    center = step["center_xyz"]
                    machine = (tool_printer_xyz(dict(zip("xyz", center)), raman_offset)
                               if step["tool"] == "raman" else center)
                    circle = {k: step[k] for k in ("radius_mm", "segments", "clockwise", "visit_center")}
                    stop.update(circle={**circle, "center_xyz": machine}, tool_target=center)
            elif action in ("move", "spectrum"):
                xyz = step["target_xyz"]
                stop["tool_target"] = xyz
                stop["end"] = (tool_printer_xyz(dict(zip("xyz", xyz)), raman_offset)
                               if action == "spectrum" or step["tool"] == "raman" else xyz)
                if action == "spectrum":
                    request = {k: v for k, v in step.items() if k not in ("action", "target_xyz")}
                    stop["spectrum_after_arrival"], issues = spectra.resolve_settings(request, detector)
                    blockers.extend(issues)
            elif action in ("capture", "camera_pair"):
                stop.update(end=list(CAPTURE_POSE), capture_after_arrival=True)
                if action == "camera_pair":
                    stop["camera_ids"] = pair_ids
            else:
                stop["end"] = list(HOME_XYZ)
            stops.append(stop)
        revision = hashlib.sha256(_json([stops, profile, firmware, raman_revision, camera_revision,
                                         self._manual_host(), os.getenv("LAB_PUMP_PORT")])).hexdigest()
        return stops, revision, list(dict.fromkeys(blockers))

    def _preview_custom_cycle(self, run_id, values, speeds=None, settings=None, *,
                              without_nano=False, return_home=True):
        steps = normalized_steps(values)
        printer_only.check_route_options(steps, settings, without_nano=without_nano, return_home=return_home)
        if speeds is None and (without_nano or not return_home or any(s["action"] in ("path", "circle") for s in steps)):
            raise ValueError("Specify this route's XY and Z speeds.")
        if return_home and speeds is not None and steps[-1]["action"] != "home":
            steps.append({"action": "home"})
        stops, revision, blockers = self._custom_stops(steps, settings, without_nano=without_nano)
        try:
            state = self._state()
        except PrinterError:
            state = None
            blockers.append("cyclePrinterOffline")
        mesh = state is not None and mesh_active(state.get("bed_mesh"))
        if mesh:
            blockers.append("bedMeshPreview")
        routes = []
        for stop in stops:
            end = stop["end"]
            if state is None or end is None:
                routes.append(stop)
                state = None
                continue
            start = state["motion_report"]["live_position"]
            # Change tool/XY above the same 20 mm clearance used by the four-pump cycle.
            lateral = any(abs(a - round(b, 3)) > REPORT_ROUNDOFF for a, b in zip(start[:2], end[:2]))
            if max(start[2], end[2]) < TRAVEL_CLEARANCE_MM and lateral:
                lift = f"step_{stop['step_index'] + 1}_lift"
                _, route = _route(state, [*start[:2], TRAVEL_CLEARANCE_MM], lift, mesh_preview=mesh, cycle_speeds=speeds)
                routes.append({**route, "action": "lift", "step_index": stop["step_index"]})
                state = _project(state, route["end"])
            if "path" in stop:
                # Changing height still needs the normal monitored clearance legs.
                first = stop["path"][0]
                if round(start[2], 3) != round(first[2], 3):
                    _, entry = _route(state, first, stop["leg"] + "_entry", mesh_preview=mesh, cycle_speeds=speeds)
                    routes.append({**entry, "action": "move", "step_index": stop["step_index"],
                                   "tool_target": stop["tool_entry"]})
                    state = _project(state, entry["end"])
                _, route = _path_route(state, stop, speeds, mesh_preview=mesh)
            else:
                _, route = _route(state, end, stop["leg"], mesh_preview=mesh, cycle_speeds=speeds)
            routes.append({**stop, **route})
            state = _project(state, route["end"])
        plan = {"purpose": "custom_cycle", "mode": self.mode, "device_run_id": run_id,
                "nonce": secrets.token_hex(12), "calibration_revision": revision, "steps": steps,
                "blockers": blockers, "routes": routes, "dose": None}
        if without_nano:
            plan["without_nano"] = True
        return self._signed(plan, speeds, settings)

    def _focus_preview(self, args):
        """Validate an ordinary dry route and independently preflight the detector."""
        focus = FocusSweep.model_validate(args["focus"])
        focus.validate_mode(self.mode)
        speeds = CycleSpeeds.model_validate(args["speeds"]).model_dump()
        plan = self._preview_custom_cycle(args["run_id"], focus.moves(), speeds,
                                         without_nano=args.get("without_nano", False))
        spec = focus.model_dump(exclude_none=True)
        spec["settings"], issues = spectra.resolve_settings(
            spec["settings"], spectra.instrument_status(self.mode, refresh=True))
        plan["focus"] = spec
        plan["blockers"].extend(issues)
        raman_sop.attach(plan)
        plan["device_proof"] = self._signature(plan)
        return plan

    def _preview(self, args):
        if not isinstance(args.get("run_id"), str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", args["run_id"]):
            raise ValueError("Invalid run ID.")
        purpose = args.get("purpose", "footprint")
        if args.get("lcu_sequence") is not None and purpose != "spectrum":
            raise ValueError("An LCU sequence is only valid for a stationary simulation.")
        settings = args.get("droplet_settings")
        self._check_printer_session()
        if purpose == "raman_focus":
            if settings is not None or "steps" in args:
                raise ValueError("A Raman focus route accepts only focus targets and travel settings.")
            return self._focus_preview(args)
        if self.printer_only and purpose != "spectrum":
            printer_only.check_request(purpose, motion=args.get("motion"),
                                       steps=normalized_steps(args.get("steps")) if purpose == "custom_cycle" else None,
                                       settings=settings)
        if settings is not None:
            settings = normalized_droplet_settings(settings)
            args = {**args, "droplet_settings": settings}
        speeds = CycleSpeeds.model_validate(args["speeds"]).model_dump() if "speeds" in args else None
        if purpose == "spectrum":
            parent = args.get("focus_plan")
            sequence = args.get("lcu_sequence")
            if sequence is not None:
                if parent is not None or args.get("raman") is not None:
                    raise ValueError("An LCU sequence must be a standalone stationary simulation.")
                sequence = LcuSequence.bind(self.mode, args["settings"], sequence)
            if parent is not None:
                self._validate(parent)
                if parent["device_run_id"] != args["run_id"] or "focus" not in parent:
                    raise ValueError("The focus route must belong to this experiment.")
                index = args["focus_index"]
                if type(index) is not int or not 0 <= index < len(parent["routes"]):
                    raise ValueError("Invalid focus position.")
                route = parent["routes"][index]
                if route["action"] != "move":
                    raise ValueError("No spectrum is allowed during clearance or return home.")
                request = parent["focus"]["settings"]
            else:
                request = args["settings"]
            Laser.require_supported(self.mode, request)
            settings, blockers = spectra.resolve_settings(request, spectra.instrument_status(self.mode, refresh=True))
            plan = {"purpose": purpose, "mode": self.mode, "device_run_id": args["run_id"],
                    "nonce": secrets.token_hex(12), "routes": [], "dose": None,
                    "settings": settings, "blockers": blockers}
            if sequence is not None:
                plan["lcu_sequence"] = sequence
            point = (args.get("raman") or {}).get("focus_point")
            if point:
                if parent is not None or settings.get("laser"):
                    raise ValueError("A supervised focus point cannot include a laser command.")
                offset, revision = self._raman_offset()
                x, y = point["target_xy"]
                expected = tool_printer_xyz({"x": x, "y": y, "z": point["z_mm"]}, offset)
                pose = _state_pose(self._state())
                if pose["motion_time"] is None:
                    raise ValueError("A focus measurement requires a printer motion timestamp.")
                if not same_position(pose["capture_pose"], expected):
                    raise ValueError("Raman spot is not at the specified XYZ. Review positioning separately.")
                plan.update(laser_pose=pose, tool_target=[x, y, point["z_mm"]], calibration_revision=revision)
            elif settings.get("laser") or parent is not None:
                plan["laser_pose"] = _state_pose(self._state())
            if parent is not None:
                if not same_position(plan["laser_pose"]["capture_pose"], route["end"]):
                    raise ValueError("Printer is not at the approved focus position.")
                plan.update(focus_parent=parent["device_proof"], focus_leg=route["leg"], tool_target=route["tool_target"])
            return self._signed(plan, None, raman=args.get("raman"))
        if purpose == "custom_cycle":
            return self._preview_custom_cycle(
                args["run_id"], args.get("steps"), speeds, settings,
                without_nano=args.get("without_nano", False), return_home=args.get("return_home", True)
            )
        if purpose == "four_pump_cycle":
            return self._preview_cycle(args["run_id"], speeds, settings)
        if purpose == "inspection_position":
            if same_position(_state_pose(self._state())["capture_pose"], CAPTURE_POSE):
                return {"at_capture_pose": True}
            return self._preview_manual({**args, "motion": {"frame": "absolute", "axes": dict(zip("xyz", CAPTURE_POSE))}}, speeds)
        if purpose == "manual_move":
            return self._preview_manual(args, speeds)
        if purpose == "inspect_center":
            return self._preview_center(args, speeds)
        if purpose not in {"footprint", "pump_off_rehearsal", "manual_pump"}:
            raise ValueError("Unknown device plan purpose.")
        run_id = args["run_id"]
        channel = args.get("pump_channel", 1)
        board = self._pump()
        if type(channel) is not int or channel not in board["channels"]:
            raise ValueError("Select an available Nano channel.")
        dose = None
        if purpose in {"footprint", "manual_pump"}:
            recipe = droplet_recipe(settings, channel) if purpose == "footprint" and settings is not None else None
            power = args.get("power_pct", recipe["power_pct"] if recipe else 100)
            _, power = pump.pwm_power(channel, power)
            if purpose == "footprint" and power < 0:
                raise ValueError("Use a forward deposition pulse.")
            seconds = number(args.get("seconds", recipe["seconds"] if recipe else 0.5), "Pulse duration")
            ms = (pump.pwm_parameters(channel, power, seconds)[2]
                  if purpose == "manual_pump" and "timed_pwm" in board["modes"]
                  else pump.pulse_duration_ms(seconds))
            if abs(ms / 1000 - seconds) > 1e-9 or (recipe and ms / 1000 != seconds):
                raise ValueError("Use a whole number of milliseconds.")
            if power != 100 and "timed_pwm" not in board["modes"]:
                raise ValueError(
                    "Selected Nano firmware only supports a fixed-output pulse."
                )
            dose = {
                "channel": channel,
                "power_pct": power,
                "seconds": seconds,
                "firmware": board["firmware"],
            }
            if recipe:
                if (power, seconds) != (recipe["power_pct"], recipe["seconds"]):
                    raise ValueError("Footprint dose must match this experiment's one-droplet settings.")
                _check_pulse_limits(self._device_profile(), channel, power, seconds)
                dose["requested_droplets"] = 1
        if purpose == "manual_pump":
            plan = {"purpose": purpose, "mode": self.mode, "device_run_id": run_id,
                    "nonce": secrets.token_hex(12), "routes": [], "dose": dose,
                    "pump_port": os.getenv("LAB_PUMP_PORT"), "pump_enabled": self.manual_pump_enabled()}
            return self._signed(plan, speeds, settings)
        offset, z, revision = self._configuration(channel)
        state = self._state()
        pose = _state_pose(state)["capture_pose"]
        if not same_position(pose, CAPTURE_POSE):
            raise ValueError(
                f"Set the printer to registered capture pose {list(CAPTURE_POSE)} and preview again."
            )
        pair = self._capture(
            {
                "run_id": run_id,
                "kind": "reference",
                "index": 0,
                **{k: args[k] for k in ("scenario", "now") if k in args},
            }
        )
        _empty_reference(pair)
        xy = (
            pair["slide_center_xy"]
            if args.get("target_xy") is None
            else args["target_xy"]
        )
        if not isinstance(xy, (list, tuple)) or len(xy) != 2:
            raise ValueError("Target must have two bed coordinates.")
        xy = [number(n, "Bed coordinate") for n in xy]
        if any(not 0 <= val <= 200 for val in xy) or not _in_slide(
            xy, pair["slide_polygon_xy"]
        ):
            raise ValueError("Target is outside the registered slide interior.")
        endpoint = [xy[0] - offset[0], xy[1] - offset[1], z]
        approach, a = _route(state, endpoint, "approach", cycle_speeds=speeds)
        _, b = _route(_project(state, approach["end"]), list(CAPTURE_POSE), "return", cycle_speeds=speeds)
        plan = {
            "device_run_id": run_id,
            "purpose": purpose,
            "pump_channel": channel,
            "nonce": secrets.token_hex(12),
            "mode": self.mode,
            "target_xy": xy,
            "calibration_revision": revision,
            "capture_pose": list(CAPTURE_POSE),
            "preview_slide_center_xy": pair["slide_center_xy"],
            "slide_polygon_xy": pair["slide_polygon_xy"],
            "reference_images": pair["images"],
            "routes": [a, b],
            "dose": dose,
        }
        return self._signed(plan, speeds, settings)

    def _authorized(self, generation):
        with self.nano.lock:
            if type(generation) is not int or generation != self.generation:
                raise ValueError("The physical command was cancelled before dispatch.")

    def _acquire_spectrum(self, plan, leg, generation):
        self._authorized(generation)
        self._validate(plan)
        before = None
        sequence = None
        if plan["purpose"] == "spectrum" and (leg == "stationary" or "lcu_sequence" in plan):
            settings = plan["settings"]
            if "lcu_sequence" in plan:
                sequence = LcuSequence.model_validate(plan["lcu_sequence"])
                settings = sequence.reading(settings, leg)
            if settings.get("laser") or "focus_parent" in plan or plan["raman_sop"].get("focus_point"):
                before = _state_pose(self._state())
                expected = plan["laser_pose"]["capture_pose"]
                if not same_position(before["capture_pose"], expected) or before["motion_time"] != plan["laser_pose"]["motion_time"]:
                    raise ValueError("Stage moved since the stationary preview. Request a fresh review.")
        elif plan["purpose"] == "custom_cycle":
            route = next((r for r in plan["routes"] if r["leg"] == leg), None)
            if not route or not route.get("spectrum_after_arrival"):
                raise ValueError("Acquisition must match a reviewed spectrum step.")
            before = _state_pose(self._state())
            expected = route["end"]
            if not same_position(before["capture_pose"], expected):
                raise ValueError("Printer is not at the approved Raman position.")
            settings = route["spectrum_after_arrival"]
        else:
            raise ValueError("No approved spectrum request.")

        def check_permit():
            self._authorized(generation)
            if "lcu_sequence" in plan and (self.laser_ticket_valid is None
                                           or not self.laser_ticket_valid(plan, leg, generation)):
                raise ValueError("The current approved LCU ticket is no longer valid.")

        if "focus_parent" in plan and not settings.get("laser"):
            raise ValueError("An automated focus scan requires the signed laser settings.")
        sop = plan["raman_sop"]
        if self.mode == "hardware" or sop["role"] in ("dark", "sample"):
            if self.laser_ticket_valid is None or not self.laser_ticket_valid(plan, leg, generation):
                raise ValueError("This reading requires the current approved Raman SOP and acquisition ticket.")
        if settings.get("laser"):
            Laser.require_supported(self.mode, settings)
            if self.laser_ticket_valid is None or not self.laser_ticket_valid(plan, leg, generation):
                raise ValueError("This scan requires the current approved acquisition ticket.")
            # Claim this exact signed leg before acquisition. A failed attempt cannot be replayed.
            folder = self.data_dir / "runs" / plan["device_run_id"]
            folder.mkdir(parents=True, exist_ok=True)
            marker = folder / f"laser-submitted-{plan['device_proof']}-{leg}"
            try:
                _write_dose_marker(marker, {"leg": leg, "settings": settings})
            except FileExistsError:
                raise ValueError("This laser exposure has already been submitted.") from None
            self.laser.require_off(settings)
            with self.laser.exposure(settings, check_permit) as exposure:
                if self.mode == "simulation" and sequence and sequence.loses_link(leg):
                    # Lose the link before a reading is saved. Unwinding the in-memory
                    # simulator must not count as an OFF reply from the modeled device.
                    return {"synthetic": True, "simulated_usb_loss": True, "settings": settings, "leg": leg}
                result = spectra.record(self.data_dir, plan["device_run_id"], self.mode, settings, check_permit,
                                        focus_xyz=plan.get("tool_target"), simulate_clipping="lcu_sequence" in plan)
            self.laser.require_off(settings)
            result["laser_exposure"] = exposure
        else:
            simulated_point = (sop.get("focus_point") or {}) if self.mode == "simulation" else {}
            result = spectra.record(self.data_dir, plan["device_run_id"], self.mode, settings, check_permit,
                                    focus_xyz=plan.get("tool_target") if self.mode == "simulation" else None,
                                    simulated_focus_power_pct=simulated_point.get("requested_power_pct"),
                                    settling_scans=sop["settling_scans"])
        result.update(raman_role=sop["role"], raman_sop_version=sop["version"])
        if before is not None:
            after = _state_pose(self._state())
            if (not same_position(after["capture_pose"], expected)
                    or before["motion_time"] != after["motion_time"]):
                raise ValueError("Printer pose changed during acquisition.")
            result.update(pose_before=before, pose_after=after)
            if sop.get("focus_point"):
                if plan["calibration_revision"] != self._raman_offset()[1]:
                    raise ValueError("Raman offset changed during acquisition. Verify shutdown locally.")
                result.update(tool_target=plan["tool_target"], focus_point=sop["focus_point"],
                              calibration_revision=plan["calibration_revision"])
            if plan["purpose"] == "custom_cycle":
                result["tool_target"] = route["tool_target"]
        return result

    def _reference_marker(self, plan):
        return (
            self.data_dir
            / "runs"
            / plan["device_run_id"]
            / ("empty-slide-" + plan["device_proof"])
        )

    def _guard_motion(self, plan):
        if self.printer_only or printer_only.standalone(plan):
            self._check_printer_session()
            printer_only.check_plan(plan, printer_only.session_for(self, plan))
            with self.nano.lock:
                printer_only.require_no_pump_session(self)
        elif self.mode == "hardware":
            self.nano.require_idle()

    def _prepare_reviewed_mesh(self, plan, route, state, generation):
        """Bind a stationary unload to the signed mesh, start, endpoint and complete reviewed route."""
        motion = plan["motion"]
        if (plan["purpose"] != "manual_move" or route["leg"] != "manual_move"
                or motion.get("clear_saved_mesh") is not True or saved_mesh_identity(state["bed_mesh"]) != route["unload_mesh"]):
            raise ValueError("The reviewed bed mesh changed. Preview again.")
        if motion.get("preset") == "mesh_only":
            start, _ = check_state(state, stationary=True, z_offset=fixed_z_offset(state), allow_mesh_z_correction=True)
            before = _stationary_route(state, start)
        else:
            end = HOME_XYZ if motion.get("preset") == "home" else route["end"]
            _, before = _route(state, end, "manual_move", motion.get("speed_mm_s"),
                               mesh_preview=True, cycle_speeds=plan["speeds"])
        if not _same_route(before, route):
            raise ValueError("Starting pose or route changed before mesh preparation. Preview again.")
        if route["waypoints"]:
            self._guard_motion(plan)
        self._authorized(generation)
        checked(self._printer(), {"action": "mesh-clear", "expected_start": route["start"],
                                  "expected_mesh": route["unload_mesh"]})
        state = self._state()
        start, _ = check_state(state, stationary=True, z_offset=fixed_z_offset(state))
        if (mesh_active(state.get("bed_mesh")) or not same_position(start, route["start"])
                or route["unload_mesh"]["profile"] not in (state["bed_mesh"].get("profiles") or {})):
            raise ValueError("Could not verify stationary mesh unload and saved profile. Inspect the printer.")
        self._authorized(generation)
        return state

    def _move(self, plan, leg, generation):
        self._authorized(generation)
        self._validate(plan)
        if "focus" in plan and (self.laser_ticket_valid is None or not self.laser_ticket_valid(plan, leg, generation)):
            raise ValueError("A focus move requires the current approved motion ticket.")
        if leg not in {r["leg"] for r in plan["routes"]}:
            raise ValueError("Motion leg must be present in the approved route.")
        if not self._motion_enabled():
            raise ValueError("PRINTER_ALLOW_MOTION=1 is required to execute motion.")
        if plan["purpose"] == "manual_move" and plan["preview_blocker"]:
            raise ValueError("This preview was blocked; prepare a fresh preview before motion.")
        route = next(r for r in plan["routes"] if r["leg"] == leg)

        def check_motion_ticket():
            if (self.mode == "hardware" and route["waypoints"]
                    and (self.motion_ticket_valid is None or not self.motion_ticket_valid(plan, leg, generation))):
                raise ValueError("Motion requires this leg's active ticket and a local laser-off confirmation.")

        check_motion_ticket()
        speed = plan["motion"].get("speed_mm_s") if leg == "manual_move" else None
        speeds = plan.get("speeds")
        state = self._state()
        if "unload_mesh" in route:
            state = self._prepare_reviewed_mesh(plan, route, state, generation)
            if not route["waypoints"]:
                return {"acknowledged": True, "leg": leg, "position": route["start"], "mode": self.mode,
                        "unloaded_profile": route["unload_mesh"]["profile"]}
        if "path" in route:
            movement, fresh = _path_route(state, route, speeds)
        else:
            movement, fresh = _route(state, route["end"], leg, speed, cycle_speeds=speeds)
        if not _same_route(fresh, route):
            raise ValueError(
                "Starting pose, trajectory or printer limits changed; preview again."
            )
        if leg == "approach":
            marker = self._reference_marker(plan)
            if not marker.is_file():
                raise ValueError(
                    "A fresh verified reference pair is required at the capture pose."
                )
            if time.monotonic() - self.fresh.get(plan["device_proof"], -math.inf) > 120:
                # The runner can restart between reference and approach. Confirm the
                # slide is still empty at the approved location before dispatch.
                reference = self._capture(
                    {"run_id": plan["device_run_id"], "kind": "reference", "plan": plan}
                )
                _empty_reference(reference)
            marker.unlink()
            self.fresh.pop(plan["device_proof"], None)
        if leg == "retarget":
            self._observed_target(
                {"run_id": plan["device_run_id"], "target_xy": plan["target_xy"]}
            )
        self._guard_motion(plan)
        check_motion_ticket()
        self._authorized(generation)
        if not fresh["waypoints"] and plan["purpose"] in {"four_pump_cycle", "custom_cycle"}:
            return {"acknowledged": True, "leg": leg, "position": fresh["start"], "mode": self.mode}
        reply = run_prepared(self._printer(), None, None, movement)
        if "path" in movement and reply.get("commands") != len(route["waypoints"]):
            raise ValueError("Printer did not confirm the complete path program.")
        if not same_position(reply["reported_position"], route["end"]):
            raise ValueError("Printer did not confirm the approved endpoint.")
        if self.mode == "simulation":
            temp = self.data_dir / "mock-position.tmp"
            temp.write_text(json.dumps(reply["reported_position"]))
            temp.replace(self.data_dir / "mock-position.json")
        return {
            "acknowledged": True,
            "leg": leg,
            "position": reply["reported_position"],
            "mode": self.mode,
            **({"unloaded_profile": route["unload_mesh"]["profile"]} if "unload_mesh" in route else {}),
        }

    def manual_pump_enabled(self):
        return not self.printer_only and (self.mode == "simulation" or os.getenv("LAB_ALLOW_MANUAL_PUMP") == "1")

    def _dispense(self, plan, generation, leg=None):
        if self.printer_only or self.isolated_move or plan.get("printer_only"):
            raise ValueError("Dispensing is disabled in printer-only mode.")
        self._authorized(generation)
        self._validate(plan)
        route = None
        dose = plan["dose"]
        marker_name = "dose-submitted-" + plan["device_proof"]
        if plan["purpose"] in {"four_pump_cycle", "custom_cycle"}:
            route = next((item for item in plan["routes"] if item["leg"] == leg), None)
            dose = (route or {}).get("dose_after_arrival")
            if dose:
                marker_name += "-" + leg
        elif leg is not None:
            raise ValueError("Unexpected dose leg.")
        if dose is None:
            raise ValueError("No dispense is authorized by this motion-only route.")
        if plan["purpose"] == "manual_pump":
            if not plan["pump_enabled"] or not self.manual_pump_enabled():
                raise ValueError("Manual pump control is disabled.")
        elif self.mode == "hardware" and os.environ.get("LAB_ALLOW_DISPENSE") != "1":
            raise ValueError(
                "LAB_ALLOW_DISPENSE=1 is required for a commissioned timed dose."
            )
        if plan["purpose"] != "manual_pump":
            route = route or plan["routes"][0]
            speeds = plan.get("speeds")
            movement, _ = _route(self._state(), route["end"], "approach", cycle_speeds=speeds)
            if (not same_position(movement["start"], route["end"])
                or movement["firmware_limits_mm"] != route["limits"]
                or movement["z_offset_mm"] != route["z_offset_mm"]):
                raise ValueError("Printer is not at the approved deposition pose and calibration.")
        if self._pump()["firmware"] != dose["firmware"]:
            raise ValueError("Nano protocol changed since preview.")
        directory = self.data_dir / "runs" / plan["device_run_id"]
        directory.mkdir(parents=True, exist_ok=True)
        marker = directory / marker_name
        try:
            _write_dose_marker(marker, {"submitted_at": time.time(), "mode": self.mode, "dose": dose})
        except FileExistsError:
            raise ValueError(
                "The dose on this preview has already been submitted."
            ) from None
        if self.mode == "hardware":
            result = self.nano.pulse(dose, lambda: self._authorized(generation))
        else:
            self._authorized(generation)
            result = {"acknowledged": True}
        return {**result, "dose": dose, "mode": self.mode}

    def status(self, *, refresh=False, include=None):
        def observe(func):
            try:
                return func()
            except PrinterLoginRequired as error:
                return {"connected": False, "windows_login": True, "error": str(error)}
            except (
                ValueError,
                OSError,
                RuntimeError,
                KeyError,
                TypeError,
                subprocess.SubprocessError,
                pump.PumpError,
            ) as error:
                return {"connected": False, "error": str(error)}

        def printer_state():
            state = self._state()
            stage = {
                "connected": True,
                "pose": state["motion_report"]["live_position"][:3],
                "state": state["webhooks"]["state"],
                "homed_axes": state["toolhead"]["homed_axes"],
            }
            try:
                stage["travel_limits"] = travel_limits(state)
                active = mesh_active(state.get("bed_mesh"))
                stage["bed_mesh"] = {"active": active}
                if active:
                    stage["bed_mesh"].update(profile=state["bed_mesh"]["profile_name"], can_unload=False)
                    try:
                        saved_mesh_identity(state["bed_mesh"])
                    except ValueError as error:
                        stage["bed_mesh"]["reason"] = str(error)
                    else:
                        stage["bed_mesh"]["can_unload"] = True
                check_state(state, stationary=True, z_offset=fixed_z_offset(state), allow_mesh_z_correction=active)
                if active:
                    stage["motion_issue"] = "mesh"
            except ValueError as error:
                stage.update(motion_issue="state", motion_detail=str(error))
            try:
                pose = _state_pose(state)
                stage["at_capture_pose"] = (pose["motion_time"] is not None
                                            and same_position(pose["capture_pose"], CAPTURE_POSE))
            except (KeyError, TypeError, ValueError):
                stage["at_capture_pose"] = False
            return stage

        def printer():
            stage = observe(printer_state)
            stage["motion_enabled"] = self._motion_enabled()
            if self.printer_only:
                stage["printer_only"] = True
            if self.mode == "hardware":
                host = os.environ.get("SSH_HOST")
                stage["host_configured"] = bool(host)
                if not stage.get("connected") and host:
                    stage["telemetry"] = creality_status(host)
            return stage

        def board():
            if self.printer_only or self.isolated_move:
                return {"connected": False, "printer_only": True, "channels": [],
                        "manual_enabled": False, "dispense_enabled": False}
            result = observe(self._pump_status)
            result["manual_enabled"] = self.manual_pump_enabled()
            result["dispense_enabled"] = self.mode == "simulation" or os.getenv("LAB_ALLOW_DISPENSE") == "1"
            if self.mode == "hardware":
                result["configured_port"] = os.getenv("LAB_PUMP_PORT") or None
            return result

        def cameras():
            result = self.camera.status(refresh=refresh)
            result["target_profile"] = camera_profile_state(self.mode, self.data_dir, result.get("camera_ids"))
            return result

        def spectrometer():
            return {**spectra.instrument_status(self.mode, refresh=refresh),
                    "avasoft8": avasoft.application_status(self.mode)}

        probes = {"printer": printer, "pump": board, "cameras": cameras, "raman": spectrometer}
        names = list(probes) if include is None else list(dict.fromkeys(include))
        # Slow SSH timeouts and the Nano's initial handshake are independent. Only
        # serialize status batches, never hold the motion or emergency stop lock.
        if self.mode == "hardware" and len(names) > 1:
            with self.status_lock, ThreadPoolExecutor(max_workers=len(names)) as pool:
                results = dict(zip(names, pool.map(observe, (probes[name] for name in names))))
        else:
            results = {name: observe(probes[name]) for name in names}
        return {
            "mode": self.mode,
            **results,
            "capabilities": [
                s
                for s, present in (
                    ("camera.capture", results.get("cameras", {}).get("connected")),
                    ("detector.spectrum", results.get("raman", {}).get("acquisition_available")),
                    ("camera.raw_pair", results.get("cameras", {}).get("raw_capture_available")),
                    ("printer.move", results.get("printer", {}).get("connected")),
                    ("pump.dispense", results.get("pump", {}).get("connected")),
                )
                if present
            ],
        }

    def call(self, name, args):
        if name == "read_laser_controller_id":
            return self.laser.read_controller_id(**args)
        if name == "laser_status":
            return self.laser.status(**args)
        if name == "identify_laser_controller":
            return self.laser.identify(**args)
        if name == "calibration_summary":
            return self._calibration_summary()
        if name == "resolve_tool_coordinates":
            return self._resolve_tool_coordinates(args)
        if name == "tool_positions":
            return self._tool_positions(**args)
        if name == "status":
            return self.status(**args)
        if name == "inventory":
            return discover_equipment(self.mode, self.camera, **args)
        if name == "standalone_status":
            # Check isolation without performing any handshake or opening a serial link.
            with self.nano.lock:
                try:
                    self._check_printer_session()
                    printer_only.require_no_pump_session(self)
                except (OSError, ValueError, RuntimeError) as error:
                    return {"available": False, "reason": str(error)}
                return {"available": True}
        if name == "outlet_position":
            try:
                profile = self._device_profile()
                xy, z = self._outlet_position(args["channel"], args["target_xy"], profile, site_heights(profile))
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                return {"error": "invalid_profile"}
            return {"printer_xy_mm": xy, "working_z_mm": z}
        if name == "stop_channel":
            if self.printer_only:
                raise ValueError("Printer-only mode has no pump connection. No stop was acknowledged.")
            channel = args.get("channel")
            if type(channel) is not int or channel not in pump.CHANNELS:
                raise ValueError("Select a valid pump channel.")
            with self.nano.lock:
                if self.nano.interrupt:
                    raise ValueError("Use All pumps off to interrupt the active dose.")
                if self.mode == "hardware":
                    pump.stop_channel(self.nano.connect(), channel)
            return {"mode": self.mode, "channel": channel, "acknowledged": True}
        if name == "permit":
            with self.nano.lock:
                return {"generation": self.generation}
        if name in {"all_off", "stop_motion", "stop_spectrum"}:
            with self.nano.lock:
                self.generation += 1
                if name == "stop_spectrum":
                    # The SDK must be stopped by the polling thread, before AVS_Done.
                    return {"mode": self.mode, "cancel_requested": True}
                if name == "all_off":
                    if self.printer_only:
                        return {"mode": self.mode, "acknowledged": False, "printer_only": True,
                                "error": "No Nano connection. Keep pump power physically disconnected."}
                    result = (
                        self.nano.off()
                        if self.mode == "hardware"
                        else {"acknowledged": True}
                    )
                    return {**result, "mode": self.mode}
            return checked(self._printer(), {"action": "stop"})
        if (
            "run_id" in args
            and args.get("plan")
            and args["run_id"] != args["plan"].get("device_run_id")
        ):
            raise ValueError("Device preview belongs to a different experiment.")
        with self.lock:
            if name == "lcu_visa":
                if self.mode != self.laser.mode:
                    raise ValueError("Mismatched LCU device mode.")
                if args["action"] in ("prepare", "receive") and self.mode == "hardware":
                    if self.desk_reserved or self.owner is None or self.owner.closed:
                        raise ValueError("The LCU diagnostic requires an idle lab with hardware ownership.")
                return self.lcu_visa.check(**args)
            if name == "clear_motion_mesh":
                plan = args["plan"]
                self._validate(plan)
                if (not self._motion_enabled() or plan["purpose"] != "manual_move"
                    or plan["preview_blocker"] != "bed_mesh_active"):
                    raise ValueError("Prepare an active-mesh manual move preview first.")
                mesh = self._state()["bed_mesh"]
                profile = mesh.get("profile_name")
                if mesh_active(mesh):
                    if not profile or profile not in (mesh.get("profiles") or {}):
                        raise ValueError("Save the current bed mesh at the printer before unloading it.")
                    checked(self._printer(), {"action": "mesh-clear"})
                return {"previous_profile": profile, "mesh_active": False}
            if name == "acquire_spectrum":
                return self._acquire_spectrum(args["plan"], args["leg"], args.get("generation"))
            if name == "capture_raw_pair":
                return self.camera.capture_raw_pair(args)
            if name == "camera_exposure_status":
                return self.camera.exposure_status()
            if name == "capture":
                pair = self._capture(args)
                matched = [d for d in pair.get("drops", []) if d.get("status") == "matched" and d.get("center_xy")]
                if matched:
                    try:
                        offset, revision = self._raman_offset()
                    except (KeyError, TypeError, OSError, ValueError):
                        pair["raman_calibration_error"] = "Raman XY calibration is unavailable."
                    else:
                        pair["raman_calibration_revision"] = revision
                        for drop in matched:
                            drop["raman_xy_mm"] = [round(x - shift, 3) for x, shift in zip(drop["center_xy"], offset)]
                return pair
            if name == "preview":
                return self._preview(args)
            if name == "move":
                with self._positioning_scope(args["plan"]):
                    return self._move(args["plan"], args["leg"], args.get("generation"))
            if name == "dispense":
                return self._dispense(args["plan"], args.get("generation"), args.get("leg"))
        raise ValueError("Unknown device operation")

    def close(self):
        try:
            self.camera.close()
        finally:
            try:
                self.nano.close()
            finally:
                if self.owner:
                    self.owner.close()
