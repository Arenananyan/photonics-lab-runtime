"""Exercise hardware policy with a simulated printer and no physical interfaces."""

import os
import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lab_runtime.devices import Devices, _project
from lab_runtime.hardware.nano import Nano


HOME = {"action": "home"}
MOVE = {"action": "move", "tool": "nozzle", "target_xyz": [105, 105, 25]}
SPEEDS = {"xy_mm_s": 30, "z_mm_s": 30}
ISOLATED = {"LAB_PRINTER_ONLY": "1", "LAB_ALLOW_DISPENSE": "0", "LAB_ALLOW_MANUAL_PUMP": "0"}


class PrinterOnlyTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, PRINTER_ALLOW_MOTION="1", SSH_HOST="mock.invalid"))
        for key in ("LAB_PUMP_PORT", "LAB_PRINTER_ONLY", "LAB_DEVICE_PROFILE"):
            os.environ.pop(key, None)
        self.lock = self.enterContext(patch("lab_runtime.devices.open_lock"))
        self.enterContext(patch("lab_runtime.devices.Camera"))
        self.enterContext(patch("lab_runtime.devices.SSHPrinter", side_effect=AssertionError("SSH attempted")))
        self.enterContext(patch("lab_runtime.devices.spectra.instrument_status", side_effect=AssertionError))
        self.serial = self.enterContext(patch.object(Nano, "connect", side_effect=AssertionError("Serial attempted")))
        self.sim = Devices("simulation", self.root)
        self.addCleanup(self.sim.close)
        self.sim.printer.state = _project(self.sim.printer.state, [110, 110, 5])
        os.environ.update(ISOLATED)

    def tearDown(self):
        self.serial.assert_not_called()

    def owner(self):
        devices = Devices("hardware", self.root)
        self.addCleanup(devices.close)
        devices.printer = self.sim.printer
        # These private device unit tests supply the approval check normally owned by Runner.
        devices.motion_ticket_valid = lambda *_: True
        return devices

    def preview(self, devices, purpose="custom_cycle", **options):
        if purpose == "custom_cycle":
            options.setdefault("steps", [HOME])
        return devices.call("preview", {"run_id": "trial", "purpose": purpose, "speeds": SPEEDS, **options})

    def move(self, devices, plan, index=0, permit=None):
        return devices.call("move", {
            "run_id": "trial", "plan": plan, "leg": plan["routes"][index]["leg"],
            **(permit or devices.call("permit", {})),
        })

    def test_configuration_rejects_pump_access_before_claiming_hardware(self):
        for key, value in (("LAB_PRINTER_ONLY", "yes"), ("LAB_ALLOW_DISPENSE", "1"), ("LAB_ALLOW_MANUAL_PUMP", "1"),
                           ("LAB_PUMP_PORT", "COM8")):
            with self.subTest(setting=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                self.owner()
        for key in ("LAB_ALLOW_MANUAL_PUMP", "LAB_ALLOW_DISPENSE"):
            with self.subTest(missing=key), patch.dict(os.environ), self.assertRaises(ValueError):
                del os.environ[key]
                self.owner()
        self.lock.assert_not_called()

    def test_normal_mode_never_falls_back_after_a_nano_error(self):
        os.environ.pop("LAB_PRINTER_ONLY")
        devices = self.owner()
        for owner in (self.sim, devices):
            self.assertFalse(owner.printer_only)
            self.assertIsNone(owner.printer_session)
        with patch.object(devices.nano, "status", side_effect=OSError("offline")):
            home = self.preview(devices)
        self.assertIn("cyclePumpUnavailable", home["blockers"])
        self.assertNotIn("printer_only", home)
        self.assertNotIn("printer_session", home)
        plan = self.preview(devices, "manual_move", motion={"frame": "relative", "axes": {"z": 1}})
        with patch.object(devices.nano, "require_idle", side_effect=ValueError("offline")) as idle:
            with self.assertRaisesRegex(ValueError, "offline"):
                self.move(devices, plan)
            idle.assert_called_once_with()
        self.assertFalse(devices.printer.submitted_scripts)

    def test_home_uses_reviewed_clearance_path_without_serial_io(self):
        devices = self.owner()
        self.assertTrue(devices.printer_only)
        self.assertIsInstance(devices.printer_session, str)
        self.assertTrue(devices.printer_session)
        plan = self.preview(devices)
        self.assertTrue(plan["printer_only"])
        self.assertEqual(plan["printer_session"], devices.printer_session)
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(plan["routes"][0]["waypoints"], [[110, 110, 200], [100, 222, 200]])
        self.assertEqual(plan["routes"][0]["speeds_mm_s"], [30, 30])
        self.assertFalse(devices.printer.submitted_scripts)
        self.assertEqual(self.move(devices, plan)["position"], [100, 222, 200])
        self.assertEqual(len(devices.printer.submitted_scripts), 1)

    def test_manual_and_cycle_positions_with_no_doses_or_acquisition(self):
        devices = self.owner()
        with patch.object(devices, "_raman_offset", return_value=([2, 3], "calibration")):
            for frame, axes, end in (
                ("relative", {"z": 5}, [110, 110, 10]),
                ("absolute", {"x": 113}, [113, 110, 10]),
                ("raman_absolute", {"x": 110, "y": 110, "z": 25}, [108, 107, 25]),
            ):
                plan = self.preview(devices, "manual_move", motion={"frame": frame, "axes": axes})
                self.assertTrue(plan["printer_only"])
                self.assertIsNone(plan["dose"])
                self.assertEqual(self.move(devices, plan)["position"], end)
            plan = self.preview(devices, steps=[MOVE, {**MOVE, "tool": "raman"}])
            self.assertEqual(plan["blockers"], [])
            self.assertEqual([r["action"] for r in plan["routes"]], ["move", "move", "home"])
            for index, end in enumerate(([105, 105, 25], [103, 102, 25], [100, 222, 200])):
                self.assertEqual(self.move(devices, plan, index)["position"], end)

    def test_excluded_previews_fail_before_instrument_access(self):
        devices = self.owner()
        settings = {"1": {"material": "water", "power_pct": 50, "seconds": 1}}
        excluded = [
            {"action": "pump", "channel": 1, "target_xy": [100, 100], "power_pct": 50, "seconds": 1},
            {"action": "droplet", "channel": 1, "target_xy": [100, 100]},
            {"action": "capture"}, {"action": "camera_pair"},
            {"action": "spectrum", "target_xyz": [100, 100, 5], "integration_ms": 100},
        ]
        with patch.object(devices, "_state", side_effect=AssertionError("Unexpected printer access")):
            for step in excluded:
                with self.subTest(step=step), self.assertRaises(ValueError):
                    self.preview(devices, steps=[MOVE, step, HOME])
            for purpose in ("manual_pump", "footprint", "pump_off_rehearsal", "four_pump_cycle",
                            "inspection_position", "inspect_center"):
                with self.subTest(purpose=purpose), self.assertRaises(ValueError):
                    self.preview(devices, purpose)
            with self.assertRaises(ValueError):
                self.preview(devices, "manual_move", motion={
                    "frame": "pump_absolute", "channel": 1, "axes": {"x": 100, "y": 100, "z": 5},
                })
            with self.assertRaises(ValueError):
                self.preview(devices, droplet_settings=settings)
            with self.assertRaises(ValueError):
                self.preview(devices, "manual_move", motion={"frame": "relative", "axes": {"z": 1}},
                             droplet_settings=settings)

    def test_direct_dispense_is_refused(self):
        devices = self.owner()
        plan = self.preview(devices)
        with patch.object(devices, "_validate", side_effect=AssertionError), self.assertRaises(ValueError):
            devices.call("dispense", {"plan": plan, "leg": plan["routes"][0]["leg"], **devices.call("permit", {})})
        self.assertFalse(devices.printer.submitted_scripts)

    def test_pump_stop_revokes_permit_without_claiming_an_acknowledgment(self):
        devices = self.owner()
        status = devices.call("status", {"include": ["pump"]})
        self.assertTrue(status["pump"]["printer_only"])
        for field in ("connected", "manual_enabled", "dispense_enabled"):
            self.assertFalse(status["pump"][field])
        self.assertNotIn("pump.dispense", status["capabilities"])
        plan = self.preview(devices)
        permit = devices.call("permit", {})
        reply = devices.call("all_off", {})
        self.assertFalse(reply["acknowledged"])
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.move(devices, plan, permit=permit)
        with self.assertRaises(ValueError):
            devices.call("stop_channel", {"channel": 1})
        self.assertFalse(devices.printer.submitted_scripts)

    def test_new_nano_activity_or_desk_ownership_invalidates_motion(self):
        devices = self.owner()
        plan = self.preview(devices)
        for owner, field in ((devices.nano, "port"), (devices.nano, "interrupt"), (devices, "desk_reserved")):
            with self.subTest(field=field), patch.object(owner, field, True), self.assertRaises(ValueError):
                self.move(devices, plan)
        self.assertFalse(devices.printer.submitted_scripts)

    def test_proof_binds_session_and_mode_even_with_shared_key(self):
        devices = self.owner()
        original = self.preview(devices)
        for key, value in (("printer_only", False), ("printer_session", "unrelated")):
            altered = {**original, key: value}
            self.assertNotEqual(devices._signature(altered), original["device_proof"])
            with self.assertRaises(ValueError):
                self.move(devices, altered)
        restarted = self.owner()
        self.assertNotEqual(restarted.printer_session, devices.printer_session)
        with self.assertRaises(ValueError):
            self.move(restarted, original)
        with patch.dict(os.environ, LAB_PRINTER_ONLY="0"):
            normal = self.owner()
            with self.assertRaises(ValueError):
                self.move(normal, original)
            manual = self.preview(normal, "manual_move", motion={"frame": "relative", "axes": {"z": 1}})
        with self.assertRaises(ValueError):
            self.move(devices, manual)
        self.assertFalse(devices.printer.submitted_scripts)

    def test_dispatch_rechecks_configuration_authorization_and_route(self):
        devices = self.owner()
        plan = self.preview(devices)
        for key, value in (("LAB_PRINTER_ONLY", "0"), ("LAB_ALLOW_MANUAL_PUMP", "1"),
                           ("LAB_ALLOW_DISPENSE", "1"), ("LAB_PUMP_PORT", "COM8"),
                           ("PRINTER_ALLOW_MOTION", "0"), ("SSH_HOST", "other.invalid")):
            with self.subTest(setting=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                self.move(devices, plan)
        altered = deepcopy(plan)
        altered["routes"][0]["end"][2] = 1
        with self.assertRaises(ValueError):
            self.move(devices, altered)
        state = devices.printer.state
        for obj, key, value in (("toolhead", "homed_axes", "xy"), ("motion_limits", "max_z_velocity", 20),
                                ("bed_mesh", "profile_name", "active"), ("heater_bed", "target", 60)):
            with self.subTest(field=key), patch.dict(state[obj], {key: value}), self.assertRaises(ValueError):
                self.move(devices, plan)
        devices.printer.state = _project(state, [111, 110, 5])
        with self.assertRaises(ValueError):
            self.move(devices, plan)
        devices.printer.state = state
        stale = devices.call("permit", {})
        devices.call("stop_motion", {})
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.move(devices, plan, permit=stale)
        self.assertFalse(devices.printer.submitted_scripts)
