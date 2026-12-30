"""Exercise wi models cache against synthetic inventories only."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from wi import config, model_preferences
from wi.commands import models


class ModelCacheCommands(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(home), "WI_OLLAMA_PORT": "11435"}, clear=True))
        self.hub = home / "hub"
        self.revision = "e" * 40
        file = self.hub / "models--example--encoder/snapshots" / self.revision / "small.gguf"
        file.parent.mkdir(parents=True)
        file.write_bytes(b"weights")
        os.utime(file, (1700000000, 1700000000))
        self.cache = {"ollama_host": "model-server", "hf_root": str(self.hub)}
        model_preferences.save({"cache": self.cache})
        self.rows = [{"name": "beta:8b", "modified": 1690000000, "bytes": 5000000000, "sha256": "b" * 64},
                     {"name": "alpha:3b", "modified": 1710000000, "bytes": 2000000000, "sha256": "a" * 64}]
        self.remote = self.enterContext(patch("subprocess.run"))
        self.remote.return_value = subprocess.CompletedProcess([], 0, json.dumps(self.rows).encode())
        self.local = self.enterContext(patch("wi.model_inventory.ollama", return_value=self.rows))

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = models.run([*args, "--json"])
        return code, json.loads(out.getvalue())

    def test_combined_default_is_newest_first_and_never_queries_local_ollama(self):
        code, response = self.cli("cache")
        self.assertEqual(code, 0)
        self.assertEqual(response["operation"], "models.cache")
        first, middle, last = response["result"]
        self.assertEqual(first, dict(self.rows[1], source="ollama"))
        self.assertEqual(last, dict(self.rows[0], source="ollama"))
        self.assertEqual((middle["source"], middle["revision"], middle["file"], middle["bytes"]),
                         ("hf", self.revision, "small.gguf", 7))
        self.local.assert_not_called()
        command = self.remote.call_args.args[0]
        self.assertEqual(command[0], "ssh")
        for option in ("-oStrictHostKeyChecking=yes", "-oBatchMode=yes", "-oForwardAgent=no",
                       "-oClearAllForwardings=yes", "model-server"):
            self.assertIn(option, command)

    def test_source_selection_and_filter_stay_scoped(self):
        rows = self.cli("cache", "local", "--filter", "BeTa")[1]["result"]
        self.assertEqual(rows, [dict(self.rows[0], source="local")])
        self.local.assert_called_once_with(11435)
        self.assertEqual(self.cli("cache", "hf", "--filter", "missing")[1]["result"], [])
        self.remote.assert_not_called()
        for order, names in (("size", ["beta:8b", "alpha:3b"]), ("name", ["alpha:3b", "beta:8b"])):
            rows = self.cli("cache", "ollama", "--sort", order)[1]["result"]
            self.assertEqual([row["name"] for row in rows], names)

    def test_table_includes_name_utc_date_and_decimal_size(self):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(StringIO()):
            self.assertEqual(models.run(["cache", "ollama", "--filter", "alpha"]), 0)
        self.assertIn("Modified UTC", out.getvalue())
        self.assertRegex(out.getvalue(), r"ollama\s+2024-03-09\s+2\.00 GB\s+alpha:3b")
        header, row = out.getvalue().splitlines()
        self.assertEqual(header.index("Name"), row.index("alpha:3b"))
        self.assertNotIn("beta:8b", out.getvalue())

    def test_remote_failure_exposes_no_raw_output_and_keeps_other_sources(self):
        self.remote.return_value = subprocess.CompletedProcess([], 1, b"private diagnostic", b"private error")
        code, response = self.cli("cache")
        self.assertEqual(code, 0)
        self.assertEqual([row["source"] for row in response["result"]], ["hf"])
        self.assertTrue(response["warnings"])
        self.assertNotIn("private", str(response))
        model_preferences.save({"cache": dict(self.cache, hf_host="second-server")})
        self.assertNotEqual(self.cli("cache")[0], 0)
        for raw in (b"private diagnostic", b'[{"name":"not enough fields"}]', b'{"error":"private"}'):
            self.remote.return_value = subprocess.CompletedProcess([], 0, raw)
            code, response = self.cli("cache", "ollama")
            self.assertNotEqual(code, 0)
            self.assertNotIn("private", str(response))

    def test_missing_or_invalid_host_cannot_fall_back(self):
        for cache in ({"hf_host": "hub-server", "hf_root": str(self.hub)}, {"ollama_host": "-ProxyCommand=bad"}):
            model_preferences.save({"cache": cache})
            self.assertNotEqual(self.cli("cache", "ollama")[0], 0)
        self.remote.assert_not_called()
        self.local.assert_not_called()

    def test_pause_and_invalid_flags_prevent_access(self):
        for args in [("cache", "--allow-upstream"), ("cache", "hf", "--hf-auth"), ("cache", "hf", "--file", "x.gguf"),
                     ("cache", "hf", "--kind", "image"), ("cache", "wrong"), ("list", "--sort", "name"),
                     ("pull", "beta:8b", "--filter", "beta")]:
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[0], 2)
        config.path().write_text(json.dumps({"pause_file": str(config.path())}))
        self.assertEqual(self.cli("cache")[1]["error"]["code"], "paused")
        self.remote.assert_not_called()
        self.local.assert_not_called()
