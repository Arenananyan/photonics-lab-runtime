"""A signed positioning route, plus independent, stationary Raman acquisitions."""

from typing import Annotated

from pydantic import Field, model_validator

from .cycle import LaserExposure, SpectrumSettings, Step, XY
from .hardware.laser import Laser
from .hardware.printer_policy import POSITION_TOLERANCE

Height = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Band = Annotated[list[Height], Field(min_length=2, max_length=2)]
Label = Annotated[str, Field(min_length=1, max_length=48, pattern=r"^[\p{L}\p{N}][\p{L}\p{N} _.-]*$")]


class FocusTarget(Step):
    name: Label
    target_xy: XY = Field(description="Raman spot X/Y on the bed in mm, before applying the probe offset.")
    verified_z_mm: Annotated[list[Height], Field(min_length=3, max_length=99)] = Field(
        description="Individually cleared absolute printer Z coordinates. Never lens gaps or inferred heights.")
    band_cm1: Band | None = Field(default=None, description="Optional sample-specific Raman shift interval in cm^-1.")
    preserve_order: bool = Field(default=False, description="Keep an explicit reviewed simulation search order.")

    @model_validator(mode="after")
    def distinct_heights(self):
        heights = sorted(self.verified_z_mm, reverse=True)
        if any(abs(round(v, 3) - v) > 1e-9 for v in heights):
            raise ValueError("Enter absolute printer Z heights with at most three decimal places.")
        if any(a - b <= 2 * POSITION_TOLERANCE for a, b in zip(heights, heights[1:])):
            raise ValueError("Z heights must be distinct at the printer's position tolerance.")
        if not self.preserve_order:
            self.verified_z_mm = heights
        if self.band_cm1 and self.band_cm1[0] >= self.band_cm1[1]:
            raise ValueError("Choose an increasing Raman shift interval.")
        return self


class FocusSettings(SpectrumSettings):
    excitation_nm: float = Field(default=785, ge=785, le=785)
    laser: LaserExposure


class FocusSweep(Step):
    targets: Annotated[list[FocusTarget], Field(min_length=1, max_length=33)]
    settings: FocusSettings
    glass_reference: Label | None = Field(default=None, description="Name of a separate, verified blank glass target.")

    @model_validator(mode="after")
    def matched(self):
        if len({t.name.casefold() for t in self.targets}) != len(self.targets):
            raise ValueError("Give each target a unique name.")
        if len({tuple(round(x, 3) for x in t.target_xy) for t in self.targets}) != len(self.targets):
            raise ValueError("Each object needs a different bed location.")
        if sum(len(t.verified_z_mm) for t in self.targets) > 99:
            raise ValueError("Use at most 99 scans so the final step can return home.")
        if self.glass_reference is not None:
            blank = next((t for t in self.targets if t.name == self.glass_reference), None)
            if not blank or len(self.targets) < 2:
                raise ValueError("Include both a separate glass reference target and a sample.")
            if any(not set(t.verified_z_mm) <= set(blank.verified_z_mm) for t in self.targets):
                raise ValueError("Measure the blank glass at every sample Z.")
        return self

    def validate_mode(self, mode):
        Laser.require_supported(mode, self.settings.model_dump(exclude_none=True))

    def moves(self):
        return [{"action": "move", "tool": "raman", "target_xyz": [*t.target_xy, z]}
                for t in self.targets for z in t.verified_z_mm] + [{"action": "home"}]


def target_at(focus, step_index):
    for t in focus["targets"]:
        if 0 <= step_index < len(t["verified_z_mm"]):
            return t
        step_index -= len(t["verified_z_mm"])
    raise ValueError("No focus target for this step.")


def perform(runner, run, stage):
    """Advance a single approved action. The motion tool never acquires a spectrum."""
    plan, index = run["plan"], run["cycle_index"]
    route, focus = plan["routes"][index], plan["focus"]
    Laser.require_supported(runner.mode, focus["settings"])
    params = {"run_id": run["id"], "generation": run["ticket"]["generation"]}
    result = {"next_due": runner.clock()}
    if stage == "cycle_move":
        reply = runner.devices.call("move", {**params, "plan": plan, "leg": route["leg"]})
        if route["action"] == "home":
            return {"stage": "focus_report", "next_due": runner.clock()}, reply
        if route["action"] == "lift":
            return {**result, "cycle_index": index + 1}, reply
        shot = runner.devices.call("preview", {"purpose": "spectrum", "run_id": run["id"],
                                              "focus_plan": plan, "focus_index": index})
        if shot["blockers"] or shot["settings"] != focus["settings"]:
            return {"status": "blocked", "next_due": None, "uncertain": "focus_detector",
                    "question": "Detector unavailable or changed. Keep laser off and inspect before releasing."}, reply
        result.update(stage="acquire_spectrum", focus_scan=shot)
        return result, reply
    if stage != "acquire_spectrum" or route["action"] != "move":
        raise ValueError("Invalid focus acquisition stage.")
    shot = run["focus_scan"]
    if (shot["focus_parent"] != plan["device_proof"] or shot["focus_leg"] != route["leg"]
            or shot["settings"] != focus["settings"]):
        raise ValueError("Stationary detector preview differs from the approved focus route.")
    reply = runner.devices.call("acquire_spectrum", {**params, "plan": shot, "leg": "stationary"})
    target = target_at(focus, route["step_index"])
    obs = {**reply, "leg": route["leg"], "target_name": target["name"], "tool_target": route["tool_target"]}
    result.update(observations=[*run["observations"], obs], focus_scan=None, stage="cycle_move", cycle_index=index + 1)
    return result, obs
