"""A numerical rehearsal of the adaptive search. No service device, laser driver or printer."""

from . import spectra
from .hardware.laser import SIM_CONTROLLER
from .raman_focus import FocusSettings
from .raman_search import WEAK, decide, starting_point


def _virtual_reading(target, z, settings):
    from .focus_analysis import Reading

    point = [*target.target_xy, z]
    scan = spectra._synthetic_scan(settings, point)
    waves, counts = scan["wavelength_nm"], scan["counts"]
    # Synthetic 16-bit clipping model only. It does not describe the lab detector's range.
    saturated = [int(c >= 65535 or flag) for c, flag in zip(counts, scan["saturated"], strict=True)]
    columns = {"counts": [min(c, 65535) for c in counts], "saturated": saturated,
               "raman_shift_cm_inverse": [1e7 * (1 / 785 - 1 / w) for w in waves]}
    record = {"mode": "simulation", "synthetic": True, "spectrum_id": f"virtual-{z:g}",
              "saturated_pixels": sum(saturated), "settings": settings.model_dump(exclude_none=True)}
    return Reading(record, columns, z)


def rehearse(runner, targets, integration_ms, averages):
    if runner.mode != "simulation":
        raise ValueError("This offline rehearsal is available only on a simulation service.")
    if (len({t.name.casefold() for t in targets}) != len(targets)
            or len({tuple(t.target_xy) for t in targets}) != len(targets)
            or sum(len(t.verified_z_mm) for t in targets) > 99):
        raise ValueError("Use distinct names and bed positions with at most 99 candidate heights in total.")
    results = []
    for target in targets:
        seed = starting_point(runner, target)
        attempts, count = [], 0
        plan = target.power_plan
        levels = plan.levels if plan else (10, 25, 50, 100)
        budget = plan.max_scans if plan else len(levels) * len(target.verified_z_mm)
        # One synthetic level per comparison. A changed level restarts the entire virtual series.
        for power in levels:
            if budget - count < 3:
                decision.update(status="scan_limit", next_z_mm=None, direction="stop")
                break
            settings = FocusSettings(integration_ms=integration_ms, averages=averages, serial="SIM-AVS",
                                     laser={"controller_id": SIM_CONTROLLER, "power_pct": power})
            rows, order = [], []
            while True:
                decision = decide(target, seed["start_z_mm"], rows)
                z = decision["next_z_mm"]
                if z is None:
                    break
                if count >= budget:
                    decision.update(status="scan_limit", next_z_mm=None, direction="stop")
                    break
                order.append({"direction": decision["direction"], "z_mm": z})
                rows.append(_virtual_reading(target, z, settings))
                count += 1
            attempts.append({"simulated_pwm_pct": power, "visits": order, "status": decision["status"]})
            if decision["status"] not in WEAK:
                break
        result = {**seed, **decision, "attempts": attempts, "virtual_settings": settings.model_dump(),
                  "sample_scans": count, "remaining_scans": budget - count,
                  "power_source": "operator_plan" if plan else "simulation_defaults"}
        if decision["status"] == "bracketed_peak":
            result["focus_power_pct"] = settings.laser.power_pct
            # Only this exact ordered sequence is eligible for a separate, reviewed simulation replay.
            result["simulation_sweep"] = {
                "targets": [{"name": target.name, "target_xy": target.target_xy,
                             "verified_z_mm": decision["measured_z_mm"], "preserve_order": True,
                             "band_cm1": target.band_cm1}],
                "settings": result["virtual_settings"],
            }
        results.append(result)
    return {"mode": "simulation", "synthetic": True, "targets": results,
            "hardware_laser_control": False, "route_checked": False, "recorded": False,
            "limits": "Numerical rehearsal only. No device calls, stage motion, emission or lab records. "
                      "Never transfer synthetic power or measured Z to equipment. Review a simulation_sweep "
                      "with preview_raman_focus for a signed simulation run and saved graphs."}
