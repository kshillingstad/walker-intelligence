"""A short history of asks, in the runtime directory (tmpfs) only, so the bar can show what is running and what is new.

$XDG_RUNTIME_DIR/wi/asks.json holds at most 12 asks, newest first, for 2 hours (0600, atomic, flock on asks.lock).
Each finished ask keeps its full outcome in ask-<id>.json beside it. Without a runtime directory the history is off.
After a change the `asks_changed` command (fixed argv, no ask text) is started detached so the bar can refresh.
A running ask may carry the process doing its work (pid and start time, so `wi asks stop` never signals a recycled pid)
and the windows `wi desk open` created for it.
"""
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import threading
import time

from wi import render

MAX_ASKS, MAX_AGE, STALE, LIMIT, PREVIEW = 12, 7200, 1200, 256 * 1024, 4000
MAX_WINDOWS, STOP_WAIT = 12, 3.0
ENGINE_WAIT, ENGINE_LINES, SESSION = 0.3, 4, re.compile(r"ses[A-Za-z0-9._-]{1,80}")
REQUEST = re.compile(r"per[A-Za-z0-9._-]{1,80}")
ACTIVITY_ROWS, RECENT_ROWS = 12, 4
ID, WINDOW = re.compile(r"[0-9a-f]{8}"), re.compile(r"0x[0-9a-f]{1,16}")
BENIGN = ("", "no_match")
STATES, SOURCES, KINDS = ("running", "done", "failed"), ("launcher", "agent", "panel", "cli"), ("result", "draft", "message", "agent", "session", "")
clock = time.time


def line(value, limit):
    text = render.clean("" if value is None else value, True)
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return text.encode("utf-8", "replace").decode()  # JSON can carry unpaired surrogates that cannot be printed.


def number(value):
    """A real, finite number (not a bool): JSON accepts NaN and 1e999, which would crash the age arithmetic."""
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:  # An arbitrarily large JSON integer need not fit in a float.
        return False


def text(value):
    return value if isinstance(value, str) else ""


def age_of(ask, now):
    """Seconds since it started; a start in the future (the clock stepped back) counts as just now."""
    return max(0, now - ask["started"])


def proc_stat(pid):
    """(state letter, start time in clock ticks) from /proc/<pid>/stat, or None when the process is gone."""
    try:
        rest = Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()
        return rest[0], int(rest[19])
    except (OSError, ValueError, IndexError):
        return None


def alive(pid, start):
    """Whether the recorded process still runs: the same start time (not a recycled pid) and not a zombie."""
    stat = proc_stat(pid)
    return bool(stat) and stat[1] == start and stat[0] not in "ZX"


def pid_of(value):
    """The window's process as recorded, or 0 when it is not known (then only the class says whose the address is)."""
    return value if type(value) is int and 0 < value < 2 ** 31 else 0


def windows_of(value):
    """Valid window records: a Hyprland address, with class and title kept as cleaned single lines."""
    out = []
    for w in value if isinstance(value, list) else []:
        if isinstance(w, dict) and isinstance(w.get("address"), str) and WINDOW.fullmatch(w["address"]):
            out.append({"address": w["address"], "class": line(text(w.get("class")), 80), "title": line(text(w.get("title")), 120),
                        "opened": w["opened"] if number(w.get("opened")) else 0, "pid": pid_of(w.get("pid"))})
    return out[:MAX_WINDOWS]


def folder(env, create=False):
    env = os.environ if env is None else env
    runtime = env.get("XDG_RUNTIME_DIR") or ""
    if not (runtime and os.path.isdir(runtime) and os.access(runtime, os.W_OK)):
        return None
    base = Path(runtime) / "wi"
    try:
        if create:
            base.mkdir(mode=0o700, exist_ok=True)
        info = base.lstat()
        if base.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
    except OSError:
        return None
    return base


def write(target, text):
    tmp = target.with_name(f".{target.name}.{os.urandom(4).hex()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    tmp.replace(target)


def read(base):
    """Valid asks from disk, newest first. Damaged or foreign data is an empty history."""
    try:
        target = base / "asks.json"
        info = target.lstat()
        if info.st_uid != os.getuid() or info.st_size > LIMIT or not target.is_file():
            return []
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return []
    keep = []
    for a in data if isinstance(data, list) else []:
        if not (isinstance(a, dict) and isinstance(a.get("id"), str) and ID.fullmatch(a["id"]) and a.get("state") in STATES
                and number(a.get("started"))):
            continue
        done = a.get("finished")
        keep.append({"id": a["id"], "state": a["state"], "started": a["started"], "finished": done if number(done) else None,
                     "source": a.get("source") if a.get("source") in SOURCES else "",
                     "kind": a.get("kind") if a.get("kind") in KINDS else "",
                     "question": line(text(a.get("question")), 300), "title": line(text(a.get("title")), 200), "seen": bool(a.get("seen"))})
        if a["state"] == "running" and type(a.get("pid")) is int and a["pid"] > 1 and type(a.get("pid_start")) is int:
            keep[-1].update(pid=a["pid"], pid_start=a["pid_start"])
        if a.get("stopped") is True:
            keep[-1]["stopped"] = True
        if found := windows_of(a.get("windows")):
            keep[-1]["windows"] = found
    return keep


class Locked:
    """Read, change and write the history under an exclusive lock. `.asks` is edited in place."""

    def __init__(self, env):
        self.base = folder(env, True)

    def __enter__(self):
        if not self.base:
            return None
        try:
            self.lock = os.open(self.base / "asks.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(self.lock, fcntl.LOCK_EX)
        except OSError:
            self.base = None
            return None
        self.asks = read(self.base)
        return self

    def __exit__(self, *_):
        if not self.base:
            return
        try:
            now = clock()
            kept = [a for a in self.asks if age_of(a, now) <= MAX_AGE]
            kept = sorted(kept, key=lambda a: -min(a["started"], now))[:MAX_ASKS]
            write(self.base / "asks.json", json.dumps(kept))
            ids = {a["id"] for a in kept}
            for old in self.base.glob("ask-*.json"):
                if old.name[4:-5] not in ids:
                    old.unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            os.close(self.lock)      # releases the lock


def changed(env):
    """Tell the desktop the history changed. Detached, fixed argv, never fails."""
    try:
        from wi import config
        argv = config.load(env)["asks_changed"]
        if argv:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True, env=env)
    except Exception:
        pass


def begin(question, source, env=None):
    """Register a running ask and return its id ("" when the history is off)."""
    with Locked(env) as h:
        if not h:
            return ""
        ident = os.urandom(4).hex()
        h.asks.insert(0, {"id": ident, "question": line(question, 300), "state": "running", "kind": "", "source": source,
                          "title": "", "started": clock(), "finished": None, "seen": False})
    changed(env)
    return ident


def title_of(outcome):
    kind = outcome.get("kind")
    text = {"result": outcome.get("summary") or outcome.get("heading"), "draft": outcome.get("command"),
            "agent": outcome.get("answer")}.get(kind) if kind not in ("message", "session") else outcome.get("title")
    return line(text, 200)


def finish(ident, outcome, env=None, seen=False):
    """Record the outcome. Failed when it is a message carrying an error code other than no_match."""
    if not ident:
        return
    kind = outcome.get("kind") if outcome.get("kind") in ("result", "draft", "message", "agent", "session") else "message"
    failed = kind == "message" and str(outcome.get("code") or "") not in BENIGN
    with Locked(env) as h:
        found = [a for a in h.asks if a["id"] == ident] if h else []
        if not found:
            return
        ask, done = found[0], clock()
        if ask.get("stopped"):          # ended by `wi asks stop`: its process's late outcome must not revive it
            return
        ask.pop("pid", None), ask.pop("pid_start", None)
        ask.update(state="failed" if failed else "done", kind=kind, title=title_of(outcome), finished=done, seen=bool(seen))
        text = json.dumps({"created": done, "question": ask["question"], "outcome": outcome})
        if len(text.encode()) <= LIMIT:
            try:
                write(h.base / f"ask-{ident}.json", text)
            except OSError:
                pass
    changed(env)


def attach(ident, pid, env=None):
    """Note the process doing an ask's work so it can be stopped. False when the ask was stopped before it started."""
    stat = proc_stat(pid)
    with Locked(env) as h:
        found = [a for a in h.asks if a["id"] == ident] if h else []
        if found and found[0]["state"] != "running":
            return False
        if found and stat and pid > 1:
            found[0].update(pid=pid, pid_start=stat[1])
    return True


def was_stopped(ident, env=None):
    base = folder(env)
    return bool(base) and any(a["id"] == ident and a.get("stopped") for a in read(base))


def end(procs, wait=STOP_WAIT):
    """SIGTERM each (pid, start time) whose start time still matches, wait up to `wait` seconds, then SIGKILL.

    A process that leads its own group (the agent's child does) is signalled as a group, so its whole tree goes. Never
    pid 0 or 1, this process or its group. The kernel keeps a pid reserved while its group has members, so once the
    leader is gone the group signal can only reach what it started; a pid that reads as another process is skipped.
    """
    def send(pid, start, group, sig):
        stat = proc_stat(pid)
        if stat and stat[1] != start:           # recycled
            return
        try:
            if group:
                os.killpg(pid, sig)
            elif stat:
                os.kill(pid, sig)
        except OSError:
            pass

    live = []
    for pid, start in procs:
        try:
            if pid > 1 and pid not in (os.getpid(), os.getpgrp()) and alive(pid, start):
                live.append((pid, start, os.getpgid(pid) == pid))
        except OSError:
            pass
    for proc in live:
        send(*proc, signal.SIGTERM)
    deadline = time.monotonic() + wait
    while any(alive(pid, start) for pid, start, _ in live) and time.monotonic() < deadline:
        time.sleep(0.05)
    for proc in live:
        send(*proc, signal.SIGKILL)


def stop(ids=None, env=None, wait=STOP_WAIT):
    """End running asks, all or those in `ids`. Each is marked failed first, so a late finish cannot overwrite it:
    "Stopped" when its recorded process was alive and is ended here, else "Did not finish"."""
    out, procs = [], []
    with Locked(env) as h:
        if not h:
            return out
        now = clock()
        for a in h.asks:
            if a["state"] != "running" or (ids is not None and a["id"] not in ids):
                continue
            pid, start = a.pop("pid", 0), a.pop("pid_start", None)
            live = alive(pid, start)
            if live:
                procs.append((pid, start))
            title = "Stopped" if live else "Did not finish"
            a.update(state="failed", kind="message", title=title, finished=now, seen=True, stopped=True)
            outcome = {"kind": "message", "title": title, "detail": "", "code": "stopped"}
            try:
                write(h.base / f"ask-{a['id']}.json", json.dumps({"created": now, "question": a["question"], "outcome": outcome}))
            except OSError:
                pass
            out.append({"id": a["id"], "question": a["question"], "title": title, "stopped": live})
    end(procs, wait)
    if out:
        changed(env)
    return out


def add_window(ident, window, env=None):
    """Record a window opened on behalf of an ask (at most 12 an ask). True when it was recorded."""
    if not (isinstance(ident, str) and ID.fullmatch(ident)):
        return False
    with Locked(env) as h:
        found = [a for a in h.asks if a["id"] == ident] if h else []
        new = windows_of([dict(window, opened=clock())]) if found else []
        kept = [w for w in found[0].get("windows", []) if w["address"] != new[0]["address"]] if new else []
        if not new or len(kept) >= MAX_WINDOWS:
            return False
        found[0]["windows"] = kept + new
    return True


def drop_windows(pairs, env=None):
    """Forget recorded windows, given as (ask id, address) pairs."""
    pairs = set(pairs)
    with Locked(env) as h:
        for a in h.asks if h and pairs else []:
            if left := [w for w in a.get("windows", []) if (a["id"], w["address"]) not in pairs]:
                a["windows"] = left
            else:
                a.pop("windows", None)


def stored(ident, env=None):
    """The kept {"created", "question", "outcome"} of an ask, or None."""
    base = folder(env)
    try:
        target = base / f"ask-{ident}.json"
        if not ID.fullmatch(ident) or target.is_symlink() or target.stat().st_size > LIMIT:
            return None
        data = json.loads(target.read_text())
        return data if isinstance(data.get("outcome"), dict) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def preview_of(o):
    kind, step = o.get("kind"), lambda s: f"$ {s.get('text')}  ({s.get('status')})"
    if kind == "agent":
        parts = [o.get("answer"), "", *[step(s) for s in o.get("steps") or [] if isinstance(s, dict)]]
    elif kind == "result":
        parts = [o.get("heading"), "", o.get("body")]
    elif kind == "draft":
        parts = [f"$ {o.get('command')}", "", o.get("explanation")]
    else:
        parts = [o.get("title"), "", o.get("detail")]
    return render.clean("\n".join("" if p is None else str(p) for p in parts)).strip("\n")[:PREVIEW]


def entries(env=None):
    """Asks newest first with age. A running ask that never finished (its program died) shows as failed."""
    base = folder(env)
    if not base:
        return []
    now, out = clock(), []
    for a in read(base):
        if age_of(a, now) > MAX_AGE:
            continue
        a = dict(a, age=int(age_of(a, now)))
        if a["state"] == "running" and a["age"] > STALE:
            a.update(state="failed", title="Did not finish")
        out.append(a)
    return sorted(out, key=lambda a: -min(a["started"], now))[:MAX_ASKS]


def listing(env=None):
    out = entries(env)
    for a in out:
        data = stored(a["id"], env) if a["state"] != "running" else None
        a["preview"] = preview_of(data["outcome"]) if data else ""
    return out


def _probe_engine(env, wait, collect):
    """Give a bar reader the live session IDs and a read-only client for the recorded engine.

    The desktop must never start the engine. All requests share one deadline. The reader can keep
    partial results if the server stops answering or an endpoint is unavailable.
    """
    deadline = time.monotonic() + wait

    def work():
        try:
            target = folder(env) / "engine.json"
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096:
                return
            s = json.loads(target.read_text())
            if (s["host"] != "127.0.0.1" or type(s["port"]) is not int or not 0 < s["port"] < 65536
                    or type(s["pid"]) is not int or s["pid"] <= 1 or type(s["pid_start"]) is not int
                    or not isinstance(s["password"], str) or not s["password"] or not alive(s["pid"], s["pid_start"])):
                return
            from base64 import b64encode
            from http.client import HTTPConnection
            headers = {"Authorization": "Basic " + b64encode(("opencode:" + s["password"]).encode()).decode()}

            def get(path, kind=dict):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                conn = HTTPConnection("127.0.0.1", s["port"], timeout=remaining)
                try:
                    conn.request("GET", path, headers=headers)
                    reply = conn.getresponse()
                    data = json.loads(reply.read(LIMIT)).get("data") if reply.status == 200 else None
                    return data if isinstance(data, kind) else None
                finally:
                    conn.close()
            active = get("/api/session/active")
            if active is None:
                return
            from wi import direct_activity
            ids = {i for i in active.keys() | direct_activity.sessions(env) if SESSION.fullmatch(i)}
            collect(get, ids)
        except Exception:
            pass
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(wait)


def engine_running(env=None, wait=ENGINE_WAIT):
    """Count live conversations and show up to four titles. Used by the compact bar and the legacy ask list."""
    active, titles = set(), []

    def collect(get, ids):
        active.update(ids)
        for ident in sorted(ids)[:ENGINE_LINES]:
            raw = get("/api/session/" + ident) or {}
            titles.append(line(text(raw.get("title")), 80) or "New conversation")
    _probe_engine(env, wait, collect)
    return len(active), list(titles)


def engine_activity(env=None, wait=ENGINE_WAIT):
    """Return counts and a small set of session links. Never fetch messages or expose permission arguments."""
    active, waiting, listed = set(), set(), []

    def collect(get, ids):
        active.update(ids)
        for p in get("/api/permission/request", list) or ():
            if (isinstance(p, dict) and REQUEST.fullmatch(text(p.get("id")))
                    and SESSION.fullmatch(text(p.get("sessionID")))):
                waiting.add(p["sessionID"])
        listed.extend(get(f"/api/session?order=desc&limit={ACTIVITY_ROWS}", list) or ())

    _probe_engine(env, wait, collect)
    # Permissions may arrive between reads. Count each waiting session once, including it in the live total.
    pending = waiting.copy()
    live = active | pending
    rows = {}
    for raw in listed[:ACTIVITY_ROWS]:
        if not isinstance(raw, dict) or raw.get("parentID") or not SESSION.fullmatch(text(raw.get("id"))):
            continue
        ident = raw["id"]
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        updated = raw["time"].get("updated") if isinstance(raw.get("time"), dict) else None
        rows[ident] = {"session": ident, "title": line(text(raw.get("title")), 80) or "New conversation",
                       "kind": "errand" if meta.get("kind") == "errand" else "chat",
                       "updated": updated / 1000 if number(updated) and updated > 0 else 0}
    # An older session can still need approval, even when it falls outside the most recently updated page.
    for ident in live:
        rows.setdefault(ident, {"session": ident, "title": "New conversation", "kind": "chat", "updated": 0})
    items = []
    for state, ids in (("waiting", pending), ("running", live - pending), ("recent", rows.keys() - live)):
        limit = RECENT_ROWS if state == "recent" else ACTIVITY_ROWS
        for ident in sorted(ids, key=lambda i: (-rows[i]["updated"], i))[:limit]:
            items.append({**rows[ident], "state": state})
    return len(live), len(pending), items[:ACTIVITY_ROWS]


def running(env=None):
    return sum(a["state"] == "running" for a in entries(env))


def unseen(env=None):
    return sum(a["state"] != "running" and not a["seen"] for a in entries(env))


def mark_seen(ids=None, env=None):
    with Locked(env) as h:
        if not h:
            return
        now = clock()
        for a in h.asks:
            if a["state"] == "running" and age_of(a, now) > STALE:      # shown as failed, so let it be cleared
                a.update(state="failed", title="Did not finish", finished=now)
            if a["state"] != "running" and (ids is None or a["id"] in ids):
                a["seen"] = True
    changed(env)


def remove(ident, env=None):
    """Forget one ask and its outcome file; true when it was in the history."""
    with Locked(env) as h:
        if not h:
            return False
        found = [a for a in h.asks if a["id"] == ident]
        h.asks[:] = [a for a in h.asks if a["id"] != ident]
    if found:
        changed(env)
    return bool(found)


def clear(env=None):
    with Locked(env) as h:
        if h:
            h.asks.clear()
    changed(env)
