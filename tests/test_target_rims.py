import unittest

import cv2
import numpy as np

from lab_runtime.vision_vendor.target_rims import detect_target_rims


class AutomaticRimTests(unittest.TestCase):
    glass = [[15, 15], [240, 15], [240, 90], [15, 90]]
    maps = [np.diag([1 / 3, 1 / 3, 1.])] * 2

    def image(self, *, droplet):
        frame = np.full((108, 265, 3), 70, np.uint8)
        for x in range(0, frame.shape[1], 15):
            cv2.line(frame, (x, 0), (x, 107), (66, 66, 66), 1)
        cv2.polylines(frame, [np.int32(self.glass)], True, (50, 50, 50), 2)
        if droplet:
            cv2.ellipse(frame, (60, 55), (10, 8), 0, 0, 360, (46, 46, 46), 2)
            cv2.ellipse(frame, (60, 55), (7, 5), 0, 0, 360, (88, 88, 88), -1)
            cv2.circle(frame, (63, 53), 2, (110, 110, 110), -1)
        return frame

    def test_stereo_needs_two_distinct_supported_rims(self):
        clear = self.image(droplet=False)
        drop = self.image(droplet=True)
        boxes = [self.glass, self.glass]
        self.assertEqual(detect_target_rims([clear, clear], self.maps, boxes), [])
        unmatched, = detect_target_rims([clear, drop], self.maps, boxes)
        self.assertEqual(unmatched["first_px"], [])
        self.assertGreaterEqual(len(unmatched["second_px"]), 8)
        matched, = detect_target_rims([drop, drop], self.maps, boxes)
        self.assertGreaterEqual(len(matched["first_px"]), 8)
        self.assertGreaterEqual(len(matched["second_px"]), 8)

    def test_saturation_is_reported_and_a_flat_glint_has_no_rim(self):
        frame = self.image(droplet=False)
        cv2.circle(frame, (80, 58), 6, (220, 220, 220), -1)
        self.assertEqual(detect_target_rims([frame, frame], self.maps, [self.glass]*2), [])
        frame.fill(255)
        with self.assertRaisesRegex(ValueError, "exposure"):
            detect_target_rims([frame, frame], self.maps, [self.glass]*2)
