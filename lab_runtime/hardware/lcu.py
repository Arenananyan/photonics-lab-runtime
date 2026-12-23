"""IPS LCU inventory and explicit, operator-supervised GUI handoff. No serial I/O."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from threading import Lock

# Fingerprints of the supplied IPS LCU-Software 1.0.0 media, not a publisher signature.
_MEDIA = {
    "Installation Software/Volume/setup.exe": "e2fab419ec7e2b944113334811b9b323b670379c779eab2a26b8b700e6899e98",
    "Installation Software/Volume/bin/dp/install.msi": "241726828ef2e82d9dc931c0ea0065d1e4c805a31c999fd97d74bea4dd1769b4",
    "Installation Software/Volume/bin/dp/data.cab": "0cc919ae73b6f9b1dbb13291449f50818dc08eaf84808371c48ac28820cb9bde",
    "UserManual/LCU Operations Manual.pdf": "81e2bc3effbc2ba4c33fdbd7d8a127983eed97bcbaee95aaf30195be83db94ae",
}
# Separately supplied IPS Probe LCU reference sources. Neither file is executed
# or installed. These fingerprints cannot identify firmware on a USB device.
_SOURCES = {
    "Arduino_Source/Arduino_Source.ino": "a7afe939ae4903774a6f364c49d5f02caa21bf9eea2365f4635c41a498337e88",
    "LabView-Source-Code/LaserControllerMarkIV.vi": "013092302e2b059d7704ab6e480417a46169404a00e9217849c7a1ccbee53ba5",
}
_APP = {
    "Application.exe": "5d21d29985fa18ab18a380feaed98e2624473cbcb2531967b0793dc6ec04955e",
    "Application.ini": "9284869288fa4628f22c8d93fe4b937c7d8591cb2514e7bffd7c4ea80dfa1ee9",
    "Application.aliases": "5f3916508ef6f0d74b71f2bed297c3f1ee27db78942e9533ba5e6fa7daee5584",
}
_lock = Lock()
_process = None


def _matches(directory, expected):
    if not directory.is_absolute() or directory.drive.startswith("\\\\") or ".." in directory.parts:
        return False
    for name, digest in expected.items():
        path = directory / name
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 4_000_000:
            return False
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                return False
    return True


def _inspect(directory, expected):
    try:
        if _matches(directory, expected):
            return "matched"
    except FileNotFoundError:
        return "incomplete" if directory.is_dir() else "absent"
    except (OSError, ValueError, RuntimeError):
        return "unreadable"
    return "different"


def _install_directory():
    # Default IPS MSI location or the directory described by the manual.
    folders = [Path(os.environ[k]) for k in ("ProgramFiles(x86)", "ProgramFiles") if os.getenv(k)]
    for folder in folders:
        for name in ("LaserControllerMarkIV", "LCU-Software"):
            path = folder / name
            if path.is_dir():
                return path
    return None


def feedback_limits():
    """Limits of the reviewed IPS firmware even when communication is healthy."""
    return {
        "command_acknowledgement_available": False, "power_readback": False,
        "emission_readback": False, "interlock_readback": False, "beam_off_verified": False,
        "usb_loss_behavior": "last_setting_may_persist",
        "independent_shutdown_verified": False, "hardware_control_available": False,
    }


def control_limits():
    """The legacy IPS GUI cannot attest to beam state. Software inventory never enables it."""
    return {
        **feedback_limits(),
        "hardware_blockers": [
            "The IPS reference firmware sends a heartbeat without command acknowledgement or power readback.",
            "The controller cannot verify beam-off or interlock state. An online indicator only shows communication.",
            "The last output can persist if communication stops while powered. No independent cutoff has been verified.",
        ],
        "virtual_capture": "App output only. A zero byte or the end of a capture cannot verify shutdown.",
        "simulation_tools": ["simulate_lcu_signals", "simulate_lcu_capture", "rehearse_lcu_controls", "preview_lcu_sequence",
                             "approve_revision", "stop_lcu_sequence"],
    }


def _visa_files():
    """Check expected paths for the 32-bit GUI, without loading a DLL or enumerating VISA resources."""
    if sys.platform != "win32":
        return {"status": "unsupported_platform"}
    windows = os.getenv("SystemRoot")
    programs = os.getenv("ProgramFiles(x86)") or os.getenv("ProgramFiles")
    if not windows or not programs:
        return {"status": "unknown"}
    root, pf = Path(windows), Path(programs)
    if any(not p.is_absolute() or p.drive.startswith("\\\\") for p in (root, pf)):
        return {"status": "unknown"}
    try:
        system = "SysWOW64" if (root / "SysWOW64").is_dir() else "System32"
        runtime = (root / system / "visa32.dll").is_file()
        serial = (pf / "IVI Foundation" / "VISA" / "WinNT" / "Bin" / "NiViAsrl.dll").is_file()
    except OSError:
        return {"status": "unknown"}
    return {"status": "files_present" if runtime and serial else "files_missing",
            "runtime_32bit": runtime, "serial_32bit": serial, "connection_tested": False}


def inventory():
    """Offline package check. No device discovery, executable, registry write or installer."""
    folder = Path(os.getenv("LAB_LCU_MEDIA") or Path.home() / "Desktop" / "LCU_flash")
    media = _inspect(folder, _MEDIA)
    sources = _inspect(folder, _SOURCES)
    installed = "unsupported_platform"
    if sys.platform == "win32":
        app = _install_directory()
        installed = _inspect(app, _APP) if app else "absent"
    return {
        "software": "IPS LCU-Software 1.0.0", "media": media, "installed_application": installed,
        "media_verification": "File fingerprints only. The supplied setup.exe and MSI were unsigned.",
        "launch_configured": installed == "matched" and os.getenv("LAB_LCU_ALLOW_GUI") == "1",
        "reference_sources": sources, "firmware_verified": False,
        "protocol_documented_in_package": False, "controller_compatibility": "unverified",
        "ni_visa": _visa_files(), "visa_discovery": "lcu_visa_status", **control_limits(),
        "reference": "IPS LCU Operations Manual (2014), pp. 3-5, 7-8 and IPS Probe LCU reference source",
        "controls": "The Windows GUI shows a connection indicator, a PWM slider and a toggle. "
                    "Online does not establish emission or interlock state. Slider units are not volts or mW.",
    }


def report(runner, port=None):
    result = {"mode": runner.mode, **inventory(), "serial_port_opened": False,
              "can_launch": False, "emission": "unknown", "interlock": "unknown"}
    if runner.mode == "simulation":
        result.update(usb_status="not_checked", next="Use preview_lcu_sequence for simulated scans. No physical devices checked.")
        return result
    record = runner.devices.call("read_laser_controller_id", {"port": port})
    result.update(usb_status=record["status"], port=(record.get("usb_adapter") or {}).get("port"),
                  controller_verified=False, can_launch=result["launch_configured"])
    if result["installed_application"] != "matched":
        result["next"] = "Verify package provenance and probe compatibility locally before installing. " \
                         "MCP never runs setup or replaces drivers."
    elif record["status"] != "label_matched":
        result["next"] = "Verify the local USB assignment and nameplate. Never guess the COM port."
    else:
        result["next"] = "The saved nameplate matches the USB adapter only. Check raman_status separately. " \
                         "A trained operator must verify emission locally. Automatic hardware exposures are blocked."
    return result


def gui_running():
    """The legacy LabVIEW application has a generic executable name. Fail closed on a match."""
    tasklist = Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"
    result = subprocess.run([str(tasklist), "/FI", "IMAGENAME eq Application.exe", "/FO", "CSV", "/NH"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    return b'"application.exe"' in result.stdout.lower()


def open_gui(mode):
    """No command line, automation or COM connection. The caller must obtain fresh operator consent."""
    global _process
    with _lock:
        if mode != "hardware" or sys.platform != "win32" or os.getenv("LAB_LCU_ALLOW_GUI") != "1":
            raise ValueError("Local Windows operator opt-in is required. Check lcu_status.")
        if _process is not None and _process.poll() is None:
            return {"status": "already_opened", "hardware_control_available": False}
        path = _install_directory()
        if path is None or _inspect(path, _APP) != "matched":
            raise ValueError("The local IPS application or its companion files do not match this release.")
        # Do not start a second copy of the vendor program, even if the first was opened manually.
        if gui_running():
            raise ValueError("An Application.exe process is already running. Check locally before opening LCU.")
        if _inspect(path, _APP) != "matched":
            raise ValueError("Application changed. Recheck the local installation.")
        _process = subprocess.Popen([str(path / "Application.exe")], cwd=path, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"status": "launch_requested", "hardware_control_available": False, "emission": "unknown",
                "message": "Windows GUI requested. No connection or laser action requested. Verify locally."}
