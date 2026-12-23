"""Replay anonymous test symbols only. No live ports, GUI, lab data, or active runs."""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter, ValidationError

from lab_runtime import lcu_replay as replay
from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.lcu_controls import PanelSamples, score_signals, simulate_signals
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


NAME = "Compare-20261221-150000-000000"
A, B, C = "34", "a7", "c5"


def log(*entries, footer=True):
    rows = []
    t = datetime(2026, 12, 21, 23, 59, 57)
    markers = count = 0

    def row(body):
        rows.append(t.strftime("%H:%M:%S.%f")[:-3] + "   " + body)

    for line in replay._HEADER:
        row(line)
    for entry in entries:
        t += timedelta(milliseconds=400)
        if entry.startswith("MARK"):
            row(entry)
            continue
        markers += 1
        row(f"COM2 to LCU | {markers} | OFFLINE-SIMULATION + CRLF")
        for part in entry.split("/"):
            t += timedelta(milliseconds=10)
            row("LCU to COM2 | " + part)
            count += len(part.split())
    if footer:
        rows.append(f"End | {markers} lines | {count} bytes | Test complete")
    return ("\r\n".join(rows) + "\r\n").encode("utf-8")


def mark(i, kind, phase="begin"):
    return f"MARK | {i} | {kind} | {phase}"


def annotated():
    data = [A, A, A]
    for i, (kind, symbol) in enumerate(zip(("on", "slider_up", "slider_down", "off"), (B, C, B, A)), 1):
        data += [mark(i, kind), symbol, mark(i, kind, "end"), symbol, symbol, symbol]
    return log(*data)


class PanelTests(unittest.TestCase):
    def test_independent_observations_and_last_value_scoring(self):
        inputs = [{"at_ms": i, "toggle": state, "slider_index": pos}
                  for i, (state, pos) in enumerate([("off", 120), ("on", 120), ("on", 90), ("off", 90)])]
        result = simulate_signals(TypeAdapter(PanelSamples).validate_python(inputs))
        self.assertEqual([r["model_index"] for r in result["samples"]], [0, 120, 90, 0])
        self.assertEqual(result["commands_sent"], 0)
        self.assertIsNone(result["power_pct"])
        self.assertEqual(result["emission"], "unknown")
        data = replay.parse(log("00", "00 79", "58", "55 00"))
        scores = score_signals(result, data)
        self.assertEqual((scores["exact"], scores["within_one"], scores["max_absolute_error"]), (2, 3, 2))
        self.assertEqual(scores["mixed_reads"], [2, 4])
        self.assertEqual(scores["outside_one"], [3])
        self.assertEqual(scores["mean_absolute_error"], .75)
        with self.assertRaisesRegex(ValueError, "one panel observation"):
            score_signals(result, replay.parse(log(A)))

    def test_strict_panel_samples(self):
        validate = TypeAdapter(PanelSamples).validate_python
        s = {"at_ms": 0, "toggle": "on", "slider_index": 25}
        for invalid in ([], [s] * 241, [dict(s, toggle=True)], [dict(s, slider_index=24)],
                        [dict(s, slider_index=256)], [dict(s, slider_index="25")], [dict(s, at_ms=-1)],
                        [dict(s, port="COM10")], [dict(s, payload="00")], [dict(s, power_pct=25)]):
            with self.assertRaises(ValidationError):
                validate(invalid)
        for bad_order in ([s, s], [dict(s, at_ms=2), s]):
            with self.assertRaisesRegex(ValueError, "increasing"):
                simulate_signals(validate(bad_order))


class TraceTests(unittest.TestCase):
    def test_split_mixed_read_order_and_end_while_active(self):
        capture = replay.parse(log(A, f"{A}/{B}", f"{B} {C} {B} {A} {B}", B))
        t = replay.simulate(capture)
        self.assertEqual((t["source_markers"], t["reads"], t["bytes"], t["mixed_reads"]), (4, 5, 9, 1))
        self.assertEqual([e["action"] for e in t["events"]], ["on", "level_change", "level_change", "off", "on"])
        self.assertEqual([e["label"] for e in t["events"]], ["L01", "L02", "L01", "baseline", "L01"])
        self.assertEqual(len({e["elapsed_ms"] for e in t["events"][1:]}), 1)
        self.assertIsNone(t["intervals"][-1]["end_ms"])
        self.assertEqual((t["on_transitions"], t["off_transitions"]), (2, 1))
        self.assertTrue(t["reset_while_on"])
        self.assertEqual(t["simulated_before_reset"], "on")
        self.assertEqual(t["simulated_final_state"], "off")
        self.assertEqual(t["emission"], "unknown")
        self.assertIsNone(t["power_pct"])

    def test_earlier_cutoff_and_missing_footer_never_invent_off(self):
        capture = replay.parse(log(A, B, B, A, footer=False))
        t = replay.simulate(capture, 3)
        self.assertEqual(t["source_end"], "missing_footer")
        self.assertEqual(t["stop_reason"], "read_limit")
        self.assertEqual(t["off_transitions"], 0)
        self.assertEqual(replay.simulate(capture)["off_transitions"], 1)
        for limit in (0, -1, 5, "2", True):
            with self.assertRaises(ValueError):
                replay.simulate(capture, limit)
        baseline = replay.simulate(capture, 1)
        self.assertEqual(baseline["events"], [])
        self.assertTrue(replay.plot(baseline).startswith(b"\x89PNG"))

    def test_annotations_compare_stable_neighbors_across_midnight(self):
        capture = replay.parse(annotated())
        actions = replay.simulate(capture)["marked_actions"]
        self.assertEqual([r["kind"] for r in actions], ["on", "slider_up", "slider_down", "off"])
        self.assertEqual([r["status"] for r in actions], ["consistent"] * 4)
        for action in actions:
            self.assertLess(action["begin_ms"], action["first_change_ms"])
            self.assertLess(action["first_change_ms"], action["finish_ms"])
        self.assertEqual(replay.simulate(capture, 3)["marked_actions"], [])
        self.assertEqual(replay.simulate(capture, 4)["marked_actions"][0]["status"], "unfinished")
        self.assertEqual(replay.simulate(capture, 5)["marked_actions"][0]["status"], "insufficient_replies")

    def test_unreliable_annotations_are_identified(self):
        for kind, middle, tail, status in [
            ("on", B, [], "insufficient_replies"),
            ("on", A, [A, A], "unchanged"),
            ("on", B, [A, B], "unstable_replies"),
            ("off", B, [B, B, B], "ambiguous"),
            ("on", f"{B} {A} {C}", [C, C], "ambiguous"),
        ]:
            data = log(A, A, A, mark(1, kind), middle, mark(1, kind, "end"), *tail)
            self.assertEqual(replay.simulate(replay.parse(data))["marked_actions"][0]["status"], status)
        for phase, status in [("cancel", "discarded"), (None, "unfinished")]:
            tail = [mark(1, "on", phase)] if phase else []
            data = log(A, A, A, mark(1, "on"), B, *tail)
            self.assertEqual(replay.simulate(replay.parse(data))["marked_actions"][0]["status"], status)
        data = annotated().replace(b"slider_up", b"slider_down")
        self.assertEqual(replay.simulate(replay.parse(data))["marked_actions"][1]["status"], "opposite_direction")

    def test_malformed_untrusted_logs_are_rejected(self):
        valid = log(A, B)
        for invalid in (b"", b"\xff", b"X" * 131073, valid.replace(b"COM2", b"COM7"),
                        valid.replace(b" | 2 |", b" | 3 |"), valid.replace(b"2 bytes", b"1 bytes"),
                        valid.replace(b"OFFLINE-SIMULATION", b"OTHER"),
                        valid.replace(b"23:59:57.820", b"09:01:45.820"),
                        valid + b"\nextra", log(A + " " + B), log(A, A, A, mark(1, "on", "end")),
                        log(A, A, A, mark(1, "on"), mark(2, "off")),
                        log(A, A, A, mark(1, "on"), mark(1, "off", "end"))):
            with self.subTest(prefix=invalid[:20]), self.assertRaises(ValueError):
                replay.parse(invalid)


class ToolTests(unittest.TestCase):
    def test_mcp_real_and_simulation_services_are_read_only(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        captures = root / "lcu-captures"
        captures.mkdir()
        (captures / (NAME + ".txt")).write_bytes(annotated())
        (captures / "Compare-not-a-session.txt").write_text("Not a comparison")
        for path in ("serial.Serial", "lab_runtime.hardware.laser.list_ports.comports",
                     "lab_runtime.hardware.lcu.open_gui", "lab_runtime.hardware.lcu_visa.LcuVisa.check"):
            self.enterContext(patch(path, side_effect=AssertionError(path)))
        devices = DeviceClient("simulation", root)
        runner = Runner(root, "simulation", devices, ReplayScientist())
        self.addCleanup(runner.close)
        server = experiment_server(Service(runner, mcp_only=True))

        async def test():
            async with Client(server) as c:
                tool = "simulate_lcu_capture"
                entry = next(t for t in await c.list_tools() if t.name == tool)
                self.assertTrue(entry.annotations.readOnlyHint)
                self.assertFalse(entry.annotations.openWorldHint)
                menu = (await c.call_tool("lab_commands", {"category": "raman", "search": "virtual com"})).data
                self.assertIn(tool, menu["commands"]["raman"])
                for mode in ("simulation", "hardware"):
                    with patch.object(runner, "mode", mode):
                        panel = {"samples": [{"at_ms": 0, "toggle": "on", "slider_index": 255}]}
                        with patch.object(replay, "load_capture", side_effect=AssertionError("No file needed")):
                            sample = (await c.call_tool("simulate_lcu_signals", panel)).data
                        self.assertEqual(sample["mode"], "simulation")
                        self.assertEqual(sample["service_mode"], mode)
                        self.assertFalse(sample["can_request_approval"])
                        self.assertFalse(sample["hardware_control_available"])
                        self.assertFalse(sample["serial_port_opened"])
                        self.assertEqual(sample["commands_sent"], 0)
                        self.assertEqual(sample["samples"][0]["model_index"], 255)
                        self.assertNotIn("comparison", sample)
                        aligned = {"samples": [dict(panel["samples"][0], at_ms=i) for i in range(19)]}
                        predicted = (await c.call_tool("simulate_lcu_signals", aligned)).data
                        scored = (await c.call_tool("simulate_lcu_signals", dict(aligned, capture_id=NAME))).data
                        self.assertEqual(scored["samples"], predicted["samples"])
                        self.assertEqual(scored["comparison"]["reads"], 19)
                        self.assertEqual(scored["comparison"]["exact"], 0)
                        self.assertEqual(scored["comparison"]["capture_id"], NAME)
                        result = await c.call_tool(tool, {})
                        data = result.structured_content
                        self.assertEqual(data["mode"], "simulation")
                        self.assertEqual(data["service_mode"], mode)
                        self.assertEqual(data["capture_id"], NAME)
                        self.assertEqual(data["commands_sent"], 0)
                        self.assertFalse(data["serial_port_opened"])
                        self.assertFalse(data["can_request_approval"])
                        self.assertFalse(data["hardware_control_available"])
                        self.assertEqual(result.content[1].type, "image")
                        self.assertEqual(len(data["marked_actions"]), 4)
                        self.assertNotIn("events", data)
                        short = (await c.call_tool(tool, {"capture_id": NAME, "through_read": 6,
                                                         "include_events": True})).structured_content
                        self.assertEqual(short["events"][0]["action"], "on")
                        self.assertTrue(short["reset_while_on"])
                        self.assertFalse(runner.store.runs())
                for invalid in ({"capture_id": "../" + NAME}, {"capture_id": "COM10"},
                                {"through_read": True}, {"through_read": 999}, {"payload": "ignored"},
                                {"port": "COM1"}, {"steps": []}, {"capture_id": NAME + ".txt"}):
                    with self.assertRaises(ToolError):
                        await c.call_tool(tool, invalid)

        with patch.object(devices, "call", side_effect=AssertionError("No device calls allowed")):
            asyncio.run(test())
