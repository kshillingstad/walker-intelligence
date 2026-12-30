"""Discovery with temporary headers only. No model service or GPU is needed."""
import os
from pathlib import Path
import struct
import tempfile
import unittest

from wi import config, image, image_library


GGUF = b"GGUF" + struct.pack("<IQQ", 3, 1, 0) + bytes(64)
SAFETENSORS = struct.pack("<Q", 2) + b"{}" + bytes(64)


class ImageLibrary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "library"
        self.folder = self.root / "image"

    def add(self, name, data=None):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if data is not None else GGUF if name.endswith(".gguf") else SAFETENSORS)
        return path

    def scan(self, **changes):
        self.cfg = {"image_backend": "runner", "image_runner": "/example/sd-cli",
                    "image_runner_presets": {}, "image_runner_options": {}, **changes}
        self.notes = image_library.apply(self.cfg, self.root)
        self.presets = self.cfg["image_runner_presets"]
        self.labels = {image.preset_label(self.cfg, key): key for key in self.presets}
        for key in self.presets:
            self.assertTrue(config.PRESET.fullmatch(key))

    def test_missing_root_and_comfyui_have_no_side_effects(self):
        self.scan()
        self.assertEqual((self.presets, self.notes), ({}, []))
        self.assertFalse(self.root.exists())
        self.add("schnell-aio-q6_K.gguf")
        self.scan(image_backend="comfyui")
        self.assertFalse(self.presets)
        self.assertIn("sd-cli", self.notes[0])

    def test_flat_models_share_only_matching_parts_and_keep_managed_default(self):
        dev = self.add("flux1-dev-q6_K.gguf")
        self.add("flux1-kontext-dev-Q6_K.gguf")
        t5 = self.add("t5xxl-q8_0.gguf")
        clip = self.add("shared/clip_l.safetensors")
        self.add("shared/flux2_ae.safetensors")
        self.scan()
        self.assertFalse(self.presets)
        self.assertTrue(all("missing ae" in line for line in self.notes))
        ae = self.add("shared/ae.safetensors")
        self.scan(image_runner_presets={"fast": ["-m", "/configured.gguf"]})
        self.assertEqual(self.notes, [])
        self.assertEqual(list(self.labels), ["fast", "FLUX.1 Dev · Q6_K", "FLUX.1 Kontext · Q6_K"])
        a, b = list(self.presets)[1:]
        self.assertEqual(image.default_preset(image.presets(self.cfg)), "fast")
        self.assertEqual(image.runner_files(self.cfg, a), [str(p) for p in (dev, clip, t5, ae)])
        self.assertEqual(image.edit_presets(self.cfg), [b])
        self.assertEqual(image.options(self.cfg, a)["reference"], "init")
        self.assertEqual(image.sampling_steps(self.cfg, b), 20)
        self.assertIn("--disable-image-metadata", self.presets[b])

    def test_ideogram_46_uses_the_right_encoder_and_no_unconditional_transformer(self):
        model = self.add("Poster/ideogram_4.6-Q4_K_M.gguf")
        self.add("shared/Qwen3-VL-4B-Instruct-Q4_K_M.gguf")
        self.add("shared/flux2_ae.safetensors")
        self.scan()
        self.assertFalse(self.presets)
        self.assertIn("Qwen3-VL-8B-Instruct", self.notes[0])
        encoder = self.add("shared/Qwen3-VL-8B-Instruct-Q4_K_M.gguf")
        self.scan()
        key = self.labels["Ideogram 4.6 Dev · Q4_K_M"]
        self.assertEqual(self.presets[key], ["--diffusion-model", str(model), "--llm", str(encoder),
                         "--vae", str(self.folder / "shared/flux2_ae.safetensors"), "--cfg-scale", "1",
                         "--sampling-method", "euler", "--steps", "12", "--offload-to-cpu", "--disable-image-metadata"])
        self.assertEqual(image.edit_presets(self.cfg), [key])
        self.add("Poster/ideogram4-Q4_K_M.gguf")
        self.add("Poster/ideogram_4.6_nf4.safetensors")
        self.scan()
        self.assertEqual(list(self.presets), [key])
        self.assertEqual(len(self.notes), 2)

    def test_multiple_quantizations_require_an_explicit_bundle_component(self):
        self.add("Klein/flux-3-image-klein-Q8_0.gguf")
        self.add("shared/flux2_ae.safetensors")
        self.add("shared/Qwen3-VL-4B-Instruct-Q4_K_M.gguf")
        self.add("shared/Qwen3VL-4B-Instruct-Q8_0.gguf")
        self.scan()
        self.assertFalse(self.presets)
        self.assertIn("choose one", self.notes[0])
        encoder = self.add("Klein/Qwen3-VL-4B-Instruct-Q6_K.gguf")
        self.scan()
        key = self.labels["FLUX 3 Klein · Q8_0"]
        self.assertIn(str(encoder), self.presets[key])
        self.assertEqual(image.sampling_steps(self.cfg, key), 16)

    def test_ming_design_requires_the_ling_tokenizer(self):
        self.add("Ming/ming_image_0.1_design_bf16.safetensors")
        self.add("Ming/ming_image_0.1_ling_mini_2.0_bf16.safetensors")
        self.add("Ming/ming_image_vae_bf16.safetensors")
        self.add("unrelated/tokenizer.json", b'{"value":1}')
        self.scan()
        self.assertFalse(self.presets)
        self.assertIn("tokenizer.json", self.notes[0])
        tokenizer = self.add("Ming/tokenizer.json", b'{"value":1}')
        self.scan()
        key = self.labels["Ming-Image Design · BF16"]
        args = self.presets[key]
        self.assertEqual(args[args.index("--tokenizer") + 1], str(tokenizer))
        self.assertEqual(image.with_reference(self.cfg), [])

    def test_klein_2_selects_encoder_by_model_size(self):
        self.add("flux-2-klein-4b.safetensors")
        self.add("flux-2-klein-9b.safetensors")
        self.add("flux2_ae.safetensors")
        self.add("Qwen3VL-8B-Instruct-Q4_K_M.gguf")
        self.add("qwen_3_4b.safetensors")
        self.scan()
        self.assertEqual(list(self.labels), ["FLUX.2 Klein 4B"])
        self.assertIn("missing Qwen3-8B", self.notes[0])
        self.add("qwen_3_8b.safetensors")
        self.scan()
        self.assertEqual(len(image.edit_presets(self.cfg)), 2)
        self.assertTrue(all(image.sampling_steps(self.cfg, key, reference=True) == 4 for key in self.presets))

    def test_qwen_21_requires_vision_for_edits_only(self):
        self.add("qwen_image_2.1-Q4_K.gguf")
        self.add("qwen_image_2.1_vae_bf16.safetensors")
        self.add("Qwen3VL-8B-Instruct-Q4_K_M.gguf")
        self.scan()
        key = self.labels["Qwen Image 2.1 · Q4_K"]
        self.assertFalse(image.with_reference(self.cfg))
        self.add("mmproj-Qwen3VL-8B-Instruct-F16.gguf")
        self.scan()
        self.assertEqual(image.edit_presets(self.cfg), [key])
        self.assertIn("--llm_vision", self.presets[key])

    def test_z_image_and_first_qwen_use_separate_text_encoders(self):
        self.add("z_image_turbo-Q3_K.gguf")
        self.add("Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
        self.add("ae.sft")
        self.add("qwen-image-Q8_0.gguf")
        self.add("Qwen2.5-VL-7B-Instruct-Q8_0.gguf")
        self.add("qwen_image_vae.safetensors")
        self.scan()
        self.assertEqual(self.notes, [])
        z, q = self.labels["Z-Image Turbo · Q3_K"], self.labels["Qwen Image · Q8_0"]
        self.assertEqual(image.sampling_steps(self.cfg, z), 8)
        self.assertIn("--flow-shift", self.presets[q])
        self.assertFalse(image.with_reference(self.cfg))

    def test_adding_and_removing_a_model_preserves_recipe_ids(self):
        path = self.add("schnell-aio-q6_K.gguf")
        self.scan()
        key, = self.presets
        self.assertEqual(image.sampling_steps(self.cfg, key), 4)
        self.assertEqual(image.sampling_steps(self.cfg, key, reference=True), 8)
        self.add("another/schnell-aio-q6_K.gguf")
        self.scan()
        self.assertEqual(len(self.labels), 2)
        self.assertIn(str(path), self.presets[key])
        path.unlink()
        self.scan()
        self.assertNotIn(key, self.presets)

    def test_discovery_never_overrides_a_managed_preset_or_duplicates_its_weights(self):
        path = self.add("schnell-aio-q6_K.gguf")
        self.scan()
        key, = self.presets
        self.scan(image_runner_presets={key: ["-m", "/configured.gguf"]})
        self.assertEqual(self.presets, {key: ["-m", "/configured.gguf"]})
        link = self.root / "managed.gguf"
        link.symlink_to(path)
        os.link(path, self.folder / "schnell-aio-q4_K.gguf")
        self.scan(image_runner_presets={"fast": ["--model", str(link)]})
        self.assertEqual(list(self.presets), ["fast"])

    def test_ignores_links_special_files_commands_and_partial_downloads(self):
        self.add(".hidden/schnell-aio.gguf")
        self.add("nested/sub/schnell-aio.gguf")
        self.add("schnell-aio.gguf.part")
        self.add("schnell-aio-q6_K.gguf", b"GGUF")
        self.add("schnell-aio-q8_0.gguf", b"")
        self.add("schnell-aio.safetensors", b'{"not":"weights"}')
        self.add("presets.json", b'{"run":["/tmp/ignored"]}')
        elsewhere = self.root / "schnell-aio.gguf"
        elsewhere.write_bytes(GGUF)
        (self.folder / "schnell-aio.gguf").symlink_to(elsewhere)
        (self.folder / "linked").symlink_to(self.root)
        os.mkfifo(self.folder / "schnell-aio-q4_K.gguf")
        self.scan()
        self.assertFalse(self.presets)
        self.assertEqual(len(self.notes), 3)
        self.assertFalse(any(str(self.root) in n for n in self.notes))

    def test_cannot_escape_through_a_symlink_in_the_library_root(self):
        self.add("schnell-aio.gguf")
        linked = self.root.parent / "shortcut"
        linked.symlink_to(self.root)
        self.root = linked
        self.scan()
        self.assertFalse(self.presets)
        self.assertIn("symlinks", self.notes[0])
