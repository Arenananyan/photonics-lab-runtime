import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from lab_runtime.optics import Camera


class ExposureEvidenceTests(unittest.TestCase):
    def test_adjustment_is_verified_recorded_and_reapplied_to_future_captures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            camera = Camera("simulation", root)
            initial = camera.capture_raw_pair({"run_id": "initial"})
            changed = camera.capture_raw_pair({"run_id": "lower", "exposure_stops": 2})
            camera = Camera("simulation", root)
            ordinary = camera.capture_raw_pair({"run_id": "repeat"})
            expected = {"sim-left": -7, "sim-right": -7}
            self.assertEqual(changed["exposure"]["targets_log2_s"], expected)
            self.assertEqual(ordinary["exposure"]["targets_log2_s"], expected)
            self.assertEqual(camera.exposure_status()["selected_targets"], expected)
            self.assertNotIn("requested_reduction_stops", ordinary["exposure"])
            for before, after, repeat in zip(initial["images"], changed["images"], ordinary["images"]):
                frame = cv2.imread(str(root / before))
                dark = cv2.imread(str(root / after))
                np.testing.assert_array_equal(dark, cv2.convertScaleAbs(frame, alpha=.25))
                np.testing.assert_array_equal(dark, cv2.imread(str(root / repeat)))
            saved = json.loads((root / changed["images"][0]).with_name("evidence.json").read_text())
            self.assertEqual(changed, saved)
            twice = camera.capture_raw_pair({"run_id": "lower_again", "exposure_stops": 1})
            self.assertEqual(twice["exposure"]["targets_log2_s"], {"sim-left": -8, "sim-right": -8})

    def test_changed_camera_ids_do_not_inherit_previous_pair_settings(self):
        with tempfile.TemporaryDirectory() as tmp, patch("platform.system", return_value="Windows"):
            camera = Camera("hardware", tmp)
            camera._save_exposure({"camera-a": -7, "camera-b": -8})
            self.assertEqual(camera._exposure_targets(["camera-c", "camera-b"]), {})
            self.assertEqual(camera._exposure_targets(["camera-b", "camera-a"]), {"camera-a": -7, "camera-b": -8})
