import json
import unittest
from unittest.mock import patch

from lab_runtime.hardware.creality_status import read_status


class CrealityDashboard(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch("lab_runtime.hardware.creality_status.connect"))
        self.socket = self.connect.return_value.__enter__.return_value

    def test_receives_snapshot_without_sending_a_command(self):
        self.socket.recv.return_value = json.dumps({
            "connect": 1, "model": "F005", "curPosition": "X:110.00 Y:110.00 Z:6.00",
            "nozzleTemp": "23.36", "bedTemp0": "21.25",
        })
        self.assertEqual(read_status("lab-printer"), {
            "available": True, "url": "http://lab-printer/", "pose": [110, 110, 6],
            "model": "F005", "nozzle_temperature_c": 23.36, "bed_temperature_c": 21.25,
        })
        self.assertEqual(self.connect.call_args.args, ("ws://lab-printer:9999/",))
        self.socket.recv.assert_called_once_with(timeout=2)
        self.socket.send.assert_not_called()

    def test_refuses_invalid_host_before_connecting(self):
        self.assertFalse(read_status("lab-printer/other")["available"])
        self.connect.assert_not_called()

    def test_disconnect_partial_status_and_invalid_positions_are_unavailable(self):
        for frame in ("{}", '{"connect":0,"curPosition":"X:0 Y:0 Z:0"}',
                      '{"connect":1,"curPosition":"X:1 Y:2 Z:nan"}', "bad json"):
            with self.subTest(frame=frame):
                self.socket.recv.return_value = frame
                status = read_status("lab-printer")
                self.assertFalse(status["available"])
                self.assertNotIn("pose", status)
                self.assertTrue(status["error"])

    def test_reports_timeout_without_retrying(self):
        self.socket.recv.side_effect = TimeoutError("Timed out waiting for dashboard")
        self.assertFalse(read_status("lab-printer")["available"])
        self.connect.assert_called_once()
