"""Foreground CLI discovery with a synthetic tmux server and Linux proc tree."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import tmux, tmux_agents
from wi.result import WiError


def stat(pid, name, *, state="S", group=92, session=88, tty=9, foreground=92, start=123):
    # Linux /proc/PID/stat through starttime. The command name may contain ')'.
    return f"{pid} ({name}) {state} 1 {group} {session} {tty} {foreground} " + "0 " * 13 + str(start)


class ForegroundDiscovery(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(root)
        self.config = self.base / "config.json"
        self.env = {"HOME": root, "XDG_RUNTIME_DIR": root, "WI_CONFIG": str(self.config)}
        self.config.write_text('{"tmux_enabled":true,"tmux_index_enabled":false}')
        self.shell = self.base / "88"
        self.job = self.base / "92"
        self.shell.mkdir()
        self.job.mkdir()
        (self.shell / "stat").write_text(stat(88, "zsh", group=88))
        (self.shell / "exe").symlink_to("/bin/zsh")
        (self.job / "stat").write_text(stat(92, "test ) job"))
        (self.job / "exe").symlink_to("/bin/codex")
        self.enterContext(patch.object(tmux_agents, "Path", lambda name: self.base / Path(name).relative_to("/proc")))
        self.enterContext(patch.object(tmux.asks, "proc_stat", return_value=("S", 40)))
        self.pane = b"14\t$0\t35\t@4\t3\t%2\t88\t0\t0\t\t\n"
        self.query = self.enterContext(patch.object(tmux, "_call", return_value=self.pane))

    def test_metadata_only_and_reused_foreground_pid_invalidates_old_click(self):
        row, = tmux_agents.activity(self.env)
        self.assertEqual((row["provider"], row["state"], row["manual"]), ("codex", "open", True))
        self.assertNotIn("pid", row)
        self.assertNotIn("window", row)
        self.assertEqual(tmux_agents.resolve(row["ref"], self.env)["pid"], 92)
        (self.job / "stat").write_text(stat(92, "codex", start=124))
        with self.assertRaises(WiError):
            tmux_agents.resolve(row["ref"], self.env)
        current, = tmux_agents.activity(self.env)
        self.assertNotEqual(current["ref"], row["ref"])
        (self.shell / "stat").write_text(stat(88, "zsh", group=88, foreground=88))
        self.assertEqual(tmux_agents.activity(self.env), [])
        with self.assertRaises(WiError):
            tmux_agents.resolve(current["ref"], self.env)
        for call in self.query.call_args_list:
            self.assertEqual(call.args[:3], ("list-panes", "-a", "-F"))
            self.assertNotRegex(call.args[3], "command|path|title|session_name|history")
        self.assertFalse((self.base / "wi").exists())

    def test_exact_executables_and_wrappers(self):
        for binary, name, expected in [(".opencode-wrapped", "node", "opencode"), ("bun", "claude", "claude"),
                                       ("node", "codex", "codex"), ("mycodex", "codex", None),
                                       ("node", "claude-other", None)]:
            with self.subTest(binary=binary, name=name):
                (self.job / "stat").write_text(stat(92, name))
                (self.job / "exe").unlink()
                (self.job / "exe").symlink_to("/bin/" + binary)
                job = tmux_agents._foreground(88)
                self.assertEqual(job and job[0], expected)

    def test_ignore_unrelated_stopped_and_vanished_jobs(self):
        with patch.object(tmux_agents.os, "getuid", return_value=self.job.stat().st_uid + 1):
            self.assertIsNone(tmux_agents._foreground(88))
        for fields in ({"tty": 10}, {"session": 46}, {"group": 22}, {"foreground": 88},
                       {"state": "Z"}, {"state": "T"}):
            with self.subTest(fields=fields):
                (self.job / "stat").write_text(stat(92, "codex", **fields))
                self.assertEqual(tmux_agents.activity(self.env), [])
        (self.job / "stat").unlink()
        self.assertEqual(tmux_agents.activity(self.env), [])

    def test_manual_bell_needs_no_runtime_dir_and_dead_pane_has_no_receipt(self):
        del self.env["XDG_RUNTIME_DIR"]
        self.query.return_value = b"14\t$0\t35\t@4\t3\t%2\t88\t1\t0\t\t\n"
        row, = tmux_agents.activity(self.env)
        self.assertEqual((row["state"], row["manual"]), ("alert", True))
        self.query.return_value = b"14\t$0\t35\t@4\t3\t%2\t88\t0\t1\t7\t\n"
        self.assertEqual(tmux_agents.activity(self.env), [])

    def test_discovery_opt_out_keeps_tracked_launches(self):
        self.config.write_text('{"tmux_enabled":true,"tmux_discover_agents":false}')
        with patch.object(tmux_agents, "_foreground", side_effect=AssertionError):
            self.assertEqual(tmux_agents.activity(self.env), [])
            self.query.assert_not_called()
            self.track()
            row, = tmux_agents.activity(self.env)
            self.assertFalse(row["manual"])

    def track(self):
        row = dict(pane="%2", session_ref=tmux._ref("$0", 14, 40, "35"), window="@4", pid=88)
        tmux_agents.track(row, "codex", self.env)

    def test_linked_pane_is_listed_once_and_prefers_tracked_session(self):
        self.track()
        linked = self.pane.replace(b"$0", b"$1")
        for order in (self.pane + linked, linked + self.pane):
            self.query.return_value = order
            row, = tmux_agents.activity(self.env)
            self.assertEqual((row["session"], row["manual"]), ("$0", False))
