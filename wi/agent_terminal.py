"""An explicit Activity click can reveal a tracked tmux pane, never type into it."""
from pathlib import Path
import subprocess

from wi import desk, tmux
from wi.result import UNAVAILABLE, WiError


def _terminal(clients, windows):
    # A terminal may run tmux directly or through a login shell. Match by
    # ancestry, never by window titles or command lines supplied by a pane.
    visible = {}
    for win in desk.as_list(windows):
        pid, address = win.get("pid"), win.get("address")
        if (type(pid) is int and win.get("mapped") is not False and
                isinstance(address, str) and desk.ADDRESS.fullmatch(address)):
            visible.setdefault(pid, []).append(address)
    for pid in clients:
        for _ in range(8):
            if pid <= 1:
                break
            if pid in visible:
                if len(visible[pid]) == 1:
                    return visible[pid][0]
                break  # A shared terminal process does not identify one window.
            try:
                stat = Path(f"/proc/{pid}/stat").read_bytes()
                pid = int(stat.rsplit(b")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                break
    raise WiError("terminal_unavailable", "Could not identify the terminal attached to this session.",
                  "Select the agent window in tmux.", UNAVAILABLE)


def open_agent(ref, env=None):
    """Focus a verified agent in its own terminal, or attach once if detached."""
    from wi import tmux_agents
    row = tmux_agents.resolve(ref, env)
    clients = tmux.clients(env).get(row["session"], ())
    if clients:
        desktop = desk.Desk(env=env)
        address = _terminal(clients, desktop.json("clients"))

    # A pane can survive an attach, detach or client switch. Recheck both
    # identities before focusing a window or starting a second terminal.
    row = tmux_agents.resolve(ref, env)
    if set(tmux.clients(env).get(row["session"], ())) != set(clients):
        raise WiError("tmux_stale", "The attached terminals changed. Refresh Activity.")
    window = row["session"] + ":" + row["window"]
    target = window + "." + row["pane"]
    if clients:
        tmux._call("select-window", "-t", window, ";", "select-pane", "-t", target, env=env)
        desktop.dispatch("focuswindow", "address:" + address)
        return
    try:
        subprocess.Popen(["alacritty", "-e", "tmux", "-N", "attach-session", "-E", "-t", target],
                         env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        raise WiError("terminal_unavailable", "Could not open Alacritty for the detached session.",
                      "Attach to the session in your terminal.", UNAVAILABLE) from None
