"""List or explicitly install models without routing a chat or sending a prompt."""
import argparse
from pathlib import Path

from wi import config, model_preferences, model_pull, render
from wi.result import OK, USAGE, WiError, emit, envelope, fail


def inventory(env=None):
    from wi import image
    cfg = config.load(env)
    files, notes = model_preferences.candidates(env)
    return {"library": cfg["model_library"], "chat": cfg["engine_models"],
            "import": [entry["label"] for entry in files],
            "images": {p: image.preset_label(cfg, p) for p in image.presets(cfg)},
            "notes": [*cfg.get("library_notes", []), *notes]}


def run(argv, prog="models"):
    p = argparse.ArgumentParser(prog="wi models", description="Use installed weights and trusted caches. No upstream requests by default.")
    p.add_argument("action", choices=("list", "pull", "seed", "verify"), default="list", nargs="?")
    p.add_argument("target", nargs="?", help="Ollama library tag, ideogram (4.6 Dev, noncommercial), or hf for one pinned file")
    p.add_argument("--allow-upstream", action="store_true", help="On a cache miss allow the cache host to fetch from Hugging Face, or local Ollama to pull upstream")
    p.add_argument("--hf-auth", action="store_true", help="Use the cache host's own HF token for an approved HF download")
    p.add_argument("--repo", help="Hugging Face owner/repository")
    p.add_argument("--revision", help="Full repository commit")
    p.add_argument("--file", help="GGUF or safetensors file inside the repository")
    p.add_argument("--sha256")
    p.add_argument("--bytes", type=int)
    p.add_argument("--kind", choices=model_pull.FOLDERS)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    op = "models." + args.action
    warnings = []
    try:
        if (args.action == "list") != (args.target is None):
            raise WiError("invalid_argument", "Use wi models list or give the exact model to pull, verify or seed.", "", USAGE)
        pins = (args.repo, args.revision, args.file, args.sha256, args.bytes)
        if args.target != "hf" and any(v is not None for v in (*pins, args.kind)):
            raise WiError("invalid_argument", "Use the hf target with file options.", "", USAGE)
        if (args.allow_upstream and args.action != "pull") or (args.hf_auth and (not args.allow_upstream or args.target not in ("ideogram", "hf"))):
            raise WiError("invalid_argument", "Upstream access requires pull. HF authentication also requires --allow-upstream and an HF target.", "", USAGE)
        if args.action == "list":
            result = inventory()
            lines = [f"Model folder  {result['library'] or 'not configured'}"]
            lines += [f"Chat          {name}" for name in result["chat"]]
            lines += [f"Import        {name}" for name in result["import"]]
            lines += [f"Image         {name}  ({key})" for key, name in result["images"].items()]
            warnings = result["notes"]
        elif args.target in ("ideogram", "hf"):
            cfg = config.load()
            config.refuse_if_paused(cfg)
            if args.target == "ideogram":
                weights = model_pull.IDEOGRAM
                warnings.append("Ideogram 4.6 Dev weights are for noncommercial use.")
            else:
                if not all(pins) or not args.kind:
                    raise WiError("invalid_argument", "Provide --kind, --repo, --file, --revision, --bytes and --sha256.", "", USAGE)
                weights = [(args.kind, Path(args.file).name, *pins)]
            mode = ("fetch" if args.allow_upstream else "get") if args.action == "pull" else args.action
            result = [model_pull.transfer(cfg, item, mode=mode, auth=args.hf_auth) for item in weights]
            lines = [f"{x['file']}  ·  {x['source']}" for x in result]
        elif args.action == "pull":
            from wi import engine, ollama_cache
            result = ollama_cache.pull(args.target, allow_upstream=args.allow_upstream)
            lines = [f"{result['tag']}  ·  {result['source']}"]
            # A previous pull may have saved the picker entry while the engine was busy.
            if result["added"] or result["tag"] in config.load().get("user_models", ()):
                try:
                    engine.apply_model_changes()
                except WiError as exc:
                    warnings.append(exc.message)
        else:
            raise WiError("invalid_argument", "Use pull for an Ollama tag. The registry is read-only.", "", USAGE)
    except WiError as error:
        return fail(op, error, args.json, warnings)
    emit(envelope(op, result, warnings), args.json, "\n".join(render.clean(line, True) for line in lines))
    return OK
