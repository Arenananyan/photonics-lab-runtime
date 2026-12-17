import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lab_runtime.hardware import printer_client, windows_ssh
from lab_runtime.hardware.printer_client import PrinterError, PrinterLoginRequired, SSHPrinter, run_prepared
from lab_runtime.hardware.printer_policy import SafetyError


class PrinterSSHTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SSH_HOST="test-printer.local",
                                     SSH_CONTROL_PATH="/tmp/lab-test-socket"))
        self.executable = "example-plink.exe"
        self.enterContext(patch.object(windows_ssh, "plink_path", return_value=self.executable))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.ok = subprocess.CompletedProcess([], 0, b'{"ok":true,"state":{}}', b"")

    def printer(self, platform):
        with patch.object(printer_client.sys, "platform", platform):
            return SSHPrinter()

    def test_windows_and_posix_status_send_the_same_watchdog_and_request(self):
        dispatches = []
        for platform in ("win32", "darwin"):
            printer = self.printer(platform)
            self.run.reset_mock()
            self.run.side_effect = [self.ok, self.ok]
            self.assertEqual(printer.request({"action": "status"}), {"ok": True, "state": {}})
            check, dispatch = self.run.call_args_list
            check_args, dispatch_args = check.args[0], dispatch.args[0]
            self.assertEqual(check_args[-1], "root@test-printer.local")
            self.assertEqual(dispatch_args[-2], "root@test-printer.local")
            if platform == "win32":
                self.assertEqual(check_args[:1], [self.executable])
                self.assertIn("-shareexists", check_args)
                self.assertEqual(check.kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(dispatch_args[0], self.executable)
                for option in ("-2", "-batch", "-share", "-noagent", "-T"):
                    self.assertIn(option, dispatch_args)
            else:
                self.assertEqual(check_args[-3:-1], ["-O", "check"])
                self.assertEqual(dispatch_args[0], "ssh")
                self.assertIn("/tmp/lab-test-socket", dispatch_args)
                self.assertIn("StrictHostKeyChecking=yes", dispatch_args)
                self.assertIn("ProxyCommand=false", dispatch_args)
            self.assertIn("/usr/share/klippy-env/bin/python", dispatch_args[-1])
            wire = dispatch.kwargs["input"]
            source, request = map(json.loads, wire.splitlines())
            self.assertEqual(source, printer.source())
            self.assertEqual(request, {"action": "status"})
            self.assertEqual(dispatch.kwargs["timeout"], 10)
            dispatches.append((dispatch_args[-1], wire))
        self.assertEqual(dispatches[0], dispatches[1])

    def test_no_shared_session_performs_only_the_local_check(self):
        self.run.return_value = subprocess.CompletedProcess([], 1)
        with self.assertRaises(PrinterLoginRequired):
            self.printer("win32").request({"action": "status"})
        self.run.assert_called_once()
        self.assertIn("-shareexists", self.run.call_args.args[0])
        self.assertNotIn("input", self.run.call_args.kwargs)

    def test_sign_in_uses_console_input_and_reuses_existing_session(self):
        for already_connected in (False, True):
            with self.subTest(already_connected=already_connected):
                self.run.reset_mock()
                self.run.side_effect = [subprocess.CompletedProcess([], 0 if already_connected else 1),
                                        self.ok]
                with patch.object(windows_ssh.sys, "platform", "win32"), patch("builtins.print"):
                    self.assertEqual(windows_ssh.main(), 0)
                if already_connected:
                    self.run.assert_called_once()
                else:
                    self.assertEqual(self.run.call_count, 2)
                    options = self.run.call_args.args[0]
                    self.assertEqual((options[0], options[-1]),
                                     (self.executable, "root@test-printer.local"))
                    self.assertTrue({"-share", "-N", "-2", "-T"}.issubset(options))
                    self.assertTrue({"-batch", "-pw", "-pwfile"}.isdisjoint(options))
                    self.assertEqual(self.run.call_args.kwargs, {})

    def test_invalid_request_and_host_block_before_starting_plink(self):
        with self.assertRaises(SafetyError):
            self.printer("win32").request({"action": "status", "extra": True})
        with self.assertRaises(ValueError):
            windows_ssh.shared_session("-invalid")
        self.run.assert_not_called()

    def test_invalid_watchdog_response_is_not_reported_as_status(self):
        self.run.side_effect = [self.ok, subprocess.CompletedProcess([], 0, b'{"ok":1}', b"")]
        with self.assertRaisesRegex(PrinterError, "Invalid watchdog response"):
            self.printer("win32").request({"action": "status"})

    def test_lost_motion_reply_requests_one_stop_without_replaying(self):
        stopped = subprocess.CompletedProcess([], 0, b'{"ok":true,"stop_confirmed":true}', b"")
        self.run.side_effect = [self.ok, subprocess.TimeoutExpired("plink", 315), self.ok, stopped]
        with self.assertRaises(PrinterError) as error:
            run_prepared(self.printer("win32"), [], 5, {"start": [0, 0, 5]})
        dispatched = [json.loads(c.kwargs["input"].splitlines()[1])["action"]
                      for c in self.run.call_args_list if "input" in c.kwargs]
        self.assertEqual(dispatched, ["run", "stop"])
        self.assertTrue(error.exception.details["stop_confirmed"])

    def test_missing_session_at_motion_preflight_never_dispatches_stop(self):
        self.run.return_value = subprocess.CompletedProcess([], 1)
        with self.assertRaises(PrinterLoginRequired):
            run_prepared(self.printer("win32"), [], 5, {"start": [0, 0, 5]})
        self.run.assert_called_once()


class PlinkConfigurationTests(unittest.TestCase):
    def test_explicit_executable_must_be_an_existing_absolute_file(self):
        with TemporaryDirectory() as directory:
            executable = Path(directory) / "plink.exe"
            executable.touch()
            with patch.dict(os.environ, LAB_PLINK_PATH=str(executable)):
                self.assertEqual(windows_ssh.plink_path(), str(executable))
            with patch.dict(os.environ, LAB_PLINK_PATH="missing/plink.exe"):
                with self.assertRaises(RuntimeError):
                    windows_ssh.plink_path()
