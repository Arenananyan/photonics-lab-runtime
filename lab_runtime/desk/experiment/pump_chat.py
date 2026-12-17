"""Local pump commands and the browser lease for manual operation."""
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
import os
import sys
from threading import Event, Lock, Timer
import time
from uuid import uuid4

from .experimenter import ROOT

sys.path.insert(0, str(ROOT / "pump-control"))
import pump

LEASE_SECONDS = 1.5
PWM_WATCHDOG_SECONDS = 2.0


@dataclass
class TimedRun:
    channel: int
    power: int
    duration_ms: int
    port: object
    phase: str = "pulsing"
    message: str = ""
    finished: Event = field(default_factory=Event)
    timer: Timer | None = None
    continuous_token: str | None = None
    lease_expires: float = 0.0


class PumpChat:
    def __init__(self):
        self.lock = Lock()
        self.timed = None
        self.port = None
        self.channel = None
        self.token = None
        self.expires = 0.0
        self.timer = None

    def forget_manual(self):
        port, self.port = self.port, None
        self.channel = None
        self.token = None
        self.expires = 0.0
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if port is not None:
            with suppress(OSError):
                port.close()

    def schedule_expiry(self, token, delay):
        self.timer = Timer(delay, self.expire_manual, args=(token,))
        self.timer.daemon = True
        self.timer.start()

    def stop_manual(self):
        """Attempt OFF even on a lost lease and always release the serial port."""
        try:
            pump.stop(self.port)
        finally:
            self.forget_manual()

    def expire_manual(self, token):
        with self.lock:
            if self.port is None or token != self.token:
                return
            remaining = self.expires - time.monotonic()
            if remaining > 0:
                self.schedule_expiry(token, remaining)
            else:
                with suppress(OSError, pump.PumpError):
                    self.stop_manual()

    def settle_timed(self, run, phase, message, *, stop_unknown=False):
        # Called with the pump lock held. Stale timers cannot finish a newer run.
        if run.timer is not None:
            run.timer.cancel()
        if run.port is not None:
            with suppress(OSError):
                run.port.close()
            run.port = None
        self.timed = run if stop_unknown else None
        run.phase, run.message = phase, message
        run.finished.set()

    def finish_timed(self, run):
        with self.lock:
            if self.timed is not run or run.finished.is_set():
                return
            try:
                completed = pump.finish_pwm(run.port, run.channel)
            except (OSError, pump.PumpError) as error:
                self.settle_timed(run, "failed", f"Pump {run.channel} stop unconfirmed. Use All pumps off. {error}",
                                  stop_unknown=True)
                return
            if completed:
                self.settle_timed(run, "completed", f"Arduino reported pump {run.channel} Done.")
            else:
                self.settle_timed(run, "failed", f"Pump {run.channel} stop confirmed. Arduino did not report Done.")

    def start_continuous(self, channel, power, *, before_pulse):
        if not callable(before_pulse):
            raise ValueError("Approve the continuous pump run before starting it.")
        return self.open_timed(channel, power, PWM_WATCHDOG_SECONDS, before_pulse, continuous=True)

    def start_timed(self, channel, power, seconds, *, before_pulse):
        return self.open_timed(channel, power, seconds, before_pulse, continuous=False)

    def open_timed(self, channel, power, seconds, before_pulse, *, continuous):
        channel, power, duration_ms = pump.pwm_parameters(channel, power, seconds)
        device = os.environ.get("PUMP_PORT")
        if not device:
            raise ValueError("Set PUMP_PORT to the Arduino serial device when starting the local server.")
        with self.lock:
            if self.timed is not None or self.port is not None:
                raise ValueError("Stop the current pump run before starting another.")
            try:
                port = pump.open_pump(device)
                return self.begin_timed(port, channel, power, duration_ms, before_pulse, continuous=continuous)
            except (OSError, pump.PumpError) as error:
                raise ValueError(f"Pump command could not be confirmed. {error}") from error

    def begin_timed(self, port, channel, power, duration_ms, before_pulse, *, continuous=False):
        """Take ownership of this serial port with the pump lock held."""
        run = TimedRun(channel, power, duration_ms, port)
        try:
            if pump.channel_firmware(port, channel) not in pump.PWM_VERSIONS:
                raise ValueError("Variable power and direction require timed_pwm_pump.ino.")
            if before_pulse:
                before_pulse()
        except BaseException:
            port.close()
            raise
        self.timed = run
        try:
            if continuous:
                run.continuous_token = uuid4().hex
                run.lease_expires = time.monotonic() + LEASE_SECONDS
            pump.start_pwm(port, channel, power, duration_ms)
            direction = "forward" if power > 0 else "reverse"
            run.message = f"Arduino accepted pump {channel} {direction} at {abs(power)}% "
            if continuous:
                run.message += "until stopped. Keep this desk connected."
                delay = run.lease_expires - time.monotonic()
                if delay <= 0:
                    raise pump.PumpError("Start acknowledgement exceeded the browser lease.")
                self.schedule_continuous_expiry(run, delay)
            else:
                run.message += f"for {duration_ms / 1000} s."
                # The sketch can insert a 250 ms dead time on reversal.
                run.timer = Timer(duration_ms / 1000 + .25, self.finish_timed, args=(run,))
                run.timer.daemon = True
                run.timer.start()
        except (OSError, pump.PumpError, RuntimeError) as error:
            self.fail_and_stop(run, f"Start unconfirmed. {error}")
            raise ValueError(run.message) from error
        return run

    def fail_and_stop(self, run, reason):
        try:
            pump.stop_channel(run.port, run.channel)
        except (OSError, pump.PumpError) as error:
            message = f"Pump {run.channel} stop unconfirmed. Use All pumps off. {reason} {error}"
            self.settle_timed(run, "failed", message, stop_unknown=True)
        else:
            self.settle_timed(run, "failed", f"Pump {run.channel} stop confirmed. {reason}")

    def schedule_continuous_expiry(self, run, delay):
        run.timer = Timer(delay, self.expire_continuous, args=(run,))
        run.timer.daemon = True
        run.timer.start()

    def expire_continuous(self, run):
        with self.lock:
            if self.timed is not run or run.finished.is_set():
                return
            remaining = run.lease_expires - time.monotonic()
            if remaining > 0:
                self.schedule_continuous_expiry(run, remaining)
            else:
                self.fail_and_stop(run, "Browser keepalive expired.")

    def renew_continuous(self, run):
        # Measure the deadline from before each serial write. A delayed or failed
        # acknowledgement must never extend the previous board timer by itself.
        now = time.monotonic()
        if now >= run.lease_expires:
            self.fail_and_stop(run, "Browser keepalive expired.")
            return False
        try:
            pump.start_pwm(run.port, run.channel, run.power, run.duration_ms, renew=True)
            run.lease_expires = now + LEASE_SECONDS
            if time.monotonic() >= run.lease_expires:
                raise pump.PumpError("Renewal acknowledgement exceeded the browser lease.")
        except (OSError, pump.PumpError) as error:
            self.fail_and_stop(run, f"Renewal unconfirmed. {error}")
            return False
        return True

    def stop_timed(self, device, channel):
        run = self.timed
        connection = nullcontext(run.port) if run.port is not None else pump.open_pump(device)
        selected = channel is None or channel == run.channel
        try:
            with connection as port:
                if channel is None:
                    pump.stop(port)
                else:
                    pump.stop_channel(port, channel)
        except (OSError, pump.PumpError) as error:
            if selected or run.continuous_token:
                self.settle_timed(run, "failed", f"Stop unconfirmed. Use All pumps off. {error}", stop_unknown=True)
            raise
        if selected:
            kind = "continuous" if run.continuous_token else "timed"
            message = f"Arduino confirmed stop for {'all pumps' if channel is None else f'pump {channel}'}. Pump {run.channel} {kind} run stopped."
            self.settle_timed(run, "cancelled", message)
            return message, None
        return f"Arduino confirmed pump {channel} stopped. Pump {run.channel} remains selected.", None

    def respond(self, words, *, before_pulse=None):
        device = os.environ.get("PUMP_PORT")
        if not device:
            raise ValueError("Set PUMP_PORT to the Arduino serial device when starting the local server.")
        if len(words) == 5 and words[0] == "pump" and words[1] in ("1", "2", "3", "4") and words[2] == "run":
            run = self.start_timed(int(words[1]), words[3], words[4], before_pulse=before_pulse)
            return self.wait_timed(run)
        with self.lock:
            try:
                result = self.run(words, device, before_pulse=before_pulse)
            except (OSError, pump.PumpError) as error:
                raise ValueError(f"Pump command could not be confirmed. {error}") from error
        return self.wait_timed(result) if isinstance(result, TimedRun) else result

    @staticmethod
    def wait_timed(run):
        run.finished.wait()
        if run.phase != "completed":
            raise ValueError(run.message)
        return run.message, None

    def run(self, words, device, *, before_pulse=None):
        if not words or words[0] != "pump":
            raise ValueError("Enter a pump command.")
        args = words[1:]
        numbered = bool(args and args[0] in {"1", "2", "3", "4"})
        channel = int(args[0]) if numbered else 1
        if numbered:
            args = args[1:]
        label = f"pump {channel}" if numbered else "pump"
        if self.timed is not None:
            if channel > 2 and self.timed.port and self.timed.port.pump_protocol != pump.PWM4_FIRMWARE:
                raise ValueError(f"Pump {channel} requires PUMP V4. Timed PWM supports pumps 1 and 2.")
            if args == ["off"]:
                return self.stop_timed(device, channel if numbered else None)
            if args == ["status"]:
                return self.timed.message, None
            if args in (["firmware"], ["pwm", "firmware"]):
                return f"Active timed pump channel: {self.timed.channel}.", None
            raise ValueError("Stop the current timed pump run before starting another.")
        if args == ["off"] and not numbered:
            if self.port is not None:
                self.stop_manual()
            else:
                with pump.open_pump(device) as port:
                    pump.stop(port)
            return "Arduino confirmed pump output OFF.", None
        if self.port is not None and time.monotonic() >= self.expires:
            self.stop_manual()
        if args in (["off"], ["firmware"], ["pwm", "firmware"], ["status"]):
            connection = nullcontext(self.port) if self.port is not None else pump.open_pump(device)
            with connection as port:
                if args == ["off"]:
                    try:
                        pump.stop_channel(port, channel)
                    except (OSError, pump.PumpError):
                        if self.channel == channel:
                            with suppress(OSError, pump.PumpError):
                                self.stop_manual()
                        raise
                    else:
                        if self.channel == channel:
                            self.forget_manual()
                    return f"Arduino confirmed {label} output OFF.", None
                if args == ["status"]:
                    if getattr(port, "pump_protocol", None) in pump.PWM_VERSIONS:
                        pump.channel_firmware(port, channel)
                        return "Timed PWM firmware has no output-state readback. No timed run is active in this desk.", None
                    states = pump.output_status(port, channel)
                    return f"Arduino output states: {states}.", None
                if numbered:
                    version = pump.channel_firmware(port, channel)
                else:
                    version = pump.firmware(port)
            if version in pump.PWM_VERSIONS:
                return f"Arduino reports {version}. Timed forward and reverse PWM is supported.", None
            if args == ["pwm", "firmware"]:
                raise ValueError("Variable power and direction require timed_pwm_pump.ino.")
            if version == "PUMP V4":
                return ("Arduino reports PUMP V4. Pumps 1–4 use D9–D12. "
                        "Each supports timed pulses (0.1–2.0 s) and manual ON with a 2-second timeout."), None
            if version == "PUMP V3":
                return ("Arduino reports PUMP V3. Pump 1 uses D9 and pump 2 uses D10. "
                        "Each supports timed pulses (0.1–2.0 s) and manual ON with a 2-second timeout."), None
            manual = ("Manual ON requires V2." if version == "PUMP V1"
                      else "Manual ON is available with a 2-second board keepalive timeout.")
            return f"Arduino reports {version}. OFF and timed pulses (0.1–2.0 s) are available. {manual}", None
        if self.port is not None:
            raise ValueError("Use pump off to end the manual run before starting another pump command.")

        if args == ["on"]:
            self.port = pump.open_pump(device)
            try:
                if getattr(self.port, "pump_protocol", None) in pump.PWM_VERSIONS:
                    pump.channel_firmware(self.port, channel)
                    raise pump.PumpError(
                        f"Preview a run until off with pump {channel} run SIGNED_PERCENT, "
                        f"or preview a timed run with pump {channel} run SIGNED_PERCENT SECONDS. "
                        f"Review the preview, then submit approve pump {channel} run in the same chat."
                    )
                if channel == 1:
                    pump.stop(self.port)
                pump.start_manual(self.port, channel)
            except (OSError, pump.PumpError):
                self.forget_manual()
                raise
            self.channel = channel
            self.token = uuid4().hex
            self.expires = time.monotonic() + LEASE_SECONDS
            self.schedule_expiry(self.token, LEASE_SECONDS)
            return f"Arduino confirmed {label} output ON. Use pump off to stop it.", self.token

        if len(args) == 2 and args[0] == "pulse":
            try:
                seconds = float(args[1])
            except ValueError as error:
                raise ValueError("Enter the pulse duration in seconds, for example pump pulse 1.5.") from error
            duration = pump.pulse_duration_ms(seconds) / 1000
            port = pump.open_pump(device)
            if getattr(port, "pump_protocol", None) in pump.PWM_VERSIONS:
                if before_pulse is None:
                    port.close()
                    raise ValueError(f"Preview pump {channel} pulse {duration:g} and approve it before dispensing.")
                return self.begin_timed(port, channel, 100, round(duration * 1000), before_pulse)
            with port:
                if channel == 1:
                    pump.stop(port)
                pump.pulse(port, duration, before_pulse=before_pulse, channel=channel)
            return f"{duration:g}-second pulse completed. Arduino reports {label} output OFF.", None

        raise ValueError("Use pump status, pump firmware, pump off, or select pump 1–4 and enter on, off, or pulse SECONDS (0.1–2.0).")

    def keepalive(self, token):
        with self.lock:
            if self.timed is not None:
                run = self.timed
                if not run.continuous_token or run.continuous_token != token or run.finished.is_set():
                    return False
                return self.renew_continuous(run)
            if self.port is None or token != self.token:
                return False
            if time.monotonic() < self.expires:
                try:
                    pump.keep_manual_on(self.port, self.channel)
                except (OSError, pump.PumpError):
                    pass
                else:
                    self.expires = time.monotonic() + LEASE_SECONDS
                    return True
            with suppress(OSError, pump.PumpError):
                self.stop_manual()
            return False

    def close(self):
        with self.lock:
            if self.timed is not None:
                with suppress(OSError, pump.PumpError):
                    self.stop_timed(os.environ.get("PUMP_PORT"), None)
            if self.port is not None:
                with suppress(OSError, pump.PumpError):
                    self.stop_manual()
