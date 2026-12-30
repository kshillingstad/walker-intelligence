"""Synthetic Ollama catalog responses, without network access or user data."""
from http.client import BadStatusLine
import json
from unittest import TestCase
from unittest.mock import patch

from wi import model_inventory as inventory


class OllamaInventory(TestCase):
    def setUp(self):
        self.http = self.enterContext(patch.object(inventory, "HTTPConnection"))
        self.conn = self.http.return_value
        self.reply = self.conn.getresponse.return_value.__enter__.return_value
        self.reply.status = 200

    def rows(self, models):
        self.reply.read.return_value = json.dumps({"models": models}).encode()
        return inventory.ollama(11434)

    def test_local_metadata_only(self):
        models = self.rows([
            {"name": "example:9b-q4_K_M", "modified_at": "2026-01-01T01:00:00.234567809+01:00",
             "size": 4700000000, "digest": "sha256:" + "A" * 64, "details": {"private": "omitted"}},
            {"name": "example/encoder:1b", "size": 43, "digest": "f" * 64,
             "modified_at": "2026-01-01T00:00:00Z"},
            {"name": "tiny:v1", "size": 11, "modified_at": "unknown", "digest": "malformed"}])
        self.assertEqual(models, [
            {"name": "example:9b-q4_K_M", "modified": 1767225600, "bytes": 4700000000, "sha256": "a" * 64},
            {"name": "example/encoder:1b", "modified": 1767225600, "bytes": 43, "sha256": "f" * 64},
            {"name": "tiny:v1", "modified": 0, "bytes": 11, "sha256": ""}])
        self.http.assert_called_once_with("127.0.0.1", 11434, timeout=4)
        self.conn.request.assert_called_once_with("GET", "/api/tags")
        self.reply.read.assert_called_once_with(inventory.LIMIT + 1)
        self.conn.close.assert_called_once()

    def test_skip_aliases_and_invalid_rows(self):
        invalid = [None, 5, "x:1\n", "../bad", "model:1;cmd", "\x1b[31m", "host:80/model:v2", "x" * 129,
                   "m:cloud", "example:large-CLOUD", "name-cloud:latest"]
        rows = [{"name": name, "size": 1} for name in invalid]
        rows += [{"name": "size:1", "size": size} for size in (None, -1, True, 3.2, "5", 2**63)]
        rows += [None, [], {"name": "ambiguous:latest", "size": 1}, {"name": "AMBIGUOUS", "remote_host": "away"},
                 {"name": "remote:v1", "remote_model": "other"}, {"name": "remote:v1", "size": 1}]
        self.assertEqual(self.rows(rows), [])
        self.assertEqual(self.rows(list(reversed(rows))), [])

    def test_failures_do_not_leak_server_text_or_follow_redirects(self):
        self.reply.status = 307
        with self.assertRaises(ValueError):
            self.rows([])
        self.conn.request.assert_called_once()
        self.reply.read.assert_not_called()
        self.reply.status = 200
        for raw in (b"[]", b"{}", b'{"models":{},"error":"private"}', b"\xff", b"[" * 2000,
                    b'{"models":[]}' + b" " * inventory.LIMIT):
            with self.assertRaisesRegex(ValueError, "^Invalid Ollama inventory$"):
                self.reply.read.return_value = raw
                inventory.ollama(11434)
        with self.assertRaises(ValueError):
            self.rows([{}] * 4097)
        self.conn.getresponse.side_effect = BadStatusLine("private")
        with self.assertRaisesRegex(ValueError, "^Invalid Ollama inventory$"):
            inventory.ollama(11434)

    def test_invalid_port_rejected_before_connect(self):
        for port in (True, None, "11434", 0, 65536):
            with self.assertRaises(ValueError):
                inventory.ollama(port)
        self.http.assert_not_called()
