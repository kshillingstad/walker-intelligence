"""Opt-in Ollama cache seeding with a fake SSH client and synthetic API responses."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from wi import config, model_preferences, ollama_seed
from wi.commands import models


TAG = "example:3b"
ROW = {"name": TAG, "model": TAG, "size": 1234, "digest": "a" * 64}


class SeedOrigin(unittest.TestCase):
    def setUp(self):
        self.http = self.enterContext(patch.object(ollama_seed, "HTTPConnection"))
        self.conn = self.http.return_value

    def replies(self, *responses):
        self.http.reset_mock()
        replies = []
        for data in responses:
            reply = MagicMock()
            reply.__enter__.return_value = reply
            reply.status = data if isinstance(data, int) else 200
            reply.read.return_value = json.dumps(data).encode()
            replies.append(reply)
        self.conn.getresponse.side_effect = replies

    def test_missing_tag_pulls_once_then_verifies(self):
        self.replies({"models": []}, {"status": "success"}, {"models": [ROW]})
        self.assertEqual(ollama_seed.seed(TAG), "seeded")
        for call in self.http.call_args_list:
            self.assertEqual(call.args[:2], ("127.0.0.1", 11434))
        calls = self.conn.request.call_args_list
        self.assertEqual([call.args[:2] for call in calls],
                         [("GET", "/api/tags"), ("POST", "/api/pull"), ("GET", "/api/tags")])
        body = calls[1].args[2] if len(calls[1].args) > 2 else calls[1].kwargs["body"]
        self.assertEqual(json.loads(body), {"model": TAG, "stream": False})

    def test_existing_tag_is_never_replaced(self):
        for prefix in ("", "registry.ollama.ai/library/"):
            self.replies({"models": [dict(ROW, name=prefix + TAG)]})
            self.assertEqual(ollama_seed.seed(TAG), "cached")
            self.assertEqual(self.conn.request.call_count, 1)
            self.assertEqual(self.conn.request.call_args.args[:2], ("GET", "/api/tags"))

    def test_origin_validates_tags_before_checking_its_own_store(self):
        for tag in (None, "example", "model:cloud", "example:local", "model:8b-cloud", "owner/tag:3b",
                    "wi-file-test:latest", "example:3b;false", "example:3b\n", "x" * 128 + ":1"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                ollama_seed.seed(tag)
        self.http.assert_not_called()

    def test_ambiguous_or_invalid_inventory_cannot_trigger_a_pull(self):
        for data in (307, {}, {"models": [None]}, {"models": [ROW, ROW]},
                     {"models": [dict(ROW, name=TAG.upper())]},
                     {"models": [dict(ROW, remote_host="remote")]},
                     {"models": [dict(ROW, remote_model="other:3b")]}):
            with self.subTest(data=data):
                self.replies(data)
                with self.assertRaises(ValueError):
                    ollama_seed.seed(TAG)
                self.assertEqual(self.conn.request.call_count, 1)

    def test_pull_must_succeed_and_return_the_requested_local_tag(self):
        for responses in ((307,), ({"error": "private details"},), ({"status": "loading"},),
                          ({"status": "success"}, {"models": []}),
                          ({"status": "success"}, {"models": [dict(ROW, name="other:3b", model="other:3b")]}),
                          ({"status": "success"}, {"models": [dict(ROW, remote_host="remote")]})):
            with self.subTest(responses=responses):
                self.replies({"models": []}, *responses)
                with self.assertRaises(ValueError) as raised:
                    ollama_seed.seed(TAG)
                self.assertNotIn("private details", str(raised.exception))
                self.assertEqual(self.conn.request.call_count, 1 + len(responses))


class SeedCommand(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"HOME": home}, clear=True))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("unexpected local network")))
        self.remote = self.enterContext(patch("subprocess.run"))
        self.remote.return_value = subprocess.CompletedProcess([], 0, b'"seeded"\n')
        model_preferences.save({"cache": {"ollama_host": "model-server"}})
        self.preferences = Path(home) / ".config/wi/models.json"

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = models.run(["seed", *args, "--json"])
        return code, json.loads(out.getvalue())

    def test_explicit_seed_only_uses_verified_cache_host(self):
        before = self.preferences.read_bytes()
        code, response = self.cli(TAG, "--allow-upstream")
        self.assertEqual(code, 0)
        self.assertEqual(response["operation"], "models.seed")
        self.assertIn("seeded", str(response["result"]))
        self.assertEqual(self.preferences.read_bytes(), before)
        self.assertEqual(self.remote.call_count, 1)
        command = self.remote.call_args.args[0]
        self.assertEqual(command[0], "ssh")
        for option in ("-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no",
                       "-oClearAllForwardings=yes", "model-server"):
            self.assertIn(option, command)

    def test_no_access_without_consent_valid_tag_and_configured_host(self):
        for args in ((TAG,), (TAG, "--allow-upstream", "--hf-auth"), ("example", "--allow-upstream"),
                     ("model:cloud", "--allow-upstream"), ("alias/other:3b", "--allow-upstream"),
                     ("bad:3b;false", "--allow-upstream")):
            with self.subTest(args=args):
                self.assertNotEqual(self.cli(*args)[0], 0)
        config.path().write_text(json.dumps({"pause_file": str(config.path())}))
        self.assertEqual(self.cli(TAG, "--allow-upstream")[1]["error"]["code"], "paused")
        config.path().write_text("{}")
        for cache in ({"hf_host": "different-host"}, {"ollama_host": "-ProxyCommand=bad"}):
            model_preferences.save({"cache": cache})
            self.assertNotEqual(self.cli(TAG, "--allow-upstream")[0], 0)
        self.remote.assert_not_called()

    def test_unknown_origin_reply_is_not_printed_or_treated_as_success(self):
        for status in (0, 1):
            self.remote.return_value = subprocess.CompletedProcess([], status, b'"private message"', b'private error')
            code, response = self.cli(TAG, "--allow-upstream")
            self.assertNotEqual(code, 0)
            self.assertNotIn("private", str(response))
