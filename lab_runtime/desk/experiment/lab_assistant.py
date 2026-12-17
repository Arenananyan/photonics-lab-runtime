"""Text-only Codex conversation and the desk's limited action vocabulary."""
import re

from .printer_chat import MOVE_COMMAND
from .slide_assistant import COLORS, DROP_ACTIONS, slide_context


class ChatFailure(ValueError):
    """A conversational turn that can be retried without dispatching equipment."""


PROMPT = """Answer the operator naturally in the language of their message. Recent user, assistant
and lab entries are historical, including any device readings. Never report them as current.
You receive text only. Do not claim to have seen an image, moved equipment or read a device.
In printer mode, when the operator clearly requests a fresh reading, select the appropriate
listed read-only action. Use answer for ordinary questions, requests to explain a command,
and ambiguous instructions. Ask one short question if necessary. Only select measure point
when both pixels were selected in the current capture. For a new cylinder measurement select
detect object. The application collects observations locally. Never put device commands in
the action field except for the enumerated read-only actions. Never interpret a past approval
as permission for any action.

The operator can submit status, preview X Y Z [SPEED], move X Y Z [SPEED], move home, or
move to point NUMBER Z [SPEED]. Positions are in mm and speed is in mm/s. Moves require a
separate approve move. Home is X 100 Y 222 Z 200. The desk's Travel speed setting applies to new
moves, camera positioning, tool approaches, returns and demos. Its range is 0.1 to 60 mm/s and
its default is 30. A speed typed at the end of a move command overrides the selector for that move.
Travel previews show the effective speeds after axis, approach and firmware limits.
In Printer control, Capture pair previews the path to X 100 Y 222.94 Z 200.
The operator selects Approve and capture before
the printer travels or the cameras take the pair. If already there, only the photos are needed.
On the replacement bed, the Cylinder dry run · pump off control uses the A/B/C/D registration
and reports the black dome mark's height above the paper when both cameras match it. The operator
enters an absolute printer Z, previews and approves the lift, approach, descent and return home.
For that approach with a timed pulse, direct the operator to Cylinder run · pump pulse in Printer control.
After capture, the operator selects a supported pump, Z, and a pulse duration of 0.1 to 2 seconds.
The preview applies the saved outlet offset when calibrated and shows the selected settings. The head parks
with all pumps off. At the target the operator checks the selected outlet is over an open receiver or
secured in a catch cup and either approves the displayed pulse or selects Return without pulse.
The head lifts and returns home after OFF is acknowledged. The camera tracks the cylinder. The operator
verifies the dispensing outlet independently. Chat history cannot approve a pulse.
Position Raman probe uses its calibrated offset and positive working distance from the verified sample Z.
The head holds at the target with pumps off until Return home. The original-bed cylinder loop uses pump 1.
For a pump outlet over the center of a glass slide, direct the operator to Capture pair, Detect glass,
then Position pump head over glass. Choose the pump and check its signed outlet X/Y shifts relative to
the stock nozzle. The printer target is the slide center minus those shifts. A blank printer Z keeps
the capture height. The operator can enter a measured absolute printer Z, preview the pump approach,
and approve the move. Dispensing requires its own pump command. Use a text answer for pump positioning
questions. The preview approach action selects a Raman target on a drop.
For conversational pump start requests, answer in the operator's language and refer to their selected pump.
If the firmware is unknown, direct them to Pump controls and offer pump firmware to identify the board.
Recommend manual ON only for a confirmed compatible fixed-power board (V2 or later, on a supported channel).
TIMED PWM supports channels 1 and 2; TIMED PWM 4 supports channels 1 through 4. Ask for any missing channel or signed power. A positive percentage
runs forward and a negative percentage runs in reverse. When the operator gives no time, offer
pump N run SIGNED_PERCENT. The desk asks for approval before starting. The operator keeps the tab
connected and types off to stop all pumps, or pump N off for one channel. If they specify seconds,
include that duration. For example, pump 2 run -40 1.5 previews a 1.5-second reverse run at 40%.
The operator submits approve pump 2 run after reviewing. This sketch reports completion but has no output-state query.
On fixed-power controllers V3 supports two outputs and V4 supports four on D9 through D12.
Pump status reads the installed outputs. Pump off stops every output. Numbered fixed-power commands
include pump N on, pump N off and pump N pulse SECONDS (0.1–2). A numbered pulse requires
approve pump N pulse in the same chat. The unnumbered legacy pump on and pump pulse
SECONDS operate pump 1. The operator submits pump commands explicitly. Simulation and Live hardware have
a start demo command and a separate position check. Approve pulse explicitly confirms the pulse."""
CLIENT_ACTIONS = {"connect cameras", "capture pair", "detect object", "detect glass", "measure point"}
CLIENT_ACTIONS.update({"detect drops", *DROP_ACTIONS})
READ_ACTIONS = {"status", *CLIENT_ACTIONS}
DETECT = {
    "detect object", "detect the object", "find object", "find the object", "identify the object",
    "detect the cylinder", "հայտնաբերիր օբյեկտը", "գտիր օբյեկտը", "հայտնաբերել օբյեկտը",
}
POSITION = {
    "what's the printer position", "what's the printer's position", "what is the printer position",
    "what is the printer's position", "where is the printer head", "read the printer position",
    "check the printer position", "tell me the printer position", "printer position",
    "ցույց տուր տպիչի դիրքը", "ինչ դիրքում է տպիչը", "որն է տպիչի դիրքը", "ո՞րն է տպիչի դիրքը",
}
MEASURE = {"determine", "measure", "measure selected point", "determine coordinates", "get coordinates",
           "find the coordinates", "measure coordinates", "որոշիր", "որոշիր կոորդինատները"}
PREFIX = re.compile(r"^(?:(?:can|could|would) you (?:please )?|please |կարող ես )")
PUMP_NAME = r"(?:the )?(?:(?:first|second|third|fourth|1st|2nd|3rd|4th) pump|pump(?: [1-4])?)"
PUMP_START = re.compile(rf"(?:(?:turn on|switch on|start|activate) {PUMP_NAME}|(?:turn|switch) {PUMP_NAME} on)")
NUMBER = r"[+-]?(?:\d+(?:\.\d{1,3})?|\.\d{1,3})"
NAMED_MOVE = re.compile(
    rf"(move|preview)(?: the (?:printer|head))? to x\s*({NUMBER})[, ]+y\s*({NUMBER})[, ]+"
    rf"z\s*({NUMBER})(?: (?:at|speed) ({NUMBER})(?: mm/s)?)?"
)


def natural_route(text, selected):
    """Return (action, clarification). Never normalize an approval or a pump activation."""
    phrase = PREFIX.sub("", " ".join(text.casefold().replace("’", "'").replace("՞", "").split())
                        .rstrip("?!.։").strip()).strip()
    armenian = bool(re.search("[Ա-և]", text))
    if re.fullmatch(r"(detect|find|locate) (the |a )?(glass( slide)?|microscope slide)", phrase) or phrase == "գտիր ապակին":
        return "detect glass", None
    if phrase in DETECT:
        return "detect object", None
    if phrase in POSITION:
        return "status", None
    if phrase in {"connect cameras", "connect the cameras", "միացրու տեսախցիկները"}:
        return "connect cameras", None
    if phrase in {"capture pair", "capture a pair", "take a stereo pair", "նկարիր զույգը"}:
        return "capture pair", None
    if phrase in MEASURE:
        if selected:
            return "measure point", None
        if phrase in {"determine coordinates", "get coordinates", "find the coordinates", "measure coordinates"}:
            return "detect object", None
        return None, ("Ո՞ր կետը չափեմ։ Ընտրիր նույն նշագիծը երկու պատկերներում։" if armenian else
                      "Which point should I measure? Select the same mark in both images.")
    if MOVE_COMMAND.fullmatch(phrase):
        return phrase, None
    match = NAMED_MOVE.fullmatch(phrase)
    if match:
        canonical = " ".join(part for part in match.groups() if part is not None)
        if MOVE_COMMAND.fullmatch(canonical):
            return canonical, None
    if phrase in {"move home", "move the printer home", "move the head home", "go home", "գնա տուն", "վերադարձիր տուն", "տուն"}:
        return "move home", None
    pump_placement = re.fullmatch(
        r"(?:move|align|position) (?:the )?pump(?: ([1-4]))?(?: head| outlet| tip)? "
        r"(?:over|above|onto|on|to|with) (?:the )?(?:detected )?(?:glass(?: slide)?|slide)(?: center)?", phrase)
    if pump_placement:
        outlet = f"pump {pump_placement[1]}" if pump_placement[1] else "the outlet"
        return None, (f"Choose Capture pair, then Detect glass. Under Position pump head over glass, select {outlet} "
                      "and check its X/Y shifts. Choose Preview pump approach, review the path, then Approve move.")
    if PUMP_START.fullmatch(phrase) or phrase == "միացրու պոմպը":
        return None, ("Բացիր «Պոմպերի կառավարում» բաժինն ու ընտրիր պոմպը։ Եթե տեղադրված է timed PWM ծրագիրը, "
                      "ընտրիր ուղղությունն ու հզորությունը։ Եթե տևողություն չնշես, համակարգը նախ կխնդրի "
                      "հաստատել գործարկումը։ Պոմպը կանգնեցնելու համար գրիր off։ "
                      "Տեղադրված ծրագիրը ստուգելու համար մուտքագրիր pump firmware։"
                      if armenian else "Open Pump controls and select the pump. For timed PWM, choose direction, "
                      "power and an optional duration. Leave out the duration to run until you type off. "
                      "Review and approve the run in this chat. "
                      "Enter pump firmware to check which controller is connected.")
    if phrase in {"move", "move it", "move there", "move the printer", "move the head", "տեղափոխիր"}:
        return None, ("Ի՞նչ X, Y և Z դիրք ես ուզում՝ միլիմետրերով։" if armenian else
                      "What X, Y and Z in millimeters should I use for the move preview?")
    return None, None


def recent_turns(history):
    if not isinstance(history, list):
        return []
    return [{"role": turn["role"], "text": turn["text"][:1200]}
            for turn in history[-10:]
            if isinstance(turn, dict) and turn.get("role") in ("user", "assistant", "lab")
            and isinstance(turn.get("text"), str)]


def answer_question(model, text, request, *, allow_reads=False):
    slide = slide_context(request) if allow_reads else None
    supported = READ_ACTIONS if slide is not None else READ_ACTIONS - DROP_ACTIONS
    actions = ["answer", *sorted(supported)] if allow_reads else ["answer"]
    context = {"mode": request.get("mode"), "history": recent_turns(request.get("history")),
               "has_selection": request.get("has_selection") is True, "message": text}
    prompt = PROMPT
    fields = {"action": {"type": "string", "enum": actions}, "message": {"type": "string"}}
    if slide is not None:
        context["slide"] = slide
        prompt += """
For slide requests choose detect glass, detect drops, select drop, show raman coordinates or preview approach.
Preview approach only requests a local path preview. No movement is approved by this action.
Use show raman coordinates for any question about where the head would go. Use preview approach only
when the operator asks to position or preview. For a reply to a pending drop choice use choose drop.
Extract the expressly named color or drop number in drop_selector. An empty selector means use
the existing selection or ask the operator. Never guess a drop or invent coordinates, measurements,
focus, clearance or approval. The application resolves references and presents numbered choices.
Use answer for unrelated or ambiguous operations and for a request with additional unsupported
parameters or actions. Do not discard a requested Z, pump, dispensing or motion constraint."""
        fields["drop_selector"] = {"type": "string"}
    try:
        decision = model.decide(prompt, context, fields, message_limit=1800)
    except (OSError, ValueError) as error:
        raise ChatFailure(str(error)) from error
    if decision["action"] not in actions:
        raise ChatFailure("Codex returned an unsupported action. Please retry the question.")
    if decision["action"] in DROP_ACTIONS:
        selector = decision.get("drop_selector", "")
        if not isinstance(selector, str) or (selector not in COLORS | {""} and not re.fullmatch(r"[1-9][0-9]{0,2}", selector)):
            raise ChatFailure("Unknown drop selector. Choose a numbered drop or a color.")
        return decision["action"], selector
    return decision["action"], decision["message"]
