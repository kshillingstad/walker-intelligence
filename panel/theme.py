"""Base16 colors shared by the assistant, Ask and Understand windows. No GTK dependency."""
import json
import re

from wi import config

# Nord is also the fallback for standalone packages and partial palettes.
NORD = {
    "base00": "#2e3440", "base01": "#3b4252", "base02": "#434c5e", "base03": "#4c566a",
    "base04": "#d8dee9", "base05": "#e5e9f0", "base06": "#eceff4", "base07": "#8fbcbb",
    "base08": "#bf616a", "base09": "#d08770", "base0A": "#ebcb8b", "base0B": "#a3be8c",
    "base0C": "#88c0d0", "base0D": "#5e81ac", "base0E": "#b48ead", "base0F": "#d08770",
}


def load(env=None):
    """Only six-digit hex colors from known keys may reach CSS and Pango markup."""
    colors = NORD.copy()
    try:
        if path := config.path(env):
            path = path.with_name("theme.json")
            if path.is_file() and path.stat().st_size <= 4096:
                data = json.loads(path.read_text())
                if isinstance(data, dict):
                    for key, value in data.items():
                        if key in colors and isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                            colors[key] = value
    except (OSError, ValueError, RecursionError):
        pass
    return colors


COLORS = load()
STYLE = "".join(f"@define-color wi_{key} {value};\n" for key, value in COLORS.items()) + """
window.assistant, .brief, window.wi-bar, .wi-bar .processes {
  font-family: Inter, "Noto Sans", sans-serif;
}
.assistant .mono, .assistant .keycap, .brief .mono, .brief entry.command, .brief .steps, .brief .excerpt,
.wi-bar .count, .wi-bar .processes .meta, .wi-bar .processes .memory {
  font-family: "JetBrainsMono Nerd Font", "JetBrains Mono", monospace;
  font-feature-settings: "tnum";
}
window.assistant, window.brief {
  background: @wi_base00;
  color: @wi_base06;
  font-size: 16px;
}
.assistant popover > contents, .brief popover > contents {
  background: @wi_base01;
  color: @wi_base06;
  border: 1px solid @wi_base03;
  border-radius: 10px;
  padding: 8px;
}
.assistant button, .brief button, .assistant entry, .brief entry {
  background: @wi_base02;
  color: @wi_base06;
  min-height: 24px;
  padding: 5px 12px;
  border: 1px solid transparent;
  border-radius: 8px;
  box-shadow: none;
  text-shadow: none;
  font-size: 14px;
}
.assistant button.flat, .brief button.flat { background: transparent; }
.assistant button:hover, .brief button:hover { background: @wi_base03; }
.assistant button:checked, .brief button:checked { background: @wi_base03; color: @wi_base0C; }
.assistant button:focus-visible, .brief button:focus-visible { outline: 2px solid @wi_base0C; outline-offset: -2px; }
.assistant button.suggested-action, .brief button.primary {
  background: @wi_base0C;
  color: @wi_base00;
  font-weight: bold;
}
.assistant button.suggested-action:hover, .brief button.primary:hover { background: mix(@wi_base0C, @wi_base06, 0.25); }
.assistant button:disabled, .brief button:disabled { opacity: 0.55; }
.assistant selection, .brief selection { background: @wi_base0D; color: @wi_base06; }
"""
