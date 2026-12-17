"""Two localhost clients of the same experiment service and validation rules."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastmcp import Context, FastMCP
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from mcp_types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
)
from pydantic import BaseModel, ConfigDict, Field

from .camera_targets import CaptureID, DropletRims, GlassCorners, measure_saved_targets
from .cycle import CycleSpeeds, CycleSteps, DropletRecipe, DropletSettings, XY
from .manual_motion import ToolName, ToolTarget, parse_manual_motion
from .manual_pump import incomplete_pump_command, pump_command
from .runner import CYCLE_PROTOCOLS, TERMINAL, can_delete_chat, commissioned_channel
from .science import compact

STATIC = Path(__file__).with_name("static")
ExposureStops = Annotated[int, Field(strict=True, ge=1, le=4)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "create",
        "approve",
        "answer",
        "inspect",
        "pause",
        "resume",
        "stop",
        "all_off",
        "chat",
        "retarget",
        "reconcile",
        "spectral_fixture",
        "capture_pair",
        "rehearsal",
        "four_pump_cycle",
        "custom_cycle",
        "head_move",
        "capture_camera_pair",
        "refresh_motion",
        "prepare_motion",
        "manual_pump",
        "detect_glass",
        "detect_drops",
    ]
    run_id: str | None = None
    goal: str = Field(default="", max_length=4000)
    answer: str = Field(default="", max_length=2000)
    message: str = Field(default="", max_length=4000)
    revision: int | None = Field(default=None, strict=True)
    language: Literal["en", "hy"] = "en"
    scenario: str = "drying"
    channel: int | None = Field(None, strict=True, ge=1, le=4)
    power_pct: int | None = Field(None, strict=True, ge=-100, le=100)
    seconds: float | None = Field(None, strict=True, gt=0, allow_inf_nan=False)
    capture_id: str | None = Field(None, pattern="^[a-f0-9]{32}$")
    steps: CycleSteps | None = None
    speeds: CycleSpeeds | None = None
    droplet_settings: DropletSettings | None = None
    target: ToolTarget | None = None
    exposure_stops: ExposureStops | None = None


DESK_COMMAND = re.compile(
    r"(?:connect cameras|stop cameras|refresh devices|detect object|measure point|determine|"
    r"move to point [0-9]+ .+|select drop .+|show raman coordinates|preview approach|"
    r"(?:start |run )?(?:cylinder (?:loop|dry run|pump run)|raman positioning)|"
    r"position raman probe|move pump to glass|dispense water drop|run demo|start demo|"
    r"pump [1-4] (?:run .+|off|pulse .+|on)|return without pulse)"
)


def speed_request(language):
    question = ("Ի՞նչ արագություններ օգտագործել այս փորձի համար՝ XY շարժման և Z բարձրացման կամ իջեցման համար (մմ/վ)։"
                if language == "hy" else "What XY travel speed and Z lift/lower speed should this run use, in mm/s?")
    return {"speeds_required": True, "message": question}


def run_setup_request(cmd, action, mode, require_speeds):
    """Return missing inputs for this run before reserving any equipment."""
    if action == "four_pump_cycle":
        channels = {1, 2, 3, 4}
    elif action == "custom_cycle":
        channels = {s.channel for s in cmd.steps or [] if s.action in ("pump", "droplet")}
    elif action == "manual_pump" and cmd.channel is not None:
        channels = {cmd.channel}
    elif action == "create" and parse_manual_motion(cmd.goal, cmd.language) is None:
        if re.fullmatch(r"(?:(?:(?:acquire|record|measure|collect|take) (?:a |the )?)?(?:raman )?(?:spectrum|spectra)"
                        r"|(?:(?:գրանցիր|չափիր|ստացիր) )?(?:ռամանի? )?սպեկտր[ըի]?)",
                        cmd.goal.casefold().strip(" .։!?")):
            message = ("Ռամանի սպեկտրի գրանցումը դեռ հասանելի չէ։" if cmd.language == "hy"
                       else "Raman spectrum acquisition is currently unavailable.")
            return {"unavailable": "spectrum_acquisition", "message": message}
        channels = {commissioned_channel(mode)}
    else:
        channels = set()
    supplied = {int(channel) for channel in cmd.droplet_settings or {}}
    if action in ("create", "four_pump_cycle", "custom_cycle", "manual_pump") and supplied - channels:
        raise ValueError("Supply one-droplet settings only for pumps used in this experiment.")
    missing = sorted(channels - supplied)
    hy = cmd.language == "hy"
    request = {}
    if missing:
        numbers = ", ".join(map(str, missing))
        question = (f"Այս փորձի համար նշիր յուրաքանչյուր պոմպի ({numbers}) նյութը, մեկ կաթիլի "
                    "հզորությունը (%) և իմպուլսի տևողությունը (վ)։" if hy else
                    f"For each pump ({numbers}), what material is loaded, and what power (%) and pulse duration "
                    "(seconds) dispense one droplet for this experiment?")
        request.update(droplet_settings_required=True, channels=missing, droplet_message=question, message=question)
    if cmd.speeds is None and (action in CYCLE_PROTOCOLS or action == "head_move" or
                               (require_speeds and action in ("create", "rehearsal"))):
        request.update(speed_request(cmd.language))
    return request


class Service:
    def __init__(self, runner):
        self.runner = runner

    def status(self):
        self.runner.workbench.check_process()
        return {
            **self.runner.devices.call("status", {}),
            "provider": self.runner.provider.name,
        }

    def instrument_request(self, language, command):
        from urllib.parse import urlencode
        rid = self.runner.workbench.launch(language)
        return {"run_id": rid, "instrument_path": f"/instruments/{rid}/#" + urlencode({"command": command})}

    def act(self, cmd, *, require_speeds=False):
        r = self.runner
        action = cmd.action
        if cmd.exposure_stops is not None and action != "capture_camera_pair":
            raise ValueError("Exposure adjustment belongs to a camera-pair capture.")
        if action in ("chat", "create"):
            text = (cmd.message if action == "chat" else cmd.goal).casefold().strip(" .։!?")
            if stop := re.fullmatch(r"pump ([1-4]) off", text):
                channel = int(stop[1])
                with r.workbench.lock:
                    if r.workbench.run_id:
                        return r.workbench.execute(r.workbench.run_id, "chat",
                            {"text": text, "mode": "printer", "thread_id": "operator-stop"})
                    with r.store.lock:
                        active = next((run for run in r.store.runs() if run["status"] not in TERMINAL), None)
                        dose = ((active or {}).get("plan") or {}).get("dose") or {}
                        if active and active.get("protocol") in CYCLE_PROTOCOLS and active.get("stage") == "dispense":
                            route = active["plan"]["routes"][active["cycle_index"]]
                            dose = route.get("dose_after_arrival") or {}
                        if active and dose.get("channel") == channel:
                            return {"device": r.all_off(), "message": f"Pump {channel} stopped."}
                        if active:
                            return {"message": f"Pump {channel} has no active pulse in this run."}
                        reply = r.devices.call("stop_channel", {"channel": channel})
                        return {"device": reply, "message": f"Pump {channel} stopped."}
            if text in {"four pump cycle", "four-pump cycle", "չորս պոմպերի ցիկլ", "չորս պոմպի ցիկլ"}:
                return self.act(Command(action="four_pump_cycle", language=cmd.language, speeds=cmd.speeds,
                                        droplet_settings=cmd.droplet_settings))
            if DESK_COMMAND.fullmatch(text):
                return self.instrument_request(cmd.language, text)
            if text in {"pump status", "pump firmware", "printer status", "position", "դիրք", "տպիչի դիրքը"}:
                key = "pump" if text.startswith("pump ") else "printer"
                data = self.status()[key]
                if not data.get("connected"):
                    answer = data.get("error") or "Open the active instrument desk to check its status."
                elif key == "pump":
                    answer = f"{data['firmware']} · {', '.join(map(str, data['channels']))}"
                else:
                    answer = " · ".join(f"{a} {n:g} mm" for a, n in zip("XYZ", data["pose"]))
                return {"message": answer}
            if text in {"detect glass", "find glass", "find the slide", "գտիր ապակին", "գտնել ապակին"}:
                action = "detect_glass"
            elif text in {"detect drops", "find drops", "find all the drops on this slide", "գտիր կաթիլները", "գտնել կաթիլները"}:
                action = "detect_drops"
            elif text in {"pump off", "all pumps off", "անջատիր պոմպերը"}:
                action = "all_off"
            elif params := pump_command(text):
                return self.act(Command(action="manual_pump", language=cmd.language,
                                        droplet_settings=cmd.droplet_settings, **params))
            elif incomplete_pump_command(text):
                raise ValueError("Ընտրիր ալիքը, հզորությունն ու տևողությունը / Choose channel, power and duration. E.g. pump 2 50% 1s")
        setup = run_setup_request(cmd, action, r.mode, require_speeds)
        if setup:
            return setup
        if action == "manual_pump":
            if None in (cmd.channel, cmd.power_pct, cmd.seconds) or not cmd.power_pct:
                raise ValueError("Select a pump, nonzero power and duration.")
            goal = f"{'Պոմպ' if cmd.language == 'hy' else 'Pump'} {cmd.channel} · {cmd.power_pct}% · {cmd.seconds:g} s"
            return {"run": r.create(goal, cmd.language, protocol=action,
                    droplet_settings=cmd.droplet_settings,
                    pump_request={"pump_channel": cmd.channel, "power_pct": cmd.power_pct, "seconds": cmd.seconds})}
        if action in ("detect_glass", "detect_drops"):
            source = None
            if cmd.run_id:
                obs = r.store.get(cmd.run_id)["observations"]
                pair = next((o for o in reversed(obs) if o.get("capture_id") and
                             (not cmd.capture_id or o["capture_id"] == cmd.capture_id)), None)
                if cmd.capture_id and not pair:
                    raise ValueError("The selected capture is unavailable.")
                if pair:
                    source = [Path(pair["images"][0]).parts[1], pair["capture_id"]]
            names = {"detect_glass": ("Detect glass", "Գտնել ապակին"), "detect_drops": ("Detect drops", "Գտնել կաթիլները")}
            if not source and require_speeds and cmd.speeds is None:
                return speed_request(cmd.language)
            return {"run": r.create(names[action][cmd.language == "hy"], cmd.language, protocol=action,
                                    source_pair=source, speeds=cmd.speeds)}
        if action == "chat":
            if not cmd.message.strip():
                raise ValueError("Enter a message.")
            snap = r.store.snapshot(cmd.run_id) if cmd.run_id else {}
            if snap.get("chat_deleted"):
                raise ValueError("This chat has been deleted.")
            motion = parse_manual_motion(cmd.message, cmd.language)
            if motion is not None:
                if snap.get("protocol") == "manual_move" and snap["status"] not in TERMINAL:
                    op = "answer" if snap["status"] == "question" else "edit_motion"
                    run = r.control(op, snap["id"], answer=cmd.message)
                else:
                    run = r.create(cmd.message, cmd.language, speeds=cmd.speeds)
                message = motion.get("question") or (
                    "Պատրաստում եմ գլխիկի շարժման ուղին։"
                    if cmd.language == "hy" else "Preparing the head movement preview."
                )
                with r.store.tx():
                    r.store.event(run["id"], r.clock(), "conversation", {
                        "operator": cmd.message, "action": "manual_move", "assistant": message,
                    })
                return {"run": r.store.snapshot(run["id"]), "message": message}
            conversation = [
                e["detail"]
                for e in snap.get("events", [])
                if e["kind"] == "conversation"
            ][-8:]
            intent = r.provider.chat(
                {
                    **compact(snap),
                    "conversation": conversation,
                    "id": cmd.run_id,
                    "message": cmd.message,
                    "language": cmd.language,
                    "report": snap.get("report"),
                }
            )
            selected = intent["action"]
            if selected == "instrument_controls":
                return self.instrument_request(cmd.language, intent["text"])
            if selected == "manual_pump":
                params = pump_command(intent["text"])
                if not params:
                    raise ValueError("Select channel, power and duration in the pump controls.")
                result = self.act(Command(action=selected, language=cmd.language,
                                          droplet_settings=cmd.droplet_settings, **params))
            elif selected in ("review", "explain", "inspect"):
                if selected == "review" and snap:
                    text = "Review the displayed route and dose, then approve the current revision."
                elif selected == "inspect" and snap:
                    text = (
                        (snap.get("report") or {}).get("summary")
                        or snap.get("question")
                        or f"{snap['status']} · {snap['stage']}"
                    )
                else:
                    text = intent["text"]
                result = {"message": text, "run": snap or None}
            else:
                result = self.act(
                    Command(
                        action=selected,
                        run_id=cmd.run_id,
                        goal=intent["text"],
                        answer=cmd.message,
                        language=cmd.language,
                        speeds=cmd.speeds,
                        droplet_settings=cmd.droplet_settings,
                    )
                )
            if result.get("droplet_settings_required") or result.get("speeds_required"):
                return result
            rid = (result.get("run") or {}).get("id") or cmd.run_id
            if rid:
                with r.store.tx():
                    r.store.event(
                        rid,
                        r.clock(),
                        "conversation",
                        {
                            "operator": cmd.message,
                            "action": selected,
                            "assistant": result.get("message") or intent["text"],
                        },
                    )
                result["run"] = r.store.snapshot(rid)
            return result
        if action == "all_off":
            return {"device": r.all_off(), "message": "All-off command processed."}
        if action == "create":
            return {"run": r.create(cmd.goal, cmd.language, cmd.scenario, speeds=cmd.speeds,
                                    droplet_settings=cmd.droplet_settings)}
        if action == "four_pump_cycle":
            goal = "Չորս պոմպերի ցիկլ" if cmd.language == "hy" else "Four-pump cycle"
            return {"run": r.create(goal, cmd.language, protocol=action, speeds=cmd.speeds,
                                    droplet_settings=cmd.droplet_settings)}
        if action == "head_move":
            if cmd.target is None:
                raise ValueError("Specify a tool and its target.")
            motion = cmd.target.motion()
            goal = f"{cmd.target.tool} · X{cmd.target.x:g} Y{cmd.target.y:g} Z{cmd.target.z:g} mm"
            run = r.create(goal, cmd.language, protocol="manual_move", motion=motion, speeds=cmd.speeds)
        elif action == "capture_camera_pair":
            goal = (f"Capture a camera pair at {cmd.exposure_stops} EV lower exposure"
                    if cmd.exposure_stops is not None else "Capture a camera pair")
            run = r.create(goal, cmd.language, protocol=action, exposure_stops=cmd.exposure_stops)
        elif action == "custom_cycle":
            if not cmd.steps:
                raise ValueError("Provide the ordered cycle steps to preview.")
            goal = "Փորձի քայլեր" if cmd.language == "hy" else "Custom experiment cycle"
            run = r.create(goal, cmd.language, protocol=action, steps=cmd.steps, speeds=cmd.speeds,
                           droplet_settings=cmd.droplet_settings)
        if action in ("head_move", "capture_camera_pair", "custom_cycle"):
            r.tick(initial_run=run["id"])
            return {"run": r.store.snapshot(run["id"]), "review_path": f"/?run={run['id']}"}
        if action in ("rehearsal", "capture_pair"):
            goal = (
                "Check the pump-off deposition route."
                if action == "rehearsal"
                else "Capture a registered stereo pair."
            )
            return {"run": r.create(goal, cmd.language, protocol=action, speeds=cmd.speeds)}
        if action == "spectral_fixture":
            from .fixture import spectral_fixture

            return {"run": spectral_fixture(r, cmd.language)}
        if not cmd.run_id:
            raise ValueError("Select an experiment.")
        return {
            "run": r.control(
                action, cmd.run_id, revision=cmd.revision, answer=cmd.answer
            )
        }


def cycle_review_text(plan, language):
    """Format only signed plan data for the operator's approval form."""
    hy = language == "hy"
    lines = []
    for route in plan["routes"]:
        action = route["action"]
        number = route["step_index"] + 1
        if action == "lift":
            title = "Բարձրացում" if hy else "Clearance lift"
        elif action in ("pump", "droplet"):
            dose = route["dose_after_arrival"]
            title = f"{'Պոմպ' if hy else 'Pump'} {dose['channel']}"
            if action == "droplet":
                title += " · " + ("մեկ կաթիլ" if hy else "one droplet")
        elif action == "capture":
            title = "Ստերեո նկարահանում" if hy else "Capture a stereo pair after arrival"
        elif action == "move":
            title = plan["steps"][number - 1]["tool"]
        else:
            title = "Վերադարձ տուն" if hy else "Move to home position"
        lines.append(f"{number}. {title}")
        if target := route.get("tool_target"):
            lines.append(f"  {'Նպատակակետ' if hy else 'Tool target'} X{target[0]:g} Y{target[1]:g} mm")
        poses = [" / ".join(f"{axis:g}" for axis in route["start"])]
        for point, speed in zip(route["waypoints"], route["speeds_mm_s"], strict=True):
            poses.append(" / ".join(f"{axis:g}" for axis in point) + f" ({speed:g} mm/s)")
        lines.append(f"  {'Տպիչ' if hy else 'Printer'} XYZ (mm) " + " → ".join(poses))
        if action in ("pump", "droplet"):
            lines.append(f"  {'Ժամանումից հետո' if hy else 'After arrival'} · {dose['power_pct']}% · {dose['seconds']:g} s")
    for channel, recipe in sorted(plan.get("droplet_settings", {}).items()):
        label = "Մեկ կաթիլ" if hy else "One-droplet settings"
        lines.append(f"{label} · {'Պոմպ' if hy else 'Pump'} {channel} · {recipe['material']} · "
                     f"{recipe['power_pct']}% · {recipe['seconds']:g} s")
    return "\n".join(lines)


def experiment_server(service):
    mcp = FastMCP("PhotonicsAI Experiments")

    async def start_with_settings(cmd, ctx):
        result = await asyncio.to_thread(service.act, cmd, require_speeds=True)
        forms = {}
        if result.get("speeds_required"):
            forms["speeds"] = (result["message"], CycleSpeeds)
        for channel in result.get("channels", []):
            question = (f"Պոմպ {channel}․ ի՞նչ նյութ է լցված, և ի՞նչ հզորություն (%) ու տևողություն (վ) են "
                        "պետք մեկ կաթիլի համար այս փորձի ընթացքում։" if cmd.language == "hy" else
                        f"Pump {channel} · What material is loaded, and what power (%) and pulse duration "
                        "(seconds) dispense one droplet for this experiment?")
            forms[str(channel)] = (question, DropletRecipe)
        if not forms:
            return result
        if not getattr(ctx.session.client_capabilities, "elicitation", None):
            return result
        answers = {}
        if ctx._is_modern_protocol():
            request_id = hashlib.sha256(cmd.model_dump_json().encode()).hexdigest()[:24]
            requests = {}
            for field, (question, model) in forms.items():
                key = f"{field}_{request_id}"
                response = (ctx.input_responses or {}).get(key)
                if response is None:
                    requests[key] = ElicitRequest(params=ElicitRequestFormParams(
                        message=question, requested_schema=model.model_json_schema()))
                elif isinstance(response, ElicitResult) and response.action == "accept":
                    answers[field] = model.model_validate(response.content)
                else:
                    return {"cancelled": True}
            if requests:
                return InputRequiredResult(input_requests=requests)
        else:
            for field, (question, model) in forms.items():
                try:
                    response = await ctx.elicit(question, response_type=model)
                except Exception:
                    # Clients without forms can ask in chat and submit this preview again.
                    return result
                if response.action != "accept":
                    return {"cancelled": True}
                answers[field] = model.model_validate(response.data)
        speeds = answers.pop("speeds", cmd.speeds)
        settings = {**(cmd.droplet_settings or {}), **answers}
        ready = cmd.model_copy(update={"speeds": speeds, "droplet_settings": settings or None})
        return await asyncio.to_thread(service.act, ready, require_speeds=True)

    @mcp.tool
    def lab_status() -> dict:
        """Read registered device capabilities, execution mode and scientist provider."""
        return service.status()

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def calculate_tool_coordinates(tool: ToolName, x: float, y: float, z: float | None = None) -> dict:
        """Convert the tool's bed XY to printer XY using the current calibration, without
        moving or reserving the lab. Z, if supplied, is absolute printer Z in mm.
        Preview the move separately to check reachability and the route."""
        target = ToolTarget(tool=tool, x=x, y=y, z=z)
        return service.runner.devices.call("resolve_tool_coordinates", target.model_dump(exclude_none=True))

    @mcp.tool
    async def preview_head_move(tool: ToolName, x: float, y: float, z: float, ctx: Context,
                                speeds: CycleSpeeds | None = None,
                                language: Literal["en", "hy"] = "en") -> dict | InputRequiredResult:
        """Preview positioning one selected outlet, nozzle or Raman spot over bed XY
        at absolute printer Z, all in mm. Ask for this move's XY/Z speeds. The head
        stays at the target after approval and movement. Pumps stay off."""
        target = ToolTarget(tool=tool, x=x, y=y, z=z)
        return await start_with_settings(Command(action="head_move", target=target, speeds=speeds, language=language), ctx)

    def captured_images(exposure_stops=None):
        result = service.act(Command(action="capture_camera_pair", exposure_stops=exposure_stops))
        run = result["run"]
        if run["status"] != "completed":
            return ToolResult(content=[run.get("question") or run["status"]], structured_content=result,
                              is_error=exposure_stops is not None and run["status"] == "stopped")
        pair = run["observations"][0]
        evidence = {"run_id": run["id"], "mode": run["mode"], "images": pair["images"],
                    "registered": pair["registered"], "frame_times": pair["frame_times"]}
        if "exposure" in pair:
            evidence["exposure"] = pair["exposure"]
        contents = [json.dumps(evidence)]
        directory = service.runner.root / "runs" / run["id"] / "captures" / pair["capture_id"]
        for relative in pair["images"]:
            path = (service.runner.root / relative).resolve(strict=True)
            if path.parent != directory or path.suffix.lower() not in (".jpg", ".png"):
                raise ValueError("Unexpected camera artifact path.")
            contents.append(Image(path=path))
        return ToolResult(content=contents, structured_content=result)

    @mcp.tool
    def capture_camera_pair() -> ToolResult:
        """Take fresh pictures with both assigned lab cameras at the current position;
        neither moves the stage nor dispenses. Read the returned image paths and timing
        evidence. Use capture_registered_pair for a calibrated scientific observation."""
        return captured_images()

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def camera_exposure_status() -> dict:
        """Read current exposure and driver-supported controls for both assigned cameras
        while the lab is idle. Use the returned device identities and units."""
        runner = service.runner
        with runner.store.lock:
            runner.require_idle_lab()
            return runner.devices.call("camera_exposure_status", {})

    @mcp.tool(annotations={"idempotentHint": False, "openWorldHint": False})
    def set_camera_exposure(stops: ExposureStops = 1) -> ToolResult:
        """Lower both assigned cameras' exposure by 1 to 4 stops and capture a fresh raw
        pair in the same session. Each call requests a relative adjustment. Inspect the
        returned images and per-camera readback before another adjustment. Run while
        the lab is idle. The stage stays in position and pumps stay off."""
        return captured_images(stops)

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def measure_camera_targets(run_id: CaptureID, capture_id: CaptureID,
                               glass_corners_px: GlassCorners | None = None,
                               droplet_rims_px: DropletRims | None = None) -> ToolResult:
        """Find the glass and apparent droplet centers in an archived raw camera pair. Return
        bed XY in mm, both camera estimates, their disagreement, and numbered review images.
        Omit pixel inputs for automatic detection. For visual review you can supply four glass
        corners around each perimeter and sample each visible outer liquid rim in the two
        original images (x right, y down). An empty rim list measures glass only. Check the
        images before using matched targets in preview_cycle; approval is separate."""
        result, images = measure_saved_targets(service.runner, run_id, capture_id, glass_corners_px, droplet_rims_px)
        return ToolResult(content=[json.dumps(result), *(Image(data=im, format="jpeg") for im in images)],
                          structured_content=result)

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def list_experiments() -> dict:
        """List experiments on the lab Mac."""
        return {"runs": summaries(service.runner)}

    @mcp.tool
    def open_instrument_controls(language: Literal["en", "hy"] = "en") -> dict:
        """Reserve the interactive camera, pump and printer desk. Open the returned path on this service."""
        rid = service.runner.workbench.launch(language)
        return {"run_id": rid, "path": f"/instruments/{rid}/"}

    @mcp.tool
    async def create_experiment(goal: str, ctx: Context, language: Literal["en", "hy"] = "en",
                                speeds: CycleSpeeds | None = None,
                                droplet_settings: DropletSettings | None = None) -> dict | InputRequiredResult:
        """Prepare a scientific plan or manual move. Ask for speeds and for each participating
        pump's material and one-droplet settings anew, including repeats. Omit these fields
        to collect them here. Use preview_cycle for ordered equipment steps."""
        return await start_with_settings(Command(action="create", goal=goal, language=language, speeds=speeds,
                                                 droplet_settings=droplet_settings), ctx)

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def inspect_experiment(run_id: str) -> dict:
        """Read the current plan, question, evidence, decisions, schedule and report."""
        return service.act(Command(action="inspect", run_id=run_id))

    @mcp.tool
    def refresh_motion_preview(run_id: str) -> dict:
        """Refresh the pose, calibration and readiness for an unapproved route or cycle."""
        return service.act(Command(action="refresh_motion", run_id=run_id))

    @mcp.tool
    async def approve_revision(
        run_id: str, revision: int, ctx: Context
    ) -> dict | InputRequiredResult:
        """Approve a revision once. Live equipment requires operator review of the exact route and dose."""
        run = service.runner.store.get(run_id)
        if run["status"] != "awaiting_approval" or run["revision"] != revision:
            raise ValueError("Open the current plan and approve its exact revision.")
        if run["mode"] == "hardware":
            plan = run["plan"]
            if plan.get("blockers"):
                raise ValueError("Resolve the cycle blockers and refresh the preview before approval.")
            if plan.get("purpose") == "manual_move" and not plan.get("motion_enabled"):
                raise ValueError("This route is preview-only. Resolve the motion lock and refresh the preview before approval.")
            preview = {
                key: plan[key]
                for key in (
                    "objective",
                    "steps",
                    "target_xy",
                    "routes",
                    "dose",
                    "droplet_settings",
                    "limits",
                    "delegated",
                )
                if key in plan
            }
            question = (
                f"Approve physical experiment {run_id}, revision {revision}?\n"
                + (cycle_review_text(plan, run["language"]) if plan.get("purpose") == "custom_cycle"
                   else json.dumps(preview, ensure_ascii=False))
            )
            if ctx._is_modern_protocol():
                key = f"approve_{run_id}_{revision}"
                response = (ctx.input_responses or {}).get(key)
                if response is None:
                    return InputRequiredResult(
                        input_requests={
                            key: ElicitRequest(
                                params=ElicitRequestFormParams(
                                    message=question,
                                    requested_schema={
                                        "type": "object",
                                        "properties": {
                                            "value": {
                                                "type": "boolean",
                                                "title": "Approve this exact revision",
                                            }
                                        },
                                        "required": ["value"],
                                    },
                                )
                            )
                        }
                    )
                accepted = (
                    isinstance(response, ElicitResult)
                    and response.action == "accept"
                    and (response.content or {}).get("value") is True
                )
            else:
                try:
                    reply = await ctx.elicit(
                        question,
                        response_type=bool,
                        response_title="Approve this exact revision",
                    )
                except Exception:
                    return {
                        "approval_required": True,
                        "revision": revision,
                        "review_path": f"/?run={run_id}",
                        "message": "Open this experiment in the local website to review and approve the physical plan.",
                    }
                accepted = reply.action == "accept" and reply.data is True
            if not accepted:
                return {"approved": False, "revision": revision}
        return service.act(Command(action="approve", run_id=run_id, revision=revision))

    @mcp.tool
    def answer_question(run_id: str, answer: str) -> dict:
        """Answer the outstanding scientific question for this run."""
        return service.act(Command(action="answer", run_id=run_id, answer=answer))

    @mcp.tool
    def control_experiment(
        run_id: str, action: Literal["pause", "resume", "stop"]
    ) -> dict:
        """Pause, resume or stop the selected experiment."""
        return service.act(Command(action=action, run_id=run_id))

    @mcp.tool
    def preview_measured_center(run_id: str) -> dict:
        """Request a new travel-height inspection route to the measured center. Requires a new approval."""
        return service.act(Command(action="retarget", run_id=run_id))

    @mcp.tool
    def reconcile_interruption(run_id: str, operator_observation: str) -> dict:
        """Close an uncertain run after an operator inspects the hardware; never repeats a physical action."""
        return service.act(
            Command(action="reconcile", run_id=run_id, answer=operator_observation)
        )

    @mcp.tool
    def capture_registered_pair() -> dict:
        """Capture a stereo observation at the registered pose without moving or dispensing."""
        return service.act(Command(action="capture_pair"))

    @mcp.tool
    async def preview_pump_off_rehearsal(ctx: Context, speeds: CycleSpeeds | None = None) -> dict | InputRequiredResult:
        """Preview the deposition approach and return with all pumps off; start only on explicit approval."""
        return await start_with_settings(Command(action="rehearsal", speeds=speeds), ctx)

    @mcp.tool
    async def preview_four_pump_cycle(ctx: Context, language: Literal["en", "hy"] = "en",
                                      speeds: CycleSpeeds | None = None,
                                      droplet_settings: DropletSettings | None = None) -> dict | InputRequiredResult:
        """Ask for this experiment's four one-droplet recipes. Preview home, nozzle, four
        fixed 100% two-second pulses at X100 Y100 Z2, Raman at Z5 and return home."""
        return await start_with_settings(Command(action="four_pump_cycle", language=language, speeds=speeds,
                                                 droplet_settings=droplet_settings), ctx)

    @mcp.tool
    async def preview_cycle(steps: CycleSteps, ctx: Context, language: Literal["en", "hy"] = "en",
                            speeds: CycleSpeeds | None = None,
                            droplet_settings: DropletSettings | None = None) -> dict | InputRequiredResult:
        """Preview an ordered experiment without moving or dispensing. Translate the
        operator's instructions into droplet, pump, move, capture or home steps in order.
        Use droplet for one drop from an outlet, and pump for an explicitly timed pulse.
        Resolve named targets to confirmed bed XY in mm. For every new run, including repeats,
        ask for XY and Z speeds and each participating pump's material, one-droplet power and
        duration. Omit these fields to ask here, or pass the operator's answers for this run.
        The final step returns home.
        Include captures when requested. Show the returned route, settings
        and blockers to the operator. Approval of the exact revision is separate."""
        return await start_with_settings(Command(action="custom_cycle", steps=steps, language=language, speeds=speeds,
                                                 droplet_settings=droplet_settings), ctx)

    @mcp.tool
    async def preview_pump(channel: int, power_pct: int, seconds: float, ctx: Context,
                           target_xy: XY | None = None, speeds: CycleSpeeds | None = None,
                           language: Literal["en", "hy"] = "en",
                           droplet_settings: DropletSettings | None = None) -> dict | InputRequiredResult:
        """Preview timed pump activation; approve the returned revision to execute.
        With bed target_xy in mm, position the outlet at its calibrated height, pulse
        forward and return home. Ask for XY/Z speeds for each positioned run.
        Without a target, pulse at the current position if manual pumping is enabled.
        Negative power selects reverse for current-position pulses. Ask for this pump's
        material and one-droplet settings for every new run, independently of its timed pulse."""
        if target_xy is not None:
            step = {"action": "pump", "target_xy": target_xy, "channel": channel,
                    "power_pct": power_pct, "seconds": seconds}
            return await start_with_settings(Command(action="custom_cycle", steps=[step], speeds=speeds,
                                                     language=language, droplet_settings=droplet_settings), ctx)
        return await start_with_settings(Command(action="manual_pump", channel=channel, power_pct=power_pct,
                                                 seconds=seconds, language=language, droplet_settings=droplet_settings), ctx)

    @mcp.tool
    async def inspect_slide(detection: Literal["detect_glass", "detect_drops"], ctx: Context,
                            run_id: str | None = None, capture_id: str | None = None,
                            speeds: CycleSpeeds | None = None) -> dict | InputRequiredResult:
        """Inspect a saved pair or request a new registered capture with reviewed positioning."""
        return await start_with_settings(Command(action=detection, run_id=run_id, capture_id=capture_id, speeds=speeds), ctx)

    @mcp.tool
    def all_pumps_off() -> dict:
        """Stop all pump outputs and hold the experiment."""
        return service.act(Command(action="all_off"))

    @mcp.tool
    def offline_spectral_fixture() -> dict:
        """Generate one explicitly synthetic spectral fixture in simulation mode only."""
        return service.act(Command(action="spectral_fixture"))

    return mcp


def summaries(runner):
    keys = ("id", "goal", "mode", "status", "revision", "created_at", "next_due", "stage")
    rows = []
    for run in runner.store.runs():
        if not run.get("chat_deleted"):
            row = {key: run.get(key) for key in keys}
            row["can_delete_chat"] = can_delete_chat(run)
            rows.append(row)
    return rows


def app_for(runner, *, worker=True):
    service = Service(runner)
    mcp_app = experiment_server(service).http_app(path="/")
    printer_login_lock = Lock()
    printer_login_process = None

    def open_printer_login():
        nonlocal printer_login_process
        if runner.mode != "hardware" or sys.platform != "win32":
            raise HTTPException(409, "Printer sign-in is available on the Windows hardware service.")
        from .hardware import windows_ssh
        host = os.getenv("SSH_HOST", "")
        with printer_login_lock:
            try:
                windows_ssh.destination(host)
                windows_ssh.plink_path()
                if windows_ssh.shared_session(host):
                    # Plink opens its sharing pipe before the operator authenticates.
                    return {"status": "pending"}
                if printer_login_process is not None and printer_login_process.poll() is None:
                    return {"status": "pending"}
                printer_login_process = subprocess.Popen(
                    [sys.executable, "-m", "lab_runtime.hardware.windows_ssh"],
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            except subprocess.TimeoutExpired as error:
                raise HTTPException(503, "Timed out checking the printer sign-in session.") from error
            except (OSError, RuntimeError, ValueError) as error:
                raise HTTPException(409, str(error)) from error
        return {"status": "opened"}

    @asynccontextmanager
    async def lifespan(app):
        async with mcp_app.lifespan(app):
            if worker:
                runner.start()
            try:
                yield
            finally:
                if worker:
                    await asyncio.to_thread(runner.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def local_only(req: Request, call_next):
        host = urlsplit("//" + req.headers.get("host", "")).hostname
        origin = req.headers.get("origin")
        if host not in ("localhost", "127.0.0.1", "::1", "testserver") or (
            origin and origin != str(req.base_url).rstrip("/")
        ):
            return JSONResponse(
                {"detail": "Local same-origin access required."}, status_code=403
            )
        return await call_next(req)

    @app.exception_handler(ValueError)
    async def invalid(req, err):
        return JSONResponse({"detail": str(err)}, status_code=409)

    @app.exception_handler(KeyError)
    async def missing(req, err):
        return JSONResponse({"detail": "Experiment not found."}, status_code=404)

    @app.get("/")
    def index():
        return FileResponse(
            STATIC / "index.html", headers={"Cache-Control": "no-cache"}
        )

    from .desk_routes import mount_desk
    mount_desk(app, runner)

    @app.get("/api/status")
    def status():
        return service.status()

    @app.post("/api/printer/login")
    async def printer_login(req: Request):
        if req.headers.get("origin") != str(req.base_url).rstrip("/"):
            raise HTTPException(403, "Open printer sign-in from the local dashboard.")
        if req.query_params:
            raise HTTPException(400, "Printer sign-in takes no parameters.")
        async for chunk in req.stream():
            if chunk:
                raise HTTPException(400, "Printer sign-in takes no parameters.")
        return await asyncio.to_thread(open_printer_login)

    @app.get("/api/runs")
    def runs():
        return {"runs": summaries(runner), "chat_deletion": True}

    @app.delete("/api/runs/{rid}/chat")
    def delete_chat(rid: str):
        runner.delete_chat(rid)
        return {"deleted": True}

    @app.get("/api/runs/{rid}")
    def inspect(rid: str):
        return runner.store.snapshot(rid)

    @app.post("/api/action")
    def act(cmd: Command):
        return service.act(cmd)

    @app.get("/artifacts/{name:path}")
    def artifact(name: str):
        target = (runner.root / name).resolve()
        if (
            not target.is_relative_to(runner.root / "runs")
            or target.suffix not in (".jpg", ".png", ".json", ".csv")
            or not target.is_file()
        ):
            raise HTTPException(404)
        return FileResponse(target)

    app.mount("/mcp", mcp_app)
    app.mount("/static", StaticFiles(directory=STATIC))
    return app
