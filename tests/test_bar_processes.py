"""Only live, identified WI processes should be visible in the task bar."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from wi import asks, bar_processes


class ProcessSnapshot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"XDG_RUNTIME_DIR": tmp.name, "WI_CONFIG": tmp.name + "/config.json"}
        self.base = Path(tmp.name) / "wi"
        self.pid = os.getpid()
        self.start = asks.proc_stat(self.pid)[1]
        self.record = {"pid": self.pid, "pid_start": self.start}

    def write(self, name, record):
        self.base.mkdir(mode=0o700, exist_ok=True)
        asks.write(self.base / name, json.dumps(record))

    def snapshot(self):
        return bar_processes.snapshot(self.env)

    def test_empty_does_not_start_or_create_anything(self):
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(self.snapshot(), [])
        self.assertFalse(self.base.exists())

    def test_each_kind_and_no_private_text(self):
        for name, record, kind in [
            ("engine.json", dict(self.record, password="secret"), "engine"),
            ("work-a1b2c3d4.json", self.record, "work"),
            ("voice.json", {"pid": self.pid, "start": self.start, "state": "listening"}, "voice"),
            ("asks.json", [dict(self.record, state="running", question="secret")], "ask"),
        ]:
            with self.subTest(kind=kind):
                self.write(name, record)
                row, = self.snapshot()
                self.assertEqual(set(row), {"kind", "pid", "name", "detail"})
                self.assertEqual((row["kind"], row["pid"]), (kind, self.pid))
                self.assertNotIn("secret", str(row))
                self.assertRegex(row["detail"], r"^<?\d+ MiB$")
                (self.base / name).unlink()

    def test_recycled_pids_and_inactive_markers_are_ignored_and_left_alone(self):
        self.write("engine.json", dict(self.record, pid_start=self.start - 1))
        self.write("work-12345678.json", dict(self.record, stopped=True))
        self.write("work-abcdef00.json", dict(self.record, pid_start=True))
        self.write("work-1234567g.json", self.record)
        self.write("voice.json", {"pid": self.pid, "start": self.start, "state": "idle"})
        self.write("asks.json", [dict(self.record, state="done"), {"pid": 1, "pid_start": self.start, "state": "running"}])
        self.assertEqual(self.snapshot(), [])
        self.assertEqual(len(list(self.base.iterdir())), 6)

    def test_untrusted_and_malformed_files_never_count(self):
        self.write("other", self.record)
        self.write("work-12345678.json", self.record)
        (self.base / "work-12345678.json").chmod(0o644)
        (self.base / "engine.json").symlink_to(self.base / "other")
        os.mkfifo(self.base / "image.pid", mode=0o600)
        (self.base / "work-12345679.json").mkdir(mode=0o700)
        self.write("work-12345670.json", dict(self.record, extra="z" * 4096))
        asks.write(self.base / "voice.json", "[" * 1500)
        self.assertEqual(self.snapshot(), [])

    def test_tmux_markers_respect_configuration_and_never_run_tmux(self):
        path = self.base / "tmux-builds.json"
        row = {"pid": self.pid, "pane": "%4", "session": "$2", "cwd": "/sensitive", "command": "private"}
        bar_processes.track_build(row, {})
        bar_processes.track_build(dict(row, dead=True), self.env)
        self.assertFalse(path.exists())
        bar_processes.track_build(row, self.env)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()), [dict(self.record, pane="%4", session="$2")])
        cfg = Path(self.env["WI_CONFIG"])
        pause = cfg.with_name("disabled")
        with mock.patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(self.snapshot(), [])
            cfg.write_text(json.dumps({"tmux_enabled": True, "pause_file": str(pause)}))
            live, = self.snapshot()
            self.assertEqual((live["kind"], live["name"], live["pid"]), ("tmux", "tmux build %4", self.pid))
            pause.touch()
            self.assertEqual(self.snapshot(), [])

    def test_tmux_marker_bounds_and_stale_cleanup(self):
        name = "tmux-builds.json"
        row = dict(self.record, pane="%1", session="$1")
        self.write(name, [row] * 40)
        self.snapshot()
        self.assertEqual(len(json.loads((self.base / name).read_text())), bar_processes.MAX_BUILDS)
        self.write(name, [dict(row, pid_start=self.start - 1), dict(row, pane="bad"), dict(row, command="secret")])
        self.assertEqual(self.snapshot(), [])
        self.assertFalse((self.base / name).exists())

    def test_only_the_configured_image_session_leader_is_listed(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.terminate)
        self.write("image.pid", child.pid)
        self.assertEqual(self.snapshot(), [])
        Path(self.env["WI_CONFIG"]).write_text(json.dumps({"image_runner": sys.executable}))
        row, = self.snapshot()
        self.assertEqual((row["kind"], row["pid"]), ("image", child.pid))
        with mock.patch("os.getsid", return_value=1):
            self.assertEqual(self.snapshot(), [])

    def test_one_row_per_pid_including_optional_desktop_services(self):
        self.write("work-12345678.json", self.record)
        services = [("memory", "Desktop memory", self.pid), ("assistant", "Assistant", 0)]
        with mock.patch.object(bar_processes, "_desktop", return_value=services):
            row, = self.snapshot()
        self.assertEqual(row["kind"], "memory")
