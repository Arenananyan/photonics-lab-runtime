"""Windows AvaSpec USB enumeration and one software-triggered, detector-only scan.

The SDK owns process-wide state. Serialize discovery and collection through AVS_Done.
No device activation during discovery and no laser, strobe or output control.
"""

import copy
import ctypes
import math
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


class _Measurement(ctypes.Structure):
    # Packed MeasConfigType (avaspec.h). Keep nested structs in wire order.
    _pack_ = 1
    _fields_ = [
        ("first", ctypes.c_uint16), ("last", ctypes.c_uint16),
        ("integration_ms", ctypes.c_float), ("delay", ctypes.c_uint32), ("averages", ctypes.c_uint32),
        ("dark", ctypes.c_ubyte), ("forget", ctypes.c_ubyte),
        ("smooth_pixels", ctypes.c_uint16), ("smooth_model", ctypes.c_ubyte),
        ("saturation", ctypes.c_ubyte), ("trigger_mode", ctypes.c_ubyte),
        ("trigger_source", ctypes.c_ubyte), ("trigger_type", ctypes.c_ubyte),
        ("strobe", ctypes.c_uint16), ("laser_delay", ctypes.c_uint32), ("laser_width", ctypes.c_uint32),
        ("laser_wavelength", ctypes.c_float), ("store", ctypes.c_uint16),
    ]


_MAX_PIXELS = 4096
_INVALID_HANDLE = 1000
_USB_STATUS = {1: "available", 2: "in_use_by_application", 3: "in_use_by_other"}
_lock = threading.Lock()
_cached_status = None
_expires_at = 0.0


def _check(result, operation):
    if result < 0:
        raise RuntimeError(f"AvaSpec {operation} returned error {result}.")
    return result


def _identities(sdk):
    count = _check(sdk.AVS_UpdateUSBDevices(), "USB discovery")
    if not count:
        return []
    identities = (_Identity * count)()
    size = ctypes.sizeof(identities)
    required = ctypes.c_uint32()
    found = _check(sdk.AVS_GetList(size, ctypes.byref(required), identities), "device list")
    if found > count or required.value > size:
        raise RuntimeError("The Avantes USB device list changed during discovery.")
    return identities[:found]


def _usb_devices(sdk):
    _check(sdk.AVS_Init(0), "USB initialization")
    try:
        return [
            {
                "serial": identity.serial.decode("ascii", errors="replace"),
                "name": identity.name.decode("utf-8", errors="replace"),
                "status": _USB_STATUS.get(identity.status, "unknown"),
            }
            for identity in _identities(sdk)
        ]
    finally:
        sdk.AVS_Done()


def _load_sdk():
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
    handle = ctypes.c_int32
    sdk.AVS_Activate.argtypes = [ctypes.POINTER(_Identity)]
    sdk.AVS_Activate.restype = handle
    sdk.AVS_GetNumPixels.argtypes = [handle, ctypes.POINTER(ctypes.c_uint16)]
    sdk.AVS_GetLambda.argtypes = [handle, ctypes.POINTER(ctypes.c_double)]
    sdk.AVS_PrepareMeasure.argtypes = [handle, ctypes.POINTER(_Measurement)]
    sdk.AVS_Measure.argtypes = [handle, ctypes.c_void_p, ctypes.c_int16]
    sdk.AVS_PollScan.argtypes = [handle]
    sdk.AVS_GetScopeData.argtypes = [handle, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_double)]
    sdk.AVS_GetSaturatedPixels.argtypes = [handle, ctypes.POINTER(ctypes.c_ubyte)]
    sdk.AVS_StopMeasure.argtypes = [handle]
    sdk.AVS_Deactivate.argtypes = [handle]
    sdk.AVS_Deactivate.restype = ctypes.c_bool
    return sdk


def _discover():
    return _usb_devices(_load_sdk())


def spectrometer_status(*, refresh=False):
    """Report recent device presence without activating, configuring or measuring."""
    global _cached_status, _expires_at
    # A long acquisition must not make the connection panel or discovery hang.
    if not _lock.acquire(timeout=1):
        return {"busy": True, "connected": None, "acquisition_available": False, "devices": []}
    try:
        if refresh or _cached_status is None or time.monotonic() >= _expires_at:
            status = {"connected": False, "acquisition_available": False, "devices": []}
            try:
                devices = _discover()
                status.update(connected=bool(devices), devices=devices,
                              acquisition_available=any(d["status"] == "available" for d in devices))
            except (AttributeError, OSError, RuntimeError) as error:
                status["error"] = str(error)
            _cached_status = status
            _expires_at = time.monotonic() + 5.0
        return copy.deepcopy(_cached_status)
    finally:
        _lock.release()


def _scan(sdk, handle, settings, check_permit):
    count = ctypes.c_uint16()
    _check(sdk.AVS_GetNumPixels(handle, ctypes.byref(count)), "pixel count")
    n = count.value
    if not 2 <= n <= _MAX_PIXELS:
        raise RuntimeError(f"Unexpected detector size ({n} pixels).")
    waves = (ctypes.c_double * _MAX_PIXELS)()
    _check(sdk.AVS_GetLambda(handle, waves), "wavelengths")
    if any(not math.isfinite(w) or w <= 0 or (i and w <= waves[i - 1]) for i, w in enumerate(waves[:n])):
        raise RuntimeError("Invalid AvaSpec wavelength calibration.")
    # Unspecified fields are zero, including every external control and trigger field.
    config = _Measurement(last=n - 1, integration_ms=settings.integration_ms,
                          averages=settings.averages, saturation=1)
    _check(sdk.AVS_PrepareMeasure(handle, ctypes.byref(config)), "prepare measurement")
    check_permit()
    started = time.time()
    deadline = time.monotonic() + 5 + 1.5 * config.integration_ms * config.averages / 1000
    _check(sdk.AVS_Measure(handle, None, 1), "start measurement")
    try:
        while True:
            check_permit()
            if time.monotonic() >= deadline:
                raise TimeoutError("AvaSpec scan timed out.")
            if _check(sdk.AVS_PollScan(handle), "poll scan") == 1:
                break
            time.sleep(0.02)
        stamp = ctypes.c_uint32()
        values = (ctypes.c_double * _MAX_PIXELS)()
        saturated = (ctypes.c_ubyte * _MAX_PIXELS)()
        _check(sdk.AVS_GetScopeData(handle, ctypes.byref(stamp), values), "read scan")
        _check(sdk.AVS_GetSaturatedPixels(handle, saturated), "read saturation flags")
        if not all(map(math.isfinite, values[:n])):
            raise RuntimeError("Non-finite AvaSpec detector counts.")
        return dict(started_at=started, captured_at=time.time(), device_timestamp=stamp.value,
                    wavelength_nm=waves[:n], counts=values[:n], saturated=saturated[:n])
    except BaseException:
        sdk.AVS_StopMeasure(handle)
        raise


def collect_spectrum(settings, check_permit):
    '''Activate only the approved USB serial, for exactly one bounded measurement.'''
    global _cached_status
    if not settings.serial:
        raise ValueError("Select an AvaSpec serial before acquisition.")
    with _lock:
        _cached_status = None
        check_permit()
        sdk = _load_sdk()
        _check(sdk.AVS_Init(0), "USB initialization")
        try:
            matches = [i for i in _identities(sdk) if i.serial == settings.serial.encode("ascii")]
            if len(matches) != 1 or matches[0].status != 1:
                raise RuntimeError("The approved AvaSpec serial is absent, duplicated or in use.")
            check_permit()
            handle = _check(sdk.AVS_Activate(ctypes.byref(matches[0])), "activation")
            if handle == _INVALID_HANDLE:
                raise RuntimeError("AvaSpec activation failed.")
            try:
                return _scan(sdk, handle, settings, check_permit)
            finally:
                if not sdk.AVS_Deactivate(handle) and sys.exc_info()[0] is None:
                    raise RuntimeError("Could not confirm that AvaSpec released the detector.")
        finally:
            sdk.AVS_Done()
