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
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import avasoft_files
from .hardware import avasoft, laser
from .lcu_sequence import LcuSequence, Power
from .camera_targets import CaptureID, DropletRims, GlassCorners, measure_saved_targets
from .connections import PROBES, Instrument, Language, Task, connection_report, explain_blockers, inventory_report, readiness
from .cycle import CycleSpeeds, CycleSteps, DropletRecipe, DropletSettings, LaserExposure, SpectrumSettings, XY, XYZ, ordered_moves
from .manual_motion import HOME_XYZ, ToolName, ToolTarget, parse_manual_motion
from .manual_pump import incomplete_pump_command, pump_command
from .runner import CYCLE_PROTOCOLS, TERMINAL, can_delete_chat, commissioned_channel, reserves_equipment
from .science import compact
from . import motion_review, printer_only, shortcuts
from . import raman_focus, raman_sop
from .spectra import plot as spectrum_plot

STATIC = Path(__file__).with_name("static")
MCP_UI = Path(__file__).with_name("mcp_ui")
CONNECTION_VIEW = "ui://photonics-lab/connections-v1.html"
READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
ExposureStops = Annotated[int, Field(strict=True, ge=1, le=4)]
AbsoluteExposure = Annotated[int, Field(strict=True, ge=-13, le=-1)]
CameraSelection = Literal["both", "1", "2"]
Detection = Literal["none", "glass", "droplets", "markers"]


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
        "home",
        "mesh_only",
        "jog",
        "move_axes",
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
    exposure_log2_s: AbsoluteExposure | None = None
    delta_xyz: XYZ | None = None
    axes: dict[Literal["x", "y", "z"], Annotated[float, Field(strict=True, allow_inf_nan=False)]] | None = None
    clear_saved_mesh: bool = Field(default=False, strict=True)
    without_nano: StrictBool = False
    return_home: StrictBool = True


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


def laser_blocked(mode):
    return {"mode": mode, "status": "blocked", "can_request_approval": False,
            "blockers": [{"code": "laserUnavailable", "next_step": laser.UNAVAILABLE}]}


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
    if cmd.speeds is None and (action in CYCLE_PROTOCOLS or action in ("head_move", "home", "jog", "move_axes") or
                               (require_speeds and action in ("create", "rehearsal"))):
        request.update(speed_request(cmd.language))
    return request


class Service:
    def __init__(self, runner, *, mcp_only=False, viewer_url=None):
        self.viewer_url = viewer_url
        self.runner = runner
        self.mcp_only = mcp_only
        self.snapshots = shortcuts.StatusSnapshots()
        self.printer_login_lock = Lock()
        self.printer_login_process = None

    def open_printer_login(self):
        if self.runner.mode != "hardware" or sys.platform != "win32":
            raise HTTPException(409, "Printer sign-in is available on the Windows hardware service.")
        from .hardware import windows_ssh
        host = os.getenv("SSH_HOST", "")
        with self.printer_login_lock:
            try:
                windows_ssh.destination(host)
                windows_ssh.plink_path()
                if windows_ssh.shared_session(host):
                    # Plink opens its sharing pipe before the operator authenticates.
                    return {"status": "pending"}
                if self.printer_login_process is not None and self.printer_login_process.poll() is None:
                    return {"status": "pending"}
                self.printer_login_process = subprocess.Popen(
                    [sys.executable, "-m", "lab_runtime.hardware.windows_ssh"],
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            except subprocess.TimeoutExpired as error:
                raise HTTPException(503, "Timed out checking the printer sign-in session.") from error
            except (OSError, RuntimeError, ValueError) as error:
                raise HTTPException(409, str(error)) from error
        self.snapshots.clear()
        return {"status": "opened"}

    def status(self, language="en", *, refresh=False, include=None):
        self.runner.workbench.check_process()
        status, _ = self.snapshots.probe(self.runner, include, fresh=refresh, reuse=False)
        reservation = shortcuts.reservation(self.runner.store)
        return {**status, "provider": self.runner.provider.name,
                "connections": connection_report(status, reservation, language)}

    def discover(self, language):
        return inventory_report(self.runner.devices.call("inventory", {}), language)

    def check_equipment(self, task, channel, target_xy, language, *, without_nano=False):
        if without_nano and task != "move":
            raise ValueError("Printer-only checks apply to movement only.")
        if (task in {"dispense", "manual_pump"}) != (channel is not None):
            raise ValueError("Specify a channel only for dispense or manual_pump. Both require one.")
        if (task == "dispense") != (target_xy is not None):
            raise ValueError("Specify bed target_xy in millimetres for dispense only.")
        outlet = None
        if task == "dispense":
            outlet = self.runner.devices.call("outlet_position", {"channel": channel, "target_xy": target_xy})
        status = self.status(language, refresh=True, include=["printer"] if without_nano else PROBES[task])
        isolation = self.runner.devices.call("standalone_status", {}) if without_nano else None
        return readiness(status, status["connections"], task, channel, target_xy, outlet, standalone=isolation)

    def instrument_request(self, language, command):
        if self.mcp_only:
            return {"tools": ["quick_status", "camera_view", "preview_head_move", "preview_home", "preview_jog",
                              "tool_positions", "preview_pump", "preview_dispense", "preview_cycle", "preview_spectrum"],
                    "message": "Use individual instrument tools in chat, or preview a single ordered cycle."}
        from urllib.parse import urlencode
        rid = self.runner.workbench.launch(language)
        return {"run_id": rid, "instrument_path": f"/instruments/{rid}/#" + urlencode({"command": command})}

    def initial_preview(self, run):
        if self.mcp_only:
            self.runner.tick(initial_run=run["id"])
            run = self.runner.store.snapshot(run["id"])
        return {"run": run}

    def stop_pump(self, channel):
        """Respect run ownership and mark an interrupted dose for operator inspection."""
        r = self.runner
        text = f"pump {channel} off"
        try:
            with r.workbench.lock:
                if r.workbench.run_id:
                    return r.workbench.execute(r.workbench.run_id, "chat",
                        {"text": text, "mode": "printer", "thread_id": "operator-stop"})
                with r.store.lock:
                    active = r.store.find(reserves_equipment)
                    dose = ((active or {}).get("plan") or {}).get("dose") or {}
                    if active and active.get("protocol") in CYCLE_PROTOCOLS and active.get("stage") == "dispense":
                        route = active["plan"]["routes"][active["cycle_index"]]
                        dose = route.get("dose_after_arrival") or {}
                    if active and dose.get("channel") == channel:
                        reply = r.all_off()
                        message = (f"Pump {channel} stopped." if reply.get("acknowledged") else
                                   "All-off requested. No acknowledgement. Check the pumps.")
                        return {"device": reply, "message": message}
                    if active:
                        return {"message": f"Pump {channel} has no active pulse in this run."}
                    reply = r.devices.call("stop_channel", {"channel": channel})
                    return {"device": reply, "message": f"Pump {channel} stopped."}
        finally:
            self.snapshots.clear()

    def act(self, cmd, *, require_speeds=False):
        r = self.runner
        action = cmd.action
        if (action == "custom_cycle" and r.mode != "simulation"
                and any(getattr(s, "laser", None) is not None for s in cmd.steps or [])):
            return laser_blocked(r.mode)
        if (cmd.exposure_stops is not None or cmd.exposure_log2_s is not None) and action != "capture_camera_pair":
            raise ValueError("Exposure adjustment belongs to a camera-pair capture.")
        if cmd.clear_saved_mesh and action not in ("home", "mesh_only", "head_move", "jog", "move_axes"):
            raise ValueError("Mesh unload requires a reviewed motion or stationary mesh preview.")
        if action == "custom_cycle" and (cmd.without_nano or not cmd.return_home):
            # Reject incompatible actions before asking for speeds or pump recipes.
            printer_only.check_route_options([step.model_dump() for step in cmd.steps or []],
                                             cmd.droplet_settings, without_nano=cmd.without_nano,
                                             return_home=cmd.return_home)
        elif not cmd.return_home or (cmd.without_nano and action not in ("home", "jog", "head_move", "move_axes")):
            raise ValueError("Printer-only mode requires an explicit motion request.")
        if action in ("chat", "create"):
            text = (cmd.message if action == "chat" else cmd.goal).casefold().strip(" .։!?")
            if stop := re.fullmatch(r"pump ([1-4]) off", text):
                channel = int(stop[1])
                return self.stop_pump(channel)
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
        if setup.get("unavailable") == "spectrum_acquisition" and self.mcp_only:
            return {"tool": "preview_spectrum", "settings_required": True, "procedure_tool": "get_raman_sop",
                    "message": ("Տես get_raman_sop։ Նշիր չափման տեսակը, ինտեգրման ժամանակը մվ-ով և միջինացումների քանակը։"
                                if cmd.language == "hy" else
                                "Follow get_raman_sop for 785 nm. Specify dark or sample, holder, fitted lens, "
                                "integration (ms) and averages. A sample needs a matching dark_run_id. "
                                "An unclassified detector reading is raw only.")}
        if setup:
            return setup
        if action == "manual_pump":
            if None in (cmd.channel, cmd.power_pct, cmd.seconds) or not cmd.power_pct:
                raise ValueError("Select a pump, nonzero power and duration.")
            goal = f"{'Պոմպ' if cmd.language == 'hy' else 'Pump'} {cmd.channel} · {cmd.power_pct}% · {cmd.seconds:g} s"
            run = r.create(goal, cmd.language, protocol=action, droplet_settings=cmd.droplet_settings,
                           pump_request={"pump_channel": cmd.channel, "power_pct": cmd.power_pct, "seconds": cmd.seconds})
            return self.initial_preview(run)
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
            try:
                return {"device": r.all_off(), "message": "All-off command processed."}
            finally:
                self.snapshots.clear()
        if action == "create":
            return {"run": r.create(cmd.goal, cmd.language, cmd.scenario, speeds=cmd.speeds,
                                    droplet_settings=cmd.droplet_settings)}
        if action == "four_pump_cycle":
            goal = "Չորս պոմպերի ցիկլ" if cmd.language == "hy" else "Four-pump cycle"
            run = r.create(goal, cmd.language, protocol=action, speeds=cmd.speeds,
                           droplet_settings=cmd.droplet_settings)
            return self.initial_preview(run)
        if action in ("home", "mesh_only"):
            home = action == "home"
            motion = {"frame": "absolute", "axes": dict(zip("xyz", HOME_XYZ)) if home else {}, "preset": action,
                      "clear_saved_mesh": cmd.clear_saved_mesh or not home, "without_nano": cmd.without_nano}
            goal = "Return to the lab home position" if home else "Unload saved bed mesh without moving"
            run = r.create(goal, cmd.language, protocol="manual_move", motion=motion, speeds=cmd.speeds)
        elif action == "move_axes":
            if not cmd.axes:
                raise ValueError("Specify at least one absolute printer axis in millimetres.")
            motion = {"frame": "absolute", "axes": cmd.axes}
            if cmd.without_nano:
                motion["without_nano"] = True
            if cmd.clear_saved_mesh:
                motion["clear_saved_mesh"] = True
            run = r.create("Position printer axes", cmd.language, protocol="manual_move", motion=motion, speeds=cmd.speeds)
        elif action == "jog":
            if not cmd.delta_xyz or not any(cmd.delta_xyz):
                raise ValueError("Specify at least one nonzero offset in millimetres.")
            axes = {axis: value for axis, value in zip("xyz", cmd.delta_xyz) if value}
            motion = {"frame": "relative", "axes": axes}
            if cmd.without_nano:
                motion["without_nano"] = True
            if cmd.clear_saved_mesh:
                motion["clear_saved_mesh"] = True
            run = r.create("Jog printer", cmd.language, protocol="manual_move", motion=motion, speeds=cmd.speeds)
        elif action == "head_move":
            if cmd.target is None:
                raise ValueError("Specify a tool and its target.")
            motion = cmd.target.motion()
            if cmd.clear_saved_mesh:
                motion["clear_saved_mesh"] = True
            if cmd.without_nano:
                if cmd.target.tool not in ("nozzle", "raman"):
                    raise ValueError("Use nozzle or Raman positioning for a printer-only move.")
                motion["without_nano"] = True
            goal = f"{cmd.target.tool} · X{cmd.target.x:g} Y{cmd.target.y:g} Z{cmd.target.z:g} mm"
            run = r.create(goal, cmd.language, protocol="manual_move", motion=motion, speeds=cmd.speeds)
        elif action == "capture_camera_pair":
            goal = (f"Capture a camera pair at {cmd.exposure_stops} EV lower exposure"
                    if cmd.exposure_stops is not None else "Capture a camera pair")
            if cmd.exposure_log2_s is not None:
                goal = f"Capture a camera pair at 2^{cmd.exposure_log2_s} s"
            run = r.create(goal, cmd.language, protocol=action, exposure_stops=cmd.exposure_stops,
                           exposure_log2_s=cmd.exposure_log2_s)
        elif action == "custom_cycle":
            if not cmd.steps:
                raise ValueError("Provide the ordered cycle steps to preview.")
            goal = "Փորձի քայլեր" if cmd.language == "hy" else "Custom experiment cycle"
            run = r.create(goal, cmd.language, protocol=action, steps=cmd.steps, speeds=cmd.speeds,
                           droplet_settings=cmd.droplet_settings, without_nano=cmd.without_nano,
                           return_home=cmd.return_home)
        if action in ("head_move", "home", "mesh_only", "jog", "move_axes", "capture_camera_pair", "custom_cycle"):
            r.tick(initial_run=run["id"])
            result = {"run": r.store.snapshot(run["id"])}
            if self.mcp_only and action in ("custom_cycle", "home", "mesh_only", "jog", "move_axes", "head_move"):
                result.update(review_details(result["run"]))
            if not self.mcp_only:
                result["review_path"] = f"/?run={run['id']}"
            return result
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


def spectrum_review_text(settings, language, lcu_sequence=None):
    hy = language == "hy"
    details = (f"AvaSpec {settings.get('serial', '?')} · {settings['integration_ms']:g} ms"
               f" × {settings['averages']} {'միջինացում' if hy else 'averages'}")
    if "excitation_nm" in settings:
        details += f" · {'Գրգռում' if hy else 'Excitation'} {settings['excitation_nm']:g} nm"
    if lcu_sequence is not None:
        sequence = LcuSequence.model_validate(lcu_sequence)
        return f"{details} · {settings['laser']['controller_id']}\n" + sequence.review(settings, language)
    if exposure := settings.get("laser"):
        duration = settings["integration_ms"] * settings["averages"]
        action = "Լազերի սիմուլյացիա" if hy else "SIMULATED LASER"
        off = "ապա անջատում" if hy else "then simulated off"
        return (f"{details} · {action} {exposure['controller_id']} · "
                f"{exposure['power_pct']}% · {duration:g} ms · {off}")
    return details + (" · առանց լազերի կառավարման" if hy else " · detector only, no laser control")


def cycle_review_text(plan, language):
    """Format only signed plan data for the operator's approval form."""
    hy = language == "hy"
    lines = []
    routes = plan["routes"]
    focus = plan.get("focus")
    if focus:
        settings = focus["settings"]
        count = sum(len(t["verified_z_mm"]) for t in focus["targets"])
        duration = count * settings["integration_ms"] * settings["averages"]
        lines.append(f"Raman Z sweep · {count} scans · {duration:g} ms combined integration")
        lines.append(spectrum_review_text(settings, language))
        lines.append("One stationary scan per listed target height. Laser off before every move and return home.")
        if focus.get("glass_reference"):
            lines.append(f"Matched glass reference · {focus['glass_reference']}")
        for t in focus["targets"]:
            heights = " → ".join(f"{z:g}" for z in t["verified_z_mm"])
            band = f" · {t['band_cm1'][0]:g}–{t['band_cm1'][1]:g} cm⁻¹" if t.get("band_cm1") else " · automatic peak"
            lines.append(f"{t['name']} · bed XY {t['target_xy']} · absolute Z {heights} mm{band}")
    dry_path = (len(routes) > 1 or any("path" in r for r in routes)) and all(
        leg["action"] in ("move", "path", "circle", "home", "lift") and "start" in leg for leg in routes
    )
    if dry_path:
        start = " / ".join(f"{v:g}" for v in routes[0]["start"])
        finish = " / ".join(f"{v:g}" for v in routes[-1]["end"])
        lines.append((f"Մեկ հաստատում ամբողջ ուղու համար · {len(routes)} հատված · առանց հեղուկի մատակարարման"
                      if hy else f"One approval for the entire route · {len(routes)} {'leg' if len(routes) == 1 else 'legs'} · no dispensing"))
        lines.append(("Տպիչի սկիզբ → ավարտ" if hy else "Printer start → finish") + f" XYZ (mm) {start} → {finish}")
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
        elif action == "camera_pair":
            title = "Երկու լուսանկար" if hy else "Take two unregistered camera photos"
        elif action == "spectrum":
            title = spectrum_review_text(route["spectrum_after_arrival"], language)
        elif action == "path":
            step = plan["steps"][number - 1]
            title = "Շարունակական ուղի առանց միջանկյալ կանգառների" if hy else "Continuous path, no intermediate stops"
            title += f" · {step['tool']} · {len(route['path'])} " + ("կետ" if hy else "points")
            if "start" in route:
                # All XY segments share one height and one feed. Show every ordered printer coordinate.
                label = "Տպիչ" if hy else "Printer"
                points = " → ".join(f"({x:g}, {y:g})" for x, y, _ in [route["start"], *route["waypoints"]])
                lines.append(f"{number}. {title} · Z{route['end'][2]:g} · {route['speeds_mm_s'][0]:g} mm/s")
                lines.append(f"  {label} XY (mm) {points}")
                continue
        elif action == "circle":
            tool = plan["steps"][number - 1]["tool"]
            circle = route["circle"]
            x, y, z = route["tool_target"]
            direction = "CW" if circle["clockwise"] else "CCW"
            title = ("Շրջան առանց միջանկյալ կանգառների" if hy else "Continuous circle, no intermediate stops")
            title += (f" · {tool} X{x:g} Y{y:g} Z{z:g} · R{circle['radius_mm']:g} mm · "
                      f"{direction} · {circle['segments']} " + ("հատված" if hy else "segments"))
            if circle["visit_center"]:
                title += " · " + ("նախ կենտրոնով" if hy else "via center first")
            if "start" in route:
                # The signed center, radius, direction, count and first vertex define the entire rim.
                px, py, _ = circle["center_xyz"]
                rim = " / ".join(f"{v:g}" for v in route["end"])
                label = "Տպիչի կենտրոն" if hy else "Printer center"
                entry = "Մուտք և ավարտ" if hy else "Rim entry and finish"
                lines.append(f"{number}. {title} · {route['speeds_mm_s'][0]:g} mm/s")
                lines.append(f"  {label} X{px:g} Y{py:g} · {entry} XYZ (mm) {rim}")
                continue
        elif action == "move":
            title = plan["steps"][number - 1]["tool"]
        else:
            title = "Վերադարձ տուն" if hy else "Move to home position"
        if dry_path:
            # Keep long reviews readable without hiding clearance moves or actual feed rates.
            if action == "move" and title == "raman":
                target = route["tool_target"]
                title += f" X{target[0]:g} Y{target[1]:g}"
                if focus:
                    title += f" Z{target[2]:g} · scan {raman_focus.target_at(focus, route['step_index'])['name']}"
            points = [
                " / ".join(f"{axis:g}" for axis in point) + f" ({speed:g} mm/s)"
                for point, speed in zip(route["waypoints"], route["speeds_mm_s"], strict=True)
            ]
            path = " → ".join(points) or ("Արդեն տեղում է" if hy else "Already there")
            lines.append(f"{number}. {title} · {path}")
            continue
        lines.append(f"{number}. {title}")
        if target := route.get("tool_target"):
            lines.append(f"  {'Նպատակակետ' if hy else 'Tool target'} X{target[0]:g} Y{target[1]:g} mm")
        if "start" in route:
            poses = [" / ".join(f"{axis:g}" for axis in route["start"])]
            for point, speed in zip(route["waypoints"], route["speeds_mm_s"], strict=True):
                poses.append(" / ".join(f"{axis:g}" for axis in point) + f" ({speed:g} mm/s)")
            lines.append(f"  {'Տպիչ' if hy else 'Printer'} XYZ (mm) " + " → ".join(poses))
        else:
            lines.append("  " + ("Ուղին ստուգված չէ" if hy else "Route not verified"))
        if action in ("pump", "droplet"):
            lines.append(f"  {'Ժամանումից հետո' if hy else 'After arrival'} · {dose['power_pct']}% · {dose['seconds']:g} s")
    for channel, recipe in sorted(plan.get("droplet_settings", {}).items()):
        label = "Մեկ կաթիլ" if hy else "One-droplet settings"
        lines.append(f"{label} · {'Պոմպ' if hy else 'Pump'} {channel} · {recipe['material']} · "
                     f"{recipe['power_pct']}% · {recipe['seconds']:g} s")
    return "\n".join(lines)


def review_details(run):
    plan = run.get("plan") or {}
    language = run["language"]
    result = {"blockers": explain_blockers(plan, language)}
    if plan.get("purpose") == "custom_cycle":
        result["review"] = cycle_review_text(plan, language)
    elif plan.get("purpose") == "manual_pump":
        dose = plan["dose"]
        channel = dose["channel"]
        name = "Պոմպ" if language == "hy" else "Pump"
        position = "Ընթացիկ դիրքում" if language == "hy" else "At the current position without moving"
        result["review"] = f"{position} · {name} {channel} · {dose['power_pct']}% · {dose['seconds']:g} s"
        if recipe := (plan.get("droplet_settings") or {}).get(str(channel)):
            label = "Մեկ կաթիլ" if language == "hy" else "One droplet"
            result["review"] += f"\n{label} · {recipe['material']} · {recipe['power_pct']}% · {recipe['seconds']:g} s"
    elif plan.get("purpose") == "spectrum":
        title = "Գրանցում ընթացիկ դիրքում" if language == "hy" else "Measure at current position without moving"
        result["review"] = title + "\n" + spectrum_review_text(plan["settings"], language, plan.get("lcu_sequence"))
        if plan.get("laser_pose"):
            xyz = " / ".join(f"{v:g}" for v in plan["laser_pose"]["capture_pose"])
            result["review"] += f"\nPrinter XYZ (mm) {xyz}"
    elif plan.get("purpose") == "manual_move":
        result["review"] = shortcuts.motion_review(plan, language)
        if issue := plan.get("preview_blocker"):
            result["blockers"] = shortcuts.motion_blockers(issue, language)
    if plan.get("printer_only"):
        notice = ("Միայն տպիչը։ Nano-ն կարող է միացված մնալ USB-ով։ Հաստատիր, որ բոլոր չորս պոմպերի "
                  "շարժիչների սնուցումը ֆիզիկապես անջատված է, իսկ ուղին՝ ազատ։ Nano-ի հետ կապ և դոզավորում չեն լինելու։"
                  if language == "hy" else
                  "Printer only. Nano USB can stay connected. Confirm pump power is physically disconnected "
                  "from all four motors and the path is clear. No Nano communication or dispensing.")
        result["review"] = notice + "\n" + result["review"]
    if plan.get("raman_sop"):
        result["raman_sop"] = plan["raman_sop"]
        result["review"] += "\n" + raman_sop.review(plan, language)
    if motion_review.required(plan, run.get("mode")):
        result["laser_off_required"] = True
        result["laser_off_check"] = motion_review.prompt(language)
        if (run.get("motion_review_nonce") and run.get("status") == "awaiting_approval"
                and run.get("approved_revision") == run["revision"]):
            result["laser_off_check"] = motion_review.resume_note(run) + "\n" + result["laser_off_check"]
        if result.get("review"):
            result["review"] = result["laser_off_check"] + "\n" + result["review"]
    return result


def experiment_server(service):
    mcp = FastMCP("PhotonicsAI Experiments", instructions=(
        "For routine requests call the matching tool directly. No general status call, shell or restart first. "
        "Only use existing lab tools. Never edit, install, restart or reconfigure the lab to operate it. "
        "Use preview_circle for circles and preview_waypoints for other continuous paths. Set continuous=false for distinct stops. Never split points into separate approvals. "
        "For physical travel use approve_revision once. Its form collects local laser-off confirmation for the entire route. "
        "Never infer emission from a port or a previous check. If resume returns awaiting_approval, review the remaining route first. "
        "For explicit printer-only travel or requests to leave the pumps unused, set without_nano=true. "
        "Nano USB can stay connected. Pump motor power must be disconnected. If blocked, report the blocker. "
        "camera_view shows raw photos, live_camera_view links the viewer, quick_status checks equipment. "
        "Use calibrate_cameras only for explicit A-D recalibration. Check the proposed fit before saving. "
        "Use read_laser_controller_id for passive USB and nameplate lookup. Never claim a label is firmware readback. "
        "Use lcu_status for IPS files and passive USB evidence. Open the GUI only on explicit operator request. "
        "Use lcu_visa_status for discovery. Only on explicit request use connect_lcu (read_lcu_visa for COM10 only) for one "
        "operator-confirmed, power-isolated receive test. Never infer controller identity or beam state from bytes. "
        "Never set voltage, automate a GUI toggle or treat Laser Online as emission feedback. "
        "Use simulate_lcu_signals for virtual panel observations or simulate_lcu_capture for a saved comparison. "
        "Both are offline only. Never transmit captured bytes. "
        "Use rehearse_lcu_controls for explicit offline on/off and power rehearsals only. "
        "For simulated LCU scans use preview_lcu_sequence and approve the entire sequence once. "
        "stop_lcu_sequence only stops that simulation. Physical shutdown must be verified locally. "
        "Laser exposures are simulation only. Never substitute a detector scan for a blocked laser request. "
        "For every 785 nm measurement follow get_raman_sop in order. Confirm setup and fitted lens, never infer Z. "
        "Use preview_spectrum with raman.role=dark, inspect the recorded dark_check, then raman.role=sample "
        "with the matching dark_run_id. Keep laser emission off while waiting and throughout all movement. "
        "Only a trained local operator manages illumination. Confirm it is off via finish_raman_measurement after a hardware sample. "
        "Raw detector and cycle spectra cannot stand in for illuminated samples or shielded darks. "
        "Use calibrate_raman_z for measured stereo references. estimate_raman_z is advisory only. "
        "Use plan_raman_focus separately for each object. Never turn a lens gap into printer Z. "
        "Ask the operator for starting relative power and any permitted alternatives for each adaptive search. "
        "Never infer power from bytes, slider indices or requests. Record observed_power_pct separately at closeout. "
        "Use rehearse_raman_autofocus for offline searches, preview_raman_focus for reviewed simulated sweeps. "
        "Read the result with read_raman_focus. Use compare_raman_focus for existing scans at one location. "
        "preview_home combines optional raw views, saved mesh unload and home. "
        "Request only missing settings for this run. Show the review and use approve_revision once for execution."
    ))

    async def start_with_settings(cmd, ctx, *, execute=None):
        act = execute or service.act
        result = await asyncio.to_thread(act, cmd, require_speeds=True)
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
        return await asyncio.to_thread(act, ready, require_speeds=True)

    @mcp.tool(annotations=READ_ONLY)
    def quick_status(device: Instrument | None = None, refresh: bool = False, language: Language = "en") -> dict:
        """What's connected? Select printer for XYZ and mesh, pump for channels, cameras or raman.
        Display only. Reuses readings up to 5s unless refresh=True. No preflight needed before other tools."""
        return service.snapshots.quick(service.runner, device, language, refresh)

    @mcp.tool(annotations=READ_ONLY)
    async def run_status(run_id: CaptureID | None = None,
                         wait_seconds: Annotated[int, Field(strict=True, ge=0, le=20)] = 0) -> dict:
        """Progress, blockers and results of current or latest run. After approval, wait up to 20s in one call."""
        return await asyncio.to_thread(shortcuts.run_status, service.runner, run_id, wait_seconds)

    @mcp.tool(annotations=READ_ONLY)
    def lab_status(language: Language = "en", refresh: bool = False) -> dict:
        """Read raw device status, setup guidance, current reservation, mode and scientist.
        Use show_lab_connections for the interactive view. Refresh bypasses inventory caches."""
        return service.status(language, refresh=refresh)

    @mcp.resource(CONNECTION_VIEW, title="Lab connections",
                  app={"prefersBorder": True, "csp": {"connectDomains": [], "resourceDomains": []}})
    def connection_panel() -> str:
        """A self-contained view of the local lab's instruments and setup steps."""
        css = (MCP_UI / "connections.css").read_text(encoding="utf-8")
        component = (MCP_UI / "connections.js").read_text(encoding="utf-8")
        bridge = (MCP_UI / "connection-app.js").read_text(encoding="utf-8")
        return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f'<title>Lab connections</title><style>{css}</style></head>'
                '<body class="connection-app"><main id="connections"></main>'
                f'<script type="module">{component}\n{bridge}</script></body></html>')

    @mcp.tool(title="Show lab connections", annotations=READ_ONLY, app={"resourceUri": CONNECTION_VIEW})
    def show_lab_connections(device: Instrument | None = None, language: Language = "en") -> ToolResult:
        """Show current printer, Nano pumps, both cameras and Raman connections with setup steps.
        Optionally expand one device. Checks only configured links, without moving, capturing,
        dispensing, taking a reservation or changing settings."""
        report = service.status(language, refresh=True)["connections"]
        report["focus"] = device
        markers = {"connected": "🟢", "simulated": "🔵", "offline": "🔴", "limited": "🟠",
                   "busy": "🟠", "setup": "🟠", "detected": "🟠"}
        lines = [f"{report['mode']} · {report['platform']}"]
        if report["reservation"]:
            lines.append(report["reservation"]["message"])
        for row in report["devices"]:
            lines.append(f"{markers.get(row['state'], '⚪')} {row['name']} · {row['label']} · {row['summary']}")
            if "AvaSoft 8" in row["facts"]:
                lines.append("  AvaSoft 8 · " + row["facts"]["AvaSoft 8"])
            if row["id"] == device:
                lines.extend(f"  {i}. {step}" for i, step in enumerate(row["steps"], 1))
            elif row["state"] not in {"connected", "simulated"}:
                lines.append("  " + row["steps"][0])
        return ToolResult(content="\n".join(lines), structured_content=report)

    @mcp.tool(title="Find lab devices", annotations=READ_ONLY)
    def discover_lab_devices(language: Language = "en") -> dict:
        """List candidate serial ports, camera IDs in their assigned slots and AvaSpec USB devices.
        No serial connections, camera frames, network scans or configuration changes. Confirm
        physical identity with the operator before assigning a port or camera."""
        return service.discover(language)

    @mcp.tool(title="Check experiment readiness", annotations=READ_ONLY)
    def check_experiment_readiness(task: Task, channel: Annotated[int, Field(strict=True, ge=1, le=4)] | None = None,
                                   target_xy: XY | None = None, language: Language = "en",
                                   without_nano: bool = False) -> dict:
        """Check only the required instruments. For printer alone use task=move, without_nano=True. For dispense
        give the pump channel and bed target_xy in mm to check its shifted position and verified Z.
        Manual_pump needs a channel only. Measure_targets checks prerequisites for a fresh A–D
        pair. This creates no run, checks no route and grants no approval."""
        return service.check_equipment(task, channel, target_xy, language, without_nano=without_nano)

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def calculate_tool_coordinates(tool: ToolName, x: float, y: float, z: float | None = None) -> dict:
        """Convert the tool's bed XY to printer XY using the current calibration, without
        moving or reserving the lab. Z, if supplied, is absolute printer Z in mm.
        Preview the move separately to check reachability and the route."""
        target = ToolTarget(tool=tool, x=x, y=y, z=z)
        return service.runner.devices.call("resolve_tool_coordinates", target.model_dump(exclude_none=True))

    @mcp.tool(annotations=READ_ONLY)
    def tool_positions(targets_xy: Annotated[list[XY], Field(max_length=100)] | None = None,
                       tools: Annotated[list[ToolName], Field(min_length=1, max_length=6)] | None = None) -> dict:
        """All pump and Raman XY shifts in one call. Optional bed points [[x,y], ...] return printer XY
        and known pump working Z in mm, in input order. No hardware access or route approval."""
        selected = tools or ["nozzle", "pump_1", "pump_2", "pump_3", "pump_4", "raman"]
        return service.runner.devices.call("tool_positions", {"tools": selected, "targets_xy": targets_xy or []})

    @mcp.tool
    async def preview_head_move(tool: ToolName, x: float, y: float, z: float, ctx: Context,
                                speeds: CycleSpeeds | None = None, without_nano: bool = False,
                                clear_saved_mesh: bool = False, language: Literal["en", "hy"] = "en") -> dict | InputRequiredResult:
        """Preview positioning one selected outlet, nozzle or Raman spot over bed XY
        at absolute printer Z, all in mm. Ask for this move's XY/Z speeds. The head
        stays there. For nozzle or Raman moves without pump communication set without_nano=true.
        Nano USB can stay connected with pump motor power disconnected."""
        target = ToolTarget(tool=tool, x=x, y=y, z=z)
        cmd = Command(action="head_move", target=target, speeds=speeds, language=language,
                      without_nano=without_nano, clear_saved_mesh=clear_saved_mesh)
        result = await start_with_settings(cmd, ctx)
        return brief_preview(result) if without_nano else result

    def captured_images(exposure_stops=None):
        result = service.act(Command(action="capture_camera_pair", exposure_stops=exposure_stops))
        run = result["run"]
        if run["status"] != "completed":
            return ToolResult(content=[run.get("question") or run["status"]], structured_content=result,
                              is_error=exposure_stops is not None and run["status"] == "stopped")
        return image_result(run, run["observations"][0], result)

    def image_result(run, pair, result=None, *, camera="both", source=None, detect="none", preview=None):
        if (not re.fullmatch("[a-f0-9]{32}", pair["capture_id"]) or len(pair["images"]) != 2
                or not re.fullmatch("[a-f0-9]{32}", run["id"])):
            raise ValueError("Unexpected camera pair identifiers.")
        evidence = {"run_id": run["id"], "capture_id": pair["capture_id"], "mode": run["mode"],
                    "images": pair["images"], "registered": pair.get("registered", False),
                    "frame_times": pair["frame_times"]}
        if "calibration_revision" in pair:
            evidence["calibration_revision"] = pair["calibration_revision"]
            evidence["registered"] = pair.get("quality") == "ok"
        if "exposure" in pair:
            evidence["exposure"] = pair["exposure"]
        if source:
            evidence["source"] = source
            evidence["shown"] = [1, 2] if camera == "both" else [int(camera)]
            if "exposure" in evidence:
                evidence["exposure_log2_s"] = [c["value_log2_s"] for c in evidence.pop("exposure")["cameras"]]
        overlay = None
        if detect != "none":
            try:
                evidence["measurement"], overlay = shortcuts.camera_analysis(
                    service.runner, run["id"], pair["capture_id"], detect)
            except (KeyError, TypeError, OSError, ValueError, RuntimeError) as error:
                evidence["analysis_error"] = str(error)
            evidence["view"] = "annotated" if overlay else "original"
        summary = {**preview, "camera_view": evidence} if preview is not None else evidence
        contents = [json.dumps(summary, ensure_ascii=False)]
        root = service.runner.root.resolve()
        directory = root / "runs" / run["id"] / "captures" / pair["capture_id"]
        for i, relative in enumerate(pair["images"], 1):
            path = (root / relative).resolve(strict=True)
            if path.parent != directory or path.name not in (f"camera-{i}.jpg", f"camera-{i}.png"):
                raise ValueError("Unexpected camera artifact path.")
            if camera in ("both", str(i)):
                contents.append(Image(data=overlay[i-1], format="jpeg") if overlay else Image(path=path))
        return ToolResult(content=contents, structured_content=result or summary)

    def brief_preview(result):
        if not isinstance(result, dict) or "run" not in result:
            return result
        run = result["run"]
        output = shortcuts.brief_run(run)
        if run.get("plan"):
            output.update(review_details(run))
            if run["plan"].get("printer_only"):
                output["printer_only"] = True
        return output

    def text_result(data):
        return ToolResult(content=[json.dumps(data, ensure_ascii=False)], structured_content=data)

    @mcp.tool(title="Show the lab cameras")
    def camera_view(source: Literal["fresh", "latest"] = "fresh", camera: CameraSelection = "both",
                    detect: Detection = "none", exposure_log2_s: AbsoluteExposure | None = None) -> ToolResult:
        """Show unedited photos now, or source=latest for saved photos. No movement.
        Optional detect=markers, glass or droplets uses calibrated full-size frames.
        Set exposure_log2_s only when asked to change and save both cameras, e.g. -7 for 1/128 s.
        Omit it to keep the setting. A less negative value is brighter."""
        if source == "latest":
            if exposure_log2_s is not None:
                raise ValueError("Exposure can be changed only with a fresh view.")
            run, pair = shortcuts.latest_raw_pair(service.runner.store)
        else:
            run = service.act(Command(action="capture_camera_pair", exposure_log2_s=exposure_log2_s))["run"]
            if run["status"] != "completed":
                return text_result(shortcuts.brief_run(run))
            pair = run["observations"][0]
        return image_result(run, pair, camera=camera, source=source, detect=detect)

    @mcp.tool(title="Preview return home")
    async def preview_home(ctx: Context, speeds: CycleSpeeds | None = None, clear_saved_mesh: bool = False,
                           without_nano: bool = False, include_camera_view: bool = False,
                           language: Language = "en") -> ToolResult | InputRequiredResult:
        """Home to X100 Y222 Z200 mm. Optionally show both fresh raw views now.
        Only if requested, preview unloading the active saved mesh before motion.
        without_nano skips Nano communication even with USB connected. Disconnect pump motor power. No firmware homing.
        One exact approval covers preparation and travel. Nothing moves during preview."""
        def prepare(cmd, *, require_speeds):
            if not include_camera_view or not cmd.speeds:
                return service.act(cmd, require_speeds=require_speeds)
            photos = service.act(Command(action="capture_camera_pair", language=language))["run"]
            if photos["status"] != "completed" and (not photos.get("question") or reserves_equipment(photos)):
                return {"camera_error": shortcuts.brief_run(photos), "status": "camera_unavailable",
                        "can_request_approval": False}
            try:
                result = service.act(cmd, require_speeds=require_speeds)
            except ValueError as error:
                result = {"status": "blocked", "message": str(error), "can_request_approval": False}
            return {**result, "photos": photos}

        cmd = Command(action="home", speeds=speeds, clear_saved_mesh=clear_saved_mesh,
                      without_nano=without_nano, language=language)
        result = await start_with_settings(cmd, ctx, execute=prepare)
        if not isinstance(result, dict):
            return result
        photos = result.pop("photos", None)
        preview = brief_preview(result)
        if photos and photos["status"] == "completed":
            return image_result(photos, photos["observations"][0], source="fresh", preview=preview)
        if photos:
            preview["camera_error"] = shortcuts.brief_run(photos)
        return text_result(preview)

    @mcp.tool(title="Preview unloading the active bed mesh")
    def preview_mesh_clear(language: Language = "en") -> dict:
        """Unload active bed compensation after approval without moving. Keeps the saved profile.
        For a request to also go home, use preview_home(clear_saved_mesh=True) instead."""
        return brief_preview(service.act(Command(action="mesh_only", language=language)))

    @mcp.tool(title="Preview a relative printer move")
    async def preview_jog(ctx: Context, dx: float = 0, dy: float = 0, dz: float = 0,
                          speeds: CycleSpeeds | None = None, without_nano: bool = False,
                          clear_saved_mesh: bool = False, language: Language = "en") -> dict | InputRequiredResult:
        """Preview a relative move in mm. Positive Z lifts. Use without_nano for isolated printer-only motion."""
        cmd = Command(action="jog", delta_xyz=[dx, dy, dz], speeds=speeds, language=language,
                      without_nano=without_nano, clear_saved_mesh=clear_saved_mesh)
        return brief_preview(await start_with_settings(cmd, ctx))

    @mcp.tool(title="Show saved camera photos", annotations=READ_ONLY)
    def view_experiment_images(run_id: CaptureID, capture_id: CaptureID | None = None) -> ToolResult:
        """Show both archived camera frames inline. Defaults to this run's latest pair.
        No new capture or equipment commands. Use inspect_experiment to select a capture_id."""
        run = service.runner.store.get(run_id)
        pair = next((o for o in reversed(run["observations"]) if o.get("images") and o.get("capture_id")
                     and (capture_id is None or o["capture_id"] == capture_id)), None)
        if not pair:
            raise ValueError("No matching camera pair recorded in this experiment.")
        return image_result(run, pair)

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
        """List experiments on the local lab computer."""
        return {"runs": summaries(service.runner)}

    @mcp.tool(title="Start printer sign-in")
    def start_printer_sign_in() -> dict:
        """On explicit operator request, open the local Windows SSH prompt for the configured
        printer. Verify the host fingerprint and enter credentials only in the console.
        Keep it open, then check show_lab_connections. This does not enable or start motion."""
        with service.runner.store.lock:
            service.runner.require_idle_lab(camera=False)
            try:
                return service.open_printer_login()
            except HTTPException as error:
                raise ValueError(error.detail) from error

    if not service.mcp_only:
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
        result = service.act(Command(action="inspect", run_id=run_id))
        if result.get("run") and service.mcp_only:
            result.update(review_details(result["run"]))
        return result

    @mcp.tool
    def refresh_motion_preview(run_id: str) -> dict:
        """Refresh the pose, calibration and readiness for an unapproved route or cycle."""
        result = service.act(Command(action="refresh_motion", run_id=run_id))
        if service.mcp_only:
            result = service.initial_preview(result["run"])
            result.update(review_details(result["run"]))
        return result

    @mcp.tool
    async def approve_revision(
        run_id: str, revision: int, ctx: Context,
        wait_seconds: Annotated[int, Field(strict=True, ge=0, le=20)] = 0,
    ) -> dict | InputRequiredResult:
        """Review one revision. Physical motion requires local laser-off confirmation in the same form.
        Optionally wait up to 20s for a compact result."""
        run = service.runner.store.get(run_id)
        if run["status"] != "awaiting_approval" or run["revision"] != revision:
            raise ValueError("Open the current plan and approve its exact revision.")
        accepted = False
        motion_confirmation = None
        if run["mode"] == "hardware":
            plan = run["plan"]
            if plan.get("blockers"):
                raise ValueError("Resolve the blockers and refresh the preview before approval.")
            raman_sop.check_before_run(service.runner, run)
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
            hy = run["language"] == "hy"
            title = "Հաստատում եմ հենց այս տարբերակը" if hy else "Approve this exact revision"
            if plan.get("printer_only"):
                title = ("Հաստատում եմ, որ պոմպերի սնուցումն անջատված է, և հաստատում եմ այս տարբերակը" if hy else
                         "Confirm pump power is disconnected and approve this exact revision")
            if plan.get("raman_sop"):
                title = ("Հաստատում եմ Ռամանի նշված ստուգումներն ու այս տարբերակը" if run["language"] == "hy" else
                         "I confirm the listed Raman checks and approve this exact revision")
            details = review_details(run)
            review = details.get("review") or json.dumps(preview, ensure_ascii=False)
            motion_form = None
            key = f"approve_{run_id}_{revision}"
            if details.get("laser_off_required"):
                key = motion_review.request_key(run, service.runner.motion_session)
                motion_form = motion_review.form(run["language"], title)
                if not details.get("review"):
                    review = details["laser_off_check"] + "\n" + review
            question = ((f"Հաստատե՞լ ֆիզիկական փորձը {run_id}, տարբերակ {revision}։" if hy else
                         f"Approve physical experiment {run_id}, revision {revision}?") + "\n" + review)
            if ctx._is_modern_protocol():
                response = (ctx.input_responses or {}).get(key)
                if response is None:
                    return InputRequiredResult(
                        input_requests={
                            key: ElicitRequest(
                                params=ElicitRequestFormParams(
                                    message=question,
                                    requested_schema=motion_form.model_json_schema() if motion_form else {
                                        "type": "object",
                                        "properties": {
                                            "value": {
                                                "type": "boolean",
                                                "title": title,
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
                    and (not motion_form or response.content.get("laser_off") is True)
                )
            else:
                try:
                    if motion_form:
                        reply = await ctx.elicit(question, response_type=motion_form)
                        accepted = (reply.action == "accept" and reply.data.laser_off is True
                                    and reply.data.value is True)
                    else:
                        reply = await ctx.elicit(question, response_type=bool, response_title=title)
                        accepted = reply.action == "accept" and reply.data is True
                except Exception:
                    if service.mcp_only or motion_form:
                        return {"approval_required": True, "revision": revision, "run_id": run_id,
                                "message": "No approval received. Retry approve_revision in a Codex chat "
                                           "that supports MCP elicitation. The run has not started."}
                    return {
                        "approval_required": True,
                        "revision": revision,
                        "review_path": f"/?run={run_id}",
                        "message": "Open this experiment in the local website to review and approve the physical plan.",
                    }
            if not accepted:
                return {"approved": False, "revision": revision}
            if motion_form:
                motion_confirmation = key
        result = {"run": await asyncio.to_thread(
            service.runner.control, "approve", run_id, revision=revision,
            isolation_confirmed=run["mode"] == "hardware" and run["plan"].get("printer_only") is True and accepted,
            raman_confirmed=run["mode"] == "hardware" and bool(run["plan"].get("raman_sop")) and accepted,
            motion_confirmation=motion_confirmation,
        )}
        if wait_seconds:
            return await asyncio.to_thread(shortcuts.run_status, service.runner, run_id, wait_seconds)
        return result

    @mcp.tool
    def answer_question(run_id: str, answer: str) -> dict:
        """Answer the outstanding scientific question for this run."""
        return service.act(Command(action="answer", run_id=run_id, answer=answer))

    @mcp.tool(title="Stop the current experiment")
    def stop_current_run() -> dict:
        """Only on a request to stop or cancel the current experiment. Never resumes or approves."""
        run = service.runner.store.find(reserves_equipment)
        if not run:
            return {"mode": service.runner.mode, "status": "idle", "reserved": False}
        if run["status"] == "desk_open" or run.get("uncertain") or run["status"] in TERMINAL:
            return shortcuts.brief_run(run)
        return shortcuts.brief_run(service.runner.control("stop", run["id"]))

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

    async def confirm_shutdown(ctx, key, message, *, ask_power=False):
        title = "I verified emission off locally and confirm this observation"
        if ctx._is_modern_protocol():
            reply = (ctx.input_responses or {}).get(key)
            if reply is None:
                schema = {"type": "object", "properties": {"value": {"type": "boolean", "title": title}},
                          "required": ["value"]}
                if ask_power:
                    schema = raman_sop.PowerCloseout.model_json_schema()
                return InputRequiredResult(input_requests={key: ElicitRequest(params=ElicitRequestFormParams(
                    message=message, requested_schema=schema))})
            accepted = (isinstance(reply, ElicitResult) and reply.action == "accept"
                        and (reply.content or {}).get("value") is True)
            if accepted and ask_power:
                return raman_sop.PowerCloseout.model_validate(reply.content)
        else:
            try:
                if ask_power:
                    reply = await ctx.elicit(message, response_type=raman_sop.PowerCloseout)
                    if reply.action == "accept" and reply.data.value is True:
                        return reply.data
                    accepted = False
                else:
                    reply = await ctx.elicit(message, response_type=bool, response_title=title)
                    accepted = reply.action == "accept" and reply.data is True
            except Exception:
                accepted = False
        if not accepted:
            return {"recorded": False, "message": "No operator check received. The lab remains reserved."}
        return None

    @mcp.tool
    async def reconcile_interruption(run_id: str, operator_observation: str, ctx: Context) -> dict | InputRequiredResult:
        """Close an uncertain run after local inspection. Interrupted Raman samples need a beam-off check.
        Never repeats a physical action or switches off a laser."""
        cmd = Command(action="reconcile", run_id=run_id, answer=operator_observation)
        runner = service.runner
        run = runner.store.get(run_id)
        if not raman_sop.needs_shutdown_check(run) or not run.get("uncertain"):
            return service.act(cmd)
        if run.get("ticket") or not operator_observation.strip():
            raise ValueError("Wait for the device call to finish, then record the operator's observation.")
        revision = run["revision"]
        digest = hashlib.sha256(operator_observation.encode()).hexdigest()
        message = (f"Interrupted Raman sample {run_id}, revision {revision}. "
                   "Confirm emission is off now and the Laser ON indicator is unlit. "
                   "Software cannot verify or disable emission. This releases the lab without retrying the scan. "
                   f"Operator observation — {operator_observation[:1000]}")
        pending = await confirm_shutdown(ctx, f"raman_interrupted_{run_id}_{revision}_{digest}", message)
        if pending is not None:
            return pending
        return {"run": runner.control("reconcile", run_id, answer=operator_observation,
                                      revision=revision, shutdown_confirmed=True)}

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
                            speeds: CycleSpeeds | None = None, droplet_settings: DropletSettings | None = None,
                            without_nano: StrictBool = False, return_home: StrictBool = True,
                            continuous: StrictBool = True) -> dict | InputRequiredResult:
        """Preview an ordered experiment without moving or dispensing. Translate the
        operator's instructions into droplet, pump, move, path, circle, camera_pair, capture, spectrum or home steps.
        Use droplet for one drop from an outlet, and pump for an explicitly timed pulse.
        Resolve named targets to confirmed bed XY in mm. For every new run, including repeats,
        ask for XY and Z speeds and each participating pump's material, one-droplet power and
        duration. Omit these fields to ask here, or pass the operator's answers for this run.
        Use camera_pair for two photos at the camera pose on Windows. Capture requires
        registered stereo. Spectrum positions the Raman spot at target_xyz (verified Z),
        then records one detector spectrum with integration_ms, averages, optional serial
        and excitation_nm. Optional laser settings are only for simulated 785 nm exposures.
        Physical laser requests block the entire cycle. The final step returns home by default.
        Adjacent moves of one tool at the same Z >= 20 mm run continuously by default.
        Set continuous=false for individual move stops. Explicit path and circle steps always trace continuously.
        Tool and height changes, home and instrument actions keep separate checks.
        Only dry positioning may use without_nano (pump power physically disconnected) or return_home=false.
        Show the full route, settings and blockers. One approval covers the entire revision."""
        moves = ordered_moves([s.model_dump(exclude_none=True) for s in steps], continuous)
        return await start_with_settings(Command(action="custom_cycle", steps=moves, language=language, speeds=speeds,
                                                 droplet_settings=droplet_settings, without_nano=without_nano,
                                                 return_home=return_home), ctx)

    @mcp.tool(title="Preview dispensing at one or more points")
    async def preview_dispense(channel: Annotated[int, Field(strict=True, ge=1, le=4)],
                               targets_xy: Annotated[list[XY], Field(min_length=1, max_length=99)], ctx: Context,
                               power_pct: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None,
                               seconds: Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)] | None = None,
                               recipe: DropletRecipe | None = None, speeds: CycleSpeeds | None = None,
                               photos: Literal["none", "after_each", "after_last"] = "none",
                               language: Language = "en") -> dict | InputRequiredResult:
        """One pump at ordered bed XY points in mm, then home. Omit power and seconds for one drop per point,
        or supply both for timed pulses. Request this run's recipe and speeds. Optional photos at the camera pose."""
        if (power_pct is None) != (seconds is None):
            raise ValueError("Supply both power_pct and seconds for a timed pulse, or omit both for one droplet.")
        steps = []
        for index, xy in enumerate(targets_xy):
            step = {"action": "droplet", "channel": channel, "target_xy": xy}
            if power_pct is not None:
                step.update(action="pump", power_pct=power_pct, seconds=seconds)
            steps.append(step)
            if photos == "after_each" or (photos == "after_last" and index == len(targets_xy) - 1):
                steps.append({"action": "camera_pair"})
        steps.append({"action": "home"})
        if len(steps) > 100:
            raise ValueError("The points, photos and return must fit in 100 steps.")
        cmd = Command(action="custom_cycle", steps=steps, speeds=speeds, language=language,
                      droplet_settings={str(channel): recipe} if recipe else None)
        return brief_preview(await start_with_settings(cmd, ctx))

    @mcp.tool(title="Preview Raman measurements at selected points")
    async def preview_raman_points(targets_xyz: Annotated[list[XYZ], Field(min_length=1, max_length=99)],
                                   settings: SpectrumSettings, ctx: Context, speeds: CycleSpeeds | None = None,
                                   language: Language = "en") -> dict | InputRequiredResult:
        """Position the Raman spot at each bed XY and verified absolute printer Z in mm,
        acquire raw detector readings, then home. Keep physical emission off throughout.
        For a supervised sample use get_raman_sop and a stationary preview_spectrum. Laser settings are simulation only."""
        steps = [{"action": "spectrum", "target_xyz": target, **settings.model_dump(exclude_none=True)}
                 for target in targets_xyz]
        steps.append({"action": "home"})
        cmd = Command(action="custom_cycle", steps=steps, speeds=speeds, language=language)
        return brief_preview(await start_with_settings(cmd, ctx))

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

    @mcp.tool(title="Check AvaSoft 8", annotations=READ_ONLY)
    def avasoft8_status() -> dict:
        """Check the local AvaSoft 8 app, detector availability and saved spectrum folders.
        Distinguish an installed application from a connected or busy USB spectrometer."""
        runner = service.runner
        app = avasoft.application_status(runner.mode, detailed=True)
        status = service.status(refresh=True, include=["raman"])
        detector = {k: v for k, v in status["raman"].items() if k != "avasoft8"}
        return {"mode": runner.mode, "application": app, "detector": detector,
                "folders": [str(d) for d in avasoft_files.data_roots(runner.root, runner.mode)],
                "reservation": status["connections"]["reservation"],
                "help": "Use list_avasoft_spectra to view saved data. Open AvaSoft 8 only on request. "
                        "Release the detector in AvaSoft before using preview_spectrum."}

    @mcp.tool(title="Open local AvaSoft 8")
    def open_avasoft8() -> dict:
        """Only on an explicit request to open AvaSoft 8, launch the configured Windows app
        on the lab computer. It may reserve the spectrometer. Does not request a measurement."""
        with service.runner.store.lock:
            service.runner.require_idle_lab(camera=False)
            return avasoft.open_application(service.runner.mode)

    @mcp.tool(title="List saved AvaSoft spectra", annotations=READ_ONLY)
    def list_avasoft_spectra(limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 25) -> dict:
        """List recent local AvaSoft 8 spectra and exported files by file_id, newest first.
        Includes saved AvaSoftX CSV exports. Does not start AvaSoft or access the detector."""
        return avasoft_files.catalog(service.runner.root, service.runner.mode, limit)

    @mcp.tool(title="Plot a saved AvaSoft spectrum", annotations=READ_ONLY)
    def read_avasoft_spectrum(file_id: CaptureID | None = None,
                              scan: Annotated[int, Field(strict=True, ge=1)] | None = None,
                              trace: Literal["scope", "dark", "reference", "dark_corrected"] = "scope",
                              excitation_nm: Annotated[float, Field(strict=True, ge=1, le=100000)] | None = None,
                              axis: Literal["wavelength_nm", "raman_shift_cm_inverse"] | None = None,
                              include_samples: bool = False) -> ToolResult:
        """Plot the newest saved AvaSoft export or select a file_id. Default is raw scope and the last
        scan (1-based). Supply verified axis for native RMN8/RMD8. Dark_corrected subtracts
        the saved dark trace. Use excitation_nm only for known wavelength-to-shift conversions.
        Imported files are not fresh measurements. No instrument or approval required."""
        runner = service.runner
        if file_id is None:
            files = avasoft_files.catalog(runner.root, runner.mode, 1)["files"]
            if not files:
                raise ValueError("No saved AvaSoft export found. Check the folders in avasoft8_status.")
            file_id = files[0]["file_id"]
        record, columns = avasoft_files.read_export(runner.root, runner.mode, file_id, scan, trace,
                                                    excitation_nm, axis)
        return spectrum_result(record, columns, include_samples)

    @mcp.tool(annotations=READ_ONLY)
    def read_laser_controller_id(port: laser.PortName | None = None) -> dict:
        """Check the laser controller's USB adapter and local nameplate by port, e.g. COM10.
        Omit port to locate the adapter by its saved USB identifier. Never opens a port or sends commands.
        Report controller_label as a saved label only. Firmware ID, emission and interlock remain unverified."""
        return service.runner.devices.call("read_laser_controller_id", {"port": port})

    @mcp.tool(annotations=READ_ONLY)
    def laser_status(adapter_id: Annotated[str, Field(min_length=1, max_length=512)] | None = None) -> dict:
        """Check laser control support and USB adapter serials without opening any port.
        Pass a previously matched adapter_id to find its current port without another cable check.
        Unknown emission or interlock state must be checked locally. Discovery never authorizes control."""
        return service.runner.devices.call("laser_status", {"adapter_id": adapter_id})

    @mcp.tool
    def identify_laser_controller(
        port: Annotated[str, Field(min_length=1, max_length=256)] | None = None,
        check_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")] | None = None,
    ) -> dict:
        """Match a controller's USB cable by observing removal and return. No serial communication.
        Start with the connected port from laser_status, then pass just the check_id after each
        operator-confirmed cable change. Keep the laser safely shut down. Never assigns a device."""
        return service.runner.devices.call("identify_laser_controller", {"port": port, "check_id": check_id})

    @mcp.tool(title="Show the 785 nm Raman procedure", annotations=READ_ONLY)
    def get_raman_sop(run_id: CaptureID | None = None, language: Language = "en") -> dict:
        """Read the full ordered lab SOP before Raman measurements. Optional run_id shows actual progress,
        outstanding operator checks and the next action. No reservation, device access or laser control."""
        result = {"mode": service.runner.mode, **raman_sop.procedure(language)}
        if run_id:
            result["run"] = raman_sop.progress(service.runner.store.get(run_id))
        return result

    @mcp.tool(title="Record the local Raman operator's shutdown check")
    async def finish_raman_measurement(run_id: CaptureID, revision: Annotated[int, Field(strict=True, ge=1)],
                                       illumination: Literal["observed", "absent", "unknown"],
                                       end_session: StrictBool, ctx: Context,
                                       observed_power_pct: Power | None = None) -> dict | InputRequiredResult:
        """Record the operator's actual observation after a stationary hardware sample. Never operates equipment.
        For a percentage-based run omit observed_power_pct to ask in the same form. Do not copy the request.
        Confirm emission off before releasing the lab. Set end_session=true only after full local shutdown."""
        runner = service.runner
        run = runner.store.get(run_id)
        sid = raman_sop.pending_closeout(run, revision)
        requested = (run["plan"]["raman_sop"].get("focus_point") or {}).get("requested_power_pct")
        if observed_power_pct is not None and (requested is None or illumination != "observed"):
            raise ValueError("Only report relative power for an observed percentage-based measurement.")
        key = f"raman_off_{run_id}_{revision}_{sid}_{illumination}_{int(end_session)}_{observed_power_pct}"
        message = (f"Raman {run_id}, revision {revision}, spectrum {sid}. Reported illumination during scan "
                   f"was {illumination}. Confirm emission is off now and the Laser ON indicator is unlit. "
                   "The MCP cannot verify or disable the laser. ")
        ask_power = requested is not None and illumination == "observed" and observed_power_pct is None
        if ask_power:
            message += (f"Requested relative setting {requested}%. Enter only the actual observed percentage. "
                        "An unknown or different setting excludes the spectrum from adaptive focus. ")
        elif requested is not None:
            actual = f"{observed_power_pct}%" if observed_power_pct is not None else "unknown"
            message += f"Requested relative setting {requested}%. Confirm your observed setting was {actual}. "
            if requested != observed_power_pct:
                message += "This spectrum will be excluded from adaptive focus. "
        message += ("Session ending. Confirm key off and secured, detector off and AvaSoft closed if used."
                    if end_session else "Session continuing. Keep emission off during handling and motion.")
        pending = await confirm_shutdown(ctx, key, message, ask_power=ask_power)
        if isinstance(pending, raman_sop.PowerCloseout):
            observed_power_pct = int(pending.observed_power_pct) if pending.observed_power_pct else None
        elif pending is not None:
            return pending
        return raman_sop.finish(runner, run_id, revision, sid, illumination, end_session, observed_power_pct)

    def stationary_spectrum(settings, language, raman=None, *, lcu_sequence=None):
        runner = service.runner
        goal = "Գրանցել սպեկտրը" if language == "hy" else "Record a stationary detector spectrum"
        if raman:
            goal += f" · Raman 785 nm · {raman.role}"
        if lcu_sequence is not None:
            goal += " · " + ("LCU սիմուլյացիա" if language == "hy" else "LCU simulation")
        created = runner.create(goal, language, protocol="spectrum", spectrum_settings=settings,
                                raman=raman, lcu_sequence=lcu_sequence)
        runner.tick(initial_run=created["id"])
        run = runner.store.snapshot(created["id"])
        return {"run": run, **review_details(run)}

    @mcp.tool(title="Preview a simulation of a laser exposure and spectrum")
    def preview_laser_spectrum(
        controller_id: str,
        power_pct: Annotated[int, Field(strict=True, ge=10, le=100)],
        integration_ms: Annotated[float, Field(strict=True, ge=0.01, le=60000)],
        averages: Annotated[int, Field(strict=True, ge=1, le=100)] = 1,
        serial: str | None = None, language: Language = "en",
    ) -> dict:
        """Simulate one stationary 785 nm laser exposure during an approved detector scan.
        Use the simulation controller ID from laser_status. Exposure is integration_ms times
        averages. Review the exact revision and call approve_revision. Hardware is blocked."""
        settings = SpectrumSettings(integration_ms=integration_ms, averages=averages, serial=serial,
                                    excitation_nm=785, laser=LaserExposure(controller_id=controller_id, power_pct=power_pct))
        if service.runner.mode != "simulation":
            return laser_blocked(service.runner.mode)
        return stationary_spectrum(settings, language)

    @mcp.tool(title="Preview a detector spectrum")
    def preview_spectrum(integration_ms: Annotated[float, Field(strict=True, ge=0.01, le=60000)],
                         averages: Annotated[int, Field(strict=True, ge=1, le=100)] = 1,
                         serial: str | None = None,
                         excitation_nm: Annotated[float, Field(strict=True, ge=1, le=100000)] | None = None,
                         raman: raman_sop.RamanRequest | None = None,
                         language: Language = "en") -> dict:
        """Preview a stationary detector measurement. Follow get_raman_sop for 785 nm.
        Set raman={role: dark, holder: stage or cuvette, working_distance_mm: 4.5 or 9} for three
        settling scans and a shielded dark. For role=sample supply the same setup and dark_run_id.
        For supervised focus include raman.focus_point with name, target_xy, z_mm and either requested_power_pct
        or a raw lcu_slider index. The stage must already be at that pose. No laser setting is sent.
        Omit raman for a raw laser-off background only. No motion, pumps or laser control.
        Confirm integration (ms) and averages, up to 60 s per reading. Choose serial if needed.
        Review and approve this revision once, then read_spectrum. excitation_nm only sets the shift axis."""
        if raman and excitation_nm is None:
            excitation_nm = 785
        settings = SpectrumSettings(integration_ms=integration_ms, averages=averages, serial=serial,
                                    excitation_nm=excitation_nm)
        return stationary_spectrum(settings, language, raman)

    @mcp.tool(title="Show a recorded spectrum", annotations=READ_ONLY)
    def read_spectrum(run_id: CaptureID | None = None, spectrum_id: CaptureID | None = None,
                      include_samples: bool = False,
                      trace: Literal["auto", "raw", "dark_corrected"] = "auto") -> ToolResult:
        """Plot a saved spectrum. Auto uses sample minus matched dark if available, otherwise raw.
        Set trace=raw for the untouched recording or include_samples for arrays. No device access."""
        from .operator_spectra import recorded_spectrum
        record, columns = recorded_spectrum(service.runner, run_id, spectrum_id, trace)
        if record.get("raman_sop_version"):
            record["raman_sop"] = raman_sop.progress(service.runner.store.get(record["run_id"]))
        return spectrum_result(record, columns, include_samples)

    def spectrum_result(record, columns, include_samples):
        evidence = dict(record)
        if include_samples:
            evidence["samples"] = columns
        chart = Image(data=spectrum_plot(record, columns), format="png")
        return ToolResult(content=[json.dumps(evidence), chart], structured_content=evidence)

    @mcp.tool
    def offline_spectral_fixture() -> dict:
        """Generate one explicitly synthetic spectral fixture in simulation mode only."""
        return service.act(Command(action="spectral_fixture"))

    from .operator_tools import register_operator_tools
    register_operator_tools(mcp, service, start_with_settings, brief_preview, image_result, text_result)
    from .focus_tools import register_focus_tools
    register_focus_tools(mcp, service, start_with_settings, brief_preview)
    from .lcu_tools import register_lcu_tools
    from .raman_search_tools import register_search_tools
    register_lcu_tools(mcp, service, stationary_spectrum)
    register_search_tools(mcp, service)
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


def app_for(runner, *, worker=True, mcp_only=False, port=None):
    url = f"http://127.0.0.1:{port}/live" if type(port) is int and 1 <= port <= 65535 else None
    service = Service(runner, mcp_only=mcp_only, viewer_url=url)
    mcp_app = experiment_server(service).http_app(path="/")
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

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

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

    from .live_camera import mount_viewer
    mount_viewer(app, runner)
    app.mount("/mcp", mcp_app)
    if mcp_only:
        return app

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
        return await asyncio.to_thread(service.open_printer_login)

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

    app.mount("/static", StaticFiles(directory=STATIC))
    return app
