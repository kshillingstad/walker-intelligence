"""Local, user-initiated picture actions. No web automation, HTTP server or assistant tools."""
import os
from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from panel import assistant_model as model
from wi import engine
from wi.result import WiError


def original(item):
    """Read at most one full-size texture for a user action. Inline previews are downscaled separately."""
    for path in dict.fromkeys((item.get("path"), item.get("cache"))):
        if not path or not os.path.isabs(path) or not os.path.isfile(path) or model.picture_refused(path):
            continue
        try:
            return Gdk.Texture.new_from_filename(path)
        except GLib.Error:
            continue
    raise WiError("not_found", "The original image is missing or unreadable.")


def open_external(item, browser, lookup=Gio.AppInfo.get_default_for_type):
    """Use the desktop's HTML application for local files. Its HTTP handler may accept only web URLs.

    Launching through the desktop entry preserves Flatpak's single-file forwarding. Never launch an
    executable, HTML or SVG masquerading as a picture. A deleted original can have a conversation copy.
    """
    for path in dict.fromkeys((item.get("path"), item.get("cache"))):
        if not path or not os.path.isabs(path) or os.path.islink(path) or not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as handle:
                mime = engine.sniff(handle.read(16))
            suffix = Path(path).suffix.lower()
            if not mime or engine.IMAGES[mime] != (".jpg" if suffix == ".jpeg" else suffix) or model.picture_refused(path):
                continue
        except OSError:
            continue
        target = "browser" if browser else "image viewer"
        try:
            app = lookup("text/html" if browser else mime, browser)
            if app and app.launch([Gio.File.new_for_path(path)], None):
                return
        except GLib.Error:
            pass
        raise WiError("unavailable", f"Could not open the {target}. Check your default apps or click the image to view it here.")
    raise WiError("not_found", "No readable local image with a matching file extension was found.")


class Preview:
    """Use the chat surface itself, including on a compositor's special workspace."""

    def __init__(self, win):
        self.win, self.picture = win, None
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False, css_classes=["picture-preview"])
        self.status = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, css_classes=["muted"])
        self.bar = Gtk.Box(spacing=6, css_classes=["picture-bar"])
        self.bar.append(self.status)

        def action(title, callback, tip):
            button = Gtk.Button(label=title, tooltip_text=tip, css_classes=["quiet"])
            button.connect("clicked", lambda _: callback())
            self.bar.append(button)
            return button

        self.zoom = action("1:1", self.toggle_zoom, "Switch between actual size and fit")
        self.copy = action("Copy image", self.copy_image, "Copy the full image to the desktop clipboard (Ctrl+C)")
        self.browser = action("Open in browser", lambda: self.picture.external(True), "Share this file with your browser")
        self.full = action("Fullscreen", lambda: win.key_fullscreen(), "Toggle fullscreen (F11)")
        self.close_button = action("Close", self.close, "Back to the conversation (Escape)")
        self.root.append(self.bar)
        self.fit = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN, vexpand=True)
        self.actual = Gtk.Picture(can_shrink=False, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.scroll = Gtk.ScrolledWindow(child=self.actual, vexpand=True, visible=False)
        self.root.append(self.fit)
        self.root.append(self.scroll)
        win.over.add_overlay(self.root)
        win.win.connect("notify::fullscreened", lambda *_: self.full.set_label(
            "Exit fullscreen" if win.win.is_fullscreen() else "Fullscreen"))

    def open(self, picture):
        if self.picture:
            return
        self.picture, self.was_full = picture, self.win.win.is_fullscreen()
        self.status.set_text("Loading image…")
        self.zoom.set_sensitive(False)
        self.copy.set_sensitive(False)
        self.win.over.get_child().set_sensitive(False)
        self.root.set_visible(True)
        self.close_button.grab_focus()

        def loaded(texture, error):
            if self.picture is not picture:
                return
            if error:
                self.close()
                return self.win.say(error.message)
            self.fit.set_paintable(texture)
            self.status.set_text(f"{texture.get_width()} × {texture.get_height()}")
            self.zoom.set_sensitive(True)
            self.copy.set_sensitive(True)

        self.win.work(lambda: original(picture.item), loaded)

    def toggle_zoom(self):
        zoom = self.fit.get_visible()
        self.actual.set_paintable(self.fit.get_paintable() if zoom else None)
        self.fit.set_visible(not zoom)
        self.scroll.set_visible(zoom)
        self.zoom.set_label("Fit" if zoom else "1:1")

    def copy_image(self):
        if texture := self.fit.get_paintable():
            self.status.set_text("Image copied" if self.win.copy_image(texture) else "Copy failed")

    def close(self):
        if not self.picture:
            return
        self.picture = None
        if self.scroll.get_visible():
            self.toggle_zoom()
        self.fit.set_paintable(None)
        self.root.set_visible(False)
        self.win.over.get_child().set_sensitive(True)
        if self.was_full != self.win.win.is_fullscreen():
            self.win.key_fullscreen()
        self.win.entry.grab_focus()
        self.win.visibility_changed()
