"""Desktop Ask panel: one text field, the answer below. Presentation only, see wi/ask.py."""
import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path
from threading import Thread

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from panel import ask_text, pictures
from panel.review import STYLE, button, column, label
from wi import ask, config, image

EXTRA = """
.brief .answer { font-size: 18px; font-weight: bold; }
.brief .warn { color: @wi_base0A; font-size: 13px; font-weight: bold; }
.brief .mono { background: shade(@wi_base00, 0.85); padding: 10px; border-radius: 8px; }
.brief .steps { font-size: 12px; color: @wi_base04; }
.brief button.paused { opacity: 0.5; }
"""


def png(path, w=256, h=256):
    rows = b"".join(b"\0" + bytes(v for x in range(w) for v in (x * 255 // w, y * 255 // h, 160)) for y in range(h))
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class FakeImage:
    """WI_ASK_FAKE_IMAGE=1: the wi.image interface without a backend, for trying the panel."""

    @staticmethod
    def generate(prompt, preset="fast", size="square", seed=None, env=None, progress=None):
        import random
        import time
        progress and progress("Pretending to paint…")
        time.sleep(1)
        path = Path(tempfile.mkdtemp()) / "fake.png"
        png(path)
        w, h = image.SIZES[size]
        return {"path": str(path), "prompt": prompt, "preset": preset, "size": size, "width": w, "height": h,
                "seed": seed or random.randrange(10**6), "seconds": 1.0}


class FakeAgent:
    """WI_ASK_FAKE_AGENT=1: the wi.agent interface without a model, for trying the panel."""

    @staticmethod
    def available(env=None):
        return {"state": "ready", "detail": ""}

    @staticmethod
    def run(question, env=None, cwd=None, progress=None, delay=0.4):
        import time
        steps = [{"kind": "command", "text": t, "status": s} for t, s in
                 (("df -h --output=source,used,avail", "completed"), ("du -sh /var/lib/*", "error"),
                  ("rm -rf /tmp/cache", "denied"))]
        for step in steps:
            time.sleep(delay)
            progress and progress(step)
        answer = "The root filesystem is the fullest. This is a fake answer, <b>not markup</b>."
        progress and progress({"kind": "text", "text": answer})
        return {"answer": answer, "steps": steps, "seconds": 1.2, "session": None, "model": "fake:9b"}


def agent_module():
    if os.environ.get("WI_ASK_FAKE_AGENT"):
        return FakeAgent
    from wi import agent
    return agent


def mono(text):
    w = label(text, "mono")
    w.set_wrap(False)
    w.set_max_width_chars(-1)
    scroll = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
    scroll.set_child(w)
    return scroll


def choices(options, current, on_change):
    """Linked toggle buttons, one active. Returns (box, {key: button})."""
    box, buttons, first = Gtk.Box(), {}, None
    box.add_css_class("linked")
    for key in options:
        b = Gtk.ToggleButton(label=ask_text.option_label(key), group=first)
        first = first or b
        b.set_active(key == current)
        b.connect("toggled", lambda w, k=key: w.get_active() and on_change(k))
        buttons[key] = b
        box.append(b)
    return box, buttons


class Panel:
    def __init__(self, app, env=os.environ):
        self.latest, self.busy, self.mode, self.w, self.status, self.copied = ask_text.Latest(), False, "ask", {}, None, ""
        self.report, self.last_run, self.last_image, self.question, self.agent_run = "", None, None, "", None
        self.env = env
        self.images = FakeImage if env.get("WI_ASK_FAKE_IMAGE") else image
        self.size = "square"
        self.win = Gtk.ApplicationWindow(application=app, title="Ask", default_width=720, default_height=560)
        self.image_clipboard = pictures.ImageClipboard(self.win)
        self.win.add_css_class("brief")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        css.load_from_string(STYLE + EXTRA)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        root = column(14)
        for side in ("top", "bottom", "start", "end"):
            getattr(root, "set_margin_" + side)(20)
        self.win.set_child(root)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.win.add_controller(keys)
        self.entry = Gtk.Entry(placeholder_text=self.PLACEHOLDER["ask"])
        self.entry.connect("activate", lambda _: self.busy or self.submit(self.entry.get_text()))
        root.append(self.entry)
        bar = Gtk.Box(spacing=12)
        self.modes = {}
        switch = Gtk.Box()
        switch.add_css_class("linked")
        for name in ("ask", "image", "agent"):
            b = Gtk.ToggleButton(label=name.title(), group=self.modes.get("ask"))
            b.set_active(name == "ask")
            b.connect("toggled", lambda w, n=name: w.get_active() and self.set_mode(n))
            self.modes[name] = b
            switch.append(b)
        bar.append(switch)
        self.subdue()
        root.append(bar)
        self.options = Gtk.Box(spacing=12, visible=False)
        cfg = config.load(env)
        self.presets = image.presets(cfg)
        self.preset_labels = {key: image.preset_label(cfg, key) for key in self.presets}
        self.picker = Gtk.DropDown.new_from_strings(list(self.preset_labels.values()) or ["No image presets"])
        self.picker.set_tooltip_text("Image model")
        self.picker.set_hexpand(True)
        self.picker.set_sensitive(bool(self.presets))
        if self.presets:
            self.picker.set_selected(self.presets.index(image.default_preset(self.presets)))
        self.options.append(self.picker)
        box, self.size_buttons = choices(image.SIZES, self.size, lambda k: setattr(self, "size", k))
        self.options.append(box)
        root.append(self.options)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.content = column(12)
        self.scroll.set_child(self.content)
        root.append(self.scroll)
        self.entry.grab_focus()

    PLACEHOLDER = {"ask": "Ask about this computer…", "image": "Describe an image…",
                   "agent": "Ask something that needs looking around…"}

    def paused(self):
        return config.paused(config.load(self.env))

    def subdue(self):
        """Image and Agent need the models: dim their buttons while the desktop toggle is off. Returns the state."""
        paused = self.paused()
        for name in ("image", "agent"):
            (self.modes[name].add_css_class if paused else self.modes[name].remove_css_class)("paused")
        return paused

    def set_mode(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        self.modes[mode].set_active(True)
        self.entry.set_placeholder_text(self.PLACEHOLDER[mode])
        self.options.set_visible(mode == "image")
        self.subdue()
        self.latest.next()
        self.busy = False
        self.clear()

    def key(self, _, key, _code, state):
        if key == Gdk.KEY_Escape:
            self.win.close()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK:
            if key in (Gdk.KEY_l, Gdk.KEY_L):
                self.refocus()
                return True
            if key in (Gdk.KEY_1, Gdk.KEY_2, Gdk.KEY_3):
                self.set_mode({Gdk.KEY_1: "ask", Gdk.KEY_2: "image", Gdk.KEY_3: "agent"}[key])
                return True
        return False

    def refocus(self):
        self.entry.grab_focus()
        self.entry.select_region(0, -1)

    def clear(self):
        self.status = None
        self.w = {}
        while child := self.content.get_first_child():
            self.content.remove(child)

    def top(self, widget):
        """Put widget above the content, replacing the previous notice, so an old image stays until a new one is ready."""
        if self.status:
            self.content.remove(self.status)
        self.status = widget
        self.content.prepend(widget)

    def copy(self, text):
        self.copied = f"text {len(text)} chars"
        self.win.get_clipboard().set(text)

    def submit(self, text):
        mode, text = ask_text.parse_mode(text, self.mode)
        self.set_mode(mode)
        if self.entry.get_text() != text:
            self.entry.set_text(text)
        if mode != "ask" and self.subdue():
            self.latest.next()
            self.busy = False
            self.clear()
            return self.render_message(ask.message("Intelligence is paused", "Turn it back on to use this."))
        if mode == "image":
            return self.generate(text)
        if mode == "agent":
            return self.agent(text)
        self.question = text
        n = self.latest.next()
        self.busy = True
        self.clear()
        self.content.append(label("Thinking…", "subtle"))

        def work():
            try:
                shown = ask.answer(text)
            except Exception:
                shown = ask.message("Something went wrong", "The question could not be answered.")
            GLib.idle_add(self.show, n, shown)

        Thread(target=work, daemon=True).start()

    def show(self, n, shown):
        if not self.latest.current(n):
            return False
        self.busy = False
        self.clear()
        self.report = f"{shown['kind']}: " + (shown.get("command") or shown.get("heading") or shown.get("title", ""))[:100]
        getattr(self, "render_" + shown["kind"], self.render_message)(shown)
        if shown["kind"] in ("message", "draft") and self.mode == "ask" and self.question and self.agent_ready():
            self.w["ask-agent"] = button("Ask the agent", lambda: self.escalate(self.question))
            self.content.append(self.w["ask-agent"])
        self.refocus()
        return False

    def agent_ready(self):
        try:
            return agent_module().available()["state"] == "ready"
        except Exception:
            return False

    def escalate(self, question):
        self.set_mode("agent")
        self.entry.set_text(question)
        self.submit(question)

    def agent(self, question):
        if not question:
            self.clear()
            return self.render_message(ask.message("Ask something that needs looking around", "For example: which process is listening on port 22"))
        try:
            module = agent_module()
            ready = module.available()
        except Exception:
            module, ready = None, {"state": "missing", "detail": "The agent is not installed."}
        n = self.latest.next()
        self.clear()
        if ready["state"] != "ready":
            return self.render_message(ask.message("The agent is not available", ready.get("detail", ""), "error"))
        self.busy, events = True, []
        spin = Gtk.Box(spacing=8)
        spin.append(Gtk.Spinner(spinning=True))
        spin.append(label("Looking around…", "subtle"))
        self.content.append(spin)
        view = self.steps_view("")
        self.content.append(view)
        steps = view.get_child().get_child()

        def update(event):
            if self.latest.current(n) and event.get("kind") == "command":
                events.append(event)
                steps.set_text(ask_text.steps_text(events))
                GLib.idle_add(lambda: view.get_vadjustment().set_value(view.get_vadjustment().get_upper()))
            return False

        def work():
            try:
                r = module.run(question, progress=lambda e: GLib.idle_add(update, e))
                done = dict(r, kind="agent", title=r["answer"])
            except Exception as error:
                done = ask.message(getattr(error, "message", "") or "The agent could not answer",
                                   getattr(error, "hint", "") or "", "error")
            GLib.idle_add(self.show, n, done)

        Thread(target=work, daemon=True).start()

    def steps_view(self, text):
        view = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                  max_content_height=180)
        view.set_child(label(text, "steps"))
        return view

    def render_agent(self, r):
        self.agent_run = r
        self.content.append(label(r["answer"], "answer"))
        self.content.append(label(ask_text.agent_meta(r), "meta"))
        text = ask_text.steps_text(r["steps"])
        view = self.steps_view(text)
        view.set_visible(False)
        self.w["steps-view"] = view
        row = Gtk.Box(spacing=8)

        def toggle():
            view.set_visible(not view.get_visible())
            self.w["show-steps"].set_label("Hide steps" if view.get_visible() else "Show steps")

        if text:
            self.w["show-steps"] = button("Show steps", toggle)
            row.append(self.w["show-steps"])
        self.w["copy-answer"] = button("Copy answer", lambda: self.copy(r["answer"]))
        row.append(self.w["copy-answer"])
        if text:
            self.w["copy-steps"] = button("Copy steps", lambda: self.copy(text))
            row.append(self.w["copy-steps"])
        self.content.append(row)
        self.content.append(view)

    def render_message(self, m):
        self.report = "message: " + m.get("title", "")
        self.content.append(label(m.get("title", ""), "answer"))
        if m.get("detail"):
            self.content.append(label(m["detail"], "subtle"))

    def render_result(self, r):
        if r["summary"]:
            self.content.append(label(r["summary"], "answer"))
        self.content.append(label(r["heading"], "meta"))
        if r["body"]:
            self.content.append(mono(r["body"]))
        for warning in r["warnings"]:
            self.content.append(label(warning, "subtle"))
        row = Gtk.Box(spacing=8)
        self.w["copy"] = button("Copy", lambda: self.copy(ask_text.plain_copy_text(r)))
        row.append(self.w["copy"])
        self.content.append(row)
        if r["commands"]:
            shown = mono(ask_text.commands_text(r))
            shown.set_visible(False)
            self.w["show-command"] = button("Show command", lambda: shown.set_visible(not shown.get_visible()))
            self.w["command-view"] = shown
            row.append(self.w["show-command"])
            self.content.append(shown)

    def render_draft(self, d):
        self.content.append(label("Suggested command", "answer"))
        self.content.append(label(d["effect_label"], "meta" if d["effect"] == "read" else "warn"))
        self.content.append(label(d["explanation"]))
        command = Gtk.Entry(text=d["command"])
        command.add_css_class("command")
        self.content.append(command)
        for warning in d["warnings"]:
            self.content.append(label(warning, "subtle"))
        out = column(6)
        row = Gtk.Box(spacing=8)
        run = self.w["run"] = button(ask_text.run_label(d["effect"]), lambda: self.run(command.get_text(), out, run))
        if ask_text.is_primary(d["effect"]):
            run.add_css_class("primary")
        command.connect("activate", lambda _: run.emit("clicked"))
        row.append(run)
        self.w["copy"] = button("Copy", lambda: self.copy(command.get_text()))
        row.append(self.w["copy"])
        self.content.append(row)
        self.content.append(out)

    def run(self, text, out, run):
        n = self.latest.next()
        self.busy = True
        run.set_sensitive(False)
        while child := out.get_first_child():
            out.remove(child)
        out.append(label("Running…", "subtle"))

        def work():
            try:
                status, output = ask.run_reviewed(text)
            except Exception:
                status, output = 1, "Could not run the command."
            GLib.idle_add(done, status, output)

        def done(status, output):
            if not self.latest.current(n):
                return False
            self.busy, self.last_run = False, (status, output)
            run.set_sensitive(True)
            while child := out.get_first_child():
                out.remove(child)
            if status:
                out.append(label(f"Exit status {status}", "warn"))
            if output:
                out.append(mono(output))
            return False

        Thread(target=work, daemon=True).start()

    def generate(self, prompt, seed=None):
        if not prompt:
            self.clear()
            return self.render_message(ask.message("Describe an image", "For example: a lighthouse at dusk, oil painting"))
        if not self.presets:
            self.clear()
            return self.render_message(ask.message("No image preset is configured", "Set image_runner_presets in the wi config."))
        n, preset, size = self.latest.next(), self.presets[self.picker.get_selected()], self.size
        self.busy = True
        spin = Gtk.Box(spacing=8)
        spin.append(Gtk.Spinner(spinning=True))
        said = label("Starting…", "subtle")
        spin.append(said)
        self.top(spin)

        def work():
            try:
                done = self.images.generate(prompt, preset, size, seed, env=self.env,
                                            progress=lambda t: GLib.idle_add(update, t))
            except Exception as error:
                done = ask.message(getattr(error, "message", "") or "The image could not be made",
                                   getattr(error, "hint", "") or "", "error")
            GLib.idle_add(self.shown_image, n, done)

        def update(text):
            if self.latest.current(n):
                said.set_text(text)
            return False

        Thread(target=work, daemon=True).start()

    def shown_image(self, n, r):
        if not self.latest.current(n):
            return False
        self.busy = False
        if r.get("kind") == "message":
            box = column(6)
            box.append(label(r["title"], "answer"))
            if r["detail"]:
                box.append(label(r["detail"], "subtle"))
            self.top(box)
            self.report = "message: " + r["title"]
        else:
            self.clear()
            self.render_image(r)
            self.report = f"image: {r['path']}"
        self.refocus()
        return False

    def render_image(self, r):
        self.last_image = r
        pic = Gtk.Picture.new_for_filename(r["path"])
        pic.set_content_fit(Gtk.ContentFit.CONTAIN)
        pic.set_can_shrink(True)
        pic.set_size_request(-1, 340)
        self.content.append(pic)
        self.content.append(label(ask_text.meta_line(r, self.preset_labels.get(r["preset"])), "meta"))
        self.content.append(label(r["path"], "subtle"))
        row = Gtk.Box(spacing=8)
        for name, title, fn in (("copy-image", "Copy image", self.copy_image),
                                ("again", "Again", lambda: self.generate(r["prompt"], None)),
                                ("open-folder", "Open folder", lambda: self.open_folder(r["path"])),
                                ("copy", "Copy prompt", lambda: self.copy(r["prompt"]))):
            self.w[name] = button(title, fn)
            row.append(self.w[name])
        self.content.append(row)

    def copy_image(self):
        item = self.last_image

        def done(error):
            if not error:
                self.copied = "image " + item["path"]
            if not self.busy and self.last_image is item and "copy-image" in self.w:
                self.top(label(error or "Image copied", "subtle"))

        self.image_clipboard.copy(item, done)

    def open_folder(self, path):
        try:
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_parent().get_uri(), None)
        except GLib.Error:
            self.top(label("Could not open the folder", "subtle"))


def selftest(app, panel, steps):
    """WI_ASK_SELFTEST: perform each step on the real widgets once the last one settles, print what is visible."""
    left, state = list(steps), {"ticks": 0}

    def fail(message):
        print("FAIL " + message, file=sys.stderr)
        app.code = 1
        panel.win.close()
        return False

    def widget(name):
        if name not in panel.w:
            raise LookupError(f"no {name} widget ({panel.report or 'nothing shown'})")
        return panel.w[name]

    def step(name, arg):
        if name == "mode":
            panel.set_mode(arg)
            return f"mode {panel.mode}, placeholder {panel.entry.get_placeholder_text()!r}"
        if name == "ask":
            panel.entry.set_text(arg)
            panel.entry.emit("activate")
            return f"entered {arg!r} (mode {panel.mode})"
        if name == "wait":
            return panel.report
        if name == "sleep":
            panel.busy = True
            GLib.timeout_add(int(float(arg) * 1000), lambda: setattr(panel, "busy", False))
            return f"sleeping {arg} s"
        if name == "run":
            widget("run").emit("clicked")
            return None
        if name == "show-command":
            widget("show-command").emit("clicked")
            return f"command view visible {widget('command-view').get_visible()}"
        if name == "show-steps":
            widget("show-steps").emit("clicked")
            return f"steps visible {widget('steps-view').get_visible()}:\n{ask_text.steps_text(panel.agent_run['steps'])}"
        if name == "ask-agent":
            if "ask-agent" not in panel.w:
                return "no Ask the agent button (expected for a successful answer)"
            panel.w["ask-agent"].emit("clicked")
            return None
        if name in ("copy", "copy-image", "copy-answer", "copy-steps"):
            widget(name).emit("clicked")
            return None if name == "copy-image" else clipboard_report()
        if name == "again":
            widget("again").emit("clicked")
            return None
        if name == "ctrl-l":
            panel.entry.set_text(panel.entry.get_text() or "x")
            panel.win.set_focus(None)
            panel.key(None, Gdk.KEY_l, 0, Gdk.ModifierType.CONTROL_MASK)
            return f"entry focused {panel.entry.get_focus_child() is not None or panel.entry.has_focus()}"
        if name == "escape":
            print("escape -> window closed")
            panel.key(None, Gdk.KEY_Escape, 0, 0)
            return ""
        raise LookupError("unknown step " + name)

    def tick():
        state["ticks"] += 1
        if state["ticks"] > 2400:
            return fail("timed out")
        if panel.busy or panel.image_clipboard.pending:
            return True
        if state.get("after"):
            print(f"{state['after']} -> {settled(state.pop('after'))}", flush=True)
            return True
        if not left:
            return False
        name, arg = left.pop(0)
        try:
            line = step(name, arg)
        except LookupError as error:
            return fail(f"{name} -> {error}")
        if line is None:
            state["after"] = name
            line = "started"
        if line:
            print(f"{name} -> {line}", flush=True)
        return True

    def clipboard_report():
        return f"clipboard {panel.copied}, formats {panel.win.get_clipboard().get_formats().to_string()}"

    def settled(name):
        if name == "copy-image":
            return clipboard_report()
        if name == "run":
            status, output = panel.last_run
            return f"exit {status}, {len(output.splitlines())} lines of output, first {output.splitlines()[:1]}"
        return panel.report

    GLib.timeout_add(150, tick)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.workstation.Intelligence.Ask",
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.panel, self.code = None, 0

    def do_command_line(self, cmd):
        first = self.panel is None
        if first:
            self.panel = Panel(self)
        self.panel.win.present()
        args = cmd.get_arguments()[1:]
        for flag in ("image", "agent"):
            if "--" + flag in args:
                args.remove("--" + flag)
                self.panel.set_mode(flag)
        question = " ".join(args).strip()
        if question:
            self.panel.submit(question)
        if first and os.environ.get("WI_ASK_SELFTEST"):
            selftest(self, self.panel, ask_text.parse_steps(os.environ["WI_ASK_SELFTEST"]))
        return 0


def main(argv=None):
    app = App()
    return app.run(sys.argv if argv is None else ["wi-ask", *argv]) or app.code


if __name__ == "__main__":
    sys.exit(main())
