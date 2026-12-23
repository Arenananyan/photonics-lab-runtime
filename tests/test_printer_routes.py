"""A route has one operator decision, even with the Nano connected by USB."""

import asyncio
import copy
import math
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_types import ElicitResult, InputRequiredResult

from lab_runtime.api import Command, Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist

SPEEDS = {"xy_mm_s": 30, "z_mm_s": 30}
POINTS = [[100, 100, 200], [130, 100, 200], [128.978, 107.765, 200]]
DRY = {"targets_xyz": POINTS, "without_nano": True, "return_home": False, "speeds": SPEEDS}
CIRCLE = {"center_xyz": [100, 100, 200], "radius_mm": 30, "segments": 24, "visit_center": True,
          "without_nano": True, "return_home": False, "speeds": SPEEDS}


class PrinterRouteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = DeviceClient("simulation", self.root)
        self.owner = self.devices.owner
        self.printer = self.owner.printer
        self.printer.state = _project(self.printer.state, [0, 0, 200])
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.enterContext(patch.dict(os.environ, LAB_PRINTER_ONLY="0", LAB_PUMP_PORT="COM8",
                                     SSH_HOST="mock.invalid", PRINTER_ALLOW_MOTION="1"))
        self.ports = self.enterContext(patch("serial.tools.list_ports.comports",
                                             return_value=[SimpleNamespace(device="COM8")]))
        self.enterContext(patch("lab_runtime.devices.SSHPrinter", side_effect=AssertionError("Unexpected SSH")))
        self.serial = self.enterContext(patch.object(self.owner.nano, "connect", side_effect=AssertionError("Nano access")))
        self.enterContext(patch.object(self.owner.nano, "require_idle", side_effect=AssertionError("Nano access")))
        self.runner.mode = self.owner.mode = "hardware"
        self.service = Service(self.runner, mcp_only=True)
        self.mcp = experiment_server(self.service)
        self.prompts = []

    async def accept(self, message, *args, **kwargs):
        self.prompts.append(message)
        return {"laser_off": True, "value": True}

    def test_laser_off_is_operator_input_bound_to_revision_and_device_session(self):
        async def check():
            async with Client(self.mcp) as client:
                preview = (await client.call_tool("preview_circle", CIRCLE)).structured_content
                rid = preview["run_id"]
                approval = await self.mcp.get_tool("approve_revision")
                self.assertNotIn("laser_off", approval.parameters["properties"])
                ctx = SimpleNamespace(_is_modern_protocol=lambda: True, input_responses={})
                request = await approval.fn(rid, 1, ctx)
                self.assertIsInstance(request, InputRequiredResult)
                key, = request.input_requests
                schema = request.input_requests[key].params.requested_schema
                self.assertEqual(set(schema["required"]), {"laser_off", "value"})
                self.assertNotIn("default", schema["properties"]["laser_off"])
                self.assertIn("checked locally", schema["properties"]["laser_off"]["title"])
                for content in ({"value": True}, {"value": True, "laser_off": False},
                                {"value": True, "laser_off": "true"}, {"value": False, "laser_off": True}):
                    ctx.input_responses = {key: ElicitResult(action="accept", content=content)}
                    self.assertFalse((await approval.fn(rid, 1, ctx))["approved"])
                    self.assertFalse(self.runner.tick())
                    self.assertNotIn("laser_off_review", self.runner.store.get(rid))
                with self.assertRaisesRegex(ValueError, "laser emission"):
                    self.runner.control("approve", rid, revision=1, isolation_confirmed=True,
                                        shutdown_confirmed=True, raman_confirmed=True)
                revised = (await client.call_tool("revise_motion_preview", {
                    "run_id": rid, "revision": 1, "speeds": {"xy_mm_s": 15, "z_mm_s": 15},
                })).structured_content
                self.assertEqual(revised["revision"], 2)
                yes = ElicitResult(action="accept", content={"laser_off": True, "value": True})
                ctx.input_responses = {key: yes}
                fresh = await approval.fn(rid, 2, ctx)
                key2, = fresh.input_requests
                self.assertNotEqual(key2, key)
                self.assertFalse(self.runner.tick())
                ctx.input_responses = {key2: yes}
                await approval.fn(rid, 2, ctx)
                state = self.runner.store.snapshot(rid)
                record = state["laser_off_review"]
                self.assertEqual(record["revision"], 2)
                self.assertEqual(record["device_proof"], state["plan"]["device_proof"])
                self.assertTrue(record["operator_reports_emission_off"])
                self.assertIs(record["emission_readback"], False)
                self.assertEqual([e["detail"] for e in state["events"] if e["kind"] == "laser_off_review"], [record])
                status = (await client.call_tool("run_status", {"run_id": rid})).structured_content
                self.assertTrue(status["laser_off_review"]["operator_reports_emission_off"])
                self.assertIs(status["laser_off_review"]["emission_readback"], False)
                self.assertNotIn("request_key", status["laser_off_review"])
                # A signed plan and a permit still cannot drive hardware outside the active leg.
                with self.assertRaisesRegex(ValueError, "laser-off confirmation"):
                    self.owner.call("move", {"plan": state["plan"], "leg": state["plan"]["routes"][0]["leg"],
                                             **self.owner.call("permit", {})})
                with patch.object(self.runner, "motion_session", "restarted"):
                    with patch.object(self.devices, "call", side_effect=AssertionError("issued a device permit")):
                        self.assertTrue(self.runner.tick())
                result = self.runner.store.get(rid)
                self.assertEqual(result["status"], "blocked")
                self.assertIsNone(result["uncertain"])
                self.assertIn("laser-off", result["question"])
                self.assertFalse(self.printer.submitted_scripts)
        asyncio.run(check())

    def test_pause_needs_a_fresh_local_check_before_remaining_route_without_replaying(self):
        async def check():
            async with Client(self.mcp) as client:
                preview = (await client.call_tool("preview_circle", dict(CIRCLE, return_home=True))).structured_content
                rid = preview["run_id"]
                approval = await self.mcp.get_tool("approve_revision")
                ctx = SimpleNamespace(_is_modern_protocol=lambda: True, input_responses={})
                first = await approval.fn(rid, 1, ctx)
                key, = first.input_requests
                yes = ElicitResult(action="accept", content={"laser_off": True, "value": True})
                ctx.input_responses = {key: yes}
                await approval.fn(rid, 1, ctx)
                self.assertTrue(self.runner.tick())
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                await client.call_tool("pause_current_run", {})
                resumed = (await client.call_tool("resume_current_run", {})).structured_content
                self.assertEqual(resumed["status"], "awaiting_approval")
                self.assertFalse(self.runner.tick())
                again = await approval.fn(rid, 1, ctx)
                next_key, = again.input_requests
                self.assertNotEqual(next_key, key)
                self.assertIn("Completed steps will not repeat", again.input_requests[next_key].params.message)
                self.assertIn("route leg 2/2 · XYZ 100 / 222 / 200 mm", again.input_requests[next_key].params.message)
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                ctx.input_responses = {next_key: yes}
                await approval.fn(rid, 1, ctx)
                self.assertTrue(self.runner.tick())
                self.assertEqual(self.runner.store.get(rid)["status"], "completed")
                self.assertEqual(len(self.printer.submitted_scripts), 2)
                self.serial.assert_not_called()
        asyncio.run(check())

    def test_no_legacy_boolean_approval_and_no_automatic_beam_check_on_a_normal_move(self):
        async def check():
            async with Client(self.mcp) as client:
                preview = (await client.call_tool("preview_move_axes", {"x": 50, "speeds": SPEEDS})).structured_content
                rid = preview["run_id"]
                self.assertTrue(preview["laser_off_required"])
                self.assertFalse(preview.get("printer_only"))
                with self.assertRaisesRegex(ValueError, "laser emission"):
                    self.service.act(Command(action="approve", run_id=rid, revision=1))
                tool = await self.mcp.get_tool("approve_revision")

                async def unsupported(*args, **kwargs):
                    return SimpleNamespace(action="accept", data=True)

                ctx = SimpleNamespace(_is_modern_protocol=lambda: False, elicit=unsupported)
                self.assertTrue((await tool.fn(rid, 1, ctx))["approval_required"])
                self.assertEqual(self.runner.store.get(rid)["status"], "awaiting_approval")
                self.assertFalse(self.runner.tick())
                self.assertFalse(self.printer.submitted_scripts)
                self.serial.assert_not_called()

        with patch.object(self.owner.lcu_visa, "check", side_effect=AssertionError("VISA access")):
            asyncio.run(check())

    def test_ticket_is_rechecked_immediately_before_motion(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as client:
                preview = (await client.call_tool("preview_circle", CIRCLE)).structured_content
                rid = preview["run_id"]
                await client.call_tool("approve_revision", {"run_id": rid, "revision": 1})

                original = self.owner._guard_motion
                def revoke(plan):
                    original(plan)
                    with self.runner.store.tx():
                        state = self.runner.store.get(rid)
                        state["laser_off_review"]["operator_reports_emission_off"] = False
                        self.runner.store.write(state)

                with patch.object(self.owner, "_guard_motion", side_effect=revoke):
                    self.assertTrue(self.runner.tick())
                result = self.runner.store.get(rid)
                self.assertEqual(result["status"], "blocked")
                self.assertIn("laser-off confirmation", result["question"])
                self.assertFalse(self.printer.submitted_scripts)
                self.serial.assert_not_called()
        asyncio.run(check())

    def test_circle_one_form_covers_every_position_without_home_or_nano(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                preview = (await c.call_tool("preview_circle", CIRCLE)).structured_content
                self.assertTrue(preview["can_request_approval"], preview)
                self.assertTrue(preview["printer_only"])
                rid = preview["run_id"]
                run = self.runner.store.get(rid)
                routes = run["plan"]["routes"]
                self.assertEqual([r["action"] for r in routes], ["circle"])
                trace = routes[0]
                self.assertEqual(trace["start"], [0, 0, 200])
                self.assertEqual(trace["waypoints"][0], [100, 100, 200])
                self.assertEqual(trace["end"], [130, 100, 200])
                self.assertEqual(trace["waypoints"][1], trace["end"])
                self.assertEqual(trace["waypoints"][2], [128.978, 107.765, 200])
                self.assertEqual(trace["waypoints"][-1], trace["end"])
                self.assertEqual(trace["speeds_mm_s"], [30] * 26)
                for x, y, z in trace["waypoints"][1:]:
                    self.assertAlmostEqual(math.hypot(x-100, y-100), 30, delta=0.001)
                    self.assertEqual(z, 200)
                self.assertFalse(self.runner.tick())
                self.assertEqual(self.prompts, [])
                self.assertFalse(self.printer.submitted_scripts)
                with self.assertRaisesRegex(ValueError, "isolation"):
                    self.runner.control("approve", rid, revision=1)
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                self.assertEqual(len(self.prompts), 1)
                self.assertIn(preview["review"], self.prompts[0])
                self.assertTrue(preview["laser_off_required"])
                self.assertIn("laser emission is off", self.prompts[0])
                self.assertIn("including any return", self.prompts[0])
                self.assertIn("physically disconnected", self.prompts[0])
                self.assertIn("USB can stay connected", self.prompts[0])
                self.ports.assert_not_called()
                self.assertIn("One approval for the entire route", self.prompts[0])
                self.assertIn("via center first", self.prompts[0])
                self.assertIn("Continuous circle, no intermediate stops", self.prompts[0])
                self.assertIn("R30 mm · CCW · 24 segments · via center first · 30 mm/s", self.prompts[0])
                self.assertIn("Rim entry and finish XYZ (mm) 130 / 100 / 200", self.prompts[0])
                for route in routes:
                    self.assertTrue(self.runner.tick())
                    self.assertEqual(self.printer.state["motion_report"]["live_position"][:3], route["end"])
                self.assertFalse(self.runner.tick())
                done = self.runner.store.get(rid)
                self.assertEqual(done["status"], "completed", done.get("question"))
                self.assertEqual(done["report"]["position"], [130, 100, 200])
                self.assertEqual(done["report"]["dispenses"], 0)
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                lines = self.printer.submitted_scripts[-1].splitlines()
                self.assertEqual(lines, ["G90", *[f"G1 X{x:.3f} Y{y:.3f} F1800.000000"
                                                  for x, y, _ in trace["waypoints"]], "M400"])
                self.assertEqual(len(self.prompts), 1)
                self.serial.assert_not_called()
                retry = (await c.call_tool("preview_repeat", {"run_id": rid, "speeds": SPEEDS})).structured_content
                self.assertEqual(retry["status"], "awaiting_approval")
                self.assertTrue(retry["printer_only"])
                self.assertEqual(retry["route"]["total"], 1)
                self.assertIn("Continuous circle", retry["review"])
                self.assertNotEqual(retry["run_id"], rid)
                self.assertFalse(self.runner.tick())
        asyncio.run(check())

    def test_default_circle_needs_one_submission_including_same_height_approach(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                params = {k: v for k, v in CIRCLE.items() if k not in ("segments", "visit_center")}
                result = (await c.call_tool("preview_circle", params)).structured_content
                rid = result["run_id"]
                self.assertEqual(result["route"]["total"], 1)
                self.assertIn("96 segments", result["review"])
                self.assertLess(len(result["review"]), 700)
                revised = (await c.call_tool("revise_motion_preview", {
                    "run_id": rid, "revision": 1, "speeds": {"xy_mm_s": 25, "z_mm_s": 15},
                })).structured_content
                self.assertIn("96 segments · 25 mm/s", revised["review"])
                self.assertFalse(self.printer.submitted_scripts)
                await c.call_tool("approve_revision", {"run_id": rid, "revision": revised["revision"]})
                self.assertTrue(self.runner.tick())
                self.assertFalse(self.runner.tick())
                self.assertEqual(self.runner.store.get(rid)["status"], "completed")
                self.assertEqual(len(self.prompts), 1)
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                script = self.printer.submitted_scripts[0]
                self.assertEqual(script.count("F1500.000000"), 97)
                self.assertEqual(script.count("M400"), 1)
                self.assertEqual(self.printer.state["toolhead"]["position"][:3], [130, 100, 200])
                self.serial.assert_not_called()
        asyncio.run(check())

    def test_changed_height_separates_verified_entry_from_rim_and_home(self):
        self.printer.state = _project(self.printer.state, [0, 0, 5])

        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                params = dict(CIRCLE, visit_center=False, return_home=True, speeds={"xy_mm_s": 30, "z_mm_s": 5})
                result = (await c.call_tool("preview_circle", params)).structured_content
                rid = result["run_id"]
                entry, trace, home = self.runner.store.get(rid)["plan"]["routes"]
                self.assertEqual(entry["waypoints"], [[0, 0, 200], [130, 100, 200]])
                self.assertEqual(entry["speeds_mm_s"], [5, 30])
                self.assertEqual(trace["start"], trace["end"])
                self.assertEqual(len(trace["waypoints"]), 24)
                self.assertEqual(home["end"], [100, 222, 200])
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                for _ in range(3):
                    self.assertTrue(self.runner.tick())
                self.assertEqual(self.runner.store.get(rid)["status"], "completed")
                self.assertEqual(len(self.prompts), 1)
                approach, rim, home = self.printer.submitted_scripts
                self.assertEqual(approach.count("M400"), 2)
                self.assertEqual(rim.count("M400"), 1)
                self.assertEqual(rim.count("G1 "), 24)
                self.assertNotIn(" Z", rim)
                self.assertIn("X100.000 Y222.000", home)
        asyncio.run(check())

    def test_raman_circle_translates_center_and_binds_every_vertex_to_approval(self):
        step = {"action": "circle", "tool": "raman", "center_xyz": [100, 100, 200], "radius_mm": 30}
        args = {"steps": [step], "without_nano": True, "return_home": False, "speeds": SPEEDS,
                "purpose": "custom_cycle", "run_id": "dry"}
        with patch.object(self.owner, "_raman_offset", return_value=([5, -10], "fixture")):
            plan = self.owner.call("preview", args)
            route = plan["routes"][0]
            self.assertEqual(route["circle"]["center_xyz"], [95, 110, 200])
            self.assertEqual(route["tool_target"], [100, 100, 200])
            self.assertEqual(route["end"], [125, 110, 200])
            self.owner._validate(plan)
            for field in ("waypoints", "circle", "speeds_mm_s"):
                changed = copy.deepcopy(plan)
                data = changed["routes"][0][field]
                if field == "circle":
                    data["radius_mm"] += 1
                elif field == "waypoints":
                    data[25][0] += 1
                else:
                    data[25] += 1
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "differs"):
                    self.owner._validate(changed)
        self.assertFalse(self.printer.submitted_scripts)

    def test_isolated_trace_cannot_hide_a_device_action_or_bypass_clearance(self):
        trace = {"action": "circle", "tool": "nozzle", "center_xyz": [100, 100, 20], "radius_mm": 30}
        for other in [{"action": "pump", "channel": 1, "target_xy": [100, 100],
                               "power_pct": 50, "seconds": 1}, {"action": "camera_pair"}]:
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "Printer-only"):
                self.runner.create("dry", "en", protocol="custom_cycle", steps=[trace, other], speeds=SPEEDS, without_nano=True)
        with self.assertRaisesRegex(ValueError, "at least 20"):
            Command(action="custom_cycle", steps=[dict(trace, center_xyz=[100, 100, 5])])
        self.assertFalse(self.runner.store.runs())
        self.assertFalse(self.printer.submitted_scripts)

    def test_waypoints_queue_an_open_path_and_split_only_at_height_change(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                points = [[10, 10, 200], [40, 30, 200], [10, 50, 200], [23, 45, 30], [45, 70, 30], [40, 80, 30]]
                preview = (await c.call_tool("preview_waypoints", dict(DRY, targets_xyz=points))).structured_content
                rid = preview["run_id"]
                self.assertEqual(preview["review"].count("Continuous path"), 2)
                routes = self.runner.store.get(rid)["plan"]["routes"]
                self.assertEqual([r["action"] for r in routes], ["path", "move", "path"])
                self.assertEqual(routes[0]["waypoints"], points[:3])
                self.assertEqual(routes[1]["waypoints"], [[23, 45, 200], [23, 45, 30]])
                self.assertEqual(routes[2]["waypoints"], points[4:])
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                for _ in routes:
                    self.assertTrue(self.runner.tick())
                self.assertEqual([s.count("M400") for s in self.printer.submitted_scripts], [1, 2, 1])
                self.assertEqual(self.runner.store.get(rid)["report"]["position"], points[-1])
                self.assertEqual(len(self.prompts), 1)
        asyncio.run(check())

    def test_normal_route_must_be_explicitly_revised_for_isolation(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                with patch.object(self.owner, "_pump_status", return_value={"connected": False}):
                    first = (await c.call_tool("preview_waypoints", dict(DRY, without_nano=False, continuous=False))).structured_content
                rid = first["run_id"]
                self.assertFalse(first["can_request_approval"])
                self.assertIn("cyclePumpUnavailable", [b["code"] for b in first["blockers"]])
                revised = (await c.call_tool("revise_motion_preview", {
                    "run_id": rid, "revision": 1, "without_nano": True
                })).structured_content
                self.assertEqual(revised["revision"], 2)
                self.assertTrue(revised["can_request_approval"])
                self.assertTrue(revised["printer_only"])
                self.assertEqual(revised["route"]["total"], 3)
                with self.assertRaisesRegex(ValueError, "revision"):
                    self.runner.control("approve", rid, revision=1, isolation_confirmed=True)
                self.assertFalse(self.prompts)
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 2})
                self.runner.tick()
                with patch.object(self.owner.nano, "interrupt", object()):
                    with self.assertLogs("fastmcp.server.server", level="ERROR"):
                        self.runner.tick()
                self.assertEqual(self.runner.store.get(rid)["status"], "blocked")
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                self.assertEqual(len(self.prompts), 1)
                self.serial.assert_not_called()
        asyncio.run(check())

    def test_refuse_mixed_actions_before_reservation(self):
        move = {"action": "move", "tool": "nozzle", "target_xyz": POINTS[0]}
        for step in [{"action": "droplet", "target_xy": [100,100], "channel": 1},
                     {"action": "pump", "target_xy": [100,100], "channel": 1, "seconds": 1, "power_pct": 50},
                     {"action": "spectrum", "target_xyz": POINTS[0], "integration_ms": 5},
                     {"action": "capture"}, {"action": "camera_pair"}]:
            for opt in [{"without_nano": True}, {"return_home": False}]:
                with self.subTest(step=step, opt=opt), self.assertRaises(ValueError):
                    self.service.act(Command(action="custom_cycle", steps=[move, step], **opt))
                with self.assertRaises(ValueError):
                    self.owner.call("preview", {"run_id":"dry", "purpose":"custom_cycle",
                                               "steps":[move, step], "speeds":SPEEDS, **opt})
        self.assertFalse(self.runner.store.runs())
        self.assertFalse(self.printer.submitted_scripts)

    def test_cycle_uses_one_approval_with_default_return_home(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                steps = [{"action": "move", "tool": "nozzle", "target_xyz": pt} for pt in POINTS]
                preview = (await c.call_tool("preview_cycle", {"steps": steps, "speeds": SPEEDS,
                                                               "without_nano": True})).data
                run = preview["run"]
                self.assertEqual(run["plan"]["steps"][-1]["action"], "home")
                self.assertTrue(run["plan"]["printer_only"])
                await c.call_tool("approve_revision", {"run_id":run["id"], "revision":run["revision"]})
                self.assertEqual([r["action"] for r in run["plan"]["routes"]], ["path", "home"])
                for _ in range(2):
                    self.assertTrue(self.runner.tick())
                self.assertEqual(self.printer.submitted_scripts[0].count("M400"), 1)
                self.assertEqual(self.runner.store.get(run["id"])["report"]["position"], [100,222,200])
                self.assertEqual(len(self.prompts), 1)
                self.serial.assert_not_called()
        asyncio.run(check())

    def test_changed_plan_or_session_and_reserved_desk_are_blocked(self):
        args = {"steps":[{"action":"move","tool":"nozzle","target_xyz":p} for p in POINTS],
                "without_nano": True, "speeds": SPEEDS, "purpose": "custom_cycle", "run_id":"test"}
        with patch.object(self.owner, "desk_reserved", True):
            blocked = self.owner.call("preview", args)
        self.assertIn("cycleIsolationRequired", blocked["blockers"])
        plan = self.owner.call("preview", args)
        for field in ["routes", "steps", "without_nano", "speeds"]:
            mutated = copy.deepcopy(plan)
            if field == "routes":
                mutated[field][1]["end"][0] += 5
            elif field == "steps":
                mutated[field][1]["target_xyz"][0] += 5
            elif field == "without_nano":
                mutated[field] = False
            else:
                mutated[field]["xy_mm_s"] = 10
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.owner._validate(mutated)
        self.owner.standalone_session = "other-session"
        with self.assertRaisesRegex(ValueError, "session"):
            self.owner._validate(plan)
        self.assertFalse(self.printer.submitted_scripts)

    def test_declined_circle_stays_pending_and_can_be_cancelled(self):
        async def decline(message, *args, **kwargs):
            self.prompts.append(message)
            return {"laser_off": True, "value": False}

        async def check():
            async with Client(self.mcp, elicitation_handler=decline) as c:
                first = (await c.call_tool("preview_circle", dict(CIRCLE, clockwise=True, visit_center=False,
                                                                   return_home=True))).structured_content
                params = {"run_id":first["run_id"], "revision":first["revision"]}
                self.assertIn("R30 mm · CW · 24 segments", first["review"])
                trace = self.runner.store.get(first["run_id"])["plan"]["routes"][0]
                self.assertEqual(trace["waypoints"][1], [128.978, 92.235, 200])
                self.assertIn("Move to home position", first["review"])
                await c.call_tool("approve_revision", params)
                self.assertEqual(len(self.prompts), 1)
                self.assertFalse(self.runner.tick())
                self.assertEqual(self.runner.store.get(params["run_id"])["status"], "awaiting_approval")
                await c.call_tool("cancel_preview", params)
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("approve_revision", params)
                self.assertFalse(self.printer.submitted_scripts)
        asyncio.run(check())

    def test_missing_speeds_and_invalid_geometry_cannot_start(self):
        async def check():
            async with Client(self.mcp) as c:
                missing = (await c.call_tool("preview_circle", dict(CIRCLE, speeds=None))).structured_content
                self.assertTrue(missing["speeds_required"])
                self.assertFalse(self.runner.store.runs())
                with self.assertLogs("fastmcp.server.server", level="ERROR"), self.assertRaises(ToolError):
                    await c.call_tool("preview_circle", dict(CIRCLE, radius_mm=0.00001))
                self.assertFalse(self.runner.store.runs())
                # Derive a rim crossing from the mock machine's actual travel envelope.
                xmin = self.printer.state["toolhead"]["axis_minimum"][0]
                with self.assertLogs("fastmcp.server.server", level="ERROR"):
                    out = (await c.call_tool("preview_circle", dict(CIRCLE, center_xyz=[xmin+20,100,200]))).structured_content
                self.assertEqual(out["status"], "blocked")
                self.assertIn("outside allowed travel bounds", out["question"])
                self.assertFalse(self.runner.tick())
                self.assertFalse(self.printer.submitted_scripts)
        asyncio.run(check())

    def test_stop_between_points_prevents_remaining_travel(self):
        async def check():
            async with Client(self.mcp, elicitation_handler=self.accept) as c:
                p = (await c.call_tool("preview_waypoints", dict(DRY, continuous=False))).structured_content
                await c.call_tool("approve_revision", {"run_id":p["run_id"], "revision":p["revision"]})
                self.runner.tick()
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                await c.call_tool("stop_current_run", {})
                self.assertFalse(self.runner.tick())
                self.assertEqual(self.runner.store.get(p["run_id"])["status"], "stopped")
                self.assertEqual(len(self.printer.submitted_scripts), 1)
                self.serial.assert_not_called()
        asyncio.run(check())
