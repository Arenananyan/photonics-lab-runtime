"""Exercise the same public MCP surface a Codex chat sees, with simulated hardware only."""

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from lab_runtime.api import CONNECTION_VIEW, Service, app_for, experiment_server
from lab_runtime.connections import connection_report, readiness
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


class ChatOnlyMCP(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = DeviceClient("simulation", self.root)
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.service = Service(self.runner, mcp_only=True)
        self.server = experiment_server(self.service)

    def test_local_chat_only_and_no_legacy_endpoints(self):
        with TestClient(app_for(self.runner, worker=False, mcp_only=True)) as client:
            for name in ("/", "/static/lab.js", "/api/status", "/openapi.json", "/artifacts/a.jpg", "/api/runs"):
                self.assertEqual(client.get(name).status_code, 404, name)
            self.assertEqual(client.post("/api/action", json={"action": "approve"}).status_code, 404)
            self.assertEqual(client.post("/mcp/", headers={"origin": "https://other.example"}).status_code, 403)
            self.assertEqual(client.get("/mcp/", headers={"host": "evil.example"}).status_code, 403)
        self.assertFalse(self.runner.store.runs())

    def test_status_panel_guidance_and_focused_preflight_without_a_reservation(self):
        async def check():
            async with Client(self.server) as c:
                tools = {t.name: t for t in await c.list_tools()}
                self.assertNotIn("open_instrument_controls", tools)
                self.assertTrue(tools["show_lab_connections"].annotations.read_only_hint)
                panel = (await c.read_resource(CONNECTION_VIEW))[0]
                self.assertIn("text/html", panel.mime_type)
                self.assertIn("ui/initialize", panel.text)
                self.assertNotIn("ui/open-link", panel.text)
                self.assertNotIn("fetch(", panel.text)
                for language in ["en", "hy"]:
                    reply = await c.call_tool("show_lab_connections", {"language": language, "device": "raman"})
                    report = reply.structured_content
                    self.assertIn("🔵", reply.content[0].text)
                    self.assertNotIn("dashboard", report)
                    self.assertIsNone(report["reservation"])
                    self.assertEqual([i["id"] for i in report["devices"]], ["printer", "pump", "cameras", "raman"])
                    self.assertEqual({i["state"] for i in report["devices"]}, {"simulated"})
                    self.assertEqual(report["language"], language)
                self.assertEqual((await c.call_tool("discover_lab_devices", {})).data["issues"], ["simulation_only"])
                result = (await c.call_tool("check_experiment_readiness", {
                    "task": "dispense", "channel": 1, "target_xy": [0, 0]})).data
                self.assertTrue(result["equipment_ready"])
                self.assertFalse(result["route_checked"])
                self.assertEqual(result["outlet"]["printer_xy_mm"], [43, 10])
                self.assertFalse((await c.call_tool("check_experiment_readiness", {"task": "measure_targets"})).data["equipment_ready"])
                self.assertTrue((await c.call_tool("check_experiment_readiness", {"task": "spectrum"})).data["equipment_ready"])
        with patch("lab_runtime.connections.list_ports.comports", side_effect=AssertionError), \
                patch("lab_runtime.hardware.avantes._load_sdk", side_effect=AssertionError):
            asyncio.run(check())
        self.assertFalse(self.runner.store.runs())

    def test_mixed_cycle_camera_spectrum_home_one_approval_and_artifacts(self):
        async def check():
            async with Client(self.server) as c:
                request = {"steps": [
                    {"action": "droplet", "target_xy": [100, 100], "channel": 2},
                    {"action": "camera_pair"},
                    {"action": "spectrum", "target_xyz": [100, 100, 5], "integration_ms": 50, "averages": 3,
                     "excitation_nm": 785},
                    {"action": "pump", "target_xy": [100, 100], "channel": 4, "power_pct": 40, "seconds": 1}],
                    "speeds": {"xy_mm_s": 30, "z_mm_s": 30}, "droplet_settings": {
                        str(channel): {"material": "Water", "seconds": 0.5, "power_pct": 50} for channel in [2, 4]}}
                reply = (await c.call_tool("preview_cycle", request)).data
                self.assertNotIn("review_path", reply)
                for text in ("SIM-AVS", "50 ms", "785 nm", "no laser control", "camera photos", "home", "Water"):
                    self.assertIn(text, reply["review"])
                run = reply["run"]
                self.assertEqual(run["status"], "awaiting_approval")
                self.assertEqual(reply["blockers"], [])
                self.assertFalse(self.runner.tick())
                self.assertFalse(run["observations"])
                self.assertEqual(run["plan"]["routes"][-1]["action"], "home")
                status = await c.call_tool("check_experiment_readiness", {"task": "raw_pair"})
                self.assertEqual(status.data["blockers"][0]["code"], "run_reserved")
                self.assertEqual(status.data["reservation"]["run_id"], run["id"])
                await c.call_tool("approve_revision", {"run_id": run["id"], "revision": 1})
                for _ in range(24):
                    if not self.runner.tick():
                        break
                saved = (await c.call_tool("inspect_experiment", {"run_id": run["id"]})).data["run"]
                self.assertEqual(saved["status"], "completed", saved["question"])
                self.assertEqual(saved["approved_revision"], 1)
                history = (await c.call_tool("list_experiments", {})).data["runs"]
                self.assertEqual(history[0]["id"], run["id"])
                self.assertEqual(saved["report"]["position"], [100, 222, 200])
                self.assertEqual(saved["report"]["dispenses"], 2)
                photo, record = saved["observations"]
                self.assertEqual(photo["registered"], False)
                self.assertEqual(photo["camera_ids"], ["sim-left", "sim-right"])
                self.assertEqual(record["tool_target"], [100, 100, 5])
                self.assertEqual(record["pose_before"]["capture_pose"], [51.5, 98, 5])
                self.assertTrue(record["synthetic"])
                with patch.object(self.devices, "call", side_effect=AssertionError):
                    images = await c.call_tool("view_experiment_images", {"run_id": run["id"]})
                    self.assertEqual([part.type for part in images.content], ["text", "image", "image"])
                    self.assertEqual(images.structured_content["capture_id"], photo["capture_id"])
                    chart = await c.call_tool("read_spectrum", {"run_id": run["id"], "include_samples": True})
                    self.assertEqual([part.type for part in chart.content], ["text", "image"])
                    arrays = chart.structured_content["samples"]
                    self.assertEqual(len(arrays["counts"]), 1024)
                    self.assertAlmostEqual(arrays["raman_shift_cm_inverse"][0], 1e7 * (1 / 785 - 1 / 788))
                    (self.root / record["csv"]).write_bytes(b"changed")
                    with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                        await c.call_tool("read_spectrum", {"run_id": run["id"]})
        asyncio.run(check())

    def test_preview_spectrum_independent_of_motion_pump_and_camera(self):
        async def check():
            async with Client(self.server) as c:
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("preview_spectrum", {"integration_ms": 50000, "averages": 2})
                self.assertFalse(self.runner.store.runs())
                preview = (await c.call_tool("preview_spectrum", {"integration_ms": 100})).data
                run = preview["run"]
                self.assertEqual(run["plan"]["routes"], [])
                self.assertNotIn("excitation_nm", run["plan"]["settings"])
                self.assertEqual(run["status"], "awaiting_approval")
                self.assertFalse(self.runner.tick())
                await c.call_tool("approve_revision", {"run_id": run["id"], "revision": 1})
                self.assertTrue(self.runner.tick())
                trace = await c.call_tool("read_spectrum", {"run_id": run["id"], "include_samples": True})
                self.assertNotIn("raman_shift_cm_inverse", trace.structured_content["samples"])
        with patch.object(self.devices.owner, "_state", side_effect=AssertionError), \
                patch.object(self.devices.owner, "_pump", side_effect=AssertionError):
            asyncio.run(check())

    def test_hardware_approval_form_includes_spectrum_and_refuses_decline(self):
        # Use only the approval boundary with simulated equipment and no worker.
        run = self.runner.create("Check form", protocol="spectrum",
                                 spectrum_settings={"integration_ms": 80, "averages": 4, "excitation_nm": 785})
        self.runner.tick()
        with self.runner.store.tx():
            state = self.runner.store.get(run["id"])
            state["mode"] = "hardware"
            self.runner.store.write(state)
        prompts = []

        async def check():
            async def answer(message, *args, **kwargs):
                prompts.append(message)
                return {"value": len(prompts) > 1}
            async with Client(self.server, elicitation_handler=answer) as c:
                for expected in ("awaiting_approval", "running"):
                    await c.call_tool("approve_revision", {"run_id": run["id"], "revision": 1})
                    self.assertEqual(self.runner.store.get(run["id"])["status"], expected)
        with patch.object(self.devices, "call", side_effect=AssertionError):
            asyncio.run(check())
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[0], prompts[1])
        for value in [run["id"], "revision 1", "80 ms", "4 averages", "785 nm", "SIM-AVS", "no laser control"]:
            self.assertIn(value, prompts[0])

    def test_changed_serial_and_camera_assignment_block_approved_cycle_before_moving(self):
        steps = [{"action": "camera_pair"}, {"action": "spectrum", "target_xyz": [100, 100, 5], "integration_ms": 40}]
        plan = self.devices.call("preview", {"purpose": "custom_cycle", "run_id": "signed", "steps": steps})
        move = {"run_id": "signed", "plan": plan, "leg": plan["routes"][0]["leg"], **self.devices.call("permit", {})}
        replacement = {"devices": [{"serial": "CHANGED", "status": "available"}], "acquisition_available": True}
        with patch("lab_runtime.devices.spectra.instrument_status", return_value=replacement), self.assertRaisesRegex(
                ValueError, "configuration changed"):
            self.devices.owner.call("move", move)
        with patch.object(self.devices.owner.camera, "status", return_value={
                "raw_capture_available": True, "camera_ids": ["sim-right", "sim-left"]}), self.assertRaisesRegex(
                    ValueError, "configuration changed"):
            self.devices.owner.call("move", move)
        changed = copy.deepcopy(plan)
        changed["routes"][-1]["spectrum_after_arrival"]["averages"] = 8
        with self.assertRaisesRegex(ValueError, "differs"):
            self.devices.owner.call("move", {**move, "plan": changed})

    def test_spectrum_is_signed_and_unknown_serial_is_blocked(self):
        plan = self.devices.call("preview", {"purpose": "spectrum", "run_id": "test", "settings": {"integration_ms": 10}})
        args = {**self.devices.call("permit", {}), "plan": plan, "leg": "stationary", "run_id": "test"}
        for key, value in (("serial", "other"), ("integration_ms", 1000), ("averages", 2), ("excitation_nm", 785)):
            changed = copy.deepcopy(plan)
            changed["settings"][key] = value
            with self.assertRaisesRegex(ValueError, "differs"):
                self.devices.owner.call("acquire_spectrum", {**args, "plan": changed})
        with self.assertRaisesRegex(ValueError, "different experiment"):
            self.devices.owner.call("acquire_spectrum", {**args, "run_id": "different"})
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.devices.owner.call("acquire_spectrum", {**args, "generation": -1})
        run = self.runner.create("Detector", protocol="spectrum", spectrum_settings={"serial": "missing", "integration_ms": 10})
        self.runner.tick()
        planned = self.runner.store.get(run["id"])
        self.assertIn("spectrumNotFound", planned["plan"]["blockers"])
        with self.assertRaisesRegex(ValueError, "blockers"):
            self.runner.control("approve", run["id"], revision=1)
        self.assertFalse(list(self.root.rglob("*.csv")))


class ConnectionEvidence(unittest.TestCase):
    @patch("lab_runtime.connections.platform.system", return_value="Windows")
    def test_connection_does_not_claim_permissions_or_hardware_availability(self, system):
        status = {"mode": "hardware", "printer": {"connected": False, "windows_login": True,
                  "telemetry": {"available": True, "pose": [100, 222, 200]}},
                  "pump": {"connected": True, "channels": [1, 2], "dispense_enabled": False},
                  "raman": {"connected": True, "acquisition_available": False,
                            "devices": [{"status": "in_use_by_other", "serial": "X"}],
                            "avasoft8": {"installed": True, "supported": True}}}
        report = connection_report(status, None, "en")
        self.assertEqual([d["state"] for d in report["devices"]], ["limited", "connected", "busy"])
        self.assertTrue(report["devices"][0]["can_sign_in"])
        self.assertEqual(report["devices"][-1]["facts"]["AvaSoft 8"], "Installed")
        readiness_result = readiness(status, report, "dispense", 4, [0, 0], {"working_z_mm": None})
        self.assertEqual([b["code"] for b in readiness_result["blockers"]],
                         ["motion_unavailable", "channel_unavailable", "dose_permission", "height_setup"])
        self.assertFalse(readiness(status, report, "spectrum", None, None, None)["equipment_ready"])
