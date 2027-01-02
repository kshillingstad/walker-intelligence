"""Attach a local status plugin only to this WI-launched OpenCode TUI."""
import json
import os
from pathlib import Path
import re
import shutil


def configure(env):
    # Inline CLI arrays replace global arrays. Leave custom CLI profiles and
    # legacy migrations alone without reading their contents or rewriting them.
    key = "OPENCODE_CLI_CONFIG_CONTENT"
    if (key in env or "OPENCODE_CONFIG_DIR" in env or not env.get("TMUX")
            or not re.fullmatch(r"%[0-9]+", env.get("TMUX_PANE", ""))):
        return
    base = Path(env.get("XDG_CONFIG_HOME") or Path(env.get("HOME", "")) / ".config")
    if not base.is_absolute():
        return
    try:
        for name in ("cli.json", "cli.jsonc", "tui.json"):
            try:
                (base / "opencode" / name).lstat()
            except FileNotFoundError:
                continue
            return
    except OSError:
        return
    plugin = Path(__file__).with_name("opencode_status")
    tmux = shutil.which("tmux", path=env.get("PATH", ""))
    if tmux and os.path.isabs(tmux) and (plugin / "tui.ts").is_file():
        options = {"pid": os.getpid(), "tmux": tmux}
        env[key] = json.dumps({"plugins": [{"package": str(plugin), "options": options}]})
