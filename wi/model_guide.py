"""Short, offline picking advice for the assistant and its tools.

Match known model families, never interpolate a file name or a user label into
the advice. Availability, reference support, adapters and tool permissions
come from WI's actual configuration, independently of this guide.
"""
import re


_CHAT = {
    "qwen35abliterated": "Open-ended drafts. Modified safeguards call for closer review.",
    "qwen35": "Everyday tasks, code and prompt drafts. Check complex plans step by step.",
    "qwen435ba3b": "Coding and visual planning. Loads 35B parameters, uses 3B per token.",
    "qwen4": "Multi-step planning and coding. Deeper reasoning can take longer.",
    "qwen3vl": "Read screenshots, diagrams and layouts. Zoom in to check fine print.",
    "qwen3": "Text chat, coding and reasoning. Check whether this variant accepts images.",
    "gemma4": "Visual descriptions, writing and reasoning. Extra thinking adds time to simple prompts.",
    "gemma3": "Summaries and image descriptions. Check small details against the original.",
    "gptoss": "Reason through code and multi-step plans. Text only, so describe any screenshots.",
    "inkling2mini": "Discuss images and documents. Check that your server supports vision before attaching pictures.",
}
_UNKNOWN_CHAT = "Try a short chat first. Check image and tool support before relying on either."

# Match the displayed checkpoint, including the quantized and managed
# variants of image_library.RECIPES. Preset IDs like “quality” can change.
_IMAGE = {
    "flux1schnell": "Quick color and layout drafts. Check fine detail.",
    "flux1dev": "Detailed landscapes and illustrations. Slower than Schnell.",
    "flux1kontext": "Precise edits. Name what to keep and change one thing at a time.",
    "flux2klein4b": "Lightweight drafts and edits. Check small details in complex scenes.",
    "flux2klein9b": "Fast iterations on scenes and edits. Needs more memory than Klein 4B.",
    "flux3imagekleinbase": "Flexible scene and layout experiments. Usually takes more sampling steps than Klein.",
    "flux3imageklein": "Precise layouts. Describe the full scene to avoid bland results.",
    "zimageturbo": "Quick photorealistic scenes. Check fine lettering and small objects.",
    "qwenimage21": "Illustrations and graphic assets. Reference edits need the vision component installed.",
    "qwenimage": "Signs and posters with English or Chinese text. Quote the lettering and proofread it.",
    "ideogram46": "Graphic design and lettering. Specify layout and verify spelling.",
    "mingimage01design": "UI mockups, posters and infographics. Verify all text and numbers before use.",
}
_UNKNOWN_IMAGE = "Try a draft with a clear subject and composition. Check which settings this preset supports."

_STYLES = {
    "isometric3d": "Use for miniature scenes viewed from above. The result is a flat image.",
    "minimallogo": "Describe a simple symbol and a few colors. Fine detail may disappear.",
    "stippledink": "Use for dotted ink shading. Broad smooth gradients can turn grainy.",
    "textposter": "Give a short headline in quotes and name its position. Check the spelling.",
    "waterscape": "Use for watercolor landscapes and soft washes. Lower the weight for sharper edges.",
}
_UNKNOWN_STYLE = "Try the suggested weight. Reduce it if the style overwhelms the subject."


def _key(text):
    return re.sub(r"[^a-z0-9]", "", text.lower()) if isinstance(text, str) and text.isprintable() else ""


def _guide(key, entries):
    # Longer keys precede their families and distinguish specific variants.
    return next((text for prefix, text in entries.items() if key.startswith(prefix)), "")


def chat(name, label=""):
    """Accept a chat or work picker row, an Ollama tag or a GGUF name."""
    if isinstance(name, dict):
        label = name.get("label") or name.get("model_label")
        name = name.get("name") or name.get("model")
    if isinstance(name, str):
        name = name.rsplit("@", 1)[-1].rsplit("/", 1)[-1]
    for value in (name, label):
        key = _key(value).replace("qwen35unrestricted", "qwen35abliterated")
        if text := _guide(key, _CHAT):
            return text
    return _UNKNOWN_CHAT


def image(name, label=""):
    """Use the family or preset key together with the display label for library IDs."""
    if isinstance(name, dict):
        label, name = name.get("label"), name.get("name")
    for value in (name, label):
        key = _key(value).replace("flux3klein", "flux3imageklein").replace("mingimagedesign", "mingimage01design")
        if key == "schnellaio":
            key = "flux1schnell"
        if text := _guide(key, _IMAGE):
            return text
    return _UNKNOWN_IMAGE


def style(name, family=""):
    """Activation words come from the local sidecar and stay out of the guidance."""
    if isinstance(name, dict):
        family, name = name.get("family"), name.get("label")
    if not family or family == "flux1-dev":
        return _STYLES.get(_key(name), _UNKNOWN_STYLE)
    return _UNKNOWN_STYLE
