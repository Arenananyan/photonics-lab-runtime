"""Operator commands for the connected printer."""
import os
import re
import time
from uuid import uuid4

from .experimenter import axis_travel_speeds, requested_travel_speed
from lab_runtime.manual_motion import parse_raman_target, tool_printer_xyz
from printer_client import PrinterError, SSHPrinter, checked, run_prepared
from printer_commands import error_info
from printer_policy import CLEAR_MESH_HINT, REPORT_ROUNDOFF, SafetyError, mesh_active, plan_absolute, same_position

NUMBER = r"([+-]?(?:[0-9]+(?:\.[0-9]{1,3})?|\.[0-9]{1,3}))"
MOVE_COMMAND = re.compile(rf"(move|preview) {NUMBER} {NUMBER} {NUMBER}(?: {NUMBER})?")
DEFAULT_MOVE_SPEED = 5
HOME_MOVE = "move 100 222 200"
STATUS_COMMANDS = {"status", "--status", "position", "վիճակ", "դիրք"}
MOVE_REVIEW_COMMANDS = {"approve move", "cancel"}
CLEAR_AND_PREVIEW = "clear mesh and retry preview"


class ActiveBedMesh(ValueError):
    """A preview needs the active compensation unloaded before it can be calculated."""


def is_printer_command(text):
    command = " ".join(text.lower().split())
    return (command in STATUS_COMMANDS | MOVE_REVIEW_COMMANDS | {"move home", CLEAR_AND_PREVIEW}
            or MOVE_COMMAND.fullmatch(command) is not None or parse_raman_target(command) is not None)


def describe_position(values):
    return ", ".join(f"{axis} {value:.3f}" for axis, value in zip("XYZ", values)) + " mm"


def selected_speed_plan(target, selected):
    state = printer_query({"action": "status"})["state"]
    xy_speed, z_speed = axis_travel_speeds(state, selected)
    try:
        return plan_absolute(state, target, xy_speed, clearance_path=True, z_speed=z_speed)
    except SafetyError as error:
        if CLEAR_MESH_HINT in str(error):
            raise ActiveBedMesh("A bed mesh is active. Start a fresh move preview.") from error
        raise


def printer_response(request, run):
    command = " ".join(request["text"].lower().split())
    own_run = run if (run and run["mode"] == "printer" and run["id"] == request.get("run_id")
                      and run.get("thread_id") == request.get("thread_id")) else None
    if command in MOVE_REVIEW_COMMANDS:
        if own_run and own_run["phase"] == "expired":
            return own_run, "The move preview expired. Enter a new move command."
        if not own_run or own_run["phase"] != "awaiting":
            raise ValueError("There is no matching move preview to approve or cancel.")
        if command == "cancel":
            own_run["phase"] = "cancelled"
            return own_run, "Move cancelled."
        if "raman_offset" in own_run:
            from .stereo_chat import measured_raman_offset_xy
            if own_run["raman_offset"] != measured_raman_offset_xy():
                own_run["phase"] = "cancelled"
                raise ValueError("Raman calibration changed. Preview the move again.")
        return own_run, execute_move(own_run)

    if command in STATUS_COMMANDS:
        state = printer_query({"action": "status"})["state"]
        report = state["motion_report"]
        speed = report["live_velocity"]
        if abs(speed) <= REPORT_ROUNDOFF:
            speed = 0.0
        mesh = state["bed_mesh"]
        mesh_status = (mesh["profile_name"] or "active") if mesh_active(mesh) else "off"
        return own_run, (
            f"{describe_position(report['live_position'])} · {state['webhooks']['state']} · "
            f"Homed axes {state['toolhead']['homed_axes'] or 'none'} · "
            f"Speed {speed:g} mm/s · Bed mesh {mesh_status}."
        )

    raman = parse_raman_target(command)
    if raman:
        if "question" in raman:
            return own_run, raman["question"]
        from .stereo_chat import measured_raman_offset_xy
        offset = measured_raman_offset_xy()
        target = tool_printer_xyz(raman["axes"], offset)
        command = "move " + " ".join(f"{v:.3f}" for v in target)
        if "speed_mm_s" in raman:
            request = {**request, "travel_speed_mm_s": raman["speed_mm_s"]}
    match = MOVE_COMMAND.fullmatch(HOME_MOVE if command == "move home" else command)
    if not match:
        return own_run, ("Use status, move home, preview X Y Z [SPEED], or move X Y Z [SPEED]. "
                         "Use printer mm for coordinates and mm/s for speed.")
    if run and run["phase"] == "awaiting":
        raise ValueError("Resolve the pending approval before preparing another move.")
    action, x, y, z, speed_text = match.groups()
    target = {"x": float(x), "y": float(y), "z": float(z)}
    selected = requested_travel_speed(request) if speed_text is None else None
    if selected is not None:
        plan = selected_speed_plan(target, selected)
    else:
        default = 30 if command == "move home" else DEFAULT_MOVE_SPEED
        speed = float(speed_text) if speed_text is not None else default
        plan = printer_query({"action": "absolute-preview", "target": target, "speed_mm_s": speed,
                              "clearance_path": True})["plan"]
    if not plan["targets"]:
        return own_run, f"Already at {describe_position(plan['end'])}."
    speeds = plan["step_speeds_mm_s"]
    if len(set(speeds)) == 1:
        positions = " → ".join(describe_position(xyz) for xyz in [plan["start"], *plan["targets"]])
        path = f"{positions} at {speeds[0]:g} mm/s."
    else:
        legs = [f"{describe_position(target)} at {speed:g} mm/s" for target, speed in zip(plan["targets"], speeds)]
        path = " → ".join([describe_position(plan["start"]), *legs]) + "."
    if len(plan["targets"]) == 2:
        start_z, end_z = plan["start"][2], plan["end"][2]
        if end_z > start_z:
            path = f"Raise to Z {end_z:.3f} mm, then move in X/Y. {path}"
        else:
            path = f"Move in X/Y at Z {start_z:.3f} mm, then lower to Z {end_z:.3f} mm. {path}"
    if action == "preview":
        return own_run, f"Preview. {path}"
    if raman:
        spot = [raman["axes"][a] for a in "xyz"]
        path = f"Raman target (printer Z): {describe_position(spot)}. Printer path: {path}"
    if os.environ.get("PRINTER_ALLOW_MOTION") != "1":
        return own_run, f"{path} Start the local server with PRINTER_ALLOW_MOTION=1 to enable approval."
    new_run = {"id": uuid4().hex, "mode": "printer", "phase": "awaiting", "thread_id": request.get("thread_id"),
               "expires": time.monotonic() + 120, "plan": plan, "motion": path}
    if raman:
        new_run["raman_offset"] = offset
    if "travel_speed_mm_s" in request:
        new_run["travel_speed_mm_s"] = selected if selected is not None else speed
    return new_run, f"{path} Check the entire path at the printer, then enter approve move or cancel."


def printer_query(request):
    try:
        return checked(SSHPrinter(), request)
    except (OSError, PrinterError, SafetyError) as error:
        if request["action"] == "absolute-preview" and CLEAR_MESH_HINT in error_info(error)["message"]:
            raise ActiveBedMesh("A bed mesh is active. Start a fresh move preview.") from error
        raise ValueError(printer_error_message(error)) from error


def printer_error_message(error):
    info = error_info(error)
    message = info["message"]
    if info["details"].get("stop_requested"):
        stop = "Emergency stop confirmed." if info["details"].get("stop_confirmed") else "Emergency stop requested. Check the printer display."
        return f"{message}. {stop} Inspect the head and bed before restarting the firmware and homing."
    if CLEAR_MESH_HINT in message or "requires an inactive bed mesh" in message:
        return "A bed mesh is active. Start a fresh preview to review clearing it."
    return message


def execute_move(run):
    run["phase"] = "failed"
    plan = run["plan"]
    try:
        if os.environ.get("PRINTER_ALLOW_MOTION") != "1":
            raise ValueError("Start the local server with PRINTER_ALLOW_MOTION=1 to enable motion.")
        result = run_prepared(SSHPrinter(), [], plan["speed_mm_s"], plan)
        if not same_position(result["reported_position"], plan["end"]):
            raise ValueError("The printer reported a different final position. Inspect the setup.")
    except (OSError, PrinterError, ValueError) as error:
        return f"Move could not be confirmed. {printer_error_message(error)}"
    run["phase"] = "completed"
    return f"Move complete. Printer reports {describe_position(result['reported_position'])}."
