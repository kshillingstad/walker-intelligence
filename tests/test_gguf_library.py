"""Synthetic GGUF headers and an in-memory local Ollama. No actual models or sockets."""
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from wi import gguf_library as library, model_preferences
from wi.result import WiError


def gguf(arch="llama", kind="model", title="Sample", version=3):
    def string(value):
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    fields = [("general.architecture", arch), ("general.type", kind), ("general.name", title)]
    metadata = b"".join(string(key) + struct.pack("<I", 8) + string(value) for key, value in fields)
    metadata += string("general.file_type") + struct.pack("<II", 4, 15)
    metadata += string("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 256)
    return struct.pack("<4sIQQ", b"GGUF", version, 3, len(fields) + 2) + metadata


class Library(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "llm"
        self.folder.mkdir()
        self.network = self.enterContext(patch.object(library, "HTTPConnection", side_effect=AssertionError("unexpected request")))

    def add(self, filename="Sample Q4_K_M.gguf", header=None):
        file = self.folder / filename
        with file.open("wb") as stream:
            stream.write(gguf() if header is None else header)
            stream.truncate(1024 * 1024)
        return file

    def test_only_stable_chat_candidates(self):
        path = self.add()
        self.add("Other.GGUF", gguf("gemma4", version=2))
        self.add("renamed.gguf", gguf("clip"))
        self.add("partial.gguf", gguf("llama"))
        self.add("foo.gguf", gguf("llama", title="Qwen3 Embedding"))
        self.add("x.gguf", gguf("llama", kind="adapter"))
        self.add("invalid.gguf", b"GGUF" + b"\xff" * 20)
        self.add("wrong.gguf", gguf(version=1))
        self.add("not-a-model.gguf", b"#! /bin/sh")
        self.add("executable.gguf").chmod(0o755)
        self.add("truncated.gguf").write_bytes(gguf())
        for filename in ("mmproj-X.gguf", "X-00001-of-00002.gguf", "X.gguf.part", "X.gguf\n.gguf", ".tmp.gguf", "X.py"):
            self.add(filename)
        (self.folder / "link.gguf").symlink_to(path)
        (self.folder / "directory.gguf").mkdir()
        os.mkfifo(self.folder / "pipe.gguf")
        entries, notices = library.scan(self.root)
        self.assertEqual([item["label"] for item in entries], ["Other", "Sample Q4_K_M"])
        self.assertEqual((entries[1]["size"], entries[1]["path"]), (1024 * 1024, str(path)))
        self.assertEqual(len({item["name"] for item in entries}), 2)
        self.assertTrue(all(model_preferences.valid_tag(item["name"]) and ":" not in item["name"] for item in entries))
        self.assertTrue(notices)
        self.assertEqual(library.scan(self.root), (entries, notices))
        self.network.assert_not_called()

    def test_malformed_metadata_is_bounded(self):
        header = struct.pack("<4sIQQ", b"GGUF", 3, 7, 1)
        for data in (b"", header, header + struct.pack("<Q", 2**64 - 1),
                     header + struct.pack("<Q", 1) + b"x" + struct.pack("<I", 42), gguf()[:45]):
            self.assertFalse(library._candidate(data, 1024 * 1024))

    def test_missing_or_linked_directory(self):
        self.assertEqual(library.scan(self.root / "missing"), ([], []))
        self.add()
        link = self.root / "alias"
        link.symlink_to(self.root)
        self.assertEqual(library.scan(link)[0], [])
        self.folder.rename(self.root / "elsewhere")
        self.folder.symlink_to(self.root / "elsewhere")
        self.assertEqual(library.scan(self.root)[0], [])

    def test_rejects_stale_selection_and_invalid_destination_before_any_request(self):
        file = self.add()
        name = library.scan(self.root)[0][0]["name"]
        for port in (True, None, 0, 80, 65536, "11434", "https://example.org"):
            with self.assertRaises(WiError):
                library.import_file(self.root, name, port)
        file.unlink()
        self.add(header=gguf("gemma4"))
        for tag in (name, "../unrelated", "example:latest"):
            with self.assertRaises(WiError):
                library.import_file(self.root, tag, 11435)
        self.network.assert_not_called()

    def test_cancel_and_source_changes_while_hashing(self):
        file = self.add()
        name = library.scan(self.root)[0][0]["name"]
        for progress in (lambda _: False, lambda _: file.unlink()):
            with self.assertRaises(WiError):
                library.import_file(self.root, name, 11435, progress)
        self.network.assert_not_called()


class Import(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / "llm"
        self.folder.mkdir()
        self.file = self.folder / "example.gguf"
        self.file.write_bytes(gguf().ljust(1024 * 1024, b"\0"))
        self.name = library.scan(self.root)[0][0]["name"]
        self.digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        self.blob = "/api/blobs/sha256:" + self.digest
        self.rows, self.requests, self.uploaded = [], [], False
        self.show = {"capabilities": ["completion"], "modelfile": f"# Example\n\nFROM /ollama/blobs/sha256-{self.digest}\nTEMPLATE example"}
        self.network = self.enterContext(patch.object(library, "HTTPConnection"))
        self.network.return_value.request.side_effect = self.request
        self.enterContext(patch.object(library, "CHUNK", 256 * 1024))

    def respond(self, code, data):
        stream = io.BytesIO(json.dumps(data).encode())
        stream.status = code
        self.network.return_value.getresponse.return_value = stream

    def request(self, method, path, data, headers):
        self.requests.append((method, path))
        if (method, path) == ("GET", "/api/tags"):
            self.respond(200, {"models": self.rows})
        elif (method, path) == ("HEAD", self.blob):
            self.respond(200 if self.uploaded else 404, None)
        elif (method, path) == ("POST", self.blob):
            self.assertEqual(headers["Content-Length"], str(self.file.stat().st_size))
            self.assertEqual(headers["Content-Type"], "application/octet-stream")
            chunks = list(data)
            self.assertEqual(len(chunks), 4)
            self.assertEqual(b"".join(chunks), self.file.read_bytes())
            self.uploaded = True
            self.respond(201, None)
        elif (method, path) == ("POST", "/api/create"):
            self.assertTrue(self.uploaded)
            self.assertEqual(json.loads(data), {"model": self.name, "stream": False, "files": {"model.gguf": "sha256:" + self.digest}})
            self.rows.append({"name": self.name + ":latest"})
            self.respond(200, {"status": "success"})
        elif (method, path) == ("POST", "/api/show"):
            self.assertTrue(json.loads(data)["model"].endswith(":latest:local"))
            self.respond(200, self.show)
        else:
            self.fail(f"unexpected call {method} {path}")

    def test_streams_to_loopback_and_retries_without_overwriting(self):
        notes = []
        for _ in range(2):
            self.assertEqual(library.import_file(self.root, self.name, 11435, notes.append), self.name)
        for call in self.network.call_args_list:
            self.assertEqual(call.args, ("127.0.0.1", 11435))
        self.assertEqual(self.requests.count(("POST", self.blob)), 1)
        self.assertEqual(self.requests.count(("POST", "/api/create")), 1)
        self.assertTrue(any("Copying" in note for note in notes))
        self.assertTrue(self.file.is_file())

    def test_checks_existing_blob_without_reupload(self):
        self.uploaded = True
        self.assertEqual(library.import_file(self.root, self.name, 11435), self.name)
        self.assertNotIn(("POST", self.blob), self.requests)

    def test_retry_after_settings_change_reuses_import_and_keeps_the_other_edit(self):
        env = {"HOME": str(self.root), "WI_OLLAMA_PORT": "11435", "WI_OLLAMA_MODEL": "base:1b"}
        self.assertEqual(model_preferences.candidates(env), ([], []))
        user = model_preferences.save({"library": str(self.root)}, env)
        entries, notes = model_preferences.candidates(env)
        self.assertFalse(notes)
        self.assertEqual([e["name"] for e in entries], [self.name])
        self.network.assert_not_called()

        def change_settings(message):
            if message.startswith("Adding"):
                model_preferences.save({**user, "local": {"extra:1b": "Extra"}}, env)

        with self.assertRaises(WiError) as error:
            model_preferences.import_candidate(env, user, entries[0], change_settings)
        self.assertEqual(error.exception.code, "model_conflict")
        updated = model_preferences.inventory(env)["user"]
        self.assertEqual(updated["local"], {"extra:1b": "Extra"})
        model_preferences.import_candidate(env, updated, entries[0])
        self.assertEqual(model_preferences.inventory(env)["user"]["local"], {"extra:1b": "Extra", self.name: "example"})
        self.assertEqual(model_preferences.candidates(env), ([], []))
        self.assertEqual(self.requests.count(("POST", "/api/create")), 1)
        self.assertEqual(self.requests.count(("POST", self.blob)), 1)

    def test_unrelated_remote_or_wrong_capability_never_overwritten(self):
        for extra in ({"modelfile": "FROM /other/model"}, {"remote_host": "example.org"}, {"capabilities": ["embedding"]}):
            self.rows = [{"name": self.name + ":latest"}]
            with patch.dict(self.show, extra), self.assertRaises(WiError):
                library.import_file(self.root, self.name, 11435)
        self.rows = [{"name": self.name + "-32k:latest", "remote_model": "remote"}]
        with self.assertRaises(WiError):
            library.import_file(self.root, self.name, 11435)
        self.assertNotIn(("POST", self.blob), self.requests)
        self.assertNotIn(("POST", "/api/create"), self.requests)

    def test_collision_after_upload_is_detected(self):
        def finish(message):
            if message.startswith("Adding"):
                self.rows.append({"name": self.name, "remote_host": "example.org"})
        with self.assertRaises(WiError):
            library.import_file(self.root, self.name, 11435, finish)
        self.assertTrue(self.uploaded)
        self.assertNotIn(("POST", "/api/create"), self.requests)

    def test_cancel_during_copy_never_creates_a_tag(self):
        def cancel(message):
            return not message.startswith("Copying to local Ollama · 50%")
        with self.assertRaises(WiError) as error:
            library.import_file(self.root, self.name, 11435, cancel)
        self.assertEqual(error.exception.code, "gguf_cancelled")
        self.assertFalse(self.uploaded)
        self.assertNotIn(("POST", "/api/create"), self.requests)

    def test_swapping_the_directory_during_upload_never_creates_a_tag(self):
        def swap(message):
            if message.startswith("Copying to local Ollama · 50%"):
                self.folder.rename(self.root / "previous")
                self.folder.symlink_to(self.root / "previous")
        with self.assertRaises(WiError):
            library.import_file(self.root, self.name, 11435, swap)
        self.assertTrue(self.uploaded)
        self.assertNotIn(("POST", "/api/create"), self.requests)

    def test_selected_file_is_locked_until_registration_finishes(self):
        def concurrent(message):
            if message.startswith("Adding"):
                with self.assertRaises(WiError):
                    library.import_file(self.root, self.name, 11435)
        self.assertEqual(library.import_file(self.root, self.name, 11435, concurrent), self.name)
        self.assertEqual(self.requests.count(("POST", "/api/create")), 1)

    def test_malformed_inventory_and_redirects_stop_before_upload(self):
        for code, reply in ((200, {}), (200, {"models": [None]}), (302, {"error": "private value"})):
            self.network.return_value.request.side_effect = lambda *_: self.respond(code, reply)
            with self.assertRaises(WiError) as error:
                library.import_file(self.root, self.name, 11435)
            self.assertNotIn("private value", str(error.exception))
            self.assertEqual(self.network.return_value.request.call_args.args[:2], ("GET", "/api/tags"))


if __name__ == "__main__":
    unittest.main()
