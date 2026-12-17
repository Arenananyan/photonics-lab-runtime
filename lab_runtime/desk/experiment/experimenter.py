"""Equipment adapters for the experiment desk."""
import base64
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "printer-control"))
from printer_client import MockPrinter, PrinterError, SSHPrinter, checked, run_prepared
from printer_policy import MAX_ABSOLUTE_XY_SPEED, MAX_SPEED, MAX_Z_SPEED, firmware_speed_limits, same_position

PROFILE = ROOT / "profiles/experiment.local.json"
CALIBRATION = ROOT / "vision/raman-a4tech-20261124.json"
PULSE_SECONDS = 0.5
TIP_GAP_MM = 10.0


def requested_travel_speed(request, default=None):
    if "travel_speed_mm_s" not in request:
        return default
    speed = request["travel_speed_mm_s"]
    if type(speed) not in (int, float) or not 0.1 <= speed <= MAX_ABSOLUTE_XY_SPEED:
        raise ValueError(f"Travel speed must be a number from 0.1 to {MAX_ABSOLUTE_XY_SPEED:g} mm/s.")
    return speed


def axis_travel_speeds(state, requested, *, xy_cap=MAX_ABSOLUTE_XY_SPEED):
    xy_limit, z_limit = firmware_speed_limits(state)
    return min(requested, xy_cap, xy_limit), min(requested, MAX_Z_SPEED, z_limit)


def vector(values, count):
    if not isinstance(values, list) or len(values) != count or any(
        type(value) not in (int, float) or not math.isfinite(value) for value in values
    ):
        raise ValueError(f"Expected {count} finite numbers in the experiment profile or fit.")
    return values


def load_profile():
    if not PROFILE.is_file():
        raise ValueError("Live mode requires a measured profiles/experiment.local.json.")
    data = json.loads(PROFILE.read_text())
    if not isinstance(data, dict) or data.get("verified_for_live") is not True:
        raise ValueError("Verify the camera registration, nozzle offset and clear travel before enabling live mode.")
    matrix = data["printer_xy_from_field"]
    if not isinstance(matrix, list) or len(matrix) != 2:
        raise ValueError("Provide two XY transform rows.")
    a, b, _ = vector(matrix[0], 3)
    c, d, _ = vector(matrix[1], 3)
    if any(abs(error) > 0.02 for error in (a*a+b*b-1, c*c+d*d-1, a*c+b*d)):
        raise ValueError("The XY transform must use measured millimetres with orthogonal unit axes.")
    xmin, xmax, ymin, ymax = vector(data["field_bounds_mm"], 4)
    if not xmin < xmax or not ymin < ymax:
        raise ValueError("Field bounds must be in increasing order.")
    paper, clearance = vector([data["printer_z_at_paper_mm"], data["clearance_z_mm"]], 2)
    if clearance <= paper + 10:
        raise ValueError("Clearance Z must be above the field and the test object.")
    if not os.environ.get("SSH_HOST") or os.environ.get("PRINTER_ALLOW_MOTION") != "1":
        raise ValueError("Start the local server with SSH_HOST and PRINTER_ALLOW_MOTION=1 for live mode.")
    return data


def command(argv, timeout):
    result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        details = result.stderr.strip() or result.stdout.strip()
        raise ValueError(details.splitlines()[-1][:450] if details else "Device command failed.")
    return result.stdout


def locate(frames, profile, folder):
    if not isinstance(frames, list) or len(frames) != 2 or not all(isinstance(frame, str) for frame in frames):
        raise ValueError("Connect both cameras and capture a calibrated pair.")
    size = tuple(json.loads(CALIBRATION.read_text())["image_size"])
    folder.mkdir(parents=True)
    paths = [folder / f"{side}.png" for side in ("left", "right")]
    for path, frame in zip(paths, frames):
        image = base64.b64decode(frame, validate=True)
        if (len(image) < 24 or image[:8] != b"\x89PNG\r\n\x1a\n" or image[12:16] != b"IHDR"
                or struct.unpack(">II", image[16:24]) != size):
            raise ValueError(f"Both frames must match the calibration at {size[0]} × {size[1]}.")
        path.write_bytes(image)

    command([sys.executable, str(ROOT / "vision/cylinder_fit.py"), *map(str, paths),
             "--calibration", str(CALIBRATION), "--field-bounds",
             *map(str, profile["field_bounds_mm"]), "--output-dir", str(folder)], timeout=120)
    x, y, height = vector(json.loads((folder / "measurements.json").read_text())["top_center_mm"], 3)
    target = [a*x + b*y + offset for a, b, offset in profile["printer_xy_from_field"]]
    target.append(profile["printer_z_at_paper_mm"] + height + TIP_GAP_MM)
    return [x, y, height], target


def stationary_state(printer):
    state = checked(printer, {"action": "status"})["state"]
    if (state["webhooks"]["state"] != "ready" or set(state["toolhead"]["homed_axes"]) != set("xyz")
            or state["print_stats"]["state"] not in {"standby", "complete"}
            or abs(state["motion_report"]["live_velocity"]) > 0.001):
        raise ValueError("Printer must be ready, idle and homed on XYZ.")
    return state


def position(printer):
    return stationary_state(printer)["motion_report"]["live_position"][:3]


def move_to_object(printer, target, clearance, travel_speed=5.):
    state = stationary_state(printer)
    start = state["motion_report"]["live_position"][:3]
    target = [round(value, 3) for value in target]
    if clearance <= target[2]:
        raise ValueError("The fitted top plus the 10 mm tip gap exceeds the verified clearance.")
    transit = max(round(clearance, 3), round(start[2], 3))
    dx, dy = [round(target[i] - start[i], 3) for i in (0, 1)]
    steps = [
        {"axis": "z", "distance_mm": round(transit - start[2], 3)},
        {"axis": "xy", "distance_mm": [dx, dy]},
        {"axis": "z", "distance_mm": round(target[2] - transit, 3)},
    ]
    steps = [step for step in steps if step["distance_mm"] not in (0, [0, 0])]
    speed, z_speed = axis_travel_speeds(state, travel_speed, xy_cap=MAX_SPEED)
    prepared = checked(printer, {"action": "preview", "steps": steps,
                                "speed_mm_s": speed, "z_speed_mm_s": z_speed})["plan"]
    if not same_position(prepared["start"], start) or not same_position(prepared["end"], target):
        raise ValueError("The printer position changed while planning. Start a new run.")
    result = run_prepared(printer, steps, speed, prepared)
    if not same_position(result["reported_position"], target) or not same_position(position(printer), target):
        raise ValueError("The printer did not confirm the target position. Inspect it before restarting.")
    return target


def coordinates(values):
    return ", ".join(f"{axis} {value:.1f}" for axis, value in zip("XYZ", values)) + " mm"


def require_position(printer, target):
    if not same_position(position(printer), target):
        raise ValueError("The head moved after the position check.")


@dataclass(frozen=True)
class Vessel:
    vessel_id: str
    x_mm: float
    y_mm: float
    height_mm: float


class SimulationExperimenter:
    def __init__(self, layout):
        if layout not in ("short-left", "short-right"):
            raise ValueError("Choose a simulation layout.")
        left_height, right_height = (27, 83) if layout == "short-left" else (83, 27)
        self.vessels = (Vessel("A", 55, 125, left_height), Vessel("B", 155, 125, right_height))
        self.printer = MockPrinter()
        self.pulses = []

    def observe(self):
        return self.vessels

    def move(self, vessel, travel_speed=5.):
        return move_to_object(
            self.printer, [vessel.x_mm, vessel.y_mm, vessel.height_mm + TIP_GAP_MM], 105, travel_speed
        )

    def pulse(self, target):
        require_position(self.printer, target)
        self.pulses.append(PULSE_SECONDS)
        return f"Simulated pump completed a {PULSE_SECONDS:g}-second pulse and switched off."


class LiveExperimenter:
    def __init__(self, profile):
        self.profile = profile
        self.printer = SSHPrinter()

    def observe(self, frames, folder):
        return locate(frames, self.profile, folder)

    def move(self, target, travel_speed=5.):
        return move_to_object(self.printer, target, self.profile["clearance_z_mm"], travel_speed)

    def pulse(self, target):
        require_position(self.printer, target)
        port = os.environ.get("LAB_PUMP_PORT")
        if not port or os.environ.get("LAB_ALLOW_DISPENSE") != "1":
            raise ValueError("The service needs a commissioned pump port and enabled deposition.")
        command([sys.executable, "-m", "lab_runtime.hardware.pump",
                 "--port", port,
                 "pulse", str(PULSE_SECONDS)], timeout=12)
        return "Nano completed the 0.5-second pulse and reported pump off."


