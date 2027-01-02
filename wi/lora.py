"""Read-only adapter discovery for the local image runner.

The user declares compatibility by placing a safetensors file under lora/<family>.
The header can disqualify a file, but never supply a prompt, path, or command.
Only a separate, local JSON sidecar may set the display and activation options.
"""
from contextlib import closing, contextmanager
from hashlib import blake2s
import json
import math
import os
from pathlib import Path
import re
import stat

from wi import image_library
from wi.result import UNAVAILABLE, USAGE, WiError


_ALIASES = {"schnell-aio": "flux1-schnell", "flux1-schnell-aio": "flux1-schnell"}
FAMILIES = frozenset(_ALIASES.get(name, name) for name in image_library.RECIPES)
_MODEL_FLAGS = {"-m", "--model", "--diffusion-model"}
_PAIR = re.compile(r"(.+)[._]lora[._](A|B|down|up)(?:\.default)?\.weight$")
_DTYPES = {"F16": 2, "BF16": 2, "F32": 4, "F8_E4M3": 1, "F8_E5M2": 1}
_MAX_HEADER = 2 * 1024 * 1024


def family(cfg, preset):
    """Resolve the preset's actual main weights. Never guess from a display label or encoder."""
    if not isinstance(preset, str) or cfg.get("image_backend") != "runner" or not cfg.get("image_runner"):
        return None
    # An edit recipe that swaps checkpoints cannot share the generator's styles.
    reference = cfg.get("image_runner_options", {}).get(preset, {}).get("reference_args", ())
    if any(arg.partition("=")[0] in _MODEL_FLAGS for arg in reference):
        return None
    args = cfg.get("image_runner_presets", {}).get(preset, ())
    main = []
    for i, arg in enumerate(args):
        flag, eq, value = arg.partition("=")
        if flag in _MODEL_FLAGS:
            if not eq and i + 1 >= len(args):
                return None
            main.append(Path(value if eq else args[i + 1]))
    if len(main) != 1 or main[0].suffix.lower() not in (".gguf", ".safetensors", ".sft"):
        return None
    stem, _ = image_library._name(main[0])
    stem = _ALIASES.get(stem, stem)
    return stem if stem in FAMILIES else None


def metadata(data):
    """Validate user-supplied sidecar fields. No paths, tags or free-form commands."""
    if not isinstance(data, dict) or data.keys() - {"label", "trigger", "strength"}:
        raise ValueError
    for key, limit in (("label", 64), ("trigger", 96)):
        if key not in data:
            continue
        value = data[key]
        if (not isinstance(value, str) or len(value) > limit or value != value.strip() or ".." in value or value.startswith("--")
                or (not value and key == "label") or not re.fullmatch(r"[\w .,'()-]*", value)):
            raise ValueError
    strength = data.get("strength", 0.8)
    if type(strength) not in (int, float) or not 0.05 <= strength <= 1.5:
        raise ValueError
    return dict(data)


def _compatible(tags, slug):
    """Reject conflicting base-model declarations, allowing generic or missing metadata."""
    if not isinstance(tags, dict) or not all(isinstance(v, str) for v in tags.values()):
        return False
    for key in ("modelspec.architecture", "ss_base_model_version", "ss_sd_model_name", "base_model", "base_model_name_or_path"):
        name = re.sub(r"[^a-z0-9]+", "-", tags.get(key, "").lower())
        name = re.sub(r"flux-([123])\b", r"flux\1", name)
        if re.search(r"\b(?:sdxl|sd[123]|sd-v[123]|stable-diffusion|pony|illustrious|hidream|wan2)\w*", name):
            return False
        if "flux" in name and not slug.startswith("flux"):
            return False
        if "kontext" in name and slug != "flux1-kontext-dev":
            return False
        if "schnell" in name and slug != "flux1-schnell":
            return False
        for prefix in ("flux1", "flux2", "flux3", "ideogram", "z-image", "qwen-image", "ming-image"):
            if prefix in name and not slug.startswith(prefix):
                return False
        # More specific names such as Klein Base take precedence over Klein.
        known = max((s for s in FAMILIES if f"-{s}-" in f"-{name}-"), key=len, default=None)
        if known and known != slug:
            return False
    return True


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _validate(fd, size, slug):
    """Check safetensors header, byte layout and both matrices of each LoRA without reading the weights."""
    length = int.from_bytes(os.pread(fd, 8, 0), "little")
    payload = size - 8 - length
    if not 2 <= length <= _MAX_HEADER or payload <= 0:
        raise ValueError
    raw = os.pread(fd, length, 8)
    if len(raw) != length or not raw.startswith(b"{"):
        raise ValueError
    tensors = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not _compatible(tensors.pop("__metadata__", {}), slug):
        raise ValueError
    ranges, down, up = [], {}, {}
    for name, tensor in tensors.items():
        if not isinstance(tensor, dict) or not name.isprintable() or len(name) > 1024:
            raise ValueError
        # Classic U-Net adapters do not target any of the supported transformer recipes.
        if re.search(r"(?:^|[._])(?:down_blocks|up_blocks|mid_block)[._]", name):
            raise ValueError
        dtype, shape, offsets = tensor.get("dtype"), tensor.get("shape"), tensor.get("data_offsets")
        if (not isinstance(dtype, str) or dtype not in _DTYPES or not isinstance(shape, list) or len(shape) > 4
                or not all(type(d) is int and 0 < d <= 1_000_000 for d in shape)
                or not isinstance(offsets, list) or len(offsets) != 2 or not all(type(n) is int for n in offsets)
                or offsets[1] - offsets[0] != math.prod(shape) * _DTYPES[dtype]):
            raise ValueError
        ranges.append(offsets)
        if name.endswith(".alpha") and math.prod(shape) == 1:
            continue
        match = _PAIR.fullmatch(name)
        if not match or len(shape) < 2:
            raise ValueError
        layer, part = match.groups()
        ranks, rank = (down, shape[0]) if part in ("A", "down") else (up, shape[1])
        key = layer, part in ("A", "B")
        if key in ranks:
            raise ValueError
        ranks[key] = rank
    end = 0
    for start, stop in sorted(ranges):
        if start != end:
            raise ValueError
        end = stop
    if not down or down != up or end != payload:
        raise ValueError


@contextmanager
def _regular(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_NOFOLLOW, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError
        yield fd, info
    finally:
        os.close(fd)


def _sidecar(folder, name):
    try:
        with _regular(folder, name) as (fd, info):
            if info.st_size > 4096:
                raise ValueError
            return metadata(json.loads(os.pread(fd, info.st_size, 0).decode("utf-8"), object_pairs_hook=_unique))
    except FileNotFoundError:
        return {}


def _identity(slug, filename, info, trigger):
    """Replacing the file or changing its activation phrase must invalidate a previous selection."""
    identity = (slug, filename, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, trigger)
    return blake2s(repr(identity).encode(), digest_size=8).hexdigest()


def unchanged(style, fd):
    """Check the source after staging without reopening its path."""
    try:
        info = os.fstat(fd)
    except OSError:
        return False
    return style["id"] == _identity(style["family"], Path(style["path"]).name, info, style["trigger"])


def _entries(root, slug, ident=None):
    path = Path(root) / "lora" / slug
    try:
        with image_library._directory(path) as folder, os.scandir(folder) as files:
            for index, entry in enumerate(files):
                if index >= image_library.MAX_FILES:
                    break
                filename = entry.name
                if filename.startswith(".") or not filename.isprintable() or not filename.lower().endswith(".safetensors"):
                    continue
                stem = Path(filename).stem
                try:
                    with _regular(folder, filename) as (fd, info):
                        settings = _sidecar(folder, stem + ".json")
                        trigger = settings.get("trigger", "")
                        key = _identity(slug, filename, info, trigger)
                        if ident is not None and key != ident:
                            continue
                        _validate(fd, info.st_size, slug)
                        yield {"id": key, "path": str(path / filename), "label": settings.get("label", stem[:64]),
                               "strength": float(settings.get("strength", 0.8)), "trigger": trigger, "family": slug}, fd
                except (OSError, ValueError, RecursionError):
                    continue
    except OSError:
        return


def discover(cfg):
    """Map configured runner presets to compatible local styles. Scan each family at most once."""
    styles, results = {}, {}
    if not (root := cfg.get("model_library")):
        return results
    for preset in cfg.get("image_runner_presets", {}):
        if not (slug := family(cfg, preset)):
            continue
        if slug not in styles:
            styles[slug] = sorted((item for item, _ in _entries(root, slug)), key=lambda i: (i["label"].casefold(), i["id"]))
        if styles[slug]:
            results[preset] = styles[slug]
    return results


@contextmanager
def open_adapter(cfg, preset, ident):
    """Hold the exact validated file open for the runner. The ID is never treated as a filename."""
    if not isinstance(ident, str) or not re.fullmatch("[0-9a-f]{16}", ident):
        raise WiError("invalid_argument", "Choose a style from the image settings.", "", USAGE)
    if (root := cfg.get("model_library")) and (slug := family(cfg, preset)):
        with closing(_entries(root, slug, ident)) as entries:
            if match := next(entries, None):
                yield match
                return
    raise WiError("lora_unavailable", "This style is missing or incompatible with the selected image model.",
                  "Choose a compatible style or remove it from this chat.", UNAVAILABLE)


def resolve(cfg, preset, ident):
    with open_adapter(cfg, preset, ident) as (item, _):
        return item
