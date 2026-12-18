"""Read-only access to named AvaSoft exports. MCP never accepts a filesystem path."""

import csv
import hashlib
import io
import math
import os
import re
import struct
from pathlib import Path

import numpy as np

_BINARY = {".raw8", ".rwd8", ".rmn8", ".rmd8"}
_TEXT = {".txt", ".csv", ".asc", ".trt", ".ttt", ".tat", ".tit", ".trm", ".tsv"}
_MAX_BYTES = 32 * 1024 * 1024
_WAVE = "wavelength_nm"
_SHIFT = "raman_shift_cm_inverse"


def data_roots(root, mode):
    paths = [root / "avasoft"]
    if mode == "hardware":
        paths += [Path.home() / "Documents" / "AvaSoft", Path.home() / "Documents" / "AvaSoft8"]
        if directory := os.getenv("LAB_AVASOFT_DATA"):
            path = Path(directory)
            if not path.is_absolute():
                raise ValueError("Set LAB_AVASOFT_DATA to an absolute measurement directory.")
            paths.append(path)
    return list(dict.fromkeys(p.resolve() for p in paths))


def _files(root, mode):
    for directory in data_roots(root, mode):
        if not directory.is_dir():
            continue
        for parent, dirs, files in directory.walk(follow_symlinks=False):
            dirs[:] = [name for name in dirs if not (parent / name).is_junction()
                       and not (parent / name).is_symlink()]
            for name in files:
                path = parent / name
                suffix = path.suffix.lower()
                if suffix not in _BINARY and suffix not in _TEXT:
                    continue
                try:
                    if path.resolve(strict=True) != path or not path.is_file():
                        continue
                    stat = path.stat()
                    if not 0 < stat.st_size <= _MAX_BYTES:
                        continue
                    if suffix in _TEXT:
                        with path.open("rb") as source:
                            header = source.read(8192).lower()
                        if not any(x in header for x in (b"device timestamp", b"wave", b"raman", b"wlen")):
                            continue
                except OSError:
                    continue
                identity = f"{path}\0{stat.st_size}\0{stat.st_mtime_ns}".encode("utf-8")
                yield path, {"file_id": hashlib.sha256(identity).hexdigest()[:32], "name": name,
                             "size": stat.st_size, "modified": stat.st_mtime, "format": suffix[1:]}


def catalog(root, mode, limit):
    entries = sorted((info for _, info in _files(root, mode)), key=lambda info: -info["modified"])
    return {"mode": mode, "files": entries[:limit], "total": len(entries),
            "folders": [str(d) for d in data_roots(root, mode)],
            "help": "Choose a file_id. For other native formats use AvaSoft 8 File > Convert File To > ASCII "
                    "with headers, then save the export to a listed folder."}


def _read_binary(data, suffix, axis):
    # Single-channel AVS82/84, packed little endian. The first block begins at byte 6.
    if len(data) < 328 or data[:5] not in {b"AVS82", b"AVS84"} or data[5] != 1:
        raise ValueError("Unsupported AvaSoft container. Convert a single trace to ASCII with headers.")
    first, last, integration_ms, _, averages = struct.unpack_from("<HHfII", data, 89)
    pixels = last - first + 1
    if not (2 <= pixels <= 4096 and 328 + 16 * pixels <= len(data)):
        raise ValueError("Incorrect AvaSoft pixel range or truncated scope data.")
    if suffix in (".rmn8", ".rmd8"):
        if not axis:
            raise ValueError("Confirm the original Raman file axis as wavelength_nm or raman_shift_cm_inverse, "
                             "or use a labelled ASCII export.")
    elif axis not in (None, _WAVE):
        raise ValueError("Scope data is wavelength-based.")
    values = np.frombuffer(data, dtype="<f4", count=4 * pixels, offset=328).reshape(4, -1)
    serial = data[14:24].split(b"\0")[0].decode("ascii", errors="replace").strip()
    settings = {"serial": serial, "averages": averages, "integration_ms": integration_ms}
    return settings, {axis or _WAVE: values[0].tolist(), "scope": values[1].tolist(),
                      "dark": values[2].tolist(), "reference": values[3].tolist()}


def _read_csv(text, scan):
    # AvaSoftX stores one acquisition per row. Headers after the nine metadata fields are wavelengths.
    rows = csv.reader(io.StringIO(text))
    header = next(rows)
    if [v.strip().lower() for v in header[:9]] != [
            "device timestamp", "system timestamp", "start pixel", "stop pixel", "scope type",
            "measurement type", "number of smoothing pixels", "integration time", "number of averages"]:
        raise ValueError("Unknown AvaSoftX export schema.")
    selected = None
    total = 0
    for row in rows:
        if not row:
            continue
        total += 1
        if scan is None or total == scan:
            selected = row
    if selected is None or len(selected) != len(header) or int(selected[3]) - int(selected[2]) + 1 != len(header) - 9:
        raise ValueError("Missing or incomplete scan in the export.")
    if selected[4].lower() != "scope":
        raise ValueError("Select a scope export for detector counts.")
    settings = {"averages": int(selected[8]), "integration_ms": float(selected[7])}
    details = {"scan": scan or total, "scans": total, "system_timestamp": selected[1],
               "measurement_type": selected[5], "source": "AvaSoftX CSV"}
    return settings, {_WAVE: list(map(float, header[9:])), "scope": list(map(float, selected[9:]))}, details


def _read_table(text):
    settings = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r'^\s*"?(wave(?:length)?\b|wlen\b|raman\b)', line, re.I):
            break
        value = re.split(r"[:;=]\s*", line, maxsplit=1)
        if len(value) != 2:
            continue
        key, item = value[0].lower(), value[1].strip().strip('"')
        if "integration" in key and "ms" in key:
            settings["integration_ms"] = float(item.replace(",", "."))
        elif ("averag" in key or "avg" in key) and item.isdigit():
            settings["averages"] = int(item)
        elif ("spectrometer" in key or "serial" in key) and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", item):
            settings["serial"] = item
    else:
        raise ValueError("Select a labelled AvaSoft scope or Raman ASCII table.")
    sep = next((c for c in (";", "\t", ",") if c in line), None)
    if not sep:
        raise ValueError("Use a semicolon, comma or tab separated table.")
    table = csv.reader(lines[i:], delimiter=sep, skipinitialspace=True)
    header = [h.lower().strip() for h in next(table)]
    if not header:
        raise ValueError("Missing spectral axis.")
    if "raman" in header[0]:
        axis = _SHIFT
    elif "cm" in header[0] or "wavenumber" in header[0]:
        raise ValueError("Use wavelength (nm) or a labelled Raman shift (cm^-1) axis.")
    else:
        axis = _WAVE
    fields = {0: axis}
    for index, name in enumerate(header[1:], 1):
        if name.startswith(("scope", "sample", "count", "intens", "signal", "raman")):
            fields.setdefault(index, "scope")
        elif name.startswith("dark"):
            fields[index] = "dark"
        elif name.startswith("ref"):
            fields[index] = "reference"
    if "scope" not in fields.values() or len(fields) != len(set(fields.values())):
        raise ValueError("Choose a single-channel ASCII export with a labelled scope column.")
    columns = {key: [] for key in fields.values()}
    for row in table:
        if not row or not any(cell.strip() for cell in row):
            continue
        if not columns[axis] and re.match(r"^[\s\[(]*(nm|cm|unit|-{3})", row[0], re.I):
            continue
        if len(row) <= max(fields):
            raise ValueError("Incomplete row in AvaSoft table.")
        for index, key in fields.items():
            columns[key].append(float(row[index].strip().replace(",", ".")))
        if len(columns[axis]) > 65536:
            raise ValueError("Select a smaller spectral export.")
    return settings, columns


def read_export(root, mode, file_id, scan=None, trace="scope", excitation_nm=None, axis=None):
    selected = next(((p, entry) for p, entry in _files(root, mode) if entry["file_id"] == file_id), None)
    if not selected:
        raise ValueError("File not found or changed. Refresh list_avasoft_spectra.")
    path, info = selected
    with path.open("rb") as f:
        data = f.read(_MAX_BYTES + 1)
    if len(data) != info["size"] or path.resolve() != path or path.stat().st_mtime != info["modified"]:
        raise ValueError("The source changed during reading. Refresh the file list.")
    suffix = path.suffix.lower()
    details = {"source": "AvaSoft 8", "scan": 1, "scans": 1}
    if suffix in _BINARY:
        settings, columns = _read_binary(data, suffix, axis)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252")
        if text.lstrip('"').lower().startswith("device timestamp"):
            settings, columns, details = _read_csv(text, scan)
        else:
            settings, columns = _read_table(text)
    if scan and scan != details["scan"]:
        raise ValueError("No such scan in this export.")
    if axis and axis not in columns:
        raise ValueError("Axis does not match the file.")
    x = columns.get(_WAVE, columns.get(_SHIFT))
    if (not 2 <= len(x) <= 65536 or any(b <= a for a, b in zip(x, x[1:]))
            or not all(math.isfinite(v) for values in columns.values() for v in values)
            or (_WAVE in columns and x[0] <= 0)):
        raise ValueError("Expected finite samples with a strictly increasing calibrated axis.")
    if ("integration_ms" in settings and (not math.isfinite(settings["integration_ms"]) or settings["integration_ms"] <= 0)
            or settings.get("averages", 1) < 1):
        raise ValueError("Invalid integration metadata.")
    if trace == "dark_corrected" and "dark" in columns:
        columns["counts"] = [v - d for v, d in zip(columns["scope"], columns["dark"], strict=True)]
    elif trace in ("scope", "dark", "reference") and trace in columns:
        columns["counts"] = columns[trace]
    else:
        raise ValueError("Selected trace is absent from this export.")
    if excitation_nm is not None:
        if _WAVE not in columns:
            raise ValueError("This is already a Raman shift axis. Omit excitation_nm.")
        columns[_SHIFT] = [1e7 * (1 / excitation_nm - 1 / w) for w in x]
        settings["excitation_nm"] = excitation_nm
    peak = int(np.argmax(columns["counts"]))
    record = {**info, **details, "trace": trace, "settings": settings, "pixels": len(x),
              "sha256": hashlib.sha256(data).hexdigest(), "saturated_pixels": None, "imported": True,
              "max_count_sample": {key: values[peak] for key, values in columns.items()},
              "axis": _SHIFT if _SHIFT in columns else _WAVE}
    return record, columns
