"""Control the Arduino Nano pump outputs using board-timed pulses."""

import argparse
from contextlib import suppress
import errno
from itertools import product
import math
import re
import struct
import sys
import time

PWM_FIRMWARE = "TIMED PWM"
PWM4_FIRMWARE = "TIMED PWM 4"
PWM_VERSIONS = (PWM_FIRMWARE, PWM4_FIRMWARE)
PWM4_BANNER = b"P1-P4 power seconds; 0 stops all"
PWM_BANNER = b"P1 or P2 power seconds; 0 stops both"
LEGACY_VERSIONS = (b"PUMP V1", b"PUMP V2", b"PUMP V3", b"PUMP V4")
CHANNELS = (1, 2, 3, 4)
PULSE_PREFIXES = "PpQq"
ON_COMMANDS = (b"O", b"o", b"A", b"a")
KEEPALIVE_COMMANDS = (b"K", b"k", b"B", b"b")
OFF_COMMANDS = (b"S", b"s", b"T", b"t")


class PumpError(Exception):
    """The Arduino did not confirm the expected command."""


def send(port, command):
    if port.write(command) != len(command):
        raise PumpError("Incomplete serial write")


def expect(port, *expected, timeout_hint=""):
    response = port.read_until(size=64)
    value = response.strip()
    labels = " or ".join(item.decode("ascii") for item in expected)
    if not response:
        raise PumpError(f"No serial reply while waiting for {labels}. {timeout_hint}".rstrip())
    if not response.endswith(b"\n") or value not in expected:
        raise PumpError(f"Expected a complete line containing {labels}. Received {response!r}.")
    return value


def identify_board(port):
    """Identify a fresh serial connection using only non-actuating messages."""
    # The supplied PWM sketch announces itself on reset. With DTR reset disabled
    # there may be no banner, so also recognize its two distinctive error replies.
    startup = port.read(port.in_waiting)
    if PWM4_BANNER in startup.splitlines():
        return PWM4_FIRMWARE
    if PWM_BANNER not in startup.splitlines():
        send(port, b"?")
        reply = port.read_until(size=64)
        if reply.endswith(b"\n") and reply.strip() in LEGACY_VERSIONS:
            return reply.strip().decode("ascii")
        # Terminate the '?' line. A different sketch's silence or single generic
        # error is insufficient to enable PWM commands.
        send(port, b"\n")
        expect(port, b"Invalid power", timeout_hint="Check the Nano sketch and its 9600 baud serial connection.")
        send(port, b"P!\n")
        expect(port, b"Use P1 or P2")
        # Both supplied PWM sketches reject this malformed selector without switching an output.
        send(port, b"P5!\n")
        if expect(port, b"Use P1 or P2", b"Use P1, P2, P3 or P4") == b"Use P1, P2, P3 or P4":
            return PWM4_FIRMWARE
    return PWM_FIRMWARE


def open_pump(device):
    try:
        import serial
    except ImportError as error:
        raise PumpError("Install the pump-control requirements to use the Arduino.") from error
    try:
        port = serial.Serial(device, 9600, timeout=0.5, write_timeout=0.5, exclusive=True)
    except OSError as error:
        if error.errno in (errno.EBUSY, errno.EAGAIN):
            raise PumpError(f"Serial port {device} is busy. Close the Arduino Serial Monitor, "
                            "Serial Plotter or other app using the port, then submit pump firmware.") from error
        raise
    try:
        # Opening the port can reset a Nano. Wait for the sketch to start.
        if sys.platform == "darwin":
            import fcntl
            import termios
            fcntl.ioctl(port.fileno(), termios.TIOCEXCL)
        time.sleep(2.0)
        port.pump_protocol = identify_board(port)
        port.pwm_done = set()
    except BaseException:
        port.close()
        raise
    return port


def acknowledgement(channel, state):
    label = "Pump" if channel == 1 else f"Pump {channel}"
    return f"{label} {state}".encode("ascii")


def stop(port):
    """Stop every output on the connected sketch."""
    if getattr(port, "pump_protocol", None) in PWM_VERSIONS:
        pwm_stop(port)
        return
    send(port, b"S")
    finished = (acknowledgement(channel, "DONE") for channel in CHANNELS)
    if expect(port, b"Pump OFF", *finished) != b"Pump OFF":
        expect(port, b"Pump OFF")


def firmware(port):
    known = getattr(port, "pump_protocol", None)
    if isinstance(known, str):
        return known
    send(port, b"?")
    return expect(port, *LEGACY_VERSIONS, timeout_hint=(
        "Check that the selected Nano runs timed_pump.ino at 9600 baud. "
        "A sketch that accepts only 1 and 0 does not answer the ? firmware query."
    )).decode("ascii")


def channel_firmware(port, channel):
    if channel not in CHANNELS:
        raise ValueError("Select a pump from 1 to 4.")
    version = firmware(port)
    if channel == 2 and version not in ("PUMP V3", "PUMP V4", *PWM_VERSIONS):
        raise PumpError(f"{version} controls D9 only. Pump 2 on D10 requires PUMP V3 or later.")
    if channel > 2 and version not in ("PUMP V4", PWM4_FIRMWARE):
        raise PumpError(f"Pump {channel} on D{8 + channel} requires PUMP V4.")
    return version


def read_output_states(port, version="PUMP V3"):
    pins = range(9, 13 if version == "PUMP V4" else 11)
    replies = (" ".join(f"D{pin} {state}" for pin, state in zip(pins, states)).encode("ascii")
               for states in product(("OFF", "ON"), repeat=len(pins)))
    send(port, b"I")
    return expect(port, *replies).decode("ascii")


def output_status(port, channel=1):
    version = channel_firmware(port, channel)
    if version in PWM_VERSIONS:
        raise PumpError("The timed PWM sketch reports Accepted, Done and Stopped. It has no output-state query.")
    if version not in ("PUMP V3", "PUMP V4"):
        raise PumpError("Reading multiple output states requires PUMP V3 or later.")
    return read_output_states(port, version)


def stop_channel(port, channel):
    """Stop a selected output without interrupting a manual run on its sibling."""
    version = channel_firmware(port, channel)
    if version in PWM_VERSIONS:
        pwm_stop(port, channel)
        return
    if channel > 1:
        send(port, OFF_COMMANDS[channel - 1])
        off = acknowledgement(channel, "OFF")
        if expect(port, off, acknowledgement(channel, "DONE")) != off:
            expect(port, off)
    elif version in ("PUMP V3", "PUMP V4"):
        status = read_output_states(port, version)
        if status.split().count("ON") > 1:
            raise PumpError("Multiple outputs unexpectedly report ON. Use pump off to stop all outputs.")
        if status.startswith("D9 ON "):
            stop(port)
    else:
        stop(port)


def require_idle_output(port, channel, version):
    if channel > 1 and "ON" in read_output_states(port, version).split():
        raise PumpError(f"End the current pump run before starting pump {channel}.")


def start_manual(port, channel=1):
    version = channel_firmware(port, channel)
    if version in PWM_VERSIONS:
        raise PumpError("This PWM sketch requires a timed run. Select a power, direction and duration.")
    if version == "PUMP V1":
        raise PumpError("Upload the updated timed_pump.ino to enable manual ON. Timed pulses work with this firmware.")
    require_idle_output(port, channel, version)
    try:
        send(port, ON_COMMANDS[channel - 1])
        expect(port, acknowledgement(channel, "ON"))
    except (OSError, PumpError):
        with suppress(OSError, PumpError):
            if channel > 1:
                send(port, OFF_COMMANDS[channel - 1])
            else:
                stop(port)
        raise


def keep_manual_on(port, channel=1):
    if channel not in CHANNELS:
        raise ValueError("Select a pump from 1 to 4.")
    send(port, KEEPALIVE_COMMANDS[channel - 1])
    expect(port, acknowledgement(channel, "ALIVE"))


def pulse_duration_ms(seconds):
    if not math.isfinite(seconds) or not 0.1 <= seconds <= 2.0:
        raise ValueError("Pulse duration must be between 0.1 and 2.0 seconds")
    return round(seconds * 1000)


def pwm_power(channel, power):
    if isinstance(channel, str) and channel in ("1", "2", "3", "4"):
        channel = int(channel)
    if type(channel) is not int or channel not in CHANNELS:
        raise ValueError("Select a pump from 1 to 4.")
    if isinstance(power, str) and re.fullmatch(r"[+-]?[0-9]{1,3}", power):
        power = int(power)
    if type(power) is not int or not 1 <= abs(power) <= 100:
        raise ValueError("Use a whole-number power from 1 to 100 percent, negative for reverse.")
    return channel, power


def pwm_parameters(channel, power, seconds):
    channel, power = pwm_power(channel, power)
    try:
        seconds = float(seconds) if not isinstance(seconds, bool) else math.nan
    except (OverflowError, TypeError, ValueError):
        seconds = math.nan
    if not .001 <= seconds < 4294967.296:
        raise ValueError("PWM duration must be at least 0.001 seconds and fit the Arduino timer.")
    ms = math.floor(seconds * 1000 + .5)
    # On the Nano, strtod and double have single precision. At long durations
    # nearby millisecond values can alias or round out of the uint32 range.
    def float32(value):
        return struct.unpack("=f", struct.pack("=f", value))[0]
    board_ms = int(float32(float32(float32(ms / 1000) * 1000) + .5))
    if board_ms != ms or not 1 <= ms <= 0xffffffff:
        raise ValueError("The Nano cannot represent this duration in milliseconds. Choose a nearby whole-second duration.")
    return channel, power, ms


def pwm_ack(port, expected, *, running_channel=None):
    """Retain a sibling timer's asynchronous completion while awaiting a response."""
    deadline = time.monotonic() + port.timeout
    while True:
        line = port.read_until(size=64)
        reply = line.strip()
        if line.endswith(b"\n"):
            if reply == expected:
                return True
            if reply in (b"1 Done", b"2 Done", b"3 Done", b"4 Done"):
                completed = int(reply[:1])
                if completed == running_channel:
                    raise PumpError(f"Pump {completed} reached its board deadline during renewal.")
                port.pwm_done.add(completed)
                if time.monotonic() < deadline:
                    continue
                line = b""
        if not line:
            if expected.endswith(b" Done"):
                return False
            raise PumpError(f"No serial reply while waiting for {expected.decode('ascii')}.")
        raise PumpError(f"Expected {expected!r}. Received {line!r}.")


def pwm_stop(port, channel=None, *, resync=False):
    """Stop one or both outputs. Never reuse a connection with an unconfirmed stop."""
    command = b"0\n" if channel is None else f"P{channel} 0\n".encode("ascii")
    try:
        if not resync:
            try:
                send(port, command)
                pwm_ack(port, b"Stopped")
            except (OSError, PumpError):
                resync = True
        if resync:
            resync_pwm_stop(port, command)
    except (OSError, PumpError):
        port.close()
        raise
    if channel is None:
        port.pwm_done.clear()
    else:
        port.pwm_done.discard(channel)


def resync_pwm_stop(port, command):
    """Discard a possibly truncated frame and drain through the requested stop."""
    # '!' poisons an incomplete frame; 'P!' returns a recognizable barrier.
    # Replies before the barrier may include a late Accepted or Stopped.
    send(port, b"!\nP!\n" + command)
    deadline = time.monotonic() + port.timeout
    barrier = False
    while time.monotonic() < deadline:
        line = port.read_until(size=64)
        if not line:
            break
        if not line.endswith(b"\n"):
            continue
        reply = line.strip()
        if reply == b"Use P1 or P2":
            barrier = True
        if barrier and reply == b"Stopped":
            return
        if reply in (b"1 Done", b"2 Done", b"3 Done", b"4 Done"):
            port.pwm_done.add(int(reply[:1]))
    raise PumpError("No synchronized Stopped reply after a failed serial command.")


def start_pwm(port, channel, power, duration_ms, *, renew=False):
    if type(duration_ms) is not int or not 1 <= duration_ms <= 0xffffffff:
        raise ValueError("PWM duration must be a positive integer number of milliseconds that fits the Arduino timer.")
    channel, power, ms = pwm_parameters(channel, power, duration_ms / 1000)
    if channel_firmware(port, channel) not in PWM_VERSIONS:
        raise PumpError("Variable speed and reverse require timed_pwm_pump.ino.")
    command = f"P{channel} {power} {ms // 1000}.{ms % 1000:03d}\n".encode("ascii")
    try:
        if renew and (channel in port.pwm_done or port.in_waiting):
            raise PumpError("Unexpected serial data before PWM renewal. A fresh approval is required.")
        send(port, command)
        pwm_ack(port, f"{channel} Accepted".encode("ascii"), running_channel=channel if renew else None)
        port.pwm_done.discard(channel)
    except (OSError, PumpError, KeyboardInterrupt) as error:
        try:
            pwm_stop(port, channel, resync=True)
        except (OSError, PumpError) as stop_error:
            raise PumpError(f"{error} Recovery stop unconfirmed: {stop_error}") from error
        raise


def finish_pwm(port, channel):
    """After the board deadline, require Done or explicitly stop the selected output."""
    if channel_firmware(port, channel) not in PWM_VERSIONS:
        raise PumpError("This operation requires timed_pwm_pump.ino.")
    if channel in port.pwm_done:
        port.pwm_done.discard(channel)
        return True
    if pwm_ack(port, f"{channel} Done".encode("ascii")):
        return True
    # Serial.availableForWrite() can cause the sketch to omit Done.
    stop_channel(port, channel)
    return False


def pulse(port, seconds, *, before_pulse=None, channel=1):
    duration_ms = pulse_duration_ms(seconds)
    version = channel_firmware(port, channel)
    if version in PWM_VERSIONS:
        if before_pulse is not None:
            before_pulse()
        start_pwm(port, channel, 100, duration_ms)
        previous_timeout = port.timeout
        try:
            port.timeout = seconds + 1
            done = finish_pwm(port, channel)
        except (OSError, PumpError, KeyboardInterrupt):
            with suppress(OSError, PumpError):
                stop_channel(port, channel)
            raise
        finally:
            port.timeout = previous_timeout
        if not done:
            raise PumpError("The timed PWM completion message was missing. The Nano acknowledged the stop.")
        return True
    require_idle_output(port, channel, version)
    if before_pulse is not None:
        before_pulse()
    try:
        prefix = PULSE_PREFIXES[channel - 1]
        send(port, f"{prefix}{duration_ms:04d}\n".encode("ascii"))
        expect(port, acknowledgement(channel, "ON"))
        port.timeout = seconds + 1.0
        expect(port, acknowledgement(channel, "DONE"))
    except (OSError, PumpError, KeyboardInterrupt):
        # The Nano times the pulse even when the connection is unavailable.
        with suppress(OSError, PumpError):
            send(port, OFF_COMMANDS[channel - 1])
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, help="Arduino serial device")
    parser.add_argument("--channel", choices=CHANNELS, type=int,
                        help="Select a pump from 1 to 4. With no channel, off stops all pumps.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("off", help="Switch off the selected outputs and check the reply")
    commands.add_parser("firmware", help="Read the pump firmware version")
    commands.add_parser("status", help="Read the commanded output states")
    pulse_parser = commands.add_parser("pulse", help="Run a supervised timed pulse")
    pulse_parser.add_argument("seconds", type=float)
    args = parser.parse_args()

    try:
        with open_pump(args.port) as port:
            if args.command == "firmware":
                print(channel_firmware(port, args.channel or 1))
            elif args.command == "status":
                print(output_status(port, args.channel or 1))
            elif args.command == "pulse":
                if args.channel in (None, 1) and port.pump_protocol not in PWM_VERSIONS:
                    stop(port)
                pulse(port, args.seconds, channel=args.channel or 1)
                print("Timed pulse completed (Nano reports pump off)")
            elif args.channel is not None:
                stop_channel(port, args.channel)
                print(f"Pump {args.channel} OFF confirmed")
            else:
                stop(port)
                print("Pump OFF acknowledged")
    except (OSError, PumpError, ValueError) as error:
        print(f"Pump command failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Pump command interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
