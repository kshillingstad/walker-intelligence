"""Start or reveal interactive coding CLIs without typing into existing panes."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

from wi import asks, bar_processes, config, desk, logs, tmux, tmux_agents
from wi.result import UNAVAILABLE, USAGE, WiError

SESSION = "wi-agents"
SESSION_MATCH = "#{m/r:^" + SESSION + "(-([2-9]|[1-9][0-9]+))?$,#{session_name}}"
SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _enabled(env):
    cfg = config.managed(env)
    config.refuse_if_paused(cfg)
    if not cfg["tmux_enabled"]:
        raise WiError("tmux_disabled", "Local tmux access is off.", exit=UNAVAILABLE)


def _sessions(provider, env):
    from wi import claude_sessions, codex_sessions
    source = {"claude": claude_sessions, "codex": codex_sessions}[provider]
    for item in source.sessions(env):
        ident, path = item["id"], item["directory"]
        if not (isinstance(ident, str) and SESSION_ID.fullmatch(ident)
                and isinstance(path, str) and os.path.isabs(path) and tmux._safe(path)):
            continue
        title = logs.redact(item["title"])[0]
        yield {"provider": provider, "id": ident, "directory": path, "updated": item["updated"],
               "title": title if title and tmux._safe(title) else f"Session {ident[:8]}"}


def saved_sessions(env):
    """Only the Resume tab requests these. Never add session titles or paths to Activity."""
    _enabled(env)
    return sorted((*_sessions("codex", env), *_sessions("claude", env)), key=lambda s: -s["updated"])


def _existing(provider, key, env):
    # Match an opaque pane tag, not process arguments or potentially private pane text.
    panes = tmux._call("list-panes", "-a", "-f", "#{==:#{@wi_resume}," + key + "}",
                       "-F", "#{pane_id}", missing_ok=True, env=env).decode("ascii", "replace").splitlines()
    if panes:
        for row in tmux_agents.snapshot(env):
            if (row["pane"] in panes and row["provider"] == provider and not row["manual"]
                    and row["state"] in ("open", "alert")):
                return row["ref"]


def resume_agent(provider, ident, directory, env):
    """A saved selection grants no authority to start in a different project."""
    _enabled(env)
    if (provider not in ("codex", "claude") or not isinstance(ident, str) or not SESSION_ID.fullmatch(ident)
            or not any(s["id"] == ident and s["directory"] == directory for s in _sessions(provider, env))):
        raise WiError("session_stale", "That session is archived, missing or has moved. Refresh the list.")
    key = hashlib.sha256(f"{provider}\0{ident}\0{directory}".encode()).hexdigest()
    if ref := _existing(provider, key, env):
        return ref
    if provider == "claude":
        from wi import claude_sessions
        if claude_sessions.live(ident, env):
            raise WiError("session_busy", "This Claude session is already running. Return to its terminal first.")
    return _start(provider, directory, env, resume=ident, key=key)


def _clean_env(env):
    # New servers inherit the launcher's environment. Keep the user's own
    # CLI settings and credentials, but not WI's overrides or engine access.
    clean = {k: v for k, v in env.items() if not k.startswith(("WI_", "OPENCODE_SERVER_"))
             and k not in ("PYTHONPATH", "GI_TYPELIB_PATH", "GDK_PIXBUF_MODULE_FILE")}
    # After changing directory even the helper's tmux must never resolve via the project.
    clean["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if os.path.isabs(p))
    return clean


def _exec(program, device, inode, *args):
    """Inside the new pane, check where tmux actually landed before starting the CLI."""
    try:
        pane = os.environ["TMUX_PANE"]
        env = _clean_env(os.environ)
        if not env["PATH"]:
            raise OSError
        tmux._call("set-option", "-p", "-t", pane, "remain-on-exit", "on", ";",
                   "set-option", "-pF", "-t", pane, "@wi_launch_pid", "#{pane_pid}", env=env)
        here = os.stat(".")
        if (here.st_dev, here.st_ino) == (int(device), int(inode)):
            if os.path.basename(program) == "opencode":
                from wi import opencode_signal
                opencode_signal.configure(env)
            os.execve(program, [program, *args], env)
    except (WiError, OSError):
        pass
    sys.exit("WI could not start the agent in the selected directory.")


def start_agent(provider, directory, env=None):
    """A deliberate GUI action. Return a fresh activity reference for open_agent()."""
    return _start(provider, directory, os.environ if env is None else env)


def _next_session(env):
    # tmux shares the selected window between all clients of a session.
    # Independent agent windows need their own sessions to keep keyboard
    # input and terminal sizes separate, including when tiled side by side.
    raw = tmux._call("list-sessions", "-f", SESSION_MATCH, "-F",
                     "#{session_name}:#{==:#{@wi_agents},1}", env=env, missing_ok=True)
    used = dict(line.split(":") for line in raw.decode("ascii").splitlines())
    if SESSION not in used:
        return SESSION
    if used[SESSION] != "1":
        raise WiError("tmux_conflict", f"The tmux session {SESSION} already exists outside WI.")
    number = 2
    while f"{SESSION}-{number}" in used:
        number += 1
    return f"{SESSION}-{number}"


def _start(provider, directory, env, *, resume=None, key=None):
    _enabled(env)
    if not isinstance(provider, str) or provider not in tmux_agents.NAMES:
        raise WiError("invalid_argument", "Choose a supported terminal agent.", exit=USAGE)
    clean = _clean_env(env)
    program = shutil.which(provider, path=clean["PATH"])
    if not program or not os.path.isabs(program):
        raise WiError("agent_unavailable", f"{tmux_agents.NAMES[provider]} is unavailable on this device.", exit=UNAVAILABLE)
    if isinstance(directory, Path):
        directory = str(directory)
    if not isinstance(directory, str) or not os.path.isabs(directory) or not tmux._safe(directory):
        raise WiError("invalid_argument", "Choose an absolute project folder.", exit=USAGE)
    try:
        info = os.stat(directory)
        if not stat.S_ISDIR(info.st_mode) or not os.access(directory, os.X_OK):
            raise OSError
    except OSError:
        raise WiError("tmux_directory", "The selected project folder is unavailable.") from None
    if not asks.folder(env, create=True):
        raise WiError("tmux_unavailable", "WI needs a private runtime directory to track agents.", exit=UNAVAILABLE)

    # Literal tmux format characters and trailing semicolons in project names.
    cwd = directory.replace("#", "##").rstrip("/") + "/"
    # Multiple arguments make tmux exec directly. No prompt, command string or shell.
    helper = "import sys; sys.path.insert(0, sys.argv[1]); from wi.agent_terminal import _exec; _exec(*sys.argv[2:])"
    args = ["-n", "WI " + tmux_agents.NAMES[provider], "-F", "#{pane_id}", "-c", cwd,
            sys.executable, "-IB", "-c", helper, str(Path(__file__).resolve().parents[1]) + "/",
            program, str(info.st_dev), str(info.st_ino)]
    if resume:
        # A long-lived tmux server may have inherited another CLI profile.
        var, default = ("CODEX_HOME", ".codex") if provider == "codex" else ("CLAUDE_CONFIG_DIR", ".claude")
        home = env.get(var) or os.path.join(env["HOME"], default)
        profile = {var: home}
        if provider == "codex":
            profile["CODEX_SQLITE_HOME"] = env.get("CODEX_SQLITE_HOME") or home
        for name, path in profile.items():
            if not os.path.isabs(path) or not tmux._safe(path):
                raise WiError("session_profile", "Choose an absolute local CLI profile folder.")
            args[:0] = ["-e", f"{name}={path.rstrip('/')}/"]
        args.extend(["resume" if provider == "codex" else "--resume", resume])
    session = _next_session(clean)
    # Never attach to a namesake if another process wins the creation race.
    try:
        target = subprocess.run(["tmux", "new-session", "-dP", "-s", session, *args, ";",
                                 "set-option", "-t", "=" + session + ":", "@wi_agents", "1"],
                                env=clean, stdin=subprocess.DEVNULL, capture_output=True,
                                check=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        raise WiError("tmux_start", "Could not create the agent session. Check tmux before retrying.") from None
    pane = target.decode("ascii", "replace").strip()
    for row in tmux.panes(clean):
        if row["pane"] == pane and row["name"] == session:
            if key:
                tmux._call("set-option", "-pt", pane, "@wi_resume", key, env=clean)
            tmux_agents.track(row, provider, env)
            bar_processes.track_build(row, env, provider=provider)
            return tmux_agents._ref(pane, row["session_ref"], row["window"], row["pid"])
    raise WiError("tmux_start", "Could not verify the new agent window. Check tmux before retrying.")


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
