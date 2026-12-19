"""Exercise public chat actions through MCP and the private device client in simulation."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from lab_runtime.api import Service, app_for, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist
from lab_runtime.tool_catalog import CATEGORIES, GROUPS

SPEEDS = {"xy_mm_s": 30, "z_mm_s": 15}
RECIPE = {"material": "water", "power_pct": 60, "seconds": 1.0}


class OperatorTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = DeviceClient("simulation", root)
        self.dev = self.client.owner
        self.printer = self.dev.printer
        self.printer.state = _project(self.printer.state, [110, 110, 5])
        self.runner = Runner(root, "simulation", self.client, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.service = Service(self.runner, mcp_only=True, viewer_url="http://127.0.0.1:8888/live")
        self.mcp = experiment_server(self.service)
        self.enterContext(patch.object(self.dev.nano, "connect", side_effect=AssertionError("Unexpected Nano")))
        self.enterContext(patch("lab_runtime.devices.SSHPrinter", side_effect=AssertionError("Unexpected SSH")))

    def mesh(self):
        self.printer.state["bed_mesh"] = {
            "profile_name": "saved", "profiles": {"saved": {"points": [[.05]]}},
            "mesh_matrix": [[.05]], "probed_matrix": [[.05]],
        }

    def finish(self, rid):
        for _ in range(40):
            if not self.runner.tick():
                break
        run = self.runner.store.get(rid)
        self.assertEqual(run["status"], "completed", run.get("question"))
        return run

    def test_inventory_and_command_discovery(self):
        async def check():
            async with Client(self.mcp) as c:
                names = {t.name for t in await c.list_tools()}
                self.assertEqual(names, set(CATEGORIES) - {"open_instrument_controls", "close_instrument_controls"})
                self.assertEqual(len(CATEGORIES), sum(len(s.split()) for s in GROUPS.values()))
                for private in ("permit", "move", "dispense", "clear_motion_mesh", "acquire_spectrum", "shell"):
                    self.assertNotIn(private, names)
                with patch.object(self.client, "call", side_effect=AssertionError("device probe")):
                    menu = (await c.call_tool("lab_commands", {})).data
                    self.assertEqual(set(sum(menu["commands"].values(), [])), names)
                    result = (await c.call_tool("lab_commands", {"category":"cameras", "search":"live", "details":True})).data
                    self.assertIn("live_camera_view", [t["tool"] for t in result["commands"]["cameras"]])
                    self.assertIsNone((await c.call_tool("reservation_status", {})).data["reservation"])
                with patch.object(self.client, "call", wraps=self.client.call) as spy:
                    for name, device in [("list_pump_ports", "pump"), ("list_cameras", "cameras"),
                                         ("list_spectrometers", "raman")]:
                        await c.call_tool(name, {})
                        spy.assert_called_once_with("inventory", {"device": device})
                        spy.reset_mock()
                    for name, device in [("printer_status","printer"), ("pump_status","pump"),
                                         ("raman_status","raman"), ("camera_status","cameras")]:
                        await c.call_tool(name, {"refresh":True})
                        spy.assert_called_once_with("status", {"include":[device],"refresh":True})
                        spy.reset_mock()
                    self.assertEqual((await c.call_tool("printer_position", {})).data["xyz_mm"], [110,110,5])
                    self.assertFalse((await c.call_tool("bed_mesh_status", {})).data["bed_mesh"]["active"])
                self.assertEqual(self.runner.store.runs(), [])
        asyncio.run(check())

    def test_viewer_is_local_and_static(self):
        async def check():
            async with Client(self.mcp) as c:
                with patch("webbrowser.open_new_tab", return_value=True) as launch:
                    result = (await c.call_tool("live_camera_view", {})).data
                    launch.assert_not_called()
                    self.assertEqual(result["uri"], self.service.viewer_url)
                    self.assertTrue(Path(result["path"]).is_file())
                    await c.call_tool("live_camera_view", {"open_browser":True})
                    launch.assert_called_once_with(self.service.viewer_url)
        with patch.object(self.client,"call",side_effect=AssertionError("device probe")):
            asyncio.run(check())
            with TestClient(app_for(self.runner,worker=False,mcp_only=True,port=8888)) as client:
                page = client.get("/live")
                self.assertEqual(page.status_code, 200)
                self.assertIn("Connect camera 2", page.text)
                self.assertIn("connect-src 'none'", page.text)
                self.assertIn("microphone=()", page.headers["permissions-policy"])
                self.assertEqual(client.get("/live", headers={"host":"other.example"}).status_code, 403)
                self.assertEqual(client.get("/api/status").status_code, 404)
                self.assertEqual(client.post("/live").status_code, 405)

    def test_locations_and_calibration(self):
        async def check():
            async with Client(self.mcp) as c:
                with patch.object(self.dev, "_state", side_effect=AssertionError("printer probe")):
                    summary = (await c.call_tool("calibration_summary", {})).data
                    self.assertEqual(summary["home_xyz_mm"], [100,222,200])
                    self.assertEqual(summary["tools"]["pump_1"]["default_z_mm"], 20)
                    pos = (await c.call_tool("pump_position", {"channel":1,"target_xy":[100,101]})).data
                    result = (await c.call_tool("tool_locations", {"printer_xyz":[*pos["printer_xy_mm"],20]})).data
                    self.assertEqual(result["tools"]["pump_1"]["bed_xy_mm"], [100,101])
                    self.assertFalse(result["route_checked"])
                where = (await c.call_tool("tool_locations", {"tools":["nozzle"]})).data
                self.assertEqual(where["tools"]["nozzle"]["bed_xy_mm"], [110,110])
        asyncio.run(check())

    def test_partial_axes_revision_is_exact_and_mesh_changes_block_execution(self):
        self.mesh()
        async def check():
            async with Client(self.mcp) as c:
                ask = (await c.call_tool("preview_move_axes", {"z":7})).structured_content
                self.assertTrue(ask["speeds_required"])
                self.assertEqual(self.runner.store.runs(), [])
                first = (await c.call_tool("preview_move_axes", {"z":7, "speeds":SPEEDS})).structured_content
                self.assertFalse(first["can_request_approval"])
                key = {"run_id": first["run_id"], "revision": first["revision"]}
                revised = (await c.call_tool("revise_motion_preview", {**key,"clear_saved_mesh":True})).data
                self.assertTrue(revised["can_request_approval"])
                self.assertIn("Unload", revised["review"])
                self.assertEqual(revised["revision"],first["revision"]+1)
                for name in ("approve_revision","cancel_preview"):
                    with self.assertLogs("fastmcp.server.server",level="ERROR"), self.assertRaises(ToolError):
                        await c.call_tool(name, key)
                rid = first["run_id"]
                plan = self.runner.store.get(rid)["plan"]
                self.assertEqual(plan["routes"][0]["end"], [110,110,7])
                self.assertEqual(self.printer.state["bed_mesh"]["profile_name"],"saved")
                self.printer.state["bed_mesh"]["profile_name"] = "changed"
                with self.assertRaises(ValueError):
                    self.dev._move(plan, "manual_move", self.dev.generation)
                self.mesh()
                initial = self.printer.state
                self.printer.state = _project(initial, [109,110,5])
                with self.assertRaisesRegex(ValueError,"changed"):
                    self.dev._move(plan, "manual_move", self.dev.generation)
                self.assertEqual(self.printer.state["bed_mesh"]["profile_name"],"saved")
                self.printer.state = initial
                await c.call_tool("approve_revision", {"run_id":rid,"revision":revised["revision"]})
                run = self.finish(rid)
                self.assertEqual(run["report"]["position"],[110,110,7])
                self.assertIn("saved",self.printer.state["bed_mesh"]["profiles"])
        asyncio.run(check())

    def test_previews_are_pump_off_and_releasable_without_motion(self):
        async def check():
            async with Client(self.mcp) as c:
                for name,args in [
                        ("preview_camera_position",{}), ("preview_raman_position",{"target_xyz":[100,100,5]}),
                        ("preview_pump_position",{"channel":1,"target_xy":[100,100]}),
                        ("preview_waypoints",{"targets_xyz":[[100,100,10],[110,100,10]]}),
                        ("preview_camera_capture",{}), ("preview_camera_capture", {"registered":True})]:
                    result = (await c.call_tool(name, {**args, "speeds":SPEEDS})).structured_content
                    self.assertEqual(result["status"],"awaiting_approval",name)
                    review = (await c.call_tool("show_run_review", {})).data
                    self.assertEqual(result["run_id"],review["run_id"])
                    self.assertIn("review",review)
                    plan = self.runner.store.get(result["run_id"])["plan"]
                    self.assertFalse(any(r.get("dose_after_arrival") for r in plan["routes"]))
                    await c.call_tool("cancel_preview",{"run_id":review["run_id"],"revision":review["revision"]})
                self.assertEqual((await c.call_tool("printer_position",{})).data["xyz_mm"],[110,110,5])
        asyncio.run(check())

    def test_drops_sequence_repeat_and_reports(self):
        async def check():
            async with Client(self.mcp) as c:
                settings = (await c.call_tool("preview_droplet",{"channel":3})).structured_content
                self.assertEqual(settings["channels"],[3])
                self.assertFalse(self.runner.store.runs())
                drop = (await c.call_tool("preview_droplet",{"channel":3,"recipe":RECIPE})).structured_content
                self.assertIn("water", drop["review"])
                self.assertIn("60%",drop["review"])
                await c.call_tool("cancel_preview",{"run_id":drop["run_id"],"revision":1})
                sequence = {"channels":[1,4,1],"target_xy":[100,100],"photo_after":True}
                request = (await c.call_tool("preview_pump_sequence", sequence)).structured_content
                self.assertTrue(request["speeds_required"])
                self.assertEqual(request["channels"],[1,4])
                sequence.update(speeds=SPEEDS,droplet_settings={"1":RECIPE,"4":{**RECIPE,"seconds":.5}})
                run = (await c.call_tool("preview_pump_sequence",sequence)).structured_content
                rid = run["run_id"]
                self.assertEqual(run["status"],"awaiting_approval")
                await c.call_tool("approve_revision",{"run_id":rid,"revision":1})
                await c.call_tool("pause_current_run",{})
                self.assertFalse(self.runner.tick())
                self.assertEqual((await c.call_tool("resume_current_run",{})).data["status"],"running")
                finished = self.finish(rid)
                self.assertEqual(finished["report"]["dispenses"],3)
                self.assertEqual((await c.call_tool("experiment_report",{})).data["report"]["position"],[100,222,200])
                events = (await c.call_tool("experiment_events",{"limit":2})).data["events"]
                earlier = (await c.call_tool("experiment_events",{"before":events[-1]["seq"]})).data["events"]
                self.assertLess(earlier[0]["seq"],events[-1]["seq"])
                self.assertNotIn("detail",earlier[0])
                self.assertEqual((await c.call_tool("list_camera_captures",{})).data["captures"][0]["run_id"],rid)
                missing = (await c.call_tool("preview_repeat",{"run_id":rid})).structured_content
                self.assertTrue(missing["speeds_required"])
                self.assertEqual(missing["channels"],[1,4])
                recipes = {"1":{**RECIPE,"material":"new liquid"},"4":RECIPE}
                repeat = (await c.call_tool("preview_repeat",{"run_id":rid,"speeds":SPEEDS,
                                                           "droplet_settings":recipes})).structured_content
                self.assertNotEqual(rid,repeat["run_id"])
                self.assertIn("new liquid",repeat["review"])
                self.assertEqual(repeat["status"],"awaiting_approval")
                self.assertFalse((await c.call_tool("delete_experiment_chat",{"run_id":rid})).structured_content["deleted"])
        asyncio.run(check())

    def test_outputs_and_scoped_stops(self):
        async def check():
            async with Client(self.mcp) as c:
                off = (await c.call_tool("stop_pump",{"channel":2})).data
                self.assertTrue(off["device"]["acknowledged"])
                self.assertEqual(off["device"]["channel"],2)
                run = (await c.call_tool("preview_droplet",{"channel":2,"recipe":RECIPE})).structured_content
                rid = run["run_id"]
                await c.call_tool("approve_revision",{"run_id":rid,"revision":1})
                with self.runner.store.tx():
                    active = self.runner.store.get(rid)
                    active["ticket"] = {"stage":"dispense","id":"pause-test"}
                    self.runner.store.write(active)
                await c.call_tool("stop_pump",{"channel":1})
                self.assertEqual(self.runner.store.get(rid)["status"],"running")
                await c.call_tool("stop_pump",{"channel":2})
                self.assertEqual(self.runner.store.get(rid)["uncertain"],"dispense")
                self.assertTrue((await c.call_tool("resume_current_run",{})).data["uncertain"])
        asyncio.run(check())

    def test_detector_and_motion_cancellation_and_analysis(self):
        async def check():
            async with Client(self.mcp) as c:
                for kind,stop,other,kwargs,stage in [
                        ("preview_move_axes","stop_motion","stop_spectrum",{"z":8,"speeds":SPEEDS},"manual_move"),
                        ("preview_spectrum","stop_spectrum","stop_motion",{"integration_ms":2},"acquire_spectrum")]:
                    result = (await c.call_tool(kind,kwargs)).structured_content
                    rid = result["run"]["id"] if "run" in result else result["run_id"]
                    await c.call_tool("approve_revision",{"run_id":rid,"revision":1})
                    self.assertFalse((await c.call_tool(other,{})).data["stop_requested"])
                    with self.runner.store.tx():
                        active = self.runner.store.get(rid)
                        active["ticket"] = {"stage":stage,"id":"in-flight"}
                        self.runner.store.write(active)
                    with patch.object(self.client,"call",return_value={"cancel_requested":True}) as spy:
                        stopped = (await c.call_tool(stop,{})).data
                        self.assertEqual(stopped["uncertain"],stage)
                        self.assertEqual(spy.call_args_list[0].args[0],stop)
                    with self.runner.store.tx():
                        active = self.runner.store.get(rid)
                        active["ticket"] = None
                        self.runner.store.write(active)
                    await c.call_tool("reconcile_interruption",{"run_id":rid,"operator_observation":"Simulation cleared"})
                result = (await c.call_tool("preview_spectrum",{"integration_ms":10,"excitation_nm":785})).data
                rid=result["run"]["id"]
                await c.call_tool("approve_revision",{"run_id":rid,"revision":1})
                self.finish(rid)
                record = (await c.call_tool("list_spectra",{})).data["spectra"][0]
                self.assertTrue(record["synthetic"])
                with patch.object(self.client, "call",side_effect=AssertionError("hardware access")):
                    peaks = (await c.call_tool("spectrum_peaks",{"min_prominence":5,"limit":2})).data
                    self.assertEqual(peaks["spectrum_id"],record["spectrum_id"])
                    self.assertIn("raman_shift_cm_inverse",peaks["peaks"][0])
                    self.assertLessEqual(len(peaks["peaks"]),2)
                    shifted = (await c.call_tool("convert_raman_axis",{"excitation_nm":785,"values":[785,810]})).data
                    self.assertEqual(shifted["raman_shift_cm_inverse"][0],0)
                    wave = (await c.call_tool("convert_raman_axis",{"excitation_nm":785,
                        "values":shifted["raman_shift_cm_inverse"],"from_axis":"raman_shift_cm_inverse"})).data
                    self.assertAlmostEqual(wave["wavelength_nm"][1],810)
        asyncio.run(check())

    def test_brightness_change_returns_new_pair(self):
        async def check():
            async with Client(self.mcp) as c:
                first = (await c.call_tool("camera_view",{"exposure_log2_s":-7})).structured_content
                result = (await c.call_tool("raise_camera_exposure",{"stops":1})).structured_content
                self.assertEqual(result["exposure_log2_s"],[-6,-6])
                self.assertNotEqual(first["capture_id"],result["capture_id"])
                self.assertEqual(len((await c.call_tool("list_camera_captures",{})).data["captures"]),2)
                for name in ("detect_markers","detect_glass","detect_droplets"):
                    evidence = (await c.call_tool(name,{"source":"latest"})).structured_content
                    self.assertEqual(evidence["capture_id"],result["capture_id"])
                    self.assertIn("analysis_error",evidence)
        asyncio.run(check())
