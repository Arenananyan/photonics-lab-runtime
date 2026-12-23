"""Use saved, synthetic A-D stereo pairs to check interpolation and camera identity."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastmcp import Client
from pydantic import ValidationError

from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.raman_height import StereoPoint, ZObservation, estimate, fit, predict
from lab_runtime.raman_search import SearchTarget, starting_point
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def pair(z, center=(90, 92)):
    delta = np.array([2 * (z - 10), 0.])
    return np.array([center + delta, center - delta])


class HeightTests(unittest.TestCase):
    def test_interpolation_locality_ambiguity_and_extrapolation(self):
        zs = [8, 10, 12]
        points = [pair(z) for z in zs]
        model = fit(zs, points, .2)
        self.assertAlmostEqual(predict(model, pair(10.75), .2)["estimated_focus_z_mm"], 10.75)
        for observation in (pair(13), pair(7), pair(10, (95, 104)), pair(10) + [[0, 2], [0, -2]]):
            with self.assertRaises(ValueError):
                predict(model, observation, .2)
        for heights, pairs in (([9, 9, 11], points), (zs, [pair(10)]*3),
                               (zs, [pair(8), pair(11.9), pair(12)]),
                               (zs, [pair(8), pair(10, (81, 90)), pair(12)])):
            with self.assertRaises(ValueError):
                fit(heights, pairs, .2)
        with self.assertRaises(ValidationError):
            StereoPoint(run_id="a"*32, capture_id="b"*32, first_px=[10, 20])

    def test_original_stereo_evidence_through_mcp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        profile = root / "target-calibration"
        profile.mkdir()
        path = profile / "bed-plane.json"
        self.enterContext(patch.dict(os.environ, {"LAB_TARGET_BED_PROFILE": str(path)}))
        runner = Runner(root, "simulation", DeviceClient("simulation", root), ReplayScientist())
        self.addCleanup(runner.close)
        mcp = experiment_server(Service(runner, mcp_only=True))
        ids = ["left", "right"]
        tiles = np.random.default_rng(42).integers(10, 180, (38, 76), np.uint8)
        self.assertTrue(cv2.imwrite(str(profile / "marks.png"), tiles))
        anchors = [{"mark": letter, "xy_mm": xy} for letter, xy in zip(
            "ABCD", ([0, 0], [200, 0], [200, 200], [0, 200]))]
        observations = []
        for n, z in enumerate((8, 10, 12, 10.5)):
            rid, cid = f"{n+1:032x}", f"{n+11:032x}"
            relative = Path("runs", rid, "captures", cid)
            folder = root / relative
            folder.mkdir(parents=True)
            observed = {"run_id": rid, "capture_id": cid}
            images = []
            for i, key in enumerate(("first_px", "second_px")):
                origin = [320 + 15*i, 180 + 10*i]
                frame = np.full((1080, 1920, 3), 110, np.uint8)
                for j, anchor in enumerate(anchors):
                    x, y = (np.array(anchor["xy_mm"]) * 3 + origin).tolist()
                    frame[y-9:y+10, x-9:x+10] = tiles[19*i:19*i+19, 19*j:19*j+19, None]
                    anchor[key] = [x, y]
                center = (pair(z)[i] * 3 + origin).astype(int).tolist()
                cv2.circle(frame, tuple(center), 3, (10, 10, 10), -1)
                observed[key] = center
                images.append((relative / f"camera-{i+1}.png").as_posix())
                self.assertTrue(cv2.imwrite(str(root / images[-1]), frame))
            evidence = {"kind": "raw_pair", "mode": "simulation", "registered": False, "camera_ids": ids,
                        "images": images, "capture_id": cid, "frame_times": [n + .01, n + .02]}
            (folder / "evidence.json").write_text(json.dumps(evidence))
            runner.store.write({"id": rid, "status": "completed", "protocol": "capture_camera_pair",
                                "mode": "simulation", "observations": [evidence]})
            observations.append({**observed, "focus_z_mm": z} if n < 3 else observed)
        path.write_text(json.dumps({"image_size":[1920, 1080], "camera_ids":ids, "anchors":anchors,
                                    "mark_templates":"marks.png"}))
        before = path.read_bytes()

        async def exercise():
            async with Client(mcp) as client:
                params = {"references":observations[:3], "working_distance_mm":9}
                result = (await client.call_tool("calibrate_raman_z", params)).data
                self.assertEqual(result["reference_count"], 3)
                obs = {"calibration_id":result["calibration_id"], "point":observations[3]}
                reported = (await client.call_tool("estimate_raman_z", {"observation":obs,
                                                                        "working_distance_mm":9})).data
                self.assertAlmostEqual(reported["estimated_focus_z_mm"], 10.5, places=2)
                self.assertFalse(reported["can_move"])
                target = {"name":"Object", "target_xy":[90, 92], "verified_z_mm":[9, 10.5, 12],
                          "camera":obs, "working_distance_mm":9}
                next_point = (await client.call_tool("plan_raman_focus", {"target":target})).structured_content
                self.assertEqual(next_point["next_z_mm"], 10.5)
                self.assertEqual(next_point["source"], "nearest_verified_to_stereo_estimate")
                actual = starting_point(runner, SearchTarget(**target, actual_z_mm=9))
                self.assertEqual(actual["start_z_mm"], 9)
                self.assertIn("warning", actual)
                with self.assertRaisesRegex(ValueError, "uncertainty"):
                    starting_point(runner, SearchTarget(**{**target, "verified_z_mm":[10.4, 10.5, 10.6]}))
                source = ZObservation.model_validate(obs)
                with self.assertRaisesRegex(ValueError, "lens"):
                    estimate(runner, source, 4.5)
                self.assertEqual(path.read_bytes(), before)
                path.write_bytes(before + b"\n")
                with self.assertRaisesRegex(ValueError, "map"):
                    estimate(runner, source, 9)
                (root / "raman-z" / (result["calibration_id"]+".json")).write_bytes(b"{}")
                with self.assertRaisesRegex(ValueError, "original content"):
                    estimate(runner, source, 9)
        with patch.object(runner.devices, "call", side_effect=AssertionError("device access")):
            asyncio.run(exercise())
