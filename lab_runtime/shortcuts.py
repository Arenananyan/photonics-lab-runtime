"""Small answers for interactive lab requests. Never used to authorize a device action."""

from contextlib import ExitStack
from threading import Lock
import time

from .camera_targets import _read_raw_pair, measure_saved_targets, register_target_pair, target_profile_path

from .connections import connection_report, explain_blockers
from .motion_review import required as requires_laser_off
from .runner import reserves_equipment


def reservation(store):
    active = store.find(reserves_equipment)
    if not active:
        return None
    reason = "end_desk" if active["status"] == "desk_open" else "run_reserved"
    if active.get("uncertain"):
        reason = "inspection_required"
    return {"run_id": active["id"], "status": active["status"], "reason": reason}


class StatusSnapshots:
    """Display-only data with a short lifetime. A journal write invalidates prior snapshots."""

    keys = ("printer", "pump", "cameras", "raman")
    lifetime_s = 5.0

    def __init__(self):
        self._cache = {}
        self._lock = Lock()
        self._per_device = {key: Lock() for key in self.keys}
        self._epoch = 0

    def clear(self):
        with self._lock:
            self._epoch += 1
            self._cache.clear()

    def probe(self, runner, names, *, fresh, reuse):
        # Avoid tying a camera-only request to a pending printer probe.
        requested = [key for key in self.keys if names is None or key in names]
        data = {}
        ages = {}
        with ExitStack() as locks:
            if reuse:
                for key in requested:
                    locks.enter_context(self._per_device[key])
            version = runner.store.version
            started = time.monotonic()
            with self._lock:
                epoch = self._epoch
                if reuse and not fresh:
                    for key in requested:
                        old = self._cache.get(key)
                        if old and old[0] == version and started - old[1] < self.lifetime_s:
                            data[key] = old[2]
                            ages[key] = round(started - old[1], 3)
            missing = [key for key in requested if key not in data]
            if missing:
                # Quick reads report an age measured from a real probe, even for
                # drivers with their own inventory cache.
                args = {"include": None if names is None and not data else missing, "refresh": fresh or reuse}
                status = runner.devices.call("status", args)
                data.update(status)
                if fresh or reuse:
                    with self._lock:
                        if epoch == self._epoch:
                            for key in missing:
                                prior = self._cache.get(key)
                                if key in status and (not prior or prior[1] <= started):
                                    self._cache[key] = version, started, status[key]
            data["mode"] = runner.mode
        return data, ages

    def quick(self, runner, device, language, refresh):
        runner.workbench.check_process()
        status, ages = self.probe(runner, [device] if device else None, fresh=refresh, reuse=True)
        report = connection_report(status, reservation(runner.store), language)
        reply = {"mode": runner.mode, "reservation": report["reservation"], "devices": {}}
        for item in report["devices"]:
            key = item["id"]
            raw = status[key]
            row = {"state": item["state"], "summary": item["summary"]}
            if key in ages:
                row["cached_seconds"] = ages[key]
            if key == "printer":
                pose = raw.get("pose") or raw.get("telemetry", {}).get("pose")
                row.update(xyz_mm=pose, homed_axes=raw.get("homed_axes"),
                           motion_issue=raw.get("motion_issue"), can_sign_in=item["can_sign_in"],
                           bed_mesh=raw.get("bed_mesh"), motion_enabled=raw.get("motion_enabled"),
                           printer_only=raw.get("printer_only", False))
            elif key == "pump":
                row.update(channels=raw.get("channels", []), port=raw.get("port") or raw.get("configured_port"),
                           firmware=raw.get("firmware"), active_pulse=raw.get("active_pulse"),
                           dispensing_enabled=raw.get("dispense_enabled"), manual_enabled=raw.get("manual_enabled"))
            elif key == "cameras":
                row.update(raw_pair=item["can_capture"], bed_calibration=raw.get("target_profile"),
                           registered_capture=bool(raw.get("connected") and raw.get("registered_capture_available", True)))
            else:
                row.update(avasoft8_installed=raw.get("avasoft8", {}).get("installed"),
                           detector_available=raw.get("acquisition_available", False),
                           serials=[d["serial"] for d in raw.get("devices", []) if d.get("status") == "available"])
            if item["state"] not in ("connected", "simulated") and item["steps"]:
                row["next_step"] = item["steps"][0]
            reply["devices"][key] = {k: v for k, v in row.items() if v is not None}
        return reply


def motion_blockers(issue, language):
    instructions = {
        "bed_mesh_active": ("Use preview_mesh_clear or request mesh unloading in preview_home.",
                            "Օգտագործիր preview_mesh_clear կամ preview_home՝ ցանցն անջատելու համար։"),
        "mesh_not_saved": ("Verify and save the current mesh at the printer before unloading.",
                           "Անջատելուց առաջ ստուգիր և պահպանիր տպիչի ակտիվ ցանցը։"),
        "motion_disabled": ("Motion is disabled on this service.", "Շարժումն անջատված է։"),
        "nano_isolation_required": ("Finish any active pump or desk session and release the Nano serial port. "
                                    "USB can stay connected. Keep pump motor power disconnected.",
                                    "Ավարտիր պոմպի կամ կառավարման վահանակի ակտիվ սեանսը և ազատիր Nano-ի սերիական պորտը։ "
                                    "USB-ն կարող է միացված մնալ։ Պոմպերի շարժիչների սնուցումն անջատված պահիր։"),
        "nano_not_idle": ("Verify the Nano is connected and all pumps are off.",
                          "Ստուգիր Nano-ի կապը և համոզվիր, որ բոլոր պոմպերն անջատված են։"),
        "nano_unavailable": ("Reconnect the Nano or use an isolated printer-only session.",
                             "Վերամիացրու Nano-ն կամ օգտագործիր միայն տպիչի ռեժիմը։"),
    }
    return [{"code": issue, "next_step": instructions.get(issue, (issue, issue))[language == "hy"]}]


def brief_run(run):
    """Return progress and artifact IDs without the event log, images or signed device plan."""
    plan = run.get("plan") or {}
    status = run["status"]
    result = {"mode": run["mode"], "run_id": run["id"], "status": status, "stage": run["stage"],
              "revision": run["revision"], "protocol": run["protocol"], "reserved": reserves_equipment(run)}
    for key in ("question", "uncertain", "approved_revision"):
        if run.get(key) is not None:
            result[key] = run[key]
    if plan.get("blockers"):
        result["blockers"] = explain_blockers(plan, run["language"])
    if plan.get("preview_blocker"):
        result["motion_blocker"] = plan["preview_blocker"]
        result["blockers"] = motion_blockers(plan["preview_blocker"], run["language"])
    if plan.get("pump_enabled") is False:
        result["pump_enabled"] = False
    if status == "awaiting_approval":
        result["can_request_approval"] = not (
            plan.get("blockers") or plan.get("preview_blocker") or plan.get("motion_enabled") is False
            or plan.get("pump_enabled") is False or run.get("uncertain") or run.get("ticket"))
        if requires_laser_off(plan, run["mode"]):
            result["laser_off_required"] = True
    if (record := run.get("laser_off_review")) and record.get("revision") == run["revision"]:
        result["laser_off_review"] = {key: record[key] for key in (
            "revision", "at", "operator_reports_emission_off", "emission_readback") if key in record}
    if 0 <= run.get("cycle_index", -1) < len(plan.get("routes", [])):
        index = run["cycle_index"]
        route = plan["routes"][index]
        result["route"] = {"leg": route["leg"], "number": index + 1, "total": len(plan["routes"]),
                           "destination_xyz_mm": route.get("end")}
    if run.get("report"):
        report = run["report"]
        if "focus_results" in report:
            result.update(focus_results=report["focus_results"], next_tool="read_raman_focus")
        result["report"] = {k: report[k] for k in ("summary", "position", "dispenses", "observations", "artifact",
                                                   "quality", "corrected_artifact", "unloaded_profile")
                            if k in report}
    if plan.get("raman_sop"):
        from .raman_sop import progress
        result["raman_progress"] = progress(run)
    observations = run.get("observations", [])
    for key in ("capture_id", "spectrum_id"):
        ids = [o[key] for o in observations if o.get(key)]
        if ids:
            result["latest_" + key] = ids[-1]
    return result


def run_status(runner, run_id, wait_seconds):
    """Wait on committed journal changes only, following one run even if a new run starts."""
    store = runner.store
    deadline = time.monotonic() + wait_seconds
    with store.changed:
        run = store.get(run_id) if run_id else (store.find(reserves_equipment) or store.find(lambda r: not r.get('chat_deleted')))
        if not run:
            return {"mode": runner.mode, "status": "idle", "reserved": False}
        while wait_seconds and run["status"] in ("planning", "running") and not runner.shutdown.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not store.changed.wait(timeout=remaining):
                break
            run = store.get(run["id"])
    return brief_run(run)


def motion_review(plan, language):
    """Summarize only fields bound to the device signature, including preparation."""
    hy = language == "hy"
    route = plan["routes"][0]
    motion = plan["motion"]
    lines = []
    if mesh := route.get("unload_mesh"):
        lines.append((f"Անջատել «{mesh['profile']}» ցանցը՝ պահպանելով պրոֆիլը։" if hy else
                      f"Unload the active mesh “{mesh['profile']}” while stationary. Keep the saved profile."))
    if not route["waypoints"]:
        lines.append("Առանց շարժման։" if hy else "No movement.")
    elif motion.get("preset") == "home":
        lines.append("Վերադարձ տուն" if hy else "Return to the lab home position.")
    elif motion["frame"] in ("pump_absolute", "raman_absolute"):
        label = "Raman" if motion["frame"] == "raman_absolute" else f"Pump {motion['channel']}"
        lines.append(f"{label} · X{motion['axes']['x']:g} Y{motion['axes']['y']:g} mm")
    def xyz(point):
        return " / ".join(f"{n:.9g}" for n in point)
    points = [xyz(route["start"])]
    for point, speed in zip(route["waypoints"], route["speeds_mm_s"], strict=True):
        points.append(f"{xyz(point)} ({speed:.9g} mm/s)")
    lines.append(("Տպիչ" if hy else "Printer") + " XYZ (mm) " + " → ".join(points))
    lines.append("Առանց դոզավորման։" if hy else "No dispensing.")
    return "\n".join(lines)


def latest_raw_pair(store):
    def raw(run):
        if run.get("chat_deleted") or run["status"] != "completed" or run["protocol"] not in (
                "capture_camera_pair", "custom_cycle"):
            return None
        return next((o for o in reversed(run["observations"]) if o.get("capture_id") and o.get("images")
                    and (run["protocol"] == "capture_camera_pair" or o.get("registered") is False)), None)

    run = store.find(raw)
    if not run:
        raise ValueError("No completed raw camera pair is saved. Use camera_view with source=fresh.")
    return run, raw(run)


def camera_analysis(runner, run_id, capture_id, detect):
    if detect == "markers":
        evidence, images = _read_raw_pair(runner, run_id, capture_id)
        registration = register_target_pair(images, evidence["camera_ids"], target_profile_path(runner.root))
        return {"anchors": registration["anchors"]}, None
    measurement, overlay = measure_saved_targets(
        runner, run_id, capture_id, None, [] if detect == "glass" else None)
    summary = {"glass_center_xy_mm": measurement["glass_center_xy"],
               "targets_xy_mm": measurement["targets_xy_mm"]}
    if detect == "droplets":
        summary["drops"] = [{key: value for key, value in item.items()
                             if key in ("id", "status", "bed_xy_mm", "view_centers_xy_mm",
                                        "view_difference_mm", "review_reason")}
                            for item in measurement["drops"]]
    return summary, overlay
