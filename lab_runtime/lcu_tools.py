"""Operator handoff, receive-only VISA checks and approval-scoped simulations."""

import asyncio
import json
from typing import Annotated

from fastmcp import Context
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from mcp_types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from pydantic import Field

from .api import READ_ONLY, laser_blocked
from .camera_targets import CaptureID
from .connections import Language
from .cycle import LaserExposure, SpectrumSettings
from .hardware import lcu
from .hardware.laser import SIM_CONTROLLER, PortName
from . import lcu_replay
from .lcu_controls import Controls, PanelSamples, rehearse, score_signals, simulate_signals
from .lcu_sequence import LcuSequence, LossScan, PeakTarget, Powers
from .runner import reserves_equipment


def register_lcu_tools(mcp, service, stationary_spectrum):
    runner = service.runner

    @mcp.tool(annotations=READ_ONLY, title="Simulate signals from virtual LCU controls")
    def simulate_lcu_signals(samples: PanelSamples, capture_id: lcu_replay.CaptureName | None = None) -> dict:
        """Model LCU signals offline from virtual toggle and slider positions. No port, detector, run or GUI.
        Supply ordered samples with at_ms, toggle (on/off) and slider_index (25–255 raw display units).
        Optional capture_id scores the predictions against one saved Compare log, one sample per read.
        The model cannot infer physical power, emission or controller commands."""
        result = simulate_signals(samples)
        result["service_mode"] = runner.mode
        if capture_id is not None:
            name, capture = lcu_replay.load_capture(runner.root, capture_id)
            result["comparison"] = {"capture_id": name, **score_signals(result, capture)}
        return result

    @mcp.tool(annotations=READ_ONLY, title="Simulate a saved virtual COM laser trace")
    def simulate_lcu_capture(
        capture_id: lcu_replay.CaptureName | None = None,
        through_read: lcu_replay.ReadNumber | None = None,
        include_events: bool = False,
    ) -> ToolResult:
        """Simulate on/off and level changes from a saved LCU virtual COM comparison, in memory only.
        Default to the latest Compare log, or choose its ID without .txt. through_read stops after that
        Windows read to model a disconnect. include_events returns ordered label changes. The first uniform
        reply models off. Labels have no power units. Never opens a port or verifies real laser commands."""
        name, capture = lcu_replay.load_capture(runner.root, capture_id)
        trace = lcu_replay.simulate(capture, through_read)
        graphic = lcu_replay.plot(trace)
        summary = {**trace, "capture_id": name, "service_mode": runner.mode}
        # Keep large or noisy logs bounded while plotting the full selected range.
        summary["intervals"] = trace["intervals"][:32]
        summary["intervals_omitted"] = len(trace["intervals"]) - len(summary["intervals"])
        events = summary.pop("events")
        if include_events:
            summary["events"] = events[:100]
            summary["events_omitted"] = max(0, len(events) - 100)
        return ToolResult(content=[json.dumps(summary), Image(data=graphic, format="png")],
                          structured_content=summary)

    @mcp.tool(annotations=READ_ONLY, title="Rehearse laser on, off and power changes offline")
    def rehearse_lcu_controls(steps: Controls) -> dict:
        """Rehearse laser on, off and power changes offline. No live commands, device checks or run.
        Use ordered set_power (power_pct, whole 10–100), on (duration_ms), off actions in one call.
        Start with power unset. Set power while off and explicitly end each interval with off.
        To model USB loss during the final interval use disconnect in place of the last off. Output remains unknown.
        Never call this for a physical shutdown or use virtual replies as controller feedback."""
        result = rehearse(steps)
        result["service_mode"] = runner.mode
        if runner.mode != "simulation":
            result.pop("simulation_preview", None)
        return result

    @mcp.tool(annotations=READ_ONLY, title="Check IPS LCU software and laser USB evidence")
    def lcu_status(port: PortName | None = None) -> dict:
        """Check IPS LCU, reference source fingerprints, USB loss behavior, NI-VISA and GUI readiness.
        Never opens COM, runs an installer, probes the detector or verifies emission. Use raman_status for AvaSpec."""
        result = lcu.report(runner, port)
        if runner.mode == "simulation":
            active = runner.store.find(lambda r: "lcu_sequence" in r and reserves_equipment(r))
            if active:
                state = runner.devices.call("laser_status", {})
                result["simulation"] = {
                    "run_id": active["id"], "revision": active["revision"], "status": active["status"],
                    "readings_completed": len(active["observations"]), "emission": state["emission"],
                    "active_exposure": state["active_exposure"],
                }
        return result

    @mcp.tool(annotations=READ_ONLY, title="Find the saved laser adapter through NI-VISA")
    def lcu_visa_status() -> dict:
        """Find the saved IPS adapter's current Windows COM port and matching NI-VISA alias.
        Never opens a serial session, launches LCU or sends commands. A match cannot establish beam state."""
        return runner.devices.call("lcu_visa", {"action": "status", "follow_adapter": True})

    def diagnostic(follow_adapter, action, ticket=None):
        args = {"action": action, "ticket": ticket, "follow_adapter": follow_adapter}
        if action == "cancel":
            return runner.devices.call("lcu_visa", args)
        with runner.store.lock:
            runner.require_idle_lab(camera=False)
            return runner.devices.call("lcu_visa", args)

    async def receive_once(ctx, follow_adapter):
        prefix = "isolated_lcu_adapter_" if follow_adapter else "isolated_lcu_com10_"
        modern = ctx._is_modern_protocol()
        replies = (ctx.input_responses or {}) if modern else {}
        if replies:
            keys = [k for k in replies if k.startswith(prefix)]
            if len(keys) != 1:
                return {"status": "approval_missing", "serial_port_opened": False}
            key = keys[0]
            ticket = key[len(prefix):]
            reply = replies[key]
            accepted = (isinstance(reply, ElicitResult) and reply.action == "accept"
                        and (reply.content or {}).get("value") is True)
        else:
            request = await asyncio.to_thread(diagnostic, follow_adapter, "prepare")
            if request["status"] != "awaiting_confirmation":
                return request
            ticket = request["ticket"]
            port = request["port"]
            message = (f"Allow one receive-only test on {port} ({request['visa_resource']})? "
                       "A serial open can reset the controller or change control lines. "
                       f"A trained operator must verify in NI MAX that this resource is bound to {port}, "
                       "close LCU, and confirm laser power is physically isolated so USB activity cannot cause "
                       "emission. If uncertain, decline. Wait up to 1.5 seconds for data, then close. "
                       "No device commands will be sent. This approval expires in 90 seconds.")
            title = f"I verified the {port} mapping and physical isolation and approve one receive test"
            if modern:
                schema = {"type": "object", "properties": {"value": {"type": "boolean", "title": title}},
                          "required": ["value"]}
                return InputRequiredResult(input_requests={prefix + ticket: ElicitRequest(
                    params=ElicitRequestFormParams(message=message, requested_schema=schema))})
            try:
                reply = await ctx.elicit(message, response_type=bool, response_title=title)
                accepted = reply.action == "accept" and reply.data is True
            except Exception:
                accepted = False
        if not accepted:
            return await asyncio.to_thread(diagnostic, follow_adapter, "cancel", ticket)
        try:
            return await asyncio.to_thread(diagnostic, follow_adapter, "receive", ticket)
        except Exception:
            await asyncio.to_thread(diagnostic, follow_adapter, "cancel", ticket)
            raise

    @mcp.tool(title="Connect once to the isolated laser adapter through NI-VISA")
    async def connect_lcu(ctx: Context) -> dict | InputRequiredResult:
        """Only on explicit request. Locate the saved laser adapter at its current Windows COM port.
        After operator confirmation of power isolation and NI MAX binding, open an exclusive receive-only
        session, listen up to 1.5 s for at most 64 bytes, then close it. No LCU GUI or device commands.
        A heartbeat cannot verify firmware, interlock, power or emission. Use lcu_visa_status for discovery."""
        return await receive_once(ctx, True)

    @mcp.tool(title="Listen once on isolated LCU COM10 through NI-VISA")
    async def read_lcu_visa(ctx: Context) -> dict | InputRequiredResult:
        """Legacy one-shot receive diagnostic pinned to COM10. Never follow another port.
        Requires explicit request, idle lab and operator confirmation of physical power isolation.
        Use connect_lcu for the saved adapter's current port. No transmission or laser operation."""
        return await receive_once(ctx, False)

    @mcp.tool(title="Preview a stationary LCU power sequence in simulation")
    def preview_lcu_sequence(
        powers_pct: Powers,
        integration_ms: Annotated[float, Field(strict=True, ge=0.01, le=60000, allow_inf_nan=False)],
        averages: Annotated[int, Field(strict=True, ge=1, le=100)] = 1,
        stop_at_counts: PeakTarget | None = None,
        language: Language = "en",
        simulate_usb_loss_at_scan: LossScan | None = None,
    ) -> dict:
        """Review simulated 785 nm laser on/off and power changes with one approve_revision.
        Use 1–100 ordered relative PWM percentages (whole 10–100). Each setting applies while off,
        then one simulated spectrum, then off. Stop on saturation or an optional peak-count target.
        Optionally simulate USB loss during one numbered scan, discard that reading and stop with unknown output.
        No motion. Physical control is blocked before reservation or discovery. Never substitute a capture."""
        if runner.mode != "simulation":
            return {**laser_blocked(runner.mode), **lcu.control_limits()}
        sequence = LcuSequence(powers_pct=powers_pct, stop_at_counts=stop_at_counts,
                               simulate_usb_loss_at_scan=simulate_usb_loss_at_scan)
        settings = SpectrumSettings(
            integration_ms=integration_ms, averages=averages, excitation_nm=785,
            laser=LaserExposure(controller_id=SIM_CONTROLLER, power_pct=sequence.powers_pct[0]),
        )
        return stationary_spectrum(settings, language, lcu_sequence=sequence)

    @mcp.tool(title="Stop an approved simulated LCU power sequence")
    def stop_lcu_sequence(run_id: CaptureID, revision: Annotated[int, Field(strict=True, ge=1)]) -> dict:
        """Stop just the named running or paused LCU simulation, including between readings.
        This cannot turn off a physical laser. A local operator must verify physical shutdown."""
        if runner.mode != "simulation":
            return {**laser_blocked(runner.mode), "stop_requested": False, "emission": "unknown",
                    "message": "No laser command sent. Have a trained operator verify shutdown locally."}
        with runner.store.lock:
            run = runner.store.get(run_id)
            if (run["mode"] != "simulation" or "lcu_sequence" not in (run.get("plan") or {})
                    or not run["approved_revision"] == run["revision"] == revision
                    or run["status"] not in ("running", "paused") or run.get("uncertain")):
                raise ValueError("Select the exact active, approved LCU simulation revision.")
            stopped = runner.control("stop", run_id)
        return {"mode": "simulation", "run_id": run_id, "revision": revision, "stop_requested": True,
                "status": stopped["status"], "hardware_control_available": False,
                "emission": runner.devices.call("laser_status", {})["emission"]}

    @mcp.tool(title="Open the locally authorized IPS LCU window")
    async def open_lcu(ctx: Context) -> dict | InputRequiredResult:
        """Only on explicit operator request. Open the verified local Windows GUI once, with no arguments.
        Requires an idle service, local opt-in and in-person shutdown confirmation. No connect, toggle or power setting."""
        if runner.mode != "hardware" or not lcu.inventory()["launch_configured"]:
            return {"status": "blocked", "next": "Check lcu_status. The local operator must authorize the installed GUI."}
        with runner.store.lock:
            runner.require_idle_lab(camera=False)
        message = ("Open the IPS LCU window on the lab PC only. A trained local operator must confirm "
                   "the controller is physically off and the laser cannot emit. No connection or command will be sent.")
        title = "I verified shutdown locally and request the LCU window"
        key = "open_verified_ips_lcu"
        if ctx._is_modern_protocol():
            reply = (ctx.input_responses or {}).get(key)
            if reply is None:
                schema = {"type": "object", "properties": {"value": {"type": "boolean", "title": title}},
                          "required": ["value"]}
                return InputRequiredResult(input_requests={key: ElicitRequest(params=ElicitRequestFormParams(
                    message=message, requested_schema=schema))})
            accepted = (isinstance(reply, ElicitResult) and reply.action == "accept"
                        and (reply.content or {}).get("value") is True)
        else:
            try:
                reply = await ctx.elicit(message, response_type=bool, response_title=title)
                accepted = reply.action == "accept" and reply.data is True
            except Exception:
                accepted = False
        if not accepted:
            return {"status": "cancelled"}
        with runner.store.lock:
            runner.require_idle_lab(camera=False)
            return lcu.open_gui(runner.mode)
