"""Controller discovery must never send bytes. All emission tests use the simulator."""

import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from lab_runtime import spectra
from lab_runtime.api import Service, experiment_server
from lab_runtime.cycle import SpectrumSettings
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.hardware.laser import Laser, SIM_CONTROLLER
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def adapter(port="COM10", serial="TEST-A", vid=0x0403, pid=0x6001):
    return SimpleNamespace(device=port, serial_number=serial, vid=vid, pid=pid, description="USB Serial Port")


EXPOSURE = {"controller_id": SIM_CONTROLLER, "power_pct": 25}
SETTINGS = {"integration_ms": 50, "averages": 2, "excitation_nm": 785, "laser": EXPOSURE}
STEP = {"action": "spectrum", "target_xyz": [100, 100, 15], **SETTINGS}
SPEEDS = {"xy_mm_s": 10, "z_mm_s": 5}
LABEL = {"adapter_id": "0403:6001:TEST-A", "manufacturer": "Example Lab", "model": "EXAMPLE-785",
         "product": "Example Raman", "serial": "00007"}


class LaserIdentification(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("serial.Serial", side_effect=AssertionError("Serial port opened")))
        self.ports = self.enterContext(patch("lab_runtime.hardware.laser.list_ports.comports"))
        self.enterContext(patch.dict("os.environ", {"LAB_PUMP_PORT": "COM9"}))
        self.ports.return_value = [adapter(), adapter("COM9", "PUMP")]
        self.laser = Laser("hardware")

    def test_cable_match_does_not_assign_or_enable(self):
        result = self.laser.status()
        self.assertEqual(result["emission"], "unknown")
        self.assertEqual(result["interlock"], "unknown")
        self.assertFalse(result["hardware_control_available"])
        self.assertIsNone(result["verified_controller"])
        row = result["usb_serial_ports"][0]
        self.assertEqual((row["vid_pid"], row["adapter_serial"]), ("0403:6001", "TEST-A"))
        start = self.laser.identify(port="COM10")
        key = start["check_id"]
        self.assertEqual(self.laser.identify(check_id=key)["status"], "awaiting_disconnect")
        self.ports.return_value = [adapter("COM9", "PUMP")]
        self.assertEqual(self.laser.identify(check_id=key)["status"], "awaiting_reconnect")
        self.ports.return_value.append(adapter("COM14"))
        end = self.laser.identify(check_id=key)
        self.assertEqual(end["status"], "cable_matched")
        self.assertEqual(end["adapter"]["port"], "COM14")
        self.assertFalse(end["controller_verified"])
        self.assertEqual(self.laser.status(end["adapter"]["adapter_id"])["matched_port"], "COM14")
        self.assertFalse(self.laser.status()["hardware_control_available"])
        with self.assertRaises(ValueError):
            self.laser.identify(check_id=key)

    def test_ambiguous_missing_replaced_or_pump_ports_never_match(self):
        self.assertIsNone(self.laser.status("0403:6001:PUMP")["matched_port"])
        self.assertIsNone(self.laser.status("0403:6001:ABSENT")["matched_port"])
        for port in ("COM9", "COM404"):
            with self.assertRaises(ValueError):
                self.laser.identify(port=port)
        for invalid in ([adapter(serial=None)], [adapter(), adapter("COM12")]):
            self.ports.return_value = invalid
            self.assertIsNone(self.laser.status("0403:6001:TEST-A")["matched_port"])
            with self.assertRaises(ValueError):
                self.laser.identify(port="COM10")
        self.ports.return_value = [adapter(), adapter("COM9", "PUMP")]
        key = self.laser.identify(port="COM10")["check_id"]
        self.ports.return_value = []
        self.assertEqual(self.laser.identify(check_id=key)["status"], "inconclusive")
        self.ports.return_value = [adapter()]
        key = self.laser.identify(port="COM10")["check_id"]
        self.ports.return_value = []
        self.laser.identify(check_id=key)
        self.ports.return_value = [adapter(serial="OTHER")]
        self.assertEqual(self.laser.identify(check_id=key)["status"], "inconclusive")

    def test_expiry_and_scan_failure(self):
        with patch("lab_runtime.hardware.laser.time.monotonic", side_effect=[1, 302]):
            key = self.laser.identify(port="COM10")["check_id"]
            with self.assertRaisesRegex(ValueError, "expired"):
                self.laser.identify(check_id=key)
        self.ports.side_effect = OSError()
        self.assertIn("USB inventory unavailable.", self.laser.status()["blockers"])
        with self.assertRaises(OSError):
            self.laser.identify(port="COM10")

    def test_invalid_exposure_requests(self):
        for bad in ({"power_pct": True}, {"power_pct": 0}, {"power_pct": 101},
                    {"power_pct": 20.25}, {"port": "COM10"}, {"duration_ms": 1},
                    {"controller_id": "newline\ncommand"}):
            with self.assertRaises(ValidationError):
                SpectrumSettings.model_validate({**SETTINGS, "laser": {**EXPOSURE, **bad}})
        for bad in ({"excitation_nm": 532}, {"excitation_nm": None}, {"integration_ms": float("inf")},
                    {"integration_ms": 30001}, {"averages": 0}):
            with self.assertRaises(ValidationError):
                SpectrumSettings.model_validate({**SETTINGS, **bad})

    def test_usb_identity_is_never_controller_readback(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        laser = Laser("hardware", root)
        label_path = root / "laser-label.json"
        self.assertEqual(laser.read_controller_id()["status"], "port_required")
        self.assertEqual(laser.read_controller_id("COM10")["status"], "adapter_only")
        label_path.write_text(json.dumps(LABEL), encoding="utf-8")
        out = laser.read_controller_id("COM10")
        self.assertEqual(out["status"], "label_matched")
        self.assertEqual(out["usb_adapter"]["adapter_serial"], "TEST-A")
        self.assertEqual(out["controller_label"]["serial"], "00007")
        self.assertEqual(out["controller_label"]["source"], "local_nameplate_record")
        self.assertIsNone(out["controller_id"])
        self.assertIsNone(out["firmware_id"])
        self.assertEqual(out["emission"], "unknown")
        self.assertEqual(out["interlock"], "unknown")
        for key in ("controller_verified", "serial_port_opened", "hardware_control_available"):
            self.assertFalse(out[key])
        self.ports.return_value = [adapter("COM14"), adapter("COM10", "OTHER")]
        self.assertEqual(laser.read_controller_id()["usb_adapter"]["port"], "COM14")
        self.assertEqual(laser.read_controller_id("COM10")["status"], "adapter_mismatch")
        self.assertIsNone(laser.read_controller_id("COM10")["controller_label"])
        self.assertFalse(laser.status()["hardware_control_available"])

    def test_untrusted_or_unavailable_port_cannot_inherit_label(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "laser-label.json").write_text(json.dumps(LABEL))
        laser = Laser("hardware", root)
        for ports, port, expected in (
            ([], "COM10", "not_found"),
            ([adapter("COM9")], "COM9", "pump_port"),
            ([adapter(serial=None)], "COM10", "ambiguous"),
            ([adapter(), adapter("COM12")], "COM10", "ambiguous"),
            ([adapter(), adapter(serial="OTHER")], None, "ambiguous"),
            ([adapter(vid=0x1234)], "COM10", "adapter_mismatch"),
            ([adapter(pid=0x9999)], "COM10", "adapter_mismatch"),
            ([adapter("COM11")], "COM10", "not_found"),
        ):
            with self.subTest(port=port, expected=expected):
                self.ports.return_value = ports
                report = laser.read_controller_id(port)
                self.assertEqual(report["status"], expected)
                self.assertIsNone(report["controller_label"])
                self.assertIsNone(report["controller_id"])
        self.ports.side_effect = OSError()
        self.assertEqual(laser.read_controller_id("COM10")["status"], "inventory_unavailable")

    def test_label_is_data_only_and_simulation_skips_inventory(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for invalid in ("not json", "x"*4097, json.dumps({**LABEL, "enable":True}),
                        json.dumps({**LABEL, "serial":"injected\ntext"})):
            (root / "laser-label.json").write_text(invalid)
            self.assertEqual(Laser("hardware", root).read_controller_id("COM10")["status"], "label_invalid")
        self.assertEqual(Laser("simulation", root).read_controller_id("COM10")["status"], "simulation")
        self.ports.assert_not_called()


class LaserMCP(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = DeviceClient("simulation", self.root)
        self.owner = self.devices.owner
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.mcp = experiment_server(Service(self.runner, mcp_only=True))
        self.enterContext(patch("lab_runtime.spectra.collect_spectrum", side_effect=AssertionError("Real detector")))
        self.enterContext(patch("serial.Serial", side_effect=AssertionError("Serial connection")))

    def test_controller_id_tool_is_read_only_and_never_reserves(self):
        async def exercise():
            async with Client(self.mcp) as client:
                name = "read_laser_controller_id"
                schema = next(t for t in await client.list_tools() if t.name == name)
                self.assertTrue(schema.annotations.read_only_hint)
                self.assertEqual(list(schema.input_schema["properties"]), ["port"])
                menu = (await client.call_tool("lab_commands", {"category":"raman", "search":"controller id"})).data
                self.assertIn(name, menu["commands"]["raman"])
                self.assertEqual((await client.call_tool(name, {"port":"COM10"})).data["status"], "simulation")
                (self.root/"laser-label.json").write_text(json.dumps(LABEL))
                with patch.object(self.owner.laser,"mode","hardware"), \
                        patch("lab_runtime.hardware.laser.list_ports.comports", return_value=[adapter()]), \
                        patch.dict("os.environ", {"LAB_PUMP_PORT":"COM9"}):
                    out = (await client.call_tool(name, {"port":"COM10"})).data
                    self.assertEqual(out["controller_label"]["serial"], LABEL["serial"])
                    self.assertEqual((await client.call_tool(name, {})).data["status"], "label_matched")
                    self.assertEqual(self.runner.store.runs(), [])
                    self.assertFalse(list(self.root.rglob("laser-submitted-*")))
        asyncio.run(exercise())

    def test_chat_preview_approval_and_record(self):
        async def exercise():
            async with Client(self.mcp) as c:
                menu = (await c.call_tool("lab_commands", {"category": "raman", "search": "laser"})).data
                for name in ("laser_status", "identify_laser_controller", "preview_laser_spectrum"):
                    self.assertIn(name, menu["commands"]["raman"])
                status = (await c.call_tool("laser_status", {})).data
                self.assertEqual(status["emission"], "simulated_off")
                with self.assertRaises(ToolError):
                    await c.call_tool("preview_laser_spectrum", {"controller_id": "COM10", "power_pct": 25, "integration_ms": 5})
                reply = (await c.call_tool("preview_laser_spectrum", {
                    **EXPOSURE, "integration_ms": 50, "averages": 2})).data
                run = reply["run"]
                for item in ("SIMULATED LASER", SIM_CONTROLLER, "25%", "100 ms", "simulated off", "Printer XYZ"):
                    self.assertIn(item, reply["review"])
                self.assertEqual(run["status"], "awaiting_approval")
                self.assertFalse(self.runner.tick())
                self.assertFalse(list(self.root.rglob("*.csv")))
                with self.assertRaises(ToolError):
                    await c.call_tool("approve_revision", {"run_id": run["id"], "revision": 2})
                await c.call_tool("approve_revision", {"run_id": run["id"], "revision": 1})
                self.assertTrue(self.runner.tick())
                saved = self.runner.store.get(run["id"])
                self.assertEqual(saved["status"], "completed", saved["question"])
                evidence = saved["observations"][0]["laser_exposure"]
                self.assertEqual(evidence, {**EXPOSURE, "duration_ms": 100, "synthetic": True,
                                            "final_state": "simulated_off"})
                self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")
                self.assertEqual(len(list(self.root.rglob("*.csv"))), 1)
                self.assertEqual(len(list(self.root.rglob("laser-submitted-*"))), 1)
        with patch("lab_runtime.hardware.laser.list_ports.comports", side_effect=AssertionError("USB probe")):
            asyncio.run(exercise())

    def test_chat_usb_match_is_passive_and_reusable(self):
        async def exercise():
            async with Client(self.mcp) as c:
                start = (await c.call_tool("identify_laser_controller", {"port": "COM10"})).data
                args = {"check_id": start["check_id"]}
                ports.return_value = []
                out = (await c.call_tool("identify_laser_controller", args)).data
                self.assertEqual(out["status"], "awaiting_reconnect")
                ports.return_value = [adapter("COM12")]
                report = (await c.call_tool("identify_laser_controller", args)).data
                self.assertEqual(report["status"], "cable_matched")
                ports.return_value = [adapter("COM22")]
                reply = (await c.call_tool("laser_status", {"adapter_id": report["adapter"]["adapter_id"]})).data
                self.assertEqual(reply["matched_port"], "COM22")
                self.assertIsNone(reply["verified_controller"])
                self.assertFalse(reply["hardware_control_available"])
                self.assertEqual(self.runner.store.runs(), [])
        with patch.object(self.owner.laser, "mode", "hardware"), patch.dict("os.environ", {"LAB_PUMP_PORT": "COM9"}), \
                patch("lab_runtime.hardware.laser.list_ports.comports", return_value=[adapter()]) as ports:
            asyncio.run(exercise())

    def test_laser_step_in_cycle_does_not_affect_other_steps(self):
        async def exercise():
            async with Client(self.mcp) as c:
                plain = {"action": "spectrum", "target_xyz": [115, 115, 15], "integration_ms": 5}
                r = (await c.call_tool("preview_cycle", {"steps": [STEP, plain], "speeds": SPEEDS})).data
                self.assertIn("SIMULATED LASER", r["review"])
                self.assertIn("detector only", r["review"])
                rid = r["run"]["id"]
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                for _ in range(12):
                    if not self.runner.tick():
                        break
                saved = self.runner.store.get(rid)
                self.assertEqual(saved["status"], "completed", saved["question"])
                first, second = saved["observations"]
                self.assertEqual(first["laser_exposure"]["final_state"], "simulated_off")
                self.assertNotIn("laser_exposure", second)
                self.assertNotIn("laser", second["settings"])
                self.assertEqual(saved["report"]["position"], [100, 222, 200])
        asyncio.run(exercise())

    def preview_args(self):
        plan = self.owner.call("preview", {"purpose": "spectrum", "run_id": "testing", "settings": SETTINGS})
        return {"run_id": "testing", "plan": plan, "leg": "stationary", "generation": self.owner.generation}

    def test_tampering_cancellation_and_pose_change(self):
        args = self.preview_args()
        changed = copy.deepcopy(args)
        changed["plan"]["settings"]["laser"]["power_pct"] = 77
        with self.assertRaisesRegex(ValueError, "differs"):
            self.owner.call("acquire_spectrum", changed)
        changed = copy.deepcopy(args)
        changed["plan"]["laser_pose"]["capture_pose"][2] -= 1
        with self.assertRaisesRegex(ValueError, "differs"):
            self.owner.call("acquire_spectrum", changed)
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.owner.call("acquire_spectrum", {**args, "generation": -1})
        self.owner.printer.state = _project(self.owner.printer.state, [110, 110, 110])
        with self.assertRaisesRegex(ValueError, "Stage moved"):
            self.owner.call("acquire_spectrum", args)
        self.assertFalse(list(self.root.rglob("laser-submitted-*")))

    def pending_run(self):
        run = self.runner.create("laser", protocol="spectrum", spectrum_settings=SETTINGS)
        self.assertTrue(self.runner.tick())
        return self.runner.store.get(run["id"])

    def test_signed_preview_and_approval_without_live_ticket_cannot_start_exposure(self):
        run = self.pending_run()
        args = {"run_id": run["id"], "plan": run["plan"], "leg": "stationary", "generation": self.owner.generation}
        with self.assertRaisesRegex(ValueError, "approved acquisition ticket"):
            self.owner.call("acquire_spectrum", args)
        self.runner.control("approve", run["id"], revision=run["revision"])
        with self.assertRaisesRegex(ValueError, "approved acquisition ticket"):
            self.owner.call("acquire_spectrum", args)
        self.assertFalse(list(self.root.rglob("laser-submitted-*")))

    def test_failure_ends_simulation_and_cannot_replay(self):
        run = self.pending_run()
        self.runner.control("approve", run["id"], revision=run["revision"])
        acquire = self.owner._acquire_spectrum

        def fail(*a):
            self.assertEqual(self.owner.laser.status()["emission"], "simulated_on")
            raise TimeoutError("test detector timeout")

        def retry_under_same_ticket(*args):
            try:
                return acquire(*args)
            except TimeoutError:
                with self.assertRaisesRegex(ValueError, "already been submitted"):
                    acquire(*args)
                raise

        with patch("lab_runtime.spectra._synthetic_scan", side_effect=fail) as scan, \
                patch.object(self.owner, "_acquire_spectrum", side_effect=retry_under_same_ticket):
            self.assertTrue(self.runner.tick())
        scan.assert_called_once()
        failed = self.runner.store.get(run["id"])
        self.assertEqual(failed["status"], "blocked")
        self.assertIn("test detector timeout", failed["question"])
        self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")

    def test_stop_during_scan_discards_incomplete_result(self):
        run = self.pending_run()
        self.runner.control("approve", run["id"], revision=run["revision"])
        scan = spectra._synthetic_scan

        def interrupt(settings):
            self.owner.call("stop_spectrum", {})
            return scan(settings)

        with patch("lab_runtime.spectra._synthetic_scan", side_effect=interrupt):
            self.assertTrue(self.runner.tick())
        failed = self.runner.store.get(run["id"])
        self.assertIn("cancelled", failed["question"])
        self.assertEqual(failed["observations"], [])
        self.assertFalse(list(self.root.rglob("*.csv")))
        self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")

    def test_hardware_denied_before_reservation_or_peripheral_access(self):
        async def exercise():
            async with Client(self.mcp) as c:
                reply = (await c.call_tool("preview_laser_spectrum", {**EXPOSURE, "integration_ms": 10})).data
                self.assertFalse(reply["can_request_approval"])
                self.assertEqual(reply["status"], "blocked")
                move = {"action": "move", "tool": "nozzle", "target_xyz": [110, 110, 20]}
                for tool, args in (("preview_cycle", {"steps": [move, STEP]}),
                                   ("preview_raman_points", {"targets_xyz": [[100, 100, 15]], "settings": SETTINGS})):
                    self.assertEqual((await c.call_tool(tool, args)).data, reply)
        with patch.object(self.runner, "mode", "hardware"), patch.object(self.devices, "call", side_effect=AssertionError):
            asyncio.run(exercise())
            with self.assertRaisesRegex(ValueError, "Physical laser control"):
                self.runner.create("laser", protocol="spectrum", spectrum_settings=SETTINGS)
            with self.assertRaisesRegex(ValueError, "Physical laser control"):
                self.runner.create("cycle", protocol="custom_cycle", steps=[STEP], speeds=SPEEDS)
            self.assertEqual(self.runner.store.runs(), [])
        with patch.object(self.owner, "mode", "hardware"), patch.object(self.owner, "_state", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "Physical laser control"):
                self.owner._custom_stops([STEP], None)
        with self.assertRaisesRegex(ValueError, "Physical laser control"):
            spectra.record(self.root, "testing", "hardware", SETTINGS, lambda: None)
