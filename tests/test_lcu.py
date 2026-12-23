"""The vendor application, interlock and COM hardware are never operated by these tests."""

import asyncio
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastmcp import Client

from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.hardware import lcu
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


class LcuInventory(unittest.TestCase):
    def test_reference_sources_are_distinct_from_installed_firmware(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sources = {k: hashlib.sha256(k.encode()).hexdigest() for k in lcu._SOURCES}
        with (patch.dict(os.environ, {"LAB_LCU_MEDIA": str(folder)}),
              patch.object(lcu, "_SOURCES", sources), patch.object(lcu, "_install_directory", return_value=None),
              patch("subprocess.Popen", side_effect=AssertionError("launch"))):
            for name in sources:
                self.assertEqual(lcu.inventory()["reference_sources"], "incomplete")
                path = folder / name
                path.parent.mkdir()
                path.write_bytes(name.encode())
            status = lcu.inventory()
            self.assertEqual(status["media"], "incomplete")
            self.assertEqual(status["reference_sources"], "matched")
            self.assertEqual(status["usb_loss_behavior"], "last_setting_may_persist")
            for key in ("hardware_control_available", "firmware_verified", "command_acknowledgement_available",
                        "power_readback", "emission_readback", "interlock_readback", "beam_off_verified"):
                self.assertFalse(status[key])
            path.write_bytes(b"changed")
            self.assertEqual(lcu.inventory()["reference_sources"], "different")

    def test_media_and_program_are_distinct_and_tamper_is_visible(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        files = {"probe.txt": hashlib.sha256(b'test').hexdigest()}
        with (patch.dict(os.environ, {"LAB_LCU_MEDIA": str(folder), "LAB_LCU_ALLOW_GUI": "1"}),
              patch.object(lcu, "_MEDIA", files), patch.object(lcu, "_install_directory", return_value=None),
              patch("subprocess.Popen", side_effect=AssertionError("launch"))):
            self.assertEqual(lcu.inventory()["media"], "incomplete")
            (folder / "probe.txt").write_bytes(b"test")
            report = lcu.inventory()
            self.assertEqual(report["media"], "matched")
            self.assertFalse(report["launch_configured"])
            self.assertFalse(report["hardware_control_available"])
            (folder / "probe.txt").write_bytes(b"changed")
            self.assertEqual(lcu.inventory()["media"], "different")
            with self.assertRaises(ValueError):
                lcu.open_gui("simulation")
            with self.assertRaises(ValueError):
                lcu.open_gui("hardware")

    def test_gui_requires_local_opt_in_and_matching_companions(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / "LaserControllerMarkIV"
        folder.mkdir()
        for name in lcu._APP:
            (folder / name).write_bytes(b"test")
        hashes = {k: hashlib.sha256(b"test").hexdigest() for k in lcu._APP}
        with (patch.object(lcu.sys, "platform", "win32"), patch.object(lcu, "_APP", hashes),
              patch.dict(os.environ, {"ProgramFiles(x86)": str(root), "SystemRoot": str(root),
                                      "LAB_LCU_ALLOW_GUI": "0"}),
              patch.object(lcu, "_process", None), patch.object(lcu.subprocess, "CREATE_NO_WINDOW", 0, create=True),
              patch.object(lcu.subprocess, "run", return_value=SimpleNamespace(stdout=b"")) as running,
              patch.object(lcu.subprocess, "Popen") as launch):
            with self.assertRaises(ValueError):
                lcu.open_gui("hardware")
            os.environ["LAB_LCU_ALLOW_GUI"] = "1"
            (folder / "Application.ini").write_bytes(b"other")
            with self.assertRaises(ValueError):
                lcu.open_gui("hardware")
            launch.assert_not_called()
            (folder / "Application.ini").write_bytes(b"test")
            running.return_value.stdout = b'"Application.exe","12345"'
            with self.assertRaises(ValueError):
                lcu.open_gui("hardware")
            running.return_value.stdout = b""
            launch.return_value.poll.return_value = None
            self.assertEqual(lcu.open_gui("hardware")["status"], "launch_requested")
            self.assertEqual(lcu.open_gui("hardware")["status"], "already_opened")
            self.assertEqual(launch.call_count, 1)
            self.assertEqual(launch.call_args.args, ([str(folder / "Application.exe")],))

    def test_usb_lookup_only_and_no_inferred_identity(self):
        runner = SimpleNamespace(mode="hardware", devices=Mock())
        runner.devices.call.return_value = {"status": "label_matched", "usb_adapter": {"port": "COM12"}}
        with patch.object(lcu, "inventory", return_value={"installed_application": "matched",
                                                        "launch_configured": False}):
            status = lcu.report(runner)
        runner.devices.call.assert_called_once_with("read_laser_controller_id", {"port": None})
        self.assertEqual(status["port"], "COM12")
        self.assertFalse(status["controller_verified"])
        self.assertFalse(status["serial_port_opened"])
        self.assertEqual(status["emission"], "unknown")
        self.assertEqual(status["interlock"], "unknown")

    def test_tools_and_declined_gui(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        devices = DeviceClient("simulation", root)
        runner = Runner(root, "simulation", devices, ReplayScientist())
        self.addCleanup(runner.close)
        mcp = experiment_server(Service(runner, mcp_only=True))
        prompts = []

        async def answer(message, *args, **kwargs):
            prompts.append(message)
            return {"value": len(prompts) > 1}

        async def check():
            async with Client(mcp, elicitation_handler=answer) as client:
                menu = (await client.call_tool("lab_commands", {"category": "raman"})).data["commands"]["raman"]
                self.assertTrue({"lcu_status", "open_lcu", "plan_raman_focus", "calibrate_raman_z",
                                 "estimate_raman_z", "rehearse_raman_autofocus"} <= set(menu))
                status = (await client.call_tool("lcu_status", {})).data
                self.assertEqual(status["usb_status"], "not_checked")
                self.assertFalse(status["can_launch"])
                self.assertEqual((await client.call_tool("open_lcu", {})).data["status"], "blocked")
                self.assertEqual(prompts, [])
                with (patch.object(runner, "mode", "hardware"),
                      patch.object(lcu, "inventory", return_value={"launch_configured": True}),
                      patch.object(lcu, "open_gui", return_value={"status": "launch_requested"}) as gui):
                    self.assertEqual((await client.call_tool("open_lcu", {})).data["status"], "cancelled")
                    gui.assert_not_called()
                    self.assertEqual((await client.call_tool("open_lcu", {})).data["status"], "launch_requested")
                    gui.assert_called_once_with("hardware")
                self.assertEqual(runner.store.runs(), [])

        with patch.object(devices, "call", side_effect=AssertionError("device call")):
            asyncio.run(check())
