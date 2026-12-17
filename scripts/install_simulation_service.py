"""Install the Codex-backed simulation as a per-user launchd service on the lab Mac."""

import os
import plistlib
import subprocess
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    python = root / ".venv/bin/python"
    if not python.is_file():
        raise SystemExit("Create this project's virtual environment first.")
    label = "ai.photonics.lab-runtime-simulation"
    path = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    logs = Path.home() / "Library/Logs/PhotonicsAI"
    logs.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    check = subprocess.run(
        ["launchctl", "print", domain + "/" + label], capture_output=True
    )
    if check.returncode == 0:
        print(f"Already loaded: {label}")
        return
    config = {
        "Label": label,
        "ProgramArguments": [str(python), "-m", "lab_runtime", "--mode", "simulation"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "EnvironmentVariables": {
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
        },
        "StandardOutPath": str(logs / "simulation.log"),
        "StandardErrorPath": str(logs / "simulation-error.log"),
    }
    if path.exists() and plistlib.loads(path.read_bytes()) != config:
        raise SystemExit(
            f"A different definition already exists at {path}. Review it before installing."
        )
    path.write_bytes(plistlib.dumps(config))
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
    print(f"Loaded {label} at http://127.0.0.1:8874/")


if __name__ == "__main__":
    main()
