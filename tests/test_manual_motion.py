import unittest

from lab_runtime.manual_motion import parse_manual_motion


class ManualMotionIntentTests(unittest.TestCase):
    def test_raman_speed_with_units(self):
        for text in ("ռամանը տար X100 Y100 Z20 5 մմ/վ արագությամբ",
                     "move Raman to X100 Y100 Z20 at 5 mm/s"):
            self.assertEqual(parse_manual_motion(text), {
                "frame": "raman_absolute", "axes": {"x": 100, "y": 100, "z": 20}, "speed_mm_s": 5})
        for rate in ("0 մմ/վ արագությամբ", "-5 մմ/վ արագությամբ", "5 մմ/րոպե արագությամբ",
                     "5 մմ/վ արագությամբ 10 մմ/վ արագությամբ"):
            self.assertIn("question", parse_manual_motion("ռամանը տար X100 Y100 Z20 " + rate))

    def test_requested_speed(self):
        for text in (
            "Գլխիկը 50 մմ բարձրացրու։ X-ն ու Y-ը թող նույնը 30 արագությամբ։",
            "Գլխիկը 50 մմ բարձրացրու 30 մմ/վ արագությամբ",
            "raise the head by 50 mm at 30 mm/s",
        ):
            self.assertEqual(parse_manual_motion(text), {
                "frame": "relative", "axes": {"z": 50}, "speed_mm_s": 30
            })
        self.assertIn("question", parse_manual_motion("raise the head by 50 mm at 30 mm/min"))

    def test_operator_request_from_hardware_ui(self):
        request = "Գլխիկը 5 մմ բարձրացրու։ X-ն ու Y-ը թող նույնը։ Նախ ցույց տուր ուղին"
        for text in (request, request.replace("։", ":"), request.replace("։", ",")):
            with self.subTest(text=text):
                self.assertEqual(
                    parse_manual_motion(text), {"frame": "relative", "axes": {"z": 5}}
                )

    def test_absolute_and_relative_are_distinct(self):
        for text, frame, axes in (
            ("move 50 50 10", "absolute", {"x": 50, "y": 50, "z": 10}),
            ("Preview a move to X50.5, Y40.25, Z10", "absolute", {"x": 50.5, "y": 40.25, "z": 10}),
            ("Could you please move the head by X1 Y-1?", "relative", {"x": 1, "y": -1}),
            ("Գլխիկը շարժիր դեպի X10 Y20", "absolute", {"x": 10, "y": 20}),
            ("Գլխիկը 1.5 մմ իջեցրու", "relative", {"z": -1.5}),
            ("lift the nozzle by .25 mm, leave X and Y unchanged", "relative", {"z": .25}),
            ("move the head up 5 mm without dispensing", "relative", {"z": 5}),
            ("move X to 8 mm", "absolute", {"x": 8}),
            ("shift x by -5 mm", "relative", {"x": -5}),
            ("relative z -3", "relative", {"z": -3}),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_manual_motion(text), {"frame": frame, "axes": axes})

    def test_unknown_or_conflicting_manual_instructions_need_clarification(self):
        for text in (
            "move the head up",
            "Գլխիկը տեղափոխիր",
            "move the head 5 mm",
            "move XYZ to home",
            "raise the head by 3 cm",
            "move X5.2.1",
            "lower the head by -5 mm",
            "raise the head by 5 mm or 10 mm",
            "move X5 X6",
            "move X5 Yinf",
            "move X1e3",
            "move X+5",
            "jog Z5",
            "move X20. Keep X and Y fixed",
            "move X5. Then move Z10",
            "move X5 if the printer is ready",
            "move z to " + "9" * 320,
        ):
            with self.subTest(text=text):
                self.assertIn("question", parse_manual_motion(text))

    def test_other_goals_remain_with_the_scientist(self):
        for text in (
            "How does the drop dry?",
            "Move to the slide and measure a spectrum.",
            "Raise the temperature by 5 degrees",
            "Գտիր կաթիլի չորանալու ժամանակը",
            "Capture a registered pair",
            "all pumps off",
            "Approve move",
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_manual_motion(text))
