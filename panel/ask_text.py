"""Display-free helpers for the Ask panel, importable without GTK."""
import shlex


def plain_copy_text(result):
    return "\n".join(part for part in (result.get("heading", ""), result.get("body", "")) if part)


def commands_text(result):
    return "\n".join(shlex.join(argv) for argv in result.get("commands") or [])


def run_label(effect):
    return "Run (changes the system)" if effect == "change" else "Run"


def is_primary(effect):
    return effect != "change"


def output_text(status, output):
    return (f"Exit status {status}\n" if status else "") + output


class Latest:
    """Sequence guard: only the newest submission may render."""

    def __init__(self):
        self.n = 0

    def next(self):
        self.n += 1
        return self.n

    def current(self, n):
        return n == self.n


PREFIXES = {"image": ("image:", "/image ", "draw "), "agent": ("agent:", "/agent ")}


def parse_mode(text, mode="ask"):
    """Return (mode, text): a leading image:, /image, draw, agent: or /agent switches mode and is stripped."""
    stripped = text.strip()
    for name, prefixes in PREFIXES.items():
        for prefix in prefixes:
            if stripped.lower().startswith(prefix):
                return name, stripped[len(prefix):].strip()
    return mode, stripped


def option_label(key):
    return key.replace("_", " ").replace("-", " ").title()


def meta_line(r, preset_label=None):
    model = preset_label or option_label(r["preset"])
    return f"{model} · {r['width']}×{r['height']} · seed {r['seed']} · {r['seconds']:.1f} s"


def parse_steps(text):
    """WI_ASK_SELFTEST script: 'ask:question,wait,run' becomes [('ask', 'question'), ('wait', ''), ('run', '')]."""
    return [tuple((step.strip().split(":", 1) + [""])[:2]) for step in text.split(",") if step.strip()]


MARKS = {"denied": "  (not permitted)", "error": "  (failed)"}


def step_line(event):
    return "$ " + " ".join(event.get("text", "").split()) + MARKS.get(event.get("status"), "")


def steps_text(events):
    """The command events as one line each; text events carry the answer, not a step."""
    return "\n".join(step_line(e) for e in events if e.get("kind") == "command")


def agent_meta(r):
    n = sum(e.get("kind") == "command" for e in r.get("steps") or [])
    return f"Agent · {r.get('model') or 'unknown model'} · {n} command{'' if n == 1 else 's'} · {round(r.get('seconds') or 0)} s"
