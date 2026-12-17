"""Reserve the lab for the interactive instrument desk and journal its commands."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
from threading import RLock


ASSETS = Path(__file__).with_name("desk") / "webcams"


class Workbench:
    def __init__(self, runner):
        self.runner = runner
        self.lock = RLock()
        self.run_id = self.child = self.temp = None
        self.inflight = 0

    def check_process(self):
        with self.lock:
            if self.child and self.child.poll() is not None and not self.inflight:
                rid = self.run_id
                self._close()
                with self.runner.store.tx():
                    run = self.runner.store.get(rid)
                    run.update(status="blocked", uncertain="workbench", question="The instrument desk disconnected. Inspect the equipment and record its state.")
                    self.runner.save(run, "desk_interrupted", {})

    def launch(self, language, scene="original"):
        with self.lock:
            if scene not in {"original", "cap", "slide"} or (self.runner.mode != "simulation" and scene != "original"):
                raise ValueError("Camera replay scenes are available only in simulation.")
            self.check_process()
            if self.run_id:
                if self.child and self.child.poll() is None:
                    return self.run_id
                raise ValueError("The instrument session was interrupted. Inspect the equipment and reconcile it.")
            r = self.runner
            run = r.create("Սարքերի կառավարում" if language == "hy" else "Instrument controls", language, protocol="workbench")
            self.run_id = rid = run["id"]
            try:
                self.temp = tempfile.TemporaryDirectory(prefix="pai-", dir="/tmp")
                owner = r.devices.owner
                with owner.nano.lock:
                    owner.nano.close()
                    owner.desk_reserved = True
                folder = r.root / "runs" / rid / "desk"
                folder.mkdir(parents=True)
                env = {**os.environ, "RAMAN_BED_PROFILE": os.getenv("LAB_BED_PROFILE") or str(
                    ASSETS.parent / "vision/replacement-bed-20261212.json")}
                if r.mode == "simulation":
                    env["RAMAN_BED_PROFILE"] = str(ASSETS.parent / "vision/replacement-bed-20261203.json")
                self.child = subprocess.Popen(
                    [sys.executable, "-m", "lab_runtime.desk_worker", self.socket_path, str(folder), r.mode, r.provider.name, scene],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                    pass_fds=(owner.owner.fileno(),) if owner.owner else (),
                )
                if not select.select([self.child.stdout], [], [], 20)[0] or self.child.stdout.readline() != b"ready\n":
                    raise ValueError("Could not initialize the instrument desk.")
            except BaseException:
                self._close()
                self._finish(rid, "Desk initialization failed.")
                raise
            return rid

    @property
    def socket_path(self):
        return str(Path(self.temp.name) / "commands")

    @contextmanager
    def request(self, rid):
        with self.lock:
            if rid != self.run_id or not self.child or self.child.poll() is not None:
                raise ValueError("This instrument session has ended. Reopen Instrument controls.")
            self.inflight += 1
        try:
            yield
        finally:
            with self.lock:
                self.inflight -= 1

    def rpc(self, action, body):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(300)
            sock.connect(self.socket_path)
            sock.sendall(json.dumps([action, body], separators=(",", ":")).encode() + b"\n")
            with sock.makefile("rb") as stream:
                raw = stream.readline()
        if not raw:
            raise ValueError("Instrument reply lost. Check the equipment before continuing.")
        reply = json.loads(raw)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply["data"]

    def execute(self, rid, action, body):
        with self.request(rid):
            audit = action in {"chat", "off", "exposure", "delete"}
            def log(kind, detail):
                with self.runner.store.tx():
                    self.runner.store.event(rid, self.runner.clock(), kind, detail)
            if audit:
                log("desk_requested", {"action": action, "command": str(body.get("text", ""))[:2000]})
            try:
                result = self.rpc(action, body)
            except Exception as error:
                if audit:
                    log("desk_error", {"error": str(error)})
                raise
            if audit:
                log("desk_result", {k: result[k] for k in ("phase", "messages", "acknowledged", "ok", "run_id") if k in result})
            return result

    def end(self, rid):
        with self.lock:
            self.check_process()
            if rid != self.run_id:
                run = self.runner.store.get(rid)
                if run.get("protocol") == "workbench" and run["status"] == "completed":
                    return {"closed": True}
                raise ValueError("This run has no open instrument session.")
            if self.inflight:
                raise ValueError("Wait for the active instrument request to finish.")
            self.rpc("release", {})
            self._close()
            self._finish(rid, "Instrument controls released.")
            return {"closed": True}

    def _finish(self, rid, message):
        with self.runner.store.tx():
            run = self.runner.store.get(rid)
            run.update(status="completed", report={"summary": message, "mode": run["mode"]})
            self.runner.save(run, "desk_closed", {"message": message})

    def _close(self):
        if self.child:
            self.child.stdin.close()
            self.child.wait()
            self.child.stdout.close()
        if self.temp:
            self.temp.cleanup()
        self.runner.devices.owner.desk_reserved = False
        self.child = self.temp = self.run_id = None

    def shutdown(self):
        with self.lock:
            if self.child:
                self._close()
