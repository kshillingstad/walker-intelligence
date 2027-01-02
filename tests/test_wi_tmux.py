"""Only test the backend with fixtures or a private, disposable tmux server."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from wi import bar_processes, tmux, tmux_agents
from wi.result import WiError


class TmuxBackend(unittest.TestCase):
    def test_labels_only_direct_cli_launches(self):
        for command, name in [("exec claude", "claude"), ("opencode --version", "opencode"),
                              ("codex 'a; b && c'", "codex"), ('opencode "a | b"', "opencode"),
                              (r"claude a\;b", "claude"),
                              ("/run/current-system/sw/bin/codex", "codex")]:
            self.assertEqual(tmux_agents.identify(command), name)
        for command in ("git status", "echo codex", "claude-other", "sh -c opencode", "codex; date",
                        "codex ; sleep 30", "claude --version && sleep 30", "opencode | cat",
                        "codex 'a; b' || sleep 30", 'claude "incomplete', "opencode &"):
            self.assertIsNone(tmux_agents.identify(command))

    def test_status_uses_only_tracked_metadata_and_expires_dead_panes(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            env = {"HOME": temp, "XDG_RUNTIME_DIR": temp, "WI_CONFIG": str(base / "config.json")}
            row = dict(pane="%2", session_ref=tmux._ref("$0", 14, 40, "35"), window="@4", pid=88)
            tmux_agents.track(row, "opencode", env)
            with patch.object(tmux, "_call") as query, patch.object(tmux.asks, "proc_stat", return_value=("S", 40)):
                self.assertEqual(tmux_agents.activity(env), [])
                query.assert_not_called()
                (base / "config.json").write_text('{"tmux_enabled":true,"tmux_index_enabled":false,"tmux_discover_agents":false}')
                prefix = b"14\t$0\t35\t@4\t3\t%2\t88\t"
                query.return_value = prefix + b"1\t0\t\t\n" + prefix.replace(b"%2", b"%3") + b"1\t0\t\t\n"
                agent, = tmux_agents.activity(env)
                self.assertEqual(agent["state"], "alert")
                self.assertNotRegex(str(query.call_args), "capture|command|path|title|session_name")
                self.assertNotIn("pid", agent)
                query.return_value = prefix + b"0\t1\t\t1\n"
                self.assertFalse(tmux_agents.activity(env))
                with self.assertRaises(WiError):
                    tmux_agents.resolve(agent["ref"], env)
                query.return_value = prefix.replace(b"@4", b"@7") + b"0\t0\t\t\n"
                self.assertFalse(tmux_agents.activity(env))

    def test_ids_paths_and_untrusted_fields(self):
        start = [("S", 31)]

        def fake(*args, **kwargs):
            self.assertEqual(args[:3], ("list-panes", "-a", "-F"))
            marker = args[3].partition("#")[0]

            def row(path, session="$0", program="make"):
                return marker + f"190\t{session}\t1000\t2\t@1\t3\t1\t%2\t200\t1\t0\t\tws-2\t{program}\t{path}\n"

            return (row("/tmp/a path") + row("/tmp/b") + row("/tmp", "$1") + row("/tmp/\t\n%4")
                    + row("/tmp", program="bad\x1b[22m") + row("/tmp", "$0:")).encode()

        with patch.object(tmux, "_call", fake), patch.object(tmux.asks, "proc_stat", side_effect=lambda _: start[0]):
            a, b, c = tmux.panes({})
            self.assertEqual((a["name"], a["attached"], a["pane"], a["index"]), ("ws-2", 2, "%2", 3))
            self.assertTrue(a["active"])
            self.assertEqual(a["cwd"], "/tmp/a path")
            self.assertEqual(a["session_ref"], b["session_ref"])
            self.assertNotEqual(a["ref"], b["ref"])
            self.assertNotEqual(a["session_ref"], c["session_ref"])
            start[0] = ("S", 32)
            self.assertNotEqual(tmux.panes({})[0]["session_ref"], a["session_ref"])
            with self.assertRaises(WiError):
                tmux.resolve(a, {})

    def test_retained_window_briefly_has_no_directory_while_exiting(self):
        finished = {"pane": "%2", "ref": "%2:0123456789abcdef", "cwd": "/original", "dead": True}
        exiting = {**finished, "ref": "%2:0000000000000000", "cwd": "", "dead": False}
        with patch.object(tmux, "panes", side_effect=[[exiting], [], [finished]]):
            self.assertEqual(tmux.resolve(finished), finished)
        with patch.object(tmux, "panes", return_value=[dict(exiting, cwd="/different")]) as panes:
            with self.assertRaises(WiError):
                tmux.resolve(finished)
            panes.assert_called_once()

    def test_invalid_arguments_never_reach_tmux(self):
        with patch.object(tmux, "_call", side_effect=AssertionError):
            for pane in ("%4;kill-server", "next", None, {}, ["%1"]):
                with self.assertRaises(WiError):
                    tmux.read(pane)
            for lines in (0, True, 1.0, 201):
                with self.assertRaises(WiError):
                    tmux.read("%0", lines=lines)
            for command in ("", None, "\n", "echo ok\r", "echo ok\x00", "abc\u202e", "a" * 2001):
                with self.assertRaises(WiError):
                    tmux.build("%1:ab00112233445566", command)
            with self.assertRaises(WiError):
                tmux.build("%1", "make")

    def test_client_ids_and_clean_bounded_tail(self):
        with patch.object(tmux, "_call", return_value=b"$0 251\n$0 312\n$2 411\n$bad 10\n"):
            self.assertEqual(tmux.clients({}), {"$0": [251, 312], "$2": [411]})
        data = b"skip\n\x1b[31mhello\x1b[0m\nworld\n"
        with patch.object(tmux, "resolve", return_value={"pane": "%0"}), patch.object(tmux, "_call", return_value=data) as call:
            self.assertEqual(tmux.read("%0", {}, lines=2), "hello\nworld")
            call.return_value = ("abβ" * 10000).encode()
            self.assertLessEqual(len(tmux.read("%0", {}).encode()), tmux.MAX_BYTES)

    def test_missing_server_and_timeouts(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"no server running")) as run:
            self.assertEqual(tmux.panes({}), [])
            self.assertEqual(run.call_args.args[0][:2], ["tmux", "-N"])
            run.side_effect = subprocess.TimeoutExpired("tmux", 1)
            with self.assertRaisesRegex(WiError, "reach tmux"):
                tmux.panes({})

    def test_capture_filters_secrets_before_byte_limit_can_separate_a_label(self):
        data = b"PresharedKey = sample_only\nfinished"
        with patch.object(tmux, "resolve", return_value={"pane": "%0"}), patch.object(tmux, "_call", return_value=data), \
                patch.object(tmux, "MAX_BYTES", len(b"sample_only\nfinished")):
            tail = tmux.read("%0", {})
        self.assertNotIn("sample_only", tail)
        self.assertIn("finished", tail)

    def test_split_labels_and_terminal_controls(self):
        data = "P\x1b[31mIN:\n4182\nPresharedKey =\nwireguard_fixture\nPASSWORD:\n5439\nEnter PIN for key: 6349\njob ok"
        text = tmux.redact(data)
        self.assertNotRegex(text, "4182|wireguard_fixture|5439|6349")
        self.assertIn("job ok", text)

    def test_launch_refuses_changed_directory_or_wrong_session_in_child(self):
        for session, cwd in (("$2:other", os.getcwd()), ("$1:original", "/no-longer-here")):
            source = {"session_ref": "$1:original", "cwd": cwd}
            with patch.dict(os.environ, {"TMUX_PANE": "%2"}), patch.object(tmux, "_call"), \
                    patch.object(tmux, "resolve", side_effect=[source, {"session_ref": session}]), \
                    patch.object(os, "execv", side_effect=AssertionError), self.assertRaises(SystemExit):
                tmux._start("%1:old", "cHdk")


@unittest.skipUnless(shutil.which("tmux") and shutil.which("sleep"), "needs tmux and sleep")
class TmuxIsolated(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="wi-mux-")
        self.addCleanup(folder.cleanup)
        self.env = {"HOME": folder.name, "TMUX_TMPDIR": folder.name, "LANG": "C.UTF-8", "PATH": os.environ["PATH"]}
        self.cwd = Path(folder.name) / "folder #a #{pid} α;"
        self.cwd.mkdir()
        self.addCleanup(self.command, "kill-server", check=False)
        try:
            self.start()
        except subprocess.CalledProcessError as e:
            if b"Operation not permitted" in e.stderr:
                self.skipTest("sandbox blocks private Unix sockets")
            raise

    def command(self, *args, check=True):
        return subprocess.run(["tmux", "-L", "wi-fixture", "-f", "/dev/null", *args],
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True, check=check, timeout=5)

    def start(self):
        path = str(self.cwd).replace("#", "##") + "/"
        result = self.command("new-session", "-d", "-s", "ws-3", "-y", "120", "-c", path, "-P", "-F", "#{socket_path},#{pid},0",
                              "sleep", "60")
        self.env["TMUX"] = result.stdout.decode().strip()
        self.assertTrue(self.env["TMUX"].startswith(self.env["HOME"] + "/"))

    def test_detached_window_retains_exit_code_and_exact_output(self):
        source, = tmux.panes(self.env)
        self.assertEqual(source["cwd"], str(self.cwd))
        self.assertFalse(tmux.clients(self.env))
        self.command("new-session", "-d", "-s", "ws-3-2", "sleep", "60")
        result = tmux.build(source, "printf '%s\\n' 'literal #{session_id}' \"$PWD\"; exit 13;", self.env)
        self.assertEqual(result["session_ref"], source["session_ref"])
        self.assertNotEqual(result["window"], source["window"])
        self.assertFalse(result["active"])
        for _ in range(100):
            job = tmux.resolve(result["ref"], self.env)
            if job["dead"]:
                break
            time.sleep(0.03)
        self.assertTrue(job["dead"])
        self.assertGreater(job["pid"], 1)
        self.assertEqual(job["pid"], result["pid"])
        self.assertEqual(self.command("display-message", "-pt", job["pane"], "#{@wi_launch_pid}").stdout.strip(),
                         str(job["pid"]).encode())
        self.assertEqual(job["exit"], 13)
        text = tmux.read(result, self.env)
        self.assertIn("literal #{session_id}", text)
        self.assertIn(str(self.cwd), text)
        self.assertTrue(tmux.resolve(source, self.env)["active"])
        self.assertNotIn("literal", tmux.read(source, self.env))

    def test_restart_invalidates_old_grants(self):
        old, = tmux.panes(self.env)
        self.command("kill-server")
        self.start()
        new, = tmux.panes(self.env)
        self.assertEqual(old["pane"], new["pane"])
        self.assertNotEqual(old["session_ref"], new["session_ref"])
        with self.assertRaises(WiError):
            tmux.build(old, "echo stale", self.env)
        self.assertEqual(len(tmux.panes(self.env)), 1)

    def test_retained_pid_cannot_replace_a_live_pid_or_add_rows(self):
        source, = tmux.panes(self.env)
        self.command("set-option", "-p", "-t", source["pane"], "@wi_launch_pid", "123")
        self.assertEqual(tmux.resolve(source, self.env)["pid"], source["pid"])
        self.command("set-option", "-p", "-t", source["pane"], "@wi_launch_pid", "12\n34\t56")
        self.assertEqual(self.command("display-message", "-pt", source["pane"], tmux._RETAINED_PID).stdout, b"0\n")
        self.assertEqual(tmux.panes(self.env), [source])

    def test_terminal_agent_bell_exit_and_stale_click(self):
        home = Path(self.env["HOME"])
        self.env.update(XDG_RUNTIME_DIR=str(home), WI_CONFIG=str(home / "config.json"))
        (home / "config.json").write_text('{"tmux_enabled":true}')
        script = home / "codex"
        script.write_text("#!/bin/sh\nprintf 'not-for-activity\\007'\nwhile [ ! -e \"$HOME/done\" ]; do sleep .05; done\nexit 7\n")
        script.chmod(0o700)
        source, = tmux.panes(self.env)
        self.command("set-window-option", "-g", "monitor-bell", "on")
        job = tmux.build(source, str(script) + " private-argument", self.env)

        def wait_for(state):
            for _ in range(100):
                rows = tmux_agents.activity(self.env)
                if rows and rows[0]["state"] == state:
                    return rows[0]
                time.sleep(.02)
            self.fail(f"Expected {state}, found {rows}")

        alert = wait_for("alert")
        self.assertEqual((alert["provider"], alert["pane"]), ("codex", job["pane"]))
        self.assertNotEqual(alert["ref"], job["ref"])
        self.assertNotIn("not-for-activity", str(alert))
        self.assertNotIn("private-argument", (home / "wi/tmux-agents.json").read_text())
        self.assertTrue(tmux.resolve(source, self.env)["active"])
        self.command("select-window", "-t", job["window"])
        wait_for("open")
        (home / "done").touch()
        failed = wait_for("failed")
        self.assertEqual(failed["exit"], 7)
        self.assertEqual(tmux_agents.resolve(alert["ref"], self.env)["window"], job["window"])
        self.command("kill-window", "-t", job["window"])
        with self.assertRaises(WiError):
            tmux_agents.resolve(alert["ref"], self.env)

    def test_process_list_tracks_only_wi_builds_until_exit(self):
        home = Path(self.env["HOME"])
        self.env.update(XDG_RUNTIME_DIR=str(home), WI_CONFIG=str(home / "config.json"))
        (home / "config.json").write_text('{"tmux_enabled":true}')
        source, = tmux.panes(self.env)
        self.assertEqual(bar_processes.snapshot(self.env), [])
        result = tmux.build(source, "sleep 30", self.env)
        job, = bar_processes.snapshot(self.env)
        self.assertEqual((job["kind"], job["pid"]), ("tmux", result["pid"]))
        self.assertIn(result["pane"], job["name"])
        self.command("kill-window", "-t", result["window"])
        marker = home / "wi" / "tmux-builds.json"
        for _ in range(100):
            if not bar_processes.snapshot(self.env) and not marker.exists():
                break
            time.sleep(0.02)
        self.assertFalse(marker.exists())
