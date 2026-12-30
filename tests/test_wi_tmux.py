"""Only test the backend with fixtures or a private, disposable tmux server."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from wi import bar_processes, tmux
from wi.result import WiError


class TmuxBackend(unittest.TestCase):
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
