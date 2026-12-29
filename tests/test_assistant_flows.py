"""Test the developer flow runner without a model, desktop or real conversation history."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tests.tools import assistant_flows as flows
from wi import engine
from wi.result import WiError

CODE = str(Path(__file__).resolve().parents[1])
USER = {"id": "msg_user", "role": "user"}
ANSWER = {"id": "msg_answer", "role": "assistant", "parts": [{"type": "text", "text": "private content"}]}


class Runner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / ".cache" / "wi-test-conversations"
        self.client = mock.create_autospec(engine.Client, instance=True)
        self.client.cfg = {"image_backend": "runner"}
        self.client.running.return_value = []
        self.client.permissions.return_value = []
        self.client.messages.return_value = [USER, ANSWER]
        self.client.create.return_value = {"id": "ses_test"}
        self.client.send.return_value = USER["id"]

    def invoke(self, *args):
        env = {"HOME": str(self.home), "WI_CONFIG": str(self.home / "missing")}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "path", list(sys.path)), \
                mock.patch.object(flows, "running_client", return_value=self.client) as connect, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = flows.main([CODE, *args])
        return code, out.getvalue(), connect

    def test_listing_empty_cleanup_and_unknown_selection_are_offline(self):
        for args, expected in ((["--list"], 0), (["cleanup"], 0), (["only=unknown"], 2)):
            code, _, connect = self.invoke(*args)
            self.assertEqual(code, expected)
            connect.assert_not_called()

    def test_stopped_engine_is_not_started(self):
        with mock.patch.object(engine, "ensure", side_effect=AssertionError("no start or prune")):
            with self.assertRaisesRegex(RuntimeError, "engine start"):
                flows.running_client({"HOME": str(self.home)})

    def test_flows_refuse_automatic_reads_in_the_config_or_running_engine(self):
        cfg = self.home / "config.json"
        env = {"HOME": str(self.home), "WI_CONFIG": str(cfg)}
        with mock.patch.object(engine, "layout", return_value={"base": self.home, "run": self.home}), \
                mock.patch.object(engine, "read_state", return_value={"pid": 1}), \
                mock.patch.object(engine, "ours", return_value=True), mock.patch.object(engine, "require_local"):
            for name in ("browser", "tmux"):
                for enabled in (True, False):
                    cfg.write_text(json.dumps({name + "_enabled": enabled}))
                    servers = {} if enabled else {name: {}}
                    (self.home / "opencode.json").write_text(json.dumps({"mcp": {"servers": servers}}))
                    with self.assertRaisesRegex(RuntimeError, name + " tools disabled"):
                        flows.running_client(env)

    def test_slow_turn_waits_for_an_answer_to_the_sent_message(self):
        self.client.messages.side_effect = [[ANSWER], [ANSWER, USER], [ANSWER, USER, ANSWER]]
        with mock.patch.object(flows.time, "sleep"):
            code, output, _ = self.invoke("only=weather", "--model", "test:9b")
        self.assertEqual((code, self.client.messages.call_count), (0, 3))
        self.client.create.assert_called_once_with("Test · weather (no web tool)", model="test:9b")
        self.assertNotIn("private content", output)
        self.assertEqual((self.path.read_text(), self.path.stat().st_mode & 0o777), ("ses_test\n", 0o600))

    def test_permissions_are_scoped_and_images_are_opt_in(self):
        requests = [{"id": f"per_{i}", "session": "ses_test", "tool": name}
                    for i, name in enumerate(("wi_work", "wi_desk_act", "other_image", "wi_image", "wi_image"))]
        requests.append({"id": "per_else", "session": "ses_other", "tool": "wi_image"})
        for args, expected in (([], []), (["--allow-images"], ["per_3"])):
            self.client.permissions.side_effect = [requests, requests, []]
            self.client.reply_permission.reset_mock()
            with mock.patch.object(flows.time, "sleep"):
                code, _, _ = self.invoke("only=red cube", *args)
            self.assertEqual(code, 0)
            replied = self.client.reply_permission.call_args_list
            self.assertEqual([call.args[1] for call in replied], [f"per_{i}" for i in range(5)])
            self.assertEqual([call.args[1] for call in replied if call.args[2]], expected)
        self.client.cfg["image_backend"] = "comfyui"
        self.assertEqual(self.invoke("only=red cube", "--allow-images")[0], 1)

    def test_timeout_stops_only_the_created_session_and_no_next_turn(self):
        with mock.patch.object(flows, "settle", side_effect=TimeoutError):
            code, _, _ = self.invoke("only=GPU")
        self.assertEqual(code, 1)
        self.client.abort.assert_called_once_with("ses_test")
        self.client.send.assert_called_once()
        self.assertEqual(self.path.read_text(), "ses_test\n")

    def test_cleanup_keeps_active_renamed_and_failed_records(self):
        self.path.parent.mkdir()
        self.path.write_text("ses_done\nses_done\nses_busy\nses_renamed\nses_gone\nses_failed\n")

        def get(sid):
            if sid == "ses_gone":
                raise WiError("not_found", "gone")
            return {"id": sid, "running": sid == "ses_busy",
                    "title": "Keep this one" if sid == "ses_renamed" else "Test · repositories"}

        self.client.get.side_effect = get
        self.client.delete.side_effect = [None, WiError("engine_down", "retry")]
        self.assertEqual(self.invoke("cleanup")[0], 1)
        self.assertEqual(self.client.delete.call_args_list, [mock.call("ses_done"), mock.call("ses_failed")])
        self.client.sessions.assert_not_called()
        self.assertEqual(self.path.read_text(), "ses_busy\nses_renamed\nses_failed\n")

    def test_cleanup_refuses_bad_or_linked_lists_before_touching_sessions(self):
        self.path.parent.mkdir()
        self.path.write_text("ses_test\ninvalid\n")
        self.assertEqual(self.invoke("cleanup")[0], 1)
        target = self.path.rename(self.path.with_suffix(".old"))
        target.write_text("ses_test\n")
        self.path.symlink_to(target)
        self.assertEqual(self.invoke("cleanup")[0], 1)
        self.client.delete.assert_not_called()
        self.assertEqual(target.read_text(), "ses_test\n")
