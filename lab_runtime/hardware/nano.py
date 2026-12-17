"""Exclusive serial session; timed motor pulses and an interruptible global stop."""

import os
import subprocess
import sys
import threading
from pathlib import Path

from . import pump


def capabilities(version):
    channels = {
        "PUMP V1": 1,
        "PUMP V2": 1,
        "PUMP V3": 2,
        "PUMP V4": 4,
        pump.PWM_FIRMWARE: 2,
        pump.PWM4_FIRMWARE: 4,
    }[version]
    return {
        "connected": True,
        "firmware": version,
        "channels": list(range(1, channels + 1)),
        "modes": ["timed_pwm"] if version in pump.PWM_VERSIONS else ["fixed_pulse"],
    }


class Nano:
    def __init__(self):
        self.port = None
        self.lock = threading.RLock()
        self.interrupt = None

    def connect(self):
        if self.port and self.port.is_open:
            return self.port
        device = os.environ.get("LAB_PUMP_PORT")
        if not device:
            raise ValueError(
                "Set LAB_PUMP_PORT to the commissioned Nano serial device."
            )
        if sys.platform == "darwin":
            path = Path(device).resolve()
            peers = [path]
            if path.parent == Path("/dev") and path.name.startswith(("cu.", "tty.")):
                peers = [
                    path.parent / (prefix + "." + path.name.split(".", 1)[1])
                    for prefix in ("cu", "tty")
                ]
            peers = [str(p) for p in peers if p.exists()]
            if not peers:
                raise ValueError("The configured Nano serial device is unavailable.")
            # Some GUI monitors do not participate in pyserial's advisory flock.
            # Detect an existing owner before opening the device can toggle DTR.
            check = subprocess.run(
                ["/usr/sbin/lsof", "-t", *peers],
                capture_output=True,
                timeout=5,
                check=False,
            )
            if check.stdout.strip():
                raise ValueError(
                    "Nano serial port is in use. Release it from Arduino or the current owner."
                )
            if check.returncode != 1 or check.stderr.strip():
                raise ValueError(
                    "Could not verify exclusive Nano serial port ownership."
                )
        self.port = pump.open_pump(device)
        return self.port

    def status(self):
        with self.lock:
            port = self.connect()
            result = {
                **capabilities(port.pump_protocol),
                "port": port.port,
                "active_pulse": self.interrupt is not None,
            }
            if self.interrupt is None:
                try:
                    if port.pump_protocol in ("PUMP V3", "PUMP V4"):
                        result["output_state"] = pump.read_output_states(
                            port, port.pump_protocol
                        )
                    elif port.pump_protocol in pump.PWM_VERSIONS:
                        pump.send(port, b"P5!\n")
                        expected = (
                            b"Use P1, P2, P3 or P4"
                            if port.pump_protocol == pump.PWM4_FIRMWARE
                            else b"Use P1 or P2"
                        )
                        pump.expect(port, expected)
                    else:
                        pump.send(port, b"?")
                        pump.expect(port, port.pump_protocol.encode("ascii"))
                except Exception:
                    port.close()
                    self.port = None
                    raise
            return result

    def off(self):
        with self.lock:
            if self.interrupt:
                self.interrupt.set()
            port = self.connect()
            pump.stop(port)
            result = {"acknowledged": True, "firmware": port.pump_protocol}
            if port.pump_protocol in ("PUMP V3", "PUMP V4"):
                result["output_state"] = pump.read_output_states(
                    port, port.pump_protocol
                )
                if "ON" in result["output_state"].split():
                    raise pump.PumpError(
                        "OFF acknowledged but the Nano still reports an active output."
                    )
            return result

    def require_idle(self):
        with self.lock:
            if self.interrupt is not None:
                raise ValueError(
                    "Wait for the active pump to stop before moving the printer."
                )
            port = self.connect()
            if port.pump_protocol in ("PUMP V3", "PUMP V4"):
                if "ON" in pump.read_output_states(port, port.pump_protocol).split():
                    raise ValueError(
                        "Nano reports an active output. Stop all pumps before movement."
                    )
            else:
                # These firmwares lack output readback. Require a synchronized OFF
                # acknowledgement on the exclusively owned serial link before motion.
                pump.stop(port)

    def pulse(self, dose, authorize):
        channel, seconds, power = dose["channel"], dose["seconds"], dose["power_pct"]
        ms = (pump.pwm_parameters(channel, power, seconds)[2] if dose["firmware"] in pump.PWM_VERSIONS
              else pump.pulse_duration_ms(seconds))
        interrupt = threading.Event()
        with self.lock:
            if self.interrupt:
                raise ValueError("A pump pulse is already active.")
            port = self.connect()
            version = pump.channel_firmware(port, channel)
            if version != dose["firmware"]:
                raise ValueError("Nano firmware changed since preview.")
            if version not in pump.PWM_VERSIONS and power != 100:
                raise ValueError(
                    "Fixed-output Nano requires 100 percent for this pulse."
                )
            authorize()
            self.interrupt = interrupt
            try:
                if version in pump.PWM_VERSIONS:
                    pump.start_pwm(port, channel, power, ms)
                else:
                    if (
                        version in ("PUMP V3", "PUMP V4")
                        and "ON" in pump.read_output_states(port, version).split()
                    ):
                        raise ValueError("A Nano output is already active.")
                    pump.send(
                        port, f"{pump.PULSE_PREFIXES[channel - 1]}{ms:04d}\n".encode()
                    )
                    pump.expect(port, pump.acknowledgement(channel, "ON"))
            except BaseException:
                self.interrupt = None
                pump.stop(port)
                raise
        try:
            interrupt.wait(seconds)
            with self.lock:
                if interrupt.is_set():
                    raise pump.PumpError(
                        "Dose interrupted. Delivered amount is uncertain."
                    )
                if version in pump.PWM_VERSIONS:
                    if not pump.finish_pwm(port, channel):
                        raise pump.PumpError(
                            "Nano stopped but the timed completion was unconfirmed."
                        )
                else:
                    pump.expect(port, pump.acknowledgement(channel, "DONE"))
                return {
                    "acknowledged": True,
                    "firmware": version,
                    "delivered_volume": None,
                }
        except BaseException:
            with self.lock:
                if not interrupt.is_set():
                    pump.stop(port)
            raise
        finally:
            with self.lock:
                self.interrupt = None

    def close(self):
        with self.lock:
            if self.port:
                if self.interrupt:
                    self.off()
                self.port.close()
