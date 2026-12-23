"""Private in-process MCP transport. The lab service alone owns the device server."""

import asyncio
import threading
from typing import Literal

from fastmcp import Client, FastMCP

from .cycle import OutletTarget, XY
from .devices import Devices
from .hardware.laser import PortName
from .manual_motion import ToolName, ToolTarget


def device_server(owner):
    server = FastMCP("Photonics lab equipment")

    @server.tool
    async def status(refresh: bool = False,
                     include: list[Literal["printer", "pump", "cameras", "raman"]] | None = None) -> dict:
        """Read instrument connectivity and available functions."""
        return await asyncio.to_thread(owner.call, "status", {"refresh": refresh, "include": include})

    @server.tool
    async def standalone_status() -> dict:
        """Check the configured port and controller ownership without opening the port."""
        return await asyncio.to_thread(owner.call, "standalone_status", {})

    @server.tool
    async def inventory(device: Literal["pump", "cameras", "raman"] | None = None) -> dict:
        """Enumerate local candidates without sending commands to unassigned devices."""
        return await asyncio.to_thread(owner.call, "inventory", {"device": device} if device else {})

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    async def read_laser_controller_id(port: PortName | None = None) -> dict:
        """Read the selected USB adapter's identity and matched local label without opening a serial port."""
        return await asyncio.to_thread(owner.call, "read_laser_controller_id", {"port": port})

    @server.tool
    async def lcu_visa(action: Literal["status", "prepare", "receive", "cancel"], ticket: str | None = None,
                       follow_adapter: bool = False) -> dict:
        """Resolve the saved USB adapter or legacy COM10 and consume at most one private receive permit."""
        return await asyncio.to_thread(owner.call, "lcu_visa", {"action": action, "ticket": ticket,
                                                               "follow_adapter": follow_adapter})

    @server.tool
    async def laser_status(adapter_id: str | None = None) -> dict:
        """Read USB descriptors and report whether a verified controller is available."""
        return await asyncio.to_thread(owner.call, "laser_status", {"adapter_id": adapter_id})

    @server.tool
    async def identify_laser_controller(port: str | None = None, check_id: str | None = None) -> dict:
        """Compare passive USB inventories without opening a connection."""
        return await asyncio.to_thread(owner.call, "identify_laser_controller", {"port": port, "check_id": check_id})

    @server.tool
    async def outlet_position(args: OutletTarget) -> dict:
        """Read the commissioned outlet shift and working height at one site."""
        return await asyncio.to_thread(owner.call, "outlet_position", args.model_dump())

    @server.tool
    async def permit() -> dict:
        """Read the cancellation generation for a pending physical step."""
        return await asyncio.to_thread(owner.call, "permit", {})

    @server.tool
    async def resolve_tool_coordinates(args: ToolTarget) -> dict:
        """Convert a tool's bed XY into printer coordinates using its current calibration."""
        return await asyncio.to_thread(owner.call, "resolve_tool_coordinates", args.model_dump())

    @server.tool
    async def tool_positions(tools: list[ToolName], targets_xy: list[XY]) -> dict:
        """Resolve XY, offsets and known site heights together without connecting hardware."""
        return await asyncio.to_thread(owner.call, "tool_positions", {"tools": tools, "targets_xy": targets_xy})

    @server.tool
    async def calibration_summary() -> dict:
        """Read offsets, pump limits and verified heights without opening devices."""
        return await asyncio.to_thread(owner.call, "calibration_summary", {})

    @server.tool
    async def preview(args: dict) -> dict:
        """Preview a checked printer route for the requested manual move or slide operation."""
        return await asyncio.to_thread(owner.call, "preview", args)

    @server.tool
    async def clear_motion_mesh(plan: dict, run_id: str) -> dict:
        """Unload active bed compensation to prepare a fresh manual motion preview."""
        return await asyncio.to_thread(owner.call, "clear_motion_mesh", {"plan": plan, "run_id": run_id})

    @server.tool
    async def move(
        plan: dict, leg: str, generation: int, run_id: str | None = None
    ) -> dict:
        """Execute exactly one runner-approved leg of a signed device preview."""
        return await asyncio.to_thread(
            owner.call,
            "move",
            {
                "plan": plan,
                "leg": leg,
                "generation": generation,
                "run_id": run_id or plan.get("device_run_id"),
            },
        )

    @server.tool
    async def dispense(plan: dict, generation: int, run_id: str | None = None, leg: str | None = None) -> dict:
        """Execute a bounded board-timed pulse at the verified deposition pose."""
        return await asyncio.to_thread(
            owner.call,
            "dispense",
            {
                "plan": plan,
                "generation": generation,
                "leg": leg,
                "run_id": run_id or plan.get("device_run_id"),
            },
        )

    @server.tool
    async def acquire_spectrum(plan: dict, generation: int, run_id: str, leg: str) -> dict:
        """Read exactly one spectrum for this signed preview and leg."""
        return await asyncio.to_thread(owner.call, "acquire_spectrum",
                                       {"plan": plan, "generation": generation, "run_id": run_id, "leg": leg})

    @server.tool
    async def stop_spectrum() -> dict:
        """Cancel the current detector permit without interrupting the printer or Nano."""
        return await asyncio.to_thread(owner.call, "stop_spectrum", {})

    @server.tool
    async def capture(args: dict) -> dict:
        """Acquire a paired stereo exposure with pose and timing evidence."""
        return await asyncio.to_thread(owner.call, "capture", args)

    @server.tool
    async def capture_raw_pair(run_id: str, exposure_stops: int | None = None,
                               exposure_log2_s: int | None = None) -> dict:
        """Acquire two fresh lab camera images at the current position."""
        args = {"run_id": run_id}
        if exposure_stops is not None:
            args["exposure_stops"] = exposure_stops
        if exposure_log2_s is not None:
            args["exposure_log2_s"] = exposure_log2_s
        return await asyncio.to_thread(owner.call, "capture_raw_pair", args)

    @server.tool
    async def camera_exposure_status() -> dict:
        """Read exposure capabilities and the current setting for the assigned camera pair."""
        return await asyncio.to_thread(owner.call, "camera_exposure_status", {})

    @server.tool
    async def stop_channel(channel: int) -> dict:
        """Stop one idle or unreserved Nano channel."""
        return await asyncio.to_thread(owner.call, "stop_channel", {"channel": channel})

    @server.tool
    async def all_off() -> dict:
        """Stop all Nano outputs."""
        return await asyncio.to_thread(owner.call, "all_off", {})

    @server.tool
    async def stop_motion() -> dict:
        """Interrupt physical movement by requesting Klipper emergency shutdown."""
        return await asyncio.to_thread(owner.call, "stop_motion", {})

    return server


class DeviceClient:
    def __init__(self, mode, data_dir):
        self.owner = Devices(mode, data_dir)
        self.server = device_server(self.owner)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(
            target=self.loop.run_forever, daemon=True, name="equipment-mcp"
        )
        self.thread.start()
        self.closed = False

    async def _call(self, name, args):
        # A new lightweight in-memory transport per call permits a pump stop while an
        # independent movement is awaiting confirmation. All transports share one owner.
        async with Client(self.server) as client:
            arguments = {"args": args} if name in {"capture", "preview", "resolve_tool_coordinates", "outlet_position"} else args
            result = await client.call_tool(name, arguments)
            return result.data

    def call(self, name, args=None):
        if self.closed:
            raise RuntimeError("Device MCP client closed.")
        return asyncio.run_coroutine_threadsafe(
            self._call(name, args or {}), self.loop
        ).result()

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.owner.close()
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
                self.thread.join()
                self.loop.close()
