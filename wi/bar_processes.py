"""Process rows for the desktop bar. Never start a service or scan unrelated processes."""
import fcntl
import json
from itertools import islice
import os
from pathlib import Path
import re
import stat

from wi import asks, config

MAX_BUILDS = 32


def _record(path, limit=4096):
    """Read only small private files, even if a writer replaces a marker while we poll."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077 and info.st_size <= limit:
                raw = os.read(fd, limit + 1)
                if len(raw) <= limit:
                    return json.loads(raw)
        finally:
            os.close(fd)
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _tracked(record, start_key="pid_start"):
    if isinstance(record, dict) and not record.get("stopped"):
        pid, start = asks.pid_of(record.get("pid")), record.get(start_key)
        if pid > 1 and type(start) is int and start > 0 and asks.alive(pid, start):
            return pid
    return None


def _builds(base, new=None):
    """Bound the private roster even when no bar is running. Never wait on a poll or fail a build for it."""
    path = base / "tmux-builds.json"
    try:
        if not new and not path.exists():
            return []
        lock = os.open(base / "tmux-builds.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            old = _record(path, 8192)
            live = [new] if new else []
            for row in old[:MAX_BUILDS] if isinstance(old, list) else ():
                if (isinstance(row, dict) and set(row) - {"provider"} == {"pid", "pid_start", "session", "pane"}
                        and row.get("provider") in (None, "opencode", "claude", "codex")
                        and re.fullmatch(r"\$[0-9]{1,20}", asks.text(row["session"]))
                        and re.fullmatch(r"%[0-9]{1,20}", asks.text(row["pane"])) and _tracked(row)):
                    live.append(row)
            live = live[:MAX_BUILDS]
            if live and live != old:
                asks.write(path, json.dumps(live))
            elif not live and isinstance(old, list):
                path.unlink(missing_ok=True)
            return live
        finally:
            os.close(lock)
    except OSError:
        return []


def track_build(row, env, *, provider=None):
    """Only the verified destination pane belongs here. Its helper execs the shell without changing PID."""
    pid = asks.pid_of(row.get("pid"))
    if pid <= 1 or row.get("dead"):
        return
    proc = asks.proc_stat(pid)
    if proc and proc[0] not in "ZX" and (base := asks.folder(env, create=True)):
        job = {"pid": pid, "pid_start": proc[1], "session": row["session"], "pane": row["pane"]}
        if provider:
            job["provider"] = provider
        _builds(base, job)


def _image(pid, env):
    # image.pid predates the pid/start records. Match the configured runner and
    # its session leader, just as image.stop_runner does, without exposing argv.
    if asks.pid_of(pid) > 1:
        try:
            runner = config.load(env)["image_runner"]
            if runner and os.getsid(pid) == pid:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    if os.fsencode(runner) in f.read(4096).split(b"\0")[:3]:
                        return pid
        except (OSError, ValueError, RecursionError):
            pass
    return None


def _jobs(base, env):
    yield "engine", "Chat engine", _tracked(_record(base / "engine.json"))
    yield "image", "Image generation", _image(_record(base / "image.pid"), env)
    voice = _record(base / "voice.json")
    if isinstance(voice, dict) and voice.get("state") in ("starting", "listening", "transcribing"):
        name = "Transcription" if voice["state"] == "transcribing" else "Microphone"
        yield "voice", name, _tracked(voice, "start")
    history = _record(base / "asks.json", asks.LIMIT)
    if isinstance(history, list):
        for ask in history[:asks.MAX_ASKS]:
            if isinstance(ask, dict) and ask.get("state") == "running":
                yield "ask", "Background ask", _tracked(ask)
    if (builds := _builds(base)):
        cfg = config.load(env)
        if cfg.get("tmux_enabled") and not config.paused(cfg):
            for job in builds:
                from wi.tmux_agents import NAMES
                name = NAMES.get(job.get("provider"), "tmux build")
                yield "tmux", f'{name} {job["pane"]}', job["pid"]
    try:
        with os.scandir(base) as entries:
            names = (e.name for e in entries if re.fullmatch(r"work-[0-9a-f]{8}\.json", e.name))
            for name in sorted(islice(names, 64)):
                yield "work", "Sandbox task", _tracked(_record(base / name))
    except OSError:
        pass


def _desktop(env):
    """Use the existing local session bus. Headless WI never needs PyGObject."""
    address = env.get("DBUS_SESSION_BUS_ADDRESS", "")
    if address != os.getenv("DBUS_SESSION_BUS_ADDRESS") or not all(a.startswith("unix:") for a in address.split(";")):
        return
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        return
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except GLib.Error:
        return

    def query(service, path, interface, method, args):
        try:
            reply = bus.call_sync(service, path, interface, method, args, None, Gio.DBusCallFlags.NO_AUTO_START, 60, None)
            return reply.unpack()[0]
        except (GLib.Error, IndexError):
            return None

    dbus = "org.freedesktop.DBus"
    yield "assistant", "Assistant", query(dbus, "/org/freedesktop/DBus", dbus, "GetConnectionUnixProcessID",
                                          GLib.Variant("(s)", ("dev.wi.Assistant",)))
    for kind, name, unit in (("memory", "Desktop memory", "desktop-memory"),
                             ("embedding", "Local embeddings", "intelligence-embedding"),
                             ("ranking", "Alert ranking", "workstation-intelligence")):
        path = "/org/freedesktop/systemd1/unit/" + unit.replace("-", "_2d") + "_2eservice"
        yield kind, name, query("org.freedesktop.systemd1", path, dbus + ".Properties", "Get",
                                GLib.Variant("(ss)", ("org.freedesktop.systemd1.Service", "MainPID")))


def snapshot(env=None, *, agents=()):
    """One row per live WI process. Detail is resident memory, never a command line or task description."""
    env = os.environ if env is None else env
    processes = list(_desktop(env))
    base = asks.folder(env)
    if base:
        processes.extend(_jobs(base, env))
    for agent in agents:
        if agent.get("manual") and agent["state"] in ("open", "alert"):
            from wi.tmux_agents import NAMES
            processes.append(("tmux", f'{NAMES[agent["provider"]]} {agent["pane"]}', agent["pid"]))
    rows = {}
    for kind, name, pid in processes:
        if asks.pid_of(pid) <= 1 or pid in rows:
            continue
        try:
            proc = Path(f"/proc/{pid}")
            if proc.stat().st_uid != os.getuid():
                continue
            pages = int((proc / "statm").read_bytes().split()[1])
            mib = pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)
            rows[pid] = {"kind": kind, "name": name, "pid": pid, "detail": f"{mib:.0f} MiB" if mib >= 1 else "<1 MiB"}
        except (OSError, ValueError, IndexError):
            continue
    return list(rows.values())
