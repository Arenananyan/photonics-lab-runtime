"""Process-isolated instrument desk with private command sockets and a parent lifetime pipe."""
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import threading

from .hardware import printer_client, printer_policy, pump

ROOT = Path(__file__).with_name("desk")
MAX_BODY = 24 * 1024 * 1024


def main():
    path, folder, mode, provider, scene = sys.argv[1:]
    if os.name == "nt" and mode == "hardware":
        # Keep the parent's exclusive-open hardware handle alive until worker exit.
        os.set_handle_inheritable(int(os.environ.pop("LAB_DESK_OWNER_HANDLE")), False)
    simulation = mode == "simulation"
    if simulation:
        os.environ.pop("LAB_RAMAN_XY_PROFILE", None)
    sys.path.insert(0, str(ROOT))
    sys.modules.update(printer_client=printer_client, printer_policy=printer_policy, pump=pump)
    from experiment.manager import Experiment
    from experiment import dry_run, experimenter, printer_chat
    from experiment.lab_assistant import ChatFailure

    desk = Experiment(use_codex=provider == "codex", runs_dir=Path(folder))
    if simulation:
        from sim.devices import TimedPWMBoard, cylinder_images
        from .vision_vendor.registration import CAPTURE_POSE
        from .devices import _project
        mock = printer_client.MockPrinter()
        mock.state = _project(mock.state, CAPTURE_POSE)
        os.environ.update(PUMP_PORT="simulation", PRINTER_ALLOW_MOTION="1")
        os.environ.pop("SSH_HOST", None)
        printer_chat.SSHPrinter = lambda: mock
        experimenter.SSHPrinter = lambda: mock
        pump.open_pump = TimedPWMBoard
        dry_run.TOOL_OFFSETS = ROOT / "profiles/tool-offsets.raman-20261205.json"
        if scene == "original":
            for name, data in cylinder_images().items():
                (Path(folder) / Path(name).name).write_bytes(data)
        else:
            for view in ("first", "second"):
                (Path(folder) / f"{view}.png").write_bytes((ROOT / "sim" / f"{scene}-{view}.png").read_bytes())
    else:
        # Inherit the runtime's commissioned devices and physical-action switches.
        if os.getenv("LAB_DESK_TOOL_PROFILE"):
            dry_run.TOOL_OFFSETS = Path(os.environ["LAB_DESK_TOOL_PROFILE"])
        if os.getenv("LAB_DESK_EXPERIMENT_PROFILE"):
            experimenter.PROFILE = Path(os.environ["LAB_DESK_EXPERIMENT_PROFILE"])
        os.environ.pop("PUMP_PORT", None)
        if os.getenv("LAB_PUMP_PORT") and os.getenv("LAB_ALLOW_MANUAL_PUMP") == "1":
            os.environ["PUMP_PORT"] = os.environ["LAB_PUMP_PORT"]

    def dispatch(action, body):
        if action == "status":
            result = desk.available()
            if simulation:
                result.update(printer_available=True, live_available=False)
            elif os.getenv("LAB_ALLOW_DISPENSE") != "1":
                result.update(live_available=False, reason="Automated deposition is disabled.")
            return result
        if action == "connections":
            if simulation:
                return {"printer": "connected", "pump_usb_present": True}
            return desk.connections()
        if action == "exposure":
            if simulation:
                return {"ok": True}
            if os.name == "nt":
                raise ValueError("The lab camera exposure preset is unavailable on Windows.")
            script = "camera-exposure-macos.sh" if sys.platform == "darwin" else "camera-exposure.sh"
            result = subprocess.run(["bash", ROOT / script], capture_output=True, timeout=30)
            if result.returncode:
                raise ValueError("Camera exposure adjustment failed.")
            return {"ok": True}
        if action == "release":
            pending = desk.run or {}
            if (desk.lock.locked() or desk.pump.port or desk.pump.timed or
                pending.get("dry_stage") == "at_target" and pending.get("phase") == "awaiting"):
                raise ValueError("Finish the current action or use the desk stop/return controls first.")
            return {"ready": True}
        if action == "off":
            result = desk.chat({"text": "pump off", "mode": "printer", "thread_id": "runtime-stop"})
            return {"acknowledged": True, "message": result["messages"][0]["text"], "mode": mode}
        if action == "keepalive":
            return {"active": isinstance(body.get("token"), str) and desk.pump.keepalive(body["token"])}
        if action == "delete":
            return desk.delete_thread(body)
        if action != "chat":
            raise ValueError("Unknown instrument action.")
        if body.get("mode") == "live" and (simulation or os.getenv("LAB_ALLOW_DISPENSE") != "1"):
            raise ValueError("Automated hardware deposition is disabled.")
        return desk.chat(body)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                line = self.rfile.readline(MAX_BODY + 8192)
                if not line.endswith(b"\n"):
                    raise ValueError("Incomplete or oversized request.")
                action, request = json.loads(line)
                reply = {"data": dispatch(action, request)}
            except (ValueError, TypeError, KeyError, RuntimeError, OSError, ChatFailure, subprocess.SubprocessError) as error:
                reply = {"error": str(error)}
            self.wfile.write(json.dumps(reply, allow_nan=False).encode() + b"\n")

    if os.name == "nt":
        class SharedSockets(socketserver.ThreadingMixIn, socketserver.BaseServer):
            def shutdown_request(self, request):
                request.close()

        with SharedSockets(None, Handler) as server:
            print("ready", os.getpid(), flush=True)
            try:
                for line in sys.stdin.buffer:
                    request = socket.fromshare(bytes.fromhex(line.decode("ascii")))
                    server.process_request(request, None)
            finally:
                desk.pump.close()
        return

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = False

    with Server(path, Handler) as server:
        def parent_closed():
            sys.stdin.buffer.read()
            server.shutdown()

        threading.Thread(target=parent_closed, daemon=True).start()
        print("ready", os.getpid(), flush=True)
        try:
            server.serve_forever(poll_interval=.1)
        finally:
            desk.pump.close()


if __name__ == "__main__":
    main()
