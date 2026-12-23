"""Local laser-off attestation for an entire signed hardware route."""

import hashlib

from pydantic import ConfigDict, Field, StrictBool, create_model


def required(plan, mode):
    # A closed path can end at its start. A stationary mesh unload has no waypoints.
    return bool(plan and (mode == "hardware" or plan.get("mode") == "hardware")
                and any(leg.get("waypoints") != [] for leg in plan.get("routes", [])))


def prompt(language):
    if language == "hy":
        return ("Տեղում ստուգեք, որ լազերային ճառագայթումն անջատված է։ Պահեք այն անջատված ամբողջ "
                "ուղու ընթացքում՝ ներառյալ վերադարձը։ MCP-ն չի կարող ստուգել կամ անջատել ճառագայթումը։")
    return ("Verify locally that laser emission is off. Keep it off for the entire route, including any return. "
            "MCP cannot verify or switch off the beam.")


def resume_note(run):
    hy = run["language"] == "hy"
    message = "Կատարված քայլերը չեն կրկնվի։" if hy else "Completed steps will not repeat."
    if "cycle_index" not in run:
        return ("Շարունակել պահված քայլից։ " if hy else "Resume from the saved step. ") + message
    index = run["cycle_index"]
    routes = run["plan"]["routes"]
    xyz = " / ".join(f"{v:g}" for v in routes[index]["end"])
    label = "Շարունակել ուղու հատվածից" if hy else "Resume at route leg"
    return f"{label} {index + 1}/{len(routes)} · XYZ {xyz} mm. {message}"


def form(language, approval_title):
    title = ("Տեղում ստուգել եմ, որ լազերն անջատված է կամ տեղադրված չէ։ Այն անջատված կմնա ամբողջ ուղու ընթացքում։"
             if language == "hy" else
             "I checked locally that the laser is off or absent. I will keep it off for this entire route.")
    return create_model(
        "MotionApproval", __config__=ConfigDict(extra="forbid"),
        laser_off=(StrictBool, Field(title=title)),
        value=(StrictBool, Field(title=approval_title)),
    )


def request_key(run, session):
    """A previous form, including one from before a pause or restart, cannot authorize a new move."""
    plan = run["plan"]
    if not plan.get("device_proof") or plan.get("device_run_id") != run["id"]:
        raise ValueError("Missing signed motion preview. Request a new route.")
    identity = (run["id"], str(run["revision"]), plan["device_proof"], session, run.get("motion_review_nonce", ""))
    return "approve_motion_" + hashlib.sha256("|".join(identity).encode()).hexdigest()[:32]


def has_confirmation(run, session):
    """Check the operator record only. We have no independent emission feedback."""
    record = run.get("laser_off_review") or {}
    return (isinstance(record, dict) and record.get("operator_reports_emission_off") is True
            and record.get("emission_readback") is False
            and record.get("revision") == run.get("approved_revision") == run["revision"]
            and record.get("device_proof") == run["plan"].get("device_proof")
            and record.get("request_key") == request_key(run, session))
