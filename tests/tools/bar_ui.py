"""Render the installed GTK controls on a private display. Never read live jobs or launch apps."""
from pathlib import Path
import sys
import time

from panel.bar import Bar, Gdk, GLib, Gtk, style

PROCESSES = [
    {"name": "Assistant", "pid": 1211, "detail": "81 MiB"},
    {"name": "Desktop memory", "pid": 720, "detail": "23 MiB"},
    {"name": "Chat engine", "pid": 1253, "detail": "192 MiB"},
]
SAMPLE = {
    "active": [
        {"state": "waiting", "title": "Organize downloads", "session": "ses_1", "kind": "chat"},
        {"state": "running", "title": "Summarize alerts", "session": "ses_2", "kind": "errand"},
    ],
    "windows": 2, "workspace": False, "waiting": 1, "running": 1, "more": 0,
}
IDLE = dict(SAMPLE, active=[], waiting=0, running=0, windows=0)


def settle(widget):
    # GTK ticks precede layout. Wait for a mapped, nonzero allocation to
    # survive a full frame, including the resize queued by a layout change.
    previous = None
    ready = False

    def tick(widget, clock):
        nonlocal previous, ready
        size = widget.get_width(), widget.get_height()
        ready = widget.get_mapped() and min(size) > 0 and size == previous
        previous = size
        return not ready

    callback = widget.add_tick_callback(tick)
    end = time.monotonic() + 5
    while not ready and time.monotonic() < end:
        if not GLib.MainContext.default().iteration(False):
            time.sleep(.002)
    if not ready:
        widget.remove_tick_callback(callback)
        raise AssertionError(f"{type(widget).__name__} layout timed out: mapped={widget.get_mapped()}, size={previous}")


def picture(widget, name):
    if len(sys.argv) > 1:
        snap = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(widget).snapshot(snap, widget.get_width(), widget.get_height())
        texture = widget.get_native().get_renderer().render_texture(snap.to_node(), None)
        assert texture.save_to_png(str(Path(sys.argv[1]) / f"{name}.png"))


def main():
    Gtk.init()
    style(Gdk.Display.get_default())
    actions = []
    ui = Bar(1440, lambda *args: actions.append(args) or True)
    win = Gtk.Window(decorated=False, resizable=False, child=ui.strip, css_classes=["wi-bar"])
    ui.update(SAMPLE, PROCESSES)
    win.present()
    settle(win)
    print("Activity", win.get_width(), win.get_height())
    assert 0 < win.get_height() <= 56
    picture(win, "tasks")
    ui.workspace.emit("clicked")
    ui.activity.emit("clicked")
    ui.tasks.get_first_child().get_next_sibling().emit("clicked")
    ui.tasks.get_last_child().emit("clicked")
    assert actions == [("workspace", None), ("activity", None), ("session", "ses_1"), ("session", "ses_2")]
    ui.processes.button.popup()
    settle(ui.processes.popover)
    assert ui.processes.popover.get_visible()
    picture(ui.processes.popover, "processes")
    ui.update(SAMPLE, PROCESSES[:1])
    assert len(ui.processes.rows) == 1
    assert ui.processes.popover.get_visible()
    ui.processes.button.popdown()
    ui.update(IDLE, [])
    settle(win)
    assert not ui.tasks.get_first_child() and not ui.processes.rows
    print("Idle", win.get_width(), win.get_height())
    picture(win, "idle")
    heavy = dict(SAMPLE, workspace=True, waiting=4, running=2, more=3,
                 active=[dict(item, title="a long <title> & more " * 5) for item in SAMPLE["active"] + SAMPLE["active"][:1]])
    for width in (1440, 1000, 760, 480, 320):
        ui.width = width
        ui.update(heavy, PROCESSES)
        settle(win)
        print("Narrow", width, win.get_width(), win.get_height())
        assert win.get_width() < width and win.get_height() <= 56
        if width == 760:
            picture(win, "narrow")
    win.destroy()
    actions.clear()
    rail = Bar(760, lambda *args: actions.append(args) or True, right=True)
    win = Gtk.Window(decorated=False, resizable=False, child=rail.strip, css_classes=["wi-bar"])
    rail.update(SAMPLE, PROCESSES)
    win.present()
    settle(win)
    print("Right rail", win.get_width(), win.get_height())
    assert win.get_width() == 58 and 430 <= win.get_height() <= 460
    height = win.get_height()
    assert rail.processes.popover.get_position() == Gtk.PositionType.LEFT
    picture(win, "right")
    approval = rail.tasks.get_first_child().get_next_sibling()
    assert "Organize downloads" in approval.get_tooltip_text()
    def captions(box):
        return [child.get_text() for child in box if child.has_css_class("caption")] + [
            text for child in box for text in captions(child)]
    assert captions(rail.strip) == ["Desk", "Activity", "Review", "Running", "Stats"]
    rail.workspace.emit("clicked")
    rail.activity.emit("clicked")
    approval.emit("clicked")
    rail.tasks.get_last_child().emit("clicked")
    assert actions == [("workspace", None), ("activity", None), ("session", "ses_1"), ("session", "ses_2")]
    rail.update(dict(heavy, windows=100), PROCESSES)
    settle(win)
    assert win.get_width() == 58 and win.get_height() == height
    assert captions(rail.strip)[0] == "Back"
    rail.tasks.get_first_child().get_next_sibling().emit("clicked")
    rail.tasks.get_last_child().emit("clicked")
    assert actions[-2:] == [("activity", None), ("activity", None)]
    rail.update(IDLE, [])
    settle(win)
    assert win.get_width() == 58 and win.get_height() == height
    assert captions(rail.strip) == ["Desk", "Activity", "Review", "Running", "Stats"]
    assert not rail.tasks.get_first_child().get_next_sibling().get_sensitive()
    assert not rail.tasks.get_last_child().get_sensitive()
    picture(win, "rail-idle")
    rail.update(dict(IDLE, agent_count=3, agent_alerts=1), [])
    settle(win)
    assert "3 tracked" in rail.activity.get_tooltip_text() and rail.activity.has_css_class("waiting")
    assert not rail.tasks.get_first_child().get_next_sibling().get_sensitive()
    assert win.get_width() == 58 and win.get_height() == height
    picture(win, "terminal-agents")
    # A change in logical resolution or scale switches layouts in place.
    rail.width = 1920
    rail.update(SAMPLE, PROCESSES)
    settle(win)
    print("Full rows", win.get_width(), win.get_height())
    assert win.get_width() == 220 and win.get_height() < 300
    assert not captions(rail.strip)
    picture(win, "rows")
    rail.tasks.get_first_child().get_next_sibling().emit("clicked")
    assert actions[-1] == ("session", "ses_1")
    rail.update(heavy, PROCESSES)
    settle(win)
    assert win.get_width() == 220
    picture(win, "rows-long")
    rail.width = 1280
    rail.update(SAMPLE, PROCESSES)
    settle(win)
    assert (win.get_width(), win.get_height()) == (58, height)
    win.destroy()


if __name__ == "__main__":
    main()
