"""Opt-in terminal agents. Only explicit clicks open a terminal or a saved session."""

import os
import time

from gi.repository import Gdk, GLib, Gtk, Pango

from panel.agent_terminal_view import TerminalView
from wi.tmux_agents import NAMES


def label(text, *classes, **kw):
    return Gtk.Label(label=text, xalign=0, css_classes=classes, **kw)


STATUS = {"open": "Open", "alert": "Bell", "failed": "Failed", "exited": "Finished",
          "waiting": "Needs input", "working": "Working", "done": "Ready"}


class AgentView(Gtk.Box):
    """A single attach client, movable between the chat area and its own toplevel."""

    def __init__(self, owner, ref, title):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True,
                         margin_start=12, margin_end=12, margin_top=10, margin_bottom=10, spacing=8)
        self.owner, self.ref, self.window = owner, ref, None
        self.title = title
        self.bar = Gtk.Box(spacing=6, css_classes=["chat-header"])
        self.back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Back to chat")
        self.back.connect("clicked", lambda *_: owner.leave())
        self.badge = label("", "tag", valign=Gtk.Align.CENTER)
        self.pop = Gtk.Button(icon_name="window-new-symbolic", tooltip_text="Open in new window")
        self.pop.connect("clicked", lambda *_: owner.pop_out(self))
        self.hide = Gtk.Button(icon_name="go-up-symbolic", tooltip_text="Hide toolbar (Ctrl+Shift+F11)")
        self.hide.connect("clicked", self.toggle_bar)
        for widget in (self.back, label(title, "heading", hexpand=True, ellipsize=Pango.EllipsizeMode.END),
                       self.badge, self.pop, self.hide):
            self.bar.append(widget)
        self.append(self.bar)
        self.restore = Gtk.Button(icon_name="go-down-symbolic", tooltip_text="Show toolbar (Ctrl+Shift+F11)",
                                  css_classes=["reveal-toolbar"], halign=Gtk.Align.END, visible=False)
        self.restore.connect("clicked", self.toggle_bar)
        self.append(self.restore)
        self.note = label("Connecting to tmux…", "muted", wrap=True)
        self.append(self.note)
        self.external = Gtk.Button(label="Open in terminal", halign=Gtk.Align.START, visible=False)
        self.external.connect("clicked", self.show_external)
        self.append(self.external)
        self.terminal = TerminalView(self.notice, lambda: owner.bell(self.ref))
        self.append(self.terminal)
        self.check_after = 0

    def toggle_bar(self, *_):
        show = not self.bar.get_visible()
        self.bar.set_visible(show)
        self.restore.set_visible(not show)
        self.terminal.focus()

    def key(self, _, key, code, state):
        if (key == Gdk.KEY_F11 and state & Gtk.accelerator_get_default_mod_mask()
                == Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
            self.toggle_bar()
            return True
        return False

    def status(self, state):
        self.badge.set_text(STATUS[state])
        self.badge.set_css_classes(["tag", "agent-status", state])

    def notice(self, text):
        self.note.set_text(text)
        self.note.set_visible(True)
        self.external.set_visible(True)

    def show_external(self, *_):
        self.external.set_sensitive(False)

        def done(_, error):
            self.external.set_sensitive(True)
            if error:
                self.notice(error.message)
        self.owner.win.work(lambda: self.owner.win.backend.open_agent(self.ref), done)


class AgentSidebar:
    def __init__(self, win):
        self.win = win
        self.pending = self.opening = False
        self.rows, self.dialog, self.central = None, None, None
        self.windows, self.names, self.bells = {}, {}, set()
        self.pane = Gtk.Box()
        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, css_classes=["agent-section"])
        head = Gtk.Box(spacing=6)
        self.toggle = Gtk.Switch(valign=Gtk.Align.CENTER, sensitive=False,
                                 tooltip_text="Show terminal agents and their status in the sidebar")
        title = label("Third-party agents", "agent-heading", hexpand=True)
        title.set_mnemonic_widget(self.toggle)
        self.add = Gtk.Button(icon_name="list-add-symbolic", css_classes=["round"], visible=False,
                              tooltip_text="Start, resume or archive a terminal agent")
        self.add.connect("clicked", self.new)
        head.append(title)
        head.append(self.add)
        head.append(self.toggle)
        self.root.append(head)
        self.section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
        self.heading = label("Agents", "group")
        self.section.append(self.heading)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.scroll = Gtk.ScrolledWindow(child=self.list, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                         propagate_natural_height=True, max_content_height=192, visible=False)
        self.section.append(self.scroll)
        self.root.connect("map", lambda *_: self.refresh())
        if win is win.primary:
            win.work(win.backend.show_agents, self.loaded)

    @property
    def active(self):
        return self.central.ref if self.central else None

    def loaded(self, value, error):
        self.toggle.set_active(value is True)
        self.toggle.set_sensitive(True)
        self.toggle.connect("notify::active", self.changed)
        self.refresh()

    def changed(self, *_):
        self.win.save_setting(self.win.backend.set_show_agents, self.toggle.get_active())
        self.refresh()

    def enabled(self):
        return not self.win.closed and self.toggle.get_active() and self.win.state != "paused"

    def visible(self):
        return self.enabled() and (self.windows or self.central or
                                   (self.root.get_mapped() and not self.win.win.is_suspended()) or self.win.app.hidden)

    def refresh(self):
        enabled = self.toggle.get_active()
        self.add.set_visible(enabled)
        self.add.set_sensitive(self.enabled() and not self.opening)
        self.scroll.set_visible(enabled)
        if not self.enabled():
            self.close_all()
            self.render([], "Intelligence is paused." if enabled else "")
        elif self.visible() and not self.pending:
            self.pending = True
            views = [*self.windows.values(), self.central]
            checks = [(v, v.terminal.client_pid) for v in views
                      if v and v.terminal.client_pid and time.monotonic() > v.check_after]

            def poll():
                backend = self.win.backend
                return backend.terminal_agents(), [(v, pid) for v, pid in checks if not backend.agent_showing(v.ref, pid)]
            self.win.work(poll, self.updated)

    def updated(self, result, error):
        self.pending = False
        if not self.visible():
            return
        rows, changed = result or ([], [])
        for view, pid in changed:
            if view.terminal.client_pid == pid:
                view.terminal.detach()
                view.notice("The tmux target changed or is shared. Reopen the agent to reconnect.")
        self.render(rows, "Can’t reach tmux." if error else "No open agents")

    def bell(self, ref):
        if self.enabled():
            self.bells.add(ref)
            self.redraw()

    def redraw(self):
        if self.rows:
            self.render(*self.rows, force=True)

    def render(self, rows, empty, *, force=False):
        key = rows, "" if rows else empty
        if self.rows == key and not force:
            return
        self.rows = key
        refs = {item["ref"] for item in rows} | set(self.windows) | {self.active}
        self.bells.intersection_update(refs)
        self.names = {k: v for k, v in self.names.items() if k in refs}
        while child := self.list.get_first_child():
            self.list.remove(child)
        if not rows and empty:
            self.list.append(label(empty, "muted", margin_start=4, margin_bottom=5))
        attention = 0
        for item in rows:
            title, state, ref = item["title"], item["state"], item["ref"]
            if ref in self.bells and state == "open":
                state = "alert"
            attention += state in ("waiting", "alert", "failed")
            detail = self.names.get(ref) or item["detail"]
            if ref in self.windows:
                detail = f"Window · {detail}"
            view = self.windows.get(ref) or (self.central if ref == self.active else None)
            if view:
                view.status(state)
            row = Gtk.Button(css_classes=["agent-row"], tooltip_text=f"{title} · {item['detail']}\n{detail}")
            row.search_text = f"{title} {item['detail']} {detail} {STATUS[state]}".casefold()
            if ref == self.active:
                row.add_css_class("current")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            line = Gtk.Box(spacing=6)
            line.append(label(title, "title", hexpand=True))
            if state == "working":
                line.append(Gtk.Spinner(spinning=True))
            line.append(label(STATUS[state], "tag", "agent-status", state, valign=Gtk.Align.CENTER))
            box.append(line)
            box.append(label(detail, "muted", ellipsize=Pango.EllipsizeMode.END))
            row.set_child(box)
            row.connect("clicked", lambda _, target=ref: self.open(target))
            self.list.append(row)
        self.heading.set_text(f"Agents · {attention} awaiting attention" if attention else "Agents")
        self.filter()

    def filter(self):
        words = self.win.query.casefold().split()
        any_shown = False
        row = self.list.get_first_child()
        while row:
            visible = all(word in getattr(row, "search_text", "") for word in words)
            row.set_visible(visible)
            any_shown |= visible
            row = row.get_next_sibling()
        self.section.set_visible(self.toggle.get_active() and any_shown)

    def open(self, ref, *, started=False, item=None):
        if self.opening or not self.enabled():
            return
        self.bells.discard(ref)
        if ref in self.windows:
            self.windows[ref].window.present()
            self.redraw()
            return
        if ref == self.active and self.central.terminal.focus():
            self.redraw()
            return
        row = next((r for r in (self.rows or ([],))[0] if r["ref"] == ref), {})
        if row.get("external"):
            self.opening = True

            def focused(_, error):
                self.opening = False
                if error:
                    self.leave()
                    self.win.say(error.message)
                self.refresh()
            self.win.work(lambda: self.win.backend.open_agent(ref), focused)
            return

        if item:
            self.names[ref] = item.get("title") or os.path.basename(item["directory"]) or item["directory"]
        title = NAMES[item["provider"]] if item else row.get("title", "Agent")
        if ref in self.names:
            title += f" · {self.names[ref]}"
        previous = self.central
        if previous:
            self.pane.remove(previous)
        self.central = view = AgentView(self, ref, title)
        view.status(row.get("state", "open"))
        self.pane.append(view)
        self.win.workspace.set_visible_child_name("agent")
        self.win.list.unselect_all()
        self.opening = True
        self.add.set_sensitive(False)
        self.redraw()

        def attached(result, error):
            self.opening = False
            if self.enabled() and (view is self.central or view is self.windows.get(ref)):
                if error:
                    view.notice(("Started in tmux. " if started else "") + error.message)
                    view.external.set_visible(error.code == "agent_external")
                elif result:
                    view.note.set_visible(False)
                    view.check_after = time.monotonic() + 1
                    view.terminal.attach(*result)
                else:
                    view.note.set_text("Demo terminal")
            self.refresh()

        def begin():
            if self.enabled() and (view is self.central or view is self.windows.get(ref)):
                self.win.work(lambda: self.win.backend.attach_agent(ref), attached)
            else:
                attached(None, None)
        if previous:
            previous.terminal.detach(begin)
        else:
            begin()

    def leave(self):
        if self.central:
            self.central.terminal.detach()
            self.pane.remove(self.central)
            self.back_to_chat()

    def back_to_chat(self):
        self.central = None
        if not self.win.closed:
            self.win.workspace.set_visible_child_name("chat")
            self.win.unseen.discard(self.win.current)
            self.win.fill()
            self.win.entry.grab_focus()
            self.redraw()

    def pop_out(self, view):
        if view is not self.central:
            return
        window = Gtk.Window(application=self.win.app, title=view.title, default_width=840,
                            default_height=640, css_classes=["assistant"])
        view.window = window
        self.windows[view.ref] = view
        self.pane.remove(view)
        view.back.set_visible(False)
        view.pop.set_visible(False)
        window.set_child(view)
        window.connect("map", lambda win: self.win.name_surface(win, "wi-agent"))
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", view.key)
        window.add_controller(keys)

        def closing(*_):
            self.windows.pop(view.ref, None)
            view.terminal.detach()
            self.redraw()
            return False
        window.connect("close-request", closing)
        self.back_to_chat()
        window.present()
        view.terminal.focus()

    def close_all(self):
        if self.dialog:
            self.dialog.close()
        self.leave()
        for view in list(self.windows.values()):
            view.window.close()
        self.names.clear()
        self.bells.clear()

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
        self.body = Gtk.Stack(vhomogeneous=False, hhomogeneous=False)
        self.body.add_named(box, "picker")
        self.set_child(self.body)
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
        actions = Gtk.Box(spacing=8)
        self.archive = Gtk.Button(label="Archive…", visible=False, sensitive=False)
        self.archive.connect("clicked", self.ask_archive)
        actions.append(self.archive)
        actions.append(Gtk.Box(hexpand=True))
        self.cancel = Gtk.Button(label="Cancel")
        self.cancel.connect("clicked", lambda *_: self.close())
        self.start = Gtk.Button(label="Start agent", sensitive=False, css_classes=["suggested-action"])
        self.start.connect("clicked", self.launch)
        actions.append(self.cancel)
        actions.append(self.start)
        box.append(actions)
        self.archiving = None
        review = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20,
                         margin_end=20, margin_top=18, margin_bottom=18)
        self.body.add_named(review, "review")
        self.archive_heading = label("", "heading")
        self.archive_target = label("", "title", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=48)
        self.archive_details = label("", "muted", wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                     max_width_chars=48, selectable=True)
        self.archive_scope = label("", wrap=True, max_width_chars=52)
        for field in (self.archive_heading, self.archive_target, self.archive_details, self.archive_scope):
            review.append(field)
        answers = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.keep = Gtk.Button(label="Cancel")
        self.keep.connect("clicked", self.cancel_archive)
        self.confirm = Gtk.Button(label="Archive", css_classes=["destructive-action"])
        self.confirm.connect("clicked", self.confirm_archive)
        answers.append(self.keep)
        answers.append(self.confirm)
        review.append(answers)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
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
        self.archive.set_visible(resuming)
        self.archive.set_sensitive(resuming and bool(self.saved.selection()) and not self.busy)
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

    def key(self, _, key, *_args):
        if key != Gdk.KEY_Escape:
            return False
        if self.archiving:
            self.cancel_archive()
        else:
            self.close()
        return True

    def enabled(self):
        return (not self.busy and self.owner.dialog is self and not self.owner.win.closed
                and self.owner.win.state != "paused" and self.owner.toggle.get_active())

    def ask_archive(self, *_):
        item = self.saved.selection()
        if not self.enabled() or not item or self.pages.get_visible_child() is not self.saved:
            return
        # Freeze the exact local identity shown, even if the picker refreshes.
        self.archiving = item["provider"], item["id"], item["directory"]
        self.archive_heading.set_text(f'Archive in {NAMES[item["provider"]]}?')
        self.archive_target.set_text(item["title"])
        self.archive_details.set_text(f'{item["directory"]}\n{item["id"]}')
        scope = ("Codex may also archive child threads." if item["provider"] == "codex" else
                 "Some Claude Code versions still show archived sessions.")
        self.archive_scope.set_text("Exit the agent first. This archives the local conversation and removes it "
                                    "from Resume. The transcript is kept. " + scope)
        self.body.set_visible_child_name("review")
        self.keep.grab_focus()

    def cancel_archive(self, *_):
        if not self.busy:
            self.archiving = None
            self.body.set_visible_child_name("picker")
            self.archive.grab_focus()

    def confirm_archive(self, *_):
        if not self.enabled() or not self.archiving:
            return
        target = self.archiving
        self.busy = True
        self.body.set_sensitive(False)

        def done(_, error):
            self.busy = False
            if not self.enabled():
                self.close()
                return
            self.body.set_sensitive(True)
            self.cancel_archive()
            if error:
                self.note.set_text(error.message)
                self.note.set_visible(True)
            else:
                self.saved.load()
        self.owner.win.work(lambda: self.owner.win.backend.archive_agent(*target), done)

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
        if not self.enabled() or not self.directory or self.archiving:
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
            item = dict(provider=provider, directory=directory)
            def run():
                return backend.start_agent(provider, directory)
        self.busy = True
        self.get_child().set_sensitive(False)

        def done(ref, error):
            self.busy = False
            if not self.enabled():
                self.close()
                return
            if error:
                self.get_child().set_sensitive(True)
                self.note.set_text(error.message)
                self.note.set_visible(True)
                return
            self.close()
            self.owner.open(ref, started=True, item=item)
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
