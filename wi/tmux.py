"""Read the local tmux server and start approved jobs in separate, retained windows.

This module has no chat policy. The caller must authorize the current session_ref
before build(). No operation sends keystrokes to a user's existing terminal.
"""
import base64
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from wi import asks, logs, render
from wi.result import UNAVAILABLE, USAGE, WiError

PANE = re.compile(r"%[0-9]+")
REF = re.compile(r"%[0-9]+:[0-9a-f]{16}")
SESSION_REF = re.compile(r"\$[0-9]+:[0-9a-f]{16}")
MAX_COMMAND, MAX_LINES, MAX_BYTES = 2000, 200, 24 * 1024
SENSITIVE = re.compile(r"""(?:pass(?:word|phrase|wd)|pwd|secret|token|api[-_]?key|credentials?)["']?[ \t]*[:=]""", re.I)
OPAQUE = re.compile(r"[A-Za-z0-9_.-]{160,}")

# tmux 3.8 clears pane_pid after exit. Keep WI's launch ID on the retained
# pane so links survive exit, but always use the real PID for a live pane.
# A user option can contain arbitrary text. Only interpolate decimal digits.
_RETAINED_PID = "#{?#{m/r:^[0-9]+$,#{@wi_launch_pid}},#{@wi_launch_pid},0}"
PANE_PID = "?pane_pid,#{pane_pid},#{?pane_dead," + _RETAINED_PID + ",}"

# Format only metadata, never pane titles, startup commands or client environments.
FIELDS = ("pid", "session_id", "session_created", "session_attached", "window_id", "window_index",
          "window_active", "pane_id", PANE_PID, "pane_active", "pane_dead", "pane_dead_status",
          "session_name", "pane_current_command", "?pane_dead,#{pane_start_path},#{pane_current_path}")


def _call(*args, env=None, missing_ok=False, timeout=1.5):
    try:
        p = subprocess.run(["tmux", "-N", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        raise WiError("tmux_unavailable", "Could not reach tmux.", "Check that tmux is installed and responding.", UNAVAILABLE) from None
    if p.returncode:
        if missing_ok and (p.stderr.startswith(b"no server running") or b"No such file or directory" in p.stderr):
            return b""
        raise WiError("tmux_failed", "tmux refused the request.", "List the current panes and check that the target still exists.")
    return p.stdout


def _ref(ident, *parts):
    # IDs repeat after a server restart. This is a change detector, not an authorization token.
    return ident + ":" + hashlib.sha256(repr(parts).encode()).hexdigest()[:16]


def panes(env=None):
    """Return one row per pane, including its session and a reference to the current working directory."""
    # A directory name may contain tabs and even newlines. Never parse an injected
    # newline as another pane, or round-trip a cleaned path into a shell command.
    marker = os.urandom(12).hex()
    fmt = marker + "\t".join("#{" + name + "}" for name in FIELDS)
    output = _call("list-panes", "-a", "-F", fmt, env=env, missing_ok=True)
    rows, servers = [], {}
    for data in output.split(marker.encode())[1:]:
        try:
            fields = data.removesuffix(b"\n").decode().split("\t")
        except UnicodeError:
            continue
        if len(fields) != len(FIELDS) or any(not _safe(field) for field in fields):
            continue
        (pid, session, created, attached, window, index, selected, pane, process,
         active, dead, status, name, program, cwd) = fields
        if not (PANE.fullmatch(pane) and re.fullmatch(r"\$[0-9]+", session) and re.fullmatch(r"@[0-9]+", window)):
            continue
        if any(not re.fullmatch("[0-9]{1,20}", v) for v in (pid, created, attached, index, process, selected, active, dead)):
            continue
        server = int(pid)
        if server not in servers:
            servers[server] = asks.proc_stat(server)
        if not servers[server]:
            continue
        # A dead pane reports pane_start_path, including the trailing slash
        # passed to new-window to protect paths ending in a semicolon.
        cwd = os.path.normpath(cwd) if cwd else ""
        session_ref = _ref(session, server, servers[server][1], created)
        rows.append({"server": server, "session": session, "session_ref": session_ref, "created": int(created),
                     "name": name, "window": window, "index": int(index), "pane": pane, "pid": int(process),
                     "attached": int(attached),
                     "active": active == selected == "1", "cwd": cwd, "program": program, "dead": dead == "1",
                     "exit": int(status) if re.fullmatch("[0-9]{1,3}", status) else None,
                     "ref": _ref(pane, session_ref, window, process, cwd)})
    return rows


def clients(env=None):
    """Return attached terminal client PIDs grouped by session ID."""
    out = {}
    raw = _call("list-clients", "-F", "#{session_id} #{client_pid}", env=env, missing_ok=True)
    for text in raw.splitlines():
        if m := re.fullmatch(rb"(\$[0-9]+) ([0-9]{1,10})", text):
            out.setdefault(m[1].decode(), []).append(int(m[2]))
    return out


def resolve(pane, env=None):
    """Reject stale references, including a changed directory or a pane moved to another session."""
    ref = pane.get("ref") if isinstance(pane, dict) else pane
    if not isinstance(ref, str) or not (PANE.fullmatch(ref) or REF.fullmatch(ref)):
        raise WiError("invalid_argument", "Use a tmux pane ID or reference from the pane list.", exit=USAGE)
    for attempt in range(3):
        rows = panes(env)
        for row in rows:
            if ref in (row["pane"], row["ref"]):
                return row
        # A fast command can exit between /proc losing its cwd and tmux
        # reporting the retained pane's start path. Wait only for missing
        # metadata. A real directory change invalidates the grant at once.
        if (attempt == 2 or not REF.fullmatch(ref)
                or any(row["pane"] == ref.partition(":")[0] and row["cwd"] for row in rows)):
            break
        time.sleep(0.015)
    raise WiError("tmux_stale", "That pane changed or closed.", "List the panes again before continuing.")


def redact(text):
    """Remove likely credentials before clipping a pane, indexing it or handing it to a tool."""
    text = logs.normalise(text.split("\n"))
    # A capture can start halfway through a printed key.
    first_key = re.search(r"-----(BEGIN|END) [A-Z ]*PRIVATE KEY-----", text)
    if first_key and first_key[1] == "END":
        text = logs.REDACTED + text[first_key.end():]
    # Preserve short labels until the shared filter has checked adjacent lines.
    lines = [logs.REDACTED if len(line) > logs.LONG else OPAQUE.sub(logs.REDACTED, line) for line in text.split("\n")]
    filtered, _ = logs.redact("\n".join(lines))
    return "\n".join(logs.REDACTED if SENSITIVE.search(line) else line for line in filtered.split("\n")).strip()


def public_pane(row):
    """Mask labels for the CLI and chat without changing the actual target, ID or working directory."""
    return {**row, **{field: redact(row[field]) for field in ("name", "program", "cwd")}}


def read(pane, env=None, lines=60):
    """Capture the tail without modifying tmux's copy buffers or selection."""
    if type(lines) is not int or not 1 <= lines <= MAX_LINES:
        raise WiError("invalid_argument", f"Choose between 1 and {MAX_LINES} lines.", exit=USAGE)
    row = resolve(pane, env)
    raw = _call("capture-pane", "-p", "-J", "-S", f"-{lines}", "-t", row["pane"], env=env)
    # A byte limit applied first can separate a value from the label that identifies it.
    text = render.clean(redact(raw.decode("utf-8", "replace")))
    # A retained window puts the exit message on the last screen row. Its
    # padding on tall displays can otherwise push the whole build out of view.
    if row.get("dead"):
        text = re.sub(r"\n{3,}", "\n\n", text)
    return "\n".join(text.splitlines()[-lines:]).encode()[-MAX_BYTES:].decode("utf-8", "ignore")


def _safe(text):
    return (not text or text.isprintable()) and not render.CONTROLS.search(text)


def valid_command(command):
    return isinstance(command, str) and 0 < len(command) <= MAX_COMMAND and bool(command.strip()) and _safe(command)


def build(pane, command, env=None):
    """Start a detached job in an approved pane's session and directory. Never select the new window."""
    ref = pane.get("ref") if isinstance(pane, dict) else pane
    if not isinstance(ref, str) or not REF.fullmatch(ref) or not valid_command(command):
        raise WiError("invalid_argument", "Choose a current pane reference and a single printable command.", exit=USAGE)
    source = resolve(ref, env)
    if not os.path.isabs(source["cwd"]) or not os.path.isdir(source["cwd"]):
        raise WiError("tmux_directory", "The source pane has no accessible local working directory.")
    # tmux treats a trailing semicolon in an argv element as a command separator.
    # Keep the command opaque through tmux, even when it contains formats or punctuation.
    payload = base64.urlsafe_b64encode(command.encode()).decode()
    helper = "import sys; sys.path.insert(0, sys.argv[1]); from wi.tmux import _start; _start(sys.argv[2], sys.argv[3])"
    root = str(Path(__file__).resolve().parents[1]) + "/"
    cwd = source["cwd"].replace("#", "##").rstrip("/") + "/"
    from wi import tmux_agents
    provider = tmux_agents.identify(command)
    title = "WI " + tmux_agents.NAMES.get(provider, "build")
    target = _call("new-window", "-dP", "-t", source["session"] + ":", "-n", title, "-F", "#{pane_id}",
                   "-c", cwd, sys.executable, "-IB", "-c", helper, root, ref, payload, env=env)
    pane_id = target.decode("ascii", "replace").strip()
    for row in panes(env):
        if row["pane"] == pane_id and row["session_ref"] == source["session_ref"]:
            from wi import bar_processes
            if provider:
                tmux_agents.track(row, provider, env)
            bar_processes.track_build(row, env, provider=provider)
            return row
    raise WiError("tmux_start", "Could not verify the new window.", "Check tmux before retrying the build.")


def _start(ref, payload):
    """Inside the new window, retain even fast exits and check the destination before executing anything."""
    current = os.environ["TMUX_PANE"]
    try:
        _call("set-option", "-p", "-t", current, "remain-on-exit", "on", ";",
              "set-option", "-pF", "-t", current, "@wi_launch_pid", "#{pane_pid}")
        source = resolve(ref)
        destination = resolve(current)
        if destination["session_ref"] == source["session_ref"] and os.getcwd() == source["cwd"]:
            os.execv("/bin/sh", ["sh", "-c", base64.urlsafe_b64decode(payload).decode()])
    except (WiError, OSError):
        pass
    sys.exit("WI could not verify the tmux session or working directory. The command was not started.")
