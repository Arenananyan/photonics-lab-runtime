"""Connection reporting and readiness with simulated status dictionaries only."""

import unittest

from lab_runtime.connections import connection_report, readiness


class PrinterOnlyReadiness(unittest.TestCase):
    def setUp(self):
        self.pump = {"printer_only": True, "connected": False, "manual_enabled": False,
                     "dispense_enabled": False}
        self.printer = {"printer_only": True, "connected": True, "motion_enabled": True,
                        "state": "ready", "homed_axes": "xyz"}

    def check(self, task="move", *, language="en", reservation=None, mode="hardware", pump=None, printer=None):
        status = {"mode": mode, "pump": self.pump if pump is None else pump}
        if task != "manual_pump":
            status["printer"] = self.printer if printer is None else printer
        report = connection_report(status, reservation, language)
        channel = None if task == "move" else 1
        return readiness(status, report, task, channel, None, None)

    def test_isolation_does_not_claim_nano_telemetry_or_route_approval(self):
        for language, label, summary in (("en", "Disabled", "no Nano telemetry"),
                                         ("hy", "Անջատված է", "Nano-ից տվյալներ չկան")):
            result = self.check(language=language)
            self.assertTrue(result["equipment_ready"])
            self.assertFalse(result["route_checked"])
            pump = result["devices"][1]
            self.assertEqual(pump["state"], "disabled")
            self.assertEqual(pump["label"], label)
            self.assertIn(summary, pump["summary"])
            self.assertEqual(set(pump["facts"].values()), {label})

    def test_printer_only_never_allows_pumping(self):
        for task in ("manual_pump", "dispense"):
            for pump in (self.pump, dict(self.pump, manual_enabled=True, dispense_enabled=True)):
                self.assertEqual(self.check(task, pump=pump)["blockers"][0]["code"], "restore_pumps")

    def test_move_requires_consistent_hardware_configuration(self):
        for field in self.pump:
            incomplete = self.pump.copy()
            del incomplete[field]
            self.assertFalse(self.check(pump=incomplete)["equipment_ready"])
        for change in ({"printer_only": 1}, {"connected": True}, {"connected": None},
                       {"manual_enabled": True}, {"dispense_enabled": True}, {"error": "timeout"},
                       {"active_pulse": True}, {"output_state": "D9 ON"}, {"owner": "desk"}):
            with self.subTest(change=change):
                self.assertFalse(self.check(pump={**self.pump, **change})["equipment_ready"])
        self.assertFalse(self.check(printer=dict(self.printer, printer_only=False))["equipment_ready"])
        self.assertFalse(self.check(mode="simulation")["equipment_ready"])

    def test_printer_fault_and_reservation_still_block_moves(self):
        for change in ({"connected": False}, {"motion_enabled": False}, {"motion_issue": "mesh"}):
            self.assertFalse(self.check(printer={**self.printer, **change})["equipment_ready"])
        self.assertFalse(self.check(reservation={"reason": "run_reserved"})["equipment_ready"])

    def test_normal_mode_needs_an_idle_nano(self):
        printer = dict(self.printer, printer_only=False)
        missing = {"connected": False, "error": "unavailable"}
        self.assertEqual(self.check(printer=printer, pump=missing)["blockers"][0]["code"], "nano_unavailable")
        board = {"connected": True, "channels": [1, 2, 3, 4]}
        self.assertFalse(self.check(printer=printer, pump=dict(board, active_pulse=True))["equipment_ready"])
        self.assertTrue(self.check(printer=printer, pump=board)["equipment_ready"])
