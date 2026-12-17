"""Interactive and unattended clients of the same Windows PuTTY SSH session."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def destination(host):
    if not host or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise ValueError("Set SSH_HOST to the printer hostname or IP address.")
    return "root@" + host


def plink_path():
    configured = os.getenv("LAB_PLINK_PATH")
    if configured:
        path = Path(configured)
        if path.is_absolute() and path.is_file():
            return str(path)
        raise RuntimeError("LAB_PLINK_PATH must point to the installed plink.exe.")
    installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PuTTY" / "plink.exe"
    if installed.is_file():
        return str(installed)
    executable = shutil.which("plink.exe")
    if executable:
        return executable
    raise RuntimeError("Install PuTTY Plink for Windows or set LAB_PLINK_PATH to its full path.")


def shared_session(host):
    result = subprocess.run(
        [plink_path(), "-ssh", "-2", "-batch", "-shareexists", destination(host)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.returncode == 0


def main():
    host = os.getenv("SSH_HOST", "")
    try:
        if sys.platform != "win32":
            raise RuntimeError("This printer sign-in window runs on Windows.")
        target = destination(host)
        executable = plink_path()
        if shared_session(host):
            print("A printer connection window is already open. Finish sign-in there.")
            return 0
        print(f"PhotonicsAI printer sign-in for {target}", flush=True)
        print("At first sign-in, compare the host key fingerprint with the printer's trusted fingerprint.")
        print("Enter the printer password here if prompted. If Plink says 'Access granted. Press Return', press Enter.")
        print("Keep this window open while using the lab.", flush=True)
        result = subprocess.run([executable, "-ssh", "-2", "-share", "-N", "-T", "-a", "-x", target])
        if result.returncode:
            raise RuntimeError(f"Printer sign-in ended with exit code {result.returncode}.")
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr, flush=True)
        if sys.stdin.isatty():
            input("Press Enter to close this window.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
