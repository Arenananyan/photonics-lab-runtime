import base64
import tempfile
import time
import unittest
from pathlib import Path

from lab_runtime.api import Command, Service
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


class InstrumentDeskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.runner = Runner(root, "simulation", DeviceClient("simulation", root), ReplayScientist())
        self.addCleanup(self.runner.close)
        self.desk = self.runner.workbench
        self.rid = self.desk.launch("hy")

    def cmd(self, text, **fields):
        return self.desk.execute(self.rid, "chat", dict(mode="printer", thread_id="lab-test", text=text, **fields))

    def test_exclusive_session_home_and_timed_control(self):
        self.assertTrue(self.desk.execute(self.rid, "status", {})["printer_available"])
        with self.assertRaisesRegex(ValueError, "end the instrument session"):
            self.runner.create("dry drop")
        with self.assertRaises(ValueError):
            self.runner.control("stop", self.rid)
        home = self.cmd("գնա տուն")
        self.assertEqual(home["phase"], "awaiting", home)
        self.assertIn("222.000", str(home))
        self.assertEqual(self.cmd("approve move", run_id=home["run_id"])["phase"], "completed")
        pulse = self.cmd("pump 4 run -50 0.2")
        self.assertEqual(pulse["phase"], "awaiting")
        self.assertEqual(self.cmd("approve pump 4 run", run_id=pulse["run_id"])["phase"], "pulsing")
        for _ in range(30):
            final = self.cmd("pump run status", run_id=pulse["run_id"])
            if final["phase"] != "pulsing":
                break
            time.sleep(.1)
        self.assertEqual(final["phase"], "completed", final)
        self.assertTrue(self.desk.end(self.rid)["closed"])
        with self.assertRaises(ValueError):
            self.cmd("approve pump 4 run", run_id=pulse["run_id"])
        native = Service(self.runner).act(Command(action="create", goal="Գնա տուն"))["run"]
        self.assertEqual(native["motion_request"]["axes"], {"x": 100, "y": 222, "z": 200})

    def test_stale_dashboard_cannot_release_new_session(self):
        self.assertTrue(self.desk.end(self.rid)["closed"])
        new_id = self.desk.launch("en")
        self.assertTrue(self.desk.end(self.rid)["closed"])
        self.assertEqual(self.desk.run_id, new_id)
        self.assertEqual(self.runner.store.get(new_id)["status"], "desk_open")
        events = self.runner.store.snapshot(self.rid)["events"]
        self.assertEqual(sum(event["kind"] == "desk_closed" for event in events), 1)

    def test_raman_xyz_uses_registered_offset(self):
        preview = self.cmd("ռամանը տար X100 Y100 Z20 5 մմ/վ արագությամբ", travel_speed_mm_s=2)
        self.assertEqual(preview["phase"], "awaiting", preview)
        self.assertIn("X 51.500, Y 98.000, Z 20.000", str(preview))
        self.assertIn("at 5 mm/s", str(preview))
        completed = self.cmd("approve move", run_id=preview["run_id"])
        self.assertEqual(completed["phase"], "completed")

    def test_until_off_and_other_interface_stop(self):
        run = self.cmd("pump 3 run 20 until off")
        pulse = self.cmd("approve pump 3 run", run_id=run["run_id"])
        self.assertTrue(self.desk.execute(self.rid, "keepalive", {"token": pulse["pump_token"]})["active"])
        with self.assertRaises(ValueError):
            self.desk.end(self.rid)
        self.assertTrue(self.runner.all_off()["acknowledged"])
        self.assertFalse(self.desk.execute(self.rid, "keepalive", {"token": pulse["pump_token"]})["active"])
        self.assertTrue(self.desk.end(self.rid)["closed"])

    def test_archived_slide_to_drop_and_raman_preview(self):
        self.desk.end(self.rid)
        self.rid = self.desk.launch("en", "slide")
        capture = {"capture_id": "slide-test", "setup_id": "paired"}
        self.cmd("begin capture", **capture, image_size=[1920, 1080],
                 camera_ids=["first", "second"], camera_order_verified=True, glass_capture=True)
        self.cmd("finish capture", **capture)
        folder = self.runner.root / "runs" / self.rid / "desk"
        frames = [base64.b64encode((folder / f"{view}.png").read_bytes()).decode()
                  for view in ("first", "second")]
        result = self.cmd("analyze drops frames", **capture, frames=frames)
        self.assertEqual(len(result["glass_outlines"]), 2)
        self.assertEqual([(row["id"], row["status"]) for row in result["drops"]],
                         [(1, "matched"), (2, "matched"), (3, "matched")])
        drop = result["drops"][0]
        for bed, shift, tool in zip(drop["bed_xy_mm"], (48.5, 2), drop["raman_xy_mm"]):
            self.assertAlmostEqual(bed - shift, tool, places=2)
        preview = self.cmd("preview raman head over glass", **capture, drop_id=1,
                           detection_revision=result["detection_revision"])
        self.assertEqual(preview["phase"], "awaiting")
        self.assertEqual(preview["drop_id"], 1)
