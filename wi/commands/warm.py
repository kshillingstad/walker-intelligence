"""wi warm: load the question model now, so the first question does not wait for it. Does nothing while paused."""
import argparse

from wi import config, image, render
from wi.result import OK, emit, envelope


def warm(env=None, call=None):
    """Ask Ollama to load the model questions will use, and return a short sentence. Never raises."""
    cfg = config.load(env)
    if config.paused(cfg):
        return "Intelligence is paused; nothing was loaded."
    if not cfg["ollama_port"] or not cfg["ollama_model"]:
        return "No local model is configured."
    model = cfg["ollama_model"]
    try:
        from wi import ollama
        from wi import agent
        shared = agent.model_name(cfg)          # the copy quick questions and the agent share, once it exists
        if shared in ollama.models(cfg["ollama_port"]):
            model = shared
    except (ValueError, KeyError, ImportError):
        pass
    try:
        (call or image.call)("POST", f"http://127.0.0.1:{cfg['ollama_port']}/api/generate",
                             {"model": model, "keep_alive": "5m"}, timeout=120)
    except (OSError, ValueError, AttributeError):
        return "The local model could not be loaded. Is Ollama running?"
    if config.paused(config.load(env)):         # paused while it was loading: the release that ran then saw nothing to unload
        image.unload_ollama(cfg)
        return "Intelligence was paused while the model loaded; it was unloaded again."
    return f"Loaded {render.clean(model, True)}."


def run(argv, prog="warm"):
    p = argparse.ArgumentParser(prog="wi warm", description=__doc__)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    message = warm()
    emit(envelope("warm", {"message": message}), args.json, message)
    return OK
