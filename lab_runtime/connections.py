"""Local discovery, connection evidence and task-specific equipment checks."""

import json
import os
import platform
import subprocess
import time
from pathlib import Path
from typing import Literal

from serial.tools import list_ports

from .camera_targets import target_profile_path
from .hardware.avantes import spectrometer_status
from .hardware.printer_policy import check_target
from .hardware.windows_cameras import supported_external_camera
from .vision_vendor.target_registration import load_target_profile

Language = Literal["en", "hy"]
Instrument = Literal["printer", "pump", "cameras", "raman"]
Task = Literal["move", "dispense", "manual_pump", "raw_pair", "measure_targets", "registered_pair", "spectrum"]
PROBES = {
    "move": ["printer", "pump"],
    "dispense": ["printer", "pump"],
    "manual_pump": ["pump"],
    "raw_pair": ["cameras"],
    "measure_targets": ["cameras"],
    "registered_pair": ["printer", "cameras"],
    "spectrum": ["raman"],
}
_TEXT = json.loads(Path(__file__).with_name("connection_text.json").read_bytes())


def _translate(language, key, **values):
    return _TEXT[key][1 if language == "hy" else 0].format(**values)


def camera_profile_state(mode, root, ids):
    if mode == "simulation":
        return "synthetic"
    path = target_profile_path(root)
    try:
        if not path.is_file():
            return "missing"
        calibrated, *_ = load_target_profile(path)
    except (OSError, ValueError, OverflowError):
        return "invalid"
    return "configured" if ids == calibrated else "mismatch"


def _camera_inventory(cameras, system):
    def identity(value):
        return value.casefold() if system == "Windows" else value

    ids = [identity(i) for i in cameras.get("camera_ids", [])]
    return [
        {"name": item["name"], "id": item["id"],
         "supported": supported_external_camera(item) if system == "Windows" else system == "Darwin",
         "assigned": [n for n, value in enumerate(ids, 1) if value and value == identity(item["id"])]}
        for item in cameras.get("available", [])
    ]


def discover_equipment(mode, camera, device=None):
    """List candidates only. Never open a candidate serial port, a video stream or an SSH session."""
    system = platform.system()
    data = {"mode": mode, "platform": system, "serial_ports": [], "cameras": [], "spectrometers": [],
            "issues": []}
    if mode == "simulation":
        data["issues"].append("simulation_only")
        return data
    if device in (None, "pump"):
        port = os.getenv("LAB_PUMP_PORT", "")
        try:
            data["serial_ports"] = [
                {"port": item.device, "name": item.description,
                 "assigned": os.path.normcase(item.device) == os.path.normcase(port)}
                for item in sorted(list_ports.comports(), key=lambda p: p.device)
            ]
        except (OSError, RuntimeError, ValueError):
            data["issues"].append("port_scan_failed")
    if device in (None, "cameras"):
        try:
            inventory = camera.status(refresh=True)
            if inventory.get("error"):
                data["issues"].append("camera_scan_failed")
            else:
                data["cameras"] = _camera_inventory(inventory, system)
        except (OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError):
            data["issues"].append("camera_scan_failed")
    if device in (None, "raman"):
        if system == "Windows":
            raman = spectrometer_status(refresh=True)
            data["spectrometers"] = raman["devices"]
            if raman.get("error"):
                data["issues"].append("avaspec_error")
            elif raman.get("busy"):
                data["issues"].append("raman_busy")
        else:
            data["issues"].append("avaspec_windows")
    data["scanned_at"] = time.time()
    return data


def inventory_report(data, language):
    return {**data, "language": language,
            "messages": [_translate(language, issue) for issue in data["issues"]]}


def _printer(stage, system, t):
    windows = system == "Windows"
    telemetry = stage.get("telemetry", {})
    pose = stage.get("pose") if stage.get("connected") else telemetry.get("pose")
    facts = {}
    if pose is not None:
        facts[t("position")] = " · ".join(f"{axis} {v:g}" for axis, v in zip("XYZ", pose))
    if stage.get("connected"):
        facts[t("homed")] = stage.get("homed_axes", "").upper() or t("none")
        facts[t("motion")] = t("enabled" if stage.get("motion_enabled") else "disabled")
        if stage.get("motion_issue"):
            if stage.get("state") != "ready":
                issue = "printer_state"
            elif set(stage.get("homed_axes", "")) != set("xyz"):
                issue = "home_axes"
            elif stage["motion_issue"] == "mesh":
                issue = "mesh"
            else:
                issue = "check_motion"
            if stage.get("motion_detail"):
                facts[t("controller")] = stage["motion_detail"]
            return "limited", t(issue), [issue, "verify_printer"], facts
        if not stage.get("motion_enabled"):
            return "limited", t("motion_off"), ["motion_permission", "verify_printer"], facts
        if stage.get("printer_only") is True:
            return "connected", t("printer_only"), ["keep_isolated", "verify_printer"], facts
        return "connected", t("motion_online"), ["verify_printer"], facts
    login = "windows_login" if windows else "mac_login"
    if stage.get("host_configured") is False:
        return "setup", t("no_host"), ["printer_host", login, "verify_printer"], facts
    if "plink" in stage.get("error", "").lower():
        return "limited", t("no_plink"), ["install_plink", login, "verify_printer"], facts
    if telemetry.get("available"):
        return "limited", t("position_only"), [login, "verify_printer"], facts
    if stage.get("windows_login"):
        return "offline", t("no_ssh"), ["check_network", login, "verify_printer"], facts
    return "offline", t("no_printer"), ["check_network", "printer_host", login, "verify_printer"], facts


def _isolated_pumps(board):
    """Only an explicit printer-only configuration can substitute for Nano telemetry."""
    return (board.get("printer_only") is True and board.get("connected") is False
            and board.get("manual_enabled") is False and board.get("dispense_enabled") is False
            and not any(board.get(k) for k in ("owner", "active_pulse", "output_state", "error")))


def _pump(board, system, t):
    port = board.get("port") or board.get("configured_port")
    facts = {t("port"): port} if port else {}
    if board.get("owner"):
        return "reserved", t("desk_owner"), ["end_desk"], facts
    if board.get("printer_only"):
        if not _isolated_pumps(board):
            return "unknown", t("isolation_conflict"), ["isolation_conflict"], facts
        facts.update({t("dispensing"): t("disabled"), t("manual_pump"): t("disabled")})
        return "disabled", t("isolated_pumps"), ["keep_isolated", "restore_pumps"], facts
    if not board.get("connected"):
        steps = ["connect_nano", "port_windows" if system == "Windows" else "port_unix", "verify_nano"]
        if not port:
            return "setup", t("no_port"), steps, facts
        reason = board.get("error", "").casefold()
        if any(v in reason for v in ("access is denied", "permission", "busy", "in use", "winerror 5")):
            return "busy", t("port_busy"), ["release_port", *steps], facts
        return "offline", t("nano_silent", port=port), steps, facts
    channels = board.get("channels", [])
    facts.update({t("firmware"): board.get("firmware") or t("unknown"),
                  t("channels"): ", ".join(map(str, channels)) or t("none"),
                  t("dispensing"): t("enabled" if board.get("dispense_enabled") else "disabled"),
                  t("manual_pump"): t("enabled" if board.get("manual_enabled") else "disabled")})
    if board.get("active_pulse") or "ON" in board.get("output_state", "").split():
        return "busy", t("output_active"), ["wait_pump"], facts
    if not channels:
        return "limited", t("no_channels"), ["verify_nano"], facts
    steps = ["verify_nano"]
    if not board.get("dispense_enabled"):
        steps.append("dose_permission")
    steps.append("height_setup")
    return "connected", t("channels_on", count=len(channels), port=port or "Nano"), steps, facts


def _cameras(camera, system, t):
    ids = camera.get("camera_ids") or ["", ""]
    candidates = _camera_inventory(camera, system)
    slots = {slot for item in candidates if item["supported"] for slot in item["assigned"]}
    duplicate = bool(ids[0]) and (ids[0].casefold() == ids[1].casefold() if system == "Windows" else ids[0] == ids[1])
    facts = {}
    for index, identity in enumerate(ids, 1):
        status = "found" if index in slots else "absent"
        if not identity:
            status = "unassigned"
        elif duplicate:
            status = "duplicate"
        elif camera.get("error"):
            status = "unknown"
        facts[t("camera_n", n=index)] = t(status)
    facts[t("raw_capture")] = t("available" if camera.get("raw_capture_available") else "unavailable")
    registered = camera.get("connected") and camera.get("registered_capture_available", True)
    facts[t("registered_capture")] = t("available" if registered else "unavailable")
    profile = camera.get("target_profile", "missing")
    facts[t("bed_profile")] = t("profile_" + profile)
    setup = ["connect_windows" if system == "Windows" else "connect_mac", "assign_cameras", "verify_cameras"]
    if system not in {"Windows", "Darwin"}:
        return "unavailable", t("camera_platform"), ["camera_platform"], facts
    if camera.get("error"):
        return "unknown", t("inventory_error"), ["camera_scan_failed", *setup], facts
    if duplicate:
        return "setup", t("duplicate"), setup, facts
    if not all(ids):
        return "setup", t("assign_both"), setup, facts
    if not camera.get("raw_capture_available"):
        return ("limited" if slots else "offline"), t("camera_count", n=len(slots)), setup, facts
    steps = ["verify_cameras"]
    if profile != "configured":
        steps.append("profile_setup")
    if system == "Windows":
        steps.append("windows_pair")
    return "connected", t("raw_online" if not registered else "stereo_online"), steps, facts


def _raman(raman, system, t):
    facts = {t("acquisition"): t("unavailable")}
    app = raman.get("avasoft8", {})
    if app.get("supported"):
        facts["AvaSoft 8"] = t("app_found" if app.get("installed") else "app_missing")
    if system != "Windows":
        return "unavailable", t("discovery_windows"), ["avaspec_windows"], facts
    if raman.get("busy"):
        return "busy", t("raman_busy"), ["release_spectrometer"], facts
    if raman.get("error"):
        return "unknown", t("no_driver"), ["avaspec_error", "usb_raman"], facts
    devices = raman.get("devices", [])
    if devices:
        facts[t("usb_devices")] = ", ".join(d["serial"] for d in devices)
        if all(d.get("status", "").startswith("in_use") for d in devices):
            return "busy", t("raman_busy"), ["release_spectrometer", "usb_raman"], facts
        if raman.get("acquisition_available"):
            facts[t("acquisition")] = t("available")
            steps = ["select_serial"] if len(devices) > 1 else []
            return "connected", t("detector_ready"), [*steps, "spectrum_setup", "no_laser"], facts
        return "detected", t("usb_only"), ["usb_raman", "release_spectrometer"], facts
    return "offline", t("no_spectrometer"), ["usb_raman", "avaspec_error"], facts


def connection_report(status, reservation, language):
    system = platform.system()
    simulated = status["mode"] == "simulation"

    def t(key, **values):
        return _translate(language, key, **values)

    devices = []
    for key, describe in (("printer", _printer), ("pump", _pump), ("cameras", _cameras), ("raman", _raman)):
        if key not in status:
            continue
        source = status[key]
        if simulated and key == "raman":
            state, summary, steps, facts = "simulated", t("synthetic_only"), ["simulation_only", "spectrum_setup"], {}
        elif simulated and key == "cameras":
            state, summary, steps, facts = "simulated", t("sim_cameras"), ["simulation_only"], {}
        else:
            state, summary, steps, facts = describe(source, system, t)
            if simulated and state == "connected":
                state, steps = "simulated", ["simulation_only"]
            if key == "raman" and source.get("avasoft8", {}).get("installed"):
                steps.append("app_help")
        devices.append({"id": key, "name": t(key), "state": state, "label": t(state),
                        "summary": summary, "facts": facts, "steps": [t(step) for step in steps],
                        "can_sign_in": key == "printer" and not simulated and not source.get("connected")
                        and bool(source.get("windows_login")),
                        "can_capture": key == "cameras" and bool(source.get("raw_capture_available"))})
    if reservation:
        reservation = {**reservation, "message": t(reservation["reason"])}
    return {"mode": status["mode"], "platform": system, "language": language,
            "checked_at": time.time(), "reservation": reservation, "devices": devices}


def readiness(status, report, task, channel, target_xy, outlet, *, standalone=None):
    """Only equipment prerequisites. Route planning and approval still belong to the runner."""
    blockers = []
    devices = {d["id"]: d for d in report["devices"]}

    def block(code, device=None):
        step = devices[device]["steps"][0] if device else _translate(report["language"], code)
        blockers.append({"code": code, "next_step": step})

    if report["reservation"]:
        block(report["reservation"]["reason"])
    if task in {"move", "dispense"}:
        if devices["printer"]["state"] not in {"connected", "simulated"}:
            block("motion_unavailable", "printer")
    pump_task = task in {"move", "dispense", "manual_pump"}
    printer_only = status.get("printer", {}).get("printer_only")
    if standalone is not None:
        if task != "move":
            raise ValueError("Printer-only checks apply to movement only.")
        if standalone.get("available") is not True:
            block("isolation_conflict")
    elif pump_task and (printer_only or status["pump"].get("printer_only")):
        if task != "move":
            block("restore_pumps")
        elif (status["mode"] != "hardware" or printer_only is not True
              or not _isolated_pumps(status["pump"]) or devices["pump"]["state"] != "disabled"):
            block("isolation_conflict")
    elif pump_task:
        pump = status["pump"]
        if devices["pump"]["state"] not in {"connected", "simulated"}:
            block("nano_unavailable", "pump")
        elif channel is not None and channel not in pump["channels"]:
            block("channel_unavailable")
        if task == "manual_pump" and not pump.get("manual_enabled"):
            block("manual_permission")
        if task == "dispense":
            if not pump.get("dispense_enabled"):
                block("dose_permission")
            if outlet.get("error"):
                block("invalid_profile")
            elif outlet["working_z_mm"] is None:
                block("height_setup")
            elif status["printer"].get("travel_limits"):
                try:
                    check_target([*outlet["printer_xy_mm"], outlet["working_z_mm"]], status["printer"]["travel_limits"])
                except ValueError:
                    block("outside_travel")
    if task in {"raw_pair", "measure_targets"}:
        if not status["cameras"].get("raw_capture_available"):
            block("pair_unavailable", "cameras")
        if task == "measure_targets" and status["cameras"].get("target_profile") != "configured":
            block("sim_targets" if status["mode"] == "simulation" else "profile_setup")
    if task == "registered_pair":
        camera = status["cameras"]
        if not camera.get("registered_capture_available", True):
            block("windows_pair")
        elif not camera.get("connected"):
            block("pair_unavailable", "cameras")
        if not status["printer"].get("at_capture_pose"):
            block("capture_pose")
    if task == "spectrum":
        if not status["raman"].get("acquisition_available"):
            block("detector_unavailable", "raman")
        elif len(status["raman"]["devices"]) > 1:
            block("select_serial")
    return {"task": task, "mode": report["mode"], "checked_at": report["checked_at"],
            "equipment_ready": not blockers, "blockers": blockers, "reservation": report["reservation"],
            "channel": channel, "target_xy": target_xy, "outlet": outlet, "route_checked": False,
            "devices": report["devices"],
            **({"without_nano": True, "isolation": standalone,
                "operator_confirmation": _translate(report["language"], "keep_isolated")}
               if standalone is not None else {})}


def explain_blockers(plan, language):
    keys = {
        "motionLocked": "motion_permission", "cycleDosingLocked": "dose_permission",
        "cycleWorkingZ": "height_setup", "cyclePrinterOffline": "check_network",
        "bedMeshPreview": "mesh", "cyclePumpUnavailable": "verify_nano",
        "cycleIsolationRequired": "route_isolation",
        "cycleCameraUnavailable": "verify_registered", "cycleRawPairUnavailable": "verify_cameras",
        "cyclePulseUnsupported": "check_firmware", "spectrumDriverUnavailable": "avaspec_error",
        "spectrumSelectSerial": "select_serial", "spectrumNotFound": "usb_raman",
        "spectrumUnavailable": "release_spectrometer",
    }
    return [{"code": code, "next_step": _translate(language, keys[code]) if code in keys else code}
            for code in plan.get("blockers", [])]
