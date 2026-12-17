import unittest

import cv2
import numpy as np

from lab_runtime.vision_vendor.target_measurement import measure_reviewed_targets


class ReviewedTargetsTests(unittest.TestCase):
    def setUp(self):
        self.box = np.array([[20, 10], [95, 10], [95, 35], [20, 35]], float)
        self.origins = np.array([[7, 13], [50, 25]])
        self.maps = []
        self.images = []
        self.corners = []
        self.rim = {}
        angle = 2*np.pi*np.arange(16)/16
        for i, origin in enumerate(self.origins):
            h = np.eye(3)
            h[:2, :2] *= 5
            h[:2, 2] = origin
            self.maps.append(np.linalg.inv(h))
            box = self.box*5 + origin
            frame = np.full((240, 580, 3), 160, np.uint8)
            cv2.polylines(frame, [np.int32(box)], True, (80, 80, 80), 2, cv2.LINE_AA)
            center = np.array([50 + i*.8, 23])*5 + origin
            cv2.ellipse(frame, np.int32(center), (18, 12), 0, 0, 360, (82, 65, 71), 2, cv2.LINE_AA)
            self.images.append(frame)
            self.corners.append((box if i == 0 else np.roll(box[::-1], 1, axis=0)).tolist())
            samples = center + np.column_stack((18*np.cos(angle), 12*np.sin(angle)))
            self.rim[("first_px", "second_px")[i]] = samples.tolist()

    def measure(self, *rims):
        return measure_reviewed_targets(self.images, self.maps, self.corners, list(rims))

    def test_corresponding_visible_rims_in_original_pixels(self):
        result = self.measure(self.rim)
        np.testing.assert_allclose(result["glass_center_xy"], [57.5, 22.5])
        self.assertEqual(result["targets_xy_mm"], [[50.4, 23]])
        self.assertAlmostEqual(result["drops"][0]["view_difference_mm"], .8, places=4)

    def test_duplicate_and_one_view_annotations_do_not_generate_targets(self):
        result = self.measure(self.rim, self.rim)
        self.assertEqual([r["review_reason"] for r in result["drops"]], ["ambiguous", "ambiguous"])
        self.assertEqual(result["targets_xy_mm"], [])
        result = self.measure({"first_px": self.rim["first_px"]})
        self.assertEqual(result["drops"][0]["review_reason"], "one_view")
        self.assertEqual(result["targets_xy_mm"], [])

    def test_flat_pixels_or_degenerate_annotations_do_not_support_rim(self):
        x,y = np.rint(np.mean(self.rim["first_px"], axis=0)).astype(int)
        self.images[0][y-22:y+23, x-26:x+27] = 160
        self.assertEqual(self.measure(self.rim)["drops"][0]["review_reason"], "insufficient_visible_rim")
        for first in ([self.rim["first_px"][0]] * 12, self.rim["first_px"][:9],
                      [[x+v, y] for v in range(10)]):
            with self.subTest(first=first):
                self.assertEqual(self.measure(dict(self.rim, first_px=first))["targets_xy_mm"], [])

    def test_outside_slide_or_capture(self):
        rim = dict(self.rim, first_px=(np.array(self.rim["first_px"]) - [0, 75]).tolist())
        self.assertEqual(self.measure(rim)["drops"][0]["review_reason"], "rim_outside_glass")
        for point in ([-1., 44.], [10., 241.], [float("nan"), 15.]):
            with self.subTest(point=point), self.assertRaises(ValueError):
                self.measure(dict(self.rim, first_px=[point, *self.rim["first_px"][1:]]))

    def test_outlines_must_be_visible_and_agree_in_bed_coordinates(self):
        self.images[0][:] = 255
        with self.assertRaisesRegex(ValueError, "edges"):
            self.measure(self.rim)
        self.images[0] = self.images[1]
        self.corners[0] = self.corners[1]
        with self.assertRaisesRegex(ValueError, "differ"):
            self.measure()

    def test_crossed_or_implausible_slide(self):
        box = np.asarray(self.corners[0])
        for coords in (box[[0, 2, 1, 3]], .5*box):
            self.corners[0] = coords
            with self.assertRaises(ValueError):
                self.measure()
