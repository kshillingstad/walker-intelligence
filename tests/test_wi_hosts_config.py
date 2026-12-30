"""Private model hosts are opt-in and unambiguous. Configuration never opens a connection."""
import json
from pathlib import Path
import tempfile
import unittest

from wi import config


class HostConfig(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.json"
        self.host = {"port": 11436, "models": {"gemma3:12b-it-q4_K_M": "Gemma 3 · 12B", "team/model:9b": "Team model"}}

    def load(self, hosts=None, **env):
        data = {"ollama_port": 11434, "engine_models": ["local:2b"]}
        if hosts is not None:
            data["engine_hosts"] = hosts
        self.path.write_text(json.dumps(data))
        return config.load({"WI_CONFIG": str(self.path), **env})

    def test_private_choices_leave_local_list_unchanged(self):
        self.assertEqual(self.load()["engine_hosts"], {})
        cfg = self.load({"home": self.host, "other-2": {**self.host, "port": 11437, "label": "Studio", "tool_models": ["team/model:9b"]}})
        self.assertEqual(cfg["engine_models"], ["local:2b"])
        self.assertEqual(cfg["engine_hosts"]["home"], {**self.host, "label": "home", "tool_models": []})
        self.assertEqual(cfg["engine_hosts"]["other-2"]["label"], "Studio")
        self.assertEqual(cfg["engine_hosts"]["other-2"]["tool_models"], ["team/model:9b"])

    def test_two_services_on_one_host_keep_distinct_model_ids(self):
        ollama = {**self.host, "label": "Home", "backend": "ollama"}
        llama = {"label": "Home", "backend": "llama.cpp", "port": 11437,
                 "models": {"inkling-2-mini": "Mini", "inkling-2-mini:latest": "Current"}, "tool_models": ["inkling-2-mini"]}
        hosts = self.load({"home": ollama, "home-cpp": llama})["engine_hosts"]
        self.assertEqual(hosts["home"], {**self.host, "label": "Home", "tool_models": []})
        self.assertEqual(hosts["home-cpp"], llama)
        self.assertEqual(self.load({"a": ollama, "b": {**llama, "port": ollama["port"]}})["engine_hosts"], {})

    def test_ports_must_be_distinct(self):
        for port in (True, 0, 1023, 11434, 65536, "11436", []):
            with self.subTest(port=port):
                self.assertEqual(self.load({"home": {**self.host, "port": port}})["engine_hosts"], {})
        self.assertEqual(self.load({"a": self.host, "b": self.host})["engine_hosts"], {})
        self.assertEqual(self.load({"a": self.host}, WI_OLLAMA_PORT="11436")["engine_hosts"], {})

    def test_identifiers_and_host_count(self):
        for key in ("local", "Home", "a\nb", "1house", "a" * 25, "http://example.org"):
            with self.subTest(key=key):
                self.assertEqual(self.load({key: self.host})["engine_hosts"], {})
        hosts = {f"home-{n}": {**self.host, "port": 12000 + n} for n in range(9)}
        self.assertEqual(self.load(hosts)["engine_hosts"], {})
        hosts.pop("home-8")
        self.assertEqual(len(self.load(hosts)["engine_hosts"]), 8)

    def test_unsafe_or_malformed_entries_are_omitted(self):
        invalid = [
            {"backend": "openai"}, {"backend": "llama"}, {"backend": None}, {"backend": {}},
            {"url": "https://example.org"}, {"models": {}}, {"models": []}, {"models": {"valid": "First\nSecond"}},
            {"models": {"team/demo": "One", "team/demo:latest": "Two"}, "tool_models": ["team/demo"]},
            {"label": ""}, {"label": " A"}, {"label": "Host\nname"}, {"label": "A" * 81}, {"label": 12},
            {"tool_models": ["noconfig"]}, {"tool_models": [{}]}, {"tool_models": "team/model:9b"},
        ]
        for tag in ("gpt-oss:20b-cloud", "m:cloud", "m:ClOuD-v2", "gpt-oss:20b:cloud", "https://example.org",
                    "m@host", "model:bad name", "team/../model", "model:", "m:local"):
            invalid.append({"models": {tag: "Some model"}})
        for bad in invalid:
            with self.subTest(bad=bad):
                hosts = {"home": self.host, "bad": {**self.host, "port": 11437, **bad}}
                self.assertEqual(list(self.load(hosts)["engine_hosts"]), ["home"])
