"""Printer address selection at launch, without connecting to any device."""

import os
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from lab_runtime import cli


class PrinterHostTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "printer-host.txt"
        self.enterContext(patch.dict(os.environ, SSH_HOST="previous.local"))
        os.environ.pop("LAB_PRINTER_HOST", None)
        self.device = self.enterContext(patch.object(cli, "DeviceClient"))
        for name in ("Runner", "Codex", "app_for"):
            self.enterContext(patch.object(cli, name))
        self.enterContext(patch.object(cli.uvicorn, "run"))
        self.args = ["--mode", "hardware", "--printer-host-file", str(self.path)]

    def test_new_address_applies_only_at_startup(self):
        self.path.write_bytes(b"\xef\xbb\xbf192.0.2.140\r\n")
        cli.main(self.args)
        self.path.write_text("printer.local\n")
        self.assertEqual(os.environ["SSH_HOST"], "192.0.2.140")
        cli.main(self.args)
        self.assertEqual(os.environ["SSH_HOST"], "printer.local")

    def test_override_is_temporary_and_other_launchers_are_unaffected(self):
        self.path.write_text("printer.local")
        with patch.dict(os.environ, LAB_PRINTER_HOST="192.0.2.141"):
            cli.main(["--mode", "hardware"])
            self.assertEqual(os.environ["SSH_HOST"], "previous.local")
            cli.main(self.args)
            self.assertEqual(os.environ["SSH_HOST"], "192.0.2.141")
        self.assertEqual(self.path.read_text(), "printer.local")
        self.assertEqual(cli.printer_host(self.path), "printer.local")

    def test_invalid_settings_stop_before_device_initialization(self):
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                cli.main(self.args)
            for value in ("", "192.0.2.999", "192.0.2", "printer.local:22", "root@printer",
                          "-flag", "one\ntwo", "a..b", "host && echo", "https://printer.local", "a" * 256):
                self.path.write_text(value)
                with self.subTest(host=value), self.assertRaises(SystemExit):
                    cli.main(self.args)
            self.path.write_text("printer.local")
            with patch.dict(os.environ, LAB_PRINTER_HOST="bad host"), self.assertRaises(SystemExit):
                cli.main(self.args)
        self.device.assert_not_called()
        self.assertEqual(os.environ["SSH_HOST"], "previous.local")

    def test_simulation_ignores_hardware_host(self):
        cli.main(["--mode", "simulation", "--printer-host-file", str(self.path)])
        self.assertEqual(os.environ["SSH_HOST"], "previous.local")
