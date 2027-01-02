"""Image captions use the completed run and plain picker labels."""
import unittest

from panel.image_details import describe, preview
from wi import model_guide


LIBRARY = "lib-" + "b" * 16
ADAPTER = "a" * 16
LABEL = "Ideogram 4.6 Dev · Q4_K_M"
PICKER = {
    "default": "quality",
    "labels": {LIBRARY: LABEL, "quality": "FLUX.1 Dev · Quality"},
    "steps": {LIBRARY: 12, "quality": 20},
    "strength": {"quality": 0.75},
    "loras": {"quality": [{"id": ADAPTER, "label": "Waterscape", "strength": 0.8}]},
}


class ImageDetails(unittest.TestCase):
    def test_wallpaper_has_a_friendly_model_and_canvas(self):
        reason = "Keep the lettering legible across the mountain skyline."
        recipe = dict(preset=LIBRARY, size="ultrawide", seed=0, seconds=28.4, steps=9, reason=reason, prompt="hidden")
        caption, details = describe(recipe, PICKER)
        self.assertEqual(caption, f"{LABEL} · Ultrawide 1728×720 · 9 steps · 28.4 s")
        self.assertIn(model_guide.image(LIBRARY, LABEL), details)
        self.assertIn(reason, details)
        self.assertIn("Seed 0", details)
        self.assertNotIn(LIBRARY, caption + details)
        self.assertNotIn("hidden", details)
        self.assertNotIn("12 steps", details)

    def test_unrecorded_defaults_are_only_shown_for_a_pending_request(self):
        args = {"preset": "quality"}
        self.assertIn("Square 1024×1024 · 20 steps", preview(args, PICKER)[0])
        self.assertNotIn("Square", preview(args, PICKER, reference=True)[0])
        self.assertNotIn("20 steps", describe(args, PICKER)[0])
        self.assertNotIn("size", args)

    def test_recorded_output_dimensions_take_precedence(self):
        for width, height, expected in ((1024, 1024, "Square 1024×1024"), (800, 600, "800×600")):
            caption, details = describe(dict(size="ultrawide", width=width, height=height), PICKER)
            self.assertEqual(caption, expected)
            self.assertIn(expected, details)
            self.assertNotIn("Ultrawide", details)

    def test_style_guidance_and_reference_without_exposing_paths(self):
        recipe = dict(preset="quality", lora=ADAPTER, lora_strength=0.5,
                      reference="/example/private.png", strength=0.65, enhance_skipped=True, unused_words=3)
        caption, details = describe(recipe, PICKER)
        self.assertIn("Waterscape × 0.5", details)
        self.assertIn(model_guide.style("Waterscape"), details)
        self.assertIn("Reference picture · Strength 0.65", details)
        self.assertIn("original prompt", details)
        self.assertIn("last 3 words", details)
        self.assertNotIn("private", caption + details)
        self.assertNotIn("0.8", details)
        archived = describe({**recipe, "lora_label": "Ink"}, {})[1]
        self.assertIn("Ink × 0.5", archived)

    def test_unknowns_do_not_become_current_defaults(self):
        self.assertEqual(describe(None, PICKER), ("", ""))
        self.assertEqual(describe({}, PICKER), ("", ""))
        caption, details = describe({"preset": LIBRARY}, None)
        self.assertNotIn(LIBRARY, caption + details)
        caption, details = describe(dict(preset="quality", lora=ADAPTER, had_reference=True), PICKER)
        self.assertEqual(caption, "FLUX.1 Dev · Quality")
        for word in ("20 steps", "0.8", "Strength 0.75", "Seed", "1024"):
            self.assertNotIn(word, details)
        self.assertIn("Reference picture", details)

    def test_invalid_metadata_cannot_spill_into_the_card(self):
        for reason in ("<think>private</think>", "private\nmore", "private/" + "x", "private" * 90):
            recipe = dict(preset=["private"], size=[], reason=reason, lora="unknown", steps=True, seed=-1,
                          seconds=float("nan"), reference=False, unused_words=10**50, thoughts="private")
            self.assertEqual(describe(recipe, {"labels": None, "loras": [None]}), ("", ""))
