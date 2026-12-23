import os
import tempfile
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import Devices, _project
from lab_runtime.hardware import pump
from lab_runtime.hardware.nano import Nano, capabilities


class DeviceTransitions(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.d = Devices("simulation", directory.name)
        self.addCleanup(self.d.close)
        self.plan = self.d.call("preview", {"run_id": "trial"})

    def motion(self, leg, plan=None):
        return self.d.call(
            "move", {"plan": plan or self.plan, "leg": leg, **self.d.call("permit", {})}
        )

    def reference(self):
        self.d.call(
            "capture",
            {"run_id": "trial", "kind": "reference", "plan": self.plan, "index": 0},
        )

    def test_hardware_guards_with_mock_devices(self):
        # Real policy branch with injected MockPrinter, synthetic pair and a mocked Nano.
        self.d.mode = "hardware"
        path = self.d.data_dir / "commissioned.json"
        path.write_text('{"pump_working_z_mm":{"1":20}}')
        with (
            patch.dict(
                os.environ,
                {
                    "LAB_DEVICE_PROFILE": str(path),
                    "PRINTER_ALLOW_MOTION": "0",
                    "LAB_ALLOW_DISPENSE": "0",
                },
            ),
            patch.object(
                self.d.nano, "status", return_value=capabilities(pump.PWM4_FIRMWARE)
            ),
            patch.object(self.d.nano, "require_idle") as idle,
            patch.object(self.d.nano, "pulse") as pulse,
        ):
            plan = self.d.call("preview", {"run_id": "commission"})
            self.d.call(
                "capture", {"kind": "reference", "run_id": "commission", "plan": plan}
            )
            with self.assertRaisesRegex(ValueError, "PRINTER_ALLOW_MOTION"):
                self.motion("approach", plan)
            os.environ["PRINTER_ALLOW_MOTION"] = "1"
            with self.assertRaisesRegex(ValueError, "laser-off confirmation"):
                self.motion("approach", plan)
            with patch.object(self.d, "motion_ticket_valid", return_value=True):
                self.motion("approach", plan)
            idle.assert_called_once_with()
            with self.assertRaisesRegex(ValueError, "LAB_ALLOW_DISPENSE"):
                self.d.call("dispense", {"plan": plan, **self.d.call("permit", {})})
            os.environ["LAB_ALLOW_DISPENSE"] = "1"
            path.write_text('{"pump_working_z_mm":{"1":22}}')
            with self.assertRaisesRegex(ValueError, "Calibration changed"):
                self.d.call("dispense", {"plan": plan, **self.d.call("permit", {})})
            pulse.assert_not_called()

    def test_rehearsal_preview_is_motion_only(self):
        rehearsal = self.d.call(
            "preview",
            {"purpose": "pump_off_rehearsal", "run_id": "dry", "pump_channel": 2},
        )
        self.assertIsNone(rehearsal["dose"])
        self.assertEqual(rehearsal["pump_channel"], 2)
        self.d.call(
            "capture", {"kind": "reference", "run_id": "dry", "plan": rehearsal}
        )
        self.motion("approach", rehearsal)
        with self.assertRaisesRegex(ValueError, "No dispense"):
            self.d.call("dispense", {"plan": rehearsal, **self.d.call("permit", {})})
        self.motion("return", rehearsal)

    def manual_preview(self, axes, frame="relative", **options):
        return self.d.call("preview", {
            "run_id": "manual",
            "purpose": "manual_move",
            "motion": {"frame": frame, "axes": axes, **options},
        })

    def test_manual_speed_from_preview_through_dispatch(self):
        self.d.printer.state = _project(self.d.printer.state, [110, 110, 5])
        with self.assertRaisesRegex(ValueError, "speed"):
            self.manual_preview({"z": 50}, speed_mm_s=31)
        preview = self.manual_preview({"z": 50}, speed_mm_s=30)
        self.assertEqual(preview["routes"][0]["speeds_mm_s"], [30])
        self.assertEqual(self.motion("manual_move", preview)["position"], [110, 110, 55])
        self.assertIn("F1800", self.d.printer.submitted_scripts[-1])

    def test_manual_relative_and_absolute_moves_from_live_pose(self):
        self.d.printer.state = _project(self.d.printer.state, [110, 109.99999999999999, 5])
        with (
            patch.object(self.d, "_pump", side_effect=AssertionError),
            patch.object(self.d, "_capture", side_effect=AssertionError),
            patch.object(self.d, "_configuration", side_effect=AssertionError),
        ):
            lift = self.manual_preview({"z": 5})
            self.assertTrue(lift["motion_enabled"])
            self.assertEqual(lift["routes"][0]["waypoints"], [[110, 110, 10]])
            self.assertIsNone(lift["dose"])
            self.assertEqual(self.d.printer.submitted_scripts, [])
            self.assertEqual(self.motion("manual_move", lift)["position"], [110, 110, 10])
            self.assertNotIn("G1 X", self.d.printer.submitted_scripts[-1])
            lower = self.manual_preview({"x": 115, "z": 4}, "absolute")
            self.assertEqual(lower["routes"][0]["waypoints"], [[115, 110, 10], [115, 110, 4]])
            rise = self.manual_preview({"x": 115, "z": 14}, "absolute")
            self.assertEqual(rise["routes"][0]["waypoints"], [[110, 110, 14], [115, 110, 14]])
            with self.assertRaisesRegex(ValueError, "No dispense"):
                self.d.call("dispense", {"plan": lift, **self.d.call("permit", {})})
            self.motion("manual_move", lower)
            with self.assertRaisesRegex(ValueError, "Starting pose"):
                self.motion("manual_move", rise)

    def test_manual_mesh_geometry_is_permanently_preview_only(self):
        state = self.d.printer.state = _project(self.d.printer.state, [110, 110, 5])
        state["bed_mesh"] = {"profile_name": "default", "mesh_matrix": [[0.08]]}
        state["gcode_move"]["position"][2] -= 0.08
        state["gcode_move"]["gcode_position"][2] -= 0.08
        plan = self.manual_preview({"z": 5})
        self.assertEqual(plan["routes"][0]["end"], [110, 110, 10])
        self.assertFalse(plan["motion_enabled"])
        self.assertEqual(plan["preview_blocker"], "bed_mesh_active")
        with self.assertRaisesRegex(ValueError, "bounds"):
            self.manual_preview({"z": 100000})
        state["heater_bed"]["target"] = 60
        with self.assertRaisesRegex(ValueError, "Heater targets"):
            self.manual_preview({"z": 5})
        state["heater_bed"]["target"] = 0
        state["bed_mesh"] = {"profile_name": "", "mesh_matrix": [[]]}
        self.d.printer.state = _project(state, [110, 110, 5])
        with self.assertRaisesRegex(ValueError, "fresh preview"):
            self.motion("manual_move", plan)
        executable = self.manual_preview({"z": 5})
        state = self.d.printer.state
        state["bed_mesh"] = {"profile_name": "active again", "mesh_matrix": [[0.1]]}
        with self.assertRaisesRegex(ValueError, "mesh"):
            self.motion("manual_move", executable)
        self.assertEqual(self.d.printer.submitted_scripts, [])

    def test_manual_invalid_requests_tampering_and_configuration_gate(self):
        for axes in ({}, {"e": 2}, {"x": True}, {"x": float("nan")}):
            with self.subTest(axes=axes), self.assertRaises(ValueError):
                self.manual_preview(axes)
        with self.assertRaisesRegex(ValueError, "relative or absolute"):
            self.manual_preview({"z": 2}, "unknown")
        plan = self.manual_preview({"z": -5})
        plan["routes"][0]["end"][2] = 1
        with self.assertRaisesRegex(ValueError, "differs"):
            self.motion("manual_move", plan)
        self.d.mode = "hardware"  # Only the configured gate changes. The printer stays mocked.
        with patch.dict(os.environ, {"PRINTER_ALLOW_MOTION": "0"}):
            preview = self.manual_preview({"z": -5})
            self.assertEqual(preview["preview_blocker"], "motion_disabled")
            self.assertFalse(preview["motion_enabled"])
            with self.assertRaisesRegex(ValueError, "PRINTER_ALLOW_MOTION"):
                self.motion("manual_move", preview)
            os.environ["PRINTER_ALLOW_MOTION"] = "1"
            with self.assertRaisesRegex(ValueError, "fresh preview"):
                self.motion("manual_move", preview)
        self.assertEqual(self.d.printer.submitted_scripts, [])

    def test_segments_and_preconditions(self):
        first, last = self.plan["routes"]
        self.assertEqual(first["waypoints"][0][2], first["start"][2])
        self.assertEqual(last["waypoints"][0][:2], last["start"][:2])
        self.assertEqual(last["waypoints"][0][2], last["end"][2])
        with self.assertRaisesRegex(ValueError, "reference pair"):
            self.motion("approach")
        with self.assertRaisesRegex(ValueError, "deposition pose"):
            self.d.call("dispense", {"plan": self.plan, **self.d.call("permit", {})})
        self.reference()
        self.assertEqual(self.motion("approach")["position"], first["end"])
        dose = {"plan": self.plan, **self.d.call("permit", {})}
        self.assertTrue(self.d.call("dispense", dose)["acknowledged"])
        with self.assertRaisesRegex(ValueError, "already been submitted"):
            self.d.call("dispense", dose)
        self.assertEqual(self.motion("return")["position"], last["end"])

    def test_resume_before_approach_and_never_replay_submitted_dose(self):
        self.reference()
        restarted = Devices("simulation", self.d.data_dir)
        self.addCleanup(restarted.close)
        restarted.call(
            "move",
            {"leg": "approach", "plan": self.plan, **restarted.call("permit", {})},
        )
        restarted.call("dispense", {"plan": self.plan, **restarted.call("permit", {})})
        again = Devices("simulation", self.d.data_dir)
        self.addCleanup(again.close)
        with self.assertRaisesRegex(ValueError, "already been submitted"):
            again.call("dispense", {"plan": self.plan, **again.call("permit", {})})

    def test_reject_plan_changes_and_old_permits(self):
        self.reference()
        tampered = deepcopy(self.plan)
        tampered["dose"]["seconds"] = 1.9
        with self.assertRaisesRegex(ValueError, "differs"):
            self.motion("approach", tampered)
        stale = self.d.call("permit", {})
        self.d.call("all_off", {})
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.d.call("move", {"plan": self.plan, "leg": "approach", **stale})
        self.motion("approach")
        stale = self.d.call("permit", {})
        self.d.call("all_off", {})
        with self.assertRaisesRegex(ValueError, "cancelled"):
            self.d.call("dispense", {"plan": self.plan, **stale})
        with self.assertRaisesRegex(ValueError, "different experiment"):
            self.d.call(
                "move",
                {
                    "run_id": "other",
                    "plan": self.plan,
                    "leg": "return",
                    **self.d.call("permit", {}),
                },
            )

    def test_shifted_center_repreview_and_recheck(self):
        result = self.d.call(
            "capture",
            {
                "kind": "observation",
                "index": 0,
                "scenario": "offset",
                "run_id": "trial",
                "plan": self.plan,
            },
        )
        xy = result["drops"][0]["center_xy"]
        self.assertNotEqual(xy, self.plan["target_xy"])
        corrected = self.d.call(
            "preview", {"run_id": "trial", "purpose": "inspect_center", "target_xy": xy}
        )
        self.assertIsNone(corrected["dose"])
        self.assertIsNone(corrected["focus_z_mm"])
        self.assertEqual(corrected["routes"][0]["end"][:2], [xy[0] - 48.5, xy[1] - 2])
        self.motion("retarget", corrected)
        with self.assertRaisesRegex(ValueError, "No dispense"):
            self.d.call("dispense", {"plan": corrected, **self.d.call("permit", {})})
        self.motion("return", corrected)
        with self.assertRaisesRegex(ValueError, "not confirmed"):
            self.d.call(
                "preview",
                {
                    "run_id": "trial",
                    "purpose": "inspect_center",
                    "target_xy": [90.0, 90.0],
                },
            )

    def test_simulated_run_through_private_mcp(self):
        with tempfile.TemporaryDirectory() as directory:
            client = DeviceClient("simulation", directory)
            try:
                plan = client.call("preview", {"run_id": "mcp"})
                self.assertTrue(client.call("status", {})["pump"]["connected"])
                client.call(
                    "capture", {"plan": plan, "kind": "reference", "run_id": "mcp"}
                )
                client.call(
                    "move",
                    {
                        "plan": plan,
                        "leg": "approach",
                        "run_id": "mcp",
                        **client.call("permit", {}),
                    },
                )
                ack = client.call(
                    "dispense",
                    {"plan": plan, "run_id": "mcp", **client.call("permit", {})},
                )
                self.assertTrue(ack["acknowledged"])
                client.call(
                    "move", {"plan": plan, "leg": "return", **client.call("permit", {})}
                )
            finally:
                client.close()


class NanoTests(unittest.TestCase):
    def test_readonly_probe_distinguishes_two_and_four_pwm(self):
        for version, banner, last in (
            (pump.PWM_FIRMWARE, pump.PWM_BANNER, b"Use P1 or P2"),
            (pump.PWM4_FIRMWARE, pump.PWM4_BANNER, b"Use P1, P2, P3 or P4"),
        ):
            port = Mock(in_waiting=25)
            port.read.return_value = banner + b"\r\n"
            self.assertEqual(pump.identify_board(port), version)
            self.assertFalse(port.write.called)
            port.read.return_value = b""
            port.write.side_effect = len
            port.read_until.side_effect = [
                b"",
                b"Invalid power\n",
                b"Use P1 or P2\n",
                last + b"\n",
            ]
            self.assertEqual(pump.identify_board(port), version)
            self.assertEqual(
                [c.args[0] for c in port.write.call_args_list],
                [b"?", b"\n", b"P!\n", b"P5!\n"],
            )

    def test_modes_and_limits(self):
        for version, n in [
            ("PUMP V1", 1),
            ("PUMP V2", 1),
            ("PUMP V3", 2),
            ("PUMP V4", 4),
            (pump.PWM_FIRMWARE, 2),
            (pump.PWM4_FIRMWARE, 4),
        ]:
            self.assertEqual(capabilities(version)["channels"], list(range(1, n + 1)))
        with self.assertRaises(pump.PumpError):
            pump.channel_firmware(SimpleNamespace(pump_protocol=pump.PWM_FIRMWARE), 3)

    def test_recheck_before_arming_and_before_movement(self):
        nano = Nano()
        port = Mock(is_open=True, pump_protocol=pump.PWM4_FIRMWARE)
        nano.port = port
        with patch.object(pump, "start_pwm") as start:
            with self.assertRaisesRegex(ValueError, "cancelled"):
                nano.pulse(
                    {
                        "channel": 3,
                        "power_pct": 50,
                        "seconds": 0.1,
                        "firmware": pump.PWM4_FIRMWARE,
                    },
                    Mock(side_effect=ValueError("cancelled")),
                )
            start.assert_not_called()
        port.pump_protocol = "PUMP V4"
        with (
            patch.object(
                pump, "read_output_states", return_value="D9 OFF D10 ON D11 OFF D12 OFF"
            ),
            self.assertRaisesRegex(ValueError, "active output"),
        ):
            nano.require_idle()
