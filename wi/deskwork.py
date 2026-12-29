"""The assistant's own workspace: the record of the windows it put there, taking one back, and the one exception.

Everything the assistant opens goes to `desk_work_workspace`, decided here and never by the model. The exception is an
errand the user started from the launcher by asking to see something: the launcher leaves a short-lived note keyed by
the conversation's id, and the tool server (which gets that id from opencode with every call) opens in front while the
note lasts. Both files live in the runtime directory beside the ask history: private, bounded, gone at logout.
"""
import contextlib
import fcntl
import json
import os
import re
import stat
import time

from wi import asks
from wi.render import clean
from wi.result import NO_ANSWER, USAGE, WiError

WINDOWS, FRONT, MAX_WINDOWS, MAX_FRONT, FRONT_SECONDS, FRONT_OPENS = "desk-opened.json", "desk-front.json", 24, 8, 120, 3
APP = "wi-assistant"                            # the assistant app's window class: it lives on its overlay and is never sent away
SETTLE = (0.25, 0.35)                           # when to look again whether a taken window kept the focus
META = "ai.opencode/sessionID"                  # the key opencode 2.5.1 puts in a tool call's _meta
# Words that ask to be shown something now. Anything else an errand opens stays on the assistant's workspace.
SEE = re.compile(r"\W*(?:(?:hey|please|can you|could you|would you|will you|just|now)\W+)*"
                 r"(?:bring up|pull up|open up|open|show me|show|display|go to|take me to|let me see|launch)\b", re.I)
clock = time.time


def session_of(meta):
    """The calling conversation's id from a tool call's _meta, or ""."""
    value = meta.get(META) if isinstance(meta, dict) else None
    return value if isinstance(value, str) and asks.SESSION.fullmatch(value) else ""


def load(base, name, kind):
    """One of our files as parsed JSON of the wanted kind; damaged or foreign data is empty."""
    try:
        info = (base / name).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > asks.LIMIT:
            return kind()
        data = json.loads((base / name).read_text())
    except (OSError, ValueError):
        return kind()
    return data if isinstance(data, kind) else kind()


@contextlib.contextmanager
def changing(name, kind, env):
    """The file's content under an exclusive lock, written back afterwards. None without a runtime directory."""
    base = asks.folder(env, True)
    if not base:
        yield None
        return
    try:
        lock = os.open(base / "desk.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        yield None
        return
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load(base, name, kind)
        yield data
        with contextlib.suppress(OSError):
            asks.write(base / name, json.dumps(data))
    finally:
        os.close(lock)


def windows_of(value):
    """Valid records, oldest first: an address, the class and title as cleaned lines, when, and who."""
    out = []
    for w in value if isinstance(value, list) else []:
        if isinstance(w, dict) and isinstance(w.get("address"), str) and asks.WINDOW.fullmatch(w["address"]):
            session = w.get("session")
            out.append({"address": w["address"], "class": asks.line(asks.text(w.get("class")), 80), "title": asks.line(asks.text(w.get("title")), 120),
                        "opened": w["opened"] if asks.number(w.get("opened")) else 0, "pid": asks.pid_of(w.get("pid")),
                        "session": session if isinstance(session, str) and asks.SESSION.fullmatch(session) else "", "sent": w.get("sent") is True})
    return out[-MAX_WINDOWS:]


def entries(env=None):
    base = asks.folder(env)
    return windows_of(load(base, WINDOWS, list)) if base else []


def groups(env=None):
    """The record in the shape of asks carrying windows, so that one listing covers both."""
    return [{"id": "", "question": "", "windows": [w]} for w in entries(env)]


def record(row, origin=None, env=None, sent=False):
    """Remember a window on the assistant's workspace: opened for the conversation in `origin`, or sent there by the user."""
    with changing(WINDOWS, list, env) as data:
        if data is None:
            return False
        new = {"address": row["address"], "class": row["class"], "title": row["title"], "opened": clock(), "pid": row.get("pid"),
               "session": (origin or {}).get("session") or "", "sent": sent}
        data[:] = windows_of([w for w in windows_of(data) if w["address"] != row["address"]] + [new])
    return True


def same(window, row):
    """Whether the live window at a recorded address is still the recorded one: Hyprland reuses addresses, so the
    class has to match, and the process where it was recorded (a browser's windows share one, so that alone is no proof)."""
    return asks.line(row["class"], 80) == window["class"] and window.get("pid", 0) in (0, row.get("pid"))


def forget(addresses, env=None):
    if not addresses:
        return
    with changing(WINDOWS, list, env) as data:
        if data is not None:
            data[:] = [w for w in windows_of(data) if w["address"] not in addresses]


# ---- the exception: an errand from the launcher that asks to see something

def wants_front(text):
    return bool(SEE.match(text or "")) and "background" not in text.lower()


def front_left(value, now):
    """How many opens a note [until, left] still allows; 0 for one that ran out, expired or is damaged."""
    ok = isinstance(value, list) and len(value) == 2 and asks.number(value[0]) and now < value[0] <= now + FRONT_SECONDS
    return value[1] if ok and type(value[1]) is int and 0 < value[1] <= FRONT_OPENS else 0


def allow_front(session, env=None):
    """Let this conversation open in front for the next two minutes, a few pages at most: enough for one errand, and
    little for a page it read along the way to spend."""
    if not asks.SESSION.fullmatch(session or ""):
        return False
    with changing(FRONT, dict, env) as data:
        if data is None:
            return False
        now = clock()
        live = {k: v for k, v in data.items() if asks.SESSION.fullmatch(k) and front_left(v, now)}
        live[session] = [now + FRONT_SECONDS, FRONT_OPENS]
        data.clear()
        data.update(sorted(live.items(), key=lambda kv: kv[1][0])[-MAX_FRONT:])
    return True


def may_front(session, cfg, env=None):
    if not (session and cfg.get("desk_foreground_errands", True) and (base := asks.folder(env))):
        return False
    return front_left(load(base, FRONT, dict).get(session), clock()) > 0


def take_front(session, cfg, env=None):
    """Spend one of the note's opens; the note goes with its last. False when there is none to spend."""
    if not may_front(session, cfg, env):
        return False
    with changing(FRONT, dict, env) as data:
        left = front_left(data.get(session), clock()) if data is not None else 0
        if left > 1:
            data[session][1] = left - 1
        elif left:
            del data[session]
    return left > 0


def open_page(desk, url, session=""):
    """The assistant's open: a new window on its own workspace, recorded with the conversation; in front only for an
    errand the launcher marked. The model has no say in either."""
    from wi import desk as desks
    if take_front(session, desk.cfg, desk.env):
        return desks.open_url(desk, url, new_window=True, front=True)
    return desks.open_url(desk, url, background=True, origin={"session": session})


# ---- taking a window back, and sending one over

def here(desk):
    """(dispatcher argument, name) of the workspace the user is on."""
    value = desk.json("activeworkspace")
    ident, name = (value.get("id"), value.get("name")) if isinstance(value, dict) else (None, None)
    if type(ident) is int and 0 < ident < 2 ** 31:
        return str(ident), str(ident)
    if type(ident) is int and isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name):
        return "name:" + name, name
    raise WiError("desk_failed", "The current workspace cannot be named.", "Switch to a numbered workspace.", NO_ANSWER)


def work_name(cfg):
    from wi import desk as desks
    arg, _ = desks.background_arg(cfg)
    return arg, arg.removeprefix("name:")


def steal(desk, everything=False, address=None):
    """Bring the assistant's newest window (or all of them, or the one at `address`) to the user's workspace and focus
    it. Recorded windows go first, newest first, then anything else on the assistant's workspace. A recorded window is
    taken only from the assistant's workspace, or (one an ask opened elsewhere) while its process is the recorded one:
    a window the user moved away is theirs already. A taken window leaves the record, as does one that is gone,
    elsewhere, or whose address now belongs to another application."""
    from wi import desk as desks
    if address is not None and not (isinstance(address, str) and asks.WINDOW.fullmatch(address)):
        raise WiError("invalid_argument", "A window is named by its address, such as 0x55aa00.", "See wi desk opened --json.", USAGE)
    (dest, shown), (_, work) = here(desk), work_name(desk.cfg)
    if shown == work:
        raise WiError("nothing_to_do", "This is the assistant's workspace: its windows are already here.", "", NO_ANSWER)
    found = sorted((t for t in desks.recorded(desk) if address in (None, t[1]["address"])), key=lambda t: -t[1]["opened"])
    taken, drop, seen = [], [], set()
    for ask, window, row in found:
        if not everything and taken:
            break
        seen.add(window["address"])
        drop.append((ask["id"], window["address"]))
        if row and same(window, row) and (row["workspace_name"] == work or (ask["id"] and window["pid"] and row["workspace_name"] != shown)):
            taken.append(row)
    if everything or not taken:
        rest = [r for r in desk.windows() if r["workspace_name"] == work and r["address"] not in seen and address in (None, r["address"])]
        taken += rest if everything else rest[:1]
    for row in taken[1:]:
        desk.dispatch("movetoworkspacesilent", f"{dest},address:{row['address']}")
    if taken:
        first = taken[0]["address"]
        desk.dispatch("movetoworkspace", f"{dest},address:{first}")            # to a workspace already shown: moves and focuses
        for wait in SETTLE:             # seen on Hyprland 0.55: focus was back on the window under the pointer right after the move
            desk.sleep(wait)
            if desk.active() != first:
                desk.dispatch("focuswindow", "address:" + first)
    asks.drop_windows([d for d in drop if d[0]], desk.env)
    forget([address for ask, address in drop if not ask], desk.env)
    what = desks.label(taken[0]) if len(taken) == 1 else desks.plural(len(taken), "window")
    return {"taken": [{"address": r["address"], "id": r["id"], "class": clean(r["class"], True)[:80], "title": clean(r["title"], True)[:120]} for r in taken],
            "target": shown, "message": f"Brought {what} to workspace {shown}" if taken else "The assistant has no windows to bring over"}


def send(desk):
    """Park the focused window on the assistant's workspace without following it. Recorded as sent, so that it is the
    first to come back and is never closed as one of the assistant's own."""
    from wi import desk as desks
    arg, work = work_name(desk.cfg)
    row = next((r for r in desk.windows() if r["focused"]), None)
    if not row:
        raise WiError("no_match", "No window is focused.", "", NO_ANSWER)
    if row["workspace_name"] == work:
        raise WiError("nothing_to_do", "That window is already on the assistant's workspace.", "", NO_ANSWER)
    if row["workspace_name"].startswith("special:") or row["class"].lower() == APP:       # the chat would leave its overlay and be closed as a parked window
        raise WiError("nothing_to_do", "The assistant's own window and windows on a hidden workspace stay where they are.", "", NO_ANSWER)
    desk.dispatch("movetoworkspacesilent", f"{arg},address:{row['address']}")
    # A legacy ask can have opened this window. Sending it gives the user ownership,
    # so even close-opened with that ask's ID must leave it alone.
    old = [(a["id"], w["address"]) for a in asks.entries(desk.env) for w in a.get("windows", []) if w["address"] == row["address"]]
    if old:
        asks.drop_windows(old, desk.env)
    record(row, None, desk.env, sent=True)
    return {"window": row, "target": work, "message": f"Sent {desks.label(row)} to the {work} workspace"}
