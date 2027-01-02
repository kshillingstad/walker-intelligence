"""A private tmux server with three stub CLIs. No prompts or real user agents."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from wi import agent_terminal, bar_processes, tmux, tmux_agents
from wi.result import WiError


class AgentLaunch(unittest.TestCase):
    SESSION = "019eaaaa-aaaa-7000-b000-123456789abc"

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory(prefix="wi-agent-"))
        self.home = Path(home)
        self.config = self.home / "config.json"
        self.config.write_text('{"tmux_enabled":true,"tmux_discover_agents":false}')
        self.folder = self.home / "project α #{pid} #a $(ignored);"
        self.folder.mkdir()
        self.env = {"HOME": home, "TMUX_TMPDIR": home, "XDG_RUNTIME_DIR": home, "PATH": home, "LANG": "C.UTF-8",
                    "WI_CONFIG": str(self.config), "WI_TEST": "synthetic", "OPENCODE_SERVER_PASSWORD": "synthetic"}
        for provider in tmux_agents.NAMES:
            script = self.home / provider
            script.write_text('#!/bin/sh\n[ "$#" = 0 ] && [ -z "$WI_TEST$OPENCODE_SERVER_PASSWORD" ] || exit 19\n'
                              'pwd > "$HOME/${0##*/}.dir"\nread -r line\n')
            script.chmod(0o700)

    def test_refuses_bad_input_before_contacting_tmux(self):
        with patch.object(tmux, "_call", side_effect=AssertionError), patch.object(subprocess, "run", side_effect=AssertionError):
            for provider in ("claude --resume", "codex;", "/bin/ls", None, ["opencode"]):
                with self.assertRaises(WiError):
                    agent_terminal.start_agent(provider, self.folder, self.env)
            for folder in (None, ".", "x\n", self.home / "absent", self.config, "/bad\0"):
                with self.assertRaises(WiError):
                    agent_terminal.start_agent("codex", folder, self.env)
            for path in ("", ".", "bin"):
                with self.assertRaises(WiError):
                    agent_terminal.start_agent("codex", self.folder, {**self.env, "PATH": path})
            self.config.write_text("{}")
            with self.assertRaisesRegex(WiError, "off"):
                agent_terminal.start_agent("codex", self.folder, self.env)
            self.config.write_text('{"tmux_enabled":true,"pause_file":"~/config.json"}')
            with self.assertRaisesRegex(WiError, "paused"):
                agent_terminal.start_agent("codex", self.folder, self.env)

    def private_server(self):
        binary = shutil.which("tmux")
        if not binary:
            self.skipTest("tmux unavailable")
        (self.home / "tmux").symlink_to(binary)

        def command(*args):
            return subprocess.run([binary, *args], env=self.env, capture_output=True, timeout=5)

        # Probe only the private socket. The first actual launch must be able to start the server.
        probe = command("-N", "list-sessions")
        if b"Operation not permitted" in probe.stderr:
            self.skipTest("sandbox blocks private Unix sockets")
        self.assertIn(str(self.home).encode(), probe.stderr)
        self.addCleanup(command, "kill-server")
        return command

    def catalogs(self):
        # The same UUID on different providers must never select the wrong pane.
        row = {"id": self.SESSION, "directory": str(self.folder), "updated": 100, "title": "Project notes"}
        codex = self.enterContext(patch("wi.codex_sessions.sessions", return_value=[row]))
        claude = self.enterContext(patch("wi.claude_sessions.sessions", return_value=[dict(row, updated=101)]))
        return codex, claude

    def test_saved_sessions_filter_unsafe_metadata_and_redact_titles(self):
        codex, claude = self.catalogs()
        row = codex.return_value[0]
        codex.return_value.extend([dict(row, id="--last"), dict(row, directory="relative"),
                                   dict(row, directory="/path\ninjected")])
        claude.return_value[0].update(title="Login PIN 7845", body="discard this")
        with patch.object(tmux, "_call", side_effect=AssertionError):
            self.assertEqual(agent_terminal.saved_sessions(self.env), [
                dict(row, updated=101, provider="claude", title="Login PIN [redacted]"),
                dict(row, provider="codex")])

    def test_disabled_or_paused_never_reads_provider_catalogs(self):
        codex, claude = self.catalogs()
        for cfg in ('{}', '{"tmux_enabled":true,"pause_file":"~/config.json"}'):
            self.config.write_text(cfg)
            with self.assertRaises(WiError):
                agent_terminal.saved_sessions(self.env)
            with self.assertRaises(WiError):
                agent_terminal.resume_agent("codex", self.SESSION, str(self.folder), self.env)
        codex.assert_not_called()
        claude.assert_not_called()

    def test_resume_rechecks_provider_id_and_directory_before_contacting_tmux(self):
        codex, _ = self.catalogs()
        folder = str(self.folder)
        with patch.object(tmux, "_call", side_effect=AssertionError):
            for provider, ident, path in (("opencode", self.SESSION, folder), ("codex", "--last", folder),
                                          ("codex", self.SESSION + "; id", folder), ("claude", None, folder),
                                          ("codex", self.SESSION, str(self.home))):
                with self.assertRaises(WiError) as caught:
                    agent_terminal.resume_agent(provider, ident, path, self.env)
                self.assertEqual(caught.exception.code, "session_stale")
            selected = next(r for r in agent_terminal.saved_sessions(self.env) if r["provider"] == "codex")
            codex.return_value = []  # Archived after the picker opened.
            with self.assertRaises(WiError) as caught:
                agent_terminal.resume_agent("codex", selected["id"], selected["directory"], self.env)
            self.assertEqual(caught.exception.code, "session_stale")

    def test_resume_refuses_a_live_claude_session_outside_wi(self):
        self.catalogs()
        with patch.object(agent_terminal, "_existing", return_value=None), \
                patch.object(agent_terminal, "_start", side_effect=AssertionError), \
                patch("wi.claude_sessions.live", return_value=True) as live, self.assertRaises(WiError) as caught:
            agent_terminal.resume_agent("claude", self.SESSION, str(self.folder), self.env)
        self.assertEqual(caught.exception.code, "session_busy")
        live.assert_called_once_with(self.SESSION, self.env)

    def test_resume_exact_arguments_and_profile_then_reuse_live_pane(self):
        self.private_server()
        self.catalogs()
        live = self.enterContext(patch("wi.claude_sessions.live", return_value=False))
        directory = str(self.folder)
        for provider, option, variable in (("codex", "resume", "CODEX_HOME"),
                                           ("claude", "--resume", "CLAUDE_CONFIG_DIR")):
            profile = self.home / f"{provider} profile"
            profile.mkdir()
            self.env[variable] = str(profile)
            record = self.home / (provider + ".args")
            (self.home / provider).write_text(
                '#!/bin/sh\n[ -z "$WI_TEST$OPENCODE_SERVER_PASSWORD" ] || exit 19\n'
                f'printf "%s\\n" "$PWD" "${variable}" "$@" > "$HOME/{provider}.args"\nread -r line\n')
            ref = agent_terminal.resume_agent(provider, self.SESSION, directory, self.env)
            for _ in range(100):
                if record.exists() and record.read_text().endswith(self.SESSION + "\n"):
                    break
                time.sleep(.02)
            cwd, home, *args = record.read_text().splitlines()
            self.assertEqual((Path(cwd), Path(home), args), (self.folder, profile, [option, self.SESSION]))
            if provider == "claude":
                live.return_value = True
            self.assertEqual(agent_terminal.resume_agent(provider, self.SESSION, directory, self.env), ref)
        live.assert_called_once_with(self.SESSION, self.env)
        activity = tmux_agents.activity(self.env)
        self.assertEqual(len(activity), 2)
        self.assertEqual({row["provider"] for row in activity}, {"codex", "claude"})
        for value in (self.SESSION, directory, "Project notes"):
            self.assertNotIn(value, str(activity))

    def test_resume_ignores_retained_dead_pane(self):
        self.private_server()
        self.catalogs()
        (self.home / "codex").write_text("#!/bin/sh\nexit 0\n")
        args = ("codex", self.SESSION, str(self.folder), self.env)
        ref = agent_terminal.resume_agent(*args)
        for _ in range(100):
            if tmux_agents.resolve(ref, self.env)["state"] == "exited":
                break
            time.sleep(.02)
        self.assertEqual(tmux_agents.resolve(ref, self.env)["state"], "exited")
        self.assertNotEqual(agent_terminal.resume_agent(*args), ref)

    def test_new_server_and_independent_sessions_for_each_agent(self):
        self.private_server()
        refs = {}
        for name in ("claude", "opencode", "codex"):
            folder = self.home if name == "opencode" else self.folder
            ref = agent_terminal.start_agent(name, folder, self.env)
            refs[name] = ref
            self.assertRegex(ref, tmux.REF)
            record = self.home / (name + ".dir")
            for _ in range(100):
                if record.exists() and record.stat().st_size:
                    break
                time.sleep(.02)
            # Some shells preserve the protective trailing slash in $PWD.
            self.assertEqual(Path(record.read_text().rstrip("\n")), folder)
        rows = tmux_agents.activity(self.env)
        self.assertEqual({r["provider"]: r["ref"] for r in rows}, refs)
        self.assertTrue(all(not r["manual"] for r in rows))
        self.assertEqual(len({r["session"] for r in rows}), 3)
        self.assertEqual({row["name"] for row in tmux.panes(self.env)}, {"wi-agents", "wi-agents-2", "wi-agents-3"})
        self.assertTrue(all(row["active"] for row in tmux.panes(self.env)))
        self.assertFalse(tmux.clients(self.env))
        self.assertEqual(len(bar_processes.snapshot(self.env)), 3)

    def test_existing_unmanaged_namesake_is_left_alone(self):
        command = self.private_server()
        self.assertEqual(command("new-session", "-d", "-s", "wi-agents", "/bin/sh", "-c", "read -r line").returncode, 0)
        with self.assertRaisesRegex(WiError, "outside WI"):
            agent_terminal.start_agent("claude", self.folder, self.env)
        self.assertEqual(len(tmux.panes(self.env)), 1)

    def test_unmanaged_numbered_session_is_skipped_without_linking_or_claiming_it(self):
        command = self.private_server()
        self.assertEqual(command("new-session", "-d", "-s", "wi-agents-2", "/bin/sh", "-c", "read -r line").returncode, 0)
        agent_terminal.start_agent("claude", self.folder, self.env)
        agent_terminal.start_agent("codex", self.folder, self.env)
        result = command("list-sessions", "-F", "#{session_name}:#{@wi_agents}:#{session_windows}:#{session_grouped}")
        self.assertEqual(set(result.stdout.splitlines()),
                         {b"wi-agents:1:1:0", b"wi-agents-2::1:0", b"wi-agents-3:1:1:0"})

    def test_fast_exit_retains_the_same_ref_without_a_shell(self):
        self.private_server()
        (self.home / "codex").write_text("#!/bin/sh\nexit 13\n")
        ref = agent_terminal.start_agent("codex", self.folder, self.env)
        for _ in range(100):
            row = tmux_agents.resolve(ref, self.env)
            if row["state"] == "failed":
                break
            time.sleep(.02)
        self.assertEqual((row["state"], row["exit"]), ("failed", 13))

    def test_tmux_fallback_to_a_different_folder_never_starts_the_cli(self):
        folder = self.folder.stat()
        with patch.dict(os.environ, {"TMUX_PANE": "%3"}), patch.object(tmux, "_call"), \
                patch.object(os, "execve", side_effect=AssertionError), self.assertRaises(SystemExit):
            agent_terminal._exec("/bin/codex", str(folder.st_dev), str(folder.st_ino))
