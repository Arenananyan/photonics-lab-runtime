import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError

from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


class CameraExposureMCPTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.open_runner()

    def open_runner(self):
        self.devices = DeviceClient("simulation", self.root)
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())

    def tearDown(self):
        self.runner.close()

    def test_relative_change_returns_images_and_readback_from_the_same_capture(self):
        original_call = self.devices.owner.call
        operations = []
        readback = {"cameras": [{"value": -7}, {"value": -6}]}

        def record(name, args):
            operations.append((name, args.copy()))
            if name == "camera_exposure_status":
                return readback
            if name == "capture_raw_pair" and "exposure_stops" in args:
                return {**original_call(name, {"run_id": args["run_id"]}), "exposure": readback}
            return original_call(name, args)

        async def check():
            async with Client(experiment_server(Service(self.runner))) as client:
                self.assertEqual((await client.call_tool("camera_exposure_status", {})).data, readback)
                result = await client.call_tool("set_camera_exposure", {"stops": 2})
                run = result.structured_content["run"]
                self.assertEqual(run["status"], "completed", run["question"])
                self.assertEqual(run["observations"][0]["exposure"], readback)
                self.assertEqual(json.loads(result.content[0].text)["exposure"], readback)
                self.assertEqual([b.type for b in result.content], ["text", "image", "image"])
                ordinary = await client.call_tool("capture_camera_pair", {})
                second_id = ordinary.structured_content["run"]["id"]
                self.assertEqual(operations, [
                    ("camera_exposure_status", {}),
                    ("capture_raw_pair", {"run_id": run["id"], "exposure_stops": 2}),
                    ("capture_raw_pair", {"run_id": second_id}),
                ])
                for invalid in (0, 5, 1.5, True):
                    with self.subTest(invalid=invalid), self.assertRaises(ToolError):
                        await client.call_tool("set_camera_exposure", {"stops": invalid})
                self.assertEqual(len(self.runner.store.runs()), 2)

        with self.assertLogs("fastmcp.server.server", level="WARNING"), patch.object(self.devices.owner, "call", side_effect=record):
            asyncio.run(check())

    def test_active_run_or_desk_blocks_camera_access(self):
        async def check():
            async with Client(experiment_server(Service(self.runner))) as client:
                for protocol in ("footprint", "workbench"):
                    rid = self.runner.create("Reserved", protocol=protocol)["id"]
                    with patch.object(self.devices.owner, "call") as device:
                        for name in ("set_camera_exposure", "camera_exposure_status"):
                            with self.subTest(protocol=protocol, name=name), self.assertRaises(ToolError):
                                await client.call_tool(name, {})
                        device.assert_not_called()
                    with self.runner.store.tx():
                        run = self.runner.store.get(rid)
                        run["status"] = "stopped"
                        self.runner.store.write(run)
        with self.assertLogs("fastmcp.server.server", level="ERROR"):
            asyncio.run(check())

    def test_camera_status_holds_reservation_lock_while_reading(self):
        reading, finish = Event(), Event()

        def wait_for_read(name, args):
            self.assertEqual(name, "camera_exposure_status")
            reading.set()
            self.assertTrue(finish.wait(5))
            return {"cameras": []}

        async def check():
            async with Client(experiment_server(Service(self.runner))) as client:
                task = asyncio.create_task(client.call_tool("camera_exposure_status", {}))
                try:
                    self.assertTrue(await asyncio.to_thread(reading.wait, 5))
                    acquired = self.runner.store.lock.acquire(blocking=False)
                    if acquired:
                        self.runner.store.lock.release()
                    self.assertFalse(acquired)
                finally:
                    finish.set()
                    await task
        with patch.object(self.devices.owner, "call", side_effect=wait_for_read):
            asyncio.run(check())

    def test_failed_and_interrupted_relative_changes_cannot_be_replayed(self):
        async def fail_capture():
            async with Client(experiment_server(Service(self.runner))) as client:
                result = await client.call_tool("set_camera_exposure", {}, raise_on_error=False)
                self.assertTrue(result.is_error)
                return result.structured_content["run"]
        with self.assertLogs("fastmcp.server.server", level="ERROR"), patch.object(
                self.devices.owner, "call", side_effect=ValueError("Driver readback failed")):
            stopped = asyncio.run(fail_capture())
        self.assertEqual(stopped["status"], "stopped")
        self.assertIn("Driver readback failed", stopped["question"])
        self.assertFalse(self.runner.tick())
        with self.assertRaisesRegex(ValueError, "Cannot resume"):
            self.runner.control("resume", stopped["id"])

        rid = self.runner.create("Adjust camera exposure", protocol="capture_camera_pair", exposure_stops=1)["id"]
        with self.runner.store.tx():
            run = self.runner.store.get(rid)
            run["ticket"] = {"stage": "plan", "id": "interrupted-adjustment"}
            self.runner.store.write(run)
        self.runner.close()
        self.open_runner()
        run = self.runner.store.get(rid)
        self.assertEqual(run["status"], "stopped")
        self.assertIn("interrupted", run["question"])
        self.assertFalse(self.runner.tick())
