"""MCP entry points for local camera height references and per-object Raman search."""

import asyncio
import hashlib
import json
from typing import Annotated

from fastmcp import Context
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from mcp_types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from pydantic import Field

from .api import READ_ONLY
from .camera_targets import CaptureID
from .cycle import Step
from .lcu_sequence import Power
from .raman_height import ZObservation, ZReference, calibrate, estimate
from .raman_rehearsal import rehearse
from .raman_search import GlassReference, Lens, PowerPlan, SearchTarget, plan_next


class _PowerForm(Step):
    """MCP forms use scalar fields. Preserve the operator's order when parsing the optional list."""

    start_pct: Power = Field(title="Starting relative power (%)")
    alternatives: str = Field(default="", title="Other permitted percentages in order, separated by commas",
                              max_length=180, pattern=r"^(?:[0-9]{2,3}(?: *, *[0-9]{2,3})*)?$")
    max_scans: int = Field(default=9, ge=3, le=99, title="Maximum sample scans across all settings")

    def plan(self):
        levels = [int(p) for p in self.alternatives.split(",")] if self.alternatives else []
        return PowerPlan(start_pct=self.start_pct, alternatives_pct=levels, max_scans=self.max_scans)


async def _ask_power(ctx, target):
    message = (f"Raman focus for {target.name} at bed XY {target.target_xy} mm. Enter the starting relative "
               "power and any other operator-verified choices. Leave alternatives empty for fixed power. "
               "This only plans measurements. It cannot change the laser.")
    if ctx._is_modern_protocol():
        key = "raman_power_" + hashlib.sha256(target.model_dump_json().encode()).hexdigest()[:24]
        reply = (ctx.input_responses or {}).get(key)
        if reply is None:
            return InputRequiredResult(input_requests={key: ElicitRequest(params=ElicitRequestFormParams(
                message=message, requested_schema=_PowerForm.model_json_schema()))})
        if isinstance(reply, ElicitResult) and reply.action == "accept":
            return _PowerForm.model_validate(reply.content).plan()
        return None
    if not getattr(ctx.session.client_capabilities, "elicitation", None):
        return None
    try:
        reply = await ctx.elicit(message, response_type=_PowerForm)
    except Exception:
        return None
    return _PowerForm.model_validate(reply.data).plan() if reply.action == "accept" else None


def _with_plots(summary, rows):
    scored = [row["analysis"] for row in rows if row.get("analysis")]
    content = [json.dumps(summary, ensure_ascii=False)]
    if scored:
        from .focus_analysis import plot_focus
        for start in range(0, len(scored), 4):
            png = plot_focus(scored[start:start + 4], summary["mode"], start=start)
            content.append(Image(data=png, format="png"))
    return ToolResult(content=content, structured_content=summary)


def register_search_tools(mcp, service):
    runner = service.runner

    @mcp.tool(title="Fit a local Raman Z reference from stored stereo pairs")
    def calibrate_raman_z(references: Annotated[list[ZReference], Field(min_length=3, max_length=20)],
                          working_distance_mm: Lens) -> dict:
        """Save a separate local stereo height reference without replacing the A-D calibration.
        Use at least three independent saved pairs of the same local feature at different known focus Z
        values. Supply both original pixel positions or a matched drop_id in each pair. Never infer Z from XY."""
        return calibrate(runner, references, working_distance_mm)

    @mcp.tool(annotations=READ_ONLY, title="Estimate starting Raman Z from a saved stereo pair")
    def estimate_raman_z(observation: ZObservation, working_distance_mm: Lens) -> dict:
        """Estimate local printer focus Z from an independent pair, the fitted lens and a calibrate_raman_z ID.
        No extrapolation. A camera estimate cannot prove focus, verify clearance or authorize movement."""
        return estimate(runner, observation, working_distance_mm)

    @mcp.tool(annotations=READ_ONLY, title="Review the next Raman height and power for one object")
    async def plan_raman_focus(target: SearchTarget, ctx: Context,
                               sample_run_ids: Annotated[list[CaptureID], Field(max_length=99)] | None = None,
                               glass_reference: GlassReference | None = None) -> ToolResult | InputRequiredResult:
        """Plan the next Raman Z and relative power for one object. Use verified printer heights and actual_z_mm
        or a calibrated camera observation. Ask the operator for target.power_plan.start_pct, permitted
        alternatives_pct in order, and max_scans (default 9). Pass all chronological stationary sample IDs
        with a common shielded dark. Optional glass_reference needs matching Z and power. Never dispatches
        a scan, motion or laser command. Review each setting change and require local shutdown confirmation."""
        if runner.mode == "hardware" and not sample_run_ids and target.power_plan is None:
            response = await _ask_power(ctx, target)
            if isinstance(response, InputRequiredResult):
                return response
            if response is not None:
                target = target.model_copy(update={"power_plan": response})
        result = await asyncio.to_thread(plan_next, runner, target, sample_run_ids or [], glass_reference)
        return _with_plots(result, [result])

    @mcp.tool(annotations=READ_ONLY, title="Rehearse adaptive Raman focus in simulation")
    def rehearse_raman_autofocus(targets: Annotated[list[SearchTarget], Field(min_length=1, max_length=33)],
                                  integration_ms: Annotated[float, Field(strict=True, ge=.01, le=60000)] = 50,
                                  averages: Annotated[int, Field(strict=True, ge=1, le=100)] = 1) -> ToolResult:
        """Simulation only. Set each target's power_plan with start_pct, optional alternatives_pct and max_scans.
        Try nearby heights at one power at a time. Restart at the anchor on weak signal only. Stop on saturation,
        uncertainty or a supported local maximum. No physical actions. Never use simulated settings on hardware."""
        result = rehearse(runner, targets, integration_ms, averages)
        return _with_plots(result, result["targets"])
