"""Same-origin routes for an exclusively reserved instrument workspace."""
import asyncio
import json
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from .workbench import ASSETS


class OpenDesk(BaseModel):
    language: Literal["en", "hy"] = "en"
    scene: Literal["original", "cap", "slide"] = "original"


def mount_desk(app, runner):
    desk = runner.workbench

    @app.post("/api/instruments/open")
    def open_desk(body: OpenDesk):
        rid = desk.launch(body.language, body.scene)
        return {"run_id": rid, "path": f"/instruments/{rid}/"}

    @app.get("/instruments/{rid}/", response_class=HTMLResponse)
    def page(rid: str):
        if rid != desk.run_id:
            run = runner.store.get(rid)
            if run.get("protocol") == "workbench":
                return RedirectResponse("/?run=" + run["id"], status_code=303)
        with desk.request(rid):
            content = (ASSETS / "index.html").read_text(encoding="utf-8")
            if runner.mode == "simulation":
                content = content.replace("</head>", '<script src="virtual-cameras.js"></script></head>')
                content = content.replace('class="topbar"', 'class="topbar" aria-label="Simulation"')
                content = content.replace('<button id="return-runtime"', '<strong>Simulation · Նմանակում</strong><button id="return-runtime"')
            return HTMLResponse(content, headers={"Cache-Control": "no-store"})

    @app.post("/instruments/{rid}/end")
    def end(rid: str):
        return desk.end(rid)

    @app.get("/instruments/{rid}/experiment/{name}")
    def read(rid: str, name: Literal["status", "connections"]):
        return desk.execute(rid, name, {})

    @app.post("/instruments/{rid}/experiment/{name}")
    async def command(rid: str, name: Literal["chat", "pump-keepalive", "delete-thread"], req: Request):
        if not req.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(415)
        body = bytearray()
        async for block in req.stream():
            if len(block) + len(body) > 24 * 1024 * 1024:
                raise HTTPException(413)
            body.extend(block)
        value = json.loads(body)
        if not isinstance(value, dict):
            raise HTTPException(400)
        action = {"chat": "chat", "pump-keepalive": "keepalive", "delete-thread": "delete"}[name]
        try:
            return await asyncio.to_thread(desk.execute, rid, action, value)
        except (ValueError, OSError) as error:
            return JSONResponse({"error": str(error)}, status_code=409)

    @app.post("/instruments/{rid}/camera-exposure")
    def exposure(rid: str):
        return desk.execute(rid, "exposure", {})

    @app.get("/instruments/{rid}/{asset:path}")
    def asset(rid: str, asset: str):
        with desk.request(rid):
            if runner.mode == "simulation" and asset in ("sim/first.png", "sim/second.png"):
                return FileResponse(runner.root / "runs" / rid / "desk" / Path(asset).name)
            target = (ASSETS / asset).resolve()
            if (not target.is_relative_to(ASSETS) or not target.is_file()
                    or target.suffix not in {".js", ".css", ".png", ".gif"}):
                raise HTTPException(404)
            return FileResponse(target)
