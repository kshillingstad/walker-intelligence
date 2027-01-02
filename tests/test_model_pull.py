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

    def lora(self):
        header = {f"transformer.transformer_blocks.0.attn.to_q.lora_{key}.weight": {
            "dtype": "F16", "shape": shape, "data_offsets": [start, start + 16]}
            for key, shape, start in (("A", [2, 4], 0), ("B", [4, 2], 16))}
        raw = json.dumps(header).encode()
        payload = len(raw).to_bytes(8, "little") + raw + bytes(32)
        args = ["hf", "--kind", "lora", "--repo", "example/adapter", "--revision", self.item[3],
                "--file", "diffusers/pytorch_lora_weights.safetensors", "--sha256", sha256(payload).hexdigest(),
                "--bytes", str(len(payload)), "--family", "flux1-dev", "--as", "ink.safetensors"]
        return self.library / "lora/flux1-dev/ink.safetensors", payload, args

    def test_pinned_lora_round_trip_keeps_local_preferences_out_of_the_cache(self):
        file, payload, args = self.lora()
        file.parent.mkdir(parents=True)
        file.write_bytes(payload)
        self.assertEqual(self.cli("seed", *args)[0], 0)
        file.unlink()
        self.assertEqual(self.cli("verify", *args)[0], 0)
        self.assertFalse(file.exists())
        prefs = ["--label", "Ink lines", "--trigger", "ink illustration", "--strength", "0.6"]
        self.assertEqual(self.cli("pull", *args, *prefs)[1]["result"][0]["source"], "cache")
        self.assertEqual(file.read_bytes(), payload)
        self.assertEqual(json.loads(file.with_suffix(".json").read_text()),
                         {"label": "Ink lines", "trigger": "ink illustration", "strength": 0.6})
        self.assertEqual(self.cli("pull", *args, *prefs)[1]["result"][0]["source"], "installed")
        snapshot = self.hub / "models--example--adapter/snapshots" / self.item[3]
        self.assertTrue((snapshot / "diffusers/pytorch_lora_weights.safetensors").is_file())
        self.assertFalse(list(self.hub.rglob("ink*")))
        config.path().write_text(json.dumps({"image_runner": "/example/sd-cli", "image_backend": "runner",
            "image_runner_presets": {"dev": ["--diffusion-model", "/example/flux1-dev-q6_K.gguf"],
                                     "fast": ["-m", "/example/schnell-aio-q6_K.gguf"]}}))
        listed = self.cli("list")[1]["result"]["loras"]
        self.assertEqual(list(listed), ["dev"])
        self.assertEqual(listed["dev"][0]["label"], "Ink lines")
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            self.assertEqual(models.run(["list"]), 0)
        self.assertRegex(out.getvalue(), r"LoRA\s+Ink lines\s+·\s+0\.6")

    def test_lora_rejects_ambiguous_family_names_and_unsafe_input_before_network(self):
        file, _, args = self.lora()
        with patch("wi.model_pull._request") as request:
            for options in [args[:-4], args + ["--family", "../other"], args + ["--as", "../bad.safetensors"],
                            args + ["--file", "not-a-lora.gguf"], args + ["--as", "pretend.gguf"],
                            args + ["--trigger", "<lora:bad:1>"], args + ["--strength", "2"],
                            args + ["--strength", "nan"], self.args + ["--label", "test"],
                            self.args + ["--as", "oops.gguf"], self.args + ["--family", "flux1-dev"]]:
                with self.subTest(options=options):
                    self.assertEqual(self.cli("pull", *options, "--allow-upstream")[0], 2)
            self.assertEqual(self.cli("seed", *args, "--trigger", "drawing")[0], 2)
            self.assertEqual(self.cli("verify", *args, "--strength", "0.8")[0], 2)
            request.assert_not_called()
        self.assertFalse(file.parent.exists())

    def test_lora_existing_sidecar_is_preserved_and_symlinks_never_followed(self):
        file, _, args = self.lora()
        file.parent.mkdir(parents=True)
        sidecar = file.with_suffix(".json")
        sidecar.write_text('{"label":"Existing"}')
        with patch("wi.model_pull._request") as request:
            self.assertEqual(self.cli("pull", *args, "--label", "Change")[1]["error"]["code"], "cache_invalid")
            self.assertEqual(json.loads(sidecar.read_text()), {"label": "Existing"})
            sidecar.unlink()
            sidecar.symlink_to(self.hub / "outside.json")
            self.assertNotEqual(self.cli("pull", *args, "--label", "Ink")[0], 0)
            sidecar.unlink()
            file.parent.rmdir()
            file.parent.symlink_to(self.hub)
            self.assertNotEqual(self.cli("pull", *args, "--label", "Ink")[0], 0)
            request.assert_not_called()
        self.assertFalse(list(self.hub.iterdir()))

    def test_failed_lora_pulls_leave_no_sidecar_and_never_forward_metadata(self):
        file, _, args = self.lora()
        with patch("wi.model_pull._request") as request:
            self.assertEqual(self.cli("pull", *args, "--label", "Ink", "--trigger", "print")[1]["error"]["code"], "cache_invalid")
            self.assertEqual(request.call_args.args[1]["mode"], "get")
            self.assertFalse({"trigger", "label", "strength", "family", "metadata"} & request.call_args.args[1].keys())
        self.assertEqual(list(file.parent.iterdir()), [])

    def test_pinned_non_adapter_is_rejected_before_publication_or_seeding(self):
        file, _, args = self.lora()
        pins = ["--bytes", str(len(self.payload)), "--sha256", self.digest]
        def download(host, spec, dest):
            dest.write(self.payload)
        with patch("wi.model_pull._request", side_effect=download) as request:
            _, response = self.cli("pull", *args, *pins, "--label", "Ink")
            self.assertEqual(response["error"]["code"], "cache_invalid")
            self.assertEqual(list(file.parent.iterdir()), [])
            file.write_bytes(self.payload)
            self.assertEqual(self.cli("seed", *args, *pins)[1]["error"]["code"], "cache_invalid")
            request.assert_called_once()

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
