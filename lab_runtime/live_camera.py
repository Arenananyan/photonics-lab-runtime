"""Local view-only pipe for the two commissioned cameras. No capture files or audio."""

import asyncio
from pathlib import Path
import platform
import secrets
import struct
import subprocess
import sys
import threading

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from starlette.background import BackgroundTask

from .hardware import windows_cameras
from .optics import camera_ids, native_helper

PAGE = Path(__file__).with_name("mcp_ui") / "Photonics Live.html"
MAX_FRAME = 20 * 1024 * 1024


def needs_cameras(protocol, steps=None):
    if protocol == "custom_cycle":
        return any(step["action"] in {"capture", "camera_pair"} for step in steps or [])
    return protocol not in {"manual_move", "manual_pump", "spectrum", "four_pump_cycle"}


def open_reader(root, ids):
    system = platform.system()
    if system == "Windows":
        return windows_cameras.open_live_pair(ids)
    if system == "Darwin":
        command = [native_helper(root), "live", *ids]
    elif system == "Linux":
        command = [sys.executable, str(Path(__file__).with_name("hardware") / "linux_live.py"), *ids]
    else:
        raise ValueError("Use the browser camera picker on this platform.")
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def read_pair(pipe):
    """Require two complete, bounded JPEG frames. The wire format is uint32le length followed by JPEG bytes."""
    packet = []
    for _ in range(2):
        prefix = pipe.read(4)
        if len(prefix) != 4:
            raise EOFError("Camera reader closed.")
        size, = struct.unpack("<I", prefix)
        if not 4 <= size <= MAX_FRAME:
            raise ValueError("Unexpected frame length.")
        jpeg = pipe.read(size)
        if len(jpeg) != size or not jpeg.startswith(b"\xff\xd8"):
            raise ValueError("Incomplete camera frame.")
        packet.extend((prefix, jpeg))
    return b"".join(packet)


def shut_down(process):
    if process is None:
        return
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
    if process.stdout:
        process.stdout.close()


class LivePair:
    def __init__(self, mode, root):
        self.mode, self.root = mode, root
        self.lock = threading.Lock()
        self.session = None
        self.process = None
        self.count = 0
        self.token = secrets.token_urlsafe(32)

    @property
    def available(self):
        ids = camera_ids()
        return (self.mode == "hardware" and platform.system() in {"Windows", "Darwin", "Linux"}
                and all(ids) and ids[0].casefold() != ids[1].casefold())

    def status(self):
        with self.lock:
            return {"mode": self.mode, "configured": self.available, "streaming": self.session is not None,
                    "pairs_sent": self.count, "scope": "lab_pair"}

    def reserve(self):
        with self.lock:
            if not self.available:
                raise ValueError("Two assigned lab cameras are required.")
            if self.session is not None:
                raise ValueError("The lab pair is already open. Stop the other viewer before reconnecting.")
            self.session = object()
            self.count = 0
            return self.session

    def _open(self, session):
        with self.lock:
            if session is not self.session:
                return None
        proc = open_reader(self.root, camera_ids())
        with self.lock:
            if self.session is session:
                self.process = proc
                return proc
        # Stop may have arrived while the OS was starting a reader.
        shut_down(proc)
        return None

    def stop(self, session=None):
        with self.lock:
            if not self.session or (session is not None and self.session is not session):
                return False
            proc = self.process
            self.process = self.session = None
        shut_down(proc)
        return True

    async def frames(self, session):
        try:
            proc = await asyncio.to_thread(self._open, session)
            if not proc:
                return
            while True:
                packet = await asyncio.wait_for(asyncio.to_thread(read_pair, proc.stdout), timeout=20)
                with self.lock:
                    if self.session is not session:
                        return
                    self.count += 1
                yield packet
        except (EOFError, ValueError, OSError, RuntimeError, subprocess.SubprocessError, TimeoutError):
            # An incomplete stream is an error in the viewer. Never forward diagnostics or stale images.
            return
        finally:
            self.stop(session)


def mount_viewer(app, runner):
    live = getattr(runner, "live", None)

    @app.get("/live")
    def viewer():
        page = PAGE.read_text(encoding="utf-8")
        if live and live.available:
            page = page.replace("<body>", f'<body data-pair="{live.token}">', 1)
            page = page.replace("connect-src 'none'", "connect-src 'self'", 1)
        return HTMLResponse(page, headers={
            "Cache-Control": "no-store", "X-Frame-Options": "DENY", "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(self), microphone=(), geolocation=()",
            "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
        })

    @app.post("/live/pair")
    def stream(request: Request):
        token = request.headers.get("x-photonics-pair", "")
        if (not live or not live.available or request.headers.get("origin") != str(request.base_url).rstrip("/")
                or not secrets.compare_digest(token.encode(), live.token.encode())):
            raise HTTPException(403, "Start from the local viewer.")
        with runner.store.lock:
            if runner.store.find(lambda r: (r["status"] not in {"completed", "stopped"} or r.get("ticket")
                                            or r.get("uncertain")) and needs_cameras(r["protocol"], r.get("cycle_steps"))):
                raise HTTPException(409, "An experiment holds the cameras. Wait for it to finish.")
            session = live.reserve()
        return StreamingResponse(live.frames(session), media_type="application/octet-stream",
                                 headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                          "Cross-Origin-Resource-Policy": "same-origin"},
                                 background=BackgroundTask(live.stop, session))
