"""Camera commands for browser video, saved evidence, geometry and reviewed targets."""

import asyncio
from pathlib import Path
from typing import Annotated, Literal

import cv2
import numpy as np
from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp_types import InputRequiredResult
from pydantic import Field

from .api import Command, READ_ONLY, CameraSelection
from .camera_targets import (CaptureID, DropletRims, GlassCorners, Pixel, _read_raw_pair,
                             measure_saved_targets, target_profile_path)
from .camera_recalibration import recalibrate
from .connections import Language
from .cycle import CycleSpeeds, DropletRecipe, SpectrumSettings, XY
from .manual_motion import ToolName, ToolTarget
from .shortcuts import latest_raw_pair, brief_run
from .vision_vendor.target_registration import load_target_profile, register_target_pair

DropId = Annotated[int, Field(strict=True, ge=1, le=64)]
DropIds = Annotated[list[DropId], Field(min_length=1, max_length=64)]
Height = Annotated[float, Field(strict=True, allow_inf_nan=False)]


def measured_drops(runner, run_id, capture_id, drop_ids, corners, rims):
    if len(set(drop_ids)) != len(drop_ids):
        raise ValueError("Select each reviewed droplet only once.")
    result, _ = measure_saved_targets(runner, run_id, capture_id, corners, rims)
    by_id = {d["id"]: d for d in result["drops"]}
    selected = []
    for ident in drop_ids:
        drop = by_id.get(ident)
        if not drop or drop["status"] != "matched" or not drop["bed_xy_mm"]:
            raise ValueError(f"Droplet {ident} is missing or ambiguous. Review this pair before targeting.")
        selected.append({"id": ident, "bed_xy_mm": drop["bed_xy_mm"],
                         "view_difference_mm": drop["view_difference_mm"]})
    return {"run_id": run_id, "capture_id": capture_id, "drops": selected,
            "frame_times": result["frame_times"], "rim_source": result["rim_source"],
            "calibration_revision": result["registration"]["calibration_revision"]}


def plane_transform(runner, run_id, capture_id, camera, points, inverse):
    evidence, frames = _read_raw_pair(runner, run_id, capture_id)
    reg = register_target_pair(frames, evidence["camera_ids"], target_profile_path(runner.root))
    i = camera - 1
    matrix = np.asarray(reg["pixel_to_bed_xy_mm"][i], np.float64)
    corners = np.float32([a["xy_mm"] if inverse else a["pixels"][i] for a in reg["anchors"]])
    if any(cv2.pointPolygonTest(corners, tuple(p), True) < -1e-4 for p in points):
        raise ValueError("Every point must lie inside the A–D quadrilateral for this view.")
    if inverse:
        matrix = np.linalg.inv(matrix)
    coords = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    if not np.isfinite(coords).all() or np.any(np.abs(coords[:, 2]) < 1e-10):
        raise ValueError("Cannot project these points onto the calibrated plane.")
    mapped = (coords[:, :2] / coords[:, 2:]).tolist()
    return {"mode": runner.mode, "run_id": run_id, "capture_id": capture_id, "camera": camera,
            "bed_xy_mm": points if inverse else mapped, "pixels": mapped if inverse else points,
            "calibration_revision": reg["calibration_revision"], "route_checked": False,
            "note": "Bed plane only. This does not measure height or verify stereo correspondence."}


def register_camera_tools(mcp, service, start, brief, images, text_result):
    runner = service.runner

    @mcp.tool(annotations=READ_ONLY)
    def live_camera_status() -> dict:
        """Read whether the assigned local pair is streaming and its frame-pair count. Does not open cameras."""
        return runner.live.status()

    @mcp.tool
    def stop_live_cameras() -> dict:
        """Stop the local lab pair on request. Browser-selected cameras can only be stopped in their tab."""
        stopped = runner.live.stop()
        return {**runner.live.status(), "stopped": stopped,
                "browser": "For independently selected browser inputs, click Stop cameras in that tab."}

    @mcp.tool(title="Open live camera viewer")
    def live_camera_view(open_browser: bool = False) -> dict:
        """Link the local live viewer for one or two cameras. Set open_browser only on an explicit open request."""
        path = Path(__file__).with_name("mcp_ui") / "Photonics Live.html"
        if not path.is_file():
            raise ValueError("The standalone Photonics Live HTML viewer is unavailable on this installation.")
        uri = service.viewer_url or path.resolve().as_uri()
        launched = False
        if open_browser:
            import webbrowser
            try:
                launched = webbrowser.open_new_tab(uri)
            except (OSError, webbrowser.Error):
                pass
        assigned = bool(service.viewer_url and runner.live.available)
        return {"mode": runner.mode, "path": path.resolve().as_posix(), "uri": uri, "lab_pair": assigned,
                "browser_launch_requested": bool(launched),
                "instructions": "Click View lab pair to see the two assigned cameras, then Stop cameras to release them."
                                if assigned else "Open the HTML file on the camera computer. Click Start cameras and allow video. "
                                "Stop cameras in that tab to release them. The browser uses local devices, even in simulation."}

    @mcp.tool(annotations=READ_ONLY)
    def camera_calibration() -> dict:
        """Read saved A–D bed coordinates, camera order and expected pixels. Does not recalibrate or capture."""
        path = target_profile_path(runner.root)
        if not path.is_file():
            return {"mode": runner.mode, "configured": False, "message": "No A–D profile installed."}
        ids, world, expected, _, revision = load_target_profile(path)
        return {"mode": runner.mode, "configured": True, "camera_ids": ids, "calibration_revision": revision,
                "anchors": [{"mark": name, "xy_mm": world[i].tolist(),
                             "pixels": [view[i].tolist() for view in expected]} for i, name in enumerate("ABCD")]}

    @mcp.tool(annotations={"idempotentHint": False, "openWorldHint": False})
    def calibrate_cameras(
        confirm_revision: Annotated[str, Field(pattern="^[a-f0-9]{64}$")] | None = None,
    ) -> dict:
        """Refit the existing A-D bed calibration from the two latest consecutive raw camera pairs.
        Use camera_view twice at the stationary camera pose with all four marks visible.
        Omit confirm_revision for a preview. Check both images, A-D order and the known bed XY.
        Only when recalibration is requested, pass the proposed_revision as confirm_revision
        to back up and save that fit. No capture, motion, pump communication or height calibration."""
        with runner.store.lock:
            result = recalibrate(runner, confirm_revision)
            if result["saved"]:
                service.snapshots.clear()
            return result

    def detect(source, feature, camera):
        if source == "latest":
            run, pair = latest_raw_pair(runner.store)
        else:
            run = service.act(Command(action="capture_camera_pair"))["run"]
            if run["status"] != "completed":
                return text_result(brief_run(run))
            pair = run["observations"][0]
        return images(run, pair, camera=camera, source=source, detect=feature)

    @mcp.tool
    def detect_markers(source: Literal["fresh", "latest"] = "fresh", camera: CameraSelection = "both") -> ToolResult:
        """Find A, B, C and D in both images. Return bed XY, measured pixels and match scores. No profile changes."""
        return detect(source, "markers", camera)

    @mcp.tool
    def detect_glass(source: Literal["fresh", "latest"] = "fresh", camera: CameraSelection = "both") -> ToolResult:
        """Locate the glass slide in a raw pair and show its center and outlines without moving the printer."""
        return detect(source, "glass", camera)

    @mcp.tool
    def detect_droplets(source: Literal["fresh", "latest"] = "fresh", camera: CameraSelection = "both") -> ToolResult:
        """Locate glass and number stereo-matched droplets, with XY in mm and view disagreement. No dispensing."""
        return detect(source, "droplets", camera)

    @mcp.tool(annotations=READ_ONLY)
    def pixels_to_bed(run_id: CaptureID, capture_id: CaptureID, camera: Literal[1, 2],
                      pixels: Annotated[list[Pixel], Field(min_length=1, max_length=100)]) -> dict:
        """Convert original image pixels to bed XY in mm using A–D in the specified saved raw pair."""
        return plane_transform(runner, run_id, capture_id, camera, pixels, False)

    @mcp.tool(annotations=READ_ONLY)
    def bed_to_pixels(run_id: CaptureID, capture_id: CaptureID, camera: Literal[1, 2],
                      targets_xy: Annotated[list[XY], Field(min_length=1, max_length=100)]) -> dict:
        """Project bed XY points into the original pixels of one saved view inside the A–D region."""
        return plane_transform(runner, run_id, capture_id, camera, targets_xy, True)

    @mcp.tool(annotations={"idempotentHint": False, "openWorldHint": False})
    def raise_camera_exposure(stops: Annotated[int, Field(strict=True, ge=1, le=4)] = 1) -> ToolResult:
        """Brighten both cameras by 1–4 stops from a common readback and show the verified pair. Do not auto-retry."""
        with runner.store.lock:
            runner.require_idle_lab()
            state = runner.devices.call("camera_exposure_status", {})
            cameras = state.get("cameras", [])
            if len(cameras) != 2 or not all(c.get("supported") for c in cameras):
                raise ValueError("Exposure control is unavailable for this camera pair.")
            baseline = state.get("selected_targets") or {}
            values = [baseline.get(c["id"], c["value_log2_s"]) for c in cameras]
            if values[0] != values[1]:
                raise ValueError("The cameras have different settings. Choose an explicit common level in camera_view.")
            target = values[0] + stops
            for c in cameras:
                if (not -13 <= target <= -1 or not c["min_log2_s"] <= target <= c["max_log2_s"]
                        or (target - c["min_log2_s"]) % max(1, c["step_log2_s"])):
                    raise ValueError("Requested exposure is outside a camera's supported steps.")
            created = runner.create("Raise exposure and capture a raw camera pair", protocol="capture_camera_pair",
                                    exposure_log2_s=target)
        runner.tick(initial_run=created["id"])
        run = runner.store.get(created["id"])
        if run["status"] != "completed":
            return text_result(brief_run(run))
        return images(run, run["observations"][0], source="fresh")

    @mcp.tool
    async def preview_camera_capture(ctx: Context, registered: bool = False, speeds: CycleSpeeds | None = None,
                                     language: Language = "en") -> dict | InputRequiredResult:
        """Preview going to the camera pose, taking a raw pair or a registered observation, then returning home."""
        steps = [{"action": "capture" if registered else "camera_pair"}, {"action": "home"}]
        return brief(await start(Command(action="custom_cycle", steps=steps, speeds=speeds, language=language), ctx))

    async def targets(run_id, capture_id, ids, corners, rims):
        return await asyncio.to_thread(measured_drops, runner, run_id, capture_id, ids, corners, rims)

    async def preview(cmd, ctx, evidence):
        result = brief(await start(cmd, ctx))
        if isinstance(result, dict):
            result["source_pair"] = evidence
        return result

    @mcp.tool
    async def preview_target_move(run_id: CaptureID, capture_id: CaptureID, tool: ToolName, z: Height,
                                  ctx: Context, drop_id: DropId | None = None,
                                  speeds: CycleSpeeds | None = None, without_nano: bool = False,
                                  glass_corners_px: GlassCorners | None = None,
                                  droplet_rims_px: DropletRims | None = None,
                                  language: Language = "en") -> dict | InputRequiredResult:
        """Preview positioning over a reviewed matched droplet, or glass center if no drop_id. No pulse or reading."""
        if drop_id is None:
            if droplet_rims_px:
                raise ValueError("Specify drop_id to use droplet traces.")
            measurement, _ = await asyncio.to_thread(measure_saved_targets, runner, run_id, capture_id,
                                                      glass_corners_px, [])
            xy = measurement["glass_center_xy"]
            source = {"run_id": run_id, "capture_id": capture_id, "glass_center_xy_mm": xy,
                      "frame_times": measurement["frame_times"],
                      "calibration_revision": measurement["registration"]["calibration_revision"]}
        else:
            source = await targets(run_id, capture_id, [drop_id], glass_corners_px, droplet_rims_px)
            xy = source["drops"][0]["bed_xy_mm"]
        cmd = Command(action="head_move", target=ToolTarget(tool=tool, x=xy[0], y=xy[1], z=z), speeds=speeds,
                      without_nano=without_nano, language=language)
        return await preview(cmd, ctx, source)

    @mcp.tool
    async def preview_dispense_on_droplets(
        run_id: CaptureID, capture_id: CaptureID, drop_ids: DropIds,
        channel: Annotated[int, Field(strict=True, ge=1, le=4)], ctx: Context,
        power_pct: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None,
        seconds: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] | None = None,
        recipe: DropletRecipe | None = None, speeds: CycleSpeeds | None = None,
        glass_corners_px: GlassCorners | None = None, droplet_rims_px: DropletRims | None = None,
        photo_after: bool = False, language: Language = "en",
    ) -> dict | InputRequiredResult:
        """Preview a pulse at each selected matched droplet, then home. Supply both power and seconds or neither
        for one droplet. Use the same pair and any reviewed traces. Verify the slide has not moved."""
        if (power_pct is None) != (seconds is None):
            raise ValueError("Supply both power_pct and seconds for a timed pulse or neither for a droplet.")
        source = await targets(run_id, capture_id, drop_ids, glass_corners_px, droplet_rims_px)
        steps = []
        for drop in source["drops"]:
            item = {"action": "droplet", "channel": channel, "target_xy": drop["bed_xy_mm"]}
            if power_pct is not None:
                item.update(action="pump", power_pct=power_pct, seconds=seconds)
            steps.append(item)
        if photo_after:
            steps.append({"action": "camera_pair"})
        steps.append({"action": "home"})
        cmd = Command(action="custom_cycle", steps=steps, speeds=speeds, language=language,
                      droplet_settings={str(channel): recipe} if recipe else None)
        return await preview(cmd, ctx, source)

    @mcp.tool
    async def preview_raman_on_droplets(
        run_id: CaptureID, capture_id: CaptureID, drop_ids: DropIds, z: Height,
        settings: SpectrumSettings, ctx: Context, speeds: CycleSpeeds | None = None,
        glass_corners_px: GlassCorners | None = None, droplet_rims_px: DropletRims | None = None,
        language: Language = "en",
    ) -> dict | InputRequiredResult:
        """Preview raw detector readings at verified droplet locations and absolute Z, then home.
        Confirm unchanged placement and physical emission off throughout. For a sample use get_raman_sop."""
        source = await targets(run_id, capture_id, drop_ids, glass_corners_px, droplet_rims_px)
        steps = [{"action": "spectrum", "target_xyz": [*d["bed_xy_mm"], z], **settings.model_dump(exclude_none=True)}
                 for d in source["drops"]]
        steps.append({"action": "home"})
        return await preview(Command(action="custom_cycle", steps=steps, speeds=speeds, language=language), ctx, source)
