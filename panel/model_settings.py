"""Pick additional chat models without changing the current conversation or the machine configuration."""
from copy import deepcopy
from pathlib import Path

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from panel import assistant_model as model
from panel.privacy_controls import column, label
from wi import model_preferences as profiles


BACKENDS = ("ollama", "llama.cpp")
SAVE_HINT = "Saving reloads the idle chat engine. Reconnect servers and tmux in each chat."


def show(win, candidate=None):
    if win.app.fake or win.app.testing or not isinstance(win.backend, model.Engine):
        win.say("Model settings are unavailable in the demo.")
        return
    if not getattr(win, "model_dialog", None):
        win.model_dialog = ModelSettings(win)
        win.model_dialog.refresh(candidate)
    win.model_dialog.present()
    return win.model_dialog


def button(title, action, css=""):
    widget = Gtk.Button(label=title, valign=Gtk.Align.CENTER, css_classes=[css] if css else [])
    widget.connect("clicked", lambda _: action())
    return widget


def field(row, title, widget):
    caption = label(title)
    caption.set_mnemonic_widget(widget)
    box = column(4, hexpand=widget.get_hexpand())
    box.append(caption)
    box.append(widget)
    row.append(box)
    return widget


class ModelSettings(Gtk.Window):
    def __init__(self, owner):
        super().__init__(title="Models and servers", transient_for=owner.win, modal=True, destroy_with_parent=True,
                         default_width=610, default_height=640, css_classes=["assistant"])
        self.owner, self.env = owner, owner.backend.env
        self.working = self.saved = False
        self.connect("close-request", self.closing)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
        self.add_controller(keys)
        root = column(12, margin_start=20, margin_end=20, margin_top=18, margin_bottom=18)
        self.set_child(root)
        self.title_label = label("", "heading")
        self.body = column(10)
        self.scroll = Gtk.ScrolledWindow(child=self.body, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.hint = label("", visible=False)
        self.note = label("", visible=False)
        self.actions = Gtk.Box(spacing=8)
        for part in (self.title_label, self.scroll, self.note, self.hint, Gtk.Separator(), self.actions):
            root.append(part)

    def closing(self, *_):
        if self.working:
            return True
        self.owner.model_dialog = None
        if not self.saved:
            self.owner.visibility_changed()
        return False

    def key(self, _, key, *_args):
        if key != Gdk.KEY_Escape:
            return False
        self.close()
        return True

    def message(self, text="", error=False):
        self.note.set_visible(bool(text))
        self.note.set_text(model.plain(text))
        self.note.set_css_classes(["error" if error else "muted"])

    def page(self, title, hint=""):
        self.title_label.set_text(title)
        self.hint.set_visible(bool(hint))
        self.hint.set_text(hint)
        self.message()
        for box in (self.body, self.actions):
            while child := box.get_first_child():
                box.remove(child)
        self.scroll.get_vadjustment().set_value(0)

    def run(self, message, task, done):
        """Keep the current form intact on errors. All discovery is explicit and off the GTK thread."""
        if self.working:
            return
        self.working = True
        self.body.set_sensitive(False)
        self.actions.set_sensitive(False)
        self.message(message)

        def finished(value, error):
            self.working = False
            self.body.set_sensitive(True)
            self.actions.set_sensitive(True)
            if error:
                self.message(f"{error.message} {error.hint}".strip(), True)
            else:
                done(value)

        self.owner.work(task, finished)

    def refresh(self, candidate=None):
        self.page("Models and servers")
        self.actions.append(button("Close", self.close))
        self.actions.append(button("Retry", self.refresh))
        def ready(inventory):
            self.overview(inventory)
            if candidate:
                self.confirm_import(candidate)
        self.run("Loading model settings…", lambda: profiles.inventory(self.env), ready)

    def overview(self, inventory=None):
        if inventory is not None:
            self.inventory = inventory
        managed, user = self.inventory["managed"], self.inventory["user"]
        self.page("Models and servers")
        if warning := self.inventory.get("warning"):
            self.message(warning, True)
        self.body.append(label("New chats start on this device. Choose a model in the chat to change where it runs."))
        self.card("On this device", self.inventory["port"], {**managed["local"], **user["local"]},
                  managed["local"], edit=lambda: self.edit(local=True))
        heading = Gtk.Box(spacing=8, margin_top=6)
        heading.append(label("Private servers", "heading", hexpand=True))
        self.add_server = button("Add server", self.edit)
        heading.append(self.add_server)
        self.body.append(heading)
        self.body.append(label("A private server runs the model on another machine. Each chat asks before sending its history, attachments or tool results."))
        # Keep both entries visible if a new managed server conflicts with a saved one.
        for fixed, servers in ((True, managed["hosts"]), (False, user["hosts"])):
            for key, host in servers.items():
                self.card(host["label"], host["port"], host["models"], host["models"] if fixed else (),
                          None if fixed else lambda key=key: self.edit(key), host.get("backend", "ollama"), host["tool_models"])
        self.folder_button = button("Model folder…", self.library)
        self.actions.append(self.folder_button)
        self.download_button = button("Add from Hugging Face…", self.add_download)
        self.actions.append(self.download_button)
        self.actions.append(Gtk.Box(hexpand=True))
        self.actions.append(button("Close", self.close))

    def add_download(self):
        from panel.model_download import Download
        from wi import config

        def ready(cfg):
            self.download_page = Download(self, cfg)
            self.download_page.start()

        self.run("Checking destinations…", lambda: config.load(self.env), ready)

    def library(self):
        self.page("Model folder", "Use a folder you trust. WI checks it when you open the pickers.")
        line = Gtk.Box(spacing=8)
        root = self.inventory["user"].get("library", "")
        self.path = Gtk.Entry(text=root, hexpand=True, placeholder_text="Absolute path to your models")
        self.path.connect("activate", lambda *_: self.save_folder())
        line.append(self.path)
        line.append(button("Browse…", self.browse_folder))
        self.body.append(line)
        self.body.append(label("Put single-file chat GGUFs in llm/, image models in image/, encoders and VAEs in image/shared/, "
                               "and style adapters in lora/<family>/."))
        self.body.append(label("Removing this folder stops discovery. Your files and imported Ollama models stay in place.", "muted"))
        self.actions.append(button("Back", self.overview))
        if root:
            self.actions.append(button("Remove folder", lambda: self.save_folder(remove=True), "flat"))
        self.actions.append(Gtk.Box(hexpand=True))
        self.actions.append(button("Save folder", self.save_folder, "suggested-action"))
        if root:
            self.run("Checking files…", lambda: profiles.folder_info(self.env), self.show_files)

    def browse_folder(self):
        def chosen(dialog, result):
            try:
                folder = dialog.select_folder_finish(result).get_path()
            except GLib.Error:
                return
            if folder:
                self.path.set_text(folder)
        Gtk.FileDialog(title="Choose a local model folder").select_folder(self, None, chosen)

    def save_folder(self, remove=False):
        root = "" if remove else self.path.get_text().strip()
        if not remove:
            path = Path(root)
            if not path.is_absolute() or not path.is_dir() or path.resolve() != path or path == Path("/"):
                return self.message("Choose an existing local directory using its full path without symlinks.", True)
        user = {**self.inventory["user"], "library": root}

        def saved(result):
            self.inventory["user"] = result
            self.owner.library_changed()
            self.library() if root else self.overview()
        self.run("Saving folder…", lambda: profiles.save(user, self.env, expected=self.inventory["user"]), saved)

    def show_files(self, result):
        files, images, notes = result
        self.body.append(Gtk.Separator())
        self.body.append(label("Image models", "title"))
        for name in images or ["No complete image bundles found."]:
            self.body.append(label(name))
        self.body.append(label("Chat files", "title"))
        if not files:
            self.body.append(label("No new chat files to import."))
        for entry in files:
            row = Gtk.Box(spacing=8)
            row.append(label(entry["label"], hexpand=True))
            row.append(button("Import…", lambda entry=entry: self.confirm_import(entry)))
            self.body.append(row)
        for note in notes:
            self.body.append(label(note, "muted"))

    def confirm_import(self, entry, *, expected_sha256=None):
        self.page("Import into Ollama?", SAVE_HINT)
        self.body.append(label(entry["label"], "title"))
        self.body.append(label(entry["path"], "mono"))
        self.body.append(label(f"Ollama stores a local copy of this file (about {entry['size'] / 1e9:.2f} GB). "
                               "Import only trusted weights. Removing the folder or picker entry keeps that copy."))
        self.body.append(label("The new model will be available for on-device chat with your usual tool permissions."))
        self.actions.append(button("Cancel", self.close))
        self.import_button = button("Import and add", lambda: self.import_model(entry, expected_sha256), "suggested-action")
        self.actions.append(self.import_button)

    def import_model(self, entry, expected_sha256=None):
        win = self.owner
        if win.jobs or win.running or win.remote_runs or win.switching or win.connecting:
            return self.message("Finish active work before importing.", True)

        def progress(text):
            GLib.idle_add(lambda: self.working and self.message(text))
            return not getattr(win, "closed", False)

        def done(_):
            self.saved = True
            self.close()
            win.models_changed()
        self.run("Importing…", lambda: profiles.import_candidate(self.env, self.inventory["user"], entry, progress,
                                                                 expected_sha256=expected_sha256), done)

    def card(self, title, port, models, fixed, edit, backend="ollama", tools=None):
        card = column(8, css_classes=["card"])
        head = Gtk.Box(spacing=10)
        details = column(3, hexpand=True)
        details.append(label(title, "title"))
        target = "Ollama" if backend == "ollama" else "llama.cpp"
        details.append(label(f"{target}  ·  127.0.0.1:{port}" if port else "No local Ollama port configured", "mono"))
        head.append(details)
        if edit:
            head.append(button("Edit models" if tools is None else "Edit", edit))
        card.append(head)
        for tag, text in models.items():
            row = Gtk.Box(spacing=8)
            title = label(text, "title", hexpand=True, tooltip_text=tag)
            row.append(title)
            if tools is not None:
                row.append(Gtk.Label(label="Tools" if tag in tools else "Chat only", css_classes=["muted"]))
            if tag in fixed:
                row.append(label("Managed", "tag", valign=Gtk.Align.CENTER, tooltip_text="Configured outside the app"))
            card.append(row)
        self.body.append(card)

    def edit(self, key=None, *, local=False):
        user = self.inventory["user"]
        self.local, self.key_id = local, key
        host = user["hosts"].get(key, {})
        self.page("On-device models" if local else "Edit private server" if key else "Add a private server", SAVE_HINT)
        if not local:
            card = column(8, css_classes=["card"])
            fields = Gtk.Box(spacing=10)
            self.name = field(fields, "Server name", Gtk.Entry(text=host.get("label", ""), placeholder_text="Home server",
                                                               hexpand=True, width_chars=10))
            self.backend = field(fields, "Runtime", Gtk.DropDown.new_from_strings(["Ollama", "llama.cpp"]))
            self.backend.add_css_class("model-runtime")
            self.backend.set_selected(BACKENDS.index(host.get("backend", "ollama")))
            self.port = field(fields, "Local port", Gtk.Entry(text=str(host.get("port", 11436)), input_purpose=Gtk.InputPurpose.DIGITS,
                                                              width_chars=6, max_width_chars=6))
            card.append(fields)
            card.append(label("Start a trusted tunnel to your server first. WI uses the forwarded port on 127.0.0.1."))
            self.body.append(card)
        self.models = user["local"] if local else host.get("models", {})
        self.options = {}
        heading = Gtk.Box(spacing=8)
        heading.append(label("Chat models", "title", hexpand=True))
        self.find = button("List installed", self.discover)
        self.find.set_tooltip_text("Read model names from this endpoint without sending a chat or downloading anything")
        heading.append(self.find)
        self.body.append(heading)
        self.body.append(label("Select additional Ollama models already installed on this device. Managed models stay in the picker."
                               if local else "Tools are off by default. Enabling them lets the server request actions under your usual permissions and receive results."))
        manual = Gtk.Box(spacing=8)
        self.tag = Gtk.Entry(placeholder_text="Exact model tag or ID", hexpand=True, css_classes=["mono"])
        self.tag.connect("activate", lambda *_: self.add_tag())
        manual.append(self.tag)
        manual.append(button("Add", self.add_tag))
        self.body.append(manual)
        self.listing = column(6)
        self.body.append(self.listing)
        for tag, text in self.models.items():
            self.option(tag, active=True, alias=text, tools=tag in host.get("tool_models", ()))
        if not local:
            self.port.connect("changed", self.endpoint_changed)
            self.backend.connect("notify::selected", self.endpoint_changed)
        self.actions.append(button("Cancel", self.overview))
        if key:
            self.actions.append(button("Remove server…", self.confirm_remove, "flat"))
        self.actions.append(Gtk.Box(hexpand=True))
        self.save = button("Save", self.apply, "suggested-action")
        self.actions.append(self.save)
        (self.tag if local else self.name).grab_focus()

    def endpoint_changed(self, *_):
        # Never describe the old endpoint's discovered models as installed at a new one.
        for tag, (box, check, _, tools) in list(self.options.items()):
            if not check.get_active():
                self.listing.remove(box)
                del self.options[tag]
            else:
                tools.set_active(False)
        self.message("Review the selected models on the new endpoint. Tool access has been reset.")

    def endpoint(self):
        if self.local:
            return self.inventory["port"], "ollama"
        value = self.port.get_text().strip()
        port = int(value) if value.isascii() and value.isdigit() and len(value) <= 5 else None
        return port, BACKENDS[self.backend.get_selected()]

    def option(self, tag, *, active=False, alias="", tools=False):
        box = column(5, css_classes=["card"])
        check = Gtk.CheckButton(active=active, hexpand=True)
        check.set_child(label(tag, "mono"))
        box.append(check)
        details = Gtk.Box(spacing=8, visible=active)
        name = Gtk.Entry(text=alias if alias != profiles.default_label(tag) else "", placeholder_text="Menu label (optional)", hexpand=True)
        details.append(name)
        access = Gtk.Switch(active=tools, valign=Gtk.Align.CENTER)
        if not self.local:
            caption = Gtk.Label(label="Tools", css_classes=["title"])
            caption.set_mnemonic_widget(access)
            details.append(caption)
            details.append(access)

        def changed(widget):
            details.set_visible(widget.get_active())
            if not widget.get_active():
                access.set_active(False)

        check.connect("toggled", changed)
        box.append(details)
        self.listing.append(box)
        self.options[tag] = (box, check, name, access)

    def existing(self, tag):
        if self.endpoint()[1] == "ollama":
            tag = tag.lower().removesuffix(":latest")
            return next((k for k in self.options if k.lower().removesuffix(":latest") == tag), None)
        return tag if tag in self.options else None

    def managed(self, tag):
        return self.local and any(k.lower().removesuffix(":latest") == tag.lower().removesuffix(":latest")
                                  for k in (*self.inventory["managed"]["local"], *self.inventory.get("copies", ())))

    def add_tag(self):
        tag = self.tag.get_text().strip()
        if not profiles.valid_tag(tag):
            self.message("Enter the exact model tag or ID without a URL or cloud suffix.", True)
            return False
        if self.managed(tag):
            self.message("This model is already managed or is a context copy. Use the original model.", True)
            return False
        if duplicate := self.existing(tag):
            self.options[duplicate][1].set_active(True)
        else:
            self.option(tag, active=True)
        self.tag.set_text("")
        self.message()
        return True

    def discover(self):
        port, backend = self.endpoint()
        if not self.local and port and port == self.inventory["port"]:
            return self.message("Use a different port from the on-device model service.", True)

        def show_tags(tags):
            count = 0
            for tag in tags:
                if not self.managed(tag) and not self.existing(tag):
                    if len(self.options) >= 128:
                        return self.message("Showing the first 128 models. Enter a tag to add another.")
                    self.option(tag)
                    count += 1
            self.message("Select the models to add to the picker." if count else "No additional models found at this endpoint.")

        self.run("Checking installed models…", lambda: profiles.list_tags(port, backend), show_tags)

    def confirm_remove(self):
        self.page("Remove private server?", SAVE_HINT)
        name = self.inventory["user"]["hosts"][self.key_id]["label"]
        self.body.append(label(name, "title"))
        self.body.append(label("This removes the server from the model picker. Chats and model files stay. Chats using this server will need another model."))
        self.actions.append(button("Cancel", self.overview))
        self.actions.append(button("Remove server", lambda: self.apply(remove=True), "destructive-action"))

    def apply(self, remove=False):
        if self.working:
            return
        win = self.owner
        if win.jobs or win.running or win.remote_runs or win.switching or win.connecting:
            return self.message("Finish or stop active work before saving.", True)
        user = deepcopy(self.inventory["user"])
        if remove:
            del user["hosts"][self.key_id]
        else:
            if self.tag.get_text().strip() and not self.add_tag():
                return
            models = {tag: alias.get_text().strip() or profiles.default_label(tag)
                      for tag, (_, check, alias, _) in self.options.items() if check.get_active()}
            if self.local:
                user["local"] = models
            else:
                port, backend = self.endpoint()
                name = self.name.get_text().strip()
                if not name or not port or not models:
                    return self.message("Enter a server name and local port, then choose at least one model.", True)
                key = self.key_id or profiles.host_id(name, port)
                if not self.key_id and any(key in group["hosts"] for group in (self.inventory["managed"], user)):
                    return self.message("Choose a different server name.", True)
                tools = [tag for tag in models if self.options[tag][3].get_active()]
                user["hosts"][key] = {"label": name, "port": port, "models": models, "tool_models": tools}
                if backend != "ollama":
                    user["hosts"][key]["backend"] = backend

        def saved(_):
            self.saved = True
            self.close()
            win.models_changed()

        # An earlier save may have found the engine busy. Save again to apply the same settings.
        self.run("Saving models…", lambda: profiles.save(user, self.env, expected=self.inventory["user"]), saved)
