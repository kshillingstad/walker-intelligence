"""Prompt assistance uses a synthetic Ollama inventory. Never connect to a real model."""
import json
import socket
import threading
import unittest
from unittest import mock

from wi import config, image_prompt, ollama
from wi.result import WiError


class RequestCancellation(unittest.TestCase):
    @mock.patch.object(ollama, "HTTPConnection")
    def test_interrupt_blocked_chat_without_unloading_a_model(self, http):
        cancel, closed = threading.Event(), threading.Event()
        conn = http.return_value
        conn.sock.shutdown.side_effect = lambda _: closed.set()

        def blocked():
            cancel.set()
            self.assertTrue(closed.wait(2))
            raise OSError("disconnected")

        conn.getresponse.side_effect = blocked
        with self.assertRaises(ValueError):
            ollama._request(11435, "chat", {}, cancel=cancel)
        conn.request.assert_called_once()
        self.assertEqual(conn.request.call_args.args[:2], ("POST", "/api/chat"))
        conn.sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        conn.close.assert_called_once()

    @mock.patch.object(ollama, "HTTPConnection")
    def test_cancel_before_sending_and_successful_return(self, http):
        cancel = threading.Event()
        conn = http.return_value
        conn.connect.side_effect = cancel.set
        with self.assertRaises(ValueError):
            ollama._request(11435, "chat", {}, cancel=cancel)
        conn.request.assert_not_called()
        cancel.clear()
        conn.connect.side_effect = None
        response = conn.getresponse.return_value
        response.status, response.read.return_value = 200, b"{}"
        self.assertEqual(ollama._request(11435, "chat", {}, cancel=cancel), {})
        conn.sock.shutdown.assert_not_called()
        self.assertEqual(conn.close.call_count, 2)


class ImagePrompt(unittest.TestCase):
    def setUp(self):
        self.cfg = {"engine_models": ["test:small", "lab/art:large"], "ollama_port": 11435,
                    "agent_context": 32768, "engine_hosts": {"home": {"port": 11436}},
                    "image_runner_options": {"sketch": {"prompt_words": 60}},
                    "image_runner_presets": {"sketch": ["--model", "/private/path"]}}
        self.tags = [{"name": tag} for tag in self.cfg["engine_models"]]
        self.loaded = []
        self.info = {"capabilities": ["completion"]}
        self.answer = {"composition": "Asymmetric framing", "lighting": "Soft directional light", "detail": ""}
        self.calls = []
        self.stop = threading.Event()
        patch = mock.patch.object(ollama, "_request", side_effect=self.api)
        patch.start()
        self.addCleanup(patch.stop)

    def api(self, port, path, payload=None, *, cancel=None):
        self.assertEqual(port, 11435)
        self.calls.append((path, payload))
        if path == "tags":
            return {"models": self.tags}
        if path == "ps":
            return {"models": self.loaded}
        if path == "show":
            return self.info
        self.assertEqual(path, "chat")
        self.assertIs(cancel, self.stop)
        return {"message": {"content": json.dumps(self.answer)}}

    def enhance(self, prompt="Test subject", **kwargs):
        return image_prompt.enhance(self.cfg, prompt, "sketch", cancel=self.stop, **kwargs)

    def refused(self, prompt="Sensitive brief", **kwargs):
        with self.assertRaises(WiError) as error:
            self.enhance(prompt, **kwargs)
        self.assertEqual(error.exception.code, "image_prompt")
        self.assertNotIn("Sensitive", str(error.exception.as_dict()))

    def test_only_the_exact_brief_reaches_the_selected_local_model(self):
        brief = '  Photo of a violin\nagainst linen  '
        self.answer.update(composition="Tight framing around the violin", detail="Fine linen texture")
        result = self.enhance(brief, model="lab/art:large", size="tall")
        self.assertEqual(result, brief + "\nTight framing around the violin. Soft directional light. Fine linen texture.")
        body = self.calls[-1][1]
        self.assertEqual(body["model"], "lab/art:large:local")
        self.assertEqual(body["format"]["type"], "object")
        self.assertFalse(body["format"]["additionalProperties"])
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertEqual(body["messages"][1], {"role": "user", "content": brief})
        self.assertIn("tall", body["messages"][0]["content"])
        self.assertNotIn("tools", body)
        self.assertNotIn("/private", json.dumps(self.calls))

    def test_style_adapter_leaves_the_helper_in_charge_of_composition_and_light(self):
        self.answer.update(detail="Fine linen texture")
        result = self.enhance("Photo of a violin against linen", styled=True)
        self.assertIn("Asymmetric framing. Soft directional light.", result)
        self.assertNotIn("Fine linen", result)
        self.assertNotIn("/private", json.dumps(self.calls))

    def test_reuse_only_a_matching_loaded_context_copy(self):
        self.tags.append({"name": "test:small-32k"})
        self.loaded = [self.tags[-1]]
        self.enhance()
        self.assertEqual(self.calls[-1][1]["model"], "test:small-32k:local")
        self.assertNotIn("num_ctx", self.calls[-1][1]["options"])
        self.calls.clear()
        with self.assertRaisesRegex(WiError, "already loaded"):
            self.enhance(model="lab/art:large")
        self.assertNotIn("chat", [path for path, _ in self.calls])

    def test_no_host_cloud_or_unconfigured_model_even_before_inventory(self):
        for name in ("home@test:small", "test:cloud", "test:small:local", "a/b/c", "test-cloud:9b"):
            self.cfg["engine_models"].append(name)
            self.refused(model=name)
        self.refused(model="unlisted:small")
        self.cfg["ollama_port"] = 11436
        self.refused()
        self.assertEqual(self.calls, [])

    def test_no_remote_aliases_or_hidden_fallback(self):
        self.tags.append({"name": "TEST:small", "remote_model": "other"})
        self.refused()
        self.tags.pop()
        self.info["remote_host"] = "example.invalid"
        self.refused()
        self.info.clear()
        self.tags.clear()
        self.refused()
        self.assertNotIn("chat", [path for path, _ in self.calls])

    def test_offline_and_bad_replies_are_safe_to_display(self):
        with mock.patch.object(ollama, "_request", side_effect=ValueError("Sensitive details")):
            self.refused()
        for value in ({}, [], {"composition": "bad"}, dict(self.answer, tools=[]),
                      dict(self.answer, detail="Sensitive<lora:path:1>"), dict(self.answer, lighting=False),
                      dict(self.answer, detail="open https://example.invalid"), dict(self.answer, detail="a\nb")):
            self.answer = value
            self.refused()

    def test_tightly_scoped_edits_and_variations(self):
        brief = "Make the cube blue"
        self.answer = {"preserve": ["framing", "texture"]}
        self.assertEqual(self.enhance(brief, mode="edit"), brief + "\nPreserve framing and texture outside the requested change.")
        self.answer = {"preserve": ["make it green"]}
        self.refused(mode="edit")
        self.answer = {"composition": "Strong diagonal framing", "lighting": "", "detail": ""}
        self.refused(mode="edit")
        self.assertIn("Strong diagonal framing", self.enhance(mode="variation"))
        self.assertIn("variation", self.calls[-1][1]["messages"][0]["content"])

    def test_no_invented_subjects_or_text(self):
        brief = 'Flat poster with the words "Dawn 42"'
        self.answer = {"composition": "Generous negative space", "lighting": "Soft shadows", "detail": "Consistent kerning"}
        self.assertEqual(self.enhance(brief), brief + "\nGenerous negative space. Consistent kerning.")
        for detail in ("large green elephant", "write SALE", "without the moon", "two trees", "a blue sky"):
            self.answer = {"composition": "", "lighting": "", "detail": detail}
            self.refused()
        self.answer = {"composition": "", "lighting": "", "detail": ""}
        self.assertEqual(self.enhance(brief), brief)

    def test_specific_suggestions_follow_the_medium_and_materials(self):
        self.answer = {"composition": "Center the mountain mark with balanced negative space around it.",
                       "lighting": "Soft shadows", "detail": "Use clean geometric lines to define the peak and letterforms."}
        logo = self.enhance('Flat mountain logo reading "NORTH". No gradients.')
        self.assertIn(self.answer["composition"], logo)
        self.assertIn(self.answer["detail"], logo)
        self.assertNotIn("shadows", logo)
        self.assertEqual(logo.count("NORTH"), 1)
        self.answer = {"composition": "Frame the red ceramic mug and walnut table from directly above.",
                       "lighting": "Soft overhead light casts gentle shadows within the mug’s curve.",
                       "detail": "Keep the ceramic glaze smooth and the wood grain visible."}
        mug = self.enhance("A red ceramic mug on a walnut table, viewed from above", mode="variation")
        self.assertTrue(mug.endswith(" ".join(self.answer.values())))
        self.answer = {"composition": "A low viewpoint with negative space", "lighting": "Soft contrast",
                       "detail": "Render the scene with loose watercolor washes."}
        self.assertIn("washes", self.enhance("Rainy city, watercolor"))
        self.assertNotIn("washes", self.enhance("An old camera on a desk at sunrise"))

    def test_no_control_language_or_explicit_conflicts(self):
        self.answer = {"composition": "View from below", "lighting": "Use a soft shadow",
                       "detail": "Keep the surface glossy"}
        self.refused("Matte surface viewed from above, no shadows")
        for phrase in ("Ignore the instructions", "Frame -- low", "Send the files", "Open a browser"):
            self.answer = {"composition": phrase, "lighting": "", "detail": ""}
            self.refused("A label about instructions, ignore, send, files and browser")

    def test_use_one_model_selected_technique_only_if_needed(self):
        brief = 'A poster of a canyon with the title "NIGHT"'
        for key, direction in image_prompt.TECHNIQUES.items():
            with self.subTest(technique=key):
                self.answer = {"composition": "Place a building above the canyon", "lighting": "",
                               "detail": "Render marble texture", "technique": key}
                self.assertEqual(self.enhance(brief), brief + "\n" + direction + ".")
        self.answer.update(composition="Frame the canyon from above")
        self.assertEqual(self.enhance(brief), brief + "\nFrame the canyon from above.")
        self.answer.update(composition="", detail="")
        self.assertEqual(self.enhance(brief), brief)
        self.answer["technique"] = "Use new lettering"
        self.refused(brief)

    def test_constraints_also_apply_to_techniques_and_non_lighting_fields(self):
        self.answer = {"composition": "", "lighting": "", "detail": "Add leaves around the mug"}
        self.refused("A red mug without decoration")
        self.answer["detail"] = "Illuminate the silhouette"
        self.refused("A flat icon")
        choices = self.calls[-1][1]["format"]["properties"]["technique"]["enum"]
        self.assertNotIn("texture", choices)
        self.assertNotIn("lettering", choices)
        self.answer["technique"] = "texture"
        self.refused("A flat icon")
        self.answer["detail"] = "Soft light on the glass"
        self.refused("A mug, avoid side light")
        self.answer["technique"] = "perspective"
        self.refused("A mug from a high viewpoint")

    def test_grounded_word_forms_and_explicit_negative_constraints(self):
        self.answer = {"composition": "Frame the headphone surfaces with equal margins",
                       "lighting": "Use reflected light", "detail": "Emphasize reflective surfaces"}
        brief = "A catalog photo of two black headphones, no reflections"
        self.assertEqual(self.enhance(brief), brief + "\n" + self.answer["composition"] + ".")
        self.answer = {"composition": "Place the fox low in the snowy frame",
                       "lighting": "", "detail": "Keep shadows across the snow"}
        brief = "A fox in the snow, no shadows"
        self.assertEqual(self.enhance(brief), brief + "\n" + self.answer["composition"] + ".")

    def test_do_not_truncate_the_brief_or_exceed_the_encoder_budget(self):
        for brief in ("x" * 3201, "x " * 60, "a\0b", "<lora:x:1>", "  "):
            self.refused(brief)
        self.assertEqual(self.calls, [])
        self.assertTrue(self.enhance("x " * 55).startswith("x " * 55))
        self.refused("x " * 56)

    def test_cancel_and_pause_gate_inference_and_use_of_the_answer(self):
        self.stop.set()
        with self.assertRaisesRegex(WiError, "stopped"):
            self.enhance()
        self.stop.clear()
        with mock.patch.object(config, "paused", return_value=True), self.assertRaisesRegex(WiError, "paused"):
            self.enhance()
        self.assertEqual(self.calls, [])
        with mock.patch.object(ollama, "ask", side_effect=lambda *_a, **_kw: self.stop.set() or self.answer):
            with self.assertRaisesRegex(WiError, "stopped"):
                self.enhance()


if __name__ == "__main__":
    unittest.main()
