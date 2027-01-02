"""An interactive terminal for a single, exclusively held WI agent window."""
import os
import re
import shutil

from wi import agent_terminal, asks, tmux, tmux_agents
from wi.result import UNAVAILABLE, WiError


def _external():
    return WiError("agent_external", "This agent is in a shared or external terminal. Open it there.")


def _target(ref, env):
    agent_terminal._enabled(env)
    # Resolve the same absolute client for the lookup and the later VTE spawn.
    path = agent_terminal._clean_env(env)["PATH"]
    binary = shutil.which("tmux", path=path)
    if not binary or not os.path.isabs(binary):
        raise WiError("tmux_unavailable", "Could not find tmux.", exit=UNAVAILABLE)
    lookup = {**env, "PATH": path}
    row = tmux_agents.resolve(ref, lookup)
    if row["manual"]:
        raise _external()
    target = row["session"] + ":" + row["window"] + "." + row["pane"]
    return row, target, binary, lookup


def _guard(row, target, attached):
    # Never round-trip option text or a session name into a tmux command.
    # A split window would reveal a different pane. Linked windows can
    # change size and focus in a session outside WI.
    fields = ("#{session_id}:#{window_id}.#{pane_id}:#{" + tmux.PANE_PID + "}:"
              + agent_terminal.SESSION_MATCH + ":#{==:#{@wi_agents},1}:"
              "#{window_panes}:#{window_linked}:#{session_grouped}:#{session_attached}")
    return "#{==:" + fields + f",{target}:{row['pid']}:1:1:1:0:0:{attached}" + "}"


def attach(ref, env):
    """Return one direct tmux client invocation for VTE. The pane stays alive on detach."""
    row, target, binary, lookup = _target(ref, env)
    guard = _guard(row, target, 0)
    response = tmux._call("display-message", "-p", "-t", target,
                          "#{pid} #{session_created} " + guard + " #{socket_path}", env=lookup)
    match = re.fullmatch(rb"([0-9]+) ([0-9]+) ([01]) (/[^\r\n]+)\n", response)
    if not match or match[3] != b"1":
        raise _external()
    server, created, socket = int(match[1]), match[2].decode(), os.fsdecode(match[4])
    stat = asks.proc_stat(server)
    if not stat or not tmux._safe(socket) or ref != tmux_agents._ref(
            row["pane"], tmux._ref(row["session"], server, stat[1], created), row["window"], row["pid"]):
        raise WiError("tmux_stale", "The agent changed. Refresh the list.")

    # VTE spawns asynchronously. Recheck the server, pane and exclusive access
    # inside tmux at the actual attach. With -F the condition is a tmux format,
    # never a shell command. -N prevents creating a server, -E leaves the
    # existing session environment intact.
    guard = "#{==:#{pid}:#{session_created}:" + guard + f",{server}:{created}:1" + "}"
    argv = [binary, "-N", "-u", "-S", socket, "if-shell", "-F", "-t", target, guard,
            f"attach-session -E -t '{target}'", "display-message -p 'Agent changed or opened elsewhere.'"]
    child = {k: lookup[k] for k in ("HOME", "PATH", "LANG", "LC_CTYPE", "LC_ALL", "TERMINFO",
                                   "TERMINFO_DIRS", "XDG_RUNTIME_DIR", "TMUX_TMPDIR") if k in lookup}
    child.update(TERM="xterm-256color", COLORTERM="truecolor")
    return argv, child


def showing(ref, client_pid, env):
    """Stop displaying a client if a tmux action changed its target or shared its session."""
    if type(client_pid) is not int or client_pid <= 1:
        return False
    try:
        row, target, _, lookup = _target(ref, env)
        clients = tmux._call("list-clients", "-F", "#{client_pid} " + _guard(row, target, 1), env=lookup)
        return f"{client_pid} 1".encode() in clients.splitlines()
    except (OSError, WiError):
        return False
