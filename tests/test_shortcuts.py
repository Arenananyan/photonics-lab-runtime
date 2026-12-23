"""Exercise the short chat paths end to end. Hardware mode always uses the mock printer."""

import asyncio
import base64
from copy import deepcopy
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError

from lab_runtime.api import Command, Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.hardware.printer_watchdog import validate_request
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


SPEEDS = {"xy_mm_s": 30, "z_mm_s": 20}
RECIPE = {"material": "water", "power_pct": 55, "seconds": 1}
HOME = {"without_nano": True, "speeds": SPEEDS}


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = DeviceClient("simulation", self.root)
        self.dev = self.client.owner
        self.printer = self.dev.printer
        self.printer.state = _project(self.printer.state, [110, 110, 5])
        self.runner = Runner(self.root, "simulation", self.client, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.service = Service(self.runner, mcp_only=True)
        self.mcp = experiment_server(self.service)
        self.serial = self.enterContext(patch.object(self.dev.nano, "connect", side_effect=AssertionError("serial")))
        self.enterContext(patch("lab_runtime.devices.SSHPrinter", side_effect=AssertionError("real printer")))

    def mock_hardware(self):
        self.enterContext(patch.dict(os.environ, LAB_PRINTER_ONLY="0", LAB_PUMP_PORT="COM8",
                                     PRINTER_ALLOW_MOTION="1", SSH_HOST="mock.invalid"))
        self.ports = self.enterContext(patch("serial.tools.list_ports.comports",
                                             return_value=[SimpleNamespace(device="COM8")]))
        self.runner.mode = self.dev.mode = "hardware"

    def mesh(self):
        self.printer.state["bed_mesh"] = {
            "profile_name": "default", "mesh_matrix": [[0.08]], "profiles": {"default": {"points": [[0.08]]}},
            "probed_matrix": [[0.08]],
        }

    def test_raw_pair_archive_absolute_setting_is_not_cumulative(self):
        async def check():
            async with Client(self.mcp) as c:
                for request in ({"exposure_log2_s": -7}, {"exposure_log2_s": -7}, {}):
                    frames = await c.call_tool("camera_view", request)
                    evidence = frames.structured_content
                    self.assertEqual(evidence["exposure_log2_s"], [-7, -7])
                    self.assertEqual(evidence["source"], "fresh")
                    self.assertEqual([v.type for v in frames.content], ["text", "image", "image"])
                    for photo, path in zip(frames.content[1:], evidence["images"], strict=True):
                        self.assertEqual(base64.b64decode(photo.data), (self.root / path).read_bytes())
                with patch.object(self.client, "call", side_effect=AssertionError("device access")):
                    latest = await c.call_tool("camera_view", {"source": "latest", "camera": "2"})
                    self.assertEqual(latest.structured_content["capture_id"], evidence["capture_id"])
                    self.assertEqual(latest.structured_content["shown"], [2])
                    self.assertEqual(latest.content[1].data, frames.content[2].data)
                    overlay = await c.call_tool("camera_view", {"source": "latest", "detect": "droplets"})
                    self.assertIn("analysis_error", overlay.structured_content)
                    self.assertEqual(overlay.content[1].data, frames.content[1].data)
                for value in (-14, 1):
                    with self.assertRaises(ToolError):
                        await c.call_tool("camera_view", {"exposure_log2_s": value})
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("camera_view", {"source": "latest", "exposure_log2_s": -6})
        asyncio.run(check())
        self.assertEqual(len(self.runner.store.runs()), 3)

    def test_retry_only_transient_standalone_photo_once_and_release_failed_capture(self):
        camera = self.dev.camera
        original = camera.capture_raw_pair
        failures = [True, False, True, True, True]
        def reader(args):
            if failures.pop(0):
                raise RuntimeError("Camera has no shared Full HD reader")
            return original(args)
        with self.assertLogs("fastmcp.server.server", level="ERROR"), patch.object(
                camera, "capture_raw_pair", side_effect=reader) as calls:
            run = self.service.act(Command(action="capture_camera_pair"))["run"]
            self.assertEqual(run["status"], "completed")
            self.assertEqual(calls.call_count, 2)
            self.assertEqual(len([e for e in run["events"] if e["kind"] == "camera_retry"]), 1)
            run = self.service.act(Command(action="capture_camera_pair"))["run"]
            self.assertEqual(run["status"], "stopped")
            self.assertEqual(calls.call_count, 4)
            run = self.service.act(Command(action="capture_camera_pair", exposure_stops=1))["run"]
            self.assertEqual(run["status"], "stopped")
            self.assertEqual(calls.call_count, 5)
        self.runner.require_idle_lab()

    def test_fast_status_is_focused_cached_and_invalidated_after_a_write(self):
        async def check():
            async with Client(self.mcp) as c:
                for request in ({"device": "printer"}, {"device": "printer"}, {"device": "printer", "refresh": True}):
                    status = (await c.call_tool("quick_status", request)).structured_content
                    self.assertEqual(set(status["devices"]), {"printer"})
                    self.assertEqual(status["devices"]["printer"]["xyz_mm"], [110, 110, 5])
                self.assertEqual(probe.call_count, 2)
                await c.call_tool("preview_jog", {"dz": 5, "speeds": SPEEDS})
                current = (await c.call_tool("quick_status", {"device": "printer"})).structured_content
                self.assertEqual(probe.call_count, 3)
                self.assertEqual(current["reservation"]["status"], "awaiting_approval")
                cancelled = (await c.call_tool("stop_current_run", {})).structured_content
                self.assertEqual(cancelled["run_id"], current["reservation"]["run_id"])
                self.assertEqual(cancelled["status"], "stopped")
                self.assertFalse(cancelled["reserved"])
                self.assertEqual((await c.call_tool("stop_current_run", {})).structured_content["status"], "idle")
        with patch.object(self.dev, "status", wraps=self.dev.status) as probe:
            asyncio.run(check())
        self.assertFalse(self.printer.submitted_scripts)

    def test_one_call_combined_home_and_exact_approval(self):
        self.mock_hardware()
        self.mesh()
        prompts = []
        async def respond(message, *args, **kwargs):
            prompts.append(message)
            return {"laser_off": len(prompts) == 2, "value": True}

        async def check():
            async with Client(self.mcp, elicitation_handler=respond) as c:
                answer = await c.call_tool("preview_home", {**HOME, "clear_saved_mesh": True, "include_camera_view": True})
                review = answer.structured_content
                self.assertTrue(review["can_request_approval"], review)
                self.assertTrue(review["printer_only"])
                self.assertEqual([b.type for b in answer.content], ["text", "image", "image"])
                self.assertNotEqual(review["camera_view"]["run_id"], review["run_id"])
                for term in ("physically disconnected", "default", "110 / 110 / 200 (20 mm/s)", "100 / 222 / 200 (30 mm/s)"):
                    self.assertIn(term, review["review"])
                params = {"run_id": review["run_id"], "revision": review["revision"]}
                with self.assertRaisesRegex(ValueError, "isolation"):
                    self.service.act(Command(action="approve", **params))
                declined = await c.call_tool("approve_revision", params)
                self.assertFalse(declined.structured_content["approved"])
                self.assertFalse(self.runner.tick())
                self.assertEqual(self.printer.state["bed_mesh"]["profile_name"], "default")
                self.assertFalse(self.printer.submitted_scripts)
                await c.call_tool("approve_revision", params)
                self.assertEqual(prompts[0], prompts[1])
                self.assertIn(review["review"], prompts[1])
                self.runner.tick()
                result = (await c.call_tool("run_status", {})).structured_content
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(result["report"]["position"], [100, 222, 200])
                self.assertEqual(result["report"]["unloaded_profile"], "default")
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                self.assertIn("default", self.printer.state["bed_mesh"]["profiles"])
                self.assertEqual(self.printer.state["bed_mesh"]["profile_name"], "")
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("approve_revision", params)
                home = (await c.call_tool("preview_home", HOME)).structured_content
                self.assertEqual(home["status"], "completed")
                self.assertFalse(home["reserved"])
                self.assertEqual(len(self.printer.submitted_scripts), 1)
        asyncio.run(check())
        self.serial.assert_not_called()

    def test_check_isolation_without_any_accessory_probe_or_reservation(self):
        self.mock_hardware()
        async def check():
            async with Client(self.mcp) as c:
                params = {"task": "move", "without_nano": True}
                before = (await c.call_tool("check_experiment_readiness", params)).structured_content
                self.assertTrue(before["equipment_ready"], before)
                self.assertEqual([d["id"] for d in before["devices"]], ["printer"])
                self.assertIn("disconnected", before["operator_confirmation"])
                with patch.object(self.dev.nano, "port", SimpleNamespace(is_open=True)):
                    after = (await c.call_tool("check_experiment_readiness", params)).structured_content
                self.assertFalse(after["equipment_ready"])
                self.assertIn("Nano session", after["isolation"]["reason"])
                self.assertEqual(after["blockers"][0]["code"], "isolation_conflict")
                with patch.object(self.dev.nano, "port", SimpleNamespace(is_open=False)):
                    released = (await c.call_tool("check_experiment_readiness", params)).structured_content
                    self.assertTrue(released["equipment_ready"], released)
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("check_experiment_readiness", {**params, "task": "manual_pump", "channel": 1})
        with patch.object(self.dev, "_pump_status", side_effect=AssertionError), patch.object(
                self.dev.camera, "status", side_effect=AssertionError), patch(
                "lab_runtime.devices.spectra.instrument_status", side_effect=AssertionError):
            asyncio.run(check())
        self.serial.assert_not_called()
        self.ports.assert_not_called()
        self.assertFalse(self.runner.store.runs())

    def test_usb_connected_camera_then_raman_position_without_serial_io(self):
        self.mock_hardware()
        self.printer.state = _project(self.printer.state, [130, 100, 200])
        options = {"without_nano": True, "speeds": {"xy_mm_s": 10, "z_mm_s": 10}}
        for name in ("status", "require_idle", "pulse", "off"):
            self.enterContext(patch.object(self.dev.nano, name, side_effect=AssertionError(name)))
        self.enterContext(patch.object(self.dev, "_raman_offset", return_value=([48.5, 2], "fixture")))
        prompts = []

        async def accept(message, *args, **kwargs):
            prompts.append(message)
            return {"laser_off": True, "value": True}

        async def check():
            async with Client(self.mcp, elicitation_handler=accept) as c:
                # Keep a blocked preview across a change in service session.
                with patch.object(self.dev.nano, "port", SimpleNamespace(is_open=True)):
                    first = (await c.call_tool("preview_camera_position", options)).structured_content
                self.assertFalse(first["can_request_approval"])
                self.assertIn("serial port", first["blockers"][0]["next_step"])
                rid = first["run_id"]
                self.dev.standalone_session = "new-session"
                updated = (await c.call_tool("refresh_motion_preview", {"run_id": rid})).structured_content
                run = updated["run"]
                self.assertTrue(run["plan"]["motion_enabled"], updated)
                self.assertTrue(run["plan"]["printer_only"])
                self.assertGreater(run["revision"], first["revision"])
                self.assertFalse(self.printer.submitted_scripts)
                with self.assertRaisesRegex(ValueError, "revision"):
                    self.runner.control("approve", rid, revision=first["revision"], isolation_confirmed=True)
                await c.call_tool("approve_revision", {"run_id": rid, "revision": run["revision"]})
                self.runner.tick()
                self.assertEqual(self.runner.store.get(rid)["report"]["position"], [100, 222.94, 200])

                target = dict(options, target_xyz=[150, 85, 10])
                raman = (await c.call_tool("preview_raman_position", target)).structured_content
                self.assertTrue(raman["can_request_approval"], raman)
                self.assertTrue(raman["printer_only"])
                await c.call_tool("approve_revision", {"run_id": raman["run_id"], "revision": raman["revision"]})
                self.runner.tick()
                result = self.runner.store.get(raman["run_id"])
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(result["report"]["position"], [101.5, 83, 10])

        asyncio.run(check())
        self.assertEqual(len(prompts), 2)
        for question in prompts:
            self.assertIn("USB can stay connected", question)
            self.assertIn("physically disconnected", question)
        self.ports.assert_not_called()
        self.serial.assert_not_called()

    def test_optional_offline_cameras_leave_an_independent_motion_preview(self):
        self.mock_hardware()
        async def check():
            async with Client(self.mcp) as c:
                with self.assertLogs("fastmcp.server.server", level="ERROR"):
                    result = (await c.call_tool("preview_home", {**HOME, "include_camera_view": True})).structured_content
                self.assertTrue(result["can_request_approval"])
                self.assertEqual(result["status"], "awaiting_approval")
                self.assertIn("unplugged", result["camera_error"]["question"])
                self.assertFalse(self.printer.submitted_scripts)
        with patch.object(self.dev.camera, "capture_raw_pair", side_effect=RuntimeError("cameras unplugged")):
            asyncio.run(check())
        self.serial.assert_not_called()

    def test_jog_head_and_home_only_touch_mock_printer(self):
        self.mock_hardware()
        self.enterContext(patch.object(self.dev.camera, "status", side_effect=AssertionError("cameras")))
        self.enterContext(patch.object(self.dev.camera, "capture_raw_pair", side_effect=AssertionError("photo")))
        detector = self.enterContext(patch("lab_runtime.devices.spectra.instrument_status", side_effect=AssertionError))
        questions = []
        async def accept(message, *args, **kwargs):
            questions.append(message)
            return {"laser_off": True, "value": True}
        async def check():
            async with Client(self.mcp, elicitation_handler=accept) as c:
                for name, extra, end in (("preview_jog", {"dz": 10}, [110,110,15]),
                                         ("preview_head_move", {"tool":"nozzle","x":100,"y":100,"z":20}, [100,100,20]),
                                         ("preview_home", {}, [100,222,200])):
                    plan = (await c.call_tool(name, {**HOME, **extra})).structured_content
                    self.assertTrue(plan["can_request_approval"], plan)
                    self.assertTrue(plan["printer_only"])
                    await c.call_tool("approve_revision", {"run_id": plan["run_id"], "revision": 1})
                    self.runner.tick()
                    report = (await c.call_tool("run_status", {})).structured_content
                    self.assertEqual(report["status"], "completed", report)
                    self.assertEqual(report["report"]["position"], end)
                    self.assertFalse(self.dev.isolated_move)
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("preview_head_move", {**HOME,"tool":"pump_1","x":100,"y":100,"z":5})
        asyncio.run(check())
        self.serial.assert_not_called()
        detector.assert_not_called()
        self.assertEqual(len(questions), 3)
        self.assertFalse(self.dev.printer_only)
        self.assertEqual(os.getenv("LAB_PUMP_PORT"), "COM8")

    def test_mesh_only_saved_and_unsaved(self):
        self.mesh()
        self.printer.state["bed_mesh"]["probed_matrix"][0][0] = 1.2
        failed = self.service.act(Command(action="mesh_only"))["run"]
        self.assertEqual(failed["plan"]["preview_blocker"], "mesh_not_saved")
        with self.assertRaises(ValueError):
            self.runner.control("approve", failed["id"], revision=1)
        self.runner.control("stop", failed["id"])
        self.mesh()
        run = self.service.act(Command(action="mesh_only"))["run"]
        self.assertIn("unload_mesh", run["plan"]["routes"][0])
        self.runner.control("approve", run["id"], revision=1)
        self.runner.tick()
        self.assertEqual(self.runner.store.get(run["id"])["status"], "completed")
        self.assertFalse(self.printer.submitted_scripts)
        self.assertEqual(self.printer.state["bed_mesh"]["profile_name"], "")
        idle = self.service.act(Command(action="mesh_only"))["run"]
        self.assertEqual(idle["status"], "completed")

    def test_recheck_mesh_before_unload_and_after_unload(self):
        self.mesh()
        plan = self.service.act(Command(action="home", clear_saved_mesh=True, speeds=SPEEDS))["run"]["plan"]
        def move(p):
            return self.dev.call("move", {"plan": p, "leg": "manual_move", **self.dev.call("permit", {})})
        bad = deepcopy(plan)
        bad["routes"][0]["unload_mesh"]["profile"] = "other"
        with self.assertRaisesRegex(ValueError, "differs"):
            move(bad)
        self.printer.state["bed_mesh"]["mesh_matrix"] = [[0.5]]
        with self.assertRaisesRegex(ValueError, "changed"):
            move(plan)
        self.mesh()
        self.printer.state = _project(self.printer.state, [109, 110, 5])
        with self.assertRaisesRegex(ValueError, "changed"):
            move(plan)
        self.assertEqual(self.printer.state["bed_mesh"]["profile_name"], "default")
        self.printer.state = _project(self.printer.state, [110, 110, 5])
        original = self.printer.request
        def changed(request):
            result = original(request)
            if request["action"] == "mesh-clear":
                self.printer.state = _project(self.printer.state, [111, 110, 5])
            return result
        with patch.object(self.printer, "request", side_effect=changed), self.assertRaisesRegex(ValueError, "stationary"):
            move(plan)
        self.assertFalse(self.printer.submitted_scripts)
        with self.assertRaises(ValueError):
            validate_request({"action": "mesh-clear", "expected_start": [110,110,5]})

    def test_open_nano_changed_session_or_dose_blocks_standalone(self):
        self.mock_hardware()
        self.mesh()
        plan = self.service.act(Command(action="home", clear_saved_mesh=True, **HOME))["run"]["plan"]
        def move(p):
            return self.dev.call("move", {"plan": p, "leg": "manual_move", **self.dev.call("permit", {})})
        with patch.object(self.dev.nano, "port", SimpleNamespace(is_open=True)):
            with self.assertRaisesRegex(ValueError, "Nano session"):
                move(plan)
        with patch.object(self.dev.nano, "interrupt", object()):
            with self.assertRaisesRegex(ValueError, "active pump"):
                move(plan)
        with patch.object(self.dev, "desk_reserved", True):
            with self.assertRaisesRegex(ValueError, "instrument desk"):
                move(plan)
        bad = deepcopy(plan)
        bad["dose"] = {"channel": 1}
        with self.assertRaisesRegex(ValueError, "positioning"):
            move(bad)
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.dev.call("dispense", {"plan": plan, **self.dev.call("permit", {})})
        self.dev.standalone_session = "new startup"
        with self.assertRaisesRegex(ValueError, "session"):
            move(plan)
        self.assertFalse(self.printer.submitted_scripts)
        self.assertEqual(self.printer.state["bed_mesh"]["profile_name"], "default")
        self.serial.assert_not_called()

    def test_missing_settings_no_reservation_then_batch_and_wait(self):
        async def check():
            async with Client(self.mcp) as c:
                for tool, args in (("preview_home", {"include_camera_view": True}),
                                   ("preview_jog", {"dz": 4}),
                                   ("preview_dispense", {"targets_xy": [[100,100]], "channel": 2})):
                    setup = (await c.call_tool(tool, args)).structured_content
                    self.assertTrue(setup["speeds_required"])
                    if tool == "preview_dispense":
                        self.assertEqual(setup["channels"], [2])
                    self.assertFalse(self.runner.store.runs())
                target = [[100,100], [110,110]]
                result = await c.call_tool("tool_positions", {"targets_xy":target})
                positions = result.structured_content["tools"]
                self.assertEqual(len(positions), 6)
                for tool, values in positions.items():
                    for xy, point in zip(target, values["printer_xy_mm"], strict=True):
                        single = await c.call_tool("calculate_tool_coordinates", {"tool":tool, "x":xy[0],"y":xy[1]})
                        self.assertEqual(single.structured_content["printer_xy_mm"], point)
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("preview_dispense", {"targets_xy":target, "channel":2, "seconds":1})
                result = await c.call_tool("preview_dispense", {
                    "targets_xy":target, "channel":2, "recipe":RECIPE,"speeds":SPEEDS,
                    "photos":"after_last","power_pct":75, "seconds":2})
                plan = self.runner.store.get(result.structured_content["run_id"])["plan"]
                self.assertEqual([step["action"] for step in plan["steps"]], ["pump","pump","camera_pair","home"])
                self.assertEqual(plan["routes"][0]["dose_after_arrival"]["power_pct"], 75)
                self.assertEqual(plan["droplet_settings"]["2"], RECIPE)
                await c.call_tool("stop_current_run", {})
                self.runner.start()
                raman = (await c.call_tool("preview_raman_points", {
                    "targets_xyz":[[100,100,5]], "settings":{"integration_ms":50,"averages":2},
                    "speeds":SPEEDS})).structured_content
                self.assertIn("50 ms", raman["review"])
                result = (await c.call_tool("approve_revision", {
                    "run_id":raman["run_id"],"revision":raman["revision"], "wait_seconds":5})).structured_content
                self.assertEqual(result["status"], "completed",result)
                latest = await c.call_tool("read_spectrum", {})
                self.assertEqual(latest.structured_content["spectrum_id"], result["latest_spectrum_id"])
        asyncio.run(check())
