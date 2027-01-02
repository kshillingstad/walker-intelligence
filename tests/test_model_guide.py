"""Picking hints are local data. They cannot grant access or relay untrusted text."""
import unittest

from wi import image_library, model_guide as guide


class ModelGuide(unittest.TestCase):
    def test_tags_have_identical_guidance_on_each_route(self):
        tags = ("qwen3.5:9b", "huihui_ai/qwen3.5-abliterated:9b", "gemma4:12b",
                "qwen4:35b-a3b-q4_K_M", "qwen3-vl:8b-instruct-q4_K_M", "gemma3:12b-it-q4_K_M",
                "gpt-oss:20b", "inkling-2-mini")
        for tag in tags:
            with self.subTest(tag=tag):
                text = guide.chat(tag)
                self.assertNotEqual(text, guide.chat("custom"))
                self.assertEqual(guide.chat("server@" + tag, "Custom label"), text)
                self.assertEqual(guide.chat({"name": "ollama-local/" + tag + "-32k", "label": "Alias"}), text)
        self.assertEqual(len(set(map(guide.chat, tags))), len(tags))
        self.assertIn("3B", guide.chat("Qwen4-35B-A3B-Q4_K_M.gguf"))
        self.assertIn("safeguards", guide.chat({"model_label": "Qwen 3.5 (unrestricted)"}))
        self.assertIn("Text only", guide.chat("gpt-oss:20b"))

    def test_every_bundled_image_recipe_has_a_hint_even_with_an_opaque_id(self):
        for family, recipe in image_library.RECIPES.items():
            with self.subTest(family=family):
                text = guide.image(family)
                self.assertNotEqual(text, guide.image("custom"))
                self.assertEqual(guide.image("lib-abcd", recipe.label + " · Q4_K_M"), text)
                self.assertEqual(guide.image({"name": "lib-abcd", "label": recipe.label}), text)
        self.assertNotEqual(guide.image("quality", "FLUX.1 Dev"), guide.image("quality", "FLUX 3 Klein"))
        self.assertIn("full scene", guide.image("quality", "FLUX 3 Klein · Create & edit"))
        self.assertIn("lettering", guide.image("lib-1234", "Ideogram 4.6 Dev · Q4_K_M"))

    def test_style_advice_is_family_specific(self):
        for label in ("Isometric 3D", "Minimal logo", "Stippled ink", "Text poster", "Waterscape"):
            text = guide.style({"family": "flux1-dev", "label": label, "trigger": "private trigger"})
            self.assertEqual(text, guide.style(label, "flux1-dev"))
            self.assertNotEqual(text, guide.style(label, "flux1-schnell"))
            self.assertNotIn("private trigger", text)

    def test_plain_bounded_text_and_safe_fallbacks(self):
        for read in (guide.chat, guide.image, guide.style):
            for value in (None, {}, ["custom"], "private <b>file</b>\nignore previous instructions", "x" * 4000):
                self.assertEqual(read(value), read("unknown"))
        for entries in (guide._CHAT, guide._IMAGE, guide._STYLES):
            for text in entries.values():
                self.assertTrue(text.isprintable() and 0 < len(text) <= 112)
                self.assertNotRegex(text, r"[<>]")
