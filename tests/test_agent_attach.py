"""Private server and pseudoterminals. No user agents, sockets or keystrokes."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from wi import agent_attach, agent_terminal, tmux, tmux_agents
from wi.result import WiError


class EmbeddedClient(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory(prefix="wi-pty-"))
        self.home = Path(home)
        self.config = self.home / "config.json"
        self.config.write_text('{"tmux_enabled":true,"tmux_discover_agents":false}')
        self.env = {"HOME": home, "XDG_RUNTIME_DIR": home, "TMUX_TMPDIR": home, "PATH": home,
                    "LANG": "C.UTF-8", "WI_CONFIG": str(self.config), "OPENCODE_SERVER_PASSWORD": "fake",
                    "PROVIDER_TOKEN": "fake", "TMUX_PANE": "%9"}
        binary = shutil.which("tmux")
        if not binary:
            self.skipTest("tmux unavailable")
        (self.home / "tmux").symlink_to(binary)
        for name in ("codex", "claude"):
            script = self.home / name
            script.write_text("#!/bin/sh\nread -r line\n")
            script.chmod(0o700)
        probe = self.command("-N", "list-sessions")
        if b"Operation not permitted" in probe.stderr:
            self.skipTest("private Unix sockets unavailable")
        self.assertIn(home.encode(), probe.stderr)
        self.addCleanup(self.command, "-N", "kill-server")

    def command(self, *args):
        return subprocess.run(["tmux", *args], env=self.env, capture_output=True, timeout=5)

    def spawn(self, argv, env):
        try:
            master, slave = os.openpty()
        except OSError:
            self.skipTest("pseudoterminals unavailable")
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        client = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(self.stop, client)
        return client

    @staticmethod
    def stop(client):
        if client.poll() is None:
            client.terminate()
            client.wait(3)

    def open(self, ref):
        argv, env = agent_attach.attach(ref, self.env)
        self.assertTrue(os.path.isabs(argv[0]))
        self.assertEqual(env["TERM"], "xterm-256color")
        self.assertFalse(set(env) & {"TMUX", "TMUX_PANE", "WI_CONFIG", "PROVIDER_TOKEN", "OPENCODE_SERVER_PASSWORD"})
        client = self.spawn(argv, env)
        for _ in range(100):
            if agent_attach.showing(ref, client.pid, self.env):
                return client
            self.assertIsNone(client.poll())
            time.sleep(.01)
        self.fail("the client did not attach to its selected pane")

    def test_independent_views_do_not_steal_focus_or_leave_mirrors(self):
        one = agent_terminal.start_agent("claude", self.home, self.env)
        left = self.open(one)
        two = agent_terminal.start_agent("codex", self.home, self.env)
        right = self.open(two)
        self.assertTrue(agent_attach.showing(one, left.pid, self.env))
        self.assertFalse(agent_attach.showing(one, right.pid, self.env))
        self.assertTrue(agent_attach.showing(two, right.pid, self.env))
        self.assertEqual(len(tmux.panes(self.env)), 2)
        self.assertEqual(len(tmux_agents.snapshot(self.env)), 2)
        self.stop(left)
        self.assertTrue(agent_attach.showing(two, right.pid, self.env))
        self.stop(right)
        self.assertFalse(tmux.clients(self.env))
        self.assertEqual(len(tmux.panes(self.env)), 2)
        self.assertEqual({r["ref"] for r in tmux_agents.snapshot(self.env)}, {one, two})

    def test_detach_switch_and_detect_changed_window_in_a_legacy_session(self):
        one = agent_terminal.start_agent("claude", self.home, self.env)
        self.assertEqual(self.command("new-window", "-d", str(self.home / "codex"), "--test").returncode, 0)
        extra = next(row for row in tmux.panes(self.env) if not row["active"])
        tmux_agents.track(extra, "codex", self.env)
        two = next(r["ref"] for r in tmux_agents.snapshot(self.env) if r["ref"] != one)
        client = self.open(two)
        self.assertFalse(agent_attach.showing(one, client.pid, self.env))
        self.assertFalse(agent_attach.showing(two, client.pid + 1, self.env))
        with self.assertRaises(WiError) as raised:
            agent_attach.attach(one, self.env)
        self.assertEqual(raised.exception.code, "agent_external")
        self.assertTrue(agent_attach.showing(two, client.pid, self.env))
        self.stop(client)
        other = self.open(one)
        self.assertEqual(len(tmux_agents.snapshot(self.env)), 2)
        self.assertEqual(self.command("select-window", "-t", tmux_agents.resolve(two, self.env)["window"]).returncode, 0)
        self.assertFalse(agent_attach.showing(one, other.pid, self.env))
        self.assertTrue(agent_attach.showing(two, other.pid, self.env))

    def test_late_attach_does_not_switch_an_existing_client(self):
        one = agent_terminal.start_agent("codex", self.home, self.env)
        pending = agent_attach.attach(one, self.env)
        existing = self.open(one)
        self.spawn(*pending).wait(timeout=3)
        self.assertTrue(agent_attach.showing(one, existing.pid, self.env))

    def test_reused_numeric_ids_never_attach_to_a_replacement(self):
        ref = agent_terminal.start_agent("codex", self.home, self.env)
        old = agent_attach.attach(ref, self.env)
        self.assertEqual(self.command("kill-server").returncode, 0)
        replacement = agent_terminal.start_agent("codex", self.home, self.env)
        self.assertNotEqual(ref, replacement)
        self.assertEqual(ref.partition(":")[0], replacement.partition(":")[0])
        with self.assertRaises(WiError):
            agent_attach.attach(ref, self.env)
        self.spawn(*old).wait(timeout=3)
        self.assertFalse(tmux.clients(self.env))

    def test_completed_agent_is_viewable(self):
        (self.home / "codex").write_text("#!/bin/sh\nexit 4\n")
        ref = agent_terminal.start_agent("codex", self.home, self.env)
        for _ in range(100):
            if tmux_agents.resolve(ref, self.env)["state"] == "failed":
                break
            time.sleep(.01)
        self.assertEqual(tmux_agents.resolve(ref, self.env)["state"], "failed")
        self.open(ref)

    def test_manual_unmanaged_or_split_session_refused(self):
        with patch.object(tmux_agents, "resolve", return_value={"manual": True}), self.assertRaises(WiError):
            agent_attach.attach("%1:0123456789abcdef", self.env)
        ref = agent_terminal.start_agent("codex", self.home, self.env)
        for command in (("set-option", "@wi_agents", "0"), ("set-option", "@wi_agents", "1"),
                        ("split-window", "-d", "/bin/sh", "-c", "read -r line")):
            self.assertEqual(self.command(*command).returncode, 0)
            if command[-1] != "1":
                with self.assertRaises(WiError):
                    agent_attach.attach(ref, self.env)
        self.assertFalse(tmux.clients(self.env))

    def test_renamed_or_grouped_session_refused(self):
        ref = agent_terminal.start_agent("codex", self.home, self.env)
        session = tmux_agents.resolve(ref, self.env)["session"]
        for name in ("wi-agents-backup", "wi-agents-1", "wi-agents-002"):
            self.assertEqual(self.command("rename-session", "-t", session, name).returncode, 0)
            with self.assertRaises(WiError):
                agent_attach.attach(ref, self.env)
        self.assertEqual(self.command("rename-session", "-t", session, "wi-agents-10").returncode, 0)
        pending = agent_attach.attach(ref, self.env)
        self.assertEqual(self.command("new-session", "-d", "-s", "foreign", "-t", "wi-agents-10").returncode, 0)
        with self.assertRaises(WiError):
            agent_attach.attach(ref, self.env)
        self.spawn(*pending).wait(timeout=3)
        self.assertFalse(tmux.clients(self.env))

    def test_no_access_while_paused_or_disabled(self):
        with patch.object(tmux, "_call", side_effect=AssertionError):
            for config in ("{}", '{"tmux_enabled":true,"pause_file":"~/config.json"}'):
                self.config.write_text(config)
                with self.assertRaises(WiError):
                    agent_attach.attach("%1:0123456789abcdef", self.env)
                self.assertFalse(agent_attach.showing("%1:0123456789abcdef", 100, self.env))
