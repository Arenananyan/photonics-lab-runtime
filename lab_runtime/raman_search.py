"""Per-object Raman focus decisions. No device access, no implicit movement or exposure."""
from dataclasses import dataclass
from typing import Annotated, Literal

import numpy as np
from pydantic import Field, model_validator

from . import raman_sop, spectra
from .camera_targets import CaptureID
from .cycle import Step, XY
from .hardware.printer_policy import POSITION_TOLERANCE
from .lcu_sequence import Power
from .raman_focus import Band, FocusTarget, Height, Label
from .raman_height import ZObservation, estimate

Lens = Literal[4.5, 9]
WEAK = {"weak_signal", "no_resolved_peak", "peak_not_repeated"}


class PowerPlan(Step):
    """Per-object operator choices, in order. Never derived from controller traffic or a previous object."""
    start_pct: Power
    alternatives_pct: Annotated[list[Power], Field(max_length=32)] = Field(default_factory=list)
    max_scans: int = Field(default=9, ge=3, le=99, description="Total sample scans across all powers for this object.")

    @property
    def levels(self):
        return [self.start_pct, *self.alternatives_pct]

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.levels)) != len(self.levels):
            raise ValueError("Use distinct operator-selected percentages in trial order.")
        return self


class GlassReference(Step):
    """Separate blank measurements at matching heights on this slide."""
    name: Label
    target_xy: XY
    sample_run_ids: Annotated[list[CaptureID], Field(min_length=1, max_length=99)]


class SearchTarget(Step):
    name: Label
    target_xy: XY
    verified_z_mm: Annotated[list[Height], Field(min_length=3, max_length=99)] = Field(
        description="Only individually cleared absolute printer Z values in mm for this object.")
    working_distance_mm: Lens = Field(description="Fitted lens marking. Never used as printer Z.")
    actual_z_mm: Height | None = Field(default=None, description="Operator-verified starting printer Z, not a gap.")
    camera: ZObservation | None = None
    band_cm1: Band | None = None
    power_plan: PowerPlan | None = Field(default=None, description="Operator's starting percent and optional alternatives.")

    @model_validator(mode="after")
    def validate_heights(self):
        checked = FocusTarget(name=self.name, target_xy=self.target_xy,
                              verified_z_mm=self.verified_z_mm, band_cm1=self.band_cm1)
        self.verified_z_mm = sorted(checked.verified_z_mm)
        if self.actual_z_mm is None and self.camera is None:
            raise ValueError("Supply a verified absolute printer Z or a calibrated stereo observation.")
        if self.actual_z_mm is not None and self.actual_z_mm not in self.verified_z_mm:
            raise ValueError("The actual starting Z must be in this object's verified list.")
        return self


def starting_point(runner, target):
    camera = estimate(runner, target.camera, target.working_distance_mm) if target.camera else None
    result = {"camera": camera, "source": "verified_printer_z", "start_z_mm": target.actual_z_mm}
    if camera:
        if np.linalg.norm(np.subtract(camera["projected_center_xy_mm"], target.target_xy)) > 4:
            raise ValueError("Camera feature and requested bed XY disagree. Review the selected object.")
        prediction, uncertainty = camera["estimated_focus_z_mm"], camera["error_scale_mm"]
        if target.actual_z_mm is not None:
            if abs(prediction - target.actual_z_mm) > uncertainty:
                result["warning"] = "Camera and actual Z differ. Use the verified Z and check the height calibration."
        else:
            valid = target.verified_z_mm
            if not valid[0] <= prediction <= valid[-1]:
                raise ValueError("The camera estimate lies outside this object's verified heights.")
            nearest = min(valid, key=lambda z: (abs(z - prediction), -z))
            # Do not let a low-resolution estimate silently choose among several different heights.
            if any(abs(z - prediction) <= abs(nearest - prediction) + 2 * uncertainty
                   for z in valid if z != nearest):
                raise ValueError("Camera uncertainty spans multiple choices. Supply a verified starting printer Z.")
            result.update(start_z_mm=nearest, source="nearest_verified_to_stereo_estimate")
    return result


def decide(target, start, rows, glass=None):
    """Start at the anchor, measure both neighbours, then extend only on the rising side."""
    from .focus_analysis import compare

    grid = target.verified_z_mm
    zs = [row.z for row in rows]
    if start not in grid or any(z not in grid for z in zs) or len(set(zs)) != len(zs):
        raise ValueError("Use distinct measured Z values from this object's verified grid.")
    if zs and zs[0] != start:
        raise ValueError("The first recorded scan must match the selected starting printer Z.")
    result = {"name": target.name, "target_xy": target.target_xy, "measured_z_mm": zs,
              "next_z_mm": None, "direction": "stop", "local_focus_z_mm": None, "analysis": None}

    def propose(z):
        return {**result, "status": "next_measurement", "next_z_mm": z,
                "direction": "start" if not zs else "up" if z > zs[-1] else "down"}

    if glass is not None and not set(zs).issubset(glass):
        raise ValueError("Every measured sample height needs a matched glass measurement.")
    if any(row.clipped for row in rows) or (glass and any(glass[z].clipped for z in zs)):
        return {**result, "status": "saturated_series"}
    if len(zs) < 3:
        i = grid.index(start)
        first = max(0, min(i - 1, len(grid) - 3))
        initial = sorted(grid[first:first + 3], key=lambda z: (abs(grid.index(z) - i), -z))
        return propose(next(z for z in initial if z not in zs))
    band = target.band_cm1
    if len(rows) > 3:
        # Lock the comparison to the initial resolved feature. Do not follow a different
        # peak that becomes brighter as the probe moves toward the substrate.
        initial = compare(target.name, rows[:3], band=band, glass=glass)
        if initial["status"] not in ("bracketed_peak", "best_at_limit"):
            return {**result, "status": initial["status"], "analysis": initial}
        feature = initial["feature_cm1"]
        radius = float(2 * np.median(np.diff(rows[0].axis)))
        lo, hi = band or (rows[0].axis[0], rows[0].axis[-1])
        band = [max(float(lo), feature - radius), min(float(hi), feature + radius)]
    evidence = compare(target.name, rows, band=band, glass=glass)
    result["analysis"] = evidence
    if evidence["status"] not in ("best_at_limit", "bracketed_peak"):
        return {**result, "status": evidence["status"]}
    best = evidence["best_measured_z_mm"]
    i = grid.index(best)
    for j in (i + 1, i - 1):
        if 0 <= j < len(grid) and grid[j] not in zs:
            evidence["recommended_z_mm"] = None
            return propose(grid[j])
    if i == 0 or i == len(grid) - 1:
        return {**result, "status": "verified_limit", "trend": "up" if i else "down"}
    return {**result, "status": "bracketed_peak", "local_focus_z_mm": best}


@dataclass(frozen=True)
class _Setup:
    dark_id: str
    reference: dict
    calibration: str
    settings: dict


def _sample(runner, target, run_id):
    """Read both journal-bound artifacts and check the signed pose and observed illumination."""
    from .focus_analysis import Reading
    run = runner.store.get(run_id)
    plan = run.get("plan") or {}
    sop = plan.get("raman_sop") or {}
    point = sop.get("focus_point") or {}
    if (run.get("chat_deleted") or run["status"] != "completed" or run["mode"] != runner.mode
            or run.get("uncertain") or run.get("ticket") or run.get("protocol") != "spectrum"
            or sop.get("role") != "sample" or sop.get("holder") != "stage" or not raman_sop.approved(run)
            or len(run["observations"]) != 1 or point.get("name") != target.name
            or point.get("target_xy") != target.target_xy or sop.get("working_distance_mm") != target.working_distance_mm):
        raise ValueError("Use completed, approved stage samples for this object and fitted lens.")
    raman_sop.check_version(plan)
    raw, columns = spectra.read_record(runner.root, run)
    z = point["z_mm"]
    expected = [*target.target_xy, z]
    before, after = raw.get("pose_before") or {}, raw.get("pose_after") or {}
    if (raw.get("raman_role") != "sample" or raw.get("synthetic") != (runner.mode == "simulation")
            or raw.get("focus_point") != point or raw.get("settings") != plan["settings"]
            or raw.get("tool_target") != expected or plan.get("tool_target") != expected
            or raw.get("calibration_revision") != plan.get("calibration_revision")
            or not plan.get("calibration_revision") or before.get("motion_time") is None
            or not np.allclose(before.get("capture_pose", []), (plan.get("laser_pose") or {}).get("capture_pose", []),
                               atol=POSITION_TOLERANCE, rtol=0)
            or before.get("motion_time") != (plan.get("laser_pose") or {}).get("motion_time")
            or before.get("motion_time") != after.get("motion_time")
            or any(len(pose.get("capture_pose", [])) != 3 or abs(pose["capture_pose"][2] - z) > POSITION_TOLERANCE
                   for pose in (before, after))
            or not np.allclose(before["capture_pose"], after["capture_pose"], atol=POSITION_TOLERANCE, rtol=0)):
        raise ValueError("Missing or inconsistent stationary position, settings or Raman offset evidence.")
    report = run.get("raman_closeout") or {}
    if runner.mode == "hardware" and (report.get("spectrum_id") != raw["spectrum_id"]
            or report.get("revision") != run["revision"] or report.get("operator_reports_emission_off") is not True
            or report.get("illumination_during_scan") != "observed"):
        raise ValueError("A local operator must report observed illumination and confirm shutdown for each scan.")
    requested = point.get("requested_power_pct")
    if runner.mode == "simulation" and raw.get("simulated_focus_power_pct") != requested:
        raise ValueError("The simulated focus setting differs from its recorded request.")
    if requested is not None and runner.mode == "hardware" and (
            report.get("power_confirmed") is not True or report.get("observed_power_pct") != requested
            or report.get("requested_power_pct") != requested):
        raise ValueError("Missing or mismatched operator power confirmation. Exclude this spectrum from focus search.")
    if not raw["saturated_pixels"] and not any(columns["saturated"]):
        if raw.get("reference") != sop["reference"] or raw.get("dark_run_id") != sop["dark_run_id"]:
            raise ValueError("Focus samples require their original matched shielded dark.")
        _, columns = spectra.read_record(runner.root, run, corrected=True)
    setting = ("requested_power_pct", requested) if requested is not None else ("lcu_slider", point["lcu_slider"])
    setup = _Setup(sop["dark_run_id"], sop["reference"], plan["calibration_revision"], raw["settings"])
    return Reading(raw, columns, z), setup, setting, report.get("end_session", False), run["created_at"]


def _series(runner, target, sample_run_ids):
    """Separate trials when the recorded power changes. All other settings must remain fixed."""
    power = target.power_plan
    if len(set(sample_run_ids)) != len(sample_run_ids) or (power and len(sample_run_ids) > power.max_scans):
        raise ValueError("Use distinct sample scans within this object's scan budget.")
    series, recipe, previous_time, ended = {}, None, None, False
    for rid in sample_run_ids:
        row, setup, setting, closed, when = _sample(runner, target, rid)
        if (ended or (previous_time is not None and previous_time > when) or (recipe and setup != recipe)
                or (series and not power and setting not in series)):
            raise ValueError("Use chronological scans from one session with the same dark, offset, LCU and detector settings.")
        if power and (not series or setting != next(reversed(series))) and (
                len(series) >= len(power.levels) or setting != ("requested_power_pct", power.levels[len(series)])):
            raise ValueError("The recorded setting does not match the operator's per-object power plan.")
        series.setdefault(setting, []).append(row)
        recipe, previous_time, ended = setup, when, closed
    if not series:
        setting = ("requested_power_pct", power.start_pct) if power else None
        series[setting] = []
    return series, recipe, ended


def _blanks(runner, target, blank, recipe, series):
    if (blank.name.casefold() == target.name.casefold()
            or np.allclose(blank.target_xy, target.target_xy, atol=POSITION_TOLERANCE, rtol=0)):
        raise ValueError("The glass needs a separate name and bed location.")
    location = target.model_copy(update={"name": blank.name, "target_xy": blank.target_xy})
    allowed = ({("requested_power_pct", p) for p in target.power_plan.levels}
               if target.power_plan else set(series) - {None})
    blanks = {}
    for rid in blank.sample_run_ids:
        row, setup, setting, _, _ = _sample(runner, location, rid)
        recipe = recipe or setup
        allowed = allowed or {setting}
        glass = blanks.setdefault(setting, {})
        if setup != recipe or setting not in allowed or row.z in glass or row.z not in target.verified_z_mm:
            raise ValueError("Use one matched glass scan per verified Z with the same dark and settings.")
        glass[row.z] = row
    return blanks


def plan_next(runner, target, sample_run_ids, blank=None):
    seed = starting_point(runner, target)
    power = target.power_plan
    series, recipe, ended = _series(runner, target, sample_run_ids)
    blanks = _blanks(runner, target, blank, recipe, series) if blank else {}
    if None in series and blanks:
        series[next(iter(blanks))] = series.pop(None)
    attempts = []
    for i, (setting, rows) in enumerate(series.items()):
        glass = blanks.get(setting, {}) if blank else None
        decision = decide(target, seed["start_z_mm"], rows, glass)
        if i < len(series) - 1 and decision["status"] not in WEAK:
            raise ValueError("Do not advance power after an incomplete, saturated or resolved focus comparison.")
        if power and rows:
            attempts.append({"power_pct": power.levels[i], "measured_z_mm": decision["measured_z_mm"],
                             "status": decision["status"]})
    if decision["analysis"] and not blank:
        decision["analysis"]["correction"] = "matched_shielded_dark"
    if power:
        remaining = power.max_scans - len(sample_run_ids)
        if decision["status"] in WEAK and len(series) < len(power.levels):
            if remaining >= 3:
                setting = ("requested_power_pct", power.levels[len(series)])
                decision.update(status="review_power_change", next_z_mm=seed["start_z_mm"], direction="restart")
            else:
                decision.update(status="scan_limit")
        elif decision["next_z_mm"] is not None and not remaining:
            decision.update(status="scan_limit", next_z_mm=None, direction="stop")
        decision.update(attempts=attempts, remaining_scans=remaining, power_plan=power.model_dump())
    elif not recipe and runner.mode == "hardware":
        decision.update(status="operator_power_required", next_z_mm=None, direction="stop")
    if decision["next_z_mm"] is not None and recipe:
        if ended or runner.store.get(recipe.dark_id).get("raman_session_ended"):
            decision.update(status="session_ended", next_z_mm=None, direction="stop")
        else:
            raman_sop.reference(runner, {"dark_run_id": recipe.dark_id, "reference": recipe.reference,
                                "holder": "stage", "working_distance_mm": target.working_distance_mm}, recipe.settings)
    out = {**seed, **decision, "mode": runner.mode, "synthetic": runner.mode == "simulation",
           "sample_run_ids": sample_run_ids, "glass_run_ids": blank.sample_run_ids if blank else [],
           "hardware_laser_control": False, "route_checked": False, "can_move": False,
           "illumination_evidence": "synthetic" if runner.mode == "simulation" else "operator_report_only",
           "next": "Stop. Review the quality flags. No automatic movement, illumination or range extension."}
    if decision["next_z_mm"] is not None:
        z = decision["next_z_mm"]
        out["target_xyz"] = [*target.target_xy, z]
        out["needs_matching_glass_at_next_z"] = bool(blank) and z not in blanks.get(setting, {})
        out["next"] = ("Advisory only. For an explicitly requested supervised run verify emission off locally, "
                       "review preview_raman_position with current speeds, then verify focus and clearance. "
                       "Use preview_spectrum with a matched dark and focus_point. Verify shutdown before continuing.")
        point = {"name": target.name, "target_xy": target.target_xy, "z_mm": z}
        if setting:
            point[setting[0]] = setting[1]
            out["next_focus_point"] = point
            if setting[0] == "requested_power_pct":
                out["next_power_pct"] = setting[1]
                out["power_applied"] = False
        if decision["status"] == "review_power_change":
            out["next"] = ("Weak or unrepeated signal. Stop for operator review of the sample and setup. "
                           "If confirmed, restart at the anchor with the next operator-selected setting. "
                           "Keep emission off for motion. Each new scan requires a separate reviewed preview.")
        if recipe and not out["needs_matching_glass_at_next_z"]:
            out["sample_preview"] = {**recipe.settings, "raman": {
                "role": "sample", "holder": "stage", "working_distance_mm": target.working_distance_mm,
                "dark_run_id": recipe.dark_id, "focus_point": point}}
    elif decision["local_focus_z_mm"] is not None:
        out["next"] = "Review the local measured peak and verify the selected spectral feature belongs to the object."
        if power:
            out["focus_power_pct"] = setting[1]
    elif decision["status"] == "operator_power_required":
        out["next"] = "Ask the operator for power_plan.start_pct and any permitted alternatives for this object."
    return out
