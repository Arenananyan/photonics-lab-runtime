"""Independent stereo replays and new runtime footprint/capture tests (no live devices)."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from lab_runtime.optics import Camera, analyze_pair, change_area, checked_pose
from lab_runtime.vision_vendor.registration import CAPTURE_POSE, load_registration

PROFILE = (
    Path(__file__).resolve().parents[1]
    / "lab_runtime/vision_vendor/replacement-bed-20261203.json"
)
FIXTURES = Path(__file__).with_name("vision_fixtures")


def replay(name, profile=PROFILE):
    """Restore archived slide and fiducial crops to their source pixel coordinates."""
    strips = np.vsplit(cv2.imread(str(FIXTURES / name)), 2)
    anchors, _ = load_registration(profile)
    origins = (
        [(512, 436), (730, 480)]
        if name == "slide-bright-reflection.png"
        else [(520, 208), (715, 275)]
    )
    keys = ["first_px", "second_px"]
    if name == "slide-dec14-marks-and-glass.jpg":
        origins = [(765, 250), (825, 215)]
        keys.reverse()
    views = []
    for strip, (x, y), key in zip(strips, origins, keys):
        height, width = strip.shape[0], strip.shape[1] - len(anchors) * 92
        frame = np.full((1080, 1920, 3), 180, np.uint8)
        frame[y : y + height, x : x + width] = strip[:, :width]
        for i, anchor in enumerate(anchors):
            u, v = np.rint(anchor[key]).astype(int)
            frame[v - 46 : v + 46, u - 46 : u + 46] = strip[
                :92, width + i * 92 : width + (i + 1) * 92
            ]
        views.append(frame)
    return views


class OpticsTests(unittest.TestCase):
    def test_two_three_and_bright_glare_retained_across_camera_order(self):
        cases = [
            ("slide-two-drops.png", [[167, 62], [145, 59]]),
            ("slide-three-drops.png", [[193, 57], [167, 63], [145, 60]]),
            (
                "slide-bright-reflection.png",
                [[196.4, 119.2], [178.4, 115.0], [152.1, 117.8]],
            ),
        ]
        for name, expected in cases:
            frames = replay(name)
            for ordered in (frames, frames[::-1]):
                result = analyze_pair(ordered, PROFILE)
                rows = result["drops"]
                self.assertEqual(
                    [r["id"] for r in rows], list(range(1, len(expected) + 1))
                )
                np.testing.assert_allclose(
                    [r["center_xy"] for r in rows], expected, atol=2
                )
                self.assertTrue(
                    all(
                        r["status"] == "matched" and len(r["pixels"]) == 2 for r in rows
                    )
                )
                self.assertTrue(
                    all(r["area_mm2"] is None for r in rows)
                )  # no empty reference in this replay

    def test_reaimed_december_cameras_and_low_contrast_reference(self):
        profile = PROFILE.with_name("replacement-bed-20261212.json")
        result = analyze_pair(
            replay("slide-dec14-marks-and-glass.jpg", profile), profile
        )
        np.testing.assert_allclose(result["slide_center_xy"], [113, 32], atol=2)
        self.assertEqual(result["camera_order"], [1, 0])

    def test_archived_pair_supports_dyed_footprint_but_clear_boundary_needs_review(
        self,
    ):
        clean = replay("glass-slide.jpg")
        reference = analyze_pair(clean, PROFILE)
        sample = analyze_pair(
            replay("slide-two-drops.png"),
            PROFILE,
            reference=(clean, reference["bed_to_image"]),
        )
        yellow, clear = sample["drops"]
        self.assertGreater(yellow["area_mm2"], 0)
        self.assertTrue(all(a > 0 for a in yellow["view_areas_mm2"]))
        self.assertIsNone(clear["area_mm2"])
        self.assertIsNotNone(clear["uncertainty"])
        self.assertEqual(sample["quality"], "uncertain")
        self.assertEqual(sample["center_quality"], "ok")

    def test_empty_slide_and_one_camera_reflection(self):
        views = replay("glass-slide.jpg")
        result = analyze_pair(views, PROFILE)
        self.assertEqual(result["drops"], [])
        self.assertEqual(result["quality"], "ok")
        cv2.circle(views[0], (663, 330), 4, (232, 232, 232), -1, cv2.LINE_AA)
        result = analyze_pair(views, PROFILE)
        self.assertEqual(result["quality"], "uncertain")
        self.assertEqual(result["drops"][0]["status"], "review")
        self.assertIsNone(result["drops"][0]["center_xy"])

    def test_reference_subtracted_area_decreases_and_glare_suppresses_estimate(self):
        clean = np.full((73, 73, 3), 170, np.uint8)
        areas = []
        for radius in (12, 9, 6):
            wet = clean.copy()
            cv2.circle(wet, (36, 36), radius, (125, 80, 130), -1)
            area = change_area(wet, clean)
            self.assertIsNotNone(area)
            self.assertAlmostEqual(area, np.pi * radius**2 / 9, delta=9)
            areas.append(area)
        self.assertTrue(areas[0] > areas[1] > areas[2])
        self.assertIsNone(change_area(np.full_like(clean, 255), clean))

    def test_visible_clear_rim_shrinking_on_graph_paper(self):
        # No chromatic signal: only a closed refractive rim and a single small glint.
        clean = np.full((73, 73, 3), 170, np.uint8)
        for i in range(0, 73, 12):
            cv2.line(clean, (0, i), (72, i), (155, 158, 160), 1)
            cv2.line(clean, (i, 0), (i, 72), (155, 158, 160), 1)
        areas = []
        for radius in (12, 10, 8, 6):
            sample = clean.copy()
            cv2.circle(sample, (36, 36), radius, (128, 128, 128), 2, cv2.LINE_AA)
            cv2.circle(sample, (32, 34), 1, (226, 226, 226), -1)
            areas.append(change_area(sample, clean))
        self.assertTrue(
            all(0 < small < large for large, small in zip(areas, areas[1:]))
        )

    def test_capture_archives_pair_metadata_and_never_reuses_filenames(self):
        with tempfile.TemporaryDirectory() as tmp:
            camera = Camera("simulation", tmp)
            args = {
                "run_id": "sample",
                "kind": "reference",
                "index": 0,
                "captured_at": 10.5,
            }
            ref = camera.capture(args)
            second = camera.capture(args)
            self.assertNotEqual(ref["capture_id"], second["capture_id"])
            self.assertEqual(ref["captured_at"], 10.5)
            self.assertEqual(ref["drops"], [])
            data = [
                camera.capture(dict(args, kind="observation", index=i, scenario="fast"))
                for i in range(3)
            ]
            self.assertGreater(
                data[0]["drops"][0]["area_mm2"], data[2]["drops"][0]["area_mm2"]
            )
            glare = camera.capture(
                dict(args, kind="observation", index=1, scenario="glare")
            )
            self.assertEqual(glare["quality"], "uncertain")
            self.assertIsNone(glare["drops"][0]["area_mm2"])
            for result in [ref, second, *data, glare]:
                for path in result["images"]:
                    file = Path(tmp) / path
                    self.assertTrue(file.is_file())
                    meta = json.loads(file.with_name("evidence.json").read_text())
                    self.assertEqual(meta["mode"], "simulation")

    def test_hardware_adapter_checks_pose_and_records_native_metadata(self):
        views = replay("glass-slide.jpg")

        def fake_process(args, **kwargs):
            now = time.time()
            for i, frame in enumerate(views, 1):
                cv2.imwrite(str(Path(args[-1]) / f"camera-{i}.png"), frame)
            return subprocess.CompletedProcess(
                args, 0, json.dumps({"frame_times": [now, now + 0.001]}).encode(), b""
            )

        env = {
            "LAB_CAMERA_1": "left-serial",
            "LAB_CAMERA_2": "right-serial",
            "LAB_BED_PROFILE": str(PROFILE),
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, env),
            patch("lab_runtime.optics.native_helper", return_value="/mock"),
            patch("subprocess.run", side_effect=fake_process),
        ):
            pose = {"capture_pose": list(CAPTURE_POSE), "motion_time": 42.0}
            camera = Camera("hardware", tmp, lambda: pose)
            result = camera.capture(
                {"run_id": "bench", "kind": "reference", "index": 0}
            )
            self.assertEqual(result["quality"], "ok")
            self.assertEqual(result["camera_ids"], ["left-serial", "right-serial"])
            self.assertEqual(result["pose_after"], pose)
            self.assertNotEqual(result["calibration_revision"], "synthetic-stereo-v1")
            readings = iter([pose, dict(pose, motion_time=43.0)])
            camera.pose_reader = lambda: next(readings)
            with self.assertRaisesRegex(ValueError, "Printer or calibration changed"):
                camera.capture({"run_id": "bench", "kind": "observation", "index": 0})

    def test_registered_pose_required_before_camera_capture(self):
        ok = {"capture_pose": list(CAPTURE_POSE), "motion_time": 3}
        self.assertEqual(checked_pose(lambda: ok), ok)
        with self.assertRaises(ValueError):
            checked_pose(lambda: dict(ok, capture_pose=[0, 0, 50]))
        with self.assertRaises(ValueError):
            checked_pose(lambda: dict(ok, motion_time=float("nan")))
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"LAB_CAMERA_1": "", "LAB_CAMERA_2": ""}),
            self.assertRaisesRegex(ValueError, "camera IDs"),
        ):
            Camera("hardware", tmp).capture(
                {"kind": "reference", "run_id": "test", "index": 0}
            )


if __name__ == "__main__":
    unittest.main()
