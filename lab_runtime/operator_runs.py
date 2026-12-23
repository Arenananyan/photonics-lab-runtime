"""Bounded journal queries and direct actions against an exact run."""

from typing import Annotated

from fastmcp import Context
from mcp_types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from pydantic import Field, StrictBool

from . import printer_only
from .api import Command, READ_ONLY, speed_request
from .camera_targets import CaptureID
from .cycle import CycleSpeeds, DropletSettings, XYZ
from .manual_motion import ToolTarget
from .runner import PHYSICAL, can_delete_chat, reserves_equipment
from .shortcuts import brief_run, reservation

Revision = Annotated[int, Field(strict=True, ge=1)]
Limit = Annotated[int, Field(strict=True, ge=1, le=100)]


def register_run_tools(mcp, service, start, brief):
    runner = service.runner

    def current(run_id=None, latest=False):
        if run_id:
            return runner.store.get(run_id)
        run = runner.store.find(reserves_equipment)
        if latest and not run:
            run = runner.store.find(lambda r: not r.get("chat_deleted"))
        if not run:
            raise ValueError("No matching experiment.")
        return run

    @mcp.tool(annotations=READ_ONLY)
    def reservation_status() -> dict:
        """Who holds the lab? Show an active run or idle state without connecting any instrument."""
        runner.workbench.check_process()
        return {"mode": runner.mode, "reservation": reservation(runner.store)}

    @mcp.tool(annotations=READ_ONLY)
    def show_run_review(run_id: CaptureID | None = None) -> dict:
        """Show the current or selected plan, route, settings, revision and blockers without the entire journal."""
        run = current(run_id, latest=True)
        plan = run.get("plan") or {}
        result = brief({"run": run})
        for key in ("speeds", "droplet_settings", "dose", "limits", "delegated"):
            if plan.get(key) is not None:
                result[key] = plan[key]
        if not result.get("review") and plan:
            result["routes"] = plan.get("routes", [])
            result["objective"] = plan.get("objective")
        return result

    @mcp.tool(annotations=READ_ONLY)
    def experiment_report(run_id: CaptureID | None = None) -> dict:
        """Read the report and observed results of a selected run or the most recent run with a report."""
        run = runner.store.get(run_id) if run_id else runner.store.find(lambda r: r.get("report") and not r.get("chat_deleted"))
        if not run:
            raise ValueError("No experiment report is available.")
        return {**brief_run(run), "report": run.get("report"), "goal": run["goal"]}

    @mcp.tool(annotations=READ_ONLY)
    def experiment_events(run_id: CaptureID | None = None, limit: Limit = 10, before: Revision | None = None,
                          details: bool = False) -> dict:
        """Read the latest journal events, newest first. Use the last seq as before for the next page."""
        run = current(run_id, latest=True)
        rows = runner.store.recent_events(run["id"], limit, before)
        if not details:
            for row in rows:
                detail = row.pop("detail")
                if isinstance(detail, dict) and detail.get("stage"):
                    row["stage"] = detail["stage"]
        return {"run_id": run["id"], "mode": run["mode"], "events": rows}

    def observations(key, run_id, limit, fields):
        return [{"run_id": r["id"], "mode": r["mode"], "status": r["status"],
                 **{field: o[field] for field in fields if field in o}}
                for r, o in runner.store.recent_observations(key, limit, run_id)]

    @mcp.tool(annotations=READ_ONLY)
    def list_camera_captures(run_id: CaptureID | None = None, limit: Limit = 12) -> dict:
        """List saved photo pairs, timestamps and capture IDs. Use view_experiment_images to see one."""
        return {"captures": observations("capture_id", run_id, limit,
                ("capture_id", "leg", "registered", "frame_times", "captured_at", "quality", "images"))}

    @mcp.tool(annotations=READ_ONLY)
    def list_spectra(run_id: CaptureID | None = None, limit: Limit = 12) -> dict:
        """List saved detector spectra by ID, run, timing and settings. For external files use list_avasoft_spectra."""
        return {"spectra": observations("spectrum_id", run_id, limit,
                ("spectrum_id", "leg", "synthetic", "captured_at", "settings", "saturated_pixels", "pixels", "csv"))}

    def change(action, allowed=None):
        with runner.store.lock:
            run = runner.store.find(reserves_equipment)
            if not run:
                return {"status": "idle", "mode": runner.mode, "reserved": False}
            if run.get("uncertain") or run["status"] == "desk_open":
                return brief_run(run)
            if allowed is not None:
                stage = (run.get("ticket") or {}).get("stage", run["stage"])
                if stage not in allowed or run["status"] not in ("running", "paused"):
                    return {**brief_run(run), "stop_requested": False, "message": "No matching active action."}
            if action == "resume" and run["status"] != "paused":
                raise ValueError("Only a paused run can resume here. Inspect any blockers first.")
            if action == "pause" and run["status"] == "paused":
                return brief_run(run)
            result = brief_run(runner.control(action, run["id"]))
            if allowed is not None:
                result["stop_requested"] = True
            return result

    @mcp.tool
    def pause_current_run() -> dict:
        """Pause the active experiment. An interrupted physical action requires operator inspection."""
        return change("pause")

    @mcp.tool
    def resume_current_run() -> dict:
        """Resume a paused experiment. Physical travel returns to approve_revision for a fresh laser-off check.
        Never approve a plan or retry an interrupted device action."""
        return change("resume")

    @mcp.tool
    def stop_motion() -> dict:
        """Stop the lab run at its motion step. In-flight travel requests a printer emergency shutdown. Inspect afterwards."""
        return change("stop", PHYSICAL - {"dispense", "acquire_spectrum"})

    @mcp.tool
    def stop_spectrum() -> dict:
        """Cancel an active lab detector acquisition and stop its run.
        This cannot switch off a physical laser or stop external AvaSoft sessions."""
        return change("stop", {"acquire_spectrum"})

    def editable(run_id, revision):
        run = runner.store.get(run_id)
        if (run["status"] != "awaiting_approval" or run["revision"] != revision
                or run.get("approved_revision") is not None or run.get("uncertain") or run.get("ticket")):
            raise ValueError("Select the exact unapproved revision with no action in flight.")
        return run

    @mcp.tool
    def cancel_preview(run_id: CaptureID, revision: Revision) -> dict:
        """Discard one exact unapproved preview and release its reservation. Never interrupts a running experiment."""
        with runner.store.lock:
            editable(run_id, revision)
            return brief_run(runner.control("stop", run_id))

    @mcp.tool
    def revise_motion_preview(run_id: CaptureID, revision: Revision, target: ToolTarget | None = None,
                              delta_xyz: XYZ | None = None, speeds: CycleSpeeds | None = None,
                              clear_saved_mesh: bool | None = None, without_nano: StrictBool | None = None) -> dict:
        """Revise a pending move. Change destination, jog, speeds, isolation or add reviewed mesh unload.
        For an entire dry waypoint or circle route change only speeds or explicit printer isolation.
        Recalculates a new revision from live position. No movement or preparation occurs."""
        if target is not None and delta_xyz is not None:
            raise ValueError("Choose either an absolute target or a relative jog.")
        if all(v is None for v in (target, delta_xyz, speeds, clear_saved_mesh, without_nano)):
            raise ValueError("Specify a change to this preview.")
        with runner.store.tx():
            run = editable(run_id, revision)
            if speeds:
                run["speeds"] = speeds.model_dump()
            if not run.get("speeds"):
                return speed_request(run["language"])
            changes = {"previous_revision": revision, "speeds": run["speeds"]}
            if run["protocol"] == "custom_cycle":
                if target is not None or delta_xyz is not None or clear_saved_mesh is not None:
                    raise ValueError("Only change speeds or printer isolation for a dry route.")
                printer_only.check_request("custom_cycle", steps=run["cycle_steps"], settings=run.get("droplet_settings"))
                if without_nano is not None:
                    run["without_nano"] = without_nano
                changes["without_nano"] = run.get("without_nano", False)
            elif run["protocol"] == "manual_move" and run["motion_request"].get("preset") != "mesh_only":
                previous = run["motion_request"]
                isolated = previous.get("without_nano", False) if without_nano is None else without_nano
                mesh = previous.get("clear_saved_mesh", False) if clear_saved_mesh is None else clear_saved_mesh
                if target is not None:
                    motion = target.motion()
                elif delta_xyz is not None:
                    if not any(delta_xyz):
                        raise ValueError("Specify a nonzero jog.")
                    motion = {"frame": "relative", "axes": {a:v for a,v in zip("xyz", delta_xyz) if v}}
                else:
                    motion = dict(previous)
                if isolated and motion["frame"] == "pump_absolute":
                    raise ValueError("Printer-only movement cannot position a pump.")
                if speeds:
                    motion.pop("speed_mm_s", None)
                motion.update(clear_saved_mesh=mesh, without_nano=isolated)
                run["motion_request"] = changes["motion"] = motion
                if target is not None or delta_xyz is not None:
                    run["goal"] = "Revised head move"
            else:
                raise ValueError("Choose an unapproved head movement or dry route.")
            run.update(status="planning", stage="plan", plan=None, question=None, next_due=runner.clock())
            runner.save(run, "edit_motion", changes)
        runner.wake.set()
        return brief(service.initial_preview(run))

    @mcp.tool
    async def preview_repeat(run_id: CaptureID, ctx: Context, speeds: CycleSpeeds | None = None,
                             droplet_settings: DropletSettings | None = None) -> dict | InputRequiredResult:
        """Replan a completed ordered cycle, move, four-pump run or rehearsal using new per-run settings.
        Timed steps retain their explicit pulses. Relative moves start at the current position. Review anew."""
        old = runner.store.get(run_id)
        if old["status"] != "completed" or old.get("uncertain") or old.get("ticket") or old.get("chat_deleted"):
            raise ValueError("Select a completed, uninterrupted experiment.")
        language, protocol = old["language"], old["protocol"]
        if protocol == "manual_move":
            motion = dict(old["motion_request"])
            if motion.get("preset") == "mesh_only" or droplet_settings:
                raise ValueError("Repeat only a positioning move without pump settings.")
            if speeds is None:
                return speed_request(language)
            motion.pop("speed_mm_s", None)
            run = runner.create(old["goal"], language, protocol="manual_move", motion=motion, speeds=speeds)
            return brief(service.initial_preview(run))
        if protocol not in ("custom_cycle", "four_pump_cycle", "rehearsal"):
            raise ValueError("This protocol needs a fresh request. No previous approval or recipe is reused.")
        if protocol == "rehearsal" and droplet_settings:
            raise ValueError("A pump-off rehearsal does not use droplet settings.")
        cmd = Command(action=protocol, language=language, steps=old.get("cycle_steps"), speeds=speeds,
                      droplet_settings=droplet_settings, without_nano=old.get("without_nano", False),
                      return_home=old.get("return_home", True))
        return brief(await start(cmd, ctx))

    @mcp.tool(annotations={"destructiveHint": True, "openWorldHint": False})
    async def delete_experiment_chat(run_id: CaptureID, ctx: Context) -> dict | InputRequiredResult:
        """On explicit request, ask to delete one finished conversation. The run, journal evidence and artifacts remain."""
        run = runner.store.get(run_id)
        if not can_delete_chat(run):
            raise ValueError("Finish the experiment before deleting its conversation.")
        if run.get("chat_deleted"):
            return {"run_id": run_id, "deleted": True, "already_deleted": True}
        question = f"Permanently remove the chat for {run_id}? The experiment record and measurements remain."
        title = "Delete this conversation"
        if not getattr(ctx.session.client_capabilities, "elicitation", None):
            return {"run_id": run_id, "deleted": False, "confirmation_required": True}
        if ctx._is_modern_protocol():
            key = "delete_chat_" + run_id
            reply = (ctx.input_responses or {}).get(key)
            if reply is None:
                schema = {"type": "object", "properties": {"value": {"type": "boolean", "title": title}},
                          "required": ["value"]}
                return InputRequiredResult(input_requests={key: ElicitRequest(params=ElicitRequestFormParams(
                    message=question, requested_schema=schema))})
            accepted = (isinstance(reply, ElicitResult) and reply.action == "accept"
                        and (reply.content or {}).get("value") is True)
        else:
            reply = await ctx.elicit(question, response_type=bool, response_title=title)
            accepted = reply.action == "accept" and reply.data is True
        if accepted:
            runner.delete_chat(run_id)
        return {"run_id": run_id, "deleted": accepted}

    if not service.mcp_only:
        @mcp.tool
        def close_instrument_controls(run_id: CaptureID) -> dict:
            """Release a named legacy desk session only when its controls report idle."""
            if runner.workbench.run_id != run_id:
                raise ValueError("Select the currently open instrument desk.")
            runner.workbench.end(run_id)
            return brief_run(runner.store.get(run_id))
