"""Read the offline comparison log as observations. No device or transport dependencies."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from typing import Annotated

from pydantic import Field


_NAME = r"Compare-[0-9]{8}-[0-9]{6}-[0-9]{6}"
CaptureName = Annotated[str, Field(strict=True, pattern=f"^{_NAME}$")]
ReadNumber = Annotated[int, Field(strict=True, ge=1, le=2400)]
_HEADER = (
    "COM2 sends the same offline text every second. No hardware.",
    "LCU replies shown in hex. Repeated bytes use the × symbol.",
)
_MARKER = re.compile(r"COM2 to LCU \| ([0-9]{1,3}) \| OFFLINE-SIMULATION \+ CRLF")
_REPLY = re.compile(r"LCU to COM2 \| ([0-9a-f]{2}(?: [0-9a-f]{2})*)")
_MARK = re.compile(r"MARK \| ([0-9]{1,2}) \| (on|off|slider_up|slider_down) \| (begin|end|cancel)")
_END = re.compile(r"End \| ([0-9]{1,3}) lines \| ([0-9]{1,5}) bytes \| (.+)")
_SIZE_LIMIT = 128 * 1024


@dataclass
class Action:
    kind: str
    begin_ms: int
    before: int
    finish_ms: int | None = None
    through: int | None = None
    cancelled: bool = False


@dataclass(frozen=True)
class Capture:
    reads: tuple[tuple[int, bytes], ...]
    markers: int
    end: str
    marks: tuple[Action, ...] = ()


def _timestamp(stamp):
    try:
        t = datetime.strptime(stamp, "%H:%M:%S.%f")
    except ValueError:
        raise ValueError("Invalid comparison timestamp.") from None
    return ((t.hour * 60 + t.minute) * 60 + t.second) * 1000 + t.microsecond // 1000


def parse(data: bytes) -> Capture:
    """Keep Windows read boundaries and byte order, including split and mixed reads."""
    if len(data) > _SIZE_LIMIT:
        raise ValueError("Comparison log is too large.")
    try:
        rows = data.decode("utf-8").splitlines()
    except UnicodeError:
        raise ValueError("Expected an offline UTF-8 comparison log.") from None
    reads, marks = [], []
    first = previous = None
    markers = total = 0
    end = "missing_footer"
    for i, line in enumerate(rows):
        if footer := _END.fullmatch(line):
            if (i != len(rows) - 1 or int(footer[1]) != markers or int(footer[2]) != total):
                raise ValueError("Comparison footer or byte count does not match.")
            end = "test_complete" if footer[3] == "Test complete" else "stopped"
            break
        if len(line) < 16 or line[12:15] != "   ":
            raise ValueError("Expected timestamped offline comparison rows.")
        stamp = _timestamp(line[:12])
        if first is None:
            first = stamp
        # A known comparison session lasts at most 135 seconds and may cross midnight.
        elapsed = (stamp - first) % 86_400_000
        if elapsed > 140_000 or (previous is not None and elapsed < previous):
            raise ValueError("Invalid ordering or duration in comparison log.")
        previous = elapsed
        body = line[15:]
        if i < len(_HEADER):
            if body != _HEADER[i]:
                raise ValueError("Only the offline virtual COM comparison format is supported.")
        elif marker := _MARKER.fullmatch(body):
            markers += 1
            if markers > 120 or int(marker[1]) != markers:
                raise ValueError("Unexpected marker count or order.")
        elif mark := _MARK.fullmatch(body):
            number, kind, phase = int(mark[1]), mark[2], mark[3]
            pending = marks and marks[-1].through is None
            if phase == "begin":
                if pending or number != len(marks) + 1 or number > 24 or len(reads) < 3:
                    raise ValueError("Invalid start or order of local action marks.")
                marks.append(Action(kind, elapsed, len(reads)))
            else:
                if not pending or number != len(marks) or marks[-1].kind != kind:
                    raise ValueError("Unmatched action mark.")
                marks[-1].through = len(reads)
                marks[-1].finish_ms = elapsed
                marks[-1].cancelled = phase == "cancel"
        elif markers and (reply := _REPLY.fullmatch(body)):
            values = bytes.fromhex(reply[1])
            total += len(values)
            if total > 2400:
                raise ValueError("Too many values for this offline comparison.")
            reads.append((elapsed, values))
        else:
            raise ValueError("Unexpected record in offline comparison.")
    if not reads or len(set(reads[0][1])) != 1:
        raise ValueError("No uniform first reply for a simulation baseline.")
    return Capture(tuple(reads), markers, end, tuple(marks))


def capture_dir(root):
    """Use only the lab's local data folder or the adjacent offline bench checkout."""
    path = Path(root) / "lcu-captures"
    if path.exists() or path.is_symlink():
        return path
    return Path(__file__).resolve().parents[2] / "LCU-Offline" / "captures"


def load_capture(root, capture_id=None):
    """Only fixed-format local IDs. Neither MCP nor the log selects a path or a port."""
    if capture_id is not None and not re.fullmatch(_NAME, capture_id):
        raise ValueError("Use a comparison ID without an extension or path.")
    directory = capture_dir(root)
    try:
        if directory.resolve(strict=True) != directory:
            raise ValueError("A linked capture directory is not supported.")
        if capture_id is None:
            capture_id = max((p.stem for p in directory.glob("Compare-*.txt")
                              if re.fullmatch(_NAME, p.stem)), default=None)
        if capture_id is None:
            raise FileNotFoundError
        path = directory / (capture_id + ".txt")
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("Select an unlinked offline comparison file.")
        with path.open("rb") as stream:
            data = stream.read(_SIZE_LIMIT + 1)
    except FileNotFoundError:
        raise ValueError("No matching offline comparison. Select a saved Compare log in lcu-captures.") from None
    except (OSError, RuntimeError):
        raise ValueError("Cannot read this local comparison.") from None
    return capture_id, parse(data)


def _match_actions(capture, limit, labels, events):
    """Compare stable replies on each side of one marked action, never across the next mark."""
    start = capture.reads[0][0]
    baseline = capture.reads[0][1][0]
    result = []
    for index, mark in enumerate(capture.marks):
        if mark.before >= limit and limit < len(capture.reads):
            break
        item = {"number": index + 1, "kind": mark.kind, "begin_ms": mark.begin_ms - start}
        result.append(item)
        if mark.through is None or mark.through >= limit and limit < len(capture.reads):
            item["status"] = "unfinished"
            continue
        item["finish_ms"] = mark.finish_ms - start
        if mark.cancelled:
            item["status"] = "discarded"
            continue
        end = min(limit, mark.through + 3)
        if index + 1 < len(capture.marks):
            end = min(end, capture.marks[index + 1].before)
        if end - mark.through < 2:
            item["status"] = "insufficient_replies"
            continue
        before = set().union(*(data for _, data in capture.reads[mark.before - 2:mark.before]))
        after = set().union(*(data for _, data in capture.reads[end - 2:end]))
        if len(before) != 1 or len(after) != 1:
            item["status"] = "unstable_replies"
            continue
        a, b = before.pop(), after.pop()
        transitions = [e for e in events if mark.before < e["read"] <= end]
        switches = [e["action"] for e in transitions if e["action"] in ("on", "off")]
        item.update(before_label=labels[a], after_label=labels[b], changes=len(transitions))
        if transitions:
            item["first_change_ms"] = transitions[0]["elapsed_ms"]
        if not transitions:
            item["status"] = "unchanged"
        elif mark.kind in ("on", "off"):
            item["status"] = "consistent" if switches == [mark.kind] else "ambiguous"
        elif switches or baseline in (a, b) or a == b:
            item["status"] = "ambiguous"
        else:
            item["status"] = "consistent" if (b > a) == (mark.kind == "slider_up") else "opposite_direction"
    return result


def simulate(capture: Capture, through_read=None):
    """Drive an isolated two-state model with observed changes, never calibrated power.

    An ON interval closes only on an observed return to baseline. End of input resets
    the model separately, so a stopped capture cannot manufacture a recorded OFF.
    """
    limit = len(capture.reads) if through_read is None else through_read
    if type(limit) is not int or not 1 <= limit <= len(capture.reads):
        raise ValueError(f"Select a read from 1 through {len(capture.reads)}.")
    start, initial = capture.reads[0]
    baseline = previous = initial[0]
    labels = {baseline: "baseline"}
    events, intervals = [], []
    mixed = byte_count = changes = 0
    for index, (stamp, values) in enumerate(capture.reads[:limit], 1):
        elapsed = stamp - start
        mixed += int(len(set(values)) > 1)
        byte_count += len(values)
        for value in values:
            if value == previous:
                continue
            if value == baseline:
                action = "off"
                intervals[-1].update(end_ms=elapsed, end_read=index)
            elif previous == baseline:
                action = "on"
                intervals.append({"start_ms": elapsed, "start_read": index, "end_ms": None, "end_read": None})
            else:
                action = "level_change"
                changes += 1
            # Labels convey equality only. They cannot be converted to percent or sent to the controller.
            label = labels.setdefault(value, f"L{len(labels):02d}")
            events.append({"read": index, "elapsed_ms": elapsed, "action": action, "label": label})
            previous = value
    cutoff = limit < len(capture.reads)
    active = previous != baseline
    return {
        "mode": "simulation", "source": "saved_virtual_com_comparison",
        "hardware_control_available": False, "serial_port_opened": False,
        "commands_sent": 0, "can_request_approval": False, "emission": "unknown", "power_pct": None,
        "assumption": "The first uniform reply models OFF. Other symbols model ON. Labels are in order of "
                      "appearance, not power. Manual marks bracket app actions. No physical feedback.",
        "timing": "Milliseconds from the first Windows read. Changes in the same read share its timestamp.",
        "source_end": capture.end, "source_markers": capture.markers, "source_reads": len(capture.reads),
        "reads": limit, "bytes": byte_count, "mixed_reads": mixed,
        "elapsed_ms": capture.reads[limit - 1][0] - start,
        "on_transitions": len(intervals), "off_transitions": len(intervals) - int(active),
        "distinct_active_symbols": len(labels) - 1, "level_changes_while_on": changes,
        "intervals": intervals, "events": events,
        "marked_actions": _match_actions(capture, limit, labels, events),
        "stop_reason": "read_limit" if cutoff else "end_of_log",
        "simulated_before_reset": "on" if active else "off", "reset_while_on": active,
        "simulated_final_state": "off",
    }


def plot(trace):
    """Plot discrete changes at the observed read times. No interpolation of optical power."""
    import cv2
    import numpy as np

    width, left, right = 1200, 115, 1144
    high, low = 149, 242
    image = np.full((440, width, 3), 255, dtype=np.uint8)
    dark, mid, pale = (56, 45, 21), (104, 94, 75), (235, 230, 222)
    teal, amber = (133, 119, 0), (27, 93, 182)
    font, aa = cv2.FONT_HERSHEY_SIMPLEX, cv2.LINE_AA

    def label(text, x, y, size=.62, color=dark, weight=1, align=0):
        dx = cv2.getTextSize(text, font, size, weight)[0][0]
        cv2.putText(image, text, (round(x - dx * align), y), font, size, color, weight, aa)

    duration = trace["elapsed_ms"]

    def xpos(t):
        return left + round((right - left) * t / max(1, duration))

    label("Virtual COM replay", 39, 49, 1.1, dark, 2)
    label("SIMULATION ONLY", right, 48, .7, amber, 2, 1)
    label(f"{trace['reads']} reads    /    {trace['on_transitions']} ON transitions    /    "
          f"{trace['off_transitions']} OFF transitions    /    {trace['level_changes_while_on']} level changes",
          41, 88, .66, mid)
    label("ON", left - 21, high + 7, .64, teal, 2, 1)
    label("OFF", left - 21, low + 7, .64, mid, 2, 1)
    ticks = 6 if duration >= 600 else 1
    for i in range(ticks + 1 if duration else 1):
        x = xpos(duration * i / ticks)
        cv2.line(image, (x, high - 20), (x, low + 16), pale, 1, aa)
        elapsed = duration * i / ticks / 1000
        label(f"{elapsed:.1f}" if duration >= 600 else f"{elapsed:.3f}", x, low + 46, .54, mid, align=.5)
    label("Seconds since first read", (left + right) // 2, low + 77, .56, mid, align=.5)
    x0 = left
    for window in trace["intervals"]:
        start = xpos(window["start_ms"])
        end = xpos(window["end_ms"] if window["end_ms"] is not None else duration)
        cv2.line(image, (x0, low), (start, low), mid, 3, aa)
        cv2.rectangle(image, (start, high), (end, low), (245, 246, 221), -1)
        cv2.line(image, (start, low), (start, high), teal, 2, aa)
        cv2.line(image, (start, high), (end, high), teal, 4, aa)
        if window["end_ms"] is not None:
            cv2.line(image, (end, high), (end, low), teal, 2, aa)
        x0 = end
    if not trace["reset_while_on"]:
        cv2.line(image, (x0, low), (xpos(duration), low), mid, 3, aa)
    for event in trace["events"]:
        if event["action"] == "level_change":
            cv2.circle(image, (xpos(event["elapsed_ms"]), high), 5, amber, -1, aa)
    cv2.circle(image, (47, 359), 5, amber, -1, aa)
    label("Symbol change while ON. The first reply models OFF. Power and beam state are unknown.",
          65, 365, .59, mid)
    end = "Read limit" if trace["stop_reason"] == "read_limit" else (
        "Incomplete log" if trace["source_end"] != "test_complete" else "Log end")
    last = ("ON at last read. Only the simulator reset to OFF." if trace["reset_while_on"]
            else "OFF in the model at the last read.")
    label(f"{end}   /   {last}", 41, 409, .69, dark, 2)
    ok, png = cv2.imencode(".png", image)
    if not ok:
        raise ValueError("Could not render the simulated comparison.")
    return png.tobytes()
