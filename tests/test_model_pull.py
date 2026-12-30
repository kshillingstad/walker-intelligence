"""Exercise the public model cache client with a private synthetic Hub."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import config, model_preferences, model_pull
from wi.commands import models
from wi.result import WiError


class CacheCommands(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hub, self.library = root / "hub", root / "library"
        self.hub.mkdir()
        self.library.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(root)}, clear=True))
        self.payload = b"synthetic-gguf"
        self.digest = sha256(self.payload).hexdigest()
        self.item = ("shared", "encoder.gguf", "example/model", "a" * 40, "text/encoder.gguf", self.digest, len(self.payload))
        self.args = ["hf", "--kind", "shared", "--repo", self.item[2], "--revision", self.item[3],
                     "--file", self.item[4], "--sha256", self.digest, "--bytes", str(len(self.payload))]
        self.user = {"library": str(self.library), "cache": {"hf_root": str(self.hub)}}
        model_preferences.save(self.user)
        self.file = self.library / "image/shared/encoder.gguf"
        self.file.parent.mkdir(parents=True)

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = models.run([*args, "--json"])
        return code, json.loads(out.getvalue())

    def test_seed_verify_pull_and_retry(self):
        self.file.write_bytes(self.payload)
        self.assertEqual(self.cli("seed", *self.args)[0], 0)
        self.file.unlink()
        self.assertEqual(self.cli("verify", *self.args)[0], 0)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.cli("pull", *self.args)[1]["result"][0]["source"], "cache")
        self.assertEqual(self.file.read_bytes(), self.payload)
        self.assertEqual(self.cli("pull", *self.args)[1]["result"][0]["source"], "installed")
        self.file.write_bytes(b"other")
        self.assertEqual(self.cli("pull", *self.args)[1]["error"]["code"], "cache_invalid")
        self.assertEqual(self.file.read_bytes(), b"other")

    def test_no_unrequested_network_or_auth(self):
        with patch("wi.hf_store._download") as download:
            self.assertEqual(self.cli("pull", *self.args)[1]["error"]["code"], "cache_miss")
            self.assertEqual(self.cli("pull", *self.args, "--hf-auth")[0], 2)
            self.assertEqual(self.cli("pull", "hf", "--file", "x.gguf")[0], 2)
            self.assertEqual(self.cli("seed", "ideogram", "--allow-upstream")[0], 2)
            self.assertEqual(self.cli("list")[1]["result"]["library"], str(self.library))
            download.assert_not_called()
        self.assertEqual(list(self.file.parent.iterdir()), [])

    def test_bad_ssh_host_cannot_start_a_command(self):
        model_preferences.save({**self.user, "cache": {"hf_host": "-ProxyCommand=bad", "hf_root": str(self.hub)}})
        with patch("wi.model_pull.subprocess.run") as run:
            self.assertEqual(self.cli("pull", *self.args)[1]["error"]["code"], "cache_config")
            run.assert_not_called()

    def test_invalid_host_never_selects_local_credentials(self):
        with patch("wi.hf_store.serve") as local, patch("wi.model_pull.subprocess.run") as remote:
            for value in (False, None, 0, []):
                with self.assertRaises(WiError):
                    model_pull._request(value, {"auth": True})
            local.assert_not_called()
            remote.assert_not_called()

    def test_list_includes_skipped_chat_files(self):
        llm = self.library / "llm"
        llm.mkdir()
        (llm / "incomplete.gguf").write_bytes(b"unfinished")
        code, response = self.cli("list")
        self.assertEqual(code, 0)
        self.assertTrue(response["warnings"])
        self.assertEqual(response["warnings"], response["result"]["notes"])

    def test_pull_keeps_the_exact_long_tag_and_shortens_only_the_label(self):
        tag = "example:" + "qa-" * 24 + "small"
        os.environ["WI_OLLAMA_PORT"] = "11435"
        with patch("wi.ollama._inventory", return_value=[{"name": tag}]), \
                patch("wi.ollama._request", return_value={"capabilities": ["completion"]}) as show, \
                patch("wi.engine.apply_model_changes"):
            code, result = self.cli("pull", tag)
        self.assertEqual(code, 0)
        self.assertEqual(result["result"]["tag"], tag)
        show.assert_called_once_with(11435, "show", {"model": tag + ":local"})
        self.assertEqual(model_preferences.inventory()["user"]["local"], {tag: model_preferences.default_label(tag)})

    def test_repeating_pull_retries_a_deferred_engine_refresh(self):
        tag = "example:3b"
        model_preferences.save({**self.user, "local": {tag: tag}})
        installed = {"tag": tag, "added": False, "source": "installed"}
        with patch("wi.ollama_cache.pull", return_value=installed), patch("wi.engine.apply_model_changes") as refresh:
            refresh.side_effect = [WiError("engine_busy", "Busy"), True]
            self.assertEqual(self.cli("pull", tag)[1]["warnings"], ["Busy"])
            self.assertEqual(self.cli("pull", tag)[1]["warnings"], [])
            self.assertEqual(refresh.call_count, 2)

    def test_directory_symlinks_do_not_write_outside_the_folder(self):
        self.file.parent.rmdir()
        self.file.parent.symlink_to(self.hub)
        with self.assertRaises(WiError):
            model_pull.transfer(config.load(), self.item)
        self.assertEqual(list(self.hub.iterdir()), [])

    def test_a_corrupt_response_never_reaches_the_picker(self):
        def corrupt(host, spec, dest):
            dest.write(b"x" * len(self.payload))
        with patch("wi.model_pull._request", side_effect=corrupt):
            self.assertEqual(self.cli("pull", *self.args)[1]["error"]["code"], "cache_invalid")
        self.assertFalse(list(self.file.parent.iterdir()))

    def test_machine_cache_takes_precedence(self):
        config.path().write_text(json.dumps({"model_cache": {"registry": "127.0.0.1:9188"}}))
        self.assertEqual(config.load()["model_cache"], {"registry": "127.0.0.1:9188"})

    def test_invalid_paths_and_model_cache_secrets_are_rejected(self):
        for invalid in ("../bad", "relative", "/", "/test/../other", 1, []):
            with self.assertRaises(WiError):
                model_preferences.save({"library": invalid})
        with self.assertRaises(WiError):
            model_preferences.save({"cache": {"token": "not-a-credential"}})
