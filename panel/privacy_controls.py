"""User-initiated review and deletion of local WI data. No access from the demo or the model."""
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk, Pango

from panel import assistant_model as model
from wi import config, engine, indexing, privacy


GROUPS = {
    "history": ("Chat history", "All chats, the engine log and copies of attachments and pictures."),
    "runtime": ("Temporary data", "Terminal replies, tmux excerpts, approvals and window records."),
    "images": ("Generated images", "Saved pictures and their prompt and seed files."),
    "work": ("Work results", "Only files WI can verify as unchanged since the task finished."),
}
OUTSIDE = ("Models and settings stay. Desktop memory, clipboard and browser history, system logs, backups "
           "and copies sent to other services are separate. Deletion cannot guarantee secure erasure.")


def files(count):
    return "1 file" if count == 1 else f"{count:,} files"


def show(win):
    """Present at most one dialog. A demo must never inspect or change the user's real data."""
    if win.app.fake or win.app.testing or not isinstance(win.backend, model.Engine):
        win.say("Data controls are unavailable in the demo.")
        return
    if not getattr(win, "privacy_dialog", None):
        win.privacy_dialog = PrivacyDialog(win)
        win.privacy_dialog.refresh()
    win.privacy_dialog.present()
    return win.privacy_dialog


def label(text, css="muted", **kwargs):
    return Gtk.Label(label=model.plain(text), wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     xalign=0, css_classes=[css], **kwargs)


def column(gap, **kwargs):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap, **kwargs)


class PrivacyDialog(Gtk.Window):
    def __init__(self, owner):
        super().__init__(title="Privacy and data", transient_for=owner.win, modal=True, destroy_with_parent=True,
                         default_width=580, default_height=660, css_classes=["assistant"])
        self.owner, self.env = owner, owner.backend.env
        self.working = self.deleting = self.finished = False
        self.connect("close-request", self.closing)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
        self.add_controller(keys)
        root = column(14, margin_top=18, margin_bottom=18, margin_start=20, margin_end=20)
        self.set_child(root)
        self.heading = label("", "heading")
        root.append(self.heading)
        self.body = column(10)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, child=self.body)
        root.append(self.scroll)
        root.append(Gtk.Separator())
        self.actions = Gtk.Box(spacing=8)
        root.append(self.actions)

    def closing(self, *_):
        if self.working:
            return True
        self.owner.privacy_dialog = None
        if self.finished:
            self.owner.shutdown()
        else:
            self.owner.visibility_changed()
        return False

    def key(self, _, key, _code, _state):
        if key != Gdk.KEY_Escape:
            return False
        self.close()
        return True

    def page(self, title):
        self.heading.set_text(title)
        for box in (self.body, self.actions):
            while child := box.get_first_child():
                box.remove(child)
        self.scroll.get_vadjustment().set_value(0)

    def action(self, text, callback, css=""):
        button = Gtk.Button(label=text, css_classes=[css] if css else [])
        button.connect("clicked", lambda _: callback())
        self.actions.append(button)
        return button

    def run(self, title, task, done):
        self.working = True
        self.page(title)
        self.body.append(Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, vexpand=True))

        def ready(result, error):
            self.working = self.deleting = False
            if error:
                self.page("Review needed")
                self.body.append(label(f"{error.message} {error.hint}".strip(), "error"))
                self.action("Close", self.close)
                self.action("Refresh", self.refresh)
            else:
                done(result)
        self.owner.work(task, ready)

    def refresh(self):
        self.run("Checking local data…", lambda: privacy.preview(self.env), self.inventory)

    def busy(self):
        win = self.owner
        if win.jobs or win.running or win.remote_runs or win.voice != "idle" or win.pasting or win.switching or win.connecting:
            return "Finish or stop active tasks and recordings, then refresh."
        if win.client and not self.plan["running"]:
            return "The connected engine could not be verified. Close the assistant and check the engine before deleting."
        return self.plan.get("busy")

    def index_controls(self):
        cfg = config.load(self.env)
        sources = set(cfg["index_sources"])
        if cfg["tmux_enabled"] and cfg["tmux_index_enabled"]:
            sources.add("terminal")
        self.switches = {}
        if not sources.intersection(indexing.SOURCES):
            return
        card = column(8, css_classes=["card"])
        card.append(label("Background indexing", "heading"))
        note = label("Turning a source off stops new indexing. Saved history and direct reads have separate controls.")

        def changed(switch, active, key):
            try:
                indexing.set_enabled(key, active, self.env)
            except OSError:
                note.set_text("Couldn’t save this change. Check access to your WI settings.")
                note.add_css_class("error")
                switch.set_active(indexing.enabled(key, self.env))
                return True
            note.remove_css_class("error")
            note.set_text("Changes apply at the next check. Turning indexing back on can include text still in clipboard history or terminal panes.")
            return False

        for key in indexing.SOURCES:
            if key not in sources:
                continue
            row = Gtk.Box(spacing=12)
            title = "Clipboard text" if key == "clipboard" else "Terminal activity"
            switch = Gtk.Switch(active=indexing.enabled(key, self.env), valign=Gtk.Align.CENTER)
            caption = label(title, "title", hexpand=True)
            caption.set_mnemonic_widget(switch)
            row.append(caption)
            row.append(switch)
            switch.connect("state-set", changed, key)
            self.switches[key] = switch
            card.append(row)
        card.append(note)
        self.body.append(card)
        self.body.append(label("Delete local data", "heading"))

    def inventory(self, plan, selected=()):
        self.plan = plan
        self.page("Data on this device")
        self.index_controls()
        self.action("Close", self.close).grab_focus()
        self.action("Refresh", self.refresh, "flat")
        self.actions.append(Gtk.Box(hexpand=True))
        reason = self.busy()
        if reason:
            self.body.append(label(reason, "error"))
        elif plan["running"]:
            self.body.append(label("Stop the chat engine before deleting. This disconnects all chats. "
                                   "Restart it later from the assistant.", "banner"))
            self.action("Stop engine", self.stop)
        else:
            self.body.append(label("Choose categories or select all verified files. Review before deleting."))
            self.select_all = self.action("Select all", self.toggle_all, "flat")
            self.review = self.action("Review", self.confirm, "suggested-action")
        self.boxes = {}
        for key in privacy.GROUPS:
            data = plan["groups"][key]
            row = column(4, css_classes=["card"])
            head = Gtk.Box(spacing=6)
            title, description = GROUPS[key]
            check = self.boxes[key] = Gtk.CheckButton(label=title, hexpand=True, active=key in selected)
            check.set_sensitive(bool(data["count"]) and not (reason or plan["running"]))
            check.connect("toggled", lambda _: self.update())
            head.append(check)
            head.append(label(files(data["count"]), "keycap"))
            row.append(head)
            row.append(label(description))
            row.append(label(data["path"], "mono", selectable=True))
            for warning in data["warnings"]:
                row.append(label(warning, "error"))
            self.body.append(row)
        for warning in plan["warnings"]:
            self.body.append(label(warning, "error"))
        self.body.append(label(OUTSIDE))
        if not (reason or plan["running"]):
            self.update()

    def stop(self):
        if self.busy():
            return self.refresh()
        # Drop the event stream first. Otherwise an engine-down event triggers a reconnect.
        if self.owner.client:
            self.owner.lost()
        self.run("Stopping the chat engine…", lambda: engine.stop(self.env), lambda _: self.refresh())

    def selected(self):
        return tuple(key for key, check in self.boxes.items() if check.get_sensitive() and check.get_active())

    def update(self):
        available = sum(check.get_sensitive() for check in self.boxes.values())
        self.review.set_sensitive(bool(self.selected()))
        self.select_all.set_sensitive(available > 0)
        self.select_all.set_label("Clear selection" if available and len(self.selected()) == available else "Select all")

    def toggle_all(self):
        select = any(check.get_sensitive() and not check.get_active() for check in self.boxes.values())
        for check in self.boxes.values():
            check.set_active(select and check.get_sensitive())

    def confirm(self):
        groups = self.selected()
        if not groups or self.busy() or self.plan["running"]:
            return self.refresh()
        rows = [self.plan["groups"][key] for key in groups]
        self.page(f"Delete {files(sum(row['count'] for row in rows))}?")
        for row in rows:
            self.body.append(label(f"{row['label']}  ·  {files(row['count'])}", "title"))
            self.body.append(label(row["path"], "mono", selectable=True))
        if "history" not in groups:
            self.body.append(label("Chats can still contain copies of files you delete here.", "error"))
        self.body.append(label(OUTSIDE))
        self.body.append(label("WI will quit and discard any unsent draft. This cannot be undone.", "error"))
        self.accept = Gtk.CheckButton(label="I want to permanently delete these files")
        self.body.append(self.accept)
        self.action("Back", lambda: self.inventory(self.plan, groups)).grab_focus()
        self.actions.append(Gtk.Box(hexpand=True))
        self.action("Cancel", self.close, "flat")
        self.delete = self.action("Delete and quit", lambda: self.remove(groups), "destructive-action")
        self.delete.set_sensitive(False)
        self.accept.connect("toggled", lambda check: self.delete.set_sensitive(check.get_active()))

    def remove(self, groups):
        if self.working or not self.accept.get_active():
            return
        if self.busy() or self.plan["running"]:
            return self.refresh()
        token = self.plan["token"]
        self.deleting = True
        self.run("Deleting selected files…", lambda: privacy.wipe(groups, token, self.env), self.receipt)

    def receipt(self, result):
        # Quit even after a partial wipe so old messages and images cannot be restored from the window's memory.
        self.finished = True
        self.page(f"Deleted {files(sum(result['removed'].values()))}")
        for warning in result["warnings"]:
            self.body.append(label(warning, "error"))
        self.action("Quit assistant", self.close)
        if not result["warnings"]:
            self.close()
