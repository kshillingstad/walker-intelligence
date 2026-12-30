"""The tmux CLI and user-service loop against synthetic sessions only."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from wi import config, indexing, tmux, tmux_index
from wi.commands import tmux as command
from wi.result import FAILURE, OK, UNAVAILABLE, USAGE


class TmuxService(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.marker = Path(tmp.name) / "paused"
        self.cfg = {"tmux_enabled": True, "pause_file": str(self.marker), "embedding_socket": ""}
        self.rows = [{"name": "ws-4", "pane": "%2", "session": "$1", "window": "@3",
                      "index": 3, "ref": "%2:test", "program": "make", "cwd": "/work"}]
        self.enterContext(patch.dict(os.environ, {"HOME": tmp.name, "XDG_RUNTIME_DIR": tmp.name}, clear=True))
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.panes = self.enterContext(patch.object(tmux, "panes", return_value=self.rows))
        self.read = self.enterContext(patch.object(tmux, "read", return_value="make done"))

    def cli(self, *args, expected=OK):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(command.run([*args, "--json"]), expected)
        self.assertEqual(err.getvalue(), "")
        return json.loads(out.getvalue())

    def test_reads_are_opt_in_and_pause_blocks_reads_but_allows_cleanup(self):
        self.cfg["tmux_enabled"] = False
        self.assertEqual(self.cli("list", expected=UNAVAILABLE)["error"]["code"], "tmux_disabled")
        self.cfg["tmux_enabled"] = True
        self.marker.touch()
        self.assertEqual(self.cli("search", "hello", expected=UNAVAILABLE)["error"]["code"], "paused")
        self.assertTrue(self.cli("clear")["result"]["cleared"])
        self.panes.assert_not_called()

    def test_list_reads_only_metadata_and_search_uses_lexical_fallback(self):
        self.assertEqual(self.cli("list")["result"]["panes"], self.rows)
        self.read.assert_not_called()
        tmux_index.refresh(self.cfg)
        self.assertEqual(self.cli("search", "make")["result"]["hits"][0]["text"], "make done")
        self.cli("clear")
        self.assertEqual(self.cli("search", "make")["result"]["hits"], [])
        self.cli("search", "  ", expected=USAGE)

    def test_pause_resume_disable_and_shutdown(self):
        stop = Mock()
        stop.is_set.return_value = False
        events = iter(["pause", "stay", "resume", "disable"])

        def tick(delay):
            self.assertEqual(delay, 2)
            event = next(events)
            if event == "pause":
                self.marker.touch()
            elif event == "resume":
                self.marker.unlink()
            elif event == "disable":
                self.cfg["tmux_enabled"] = False

        stop.wait.side_effect = tick
        with patch.object(tmux_index, "clear", wraps=tmux_index.clear) as clear:
            self.assertEqual(command.watch(stop), OK)
        self.assertEqual(clear.call_count, 2)
        self.assertEqual(self.read.call_count, 2)
        self.assertEqual(tmux_index.search("make", dict(self.cfg, tmux_enabled=True)), [])

    def test_index_only_opt_out_stops_polling_but_keeps_masked_list(self):
        self.cfg["tmux_index_enabled"] = False
        self.rows[0].update(name="OTP=175369", cwd="/build/PIN=8972", program="930584")
        row, = self.cli("list")["result"]["panes"]
        self.assertEqual(row["ref"], self.rows[0]["ref"])
        self.assertNotRegex(json.dumps(row), "175369|8972|930584")
        self.assertEqual(self.cli("search", "make", expected=UNAVAILABLE)["error"]["code"], "tmux_index_disabled")
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with patch.object(tmux_index, "refresh") as refresh:
            self.assertEqual(command.watch(stop), OK)
        stop.wait.assert_not_called()
        refresh.assert_not_called()
        self.read.assert_not_called()

    def test_live_index_switch_idles_and_resumes_the_same_watcher(self):
        indexing.set_enabled("terminal", False)
        self.assertTrue((self.marker.parent / ".config/wi/no-terminal-index").is_file())
        runtime = self.marker.parent / "wi" / tmux_index.FILE
        stop = Mock()
        stop.is_set.return_value = False
        polls = iter(["resume", "pause", "wait", "resume", "stop"])

        def next_poll(delay):
            self.assertEqual(delay, 2)
            event = next(polls)
            if event in ("resume", "wait"):
                self.assertFalse(runtime.exists())
                self.assertEqual(self.cli("search", "make", expected=UNAVAILABLE)["error"]["code"], "tmux_index_paused")
                if event == "resume":
                    indexing.set_enabled("terminal", True)
            else:
                self.assertTrue(runtime.is_file())
                self.assertEqual(self.cli("search", "make")["result"]["hits"][0]["text"], "make done")
                if event == "pause":
                    indexing.set_enabled("terminal", False)
                else:
                    self.cfg["tmux_index_enabled"] = False

        stop.wait.side_effect = next_poll
        self.assertEqual(command.watch(stop), OK)
        self.assertEqual(self.read.call_count, 2)
        self.assertFalse(runtime.exists())

    def test_sigterm_drops_index_and_restores_handler(self):
        before = signal.getsignal(signal.SIGTERM)
        with patch.object(tmux_index, "clear") as clear, patch.object(
                tmux_index, "refresh", side_effect=lambda _: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)):
            self.assertEqual(command.run(["watch"]), OK)
        clear.assert_called_once()
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_failure_clears_and_does_not_echo_private_error_text(self):
        with patch.object(tmux_index, "refresh", side_effect=OSError("private text")), patch.object(
                tmux_index, "clear") as clear, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(command.run(["watch"]), FAILURE)
        clear.assert_called_once()
        self.assertNotIn("private text", err.getvalue())
