"""Never contact lab hardware. Exercise stereo-independent search, signed replay and supervised evidence."""

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from fastmcp import Client
from mcp_types import ElicitResult, InputRequiredResult
from pydantic import ValidationError

from lab_runtime import raman_sop, spectra
from lab_runtime.api import Service, experiment_server, review_details
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.devices import _project
from lab_runtime.focus_analysis import Reading
from lab_runtime.raman_rehearsal import rehearse
from lab_runtime.raman_search import GlassReference, SearchTarget, decide, plan_next
from lab_runtime.runner import Runner, reserves_equipment
from lab_runtime.science import ReplayScientist

GRID = [9, 9.5, 10, 10.5, 11]
TARGET = {"name":"object", "target_xy":[100, 100], "actual_z_mm":10, "working_distance_mm":9,
          "verified_z_mm": GRID}
DARK = {"role":"dark", "holder":"stage", "working_distance_mm":9}
SETTINGS = {"integration_ms":50, "averages":1, "excitation_nm":785}


def row(z, height, clipped=False):
    axis = np.linspace(100, 2200, 1024)
    y = 20 + height * np.exp(-.5*((axis - 900)/14)**2)
    record = {"settings":{**SETTINGS, "serial":"TEST"}, "spectrum_id":str(z), "mode":"simulation",
              "synthetic":True, "saturated_pixels": int(clipped)}
    return Reading(record, {"counts":y, "raman_shift_cm_inverse":axis, "saturated":[0]*len(y)}, z)


class Search(unittest.TestCase):
    def test_operator_plan_starts_at_selected_power_restarts_and_honors_total_budget(self):
        sim = SimpleNamespace(mode="simulation")
        def search(budget, integration):
            target = SearchTarget(**TARGET, power_plan={"start_pct": 10, "alternatives_pct": [25, 40],
                                                        "max_scans": budget})
            return rehearse(sim, [target], integration, 1)["targets"][0]

        result = search(6, 4)
        self.assertEqual(result["power_source"], "operator_plan")
        self.assertEqual(result["status"], "bracketed_peak")
        self.assertEqual(result["focus_power_pct"], 25)
        self.assertEqual(result["local_focus_z_mm"], 10)
        self.assertEqual([a["simulated_pwm_pct"] for a in result["attempts"]], [10, 25])
        self.assertEqual([a["visits"][0]["z_mm"] for a in result["attempts"]], [10, 10])
        self.assertEqual(result["sample_scans"], 6)
        self.assertEqual(result["simulation_sweep"]["settings"]["laser"]["power_pct"], 25)
        stop = search(5, 4)
        self.assertEqual((stop["status"], stop["sample_scans"]), ("scan_limit", 3))
        self.assertNotIn("simulation_sweep", stop)
        clipped = search(9, 60000)
        self.assertEqual((clipped["status"], clipped["sample_scans"]), ("saturated_series", 1))
        for plan in ({"start_pct": True}, {"start_pct": 9}, {"start_pct": "25"}, {"start_pct": 101},
                     {"start_pct": 25, "alternatives_pct": [25]}, {"start_pct": 25, "max_scans": 2},
                     {"start_pct": 20, "alternatives_pct": [30, 30]}, {"start_pct": 25, "command": "on"}):
            with self.assertRaises(ValidationError):
                SearchTarget(**TARGET, power_plan=plan)
        with self.assertRaises(ValidationError):
            raman_sop.FocusPoint(name="t", target_xy=[100, 100], z_mm=10, lcu_slider=100, requested_power_pct=25)

    def test_boundaries_and_poor_signals(self):
        target = SearchTarget(**TARGET)
        first = [10, 10.5, 9.5]
        for scores, expected in (([50, 100, 30], 11), ([50, 20, 90], 9)):
            d = decide(target, 10, [row(z,h) for z,h in zip(first,scores)])
            self.assertEqual(d["next_z_mm"], expected)
            self.assertIsNone(d["local_focus_z_mm"])
        for values, status in (([90,20,30], "bracketed_peak"), ([20,20,20],"unresolved_tie"),
                               ([1,2,3],"weak_signal"), ([40,60,10,90],"verified_limit")):
            data = [row(z, h) for z,h in zip([*first,11],values)]
            d = decide(target, 10, data)
            self.assertEqual(d["status"], status)
            self.assertIsNone(d["next_z_mm"])
            self.assertEqual(d["local_focus_z_mm"], 10 if status == "bracketed_peak" else None)
        self.assertEqual(decide(target, 10, [row(10, 100, True)])["status"], "saturated_series")
        for values in ([row(7, 100)], [row(10, 20),row(10, 50)], [row(9, 100)]):
            with self.assertRaises(ValueError):
                decide(target, 10, values)

    def test_units_and_voltage_are_never_inferred(self):
        for invalid in ({"actual_z_mm":None}, {"actual_z_mm":"7 to 8 cm"}, {"voltage":1},
                        {"actual_z_mm":7.5}, {"working_distance_mm":7}, {"verified_z_mm":[9,9.001,10]}):
            with self.assertRaises(ValidationError):
                SearchTarget(**{**TARGET, **invalid})
        with self.assertRaises(ValidationError):
            raman_sop.RamanRequest(**DARK, focus_point={"name":"test", "target_xy":[100,100],
                                                        "z_mm":10,"lcu_slider":100})
        with self.assertRaises(ValueError):
            rehearse(SimpleNamespace(mode="hardware"), [SearchTarget(**TARGET)], 50, 1)

    def test_no_cross_power_comparison_or_automatic_saturation_retry(self):
        sim = SimpleNamespace(mode="simulation")
        target = SearchTarget(**TARGET)
        weak = rehearse(sim, [target], .01, 1)["targets"][0]
        self.assertEqual(len(weak["attempts"]), 4)
        self.assertIsNone(weak["local_focus_z_mm"])
        clipped = rehearse(sim, [target], 60000, 1)["targets"][0]
        self.assertEqual(len(clipped["attempts"]), 1)
        self.assertEqual(clipped["status"], "saturated_series")
        self.assertNotIn("simulation_sweep", clipped)


class SearchPipeline(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("serial.Serial", side_effect=AssertionError("serial port")))
        self.enterContext(patch.object(spectra, "collect_spectrum", side_effect=AssertionError("detector")))
        self.devices = DeviceClient("simulation", self.root)
        self.owner = self.devices.owner
        self.runner = Runner(self.root, "simulation", self.devices, ReplayScientist())
        self.addCleanup(self.runner.close)
        self.mcp = experiment_server(Service(self.runner, mcp_only=True))

    def test_three_targets_and_one_exact_signed_replay(self):
        async def exercise():
            async with Client(self.mcp) as client:
                targets = [{**TARGET, "name":name, "target_xy":[x,100]} for name,x in (
                    ("low",80),("middle",100),("high",120))]
                with patch.object(self.devices, "call", side_effect=AssertionError("device call")):
                    rehearsal = await client.call_tool("rehearse_raman_autofocus", {"targets":targets})
                    output = rehearsal.structured_content
                    self.assertEqual(rehearsal.content[-1].type, "image")
                self.assertEqual(self.runner.store.runs(), [])
                self.assertTrue(output["synthetic"])
                self.assertFalse(output["recorded"])
                results = output["targets"]
                self.assertEqual([r["local_focus_z_mm"] for r in results], [9.5,10,10.5])
                self.assertEqual([r["measured_z_mm"][-1] for r in results], [9,9.5,11])
                chosen = results[0]
                preview = (await client.call_tool("preview_raman_focus", {
                    "sweep":chosen["simulation_sweep"], "without_nano":True,
                    "speeds":{"xy_mm_s":10, "z_mm_s":5}})).data
                rid = preview["run_id"]
                run = self.runner.store.get(rid)
                self.assertEqual(run["status"], "awaiting_approval", run.get("question"))
                self.assertEqual([r["tool_target"][2] for r in run["plan"]["routes"] if r["action"]=="move"],
                                 chosen["measured_z_mm"])
                self.assertFalse(self.runner.tick())
                await client.call_tool("approve_revision", {"run_id":rid, "revision":1})
                for _ in range(30):
                    if not self.runner.tick():
                        break
                final = self.runner.store.get(rid)
                self.assertEqual(final["status"], "completed", final.get("question"))
                self.assertEqual(final["report"]["position"], [100,222,200])
                self.assertTrue(all(o["laser_exposure"]["final_state"] == "simulated_off" for o in final["observations"]))
                reply = await client.call_tool("read_raman_focus", {"run_id":rid})
                self.assertEqual(reply.structured_content["targets"][0]["recommended_z_mm"], 9.5)
                self.assertTrue(any(block.type=="image" for block in reply.content))
        asyncio.run(exercise())

    def _pose(self, z, x=100):
        offset, _ = self.owner._raman_offset()
        state = self.owner._state()
        self.owner.printer.state = _project(state, [x-offset[0],100-offset[1],z])

    def _preview(self, setup):
        rid = self.runner.create("supervised",protocol="spectrum",spectrum_settings=SETTINGS,raman=setup)["id"]
        self.runner.tick()
        return self.runner.store.get(rid)

    def _take(self, setup):
        p = self._preview(setup)
        self.assertEqual(p["status"], "awaiting_approval", p.get("question"))
        self.runner.control("approve", p["id"], revision=1, raman_confirmed=True)
        self.runner.tick()
        return self.runner.store.get(p["id"])

    def _sample(self, dark, z, slider=70):
        return {**DARK, "role":"sample", "dark_run_id":dark,
                "focus_point":{"name":"object", "target_xy":[100,100], "z_mm":z,"lcu_slider":slider}}

    def _percent(self, dark, z, power):
        request = self._sample(dark, z)
        request["focus_point"].pop("lcu_slider")
        request["focus_point"]["requested_power_pct"] = power
        return request

    def test_journal_search_restarts_only_after_weak_series_and_never_mixes_levels(self):
        target = SearchTarget(**TARGET, power_plan={"start_pct": 10, "alternatives_pct": [25], "max_scans": 6})
        with patch.dict(SETTINGS, {"integration_ms": 4}):
            dark = self._take(DARK)["id"]
            ids = []
            for i, (power, z) in enumerate([(10, 10), (10, 10.5), (10, 9.5), (25, 10), (25, 10.5), (25, 9.5)]):
                plan = plan_next(self.runner, target, ids)
                self.assertEqual((plan["next_power_pct"], plan["next_z_mm"]), (power, z))
                self.assertEqual(plan["status"], "review_power_change" if i == 3 else "next_measurement")
                self.assertFalse(plan["power_applied"] or plan["can_move"])
                self.assertEqual(plan["remaining_scans"], 6-i)
                setup = self._percent(dark, z, power)
                self.assertEqual(plan["next_focus_point"], setup["focus_point"])
                if i:
                    self.assertEqual(plan["sample_preview"]["raman"], setup)
                self._pose(z)
                run = self._take(setup)
                self.assertEqual(run["status"], "completed", run.get("question"))
                self.assertEqual(run["observations"][0]["simulated_focus_power_pct"], power)
                self.assertNotIn("laser", run["plan"]["settings"])
                ids.append(run["id"])
            out = plan_next(self.runner, target, ids)
            self.assertEqual(out["local_focus_z_mm"], 10)
            self.assertEqual(out["status"], "bracketed_peak")
            self.assertEqual(out["focus_power_pct"], 25)
            self.assertEqual(len(out["analysis"]["points"]), 3)
            self.assertEqual(len(out["attempts"]), 2)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                plan_next(self.runner, target, [ids[0], ids[3]])
            with self.assertRaisesRegex(ValueError, "power plan"):
                plan_next(self.runner, target, [ids[3]])
            with self.assertRaisesRegex(ValueError, "distinct"):
                plan_next(self.runner, target, [ids[0], ids[0]])
            small = SearchTarget(**TARGET, power_plan={"start_pct": 10, "alternatives_pct": [25], "max_scans": 4})
            self.assertEqual(plan_next(self.runner, small, ids[:3])["status"], "scan_limit")

    def test_operator_confirms_actual_percent_and_off_through_mcp(self):
        target = SearchTarget(**TARGET, power_plan={"start_pct": 25})
        state = spectra.instrument_status("simulation")
        self._pose(10)
        prompts = []
        async def confirm(message, *args, **kwargs):
            if message.startswith("Raman focus for"):
                return {"start_pct": 25, "alternatives": "30, 45", "max_scans": 6}
            prompts.append(message)
            if len(prompts) == 3:
                return {"value": True, "observed_power_pct": "25"}
            return {"value": True}

        async def exercise():
            async with Client(self.mcp, elicitation_handler=confirm) as client:
                start = (await client.call_tool("plan_raman_focus", {"target": TARGET})).structured_content
                self.assertEqual(start["power_plan"], {"start_pct": 25, "alternatives_pct": [30, 45], "max_scans": 6})
                self.assertEqual(start["next_focus_point"]["requested_power_pct"], 25)
                self.assertFalse(start["power_applied"])
                dark = self._take(DARK)["id"]
                for observed in (None, 30, 25):
                    run = self._take(self._percent(dark, 10, 25))
                    self.assertIn("Requested relative power 25%", review_details(run)["review"])
                    self.assertTrue(reserves_equipment(run))
                    self.assertNotIn("simulated_focus_power_pct", run["observations"][0])
                    self.assertIsNone(run["plan"]["settings"].get("laser"))
                    with self.assertRaisesRegex(ValueError, "reserved"):
                        self._preview(DARK)
                    args = {"run_id": run["id"], "revision": 1, "illumination": "observed", "end_session": False}
                    if observed == 30:
                        args["observed_power_pct"] = observed
                    closeout = (await client.call_tool("finish_raman_measurement", args)).data["closeout"]
                    self.assertTrue(closeout["operator_reports_emission_off"])
                    self.assertFalse(closeout["power_readback"])
                    self.assertEqual(closeout["power_confirmed"], observed == 25)
                    self.assertEqual(closeout["observed_power_pct"], observed)
                    self.assertFalse(reserves_equipment(self.runner.store.get(run["id"])))
                    if observed != 25:
                        with self.assertRaisesRegex(ValueError, "power confirmation"):
                            plan_next(self.runner, target, [run["id"]])
                    else:
                        result = plan_next(self.runner, target, [run["id"]])
                        self.assertEqual(result["next_z_mm"], 10.5)
                        self.assertEqual(result["next_power_pct"], 25)
                        self.assertFalse(result["power_applied"])
                self.assertEqual(len(prompts), 3)
                self.assertIn("unknown", prompts[0])
                self.assertIn("30%", prompts[1])
                self.assertIn("off now", prompts[2])
        with (patch.object(spectra, "instrument_status", return_value=state),
              patch.object(spectra, "collect_spectrum", side_effect=lambda s, check: spectra._synthetic_scan(s)),
              patch.object(self.owner, "_state", return_value=self.owner.printer.state),
              patch.object(self.owner.laser, "exposure", side_effect=AssertionError("laser")),
              patch.object(self.runner, "mode", "hardware"), patch.object(self.owner, "mode", "hardware")):
            asyncio.run(exercise())

    def test_modern_power_form_is_scoped_to_the_object_and_never_dispatches(self):
        async def check():
            tool = await self.mcp.get_tool("plan_raman_focus")
            ctx = SimpleNamespace(_is_modern_protocol=lambda: True, input_responses={})
            target = SearchTarget(**TARGET)
            req = await tool.fn(target, ctx)
            self.assertIsInstance(req, InputRequiredResult)
            key = next(iter(req.input_requests))
            form = req.input_requests[key].params.requested_schema
            self.assertIn("start_pct", form["required"])
            self.assertNotIn("default", form["properties"]["start_pct"])
            ctx.input_responses = {key: ElicitResult(action="decline")}
            decline = await tool.fn(target, ctx)
            self.assertEqual(decline.structured_content["status"], "operator_power_required")
            self.assertNotIn("next_power_pct", decline.structured_content)
            ctx.input_responses = {key: ElicitResult(action="accept", content={"start_pct": 30})}
            other = await tool.fn(target.model_copy(update={"name": "second"}), ctx)
            self.assertNotIn(key, other.input_requests)
            response = await tool.fn(target, ctx)
            self.assertEqual(response.structured_content["next_power_pct"], 30)
            self.assertEqual(response.structured_content["power_plan"]["alternatives_pct"], [])
            self.assertFalse(self.runner.store.runs())
        with (patch.object(self.runner, "mode", "hardware"),
              patch.object(self.devices, "call", side_effect=AssertionError("unexpected device call"))):
            asyncio.run(check())

    def test_stationary_records_dark_and_settings_binding(self):
        target = SearchTarget(**TARGET)
        dark = self._take(DARK)["id"]
        ids = []
        for z in (10,10.5,9.5):
            reply = plan_next(self.runner, target, ids)
            self.assertEqual(reply["next_z_mm"], z)
            self._pose(z)
            run = self._take(self._sample(dark,z))
            self.assertEqual(run["status"], "completed", run.get("question"))
            self.assertIn("LCU 70", review_details(run)["review"])
            ids.append(run["id"])
        result = plan_next(self.runner, target, ids)
        self.assertEqual(result["local_focus_z_mm"], 10)
        self.assertEqual(result["analysis"]["correction"], "matched_shielded_dark")
        self._pose(11)
        other = self._take(self._sample(dark,11,slider=80))
        with self.assertRaisesRegex(ValueError, "same dark"):
            plan_next(self.runner, target, [*ids,other["id"]])
        with self.assertRaises(ValueError):
            plan_next(self.runner, SearchTarget(**{**TARGET,"name":"other"}), ids)
        data = self.root / run["observations"][0]["corrected"]["csv"]
        data.write_bytes(data.read_bytes() + b"1")
        with self.assertRaisesRegex(ValueError, "journal"):
            plan_next(self.runner, target, ids)

    def test_matched_glass_removes_common_feature_and_rejects_incomplete_data(self):
        target = SearchTarget(**TARGET)
        dark = self._take(DARK)["id"]
        sample_ids, blanks = [], []
        for z in (10, 10.5, 9.5):
            self._pose(z)
            sample_ids.append(self._take(self._sample(dark, z))["id"])
            # This virtual surface has the same spectrum at X60 and X100.
            self._pose(z, 60)
            blank = self._sample(dark, z)
            blank["focus_point"].update(name="glass", target_xy=[60,100])
            blanks.append(self._take(blank)["id"])
        ref = GlassReference(name="glass", target_xy=[60,100], sample_run_ids=blanks)
        full = plan_next(self.runner, target, sample_ids, ref)
        self.assertIsNone(full["local_focus_z_mm"])
        self.assertEqual(full["analysis"]["correction"], "matched_glass")
        with self.assertRaisesRegex(ValueError, "matched glass"):
            plan_next(self.runner, target, sample_ids, ref.model_copy(update={"sample_run_ids":blanks[:2]}))
        with self.assertRaisesRegex(ValueError, "separate"):
            plan_next(self.runner, target, sample_ids, ref.model_copy(update={"target_xy":[100,100]}))

    def test_reject_altered_pose_and_stage_change(self):
        dark = self._take(DARK)["id"]
        self._pose(10)
        run = self._preview(self._sample(dark,10))
        changed = copy.deepcopy(run["plan"])
        changed["laser_pose"]["capture_pose"][2] = 9
        with self.assertRaisesRegex(ValueError, "differs"):
            self.owner._validate(changed)
        self.runner.control("approve", run["id"], revision=1)
        self._pose(10.5)
        with patch.object(spectra,"record",side_effect=AssertionError("scan")) as scan:
            self.runner.tick()
            scan.assert_not_called()
        self.assertEqual(self.runner.store.get(run["id"])["status"], "blocked")

    def test_mocked_hardware_requires_closeout_observation_and_unchanged_session(self):
        status = spectra.instrument_status("simulation")
        self._pose(10)
        state = self.owner.printer.state
        with (patch.object(spectra,"instrument_status",return_value=status),
              patch.object(spectra,"collect_spectrum",side_effect=lambda s, check: spectra._synthetic_scan(s)),
              patch.object(self.owner,"_state",return_value=state),
              patch.object(self.owner.laser,"exposure",side_effect=AssertionError("laser")),
              patch.object(self.runner,"mode","hardware"), patch.object(self.owner,"mode","hardware")):
            target = SearchTarget(**TARGET)
            dark = self._take(DARK)["id"]
            run = self._take(self._sample(dark,10))
            self.assertEqual(run["stage"], "raman_closeout", run.get("question"))
            with self.assertRaises(ValueError):
                plan_next(self.runner, target, [run["id"]])
            sid = run["observations"][0]["spectrum_id"]
            raman_sop.finish(self.runner,run["id"],1,sid,"unknown",False)
            with self.assertRaisesRegex(ValueError, "observed illumination"):
                plan_next(self.runner, target, [run["id"]])
            observed = self._take(self._sample(dark,10))
            raman_sop.finish(self.runner, observed["id"],1, observed["observations"][0]["spectrum_id"],"observed",True)
            self.assertEqual(plan_next(self.runner, target, [observed["id"]])["status"], "session_ended")
