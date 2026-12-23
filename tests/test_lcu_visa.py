"""Test the real NI binding against an in-memory VISA library, never a COM port."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_types import ElicitResult, InputRequiredResult

from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.hardware import lcu, ni_visa as ni
from lab_runtime.hardware.laser import Laser
from lab_runtime.hardware.lcu_visa import LcuVisa
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def adapter(port="COM10", serial="EXAMPLE"):
    return SimpleNamespace(device=port, vid=0x0403, pid=0x6001, serial_number=serial, description="USB serial")


class FakeVisa:
    """Deliberately map ASRL10 to LPT1. No write, control line or reset functions exist."""

    def __init__(self):
        self.mapping = {b"ASRL10::INSTR": b"LPT1", b"ASRL11::INSTR": b"COM10"}
        self.interface = b"ASRL11 (COM10 - USB Serial Port)"
        self.data = b"\x00\xfeHello!"
        self.baud = 19200
        self.opens, self.closed, self.reads, self.settings = [], [], [], []
        self.open_error = self.read_error = self.close_error = self.flow = 0

    def viOpenDefaultRM(self, out):
        out._obj.value = 1
        return 0

    def viFindRsrc(self, rm, expression, found, count, name):
        assert rm.value == 1 and expression == b"/ASRL?*::INSTR"
        if not self.mapping:
            return ni.VI_ERROR_RSRC_NFOUND
        self.names = iter(self.mapping)
        name.value = next(self.names)
        found._obj.value, count._obj.value = 2, len(self.mapping)
        return 0

    def viFindNext(self, found, name):
        assert found.value == 2
        name.value = next(self.names)
        return 0

    def viParseRsrcEx(self, rm, name, kind, number, group, resource, alias):
        for canonical, port in self.mapping.items():
            if name in (canonical, port):
                kind._obj.value = ni.VI_INTF_ASRL
                number._obj.value = int(canonical.split(b":")[0][4:])
                group.value, resource.value, alias.value = b"INSTR", canonical, port
                return 0
        return ni.VI_ERROR_RSRC_NFOUND

    def viOpen(self, rm, resource, access, timeout, session):
        assert rm.value == 1 and access == ni.VI_EXCLUSIVE_LOCK and 0 < timeout <= 500
        self.opens.append(resource)
        session._obj.value = 3
        return self.open_error

    def viGetAttribute(self, session, key, value):
        if key == ni.VI_ATTR_RSRC_IMPL_VERSION:
            assert session.value == 1
            value._obj.value = 0x01A00800
        elif key == ni.VI_ATTR_INTF_INST_NAME:
            value.value = self.interface
        else:
            assert session.value == 3
            value._obj.value = {ni.VI_ATTR_ASRL_AVAIL_NUM: len(self.data), ni.VI_ATTR_ASRL_BAUD: self.baud,
                                ni.VI_ATTR_ASRL_FLOW_CNTRL: self.flow}[key]
        return 0

    def viSetAttribute(self, session, key, value):
        assert session.value == 3 and key == ni.VI_ATTR_TMO_VALUE and value == 150
        self.settings.append(key)
        return 0

    def viRead(self, session, data, length, count):
        assert session.value == 3 and 0 < length <= 64
        self.reads.append(length)
        data.raw, count._obj.value = self.data[:length], length
        return self.read_error

    def viClose(self, handle):
        self.closed.append(handle.value)
        return self.close_error if handle.value == 3 else 0


class VisaTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.record = self.root / "laser-label.json"
        self.label = {"adapter_id": "0403:6001:EXAMPLE", "manufacturer": "IPS",
                      "model": "1406A100", "product": "A0785MP-350-125-T-09-A", "serial": "TEST"}
        self.record.write_text(json.dumps(self.label))
        self.enterContext(patch.dict(os.environ, {"LAB_PUMP_PORT": "COM8"}))
        self.enterContext(patch("serial.Serial", side_effect=AssertionError("pyserial open")))
        self.enterContext(patch.object(lcu, "open_gui", side_effect=AssertionError("GUI launch")))
        self.gui = self.enterContext(patch.object(lcu, "gui_running", return_value=False))
        self.ports = self.enterContext(patch("lab_runtime.hardware.laser.list_ports.comports",
                                             return_value=[adapter(), adapter("COM8", "PUMP")]))
        self.dll = FakeVisa()
        self.library = self.enterContext(patch.object(ni, "_library", return_value=self.dll))
        self.link = LcuVisa(Laser("hardware", self.root))

    def ticket(self):
        result = self.link.check("prepare")
        self.assertEqual(result["status"], "awaiting_confirmation", result)
        return result["ticket"]

    def test_local_alias_discovery_no_instrument_and_no_identity_guess(self):
        result = self.link.check("status")
        self.assertEqual(result["status"], "adapter_matched")
        self.assertEqual(result["visa_version"], "26.8.0")
        self.assertEqual(result["visa_resource"], "ASRL11::INSTR")
        self.assertNotIn("EXAMPLE", str(result))
        self.assertNotIn("ticket", result)
        self.assertEqual(self.dll.closed, [2, 1])
        self.assertFalse(result["controller_verified"] or result["serial_port_opened"])
        self.assertEqual((result["emission"], result["interlock"]), ("unknown", "unknown"))
        self.assertEqual(self.dll.opens, [])
        self.gui.assert_not_called()

    def test_absent_wrong_duplicate_or_nonlocal_alias_never_opens(self):
        for mapping in ({}, {b"ASRL10::INSTR": b"LPT1"}, {b"ASRL11::INSTR": b"COM100"},
                        {b"visa://remote/ASRL11::INSTR": b"COM10"},
                        {b"ASRL9::INSTR": b"COM10", b"ASRL11::INSTR": b"COM10"}):
            self.dll.mapping = mapping
            self.assertIn(self.link.check("prepare")["status"], ("resource_not_found", "mapping_mismatch"))
            self.assertIsNone(self.link.pending)
        self.assertFalse(self.dll.opens)

    def test_usb_label_and_pump_must_match_exactly(self):
        for ports in ([], [adapter("COM11")], [adapter(serial=None)], [adapter(serial="OTHER")],
                      [adapter(), adapter("COM13")], [adapter(), adapter(serial="OTHER")]):
            self.ports.return_value = ports
            self.assertEqual(self.link.check("prepare")["status"], "usb_not_matched")
        self.ports.return_value = [adapter()]
        for device in ("COM10", r"\\.\COM10", r"\\?\com10", "COM10:"):
            with patch.dict(os.environ, {"LAB_PUMP_PORT": device}):
                self.assertEqual(self.link.check("prepare")["status"], "usb_not_matched")
        self.record.write_text(json.dumps({**self.label, "model": "Other"}))
        self.assertEqual(self.link.check("prepare")["usb_status"], "wrong_model")
        self.record.unlink()
        self.assertEqual(self.link.check("prepare")["usb_status"], "adapter_only")
        self.assertFalse(self.dll.opens)

    def test_never_reuses_ticket_or_changes_approved_mapping(self):
        self.assertEqual(self.link.check("receive", "guessed")["status"], "approval_missing")
        old, current = self.ticket(), self.ticket()
        self.assertEqual(self.link.check("receive", old)["status"], "approval_missing")
        self.assertEqual(self.link.check("cancel", current)["status"], "cancelled")
        self.assertEqual(self.link.check("receive", current)["status"], "approval_missing")
        token = self.ticket()
        with patch("lab_runtime.hardware.lcu_visa.time.monotonic", return_value=float("inf")):
            self.assertEqual(self.link.check("receive", token)["status"], "approval_expired")
        token = self.ticket()
        self.dll.mapping = {b"ASRL12::INSTR": b"COM10"}
        self.assertEqual(self.link.check("receive", token)["status"], "review_changed")
        token = self.ticket()
        self.record.write_text(json.dumps({**self.label, "serial": "SWAPPED"}))
        self.assertEqual(self.link.check("receive", token)["status"], "review_changed")
        token = self.ticket()
        self.gui.return_value = True
        self.assertEqual(self.link.check("receive", token)["status"], "gui_busy")
        self.assertFalse(self.dll.opens)

    def test_heartbeat_is_only_an_observation_and_never_acknowledges_shutdown(self):
        for baud, data, expected in ((9600, b"111", "consistent_with_legacy_heartbeat"),
                                     (9600, b"1", "inconclusive"), (9600, b"110", "inconclusive"),
                                     (9600, b"\x01\x01", "inconclusive"), (19200, b"111", "inconclusive")):
            with self.subTest(baud=baud, data=data):
                self.dll.baud, self.dll.data = baud, data
                result = self.link.check("receive", self.ticket())
                self.assertEqual(result["status"], "bytes_received")
                self.assertEqual(result["rx_evidence"], expected)
                self.assertEqual(result["bytes_sent"], 0)
                self.assertTrue(result["session_closed"])
                self.assertEqual((result["emission"], result["interlock"]), ("unknown", "unknown"))
                for key in ("firmware_verified", "controller_verified", "hardware_control_available",
                            "command_acknowledgement_available", "power_readback", "beam_off_verified"):
                    self.assertFalse(result[key])
        self.assertEqual(set(self.dll.settings), {ni.VI_ATTR_TMO_VALUE})

    def test_one_bounded_receive_and_close(self):
        self.dll.data = bytes(range(200))
        token = self.ticket()
        result = self.link.check("receive", token)
        self.assertEqual(self.link.check("receive", token)["status"], "approval_missing")
        self.assertEqual(result["status"], "bytes_received")
        self.assertEqual(result["session_baud"], 19200)
        self.assertEqual(result["unverified_rx_hex"], bytes(range(64)).hex())
        self.assertEqual((result["bytes_received"], result["bytes_sent"]), (64, 0))
        self.assertTrue(result["session_closed"])
        self.assertFalse(result["controller_verified"] or result["hardware_control_available"])
        self.assertEqual((result["emission"], result["interlock"]), ("unknown", "unknown"))
        self.assertEqual(self.dll.opens, [b"ASRL11::INSTR"])
        self.assertEqual(self.dll.reads, [64])
        self.assertEqual(self.dll.closed.count(3), 1)
        self.assertEqual(self.dll.closed[-1], 1)
        self.assertNotIn("viWrite", ni.SIGNATURES)

    def test_port_busy_close_failed_read_error_and_wrong_interface(self):
        for attribute, value, status in (
                ("open_error", -1073807246, "resource_busy"), ("interface", b"COM100", "mapping_mismatch"),
                ("interface", b"ASRL11 (COM8 - COM10)", "mapping_mismatch"), ("flow", 1, "flow_control"),
                ("interface", b"ASRL8 (COM10 - USB)", "mapping_mismatch"),
                ("read_error", ni.VI_ERROR_TMO, "visa_timeout"), ("close_error", -1, "close_unconfirmed")):
            with self.subTest(attribute=attribute), patch.object(self.dll, attribute, value):
                self.dll.closed.clear()
                self.dll.reads.clear()
                token = self.ticket()
                result = self.link.check("receive", token)
                self.assertEqual(result["status"], status)
                self.assertNotIn("unverified_rx_hex", result)
                self.assertEqual(self.dll.closed.count(3), int(attribute != "open_error"))
                self.assertEqual(result.get("session_closed", True), attribute != "close_error")
                self.assertIsNone(self.link.pending)
                if attribute in ("interface", "open_error", "flow"):
                    self.assertFalse(self.dll.reads)

    def test_silent_controller_and_unplug_after_read(self):
        self.dll.data = b""
        token = self.ticket()
        with patch("lab_runtime.hardware.ni_visa.time.monotonic", side_effect=[0, 0, 0, 2]):
            result = self.link.check("receive", token)
        self.assertEqual(result["status"], "silent")
        self.assertEqual(self.dll.reads, [])
        self.assertTrue(result["session_closed"])
        self.dll.data = b"\xff"
        token = self.ticket()
        self.ports.side_effect = [[adapter()], [adapter()], []]
        result = self.link.check("receive", token)
        self.assertEqual(result["status"], "connection_changed")
        self.assertNotIn("unverified_rx_hex", result)
        self.assertTrue(result["session_closed"])

    def test_unavailable_backend_and_simulation_skip_all_devices(self):
        self.assertEqual(LcuVisa(Laser("simulation")).check("prepare")["status"], "simulation")
        self.library.assert_not_called()
        self.library.side_effect = ni.VisaError("runtime_unavailable", "Unavailable")
        self.assertEqual(self.link.check("status")["status"], "runtime_unavailable")
        self.ports.assert_not_called()

    def test_modern_confirmation_decline_replay_and_reservation_change(self):
        devices = DeviceClient("simulation", self.root)
        runner = Runner(self.root, "simulation", devices, ReplayScientist())
        self.addCleanup(runner.close)
        mcp = experiment_server(Service(runner, mcp_only=True))
        owner = devices.owner

        async def exercise():
            tool = await mcp.get_tool("read_lcu_visa")
            ctx = SimpleNamespace(_is_modern_protocol=lambda: True, input_responses={})

            async def prompt():
                ctx.input_responses = {}
                request = await tool.fn(ctx)
                self.assertIsInstance(request, InputRequiredResult)
                self.assertEqual(len(request.input_requests), 1)
                key = next(iter(request.input_requests))
                self.assertIn("COM10", request.input_requests[key].params.message)
                return key

            accepted = ElicitResult(action="accept", content={"value": True})
            key = await prompt()
            ctx.input_responses = {key: ElicitResult(action="decline")}
            self.assertEqual((await tool.fn(ctx))["status"], "cancelled")
            ctx.input_responses = {key: accepted}
            self.assertEqual((await tool.fn(ctx))["status"], "approval_missing")
            key = await prompt()
            ctx.input_responses = {key: accepted}
            with patch.object(runner, "require_idle_lab", side_effect=ValueError("busy")):
                with self.assertRaisesRegex(ValueError, "busy"):
                    await tool.fn(ctx)
            self.assertEqual((await tool.fn(ctx))["status"], "approval_missing")
            key = await prompt()
            ctx.input_responses = {key: accepted}
            self.assertEqual(self.dll.opens, [])
            self.assertEqual((await tool.fn(ctx))["status"], "bytes_received")
            self.assertEqual((await tool.fn(ctx))["status"], "approval_missing")
            self.assertEqual(self.dll.opens, [b"ASRL11::INSTR"])

        with (patch.object(runner, "mode", "hardware"), patch.object(owner, "mode", "hardware"),
              patch.object(owner.laser, "mode", "hardware"),
              patch.object(owner, "owner", SimpleNamespace(closed=False))):
            asyncio.run(exercise())

    def test_disconnected_and_alias_change_after_matching(self):
        self.dll.mapping = {}
        self.ports.return_value = []
        self.assertEqual(self.link.check("status")["status"], "disconnected")
        self.ports.return_value = [adapter()]
        self.dll.mapping = {b"ASRL11::INSTR": b"COM10"}
        token = self.ticket()
        with patch.object(ni.LocalVisa, "resolve", side_effect=["ASRL11::INSTR", "ASRL12::INSTR"]):
            self.assertEqual(self.link.check("receive", token)["status"], "mapping_changed")
        self.assertFalse(self.dll.opens)

    def test_connect_lcu_tracks_saved_adapter_once_and_requires_exact_port_confirmation(self):
        self.ports.return_value = [adapter("COM14"), adapter("COM10", "UNRELATED")]
        self.dll.mapping[b"ASRL20::INSTR"] = b"COM14"
        self.dll.interface = b"ASRL20 (COM14 - USB Serial Port)"
        devices = DeviceClient("simulation", self.root)
        runner = Runner(self.root, "simulation", devices, ReplayScientist())
        self.addCleanup(runner.close)
        mcp = experiment_server(Service(runner, mcp_only=True))
        prompts = []

        async def respond(message, *args, **kwargs):
            prompts.append(message)
            self.assertIn("COM14", message)
            self.assertIn("ASRL20::INSTR", message)
            self.assertIn("physically isolated", message)
            self.assertNotIn("COM10", message)
            return {"value": len(prompts) == 2}

        async def exercise():
            async with Client(mcp, elicitation_handler=respond) as client:
                result = (await client.call_tool("connect_lcu", {})).data
                self.assertEqual(result["status"], "simulation")
                self.library.assert_not_called()
                owner = devices.owner
                with (patch.object(runner, "mode", "hardware"), patch.object(owner, "mode", "hardware"),
                      patch.object(owner.laser, "mode", "hardware"),
                      patch.object(owner, "owner", SimpleNamespace(closed=False))):
                    state = (await client.call_tool("lcu_visa_status", {})).data
                    self.assertEqual((state["port"], state["visa_resource"]), ("COM14", "ASRL20::INSTR"))
                    self.assertEqual((await client.call_tool("read_lcu_visa", {})).data["status"], "usb_not_matched")
                    for args in ({"port": "COM14"}, {"write": "anything"}, {"confirmed": True}):
                        with self.assertRaises(ToolError):
                            await client.call_tool("connect_lcu", args)
                    self.assertFalse(prompts)
                    self.assertEqual((await client.call_tool("connect_lcu", {})).data["status"], "cancelled")
                    self.assertFalse(self.dll.opens)
                    result = (await client.call_tool("connect_lcu", {})).data
                    self.assertEqual(result["status"], "bytes_received")
                    self.assertTrue(result["receive_only"] and result["session_closed"])
                    self.assertEqual(result["bytes_sent"], 0)
                    self.assertFalse(result["controller_verified"] or result["hardware_control_available"])
                    self.assertEqual(self.dll.opens, [b"ASRL20::INSTR"])
                    self.assertEqual(self.dll.closed.count(3), 1)
                    self.assertFalse(runner.store.runs())
        asyncio.run(exercise())

    def test_follow_adapter_does_not_follow_changes_after_review(self):
        token = self.link.check("prepare", follow_adapter=True)["ticket"]
        self.assertEqual(self.link.check("receive", token)["status"], "approval_missing")
        self.ports.return_value = [adapter("COM14")]
        self.dll.mapping = {b"ASRL11::INSTR": b"COM14"}
        self.assertEqual(self.link.check("receive", token, True)["status"], "review_changed")
        self.assertEqual(self.link.check("receive", token, True)["status"], "approval_missing")
        self.assertFalse(self.dll.opens)
        token = self.link.check("prepare", follow_adapter=True)["ticket"]
        self.dll.interface = b"ASRL11 (COM140 - USB Serial Port)"
        result = self.link.check("receive", token, True)
        self.assertEqual(result["status"], "mapping_mismatch")
        self.assertTrue(result["session_closed"])
        self.assertFalse(self.dll.reads)

    def test_follow_adapter_excludes_unbound_virtual_pump_and_ambiguous_devices(self):
        for ports in ([], [adapter("COM8")], [adapter("COM1", None)], [adapter(), adapter("COM14")],
                      [adapter("COM1", "HHD"), adapter("COM2", "HHD2")],
                      [adapter("COM11"), adapter("COM11", "OTHER")]):
            self.ports.return_value = ports
            self.assertIn(self.link.check("prepare", follow_adapter=True)["status"],
                          {"disconnected", "usb_not_matched"})
        for port in ("COM0", "COM01", "COM14:", "COM１４", "COM9999", "COM10\n", "ASRL1::INSTR", "COM1|COM2"):
            self.ports.return_value = [adapter(port)]
            self.assertEqual(self.link.check("prepare", follow_adapter=True)["status"], "usb_not_matched")
        self.ports.return_value = [adapter("COM14")]
        with patch.dict(os.environ, {"LAB_PUMP_PORT": r"\\.\com14"}):
            self.assertEqual(self.link.check("prepare", follow_adapter=True)["usb_status"], "pump_port")
        self.record.unlink()
        self.assertEqual(self.link.check("prepare", follow_adapter=True)["status"], "usb_not_matched")
        self.assertFalse(self.dll.opens)
        self.assertFalse(self.dll.reads)

    def test_mcp_confirmation_and_private_device_boundary(self):
        devices = DeviceClient("simulation", self.root)
        runner = Runner(self.root, "simulation", devices, ReplayScientist())
        self.addCleanup(runner.close)
        mcp = experiment_server(Service(runner, mcp_only=True))
        prompts = []

        async def respond(message, *args, **kwargs):
            self.assertFalse(self.dll.opens)
            prompts.append(message)
            return {"value": len(prompts) == 2}

        async def exercise():
            async with Client(mcp, elicitation_handler=respond) as client:
                tools = (await client.call_tool("lab_commands", {"category": "raman", "search": "visa"})).data
                self.assertTrue({"lcu_visa_status", "read_lcu_visa"} <= set(tools["commands"]["raman"]))
                for name in ("read_lcu_visa", "lcu_visa_status"):
                    self.assertEqual((await client.call_tool(name, {})).data["status"], "simulation")
                self.library.assert_not_called()
                self.assertFalse(prompts)
                owner = devices.owner
                with (patch.object(runner, "mode", "hardware"), patch.object(owner, "mode", "hardware"),
                      patch.object(owner.laser, "mode", "hardware"),
                      patch.object(owner, "owner", SimpleNamespace(closed=False))):
                    self.assertEqual((await client.call_tool("lcu_visa_status", {})).data["status"], "adapter_matched")
                    with self.assertRaises(ToolError):
                        await client.call_tool("read_lcu_visa", {"port": "COM8", "command": "arbitrary"})
                    with patch.object(runner, "require_idle_lab", side_effect=ValueError("Lab reserved")):
                        with self.assertRaises(ToolError):
                            await client.call_tool("read_lcu_visa", {})
                    self.assertFalse(prompts)
                    self.assertEqual((await client.call_tool("read_lcu_visa", {})).data["status"], "cancelled")
                    self.assertFalse(self.dll.opens)
                    response = (await client.call_tool("read_lcu_visa", {})).data
                    self.assertEqual(response["status"], "bytes_received")
                    self.assertNotIn("ticket", response)
                    self.assertEqual(self.dll.opens, [b"ASRL11::INSTR"])
                    self.assertEqual(len(prompts), 2)
                    self.assertIn("physically isolated", prompts[0])
                    self.assertIn("ASRL11::INSTR", prompts[0])
                    self.assertEqual(runner.store.runs(), [])
        asyncio.run(exercise())
