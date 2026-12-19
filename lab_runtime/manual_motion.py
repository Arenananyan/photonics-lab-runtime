"""Recognize a single operator-requested translation in printer millimetres.

Parsing describes intent only. The device resolves relative coordinates against
its current position and checks the entire route before the operator approves.
"""

import math
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


HOME_XYZ = (100, 222, 200)
ToolName = Literal["nozzle", "pump_1", "pump_2", "pump_3", "pump_4", "raman"]


class ToolTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    tool: ToolName
    x: float = Field(description="Bed X of the tool tip or Raman spot, in mm.")
    y: float = Field(description="Bed Y of the tool tip or Raman spot, in mm.")
    z: float | None = Field(default=None, description="Optional absolute printer Z in mm.")

    def frame(self):
        if self.tool == "nozzle":
            return {"frame": "absolute"}
        if self.tool == "raman":
            return {"frame": "raman_absolute"}
        return {"frame": "pump_absolute", "channel": int(self.tool.removeprefix("pump_"))}

    def motion(self):
        if self.z is None:
            raise ValueError("Specify the absolute printer Z before previewing a tool move.")
        return {**self.frame(), "axes": {"x": self.x, "y": self.y, "z": self.z}}


NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
UNIT = r"(?:mm|millimet(?:er|re)s?|մմ|միլիմետր)"
DISTANCE = rf"({NUMBER})(?:\s*{UNIT})?"
HEAD = r"(?:the\s+)?(?:printer\s+head|printhead|head|nozzle|գլխիկը|գլխիկն|գլխիկ|գլուխը|ծայրափողակը)"
MOVE = r"(?:move|jog|shift|translate|շարժիր|շարժի|շարժեցրու|տեղափոխիր|տեղափոխի)"
UP = r"(?:raise|lift|up|բարձրացրու|բարձրացրեք|վերև|վերեւ)"
DOWN = r"(?:lower|down|իջեցրու|իջեցրեք|ներքև|ներքեւ)"
VERTICAL = rf"(?:{UP}|{DOWN})"
AXIS_VALUE = re.compile(rf"([xyz])\s*=?\s*{DISTANCE}")
RATE_UNIT = r"(?:mm/s|mm/sec|մմ/վրկ|մմ/վ)"
RATE = re.compile(
    rf"(?<!\S)(?:({NUMBER})(?:\s*{RATE_UNIT})?\s+արագությամբ"
    rf"|արագությամբ\s+({NUMBER})(?:\s*{RATE_UNIT})?"
    rf"|at\s+({NUMBER})\s*{RATE_UNIT})(?=$|[\s,։:;.!?])"
)
TRAILING_RATE = re.compile(RATE.pattern + r"\Z")
PUMPS_OFF = re.compile(
    r"\b(?:without dispensing|without (?:using )?(?:the )?pumps?|(?:keep |leave )?(?:the )?pumps? off"
    r"|առանց պոմպ(?:ի|երի)|պոմպերն անջատված)\b"
)
CLAUSE_BREAK = re.compile(r"[։:;!?]|\.(?!\d)|,\s+(?=(?:keep|leave|show|preview|նախ|ցույց|ցուցադրիր|x-ն)\b)")
PREVIEW_ONLY = re.compile(
    r"(?:(?:first\s+)?(?:show|preview)(?: me)? (?:the )?(?:path|route)(?: first)?"
    r"|(?:նախ\s+)?(?:ցույց տուր|ցուցադրիր) (?:շարժման )?ուղին)"
)
FIXED_XY = re.compile(
    r"(?:(?:keep|leave) x (?:and|&) y (?:the same|unchanged|fixed)"
    r"|x(?:-ն)?\s*(?:ու|և|եւ|/)\s*y(?:-ը)? թող նույնը)"
)
# Plans that include analysis or dosing belong to scientific planning.
EXPERIMENT = re.compile(
    r"\b(?:measure\w*|observ\w*|experiment\w*|dispens\w*|pump\w*|spectrum|spectra"
    r"|չափ\w*|դիտարկ\w*|պոմպ\w*|սպեկտր\w*|հետազոտ\w*)\b"
)
QUESTION = {
    "en": "What single move should I preview in millimeters (for example, ‘raise the head by 5 mm’ or ‘move to X50 Y50 Z10’)?",
    "hy": "Ի՞նչ մեկ շարժման ուղի ցույց տամ՝ միլիմետրերով (օրինակ՝ «Գլխիկը 5 մմ բարձրացրու» կամ «Տեղափոխիր X50 Y50 Z10»)։",
}


def _axes(text):
    """Read a complete labeled vector or an XYZ triple. Reject duplicate axes."""
    if re.fullmatch(rf"{NUMBER}\s+{NUMBER}\s+{NUMBER}", text):
        return dict(zip("xyz", map(float, text.split())))
    result = {}
    while match := AXIS_VALUE.match(text):
        axis, value = match.groups()
        if axis in result:
            return None
        result[axis] = float(value)
        text = text[match.end():].lstrip()
        if text.startswith(","):
            text = text[1:].lstrip()
            if not text:
                return None
    return result if result and not text else None


RAMAN_DESTINATION = re.compile(
    r"(?:(?:ռաման(?:ը|ի\s+գլխիկը)?\s+(?:տար|տեղափոխիր|շարժիր)|"
    r"(?:տար|տեղափոխիր|շարժիր)\s+ռաման(?:ը|ի\s+գլխիկը)?)(?:\s+դեպի)?|"
    r"(?:move|position)\s+(?:the\s+)?raman(?:\s+(?:head|spot|probe))?(?:\s+to)?)\s+"
)


def parse_raman_target(text):
    text = " ".join(text.casefold().split()).strip(" .։:!?")
    prefix = RAMAN_DESTINATION.match(text)
    if not prefix:
        return None
    destination = text[prefix.end():]
    if not re.match(r"[xyz+\d.\-]", destination):
        return None
    example = "Ռամանը տար X100 Y100 Z20" if "ռաման" in text else "Move Raman to X100 Y100 Z20"
    return _tool_target(destination, {"frame": "raman_absolute"}, example)


PUMP_DESTINATION = re.compile(
    r"(?:պոմպ\s*#?\s*(\d+)(?:-?[ըն])?\s+(?:տար|տեղափոխիր|շարժիր)(?:\s+դեպի)?|"
    r"(?:տար|տեղափոխիր|շարժիր)\s+պոմպ\s*#?\s*(\d+)(?:-?[ըն])?(?:\s+դեպի)?|"
    r"(?:move|position)\s+(?:the\s+)?pump\s*#?\s*(\d+)(?:\s+(?:outlet|tip|head))?(?:\s+to)?)"
    r"(?=\s|$)"
)


def parse_pump_target(text):
    text = " ".join(text.casefold().split()).strip(" .։:!?")
    prefix = PUMP_DESTINATION.match(text)
    if not prefix:
        return None
    destination = PUMPS_OFF.sub("", text[prefix.end():]).strip(" ,")
    if destination and not re.match(r"[xyz+\d.\-]", destination):
        return None
    channel = next(group for group in prefix.groups() if group is not None)
    if channel not in {"1", "2", "3", "4"}:
        return {"frame": "pump_absolute", "question": "Ընտրիր պոմպ 1–4 և նշիր X, Y, Z։ / Choose pump 1–4 and specify X, Y, Z."}
    example = (f"Պոմպ {channel}-ը տար X100 Y100 Z20" if "պոմպ" in text
               else f"Move pump {channel} to X100 Y100 Z20")
    return _tool_target(destination, {"frame": "pump_absolute", "channel": int(channel)}, example)


def _tool_target(destination, tool, example):
    rate = TRAILING_RATE.search(destination)
    if rate:
        destination = destination[:rate.start()].rstrip(" ,")
    axes = _axes(destination)
    if not axes or set(axes) != set("xyz") or not all(math.isfinite(v) for v in axes.values()):
        question = (f"Նշիր թիրախի X, Y և տպիչի Z-ը մմ-ով, օրինակ՝ «{example}»։"
                    if re.search(r"[ա-ֆ]", example.casefold()) else f"Enter the full XYZ target, for example: {example}.")
        return {**tool, "question": question}
    motion = {**tool, "axes": axes}
    if rate:
        speed = float(next(value for value in rate.groups() if value is not None))
        if not math.isfinite(speed) or speed <= 0:
            question = (f"Նշիր դրական արագություն, օրինակ՝ «{example} 5 մմ/վ արագությամբ»։"
                        if re.search(r"[ա-ֆ]", example.casefold()) else f"Enter a positive speed, for example: {example} at 5 mm/s.")
            return {**tool, "question": question}
        motion["speed_mm_s"] = speed
    return motion


def tool_printer_xyz(target, offset):
    return [target["x"] - offset[0], target["y"] - offset[1], target["z"]]


def _vector(text):
    """Accept explicit 'by'/'to', or the existing absolute 'move X Y Z' notation."""
    verb = re.match(rf"^({MOVE})\s+", text)
    if verb:
        text = text[verb.end():]
    mode = re.match(r"^(by|relative(?:ly)?|to|absolute(?:ly)?|դեպի|հարաբերական|բացարձակ)\s+", text)
    if mode:
        frame = "relative" if mode[1] in {"by", "relative", "relatively", "հարաբերական"} else "absolute"
        text = text[mode.end():]
    else:
        frame = "absolute"
    single = re.fullmatch(rf"([xyz])\s+(by|to)\s*{DISTANCE}", text)
    if single:
        if mode:
            return None
        return {
            "frame": "relative" if single[2] == "by" else "absolute",
            "axes": {single[1]: float(single[3])},
        }
    axes = _axes(text)
    if not mode and ("+" in text or (verb and verb[1] in {"jog", "shift", "translate"})):
        return None
    if axes is None:
        return None
    return {"frame": frame, "axes": axes}


def _vertical(text):
    # Directional verbs use displacement, unless an absolute destination is explicit.
    text = re.sub(rf"^{MOVE}\s+", "", text)
    text = re.sub(r"^z\s+", "", text)
    match = re.fullmatch(rf"({VERTICAL})\s+(?:(by|to)\s+)?(?:z\s*=?\s*)?{DISTANCE}", text)
    if match:
        direction, modifier, amount = match.groups()
    else:
        match = re.fullmatch(rf"{DISTANCE}\s+({VERTICAL})", text)
        if not match:
            return None
        amount, direction = match.groups()
        modifier = None
    amount = float(amount)
    if modifier == "to":
        return {"frame": "absolute", "axes": {"z": amount}}
    if amount <= 0:
        return None
    return {"frame": "relative", "axes": {"z": -amount if re.fullmatch(DOWN, direction) else amount}}


def parse_manual_motion(text, language="en"):
    """Return None for other intents, a motion request, or a clarification question."""
    text = unicodedata.normalize("NFC", text).casefold().replace("−", "-")
    text = " ".join(text.split()).strip(" .։:!?")
    text = re.sub(r"^(?:can|could|would) you\s+", "", text)
    text = re.sub(r"^(?:please|խնդրում եմ)[,՝]?\s+", "", text)
    tool = parse_raman_target(text) or parse_pump_target(text)
    if tool:
        return tool
    text = re.sub(r"^preview (?:a |the )?move to\s+", "move to ", text)
    if text in {"գնա տուն", "վերադարձիր տուն", "տուն", "move home", "go home", "return home", "move the head home"}:
        return {"frame": "absolute", "axes": {"x": 100.0, "y": 222.0, "z": 200.0}, "speed_mm_s": 30.0}
    legacy = re.fullmatch(rf"(?:move|preview) ({NUMBER}) ({NUMBER}) ({NUMBER})(?: ({NUMBER}))?", text)
    if legacy and all(math.isfinite(float(v)) for v in legacy.groups() if v is not None):
        if legacy[4] is None or float(legacy[4]) > 0:
            result = {"frame": "absolute", "axes": dict(zip("xyz", map(float, legacy.groups()[:3])))}
            if legacy[4]:
                result["speed_mm_s"] = float(legacy[4])
            return result
    text = PUMPS_OFF.sub("", text).strip(" ,")
    if EXPERIMENT.search(text):
        return None
    rates = list(RATE.finditer(text))
    if len(rates) == 1:
        text = RATE.sub("", text)
    # Split sentence punctuation, but preserve the decimal point of e.g. 0.5.
    clauses = [s.strip() for s in CLAUSE_BREAK.split(text) if s.strip()]
    if not clauses:
        return None
    command = clauses[0]
    has_head = re.search(rf"\b{HEAD}\b", command)
    if not (
        re.match(rf"^(?:{MOVE}|{VERTICAL}|{HEAD})\b", command)
        or re.match(r"^(?:relative|absolute|հարաբերական|բացարձակ)\s", command)
        or re.match(r"^[xyz]\s+(?:by|to)\s", command)
    ):
        return None
    if not has_head and re.match(rf"^{VERTICAL}\b", command):
        # E.g. "raise the temperature by 5 degrees" is a scientific goal.
        if not re.match(rf"^{VERTICAL}\s+(?:(?:by|to)\s+)?(?:z\b|[-+.0-9])", command):
            return None
    language = "hy" if language == "hy" or re.search(r"[ա-ֆ]", command) else "en"
    question = {"question": QUESTION[language]}
    fixed_xy = False
    for extra in clauses[1:]:
        if FIXED_XY.fullmatch(extra):
            fixed_xy = True
        elif not PREVIEW_ONLY.fullmatch(extra):
            return question

    command = re.sub(rf"\b{HEAD}\b", "", command)
    command = " ".join(command.split())
    # A standalone labeled destination or triple is allowed after a head/verb;
    # preserve any other words so mixed requests cannot be partially interpreted.
    result = _vertical(command) or _vector(command)
    if not result or not all(math.isfinite(v) for v in result["axes"].values()):
        return question
    if fixed_xy and set(result["axes"]) != {"z"}:
        return question
    if rates:
        if len(rates) != 1:
            return question
        speed = float(next(value for value in rates[0].groups() if value is not None))
        if not math.isfinite(speed) or speed <= 0:
            return question
        result["speed_mm_s"] = speed
    return result
