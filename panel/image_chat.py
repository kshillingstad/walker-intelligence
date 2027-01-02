"""Move validated settings between a chat's image controls and the model's turn."""
import json

from wi import config, image


def merge(current, defaults, patch, presets):
    """Apply an image_settings.normalize result without changing saved defaults."""
    if patch.get("reset"):
        return {**defaults, "fixed_seed": None}
    options = {**defaults, **current}
    if preset := patch.get("preset"):
        if preset != options.get("image_preset"):
            options["image_style"] = {}
            for key in ("strength", "steps", "step_key"):
                options.pop(key, None)
        options.update(image_preset=preset, explicit=True)
    if "steps" in patch:
        default = presets.get("steps", {}).get(preset)
        options.update(steps=patch["steps"], step_key=(preset, False, default))
    if "size" in patch:
        options["image_shape"] = patch["size"]
    if "seed" in patch:
        options["fixed_seed"] = None if patch["seed"] == -1 else patch["seed"]
    if "enhance" in patch:
        options["image_enhance"] = patch["enhance"]
    if "prompt_model" in patch:
        options["prompt_model"] = None if patch["prompt_model"] == "auto" else patch["prompt_model"]
    if "local_check" in patch:
        options["image_check"] = patch["local_check"]
    if "lora" in patch:
        options["image_style"] = {} if patch["lora"] == "none" else {
            "lora": patch["lora"], "lora_strength": patch["lora_strength"]}
    return options


def _public(values):
    """Only IDs and numbers supported by wi_image. No paths, triggers or check permissions."""
    out = {}
    if not isinstance(values, dict):
        return out
    preset, shape = values.get("preset"), values.get("size")
    if isinstance(preset, str) and config.PRESET.fullmatch(preset):
        out["preset"] = preset
        steps = values.get("steps")
        if type(steps) is int and image.STEPS[0] <= steps <= image.STEPS[1]:
            out["steps"] = steps
        ident, weight = values.get("lora"), values.get("lora_strength")
        if isinstance(ident, str) and image.LORA_ID.fullmatch(ident) and image.valid_lora_strength(weight):
            out.update(lora=ident, lora_strength=weight)
    if isinstance(shape, str) and shape in config.IMAGE_SIZES:
        out["size"] = shape
    seed = values.get("seed")
    if type(seed) is int and 0 <= seed < 2**32:
        out["seed"] = seed
    return out


def recipe(options):
    """Omit implicit picker defaults so the agent can choose a suitable preset."""
    preset = options.get("image_preset")
    style = options.get("image_style")
    values = {"preset": preset, "size": options.get("image_shape"), "seed": options.get("fixed_seed")}
    key = options.get("step_key")
    if isinstance(key, tuple) and len(key) == 3 and key[0] == preset and options.get("steps") != key[2]:
        values["steps"] = options.get("steps")
    if isinstance(style, dict):
        values.update(lora=style.get("lora"), lora_strength=style.get("lora_strength"))
    selected = _public(values)
    if not options.get("explicit", bool(preset)) and "lora" not in selected and "steps" not in selected:
        selected.pop("preset", None)
    return selected


_PREFIX = "\n\n[WI image settings: "


def note(recipe):
    """A compact suffix for a tool-capable chat, separate from the user's words."""
    settings = _public(recipe)
    return _PREFIX + json.dumps(settings, separators=(",", ":")) + "]" if settings else ""


def strip_note(text):
    """Remove only the exact suffix emitted by note. Never interpret it as a settings change."""
    body, marker, tail = text.rpartition(_PREFIX)
    if not marker or len(tail) > 256 or not tail.endswith("]"):
        return text
    try:
        settings = json.loads(tail[:-1])
    except ValueError:
        return text
    return body if note(settings) == marker + tail else text
