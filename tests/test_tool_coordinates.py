import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import Devices
from lab_runtime.manual_motion import ToolTarget


class ToolCoordinates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.devices = Devices("simulation", self.root)
        self.addCleanup(self.devices.close)

    def coordinates(self, tool, x=100, y=100, **options):
        return self.devices.call("resolve_tool_coordinates", {"tool": tool, "x": x, "y": y, **options})

    def test_all_tools_match_the_checked_head_move_preview(self):
        expected = {"nozzle": [100, 100], "pump_1": [143, 110], "pump_2": [143, 116],
                    "pump_3": [143, 123], "pump_4": [143, 130], "raman": [51.5, 98]}
        for tool, carriage_xy in expected.items():
            with self.subTest(tool=tool):
                calculated = self.coordinates(tool, z=5)
                self.assertEqual(calculated["printer_xy_mm"], carriage_xy)
                self.assertEqual(calculated["printer_z_mm"], 5)
                self.assertFalse(calculated["route_checked"])
                motion = ToolTarget(tool=tool, x=100, y=100, z=5).motion()
                plan = self.devices.call("preview", {"run_id": "compare", "purpose": "manual_move", "motion": motion})
                self.assertEqual(plan["routes"][0]["end"], [*carriage_xy, 5])
                if tool != "nozzle":
                    self.assertEqual(calculated["calibration_revision"], plan["calibration_revision"])
        self.assertFalse(self.devices.printer.submitted_scripts)

    def test_current_hardware_calibration_and_revision_with_no_instrument_io(self):
        self.devices.mode = "hardware"
        config = self.root / "profile.json"
        raman = self.root / "raman.json"
        self.enterContext(patch.dict(os.environ, {"LAB_DEVICE_PROFILE": str(config), "LAB_RAMAN_XY_PROFILE": str(raman)}))
        for unused in ("_state", "_pump", "_capture", "_move", "_dispense"):
            self.enterContext(patch.object(self.devices, unused, side_effect=AssertionError))
        self.enterContext(patch.object(self.devices, "_camera_revision", return_value="mock-calibration"))
        config.write_text(json.dumps({"pump_offsets_xy_mm": {"1": [-10.5, 4]}}))
        raman.write_text(json.dumps({"nozzle_xy_mm": [2, 5], "raman_spot_xy_mm": [14, 8]}))
        first = self.coordinates("pump_1", 0, 0)
        self.assertEqual(first["tool_offset_from_nozzle_xy_mm"], [-10.5, 4])
        self.assertEqual(first["printer_xy_mm"], [10.5, -4])
        self.assertIsNone(first["printer_z_mm"])
        config.write_text(json.dumps({"pump_offsets_xy_mm": {"1": [-11, 4]}}))
        second = self.coordinates("pump_1", 0, 0)
        self.assertNotEqual(first["calibration_revision"], second["calibration_revision"])
        self.assertEqual(second["printer_xy_mm"], [11, -4])
        self.assertEqual(self.coordinates("raman", 0, 0)["printer_xy_mm"], [-12, -3])

    def test_strict_inputs_and_optional_z_for_geometry_only(self):
        with self.assertRaisesRegex(ValueError, "printer Z"):
            ToolTarget(tool="pump_1", x=0, y=0).motion()
        for bad in ({"tool": "pump_5"}, {"x": True}, {"y": "3"}, {"z": float("inf")}, {"axes": {"x": 0}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.devices.call("resolve_tool_coordinates", {"tool": "nozzle", "x": 0, "y": 0, **bad})

    def test_private_mcp_transport(self):
        client = DeviceClient("simulation", self.root)
        self.addCleanup(client.close)
        result = client.call("resolve_tool_coordinates", {"tool": "pump_4", "x": 0, "y": 0})
        self.assertEqual(result["printer_xy_mm"], [43, 30])
        self.assertIsNone(result["printer_z_mm"])
        self.assertFalse(client.owner.printer.submitted_scripts)
