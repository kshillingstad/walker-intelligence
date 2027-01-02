"""Exercise both ends with a synthetic Hub and an in-process stand-in for SSH."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from wi import config, gguf_library, model_install as install, model_pull
from wi.commands import models
from wi.result import WiError
from tests.test_gguf_library import gguf


class Install(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library, self.cache = root / "library", root / "cache"
        self.library.mkdir()
        self.cache.mkdir()
        payload = gguf() + bytes(100000)
        self.item = ("llm", "test.gguf", "example/base", "a" * 40, "v/test.gguf", hashlib.sha256(payload).hexdigest(), len(payload))
        self.policy = {"library": str(self.library), "repositories": ["example/base"]}
        self.server = {"model_receiver": self.policy, "model_cache": {"hf_root": str(self.cache)}, "ollama_port": 11434}
        self.client = {"model_installers": {"home": {"ssh_host": "home-install", "port": 11436}},
                       "engine_hosts": {"home": {"label": "Home", "port": 11436, "models": {"base": "Base"}}}}
        seed = root / "seed"
        (seed / "llm").mkdir(parents=True)
        (seed / "llm/test.gguf").write_bytes(payload)
        model_pull.transfer({**self.server, "model_library": str(seed)}, self.item, mode="seed")
        self.ssh = self.enterContext(patch.object(subprocess, "run", side_effect=self.remote))
        self.network = self.enterContext(patch.object(gguf_library, "HTTPConnection", side_effect=AssertionError))
        self.probe = self.enterContext(patch.object(install.hosts, "_installed", return_value=set()))

    def remote(self, command, *, input, **kwargs):
        self.assertEqual(command[-3:], ["--", "home-install", "wi models receive-hf"])
        self.assertEqual(command[command.index("-S") + 1], "none")
        for option in ("StrictHostKeyChecking=yes", "ClearAllForwardings=yes", "ControlMaster=no", "BatchMode=yes",
                       "ForwardAgent=no", "ForwardX11=no", "IdentitiesOnly=yes", "PreferredAuthentications=publickey",
                       "PasswordAuthentication=no", "KbdInteractiveAuthentication=no"):
            self.assertIn("-o" + option, command)
        self.assertNotIn("test.gguf", str(command))
        self.assertNotIn(b"root", input)
        self.request = json.loads(input)
        with patch.object(config, "managed", return_value=self.server), patch("sys.stdin") as stdin, redirect_stdout(io.StringIO()) as out:
            stdin.buffer = io.BytesIO(input)
            status = models.run(["receive-hf"])
        return subprocess.CompletedProcess(command, status, out.getvalue().encode())

    def test_install_into_the_server_library_only(self):
        self.assertEqual(install.targets(self.client), {"home": "home-install"})
        receipt = install.install(self.client, "home", self.item)
        dest = self.library / "llm/test.gguf"
        self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), receipt["sha256"])
        self.assertEqual((receipt["tag"], receipt["advertised"]), ("", False))
        self.probe.assert_not_called()
        dest.write_bytes(b"existing")
        with self.assertRaises(WiError):
            install.install(self.client, "home", self.item)
        self.assertEqual(dest.read_bytes(), b"existing")

    def test_off_by_default_and_requires_exact_binding(self):
        self.assertFalse(install.targets({**self.client, "model_installers": {}}))
        for field, value in (("port", 11437), ("ssh_host", "-x"), ("ssh_host", "bad host")):
            spec = {**self.client["model_installers"]["home"], field: value}
            with self.assertRaises(WiError):
                install.install({**self.client, "model_installers": {"home": spec}}, "home", self.item)
        with self.assertRaises(WiError):
            install.install(self.client, "other", self.item)
        with self.assertRaises(WiError):
            install.install(self.client, "home", ("llm", "../escape", *self.item[2:]))
        self.ssh.assert_not_called()
        self.server["model_receiver"] = {}
        with self.assertRaises(WiError):
            install.install(self.client, "home", self.item)
        self.assertFalse(list(self.library.iterdir()))

    def test_both_ends_must_opt_in(self):
        for kwargs in ({"allow_upstream": True}, {"import_gguf": True}):
            with self.assertRaises(WiError):
                install.install(self.client, "home", self.item, **kwargs)
        for key, value in (("repositories", ["example/other"]), ("max_bytes", 10)):
            with patch.dict(self.policy, {key: value}), self.assertRaises(WiError):
                install.install(self.client, "home", self.item)
        with patch.dict(self.server["model_cache"], hf_host="other"), self.assertRaises(WiError):
            install.install(self.client, "home", self.item)
        self.assertFalse(list(self.library.iterdir()))
        self.policy["allow_upstream"] = True
        self.assertTrue(install.install(self.client, "home", self.item, allow_upstream=True)["file"])

    def test_pin_policy_rejects_other_artifacts_in_the_same_repository(self):
        for deny in ([], ["0" * 64], self.item[5]):
            with patch.dict(self.policy, sha256=deny), self.assertRaises(WiError):
                install.install(self.client, "home", self.item)
        self.assertFalse(list(self.library.iterdir()))
        self.policy["sha256"] = [self.item[5]]
        self.assertTrue(install.install(self.client, "home", self.item)["file"])

    def test_envelope_does_not_accept_paths_tokens_or_duplicate_fields(self):
        install.install(self.client, "home", self.item)
        for extra in ({"library": "/other"}, {"auth": True}, {"import_gguf": 1}, {"family": "flux1-dev"},
                      {"pin": {**self.request["pin"], "file": "../other.gguf"}}):
            with self.assertRaises((WiError, ValueError)):
                install._accept(self.server, {**self.request, **extra})
        for raw in (b'{"a":1,"a":2}', b"{}" + bytes(8192), b"[]"):
            with self.assertRaises(ValueError):
                install._decode(raw)

    def test_explicit_import_is_bound_to_digest_and_checks_the_inference_allowlist(self):
        self.policy["import_gguf"] = True
        name = "wi-file-" + "f" * 24
        with patch.object(gguf_library, "import_file", return_value=name) as copy:
            result = install.install(self.client, "home", self.item, import_gguf=True)
            self.assertEqual(result["tag"], name + ":latest")
            self.assertFalse(result["advertised"])
            self.assertEqual(copy.call_args.kwargs["expected_sha256"], self.item[5])
            self.assertEqual(copy.call_args.args[2], 11434)
            self.probe.assert_called_once_with(11436)
            self.probe.return_value = {result["tag"]}
            self.assertTrue(install.install(self.client, "home", self.item, import_gguf=True)["advertised"])
        entry = gguf_library.scan(self.library)[0][0]
        with self.assertRaises(WiError) as caught:
            gguf_library.import_file(self.library, entry["name"], 11434, expected_sha256="0" * 64)
        self.assertEqual(caught.exception.code, "gguf_changed")

    def test_uncertain_status_never_retries_or_returns_ssh_output(self):
        self.ssh.side_effect = None
        self.ssh.return_value = subprocess.CompletedProcess([], 0, b'{"sha256":"secret","tag":"private"}')
        with self.assertRaises(WiError) as caught:
            install.install(self.client, "home", self.item)
        self.assertEqual(caught.exception.code, "install_unknown")
        self.assertNotIn("secret", str(caught.exception))
        self.ssh.assert_called_once()
