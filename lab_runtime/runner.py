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
from .hardware.pump import pulse_duration_ms
from .manual_motion import parse_manual_motion, parse_pump_target, parse_raman_target
from .locking import open_lock
from .manual_pump import pump_command
from .science import compact, science_graph
from .store import Store
from .tracking import assess_observation

TERMINAL = {"completed", "stopped"}
PHYSICAL = {"acquire_spectrum", "cycle_move", "approach", "dispense", "return", "retarget", "inspection_return", "manual_move"}
CYCLE_PROTOCOLS = {"four_pump_cycle", "custom_cycle"}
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
        self.provider, self.graph, self.clock = provider, science_graph(provider), clock
        self.step_lock = threading.Lock()
        self.wake, self.shutdown = threading.Event(), threading.Event()
        from .workbench import Workbench
        self.workbench = Workbench(self)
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
                    if run.get("exposure_stops") and stage == "plan":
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
        if self.thread:
            with self.store.tx():
                pumping = any((r.get("ticket") or {}).get("stage") == "dispense" for r in self.store.runs())
            if pumping:
                self.all_off()
            self.thread.join()
        self.workbench.shutdown()
        self.devices.close()
        self.store.close()
        for f in self.file_locks:
            f.close()

    def require_idle_lab(self):
        """Called while holding the store lock, before reserving or accessing idle equipment."""
        for existing in self.store.runs():
            if existing["status"] == "desk_open":
                raise ValueError(
                    "Instrument controls are using the lab. Return to instrument controls "
                    "or end the instrument session to start a new experiment."
                )
            if reserves_equipment(existing):
                raise ValueError("The lab is reserved. Finish or stop the active experiment before starting another.")

    def create(self, goal, language="en", scenario="drying", protocol="footprint", pump_request=None, source_pair=None, steps=None, speeds=None, motion=None, droplet_settings=None, exposure_stops=None, spectrum_settings=None):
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
        if protocol == "footprint":
            motion = parse_manual_motion(goal, language)
        if motion is not None:
            protocol = "manual_move"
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
        if protocol == "custom_cycle":
            run["cycle_steps"] = normalized_steps(steps)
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
            self.require_idle_lab()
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

    def control(self, action, rid, *, revision=None, answer=None):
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
                if r["plan"].get("blockers"):
                    raise ValueError("Resolve the blockers and refresh the preview before approval.")
                if r["plan"].get("purpose") == "manual_pump" and not r["plan"].get("pump_enabled"):
                    raise ValueError("Manual pump control is disabled on this service.")
                if r["plan"].get("purpose") == "manual_move" and not r["plan"].get("motion_enabled"):
                    raise ValueError("This route is preview-only. Resolve the motion lock and refresh the preview before approval.")
                r.update(
                    status="running", approved_revision=revision, next_due=self.clock()
                )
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

    def tick(self, *, initial_run=None):
        # A synchronous caller may wait for the first result. It must
        # never dispatch a later stage or another experiment on that caller's behalf.
        if not self.step_lock.acquire(blocking=initial_run is not None):
            return False
        try:
            with self.store.tx():
                r = next(
                    (
                        r
                        for r in self.store.runs()
                        if r["status"] in ("running", "planning")
                        and not r["ticket"]
                        and (r["next_due"] or 0) <= self.clock()
                    ),
                    None,
                )
                if not r or self.shutdown.is_set():
                    return False
                if initial_run is not None and (
                    (r["id"], r["stage"], r["status"]) != (initial_run, "plan", "planning")
                    or r["protocol"] not in ("custom_cycle", "manual_move", "capture_camera_pair", "spectrum")
                ):
                    return False
                stage = r["stage"]
                ticket = {"id": uuid4().hex, "stage": stage}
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
                    if stage == "prepare_motion":
                        current.update(stage="plan", plan=None)
                    if r.get("exposure_stops") and stage == "plan":
                        current.update(status="stopped", next_due=None,
                                       question=f"{err}. Read camera_exposure_status before a new adjustment.")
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
            if "exposure_stops" in r:
                request["exposure_stops"] = r["exposure_stops"]
            pair = self.devices.call("capture_raw_pair", request)
            return {"status": "completed", "next_due": None,
                    "observations": [{**pair, "kind": "observation"}],
                    "report": {"mode": self.mode, "observations": 1, "summary": "Captured a camera pair."}}, pair
        if stage == "plan" and r["protocol"] == "spectrum":
            plan = self.devices.call("preview", {"purpose": "spectrum", "run_id": rid,
                                                 "settings": r["spectrum_settings"]})
            return {"plan": plan, "stage": "acquire_spectrum", "status": "awaiting_approval",
                    "revision": r["revision"] + 1}, plan
        if stage == "plan" and r["protocol"] in CYCLE_PROTOCOLS:
            request = {"purpose": r["protocol"], "run_id": rid, **preview_options}
            if r["protocol"] == "custom_cycle":
                request["steps"] = r["cycle_steps"]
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
        if r["protocol"] == "spectrum" and stage == "acquire_spectrum":
            reply = self.devices.call("acquire_spectrum", {"run_id": rid, "plan": plan, "leg": "stationary",
                                                            "generation": r["ticket"]["generation"]})
            return {"status": "completed", "next_due": None, "observations": [reply],
                    "report": {"mode": self.mode, "summary": "Synthetic spectrum recorded." if reply["synthetic"]
                               else "Detector spectrum recorded.", "artifact": reply["csv"]}}, reply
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
