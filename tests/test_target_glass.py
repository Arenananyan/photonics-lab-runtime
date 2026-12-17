import unittest

import cv2
import numpy as np

from lab_runtime.vision_vendor.target_glass import detect_target_glass


class TargetGlassTests(unittest.TestCase):
    matrices = [np.array([[1/3, 0, -15], [0, 1/3, -15], [0, 0, 1]])] * 2

    @staticmethod
    def frame(rectangles, grid=True):
        image = np.full((690, 690), 95, np.uint8)
        if grid:
            for at in range(45, 646, 15):
                cv2.line(image, (at, 45), (at, 644), 68)
                cv2.line(image, (45, at), (644, at), 68)
        for cx, cy, degrees in rectangles:
            corners = cv2.boxPoints(((cx, cy), (225, 75), degrees))
            cv2.polylines(image, [np.int32(np.rint(corners))], True, 32, 2, cv2.LINE_AA)
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)

    def test_finite_rotated_glass_in_independent_views(self):
        one = self.frame([(360, 330, 23)], grid=False)
        two = self.frame([(358, 332, 22)], grid=False)
        corners = detect_target_glass([one, two], self.matrices)
        np.testing.assert_allclose(np.mean(corners, axis=1), [[360, 330], [358, 332]], atol=3)

    def test_grid_or_single_view_cannot_define_glass(self):
        grid = self.frame([])
        slide = self.frame([(360, 330, 23)])
        for pair in ([grid, grid], [slide, grid]):
            with self.subTest(), self.assertRaisesRegex(ValueError, "four matching edges"):
                detect_target_glass(pair, self.matrices)

    def test_two_matching_outlines_require_review(self):
        image = self.frame([(345, 267, 23), (390, 468, -15)])
        with self.assertRaisesRegex(ValueError, "Several glass outlines"):
            detect_target_glass([image, image.copy()], self.matrices)
