"""A Hyprland Activity popup for the right-hand WI rail."""
import json
import os
import subprocess
from threading import Thread

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, GLib, Gtk, Gtk4LayerShell as Layer, Pango

from panel import bar_model, theme
from wi.asks import SESSION

# Keep the popup's GTK settings out of child processes.
for key in ("LD_PRELOAD", "GI_TYPELIB_PATH", "PYTHONPATH", "WI_ACTIVITY"):
    os.environ.pop(key, None)


def read_activity():
    try:
        raw = subprocess.check_output(["wi", "asks", "--activity"], timeout=2)
        return json.loads(raw)["items"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None


def activate(app):
    if window := app.get_active_window():
        window.close()
        return

    win = Gtk.ApplicationWindow(application=app, decorated=False)
    Layer.init_for_window(win)
    connector = os.environ.pop("WI_ACTIVITY_MONITOR", None)
    for monitor in win.get_display().get_monitors():
        if connector and monitor.get_connector() == connector:
            Layer.set_monitor(win, monitor)
            break
    Layer.set_namespace(win, "wi-activity")
    Layer.set_layer(win, Layer.Layer.OVERLAY)
    for edge in (Layer.Edge.LEFT, Layer.Edge.RIGHT, Layer.Edge.TOP, Layer.Edge.BOTTOM):
        Layer.set_anchor(win, edge, True)
    # Cover reserved pixels so another click on Activity lands on the backdrop.
    Layer.set_exclusive_zone(win, -1)
    Layer.set_keyboard_mode(win, Layer.KeyboardMode.EXCLUSIVE)

    css = Gtk.CssProvider()
    css.load_from_string(theme.STYLE + """
        window { background: transparent; }
        .card { background: @wi_base00; color: @wi_base06; padding: 16px;
                border-radius: 16px; border: 1px solid @wi_base03; }
        .heading { font-size: 18px; font-weight: bold; }
        .waiting { color: @wi_base0A; }
        .running { color: @wi_base0C; }
    """)
    Gtk.StyleContext.add_provider_for_display(win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    root = Gtk.Box()
    win.set_child(root)
    inset = int(os.environ.pop("WI_ACTIVITY_INSET", "80"))
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=["card", "brief"],
                   halign=Gtk.Align.END, valign=Gtk.Align.CENTER, hexpand=True, margin_end=inset)
    root.append(card)

    def outside(_gesture, _count, x, y):
        hit = root.pick(x, y, Gtk.PickFlags.DEFAULT)
        if hit is None or (hit != card and not hit.is_ancestor(card)):
            win.close()

    click = Gtk.GestureClick(propagation_phase=Gtk.PropagationPhase.CAPTURE)
    click.connect("released", outside)
    # On a secondary output Hyprland can deliver the first stationary
    # release to the window outside the root widget's bounds.
    win.add_controller(click)
    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", lambda _, key, *_args: win.close() if key == Gdk.KEY_Escape else False)
    win.add_controller(keys)

    def launch(_button, action, session=None):
        if bar_model.launch(action, session):
            win.close()

    header = Gtk.Box(spacing=12)
    header.append(Gtk.Label(label="Activity", css_classes=["heading"], xalign=0, hexpand=True))
    chat = Gtk.Button(label="Open chat")
    chat.connect("clicked", launch, "activity")
    header.append(chat)
    card.append(header)
    scroll = Gtk.ScrolledWindow(width_request=366, max_content_height=390, propagate_natural_height=True,
                                hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroll.set_child(Gtk.Label(label="Loading…"))
    card.append(scroll)
    win.present()

    def render(items):
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        states = {"waiting": "Review", "running": "Running", "recent": "Recent"}
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            state, session = item.get("state"), item.get("session")
            if state not in states or not isinstance(session, str) or not SESSION.fullmatch(session):
                continue
            title = " ".join(str(item.get("title") or "Chat").split())
            row = Gtk.Box(spacing=10)
            row.append(Gtk.Label(label=states[state], css_classes=[state], width_chars=8, xalign=0))
            row.append(Gtk.Label(label=title, ellipsize=Pango.EllipsizeMode.END, xalign=0, hexpand=True))
            button = Gtk.Button(child=row, tooltip_text=title)
            button.connect("clicked", launch, "session", session)
            rows.append(button)
        if not rows.get_first_child():
            rows.append(Gtk.Label(label="No recent chats" if items is not None else "Activity unavailable"))
        scroll.set_child(rows)

    Thread(target=lambda: GLib.idle_add(render, read_activity()), daemon=True).start()


if __name__ == "__main__":
    app = Gtk.Application(application_id="org.example.WIActivity")
    app.connect("activate", activate)
    app.run()
