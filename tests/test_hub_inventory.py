"""Metadata-only Hub inventory over synthetic snapshot trees."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from wi import hub_inventory as hub


class HubInventory(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "hub"
        self.repo = self.root / "models--test-team--Model.4"
        self.revision = "a" * 40
        self.folder = self.repo / "snapshots" / self.revision
        self.folder.mkdir(parents=True)
        self.blob = self.repo / "blobs" / ("b" * 64)
        self.blob.parent.mkdir()
        self.blob.write_bytes(b"fixture")
        os.utime(self.blob, (1700000000, 1700000000))

    def rows(self):
        return hub.inventory(str(self.root))

    def test_nested_link_reports_blob_metadata_without_opening_weights(self):
        sub = self.folder / "nested"
        sub.mkdir()
        (sub / "Model-Q4.gguf").symlink_to("../../../blobs/" + self.blob.name)
        with patch.object(os, "open", wraps=os.open) as opened:
            self.assertEqual(self.rows(), [{
                "name": "test-team/Model.4@aaaaaaaaaaaa/nested/Model-Q4.gguf",
                "repo": "test-team/Model.4", "revision": self.revision, "file": "nested/Model-Q4.gguf",
                "bytes": 7, "modified": 1700000000, "sha256": self.blob.name}])
            for call in opened.call_args_list:
                self.assertTrue(call.args[1] & os.O_DIRECTORY)

    def test_snapshot_copies_and_short_blob_names_have_no_digest(self):
        (self.folder / "vae.safetensors").write_bytes(b"copy")
        short = self.blob.rename(self.blob.parent / ("9" * 40))
        (self.folder / "base.GGUF").symlink_to("../../blobs/" + short.name)
        (self.folder / "config.json").write_text("{}")
        (self.folder / "incomplete.gguf").touch()
        os.mkfifo(self.folder / "fake.gguf")
        self.assertEqual([(r["file"], r["bytes"], r["sha256"]) for r in self.rows()],
                         [("base.GGUF", 7, ""), ("vae.safetensors", 4, "")])

    def test_never_follow_links_outside_repository(self):
        (self.folder / "absolute.gguf").symlink_to(self.blob)
        (self.folder / "nested").symlink_to(self.base)
        (self.root / "models--example--alias").symlink_to(self.repo)
        (self.folder.parent / ("c" * 40)).symlink_to(self.folder)
        (self.folder / "path.gguf").symlink_to("../../blobs/../../secret.gguf")
        (self.folder / "blob.gguf").symlink_to("../../blobs/" + self.blob.name)
        outside = self.blob.rename(self.base / "secret.gguf")
        self.blob.symlink_to(outside)
        self.assertEqual(self.rows(), [])
        self.blob.unlink()
        self.blob.parent.rmdir()
        self.blob.parent.symlink_to(self.base)
        outside.rename(self.base / self.blob.name)
        self.assertEqual(self.rows(), [])

    def test_invalid_root_or_layout(self):
        for bad in (None, ".", "/", "/tmp/../bad", ""):
            with self.assertRaises(ValueError):
                hub.inventory(bad)
        (self.base / "alias").symlink_to(self.root)
        with self.assertRaises(OSError):
            hub.inventory(str(self.base / "alias"))
        (self.folder / "invalid\nname.gguf").write_bytes(b"bad")
        for path in (self.folder.parent / "main", self.folder / "a/b/c/d",
                     self.root / "datasets--org--model/snapshots" / self.revision):
            path.mkdir(parents=True)
            (path / "ignored.gguf").write_bytes(b"bad")
        self.assertEqual(self.rows(), [])

    def test_bounded_and_standalone(self):
        for name in ("first.gguf", "second.gguf"):
            (self.folder / name).write_bytes(b"ok")
        with patch.object(hub, "MAX_ROWS", 1):
            self.assertEqual(len(self.rows()), 1)
        with patch.object(hub, "MAX_ENTRIES", 2):
            self.assertEqual(self.rows(), [])
        code = Path(hub.__file__).read_text() + "\nimport sys; print(len(inventory(sys.argv[1])))"
        result = subprocess.check_output([sys.executable, "-I", "-S", "-B", "-c", code, str(self.root)])
        self.assertEqual(result.strip(), b"2")
