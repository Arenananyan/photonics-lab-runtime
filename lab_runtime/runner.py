"""A single local worker owns scheduling. Operator mutations use short database transactions."""

from __future__ import annotations

import csv
import math
import os
import threading
import time
from pathlib import Path
from uuid import uuid4

from .cycle import CycleSpeeds, SpectrumSettings, droplet_recipe, normalized_droplet_settings, normalized_steps
from . import motion_review, printer_only, raman_focus, raman_sop
from . import lcu_sequence as lcu
from .hardware.pump import pulse_duration_ms
from .hardware.laser import Laser
from .manual_motion import parse_manual_motion, parse_pump_target, parse_raman_target
from .locking import open_lock
from .live_camera import LivePair, needs_cameras
from .manual_pump import pump_command
from .science import compact, science_graph
from .store import Store
from .tracking import assess_observation

TERMINAL = {"completed", "stopped"}
PHYSICAL = {"acquire_spectrum", "cycle_move", "approach", "dispense", "return", "retarget", "inspection_return", "manual_move"}
CYCLE_PROTOCOLS = {"four_pump_cycle", "custom_cycle", "raman_focus"}
SCENARIOS = {"drying", "fast", "stable", "glare", "offset"}
CAPS = [
    "paired camera capture",
    "bed registration",
    "slide and drop detection",
    "stage motion",
    "one timed dose",
]


def reserves_equipment(run):
    return run["status"] not in TERMINAL or bool(run.get("ticket") or run.get("uncertain"))


def can_delete_chat(run):
    return not reserves_equipment(run)


def commissioned_channel(mode):
    configured = os.getenv("LAB_PUMP_CHANNEL", "1" if mode == "simulation" else "")
    if configured not in {"1", "2", "3", "4"}:
        raise ValueError("Set LAB_PUMP_CHANNEL to the commissioned footprint pump (1–4).")
    return int(configured)


def preset(mode):
    names = ("LAB_PUMP_CHANNEL", "LAB_PUMP_PERCENT", "LAB_PUMP_SECONDS")
    if mode == "hardware" and not all(os.environ.get(k) for k in names):
        raise ValueError(
            "Configure the commissioned dose using LAB_PUMP_CHANNEL, LAB_PUMP_PERCENT and LAB_PUMP_SECONDS."
        )
    channel, power, seconds = (
        os.getenv(k, v) for k, v in zip(names, ("1", "50", "0.5"))
    )
    channel, power, seconds = int(channel), int(power), float(seconds)
    if channel not in (1, 2, 3, 4) or not 0 < power <= 100 or not 0 < seconds <= 2:
        raise ValueError(
            "The single-dose preset requires a valid channel, 1–100% power and at most two seconds."
        )
    return {"pump_channel": channel, "power_pct": power, "seconds": seconds}


def report(run, reason):
    if run.get("mode") == "simulation" and run.get("lcu_sequence"):
        state = "pending" if run.get("ticket") else "simulated_off"
        return {**lcu.sequence_report(run["lcu_sequence"]["powers_pct"], run["observations"],
                                      "operator_stop" if reason == "Stopped by operator." else "reconciled", state),
                "reason": reason}
    if run.get("protocol") == "manual_move":
        return {"summary": reason, "mode": run["mode"], "dispenses": 0}
    if run.get("protocol") in CYCLE_PROTOCOLS or run.get("protocol") in ("manual_pump", "detect_drops", "detect_glass", "workbench", "capture_camera_pair"):
        return {"summary": reason, "mode": run["mode"]}
    samples = [x for x in run["observations"] if x["kind"] == "observation"]
    usable = [
        (x["captured_at"], x["footprint_mm2"])
        for x in samples
        if x.get("footprint_mm2") is not None
    ]
    first, last = (usable[0][1], usable[-1][1]) if usable else (None, None)
    delta = round(last - first, 4) if len(usable) >= 2 else None
    statement = (
        f"Visible footprint changed from {first:.2f} to {last:.2f} mm²."
        if delta is not None
        else "There are too few usable observations to measure a change in footprint."
    )
    return {
        "summary": statement,
        "observations": len(samples),
        "usable_pairs": len(usable),
        "first_area_mm2": first,
        "last_area_mm2": last,
        "change_mm2": delta,
        "series": [{"captured_at": t, "area_mm2": a} for t, a in usable],
        "deposition_interval": run.get("deposition_interval"),
        "reason": reason,
        "mode": run["mode"],
        "limitations": "The footprint describes the visible boundary. These images alone cannot establish complete drying.",
    }


class Runner:
    def __init__(self, root, mode, devices, provider, clock=time.time):
        self.root, self.mode, self.devices = Path(root).resolve(), mode, devices
        self.root.mkdir(parents=True, exist_ok=True)
        self.file_locks = []
        lockfiles = [self.root / "worker.lock"]
        for name in lockfiles:
            try:
                handle = open_lock(name)
            except BlockingIOError:
                for prior in self.file_locks:
                    prior.close()
                raise ValueError(
                    "Another worker already owns this lab or data directory."
                ) from None
            self.file_locks.append(handle)
        self.store = Store(self.root / "journal.sqlite3")
        self.motion_session = uuid4().hex
        owner = getattr(devices, "owner", None)
        if isinstance(getattr(owner, "laser", None), Laser):
            owner.laser_ticket_valid = self._laser_ticket_valid
            owner.motion_ticket_valid = self._motion_ticket_valid
        self.provider, self.graph, self.clock = provider, science_graph(provider), clock
        self.step_lock = threading.Lock()
        self.wake, self.shutdown = threading.Event(), threading.Event()
        from .workbench import Workbench
        self.workbench = Workbench(self)
        self.live = LivePair(mode, self.root)
        self.thread = None
        with self.store.tx():
            for run in self.store.runs():
                if run["status"] not in TERMINAL and (
                    run["mode"] != mode or run["provider"] != provider.name
                ):
                    self.close_handles_on_init_failure()
                    raise ValueError(
                        "Reopen this active experiment with its original mode and scientist provider."
                    )
                if (
                    not run.get("ticket")
                    and run["stage"] == "approach"
                    and run["status"] not in TERMINAL
                ):
                    run["stage"] = "reference"
                    self.save(
                        run,
                        "recovery",
                        {"reason": "Refresh empty-slide registration before movement."},
                    )
                if run.get("protocol") == "workbench" and run["status"] == "desk_open":
                    run.update(status="blocked", uncertain="workbench", question="The instrument desk was interrupted. Inspect the equipment and record its state before releasing it.")
                    self.save(run, "desk_interrupted", {})
                # Older releases sent standalone pulses to the footprint Scientist.
                if (run.get("protocol") == "footprint" and run["stage"] == "plan"
                        and run["status"] == "question" and run["revision"] == 0
                        and not any(run.get(key) for key in (
                            "ticket", "uncertain", "plan", "answers", "observations", "approved_revision"
                        ))):
                    pulse = pump_command(run["goal"])
                    if pulse:
                        run.update(
                            protocol="manual_pump", status="planning", question=None, next_due=self.clock(),
                            pump_request={"pump_channel": pulse["channel"], "power_pct": pulse["power_pct"],
                                          "seconds": pulse["seconds"]},
                        )
                        self.save(run, "recovery", {"reason": "Prepare the requested manual pump preview.", **pulse})
                if run.get("ticket"):
                    stage = run["ticket"]["stage"]
                    run["ticket"] = None
                    if stage == "prepare_motion":
                        run.update(stage="plan", plan=None)
                    if (run.get("exposure_stops") or run.get("exposure_log2_s")) and stage == "plan":
                        # A relative exposure change may already have reached the cameras.
                        run.update(status="stopped", next_due=None,
                                   question="Exposure adjustment interrupted. Read camera_exposure_status before a new adjustment.")
                    elif stage in PHYSICAL:
                        run.update(
                            status="blocked",
                            uncertain=stage,
                            question="An interrupted physical action has an unknown outcome. Inspect the setup and reconcile before releasing the run.",
                        )
                    self.save(
                        run,
                        "recovery",
                        {"interrupted": stage, "uncertain": run.get("uncertain")},
                    )

    def close_handles_on_init_failure(self):
        for f in self.file_locks:
            f.close()

    def save(self, run, kind, detail):
        if (
            run.get("report")
            and "series" in run["report"]
            and not run["report"].get("artifact")
        ):
            relative = Path("runs", run["id"], "footprint.csv")
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            with tmp.open("w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(
                    [
                        "mode",
                        "captured_at_utc_unix",
                        "elapsed_min_s",
                        "elapsed_max_s",
                        "area_mm2",
                        "quality",
                        "center_x_mm",
                        "center_y_mm",
                        "camera_1",
                        "camera_2",
                    ]
                )
                for obs in run["observations"]:
                    if obs["kind"] == "observation":
                        drops = obs.get("drops", [])
                        center = (
                            drops[0].get("center_xy") if len(drops) == 1 else None
                        ) or [None, None]
                        writer.writerow(
                            [
                                run["mode"],
                                obs["captured_at"],
                                *obs.get("elapsed_interval_s", [None, None]),
                                obs.get("footprint_mm2"),
                                obs["quality"],
                                *center,
                                *obs["images"],
                            ]
                        )
            tmp.replace(target)
            run["report"]["artifact"] = relative.as_posix()
        self.store.write(run)
        self.store.event(run["id"], self.clock(), kind, detail)

    def start(self):
        self.thread = threading.Thread(
            target=self.loop, name="lab-experiment-worker", daemon=True
        )
        self.thread.start()

    def loop(self):
        while not self.shutdown.is_set():
            self.wake.clear()
            if not self.tick():
                self.wake.wait(0.5)

    def close(self):
        self.shutdown.set()
        self.wake.set()
        with self.store.changed:
            self.store.changed.notify_all()
        if self.thread:
            with self.store.tx():
                pumping = any((r.get("ticket") or {}).get("stage") == "dispense" for r in self.store.runs())
            if pumping:
                self.all_off()
            self.thread.join()
        self.live.stop()
        self.workbench.shutdown()
        self.devices.close()
        self.store.close()
        for f in self.file_locks:
            f.close()

    def require_idle_lab(self, *, camera=True):
        """Called while holding the store lock, before reserving or accessing idle equipment."""
        if camera and self.live.status()["streaming"]:
            raise ValueError("Stop the live camera pair in the viewer or use stop_live_cameras before capture.")
        for existing in self.store.runs():
            if existing["status"] == "desk_open":
                raise ValueError(
                    "Instrument controls are using the lab. Return to instrument controls "
                    "or end the instrument session to start a new experiment."
                )
            if reserves_equipment(existing):
                raise ValueError("The lab is reserved. Finish or stop the active experiment before starting another.")

    def _motion_ticket_valid(self, plan, leg, generation):
        """Recheck the exact in-flight leg after the private device server validates its signature."""
        try:
            run = self.store.get(plan["device_run_id"])
            ticket = run.get("ticket") or {}
            stage = run["stage"]
            if (self.shutdown.is_set() or run["mode"] != self.mode or run["status"] != "running"
                    or run.get("uncertain") or ticket.get("stage") != stage
                    or generation is None or ticket.get("generation") != generation
                    or (run.get("plan") or {}).get("device_proof") != plan["device_proof"]
                    or not motion_review.has_confirmation(run, self.motion_session)):
                return False
            if stage == "cycle_move":
                return leg == plan["routes"][run["cycle_index"]]["leg"]
            return (stage in ("manual_move", "approach", "return", "retarget", "inspection_return")
                    and leg == ("return" if stage == "inspection_return" else stage))
        except (KeyError, IndexError, TypeError, ValueError):
            return False

    def _laser_ticket_valid(self, plan, leg, generation):
        """A signed preview alone does not authorize an exposure at the device boundary."""
        try:
            run = self.store.get(plan["device_run_id"])
        except KeyError:
            return False
        ticket = run.get("ticket") or {}
        approved = run.get("plan") or {}
        if (self.shutdown.is_set() or run["mode"] != self.mode or run["status"] != "running"
                or run["approved_revision"] is None or run["approved_revision"] != run["revision"]
                or not raman_sop.approved(run)
                or run.get("uncertain") or ticket.get("stage") != run["stage"]
                or ticket.get("generation") != generation):
            return False
        if run["protocol"] == "raman_focus":
            route = approved["routes"][run["cycle_index"]]
            if run["stage"] == "cycle_move":
                return approved["device_proof"] == plan["device_proof"] and route["leg"] == leg
            return (run["stage"] == "acquire_spectrum" and leg == "stationary"
                    and plan.get("focus_parent") == approved["device_proof"]
                    and plan.get("focus_leg") == route["leg"]
                    and (run.get("focus_scan") or {}).get("device_proof") == plan["device_proof"])
        if run["stage"] != "acquire_spectrum" or approved.get("device_proof") != plan["device_proof"]:
            return False
        if run["protocol"] == "spectrum":
            if "lcu_sequence" in approved:
                return (self.mode == "simulation" and ticket.get("lcu_leg") == leg
                        and leg == lcu.next_leg(run))
            return leg == "stationary"
        return (run["protocol"] == "custom_cycle"
                and approved["routes"][run["cycle_index"]]["leg"] == leg)

    def check_printer_session(self, plan):
        if self.mode != "hardware" or not plan or plan.get("purpose") == "spectrum":
            return
        owner = getattr(self.devices, "owner", None)
        session = printer_only.session_for(owner, plan)
        printer_only.check_plan(plan, session)

    def create(self, goal, language="en", scenario="drying", protocol="footprint", pump_request=None, source_pair=None, steps=None, speeds=None, motion=None, droplet_settings=None, exposure_stops=None, spectrum_settings=None, exposure_log2_s=None, *, without_nano=False, return_home=True, focus=None, raman=None, lcu_sequence=None):
        goal = str(goal or "").strip()
        if (
            not goal
            or len(goal) > 4000
            or scenario not in SCENARIOS
            or language not in ("en", "hy")
        ):
            raise ValueError(
                "Provide a scientific goal, supported language and valid scenario."
            )
        if self.mode == "hardware" and scenario != "drying":
            raise ValueError("Replay scenarios require simulation mode.")
        if protocol == "raman_focus" or focus is not None:
            if (protocol != "raman_focus" or speeds is None or type(without_nano) is not bool or return_home is not True
                    or any(v is not None for v in (steps, motion, droplet_settings, pump_request, spectrum_settings))):
                raise ValueError("A focus sweep requires its own targets, speeds, detector settings and return home.")
            focus = raman_focus.FocusSweep.model_validate(focus)
            focus.validate_mode(self.mode)
        if protocol == "footprint":
            motion = parse_manual_motion(goal, language)
        if motion is not None:
            protocol = "manual_move"
        if lcu_sequence is not None and (protocol != "spectrum" or raman is not None or steps is not None):
            raise ValueError("Use a separate stationary LCU sequence without movement or supervised samples.")
        run = dict(
            id=uuid4().hex,
            goal=goal,
            language=language,
            mode=self.mode,
            provider=self.provider.name,
            scenario=scenario,
            protocol=protocol,
            status="planning",
            stage="plan",
            revision=0,
            approved_revision=None,
            plan=None,
            created_at=self.clock(),
            next_due=self.clock(),
            ticket=None,
            question=None,
            uncertain=None,
            answers=[],
            observations=[],
            deposition_interval=None,
            report=None,
        )
        if motion is not None:
            run["motion_request"] = motion
        if exposure_log2_s is not None:
            if (protocol != "capture_camera_pair" or exposure_stops is not None
                    or type(exposure_log2_s) is not int or not -13 <= exposure_log2_s <= -1):
                raise ValueError("Invalid absolute camera exposure.")
            run["exposure_log2_s"] = exposure_log2_s
        if exposure_stops is not None:
            if protocol != "capture_camera_pair" or type(exposure_stops) is not int or not 1 <= exposure_stops <= 4:
                raise ValueError("Camera exposure adjustment requires a camera capture and 1 to 4 whole stops.")
            run["exposure_stops"] = exposure_stops
        if speeds is not None:
            run["speeds"] = CycleSpeeds.model_validate(speeds).model_dump()
        if protocol == "workbench":
            run.update(stage="workbench", status="desk_open", next_due=None)
        if protocol == "manual_pump":
            run["pump_request"] = pump_request
        if protocol == "spectrum":
            run["spectrum_settings"] = SpectrumSettings.model_validate(spectrum_settings).model_dump(exclude_none=True)
            Laser.require_supported(self.mode, run["spectrum_settings"])
            if lcu_sequence is not None:
                run["lcu_sequence"] = lcu.LcuSequence.bind(self.mode, run["spectrum_settings"], lcu_sequence)
            if raman is not None:
                run["raman"] = raman_sop.prepare(self, raman, run["spectrum_settings"])
        elif raman is not None:
            raise ValueError("Dark and sample measurements require separate stationary detector previews.")
        if protocol == "custom_cycle":
            run["cycle_steps"] = normalized_steps(steps)
            for step in run["cycle_steps"]:
                Laser.require_supported(self.mode, step)
            printer_only.check_route_options(run["cycle_steps"], droplet_settings,
                                             without_nano=without_nano, return_home=return_home)
            if without_nano or not return_home:
                if speeds is None:
                    raise ValueError("Specify this route's XY and Z speeds.")
                run.update(without_nano=without_nano, return_home=return_home)
        elif protocol == "raman_focus":
            run.update(focus_request=focus.model_dump(exclude_none=True), without_nano=without_nano)
            printer_only.check_request("custom_cycle", steps=focus.moves())
        elif without_nano or not return_home:
            raise ValueError("Route options require an ordered cycle.")
        if (self.mode == "hardware" and getattr(getattr(self.devices, "owner", None), "printer_only", False) is True
                and protocol not in ("capture_camera_pair", "spectrum", "raman_focus")):
            printer_only.check_request(protocol, motion=motion, steps=run.get("cycle_steps"), settings=droplet_settings)
        if droplet_settings is not None:
            recipes = normalized_droplet_settings(droplet_settings)
            if protocol == "footprint":
                channel = commissioned_channel(self.mode)
                recipe = droplet_recipe(recipes, channel)
                if pulse_duration_ms(recipe["seconds"]) / 1000 != recipe["seconds"]:
                    raise ValueError("Use a whole number of milliseconds for the footprint droplet.")
                run["footprint_pulse"] = {"pump_channel": channel, "power_pct": recipe["power_pct"], "seconds": recipe["seconds"]}
            run["droplet_settings"] = recipes
        if protocol == "custom_cycle":
            for step in run["cycle_steps"]:
                if step["action"] == "droplet":
                    droplet_recipe(run.get("droplet_settings"), step["channel"])
        if source_pair:
            run["source_pair"] = source_pair
        with self.store.tx():
            self.require_idle_lab(camera=needs_cameras(protocol, run.get("cycle_steps")))
            self.save(
                run,
                "created",
                {"goal": goal, "mode": self.mode, "provider": self.provider.name},
            )
        self.wake.set()
        return self.store.snapshot(run["id"])

    def delete_chat(self, rid):
        with self.store.tx():
            try:
                run = self.store.get(rid)
            except KeyError:
                return
            if run.get("chat_deleted"):
                return
            if not can_delete_chat(run):
                raise ValueError("Finish or stop the experiment before deleting its chat.")
            self.store.clear_conversation(rid)
            run["chat_deleted"] = True
            self.store.write(run)

    def control(self, action, rid, *, revision=None, answer=None, isolation_confirmed=False, raman_confirmed=False,
                shutdown_confirmed=False, motion_confirmation=None):
        if action == "inspect":
            return self.store.snapshot(rid)
        with self.store.tx():
            r = self.store.get(rid)
            status = r["status"]
            if status == "desk_open":
                raise ValueError("Use the instrument desk to finish this session.")
            if action == "approve":
                if (
                    status != "awaiting_approval"
                    or type(revision) is not int
                    or revision != r["revision"]
                ):
                    raise ValueError(
                        "Open the current plan and approve its exact revision."
                    )
                self.check_printer_session(r["plan"])
                if r["protocol"] == "raman_focus":
                    Laser.require_supported(self.mode, r["plan"]["focus"]["settings"])
                if self.mode == "hardware" and printer_only.standalone(r["plan"]) and isolation_confirmed is not True:
                    raise ValueError("Confirm pump power isolation in the exact MCP approval form.")
                if r["plan"].get("blockers"):
                    raise ValueError("Resolve the blockers and refresh the preview before approval.")
                if r["plan"].get("purpose") == "manual_pump" and not r["plan"].get("pump_enabled"):
                    raise ValueError("Manual pump control is disabled on this service.")
                if r["plan"].get("purpose") == "manual_move" and not r["plan"].get("motion_enabled"):
                    raise ValueError("This route is preview-only. Resolve the motion lock and refresh the preview before approval.")
                if motion_review.required(r["plan"], self.mode):
                    if motion_confirmation != motion_review.request_key(r, self.motion_session):
                        raise ValueError("Verify laser emission is off locally and confirm it in the current MCP approval form.")
                    r["laser_off_review"] = {
                        "revision": revision, "device_proof": r["plan"]["device_proof"],
                        "request_key": motion_confirmation, "operator_reports_emission_off": True,
                        "emission_readback": False, "at": self.clock(),
                    }
                    self.store.event(rid, self.clock(), "laser_off_review", r["laser_off_review"])
                if raman_sop.required(r["plan"]):
                    raman_sop.check_before_run(self, r)
                    hardware = self.mode == "hardware" or r["mode"] == "hardware"
                    if hardware and raman_confirmed is not True:
                        raise ValueError("Confirm the Raman checks in this revision's MCP approval form.")
                    r["raman_review"] = {
                        "revision": revision, "version": raman_sop.VERSION, "sha256": raman_sop.DIGEST,
                        "device_proof": r["plan"]["device_proof"], "operator_confirmed": hardware,
                        "at": self.clock(), "role": r["plan"]["raman_sop"]["role"],
                    }
                    self.store.event(rid, self.clock(), "raman_sop_review", r["raman_review"])
                r.update(
                    status="running", approved_revision=revision, next_due=self.clock(), question=None
                )
            elif r["stage"] == "raman_closeout" and status == "question":
                raise ValueError("The detector has stopped. Verify emission off locally and use finish_raman_measurement.")
            elif action == "prepare_motion":
                if (r.get("plan", {}) is None or r["plan"].get("purpose") != "manual_move" or status != "awaiting_approval"
                    or revision != r["revision"] or r["approved_revision"] is not None
                    or r["ticket"] or r["plan"].get("preview_blocker") != "bed_mesh_active"):
                    raise ValueError("Open the current mesh-blocked motion preview.")
                r.update(status="planning", stage="prepare_motion", next_due=self.clock())
            elif action in ("refresh_motion", "edit_motion"):
                if (r.get("protocol") not in (*CYCLE_PROTOCOLS, "spectrum", "manual_move", "detect_glass", "detect_drops") or r.get("ticket") or r.get("uncertain")
                    or r.get("approved_revision") is not None
                    or status not in ("awaiting_approval", "question", "blocked")):
                    raise ValueError("Only an unapproved motion, cycle or spectrum preview can be revised.")
                if action == "edit_motion":
                    if r.get("protocol") != "manual_move":
                        raise ValueError("This route is for a registered camera capture.")
                    motion = parse_manual_motion(answer, r["language"])
                    if motion is None:
                        raise ValueError("Specify a manual head move in millimeters.")
                    r.update(goal=answer, motion_request=motion)
                elif "question" in (r.get("motion_request") or {}):
                    text = r["answers"][-1] if r["answers"] else r["goal"]
                    motion = parse_manual_motion(text, r["language"])
                    if motion is not None:
                        r["motion_request"] = motion
                r.update(status="planning", stage="plan", question=None, plan=None, next_due=self.clock())
            elif action == "pause" and status in ("running", "planning"):
                r.update(status="paused", resume_status=status)
            elif (
                action == "resume"
                and status in ("paused", "blocked")
                and not r["ticket"]
                and not r["uncertain"]
            ):
                if r["stage"] == "approach":
                    r["stage"] = "reference"
                if r["stage"] == "plan" and r.get("protocol") == "footprint" and not r.get("revision"):
                    # Recover motion requests previously sent to the drying experiment.
                    motion = parse_manual_motion(r["goal"], r["language"])
                    if motion is not None:
                        r.update(protocol="manual_move", motion_request=motion)
                r.update(
                    status=r.get("resume_status")
                    or ("planning" if r["stage"] == "plan" else "running"),
                    question=None,
                )
                r["resume_status"] = None
                if (r["status"] == "running" and r["approved_revision"] is not None
                        and r["stage"] in PHYSICAL | {"reference", "cycle_capture"}
                        and motion_review.required(r.get("plan"), self.mode)):
                    # Preserve the approved plan and progress. A partial cycle must never run from the start.
                    r.update(status="awaiting_approval", next_due=None, laser_off_review=None,
                             motion_review_nonce=uuid4().hex,
                             question="Recheck laser emission locally and use approve_revision to continue this route.")
            elif (
                action == "answer"
                and status == "question"
                and answer
                and str(answer).strip()
            ):
                r["answers"].append(str(answer).strip()[:2000])
                if r.get("protocol") == "manual_move":
                    reply = r["answers"][-1]
                    previous = r.get("motion_request") or {}
                    if previous.get("frame") == "pump_absolute":
                        motion = parse_pump_target(reply)
                        if motion is None and "channel" in previous:
                            channel = previous["channel"]
                            prefix = f"Պոմպ {channel}-ը տար " if r["language"] == "hy" else f"Move pump {channel} to "
                            motion = parse_pump_target(prefix + reply)
                    elif previous.get("frame") == "raman_absolute":
                        prefix = "Ռամանը տար " if r["language"] == "hy" else "Move Raman to "
                        motion = parse_raman_target(reply) or parse_raman_target(prefix + reply)
                    else:
                        motion = parse_manual_motion(reply, r["language"])
                    if motion is not None:
                        r["motion_request"] = motion
                r.update(
                    question=None,
                    status="planning" if r["stage"] == "plan" else "running",
                    next_due=self.clock(),
                )
            elif action == "stop" and status not in TERMINAL and not r["uncertain"]:
                r.update(
                    status="stopped",
                    question=None,
                    next_due=None,
                    report=report(r, "Stopped by operator."),
                )
                if raman_sop.needs_shutdown_check(r):
                    r.update(status="blocked", uncertain="acquire_spectrum",
                             question="Detector stopped. Verify emission off locally and use reconcile_interruption.")
            elif (
                action == "reconcile"
                and r["uncertain"]
                and answer
                and str(answer).strip()
            ):
                if r["ticket"]:
                    raise ValueError(
                        "Wait for the in-flight device call to settle before reconciliation."
                    )
                if raman_sop.needs_shutdown_check(r):
                    if shutdown_confirmed is not True or revision != r["revision"]:
                        raise ValueError("Verify emission off locally and confirm this revision via reconcile_interruption.")
                    r["raman_interruption_closeout"] = {
                        "revision": revision, "operator_reports_emission_off": True,
                        "emission_readback": False, "at": self.clock(),
                    }
                    self.store.event(rid, self.clock(), "raman_interruption_closeout", r["raman_interruption_closeout"])
                # Explicit operator evidence closes this run. A new dose needs a new approved experiment.
                r.update(
                    status="stopped",
                    uncertain=None,
                    question=None,
                    next_due=None,
                    report=report(
                        r, "Closed after operator reconciliation: " + str(answer)[:1000]
                    ),
                )
            elif (
                action == "retarget"
                and status in ("running", "paused")
                and not r["ticket"]
                and r.get("observed_xy")
                and r["stage"] in ("observe", "interpret")
            ):
                r.update(
                    status="planning",
                    stage="preview_retarget",
                    next_due=self.clock(),
                    approved_revision=None,
                )
            else:
                raise ValueError(f"Cannot {action} while this experiment is {status}.")
            stage = r["ticket"]["stage"] if r.get("ticket") else None
            if action in ("stop", "pause") and stage in PHYSICAL:
                r.update(
                    status="blocked",
                    uncertain=stage,
                    question="A physical action was interrupted. Inspect the instrument and reconcile its outcome.",
                )
            self.save(
                r, action, {"revision": revision, "answer": answer, "stage": stage}
            )
        if action in ("pause", "stop") and stage in PHYSICAL:
            self.interrupt(rid, stage)
        self.wake.set()
        return self.store.snapshot(rid)

    def interrupt(self, rid, stage):
        names = {"dispense": ["all_off"], "acquire_spectrum": ["stop_spectrum"]}.get(stage, ["stop_motion", "all_off"])
        if stage in ("manual_move", "cycle_move") and printer_only.standalone(self.store.get(rid).get("plan") or {}):
            names = ["stop_motion"]
        for name in names:
            try:
                reply = self.devices.call(name, {})
            except Exception as err:
                reply = {"error": str(err), "state": "unknown"}
            with self.store.tx():
                self.store.event(rid, self.clock(), name, reply)

    def all_off(self):
        with self.workbench.lock:
            if self.workbench.run_id:
                return self.workbench.execute(self.workbench.run_id, "off", {})
            return self._runtime_all_off()

    def _runtime_all_off(self):
        with self.store.tx():
            moving = None
            for r in self.store.runs():
                if r["status"] in TERMINAL and not r["ticket"]:
                    continue
                stage = (r.get("ticket") or {}).get("stage")
                if stage == "dispense":
                    r.update(
                        status="blocked",
                        uncertain=stage,
                        question="Check whether liquid was deposited and reconcile the interrupted dose.",
                    )
                elif r["status"] in ("running", "planning"):
                    r.update(resume_status=r["status"], status="paused")
                self.save(r, "all_off_requested", {"stage": stage})
                moving = r["id"]
        reply = self.devices.call("all_off", {})
        if moving:
            with self.store.tx():
                self.store.event(moving, self.clock(), "all_off_reply", reply)
        return reply

    def _settle_lcu_stop(self, run, stage):
        """Release an interrupted simulation only after its acquisition has unwound and reports off."""
        if (self.mode != "simulation" or run["mode"] != "simulation" or stage != "acquire_spectrum"
                or run.get("uncertain") != stage or "lcu_sequence" not in (run.get("plan") or {})
                or (run.get("report") or {}).get("stop_reason") != "operator_stop"):
            return False
        try:
            state = self.devices.call("laser_status", {})
        except Exception:
            return False
        if state.get("emission") != "simulated_off" or state.get("active_exposure") is not None:
            return False
        run.update(status="stopped", uncertain=None, question=None, next_due=None,
                   report=report(run, "Stopped by operator."))
        return True

    def tick(self, *, initial_run=None):
        # A synchronous caller may wait for the first result. It must
        # never dispatch a later stage or another experiment on that caller's behalf.
        if not self.step_lock.acquire(blocking=initial_run is not None):
            return False
        try:
            with self.store.tx():
                r = self.store.find(lambda item: item["status"] in ("running", "planning")
                                    and not item["ticket"] and (item["next_due"] or 0) <= self.clock())
                if not r or self.shutdown.is_set():
                    return False
                if initial_run is not None and (
                    (r["id"], r["stage"], r["status"]) != (initial_run, "plan", "planning")
                    or r["protocol"] not in (*CYCLE_PROTOCOLS, "manual_move", "manual_pump",
                                             "capture_camera_pair", "spectrum")
                ):
                    return False
                stage = r["stage"]
                # A restart invalidates printer-only authorization. Check before
                # creating a physical ticket so nothing is marked as interrupted.
                if stage in PHYSICAL or stage == "cycle_capture":
                    try:
                        self.check_printer_session(r.get("plan"))
                        if (motion_review.required(r.get("plan"), self.mode)
                                and not motion_review.has_confirmation(r, self.motion_session)):
                            raise ValueError("Current laser-off confirmation missing. Review the route before resuming.")
                        if raman_sop.required(r.get("plan")):
                            raman_sop.check_before_run(self, r)
                            if not raman_sop.approved(r):
                                raise ValueError("Current Raman SOP review required. Stop and request a new preview.")
                    except (ValueError, OSError) as error:
                        r.update(status="blocked", question=str(error), next_due=None)
                        self.save(r, "session_changed", {"stage": stage, "error": str(error)})
                        return True
                ticket = {"id": uuid4().hex, "stage": stage}
                if stage == "acquire_spectrum" and "lcu_sequence" in (r.get("plan") or {}):
                    ticket["lcu_leg"] = lcu.next_leg(r)
                if stage in PHYSICAL or stage == "cycle_capture":
                    try:
                        ticket["generation"] = self.devices.call("permit", {})[
                            "generation"
                        ]
                    except Exception as err:
                        # A permit cannot actuate hardware. The action has not been submitted.
                        r.update(
                            status="blocked", question=str(err), resume_status="running"
                        )
                        self.save(
                            r, "permit_unavailable", {"stage": stage, "error": str(err)}
                        )
                        return True
                r["ticket"] = ticket
                self.save(
                    r,
                    "step_requested",
                    {"stage": stage, "ticket": ticket["id"], "revision": r["revision"]},
                )
            try:
                patch, detail = self.perform(r, stage)
            except Exception as err:
                with self.store.tx():
                    current = self.store.get(r["id"])
                    current["ticket"] = None
                    if self._settle_lcu_stop(current, stage):
                        self.save(current, "simulated_stop", {"stage": stage, "detail": str(err)})
                        return True
                    if stage == "prepare_motion":
                        current.update(stage="plan", plan=None)
                    if (r.get("exposure_stops") or r.get("exposure_log2_s")) and stage == "plan":
                        current.update(status="stopped", next_due=None,
                                       question=f"{err}. Read camera_exposure_status before a new adjustment.")
                    elif stage == "plan" and r["protocol"] == "capture_camera_pair" and current["status"] not in TERMINAL:
                        # Read-only standalone photos must not strand the lab after a USB failure.
                        current.update(status="stopped", next_due=None, question=str(err))
                    elif stage in PHYSICAL or current["status"] not in TERMINAL:
                        current.update(
                            status="blocked",
                            question=str(err),
                            resume_status="planning"
                            if stage in ("plan", "preview_retarget")
                            else "running",
                        )
                    if stage in PHYSICAL:
                        current["uncertain"] = stage
                    self.save(
                        current, "step_failed", {"stage": stage, "error": str(err)}
                    )
                return True
            with self.store.tx():
                current = self.store.get(r["id"])
                original_status = current["status"]
                if current["ticket"] != ticket:
                    raise RuntimeError("Experiment step ownership changed.")
                current["ticket"] = None
                if self._settle_lcu_stop(current, stage):
                    self.save(current, "simulated_stop", {"stage": stage})
                    return True
                if not current["uncertain"] and original_status not in TERMINAL:
                    current.update(patch)
                    if original_status == "paused" and current["status"] in (
                        "running",
                        "planning",
                    ):
                        current.update(resume_status=current["status"], status="paused")
                self.save(current, "step_result", {"stage": stage, "result": detail})
            return True
        finally:
            self.step_lock.release()

    def perform(self, r, stage):
        rid, plan = r["id"], r["plan"]
        inspection = r.get("protocol") in ("detect_glass", "detect_drops")
        preview_options = {key: r[key] for key in ("speeds", "droplet_settings") if key in r}
        if stage == "plan" and r["protocol"] == "capture_camera_pair":
            request = {"run_id": rid}
            request.update({k: r[k] for k in ("exposure_stops", "exposure_log2_s") if k in r})
            try:
                pair = self.devices.call("capture_raw_pair", request)
            except Exception as err:
                # A shared Windows reader can expose its video format late. Retry
                # only plain standalone photos. Device actions are never retried here.
                detail = str(err)
                if (len(request) != 1 or "Could not restore camera exposure" in detail
                        or not any(msg in detail for msg in ("has no shared Full HD", "No fresh Full HD pair"))):
                    raise
                with self.store.tx():
                    active = self.store.get(rid)
                    if (self.shutdown.is_set() or active["ticket"] != r["ticket"] or active["status"] != "planning"):
                        raise
                    self.store.event(rid, self.clock(), "camera_retry", {"error": detail})
                pair = self.devices.call("capture_raw_pair", request)
            return {"status": "completed", "next_due": None,
                    "observations": [{**pair, "kind": "observation"}],
                    "report": {"mode": self.mode, "observations": 1, "summary": "Captured a camera pair."}}, pair
        if stage == "plan" and r["protocol"] == "spectrum":
            plan = self.devices.call("preview", {"purpose": "spectrum", "run_id": rid,
                                                 "settings": r["spectrum_settings"], "raman": r.get("raman"),
                                                 "lcu_sequence": r.get("lcu_sequence")})
            return {"plan": plan, "stage": "acquire_spectrum", "status": "awaiting_approval",
                    "revision": r["revision"] + 1}, plan
        if stage == "plan" and r["protocol"] in CYCLE_PROTOCOLS:
            request = {"purpose": r["protocol"], "run_id": rid, **preview_options}
            if r["protocol"] == "custom_cycle":
                request["steps"] = r["cycle_steps"]
                request.update({key: r[key] for key in ("without_nano", "return_home") if key in r})
            elif r["protocol"] == "raman_focus":
                request.update(focus=r["focus_request"], without_nano=r["without_nano"])
            plan = self.devices.call("preview", request)
            return {"plan": plan, "stage": "cycle_move", "cycle_index": 0,
                    "status": "awaiting_approval", "revision": r["revision"] + 1}, plan
        if stage == "plan" and r["protocol"] == "manual_pump":
            plan = self.devices.call("preview", {"purpose": "manual_pump", "run_id": rid, **r["pump_request"], **preview_options})
            return {"plan": plan, "stage": "dispense", "status": "awaiting_approval",
                    "revision": r["revision"] + 1}, plan
        if stage == "plan" and inspection and r.get("source_pair"):
            stage = "inspect_pair"
        if stage == "plan" and inspection:
            preview = self.devices.call("preview", {"purpose": "inspection_position", "run_id": rid, **preview_options})
            if not preview.get("at_capture_pose"):
                return {"plan": preview, "stage": "manual_move", "status": "awaiting_approval",
                        "revision": r["revision"] + 1}, preview
            stage = "inspect_pair"
        if stage == "prepare_motion":
            reply = self.devices.call("clear_motion_mesh", {"run_id": rid, "plan": plan})
            return {"stage": "plan", "plan": None, "next_due": self.clock()}, reply
        if stage == "plan" and r.get("protocol") == "manual_move":
            request = r["motion_request"]
            if "question" in request:
                return {"status": "question", "question": request["question"]}, request
            plan = self.devices.call("preview", {"run_id": rid, "purpose": "manual_move", "motion": request, **preview_options})
            if plan["purpose"] != "manual_move" or plan["dose"] is not None or [route["leg"] for route in plan["routes"]] != ["manual_move"]:
                raise ValueError("Expected one head movement with no dispensing.")
            plan["objective"] = r["goal"]
            route = plan["routes"][0]
            if (request.get("preset") and not route["waypoints"] and "unload_mesh" not in route
                    and plan.get("preview_blocker") not in ("mesh_not_saved", "bed_mesh_active")):
                message = "Bed mesh is already inactive." if request["preset"] == "mesh_only" else "Printer is already home."
                return {"status": "completed", "next_due": None, "report": {
                    "summary": message, "position": route["start"], "dispenses": 0}}, plan
            return {
                "plan": plan, "stage": "manual_move", "status": "awaiting_approval",
                "revision": r["revision"] + 1, "question": None, "approved_revision": None,
            }, plan
        if (stage == "plan" and r.get("protocol") == "capture_pair") or (stage == "inspect_pair" and inspection):
            pair = self.devices.call(
                "capture",
                {"run_id": rid, "kind": "observation", "index": 0, "now": self.clock(),
                 "glass_only": r["protocol"] == "detect_glass", "source_pair": r.get("source_pair")},
            )
            summary = "Registered stereo capture recorded."
            if inspection:
                hy = r["language"] == "hy"
                if not pair.get("slide_center_xy"):
                    summary = "Ապակու դիրքը չի հաստատվել։" if hy else "Slide location could not be confirmed."
                elif pair.get("glass_only"):
                    summary = "Ապակին գտնվել է երկու կադրում։" if hy else "Slide found in both views."
                else:
                    matched = sum(d["status"] == "matched" for d in pair["drops"])
                    review = len(pair["drops"]) - matched
                    summary = (f"Համընկած կաթիլներ՝ {matched}։ Ստուգման ենթակա՝ {review}։" if hy
                               else f"Matched drops: {matched}. Candidates to review: {review}.")
            result = {
                "summary": summary,
                "mode": self.mode,
                "quality": pair.get("quality"),
                "observations": 1,
                "uncertainty": pair.get("uncertainty"),
            }
            return {
                "status": "completed",
                "next_due": None,
                "observations": [{**pair, "kind": "observation"}],
                "report": result,
            }, result
        if stage == "plan" and r.get("protocol") == "rehearsal":
            actual = self.devices.call(
                "preview",
                {
                    "run_id": rid,
                    "pump_channel": int(os.getenv("LAB_PUMP_CHANNEL", "1")),
                    "purpose": "pump_off_rehearsal",
                    **preview_options,
                    "now": self.clock(),
                },
            )
            if actual["dose"] is not None or actual["purpose"] != "pump_off_rehearsal":
                raise ValueError("Rehearsal requires a pump-off preview.")
            actual.update(
                objective=r["goal"],
                strategy="Capture an empty reference, approach the target, then return with pump outputs off.",
                limits={"max_dispenses": 0},
            )
            return {
                "plan": actual,
                "stage": "reference",
                "revision": r["revision"] + 1,
                "status": "awaiting_approval",
            }, actual
        if stage == "plan":
            capabilities = self.devices.call("status", {})
            # Let the Scientist explain a missing instrument before checking dosing prerequisites.
            run_pulse = r.get("footprint_pulse")
            draft_preset = run_pulse or (
                preset(self.mode)
                if self.mode == "simulation"
                or all(
                    os.getenv(k)
                    for k in (
                        "LAB_PUMP_CHANNEL",
                        "LAB_PUMP_PERCENT",
                        "LAB_PUMP_SECONDS",
                    )
                )
                else preset("simulation")
            )
            ctx = {**compact(r), "capabilities": capabilities, "preset": draft_preset}
            if "droplet_settings" in r:
                ctx["droplet_settings"] = r["droplet_settings"]
            idea = self.graph.invoke({"stage": "plan", "context": ctx})["decision"]
            if idea["action"] == "unavailable":
                return {
                    "status": "blocked",
                    "question": idea["reason"],
                    "resume_status": "planning",
                }, idea
            if idea["action"] == "ask":
                return {
                    "status": "question",
                    "question": idea["question"] or idea["reason"],
                }, idea
            dose = run_pulse or preset(self.mode)
            actual = self.devices.call(
                "preview", {"run_id": rid, "now": self.clock(), **dose, **preview_options}
            )
            plan = {
                **actual,
                "objective": idea["objective"],
                "strategy": idea["strategy"],
                "required_capabilities": CAPS,
                "delegated": [
                    "Choose observation intervals",
                    "Choose the number of captures",
                    "Decide when evidence is sufficient",
                ],
                "limits": {
                    "observations": idea["max_observations"],
                    "duration_s": idea["max_duration_s"],
                    "max_dispenses": 1,
                },
                "purpose": "footprint",
            }
            return {
                "plan": plan,
                "stage": "reference",
                "revision": r["revision"] + 1,
                "status": "awaiting_approval",
                "question": None,
            }, plan
        if stage == "preview_retarget":
            original = r.get("dosing_plan", plan)
            args = {
                "run_id": rid,
                "purpose": "inspect_center",
                "target_xy": r["observed_xy"],
                **preview_options,
            }
            updated = self.devices.call("preview", args)
            updated = {
                **plan,
                **updated,
                "purpose": "inspect_center",
                "expected_xy": original["target_xy"],
                "observed_xy": r["observed_xy"],
                "revision_reason": "Travel-height inspection of the measured center; return to the camera pose.",
            }
            return {
                "plan": updated,
                "dosing_plan": original,
                "stage": "retarget",
                "revision": r["revision"] + 1,
                "status": "awaiting_approval",
            }, updated
        if r["approved_revision"] != r["revision"]:
            raise ValueError("The current revision requires operator approval.")
        if r["protocol"] == "raman_focus":
            if stage == "focus_report":
                from .focus_analysis import focus_report
                result = focus_report(self.root, r)
                return {"status": "completed", "next_due": None, "report": result}, result
            return raman_focus.perform(self, r, stage)
        if r["protocol"] == "spectrum" and stage == "acquire_spectrum":
            leg = r["ticket"].get("lcu_leg", "stationary")
            reply = self.devices.call("acquire_spectrum", {"run_id": rid, "plan": plan, "leg": leg,
                                                            "generation": r["ticket"]["generation"]})
            if "lcu_sequence" not in plan or reply.get("simulated_usb_loss") is not True:
                reply.update(raman_sop.sample_result(self, plan, reply))
            if "lcu_sequence" in plan:
                return lcu.record_scan(r, reply, self.clock())
            summary = "Synthetic spectrum recorded." if reply["synthetic"] else "Detector spectrum recorded."
            output = {"mode": self.mode, "summary": summary, "artifact": reply["csv"], "quality": reply["quality"]}
            if reply.get("corrected"):
                output["corrected_artifact"] = reply["corrected"]["csv"]
            patch = {"status": "completed", "next_due": None, "observations": [reply], "report": output}
            if self.mode == "hardware" and plan["raman_sop"]["role"] == "sample":
                patch.update(status="question", stage="raman_closeout",
                             question="Verify emission off locally now. Review the saved scan and use finish_raman_measurement.")
            return patch, reply
        if r["protocol"] in CYCLE_PROTOCOLS:
            index = r["cycle_index"]
            route = plan["routes"][index]
            params = {"run_id": rid, "plan": plan, "leg": route["leg"],
                      "generation": r["ticket"]["generation"]}
            patch = {}
            if stage == "cycle_move":
                reply = self.devices.call("move", params)
                if route.get("dose_after_arrival"):
                    return {"stage": "dispense", "next_due": self.clock()}, reply
                if route.get("capture_after_arrival"):
                    return {"stage": "cycle_capture", "next_due": self.clock()}, reply
                if route.get("spectrum_after_arrival"):
                    return {"stage": "acquire_spectrum", "next_due": self.clock()}, reply
            elif stage == "dispense" and route.get("dose_after_arrival"):
                reply = self.devices.call("dispense", params)
                if not reply.get("acknowledged"):
                    raise ValueError("Timed pulse completion was not confirmed.")
            elif stage == "acquire_spectrum" and route.get("spectrum_after_arrival"):
                reply = self.devices.call("acquire_spectrum", params)
                patch["observations"] = [*r["observations"], {**reply, "leg": route["leg"]}]
            elif stage == "cycle_capture" and route.get("capture_after_arrival"):
                reply = self.devices.call("capture", {**params, "kind": "observation",
                                          "index": index, "now": self.clock()})
                patch["observations"] = [*r["observations"], {**reply, "kind": "observation", "leg": route["leg"]}]
            else:
                raise ValueError("Invalid cycle step.")
            if index + 1 == len(plan["routes"]):
                if r["protocol"] == "four_pump_cycle":
                    summary = ("Չորս իմպուլսներն ավարտվել են։ Տպիչը վերադարձել է տուն։"
                               if r["language"] == "hy" else "Four timed pulses completed. Printer returned home.")
                else:
                    summary = ("Հաստատված քայլերն ավարտվել են։" if r["language"] == "hy"
                               else "Completed the approved cycle.")
                return {**patch, "status": "completed", "next_due": None,
                        "report": {"summary": summary, "mode": self.mode,
                                   "dispenses": sum(bool(s.get("dose_after_arrival")) for s in plan["routes"]),
                                   "observations": len(patch.get("observations", r["observations"])),
                                   "position": route["end"]}}, reply
            return {**patch, "stage": "cycle_move", "cycle_index": index + 1, "next_due": self.clock()}, reply
        if stage == "manual_move":
            reply = self.devices.call("move", {
                "run_id": rid, "plan": plan, "leg": stage, "generation": r["ticket"]["generation"]
            })
            if inspection:
                return {"stage": "inspect_pair", "next_due": self.clock()}, reply
            result = {
                "mode": self.mode, "position": reply["position"], "dispenses": 0,
                "summary": "Printer confirmed the requested head position.",
            }
            if "unloaded_profile" in reply:
                result.update(unloaded_profile=reply["unloaded_profile"],
                              summary="Active bed mesh unloaded. Saved profile preserved. Printer position confirmed.")
            return {"status": "completed", "report": result, "next_due": None}, reply
        if stage in ("reference", "observe"):
            if (
                stage == "observe"
                and r.get("series_start") is not None
                and self.clock() - r["series_start"] >= plan["limits"]["duration_s"]
            ):
                result = report(r, "Approved observation window ended.")
                return {
                    "status": "completed",
                    "report": result,
                    "next_due": None,
                }, result
            kind = "reference" if stage == "reference" else "observation"
            index = sum(o["kind"] == "observation" for o in r["observations"])
            obs = self.devices.call(
                "capture",
                {
                    "run_id": rid,
                    "kind": kind,
                    "index": index,
                    "plan": r.get("dosing_plan", plan),
                    "scenario": r["scenario"],
                    "now": self.clock(),
                },
            )
            obs = {**obs, "kind": kind}
            obs["footprint_mm2"] = None
            seen = r["observations"] + [obs]
            patch = {
                "observations": seen,
                "stage": "interpret",
                "next_due": self.clock(),
            }
            drops = obs.get("drops", [])
            identity_issue = assess_observation(r, obs)
            if identity_issue:
                obs.update(
                    quality="uncertain",
                    center_quality="uncertain",
                    uncertainty=identity_issue,
                )
                patch["observed_xy"] = None
            if stage == "reference":
                if obs.get("quality") != "ok" or drops:
                    patch.update(
                        status="blocked",
                        stage="reference",
                        resume_status="running",
                        question="The empty-slide reference is uncertain or already contains a drop. Inspect the slide before resuming.",
                    )
                else:
                    patch.update(
                        stage="approach",
                        empty_at=min(obs.get("frame_times") or [obs["captured_at"]]),
                    )
            elif (
                obs.get("center_quality", obs.get("quality")) == "ok"
                and len(drops) == 1
            ):
                drop = drops[0]
                xy = drop.get("center_xy")
                if drop.get("status", "matched") == "matched" and xy is not None:
                    patch["observed_xy"] = xy
                    if not r["deposition_interval"]:
                        patch["deposition_interval"] = [
                            r["empty_at"],
                            max(obs.get("frame_times") or [obs["captured_at"]]),
                        ]
                    a = drop.get("area_mm2")
                    if isinstance(a, (int, float)) and math.isfinite(a) and a > 0:
                        obs["footprint_mm2"] = a
            elif (
                obs.get("quality") == "ok"
                and not drops
                and not r["deposition_interval"]
            ):
                # A missed/vanished drop cannot establish a new lower bound after dispensing.
                obs["note"] = "No drop could be identified in this pair."
            interval = patch.get("deposition_interval") or r.get("deposition_interval")
            if interval and kind == "observation":
                obs["elapsed_interval_s"] = [
                    max(0, obs["captured_at"] - t) for t in reversed(interval)
                ]
            return patch, obs
        if stage in PHYSICAL:
            if stage == "dispense":
                output = self.devices.call(
                    "dispense", {"plan": plan, "generation": r["ticket"]["generation"]}
                )
                following = "return"
                if r["protocol"] == "manual_pump":
                    result = {"summary": "Պոմպի իմպուլսն ավարտվեց։" if r["language"] == "hy" else "Timed pump run completed.", "mode": self.mode, "dose": output["dose"]}
                    return {"status": "completed", "next_due": None, "report": result}, output
            else:
                leg = "return" if stage == "inspection_return" else stage
                output = self.devices.call(
                    "move",
                    {"plan": plan, "leg": leg, "generation": r["ticket"]["generation"]},
                )
                following = {
                    "approach": "dispense",
                    "return": "observe",
                    "retarget": "inspection_return",
                    "inspection_return": "observe",
                }[stage]
            if r.get("protocol") == "rehearsal":
                if stage == "approach":
                    following = "return"
                elif stage == "return":
                    result = {
                        "summary": "Pump-off approach and return confirmed.",
                        "mode": self.mode,
                        "position": output.get("position"),
                        "dispenses": 0,
                    }
                    return {
                        "status": "completed",
                        "next_due": None,
                        "report": result,
                    }, output
            patch = {"stage": following, "next_due": self.clock()}
            if stage == "return":
                patch["series_start"] = self.clock()
            return patch, output
        if stage == "interpret":
            limits = plan["limits"]
            count = sum(x["kind"] == "observation" for x in r["observations"])
            context = {
                **compact(r),
                "remaining_observations": limits["observations"] - count,
                "remaining_seconds": max(
                    0, r["series_start"] + limits["duration_s"] - self.clock()
                ),
            }
            decision = self.graph.invoke({"stage": "interpret", "context": context})[
                "decision"
            ]
            if decision["action"] == "finish":
                result = report(r, decision["reason"])
                return {
                    "status": "completed",
                    "report": result,
                    "next_due": None,
                }, decision
            if decision["action"] == "ask":
                return {
                    "status": "question",
                    "question": decision["question"] or decision["reason"],
                }, decision
            delay = decision["seconds"]
            return {
                "stage": "observe",
                "next_due": min(
                    self.clock() + delay, r["series_start"] + limits["duration_s"]
                ),
            }, decision
        raise ValueError("Unknown experiment stage")
