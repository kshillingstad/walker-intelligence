"""Drive GTK's deletion prompts on a private display with a disposable home and no running engine."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from wi import engine, privacy
from wi.result import WiError


@unittest.skipUnless(os.environ.get("WI_ASSISTANT_SELFTEST") and os.environ.get("DISPLAY"), "requires the assistant's GTK test display")
class DialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from panel import privacy_controls
        cls.ui = privacy_controls

    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.env = {"HOME": home, "XDG_RUNTIME_DIR": home + "/runtime"}
        self.stop = self.enterContext(mock.patch.object(engine, "stop"))
        self.win = SimpleNamespace(win=self.ui.Gtk.Window(), app=SimpleNamespace(fake=False, testing=False), say=mock.Mock(),
                                   backend=mock.Mock(spec=self.ui.model.Engine, env=self.env), client=None, jobs=[], running=set(),
                                   remote_runs={}, voice="idle", pasting=None, connecting=False, switching=False, state="paused",
                                   work=self.immediate, shutdown=mock.Mock(), lost=mock.Mock(), privacy_dialog=None,
                                   visibility_changed=mock.Mock())
        self.addCleanup(self.win.win.destroy)

    @staticmethod
    def immediate(job, done):
        try:
            result = job()
        except WiError as error:
            done(None, error)
        else:
            done(result, None)

    def open(self):
        dialog = self.ui.show(self.win)
        self.addCleanup(dialog.destroy)
        return dialog


class PrivacyIntegration(DialogTest):
    def test_indexing_switches_are_independent_and_survive_refresh(self):
        home = Path(self.env["HOME"])
        folder = home / ".config/wi"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps({"index_sources": ["clipboard"], "tmux_enabled": True}))
        dialog = self.open()
        self.assertEqual(set(dialog.switches), {"clipboard", "terminal"})
        self.assertTrue(all(s.get_active() for s in dialog.switches.values()))
        dialog.switches["clipboard"].set_active(False)
        self.assertTrue((folder / "no-clipboard-index").exists())
        dialog.refresh()
        self.assertFalse(dialog.switches["clipboard"].get_active())
        self.assertTrue(dialog.switches["terminal"].get_active())
        dialog.switches["terminal"].set_active(False)
        dialog.switches["clipboard"].set_active(True)
        self.assertFalse((folder / "no-clipboard-index").exists())
        self.assertTrue((folder / "no-terminal-index").exists())
        self.assertFalse(dialog.selected())
        self.stop.assert_not_called()

    def test_confirmed_select_all_only_removes_verified_wi_files(self):
        home = Path(self.env["HOME"])
        chats, images = home / ".local/share/wi/engine", home / "Pictures/wi"
        chats.mkdir(mode=0o700, parents=True)
        images.mkdir(parents=True)
        log, original = chats / "serve.log", images / "original.png"
        picture = images / "20261229-090000-18.png"
        record = picture.with_suffix(".json")
        log.write_text("synthetic")
        original.write_bytes(b"original")
        picture.write_bytes(b"\x89PNG\r\n\x1a\n")
        record.write_text(json.dumps({"seed": 18, "prompt": "synthetic", "seconds": 3, "size": "wide", "models": [], "preset": "fast"}))
        dialog = self.open()
        dialog.select_all.emit("clicked")
        self.assertEqual(dialog.selected(), ("history", "images"))
        dialog.review.emit("clicked")
        self.assertEqual(dialog.heading.get_text(), "Delete 3 files?")
        self.assertTrue(all(p.exists() for p in (log, picture, record, original)))
        dialog.accept.set_active(True)
        dialog.delete.emit("clicked")
        self.assertTrue(all(not p.exists() for p in (log, picture, record)))
        self.assertEqual(original.read_bytes(), b"original")
        self.stop.assert_not_called()


class PrivacyControls(DialogTest):
    def setUp(self):
        super().setUp()
        self.peek = self.enterContext(mock.patch.object(privacy, "preview"))
        self.erase = self.enterContext(mock.patch.object(privacy, "wipe"))
        self.plan = {"groups": {key: {"count": count, "label": privacy.LABELS[key], "path": f"/example/{key}", "warnings": []}
                                for key, count in zip(privacy.GROUPS, (7, 1, 4, 0))},
                     "running": False, "busy": "", "warnings": [], "token": "fresh"}
        self.peek.return_value = self.plan
        self.erase.return_value = {"removed": {"history": 7}, "warnings": []}

    def test_demo_cannot_reach_storage(self):
        for fake, testing in [(True, False), (False, True)]:
            self.win.app.fake, self.win.app.testing = fake, testing
            self.assertIsNone(self.ui.show(self.win))
        self.peek.assert_not_called()
        self.stop.assert_not_called()
        self.erase.assert_not_called()

    def test_review_requires_selection_and_explicit_confirmation_while_paused(self):
        dialog = self.open()
        self.assertIs(self.ui.show(self.win), dialog)
        self.peek.assert_called_once_with(self.env)
        self.assertFalse(dialog.review.get_sensitive())
        dialog.boxes["history"].set_active(True)
        dialog.review.emit("clicked")
        self.assertEqual(dialog.heading.get_text(), "Delete 7 files?")
        self.assertFalse(dialog.delete.get_sensitive())
        dialog.delete.emit("clicked")
        self.erase.assert_not_called()
        dialog.accept.set_active(True)
        dialog.delete.emit("clicked")
        self.erase.assert_called_once_with(("history",), "fresh", self.env)
        self.win.shutdown.assert_called_once()
        self.assertIsNone(self.win.privacy_dialog)
        self.stop.assert_not_called()

    def test_all_only_includes_eligible_groups_back_and_escape_do_not_delete(self):
        dialog = self.open()
        dialog.select_all.emit("clicked")
        dialog.review.emit("clicked")
        self.assertEqual(dialog.heading.get_text(), "Delete 12 files?")
        dialog.accept.set_active(True)
        dialog.actions.get_first_child().emit("clicked")
        self.assertEqual(dialog.selected(), ("history", "runtime", "images"))
        dialog.review.emit("clicked")
        self.assertFalse(dialog.accept.get_active())
        dialog.key(None, self.ui.Gdk.KEY_Escape, 0, 0)
        self.assertIsNone(self.win.privacy_dialog)
        self.erase.assert_not_called()
        self.win.shutdown.assert_not_called()

    def test_stop_is_explicit_and_rechecks_the_inventory(self):
        self.win.state = "up"
        self.win.client = object()
        self.win.lost.side_effect = lambda: setattr(self.win, "client", None)
        self.peek.side_effect = [dict(self.plan, running=True, token="before-stop"), self.plan]
        dialog = self.open()
        self.stop.assert_not_called()
        self.assertFalse(any(b.get_sensitive() for b in dialog.boxes.values()))
        dialog.actions.get_last_child().emit("clicked")
        self.stop.assert_called_once_with(self.env)
        self.win.lost.assert_called_once()
        self.assertEqual(self.peek.call_count, 2)
        self.assertEqual(dialog.plan["token"], "fresh")
        self.erase.assert_not_called()

    def test_close_blocked_during_deletion(self):
        dialog = self.open()
        dialog.toggle_all()
        dialog.confirm()
        dialog.accept.set_active(True)
        self.win.work = mock.Mock()
        dialog.delete.emit("clicked")
        self.assertTrue(dialog.deleting)
        dialog.close()
        self.assertIs(self.win.privacy_dialog, dialog)
        _, complete = self.win.work.call_args.args
        complete(self.erase.return_value, None)
        self.assertFalse(dialog.deleting)
        self.win.shutdown.assert_called_once()

    def test_task_started_during_review_blocks_deletion(self):
        dialog = self.open()
        dialog.toggle_all()
        dialog.confirm()
        dialog.accept.set_active(True)
        self.win.jobs.append({"id": "running"})
        dialog.delete.emit("clicked")
        self.erase.assert_not_called()
        self.assertFalse(any(b.get_sensitive() for b in dialog.boxes.values()))

    def test_changed_inventory_requires_fresh_confirmation(self):
        self.erase.side_effect = WiError("privacy_changed", "The selection changed.")
        dialog = self.open()
        dialog.toggle_all()
        dialog.confirm()
        dialog.accept.set_active(True)
        dialog.delete.emit("clicked")
        self.assertEqual(dialog.body.get_first_child().get_text(), "The selection changed.")
        self.win.shutdown.assert_not_called()
        dialog.actions.get_last_child().emit("clicked")
        self.assertFalse(dialog.selected())
        self.erase.assert_called_once()

    def test_partial_wipe_keeps_warnings_visible_until_quit(self):
        self.erase.return_value = {"removed": {"images": 2}, "warnings": ["Some files changed."]}
        dialog = self.open()
        dialog.boxes["images"].set_active(True)
        dialog.confirm()
        dialog.accept.set_active(True)
        dialog.delete.emit("clicked")
        self.erase.assert_called_once_with(("images",), "fresh", self.env)
        self.assertEqual(dialog.heading.get_text(), "Deleted 2 files")
        self.assertEqual(dialog.body.get_first_child().get_text(), "Some files changed.")
        self.win.shutdown.assert_not_called()
        dialog.close()
        self.win.shutdown.assert_called_once()
