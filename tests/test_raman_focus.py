"""Verify approved, automatic sweeps without opening a serial port or using hardware."""

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastmcp import Client
from pydantic import ValidationError

from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.focus_analysis import Reading, analyze_run, compare, plot_focus
from lab_runtime.raman_focus import FocusSweep
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist

EXPOSURE = {"controller_id": "SIM-LCU-785", "power_pct": 25}
SETTINGS = {"integration_ms": 50, "averages": 2, "laser": EXPOSURE}
SPEEDS = {"xy_mm_s": 10, "z_mm_s": 10}
TARGETS = [{"name": "A", "target_xy": [100, 100], "verified_z_mm": [9.5, 10, 10.5]},
           {"name": "B", "target_xy": [120, 100], "verified_z_mm": [10, 10.5, 11]}]
SWEEP = {"targets": TARGETS, "settings": SETTINGS}


def reading(z, height, *, clipped=False, spike=False, blank=0, offset=0):
    axis = np.linspace(50, 2100, 1024)
    y = height * np.exp(-.5 * ((axis-980)/14)**2) + 0.025 * axis + 500 + offset
    y += blank * np.exp(-.5 * ((axis-1300)/17)**2)
    if spike:
        y[300] += 1e5
    settings = {"integration_ms": 100, "averages": 1, "serial": "TEST", "excitation_nm": 785}
    return Reading({"mode":"simulation", "synthetic": True, "settings":settings,
                    "spectrum_id": f"scan-{z}-{offset}", "saturated_pixels": int(clipped)},
                   {"raman_shift_cm_inverse":axis, "counts":y, "saturated":[0]*len(y)}, z)


class FocusQuality(unittest.TestCase):
    def test_best_interior_ignores_brightness_and_cosmic_spike(self):
        series = [reading(9, 30, spike=True, offset=800), reading(10, 120), reading(11, 45)]
        report = compare("A", series)
        self.assertEqual(report["recommended_z_mm"], 10)
        self.assertAlmostEqual(report["feature_cm1"], 980, delta=4)
        self.assertTrue(plot_focus([report], "simulation").startswith(b"\x89PNG"))
        self.assertIsNone(compare("A", series, band=[400, 700])["recommended_z_mm"])
        self.assertIsNone(compare("A", series, registered=False)["recommended_z_mm"])

    def test_glass_is_subtracted_per_height(self):
        data = [reading(9, 30, blank=900), reading(10, 110, blank=400), reading(11, 40, blank=300)]
        glass = {r.z: reading(r.z, 0, blank=h, offset=20) for r, h in zip(data, (900, 400, 300))}
        self.assertEqual(compare("A", data, glass=glass)["recommended_z_mm"], 10)
        self.assertEqual(compare("A", data, band=[900, 1050])["recommended_z_mm"], 10)
        self.assertIsNone(compare("A", data)["recommended_z_mm"])
        glass[10].record["saturated_pixels"] = 1
        self.assertIsNone(compare("A", data, glass=glass)["recommended_z_mm"])
        with self.assertRaises(ValueError):
            compare("A", data, glass={})

    def test_refuse_to_interpolate_or_recommend_inconclusive_z(self):
        for heights, reason in [([70,40],"two_heights_only"), ([20,50,80],"best_at_limit"),
                                ([70,72,40],"unresolved_tie"), ([0,0,0],"no_resolved_peak"),
                                ([1,1,1],"weak_signal"), ([0,70,0],"no_resolved_peak"),
                                ([1,70,1],"peak_not_repeated"), ([90,90],"unresolved_tie")]:
            with self.subTest(heights=heights):
                result = compare("A", [reading(i+9, h) for i,h in enumerate(heights)])
                self.assertIsNone(result["recommended_z_mm"])
                if not any(heights):
                    self.assertIn(result["status"], {"weak_signal", "no_resolved_peak"})
                else:
                    self.assertEqual(result["status"], reason)
        rows = [reading(9, 30), reading(10, 120, clipped=True), reading(11, 45)]
        result = compare("A", rows)
        self.assertEqual(result["status"], "saturated_series")
        self.assertIsNone(result["recommended_z_mm"])

    def test_reject_mixed_runs_axes_or_background(self):
        for key, value in [("serial","WRONG"), ("integration_ms", 90), ("excitation_nm", 532), ("averages", 4)]:
            rows = [reading(9, 10), reading(10, 20)]
            rows[1].record["settings"][key] = value
            with self.assertRaises(ValueError):
                compare("X", rows)
        rows = [reading(9, 10), reading(10, 20)]
        with self.assertRaises(ValueError):
            compare("X", rows, background=rows[0])
        rows[1].columns["raman_shift_cm_inverse"] += .1
        with self.assertRaises(ValueError):
            compare("X", rows)

    def test_strict_sweep_review(self):
        self.assertEqual(FocusSweep.model_validate(SWEEP).moves()[0]["target_xyz"], [100,100,10.5])
        for z in ([1,2], [2,2,3], [2,2.001,3], [-1,2,3], [True,2,3], [float("nan"),2,3]):
            with self.assertRaises(ValidationError):
                FocusSweep.model_validate({**SWEEP, "targets":[{**TARGETS[0], "verified_z_mm": z}]})
        for invalid in ({"targets":[TARGETS[0], TARGETS[0]]}, {"glass_reference":"A"},
                        {"settings":{"integration_ms":10}}, {"settings":{**SETTINGS,"excitation_nm":532}}):
            with self.assertRaises(ValidationError):
                FocusSweep.model_validate({**SWEEP, **invalid})


class FocusMCP(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("serial.Serial", side_effect=AssertionError("Real port opened")))
        self.enterContext(patch("lab_runtime.spectra.collect_spectrum", side_effect=AssertionError("Real scan")))
        self.devices = DeviceClient("simulation", self.root)
        self.owner = self.devices.owner
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.mcp = experiment_server(Service(self.runner, mcp_only=True))

    def preview(self):
        rid = self.runner.create("Z sweep", protocol="raman_focus", focus=SWEEP, speeds=SPEEDS)["id"]
        self.assertTrue(self.runner.tick())
        return self.runner.store.get(rid)

    def test_one_approval_distinct_optima_no_exposure_during_motion(self):
        events = []
        move = self.owner._move
        from lab_runtime.spectra import _synthetic_scan

        def motion(*args):
            events.append(self.owner.laser.status()["emission"])
            return move(*args)

        def scan(*args):
            events.append(self.owner.laser.status()["emission"])
            return _synthetic_scan(*args)

        async def exercise():
            async with Client(self.mcp) as c:
                tools = (await c.call_tool("lab_commands", {"category":"raman","search":"focus"})).data
                for name in ("preview_raman_focus","compare_raman_focus","read_raman_focus"):
                    self.assertIn(name, tools["commands"]["raman"])
                missing = (await c.call_tool("preview_raman_focus", {"sweep":SWEEP})).data
                self.assertTrue(missing["speeds_required"])
                self.assertEqual(self.runner.store.runs(), [])
                args = {"sweep":SWEEP,"speeds":SPEEDS,"without_nano":True}
                preview = (await c.call_tool("preview_raman_focus", args)).data
                rid = preview["run_id"]
                for message in ("SIMULATED LASER", "6 scans", "600 ms", "Z10.5", "scan B", "home"):
                    self.assertIn(message, preview["review"])
                self.assertFalse(self.runner.tick())
                self.assertEqual(events, [])
                await c.call_tool("approve_revision", {"run_id":rid,"revision":1})
                for _ in range(25):
                    if not self.runner.tick():
                        break
                run = self.runner.store.get(rid)
                self.assertEqual(run["status"], "completed", run.get("question"))
                self.assertEqual(run["report"]["position"], [100,222,200])
                self.assertEqual(run["report"]["dispenses"], 0)
                self.assertEqual(events.count("simulated_on"), 6)
                self.assertEqual(events.count("simulated_off"), len(run["plan"]["routes"]))
                self.assertEqual(events[-1], "simulated_off")
                self.assertTrue(all(o["laser_exposure"]["final_state"] == "simulated_off" for o in run["observations"]))
                response = await c.call_tool("read_raman_focus", {"run_id":rid})
                self.assertTrue(any(p.type == "image" for p in response.content))
                self.assertTrue(response.structured_content["synthetic"])
                self.assertEqual([t["recommended_z_mm"] for t in response.structured_content["targets"]], [10,10.5])
                scans = [{"run_id":rid,"spectrum_id":o["spectrum_id"],"z_mm":o["tool_target"][2]}
                         for o in run["observations"][:3]]
                same = await c.call_tool("compare_raman_focus", {"name":"A","scans":scans})
                self.assertEqual(same.structured_content["targets"][0]["recommended_z_mm"], 10)
                run["observations"][0]["pose_before"]["capture_pose"][2] += 1
                with self.assertRaisesRegex(ValueError, "approved plan"):
                    analyze_run(self.root, run)
        with patch.object(self.owner, "_move", side_effect=motion), patch("lab_runtime.spectra._synthetic_scan", side_effect=scan):
            asyncio.run(exercise())

    def test_physical_sweep_blocked_before_any_reservation(self):
        async def exercise():
            async with Client(self.mcp) as c:
                reply = (await c.call_tool("preview_raman_focus", {"sweep": SWEEP})).data
                self.assertEqual(reply["status"], "blocked")
                self.assertFalse(reply["can_request_approval"])
        with patch.object(self.runner,"mode","hardware"), patch.object(self.devices,"call", side_effect=AssertionError):
            asyncio.run(exercise())
            with self.assertRaisesRegex(ValueError,"Physical laser control"):
                self.runner.create("focus",protocol="raman_focus",focus=SWEEP,speeds=SPEEDS)
            self.assertEqual(self.runner.store.runs(), [])

    def test_unsigned_or_unauthorized_focus_motion_fails(self):
        run = self.preview()
        plan = run["plan"]
        params = dict(plan=plan,leg=plan["routes"][0]["leg"],generation=self.owner.generation)
        with self.assertRaisesRegex(ValueError, "motion ticket"):
            self.owner.call("move",params)
        changed = copy.deepcopy(plan)
        changed["focus"]["settings"]["laser"]["power_pct"] = 80
        with self.assertRaisesRegex(ValueError, "differs"):
            self.owner.call("move",{**params,"plan":changed})
        with self.owner.laser.exposure(plan["focus"]["settings"], lambda: None):
            with self.assertRaisesRegex(ValueError, "motion is blocked"):
                self.owner.call("move",params)

    def test_interrupted_stationary_exposure_prevents_next_move(self):
        run = self.preview()
        self.runner.control("approve",run["id"],revision=1)
        self.assertTrue(self.runner.tick())
        with patch("lab_runtime.spectra._synthetic_scan",side_effect=TimeoutError("timeout")):
            self.assertTrue(self.runner.tick())
        self.assertEqual(self.owner.laser.status()["emission"],"simulated_off")
        self.assertFalse(self.runner.tick())
        blocked = self.runner.store.get(run["id"])
        self.assertEqual(blocked["status"],"blocked")
        self.assertEqual(blocked["observations"],[])
        self.assertEqual(blocked["uncertain"],"acquire_spectrum")
