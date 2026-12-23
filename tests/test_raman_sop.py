"""785 nm procedure tests. All instruments are simulated, including hardware-mode approval tests."""

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from lab_runtime import raman_sop, spectra
from lab_runtime.api import Service, experiment_server, review_details
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.runner import Runner, reserves_equipment
from lab_runtime.science import ReplayScientist

DARK = {"role": "dark", "holder": "stage", "working_distance_mm": 9}
SETTINGS = {"integration_ms": 120, "averages": 2, "excitation_nm": 785}
SPEEDS = {"xy_mm_s": 10, "z_mm_s": 5}


def sample(rid):
    return {**DARK, "role": "sample", "dark_run_id": rid}


class RamanProcedure(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.devices = DeviceClient("simulation", self.root)
        self.owner = self.devices.owner
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.mcp = experiment_server(Service(self.runner, mcp_only=True))
        self.enterContext(patch.object(spectra, "collect_spectrum", side_effect=AssertionError("real detector")))

    def preview(self, setup=None, **change):
        run = self.runner.create("Stationary spectrum", protocol="spectrum", raman=setup,
                                 spectrum_settings={**SETTINGS, **change})
        self.assertTrue(self.runner.tick())
        return self.runner.store.get(run["id"])

    def collect(self, setup=None, **change):
        run = self.preview(setup, **change)
        self.runner.control("approve", run["id"], revision=1)
        self.assertTrue(self.runner.tick())
        run = self.runner.store.get(run["id"])
        self.assertEqual(run["status"], "completed", run.get("question"))
        return run

    def test_ordered_guide_is_bilingual_read_only_and_discoverable(self):
        async def check():
            async with Client(self.mcp) as c:
                names = {t.name: t for t in await c.list_tools()}
                self.assertTrue(names["get_raman_sop"].annotations.read_only_hint)
                menu = (await c.call_tool("lab_commands", {"category": "raman", "search": "sop"})).data
                self.assertIn("get_raman_sop", menu["commands"]["raman"])
                guides = [(await c.call_tool("get_raman_sop", {"language": lang})).data for lang in ("en", "hy")]
                for guide in guides:
                    self.assertFalse(guide["hardware_laser_control"])
                    self.assertEqual(guide["lcu"]["usb_loss_behavior"], "last_setting_may_persist")
                    self.assertFalse(guide["lcu"]["beam_off_verified"])
                    self.assertFalse(guide["emission_readback"])
                    self.assertEqual(len(guide["sources"]), 5)
                    self.assertEqual([s["id"] for s in guide["steps"]], [
                        "safety", "connections", "stabilize", "detector", "geometry", "settings",
                        "settle", "dark", "position", "sample", "quality", "save", "shutdown"])
                    self.assertEqual(list(range(1, 14)), [s["number"] for s in guide["steps"]])
                    self.assertTrue(all(s["sources"] and s["instruction"] for s in guide["steps"]))
                    self.assertTrue(all(ref.split()[0] in guide["sources"] for s in guide["steps"] for ref in s["sources"]))
                    for word in ("20–30", "785", "4.5", "TTL", "LCU", "RamanScope", "RMD8", "Laser ON"):
                        self.assertIn(word, str(guide))
                self.assertNotEqual(guides[0]["steps"][0]["instruction"], guides[1]["steps"][0]["instruction"])
        with patch.object(self.devices, "call", side_effect=AssertionError("device probe")):
            asyncio.run(check())
        self.assertEqual(self.runner.store.runs(), [])

    def test_one_preview_per_run_and_matched_subtraction(self):
        async def check():
            async with Client(self.mcp) as c:
                async def read(setup):
                    preview = (await c.call_tool("preview_spectrum", {
                        "integration_ms": 120, "averages": 2, "raman": setup,
                    })).data
                    run = preview["run"]
                    rid = run["id"]
                    self.assertEqual(run["status"], "awaiting_approval")
                    self.assertEqual(run["plan"]["settings"]["excitation_nm"], 785)
                    self.assertEqual(preview["raman_sop"]["order"], raman_sop.ORDER)
                    self.assertEqual(run["observations"], [])
                    self.assertIn("Raman SOP", preview["review"])
                    if setup == DARK:
                        self.assertIn("960 ms", preview["review"])
                    else:
                        self.assertIn(setup["dark_run_id"], preview["review"])
                    await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                    self.assertTrue(self.runner.tick())
                    final = self.runner.store.snapshot(rid)
                    self.assertEqual(final["status"], "completed", final["question"])
                    self.assertEqual(sum(e["kind"] == "raman_sop_review" for e in final["events"]), 1)
                    self.assertFalse(final["raman_review"]["operator_confirmed"])
                    record = await c.call_tool("read_spectrum", {"run_id": rid, "include_samples": True})
                    self.assertEqual(record.content[-1].type, "image")
                    return rid, record.structured_content

                drid, dark = await read(DARK)
                self.assertEqual(dark["dark_check"]["settling_scans"], 3)
                self.assertEqual(len(dark["dark_check"]["settling_captured_at"]), 3)
                rid, corrected = await read(sample(drid))
                self.assertEqual(corrected["trace"], "dark_corrected")
                self.assertEqual(corrected["reference"]["sha256"], dark["sha256"])
                raw = (await c.call_tool("read_spectrum", {"run_id": rid, "trace": "raw",
                                                           "include_samples": True})).structured_content
                self.assertEqual(raw["trace"], "raw")
                self.assertEqual(corrected["raw_sha256"], raw["sha256"])
                self.assertNotEqual(corrected["csv"], raw["csv"])
                self.assertTrue((self.root / raw["csv"]).is_file())
                self.assertEqual(corrected["samples"]["counts"],
                                 [x-y for x,y in zip(raw["samples"]["counts"], dark["samples"]["counts"], strict=True)])
                guide = (await c.call_tool("get_raman_sop", {"run_id": rid})).data
                self.assertEqual(guide["run"]["recorded_spectra"], 1)
                self.assertEqual(guide["run"]["last"]["dark_run_id"], drid)
                peaks = (await c.call_tool("spectrum_peaks", {"run_id": rid, "trace": "dark_corrected"})).data
                self.assertEqual(peaks["trace"], "dark_corrected")
                (self.root / corrected["csv"]).write_bytes(b"changed")
                with self.assertRaises(ToolError):
                    await c.call_tool("read_spectrum", {"run_id": rid})
                self.assertEqual((await c.call_tool("read_spectrum", {"run_id": rid, "trace": "raw"}))
                                 .structured_content["sha256"], raw["sha256"])
        asyncio.run(check())

    def test_bad_reference_or_optics_rejected_before_reserving_equipment(self):
        raw = self.collect()
        with self.assertRaisesRegex(ValueError, "shielded"):
            self.preview(sample(raw["id"]))
        for config in ({**DARK, "working_distance_mm": 10}, {**DARK, "holder": "wrong"},
                       {**DARK, "role": "sample"}, {**DARK, "laser_on": True},
                       {**DARK, "dark_run_id": raw["id"]}, sample("../other")):
            with self.subTest(config=config), self.assertRaises(ValidationError):
                self.preview(config)
        with self.assertRaisesRegex(ValueError, "785"):
            self.preview(DARK, excitation_nm=532)
        dark = self.collect(DARK)
        setup = sample(dark["id"])
        for settings in ({"integration_ms": 121}, {"averages": 1}, {"serial": "other"}):
            with self.subTest(**settings), self.assertRaisesRegex(ValueError, "must match"):
                self.preview(setup, **settings)
        for optics in ({"holder": "cuvette"}, {"working_distance_mm": 4.5}):
            with self.assertRaisesRegex(ValueError, "must match"):
                self.preview({**setup, **optics})
        self.assertFalse(any(reserves_equipment(r) for r in self.runner.store.runs()))

    def test_signed_order_cannot_change_or_bypass_live_ticket(self):
        run = self.preview(DARK)
        plan = run["plan"]
        args = {"plan": plan, "run_id": run["id"], "leg": "stationary", **self.owner.call("permit", {})}
        bad = copy.deepcopy(plan)
        bad["raman_sop"]["order"].reverse()
        with self.assertRaisesRegex(ValueError, "differs"):
            self.owner.call("acquire_spectrum", {**args, "plan": bad})
        with self.assertRaisesRegex(ValueError, "ticket"):
            self.owner.call("acquire_spectrum", args)
        with patch.object(raman_sop, "DIGEST", "new"):
            with self.assertRaisesRegex(ValueError, "procedure changed"):
                self.runner.control("approve", run["id"], revision=1)
        self.runner.control("approve", run["id"], revision=1)
        with self.assertRaisesRegex(ValueError, "ticket"):
            self.owner.call("acquire_spectrum", args)
        with patch.object(raman_sop, "DIGEST", "new"), patch.object(spectra, "record") as scan:
            self.assertTrue(self.runner.tick())
            scan.assert_not_called()
        self.assertEqual(self.runner.store.get(run["id"])["status"], "blocked")

    def test_cuvette_and_reverting_integration_does_not_revive_a_dark(self):
        geometry = {"holder": "cuvette", "working_distance_mm": 4.5}
        dark = self.collect({**DARK, **geometry})
        setup = {**sample(dark["id"]), **geometry}
        self.assertIn("corrected", self.collect(setup)["observations"][0])
        self.collect(integration_ms=250)
        with self.assertRaisesRegex(ValueError, "settings changed"):
            self.preview(setup)
        fresh = self.collect({**DARK, **geometry})
        self.assertIn("corrected", self.collect({**sample(fresh["id"]), **geometry})["observations"][0])

    def test_legacy_record_is_readable_but_never_claimed_as_sop_compliant(self):
        run = self.collect()
        del run["plan"]["raman_sop"]
        del run["raman_review"]
        del run["observations"][0]["raman_role"]
        with self.runner.store.tx():
            self.runner.store.write(run)
        self.assertFalse(raman_sop.progress(run)["tracked"])
        self.assertTrue(spectra.read_record(self.root, run)[1]["counts"])
        with self.assertRaisesRegex(ValueError, "shielded dark"):
            self.preview(sample(run["id"]))

    def test_damaged_dark_blocks_before_approval_and_before_acquisition(self):
        dark = self.collect(DARK)
        path = self.root / dark["observations"][0]["csv"]
        saved = path.read_bytes()
        run = self.preview(sample(dark["id"]))
        path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "journal"):
            self.runner.control("approve", run["id"], revision=1)
        path.write_bytes(saved)
        self.runner.control("approve", run["id"], revision=1)
        path.write_bytes(b"changed again")
        with patch.object(spectra, "record") as scan:
            self.runner.tick()
            scan.assert_not_called()
        self.assertEqual(self.runner.store.get(run["id"])["status"], "blocked")

    def test_saturation_and_axis_changes_do_not_publish_corrections(self):
        original = spectra._synthetic_scan

        def saturated(*args):
            scan = original(*args)
            scan["saturated"][1] = 1
            return scan

        def changed(*args):
            scan = original(*args)
            scan["wavelength_nm"][3] += 0.001
            return scan

        dark = self.collect(DARK)
        for factory, quality in ((saturated, "saturated"), (changed, "uncorrected")):
            with patch.object(spectra, "_synthetic_scan", side_effect=factory):
                rec = self.collect(sample(dark["id"]))["observations"][0]
                self.assertEqual(rec["quality"], quality)
                self.assertNotIn("corrected", rec)
                self.assertTrue((self.root / rec["csv"]).is_file())

        def dark_saturated(*args):
            scan = original(*args)
            if reads.call_count == 4:
                scan["saturated"][0] = 1
            return scan
        with patch.object(spectra, "_synthetic_scan", side_effect=dark_saturated) as reads:
            bad = self.collect(DARK)
        with self.assertRaisesRegex(ValueError, "saturated"):
            self.preview(sample(bad["id"]))

    def test_stop_during_settling_cannot_continue(self):
        original = spectra._synthetic_scan
        run = self.preview(DARK)
        self.runner.control("approve", run["id"], revision=1)

        def stop(*args):
            self.owner.call("stop_spectrum", {})
            return original(*args)

        with patch.object(spectra, "_synthetic_scan", side_effect=stop) as reads:
            self.runner.tick()
            self.assertEqual(reads.call_count, 1)
        failed = self.runner.store.get(run["id"])
        self.assertEqual(failed["status"], "blocked")
        self.assertEqual(failed["uncertain"], "acquire_spectrum")
        self.assertFalse(failed["observations"])

    def test_raw_routes_and_repeats_carry_order_without_affecting_moves(self):
        async def check():
            async with Client(self.mcp) as c:
                p = (await c.call_tool("preview_raman_points", {"targets_xyz": [[80, 50, 10], [90, 50, 10]],
                                                                "settings": SETTINGS, "speeds": SPEEDS})).data
                self.assertEqual(p["raman_sop"]["role"], "raw")
                self.assertIn("emission will remain off", p["review"])
                rid = p["run_id"]
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                for _ in range(20):
                    if not self.runner.tick():
                        break
                final = self.runner.store.get(rid)
                self.assertEqual(final["status"], "completed", final.get("question"))
                self.assertEqual(len(final["observations"]), 2)
                again = (await c.call_tool("preview_repeat", {"run_id": rid, "speeds": SPEEDS})).data
                self.assertIn("Raman SOP", again["review"])
                self.assertNotEqual(again["run_id"], rid)
                self.runner.control("stop", again["run_id"])
                dry = (await c.call_tool("preview_raman_position", {"target_xyz": [90, 50, 10], "speeds": SPEEDS})).data
                self.assertNotIn("raman_sop", dry)
        asyncio.run(check())

    def test_hardware_forms_and_session_end_with_mocked_detector(self):
        # Start with simulated devices. Stub every detector call BEFORE changing the approval mode.
        status = spectra.instrument_status("simulation")
        prompts = []
        async def answer(message, *args, **kwargs):
            prompts.append(message)
            return {"value": len(prompts) not in (1, 4)}

        def mock_scan(settings, check):
            check()
            return spectra._synthetic_scan(settings)

        async def check():
            async with Client(self.mcp, elicitation_handler=answer) as c:
                dark = self.preview(DARK)
                self.assertIn("20–30", review_details(dark)["review"])
                with self.assertRaisesRegex(ValueError, "Raman checks"):
                    self.runner.control("approve", dark["id"], revision=1)
                for expected in ("awaiting_approval", "running"):
                    await c.call_tool("approve_revision", {"run_id": dark["id"], "revision": 1})
                    self.assertEqual(self.runner.store.get(dark["id"])["status"], expected)
                self.assertEqual(len(prompts), 2)
                self.assertIn("ambient light", prompts[0])
                self.runner.tick()
                self.assertEqual(detector.call_count, 4)
                run = self.preview(sample(dark["id"]))
                rid = run["id"]
                await c.call_tool("approve_revision", {"run_id": rid, "revision": 1})
                self.assertIn(dark["id"], prompts[-1])
                self.runner.tick()
                self.assertEqual(detector.call_count, 5)
                pending = self.runner.store.get(rid)
                self.assertTrue(reserves_equipment(pending))
                self.assertEqual(pending["stage"], "raman_closeout", pending.get("question"))
                self.assertTrue(pending["raman_review"]["operator_confirmed"])
                with self.assertRaises(ValueError):
                    self.runner.control("answer", rid, answer="ok")
                with self.assertRaisesRegex(ValueError, "reserved"):
                    self.preview()
                result = await c.call_tool("read_spectrum", {"run_id": rid})
                self.assertEqual(result.structured_content["illumination_during_scan"], "unconfirmed")
                self.assertIsNone(result.structured_content["raman_sop"]["closeout"])
                self.assertIn("off", result.structured_content["raman_sop"]["next"])
                args = {"run_id": rid, "revision": 1, "illumination": "unknown", "end_session": True}
                with self.assertRaises(ToolError):
                    await c.call_tool("finish_raman_measurement", {**args, "revision": 2})
                await c.call_tool("finish_raman_measurement", args)
                self.assertTrue(reserves_equipment(self.runner.store.get(rid)))
                await c.call_tool("finish_raman_measurement", args)
                final = self.runner.store.get(rid)
                self.assertFalse(reserves_equipment(final))
                self.assertTrue(final["raman_closeout"]["end_session"])
                self.assertIn("unconfirmed", final["report"]["summary"])
                result = await c.call_tool("read_spectrum", {"run_id": rid})
                self.assertEqual(result.structured_content["illumination_during_scan"], "unknown")
                with self.assertRaisesRegex(ValueError, "session has ended"):
                    self.preview(sample(dark["id"]))
                self.assertEqual(detector.call_count, 5)
        with (patch.object(spectra, "instrument_status", return_value=status),
              patch.object(spectra, "collect_spectrum", side_effect=mock_scan) as detector,
              patch.object(self.owner, "_state", side_effect=AssertionError("stage")),
              patch.object(self.owner.laser, "exposure", side_effect=AssertionError("laser")),
              patch.object(self.runner, "mode", "hardware"), patch.object(self.owner, "mode", "hardware")):
            asyncio.run(check())

    def test_interrupted_sample_requires_operator_off_before_releasing_motion(self):
        status = spectra.instrument_status("simulation")
        prompts = []

        async def confirm(message, *args, **kwargs):
            prompts.append(message)
            return {"value": len(prompts) % 2 == 0}

        async def check():
            dark = self.preview(DARK)
            self.runner.control("approve", dark["id"], revision=1, raman_confirmed=True)
            self.runner.tick()
            async with Client(self.mcp, elicitation_handler=confirm) as client:
                for fail in (False, True):
                    rid = self.preview(sample(dark["id"]))["id"]
                    self.runner.control("approve", rid, revision=1, raman_confirmed=True)
                    if fail:
                        with patch.object(spectra, "collect_spectrum", side_effect=TimeoutError("timeout")):
                            self.runner.tick()
                    else:
                        self.runner.control("stop", rid)
                    pending = self.runner.store.get(rid)
                    self.assertEqual(pending["uncertain"], "acquire_spectrum")
                    self.assertTrue(reserves_equipment(pending))
                    with self.assertRaisesRegex(ValueError, "emission off"):
                        self.runner.control("reconcile", rid, answer="free text")
                    with self.assertRaisesRegex(ValueError, "emission off"):
                        self.runner.control("reconcile", rid, revision=2, answer="wrong", shutdown_confirmed=True)
                    args = {"run_id": rid, "operator_observation": "Inspected locally"}
                    decline = (await client.call_tool("reconcile_interruption", args)).data
                    self.assertFalse(decline["recorded"])
                    with self.assertRaisesRegex(ValueError, "reserved"):
                        self.preview()
                    await client.call_tool("reconcile_interruption", args)
                    result = self.runner.store.get(rid)
                    self.assertEqual(result["status"], "stopped")
                    self.assertFalse(reserves_equipment(result))
                    self.assertTrue(result["raman_interruption_closeout"]["operator_reports_emission_off"])
                    self.assertFalse(result["raman_interruption_closeout"]["emission_readback"])
                    self.assertEqual(result["observations"], [])
                    self.assertIn(rid, prompts[-1])
                    self.assertIn("off now", prompts[-1])
        with (patch.object(spectra, "instrument_status", return_value=status),
              patch.object(spectra, "collect_spectrum", side_effect=lambda s, _: spectra._synthetic_scan(s)),
              patch.object(self.owner, "_state", side_effect=AssertionError("stage")),
              patch.object(self.owner.laser, "exposure", side_effect=AssertionError("laser")),
              patch.object(self.runner, "mode", "hardware"), patch.object(self.owner, "mode", "hardware")):
            asyncio.run(check())
