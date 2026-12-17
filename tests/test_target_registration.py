import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from lab_runtime.vision_vendor.target_registration import register_target_pair


class TargetRegistrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "bed-plane.json"
        self.ids = ["camera-east", "camera-west"]
        self.world = np.float32([[0, 0], [200, 0], [200, 200], [0, 200]])
        self.corners = np.array([
            [[250, 220], [1340, 140], [1280, 800], [350, 870]],
            [[525, 155], [1525, 270], [1480, 930], [470, 850]],
        ])
        self.anchors = [
            {"mark": m, "xy_mm": self.world[j].tolist(), "first_px": self.corners[0,j].tolist(),
             "second_px": self.corners[1,j].tolist()} for j, m in enumerate("ABCD")
        ]
        self.profile = {"image_size": [1920, 1080], "camera_ids": self.ids,
                        "anchors": self.anchors, "mark_templates": "tiles.png"}
        self.path.write_text(json.dumps(self.profile))
        self.tiles = np.random.default_rng(12468).integers(24, 232, (38, 76), dtype=np.uint8)
        cv2.imwrite(str(root / "tiles.png"), self.tiles)
        self.images = []
        self.shifts = np.array([[3, -2], [-4, 4]])
        for i, shift in enumerate(self.shifts):
            image = np.full((1080, 1920), 41, dtype=np.uint8)
            for j, (x,y) in enumerate(self.corners[i] + shift):
                tile = self.tiles[19*i:19*(i+1), 19*j:19*(j+1)]
                image[y-9:y+10,x-9:x+10] = tile // 4 + 7
            self.images.append(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR))

    def register(self):
        return register_target_pair(self.images, self.ids, self.path)

    def test_both_live_transforms_follow_observed_dots_in_darker_frames(self):
        result = self.register()
        for i, matrix in enumerate(result["pixel_to_bed_xy_mm"]):
            observed = np.array([a["pixels"][i] for a in result["anchors"]], np.float32)
            np.testing.assert_array_equal(observed, self.corners[i] + self.shifts[i])
            measured = cv2.perspectiveTransform(observed[None], np.array(matrix))[0]
            np.testing.assert_allclose(measured, self.world, atol=1e-5)

    def test_rejects_wrong_role_even_if_frame_dimensions_match(self):
        with self.assertRaisesRegex(ValueError, "identities or order"):
            register_target_pair(self.images, self.ids[::-1], self.path)
        with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
            register_target_pair(self.images[::-1], self.ids, self.path)

    def test_rejects_missing_or_incoherently_displaced_mark(self):
        x, y = self.corners[0,1] + self.shifts[0]
        orig = self.images[0][y-9:y+10,x-9:x+10].copy()
        self.images[0][y-9:y+10,x-9:x+10] = 41
        with self.assertRaisesRegex(ValueError, "missing or ambiguous"):
            self.register()
        self.images[0][y-9:y+10,x-4:x+15] = orig
        with self.assertRaisesRegex(ValueError, "do not agree"):
            self.register()

    def test_rejects_ambiguous_anchor(self):
        x, y = self.corners[1,0]
        tile = self.tiles[19:38,:19] // 4 + 7
        for dx in (-10,10):
            self.images[1][y-9:y+10,x+dx-9:x+dx+10] = tile[:, :, None]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.register()

    def test_rejects_external_template_and_degenerate_reference_corners(self):
        self.profile["mark_templates"] = "../bad.png"
        self.path.write_text(json.dumps(self.profile))
        with self.assertRaisesRegex(ValueError, "sibling PNG"):
            self.register()
        self.profile["mark_templates"] = "tiles.png"
        self.profile["anchors"][3]["xy_mm"] = self.profile["anchors"][2]["xy_mm"]
        self.path.write_text(json.dumps(self.profile))
        with self.assertRaisesRegex(ValueError, "corners"):
            self.register()
