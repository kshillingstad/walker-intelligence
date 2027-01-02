"""Local, user-initiated picture actions. No web automation, HTTP server or assistant tools."""
import os
from pathlib import Path
from threading import Event, Thread

from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from panel import assistant_model as model
from panel import image_retry
from wi import engine, model_guide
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


class ImageClipboard:
    """Offer only PNG pixels. A concrete GdkMemoryTexture can stay local to GTK,
    and some clipboard managers treat the generic texture's text/ico as text.
    """

    def __init__(self, window):
        self.clipboard = window.get_clipboard()
        self.pending = self.source = None

    def copy(self, source, done):
        """Copy a loaded preview texture or read an inline picture's original on demand."""
        if self.source is source and self.pending and not self.pending.is_cancelled():
            return  # Key repeat should not start another full-resolution encode.
        # Compression can take a while. Never replace a newer copy, even one from another app.
        self.source = source
        job = self.pending = Gio.Cancellable()
        changed = self.clipboard.connect("changed", lambda _: job.cancel())

        def publish(png, error):
            self.clipboard.disconnect(changed)
            if job is not self.pending:
                return
            self.pending = self.source = None
            if job.is_cancelled():
                return done("Clipboard changed. Copy the image again.")
            if error:
                return done(error)
            provider = Gdk.ContentProvider.new_for_bytes("image/png", png)
            done("" if self.clipboard.set_content(provider) else "Could not copy the image.")

        def encode():
            try:
                texture = source if isinstance(source, Gdk.Texture) else original(source)
                png = texture.save_to_png_bytes()
            except WiError as error:
                GLib.idle_add(publish, None, error.message)
            except (GLib.Error, TypeError, ValueError):
                GLib.idle_add(publish, None, "Could not copy the image.")
            else:
                GLib.idle_add(publish, png, "")

        Thread(target=encode, daemon=True).start()


class StyleControls:
    """One local adapter for the chosen renderer, independent of reference strength."""

    def __init__(self, win):
        self.win, self.ident, self.missing, self.updating = win, None, False, False
        self.entries, self.key = [], None
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
        self.root.append(Gtk.Label(label="Style (LoRA)", xalign=0, css_classes=["muted"]))
        self.picker = Gtk.DropDown(tooltip_text="Only adapters for the selected image model are shown")
        self.picker.connect("notify::selected", self.choose)
        self.root.append(self.picker)
        self.row = Gtk.Box(spacing=10)
        self.row.append(Gtk.Label(label="Strength", xalign=0))
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.05, 1.5, 0.05)
        self.scale.set_hexpand(True)
        self.scale.set_digits(2)
        self.scale.set_draw_value(True)
        self.scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.scale.set_tooltip_text("Higher values increase the style’s influence")
        self.row.append(self.scale)
        self.root.append(self.row)
        self.hint = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["muted"])
        self.root.append(self.hint)
        self.root.append(Gtk.Separator())

    def recipe(self):
        return {"lora": self.ident, "lora_strength": round(self.scale.get_value(), 2)} if self.ident else {}

    def advice(self, label):
        style = next((s for s in self.entries if s["label"] == label), None)
        if style:
            return model_guide.style(style)
        return "Use the image model without a style adapter." if label == "None" else ""

    def restore(self, recipe=None):
        style = model.image_style(recipe)
        self.ident = style.get("lora")
        if self.ident:
            self.scale.set_value(style["lora_strength"])
        self.refresh()

    def refresh(self):
        entries = self.win.presets.get("loras", {}).get(self.win.preset, [])
        if self.key == (entries, self.ident):
            return
        self.key = entries, self.ident
        self.entries = entries
        selected = next((i for i, s in enumerate(entries, 1) if s["id"] == self.ident), 0)
        self.missing = bool(self.ident and not selected)
        self.root.set_visible(bool(entries or self.ident))
        labels = ["None"] + [s["label"] for s in entries]
        if self.missing:
            labels.append("Unavailable · choose a style")
            selected = len(entries) + 1
        self.updating = True
        if self.picker.get_model() is None or self.labels != labels:
            self.labels = labels
            # A selection can retire the unavailable row. Swapping the entire model
            # inside notify::selected would free GTK's active selection object.
            current = self.picker.get_model()
            if current is not None and current.get_n_items() == len(labels) + 1 and not self.missing and all(
                    current.get_string(i) == label for i, label in enumerate(labels)):
                current.remove(len(labels))
            else:
                self.picker.set_model(Gtk.StringList.new(labels))
        self.picker.set_selected(selected)
        self.updating = False
        self.row.set_visible(bool(self.ident and not self.missing))
        trigger = entries[selected - 1].get("trigger") if selected and not self.missing else ""
        self.picker.set_tooltip_text(self.advice(labels[selected]) or "Choose a compatible style")
        self.hint.set_text(f"Adds “{trigger}” when rendering." if trigger else "")
        self.hint.set_visible(bool(trigger))

    def choose(self, picker, _):
        index = picker.get_selected()
        if self.updating or index > len(self.entries):
            return
        item = self.entries[index - 1] if index else None
        self.ident = item["id"] if item else None
        if item:
            self.scale.set_value(item["strength"])
        self.win.controls()


class PromptControls:
    """An automatic local pass, or an editable preview that can be drawn exactly once."""

    def __init__(self, win):
        self.win, self.enabled, self.model = win, True, None
        self.pending = self.original = None
        self.literal = self.was_literal = self.updating = False
        self.names, self.choices = [], []
        self.toggle = Gtk.CheckButton(label="Enhance prompt", active=True,
                                      tooltip_text="Add visual details with an on-device model before rendering")
        self.toggle.connect("toggled", self.changed)
        self.preview = Gtk.Button(label="Preview", css_classes=["quiet"])
        self.preview.connect("clicked", self.clicked)
        self.picker = Gtk.DropDown(enable_search=True, hexpand=True, tooltip_text="Local text model for prompt enhancement")
        self.picker.connect("notify::selected", self.selected)

    def advice(self, label):
        if self.choices and label == self.choices[0][1]:
            return "Use this chat’s model on device, or the local default for a server chat."
        tag = next((name for name, title in self.choices if title == label), None)
        return model_guide.chat(tag, label) if tag else ""

    def refresh(self, chat):
        local = [m for m in self.win.models if not m.get("host")]
        automatic = chat if chat and not chat.get("host") else model.default_model(local)
        self.effective = self.model or (automatic or {}).get("name")
        auto = "Auto" + (" · " + model.label_text(automatic) if automatic else "")
        choices = [(None, auto)] + [(m["name"], model.menu_text(m)) for m in local]
        if self.model and all(name != self.model for name, _ in choices):
            choices.append((self.model, "Unavailable · " + self.model))
        self.updating = True
        if self.choices != choices:
            self.choices = choices
            self.names = [name for name, _ in choices]
            self.picker.set_model(Gtk.StringList.new([label for _, label in choices]))
        selected = self.names.index(self.model)
        self.picker.set_selected(selected)
        self.picker.set_tooltip_text(self.advice(choices[selected][1]))
        self.toggle.set_active(self.enabled and not self.literal)
        self.updating = False
        ready = self.win.settings_loaded and self.win.state != "paused" and not self.win.switching
        self.toggle.set_sensitive(ready and not self.pending)
        self.picker.set_sensitive(ready and not self.pending)
        self.preview.set_sensitive(ready and not self.win.busy() and bool(self.win.preset))
        title, hint = ("Cancel", "Stop preparing the prompt") if self.pending else (
            ("Undo", "Restore the draft before preview, discarding edits") if self.original is not None else
            ("Preview", "Edit an enhanced prompt before generating. Only the text goes to an on-device model."))
        if self.preview.get_label() != title:
            self.preview.set_label(title)
        self.preview.set_tooltip_text(hint)

    def selected(self, widget, _):
        i = widget.get_selected()
        if not self.updating and i < len(self.names):
            self.model = self.names[i]
            self.win.controls()

    def changed(self, widget):
        if not self.updating:
            self.enabled = widget.get_active()
            self.reset()
            self.win.controls()

    def cancel_pending(self):
        if self.pending:
            self.pending.set()
            self.pending = None

    def reset(self, *, literal=False, original=None, was_literal=False):
        self.cancel_pending()
        self.literal, self.original, self.was_literal = literal, original, was_literal

    def clicked(self, _):
        win = self.win
        if self.pending or self.original is not None:
            self.cancel_pending()
            if self.original is not None:
                win.buffer.set_text(self.original)
                self.reset(literal=self.was_literal)
            win.say()
            win.controls()
            return win.entry.grab_focus()
        text = win.text().strip()
        try:
            text = image_retry.resolve(text, win.convo.messages, win.version, has_reference=bool(win.chips))
        except ValueError as error:
            return win.say(str(error))
        if not text or len(text) > model.PROMPT_LIMIT:
            return win.say("Enter a picture description of up to 6,000 characters first.")
        if not win.preset or win.state == "paused" or win.busy() or not win.image_mode:
            return

        def draft():
            return win.convo, win.text(), win.preset, win.shape, list(win.chips), self.effective, win.style.ident

        before = draft()
        _, original, preset, shape, chips, helper, style = before
        mode = "generate" if not chips else "edit" if preset in win.presets.get("edits", ()) else "variation"
        size = None if shape == "auto" else shape
        cancel = self.pending = Event()
        win.say("Preparing a prompt on this device…")
        win.controls()

        def done(result, error):
            if self.pending is not cancel or win.closed:
                return
            self.pending = None
            if before != draft() or win.state == "paused" or not win.image_mode:
                win.say("The draft changed. Preview again to use the new settings.")
            elif error:
                win.say(f"{error.message} {error.hint}".strip())
            else:
                self.reset(literal=True, original=original, was_literal=self.literal)
                win.buffer.set_text(result)
                win.entry.grab_focus()
                win.say("Edit this prompt or generate as written." if result != text else "No details added. Your prompt is ready.")
            win.controls()

        win.work(lambda: win.backend.preview_prompt(text, preset, size=size, model=helper, mode=mode,
                                                   cancel=cancel, styled=bool(style)), done)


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
            self.status.set_text("Copying image…")
            self.win.copy_image(texture)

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
