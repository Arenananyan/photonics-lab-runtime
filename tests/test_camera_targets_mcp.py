import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
from fastmcp import Client
import numpy as np

from lab_runtime.api import Service, experiment_server
from lab_runtime.camera_recalibration import recalibrate
from lab_runtime.vision_vendor.target_registration import load_target_profile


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

    def test_bed_mapping_and_explicit_droplet_previews(self):
        from lab_runtime.device_mcp import DeviceClient
        from lab_runtime.runner import Runner
        from lab_runtime.science import ReplayScientist
        runner = Runner(self.root, "simulation", DeviceClient("simulation",self.root), ReplayScientist())
        self.addCleanup(runner.close)
        runner.store.write({**self.store.get.return_value, "id": self.rid, "ticket": None, "uncertain": None})
        pair = {"run_id": self.rid, "capture_id": self.cid}
        evidence = {**pair, "glass_corners_px": self.glass,
                    "droplet_rims_px": [{"first_px": self.rims[0], "second_px": self.rims[1]}],
                    "speeds": {"xy_mm_s": 20, "z_mm_s": 5}}

        async def check():
            async with Client(experiment_server(Service(runner, mcp_only=True))) as c:
                calibration = (await c.call_tool("camera_calibration", {})).data
                self.assertEqual(calibration["anchors"][2]["xy_mm"], [200,200])
                pixels = (await c.call_tool("bed_to_pixels", {**pair,"camera":1,"targets_xy":[[90,92]]})).data
                np.testing.assert_allclose(pixels["pixels"], [[590,456]], atol=.5)
                result = (await c.call_tool("pixels_to_bed", {**pair,"camera":1,"pixels":pixels["pixels"]})).data
                np.testing.assert_allclose(result["bed_xy_mm"],[[90,92]])
                with self.assertLogs("fastmcp.server.server",level="ERROR"):
                    self.assertTrue((await c.call_tool("pixels_to_bed", {**pair,"camera":1,"pixels":[[0,0]]},
                                                      raise_on_error=False)).is_error)
                recipe = {"material":"water","power_pct":50,"seconds":1}
                for ids in ([1,1],[2]):
                    with self.assertLogs("fastmcp.server.server",level="ERROR"):
                        reply = await c.call_tool("preview_dispense_on_droplets",
                            {**evidence,"drop_ids":ids,"channel":1,"recipe":recipe},raise_on_error=False)
                        self.assertTrue(reply.is_error)
                    self.assertEqual(len(runner.store.runs()),1)
                for name,params in [("preview_target_move",{"drop_id":1, "tool":"nozzle", "z":5}),
                                    ("preview_dispense_on_droplets",{"drop_ids":[1],"channel":1,"recipe":recipe}),
                                    ("preview_raman_on_droplets",{"drop_ids":[1],"z":5,"settings":{"integration_ms":10}})]:
                    result = (await c.call_tool(name,{**evidence,**params})).structured_content
                    self.assertEqual(result["source_pair"]["drops"][0]["bed_xy_mm"],[90,92])
                    self.assertEqual(result["status"],"awaiting_approval")
                    self.assertTrue(result["can_request_approval"])
                    await c.call_tool("cancel_preview", {"run_id":result["run_id"],"revision":1})
        asyncio.run(check())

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

    def calibration_fixture(self, *, drift=0, duplicate=False, swapped=False):
        from lab_runtime.device_mcp import DeviceClient
        from lab_runtime.runner import Runner
        from lab_runtime.science import ReplayScientist
        self.enterContext(patch.dict(os.environ, LAB_TARGET_BED_PROFILE=""))
        runner = Runner(self.root, "simulation", DeviceClient("simulation", self.root), ReplayScientist())
        self.addCleanup(runner.close)
        runner.store.write({**self.store.get.return_value, "id": self.rid, "ticket": None, "uncertain": None})
        relative = Path("runs", "c"*32, "captures", "d"*32)
        check = self.root / relative
        check.mkdir(parents=True)
        evidence = dict(self.evidence, capture_id="d"*32, frame_times=[12.01,12.02], images=[])
        if swapped:
            evidence["camera_ids"] = list(reversed(evidence["camera_ids"]))
        for i in (1,2):
            name = f"camera-{i}.png"
            frame = cv2.imread(str(self.directory / name))
            if not duplicate:
                frame[0,0] = 255
            cv2.imwrite(str(check / name), np.roll(frame, drift, axis=1))
            evidence["images"].append((relative / name).as_posix())
        (check / "evidence.json").write_text(json.dumps(evidence))
        runner.store.write({**self.store.get.return_value, "id":"c"*32, "observations":[evidence],
                            "ticket":None, "uncertain":None})
        path = self.root / "target-calibration" / "bed-plane.json"
        profile = json.loads(path.read_bytes())
        for anchor in profile["anchors"]:
            anchor["first_px"][0] += 125
            anchor["second_px"][1] -= 80
        path.write_text(json.dumps(profile))
        return runner, path

    def test_recalibrate_via_mcp_preserves_world_and_keeps_backup(self):
        runner, path = self.calibration_fixture()
        old = path.read_bytes()
        old_revision = load_target_profile(path)[-1]
        async def check():
            async with Client(experiment_server(Service(runner, mcp_only=True))) as client:
                preview = (await client.call_tool("calibrate_cameras", {})).data
                self.assertFalse(preview["saved"])
                self.assertEqual(preview["previous_revision"], old_revision)
                self.assertEqual(preview["validation"]["max_shift_px"], [0,0])
                self.assertEqual(preview["anchors"][0]["pixels"], [[320,180],[335,190]])
                self.assertEqual(path.read_bytes(), old)
                args = {"confirm_revision": preview["proposed_revision"]}
                saved = (await client.call_tool("calibrate_cameras", args)).data
                self.assertTrue(saved["saved"])
                self.assertEqual(path.with_name(saved["backup"]).read_bytes(), old)
                result = (await client.call_tool("camera_calibration", {})).data
                self.assertEqual(result["calibration_revision"], preview["proposed_revision"])
                self.assertEqual([a["xy_mm"] for a in result["anchors"]], [[0,0],[200,0],[200,200],[0,200]])
                for i in (0,1):
                    mapping = (await client.call_tool("pixels_to_bed", {"run_id":"c"*32, "capture_id":"d"*32,
                        "camera":i+1, "pixels":[[590+15*i,456+10*i]]})).data
                    np.testing.assert_allclose(mapping["bed_xy_mm"], [[90,92]])
                with self.assertLogs("fastmcp.server.server", level="ERROR"):
                    retry = await client.call_tool("calibrate_cameras", args, raise_on_error=False)
                    self.assertTrue(retry.is_error)
                self.assertEqual(load_target_profile(path)[-1], preview["proposed_revision"])
        with patch.object(runner.devices, "call", side_effect=AssertionError("device access")):
            asyncio.run(check())
        self.assertEqual(len(runner.store.runs()), 2)

    def test_recalibration_rejects_stale_or_changed_evidence_and_busy_lab(self):
        runner, path = self.calibration_fixture()
        old = path.read_bytes()
        with runner.store.lock:
            proposed = recalibrate(runner)["proposed_revision"]
            source_image = self.directory / "camera-2.png"
            changed = cv2.imread(str(source_image))
            changed[0,1] = 255
            cv2.imwrite(str(source_image), changed)
            with self.assertRaisesRegex(ValueError, "changed"):
                recalibrate(runner, proposed)
            with patch.object(runner.live, "status", return_value={"streaming":True}):
                with self.assertRaisesRegex(ValueError, "live camera"):
                    recalibrate(runner)
            runner.store.write({"id":"e"*32, "status":"awaiting_approval"})
            with self.assertRaisesRegex(ValueError, "reserved"):
                recalibrate(runner)
        self.assertEqual(path.read_bytes(), old)

    def test_recalibration_rejects_motion_between_photos(self):
        runner, path = self.calibration_fixture(drift=5)
        old = path.read_bytes()
        with runner.store.lock, self.assertRaisesRegex(ValueError, "independent A.D check"):
            recalibrate(runner)
        self.assertEqual(path.read_bytes(), old)

    def test_recalibration_rejects_swapped_views(self):
        runner, _ = self.calibration_fixture(swapped=True)
        with runner.store.lock, self.assertRaisesRegex(ValueError, "camera identities"):
            recalibrate(runner)

    def test_recalibration_rejects_repeated_frames(self):
        runner, _ = self.calibration_fixture(duplicate=True)
        with runner.store.lock, self.assertRaisesRegex(ValueError, "independent"):
            recalibrate(runner)

    def test_recalibration_cannot_replace_profile_on_install_failure(self):
        runner, path = self.calibration_fixture()
        old = path.read_bytes()
        with runner.store.lock:
            revision = recalibrate(runner)["proposed_revision"]
            with patch("lab_runtime.camera_recalibration.os.replace", side_effect=OSError("write failure")):
                with self.assertRaisesRegex(OSError, "write failure"):
                    recalibrate(runner, revision)
            self.assertEqual(path.read_bytes(), old)
            self.assertTrue(recalibrate(runner, revision)["saved"])
