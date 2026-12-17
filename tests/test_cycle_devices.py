import json
import os
from copy import deepcopy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lab_runtime.devices import Devices, _project
from lab_runtime.hardware import pump
from lab_runtime.hardware.nano import capabilities
from lab_runtime.optics import CAPTURE_POSE


def point_a():
    return [
        {"action": "pump", "channel": 1, "target_xy": [0, 0], "power_pct": 50, "seconds": 5},
        {"action": "pump", "channel": 4, "target_xy": [0, 0], "power_pct": 100, "seconds": 10},
    ]


class CustomCycleDevices(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.devices = Devices("simulation", root)
        self.addCleanup(self.devices.close)

    def preview(self, steps, **options):
        return self.devices.call("preview", {"run_id": "trial", "purpose": "custom_cycle", "steps": steps, **options})

    def dispatch(self, action, plan, leg, **extra):
        return self.devices.call(action, {
            "plan": plan, "leg": leg, "run_id": "trial", **self.devices.call("permit", {}), **extra,
        })

    def mock_hardware(self, profile, firmware=pump.PWM4_FIRMWARE):
        self.devices.mode = "hardware"
        self.enterContext(patch.dict(os.environ, {"LAB_ALLOW_DISPENSE": "1", "PRINTER_ALLOW_MOTION": "1"}))
        self.enterContext(patch.object(self.devices, "_device_profile", return_value=profile))
        self.enterContext(patch.object(self.devices.nano, "status", return_value=capabilities(firmware)))
        self.enterContext(patch.object(self.devices.nano, "require_idle"))
        return self.enterContext(patch.object(self.devices.nano, "pulse", side_effect=AssertionError))

    def test_point_a_offsets_and_duplicate_submission(self):
        plan = self.preview(point_a())
        self.assertEqual(plan["blockers"], [])
        self.assertFalse(self.devices.printer.submitted_scripts)
        for route, point, step in zip(plan["routes"], [[43, 10, 20], [43, 30, 20]], point_a(), strict=True):
            self.assertEqual(route["end"], point)
            self.assertEqual(self.dispatch("move", plan, route["leg"])["position"], point)
            dose = self.dispatch("dispense", plan, route["leg"])["dose"]
            self.assertEqual((dose["power_pct"], dose["seconds"]), (step["power_pct"], step["seconds"]))
            with self.assertRaisesRegex(ValueError, "already been submitted"):
                self.dispatch("dispense", plan, route["leg"])

    def test_custom_speeds_and_final_home_are_previewed_signed_and_executed(self):
        speeds = {"xy_mm_s": 23, "z_mm_s": 11}
        steps = point_a()
        plan = self.preview(steps, speeds=speeds)
        self.assertEqual(plan["speeds"], speeds)
        self.assertEqual(plan["steps"], [*steps, {"action": "home"}])
        self.assertEqual([r["speeds_mm_s"] for r in plan["routes"]], [[23, 11], [23], [11, 23]])
        for route in plan["routes"]:
            self.dispatch("move", plan, route["leg"])
            if route.get("dose_after_arrival"):
                self.dispatch("dispense", plan, route["leg"])
        self.assertEqual(self.devices.printer.state["motion_report"]["live_position"][:3], [100, 222, 200])
        self.assertIn("F1380.000000", self.devices.printer.submitted_scripts[-1])
        self.assertIn("F660.000000", self.devices.printer.submitted_scripts[-1])
        self.assertEqual(len(self.preview(plan["steps"], speeds=speeds)["steps"]), 3)
        for tampered in ({**plan, "speeds": {**speeds, "z_mm_s": 9}},
                         {k: v for k, v in plan.items() if k != "speeds"}):
            with self.assertRaisesRegex(ValueError, "differs"):
                self.dispatch("move", tampered, "step_1_pump")
        many = self.preview([steps[0]] * 100, speeds=speeds)
        self.assertEqual(len(many["steps"]), 101)
        self.assertEqual(many["steps"][-1], {"action": "home"})

    def test_cycle_speed_limits_on_preview_and_dispatch(self):
        speeds = {"xy_mm_s": 23, "z_mm_s": 11}
        limits = self.devices.printer.state["motion_limits"]
        limits["max_z_velocity"] = 12
        plan = self.preview(point_a(), speeds=speeds)
        limits["max_z_velocity"] = 9
        with self.assertRaisesRegex(ValueError, "firmware limits"):
            self.dispatch("move", plan, "step_1_pump")
        for bad in ({"xy_mm_s": 61, "z_mm_s": 5}, {"xy_mm_s": 20, "z_mm_s": 9.0000000001},
                    {"xy_mm_s": 0.1, "z_mm_s": 0.1}, {"xy_mm_s": True, "z_mm_s": 1},
                    {"xy_mm_s": "10", "z_mm_s": 2}, {"xy_mm_s": 1}, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.preview(point_a(), speeds=bad)
        self.assertFalse(self.devices.printer.submitted_scripts)

    def test_moving_protocols_use_requested_axis_speeds_and_manual_speed_conflicts_fail(self):
        speeds = {"xy_mm_s": 23, "z_mm_s": 11}
        base = {"run_id": "trial", "speeds": speeds}
        for purpose in ("footprint", "pump_off_rehearsal", "four_pump_cycle"):
            with self.subTest(purpose=purpose):
                plan = self.devices.call("preview", {**base, "purpose": purpose})
                self.assertEqual(plan["speeds"], speeds)
                self.assertEqual({s for r in plan["routes"] for s in r["speeds_mm_s"]}, {11, 23})
                if purpose == "four_pump_cycle":
                    self.dispatch("move", plan, "cycleHome")
        self.devices.printer.state = _project(self.devices.printer.state, [100, 100, 100])
        inspection = self.devices.call("preview", {**base, "purpose": "inspection_position"})
        self.assertEqual(inspection["routes"][0]["speeds_mm_s"], [11, 23])
        motion = {"frame": "relative", "axes": {"x": 2}, "speed_mm_s": 23}
        manual = {**base, "purpose": "manual_move", "motion": motion}
        self.assertEqual(self.devices.call("preview", manual)["routes"][0]["speeds_mm_s"], [23])
        motion["axes"]["z"] = 2
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.devices.call("preview", manual)

    def test_order_route_and_settings_are_signed(self):
        original = self.preview(point_a())
        for field in ("steps", "routes", "dose", "blockers"):
            plan = deepcopy(original)
            if field in {"steps", "routes"}:
                plan[field].reverse()
            elif field == "dose":
                plan["routes"][0]["dose_after_arrival"]["power_pct"] = 100
            else:
                plan["blockers"].append("cycleWorkingZ")
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "differs from its device preview"):
                self.dispatch("move", plan, "step_1_pump")

    def test_pose_rechecked_at_move_and_at_dose(self):
        plan = self.preview(point_a())
        self.devices.printer.state = _project(self.devices.printer.state, [60, 50, 20])
        with self.assertRaisesRegex(ValueError, "Starting pose"):
            self.dispatch("move", plan, "step_1_pump")
        with self.assertRaisesRegex(ValueError, "deposition pose"):
            self.dispatch("dispense", plan, "step_1_pump")
        self.assertFalse(list(self.devices.data_dir.rglob("dose-submitted-*")))

    def test_unresolved_height_and_reserved_controller_cannot_be_approved_by_reconnection(self):
        height = {}
        pulse = self.mock_hardware({"pump_working_z_mm": height})
        self.devices.desk_reserved = True
        plan = self.preview(point_a())
        self.assertEqual(set(plan["blockers"]), {"cyclePumpUnavailable", "cycleWorkingZ"})
        self.devices.nano.status.assert_not_called()
        self.assertEqual([r["printer_xy"] for r in plan["routes"]], [[43, 10], [43, 30]])
        self.assertTrue(all(r["end"] is None and "waypoints" not in r for r in plan["routes"]))
        self.devices.desk_reserved = False
        height.update({"1": 2, "4": 3})
        with self.assertRaisesRegex(ValueError, "Refresh"):
            self.dispatch("move", plan, "step_1_pump")
        fresh = self.preview(point_a())
        self.assertEqual(fresh["blockers"], [])
        self.assertEqual([r["action"] for r in fresh["routes"]], ["pump", "lift", "pump"])
        self.assertEqual(fresh["routes"][1]["end"], [43, 10, 20])
        self.assertEqual(fresh["routes"][-1]["end"], [43, 30, 3])
        height["4"] = 4
        with self.assertRaisesRegex(ValueError, "Refresh"):
            self.dispatch("move", fresh, "step_1_pump")
        pulse.assert_not_called()

    def test_firmware_and_commissioned_limits_do_not_convert_pulses(self):
        profile = {"pump_working_z_mm": {"1": 2, "4": 2}}
        pulse = self.mock_hardware(profile, firmware="PUMP V4")
        plan = self.preview(point_a())
        self.assertEqual(plan["blockers"], ["cyclePulseUnsupported"])
        doses = [r["dose_after_arrival"] for r in plan["routes"] if r.get("dose_after_arrival")]
        self.assertEqual([(d["power_pct"], d["seconds"]) for d in doses], [(50, 5), (100, 10)])
        with self.assertRaisesRegex(ValueError, "locked"):
            self.dispatch("dispense", plan, "step_1_pump")
        for override in ({"seconds": 0.1234}, {"seconds": 5.0000000001}, {"target_z_mm": 1}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.preview([{**point_a()[0], **override}])
        profile["pump_limits"] = {"1": {"max_seconds": 4}}
        with self.assertRaisesRegex(ValueError, "commissioned limits"):
            self.preview(point_a())
        pulse.assert_not_called()

    def test_point_specific_working_height_and_conflicting_sites(self):
        site = {"target_xy": [0, 0], "pump_working_z_mm": {"1": 5, "4": 5}}
        profile = {"pump_sites": [site], "pump_working_z_mm": {"1": 12}}
        pulse = self.mock_hardware(profile)
        steps = [{**step, "target_z_mm": 5} for step in point_a()]
        approved = self.preview(steps)
        self.assertFalse(approved["blockers"])
        self.assertEqual([r["end"] for r in approved["routes"] if r.get("dose_after_arrival")],
                         [[43, 10, 5], [43, 30, 5]])
        away = self.preview([{**s, "target_xy": [1, 0]} for s in point_a()])
        self.assertIn("cycleWorkingZ", away["blockers"])
        self.assertEqual(away["routes"][0]["end"], [44, 10, 12])
        self.assertIsNone(away["routes"][-1]["end"])
        for bad in ({"target_xy": [0, 0], "pump_working_z_mm": {"1": 9}},
                    {"target_xy": [3, 4], "pump_working_z_mm": {"4": True}}):
            profile["pump_sites"] = [site, bad]
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.preview(steps)
            with self.assertRaises(ValueError):
                self.dispatch("move", approved, "step_1_pump")
        pulse.assert_not_called()

    def test_capture_at_stationary_pose_is_bound_to_leg_generation_and_camera_calibration(self):
        self.devices.printer.state = _project(self.devices.printer.state, CAPTURE_POSE)
        steps = [{"action": "capture"}, {"action": "home"}]
        plan = self.preview(steps)
        capture = plan["routes"][0]
        self.assertEqual(capture["waypoints"], [])
        self.dispatch("move", plan, capture["leg"])
        self.assertFalse(self.devices.printer.submitted_scripts)
        for leg, extra in [("step_2_home", {}), (capture["leg"], {"source_pair": ["old", "pair"]}),
                           (capture["leg"], {"generation": -1})]:
            with self.subTest(leg=leg, extra=extra), self.assertRaises(ValueError):
                self.dispatch("capture", plan, leg, kind="observation", **extra)
        with patch.object(self.devices, "_camera_revision", return_value="changed"):
            with self.assertRaisesRegex(ValueError, "Refresh"):
                self.dispatch("capture", plan, capture["leg"], kind="observation")
        with patch.object(self.devices.camera, "status", return_value={"connected": True, "registered_capture_available": False}):
            self.assertIn("cycleCameraUnavailable", self.preview(steps)["blockers"])
        self.devices.printer.state = _project(self.devices.printer.state, [100, 50, 20])
        with self.assertRaisesRegex(ValueError, "camera pose"):
            self.dispatch("capture", plan, capture["leg"], kind="observation")

    def test_capture_observation_preserves_last_pump_target(self):
        plan = self.preview([point_a()[0], {"action": "capture"}])
        for route in plan["routes"]:
            self.dispatch("move", plan, route["leg"])
            if route.get("dose_after_arrival"):
                self.dispatch("dispense", plan, route["leg"])
        pair = self.dispatch("capture", plan, "step_2_capture", kind="observation")
        self.assertTrue(pair["images"])
        # Point A lies outside the registered simulation cameras' field of view.
        self.assertEqual(pair["drops"], [])
        saved = self.devices.data_dir / "runs" / "trial" / "last-observation.json"
        self.assertEqual(json.loads(saved.read_text())["target_xy"], [0, 0])
