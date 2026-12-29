"""Look at, focus, move and open things on the desktop through Hyprland's own IPC (hyprctl).

Deliberately small: no kill, exec or input injection, no screenshots, and the only windows it closes are ones an ask
opened through it. Every hyprctl call is a fixed argv list; window titles and selectors are only ever compared in
Python, and a window reaches hyprctl only as a resolved address.
"""
import json
import os
import re
import subprocess
import time
import unicodedata
from urllib.parse import urlsplit

from wi import asks, deskwork
from wi.render import CONTROLS, Style, clean, table
from wi.result import FAILURE, NO_ANSWER, UNAVAILABLE, USAGE, WiError

ADDRESS = re.compile(r"0x[0-9a-f]{1,16}")
NAME, BACKGROUND = re.compile(r"[A-Za-z0-9_-]{1,32}"), re.compile(r"(special:)?[A-Za-z0-9_-]{1,32}")
SELECTOR_LIMIT, URL_LIMIT, TITLE_WIDTH, CANDIDATE_LIMIT, OPEN_WAIT, RECORD_WAIT = 100, 2000, 60, 20, 6.0, 2.0
WORK = "assistant-work"         # a named regular workspace: nothing lands there by accident, and it can be looked at like any other
COLUMNS = [{"key": "mark", "label": ""}, {"key": "ws", "label": "WS"}, {"key": "monitor", "label": "MONITOR"},
           {"key": "app", "label": "APP"}, {"key": "title", "label": "TITLE"}, {"key": "id", "label": "ID"}]


def hyprctl(argv, timeout=5):
    """Run one fixed hyprctl argv and return stdout. Anything but a running Hyprland is a typed error."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError:
        raise WiError("desk_unavailable", "hyprctl is not installed or not on PATH.", "wi desk needs Hyprland.", UNAVAILABLE) from None
    except (subprocess.TimeoutExpired, OSError):
        raise WiError("desk_unavailable", "Hyprland did not answer.", "", UNAVAILABLE) from None
    out = done.stdout.decode("utf-8", "replace")
    if done.returncode:
        raise WiError("desk_unavailable", "Hyprland refused the request.", clean(done.stderr.decode("utf-8", "replace")[:200], True), UNAVAILABLE)
    return out


def launch(argv):
    """Start the browser detached with a fixed argv. It outlives wi and never sees its terminal."""
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        raise WiError("desk_browser_missing", f"{clean(argv[0], True)} could not start: {clean(e.strerror or e, True)}.",
                      "Set programs.workstation-intelligence.terminal.desk.browser, or desk_browser in the wi config.", UNAVAILABLE) from None


class Desk:
    def __init__(self, runner=None, launcher=None, env=None, cfg=None, sleep=time.sleep, clock=time.monotonic):
        self.runner, self.launcher, self.sleep, self.clock = runner or hyprctl, launcher or launch, sleep, clock
        self.env = os.environ if env is None else env
        self.cfg = cfg or {}

    def call(self, *args):
        if not self.env.get("HYPRLAND_INSTANCE_SIGNATURE"):
            raise WiError("desk_unavailable", "Hyprland is not running in this session.", "HYPRLAND_INSTANCE_SIGNATURE is not set.", UNAVAILABLE)
        return self.runner(["hyprctl", *args])

    def json(self, what):
        try:
            value = json.loads(self.call(what, "-j"))
        except ValueError:
            raise WiError("desk_unavailable", f"Hyprland returned an unreadable {what} answer.", "", UNAVAILABLE) from None
        return value

    def dispatch(self, *args):
        if (answer := self.call("dispatch", *args).strip()) != "ok":
            raise WiError("desk_failed", "Hyprland did not accept that: " + clean(answer, True)[:120], "", FAILURE)

    def active(self):
        value = self.json("activewindow")
        return value.get("address") if isinstance(value, dict) else None

    def windows(self):
        rows = build_windows(self.json("clients"), self.json("monitors"), self.active())
        labels = {m["name"]: m["label"] for m in self.monitors()}
        for row in rows:
            row["monitor_label"] = labels.get(row["monitor"], row["monitor"])
        return rows

    def monitors(self):
        rows = [monitor_row(m) for m in as_list(self.json("monitors"))]
        return name_monitors(rows, self.cfg.get("desk_monitors") or {})

    def workspaces(self):
        return [workspace_row(w) for w in as_list(self.json("workspaces"))]


def as_list(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def ident(value):
    return value.get("id") if isinstance(value.get("id"), int) and not isinstance(value.get("id"), bool) else 0


def build_windows(clients, monitors, active):
    names = {ident(m): str(m.get("name", "")) for m in as_list(monitors)}
    rows = []
    for c in as_list(clients):
        address, ws = c.get("address"), c.get("workspace") if isinstance(c.get("workspace"), dict) else {}
        if not isinstance(address, str) or not ADDRESS.fullmatch(address) or c.get("mapped") is False:
            continue
        at, size = (list(c.get("at") or [0, 0]) + [0, 0])[:2], (list(c.get("size") or [0, 0]) + [0, 0])[:2]
        rows.append({"address": address, "class": str(c.get("class", "")), "title": str(c.get("title", "")), "pid": c.get("pid"),
                     "workspace_id": ident(ws), "workspace_name": str(ws.get("name", "")), "monitor": names.get(c.get("monitor"), ""),
                     "floating": c.get("floating") is True, "fullscreen": bool(c.get("fullscreen")), "focused": address == active,
                     "x": at[0], "y": at[1], "width": size[0], "height": size[1]})
    rows.sort(key=lambda r: (r["monitor"], r["workspace_id"], r["x"], r["y"], r["address"]))
    n = 6
    while n < 16 and len({r["address"][-n:] for r in rows}) < len(rows):
        n += 1
    for r in rows:
        r["id"] = r["address"][-n:]
    return rows


def monitor_row(m):
    ws = m.get("activeWorkspace") if isinstance(m.get("activeWorkspace"), dict) else {}
    return {"name": str(m.get("name", "")), "make": clean(str(m.get("make") or ""), True)[:60],
            "model": clean(str(m.get("model") or ""), True)[:60], "description": clean(str(m.get("description") or ""), True)[:120],
            "width": m.get("width"), "height": m.get("height"), "scale": m.get("scale"),
            "refresh": round(m.get("refreshRate") or 0, 1), "x": m.get("x"), "y": m.get("y"), "focused": m.get("focused") is True,
            "workspace_id": ident(ws), "workspace_name": str(ws.get("name", ""))}


def brand(m):
    """A name a person recognises: the maker's first word and the model, such as "Dell AW3423DWF"."""
    maker = (m.get("make") or "").split(" ")[0]
    return " ".join(filter(None, [maker, m.get("model")])) or m["name"]


def matches(m, text):
    hay = " ".join([m["name"], m.get("make", ""), m.get("model", ""), m.get("description", ""), brand(m)]).lower()
    return text.lower() in hay


def name_monitors(rows, aliases):
    """Give each monitor a label: your alias for it if you set one, else its brand and model."""
    for m in rows:
        m["aliases"] = sorted(a for a, what in aliases.items() if what.lower() == m["name"].lower() or matches(m, what))
        m["label"] = m["aliases"][0] if m["aliases"] else brand(m)
    return rows


def workspace_row(w):
    return {"id": ident(w), "name": str(w.get("name", "")), "monitor": str(w.get("monitor", "")), "windows": w.get("windows") or 0}


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def show(row):
    title = clean(row["title"], True)
    title = title if len(title) <= TITLE_WIDTH else title[:TITLE_WIDTH - 1] + "…"
    return {"mark": "*" if row["focused"] else "", "ws": row["workspace_name"], "monitor": row.get("monitor_label") or row["monitor"],
            "app": row["class"],
            "title": title, "id": row["id"]}


def listing(rows, style=None):
    return table(COLUMNS, [show(r) for r in rows], style or Style())


def label(row):
    title = clean(row["title"], True)
    return f"{clean(row['class'], True)} · “{title if len(title) <= TITLE_WIDTH else title[:TITLE_WIDTH - 1] + '…'}”"


def windows_result(rows, monitors, workspace=None, monitor=None):
    wanted = monitor_arg(monitor, monitors)["name"] if monitor is not None else None
    rows = [r for r in rows if (workspace is None or str(r["workspace_name"]) == str(workspace) or str(r["workspace_id"]) == str(workspace))
            and (wanted is None or r["monitor"] == wanted)]
    return {"heading": ["Desktop", plural(len(monitors), "monitor"), plural(len(rows), "window")], "windows": rows,
            "empty": "No windows are open."}


def check_selector(selector):
    text = selector.strip() if isinstance(selector, str) else ""
    if not text or len(text) > SELECTOR_LIMIT or any(unicodedata.category(c).startswith("C") or CONTROLS.match(c) for c in text):
        raise WiError("invalid_argument", f"A window selector is 1 to {SELECTOR_LIMIT} printable characters.",
                      "Use an ID from `wi desk windows`, app:<text>, title:<text> or plain text.", USAGE)
    return text


def match(rows, kind, text):
    low = text.lower()
    if kind == "id":
        digits = low.removeprefix("0x")
        return [r for r in rows if re.fullmatch(r"[0-9a-f]{6,16}", digits) and r["address"][2:].endswith(digits)]
    key = "class" if kind == "app" else "title"
    return [r for r in rows if low in r[key].lower()]


def candidates_error(code, message, rows):
    shown = rows[:CANDIDATE_LIMIT]
    hint = "\n".join(listing(shown)) + ("\n…" if len(rows) > len(shown) else "") + "\nChoose one by ID, or narrow it with app: or title:."
    error = WiError(code, message, hint, NO_ANSWER)
    error.candidates = shown
    return error


def resolve(rows, selector):
    """Exactly one window or a typed exit-1 error carrying the candidates. The first kind with any match decides."""
    text = check_selector(selector)
    prefixed = re.match(r"(app|title|id):(.*)", text, re.I | re.S)
    kinds, text = ([prefixed[1].lower()], prefixed[2].strip()) if prefixed else (["id", "app", "title"], text)
    if not text:
        raise WiError("invalid_argument", "The selector is empty after its prefix.", "", USAGE)
    for kind in kinds:
        if found := match(rows, kind, text):
            break
    shown = clean(text, True)[:40]
    if not found:
        raise candidates_error("no_match", f"No window matches “{shown}”.", rows)
    if len(found) > 1:
        raise candidates_error("ambiguous", f"{len(found)} windows match “{shown}”.", found)
    return found[0]


def workspace_arg(value, known):
    """A dispatcher workspace argument: 1..99, or the name of an existing named workspace."""
    text = str(value).strip()
    if re.fullmatch(r"[0-9]{1,2}", text) and 1 <= int(text) <= 99:
        return str(int(text)), f"workspace {int(text)}"
    if NAME.fullmatch(text) and not text.isdigit() and text in {w["name"] for w in known}:
        return "name:" + text, f"workspace {text}"
    raise WiError("invalid_argument", f"“{clean(text, True)[:40]}” is not a workspace.", "Use a number from 1 to 99, or an existing workspace name.", USAGE)


def monitor_arg(value, monitors):
    """One monitor by your alias, its connector (DP-2), or any part of its brand, model or description."""
    text = clean(str(value), True).strip()[:80]
    known = "Monitors: " + ", ".join(f"{m.get('label') or m['name']} ({m['name']})" for m in monitors)
    if not text:
        raise WiError("invalid_argument", "Name a monitor.", known, USAGE)
    for exact in (lambda m: text.lower() in (a.lower() for a in m.get("aliases", [])), lambda m: m["name"].lower() == text.lower(),
                  lambda m: (m.get("label") or "").lower() == text.lower()):
        if found := [m for m in monitors if exact(m)]:
            return found[0]
    found = [m for m in monitors if matches(m, text)]
    if len(found) == 1:
        return found[0]
    problem = "matches more than one monitor" if found else "is not a monitor"
    raise WiError("invalid_argument", f"“{text[:40]}” {problem}.", known, USAGE)


def target(desk, workspace, monitor):
    """Resolve --workspace or --monitor into (dispatcher workspace argument, description) before anything is dispatched."""
    if (workspace is None) == (monitor is None):
        raise WiError("invalid_argument", "Give exactly one of --workspace or --monitor.", "", USAGE)
    if workspace is not None:
        return workspace_arg(workspace, desk.workspaces())
    mon = monitor_arg(monitor, desk.monitors())
    return str(mon["workspace_id"]), f"{mon['label']} (workspace {mon['workspace_name']})"


def focus(desk, selector):
    row = resolve(desk.windows(), selector)
    desk.dispatch("focuswindow", "address:" + row["address"])
    return {"window": row, "message": f"Focused {label(row)} on workspace {row['workspace_name']}"}


def move(desk, selector, workspace=None, monitor=None, follow=False):
    row = resolve(desk.windows(), selector)
    dest, where = target(desk, workspace, monitor)
    desk.dispatch("movetoworkspace" if follow else "movetoworkspacesilent", f"{dest},address:{row['address']}")
    return {"window": row, "target": where, "follow": follow,
            "message": f"Moved {label(row)} to {where}" + (" and followed it" if follow else "")}


def go(desk, workspace=None, monitor=None):
    if (workspace is None) == (monitor is None):
        raise WiError("invalid_argument", "Give exactly one of --workspace or --monitor.", "", USAGE)
    if workspace is not None:
        dest, where = workspace_arg(workspace, desk.workspaces())
        desk.dispatch("workspace", dest)
        return {"target": where, "message": f"Switched to {where}"}
    mon = monitor_arg(monitor, desk.monitors())
    desk.dispatch("focusmonitor", mon["name"])
    return {"target": mon["label"], "message": f"Focused {mon['label']}"}


def check_url(url):
    ok = isinstance(url, str) and 0 < len(url) <= URL_LIMIT and not any(c.isspace() or unicodedata.category(c).startswith("C") or CONTROLS.match(c) for c in url)
    try:
        parts = urlsplit(url) if ok else None
        if parts:
            _ = parts.port                 # urlsplit validates the port only when it is read
    except ValueError:                     # malformed host, IPv6 brackets or port
        parts = None
    if not parts or parts.scheme not in ("http", "https") or not parts.hostname or not url.startswith(parts.scheme + "://"):
        raise WiError("invalid_argument", "Only http and https addresses without spaces or control characters can be opened.",
                      f"At most {URL_LIMIT} characters, for example: wi desk open https://example.org", USAGE)
    return url


def browser_argv(cfg, new_window):
    return list((new_window and cfg.get("desk_browser_new_window")) or cfg.get("desk_browser") or ["xdg-open"])


def background_arg(cfg):
    """The dispatcher argument and description of the assistant's own workspace, where the windows it opens go."""
    name = cfg.get("desk_work_workspace") or WORK
    if not isinstance(name, str) or not BACKGROUND.fullmatch(name):
        raise WiError("invalid_config", "desk_work_workspace is not a workspace name.",
                      "Use letters, digits, _ and -, at most 32, optionally after special:.", USAGE)
    return name if name.startswith("special:") or name.isdigit() else "name:" + name, f"the {name.removeprefix('special:')} workspace"


def ask_id(env):
    """The ask this command works for, set by the agent for its commands; "" for anything else."""
    value = env.get("WI_ASK_ID") or ""
    return value if asks.ID.fullmatch(value) else ""


def open_url(desk, url, workspace=None, monitor=None, new_window=False, follow=False, background=False, origin=None, front=False):
    """Open a page. The browser makes the window, not our child, so the new one is found by comparing the window list
    before and after: to move it (silently for --background, so focus and the visible workspace stay), and to record
    it in the ask this runs for, or else (a background window) with the conversation in `origin`. `front` only focuses
    the new window: it is the user's from the start and is not recorded."""
    check_url(url)
    if background and (workspace is not None or monitor is not None or follow):
        raise WiError("invalid_argument", "--background cannot be combined with --workspace, --monitor or --follow.", "", USAGE)
    placed, ask = background or workspace is not None or monitor is not None, "" if front else ask_id(desk.env)
    dest = background_arg(desk.cfg) if background else target(desk, workspace, monitor) if placed else None     # validate before anything is launched
    try:
        before = {r["address"] for r in desk.windows()} if placed or ask or front else set()
    except WiError:
        if placed:
            raise
        ask, front = "", False      # no Hyprland: a plain open still works, there is just nothing to record
    new_window = new_window or background           # a tab in a window the user is looking at cannot be moved away
    argv = browser_argv(desk.cfg, new_window) + [url]
    desk.launcher(argv)
    shown = clean(url, True)
    shown = shown if len(shown) <= TITLE_WIDTH else shown[:TITLE_WIDTH - 1] + "…"
    result = {"url": url, "browser": argv[0], "new_window": new_window, "moved": False, "message": f"Opened {shown}"}
    if not (placed or ask or front):
        return result
    deadline, new = desk.clock() + (OPEN_WAIT if placed or front else RECORD_WAIT), []
    try:
        while True:
            new = [r for r in desk.windows() if r["address"] not in before]
            if new or desk.clock() >= deadline:
                break
            desk.sleep(0.4)
    except WiError:
        if placed:
            raise
    if not new:
        if placed:
            result["message"] += "; the browser reused an existing window, so it was not moved"
        return result
    if len(new) > 1:
        result["message"] += ". Since multiple windows appeared, I left them in place and recorded none."
        return result
    row = new[0]
    if front:
        desk.dispatch("focuswindow", "address:" + row["address"])
        result.update(window=row, message=f"Opened {shown} in front of the user")
    if placed:
        desk.dispatch("movetoworkspace" if follow else "movetoworkspacesilent", f"{dest[0]},address:{row['address']}")
        result.update(moved=True, window=row, target=dest[1], message=f"Opened {shown} and moved its window to {dest[1]}")
    if ask:
        asks.add_window(ask, row, desk.env)
    elif background:
        deskwork.record(row, origin, desk.env)
    return result


def recorded(desk, ident=None):
    """(ask, recorded window, live window or None) for every window asks opened, or one ask's."""
    if ident is not None and not (isinstance(ident, str) and asks.ID.fullmatch(ident)):
        raise WiError("invalid_argument", "An ask id is 8 lowercase hex characters.", "See wi asks.", USAGE)
    found = [a for a in asks.entries(desk.env) if ident in (None, a["id"])]
    if ident is not None and not found:
        raise WiError("not_found", "No such ask. It may have expired.", "See wi asks.", USAGE)
    found += deskwork.groups(desk.env) if ident is None else []           # what conversations opened, and what the user sent over
    live = {r["address"]: r for r in desk.windows()} if any(a.get("windows") for a in found) else {}
    return [(a, w, live.get(w["address"])) for a in found for w in a.get("windows") or []]


def opened_row(ask, window, row):
    title = clean(row["title"], True)
    return {"ask": ask["id"], "question": ask["question"], "address": row["address"], "id": row["id"], "class": clean(row["class"], True)[:80],
            "title": title if len(title) <= TITLE_WIDTH else title[:TITLE_WIDTH - 1] + "…", "workspace": clean(row["workspace_name"], True)[:40],
            "opened": window["opened"], "conversation": window.get("session", ""), "sent": window.get("sent") is True}


def opened(desk):
    """Windows opened by asks and conversations (and sent to the assistant's workspace) that still exist, newest
    first. Reads only."""
    _, work = deskwork.work_name(desk.cfg)
    rows = sorted((opened_row(a, w, row) for a, w, row in recorded(desk)
                   if row and deskwork.same(w, row) and (a["id"] or row["workspace_name"] == work)), key=lambda r: -r["opened"])
    return {"windows": rows, "message": f"{plural(len(rows), 'window')} opened by asks"}


def close_opened(desk, ident=None):
    """Ask windows that asks opened to close (closewindow, as a click on the close button; never a kill). An address
    whose class or process is no longer the recorded one belongs to something else now and is left alone, and so is a
    window the user sent to the assistant's workspace. One a conversation opened that is no longer on that workspace was
    moved by the user: it is theirs, forgotten and not closed."""
    _, work = deskwork.work_name(desk.cfg)
    closed, skipped, forget = [], [], []
    for ask, window, row in recorded(desk, ident):
        if window.get("sent") and row:
            continue
        forget.append((ask["id"], window["address"]))
        same = row and deskwork.same(window, row) and ADDRESS.fullmatch(row["address"])
        if same and (ask["id"] or row["workspace_name"] == work):
            desk.dispatch("closewindow", "address:" + row["address"])
            closed.append(opened_row(ask, window, row))
        elif row and not same:
            skipped.append(opened_row(ask, window, row))
    asks.drop_windows(forget, desk.env)
    deskwork.forget([address for ask, address in forget if not ask], desk.env)
    message = f"Closed {plural(len(closed), 'window')}" if closed or skipped else "No windows opened by asks are open"
    return {"closed": closed, "skipped": skipped,
            "message": message + (f"; left {len(skipped)} that now belong to another application" if skipped else "")}
