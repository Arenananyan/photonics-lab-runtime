"""One-use commissioning checks for the lab's USB adapter. Caller holds Devices.lock."""

import os
import secrets
import subprocess
import time
from dataclasses import dataclass

from . import lcu, ni_visa
from .ni_visa import PORT, VisaError


@dataclass(frozen=True)
class _Permit:
    token: str
    expires: float
    follow_adapter: bool
    identity: tuple
    resource: str


def _binding(laser, result, follow_adapter):
    record = laser.read_controller_id(None if follow_adapter else PORT)
    result["usb_status"] = record["status"]
    adapter = record.get("usb_adapter") or {}
    label = record.get("controller_label") or {}
    port = (adapter.get("port") or "").upper()
    if (record["status"] != "label_matched" or not adapter.get("adapter_id")
            or adapter.get("assigned_to_pump") is not False):
        return None
    if (not ni_visa.valid_port(port) or (not follow_adapter and port != PORT)
            or not (adapter.get("vid_pid") or "").startswith("0403:")):
        result["usb_status"] = "unsupported_adapter"
        return None
    pump = os.getenv("LAB_PUMP_PORT", "").strip().upper().removeprefix("\\\\.\\").removeprefix("\\\\?\\")
    if pump.rstrip(":") == port:
        result["usb_status"] = "pump_port"
        return None
    if (label.get("model") != "1406A100" or label.get("product") != "A0785MP-350-125-T-09-A"
            or not label.get("serial")):
        result["usb_status"] = "wrong_model"
        return None
    return port, adapter["adapter_id"], label


class LcuVisa:
    def __init__(self, laser):
        self.laser = laser
        self.pending = None

    def check(self, action, ticket=None, follow_adapter=False):
        result = {"mode": self.laser.mode, "port": None if follow_adapter else PORT,
                  "visa_resource": None, "visa_version": None, "receive_only": True,
                  "usb_status": "not_checked", "controller_verified": False, "firmware_verified": False,
                  **lcu.feedback_limits(), "rx_evidence": "none",
                  "emission": "unknown", "interlock": "unknown", "serial_port_opened": False,
                  "bytes_sent": 0, "bytes_received": 0}
        if self.laser.mode != "hardware":
            return {**result, "status": "simulation", "message": "No NI-VISA or USB access in simulation."}
        if action not in ("status", "prepare", "receive", "cancel"):
            raise ValueError("Unknown LCU diagnostic.")
        pending = self.pending
        if action in ("receive", "cancel"):
            if not pending or ticket != pending.token or pending.follow_adapter != follow_adapter:
                return {**result, "status": "approval_missing", "message": "Request a fresh LCU connection check."}
            self.pending = None  # Consume before any I/O, including on errors.
            if action == "cancel":
                return {**result, "status": "cancelled"}
            if time.monotonic() >= pending.expires:
                return {**result, "status": "approval_expired", "message": "Request a fresh LCU connection check."}
        elif action == "prepare":
            self.pending = None

        try:
            with ni_visa.manager() as visa:
                result["visa_version"] = visa.version()
                identity = _binding(self.laser, result, follow_adapter)
                if action == "receive" and identity != pending.identity:
                    raise VisaError("review_changed", "The approved USB device, port or label changed. Request a new check.")
                if follow_adapter and not identity:
                    if result["usb_status"] == "not_found":
                        return {**result, "status": "disconnected", "message": "Saved LCU USB adapter is absent."}
                    return {**result, "status": "usb_not_matched",
                            "message": "A unique saved IPS adapter and controller label are required. Check lcu_status."}
                if identity:
                    result["port"] = identity[0]
                port = result["port"]
                resource = visa.resolve(port)
                result["visa_resource"] = resource
                if not identity:
                    return {**result, "status": "usb_not_matched",
                            "message": "COM10 must uniquely match the saved IPS adapter and model, separate from pumps. "
                                       "Use read_laser_controller_id to check its assignment."}
                if action == "status":
                    return {**result, "status": "adapter_matched",
                            "message": "Local VISA alias matches the saved USB adapter port. Verify the actual "
                                       "port binding in NI MAX. No serial connection tested."}
                if lcu.gui_running():
                    raise VisaError("gui_busy", f"An Application.exe session is open. Keep {port} exclusive to one app.")
                if action == "prepare":
                    prompt = secrets.token_hex(16)
                else:
                    if (pending.resource != resource or _binding(self.laser, result, follow_adapter) != identity
                            or time.monotonic() >= pending.expires):
                        raise VisaError("review_changed", "The approved mapping or time window changed. Request a fresh check.")
                    received = visa.receive(resource, result)
                    if _binding(self.laser, result, follow_adapter) != identity or visa.resolve(port) != resource:
                        raise VisaError("connection_changed", "Connection changed. Discarded unverified bytes.")
            if action == "prepare":
                self.pending = _Permit(prompt, time.monotonic() + 90, follow_adapter, identity, resource)
                return {**result, "status": "awaiting_confirmation", "ticket": prompt}
            if received:
                # The reference sketch prints a constant while idle. A single sample
                # cannot identify a device, confirm timing or acknowledge a command.
                heartbeat = (result.get("session_baud") == 9600 and len(received) >= 2
                             and received == b"1" * len(received))
                return {**result, "status": "bytes_received", "bytes_received": len(received),
                        "unverified_rx_hex": received.hex(),
                        "rx_evidence": "consistent_with_legacy_heartbeat" if heartbeat else "inconclusive",
                        "message": ("Input resembles the legacy IPS heartbeat. It cannot confirm a command, "
                                    "identity, power, interlock or beam state." if heartbeat else
                                    "Unsolicited input is inconclusive. Identity, power and beam state remain unknown.")}
            return {**result, "status": "silent", "message": "Serial session closed. No unsolicited bytes arrived. "
                    "This does not establish whether the controller responds to commands."}
        except VisaError as exc:
            if exc.status == "resource_not_found" and result["usb_status"] == "not_found":
                return {**result, "status": "disconnected",
                        "message": "No USB adapter or local VISA resource on COM10. Recheck lcu_visa_status after connection."}
            return {**result, "status": exc.status, "message": str(exc)}
        except (OSError, subprocess.SubprocessError):
            return {**result, "status": "check_failed", "message": "Windows could not complete the LCU diagnostic."}
