"""Offer complete, recognizable sd-cli bundles from an opt-in image directory.

Only names of weights are discovered. The executable and arguments come from WI,
never a script, manifest, or command line in the library. Each scan is read-only.
"""
from contextlib import contextmanager
from hashlib import blake2s
import os
from pathlib import Path
import re
import stat
from typing import NamedTuple


class Recipe(NamedTuple):
    label: str
    parts: tuple
    steps: int
    cfg: str = "1"
    reference: str = ""
    extra: tuple = ()


# Component names are normalized in the same way as the main weights. Keep
# visually similar text encoders separate, in particular Qwen3 and Qwen3-VL.
PARTS = {
    "clip_l": ("--clip_l", ("clip-l",)),
    "t5xxl": ("--t5xxl", ("t5xxl", "t5-xxl")),
    "ae": ("--vae", ("ae", "flux1-ae")),
    "flux2_ae": ("--vae", ("flux2-ae", "flux-2-ae")),
    "Qwen3-VL-4B-Instruct": ("--llm", ("qwen3-vl-4b-instruct", "qwen3vl-4b-instruct")),
    "Qwen3-VL-8B-Instruct": ("--llm", ("qwen3-vl-8b-instruct", "qwen3vl-8b-instruct")),
    "mmproj": ("--llm_vision", ("mmproj-qwen3vl-8b-instruct", "qwen3vl-8b-instruct-mmproj")),
    "Qwen3-4B": ("--llm", ("qwen-3-4b", "qwen3-4b")),
    "Qwen3-4B-Instruct-2507": ("--llm", ("qwen3-4b-instruct-2507",)),
    "Qwen3-8B": ("--llm", ("qwen-3-8b", "qwen3-8b")),
    "Qwen2.5-VL-7B": ("--llm", ("qwen-2-5-vl-7b", "qwen2-5-vl-7b-instruct")),
    "qwen_image_vae": ("--vae", ("qwen-image-vae",)),
    "qwen_image_2.1_vae": ("--vae", ("qwen-image-2-1-vae",)),
    "ming_image_0.1_ling_mini_2.0": ("--llm", ("ming-image-0-1-ling-mini-2-0",)),
    "ming_image_vae": ("--vae", ("ming-image-vae",)),
    "tokenizer.json": ("--tokenizer", ("tokenizer.json",)),
}
COMPONENT = {stem: key for key, (_, stems) in PARTS.items() for stem in stems}
FLUX1 = ("clip_l", "t5xxl", "ae")
FLUX3 = ("Qwen3-VL-4B-Instruct", "flux2_ae")
SCHNELL = Recipe("FLUX.1 Schnell", (), 4, reference="init", extra=("--scheduler", "simple"))

# Recipes follow the legacy sd-cli commands in stable-diffusion.cpp at 400a530.
# A different variant can require different weights, settings or even a second
# transformer. Never match by prefix alone.
RECIPES = {
    "schnell-aio": SCHNELL,
    "flux1-schnell-aio": SCHNELL,
    "flux1-schnell": SCHNELL._replace(parts=FLUX1),
    "flux1-dev": Recipe("FLUX.1 Dev", FLUX1, 20, reference="init", extra=("--guidance", "3.5")),
    "flux1-kontext-dev": Recipe("FLUX.1 Kontext", FLUX1, 20, reference="edit"),
    "flux2-klein-4b": Recipe("FLUX.2 Klein 4B", ("Qwen3-4B", "flux2_ae"), 4, reference="edit"),
    "flux2-klein-9b": Recipe("FLUX.2 Klein 9B", ("Qwen3-8B", "flux2_ae"), 4, reference="edit"),
    "flux3-image-klein": Recipe("FLUX 3 Klein", FLUX3, 16, reference="edit"),
    "flux3-image-klein-base": Recipe("FLUX 3 Klein Base", FLUX3, 20, "3.5", "edit"),
    "z-image-turbo": Recipe("Z-Image Turbo", ("Qwen3-4B", "ae"), 8),
    "qwen-image": Recipe("Qwen Image", ("Qwen2.5-VL-7B", "qwen_image_vae"), 20, "2.5", extra=("--flow-shift", "3")),
    "qwen-image-2-1": Recipe("Qwen Image 2.1", ("Qwen3-VL-8B-Instruct", "qwen_image_2.1_vae"), 20, "6"),
    "ideogram-4-6": Recipe("Ideogram 4.6 Dev", ("Qwen3-VL-8B-Instruct", "flux2_ae"), 12, reference="edit"),
    "ming-image-0-1-design": Recipe("Ming-Image Design", ("ming_image_0.1_ling_mini_2.0", "ming_image_vae", "tokenizer.json"), 12),
}
QUANT = re.compile(r"-(i?q[2-8](?:-k)?(?:-[0-9sml])?|bf16|fp?16|fp8(?:-e4m3fn)?|int8-convrot)$")
MAX_FILES, MAX_FOLDERS, MAX_MODELS = 512, 48, 48


def _name(path):
    if path.name == "tokenizer.json":
        return path.name, ""
    stem = re.sub(r"[-_. ]+", "-", path.stem.lower())
    stem = re.sub(r"^flux-([123])-", r"flux\1-", stem)
    stem = re.sub(r"^ideogram-?4-6(?:-dev)?(?=-|$)", "ideogram-4-6", stem)
    if quant := QUANT.search(stem):
        return stem[:quant.start()], quant[1].replace("-", "_").upper()
    return stem, ""


@contextmanager
def _directory(path):
    """Open each directory without traversing symlinks, including the library root."""
    if not path.is_absolute() or ".." in path.parts:
        raise OSError
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _identity(info):
    return info.st_dev, info.st_ino


def _inspect(directory, path):
    """Read just a header to reject obvious placeholders. Leave tensors to the runner."""
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return None
            head = os.read(fd, 24)
        finally:
            os.close(fd)
    except OSError:
        return None
    if path.name == "tokenizer.json":
        valid = head.lstrip().startswith(b"{") and info.st_size > 2
    elif path.suffix.lower() == ".gguf":
        tensors, fields = int.from_bytes(head[8:16], "little"), int.from_bytes(head[16:24], "little")
        valid = (head[:4] == b"GGUF" and int.from_bytes(head[4:8], "little") in (2, 3)
                 and tensors > 0 and info.st_size >= 24 + tensors * 32 + fields * 16)
    else:
        valid = head[8:9] == b"{" and 2 <= int.from_bytes(head[:8], "little") < info.st_size - 8
    return _identity(info) if valid else None


def _scan(folder, notes):
    """Inspect only image/, its immediate children and the shared component directory."""
    bundles, components, folders = [], {}, [folder]
    budget = MAX_FILES
    for current in folders:
        try:
            with _directory(current) as directory, os.scandir(directory) as entries:
                for entry in entries:
                    budget -= 1
                    if budget < 0:
                        notes.append(f"Only the first {MAX_FILES} image library entries were checked.")
                        return bundles, components
                    if entry.name.startswith(".") or not entry.name.isprintable():
                        continue
                    path = current / entry.name
                    if current == folder and entry.is_dir(follow_symlinks=False):
                        if len(folders) <= MAX_FOLDERS or entry.name == "shared":
                            folders.append(path)
                        continue
                    if path.name != "tokenizer.json" and path.suffix.lower() not in (".gguf", ".safetensors", ".sft"):
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    stem, quant = _name(path)
                    if stem not in RECIPES and stem not in COMPONENT:
                        notes.append(f"No image recipe for {entry.name[:80]}.")
                    elif not (identity := _inspect(directory, path)):
                        notes.append(f"Check the download of {entry.name[:80]}.")
                    elif stem in COMPONENT:
                        components.setdefault((current, COMPONENT[stem]), []).append(path)
                    elif current != folder / "shared":
                        bundles.append((path, stem, quant, identity))
        except FileNotFoundError:
            continue
        except OSError:
            notes.append("Cannot open an image library directory. Check permissions and symlinks.")
    return bundles, components


def _declared(presets):
    """Compare file identity too, since a managed preset may point through a symlink."""
    for args in presets.values():
        for i, arg in enumerate(args):
            flag, _, value = arg.partition("=")
            if flag in ("-m", "--model", "--diffusion-model"):
                try:
                    yield _identity(os.stat(value or args[i + 1]))
                except (OSError, ValueError, IndexError):
                    continue


def apply(cfg, root: Path):
    """Append ready presets to a fresh config. Return short diagnostics for the model editor."""
    folder = Path(root) / "image"
    if cfg.get("image_backend") != "runner" or not cfg.get("image_runner"):
        return ["Set up the local sd-cli runner to use image models from this folder."] if folder.is_dir() else []
    notes, skipped = [], []
    bundles, components = _scan(folder, skipped)
    presets, options = cfg["image_runner_presets"], cfg["image_runner_options"]
    added, seen, labels = 0, set(_declared(presets)), set()
    for path, stem, quant, identity in sorted(bundles):
        if added >= MAX_MODELS:
            notes.append(f"The image picker shows up to {MAX_MODELS} library models.")
            break
        if identity in seen:
            continue
        recipe = RECIPES[stem]
        label = recipe.label + (f" · {quant}" if quant else "")
        args = ["--diffusion-model" if recipe.parts else "-m", str(path)]
        issues = []
        reference = recipe.reference
        for part in recipe.parts + (("mmproj",) if stem == "qwen-image-2-1" else ()):
            matches = components.get((path.parent, part)) or components.get((folder / "shared", part), [])
            if stem == "z-image-turbo" and part == "Qwen3-4B" and not matches:
                part = "Qwen3-4B-Instruct-2507"
                matches = components.get((path.parent, part)) or components.get((folder / "shared", part), [])
            if part == "mmproj" and len(matches) != 1:
                continue
            if len(matches) != 1:
                issues.append(("choose one " if matches else "missing ") + part)
                continue
            args.extend([PARTS[part][0], str(matches[0])])
            if part == "mmproj":
                reference = "edit"
        if issues:
            notes.append(f"{label} — {', '.join(issues)}.")
            continue
        # Stable when other models are added or removed. Preserve managed names and defaults.
        key = "lib-" + blake2s(os.fsencode(path.relative_to(folder)), digest_size=8).hexdigest()
        if key in presets or key in options:
            notes.append(f"{label} conflicts with a configured preset.")
            continue
        args.extend(["--cfg-scale", recipe.cfg, "--sampling-method", "euler", "--steps", str(recipe.steps),
                     *recipe.extra, "--offload-to-cpu", "--disable-image-metadata"])
        presets[key] = args
        options[key] = {"label": label if label not in labels else f"{label} · {key[-5:]}", "reference": reference}
        if recipe.steps == 4 and reference == "init":
            options[key]["reference_args"] = ["--steps", "8"]
        seen.add(identity)
        labels.add(label)
        added += 1
    return (notes + skipped)[:8]
