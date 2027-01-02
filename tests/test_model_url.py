"""The URL dialog inspects only public metadata. Transfers use a synthetic hub or a mock."""
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import config, model_preferences, model_url
from wi.result import WiError


class HubLinks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {"HOME": str(self.root)}
        self.endpoint = self.enterContext(patch("wi.model_url.HTTPSConnection"))
        self.conn = self.endpoint.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.url = "https://huggingface.co/Studio/Model"
        self.payload = b"synthetic GGUF"
        self.pin = dict(repo="Studio/Model", revision="a" * 40, file="quant/Q4_K_M.gguf",
                        sha256=sha256(self.payload).hexdigest(), size=len(self.payload))
        self.row = {"rfilename": self.pin["file"], "size": self.pin["size"],
                    "lfs": {"sha256": self.pin["sha256"], "size": self.pin["size"]}}
        self.data = {"id": self.pin["repo"], "sha": self.pin["revision"], "siblings": [self.row]}
        self.response.read.return_value = json.dumps(self.data).encode()
        self.library = self.root / "library"
        self.library.mkdir()
        model_preferences.save({"library": str(self.library)}, self.env)

    def inspect(self, suffix=""):
        return model_url.inspect_url(self.url + suffix, self.env)

    def test_only_the_canonical_public_metadata_endpoint_receives_a_request(self):
        path = "/api/models/Studio/Model/revision/main?blobs=true"
        with patch("wi.model_pull.transfer") as transfer, patch("wi.hf_store._token") as token:
            for suffix in ("", "/", "/tree/main", "/blob/main/quant/Q4_K_M.gguf", "/resolve/main/quant/Q4_K_M.gguf?download=true"):
                self.assertEqual(self.inspect(suffix), [self.pin])
                self.endpoint.assert_called_with("huggingface.co", timeout=15)
                self.conn.request.assert_called_with("GET", path, headers={"Accept": "application/json"})
                self.response.read.assert_called_with(model_url.MAX_METADATA + 1)
            self.assertEqual(self.inspect("/tree/v1.2"), [self.pin])
            self.assertIn("/revision/v1.2?", self.conn.request.call_args.args[1])
            transfer.assert_not_called()
            token.assert_not_called()
        self.assertEqual(list(self.library.iterdir()), [])

    def test_untrusted_urls_fail_before_any_request(self):
        for bad in ("http://huggingface.co/Studio/Model", "https://user:secret@huggingface.co/a/b",
                    "https://huggingface.co.evil/a/b", "https://huggingface.co:443/a/b", "https://[bad",
                    "https://huggingface.co/../Model", self.url + "?access_token=secret", self.url + "#secret",
                    self.url + "/resolve/../a.gguf", self.url + "/blob/main/..%2Fsecret.gguf",
                    self.url + "/blob/main/../secret.gguf", self.url + "/blob/main//a.gguf",
                    self.url + "/blob/main/model.py", self.url + "/blob/main/one-00001-of-00002.gguf",
                    self.url + "/blob/main/a.gguf?download=true&token=secret", self.url + "/raw/main/a.gguf",
                    self.url + "\nsecret", "file:///model", None):
            with self.subTest(url=bad), self.assertRaises(WiError) as exc:
                model_url.inspect_url(bad, self.env)
            self.assertNotIn("secret", str(exc.exception.as_dict()))
        self.endpoint.assert_not_called()

    def test_metadata_cannot_substitute_a_repo_revision_or_file(self):
        self.assertEqual(self.inspect("/resolve/" + "a" * 40 + "/quant/Q4_K_M.gguf"), [self.pin])
        for suffix in ("/tree/" + "b" * 40, "/resolve/main/other.gguf"):
            with self.assertRaises(WiError):
                self.inspect(suffix)
        for change in ({"id": "Studio/Other"}, {"modelId": "../other"}, {"sha": "main"}, {"private": True},
                       {"gated": "manual"}, {"disabled": True}, {"siblings": [self.row, self.row]},
                       {"siblings": [{"rfilename": "model.gguf", "blobId": "a" * 40}]},
                       {"siblings": [{**self.row, "size": 1}]}, {"siblings": [{**self.row, "rfilename": "../out.gguf"}]}):
            self.response.read.return_value = json.dumps({**self.data, **change}).encode()
            with self.subTest(change=change), self.assertRaises(WiError):
                self.inspect()

    def test_picker_is_filtered_and_direct_link_never_lists_siblings(self):
        rows = [{**self.row, "rfilename": file} for file in ("z.bin", "a.safetensors", "../x.gguf",
                                                          "name-00001-of-00003.safetensors", self.pin["file"])]
        self.response.read.return_value = json.dumps({**self.data, "siblings": rows}).encode()
        self.assertEqual(self.inspect(), [{**self.pin, "file": "a.safetensors"}, self.pin])
        self.assertEqual(self.inspect("/blob/main/quant/Q4_K_M.gguf"), [self.pin])

    def test_metadata_errors_do_not_follow_redirects_or_show_response_bodies(self):
        for status in (301, 307, 401, 404, 500):
            self.response.status = status
            with self.assertRaises(WiError):
                self.inspect()
        self.assertEqual(self.conn.request.call_count, 5)
        self.response.read.assert_not_called()
        self.response.status = 200
        for data in (b'{"id":"secret","id":"Studio/Model"}', b"fake secret", b"x" * (model_url.MAX_METADATA + 1)):
            self.response.read.return_value = data
            with self.assertRaises(WiError) as exc:
                self.inspect()
            self.assertNotIn("secret", str(exc.exception.as_dict()))
        self.conn.request.side_effect = TimeoutError("secret")
        with self.assertRaises(WiError) as exc:
            self.inspect()
        self.assertNotIn("secret", str(exc.exception.as_dict()))

    def test_revalidate_all_pins_and_local_names_on_transfer(self):
        with patch("wi.model_pull.transfer") as transfer:
            for bad in (None, {"repo": "../other"}, {"file": "x/../a.gguf"}, {"size": True}, {"size": 0},
                        {"file": "m-00001-of-00002.gguf"}, {"revision": "main"}, {"sha256": "a" * 40},
                        {"url": "https://other/"}, {"auth": True}):
                with self.subTest(bad=bad), self.assertRaises(WiError):
                    model_url.download({**self.pin, **bad} if bad else bad, "llm", env=self.env)
            for options in ({"name": "../a.gguf"}, {"name": "x.safetensors"}, {"kind": "lora"},
                            {"kind": "other"}, {"allow_upstream": 1}):
                with self.subTest(options=options), self.assertRaises(WiError):
                    model_url.download(self.pin, env=self.env, **{"kind": "llm", **options})
            with self.assertRaises(WiError):
                model_url.transfer_item({**self.pin, "file": "x.safetensors"}, "llm")
            transfer.assert_not_called()

    def test_pause_blocks_inspection_and_download(self):
        config.path(self.env).write_text(json.dumps({"pause_file": str(self.root / "off")}))
        (self.root / "off").touch()
        with patch("wi.model_pull.transfer") as transfer:
            with self.assertRaises(WiError):
                self.inspect()
            with self.assertRaises(WiError):
                model_url.download(self.pin, "llm", allow_upstream=True, env=self.env)
            transfer.assert_not_called()
        self.endpoint.assert_not_called()

    def test_changed_destination_or_cache_cannot_receive_a_reviewed_download(self):
        expected = config.load(self.env)
        with patch("wi.model_pull.transfer") as transfer:
            for change in ({"model_library": "/somewhere"}, {"model_cache": {"hf_host": "different"}}):
                with self.subTest(change=change), self.assertRaises(WiError) as exc:
                    model_url.download(self.pin, "llm", env=self.env, expected={**expected, **change}, allow_upstream=True)
                self.assertEqual(exc.exception.code, "model_conflict")
            transfer.assert_not_called()
        self.assertFalse((self.root / ".cache").exists())

    def test_default_hub_only_fetches_after_consent_and_checks_digest(self):
        with patch("wi.hf_store._download") as fetch:
            with self.assertRaises(WiError) as exc:
                model_url.download(self.pin, "llm", env=self.env)
            self.assertEqual(exc.exception.code, "cache_miss")
            self.assertNotIn("--", exc.exception.hint)
            self.assertFalse((self.root / ".cache").exists())
            fetch.assert_not_called()
            fetch.return_value = nullcontext(BytesIO(b"wrong"))
            with self.assertRaises(WiError):
                model_url.download(self.pin, "llm", allow_upstream=True, env=self.env)
            self.assertEqual(list((self.library / "llm").iterdir()), [])
            fetch.return_value = nullcontext(BytesIO(self.payload))
            result = model_url.download(self.pin, "llm", allow_upstream=True, env=self.env)
            self.assertFalse(fetch.call_args.args[0]["auth"])
            file = self.library / "llm/Q4_K_M.gguf"
            self.assertEqual(result["path"], str(file))
            self.assertEqual(file.read_bytes(), self.payload)
            file.unlink()
            self.assertEqual(model_url.download(self.pin, "llm", env=self.env)["source"], "cache")
            self.assertEqual(fetch.call_count, 2)
        self.endpoint.assert_not_called()

    def test_configured_cache_takes_priority_and_lora_uses_family_folder(self):
        model_preferences.save({"library": str(self.library), "cache": {"hf_root": "/known", "hf_host": "test"}}, self.env)
        pin = {**self.pin, "file": "diffusers/name.safetensors"}
        with patch("wi.model_pull.transfer", return_value={"file": "sun.safetensors"}) as transfer:
            result = model_url.download(pin, "lora", name="sun.safetensors", family="flux1-dev", env=self.env)
            self.assertEqual(result["path"], str(self.library / "lora/flux1-dev/sun.safetensors"))
            self.assertEqual(transfer.call_args.args[0]["model_cache"], {"hf_root": "/known", "hf_host": "test"})
            self.assertEqual(transfer.call_args.kwargs, dict(mode="get", family="flux1-dev", metadata=None))
            self.assertEqual(transfer.call_args.args[1], ("lora", "sun.safetensors", pin["repo"], pin["revision"],
                                                         pin["file"], pin["sha256"], pin["size"]))
