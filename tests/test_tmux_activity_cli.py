"""Synthetic terminal-agent metadata and CLI routing, without a tmux server."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import cli
from wi.result import FAILURE, OK, UNAVAILABLE, USAGE, WiError


class TerminalAgentCommands(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"HOME": root, "XDG_RUNTIME_DIR": root}, clear=True))
        self.marker = Path(root) / "paused"
        self.cfg = {"tmux_enabled": True, "tmux_index_enabled": False, "pause_file": str(self.marker)}
        self.enterContext(patch("wi.config.load", return_value=self.cfg))
        self.enterContext(patch("wi.tmux.read", side_effect=AssertionError("No pane captures")))
        self.ref = "%4:0123456789abcdef"
        self.row = {"provider": "codex", "session": "$1", "index": 3, "pane": "%4",
                    "state": "alert", "exit": None, "ref": self.ref}
        self.activity = self.enterContext(patch("wi.tmux_agents.activity", return_value=[self.row]))
        self.open = self.enterContext(patch("wi.agent_terminal.open_agent"))

    def run_cli(self, *args, expected=OK):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(cli.main(args), expected)
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_activity_separates_terminal_bells_from_chat_approvals(self):
        chat = {"state": "waiting", "title": "Build", "session": "ses_test", "kind": "chat"}
        with patch("wi.asks.engine_activity", return_value=(1, 1, [chat])) as engine:
            self.run_cli("asks", "--bar")
            self.activity.assert_not_called()
            out = self.run_cli("asks", "--activity")
            self.assertEqual(out.count("\n"), 1)
            result = json.loads(out)
            self.assertEqual(result.pop("agents"), [self.row])
            self.assertEqual(result, {"items": [chat], "running": 1, "waiting": 1, "unseen": 0,
                                      "tooltip": "Approval needed · Build"})
            self.activity.return_value = []
            self.assertEqual(json.loads(self.run_cli("asks", "--activity")), result)
            self.activity.side_effect = OSError("synthetic failure")
            self.assertEqual(json.loads(self.run_cli("asks", "--activity")), result)
            self.activity.side_effect = None
            self.activity.return_value = [self.row]
            engine.side_effect = OSError("engine stopped")
            self.assertEqual(json.loads(self.run_cli("asks", "--activity"))["agents"], [self.row])

    def test_list_and_open_without_indexing(self):
        listing = self.run_cli("tmux", "agents")
        for text in ("codex", "alert", self.ref):
            self.assertIn(text, listing)
        rows = json.loads(self.run_cli("tmux", "agents", "--json"))
        self.assertEqual(rows["operation"], "tmux.agents")
        self.assertEqual(rows["result"], {"agents": [self.row]})
        self.open.assert_not_called()
        opened = json.loads(self.run_cli("tmux", "open", self.ref, "--json"))
        self.assertEqual(opened["result"], {"opened": True})
        self.open.assert_called_once_with(self.ref)

    def test_open_requires_current_ref(self):
        for malformed in ("%4", "$1", "other", self.ref + " extra"):
            self.run_cli("tmux", "open", malformed, "--json", expected=USAGE)
        self.open.assert_not_called()
        self.open.side_effect = WiError("tmux_stale", "Pane closed.")
        result = json.loads(self.run_cli("tmux", "open", self.ref, "--json", expected=FAILURE))
        self.assertEqual(result["error"]["code"], "tmux_stale")

    def test_disabled_and_paused_block_both_commands(self):
        for setting in ("disabled", "paused"):
            self.cfg["tmux_enabled"] = setting != "disabled"
            if setting == "paused":
                self.marker.touch()
            for args in (("agents",), ("open", self.ref)):
                self.run_cli("tmux", *args, "--json", expected=UNAVAILABLE)
        self.open.assert_not_called()
        self.activity.assert_not_called()
