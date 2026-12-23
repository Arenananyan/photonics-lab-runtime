"""LCU rehearsals are calculations. No port, GUI, detector or lab run is needed."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter, ValidationError

from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.lcu_controls import Controls, rehearse
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def power(n):
    return {"action": "set_power", "power_pct": n}


def interval(ms):
    return {"action": "on", "duration_ms": ms}


OFF = {"action": "off"}
DISCONNECT = {"action": "disconnect"}
PROGRAM = [power(10), interval(50), OFF, power(30), interval(50), OFF]
validate = TypeAdapter(Controls).validate_python


class ControlValidation(unittest.TestCase):
    def test_strict_input_and_bounds(self):
        for steps in ([], [OFF] * 301, [power(9)], [power(101)], [power(True)], [power("30")],
                      [interval(0)], [interval(60001)], [interval(True)], [interval(float("nan"))],
                      [interval(float("inf"))], [{"action": "on"}], [{"action": "toggle"}],
                      [dict(OFF, power_pct=0)], [dict(OFF, port="COM10")], [dict(OFF, payload="00")]):
            with self.subTest(steps=steps[:1]), self.assertRaises(ValidationError):
                validate(steps)
        self.assertEqual(rehearse(validate([power(100), interval(60000), OFF]))["simulated_on_ms"], 60000)

    def test_end_of_input_is_not_off_and_calls_do_not_share_power(self):
        rehearse(validate([power(25)]))
        for steps, message in (([interval(10), OFF], "set_power"),
                               ([power(25), interval(10)], "final off"),
                               ([power(25), interval(10), power(20), OFF], "insert off"),
                               ([power(25), interval(10), interval(10), OFF], "insert off"),
                               ([power(25)] + [interval(1), OFF] * 101, "at most 100")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                rehearse(validate(steps))

    def test_output_and_setpoint_are_distinct(self):
        result = rehearse(validate([OFF, power(25), interval(0.01), OFF, OFF, interval(100), OFF]))
        self.assertEqual([s["simulated_output_pct"] for s in result["timeline"]], [0, 0, 25, 0, 0, 25, 0])
        self.assertEqual([s["setpoint_pct"] for s in result["timeline"]], [None] + [25] * 6)
        self.assertEqual(result["simulated_on_ms"], 100.01)
        self.assertEqual(result["simulated_final_state"], "off")
        self.assertNotIn("simulation_preview", result)
        self.assertNotIn("simulation_preview", rehearse(validate([OFF])))

    def test_disconnection_interrupts_an_interval_and_cannot_be_followed_by_off(self):
        for steps in ([DISCONNECT], [power(25), DISCONNECT], [*PROGRAM, DISCONNECT],
                      [power(25), interval(1), DISCONNECT, OFF]):
            with self.subTest(steps=steps), self.assertRaisesRegex(ValueError, "disconnect"):
                rehearse(validate(steps))
        result = rehearse(validate([power(25), interval(10), DISCONNECT]))
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["last_requested_pwm_pct"], 25)
        self.assertEqual(result["simulated_final_state"], "unknown")
        self.assertIsNone(result["timeline"][-1]["simulated_output_pct"])
        self.assertIsNone(result["simulated_on_ms"])
        self.assertTrue(result["output_may_persist"])
        self.assertFalse(result["beam_off_verified"] or result["emission_duration_bounded"])
        self.assertNotIn("simulation_preview", result)


class ControlMcp(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for target in ("serial.Serial", "lab_runtime.hardware.laser.list_ports.comports",
                       "lab_runtime.spectra.collect_spectrum", "lab_runtime.hardware.lcu.open_gui",
                       "lab_runtime.hardware.lcu_visa.LcuVisa.check"):
            self.enterContext(patch(target, side_effect=AssertionError(target)))
        self.devices = DeviceClient("simulation", self.root)
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.mcp = experiment_server(Service(self.runner, mcp_only=True))

    def test_offline_in_both_modes_and_never_arms_even_with_gui_opt_in(self):
        async def check():
            async with Client(self.mcp) as client:
                tool = "rehearse_lcu_controls"
                menu = (await client.call_tool("lab_commands", {"category": "raman", "search": "laser power"})).data
                self.assertIn(tool, menu["commands"]["raman"])
                entry = next(t for t in await client.list_tools() if t.name == tool)
                self.assertTrue(entry.annotations.readOnlyHint)
                self.assertFalse(entry.annotations.openWorldHint)
                self.assertEqual(list(entry.inputSchema["properties"]), ["steps"])
                for mode in ("simulation", "hardware"):
                    with patch.object(self.runner, "mode", mode):
                        result = (await client.call_tool(tool, {"steps": PROGRAM})).data
                        self.assertEqual(result["service_mode"], mode)
                        self.assertEqual(result["mode"], "simulation")
                        self.assertEqual(result["status"], "rehearsed")
                        self.assertTrue(result["synthetic"])
                        self.assertEqual(result["simulated_on_ms"], 100)
                        self.assertFalse(result["hardware_control_available"])
                        self.assertFalse(result["serial_port_opened"])
                        self.assertFalse(result["can_request_approval"])
                        self.assertEqual(result["commands_sent"], 0)
                        self.assertEqual(result["emission"], "unknown")
                        self.assertEqual(result["interlock"], "unknown")
                        self.assertEqual("simulation_preview" in result, mode == "simulation")
                        lost = (await client.call_tool(tool, {"steps": [*PROGRAM[:-1], DISCONNECT]})).data
                        self.assertEqual(lost["simulated_final_state"], "unknown")
                        self.assertNotIn("simulation_preview", lost)
                        self.assertEqual(lost["commands_sent"], 0)
                        self.assertFalse(lost["serial_port_opened"] or lost["can_request_approval"])
                        self.assertFalse(self.runner.store.runs())
                for invalid in ({"steps": PROGRAM, "port": "COM10"}, {"steps": [dict(OFF, raw="00")]},
                                {"steps": [power(10), interval(1)]}, {"steps": [power(True)]}):
                    with self.assertRaises(ToolError):
                        await client.call_tool(tool, invalid)
        with (patch.dict("os.environ", {"LAB_LCU_ALLOW_GUI": "1"}),
              patch.object(self.devices, "call", side_effect=AssertionError("device call"))):
            asyncio.run(check())

    def test_uniform_intervals_can_be_reviewed_in_the_existing_simulator(self):
        async def check():
            async with Client(self.mcp) as client:
                result = (await client.call_tool("rehearse_lcu_controls", {"steps": PROGRAM})).data
                self.assertEqual(self.runner.store.runs(), [])
                preview = result["simulation_preview"]
                self.assertEqual(preview["tool"], "preview_lcu_sequence")
                reviewed = (await client.call_tool(preview["tool"], preview["arguments"])).data
                self.assertEqual(reviewed["run"]["status"], "awaiting_approval")
                self.assertEqual(reviewed["run"]["plan"]["lcu_sequence"]["powers_pct"], [10, 30])
                self.assertFalse(self.runner.tick())
                self.assertEqual(self.devices.owner.laser.status()["emission"], "simulated_off")
        asyncio.run(check())
