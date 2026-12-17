"""Position a calibrated pump outlet over a detected slide without operating the pump."""
from . import dry_run
from .experimenter import ROOT, vector
from .printer_chat import printer_query
from .stereo_chat import require_capture_target
from printer_policy import travel_limits


PUMP_GLASS_MOVE = "preview pump head over glass"
PROJECT_OFFSETS = ROOT / "profiles" / "tool-offsets.raman-20261205.json"


def reach_limits():
    state = printer_query({"action": "status"}).get("state")
    limits = travel_limits(state)
    return {"x": limits["x"], "y": limits["y"]}


def attach_reach_map(result):
    projections = result.pop("bed_to_image", None)
    if projections is None:
        return
    try:
        limits = reach_limits()
    except (ValueError, OSError) as error:
        # An offline printer should not discard the optical measurement.
        result["pump_reach_error"] = str(error)
        return
    result["pump_reach_map"] = {
        "bed_to_image": projections,
        "toolhead_bounds_mm": limits,
        "bed_bounds_mm": {axis: list(dry_run.REGISTERED_XY) for axis in "xy"},
        "pump_head_offsets_xy_mm": result["pump_head_offsets_xy_mm"],
    }


def saved_tip(profiles, channel):
    tool = f"pump_{channel}"
    if profiles.get(tool) is None:
        return None
    offset, _ = dry_run.tool_offset(tool, profiles=profiles)
    return tuple(offset)


def calibration_info():
    baselines = {}
    result = {"pump_head_offsets_xy_mm": {}}
    try:
        profiles = dry_run.read_tool_profiles(fallback=PROJECT_OFFSETS)
    except ValueError as error:
        result["pump_calibration_error"] = str(error)
        return result, None
    errors = {}
    for channel in dry_run.pump_driver.CHANNELS:
        try:
            offset = saved_tip(profiles, channel)
        except ValueError as error:
            errors[str(channel)] = f"Pump {channel}: {error}"
            continue
        if offset is not None:
            baselines[channel] = offset
    result["pump_head_offsets_xy_mm"] = {str(ch): list(offset[:2]) for ch, offset in baselines.items()}
    if errors:
        result["pump_channel_calibration_errors"] = errors
    return result, baselines


def attach_calibrations(pair, result):
    info, baselines = calibration_info()
    result.update(info)
    result["pump_glass_target_available"] = False
    if pair is None or baselines is None:
        return
    try:
        for observation in (pair["before"], pair.get("after", {})):
            require_capture_target(observation, dry_run.CAMERA_POSE)
    except ValueError as error:
        result["pump_capture_pose_error"] = str(error)
        return
    pair["pump_tip_baselines"] = baselines
    result["pump_glass_target_available"] = True


def current_calibration(pair, channel):
    if type(channel) is not int or channel not in dry_run.pump_driver.CHANNELS:
        raise ValueError("Choose pump 1, 2, 3 or 4 for the glass approach.")
    baseline = saved_tip(dry_run.read_tool_profiles(fallback=PROJECT_OFFSETS), channel)
    if "pump_tip_baselines" not in pair or pair["pump_tip_baselines"].get(channel) != baseline:
        raise ValueError(f"Pump {channel} calibration changed. Detect the glass again.")
    return baseline


def prepare(stereo, request):
    pair = stereo.current_glass_target(request, capture_target=dry_run.CAMERA_POSE)
    revision = request.get("detection_revision")
    if type(revision) is not int or revision != pair["reference_version"]:
        raise ValueError("Glass detection changed. Use the current slide detection.")
    if "drop_id" in request:
        raise ValueError("The pump head approach uses the detected slide center.")
    if request.get("clearance_confirmed") is not True:
        raise ValueError("Confirm the slide registration and a clear path for the selected pump head.")
    channel = request.get("pump_channel")
    baseline = current_calibration(pair, channel)
    if "pump_tip_offset_xy_mm" in request:
        offset = tuple(vector(request["pump_tip_offset_xy_mm"], 2))
    elif baseline is not None:
        offset = baseline[:2]
    else:
        raise ValueError(f"Enter the measured XY shift for pump {channel} or calibrate its tip in the local profile.")
    x, y = (center - shift for center, shift in zip(pair["glass_xy"], offset))
    z = request.get("working_z_mm")
    if z is None:
        z = pair["before"]["capture_pose"][2]
    else:
        z, = vector([z], 1)
    return (f"move {x:.3f} {y:.3f} {z:.3f}",
            {"glass_pump_channel": channel, "pump_tip_offset_xy_mm": offset, "saved_pump_tip": baseline})


def verify_approval(pair, run, request):
    channel = run["glass_pump_channel"]
    if current_calibration(pair, channel) != run["saved_pump_tip"]:
        raise ValueError(f"Pump {channel} calibration changed. Preview the approach again.")
    if "pump_channel" in request and (type(request["pump_channel"]) is not int or request["pump_channel"] != channel):
        raise ValueError("The selected pump differs from the preview. Preview the approach again.")
    if "pump_tip_offset_xy_mm" in request and tuple(vector(request["pump_tip_offset_xy_mm"], 2)) != run["pump_tip_offset_xy_mm"]:
        raise ValueError("The pump shift differs from the preview. Preview the approach again.")
