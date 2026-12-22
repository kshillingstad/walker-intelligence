import json
import unittest
from unittest.mock import patch

from providers import ollama

TAG = "sample:7b"
TAGS = {"models": [{"name": TAG, "capabilities": ["completion"]}]}
ANSWER = {"title": "Build", "summary": "Build failed.", "next_step": "Inspect the first compiler error."}


class LocalModelTest(unittest.TestCase):
    @patch("providers.ollama.HTTPConnection")
    def test_local_only(self, http):
        reply = http.return_value.getresponse.return_value
        reply.status = 200
        reply.read.return_value = json.dumps({"models": [
            {"name": TAG}, {"name": "remote:cloud"}, {"name": "alias", "remote_host": "remote"},
            {"name": "embeddinggemma"}, {"name": "vectors", "capabilities": ["embedding"]},
        ]})
        self.assertEqual(ollama.models("11435"), [TAG])
        http.assert_called_once_with("127.0.0.1", 11435, timeout=3)
        http.return_value.request.assert_called_once_with("GET", "/api/tags")
        reply.status = 302
        with self.assertRaisesRegex(ValueError, "302"):
            ollama.models(11435)
        with self.assertRaises(ValueError):
            ollama.models("example.com:1234")

    @patch("providers.ollama._request")
    def test_summary(self, request):
        for values in ([True, False], ["low", "high"]):
            request.side_effect = [TAGS, {"thinking": {"values": values}}, TAGS,
                                   {"message": {"content": json.dumps(ANSWER)}}]
            self.assertEqual(ollama.refine(11435, TAG, "No file"), ANSWER)
            port, path, body = request.call_args.args
            self.assertEqual((port, path, body["model"]), (11435, "chat", TAG + ":local"))
            self.assertEqual(body["keep_alive"], "5m")
            self.assertEqual(body.get("think"), False if False in values else None)
            self.assertEqual(body["messages"][1]["content"], "No file")
            self.assertNotIn("tools", body)

    @patch("providers.ollama._request")
    def test_skip_unavailable_or_busy(self, request):
        for responses in ([{"models": []}], [TAGS, {"remote_model": TAG}],
                          [TAGS, {}, {"models": [{"name": "another:latest"}]}],
                          [TAGS, {}, {}]):
            request.reset_mock()
            request.side_effect = responses
            with self.assertRaises(ValueError):
                ollama.refine(11435, TAG, "Never sent")
            self.assertNotIn("Never sent", str(request.call_args_list))

    @patch("providers.ollama._request")
    def test_bad_reply(self, request):
        for value in ("bad", "{}", "null", json.dumps(dict(ANSWER, next_step=[]))):
            request.side_effect = [TAGS, {}, TAGS, {"message": {"content": value}}]
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                ollama.refine(11435, TAG, "error")
