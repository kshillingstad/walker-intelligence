"""Validate changes to one chat's image controls without saving them or rendering."""
from wi import config
from wi.result import USAGE, WiError


def fields(image_fields):
    """Keep the generation limits and add the settings-only ways to clear a choice."""
    return {
        "preset": image_fields["preset"],
        "size": {**image_fields["size"], "enum": ["auto", *config.IMAGE_SIZES]},
        "steps": image_fields["steps"],
        "seed": {**image_fields["seed"], "minimum": -1},
        "lora": {"type": "string", "pattern": "^(none|[0-9a-f]{16})$"},
        "lora_strength": image_fields["lora_strength"],
        "enhance": {"type": "boolean", "description": "Enhance prompts in Image mode on this device."},
        "prompt_model": {"type": "string", "description": "Local chat tag for enhancement, or auto."},
        "local_check": {"type": "boolean", "description": "Check results in Image mode with the local chat model. Never enables a server."},
        "reset": {"type": "boolean"},
    }


def normalize(args, cfg):
    """Check both live tool input and recorded patches. Never return paths or activation text.

    Omitted keys stay unchanged. A seed of -1 restores random sampling.
    """
    from wi import image, lora, mcp

    def bad(message):
        return WiError("invalid_argument", message, "", USAGE)

    schema = fields(mcp.TOOLS["image"].fields)
    if not isinstance(args, dict) or not args or args.keys() - schema.keys():
        raise bad("Choose at least one supported image setting.")
    patch = mcp.check(mcp.Tool("image_settings", "", schema), args)
    if patch.keys() != args.keys():
        raise bad("Omit empty settings or choose a value.")
    # Some models fill optional booleans. Never discard earlier choices when
    # a concrete edit arrived with reset. Only an isolated reset restores defaults.
    if patch == {"reset": True}:
        return patch
    patch.pop("reset", None)
    if not patch:
        raise bad("Choose a setting or set reset to true.")

    helper = patch.get("prompt_model", "auto")
    if helper != "auto" and (not config.host_model(helper) or helper not in cfg.get("engine_models", ())):
        raise bad("Choose a configured local chat tag from wi_models or auto for prompt enhancement.")
    preset = mcp.canonical_preset(cfg, patch.get("preset"))
    if preset is not None:
        if not config.PRESET.fullmatch(preset) or preset not in image.presets(cfg):
            raise bad("Choose a preset listed by wi_models for images.")
        patch["preset"] = preset
    if "steps" in patch and (not preset or image.sampling_steps(cfg, preset) is None):
        raise bad("Specify an image preset that supports adjusting steps.")
    adapter = patch.get("lora")
    if adapter and adapter != "none":
        if not preset or not image.LORA_ID.fullmatch(adapter):
            raise bad("Specify the preset and a compatible LoRA ID from wi_models.")
        info = lora.resolve(cfg, preset, adapter)
        patch.setdefault("lora_strength", info["strength"])
    elif "lora_strength" in patch:
        raise bad("Specify a preset and LoRA before setting its weight.")
    return patch
