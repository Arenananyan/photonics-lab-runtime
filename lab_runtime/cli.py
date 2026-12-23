"""Local service entry point."""

import argparse
import ipaddress
import os
from pathlib import Path
import re

import uvicorn

from .api import app_for
from .device_mcp import DeviceClient
from .runner import Runner
from .science import Codex, ReplayScientist


def printer_host(path):
    """Resolve a single local host at startup. Never redirect a running experiment."""
    host = os.environ.get("LAB_PRINTER_HOST")
    if host is None:
        try:
            with path.open(encoding="utf-8-sig") as source:
                host = source.read(256).removesuffix("\n")
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"Cannot read printer host from {path}.") from exc
    if re.fullmatch(r"[0-9.]+", host):
        try:
            return str(ipaddress.IPv4Address(host))
        except ipaddress.AddressValueError:
            pass
    elif 0 < len(host) <= 253 and all(
        re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in host.split(".")
    ):
        return host
    raise ValueError("Specify one printer IPv4 address or hostname without a username, URL or port.")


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
    parser.add_argument("--printer-host-file", type=Path,
                        help="Read the printer IPv4 address or hostname once at startup. LAB_PRINTER_HOST overrides it.")
    args = parser.parse_args(argv)
    if args.mode == "hardware" and args.scientist == "replay":
        parser.error("The replay scientist is available only in simulation.")
    if args.mode == "hardware" and args.printer_host_file is not None:
        try:
            os.environ["SSH_HOST"] = printer_host(args.printer_host_file)
        except ValueError as exc:
            parser.error(str(exc))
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
