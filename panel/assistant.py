"""wi-assistant: the assistant window. One instance: a second call is handed to the window that is already open.

Closing the window (or --quit) quits; the engine keeps every conversation. Escape and --toggle only hide the window
(--toggle when it is the focused one), so one hotkey brings it back at once. --hidden builds the window without showing
it (a login preload), so even the first press after login finds it ready. See docs/ASSISTANT.md.

WI_ASSISTANT_SELFTEST=1 builds the window over a fake engine, drives it and exits 0 or 1 (WI_ASSISTANT_SHOT=PATH also
saves a picture of the window); WI_ASSISTANT_SELFTEST=hidden does the same without ever showing the window (it is
laid out by hand where a check needs that), leaving out only the saved picture. WI_ASSISTANT_FAKE=1 just shows the
window over the fake engine.
"""
import os
import signal
import sys
import tempfile

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from panel import assistant_model as model
from panel.assistant_view import Window


class App(Gtk.Application):
    def __init__(self, env=os.environ):
        self.testing, self.fake = bool(env.get("WI_ASSISTANT_SELFTEST")), bool(env.get("WI_ASSISTANT_FAKE"))
        self.hidden = env.get("WI_ASSISTANT_SELFTEST") == "hidden"       # driven without ever being shown
        alone = Gio.ApplicationFlags.NON_UNIQUE if self.testing or self.fake else Gio.ApplicationFlags.DEFAULT_FLAGS
        super().__init__(application_id=model.APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | alone)
        self.env, self.window, self.code, self.scratch = env, None, 0, None
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.terminate)

    def terminate(self):
        """A systemd stop or logout (the login preload's service) ends the window as closing it does: its own
        recording is cancelled and its temporary files go with it. Python's default would just exit."""
        if self.window:
            self.window.shutdown()
        else:
            self.quit()
        return GLib.SOURCE_CONTINUE

    def backend(self):
        if not (self.testing or self.fake):
            return model.Engine(self.env)
        from panel.assistant_demo import FakeEngine
        self.scratch = tempfile.TemporaryDirectory(prefix="wi-assistant-")
        return FakeEngine(self.scratch.name, up=not self.testing)

    def do_command_line(self, cmd):
        """Every call lands here, the first and the ones handed over by later processes."""
        try:
            opts = model.parse_args(cmd.get_arguments()[1:])
        except ValueError as error:
            cmd.printerr_literal(f"wi-assistant: {error}\n")
            return 2
        first = self.window is None
        if opts["action"] == "quit":
            if not first:
                self.window.shutdown()
            return 0
        if opts["action"] == "hidden" and not first:            # a login preload that finds the window already there
            return 0
        if first:
            backend = self.backend()
            self.window = Window(self, backend, debug=bool(self.env.get("WI_ASSISTANT_DEBUG")))
        if self.window.privacy_dialog:
            self.window.privacy_dialog.present()
            cmd.printerr_literal("Finish reviewing Privacy and data in the assistant first.\n")
            return 1
        win = self.window.win
        for step in model.steps_for(opts, not first and win.get_visible(), not first and win.is_active()):
            if not (self.hidden and step in ("present", "raise")):
                self.window.do(step, opts)
        if first and self.testing:
            from panel.assistant_selftest import selftest
            selftest(self, self.window, backend, self.env.get("WI_ASSISTANT_SHOT"))
        return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        opts = model.parse_args(argv)
    except ValueError as error:
        print(f"wi-assistant: {error}\n{model.USAGE_TEXT}", file=sys.stderr)
        return 2
    if opts["action"] in ("help", "version"):
        print(model.USAGE_TEXT if opts["action"] == "help" else f"wi-assistant {model.VERSION}")
        return 0
    GLib.set_prgname(model.CLASS)                       # the Wayland app_id, for compositor rules
    app = App()
    return app.run([model.CLASS, *argv]) or app.code


if __name__ == "__main__":
    sys.exit(main())
