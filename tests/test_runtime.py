import asyncio
import tempfile
import unittest
from pathlib import Path

from fastmcp import Client

from lab_runtime.api import Command, Service, cycle_review_text, experiment_server, summaries
from lab_runtime.device_mcp import DeviceClient
from lab_runtime.runner import Runner
from lab_runtime.science import ReplayScientist


def droplet_settings(*channels):
    return {str(n): {"material": f"Test ink {n}", "power_pct": 20 + n, "seconds": n / 4}
            for n in channels}


class Clock:
    def __init__(self):
        self.now = 1700000000.0

    def __call__(self):
        return self.now


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.clock = Clock()
        self.open()

    def open(self):
        self.r = Runner(
            self.root,
            "simulation",
            DeviceClient("simulation", self.root),
            ReplayScientist(),
            self.clock,
        )

    def tearDown(self):
        self.r.close()
        self.tmp.cleanup()

    def state(self):
        return self.r.store.snapshot(self.rid)

    def create(self, scenario="drying", goal="How does a drop dry?"):
        self.rid = self.r.create(goal, scenario=scenario)["id"]
        self.assertTrue(self.r.tick())
        return self.state()

    def approve(self, scenario="drying"):
        state = self.create(scenario)
        self.assertEqual(state["status"], "awaiting_approval", state.get("question"))
        self.r.control("approve", self.rid, revision=state["revision"])

    def advance(self, until):
        for _ in range(180):
            state = self.state()
            if until(state):
                return state
            self.assertIn(
                state["status"], ("planning", "running"), state.get("question")
            )
            if state["next_due"]:
                self.clock.now = max(self.clock.now, state["next_due"])
            self.assertTrue(self.r.tick())
        self.fail("Experiment did not reach expected step")

    def prepare_cycle(self):
        self.rid = Service(self.r).act(Command(action="four_pump_cycle", language="hy",
                                               droplet_settings=droplet_settings(1, 2, 3, 4),
                                               speeds={"xy_mm_s": 10, "z_mm_s": 5}))["run"]["id"]
        self.r.tick()
        state = self.state()
        self.assertEqual(state["status"], "awaiting_approval", state.get("question"))
        self.assertFalse(self.r.tick())
        return state["plan"]

    def test_four_pump_cycle_one_approval(self):
        plan = self.prepare_cycle()
        routes = plan["routes"]
        self.assertEqual(routes[0]["end"], [100, 222, 200])
        self.assertEqual(routes[1]["end"], [100, 100, 2])
        pulses = [r for r in routes if "dose_after_arrival" in r]
        self.assertEqual([r["end"] for r in pulses], [[143, y, 2] for y in [110, 116, 123, 130]])
        self.assertEqual(routes[-2]["end"], [51.5, 98, 5])
        for route in routes:
            previous = route["start"]
            for point in route["waypoints"]:
                if previous[:2] != point[:2]:
                    self.assertGreaterEqual(min(previous[2], point[2]), 20)
                previous = point
        self.r.control("approve", self.rid, revision=1)
        final = self.advance(lambda state: state["status"] == "completed")
        self.assertEqual(final["report"]["position"], routes[0]["end"])
        self.assertEqual(final["report"]["dispenses"], 4)
        markers = (self.root / "runs" / self.rid).glob("dose-submitted-*")
        import json
        doses = sorted((json.loads(p.read_text())["dose"] for p in markers), key=lambda d: d["channel"])
        self.assertEqual([(d["channel"], d["seconds"], d["power_pct"]) for d in doses],
                         [(i, 2, 100) for i in range(1, 5)])

    def test_offline_cycle_lists_stops_and_requires_new_live_revision(self):
        from unittest.mock import patch
        from lab_runtime.hardware.printer_client import PrinterError

        with patch.object(self.r.devices.owner, "_state", side_effect=PrinterError("Offline")):
            plan = self.prepare_cycle()
        self.assertIn("cyclePrinterOffline", plan["blockers"])
        self.assertNotIn("start", plan["routes"][0])
        with self.assertRaises(ValueError):
            self.r.control("approve", self.rid, revision=1)
        self.r.control("refresh_motion", self.rid)
        self.r.tick()
        self.assertEqual(self.state()["revision"], 2)
        self.assertFalse(self.state()["plan"]["blockers"])
        with self.assertRaises(ValueError):
            self.r.control("approve", self.rid, revision=1)

    def test_cycle_holds_interrupted_dose(self):
        self.prepare_cycle()
        self.r.control("approve", self.rid, revision=1)
        self.advance(lambda state: state["stage"] == "dispense")
        with self.r.store.tx():
            state = self.r.store.get(self.rid)
            state["ticket"] = {"id": "interrupted", "stage": "dispense"}
            self.r.save(state, "step_requested", {})
        self.r.close()
        self.open()
        self.assertEqual(self.state()["uncertain"], "dispense")
        self.assertFalse(self.r.tick())
        with self.assertRaises(ValueError):
            self.r.control("resume", self.rid)

    def test_custom_cycle_from_mcp_one_approval_survives_restart(self):
        steps = [
            {"action": "pump", "channel": 1, "target_xy": [0, 0], "power_pct": 50, "seconds": 5},
            {"action": "pump", "channel": 4, "target_xy": [0, 0], "power_pct": 100, "seconds": 10},
            {"action": "capture"},
        ]

        async def preview():
            async with Client(experiment_server(Service(self.r))) as client:
                result = await client.call_tool("preview_cycle", {"steps": steps, "speeds": {"xy_mm_s": 12, "z_mm_s": 5},
                                                                   "droplet_settings": droplet_settings(1, 4)})
                return result.data["run"]

        run = asyncio.run(preview())
        self.rid = run["id"]
        self.assertEqual(run["status"], "awaiting_approval", run["question"])
        self.assertEqual(run["plan"]["steps"], [*steps, {"action": "home"}])
        self.assertEqual(run["plan"]["speeds"], {"xy_mm_s": 12, "z_mm_s": 5})
        self.assertFalse(run["plan"]["blockers"])
        review = cycle_review_text(run["plan"], "en")
        self.assertIn("1. Pump 1", review)
        self.assertIn("X0 Y0 mm", review)
        self.assertIn("After arrival · 50% · 5 s", review)
        self.assertIn("After arrival · 100% · 10 s", review)
        self.assertIn("3. Capture a stereo pair", review)
        self.assertIn("4. Move to home position", review)
        self.assertFalse(self.r.tick())
        self.assertFalse((self.root / "runs" / self.rid).exists())
        self.r.control("refresh_motion", self.rid)
        self.r.tick()
        with self.assertRaisesRegex(ValueError, "exact revision"):
            self.r.control("approve", self.rid, revision=1)
        self.r.control("approve", self.rid, revision=2)
        self.advance(lambda row: row["cycle_index"] == 1)
        self.r.close()
        self.open()
        run = self.advance(lambda row: row["status"] == "completed")
        self.assertEqual(run["report"]["dispenses"], 2)
        self.assertEqual(run["report"]["position"], [100, 222, 200])
        self.assertEqual(len(run["observations"]), 1)
        self.assertTrue(run["observations"][0]["capture_id"])
        pulses = [e["detail"]["result"]["dose"] for e in run["events"]
                  if e["kind"] == "step_result" and e["detail"]["stage"] == "dispense"]
        self.assertEqual([(d["channel"], d["power_pct"], d["seconds"]) for d in pulses],
                         [(1, 50, 5), (4, 100, 10)])
        self.assertEqual(sum(e["kind"] == "approve" for e in run["events"]), 1)

    def test_custom_cycle_input_errors_do_not_reserve_lab(self):
        from pydantic import ValidationError
        for steps in ([], [{"action": "home", "seconds": 3}], [{"action": "pump", "target_xy": "A"}]):
            with self.subTest(steps=steps), self.assertRaises(ValidationError):
                Command(action="custom_cycle", steps=steps)
        self.assertFalse(self.r.store.runs())

    def test_new_mcp_cycles_each_ask_for_speeds_before_reservation(self):
        from fastmcp.client.elicitation import ElicitResult as ClientReply
        questions = []

        async def ask(message, response_type, params, context):
            self.assertFalse(any(run["status"] not in ("stopped", "completed") for run in self.r.store.runs()))
            questions.append(message)
            if len(questions) == 1:
                return ClientReply(action="decline")
            return {"xy_mm_s": 13, "z_mm_s": 4}

        async def exercise():
            async with Client(experiment_server(Service(self.r)), elicitation_handler=ask) as client:
                args = {"steps": [{"action": "home"}]}
                first = await client.call_tool("preview_cycle", args)
                self.assertTrue(first.data["cancelled"])
                self.assertFalse(self.r.store.runs())
                for _ in range(2):
                    result = await client.call_tool("preview_cycle", args)
                    run = result.data["run"]
                    self.assertEqual(run["plan"]["steps"], args["steps"])
                    self.assertEqual(run["plan"]["speeds"], {"xy_mm_s": 13, "z_mm_s": 4})
                    self.r.control("stop", run["id"])
        asyncio.run(exercise())
        self.assertEqual(len(questions), 3)

    def test_mcp_collects_one_recipe_per_used_pump_again_for_each_experiment(self):
        from fastmcp.client.elicitation import ElicitResult as ClientReply
        steps = [{"action": "droplet", "channel": n, "target_xy": [0, 0]} for n in (4, 1, 4)]
        speeds = {"xy_mm_s": 12, "z_mm_s": 5}
        attempt = 0
        questions = []

        async def ask(message, response_type, params, context):
            self.assertTrue(all(r["status"] == "stopped" for r in self.r.store.runs()))
            if "XY" in message:
                return speeds
            channel = next(n for n in (1, 4) if f"Pump {n} " in message)
            questions.append(channel)
            if channel == 4 and attempt == 0:
                return ClientReply(action="decline")
            return {"material": f"Ink {attempt}/{channel}", "power_pct": 30 * attempt + channel, "seconds": 0.5 * channel}

        async def exercise():
            nonlocal attempt
            server = experiment_server(Service(self.r))
            async with Client(server) as client:
                fallback = (await client.call_tool("preview_cycle", {"steps": steps})).data
                self.assertEqual(fallback["channels"], [1, 4])
                self.assertTrue(fallback["speeds_required"])
                self.assertTrue(fallback["droplet_settings_required"])
            async with Client(server, elicitation_handler=ask) as client:
                first = await client.call_tool("preview_cycle", {"steps": steps})
                self.assertTrue(first.data["cancelled"])
                self.assertFalse(self.r.store.runs())
                for attempt in (1, 2):
                    questions.clear()
                    result = await client.call_tool("preview_cycle", {"steps": steps})
                    self.assertCountEqual(questions, [1, 4])
                    run = result.data["run"]
                    self.assertEqual(run["status"], "awaiting_approval", run["question"])
                    self.assertIsNone(run["approved_revision"])
                    review = cycle_review_text(run["plan"], "en")
                    for route, channel in zip(run["plan"]["routes"], (4, 1, 4)):
                        dose = route["dose_after_arrival"]
                        self.assertEqual((dose["requested_droplets"], dose["material"], dose["power_pct"], dose["seconds"]),
                                         (1, f"Ink {attempt}/{channel}", 30 * attempt + channel, 0.5 * channel))
                        self.assertIn(f"Pump {channel} · one droplet", review)
                        self.assertIn(dose["material"], review)
                    self.r.control("stop", run["id"])
        asyncio.run(exercise())

    def test_participating_channels_across_preview_entry_points(self):
        service = Service(self.r)
        for command, expected in [
            (Command(action="four_pump_cycle", droplet_settings=droplet_settings(2)), [1, 3, 4]),
            (Command(action="chat", message="pump 3 50% 1s"), [3]),
            (Command(action="manual_pump", channel=4, power_pct=100, seconds=2), [4]),
        ]:
            pending = service.act(command)
            self.assertEqual(pending["channels"], expected)
            self.assertTrue(pending["droplet_settings_required"])
        with self.assertRaisesRegex(ValueError, "only for pumps used"):
            service.act(Command(action="custom_cycle", steps=[{"action": "home"}], droplet_settings=droplet_settings(4)))
        message = service.act(Command(action="create", goal="Acquire a Raman spectrum"))
        self.assertEqual(message["unavailable"], "spectrum_acquisition")
        self.assertFalse(self.r.store.runs())

    def test_desktop_instrument_tools(self):
        async def exercise():
            async with Client(experiment_server(Service(self.r))) as client:
                target = {"tool": "pump_4", "x": 0, "y": 0, "z": 5}
                speeds = {"xy_mm_s": 12, "z_mm_s": 5}
                coordinates = (await client.call_tool("calculate_tool_coordinates", target)).data
                self.assertEqual(coordinates["printer_xy_mm"], [43, 30])
                self.assertFalse(self.r.store.runs())
                head = (await client.call_tool("preview_head_move", {**target, "speeds": speeds})).data["run"]
                self.assertEqual(head["status"], "awaiting_approval")
                self.assertEqual(head["plan"]["routes"][0]["end"], [43, 30, 5])
                self.assertIsNone(head["plan"]["dose"])
                self.r.control("stop", head["id"])
                parameters = {"channel": 4, "power_pct": 100, "seconds": 10, "target_xy": [0, 0], "speeds": speeds}
                parameters["droplet_settings"] = droplet_settings(4)
                pulse = (await client.call_tool("preview_pump", parameters)).data["run"]
                self.assertEqual(pulse["status"], "awaiting_approval")
                self.assertEqual([step["action"] for step in pulse["plan"]["steps"]], ["pump", "home"])
                self.r.control("stop", pulse["id"])
                capture = await client.call_tool("capture_camera_pair", {})
                self.assertEqual(sum(block.type == "image" for block in capture.content), 2)
                camera_run = capture.structured_content["run"]
                self.assertEqual(camera_run["status"], "completed")
                self.assertFalse(camera_run["observations"][0]["registered"])
        asyncio.run(exercise())

    def test_standalone_pump_chat_matches_form_and_requires_approval(self):
        service = Service(self.r)
        requests = [
            Command(action="create", goal="Միացրու պոմպ 4-ը 1 վայրկյանով՝ 50% հզորությամբ",
                    droplet_settings=droplet_settings(4)),
            Command(action="manual_pump", channel=4, power_pct=-50, seconds=4.25,
                    droplet_settings=droplet_settings(4)),
        ]
        for command, power, duration in zip(requests, [50, -50], [1, 4.25]):
            self.rid = service.act(command)["run"]["id"]
            self.r.tick()
            plan = self.state()["plan"]
            self.assertEqual(plan["purpose"], "manual_pump")
            self.assertEqual(plan["routes"], [])
            self.assertEqual(plan["dose"]["channel"], 4)
            self.assertEqual(plan["dose"]["power_pct"], power)
            self.assertEqual(plan["dose"]["seconds"], duration)
            self.assertFalse(self.r.tick())
            self.r.control("approve", self.rid, revision=1)
            self.r.tick()
            final = self.state()
            self.assertEqual(final["status"], "completed", final["question"])
            self.assertEqual(final["report"]["dose"], plan["dose"])
            self.assertEqual(final["observations"], [])
            self.assertFalse(self.r.tick())

    def test_pump_shorthand_and_old_unanswered_request(self):
        text = "Run pomp3 100 for 5 seconds"
        service = Service(self.r)
        for cmd in (Command(action="create", goal=text, droplet_settings=droplet_settings(3)),
                    Command(action="chat", message=text, droplet_settings=droplet_settings(3))):
            self.rid = service.act(cmd)["run"]["id"]
            self.r.tick()
            state = self.state()
            self.assertEqual(state["status"], "awaiting_approval")
            dose = state["plan"]["dose"]
            self.assertEqual((dose["channel"], dose["power_pct"], dose["seconds"]), (3, 100, 5))
            self.assertIsNone(state["approved_revision"])
            self.r.control("stop", self.rid)
        with self.assertRaisesRegex(ValueError, "Choose channel"):
            service.act(Command(action="create", goal="run pomp3 for 5 seconds"))
        old = self.r.create(text)
        self.rid = old["id"]
        with self.r.store.tx():
            run = self.r.store.get(self.rid)
            run.update(status="question", question="Use channel 1?")
            self.r.store.write(run)
        self.r.close()
        self.open()
        self.r.tick()
        self.assertEqual(self.state()["plan"]["dose"]["channel"], 3)
        self.assertEqual(self.state()["status"], "awaiting_approval")
        self.assertFalse(self.r.tick())

    def test_delete_chat_persists_and_preserves_experiment_record(self):
        run = self.r.create("move home")
        rid = run["id"]
        with self.r.store.tx():
            self.r.store.event(rid, self.clock(), "conversation", {"operator": "hello"})
        with self.assertRaisesRegex(ValueError, "Finish or stop"):
            self.r.delete_chat(rid)
        self.r.control("stop", rid)
        saved = self.r.store.snapshot(rid)
        self.r.delete_chat(rid)
        self.r.delete_chat(rid)
        self.r.close()
        self.open()
        self.assertNotIn(rid, [r["id"] for r in summaries(self.r)])
        record = self.r.store.snapshot(rid)
        self.assertEqual(record["report"], saved["report"])
        self.assertEqual(record["events"], [e for e in saved["events"] if e["kind"] != "conversation"])
        with self.assertRaisesRegex(ValueError, "deleted"), self.r.store.tx():
            self.r.store.event(rid, self.clock(), "conversation", {"operator": "stale tab"})

    def test_new_inspection_away_from_registered_pose_previews_before_moving(self):
        self.rid = self.r.create("move 110 110 55")["id"]
        self.r.tick()
        self.r.control("approve", self.rid, revision=1)
        self.advance(lambda run: run["status"] == "completed")
        self.rid = Service(self.r).act(Command(action="detect_drops"))["run"]["id"]
        self.r.tick()
        preview = self.state()
        self.assertEqual(preview["status"], "awaiting_approval", preview["question"])
        self.assertIsNone(preview["plan"]["dose"])
        self.assertFalse(preview["observations"])
        self.assertFalse(self.r.tick())
        self.r.control("approve", self.rid, revision=preview["revision"])
        final = self.advance(lambda run: run["status"] == "completed")
        self.assertEqual(len(final["observations"]), 1)
        self.assertFalse(any(e["detail"].get("stage") == "dispense" for e in final["events"]))

    def test_glass_and_drops_reuse_selected_pair(self):
        service = Service(self.r)
        self.rid = service.act(Command(action="chat", message="գտիր ապակին"))["run"]["id"]
        first = self.advance(lambda run: run["status"] == "completed")
        glass = first["observations"][0]
        self.assertTrue(glass["glass_only"])
        self.assertEqual(glass["drops"], [])
        self.assertTrue(all(glass["glass_pixels"]))
        self.rid = service.act(Command(action="detect_drops", run_id=self.rid,
                                       capture_id=glass["capture_id"]))["run"]["id"]
        second = self.advance(lambda run: run["status"] == "completed")
        drops = second["observations"][0]
        self.assertEqual(drops["images"], glass["images"])
        self.assertEqual(drops["frame_times"], glass["frame_times"])
        self.assertEqual([row["status"] for row in drops["drops"]], ["matched"])
        self.assertIsNone(second["approved_revision"])
        self.assertFalse((self.root / "runs" / self.rid / "captures").exists())

    def test_full_simulation_and_persistent_wait(self):
        self.approve()
        before = self.advance(
            lambda s: s["stage"] == "observe" and s["next_due"] > self.clock()
        )
        self.r.close()
        self.open()
        self.assertEqual(self.state()["next_due"], before["next_due"])
        final = self.advance(lambda s: s["status"] == "completed")
        completed = [
            e["detail"]["stage"] for e in final["events"] if e["kind"] == "step_result"
        ]
        self.assertEqual(completed.count("dispense"), 1)
        self.assertTrue(final["report"]["deposition_interval"])
        self.assertTrue(final["report"]["usable_pairs"] >= 3)
        self.assertEqual(final["report"]["mode"], "simulation")
        for obs in final["observations"]:
            for image in obs["images"]:
                self.assertTrue((self.root / image).is_file())
        self.assertEqual(
            final["report"]["observations"], len(final["observations"]) - 1
        )

    def test_adaptation(self):
        model = ReplayScientist()

        def decision(areas):
            return model.decide(
                {
                    "samples": [
                        {"kind": "observation", "footprint_mm2": a} for a in areas
                    ]
                }
            )

        self.assertLess(decision([20, 15])["seconds"], decision([20, 19.8])["seconds"])
        self.assertEqual(decision([12, None])["action"], "observe")
        self.assertEqual(decision([12, None, 12])["action"], "observe")
        self.assertEqual(decision([12, 12, 12])["action"], "finish")

    def test_approval_and_uncertain_recovery(self):
        snap = self.create()
        self.assertEqual(snap["status"], "awaiting_approval", snap.get("question"))
        self.assertFalse(self.r.tick())
        with self.assertRaises(ValueError):
            self.r.control("approve", self.rid, revision=22)
        self.r.control("approve", self.rid, revision=1)
        with self.assertRaises(ValueError):
            self.r.control("approve", self.rid, revision=1)
        self.advance(lambda s: s["stage"] == "dispense")
        with self.r.store.tx():
            row = self.r.store.get(self.rid)
            row["ticket"] = {"id": "simulated-crash-after-command", "stage": "dispense"}
            self.r.store.write(row)
        self.r.close()
        self.open()
        self.assertEqual(self.state()["uncertain"], "dispense")
        self.assertFalse(self.r.tick())
        with self.assertRaises(ValueError):
            self.r.control("resume", self.rid)
        with self.assertRaises(ValueError):
            self.r.control("stop", self.rid)
        self.r.control(
            "reconcile", self.rid, answer="Operator checked the slide and outputs."
        )
        self.assertEqual(self.state()["status"], "stopped")

    def test_intent_questions_and_device_capabilities(self):
        snap = self.create(goal="Investigate this")
        self.assertEqual(snap["status"], "question")
        service = Service(self.r)
        service.act(
            Command(
                action="chat", run_id=self.rid, message="Measure the drop footprint."
            )
        )
        self.r.tick()
        self.assertEqual(
            self.state()["status"], "awaiting_approval", self.state()["question"]
        )
        service.act(Command(action="chat", run_id=self.rid, message="approve"))
        self.assertIsNone(self.state()["approved_revision"])
        service.act(Command(action="stop", run_id=self.rid))
        self.assertEqual(
            self.create(goal="Acquire a Raman spectrum")["status"], "blocked"
        )
        fixture = service.act(Command(action="spectral_fixture"))["run"]
        self.assertEqual(fixture["report"]["mode"], "simulation")
        self.assertIn(
            "synthetic_counts", (self.root / fixture["report"]["artifact"]).read_text()
        )

    def test_mcp_reads_the_same_run(self):
        self.create()

        async def exercise():
            async with Client(experiment_server(Service(self.r))) as mcp:
                result = await mcp.call_tool("inspect_experiment", {"run_id": self.rid})
                self.assertEqual(result.data["run"]["plan"], self.state()["plan"])

        asyncio.run(exercise())

    def test_manual_move_from_goal_and_chat(self):
        service = Service(self.r)
        text = "Գլխիկը 5 մմ բարձրացրու։ X-ն ու Y-ը թող նույնը։ Նախ ցույց տուր ուղին"
        self.rid = service.act(Command(action="create", goal=text))["run"]["id"]
        self.r.tick()
        snap = self.state()
        self.assertEqual(snap["status"], "awaiting_approval", snap["question"])
        self.assertEqual(snap["plan"]["purpose"], "manual_move")
        route, = snap["plan"]["routes"]
        self.assertEqual(route["end"], [*route["start"][:2], route["start"][2] + 5])
        self.assertFalse(self.r.tick())
        self.assertIsNone(snap["plan"]["dose"])
        self.assertFalse(snap["observations"])
        service.act(Command(action="chat", run_id=self.rid, message="lower the head by 3 mm"))
        self.r.tick()
        newer = self.state()
        self.assertEqual(newer["revision"], snap["revision"] + 1)
        with self.assertRaisesRegex(ValueError, "revision"):
            self.r.control("approve", self.rid, revision=snap["revision"])
        self.r.control("approve", self.rid, revision=newer["revision"])
        self.r.tick()
        done = self.state()
        self.assertEqual(done["status"], "completed", done["question"])
        self.assertEqual(done["report"]["position"], [*route["start"][:2], route["start"][2] - 3])
        actions = [e["detail"]["stage"] for e in done["events"] if e["kind"] == "step_requested"]
        self.assertEqual(actions, ["plan", "plan", "manual_move"])

    def test_position_pump_outlets_from_chat_without_dispensing(self):
        from unittest.mock import patch
        owner = self.r.devices.owner
        service = Service(self.r)
        with patch.object(owner, "_dispense", side_effect=AssertionError("Unexpected dispense")) as dispense:
            for channel, end_y in enumerate((110, 116, 123, 130), start=1):
                text = (f"պոմպ {channel}-ը տար X100 Y100 Z20 5 մմ/վ արագությամբ" if channel % 2 else
                        f"Move pump {channel} to X100 Y100 Z20 at 5 mm/s")
                self.rid = service.act(Command(action="chat", message=text))["run"]["id"]
                self.r.tick()
                state = self.state()
                self.assertEqual(state["status"], "awaiting_approval", state["question"])
                plan = state["plan"]
                self.assertIsNone(plan["dose"])
                self.assertEqual(plan["motion"]["channel"], channel)
                route, = plan["routes"]
                self.assertEqual(route["end"], [143, end_y, 20])
                self.assertEqual(set(route["speeds_mm_s"]), {5})
                self.assertFalse(self.r.tick())
                with patch.object(owner, "_outlet_offset", return_value=[-44, -31]):
                    with self.assertRaisesRegex(ValueError, "calibration changed"):
                        owner._validate(plan)
                self.r.control("approve", self.rid, revision=state["revision"])
                self.r.tick()
                self.assertEqual(self.state()["report"]["position"], route["end"])
            dispense.assert_not_called()

    def test_absolute_raman_target_waits_for_approval(self):
        self.rid = Service(self.r).act(Command(action="chat", message="ռամանը տար X100 Y100 Z20 5 մմ/վ արագությամբ"))["run"]["id"]
        self.r.tick()
        state = self.state()
        self.assertEqual(state["status"], "awaiting_approval", state.get("question"))
        plan = state["plan"]
        self.assertEqual(plan["routes"][0]["end"], [51.5, 98, 20])
        self.assertEqual(set(plan["routes"][0]["speeds_mm_s"]), {5})
        self.assertFalse(self.r.tick())
        self.assertIsNone(state["approved_revision"])
        owner = self.r.devices.owner
        from unittest.mock import patch
        with patch.object(owner, "_raman_offset", return_value=([49, 1], "new-calibration")):
            with self.assertRaisesRegex(ValueError, "calibration changed"):
                owner._validate(plan)
        self.r.control("approve", self.rid, revision=state["revision"])
        self.r.tick()
        self.assertEqual(self.state()["report"]["position"], [51.5, 98, 20])

    def test_prepare_mesh_blocked_preview_then_wait_for_new_approval(self):
        device = self.r.devices.owner
        device.printer.state["bed_mesh"] = {
            "profile_name": "default", "mesh_matrix": [[0]], "profiles": {"default": {}}
        }
        run = self.create(goal="raise the head by 5 mm")
        self.assertEqual(run["plan"]["preview_blocker"], "bed_mesh_active")
        with self.assertRaises(ValueError):
            self.r.control("prepare_motion", self.rid, revision=0)
        self.r.control("prepare_motion", self.rid, revision=run["revision"])
        self.r.tick()
        self.r.tick()
        ready = self.state()
        self.assertEqual(ready["status"], "awaiting_approval", ready["question"])
        self.assertTrue(ready["plan"]["motion_enabled"])
        self.assertEqual(ready["revision"], run["revision"] + 1)
        self.assertIsNone(ready["approved_revision"])
        self.assertFalse(device.printer.submitted_scripts)

    def test_resume_legacy_manual_goal_and_require_fresh_approval(self):
        # Equivalent to a blocked, unstarted row created before manual moves existed.
        self.rid = self.r.create("How does a drop dry?")["id"]
        with self.r.store.tx():
            run = self.r.store.get(self.rid)
            run.update(goal="raise the head by 5 mm", status="blocked")
            self.r.store.write(run)
        self.r.control("resume", self.rid)
        self.r.tick()
        self.assertEqual(self.state()["protocol"], "manual_move")
        with self.r.store.tx():
            run = self.r.store.get(self.rid)
            run["plan"]["motion_enabled"] = False
            self.r.store.write(run)
        with self.assertRaisesRegex(ValueError, "preview-only"):
            self.r.control("approve", self.rid, revision=1)
        self.assertIsNone(self.state()["approved_revision"])
        self.r.control("refresh_motion", self.rid)
        self.r.tick()
        self.assertEqual(self.state()["revision"], 2)
        self.assertEqual(self.state()["status"], "awaiting_approval")

    def test_changed_center_requires_separate_inspection_approval(self):
        self.approve("offset")
        self.advance(lambda s: s.get("observed_xy") and s["stage"] == "interpret")
        r = self.state()
        self.assertNotEqual(r["observed_xy"], r["plan"]["target_xy"])
        self.r.control("retarget", self.rid)
        self.r.tick()
        new = self.state()
        self.assertEqual(new["status"], "awaiting_approval", new["question"])
        self.assertIsNone(new["plan"]["dose"])
        self.assertNotEqual(new["plan"]["expected_xy"], new["plan"]["observed_xy"])
        with self.assertRaises(ValueError):
            self.r.control("approve", self.rid, revision=1)
        self.r.control("approve", self.rid, revision=2)
        final = self.advance(lambda s: s["status"] == "completed")
        actions = [
            e["detail"]["stage"] for e in final["events"] if e["kind"] == "step_result"
        ]
        self.assertEqual(actions.count("dispense"), 1)
        self.assertEqual(actions.count("retarget"), 1)

    def test_missing_permit_blocks_before_dispatch_then_can_resume(self):
        from unittest.mock import patch

        self.approve()
        self.advance(lambda r: r["stage"] == "approach")
        with patch.object(
            self.r.devices,
            "call",
            side_effect=ConnectionError("Equipment transport offline"),
        ):
            self.assertTrue(self.r.tick())
        self.assertIsNone(self.state()["uncertain"])
        self.assertEqual(self.state()["status"], "blocked")
        self.r.control("resume", self.rid)
        self.assertEqual(self.state()["stage"], "reference")
        final = self.advance(lambda s: s["status"] == "completed")
        self.assertEqual(final["report"]["mode"], "simulation")

    def test_commissioning_capture_and_pump_off_rehearsal(self):
        service = Service(self.r)
        self.rid = service.act(Command(action="capture_pair"))["run"]["id"]
        pair = self.advance(lambda s: s["status"] == "completed")
        self.assertEqual(len(pair["observations"][0]["images"]), 2)
        self.rid = service.act(Command(action="rehearsal"))["run"]["id"]
        proposed = self.advance(lambda s: s["status"] == "awaiting_approval")
        self.assertIsNone(proposed["plan"]["dose"])
        self.r.control("approve", self.rid, revision=proposed["revision"])
        end = self.advance(lambda s: s["status"] == "completed")
        self.assertEqual(end["report"]["dispenses"], 0)
        actions = [
            e["detail"]["stage"] for e in end["events"] if e["kind"] == "step_requested"
        ]
        self.assertNotIn("dispense", actions)

    def test_fast_stable_and_glare_sequences(self):
        results = {}
        for scenario in ("fast", "stable", "glare"):
            with self.subTest(scenario=scenario):
                self.approve(scenario)
                final = self.advance(lambda s: s["status"] == "completed")
                decisions = [
                    e["detail"]["result"]
                    for e in final["events"]
                    if e["kind"] == "step_result"
                    and e["detail"]["stage"] == "interpret"
                ]
                results[scenario] = [
                    d["seconds"] for d in decisions if d["action"] == "observe"
                ]
                if scenario == "glare":
                    self.assertTrue(
                        any(
                            o["quality"] == "uncertain"
                            and o.get("footprint_mm2") is None
                            for o in final["observations"]
                        )
                    )
                    self.assertLess(
                        final["report"]["usable_pairs"], final["report"]["observations"]
                    )
        self.assertLess(min(results["fast"]), max(results["stable"]))
        self.assertIn(2, results["glare"])

    def test_mcp_hardware_approval_requires_operator_response(self):
        self.create()
        with self.r.store.tx():
            row = self.r.store.get(self.rid)
            row["mode"] = (
                "hardware"  # exercise the approval boundary only, using simulated instruments
            )
            self.r.store.write(row)

        async def verify():
            async def decline(*args):
                return {"value": False, "laser_off": True}

            async def unconfirmed(*args):
                return {"value": True, "laser_off": False}

            async def accept(*args):
                return {"value": True, "laser_off": True}

            for handler, expected in (
                (decline, "awaiting_approval"),
                (unconfirmed, "awaiting_approval"),
                (accept, "running"),
            ):
                async with Client(
                    experiment_server(Service(self.r)), elicitation_handler=handler
                ) as client:
                    await client.call_tool(
                        "approve_revision", {"run_id": self.rid, "revision": 1}
                    )
                    self.assertEqual(self.state()["status"], expected)

        asyncio.run(verify())
