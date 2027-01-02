"""List or explicitly install models without routing a chat or sending a prompt."""
import argparse
from pathlib import Path

from wi import config, model_preferences, model_pull, render
from wi.result import OK, USAGE, WiError, emit, envelope, fail


def inventory(env=None):
    from wi import image, lora
    cfg = config.load(env)
    files, notes = model_preferences.candidates(env)
    images = {p: image.preset_label(cfg, p) for p in image.presets(cfg)}
    adapters = {p: [{k: item[k] for k in ("id", "label", "family", "strength", "trigger")} for item in items]
                for p, items in lora.discover(cfg).items() if items}
    return {"library": cfg["model_library"], "chat": cfg["engine_models"],
            "import": [entry["label"] for entry in files],
            "images": images, "loras": adapters,
            "notes": [*cfg.get("library_notes", []), *notes]}


def run(argv, prog="models"):
    if list(argv) == ["receive-hf"]:
        from wi import model_install
        return model_install.receive()
    p = argparse.ArgumentParser(prog="wi models", description="Use installed weights and trusted caches. No upstream requests by default.")
    p.add_argument("action", choices=("list", "cache", "pull", "seed", "verify"), default="list", nargs="?")
    p.add_argument("target", nargs="?", help="For cache, choose ollama, hf or local. For transfers, use an Ollama tag, ideogram (4.6 Dev, noncommercial) or hf")
    p.add_argument("--filter", metavar="TEXT", help="Filter cache entries by name")
    p.add_argument("--sort", choices=("date", "name", "size"), help="Order cache entries by newest (default), name or largest")
    p.add_argument("--allow-upstream", action="store_true", help="Allow a missing model to download upstream. Ollama seed downloads on the cache host, pull downloads locally.")
    p.add_argument("--hf-auth", action="store_true", help="Use the cache host's own HF token for an approved HF download")
    p.add_argument("--repo", help="Hugging Face owner/repository")
    p.add_argument("--revision", help="Full repository commit")
    p.add_argument("--file", help="GGUF or safetensors file inside the repository")
    p.add_argument("--sha256")
    p.add_argument("--bytes", type=int)
    p.add_argument("--kind", choices=model_pull.FOLDERS)
    p.add_argument("--family", help="Base model for --kind lora, e.g. flux1-dev")
    p.add_argument("--as", dest="local_name", metavar="FILE", help="Local LoRA filename, e.g. watercolor.safetensors")
    p.add_argument("--label", help="Display name for a LoRA pull")
    p.add_argument("--trigger", help="Publisher's activation words for a LoRA pull")
    p.add_argument("--strength", type=float, help="Initial strength for a LoRA pull (0.05 to 1.5)")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    op = "models." + args.action
    warnings = []
    try:
        if args.action != "cache" and (args.sort or args.filter is not None):
            raise WiError("invalid_argument", "Use --filter and --sort with wi models cache.", "", USAGE)
        if args.action != "cache" and (args.action == "list") != (args.target is None):
            raise WiError("invalid_argument", "Use wi models list or give the exact model to pull, verify or seed.", "", USAGE)
        pins = (args.repo, args.revision, args.file, args.sha256, args.bytes)
        if (args.target != "hf" or args.action == "cache") and any(v is not None for v in (*pins, args.kind)):
            raise WiError("invalid_argument", "Use the hf target with file options.", "", USAGE)
        metadata = {k: getattr(args, k) for k in ("label", "trigger", "strength") if getattr(args, k) is not None}
        if args.kind != "lora" and (args.family is not None or args.local_name is not None or metadata):
            raise WiError("invalid_argument", "LoRA options require --kind lora.", "", USAGE)
        if metadata and args.action != "pull":
            raise WiError("invalid_argument", "Use --label, --trigger and --strength only when pulling a LoRA.", "", USAGE)
        hf = args.target in ("ideogram", "hf")
        seed_ollama = args.action == "seed" and not hf
        if seed_ollama and not args.allow_upstream:
            raise WiError("invalid_argument", "Seeding an Ollama tag on the cache host requires --allow-upstream.", "", USAGE)
        if args.allow_upstream and args.action != "pull" and not seed_ollama:
            raise WiError("invalid_argument", "Upstream access requires pull or an Ollama seed.", "", USAGE)
        if args.hf_auth and not (args.allow_upstream and hf):
            raise WiError("invalid_argument", "HF authentication requires --allow-upstream and an HF target.", "", USAGE)
        if args.action == "list":
            result = inventory()
            lines = [f"Model folder  {result['library'] or 'not configured'}"]
            lines += [f"Chat          {name}" for name in result["chat"]]
            lines += [f"Import        {name}" for name in result["import"]]
            for key, name in result["images"].items():
                lines.append(f"Image         {name}  ({key})")
                for item in result["loras"].get(key, []):
                    lines.append(f"  LoRA        {item['label']}  ·  {item['strength']:g}  ({item['id']})")
            warnings = result["notes"]
        elif args.action == "cache":
            from wi import cache_catalog
            cfg = config.load()
            config.refuse_if_paused(cfg)
            result, warnings = cache_catalog.inventory(cfg, args.target, sort=args.sort or "date", search=args.filter or "")
            lines = cache_catalog.table(result)
        elif seed_ollama:
            from wi import cache_catalog
            cfg = config.load()
            config.refuse_if_paused(cfg)
            result = cache_catalog.seed_ollama(cfg, args.target)
            lines = [f"{result['tag']}  ·  {result['source']} on the Ollama cache host"]
        elif hf:
            cfg = config.load()
            config.refuse_if_paused(cfg)
            if args.target == "ideogram":
                weights = model_pull.IDEOGRAM
                warnings.append("Ideogram 4.6 Dev weights are for noncommercial use.")
            else:
                if not all(pins) or not args.kind:
                    raise WiError("invalid_argument", "Provide --kind, --repo, --file, --revision, --bytes and --sha256.", "", USAGE)
                name = Path(args.file).name if args.local_name is None else args.local_name
                weights = [(args.kind, name, *pins)]
            mode = ("fetch" if args.allow_upstream else "get") if args.action == "pull" else args.action
            result = [model_pull.transfer(cfg, item, mode=mode, auth=args.hf_auth,
                                          family=args.family, metadata=metadata or None) for item in weights]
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
    if args.action != "cache":  # render.table already sanitizes cells and aligns columns.
        lines = [render.clean(line, True) for line in lines]
    emit(envelope(op, result, warnings), args.json, "\n".join(lines))
    return OK
