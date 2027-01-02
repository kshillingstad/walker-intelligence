"""Tiny synthetic adapters. No model service, network or real weight files."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wi import image, lora
from wi.result import WiError


def weights(*, tags=None, parts=("lora_A", "lora_B")):
    tensors = {"__metadata__": tags or {}}
    for i, part in enumerate(parts):
        name = f"transformer.transformer_blocks.0.attn.to_q.{part}.weight"
        tensors[name] = {"dtype": "F16", "shape": [2, 4] if not i else [4, 2], "data_offsets": [i * 16, i * 16 + 16]}
    return tensors


def encoded(tensors):
    header = json.dumps(tensors).encode()
    header += b" " * (-len(header) % 8)
    return len(header).to_bytes(8, "little") + header + bytes(32)


class LoRA(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "library"
        self.cfg = {"model_library": str(self.root), "image_backend": "runner", "image_runner": "/bin/sd-cli",
                    "image_runner_options": {}, "image_runner_presets": {
                        "fast": ["-m", "/example/schnell-aio-q6_K.gguf"],
                        "dev": ["--diffusion-model", "/example/flux1-dev-q6_K.gguf", "--vae", "ae.sft"],
                        "other": ["--model=/example/flux.1-dev.safetensors"],
                        "edit": ["--diffusion-model", "/example/flux1-kontext-dev-Q6_K.gguf"],
                        "design": ["--diffusion-model", "/example/ideogram_4.6-Q4_K_M.gguf"],
                        "quality": ["--diffusion-model", "/example/flux-3-image-klein-Q8_0.gguf"]}}

    def add(self, filename="First", slug="flux1-dev", data=None):
        folder = self.root / "lora" / slug
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (filename + ".safetensors")
        path.write_bytes(encoded(weights()) if data is None else data)
        return path

    def test_exact_model_families_and_runner_only(self):
        self.assertFalse(lora.discover(self.cfg))
        self.assertFalse(self.root.exists())
        expected = {"fast": "flux1-schnell", "dev": "flux1-dev", "other": "flux1-dev", "edit": "flux1-kontext-dev",
                    "design": "ideogram-4-6", "quality": "flux3-image-klein"}
        for slug in set(expected.values()):
            self.add(slug=slug)
        self.cfg["image_runner_presets"].update({
            "preview": ["-m", "/weights/flux1-dev-preview.gguf"], "bogus": ["--llm", "/weights/flux1-dev.gguf"],
            "mixed": ["--model", "flux1-dev.safetensors", "--diffusion-model", "flux1-schnell.gguf"],
            "unknown": ["-m", "generic.gguf"], "missing": ["--diffusion-model"],
            "swapped": ["--model", "flux1-dev.safetensors"]})
        self.cfg["image_runner_options"]["swapped"] = {"reference_args": ["-m", "other.safetensors"]}
        styles = lora.discover(self.cfg)
        self.assertEqual({k: rows[0]["family"] for k, rows in styles.items()}, expected)
        self.assertEqual(styles["dev"], styles["other"])
        self.assertEqual(len({rows[0]["id"] for rows in styles.values()}), len(set(expected.values())))
        self.assertFalse(lora.discover({**self.cfg, "image_backend": "comfyui"}))
        self.assertFalse(lora.discover({**self.cfg, "model_library": ""}))
        self.assertFalse(lora.discover({**self.cfg, "image_runner": None}))

    def test_auto_discovered_preset_matches_explicit_preset(self):
        self.add(slug="flux1-schnell")
        folder = self.root / "image"
        folder.mkdir()
        (folder / "flux1-schnell-aio-q6_K.gguf").write_bytes(
            b"GGUF" + (3).to_bytes(4, "little") + (1).to_bytes(8, "little") + bytes(96))
        discovered = next(key for key in image.presets(self.cfg) if key.startswith("lib-"))
        styles = lora.discover(self.cfg)
        self.assertEqual(styles["fast"], styles[discovered])

    def test_local_sidecar_only_and_sorted_labels(self):
        self.add("Zine", data=encoded(weights(tags={"trigger": "do not use this", "title": "Fake"},
                                               parts=("lora_down", "lora_up"))))
        path = self.add("painter", data=encoded(weights(parts=("lora.down", "lora.up"))))
        path.with_suffix(".json").write_text(json.dumps({"trigger": "STYL3, woodcut", "label": "Carved", "strength": 1.25}))
        first, second = lora.discover(self.cfg)["dev"]
        self.assertRegex(first["id"], "^[0-9a-f]{16}$")
        self.assertEqual((first["label"], first["trigger"], first["strength"]), ("Carved", "STYL3, woodcut", 1.25))
        self.assertEqual((second["label"], second["trigger"], second["strength"]), ("Zine", "", 0.8))
        self.assertEqual(first["path"], str(path))
        self.add("Another")
        self.assertEqual(lora.resolve(self.cfg, "dev", first["id"]), first)

    def test_untrusted_fields_cannot_load_paths_or_tags(self):
        invalid = [[], {"script": "x"}, {"strength": True}, {"strength": 0.04}, {"strength": 1.51},
                   {"strength": float("nan")}, {"strength": "1"}, {"trigger": "x" * 97}, {"label": ""},
                   {"label": "x" * 65}, {"label": "Bad\nlabel"}, {"label": "Bad\u202elabel"}, {"trigger": 1},
                   {"trigger": "../private"}, {"trigger": "<lora:other:1>"}, {"trigger": "--key=1"}]
        for obj in invalid:
            with self.subTest(obj=obj), self.assertRaises(ValueError):
                lora.metadata(obj)
        self.assertEqual(lora.metadata({}), {})
        self.assertEqual(lora.metadata({"strength": 0.05}), {"strength": 0.05})
        self.assertEqual(lora.metadata({"strength": 1.5}), {"strength": 1.5})
        path = self.add().with_suffix(".json")
        for raw in (b'{"trigger":"x","trigger":"y"}', b"\xff", b"{", b" " * 4097 + b"{}", b'{"trigger":"a/b"}'):
            path.write_bytes(raw)
            self.assertNotIn("dev", lora.discover(self.cfg))

    def test_metadata_can_disqualify_but_never_enable_other_models(self):
        for i, name in enumerate(("stable-diffusion-xl-v1-base/lora", "sdxl_base_v1-0", "FLUX.1-schnell",
                                  "black-forest-labs/FLUX.1-Kontext-dev", "Qwen-Image", "flux2-klein-4b")):
            self.add(f"Wrong{i}", data=encoded(weights(tags={"modelspec.architecture": name})))
        self.add("Correct", data=encoded(weights(tags={"base_model": "black-forest-labs/FLUX.1-dev"})))
        self.add("Generic", data=encoded(weights(tags={"ss_base_model_version": "flux1"})))
        self.assertEqual([item["label"] for item in lora.discover(self.cfg)["dev"]], ["Correct", "Generic"])

    def test_missing_matrix_or_inconsistent_data_is_rejected(self):
        self.add("Ordinary", data=encoded(weights(parts=("layer1", "layer2"))))
        self.add("Partial", data=encoded(weights(parts=("lora_A",)))[:-16])
        self.add("Mixed", data=encoded(weights(parts=("lora_A", "lora_up"))))
        self.add("SD", data=encoded(weights()).replace(b"transformer_blocks", b"unet.down_blocks.0"))
        self.add("Truncated", data=encoded(weights())[:-1])
        self.add("Oversized", data=(lora._MAX_HEADER + 1).to_bytes(8, "little") + b"{}")
        self.add("Empty", data=encoded({}))
        self.add("Bad", data=encoded(weights(tags={"key": 1})))
        for key, value in (("shape", [2, 4]), ("dtype", []), ("shape", [-4, -2]), ("shape", [True, 8]),
                           ("data_offsets", [12, 28]), ("data_offsets", [-1, 15])):
            tensors = weights()
            tensors[next(reversed(tensors))][key] = value
            self.add("Wrong", data=encoded(tensors))
            self.assertFalse(lora.discover(self.cfg))

    def test_no_directory_file_or_sidecar_links_and_no_pipes(self):
        outside = self.root.parent / "outside"
        outside.write_bytes(encoded(weights()))
        path = self.add()
        path.with_suffix(".json").symlink_to(outside)
        (path.parent / "link.safetensors").symlink_to(outside)
        (path.parent / "sub").mkdir()
        (path.parent / "sub" / "hidden.safetensors").write_bytes(outside.read_bytes())
        os.mkfifo(path.parent / "pipe.safetensors")
        self.add(".hidden")
        self.assertFalse(lora.discover(self.cfg))
        path.with_suffix(".json").unlink()
        self.assertEqual(len(lora.discover(self.cfg)["dev"]), 1)
        link = self.root.parent / "link"
        link.symlink_to(self.root, target_is_directory=True)
        self.assertFalse(lora.discover({**self.cfg, "model_library": str(link)}))
        (self.root / "lora" / "flux1-schnell").symlink_to(path.parent, target_is_directory=True)
        self.assertNotIn("fast", lora.discover(self.cfg))

    def test_changed_source_during_staging_cannot_be_used(self):
        path = self.add()
        entry, = lora.discover(self.cfg)["dev"]
        with lora.open_adapter(self.cfg, "dev", entry["id"]) as (style, fd):
            self.assertTrue(lora.unchanged(style, fd))
            self.assertFalse(lora.unchanged({**style, "trigger": "other"}, fd))
            with path.open("ab") as f:
                f.write(b"x")
            self.assertFalse(lora.unchanged(style, fd))
        self.assertFalse(lora.unchanged(style, fd))

    def test_revalidate_before_each_render_and_hold_selected_file(self):
        path = self.add()
        with patch("wi.lora.os.pread", wraps=os.pread) as read:
            entry, = lora.discover(self.cfg)["dev"]
        self.assertEqual(sum(call.args[1] for call in read.call_args_list), path.stat().st_size - 32)
        ident = entry["id"]
        for preset, key in (("fast", ident), ("dev", "../bad"), ("dev", path), ("dev", "a" * 16)):
            with self.assertRaises(WiError):
                lora.resolve(self.cfg, preset, key)
        with lora.open_adapter(self.cfg, "dev", ident) as (selected, fd):
            self.assertEqual(entry, selected)
            old = path.stat().st_ino
            self.add("fresh").replace(path)
            self.assertEqual(os.fstat(fd).st_ino, old)
            self.assertEqual(os.lseek(fd, 0, os.SEEK_CUR), 0)
        with self.assertRaises(OSError):
            os.fstat(fd)
        with self.assertRaises(WiError):
            lora.resolve(self.cfg, "dev", ident)
        entry, = lora.discover(self.cfg)["dev"]
        path.with_suffix(".json").write_text('{"trigger": "new trigger"}')
        with self.assertRaises(WiError):
            lora.resolve(self.cfg, "dev", entry["id"])
        new, = lora.discover(self.cfg)["dev"]
        with self.assertRaisesRegex(OSError, "runner failure"):
            with lora.open_adapter(self.cfg, "dev", new["id"]):
                raise OSError("runner failure")
