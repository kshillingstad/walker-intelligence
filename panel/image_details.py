"""Plain-text captions and generation details from the recorded image recipe."""
import re

from wi import config, image, model_guide
from wi.render import clean


def _line(value, limit=80):
    """Accept a short display string without paths or embedded markup."""
    if not isinstance(value, str) or len(value) > limit or not value.isprintable():
        return ""
    if any(symbol in value for symbol in ("/", "\\", "<", ">", "```")):
        return ""
    return clean(value, True)


def _canvas(recipe):
    dims = recipe.get("width"), recipe.get("height")
    size = recipe.get("size")
    if all(type(n) is int and 0 < n < 100000 for n in dims):
        # Never label a square result ultrawide because the request said so.
        size = next((key for key, value in config.IMAGE_SIZES.items() if value == dims), "")
    elif isinstance(size, str) and size in config.IMAGE_SIZES:
        dims = config.IMAGE_SIZES[size]
    else:
        return ""
    return f"{size.capitalize()} {dims[0]}×{dims[1]}".strip()


def _style(recipe, preset, presets):
    ident = recipe.get("lora")
    if not isinstance(ident, str) or not image.LORA_ID.fullmatch(ident):
        return []
    styles = presets.get("loras") or {}
    entries = styles.get(preset, ()) if isinstance(styles, dict) else ()
    match = next((s for s in entries if isinstance(s, dict) and s.get("id") == ident), {}) if isinstance(entries, list) else {}
    name = _line(recipe.get("lora_label")) or _line(match.get("label"))
    weight = recipe.get("lora_strength")
    line = "LoRA · " + (name or "Style unavailable")
    if image.valid_lora_strength(weight):
        line += f" × {weight:g}"
    return [line, model_guide.style(name, match.get("family"))] if name else [line]


def preview(recipe, presets, *, reference=False):
    """Describe the pending run. Fill in defaults only here, never for a saved result."""
    preset = recipe.get("preset")
    counts = presets.get("reference_steps" if reference else "steps", {})
    plan = {**recipe, "had_reference": reference, "preset_steps": counts.get(preset)}
    if not reference and plan.get("size") in (None, "auto"):
        plan["size"] = "square"
    return describe(plan, presets)


def describe(recipe, presets):
    """Resolve labels from the picker. Never present its current defaults as run data."""
    if not isinstance(recipe, dict) or not recipe:
        return "", ""
    presets = presets if isinstance(presets, dict) else {}
    preset = recipe.get("preset")
    if not isinstance(preset, str) or not config.PRESET.fullmatch(preset):
        preset = ""
    labels = presets.get("labels")
    name = _line(labels.get(preset)) if preset and isinstance(labels, dict) else ""
    if preset and (not name or name == preset):
        if re.fullmatch(r"lib-[0-9a-f]{16}", preset):
            name = "Unavailable library model"
        else:
            name = preset.replace("-", " ").replace("_", " ").capitalize() + " preset"

    canvas = _canvas(recipe)
    steps, elapsed, seed = recipe.get("steps", recipe.get("preset_steps")), recipe.get("seconds"), recipe.get("seed")
    count = f"{steps} step{'s' if steps != 1 else ''}" if type(steps) is int and image.STEPS[0] <= steps <= image.STEPS[1] else ""
    duration = f"{elapsed:g} s" if type(elapsed) in (int, float) and 0 <= elapsed < 1_000_000_000 else ""
    seed_text = f"Seed {seed}" if type(seed) is int and 0 <= seed < 2**32 else ""
    caption = " · ".join(item for item in (name, canvas, count, duration) if item)

    lines = [name] if name else []
    reason = _line(recipe.get("reason"), 220)
    if reason and not re.search(r"\b(?:analysis|thinking|thoughts?|reasoning)\b", reason, re.I):
        lines.append("Why this choice · " + reason)
    if name:
        lines.append("Model fit · " + model_guide.image(preset, name))
    if canvas:
        lines.append("Canvas · " + canvas)
    if sampling := " · ".join(item for item in (count, seed_text, duration) if item):
        lines.append(sampling)
    lines.extend(_style(recipe, preset, presets))
    if recipe.get("had_reference") is True or (isinstance(recipe.get("reference"), str) and recipe["reference"]):
        strength = recipe.get("strength")
        line = "Reference picture"
        if type(strength) in (int, float) and image.STRENGTH[0] <= strength <= image.STRENGTH[1]:
            line += f" · Strength {strength:g}"
        lines.append(line)
    if recipe.get("enhance_skipped") is True:
        lines.append("Enhancement unavailable. Used the original prompt.")
    unused = recipe.get("unused_words")
    if type(unused) is int and 0 < unused <= image.PROMPT_LIMIT:
        lines.append(f"The last {unused} word{'s were' if unused != 1 else ' was'} outside the model’s prompt limit.")
    return caption, "\n".join(lines)
