import unittest

from lab_runtime.tracking import assess_observation


def capture(xy=None, at=10, kind="observation"):
    return {
        "kind": kind,
        "quality": "ok",
        "center_quality": "ok",
        "calibration_revision": "original",
        "camera_ids": ["A", "B"],
        "camera_order": [1, 0],
        "captured_at": at,
        "slide_center_xy": [100, 100],
        "slide_polygon_xy": [[62, 87.5], [138, 87.5], [138, 112.5], [62, 112.5]],
        "drops": [] if xy is None else [{"status": "matched", "center_xy": xy}],
    }


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.reference = capture(kind="reference", at=8)
        self.landing = capture([110, 94], at=10)
        self.run = {
            "observations": [self.reference, self.landing],
            "deposition_interval": [8, 10],
        }

    def test_off_target_first_landing_is_a_valid_observation(self):
        run = {
            "plan": {"target_xy": [100, 100]},
            "observations": [self.reference],
            "deposition_interval": None,
        }
        self.assertIsNone(assess_observation(run, self.landing))

    def test_unobserved_gap_and_small_changes_never_reset_landing(self):
        self.run["observations"].append(capture(None, at=11))
        self.run["observations"].append(capture([113, 94], at=12))
        self.assertIsNotNone(assess_observation(self.run, capture([116, 94], at=13)))
        self.assertIsNone(assess_observation(self.run, capture([111, 94], at=14)))

    def test_slide_motion_or_recalibration_blocks_comparison(self):
        capture1 = capture([110, 94])
        capture1["slide_polygon_xy"].reverse()
        self.assertIsNone(assess_observation(self.run, capture1))
        capture1["slide_polygon_xy"][0][1] += 6
        self.assertIsNotNone(assess_observation(self.run, capture1))
        self.assertIsNotNone(
            assess_observation(
                self.run, dict(capture([110, 94]), calibration_revision="new")
            )
        )

    def test_ambiguous_drop_identity_and_one_camera_glare(self):
        multiple = capture([110, 94])
        multiple["drops"].append({"center_xy": [120, 100], "status": "matched"})
        self.assertIsNotNone(assess_observation(self.run, multiple))
        glare = dict(
            capture(),
            center_quality="uncertain",
            quality="uncertain",
            drops=[{"status": "review", "center_xy": None}],
        )
        self.assertIsNone(assess_observation(self.run, glare))
        self.assertIsNotNone(assess_observation(self.run, capture([215, 94])))
