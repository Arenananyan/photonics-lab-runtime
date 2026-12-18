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


def _synthetic_scan(settings):
    waves = np.linspace(788, 1020, 1024)
    signal = 160 + 35 * np.cos(waves / 12)
    for center, width, height in [(822, 2, 930), (861, 4, 520), (883, 1.6, 1560), (938, 8, 340)]:
        signal += height * np.exp(-0.5 * ((waves - center) / width) ** 2)
    now = time.time()
    return {"started_at": now, "captured_at": now, "wavelength_nm": waves.tolist(),
            "counts": (signal * settings.integration_ms / 100).tolist(), "saturated": [0] * len(waves)}


def _path(root, run_id, spectrum_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", run_id) or not re.fullmatch("[0-9a-f]{32}", spectrum_id):
        raise ValueError("Invalid spectrum identifier.")
    path = root.resolve() / "runs" / run_id / "spectra" / (spectrum_id + ".csv")
    if path.resolve() != path:
        raise ValueError("Unexpected spectrum path.")
    return path


def record(root, run_id, mode, request, check_permit):
    settings = SpectrumSettings.model_validate(request)
    spectrum_id = uuid4().hex
    path = _path(root, run_id, spectrum_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_permit()
    scan = _synthetic_scan(settings) if mode == "simulation" else collect_spectrum(settings, check_permit)
    waves, counts = scan.pop("wavelength_nm"), scan.pop("counts")
    saturated = scan.pop("saturated")
    columns = {"wavelength_nm": waves, "counts": counts, "saturated": saturated}
    if settings.excitation_nm is not None:
        columns["raman_shift_cm_inverse"] = [1e7 * (1 / settings.excitation_nm - 1 / w) for w in waves]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    writer.writerows(zip(*columns.values(), strict=True))
    data = buffer.getvalue().encode("ascii")
    with path.open("xb") as f:
        f.write(data)
    maximum = int(np.argmax(counts))
    return {
        **scan, "kind": "spectrum", "mode": mode, "synthetic": mode == "simulation",
        "spectrum_id": spectrum_id, "settings": request, "pixels": len(waves),
        "saturated_pixels": sum(bool(v) for v in saturated), "wavelength_range_nm": [waves[0], waves[-1]],
        "max_count_sample": {key: values[maximum] for key, values in columns.items()},
        "csv": path.relative_to(root.resolve()).as_posix(), "sha256": hashlib.sha256(data).hexdigest(),
    }


def read_record(root: Path, run, spectrum_id=None):
    available = [o for o in run["observations"] if o.get("kind") == "spectrum"]
    match = next((o for o in reversed(available) if spectrum_id is None or o["spectrum_id"] == spectrum_id), None)
    if match is None:
        raise ValueError("No matching recorded spectrum in this experiment.")
    path = _path(root, run["id"], match["spectrum_id"])
    data = path.read_bytes()
    if (match["mode"] != run["mode"] or path.relative_to(root.resolve()).as_posix() != match["csv"]
            or hashlib.sha256(data).hexdigest() != match["sha256"]):
        raise ValueError("Spectrum file does not match the experiment journal.")
    rows = list(csv.DictReader(io.StringIO(data.decode("ascii"))))
    if not rows or len(rows) != match["pixels"]:
        raise ValueError("Incomplete spectrum.")
    columns = {key: [float(row[key]) for row in rows] for key in rows[0]}
    if not all(math.isfinite(v) for values in columns.values() for v in values):
        raise ValueError("Non-finite spectrum data.")
    return match, columns


def plot(record, columns):
    """Render original detector samples, without background subtraction or smoothing."""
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
