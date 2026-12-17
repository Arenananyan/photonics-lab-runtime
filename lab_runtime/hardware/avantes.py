"""Read the USB device list from the optional Windows AvaSpec library."""

import copy
import ctypes
import os
import sys
import threading
import time
from pathlib import Path


class _Identity(ctypes.Structure):
    # AvaSpec's packed AvsIdentityType from avaspec.h.
    _pack_ = 1
    _fields_ = [
        ("serial", ctypes.c_char * 10),
        ("name", ctypes.c_char * 64),
        ("status", ctypes.c_ubyte),
    ]


_USB_STATUS = {1: "available", 2: "in_use_by_application", 3: "in_use_by_other"}
_lock = threading.Lock()
_cached_status = None
_expires_at = 0.0


def _check(result, operation):
    if result < 0:
        raise RuntimeError(f"AvaSpec {operation} returned error {result}.")
    return result


def _usb_devices(sdk):
    # Only initialize and enumerate. Activation would claim a device from AvaSoft.
    _check(sdk.AVS_Init(0), "USB initialization")
    try:
        count = _check(sdk.AVS_UpdateUSBDevices(), "USB discovery")
        if not count:
            return []
        identities = (_Identity * count)()
        size = ctypes.sizeof(identities)
        required = ctypes.c_uint32()
        found = _check(sdk.AVS_GetList(size, ctypes.byref(required), identities), "device list")
        if found > count or required.value > size:
            raise RuntimeError("The Avantes USB device list changed during discovery.")
        return [
            {
                "serial": identity.serial.decode("ascii", errors="replace"),
                "name": identity.name.decode("utf-8", errors="replace"),
                "status": _USB_STATUS.get(identity.status, "unknown"),
            }
            for identity in identities[:found]
        ]
    finally:
        sdk.AVS_Done()


def _discover():
    if sys.platform != "win32":
        raise RuntimeError("Avantes USB discovery is available on Windows with AvaSpec.")
    default = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "AvaSoftX" / "avaspecx64.dll"
    path = Path(os.environ.get("LAB_AVASPEC_DLL", default))
    if not path.is_absolute() or not path.is_file():
        raise FileNotFoundError("Set LAB_AVASPEC_DLL to the installed AvaSpec DLL's absolute path.")
    sdk = ctypes.WinDLL(str(path))
    sdk.AVS_Init.argtypes = [ctypes.c_short]
    sdk.AVS_UpdateUSBDevices.argtypes = []
    sdk.AVS_GetList.argtypes = [
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(_Identity)
    ]
    sdk.AVS_Done.argtypes = []
    return _usb_devices(sdk)


def spectrometer_status():
    """Report recent device presence without activating, configuring or measuring."""
    global _cached_status, _expires_at
    with _lock:
        if _cached_status is None or time.monotonic() >= _expires_at:
            status = {"connected": False, "acquisition_available": False, "devices": []}
            try:
                devices = _discover()
                status.update(connected=bool(devices), devices=devices)
            except (AttributeError, OSError, RuntimeError) as error:
                status["error"] = str(error)
            _cached_status = status
            _expires_at = time.monotonic() + 5.0
        return copy.deepcopy(_cached_status)
