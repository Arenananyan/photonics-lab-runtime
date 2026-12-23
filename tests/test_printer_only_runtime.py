"""Operator review and restart handling, using a mock printer and a temporary journal."""
import asyncio
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastmcp import Client

from lab_runtime import motion_review
from lab_runtime.api import Command, Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.hardware.nano import Nano
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


class IsolatedRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, LAB_PRINTER_ONLY="1", PRINTER_ALLOW_MOTION="1",
                                     LAB_ALLOW_DISPENSE="0", LAB_ALLOW_MANUAL_PUMP="0", SSH_HOST="mock.invalid"))
        os.environ.pop("LAB_PUMP_PORT", None)
        self.enterContext(patch.object(Nano, "connect", side_effect=AssertionError("serial access")))
        self.enterContext(patch("lab_runtime.devices.SSHPrinter", side_effect=AssertionError("SSH access")))
        self.start()

    def start(self):
        dev = DeviceClient("simulation", self.root)
        dev.owner.mode = "hardware"
        dev.owner.printer_only = True
        dev.owner.printer_session = os.urandom(16).hex()
        self.printer = dev.owner.printer
        self.printer.state = _project(self.printer.state, [110, 110, 5])
        self.runner = Runner(self.root, "hardware", dev, ReplayScientist())
        self.service = Service(self.runner, mcp_only=True)

    def tearDown(self):
        self.runner.close()

    def home(self):
        preview = self.service.act(Command(action="custom_cycle", steps=[{"action": "home"}],
                                           speeds={"xy_mm_s": 30, "z_mm_s": 30}))
        self.assertIn("pump power", preview["review"])
        self.assertIn("100 / 222 / 200", preview["review"])
        self.assertEqual(preview["run"]["status"], "awaiting_approval")
        self.assertFalse(self.runner.tick())
        return preview["run"]["id"]

    def test_no_approval_or_replay_after_restart(self):
        rid = self.home()
        self.runner.close()
        self.start()
        with self.assertRaisesRegex(ValueError, "session"):
            self.runner.control("approve", rid, revision=1)
        self.runner.control("refresh_motion", rid)
        self.runner.tick()
        confirmation = motion_review.request_key(self.runner.store.get(rid), self.runner.motion_session)
        self.runner.control("approve", rid, revision=2, motion_confirmation=confirmation)
        self.runner.close()
        self.start()
        self.runner.tick()
        run = self.runner.store.get(rid)
        self.assertEqual(run["status"], "blocked")
        self.assertIsNone(run["uncertain"])
        self.assertFalse(self.printer.submitted_scripts)

    def test_refuse_pump_and_desk_reservations(self):
        for kind in ("workbench", "manual_pump", "four_pump_cycle", "footprint"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "Printer-only"):
                self.runner.create("test", protocol=kind)
        self.assertFalse(self.runner.store.runs())

    def test_preview_decline_then_accept_in_mock_lab(self):
        rid = self.home()
        questions = []

        async def review(message, *args, **kwargs):
            questions.append(message)
            return {"laser_off": len(questions) == 2, "value": True}

        async def exercise():
            async with Client(experiment_server(self.service), elicitation_handler=review) as client:
                for expected in ("awaiting_approval", "running"):
                    await client.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                    self.assertEqual(self.runner.store.get(rid)["status"], expected)
                    self.assertFalse(self.printer.submitted_scripts)
        asyncio.run(exercise())
        for question in questions:
            self.assertIn("physically disconnected", question)
            self.assertIn("110 / 110 / 200 (30 mm/s)", question)
        self.runner.tick()
        self.assertEqual(self.runner.store.get(rid)["status"], "completed")
        self.assertEqual(len(self.printer.submitted_scripts), 1)
