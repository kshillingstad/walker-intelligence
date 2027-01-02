"""Inspect a public Hugging Face model link, then install only a separately chosen, pinned file."""
from contextlib import closing, ExitStack
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from wi import config, hf_store, model_pull
from wi.result import UNAVAILABLE, USAGE, WiError


MAX_METADATA = 8 << 20
PIN_FIELDS = {"repo", "revision", "file", "sha256", "size"}
SHARD = re.compile(r"-[0-9]+-of-[0-9]+\.(?:gguf|safetensors)$", re.I)


def validate_pin(pin):
    """Use precisely the same repository, filename, size and hash rules as the cache host."""
    try:
        if not isinstance(pin, dict) or pin.keys() != PIN_FIELDS:
            raise ValueError
        hf_store._validate({**pin, "mode": "get", "root": "/hub"})
        if SHARD.search(pin["file"]):
            raise ValueError
    except (TypeError, ValueError):
        raise WiError("invalid_pin", "Choose a single GGUF or safetensors file with a verified size and SHA-256.",
                      "Split model files are unsupported.", USAGE) from None


def _parse(url):
    """Only validated path components survive. No credentials, arbitrary queries, decoding or redirects."""
    try:
        if not isinstance(url, str) or len(url) > 2048 or not url.isprintable() or "#" in url:
            raise ValueError
        parsed = urlsplit(url.strip())
        if parsed.scheme != "https" or parsed.netloc.lower() != "huggingface.co":
            raise ValueError
        _, owner, model, *rest = parsed.path.removesuffix("/").split("/")
        repo, revision, filename = owner + "/" + model, "main", ""
        if rest:
            view, revision, *parts = rest
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", revision) or ".." in revision:
                raise ValueError
            if view in ("blob", "resolve") and parts:
                filename = "/".join(parts)
                if not filename or parsed.path.endswith("/"):
                    raise ValueError
            elif view != "tree" or parts:
                raise ValueError
        if parsed.query and (not filename or parsed.query != "download=true"):
            raise ValueError
        # Validate even the requested file before disclosing the repository to the Hub.
        validate_pin(dict(repo=repo, file=filename or "file.gguf", revision="0" * 40, sha256="0" * 64, size=1))
        return repo, revision, filename
    except (ValueError, WiError):
        raise WiError("invalid_url", "Paste a public https://huggingface.co/owner/model link or a single GGUF or safetensors file link.",
                      "Use a repository, /tree/main, /blob/ or /resolve/ link without credentials or tracking parameters.", USAGE) from None


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _metadata(repo, revision):
    try:
        with closing(HTTPSConnection("huggingface.co", timeout=15)) as conn:
            conn.request("GET", f"/api/models/{repo}/revision/{revision}?blobs=true", headers={"Accept": "application/json"})
            with conn.getresponse() as response:
                if response.status in (401, 403, 404):
                    raise WiError("model_unavailable", "Check the public repository and revision. Private or gated models require another workflow.",
                                  "", UNAVAILABLE)
                if response.status != 200:
                    raise OSError
                raw = response.read(MAX_METADATA + 1)
                if len(raw) > MAX_METADATA:
                    raise ValueError
                return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, HTTPException):
        raise WiError("hub_unavailable", "Could not reach the public Hugging Face model API. Try again later.", "", UNAVAILABLE) from None
    except (ValueError, RecursionError):
        raise WiError("hub_invalid", "The Hugging Face metadata was invalid or too large.", "", UNAVAILABLE) from None


def inspect_url(url, env=None):
    """Only the explicit Inspect action may request public metadata. Never request file contents here."""
    config.refuse_if_paused(config.load(env))
    repo, revision, wanted = _parse(url)
    data = _metadata(repo, revision)
    if (not isinstance(data, dict) or data.get("id") != repo or data.get("modelId", repo) != repo
            or not isinstance(data.get("sha"), str) or not re.fullmatch("[0-9a-f]{40}", data["sha"])
            or (re.fullmatch("[0-9a-fA-F]{40}", revision) and data["sha"] != revision.lower())
            or not isinstance(data.get("siblings"), list)):
        raise WiError("hub_invalid", "Could not verify the repository and revision. Check the spelling and capitalization.", "", UNAVAILABLE)
    if data.get("private") or data.get("gated") or data.get("disabled"):
        raise WiError("model_unavailable", "Choose an ungated public model. Inspection sends no credentials.", "", UNAVAILABLE)
    pins, seen = [], set()
    for row in data["siblings"]:
        if not isinstance(row, dict) or not isinstance(row.get("rfilename"), str):
            continue
        name, lfs = row["rfilename"], row.get("lfs")
        if wanted and name != wanted:
            continue
        if name in seen:
            raise WiError("hub_invalid", "The repository lists a file more than once.", "", UNAVAILABLE)
        seen.add(name)
        if not isinstance(lfs, dict) or lfs.get("size") != row.get("size", lfs.get("size")):
            continue
        pin = dict(repo=repo, revision=data["sha"], file=name, sha256=lfs.get("sha256"), size=lfs.get("size"))
        try:
            validate_pin(pin)
        except WiError:
            continue
        pins.append(pin)
        if len(pins) > 512:
            raise WiError("hub_large", "Too many weights to list. Paste a link to the exact file instead.", "", USAGE)
    if not pins:
        raise WiError("model_unavailable", "No matching single-file GGUF or safetensors weight with a verifiable SHA-256.",
                      "Check the file link or try a different quantization.", UNAVAILABLE)
    return sorted(pins, key=lambda p: p["file"].casefold())


def transfer_item(pin, kind, name=None):
    """Build the existing cache request from a chosen pin. Revalidate at the install boundary."""
    validate_pin(pin)
    file = pin["file"]
    name = Path(file).name if name is None else name
    if (not isinstance(kind, str) or kind not in model_pull.FOLDERS or not isinstance(name, str) or len(name) > 255
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) or ".." in name
            or Path(name).suffix.lower() != Path(file).suffix.lower()):
        raise WiError("invalid_argument", "Choose a model type and a simple filename with its original extension.", "", USAGE)
    if kind == "llm" and not file.lower().endswith(".gguf"):
        raise WiError("invalid_argument", "Choose one GGUF file for a chat model.", "", USAGE)
    if kind == "lora" and not file.lower().endswith(".safetensors"):
        raise WiError("invalid_argument", "Choose a safetensors file for a LoRA.", "", USAGE)
    return kind, name, pin["repo"], pin["revision"], file, pin["sha256"], pin["size"]


def _local_hub(env, create):
    """Use the standard local cache when no WI cache is configured. Do not follow symlinks or create a missing mount."""
    home = Path(env.get("HOME") or "")
    root, parts = (Path(env["XDG_CACHE_HOME"]), ()) if env.get("XDG_CACHE_HOME") else (home, (".cache",))
    parts += ("huggingface", "hub")
    if not root.is_absolute() or root == root.parent or ".." in root.parts:
        raise WiError("cache_config", "Configure an absolute cache directory first.", "", USAGE)
    if create:
        try:
            with ExitStack() as stack:
                folder = hf_store._root(root)
                stack.callback(os.close, folder)
                for part in parts:
                    folder = hf_store._child(stack, folder, part, True)
        except (OSError, ValueError):
            raise WiError("cache_config", "Cannot create the local Hugging Face cache. Check its path and permissions.", "", UNAVAILABLE) from None
    return str(root.joinpath(*parts))


def download(pin, kind, *, allow_upstream=False, family=None, metadata=None, name=None, env=None, expected=None):
    """Install a chosen file via the configured cache. Never import it into a running service here."""
    env = os.environ if env is None else env
    cfg = config.load(env)
    config.refuse_if_paused(cfg)
    if expected is not None and any(expected.get(k) != cfg[k] for k in ("model_library", "model_cache")):
        raise WiError("model_conflict", "The model folder or cache changed. Reopen model settings.", "", USAGE)
    item = transfer_item(pin, kind, name)
    if type(allow_upstream) is not bool:
        raise WiError("invalid_argument", "Choose whether to allow an upstream download.", "", USAGE)
    if not cfg.get("model_library"):
        raise WiError("library_required", "Choose a model folder in Models and servers first.", "", USAGE)
    cache = cfg["model_cache"]
    if "hf_root" not in cache and "hf_host" not in cache:
        cfg["model_cache"] = {"hf_root": _local_hub(env, allow_upstream)}
    try:
        result = model_pull.transfer(cfg, item, mode="fetch" if allow_upstream else "get", family=family, metadata=metadata)
    except WiError as exc:
        if exc.code == "cache_miss" and not allow_upstream:
            raise WiError(exc.code, "This file or its model folder is unavailable.",
                          "Check the folder and cache, or allow a download from Hugging Face and try again.", UNAVAILABLE) from None
        raise
    folder = Path(cfg["model_library"]).joinpath(*model_pull.FOLDERS[kind])
    return dict(result, path=str((folder / family if family else folder) / result["file"]))
