import unittest
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from lab_runtime.hardware.windows_cameras import (
    adjust_external_exposure, assigned_pair_present, capture_external_pair, external_exposure_status, list_cameras,
)
from lab_runtime.optics import Camera


class WindowsCameraInventory(unittest.TestCase):
    @patch("lab_runtime.hardware.windows_cameras._camera_command")
    def test_exposure_replay_and_repeated_lowering_address_physical_camera_ids(self, command):
        ids = ["camera-B", "camera-A"]
        targets = {"camera-A": -9, "camera-B": -7}
        path = Path("pair")
        adjust_external_exposure(ids, 2, path, baseline_targets=targets)
        command.assert_called_once_with(ids, ["-Operation", "Lower", "-Stops", "2",
            "-Directory", str(path.resolve()), "-UseBaseline", "-FirstExposure", "-7", "-SecondExposure", "-9"])
        capture_external_pair(ids, path, targets)
        command.assert_called_with(ids, ["-Directory", str(path.resolve()), "-Operation", "Replay",
                                        "-FirstExposure", "-7", "-SecondExposure", "-9"])
        external_exposure_status(ids)
        command.assert_called_with(ids, ["-Operation", "Status"])
        capture_external_pair(ids, path)
        command.assert_called_with(ids, ["-Directory", str(path.resolve())])
        command.reset_mock()
        for stops in (True, -1, 0, 5, 1.5):
            with self.assertRaises(ValueError):
                adjust_external_exposure(ids, stops)
        for saved in ({"camera-A": -4}, {"camera-A": -4, "bad": -3},
                      {"camera-A": True, "camera-B": -3}, {"camera-A": -4, "camera-B": float("nan")}):
            with self.assertRaises(ValueError):
                adjust_external_exposure(ids, baseline_targets=saved)
            with self.assertRaises(ValueError):
                capture_external_pair(ids, path, saved)
        command.assert_not_called()

    def test_only_distinct_assigned_external_a4tech_ids_are_eligible(self):
        prefix = "USB\\VID_09DA&PID_2695&MI_00\\"
        ids = [prefix + "a", prefix + "b"]
        cams = [{"name": "A4tech FHD 1080P PC Camera", "kind": "external", "id": ident} for ident in ids]
        self.assertTrue(assigned_pair_present(cams, [ids[1].lower(), ids[0]]))
        self.assertFalse(assigned_pair_present(cams, [ids[0], ids[0].lower()]))
        self.assertFalse(assigned_pair_present(cams[:1], ids))
        self.assertFalse(assigned_pair_present([cams[0], dict(cams[1], kind="integrated")], ids))

    def test_raw_pair_is_fresh_and_never_uses_printer_or_exposes_partial_captures(self):
        now = time.time()
        def write_frames(ids, directory):
            for i in (1, 2):
                cv2.imwrite(str(directory / f"camera-{i}.jpg"), np.zeros((1080, 1920, 3), np.uint8))
            return {"frame_times": [now, now + .012], "system_relative_ticks_100ns": [1000000, 1120000]}

        run_id = "a" * 32
        with (tempfile.TemporaryDirectory() as directory, patch("platform.system", return_value="Windows"),
              patch("lab_runtime.optics.time.time", return_value=now),
              patch("lab_runtime.optics.capture_external_pair", side_effect=write_frames) as driver):
            camera = Camera("hardware", directory, lambda: self.fail("Raw images need no printer connection."))
            result = camera.capture_raw_pair({"run_id": run_id})
            self.assertFalse(result["registered"])
            self.assertAlmostEqual(result["stereo_skew_s"], .012, places=5)
            paths = [Path(directory, name) for name in result["images"]]
            self.assertTrue(all(p.exists() for p in paths))
            self.assertEqual(json.loads(paths[0].with_name("evidence.json").read_text()), result)
            with self.assertRaisesRegex(ValueError, "requires a registered capture"):
                camera.capture({"run_id": run_id, "source_pair": [run_id, result["capture_id"]]})
            driver.side_effect = lambda *args: {"frame_times": [now - 5, now - 5]}
            with self.assertRaisesRegex(ValueError, "Fresh stereo timing"):
                camera.capture_raw_pair({"run_id": run_id})
            self.assertEqual(list((paths[0].parent.parent).iterdir()), [paths[0].parent])
            with self.assertRaisesRegex(ValueError, "Invalid run ID"):
                camera.capture_raw_pair({"run_id": "../escape"})

    def test_distinguishes_identically_named_external_cameras_and_skips_scanners(self):
        def webcam(identity, name, policy):
            return f"""
                <Device InstanceId="{identity}"><DeviceDescription>{name}</DeviceDescription>
                <Properties><Property Key="DEVPKEY_Device_RemovalPolicy"><Value>{policy}</Value>
                </Property></Properties></Device>"""

        pnp_cameras = "<PnpUtil>" + "".join([
            webcam(r"USB\built-in", "Integrated Webcam", "1"),
            webcam(r"USB\a", "A4tech FHD Camera", "3"),
            webcam(r"USB\b", "A4tech FHD Camera", "3"),
        ]) + "</PnpUtil>"
        image_class = b'<PnpUtil><Device InstanceId="SCANNER"><DeviceDescription>Scanner</DeviceDescription></Device></PnpUtil>'
        with patch("lab_runtime.hardware.windows_cameras.subprocess.run", side_effect=[
            SimpleNamespace(stdout=pnp_cameras.encode()), SimpleNamespace(stdout=image_class),
        ]):
            cameras = list_cameras()
        self.assertEqual([(camera["id"], camera["kind"]) for camera in cameras], [
            (r"USB\built-in", "integrated"), (r"USB\a", "external"), (r"USB\b", "external"),
        ])
