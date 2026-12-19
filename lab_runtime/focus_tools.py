"""Chat entry points for the reviewed automatic focus sweep and offline comparisons."""

import json
from typing import Annotated

import numpy as np
from fastmcp import Context
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from mcp_types import InputRequiredResult
from pydantic import Field, StrictBool

from .api import Command, READ_ONLY, laser_blocked, speed_request
from .camera_targets import CaptureID
from .connections import Language
from .cycle import CycleSpeeds, Step
from .hardware.printer_policy import POSITION_TOLERANCE
from .raman_focus import Band, FocusSweep, Height, Label
from .spectra import read_record


class SavedHeight(Step):
    run_id: CaptureID
    spectrum_id: CaptureID | None = None
    z_mm: Height = Field(description="Recorded absolute printer Z, in mm, for this scan.")


def _saved(runner, run_id, spectrum_id=None):
    run = runner.store.get(run_id)
    if run.get("chat_deleted") or run["status"] != "completed":
        raise ValueError("Choose a completed recording.")
    if not spectrum_id and sum(o.get("kind") == "spectrum" for o in run["observations"]) != 1:
        raise ValueError("Specify the exact spectrum ID when a run contains several scans.")
    return read_record(runner.root, run, spectrum_id)


def _response(results, mode, **metadata):
    from .focus_analysis import MIN_SEPARATION, MIN_SNR, plot_focus
    summary = {
        "mode": mode, "synthetic": mode == "simulation", **metadata, "targets": results,
        "metric": "Local baseline-corrected height of one common peak divided by robust detector noise.",
        "screening": {"min_snr_at_two_heights": MIN_SNR, "relative_tie_margin": MIN_SEPARATION},
        "limits": ("The simulator uses a synthetic focal surface. Never transfer these heights to the bench."
                   if mode == "simulation" else
                   "The score measures spectral contrast. Confirm the selected feature belongs to the sample. "
                   "Without recorded positions and exposure feedback, comparisons are descriptive only."),
    }
    images = [Image(data=plot_focus(results[i:i+4], mode, start=i), format="png")
              for i in range(0, len(results), 4)]
    return ToolResult(content=[json.dumps(summary, ensure_ascii=False), *images], structured_content=summary)


def register_focus_tools(mcp, service, start, brief):
    runner = service.runner

    @mcp.tool(title="Preview an automatic Raman focus sweep")
    async def preview_raman_focus(sweep: FocusSweep, ctx: Context, speeds: CycleSpeeds | None = None,
                                  without_nano: StrictBool = False, language: Language = "en") -> dict | InputRequiredResult:
        """Preview one approved 785 nm Z sweep per object and return home. Simulation only until a verified
        hardware laser controller is available. Never substitute manual scans or probe COM ports.
        Use each named target's bed target_xy and individually verified absolute printer verified_z_mm.
        Confirm both speeds. Supply settings with integration_ms, averages and an explicit laser controller_id
        and power_pct. Optional band_cm1 selects a sample peak. Name a matched bare glass target in
        glass_reference for subtraction at every Z. Show the review and use approve_revision once."""
        if runner.mode != "simulation":
            return laser_blocked(runner.mode)
        sweep.validate_mode(runner.mode)

        def prepare(cmd, *, require_speeds):
            if cmd.speeds is None:
                return speed_request(cmd.language)
            run = runner.create("Raman Z focus sweep", language, protocol="raman_focus",
                                focus=sweep, speeds=cmd.speeds, without_nano=cmd.without_nano)
            runner.tick(initial_run=run["id"])
            return {"run": runner.store.get(run["id"])}

        cmd = Command(action="custom_cycle", steps=sweep.moves(), speeds=speeds,
                      language=language, without_nano=without_nano)
        return brief(await start(cmd, ctx, execute=prepare))

    @mcp.tool(title="Show the measured Raman focus of each object", annotations=READ_ONLY)
    def read_raman_focus(run_id: CaptureID) -> ToolResult:
        """Show per-target signal-to-noise graphs and quality flags for a completed focus run.
        Only a separated interior maximum qualifies for a recommended measured Z. Never moves the stage."""
        from .focus_analysis import analyze_run
        run = runner.store.get(run_id)
        if run.get("chat_deleted") or run["status"] != "completed":
            raise ValueError("An incomplete sweep cannot determine focus.")
        return _response(analyze_run(runner.root, run), run["mode"], run_id=run_id,
                         settings=run["plan"]["focus"]["settings"])

    @mcp.tool(title="Compare saved Raman scans at different heights", annotations=READ_ONLY)
    def compare_raman_focus(name: Label, scans: Annotated[list[SavedHeight], Field(min_length=2, max_length=99)],
                            band_cm1: Band | None = None, background_run_id: CaptureID | None = None) -> ToolResult:
        """Compare archived measurements of one unchanged target at the same XY and laser setting.
        Specify verified Z for every scan. Use a single matched background if one was recorded.
        Scans without logged position or controlled exposure remain descriptive. Does not operate equipment."""
        from .focus_analysis import Reading, compare
        rows, location, registered = [], None, True
        for s in scans:
            record, columns = _saved(runner, s.run_id, s.spectrum_id)
            start = record.get("pose_before", {}).get("capture_pose")
            end = record.get("pose_after", {}).get("capture_pose")
            target = record.get("tool_target")
            if not start or not end or not target or not record.get("laser_exposure"):
                registered = False
            if any(abs(s.z_mm - xyz[2]) > POSITION_TOLERANCE for xyz in (start, end, target) if xyz):
                raise ValueError("The supplied height differs from the recorded one.")
            if start and end and not np.allclose(start, end, rtol=0, atol=POSITION_TOLERANCE):
                raise ValueError("The stage moved during a scan.")
            if target:
                if location is not None and not np.allclose(location, target[:2], rtol=0, atol=POSITION_TOLERANCE):
                    raise ValueError("Compare only one bed location at a time.")
                location = target[:2]
            rows.append(Reading(record, columns, s.z_mm))
        background = Reading(*_saved(runner, background_run_id)) if background_run_id else None
        result = compare(name, rows, band=band_cm1, background=background, registered=registered)
        return _response([result], rows[0].record["mode"], source_runs=[s.run_id for s in scans],
                         background_run_id=background_run_id, settings=rows[0].record["settings"])
