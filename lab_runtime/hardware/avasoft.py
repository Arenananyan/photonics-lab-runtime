"""Detect the optional Windows AvaSoft 8 desktop application separately from USB."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from threading import Lock

_lock = Lock()
_process = None


def application_path():
    configured = os.getenv("LAB_AVASOFT8_EXE")
    if configured:
        path = Path(configured)
        if not path.is_absolute() or path.name.casefold() != "avasoft8.exe":
            raise ValueError("LAB_AVASOFT8_EXE must be an absolute path to avasoft8.exe.")
        return path
    desktop = Path.home() / "Desktop" / "AvaSoft8"
    programs = Path(os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    candidates = (desktop / "AvaSoft8", desktop, programs / "AvaSoft8", programs / "Avantes" / "AvaSoft8")
    return next((directory / "avasoft8.exe" for directory in candidates if (directory / "avasoft8.exe").is_file()), None)


def _running():
    if _process is not None and _process.poll() is None:
        return True
    command = Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"
    listing = subprocess.run([str(command), "/FI", "IMAGENAME eq avasoft8.exe", "/FO", "CSV", "/NH"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=4,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    return b'"avasoft8.exe"' in listing.stdout.lower()


def _verified(path):
    expected = os.getenv("LAB_AVASOFT8_SHA256", "").lower()
    if not expected or path.resolve() != path or not path.is_file():
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == expected


def application_status(mode, *, detailed=False):
    if mode != "hardware" or sys.platform != "win32":
        return {"installed": False, "supported": False, "running": False}
    result = {"installed": False, "supported": True}
    try:
        path = application_path()
        if path is None or not path.is_file():
            return result
        result.update(installed=True, executable=str(path), local_driver=(path.parent / "avaspec.dll").is_file())
        if detailed:
            result.update(launch_configured=_verified(path), running=_running())
    except (KeyError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)
    return result


def open_application(mode):
    """Launch only the locally configured, fingerprinted app with no user-supplied arguments."""
    global _process
    with _lock:
        status = application_status(mode, detailed=True)
        if not status["installed"] or status.get("error"):
            raise ValueError("Check avasoft8_status on the Windows hardware service.")
        if status["running"]:
            return {"status": "already_running"}
        if not status["launch_configured"]:
            raise ValueError("Verify the local AvaSoft 8 installation and its LAB_AVASOFT8_SHA256 before launch.")
        path = Path(status["executable"])
        _process = subprocess.Popen([str(path)], cwd=path.parent, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"status": "launch_requested", "message": "AvaSoft 8 may reserve the detector. "
                "Finish measurements there and release it before a direct scan in chat."}
