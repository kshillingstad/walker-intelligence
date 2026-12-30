"""One floating Intelligence bar per Wayland monitor, sharing one read-only poll."""
import argparse
import os
from pathlib import Path
import signal
import sys
from threading import Thread

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
gi.require_version("GLibUnix", "2.0")
from gi.repository import Gdk, GLib, GLibUnix, Gsk, Gtk, Gtk4LayerShell as Layer, Pango

from panel import bar_model, theme
from wi import bar_processes, tmux_agents

# A tiled desktop keeps at least 1200 logical pixels beside the full task list.
ROWS_MIN_WIDTH = 1440
ROWS_WIDTH = 220
EDGE_MARGIN = 12
POPUP_GAP = 10

# Small strokes at logical pixel coordinates keep the icons sharp at every output scale.
ICONS = {
    "workspace": "M2 5Q2 3 4 3H16Q18 3 18 5V15Q18 17 16 17H4Q2 17 2 15ZM8 3V17M8 10H18",
    "back": "M9 4L3 10L9 16M3 10H17",
    "activity": "M1 10H5L8 3L12 17L15 10H19",
    "run": "M5 3L17 10L5 17Z",
    "waiting": "M8.5 3.5Q10 1 11.5 3.5L18 15Q19 17.5 16.5 17.5H3.5Q1 17.5 2 15ZM10 7V11M10 14V14.2",
    "processes": "M4 6Q4 4 6 4H14Q16 4 16 6V14Q16 16 14 16H6Q4 16 4 14ZM8 8H12V12H8Z"
                 "M7 1V4M13 1V4M7 16V19M13 16V19M1 7H4M1 13H4M16 7H19M16 13H19",
}


class Icon(Gtk.Widget):
    def __init__(self, name):
        super().__init__(width_request=20, height_request=20, valign=Gtk.Align.CENTER, css_classes=["symbol"])
        self.path = Gsk.Path.parse(ICONS[name])

    def do_snapshot(self, snapshot):
        stroke = Gsk.Stroke.new(1.65)
        stroke.set_line_cap(Gsk.LineCap.ROUND)
        stroke.set_line_join(Gsk.LineJoin.ROUND)
        snapshot.append_stroke(self.path, stroke, self.get_color())


def style(display):
    provider = Gtk.CssProvider()
    provider.load_from_string(theme.STYLE + Path(__file__).with_name("bar.css").read_text())
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    return provider


def column(spacing=0):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, valign=Gtk.Align.CENTER)


def rail_control(symbol, caption, count=None):
    box = Gtk.Overlay()
    stack = column(6)
    stack.set_margin_top(8)  # Keep the icon below the count, even for double digits.
    symbol.set_halign(Gtk.Align.CENTER)
    stack.append(symbol)
    stack.append(Gtk.Label(label=caption, css_classes=["caption"]))
    box.set_child(stack)
    if count is not None:
        box.add_overlay(Gtk.Label(label=str(count) if count < 100 else "99+", css_classes=["count"] if count else ["count", "zero"],
                                  halign=Gtk.Align.END, valign=Gtk.Align.START))
    return box


def control(icon, title, count=None, compact=False, right=False, rows=False):
    if right and not rows:
        caption = {"workspace": "Desk", "processes": "Stats"}.get(icon, title)
        return rail_control(Icon(icon), caption, count)
    box = Gtk.Box(spacing=11 if rows else 8, valign=Gtk.Align.CENTER, hexpand=rows)
    box.append(Icon(icon))
    if not compact:
        box.append(Gtk.Label(label=title, xalign=0, hexpand=rows))
    if count is not None:
        box.append(Gtk.Label(label=str(count), css_classes=["count"]))
    return box


class Processes:
    """Keep the popover and its scroll position intact while the list updates."""
    def __init__(self, right=False):
        self.right = right
        self.button = Gtk.MenuButton(direction=Gtk.ArrowType.LEFT if right else Gtk.ArrowType.UP,
                                     tooltip_text="Intelligence processes")
        position = Gtk.PositionType.LEFT if right else Gtk.PositionType.TOP
        self.popover = Gtk.Popover(has_arrow=False, position=position, css_classes=["processes"])
        self.popover.set_offset(*((-12, 0) if right else (0, -12)))
        self.button.set_popover(self.popover)
        content = column(10)
        content.append(Gtk.Label(label="Intelligence processes", xalign=0, css_classes=["heading"]))
        content.append(Gtk.Separator())
        self.body = column()
        content.append(Gtk.ScrolledWindow(child=self.body, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                          propagate_natural_height=True, min_content_width=298, max_content_height=290))
        self.popover.set_child(content)
        self.rows = []
        self.previous = None

    def update(self, processes, compact, rows=False):
        key = len(processes), compact, rows
        if self.previous != key:
            self.previous = key
            self.button.set_child(control("processes", "Processes", len(processes), compact, self.right, rows))
            self.button.set_tooltip_text(f"Intelligence processes · {len(processes)} tracked")
        while len(self.rows) > len(processes):
            self.body.remove(self.rows.pop()[0])
        if not processes:
            if not self.body.get_first_child():
                self.body.append(Gtk.Label(label="No tracked processes", css_classes=["meta"]))
            return
        if not self.rows and self.body.get_first_child():
            self.body.remove(self.body.get_first_child())
        for i, proc in enumerate(processes):
            if i == len(self.rows):
                row = Gtk.Box(spacing=14, css_classes=["row"])
                labels = [Gtk.Label(xalign=0, hexpand=True), Gtk.Label(css_classes=["meta"]),
                          Gtk.Label(xalign=1, width_chars=8, css_classes=["memory"])]
                for label in labels:
                    row.append(label)
                self.body.append(row)
                self.rows.append((row, *labels))
            _, name, pid, rss = self.rows[i]
            name.set_text(proc["name"])
            pid.set_text(f'PID {proc["pid"]}')
            rss.set_text(proc["detail"])


class Bar:
    def __init__(self, width, launch=None, *, right=False, monitor=None, layout="auto"):
        self.width, self.right, self.monitor, self.layout = width, right, monitor, layout
        self.launch = launch or self.desktop_action
        orientation = Gtk.Orientation.VERTICAL if right else Gtk.Orientation.HORIZONTAL
        self.strip = Gtk.Box(orientation=orientation, css_classes=["strip", "rail"] if right else ["strip"])
        self.workspace = Gtk.Button()
        self.workspace.connect("clicked", lambda _: self.open("workspace"))
        self.activity = Gtk.Button()
        self.activity.connect("clicked", lambda _: self.open("activity"))
        self.processes = Processes(right)
        self.tasks = Gtk.Box(orientation=orientation)
        for widget in (self.workspace, Gtk.Separator(), self.activity, self.tasks,
                       Gtk.Separator(), self.processes.button):
            self.strip.append(widget)
        self.previous = None

    def desktop_action(self, action, session):
        # Use the actual layer width, including any extra space needed by the host font.
        inset = self.strip.get_root().get_width() + EDGE_MARGIN + POPUP_GAP if self.right else None
        return bar_model.launch(action, session, monitor=self.monitor, inset=inset)

    def open(self, action, session=None):
        if not self.launch(action, session):
            print(f"wi-bar: could not launch {action}", file=sys.stderr)

    def task_group(self, state, count, items):
        """Keep both destinations in place as approvals and background jobs come and go."""
        waiting = state == "waiting"
        caption = "Review" if waiting else "Running"
        symbol = Icon("waiting" if waiting else "run")
        if count and not waiting:
            symbol = Gtk.Spinner(spinning=True, width_request=20, height_request=20)
        matches = [item for item in items if item["state"] == state]
        status = "awaiting approval" if waiting else "running"
        title = f"{count} {status}" if count else ("No approvals waiting" if waiting else "No running tasks")
        tooltip = "\n".join([title] + [item["title"] for item in matches])
        button = Gtk.Button(child=rail_control(symbol, caption, count), tooltip_text=tooltip,
                            css_classes=[state if count else "idle"], sensitive=bool(count))
        if count == 1 and len(matches) == 1:
            button.connect("clicked", lambda _: self.open("session", matches[0]["session"]))
        elif count:
            button.connect("clicked", lambda _: self.open("activity"))
        return button

    def task(self, item, chars):
        waiting = item["state"] == "waiting"
        status = "Needs approval" if waiting else "Running"
        symbol = Icon("waiting") if waiting else Gtk.Spinner(spinning=True, width_request=18, height_request=18)
        box = Gtk.Box(spacing=11 if self.rows else 10, valign=Gtk.Align.CENTER,
                      halign=Gtk.Align.FILL if self.rows else Gtk.Align.CENTER)
        if self.rows:
            symbol.set_size_request(20, 20)
            symbol.set_valign(Gtk.Align.CENTER)
        box.append(symbol)
        labels = column(1)
        labels.set_hexpand(self.rows)
        labels.append(Gtk.Label(label=item["title"], xalign=0, single_line_mode=True,
                                max_width_chars=1 if self.rows else chars, ellipsize=Pango.EllipsizeMode.END))
        labels.append(Gtk.Label(label=status, xalign=0, css_classes=["status"]))
        box.append(labels)
        button = Gtk.Button(child=box, tooltip_text=f'{item["title"]} · {status}', css_classes=[item["state"]])
        button.connect("clicked", lambda _: self.open("session", item["session"]))
        return button

    def update(self, data, processes):
        self.rows = self.right and (self.layout == "rows" or
                                   (self.layout != "compact" and self.width >= ROWS_MIN_WIDTH))
        compact = not self.right and self.width < 880
        self.processes.update(processes, compact, self.rows)
        if self.previous == (self.width, data):
            return
        self.previous = self.width, data
        if self.right:
            self.strip.set_css_classes(["strip", "rows" if self.rows else "rail"])
            self.strip.set_size_request(ROWS_WIDTH if self.rows else -1, -1)
        back, count = data["workspace"], data["windows"]
        self.workspace.set_child(control("back" if back else "workspace", "Back" if back else "Workspace",
                                         count or None, compact, self.right, self.rows))
        where = "Return to previous workspace" if back else "Visit assistant workspace"
        self.workspace.set_tooltip_text(f"{where} · {count} parked" if count else where)
        # Leave room for the fixed controls. On narrow displays Activity still reaches every task.
        space = self.width - (245 if compact else 480)
        items = data["active"] if self.right else data["active"][:max(0, space // 174)]
        waiting, running = data["waiting"], data["running"]
        agents, alerts = data.get("agent_count", 0), data.get("agent_alerts", 0)
        total = waiting + running + agents
        extra = total - len(items)
        badge = (total or None) if self.right else (f"+{extra}" if extra else None)
        self.activity.set_child(control("activity", "Activity", badge, compact, self.right, self.rows))
        tip = f"Activity · {waiting} awaiting approval · {running} running"
        if agents:
            tip += f"\nTerminal agents · {agents} tracked · {alerts} need attention"
        self.activity.set_tooltip_text(tip)
        if waiting or alerts:
            self.activity.add_css_class("waiting")
        else:
            self.activity.remove_css_class("waiting")
        while child := self.tasks.get_first_child():
            self.tasks.remove(child)
        if self.right and not self.rows:
            for state, total in (("waiting", waiting), ("running", running)):
                self.tasks.append(Gtk.Separator())
                self.tasks.append(self.task_group(state, total, items))
            return
        for item in items:
            self.tasks.append(Gtk.Separator())
            self.tasks.append(self.task(item, min(25, (space // len(items) - 56) // 9)))


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="dev.wi.Bar")
        self.bars = {}
        self.latest = None
        self.right = os.getenv("WI_BAR_EDGE") == "right"
        self.layout = os.getenv("WI_BAR_LAYOUT", "auto")

    def do_activate(self):
        if hasattr(self, "monitors"):
            return
        self.hold()  # A display may temporarily have no outputs during hotplug.
        display = Gdk.Display.get_default()
        style(display)
        self.monitors = display.get_monitors()
        self.monitors.connect("items-changed", self.sync)
        self.sync()
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, self.quit)
        self.poll()

    def sync(self, *_):
        connected = set(self.monitors)
        for monitor in self.bars.keys() - connected:
            win, _, handler = self.bars.pop(monitor)
            monitor.disconnect(handler)
            win.destroy()
        for monitor in connected - self.bars.keys():
            win = Gtk.ApplicationWindow(application=self, decorated=False, resizable=False, css_classes=["wi-bar"])
            Layer.init_for_window(win)
            Layer.set_namespace(win, "wi-bar")
            Layer.set_monitor(win, monitor)
            Layer.set_layer(win, Layer.Layer.TOP)
            Layer.set_keyboard_mode(win, Layer.KeyboardMode.NONE)
            edge = Layer.Edge.RIGHT if self.right else Layer.Edge.BOTTOM
            Layer.set_anchor(win, edge, True)
            Layer.set_margin(win, edge, EDGE_MARGIN)
            # Reserve the measured strip and gap along the selected edge only.
            Layer.auto_exclusive_zone_enable(win)
            bar = Bar(monitor.get_geometry().width, right=self.right, monitor=monitor.get_connector(),
                      layout=self.layout)
            win.set_child(bar.strip)
            self.bars[monitor] = win, bar, monitor.connect("notify::geometry", self.resize)
            if self.latest:
                bar.update(*self.latest)
                win.present()

    def resize(self, monitor, _):
        _, bar, _ = self.bars[monitor]
        bar.width = monitor.get_geometry().width
        if self.latest:
            bar.update(*self.latest)

    def poll(self):
        def read():
            try:
                agents = tmux_agents.snapshot(bar_model._child_env(os.environ))
                data = bar_model.snapshot(agents=agents), bar_processes.snapshot(agents=agents)
            except Exception as error:
                print(f"wi-bar: refresh failed ({type(error).__name__})", file=sys.stderr)
                data = None
            GLib.idle_add(self.refresh, data)
        Thread(target=read, daemon=True).start()
        return False

    def refresh(self, data):
        if data:
            self.latest = data
            for win, bar, _ in self.bars.values():
                bar.update(*data)
                if not win.get_visible():
                    win.present()
        # Only one worker can run at once, including when the engine is slow.
        GLib.timeout_add(1200 if data and data[0]["active"] else 2200, self.poll)
        return False


def main():
    parser = argparse.ArgumentParser(prog="wi-bar", description=__doc__)
    parser.add_argument("--version", action="version", version="wi-bar 0.1.0")
    parser.parse_args()
    GLib.set_prgname("wi-bar")
    if not Layer.is_supported():
        parser.error("a Wayland compositor with layer shell support is required")
    return App().run(["wi-bar"])


if __name__ == "__main__":
    sys.exit(main())
