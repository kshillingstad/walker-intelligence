"""Synthetic desktop and client identities. No interaction with the user's tmux server."""
from pathlib import Path
import unittest
from unittest.mock import call, patch

from wi import agent_terminal as terminal
from wi.result import WiError


class AgentTerminal(unittest.TestCase):
    def setUp(self):
        self.env = {"HYPRLAND_INSTANCE_SIGNATURE": "fixture"}
        self.ref = "%3:0123456789abcdef"
        self.row = dict(ref=self.ref, pane="%3", window="@2", session="$1", pid=42)
        self.resolve = self.enterContext(patch.object(terminal.tmux_agents, "resolve"))
        self.resolve.return_value = self.row
        self.clients = self.enterContext(patch.object(terminal.tmux, "clients", return_value={"$1": [135]}))
        self.select = self.enterContext(patch.object(terminal.tmux, "_call"))
        self.launch = self.enterContext(patch.object(terminal.subprocess, "Popen"))
        self.desk = self.enterContext(patch.object(terminal.desk, "Desk")).return_value
        self.desk.json.return_value = [{"address": "0x123", "pid": 54}, {"address": "0x44", "pid": 151}]

    def test_focus_attached_session_by_ancestry(self):
        with patch.object(Path, "read_bytes", side_effect=[b"135 (tmux: client) S 136 100", b"136 (zsh) S 54 101"]):
            terminal.open_agent(self.ref, self.env)
        self.assertEqual(self.resolve.call_args_list, [call(self.ref, self.env)] * 2)
        self.select.assert_called_once_with("select-window", "-t", "$1:@2", ";", "select-pane", "-t", "$1:@2.%3",
                                            env=self.env)
        self.desk.dispatch.assert_called_once_with("focuswindow", "address:0x123")
        self.launch.assert_not_called()

    def test_other_sessions_do_not_block_attaching_the_target(self):
        self.clients.return_value = {"$2": [141]}
        terminal.open_agent(self.ref, self.env)
        self.assertEqual(self.launch.call_args.args[0],
                         ["alacritty", "-e", "tmux", "-N", "attach-session", "-E", "-t", "$1:@2.%3"])
        self.assertIs(self.launch.call_args.kwargs["env"], self.env)
        self.select.assert_not_called()
        self.desk.json.assert_not_called()

    def test_unidentified_terminal_never_mirrors_or_switches(self):
        for addresses in [[], ["0xabc;other"], ["0x11", "0x12"]]:
            self.desk.json.return_value = [{"address": a, "pid": 135} for a in addresses]
            with patch.object(Path, "read_bytes", side_effect=FileNotFoundError), self.assertRaises(WiError):
                terminal.open_agent(self.ref, self.env)
        self.desk.dispatch.assert_not_called()
        self.select.assert_not_called()
        self.launch.assert_not_called()

    def test_stale_after_lookup(self):
        self.clients.return_value = {"$1": [54]}
        self.resolve.side_effect = [self.row, WiError("tmux_stale", "Pane changed")]
        with self.assertRaisesRegex(WiError, "Pane changed"):
            terminal.open_agent(self.ref, self.env)
        self.select.assert_not_called()
        self.launch.assert_not_called()
        self.desk.dispatch.assert_not_called()

    def test_changed_clients_never_focus_or_attach(self):
        for before, after in (({}, {"$1": [54]}), ({"$1": [54]}, {}), ({"$1": [54]}, {"$1": [151]})):
            with self.subTest(before=before, after=after):
                self.clients.side_effect = [before, after]
                with self.assertRaises(WiError) as error:
                    terminal.open_agent(self.ref, self.env)
                self.assertEqual(error.exception.code, "tmux_stale")
                self.select.assert_not_called()
                self.launch.assert_not_called()
                self.desk.dispatch.assert_not_called()

    def test_client_order_does_not_change_attachment(self):
        self.clients.side_effect = [{"$1": [54, 151]}, {"$1": [151, 54]}]
        terminal.open_agent(self.ref, self.env)
        self.desk.dispatch.assert_called_once_with("focuswindow", "address:0x123")
        self.launch.assert_not_called()

    def test_missing_terminal(self):
        self.clients.return_value = {}
        self.launch.side_effect = FileNotFoundError
        with self.assertRaisesRegex(WiError, "Alacritty"):
            terminal.open_agent(self.ref, self.env)
