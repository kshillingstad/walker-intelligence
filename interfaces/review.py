"""Optional GTK4 result window for the Walker Understand workflow."""
import subprocess
from threading import Thread

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from core.understand import summarize
from providers import ollama

STYLE = """
window.brief { background: #242b36; color: #eceff4; }
.brief .meta { color: #92c8da; font-size: 13px; font-weight: bold; }
.brief .title { font-size: 24px; font-weight: bold; }
.brief .copy { font-size: 16px; }
.brief .subtle { font-size: 13px; color: #c0cada; }
.brief .action { background: #30424c; padding: 16px; border-radius: 12px; }
.brief .excerpt { background: #1e2530; padding: 12px; border-radius: 8px; font-family: monospace; }
.brief button { padding: 7px 12px; border-radius: 8px; }
.brief button.primary { background: #8fcbda; color: #1b2631; font-weight: bold; }
"""


def label(text, style="copy"):
    w = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0,
                  selectable=True, max_width_chars=1, hexpand=True)
    w.add_css_class(style)
    return w


def button(title, fn):
    w = Gtk.Button(label=title)
    w.connect("clicked", lambda _: fn())
    return w


def column(spacing=10):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)


class Review:
    def __init__(self, app, text, source, save, search, ready, port):
        self.text, self.search, self.ready, self.port = text, search, ready, port
        self.local = summarize(text, source)
        self.win = Gtk.ApplicationWindow(application=app, title="Understand", default_width=670,
                                         default_height=560)
        self.win.add_css_class("brief")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        css.load_from_string(STYLE)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        root = column(14)
        for margin in ("top", "bottom", "start", "end"):
            getattr(root, "set_margin_" + margin)(20)
        self.win.set_child(root)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
        self.win.add_controller(keys)
        self.origin = label("Understand   /   " + (source or "Window") + "   ·   Local text analysis", "meta")
        root.append(self.origin)
        scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        body = column(14)
        scroll.set_child(body)
        root.append(scroll)
        self.title = label(self.local["title"], "title")
        self.summary = label(self.local["summary"])
        body.append(self.title)
        body.append(self.summary)
        panel = column(6)
        panel.add_css_class("action")
        panel.append(label("Suggested next step", "meta"))
        self.step = label(self.local["next_step"])
        panel.append(self.step)
        body.append(panel)
        if self.local["evidence"]:
            body.append(label("Evidence", "meta"))
            body.append(label(self.local["evidence"], "excerpt"))
        expanded = Gtk.Expander(label="Read captured text")
        expanded.set_child(label(text, "excerpt"))
        body.append(expanded)
        self.results = column()
        self.related = Gtk.Expander(label="Find related memory")
        self.related.set_child(self.results)
        self.related.connect("notify::expanded", self.find)
        if self.local["query"]:
            body.append(self.related)
        self.status = label("Nothing is saved automatically from this review.", "subtle")
        root.append(self.status)
        self.options = Gtk.Box(spacing=8)
        root.append(self.options)
        actions = Gtk.Box(spacing=8)
        root.append(actions)
        self.deeper = button("Think deeper", self.select_model)
        self.deeper.add_css_class("primary")
        self.origin.set_selectable(False)
        if port:
            actions.append(self.deeper)
        actions.append(button("Copy summary", lambda: self.copy(self.summary.get_text() +
                              "\n\nNext step\n" + self.step.get_text())))
        actions.append(button("Copy text", lambda: self.copy(text)))
        if save:
            self.store = button("Save text", lambda: self.async_call(lambda: save(text), self.saved,
                                                                      "Saving text…"))
            actions.append(self.store)
        actions.append(Gtk.Box(hexpand=True))
        close = button("Close", self.win.close)
        actions.append(close)
        self.win.set_focus(close)

    def key(self, _, key, *args):
        if key == Gdk.KEY_Escape:
            self.win.close()
            return True
        return False

    def copy(self, text):
        # wl-copy owns the selection even when this short-lived window closes.
        try:
            subprocess.run(["wl-copy"], input=text.encode(), check=True, timeout=5)
            self.status.set_text("Copied to clipboard")
        except (OSError, subprocess.SubprocessError):
            self.status.set_text("Clipboard unavailable")

    def saved(self, ok):
        self.store.set_sensitive(not ok)
        self.status.set_text("Saved to Window captures" if ok else "Could not save this text")

    def async_call(self, work, done, message):
        if not self.ready():
            self.deeper.set_sensitive(True)
            self.status.set_text("Intelligence is paused")
            return
        self.status.set_text(message)

        def finish(result, error):
            if self.win.get_visible():
                if not self.ready():
                    self.status.set_text("Intelligence is paused")
                elif error:
                    self.status.set_text(error)
                else:
                    self.status.set_text("")
                    done(result)
                self.deeper.set_sensitive(True)
            return False

        def run():
            try:
                result = work()
            except ValueError as err:
                GLib.idle_add(finish, None, str(err)[:200])
            except Exception:
                GLib.idle_add(finish, None, "Could not complete this action. The local summary is still available.")
            else:
                GLib.idle_add(finish, result, None)

        Thread(target=run, daemon=True).start()

    def find(self, expander, *_):
        if not expander.get_expanded() or self.results.get_first_child():
            return

        def display(rows):
            for _, kind, key, text, _ in [r for r in rows if r[3] != self.text][:4]:
                self.results.append(label(key if kind == "file" else kind, "meta"))
                self.results.append(label(text[:280], "subtle"))
                btn = button("Copy match", lambda body=text: self.copy(body))
                btn.set_halign(Gtk.Align.START)
                self.results.append(btn)
            if not self.results.get_first_child():
                self.results.append(label("No other memories found", "subtle"))

        self.async_call(lambda: self.search(self.local["query"]), display, "Searching local memory…")

    def select_model(self):
        if self.options.get_first_child():
            self.clear_options()
            self.status.set_text("Local analysis retained")
            return
        self.deeper.set_sensitive(False)
        self.async_call(lambda: ollama.models(self.port), self.offer, "Checking local Ollama models…")

    def clear_options(self):
        while child := self.options.get_first_child():
            self.options.remove(child)

    def offer(self, names):
        if not names:
            self.status.set_text("No local chat model installed. Use ollama pull with a model tag, then try again.")
            return
        self.status.set_text("Run sends only the captured text to the selected local model. It may use GPU memory.")
        chooser = Gtk.DropDown.new_from_strings(names)
        chooser.set_hexpand(True)
        self.options.append(chooser)

        def submit():
            model = names[chooser.get_selected()]
            self.clear_options()
            self.deeper.set_sensitive(False)

            def apply(result):
                self.origin.set_text("Understand   /   Ollama   ·   " + model)
                self.title.set_text(result["title"])
                self.summary.set_text(result["summary"])
                self.step.set_text(result["next_step"])
                self.status.set_text("Check the model’s interpretation against the captured text.")

            self.async_call(lambda: ollama.refine(self.port, model, self.text), apply, "Reading with " + model + "…")

        self.options.append(button("Run locally", submit))


def show(text, source, save, search, ready, port=None):
    app = Gtk.Application(application_id="org.walker.Intelligence.Review",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(app):
        app.review = Review(app, text, source, save, search, ready, port)
        app.review.win.present()

    app.connect("activate", activate)
    app.run([])
