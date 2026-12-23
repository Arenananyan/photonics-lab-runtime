"""Detector settings, recorded scope data and inline plots for Codex chat."""

import csv
import hashlib
import io
import math
import re
import time
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from .cycle import SpectrumSettings
from .hardware.avantes import collect_spectrum, spectrometer_status
from .hardware.laser import Laser


def instrument_status(mode, *, refresh=False):
    if mode == "simulation":
        return {"connected": False, "available": False, "synthetic": True, "acquisition_available": True,
                "devices": [{"serial": "SIM-AVS", "name": "Synthetic detector", "status": "available"}]}
    status = spectrometer_status(refresh=refresh)
    return {**status, "available": status["acquisition_available"]}


def resolve_settings(request, status):
    """Bind an unambiguous observed serial into the signed preview, never fall back at execution."""
    settings = SpectrumSettings.model_validate(request)
    devices = status["devices"]
    if not settings.serial and len(devices) == 1:
        settings = SpectrumSettings.model_validate({**settings.model_dump(), "serial": devices[0]["serial"]})
    matches = [d for d in devices if d["serial"] == settings.serial]
    blockers = []
    if status.get("busy"):
        blockers.append("spectrumUnavailable")
    elif status.get("error"):
        blockers.append("spectrumDriverUnavailable")
    elif not settings.serial and len(devices) > 1:
        blockers.append("spectrumSelectSerial")
    elif len(matches) != 1:
        blockers.append("spectrumNotFound")
    elif matches[0]["status"] != "available" or not status.get("acquisition_available"):
        blockers.append("spectrumUnavailable")
    return settings.model_dump(exclude_none=True), blockers


def _synthetic_scan(settings, focus_xyz=None, *, focus_power_pct=None):
    waves = np.linspace(788, 1020, 1024)
    signal = 160 + 35 * np.cos(waves / 12)
    for center, width, height in [(822, 2, 930), (861, 4, 520), (883, 1.6, 1560), (938, 8, 340)]:
        signal += height * np.exp(-0.5 * ((waves - center) / width) ** 2)
    now = time.time()
    scale = settings.laser.power_pct / 100 if settings.laser else (focus_power_pct or 100) / 100
    counts = signal * settings.integration_ms / 100 * scale
    if focus_xyz is not None:
        # Deterministic synthetic test surface. It has no connection to the lab's focal distance.
        x, y, z = focus_xyz
        peak_z = 10 + .5 * np.sin((x - 100) * np.pi / 40) + .25 * np.sin((y - 100) * np.pi / 50)
        envelope = np.exp(-.5 * ((z - peak_z) / .42) ** 2)
        noise = np.random.default_rng(785).normal(0, 1, len(waves))
        counts = 100 + 10 * np.cos(waves / 50) + counts * envelope + noise
    return {"started_at": now, "captured_at": now, "wavelength_nm": waves.tolist(),
            "counts": counts.tolist(), "saturated": [0] * len(waves)}


def _path(root, run_id, spectrum_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", run_id) or not re.fullmatch("[0-9a-f]{32}", spectrum_id):
        raise ValueError("Invalid spectrum identifier.")
    path = root.resolve() / "runs" / run_id / "spectra" / (spectrum_id + ".csv")
    if path.resolve() != path:
        raise ValueError("Unexpected spectrum path.")
    return path


def _dark_reading(settings, mode, check_permit):
    check_permit()
    if mode == "simulation":
        scan = _synthetic_scan(settings)
        waves = np.asarray(scan["wavelength_nm"])
        scan["counts"] = (100 + 10 * np.cos(waves / 50)).tolist()
    else:
        scan = collect_spectrum(settings, check_permit)
    check_permit()
    return scan


def _record_dark(settings, mode, check_permit, settling_scans):
    """A short covered series and one saved dark. No extra reads during a sample."""
    previous = None
    times = []
    for _ in range(settling_scans):
        reading = _dark_reading(settings, mode, check_permit)
        if any(reading["saturated"]):
            raise ValueError("Saturated settling scan. Check shielding and settings before a new dark.")
        if previous and previous["wavelength_nm"] != reading["wavelength_nm"]:
            raise ValueError("Wavelength grid changed during dark stabilization.")
        times.append(reading["captured_at"])
        previous = reading
    scan = _dark_reading(settings, mode, check_permit)
    if previous["wavelength_nm"] != scan["wavelength_nm"]:
        raise ValueError("Wavelength grid changed before the dark.")
    delta = np.asarray(previous["counts"]) - np.asarray(scan["counts"])
    scan["dark_check"] = {
        "settling_scans": settling_scans, "settling_captured_at": times,
        "comparison": "Last settling reading minus saved dark, counts. Review for stability.",
        "mean_counts": float(np.mean(delta)), "rms_counts": float(np.sqrt(np.mean(delta ** 2))),
        "max_absolute_counts": float(np.max(np.abs(delta))),
    }
    return scan


def _save_csv(path, columns):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    writer.writerows(zip(*columns.values(), strict=True))
    data = buffer.getvalue().encode("ascii")
    with path.open("xb") as f:
        f.write(data)
    return hashlib.sha256(data).hexdigest()


def record(root, run_id, mode, request, check_permit, *, focus_xyz=None, settling_scans=0,
           simulate_clipping=False, simulated_focus_power_pct=None):
    settings = SpectrumSettings.model_validate(request)
    Laser.require_supported(mode, settings.model_dump(exclude_none=True))
    if simulated_focus_power_pct is not None and (mode != "simulation" or settings.laser or focus_xyz is None
            or settling_scans or type(simulated_focus_power_pct) is not int or not 10 <= simulated_focus_power_pct <= 100):
        raise ValueError("Synthetic focus power is only valid for a simulated, stationary focus point.")
    spectrum_id = uuid4().hex
    path = _path(root, run_id, spectrum_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_permit()
    if settling_scans:
        if settings.laser is not None or focus_xyz is not None:
            raise ValueError("A shielded dark cannot include a laser exposure or focus scan.")
        scan = _record_dark(settings, mode, check_permit, settling_scans)
    elif mode == "simulation":
        if simulated_focus_power_pct is not None:
            scan = _synthetic_scan(settings, focus_xyz, focus_power_pct=simulated_focus_power_pct)
            scan["simulated_focus_power_pct"] = simulated_focus_power_pct
        else:
            scan = _synthetic_scan(settings, focus_xyz) if focus_xyz is not None else _synthetic_scan(settings)
        if simulate_clipping or simulated_focus_power_pct is not None:
            # The same synthetic 16-bit model as the focus rehearsal. No real detector limit is implied.
            scan["saturated"] = [int(bool(flag) or value >= 65535)
                                 for value, flag in zip(scan["counts"], scan["saturated"], strict=True)]
            scan["counts"] = [min(value, 65535) for value in scan["counts"]]
    else:
        scan = collect_spectrum(settings, check_permit)
    if settings.laser:
        check_permit()
    waves, counts = scan.pop("wavelength_nm"), scan.pop("counts")
    saturated = scan.pop("saturated")
    columns = {"wavelength_nm": waves, "counts": counts, "saturated": saturated}
    if settings.excitation_nm is not None:
        columns["raman_shift_cm_inverse"] = [1e7 * (1 / settings.excitation_nm - 1 / w) for w in waves]
    digest = _save_csv(path, columns)
    maximum = int(np.argmax(counts))
    return {
        **scan, "kind": "spectrum", "mode": mode, "synthetic": mode == "simulation",
        "spectrum_id": spectrum_id, "settings": request, "pixels": len(waves),
        "saturated_pixels": sum(bool(v) for v in saturated), "wavelength_range_nm": [waves[0], waves[-1]],
        "max_count_sample": {key: values[maximum] for key, values in columns.items()},
        "csv": path.relative_to(root.resolve()).as_posix(), "sha256": digest,
    }


def read_record(root: Path, run, spectrum_id=None, *, corrected=False):
    available = [o for o in run["observations"] if o.get("kind") == "spectrum"]
    match = next((o for o in reversed(available) if spectrum_id is None or o["spectrum_id"] == spectrum_id), None)
    if match is None:
        raise ValueError("No matching recorded spectrum in this experiment.")
    path = _path(root, run["id"], match["spectrum_id"])
    if corrected:
        if not match.get("corrected") or match.get("raman_role") != "sample":
            raise ValueError("No validated dark-corrected data. Read the raw spectrum and quality flags.")
        path = path.with_suffix(".corrected.csv")
        if path.resolve() != path:
            raise ValueError("Unexpected corrected spectrum path.")
    artifact = match["corrected"] if corrected else match
    data = path.read_bytes()
    if (match["mode"] != run["mode"] or path.relative_to(root.resolve()).as_posix() != artifact["csv"]
            or hashlib.sha256(data).hexdigest() != artifact["sha256"]):
        raise ValueError("Spectrum file does not match the experiment journal.")
    rows = list(csv.DictReader(io.StringIO(data.decode("ascii"))))
    if not rows or len(rows) != match["pixels"]:
        raise ValueError("Incomplete spectrum.")
    columns = {key: [float(row[key]) for row in rows] for key in rows[0]}
    if not all(math.isfinite(v) for values in columns.values() for v in values):
        raise ValueError("Non-finite spectrum data.")
    if corrected:
        match = {**match, "trace": "dark_corrected", "raw_csv": match["csv"], "raw_sha256": match["sha256"],
                 **artifact}
    return match, columns


def save_corrected(root, run_id, record, dark):
    """Subtract only an already validated, matched detector dark on an identical pixel grid."""
    run = {"id": run_id, "mode": record["mode"], "observations": [record]}
    _, columns = read_record(root, run)
    if columns["wavelength_nm"] != dark["wavelength_nm"]:
        raise ValueError("Wavelength grids differ. No interpolation was performed.")
    if any(columns["saturated"]) or any(dark["saturated"]):
        raise ValueError("Saturated pixels preclude a corrected measurement.")
    columns["counts"] = [x - y for x, y in zip(columns["counts"], dark["counts"], strict=True)]
    if not all(map(math.isfinite, columns["counts"])):
        raise ValueError("Non-finite corrected counts.")
    path = _path(root, run_id, record["spectrum_id"]).with_suffix(".corrected.csv")
    digest = _save_csv(path, columns)
    maximum = int(np.argmax(columns["counts"]))
    return {"csv": path.relative_to(root.resolve()).as_posix(), "sha256": digest,
            "max_count_sample": {key: values[maximum] for key, values in columns.items()}}


def plot(record, columns):
    """Render the selected trace as stored, with no smoothing."""
    canvas = np.full((620, 1200, 3), 255, dtype=np.uint8)
    ink, dim, grid = (40, 46, 33), (98, 105, 93), (235, 236, 229)
    teal, red = (119, 111, 0), (56, 52, 195)
    left, right, top, bottom = 130, 1124, 146, 520

    def label(text, x, y, size=.64, color=ink, center=False, weight=1):
        font = cv2.FONT_HERSHEY_SIMPLEX
        if center:
            x -= cv2.getTextSize(text, font, size, weight)[0][0] // 2
        cv2.putText(canvas, text, (x, y), font, size, color, weight, cv2.LINE_AA)

    settings = record["settings"]
    shifted = "raman_shift_cm_inverse" in columns
    x = np.asarray(columns["raman_shift_cm_inverse" if shifted else "wavelength_nm"])
    y = np.asarray(columns["counts"])
    low = min(0., float(y.min()))
    high = max(low + 1, float(y.max()))
    high += (high - low) * 0.06
    if record.get("imported"):
        title = f"{record['source']}   /   Saved {record['trace'].replace('_', ' ')} spectrum"
    else:
        title = "SIMULATION   /   Synthetic detector spectrum" if record["synthetic"] else "AvaSpec   /   Detector spectrum"
        if record.get("trace") == "dark_corrected":
            title += "   /   Signal minus dark"
        elif record.get("raman_role") == "dark":
            title += "   /   Dark reference"
        elif record.get("raman_role") == "sample":
            title += "   /   Raw acquisition"
    label(title, 60, 52, .94, ink, weight=2)
    items = []
    if settings.get("serial"):
        items.append(settings["serial"])
    if "integration_ms" in settings:
        items.append(f"{settings['integration_ms']:g} ms")
    if "averages" in settings:
        items.append(f"{settings['averages']} avg")
    items.append(f"{len(y)} pixels")
    if "excitation_nm" in settings:
        items.append(f"Excitation {settings['excitation_nm']:g} nm")
    if record.get("imported"):
        items.append(f"Scan {record['scan']}/{record['scans']}")
    caption = "     ".join(items)
    label(caption, 60, 91, .64, dim)
    label("Counts", 58, top - 18, .59, dim)
    if record.get("illumination_during_scan") in ("absent", "unknown", "unconfirmed"):
        label("Illumination " + record["illumination_during_scan"], 220, top - 18, .56, red, weight=2)
    if record["saturated_pixels"]:
        label(f"{record['saturated_pixels']} saturated pixels", right - 252, top - 18, .57, red, weight=2)
    for i in range(6):
        u = i / 5
        px = round(left + (right - left) * u)
        py = round(bottom - (bottom - top) * u)
        cv2.line(canvas, (left, py), (right, py), grid, 1)
        cv2.line(canvas, (px, top), (px, bottom), grid, 1)
        label(f"{low + u * (high - low):.4g}", 65, py + 6, .53, dim, center=True)
        label(f"{x[0] + (x[-1] - x[0]) * u:.1f}", px, bottom + 28, .57, dim, center=True)
    px = left + (right - left) * (x - x[0]) / (x[-1] - x[0])
    py = bottom - (bottom - top) * (y - low) / (high - low)
    points = np.rint(np.column_stack([px, py])).astype(np.int32)
    cv2.polylines(canvas, [points], False, teal, 2, cv2.LINE_AA)
    if "saturated" in columns:
        for point in points[np.asarray(columns["saturated"], dtype=bool)]:
            cv2.circle(canvas, tuple(point), 3, red, -1, cv2.LINE_AA)
    label("Raman shift (cm^-1)" if shifted else "Wavelength (nm)", (left + right) // 2, 592, .66, ink, center=True)
    ok, png = cv2.imencode(".png", canvas)
    if not ok:
        raise ValueError("Cannot render detector plot.")
    return png.tobytes()
