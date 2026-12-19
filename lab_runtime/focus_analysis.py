"""Compare one common spectral feature at registered, measured heights. Never command motion."""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter
from scipy.signal import find_peaks

from .hardware.printer_policy import POSITION_TOLERANCE
from .spectra import read_record

MIN_SNR = 5.0
MIN_SEPARATION = .10


@dataclass
class Reading:
    record: dict
    columns: dict
    z: float | None = None

    @property
    def clipped(self):
        return self.record["saturated_pixels"] != 0 or any(self.columns["saturated"])

    @property
    def axis(self):
        return np.asarray(self.columns["raman_shift_cm_inverse"], dtype=float)

    @property
    def counts(self):
        return np.asarray(self.columns["counts"], dtype=float)


def validate_match(first, other, *, background=False):
    """All compared curves must have the same detector, acquisition recipe and calibrated grid."""
    a, b = first.record, other.record
    sa, sb = a["settings"], b["settings"]
    common = ("serial", "excitation_nm", "averages", "integration_ms")
    if (not sa.get("serial") or sa.get("excitation_nm") != 785 or a["mode"] != b["mode"]
            or a["synthetic"] != b["synthetic"] or any(sa.get(k) != sb.get(k) for k in common)
            or (not background and sa.get("laser") != sb.get("laser"))):
        raise ValueError("Use the same mode, detector, excitation, integration, averaging and exposure settings.")
    if background and (other.clipped or sb.get("laser") or b.get("laser_exposure")):
        raise ValueError("The background must be unsaturated and recorded without a laser command.")
    if "raman_shift_cm_inverse" not in first.columns or "raman_shift_cm_inverse" not in other.columns:
        raise ValueError("The recorded Raman axis is required.")
    axis = other.axis
    if (len(axis) < 32 or not np.all(np.isfinite(axis)) or np.any(np.diff(axis) <= 0)
            or len(axis) != len(other.counts) or not np.all(np.isfinite(other.counts))
            or len(first.axis) != len(axis) or not np.allclose(first.axis, axis, rtol=0, atol=1e-5)):
        raise ValueError("Spectral samples need the same finite, increasing Raman shift grid.")


def _noise(y):
    # Robust Gaussian-equivalent noise in detector counts, with a one-count floor.
    d = np.diff(y, n=2)
    return max(1.0, float(np.median(np.abs(d - np.median(d))) / (.67448975 * np.sqrt(6))))


def _feature(axis, curves, band):
    """Select the same resolved feature for all Z values, suppressing isolated pixel spikes."""
    template = np.median([trace / noise for trace, noise in curves.values()], axis=0)
    # Broad baseline and slope are estimated from fixed shoulders in Raman shift units.
    radius = max(6, int(round(105 / np.median(np.diff(axis)))))
    if 2 * radius + 3 >= len(axis):
        return None
    lo, hi = band or (200, 3000)
    peaks, properties = find_peaks(template, width=2, prominence=0, wlen=2 * radius + 1)
    good = (peaks >= radius) & (peaks < len(axis) - radius) & (axis[peaks] >= lo) & (axis[peaks] <= hi)
    if not np.any(good):
        return None
    peak = int(peaks[good][np.argmax(properties["prominences"][good])])
    return peak, radius


def _amplitude(axis, trace, peak, radius):
    # Fix both the feature and its two background windows across the sweep.
    side = max(2, radius // 5)
    left = slice(peak - radius, peak - radius + side)
    right = slice(peak + radius - side + 1, peak + radius + 1)
    baseline = np.interp(axis[peak], [np.mean(axis[left]), np.mean(axis[right])],
                         [np.median(trace[left]), np.median(trace[right])])
    return max(0., float(trace[peak] - baseline))


def compare(name, readings, *, band=None, glass=None, background=None, registered=True):
    """Score measured heights only. An edge winner or unresolved tie cannot become a focus setpoint."""
    if len(readings) < 2 or len({r.z for r in readings}) != len(readings):
        raise ValueError("Provide at least two distinct absolute printer heights for the same target.")
    if any(r.z is None or not np.isfinite(r.z) or r.z < 0 for r in readings):
        raise ValueError("Use finite absolute printer heights.")
    if len({r.record["spectrum_id"] for r in readings}) != len(readings):
        raise ValueError("A spectrum cannot represent two different heights.")
    if band and band[0] >= band[1]:
        raise ValueError("Choose an increasing Raman shift interval.")
    if glass is not None and background is not None:
        raise ValueError("Matched glass subtraction already cancels a common background.")
    first = readings[0]
    validate_match(first, first)
    axis = first.axis
    if band and (band[0] < axis[0] or band[1] > axis[-1]):
        raise ValueError("The selected Raman band lies outside the detector axis.")
    if background:
        validate_match(first, background, background=True)
        if any(background.record["spectrum_id"] == r.record["spectrum_id"] for r in readings):
            raise ValueError("A sample cannot serve as its own background.")
    points, curves = [], {}
    for row in sorted(readings, key=lambda r: r.z):
        validate_match(first, row)
        point = {"z_mm": row.z, "spectrum_id": row.record["spectrum_id"]}
        points.append(point)
        y = row.counts
        if row.clipped:
            point["excluded"] = "saturated"
            continue
        if glass is not None:
            blank = glass.get(row.z)
            if blank is None or blank.z != row.z or blank.record["spectrum_id"] == row.record["spectrum_id"]:
                raise ValueError("A separate matched blank glass scan is required at each height.")
            validate_match(first, blank)
            point["glass_spectrum_id"] = blank.record["spectrum_id"]
            if blank.clipped:
                point["excluded"] = "glass_saturated"
                continue
            y = y - blank.counts
        elif background is not None:
            y = y - background.counts
        trace = gaussian_filter1d(median_filter(y, size=3), sigma=1)
        curves[row.z] = trace, _noise(y)
    result = {"name": name, "points": points, "band_cm1": band, "feature_cm1": None,
              "best_measured_z_mm": None, "recommended_z_mm": None, "registered": registered,
              "correction": "matched_glass" if glass is not None else "shared_background" if background else "local_baseline",
              "status": "insufficient_valid_heights"}
    if len(curves) < 2:
        return result
    selection = _feature(axis, curves, band)
    result["status"] = "no_resolved_peak"
    if selection is None:
        return result
    peak, radius = selection
    result["feature_cm1"] = round(float(axis[peak]), 2)
    for p in points:
        if p.get("excluded"):
            continue
        trace, noise = curves[p["z_mm"]]
        amplitude = _amplitude(axis, trace, peak, radius)
        p.update(signal_counts=round(amplitude, 3), noise_counts=round(noise, 3), snr=round(amplitude / noise, 3))
    scores = sorted((p for p in points if "snr" in p), key=lambda p: -p["snr"])
    if scores[0]["snr"] < MIN_SNR:
        result["status"] = "weak_signal"
        return result
    if scores[1]["snr"] < MIN_SNR:
        result["status"] = "peak_not_repeated"
        return result
    best = scores[0]["z_mm"]
    result["best_measured_z_mm"] = best
    if len(curves) < len(points):
        result["status"] = "saturated_series"
    elif scores[1]["snr"] >= (1 - MIN_SEPARATION) * scores[0]["snr"]:
        result["status"] = "unresolved_tie"
        result["best_measured_z_mm"] = None
    elif len(curves) < 3:
        result["status"] = "two_heights_only"
    elif best == min(curves) or best == max(curves):
        result["status"] = "best_at_limit"
    elif not registered:
        result["status"] = "unverified_positions"
    else:
        result["status"] = "bracketed_peak"
        result["recommended_z_mm"] = best
    return result


def analyze_run(root, run):
    if run.get("protocol") != "raman_focus" or not run.get("plan"):
        raise ValueError("Select an approved Raman focus sweep.")
    plan = run["plan"]
    focus = plan["focus"]
    # Each observation is checked against its expected target, leg, pose and hash.
    expected = [p for p in plan["routes"] if p["action"] == "move"]
    if len(run["observations"]) != len(expected):
        raise ValueError("This focus sweep is incomplete. No optimum can be reported.")
    grouped = {t["name"]: [] for t in focus["targets"]}
    for obs, route in zip(run["observations"], expected, strict=True):
        name = obs["target_name"]
        target = next(t for t in focus["targets"] if t["name"] == name)
        z = route["tool_target"][2]
        if (obs["leg"] != route["leg"] or obs["tool_target"] != route["tool_target"]
                or target["target_xy"] != route["tool_target"][:2] or z not in target["verified_z_mm"]
                or obs["settings"] != focus["settings"] or obs["mode"] != run["mode"]
                or obs["synthetic"] != (run["mode"] == "simulation")
                or obs["pose_before"]["motion_time"] != obs["pose_after"]["motion_time"]
                or any(not np.allclose(obs[key]["capture_pose"], route["end"], atol=POSITION_TOLERANCE, rtol=0)
                       for key in ("pose_before", "pose_after"))):
            raise ValueError("The recorded focus position or detector settings differ from the approved plan.")
        record, columns = read_record(root, run, obs["spectrum_id"])
        if record != obs:
            raise ValueError("Ambiguous spectrum identifier in the focus journal.")
        grouped[name].append(Reading(record, columns, z))
    reference = focus.get("glass_reference")
    blanks = {r.z: r for r in grouped[reference]} if reference else None
    results = []
    for target in focus["targets"]:
        name = target["name"]
        result = compare(name, grouped[name], band=target.get("band_cm1"),
                         glass=blanks if name != reference else None)
        result.update(target_xy=target["target_xy"], is_glass_reference=name == reference)
        results.append(result)
    return results


def focus_report(root, run):
    results = analyze_run(root, run)
    short = [{k: v for k, v in result.items() if k != "points"} for result in results]
    return {"summary": "Synthetic focus sweep complete. Returned home." if run["mode"] == "simulation"
            else "Focus sweep complete. Returned home.", "mode": run["mode"], "focus_results": short,
            "observations": len(run["observations"]), "dispenses": 0, "position": run["plan"]["routes"][-1]["end"]}



def plot_focus(results, mode, start=0):
    """Shared compact chart in chat. Label every series and distinguish estimates from recommendations."""
    import cv2

    width, row_h = 1130, 265
    canvas = np.full((142 + row_h * len(results), width, 3), 255, np.uint8)
    dark, mid, pale = (56, 45, 21), (104, 94, 75), (230, 226, 219)
    teal, amber = (121, 116, 0), (34, 93, 177)

    def label(msg, x, y, size=.59, color=dark, thickness=1, align="left"):
        text_width = cv2.getTextSize(msg, cv2.FONT_HERSHEY_SIMPLEX, size, thickness)[0][0]
        x = int(x - (text_width if align == "right" else text_width // 2 if align == "center" else 0))
        cv2.putText(canvas, msg, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, color, thickness, cv2.LINE_AA)

    label("Raman focus by height", 38, 45, 1.02, dark, 2)
    label("SIMULATION" if mode == "simulation" else "SAVED SCANS", width-36, 43, .66,
          amber if mode == "simulation" else teal, 2, "right")
    label("Peak signal / noise    |    Same spectral feature at each measured height", 40, 78, .6, mid)
    for i, result in enumerate(results):
        top = 97 + row_h * i
        points = result["points"]
        z0, z1 = points[0]["z_mm"], points[-1]["z_mm"]
        ymax = max(MIN_SNR * 1.2, max(p.get("snr", 0) for p in points) * 1.18)
        left, right, base = 134, width - 66, top + 217
        graph_left = left - 39
        cv2.line(canvas, (39, top), (width-36, top), pale, 1)
        name = result["name"]
        title = name if name.isascii() else f"Target {start+i+1}"
        feature = result["feature_cm1"]
        label(title[:32] + (f"   /   {feature:g} cm^-1" if feature is not None else ""), 40, top+33, .63, dark, 2)
        final = result["recommended_z_mm"]
        status = result["status"].replace("_", " ")
        caption = f"Best measured Z {final:g} mm" if final is not None else status.capitalize()
        label(caption, width-36, top+33, .63, teal if final is not None else amber, 2, "right")
        for f in (0, .5, 1):
            y = base-round(f*149)
            cv2.line(canvas, (graph_left, y), (right + 18, y), pale, 1, cv2.LINE_AA)
            value = f"{f*ymax:.1f}" if ymax < 1000 else f"{f*ymax:.3g}"
            label(value, graph_left-12, y+6, .49, mid, align="right")
        last = None
        previous_tick = -100
        for p in points:
            z = p["z_mm"]
            x = round(left+(z-z0)/(z1-z0)*(right-left))
            if z == z1 or (x-previous_tick > 73 and x < right-73):
                label(f"{z:g}", x, base+25, .53, mid, align="center")
                previous_tick = x
            if "snr" not in p:
                cv2.drawMarker(canvas, (x, base), amber, cv2.MARKER_TILTED_CROSS, 13, 2, cv2.LINE_AA)
                last = None
                continue
            y = base-round(p["snr"]/ymax*149)
            if last:
                cv2.line(canvas, last, (x, y), teal, 2, cv2.LINE_AA)
            cv2.circle(canvas, (x, y), 6, teal, -1, cv2.LINE_AA)
            if z == final:
                cv2.circle(canvas, (x, y), 11, teal, 2, cv2.LINE_AA)
            if len(points) <= 9 and (z1-z0) / (right-left) * 70 < min(
                    b["z_mm"] - a["z_mm"] for a, b in zip(points, points[1:])):
                label(f"{p['snr']:.1f}", x, y-16, .5, dark, align="center")
            last = (x, y)
    label("Absolute printer Z (mm)", width//2, canvas.shape[0]-18, .6, dark, align="center")
    ok, image = cv2.imencode(".png", canvas)
    if not ok:
        raise ValueError("Could not render the focus chart.")
    return image.tobytes()
