"""Parse standalone, timed pump requests for the native preview."""

import re


def pump_command(text):
    # A standalone command must specify the entire pulse. Other text stays with the assistant.
    text = text.casefold().strip(" .։!?")
    # A bare power value is meaningful only in the standalone channel/power/time form.
    plain = re.fullmatch(
        r"(?:(?:run|start|միացրու|աշխատացրու)\s+)?(?:the\s+)?"
        r"(?:pump|pomp|պոմպ)\s*#?\s*([1-4])(?:-ը|-ն)?\s+(?:at\s+)?"
        r"([+-]?\d{1,3})(?:\s*(?:%|percent))?\s+(?:for\s+)?"
        r"(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s|վայրկյան(?:ով)?|վրկ|վ)",
        text,
    )
    if plain:
        return dict(channel=int(plain[1]), power_pct=int(plain[2]), seconds=float(plain[3]))
    channel = re.search(r"(?:pump|pomp|պոմպ(?:ը|ն)?)\s*#?\s*([1-4])(?:-ը|-ն)?\b", text)
    power = re.search(r"(?<![\d.])([+-]?\d+)\s*%", text)
    duration = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s|վայրկյան(?:ով)?|վրկ|վ)\b", text)
    if not (channel and power and duration):
        return None
    remainder = text
    for match in sorted([channel, power, duration], key=lambda m: -m.start()):
        remainder = remainder[:match.start()] + " " + remainder[match.end():]
    words = re.findall(r"[\w+-]+", remainder)
    if any(word not in {"run", "start", "turn", "on", "at", "for", "power", "the", "միացրու",
                        "միացրեք", "աշխատացրու", "հզորությամբ", "տոկոսով"} for word in words):
        return None
    return dict(channel=int(channel[1]), power_pct=int(power[1]), seconds=float(duration[1]))


def incomplete_pump_command(text):
    prefix = re.match(
        r"(?:(?:միացրու|աշխատացրու|start|run|turn on)\s+)?(?:the\s+)?"
        r"(?:pump|pomp|պոմպ(?:ը|ն)?)(?=\d|\W|$)\s*#?\s*\d*(?:-ը|-ն)?",
        text,
    )
    if not prefix:
        return False
    # Reserve parameter-only phrases for clarification; scientific goals have other words.
    words = re.findall(r"[^\W\d_]+", text[prefix.end():])
    return all(word in {"at", "on", "for", "power", "percent", "s", "sec", "secs", "second",
                        "seconds", "and", "or", "pump", "pomp", "վ", "վրկ", "վայրկյան",
                        "վայրկյանով", "հզորությամբ", "միացրու"} for word in words)
