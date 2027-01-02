"""Opt-in tmux list. Only an explicit click can launch or reveal another program."""

import os
import time

from gi.repository import Gdk, GLib, Gtk, Pango

from wi.tmux_agents import NAMES


def label(text, *classes, **kw):
    return Gtk.Label(label=text, xalign=0, css_classes=classes, **kw)


class AgentSidebar:
    def __init__(self, win):
        self.win = win
        self.pending = self.opening = False
        self.rows, self.dialog = None, None
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, css_classes=["agent-section"])
        head = Gtk.Box(spacing=6)
        self.toggle = Gtk.Switch(valign=Gtk.Align.CENTER, sensitive=False,
                                 tooltip_text="Show third-party agents in this sidebar. Uses tmux status only.")
        title = label("Third-party agents", "agent-heading", hexpand=True)
        title.set_mnemonic_widget(self.toggle)
        self.add = Gtk.Button(icon_name="list-add-symbolic", css_classes=["round"], visible=False,
                              tooltip_text="Start or resume a terminal agent")
        self.add.connect("clicked", self.new)
        head.append(title)
        head.append(self.add)
        head.append(self.toggle)
        self.root.append(head)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.scroll = Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         propagate_natural_height=True, max_content_height=175, visible=False)
        self.root.append(self.scroll)
        self.root.connect("map", lambda *_: self.refresh())
        win.work(win.backend.show_agents, self.loaded)

    def loaded(self, value, error):
        self.toggle.set_active(value is True)
        self.toggle.set_sensitive(True)
        self.toggle.connect("notify::active", self.changed)
        self.refresh()

    def changed(self, *_):
        self.win.save_setting(self.win.backend.set_show_agents, self.toggle.get_active())
        self.refresh()

    def visible(self):
        return (not self.win.closed and self.toggle.get_active() and self.win.state != "paused"
                and ((self.root.get_mapped() and not self.win.win.is_suspended()) or self.win.app.hidden))

    def refresh(self):
        enabled = self.toggle.get_active()
        self.add.set_visible(enabled)
        self.add.set_sensitive(self.win.state != "paused" and not self.opening)
        self.scroll.set_visible(enabled)
        if not enabled or self.win.state == "paused":
            if self.dialog:
                self.dialog.close()
            self.render([], "Intelligence is paused." if enabled else "")
        elif self.visible() and not self.pending:
            self.pending = True
            self.win.work(self.win.backend.terminal_agents, self.updated)

    def updated(self, result, error):
        self.pending = False
        if self.visible():
            self.render(result or [], "Can’t reach tmux." if error else "No open agents")

    def render(self, rows, empty):
        key = rows, "" if rows else empty
        if self.rows == key:
            return
        self.rows = key
        while child := self.list.get_first_child():
            self.list.remove(child)
        if not rows and empty:
            self.list.append(label(empty, "muted", margin_start=4, margin_bottom=5))
        for item in rows:
            title, state, ref = item["title"], item["state"], item["ref"]
            status = {"open": "Open", "alert": "Bell", "failed": "Failed", "exited": "Exited"}[state]
            row = Gtk.Button(css_classes=["agent-row"], tooltip_text=f"Open {title} in tmux · {item['detail']}")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            line = Gtk.Box(spacing=6)
            line.append(label(title, "title", hexpand=True))
            line.append(label(status, "tag", state, valign=Gtk.Align.CENTER))
            box.append(line)
            box.append(label(item["detail"], "muted", ellipsize=Pango.EllipsizeMode.END))
            row.set_child(box)
            row.connect("clicked", lambda _, target=ref: self.open(target))
            self.list.append(row)

    def open(self, ref, *, started=False):
        if self.opening or not self.toggle.get_active() or self.win.state == "paused":
            return
        self.opening = True
        self.add.set_sensitive(False)

        def done(_, error):
            self.opening = False
            if error:
                self.win.say(("Started in wi-agents. " if started else "") + error.message)
            self.refresh()
        self.win.work(lambda: self.win.backend.open_agent(ref), done)

    def new(self, *_):
        if not self.dialog:
            self.dialog = Launcher(self)
        self.dialog.present()


class Launcher(Gtk.Window):
    """Start in a chosen project or resume in the original one."""

    def __init__(self, owner):
        self.owner, self.busy, self.folders = owner, False, []
        super().__init__(title="Terminal agent", transient_for=owner.win.win, modal=True,
                         destroy_with_parent=True, default_width=500, css_classes=["assistant"])
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20,
                      margin_end=20, margin_top=18, margin_bottom=18)
        self.set_child(box)
        self.pages = Gtk.Stack(vhomogeneous=False, hhomogeneous=False)
        head = Gtk.Box(spacing=12)
        head.append(label("Terminal agent", "heading", hexpand=True))
        head.append(Gtk.StackSwitcher(stack=self.pages))
        box.append(head)
        box.append(self.pages)
        new = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.pages.add_titled(new, "new", "New")
        self.saved = SavedSessions(self)
        self.pages.add_titled(self.saved, "resume", "Resume")
        self.provider = Gtk.DropDown.new_from_strings(list(NAMES.values()))
        new.append(self.provider)
        new.append(label("Project folder", "title"))
        folder = Gtk.Box(spacing=8)
        self.projects = Gtk.DropDown.new_from_strings(["Finding projects…"])
        self.projects.set_sensitive(False)
        self.projects.set_enable_search(True)
        self.projects.set_hexpand(True)
        from panel.assistant_view import fit_dropdown
        fit_dropdown(self.projects)
        self.projects.connect("notify::selected", self.selected)
        self.browse = Gtk.Button(label="Browse…", sensitive=False)
        self.browse.connect("clicked", self.browsing)
        folder.append(self.projects)
        folder.append(self.browse)
        new.append(folder)
        self.path = label("", "muted", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=48, selectable=True)
        box.append(self.path)
        box.append(label("Runs in wi-agents. The CLI uses its own permissions and may send project data to its provider. Your WI chats stay separate.",
                         "muted", wrap=True, max_width_chars=52))
        self.note = label("", "error", wrap=True, max_width_chars=46, visible=False)
        box.append(self.note)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.cancel = Gtk.Button(label="Cancel")
        self.cancel.connect("clicked", lambda *_: self.close())
        self.start = Gtk.Button(label="Start agent", sensitive=False, css_classes=["suggested-action"])
        self.start.connect("clicked", self.launch)
        actions.append(self.cancel)
        actions.append(self.start)
        box.append(actions)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _, key, *_args: key == Gdk.KEY_Escape and (self.close() or True))
        self.add_controller(keys)
        self.connect("close-request", self.closing)
        self.pages.connect("notify::visible-child", self.switched)
        owner.win.work(owner.win.backend.agent_projects, self.loaded)

    def switched(self, *_):
        self.note.set_visible(False)
        if self.pages.get_visible_child() is self.saved:
            self.saved.load()
            self.saved.search.grab_focus()
        self.selected()

    def closing(self, *_):
        if not self.busy:
            self.owner.dialog = None
            self.saved.items.clear()
            self.saved.results.remove_all()
        return self.busy

    def loaded(self, entries, error):
        if self.owner.dialog is not self:
            return
        if error:
            if self.pages.get_visible_child_name() == "new":
                self.note.set_text(error.message)
                self.note.set_visible(True)
        else:
            self.browse.set_sensitive(True)
        self.populate(entries or [])

    def populate(self, entries, chosen=None):
        self.folders = [None] + [path for _, path in entries]
        self.projects.set_model(Gtk.StringList.new(["Choose a project…"] + [name for name, _ in entries]))
        self.projects.set_sensitive(bool(entries))
        self.projects.set_selected(self.folders.index(chosen))
        self.selected()

    def selected(self, *_):
        resuming = self.pages.get_visible_child() is self.saved
        self.start.set_label("Resume session" if resuming else "Start agent")
        if resuming:
            item = self.saved.selection()
            self.directory = item["directory"] if item else None
        else:
            at = self.projects.get_selected()
            self.directory = self.folders[at] if at < len(self.folders) else None
        detail = self.directory or ""
        if resuming and self.directory:
            detail = f'{item["id"][:8]} · {self.directory}'
        self.path.set_text(detail)
        self.path.set_visible(bool(self.directory))
        self.start.set_sensitive(bool(self.directory) and not self.busy)

    def browsing(self, *_):
        def picked(dialog, result):
            try:
                folder = dialog.select_folder_finish(result).get_path()
            except GLib.Error:
                return
            if self.owner.dialog is not self or not folder or not folder.isprintable():
                return
            paths = list(dict.fromkeys([folder, *self.folders[1:]]))
            self.populate([(os.path.basename(path) or path, path) for path in paths], folder)
        Gtk.FileDialog(title="Choose a local project folder").select_folder(self, None, picked)

    def launch(self, *_):
        if self.busy or not self.directory or self.owner.win.state == "paused" or not self.owner.toggle.get_active():
            return
        backend = self.owner.win.backend
        if self.pages.get_visible_child() is self.saved:
            item = self.saved.selection()
            if not item:
                return
            def run():
                return backend.resume_agent(item["provider"], item["id"], item["directory"])
        else:
            provider, directory = tuple(NAMES)[self.provider.get_selected()], self.directory
            def run():
                return backend.start_agent(provider, directory)
        self.busy = True
        self.get_child().set_sensitive(False)

        def done(ref, error):
            self.busy = False
            if error:
                self.get_child().set_sensitive(True)
                self.note.set_text(error.message)
                self.note.set_visible(True)
                return
            self.close()
            self.owner.open(ref, started=True)
        self.owner.win.work(run, done)


class SavedSessions(Gtk.Box):
    """Local names, projects and dates. Search the dialog's copy without a keystroke leaving GTK."""

    def __init__(self, launcher):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.launcher, self.items, self.loading = launcher, [], False
        bar = Gtk.Box(spacing=6)
        self.search = Gtk.SearchEntry(placeholder_text="Search by title, project or ID", hexpand=True)
        self.providers = Gtk.DropDown.new_from_strings(["All", "Codex", "Claude Code"])
        self.refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh local sessions")
        self.refresh.connect("clicked", self.load)
        for control in (self.search, self.providers, self.refresh):
            bar.append(control)
        self.append(bar)
        self.status = label("", "muted", wrap=True)
        self.append(self.status)
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=False)
        self.results.connect("row-selected", launcher.selected)
        self.scroll = Gtk.ScrolledWindow(child=self.results, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         min_content_height=216, vexpand=True)
        self.append(self.scroll)
        self.search.connect("changed", self.filter)
        self.providers.connect("notify::selected", self.filter)

    def selection(self):
        row = self.results.get_selected_row()
        return row.item if row else None

    def load(self, *_):
        owner = self.launcher.owner
        if self.loading or owner.win.state == "paused" or not owner.toggle.get_active():
            return
        self.loading, self.items = True, []
        self.launcher.note.set_visible(False)
        self.refresh.set_sensitive(False)
        self.filter()

        def done(items, error):
            if owner.dialog is not self.launcher:
                return
            self.refresh.set_sensitive(True)
            self.loading, self.items = False, items or []
            self.filter()
            if error:
                self.status.set_text(error.message)
        owner.win.work(owner.win.backend.agent_sessions, done)

    def filter(self, *_):
        words = self.search.get_text().casefold().split()
        provider = (None, "codex", "claude")[self.providers.get_selected()]
        hits = [s for s in self.items if (not provider or provider == s["provider"])
                and all(word in f'{NAMES[s["provider"]]} {s["title"]} {s["directory"]} {s["id"]}'.casefold()
                        for word in words)]
        self.results.remove_all()
        self.scroll.get_vadjustment().set_value(0)
        if self.loading:
            status = "Finding local sessions…"
        elif not self.items:
            status = "No available local Codex or Claude Code sessions."
        elif not hits:
            status = "No matches. Try another project or title."
        elif len(hits) > 50:
            status = f"Showing the newest 50 of {len(hits)}. Search to narrow the list."
        else:
            status = "Local sessions · Newest first · Archived sessions hidden"
        self.status.set_text(status)
        for item in hits[:50]:
            row = Gtk.ListBoxRow(tooltip_text=f'{item["title"]}\n{item["directory"]}\n{item["id"]}')
            row.item = item
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            heading = Gtk.Box(spacing=8)
            heading.append(label(item["title"], "title", hexpand=True, ellipsize=Pango.EllipsizeMode.END))
            heading.append(label(NAMES[item["provider"]], "tag", valign=Gtk.Align.CENTER))
            box.append(heading)
            detail = Gtk.Box(spacing=8)
            detail.append(label(item["directory"], "muted", hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE))
            detail.append(label(time.strftime("%b %d, %Y · %H:%M", time.localtime(item["updated"])), "muted"))
            box.append(detail)
            row.set_child(box)
            self.results.append(row)
