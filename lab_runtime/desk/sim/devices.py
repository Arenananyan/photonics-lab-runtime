from collections import deque
import re
import time
import cv2
import numpy as np
from case_fit import project
from measure_point import cameras_for_size, load_registration
from lab_runtime.hardware import pump

def cylinder_images():
    profile, calibration = load_registration()
    size = (1920, 1080)
    normal = np.array(profile["paper_plane_stereo"][:3])
    a, b, c = normal
    angles = np.arange(360) * np.pi / 180
    x, y = 80 + 20.2 * np.cos(angles), 105 + 20.2 * np.sin(angles)
    base = np.column_stack((x, y, -(a*x + b*y + profile["paper_plane_stereo"][3]) / c))
    top = base + 53.3 * normal / np.linalg.norm(normal)
    frames = {}
    for side, camera in zip(("first", "second"), cameras_for_size(calibration, size, same_framing=True)):
        image = np.full((1080, 1920, 3), 206, np.uint8)
        rings = [np.rint(16 * project(ring, camera)).astype(np.int32) for ring in (base, top)]
        cv2.fillConvexPoly(image, cv2.convexHull(np.vstack(rings)), (108,116,127), cv2.LINE_AA, shift=4)
        cv2.fillConvexPoly(image, rings[1], (51,66,85), cv2.LINE_AA, shift=4)
        for mark in profile["registration_points"]:
            xy = project(np.array([mark["stereo_xyz_mm"]]), camera)[0]
            cv2.circle(image, np.rint(xy).astype(int), 5, (22,22,22), -1)
        frames[f"/dry-run/{side}.png"] = cv2.imencode(".png", image)[1].tobytes()
    return frames


class Board:
    """In-memory responses for the production pump driver's serial commands."""
    def __init__(self, device, version="PUMP V4"):
        self.replies = deque()
        self.manual = None
        self.version = version

    def write(self, data):
        channels = pump.CHANNELS if self.version == "PUMP V4" else (1, 2, 3, 4)
        if data == b"?":
            self.replies.append(self.version.encode("ascii"))
        elif data == b"I":
            states = (f"D{8 + channel} {'ON' if self.manual == channel else 'OFF'}" for channel in channels)
            self.replies.append(" ".join(states).encode("ascii"))
        else:
            self.write_output(data, channels)
        return len(data)

    def write_output(self, data, channels):
        if data == b"S":
            self.manual = None
            self.replies.append(b"Pump OFF")
            return
        for channel in channels:
            index = channel - 1
            if data == pump.OFF_COMMANDS[index]:
                if self.manual == channel:
                    self.manual = None
                self.replies.append(pump.acknowledgement(channel, "OFF"))
                return
            if data == pump.ON_COMMANDS[index] and self.manual is None:
                self.manual = channel
                self.replies.append(pump.acknowledgement(channel, "ON"))
                return
            if data == pump.KEEPALIVE_COMMANDS[index] and self.manual == channel:
                self.replies.append(pump.acknowledgement(channel, "ALIVE"))
                return
            pulse = re.fullmatch(rb"([PpQq])([0-9]{4})\n", data)
            if (pulse and pulse[1].decode("ascii") == pump.PULSE_PREFIXES[index] and self.manual is None
                    and 100 <= int(pulse[2]) <= 2000):
                self.replies.extend(pump.acknowledgement(channel, state) for state in ("ON", "DONE"))
                return
        self.replies.append(b"ERR COMMAND")

    def read_until(self, size):
        return self.replies.popleft() + b"\n" if self.replies else b""

    def close(self):
        self.replies.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class TimedPWMBoard(Board):
    """Simulate the accepted/done/stop replies in timed_pwm_pump.ino."""
    def __init__(self, device):
        super().__init__(device)
        self.pump_protocol = pump.PWM4_FIRMWARE
        self.pwm_done = set()
        self.timeout = .5
        self.deadlines = {}

    def queue_completions(self):
        now = time.monotonic()
        for channel, deadline in list(self.deadlines.items()):
            if now >= deadline:
                self.replies.append(f"{channel} Done".encode("ascii"))
                del self.deadlines[channel]

    @property
    def in_waiting(self):
        self.queue_completions()
        return sum(len(line) + 1 for line in self.replies)

    def write(self, data):
        self.queue_completions()
        if data == b"0\n" or re.fullmatch(rb"P[1-4] 0\n", data):
            if data == b"0\n":
                self.deadlines.clear()
            else:
                self.deadlines.pop(int(data[1:2]), None)
            self.replies.append(b"Stopped")
        else:
            match = re.fullmatch(rb"P([1-4]) (-?\d+) (\d+\.\d{3})\n", data)
            if match and 1 <= abs(int(match[2])) <= 100 and float(match[3]) > 0:
                self.deadlines[int(match[1])] = time.monotonic() + float(match[3])
                self.replies.append(match[1] + b" Accepted")
            else:
                self.replies.append(b"Invalid power")
        return len(data)

    def read_until(self, size):
        if not self.in_waiting and self.deadlines:
            until_next = max(0, min(self.deadlines.values()) - time.monotonic())
            time.sleep(min(self.timeout, until_next))
            self.queue_completions()
        return super().read_until(size)


