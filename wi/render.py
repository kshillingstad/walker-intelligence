"""Terminal presentation: colour policy, control-sequence escaping and compact tables."""
import os
import re
import sys
import unicodedata

CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "blue": "34", "cyan": "36"}
# CSI, OSC and other escape sequences, then any remaining C0/C1 control character.
ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-_]?")
# C0 and C1 controls, zero-width characters and bidirectional overrides that could reorder a line.
CONTROLS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u061c\u00ad\u034f\u180e\u115f\u3164\U000e0000-\U000e007f]")


class Style:
    def __init__(self, color=False, width=80):
        self.color, self.width = color, width

    def paint(self, text, *names):
        if not self.color or not text:
            return text
        return "\x1b[" + ";".join(CODES[n] for n in names) + "m" + text + "\x1b[0m"

    def bold(self, text):
        return self.paint(text, "bold")

    def dim(self, text):
        return self.paint(text, "dim")


def style_for(stream=None, env=None):
    """Colour only an interactive terminal. NO_COLOR wins; WI_COLOR=always forces it for tests."""
    stream, env = stream or sys.stdout, os.environ if env is None else env
    width = 80
    try:
        width = os.get_terminal_size(stream.fileno()).columns
    except (OSError, ValueError, AttributeError):
        pass
    if env.get("NO_COLOR"):
        return Style(False, width)
    if env.get("WI_COLOR") == "always":
        return Style(True, width)
    tty = hasattr(stream, "isatty") and stream.isatty()
    return Style(bool(tty) and env.get("TERM", "") != "dumb", width)


def clean(value, single_line=False, *, keep_tabs=False):
    """Make untrusted text safe to print. Never let captured output move the cursor or set a title."""
    text = CONTROLS.sub("", ESCAPES.sub("", str(value)))
    if single_line:
        return " ".join(text.split())
    return text if keep_tabs else text.replace("\t", "    ")


def width(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1
               for c in text)


def pad(text, size, align="left"):
    gap = max(0, size - width(text))
    return " " * gap + text if align == "right" else text + " " * gap


def table(columns, rows, style, gap=3):
    """columns: dicts with key, label and optional align ("left" or "right"). Returns lines."""
    cells = [[clean("" if row.get(c["key"]) is None else row.get(c["key"]), True) for c in columns]
             for row in rows]
    sizes = [max([width(c["label"])] + [width(r[i]) for r in cells]) for i, c in enumerate(columns)]
    spacer = " " * gap

    def line(values, paint=None):
        parts = [pad(v, sizes[i], columns[i].get("align", "left")) for i, v in enumerate(values)]
        text = spacer.join(parts).rstrip()
        return paint(text) if paint else text

    # Headers stay left-aligned so a right-aligned numeric column still reads as a column.
    header = spacer.join(pad(c["label"], sizes[i]) for i, c in enumerate(columns)).rstrip()
    return [style.dim(header)] + [line(r) for r in cells]


def heading(parts, style):
    parts = [clean(p, True) for p in ([parts] if isinstance(parts, str) else parts) if p]
    if not parts:
        return ""
    return style.dim(" · ").join([style.bold(parts[0])] + parts[1:])


def render_result(result, style):
    """Default formatter for the shared tabular result shape described in registry.py."""
    out = [heading(result.get("heading", ""), style)]
    rows = result.get("rows") or []
    if rows and result.get("columns"):
        out += [""] + table(result["columns"], rows, style)
    elif result.get("empty"):
        out += ["", clean(result["empty"])]
    for section in result.get("sections") or []:
        if section.get("rows"):
            out += ["", style.bold(clean(section["title"], True))]
            out += table(section["columns"], section["rows"], style)[0 if section.get("header") else 1:]
    notes = [clean(n) for n in result.get("notes") or []]
    if notes:
        out += [""] + [style.dim(n) for n in notes]
    if snap := result.get("snapshot"):
        out += ["", style.dim(f"Filtered snapshot from {snap['taken']} · ask “refresh” to rerun")]
    return "\n".join(out)
