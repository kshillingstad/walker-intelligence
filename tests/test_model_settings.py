"""Exercise the real model preferences file in a disposable home with a synthetic server inventory."""
import json
import os
from pathlib import Path
import struct
from types import SimpleNamespace
import tempfile
import unittest
from unittest import mock

from wi import config, model_preferences as profiles
from wi.result import WiError


@unittest.skipUnless(os.environ.get("WI_ASSISTANT_SELFTEST") and os.environ.get("DISPLAY"), "requires the assistant's GTK test display")
class ModelSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from panel import model_settings
        cls.ui = model_settings

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.env = {"HOME": home}
        self.declared = config.path(self.env)
        self.declared.parent.mkdir(mode=0o700, parents=True)
        self.declared.write_text(json.dumps({
            "ollama_port": 11434, "engine_models": ["base"], "engine_model_labels": {"base": "Baseline"},
            "engine_hosts": {"fixed": {"label": "Managed", "port": 11500, "models": {"x": "X"}}},
        }))
        self.settings = self.declared.with_name("models.json")
        self.win = SimpleNamespace(win=self.ui.Gtk.Window(), app=SimpleNamespace(fake=False, testing=False),
                                   backend=mock.Mock(spec=self.ui.model.Engine, env=self.env),
                                   say=mock.Mock(), work=self.immediate, visibility_changed=mock.Mock(), jobs=[], running=set(),
                                   remote_runs={}, switching=False, connecting=False, models_changed=mock.Mock(),
                                   library_changed=mock.Mock())
        self.addCleanup(self.win.win.destroy)
        self.listed = self.enterContext(mock.patch.object(profiles, "list_tags", return_value=["base:latest", "extra:9b"]))

    @staticmethod
    def immediate(task, done):
        try:
            result = task()
        except WiError as exc:
            done(None, exc)
        else:
            done(result, None)

    def open(self, candidate=None):
        dialog = self.ui.show(self.win, candidate)
        self.addCleanup(dialog.destroy)
        return dialog

    def add_server(self):
        dialog = self.open()
        dialog.add_server.emit("clicked")
        dialog.name.set_text("Home server")
        dialog.tag.set_text("extra:9b")
        dialog.tag.emit("activate")
        return dialog

    def test_demo_skips_user_settings(self):
        for fake, testing in [(True, False), (False, True)]:
            self.win.app.fake, self.win.app.testing = fake, testing
            self.assertIsNone(self.ui.show(self.win))
        self.listed.assert_not_called()
        self.assertFalse(self.settings.exists())

    def test_folder_updates_open_image_picker_and_can_be_removed(self):
        from panel.assistant_view import Window

        root = Path(self.env["HOME"]) / "Model folder"
        folder = root / "image"
        folder.mkdir(parents=True)
        declared = json.loads(self.declared.read_text())
        declared.update(image_runner="/example/sd-cli", image_runner_presets={"fast": ["-m", "/managed.gguf"]})
        self.declared.write_text(json.dumps(declared))
        profiles.save({"local": {"other": "Other"}}, self.env)

        # Use the real drop-down and rescan callback without connecting to any model service.
        picker = Window.__new__(Window)
        picker.work, picker.backend = self.immediate, self.win.backend
        picker.backend.presets.side_effect = lambda: self.ui.model.Engine.presets(picker.backend)
        picker.controls, picker.load_models, picker.strength = mock.Mock(), mock.Mock(), mock.Mock()
        picker.preset_menu = self.ui.Gtk.DropDown()
        picker.image_mode = picker.settings_loaded = True
        picker.closed, picker.chips = False, []
        picker.library_watches, picker.library_timeout, picker.preset_load = {}, 0, 0
        picker.presets, picker.preset = {}, "fast"
        picker.explicit_preset, picker.missing_preset = False, None
        self.addCleanup(picker.watch_library, ())
        self.win.library_changed.side_effect = picker.library_changed

        dialog = self.open()
        dialog.folder_button.emit("clicked")
        dialog.path.set_text(str(root))
        dialog.actions.get_last_child().emit("clicked")
        self.assertEqual(config.load(self.env)["model_library"], str(root))
        self.assertIn(str(folder), picker.library_watches)
        self.assertEqual(picker.presets["names"], ["fast"])
        model_file = folder / "schnell-aio-q6_K.gguf"
        model_file.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 1, 0) + bytes(64))
        with mock.patch.object(self.ui.GLib, "timeout_add", return_value=1) as timer:
            picker.library_event(None, mock.Mock(get_basename=lambda: model_file.name), None, None)
            timer.call_args.args[1]()
        self.assertEqual(picker.preset_menu.get_model().get_string(1), "FLUX.1 Schnell · Q6_K")
        self.assertEqual(picker.preset, "fast")
        selected = picker.presets["names"][1]
        picker.explicit_preset, picker.preset = True, selected
        dialog.actions.get_first_child().get_next_sibling().emit("clicked")  # Remove folder
        self.assertFalse(picker.library_watches)
        self.assertEqual(picker.presets["names"], ["fast"])
        self.assertIsNone(picker.preset)
        self.assertEqual(picker.missing_preset, selected)
        self.assertEqual(profiles.inventory(self.env)["user"], {"local": {"other": "Other"}, "hosts": {}})
        self.assertTrue(model_file.is_file())
        self.win.models_changed.assert_not_called()
        self.listed.assert_not_called()

    def test_folder_requires_a_real_location(self):
        dialog = self.open()
        dialog.folder_button.emit("clicked")
        alias = Path(self.env["HOME"]) / "alias"
        alias.symlink_to(self.declared.parent)
        for path in ("/", "relative", str(alias), str(alias.parent / "missing")):
            dialog.path.set_text(path)
            dialog.actions.get_last_child().emit("clicked")
            self.assertTrue(dialog.note.has_css_class("error"))
        self.win.library_changed.assert_not_called()
        self.assertFalse(self.settings.exists())

    def download(self):
        """Open the download form against a synthetic Hub and a disposable model library."""
        from wi import model_url
        self.library = Path(self.env["HOME"]) / "library"
        self.library.mkdir()
        profiles.save({"library": str(self.library)}, self.env)
        self.pins = [dict(repo="test/sample", revision="c" * 40, file=name, sha256="f" * 64, size=10**9)
                     for name in ("chat.gguf", "styles/ink.safetensors")]
        self.inspect = self.enterContext(mock.patch.object(model_url, "inspect_url", return_value=self.pins))
        self.pull = self.enterContext(mock.patch.object(model_url, "download"))
        dialog = self.open()
        dialog.download_button.emit("clicked")
        page = dialog.download_page
        page.url.set_text("https://huggingface.co/test/sample")
        self.inspect.assert_not_called()
        return dialog, page

    def test_hub_inspection_and_download_are_separate_and_cache_first(self):
        dialog, page = self.download()
        page.target.set_selected(1)
        self.assertFalse(page.inspect_button.get_sensitive())
        page.url.emit("activate")
        self.inspect.assert_not_called()
        page.target.set_selected(0)
        page.inspect_button.emit("clicked")
        self.inspect.assert_called_once_with(page.url.get_text(), self.env)
        self.pull.assert_not_called()
        self.assertFalse(page.download_button.get_sensitive())
        page.kind.set_selected(1)
        page.name.set_text("../outside.gguf")
        self.assertFalse(page.download_button.get_sensitive())
        page.upstream.set_active(True)
        page.file_picker.set_selected(1)
        self.assertFalse(page.upstream.get_active())
        page.kind.set_selected(1)
        self.assertFalse(page.download_button.get_sensitive())  # Chat requires GGUF.
        page.kind.set_selected(4)
        self.assertTrue(page.styles.get_visible())
        self.assertFalse(page.download_button.get_sensitive())
        page.family.set_selected(1)
        page.trigger.set_text("ink drawing")
        self.pull.return_value = {"file": "ink.safetensors", "path": "/example/ink.safetensors"}
        page.download_button.emit("clicked")
        self.pull.assert_called_once_with(self.pins[1], "lora", expected=page.cfg, allow_upstream=False, name="ink.safetensors",
                                          family=page.family.get_selected_item().get_string(),
                                          metadata={"trigger": "ink drawing"}, env=self.env)
        self.win.library_changed.assert_called_once()
        self.assertIn("ink.safetensors", dialog.note.get_text())

    def test_downloaded_gguf_needs_a_second_action_before_import(self):
        dialog, page = self.download()
        path = self.library / "llm" / "chat.gguf"
        file = {"name": "wi-file-abc", "label": "Chat", "path": str(path), "size": 100}
        self.pull.return_value = {"file": path.name, "path": str(path)}
        with mock.patch.object(profiles, "candidates", return_value=([file], [])), mock.patch.object(profiles, "import_candidate") as register:
            page.inspect_button.emit("clicked")
            page.kind.set_selected(1)
            page.upstream.set_active(True)
            page.download_button.emit("clicked")
            self.assertIs(self.pull.call_args.kwargs["allow_upstream"], True)
            register.assert_not_called()
            self.assertEqual(dialog.title_label.get_text(), "Import into Ollama?")
            dialog.import_button.emit("clicked")
            register.assert_called_once()
            self.assertEqual(register.call_args.kwargs["expected_sha256"], self.pins[0]["sha256"])

    def test_hub_file_replaced_before_import_never_reaches_ollama(self):
        dialog, page = self.download()
        path = self.library / "llm" / "chat.gguf"
        path.parent.mkdir()
        key = b"general.architecture"
        header = struct.pack("<4sIQQQ", b"GGUF", 3, 1, 1, len(key)) + key + struct.pack("<IQ", 8, 5) + b"llama"
        path.write_bytes(header + bytes(100_000))
        self.pull.return_value = {"file": path.name, "path": str(path)}
        with mock.patch("wi.gguf_library._request") as ollama:
            page.inspect_button.emit("clicked")
            page.kind.set_selected(1)
            page.download_button.emit("clicked")
            dialog.import_button.emit("clicked")
            self.assertIn("approved download", dialog.note.get_text())
            ollama.assert_not_called()
        self.win.models_changed.assert_not_called()

    def test_hub_back_and_retry_keep_the_form_but_never_the_old_pin(self):
        dialog, page = self.download()
        page.inspect_button.emit("clicked")
        dialog.actions.get_first_child().emit("clicked")
        self.assertEqual(page.url.get_text(), "https://huggingface.co/test/sample")
        page.url.set_text("https://huggingface.co/test/missing")
        self.inspect.side_effect = WiError("hub_invalid", "No files.")
        page.inspect_button.emit("clicked")
        self.assertEqual(dialog.note.get_text(), "No files.")
        self.pull.assert_not_called()

    def test_server_download_requires_its_own_installer_and_never_falls_back(self):
        with mock.patch("wi.model_install.targets", return_value={"fixed": "private-ssh"}) as targets, \
                mock.patch("wi.model_install.install") as install:
            dialog, page = self.download()
            page.target.set_selected(1)
            self.assertIn("private-ssh", page.location.get_text())
            page.inspect_button.emit("clicked")
            page.kind.set_selected(1)
            self.assertTrue(page.import_gguf.get_visible())
            self.assertFalse(page.import_gguf.get_active())
            targets.return_value = {}
            page.download_button.emit("clicked")
            self.assertTrue(dialog.note.has_css_class("error"))
            install.assert_not_called()
            targets.return_value = {"fixed": "private-ssh"}
            install.return_value = {"file": "chat.gguf", "tag": "chat:1", "advertised": False}
            page.import_gguf.set_active(True)
            page.download_button.emit("clicked")
            self.assertEqual(install.call_args.args[1], "fixed")
            self.assertTrue(install.call_args.kwargs["import_gguf"])
            self.assertIn("chat:1", dialog.note.get_text())
            self.pull.assert_not_called()

    def test_chat_file_requires_explicit_confirmation_from_folder_and_picker(self):
        root = Path(self.env["HOME"]) / "library"
        (root / "llm").mkdir(parents=True)
        path = root / "llm" / "Sample.gguf"
        key = b"general.architecture"
        header = struct.pack("<4sIQQQ", b"GGUF", 3, 1, 1, len(key)) + key + struct.pack("<IQ", 8, 5) + b"llama"
        path.write_bytes(header + bytes(100_000))
        profiles.save({"library": str(root)}, self.env)
        with mock.patch("wi.gguf_library.import_file") as register:
            entry, = self.ui.model.Engine.model_files(self.win.backend)
            dialog = self.open()
            dialog.folder_button.emit("clicked")
            dialog.body.get_last_child().get_last_child().emit("clicked")  # Import…
            self.assertEqual(dialog.title_label.get_text(), "Import into Ollama?")
            dialog.actions.get_first_child().emit("clicked")  # Cancel
            register.assert_not_called()
            self.assertEqual(config.load(self.env)["engine_models"], ["base"])
            dialog = self.open(entry)
            self.win.running.add("ses_busy")
            dialog.import_button.emit("clicked")
            self.assertTrue(dialog.note.has_css_class("error"))
            self.win.running.clear()
            register.assert_not_called()
            dialog.import_button.emit("clicked")
            register.assert_called_once_with(root, entry["name"], 11434, progress=mock.ANY, expected_sha256=None)
            self.assertEqual(self.ui.model.Engine.model_files(self.win.backend), [])
            self.assertEqual(config.load(self.env)["engine_models"], ["base", entry["name"]])
            self.assertTrue(path.is_file())
            self.win.models_changed.assert_called_once()

    def test_local_inventory_is_explicit_and_does_not_duplicate_managed_models(self):
        original = self.declared.read_bytes()
        d = self.open()
        self.assertIs(self.ui.show(self.win), d)
        d.edit(local=True)
        self.listed.assert_not_called()
        d.find.emit("clicked")
        self.listed.assert_called_once_with(11434, "ollama")
        self.assertEqual(list(d.options), ["extra:9b"])
        _, choose, label, _ = d.options["extra:9b"]
        self.assertFalse(choose.get_active())
        choose.set_active(True)
        label.set_text("Extra")
        d.save.emit("clicked")
        self.assertIsNone(self.win.model_dialog)
        self.win.models_changed.assert_called_once()
        self.assertEqual(config.load(self.env)["engine_models"], ["base", "extra:9b"])
        self.assertEqual(profiles.inventory(self.env)["user"]["local"], {"extra:9b": "Extra"})
        self.assertEqual(self.declared.read_bytes(), original)
        d = self.open()
        d.edit(local=True)
        d.options["extra:9b"][1].set_active(False)
        d.save.emit("clicked")
        self.assertEqual(config.load(self.env)["engine_models"], ["base"])

    def test_optional_label_for_a_long_server_tag(self):
        tag = "example:" + "qa-" * 24 + "small"
        d = self.add_server()
        d.tag.set_text(tag)
        d.save.emit("clicked")
        self.assertEqual(config.load(self.env)["engine_hosts"]["home-server"]["models"][tag], profiles.default_label(tag))
        d = self.open()
        d.edit("home-server")
        alias = d.options[tag][2]
        self.assertEqual(alias.get_text(), "")
        alias.set_text("My model")
        d.save.emit("clicked")
        self.assertEqual(config.load(self.env)["engine_hosts"]["home-server"]["models"][tag], "My model")

    def test_private_profile_and_tool_access_survive_reopen(self):
        d = self.add_server()
        _, check, alias, tools = d.options["extra:9b"]
        self.assertTrue(check.get_active())
        self.assertFalse(tools.get_active())
        tools.set_active(True)
        alias.set_text("Extra")
        d.tag.set_text("second:2b")
        d.save.emit("clicked")
        self.listed.assert_not_called()
        self.assertEqual(profiles.inventory(self.env)["user"]["hosts"]["home-server"],
                         {"label": "Home server", "port": 11436, "models": {"extra:9b": "Extra", "second:2b": "second:2b"},
                          "tool_models": ["extra:9b"]})
        d = self.open()
        d.edit("home-server")
        d.find.emit("clicked")
        self.listed.assert_called_once_with(11436, "ollama")
        self.assertTrue(d.options["extra:9b"][3].get_active())
        d.port.set_text("11437")
        self.assertFalse(d.options["extra:9b"][3].get_active())
        self.assertNotIn("base:latest", d.options)
        d.name.set_text("Private server")
        d.backend.set_selected(1)
        d.save.emit("clicked")
        entry = config.load(self.env)["engine_hosts"]["home-server"]
        self.assertEqual((entry["backend"], entry["label"], entry["port"], entry["tool_models"]),
                         ("llama.cpp", "Private server", 11437, []))

    def test_errors_leave_form_and_allow_offline_setup(self):
        d = self.add_server()
        d.port.set_text("11434")
        d.find.emit("clicked")
        self.listed.assert_not_called()
        d.save.emit("clicked")
        self.assertTrue(d.note.has_css_class("error"))
        self.assertFalse(self.settings.exists())
        d.port.set_text("11436")
        self.listed.side_effect = WiError("offline", "Host offline.")
        d.find.emit("clicked")
        self.assertIn("offline", d.note.get_text())
        d.tag.set_text("bad:cloud")
        d.save.emit("clicked")
        self.assertTrue(d.note.has_css_class("error"))
        self.assertFalse(self.settings.exists())
        d.tag.set_text("")
        d.save.emit("clicked")
        self.win.models_changed.assert_called_once()

    def test_confirmation_only_removes_selected_profile(self):
        d = self.add_server()
        d.save.emit("clicked")
        d = self.open()
        d.edit("home-server")
        d.confirm_remove()
        d.actions.get_first_child().emit("clicked")
        self.assertIn("home-server", config.load(self.env)["engine_hosts"])
        d.edit("home-server")
        d.confirm_remove()
        d.actions.get_last_child().emit("clicked")
        self.assertEqual(list(config.load(self.env)["engine_hosts"]), ["fixed"])

    def test_busy_or_stale_save_is_blocked(self):
        d = self.add_server()
        self.win.running.add("ses_busy")
        d.save.emit("clicked")
        self.assertIn("active work", d.note.get_text())
        self.assertFalse(self.settings.exists())
        self.win.running.clear()
        profiles.save({"local": {"other": "Other"}}, self.env)
        d.save.emit("clicked")
        self.assertIn("changed", d.note.get_text())
        self.assertEqual(profiles.inventory(self.env)["user"], {"local": {"other": "Other"}, "hosts": {}})
        self.win.models_changed.assert_not_called()

    def test_do_not_discard_changes_while_save_runs(self):
        d = self.add_server()
        self.win.work = mock.Mock()
        d.save.emit("clicked")
        d.close()
        self.assertIs(self.win.model_dialog, d)
        self.win.models_changed.assert_not_called()
        task, done = self.win.work.call_args.args
        done(task(), None)
        self.assertIsNone(self.win.model_dialog)
        self.win.models_changed.assert_called_once()

    def test_save_again_retries_a_reload_without_changing_servers(self):
        self.add_server().save.emit("clicked")
        before = self.settings.read_bytes()
        d = self.open()
        d.edit("home-server")
        d.save.emit("clicked")
        self.assertEqual(self.win.models_changed.call_count, 2)
        self.assertEqual(self.settings.read_bytes(), before)
        self.listed.assert_not_called()

    def test_discovery_filters_context_copies_and_aliases(self):
        d = self.open()
        d.edit(local=True)
        self.listed.return_value = [*d.inventory["copies"], "base:latest", "BASE", "extra:latest", "extra"]
        d.find.emit("clicked")
        self.assertEqual(list(d.options), ["extra:latest"])
        d.tag.set_text("extra")
        d.tag.emit("activate")
        self.assertTrue(d.options["extra:latest"][1].get_active())
        d.close()
        self.assertFalse(self.settings.exists())
