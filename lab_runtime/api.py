"""Two localhost clients of the same experiment service and validation rules."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastmcp import Context, FastMCP
from mcp_types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
)
from pydantic import BaseModel, ConfigDict, Field

from .manual_motion import parse_manual_motion
from .manual_pump import incomplete_pump_command, pump_command
from .runner import TERMINAL, can_delete_chat
from .science import compact

STATIC = Path(__file__).with_name("static")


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


DESK_COMMAND = re.compile(
    r"(?:connect cameras|stop cameras|refresh devices|detect object|measure point|determine|"
    r"move to point [0-9]+ .+|select drop .+|show raman coordinates|preview approach|"
    r"(?:start |run )?(?:cylinder (?:loop|dry run|pump run)|raman positioning)|"
    r"position raman probe|move pump to glass|dispense water drop|run demo|start demo|"
    r"pump [1-4] (?:run .+|off|pulse .+|on)|return without pulse)"
)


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

    def act(self, cmd):
        r = self.runner
        action = cmd.action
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
                        if active and active.get("protocol") == "four_pump_cycle" and active.get("stage") == "dispense":
                            route = active["plan"]["routes"][active["cycle_index"]]
                            dose = route.get("dose_after_arrival") or {}
                        if active and dose.get("channel") == channel:
                            return {"device": r.all_off(), "message": f"Pump {channel} stopped."}
                        if active:
                            return {"message": f"Pump {channel} has no active pulse in this run."}
                        reply = r.devices.call("stop_channel", {"channel": channel})
                        return {"device": reply, "message": f"Pump {channel} stopped."}
            if text in {"four pump cycle", "four-pump cycle", "չորս պոմպերի ցիկլ", "չորս պոմպի ցիկլ"}:
                return self.act(Command(action="four_pump_cycle", language=cmd.language))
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
                return self.act(Command(action="manual_pump", language=cmd.language, **params))
            elif incomplete_pump_command(text):
                raise ValueError("Ընտրիր ալիքը, հզորությունն ու տևողությունը / Choose channel, power and duration. E.g. pump 2 50% 1s")
        if action == "manual_pump":
            if None in (cmd.channel, cmd.power_pct, cmd.seconds) or not cmd.power_pct:
                raise ValueError("Select a pump, nonzero power and duration.")
            goal = f"{'Պոմպ' if cmd.language == 'hy' else 'Pump'} {cmd.channel} · {cmd.power_pct}% · {cmd.seconds:g} s"
            return {"run": r.create(goal, cmd.language, protocol=action,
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
            return {"run": r.create(names[action][cmd.language == "hy"], cmd.language, protocol=action, source_pair=source)}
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
                    run = r.create(cmd.message, cmd.language)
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
                result = self.act(Command(action=selected, language=cmd.language, **params))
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
                    )
                )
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
            return {"run": r.create(cmd.goal, cmd.language, cmd.scenario)}
        if action == "four_pump_cycle":
            goal = "Չորս պոմպերի ցիկլ" if cmd.language == "hy" else "Four-pump cycle"
            return {"run": r.create(goal, cmd.language, protocol=action)}
        if action in ("rehearsal", "capture_pair"):
            goal = (
                "Check the pump-off deposition route."
                if action == "rehearsal"
                else "Capture a registered stereo pair."
            )
            return {"run": r.create(goal, cmd.language, protocol=action)}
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


def experiment_server(service):
    mcp = FastMCP("PhotonicsAI Experiments")

    @mcp.tool
    def lab_status() -> dict:
        """Read registered device capabilities, execution mode and scientist provider."""
        return service.status()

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
    def create_experiment(goal: str, language: Literal["en", "hy"] = "en") -> dict:
        """Prepare a scientific plan or a manual head movement preview, without moving or dispensing."""
        return service.act(Command(action="create", goal=goal, language=language))

    @mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    def inspect_experiment(run_id: str) -> dict:
        """Read the current plan, question, evidence, decisions, schedule and report."""
        return service.act(Command(action="inspect", run_id=run_id))

    @mcp.tool
    def refresh_motion_preview(run_id: str) -> dict:
        """Read the printer pose again and prepare a new revision of a manual move."""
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
                key: plan.get(key)
                for key in (
                    "objective",
                    "target_xy",
                    "routes",
                    "dose",
                    "limits",
                    "delegated",
                )
            }
            question = (
                f"Approve physical experiment {run_id}, revision {revision}?\n"
                + json.dumps(preview, ensure_ascii=False)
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
    def preview_pump_off_rehearsal() -> dict:
        """Preview the deposition approach and return with all pumps off; start only on explicit approval."""
        return service.act(Command(action="rehearsal"))

    @mcp.tool
    def preview_four_pump_cycle(language: Literal["en", "hy"] = "en") -> dict:
        """Preview home, nozzle, four sequential 100% two-second pulses at X100 Y100 Z2, Raman at Z5 and return home."""
        return service.act(Command(action="four_pump_cycle", language=language))

    @mcp.tool
    def preview_pump(channel: int, power_pct: int, seconds: float) -> dict:
        """Preview a timed pump run at the current outlet. Negative PWM means reverse."""
        return service.act(Command(action="manual_pump", channel=channel, power_pct=power_pct, seconds=seconds))

    @mcp.tool
    def inspect_slide(detection: Literal["detect_glass", "detect_drops"], run_id: str | None = None, capture_id: str | None = None) -> dict:
        """Inspect a saved pair or request a new registered capture with reviewed positioning."""
        return service.act(Command(action=detection, run_id=run_id, capture_id=capture_id))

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
