"""Synthetic chat settings. No GTK, inference, model directory or saved history."""
from copy import deepcopy
import unittest

from panel import assistant_model, image_chat


class ChatImages(unittest.TestCase):
    def setUp(self):
        self.defaults = {"image_preset": None, "image_shape": "auto", "image_enhance": True,
                         "image_check": False, "prompt_model": "local"}
        self.style = {"lora": "beef" * 4, "lora_strength": 0.65}
        self.presets = {"steps": {"fast": 4, "dev": 20}}
        self.current = {**self.defaults, "image_preset": "dev", "image_shape": "wide", "explicit": False,
                        "steps": 20, "step_key": ("dev", False, 20), "strength": 0.4, "fixed_seed": None}

    def apply(self, **patch):
        prior = deepcopy([self.current, self.defaults, patch, self.presets])
        result = image_chat.merge(self.current, self.defaults, patch, self.presets)
        self.assertEqual([self.current, self.defaults, patch, self.presets], prior)
        return result

    def test_partial_changes_preserve_the_current_chat_and_ignore_implicit_defaults(self):
        self.assertEqual(image_chat.recipe(self.defaults), {})
        self.assertEqual(image_chat.recipe(self.current), {"size": "wide"})
        self.assertEqual(image_chat.recipe(self.apply(size="auto")), {})
        options = self.apply(enhance=False, size="ultrawide", seed=0)
        self.assertFalse(options["image_enhance"])
        self.assertEqual(options["strength"], 0.4)
        self.assertEqual(image_chat.recipe(options), {"size": "ultrawide", "seed": 0})
        self.current = options
        self.assertIsNone(self.apply(seed=-1)["fixed_seed"])
        self.assertEqual(self.apply(reset=True), {**self.defaults, "fixed_seed": None})

    def test_approval_prefills_omissions_without_overriding_a_single_run_or_crossing_models(self):
        chosen = {"preset": "dev", "size": "ultrawide", "steps": 15, "seed": 0, **self.style}
        missing = assistant_model.missing_image_options
        self.assertEqual(missing({"prompt": "fog"}, chosen), chosen)
        self.assertEqual(missing({"prompt": "fog", "preset": "fast", "size": "desktop"}, chosen), {"seed": 0})
        self.assertEqual(missing({"prompt": "fog", "reference": "/test"}, chosen), {"size": "ultrawide", "seed": 0})
        self.assertEqual(missing({"prompt": "fog", **chosen}, chosen), {})
        perms = assistant_model.Permissions()
        perms.add({"id": "test", "tool": "wi_image", "args": {"prompt": "fog"}, "overrides": chosen})
        card = assistant_model.view_items([], list(perms.items.values()))[0]["image"]
        self.assertEqual(card, {"prompt": "fog", "overrides": True, "reference": False, **chosen})

    def test_settings_requests_and_tool_results_have_distinct_effects(self):
        ask = {"tool": "wi_image_settings", "args": {"size": "ultrawide", "seed": 0}}
        self.assertEqual(assistant_model.decide(ask, "smart", review=True), "safe")
        self.assertEqual(assistant_model.decide(ask, "ask"), "")
        self.assertEqual(assistant_model.decide({**ask, "args": {"check_host": True}}, "auto"), "")
        self.assertEqual(assistant_model.decide({"tool": "wi_image", "args": {"prompt": "fog", "seed": 0}}, "auto"), "auto")
        plan = {"preset": "dev", "size": "ultrawide", "reason": "Detailed snow ridges.", "prompt": "A mountain in fog"}
        tool = {"type": "tool", "id": "a", "name": "wi_image", "recipe": plan, "status": "running"}
        presets = {"labels": {"dev": "FLUX.1 Dev"}}
        parts = [tool]
        conversation = [{"role": "assistant", "parts": parts}]
        running = assistant_model.view_items(conversation, presets=presets)[0]
        self.assertIn("FLUX.1 Dev · Ultrawide 1728×720", running["label"])
        self.assertIn(plan["reason"], running["input"])
        tool.update(status="completed")
        parts.append({"type": "image", "path": "/synthetic.png"})
        done = assistant_model.view_items(conversation, presets=presets)[1]
        self.assertIn("Why this choice · Detailed snow ridges.", done["details"])
        self.assertEqual(done["prompt"], plan["prompt"])

    def test_switching_models_resets_incompatible_choices(self):
        self.current.update(image_style=self.style, steps=37)
        switched = self.apply(preset="fast")
        self.assertEqual(switched["image_style"], {})
        self.assertFalse({"step_key", "strength", "steps"} & switched.keys())
        self.assertEqual(image_chat.recipe(switched), {"preset": "fast", "size": "wide"})
        adjusted = self.apply(preset="fast", steps=6)
        self.assertEqual(adjusted["step_key"], ("fast", False, 4))
        self.assertEqual(image_chat.recipe(adjusted), {"preset": "fast", "steps": 6, "size": "wide"})
        self.assertNotIn("steps", image_chat.recipe(self.apply(preset="fast", steps=4)))

    def test_styles_and_custom_step_counts_pin_their_preset(self):
        styled = self.apply(preset="dev", **self.style)
        self.assertEqual(styled["image_style"], self.style)
        self.current["image_style"] = self.style
        self.assertEqual(image_chat.recipe(self.current), {"preset": "dev", "size": "wide", **self.style})
        self.defaults["image_style"] = self.style
        self.assertEqual(self.apply(lora="none")["image_style"], {})
        self.current.update(image_style={}, steps=15)
        self.assertEqual(image_chat.recipe(self.current), {"preset": "dev", "size": "wide", "steps": 15})

    def test_stale_steps_and_invalid_styles_do_not_pin_the_implicit_model(self):
        for key in (("fast", False, 4), ("dev",), None):
            for style in ("/private", {"lora": "/private", "lora_strength": 0.8}):
                self.current.update(image_style=style, steps=7, step_key=key)
                self.assertEqual(image_chat.recipe(self.current), {"size": "wide"})

    def test_notes_only_include_safe_settings_and_round_trip_once(self):
        public = {"preset": "dev", "size": "ultrawide", "seed": 0, "steps": 10, **self.style}
        suffix = image_chat.note(public)
        private = {"trigger": "local activation", "path": "/private", "reference": "/picture",
                   "host": "server", "check": True, "enhance": True, "prompt": "hidden"}
        self.assertEqual(image_chat.note({**public, **private}), suffix)
        self.assertEqual(image_chat.note(private), "")
        self.assertTrue(suffix.startswith("\n\n[WI image settings: {"))
        text = "Make a wallpaper\n\n[work model: local]"
        self.assertEqual(image_chat.strip_note(text + suffix), text)
        self.assertEqual(image_chat.strip_note(text + suffix * 2), text + suffix)
        self.assertEqual(image_chat.strip_note(text + suffix + " after"), text + suffix + " after")

    def test_malformed_suffixes_remain_visible_and_bad_values_never_become_settings(self):
        for raw in ('{"reference":"/tmp"}', '{"size":"wide","seed":false}', 'null', '[]', '{}',
                    '{"size":"auto"}', '{"preset":"../file"}', '{"seed":-1}', '{"seed":0,"seed":0}', 'broken'):
            text = "Words\n\n[WI image settings: " + raw + "]"
            self.assertEqual(image_chat.strip_note(text), text)
        self.assertEqual(image_chat.note({"size": [], "preset": "/file", "strength": 1, "seed": True}), "")
