"""Inventory Windows cameras and read the assigned external lab pair."""

import json
import math
import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree


def list_cameras():
    pnputil = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "pnputil.exe"
    cameras = []
    for device_class in ("Camera", "Image"):
        result = subprocess.run(
            [str(pnputil), "/enum-devices", "/connected", "/class", device_class,
             "/properties", "/format", "xml"],
            capture_output=True, timeout=5, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # PnPUtil can emit the ANSI code page under a hidden service even
        # when its XML declaration says UTF-8.
        try:
            document = result.stdout.decode("utf-8-sig")
        except UnicodeDecodeError:
            document = result.stdout.decode("mbcs")
        try:
            devices = ElementTree.fromstring(document)
        except ElementTree.ParseError as error:
            raise ValueError("Windows PnPUtil could not provide the camera inventory as XML.") from error
        for device in devices.findall("Device"):
            identity = device.attrib["InstanceId"]
            properties = {
                prop.get("Key"): prop.findtext("Value", "")
                for prop in device.findall("Properties/Property")
            }
            # Older UVC cameras can use the Image class, which also includes scanners.
            if device_class == "Image" and properties.get("DEVPKEY_Device_Service", "").lower() != "usbvideo":
                continue
            name = device.findtext("DeviceDescription") or identity
            kind = "unknown"
            removal_policy = int(properties.get("DEVPKEY_Device_RemovalPolicy") or "0", 0)
            if any(part in name.casefold() for part in ("integrated", "built-in", "built in")):
                kind = "integrated"
            elif identity.upper().startswith("USB\\") and removal_policy in (2, 3):
                kind = "external"
            cameras.append({"id": identity, "name": name, "kind": kind, "status": device.findtext("Status", "")})
    return cameras


def supported_external_camera(camera):
    return (camera["kind"] == "external" and camera["name"] == "A4tech FHD 1080P PC Camera"
            and camera["id"].upper().startswith("USB\\VID_09DA&PID_2695&MI_00\\"))


def assigned_pair_present(cameras, ids):
    if len(ids) != 2 or ids[0].casefold() == ids[1].casefold():
        return False
    available = {camera["id"].casefold() for camera in cameras if supported_external_camera(camera)}
    return all(identity.casefold() in available for identity in ids)


def _camera_argv(ids, arguments):
    if not assigned_pair_present(list_cameras(), ids):
        raise ValueError("Select the two connected external A4tech PnP IDs in LAB_CAMERA_1 and LAB_CAMERA_2.")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    helper = Path(__file__).with_name("windows_capture_pair.ps1")
    return [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(helper), "-FirstId", ids[0], "-SecondId", ids[1], *arguments]


def open_live_pair(ids):
    """Read only the configured external pair. stdout is binary video, never a journal artifact."""
    return subprocess.Popen(_camera_argv(ids, ["-Operation", "Live"]),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _camera_command(ids, arguments):
    result = subprocess.run(
        _camera_argv(ids, arguments),
        capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[:1000] or "The external pair could not be read.")
    return json.loads(result.stdout)


def _exposure_arguments(ids, targets):
    if not isinstance(targets, dict) or len(ids) != 2 or set(targets) != set(ids) or not all(
        type(v) in (float, int) and math.isfinite(v) for v in targets.values()
    ):
        raise ValueError("Supply a finite exposure for each assigned camera ID.")
    return ["-FirstExposure", str(targets[ids[0]]), "-SecondExposure", str(targets[ids[1]])]


def capture_external_pair(ids, directory, exposure_targets=None):
    arguments = ["-Directory", str(directory.resolve())]
    if exposure_targets is not None:
        arguments.extend(["-Operation", "Replay", *_exposure_arguments(ids, exposure_targets)])
    return _camera_command(ids, arguments)


def external_exposure_status(ids):
    return _camera_command(ids, ["-Operation", "Status"])


def adjust_external_exposure(ids, stops=1, directory=None, baseline_targets=None):
    if type(stops) is not int or not 1 <= stops <= 4:
        raise ValueError("Choose one to four stops of exposure reduction.")
    arguments = ["-Operation", "Lower", "-Stops", str(stops)]
    if directory is not None:
        arguments.extend(["-Directory", str(directory.resolve())])
    if baseline_targets is not None:
        arguments.extend(["-UseBaseline", *_exposure_arguments(ids, baseline_targets)])
    return _camera_command(ids, arguments)
