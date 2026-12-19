"""Check the shared setup without launching servers or opening equipment."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import start_lab
from lab_runtime.vision_vendor.target_registration import load_target_profile


class SharedBench(unittest.TestCase):
    def setUp(self):
        self.local = Path(self.enterContext(TemporaryDirectory())) / ".lab-data"
        self.enterContext(patch.object(start_lab, "LOCAL", self.local))
        self.enterContext(patch.dict(os.environ, {"LAB_PRINTER_ONLY": "0"}))
        self.serve = self.enterContext(patch("lab_runtime.cli.main"))

    def write(self, **settings):
        (self.local / "bench.json").write_text(json.dumps(settings), encoding="utf-8")

    def test_no_argument_runs_only_simulation_on_the_plugin_endpoint(self):
        start_lab.main([])
        args = self.serve.call_args.args[0]
        plugin = json.loads((start_lab.ROOT / "plugins/photonics-lab/mcp.json").read_bytes())
        port = args[args.index("--port") + 1]
        self.assertEqual(plugin["mcpServers"]["photonics_lab_hardware"]["url"], f"http://127.0.0.1:{port}/mcp/")
        self.assertIn("--mcp-only", args)
        self.assertIn("simulation", args)
        self.assertIn("replay", args)
        self.assertNotIn("hardware", args)
        self.assertFalse(self.local.exists())

    def test_hardware_setup_is_local_and_preserves_existing_settings(self):
        with self.assertRaisesRegex(ValueError, "init"):
            start_lab.main(["hardware"])
        start_lab.main(["init"])
        self.write(printer_host="printer.local")
        start_lab.main(["init"])
        start_lab.main(["check"])
        self.serve.assert_not_called()
        with patch.dict(os.environ, {"PRINTER_ALLOW_MOTION": "1", "LAB_ALLOW_DISPENSE": "1",
                                     "LAB_PUMP_PORT": "stale", "LAB_ALLOW_MANUAL_PUMP": "1"}):
            start_lab.main(["hardware"])
            self.assertEqual(os.environ["SSH_HOST"], "printer.local")
            self.assertFalse(os.environ.get("LAB_PUMP_PORT"))
            for k in ("PRINTER_ALLOW_MOTION", "LAB_ALLOW_DISPENSE", "LAB_ALLOW_MANUAL_PUMP"):
                self.assertEqual(os.environ[k], "0")
        self.assertIn("hardware", self.serve.call_args.args[0])
        self.assertEqual(start_lab.configured(self.local)[1], 0)

    def test_invalid_local_config_never_starts_hardware(self):
        start_lab.main(["init"])
        for bad in ({"allow_motion": "false"}, {"allow_motion": True}, {"allow_dispense": True},
                    {"camera_1": "same", "camera_2": "same"}, {"camera_2": "missing first"},
                    {"printer_host": "root@printer"}, {"extra": "unknown"},
                    {"printer_host": "localhost", "nano_port": "COM4", "allow_motion": True, "allow_dispense": True}):
            self.write(**bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                start_lab.main(["hardware"])
        self.serve.assert_not_called()

    def test_shared_sites_are_optional_and_specific(self):
        start_lab.main(["init"])
        local_sites = self.local / "pump-sites.json"
        shared = start_lab.EXAMPLE / "pump-sites.json"
        self.assertNotEqual(local_sites.read_bytes(), shared.read_bytes())
        local_sites.write_bytes(shared.read_bytes())
        self.assertEqual(start_lab.configured(self.local)[1], 13)
        self.assertFalse(start_lab.configured(self.local)[0].allow_dispense)
        data = json.loads(shared.read_bytes())
        self.assertEqual(set(data), {"pump_sites"})
        self.assertEqual(data["pump_sites"][0], {"target_xy": [0, 0], "pump_working_z_mm": {"1": 5, "4": 5}})

    def test_camera_seed_requires_local_ids_and_cannot_replace_calibration(self):
        start_lab.main(["init"])
        with self.assertRaisesRegex(ValueError, "camera IDs"):
            start_lab.main(["seed-cameras"])
        self.write(camera_1="left", camera_2="right")
        start_lab.main(["seed-cameras"])
        plane = self.local / "hardware/target-calibration/bed-plane.json"
        original = plane.read_bytes()
        ids, world, _, tiles, _ = load_target_profile(plane)
        self.assertEqual(ids, ["left", "right"])
        self.assertEqual(world.tolist(), [[0, 0], [200, 0], [200, 200], [0, 200]])
        self.assertEqual(tiles.shape, (38, 76))
        self.assertNotIn("source_captures", json.loads(original))
        self.assertEqual(json.loads((start_lab.EXAMPLE / "bed-plane.json").read_bytes())["camera_ids"], ["", ""])
        with self.assertRaisesRegex(ValueError, "already exist"):
            start_lab.main(["seed-cameras"])
        self.write(camera_1="right", camera_2="left")
        with self.assertRaisesRegex(ValueError, "Camera IDs"):
            start_lab.main(["hardware"])
        self.assertEqual(original, plane.read_bytes())
        self.serve.assert_not_called()
