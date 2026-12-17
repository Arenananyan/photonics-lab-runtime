"""Operator-reviewed stock-nozzle approach, board-timed pulse and clearance return."""
import math
import os
import time
from uuid import uuid4

from .experimenter import PULSE_SECONDS, TIP_GAP_MM, same_position
from .printer_chat import describe_position, execute_move, printer_response
from .stereo_chat import capture_pose

LOOP_START = {"run cylinder loop", "move to it", "move to the cap"}
PULSE_APPROVAL = "approve loop pulse"


def check_pose(expected):
    pose = capture_pose()
    if (not same_position(pose["capture_pose"], expected["capture_pose"])
            or pose["motion_time"] != expected["motion_time"] or pose["motion_time"] is None):
        raise ValueError("The printer pose changed. Inspect the setup and capture a fresh pair.")
    return pose


def prepare_approach(stereo, request, pending):
    pair = stereo.require_current(request)
    number = pair.get("cylinder_point")
    if not number or stereo.verified_setup != pair["setup"]:
        raise ValueError("Detect the cylinder in a fresh registered pair to obtain its printer coordinates.")
    point = pair["points"][number - 1]
    travel_z = math.ceil((point["z"] + TIP_GAP_MM) * 1000) / 1000
    command = stereo.move_command({**request, "text": f"move to point {number} {travel_z:.3f}"})
    check_pose(pair["before"])
    run, preview = printer_response({**request, "text": command}, pending)
    if run is None or run is pending:
        raise ValueError(preview)
    run.update(loop_stage="approach", capture_id=pair["capture_id"], setup_id=pair["setup_id"],
               reference_version=pair["reference_version"], cylinder_point=number, pose=pair["before"])
    return run, [("Printer", f"Approach point {number} at least {TIP_GAP_MM:g} mm above the detected top. {preview} "
                             "Before approving, verify the outlet coincides with the calibrated stock nozzle tip.")]


def advance_loop(stereo, pump, request, run):
    command = request["text"]
    if run["phase"] != "awaiting" or run["id"] != request.get("run_id"):
        raise ValueError("There is no matching cylinder loop approval.")
    if command == "cancel":
        run["phase"] = "cancelled"
        return run, [("Coordinator", "Cylinder loop cancelled.")]
    pulse = run["loop_stage"] == "pulse"
    if command != (PULSE_APPROVAL if pulse else "approve move"):
        raise ValueError("Use the approval for the current cylinder loop stage.")
    if pulse and request.get("open_receiver_aligned") is not True:
        raise ValueError("Verify the receiver is open, the outlet is aligned and the timed pulse is appropriate.")
    if run["loop_stage"] == "approach" and request.get("outlet_at_nozzle_tip") is not True:
        raise ValueError("Confirm the pump outlet coincides with the registered stock nozzle tip before moving.")
    # Consume this stage before I/O. An uncertain device response may never replay an approval.
    run["phase"] = "failed"
    messages = []
    try:
        pair = stereo.require_current(request)
        if (run["capture_id"] != pair["capture_id"] or run["setup_id"] != pair["setup_id"]
                or stereo.verified_setup != pair["setup"] or run["reference_version"] != pair["reference_version"]
                or run["cylinder_point"] != pair.get("cylinder_point")):
            raise ValueError("The capture or camera setup changed. Detect the cylinder again.")
        if os.environ.get("PRINTER_ALLOW_MOTION") != "1":
            raise ValueError("Motion is disabled on this server.")
        check_pose(run["pose"])
        if pulse:
            result, _ = pump.respond(["pump", "pulse", str(PULSE_SECONDS)])
            messages.append(("Pump", result))
            check_pose(run["pose"])
            home_request = {"text": "move home", "thread_id": run["thread_id"]}
            if "travel_speed_mm_s" in run:
                home_request["travel_speed_mm_s"] = run["travel_speed_mm_s"]
            next_run, preview = printer_response(home_request, None)
            if next_run is None:
                raise ValueError(preview)
            next_run.update(loop_stage="home", capture_id=run["capture_id"], setup_id=run["setup_id"],
                            reference_version=run["reference_version"], cylinder_point=run["cylinder_point"], pose=run["pose"])
            return next_run, [*messages, ("Printer", "Return to the home preset. " + preview)]
        # Confirm OFF immediately before each movement, including the return.
        off, _ = pump.respond(["pump", "off"])
        messages.append(("Pump", off))
        messages.append(("Printer", execute_move(run)))
        if run["phase"] == "completed" and run["loop_stage"] == "approach":
            pose = capture_pose()
            if not same_position(pose["capture_pose"], run["plan"]["end"]) or pose["motion_time"] is None:
                raise ValueError("The printer did not confirm the dispensing position.")
            run = {**run, "id": uuid4().hex, "loop_stage": "pulse", "phase": "awaiting",
                   "expires": time.monotonic() + 120, "pose": pose}
            run.pop("motion")
            target = describe_position(pose["capture_pose"])
            messages.append(("Pump", f"Check the outlet over an open receiver at {target}. "
                                     f"Approve one {PULSE_SECONDS:g}-second pulse or cancel."))
        return run, messages
    except (ValueError, OSError) as error:
        run["phase"] = "failed"
        return run, [*messages, ("Coordinator", f"Cylinder loop stopped. {error}")]
