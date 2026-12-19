"""Start the checkout's desktop MCP endpoint. Without arguments, run offline simulation."""

import argparse
import json
import os
from pathlib import Path
import re

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".lab-data"
EXAMPLE = ROOT / "examples" / "matching-bench"
PORT = 8876


class Bench(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    printer_host: str = ""
    nano_port: str = ""
    camera_1: str = ""
    camera_2: str = ""
    allow_motion: bool = False
    allow_dispense: bool = False

    @model_validator(mode="after")
    def check(self):
        for value in (self.printer_host, self.nano_port, self.camera_1, self.camera_2):
            if value and (not value.isprintable() or value.strip() != value):
                raise ValueError("Remove surrounding whitespace or control characters in bench.json.")
        if self.printer_host and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]*", self.printer_host):
            raise ValueError("Use a printer host name or IP address without a username, password or URL.")
        if bool(self.camera_1) != bool(self.camera_2) or (self.camera_1 and self.camera_1 == self.camera_2):
            raise ValueError("Set two distinct camera IDs in calibration order or leave both blank.")
        if self.allow_motion and not self.printer_host:
            raise ValueError("Motion requires the local printer host.")
        if self.allow_dispense and not (self.nano_port and self.allow_motion):
            raise ValueError("Positioned dispensing requires motion and a confirmed Nano port.")
        return self

    def environment(self, local):
        return {
            "SSH_HOST": self.printer_host, "LAB_PUMP_PORT": self.nano_port,
            "LAB_CAMERA_1": self.camera_1, "LAB_CAMERA_2": self.camera_2,
            "PRINTER_ALLOW_MOTION": str(int(self.allow_motion)),
            "LAB_ALLOW_DISPENSE": str(int(self.allow_dispense)), "LAB_ALLOW_MANUAL_PUMP": "0",
            "LAB_DEVICE_PROFILE": str(local / "pump-sites.json"),
            "LAB_TARGET_BED_PROFILE": str(local / "hardware" / "target-calibration" / "bed-plane.json"),
        }


def initialize(local):
    local.mkdir(parents=True, exist_ok=True)
    for name, data in [("bench.json", Bench().model_dump()), ("pump-sites.json", {"pump_sites": []})]:
        try:
            with (local / name).open("x", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.write("\n")
        except FileExistsError:
            print(f"Kept existing {name}.")
    print("Edit .lab-data/bench.json and .lab-data/pump-sites.json locally. Run check before hardware.")


def configured(local):
    from lab_runtime.cycle import site_heights

    if not (local / "bench.json").is_file():
        raise ValueError("Run 'python start_lab.py init' first.")
    bench = Bench.model_validate_json((local / "bench.json").read_bytes())
    profile = json.loads((local / "pump-sites.json").read_bytes())
    if not isinstance(profile, dict) or set(profile) != {"pump_sites"}:
        raise ValueError("Use only pump_sites in the local file. For custom profiles see the hardware guide.")
    sites = site_heights(profile)
    if bench.allow_dispense and not sites:
        raise ValueError("Add locally verified outlet heights before enabling positioned dispensing.")
    if os.getenv("LAB_PRINTER_ONLY") == "1" and (bench.nano_port or bench.allow_dispense):
        raise ValueError("Printer-only mode requires an empty Nano port and disabled dispensing.")
    return bench, len(sites)


def seed_cameras(local, bench):
    """Copy a starting reference for matching mounts only. Never replace an existing calibration."""
    from lab_runtime.vision_vendor.target_registration import load_target_profile

    if not bench.camera_1 or not bench.camera_2:
        raise ValueError("Set the local camera IDs before preparing the A–D reference.")
    folder = local / "hardware" / "target-calibration"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "bed-plane.json"
    tiles = folder / "abcd-marks.png"
    if dest.exists() or tiles.exists():
        raise ValueError("Local camera files already exist. Recalibrate through the MCP.")
    data = json.loads((EXAMPLE / "bed-plane.json").read_bytes())
    data["camera_ids"] = [bench.camera_1, bench.camera_2]
    data["mark_templates"] = tiles.name
    with tiles.open("xb") as f:
        f.write((EXAMPLE / tiles.name).read_bytes())
    with dest.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    load_target_profile(dest)
    print("Starting reference saved. Verify A–D with two local captures and calibrate_cameras before targeting.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="simulation",
                        choices=("simulation", "init", "check", "seed-cameras", "hardware"))
    action = parser.parse_args(argv).action
    if action == "init":
        return initialize(LOCAL)
    if action == "simulation":
        options = ["--mode", "simulation", "--scientist", "replay", "--data", str(LOCAL / "desktop-simulation")]
    else:
        bench, n = configured(LOCAL)
        if action == "seed-cameras":
            return seed_cameras(LOCAL, bench)
        env = bench.environment(LOCAL)
        plane = Path(env["LAB_TARGET_BED_PROFILE"])
        if plane.exists() and bench.camera_1:
            from lab_runtime.vision_vendor.target_registration import load_target_profile
            if load_target_profile(plane)[0] != [bench.camera_1, bench.camera_2]:
                raise ValueError("Camera IDs or order differ from the local map. Check the physical assignment.")
        print(f"Configuration only. {n} pump sites. Camera map present {plane.is_file()}. "
              f"Motion {bench.allow_motion}. Dispensing {bench.allow_dispense}.")
        if action == "check":
            return
        os.environ.update(env)
        options = ["--mode", "hardware", "--data", str(LOCAL / "hardware")]
    from lab_runtime.cli import main as serve
    serve(["--mcp-only", "--port", str(PORT), *options])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ValidationError) as error:
        raise SystemExit(str(error)) from None
