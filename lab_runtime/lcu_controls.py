"""Stateless LCU control rehearsal. No serial transport or device references."""

from math import fsum
from typing import Annotated, Literal

from pydantic import Field

from .cycle import Step
from .lcu_sequence import Power, simulated_loss


class SetPower(Step):
    action: Literal["set_power"]
    power_pct: Power


class SwitchOn(Step):
    action: Literal["on"]
    duration_ms: float = Field(ge=0.01, le=60000, description="Duration in the simulation only.")


class SwitchOff(Step):
    action: Literal["off"]


class Disconnect(Step):
    """End the rehearsal with loss of communication during the last interval."""
    action: Literal["disconnect"]


Control = Annotated[SetPower | SwitchOn | SwitchOff | Disconnect, Field(discriminator="action")]
Controls = Annotated[list[Control], Field(min_length=1, max_length=300)]


class PanelSample(Step):
    """A virtual panel observation at a video time, never an instruction for equipment."""
    at_ms: int = Field(ge=0, le=86_400_000, description="Time in the video or virtual timeline, in ms.")
    toggle: Literal["on", "off"]
    slider_index: int = Field(ge=25, le=255, description="Estimated GUI scale position, not percent or mW.")


PanelSamples = Annotated[list[PanelSample], Field(min_length=1, max_length=240)]


def simulate_signals(samples: PanelSamples) -> dict:
    """Estimate one numeric signal level per panel observation without consulting a capture."""
    series = []
    for index, sample in enumerate(samples, 1):
        if series and sample.at_ms <= series[-1]["at_ms"]:
            raise ValueError("Panel observations must have distinct, increasing times.")
        series.append({"sample": index, **sample.model_dump(),
                       "model_index": sample.slider_index if sample.toggle == "on" else 0})
    return {
        "mode": "simulation", "synthetic": True, "model": "virtual_panel",
        "unit": "display index", "samples": series, "commands_sent": 0, "serial_port_opened": False,
        "hardware_control_available": False, "emission": "unknown", "power_pct": None,
        "can_request_approval": False,
        "note": "One estimated level per observation. No packets, optical power or hardware state. "
                "Samples are independent and no state is retained after this call.",
    }


def score_signals(prediction, capture):
    """Score predictions against the final observed value of each aligned read, not whole packets."""
    samples = prediction["samples"]
    if len(samples) != len(capture.reads):
        raise ValueError("Supply exactly one panel observation per saved read in order. "
                         f"This comparison contains {len(capture.reads)} reads.")
    errors = []
    mixed = []
    for sample, (_, values) in zip(samples, capture.reads, strict=True):
        if len(set(values)) > 1:
            mixed.append(sample["sample"])
        errors.append(abs(sample["model_index"] - values[-1]))
    return {
        "basis": "Last value per read, paired in supplied order. No packet timing or power calibration.",
        "reads": len(errors), "exact": errors.count(0), "within_one": sum(e <= 1 for e in errors),
        "mean_absolute_error": round(sum(errors) / len(errors), 3), "max_absolute_error": max(errors),
        "outside_one": [i for i, e in enumerate(errors, 1) if e > 1],
        "mixed_reads": mixed, "capture_end": capture.end,
    }


def rehearse(steps: Controls) -> dict:
    """Check one explicit program without creating a run or carrying state between calls."""
    power = None
    active = False
    timeline = []
    durations = []
    powers = []
    result = {
        "mode": "simulation", "synthetic": True, "hardware_control_available": False,
        "serial_port_opened": False, "commands_sent": 0, "beam_off_verified": False,
        "emission": "unknown", "interlock": "unknown", "can_request_approval": False, "timeline": timeline,
    }
    for index, step in enumerate(steps, 1):
        if isinstance(step, Disconnect):
            if not active or index != len(steps):
                raise ValueError("Only use disconnect as the last step during a simulated on interval.")
            timeline.append({"step": index, "action": step.action, "setpoint_pct": power,
                             "simulated_output_pct": None, "duration_ms": None})
            return {**result, **simulated_loss(power), "status": "interrupted", "stop_reason": "simulated_usb_loss",
                    "simulated_final_state": "unknown", "simulated_on_ms": None,
                    "message": "Simulated USB loss before off. Output may persist. No run created."}
        if isinstance(step, SwitchOff):
            active = False
        elif active:
            raise ValueError(f"Step {index}: insert off before changing power or starting another interval.")
        elif isinstance(step, SetPower):
            power = step.power_pct
        elif isinstance(step, SwitchOn):
            if power is None:
                raise ValueError(f"Step {index}: set_power is required before on in the same rehearsal.")
            if len(durations) >= 100:
                raise ValueError("Use at most 100 simulated intervals per rehearsal.")
            powers.append(power)
            durations.append(step.duration_ms)
            active = True
        else:
            raise ValueError("Unknown simulated LCU action.")
        timeline.append({"step": index, "action": step.action, "setpoint_pct": power,
                         "simulated_output_pct": power if active else 0,
                         "duration_ms": step.duration_ms if active else 0})
    if active:
        # End of input, including a lost connection, is never an off event.
        raise ValueError("Missing final off. Include off explicitly after the last simulated on.")

    result.update(status="rehearsed", simulated_on_ms=fsum(durations), simulated_final_state="off",
                  message="Offline rehearsal only. No run created. Physical emission and power remain unknown.")
    # Only a uniform interval can be represented by one existing stationary scan sequence.
    if durations and len(set(durations)) == 1:
        result["simulation_preview"] = {"tool": "preview_lcu_sequence",
                                        "arguments": {"powers_pct": powers, "integration_ms": durations[0],
                                                      "averages": 1}}
    return result
