"""Advisory turn indicators for the local agent picker. Never authorize actions."""
from collections import OrderedDict
import os
from pathlib import Path
from threading import Lock

from wi import asks, claude_sessions, tmux


# Codex's default activity title blinks between two "Action Required"
# prefixes. Match inside tmux so project and conversation names stay there.
# A custom title or a disabled spinner may provide no usable indication.
FORMAT = (
    r"#{?#{m/r:^(● )?\[ [!.] \] Action Required( |$),#{pane_title}},waiting,"
    r"#{?#{m/r:^(● )?[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]( |$),#{pane_title}},working,"
    r"#{?pane_title,idle,}}}"
)

# A pane option is arbitrary text. Require the original WI process and
# return literal tokens only, even if the option contains a line separator.
OPENCODE_FORMAT = (
    "#{?#{&&:#{==:#{@wi_agents},1},#{==:#{@wi_launch_pid},#{pane_pid}}},"
    "#{?#{==:#{@wi_agent_state},waiting},waiting,"
    "#{?#{==:#{@wi_agent_state},working},working,"
    "#{?#{==:#{@wi_agent_state},done},done,}}},}"
)

# A fresh idle prompt has no unread result. Remember only observed activity,
# per live pane identity, in this process. No conversation IDs or display text.
_seen = OrderedDict()
_lock = Lock()


def _claude(pid, env):
    """Use the PID registry already checked by the resume picker."""
    base = claude_sessions._root(env)
    if not base or (base / "sessions").is_symlink():
        return None
    try:
        record = claude_sessions._object(base / "sessions" / f"{pid}.json")
        if not record or record.get("pid") != pid:
            return None
        proc = asks.proc_stat(pid)
        if not proc or proc[0] in "ZX" or Path(f"/proc/{pid}").stat().st_uid != os.getuid():
            return None
        if "procStart" in record and str(record["procStart"]) != str(proc[1]):
            return None
        status = record.get("status")
        return "working" if status == "busy" else status
    except (OSError, ValueError, RecursionError):
        return None


def signal(row, env=None):
    """Return working, waiting, done (ready again), or no reliable indication.

    A silent CLI, an unrecognized hint or a bell alone never means done.
    WI-launched OpenCode receives explicit events independent of its title.
    """
    provider, pid, ref = row.get("provider"), row.get("pid"), row.get("ref")
    if not asks.pid_of(pid) or not isinstance(ref, str) or not tmux.REF.fullmatch(ref):
        return None
    if provider == "opencode":
        state = row.get("opencode")
        if row.get("manual") is False and row.get("state") in ("open", "alert") and state in ("waiting", "working", "done"):
            return state
        return None
    if provider not in ("codex", "claude"):
        return None
    phase = None
    if row.get("state") in ("open", "alert"):
        phase = row.get("hint") if provider == "codex" else _claude(pid, os.environ if env is None else env)
    key = (provider, pid, ref)
    with _lock:
        before = _seen.pop(key, None)
        if phase in ("working", "waiting"):
            current = phase
        elif phase == "idle" and before in ("working", "done"):
            current = "done"
        else:
            return None
        _seen[key] = current
        if len(_seen) > 64:
            _seen.popitem(last=False)
        return current
