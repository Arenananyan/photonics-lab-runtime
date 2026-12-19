"""The native viewer is local, opt-in, ephemeral and independent from experiment evidence."""

import asyncio
import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from fastmcp import Client

from lab_runtime.api import Service, app_for, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.hardware import linux_live, windows_cameras
from lab_runtime.live_camera import MAX_FRAME, read_pair
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def framed(jpeg):
    return struct.pack("<I", len(jpeg)) + jpeg


PAIR = framed(b"\xff\xd8left\xff\xd9") + framed(b"\xff\xd8right\xff\xd9")


class PairTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LAB_CAMERA_1="assigned-a",LAB_CAMERA_2="assigned-b"))
        self.runner = Runner(self.root,"simulation",DeviceClient("simulation",self.root),ReplayScientist())
        self.addCleanup(self.runner.close)
        self.proc = MagicMock()
        self.proc.stdout = io.BytesIO(PAIR)
        self.proc.poll.return_value = None
        self.open = self.enterContext(patch("lab_runtime.live_camera.open_reader",return_value=self.proc))

    def test_only_same_origin_explicit_start_with_two_assigned_devices(self):
        live = self.runner.live
        headers = {"origin":"http://testserver","x-photonics-pair":live.token}
        with TestClient(app_for(self.runner,worker=False,mcp_only=True)) as c:
            self.assertEqual(c.post("/live/pair",headers=headers).status_code,403)
            self.assertNotIn(live.token,c.get("/live").text)
            live.mode="hardware"
            page = c.get("/live")
            self.assertIn(live.token,page.text)
            self.assertIn("connect-src 'self'",page.text)
            self.assertEqual(page.headers["x-frame-options"],"DENY")
            self.assertEqual(c.get("/live/pair").status_code,405)
            for invalid in ({},{"origin":"http://testserver"}, {"x-photonics-pair":live.token},
                            {**headers,"origin":"https://other.example"},{**headers,"x-photonics-pair":"wrong"}):
                self.assertEqual(c.post("/live/pair",headers=invalid).status_code,403)
            self.open.assert_not_called()
            pair = c.post("/live/pair",headers=headers)
            self.assertEqual(pair.content,PAIR)
            self.open.assert_called_once_with(self.root,["assigned-a","assigned-b"])
            self.proc.terminate.assert_called_once()
            self.assertFalse(live.status()["streaming"])
            self.assertEqual(live.status()["pairs_sent"],1)
            self.assertFalse(self.runner.store.runs())
            self.assertFalse((self.root/"runs").exists())

    def test_busy_stream_does_not_steal_an_experiment_camera(self):
        self.runner.live.mode="hardware"
        headers = {"origin":"http://testserver","x-photonics-pair":self.runner.live.token}
        with TestClient(app_for(self.runner,worker=False,mcp_only=True)) as c:
            ticket = self.runner.live.reserve()
            self.assertEqual(c.post("/live/pair",headers=headers).status_code,409)
            with self.assertRaisesRegex(ValueError,"stop_live_cameras"):
                self.runner.create("Photos",protocol="capture_camera_pair")
            self.runner.live.stop(ticket)
            self.runner.create("Photos",protocol="capture_camera_pair")
            self.assertEqual(c.post("/live/pair",headers=headers).status_code,409)
            self.open.assert_not_called()

    def test_cleanup_cannot_stop_a_new_viewer(self):
        live = self.runner.live
        live.mode="hardware"
        old = live.reserve()
        live.stop(old)
        new = live.reserve()
        self.assertFalse(live.stop(old))
        self.assertTrue(live.status()["streaming"])
        self.assertTrue(live.stop(new))
        with patch.dict(os.environ,LAB_CAMERA_2="assigned-a"):
            self.assertFalse(live.available)
            with self.assertRaises(ValueError):
                live.reserve()

    def test_command_stops_only_the_lab_pair(self):
        self.runner.live.mode="hardware"
        async def run():
            session = self.runner.live.reserve()
            stream = self.runner.live.frames(session)
            self.assertEqual(await anext(stream),PAIR)
            async with Client(experiment_server(Service(self.runner,mcp_only=True))) as c:
                self.assertTrue((await c.call_tool("live_camera_status",{})).data["streaming"])
                self.assertTrue((await c.call_tool("stop_live_cameras",{})).data["stopped"])
                self.assertFalse((await c.call_tool("stop_live_cameras",{})).data["stopped"])
            await stream.aclose()
            self.proc.terminate.assert_called_once()
        asyncio.run(run())

    def test_bad_or_partial_pairs_are_never_forwarded(self):
        for data in [b"",b"\x01",framed(b"garbage"),struct.pack("<I",MAX_FRAME+1),PAIR[:-1]]:
            with self.assertRaises((ValueError,EOFError)):
                read_pair(io.BytesIO(data))


class CameraDriverTests(unittest.TestCase):
    def test_linux_frames_keep_aspect_without_upscaling(self):
        cameras = [MagicMock(), MagicMock()]
        for cam, shape in zip(cameras, [(1080, 1920, 3), (480, 640, 3)]):
            cam.grab.side_effect = [True, False]
            cam.retrieve.return_value = (True, np.zeros(shape, dtype=np.uint8))
        wire = io.BytesIO()
        with patch.object(linux_live, "devices", return_value=["/dev/video0", "/dev/video2"]), \
             patch.object(linux_live.cv2, "VideoCapture", side_effect=cameras), \
             patch.object(linux_live.sys, "stdout") as output:
            output.buffer = wire
            linux_live.main(["a", "b"])
        wire.seek(0)
        for expected in [(720, 1280), (480, 640)]:
            size, = struct.unpack("<I", wire.read(4))
            data = np.frombuffer(wire.read(size), dtype=np.uint8)
            self.assertEqual(cv2.imdecode(data, cv2.IMREAD_COLOR).shape[:2], expected)
        self.assertFalse(wire.read())
        for cam in cameras:
            cam.release.assert_called_once()

    def test_windows_live_only_selects_the_assigned_pair(self):
        ids = ["USB\\VID_09DA&PID_2695&MI_00\\" + x for x in ("Left", "Right")]
        devices = [{"id": x, "name": "A4tech FHD 1080P PC Camera", "kind": "external"} for x in ids]
        with patch.dict(os.environ, {"SystemRoot": "Windows"}), \
             patch.object(windows_cameras, "list_cameras", return_value=devices), \
             patch.object(windows_cameras.subprocess, "Popen") as start:
            for invalid in ([ids[0], ids[0]], [ids[1], "integrated"]):
                with self.assertRaises(ValueError):
                    windows_cameras.open_live_pair(invalid)
            start.assert_not_called()
            windows_cameras.open_live_pair(ids[::-1])
            args = start.call_args.args[0]
            self.assertEqual(args[-6:], ["-FirstId", ids[1], "-SecondId", ids[0], "-Operation", "Live"])
            self.assertNotIn("-Directory", args)
