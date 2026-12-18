import asyncio
import hashlib
import os
import struct
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from fastmcp import Client

from lab_runtime import avasoft_files
from lab_runtime.api import Service, experiment_server
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.hardware import avasoft
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


class AvaSoftTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / "avasoft"
        self.data.mkdir()
        self.scope = ("Integration time [ms]: 32,5\nAverages: 3\nSpectrometer: AV1234\n"
                      "Wave ; Scope ; Dark ; Reference\n[nm];[counts];[counts];[counts]\n"
                      "810,0;12,5;2,5;50\n811,0;14,5;1,5;51\n")

    def put(self, name, data):
        (self.data / name).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        catalog = avasoft_files.catalog(self.root, "simulation", 100)
        return next(f["file_id"] for f in catalog["files"] if f["name"] == name)

    def load(self, file_id, **kwargs):
        return avasoft_files.read_export(self.root, "simulation", file_id, **kwargs)

    def test_wavelength_scope_dark_and_shift_exports(self):
        fid = self.put("test.trt", self.scope)
        record, columns = self.load(fid, trace="dark_corrected", excitation_nm=785)
        self.assertEqual(record["settings"], {"serial": "AV1234", "integration_ms": 32.5, "averages": 3,
                                              "excitation_nm": 785})
        self.assertEqual(columns["counts"], [10, 13])
        self.assertEqual(record["max_count_sample"]["wavelength_nm"], 811)
        self.assertEqual(record["axis"], "raman_shift_cm_inverse")
        fid = self.put("raman.txt", "Raman shift [cm-1];Scope\n-15;1\n5;2\n")
        record, columns = self.load(fid)
        self.assertNotIn("wavelength_nm", columns)
        with self.assertRaisesRegex(ValueError, "already"):
            self.load(fid, excitation_nm=785)

    def test_known_binary_layout_and_ambiguous_containers(self):
        payload = bytearray(328)
        payload[:6] = b"AVS84\x01"
        payload[14:20] = b"AV1234"
        struct.pack_into("<HHfII", payload, 89, 0, 2, 100.0, 0, 1)
        payload += struct.pack("<12f", 800, 810, 820, 20, 22, 24, 2, 3, 4, 80, 90, 100)
        struct.pack_into("<I", payload, 6, len(payload) - 6)
        fid = self.put("scope.RAW8", bytes(payload))
        record, columns = self.load(fid)
        self.assertEqual(record["settings"]["serial"], "AV1234")
        self.assertEqual(columns["counts"], [20, 22, 24])
        self.assertEqual(columns["wavelength_nm"], [800, 810, 820])
        fid = self.put("raman.rmd8", bytes(payload))
        with self.assertRaisesRegex(ValueError, "axis"):
            self.load(fid)
        record, columns = self.load(fid, axis="raman_shift_cm_inverse", trace="dark_corrected")
        self.assertEqual(columns["counts"], [18, 19, 20])
        for content in (b"AVS84", payload[:-12], b"AVS84\x02" + payload[6:]):
            with self.assertRaises(ValueError):
                self.load(self.put("test.raw8", bytes(content)))

    def test_file_ids_are_read_only_scoped_and_invalidate_after_changes(self):
        (self.data / "note.txt").write_text("unrelated", encoding="utf-8")
        (self.root / "other.trt").write_text(self.scope, encoding="utf-8")
        fid = self.put("scope.trt", self.scope)
        self.assertEqual(avasoft_files.catalog(self.root, "simulation", 10)["total"], 1)
        (self.data / "scope.trt").write_text(self.scope + "\n812;2;3;4\n", encoding="utf-8")
        for value in ("../other.trt", str(self.data / "scope.trt"), fid):
            with self.assertRaisesRegex(ValueError, "File not found"):
                self.load(value)
        for malformed in (self.scope.replace("811,0", "800"), self.scope.replace("12,5", "nan"),
                          self.scope.replace("14,5;1,5;51", "12")):
            with self.assertRaises(ValueError):
                self.load(self.put("broken.txt", malformed))

    def test_mcp_export_browser_reads_scans_without_touching_hardware(self):
        fid = self.put("saved.csv", '"device timestamp","system timestamp","start pixel","stop pixel","scope type",'
                       '"measurement type","number of smoothing pixels","integration time","number of averages",'
                       '"788.1","788.2"\n1,2026,0,1,scope,measurement,0,20,1,0,4\n2,2026,0,1,scope,measurement,0,20,1,12,2\n')
        runner = Runner(self.root, "simulation", DeviceClient("simulation", self.root), ReplayScientist())
        self.addCleanup(runner.close)

        async def check():
            async with Client(experiment_server(Service(runner, mcp_only=True))) as c:
                self.assertEqual((await c.call_tool("list_avasoft_spectra")).data["files"][0]["file_id"], fid)
                first = await c.call_tool("read_avasoft_spectrum", {"file_id": fid, "scan": 1, "include_samples": True})
                self.assertEqual(first.structured_content["samples"]["counts"], [0, 4])
                self.assertEqual(first.structured_content["scans"], 2)
                last = await c.call_tool("read_avasoft_spectrum", {"file_id": fid})
                self.assertEqual(last.structured_content["scan"], 2)
                self.assertTrue(last.structured_content["imported"])
                self.assertNotIn("samples", last.structured_content)
                self.assertEqual([part.type for part in last.content], ["text", "image"])
        with patch.object(runner.devices, "call", side_effect=AssertionError):
            asyncio.run(check())
        self.assertFalse(runner.store.runs())

    def test_native_launch_checks_hash_and_existing_instance(self):
        path = self.data / "avasoft8.exe"
        path.write_bytes(b"mock executable")
        with patch.object(avasoft.sys, "platform", "win32"), patch.object(avasoft, "_running", return_value=False) as running, \
                patch.object(avasoft, "_process", None), patch.object(avasoft.subprocess, "Popen") as launch, \
                patch.dict(os.environ, LAB_AVASOFT8_EXE=str(path), LAB_AVASOFT8_SHA256="0" * 64):
            with self.assertRaisesRegex(ValueError, "Verify"):
                avasoft.open_application("hardware")
            with self.assertRaises(ValueError):
                avasoft.open_application("simulation")
            os.environ["LAB_AVASOFT8_SHA256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertTrue(avasoft.application_status("hardware", detailed=True)["launch_configured"])
            launch.assert_not_called()
            self.assertEqual(avasoft.open_application("hardware")["status"], "launch_requested")
            self.assertEqual(launch.call_args.args[0], [str(path)])
            running.return_value = True
            self.assertEqual(avasoft.open_application("hardware")["status"], "already_running")
            launch.assert_called_once()
