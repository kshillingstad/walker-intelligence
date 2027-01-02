"""The assistant window's widgets: a list of conversations on the left, the open one on the right, one input below.

Presentation only. What is shown comes from panel/assistant_model.py; the engine is only ever called from worker
threads, and their results come back to the main loop. Text reaches a label either as plain text or as markup built by
the model module from escaped text: nothing a model, a tool or a file name says is ever parsed as markup here.
"""
from concurrent.futures import ThreadPoolExecutor
import html
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Graphene, Gtk, Pango

from panel import assistant_model as model
from panel import image_chat, image_details, image_retry, orb, pictures, terminal_agents, theme
from wi import config, engine, model_guide
from wi.result import WiError

STYLE = theme.STYLE + Path(__file__).with_name("assistant.css").read_text()
VERT, CHUNK, PICTURE, THUMB = Gtk.Orientation.VERTICAL, 40, (460, 340), 56
MODS = (("Ctrl", Gdk.ModifierType.CONTROL_MASK), ("Shift", Gdk.ModifierType.SHIFT_MASK), ("Alt", Gdk.ModifierType.ALT_MASK))
DOCUMENTS = ("txt", "md", "markdown", "rst", "csv", "tsv", "json", "jsonl", "yaml", "yml", "toml", "ini", "log", "xml", "html", "py", "sh", "nix", "js",
             "ts", "c", "h", "rs", "go", "sql", "pdf", "docx", "odt")
ROOM = 160                                                  # the least width kept right of the column for the orb
STATES = {"down": "The assistant engine is not running.", "starting": "Starting the engine…",
          "paused": "Intelligence is paused. Turn it back on to ask.", "checking": ""}


def column(gap=8, **kwargs):
    return Gtk.Box(orientation=VERT, spacing=gap, **kwargs)


def text_label(text="", css=None, **kwargs):
    """Plain text: shown as it is, wrapped, never parsed."""
    w = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, **{"xalign": 0, **kwargs})
    if css:
        w.add_css_class(css)
    return w


def one_line_label():
    """A dim line that never wraps: cut at the end when it is long, with the whole of it in its tooltip (see say)."""
    w = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=90)
    w.add_css_class("muted")
    return w


def say(label, text):
    label.set_text(text)
    label.set_tooltip_text(text)


def ours(started):
    """A voice start's reply that made the window a recording of its own: not one already running (someone else's, or a
    given-up one of the window's that is being ended), and one whose words come back here."""
    return isinstance(started, dict) and not started.get("already") and started.get("mode", "print") == "print"


def set_markup(label, markup):
    """Markup built by the model module. Should it ever fail to parse, the text is shown without any formatting."""
    try:
        Pango.parse_markup(markup, -1, "\0")
        label.set_markup(markup)
    except GLib.Error:
        label.set_text(html.unescape(re.sub(r"<[^>]*>", "", markup)))


def button(title, fn, css=None, tip=None):
    w = Gtk.Button(label=title)
    w.connect("clicked", lambda _: fn())
    for name in (css or "").split():
        w.add_css_class(name)
    if tip:
        w.set_tooltip_text(tip)
    return w


def face(widget, icon, fallback):
    """An icon when the theme has it, else a word: the window must read the same without an icon theme."""
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    if theme.has_icon(icon):
        widget.set_icon_name(icon)
    else:
        widget.set_label(fallback)


def icon_button(icon, fallback, tip, fn):
    w = button("", fn, "round", tip)
    face(w, icon, fallback)
    return w


def choice_details():
    box = column(3, margin_top=3, margin_bottom=3)
    box.append(text_label("", "model-title", max_width_chars=44))
    box.append(text_label("", "muted", width_chars=36, max_width_chars=44))
    return box


class ModelButton(Gtk.Button):
    """One focusable choice. The title and explanation share the same click target."""

    def __init__(self, title, description, fn, tip):
        super().__init__(css_classes=["flat"], tooltip_text=tip)
        box = choice_details()
        self.title = box.get_first_child()
        self.title.set_text(title)
        box.get_last_child().set_text(description)
        self.set_child(box)
        self.connect("clicked", lambda _: fn())

    def get_label(self):
        return self.title.get_text()


def fit_dropdown(dropdown, describe=None):
    """A model's full tag belongs in the menu. Keep a long label from widening the whole window."""
    def row(width):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _, item: item.set_child(Gtk.Label(xalign=0, max_width_chars=width,
                                                                            ellipsize=Pango.EllipsizeMode.END)))
        factory.connect("bind", lambda _, item: say(item.get_child(), item.get_item().get_string()))
        return factory
    dropdown.set_factory(row(26))
    if not describe:
        dropdown.set_list_factory(row(46))
        return

    def bind(_, item):
        box, title = item.get_child(), item.get_item().get_string()
        say(box.get_first_child(), title)
        description = describe(title)
        box.get_last_child().set_text(description)
        box.get_last_child().set_visible(bool(description))

    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", lambda _, item: item.set_child(choice_details()))
    factory.connect("bind", bind)
    dropdown.set_list_factory(factory)


def load_picture(path):
    """A picture as a texture no larger than twice what is drawn. For a worker thread: decoding takes time, and a
    conversation's worth of full-size textures takes gigabytes. ValueError says why one is not decoded at all."""
    if reason := model.picture_refused(path):
        raise ValueError(reason)
    texture = Gdk.Texture.new_from_filename(path)
    width, height = texture.get_width(), texture.get_height()
    scale = min(1, 2 * PICTURE[0] / width, 2 * PICTURE[1] / height)
    if scale < 1:
        reader = Gdk.TextureDownloader.new(texture)
        reader.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = reader.download_bytes()
        small = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, True, 8, width, height, stride).scale_simple(
            max(1, int(width * scale)), max(1, int(height * scale)), GdkPixbuf.InterpType.BILINEAR)
        texture = Gdk.MemoryTexture.new(small.get_width(), small.get_height(), Gdk.MemoryFormat.R8G8B8A8, small.read_pixel_bytes(), small.get_rowstride())
    return texture


class Text:
    """An answer: runs of formatted text and code blocks. An update touches only the segments that changed."""

    def __init__(self, win, item):
        self.win, self.root, self.drawn = win, column(8, halign=Gtk.Align.FILL), []
        self.root.add_css_class("answer")
        self.update(item)

    def code(self, segment):
        box, head = column(2), Gtk.Box(spacing=6)
        box.add_css_class("code")
        head.append(text_label(segment["lang"], "muted", hexpand=True))
        full = segment["text"]
        box.copy = button("Copy table" if segment["lang"] == "table" else "Copy code",
                          lambda: self.win.copy(box.full), "quiet", "Copy the entire block without its Markdown fences")
        head.append(box.copy)
        shown, note = model.capped(full, model.DRAWN_CODE)
        body = Gtk.Label(label=shown, xalign=0, selectable=True, wrap=False)
        body.add_css_class("mono")
        scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC, child=body)
        box.append(head)
        box.append(scroll)
        box.note = text_label(note, "muted", visible=bool(note))
        box.append(box.note)
        box.full, box.body = full, body
        return box

    def update(self, item):
        new = model.segments(item["text"])
        keep = 0
        while keep < min(len(new), len(self.drawn)) and new[keep]["kind"] == self.drawn[keep][0]["kind"]:
            old, widget = self.drawn[keep]
            if old != new[keep]:
                if new[keep]["kind"] == "text":
                    set_markup(widget, new[keep]["markup"])
                else:
                    shown, note = model.capped(new[keep]["text"], model.DRAWN_CODE)
                    widget.full = new[keep]["text"]
                    widget.body.set_text(shown)
                    widget.note.set_text(note)
                    widget.note.set_visible(bool(note))
                self.drawn[keep][0] = new[keep]
            keep += 1
        for _, widget in self.drawn[keep:]:
            self.root.remove(widget)
        del self.drawn[keep:]
        for segment in new[keep:]:
            if segment["kind"] == "text":
                widget = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
                set_markup(widget, segment["markup"])
            else:
                widget = self.code(segment)
            self.root.append(widget)
            self.drawn.append([segment, widget])


class User:
    def __init__(self, win, item):
        self.win, self.root = win, column(6, halign=Gtk.Align.END)
        self.root.add_css_class("user")
        self.words = text_label(model.bubble(item["text"]), selectable=True, max_width_chars=58)
        self.root.append(self.words)
        self.pictures = [Picture(win, p, small=True) for p in item["images"]]
        for p in self.pictures:
            self.root.append(p.root)
        self.docs = [text_label(d["name"] + ("  ·  sent as text" if d["inline"] else "  ·  for the work tool"), "chip", halign=Gtk.Align.END) for d in item.get("docs") or []]
        for w in self.docs:
            self.root.append(w)
        self.words.set_visible(bool(item["text"]))

    def update(self, item):
        self.words.set_text(model.bubble(item["text"]))
        # A sent screenshot is removed from disk. Its bubble survives the re-read, but the buttons
        # must now refer to the engine's copy, just like they do after reopening the conversation.
        for widget, picture in zip(self.pictures, item["images"]):
            widget.update(picture)


class Tool:
    """One line saying what was done; the arguments and the capped output appear when it is opened."""

    def __init__(self, win, item):
        self.win, self.item, self.detail = win, item, None
        self.root = self.fold = Gtk.Expander(label=item["label"], halign=Gtk.Align.FILL)
        title = self.fold.get_label_widget()
        title.set_wrap(True)
        title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.fold.connect("notify::expanded", lambda *_: self.toggled())
        if item.get("key") in win.opened:                      # opened before this widget had to be made again
            self.fold.set_expanded(True)

    def toggled(self):
        (self.win.opened.add if self.fold.get_expanded() else self.win.opened.discard)(self.item.get("key"))
        self.fill()

    def fill(self):
        if self.detail is None and self.fold.get_expanded():
            self.detail = column(6)
            self.detail.add_css_class("code")
            self.asked, self.got = text_label(css="mono", selectable=True), text_label(css="mono", selectable=True)
            self.stepped = text_label(css="mono", selectable=True)
            for w in (self.asked, self.stepped, self.got):
                self.detail.append(w)
            self.fold.set_child(self.detail)
        if self.detail is not None:
            steps = self.item.get("steps") or []
            self.asked.set_text(model.soft(self.item["input"]))
            self.stepped.set_text("\n".join("•  " + model.soft(step) for step in steps))
            self.stepped.set_visible(bool(steps))
            self.got.set_text(model.soft(self.item["output"]))
            self.got.set_visible(bool(self.item["output"]))

    def update(self, item):
        self.item = item
        self.fold.set_label(item["label"])
        self.fill()


class Work(Tool):
    """A step of the work tool: its first line as the tool wrote it (which model, and whether it left this device), a tag
    when the run's own record says it did, the steps it took when opened, and a row for each file it wrote."""

    def __init__(self, win, item):
        super().__init__(win, item)
        self.root, head, self.rows, self.listed = column(4, halign=Gtk.Align.FILL), Gtk.Box(spacing=8), column(2), None
        self.tag = Gtk.Label(label="REMOTE", valign=Gtk.Align.CENTER, tooltip_text="This step ran on a remote model: its task and files left this device")
        for name in ("tag", "remote"):
            self.tag.add_css_class(name)
        head.append(self.fold)
        head.append(self.tag)
        self.root.append(head)
        self.root.append(self.rows)
        self.update(item)

    def update(self, item):
        super().update(item)
        self.tag.set_visible(item["remote"])
        if (item["files"], item["folder"]) == self.listed:
            return
        self.listed, self.buttons = (item["files"], item["folder"]), []
        while child := self.rows.get_first_child():
            self.rows.remove(child)
        for f in item["files"]:
            row = Gtk.Box(spacing=6)
            name = Gtk.Label(label=f["name"], xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=40, tooltip_text=f["path"])
            name.add_css_class("mono")
            pair = (button("Open", lambda f=f: self.win.launch("open", f["path"]), "quiet"), button("Open folder", lambda f=f: self.win.launch("folder", f["path"]), "quiet"))
            self.buttons.append(pair)
            for w in (name, *pair):
                row.append(w)
            self.rows.append(row)


class Thought(Tool):
    def __init__(self, win, item):
        super().__init__(win, {"key": item["key"], "label": "Thought", "input": item["text"][:model.DRAWN_OUTPUT], "output": ""})

    def update(self, item):
        super().update({"key": item["key"], "label": "Thought", "input": item["text"][:model.DRAWN_OUTPUT], "output": ""})


class Picture:
    """A picture and what can be done with it. It is decoded off the main loop, so it may fill in a moment later."""

    def __init__(self, win, item, small=False):
        self.win, self.root, self.item, self.small, self.buttons = win, column(6, halign=Gtk.Align.START), item, small, {}
        if not small:
            self.caption = text_label(css="muted", max_width_chars=64)
            self.root.append(self.caption)
            body = column(8, margin_start=16, margin_top=8, margin_bottom=6)
            self.details = text_label(css="muted", selectable=True, max_width_chars=56)
            body.append(self.details)
            head = Gtk.Box(spacing=12)
            self.prompt_heading = text_label(css="title", hexpand=True)
            self.prompt = text_label(selectable=True, max_width_chars=56)
            self.copy_prompt = button("Copy prompt", lambda: win.copy(self.prompt.get_text()), "quiet")
            head.append(self.prompt_heading)
            head.append(self.copy_prompt)
            body.append(head)
            body.append(Gtk.ScrolledWindow(child=self.prompt, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                           propagate_natural_height=True, max_content_height=180))
            self.run = Gtk.Expander(child=body)
            self.root.append(self.run)
            self.update(item)
        if item["path"]:
            win.picture(item["path"], self.show)
        else:
            self.show(None, "")

    def show(self, texture, reason):
        win, item = self.win, self.item
        if not texture:
            reason = item["reason"] or reason
            self.root.prepend(text_label("A picture that cannot be shown" + (f" ({reason})" if reason else "") + ".", "muted"))
            return
        limit = (PICTURE[0] // 2, PICTURE[1] // 2) if self.small else PICTURE
        scale = min(1, limit[0] / max(1, texture.get_width()), limit[1] / max(1, texture.get_height()))
        view = Gtk.Picture(paintable=texture, can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN)
        self.size = (max(1, int(texture.get_width() * scale)), max(1, int(texture.get_height() * scale)))
        # Don't let the texture's natural size reserve a second thumbnail's worth of empty space.
        frame = Gtk.Overlay(width_request=self.size[0], height_request=self.size[1])
        frame.add_overlay(view)
        self.enlarge = Gtk.Button(child=frame, halign=Gtk.Align.START, css_classes=["picture-button"],
                                  tooltip_text="View image · F11 for fullscreen")
        self.enlarge.set_cursor_from_name("zoom-in")
        self.enlarge.connect("clicked", lambda _: win.preview.open(self))
        self.root.prepend(self.enlarge)
        row, actions = Gtk.Box(spacing=2), column(2)
        self.copy_button = button("Copy image", self.copy_image, "quiet", "Copy full-size pixels to the desktop clipboard")
        self.browser_button = button("Open in browser", lambda: self.external(True), "quiet", "Share this file with your browser")
        row.append(self.copy_button)
        row.append(self.browser_button)
        more = Gtk.MenuButton(popover=Gtk.Popover(child=actions), tooltip_text="More image actions", css_classes=["round"])
        face(more, "view-more-symbolic", "⋯")
        row.append(more)
        self.buttons = {"folder": button("Open folder", lambda: win.open_folder(self.item), tip="Where the picture is saved"),
                        "path": button("Copy path", lambda: win.copy(self.item.get("saved") or self.item["path"])),
                        "viewer": button("Open in image viewer", lambda: self.external(False))}
        if self.small:
            self.buttons["reference"] = button("Use as reference", lambda: win.use_reference(self.item["path"]),
                                               tip="Make a picture from this attachment in image mode")
            self.buttons["reference"].add_css_class("quiet")
            row.insert_child_after(self.buttons["reference"], self.copy_button)
        if item["comfy"]:
            self.buttons["comfy"] = button("Open ComfyUI", win.open_comfy)
        for key, w in self.buttons.items():
            if key != "reference":
                w.add_css_class("flat")
                w.get_child().set_xalign(0)
                w.connect("clicked", lambda _: more.popdown())
                actions.append(w)
        self.root.append(row)

    def external(self, browser):
        if self.win.app.fake or self.win.app.testing:
            return self.win.say("External apps are disabled in the demo.")

        def done(_, error):
            if self.win.preview.picture is self:
                self.win.preview.status.set_text(error.message if error else "Opened in browser")
            else:
                self.win.say(error.message if error else "")
        self.win.work(lambda: pictures.open_external(self.item, browser), done)

    def copy_image(self):
        self.win.copy_image(self.item)

    def update(self, item):
        self.item = item
        if self.small:
            return
        self.caption.set_text(item.get("caption") or "")
        self.caption.set_visible(bool(item.get("caption")))
        # Results can arrive before their recipe. Update the same expander so
        # an open prompt keeps its selection while the answer streams.
        enhanced = item.get("rendered_prompt")
        prompt, details = enhanced or item.get("prompt") or "", item.get("details") or ""
        self.run.set_visible(bool(prompt))
        title = "Run details and enhanced prompt" if enhanced else "Run details and prompt"
        if self.run.get_label() != title:
            self.run.set_label(title)
            self.prompt_heading.set_text("Enhanced prompt" if enhanced else "Prompt")
        self.details.set_visible(bool(details))
        if self.details.get_text() != details:
            self.details.set_text(details)
        if self.prompt.get_text() != prompt:
            self.prompt.set_text(prompt)


class Permission:
    """What the assistant wants to do, and the answers; the outcome replaces the buttons. A request the app allowed by
    itself is one line instead, with a way back to being asked. The card never takes the focus: it stays where the
    user is typing, and Alt+A and Alt+D answer the waiting card from there.

    A work request says its task, what it reads, where results go and its model, LOCAL or REMOTE. A remote one is a
    card of its own colour with the line that it leaves this device and two answers besides Deny: "Run locally instead"
    and "Send to …". Web requests have their own chat-scoped controls. A picture request shows the
    words it would use in a field the user can change, with the preset and the shape."""
    OUTCOME = {"sending": "Answering…", "allowed": "Allowed", "denied": "Denied", "gone": "No longer waiting"}

    def __init__(self, win, item):
        self.win, self.ident = win, item["id"]
        self.root, self.card, self.line = column(0, halign=Gtk.Align.FILL), column(8), Gtk.Box(spacing=8)
        work, image = item.get("work"), item.get("image")
        self.remote = bool(work and work["remote"])
        self.tmux = item["class"] == "tmux.build"
        self.web, self.site = item.get("web", False), item.get("site", "")
        self.target = dict(item["tmux"]) if item.get("tmux") else None
        self.card.add_css_class("card")
        self.card.add_css_class("leaving" if self.remote else "permission")
        self.heading = text_label(css="request-heading")
        self.card.append(self.heading)
        details = column(6)
        self.what = text_label("Make an image" if image else item["text"], "heading")
        details.append(self.what)
        if self.web:
            scope = (f"Trust applies to direct page opens on {self.site} in this chat only. Sites can redirect."
                     if self.site else "Your browser may be signed in. This permission applies once.")
            details.append(text_label(scope, "muted"))
        self.facts, self.leaves, self.local, self.prompt = [], None, None, None
        if self.target:
            details.append(text_label(f"Pane {self.target['pane']}  ·  {self.target['cwd']}", "muted"))
            command = Gtk.Box(spacing=8)
            command.append(text_label(self.target["command"], "mono", selectable=True, hexpand=True))
            self.copy = button("Copy command", lambda: win.copy(self.target["command"]), "quiet", "Copy without connecting or running")
            command.append(self.copy)
            details.append(command)
            self.card.append(text_label("This chat can run shell commands as you, outside the sandbox, in new windows "
                                        "of this session until you disconnect.", "leaves"))
        if work:
            for title, words in (("Task", work["task"]), ("Reads", "\n".join(work["reads"]) or "No files"),
                                 ("Writes", work["writes"]), ("Model", work["where"])):
                row = Gtk.Box(spacing=12)
                row.append(Gtk.Label(label=title, xalign=0, yalign=0, width_chars=6, css_classes=["muted"]))
                self.facts.append(text_label(model.soft(words), hexpand=True))
                row.append(self.facts[-1])
                details.append(row)
            if self.remote:
                self.leaves = text_label(work["leaves"], "leaves")
                self.card.append(self.leaves)
        if image:
            self.asked = image
            if image.get("overrides"):
                details.append(text_label("The model left out some of your settings. Review the choices filled in from this chat.", "muted"))
            self.plan = text_label("", "muted", selectable=True, max_width_chars=56)
            self.prompt = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
            self.prompt.get_buffer().set_text(image["prompt"])
            field = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=92, child=self.prompt,
                                       tooltip_text="The words the picture is made from. Change them and the picture is made from yours.")
            field.add_css_class("field")
            details.append(field)
            # The composer can reload settings while this card is up. Keep its original menu mapping.
            names = self.preset_names = tuple(win.presets["names"])
            want = model.image_preset(win.presets, image["preset"], reference=image["reference"], strength=image.get("strength"))
            want = want or win.presets["default"]
            labels = model.preset_labels(win.presets)
            if want not in names:
                labels.append("Unavailable · choose a model")
            self.preset = Gtk.DropDown.new_from_strings(labels)
            self.preset.set_tooltip_text("Choose the image model for this picture")
            self.shape, menus = Gtk.DropDown.new_from_strings(model.shape_names()), Gtk.Box(spacing=8)
            self.first = (names.index(want) if want in names else len(names), model.shape_names().index(image["size"] or "auto"))
            self.preset.set_selected(self.first[0])
            self.shape.set_selected(self.first[1])
            self.preset.set_visible(bool(names))
            for w in (self.preset, self.shape):
                w.add_css_class("quiet")
                menus.append(w)
            if image["reference"]:
                menus.append(text_label("starts from a reference picture", "muted"))
            details.append(menus)
            details.append(self.plan)
        # Only the details scroll. Even a long task with many files leaves both answers in reach.
        self.card.append(Gtk.ScrolledWindow(child=details, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                            propagate_natural_height=True, max_content_height=185))
        self.row = Gtk.Box(spacing=8)
        self.deny = button("Deny", lambda: win.answer(item["id"], False), tip="Alt+D")
        if self.tmux:
            self.allow = button("Connect and run", lambda: win.answer(item["id"], True, connect_tmux=True),
                                "destructive-action", "Replaces any other tmux connection for this chat")
        elif self.remote:
            self.local = button("Run locally instead", lambda: win.run_local(item["id"]), tip="Nothing is sent: the same task is done on this device")
            self.allow = self.send = button(f"Send to {work['label']}", lambda: win.send_remote(item["id"]), "destructive-action",
                                            "Sends the task and the files it reads off this device. Only this button does.")
        elif self.web:
            self.allow = button("Allow once", self.accept, "suggested-action", "Alt+A")
        else:
            self.allow = button("Run here" if work else "Make it" if image else "Allow", self.accept, "suggested-action", "Alt+A")
        if self.site:
            self.always = button("Trust site in this chat", lambda: win.answer(item["id"], True, site=self.site),
                                 "quiet", f"Allow direct opens on {self.site} until revoked or disconnected")
        else:
            self.always = button("Always in this chat", lambda: win.answer(item["id"], True, always=True), "quiet",
                                 "Requests of this kind run without asking until the window closes")
        if image:
            self.prompt.get_buffer().connect("changed", self.prompt_changed)
            self.preset.connect("notify::selected", self.prompt_changed)
            self.shape.connect("notify::selected", self.prompt_changed)
        self.row.append(self.always)
        self.row.append(Gtk.Box(hexpand=True))
        for w in (self.deny, self.local, self.allow):
            if w:
                self.row.append(w)
        self.card.append(self.row)
        self.words = one_line_label()
        self.ask = button("Ask next time", win.ask_next_time, "quiet", "Show a card for every request again")
        self.line.append(self.words)
        self.line.append(self.ask)
        self.root.append(self.line)
        self.update(item)

    def prompt_changed(self, *_):
        # A blanket grant would run the original prompt, losing the edits.
        _, preset, shape, changed = self.edited()
        self.always.set_visible(not self.win.review and not changed and bool(preset))
        self.allow.set_sensitive(bool(preset))
        if not preset:
            self.plan.set_text("That image model is unavailable. Choose another model or deny the request.")
            self.plan.set_visible(True)
            return
        plan = {**self.asked, "preset": preset, "size": shape, "had_reference": self.asked["reference"]}
        if self.preset.get_selected() != self.first[0]:
            for key in ("reason", "lora", "lora_strength", "steps", "strength"):
                plan.pop(key, None)
        _, details = image_details.preview(plan, self.win.presets, reference=self.asked["reference"])
        self.plan.set_text(details)
        self.plan.set_visible(bool(details))

    def edited(self):
        """(words, preset, shape, whether any of them differs from what the model asked for), of a picture card."""
        buffer, names = self.prompt.get_buffer(), self.preset_names
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).strip()
        at = (self.preset.get_selected(), self.shape.get_selected())
        shapes = model.shape_names()
        return (text, names[at[0]] if at[0] < len(names) else None, shapes[at[1]] if at[1] < len(shapes) else "auto",
                text != self.asked["prompt"] or at != self.first or bool(self.asked.get("overrides")))

    def accept(self):
        """Allow, from the button or Alt+A. A remote card has no such answer: it is sent by its own button alone."""
        if self.remote:
            return self.win.say("Sending this off this device takes a click on “Send to”.")
        if self.tmux:
            return self.win.say("To grant shell access, click “Connect and run” on a verified tmux request.")
        if self.prompt is None:
            return self.win.answer(self.ident, True)
        if not self.allow.get_sensitive():
            return self.win.say("Choose an available image model first.")
        self.win.make(self.ident, *self.edited())

    def update(self, item):
        self.state, auto = item["state"], bool(item["auto"])
        waiting = self.state == "waiting"
        self.card.set_visible(waiting)
        self.root.set_visible(not waiting)
        self.ask.set_visible(auto and self.state == "allowed" and not self.tmux)
        if self.tmux:
            self.allow.set_sensitive(bool(self.target and self.target == item.get("tmux")))
        if self.prompt is None:
            self.what.set_text(item["text"])
        say(self.words, item["line"] if auto and self.state == "allowed" else
            f"{self.OUTCOME.get(self.state, '')} · {item['text']}")
        self.always.set_visible(bool(self.site and self.site == item.get("site")) or item["class"] in model.ALWAYS)
        self.row.set_visible(waiting)


class Check:
    """Under a picture made directly: whether it shows what was asked for, as the conversation's model judged it, and
    what to do next. A hint, never acted on: nothing is made again unless the button is pressed."""

    def __init__(self, win, item):
        self.win, self.root, self.spin, self.words = win, Gtk.Box(spacing=8, halign=Gtk.Align.START), Gtk.Spinner(), one_line_label()
        self.again = button("Try again", lambda: win.retry(self.item["request"]), "quiet", "The same words, a new picture")
        self.use = button("Use as reference", lambda: win.use_reference(self.item["request"]["path"]), "quiet", "Start the next picture from this one")
        for w in (self.spin, self.words, self.again, self.use):
            self.root.append(w)
        self.update(item)

    def update(self, item):
        self.item, busy = item, item["state"] == "checking"
        say(self.words, model.verdict_text(item))
        self.spin.set_visible(busy)
        self.spin.set_spinning(busy)


class Line:
    """A note, an error, or the sign that an answer is on its way."""

    def __init__(self, win, item):
        self.root = Gtk.Box(spacing=8, halign=Gtk.Align.START)
        if item["kind"] == "working":
            self.root.append(Gtk.Spinner(spinning=True))
        self.words = text_label(css="error" if item["kind"] == "error" else "muted")
        self.root.append(self.words)
        self.update(item)

    def update(self, item):
        self.words.set_text(item["text"])


class Again:
    """Copy the answer or its inline code, and offer other models when available."""

    def __init__(self, win, item):
        self.win, self.choices, self.buttons, self.root = win, column(2), {}, Gtk.Box(spacing=6, halign=Gtk.Align.START)
        self.menu = Gtk.MenuButton(label="Ask again", popover=Gtk.Popover(child=self.choices),
                                   tooltip_text="Ask the same in a new conversation with another model")
        self.menu.add_css_class("quiet")
        self.stronger = button("Try on a stronger model", lambda: (self.menu.popdown(), win.stronger(self.item)), "flat")
        self.copy = button("Copy Markdown", lambda: win.copy(self.item["markdown"], "Markdown copied"), "quiet",
                           "Copy the full reply as Markdown, including code blocks")
        self.root.append(self.copy)
        self.code = None
        self.export = button("Save .scad…", self.save_scad, "quiet", "Save OpenSCAD source to a new file without running it")
        self.root.append(self.export)
        self.root.append(self.menu)
        self.update(item)

    def save_scad(self):
        source = self.scad
        if not source:
            return
        files = Gtk.FileFilter(name="OpenSCAD source")
        files.add_suffix("scad")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(files)
        dialog = Gtk.FileDialog(title="Save OpenSCAD source", initial_name="part.scad", filters=filters,
                                default_filter=files, modal=True)

        def chosen(dialog, result):
            try:
                path = dialog.save_finish(result).get_path()
            except GLib.Error as error:
                if not any(error.matches(Gtk.dialog_error_quark(), code) for code in (Gtk.DialogError.CANCELLED, Gtk.DialogError.DISMISSED)):
                    self.win.say("Could not choose a file.")
                return
            self.win.work(lambda: model.save_scad(path, source),
                          lambda _, error: self.win.say(error.message if error else "OpenSCAD source saved"))
        dialog.save(self.win.win, None, chosen)

    def snippets(self, markdown):
        if self.code:
            self.root.remove(self.code)
            self.code = None
        values = model.inline_snippets(markdown)
        if not values:
            return
        if len(values) == 1:
            self.code = button("Copy code", lambda: self.win.copy(values[0], "Code copied"), "quiet",
                               "Copy inline code · " + model.one_line(values[0], 100))
        else:
            self.code_rows = column(2)
            scroll = Gtk.ScrolledWindow(child=self.code_rows, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        propagate_natural_height=True, max_content_height=260)
            self.code = Gtk.MenuButton(label="Copy code", popover=Gtk.Popover(child=scroll),
                                       tooltip_text="Choose an inline snippet to copy", css_classes=["quiet"])
            for value in values:
                row = button("", lambda text=value: (self.code.popdown(), self.win.copy(text, "Code copied")), "flat")
                row.set_child(Gtk.Label(label=value, css_classes=["mono"], xalign=0,
                                        ellipsize=Pango.EllipsizeMode.END, max_width_chars=44))
                row.set_tooltip_text(model.one_line(value, 180))
                self.code_rows.append(row)
        self.root.insert_child_after(self.code, self.copy)

    def update(self, item):
        if not hasattr(self, "item") or self.item["markdown"] != item["markdown"]:
            self.copy.set_visible(bool(item["markdown"]))
            self.snippets(item["markdown"])
            self.scad = model.scad_source(item["markdown"])
            self.export.set_visible(bool(self.scad))
        self.item = item
        self.menu.set_visible(bool(item["choices"] or item.get("stronger")))
        while child := self.choices.get_first_child():
            self.choices.remove(child)
        self.buttons = {m["name"]: button(m["label"], lambda m=m: (self.menu.popdown(), self.win.ask_again(item, m["name"])), "flat") for m in item["choices"]}
        for w in self.buttons.values():
            self.choices.append(w)
        self.choices.append(self.stronger)
        self.stronger.set_visible(bool(item.get("stronger")))
        if strong := item.get("stronger"):
            self.stronger.set_tooltip_text(f"Prepare a hand-off of this question to {strong['label']}, a remote model. Nothing is sent until you click Send on its card.")


MAKERS = {"text": Text, "user": User, "tool": Tool, "work": Work, "thought": Thought, "image": Picture, "permission": Permission, "again": Again, "check": Check}


class HostDialog(Gtk.Window):
    """Authorize one model on one machine for one conversation. Cancel has initial focus."""

    def __init__(self, win, selected, accept, *, sending=False, again=False):
        super().__init__(title="Connect to a model", transient_for=win.win, modal=True, destroy_with_parent=True,
                         default_width=510, resizable=False, css_classes=["assistant"])
        root = column(12, margin_top=20, margin_bottom=20, margin_start=22, margin_end=22)
        self.set_child(root)
        host = selected["host_label"]
        root.append(text_label(f"Connect this chat to {host}?", "heading", max_width_chars=44))
        root.append(text_label(f"{selected['name']}  ·  127.0.0.1:{selected['port']}", "mono", max_width_chars=50))
        shared = ("Ask again sends the selected question and available attachments to a new chat. " if again else
                  "This host can receive the whole conversation, including earlier messages and tool results. ")
        root.append(text_label(shared + "Messages, attachments, picture checks, file and project paths, platform and "
                               "date can leave this device. The host may keep logs.", max_width_chars=54))
        tools = ("This model uses your usual tool permissions. Your instructions and tool results, including "
                 "automatic lookups, can go to the host." if selected["tools"] else "Chat only. This model cannot use tools.")
        root.append(text_label(tools, "banner", max_width_chars=52))
        root.append(text_label("Applies to this chat until you switch models or close the app.", "muted", max_width_chars=54))

        def finish(connect=False):
            if win.host_dialog is self:
                win.host_dialog = None
                self.destroy()
                if connect:
                    accept()

        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.cancel = button("Cancel", finish)
        self.confirm = button("Connect and send" if sending else "Connect", lambda: finish(True), "suggested-action")
        buttons.append(self.cancel)
        buttons.append(self.confirm)
        root.append(buttons)
        self.connect("close-request", lambda *_: finish() or True)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _, key, *_args: key == Gdk.KEY_Escape and (finish() or True))
        self.add_controller(keys)
        self.set_focus(self.cancel)


class Window:
    def __init__(self, app, backend, clock=time.time, debug=False, *, primary=None):
        self.app, self.backend, self.clock, self.debug = app, backend, clock, debug
        self.primary = primary or self
        self.popouts = [] if not primary else primary.popouts
        self.retiring = False
        self.replying = set()
        self.client, self.state, self.connecting, self.waiters, self.wanted = None, "checking", False, [], False
        self.image_start = False
        self.sessions, self.found, self.shown, self.query, self.running = [], [], [], "", set()
        self.current, self.convo, self.perms, self.drawn = None, model.Conversation(), model.Permissions(), []
        self.loads = self.searches = 0
        self.listing = self.stale = self.filling = self.refreshing = self.redraw = False
        self.chips, self.textures, self.voice, self.stick, self.popup = [], {}, "idle", True, None
        self.pasting, self.paste_path = None, None
        self.sent_at, self.first_text, self.copied, self.closed = None, None, "", False
        self.models, self.choice, self.switching, self.picks = [], None, False, {}
        self.draft_effort, self.effort_key = "", None
        self.host_dialog, self.host_grants, self.draft_host = None, {}, None
        self.model_dialog, self.applying_models, self.model_load = None, False, 0
        self.library_files, self.library_watches, self.library_timeout = [], {}, 0
        self.preset_load = 0
        self.opened, self.kept = set(), 0                         # tool steps the user opened; where they scrolled to
        # Chat overrides stay in memory. Only explicitly saved defaults go into preferences.
        self.image_defaults, self.image_choices = {}, primary.image_choices if primary else {}
        self.turn_images = primary.turn_images if primary else {}
        self.image_mode, self.presets, self.preset, self.shape = False, {"names": [], "default": "", "strength": {}}, None, "auto"
        self.local_check, self.check_host, self.updating_options = False, None, False
        self.step_key, self.default_steps = None, None
        self.explicit_preset, self.missing_preset, self.pending_image = False, None, None
        self.jobs, self.shots = [], []                            # sends in flight, each its conversation's; temporary image references
        self.approval, self.all_in, self.always, self.review = "ask", None, set(), False
        self.tmux_links = model.TmuxLinks()
        self.web_links = model.WebLinks()
        self.settings_writer = primary.settings_writer if primary else ThreadPoolExecutor(max_workers=1, thread_name_prefix="assistant-settings")
        self.settings_loaded = False
        self.pending, self.scroll_pending = None, False
        # Work: the models a hand-off can use, the one chosen for each conversation (None: the blank one; local unless
        # chosen), hand-offs this window sent off this device that still run, and "run it here" choices not yet used.
        self.work_models, self.work_choice, self.work_picks, self.remote_runs, self.local_ok = [], {}, {}, {}, set()
        self.attended = set()                                     # where this round of Ctrl+J has been
        self.unseen, self.launched = set(), None                  # conversations that finished out of sight; the last program started
        self.found_versions, self.version, self.seed, self.thumbs = [], None, None, {}      # the refine strip
        self.identity, self.resynced, self.wait, self.retry_at = None, False, 2, 0         # which engine this is; looking for it again
        self.over, self.sheet_kind, self.sheet_lines = None, None, []
        # Voice: which start of the window's own recording is current (a reply for an older one is dropped), the level
        # poll and whether a reading is in flight; focus mode as config gives it; whether the orb has its place; the
        # id wi.voice gave the window's recording, and a start still on its way (its thread, and its reply once back).
        self.take, self.poll, self.polling, self.room = 0, 0, False, False
        self.own, self.begun = None, None
        self.focus = {"focus": False, "stop_on_pause": 0.0}
        self.win = Gtk.ApplicationWindow(application=app, title="Assistant", default_width=1080, default_height=740)
        self.win.add_css_class("assistant")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        if not primary:
            css = Gtk.CssProvider()
            css.load_from_string(STYLE)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        else:
            self.client, self.identity, self.perms = primary.client, primary.identity, primary.perms
            self.remote_runs = primary.remote_runs
            self.sessions, self.running = list(primary.sessions), set(primary.running)
            self.win.set_default_size(800, 740)
        root = Gtk.Box()
        self.over = Gtk.Overlay(child=root)
        self.win.set_child(self.over)
        self.sidebar = self.build_sidebar()
        root.append(self.sidebar)
        # On tiled desktops the window can span a monitor. Keep the transcript, input and
        # approvals on one centered column, without increasing the minimum window width.
        self.frame = frame = Gtk.Overlay(hexpand=True, child=Gtk.Box())
        pane = self.build_pane()
        frame.add_overlay(pane)
        frame.set_measure_overlay(pane, True)
        self.orb = orb.Orb()                                    # focus mode's, right of the column (see position_pane)
        self.orb.set_content_width(orb.shape.MIN_WIDTH)         # its place decides its size: never less than it can draw
        self.orb.set_content_height(orb.shape.MIN_HEIGHT)
        self.orb.set_visible(False)
        frame.add_overlay(self.orb)
        frame.connect("get-child-position", self.position_pane)
        self.workspace = Gtk.Stack(hexpand=True, vexpand=True, hhomogeneous=False, vhomogeneous=False)
        self.workspace.add_named(frame, "chat")
        self.workspace.add_named(self.agents.pane, "agent")
        root.append(self.workspace)
        self.build_overlays()
        self.preview = pictures.Preview(self)
        self.privacy_dialog = None
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.win.add_controller(keys)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)        # files dropped anywhere on the window are attached
        drop.connect("drop", lambda _t, value, _x, _y: not self.agents.active and
                     (self.attach_files([f.get_path() for f in value.get_files()[:12] if f.get_path()]) or True))
        self.win.add_controller(drop)
        self.win.connect("close-request", lambda _: self.shutdown() or True)
        self.win.connect("map", self.name_surface, "wi-chat" if primary else model.CLASS)
        self.win.connect("notify::suspended", self.visibility_changed)
        self.win.connect("notify::fullscreened", lambda *_: self.refit())
        self.set_state(primary.state if primary else "checking")
        self.draw()
        self.load_settings()
        self.load_models()
        self.load_work_models()
        if primary:
            self.refit()
        else:
            self.load_focus()
            self.connect()
            GLib.timeout_add_seconds(2, self.watch_pause)

    def window_for(self, ident):
        """One permission owner per chat, even when several windows see the event stream."""
        return next((child for child in self.popouts if ident and child.current == ident), self.primary)

    def pop_out(self, session=None):
        ident = session["id"] if session else None
        root = self.primary
        other = self.window_for(ident)
        if other is not root:
            other.retiring = False
            other.win.present()
            return
        if root.privacy_dialog or root.model_dialog or root.applying_models:
            return self.say("Finish changing settings before opening another window.")
        if not ident:
            child = Window(self.app, self.backend, self.clock, self.debug, primary=root)
            self.popouts.append(child)
            child.win.present()
            child.entry.grab_focus()
            return
        if any(j["id"] == ident for win in [root, *self.popouts] for j in win.jobs) or any(
                p["state"] == "sending" for p in self.perms.waiting(ident)):
            return self.say("Wait for this send or image to finish before moving the chat.")
        moving = root.current == ident
        if moving and (root.pasting or root.prompt.pending or root.switching or root.voice != "idle"
                       or (root.pending and root.pending.prompt is not None and root.pending.edited()[-1])):
            return self.say("Finish the current edit or recording before moving this chat.")
        if moving:
            root.leave_settings()
        child = Window(self.app, self.backend, self.clock, self.debug, primary=root)
        self.popouts.append(child)
        child.found = [session]
        if ident in root.work_choice:
            child.work_choice[ident] = root.work_choice[ident]
        # A transient grant belongs to this conversation only. Never copy a new
        # chat's None-keyed grants, and don't leave an invisible second approver.
        if ident in root.host_grants:
            child.host_grants[ident] = root.host_grants.pop(ident)
        root.clear_access(ident)
        if moving:
            child.buffer.set_text(root.text())
            child.prompt.reset(literal=root.prompt.literal, original=root.prompt.original, was_literal=root.prompt.was_literal)
            root.prompt.reset()
            root.buffer.set_text("")
            child.set_chips(root.chips)
            root.set_chips([])
            seed, keep = root.seed, root.keep.get_active()
            root.new()
        child.open(ident)
        if moving and root.image_mode:
            child.set_image_mode(True)
            child.seed = seed
            child.keep.set_active(keep)
        root.unseen.discard(ident)
        root.fill()
        child.win.present()
        child.entry.grab_focus()

    def clear_access(self, ident):
        self.tmux_links.disconnect(ident)
        self.web_links.disconnect(ident)
        self.host_grants.pop(ident, None)
        self.always = {pair for pair in self.always if pair[0] != ident}
        self.local_ok = {pair for pair in self.local_ok if pair[0] != ident}
        if self.all_in == ident:
            self.all_in = None

    def name_surface(self, win, app_id=model.CLASS):
        """GTK names a Wayland window after the application id; compositor rules are written for `wi-assistant`."""
        try:
            gi.require_version("GdkWayland", "4.0")
            from gi.repository import GdkWayland
            if isinstance(surface := win.get_surface(), GdkWayland.WaylandToplevel):
                surface.set_application_id(app_id)
        except (ValueError, ImportError, AttributeError):
            pass

    # -- building

    def position_pane(self, frame, child, rect):
        """The column, centred; in a wide full-screen window also the orb's place right of it, kept at least ROOM wide
        (the column narrows for it only between 1200 and 1360 pixels) and at most the orb's own size, centred in the
        space. The place comes and goes with the width, so the orb is shown or hidden after this layout, not during it."""
        width, height = frame.get_width(), frame.get_height()
        room = self.full() and width >= 1200
        if room != self.room:
            self.room = room
            GLib.idle_add(lambda: self.show_level() and False)
        wide = min(width - 2 * ROOM if room else width, 1040)
        left = (width - wide) // 2
        if child is self.orb:
            space = width - left - wide - 24
            rect.width = max(min(space, orb.shape.WIDTH), orb.shape.MIN_WIDTH)
            rect.x = left + wide + 12 + max(space - rect.width, 0) // 2
            rect.height = max(min(height, rect.width * 11 // 21), orb.shape.MIN_HEIGHT)     # the orb's own proportions
            rect.y = (height - rect.height) // 2
        else:
            rect.x, rect.y, rect.width, rect.height = left, 0, wide, height
        return True

    def build_sidebar(self):
        side = column(8)
        side.add_css_class("sidebar")
        side.set_size_request(300, -1)
        side.set_hexpand(False)
        head = Gtk.Box(spacing=6)
        self.search = Gtk.SearchEntry(placeholder_text="Search chats", hexpand=True)
        self.search.connect("search-changed", lambda _: self.searched())
        head.append(self.search)
        head.append(icon_button("document-new-symbolic", "New", "New conversation (Ctrl+N)", self.new))
        side.append(head)
        self.agents = terminal_agents.AgentSidebar(self)
        side.append(self.agents.section)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.set_header_func(lambda row, before: row.set_header(getattr(row, "heading", None)))
        self.list.connect("row-selected", lambda _, row: row and not self.filling and self.open(row.session["id"]))
        self.nothing = text_label("No conversations yet", "muted", margin_start=10, margin_top=10)
        side.append(Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.list))
        side.append(self.nothing)
        side.append(self.agents.root)
        return side

    def build_pane(self):
        pane = column(10, hexpand=True, margin_top=14, margin_bottom=16, margin_start=22, margin_end=22)
        head = Gtk.Box(spacing=8)
        head.add_css_class("chat-header")
        self.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.title.add_css_class("heading")
        self.more = icon_button("view-more-symbolic", "⋯", "Chat actions", lambda: self.actions(self.more, self.session(self.current)))
        choices = column(4)
        choices.append(text_label("Approvals", "heading", margin_start=12, margin_bottom=4))
        self.approve = Gtk.MenuButton(tooltip_text="What the assistant may do without asking", popover=Gtk.Popover(child=choices))
        self.approve.add_css_class("quiet")
        self.modes = {mode: button(title, lambda mode=mode: (self.approve.popdown(), self.set_approval(mode)), "flat") for mode, title in model.APPROVALS.items()}
        for name, w in self.modes.items():
            w.get_child().set_xalign(0)
            if name == "all":
                choices.append(text_label("Auto lets local tasks read permitted files and folders, even in background chats.",
                                          "muted", max_width_chars=38, margin_start=12, margin_end=12, margin_bottom=6))
                choices.append(Gtk.Separator())
            choices.append(w)
        choices.append(text_label("Web access needs permission in each chat. Remote work, typing, clicks and new tmux connections still ask.",
                                  "muted", max_width_chars=38, margin_start=12, margin_end=12))
        self.auto_web = button("Allow web in Auto for this chat", self.allow_auto_web, "flat")
        self.auto_web.get_child().set_xalign(0)
        self.auto_scope = text_label("Allows plain public HTTPS addresses and reading the current page, even in the background. Searches and other tabs still ask.",
                                     "muted", max_width_chars=38, margin_start=12, margin_end=12)
        choices.append(self.auto_web)
        choices.append(self.auto_scope)
        self.reviewing = Gtk.CheckButton(label="Review picture prompts", tooltip_text="Show the words before the assistant makes a picture, to change them or say no")
        self.reviewing.set_margin_start(8)
        self.reviewing.connect("toggled", lambda b: self.set_review(b.get_active()))
        choices.append(Gtk.Separator())
        choices.append(self.reviewing)
        self.model_settings = button("Models and servers…", self.show_model_settings, "flat")
        self.model_settings.get_child().set_xalign(0)
        choices.append(self.model_settings)
        self.capable = button("What can it do?  (F1)", lambda: (self.approve.popdown(), self.key_capabilities()), "flat")
        self.capable.get_child().set_xalign(0)
        choices.append(self.capable)
        self.privacy = button("Privacy and data", self.show_privacy, "flat")
        self.privacy.get_child().set_xalign(0)
        choices.append(self.privacy)
        self.help = button("?", self.key_shortcuts, "round", "Keys (Ctrl+/)")
        head.append(self.title)
        head.append(self.approve)
        head.append(self.help)
        head.append(self.more)
        self.header = head
        self.hide_header = icon_button("go-up-symbolic", "⌃", "Hide toolbar (Ctrl+Shift+F11)", self.key_toolbar)
        head.append(self.hide_header)
        pane.append(head)
        self.show_header = icon_button("go-down-symbolic", "⌄", "Show toolbar (Ctrl+Shift+F11)", self.key_toolbar)
        self.show_header.add_css_class("reveal-toolbar")
        self.show_header.set_halign(Gtk.Align.END)
        self.show_header.set_visible(False)
        pane.append(self.show_header)
        # Across the top while this conversation has left this device, or is leaving it: from the engine's records and
        # the window's own sends, never from what a model wrote.
        self.remote = Gtk.Box(spacing=10, visible=False)
        self.remote.add_css_class("remote-banner")
        self.remote_text = text_label(hexpand=True)
        self.back = button("Back to local", self.back_to_local, tip="Hand-offs from this conversation use the local model again")
        self.remote.append(self.remote_text)
        self.remote.append(self.back)
        pane.append(self.remote)
        self.host_banner = Gtk.Box(spacing=10, visible=False, css_classes=["banner"])
        self.host_name = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.host_connect = button("Connect", self.reconnect_host)
        self.host_local = button("Use this device", self.use_device, tip="Keep this chat and switch back to an on-device model")
        for widget in (self.host_name, self.host_connect, self.host_local):
            self.host_banner.append(widget)
        pane.append(self.host_banner)
        self.tmux_banner = Gtk.Box(spacing=10, visible=False, css_classes=["banner"])
        self.tmux_name = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.disconnect = button("Disconnect", self.disconnect_tmux, tip="Require a new connection for future commands. Running builds continue.")
        self.tmux_banner.append(self.tmux_name)
        self.tmux_banner.append(self.disconnect)
        pane.append(self.tmux_banner)
        self.web_banner = Gtk.Box(spacing=10, visible=False, css_classes=["banner"])
        self.web_name = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.revoke_web = button("Revoke web access", self.disconnect_web, tip="Ask before the next web request in this chat")
        self.web_banner.append(self.web_name)
        self.web_banner.append(self.revoke_web)
        pane.append(self.web_banner)
        self.banner = Gtk.Box(spacing=10)
        self.banner.add_css_class("banner")
        self.banner_text = text_label(hexpand=True)
        self.start = button("Start", lambda: self.connect(start=True), "suggested-action")
        self.banner.append(self.banner_text)
        self.banner.append(self.start)
        pane.append(self.banner)
        self.pages = Gtk.Stack(vexpand=True)
        hint = column(12, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        hint.append(text_label("What can I help with?", "hint", xalign=0.5))
        hint.append(text_label(model.HINT, "muted", xalign=0.5))
        hint.append(button("Explore tools  ·  F1", self.key_capabilities, "quiet"))
        self.pages.add_named(hint, "empty")
        self.column = column(10, valign=Gtk.Align.END, margin_end=10, margin_bottom=6)
        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.column)
        adj = self.scroller.get_vadjustment()
        adj.connect("value-changed", self.scrolled)
        adj.connect("changed", self.resized)
        chat = Gtk.Overlay(child=self.scroller)
        self.latest = button("↓  Latest", self.to_bottom, "latest", "Go to the latest message and follow replies")
        self.latest.set_halign(Gtk.Align.CENTER)
        self.latest.set_valign(Gtk.Align.END)
        self.latest.set_visible(False)
        chat.add_overlay(self.latest)
        # Feedback floats over the transcript so copying cannot move an approval or the scroll position.
        self.copy_notice = Gtk.Label(halign=Gtk.Align.CENTER, valign=Gtk.Align.START, css_classes=["copy-notice"],
                                     can_target=False, visible=False)
        self.copy_timeout = None
        self.image_clipboard = pictures.ImageClipboard(self.win)
        chat.add_overlay(self.copy_notice)
        self.pages.add_named(chat, "chat")
        pane.append(self.pages)
        self.note = text_label(css="muted", visible=False)
        pane.append(self.note)
        self.requests = column(0, visible=False)
        pane.append(self.requests)
        pane.append(self.build_input())
        return pane

    def scrolled(self, adj):
        """Follow the bottom only when the user went there. Content that shrinks for a moment clamps the position to the
        new bottom: that is not the user, so it neither starts the following nor forgets where they were."""
        value, bottom = adj.get_value(), adj.get_upper() - adj.get_page_size()
        if value < bottom - 60:
            self.stick, self.kept = False, value
        elif self.stick or value >= self.kept:
            self.stick, self.kept = True, value
        self.latest.set_visible(not self.stick and value < bottom - 60)

    def to_bottom(self):
        self.stick = True
        self.latest.set_visible(False)
        adj = self.scroller.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())

    def resized(self, adj):
        # GtkViewport emits changed *during* allocation. Setting the adjustment there can leave the
        # thumb at the end but the child painted at its old offset. Wait until layout has finished.
        if self.scroll_pending:
            return
        self.scroll_pending = True

        def restore():
            self.scroll_pending = False
            bottom = adj.get_upper() - adj.get_page_size()
            if self.stick:
                self.to_bottom()
            elif adj.get_value() < self.kept <= bottom:
                adj.set_value(self.kept)
            self.latest.set_visible(not self.stick and adj.get_value() < bottom - 60)
        GLib.idle_add(restore)

    def build_input(self):
        box = column(6)
        box.add_css_class("inputrow")
        self.chiprow = Gtk.Box(spacing=6)
        self.chipbox = Gtk.ScrolledWindow(child=self.chiprow, visible=False, vscrollbar_policy=Gtk.PolicyType.NEVER)
        box.append(self.chipbox)
        # Renderer, on-device prompt helper and post-render check are independent choices.
        self.imagerow, self.refrow = column(8, visible=False), Gtk.Box(spacing=8, visible=False)
        self.preset_menu = Gtk.DropDown(tooltip_text="Image model on this device", visible=False)
        fit_dropdown(self.preset_menu, self.preset_advice)
        self.shape_menu = Gtk.DropDown.new_from_strings(["Auto shape"] + [s.capitalize() for s in config.IMAGE_SIZES])
        self.shape_menu.set_tooltip_text("\n".join(f"{s.capitalize()} · {w}×{h}" for s, (w, h) in config.IMAGE_SIZES.items()))
        self.preset_menu.add_css_class("image-picker")
        self.shape_menu.set_tooltip_text("Auto uses the reference shape or makes a square")
        self.preset_menu.connect("notify::selected", self.chose_preset)
        self.shape_menu.connect("notify::selected", self.chose_shape)
        self.strength = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.05, 1, 0.05)
        self.strength.set_size_request(155, -1)
        self.strength.set_digits(2)
        self.strength.set_draw_value(True)
        self.strength.set_value_pos(Gtk.PositionType.RIGHT)
        self.strength.set_tooltip_text("How far the new picture may move from the reference")
        self.refrow.append(text_label("Change", hexpand=True))
        self.refrow.append(self.strength)
        self.keep = Gtk.ToggleButton(label="Keep seed", sensitive=False,
                                     tooltip_text="Make the next picture from the same seed as the one chosen in the strip, so only your words change it")
        self.check_result = Gtk.CheckButton(label="Check result", tooltip_text="Ask the selected chat model to compare the finished picture with your prompt")
        self.check_result.connect("toggled", self.toggle_check)
        self.prompt = pictures.PromptControls(self)
        fit_dropdown(self.prompt.picker, self.prompt.advice)
        self.style = pictures.StyleControls(self)
        fit_dropdown(self.style.picker, self.style.advice)
        self.check_picker = Gtk.MenuButton(tooltip_text="Choose the model for checks and this chat")
        self.check_picker.add_css_class("quiet")
        self.check_picker.connect("notify::active", lambda b, _: b.get_active() and self.load_models())
        # The refine strip: every picture made in this conversation, oldest first. A click loads its request back.
        self.strip, self.stripbox = Gtk.Box(spacing=6, visible=False), Gtk.Box(spacing=4)
        self.older = button("‹", lambda: self.key_older(), "quiet", "The picture made before (Alt+Left)")
        self.newer = button("›", lambda: self.key_newer(), "quiet", "The picture made after (Alt+Right)")
        self.strip.append(self.older)
        self.strip.append(Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, hexpand=True, child=self.stripbox, min_content_height=THUMB + 8))
        self.strip.append(self.newer)
        box.append(self.strip)
        self.image_notice = text_label("", "muted", visible=False)
        box.append(self.image_notice)
        line = Gtk.Box(spacing=5)
        choices = column(2)
        self.attach = Gtk.MenuButton(tooltip_text="Attach a picture or a document", valign=Gtk.Align.END, popover=Gtk.Popover(child=choices))
        self.attach.add_css_class("round")
        face(self.attach, "list-add-symbolic", "+")
        for title, fn in (("Choose a file…", self.choose), ("Paste image (Ctrl+V)", self.paste_image), ("Screenshot region", self.screenshot)):
            choices.append(button(title, lambda fn=fn: (self.attach.popdown(), fn()), "flat"))
        self.entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, top_margin=6, bottom_margin=6, left_margin=4, right_margin=4)
        self.entry.connect("paste-clipboard", self.paste_image)
        self.buffer = self.entry.get_buffer()
        typed = Gtk.EventControllerKey()
        typed.connect("key-pressed", self.typed)
        self.entry.add_controller(typed)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=150, hexpand=True, child=self.entry)
        self.placeholder = Gtk.Label(label=model.ASK, xalign=0, valign=Gtk.Align.START, margin_top=6, margin_start=4,
                                     can_target=False, ellipsize=Pango.EllipsizeMode.END)
        self.placeholder.add_css_class("muted")
        self.buffer.connect("changed", lambda b: self.placeholder.set_visible(b.get_char_count() == 0))
        over = Gtk.Overlay(child=scroll, hexpand=True)
        over.add_overlay(self.placeholder)
        self.model_choices = column(2)
        models = Gtk.ScrolledWindow(child=self.model_choices, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    max_content_height=400, propagate_natural_height=True, propagate_natural_width=True)
        options = column(4)
        self.menu_purpose = text_label("Chat model", "heading", margin_start=10, margin_top=4)
        self.menu_scope = text_label("Changing this model also changes the chat.", "muted", visible=False, margin_start=10, max_width_chars=36)
        self.manage_models = button("Models and servers…", self.show_model_settings, "flat")
        self.manage_models.get_child().set_xalign(0)
        for child in (self.menu_purpose, self.menu_scope, models, Gtk.Separator(), self.manage_models):
            options.append(child)
        self.model_menu = Gtk.Popover(child=options)
        self.picker = Gtk.MenuButton(tooltip_text="Choose a host and model for this chat", popover=self.model_menu, visible=False)
        self.picker.add_css_class("quiet")
        self.picker.connect("notify::active", lambda b, _: b.get_active() and self.load_models())      # a model pulled since shows
        self.effort = Gtk.Box(spacing=3, visible=False, css_classes=["effort"],
                              tooltip_text="Reasoning effort for this OpenCode chat")
        self.work_choices = column(2)
        work_list = Gtk.ScrolledWindow(child=self.work_choices, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                       max_content_height=360, propagate_natural_height=True, propagate_natural_width=True)
        self.worker = Gtk.MenuButton(popover=Gtk.Popover(child=work_list), visible=False,
                                     tooltip_text="The model a hand-off to the work tool uses in this conversation. Choosing one sends nothing.")
        self.worker.connect("notify::active", lambda b, _: b.get_active() and self.load_work_models())
        for selector in (self.picker, self.worker, self.check_picker):
            if hasattr(selector, "set_can_shrink"):
                selector.set_can_shrink(True)
        self.imaging = Gtk.ToggleButton(label="Image", tooltip_text="Create or edit a picture. Turn off to return to chat.")
        self.imaging.add_css_class("image-mode")
        self.imaging.connect("toggled", lambda b: self.set_image_mode(b.get_active()))
        self.mic = icon_button("audio-input-microphone-symbolic", "Mic", "Speak (press again to stop) · Alt+S", self.speak)
        self.meter = orb.Meter()                                # the level while the window's recording listens, without the orb
        self.meter.set_visible(False)
        self.stop = icon_button("media-playback-stop-symbolic", "Stop", "Stop answering", self.abort)
        self.go = icon_button("go-up-symbolic", "Send", "Send (Enter)", self.send)
        self.gear = self.build_chat_settings()
        box.append(over)
        self.go.add_css_class("suggested-action")
        self.stop.add_css_class("destructive-action")
        for w in (self.attach, self.imaging, self.picker, self.preset_menu, self.prompt.preview,
                  Gtk.Box(hexpand=True), self.gear, self.meter, self.mic, self.stop, self.go):
            w.set_valign(Gtk.Align.CENTER)
            line.append(w)
        box.append(line)
        return box

    def preset_advice(self, title):
        preset = next((key for key, label in self.presets.get("labels", {}).items() if label == title), title)
        if preset not in self.presets["names"]:
            return ""
        mode = ("Create or edit" if preset in self.presets.get("edits", ()) else
                "Create or vary" if self.presets["strength"].get(preset) is not None else "Text to image")
        if self.presets.get("loras", {}).get(preset):
            mode += " · LoRAs"
        return f"{mode} · {model_guide.image(preset, title)}"

    def build_chat_settings(self):
        """Keep the composer to one row. This popover only edits the conversation named at the top."""
        content = column(8, margin_top=6, margin_bottom=6, margin_start=9, margin_end=9)
        content.append(text_label("Chat settings", "heading"))
        self.scope = one_line_label()
        content.append(self.scope)
        content.append(Gtk.Separator())
        self.chat_options = column(8)
        self.settings_model = one_line_label()
        self.settings_model.remove_css_class("muted")
        self.settings_model.add_css_class("title")
        self.chat_options.append(self.settings_model)
        self.chat_advice = text_label("", "muted")
        self.chat_options.append(self.chat_advice)
        self.chat_options.append(self.effort)
        self.thinking_hint = text_label("", "muted")
        self.chat_options.append(self.thinking_hint)
        self.chat_options.append(self.worker)
        self.work_hint = text_label("For delegated tasks in this chat. Sending to a remote model still asks first.", "muted")
        self.chat_options.append(self.work_hint)
        content.append(self.chat_options)
        content.append(self.imagerow)
        self.image_title = text_label("", "title")
        self.image_advice = text_label("", "muted")
        self.imagerow.append(self.image_title)
        self.imagerow.append(self.image_advice)
        self.imagerow.append(self.prompt.toggle)
        self.imagerow.append(text_label("Prompt model · on this device", "muted"))
        self.imagerow.append(self.prompt.picker)
        self.imagerow.append(Gtk.Separator())
        self.imagerow.append(self.style.root)
        shape = Gtk.Box(spacing=8)
        shape.append(text_label("Shape", hexpand=True))
        shape.append(self.shape_menu)
        self.imagerow.append(shape)
        self.imagerow.append(self.refrow)
        self.steps_row = Gtk.Box(spacing=8)
        self.steps = Gtk.SpinButton.new_with_range(1, 60, 1)
        self.steps.set_numeric(True)
        self.steps.set_width_chars(2)
        self.steps.connect("value-changed", lambda *_: self.tuning_label())
        self.steps_row.append(text_label("Steps", hexpand=True))
        self.steps_row.append(self.steps)
        self.reset_steps = button("Reset", lambda: self.steps.set_value(self.default_steps), "flat")
        self.steps_row.append(self.reset_steps)
        self.imagerow.append(self.steps_row)
        self.step_hint = text_label("", "muted")
        self.imagerow.append(self.step_hint)
        self.imagerow.append(self.keep)
        self.imagerow.append(Gtk.Separator())
        check = Gtk.Box(spacing=8)
        check.append(self.check_result)
        self.check_picker.set_hexpand(True)
        check.append(self.check_picker)
        self.imagerow.append(check)
        self.check_hint = text_label("The check uses this chat’s model. Changing it also changes the chat.", "muted")
        self.imagerow.append(self.check_hint)
        self.imagerow.append(Gtk.Separator())
        self.save_defaults = button("Use as image defaults", self.save_image_defaults, "flat",
                                    "Save model, style, shape, enhancement and local checks for new chats. Server access is never saved.")
        self.imagerow.append(self.save_defaults)
        scroll = Gtk.ScrolledWindow(child=content, hscrollbar_policy=Gtk.PolicyType.NEVER, width_request=345,
                                   propagate_natural_height=True, max_content_height=500)
        label = Gtk.Box(spacing=6)
        icon = "emblem-system-symbolic"
        label.append(Gtk.Image(icon_name=icon) if Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).has_icon(icon)
                     else Gtk.Label(label="⚙", css_classes=["heading"]))
        label.append(Gtk.Label(label="This chat"))
        gear = Gtk.MenuButton(child=label, direction=Gtk.ArrowType.UP, css_classes=["quiet", "chat-settings"],
                              tooltip_text="Settings for this chat", popover=Gtk.Popover(child=scroll))
        gear.connect("notify::active", lambda b, _: b.get_active() and scroll.get_vadjustment().set_value(0))
        return gear

    def tuning_label(self):
        changed = self.default_steps is not None and self.steps.get_value_as_int() != self.default_steps
        self.reset_steps.set_sensitive(changed)

    def sync_tuning(self):
        """Switch defaults together with the renderer and its reference mode. Preserve an edit across redraws."""
        reference = bool(self.chips)
        default = self.presets.get("reference_steps" if reference else "steps", {}).get(self.preset)
        key = self.preset, reference, default
        if self.step_key != key:
            self.step_key, self.default_steps = key, default
            self.steps_row.set_visible(default is not None)
            self.step_hint.set_text(f"This model uses {default} steps. More steps take longer." if default is not None
                                    else "This preset controls its own step count.")
            if default is not None:
                self.steps.set_value(default)
            self.tuning_label()

    def build_overlays(self):
        """What opens on top of the window: the quick switcher, and one sheet for the keys and for the capabilities."""
        self.switch = column(8, halign=Gtk.Align.CENTER, valign=Gtk.Align.START, margin_top=90, visible=False)
        self.switch.add_css_class("sheet")
        self.switch.set_size_request(520, -1)
        self.switch_entry = Gtk.Entry(placeholder_text="Go to a conversation")
        self.switch_entry.connect("changed", lambda _: self.fill_switcher())
        self.switch_entry.connect("activate", lambda _: self.jump())
        moving = Gtk.EventControllerKey()
        moving.connect("key-pressed", lambda _c, key, _code, _state: key in (Gdk.KEY_Up, Gdk.KEY_Down) and (self.move_switcher(-1 if key == Gdk.KEY_Up else 1) or True))
        self.switch_entry.add_controller(moving)
        self.switch_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.switch_list.connect("row-activated", lambda _, row: self.jump(row))
        self.switch_none = text_label("Nothing matches", "muted", visible=False)
        for w in (self.switch_entry, self.switch_list, self.switch_none):
            self.switch.append(w)
        self.sheet = column(10, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, visible=False)
        self.sheet.add_css_class("sheet")
        head = Gtk.Box(spacing=8)
        self.sheet_title = text_label(css="heading", hexpand=True)
        head.append(self.sheet_title)
        head.append(button("Close", self.close_sheet, "quiet", "Escape"))
        self.sheet_body = column(4)
        self.sheet.append(head)
        self.sheet.append(Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, propagate_natural_width=True,
                                             max_content_height=560, min_content_width=560, child=self.sheet_body))
        for w in (self.switch, self.sheet):
            self.over.add_overlay(w)

    def show_sheet(self, kind, title, sections, note=""):
        """One sheet on top: headings, and under each either plain lines or (keys, what they do) pairs. Every word is
        plain text: nothing in a sheet is ever markup."""
        while child := self.sheet_body.get_first_child():
            self.sheet_body.remove(child)
        self.sheet_kind, self.sheet_lines = kind, []
        self.sheet_title.set_text(title)
        grid, at = Gtk.Grid(column_spacing=16, row_spacing=3), 0           # one grid, so the keys of every group line up
        for heading, lines in sections:
            grid.attach(text_label(heading, "group"), 0, at, 2, 1)
            for line in lines:
                left, right, at = (*line, at + 1) if isinstance(line, tuple) else (None, line, at + 1)
                if left:
                    grid.attach(text_label(left, "keycap", yalign=0, margin_start=10), 0, at, 1, 1)
                grid.attach(text_label(model.soft(right), max_width_chars=70, hexpand=True, margin_start=0 if left else 10), 1 if left else 0, at, 1 if left else 2, 1)
                self.sheet_lines.append(f"{left}  {right}" if left else right)
            at += 1
        self.sheet_body.append(grid)
        if note:
            self.sheet_body.append(text_label(note, "muted", max_width_chars=70, margin_top=8))
            self.sheet_lines.append(note)
        self.switch.set_visible(False)
        self.sheet.set_visible(True)

    def close_sheet(self):
        self.sheet.set_visible(False)
        self.sheet_kind = None
        self.entry.grab_focus()

    def fill_switcher(self):
        found = model.switcher(self.sessions + [s for s in self.found if s["id"] not in {x["id"] for x in self.sessions}], self.switch_entry.get_text())
        while row := self.switch_list.get_row_at_index(0):
            self.switch_list.remove(row)
        for session in found:
            row, box = Gtk.ListBoxRow(), column(1)
            row.session = session
            title = Gtk.Label(label=model.title_text(session), xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=60)
            title.add_css_class("title")
            preview = Gtk.Label(label=model.preview_text(session), xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=70)
            preview.add_css_class("preview")
            box.append(title)
            box.append(preview)
            row.set_child(box)
            self.switch_list.append(row)
        if found:
            self.switch_list.select_row(self.switch_list.get_row_at_index(0))
        self.switch_none.set_visible(not found)

    def switch_rows(self):
        out = []
        while row := self.switch_list.get_row_at_index(len(out)):
            out.append(row)
        return out

    def move_switcher(self, by):
        rows, chosen = self.switch_rows(), self.switch_list.get_selected_row()
        if rows:
            self.switch_list.select_row(rows[max(0, min(len(rows) - 1, (chosen.get_index() if chosen else 0) + by))])

    def jump(self, row=None):
        """Enter in the quick switcher: open the chosen conversation and close the switcher."""
        row = row or self.switch_list.get_selected_row()
        self.switch.set_visible(False)
        if row:
            self.open(row.session["id"])
        self.entry.grab_focus()

    # -- small helpers

    def work(self, fn, done=None):
        """Run `fn` off the main loop; `done(result, error)` comes back on it. Only WiError texts are shown."""
        def run():
            try:
                result, error = fn(), None
            except WiError as e:
                result, error = None, e
            except Exception as e:
                if self.debug:
                    print(f"wi-assistant: {type(e).__name__}: {e}", file=sys.stderr)
                result, error = None, WiError("failed", "That did not work.")
            if done and not self.closed:
                GLib.idle_add(lambda: done(result, error) and False)
        thread = Thread(target=run, daemon=True)
        thread.start()
        return thread

    def say(self, text=""):
        self.note.set_text(model.one_line(text, 300))
        self.note.set_visible(bool(text))

    def show_privacy(self):
        self.approve.popdown()
        if self.popouts:
            return self.say("Close the extra chat windows before managing local data.")
        if self.app.fake or self.app.testing:
            return self.say("Data controls are disabled in the demo.")
        from panel import privacy_controls
        privacy_controls.show(self)

    def copy_image(self, source):
        def done(error):
            if self.closed:
                return
            if self.preview.fit.get_paintable() is source:
                self.preview.status.set_text(error or "Image copied")
            elif error:
                self.say(error)
            if not error:
                self.copied = ""
                self.show_copy_notice("Image copied")

        self.image_clipboard.copy(source, done)

    def copy(self, text, notice="Copied"):
        if not self.win.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(text)):
            self.say("Could not copy to the clipboard.")
            return False
        self.copied = text
        self.show_copy_notice(notice)
        return True

    def show_copy_notice(self, notice):
        self.copy_notice.set_text(notice)
        self.copy_notice.set_visible(True)
        if self.copy_timeout:
            GLib.source_remove(self.copy_timeout)

        def hide():
            self.copy_timeout = None
            self.copy_notice.set_visible(False)
            return False

        self.copy_timeout = GLib.timeout_add(1400, hide)

    def picture(self, path, done):
        """`done(texture or None, reason)`: at once for a picture read before, else when a worker has decoded it."""
        if path in self.textures:
            return done(*self.textures[path])

        def job():
            try:
                return load_picture(path)
            except (GLib.Error, TypeError, ValueError) as e:
                raise WiError("failed", str(e) if isinstance(e, ValueError) else "") from None

        def got(texture, error):
            if len(self.textures) > 48:
                self.textures.clear()
            self.textures[path] = (texture, error.message if error else "")
            done(*self.textures[path])
        self.work(job, got)

    def launch(self, kind, path, fallback=None):
        """Open a file, or the folder it is in, with the desktop's programs (see the backend's launch), off the main loop."""
        def job():
            return self.backend.launch(kind, path if os.path.exists(path) or not fallback else fallback)

        def done(argv, error):
            self.launched = argv
            self.say(error.message if error else "")
        self.work(job, done)

    def open_folder(self, item):
        """The folder of the saved picture, with it selected where the file manager can; the engine's copy only when
        the saved one is not known or gone."""
        self.launch("folder", item.get("saved") or item["path"], item.get("cache") or item["path"])

    def open_comfy(self):
        self.say("Opening ComfyUI…")
        self.work(self.backend.comfy, lambda r, e: self.say(e.message if e else ""))

    def session(self, ident):
        # A search result can be older than the recent list. Its model belongs to
        # the open conversation even after the search text has changed.
        recent = next((s for s in self.sessions if s["id"] == ident), None)
        active = getattr(self.convo, "session", None) if ident and ident == self.current else None
        return recent or active or next((s for s in self.found if s["id"] == ident), None)

    def job(self):
        """The send in flight for the open conversation, if any. A picture takes a while: it holds up its own
        conversation only, and Stop and its progress are shown there and nowhere else."""
        return next((j for win in [self.primary, *self.popouts] for j in win.jobs
                     if j["convo"] is self.convo or (j["id"] and j["id"] == self.current)), None)

    sending = property(lambda self: self.job() is not None)
    making = property(lambda self: bool((self.job() or {}).get("making")))
    progress = property(lambda self: (self.job() or {}).get("progress", ""))

    def busy(self):
        return self.sending or (self.current in self.running if self.current else False)

    # -- the engine

    def set_state(self, state, detail=""):
        self.state = state
        if self is self.primary:
            for child in self.popouts:
                if child.client is not self.client:
                    child.invalidate_models()
                    child.client, child.identity = self.client, self.identity
                    child.running.clear()
                    if self.client:
                        child.load_models()
                child.set_state(state, detail)
        self.agents.refresh()
        if state != "up":
            self.tmux_links.clear()
            self.web_links.clear()
        if state in ("paused", "down"):
            self.host_grants.clear()
            self.turn_images.clear()
            self.check_host = None
        if state == "paused" and self.prompt.pending:
            self.prompt.cancel_pending()
        self.banner.set_visible(state != "up" and bool(detail or STATES.get(state)))
        self.banner_text.set_text(detail or STATES.get(state, ""))
        self.start.set_visible(state == "down")
        self.entry.set_sensitive(state != "paused")
        self.controls()

    def controls(self):
        busy = self.busy()
        (self.win.add_css_class if busy else self.win.remove_css_class)("working")     # the edge light, full screen only (CSS)
        if self.image_mode:
            self.style.refresh()
        self.stop.set_visible(busy and (bool(self.current) or self.making))
        self.go.set_visible(not busy)
        self.go.set_sensitive(self.state != "paused" and not self.pasting and not self.switching and not self.prompt.pending
                              and (not self.image_mode or (self.settings_loaded and not self.style.missing)))
        self.more.set_visible(bool(self.current and self.session(self.current)))
        found = self.session(self.current) if self.current else None
        self.title.set_text(model.title_text(found) if found else "New chat" if not self.current else "Loading…")
        if self is not self.primary:
            self.win.set_title(self.title.get_text())
        named = self.chat_model(self.current)
        say(self.scope, self.title.get_text())
        self.host_banner.set_visible(bool(named.get("host")))
        if named.get("host"):
            connected = bool(self.host_args(self.current))
            say(self.host_name, model.menu_text(named) + ("" if connected else "  ·  disconnected"))
            self.host_connect.set_visible(not connected)
            self.host_connect.set_sensitive(named.get("available", False) and self.state != "paused" and not self.switching)
            self.host_local.set_sensitive(not busy and not self.switching and self.state != "paused")
        self.picker.set_visible(not self.image_mode)
        self.effort_controls(named, found, busy)
        advice = model_guide.chat(named) if named else ""
        self.chat_advice.set_text(advice)
        for picker in (self.picker, self.check_picker):
            title = model.label_text(named) if named else "Models"
            if picker.get_label() != title:
                picker.set_label(title)
            purpose = "Check model and chat model" if picker is self.check_picker else "Chat model"
            picker.set_tooltip_text(f"{purpose} · {title}\n{advice}" if named else "Models and servers")
            picker.set_sensitive(not busy and not self.switching and self.state != "paused")
        self.model_settings.set_sensitive(not self.applying_models)
        self.manage_models.set_sensitive(not self.applying_models)
        for name, choice in self.picks.items():
            (choice.add_css_class if name == named.get("name") else choice.remove_css_class)("chosen-model")
        mode = self.mode_of(self.current)
        self.approve.set_label({"ask": "Asks first", "smart": "Smart", "auto": "Auto", "all": "Allows all"}[mode])
        self.approve.set_sensitive(self.settings_loaded)
        self.approve.set_tooltip_text("Approvals · " + model.APPROVALS[mode])
        (self.approve.add_css_class if mode in ("auto", "all") else self.approve.remove_css_class)("automatic")
        self.modes["all"].set_sensitive(bool(self.current))
        for name, w in self.modes.items():
            (w.add_css_class if name == mode else w.remove_css_class)("suggested-action")
        self.stop.set_tooltip_text("Stop the picture" if self.making else "Stop answering")
        self.requests.set_sensitive(self.state == "up")
        link = self.tmux_links.active.get(self.current)
        self.tmux_banner.set_visible(bool(link))
        if link:
            say(self.tmux_name, f"tmux connected  ·  {link[1]}  ·  Shell access")
        auto_web = self.current in self.web_links.auto
        sites = sorted(self.web_links.sites.get(self.current, ()))
        self.auto_web.set_visible(bool(self.current and self.uses_tools() and mode == "auto" and not auto_web and self.state == "up"))
        self.auto_scope.set_visible(self.auto_web.get_visible())
        self.web_banner.set_visible(bool(sites or auto_web))
        if auto_web or sites:
            say(self.web_name, "Web access  ·  " + ("Auto in this chat" if auto_web else ", ".join(sites)))
        self.attach.set_sensitive(self.state != "paused")
        self.mic.set_sensitive(self.voice == "listening" or (self.voice == "idle" and self.state != "paused"))
        self.worker.set_sensitive(self.state != "paused")
        self.imaging.set_sensitive(self.state != "paused")
        self.gear.set_sensitive(self.settings_loaded and self.state != "paused")
        self.chat_options.set_visible(not self.image_mode)
        self.imagerow.set_visible(self.image_mode)
        self.prompt.preview.set_visible(self.image_mode)
        self.preset_menu.set_visible(self.image_mode and bool(self.presets["names"]))
        self.preset_menu.set_sensitive(self.state != "paused")
        if self.image_mode:
            title = self.presets.get("labels", {}).get(self.preset, self.preset) or "Choose an image model"
            tip = self.preset_advice(title)
            self.image_title.set_text(title)
            self.image_advice.set_text(tip)
            self.image_advice.set_visible(bool(tip))
            self.preset_menu.set_tooltip_text(f"{title}\n{tip}" if tip else title)
        self.attach.set_tooltip_text("Choose a reference picture" if self.image_mode else "Attach a picture or a document")
        self.image_controls(named)
        self.strip.set_visible(self.image_mode and bool(self.found_versions))
        self.keep.set_sensitive(self.seed is not None and self.state != "paused")
        self.keep.set_visible(self.seed is not None)
        self.keep.set_label(f"Keep seed {self.seed}" if self.seed is not None else "Keep seed")
        chosen = self.work_now()
        self.worker.set_visible(not self.image_mode and self.uses_tools() and len(self.work_models) > 1 and bool(chosen))
        self.work_hint.set_visible(self.worker.get_visible())
        self.thinking_hint.set_text("More reasoning can take longer. Default uses the model’s configured setting."
                                    if self.effort.get_visible() else "This model has no adjustable reasoning in this chat.")
        (self.gear.add_css_class if not self.image_mode and chosen and chosen.get("remote") else self.gear.remove_css_class)("remote")
        self.worker.set_label(("Work: " + model.label_text(chosen) + ("  ·  remote" if chosen.get("remote") else "")) if chosen else "")
        (self.worker.add_css_class if chosen and chosen.get("remote") else self.worker.remove_css_class)("remote")
        for name, w in self.work_picks.items():
            (w.add_css_class if chosen and name == chosen["name"] else w.remove_css_class)("suggested-action")
        leaving = model.remote_banner(found, self.convo.messages, self.remote_runs.get(self.current, "")) if self.current else ""
        self.remote.set_visible(bool(leaving))
        self.remote_text.set_text(leaving + (f" Hand-offs from here now use {model.label_text(chosen)}." if leaving and chosen and not chosen.get("remote") else ""))
        self.back.set_visible(bool(chosen and chosen.get("remote")))

    # -- image mode and approvals

    def image_controls(self, named):
        if not self.image_mode:
            self.refrow.set_visible(False)
            self.image_notice.set_visible(False)
            self.placeholder.set_text(model.ASK)
            self.go.set_tooltip_text("Send (Enter)")
            if self.go.has_css_class("generate"):
                self.go.remove_css_class("generate")
                face(self.go, "go-up-symbolic", "Send")
            return
        self.sync_tuning()
        self.prompt.refresh(named)
        edit = self.preset in self.presets.get("edits", ())
        variation = self.presets["strength"].get(self.preset) is not None
        self.refrow.set_visible(bool(self.chips and variation))
        self.placeholder.set_text(("Describe what to change in this picture" if edit else "Describe the entire new picture")
                                  if self.chips else model.DESCRIBE)
        self.go.set_tooltip_text("Enhance locally, then generate (Enter)" if self.prompt.toggle.get_active()
                                else "Generate as written (Enter)")
        self.go.add_css_class("generate")
        action = "Edit image" if self.chips and edit else "Vary image" if self.chips and variation else "Generate"
        if self.go.get_label() != action:
            self.go.set_label(action)
        remote = bool(named.get("host"))
        check = self.picture_check(self.current)
        if self.check_result.get_active() != check:
            self.check_result.set_active(check)
        self.check_result.set_sensitive(self.settings_loaded and not self.switching)
        self.check_picker.set_visible(check)
        self.check_hint.set_visible(check)
        self.save_defaults.set_sensitive(bool(self.preset) and not self.prompt.pending and not self.style.missing)
        info = ""
        if not self.presets["names"] and self.settings_loaded:
            info = "No image model is configured on this device."
        elif self.missing_preset and not self.preset:
            info = "The selected image model is unavailable. Choose another or restore its files."
        elif self.style.missing:
            info = "Style unavailable. Choose another style or None in This chat."
        elif self.chips and self.preset and not (variation or edit):
            info = "This model can’t use a reference. Choose an edit model or remove the picture."
        elif remote:
            info = (f"Checks send the image and prompt to {model.label_text(named)}." if check else
                    "Checks off. The picture stays in this chat and may go to the server in a later turn.")
        elif check and named and not named.get("available"):
            info = "The check model is unavailable. Choose another or turn off Check result to draw without it."
        elif self.presets.get("library_notes"):
            info = "Some models are unavailable. See Models and servers → Model folder."
        self.image_notice.set_text(info)
        self.image_notice.set_visible(bool(info))

    def picture_check(self, ident):
        """A device preference never grants private servers permission to check pictures."""
        selected = self.chat_model(ident)
        if not selected.get("host"):
            return self.local_check
        return self.check_host == (ident, *engine.host_binding(selected))

    def toggle_check(self, widget):
        value = widget.get_active()
        if value == self.picture_check(self.current):
            return
        selected = self.chat_model(self.current)
        if selected.get("host"):
            self.check_host = (self.current, *engine.host_binding(selected)) if value else None
        else:
            self.local_check = value
        self.controls()

    def image_preferences(self):
        """Never carry an approved remote check, a seed or a reference across chats."""
        return {"image_check": self.local_check, "image_enhance": self.prompt.enabled, "prompt_model": self.prompt.model,
                "image_shape": self.shape, "image_preset": self.missing_preset or self.preset,
                "image_style": self.style.recipe()}

    def save_image_defaults(self):
        self.image_defaults = self.image_preferences()
        self.save_setting(self.backend.set_image_settings, self.image_defaults)
        self.gear.popdown()
        self.say("Image defaults updated for new chats.")

    def leave_settings(self):
        """The draft follows the composer. Image choices belong to the chat being left."""
        self.gear.popdown()
        self.prompt.cancel_pending()
        if self is not self.primary and self.current:
            self.clear_access(self.current)
        if self.current and self.settings_loaded:
            self.image_choices[self.current] = self.image_snapshot()

    def image_snapshot(self):
        return {**self.image_preferences(), "explicit": self.explicit_preset,
                "steps": self.steps.get_value_as_int() if self.default_steps else None,
                "step_key": self.step_key, "strength": self.strength.get_value(),
                "fixed_seed": self.seed if self.keep.get_active() else None}

    def apply_image_settings(self, ident, patch):
        """Only live successful tool results change controls. Loading history is read-only."""
        current = self.image_snapshot() if self.current == ident and self.settings_loaded else self.image_choices.get(ident, {})
        options = image_chat.merge(current, self.image_defaults, patch, self.presets)
        self.image_choices[ident] = options
        self.turn_images[ident] = image_chat.recipe(options)
        if self.current == ident and self.settings_loaded:
            self.restore_settings()

    def restore_settings(self):
        options = self.image_choices.get(self.current, self.image_defaults)
        if not options:
            return
        self.seed = options.get("fixed_seed")
        self.keep.set_active(self.seed is not None)
        self.local_check = options.get("image_check", self.image_defaults.get("image_check", False))
        self.prompt.enabled = options.get("image_enhance", True)
        self.prompt.model = options.get("prompt_model")
        self.shape_menu.set_selected(model.shape_names().index(options.get("image_shape", "auto")))
        self.explicit_preset = options.get("explicit", bool(options.get("image_preset")))
        self.step_key = None
        self.show_preset(options.get("image_preset"))
        self.suggest_edit()
        self.style.restore(options.get("image_style"))
        self.controls()
        self.sync_tuning()
        if options.get("step_key") == self.step_key:
            if options.get("steps") and self.default_steps:
                self.steps.set_value(options["steps"])
            if "strength" in options:
                self.strength.set_value(options["strength"])

    def library_changed(self):
        self.load_models()
        if self.settings_loaded:
            self.load_settings(mode=False)

    def watch_library(self, folders):
        """Coalesce file operations and rescan only while the Image controls are open."""
        for path in list(self.library_watches):
            if path not in folders:
                self.library_watches.pop(path).cancel()
        for path in folders:
            if path in self.library_watches:
                continue
            try:
                watcher = Gio.File.new_for_path(path).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            except GLib.Error:
                continue
            watcher.connect("changed", self.library_event)
            self.library_watches[path] = watcher

    def library_event(self, watcher, file, other, event):
        if self.closed or not self.image_mode or not self.settings_loaded:
            return
        if not other and (file.get_basename() or "").startswith("."):
            return
        if self.library_timeout:
            GLib.source_remove(self.library_timeout)

        def rescan():
            self.library_timeout = 0
            if self.image_mode and not self.closed:
                self.load_settings(mode=False)
            return False
        self.library_timeout = GLib.timeout_add(450, rescan)

    def load_settings(self, mode=True):
        """The approval mode (with `mode`) and the image presets, read off the main loop. Until they are known every
        request is a card. Read again each time image mode is switched on, keeping the chosen preset while it exists."""
        self.preset_load += 1
        request = self.preset_load

        def done(result, error):
            if not mode and request != self.preset_load:
                return
            if mode:
                self.settings_loaded = True
                self.controls()
            if error:
                self.pending_image = None
                return self.say(error.message)
            if mode:
                self.approval, self.review = result[0] if result[0] in config.APPROVAL_MODES else "ask", result[2] is True
                if self is not self.primary:
                    self.approval, self.review = self.primary.approval, self.primary.review
                self.image_defaults = result[3]
                self.reviewing.set_active(self.review)
                self.controls()
                self.consider()
            if self.image_mode:
                self.watch_library(result[1].get("watch", ()))
            if not mode and result[1] == self.presets:
                return
            self.presets = result[1]
            if mode:
                self.restore_settings()
            else:
                self.show_preset(self.preset or self.missing_preset)
                self.suggest_edit()
            if mode and self.pending_image:
                pending, self.pending_image = self.pending_image, None
                if self.image_mode and pending == (self.convo, self.text()) and not self.chips:
                    self.send()
        self.work(lambda: (self.backend.approval() if mode else None, self.backend.presets(),
                           self.backend.review() if mode else None, self.backend.image_settings() if mode else None), done)

    def show_preset(self, name):
        """Keep the chosen generator even when its folder disappears mid-draft."""
        names = self.presets["names"]
        want = model.image_preset(self.presets, name)
        self.missing_preset = want if self.explicit_preset and want not in names else None
        if want not in names and not self.missing_preset:
            want = self.presets["default"] or (names[0] if names else None)
            self.explicit_preset = False
        self.updating_options = True
        labels = model.preset_labels(self.presets)
        # Gtk.DropDown auto-selects the first item in a nonempty model.
        if self.missing_preset:
            labels.append("Unavailable")
        self.preset_menu.set_model(Gtk.StringList.new(labels))
        if want in names:
            self.preset_menu.set_selected(names.index(want))
        elif self.missing_preset:
            self.preset_menu.set_selected(len(names))
        self.updating_options = False
        self.chose_preset()

    def set_image_mode(self, on):
        """Image mode takes a description and at most one reference."""
        if on and (len(self.chips) > 1 or any(c.get("kind") == "document" for c in self.chips)):
            self.imaging.set_active(False)
            return self.say("Image mode takes one picture. Remove the other attachments first.")
        if on and any(c.get("mime") == "image/gif" for c in self.chips):
            self.imaging.set_active(False)
            return self.say(model.GIF_REFERENCE)
        self.image_mode = bool(on)
        if self.imaging.get_active() != self.image_mode:
            return self.imaging.set_active(self.image_mode)
        active, other = (self.check_picker, self.picker) if self.image_mode else (self.picker, self.check_picker)
        if not active.get_popover():
            other.popdown()
            other.set_popover(None)
            active.set_popover(self.model_menu)
        self.menu_purpose.set_text("Check model" if self.image_mode else "Chat model")
        self.menu_scope.set_visible(self.image_mode)
        if self.image_mode:
            if self.settings_loaded:
                self.load_settings(mode=False)
            self.suggest_edit()
        else:
            self.pending_image = None
            if self.prompt.pending:
                self.prompt.cancel_pending()
                self.say()
            self.watch_library(())
        self.controls()

    def suggest_edit(self):
        """Offer instruction edits on first reference, without overriding a deliberate model or replay."""
        if self.image_mode and self.chips and not self.explicit_preset and self.presets.get("edits"):
            edit = model.image_preset(self.presets, None, reference=True)
            if edit in self.presets["names"]:
                self.updating_options = True
                self.preset_menu.set_selected(self.presets["names"].index(edit))
                self.updating_options = False
                self.chose_preset()

    def chose_shape(self, widget, _):
        at = widget.get_selected()
        if at < len(model.shape_names()):
            self.shape = model.shape_names()[at]

    def chose_preset(self, widget=None, *_):
        if self.updating_options:
            return
        previous = self.preset or self.missing_preset
        names, at = self.presets["names"], self.preset_menu.get_selected()
        self.preset = names[at] if at < len(names) else None
        if self.preset and self.preset != previous:
            self.style.restore()
        if self.preset and self.missing_preset:
            self.missing_preset = None
            self.preset_menu.get_model().remove(len(names))
        if widget and self.preset and self.settings_loaded:
            self.explicit_preset = True
        if (strength := self.presets["strength"].get(self.preset)) is not None:
            self.strength.set_value(strength)
        self.controls()

    def mode_of(self, ident):
        return "all" if ident and ident == self.all_in else self.approval

    def save_setting(self, setter, value):
        """Serialize preference writes, including rapid changes."""
        def save():
            try:
                if setter(value):
                    return
            except OSError:
                pass
            if not self.closed:
                GLib.idle_add(self.say, "Couldn’t save this setting. It only applies until the window closes.")
        self.settings_writer.submit(save)

    def set_approval(self, mode):
        """Choose how requests are answered. "all" is for the open conversation and this window only; the others are kept."""
        if mode == "all":
            if not self.current:
                return
            self.all_in = self.current
            self.web_links.auto.discard(self.current)
        elif mode in config.APPROVAL_MODES:
            self.save_setting(self.backend.set_approval, mode)
            for win in [self.primary, *self.popouts]:
                win.approval, win.all_in = mode, None
                if mode != "auto":
                    win.web_links.auto.clear()
                if mode == "ask":
                    win.always.clear()
                    win.tmux_links.clear()
                    win.web_links.clear()
                win.fill()
                win.consider()
            return
        self.fill()
        self.controls()
        self.consider()

    def set_review(self, on):
        """Review picture prompts: with it a picture the assistant asks to make is a card showing its words, in smart mode too."""
        if on == self.review:
            return
        self.save_setting(self.backend.set_review, bool(on))
        for win in [self.primary, *self.popouts]:
            win.review = bool(on)
            win.reviewing.set_active(win.review)
            win.draw()
            win.consider()

    def on_screen(self, ident):
        """A Wayland compositor can suspend a window on a hidden workspace without GTK hiding it."""
        return bool(ident) and ident == self.current and not self.agents.active and not self.preview.picture and not self.privacy_dialog and not self.host_dialog and not self.model_dialog and (
            (self.win.get_visible() and not self.win.is_suspended()) or getattr(self.app, "hidden", False))

    def visibility_changed(self, *_):
        self.agents.refresh()
        if self.on_screen(self.current):
            self.unseen.discard(self.current)
            self.fill()
            self.consider()

    def ask_next_time(self):
        """From a line that says a request ran by itself: back to a card for every request, here and from now on."""
        self.set_approval("ask")
        self.say("Every request asks first again.")

    def consider(self):
        """Answer the waiting requests that may run without a card (see model.decide). The rest keep their cards."""
        if self.state != "up" or not self.client:
            return
        for p in list(self.perms.waiting()):
            if self.window_for(p.get("session")) is not self:
                continue
            if self.host_args(p.get("session")) is None:
                continue
            if p.get("tool") == "wi_image" and p["state"] == "waiting":
                if "overrides" not in p:
                    p["overrides"] = model.missing_image_options(p.get("args"), self.turn_images.get(p.get("session")))
                if p["overrides"]:
                    continue  # A permission answer cannot rewrite the model’s tool arguments.
            if self.pending and self.pending.ident == p["id"] and self.pending.prompt is not None and self.pending.edited()[-1]:
                continue  # A change of mode must not approve the original prompt over an edit in progress.
            if any(j["id"] == p.get("session") and j["progress"].startswith("Checking")
                   for win in [self.primary, *self.popouts] for j in win.jobs):
                continue                                        # the picture check itself refuses any tool requests
            if p["state"] == "waiting" and (why := model.decide(p, self.mode_of(p.get("session")), self.always, self.review,
                                                               self.local_ok, self.tmux_links, self.web_links)):
                if why == "safe" and not self.on_screen(p.get("session")) and p.get("tool") not in ("wi_image", "wi_image_settings"):
                    continue                                    # out of sight, nothing changes on the desktop unasked: it waits to be opened
                if why == "local":                              # the choice on a remote card is good for one run
                    self.local_ok.discard((p.get("session"), model.work_key(p.get("work"))))
                self.answer(p["id"], True, auto=why)

    def answer_waiting(self, allow):
        """Alt+A and Alt+D: the oldest card waiting in the open conversation. Allow goes through the card, so a picture
        is made from the words as they stand in it, and a remote card (which only its own button sends) is not answered."""
        if self.pending and self.state == "up":
            self.pending.accept() if allow else self.answer(self.pending.ident, False)
            return True
        return False

    def send_remote(self, request):
        """The click on “Send to …” explicitly hands the task to a remote work model."""
        self.answer(request, True, send=True)

    def allow_auto_web(self):
        self.approve.popdown()
        if self.current and self.mode_of(self.current) == "auto" and self.state == "up":
            self.web_links.auto.add(self.current)
            self.mark(self.current)
            self.consider()

    def disconnect_web(self):
        self.web_links.disconnect(self.current)
        self.mark(self.current)
        self.say("Web access revoked. This chat will ask again.")

    def disconnect_tmux(self):
        self.tmux_links.disconnect(self.current)
        self.mark(self.current)
        self.say("Disconnected from tmux. Existing builds keep running.")

    def run_local(self, request):
        """“Run locally instead” on a remote card: nothing is sent. The request is refused with a note that asks for
        the same task on the local work model, and that one request, when it comes, runs without a second card: only
        once the refusal is in, and only within this turn (see unchosen)."""
        p, local = self.perms.items.get(request), model.work_local(self.work_models)
        if not p or not local or local.get("remote"):
            return self.say("No local work model is configured: Deny instead.")
        key = (p["session"], model.work_key(p.get("work")))
        self.answer(request, False, note=model.LOCAL_NOTE.format(name=local["name"]), then=lambda: (self.local_ok.add(key), self.consider()))

    def unchosen(self, ident):
        """A choice of “Run locally instead” that was never taken up ends with its turn: a later request is a card again."""
        self.local_ok = {k for k in self.local_ok if k[0] != ident}

    def make(self, request, text, preset, shape, changed):
        """“Make it” on a picture card. Unchanged, the model's request is allowed as it is. Changed, the picture is made
        from the user's words: a permission answer cannot alter a tool's arguments, so the model's request is denied
        (its turn ends there) and the words go to the image program directly, in this conversation, as in image mode."""
        p = self.perms.items.get(request)
        if not p or not changed:
            return self.answer(request, True)
        if not text or len(text) > model.PROMPT_LIMIT:
            return self.say("Describe the picture." if not text else f"That is longer than {model.PROMPT_LIMIT:,} characters.")
        args = {**(p.get("args") or {}), **p.get("overrides", {})}
        ref = args.get("reference") if isinstance(args.get("reference"), str) else None
        selected = model.image_preset(self.presets, args.get("preset"), reference=bool(ref), strength=args.get("strength"))
        same = (selected or self.presets.get("default")) == preset
        strength = args.get("strength") if same else None

        def go(found, error):
            if error:
                return self.say(error.message)
            chips = [{"path": found, "name": model.one_line(os.path.basename(found), 60), "kind": "image", "ours": False}] if found else []
            picture = {"preset": preset, "size": None if shape == "auto" else shape,
                       "strength": strength if found and isinstance(strength, (int, float)) and not isinstance(strength, bool) else None}
            if "seed" in args:
                picture["seed"] = args["seed"]
            if same:
                picture.update(model.image_steps(args))
                if args.get("lora"):
                    picture.update(lora=args["lora"], lora_strength=args.get("lora_strength"))
            self.answer(request, False, then=lambda: self.post(text, chips, picture=picture, session=p["session"]))
        self.work(lambda: self.backend.own_picture(ref) if ref else None, go)

    def retry(self, request):
        """Try again: the same words, preset, shape and reference; a new seed, so a new picture."""
        if self.busy() or self.state == "paused" or not self.current:
            return
        if self.host_args(self.current) is None:
            return self.reconnect_host(lambda: self.retry(request))
        ref = request.get("ref")
        chips = [{"path": ref, "name": model.one_line(os.path.basename(ref), 60), "kind": "image", "ours": False}] if ref else []
        preset = model.image_preset(self.presets, request.get("preset"))
        self.post(request["text"], chips, picture={"preset": preset, "size": request.get("size"), "strength": request.get("strength"), "literal": True,
                                                   **model.image_steps(request), **model.image_style(request)})

    def use_reference(self, path):
        """Check the picture before switching modes, leaving the draft alone on failure."""
        self.attach_file(path, as_reference=True)

    # -- models

    def show_model_settings(self, candidate=None):
        from panel import model_settings
        self.model_menu.popdown()
        self.approve.popdown()
        if self.popouts:
            return self.say("Close the extra chat windows before changing the model library.")
        model_settings.show(self, candidate)

    def invalidate_models(self):
        """Drop old menu actions and their approvals before attaching a different engine."""
        self.model_load += 1
        self.host_grants.clear()
        self.check_host = None
        self.models, self.picks, self.library_files = [], {}, []
        while child := self.model_choices.get_first_child():
            self.model_choices.remove(child)

    def models_changed(self):
        """Apply an explicit edit without carrying a grant to a new model or server."""
        self.invalidate_models()
        self.draft_host = self.choice = None
        self.applying_models = self.switching = True
        self.controls()
        self.say("Applying model settings…")

        def done(restarted, error):
            self.applying_models = self.switching = False
            if error:
                self.say(f"{error.message} {error.hint}".strip())
                self.load_models()
                self.controls()
                return
            self.say("Models saved.")
            if restarted or self.client:
                self.reattach()
            else:
                self.load_models()
                self.controls()
            self.visibility_changed()
        self.work(self.backend.apply_model_changes, done)

    def chat_model(self, ident):
        found = self.session(ident) if ident else None
        return model.current_model(self.models, found, None if ident else self.draft_host or self.choice) or {}

    def uses_tools(self):
        current = self.chat_model(self.current)
        return not current.get("host") or current.get("tools", False)

    def host_args(self, ident):
        """Client arguments for this chat. None means it needs an explicit connection first."""
        selected = self.chat_model(ident)
        if not selected.get("host"):
            return {}
        if (token := self.host_grants.get(ident)) and token == engine.host_binding(selected):
            return {"confirmed_host": token}
        return None

    def confirm_host(self, selected, then, *, sending=False, again=False):
        if self.host_dialog or not selected.get("host"):
            return
        if not selected.get("available"):
            return self.say("That model is unavailable. Check the host connection or choose another model.")
        convo, client, previous = self.convo, self.client, self.chat_model(self.current).get("name")

        def accepted():
            if self.closed or convo is not self.convo or self.state == "paused" or client is not self.client:
                return
            if selected not in self.models or previous != self.chat_model(self.current).get("name"):
                return self.say("The model changed. Choose it again to connect.")
            then(engine.host_binding(selected))

        self.host_dialog = HostDialog(self, selected, accepted, sending=sending, again=again)
        if not getattr(self.app, "hidden", False):
            self.host_dialog.present()

    def reconnect_host(self, send=None):
        """An engine may remember the conversation's host. It never remembers the user's approval."""
        def connect(token):
            if self.current and not self.busy():
                # The same server and tag can now have a different tool policy.
                return self.pick(token[0], token, after=send)
            self.host_grants[self.current] = token
            self.controls()
            if send:
                send()
            self.consider()
        self.confirm_host(self.chat_model(self.current), connect, sending=bool(send))

    def use_device(self):
        """Revoke immediately, even when the local model cannot be loaded."""
        self.host_grants.pop(self.current, None)
        self.check_host = None
        self.controls()
        if not self.current:
            self.draft_host = None
            return self.controls()
        local = next((m for m in self.models if not m.get("host") and m.get("available")), None)
        if local:
            return self.pick(local["name"])
        self.say("Disconnected. No on-device model is available.")

    def load_models(self):
        """Refresh local and configured host availability whenever the picker opens."""
        source = self.client or self.backend
        self.model_load += 1
        request = self.model_load

        def done(result, error):
            if request != self.model_load or source is not (self.client or self.backend):
                return
            if error:
                return self.say(error.message)
            models, files = result
            if models == self.models and files == self.library_files:
                return
            self.library_files = files
            self.models, self.picks = models, {}
            while child := self.model_choices.get_first_child():
                self.model_choices.remove(child)
            group = ""
            for m in models:
                if m.get("host", "local") != group:
                    group = m.get("host", "local")
                    location = f"Private server · {m['host_label']}" if m.get("host") else "On this device"
                    self.model_choices.append(text_label(location, "group",
                                                        margin_start=12, margin_top=6, max_width_chars=38))
                tools = "WI tools · " if m.get("available") and (not m.get("host") or m.get("tools")) else ""
                item = ModelButton(model.menu_text(m), tools + model_guide.chat(m), lambda m=m: self.pick(m["name"]), m["name"])
                item.set_sensitive(bool(m.get("available")))
                self.picks[m["name"]] = item
                self.model_choices.append(item)
            if files:
                self.model_choices.append(text_label("Model folder · import to Ollama", "group", margin_start=12, margin_top=6))
            for entry in files:
                item = ModelButton(f"{entry['label']}  ·  Import…", model_guide.chat(entry["label"]),
                                   lambda e=entry: self.show_model_settings(e), entry["path"])
                self.model_choices.append(item)
            self.fill()
            self.draw()
        self.work(lambda: (source.models(), self.backend.model_files() if hasattr(self.backend, "model_files") else []), done)

    def load_work_models(self):
        """The work model menu's entries, read off the main loop (a remote one is asked of the user's opencode)."""
        def done(models, error):
            if error or models == self.work_models:
                return
            self.work_models, self.work_picks = models, {}
            while child := self.work_choices.get_first_child():
                self.work_choices.remove(child)
            for m in models:
                words = model.label_text(m) + ("  ·  remote" if m.get("remote") else "  ·  on this device") + ("" if m.get("available", True) else "  ·  not available")
                self.work_picks[m["name"]] = ModelButton(words, model_guide.chat(m), lambda m=m: self.pick_work(m["name"]), m["name"])
                self.work_picks[m["name"]].set_sensitive(bool(m.get("available", True)))
                self.work_choices.append(self.work_picks[m["name"]])
            self.draw()
        self.work(self.backend.work_models, done)

    def work_now(self):
        """The work model a hand-off from the open conversation would use: its own choice, else the local one."""
        return model.work_current(self.work_models, self.work_choice.get(self.current))

    def pick_work(self, name):
        """Choose the work model for the open conversation (or the next new one). Nothing is sent by choosing: a remote
        model is only ever used by a click on the card of a request, and every new conversation starts local again."""
        self.worker.popdown()
        if any(m["name"] == name and m.get("available", True) for m in self.work_models):
            self.work_choice[self.current] = name
        self.controls()

    def back_to_local(self):
        self.work_choice.pop(self.current, None)
        self.controls()

    def effort_controls(self, named, found, busy):
        choices = named.get("efforts", ())
        visible = bool(choices and not self.image_mode and not named.get("host")
                       and (not self.current or found and found.get("kind") != "errand"))
        self.effort.set_visible(visible)
        label = model.label_text(named) if named else "Chat model"
        if not visible:
            say(self.settings_model, label)
            return
        binary = set(choices) == {"none", "medium"}
        say(self.settings_model, ("Thinking" if binary else "Effort") + " · " + label)
        self.effort.set_sensitive(not busy and not self.switching and self.state != "paused"
                                  and bool(named.get("available")) and (not self.current or bool(self.client)))
        selected = (found or {}).get("effort", "") if self.current else self.draft_effort
        if selected not in choices:
            selected = ""
        if self.effort_key != tuple(choices):
            self.effort_key, self.effort_picks = tuple(choices), {}
            labels = {"": "Default", "none": "Off", "low": "Low", "medium": "On" if binary else "Medium",
                      "high": "High", "xhigh": "Extra high"}
            while child := self.effort.get_first_child():
                self.effort.remove(child)
            for value in ("", *choices):
                item = Gtk.ToggleButton(label=labels[value], hexpand=True)
                if value:
                    item.set_group(self.effort_picks[""])
                item.connect("clicked", lambda _, v=value: self.pick_effort(v))
                self.effort_picks[value] = item
                self.effort.append(item)
        self.effort_picks[selected].set_active(True)

    def pick_effort(self, value):
        if not self.effort.get_visible() or not self.effort.get_sensitive() or value not in self.effort_picks:
            return
        client, ident = self.client, self.current
        if not ident:
            self.draft_effort = value
            return self.controls()
        if value == self.session(ident).get("effort", ""):
            return self.controls()
        self.switching = True
        self.controls()

        def done(result, error):
            self.switching = False
            if error:
                self.say(f"{error.message} {error.hint}".strip())
                self.refresh_soon()
            elif self.client is client:
                self.update_session(ident, result)
            self.controls()
        self.work(lambda: client.set_effort(ident, value), done)

    def update_session(self, ident, result):
        for item in self.sessions + self.found + [getattr(self.convo, "session", None)]:
            if item and item["id"] == ident:
                item.update(result)

    def pick(self, name, token=None, *, after=None):
        """Select a model for this conversation. Host connections require an explicit grant."""
        self.model_menu.popdown()
        client, ident, found = self.client, self.current, self.session(self.current)
        selected = next((m for m in self.models if m["name"] == name and m.get("available")), None)
        if not selected or self.busy() or self.switching or self.state == "paused":
            return
        if ident and not (client and found):
            return self.say("Wait for this chat to load before switching models.")
        changed = not ident and self.chat_model(None).get("name") != name
        if selected.get("host"):
            if found and found.get("kind") == "errand":
                return self.say("Errands run on this device. Choose a host in a new chat.")
            if self.chat_model(ident).get("name") == name and self.host_args(ident):
                return
            if not token:
                return self.confirm_host(selected, lambda grant: self.pick(name, grant))
        elif not ident:
            self.choice = name

        def remember():
            if not token or self.check_host != (ident, *token):
                self.check_host = None
            self.host_grants.pop(ident, None)
            if token:
                self.host_grants[ident] = token
            if not ident:
                if changed:
                    self.draft_effort = ""
                self.draft_host = name if token else None
        if not ident or (not token and found.get("model") == name):
            remember()
            return self.draw()
        draft = self.convo, self.text(), list(self.chips), self.image_mode
        self.switching = True
        self.controls()

        def done(result, error):
            self.switching = False
            if error:
                self.say(f"{error.message} {error.hint}".strip())
            elif self.client is client:
                remember()
                self.update_session(ident, {**result, "effort": ""})
            self.fill()
            self.draw()
            if after and not error and self.client is client and self.current == ident and self.host_grants.get(ident) == token:
                if draft == (self.convo, self.text(), self.chips, self.image_mode):
                    after()
                else:
                    self.say("The draft changed while connecting. Review it before sending.")
        route = {"confirmed_host": token} if token else {}
        self.work(lambda: client.switch_model(ident, name, **route), done)

    def connect(self, start=False, then=None, *, image_only=False):
        """Find the running engine, or start it when asked, and read its events from then on. `then(error)` is
        called once the engine is there (error None) or cannot be had."""
        if self is not self.primary:
            return self.primary.connect(start, (lambda e: not self.closed and then(e)) if then else None,
                                        image_only=image_only)
        if then:
            self.waiters.append(then)
        if start:
            self.image_start = image_only
        self.wanted = self.wanted or start
        if self.client:
            return self.flush(None)
        if self.connecting:
            return
        self.connecting, start, self.wanted = True, self.wanted, False
        image_only = start and self.image_start
        if start:
            self.set_state("starting")

        def job():
            if self.backend.paused():
                raise WiError("paused", STATES["paused"])
            client = None
            if start or self.backend.running():
                client = self.backend.connect(image_only=True) if image_only else self.backend.connect()
            return (client, self.backend.identity(client)) if client is not None else None

        def done(found, error):
            self.connecting = False
            if found is not None:
                return self.adopt(*found)
            if not error and self.wanted:                       # something asked for a start while we were only looking
                return self.connect(start=True, image_only=self.image_start)
            paused = bool(error) and error.code == "paused"
            self.set_state("paused" if paused else "down", "" if paused or not error else f"{error.message} {error.hint}".strip())
            self.flush(error or WiError("engine_down", STATES["down"]))
        self.work(job, done)

    def adopt(self, client, identity=None):
        """Attach to this engine: one reader for its events (those of a client that was replaced are dropped), the list
        and the open conversation read again. After a restart underneath, a short line says so."""
        self.tmux_links.clear()
        self.web_links.clear()
        self.client, self.identity, self.wait, self.retry_at = client, identity, 2, 0
        self.set_state("up")
        self.load_models()
        Thread(target=client.events, args=(lambda event: self.closed or GLib.idle_add(self.event, event, client),), daemon=True).start()
        self.refresh()
        self.flush(None)
        if self.resynced:
            self.resynced = False
            self.say("Reconnected")
            GLib.timeout_add_seconds(4, lambda: (self.note.get_text() == "Reconnected" and self.say()) and False)

    def reattach(self):
        """The engine was restarted underneath the window, or its event stream ended for good: let go of the old
        connection and attach to whatever runs now, without the user. What is typed, attached and shown stays; when
        nothing runs the window says so and keeps looking (see watch_pause)."""
        if self.client:
            self.client.close()
        self.tmux_links.clear()
        self.web_links.clear()
        self.invalidate_models()
        self.client, self.running, self.resynced = None, set(), True
        self.remote_runs.clear()
        self.set_state("checking")
        self.controls()
        self.fill()
        self.connect()

    def flush(self, error):
        waiters, self.waiters, self.wanted = self.waiters, [], False
        for fn in waiters:
            fn(error)

    def lost(self, detail="", of=None):
        """The engine is gone. `of` names the client that found out: news about one already replaced changes nothing."""
        if self is not self.primary:
            return self.primary.lost(detail, of)
        if of is not None and of is not self.client:
            return
        if self.client:
            self.client.close()
        self.client, self.running = None, set()
        self.set_state("down", detail)
        self.fill()

    def watch_pause(self):
        """Pausing Intelligence shows at once and stops sending; switching it back on looks for the engine again. So
        does an engine that something else started (an errand, the launcher) while this window showed it as stopped:
        its record is looked for every time (one small file), and a recorded engine that does not answer yet is asked
        less and less often (after 2 s at first, then up to every 30 s). And an engine that was restarted underneath
        the window (another process, another port) is seen here by its identity and attached to again, long before
        the old event stream gives up."""
        if self.privacy_dialog or self.applying_models:
            return True
        if not self.closed:
            self.agents.refresh()
        idle = self.state == "down" and not self.client and not self.connecting
        look, client = idle and time.monotonic() >= self.retry_at, self.client

        def job():
            paused = self.backend.paused()
            now = None if paused else self.backend.identity()
            return paused, look and now is not None and self.backend.running(), now

        def done(result, error):
            if self.privacy_dialog or self.applying_models:
                return
            paused, started, now = result or (None, False, None)
            if paused is True and self.state != "paused":
                self.lost()
                self.set_state("paused")
            elif paused is False and self.state == "paused":
                self.set_state("checking")
                self.connect()
            elif started and self.state == "down":
                self.resynced = self.resynced or bool(self.sessions)
                self.connect()
            elif look and now is not None:
                self.wait = min(self.wait * 2, 30)
                self.retry_at = time.monotonic() + self.wait
            elif client is not None and client is self.client and now is not None and now != self.identity and not self.connecting:
                self.reattach()
        if not self.closed:
            self.work(job, done)
        return not self.closed

    def event(self, event, client):
        """One engine event, on the main loop. Events of a connection that was replaced are dropped."""
        if client is not self.client or self.closed:
            return False
        kind, ident = event.get("type"), event.get("session")
        if self is self.primary and kind != "down":
            if kind == "sync":
                self.perms.sync(event.get("permissions") or [])
            elif kind == "permission":
                self.perms.add(event)
            elif kind == "permission_replied":
                self.perms.replied(event.get("id"), event.get("allowed"))
            elif kind == "part" and ident and isinstance(part := event.get("part"), dict):
                if (part.get("type") == "tool" and part.get("name") == "wi_image_settings"
                        and part.get("status") == "completed" and isinstance(part.get("settings"), dict)):
                    self.window_for(ident).apply_image_settings(ident, part["settings"])
            for child in list(self.popouts):
                child.event(event, client)
        if kind == "sync":
            self.running = set(event.get("running") or [])
            self.consider()
            self.refresh()
            self.load()
        elif kind == "down":                                    # the stream ended for good: look for the engine that runs now
            self.reattach()
        elif kind == "session":
            self.refresh_soon()
            if event.get("what") == "deleted":
                self.forget(ident)
            elif ident == self.current and not self.sending and event.get("what") in ("prompt", "compacted", "changed"):
                self.load()
        elif kind == "running":
            self.running.add(ident)
            self.mark(ident)
        elif kind == "idle":
            self.running.discard(ident)
            self.turn_images.pop(ident, None)
            self.remote_runs.pop(ident, None)
            self.unchosen(ident)
            if not self.window_for(ident).on_screen(ident):      # finished out of sight: a dot in the list until it is opened
                self.unseen.add(ident)
            self.mark(ident)
            self.refresh_soon()
            if ident == self.current:
                self.say("" if event.get("outcome") != "failed" else event.get("error") or "The answer failed.")
                self.load()
        elif kind in ("permission", "permission_replied"):
            self.consider()
            self.mark(ident)
        elif kind == "retry" and ident == self.current:
            self.say(f"The model isn’t answering. Trying again ({event.get('attempt')}).")
        elif kind in ("step", "delta", "part") and ident == self.current:
            if kind == "delta" and self.first_text is None and self.sent_at is not None:
                self.first_text = time.monotonic() - self.sent_at
                if self.debug:
                    print(f"wi-assistant: first text after {self.first_text:.2f} s", file=sys.stderr)
            if self.convo.apply(event):
                self.draw_soon()
        return False

    def mark(self, ident):
        """A conversation started, stopped or asked: its row and, when it is the open one, the pane."""
        self.fill()
        if ident == self.current:
            self.draw_soon()
        self.controls()

    # -- the list

    def refresh_soon(self):
        if not self.refreshing:
            self.refreshing = True
            GLib.timeout_add(250, lambda: setattr(self, "refreshing", False) or self.refresh() or False)

    def refresh(self):
        if self is not self.primary:
            return self.primary.refresh_soon()
        client = self.client
        if not client:
            return
        if self.listing:
            self.stale = True
            return
        self.listing = True

        def done(sessions, error):
            self.listing = False
            if error is None and client is self.client:
                if self.current:
                    self.convo.session = self.session(self.current)
                self.sessions = sessions
                self.fill()
                for child in self.popouts:
                    if child.current:
                        child.convo.session = child.session(child.current)
                    child.sessions = list(sessions)
                    child.fill()
            elif error and error.code == "engine_down":
                self.lost(of=client)
            if self.stale:
                self.stale = False
                self.refresh()
        self.work(lambda: client.sessions(60), done)

    def searched(self):
        self.query, self.found = self.search.get_text(), []
        self.agents.filter()
        self.fill()
        text, client = model.one_line(self.query, 200), self.client
        self.searches += 1
        if len(text) > 2 and client:
            n = self.searches

            def done(found, error):
                if n == self.searches and client is self.client and found:
                    self.found = found
                    self.fill()
            self.work(lambda: client.sessions(30, text), done)

    def row(self, heading, session):
        """A row's widgets; dress() puts the conversation into them, now and every time it changes."""
        row, box, row.top = Gtk.ListBoxRow(), column(2), Gtk.Box(spacing=6)
        row.heading, row.sig, row.session = None, None, session
        row.title = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1)
        row.title.add_css_class("title")
        row.top.append(row.title)
        box.append(row.top)
        row.preview = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=2, ellipsize=Pango.EllipsizeMode.END, max_width_chars=1, hexpand=True)
        row.preview.add_css_class("preview")
        box.append(row.preview)
        row.set_child(box)
        click = Gtk.GestureClick(button=3)
        click.connect("pressed", lambda *_: self.actions(row, row.session))
        row.add_controller(click)
        self.dress(row, heading, session)
        return row

    def dress(self, row, heading, session):
        """Bring one row in line with its conversation, touching only what changed: the row itself stays, so the list
        keeps its place, its selection and the pointer."""
        tags = (["asks"] if [p for p in self.perms.waiting(session["id"]) if not p.get("auto")] else []) + (["errand"] if session.get("kind") == "errand" else [])
        if session["id"] in self.tmux_links.active:
            tags.append("tmux")
        if session["id"] in self.web_links.sites or session["id"] in self.web_links.auto:
            tags.append("web")
        if tag := model.model_tag(session, self.models):
            tags.append(tag)
        if session.get("remote") is True or session["id"] in self.remote_runs:      # it has left this device: the engine's record, or a send of ours
            tags.append("remote")
        sig = (heading, model.title_text(session), model.preview_text(session), tuple(tags), session["id"] in self.running, session["id"] in self.unseen)
        row.session = session
        if sig == row.sig:
            return
        row.sig, row.tags, row.spinning, row.unseen = sig, tags, sig[4], sig[5]
        if heading != (row.heading.get_label() if row.heading else None):
            row.heading = Gtk.Label(label=heading, xalign=0) if heading else None
            if row.heading:
                row.heading.add_css_class("group")
        row.title.set_text(sig[1])
        row.preview.set_text(sig[2])
        while (child := row.title.get_next_sibling()):
            row.top.remove(child)
        if row.unseen:
            dot = Gtk.Label(label="●", valign=Gtk.Align.CENTER, tooltip_text="Finished while you were elsewhere")
            dot.add_css_class("dot")
            row.top.append(dot)
        for name in tags:
            tag = Gtk.Label(label=name, valign=Gtk.Align.CENTER, ellipsize=Pango.EllipsizeMode.END, max_width_chars=16, tooltip_text=name)
            tag.add_css_class("tag")
            if name == "remote":
                tag.add_css_class("remote")
                tag.set_tooltip_text("Work from this conversation was sent to a remote model")
            elif name == "tmux":
                tag.set_tooltip_text("This chat has shell access. Open it to disconnect.")
            row.top.append(tag)
        if row.spinning:
            row.top.append(Gtk.Spinner(spinning=True))

    def fill(self):
        """Bring the list in line with what is known, row by row: rows that stay are updated where they are."""
        self.shown = model.listed(self.sessions, self.query, self.found)
        wanted = model.rows(self.shown, self.clock())
        old, ids = {row.session["id"]: row for row in self.rows()}, {session["id"] for _, session in wanted}
        self.filling = True
        for ident, row in old.items():
            if ident not in ids:
                self.list.remove(row)
        for at, (heading, session) in enumerate(wanted):
            if row := old.get(session["id"]):
                if row.get_index() != at:
                    self.list.remove(row)
                    self.list.insert(row, at)
                self.dress(row, heading, session)
            else:
                row = self.row(heading, session)
                self.list.insert(row, at)
            if not self.agents.active and session["id"] == self.current and not row.is_selected():
                self.list.select_row(row)
        if self.agents.active or self.current not in ids:
            self.list.unselect_all()
        self.list.invalidate_headers()
        self.filling = False
        self.nothing.set_text("Nothing matches" if self.query.strip() else "No conversations yet")
        self.nothing.set_visible(not self.shown)
        self.controls()

    def rows(self):
        out, row = [], self.list.get_row_at_index(0)
        while row:
            out.append(row)
            row = self.list.get_row_at_index(len(out))
        return out

    def actions(self, anchor, session):
        """Rename and delete for one conversation. Delete asks first, in the same popover."""
        if not session:
            return
        pop, stack, ident = Gtk.Popover(), Gtk.Stack(), session["id"]
        pop.set_parent(anchor)
        menu, renaming, deleting = column(2), Gtk.Box(spacing=6), column(8)
        name = Gtk.Entry(text=model.title_text(session), width_chars=28)

        def rename():
            pop.popdown()
            self.rename(ident, name.get_text())

        def delete():
            pop.popdown()
            self.delete(ident)
        name.connect("activate", lambda _: rename())
        renaming.append(name)
        renaming.append(button("Save", rename))
        deleting.append(text_label("Delete this conversation? It cannot be brought back.", max_width_chars=30))
        answers = Gtk.Box(spacing=6)
        cancel, confirm = button("Cancel", pop.popdown), button("Delete", delete, "destructive-action")
        answers.append(cancel)
        answers.append(confirm)
        deleting.append(answers)
        ask_rename = button("Rename", lambda: (stack.set_visible_child(renaming), name.grab_focus()), "flat")
        ask_delete = button("Delete…", lambda: (stack.set_visible_child(deleting), cancel.grab_focus()), "flat")
        detach = button("Open in new window", lambda: (pop.popdown(), self.pop_out(session)), "flat")
        if self is self.primary:
            menu.append(detach)
        menu.append(ask_rename)
        menu.append(ask_delete)
        for page in (menu, renaming, deleting):
            stack.add_child(page)
        pop.set_child(stack)
        pop.connect("closed", lambda p: GLib.idle_add(lambda: p.unparent() and False))
        self.popup = {"pop": pop, "detach": detach, "rename": ask_rename, "delete": ask_delete,
                      "name": name, "confirm": confirm, "cancel": cancel}
        pop.popup()

    def rename(self, ident, title):
        client, title = self.client, model.one_line(title, model.TITLE)
        if client and title:
            self.work(lambda: client.rename(ident, title), lambda r, e: self.say(e.message) if e else self.refresh())

    def delete(self, ident):
        client = self.client
        if not client:
            return

        def done(_, error):
            if error and error.code != "not_found":
                return self.say(error.message)
            self.forget(ident)
        self.work(lambda: client.delete(ident), done)

    def forget(self, ident):
        self.clear_access(ident)
        self.sessions = [s for s in self.sessions if s["id"] != ident]
        self.found = [s for s in self.found if s["id"] != ident]
        self.running.discard(ident)
        if ident == self.current:
            if self is not self.primary and not self.text() and not self.chips:
                return self.shutdown()
            self.new()
        self.image_choices.pop(ident, None)
        self.turn_images.pop(ident, None)
        self.work_choice.pop(ident, None)
        self.fill()

    # -- the open conversation

    def new(self):
        """The blank pane. Nothing is created on the engine until something is sent."""
        self.agents.leave()
        self.preview.close()
        self.leave_settings()
        self.choice = None
        self.draft_effort = ""
        self.current, self.convo, self.sent_at, self.first_text, self.stick = None, model.Conversation(), None, None, True
        self.opened, self.kept, self.version, self.seed = set(), 0, None, None
        self.work_choice.pop(None, None)                        # every new conversation hands off locally until chosen otherwise
        self.host_grants.pop(None, None)
        self.draft_host = self.check_host = self.pending_image = None
        self.keep.set_active(False)
        self.restore_settings()
        self.loads += 1
        self.list.unselect_all()
        self.say()
        self.draw()
        self.controls()
        self.entry.grab_focus()

    def open(self, ident):
        other = self.window_for(ident)
        if other is not self and other.current == ident:
            self.primary.unseen.discard(ident)
            self.fill()
            other.retiring = False
            other.win.present()
            return
        self.agents.leave()
        self.preview.close()
        if ident == self.current:
            return
        self.leave_settings()
        self.draft_effort = ""
        self.host_grants.pop(None, None)
        self.draft_host = self.check_host = self.pending_image = None
        self.current, self.convo, self.sent_at, self.first_text, self.stick = ident, model.Conversation(), None, None, True
        self.convo.session = self.session(ident)
        self.opened, self.kept, self.version, self.seed = set(), 0, None, None
        self.keep.set_active(False)
        self.restore_settings()
        self.unseen.discard(ident)
        self.say()
        self.draw()
        self.fill()
        self.load()
        self.entry.grab_focus()

    def load(self):
        """Read the open conversation again. An answer to an older read, or for another conversation, is dropped."""
        ident, client, convo = self.current, self.client, self.convo
        if not (ident and client):
            return
        self.loads += 1
        n = self.loads
        known = {p["id"] for p in self.perms.waiting(ident) if p["state"] == "waiting"}
        unlisted = not any(s["id"] == ident for s in self.sessions)
        prior_model = (self.session(ident) or {}).get("model")

        def done(result, error):
            if n != self.loads or convo is not self.convo or client is not self.client:
                return
            if error:
                if error.code == "not_found":
                    self.forget(ident)
                elif error.code == "engine_down":
                    self.lost(of=client)
                return self.say(error.message)
            # Direct opens and reconnects can lack a sidebar record. Don't undo
            # a model selection made while this read was in flight.
            if result[2] and (self.session(ident) or {}).get("model") == prior_model:
                convo.session = result[2]
            convo.load(result[0])
            # Stop or a reply from another client can retire a request without a matching stream event.
            # Only retire requests that were already waiting when this read began.
            for request in known.difference(p["id"] for p in result[1]):
                if self.perms.items[request]["state"] == "waiting":
                    self.perms.gone(request)
            for p in result[1]:
                self.perms.add(p)
            self.consider()
            self.fill()
            self.draw()
        self.work(lambda: (client.messages(ident), client.permissions(ident), client.get(ident) if unlisted else None), done)

    def items(self):
        if self.current and not self.convo.loaded and not self.convo.messages:
            return [{"kind": "note", "key": "loading", "text": "Loading…" if self.client else ""}]
        return model.view_items(self.convo.messages, self.perms.of(self.current) if self.current else (), self.busy(),
                                self.session(self.current) if self.current else None, self.models, self.progress,
                                model.work_stronger(self.work_models) if self.uses_tools() else None, copy_actions=True, presets=self.presets)

    def draw_soon(self):
        """Deltas arrive many times a second; they are drawn together at most every 40 ms."""
        if not self.redraw:
            self.redraw = True
            GLib.timeout_add(40, lambda: setattr(self, "redraw", False) or self.draw() or False)

    def draw(self):
        """Bring the pane in line with the items. A widget is kept by its item's key wherever the item now stands, so
        an item that arrives in the middle (a card, a note, a late error) or a re-read never makes what follows again:
        opened details stay open and the content never shrinks under the reader. New widgets are made a chunk at a
        time so a long conversation never holds the main loop."""
        items = self.items()
        self.pages.set_visible_child_name("chat" if items or self.current else "empty")
        have, kinds = {item["key"]: (item, widget) for item, widget in self.drawn}, {item["key"]: item["kind"] for item in items}
        for item, widget in self.drawn:
            if kinds.get(item["key"]) != item["kind"]:
                self.column.remove(widget.root)
                have.pop(item["key"], None)
        self.drawn, before, made = [], None, 0
        for item in items:
            if old := have.pop(item["key"], None):
                widget = old[1]
                if old[0] != item:
                    widget.update(item)
            elif made < CHUNK or (item["kind"] == "permission" and item["state"] == "waiting"):
                widget, made = MAKERS.get(item["kind"], Line)(self, item), made + 1
                self.column.insert_child_after(widget.root, before)
            else:
                continue                                        # made on the next pass, in its place
            if widget.root.get_prev_sibling() is not before:
                self.column.reorder_child_after(widget.root, before)
            self.drawn.append([item, widget])
            before = widget.root
        for _, widget in have.values():                         # a key that was there twice
            self.column.remove(widget.root)
        if len(items) > len(self.drawn):
            GLib.idle_add(lambda: self.draw() and False)
        self.show_request()
        self.draw_strip()
        self.controls()

    def show_request(self):
        """Keep the oldest request in a fixed spot above the input. The transcript holds only receipts.
        Use arrival order even if an earlier tool step was inserted later, so the shortcuts match the buttons."""
        cards = {w.ident: w for item, w in self.drawn if item["kind"] == "permission" and w.state == "waiting"}
        queue = [cards[p["id"]] for p in self.perms.waiting(self.current) if p["id"] in cards] if cards else []
        first = queue[0] if queue else None
        if self.pending is not first:
            if self.pending:
                focus = self.win.get_focus()
                if focus and focus.is_ancestor(self.pending.card):
                    self.entry.grab_focus()
                self.requests.remove(self.pending.card)
            self.pending = first
            if first:
                self.requests.append(first.card)
            self.requests.set_visible(bool(first))
        if first:
            title = "Remote approval" if first.remote else "Connect to tmux" if first.tmux else "Web access" if first.web else "Approval needed"
            first.heading.set_text(title if len(queue) == 1 else f"{title}  ·  1 of {len(queue)}")
            if first.prompt is not None:
                first.prompt_changed()

    # -- the refine strip

    def draw_strip(self):
        """Bring the strip in line with the pictures made in this conversation: one small button each, oldest first,
        its words in its tooltip (plain text). Thumbnails are decoded off the main loop like every picture."""
        found = model.versions(self.convo.messages)
        if [(v["key"], v["path"]) for v in found] != [(v["key"], v["path"]) for v in self.found_versions]:
            while child := self.stripbox.get_first_child():
                self.stripbox.remove(child)
            self.thumbs = {}
            for v in found:
                thumb = button("", lambda v=v: self.pick_version(v["key"]), "thumb")
                thumb.set_size_request(THUMB, THUMB)

                def show(texture, _reason, thumb=thumb):
                    if texture:
                        thumb.set_child(Gtk.Picture(paintable=texture, can_shrink=True, content_fit=Gtk.ContentFit.COVER, width_request=THUMB, height_request=THUMB))
                self.picture(v["path"], show)
                self.thumbs[v["key"]] = thumb
                self.stripbox.append(thumb)
        self.found_versions = found
        for v in found:
            self.thumbs[v["key"]].set_tooltip_text(model.bubble(v["prompt"], 600) or "No words are known for this picture")
            (self.thumbs[v["key"]].add_css_class if v["key"] == self.version else self.thumbs[v["key"]].remove_css_class)("chosen")

    def pick_version(self, key):
        """Load a picture's request back into the input to change it: its words, preset, shape, seed and reference; and
        bring the picture itself into view. Nothing is made until Send."""
        v = next((v for v in self.found_versions if v["key"] == key), None)
        if not v:
            return
        self.version, self.seed = key, v["seed"]
        self.prompt.reset(literal=True)
        self.buffer.set_text(v["prompt"])
        if v["preset"]:
            self.explicit_preset = True
            self.show_preset(v["preset"])
        self.style.restore(v)
        self.controls()
        self.updating_options = True
        self.shape_menu.set_selected(model.shape_names().index(v["size"]) if v["size"] in model.shape_names() else 0)
        self.updating_options = False
        for chip in self.chips:
            self.unattach(chip)

        def restore():
            if self.version != key:
                return
            if v["strength"] is not None:
                self.strength.set_value(v["strength"])
            if self.default_steps is not None:
                self.steps.set_value(v.get("steps", self.default_steps))
        if v["ref"]:
            self.attach_file(v["ref"], then=restore, version=key)
        else:
            restore()
        self.draw_strip()
        self.controls()
        self.reveal(key)
        self.entry.grab_focus()

    def step_version(self, by):
        if self.image_mode and (v := model.step_version(self.found_versions, self.version, by)):
            self.pick_version(v["key"])
        return self.image_mode and bool(self.found_versions)

    def reveal(self, key):
        """Scroll the conversation so the item with this key is at the top of what is seen."""
        widget = next((w for item, w in self.drawn if item["key"] == key), None)
        ok, box = widget.root.compute_bounds(self.column) if widget else (False, None)
        if ok:
            adj = self.scroller.get_vadjustment()
            self.stick = False
            self.kept = max(0, min(box.get_y() - 8, adj.get_upper() - adj.get_page_size()))
            adj.set_value(self.kept)

    def answer(self, request, allow, auto="", always=False, send=False, note="", then=None, connect_tmux=False, site=""):
        """Allow or deny one request. The choice is sent once; until the engine has it nothing runs. `auto` says the
        app is answering by itself and why; `always` also allows the request's class for the rest of its conversation.

        A remote work request is allowed only with `send`, which nothing but the card's own
        “Send to …” button passes: then, and only then, the engine is told that the owner confirmed (confirm_remote),
        which also allows it. `note` goes with a refusal (the model may carry on); `then()` runs once a refusal is in."""
        client, p = self.client, self.perms.items.get(request)
        if p and self.window_for(p["session"]) is not self:
            return
        kind = model.class_of(p)[0] if p else None
        # A plain denial stops the turn. Denying with a note can resume inference.
        route = self.host_args(p["session"]) if p and (allow or note or then) else {}
        if route is None:
            if not auto:
                self.say("Connect to the host before replying, or stop the task.")
            return
        if allow is True and p and p.get("tool") == "wi_desk_act" and not kind:
            return self.say("The desktop request could not be verified. Deny it and ask again.")
        remote = kind == "work.remote" and allow is True
        if remote and (send is not True or auto):
            return self.say("Sending this off this device takes a click on “Send to”.")
        shell = kind == "tmux.build" and allow is True
        if shell:
            if self.state != "up" or not (resolved := model.tmux_target(p)):
                return self.say("The tmux target could not be verified.")
            target = dict(resolved)
            link = self.tmux_links.active.get(p["session"])
            if connect_tmux:
                if (auto or p["session"] != self.current or not self.pending or self.pending.ident != request
                        or self.pending.target != target):
                    return
            elif auto != "tmux" or not self.tmux_links.allows(p):
                return self.say("Shell access requires a click on “Connect and run”.")
        elif connect_tmux:
            return
        web = p and model.web_request(p) and allow is True
        if site and (not web or auto or site != model.web_origin(p)):
            return
        if web:
            if self.state != "up":
                return
            if auto:
                if auto != "web" or not self.web_links.allows(p, self.mode_of(p["session"])):
                    return
            elif (p["session"] != self.current or not self.pending or self.pending.ident != request
                  or not self.pending.web or (site and self.pending.site != site)):
                return
        if not (client and p and self.perms.choose(request, allow, auto)):
            return
        self.replying.add(request)
        if site:
            self.web_links.begin(p)
        if connect_tmux:
            self.tmux_links.begin(p)
            self.fill()
        if remote:                                              # known here before the engine says so: the banner is never late
            self.remote_runs[p["session"]] = model.work_card(p.get("work"))["label"]

        def done(_, error):
            self.replying.discard(request)
            if site and error:
                self.web_links.finish(p, site, False)
            if web and auto and error and error.code != "not_found" and client is self.client:
                self.web_links.disconnect(p["session"])
            if connect_tmux and error:
                self.tmux_links.finish(p, False)
            if shell and error and link and self.tmux_links.active.get(p["session"]) is link:
                self.tmux_links.disconnect(p["session"])
            if error and remote:
                self.remote_runs.pop(p["session"], None)
            if error and error.code == "not_found":             # answered elsewhere, or the conversation ended
                self.perms.gone(request)
                self.load()
            elif error:
                self.perms.failed(request)
                self.say(error.message)
            else:
                self.perms.replied(request, allow)
                if site:
                    self.web_links.finish(p, site, p["state"] == "allowed" and client is self.client)
                    self.consider()
                if connect_tmux:
                    self.tmux_links.finish(p, p["state"] == "allowed" and client is self.client)
                    self.consider()
                if always and allow is True and kind in model.ALWAYS and p["state"] == "allowed":
                    self.always.add((p["session"], kind))
                    self.consider()
                if then and p["state"] == "denied":
                    then()
            self.mark(p["session"])
        self.draw()
        if remote:
            return self.work(lambda: client.confirm_remote(p["session"], request, **route), done)
        if web:
            def web_allowed():
                if client is not self.client or self.closed or self.state != "up":
                    return False
                if auto:
                    return self.web_links.allows(p, self.mode_of(p["session"]))
                return not site or self.web_links.pending.get(p["session"]) is p
            return self.work(lambda: model.approve_web(client, p, web_allowed, **route), done)
        if shell:
            def connected():
                # Recheck after the worker reads the permission and resolves the current pane.
                linked = (self.tmux_links.pending.get(p["session"]) is p if connect_tmux
                          else link is self.tmux_links.active.get(p["session"]))
                return linked and target == model.tmux_target(p) and client is self.client
            return self.work(lambda: client.confirm_tmux(p["session"], request, target, connected, **route), done)
        self.work((lambda: client.reply_permission(p["session"], request, False, note, **route)) if note and allow is not True
                  else (lambda: client.reply_permission(p["session"], request, allow is True, **route)), done)

    def abort(self):
        client, ident = self.client, self.current
        if self.making:                                         # a picture: this request's own, running or still waiting its turn
            return self.job()["cancel"].set()
        if client and ident:
            self.work(lambda: client.abort(ident), lambda r, e: e and self.say(e.message))

    # -- the input

    def pressed(self, key, state, typing=False):
        """A key press as its action in the keys table (model.KEYS): handled by the method key_<action>, which says
        False to let the key through to whatever is focused."""
        found = model.key_action(Gdk.keyval_name(key) or "", {name for name, mask in MODS if state & mask}, typing)
        return bool(found) and getattr(self, "key_" + found[0])(found[1]) is not False

    def typed(self, _, key, _code, state):
        return self.pressed(key, state, typing=True)

    def key(self, _, key, _code, state):
        if self.agents.active:
            # Terminal shortcuts and input never approve, stop or send a hidden WI conversation.
            return self.agents.central.key(_, key, _code, state)
        if self.preview.picture and key not in (Gdk.KEY_Escape, Gdk.KEY_F11):
            if key == Gdk.KEY_c and state & Gdk.ModifierType.CONTROL_MASK:
                self.preview.copy_image()
                return True
            # Widget keys still work. Chat shortcuts (including approval) cannot act behind the picture.
            return False
        return self.pressed(key, state)

    def key_send(self, _=None):
        self.send()

    def key_newline(self, _=None):
        return False                                            # the text view adds the line itself

    def key_new(self, _=None):
        self.new()

    def key_window(self, _=None):
        self.pop_out()

    def key_search(self, _=None):
        """The list's search; with the list folded away (focus mode, full screen) the switcher, which searches them all."""
        if self.sidebar.get_visible():
            return self.search.grab_focus()
        self.key_switcher() if not self.switch.get_visible() else self.switch_entry.grab_focus()

    def key_input(self, _=None):
        self.entry.grab_focus()

    def key_down(self, _=None):
        self.step(1)

    def key_up(self, _=None):
        self.step(-1)

    def key_next(self, _=None):
        self.go_to(model.cycle(self.shown, self.current, 1))

    def key_previous(self, _=None):
        self.go_to(model.cycle(self.shown, self.current, -1))

    def key_jump(self, n):
        self.go_to(model.nth(self.shown, n))

    def key_attention(self, _=None):
        """The next conversation that needs the user; says so when none does."""
        asking = {p["session"] for p in self.perms.waiting() if not p.get("auto")}
        ident = model.attention(self.shown, asking, self.unseen, self.running, self.current, self.attended)
        self.attended = (self.attended if ident and ident not in self.attended else set()) | ({ident} if ident else set())
        self.go_to(ident) if ident else self.say("Nothing else needs you.")

    def key_switcher(self, _=None):
        if self.switch.get_visible():
            self.switch.set_visible(False)
            return self.entry.grab_focus()
        self.sheet.set_visible(False)
        self.switch_entry.set_text("")
        self.fill_switcher()
        self.switch.set_visible(True)
        self.switch_entry.grab_focus()

    def key_shortcuts(self, _=None):
        if self.sheet_kind == "keys":
            return self.close_sheet()
        self.show_sheet("keys", "Keys", model.sheet(), model.GLOBAL_NOTE)

    def key_capabilities(self, _=None):
        """What the assistant can do, read now from the configuration the engine is generated from."""
        if self.sheet_kind == "capabilities":
            return self.close_sheet()
        self.show_sheet("capabilities", "What the assistant can do", [("Reading…", [])])
        mode = self.mode_of(self.current)

        def done(caps, error):
            if self.sheet_kind == "capabilities":
                self.show_sheet("capabilities", "What the assistant can do", [("Could not be read", [error.message])] if error else model.capability_page(caps, mode, self.review))
        self.work(self.backend.capabilities, done)

    def key_speak(self, _=None):
        self.speak()

    def key_fullscreen(self, _=None):
        self.win.unfullscreen() if self.full() else self.win.fullscreen()

    def key_toolbar(self, _=None):
        visible = not self.header.get_visible()
        self.header.set_visible(visible)
        self.show_header.set_visible(not visible)
        self.refit()
        self.entry.grab_focus()

    def key_hide(self, _=None):
        """Escape: cancel the window's own recording, else close what is open on top (the switcher, a sheet), else hide
        the window. The program stays, and the desktop's key or `wi-assistant` shows it again where it was. In focus
        mode it hides at once: the window comes back full screen anyway."""
        if self.voice in ("starting", "listening"):
            return self.cancel_voice()
        if self.preview.picture:
            return self.preview.close()
        if self.gear.get_active():
            return self.gear.popdown()
        if self.switch.get_visible() or self.sheet.get_visible():
            self.switch.set_visible(False)
            return self.close_sheet()
        if self.full() and not self.focus["focus"]:
            return self.win.unfullscreen()
        if self is not self.primary:
            if self.text() or self.chips:
                return self.say("This window has a draft. Close the window to discard it.")
            return self.win.close()
        self.win.set_visible(False)

    def key_allow(self, _=None):
        return self.answer_waiting(True)

    def key_deny(self, _=None):
        return self.answer_waiting(False)

    def key_older(self, _=None):
        return self.step_version(-1)

    def key_newer(self, _=None):
        return self.step_version(1)

    def go_to(self, ident):
        if ident:
            self.open(ident)

    def step(self, by):
        if ident := model.neighbour(self.shown, self.current, by):
            self.open(ident)

    def text(self):
        return self.buffer.get_text(self.buffer.get_start_iter(), self.buffer.get_end_iter(), False)

    def send(self):
        """Send what is typed, with the attached pictures. A new conversation is created first, the engine started
        when it is not running; the words show at once and come back into the entry when sending fails."""
        text = self.text().strip()
        if not text or self.state == "paused" or self.busy() or self.switching or self.pasting or self.prompt.pending:
            return
        if self.image_mode and not self.settings_loaded:
            return self.say("Loading image settings…")
        if self.image_mode and self.style.missing:
            return self.say("Style unavailable. Choose another style or None in This chat.")
        if self.image_mode and not self.preset:
            return self.say("Choose an available image model first." if self.presets["names"]
                            else "No image model is configured on this device.")
        if self.image_mode and self.prompt.original is None:
            try:
                text = image_retry.resolve(text, self.convo.messages, self.version, has_reference=bool(self.chips))
            except ValueError as error:
                return self.say(str(error))
        limit = model.PROMPT_LIMIT if self.image_mode else engine.TEXT_LIMIT
        if len(text) > limit:
            return self.say(f"That is longer than {limit:,} characters.")
        chips = self.chips
        if self.image_mode and chips and self.preset and self.preset not in self.presets.get("edits", ()) and self.presets["strength"].get(self.preset) is None:
            return self.say("Choose an image model that takes a reference, or remove the picture.")
        if not self.uses_tools() and any(c.get("kind") == "document" and c.get("inline") is None for c in chips):
            return self.say("This document requires the work tool. Choose a model with tools first.")
        if self.host_args(self.current) is None:
            return self.reconnect_host(self.send)
        extra = "" if self.image_mode else self.extra(chips)
        if len(extra) > engine.EXTRA_LIMIT:
            return self.say("The attached text is too long to send with one message: remove a document.")
        # Snapshot controls before clearing the reference, which changes the sampler defaults.
        shape = None if self.shape == "auto" else self.shape
        strength = round(self.strength.get_value(), 2) if chips and self.presets["strength"].get(self.preset) is not None else None
        seed = self.seed if self.keep.get_active() else None
        picture = None
        if self.image_mode:
            picture = {"preset": self.preset, "size": shape, "strength": strength, "seed": seed, **self.style.recipe()}
            if self.prompt.toggle.get_active():
                picture.update(enhance=True, prompt_model=self.prompt.effective)
            if self.prompt.literal:
                picture["literal"] = True
                picture["original"] = self.prompt.original
                picture["was_literal"] = self.prompt.was_literal
            if self.default_steps is not None:
                self.steps.update()
                if self.steps.get_value_as_int() != self.default_steps:
                    picture["steps"] = self.steps.get_value_as_int()
        self.prompt.reset()
        self.buffer.set_text("")
        self.set_chips([])
        self.post(text, chips, picture=picture, extra=extra)

    def extra(self, chips, work=None, *, include_image=True):
        """What follows the words, in the fixed forms of model.documents_text and model.work_note: the attached
        documents, and the work model when this conversation's choice is not the one the tool would take by itself."""
        chosen = work or (self.work_now() or {}).get("name")
        named = chosen if self.uses_tools() and self.work_models and chosen != self.work_models[0]["name"] else ""
        note = image_chat.note(image_chat.recipe(self.image_snapshot())) if include_image and self.uses_tools() and self.settings_loaded else ""
        return model.documents_text([c for c in chips if c.get("kind") == "document"]) + model.work_note(named) + note

    def gather(self, item, then):
        """The pictures and documents that went with an earlier message, checked again off the main loop (a document's
        text is read again; one that is gone or no longer allowed is left out): then(chips)."""
        def job():
            chips = [{"path": p, "name": model.one_line(os.path.basename(p), 60), "kind": "image", "ours": False} for p in item["files"] if os.path.isfile(p)][:engine.MAX_FILES]
            for path in item.get("docs") or []:
                try:
                    chips.append({**model.check_document(path, chips, self.backend.home(), self.backend.readable), "ours": False})
                except ValueError:
                    pass
            return chips
        self.work(job, lambda chips, error: then(chips or []))

    def ask_again(self, item, name, token=None):
        """The same words (and the pictures and documents that are still there) to another model, in a new conversation
        titled like this one. It becomes the open conversation; the first stays in the list to compare."""
        if self.state == "paused" or self.sending:
            return
        if len(item["text"]) > engine.TEXT_LIMIT:
            return self.say(f"That is longer than {engine.TEXT_LIMIT:,} characters.")
        found, convo = self.session(self.current), self.convo
        selected = next((m for m in self.models if m["name"] == name and m.get("available")), None)
        if not selected:
            return self.say("That model is no longer available.")
        if selected.get("host") and not token:
            return self.confirm_host(selected, lambda grant: self.ask_again(item, name, grant), sending=True, again=True)

        def go(chips):
            if convo is not self.convo or self.state == "paused" or selected not in self.models:
                return
            if token and not selected["tools"] and any(c.get("kind") == "document" and c.get("inline") is None for c in chips):
                return self.say("This document requires the work tool. Choose a model with tools first.")
            self.new()
            if token:
                self.host_grants[None] = token
                self.draft_host = name
            self.post(item["text"], chips, name, model.title_text(found) if found else None, extra=self.extra(chips, include_image=False))
        if not item.get("docs"):                                # pictures alone need no reading: at once, as before
            return go([{"path": p, "name": model.one_line(os.path.basename(p), 60), "kind": "image", "ours": False} for p in item["files"] if os.path.isfile(p)][:engine.MAX_FILES])
        self.gather(item, go)

    def stronger(self, item):
        """“Try on a stronger model”: ask, in this conversation, for a hand-off of the same question to the remote work
        model. That sends nothing off this device: the assistant then asks to use the work tool with that model, and
        the card of that request is what sends, on its own click."""
        strong, ident = item.get("stronger"), self.current
        if not strong or not ident or self.busy() or self.state == "paused":
            return
        if self.host_args(ident) is None:
            return self.reconnect_host(lambda: self.stronger(item))
        text = model.HANDOFF.format(name=strong["name"]) + item["text"]
        if len(text) > engine.TEXT_LIMIT:
            return self.say(f"That is longer than {engine.TEXT_LIMIT:,} characters.")
        self.work_choice[ident] = strong["name"]

        def go(chips):
            if ident == self.current and not self.busy():
                self.post(text, chips, extra=model.documents_text([c for c in chips if c.get("kind") == "document"]) + model.work_note(strong["name"]))
        self.gather(item, go)

    def post(self, text, chips, name=None, title=None, picture=None, extra="", session=None):
        """Show the words and send them: to the open conversation, or to a new one on `name` (default: this window's choice).
        With `picture` only a fresh draft can opt in to on-device prompt assistance.
        The picture stays in the conversation. Only an enabled result check requests an immediate model turn.
        `extra` follows the words to the model in its fixed form (documents, the work model) and is not drawn as words."""
        # A reviewed picture belongs to the chat that requested it, even if the user switched
        # conversations while the engine was acknowledging the refusal of the original prompt.
        target = session or self.current
        choices = image_chat.recipe(self.image_snapshot()) if extra and target == self.current else {}
        if choices and not extra.endswith(image_chat.note(choices)):
            choices = {}
        route = self.host_args(target)
        if route is None:
            return self.say("Connect to the host before sending to this chat.")
        check = picture is not None and self.picture_check(target)
        check_model = self.chat_model(target).get("name") if check else None
        image_only = picture is not None and not check and not route
        effort = self.draft_effort if not target and not name and not route else ""
        convo, name = self.convo if target == self.current else model.Conversation(), name or self.draft_host or self.choice
        self.unchosen(target)
        ref = chips[0]["path"] if picture is not None and chips else None
        pictures = [c for c in chips if c.get("kind") != "document"]
        convo.say(text + extra, [] if picture is not None else pictures, None if picture is None else {"reference": ref})
        job = {"convo": convo, "id": target, "making": picture is not None, "progress": "", "cancel": Event()}
        job["temporary"] = [c["path"] for c in chips if c.get("ours")]
        self.jobs.append(job)
        if convo is self.convo:
            self.sent_at, self.first_text = time.monotonic(), None
            self.to_bottom()
            self.say()
            self.draw()

        def failed(error):
            self.jobs.remove(job)
            if convo.said in convo.messages:
                convo.messages.remove(convo.said)
            convo.said = None
            if convo is self.convo:
                if not self.text().strip():
                    if picture and picture.get("literal"):
                        self.prompt.reset(literal=True, original=picture.get("original"), was_literal=picture.get("was_literal", False))
                    self.buffer.set_text(text)
                self.set_chips(chips)
                if picture and picture.get("steps") and self.default_steps is not None and self.preset == picture.get("preset"):
                    self.steps.set_value(picture["steps"])
                self.draw()
            else:
                for path in job["temporary"]:
                    Path(path).unlink(missing_ok=True)
            self.say(f"{error.message} {error.hint}".strip())
            if error.code == "engine_down":
                self.lost(of=job.get("client"))

        def sent(ident, error):
            if error:
                self.running.discard(ident)                     # nothing was started: the conversation can be sent to again
                failed(error)
                return self.fill()
            here = self.job() is job
            self.jobs.remove(job)
            for path in job["temporary"]:
                if picture is not None:    # Try again needs the reference until the window closes
                    self.shots.append(path)
                else:
                    Path(path).unlink(missing_ok=True)
            if picture is not None and here:
                self.version = None
                self.load()
            self.draw()
            self.controls()

        def created(made, error):
            if error:
                return failed(error)
            if route:
                self.host_grants[made["id"]] = route["confirmed_host"]
                if check and self.check_host == (None, *route["confirmed_host"]):
                    self.check_host = (made["id"], *route["confirmed_host"])
            if convo is self.convo:
                self.current = made["id"]
                self.draft_effort = ""
                self.host_grants.pop(None, None)
                self.draft_host = None
                if None in self.work_choice:                    # chosen on the blank pane: it is this conversation's
                    self.work_choice[made["id"]] = self.work_choice.pop(None)
                self.sessions = [made] + [s for s in self.sessions if s["id"] != made["id"]]
                self.fill()
            deliver(made["id"])

        def progress(words):
            """From the worker: the program's progress under the bubble. Once the check begins the picture is in the
            conversation, so it is read, and Stop is for the model again."""
            if job not in self.jobs:
                return
            brief, _ = image_details.preview(picture, self.presets, reference=bool(ref))
            job["progress"] = words + (" · " + brief if brief and not words.startswith("Checking") else "")
            if words.startswith("Checking"):
                job["making"] = False
            if self.job() is job:
                if not job["making"]:
                    self.load()
                self.draw_soon()

        def deliver(ident):
            client = job["client"] = self.client
            job["id"] = ident
            self.running.add(ident)
            if picture is not None:
                return self.work(lambda: client.image_turn(ident, text, picture.get("preset"), picture.get("size"), ref, picture.get("strength"), cancel=job["cancel"],
                                                           seed=picture.get("seed"), progress=lambda words: self.closed or GLib.idle_add(lambda: progress(words) and False),
                                                           check=check, check_model=check_model, enhance=picture.get("enhance", False),
                                                           prompt_model=picture.get("prompt_model"), **model.image_steps(picture),
                                                           **{k: picture[k] for k in ("lora", "lora_strength") if picture.get(k) is not None}, **route),
                                 lambda _, error: (self.running.discard(ident), self.mark(ident), sent(ident, error)))
            self.turn_images[ident] = choices
            files = [c["path"] for c in pictures]
            self.work((lambda: client.send(ident, text, files, extra, **route)) if extra else (lambda: client.send(ident, text, files, **route)),
                      lambda _, error: sent(ident, error))

        def begin(error):
            client = self.client
            if error or not client:
                return failed(error or WiError("engine_down", STATES["down"]))
            if target:
                return deliver(target)
            options = {"image_only": True} if image_only else route
            if effort:
                options = {**options, "effort": effort}
            self.work(lambda: client.create(title or text, model=name, **options), created)
        self.connect(start=True, then=begin, image_only=image_only)

    def set_chips(self, chips):
        self.chips = list(chips)[-1:] if self.image_mode else list(chips)      # one reference: the newest
        self.suggest_edit()
        while child := self.chiprow.get_first_child():
            self.chiprow.remove(child)
        for chip in self.chips:
            box = Gtk.Box(spacing=2)
            box.add_css_class("chip")
            box.append(Gtk.Label(label=model.chip_text(chip), ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=32,
                                 tooltip_text="Sent as text with your words" if chip.get("inline") is not None else
                                 "The assistant reads it with the work tool" if chip.get("kind") == "document" else None))
            box.append(button("×", lambda chip=chip: self.unattach(chip), "flat", "Remove"))
            self.chiprow.append(box)
        self.chipbox.set_visible(bool(self.chips))
        self.controls()

    def paste_image(self, entry=None):
        """Handle image paste in the composer only. Leave ordinary text to GTK, including selection replacement."""
        clipboard = self.entry.get_clipboard()
        formats = clipboard.get_formats()
        types = [kind for kind in engine.IMAGES if formats.contain_mime_type(kind)]
        # A texture copied in this process can advertise just its concrete GType, without any MIME types.
        if not types and not (clipboard.is_local() and any(t.is_a(Gdk.Texture) for t in formats.get_gtypes())):
            if entry is None:
                self.say("Copy a PNG, JPEG, WebP or GIF image first.")
            return
        if entry is not None:
            entry.stop_emission_by_name("paste-clipboard")
        if self.pasting or self.closed or self.state == "paused":
            return
        imaging, convo = self.image_mode, self.convo
        cancel = self.pasting = Gio.Cancellable()
        timer = GLib.timeout_add_seconds(20, cancel.cancel)
        self.say("Pasting image…")
        self.controls()

        def done(result, error):
            if not cancel.is_cancelled():
                GLib.source_remove(timer)
            temporary = self.paste_path
            self.paste_path = self.pasting = None
            self.controls()
            self.attachment_ready(result, error, imaging, convo, temporary)

        def save(stream, kind):
            try:
                if imaging and kind not in model.REFERENCE_TYPES:
                    raise WiError("invalid_argument", model.GIF_REFERENCE)
                limit = model.REF_BYTES if imaging else self.backend.limit()
                target = self.paste_path = model.shot_file(self.backend.cache(), clipboard=kind)
                if self.closed:
                    target.unlink(missing_ok=True)
                    return
                with target.open("r+b") as out:
                    while chunk := stream.read_bytes(65536, cancel).get_data():
                        if out.tell() + len(chunk) > limit:
                            raise WiError("invalid_argument", f"The clipboard image is larger than {limit // 1024:,} KB.")
                        out.write(chunk)
                if reason := model.picture_refused(target):
                    raise WiError("invalid_argument", f"The clipboard image is {reason}.")
                checked = model.check_attachment(target, limit, reference=imaging)
                Gdk.Texture.new_from_filename(str(target))      # reject a truncated image before it reaches the chat
                return checked
            except ValueError as e:
                raise WiError("invalid_argument", str(e)) from None
            except (GLib.Error, OSError):
                raise WiError("failed", "Could not read the clipboard image.") from None
            finally:
                stream.close()

        def ready(clipboard, result):
            try:
                if types:
                    # Read original bytes with a limit before decoding. Re-encoding a JPEG as PNG can exceed the limit.
                    stream, kind = clipboard.read_finish(result)
                    self.work(lambda: save(stream, kind), done)
                else:
                    texture = clipboard.read_texture_finish(result)
                    self.work(lambda: save(Gio.MemoryInputStream.new_from_bytes(texture.save_to_png_bytes()), "image/png"), done)
            except GLib.Error:
                done(None, WiError("failed", "Could not read the clipboard image."))
        if types:
            clipboard.read_async(types, GLib.PRIORITY_DEFAULT, cancel, ready)
        else:
            clipboard.read_texture_async(cancel, ready)

    def attachment_ready(self, result, error, imaging, convo, temporary=None):
        """Apply a finished read to the draft. Other attachments may have finished while this one was being read."""
        if error:
            problem = error.message
        elif self.image_mode != imaging or (temporary and (self.state == "paused" or self.convo is not convo)):
            problem = "The chat or input mode changed. Attach the file again."
        elif not imaging and result["kind"] == "image" and sum(c.get("kind") != "document" for c in self.chips) >= engine.MAX_FILES:
            problem = f"At most {engine.MAX_FILES} pictures can be attached."
        else:
            if imaging:
                for old in self.chips:
                    if old.get("ours") and old["path"] != result["path"]:
                        Path(old["path"]).unlink(missing_ok=True)
            self.set_chips(self.chips + [{**result, "ours": bool(temporary)}])
            self.say()
            self.entry.grab_focus()
            return
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        self.say(problem)

    def attach_file(self, path, ours=False, then=None, *, as_reference=False, version=None):
        """Add a picture or a document as a chip, or say why not. The file is looked at off the main loop: a picture
        goes to the model as before; a document is named to it, or sent as text when it is small plain text (see
        model.check_document). In image mode only a picture is taken: the reference. `ours` marks a screenshot or
        clipboard image deleted once sent or removed. `then()` runs when the file was looked at, attached or not."""
        switch = as_reference and not self.image_mode
        imaging, convo = self.image_mode or as_reference, self.convo
        held = [] if imaging else list(self.chips)

        def done(result, error):
            if version is not None and (self.version != version or self.convo is not convo):
                return
            if switch and not error:
                if self.convo is not convo or self.state == "paused":
                    return self.say("The chat changed. Choose the reference again.")
                self.set_image_mode(True)
                if not self.image_mode:
                    return
            self.attachment_ready(result, error, imaging, convo, path if ours else None)
            if then:
                then()

        def check():
            try:
                return model.check_file(path, model.REF_BYTES if imaging else self.backend.limit(), held, self.backend.home(), self.backend.readable, images_only=imaging)
            except ValueError as e:
                raise WiError("invalid_argument", str(e)) from None
        self.work(check, done)

    def attach_files(self, paths):
        """Several files (a drop): one after the other, so each is checked against what is already attached."""
        if paths:
            self.attach_file(paths[0], then=lambda: self.attach_files(paths[1:]))

    def unattach(self, chip):
        if chip.get("ours"):
            Path(chip["path"]).unlink(missing_ok=True)
        self.set_chips([c for c in self.chips if c is not chip])

    def choose(self):
        """The file chooser. Its filters only help to find a file: what a file is, is told from its content."""
        images, both, every = Gtk.FileFilter(name="Pictures"), Gtk.FileFilter(name="Documents and pictures"), Gtk.FileFilter(name="All files")
        for kind in engine.IMAGES:
            if not self.image_mode or kind in model.REFERENCE_TYPES:
                images.add_mime_type(kind)
            both.add_mime_type(kind)
        both.add_mime_type("text/*")
        for suffix in DOCUMENTS:
            both.add_suffix(suffix)
        every.add_pattern("*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        for one in (images,) if self.image_mode else (both, images, every):
            filters.append(one)
        dialog = Gtk.FileDialog(title="Choose a reference picture" if self.image_mode else "Attach a picture or a document", filters=filters,
                                default_filter=images if self.image_mode else both, modal=True)

        def chosen(dialog, result):
            try:
                self.attach_file(dialog.open_finish(result).get_path())
            except GLib.Error:
                pass
        dialog.open(self.win, None, chosen)

    def screenshot(self):
        """Pick a region with slurp, then grim it into a private file. slurp's answer must be exactly a geometry; it
        is passed to grim as one argument. The window steps aside while the region is chosen."""
        self.win.set_visible(False)

        def job():
            time.sleep(0.3)
            try:
                picked = subprocess.run(["slurp"], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
                geometry = model.region(picked.stdout) if picked.returncode == 0 else None
                if not geometry:
                    raise WiError("cancelled", "No region was chosen.")
                target = model.shot_file(self.backend.cache())
                taken = subprocess.run(model.shot_argv(geometry, target), stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
                if taken.returncode != 0 or not target.stat().st_size:
                    target.unlink(missing_ok=True)
                    raise WiError("failed", "The screenshot could not be taken.")
                return str(target)
            except (OSError, subprocess.SubprocessError):
                raise WiError("unavailable", "A screenshot needs slurp and grim.") from None

        def done(path, error):
            self.win.present()
            if error:
                return self.say("" if error.code == "cancelled" else error.message)
            self.attach_file(path, ours=True)
        self.work(job, done)

    def set_voice(self, state):
        """The window's own recording only: one someone else started is never shown as the window's."""
        self.voice = state
        (self.mic.add_css_class if state == "listening" else self.mic.remove_css_class)("recording")
        self.mic.set_sensitive(state == "listening" or (state == "idle" and self.state != "paused"))
        self.mic.set_tooltip_text({"idle": "Speak (press again to stop) · Alt+S", "starting": "Starting…", "listening": "Listening. Press to stop.",
                                   "transcribing": "Transcribing…"}[state])
        self.orb.set_tone({"idle": "off", "transcribing": "transcribing"}.get(state, "starting"))    # "listening" once sound arrives
        if state != "listening":
            self.orb.set_level(0)
            self.meter.set_level(0)
        self.show_level()

    def show_level(self):
        """The orb in its place in a wide full-screen window, else the meter beside the mic while the window listens."""
        self.orb.set_visible(self.room)
        self.meter.set_active(self.voice == "listening" and not self.room)
        self.meter.set_visible(self.meter.active)

    def speak(self):
        """Press to record, press again for the words: they land in the entry to be read and sent, never sent from here.
        A recording someone else started (a push-to-talk key, `wi voice start`) is left to them: not listened to, not
        stopped, not cancelled, and its words go where it was started for."""
        def started(result, error):
            self.begun = None
            theirs = not ours(result)
            if take != self.take:                               # given up while it started (Escape): end it if it is ours,
                if not error and not theirs:                    # by its id, so a recording started since is left alone
                    self.work(lambda: self.backend.voice("cancel", result.get("id")))
                return
            self.own = None if error or theirs else result.get("id")
            self.set_voice("idle" if error or theirs else "listening")
            if error:
                self.orb.set_tone("error")
                GLib.timeout_add(1500, lambda: (self.voice == "idle" and self.orb.set_tone("off")) and False)
                return self.say(f"{error.message} {error.hint}".strip())
            if theirs:
                return self.say("A recording is already running; its words go where it was started.")
            self.say("Listening…")
            if not self.poll:
                self.poll = GLib.timeout_add(100, self.listen_poll)

        def heard(result, error):
            self.set_voice("idle")
            words = model.plain(result.get("text") or "").strip() if isinstance(result, dict) else model.plain(result).strip() if isinstance(result, str) else ""
            if error or not words:
                return self.say(error.message if error else (isinstance(result, dict) and result.get("note")) or "Heard nothing.")
            if isinstance(result, dict) and result.get("then") not in (None, "print"):      # a recording begun elsewhere, for elsewhere
                return self.say("Those words went where that recording was started for.")
            have = self.text()
            self.buffer.set_text((have.rstrip() + " " if have.strip() else "") + words)
            self.say()
            self.entry.grab_focus()
        def begin():
            reply["result"] = self.backend.voice("start")
            return reply["result"]
        if self.voice == "idle":
            take, reply = self.take + 1, {}
            self.take = take
            self.set_voice("starting")
            self.begun = (self.work(begin, started), reply)
        elif self.voice == "listening":
            self.set_voice("transcribing")
            self.say("Transcribing…")
            self.work(lambda: self.backend.voice("stop"), heard)

    def listen_poll(self):
        """Every 100 ms while the window's own recording listens, hidden or not (stop-on-pause still ends it): one
        reading of `wi voice status` at a time, off the main loop."""
        if self.voice != "listening" or self.closed:
            self.poll = 0
            return False
        if not self.polling:
            self.polling, take = True, self.take
            self.work(lambda: self.backend.voice("status"), lambda status, error: self.listened(take, status, error))
        return True

    def listened(self, take, status, error):
        """A reading: the level for the orb and the meter; quiet long enough stops as the mic does (the words land in
        the input, unsent); a recording that ended without the window says why. A reading that names another
        recording (an older wi.voice names none) means the window's own has ended."""
        self.polling = False
        if take != self.take or self.voice != "listening" or error or not isinstance(status, dict):
            return
        if status.get("state") in ("idle", "off"):              # the time limit, no microphone, the recorder failed, paused
            self.take += 1
            self.set_voice("idle")
            return self.say(str(status.get("note") or "") or "The recording stopped.")
        if status.get("id") and status["id"] != self.own:       # ended elsewhere, and someone else's runs now: never stop that
            self.take += 1
            self.set_voice("idle")
            return self.say("The recording stopped. Another one is running now.")
        level, quiet, pause = status.get("level"), status.get("quiet"), self.focus["stop_on_pause"]
        if status.get("state") == "listening":
            self.orb.set_tone("listening")
        if type(level) in (int, float):
            self.orb.set_level(level)
            self.meter.set_level(level)
        if pause > 0 and type(quiet) in (int, float) and quiet >= pause:
            self.speak()

    def cancel_voice(self):
        """Only the window's own recording is cancelled, by its id. A start still on its way is ended when its reply
        shows it is the window's (see speak): until then it may have joined someone else's, which is left alone."""
        listening, own = self.voice == "listening", self.own
        self.take += 1
        self.set_voice("idle")
        self.say("Recording cancelled.")
        if listening:
            self.work(lambda: self.backend.voice("cancel", own), lambda _, error: error and self.say(error.message))

    # -- the window itself

    def full(self):
        return self.win.is_fullscreen()

    def load_focus(self, present=False):
        """Focus mode and stop-on-pause, read at start and on each showing so a changed configuration applies when the
        window comes back. Focus mode shows the window full screen."""
        def done(found, error):
            if isinstance(found, dict):
                self.focus = {"focus": found.get("focus") is True, "stop_on_pause": float(found.get("stop_on_pause") or 0.0)}
            if present and self.focus["focus"] and not self.full():     # the first showing, before the settings were known
                self.win.fullscreen()
            self.refit()
        self.work(self.backend.focus_settings, done)

    def refit(self):
        """Full screen or not: focus mode folds the conversation list away while full screen (Ctrl+K and Ctrl+J still
        reach every conversation). The orb's place follows in position_pane. GTK 4 sets the "fullscreen" class itself;
        setting it here too keeps the edge light's rule (assistant.css) to what this window believes."""
        folded = self is not self.primary or not self.header.get_visible() or (self.focus["focus"] and self.full())
        self.sidebar.set_visible(not folded)
        if folded and self.search.get_text():                   # a query nobody can see would filter Ctrl+J and Ctrl+Tab
            self.search.set_text("")
            self.searched()
        (self.win.add_css_class if self.full() else self.win.remove_css_class)("fullscreen")
        self.frame.queue_allocate()

    def do(self, step, opts):
        """One step of a command line (see model.steps_for)."""
        if step in ("present", "raise"):
            if step == "raise":
                self.win.set_visible(False)
            self.win.present()
            if self.focus["focus"] and not self.full():
                self.win.fullscreen()
            self.load_focus(present=True)
            if self.agents.active:
                self.agents.central.terminal.focus()
                return
            self.entry.grab_focus()
            self.unseen.discard(self.current)                   # it is on screen again: seen, and its safe requests may run
            self.fill()
            self.consider()
        elif step == "hide":
            # A hidden window never keeps the mic open: the hotkey pressed again ends the window's own recording first,
            # its words landing in the input. With --listen that is all it does, so the key that started it ends it (a
            # press while it starts does nothing); a plain --toggle gives up a start on its way as Escape does.
            if opts.get("listen") and self.voice in ("starting", "listening"):
                return self.speak()
            if self.voice == "listening":
                self.speak()
            elif self.voice == "starting":
                self.cancel_voice()
            self.win.set_visible(False)
        elif step == "preload":                                 # --hidden, the first call only: nothing shown, focused or heard
            self.load_focus()
            if not self.client:
                self.connect(start=True)                        # the first press after login then finds the engine there
        elif step == "new":
            self.new()
        elif step == "image":                                   # after "new": the launcher's "image: …"
            self.prompt.reset()
            self.set_image_mode(True)
            self.buffer.set_text(opts["image"])
            if not self.image_mode or self.chips:
                return self.say("Review your attachments before generating.")
            if not self.settings_loaded:
                self.pending_image = (self.convo, self.text())
            else:
                self.send()
        elif step == "select":
            self.open(opts["session"])
        elif step == "listen":                                  # after present or raise: what the mic does, unless it listens
            self.agents.leave()
            if self.voice == "idle":
                self.speak()
        elif step == "snapshot":
            GLib.timeout_add(700, lambda: self.snapshot(opts["snapshot"]) and False)
        elif step == "quit":
            self.shutdown()

    def snapshot(self, path):
        """A picture of this window alone, drawn by GTK from its own widgets: the screen is never read. A window that
        was never drawn (not shown, or parked where the compositor sends it no frames) is laid out here first, and its
        content drawn on the window's colour."""
        try:
            width, height = self.win.get_width() or 1080, self.win.get_height() or 740
            snap = Gtk.Snapshot()
            Gtk.WidgetPaintable.new(self.win).snapshot(snap, width, height)
            node = snap.to_node()
            if node is None:
                root, snap, back = self.win.get_child(), Gtk.Snapshot(), Gdk.RGBA()
                root.measure(Gtk.Orientation.HORIZONTAL, -1)
                root.measure(Gtk.Orientation.VERTICAL, width)
                root.allocate(width, height, -1, None)
                back.parse(theme.COLORS["base00"])
                snap.append_color(back, Graphene.Rect().init(0, 0, width, height))
                self.win.snapshot_child(root, snap)
                node = snap.to_node()
            self.win.get_renderer().render_texture(node, None).save_to_png(path)
            return True
        except (GLib.Error, AttributeError, TypeError) as error:
            if self.debug:
                print(f"wi-assistant: no picture of the window: {type(error).__name__}: {error}", file=sys.stderr)
            return False

    def shutdown(self, *, quitting=False):
        """Closing quits: the engine keeps the conversations, and nothing of the window stays behind."""
        if self.closed or (self.privacy_dialog and self.privacy_dialog.deleting):
            return
        if self is self.primary:
            for child in list(self.popouts):
                child.shutdown(quitting=True)
        elif not quitting and (self.jobs or self.replying):
            # Preserve temporary attachments and the completion callback while
            # a background image or upload finishes. Reopening cancels retirement.
            self.win.set_visible(False)
            if not self.retiring:
                self.retiring = True
                GLib.timeout_add(250, self.finish_close)
            return
        if self is not self.primary and not quitting and self.current and self.settings_loaded:
            self.image_choices[self.current] = self.image_snapshot()
        self.closed = True
        self.agents.close_all()
        self.prompt.reset()
        self.watch_library(())
        if self.library_timeout:
            GLib.source_remove(self.library_timeout)
        if self.pasting:
            self.pasting.cancel()
        if self.paste_path:
            self.paste_path.unlink(missing_ok=True)
        self.tmux_links.clear()
        self.web_links.clear()
        if self is self.primary:
            self.settings_writer.shutdown(wait=False)
        if self.begun:                                          # a start on its way: wait for it, past the window, and end it if ours
            thread, reply = self.begun
            Thread(target=lambda: (thread.join(10), ours(reply.get("result")) and self.backend.voice("cancel", reply["result"].get("id")))).start()
        elif self.voice == "listening":
            Thread(target=lambda: self.backend.voice("cancel", self.own)).start()
        in_flight = [path for job in self.jobs for path in job["temporary"]]
        for path in [c["path"] for c in self.chips if c.get("ours")] + self.shots + in_flight:
            Path(path).unlink(missing_ok=True)
        if self is not self.primary:
            self.popouts.remove(self)
            self.win.destroy()
            if not quitting:
                self.primary.refresh()
            return
        if self.client:
            self.client.close()
        self.app.quit()

    def finish_close(self):
        if self.closed or not self.retiring:
            return False
        if self.jobs or self.replying:
            return True
        self.shutdown()
        return False
