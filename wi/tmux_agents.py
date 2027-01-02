"""Read-only activity for local tmux coding CLIs, including manually opened ones.

Activity never captures a pane, reads a prompt or writes to an agent.
Terminal signals are advisory. An open TUI may be waiting or working.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import time

from wi import asks, config, tmux
from wi.result import WiError

NAMES = {"opencode": "OpenCode", "codex": "Codex", "claude": "Claude Code"}
FILE = "tmux-agents.json"
LIMIT = 32
RECENT = 15 * 60
_FIELDS = ("pid", "session_id", "session_created", "window_id", "window_index", "pane_id", tmux.PANE_PID,
           "window_bell_flag", "pane_dead", "pane_dead_status", "pane_dead_time")
_FORMAT = "\t".join("#{" + name + "}" for name in _FIELDS)


def identify(command):
    """Label direct invocations only. Never expand shell syntax or save the command."""
    match = re.match(r"^\s*(?:exec\s+)?(?:/[a-zA-Z0-9_./+-]*/)?(codex|claude|opencode)(?=\s|$)", command)
    if not match:
        return None
    # A shell command list or pipeline can outlive the CLI. Accept ordinary
    # arguments, quoted text and escapes, leaving compound jobs as builds.
    if not re.fullmatch(r"""(?:[^;&|()<>\r\n'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")*""", command[match.end():]):
        return None
    return match[1]


def _saved(base):
    from wi.bar_processes import _record
    data = _record(base / FILE)
    if not isinstance(data, dict):
        return {}
    return {key: value for key, value in data.items() if tmux.REF.fullmatch(key)
            and isinstance(value, str) and value in NAMES}


def _ref(pane, session_ref, window, pid):
    # A CLI may change directory after startup. Keep the server, session and
    # process binding, but never use this reference to authorize a new command.
    return tmux._ref(pane, "activity", session_ref, window, pid)


def _foreground(pid):
    """Bind manual entries to the foreground job, not the shell that survives it.

    Linux stat has the terminal foreground process group (tpgid). Only inspect
    its leader on that same terminal. No process-tree scan, argv or pane text.
    """
    try:
        shell = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
        fg = int(shell[5])
        if fg <= 1 or shell[4] == b"0":
            return None
        proc = Path(f"/proc/{fg}")
        if proc.stat().st_uid != os.getuid():
            return None
        raw = (proc / "stat").read_bytes()
        comm, rest = raw.rsplit(b")", 1)
        fields = rest.split()
        if (fields[0] in (b"Z", b"X", b"T", b"t") or fields[2] != shell[5]
                or fields[3:6] != shell[3:6]):
            return None
        binary = (proc / "exe").readlink().name
        if binary.startswith(".") and binary.endswith("-wrapped"):
            binary = binary[1:-len("-wrapped")]
        if binary in ("node", "bun"):
            binary = comm.partition(b"(")[2].decode("ascii", "replace")
        if binary in NAMES:
            return binary, fg, int(fields[19])
    except (OSError, IndexError, ValueError):
        pass
    return None


def track(row, provider, env=None):
    base = asks.folder(env, create=True)
    if not base or provider not in NAMES:
        return
    ref = _ref(row["pane"], row["session_ref"], row["window"], row["pid"])
    try:
        lock = os.open(base / "tmux-builds.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            records = _saved(base)
            records[ref] = provider
            asks.write(base / FILE, json.dumps(dict(list(records.items())[-LIMIT:])))
        finally:
            os.close(lock)
    except OSError:
        pass  # Don't ask the user to repeat a command which has already started.


def _rows(env, *, signals=False):
    cfg = config.managed(env)
    if not cfg["tmux_enabled"] or config.paused(cfg):
        return
    base = asks.folder(env)
    records = _saved(base) if base else {}
    discover = cfg["tmux_discover_agents"]
    if not (records or discover):
        return
    fmt = _FORMAT
    if signals:
        from wi import agent_signals
        fmt += "\t" + agent_signals.FORMAT + "\t" + agent_signals.OPENCODE_FORMAT
    raw = tmux._call("list-panes", "-a", "-F", fmt, env=env, missing_ok=True, timeout=0.35)
    servers = {}
    panes = {}
    for line in raw.decode("ascii", "replace").splitlines():
        fields = line.split("\t")
        opencode = fields.pop() if signals and len(fields) == len(_FIELDS) + 2 else ""
        hint = fields.pop() if signals and len(fields) == len(_FIELDS) + 1 else ""
        if len(fields) != len(_FIELDS):
            continue
        server, session, created, window, index, pane, pid, bell, dead, status, ended = fields
        if not (re.fullmatch(r"\$[0-9]+", session) and re.fullmatch(r"@[0-9]+", window) and tmux.PANE.fullmatch(pane)
                and all(re.fullmatch(r"[0-9]{1,20}", x) for x in (server, created, index, pid))
                and dead in ("0", "1")):
            continue
        if server not in servers:
            servers[server] = asks.proc_stat(int(server))
        if not servers[server]:
            continue
        session_ref = tmux._ref(session, int(server), servers[server][1], created)
        ref = _ref(pane, session_ref, window, int(pid))
        provider = records.get(ref)
        # A linked pane may appear under several sessions. Prefer the one
        # WI launched in, even if a manual alias appeared first.
        if pane in panes and (not provider or not panes[pane]["manual"]):
            continue
        if not provider:
            if not discover or dead == "1" or not (job := _foreground(int(pid))):
                continue
            provider, pid, start = job
            ref = tmux._ref(pane, "foreground", ref, provider, pid, start)
        code = None
        state = "alert" if bell == "1" else "open"
        if dead == "1":
            if re.fullmatch(r"[0-9]{1,20}", ended) and time.time() - int(ended) > RECENT:
                continue
            code = int(status) if re.fullmatch(r"[0-9]{1,3}", status) else None
            state = "exited" if code == 0 else "failed"
        panes[pane] = {"provider": provider, "ref": ref, "session": session, "window": window,
                       "index": int(index), "pane": pane, "pid": int(pid), "state": state,
                       "exit": code, "manual": ref not in records}
        if signals and dead == "0":
            hint = hint if hint in ("waiting", "working", "idle") else ""
            turn = agent_signals.signal(dict(panes[pane], hint=hint, opencode=opencode), env)
            if turn in ("waiting", "working", "done") and (state == "open" or turn != "working"):
                panes[pane]["state"] = turn
    yield from panes.values()


def snapshot(env=None, *, signals=False):
    """Share one metadata poll between the bar and its process list."""
    try:
        rows = list(_rows(env, signals=signals))
    except (OSError, WiError):
        return []
    order = ("waiting", "alert", "failed", "done", "working", "open", "exited")
    return sorted(rows, key=lambda row: order.index(row["state"]))[:LIMIT]


def activity(env=None, *, signals=False):
    return [{k: v for k, v in row.items() if k not in ("pid", "window")} for row in snapshot(env, signals=signals)]


def resolve(ref, env=None):
    if isinstance(ref, str) and tmux.REF.fullmatch(ref):
        for row in _rows(env):
            if row["ref"] == ref:
                return row
    raise WiError("tmux_stale", "The terminal agent has closed or changed. Refresh Activity.")
