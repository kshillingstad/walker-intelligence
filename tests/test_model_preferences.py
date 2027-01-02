"""Exercise per-user model selection with temporary settings and synthetic inventories."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from wi import config, hosts, model_preferences as profiles
from wi.result import WiError


class Preferences(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / ".config" / "wi"
        self.root.mkdir(parents=True)
        self.managed = self.home / "machine.json"
        self.path = self.root / "models.json"
        self.env = {"HOME": str(self.home)}
        self.machine = {"engine_models": ["base:9b"], "engine_model_labels": {"base:9b": "Default"},
                        "ollama_port": 11434, "engine_hosts": {"office": {"port": 11436, "models": {"base": "Server"}}}}
        self.managed.write_text(json.dumps(self.machine))
        self.managed.chmod(0o444)
        (self.root / "config.json").symlink_to(self.managed)
        self.desktop = {"label": "My desktop", "port": 11437, "models": {"team/larger:20b": "Larger", "base:9b": "Base"},
                        "tool_models": ["team/larger:20b"]}
        self.extra = {"local": {"small:2b": "Travel"}, "hosts": {"home": self.desktop}}

    def test_save_preserves_defaults_managed_configuration_and_other_files(self):
        settings = self.root / "assistant.json"
        settings.write_text('{"approval":"ask"}')
        with patch.object(hosts, "_installed") as network:
            before = profiles.inventory(self.env)
            self.assertEqual(before["port"], 11434)
            self.assertEqual(before["managed"]["local"], {"base:9b": "Default"})
            self.assertEqual(before["user"], {"local": {}, "hosts": {}})
            self.assertFalse(self.path.exists())
            self.assertEqual(profiles.save(self.extra, self.env, expected=before["user"]), self.extra)
            self.assertEqual(profiles.inventory(self.env), {**before, "user": self.extra, "copies": ["base:9b-32k", "small:2b-32k"]})
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(self.path.read_text()), self.extra)
            cfg = config.load(self.env)
            self.assertEqual(cfg["engine_models"], ["base:9b", "small:2b"])
            self.assertEqual(cfg["user_models"], ["small:2b"])
            self.assertEqual(cfg["engine_model_labels"], {"base:9b": "Default", "small:2b": "Travel"})
            self.assertEqual(cfg["engine_hosts"]["home"], self.desktop)
            self.assertEqual(cfg["engine_hosts"]["office"]["tool_models"], [])
            self.assertTrue(all(not model["default"] for model in hosts.configured(cfg)))
            self.assertEqual(config.managed(self.env)["engine_models"], ["base:9b"])
            self.assertEqual(json.loads(self.managed.read_text()), self.machine)
            self.assertEqual(settings.read_text(), '{"approval":"ask"}')
            network.assert_not_called()

    def test_private_server_defaults_to_chat_only_even_with_no_local_models(self):
        self.env["WI_CONFIG"] = str(self.home / "empty")
        self.env["XDG_CONFIG_HOME"] = str(self.home / "alt")
        profiles.save({"hosts": {"lab": {"port": 12000, "models": {"a": "A"}}}}, self.env)
        self.assertTrue((self.home / "alt/wi/models.json").is_file())
        self.assertFalse(self.path.exists())
        cfg = config.load(self.env)
        self.assertFalse(cfg["engine_models"])
        self.assertFalse(hosts.configured(cfg)[0]["tools"])
        self.assertFalse(hosts.configured(cfg)[0]["default"])

    def test_removal_and_stale_edit_protection(self):
        initial = profiles.inventory(self.env)
        profiles.save(self.extra, self.env)
        with self.assertRaises(WiError) as error:
            profiles.save({}, self.env, expected=initial["user"])
        self.assertEqual(error.exception.code, "model_conflict")
        self.assertEqual(profiles.inventory(self.env)["user"], self.extra)
        profiles.save({}, self.env, expected=self.extra)
        self.assertEqual(profiles.inventory(self.env), initial)
        self.assertEqual(config.load(self.env)["engine_hosts"], initial["managed"]["hosts"])

    def test_managed_changes_preserve_machine_authority_and_allow_cleanup(self):
        profiles.save(self.extra, self.env)
        other = self.home / "next.json"
        other.write_text(json.dumps({**self.machine, "ollama_port": 11437}))
        self.env["WI_CONFIG"] = str(other)
        self.assertNotIn("home", config.load(self.env)["engine_hosts"])
        self.assertEqual(profiles.inventory(self.env)["user"], self.extra)
        self.assertIn("port", profiles.inventory(self.env)["warning"])
        profiles.save({"local": self.extra["local"]}, self.env, expected=self.extra)
        self.assertEqual(config.load(self.env)["user_models"], ["small:2b"])

    def test_conflicting_tags_names_ports_and_permissions(self):
        profiles.save(self.extra, self.env)
        bad = [{"local": {name: "Test"}} for name in ("BASE:9B", "base:9b-32k", "foo:cloud", "q:2b-CLOUD", "x-cloud:latest",
                                                      "m:LOCAL", "a b", "x@y", "http://example.org", "a" * 129, "team/../name")]
        bad.extend([{"local": {"a": "First", "A:latest": "Second"}}, {"local": {"a": "a\u202eone"}},
                    {"local": {"x": "a" * 81}}, {"hosts": {"office": self.desktop}}, {"hosts": {"local": self.desktop}},
                    {"hosts": {"a": self.desktop, "b": self.desktop}}, {"agent_allow": ["*"]}, {"hosts": {"unavailable": self.desktop}},
                    {"hosts": {"a": self.desktop, "b": {**self.desktop, "port": 11438}}}, {"hosts": {"a": {**self.desktop, "label": "Office"}}},
                    {"local": {f"tag{i}": "Tag" for i in range(33)}}, {"local": {"x": "X", "x-32k": "XX"}}])
        for edit in ({"label": "On this device"}, {"label": "LＯＣＡＬ"}, {"label": "a\nb"}, {"port": True}, {"port": "11437"},
                     {"port": 0}, {"port": 65536}, {"port": 11434}, {"port": 11436}, {"url": "https://example.org"},
                     {"backend": "cloud"}, {"tool_models": ["undeclared"]}, {"models": {"a:local": "A"}}, {"models": {}},
                     {"models": {"a": "A", "a:latest": "B"}}, {"models": {"a-cloud": "A"}}):
            bad.append({"hosts": {"test": {**self.desktop, "tool_models": [], **edit}}})
        for invalid in bad:
            with self.subTest(invalid=invalid), self.assertRaises(WiError):
                profiles.save(invalid, self.env)
        self.assertEqual(profiles.inventory(self.env)["user"], self.extra)

    def test_default_labels_fit_even_for_maximum_length_tags(self):
        self.assertEqual(profiles.default_label("qwen4:35b-a3b-q4_K_M"), "Qwen 4 35B A3B")
        self.assertEqual(profiles.default_label("qwen4:35b-a3b-q4_K_M-32k"), "Qwen 4 35B A3B · 32K")
        self.assertEqual(profiles.default_label("qwen4:35b-a3b-q8_0"), "qwen4:35b-a3b-q8_0")
        short = "a" * 80
        long = "a" * 119 + ":12b-Q4KM"
        self.assertEqual(profiles.default_label(short), short)
        self.assertEqual(profiles.default_label(long), "a" * 47 + "…" + long[-32:])
        self.assertTrue(config.host_label(profiles.default_label(long)))
        with self.assertRaises(WiError):
            profiles.validate({"local": {long: long}}, self.env)

    def test_llama_model_ids_are_exact(self):
        user = {"hosts": {"lab": {"backend": "llama.cpp", "port": 12000, "models": {"mini": "Mini", "mini:latest": "Latest"}}}}
        profiles.save(user, self.env)
        private = config.load(self.env)["engine_hosts"]["lab"]
        self.assertEqual(private["backend"], "llama.cpp")
        self.assertEqual(list(private["models"]), ["mini", "mini:latest"])
        self.assertEqual(private["tool_models"], [])

    def test_host_ids(self):
        self.assertEqual(profiles.host_id("Home server", 11437), "home-server")
        for name in ("local", "unavailable", "21 Computer", "电脑"):
            self.assertEqual(profiles.host_id(name, 11437), "server-11437")
        self.assertRegex(profiles.host_id("Desktop " * 20, 11437), r"^[a-z][a-z0-9-]{0,23}$")

    def test_unreadable_and_invalid_json_never_pollute_managed_config_or_get_overwritten(self):
        for data in ('[]', '{"local":{"a":"One","a":"Two"}}', 'not JSON', '[[' * 4000, ' ' * 65537, '{"local":{"a":"\x00"}}'):
            self.path.write_text(data)
            self.path.chmod(0o600)
            with self.assertRaises(WiError):
                profiles.inventory(self.env)
            with self.assertRaises(WiError):
                profiles.save({}, self.env)
            self.assertEqual(self.path.read_text(), data)
            self.assertEqual(config.load(self.env)["engine_models"], ["base:9b"])

    def test_no_symlinks_hardlinks_special_or_shared_files(self):
        unrelated = self.home / "unrelated"
        unrelated.write_text(json.dumps(self.extra))
        unrelated.chmod(0o600)
        for create in (lambda: self.path.symlink_to(unrelated), lambda: os.link(unrelated, self.path),
                       lambda: os.mkfifo(self.path), lambda: self.path.touch(mode=0o644)):
            create()
            if self.path.is_file() and not self.path.is_symlink() and self.path.stat().st_nlink == 1:
                self.path.chmod(0o644)
            with self.assertRaises(WiError):
                profiles.save({}, self.env)
            self.assertEqual(config.load(self.env)["user_models"], [])
            self.assertEqual(json.loads(unrelated.read_text()), self.extra)
            self.path.unlink()
        (self.home / "link").symlink_to(self.root.parent)
        with self.assertRaises(WiError):
            profiles.save(self.extra, {**self.env, "XDG_CONFIG_HOME": str(self.home / "link")})
        self.assertFalse(self.path.exists())

    def test_file_replacement_is_atomic_even_on_failure(self):
        profiles.save(self.extra, self.env)
        before = set(self.root.iterdir())
        with patch.object(profiles.os, "replace", side_effect=OSError), self.assertRaises(WiError):
            profiles.save({}, self.env)
        self.assertEqual(profiles.inventory(self.env)["user"], self.extra)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_discovery_filters_unsafe_names_and_checks_connection_only_on_request(self):
        with patch.object(hosts, "_installed", return_value={"team/medium:8b", "alpha", "demo:cloud", "../x", "a:local"}) as read:
            self.assertEqual(profiles.list_tags(11437, "llama.cpp"), ["alpha", "team/medium:8b"])
            read.assert_called_once_with(11437, "llama.cpp")
            read.return_value = None
            with self.assertRaises(WiError):
                profiles.list_tags(11436)
            for pair in ((None, "ollama"), ("11435", "ollama"), (11435, "cloud")):
                with self.assertRaises(WiError):
                    profiles.list_tags(*pair)
            self.assertEqual(read.call_count, 2)
