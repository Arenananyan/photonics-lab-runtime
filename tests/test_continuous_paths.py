"""Exercise the same path planner, transport and watchdog used beside Klipper, offline."""

import ast
import copy
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from lab_runtime.cycle import CircleStep, circle_points
from lab_runtime.devices import _project
from lab_runtime.hardware import printer_watchdog as watchdog
from lab_runtime.hardware.printer_client import MockPrinter, PrinterError, run_prepared
from lab_runtime.hardware.printer_policy import SafetyError, plan_path


CIRCLE = {"center_xyz": [100, 100, 200], "radius_mm": 30, "segments": 96, "clockwise": False}


class PathProgramTests(unittest.TestCase):
    def setUp(self):
        self.printer = MockPrinter()
        self.state = self.printer.state = _project(self.printer.state, [130, 100, 200])
        self.prepared = plan_path(self.state, circle_points(CIRCLE), 30)
        self.transport = Mock()
        self.transport.request.return_value = {"ok": True}
        run_prepared(self.transport, None, None, self.prepared)
        self.request = self.transport.request.call_args.args[0]
        self.assertEqual(watchdog.validate_request(self.request), "path")

    def test_closed_rim_is_still_executed_from_start_and_has_one_final_wait(self):
        self.assertEqual(self.prepared["start"], self.prepared["end"])
        self.assertAlmostEqual(self.prepared["nominal_seconds"], 6.282, delta=0.002)
        reply = run_prepared(self.printer, None, None, self.prepared)
        self.assertEqual(reply["commands"], 96)
        self.assertEqual(len(self.printer.submitted_scripts), 1)
        lines = self.printer.submitted_scripts[0].splitlines()
        self.assertEqual(lines[0], "G90")
        self.assertEqual(lines[-1], "M400")
        self.assertEqual(len(lines), 98)
        for i, line in enumerate(lines[1:-1]):
            x, y, z = self.prepared["targets"][i]
            self.assertEqual(line, f"G1 X{x:.3f} Y{y:.3f} F1800.000000")
            self.assertEqual(z, 200)
        self.assertEqual(lines[24], "G1 X100.000 Y130.000 F1800.000000")
        self.assertEqual(lines[96], "G1 X130.000 Y100.000 F1800.000000")
        self.assertNotIn("script", self.request)
        self.assertNotIn("targets", self.request)

    def test_open_zigzag_and_closed_polygon_have_no_internal_waits(self):
        zigzag = [[20, 100, 200], [40, 150, 200], [60, 100, 200], [80, 150, 200]]
        for points in (zigzag, zigzag + [zigzag[0]]):
            printer = MockPrinter()
            printer.state = _project(self.state, [0, 0, 200])
            plan = plan_path(printer.state, points, 15)
            reply = run_prepared(printer, None, None, plan)
            self.assertEqual(reply["reported_position"], points[-1])
            self.assertEqual(len(printer.submitted_scripts), 1)
            self.assertEqual(printer.submitted_scripts[0].splitlines(),
                             ["G90"] + [f"G1 X{x:.3f} Y{y:.3f} F900.000000" for x, y, _ in points] + ["M400"])

    def test_off_rim_approach_and_offset_keep_actual_machine_z(self):
        state = self.printer.state = _project(self.state, [100, 100, 200.0001])
        state["gcode_move"]["homing_origin"][2] = 0.5
        state["gcode_move"]["gcode_position"][2] -= 0.5
        trace = plan_path(state, circle_points(dict(CIRCLE, clockwise=True, segments=24)), 30)
        reply = run_prepared(self.printer, None, None, trace)
        self.assertEqual(reply["commands"], 25)
        self.assertEqual(reply["reported_position"], [130, 100, 200.0001])
        self.assertEqual(trace["targets"][1], [128.978, 92.235, 200.0001])
        self.assertNotIn(" Z", trace["script"])
        self.assertEqual(trace["script"].count("M400"), 1)

    def test_invalid_or_unreviewed_geometry_is_refused_before_submission(self):
        for params in ({"segments": 98}, {"segments": 2}, {"segments": True},
                       {"clockwise": 1}, {"radius_mm": float("inf")}, {"radius_mm": 0.00001},
                       {"center_xyz": [100, 100, 19.9999]},
                       {"center_xyz": [100, 100, 200, 1]}, {"script": "untrusted"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                CircleStep.model_validate(dict(CIRCLE, action="circle", tool="nozzle") | params)
        for path in ([], [[1, 2, 200]], [[1, 2, 200]] * 101, [[1, 2, 200], [1, 2, 200.0001]],
                     [[1, 2, 200], [50, 20, 201]], [[1, 2, 19], [100, 0, 19]],
                     [[1, 2, 201], [3, 4, 201]], [[1, 2, 200], [221.0001, 5, 200]],
                     [[1, 2, 200], [10, 10, 200, 1]], [[1, 2, 200], [10, "untrusted", 200]],
                     [[1, 2, 200], [3, 4, 200], [float("nan"), 5, 200]]):
            with self.subTest(path=path), self.assertRaises(SafetyError):
                plan_path(self.state, path, 30)
        for speed in (0, 61, float("nan"), 0.1):
            with self.subTest(speed=speed), self.assertRaises(SafetyError):
                plan_path(self.state, circle_points(CIRCLE), speed)
        for changes in ({"path": circle_points(dict(CIRCLE, clockwise=True))}, {"expected_start": [130, 101, 200]},
                        {"expected_z_offset_mm": 0.5}, {"expected_limits_mm": {}}, {"speed_mm_s": 20},
                        {"script": "untrusted"}, {"expected_program_sha256": "0" * 64}):
            with self.subTest(changes=changes), self.assertRaises(SafetyError):
                self.printer.request(dict(self.request, **changes))
        self.assertFalse(self.printer.submitted_scripts)

    def test_live_guards_remain_in_force(self):
        for obj, key, value in (("toolhead", "homed_axes", "xy"), ("bed_mesh", "profile_name", "default"),
                                ("heater_bed", "target", 50), ("gcode_move", "speed_factor", 0.6),
                                ("motion_report", "live_velocity", 1), ("toolhead", "max_velocity", 29)):
            state = copy.deepcopy(self.state)
            state[obj][key] = value
            with self.subTest(obj=obj, key=key), self.assertRaises(SafetyError):
                plan_path(state, circle_points(CIRCLE), 30)
        state = copy.deepcopy(self.state)
        state["bed_mesh"]["profile_name"] = "default"
        self.assertNotIn("script", plan_path(state, circle_points(CIRCLE), 30, allow_mesh_geometry=True))

    def execute_watchdog(self, frames):
        api = Mock(replies={})
        api.send.return_value = 7
        stop = Mock(return_value=True)
        states = iter(enumerate(frames, start=2))

        def sample(*args, **kwargs):
            index, current = next(states)
            if index == len(frames) + 1:
                api.replies[7] = "done"
            return current, index

        with patch.object(watchdog, "snapshot", return_value=(self.state, 1)), \
                patch.object(watchdog, "execution_snapshot", side_effect=sample) as read:
            result = watchdog.execute(api, {}, self.request, stop, poll_interval=0)
        api.send.assert_called_once_with("gcode/script", {"script": self.prepared["script"]})
        self.assertEqual(read.call_count, len(frames))
        return result, stop

    def test_watchdog_polls_mid_circle_and_waits_for_stationary_finish(self):
        moving = copy.deepcopy(self.state)
        moving["motion_report"].update(live_position=[100, 130, 200, 0], live_velocity=30)
        final = copy.deepcopy(self.state)
        final["toolhead"]["print_time"] += 6.3
        result, stop = self.execute_watchdog([moving, final])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["commands"], 96)
        self.assertEqual(result["reported_position"], [130, 100, 200])
        stop.assert_not_called()

    def test_watchdog_stops_on_height_fault_or_unconfirmed_closed_loop(self):
        bad = copy.deepcopy(self.state)
        bad["motion_report"]["live_position"][2] += 1
        for frame, reason in [(bad, "Unexpected Z"), (self.state, "No advance")]:
            result, stop = self.execute_watchdog([frame])
            self.assertFalse(result["ok"])
            self.assertIn(reason, result["error"])
            self.assertTrue(result["command_may_have_executed"])
            stop.assert_called_once_with()

    def test_no_automatic_retry_after_lost_acknowledgement(self):
        printer = Mock()
        printer.request.side_effect = [PrinterError("connection lost"), {"stop_confirmed": True}]
        with self.assertRaisesRegex(PrinterError, "uncertain"):
            run_prepared(printer, None, None, self.prepared)
        self.assertEqual([call.args[0]["action"] for call in printer.request.call_args_list], ["path", "stop"])

    def test_controller_sources_remain_python38_compatible(self):
        for name in ("printer_policy.py", "printer_watchdog.py"):
            path = Path(watchdog.__file__).with_name(name)
            ast.parse(path.read_text(encoding="utf8"), filename=str(path), feature_version=(3, 8))
