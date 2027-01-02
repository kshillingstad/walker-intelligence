"""Review a pinned public model before a single explicit cache or SSH transfer."""
from pathlib import Path

from gi.repository import Gtk

from panel.assistant_view import fit_dropdown
from panel.model_settings import button, field
from panel.privacy_controls import column, label
from wi import config, lora, model_install, model_preferences, model_url
from wi.result import WiError


KINDS = {"llm": "Chat · GGUF", "image": "Image model", "shared": "Image encoder or VAE",
         "lora": "Style · LoRA", "3d": "3D · storage only"}


def picker(names):
    widget = Gtk.DropDown.new_from_strings(names)
    widget.set_hexpand(True)
    widget.set_enable_search(len(names) > 6)
    fit_dropdown(widget)
    return widget


class Download:
    def __init__(self, dialog, cfg):
        self.dialog, self.cfg = dialog, cfg
        self.hosts = cfg["engine_hosts"]
        self.installers = model_install.targets(cfg)
        self.target = picker(["On this device", *(h["label"] for h in self.hosts.values())])
        self.target.connect("notify::selected", self.destination)
        self.url = Gtk.Entry(placeholder_text="https://huggingface.co/owner/model", hexpand=True,
                             input_purpose=Gtk.InputPurpose.URL)
        self.url.connect("activate", lambda *_: self.inspect())

    def start(self):
        d = self.dialog
        d.page("Add from Hugging Face")
        field(d.body, "Destination", self.target)
        self.location = label("")
        d.body.append(self.location)
        field(d.body, "Public model or file URL", self.url)
        d.body.append(label("Inspect sends the repository and revision to huggingface.co to look up file details. "
                            "Use a public link without credentials. You choose what to download next."))
        d.actions.append(button("Back", d.overview))
        d.actions.append(Gtk.Box(hexpand=True))
        self.inspect_button = button("Inspect", self.inspect, "suggested-action")
        d.actions.append(self.inspect_button)
        self.destination()
        self.url.grab_focus()

    def destination(self, *_):
        index = self.target.get_selected()
        self.host = list(self.hosts)[index - 1] if index else None
        if self.host:
            alias = self.installers.get(self.host)
            self.location.set_text(f"Install on the server over SSH using {alias}." if alias else
                                   "This server is for chat only. Its administrator must enable a separate model installer.")
            ready = bool(alias)
        else:
            folder = self.cfg["model_library"]
            cache = self.cfg["model_cache"].get("hf_host")
            detail = f"Cache on {cache}" if cache else "Local cache"
            self.location.set_text(f"{detail}  ·  {folder}" if folder else "Choose a model folder in Models and servers first.")
            ready = bool(folder)
        self.inspect_button.set_sensitive(ready)
        self.dialog.message()

    def inspect(self):
        if not self.inspect_button.get_sensitive():
            return
        url = self.url.get_text().strip()
        self.dialog.run("Looking up public files…", lambda: model_url.inspect_url(url, self.dialog.env), self.review)

    def review(self, pins):
        d = self.dialog
        d.page("Review download")
        self.pins, self.selected = pins, None
        self.file_picker = field(d.body, "File", picker([p["file"] for p in pins]))
        self.details = label("", "mono", selectable=True)
        d.body.append(self.details)
        row = Gtk.Box(spacing=10)
        self.kind = field(row, "Use as", picker(["Choose a type", *KINDS.values()]))
        self.name = field(row, "Save as", Gtk.Entry(hexpand=True, width_chars=15, height_request=46))
        d.body.append(row)
        self.styles = column(4)
        self.family = field(self.styles, "Trained for", picker(["Choose a base model", *sorted(lora.FAMILIES)]))
        self.trigger = Gtk.Entry(placeholder_text="Activation words (optional)", visible=not self.host)
        self.styles.append(self.trigger)
        d.body.append(self.styles)
        self.import_gguf = Gtk.CheckButton(label="Also import a copy into the server’s Ollama library")
        d.body.append(self.import_gguf)
        card = column(6, css_classes=["card"])
        card.append(label(self.target.get_selected_item().get_string(), "title"))
        card.append(label(self.location.get_text()))
        self.upstream = Gtk.CheckButton(label="Allow Hugging Face download if missing from cache")
        card.append(self.upstream)
        card.append(label("Only install trusted weights. Check the model’s license before use."))
        d.body.append(card)
        d.actions.append(button("Back", self.start))
        d.actions.append(Gtk.Box(hexpand=True))
        self.download_button = button("Download to server" if self.host else "Download", self.download, "suggested-action")
        d.actions.append(self.download_button)
        self.file_picker.connect("notify::selected", self.file_changed)
        self.kind.connect("notify::selected", self.kind_changed)
        self.family.connect("notify::selected", self.check)
        self.name.connect("changed", self.check)
        self.file_changed()

    def file_changed(self, *_):
        self.pin = pin = self.pins[self.file_picker.get_selected()]
        size = f"{pin['size'] / 1e9:,.2f} GB" if pin["size"] >= 1e9 else f"{pin['size'] / 1e6:,.1f} MB"
        self.details.set_text(f"{pin['repo']}  ·  {pin['revision'][:12]}  ·  {size}")
        self.details.set_tooltip_text(f"{pin['size']:,} bytes\n{pin['revision']}\nSHA-256  {pin['sha256']}")
        self.name.set_text(Path(pin["file"]).name)
        self.upstream.set_active(False)
        self.kind.set_selected(0)
        self.kind_changed()

    def kind_changed(self, *_):
        self.selected = (None, *KINDS)[self.kind.get_selected()]
        self.styles.set_visible(self.selected == "lora")
        self.family.set_selected(0)
        self.trigger.set_text("")
        self.import_gguf.set_active(False)
        self.import_gguf.set_visible(bool(self.host and self.selected == "llm"
                                          and self.hosts[self.host].get("backend", "ollama") == "ollama"))
        self.check()

    def check(self, *_):
        kind = self.selected
        enabled = bool(kind and self.name.get_text().strip() and (kind != "lora" or self.family.get_selected()))
        self.dialog.message()
        if enabled:
            try:
                model_url.transfer_item(self.pin, kind, self.name.get_text().strip())
            except WiError as error:
                enabled = False
                self.dialog.message(error.message, True)
        self.download_button.set_sensitive(enabled)

    def download(self):
        if not self.download_button.get_sensitive():
            return
        d, host, kind, pin = self.dialog, self.host, self.selected, self.pin
        name = self.name.get_text().strip()
        family = self.family.get_selected_item().get_string() if kind == "lora" else None
        trigger = self.trigger.get_text().strip()
        upstream, register = self.upstream.get_active(), self.import_gguf.get_active()

        def transfer():
            if host:
                cfg = config.load(d.env)
                config.refuse_if_paused(cfg)
                if (cfg["engine_hosts"].get(host) != self.hosts[host]
                        or model_install.targets(cfg).get(host) != self.installers[host]):
                    raise WiError("model_conflict", "The server changed. Reopen model settings.")
                item = model_url.transfer_item(pin, kind, name)
                return model_install.install(cfg, host, item, allow_upstream=upstream, family=family, import_gguf=register), None
            result = model_url.download(pin, kind, expected=self.cfg, allow_upstream=upstream, name=name, family=family,
                                        metadata={"trigger": trigger} if trigger else None, env=d.env)
            files = model_preferences.candidates(d.env)[0] if kind == "llm" else []
            return result, next((f for f in files if f["path"] == result["path"]), None)

        def saved(outcome):
            result, candidate = outcome
            if not host:
                d.owner.library_changed()
                if candidate:
                    return d.confirm_import(candidate, expected_sha256=pin["sha256"])
            d.overview()
            text = f"Saved {result['file']} on {self.hosts[host]['label']}." if host else f"Saved {result['file']} in your model folder."
            if result.get("tag"):
                text += f" Imported as {result['tag']}."
                if not result.get("advertised"):
                    text += " The server must allow this model before it can be selected."
                elif host in d.inventory["managed"]["hosts"]:
                    text += " Add this tag to the managed server’s model list."
                else:
                    text += " Select it in Edit → List installed."
            elif kind == "llm" and not host:
                text += " No new chat model was found to import. Check Model folder for details."
            d.message(text)

        d.run("Downloading and verifying the model…", transfer, saved)
