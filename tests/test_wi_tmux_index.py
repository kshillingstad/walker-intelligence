"""Exercise the tmux index without opening a user session or an embedding socket."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import tmux_index as index
from wi.result import WiError


def pane(n=1, ref=None):
    return {"session": "$1", "name": "ws-1", "window": f"@{n}", "pane": f"%{n}", "ref": ref or f"server-1-{n}"}


class TmuxIndexTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"HOME": tmp.name, "XDG_CONFIG_HOME": str(Path(tmp.name) / "config"), "XDG_RUNTIME_DIR": tmp.name}
        self.file = Path(tmp.name) / "wi" / index.FILE
        self.pause = Path(tmp.name) / "paused"
        self.optout = Path(self.env["XDG_CONFIG_HOME"]) / "wi" / "no-terminal-index"
        self.optout.parent.mkdir(parents=True)
        self.cfg = {"tmux_enabled": True, "embedding_socket": "/example/embedding.sock", "pause_file": str(self.pause)}
        self.panes = self.enterContext(patch.object(index.tmux, "panes", return_value=[pane()]))
        self.read = self.enterContext(patch.object(index.tmux, "read", return_value="compile failed"))
        self.embed = self.enterContext(patch.object(index.semantic, "embed", return_value=[0.6, 0.8]))

    def refresh(self):
        return index.refresh(self.cfg, self.env)

    def search(self, query):
        return index.search(query, self.cfg, self.env)

    def test_current_only_private_redacted_before_embedding_and_storage(self):
        self.read.return_value = ("\x1b[31mbuild\u202e failed\x1b[0m\nGITHUB_TOKEN=leaked\npassword: 1234\n"
                                  "Authorization: Bearer doNotLogMe\n-----BEGIN PRIVATE KEY-----\nhidden\n"
                                  "-----END PRIVATE KEY-----\ncompile failed")
        self.assertEqual(self.refresh(), {"panes": 1, "indexed": 1, "embedded": 1})
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.file.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.embed.call_args.args[0], self.cfg["embedding_socket"])
        hit, = self.search("build")
        self.assertEqual((hit["session"], hit["pane"], hit["name"]), ("$1", "%1", "ws-1"))
        for text in [hit["text"], self.file.read_text(), self.embed.call_args_list[0].args[1]]:
            self.assertIn("build failed", text)
            self.assertNotRegex(text, "leaked|1234|doNotLogMe|hidden|\x1b|\u202e")
        self.read.return_value = "All tests passed"
        self.refresh()
        self.assertNotIn("failed", self.file.read_text())

    def test_no_capture_when_paused_disabled_or_no_runtime(self):
        self.assertEqual(index.refresh(self.cfg, {})["panes"], 0)
        self.cfg["tmux_enabled"] = False
        self.refresh()
        self.assertEqual(self.search("compile"), [])
        self.cfg["tmux_enabled"] = True
        self.pause.touch()
        self.refresh()
        self.panes.assert_not_called()
        self.read.assert_not_called()
        self.embed.assert_not_called()
        self.assertFalse(self.file.exists())

    def test_codes_and_keys_are_masked_before_embedding_indexing_and_lookup(self):
        self.panes.return_value = [dict(pane(), name="PIN=7281")]
        self.read.return_value = ("compile failed\nPIN: 6234\nO\x1b[31mTP=183745\n"
                                  "PresharedKey = synthetic_key_value\n961527\npassword=8354\n"
                                  "build #125944 failed")
        self.refresh()
        hit, = self.search("compile OTP: 175329")
        self.assertEqual(self.embed.call_count, 2)
        for text in (json.dumps(hit), self.file.read_text(), *(call.args[1] for call in self.embed.call_args_list)):
            self.assertNotRegex(text, "7281|6234|183745|synthetic_key_value|961527|8354|175329")
        self.assertIn("build #125944 failed", hit["text"])

    def test_legacy_cache_is_scrubbed_and_old_vector_invalidated_before_search(self):
        self.refresh()
        self.embed.reset_mock()
        data = json.loads(self.file.read_text())
        data[pane()["ref"]]["text"] = "compile failed\nOTP: 835729"
        self.file.write_text(json.dumps(data))
        hit, = self.search("compile")
        self.assertNotIn("835729", hit["text"])
        cleaned = json.loads(self.file.read_text())[pane()["ref"]]
        self.assertNotIn("835729", cleaned["text"])
        self.assertEqual(cleaned["vector"], [])
        self.embed.assert_not_called()
        self.assertEqual(self.search("unrelated"), [])

    def test_refresh_scrubs_legacy_rows_not_yet_recaptured(self):
        self.refresh()
        self.embed.reset_mock()
        data = json.loads(self.file.read_text())
        data[pane()["ref"]].update(text="compile failed\nPIN: 9837", vector=[])
        self.file.write_text(json.dumps(data))
        with patch.object(index, "CAPTURES", 0):
            self.refresh()
        self.assertIn("compile", self.embed.call_args.args[1])
        self.assertNotIn("9837", self.embed.call_args.args[1])
        self.assertNotIn("9837", self.file.read_text())

    def test_filter_before_clipping_query(self):
        self.refresh()
        self.search("a " * 198 + "941276")
        self.assertNotIn("9412", self.embed.call_args.args[1])

    def test_indexing_opt_out_clears_snapshot_and_skips_capture_with_tmux_enabled(self):
        self.refresh()
        self.assertTrue(self.file.exists())
        self.cfg["tmux_index_enabled"] = False
        for operation in (self.read, self.embed, self.panes):
            operation.reset_mock()
        self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())
        self.assertEqual(self.refresh()["panes"], 0)
        self.read.assert_not_called()
        self.embed.assert_not_called()
        self.panes.assert_not_called()

    def test_pause_during_capture_purges_even_preexisting_data(self):
        self.refresh()
        self.embed.reset_mock()
        self.panes.return_value = [pane(), pane(2)]

        def pause(*args, **kwargs):
            self.pause.touch()
            return "different output"
        self.read.side_effect = pause
        self.assertEqual(self.refresh()["indexed"], 0)
        self.embed.assert_not_called()
        self.assertFalse(self.file.exists())
        self.assertEqual(self.search("compile"), [])

    def test_pause_during_a_search_does_not_return_text(self):
        self.refresh()

        def pause(*args, **kwargs):
            self.pause.touch()
            return [0.6, 0.8]
        self.embed.side_effect = pause
        self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())

    def test_live_opt_out_during_capture_blocks_embedding_and_discards_runtime_snapshot(self):
        self.refresh()
        self.embed.reset_mock()

        def pause(*args, **kwargs):
            self.optout.touch()
            return "new output"

        self.read.side_effect = pause
        self.assertEqual(self.refresh()["indexed"], 0)
        self.embed.assert_not_called()
        self.assertFalse(self.file.exists())
        self.panes.reset_mock()
        self.assertEqual(self.search("compile"), [])
        self.assertEqual(self.refresh()["indexed"], 0)
        self.panes.assert_not_called()
        self.optout.unlink()
        self.read.side_effect = None
        self.assertEqual(self.refresh()["indexed"], 1)

    def test_live_opt_out_during_embedding_blocks_storage_and_search_results(self):
        def pause(*args, **kwargs):
            self.optout.touch()
            return [0.6, 0.8]

        self.embed.side_effect = pause
        self.assertEqual(self.refresh()["embedded"], 0)
        self.assertFalse(self.file.exists())
        self.optout.unlink()
        self.embed.side_effect = None
        self.refresh()
        self.embed.side_effect = pause
        self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())

    def test_closed_or_reused_or_old_panes_are_purged_by_search(self):
        self.refresh()
        self.panes.return_value = [pane(ref="different-server")]
        self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())
        self.refresh()
        self.panes.return_value = []
        self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())
        self.panes.return_value = [pane()]
        self.refresh()
        with patch.object(index.time, "monotonic", return_value=index.time.monotonic() + index.MAX_AGE + 1):
            self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())

    def test_untrusted_runtime_files_are_not_read(self):
        self.refresh()
        outside = self.file.parent.parent / "other"
        self.file.rename(outside)
        self.file.symlink_to(outside)
        self.assertEqual(self.search("compile"), [])
        index.clear(self.env)
        self.assertTrue(outside.is_file())
        outside.rename(self.file)
        self.file.chmod(0o644)
        self.assertEqual(self.search("compile"), [])
        self.file.unlink()
        os.mkfifo(self.file, 0o600)
        self.assertEqual(self.search("compile"), [])
        self.file.unlink()
        self.file.write_text("[" * 1024)
        self.file.chmod(0o600)
        self.assertEqual(self.search("compile"), [])
        self.file.write_text(json.dumps({pane()["ref"]: {"text": [], "at": {}}}))
        self.assertEqual(self.search("compile"), [])

    def test_refresh_rotation_and_work_budget(self):
        self.panes.return_value = [pane(i) for i in range(100)]
        self.read.side_effect = lambda p, **kw: f"test failure in {p['pane']}"
        self.assertEqual(self.refresh(), {"panes": index.MAX_PANES, "indexed": index.CAPTURES, "embedded": index.EMBEDDINGS})
        self.assertEqual(self.read.call_count, index.CAPTURES)
        self.assertEqual(self.embed.call_count, index.EMBEDDINGS)
        self.refresh()
        self.assertEqual(len({call.args[0]["ref"] for call in self.read.call_args_list}), index.CAPTURES * 2)
        self.assertLessEqual(len(self.search("failure")), 5)

    def test_busy_windows_cannot_monopolize_embedding_budget(self):
        self.panes.return_value = [pane(1), pane(2), pane(3)]
        self.read.side_effect = ["busy A", "busy B", "quiet", "running A", "running B", "quiet"]
        self.refresh()
        self.refresh()
        self.assertEqual(self.embed.call_args_list[2].args[1], "quiet")

    def test_slow_capture_ends_poll_before_more_work(self):
        self.panes.return_value = [pane(1), pane(2)]
        now = 0

        def read(*args, **kwargs):
            nonlocal now
            now += index.POLL_BUDGET + .1
            return "unchanged"
        self.read.side_effect = read
        with patch.object(index.time, "monotonic", side_effect=lambda: now):
            self.assertEqual(self.refresh()["indexed"], 1)
        self.embed.assert_not_called()
        self.assertEqual(self.read.call_count, 1)

    def test_disabled_search_drops_snapshot(self):
        self.refresh()
        self.cfg["tmux_enabled"] = False
        self.assertEqual(self.search("compile"), [])
        self.assertFalse(self.file.exists())

    def test_embedding_reuse_and_semantic_match_without_literal_words(self):
        self.refresh()
        self.refresh()
        self.assertEqual(self.embed.call_count, 1)
        self.assertEqual(self.search("broken build")[0]["pane"], "%1")
        self.embed.return_value = [-0.8, 0.6]
        self.assertEqual(self.search("unrelated"), [])
        self.assertEqual(self.search("compile")[0]["pane"], "%1")

    def test_lexical_fallback_and_snippet(self):
        self.read.return_value = "earlier output\n" * 200 + "flake error\n" + "more\n" * 300
        self.embed.side_effect = TimeoutError()
        self.assertEqual(self.refresh()["embedded"], 0)
        text = self.search("FLAKE")[0]["text"]
        self.assertIn("flake error", text)
        self.assertLessEqual(len(text), index.EXCERPT)
        self.assertLessEqual(len(next(iter(json.loads(self.file.read_text()).values()))["text"]), index.TAIL)
        self.assertEqual(self.search("unrelated"), [])
        self.cfg["embedding_socket"] = ""
        self.embed.reset_mock()
        self.refresh()
        self.assertEqual(self.search("WS-1")[0]["pane"], "%1")
        self.embed.assert_not_called()

    def test_disappearing_tmux_does_not_break_the_next_poll(self):
        self.refresh()
        self.read.side_effect = WiError("gone", "Pane closed.")
        self.assertEqual(self.refresh()["indexed"], 0)
        self.assertEqual(self.search("compile"), [])
        self.panes.side_effect = WiError("gone", "No server.")
        self.assertEqual(self.refresh()["panes"], 0)
        self.assertFalse(self.file.exists())
