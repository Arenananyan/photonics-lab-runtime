"""Pump power must be physically isolated for the entire printer-only session."""

import os


def configured(mode):
    if mode != "hardware":
        return False
    flag = os.getenv("LAB_PRINTER_ONLY", "0")
    if flag not in ("0", "1"):
        raise ValueError("LAB_PRINTER_ONLY must be 0 or 1.")
    if flag == "0":
        return False
    if (os.getenv("LAB_PUMP_PORT") or os.getenv("LAB_ALLOW_DISPENSE") != "0"
            or os.getenv("LAB_ALLOW_MANUAL_PUMP") != "0"):
        raise ValueError("Printer-only operation requires an unset LAB_PUMP_PORT and both pump permissions set to 0.")
    return True


def check_request(purpose, *, motion=None, steps=None, settings=None):
    """Only ordinary positioning actions may use the isolated printer."""
    if settings is not None:
        raise ValueError("Pump settings are unavailable in printer-only mode.")
    if purpose == "custom_cycle" and steps and all(
        step["action"] == "home" or (step["action"] in ("move", "path", "circle") and step.get("tool") in ("nozzle", "raman"))
        for step in steps
    ):
        return
    if purpose == "manual_move" and (motion or {}).get("frame") in ("absolute", "relative", "raman_absolute"):
        return
    raise ValueError("Printer-only mode supports nozzle and Raman positioning and home. Pump commands are disabled.")


def check_route_options(steps, settings, *, without_nano=False, return_home=True):
    """Only dry positioning may opt into isolation or finish at the last point."""
    if type(without_nano) is not bool or type(return_home) is not bool:
        raise ValueError("Specify Boolean isolation and return-home options.")
    if without_nano or not return_home:
        check_request("custom_cycle", steps=steps, settings=settings)
    if not return_home and steps[-1]["action"] == "home":
        raise ValueError("Remove the final home step or enable return_home.")


def check_plan(plan, session):
    """Bind approval to this startup and keep old, Nano-backed plans separate."""
    if session is None:
        if "printer_only" in plan or "printer_session" in plan:
            raise ValueError("Printer-only session ended. Prepare a fresh preview.")
        return
    if plan.get("printer_only") is not True or plan.get("printer_session") != session:
        raise ValueError("Printer-only session changed. Prepare a fresh preview.")
    check_request(plan["purpose"], motion=plan.get("motion"), steps=plan.get("steps"),
                  settings=plan.get("droplet_settings"))
    if (plan.get("dose") is not None or not plan.get("routes")
            or any("dose_after_arrival" in leg or "spectrum_after_arrival" in leg
                   or "capture_after_arrival" in leg or leg.get("action") not in (None, "lift", "move", "path", "circle", "home")
                   for leg in plan["routes"])):
        raise ValueError("Printer-only routes may contain positioning only.")


def standalone(plan):
    """Explicit motion-only request. Never infer isolation from a communication failure."""
    if plan.get("purpose") == "custom_cycle":
        return plan.get("without_nano") is True
    return plan.get("purpose") == "manual_move" and (plan.get("motion") or {}).get("without_nano") is True


def session_for(owner, plan):
    if getattr(owner, "printer_only", False) is True:
        return owner.printer_session
    if standalone(plan):
        session = getattr(owner, "standalone_session", None)
        if not isinstance(session, str) or not session:
            raise ValueError("Printer-only session is unavailable.")
        return session
    return None


def require_no_pump_session(owner):
    """Check ownership under nano.lock without probing USB or opening a port.

    A connected USB cable says nothing about motor power. The operator confirms
    physical power isolation separately in the approval for this exact route.
    """
    # The desk can leave a closed pyserial object behind after releasing control.
    port = owner.nano.port
    has_session = port is not None and getattr(port, "is_open", None) is not False
    if owner.desk_reserved or has_session or owner.nano.interrupt is not None:
        raise ValueError("Printer-only movement cannot share a Nano session, active pump or instrument desk.")
