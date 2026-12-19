"""Small operator calls composed from the same journal, planner and approval path."""

from typing import Annotated, Literal

from fastmcp import Context
from mcp_types import InputRequiredResult
from pydantic import Field, StrictBool

from . import shortcuts
from .api import Command, READ_ONLY
from .connections import Language, inventory_report
from .cycle import CIRCLE_SEGMENTS, MAX_CIRCLE_SEGMENTS, CycleSpeeds, DropletRecipe, DropletSettings, XY, XYZ, ordered_moves
from .hardware.printer_policy import MAX_ABSOLUTE_XY_SPEED, MAX_Z_SPEED, number
from .manual_motion import HOME_XYZ, ToolName, ToolTarget
from .optics import CAPTURE_POSE
from .operator_camera import register_camera_tools
from .operator_runs import register_run_tools
from .operator_spectra import register_spectral_tools
from .tool_catalog import register_catalog

Channel = Annotated[int, Field(strict=True, ge=1, le=4)]
Coordinate = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Tools = Annotated[list[ToolName], Field(min_length=1, max_length=6)]
ALL_TOOLS = ["nozzle", "pump_1", "pump_2", "pump_3", "pump_4", "raman"]


def register_operator_tools(mcp, service, start, brief, images, text_result):
    runner = service.runner

    def discover(device, field, language):
        report = inventory_report(runner.devices.call("inventory", {"device": device}), language)
        return {k: v for k, v in report.items()
                if k in ("mode", "platform", field, "issues", "messages", "scanned_at")}

    @mcp.tool(annotations=READ_ONLY)
    def list_cameras(language: Language = "en") -> dict:
        """Which cameras are connected and which are assigned? Enumerate cameras only without opening video."""
        return discover("cameras", "cameras", language)

    @mcp.tool(annotations=READ_ONLY)
    def list_pump_ports(language: Language = "en") -> dict:
        """List serial port candidates and the configured Nano port without opening or assigning any port."""
        return discover("pump", "serial_ports", language)

    @mcp.tool(annotations=READ_ONLY)
    def list_spectrometers(language: Language = "en") -> dict:
        """Discover AvaSpec devices and serial numbers without opening other equipment."""
        return discover("raman", "spectrometers", language)

    def probe(device, refresh):
        runner.workbench.check_process()
        raw, ages = service.snapshots.probe(runner, [device], fresh=refresh, reuse=True)
        return {"mode": runner.mode, "cached_seconds": ages.get(device, 0),
                "reservation": shortcuts.reservation(runner.store), **raw[device]}

    @mcp.tool(annotations=READ_ONLY)
    def printer_status(refresh: bool = False) -> dict:
        """Printer only. Position, homed axes, travel limits, mesh and motion blockers. Cache up to 5 s."""
        return probe("printer", refresh)

    @mcp.tool(annotations=READ_ONLY)
    def printer_position() -> dict:
        """Read fresh printer XYZ in mm without contacting the Nano, cameras or spectrometer."""
        state = probe("printer", True)
        if not state.get("connected"):
            return state
        return {k: state[k] for k in ("mode", "connected", "pose", "homed_axes", "at_capture_pose", "motion_issue")
                if k in state} | {"xyz_mm": state["pose"], "home_xyz_mm": list(HOME_XYZ)}

    @mcp.tool(annotations=READ_ONLY)
    def bed_mesh_status() -> dict:
        """Read active compensation, saved profile name and whether unloading can be previewed."""
        state = probe("printer", True)
        if not state.get("connected"):
            return state
        return {"mode": runner.mode, "bed_mesh": state.get("bed_mesh"), "xyz_mm": state["pose"],
                "motion_issue": state.get("motion_issue"), "motion_detail": state.get("motion_detail")}

    @mcp.tool(annotations=READ_ONLY)
    def pump_status(channel: Channel | None = None, refresh: bool = False) -> dict:
        """Check only the Nano. Report port, firmware, channels, pulse and available output feedback."""
        data = probe("pump", refresh)
        if channel is not None:
            data["channel"] = channel
            data["channel_available"] = bool(data.get("connected") and channel in data.get("channels", []))
        return data

    @mcp.tool(annotations=READ_ONLY)
    def camera_status(refresh: bool = False) -> dict:
        """Check both assigned cameras, raw and registered capture support and calibration without taking pictures."""
        return probe("cameras", refresh)

    @mcp.tool(annotations=READ_ONLY)
    def raman_status(refresh: bool = False) -> dict:
        """Check only detector serials, acquisition availability and AvaSoft status. Does not acquire a spectrum."""
        return probe("raman", refresh)

    @mcp.tool(annotations=READ_ONLY)
    def calibration_summary() -> dict:
        """Read all tool shifts, known pump heights and limits, home, camera pose and speed ceilings. No probes."""
        return {**runner.devices.call("calibration_summary", {}),
                "home_xyz_mm": list(HOME_XYZ), "camera_xyz_mm": list(CAPTURE_POSE),
                "max_speeds_mm_s": {"xy": MAX_ABSOLUTE_XY_SPEED, "z": MAX_Z_SPEED},
                "note": "Site Z overrides default Z. Null means unverified. A preview checks actual route and pulse limits."}

    @mcp.tool(annotations=READ_ONLY)
    def tool_locations(printer_xyz: XYZ | None = None, tools: Tools | None = None) -> dict:
        """Where are the tips over the bed? Add offsets to supplied printer XYZ or a fresh printer pose."""
        if printer_xyz is None:
            stage = probe("printer", True)
            if not stage.get("connected") or not stage.get("pose"):
                return {"mode": runner.mode, "printer": stage, "positions_available": False}
            pose = stage["pose"]
        else:
            pose = printer_xyz
        result = runner.devices.call("tool_positions", {"tools": tools or ALL_TOOLS, "targets_xy": []})
        for row in result["tools"].values():
            if "error" not in row:
                row["bed_xy_mm"] = [number(v + d, "Tool position")
                                    for v, d in zip(pose[:2], row["offset_from_nozzle_xy_mm"], strict=True)]
        return {"mode": runner.mode, "printer_xyz_mm": pose, "tools": result["tools"],
                "source": "supplied" if printer_xyz is not None else "printer", "route_checked": False,
                "convention": "Bed XY = printer XY plus offset. Printer Z is not the outlet clearance."}

    @mcp.tool(annotations=READ_ONLY)
    def pump_position(channel: Channel, target_xy: XY) -> dict:
        """Find printer XY and commissioned working Z for one pump at one bed XY. No movement."""
        values = runner.devices.call("outlet_position", {"channel": channel, "target_xy": target_xy})
        return {"mode": runner.mode, "channel": channel, "target_xy_mm": target_xy,
                "route_checked": False, **values}

    @mcp.tool
    async def preview_move_axes(ctx: Context, x: Coordinate | None = None, y: Coordinate | None = None,
                                z: Coordinate | None = None, speeds: CycleSpeeds | None = None,
                                without_nano: bool = False, clear_saved_mesh: bool = False,
                                language: Language = "en") -> dict | InputRequiredResult:
        """Set only specified absolute nozzle axes in mm. Other axes keep their measured position. Preview only."""
        axes = {axis: value for axis, value in zip("xyz", (x, y, z)) if value is not None}
        if not axes:
            raise ValueError("Specify at least one of x, y or z.")
        return brief(await start(Command(action="move_axes", axes=axes, speeds=speeds, language=language,
                                         without_nano=without_nano, clear_saved_mesh=clear_saved_mesh), ctx))

    async def dry_path(ctx, steps, speeds, language, without_nano, return_home):
        if return_home:
            steps.append({"action": "home"})
        cmd = Command(action="custom_cycle", steps=steps, speeds=speeds, language=language,
                      without_nano=without_nano, return_home=return_home)
        return brief(await start(cmd, ctx))

    @mcp.tool
    async def preview_waypoints(targets_xyz: Annotated[list[XYZ], Field(min_length=1, max_length=99)],
                                ctx: Context, tool: Literal["nozzle", "raman"] = "nozzle",
                                speeds: CycleSpeeds | None = None, language: Language = "en",
                                without_nano: StrictBool = False,
                                return_home: StrictBool = True,
                                continuous: StrictBool = True) -> dict | InputRequiredResult:
        """Preview a continuous dry path through ordered XYZ points with one approval.
        Use for open lines, curves, polygons and other shapes. Repeat the first point to close a path.
        Same-height XY moves at Z >= 20 mm run together. Height changes and clearance moves keep checks.
        Set continuous=false only for a verified stop at each point.
        Use without_nano=true for explicit printer-only travel with pump power disconnected.
        Set return_home=false to finish at the last point. Never request one approval per point."""
        steps = [{"action": "move", "tool": tool, "target_xyz": xyz} for xyz in targets_xyz]
        return await dry_path(ctx, ordered_moves(steps, continuous), speeds, language, without_nano, return_home)

    @mcp.tool
    async def preview_circle(center_xyz: XYZ, radius_mm: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)],
                             ctx: Context, segments: Annotated[int, Field(strict=True, ge=3, le=MAX_CIRCLE_SEGMENTS)] = CIRCLE_SEGMENTS,
                             visit_center: StrictBool = False, clockwise: StrictBool = False,
                             tool: Literal["nozzle", "raman"] = "nozzle", speeds: CycleSpeeds | None = None,
                             language: Language = "en", without_nano: StrictBool = False,
                             return_home: StrictBool = True) -> dict | InputRequiredResult:
        """Preview a continuous dry circle with ONE approval. No stops between rim segments.
        Use absolute Z >= 20 mm. Start at center X + radius, counterclockwise by default.
        Use visit_center=true to pass through the center first. Never split a circle into point moves.
        For explicit printer-only operation use without_nano=true with all pump power disconnected.
        Set return_home=false to finish on the rim. Review any automatic clearance lifts."""
        steps = [{"action": "circle", "tool": tool, "center_xyz": center_xyz, "radius_mm": radius_mm,
                  "segments": segments, "clockwise": clockwise, "visit_center": visit_center}]
        return await dry_path(ctx, steps, speeds, language, without_nano, return_home)

    async def position(ctx, tool, xy, z, speeds, language, isolated=False, clear_mesh=False):
        target = ToolTarget(tool=tool, x=xy[0], y=xy[1], z=z)
        cmd = Command(action="head_move", target=target, speeds=speeds, language=language,
                      without_nano=isolated, clear_saved_mesh=clear_mesh)
        return brief(await start(cmd, ctx))

    @mcp.tool
    async def preview_camera_position(ctx: Context, speeds: CycleSpeeds | None = None, without_nano: bool = False,
                                      clear_saved_mesh: bool = False, language: Language = "en") -> dict | InputRequiredResult:
        """Preview moving to the calibrated camera pose and staying there. No photo or pump action.
        Use without_nano=true to skip Nano communication with USB connected and pump motor power disconnected."""
        return await position(ctx, "nozzle", CAPTURE_POSE[:2], CAPTURE_POSE[2], speeds, language,
                              without_nano, clear_saved_mesh)

    @mcp.tool
    async def preview_pump_position(channel: Channel, target_xy: XY, ctx: Context, z: Coordinate | None = None,
                                    speeds: CycleSpeeds | None = None, language: Language = "en") -> dict | InputRequiredResult:
        """Position one pump without a pulse. Use supplied absolute Z or the commissioned Z for this exact XY."""
        if z is None:
            site = runner.devices.call("outlet_position", {"channel": channel, "target_xy": target_xy})
            z = site.get("working_z_mm")
            if z is None:
                raise ValueError("No working height for this pump at this site. Supply a verified absolute printer Z.")
        return await position(ctx, f"pump_{channel}", target_xy, z, speeds, language)

    @mcp.tool
    async def preview_raman_position(target_xyz: XYZ, ctx: Context, speeds: CycleSpeeds | None = None,
                                     without_nano: bool = False, language: Language = "en") -> dict | InputRequiredResult:
        """Preview positioning the Raman spot and staying there. No spectrum acquisition or laser control.
        Use without_nano=true to skip Nano communication with USB connected and pump motor power disconnected."""
        return await position(ctx, "raman", target_xyz[:2], target_xyz[2], speeds, language, without_nano)

    @mcp.tool
    def stop_pump(channel: Channel) -> dict:
        """Stop a specific Nano channel. Interrupting an active dose holds the run and requests all outputs off."""
        return service.stop_pump(channel)

    @mcp.tool
    async def preview_droplet(channel: Channel, ctx: Context, recipe: DropletRecipe | None = None,
                               target_xy: XY | None = None, speeds: CycleSpeeds | None = None,
                               language: Language = "en") -> dict | InputRequiredResult:
        """Preview one droplet from this run's recipe. At current position if no XY or at calibrated XY then home."""
        settings = {str(channel): recipe} if recipe else None
        if target_xy is not None:
            steps = [{"action": "droplet", "channel": channel, "target_xy": target_xy}, {"action": "home"}]
            return brief(await start(Command(action="custom_cycle", steps=steps, speeds=speeds, language=language,
                                             droplet_settings=settings), ctx))
        if speeds is not None:
            raise ValueError("A stationary drop uses no travel speeds. Provide target_xy for positioning.")
        # Derive the timed pulse only after this run's recipe has been supplied, including via elicitation.
        def manual(command, *, require_speeds):
            if command.droplet_settings:
                drop = command.droplet_settings[str(channel)]
                command = command.model_copy(update={"power_pct": drop.power_pct, "seconds": drop.seconds})
            return service.act(command, require_speeds=require_speeds)

        cmd = Command(action="manual_pump", channel=channel, droplet_settings=settings, language=language)
        return brief(await start(cmd, ctx, execute=manual))

    @mcp.tool
    async def preview_pump_sequence(target_xy: XY, channels: Annotated[list[Channel], Field(min_length=1, max_length=99)],
                                    ctx: Context, droplet_settings: DropletSettings | None = None,
                                    speeds: CycleSpeeds | None = None, photo_after: bool = False,
                                    language: Language = "en") -> dict | InputRequiredResult:
        """One droplet per listed pump at the same bed XY, in order, then home. Repeat a channel for multiple drops."""
        steps = [{"action": "droplet", "channel": channel, "target_xy": target_xy} for channel in channels]
        if photo_after:
            steps.append({"action": "camera_pair"})
        steps.append({"action": "home"})
        return brief(await start(Command(action="custom_cycle", steps=steps, speeds=speeds, language=language,
                                         droplet_settings=droplet_settings), ctx))

    register_camera_tools(mcp, service, start, brief, images, text_result)
    register_run_tools(mcp, service, start, brief)
    register_spectral_tools(mcp, service)
    register_catalog(mcp, service)
