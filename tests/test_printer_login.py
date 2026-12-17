from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from lab_runtime import api, hardware


class PrinterLoginTests(TestCase):
    def setUp(self):
        self.runner = SimpleNamespace(mode="hardware", workbench=Mock())
        self.client = TestClient(api.app_for(self.runner, worker=False))
        self.addCleanup(self.client.close)
        self.ssh = Mock()
        self.ssh.shared_session.return_value = False
        self.enterContext(patch.object(hardware, "windows_ssh", self.ssh, create=True))
        self.launch = self.enterContext(patch.object(api.subprocess, "Popen"))
        self.launch.return_value.poll.return_value = None
        self.enterContext(patch.object(api.subprocess, "CREATE_NEW_CONSOLE", 16, create=True))
        self.platform = SimpleNamespace(platform="win32", executable="project-python.exe")
        self.enterContext(patch.object(api, "sys", self.platform))
        self.enterContext(patch.dict(api.os.environ, SSH_HOST="printer.local"))
        self.origin = {"Origin": "http://testserver"}

    def post(self):
        return self.client.post("/api/printer/login", headers=self.origin)

    def test_concurrent_requests_open_one_console_and_reuse_shared_login(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = [job.result() for job in [pool.submit(self.post), pool.submit(self.post)]]
        self.assertCountEqual([reply.json()["status"] for reply in replies], ["pending", "opened"])
        self.launch.assert_called_once_with(
            ["project-python.exe", "-m", "lab_runtime.hardware.windows_ssh"], creationflags=16
        )
        self.ssh.destination.assert_called_with("printer.local")
        self.ssh.shared_session.assert_called_with("printer.local")
        self.launch.return_value.poll.return_value = 0
        self.ssh.shared_session.return_value = True
        self.assertEqual(self.post().json(), {"status": "pending"})
        self.launch.assert_called_once()
        self.ssh.shared_session.return_value = False
        self.launch.return_value.poll.return_value = 1
        self.assertEqual(self.post().json(), {"status": "opened"})

    def test_requires_windows_hardware_same_origin_and_empty_request(self):
        for origin in ("http://other.local", None):
            self.assertEqual(self.client.post("/api/printer/login", headers={"Origin": origin} if origin else {}).status_code, 403)
        self.assertEqual(self.client.post("/api/printer/login?host=other", headers=self.origin).status_code, 400)
        self.assertEqual(self.client.post("/api/printer/login", json={"password": "sample"}, headers=self.origin).status_code, 400)
        self.runner.mode = "simulation"
        self.assertEqual(self.post().status_code, 409)
        self.runner.mode, self.platform.platform = "hardware", "darwin"
        self.assertEqual(self.post().status_code, 409)
        self.ssh.destination.assert_not_called()
        self.launch.assert_not_called()

    def test_reports_missing_plink_without_opening_console(self):
        self.ssh.plink_path.side_effect = RuntimeError("PuTTY Plink is unavailable.")
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertIn("Plink", response.json()["detail"])
        self.launch.assert_not_called()
