"""Stationary LCU power changes run only against synthetic equipment in temporary journals."""

import asyncio
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from lab_runtime import spectra
from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.hardware import lcu
from lab_runtime.hardware.laser import SIM_CONTROLLER
from lab_runtime.lcu_sequence import LcuSequence
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist

REQUEST = {"powers_pct": [10, 30, 20], "integration_ms": 100, "averages": 2}
SETTINGS = {"integration_ms": 100, "averages": 2, "excitation_nm": 785,
            "laser": {"controller_id": SIM_CONTROLLER, "power_pct": 10}}


class LcuSequenceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for target in ("serial.Serial", "lab_runtime.hardware.laser.list_ports.comports",
                       "lab_runtime.spectra.collect_spectrum", "lab_runtime.hardware.lcu.open_gui"):
            self.enterContext(patch(target, side_effect=AssertionError(f"Unexpected hardware access via {target}")))
        self.devices = DeviceClient("simulation", self.root)
        self.owner = self.devices.owner
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.mcp = experiment_server(Service(self.runner, mcp_only=True))

    def preview(self, **options):
        sequence = {"powers_pct": list(REQUEST["powers_pct"]), **options}
        created = self.runner.create("Power sequence", protocol="spectrum", spectrum_settings=SETTINGS,
                                     lcu_sequence=sequence)
        self.assertTrue(self.runner.tick())
        return self.runner.store.get(created["id"])

    def test_one_approval_orders_scans_with_off_between_and_saved_evidence(self):
        seen = []
        scan = spectra._synthetic_scan

        def observing(settings):
            state = self.owner.laser.status()
            self.assertEqual(state["emission"], "simulated_on")
            self.assertEqual(state["active_exposure"]["power_pct"], settings.laser.power_pct)
            seen.append(settings.laser.power_pct)
            return scan(settings)

        async def exercise():
            async with Client(self.mcp) as client:
                menu = (await client.call_tool("lab_commands", {"category": "raman", "search": "lcu"})).data
                self.assertTrue({"preview_lcu_sequence", "stop_lcu_sequence"} <= set(menu["commands"]["raman"]))
                data = (await client.call_tool("preview_lcu_sequence", REQUEST)).data
                for fragment in ("SIMULATED LCU", "10% → 30% → 20%", "200 ms", "600 ms", "Printer XYZ", "SIM-AVS"):
                    self.assertIn(fragment, data["review"])
                run = data["run"]
                rid = run["id"]
                self.assertEqual(run["status"], "awaiting_approval")
                shown = (await client.call_tool("show_run_review", {"run_id": rid})).data
                self.assertEqual(shown["review"], data["review"])
                self.assertFalse(self.runner.tick())
                self.assertFalse(seen)
                with self.assertRaises(ToolError):
                    await client.call_tool("approve_revision", {"run_id": rid, "revision": run["revision"] + 1})
                await client.call_tool("approve_revision", {"run_id": rid, "revision": run["revision"]})
                for i in range(3):
                    self.assertTrue(self.runner.tick())
                    saved = self.runner.store.get(rid)
                    self.assertEqual(saved["status"], "completed" if i == 2 else "running", saved["question"])
                    self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")
                    self.assertEqual(len(saved["observations"]), i + 1)
                self.assertEqual(seen, REQUEST["powers_pct"])
                self.assertFalse(self.runner.tick())
                self.assertEqual(saved["report"]["stop_reason"], "sequence_complete")
                result = (await client.call_tool("experiment_report", {"run_id": rid})).data
                self.assertEqual(result["report"], saved["report"])
                self.assertEqual(len(list(self.root.rglob("laser-submitted-*"))), 3)
                for index, row in enumerate(saved["report"]["scans"]):
                    record, _ = spectra.read_record(self.root, saved, row["spectrum_id"])
                    self.assertEqual(row["power_pct"], REQUEST["powers_pct"][index])
                    self.assertEqual(record["leg"], f"lcu_{index + 1}")
                    self.assertEqual(record["laser_exposure"]["final_state"], "simulated_off")
                    self.assertTrue(record["synthetic"])
                with self.assertRaises(ToolError):
                    await client.call_tool("approve_revision", {"run_id": rid, "revision": run["revision"]})

        with patch.object(spectra, "_synthetic_scan", side_effect=observing):
            asyncio.run(exercise())

    def test_reviewed_usb_loss_stops_without_a_false_off_or_partial_spectrum(self):
        async def exercise():
            async with Client(self.mcp) as client:
                args = {**REQUEST, "simulate_usb_loss_at_scan": 2}
                preview = (await client.call_tool("preview_lcu_sequence", args)).data
                self.assertIn("USB loss during scan 2 (30%)", preview["review"])
                self.assertNotIn("At most", preview["review"])
                run = preview["run"]
                rid = run["id"]
                self.assertFalse(self.runner.tick())
                await client.call_tool("approve_revision", {"run_id": rid, "revision": run["revision"]})
                self.assertTrue(self.runner.tick())
                with patch.object(spectra, "record", side_effect=AssertionError("unexpected scan")):
                    self.assertTrue(self.runner.tick())
                    self.assertFalse(self.runner.tick())
                saved = self.runner.store.get(rid)
                self.assertEqual(saved["status"], "stopped", saved.get("question"))
                self.assertEqual(len(saved["observations"]), 1)
                self.assertEqual(len(list(self.root.rglob("laser-submitted-*"))), 2)
                report = (await client.call_tool("experiment_report", {"run_id": rid})).data["report"]
                self.assertEqual(report["stop_reason"], "simulated_usb_loss")
                self.assertEqual(report["final_state"], "unknown")
                self.assertEqual(report["last_requested_pwm_pct"], 30)
                self.assertTrue(report["output_may_persist"])
                self.assertFalse(report["beam_off_verified"] or report["emission_duration_bounded"])
                self.assertEqual([s["power_pct"] for s in report["scans"]], [10])
                self.assertIsNone(self.owner.laser.status()["active_exposure"])
                self.assertEqual(self.preview()["status"], "awaiting_approval")
        asyncio.run(exercise())

    def test_usb_loss_must_be_in_the_approved_list(self):
        for scan in (True, 0, -1, 4, 1.5, "1"):
            with self.subTest(scan=scan), self.assertRaises(ValidationError):
                LcuSequence(powers_pct=[10, 30, 20], simulate_usb_loss_at_scan=scan)
        run = self.preview(simulate_usb_loss_at_scan=1)
        self.runner.control("approve", run["id"], revision=1)
        self.runner.tick()
        saved = self.runner.store.get(run["id"])
        self.assertEqual(saved["status"], "stopped", saved.get("question"))
        self.assertEqual(saved["report"]["scans"], [])
        self.assertEqual(saved["report"]["interrupted_scan"], 1)
        self.assertFalse(list(self.root.rglob("*.csv")))

    def test_early_stop_uses_recorded_peak_and_never_adds_a_power(self):
        run = self.preview(stop_at_counts=350, simulate_usb_loss_at_scan=3)
        self.runner.control("approve", run["id"], revision=1)
        self.runner.tick()
        self.runner.tick()
        self.assertFalse(self.runner.tick())
        saved = self.runner.store.get(run["id"])
        self.assertEqual(saved["report"]["stop_reason"], "target_reached")
        self.assertEqual([r["power_pct"] for r in saved["report"]["scans"]], [10, 30])
        self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")

    def test_saturation_truncates_sequence_and_is_preserved_in_raw_record(self):
        settings = {**SETTINGS, "integration_ms": 30000}
        run = self.runner.create("Clip simulated spectrum", protocol="spectrum", spectrum_settings=settings,
                                 lcu_sequence={"powers_pct": [10, 30, 50]})
        self.runner.tick()
        self.runner.control("approve", run["id"], revision=1)
        self.runner.tick()
        self.runner.tick()
        self.assertFalse(self.runner.tick())
        saved = self.runner.store.get(run["id"])
        self.assertEqual(saved["report"]["stop_reason"], "saturated")
        self.assertEqual(len(saved["observations"]), 2)
        record, columns = spectra.read_record(self.root, saved)
        self.assertTrue(record["saturated_pixels"])
        self.assertEqual(max(columns["counts"]), 65535)
        self.assertTrue(any(columns["saturated"]))

    def test_stop_is_scoped_to_running_revision_and_works_between_tickets(self):
        async def exercise():
            run = self.preview()
            args = {"run_id": run["id"], "revision": 1}
            async with Client(self.mcp) as client:
                with self.assertRaises(ToolError):
                    await client.call_tool("stop_lcu_sequence", args)
                await client.call_tool("approve_revision", args)
                self.runner.tick()
                with self.assertRaises(ToolError):
                    await client.call_tool("stop_lcu_sequence", {**args, "revision": 2})
                result = (await client.call_tool("stop_lcu_sequence", args)).data
                self.assertEqual(result["status"], "stopped")
                self.assertEqual(result["emission"], "simulated_off")
                self.assertFalse(self.runner.tick())
                saved = self.runner.store.get(run["id"])
                self.assertEqual(len(saved["observations"]), 1)
                self.assertEqual(saved["report"]["stop_reason"], "operator_stop")
                self.assertEqual(saved["report"]["scans"][0]["spectrum_id"], saved["observations"][0]["spectrum_id"])
                self.assertEqual(saved["report"]["final_state"], "simulated_off")
                self.assertFalse(list(self.root.rglob("footprint.csv")))
        asyncio.run(exercise())

    def test_plan_ticket_and_pose_are_checked_for_every_reading(self):
        run = self.preview()
        self.runner.control("approve", run["id"], revision=1)
        def invoke(plan, leg):
            self.owner.call("acquire_spectrum", {"run_id": run["id"], "leg": leg, "plan": plan,
                                                 "generation": self.owner.generation})
        with self.assertRaisesRegex(ValueError, "ticket"):
            invoke(run["plan"], "lcu_1")
        with self.assertRaisesRegex(ValueError, "No such exposure"):
            invoke(run["plan"], "stationary")
        for key, value in (("powers_pct", [10, 99, 20]), ("stop_at_counts", 10), ("simulate_usb_loss_at_scan", 1)):
            plan = copy.deepcopy(run["plan"])
            plan["lcu_sequence"][key] = value
            with self.assertRaisesRegex(ValueError, "differs"):
                invoke(plan, "lcu_1")
        acquire = self.owner._acquire_spectrum
        def try_wrong_leg(plan, leg, generation):
            with self.assertRaisesRegex(ValueError, "ticket"):
                acquire(plan, "lcu_2", generation)
            result = acquire(plan, leg, generation)
            with self.assertRaisesRegex(ValueError, "already been submitted"):
                acquire(plan, leg, generation)
            return result
        with patch.object(self.owner, "_acquire_spectrum", side_effect=try_wrong_leg):
            self.runner.tick()
        self.owner.printer.state = _project(self.owner.printer.state, [110, 110, 110])
        self.runner.tick()
        state = self.runner.store.get(run["id"])
        self.assertEqual(state["status"], "blocked")
        self.assertIn("Stage moved", state["question"])
        self.assertEqual(len(state["observations"]), 1)
        self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")

    def test_detector_failure_leaves_off_and_does_not_submit_remaining_steps(self):
        run = self.preview()
        self.runner.control("approve", run["id"], revision=1)
        self.runner.tick()
        with patch.object(spectra, "_synthetic_scan", side_effect=TimeoutError("Detector timeout")):
            self.runner.tick()
        self.assertFalse(self.runner.tick())
        saved = self.runner.store.get(run["id"])
        self.assertEqual(saved["status"], "blocked")
        self.assertEqual(len(saved["observations"]), 1)
        self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")

    def test_live_status_and_stop_while_synthetic_detector_is_busy(self):
        from threading import Event
        entered, release = Event(), Event()
        scan = spectra._synthetic_scan

        def pending(settings):
            entered.set()
            if not release.wait(15):
                raise TimeoutError("Test failed to release synthetic scan")
            return scan(settings)

        async def exercise():
            run = self.preview()
            args = {"run_id": run["id"], "revision": 1}
            async with Client(self.mcp) as client:
                await client.call_tool("approve_revision", args)
                worker = asyncio.create_task(asyncio.to_thread(self.runner.tick))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 15))
                    status = (await client.call_tool("lcu_status", {})).data
                    self.assertEqual(status["simulation"]["active_exposure"]["power_pct"], 10)
                    self.assertEqual(status["simulation"]["emission"], "simulated_on")
                    self.assertEqual(status["emission"], "unknown")
                    result = (await client.call_tool("stop_lcu_sequence", args)).data
                    self.assertTrue(result["stop_requested"])
                    self.assertEqual(self.runner.store.get(run["id"])["report"]["final_state"], "pending")
                finally:
                    release.set()
                    await worker
            self.assertFalse(self.runner.tick())
            self.assertEqual(self.owner.laser.status()["emission"], "simulated_off")
            self.assertFalse(list(self.root.rglob("*.csv")))
            saved = self.runner.store.get(run["id"])
            self.assertEqual(saved["observations"], [])
            self.assertEqual(saved["status"], "stopped")
            self.assertIsNone(saved["uncertain"])
            self.assertEqual(saved["report"]["scans"], [])
            self.assertEqual(saved["report"]["final_state"], "simulated_off")
            self.assertEqual(self.preview()["status"], "awaiting_approval")
        with patch.object(spectra, "_synthetic_scan", side_effect=pending):
            asyncio.run(exercise())

    def test_single_exposure_and_power_sequence_are_not_interchangeable(self):
        run = self.runner.create("One exposure", protocol="spectrum", spectrum_settings=SETTINGS)
        self.runner.tick()
        self.runner.control("approve", run["id"], revision=1)

        async def exercise():
            async with Client(self.mcp) as client:
                with self.assertRaises(ToolError):
                    await client.call_tool("stop_lcu_sequence", {"run_id": run["id"], "revision": 1})
        asyncio.run(exercise())
        self.assertEqual(self.runner.store.get(run["id"])["status"], "running")
        self.runner.tick()
        self.assertEqual(self.runner.store.get(run["id"])["status"], "completed")

    def test_constraints_and_hardware_rejection_even_with_identical_software(self):
        for invalid in ([], [True], [9], [101], [1.5], ["25"], [10] * 101):
            with self.assertRaises(ValidationError):
                LcuSequence(powers_pct=invalid)
        for invalid in (0, -1, float("nan"), True, float("inf")):
            with self.assertRaises(ValidationError):
                LcuSequence(powers_pct=[50], stop_at_counts=invalid)
        with self.assertRaises(ValueError):
            self.preview(powers_pct=[99])
        with self.assertRaises(ValueError):
            self.runner.create("wrong protocol", lcu_sequence={"powers_pct": [10]})
        async def exercise():
            async with Client(self.mcp) as client:
                blocked = (await client.call_tool("preview_lcu_sequence", REQUEST)).data
                self.assertFalse(blocked["can_request_approval"])
                self.assertFalse(blocked["hardware_control_available"])
                self.assertFalse(blocked["interlock_readback"])
                self.assertEqual(blocked["status"], "blocked")
                fault = (await client.call_tool("preview_lcu_sequence", {**REQUEST, "simulate_usb_loss_at_scan": 2})).data
                self.assertEqual(fault["status"], "blocked")
                self.assertEqual(fault["usb_loss_behavior"], "last_setting_may_persist")
                self.assertFalse(fault["beam_off_verified"] or fault["can_request_approval"])
                stop = (await client.call_tool("stop_lcu_sequence", {"run_id": "a" * 32, "revision": 1})).data
                self.assertFalse(stop["stop_requested"])
                self.assertEqual(stop["emission"], "unknown")
        with (patch.object(self.runner, "mode", "hardware"), patch.object(self.owner, "mode", "hardware"),
              patch.object(self.devices, "call", side_effect=AssertionError("Device RPC")),
              patch.object(spectra, "instrument_status", side_effect=AssertionError("Probe")),
              patch.dict(os.environ, {"LAB_LCU_ALLOW_GUI": "1"})):
            asyncio.run(exercise())
            with self.assertRaisesRegex(ValueError, "Physical laser control"):
                self.preview()
            with self.assertRaisesRegex(ValueError, "Physical laser control"):
                self.owner.call("preview", {"run_id": "isolated", "purpose": "spectrum",
                                           "settings": {"integration_ms": 5}, "lcu_sequence": {"powers_pct": [10]}})
            self.assertFalse(self.runner.store.runs())

    def test_installed_visa_files_never_enable_emission(self):
        system = self.root / "SysWOW64"
        serial = self.root / "IVI Foundation" / "VISA" / "WinNT" / "Bin"
        system.mkdir()
        serial.mkdir(parents=True)
        with (patch.dict(os.environ, {"SystemRoot": str(self.root), "ProgramFiles(x86)": str(self.root)}),
              patch.object(lcu.sys, "platform", "win32")):
            (system / "visa32.dll").touch()
            self.assertEqual(lcu.inventory()["ni_visa"]["status"], "files_missing")
            (serial / "NiViAsrl.dll").touch()
            info = lcu.inventory()
            self.assertEqual(info["ni_visa"]["status"], "files_present")
            self.assertFalse(info["ni_visa"]["connection_tested"])
            self.assertFalse(info["hardware_control_available"])
            self.assertFalse(info["independent_shutdown_verified"])
