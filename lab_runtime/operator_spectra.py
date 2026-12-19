"""Analysis of already recorded spectra only. These commands never address the spectrometer."""

from typing import Annotated, Literal

import numpy as np
from pydantic import Field

from . import avasoft_files
from .api import READ_ONLY
from .camera_targets import CaptureID
from .spectra import read_record

Wavelength = Annotated[float, Field(strict=True, ge=1, le=100000, allow_inf_nan=False)]
Value = Annotated[float, Field(strict=True, allow_inf_nan=False)]


def recorded_spectrum(runner, run_id, spectrum_id, trace="raw"):
    if run_id is None:
        run = runner.store.find(lambda r: not r.get("chat_deleted") and any(
            o.get("kind") == "spectrum" and (spectrum_id is None or o.get("spectrum_id") == spectrum_id)
            for o in r["observations"]))
        if not run:
            raise ValueError("No matching detector spectrum recorded.")
    else:
        run = runner.store.get(run_id)
    record, columns = read_record(runner.root, run, spectrum_id)
    if trace == "dark_corrected" or (trace == "auto" and record.get("corrected")):
        record, columns = read_record(runner.root, run, record["spectrum_id"], corrected=True)
    evidence = {"run_id": run["id"], "trace": "raw", **record}
    if run["mode"] == "hardware" and record.get("raman_role") == "sample":
        evidence["illumination_during_scan"] = (run.get("raman_closeout") or {}).get(
            "illumination_during_scan", "unconfirmed")
    return evidence, columns


def register_spectral_tools(mcp, service):
    runner = service.runner

    @mcp.tool(annotations=READ_ONLY)
    def convert_raman_axis(excitation_nm: Wavelength, values: Annotated[list[Value], Field(min_length=1, max_length=1000)],
                           from_axis: Literal["wavelength_nm", "raman_shift_cm_inverse"] = "wavelength_nm") -> dict:
        """Convert wavelengths to Raman shifts or back. Supply the known excitation wavelength in nm."""
        data = np.asarray(values, dtype=np.float64)
        if from_axis == "wavelength_nm":
            if np.any(data <= 0):
                raise ValueError("Wavelengths must be positive.")
            with np.errstate(over="ignore"):
                shifts = 1e7 * (1 / excitation_nm - 1 / data)
            waves = data
        else:
            shifts = data
            reciprocal = 1 / excitation_nm - data / 1e7
            if np.any(reciprocal <= 0):
                raise ValueError("These shifts do not correspond to positive finite wavelengths.")
            waves = 1 / reciprocal
        if not np.all(np.isfinite(waves)) or not np.all(np.isfinite(shifts)):
            raise ValueError("The requested conversion is outside numeric bounds.")
        return {"excitation_nm": excitation_nm, "wavelength_nm": waves.tolist(), "raman_shift_cm_inverse": shifts.tolist()}

    @mcp.tool(annotations=READ_ONLY)
    def spectrum_peaks(run_id: CaptureID | None = None, spectrum_id: CaptureID | None = None,
                       file_id: CaptureID | None = None, scan: Annotated[int, Field(strict=True, ge=1)] | None = None,
                       trace: Literal["scope", "dark", "reference", "dark_corrected"] = "scope",
                       axis: Literal["wavelength_nm", "raman_shift_cm_inverse"] | None = None,
                       excitation_nm: Wavelength | None = None,
                       min_prominence: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] = 0,
                       limit: Annotated[int, Field(strict=True, ge=1, le=100)] = 10) -> dict:
        """Rank signal peaks by prominence in counts. Defaults to the latest recording. Use file_id for AvaSoft.
        Use trace=dark_corrected for a matched sample. No baseline correction or chemical identification."""
        from scipy.signal import find_peaks

        if file_id:
            if run_id or spectrum_id:
                raise ValueError("Select one source, either an AvaSoft file or a lab recording.")
            record, cols = avasoft_files.read_export(runner.root, runner.mode, file_id, scan, trace, excitation_nm, axis)
            source = {"source": "avasoft", "file_id": file_id, "scan": record.get("scan"), "trace": trace}
        else:
            if scan or trace not in ("scope", "dark_corrected") or axis or excitation_nm is not None:
                raise ValueError("Use the recorded detector axis. Import options require an AvaSoft file_id.")
            record, cols = recorded_spectrum(runner, run_id, spectrum_id, trace)
            source = {"source": "detector", **{k: record[k] for k in ("mode", "run_id", "spectrum_id", "synthetic", "trace")}}
            if "illumination_during_scan" in record:
                source["illumination_during_scan"] = record["illumination_during_scan"]
        indices, settings = find_peaks(cols["counts"], prominence=min_prominence)
        order = np.argsort(-settings["prominences"], kind="stable")[:limit]
        peaks = []
        for n in order:
            i = int(indices[n])
            row = {"index": i, "prominence": float(settings["prominences"][n]),
                   **{key: cols[key][i] for key in ("wavelength_nm", "raman_shift_cm_inverse", "counts") if key in cols}}
            if "saturated" in cols:
                row["saturated"] = bool(cols["saturated"][i])
            peaks.append(row)
        return {**source, "min_prominence": min_prominence, "found": len(indices), "peaks": peaks,
                "saturated_pixels": record.get("saturated_pixels")}
