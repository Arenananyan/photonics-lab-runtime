"""Passive USB inspection and a bounded 785 nm simulator. No serial port is opened."""

import os
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from serial.tools import list_ports


SIM_CONTROLLER = "SIM-LCU-785"
UNAVAILABLE = (
    "Physical laser control is unavailable. The IPS controller can retain its last output after communication loss. "
    "Beam-off and interlock feedback are unavailable and independent shutoff is unverified. "
    "Use lcu_status to inspect the missing checks. Software stop cannot switch off this laser."
)

PortName = Annotated[str, Field(strict=True, min_length=1, max_length=256, pattern=r"^[^\u0000-\u001f\u007f-\u009f]+$")]
LabelText = Annotated[str, Field(strict=True, min_length=1, max_length=100, pattern=r"^[\p{L}\p{N}][\p{L}\p{N} ._+/-]*$")]


class ControllerLabel(BaseModel):
    """Local inventory record, never a driver selection or authorization."""
    model_config = ConfigDict(extra="forbid", strict=True)
    adapter_id: str = Field(max_length=512, pattern=r"^[0-9A-F]{4}:[0-9A-F]{4}:[^\p{C}]+$")
    manufacturer: LabelText
    model: LabelText
    product: LabelText
    serial: LabelText


def _read_label(root):
    if root is None:
        return None
    path = Path(root) / "laser-label.json"
    if path.is_symlink():
        raise ValueError("Unexpected label path.")
    try:
        with path.open("rb") as fp:
            data = fp.read(4097)
    except FileNotFoundError:
        return None
    if len(data) > 4096:
        raise ValueError("The label record is too large.")
    return ControllerLabel.model_validate_json(data)


def usb_ports():
    """USB descriptors only. Preserve the OS adapter identifier, including any interface suffix."""
    pump = os.getenv("LAB_PUMP_PORT", "")
    rows = []
    for p in list_ports.comports():
        if p.vid is None or p.pid is None:
            continue
        vid_pid = f"{p.vid:04X}:{p.pid:04X}"
        rows.append({"port": p.device, "vid_pid": vid_pid,
                     "adapter_serial": p.serial_number or None, "description": p.description,
                     "adapter_id": f"{vid_pid}:{p.serial_number}" if p.serial_number else None,
                     "assigned_to_pump": os.path.normcase(p.device) == os.path.normcase(pump)})
    return sorted(rows, key=lambda port: port["port"])


def _identity(row):
    return row["vid_pid"], row["adapter_serial"]


def _fingerprints(ports):
    return {row["port"]: _identity(row) for row in ports}


class Laser:
    """Owned by the private device server. A cable observation never enables emission."""

    def __init__(self, mode, data_dir=None):
        self.mode = mode
        self._data_dir = data_dir
        self._lock = threading.Lock()
        self._check = None
        self._active = None

    def read_controller_id(self, port=None):
        """Resolve an OS port to USB identity and optional label. Never open the serial device."""
        report = {"mode": self.mode, "requested_port": port, "usb_adapter": None, "controller_label": None,
                  "controller_id": None, "firmware_id": None, "controller_verified": False,
                  "serial_port_opened": False, "hardware_control_available": False,
                  "emission": "unknown", "interlock": "unknown"}
        if self.mode != "hardware":
            return {**report, "status": "simulation", "simulation_controller": SIM_CONTROLLER,
                    "message": "Simulation only. No USB inventory or physical controller was accessed."}
        try:
            label = _read_label(self._data_dir)
        except (OSError, ValueError):
            return {**report, "status": "label_invalid", "message": "Cannot validate the local label record."}
        if port is None and label is None:
            return {**report, "status": "port_required", "message": "Specify the USB serial port to look up."}
        try:
            ports = usb_ports()
        except (OSError, RuntimeError, ValueError):
            return {**report, "status": "inventory_unavailable", "message": "Cannot read the OS USB inventory."}

        # Use the port as a filter only. A COM number can be reassigned to an unrelated instrument.
        if port is not None:
            matches = [row for row in ports if os.path.normcase(row["port"]) == os.path.normcase(port)]
        else:
            matches = [row for row in ports if row["adapter_id"] == label.adapter_id]
        if not matches:
            return {**report, "status": "not_found", "message": "No matching USB serial device is present."}
        if (len(matches) != 1 or
                sum(os.path.normcase(p["port"]) == os.path.normcase(matches[0]["port"]) for p in ports) != 1):
            return {**report, "status": "ambiguous", "message": "Multiple matching USB devices. No label returned."}
        adapter = matches[0]
        if adapter["assigned_to_pump"]:
            return {**report, "status": "pump_port", "message": "This port is assigned to the pump controller."}
        report["usb_adapter"] = adapter
        if not adapter["adapter_id"] or sum(p["adapter_id"] == adapter["adapter_id"] for p in ports) != 1:
            return {**report, "status": "ambiguous", "message": "USB serial is missing or duplicated. No label returned."}
        if not label:
            return {**report, "status": "adapter_only", "message": "USB adapter only. No controller label on file."}
        if label.adapter_id != adapter["adapter_id"]:
            return {**report, "status": "adapter_mismatch", "message": "Different adapter on this port. No label returned."}
        return {**report, "status": "label_matched",
                "controller_label": {**label.model_dump(exclude={"adapter_id"}), "source": "local_nameplate_record"},
                "message": "The current USB adapter matches the saved nameplate record. "
                           "No firmware query was sent. Controller identity and emission remain unverified."}

    def status(self, adapter_id=None):
        result = {"mode": self.mode, "hardware_control_available": False,
                  "verified_controller": None, "emission": "unknown", "interlock": "unknown",
                  "usb_serial_ports": [], "matched_port": None, "blockers": []}
        if self.mode == "simulation":
            with self._lock:
                return {**result, "synthetic": True, "simulation_controller": SIM_CONTROLLER,
                        "emission": "simulated_on" if self._active else "simulated_off",
                        "active_exposure": self._active.copy() if self._active else None}
        result["blockers"] = [UNAVAILABLE]
        try:
            result["usb_serial_ports"] = usb_ports()
            if adapter_id:
                matches = [p for p in result["usb_serial_ports"] if p["adapter_id"] == adapter_id]
                if len(matches) == 1 and not matches[0]["assigned_to_pump"]:
                    result["matched_port"] = matches[0]["port"]
        except (OSError, RuntimeError, ValueError):
            result["blockers"].append("USB inventory unavailable.")
        return result

    def identify(self, port=None, check_id=None):
        """Match a single disappear/reappear event. No persistent assignment or controller claim."""
        if self.mode != "hardware" or (port is None) == (check_id is None):
            raise ValueError("In hardware mode supply either a starting port or an existing check ID.")
        with self._lock:
            rows = usb_ports()  # An enumeration error is never evidence of a disconnection.
            seen = _fingerprints(rows)
            if len(seen) != len(rows):
                raise ValueError("Duplicate port descriptions. Cannot distinguish USB devices.")
            now = time.monotonic()
            if port is not None:
                candidate = next((row for row in rows if row["port"] == port), None)
                if not candidate or candidate["assigned_to_pump"] or not candidate["adapter_serial"]:
                    raise ValueError("Choose a present, unassigned USB adapter with a serial number.")
                if list(seen.values()).count(seen[port]) != 1:
                    raise ValueError("Adapter identifier is not unique.")
                self._check = {"id": secrets.token_hex(16), "port": port, "initial": seen,
                               "expires": now + 300, "removed": False}
            check = self._check
            if not check or check["expires"] <= now or (check_id is not None and check["id"] != check_id):
                raise ValueError("Unknown or expired cable check. Start a new check.")
            before, original = check["initial"], check["port"]
            others = {key: value for key, value in before.items() if key != original}
            report = {"mode": self.mode, "check_id": check["id"], "original_port": original,
                      "controller_verified": False, "hardware_control_available": False}
            if not check["removed"] and before == seen:
                return {**report, "status": "awaiting_disconnect",
                        "message": "Only after local shutdown, disconnect only the controller USB data cable and recheck."}
            if seen == others:
                check["removed"] = True
                return {**report, "status": "awaiting_reconnect",
                        "message": "With emission disabled, reconnect that cable and recheck."}
            self._check = None
            matches = [p for p in rows if _identity(p) == before[original] and not p["assigned_to_pump"]]
            if check["removed"] and len(matches) == 1 and len(seen) == len(before) and others.items() <= seen.items():
                return {**report, "status": "cable_matched", "adapter": matches[0],
                        "message": "The same adapter returned. This identifies the cable only."}
            return {**report, "status": "inconclusive",
                    "message": "Other devices changed or the adapter did not match. Start a new check."}

    @staticmethod
    def require_supported(mode, settings):
        exposure = settings.get("laser")
        if exposure is not None:
            if mode != "simulation":
                raise ValueError(UNAVAILABLE)
            if exposure["controller_id"] != SIM_CONTROLLER:
                raise ValueError("Use the simulation controller returned by laser_status.")

    def require_off(self, settings):
        """The next focus move requires a positive off state, including after the last acquisition."""
        if not settings.get("laser"):
            raise ValueError("An automated sweep requires a reviewed laser exposure.")
        self.require_supported(self.mode, settings)
        with self._lock:
            if self._active is not None:
                raise ValueError("Laser is active. Focus motion is blocked.")

    @contextmanager
    def exposure(self, settings, check_permit):
        """Synthetic exposure exists only inside one detector acquisition under the device lock."""
        self.require_supported(self.mode, settings)
        request = settings["laser"]
        evidence = {**request, "synthetic": True, "duration_ms": settings["integration_ms"] * settings["averages"]}
        check_permit()
        with self._lock:
            if self._active is not None:
                raise ValueError("Laser exposure already in progress.")
            self._active = dict(evidence)
        try:
            check_permit()
            yield evidence
            check_permit()
        finally:
            with self._lock:
                self._active = None
            evidence["final_state"] = "simulated_off"
