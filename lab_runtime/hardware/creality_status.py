"""Read the first telemetry message pushed to the stock Creality dashboard."""

import json
import math
import re

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect


def _temperature(value):
    try:
        temperature = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return temperature if math.isfinite(temperature) else None


def read_status(host: str) -> dict:
    if not host or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        return {"available": False, "error": "Invalid printer hostname."}

    url = f"http://{host}/"
    try:
        with connect(f"ws://{host}:9999/", proxy=None, open_timeout=2,
                     close_timeout=0.25, max_size=128 * 1024) as dashboard:
            snapshot = json.loads(dashboard.recv(timeout=2))
        if not isinstance(snapshot, dict) or snapshot.get("connect") != 1:
            raise ValueError("Creality dashboard has no live printer connection.")
        xyz = re.fullmatch(r"\s*X:\s*(\S+)\s+Y:\s*(\S+)\s+Z:\s*(\S+)\s*",
                           str(snapshot.get("curPosition", "")))
        if xyz is None:
            raise ValueError("Creality dashboard did not report an XYZ position.")
        pose = [float(value) for value in xyz.groups()]
        if not all(math.isfinite(value) for value in pose):
            raise ValueError("Creality dashboard reported an invalid position.")
        return {
            "available": True,
            "url": url,
            "pose": pose,
            "model": snapshot.get("model"),
            "nozzle_temperature_c": _temperature(snapshot.get("nozzleTemp")),
            "bed_temperature_c": _temperature(snapshot.get("bedTemp0")),
        }
    except (ValueError, OSError, WebSocketException) as exc:
        return {"available": False, "url": url, "error": str(exc)}
