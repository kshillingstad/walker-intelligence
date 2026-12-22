import io
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.memory import expire, recent, worker
from sources.clipboard import read_png
from interfaces.walker import choose, excerpt, Flows
from actions.hyprland import eligible, focus


class WorkflowTest(unittest.TestCase):
    def test_png(self):
        def png(width):
            return io.BytesIO(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", width, 4000) + bytes(9))
        self.assertTrue(read_png(png(3840)))
        self.assertIsNone(read_png(png(8000)))
        self.assertIsNone(read_png(io.BytesIO(b"text")))

    def test_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session"
            with worker(path.parent) as first, worker(path.parent) as second:
                self.assertTrue(first)
                self.assertFalse(second)
            db = sqlite3.connect(path)
            with db:
                db.execute("CREATE TABLE memory(kind,key,text,stamp,vector)")
                db.execute("INSERT INTO memory VALUES('screenshot',0,'old',0,NULL)")
                db.executemany("INSERT INTO memory VALUES('screenshot',?,'ok',unixepoch(),NULL)",
                               [(i,) for i in range(105)])
                expire(db)
            self.assertEqual(len(recent(path)), 100)
            self.assertEqual(recent(path)[-1][1], 5)
            db.close()

    def test_windows(self):
        win = {"class": "app", "title": "Work", "address": "0xabc"}
        self.assertTrue(eligible(win, {"app"}))
        self.assertFalse(eligible(dict(win, title="Private Window"), {"app"}))
        cmd = Mock()
        self.assertFalse(focus(win, lambda: [dict(win, pid=1)], Mock(), cmd))
        cmd.assert_not_called()

    def test_picker(self):
        cmd = Mock(return_value=b"1")
        self.assertIsNone(choose(cmd, "select", ["a\nb"]))
        self.assertEqual(cmd.call_args.kwargs["data"], b"a b\n")
        self.assertEqual(excerpt("Intro\nBuild failed"), "Build failed")

    @patch("interfaces.walker.focus", return_value=True)
    def test_understand_and_resume(self, focus_window):
        win = {"class": "app", "address": "0x1"}
        save, read = Mock(), Mock(return_value="build error")
        flows = Flows(Mock(), lambda: [win], Mock(), read, lambda: [], lambda _: [], save, Mock(), lambda: True)
        with patch.object(flows, "pick", side_effect=[0, 0, 1]):
            flows.run("flows")
        save.assert_called_once_with("build error")
        with patch.object(flows, "pick", return_value=0):
            flows.run("resume")
        read.assert_called_once_with(win)
        self.assertEqual(focus_window.call_count, 2)

    def test_review_opens_before_related_search(self):
        present, save, search = Mock(), Mock(), Mock()
        flows = Flows(Mock(), Mock(), Mock(), Mock(), Mock(), search, save, Mock(),
                      lambda: True, present=present)
        flows.review("sample output", True, "Terminal")
        self.assertEqual(present.call_args.args[:3], ("sample output", "Terminal", save))
        search.assert_not_called()
        save.assert_not_called()
        flows.review("saved text", False)
        self.assertIsNone(present.call_args.args[2])
