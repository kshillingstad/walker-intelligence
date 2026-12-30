"""The HF cache host sees pinned byte streams, never an interactive shell."""
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import hf_store


class Reply(io.BytesIO):
    def __init__(self, data=b"", status=200, **headers):
        super().__init__(data)
        self.status = status
        self.getheader = headers.get


class Store(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "hub"
        self.root.mkdir(mode=0o700)
        self.weights = b"test model weights"
        self.digest = hashlib.sha256(self.weights).hexdigest()
        self.rev = "1" * 40
        self.spec = {"root": str(self.root), "repo": "test-team/Model.4", "file": "model-Q4.gguf", "revision": self.rev,
                     "size": len(self.weights), "sha256": self.digest}
        self.repo = self.root / "models--test-team--Model.4"
        self.blob = self.repo / "blobs" / self.digest
        self.snapshot = self.repo / "snapshots" / self.rev
        self.network = self.enterContext(patch.object(hf_store, "HTTPSConnection"))
        self.enterContext(patch.object(hf_store, "CHUNK", 5))
        self.enterContext(patch.dict(os.environ, {"HF_TOKEN_PATH": str(self.home / "token")}))

    def call(self, action, data=None, **more):
        self.source = io.BytesIO(self.weights if data is None else data)
        self.out = io.BytesIO()
        hf_store.serve({**self.spec, "mode": action, **more}, self.source, self.out)
        return self.out.getvalue()

    def test_seed_verify_get_and_cached_fetch(self):
        with self.assertRaises(FileNotFoundError):
            self.call("get")
        self.assertFalse(self.repo.exists())
        self.assertEqual(self.call("seed"), b"")
        self.assertEqual(self.blob.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.snapshot / self.spec["file"]).readlink(), Path("../../blobs") / self.digest)
        self.assertEqual(self.call("verify"), b"")
        self.assertEqual(self.call("get"), self.weights)
        self.assertEqual(self.call("fetch", auth=True), self.weights)
        old = self.blob.stat().st_ino
        self.call("seed")
        self.assertEqual(self.source.tell(), len(self.weights))
        self.assertEqual(self.blob.stat().st_ino, old)
        self.network.assert_not_called()

    def test_nested_snapshot(self):
        name = "split_files/vae/v1/ae.safetensors"
        self.call("seed", file=name)
        self.assertEqual((self.snapshot / name).resolve(), self.blob)
        self.assertEqual(self.call("get", file=name), self.weights)

    def test_invalid_inputs_stay_offline(self):
        for field, bad in {"root": ["/", "../folder", "/tmp/../other"], "revision": ["main", "aa" * 21],
                           "size": [-1, True, "5", 0], "sha256": ["xx" * 32, "1" * 65],
                           "file": ["a/../test.gguf", "a/b/c/d/test.gguf", "../x", "/a.gguf", "tool.py", ".hidden.gguf",
                                    "./x.gguf", "a/evil?text.gguf", "a///x.gguf", "a.sh\n.gguf", "evil\\file.gguf"],
                           "repo": ["https://host/path", "a/b/c", "a/..", "malicious--org/x", "user/evil?", "a b/repo"],
                           "auth": ["1", True], "mode": ["run"], "unknown": ["x"]}.items():
            for value in bad:
                with self.subTest(key=field, value=value), self.assertRaises(ValueError):
                    self.call("get", **{field: value})
        self.network.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_short_extra_and_wrong_seed_without_partial_files(self):
        for data in (b"short", self.weights + b"extra", self.weights.upper()):
            with self.assertRaises(ValueError):
                self.call("seed", data)
            self.assertEqual(list(self.blob.parent.iterdir()), [])
        self.call("seed")
        with self.assertRaises(ValueError):
            self.call("seed", self.weights.upper())
        self.assertEqual(self.blob.read_bytes(), self.weights)

    def test_no_overwrite_even_for_corrupt_hits(self):
        self.call("seed")
        self.blob.write_bytes(self.weights.upper())
        for mode in ("get", "verify", "seed", "fetch"):
            with self.assertRaises(ValueError):
                self.call(mode)
            self.assertFalse(self.out.getvalue())
        self.network.assert_not_called()
        self.assertEqual(self.blob.read_bytes(), self.weights.upper())

    def test_symlinks_and_special_files_are_not_followed(self):
        external = self.home / "external"
        external.mkdir()
        self.repo.symlink_to(external)
        with self.assertRaises(OSError):
            self.call("seed")
        self.assertFalse(list(external.iterdir()))
        self.repo.unlink()
        self.call("seed")
        (self.snapshot / "dir").symlink_to(external)
        with self.assertRaises(OSError):
            self.call("seed", file="dir/m.gguf")
        self.assertFalse(list(external.iterdir()))
        self.blob.unlink()
        self.blob.symlink_to(self.home / "private")
        with self.assertRaises(OSError):
            self.call("seed")
        self.assertFalse((self.home / "private").exists())
        self.blob.unlink()
        os.mkfifo(self.blob)
        with self.assertRaises(ValueError):
            self.call("get")

    def test_never_replace_snapshot(self):
        self.snapshot.mkdir(parents=True)
        dest = self.snapshot / self.spec["file"]
        dest.symlink_to("other")
        with self.assertRaises(ValueError):
            self.call("seed")
        self.assertEqual(dest.readlink(), Path("other"))

    def test_matching_authenticated_fetch_keeps_token_on_initial_request(self):
        (self.home / "token").write_bytes(b"hf_example\n")
        client = self.network.return_value
        client.getresponse.side_effect = [Reply(status=302, Location="https://cas-bridge.xethub.hf.co/content?x=signed"),
                                          Reply(self.weights)]
        self.assertEqual(self.call("fetch", auth=True), self.weights)
        first, second = client.request.call_args_list
        self.assertEqual(first.args[1], f"/test-team/Model.4/resolve/{self.rev}/model-Q4.gguf")
        self.assertEqual(first.kwargs["headers"], {"Authorization": "Bearer hf_example"})
        self.assertEqual(second.args[1], "/content?x=signed")
        self.assertEqual(second.kwargs["headers"], {})
        self.assertEqual(self.call("get"), self.weights)

    def test_reject_redirect_downgrade_and_redact_private_urls(self):
        for location in ("http://huggingface.co/x", "https://untrusted.example/", "https://user@hf.co/x",
                         "https://hf.co:999/x", "https://fakehf.co/x"):
            self.network.reset_mock()
            client = self.network.return_value
            client.getresponse.return_value = Reply(status=302, Location=location + "?secret")
            with self.assertRaises(OSError) as error:
                self.call("fetch")
            self.assertNotIn("secret", str(error.exception))
            self.assertEqual(client.request.call_count, 1)
            self.assertEqual(client.request.call_args.kwargs["headers"], {})
            self.assertFalse(self.blob.exists())

    def test_bad_response_never_published(self):
        for reply in [Reply(status=404), Reply(self.weights, **{"Content-Length": "999"}), Reply(self.weights.upper())]:
            self.network.return_value.getresponse.return_value = reply
            with self.assertRaises((OSError, ValueError)):
                self.call("fetch")
            self.assertFalse(self.blob.exists())
            self.assertFalse(self.out.getvalue())
