"""Tool and history validation with temporary local weights and synthetic metadata."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_lora import encoded, weights
from wi import image_settings, lora, mcp
from wi.result import WiError


class ImageSettings(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = {"image_backend": "runner", "image_runner": "/example/sd-cli",
                    "model_library": str(self.root), "image_runner_options": {},
                    "image_runner_presets": {"dev": ["-m", "/example/flux1-dev.gguf", "--steps", "20"],
                                             "fixed": ["-m", "/example/flux1-schnell.gguf"]}}

    def test_settings_schema_extends_but_never_changes_generation(self):
        source = mcp.TOOLS["image"].fields
        fields = image_settings.fields(source)
        self.assertEqual(set(fields), {"preset", "size", "steps", "seed", "lora", "lora_strength", "enhance", "prompt_model", "local_check", "reset"})
        self.assertEqual(fields["seed"]["minimum"], -1)
        self.assertEqual(source["seed"]["minimum"], 0)
        self.assertIn("auto", fields["size"]["enum"])
        self.assertNotIn("auto", source["size"]["enum"])

    def test_partial_updates_and_independent_resets_do_not_render_or_write(self):
        with patch("wi.image.generate") as generate:
            for args in ({"size": "ultrawide", "seed": 0, "enhance": False},
                         {"preset": "dev", "steps": 60, "enhance": True},
                         {"seed": 4294967295}, {"reset": True}, {"size": "auto"},
                         {"lora": "none"}, {"seed": -1}):
                result = image_settings.normalize(args, self.cfg)
                self.assertEqual(result, args)
                self.assertIsNot(result, args)
            self.assertEqual(image_settings.normalize({"size": "ultrawide", "reset": True}, self.cfg), {"size": "ultrawide"})
            generate.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_untrusted_arguments_cannot_set_paths_or_coerce_values(self):
        for args in (None, [], {}, {"reset": False},
                     {"seed": -2}, {"seed": 2**32}, {"seed": True}, {"size": "huge"},
                     {"preset": "/tmp/model"}, {"preset": "absent"}, {"reference": "file"},
                     {"lora": "none", "lora_strength": 1}, {"lora_strength": 1.1},
                     {"lora": "0123456789abcdef"}, {"preset": "dev", "lora": "../weights"},
                     {"enhance": "on"}, {"enhance": 0}, {"enhance": False, "preset": None},
                     {"steps": 8}, {"preset": "fixed", "steps": 8}, {"preset": "dev", "steps": 61},
                     {"preset": "dev", "steps": 0}, {"preset": "dev", "steps": 1.5},
                     {"preset": "dev", "lora": "abcd" * 4, "lora_strength": float("nan")}):
            with self.subTest(args=args), self.assertRaises(WiError):
                image_settings.normalize(args, self.cfg)

    def test_prompt_helper_and_result_checks_are_local_only(self):
        cfg = {**self.cfg, "engine_models": ["local:9b", "test:cloud"]}
        args = {"prompt_model": "local:9b", "local_check": True}
        self.assertEqual(image_settings.normalize(args, cfg), args)
        for bad in ({"prompt_model": "other:9b"}, {"prompt_model": "home@local:9b"},
                    {"prompt_model": "test:cloud"}, {"check_host": True}, {"local_check": 1}):
            with self.assertRaises(WiError):
                image_settings.normalize(bad, cfg)

    def test_style_matches_chosen_preset_and_retains_only_id_and_weight(self):
        folder = self.root / "lora" / "flux1-dev"
        folder.mkdir(parents=True)
        path = folder / "Landscape.safetensors"
        path.write_bytes(encoded(weights()))
        path.with_suffix(".json").write_text('{"trigger":"local activation words","strength":0.65}')
        ident = lora.discover(self.cfg)["dev"][0]["id"]
        args = {"preset": "dev", "lora": ident}
        self.assertEqual(image_settings.normalize(args, self.cfg), {**args, "lora_strength": 0.65})
        self.assertNotIn("lora_strength", args)
        self.assertEqual(image_settings.normalize({**args, "lora_strength": 0.35}, self.cfg)["lora_strength"], 0.35)
        with self.assertRaises(WiError):
            image_settings.normalize({**args, "preset": "fixed"}, self.cfg)
        path.unlink()
        with self.assertRaises(WiError):
            image_settings.normalize(args, self.cfg)
