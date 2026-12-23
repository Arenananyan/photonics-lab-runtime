"""Reviewed stationary LCU sequences. Nothing in this module can open a device."""

import math
from typing import Annotated

from pydantic import Field, model_validator

from .cycle import SpectrumSettings, Step
from .hardware.laser import SIM_CONTROLLER, UNAVAILABLE

Power = Annotated[int, Field(strict=True, ge=10, le=100)]
Powers = Annotated[list[Power], Field(min_length=1, max_length=100)]
PeakTarget = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
LossScan = Annotated[int, Field(strict=True, ge=1, le=100,
                                description="Simulate a USB disconnect during this 1-based scan only.")]


class LcuSequence(Step):
    """A finite list of simulated PWM settings. Each entry authorizes at most one scan."""

    powers_pct: Powers
    stop_at_counts: PeakTarget | None = None
    simulate_usb_loss_at_scan: LossScan | None = None

    @model_validator(mode="after")
    def check_loss_scan(self):
        if self.simulate_usb_loss_at_scan and self.simulate_usb_loss_at_scan > len(self.powers_pct):
            raise ValueError("Select a USB loss scan within the reviewed sequence.")
        return self

    def loses_link(self, leg):
        return self.simulate_usb_loss_at_scan is not None and leg == leg_name(self.simulate_usb_loss_at_scan - 1)

    @classmethod
    def bind(cls, mode, request, sequence):
        if mode != "simulation":
            raise ValueError(UNAVAILABLE)
        program = cls.model_validate(sequence)
        base = SpectrumSettings.model_validate(request)
        if (not base.laser or base.laser.controller_id != SIM_CONTROLLER
                or base.laser.power_pct != program.powers_pct[0]):
            raise ValueError("An LCU sequence requires the matching first simulated 785 nm exposure.")
        return program.model_dump(exclude_none=True)

    def reading(self, settings, leg):
        # Never use a caller-supplied power or an unchecked leg as a file name.
        for index, power in enumerate(self.powers_pct):
            if leg == leg_name(index):
                return {**settings, "laser": {**settings["laser"], "power_pct": power}}
        raise ValueError("No such exposure in the reviewed LCU sequence.")

    def review(self, settings, language):
        powers = " → ".join(f"{p}%" for p in self.powers_pct)
        duration = settings["integration_ms"] * settings["averages"]
        total = duration * len(self.powers_pct)
        hy = language == "hy"
        lines = [f"LCU սիմուլյացիա · PWM {powers}" if hy else f"SIMULATED LCU · PWM {powers}"]
        if loss := self.simulate_usb_loss_at_scan:
            # The nominal acquisition time cannot bound a retained output.
            power = self.powers_pct[loss - 1]
            lines.extend([
                f"Նախատեսված է {duration:g} մվ յուրաքանչյուր չափման համար։ Դադար՝ հագեցման դեպքում։",
                f"USB կապի կորստի սիմուլյացիա՝ չափում {loss} ({power}%)։",
                "Եթե հասնենք այդ չափմանը, այն չի պահպանվի, և շարքը կդադարի։ Ճառագայթման վիճակն անհայտ է։",
            ] if hy else [
                f"Planned acquisition time per scan is {duration:g} ms. Stop on saturation.",
                f"Simulate USB loss during scan {loss} ({power}%) if reached, before off.",
                "Discard the interrupted reading and stop the sequence. Output may persist for an unknown duration.",
            ])
        else:
            lines.extend([
                f"Անջատված → հզորություն → միացված {duration:g} մվ → անջատված ամեն չափումից հետո։",
                f"Առավելագույնը {total:g} մվ։ Դադար՝ հագեցման դեպքում։",
            ] if hy else [
                f"Each scan follows off → set power → on for {duration:g} ms → off.",
                f"At most {total:g} ms in total. Stop on saturation.",
            ])
        if self.stop_at_counts is not None:
            lines.append(f"Դադար, երբ առավելագույն ազդանշանը ≥ {self.stop_at_counts}։" if hy else
                         f"Also stop at a peak of {self.stop_at_counts} counts or higher.")
        return "\n".join(lines)


def leg_name(index):
    return f"lcu_{index + 1}"


def next_leg(run):
    index = len(run["observations"])
    if index >= len(run["plan"]["lcu_sequence"]["powers_pct"]):
        raise ValueError("The approved LCU sequence is complete.")
    return leg_name(index)


def simulated_loss(power):
    """A disconnected host has no evidence of shutdown or a bound on output duration."""
    return {"last_requested_pwm_pct": power, "beam_off_verified": False,
            "output_may_persist": True, "emission_duration_bounded": False}


def record_scan(run, reply, now):
    """Advance one ticket at a time. Stop criteria can truncate but never extend a review."""
    plan = run["plan"]
    sequence = LcuSequence.model_validate(plan["lcu_sequence"])
    leg = next_leg(run)
    expected = sequence.reading(plan["settings"], leg)
    if sequence.loses_link(leg):
        if (run["mode"] != "simulation" or reply.get("synthetic") is not True
                or reply.get("simulated_usb_loss") is not True or reply.get("settings") != expected
                or reply.get("leg") != leg or "spectrum_id" in reply):
            raise ValueError("Expected the reviewed simulated USB interruption. Sequence stopped.")
        scans = run["observations"]
        report = sequence_report(sequence.powers_pct, scans, "simulated_usb_loss", "unknown")
        report.update(**simulated_loss(expected["laser"]["power_pct"]), interrupted_scan=len(scans) + 1,
                      summary=f"Simulated USB loss at scan {len(scans) + 1}. Output may persist. "
                              "Beam state unknown. No further scans.")
        return {"status": "stopped", "next_due": None, "report": report}, report
    evidence = reply.get("laser_exposure") or {}
    if (run["mode"] != "simulation" or reply.get("synthetic") is not True or reply.get("simulated_usb_loss")
            or reply.get("settings") != expected or evidence.get("synthetic") is not True
            or evidence.get("controller_id") != SIM_CONTROLLER
            or evidence.get("power_pct") != expected["laser"]["power_pct"]
            or evidence.get("duration_ms") != expected["integration_ms"] * expected["averages"]
            or evidence.get("final_state") != "simulated_off"):
        raise ValueError("LCU scan or off state differs from the approved simulation. Sequence stopped.")
    peak = reply["max_count_sample"]["counts"]
    if not math.isfinite(peak):
        raise ValueError("Invalid detector result. Sequence stopped.")
    reading = {**reply, "leg": leg}
    scans = [*run["observations"], reading]
    if reading["saturated_pixels"]:
        reason = "saturated"
    elif sequence.stop_at_counts is not None and peak >= sequence.stop_at_counts:
        reason = "target_reached"
    elif len(scans) == len(sequence.powers_pct):
        reason = "sequence_complete"
    else:
        return {"observations": scans, "next_due": now}, reading
    report = sequence_report(sequence.powers_pct, scans, reason, evidence["final_state"])
    return {"observations": scans, "status": "completed", "next_due": None, "report": report}, reading


def sequence_report(powers, scans, reason, final_state):
    """Summarize completed readings only, including a partial sequence after a stop."""
    state = {"simulated_off": "off", "pending": "shutdown pending"}.get(final_state, "state unknown")
    return {
        "mode": "simulation", "synthetic": True, "stop_reason": reason,
        "summary": f"Simulated LCU {state} after {len(scans)} of {len(powers)} readings.",
        "final_state": final_state,
        "scans": [{"spectrum_id": scan["spectrum_id"], "power_pct": scan["laser_exposure"]["power_pct"],
                   "peak_counts": scan["max_count_sample"]["counts"], "quality": scan["quality"],
                   "duration_ms": scan["laser_exposure"]["duration_ms"], "artifact": scan["csv"]}
                  for scan in scans],
    }
