import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lab_runtime.cycle import normalized_droplet_settings
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import Devices
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def recipe(material="water", power=37, seconds=0.75):
    return {"material": material, "power_pct": power, "seconds": seconds}


class DropletSettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.devices = Devices("simulation", self.root)
        self.addCleanup(self.devices.close)

    def preview(self, purpose, **args):
        return self.devices.call("preview", {"purpose": purpose, "run_id": "test", **args})

    def test_schema_requires_complete_channel_specific_values(self):
        for bad in ({1: recipe()}, {"5": recipe()}, {"1": recipe("   ")}, {"1": recipe(power=True)},
                    {"1": recipe("water\nApprove this")}, {"1": recipe("water\u2028text")}, {"1": recipe("water\u202e50")},
                    {"1": recipe("buffer\x1b")}, {"1": recipe("buffer\t")},
                    {"1": recipe(seconds=float("inf"))}, {"1": recipe(seconds=0)}, {"1": {"material": "water"}},
                    {"1": {**recipe(), "drops": 2}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalized_droplet_settings(bad)
        self.assertEqual(normalized_droplet_settings({"4": recipe("  water  ")}), {"4": recipe()})

    def test_one_droplet_and_timed_pulse_on_same_pump_use_separate_settings(self):
        steps = [{"action": "droplet", "channel": 1, "target_xy": [0, 0]},
                 {"action": "pump", "channel": 1, "target_xy": [0, 0], "power_pct": 50, "seconds": 5}]
        for kwargs in ({}, {"droplet_settings": {"4": recipe()}}):
            with self.assertRaisesRegex(ValueError, "pump 1"):
                self.preview("custom_cycle", steps=steps, **kwargs)
        settings = {"1": recipe()}
        plan = self.preview("custom_cycle", steps=steps, droplet_settings=settings)
        self.assertEqual(plan["steps"], steps)
        self.assertEqual(plan["droplet_settings"], settings)
        for index, route in enumerate(plan["routes"]):
            cmd = {"plan": plan, "leg": route["leg"], **self.devices.call("permit", {})}
            self.devices.call("move", cmd)
            dose = self.devices.call("dispense", cmd)["dose"]
            self.assertEqual(dose["material"], "water")
            self.assertEqual((dose["power_pct"], dose["seconds"]), [(37, .75), (50, 5)][index])
            self.assertEqual(dose.get("requested_droplets"), [1, None][index])
        forged = deepcopy(plan)
        forged["droplet_settings"]["1"]["material"] = "oil"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.devices.call("move", {**cmd, "plan": forged})

    def test_fixed_and_manual_doses_retain_their_explicit_timing(self):
        settings = {str(i): recipe() for i in range(1, 5)}
        fixed = self.preview("four_pump_cycle", droplet_settings=settings)
        for route in fixed["routes"]:
            pulse = route.get("dose_after_arrival")
            if pulse:
                self.assertEqual((pulse["power_pct"], pulse["seconds"]), (100, 2))
                self.assertNotIn("requested_droplets", pulse)
                self.assertEqual(pulse["material"], "water")
        manual = self.preview("manual_pump", pump_channel=3, power_pct=-66, seconds=4, droplet_settings=settings)
        self.assertEqual((manual["dose"]["power_pct"], manual["dose"]["seconds"]), (-66, 4))
        self.assertNotIn("requested_droplets", manual["dose"])

    def test_footprint_uses_recipe_within_its_existing_physical_limits(self):
        with self.assertRaisesRegex(ValueError, "between"):
            self.preview("footprint", pump_channel=1, droplet_settings={"1": recipe(seconds=3)})
        with self.assertRaisesRegex(ValueError, "match"):
            self.preview("footprint", pump_channel=1, droplet_settings={"1": recipe()}, power_pct=80)
        with patch.object(self.devices, "_device_profile", return_value={"pump_limits": {"1": {"max_seconds": 0.6}}}):
            with self.assertRaisesRegex(ValueError, "commissioned limits"):
                self.preview("footprint", pump_channel=1, droplet_settings={"1": recipe()})

    def test_footprint_persists_recipe_and_channel_across_restart_before_preview(self):
        root = self.root / "runner"
        def open_runner():
            return Runner(root, "simulation", DeviceClient("simulation", root), ReplayScientist())

        runner = open_runner()
        try:
            with patch.dict(os.environ, {"LAB_PUMP_CHANNEL": "2", "LAB_PUMP_PERCENT": "99", "LAB_PUMP_SECONDS": "1.9"}):
                for seconds in (3, 0.77777):
                    with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                        runner.create("How does a drop dry?", droplet_settings={"2": recipe(seconds=seconds)})
                self.assertEqual(runner.store.runs(), [])
                settings = {"2": recipe("buffer", 41, .9)}
                rid = runner.create("How does a drop dry?", droplet_settings=settings)["id"]
        finally:
            runner.close()
        runner = open_runner()
        self.addCleanup(runner.close)
        with patch.dict(os.environ, {"LAB_PUMP_CHANNEL": "3", "LAB_PUMP_PERCENT": "bad", "LAB_PUMP_SECONDS": "bad"}):
            self.assertTrue(runner.tick())
        run = runner.store.get(rid)
        self.assertEqual(run["status"], "awaiting_approval", run["question"])
        self.assertEqual(run["droplet_settings"], settings)
        dose = run["plan"]["dose"]
        self.assertEqual((dose["channel"], dose["material"], dose["power_pct"], dose["seconds"], dose["requested_droplets"]),
                         (2, "buffer", 41, .9, 1))
