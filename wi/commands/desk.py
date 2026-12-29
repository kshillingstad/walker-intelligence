"""wi desk: look at windows, focus or move one, switch workspaces and open web pages in Hyprland.

`open --background` puts the page on the assistant's own workspace, where everything it opens goes; `opened` and
`close-opened` list and close those windows, `steal` brings the newest to your workspace and `send` parks the focused
window there."""
import argparse
import sys

from wi import config, desk, deskwork, render
from wi.result import OK, USAGE, WiError, emit, envelope, fail

COLUMNS = {
    "monitors": [{"key": "name", "label": "MONITOR"}, {"key": "connector", "label": "PORT"}, {"key": "aliases", "label": "ALIASES"}, {"key": "mode", "label": "MODE"}, {"key": "scale", "label": "SCALE", "align": "right"},
                 {"key": "position", "label": "POSITION"}, {"key": "workspace", "label": "WORKSPACE"}],
    "workspaces": [{"key": "name", "label": "WORKSPACE"}, {"key": "monitor", "label": "MONITOR"}, {"key": "windows", "label": "WINDOWS", "align": "right"}],
    "opened": [{"key": "ask", "label": "ASK"}, {"key": "workspace", "label": "WS"}, {"key": "class", "label": "APP"}, {"key": "title", "label": "TITLE"},
               {"key": "id", "label": "ID"}, {"key": "question", "label": "QUESTION"}],
}


def parser():
    p = argparse.ArgumentParser(prog="wi desk", description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    for name in ("windows", "monitors", "workspaces"):
        s = sub.add_parser(name)
        if name == "windows":
            s.add_argument("--workspace")
            s.add_argument("--monitor")
    for name, selector in (("focus", True), ("move", True), ("open", False), ("go", False)):
        s = sub.add_parser(name)
        if selector:
            s.add_argument("selector", help="window ID, app:<text>, title:<text> or plain text")
        if name == "open":
            s.add_argument("url")
            s.add_argument("--new-window", action="store_true")
            s.add_argument("--background", action="store_true", help="put the window on the assistant's own workspace, without taking focus")
        if name in ("move", "open"):
            s.add_argument("--follow", action="store_true", help="switch to the window afterwards")
        s.add_argument("--workspace")
        s.add_argument("--monitor")
    sub.add_parser("opened", help="windows opened by asks and conversations that still exist, newest first")
    s = sub.add_parser("steal", help="bring the assistant's newest window to your workspace")
    s.add_argument("address", nargs="?", help="that window instead of the newest (0x…, as wi desk opened --json gives it)")
    s.add_argument("--all", action="store_true", help="bring all of them")
    sub.add_parser("send", help="park the focused window on the assistant's workspace")
    sub.add_parser("close-opened", help="close the windows asks opened, or one ask's").add_argument("id", nargs="?")
    for s in sub.choices.values():
        s.add_argument("--json", action="store_true")
    return p


def table_text(kind, rows, style):
    heading = render.heading(["Desktop", desk.plural(len(rows), kind[:-1])], style)
    return heading + "\n\n" + "\n".join(render.table(COLUMNS[kind], rows, style))


def run(argv, prog="desk", desk_factory=None):
    args = parser().parse_args(argv)
    style = render.style_for(sys.stdout)
    d = (desk_factory or desk.Desk)(cfg=config.load())
    op, meta = "desk." + args.action, None
    try:
        if args.action == "windows":
            value = desk.windows_result(d.windows(), d.monitors(), args.workspace, args.monitor)
            rows = value["windows"]
            text = render.heading(value["heading"], style) + "\n\n" + ("\n".join(desk.listing(rows, style)) if rows else value["empty"])
            value = {"heading": value["heading"], "windows": rows}
        elif args.action == "monitors":
            rows = d.monitors()
            show = [{"name": ("*" if m["focused"] else "") + m["label"], "connector": m["name"],
                     "aliases": ", ".join(m["aliases"]), "mode": f"{m['width']}x{m['height']}@{m['refresh']:g}",
                     "scale": f"{m['scale']:g}", "position": f"{m['x']},{m['y']}", "workspace": m["workspace_name"]} for m in rows]
            value, text = {"monitors": rows}, table_text("monitors", show, style)
        elif args.action == "workspaces":
            rows = sorted(d.workspaces(), key=lambda w: (w["id"] < 0, w["id"]))
            value, text = {"workspaces": rows}, table_text("workspaces", rows, style)
        elif args.action == "focus":
            value = desk.focus(d, args.selector)
            text = value["message"]
        elif args.action == "move":
            value = desk.move(d, args.selector, args.workspace, args.monitor, args.follow)
            text = value["message"]
        elif args.action == "opened":
            value = desk.opened(d)
            rows = [dict(w, question=w["question"][:60]) for w in value["windows"]]
            text = "\n".join(render.table(COLUMNS["opened"], rows, style)) if rows else "No windows opened by asks are open."
        elif args.action == "close-opened":
            value = desk.close_opened(d, args.id)
            text = value["message"]
        elif args.action in ("steal", "send"):
            value = deskwork.steal(d, args.all, args.address) if args.action == "steal" else deskwork.send(d)
            text = value["message"]
        elif args.action == "go":
            value = desk.go(d, args.workspace, args.monitor)
            text = value["message"]
        else:
            value = desk.open_url(d, args.url, args.workspace, args.monitor, args.new_window, args.follow, args.background)
            text = value["message"]
    except WiError as e:
        return fail(op, e, args.json, meta={"candidates": e.candidates} if hasattr(e, "candidates") else None)
    emit(envelope(op, value, meta=meta), args.json, text, style)
    return OK
