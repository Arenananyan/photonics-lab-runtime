"""Local service entry point."""

import argparse
import os
from pathlib import Path

import uvicorn

from .api import app_for
from .device_mcp import DeviceClient
from .runner import Runner
from .science import Codex, ReplayScientist


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=["simulation", "hardware"], default="simulation"
    )
    parser.add_argument("--scientist", choices=["codex", "replay"], default="codex")
    parser.add_argument("--port", type=int, default=8874)
    interface = parser.add_mutually_exclusive_group()
    interface.add_argument("--mcp-only", dest="mcp_only", action="store_true", default=True,
                           help="Serve local MCP tools and the local camera viewer without the dashboard (default).")
    interface.add_argument("--with-dashboard", dest="mcp_only", action="store_false",
                           help="Also enable the legacy browser interface and its local REST API.")
    parser.add_argument("--data", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.mode == "hardware" and args.scientist == "replay":
        parser.error("The replay scientist is available only in simulation.")
    root = (
        args.data
        or Path(
            os.getenv(
                "LAB_DATA_DIR",
                Path.home()
                / "Library/Application Support/PhotonicsAI Lab Runtime"
                / args.mode,
            )
        )
    ).expanduser()
    devices = DeviceClient(args.mode, root)
    try:
        runner = Runner(
            root,
            args.mode,
            devices,
            Codex() if args.scientist == "codex" else ReplayScientist(),
        )
    except BaseException:
        devices.close()
        raise
    uvicorn.run(app_for(runner, mcp_only=args.mcp_only, port=args.port), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
