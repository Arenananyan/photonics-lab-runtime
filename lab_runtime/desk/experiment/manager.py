"""Run state, operator approval and experiment dispatch."""
from datetime import datetime, timezone
import json
import os
import re
import subprocess
from threading import Lock
import time
from uuid import uuid4

from .experimenter import (
    ROOT, LiveExperimenter, PrinterError, SimulationExperimenter, coordinates, load_profile, requested_travel_speed,
)
from .cylinder_loop import LOOP_START, PULSE_APPROVAL, advance_loop, prepare_approach
from . import dry_run
from . import glass_pump
from lab_runtime.manual_motion import parse_raman_target
from .glass_pump import PUMP_GLASS_MOVE
from .groq import CoordinatorError, GroqCoordinator
from .lab_assistant import CLIENT_ACTIONS, ChatFailure, answer_question, natural_route
from .printer_chat import (
    ActiveBedMesh, CLEAR_AND_PREVIEW, MOVE_COMMAND, STATUS_COMMANDS, is_printer_command,
    printer_query, printer_response,
)
from .pump_chat import PumpChat, pump as pump_driver
from .slide_assistant import DROP_ACTIONS, slide_context, slide_route
from .scientist import GOAL, Scientist
from .stereo_chat import GLASS_MOVE, VISION_COMMANDS, StereoSession, measured_raman_offset_xy, require_capture_target


START = {"start", "start demo", "run demo", "start experiment"}
APPROVE = {"yes", "yes position is correct", "yes its right", "yes the position is right",
           "approve", "approve pulse", "position is correct"}
REJECT = {"no", "no its wrong", "reject", "position is wrong", "cancel"}
CYLINDER_START = {"start cylinder dry run", "start cylinder pump run", "start raman positioning"}
CYLINDER_COMMANDS = CYLINDER_START | {"approve dry preparation", "detect dry cylinder", "preview dry run",
                                      "approve dry run", "cancel dry run", "approve cylinder pulse",
                                      "return without pulse", "cylinder run status"}
NUMBERED_PULSE = re.compile(r"pump ([1-4]) pulse (\S+)")
PUMP_PREFIXES = tuple(f"pump {channel} " for channel in pump_driver.CHANNELS)
PUMP_APPROVALS = {f"approve {prefix}pulse" for prefix in PUMP_PREFIXES}
PUMP_APPROVALS.update(f"approve pump {channel} run" for channel in pump_driver.CHANNELS)
PUMP_READS = {"pump status", "pump firmware"} | {
    prefix + action for prefix in PUMP_PREFIXES for action in ("status", "firmware")
}
PUMP_STOPS = {"pump off"} | {prefix + "off" for prefix in PUMP_PREFIXES}
PREPARE_PAIR = "prepare capture pair"
APPROVE_PAIR = "approve capture pair"
PAIR_PHASES = {"awaiting", "capture_ready", "capturing"}


def capture_stage(owner, with_pump, raman=False, *, travel_speed=None):
    run = {"id": uuid4().hex, "mode": "printer", "phase": "awaiting", "thread_id": owner,
           "dry_stage": "capture", "expires": time.monotonic() + dry_run.FRESH_SECONDS,
           "pump_enabled": with_pump, "raman_positioning": raman}
    if travel_speed is not None:
        run["travel_speed_mm_s"] = travel_speed
    return run


class Experiment:
    def __init__(self, *, simulation_only=False, use_codex=False, runs_dir=ROOT / "runs" / "experiment"):
        self.lock = Lock()
        self.run = None
        self.deleted_threads = set()
        self.stereo = StereoSession()
        self.coordinator = None if use_codex else GroqCoordinator()
        self.scientist = Scientist(use_codex=use_codex)
        self.assistant = self.scientist.model if use_codex else None
        self.simulation_only = simulation_only
        self.runs_dir = runs_dir
        self.pump = PumpChat()
        self.pwm_runs = {}

    def available(self):
        calibration, _ = glass_pump.calibration_info()
        llm = {
            "groq_model": self.coordinator.model if self.coordinator and self.coordinator.configured else None,
            "scientist_engine": self.scientist.engine,
            "assistant_engine": self.assistant.model if self.assistant else None,
            "simulation_only": self.simulation_only,
            "printer_available": not self.simulation_only and bool(os.environ.get("SSH_HOST")),
            "pump_configured": not self.simulation_only and bool(os.environ.get("PUMP_PORT")),
            **calibration,
        }
        if self.simulation_only:
            return {"live_available": False, "reason": "Server started in simulation-only mode.", **llm}
        try:
            load_profile()
        except (OSError, ValueError, KeyError) as error:
            return {"live_available": False, "reason": str(error), **llm}
        return {"live_available": True, **llm}

    def connections(self):
        """Check the printer and local USB device without opening the pump serial port."""
        usb = os.environ.get("PUMP_PORT") or os.environ.get("LAB_PUMP_PORT")
        present = None
        if usb and not self.simulation_only:
            if os.name == "nt":
                from serial.tools import list_ports
                present = any(port.device.casefold() == usb.casefold() for port in list_ports.comports())
            else:
                present = os.path.exists(usb)
        result = {"pump_usb_present": present,
                  "observed_at": datetime.now(timezone.utc).isoformat(), "printer": "unknown"}
        if self.simulation_only or not self.available()["printer_available"]:
            return result
        if self.lock.locked():
            result["printer"] = "busy"
            return result
        try:
            printer_query({"action": "status"})
            result["printer"] = "connected"
        except (OSError, ValueError):
            result["printer"] = "unavailable"
        return result

    def chat(self, request):
        text = request.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ValueError("Enter a message of up to 2000 characters.")
        thread = self.thread_id(request)
        text = text.strip()
        intent = " ".join(text.casefold().split())
        mode = request.get("mode")
        if mode not in (None, "printer", "simulation", "live"):
            raise ValueError("Unknown experiment mode.")
        discuss = request.get("chat_only") is True or intent.startswith("ask ")
        if mode == "printer" and intent == "off" and not discuss:
            intent = "pump off"
        # Stopping manual operation is global, even when the originating chat was removed.
        if mode == "printer" and intent in PUMP_STOPS and not discuss:
            parked = self.run
            if (parked and parked.get("dry_stage") == "at_target"
                    and intent in {"pump off", f"pump {dry_run.cylinder_channel(parked)} off"}):
                parked["pulse_unavailable"] = True
            if (parked and parked.get("pump_channel") and parked["phase"] == "awaiting"
                    and intent in {"pump off", f"pump {parked['pump_channel']} off"}):
                parked["phase"] = "cancelled"
            return self.pump_reply(intent)
        if thread in self.deleted_threads:
            raise ValueError("This chat was deleted.")
        pending = self.run
        if (pending and pending["phase"] == "awaiting" and pending["mode"] in {"live", "simulation"}
                and mode in {None, pending["mode"]} and pending.get("thread_id") == thread
                and (discuss or intent not in APPROVE | REJECT)):
            # A subsequent "yes" can now refer to this conversation instead of the pump.
            pending["needs_explicit_pulse"] = True
        internal = mode == "printer" and intent in VISION_COMMANDS and (
            intent not in CLIENT_ACTIONS or bool(request.get("capture_id")))
        if mode == "printer":
            pump_command = (intent in {"pump on", "pump off", "pump firmware", "pump status", "pump pulse", "pump run status"} |
                            PUMP_APPROVALS or intent.startswith(("pump pulse ", *PUMP_PREFIXES)))
            exact = (internal or intent in {GLASS_MOVE, PUMP_GLASS_MOVE} or intent.startswith("move to point ") or is_printer_command(intent) or pump_command
                     or intent in LOOP_START or intent in CYLINDER_COMMANDS or intent in {PULSE_APPROVAL, PREPARE_PAIR, APPROVE_PAIR})
        else:
            exact = intent in START | APPROVE | REJECT | {"status"}

        if mode == "printer" and not exact and not discuss:
            route = slide_route(text, slide_context(request))
            if route:
                if self.simulation_only:
                    raise ValueError("Server started in simulation-only mode.")
                return {"client_action": route[0], "drop_selector": route[1]}
            action, clarification = natural_route(text, request.get("has_selection") is True)
            if clarification:
                return self.reply(None, ("Lab assistant", clarification))
            if action:
                intent, exact = action, True
        if discuss or (not exact and self.assistant):
            if not self.assistant:
                raise ChatFailure("Conversational chat requires starting the desk with --scientist codex.")
            question = text.split(maxsplit=1)[1] if intent.startswith("ask ") else text
            action, answer = answer_question(self.assistant, question, request,
                                             allow_reads=mode == "printer" and not discuss)
            if action == "answer":
                return self.reply(None, ("Lab assistant", answer))
            intent = action
            if intent in DROP_ACTIONS and mode == "printer" and not self.simulation_only:
                return {"client_action": intent, "drop_selector": answer}

        if not internal and intent in CLIENT_ACTIONS and mode == "printer":
            if self.simulation_only:
                raise ValueError("Server started in simulation-only mode.")
            if intent == "measure point" and request.get("has_selection") is not True:
                return self.reply(None, ("Lab assistant", "Select the same mark in both captured images."))
            return {"client_action": intent}
        request = {**request, "text": intent}
        if not self.lock.acquire(blocking=False):
            raise ValueError("An equipment command is in progress.")
        try:
            if thread in self.deleted_threads:
                raise ValueError("This chat was deleted.")
            pending = self.run
            # At the low waypoint only the pulse approval expires. Keep the return path available.
            if (pending and pending["phase"] in PAIR_PHASES and pending.get("dry_stage") != "at_target"
                    and time.monotonic() >= pending["expires"]):
                if pending["phase"] == "capturing":
                    self.stereo.forget_thread(pending["thread_id"])
                pending["phase"] = "expired"
            if mode == "printer" and intent == "pump run status":
                tracked = self.pwm_runs.get(thread)
                if not tracked or tracked["id"] != request.get("run_id"):
                    raise ValueError("No matching timed pump run in this chat.")
                self.refresh_timed(tracked)
                return self.reply(tracked, ("Pump", tracked["timed_job"].message))
            if pending and "timed_job" in pending:
                self.refresh_timed(pending)
            if self.pump.timed is not None and not (mode == "printer" and intent in PUMP_READS | STATUS_COMMANDS):
                raise ValueError("Stop the timed pump run or wait for its confirmed completion before another equipment command.")
            active_cylinder = pending and pending.get("dry_stage") and pending["phase"] == "awaiting"
            if mode == "printer" and intent in PUMP_READS:
                return self.pump_reply(intent)
            pair_active = pending and pending.get("capture_pair") and pending["phase"] in PAIR_PHASES
            if pair_active:
                if mode == "printer" and intent in STATUS_COMMANDS:
                    return self.respond(intent, request)
                if mode == "printer" and intent == "invalidate camera setup":
                    result = self.stereo.respond(intent, request)
                    if pending["phase"] == "capturing" and pending["setup_id"] == request.get("setup_id"):
                        pending["phase"] = "cancelled"
                    return result
                return self.advance_capture_pair(intent, request, pending)
            if intent == APPROVE_PAIR or request.get("capture_pair_run"):
                raise ValueError("There is no matching capture approval. Choose Capture pair again.")
            mesh_pending = pending and "mesh_retry" in pending and pending["phase"] == "awaiting"
            if mode == "printer" and (intent == CLEAR_AND_PREVIEW or (mesh_pending and intent == "cancel")):
                return self.resolve_mesh_preview(request, pending)
            if mesh_pending and not (mode == "printer" and intent in STATUS_COMMANDS | VISION_COMMANDS):
                raise ValueError("Resolve the bed mesh preview in its chat before another equipment command.")
            if pending and pending.get("glass_pump_channel") and pending["phase"] == "awaiting":
                if mode != "printer" or intent not in STATUS_COMMANDS | VISION_COMMANDS | {"approve move", "cancel"}:
                    raise ValueError("Approve or cancel the pump head approach before another equipment command.")
            if pending and pending.get("pump_channel") and pending["phase"] == "awaiting":
                if mode != "printer" or intent not in PUMP_APPROVALS | {"cancel"}:
                    raise ValueError("Approve or cancel the pending pump pulse before another equipment command.")
                return self.decide_numbered_pulse(intent, request, pending)
            if mode == "printer" and intent in PUMP_APPROVALS:
                raise ValueError("There is no matching pump pulse preview. Preview the pulse again.")
            if active_cylinder or (mode == "printer" and intent in CYLINDER_COMMANDS):
                if mode == "printer" and intent in STATUS_COMMANDS:
                    return self.respond(intent, request)
                return self.cylinder_command(intent, request)
            if request.get("registration") == "replacement-bed":
                raise ValueError("Start a cylinder dry run before capturing the replacement bed.")
            if mode == "printer" and intent.startswith("pump "):
                pending = self.run
                if (pending and pending.get("loop_stage") and pending["phase"] == "awaiting"
                        and time.monotonic() <= pending["expires"] and intent != "pump firmware"):
                    raise ValueError("Use the cylinder loop pulse approval or cancel the loop before operating the pump.")
                if intent.startswith(tuple(prefix + action for prefix in PUMP_PREFIXES for action in ("pulse", "run"))):
                    return self.preview_numbered_pulse(intent, request)
                return self.pump_reply(intent)
            return self.respond(intent, request)
        except ActiveBedMesh:
            # Save only the parameters of an initial preview. Never retry an approval,
            # a partially executed route or a pump command after a mesh change.
            preview_command = (intent in CYLINDER_START | LOOP_START | {"move home", GLASS_MOVE, PUMP_GLASS_MOVE, PREPARE_PAIR}
                               or MOVE_COMMAND.fullmatch(intent) or parse_raman_target(intent)
                               or intent.startswith("move to point "))
            if (mode != "printer" or not preview_command or
                    (self.run and self.run["phase"] == "awaiting")):
                raise
            if os.environ.get("PRINTER_ALLOW_MOTION") != "1":
                raise ValueError("A bed mesh is active. Enable printer control to clear it from a move preview.")
            if not thread:
                raise ValueError("Open a printer chat to review clearing the active bed mesh.")
            retry = {"mode": "printer", "text": intent, "thread_id": thread}
            if "travel_speed_mm_s" in request:
                retry["travel_speed_mm_s"] = request["travel_speed_mm_s"]
            if intent == PREPARE_PAIR and "capture_speed_mm_s" in request:
                retry["capture_speed_mm_s"] = request["capture_speed_mm_s"]
            mesh_run = {"id": uuid4().hex, "mode": "printer", "thread_id": thread, "phase": "awaiting",
                        "expires": time.monotonic() + 120, "mesh_retry": retry}
            if intent.startswith("move to point ") or intent in LOOP_START or intent in {GLASS_MOVE, PUMP_GLASS_MOVE}:
                pair = self.stereo.require_current(request)
                retry.update(capture_id=pair["capture_id"], setup_id=pair["setup_id"])
                mesh_run["reference_version"] = pair["reference_version"]
                if intent == GLASS_MOVE:
                    for key in ("spot_offset_mm", "clearance_confirmed", "working_z_mm", "drop_id", "detection_revision"):
                        if key in request:
                            retry[key] = request[key]
                if intent == PUMP_GLASS_MOVE:
                    for key in ("pump_channel", "pump_tip_offset_xy_mm", "clearance_confirmed", "working_z_mm", "detection_revision"):
                        if key in request:
                            retry[key] = request[key]
            self.run = mesh_run
            if os.environ.get("RAMAN_AUTO_CLEAR_MESH") == "1":
                return self.clear_mesh_and_preview(request, mesh_run)
            return self.reply(mesh_run, ("Printer", "The bed mesh is active. Clear it for this session to preview "
                                         "the path. Saved profiles stay on the printer. Movement has a separate approval."))
        finally:
            self.lock.release()

    def resolve_mesh_preview(self, request, run):
        if (not run or "mesh_retry" not in run or run["phase"] != "awaiting"
                or run["id"] != request.get("run_id") or run["thread_id"] != request.get("thread_id")):
            raise ValueError("There is no matching bed mesh preview. Request a fresh preview in this chat.")
        if request["text"] == "cancel":
            run["phase"] = "cancelled"
            return self.reply(run, ("Printer", "Bed mesh change cancelled."))
        return self.clear_mesh_and_preview(request, run)

    def clear_mesh_and_preview(self, request, run):
        # Consume before any device I/O, even if the acknowledgement is lost.
        run["phase"] = "failed"
        retry = run["mesh_retry"]
        messages = []
        try:
            if self.simulation_only or os.environ.get("PRINTER_ALLOW_MOTION") != "1":
                raise ValueError("Printer control must be enabled to clear the bed mesh.")
            if "capture_id" in retry:
                pair = self.stereo.require_current(request)
                if (pair["capture_id"] != retry["capture_id"] or pair["setup_id"] != retry["setup_id"]
                        or pair["reference_version"] != run["reference_version"]):
                    raise ValueError("The camera capture changed. Request a fresh preview.")
                if retry["text"] == PUMP_GLASS_MOVE:
                    self.require_idle_pump_head()
                    glass_pump.prepare(self.stereo, retry)
            printer_query({"action": "mesh-clear"})
            messages.append(("Printer", "Bed mesh compensation is off for this session."))
            self.run = None
            intent = retry["text"]
            if intent in CYLINDER_START:
                result = self.cylinder_command(intent, retry)
            else:
                result = self.respond(intent, retry)
        except (OSError, ValueError) as error:
            self.run = run
            return self.reply(run, *messages, ("Printer", f"Preview stopped. {error}"))
        if result["run_id"] is None:
            run["phase"] = "completed"
            self.run = run
            result.update(run_id=run["id"], mode="printer", phase="completed")
        result["messages"][:0] = self.reply(None, *messages)["messages"]
        return result

    def advance_capture_pair(self, intent, request, run):
        if (request.get("mode") != "printer" or run["thread_id"] != request.get("thread_id")
                or run["id"] != request.get("run_id")):
            raise ValueError("Finish or cancel the camera capture in its originating chat.")
        phase = run["phase"]
        if intent == "cancel":
            if phase == "capturing":
                self.stereo.forget_thread(run["thread_id"])
            run["phase"] = "cancelled"
            return self.reply(run, ("Camera", "Capture cancelled."))
        if intent == APPROVE_PAIR and phase == "awaiting":
            # Consume the approval before any I/O. A partially executed route cannot be retried.
            run["phase"] = "failed"
            messages = []
            if run["legs"]:
                state = dry_run.checked_stationary(run)
                if time.monotonic() >= run["expires"]:
                    raise ValueError("The camera path preview expired. Choose Capture pair again.")
                arrival = dry_run.follow_route(run, run["legs"], state, messages)
            else:
                _, arrival = dry_run.read_stationary()
                dry_run.require_same_pose(arrival, run["pose"])
            require_capture_target(arrival, dry_run.CAMERA_POSE)
            run.update(phase="capture_ready", arrival=arrival, expires=time.monotonic() + dry_run.FRESH_SECONDS)
            return {**self.reply(run, *messages), "capture_pair_ready": True}
        if request.get("capture_pair_run") is True and request.get("registration") != "replacement-bed":
            if intent == "begin capture" and phase == "capture_ready":
                run["phase"] = "failed"
                result = self.stereo.begin(request, capture_target=dry_run.CAMERA_POSE)
                try:
                    dry_run.require_same_pose(self.stereo.require_current(request)["before"], run["arrival"])
                except ValueError:
                    self.stereo.forget_thread(run["thread_id"])
                    raise
                run.update(phase="capturing", capture_id=result["capture_id"], setup_id=request["setup_id"],
                           expires=time.monotonic() + 15)
                return {**result, "run_id": run["id"], "phase": "capturing"}
            if intent == "finish capture" and phase == "capturing":
                if any(request.get(key) != run[key] for key in ("capture_id", "setup_id")):
                    raise ValueError("The capture or camera setup changed. Choose Capture pair again.")
                run["phase"] = "failed"
                try:
                    result = self.stereo.respond(intent, request)
                except (OSError, ValueError):
                    self.stereo.forget_thread(run["thread_id"])
                    raise
                run["phase"] = "completed"
                return {**result, "run_id": run["id"], "phase": "completed"}
        raise ValueError("Use the current capture approval or cancel in its originating chat.")

    def require_idle_pump_head(self):
        if self.pump.timed is not None or self.pump.port is not None:
            raise ValueError("Stop the pump before positioning its head over the glass.")

    def pump_reply(self, intent):
        if self.simulation_only:
            raise ValueError("Server started in simulation-only mode.")
        message, token = self.pump.respond(intent.split())
        response = self.reply(None, ("Pump", message))
        if token:
            response["pump_token"] = token
            response["manual_channel"] = int(intent.split()[1]) if intent.startswith(PUMP_PREFIXES) else 1
        return response

    def preview_numbered_pulse(self, intent, request):
        if self.simulation_only:
            raise ValueError("Server started in simulation-only mode.")
        if self.run and self.run["phase"] == "awaiting":
            raise ValueError("Resolve the pending approval before preparing a pump pulse.")
        thread = self.thread_id(request)
        if not thread:
            raise ValueError("Open a printer chat to preview the pump pulse.")
        words = intent.split()
        channel = int(words[1])
        support_query = None
        power = None
        if words[2] == "run":
            if len(words) == 4 or words[4:] in (["until", "off"], ["infinite"]):
                channel, power = pump_driver.pwm_power(channel, words[3])
                duration = None
            elif len(words) == 5:
                channel, power, duration_ms = pump_driver.pwm_parameters(channel, words[3], words[4])
                duration = duration_ms / 1000
            else:
                raise ValueError("Use pump N run SIGNED_PERCENT [SECONDS]. Leave out seconds to run until off.")
            direction = "forward" if power > 0 else "reverse"
            if duration is None:
                prompt = (f"Start pump {channel} {direction} at {abs(power)}% until you type off? "
                          "Check the outlet and keep this tab connected. Enter")
            else:
                prompt = f"Pump {channel} · {direction} · {abs(power)}% · {duration} s. Check the outlet, then submit"
            support_query = ["pump", str(channel), "pwm", "firmware"]
        else:
            match = NUMBERED_PULSE.fullmatch(intent)
            if not match:
                raise ValueError("Use pump 2 pulse SECONDS, for example pump 2 pulse 0.5.")
            duration = dry_run.checked_duration(float(match[2]))
            prompt = f"Pump {channel} · {duration:g} s. Check the outlet, then submit"
            if channel > 1:
                support_query = ["pump", str(channel), "status"]
        run = {"id": uuid4().hex, "mode": "printer", "phase": "awaiting", "thread_id": thread,
               "pump_channel": channel, "pulse_seconds": duration, "expires": time.monotonic() + 120}
        if power is not None:
            run["power_percent"] = power
        # Publish the pending preview before a potentially slow USB query so a
        # concurrent stop can withdraw it even while the Nano is connecting.
        self.run = run
        try:
            if support_query:
                self.pump.respond(support_query)
        except (ValueError, OSError):
            run["phase"] = "failed"
            raise
        if run["phase"] != "awaiting":
            return self.reply(run, ("Pump", f"Pump {channel} preview cancelled."))
        message = f"{prompt} approve pump {channel} {words[2]} or cancel."
        return self.reply(run, ("Pump", message))

    def decide_numbered_pulse(self, intent, request, run):
        if run["id"] != request.get("run_id") or run["thread_id"] != self.thread_id(request):
            raise ValueError("This pump preview belongs to a different request. Use the current preview in its chat.")
        channel = run["pump_channel"]
        if intent == "cancel":
            run["phase"] = "cancelled"
            return self.reply(run, ("Pump", f"Pump {channel} pulse cancelled."))
        action = "run" if "power_percent" in run else "pulse"
        if intent != f"approve pump {channel} {action}":
            raise ValueError(f"This preview is for pump {channel}. Use approve pump {channel} {action}.")

        def check_approval():
            if run["phase"] != "awaiting" or time.monotonic() >= run["expires"]:
                raise ValueError("Pump pulse approval expired or was cancelled.")
            run["phase"] = "pulsing"

        try:
            if action == "run":
                duration = run["pulse_seconds"]
                if duration is None:
                    job = self.pump.start_continuous(channel, run["power_percent"], before_pulse=check_approval)
                else:
                    job = self.pump.start_timed(channel, run["power_percent"], duration, before_pulse=check_approval)
                run["timed_job"] = job
                self.pwm_runs[run["thread_id"]] = run
                self.refresh_timed(run)
                result = self.reply(run, ("Pump", job.message))
                if duration is None and job.phase == "pulsing":
                    result["pump_token"] = job.continuous_token
                return result
            message, _ = self.pump.respond(["pump", str(channel), "pulse", str(run["pulse_seconds"])],
                                           before_pulse=check_approval)
        except (ValueError, OSError):
            run["phase"] = "failed"
            raise
        run["phase"] = "completed"
        return self.reply(run, ("Pump", message))

    @staticmethod
    def refresh_timed(run):
        run["phase"] = run["timed_job"].phase

    def cylinder_command(self, intent, request):
        """Reserve the equipment from the initial OFF acknowledgement through the return home."""
        if self.simulation_only or request.get("mode") != "printer":
            raise ValueError("Use Printer control for this cylinder run. Resolve any pending run first.")
        run = self.run
        owner = self.thread_id(request)
        if not owner:
            raise ValueError("Open a printer chat for the cylinder run.")
        if intent == "cylinder run status":
            if run and (run.get("pump_enabled") or run.get("raman_positioning")) and run.get("thread_id") == owner:
                return self.reply(run)
            return self.reply(None)
        if intent in CYLINDER_START:
            if run and run["phase"] == "awaiting":
                raise ValueError("Finish the pending operation before starting another cylinder run.")
            if os.environ.get("PRINTER_ALLOW_MOTION") != "1":
                raise ValueError("Enable printer motion on the local server before starting a cylinder run.")
            with_pump = intent == "start cylinder pump run"
            raman = intent == "start raman positioning"
            travel_speed = requested_travel_speed(request)
            if raman:
                dry_run.tool_offset("raman_probe")
            off, _ = self.pump.respond(["pump", "off"])
            run, messages = dry_run.prepare_capture(request)
            if run is None:
                run = capture_stage(owner, with_pump, raman, travel_speed=travel_speed)
            else:
                run.update(pump_enabled=with_pump, raman_positioning=raman)
            self.run = run
            return self.reply(run, ("Pump", off), *messages)
        if (not run or not run.get("dry_stage") or run["phase"] != "awaiting" or
                run["thread_id"] != owner):
            raise ValueError("No matching active dry run in this chat. Start a fresh dry run.")
        stage = run["dry_stage"]
        if intent == "invalidate camera setup":
            result = self.stereo.respond(intent, request)
            if run.get("setup_id") == request.get("setup_id"):
                if stage == "at_target":
                    run["pulse_unavailable"] = True
                else:
                    run["phase"] = "cancelled"
            return result
        if intent not in CYLINDER_COMMANDS | {"begin capture", "finish capture", "cancel"}:
            raise ValueError("A cylinder run is pending. Finish it before another equipment command.")
        if run["id"] != request.get("run_id"):
            raise ValueError("This dry run request is stale. Use the current preview in this chat.")
        if intent in {"cancel dry run", "cancel"}:
            if stage == "at_target":
                raise ValueError("The head is at the target. Choose Return without pulse to lift and go home.")
            run["phase"] = "cancelled"
            return self.reply(run, ("Printer", "Cylinder run cancelled."))
        if stage == "prepare" and intent == "approve dry preparation":
            self.run, messages = dry_run.approve_route(self.stereo, self.pump, request, run)
            if self.run["phase"] == "completed":
                self.run = capture_stage(owner, run.get("pump_enabled", False), run.get("raman_positioning", False),
                                         travel_speed=run.get("travel_speed_mm_s"))
            return self.reply(self.run, *messages)
        if stage == "capture":
            if intent == "begin capture" and request.get("registration") == "replacement-bed":
                return self.stereo.begin(request)
            if intent == "finish capture":
                return self.stereo.respond(intent, request)
            if intent == "detect dry cylinder":
                measurement = self.stereo.detect_dry_cap(request)
                x, y = measurement["x"], measurement["y"]
                height = measurement["cap_height_above_paper_mm"]
                mark = measurement.get("apex_mark")
                reachability = dry_run.capture_reachability(
                    self.stereo, request, with_pump=run.get("pump_enabled", False),
                    raman=run.get("raman_positioning", False),
                )
                run.update(dry_stage="target", cap_xy=[x, y], capture_id=request["capture_id"],
                           setup_id=request["setup_id"], cap_height_above_paper_mm=height, apex_mark=mark,
                           **reachability)
                if mark:
                    height_summary = f"The black mark is {mark['height_above_paper_mm']:.1f} mm above the paper."
                else:
                    height_summary = f"The dome outline gives an estimated height of {height:.1f} mm above the paper."
                result = self.reply(run, ("Vision", f"Cap center at X {x:.2f}, Y {y:.2f} mm. " + height_summary))
                if "marks" in measurement:
                    result["marks"] = measurement["marks"]
                if "image_caps" in measurement:
                    result["image_caps"] = measurement["image_caps"]
                return result
        if stage in {"target", "review"} and intent == "preview dry run":
            if any(run[key] != request.get(key) for key in ("capture_id", "setup_id")):
                raise ValueError("The capture changed. Start a fresh dry run.")
            if stage == "review" and "cylinder_pump_channel" not in request and "cylinder_pump_channel" in run:
                request = {**request, "cylinder_pump_channel": run["cylinder_pump_channel"]}
            if stage == "review" and "cylinder_power_percent" not in request and "cylinder_power_percent" in run:
                request = {**request, "cylinder_power_percent": run["cylinder_power_percent"]}
            if "travel_speed_mm_s" not in request and "travel_speed_mm_s" in run:
                request = {**request, "travel_speed_mm_s": run["travel_speed_mm_s"]}
            review, messages = dry_run.prepare_route(self.stereo, request, with_pump=run.get("pump_enabled", False),
                                                     raman=run.get("raman_positioning", False))
            if review.get("pump_enabled"):
                dry_run.check_pump_support(self.pump, review)
            review["cap_height_above_paper_mm"] = run["cap_height_above_paper_mm"]
            review["apex_mark"] = run.get("apex_mark")
            self.run = review
            return self.reply(review, *messages)
        if stage == "review" and intent == "approve dry run":
            self.run, messages = dry_run.approve_route(self.stereo, self.pump, request, run)
            return self.reply(self.run, *messages)
        if stage == "at_target" and intent in {"approve cylinder pulse", "return without pulse"}:
            self.run, messages = dry_run.finish_pump_run(self.stereo, self.pump, request, run,
                                                        dispense=intent == "approve cylinder pulse")
            return self.reply(self.run, *messages)
        raise ValueError("Use the controls for the current cylinder run stage.")

    @staticmethod
    def thread_id(request):
        thread = request.get("thread_id")
        if thread is not None and (not isinstance(thread, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", thread)):
            raise ValueError("Invalid chat identifier.")
        return thread

    def delete_thread(self, request):
        thread = self.thread_id(request)
        if thread is None:
            raise ValueError("Choose the chat to delete.")
        with self.lock:
            if (self.run and self.run.get("thread_id") == thread and self.run.get("dry_stage") == "at_target"
                    and self.run["phase"] == "awaiting"):
                raise ValueError("Choose Return without pulse before deleting the chat that is holding at the target.")
            tracked = self.pwm_runs.get(thread)
            if tracked and self.pump.timed is tracked["timed_job"]:
                raise ValueError("Stop the active timed pump run before deleting this chat.")
            self.pwm_runs.pop(thread, None)
            self.deleted_threads.add(thread)
            if self.run and self.run["phase"] in PAIR_PHASES:
                owner = self.run.get("thread_id")
                legacy_owner = owner is None and request.get("run_id") == self.run["id"]
                if owner == thread or legacy_owner:
                    self.run["phase"] = "cancelled"
            self.stereo.forget_thread(thread)
        return {"deleted": True}

    def respond(self, intent, request):
        run = self.run
        thread = self.thread_id(request)
        if run and run.get("thread_id") != thread:
            if run["phase"] == "awaiting" and (intent in START | LOOP_START or intent.startswith(("move ", "preview "))):
                raise ValueError("Another chat has a pending approval. Resolve it in that chat first.")
            run = None
        if request.get("mode") == "printer":
            if self.simulation_only:
                raise ValueError("Server started in simulation-only mode.")
            if intent == PREPARE_PAIR:
                if self.run and self.run["phase"] in PAIR_PHASES:
                    raise ValueError("Finish or cancel the pending operation before starting a capture.")
                if self.pump.port is not None:
                    raise ValueError("Stop the active pump before preparing a camera capture.")
                speed = dry_run.capture_pair_speed(request)
                run = dry_run.camera_position_preview(request, capture_speed=speed)
                run.update(capture_pair=True, capture_speed_mm_s=speed, travel_speed_mm_s=speed)
                self.run = run
                if run["legs"]:
                    prompt = f"Move to the calibrated camera position and capture both frames? Review the path: {run['motion']}."
                else:
                    prompt = f"The printer is at the calibrated camera position ({run['motion']}). Capture both frames?"
                return self.reply(run, ("Camera", prompt))
            if intent in VISION_COMMANDS:
                result = self.stereo.respond(intent, request)
                if intent in {"analyze glass frames", "analyze drops frames", "map pump reach"}:
                    current = self.stereo.require_current(request) if "detection_revision" in result else None
                    glass_pump.attach_calibrations(current, result)
                    glass_pump.attach_reach_map(result)
                return result
            if intent in LOOP_START:
                if run and run["phase"] == "awaiting":
                    raise ValueError("Resolve the pending approval before starting a cylinder loop.")
                self.run, messages = prepare_approach(self.stereo, request, run)
                return self.reply(self.run, *messages)
            if run and run.get("loop_stage") and intent in {"approve move", PULSE_APPROVAL, "cancel"}:
                self.run, messages = advance_loop(self.stereo, self.pump, request, run)
                return self.reply(self.run, *messages)
            if intent == PULSE_APPROVAL:
                raise ValueError("There is no matching cylinder loop pulse to approve.")
            point_move = intent.startswith("move to point ")
            pump_head = None
            if intent == PUMP_GLASS_MOVE:
                self.require_idle_pump_head()
                command, pump_head = glass_pump.prepare(self.stereo, request)
                request = {**request, "text": command}
            elif intent == GLASS_MOVE:
                request = {**request, "text": self.stereo.glass_move_command(request)}
            elif point_move:
                request = {**request, "text": self.stereo.move_command(request)}
            if (intent == "approve move" and run and run.get("capture_id") and
                    run["id"] == request.get("run_id") and run["phase"] == "awaiting"):
                try:
                    if any(request.get(key) != run[key] for key in ("capture_id", "setup_id")):
                        raise ValueError("Camera setup changed.")
                    pair = self.stereo.require_current(request)
                    if run.get("glass_move"):
                        self.stereo.current_glass_target(request, capture_target=dry_run.CAMERA_POSE if "glass_pump_channel" in run else None)
                        if "glass_pump_channel" in run:
                            self.require_idle_pump_head()
                            glass_pump.verify_approval(pair, run, request)
                        if "drop_id" in run and pair.get("drop_offset") != measured_raman_offset_xy():
                            raise ValueError("The Raman calibration changed. Detect the drops again.")
                    elif self.stereo.verified_setup != pair["setup"]:
                        raise ValueError("Physical reference changed.")
                    if pair.get("reference_version") != run.get("reference_version"):
                        raise ValueError("Physical reference changed.")
                except ValueError as error:
                    run["phase"] = "cancelled"
                    message = str(error) if run.get("glass_move") else "Capture or camera setup changed. Measure again and preview a new move."
                    return self.reply(run, ("Printer", message))
                if "drop_id" in run and request.get("clearance_confirmed") is not True:
                    raise ValueError("Confirm the registered slide and clearance for this drop before approving the move.")
            visible_run, message = printer_response(request, run)
            if pump_head is not None:
                dx, dy = pump_head["pump_tip_offset_xy_mm"]
                message = (f"Pump {pump_head['glass_pump_channel']} above the detected slide center. "
                           f"Tip offset X {dx:g}, Y {dy:g} mm. {message}")
            if intent == GLASS_MOVE and "drop_id" in request:
                message = f"Raman approach for drop {request['drop_id']}. " + message
            if visible_run is not None:
                visible_run["thread_id"] = thread
                if (point_move or intent in {GLASS_MOVE, PUMP_GLASS_MOVE}) and visible_run is not run:
                    if intent in {GLASS_MOVE, PUMP_GLASS_MOVE}:
                        visible_run["glass_move"] = True
                        if pump_head is not None:
                            visible_run.update(pump_head)
                        if "drop_id" in request:
                            visible_run["drop_id"] = request["drop_id"]
                    visible_run.update(capture_id=request["capture_id"], setup_id=request["setup_id"],
                                       reference_version=self.stereo.require_current(request).get("reference_version"))
                self.run = visible_run
            result = self.reply(visible_run, ("Printer", message))
            if intent in STATUS_COMMANDS:
                result["observed_at"] = datetime.now(timezone.utc).isoformat()
            return result
        if intent in START:
            if run and run["phase"] == "awaiting":
                raise ValueError("Resolve the current position check before starting another run.")
            result = self.start(request)
            self.run["thread_id"] = thread
            return result
        if intent in APPROVE | REJECT:
            if run and (run["mode"] == "printer" or request.get("mode", run["mode"]) != run["mode"]):
                raise ValueError("The run belongs to a different mode.")
            if run and run["phase"] == "expired" and request.get("run_id") == run["id"]:
                return self.reply(run, ("Coordinator", "The position check expired. Start a new run."))
            if not run or run["phase"] != "awaiting" or request.get("run_id") != run["id"]:
                raise ValueError("There is no matching position check to approve. Start a new run.")
            if run.get("needs_explicit_pulse") and intent in {"yes", "approve"}:
                return self.reply(run, ("Coordinator", "Is this approval for the pump? Use Approve pulse or submit `approve pulse` after checking the head position."))
            run["phase"] = "cancelled"
            if intent in REJECT:
                if run["mode"] == "simulation":
                    return self.simulation_reply(
                        run, ("Operator", "Rejected the head position."),
                        ("Manager", "Run cancelled. The pump stayed off."),
                    )
                return self.reply(run, ("Coordinator", "Run cancelled. The pump was not activated."))
            return self.dispense(run)
        if run and request.get("mode", run["mode"]) != run["mode"]:
            run = None
        if intent == "status":
            return self.reply(run, ("Coordinator", f"Run status: {run['phase']}." if run else "Ready for a demo."))
        if self.coordinator and self.coordinator.configured:
            context = {"phase": run["phase"] if run else "idle",
                       "mode": run["mode"] if run else request.get("mode"),
                       "observation": run.get("observation") if run else None}
            try:
                action, answer = self.coordinator.chat(request["text"], context)
            except CoordinatorError as error:
                return self.reply(run, ("Coordinator", str(error)))
            if action == "suggest_start":
                answer += " Click Start demo to begin."
            if run and run["phase"] == "awaiting":
                answer += " Use the position buttons or answer yes or no to decide."
            return self.reply(run, ("Groq coordinator", answer))
        return self.reply(run, ("Coordinator", "Say “start demo” or “status”. Once the head arrives, say “yes” or “no” to confirm its position."))

    def start(self, request):
        mode = request.get("mode")
        if mode not in {"simulation", "live"}:
            raise ValueError("Choose simulation or live mode.")
        travel_speed = requested_travel_speed(request, 5.)
        if mode == "simulation":
            experimenter = SimulationExperimenter(request.get("layout", "short-left"))
            return self.start_simulation(experimenter, travel_speed)
        if self.simulation_only:
            raise ValueError("Server started in simulation-only mode.")

        run = {"id": uuid4().hex, "phase": "positioning", "mode": mode, "travel_speed_mm_s": travel_speed}
        self.run = run
        messages = []
        try:
            if request.get("verified_setup") is not True:
                raise ValueError("Check the live setup before starting.")
            profile = load_profile()
            experimenter = LiveExperimenter(profile)
            field, target = experimenter.observe(request.get("frames"), self.runs_dir / run["id"])
            messages.append(("Vision", f"Fitted cylinder top at {coordinates(field)} in the camera field."))
            observation = {
                "mode": mode, "cylinder_top_in_field_mm": field,
                "registered_target_in_printer_mm": target, "clearance_z_mm": profile["clearance_z_mm"],
            }
            run["observation"] = observation
            if self.coordinator and self.coordinator.configured:
                action, summary = self.coordinator.handoff(observation)
                messages.append(("Groq coordinator", summary))
                if action == "hold":
                    raise ValueError("The Groq coordinator held the vision-to-motion handoff.")
            target = experimenter.move(target, travel_speed)
        except (OSError, PrinterError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            run["phase"] = "failed"
            return self.reply(run, *messages, ("Coordinator", f"Run stopped before pumping. {error}"))
        run.update(phase="awaiting", experimenter=experimenter, target=target,
                   expires=time.monotonic() + 120)
        return self.reply(run, *messages, ("Motion", f"Head reported at {coordinates(target)}."),
                          ("Coordinator", "Is the head in the right position over the object? Check both views, then answer yes or no."))

    def start_simulation(self, experimenter, travel_speed=5.):
        run = {"id": uuid4().hex, "phase": "positioning", "mode": "simulation",
               "experimenter": experimenter, "travel_speed_mm_s": travel_speed}
        self.run = run
        messages = [
            ("Operator", GOAL),
            ("Manager", "Measure both vessels before selecting a target."),
        ]
        try:
            vessels = experimenter.observe()
            run["vessels"] = [
                {"id": vessel.vessel_id, "height_mm": vessel.height_mm,
                 "x_mm": vessel.x_mm, "y_mm": vessel.y_mm}
                for vessel in vessels
            ]
            readings = "; ".join(
                f"{vessel.vessel_id}: {vessel.height_mm:g} mm high at "
                f"X {vessel.x_mm:g}, Y {vessel.y_mm:g} mm" for vessel in vessels
            )
            messages.append(("Experimenter", f"Simulated camera measured {readings}."))
            vessel_id, reason = self.scientist.choose_vessel(vessels)
            scientist = f"Scientist ({self.scientist.engine})"
            decision = f"Selected vessel {vessel_id}." if vessel_id else "Requested a stop."
            messages.append((scientist, f"{decision} {reason}"))
            if not vessel_id:
                raise ValueError("The scientist did not select a target.")
            vessel = next((reading for reading in vessels if reading.vessel_id == vessel_id), None)
            if vessel is None or any(
                vessel.height_mm >= other.height_mm for other in vessels if other is not vessel
            ):
                raise ValueError("The target must be the uniquely shorter vessel in this measurement.")
            messages.append(("Manager", f"Position the simulated head above vessel {vessel_id}."))
            target = experimenter.move(vessel, travel_speed)
            run["selected_vessel"] = vessel_id
            messages.append(("Experimenter", f"Mock printer confirmed {coordinates(target)}."))
        except (OSError, PrinterError, ValueError) as error:
            run["phase"] = "failed"
            return self.simulation_reply(run, *messages, ("Manager", f"Run stopped. {error}"))
        run.update(phase="awaiting", target=target, expires=time.monotonic() + 120)
        messages.append(("Manager", f"Approve the head position above vessel {vessel_id} to run the simulated pump."))
        return self.simulation_reply(run, *messages)

    def dispense(self, run):
        run["phase"] = "failed"
        simulation = run["mode"] == "simulation"
        try:
            result = run["experimenter"].pulse(run["target"])
        except (OSError, PrinterError, ValueError, subprocess.TimeoutExpired) as error:
            if simulation:
                return self.simulation_reply(
                    run, ("Operator", "Approved the head position."),
                    ("Manager", f"Simulated pulse failed. {error}"),
                )
            return self.reply(run, ("Pump", f"Pulse could not be confirmed. Inspect the setup before trying again. {error}"))
        run["phase"] = "completed"
        if simulation:
            return self.simulation_reply(
                run, ("Operator", "Approved the head position."),
                ("Manager", "Run one simulated pump pulse."),
                ("Experimenter", result), ("Manager", "Simulation complete."),
            )
        return self.reply(run, ("Pump", result), ("Coordinator", "Run complete."))

    def simulation_reply(self, run, *messages):
        folder = self.runs_dir / run["id"]
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "events.jsonl").open("a", encoding="utf-8") as log:
                for role, message in messages:
                    event = {"time": datetime.now(timezone.utc).isoformat(), "role": role, "message": message}
                    log.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            messages += (("Manager", "Could not save the simulation log."),)
        return self.reply(run, *messages)

    @staticmethod
    def reply(run, *messages):
        result = {"run_id": run["id"] if run else None, "phase": run["phase"] if run else "idle",
                  "messages": [{"role": role, "text": text} for role, text in messages]}
        if run:
            result["mode"] = run["mode"]
            if "travel_speed_mm_s" in run:
                result["travel_speed_mm_s"] = run["travel_speed_mm_s"]
            if run.get("capture_pair") and run["phase"] == "awaiting":
                result["capture_pair_pending"] = True
                result["capture_speed_mm_s"] = run["capture_speed_mm_s"]
            if "mesh_retry" in run and run["phase"] == "awaiting":
                result["mesh_clear_required"] = True
        if run and run.get("vessels"):
            result["simulation"] = {
                "vessels": run["vessels"],
                "selected_vessel": run.get("selected_vessel"),
                "target_mm": run.get("target"),
            }
        if run and run.get("loop_stage"):
            result["loop_stage"] = run["loop_stage"]
        if run and run.get("pump_channel"):
            result.update(pump_channel=run["pump_channel"], pulse_seconds=run["pulse_seconds"])
            if "power_percent" in run:
                result["power_percent"] = run["power_percent"]
        if run and run.get("dry_stage"):
            result["dry_stage"] = run["dry_stage"]
            for key in ("cap_xy", "cap_height_above_paper_mm", "apex_mark", "target_z", "pump_enabled",
                        "cylinder_pump_channel", "cylinder_power_percent", "pulse_seconds", "capture_id", "setup_id",
                        "raman_positioning", "printer_target", "xy_reach", "pump_offset_channels"):
                if key in run:
                    result[key] = run[key]
            if run["dry_stage"] == "at_target" and run["phase"] == "awaiting":
                result["pulse_unavailable"] = bool(run.get("pulse_unavailable") or time.monotonic() >= run["expires"])
            if run["dry_stage"] in {"target", "review"}:
                result.update(z_min_exclusive=dry_run.CONTACT_Z, z_max_exclusive=dry_run.TRAVEL_Z)
        if run and "drop_id" in run:
            result["drop_id"] = run["drop_id"]
        if run and "glass_pump_channel" in run:
            result["glass_pump_channel"] = run["glass_pump_channel"]
            result["pump_tip_offset_xy_mm"] = list(run["pump_tip_offset_xy_mm"])
            result["capture_id"] = run["capture_id"]
            result["detection_revision"] = run["reference_version"]
        if run and "motion" in run:
            result["motion"] = run["motion"]
        return result
