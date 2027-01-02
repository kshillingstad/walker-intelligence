"""Synthetic local turn indicators with no real agents or user tmux socket."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from wi import agent_signals as signals, asks, tmux, tmux_agents


class AgentSignals(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {"HOME": str(self.home), "TMUX_TMPDIR": str(self.home), "LANG": "C.UTF-8"}
        self.row = {"provider": "codex", "ref": "%8:" + "b" * 16, "state": "open", "pid": os.getpid()}
        self.enterContext(patch.dict(signals._seen, clear=True))

    def test_codex_ready_only_after_observed_work_on_this_pane(self):
        def status(hint, **extra):
            return signals.signal({**self.row, "hint": hint, **extra}, self.env)

        self.assertIsNone(status("idle"))
        self.assertEqual(status("waiting"), "waiting")
        self.assertIsNone(status("idle"))
        self.assertEqual(status("working"), "working")
        self.assertEqual(status("waiting", state="alert"), "waiting")
        self.assertEqual(status("working"), "working")
        self.assertIsNone(status("idle", pid=self.row["pid"] + 1))
        self.assertIsNone(status("idle", ref="%8:" + "c" * 16))
        self.assertEqual(status("idle"), "done")
        self.assertEqual(status("idle"), "done")
        self.assertIsNone(status("idle", state="exited"))
        self.assertIsNone(status("idle"))
        self.assertIsNone(status("idle", state="alert"))

    def test_no_cli_or_metadata_reads_for_unverified_or_unsupported_rows(self):
        with patch.object(signals.claude_sessions, "_object", side_effect=AssertionError), \
                patch.object(subprocess, "run", side_effect=AssertionError):
            for overrides in ({"pid": True}, {"pid": -1}, {"ref": "../invalid"}, {"state": "failed"},
                              {"provider": "opencode"}, {"provider": "other"}):
                self.assertIsNone(signals.signal({**self.row, "provider": "claude", "hint": "waiting", **overrides}, self.env))
            for hint in (None, "private name", "done", "", []):
                self.assertIsNone(signals.signal(dict(self.row, hint=hint), self.env))

    def test_rapid_or_unobserved_changes_do_not_turn_a_wait_into_completion(self):
        for hint, expected in (("idle", None), ("idle", None), ("working", "working"),
                               ("waiting", "waiting"), ("idle", None), ("working", "working"),
                               ("", None), ("idle", None), ("working", "working"), ("idle", "done"),
                               ("waiting", "waiting"), ("working", "working"), ("idle", "done")):
            self.assertEqual(signals.signal(dict(self.row, hint=hint), self.env), expected)

    def test_opencode_rejects_manual_or_unbound_sessions(self):
        base = dict(self.row, provider="opencode", hint="working", opencode="done")
        for override in ({}, {"manual": True}, {"manual": False, "state": "exited"},
                         {"manual": False, "opencode": "idle"}, {"manual": False, "opencode": "other"},
                         {"manual": False, "ref": "invalid"}):
            self.assertIsNone(signals.signal({**base, **override}, self.env))

    def test_claude_only_uses_matching_live_status_and_ignores_private_fields(self):
        pid = os.getpid()
        row = dict(self.row, provider="claude", hint="working")
        root = self.home / "custom"
        self.env["CLAUDE_CONFIG_DIR"] = str(root)
        path = root / "sessions" / f"{pid}.json"
        path.parent.mkdir(parents=True)
        start = asks.proc_stat(pid)[1]
        self.assertIsNone(signals.signal(row, self.env))
        for status, expected in (("idle", None), ("busy", "working"), ("waiting", "waiting"),
                                 ("busy", "working"), ("idle", "done"), ("unknown", None)):
            path.write_text(json.dumps(dict(status=status, pid=pid, procStart=str(start),
                                            waitingFor="private", name="private", sessionId="private")))
            self.assertEqual(signals.signal(row, self.env), expected)
            self.assertNotIn("private", str(signals._seen))
        for bad in ({"pid": pid + 1}, {"procStart": start - 1}):
            path.write_text(json.dumps({"status": "waiting", "pid": pid, **bad}))
            self.assertIsNone(signals.signal(row, self.env))
        path.write_text("not JSON")
        self.assertIsNone(signals.signal(row, self.env))
        path.unlink()
        os.mkfifo(path)
        self.assertIsNone(signals.signal(row, self.env))
        path.unlink()
        target = self.home / "outside"
        target.write_text(json.dumps(dict(status="waiting", pid=pid)))
        path.symlink_to(target)
        self.assertIsNone(signals.signal(row, self.env))

    def private_server(self):
        binary = shutil.which("tmux")
        if not binary:
            self.skipTest("tmux unavailable")

        def command(*args):
            return subprocess.run([binary, "-f", "/dev/null", *args], env=self.env,
                                  capture_output=True, text=True, timeout=5)

        server = command("new-session", "-ds", "test", "/bin/sh", "-c", "read -r line")
        if "Operation not permitted" in server.stderr:
            self.skipTest("sandbox blocks private Unix sockets")
        self.assertEqual(server.returncode, 0, server.stderr)
        self.addCleanup(command, "kill-server")
        cfg = self.home / "test.json"
        cfg.write_text('{"tmux_enabled":true,"tmux_discover_agents":false}')
        (self.home / "tmux").symlink_to(binary)
        env = dict(self.env, WI_CONFIG=str(cfg), XDG_RUNTIME_DIR=str(self.home), PATH=str(self.home))
        return command, env

    def test_private_tmux_transmits_only_a_fixed_indicator(self):
        command, env = self.private_server()
        for title, expected in (("⠏ private", "working"), ("● ⠹ private", "working"),
                                ("[ ! ] Action Required | private", "waiting"),
                                ("[ . ] Action Required", "waiting"), ("private ⠙", "idle"),
                                ("private [ ! ] Action Required", "idle"), ("idle name", "idle")):
            self.assertEqual(command("select-pane", "-T", title).returncode, 0)
            self.assertEqual(command("display-message", "-p", signals.FORMAT).stdout, expected + "\n")

        # The standard activity API must not gain titles, status hints or
        # new states when only the interactive picker asks for these.
        tmux_agents.track(tmux.panes(env)[0], "codex", env)
        for title, state in (("[ ! ] Action Required | private", "waiting"),
                             ("⠋ private", "working"), ("private", "done")):
            self.assertEqual(command("select-pane", "-T", title).returncode, 0)
            public, = tmux_agents.activity(env)
            picker, = tmux_agents.activity(env, signals=True)
            self.assertEqual(public["state"], "open")
            self.assertEqual(picker, dict(public, state=state))
            self.assertNotIn("hint", picker)
            self.assertNotIn("private", str(picker))

    def test_only_verified_opencode_panes_report_explicit_tui_states(self):
        command, env = self.private_server()
        row, = tmux.panes(env)
        tmux_agents.track(row, "opencode", env)
        self.assertEqual(command("select-pane", "-T", "[ ! ] Action Required").returncode, 0)
        self.assertEqual(command("set-option", "-p", "@wi_agent_state", "done").returncode, 0)
        self.assertEqual(tmux_agents.activity(env, signals=True)[0]["state"], "open")
        self.assertEqual(command("set-option", "@wi_agents", "1").returncode, 0)
        self.assertEqual(command("set-option", "-p", "@wi_launch_pid", str(row["pid"] + 1)).returncode, 0)
        self.assertEqual(tmux_agents.activity(env, signals=True)[0]["state"], "open")
        self.assertEqual(command("set-option", "-p", "@wi_launch_pid", str(row["pid"])).returncode, 0)
        for field, state in (("", "open"), ("idle", "open"), ("working", "working"),
                             ("waiting", "waiting"), ("done", "done"), ("waiting\nprivate\tdata", "open")):
            self.assertEqual(command("set-option", "-p", "@wi_agent_state", field).returncode, 0)
            public, = tmux_agents.activity(env)
            picker, = tmux_agents.activity(env, signals=True)
            self.assertEqual(public["state"], "open")
            self.assertEqual(picker, dict(public, state=state))
            self.assertNotIn("opencode", set(picker))
