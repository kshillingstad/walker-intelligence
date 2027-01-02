"""Resolve short Image mode follow-ups locally, before preview or generation."""
import re

from wi.render import clean


# Match whole requests so ordinary descriptions and text printed on a sign are
# still literal prompts. Settings words never become a subject for the renderer.
_REPEAT = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?"
    r"(?:try (?:(?:it|that|this) )?again|again|one more(?: time)?|"
    r"(?:make |give me |generate )?another (?:one|version|variation)|"
    r"(?:redo|retry|regenerate|re-render|rerender|repeat)(?: (?:it|this|that|the last (?:one|image)))?|"
    r"(?:do|run|draw|make|generate|render) (?:that|it|this) again|"
    r"(?:use )?(?:the )?same (?:prompt|image|picture|scene))"
    r"(?:,? (?:but |and )?(?:with |using |use |make it |add )(.+)|(?:, | but )(.+))?", re.I)
_SETTINGS = re.compile(
    r"(?:(?:the|my|these|those|current|new|updated|changed|selected|manual|manually|chosen) ){0,5}"
    r"(?:settings?|options?|configuration|toggles?|controls?|preset|model)"
    r"(?: (?:that )?I (?:just )?(?:manually )?(?:set|selected|changed|chose|picked|toggled|adjusted|updated)"
    r"(?: manually)?)?", re.I)
_INPUT = re.compile(r"(?:^|, )prompt=(.*?)(?=, (?:reason|preset|size|reference|strength|seed|steps|lora|lora_strength)=|$)")


def tool_prompt(part):
    """Prefer the engine's structured prompt. A legacy summary may be shortened."""
    if isinstance(recipe := part.get("recipe"), dict):
        prompt = recipe.get("prompt")
        return clean(prompt).strip() if isinstance(prompt, str) else ""
    line = part.get("input")
    match = _INPUT.search(line) if isinstance(line, str) else None
    return clean(match[1]).rstrip("… ") if match else ""


def _change(text):
    """None for a new subject, an empty string for a retry, or a direction to append."""
    words = " ".join(text.split()).strip(" .!?")
    words = re.sub(r",? please$", "", words, flags=re.I)
    match = _REPEAT.fullmatch(words)
    if not match:
        return None
    tail = match[1] or match[2] or ""
    return "" if _SETTINGS.fullmatch(tail) else tail


def _previous(messages, selected):
    """Use the last visual turn across verified settings changes, or an explicit thumbnail."""
    adjusted, other = False, False
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        key = msg.get("key") or msg.get("id") or f"m{i}"
        parts = msg.get("parts") or []
        if msg.get("role") == "user" and isinstance(direct := msg.get("direct"), dict):
            if selected and selected != f"{key}:made":
                continue
            if direct.get("state") == "making" or not any(p.get("type") == "image" for p in parts):
                return
            # Start from the actual brief, not the last helper's extra details.
            text = "\n".join(p["text"] for p in parts if p.get("type") == "text" and isinstance(p.get("text"), str))
            if not selected and _change(text) == "":
                continue  # A prior version rendered the retry instruction itself.
            return clean(text).strip(), bool(direct.get("reference") or direct.get("had_reference"))
        if msg.get("role") == "assistant":
            # Image part numbering mirrors the thumbnail strip. Ignore prose,
            # reasoning and file names, even when they mention a prompt.
            count = sum(p.get("type") == "image" for p in parts)
            found = False
            for part in reversed(parts):
                if part.get("type") == "image":
                    count -= 1
                    if not selected or selected == f"{key}:i{count}":
                        found = True
                elif not selected and not found and part.get("type") == "tool" and part.get("name") != "wi_image":
                    if part.get("name") == "wi_image_settings" and part.get("status") == "completed" and part.get("settings"):
                        adjusted = True
                    elif part.get("name") != "wi_models" or part.get("status") != "completed":
                        other = True
                elif part.get("type") == "tool" and (found or (not selected and part.get("name") == "wi_image")):
                    if not found or part.get("name") != "wi_image" or part.get("status") != "completed":
                        return
                    recipe = part.get("recipe")
                    if isinstance(recipe, dict):
                        return tool_prompt(part), bool(recipe.get("reference") or recipe.get("had_reference"))
                    line = part.get("input") or ""
                    if not isinstance(line, str) or line.endswith("…"):
                        return
                    return tool_prompt(part), bool(re.search(r"(?:^|, )reference=.", line))
            if found:
                return
        elif not selected and not msg.get("check"):
            if msg.get("role") != "user" or not adjusted or other or any(p.get("type") != "text" for p in parts):
                return
            adjusted, other = False, False


def resolve(text, messages, selected=None, *, has_reference=False):
    """Reuse the subject only. The current window owns all settings and attachments."""
    change = _change(text)
    if change is None:
        return text
    brief, referenced = _previous(messages, selected) or ("", False)
    if not brief or _change(brief) is not None:
        raise ValueError("Select a previous picture in this chat or describe what to generate.")
    if referenced and not has_reference:
        raise ValueError("Attach the reference picture again or describe the image without it.")
    return f"{brief}\n{change}" if change else brief
