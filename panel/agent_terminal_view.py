"""Display an existing tmux pane without copying its contents into a WI chat."""
import os
import signal

import gi
from gi.repository import Gdk, GLib, Gtk, Pango

from panel import theme


def _color(key):
    color = Gdk.RGBA()
    color.parse(theme.COLORS[key])
    return color


def _terminal():
    # Only opening an agent loads VTE. Other views still work on a minimal GTK install.
    gi.require_version("Vte", "3.91")
    from gi.repository import Vte

    term = Vte.Terminal(hexpand=True, vexpand=True)
    term.set_font(Pango.FontDescription.from_string("JetBrainsMono Nerd Font,JetBrains Mono,monospace 11"))
    term.set_colors(_color("base06"), _color("base00"), [
        _color(key) for key in ("base01", "base08", "base0B", "base0A", "base0D", "base0E", "base0C", "base05",
                                "base03", "base08", "base0B", "base0A", "base0D", "base0E", "base07", "base06")])
    term.set_scrollback_lines(0)  # tmux owns scrollback and copy mode.
    term.set_audible_bell(False)

    def shortcut(controller, key, code, state):
        modifiers = state & Gtk.accelerator_get_default_mod_mask()
        if modifiers != Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK:
            return False
        if key in (Gdk.KEY_c, Gdk.KEY_C):
            controller.get_widget().copy_clipboard_format(Vte.Format.TEXT)
        elif key in (Gdk.KEY_v, Gdk.KEY_V):
            controller.get_widget().paste_clipboard()
        else:
            return False
        return True

    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", shortcut)
    term.add_controller(keys)
    return Vte, term


class TerminalView(Gtk.Box):
    """Own one foreground attach client. The tmux server and agent outlive this view."""

    def __init__(self, on_exit, on_bell=None):
        super().__init__(hexpand=True, vexpand=True)
        self.on_exit, self.on_bell = on_exit, on_bell
        self.terminal = self.client_pid = self._pidfd = self._pending = None
        self._closing = False
        self._callbacks = []
        self.connect("map", lambda *_: self._start())

    def attach(self, argv, env=None):
        """Use only the attach arguments and environment supplied by the tmux backend."""
        self.detach()
        self._pending = list(argv), dict(os.environ if env is None else env)
        self._start()

    def _start(self):
        if not self._pending or self.terminal or not self.get_mapped():
            return
        (argv, env), self._pending = self._pending, None
        try:
            Vte, term = _terminal()
        except (ImportError, ValueError, AttributeError, GLib.Error):
            self.on_exit("Embedded terminal unavailable. Open the agent in a separate terminal.")
            return

        self.terminal = term
        self.append(term)
        term.connect("child-exited", self._exited)
        if self.on_bell:
            term.connect("bell", lambda *_: self.on_bell() if not self._closing else None)
        self.focus()
        # VTE normally merges envv into the entire parent environment. Preserve
        # the backend's explicit boundary, including its chosen tmux socket.
        flags = GLib.SpawnFlags(Vte.SPAWN_NO_PARENT_ENVV | Vte.SPAWN_NO_SYSTEMD_SCOPE |
                                GLib.SpawnFlags.SEARCH_PATH_FROM_ENVP)
        envv = [f"{name}={value}" for name, value in env.items()]
        try:
            term.spawn_async(Vte.PtyFlags.DEFAULT, None, argv, envv, flags, None, None, 5000, None, self._spawned, None)
        except (GLib.Error, ValueError, OSError):
            self._exited(term, 1)

    def _spawned(self, term, pid, error, data):
        if term is None or term is not self.terminal:
            return
        if error or pid <= 0:
            self._exited(term, 1)
            return
        try:
            self._pidfd = os.pidfd_open(pid)
        except ProcessLookupError:
            return  # VTE will report this short-lived client's exit.
        except OSError:
            # Refuse to leave an untracked client active if the system denies
            # pidfds. VTE has just spawned this child and has not reaped it.
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            return
        if self._closing:
            self._disconnect()
        else:
            self.client_pid = pid

    def focus(self):
        return bool(self.terminal and not self._closing and self.terminal.grab_focus())

    def _disconnect(self):
        # Signal exactly the client VTE spawned, never the session or the
        # foreground job. Keep VTE's PTY intact until its child watch fires.
        if self._pidfd is not None:
            try:
                signal.pidfd_send_signal(self._pidfd, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def detach(self, done=None):
        """Stop rendering immediately. Call done once tmux has released its client."""
        self._pending = self.client_pid = None
        if done:
            self._callbacks.append(done)
        if self.terminal is None:
            self._notify()
        elif not self._closing:
            self._closing = True
            self.remove(self.terminal)
            self._disconnect()  # A pending spawn is disconnected in _spawned.

    def _notify(self):
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            GLib.idle_add(lambda fn=callback: fn() and False)

    def _exited(self, term, status):
        if term is not self.terminal:
            return
        if self._pidfd is not None:
            os.close(self._pidfd)
        self.terminal = self.client_pid = self._pidfd = None
        if self._closing:
            self._closing = False
            self._notify()
            self._start()
        else:
            self.remove(term)
            self.on_exit("Could not attach to this agent. Check its terminal." if status else "Terminal detached.")
