import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
from fastmcp import Client
import numpy as np

from lab_runtime.api import Service, experiment_server


class ArchivedCameraTargetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.rid, self.cid = "a" * 32, "b" * 32
        relative = Path("runs", self.rid, "captures", self.cid)
        self.directory = self.root / relative
        self.directory.mkdir(parents=True)
        self.glass, self.rims = [], []
        profile_dir = self.root / "target-calibration"
        profile_dir.mkdir()
        world = np.float64([[0, 0], [200, 0], [200, 200], [0, 200]])
        corners = np.float64([[60, 80], [135, 80], [135, 105], [60, 105]])
        angle = np.arange(24) * (2 * np.pi / 24)
        rim = np.array([90., 92.]) + 3.5 * np.column_stack((np.cos(angle), np.sin(angle)))
        ids = ["camera-one", "camera-two"]
        anchors = [{"mark": name, "xy_mm": p.tolist()} for name, p in zip("ABCD", world)]
        tiles = np.random.default_rng(34).integers(25, 180, (38, 76), np.uint8)
        for i, key in enumerate(("first_px", "second_px")):
            origin = [320+15*i, 180+10*i]
            points = world * 3 + origin
            image = np.full((1080, 1920, 3), 110, np.uint8)
            for j, (x, y) in enumerate(points.astype(int)):
                tile = tiles[19*i:19*i+19, 19*j:19*j+19]
                image[y-9:y+10, x-9:x+10] = tile[:, :, None]
                anchors[j][key] = [int(x), int(y)]
            boundary = np.int32(corners * 3 + origin)
            cv2.polylines(image, [boundary], True, (25, 25, 25), 2)
            center = tuple((np.array([90, 92])*3 + origin).astype(int))
            cv2.circle(image, center, 10, (65, 65, 65), 2)
            cv2.circle(image, center, 6, (135, 135, 135), -1)
            cv2.imwrite(str(self.directory / f"camera-{i+1}.png"), image)
            self.glass.append(boundary.tolist())
            self.rims.append((rim * 3 + origin).tolist())
        cv2.imwrite(str(profile_dir / "marks.png"), tiles)
        (profile_dir / "bed-plane.json").write_text(json.dumps({"image_size": [1920, 1080], "camera_ids": ids,
            "anchors": anchors, "mark_templates": "marks.png"}))
        self.evidence = {"kind": "raw_pair", "mode": "simulation", "registered": False, "camera_ids": ids,
                         "images": [(relative / f"camera-{i}.png").as_posix() for i in (1, 2)],
                         "capture_id": self.cid, "frame_times": [10.01, 10.02]}
        (self.directory / "evidence.json").write_text(json.dumps(self.evidence))
        self.store = Mock()
        self.store.get.return_value = {"status": "completed", "protocol": "capture_camera_pair", "mode": "simulation",
                                       "observations": [{**self.evidence, "kind": "observation"}]}
        self.server = experiment_server(Service(SimpleNamespace(root=self.root, store=self.store)))

    def measure(self, **kwargs):
        async def call():
            async with Client(self.server) as client:
                return await client.call_tool("measure_camera_targets", {"run_id": self.rid, "capture_id": self.cid,
                                              "glass_corners_px": self.glass, **kwargs}, raise_on_error=False)
        return asyncio.run(call())

    def test_reviewed_rims_and_source_images_survive_the_mcp_round_trip(self):
        def hashes():
            return [hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(self.directory.iterdir())]
        before = hashes()
        result = self.measure(droplet_rims_px=[dict(first_px=self.rims[0], second_px=self.rims[1])])
        self.assertFalse(result.is_error, result.content[0])
        self.assertEqual(result.structured_content["targets_xy_mm"], [[90, 92]])
        self.assertEqual(result.structured_content["rim_source"], "supplied_pixel_traces")
        self.assertEqual([part.type for part in result.content], ["text", "image", "image"])
        self.assertEqual(hashes(), before)
        self.store.write.assert_not_called()

    def test_one_view_is_review_only_and_unrelated_or_mismatched_archives_fail(self):
        one = self.measure(droplet_rims_px=[dict(first_px=self.rims[0], second_px=[])])
        self.assertFalse(one.is_error, one.content[0])
        self.assertEqual(one.structured_content["targets_xy_mm"], [])
        self.assertEqual(one.structured_content["drops"][0]["review_reason"], "one_view")
        self.assertTrue(self.measure(capture_id="c"*32).is_error)
        self.assertTrue(self.measure(run_id="../other").is_error)
        self.evidence["images"][0] = "../other.png"
        (self.directory / "evidence.json").write_text(json.dumps(self.evidence))
        self.assertTrue(self.measure(droplet_rims_px=[]).is_error)
