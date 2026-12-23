"""The lab's 785 nm procedure. No I/O to a detector, controller, pump or stage here."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from . import spectra
from .cycle import Step, XY
from .hardware.lcu import feedback_limits
from .lcu_sequence import LcuSequence, Power, next_leg
from .raman_focus import Height, Label

_GUIDE = json.loads(Path(__file__).with_name("raman_785.json").read_text(encoding="utf-8"))
VERSION = _GUIDE["version"]
DIGEST = hashlib.sha256(json.dumps(_GUIDE, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
ORDER = [item["id"] for item in _GUIDE["steps"]]
SETTLING_SCANS = 3  # Lab SOP §5 says several. Show the exact count before any acquisition.


class PowerCloseout(Step):
    """A blank setting preserves the observation but excludes it from automatic comparison."""
    value: bool = Field(title="I verified emission off locally and confirm this observation")
    observed_power_pct: str = Field(default="", title="Observed relative setting (%) during scan, blank if unknown",
                                    max_length=3, pattern=r"^(?:[1-9][0-9]|100)?$")


class FocusPoint(Step):
    """One locally supervised stationary measurement. All fields are evidence, never control inputs."""

    name: Label
    target_xy: XY = Field(description="Object XY on the bed in mm, before the Raman tool offset.")
    z_mm: Height = Field(description="Verified absolute printer Z at this point in mm, never lens spacing.")
    lcu_slider: int | None = Field(default=None, ge=25, le=255, description="Operator-reported raw slider index.")
    requested_power_pct: Power | None = Field(
        default=None, description="Operator-selected relative power for review. Never a device command or readback.")

    @model_validator(mode="after")
    def one_power_unit(self):
        if (self.lcu_slider is None) == (self.requested_power_pct is None):
            raise ValueError("Specify either a raw lcu_slider reading or requested_power_pct. Never convert between them.")
        return self


class RamanRequest(Step):
    """Stationary 785 nm detector protocol, supervised locally. Never a laser command."""

    role: Literal["dark", "sample"]
    holder: Literal["stage", "cuvette"]
    working_distance_mm: Literal[4.5, 9] = Field(description="Fitted lens working distance, never printer Z.")
    dark_run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$",
                                   description="For a sample, the exact reviewed, shielded dark run from this setup.")
    focus_point: FocusPoint | None = None

    @model_validator(mode="after")
    def check_reference(self):
        if (self.role == "sample") != (self.dark_run_id is not None):
            raise ValueError("Only a sample requires a dark_run_id. Preview a shielded dark first.")
        if self.focus_point and (self.role != "sample" or self.holder != "stage"):
            raise ValueError("Only a stationary stage sample can record a focus point.")
        return self


def procedure(language="en"):
    return {
        "version": VERSION, "sha256": DIGEST, "nominal_excitation_nm": 785,
        "hardware_laser_control": False, "emission_readback": False,
        "lcu": {"check": "lcu_status", "reference": "IPS LCU Operations Manual, pp. 3-5, 7-8 and IPS Probe LCU source",
                **feedback_limits(),
                "usb_loss": "The last output can persist while the controller remains powered. "
                            "USB loss, silence and a heartbeat cannot establish beam-off for movement.",
                "visa": "lcu_visa_status follows the saved USB adapter. connect_lcu is a separate power-isolated "
                        "receive diagnostic. Never use it to verify emission, power or interlocks.",
                "simulation": "preview_lcu_sequence → approve_revision → run_status. "
                              "stop_lcu_sequence cancels only that simulation.",
                "operator": "Laser Online reports communication only. A slider reading is neither voltage "
                            "nor measured optical power. Only the trained operator manages illumination.",
                "focus": "Use plan_raman_focus separately per object. Ask for starting power and allowed alternatives. "
                         "Use requested_power_pct for an operator-selected percent or lcu_slider for a raw reading. "
                         "Report the actual relative setting separately with finish_raman_measurement. "
                         "A camera estimate never authorizes travel."},
        "sources": _GUIDE["sources"],
        "steps": [{"number": i, "id": item["id"], "owner": item["owner"],
                   "instruction": item[language], "sources": item["refs"]}
                  for i, item in enumerate(_GUIDE["steps"], 1)],
        "workflow": {
            "dark": "preview_spectrum(raman={role: dark, holder, working_distance_mm}, integration_ms, averages)",
            "review": "approve_revision → run_status → read_spectrum",
            "sample": "preview_spectrum(raman={role: sample, holder, working_distance_mm, dark_run_id}, integration_ms, averages)",
            "after_sample": "approve_revision → run_status → read_spectrum → finish_raman_measurement (hardware)",
            "raw": "preview_spectrum without raman = raw detector only. Never a dark or an illuminated sample.",
        },
    }


def required(plan):
    return bool(plan and (plan.get("purpose") == "spectrum" or plan.get("focus")
                          or any(r.get("spectrum_after_arrival") for r in plan.get("routes", []))))


def attach(plan, setup=None):
    """Sign the procedure, its order and the actual detector work with the device plan."""
    if not required(plan):
        return
    settings = plan.get("settings", {})
    role = "raw"
    if plan.get("focus") or settings.get("laser") or any(
        (r.get("spectrum_after_arrival") or {}).get("laser") for r in plan.get("routes", [])
    ):
        role = "simulation"
    if setup is not None:
        if role != "raw" or plan["purpose"] != "spectrum" or settings.get("excitation_nm") != 785:
            raise ValueError("The 785 nm SOP requires a stationary detector preview without laser commands.")
        RamanRequest.model_validate({k: v for k, v in setup.items() if k != "reference"})
        role = setup["role"]
        if ("reference" in setup) != (role == "sample"):
            raise ValueError("A sample needs the exact dark record and its digest.")
    plan["raman_sop"] = {
        "version": VERSION, "sha256": DIGEST, "order": list(ORDER), "role": role,
        "settling_scans": SETTLING_SCANS if role == "dark" else 0,
        **(setup or {}),
    }


def check_version(plan):
    if required(plan):
        sop = plan.get("raman_sop") or {}
        if (sop.get("version") != VERSION or sop.get("sha256") != DIGEST or sop.get("order") != ORDER
                or sop.get("settling_scans") != (SETTLING_SCANS if sop.get("role") == "dark" else 0)):
            raise ValueError("The Raman procedure changed or is missing. Request a fresh preview.")


def approved(run):
    plan = run.get("plan") or {}
    approval = run.get("raman_review") or {}
    return (approval.get("revision") == run.get("approved_revision") == run["revision"]
            and approval.get("device_proof") == plan.get("device_proof")
            and approval.get("sha256") == DIGEST
            and (run["mode"] == "simulation" or approval.get("operator_confirmed") is True))


def reference(runner, setup, settings):
    """Verify journal and actual raw bytes, both before reservation and again before use."""
    try:
        run = runner.store.get(setup["dark_run_id"])
    except KeyError:
        raise ValueError("Unknown dark run. Preview a shielded dark first.") from None
    plan = run.get("plan") or {}
    dark = plan.get("raman_sop") or {}
    if (run["mode"] != runner.mode or run["status"] != "completed" or run.get("uncertain")
            or run.get("ticket") or run["protocol"] != "spectrum" or dark.get("role") != "dark"
            or not approved(run) or len(run["observations"]) != 1):
        raise ValueError("Use a completed, approved shielded dark from this mode, never a raw background.")
    check_version(plan)
    if run.get("raman_session_ended"):
        raise ValueError("That session has ended. Start with a fresh shielded dark.")
    record, columns = spectra.read_record(runner.root, run)
    if (record.get("raman_role") != "dark" or record.get("synthetic") != (runner.mode == "simulation")
            or record.get("saturated_pixels") != 0 or any(columns["saturated"])
            or record.get("dark_check", {}).get("settling_scans") != SETTLING_SCANS
            or record["settings"] != plan["settings"]):
        raise ValueError("Missing, saturated or invalid dark reference. Review settings and acquire a new dark.")
    if (any(setup[k] != dark[k] for k in ("holder", "working_distance_mm"))
            or any(settings.get(k) != record["settings"].get(k)
                   for k in ("integration_ms", "averages", "excitation_nm", "serial"))):
        raise ValueError("Detector, integration, averaging, wavelength and optical setup must match. Take a new dark.")

    # A return to the old integration time must not resurrect an obsolete reference.
    def boundary(item):
        if item["id"] == run["id"]:
            return True
        for obs in item.get("observations", []):
            previous = obs.get("settings", {})
            if (obs.get("kind") == "spectrum" and previous.get("serial") == settings["serial"]
                    and (obs.get("raman_role") == "dark"
                         or any(previous.get(k) != settings[k] for k in ("integration_ms", "averages")))):
                return True
        return False

    if runner.store.find(boundary)["id"] != run["id"]:
        raise ValueError("The detector settings changed or a later dark was taken. Review the current dark.")
    bound = {"spectrum_id": record["spectrum_id"], "sha256": record["sha256"],
             "captured_at": record["captured_at"], "revision": run["revision"]}
    if "reference" in setup and bound != setup["reference"]:
        raise ValueError("The dark reference differs from the reviewed one.")
    return bound, columns


def needs_shutdown_check(run):
    """An interrupted supervised sample can have no spectrum ID to close out."""
    sop = (run.get("plan") or {}).get("raman_sop") or {}
    return (run.get("mode") == "hardware" and run.get("protocol") == "spectrum" and sop.get("role") == "sample"
            and run.get("approved_revision") is not None and not run.get("raman_closeout")
            and not run.get("raman_interruption_closeout"))


def pending_closeout(run, revision):
    if (run.get("stage") != "raman_closeout" or run["status"] != "question" or run["mode"] != "hardware"
            or run.get("ticket") or run.get("uncertain") or run["approved_revision"] != revision
            or run["revision"] != revision or run.get("raman_closeout")
            or run["plan"]["raman_sop"]["role"] != "sample"):
        raise ValueError("Select the exact stationary hardware sample awaiting its operator check.")
    return run["observations"][-1]["spectrum_id"]


def finish(runner, rid, revision, spectrum_id, illumination, end_session, observed_power_pct=None):
    """Record the local operator's report only. This path cannot dispatch a device action."""
    with runner.store.tx():
        run = runner.store.get(rid)
        if pending_closeout(run, revision) != spectrum_id:
            raise ValueError("The measurement changed. Review the current result.")
        report = {"revision": revision, "spectrum_id": spectrum_id, "at": runner.clock(),
                  "operator_reports_emission_off": True, "illumination_during_scan": illumination,
                  "end_session": end_session, "emission_readback": False}
        point = run["plan"]["raman_sop"].get("focus_point") or {}
        requested = point.get("requested_power_pct")
        if observed_power_pct is not None and (requested is None or illumination != "observed"
                                               or type(observed_power_pct) is not int
                                               or not 10 <= observed_power_pct <= 100):
            raise ValueError("Only report a verified relative setting for an observed percentage-based sample.")
        if requested is not None:
            report.update(requested_power_pct=requested, observed_power_pct=observed_power_pct,
                          power_readback=False, power_confirmed=observed_power_pct == requested)
        if end_session:
            dark = runner.store.get(run["plan"]["raman_sop"]["dark_run_id"])
            dark["raman_session_ended"] = {"sample_run_id": rid, "at": report["at"]}
            runner.save(dark, "raman_session_ended", dark["raman_session_ended"])
        run.update(status="completed", stage="raman_finished", question=None, raman_closeout=report)
        run["report"]["operator_report"] = report
        if illumination != "observed":
            run["report"]["summary"] = "Detector data only. Sample illumination was absent or unconfirmed."
        elif report.get("power_confirmed") is False:
            run["report"]["summary"] = "Recorded spectrum. Power missing or different from review. Exclude from focus search."
        runner.save(run, "raman_operator_closeout", report)
    return progress(run)


def prepare(runner, request, settings):
    setup = RamanRequest.model_validate(request).model_dump(exclude_none=True)
    if settings.get("laser") or settings.get("excitation_nm") != 785:
        raise ValueError("Use nominal 785 nm and no laser command for the supervised detector procedure.")
    if setup["role"] == "sample":
        if not settings.get("serial"):
            # Bind the dark's detector explicitly. Device discovery must still find that exact serial.
            try:
                source = runner.store.get(setup["dark_run_id"])
            except KeyError:
                raise ValueError("Unknown dark run. Preview a shielded dark first.") from None
            settings["serial"] = (source.get("plan") or {}).get("settings", {}).get("serial")
        setup["reference"], _ = reference(runner, setup, settings)
    return setup


def check_before_run(runner, run):
    plan = run.get("plan") or {}
    check_version(plan)
    sop = plan.get("raman_sop") or {}
    if "lcu_sequence" in run or "lcu_sequence" in plan:
        if (run["mode"] != "simulation" or plan.get("mode") != "simulation"
                or run["protocol"] != "spectrum" or sop.get("role") != "simulation"
                or plan.get("lcu_sequence") != run.get("lcu_sequence") or "lcu_sequence" not in plan):
            raise ValueError("LCU sequences require their original stationary simulation preview.")
        LcuSequence.bind(runner.mode, plan["settings"], plan["lcu_sequence"])
        next_leg(run)
    if sop.get("role") == "sample":
        reference(runner, sop, plan["settings"])


def review(plan, language):
    """Only present the checks relevant to the reviewed operation. Full instructions are always available."""
    sop = plan["raman_sop"]
    role = sop["role"]
    hy = language == "hy"
    lines = [f"Raman SOP {sop['version']} · {role} · get_raman_sop"]
    if role in ("dark", "sample"):
        lines.append(f"{sop['holder']} · {sop['working_distance_mm']:g} mm "
                     + ("աշխատանքային հեռավորություն (ոչ Z)" if hy else "lens working distance (independent of Z)"))
    if plan["mode"] == "simulation":
        lines.append("Միայն սիմուլյացիա։ Ֆիզիկական ստուգումներ չեն կատարվում։" if hy else
                     "Simulation only. No physical checks or emission.")
    elif role in ("dark", "sample"):
        lines.append(
            "Հաստատեք մասնագետի ներկայությունը, 785 նմ ակնոցը, տարածքի և դռների պաշտպանությունը, միացումները, "
            "կայուն ջերմաստիճանը և 20–30 րոպե տաքացումը առանց ճառագայթման։" if hy else
            "Confirm trained operator, 785 nm eyewear, protected area and beam, working door and system interlocks, "
            "probe and detector connections, temperature stability and 20–30 min key-only warm-up with emission off."
        )
    if role == "dark":
        duration = (1 + sop["settling_scans"]) * plan["settings"]["integration_ms"] * plan["settings"]["averages"]
        lines.append(
            ("Հաստատեք անջատված ճառագայթումը և լուսամեկուսացումը։ 3 նախնական ընթերցում → 1 մութ ֆոն → "
             "ստուգեք հագեցումն ու տարբերությունը։ Ընդհանուր ինտեգրում՝ " if hy else
             "Confirm emission off and ambient light excluded throughout. 3 settling readings → 1 saved dark → "
             "inspect saturation and residual before sampling. Total integration ") + f"{duration:g} ms."
        )
    elif role == "sample":
        lines.append(f"Dark {sop['dark_run_id']} · {sop['reference']['spectrum_id']}")
        if point := sop.get("focus_point"):
            xyz = plan["laser_pose"]["capture_pose"]
            if point.get("requested_power_pct") is not None:
                pct = point["requested_power_pct"]
                power = (f"Ընտրված հզորությունը՝ {pct}%։ Հաստատեք փաստացի արժեքը չափումից հետո։ Լազերին հրաման չի ուղարկվում։"
                         if hy else f"Requested relative power {pct}%. Confirm the actual setting after the scan. "
                                    "No movement or laser command.")
            else:
                power = f"LCU {point['lcu_slider']} " + ("օպերատորի հաղորդած դիրք, առանց կառավարման" if hy else
                         "operator-reported slider position only. No movement or laser command.")
            lines.append(f"{point['name']} · bed XY {point['target_xy']} · printer XYZ {xyz} mm · {power}")
        lines.append(
            "Հաստատեք մութ ֆոնի ստուգումը, անփոփոխ պայմանները, ֆոկուսը կամ փակ կյուվետապահը և տեղում հսկողությունը։ "
            "Սպասելիս ճառագայթումն անջատված է։ Մեկ անշարժ գրանցում → անջատել ճառագայթումը → ստուգել և պահել տվյալները։" if hy else
            "Confirm reviewed stable dark, unchanged conditions, verified focus and clearance or closed holder, "
            "and a trained operator managing illumination at a verified setting. Keep emission off while waiting. "
            "One stationary reading → operator verifies emission off → check saturation, subtract dark and save."
        )
        if plan["mode"] == "hardware":
            lines.append("Ծրագիրը չի անջատում լազերը։ Հաստատեք անջատումը finish_raman_measurement-ով։" if hy else
                         "Software stop cannot disable the laser. Confirm local shutdown with finish_raman_measurement.")
    elif role == "raw":
        lines.append("Հում տվյալներ։ Հաստատեք, որ ճառագայթումը կմնա անջատված ամբողջ ընթացքում։ "
                     "Սա մութ ֆոն կամ լուսավորված նմուշ չէ։" if hy else
                     "Raw detector data only. Confirm laser emission will remain off for the entire run, including "
                     "all motion. Ineligible as a shielded dark or illuminated sample.")
    else:
        lines.append("Սիմուլյացիայի նախադիտում։" if hy else "Simulated exposure sequence only.")
    return "\n".join(lines)


def sample_result(runner, plan, record):
    """Retain the raw acquisition even if correction fails. Never retry an exposure."""
    sop = plan["raman_sop"]
    if record["saturated_pixels"]:
        return {"quality": "saturated", "message": "Saturated. Keep raw data, review settings and repeat with a new dark."}
    if sop["role"] == "dark":
        return {"quality": "review_dark", "message": "Review the dark and settling residual before a sample."}
    if sop["role"] != "sample":
        return {"quality": "raw"}
    try:
        _, dark = reference(runner, sop, plan["settings"])
        return {"quality": "review_sample", "dark_run_id": sop["dark_run_id"], "reference": sop["reference"],
                "corrected": spectra.save_corrected(runner.root, plan["device_run_id"], record, dark)}
    except (ValueError, OSError, KeyError) as err:
        return {"quality": "uncorrected", "message": f"Raw data only. Dark subtraction failed. {err}"}


def progress(run):
    plan = run.get("plan") or {}
    sop = plan.get("raman_sop")
    if not sop:
        return {"tracked": False, "message": "No SOP record for this run. Do not infer past checks."}
    scans = [r for r in run["observations"] if r.get("kind") == "spectrum"]
    result = {
        "tracked": True, "version": sop["version"], "role": sop["role"], "run_id": run["id"],
        "status": run["status"], "revision": run["revision"], "recorded_spectra": len(scans),
        "review": run.get("raman_review"), "closeout": run.get("raman_closeout"),
        "emission_readback": False,
    }
    if scans:
        last = scans[-1]
        result["last"] = {k: last[k] for k in ("spectrum_id", "saturated_pixels", "quality", "message",
                                               "dark_check", "dark_run_id", "corrected", "focus_point") if k in last}
    if sop["role"] == "sample" and run["mode"] == "hardware":
        result["illumination_during_scan"] = (run.get("raman_closeout") or {}).get(
            "illumination_during_scan", "unconfirmed")
    if run.get("raman_interruption_closeout"):
        result["interruption_closeout"] = run["raman_interruption_closeout"]
        next_action = "Interrupted scan closed after the operator verified emission off. No spectrum eligible for focus."
    elif run.get("uncertain") and needs_shutdown_check(run):
        next_action = "Verify emission off locally. Use reconcile_interruption to confirm shutdown before release."
    elif run.get("uncertain") or run["status"] in ("blocked", "stopped"):
        next_action = "Stop. Verify local emission off and inspect the setup. Do not automatically retry."
    elif run.get("stage") == "raman_closeout" and run["status"] == "question":
        next_action = "Verify emission off locally now. Review saved data and record the outcome using finish_raman_measurement."
    elif run["status"] == "awaiting_approval":
        next_action = "Resolve blockers." if plan.get("blockers") else "Review this revision and its checks before approve_revision."
    elif run["status"] != "completed":
        next_action = "Check run_status. A software stop cannot disable the physical laser."
    elif run.get("raman_session_ended"):
        next_action = "The session ended. Preview a new shielded dark for another session."
    elif sop["role"] == "dark":
        next_action = ("Do not use a saturated reference. Review settings and preview a new dark." if scans[-1]["saturated_pixels"]
                       else "Inspect read_spectrum and dark_check. For a matching sample supply this dark_run_id.")
    elif run["mode"] == "simulation":
        next_action = "Review the simulated result. No physical measurements or checks were made."
    elif run.get("raman_closeout", {}).get("end_session"):
        next_action = "Session shutdown reported by the operator. Review saved results with read_spectrum."
    else:
        next_action = "Review saved data. At session end verify emission off, key off, detector off and close AvaSoft if used."
    result["next"] = next_action
    return result
